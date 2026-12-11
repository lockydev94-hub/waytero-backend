"""homepage hero — brand leads the H1

The homepage hero headline on the live site reads "Cab Booking in Bhubaneswar,
Odisha", so the strongest heading on the domain never names the business. A
young brand needs "WayTero" read before the query phrase — the same placement
Uber and EaseMyTrip use in search results, and the same order the homepage
<title> now takes.

The hero variant is admin-authored (CMS → Homepage → Hero), so this is a data
edit, not a template change. The pipe separates the white lead from the accent
segment: "WayTero —|Cab Booking in Bhubaneswar, Odisha" renders as
"WayTero — Cab Booking in Bhubaneswar, Odisha" (orange from "Cab" onward).

Guarded on the previous values: a headline an admin has already rewritten is
left alone, and re-running is a no-op. Every value this repo has shipped or
seen on a deployment is mapped, so local, staging and production converge.

Revision: 0124  (down_revision: 0123)
Doc Ref: Migration 0055_homepage_sections; 0117_homepage_h2_keywords
"""

import sqlalchemy as sa
from alembic import op

revision = "0124"
down_revision = "0123"
branch_labels = None
depends_on = None

_NEW = "WayTero —|Cab Booking in Bhubaneswar, Odisha"

# Previous headline → the value a rollback restores. The admin-edited live
# copy is the one visitors actually see; the other is the 0055 seed.
_OLD = [
    ("Cab Booking in Bhubaneswar, Odisha", "Cab Booking in Bhubaneswar, Odisha"),
    ("Explore India with|WayTero", "Cab Booking in Bhubaneswar, Odisha"),
    (
        "Book cabs, hotels & tours|across India in seconds",
        "Cab Booking in Bhubaneswar, Odisha",
    ),
]


def _rewrite(conn, pairs) -> None:
    for old, new in pairs:
        conn.execute(
            sa.text(
                """
                UPDATE section_variants v
                   SET headline = :new
                  FROM page_sections s
                 WHERE s.id = v.page_section_id
                   AND s.section_key = 'HERO'
                   AND v.headline = :old
                """
            ),
            {"old": old, "new": new},
        )


def upgrade() -> None:
    _rewrite(op.get_bind(), [(old, _NEW) for old, _ in _OLD])


def downgrade() -> None:
    # One restore value: the first row rewritten wins the match, so a pair per
    # old headline would silently no-op.
    _rewrite(op.get_bind(), [(_NEW, _OLD[0][1])])
