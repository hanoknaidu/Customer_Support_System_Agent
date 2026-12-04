"""Load the `_DB` SQLite dataset into PostgreSQL.

    python -m scripts.load_data                   # load _DB/ecommerce.db (full, ~81k rows)
    python -m scripts.load_data --minimal         # build fixtures from schema.sql + seed.sql (11 eval orders)
    python -m scripts.load_data --if-empty        # no-op when customers already exist (container start-up)
    python -m scripts.load_data --truncate        # wipe commerce + agent tables first

Dates in the SQLite build are relative to *its* build time. By default every timestamp and date is
shifted forward by whole days to "now", so scenarios such as "delivered 19 days ago" stay true on
the day you load (use --no-shift-dates to keep them verbatim).
"""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import re
import sqlite3
import sys
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

import app.models  # noqa: F401
from app.core.config import get_settings
from app.db.base import Base

DB_DIR = Path(os.environ.get("SOURCE_DB_DIR", Path(__file__).resolve().parents[2] / "_DB"))
AGENT_TABLES = ("agent_tool_invocations", "agent_run_steps", "agent_pending_actions", "agent_messages", "agent_runs",
                "agent_sessions", "audit_logs", "idempotency_records")
BATCH = 2_000


def build_minimal_sqlite() -> Path:
    path = Path(tempfile.mkdtemp(prefix="support-fixtures-")) / "fixtures.db"
    con = sqlite3.connect(path)
    con.executescript((DB_DIR / "schema.sql").read_text() + "\n" + (DB_DIR / "seed.sql").read_text())
    con.close()
    return path


def _parse_ts(v: str) -> datetime:
    return datetime.fromisoformat(v.replace("Z", "")).replace(tzinfo=UTC)


def build_converter(table: sa.Table, shift_days: int):
    conv: dict[str, Any] = {}
    shift = timedelta(days=shift_days)
    for col in table.columns:
        if col.computed is not None:
            conv[col.name] = None  # generated column: never inserted
        elif isinstance(col.type, sa.DateTime):
            conv[col.name] = lambda v: None if v is None else _parse_ts(v) + shift
        elif isinstance(col.type, sa.Date):
            conv[col.name] = lambda v: None if v is None else date.fromisoformat(v[:10]) + shift
        elif isinstance(col.type, sa.Boolean):
            conv[col.name] = lambda v: None if v is None else bool(v)
        else:
            conv[col.name] = lambda v: v
    return conv


async def load(engine: AsyncEngine, sqlite_path: Path, *, shift_dates: bool, truncate: bool, if_empty: bool,
               quiet: bool = False) -> dict[str, int]:
    def say(*a: Any) -> None:
        if not quiet:
            print(*a, flush=True)

    src = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    src_tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    async with engine.begin() as conn:
        if if_empty and await conn.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM customers)")):
            say("customers already present - skipping load (--if-empty)")
            return {}
        if truncate:
            # kb_chunks is the retrieval index, not commerce data: the ingestion job owns it.
            names = ", ".join(t.name for t in Base.metadata.sorted_tables if t.name != "kb_chunks")
            await conn.execute(sa.text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))

    shift_days = 0
    if shift_dates:
        ref = src.execute("SELECT MAX(created_at) FROM customers").fetchone()[0]
        if ref:
            shift_days = max(0, math.floor((datetime.now(UTC) - _parse_ts(ref)).total_seconds() / 86_400))
    say(f"source: {sqlite_path}  date shift: +{shift_days} day(s)")

    counts: dict[str, int] = {}
    async with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in src_tables:
                continue
            conv = build_converter(table, shift_days)
            src_cols = {r[1] for r in src.execute(f"PRAGMA table_info({table.name})")}
            cols = [c.name for c in table.columns if c.name in src_cols and conv[c.name] is not None]
            rows = src.execute(f"SELECT {', '.join(cols)} FROM {table.name}").fetchall()
            payload = [{c: conv[c](row[c]) for c in cols} for row in rows]
            for i in range(0, len(payload), BATCH):
                await conn.execute(sa.insert(table), payload[i:i + BATCH])
            counts[table.name] = len(payload)
            say(f"  {table.name:<24} {len(payload):>7}")

        # Identity sequences -> past the imported ids.
        for table in Base.metadata.sorted_tables:
            pks = [c for c in table.primary_key.columns if c.identity is not None]
            if len(pks) == 1:
                pk = pks[0].name
                await conn.execute(sa.text(
                    f"SELECT setval(pg_get_serial_sequence('{table.name}', '{pk}'), "
                    f"COALESCE((SELECT MAX({pk}) FROM {table.name}), 0) + 1, false)"))
        # Business-number sequences -> past the highest imported number.
        for seq, tbl, col in (("ticket_number_seq", "support_tickets", "ticket_number"),
                              ("rma_number_seq", "returns", "rma_number"), ("claim_number_seq", "claims", "claim_number")):
            values = (await conn.execute(sa.text(f"SELECT {col} FROM {tbl}"))).scalars().all()
            top = max((int(m.group(1)) for v in values if (m := re.search(r"(\d+)$", v))), default=0)
            start = (await conn.execute(sa.text(f"SELECT start_value FROM pg_sequences WHERE sequencename = '{seq}'"))).scalar()
            await conn.execute(sa.text(f"SELECT setval('{seq}', {max(int(start or 1), top + 1)}, false)"))
    src.close()
    return counts


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sqlite", type=Path, default=Path(os.environ.get("SOURCE_SQLITE_PATH", DB_DIR / "ecommerce.db")))
    ap.add_argument("--database-url", default=None)
    ap.add_argument("--minimal", action="store_true", help="fixtures only (schema.sql + seed.sql)")
    ap.add_argument("--truncate", action="store_true")
    ap.add_argument("--if-empty", action="store_true")
    ap.add_argument("--no-shift-dates", action="store_true")
    args = ap.parse_args()

    sqlite_path = build_minimal_sqlite() if args.minimal else args.sqlite
    if not sqlite_path.exists():
        print(f"SQLite source not found: {sqlite_path}. Build it with `bash _DB/build.sh`.", file=sys.stderr)
        return 1
    engine = create_async_engine(args.database_url or get_settings().database_url)
    t0 = time.perf_counter()
    try:
        counts = await load(engine, sqlite_path, shift_dates=not args.no_shift_dates, truncate=args.truncate,
                            if_empty=args.if_empty)
    finally:
        await engine.dispose()
    if counts:
        print(f"loaded {sum(counts.values()):,} rows across {len(counts)} tables in {time.perf_counter() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
