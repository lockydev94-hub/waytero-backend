# ============================================================
# WAYTERO — PUBLIC REVIEWS API
# File: app/modules/admin/public_reviews_api.py
# Doc Ref: Website Lead Capture §3 — Guest feedback; migration 0083
# Prefix: /public  (registered in api/router.py)
#
#   GET /public/reviews/summary — approved guest reviews + aggregate rating
#
# Only feedback an admin has APPROVED, with a rating and non-empty text, is
# ever published. Reviews hang off a master booking, so attribution to a car
# or a cab category goes through that booking's own service line — a Sedan
# review is shown on Sedan pages, and a car's page only shows reviews of
# bookings whose assigned vehicle was that exact cab model. Nothing is
# averaged across unrelated trips.
# ============================================================

from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.admin.services import CmsService

router = APIRouter()


class PublicReviewOut(BaseModel):
    author: str
    rating: int
    text: str
    date: str
    city: Optional[str] = None


class PublicReviewSummaryOut(BaseModel):
    average_rating: float
    total_reviews: int
    items: List[PublicReviewOut]


@router.get(
    "/reviews/summary",
    response_model=PublicReviewSummaryOut,
    summary="Approved guest reviews and aggregate rating (no auth)",
)
async def public_review_summary(
    service_type: Optional[Literal["CAB", "HOTEL", "TOUR", "OTHER"]] = Query(
        None, description="Only reviews on bookings that included this service"
    ),
    vehicle_category_id: Optional[int] = Query(None, gt=0),
    cab_model_id: Optional[int] = Query(None, gt=0),
    tour_package_id: Optional[int] = Query(None, gt=0),
    hotel_id: Optional[int] = Query(None, gt=0),
    city_id: Optional[int] = Query(None, gt=0),
    limit: int = Query(5, ge=1, le=20),
    db: AsyncSession = Depends(get_db),
):
    """Approved reviews for a service, a cab category, one car model, a tour
    package or one hotel.

    Nothing is returned when the database has no approved review for the
    requested subject — callers must treat an empty list as "no data", never
    as a zero-rating to publish. Ratings therefore reach a page only after a
    real guest has rated a real trip and an admin approved the feedback.
    """
    where = [
        "br.status = 'APPROVED'",
        "br.rating IS NOT NULL",
        "br.review IS NOT NULL",
        "btrim(br.review) <> ''",
    ]
    params: dict = {"limit": limit}

    if service_type:
        where.append(
            "EXISTS (SELECT 1 FROM booking_services bs "
            "WHERE bs.master_booking_id = mb.id "
            "AND bs.service_type = :service_type)"
        )
        params["service_type"] = service_type

    if city_id:
        where.append("mb.city_id = :city_id")
        params["city_id"] = city_id

    if vehicle_category_id or cab_model_id:
        cab_line = [
            "SELECT 1 FROM booking_services bs",
            "JOIN cab_bookings cb ON cb.id = bs.service_reference_id",
            "WHERE bs.master_booking_id = mb.id AND bs.service_type = 'CAB'",
        ]
        if vehicle_category_id:
            cab_line.append("AND cb.vehicle_category_id = :vehicle_category_id")
            params["vehicle_category_id"] = vehicle_category_id
        if cab_model_id:
            # The assignment is the only record of which car actually ran the
            # trip; a booking that was never assigned a vehicle matches no
            # model. Any assignment on the booking counts (a swap still ran
            # part of the trip in that car).
            cab_line.append(
                "AND EXISTS (SELECT 1 FROM cab_booking_assignments cba "
                "JOIN vehicles v ON v.id = cba.vehicle_id "
                "WHERE cba.cab_booking_id = cb.id "
                "AND v.cab_model_id = :cab_model_id)"
            )
            params["cab_model_id"] = cab_model_id
        where.append("EXISTS (" + " ".join(cab_line) + ")")

    if tour_package_id:
        where.append(
            "EXISTS (SELECT 1 FROM booking_services bs "
            "JOIN tour_bookings tb ON tb.id = bs.service_reference_id "
            "WHERE bs.master_booking_id = mb.id "
            "AND bs.service_type = 'TOUR' "
            "AND tb.package_id = :tour_package_id)"
        )
        params["tour_package_id"] = tour_package_id

    if hotel_id:
        # hotel_reservations carries master_booking_id directly (the legacy
        # hotel_bookings table was dropped in migration 0038).
        where.append(
            "EXISTS (SELECT 1 FROM hotel_reservations hr "
            "WHERE hr.master_booking_id = mb.id "
            "AND hr.hotel_id = :hotel_id)"
        )
        params["hotel_id"] = hotel_id

    sql = f"""
        SELECT br.rating, br.review, br.source, br.guest_name,
               br.created_at,
               c.first_name, c.last_name,
               ct.name AS city_name,
               COUNT(*) OVER () AS total_reviews,
               AVG(br.rating) OVER () AS average_rating
          FROM booking_reviews br
          JOIN master_bookings mb ON mb.id = br.master_booking_id
          JOIN customers c ON c.id = br.customer_id
          LEFT JOIN cities ct ON ct.id = mb.city_id
         WHERE {' AND '.join(where)}
         ORDER BY br.created_at DESC, br.id DESC
         LIMIT :limit
    """

    rows = (await db.execute(text(sql), params)).mappings().all()
    if not rows:
        return PublicReviewSummaryOut(average_rating=0, total_reviews=0, items=[])

    items = [
        PublicReviewOut(
            # Same rule as the homepage band: a guest's typed name is shown as
            # written, an account holder's is shortened to first name + initial.
            author=CmsService.reviewer_display_name(
                r["source"], r["guest_name"], r["first_name"], r["last_name"]
            ),
            rating=int(r["rating"]),
            text=" ".join(str(r["review"]).split()),
            date=r["created_at"].date().isoformat(),
            city=r["city_name"],
        )
        for r in rows
    ]
    return PublicReviewSummaryOut(
        average_rating=round(float(rows[0]["average_rating"]), 2),
        total_reviews=int(rows[0]["total_reviews"]),
        items=items,
    )
