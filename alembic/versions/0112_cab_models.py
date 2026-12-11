"""0112 — cab model master, per-car website listings

Doc Ref: Docs/01_Business_Requirements/SUPPLIER_CAB_PRICE_MASTER_V1.md §1
         BRD Part 3 §35-36 (fare engine, city pricing)

The rate card sells 16 supplier classes (SEDAN, MUV, …). The website listed
those classes, so three distinct cars appeared as one "Sedan" row with a
subtitle. This migration introduces the car itself:

  ``cab_models`` — one row per model, linked to
    * ``vehicle_categories`` — the bookable fleet category, and
    * ``vehicle_class``      — the rate-card class whose packages price it.

  A model carries the presentation data the listing needs: image, icon, a
  short description, feature bullets, seating/luggage, SEO fields and order.
  It deliberately carries no price: the rate class is the one price source, so
  a Swift Dzire and a Honda Amaze inherit the Sedan card rather than drifting
  from it. An admin can later split a car into its own rate class if its price
  must differ.

  ``cab_bookings.cab_model_id`` — what the customer actually picked, nullable
  for existing bookings and for category-only (per-km) bookings.

Seed: the models already named on the supplier sheet (17 cars across 16
classes) are inserted inactive-data-complete except media/SEO, which the admin
fills in. Idempotent — ON CONFLICT (slug) DO NOTHING, so re-running never
overwrites an edited row.
"""

from alembic import op
import sqlalchemy as sa

revision = "0112"
down_revision = "0111"
branch_labels = None
depends_on = None


# (rate class, category name, [models], seats)
_CLASSES = (
    ("SEDAN", "SEDAN", ["Swift Dzire", "Hyundai Aura", "Honda Amaze"], 4),
    (
        "MUV",
        "MUV",
        [
            "Maruti Ertiga",
            "Toyota Rumion",
            "Mahindra Bolero",
            "Chevrolet Tavera",
        ],
        7,
    ),
    ("PREMIUM_MUV", "MUV", ["Kia Carens"], 7),
    ("SUV", "SUV", ["Toyota Innova Crysta"], 6),
    ("URBANIA_13D", "TEMPO_TRAVELLER", ["Force Urbania 13+D"], 13),
    ("URBANIA_16D", "TEMPO_TRAVELLER", ["Force Urbania 16+D"], 16),
    ("TRAVELLER_13D", "TEMPO_TRAVELLER", ["Force Tempo Traveller 13+D"], 13),
    ("TRAVELLER_17D", "TEMPO_TRAVELLER", ["Force Tempo Traveller 17+D"], 17),
    ("TRAVELLER_20D", "TEMPO_TRAVELLER", ["Force Tempo Traveller 20+D"], 20),
    ("TRAVELLER_25D", "TEMPO_TRAVELLER", ["Force Tempo Traveller 25+D"], 25),
    ("SML_BUS_13D", "MINI_BUS", ["SML Bus 13+D"], 13),
    ("SML_BUS_19D", "MINI_BUS", ["SML Bus 19+D"], 19),
    ("SML_BUS_28D", "MINI_BUS", ["SML Bus 28+D"], 28),
    ("SML_BUS_38D", "MINI_BUS", ["SML Bus 38+D"], 38),
    ("AC_BUS_40D", "MINI_BUS", ["AC Bus 2/2 Pushback 40+D"], 40),
    ("AC_BUS_50D", "MINI_BUS", ["AC Bus 2/3 Non-Pushback 50/55+D"], 50),
)

_SEO_KEYWORDS = {
    "SEDAN": "sedan cab, sedan taxi, comfortable cab",
    "MUV": "muv cab, 7 seater cab, family cab",
    "TEMPO_TRAVELLER": "tempo traveller, group cab, 13 seater cab",
    "MINI_BUS": "mini bus, group travel bus, ac bus",
    "SUV": "suv cab, innova crysta, premium cab",
}


def _slug(name: str) -> str:
    out = name.lower().replace("+", "").replace("/", " ")
    cleaned = "".join(ch if ch.isalnum() else "-" for ch in out)
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned.strip("-")


def upgrade() -> None:
    conn = op.get_bind()

    conn.execute(
        sa.text(
            """
            CREATE TABLE IF NOT EXISTS cab_models (
                id                  BIGSERIAL PRIMARY KEY,
                vehicle_category_id BIGINT NOT NULL
                    REFERENCES vehicle_categories(id) ON DELETE CASCADE,
                vehicle_class       VARCHAR(40) NOT NULL,
                name                VARCHAR(120) NOT NULL,
                slug                VARCHAR(160) NOT NULL UNIQUE,
                seating_capacity    INTEGER,
                luggage_capacity    INTEGER,
                description         TEXT,
                image_url           TEXT,
                icon_url            TEXT,
                features            JSONB NOT NULL DEFAULT '[]'::jsonb,
                seo_title           VARCHAR(120),
                seo_description     VARCHAR(320),
                seo_keywords        VARCHAR(500),
                display_order       INTEGER NOT NULL DEFAULT 0,
                is_featured         BOOLEAN NOT NULL DEFAULT FALSE,
                is_active           BOOLEAN NOT NULL DEFAULT TRUE,
                created_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
                updated_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
            )
            """
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS ix_cab_models_category "
            "ON cab_models (vehicle_category_id)"
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS ix_cab_models_class "
            "ON cab_models (vehicle_class)"
        )
    )

    conn.execute(
        sa.text(
            """
            ALTER TABLE cab_bookings
                ADD COLUMN IF NOT EXISTS cab_model_id BIGINT
                    REFERENCES cab_models(id) ON DELETE SET NULL
            """
        )
    )

    # A partner's physical car points at the master model, so platform
    # availability can be read per listed car rather than per broad category.
    conn.execute(
        sa.text(
            """
            ALTER TABLE vehicles
                ADD COLUMN IF NOT EXISTS cab_model_id BIGINT
                    REFERENCES cab_models(id) ON DELETE SET NULL
            """
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS ix_vehicles_cab_model "
            "ON vehicles (cab_model_id)"
        )
    )

    # Seed the cars named on the supplier sheet. Category is resolved by name
    # against the table 0098 already mapped, so a renamed category cannot
    # silently attach models to the wrong fleet class.
    insert = sa.text(
        """
        INSERT INTO cab_models (
            vehicle_category_id, vehicle_class, name, slug,
            seating_capacity, display_order, seo_keywords
        )
        SELECT c.id, :vehicle_class, :name, :slug,
               :seats, :display_order, :seo_keywords
          FROM vehicle_categories c
         WHERE LOWER(c.category_name) = LOWER(:category_name)
        ON CONFLICT (slug) DO NOTHING
        """
    )
    for order, (vehicle_class, category_name, models, seats) in enumerate(
        _CLASSES, start=1
    ):
        for model in models:
            conn.execute(
                insert,
                {
                    "vehicle_class": vehicle_class,
                    "category_name": category_name,
                    "name": model,
                    "slug": _slug(model),
                    "seats": seats,
                    "display_order": order,
                    "seo_keywords": _SEO_KEYWORDS.get(category_name),
                },
            )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("ALTER TABLE vehicles DROP COLUMN IF EXISTS cab_model_id"))
    conn.execute(sa.text("ALTER TABLE cab_bookings DROP COLUMN IF EXISTS cab_model_id"))
    conn.execute(sa.text("DROP TABLE IF EXISTS cab_models"))
