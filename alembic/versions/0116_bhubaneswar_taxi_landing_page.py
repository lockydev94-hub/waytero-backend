"""retarget the Bhubaneswar cab landing page to the taxi keyword

The landing-page engine and the Bhubaneswar CITY_CABS row already existed and
was published, but its copy and metadata only targeted "cab booking in
Bhubaneswar". The page a visitor looking for a "Taxi Service in Bhubaneswar"
lands on is the same page — one row per (page_type, city) — so this migration
updates that row rather than creating a second, cannibalising page:

  * headline / eyebrow / subheadline / body now name the taxi service;
  * seo_title, seo_description and seo_keywords cover the taxi query while
    keeping the cab terms the page already ranked for;
  * two taxi-specific FAQs are appended (the honest answers reuse the rate
    card and the existing trip facts, no invented numbers);
  * the block list gains `internal_links`, rendering the published city hub,
    tour page and Bhubaneswar place pages as crawlable internal links.

The slug is deliberately left at `cab-booking-in-bhubaneswar`: it is already
published and listed in sitemap.xml / llms.txt, and this site has no redirect
for a retired landing slug yet, so changing it would 404 an indexed URL.

Idempotent: the UPDATE only touches a row that still carries the old default
SEO title, so re-running is a no-op and later admin edits are never clobbered.

Revision: 0116  (down_revision: 0115)
Doc Ref: Docs/03_Frontend/customer-web landing engine; Migration 0069_landing_pages
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0116"
down_revision = "0115"
branch_labels = None
depends_on = None

_SLUG = "cab-booking-in-bhubaneswar"
_OLD_TITLE = "Cab Booking in Bhubaneswar — Local & Outstation"

_BODY = (
    "Bhubaneswar is a compact city to move around in, and the taxi trips people "
    "actually book fall into four shapes: a few hours of local hire for meetings "
    "and shopping, a transfer to Biju Patnaik International Airport or Bhubaneswar "
    "railway station, a one-way drop to Puri, Konark or Cuttack, and a multi-day "
    "outstation trip deeper into Odisha.\n\n"
    "Local hire is sold as fixed packages — the rate card states the included "
    "hours and kilometres for each vehicle class, plus the extra-hour and "
    "extra-kilometre rates, so a longer day is priced before you commit rather "
    "than argued at the end.\n\n"
    "For outstation trips you pay for the distance you travel. One-way drops to "
    "Puri (about 63 km) and Konark (about 65 km) are the most common, and the "
    "same card prices longer runs to Balasore, Sambalpur or Rourkela."
)

_FAQ_TAXI = [
    {
        "question": "Do you provide taxi service in Bhubaneswar?",
        "answer": (
            "Yes. WayTero runs a taxi service in Bhubaneswar for local hire, "
            "airport and railway station transfers, one-way drops and outstation "
            "trips, with the fare quoted from the published rate card before you "
            "confirm."
        ),
    },
    {
        "question": "How much does a taxi cost in Bhubaneswar?",
        "answer": (
            "Local hire is sold as fixed packages on the published rate card, and "
            "outstation trips are priced per kilometre with a stated minimum. The "
            "exact fare depends on the vehicle class, included hours and distance, "
            "and is shown before you book."
        ),
    },
]

_FAQ_PAGES = [
    {
        "question": "How do I book a cab in Bhubaneswar?",
        "answer": (
            "Choose the trip type, set your pickup and drop, pick a vehicle class "
            "and confirm. The fare is calculated from the live rate card and shown "
            "before payment."
        ),
    },
    {
        "question": "Is the fare fixed or metered?",
        "answer": (
            "Fixed. Local hire is a package of included hours and kilometres; "
            "outstation is a package of included kilometres with a stated "
            "extra-kilometre rate. Waiting and night charges are itemised in the "
            "fare rules."
        ),
    },
    {
        "question": "How far is Bhubaneswar airport from the city?",
        "answer": (
            "Biju Patnaik International Airport sits inside the city, roughly 5–6 km "
            "from the centre, so an airport transfer is a short run rather than an "
            "outstation trip."
        ),
    },
    {
        "question": "Can I get a cab early in the morning or late at night?",
        "answer": (
            "Yes, cabs run at all hours. A night-timing charge applies where the "
            "rate card defines one, and it is shown in your quote before you book."
        ),
    },
    {
        "question": "What documents does the driver have?",
        "answer": (
            "Drivers are onboarded with ID and driving licence on file, and the "
            "vehicle's documents are checked before it goes live. Once a driver is "
            "assigned, their name and contact appear on the booking."
        ),
    },
]

_BLOCKS = [
    {"type": "highlights", "title": None},
    {"type": "stats", "title": None},
    {"type": "fare_matrix", "title": "Taxi fares in Bhubaneswar"},
    {"type": "vehicle_grid", "title": "Choose your vehicle"},
    {"type": "steps", "title": "How booking a taxi works"},
    {"type": "faq", "title": "Frequently asked questions"},
    {"type": "internal_links", "title": "Taxi service around Bhubaneswar"},
    {"type": "cta_band", "title": None},
]


def _update(
    conn,
    *,
    seo_title,
    seo_description,
    seo_keywords,
    eyebrow,
    headline,
    subheadline,
    body_text,
    cta_text,
    blocks,
    faqs,
    guard_title
):
    conn.execute(
        sa.text(
            """
            UPDATE landing_pages
               SET seo_title = :seo_title,
                   seo_description = :seo_description,
                   seo_keywords = :seo_keywords,
                   eyebrow = :eyebrow,
                   headline = :headline,
                   subheadline = :subheadline,
                   body_text = :body_text,
                   cta_text = :cta_text,
                   blocks = CAST(:blocks AS jsonb),
                   faqs = CAST(:faqs AS jsonb),
                   updated_at = NOW()
             WHERE slug = :slug
               AND seo_title IS NOT DISTINCT FROM :guard_title
            """
        ),
        {
            "slug": _SLUG,
            "guard_title": guard_title,
            "seo_title": seo_title,
            "seo_description": seo_description,
            "seo_keywords": seo_keywords,
            "eyebrow": eyebrow,
            "headline": headline,
            "subheadline": subheadline,
            "body_text": body_text,
            "cta_text": cta_text,
            "blocks": json.dumps(blocks),
            "faqs": json.dumps(faqs),
        },
    )


def upgrade() -> None:
    conn = op.get_bind()

    _update(
        conn,
        seo_title="Taxi Service in Bhubaneswar — Airport & Outstation Cabs",
        seo_description=(
            "Book a taxi in Bhubaneswar for local hire, airport and railway "
            "station transfers, one-way drops and outstation trips. Published "
            "fares and verified drivers."
        ),
        seo_keywords=(
            "taxi service in Bhubaneswar, taxi in Bhubaneswar, Bhubaneswar taxi "
            "booking, cab service Bhubaneswar, airport taxi Bhubaneswar, "
            "outstation taxi Bhubaneswar, local taxi Bhubaneswar, one way taxi "
            "Bhubaneswar, Bhubaneswar airport cab"
        ),
        eyebrow="Taxi service · Bhubaneswar",
        headline="Taxi service in Bhubaneswar",
        subheadline=(
            "Local hire by the hour, airport and railway station transfers, "
            "one-way drops and multi-day outstation trips — every taxi fare "
            "quoted from the published card before you confirm."
        ),
        body_text=_BODY,
        cta_text="Book a taxi in Bhubaneswar",
        blocks=_BLOCKS,
        faqs=_FAQ_PAGES + _FAQ_TAXI,
        guard_title=_OLD_TITLE,
    )


def downgrade() -> None:
    conn = op.get_bind()

    _update(
        conn,
        seo_title=_OLD_TITLE,
        seo_description=(
            "Book a cab in Bhubaneswar for local hire, airport transfers, one-way "
            "drops and outstation trips — published fares, verified drivers and "
            "live trip tracking."
        ),
        seo_keywords=(
            "cab booking Bhubaneswar, Bhubaneswar taxi service, airport cab "
            "Bhubaneswar, outstation cab Bhubaneswar, local cab Bhubaneswar, one "
            "way cab Bhubaneswar"
        ),
        eyebrow="Cabs · Bhubaneswar",
        headline="Cab booking in Bhubaneswar",
        subheadline=(
            "Local hire by the hour, airport and railway station transfers, "
            "one-way drops and multi-day outstation trips — every fare quoted "
            "from the published card before you confirm."
        ),
        body_text=_BODY.replace("the taxi trips people", "the trips people"),
        cta_text="Book a cab in Bhubaneswar",
        blocks=[],
        faqs=_FAQ_PAGES,
        guard_title="Taxi Service in Bhubaneswar — Airport & Outstation Cabs",
    )
