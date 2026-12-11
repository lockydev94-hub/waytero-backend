# ============================================================
# WAYTERO — TAXI PACKAGE SERVICE
# File: app/modules/admin/taxi_package_service.py
# Doc Ref: migration 0122_taxi_packages; BRD Part 3 §35-§36 (fare engine)
#
# Shared by the admin editor, the public package pages and booking creation so
# a package's price on the website is the price checkout charges. The rate card
# remains the only source of money: a package stores the places, distance,
# drive time and an optional per-vehicle override, never a free-floating price.
# ============================================================

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Iterable, Mapping

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ValidationException
from app.modules.admin.cab_route_distance import (
    get_active_google_maps_key,
    google_route_info,
)
from app.modules.admin.taxi_package_models import TaxiPackage

TWO_PLACES = Decimal("0.01")
KM_QUANTUM = Decimal("0.1")

# A day trip is the outstation product; anything longer is sold per day.
OUTSTATION = "OUTSTATION"
DAILY = "DAILY"


def money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return slug[:170]


async def unique_slug(db: AsyncSession, base: str, exclude_id: int | None) -> str:
    slug = slugify(base) or "taxi-package"
    candidate = slug
    n = 2
    while True:
        q = select(TaxiPackage.id).where(TaxiPackage.slug == candidate)
        if exclude_id is not None:
            q = q.where(TaxiPackage.id != exclude_id)
        if not (await db.execute(q.limit(1))).first():
            return candidate
        candidate = f"{slug}-{n}"
        n += 1


def rental_type_for(days: int) -> str:
    return OUTSTATION if max(1, int(days or 1)) <= 1 else DAILY


def billed_km(distance_km: Any, trip_mode: str) -> Decimal:
    distance = Decimal(str(distance_km or 0))
    if (trip_mode or "").upper() == "ONE_WAY":
        return distance.quantize(KM_QUANTUM, rounding=ROUND_HALF_UP)
    return (distance * 2).quantize(KM_QUANTUM, rounding=ROUND_HALF_UP)


async def resolve_package_distance(
    db: AsyncSession,
    origin: str,
    destination: str,
    *,
    origin_hint: str | None = None,
    destination_hint: str | None = None,
) -> tuple[Decimal, int, str]:
    """(one-way km, drive minutes, source) from the Maps Distance Matrix.

    Falls back to the shared route resolver (Google geocode + haversine) when
    the Matrix call cannot answer. Drive time is 0 when only the fallback
    produced a distance — the page then omits it rather than inventing one.
    """
    info = await google_route_info(
        db,
        origin,
        destination,
        origin_hint=origin_hint,
        destination_hint=destination_hint,
    )
    if info is not None:
        km, minutes = info
        return km, int(minutes or 0), "GOOGLE"

    from app.modules.admin.cab_route_distance import resolve_route_distance

    km, source = await resolve_route_distance(
        db,
        origin,
        destination,
        origin_hint=origin_hint,
        destination_hint=destination_hint,
    )
    return km, 0, source


async def assert_city_active(db: AsyncSession, city_id: int, label: str) -> None:
    if not (
        await db.execute(
            text("SELECT 1 FROM cities WHERE id = :c AND COALESCE(is_active, TRUE)"),
            {"c": city_id},
        )
    ).first():
        raise ValidationException(f"{label} is not an active city")


async def linked_vehicle_rows(db: AsyncSession, package_id: int) -> list[dict]:
    rows = (
        (
            await db.execute(
                text(
                    """
                    SELECT pv.vehicle_category_id, pv.custom_price,
                           vc.category_name, vc.seating_capacity,
                           vc.image_url, vc.icon_url
                    FROM taxi_package_vehicles pv
                    JOIN vehicle_categories vc ON vc.id = pv.vehicle_category_id
                    WHERE pv.package_id = :p AND vc.is_active
                    ORDER BY vc.display_order, vc.id
                    """
                ),
                {"p": package_id},
            )
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


async def set_package_vehicles(
    db: AsyncSession, package_id: int, vehicles: Iterable[Mapping[str, Any]]
) -> None:
    """Replace the package's vehicle list. Only fields explicitly supplied are
    written, so a save from an older editor cannot silently clear an override.
    """
    await db.execute(
        text("DELETE FROM taxi_package_vehicles WHERE package_id = :p"),
        {"p": package_id},
    )
    seen: set[int] = set()
    for row in vehicles:
        category_id = int(row["vehicle_category_id"])
        if category_id in seen:
            continue
        seen.add(category_id)
        custom = row.get("custom_price")
        await db.execute(
            text(
                """
                INSERT INTO taxi_package_vehicles
                    (package_id, vehicle_category_id, custom_price)
                VALUES (:p, :c, :price)
                ON CONFLICT (package_id, vehicle_category_id)
                DO UPDATE SET custom_price = EXCLUDED.custom_price
                """
            ),
            {
                "p": package_id,
                "c": category_id,
                "price": money(custom) if custom not in (None, "") else None,
            },
        )


async def assert_vehicle_categories_exist(db: AsyncSession, ids: list[int]) -> None:
    if not ids:
        return
    owned = (
        await db.execute(
            text(
                "SELECT COUNT(*) FROM vehicle_categories "
                "WHERE id = ANY(CAST(:ids AS BIGINT[])) AND is_active"
            ),
            {"ids": list(set(ids))},
        )
    ).scalar_one()
    if owned != len(set(ids)):
        raise ValidationException("One or more vehicle categories are not active")


async def quote_vehicles(
    db: AsyncSession,
    *,
    city_id: int,
    days: int,
    km: float,
    vehicles: list[Mapping[str, Any]],
) -> list[dict]:
    """Price the supplied vehicle list against one city's rate card."""
    from app.modules.booking.services.rental_booking import load_rate_card
    from app.modules.booking.services.rental_rates import calculate_rental_fare

    if not vehicles:
        return []

    days = max(1, int(days or 1))
    kind = rental_type_for(days)

    by_class, card_source = await load_rate_card(db, int(city_id))
    if not by_class:
        return []

    cheapest: dict[int, dict] = {}
    for vehicle_class, class_rows in by_class.items():
        if not any(
            str(row.get("rental_type") or "").upper() == kind for row in class_rows
        ):
            continue
        category_id = class_rows[0].get("vehicle_category_id")
        if category_id is None:
            continue
        category_id = int(category_id)
        if category_id not in {int(v["vehicle_category_id"]) for v in vehicles}:
            continue
        quote = calculate_rental_fare(
            class_rows, rental_type=kind, hours=0, km=km, days=days
        )
        if (
            category_id in cheapest
            and cheapest[category_id]["auto_total"] <= quote.total
        ):
            continue
        cheapest[category_id] = {
            "vehicle_class": vehicle_class,
            "vehicle_label": class_rows[0].get("vehicle_label") or vehicle_class,
            "vehicle_models": class_rows[0].get("vehicle_models"),
            "rental_type": kind,
            "included_hours": quote.package_hours,
            "included_km": quote.package_km,
            "days": quote.days,
            "price": money(quote.package_price),
            "extra_hours": quote.extra_hours,
            "extra_hour_rate": money(quote.extra_hour_rate),
            "extra_hour_charge": money(quote.extra_hour_charge),
            "extra_km": quote.extra_km,
            "extra_km_rate": money(quote.extra_km_rate),
            "extra_km_charge": money(quote.extra_km_charge),
            "driver_allowance": money(quote.driver_allowance),
            "midnight_charge": money(quote.midnight_charge),
            "night_charge": money(quote.night_charge),
            "is_night": False,
            "auto_total": money(quote.total),
            "rate_source": card_source.get(vehicle_class, "PLATFORM"),
            "toll_included": quote.toll_included,
            "parking_included": quote.parking_included,
            "night_halt_included": quote.night_halt_included,
        }

    out: list[dict] = []
    for vehicle in vehicles:
        priced = cheapest.get(int(vehicle["vehicle_category_id"]))
        if not priced:
            continue
        custom = vehicle.get("custom_price")
        total = money(custom) if custom is not None else priced["auto_total"]
        out.append(
            {
                "vehicle_category_id": int(vehicle["vehicle_category_id"]),
                "category_name": vehicle["category_name"],
                "seating_capacity": vehicle.get("seating_capacity"),
                "image_url": vehicle.get("image_url"),
                "icon_url": vehicle.get("icon_url"),
                **priced,
                "custom_price": money(custom) if custom is not None else None,
                "total": total,
                "actual_distance_km": km,
            }
        )
    return out


async def quote_package_vehicles(
    db: AsyncSession, package: Mapping[str, Any]
) -> list[dict]:
    """Every linked vehicle on this package, priced from the city's rate card.

    A day trip is the OUTSTATION package; a multi-day package is DAILY, which
    is the only card product sold per day. The distance billed is the package's
    `package_km` (round-trip distance on a return package), not a fresh route
    measurement — the customer bought a fixed product.
    """
    city_id = package.get("pricing_city_id")
    if city_id is None:
        return []
    vehicles = await linked_vehicle_rows(db, int(package["id"]))
    return await quote_vehicles(
        db,
        city_id=int(city_id),
        days=int(package.get("days") or 1),
        km=float(package.get("package_km") or package.get("distance_km") or 0),
        vehicles=vehicles,
    )


async def package_starting_fares(
    db: AsyncSession, packages: list[Mapping[str, Any]]
) -> dict[int, dict | None]:
    """Cheapest bookable quote per package, batched for list/home cards."""
    if not packages:
        return {}
    from app.modules.booking.services.rental_booking import load_rate_card
    from app.modules.booking.services.rental_rates import calculate_rental_fare

    links = (
        (
            await db.execute(
                text(
                    """
                    SELECT pv.package_id, pv.vehicle_category_id, pv.custom_price
                    FROM taxi_package_vehicles pv
                    JOIN vehicle_categories vc ON vc.id = pv.vehicle_category_id
                    WHERE pv.package_id = ANY(CAST(:ids AS BIGINT[])) AND vc.is_active
                    """
                ),
                {"ids": [int(p["id"]) for p in packages]},
            )
        )
        .mappings()
        .all()
    )
    custom: dict[tuple[int, int], Decimal] = {}
    linked: dict[int, set[int]] = {}
    for row in links:
        pid = int(row["package_id"])
        cid = int(row["vehicle_category_id"])
        linked.setdefault(pid, set()).add(cid)
        if row["custom_price"] is not None:
            custom[(pid, cid)] = money(row["custom_price"])

    cards: dict[int, tuple[dict, dict]] = {}
    out: dict[int, dict | None] = {}
    for package in packages:
        pid = int(package["id"])
        category_ids = linked.get(pid, set())
        city_id = package.get("pricing_city_id")
        km_raw = package.get("package_km") or package.get("distance_km")
        if not category_ids or city_id is None or km_raw is None:
            out[pid] = None
            continue
        city_id = int(city_id)
        if city_id not in cards:
            cards[city_id] = await load_rate_card(db, city_id)
        by_class, card_source = cards[city_id]
        if not by_class:
            out[pid] = None
            continue

        days = max(1, int(package.get("days") or 1))
        kind = rental_type_for(days)
        km = float(km_raw)
        cheapest: dict | None = None
        for vehicle_class, class_rows in by_class.items():
            if not any(
                str(row.get("rental_type") or "").upper() == kind for row in class_rows
            ):
                continue
            category_id = class_rows[0].get("vehicle_category_id")
            if category_id is None or int(category_id) not in category_ids:
                continue
            category_id = int(category_id)
            override = custom.get((pid, category_id))
            if override is not None:
                total = override
            else:
                total = calculate_rental_fare(
                    class_rows, rental_type=kind, hours=0, km=km, days=days
                ).total
            if cheapest is None or total < cheapest["total"]:
                cheapest = {
                    "total": total,
                    "vehicle_class": vehicle_class,
                    "vehicle_label": class_rows[0].get("vehicle_label")
                    or vehicle_class,
                    "vehicle_category_id": category_id,
                    "rate_source": card_source.get(vehicle_class, "PLATFORM"),
                    "custom": override is not None,
                }
        out[pid] = cheapest
    return out


async def active_package_by_slug(db: AsyncSession, slug: str) -> dict | None:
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
                    WHERE p.slug = :s AND p.is_active
                    """
                ),
                {"s": slug},
            )
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


async def package_vehicle_override(
    db: AsyncSession, package_id: int, vehicle_category_id: int
) -> Decimal | None:
    value = (
        await db.execute(
            text(
                "SELECT custom_price FROM taxi_package_vehicles "
                "WHERE package_id = :p AND vehicle_category_id = :c"
            ),
            {"p": package_id, "c": vehicle_category_id},
        )
    ).scalar()
    return money(value) if value is not None else None


async def package_vehicle_counts(
    db: AsyncSession, package_ids: list[int]
) -> dict[int, int]:
    if not package_ids:
        return {}
    rows = (
        await db.execute(
            text(
                """
                SELECT pv.package_id, COUNT(*) AS n
                FROM taxi_package_vehicles pv
                JOIN vehicle_categories vc ON vc.id = pv.vehicle_category_id
                WHERE pv.package_id = ANY(CAST(:ids AS BIGINT[])) AND vc.is_active
                GROUP BY pv.package_id
                """
            ),
            {"ids": package_ids},
        )
    ).all()
    return {int(r[0]): int(r[1]) for r in rows}


async def google_maps_available(db: AsyncSession) -> bool:
    return bool(await get_active_google_maps_key(db))
