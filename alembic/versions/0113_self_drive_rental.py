"""self-drive car rental — cars, bookings, inspections

Adds a product that is deliberately separate from Cab Rent (chauffeur-driven
DAILY packages priced from ``cab_rental_rates``):

  * ``self_drive_cars``        sellable car master + per-day price/deposit
  * ``self_drive_bookings``    the rental lifecycle (KYC → assign → hand-over →
                               return → bill → settle)
  * ``self_drive_inspections`` hand-over / return proof (odometer, fuel, photos)
  * ``vehicles.is_self_drive`` and ``vehicles.self_drive_car_id`` so a physical
    partner car can serve self-drive bookings

Billing is by time only (owner decision): no included-km allowance and no
extra-km line. Security deposit defaults to ₹5,000 and is editable per car.

Revision: 0113  (down_revision: 0112)
Doc Ref: Docs/01_Business_Requirements/SELF_DRIVE_CAR_RENTAL_V1.md
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0113"
down_revision = "0112"
branch_labels = None
depends_on = None


_CARS = (
    # (name, slug, seats, transmission, fuel, per_day_price, display_order,
    #  features)
    (
        "5 Seater",
        "5-seater",
        5,
        "MANUAL",
        "PETROL",
        2000,
        10,
        ["Air conditioning", "Music system", "5 seats"],
    ),
    (
        "7 Seater",
        "7-seater",
        7,
        "MANUAL",
        "DIESEL",
        3800,
        20,
        ["Air conditioning", "Music system", "7 seats"],
    ),
    (
        "Hyundai Verna",
        "hyundai-verna",
        5,
        "AUTOMATIC",
        "PETROL",
        2600,
        30,
        ["Air conditioning", "Automatic", "Petrol"],
    ),
    (
        "Maruti XL6",
        "maruti-xl6",
        6,
        "MANUAL",
        "PETROL",
        2800,
        40,
        ["Air conditioning", "6 seats", "Petrol"],
    ),
    (
        "Maruti Grand Vitara",
        "maruti-grand-vitara",
        5,
        "AUTOMATIC",
        "PETROL",
        2000,
        50,
        ["Air conditioning", "SUV", "Automatic"],
    ),
    (
        "Mahindra Thar 3-Door",
        "mahindra-thar-3-door",
        4,
        "MANUAL",
        "DIESEL",
        3500,
        60,
        ["4x4", "Air conditioning", "4 seats"],
    ),
)

_TERMS = (
    "SELF-DRIVE RENTAL TERMS\n"
    "1. The hirer must be at least 21 years old and hold a valid Indian "
    "driving licence issued at least one year before the rental start. A "
    "government photo ID is required for verification at hand-over; originals "
    "are verified and returned.\n"
    "2. The rental is charged per 24-hour day, starting at hand-over. A part "
    "day is charged as a full day. Late return is charged at the car's hourly "
    "rate.\n"
    "3. Kilometres are not limited and no per-kilometre charge applies. Travel "
    "outside Odisha requires the partner's written approval before the trip.\n"
    "4. A refundable security deposit is collected at hand-over against "
    "damage, challans, fuel shortfall and other liabilities. It is refunded "
    "after the car is returned and inspected, less any amount owed.\n"
    "5. Fuel is same-to-same: return the car at the fuel level recorded at "
    "hand-over. A shortfall is charged at actual cost plus a refuelling fee.\n"
    "6. Tolls, parking and traffic challans during the rental are the hirer's "
    "liability, including challans that reach the partner after the return.\n"
    "7. The car must not be used for racing, off-road driving (except the "
    "Thar on marked trails), driving under the influence, commercial "
    "carriage, sub-letting or any unlawful purpose.\n"
    "8. The car carries the insurance required by law. The hirer is liable "
    "for damage beyond insurance cover and for the insurance excess.\n"
    "9. Extensions are subject to availability and must be requested before "
    "the return time; an unauthorised extension is charged at the late-return "
    "rate.\n"
    "10. The car is handed over after a joint inspection (photos, odometer, "
    "fuel, accessories) and must be returned for the same joint inspection.\n"
)


def upgrade() -> None:
    conn = op.get_bind()

    # ── Sellable car master ────────────────────────────────────────────────
    conn.execute(
        sa.text(
            """
            CREATE TABLE IF NOT EXISTS self_drive_cars (
                id                  BIGSERIAL PRIMARY KEY,
                name                VARCHAR(120) NOT NULL,
                slug                VARCHAR(160) NOT NULL UNIQUE,
                brand               VARCHAR(80),
                model_year          INTEGER,
                vehicle_category_id BIGINT REFERENCES vehicle_categories(id)
                                        ON DELETE SET NULL,
                seating_capacity    INTEGER,
                transmission        VARCHAR(20) NOT NULL DEFAULT 'MANUAL',
                fuel_type           VARCHAR(30),
                luggage_capacity    INTEGER,
                description         TEXT,
                per_day_price       NUMERIC(12, 2) NOT NULL,
                extra_hour_rate     NUMERIC(12, 2) NOT NULL DEFAULT 0,
                security_deposit    NUMERIC(12, 2) NOT NULL DEFAULT 5000,
                minimum_days        INTEGER NOT NULL DEFAULT 1,
                advance_percent     NUMERIC(5, 2) NOT NULL DEFAULT 100,
                city_id             BIGINT REFERENCES cities(id),
                image_url           TEXT,
                gallery             JSONB NOT NULL DEFAULT '[]'::jsonb,
                features            JSONB NOT NULL DEFAULT '[]'::jsonb,
                terms               TEXT,
                seo_title           VARCHAR(120),
                seo_description     VARCHAR(320),
                seo_keywords        VARCHAR(500),
                display_order       INTEGER NOT NULL DEFAULT 0,
                is_featured         BOOLEAN NOT NULL DEFAULT FALSE,
                is_active           BOOLEAN NOT NULL DEFAULT TRUE,
                created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS idx_self_drive_cars_city "
            "ON self_drive_cars (city_id, is_active)"
        )
    )

    # ── Booking lifecycle ──────────────────────────────────────────────────
    conn.execute(
        sa.text(
            """
            CREATE TABLE IF NOT EXISTS self_drive_bookings (
                id                    BIGSERIAL PRIMARY KEY,
                uuid                  UUID NOT NULL UNIQUE,
                booking_number        VARCHAR(100) NOT NULL UNIQUE,
                master_booking_id     BIGINT NOT NULL
                                        REFERENCES master_bookings(id)
                                        ON DELETE CASCADE,
                customer_id           BIGINT NOT NULL REFERENCES customers(id),
                self_drive_car_id     BIGINT REFERENCES self_drive_cars(id)
                                        ON DELETE SET NULL,
                vehicle_id            BIGINT REFERENCES vehicles(id)
                                        ON DELETE SET NULL,
                partner_id            BIGINT REFERENCES partners(id),
                city_id               BIGINT REFERENCES cities(id),
                pickup_branch         TEXT,
                pickup_at             TIMESTAMPTZ NOT NULL,
                return_due_at         TIMESTAMPTZ NOT NULL,
                handed_over_at        TIMESTAMPTZ,
                returned_at           TIMESTAMPTZ,
                days                  INTEGER NOT NULL DEFAULT 1,
                status                VARCHAR(40) NOT NULL
                                        DEFAULT 'PENDING_PAYMENT',
                per_day_price         NUMERIC(12, 2) NOT NULL,
                extra_hour_rate       NUMERIC(12, 2) NOT NULL DEFAULT 0,
                security_deposit      NUMERIC(12, 2) NOT NULL DEFAULT 0,
                rental_amount         NUMERIC(12, 2) NOT NULL DEFAULT 0,
                addon_amount          NUMERIC(12, 2) NOT NULL DEFAULT 0,
                extra_hour_amount     NUMERIC(12, 2) NOT NULL DEFAULT 0,
                late_hours            NUMERIC(6, 2) NOT NULL DEFAULT 0,
                fuel_shortfall_amount NUMERIC(12, 2) NOT NULL DEFAULT 0,
                damage_amount         NUMERIC(12, 2) NOT NULL DEFAULT 0,
                cleaning_amount       NUMERIC(12, 2) NOT NULL DEFAULT 0,
                challan_amount        NUMERIC(12, 2) NOT NULL DEFAULT 0,
                other_amount          NUMERIC(12, 2) NOT NULL DEFAULT 0,
                discount_amount       NUMERIC(12, 2) NOT NULL DEFAULT 0,
                final_amount          NUMERIC(12, 2) NOT NULL DEFAULT 0,
                paid_amount           NUMERIC(12, 2) NOT NULL DEFAULT 0,
                deposit_held          NUMERIC(12, 2) NOT NULL DEFAULT 0,
                deposit_refunded      NUMERIC(12, 2) NOT NULL DEFAULT 0,
                deposit_forfeited     NUMERIC(12, 2) NOT NULL DEFAULT 0,
                platform_commission   NUMERIC(12, 2) NOT NULL DEFAULT 0,
                partner_payout        NUMERIC(12, 2) NOT NULL DEFAULT 0,
                gst_rate              NUMERIC(5, 2) NOT NULL DEFAULT 0,
                gst_amount            NUMERIC(12, 2) NOT NULL DEFAULT 0,
                is_tax_invoice        BOOLEAN NOT NULL DEFAULT FALSE,
                customer_notes        TEXT,
                internal_notes        TEXT,
                kyc_status            VARCHAR(20) NOT NULL DEFAULT 'PENDING',
                kyc_documents         JSONB NOT NULL DEFAULT '[]'::jsonb,
                kyc_verified_at       TIMESTAMPTZ,
                kyc_verified_by_user_id UUID REFERENCES users(id),
                rate_snapshot         JSONB,
                terms_snapshot        TEXT,
                cancel_reason         TEXT,
                cancelled_at          TIMESTAMPTZ,
                cancelled_by_user_id  UUID REFERENCES users(id),
                settled_at            TIMESTAMPTZ,
                settled_by_user_id    UUID REFERENCES users(id),
                settlement_reference  VARCHAR(120),
                created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS idx_self_drive_bookings_status "
            "ON self_drive_bookings (status, pickup_at)"
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS idx_self_drive_bookings_partner "
            "ON self_drive_bookings (partner_id, status)"
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS idx_self_drive_bookings_customer "
            "ON self_drive_bookings (customer_id, created_at DESC)"
        )
    )

    # ── Hand-over / return proof ───────────────────────────────────────────
    conn.execute(
        sa.text(
            """
            CREATE TABLE IF NOT EXISTS self_drive_inspections (
                id                    BIGSERIAL PRIMARY KEY,
                booking_id            BIGINT NOT NULL
                                        REFERENCES self_drive_bookings(id)
                                        ON DELETE CASCADE,
                kind                  VARCHAR(20) NOT NULL,
                odometer_km           NUMERIC(12, 2),
                fuel_percent          INTEGER,
                photos                JSONB NOT NULL DEFAULT '[]'::jsonb,
                damage_notes          TEXT,
                accessories           JSONB NOT NULL DEFAULT '[]'::jsonb,
                checklist             JSONB NOT NULL DEFAULT '[]'::jsonb,
                customer_otp_verified BOOLEAN NOT NULL DEFAULT FALSE,
                recorded_by_user_id   UUID REFERENCES users(id),
                recorded_by_role      VARCHAR(20),
                recorded_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS idx_self_drive_inspections_booking "
            "ON self_drive_inspections (booking_id, kind)"
        )
    )

    # ── Physical fleet link ────────────────────────────────────────────────
    conn.execute(
        sa.text(
            "ALTER TABLE vehicles "
            "ADD COLUMN IF NOT EXISTS is_self_drive BOOLEAN NOT NULL DEFAULT FALSE"
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE vehicles ADD COLUMN IF NOT EXISTS self_drive_car_id BIGINT "
            "REFERENCES self_drive_cars(id) ON DELETE SET NULL"
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS idx_vehicles_self_drive "
            "ON vehicles (self_drive_car_id, is_self_drive)"
        )
    )

    # ── Seed the partner's customer price list (Bhubaneswar only) ──────────
    city_id = conn.execute(
        sa.text("SELECT id FROM cities WHERE name ILIKE 'Bhubaneswar' LIMIT 1")
    ).scalar()

    for (
        name,
        slug,
        seats,
        transmission,
        fuel,
        price,
        order,
        features,
    ) in _CARS:
        conn.execute(
            sa.text(
                """
                INSERT INTO self_drive_cars (
                    name, slug, seating_capacity, transmission, fuel_type,
                    per_day_price, extra_hour_rate, security_deposit,
                    minimum_days, city_id, features, terms, display_order,
                    is_active
                ) VALUES (
                    :name, :slug, :seats, :transmission, :fuel,
                    :price, :hour_rate, 5000,
                    1, :city_id, CAST(:features AS jsonb), :terms, :order,
                    TRUE
                )
                ON CONFLICT (slug) DO NOTHING
                """
            ),
            {
                "name": name,
                "slug": slug,
                "seats": seats,
                "transmission": transmission,
                "fuel": fuel,
                "price": price,
                "hour_rate": round(price / 24, 2),
                "city_id": city_id,
                "features": json.dumps(features),
                "terms": _TERMS,
                "order": order,
            },
        )

    # ── Extend the payment ledger to carry custody money ───────────────────
    # The security deposit is not rental revenue: it is held against damage,
    # fuel and challans and then refunded. Storing it as FULL_PAYMENT or
    # BALANCE_PAYMENT would count custody as income in every payment report,
    # so the ledger gets its own types instead.
    conn.execute(
        sa.text("ALTER TABLE payments DROP CONSTRAINT IF EXISTS ck_payments_type")
    )
    conn.execute(
        sa.text(
            """
            ALTER TABLE payments ADD CONSTRAINT ck_payments_type CHECK (
                payment_type IS NULL OR payment_type IN (
                    'ADVANCE', 'FULL_PAYMENT', 'BALANCE_PAYMENT',
                    'WALLET_RECHARGE', 'SECURITY_DEPOSIT', 'DEPOSIT_REFUND',
                    'DAMAGE_RECOVERY'
                )
            )
            """
        )
    )

    # ── Runtime configuration (admin-editable) ─────────────────────────────
    for key, value, description in (
        (
            "SELF_DRIVE_ENABLED",
            "true",
            "Master switch for self-drive car rental.",
        ),
        (
            "SELF_DRIVE_DEFAULT_DEPOSIT",
            "5000",
            "Default refundable security deposit when a car has none set.",
        ),
        (
            "SELF_DRIVE_MIN_AGE",
            "21",
            "Minimum hirer age for self-drive rentals.",
        ),
        (
            "SELF_DRIVE_ADVANCE_PERCENT",
            "100",
            "Percentage of the rental collected before hand-over.",
        ),
        (
            "SELF_DRIVE_TERMS",
            _TERMS,
            "Rental agreement shown to the customer and printed on the booking.",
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


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "DELETE FROM payments WHERE payment_type IN "
            "('SECURITY_DEPOSIT', 'DEPOSIT_REFUND', 'DAMAGE_RECOVERY')"
        )
    )
    conn.execute(
        sa.text("ALTER TABLE payments DROP CONSTRAINT IF EXISTS ck_payments_type")
    )
    conn.execute(
        sa.text(
            """
            ALTER TABLE payments ADD CONSTRAINT ck_payments_type CHECK (
                payment_type IS NULL OR payment_type IN (
                    'ADVANCE', 'FULL_PAYMENT', 'BALANCE_PAYMENT', 'WALLET_RECHARGE'
                )
            )
            """
        )
    )
    for key in (
        "SELF_DRIVE_ENABLED",
        "SELF_DRIVE_DEFAULT_DEPOSIT",
        "SELF_DRIVE_MIN_AGE",
        "SELF_DRIVE_ADVANCE_PERCENT",
        "SELF_DRIVE_TERMS",
    ):
        conn.execute(
            sa.text("DELETE FROM system_configurations WHERE config_key = :key"),
            {"key": key},
        )
    conn.execute(sa.text("DROP INDEX IF EXISTS idx_vehicles_self_drive"))
    conn.execute(
        sa.text("ALTER TABLE vehicles DROP COLUMN IF EXISTS self_drive_car_id")
    )
    conn.execute(sa.text("ALTER TABLE vehicles DROP COLUMN IF EXISTS is_self_drive"))
    conn.execute(sa.text("DROP TABLE IF EXISTS self_drive_inspections"))
    conn.execute(sa.text("DROP TABLE IF EXISTS self_drive_bookings"))
    conn.execute(sa.text("DROP TABLE IF EXISTS self_drive_cars"))
