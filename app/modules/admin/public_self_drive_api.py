# ============================================================
# WAYTERO — PUBLIC SELF-DRIVE CAR RENTAL
# File: app/modules/admin/public_self_drive_api.py
# Prefix: /public/self-drive  (registered in app/api/router.py)
# Doc Ref: Docs/01_Business_Requirements/SELF_DRIVE_CAR_RENTAL_V1.md
#
# The dedicated website page reads from here. Listing and quote are public;
# creating a booking needs a signed-in customer, exactly like cab booking.
# Each 24-hour rental day includes the car's km allowance and a fixed number
# of hours; distance/time beyond that is billed at the car's per-km and
# per-hour rates, so the website shows both rates before booking.
# ============================================================

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.modules.admin.self_drive_api import (
    _CAR_SELECT,
    _car_out,
    load_settings,
    money,
    quote_for,
)

router = APIRouter()

# The website sends a naive "YYYY-MM-DDTHH:MM" from a datetime-local input.
# It means Indian wall-clock time, so pin it to IST instead of letting the
# server's timezone decide what the customer picked.
IST = timezone(timedelta(hours=5, minutes=30))


def _parse_local(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=IST) if parsed.tzinfo is None else parsed


# ── Schemas ──────────────────────────────────────────────────────────────────


class PublicCarOut(BaseModel):
    id: int
    name: str
    slug: str
    brand: Optional[str] = None
    model_year: Optional[int] = None
    seating_capacity: Optional[int] = None
    transmission: str = "MANUAL"
    fuel_type: Optional[str] = None
    luggage_capacity: Optional[int] = None
    description: Optional[str] = None
    per_day_price: float
    included_km_per_day: int = 200
    extra_km_rate: float = 0
    extra_hour_rate: float
    included_hours_per_day: int = 24
    security_deposit: float
    minimum_days: int = 1
    city_id: Optional[int] = None
    city_name: Optional[str] = None
    image_url: Optional[str] = None
    gallery: List[str] = []
    features: List[str] = []
    seo_title: Optional[str] = None
    seo_description: Optional[str] = None
    seo_keywords: Optional[str] = None
    is_featured: bool = False
    vehicle_count: int = 0


class QuoteIn(BaseModel):
    car_id: int = Field(..., gt=0)
    pickup_at: str
    return_at: str


class CreateBookingIn(BaseModel):
    car_id: int = Field(..., gt=0)
    pickup_at: str
    return_at: str
    pickup_branch: Optional[str] = Field(None, max_length=300)
    customer_notes: Optional[str] = Field(None, max_length=1000)
    city_id: Optional[int] = Field(None, gt=0)


# ── Helpers ──────────────────────────────────────────────────────────────────


async def _active_car(db: AsyncSession, car_id: int) -> dict:
    row = (
        (
            await db.execute(
                text(_CAR_SELECT + " WHERE c.id = :id AND c.is_active = TRUE"),
                {"id": car_id},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Car is not available.")
    return _car_out(row)


def _public_car(row: dict) -> PublicCarOut:
    return PublicCarOut(
        **{k: row.get(k) for k in PublicCarOut.model_fields if k in row}
    )


# ── Routes ───────────────────────────────────────────────────────────────────


@router.get("/cars", response_model=List[PublicCarOut], tags=["Public Self-Drive"])
async def list_cars(
    city_id: Optional[int] = Query(None, gt=0),
    db: AsyncSession = Depends(get_db),
):
    settings = await load_settings(db)
    if not settings["enabled"]:
        return []
    sql = _CAR_SELECT + " WHERE c.is_active = TRUE"
    params: dict = {}
    if city_id:
        sql += " AND (c.city_id = :city_id OR c.city_id IS NULL)"
        params["city_id"] = city_id
    sql += " ORDER BY c.display_order, c.name"
    rows = (await db.execute(text(sql), params)).mappings().all()
    # A car with a city and no live partner car is shown as unavailable by the
    # website, so the vehicle_count is part of the public payload.
    return [_public_car(_car_out(r)) for r in rows]


@router.get("/cars/{slug}", response_model=PublicCarOut, tags=["Public Self-Drive"])
async def get_car_by_slug(slug: str, db: AsyncSession = Depends(get_db)):
    row = (
        (
            await db.execute(
                text(_CAR_SELECT + " WHERE c.slug = :slug AND c.is_active = TRUE"),
                {"slug": slug},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Car not found.")
    return _public_car(_car_out(row))


@router.get("/settings", tags=["Public Self-Drive"])
async def public_settings(db: AsyncSession = Depends(get_db)):
    settings = await load_settings(db)
    return {
        "enabled": settings["enabled"],
        "min_age": settings["min_age"],
        "default_deposit": float(settings["default_deposit"] or 0),
        "advance_percent": float(settings["advance_percent"] or 100),
        "terms": settings["terms"],
        "km_policy": "INCLUDED_KM",
    }


@router.post("/quote", tags=["Public Self-Drive"])
async def quote(payload: QuoteIn, db: AsyncSession = Depends(get_db)):
    settings = await load_settings(db)
    if not settings["enabled"]:
        raise HTTPException(
            status_code=400, detail="Self-drive rental is not open for booking."
        )
    car = await _active_car(db, payload.car_id)
    pickup_at = _parse_local(payload.pickup_at)
    return_at = _parse_local(payload.return_at)
    q = quote_for(car, pickup_at, return_at)
    return {
        "car_id": car["id"],
        "car_name": car["name"],
        **{k: float(v) if isinstance(v, Decimal) else v for k, v in q.items()},
        "terms": settings["terms"] or car.get("terms") or "",
    }


@router.post("/create-booking", status_code=201, tags=["Public Self-Drive"])
async def create_booking(
    payload: CreateBookingIn,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from app.shared.utilities.mobile import require_real_mobile

    settings = await load_settings(db)
    if not settings["enabled"]:
        raise HTTPException(
            status_code=400, detail="Self-drive rental is not open for booking."
        )
    await require_real_mobile(db, current_user["sub"])

    car = await _active_car(db, payload.car_id)
    pickup_at = _parse_local(payload.pickup_at)
    return_at = _parse_local(payload.return_at)
    if pickup_at < datetime.now(IST):
        raise HTTPException(status_code=400, detail="Pick-up time has already passed.")
    q = quote_for(car, pickup_at, return_at)
    if q["days"] < int(car["minimum_days"] or 1):
        raise HTTPException(
            status_code=400,
            detail=f"Minimum rental is {car['minimum_days']} day(s).",
        )
    city_id = car.get("city_id") or payload.city_id
    if not city_id:
        raise HTTPException(status_code=400, detail="Pick a city for this rental.")

    # Resolve (or lazily create) the customer profile, exactly as cab booking does.
    cust = (
        await db.execute(
            text("SELECT id FROM customers WHERE user_id = :uid"),
            {"uid": str(current_user["sub"])},
        )
    ).fetchone()
    if cust:
        customer_id = cust.id
    else:
        user_row = (
            (
                await db.execute(
                    text("SELECT first_name, last_name FROM users WHERE id = :uid"),
                    {"uid": str(current_user["sub"])},
                )
            )
            .mappings()
            .one_or_none()
        )
        cust_count = (
            await db.execute(text("SELECT COUNT(*) FROM customers"))
        ).scalar() or 0
        customer_id = (
            await db.execute(
                text(
                    """
                    INSERT INTO customers (
                        uuid, user_id, customer_code, first_name, last_name,
                        city_id, is_active, created_at, updated_at
                    ) VALUES (
                        :uuid, :uid, :code, :first, :last, :city, TRUE, NOW(), NOW()
                    ) RETURNING id
                    """
                ),
                {
                    "uuid": str(uuid4()),
                    "uid": str(current_user["sub"]),
                    "code": f"CT-{cust_count + 1:06d}",
                    "first": user_row.get("first_name") if user_row else None,
                    "last": user_row.get("last_name") if user_row else None,
                    "city": city_id,
                },
            )
        ).scalar_one()
        await db.execute(
            text(
                "INSERT INTO customer_wallets "
                "(customer_id, available_balance, hold_balance, wallet_status, "
                "created_at, updated_at) VALUES (:cid, 0, 0, 'ACTIVE', NOW(), NOW()) "
                "ON CONFLICT (customer_id) DO NOTHING"
            ),
            {"cid": customer_id},
        )

    year = datetime.now(timezone.utc).year
    master_seq = (
        await db.execute(text("SELECT nextval('master_bookings_id_seq')"))
    ).scalar()
    master_number = f"WT-MTB-{year}-{master_seq:06d}"
    master_id = (
        await db.execute(
            text(
                """
                INSERT INTO master_bookings (
                    uuid, booking_number, customer_id, city_id, booking_status,
                    payment_status, total_amount, total_paid_amount,
                    journey_start_date, journey_end_date, created_at, updated_at
                ) VALUES (
                    :uuid, :number, :customer, :city, 'PENDING_PAYMENT',
                    'PENDING', :total, 0, :start, :end, NOW(), NOW()
                ) RETURNING id
                """
            ),
            {
                "uuid": str(uuid4()),
                "number": master_number,
                "customer": customer_id,
                "city": city_id,
                "total": money(q["rental_amount"] + q["security_deposit"]),
                "start": pickup_at.date(),
                "end": return_at.date(),
            },
        )
    ).scalar_one()

    seq = (
        await db.execute(text("SELECT nextval('self_drive_bookings_id_seq')"))
    ).scalar()
    booking_number = f"WT-SDR-{year}-{seq:06d}"
    snapshot = {
        "car": car["name"],
        "slug": car["slug"],
        "per_day_price": str(q["per_day_price"]),
        "days": q["days"],
        "rental_amount": str(q["rental_amount"]),
        "security_deposit": str(q["security_deposit"]),
        "advance_percent": str(q["advance_percent"]),
        "included_km_per_day": q["included_km_per_day"],
        "extra_km_rate": str(q["extra_km_rate"]),
        "included_hours_per_day": q["included_hours_per_day"],
        "extra_hour_rate": str(q["extra_hour_rate"]),
        "km_policy": q["km_policy"],
        "city_id": city_id,
        "quoted_at": datetime.now(timezone.utc).isoformat(),
    }
    booking_id = (
        await db.execute(
            text(
                """
                INSERT INTO self_drive_bookings (
                    id, uuid, booking_number, master_booking_id, customer_id,
                    self_drive_car_id, city_id, pickup_branch, pickup_at,
                    return_due_at, days, status, per_day_price,
                    included_km_per_day, extra_km_rate, extra_hour_rate,
                    included_hours_per_day, security_deposit, rental_amount,
                    final_amount, customer_notes, rate_snapshot, terms_snapshot,
                    created_at, updated_at
                ) VALUES (
                    :id, :uuid, :number, :master, :customer,
                    :car, :city, :branch, :pickup,
                    :return, :days, 'PENDING_PAYMENT', :per_day,
                    :included_km, :km_rate, :hour_rate, :included_hours,
                    :deposit, :rental, :rental, :notes,
                    CAST(:snapshot AS jsonb), :terms, NOW(), NOW()
                ) RETURNING id
                """
            ),
            {
                "id": seq,
                "uuid": str(uuid4()),
                "number": booking_number,
                "master": master_id,
                "customer": customer_id,
                "car": car["id"],
                "city": city_id,
                "branch": payload.pickup_branch,
                "pickup": pickup_at,
                "return": return_at,
                "days": q["days"],
                "per_day": q["per_day_price"],
                "included_km": q["included_km_per_day"],
                "km_rate": q["extra_km_rate"],
                "hour_rate": q["extra_hour_rate"],
                "included_hours": q["included_hours_per_day"],
                "deposit": q["security_deposit"],
                "rental": q["rental_amount"],
                "notes": payload.customer_notes,
                "snapshot": json.dumps(snapshot),
                "terms": settings["terms"] or car.get("terms") or "",
            },
        )
    ).scalar_one()

    await db.execute(
        text(
            "INSERT INTO booking_services (master_booking_id, service_type, "
            "service_reference_id, service_status, service_amount, created_at) "
            "VALUES (:master, 'SELF_DRIVE', :ref, 'PENDING_PAYMENT', :amount, NOW())"
        ),
        {
            "master": master_id,
            "ref": booking_id,
            "amount": money(q["rental_amount"]),
        },
    )
    await db.execute(
        text(
            "INSERT INTO booking_timelines "
            "(master_booking_id, event_type, event_description, event_timestamp) "
            "VALUES (:master, 'SELF_DRIVE_BOOKED', :description, NOW())"
        ),
        {
            "master": master_id,
            "description": f"{car['name']} for {q['days']} day(s) from {pickup_at:%d %b %Y %H:%M}.",
        },
    )

    return {
        "booking_id": booking_id,
        "booking_number": booking_number,
        "master_booking_number": master_number,
        "status": "PENDING_PAYMENT",
        "days": q["days"],
        "per_day_price": float(q["per_day_price"]),
        "rental_amount": float(q["rental_amount"]),
        "included_km_per_day": q["included_km_per_day"],
        "included_km_total": q["included_km_total"],
        "extra_km_rate": float(q["extra_km_rate"]),
        "included_hours_per_day": q["included_hours_per_day"],
        "extra_hour_rate": float(q["extra_hour_rate"]),
        "security_deposit": float(q["security_deposit"]),
        "advance_amount": float(q["advance_amount"]),
        "total_payable_at_handover": float(q["total_payable_at_handover"]),
        "pickup_at": pickup_at.isoformat(),
        "return_due_at": return_at.isoformat(),
        "km_policy": q["km_policy"],
        "message": "Booking created. The office will confirm your KYC before hand-over.",
    }


@router.get("/bookings/{booking_number}", tags=["Public Self-Drive"])
async def my_booking(
    booking_number: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = (
        (
            await db.execute(
                text(
                    """
                    SELECT b.*, c.name AS car_name, c.slug AS car_slug,
                           c.image_url AS car_image_url,
                           ci.name AS city_name,
                           v.registration_number AS vehicle_registration
                      FROM self_drive_bookings b
                      LEFT JOIN self_drive_cars c ON c.id = b.self_drive_car_id
                      LEFT JOIN cities ci ON ci.id = b.city_id
                      LEFT JOIN vehicles v ON v.id = b.vehicle_id
                      JOIN customers cu ON cu.id = b.customer_id
                     WHERE b.booking_number = :number
                       AND cu.user_id = :uid
                    """
                ),
                {"number": booking_number, "uid": str(current_user["sub"])},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Booking not found.")
    data = dict(row)
    for key in (
        "per_day_price",
        "extra_km_rate",
        "extra_hour_rate",
        "rental_amount",
        "extra_km",
        "extra_km_amount",
        "security_deposit",
        "final_amount",
        "paid_amount",
        "late_hours",
    ):
        data[key] = float(data.get(key) or 0)
    data.pop("cancelled_by_user_id", None)
    data.pop("settled_by_user_id", None)
    return data
