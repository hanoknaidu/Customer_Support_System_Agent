"""Repository base: a session holder plus pagination/sorting helpers. Repositories hold *all* SQL."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequestError


class Repository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session


def apply_sort(stmt: sa.Select, sort: str | None, allowed: Mapping[str, Any], default: str) -> sa.Select:
    """``sort`` is a whitelisted field name, optionally prefixed with '-' for descending."""
    sort = sort or default
    desc = sort.startswith("-")
    key = sort.lstrip("-")
    if key not in allowed:
        raise BadRequestError(f"Unsupported sort field '{key}'.", code="INVALID_SORT",
                              details={"allowed": sorted(allowed)})
    col = allowed[key]
    return stmt.order_by(col.desc() if desc else col.asc())


async def paginate(session: AsyncSession, stmt: sa.Select, page: int, page_size: int) -> tuple[Sequence[Any], int]:
    total = await session.scalar(sa.select(sa.func.count()).select_from(stmt.order_by(None).subquery()))
    rows = (await session.execute(stmt.limit(page_size).offset((page - 1) * page_size))).all()
    return rows, int(total or 0)
