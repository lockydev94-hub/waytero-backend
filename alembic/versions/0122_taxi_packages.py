"""taxi packages — fixed-route day trips with rate-card pricing

Revision ID: 0122
Revises: 0121
Create Date: 2026-12-10

Doc Ref: migration 0079_cab_routes (the corridor), 0097/0098 (rate card)
         BRD Part 3 §35-§36 (fare engine, city pricing)

A taxi package is a product the website sells as one click: Bhubaneswar →
Puri and back in a day, Bhubaneswar → Puri → Konark, and so on. The package
owns the places, the round-trip distance and the drive time. It never owns a
price — the rate card still quotes every vehicle, and the optional
`custom_price` on a linked vehicle is the desk's negotiated exception.

Seeds the first four Bhubaneswar products with road distances. The admin
editor's "Fetch from Maps" re-measures them (and fills the drive time) on the
VPS where the Google Maps key is configured; until then the seeded figures are
the same road distances the route and destination pages already publish.
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0122"
down_revision = "0121"
branch_labels = None
depends_on = None


SEEDS = [
    {
        "slug": "bhubaneswar-to-puri-taxi-package",
        "title": "Bhubaneswar to Puri day trip taxi package",
        "destination": "Puri",
        "distance_km": 63.0,
        "duration_minutes": 90,
        "sort_order": 1,
        "description": (
            "A full-day return trip from Bhubaneswar to Puri. The driver takes "
            "you to the Jagannath Temple, the beach at Swargadwar and the "
            "Raghurajpur artist village, waits while you do darshan, and brings "
            "you back the same evening. One fixed package price for the car, "
            "the driver and the distance — no meter, no re-booking between "
            "stops."
        ),
        "highlights": [
            "Jagannath Temple and the Grand Road",
            "Puri Beach and Swargadwar",
            "Raghurajpur artist village on the way back",
            "Driver waits through the day — no extra hire",
        ],
        "inclusions": [
            "Private air-conditioned car with driver",
            "Round-trip road distance from Bhubaneswar",
            "All day with the same car and driver",
            "Fuel, driver allowance and vehicle charges",
        ],
        "exclusions": [
            "Temple entry and guide charges",
            "Toll, parking and state permits where applicable",
            "Meals and personal expenses",
        ],
        "seo_title": "Bhubaneswar to Puri Taxi Package — Day Trip Fare",
        "seo_description": (
            "Book a Bhubaneswar to Puri taxi package for the day — round trip, "
            "Jagannath Temple and the beach, with upfront fares by vehicle type."
        ),
        "seo_keywords": (
            "bhubaneswar to puri taxi package, puri day trip cab, puri taxi fare, "
            "bhubaneswar puri round trip"
        ),
    },
    {
        "slug": "bhubaneswar-to-konark-taxi-package",
        "title": "Bhubaneswar to Konark day trip taxi package",
        "destination": "Konark",
        "distance_km": 66.0,
        "duration_minutes": 100,
        "sort_order": 2,
        "description": (
            "A same-day return trip from Bhubaneswar to the Sun Temple at "
            "Konark. Leave in the morning, spend the day at the temple and the "
            "Chandrabhaga beach, and be back in the city by evening. The package "
            "covers the round trip and the waiting time in one price."
        ),
        "highlights": [
            "UNESCO-listed Sun Temple",
            "Chandrabhaga beach",
            "Marine Drive on the return leg",
            "Same car and driver for the whole day",
        ],
        "inclusions": [
            "Private air-conditioned car with driver",
            "Round-trip road distance from Bhubaneswar",
            "Waiting time at Konark",
            "Fuel, driver allowance and vehicle charges",
        ],
        "exclusions": [
            "Monument entry tickets",
            "Toll, parking and state permits where applicable",
            "Meals and personal expenses",
        ],
        "seo_title": "Bhubaneswar to Konark Taxi Package — Sun Temple Day Trip",
        "seo_description": (
            "Bhubaneswar to Konark taxi package for the day: round trip to the "
            "Sun Temple and Chandrabhaga beach with upfront fares by vehicle."
        ),
        "seo_keywords": (
            "bhubaneswar to konark taxi package, konark sun temple cab, "
            "konark day trip, bhubaneswar konark round trip"
        ),
    },
    {
        "slug": "bhubaneswar-puri-konark-taxi-package",
        "title": "Bhubaneswar to Puri and Konark taxi package",
        "destination": "Puri & Konark",
        "distance_km": 90.0,
        "duration_minutes": 300,
        "sort_order": 3,
        "description": (
            "The classic coastal day: Bhubaneswar to Puri for the Jagannath "
            "Temple and the beach, then along the coast to the Sun Temple at "
            "Konark, and back to Bhubaneswar. One car, one driver and one "
            "package price for the whole loop."
        ),
        "highlights": [
            "Jagannath Temple and Puri Beach",
            "Sun Temple at Konark",
            "Coastal drive between Puri and Konark",
            "One car for the entire loop",
        ],
        "inclusions": [
            "Private air-conditioned car with driver",
            "Round-trip loop distance from Bhubaneswar",
            "All-day waiting at Puri and Konark",
            "Fuel, driver allowance and vehicle charges",
        ],
        "exclusions": [
            "Temple and monument entry charges",
            "Toll, parking and state permits where applicable",
            "Meals and personal expenses",
        ],
        "seo_title": "Bhubaneswar to Puri & Konark Taxi Package — One Day",
        "seo_description": (
            "Cover Puri and Konark in one day from Bhubaneswar. Round-trip taxi "
            "package with the Jagannath Temple, Puri beach and the Sun Temple."
        ),
        "seo_keywords": (
            "bhubaneswar puri konark taxi package, puri konark day trip, "
            "puri konark cab fare, odisha coastal day trip"
        ),
    },
    {
        "slug": "bhubaneswar-to-anugul-taxi-package",
        "title": "Bhubaneswar to Anugul day trip taxi package",
        "destination": "Anugul",
        "distance_km": 130.0,
        "duration_minutes": 180,
        "sort_order": 4,
        "description": (
            "A full-day return trip from Bhubaneswar to Anugul. The package "
            "covers the round trip on NH-55, the waiting time in town and the "
            "return the same day — useful for a factory visit, a family "
            "function or a day of work outside the city."
        ),
        "highlights": [
            "Round trip on NH-55",
            "Same car and driver for the day",
            "Waiting time in Anugul included",
            "Evening return to Bhubaneswar",
        ],
        "inclusions": [
            "Private air-conditioned car with driver",
            "Round-trip road distance from Bhubaneswar",
            "Waiting time at Anugul",
            "Fuel, driver allowance and vehicle charges",
        ],
        "exclusions": [
            "Toll, parking and state permits where applicable",
            "Meals and personal expenses",
        ],
        "seo_title": "Bhubaneswar to Anugul Taxi Package — Day Trip Fare",
        "seo_description": (
            "Bhubaneswar to Anugul taxi package for the day — round trip on "
            "NH-55 with waiting time, priced upfront by vehicle type."
        ),
        "seo_keywords": (
            "bhubaneswar to anugul taxi, anugul cab package, "
            "bhubaneswar anugul round trip, anugul taxi fare"
        ),
    },
]


def upgrade() -> None:
    conn = op.get_bind()

    conn.execute(
        sa.text(
            """
            CREATE TABLE IF NOT EXISTS taxi_packages (
                id BIGSERIAL PRIMARY KEY,
                slug VARCHAR(180) NOT NULL UNIQUE,
                title VARCHAR(200) NOT NULL DEFAULT '',

                origin_label VARCHAR(200) NOT NULL,
                destination_label VARCHAR(200) NOT NULL,
                origin_city_id BIGINT REFERENCES cities(id) ON DELETE SET NULL,
                destination_city_id BIGINT REFERENCES cities(id) ON DELETE SET NULL,
                pricing_city_id BIGINT NOT NULL REFERENCES cities(id) ON DELETE RESTRICT,

                trip_mode VARCHAR(12) NOT NULL DEFAULT 'ROUND_TRIP',
                days SMALLINT NOT NULL DEFAULT 1,
                distance_km NUMERIC(12, 2) NOT NULL,
                distance_source VARCHAR(10) NOT NULL DEFAULT 'MANUAL',
                package_km NUMERIC(12, 2) NOT NULL,
                duration_minutes BIGINT NOT NULL DEFAULT 0,

                description TEXT NOT NULL DEFAULT '',
                highlights JSONB NOT NULL DEFAULT '[]'::jsonb,
                inclusions JSONB NOT NULL DEFAULT '[]'::jsonb,
                exclusions JSONB NOT NULL DEFAULT '[]'::jsonb,
                terms_and_conditions TEXT NOT NULL DEFAULT '',

                image_url TEXT,
                seo_title VARCHAR(200) NOT NULL DEFAULT '',
                seo_description VARCHAR(400) NOT NULL DEFAULT '',
                seo_keywords TEXT NOT NULL DEFAULT '',

                is_active BOOLEAN NOT NULL DEFAULT FALSE,
                sort_order SMALLINT NOT NULL DEFAULT 0,
                created_by VARCHAR(100),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
    )

    conn.execute(
        sa.text(
            """
            CREATE INDEX IF NOT EXISTS idx_taxi_packages_public
                ON taxi_packages (sort_order, id) WHERE is_active
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE INDEX IF NOT EXISTS idx_taxi_packages_pricing_city
                ON taxi_packages (pricing_city_id)
            """
        )
    )

    conn.execute(
        sa.text(
            """
            CREATE TABLE IF NOT EXISTS taxi_package_vehicles (
                package_id BIGINT NOT NULL
                    REFERENCES taxi_packages(id) ON DELETE CASCADE,
                vehicle_category_id BIGINT NOT NULL
                    REFERENCES vehicle_categories(id) ON DELETE CASCADE,
                custom_price NUMERIC(12, 2),
                PRIMARY KEY (package_id, vehicle_category_id)
            )
            """
        )
    )

    # ── Seed the first Bhubaneswar products ───────────────────────────────
    origin_city_id = conn.execute(
        sa.text("SELECT id FROM cities WHERE name ILIKE 'Bhubaneswar' LIMIT 1")
    ).scalar()
    if origin_city_id is None:
        origin_city_id = conn.execute(
            sa.text("SELECT id FROM cities ORDER BY id LIMIT 1")
        ).scalar()
    if origin_city_id is None:
        # No city rows at all — the tables are created, nothing to seed.
        return

    for seed in SEEDS:
        destination_city_id = conn.execute(
            sa.text("SELECT id FROM cities WHERE name ILIKE :name LIMIT 1"),
            {"name": seed["destination"]},
        ).scalar()
        package_km = round(seed["distance_km"] * 2, 1)
        package_id = conn.execute(
            sa.text(
                """
                INSERT INTO taxi_packages (
                    slug, title, origin_label, destination_label,
                    origin_city_id, destination_city_id, pricing_city_id,
                    trip_mode, days, distance_km, distance_source, package_km,
                    duration_minutes, description, highlights, inclusions,
                    exclusions, terms_and_conditions,
                    seo_title, seo_description, seo_keywords,
                    is_active, sort_order
                ) VALUES (
                    :slug, :title, 'Bhubaneswar', :destination,
                    :origin_city_id, :destination_city_id, :origin_city_id,
                    'ROUND_TRIP', 1, :distance_km, 'MANUAL', :package_km,
                    :duration_minutes, :description,
                    CAST(:highlights AS jsonb), CAST(:inclusions AS jsonb),
                    CAST(:exclusions AS jsonb), :terms,
                    :seo_title, :seo_description, :seo_keywords,
                    TRUE, :sort_order
                )
                ON CONFLICT (slug) DO NOTHING
                RETURNING id
                """
            ),
            {
                **seed,
                "package_km": package_km,
                "origin_city_id": origin_city_id,
                "destination_city_id": destination_city_id,
                "highlights": json.dumps(seed["highlights"]),
                "inclusions": json.dumps(seed["inclusions"]),
                "exclusions": json.dumps(seed["exclusions"]),
                "terms": (
                    "Fares are for the car and driver for the day. Tolls, parking "
                    "and state permits are extra unless stated. The package covers "
                    "the round-trip distance shown; extra kilometres are billed at "
                    "the vehicle's published extra-km rate."
                ),
            },
        ).scalar()

        # ON CONFLICT DO NOTHING returns no id on a re-run; resolve the existing
        # row so vehicle links are still back-filled idempotently.
        if package_id is None:
            package_id = conn.execute(
                sa.text("SELECT id FROM taxi_packages WHERE slug = :slug"),
                {"slug": seed["slug"]},
            ).scalar()
        if package_id is None:
            continue

        conn.execute(
            sa.text(
                """
                INSERT INTO taxi_package_vehicles (package_id, vehicle_category_id)
                SELECT :package_id, vc.id
                FROM vehicle_categories vc
                WHERE vc.is_active
                ON CONFLICT (package_id, vehicle_category_id) DO NOTHING
                """
            ),
            {"package_id": package_id},
        )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS taxi_package_vehicles")
    op.execute("DROP TABLE IF EXISTS taxi_packages")
