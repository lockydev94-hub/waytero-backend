# ============================================================
# WAYTERO — PACKAGE RATE CARD: NIGHT-PICKUP CHARGE
# File: alembic/versions/0111_cab_rental_night_charge.py
#
# The per-km engine has always priced night duty from
# default_vehicle_pricing_rules (night_charge / night_charge_type), but the
# package card could only express the midnight *return* surcharge. A 23:00
# outstation quote therefore showed no night line at all, and the booking
# charged none either.
#
# These columns make the surcharge part of the published card, so the website
# estimate, the desk quote and the booking all read the same number. Existing
# rows are backfilled from the city/platform per-km rule for their category —
# no new money appears until an admin sets or changes a value.
#
# Doc Ref: BRD Part 3 §35 (fare formula), Migration 0097 (rate card)
# ============================================================
from alembic import op
import sqlalchemy as sa

revision = "0111"
down_revision = "0110"


def upgrade() -> None:
    conn = op.get_bind()

    conn.execute(
        sa.text(
            "ALTER TABLE cab_rental_rates "
            "ADD COLUMN IF NOT EXISTS night_charge NUMERIC(12,2) NOT NULL DEFAULT 0"
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE cab_rental_rates "
            "ADD COLUMN IF NOT EXISTS night_charge_type VARCHAR(20) "
            "NOT NULL DEFAULT 'FIXED'"
        )
    )

    # Keep the type vocabulary identical to the per-km rules so the two
    # engines cannot disagree about what a "percentage" night charge means.
    conn.execute(
        sa.text(
            "DO $$ BEGIN "
            "  IF NOT EXISTS (SELECT 1 FROM pg_constraint "
            "                 WHERE conname = 'ck_cab_rental_rates_night_type' "
            "                   AND conrelid = 'cab_rental_rates'::regclass) THEN "
            "    ALTER TABLE cab_rental_rates ADD CONSTRAINT "
            "      ck_cab_rental_rates_night_type "
            "      CHECK (night_charge_type IN ('FIXED', 'PERCENTAGE', 'PER_KM')); "
            "  END IF; "
            "END $$"
        )
    )

    # Back-fill only untouched rows, so re-running after a partial failure (or
    # after an admin edits a line) never overwrites a configured surcharge.
    # OUTSTATION cards take the outstation rule; LOCAL cards (which also sell
    # airport transfers) take the local one. A class with no category link
    # stays at zero — it cannot be booked anyway until it is mapped.
    conn.execute(
        sa.text(
            """
            UPDATE cab_rental_rates AS r
               SET night_charge = d.night_charge,
                   night_charge_type = COALESCE(d.night_charge_type, 'FIXED')
              FROM default_vehicle_pricing_rules AS d
             WHERE COALESCE(r.night_charge, 0) = 0
               AND r.vehicle_category_id IS NOT NULL
               AND d.vehicle_category_id = r.vehicle_category_id
               AND d.trip_type = CASE
                     WHEN r.rental_type = 'OUTSTATION' THEN 'OUTSTATION'
                     ELSE 'LOCAL'
                   END
               AND COALESCE(d.night_charge, 0) > 0
            """
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "ALTER TABLE cab_rental_rates "
            "DROP CONSTRAINT IF EXISTS ck_cab_rental_rates_night_type"
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE cab_rental_rates DROP COLUMN IF EXISTS night_charge_type"
        )
    )
    conn.execute(
        sa.text("ALTER TABLE cab_rental_rates DROP COLUMN IF EXISTS night_charge")
    )
