"""deepen the car-rental page's hire / local-cab coverage

The page seeded by 0120 already targets "car rental in Bhubaneswar" in its
title and body, but the query set the owner researched also contains "hire cab
in Bhubaneswar" and "Bhubaneswar local cab service". Those phrases appeared
only in the meta keywords, which Google ignores; a crawler needs them in
visible copy.

This adds one prose section between the stat strip and the fare table — the
position a reader checking "what does a local package include" expects — and
appends one sentence to the taxi page's body making the outstation reach
explicit: trips start in Bhubaneswar and can go to any destination in India.

Both edits are guarded, so re-running is a no-op and an admin edit is never
clobbered.

Revision: 0121  (down_revision: 0120)
Doc Ref: Migration 0120_city_car_rental_landing_page; 0116_bhubaneswar_taxi
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0121"
down_revision = "0120"
branch_labels = None
depends_on = None

_SLUG = "car-rental-in-bhubaneswar"

_PROSE = {
    "type": "prose",
    "title": "Hire a cab in Bhubaneswar, Odisha",
    "body": (
        "WayTero's local cab service in Bhubaneswar uses the same fleet and the "
        "same rate card as every other booking on this page. Hire a cab for a "
        "few hours of meetings or shopping on the 5h/50km package, or take an "
        "8h/80km or 12h/120km package when the day includes Khandagiri, "
        "Nandankanan and a temple stop. The driver waits with the car, so there "
        "is no re-booking between stops and no meter running.\n\n"
        "A full-day hire covers 12 hours and 100 km with the driver, and "
        "multi-day trips are booked as outstation packages with the same "
        "vehicle. Every car-rental booking starts in Bhubaneswar; outstation "
        "trips can be booked from the city to any destination in India, with "
        "the included kilometres and the per-km rate beyond them quoted before "
        "you confirm. Tolls, parking and state permits are extra unless the "
        "package says otherwise."
    ),
}

_TAXI_SLUG = "cab-booking-in-bhubaneswar"
_TAXI_SENTENCE = (
    " Outstation trips can be booked from Bhubaneswar to any destination in "
    "India — the quote is built from the route distance and the vehicle class."
)


def _add_prose(conn) -> None:
    row = (
        conn.execute(
            sa.text("SELECT id, blocks FROM landing_pages WHERE slug = :slug"),
            {"slug": _SLUG},
        )
        .mappings()
        .first()
    )
    if not row:
        return
    blocks = row["blocks"] or []
    if any(isinstance(b, dict) and b.get("type") == "prose" for b in blocks):
        return
    insert_at = next(
        (
            i + 1
            for i, block in enumerate(blocks)
            if isinstance(block, dict) and block.get("type") == "stats"
        ),
        0,
    )
    blocks.insert(insert_at, _PROSE)
    conn.execute(
        sa.text(
            "UPDATE landing_pages SET blocks = CAST(:blocks AS jsonb), "
            "updated_at = NOW() WHERE id = :id"
        ),
        {"id": row["id"], "blocks": json.dumps(blocks)},
    )


def _extend_taxi_body(conn) -> None:
    row = (
        conn.execute(
            sa.text("SELECT id, body_text FROM landing_pages WHERE slug = :slug"),
            {"slug": _TAXI_SLUG},
        )
        .mappings()
        .first()
    )
    if not row:
        return
    body = row["body_text"] or ""
    if "same card prices longer runs" not in body:
        return
    if "any destination in India" in body:
        return
    conn.execute(
        sa.text(
            "UPDATE landing_pages SET body_text = :body, updated_at = NOW() "
            "WHERE id = :id"
        ),
        {"id": row["id"], "body": body.rstrip() + _TAXI_SENTENCE},
    )


def upgrade() -> None:
    conn = op.get_bind()
    _add_prose(conn)
    _extend_taxi_body(conn)


def downgrade() -> None:
    conn = op.get_bind()
    row = (
        conn.execute(
            sa.text("SELECT id, blocks FROM landing_pages WHERE slug = :slug"),
            {"slug": _SLUG},
        )
        .mappings()
        .first()
    )
    if row and isinstance(row["blocks"], list):
        blocks = [
            b
            for b in row["blocks"]
            if not (isinstance(b, dict) and b.get("type") == "prose")
        ]
        conn.execute(
            sa.text(
                "UPDATE landing_pages SET blocks = CAST(:blocks AS jsonb), "
                "updated_at = NOW() WHERE id = :id"
            ),
            {"id": row["id"], "blocks": json.dumps(blocks)},
        )

    row = (
        conn.execute(
            sa.text("SELECT id, body_text FROM landing_pages WHERE slug = :slug"),
            {"slug": _TAXI_SLUG},
        )
        .mappings()
        .first()
    )
    if row and row["body_text"] and row["body_text"].endswith(_TAXI_SENTENCE):
        conn.execute(
            sa.text(
                "UPDATE landing_pages SET body_text = :body, updated_at = NOW() "
                "WHERE id = :id"
            ),
            {"id": row["id"], "body": row["body_text"][: -len(_TAXI_SENTENCE)]},
        )
