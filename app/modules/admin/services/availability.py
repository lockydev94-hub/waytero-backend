# ============================================================
# WAYTERO — SERVICE AVAILABILITY SNAPSHOT
# File: app/modules/admin/services/availability.py
# Doc Ref: Hard Service Availability (plan: rosy-vent-shrew)
#
# One definition of "is this vertical open to the public": the
# service_types switch AND real bookable supply. The website, the
# landing-page payload and GET /public/availability all read this
# so a disabled vertical can never leak through one surface while
# another hides it.
#
# Supply means BOOKABLE supply, counted from the same tables the
# booking flows read — never the marketing copy.
# ============================================================

from typing import Any, Dict, List

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

SERVICE_KEYS = ("CAB", "HOTEL", "TOUR")


async def build_availability_snapshot(db: AsyncSession) -> Dict[str, Any]:
    """Per service: the platform switch, real supply count and the city ids
    where that supply lives."""
    switches = (
        (
            await db.execute(
                text(
                    "SELECT type_code, is_active FROM service_types "
                    "WHERE type_code IN ('CAB', 'HOTEL', 'TOUR')"
                )
            )
        )
        .mappings()
        .all()
    )
    active: Dict[str, bool] = {"CAB": False, "HOTEL": False, "TOUR": False}
    for row in switches:
        active[row["type_code"]] = bool(row["is_active"])

    # A cab city is in supply only where a fare can actually be quoted —
    # an active vehicle category with a city rule or a platform-default rule
    # (same signal /public/cab/cities publishes as has_pricing).
    cab_cities: List[int] = [
        int(r["id"])
        for r in (
            (
                await db.execute(
                    text(
                        """
                SELECT c.id
                  FROM cities c
                 WHERE c.is_active = TRUE
                   AND EXISTS (
                        SELECT 1
                          FROM vehicle_categories vc
                         WHERE vc.is_active = TRUE
                           AND (
                             EXISTS (SELECT 1 FROM vehicle_pricing_rules r
                                      WHERE r.city_id = c.id
                                        AND r.vehicle_category_id = vc.id)
                             OR EXISTS (SELECT 1 FROM default_vehicle_pricing_rules d
                                         WHERE d.vehicle_category_id = vc.id)
                           )
                   )
                 ORDER BY c.id
                """
                    )
                )
            )
            .mappings()
            .all()
        )
    ]

    hotel_cities = (
        (
            await db.execute(
                text(
                    """
                SELECT h.city_id, COUNT(DISTINCT h.id) AS n
                  FROM hotels h
                 WHERE h.status = 'ACTIVE' AND h.deleted_at IS NULL
                   AND h.city_id IS NOT NULL
                 GROUP BY h.city_id
                 ORDER BY h.city_id
                """
                )
            )
        )
        .mappings()
        .all()
    )
    tour_cities = (
        (
            await db.execute(
                text(
                    """
                SELECT tp.city_id, COUNT(DISTINCT tp.id) AS n
                  FROM tour_packages tp
                 WHERE tp.status = 'ACTIVE' AND tp.city_id IS NOT NULL
                 GROUP BY tp.city_id
                 ORDER BY tp.city_id
                """
                )
            )
        )
        .mappings()
        .all()
    )

    def _pack(rows) -> tuple[List[int], int]:
        ids = [int(r["city_id"]) for r in rows if r["city_id"] is not None]
        total = sum(int(r["n"] or 0) for r in rows)
        return ids, total

    hotel_ids, hotel_total = _pack(hotel_cities)
    tour_ids, tour_total = _pack(tour_cities)

    # ``supply_count`` semantics differ per vertical on purpose (cities with a
    # quotable fare vs. live listings); every consumer only branches on > 0.
    return {
        "services": {
            "CAB": {
                "active": active["CAB"],
                "supply_count": len(cab_cities),
                "city_ids": cab_cities,
            },
            "HOTEL": {
                "active": active["HOTEL"],
                "supply_count": hotel_total,
                "city_ids": hotel_ids,
            },
            "TOUR": {
                "active": active["TOUR"],
                "supply_count": tour_total,
                "city_ids": tour_ids,
            },
        }
    }


async def public_service_visibility(db: AsyncSession) -> Dict[str, bool]:
    """True when a vertical is switched on AND has something bookable.

    The website rule (lib/availability.ts) is exactly this predicate, so
    payload-level filtering and page-level 404s can never disagree.
    """
    snapshot = await build_availability_snapshot(db)
    return {
        key: bool(service.get("active")) and int(service.get("supply_count") or 0) > 0
        for key, service in snapshot["services"].items()
    }


async def hidden_public_services(db: AsyncSession) -> List[str]:
    visibility = await public_service_visibility(db)
    return [key for key in SERVICE_KEYS if not visibility[key]]
