"""fill the car-model SEO fields the thin /cabs/cars pages rely on

Every `cab_models` row had NULL seo_title / seo_description, so all 21
/cabs/cars/{slug} pages fell back to a generated title that the root template
then suffixed again ("... — Fare & Booking | WayTero"): 60–81 character titles,
with 21 descriptions that differed only by the model name. Google shows roughly
60 characters of a title, so the model name — the one thing these pages compete
on — was being truncated off the end.

Each model now carries a short title (41 characters at most before the
10-character " | WayTero" suffix) and a description naming its own seats and
use case, so the pages read differently in a SERP.

Only rows whose seo_title and seo_description are both still NULL are written;
an admin edit is never clobbered, and re-running is a no-op.

Deliberately NOT included: city landing pages for Puri, Cuttack, Rourkela,
Berhampur or Kolkata. The owner rule (BRAND in customer-web) is that WayTero
sells cab supply in Bhubaneswar only — other towns are destinations reached on
outstation trips, already covered by /cabs/routes/{origin}-to-{destination}.
Publishing local "cab booking in {city}" pages for cities with no fleet would be
a doorway page, not SEO.

Revision: 0118  (down_revision: 0117)
Doc Ref: Migration 0112_cab_models; Docs/03_Frontend/customer-web
"""

import sqlalchemy as sa
from alembic import op

revision = "0118"
down_revision = "0117"
branch_labels = None
depends_on = None


# slug, display name, title, seats, use case
MODEL_META = [
    (
        "swift-dzire",
        "Swift Dzire",
        "Swift Dzire Cab in Bhubaneswar",
        4,
        "the everyday sedan for city errands and airport runs",
    ),
    (
        "hyundai-aura",
        "Hyundai Aura",
        "Hyundai Aura Cab in Bhubaneswar",
        4,
        "a compact sedan for short city trips and station drops",
    ),
    (
        "honda-amaze",
        "Honda Amaze",
        "Honda Amaze Cab in Bhubaneswar",
        4,
        "a comfortable sedan for meetings and airport transfers",
    ),
    (
        "maruti-ertiga",
        "Maruti Ertiga",
        "Maruti Ertiga Cab in Bhubaneswar",
        7,
        "a seven-seater for families with luggage",
    ),
    (
        "toyota-rumion",
        "Toyota Rumion",
        "Toyota Rumion Cab in Bhubaneswar",
        7,
        "a seven-seater for family trips and temple circuits",
    ),
    (
        "mahindra-bolero",
        "Mahindra Bolero",
        "Mahindra Bolero Cab in Bhubaneswar",
        7,
        "a rugged seven-seater for longer rural drives",
    ),
    (
        "chevrolet-tavera",
        "Chevrolet Tavera",
        "Chevrolet Tavera Cab in Bhubaneswar",
        7,
        "a seven-seater for group airport runs",
    ),
    (
        "kia-carens",
        "Kia Carens",
        "Kia Carens Cab in Bhubaneswar",
        7,
        "a seven-seater for family outstation trips",
    ),
    (
        "toyota-innova-crysta",
        "Toyota Innova Crysta",
        "Toyota Innova Crysta Cab in Bhubaneswar",
        6,
        "the usual pick for outstation and airport runs",
    ),
    (
        "force-urbania-13d",
        "Force Urbania 13+D",
        "Force Urbania 13+D — Bhubaneswar Hire",
        13,
        "a premium 13-seater for group transfers and tours",
    ),
    (
        "force-urbania-16d",
        "Force Urbania 16+D",
        "Force Urbania 16+D — Bhubaneswar Hire",
        16,
        "a premium 16-seater for larger groups and events",
    ),
    (
        "force-tempo-traveller-13d",
        "Force Tempo Traveller 13+D",
        "Force Tempo Traveller 13+D — Bhubaneswar",
        13,
        "a 13-seater for group tours and family functions",
    ),
    (
        "force-tempo-traveller-17d",
        "Force Tempo Traveller 17+D",
        "Force Tempo Traveller 17+D — Bhubaneswar",
        17,
        "a 17-seater for wedding parties and group trips",
    ),
    (
        "force-tempo-traveller-20d",
        "Force Tempo Traveller 20+D",
        "Force Tempo Traveller 20+D — Bhubaneswar",
        20,
        "a 20-seater for large groups and pilgrimage runs",
    ),
    (
        "force-tempo-traveller-25d",
        "Force Tempo Traveller 25+D",
        "Force Tempo Traveller 25+D — Bhubaneswar",
        25,
        "a 25-seater for corporate outings and group travel",
    ),
    (
        "sml-bus-13d",
        "SML Bus 13+D",
        "SML Bus 13+D — Bhubaneswar Bus Hire",
        13,
        "a small bus for school trips and short group runs",
    ),
    (
        "sml-bus-19d",
        "SML Bus 19+D",
        "SML Bus 19+D — Bhubaneswar Bus Hire",
        19,
        "a 19-seat bus for group tours and events",
    ),
    (
        "sml-bus-28d",
        "SML Bus 28+D",
        "SML Bus 28+D — Bhubaneswar Bus Hire",
        28,
        "a 28-seat bus for larger group tours",
    ),
    (
        "sml-bus-38d",
        "SML Bus 38+D",
        "SML Bus 38+D — Bhubaneswar Bus Hire",
        38,
        "a 38-seat bus for big groups and weddings",
    ),
    (
        "ac-bus-2-2-pushback-40d",
        "AC Bus 2/2 Pushback 40+D",
        "AC Bus 2/2 Pushback 40+D — Bhubaneswar",
        40,
        "a 40-seat AC coach for outstation group travel",
    ),
    (
        "ac-bus-2-3-non-pushback-50-55d",
        "AC Bus 2/3 Non-Pushback 50/55+D",
        "AC Bus 2/3 50/55+D — Bhubaneswar Bus Hire",
        50,
        "a 50–55 seat AC coach for large group journeys",
    ),
]


def upgrade() -> None:
    conn = op.get_bind()

    for slug, name, title, seats, use_case in MODEL_META:
        conn.execute(
            sa.text(
                """
                UPDATE cab_models
                   SET seo_title = :title,
                       seo_description = :description,
                       seo_keywords = :keywords
                 WHERE slug = :slug
                   AND seo_title IS NULL
                   AND seo_description IS NULL
                """
            ),
            {
                "slug": slug,
                "title": title,
                "description": (
                    f"{name} with driver in Bhubaneswar — {seats} seats. "
                    f"{use_case}. Published fares, verified drivers."
                ),
                "keywords": (
                    f"{name} cab Bhubaneswar, {name} taxi, {name} with driver, "
                    "Bhubaneswar car rental"
                ),
            },
        )


def downgrade() -> None:
    conn = op.get_bind()

    conn.execute(
        sa.text(
            """
            UPDATE cab_models
               SET seo_title = NULL,
                   seo_description = NULL,
                   seo_keywords = NULL
             WHERE slug = ANY(:slugs)
            """
        ),
        {"slugs": [m[0] for m in MODEL_META]},
    )
