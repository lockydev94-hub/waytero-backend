"""keyword-rich homepage H2s

The homepage's section headings were written as design labels ("Everything for
Your Journey", "Popular Destinations", "Popular Routes", "Popular Cities")
rather than search phrases, so the page's strongest H2 slots ranked for nothing.
This migration rewrites those seed headlines to keyword-bearing equivalents.

The edit is guarded on the old value: re-running is a no-op, and a headline an
admin has already changed is left alone. Eyebrow labels (variant_tag) are
unchanged — they are the short kickers above each H2, not headings themselves.

Revision: 0117  (down_revision: 0116)
Doc Ref: Migration 0055_homepage_sections; 0081_fix_services_whyus_copy
"""

import sqlalchemy as sa
from alembic import op

revision = "0117"
down_revision = "0116"
branch_labels = None
depends_on = None

# section_key, old headline, new headline
_UPDATES = [
    (
        "SERVICES",
        "Everything for Your Journey",
        "Cab, Hotel & Tour Booking in Bhubaneswar",
    ),
    (
        "POPULAR_DESTINATIONS",
        "Popular Destinations",
        "Popular Odisha Destinations & Tour Packages",
    ),
    (
        "POPULAR_ROUTES",
        "Popular Routes",
        "Popular Intercity Cab Routes from Bhubaneswar",
    ),
    (
        "POPULAR_CITIES",
        "Popular Cities",
        "Cities Where We Operate Cab & Tour Services",
    ),
    (
        "WHY_US",
        "Why Choose WayTero?",
        "Why Choose WayTero for Cabs & Tours?",
    ),
    (
        "TOUR_PACKAGES",
        "Popular Tour Packages",
        "Odisha Tour Packages & Holiday Itineraries",
    ),
    (
        "HOW_IT_WORKS",
        "How It Works",
        "How to Book a Cab, Hotel or Tour",
    ),
]


def _rewrite(conn, pairs) -> None:
    for section_key, old, new in pairs:
        conn.execute(
            sa.text(
                """
                UPDATE section_variants v
                   SET headline = :new
                  FROM page_sections s
                 WHERE s.id = v.page_section_id
                   AND s.section_key = :section_key
                   AND v.headline = :old
                """
            ),
            {"section_key": section_key, "old": old, "new": new},
        )


def upgrade() -> None:
    _rewrite(op.get_bind(), _UPDATES)


def downgrade() -> None:
    _rewrite(op.get_bind(), [(k, new, old) for k, old, new in _UPDATES])
