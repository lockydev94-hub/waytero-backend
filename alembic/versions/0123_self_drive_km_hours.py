"""self-drive — included km / hours and extra-km pricing

The original V1 shipped with unlimited kilometres. The owner's policy is now
the industry norm: every 24-hour rental day includes a km allowance (200 km
by default) and a fixed number of hours (24); kilometres and hours beyond the
allowance are billed at the car's own per-km / per-hour rate.

  * ``self_drive_cars``     included_km_per_day, extra_km_rate,
                            included_hours_per_day
  * ``self_drive_bookings`` the same three, snapshotted at booking time, plus
                            extra_km and extra_km_amount written when the
                            office closes the bill.

Existing cars keep their admin-edited day and hour rates; only the new km
rate is seeded per car. Existing bookings are back-filled from their car, or
from the 200 km / 24 h default when the car has since been deleted.

Revision: 0123  (down_revision: 0122)
Doc Ref: Docs/01_Business_Requirements/SELF_DRIVE_CAR_RENTAL_V1.md
"""

import sqlalchemy as sa
from alembic import op

revision = "0123"
down_revision = "0122"
branch_labels = None
depends_on = None


# Per-km rate by car class. Day/hour rates are deliberately left untouched:
# the office has already priced those in the dashboard.
_EXTRA_KM_RATE = {
    "5-seater": 12,
    "7-seater": 18,
    "hyundai-verna": 15,
    "maruti-xl6": 16,
    "maruti-grand-vitara": 14,
    "mahindra-thar-3-door": 20,
}

_OLD_KM_TERM = (
    "3. Kilometres are not limited and no per-kilometre charge applies. "
    "Travel outside Odisha requires the partner's written approval before the trip."
)
_NEW_KM_TERM = (
    "3. Each rental day includes 200 km and 24 hours. Kilometres beyond the "
    "daily allowance are charged at the car's per-kilometre rate, and each "
    "extra hour beyond the rental day at the car's hourly rate. Travel outside "
    "Odisha requires the partner's written approval before the trip."
)


def upgrade() -> None:
    conn = op.get_bind()

    # ── Car rate card ──────────────────────────────────────────────────────
    conn.execute(
        sa.text(
            "ALTER TABLE self_drive_cars "
            "ADD COLUMN IF NOT EXISTS included_km_per_day INTEGER NOT NULL DEFAULT 200"
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE self_drive_cars "
            "ADD COLUMN IF NOT EXISTS extra_km_rate NUMERIC(12, 2) NOT NULL DEFAULT 12"
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE self_drive_cars "
            "ADD COLUMN IF NOT EXISTS included_hours_per_day INTEGER NOT NULL DEFAULT 24"
        )
    )

    for slug, rate in _EXTRA_KM_RATE.items():
        conn.execute(
            sa.text(
                "UPDATE self_drive_cars SET extra_km_rate = :rate, "
                "updated_at = NOW() WHERE slug = :slug"
            ),
            {"rate": rate, "slug": slug},
        )

    # ── Booking snapshot + bill lines ──────────────────────────────────────
    conn.execute(
        sa.text(
            "ALTER TABLE self_drive_bookings "
            "ADD COLUMN IF NOT EXISTS included_km_per_day INTEGER NOT NULL DEFAULT 200"
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE self_drive_bookings "
            "ADD COLUMN IF NOT EXISTS extra_km_rate NUMERIC(12, 2) NOT NULL DEFAULT 0"
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE self_drive_bookings "
            "ADD COLUMN IF NOT EXISTS included_hours_per_day INTEGER "
            "NOT NULL DEFAULT 24"
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE self_drive_bookings "
            "ADD COLUMN IF NOT EXISTS extra_km NUMERIC(12, 2) NOT NULL DEFAULT 0"
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE self_drive_bookings "
            "ADD COLUMN IF NOT EXISTS extra_km_amount NUMERIC(12, 2) NOT NULL DEFAULT 0"
        )
    )

    # Back-fill existing rentals from the car they were booked against.
    conn.execute(
        sa.text(
            """
            UPDATE self_drive_bookings b
               SET included_km_per_day = COALESCE(c.included_km_per_day, 200),
                   extra_km_rate = COALESCE(c.extra_km_rate, 12),
                   included_hours_per_day = COALESCE(c.included_hours_per_day, 24)
              FROM self_drive_cars c
             WHERE c.id = b.self_drive_car_id
            """
        )
    )

    # ── Admin-editable defaults for new cars ───────────────────────────────
    for key, value, description in (
        (
            "SELF_DRIVE_DEFAULT_INCLUDED_KM",
            "200",
            "Kilometres included in every self-drive rental day by default.",
        ),
        (
            "SELF_DRIVE_DEFAULT_EXTRA_KM_RATE",
            "12",
            "Default per-km charge beyond the included allowance.",
        ),
        (
            "SELF_DRIVE_DEFAULT_INCLUDED_HOURS",
            "24",
            "Hours included in every self-drive rental day by default.",
        ),
    ):
        conn.execute(
            sa.text(
                """
                INSERT INTO system_configurations
                    (config_key, config_value, description, updated_at)
                VALUES (:key, :value, :description, NOW())
                ON CONFLICT (config_key) DO NOTHING
                """
            ),
            {"key": key, "value": value, "description": description},
        )

    # ── Customer-facing terms ──────────────────────────────────────────────
    # Only rewrites the sentence the seed wrote; an edited agreement is kept.
    # The same sentence sits on each car's own terms, which the admin quote
    # prints, so both copies are rewritten.
    terms_params = {
        "old": _OLD_KM_TERM,
        "new": _NEW_KM_TERM,
        "pattern": "%Kilometres are not limited%",
    }
    conn.execute(
        sa.text(
            "UPDATE system_configurations "
            "SET config_value = REPLACE(config_value, :old, :new), updated_at = NOW() "
            "WHERE config_key = 'SELF_DRIVE_TERMS' AND config_value LIKE :pattern"
        ),
        terms_params,
    )
    conn.execute(
        sa.text(
            "UPDATE self_drive_cars "
            "SET terms = REPLACE(terms, :old, :new), updated_at = NOW() "
            "WHERE terms LIKE :pattern"
        ),
        terms_params,
    )


def downgrade() -> None:
    conn = op.get_bind()
    for key in (
        "SELF_DRIVE_DEFAULT_INCLUDED_KM",
        "SELF_DRIVE_DEFAULT_EXTRA_KM_RATE",
        "SELF_DRIVE_DEFAULT_INCLUDED_HOURS",
    ):
        conn.execute(
            sa.text("DELETE FROM system_configurations WHERE config_key = :key"),
            {"key": key},
        )
    conn.execute(
        sa.text("ALTER TABLE self_drive_bookings DROP COLUMN IF EXISTS extra_km_amount")
    )
    conn.execute(
        sa.text("ALTER TABLE self_drive_bookings DROP COLUMN IF EXISTS extra_km")
    )
    conn.execute(
        sa.text(
            "ALTER TABLE self_drive_bookings "
            "DROP COLUMN IF EXISTS included_hours_per_day"
        )
    )
    conn.execute(
        sa.text("ALTER TABLE self_drive_bookings DROP COLUMN IF EXISTS extra_km_rate")
    )
    conn.execute(
        sa.text(
            "ALTER TABLE self_drive_bookings "
            "DROP COLUMN IF EXISTS included_km_per_day"
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE self_drive_cars DROP COLUMN IF EXISTS included_hours_per_day"
        )
    )
    conn.execute(
        sa.text("ALTER TABLE self_drive_cars DROP COLUMN IF EXISTS extra_km_rate")
    )
    conn.execute(
        sa.text("ALTER TABLE self_drive_cars DROP COLUMN IF EXISTS included_km_per_day")
    )
    terms_params = {
        "old": _OLD_KM_TERM,
        "new": _NEW_KM_TERM,
        "pattern": "%Each rental day includes 200 km%",
    }
    conn.execute(
        sa.text(
            "UPDATE system_configurations "
            "SET config_value = REPLACE(config_value, :new, :old), updated_at = NOW() "
            "WHERE config_key = 'SELF_DRIVE_TERMS' AND config_value LIKE :pattern"
        ),
        terms_params,
    )
    conn.execute(
        sa.text(
            "UPDATE self_drive_cars "
            "SET terms = REPLACE(terms, :new, :old), updated_at = NOW() "
            "WHERE terms LIKE :pattern"
        ),
        terms_params,
    )
