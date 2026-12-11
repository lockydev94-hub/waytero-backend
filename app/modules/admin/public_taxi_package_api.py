# ============================================================
# WAYTERO — PUBLIC TAXI PACKAGES API (no auth)
# File: app/modules/admin/public_taxi_package_api.py
# Doc Ref: migration 0122_taxi_packages
#
# Endpoints:
#   GET /public/taxi-packages            — active packages for the site + home
#   GET /public/taxi-packages/{slug}     — package with live per-vehicle fares
#   GET /public/taxi-packages/{slug}/related — sibling packages
#
# Prices are quoted here, never stored, from the same rate card the booking
# flow uses. An admin's per-vehicle override is honoured on the package page
# and at checkout (see create_cab_booking).
# ============================================================

from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.admin.taxi_package_service import (
    active_package_by_slug,
    package_starting_fares,
    quote_package_vehicles,
)

router = APIRouter()


class TaxiPackageVehicleOut(BaseModel):
    vehicle_category_id: int
    category_name: str
    seating_capacity: Optional[int] = None
    image_url: Optional[str] = None
    icon_url: Optional[str] = None
    vehicle_class: str
    vehicle_label: str
    vehicle_models: Optional[str] = None
    rental_type: str
    included_hours: int
    included_km: int
    days: int
    price: Decimal
    extra_hours: Decimal
    extra_hour_rate: Decimal
    extra_hour_charge: Decimal
    extra_km: Decimal
    extra_km_rate: Decimal
    extra_km_charge: Decimal
    driver_allowance: Decimal
    midnight_charge: Decimal
    night_charge: Decimal
    is_night: bool = False
    auto_total: Decimal
    custom_price: Optional[Decimal] = None
    total: Decimal
    rate_source: str
    toll_included: bool = False
    parking_included: bool = False
    night_halt_included: bool = False
    actual_distance_km: float


async def _related(db: AsyncSession, package: dict) -> list[dict]:
    """Other packages from the same origin or to the same destination."""
    clauses = []
    params: dict = {"id": package["id"]}
    if package.get("origin_city_id") is not None:
        clauses.append("origin_city_id = :oc")
        params["oc"] = package["origin_city_id"]
    if package.get("destination_city_id") is not None:
        clauses.append("destination_city_id = :dc")
        params["dc"] = package["destination_city_id"]
    params["origin"] = (package.get("origin_label") or "").lower()
    params["destination"] = (package.get("destination_label") or "").lower()
    clauses.append(
        "(lower(origin_label) IN (:origin, :destination) "
        "OR lower(destination_label) IN (:origin, :destination))"
    )
    rows = (
        (
            await db.execute(
                text(
                    f"""
                    SELECT id, slug, title, origin_label, destination_label,
                           trip_mode, days, distance_km, package_km,
                           duration_minutes, image_url
                    FROM taxi_packages
                    WHERE is_active AND id <> :id AND ({" OR ".join(clauses)})
                    ORDER BY sort_order, id
                    LIMIT 6
                    """
                ),
                params,
            )
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


@router.get("/taxi-packages")
async def list_packages(
    limit: int = Query(24, ge=1, le=60),
    offset: int = Query(0, ge=0, le=100000),
    q: str | None = Query(None, max_length=120),
    db: AsyncSession = Depends(get_db),
):
    """Published packages with their cheapest bookable fare."""
    where = ["p.is_active"]
    params: dict = {"limit": limit, "offset": offset}
    if q and q.strip():
        where.append(
            "(p.origin_label ILIKE :q OR p.destination_label ILIKE :q "
            "OR p.title ILIKE :q)"
        )
        params["q"] = f"%{q.strip()}%"
    wsql = "WHERE " + " AND ".join(where)
    rows = (
        (
            await db.execute(
                text(
                    f"""
                    SELECT p.id, p.slug, p.title, p.origin_label, p.destination_label,
                           p.trip_mode, p.days, p.distance_km, p.package_km,
                           p.distance_source, p.duration_minutes, p.image_url,
                           p.pricing_city_id, pc.name AS pricing_city_name
                    FROM taxi_packages p
                    LEFT JOIN cities pc ON pc.id = p.pricing_city_id
                    {wsql}
                    ORDER BY p.sort_order, p.id
                    LIMIT :limit OFFSET :offset
                    """
                ),
                params,
            )
        )
        .mappings()
        .all()
    )
    items = [dict(r) for r in rows]
    total_params = {"q": params["q"]} if "q" in params else {}
    total = (
        await db.execute(
            text(f"SELECT COUNT(*) FROM taxi_packages p {wsql}"), total_params
        )
    ).scalar_one()
    fares = await package_starting_fares(db, items)
    for item in items:
        quote = fares.get(int(item["id"]))
        item["starting_fare"] = float(quote["total"]) if quote else None
        item["starting_vehicle"] = quote["vehicle_label"] if quote else None
        item["starting_custom"] = bool(quote and quote.get("custom"))
    return {"items": items, "total": int(total)}


@router.get("/taxi-packages/{slug}")
async def get_package(slug: str, db: AsyncSession = Depends(get_db)):
    package = await active_package_by_slug(db, slug)
    if package is None:
        raise HTTPException(404, "Taxi package not found")
    vehicles = await quote_package_vehicles(db, package)
    package["vehicles"] = [TaxiPackageVehicleOut(**v) for v in vehicles]
    package["fare_from"] = (
        float(min(Decimal(str(v["total"])) for v in vehicles)) if vehicles else None
    )
    return package


@router.get("/taxi-packages/{slug}/related")
async def list_related(slug: str, db: AsyncSession = Depends(get_db)):
    package = await active_package_by_slug(db, slug)
    if package is None:
        raise HTTPException(404, "Taxi package not found")
    items = await _related(db, package)
    fares = await package_starting_fares(db, items)
    for item in items:
        quote = fares.get(int(item["id"]))
        item["starting_fare"] = float(quote["total"]) if quote else None
    return {"items": items}
