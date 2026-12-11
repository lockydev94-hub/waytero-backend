# ============================================================
# WAYTERO — SEED DEMO REVIEWS (DEVELOPMENT ONLY)
# File: scripts/seed_demo_reviews.py
# Run: python -m scripts.seed_demo_reviews [--count 5] [--clean]
#      (from Backend/ with the venv active)
#
# The homepage testimonials band and the cab/car page review markup only
# publish feedback that exists in booking_reviews, and a fresh database has
# none. This script lets you see those surfaces in development without
# touching production:
#
#   * It refuses to run when APP_ENV=production or the DB is not local.
#   * Every row it writes is a GUEST_WEB review tagged
#     booking_ref_submitted = 'DEMO-SEED', attached to an existing COMPLETED
#     cab booking — so the review points at a real trip record, not a fake one.
#   * The review text is clearly demo copy ("Demo Guest N"), not a real
#     customer's words, and `--clean` removes exactly those rows again.
#
# Safe to re-run: a booking that already has a live review is skipped.
# ============================================================

import argparse
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

# Ensure app package is importable when run from Backend/
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings

DEMO_TAG = "DEMO-SEED"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

# (rating, comment). Deliberately generic and clearly demo copy — the author
# name the endpoint publishes is "Demo Guest N" because source = GUEST_WEB.
DEMO_REVIEWS = [
    (5, "Demo review: driver reached on time and the car was clean. The fare matched the quote."),
    (4, "Demo review: comfortable airport run, and the driver knew the route without asking."),
    (5, "Demo review: booked a sedan for a day trip. Pickup was punctual and the AC worked well."),
    (4, "Demo review: clear communication before pickup, and the toll and driver allowance were itemised."),
    (5, "Demo review: smooth outstation trip. Would book the same car again."),
]

ELIGIBLE_SQL = """
    SELECT mb.id            AS master_booking_id,
           mb.customer_id   AS customer_id,
           mb.city_id       AS city_id,
           ct.name          AS city_name,
           cb.id            AS cab_booking_id,
           cb.vehicle_category_id,
           (SELECT v.cab_model_id
              FROM cab_booking_assignments a
              JOIN vehicles v ON v.id = a.vehicle_id
             WHERE a.cab_booking_id = cb.id
               AND v.cab_model_id IS NOT NULL
             LIMIT 1)       AS cab_model_id,
           (SELECT m.slug
              FROM cab_booking_assignments a
              JOIN vehicles v ON v.id = a.vehicle_id
              JOIN cab_models m ON m.id = v.cab_model_id
             WHERE a.cab_booking_id = cb.id
             LIMIT 1)       AS model_slug
      FROM master_bookings mb
      JOIN cab_bookings cb ON cb.master_booking_id = mb.id
      JOIN customers cu    ON cu.id = mb.customer_id
      LEFT JOIN cities ct  ON ct.id = mb.city_id
     WHERE mb.booking_status IN ('COMPLETED', 'CLOSED')
       AND cb.booking_status IN ('COMPLETED', 'SETTLED', 'CLOSED')
       AND EXISTS (SELECT 1 FROM booking_services bs
                    WHERE bs.master_booking_id = mb.id
                      AND bs.service_type = 'CAB')
       AND NOT EXISTS (SELECT 1 FROM booking_reviews br
                        WHERE br.master_booking_id = mb.id
                          AND br.status IN ('PENDING', 'APPROVED'))
     ORDER BY (cab_model_id IS NULL), mb.id DESC
     LIMIT :count
"""


def _refuse_unsafe_environment() -> None:
    if settings.is_production:
        print("[seed_demo_reviews] REFUSED: APP_ENV=production. Demo reviews never go to a production database.")
        sys.exit(1)
    if (settings.DB_HOST or "").strip().lower() not in LOCAL_HOSTS:
        print(
            f"[seed_demo_reviews] REFUSED: DB_HOST={settings.DB_HOST!r} is not local. "
            "This seeder only writes to a local development database."
        )
        sys.exit(1)


async def seed(count: int) -> None:
    engine = create_async_engine(settings.DATABASE_URL, echo=False)
    session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with session() as db:
        bookings = (
            await db.execute(text(ELIGIBLE_SQL), {"count": count})
        ).mappings().all()

        if not bookings:
            print(
                "[seed_demo_reviews] No eligible completed cab booking without a review. "
                "Create/complete a cab booking in this database first."
            )
            await engine.dispose()
            return

        now = datetime.now(timezone.utc)
        inserted = []
        for i, row in enumerate(bookings):
            rating, comment = DEMO_REVIEWS[i % len(DEMO_REVIEWS)]
            created_at = now - timedelta(days=i * 3 + 1)
            await db.execute(
                text(
                    """
                    INSERT INTO booking_reviews
                        (master_booking_id, customer_id, rating, review, source,
                         status, guest_name, booking_ref_submitted,
                         moderated_at, created_at)
                    VALUES
                        (:mb, :cust, :rating, :review, 'GUEST_WEB',
                         'APPROVED', :guest_name, :tag,
                         :moderated_at, :created_at)
                    ON CONFLICT DO NOTHING
                    """
                ),
                {
                    "mb": row["master_booking_id"],
                    "cust": row["customer_id"],
                    "rating": rating,
                    "review": comment,
                    "guest_name": f"Demo Guest {i + 1}",
                    "tag": DEMO_TAG,
                    "moderated_at": now,
                    "created_at": created_at,
                },
            )
            inserted.append(row)

        await db.commit()

    await engine.dispose()

    print("=" * 60)
    print(f"  WayTero - SEEDED {len(inserted)} DEMO REVIEW(S) (development only)")
    print("=" * 60)
    for row in inserted:
        target = f"/cabs/cars/{row['model_slug']}" if row["model_slug"] else "(category pages only)"
        print(
            f"  booking #{row['master_booking_id']} · {row['city_name'] or 'city ?'}"
            f" · category {row['vehicle_category_id']}"
            f" · model {row['cab_model_id'] or '-'} -> {target}"
        )
    print("-" * 60)
    print("  Homepage band:        /")
    print("  Everything approved:  GET /api/v1/public/reviews/summary?limit=12")
    print("  Remove them again:    python -m scripts.seed_demo_reviews --clean")
    print("=" * 60)


async def clean() -> None:
    engine = create_async_engine(settings.DATABASE_URL, echo=False)
    session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session() as db:
        result = await db.execute(
            text(
                "DELETE FROM booking_reviews "
                "WHERE booking_ref_submitted = :tag AND source = 'GUEST_WEB'"
            ),
            {"tag": DEMO_TAG},
        )
        await db.commit()
        deleted = result.rowcount or 0
    await engine.dispose()
    print(f"[seed_demo_reviews] Removed {deleted} demo review(s).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed development-only demo guest reviews.")
    parser.add_argument("--count", type=int, default=5, help="How many reviews to add (default 5, max 20).")
    parser.add_argument("--clean", action="store_true", help="Delete the demo reviews this script created.")
    args = parser.parse_args()

    _refuse_unsafe_environment()

    if args.clean:
        asyncio.run(clean())
    else:
        asyncio.run(seed(max(1, min(args.count, 20))))
