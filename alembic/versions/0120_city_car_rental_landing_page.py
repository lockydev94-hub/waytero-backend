"""car-rental landing page type + Bhubaneswar keyword pages

Search demand splits into intents that already have an honest page and one
that does not. "Taxi service in Bhubaneswar", "cab in Bhubaneswar",
"Bhubaneswar airport taxi", "outstation cab Bhubaneswar" and "tour package
Bhubaneswar" are covered by /cab-booking-in-bhubaneswar, the airport place
page, /cabs/outstation and /tour-packages-in-*. "Car rental in Bhubaneswar
with driver" / "hire cab in Bhubaneswar" has no page that quotes an hourly,
chauffeur-driven package — /self-drive is a different product (no driver),
and the taxi page only mentions local hire in passing.

So this migration adds one page type, `CITY_CAR_RENTAL` (`/car-rental-in-
{city}`), and seeds Bhubaneswar's page from the live rental rate card. It is
the same CAB vertical and the same fare matrix as the cab page; only the
intent, copy, CTA (DAILY hire) and SEO target differ. Keyword pages are
provisioned only for cities whose CITY_CABS page is already published, so no
city gets a car-rental URL before it has a cab page.

The seeded page ships published because every number on it is read live from
`cab_rental_rates` (LOCAL 5h/50km upwards, DAILY 12h/100km, OUTSTATION), the
same card checkout charges. Copy never hardcodes a rupee figure.

Also in this migration, three metadata retargets guarded on their previous
values (so an admin edit is never clobbered, and re-running is a no-op):

  * taxi page title gains the "Best" modifier and "hire" wording the query
    set uses, without dropping "Airport & Outstation";
  * the airport place page now says "Bhubaneswar Airport Taxi" — the phrase
    travellers actually type — instead of only "Biju Patnaik Airport Cab";
  * the Bhubaneswar tour page keywords pick up sightseeing/package variants.

No cannibalising pages are created for the other clusters: one strong page per
intent, which is what the existing coverage audit showed was missing only for
car rental.

Revision: 0120  (down_revision: 0119)
Doc Ref: Migration 0069_landing_pages; 0070_places; 0116_bhubaneswar_taxi
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0120"
down_revision = "0119"
branch_labels = None
depends_on = None

_SLUG = "car-rental-in-bhubaneswar"

_HIGHLIGHTS = [
    {
        "title": "Half-day and full-day packages",
        "text": (
            "Fixed included hours and kilometres for city errands, meetings and "
            "sightseeing, with the extra-hour and extra-kilometre rates stated up "
            "front."
        ),
    },
    {
        "title": "Driver included",
        "text": (
            "A verified chauffeur comes with every booking — this is car hire "
            "with driver, not a self-drive rental."
        ),
    },
    {
        "title": "Every vehicle class",
        "text": (
            "Sedan for two, MUV or SUV for families, Tempo Traveller and buses for "
            "groups, each priced by its own rate card."
        ),
    },
    {
        "title": "Outstation on the same card",
        "text": (
            "Take the car to Puri, Konark or anywhere in India on an outstation "
            "package with included kilometres and a stated per-km rate beyond."
        ),
    },
]

_BODY = (
    "Bhubaneswar's sights are spread across the city: the Khandagiri and "
    "Udayagiri caves sit on the western edge, the Lingaraj temple and the old "
    "town are at the other end, and Nandankanan is out past Chandrasekharpur. "
    "A car with a driver for a half day covers that loop without hunting for "
    "parking at each stop, and a full-day package adds the airport, a temple "
    "run or a business meeting on the way.\n\n"
    "Rental is sold as packages, not a meter: the rate card states the included "
    "hours and kilometres for each vehicle class, then the extra-hour and "
    "extra-kilometre rates for anything beyond them. A longer day is priced "
    "before you confirm, and the same card is used at checkout. Tolls, parking "
    "and state permits are not part of a local package unless it says so.\n\n"
    "If you would rather drive yourself, WayTero's self-drive cars are a "
    "separate product. Every booking on this page includes a driver."
)

_FAQS = [
    {
        "question": "How does car rental in Bhubaneswar work?",
        "answer": (
            "Choose a package by hours and included kilometres, pick a vehicle "
            "class and a pickup time. The fare is the package price from the live "
            "rate card; anything beyond the included hours or kilometres is charged "
            "at the stated extra rate."
        ),
    },
    {
        "question": "Is a driver included in the car rental?",
        "answer": (
            "Yes. Every car on this page is rented with a verified driver. If you "
            "want to drive yourself, book a self-drive car instead — that is a "
            "separate product with its own pricing."
        ),
    },
    {
        "question": "What is included in the package price?",
        "answer": (
            "The vehicle, fuel and driver for the included hours and kilometres. "
            "Tolls, parking and state permits are extra unless the package says "
            "otherwise, and any extra hour or kilometre is billed at the rate shown "
            "on the card."
        ),
    },
    {
        "question": "Can I hire a car for a full day or several days?",
        "answer": (
            "Yes. The daily package covers 12 hours and 100 km per day, and "
            "multi-day trips are booked as outstation packages with the same "
            "vehicle and driver. The quote shows the included kilometres and the "
            "per-km rate beyond them."
        ),
    },
    {
        "question": "Can I take the rental car outside Bhubaneswar?",
        "answer": (
            "Local packages are for travel inside the city. Inter-city trips are "
            "priced as outstation packages — Puri and Konark are the shortest runs, "
            "and longer trips across Odisha or to another state are quoted from the "
            "same rate card before you book."
        ),
    },
    {
        "question": "Which cars can I choose from?",
        "answer": (
            "Sedan, MUV, Premium MUV, Premium SUV, Tempo Traveller and SML buses, "
            "depending on group size and luggage. Each class has its own package "
            "price and its own extra-kilometre rate."
        ),
    },
]

_BLOCKS = [
    {"type": "highlights", "title": None},
    {"type": "stats", "title": None},
    {"type": "fare_matrix", "title": "Car rental packages in Bhubaneswar"},
    {"type": "vehicle_grid", "title": "Choose your car"},
    {"type": "steps", "title": "How car rental works"},
    {"type": "internal_links", "title": "Cabs, self-drive and tours in Bhubaneswar"},
    {"type": "faq", "title": "Frequently asked questions"},
    {"type": "cta_band", "title": None},
]


def _check_constraints(conn) -> None:
    conn.execute(
        sa.text(
            "ALTER TABLE landing_pages DROP CONSTRAINT IF EXISTS chk_landing_pages_page_type"
        )
    )
    conn.execute(
        sa.text(
            """
            ALTER TABLE landing_pages ADD CONSTRAINT chk_landing_pages_page_type CHECK (
                page_type IN (
                    'CITY_HUB', 'CITY_CABS', 'CITY_CAR_RENTAL', 'CITY_HOTELS',
                    'CITY_TOURS', 'STATE_HOTELS', 'STATE_TOURS', 'PLACE_CABS'
                )
            )
            """
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE landing_pages DROP CONSTRAINT IF EXISTS chk_landing_pages_scope"
        )
    )
    conn.execute(
        sa.text(
            """
            ALTER TABLE landing_pages ADD CONSTRAINT chk_landing_pages_scope CHECK (
                (page_type IN (
                    'CITY_HUB', 'CITY_CABS', 'CITY_CAR_RENTAL',
                    'CITY_HOTELS', 'CITY_TOURS'
                 ) AND city_id IS NOT NULL AND state_id IS NULL AND place_id IS NULL)
                OR
                (page_type IN ('STATE_HOTELS', 'STATE_TOURS')
                    AND state_id IS NOT NULL AND city_id IS NULL AND place_id IS NULL)
                OR
                (page_type = 'PLACE_CABS'
                    AND place_id IS NOT NULL AND city_id IS NOT NULL AND state_id IS NULL)
            )
            """
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE landing_pages DROP CONSTRAINT IF EXISTS chk_landing_pages_service"
        )
    )
    conn.execute(
        sa.text(
            """
            ALTER TABLE landing_pages ADD CONSTRAINT chk_landing_pages_service CHECK (
                (page_type = 'CITY_HUB'         AND service_type IS NULL)
                OR (page_type = 'CITY_CABS'      AND service_type = 'CAB')
                OR (page_type = 'CITY_CAR_RENTAL' AND service_type = 'CAB')
                OR (page_type = 'CITY_HOTELS'    AND service_type = 'HOTEL')
                OR (page_type = 'CITY_TOURS'     AND service_type = 'TOUR')
                OR (page_type = 'STATE_HOTELS'   AND service_type = 'HOTEL')
                OR (page_type = 'STATE_TOURS'    AND service_type = 'TOUR')
                OR (page_type = 'PLACE_CABS'     AND service_type = 'CAB')
            )
            """
        )
    )


def _seed_car_rental(conn) -> None:
    conn.execute(
        sa.text(
            """
            INSERT INTO landing_pages (
                slug, page_type, city_id, service_type, display_name,
                eyebrow, headline, subheadline, body_text,
                gallery, highlights, stats, blocks, faqs,
                cta_text, cta_link,
                seo_title, seo_description, seo_keywords,
                is_published, display_order, created_at, updated_at
            )
            SELECT
                :slug,
                'CITY_CAR_RENTAL',
                c.id,
                'CAB',
                c.name,
                :eyebrow,
                :headline,
                :subheadline,
                :body_text,
                '[]'::jsonb,
                CAST(:highlights AS jsonb),
                '[]'::jsonb,
                CAST(:blocks AS jsonb),
                CAST(:faqs AS jsonb),
                :cta_text,
                '/cabs?city_id=' || c.id || '&trip_type=DAILY',
                :seo_title,
                :seo_description,
                :seo_keywords,
                TRUE,
                1,
                NOW(),
                NOW()
              FROM cities c
             WHERE c.name = 'Bhubaneswar'
               AND c.is_active
               AND EXISTS (
                   SELECT 1 FROM landing_pages cab
                    WHERE cab.city_id = c.id
                      AND cab.page_type = 'CITY_CABS'
                      AND cab.is_published
               )
            ON CONFLICT (slug) DO NOTHING
            """
        ),
        {
            "slug": _SLUG,
            "eyebrow": "Car hire · Bhubaneswar",
            "headline": "Car rental in Bhubaneswar with driver",
            "subheadline": (
                "Hourly local packages and full-day car hire with a verified "
                "driver — every fare read from the same rate card checkout "
                "charges, with the included hours and kilometres stated up front."
            ),
            "body_text": _BODY,
            "highlights": json.dumps(_HIGHLIGHTS),
            "blocks": json.dumps(_BLOCKS),
            "faqs": json.dumps(_FAQS),
            "cta_text": "Book a car in Bhubaneswar",
            "seo_title": "Car Rental in Bhubaneswar with Driver — Hourly & Daily Hire",
            "seo_description": (
                "Hire a car with driver in Bhubaneswar — hourly local packages, "
                "full-day rental and outstation trips. Sedan, SUV and Tempo "
                "Traveller fares from the published rate card."
            ),
            "seo_keywords": (
                "car rental in Bhubaneswar, car rental Bhubaneswar with driver, "
                "car hire in Bhubaneswar, hire cab in Bhubaneswar, cab rental "
                "Bhubaneswar, taxi hire Bhubaneswar, local cab service Bhubaneswar, "
                "hourly car rental Bhubaneswar, car booking Bhubaneswar"
            ),
        },
    )


def _retarget_metadata(conn) -> None:
    conn.execute(
        sa.text(
            """
            UPDATE landing_pages
               SET seo_title = :title,
                   seo_description = :description,
                   seo_keywords = :keywords,
                   updated_at = NOW()
             WHERE slug = 'cab-booking-in-bhubaneswar'
               AND seo_title = 'Taxi Service in Bhubaneswar — Airport & Outstation Cabs'
            """
        ),
        {
            "title": "Best Taxi Service in Bhubaneswar — Airport & Outstation Cabs",
            "description": (
                "Book a taxi in Bhubaneswar — or hire a car with driver — for "
                "local trips, airport and railway station transfers, one-way "
                "drops and outstation travel anywhere in India. Published fares, "
                "verified drivers."
            ),
            "keywords": (
                "best taxi service in Bhubaneswar, taxi service in Bhubaneswar, "
                "taxi in Bhubaneswar, Bhubaneswar taxi booking, cab service "
                "Bhubaneswar, hire cab in Bhubaneswar, cab hire Bhubaneswar, local "
                "cab service Bhubaneswar, airport taxi Bhubaneswar, taxi service in "
                "Bhubaneswar for outstation, Bhubaneswar airport cab, one way taxi "
                "Bhubaneswar"
            ),
        },
    )

    conn.execute(
        sa.text(
            """
            UPDATE landing_pages
               SET seo_title = :title,
                   seo_description = :description,
                   seo_keywords = :keywords,
                   updated_at = NOW()
             WHERE slug = 'bhubaneswar-biju-patnaik-international-airport-cab'
               AND seo_title = 'Biju Patnaik Airport Cab — Bhubaneswar Transfers'
            """
        ),
        {
            "title": "Bhubaneswar Airport Taxi — Biju Patnaik Airport Cabs",
            "description": (
                "Bhubaneswar airport taxi and cab bookings for Biju Patnaik "
                "International Airport (BBI): fixed transfer fares by vehicle "
                "class, terminal pickup and drops anywhere in the city."
            ),
            "keywords": (
                "Bhubaneswar airport taxi, airport taxi in Bhubaneswar, Biju "
                "Patnaik airport cab, BBI airport transfer, Bhubaneswar airport cab "
                "booking, airport pickup Bhubaneswar, airport drop Bhubaneswar, "
                "airport taxi fare Bhubaneswar"
            ),
        },
    )

    conn.execute(
        sa.text(
            """
            UPDATE landing_pages
               SET seo_keywords = :keywords,
                   updated_at = NOW()
             WHERE slug = 'tour-packages-in-bhubaneswar'
               AND seo_keywords = 'tour packages from Bhubaneswar, Bhubaneswar tour operator, Puri Konark tour package, Chilika tour from Bhubaneswar, Odisha holiday package'
            """
        ),
        {
            "keywords": (
                "tour package Bhubaneswar, tour packages from Bhubaneswar, "
                "Bhubaneswar sightseeing package, Bhubaneswar sightseeing package "
                "by car, Bhubaneswar tour operator, Puri Konark tour package, "
                "Chilika tour from Bhubaneswar, Odisha holiday package"
            ),
        },
    )


def upgrade() -> None:
    conn = op.get_bind()
    _check_constraints(conn)
    _seed_car_rental(conn)
    _retarget_metadata(conn)


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text("DELETE FROM landing_pages WHERE page_type = 'CITY_CAR_RENTAL'")
    )

    conn.execute(
        sa.text(
            """
            UPDATE landing_pages
               SET seo_title = 'Taxi Service in Bhubaneswar — Airport & Outstation Cabs',
                   seo_description = 'Book a taxi in Bhubaneswar for local hire, airport and railway station transfers, one-way drops and outstation trips. Published fares and verified drivers.',
                   seo_keywords = 'taxi service in Bhubaneswar, taxi in Bhubaneswar, Bhubaneswar taxi booking, cab service Bhubaneswar, airport taxi Bhubaneswar, outstation taxi Bhubaneswar, local taxi Bhubaneswar, one way taxi Bhubaneswar, Bhubaneswar airport cab',
                   updated_at = NOW()
             WHERE slug = 'cab-booking-in-bhubaneswar'
               AND seo_title = 'Best Taxi Service in Bhubaneswar — Airport & Outstation Cabs'
            """
        )
    )
    conn.execute(
        sa.text(
            """
            UPDATE landing_pages
               SET seo_title = 'Biju Patnaik Airport Cab — Bhubaneswar Transfers',
                   seo_description = 'Book a cab to or from Biju Patnaik International Airport, Bhubaneswar. Fixed transfer fares by vehicle class, terminal pickup and a drop anywhere in the city.',
                   seo_keywords = 'Biju Patnaik airport cab, Bhubaneswar airport taxi, BBS airport transfer, airport pickup Bhubaneswar, airport drop Bhubaneswar',
                   updated_at = NOW()
             WHERE slug = 'bhubaneswar-biju-patnaik-international-airport-cab'
               AND seo_title = 'Bhubaneswar Airport Taxi — Biju Patnaik Airport Cabs'
            """
        )
    )

    conn.execute(
        sa.text(
            "ALTER TABLE landing_pages DROP CONSTRAINT IF EXISTS chk_landing_pages_page_type"
        )
    )
    conn.execute(
        sa.text(
            """
            ALTER TABLE landing_pages ADD CONSTRAINT chk_landing_pages_page_type CHECK (
                page_type IN (
                    'CITY_HUB', 'CITY_CABS', 'CITY_HOTELS', 'CITY_TOURS',
                    'STATE_HOTELS', 'STATE_TOURS', 'PLACE_CABS'
                )
            )
            """
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE landing_pages DROP CONSTRAINT IF EXISTS chk_landing_pages_scope"
        )
    )
    conn.execute(
        sa.text(
            """
            ALTER TABLE landing_pages ADD CONSTRAINT chk_landing_pages_scope CHECK (
                (page_type IN ('CITY_HUB', 'CITY_CABS', 'CITY_HOTELS', 'CITY_TOURS')
                    AND city_id IS NOT NULL AND state_id IS NULL AND place_id IS NULL)
                OR
                (page_type IN ('STATE_HOTELS', 'STATE_TOURS')
                    AND state_id IS NOT NULL AND city_id IS NULL AND place_id IS NULL)
                OR
                (page_type = 'PLACE_CABS'
                    AND place_id IS NOT NULL AND city_id IS NOT NULL AND state_id IS NULL)
            )
            """
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE landing_pages DROP CONSTRAINT IF EXISTS chk_landing_pages_service"
        )
    )
    conn.execute(
        sa.text(
            """
            ALTER TABLE landing_pages ADD CONSTRAINT chk_landing_pages_service CHECK (
                (page_type = 'CITY_HUB'     AND service_type IS NULL)
                OR (page_type = 'CITY_CABS'    AND service_type = 'CAB')
                OR (page_type = 'CITY_HOTELS'  AND service_type = 'HOTEL')
                OR (page_type = 'CITY_TOURS'   AND service_type = 'TOUR')
                OR (page_type = 'STATE_HOTELS' AND service_type = 'HOTEL')
                OR (page_type = 'STATE_TOURS'  AND service_type = 'TOUR')
                OR (page_type = 'PLACE_CABS'   AND service_type = 'CAB')
            )
            """
        )
    )
