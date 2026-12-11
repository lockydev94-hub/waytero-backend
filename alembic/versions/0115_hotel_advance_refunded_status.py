"""hotel_advance_payments — allow the REFUNDED status

``ck_hotel_advance_status`` only accepted ACTIVE / VOIDED, but both the hotel
advance-refund endpoint and the cancellation policy engine flip a fully
refunded advance to ``REFUNDED``. Any full refund therefore failed with a
check-constraint violation, which took down hotel cancellation.

Widen the check to ACTIVE / VOIDED / REFUNDED so the status the application
already writes is representable. Idempotent: the constraint is dropped and
re-added with the same name.

Revision: 0115  (down_revision: 0114)
Doc Ref: BRD Part 4 §82 — hotel cancellation / refunds
"""

import sqlalchemy as sa
from alembic import op

revision = "0115"
down_revision = "0114"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "ALTER TABLE hotel_advance_payments "
            "DROP CONSTRAINT IF EXISTS ck_hotel_advance_status"
        )
    )
    op.execute(
        sa.text(
            "ALTER TABLE hotel_advance_payments "
            "ADD CONSTRAINT ck_hotel_advance_status "
            "CHECK (status IN ('ACTIVE','VOIDED','REFUNDED'))"
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "ALTER TABLE hotel_advance_payments "
            "DROP CONSTRAINT IF EXISTS ck_hotel_advance_status"
        )
    )
    op.execute(
        sa.text(
            "ALTER TABLE hotel_advance_payments "
            "ADD CONSTRAINT ck_hotel_advance_status "
            "CHECK (status IN ('ACTIVE','VOIDED'))"
        )
    )
