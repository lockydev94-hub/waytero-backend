# ============================================================
# WAYTERO — ADMIN SELF-DRIVE CAR RENTAL
# File: app/modules/admin/self_drive_api.py
# Prefix: /admin/self-drive  (registered in app/api/router.py)
# Doc Ref: Docs/01_Business_Requirements/SELF_DRIVE_CAR_RENTAL_V1.md
#
# Self-drive is a separate product from Cab Rent (chauffeur-driven DAILY
# packages). A rental day is 24 h from hand-over and includes the car's daily
# km allowance; kilometres beyond it are billed per km, and hours beyond the
# day are billed at the car's extra-hour rate when the office closes the bill.
#
#   Cars       GET/POST /cars, PATCH/DELETE /cars/{id}
#   Settings   GET/PATCH /settings       (terms, deposit default, enable flag)
#   Bookings   GET /bookings, GET /bookings/{id}
#              POST /bookings/{id}/verify-kyc | assign | cancel
#              POST /bookings/{id}/payment | close | settle
#
# Money is written only by the office: the partner submits a return inspection
# and the admin finalises the bill, the deposit and the settlement.
# ============================================================

import json
import math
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

router = APIRouter()

_OPEN_STATUSES = (
    "PENDING_PAYMENT",
    "CONFIRMED",
    "KYC_VERIFIED",
    "PENDING_ASSIGNMENT",
    "PENDING_PARTNER_ACCEPTANCE",
    "ASSIGNED",
    "ON_RENT",
    "RETURNED",
    "BILL_PENDING",
)


# ── Shared helpers (also used by the public API) ─────────────────────────────


def money(value) -> Decimal:
    if value is None:
        return Decimal("0.00")
    return Decimal(str(value)).quantize(Decimal("0.01"))


def rental_days(pickup_at: datetime, return_at: datetime) -> int:
    """Whole 24-hour days, rounded up, minimum one rental day."""
    seconds = (return_at - pickup_at).total_seconds()
    return max(1, math.ceil(seconds / 86400))


def _parse_dt(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date/time.")


def _slugify(value: str) -> str:
    out = value.lower().replace("+", "").replace("/", " ")
    cleaned = "".join(ch if ch.isalnum() else "-" for ch in out)
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned.strip("-")


def _json_list(value) -> list:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return []
    return value or []


async def load_settings(db: AsyncSession) -> dict:
    rows = (
        (
            await db.execute(
                text(
                    """
                    SELECT config_key, config_value
                      FROM system_configurations
                     WHERE config_key LIKE 'SELF_DRIVE%'
                    """
                )
            )
        )
        .mappings()
        .all()
    )
    cfg = {r["config_key"]: (r["config_value"] or "") for r in rows}
    return {
        "enabled": cfg.get("SELF_DRIVE_ENABLED", "true").lower() == "true",
        "default_deposit": cfg.get("SELF_DRIVE_DEFAULT_DEPOSIT", "5000"),
        "min_age": cfg.get("SELF_DRIVE_MIN_AGE", "21"),
        "advance_percent": cfg.get("SELF_DRIVE_ADVANCE_PERCENT", "100"),
        "default_included_km_per_day": cfg.get("SELF_DRIVE_DEFAULT_INCLUDED_KM", "200"),
        "default_extra_km_rate": cfg.get("SELF_DRIVE_DEFAULT_EXTRA_KM_RATE", "12"),
        "default_included_hours_per_day": cfg.get(
            "SELF_DRIVE_DEFAULT_INCLUDED_HOURS", "24"
        ),
        "terms": cfg.get("SELF_DRIVE_TERMS", ""),
    }


def _car_out(row) -> dict:
    data = dict(row)
    for key in ("gallery", "features"):
        data[key] = _json_list(data.get(key))
    data["per_day_price"] = float(data.get("per_day_price") or 0)
    data["extra_km_rate"] = float(data.get("extra_km_rate") or 0)
    data["extra_hour_rate"] = float(data.get("extra_hour_rate") or 0)
    data["included_km_per_day"] = int(data.get("included_km_per_day") or 200)
    data["included_hours_per_day"] = int(data.get("included_hours_per_day") or 24)
    data["security_deposit"] = float(data.get("security_deposit") or 0)
    data["advance_percent"] = float(data.get("advance_percent") or 100)
    data["vehicle_count"] = int(data.get("vehicle_count") or 0)
    return data


_CAR_SELECT = """
    SELECT c.*, ci.name AS city_name,
           (SELECT COUNT(*)
              FROM vehicles v
             WHERE v.self_drive_car_id = c.id
               AND v.is_self_drive = TRUE
               AND v.status = 'ACTIVE'
               AND v.deleted_at IS NULL) AS vehicle_count
      FROM self_drive_cars c
      LEFT JOIN cities ci ON ci.id = c.city_id
"""


async def get_car(db: AsyncSession, car_id: int) -> dict:
    row = (
        (await db.execute(text(_CAR_SELECT + " WHERE c.id = :id"), {"id": car_id}))
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Self-drive car not found.")
    return _car_out(row)


def quote_for(car: dict, pickup_at: datetime, return_at: datetime) -> dict:
    if return_at <= pickup_at:
        raise HTTPException(
            status_code=400, detail="Return date/time must be after pick-up."
        )
    days = rental_days(pickup_at, return_at)
    per_day = money(car["per_day_price"])
    rental = money(per_day * days)
    deposit = money(car["security_deposit"])
    advance_percent = money(car.get("advance_percent") or 100)
    advance = money(rental * advance_percent / Decimal("100"))
    included_km_per_day = int(car.get("included_km_per_day") or 200)
    included_hours_per_day = int(car.get("included_hours_per_day") or 24)
    return {
        "days": days,
        "per_day_price": per_day,
        "rental_amount": rental,
        "included_km_per_day": included_km_per_day,
        "included_km_total": included_km_per_day * days,
        "extra_km_rate": money(car.get("extra_km_rate") or 0),
        "included_hours_per_day": included_hours_per_day,
        "extra_hour_rate": money(car.get("extra_hour_rate") or 0),
        "security_deposit": deposit,
        "advance_percent": advance_percent,
        "advance_amount": advance,
        "total_payable_at_handover": money(rental + deposit),
        "km_policy": "INCLUDED_KM",
    }


# ── Schemas ──────────────────────────────────────────────────────────────────


class CarCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    slug: Optional[str] = Field(None, max_length=160)
    brand: Optional[str] = Field(None, max_length=80)
    model_year: Optional[int] = Field(None, ge=1990, le=2100)
    vehicle_category_id: Optional[int] = Field(None, gt=0)
    seating_capacity: Optional[int] = Field(None, ge=1, le=20)
    transmission: str = Field("MANUAL", pattern="^(MANUAL|AUTOMATIC)$")
    fuel_type: Optional[str] = Field(None, max_length=30)
    luggage_capacity: Optional[int] = Field(None, ge=0, le=20)
    description: Optional[str] = Field(None, max_length=3000)
    per_day_price: Decimal = Field(..., gt=0)
    included_km_per_day: int = Field(200, ge=0, le=2000)
    extra_km_rate: Decimal = Field(Decimal("12"), ge=0)
    extra_hour_rate: Decimal = Field(Decimal("0"), ge=0)
    included_hours_per_day: int = Field(24, ge=1, le=72)
    security_deposit: Decimal = Field(Decimal("5000"), ge=0)
    minimum_days: int = Field(1, ge=1, le=90)
    advance_percent: Decimal = Field(Decimal("100"), ge=0, le=100)
    city_id: Optional[int] = Field(None, gt=0)
    image_url: Optional[str] = Field(None, max_length=1000)
    gallery: List[str] = Field(default_factory=list)
    features: List[str] = Field(default_factory=list)
    terms: Optional[str] = Field(None, max_length=20000)
    seo_title: Optional[str] = Field(None, max_length=120)
    seo_description: Optional[str] = Field(None, max_length=320)
    seo_keywords: Optional[str] = Field(None, max_length=500)
    display_order: int = Field(0, ge=0, le=9999)
    is_featured: bool = False
    is_active: bool = True


class CarUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=120)
    slug: Optional[str] = Field(None, max_length=160)
    brand: Optional[str] = Field(None, max_length=80)
    model_year: Optional[int] = Field(None, ge=1990, le=2100)
    vehicle_category_id: Optional[int] = Field(None, gt=0)
    seating_capacity: Optional[int] = Field(None, ge=1, le=20)
    transmission: Optional[str] = Field(None, pattern="^(MANUAL|AUTOMATIC)$")
    fuel_type: Optional[str] = Field(None, max_length=30)
    luggage_capacity: Optional[int] = Field(None, ge=0, le=20)
    description: Optional[str] = Field(None, max_length=3000)
    per_day_price: Optional[Decimal] = Field(None, gt=0)
    included_km_per_day: Optional[int] = Field(None, ge=0, le=2000)
    extra_km_rate: Optional[Decimal] = Field(None, ge=0)
    extra_hour_rate: Optional[Decimal] = Field(None, ge=0)
    included_hours_per_day: Optional[int] = Field(None, ge=1, le=72)
    security_deposit: Optional[Decimal] = Field(None, ge=0)
    minimum_days: Optional[int] = Field(None, ge=1, le=90)
    advance_percent: Optional[Decimal] = Field(None, ge=0, le=100)
    city_id: Optional[int] = Field(None, gt=0)
    image_url: Optional[str] = Field(None, max_length=1000)
    gallery: Optional[List[str]] = None
    features: Optional[List[str]] = None
    terms: Optional[str] = Field(None, max_length=20000)
    seo_title: Optional[str] = Field(None, max_length=120)
    seo_description: Optional[str] = Field(None, max_length=320)
    seo_keywords: Optional[str] = Field(None, max_length=500)
    display_order: Optional[int] = Field(None, ge=0, le=9999)
    is_featured: Optional[bool] = None
    is_active: Optional[bool] = None


class SettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    default_deposit: Optional[Decimal] = Field(None, ge=0)
    min_age: Optional[int] = Field(None, ge=18, le=80)
    advance_percent: Optional[Decimal] = Field(None, ge=0, le=100)
    default_included_km_per_day: Optional[int] = Field(None, ge=0, le=2000)
    default_extra_km_rate: Optional[Decimal] = Field(None, ge=0)
    default_included_hours_per_day: Optional[int] = Field(None, ge=1, le=72)
    terms: Optional[str] = Field(None, max_length=20000)


class FleetIn(BaseModel):
    is_self_drive: bool
    self_drive_car_id: Optional[int] = Field(None, gt=0)


class AdminQuoteIn(BaseModel):
    car_id: int = Field(..., gt=0)
    pickup_at: str
    return_at: str


class AdminBookingCreateIn(BaseModel):
    """A self-drive rental the office is booking on a customer's behalf
    (phone enquiry, walk-in or an agent's request). The price always comes
    from the same `quote_for` the website uses, so the desk cannot type a
    fare the customer would not see online."""

    customer_id: int = Field(..., gt=0)
    car_id: int = Field(..., gt=0)
    pickup_at: str
    return_at: str
    city_id: Optional[int] = Field(None, gt=0)
    pickup_branch: Optional[str] = Field(None, max_length=300)
    customer_notes: Optional[str] = Field(None, max_length=1000)
    # The office usually takes the advance at the counter. When true the
    # booking starts CONFIRMED with an ADVANCE payment row, so it can go
    # straight to partner assignment; false leaves it PENDING_PAYMENT.
    collect_advance: bool = True
    payment_method: str = Field("CASH", max_length=30)
    reference: Optional[str] = Field(None, max_length=120)


class AssignIn(BaseModel):
    partner_id: int = Field(..., gt=0)
    vehicle_id: Optional[int] = Field(None, gt=0)
    note: Optional[str] = Field(None, max_length=500)


class CancelIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500)


class KycIn(BaseModel):
    documents: List[dict] = Field(default_factory=list)
    note: Optional[str] = Field(None, max_length=500)


class PaymentIn(BaseModel):
    payment_type: str = Field(
        ..., pattern="^(ADVANCE|BALANCE|SECURITY_DEPOSIT|DEPOSIT_REFUND)$"
    )
    amount: Decimal = Field(..., gt=0)
    payment_method: str = Field("CASH", max_length=30)
    reference: Optional[str] = Field(None, max_length=120)


class CloseIn(BaseModel):
    # Odometer difference from the return minus the hand-over inspection. The
    # bill adds only the kilometres beyond the included allowance.
    driven_km: Optional[Decimal] = Field(None, ge=0)
    late_hours: Decimal = Field(Decimal("0"), ge=0)
    fuel_shortfall_amount: Decimal = Field(Decimal("0"), ge=0)
    damage_amount: Decimal = Field(Decimal("0"), ge=0)
    cleaning_amount: Decimal = Field(Decimal("0"), ge=0)
    challan_amount: Decimal = Field(Decimal("0"), ge=0)
    other_amount: Decimal = Field(Decimal("0"), ge=0)
    discount_amount: Decimal = Field(Decimal("0"), ge=0)
    refund_deposit: bool = True
    notes: Optional[str] = Field(None, max_length=2000)


class SettleIn(BaseModel):
    reference: Optional[str] = Field(None, max_length=120)


# ── Cars ─────────────────────────────────────────────────────────────────────


@router.get("/cars", tags=["Admin Self-Drive"])
async def list_cars(
    active_only: bool = Query(False),
    city_id: Optional[int] = Query(None, gt=0),
    db: AsyncSession = Depends(get_db),
):
    sql = _CAR_SELECT + " WHERE TRUE"
    params: dict = {}
    if active_only:
        sql += " AND c.is_active = TRUE"
    if city_id:
        sql += " AND c.city_id = :city_id"
        params["city_id"] = city_id
    sql += " ORDER BY c.display_order, c.name"
    rows = (await db.execute(text(sql), params)).mappings().all()
    return [_car_out(r) for r in rows]


@router.post("/cars", status_code=201, tags=["Admin Self-Drive"])
async def create_car(payload: CarCreate, db: AsyncSession = Depends(get_db)):
    slug = _slugify(payload.slug or payload.name)
    if not slug:
        raise HTTPException(status_code=400, detail="Enter a valid car name.")
    if (
        await db.execute(
            text("SELECT 1 FROM self_drive_cars WHERE slug = :slug"), {"slug": slug}
        )
    ).scalar():
        raise HTTPException(
            status_code=409, detail=f"Another car already uses the slug '{slug}'."
        )

    data = payload.model_dump(exclude={"gallery", "features", "slug"})
    data.update(
        slug=slug,
        gallery=json.dumps(payload.gallery),
        features=json.dumps(payload.features),
    )
    car_id = (
        await db.execute(
            text(
                """
                INSERT INTO self_drive_cars (
                    name, slug, brand, model_year, vehicle_category_id,
                    seating_capacity, transmission, fuel_type, luggage_capacity,
                    description, per_day_price, included_km_per_day,
                    extra_km_rate, extra_hour_rate, included_hours_per_day,
                    security_deposit, minimum_days, advance_percent, city_id,
                    image_url, gallery, features, terms, seo_title,
                    seo_description, seo_keywords, display_order, is_featured,
                    is_active
                ) VALUES (
                    :name, :slug, :brand, :model_year, :vehicle_category_id,
                    :seating_capacity, :transmission, :fuel_type, :luggage_capacity,
                    :description, :per_day_price, :included_km_per_day,
                    :extra_km_rate, :extra_hour_rate, :included_hours_per_day,
                    :security_deposit, :minimum_days, :advance_percent, :city_id,
                    :image_url,
                    CAST(:gallery AS jsonb), CAST(:features AS jsonb), :terms,
                    :seo_title, :seo_description, :seo_keywords,
                    :display_order, :is_featured, :is_active
                ) RETURNING id
                """
            ),
            data,
        )
    ).scalar_one()
    return await get_car(db, car_id)


@router.patch("/cars/{car_id}", tags=["Admin Self-Drive"])
async def update_car(
    car_id: int, payload: CarUpdate, db: AsyncSession = Depends(get_db)
):
    current = await get_car(db, car_id)
    fields = payload.model_dump(exclude_unset=True)
    if "slug" in fields:
        slug = _slugify(fields.pop("slug") or "")
        if not slug:
            raise HTTPException(status_code=400, detail="Slug cannot be empty.")
        fields["slug"] = slug
    if "gallery" in fields:
        fields["gallery"] = json.dumps(fields["gallery"])
    if "features" in fields:
        fields["features"] = json.dumps(fields["features"])
    if not fields:
        return current

    assignments = []
    for key in fields:
        if key in ("gallery", "features"):
            assignments.append(f"{key} = CAST(:{key} AS jsonb)")
        else:
            assignments.append(f"{key} = :{key}")
    assignments.append("updated_at = NOW()")
    fields["car_id"] = car_id
    await db.execute(
        text(f"UPDATE self_drive_cars SET {', '.join(assignments)} WHERE id = :car_id"),
        fields,
    )
    return await get_car(db, car_id)


@router.delete("/cars/{car_id}", tags=["Admin Self-Drive"])
async def delete_car(car_id: int, db: AsyncSession = Depends(get_db)):
    name = (
        await db.execute(
            text("SELECT name FROM self_drive_cars WHERE id = :id"), {"id": car_id}
        )
    ).scalar()
    if not name:
        raise HTTPException(status_code=404, detail="Self-drive car not found.")
    live = (
        await db.execute(
            text(
                "SELECT 1 FROM self_drive_bookings "
                "WHERE self_drive_car_id = :id AND status = ANY(:open) LIMIT 1"
            ),
            {"id": car_id, "open": list(_OPEN_STATUSES)},
        )
    ).scalar()
    if live:
        raise HTTPException(
            status_code=409,
            detail="This car has live bookings. Deactivate it instead of deleting.",
        )
    # Booking rows keep their price snapshot; the FK is SET NULL.
    await db.execute(text("DELETE FROM self_drive_cars WHERE id = :id"), {"id": car_id})
    return {"success": True, "message": f"Self-drive car '{name}' deleted."}


# ── Settings ─────────────────────────────────────────────────────────────────


@router.get("/settings", tags=["Admin Self-Drive"])
async def get_settings(db: AsyncSession = Depends(get_db)):
    return await load_settings(db)


@router.patch("/settings", tags=["Admin Self-Drive"])
async def update_settings(payload: SettingsUpdate, db: AsyncSession = Depends(get_db)):
    mapping = {
        "enabled": "SELF_DRIVE_ENABLED",
        "default_deposit": "SELF_DRIVE_DEFAULT_DEPOSIT",
        "min_age": "SELF_DRIVE_MIN_AGE",
        "advance_percent": "SELF_DRIVE_ADVANCE_PERCENT",
        "default_included_km_per_day": "SELF_DRIVE_DEFAULT_INCLUDED_KM",
        "default_extra_km_rate": "SELF_DRIVE_DEFAULT_EXTRA_KM_RATE",
        "default_included_hours_per_day": "SELF_DRIVE_DEFAULT_INCLUDED_HOURS",
        "terms": "SELF_DRIVE_TERMS",
    }
    for field, key in mapping.items():
        value = getattr(payload, field)
        if value is None:
            continue
        stored = str(value).lower() if isinstance(value, bool) else str(value)
        updated = (
            await db.execute(
                text(
                    "UPDATE system_configurations SET config_value = :value, "
                    "updated_at = NOW() WHERE config_key = :key RETURNING id"
                ),
                {"key": key, "value": stored},
            )
        ).scalar()
        if not updated:
            await db.execute(
                text(
                    "INSERT INTO system_configurations "
                    "(config_key, config_value, description, updated_at) "
                    "VALUES (:key, :value, 'Self-drive rental setting', NOW())"
                ),
                {"key": key, "value": stored},
            )
    return await load_settings(db)


# ── Assignment lookups ───────────────────────────────────────────────────────


@router.get("/partners", tags=["Admin Self-Drive"])
async def list_assignable_partners(
    city_id: Optional[int] = Query(None, gt=0),
    db: AsyncSession = Depends(get_db),
):
    sql = """
        SELECT p.id, p.business_name, p.owner_name, p.mobile, p.status, p.city_id,
               ci.name AS city_name,
               (SELECT COUNT(*) FROM vehicles v
                 WHERE v.partner_id = p.id
                   AND v.is_self_drive = TRUE
                   AND v.status = 'ACTIVE'
                   AND v.deleted_at IS NULL) AS self_drive_vehicles
          FROM partners p
          LEFT JOIN cities ci ON ci.id = p.city_id
         WHERE p.deleted_at IS NULL
           AND p.status IN ('ACTIVE', 'APPROVED')
    """
    params: dict = {}
    if city_id:
        sql += " AND p.city_id = :city_id"
        params["city_id"] = city_id
    sql += " ORDER BY p.business_name NULLS LAST, p.owner_name"
    rows = (await db.execute(text(sql), params)).mappings().all()
    return [dict(r) for r in rows]


@router.get("/fleet", tags=["Admin Self-Drive"])
async def list_partner_fleet(
    partner_id: Optional[int] = Query(None, gt=0),
    q: Optional[str] = Query(None, max_length=80),
    db: AsyncSession = Depends(get_db),
):
    """Every active partner vehicle, flagged or not, so the office can mark a
    real car as self-drive before it can be assigned."""
    sql = """
        SELECT v.id, v.partner_id, v.registration_number, v.vehicle_brand,
               v.vehicle_model, v.seating_capacity, v.fuel_type, v.status,
               v.is_self_drive, v.self_drive_car_id,
               c.name AS self_drive_car_name,
               p.business_name, p.owner_name, p.mobile AS partner_mobile,
               (SELECT COUNT(*) FROM self_drive_bookings b
                 WHERE b.vehicle_id = v.id
                   AND b.status IN ('ASSIGNED', 'ON_RENT')) AS live_rentals
          FROM vehicles v
          JOIN partners p ON p.id = v.partner_id
          LEFT JOIN self_drive_cars c ON c.id = v.self_drive_car_id
         WHERE v.deleted_at IS NULL
           AND v.status = 'ACTIVE'
    """
    params: dict = {}
    if partner_id:
        sql += " AND v.partner_id = :partner_id"
        params["partner_id"] = partner_id
    if q:
        sql += " AND (v.registration_number ILIKE :q OR v.vehicle_model ILIKE :q OR p.business_name ILIKE :q)"
        params["q"] = f"%{q.strip()}%"
    sql += " ORDER BY p.business_name NULLS LAST, v.registration_number"
    rows = (await db.execute(text(sql), params)).mappings().all()
    return [dict(r) for r in rows]


@router.patch("/fleet/{vehicle_id}", tags=["Admin Self-Drive"])
async def update_fleet_vehicle(
    vehicle_id: int, payload: FleetIn, db: AsyncSession = Depends(get_db)
):
    exists = (
        await db.execute(
            text("SELECT 1 FROM vehicles WHERE id = :id AND deleted_at IS NULL"),
            {"id": vehicle_id},
        )
    ).scalar()
    if not exists:
        raise HTTPException(status_code=404, detail="Vehicle not found.")
    car_id = payload.self_drive_car_id
    if payload.is_self_drive and not car_id:
        car_id = (
            await db.execute(
                text("SELECT self_drive_car_id FROM vehicles WHERE id = :id"),
                {"id": vehicle_id},
            )
        ).scalar()
        if not car_id:
            raise HTTPException(
                status_code=400,
                detail="Pick the self-drive car this vehicle will serve.",
            )
    if car_id:
        car = (
            await db.execute(
                text(
                    "SELECT 1 FROM self_drive_cars WHERE id = :id AND is_active = TRUE"
                ),
                {"id": car_id},
            )
        ).scalar()
        if not car:
            raise HTTPException(status_code=400, detail="Self-drive car not found.")
    await db.execute(
        text(
            "UPDATE vehicles SET is_self_drive = :enabled, "
            "self_drive_car_id = :car_id, updated_at = NOW() WHERE id = :id"
        ),
        {
            "enabled": payload.is_self_drive,
            "car_id": car_id if payload.is_self_drive else None,
            "id": vehicle_id,
        },
    )
    row = (
        (
            await db.execute(
                text(
                    """
                    SELECT v.id, v.registration_number, v.is_self_drive,
                           v.self_drive_car_id, c.name AS self_drive_car_name
                      FROM vehicles v
                      LEFT JOIN self_drive_cars c ON c.id = v.self_drive_car_id
                     WHERE v.id = :id
                    """
                ),
                {"id": vehicle_id},
            )
        )
        .mappings()
        .one()
    )
    return dict(row)


@router.get("/vehicles", tags=["Admin Self-Drive"])
async def list_self_drive_vehicles(
    partner_id: Optional[int] = Query(None, gt=0),
    car_id: Optional[int] = Query(None, gt=0),
    db: AsyncSession = Depends(get_db),
):
    sql = """
        SELECT v.id, v.partner_id, v.registration_number, v.vehicle_brand,
               v.vehicle_model, v.cab_model_id, v.self_drive_car_id,
               v.seating_capacity, v.fuel_type, v.status,
               c.name AS self_drive_car_name
          FROM vehicles v
          LEFT JOIN self_drive_cars c ON c.id = v.self_drive_car_id
         WHERE v.deleted_at IS NULL
           AND v.status = 'ACTIVE'
           AND (v.is_self_drive = TRUE OR v.self_drive_car_id IS NOT NULL)
    """
    params: dict = {}
    if partner_id:
        sql += " AND v.partner_id = :partner_id"
        params["partner_id"] = partner_id
    if car_id:
        sql += " AND v.self_drive_car_id = :car_id"
        params["car_id"] = car_id
    sql += " ORDER BY v.registration_number"
    rows = (await db.execute(text(sql), params)).mappings().all()
    return [dict(r) for r in rows]


# ── Bookings ─────────────────────────────────────────────────────────────────


_BOOKING_SELECT = """
    SELECT b.*,
           c.name AS car_name, c.slug AS car_slug,
           ci.name AS city_name,
           p.business_name AS partner_business_name, p.owner_name AS partner_owner_name,
           p.mobile AS partner_mobile,
           v.registration_number AS vehicle_registration,
           cu.first_name, cu.last_name,
           u.mobile_number AS customer_mobile,
           m.booking_status AS master_status,
           (SELECT i.odometer_km FROM self_drive_inspections i
             WHERE i.booking_id = b.id AND i.kind = 'HANDOVER'
             ORDER BY i.id DESC LIMIT 1) AS handover_odometer,
           (SELECT i.odometer_km FROM self_drive_inspections i
             WHERE i.booking_id = b.id AND i.kind = 'RETURN'
             ORDER BY i.id DESC LIMIT 1) AS return_odometer
      FROM self_drive_bookings b
      LEFT JOIN self_drive_cars c ON c.id = b.self_drive_car_id
      LEFT JOIN cities ci ON ci.id = b.city_id
      LEFT JOIN partners p ON p.id = b.partner_id
      LEFT JOIN vehicles v ON v.id = b.vehicle_id
      LEFT JOIN customers cu ON cu.id = b.customer_id
      LEFT JOIN users u ON u.id = cu.user_id
      LEFT JOIN master_bookings m ON m.id = b.master_booking_id
"""

_NUMERIC_FIELDS = (
    "per_day_price",
    "extra_km_rate",
    "extra_hour_rate",
    "security_deposit",
    "rental_amount",
    "addon_amount",
    "extra_km",
    "extra_km_amount",
    "extra_hour_amount",
    "late_hours",
    "fuel_shortfall_amount",
    "damage_amount",
    "cleaning_amount",
    "challan_amount",
    "other_amount",
    "discount_amount",
    "final_amount",
    "paid_amount",
    "deposit_held",
    "deposit_refunded",
    "deposit_forfeited",
    "platform_commission",
    "partner_payout",
    "gst_rate",
    "gst_amount",
)


def _booking_out(row) -> dict:
    data = dict(row)
    for key in _NUMERIC_FIELDS:
        data[key] = float(data.get(key) or 0)
    for key in ("kyc_documents", "rate_snapshot"):
        data[key] = (
            json.loads(data[key]) if isinstance(data.get(key), str) else data.get(key)
        )
    data["customer_name"] = (
        " ".join(
            part for part in (data.get("first_name"), data.get("last_name")) if part
        )
        or None
    )
    return data


async def _get_booking(db: AsyncSession, booking_id: int) -> dict:
    row = (
        (
            await db.execute(
                text(_BOOKING_SELECT + " WHERE b.id = :id"), {"id": booking_id}
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Self-drive booking not found.")
    out = _booking_out(row)
    inspections = (
        (
            await db.execute(
                text(
                    "SELECT * FROM self_drive_inspections WHERE booking_id = :id "
                    "ORDER BY id"
                ),
                {"id": booking_id},
            )
        )
        .mappings()
        .all()
    )
    out["inspections"] = [
        {
            **dict(i),
            "photos": _json_list(i["photos"]),
            "accessories": _json_list(i["accessories"]),
            "checklist": _json_list(i["checklist"]),
            "odometer_km": float(i["odometer_km"]) if i["odometer_km"] else None,
        }
        for i in inspections
    ]
    timeline = (
        (
            await db.execute(
                text(
                    "SELECT event_type, event_description, event_timestamp "
                    "FROM booking_timelines WHERE master_booking_id = :mb "
                    "ORDER BY id"
                ),
                {"mb": out["master_booking_id"]},
            )
        )
        .mappings()
        .all()
    )
    out["timeline"] = [dict(t) for t in timeline]
    return out


async def _timeline(db: AsyncSession, master_booking_id: int, event: str, text_: str):
    await db.execute(
        text(
            "INSERT INTO booking_timelines "
            "(master_booking_id, event_type, event_description, event_timestamp) "
            "VALUES (:mb, :event, :description, NOW())"
        ),
        {"mb": master_booking_id, "event": event, "description": text_},
    )


async def _load_booking_row(db: AsyncSession, booking_id: int):
    row = (
        (
            await db.execute(
                text("SELECT * FROM self_drive_bookings WHERE id = :id FOR UPDATE"),
                {"id": booking_id},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Self-drive booking not found.")
    return row


# The desk types a datetime-local value ("YYYY-MM-DDTHH:MM"), which means
# Indian wall-clock time — pin it instead of letting the server timezone decide.
IST = timezone(timedelta(hours=5, minutes=30))


def _parse_local(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date/time.")
    return parsed.replace(tzinfo=IST) if parsed.tzinfo is None else parsed


@router.post("/bookings/quote", tags=["Admin Self-Drive"])
async def admin_quote(payload: AdminQuoteIn, db: AsyncSession = Depends(get_db)):
    """Price a rental before the office commits to it."""
    car = await get_car(db, payload.car_id)
    pickup_at = _parse_local(payload.pickup_at)
    return_at = _parse_local(payload.return_at)
    q = quote_for(car, pickup_at, return_at)
    return {
        "car_id": car["id"],
        "car_name": car["name"],
        "seating_capacity": car.get("seating_capacity"),
        "transmission": car.get("transmission"),
        "minimum_days": int(car.get("minimum_days") or 1),
        "per_day_price": float(car["per_day_price"]),
        "pickup_at": pickup_at.isoformat(),
        "return_due_at": return_at.isoformat(),
        **{k: float(v) if isinstance(v, Decimal) else v for k, v in q.items()},
        "terms": car.get("terms") or "",
    }


@router.post("/bookings", status_code=201, tags=["Admin Self-Drive"])
async def create_booking(
    payload: AdminBookingCreateIn,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Book a self-drive rental for an existing customer from the office.

    Same money as the website: `quote_for` on the stored car price, days
    rounded up from the requested pick-up, deposit held separately. The only
    difference is who the booking belongs to and whether the advance was
    taken at the counter.
    """
    car = await get_car(db, payload.car_id)
    if not car.get("is_active"):
        raise HTTPException(status_code=400, detail="That car is not active.")

    customer = (
        (
            await db.execute(
                text(
                    """
                    SELECT cu.id, cu.first_name, cu.last_name, cu.city_id,
                           u.mobile_number, u.is_active
                      FROM customers cu
                      JOIN users u ON u.id = cu.user_id
                     WHERE cu.id = :cid AND cu.deleted_at IS NULL
                    """
                ),
                {"cid": payload.customer_id},
            )
        )
        .mappings()
        .first()
    )
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found.")
    if not customer["is_active"]:
        raise HTTPException(
            status_code=400, detail="That customer account is inactive."
        )

    pickup_at = _parse_local(payload.pickup_at)
    return_at = _parse_local(payload.return_at)
    q = quote_for(car, pickup_at, return_at)
    minimum_days = int(car.get("minimum_days") or 1)
    if q["days"] < minimum_days:
        raise HTTPException(
            status_code=400,
            detail=f"Minimum rental is {minimum_days} day(s).",
        )

    city_id = car.get("city_id") or payload.city_id or customer["city_id"]
    if not city_id:
        raise HTTPException(status_code=400, detail="Pick a city for this rental.")

    settings = await load_settings(db)
    status = "CONFIRMED" if payload.collect_advance else "PENDING_PAYMENT"
    advance = q["advance_amount"] if payload.collect_advance else money(0)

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
                    :uuid, :number, :customer, :city, :status,
                    :payment_status, :total, :paid, :start, :end, NOW(), NOW()
                ) RETURNING id
                """
            ),
            {
                "uuid": str(uuid4()),
                "number": master_number,
                "customer": payload.customer_id,
                "city": city_id,
                "status": status,
                "payment_status": "PARTIAL" if advance > 0 else "PENDING",
                "total": money(q["rental_amount"] + q["security_deposit"]),
                "paid": advance,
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
        "booked_by": "OFFICE",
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
                    final_amount, paid_amount, customer_notes, rate_snapshot,
                    terms_snapshot, created_at, updated_at
                ) VALUES (
                    :id, :uuid, :number, :master, :customer,
                    :car, :city, :branch, :pickup,
                    :return, :days, :status, :per_day,
                    :included_km, :km_rate, :hour_rate, :included_hours,
                    :deposit, :rental, :rental, :paid, :notes,
                    CAST(:snapshot AS jsonb), :terms, NOW(), NOW()
                ) RETURNING id
                """
            ),
            {
                "id": seq,
                "uuid": str(uuid4()),
                "number": booking_number,
                "master": master_id,
                "customer": payload.customer_id,
                "car": car["id"],
                "city": city_id,
                "branch": payload.pickup_branch or (car.get("city_name") or None),
                "pickup": pickup_at,
                "return": return_at,
                "days": q["days"],
                "status": status,
                "per_day": q["per_day_price"],
                "included_km": q["included_km_per_day"],
                "km_rate": q["extra_km_rate"],
                "hour_rate": q["extra_hour_rate"],
                "included_hours": q["included_hours_per_day"],
                "deposit": q["security_deposit"],
                "rental": q["rental_amount"],
                "paid": advance,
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
            "VALUES (:master, 'SELF_DRIVE', :ref, :status, :amount, NOW())"
        ),
        {
            "master": master_id,
            "ref": booking_id,
            "status": status,
            "amount": money(q["rental_amount"]),
        },
    )

    if advance > 0:
        pay_seq = (await db.execute(text("SELECT nextval('payments_id_seq')"))).scalar()
        await db.execute(
            text(
                """
                INSERT INTO payments (
                    uuid, payment_number, master_booking_id, customer_id,
                    payment_type, payment_method, payment_status, amount,
                    received_by, collected_by_user_id, collected_by_role,
                    gateway_reference, payment_datetime, created_at
                ) VALUES (
                    :uuid, :number, :mb, :customer, 'ADVANCE', :method, 'SUCCESS',
                    :amount, 'ADMIN', :uid, 'ADMIN', :ref, NOW(), NOW()
                )
                """
            ),
            {
                "uuid": str(uuid4()),
                "number": f"WT-SDP-{year}-{pay_seq:06d}",
                "mb": master_id,
                "customer": payload.customer_id,
                "method": payload.payment_method,
                "amount": advance,
                "uid": str(current_user["sub"]),
                "ref": payload.reference,
            },
        )

    who = (
        " ".join(
            part for part in (customer["first_name"], customer["last_name"]) if part
        )
        or customer["mobile_number"]
    )
    await _timeline(
        db,
        master_id,
        "SELF_DRIVE_BOOKED",
        f"Booked by the office for {who} ({customer['mobile_number']}) — "
        f"{car['name']} for {q['days']} day(s) from {pickup_at:%d %b %Y %H:%M}.",
    )
    if advance > 0:
        await _timeline(
            db,
            master_id,
            "SELF_DRIVE_PAYMENT",
            f"ADVANCE ₹{advance} via {payload.payment_method}"
            + (f" ({payload.reference})" if payload.reference else ""),
        )

    out = await _get_booking(db, booking_id)
    out["quote"] = {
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
    }
    return out


@router.get("/bookings", tags=["Admin Self-Drive"])
async def list_bookings(
    status: Optional[str] = Query(None, max_length=40),
    q: Optional[str] = Query(None, max_length=80),
    partner_id: Optional[int] = Query(None, gt=0),
    db: AsyncSession = Depends(get_db),
):
    sql = _BOOKING_SELECT + " WHERE TRUE"
    params: dict = {}
    if status:
        sql += " AND b.status = :status"
        params["status"] = status.upper()
    if partner_id:
        sql += " AND b.partner_id = :partner_id"
        params["partner_id"] = partner_id
    if q:
        sql += (
            " AND (b.booking_number ILIKE :q OR c.name ILIKE :q"
            " OR u.mobile_number ILIKE :q OR v.registration_number ILIKE :q)"
        )
        params["q"] = f"%{q.strip()}%"
    sql += " ORDER BY b.created_at DESC LIMIT 300"
    rows = (await db.execute(text(sql), params)).mappings().all()
    return [_booking_out(r) for r in rows]


@router.get("/bookings/{booking_id}", tags=["Admin Self-Drive"])
async def get_booking(booking_id: int, db: AsyncSession = Depends(get_db)):
    return await _get_booking(db, booking_id)


@router.post("/bookings/{booking_id}/verify-kyc", tags=["Admin Self-Drive"])
async def verify_kyc(
    booking_id: int,
    payload: KycIn,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await _load_booking_row(db, booking_id)
    if row["status"] not in ("CONFIRMED", "PENDING_ASSIGNMENT", "KYC_VERIFIED"):
        raise HTTPException(
            status_code=409,
            detail=f"KYC cannot be verified while the booking is {row['status']}.",
        )
    await db.execute(
        text(
            "UPDATE self_drive_bookings SET status = 'KYC_VERIFIED', "
            "kyc_status = 'VERIFIED', kyc_documents = CAST(:docs AS jsonb), "
            "kyc_verified_at = NOW(), kyc_verified_by_user_id = :uid, "
            "updated_at = NOW() WHERE id = :id"
        ),
        {
            "docs": json.dumps(payload.documents),
            "uid": str(current_user["sub"]),
            "id": booking_id,
        },
    )
    await _timeline(
        db,
        row["master_booking_id"],
        "SELF_DRIVE_KYC_VERIFIED",
        payload.note or "Driving licence and ID verified by the office.",
    )
    return await _get_booking(db, booking_id)


@router.post("/bookings/{booking_id}/assign", tags=["Admin Self-Drive"])
async def assign_booking(
    booking_id: int,
    payload: AssignIn,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await _load_booking_row(db, booking_id)
    if row["status"] not in (
        "CONFIRMED",
        "KYC_VERIFIED",
        "PENDING_ASSIGNMENT",
        "PENDING_PARTNER_ACCEPTANCE",
        "ASSIGNED",
    ):
        raise HTTPException(
            status_code=409,
            detail=f"Cannot assign while the booking is {row['status']}.",
        )
    partner = (
        (
            await db.execute(
                text(
                    "SELECT id, business_name, owner_name, city_id FROM partners "
                    "WHERE id = :id AND deleted_at IS NULL"
                ),
                {"id": payload.partner_id},
            )
        )
        .mappings()
        .first()
    )
    if not partner:
        raise HTTPException(status_code=404, detail="Partner not found.")

    if payload.vehicle_id:
        vehicle = (
            (
                await db.execute(
                    text(
                        "SELECT id, partner_id, is_self_drive FROM vehicles "
                        "WHERE id = :id AND deleted_at IS NULL"
                    ),
                    {"id": payload.vehicle_id},
                )
            )
            .mappings()
            .first()
        )
        if not vehicle or vehicle["partner_id"] != payload.partner_id:
            raise HTTPException(
                status_code=400, detail="That vehicle does not belong to the partner."
            )
        if not vehicle["is_self_drive"]:
            raise HTTPException(
                status_code=400,
                detail="That vehicle is not enabled for self-drive rentals.",
            )
        clash = (
            await db.execute(
                text(
                    """
                    SELECT 1 FROM self_drive_bookings
                     WHERE vehicle_id = :vid
                       AND status IN ('ASSIGNED', 'ON_RENT')
                       AND id <> :id
                     LIMIT 1
                    """
                ),
                {"vid": payload.vehicle_id, "id": booking_id},
            )
        ).scalar()
        if clash:
            raise HTTPException(
                status_code=409,
                detail="That car is already out on another self-drive rental.",
            )

    await db.execute(
        text(
            "UPDATE self_drive_bookings SET partner_id = :pid, vehicle_id = :vid, "
            "status = 'PENDING_PARTNER_ACCEPTANCE', updated_at = NOW() "
            "WHERE id = :id"
        ),
        {"pid": payload.partner_id, "vid": payload.vehicle_id, "id": booking_id},
    )
    await _timeline(
        db,
        row["master_booking_id"],
        "SELF_DRIVE_ASSIGNED",
        payload.note
        or f"Offered to {partner['business_name'] or partner['owner_name']}.",
    )
    return await _get_booking(db, booking_id)


@router.post("/bookings/{booking_id}/cancel", tags=["Admin Self-Drive"])
async def cancel_booking(
    booking_id: int,
    payload: CancelIn,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await _load_booking_row(db, booking_id)
    if row["status"] in ("ON_RENT", "RETURNED", "COMPLETED", "SETTLED", "CANCELLED"):
        raise HTTPException(
            status_code=409,
            detail=f"A booking that is {row['status']} cannot be cancelled.",
        )
    await db.execute(
        text(
            "UPDATE self_drive_bookings SET status = 'CANCELLED', "
            "cancel_reason = :reason, cancelled_at = NOW(), "
            "cancelled_by_user_id = :uid, updated_at = NOW() WHERE id = :id"
        ),
        {
            "reason": payload.reason,
            "uid": str(current_user["sub"]),
            "id": booking_id,
        },
    )
    await db.execute(
        text(
            "UPDATE master_bookings SET booking_status = 'CANCELLED', "
            "updated_at = NOW() WHERE id = :mb"
        ),
        {"mb": row["master_booking_id"]},
    )
    await _timeline(
        db, row["master_booking_id"], "SELF_DRIVE_CANCELLED", payload.reason
    )
    return await _get_booking(db, booking_id)


@router.post("/bookings/{booking_id}/payment", tags=["Admin Self-Drive"])
async def record_payment(
    booking_id: int,
    payload: PaymentIn,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await _load_booking_row(db, booking_id)
    seq = (await db.execute(text("SELECT nextval('payments_id_seq')"))).scalar()
    payment_number = f"WT-SDP-{datetime.now(timezone.utc).year}-{seq:06d}"
    await db.execute(
        text(
            """
            INSERT INTO payments (
                uuid, payment_number, master_booking_id, customer_id,
                payment_type, payment_method, payment_status, amount,
                received_by, collected_by_user_id, collected_by_role,
                gateway_reference, payment_datetime, created_at
            ) VALUES (
                :uuid, :number, :mb, :customer, :ptype, :method, 'SUCCESS', :amount,
                'ADMIN', :uid, 'ADMIN', :ref, NOW(), NOW()
            )
            """
        ),
        {
            "uuid": str(uuid4()),
            "number": payment_number,
            "mb": row["master_booking_id"],
            "customer": row["customer_id"],
            "ptype": payload.payment_type,
            "method": payload.payment_method,
            "amount": payload.amount,
            "uid": str(current_user["sub"]),
            "ref": payload.reference,
        },
    )

    if payload.payment_type in ("ADVANCE", "BALANCE"):
        await db.execute(
            text(
                "UPDATE self_drive_bookings SET paid_amount = paid_amount + :amt, "
                "status = CASE WHEN status = 'PENDING_PAYMENT' THEN 'CONFIRMED' "
                "ELSE status END, updated_at = NOW() WHERE id = :id"
            ),
            {"amt": payload.amount, "id": booking_id},
        )
        await db.execute(
            text(
                "UPDATE master_bookings SET booking_status = 'CONFIRMED', "
                "payment_status = 'PARTIAL', total_paid_amount = "
                "total_paid_amount + :amt, updated_at = NOW() WHERE id = :mb"
            ),
            {"amt": payload.amount, "mb": row["master_booking_id"]},
        )
    elif payload.payment_type == "SECURITY_DEPOSIT":
        await db.execute(
            text(
                "UPDATE self_drive_bookings SET deposit_held = deposit_held + :amt, "
                "updated_at = NOW() WHERE id = :id"
            ),
            {"amt": payload.amount, "id": booking_id},
        )
    else:  # DEPOSIT_REFUND
        if payload.amount > money(row["deposit_held"]) - money(row["deposit_refunded"]):
            raise HTTPException(
                status_code=400, detail="Refund is larger than the deposit held."
            )
        await db.execute(
            text(
                "UPDATE self_drive_bookings SET deposit_refunded = "
                "deposit_refunded + :amt, updated_at = NOW() WHERE id = :id"
            ),
            {"amt": payload.amount, "id": booking_id},
        )

    await _timeline(
        db,
        row["master_booking_id"],
        "SELF_DRIVE_PAYMENT",
        f"{payload.payment_type} ₹{payload.amount} via {payload.payment_method}"
        + (f" ({payload.reference})" if payload.reference else ""),
    )
    return await _get_booking(db, booking_id)


@router.post("/bookings/{booking_id}/close", tags=["Admin Self-Drive"])
async def close_booking(
    booking_id: int,
    payload: CloseIn,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await _load_booking_row(db, booking_id)
    if row["status"] not in ("ON_RENT", "RETURNED", "BILL_PENDING"):
        raise HTTPException(
            status_code=409,
            detail="Only a returned or running rental can be billed.",
        )

    from app.modules.admin.services import CommissionService
    from app.modules.booking.services.settlement_math import (
        compute_close_economics,
    )

    days = int(row["days"] or 1)
    per_day = money(row["per_day_price"])
    rental = money(per_day * days)
    extras = money(
        payload.fuel_shortfall_amount
        + payload.damage_amount
        + payload.cleaning_amount
        + payload.challan_amount
        + payload.other_amount
    )
    late_amount = money(money(row["extra_hour_rate"]) * payload.late_hours)
    included_km = int(row["included_km_per_day"] or 200) * days
    driven_km = money(payload.driven_km) if payload.driven_km is not None else None
    extra_km = (
        money(max(driven_km - included_km, Decimal("0")))
        if driven_km is not None
        else money(0)
    )
    extra_km_amount = money(extra_km * money(row["extra_km_rate"]))
    final_amount = money(
        rental + extras + late_amount + extra_km_amount - payload.discount_amount
    )

    commission_rule = await CommissionService.resolve(
        db,
        city_id=int(row["city_id"]) if row["city_id"] else None,
        service_type="CAB",
        partner_id=int(row["partner_id"]) if row["partner_id"] else None,
    )
    gst_rows = (
        (
            await db.execute(
                text(
                    "SELECT config_key, config_value FROM system_configurations "
                    "WHERE config_key IN ('GST_ENABLED', 'GST_RATE')"
                )
            )
        )
        .mappings()
        .all()
    )
    gst_cfg = {r["config_key"]: (r["config_value"] or "") for r in gst_rows}
    gst_enabled = gst_cfg.get("GST_ENABLED", "false").lower() == "true"
    econ = compute_close_economics(
        final_amount=final_amount,
        commission=commission_rule,
        gst_enabled=gst_enabled,
        gst_rate_percent=gst_cfg.get("GST_RATE", "5"),
    )

    # Deposit: refund what the customer is still owed, keep the rest against
    # the bill. A refund of the remaining deposit is recorded as a payment row
    # so the ledger and the booking agree.
    deposit_held = money(row["deposit_held"])
    already_refunded = money(row["deposit_refunded"])
    outstanding_bill = money(econ.final_amount - money(row["paid_amount"]))
    refund_due = money(deposit_held - already_refunded)
    forfeited = money(min(refund_due, max(outstanding_bill, Decimal("0"))))
    refund_due = money(refund_due - forfeited)

    if payload.refund_deposit and refund_due > 0:
        seq = (await db.execute(text("SELECT nextval('payments_id_seq')"))).scalar()
        payment_number = f"WT-SDP-{datetime.now(timezone.utc).year}-{seq:06d}"
        await db.execute(
            text(
                """
                INSERT INTO payments (
                    uuid, payment_number, master_booking_id, customer_id,
                    payment_type, payment_method, payment_status, amount,
                    received_by, collected_by_user_id, collected_by_role,
                    payment_datetime, created_at
                ) VALUES (
                    :uuid, :number, :mb, :customer, 'DEPOSIT_REFUND', 'CASH',
                    'SUCCESS', :amount, 'ADMIN', :uid, 'ADMIN', NOW(), NOW()
                )
                """
            ),
            {
                "uuid": str(uuid4()),
                "number": payment_number,
                "mb": row["master_booking_id"],
                "customer": row["customer_id"],
                "amount": refund_due,
                "uid": str(current_user["sub"]),
            },
        )

    await db.execute(
        text(
            """
            UPDATE self_drive_bookings SET
                extra_km = :extra_km,
                extra_km_amount = :extra_km_amount,
                late_hours = :late_hours,
                extra_hour_amount = :late_amount,
                fuel_shortfall_amount = :fuel,
                damage_amount = :damage,
                cleaning_amount = :cleaning,
                challan_amount = :challan,
                other_amount = :other,
                discount_amount = :discount,
                rental_amount = :rental,
                final_amount = :final,
                gst_rate = :gst_rate,
                gst_amount = :gst_amount,
                is_tax_invoice = :is_tax,
                platform_commission = :commission,
                partner_payout = :payout,
                deposit_refunded = deposit_refunded + :refund,
                deposit_forfeited = :forfeited,
                internal_notes = COALESCE(:notes, internal_notes),
                status = 'COMPLETED',
                updated_at = NOW()
             WHERE id = :id
            """
        ),
        {
            "extra_km": extra_km,
            "extra_km_amount": extra_km_amount,
            "late_hours": payload.late_hours,
            "late_amount": late_amount,
            "fuel": payload.fuel_shortfall_amount,
            "damage": payload.damage_amount,
            "cleaning": payload.cleaning_amount,
            "challan": payload.challan_amount,
            "other": payload.other_amount,
            "discount": payload.discount_amount,
            "rental": rental,
            "final": econ.final_amount,
            "gst_rate": econ.gst_rate_pct,
            "gst_amount": econ.gst_amount,
            "is_tax": econ.is_tax_invoice,
            "commission": econ.platform_commission,
            "payout": econ.partner_payout,
            "refund": refund_due if payload.refund_deposit else Decimal("0"),
            "forfeited": forfeited,
            "notes": payload.notes,
            "id": booking_id,
        },
    )
    await db.execute(
        text(
            "UPDATE master_bookings SET booking_status = 'COMPLETED', "
            "payment_status = CASE WHEN total_paid_amount >= :total "
            "THEN 'PAID' ELSE 'PARTIAL' END, total_amount = :total, "
            "updated_at = NOW() WHERE id = :mb"
        ),
        {"total": econ.final_amount, "mb": row["master_booking_id"]},
    )
    await _timeline(
        db,
        row["master_booking_id"],
        "SELF_DRIVE_BILLED",
        f"Final bill ₹{econ.final_amount}; {extra_km} extra km (₹{extra_km_amount}); "
        f"commission ₹{econ.platform_commission}; partner payout "
        f"₹{econ.partner_payout}; deposit refunded ₹{refund_due}, "
        f"forfeited ₹{forfeited}.",
    )
    return await _get_booking(db, booking_id)


@router.post("/bookings/{booking_id}/settle", tags=["Admin Self-Drive"])
async def settle_booking(
    booking_id: int,
    payload: SettleIn,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await _load_booking_row(db, booking_id)
    if row["status"] != "COMPLETED":
        raise HTTPException(
            status_code=409, detail="Only a completed rental can be settled."
        )
    await db.execute(
        text(
            "UPDATE self_drive_bookings SET status = 'SETTLED', settled_at = NOW(), "
            "settled_by_user_id = :uid, settlement_reference = :ref, "
            "updated_at = NOW() WHERE id = :id"
        ),
        {"uid": str(current_user["sub"]), "ref": payload.reference, "id": booking_id},
    )
    await _timeline(
        db,
        row["master_booking_id"],
        "SELF_DRIVE_SETTLED",
        f"Partner paid ₹{money(row['partner_payout'])}"
        + (f" ({payload.reference})" if payload.reference else ""),
    )
    return await _get_booking(db, booking_id)
