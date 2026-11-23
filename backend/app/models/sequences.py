"""Database sequences for human-facing business numbers (race-free across replicas).

``scripts/load_data.py`` advances each sequence past the highest number already imported.
"""

import sqlalchemy as sa

from app.db.base import Base

TICKET_NUMBER_SEQ = sa.Sequence("ticket_number_seq", start=30001, metadata=Base.metadata)
RMA_NUMBER_SEQ = sa.Sequence("rma_number_seq", start=10001, metadata=Base.metadata)
CLAIM_NUMBER_SEQ = sa.Sequence("claim_number_seq", start=10001, metadata=Base.metadata)
