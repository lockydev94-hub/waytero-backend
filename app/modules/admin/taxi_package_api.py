# ============================================================
# WAYTERO — ADMIN TAXI PACKAGES API
# File: app/modules/admin/taxi_package_api.py
# Prefix: /admin/taxi-packages (registered in api/router.py)
# Doc Ref: migration 0122_taxi_packages; BRD Part 3 §35-§36
#
# The desk builds fixed-route products here: Bhubaneswar → Anugul and back in
# a day, Bhubaneswar → Puri → Konark, and so on. The editor asks Maps for the
# distance and drive time, prices every linked vehicle from the live rate card,
# and lets the admin pin a negotiated price on a vehicle when one is needed.
# No price is invented in this module; the rate card is the source.
# ============================================================

import json
from decimal import Decimal
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import require_roles
from app.core.exceptions import ResourceNotFoundException, ValidationException
from app.modules.admin import taxi_package_service as svc
from app.modules.admin.cab_route_service import resolve_pricing_city
from app.modules.admin.taxi_package_models import DISTANCE_SOURCES, TRIP_MODES

router = APIRouter()

_MAX_DISTANCE_KM = Decimal("5000")

_MUTABLE = (
    "title",
    "origin_label",
    "destination_label",
    "origin_city_id",
    "destination_city_id",
    "pricing_city_id",
    "trip_mode",
    "days",
    "description",
    "terms_and_conditions",
    "image_url",
    "seo_title",
    "seo_description",
    "seo_keywords",
    "is_active",
    "sort_order",
)

_JSON_FIELDS = ("highlights", "inclusions", "exclusions")


class PackageVehicleIn(BaseModel):
    vehicle_category_id: int = Field(gt=0)
    # NULL = quote the rate card for this vehicle.
    custom_price: Optional[Decimal] = Field(None, ge=0)


class PackageCreate(BaseModel):
    origin_label: str = Field(min_length=1, max_length=200)
    destination_label: str = Field(min_length=1, max_length=200)
    origin_city_id: int | None = Field(None, gt=0)
    destination_city_id: int | None = Field(None, gt=0)
    pricing_city_id: int | None = Field(None, gt=0)
    title: str = ""
    trip_mode: str = "ROUND_TRIP"
    days: int = Field(1, ge=1, le=30)
    # Omitted, distance and drive time come from the Maps Distance Matrix.
    distance_km: Decimal | None = Field(None, gt=0, le=_MAX_DISTANCE_KM)
    duration_minutes: int | None = Field(None, ge=0, le=60 * 30)
    description: str = ""
    highlights: list[str] = Field(default_factory=list)
    inclusions: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    terms_and_conditions: str = ""
    image_url: str | None = None
    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""
    is_active: bool = False
    sort_order: int = Field(0, ge=-32768, le=32767)
    vehicles: list[PackageVehicleIn] = Field(default_factory=list)
    slug: str | None = Field(None, max_length=180)


class PackageUpdate(BaseModel):
    origin_label: str | None = Field(None, min_length=1, max_length=200)
    destination_label: str | None = Field(None, min_length=1, max_length=200)
    origin_city_id: int | None = Field(None, gt=0)
    destination_city_id: int | None = Field(None, gt=0)
    pricing_city_id: int | None = Field(None, gt=0)
    title: str | None = None
    trip_mode: str | None = None
    days: int | None = Field(None, ge=1, le=30)
    distance_km: Decimal | None = Field(None, gt=0, le=_MAX_DISTANCE_KM)
    duration_minutes: int | None = Field(None, ge=0, le=60 * 30)
    description: str | None = None
    highlights: list[str] | None = None
    inclusions: list[str] | None = None
    exclusions: list[str] | None = None
    terms_and_conditions: str | None = None
    image_url: str | None = None
    seo_title: str | None = None
    seo_description: str | None = None
    seo_keywords: str | None = None
    is_active: bool | None = None
    sort_order: int | None = Field(None, ge=-32768, le=32767)
    vehicles: list[PackageVehicleIn] | None = None
    slug: str | None = Field(None, max_length=180)


class FetchRouteIn(BaseModel):
    origin_label: str = Field(min_length=1, max_length=200)
    destination_label: str = Field(min_length=1, max_length=200)
    origin_city_id: int | None = Field(None, gt=0)
    destination_city_id: int | None = Field(None, gt=0)
    trip_mode: str = "ROUND_TRIP"


class QuoteIn(BaseModel):
    pricing_city_id: int = Field(gt=0)
    distance_km: Decimal = Field(gt=0, le=_MAX_DISTANCE_KM)
    trip_mode: str = "ROUND_TRIP"
    days: int = Field(1, ge=1, le=30)
    vehicle_category_ids: list[int] = Field(default_factory=list)


def _decimal_out(value: Any) -> Any:
    return str(value) if isinstance(value, Decimal) else value


def _unique(items: list[str]) -> list[str]:
    """Preserve order while dropping duplicate column names."""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


async def _city_hint(db: AsyncSession, city_id: int | None) -> str | None:
    if city_id is None:
        return None
    return (
        await db.execute(text("SELECT name FROM cities WHERE id = :c"), {"c": city_id})
    ).scalar()


async def _assert_places_free(
    db: AsyncSession,
    origin: str,
    destination: str,
    trip_mode: str,
    days: int,
    exclude_id: int | None,
) -> None:
    sql = (
        "SELECT 1 FROM taxi_packages WHERE lower(origin_label) = lower(:o) "
        "AND lower(destination_label) = lower(:d) AND trip_mode = :m "
        "AND days = :days"
    )
    params: dict = {"o": origin, "d": destination, "m": trip_mode, "days": days}
    if exclude_id is not None:
        sql += " AND id <> :exclude"
        params["exclude"] = exclude_id
    if (await db.execute(text(sql), params)).first():
        raise ValidationException(
            f"A {days}-day package from {origin} to {destination} already exists — "
            "edit that one"
        )


async def _save(
    db: AsyncSession, payload: Any, current_user: dict, package_id: int | None
) -> int:
    creating = package_id is None
    provided = payload.model_fields_set

    old: dict | None = None
    if creating:
        data = {field: getattr(payload, field, None) for field in _MUTABLE}
        data.update({field: getattr(payload, field, []) for field in _JSON_FIELDS})
        data["slug"] = None
    else:
        row = (
            (
                await db.execute(
                    text("SELECT * FROM taxi_packages WHERE id = :id"),
                    {"id": package_id},
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ResourceNotFoundException("Taxi package", package_id)
        old = dict(row)
        data = dict(old)
        for field in provided:
            if field in _MUTABLE or field in _JSON_FIELDS:
                data[field] = getattr(payload, field)

    origin = (data.get("origin_label") or "").strip()
    destination = (data.get("destination_label") or "").strip()
    if not origin or not destination:
        raise ValidationException("Origin and destination are both required")
    if origin.lower() == destination.lower():
        raise ValidationException("Origin and destination must be different places")
    trip_mode = (data.get("trip_mode") or "ROUND_TRIP").upper()
    if trip_mode not in TRIP_MODES:
        raise ValidationException("Trip mode must be ROUND_TRIP or ONE_WAY")
    days = max(1, int(data.get("days") or 1))
    data.update(
        {
            "origin_label": origin,
            "destination_label": destination,
            "trip_mode": trip_mode,
            "days": days,
        }
    )
    await _assert_places_free(db, origin, destination, trip_mode, days, package_id)

    for cid, label in (
        (data.get("origin_city_id"), "Origin city"),
        (data.get("destination_city_id"), "Destination city"),
        (data.get("pricing_city_id"), "Pricing city"),
    ):
        if cid is not None:
            await svc.assert_city_active(db, int(cid), label)

    if data.get("pricing_city_id") is None:
        data["pricing_city_id"] = await resolve_pricing_city(
            db, data.get("origin_city_id"), data.get("destination_city_id")
        )

    typed_distance = payload.distance_km if "distance_km" in provided else None
    typed_duration = (
        payload.duration_minutes if "duration_minutes" in provided else None
    )
    labels_changed = old is None or (
        origin != (old.get("origin_label") or "")
        or destination != (old.get("destination_label") or "")
    )

    if typed_distance is not None and (
        creating or Decimal(str(typed_distance)) != Decimal(str(old["distance_km"]))
    ):
        distance, source = Decimal(str(typed_distance)), "MANUAL"
        duration = int(
            typed_duration
            if typed_duration is not None
            else (old or {}).get("duration_minutes") or 0
        )
    elif creating or (
        old and old.get("distance_source") != "MANUAL" and labels_changed
    ):
        distance, minutes, source = await svc.resolve_package_distance(
            db,
            origin,
            destination,
            origin_hint=await _city_hint(db, data.get("origin_city_id")),
            destination_hint=await _city_hint(db, data.get("destination_city_id")),
        )
        duration = int(typed_duration if typed_duration is not None else minutes)
    else:
        distance = Decimal(str(old["distance_km"]))
        source = old.get("distance_source") or "MANUAL"
        duration = int(
            typed_duration
            if typed_duration is not None
            else (old.get("duration_minutes") or 0)
        )

    if distance <= 0 or distance > _MAX_DISTANCE_KM:
        raise ValidationException("Distance must be between 0 and 5000 km")
    if source not in DISTANCE_SOURCES:
        source = "MANUAL"
    data.update(
        {
            "distance_km": distance,
            "distance_source": source,
            "duration_minutes": max(0, duration),
            "package_km": svc.billed_km(distance, trip_mode),
        }
    )

    vehicle_provided = "vehicles" in provided
    if vehicle_provided or creating:
        rows = [v.model_dump() for v in (payload.vehicles or [])]
        await svc.assert_vehicle_categories_exist(
            db, [int(r["vehicle_category_id"]) for r in rows]
        )
    else:
        rows = [
            {
                "vehicle_category_id": r["vehicle_category_id"],
                "custom_price": r["custom_price"],
            }
            for r in await svc.linked_vehicle_rows(db, int(package_id))
        ]

    if data.get("is_active") and not rows:
        raise ValidationException("Select at least one vehicle before publishing")

    if creating:
        data["slug"] = await svc.unique_slug(
            db,
            payload.slug or f"{origin} to {destination} {days} day taxi package",
            None,
        )
        columns = [
            "slug",
            *_MUTABLE,
            *_JSON_FIELDS,
            "distance_km",
            "distance_source",
            "package_km",
        ]
        # Distance columns are not in _MUTABLE but are written explicitly.
        columns = _unique(columns)
        values: dict[str, Any] = {}
        for column in columns:
            value = data.get(column)
            if column in _JSON_FIELDS:
                value = json.dumps(value or [])
            values[column] = value
        values["created_by"] = str(current_user.get("sub"))
        placeholders = ", ".join(
            f"CAST(:{c} AS jsonb)" if c in _JSON_FIELDS else f":{c}" for c in columns
        )
        package_id = int(
            (
                await db.execute(
                    text(
                        "INSERT INTO taxi_packages ("
                        + ", ".join(columns)
                        + ", created_by) VALUES ("
                        + placeholders
                        + ", :created_by) RETURNING id"
                    ),
                    values,
                )
            ).scalar_one()
        )
    else:
        if "slug" in provided and payload.slug and payload.slug != old.get("slug"):
            data["slug"] = await svc.unique_slug(db, payload.slug, package_id)
        else:
            data["slug"] = old.get("slug")
        update_cols = _unique(
            [
                "slug",
                *_MUTABLE,
                *_JSON_FIELDS,
                "distance_km",
                "distance_source",
                "package_km",
            ]
        )
        assignments = ", ".join(
            f"{c} = CAST(:{c} AS jsonb)" if c in _JSON_FIELDS else f"{c} = :{c}"
            for c in update_cols
        )
        values = {}
        for column in update_cols:
            value = data.get(column)
            if column in _JSON_FIELDS:
                value = json.dumps(value or [])
            values[column] = value
        values["id"] = package_id
        await db.execute(
            text(
                f"UPDATE taxi_packages SET {assignments}, updated_at = NOW() "
                "WHERE id = :id"
            ),
            values,
        )

    await svc.set_package_vehicles(db, package_id, rows)
    return int(package_id)


@router.get("", tags=["Taxi Packages"])
async def list_packages(
    is_active: bool | None = None,
    q: str | None = Query(None, max_length=120),
    db: AsyncSession = Depends(get_db),
):
    where = []
    params: dict = {}
    if is_active is not None:
        where.append("p.is_active = :active")
        params["active"] = is_active
    if q:
        where.append(
            "(p.origin_label ILIKE :q OR p.destination_label ILIKE :q "
            "OR p.title ILIKE :q OR p.slug ILIKE :q)"
        )
        params["q"] = f"%{q.strip()}%"
    wsql = ("WHERE " + " AND ".join(where)) if where else ""
    rows = (
        (
            await db.execute(
                text(
                    f"""
                    SELECT p.id, p.slug, p.title, p.origin_label, p.destination_label,
                           p.trip_mode, p.days, p.distance_km, p.package_km,
                           p.distance_source, p.duration_minutes,
                           p.pricing_city_id, pc.name AS pricing_city_name,
                           p.image_url, p.is_active, p.sort_order,
                           (SELECT COUNT(*) FROM taxi_package_vehicles v
                              JOIN vehicle_categories vc ON vc.id = v.vehicle_category_id
                             WHERE v.package_id = p.id AND vc.is_active) AS vehicle_count
                    FROM taxi_packages p
                    LEFT JOIN cities pc ON pc.id = p.pricing_city_id
                    {wsql}
                    ORDER BY p.sort_order, p.id DESC
                    """
                ),
                params,
            )
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


@router.post("/fetch-route", tags=["Taxi Packages"])
async def fetch_route(
    payload: FetchRouteIn,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
):
    """Backs the editor's \"Fetch from Maps\" button — reads Maps, writes nothing."""
    origin = payload.origin_label.strip()
    destination = payload.destination_label.strip()
    if origin.lower() == destination.lower():
        raise ValidationException("Origin and destination must be different places")
    distance, minutes, source = await svc.resolve_package_distance(
        db,
        origin,
        destination,
        origin_hint=await _city_hint(db, payload.origin_city_id),
        destination_hint=await _city_hint(db, payload.destination_city_id),
    )
    return {
        "distance_km": distance,
        "duration_minutes": minutes,
        "distance_source": source,
        "package_km": svc.billed_km(distance, payload.trip_mode),
    }


@router.post("/quote", tags=["Taxi Packages"])
async def quote_packages(
    payload: QuoteIn,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
):
    """Live per-vehicle prices for the editor, before anything is saved."""
    await svc.assert_city_active(db, payload.pricing_city_id, "Pricing city")
    ids = payload.vehicle_category_ids
    if not ids:
        ids = list(
            (
                await db.execute(
                    text(
                        "SELECT id FROM vehicle_categories WHERE is_active "
                        "ORDER BY display_order, id"
                    )
                )
            )
            .scalars()
            .all()
        )
    categories = (
        (
            await db.execute(
                text(
                    """
                    SELECT id AS vehicle_category_id, category_name, seating_capacity,
                           image_url, icon_url
                    FROM vehicle_categories
                    WHERE id = ANY(CAST(:ids AS BIGINT[])) AND is_active
                    ORDER BY display_order, id
                    """
                ),
                {"ids": [int(i) for i in ids]},
            )
        )
        .mappings()
        .all()
    )
    package_km = svc.billed_km(payload.distance_km, payload.trip_mode)
    quotes = await svc.quote_vehicles(
        db,
        city_id=payload.pricing_city_id,
        days=payload.days,
        km=float(package_km),
        vehicles=[dict(c) for c in categories],
    )
    return {
        "package_km": package_km,
        "rental_type": svc.rental_type_for(payload.days),
        "vehicles": [{k: _decimal_out(v) for k, v in q.items()} for q in quotes],
    }


@router.post("", status_code=201, tags=["Taxi Packages"])
async def create_package(
    payload: PackageCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
):
    package_id = await _save(db, payload, current_user, None)
    return await get_package(package_id, db)


@router.get("/{package_id}", tags=["Taxi Packages"])
async def get_package(package_id: int, db: AsyncSession = Depends(get_db)):
    row = (
        (
            await db.execute(
                text(
                    """
                    SELECT p.*, oc.name AS origin_city_name,
                           dc.name AS destination_city_name,
                           pc.name AS pricing_city_name
                    FROM taxi_packages p
                    LEFT JOIN cities oc ON oc.id = p.origin_city_id
                    LEFT JOIN cities dc ON dc.id = p.destination_city_id
                    LEFT JOIN cities pc ON pc.id = p.pricing_city_id
                    WHERE p.id = :id
                    """
                ),
                {"id": package_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ResourceNotFoundException("Taxi package", package_id)
    package = dict(row)
    links = await svc.linked_vehicle_rows(db, package_id)
    quoted = await svc.quote_package_vehicles(db, package)
    quote_by_category = {q["vehicle_category_id"]: q for q in quoted}
    package["vehicles"] = [
        {
            **link,
            **(quote_by_category.get(int(link["vehicle_category_id"])) or {}),
            "has_rate": int(link["vehicle_category_id"]) in quote_by_category,
        }
        for link in links
    ]
    return {k: _decimal_out(v) for k, v in package.items()}


@router.put("/{package_id}", tags=["Taxi Packages"])
async def update_package(
    package_id: int,
    payload: PackageUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
):
    await db.execute(
        text("SELECT 1 FROM taxi_packages WHERE id = :id FOR UPDATE"),
        {"id": package_id},
    )
    saved_id = await _save(db, payload, current_user, package_id)
    return await get_package(saved_id, db)


@router.delete("/{package_id}", status_code=204, tags=["Taxi Packages"])
async def delete_package(
    package_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
):
    deleted = (
        await db.execute(
            text("DELETE FROM taxi_packages WHERE id = :id RETURNING id"),
            {"id": package_id},
        )
    ).scalar()
    if deleted is None:
        raise ResourceNotFoundException("Taxi package", package_id)
    await db.flush()
