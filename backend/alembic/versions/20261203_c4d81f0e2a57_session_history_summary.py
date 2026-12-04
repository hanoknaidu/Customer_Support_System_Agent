"""agent harness: rolling chat-history summary on agent_sessions

Revision ID: c4d81f0e2a57
Revises: b7c2e41a9d03
Create Date: 2026-12-03 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c4d81f0e2a57"
down_revision: str | None = "b7c2e41a9d03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_sessions", sa.Column("history_summary", sa.Text(), nullable=True))
    op.add_column("agent_sessions", sa.Column("summary_through_message_id", sa.Uuid(), nullable=True))
    op.add_column("agent_sessions",
                  sa.Column("summary_turns", sa.Integer(), server_default="0", nullable=False))


def downgrade() -> None:
    op.drop_column("agent_sessions", "summary_turns")
    op.drop_column("agent_sessions", "summary_through_message_id")
    op.drop_column("agent_sessions", "history_summary")
