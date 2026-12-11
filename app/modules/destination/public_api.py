# ============================================================
# WAYTERO — PUBLIC DESTINATIONS API (no auth)
# File: app/modules/destination/public_api.py
# Doc Ref: Docs/23_Destination_System/PLAN.md; migration 0119
#
# Endpoints:
#   GET /public/destinations        — published destination cards
#   GET /public/destinations/{slug} — full page bundle (cabs + tours + nearby)
#
# Raw JSON, like every other /public route. The cab block is NOT a second
# price list: it calls the same `quote_route_vehicles` the route pages and
# checkout use, with the destination's distance from Bhubaneswar.
# ============================================================

from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.admin.cab_route_service import quote_route_vehicles

router = APIRouter()

PRICING_CITY = "Bhubaneswar"


async def pricing_city_id(db: AsyncSession) -> Optional[int]:
    """The city whose rate card prices every destination trip."""
    return await db.scalar(
        text("SELECT id FROM cities WHERE lower(name) = lower(:n) LIMIT 1"),
        {"n": PRICING_CITY},
    )


async def _tour_cards(db: AsyncSession, destination_id: int) -> list[dict]:
    rows = (
        (
            await db.execute(
                text(
                    """
                    SELECT tp.id, tp.slug, tp.package_name, tp.destination,
                           tp.duration_days, tp.duration_nights,
                           tp.short_description, c.name AS city_name,
                           (
                               SELECT m.media_url
                                 FROM tour_package_media m
                                WHERE m.package_id = tp.id
                                  AND m.media_url IS NOT NULL
                                ORDER BY (m.is_primary IS NOT TRUE), m.display_order
                                LIMIT 1
                           ) AS primary_image_url,
                           (
                               SELECT MIN(p.package_price)
                                 FROM tour_package_pricing p
                                WHERE p.package_id = tp.id
                           ) AS starting_price
                      FROM destination_tour_packages dtp
                      JOIN tour_packages tp ON tp.id = dtp.package_id
                      JOIN cities c ON c.id = tp.city_id
                     WHERE dtp.destination_id = :did
                       AND tp.status = 'ACTIVE'
                       AND tp.is_custom = FALSE
                     ORDER BY dtp.display_order, tp.id
                    """
                ),
                {"did": destination_id},
            )
        )
        .mappings()
        .all()
    )
    return [
        {
            "id": int(r["id"]),
            "slug": r["slug"],
            "package_name": r["package_name"],
            "destination": r["destination"],
            "duration_days": r["duration_days"],
            "duration_nights": r["duration_nights"],
            "short_description": r["short_description"],
            "city_name": r["city_name"],
            "primary_image_url": r["primary_image_url"],
            "starting_price": (
                float(r["starting_price"]) if r["starting_price"] is not None else None
            ),
        }
        for r in rows
    ]


async def _cab_quotes(
    db: AsyncSession, distance_km: Optional[Decimal]
) -> tuple[Optional[int], list[dict]]:
    """Outstation quotes for the distance, priced by the live rate card."""
    if distance_km is None or float(distance_km) <= 0:
        return None, []
    city_id = await pricing_city_id(db)
    if city_id is None:
        return None, []
    category_ids = (
        (
            await db.execute(
                text(
                    """
                    SELECT id FROM vehicle_categories
                     WHERE is_active
                     ORDER BY display_order, id
                    """
                )
            )
        )
        .scalars()
        .all()
    )
    quoted = await quote_route_vehicles(
        db,
        pricing_city_id=int(city_id),
        distance_km=distance_km,
        vehicle_category_ids=[int(c) for c in category_ids],
    )
    vehicles = []
    for q in quoted:
        item = {k: (float(v) if isinstance(v, Decimal) else v) for k, v in q.items()}
        vehicles.append(item)
    return int(city_id), vehicles


def _media(row) -> dict:
    gallery = row["gallery"] or []
    return {
        "cover_image_url": row["cover_image_url"],
        "cover_image_alt": row["cover_image_alt"] or f"{row['name']} in Odisha",
        "hero_video_url": row["hero_video_url"],
        "gallery": [
            {
                "image_url": g.get("image_url"),
                "alt_text": g.get("alt_text") or f"{row['name']} in Odisha",
                "caption": g.get("caption"),
            }
            for g in gallery
            if isinstance(g, dict) and g.get("image_url")
        ],
    }


@router.get("/destinations")
async def list_destinations(
    featured: Optional[bool] = None,
    limit: int = Query(60, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    where = ["d.is_published"]
    params: dict = {"limit": limit}
    if featured is not None:
        where.append("d.is_featured = :featured")
        params["featured"] = featured
    rows = (
        (
            await db.execute(
                text(
                    f"""
                    SELECT d.id, d.slug, d.name, d.kind, d.district, d.local_area,
                           d.distance_from_bhubaneswar_km, d.distance_source,
                           d.drive_time_minutes, d.tagline, d.summary,
                           d.cover_image_url, d.cover_image_alt, d.is_featured,
                           c.name AS city_name,
                           (
                               SELECT COUNT(*)
                                 FROM destination_tour_packages dtp
                                 JOIN tour_packages tp ON tp.id = dtp.package_id
                                WHERE dtp.destination_id = d.id
                                  AND tp.status = 'ACTIVE'
                                  AND tp.is_custom = FALSE
                           ) AS tour_count
                      FROM destinations d
                      JOIN cities c ON c.id = d.city_id
                     WHERE {" AND ".join(where)}
                     ORDER BY d.is_featured DESC, d.display_order, d.name
                     LIMIT :limit
                    """
                ),
                params,
            )
        )
        .mappings()
        .all()
    )
    return {
        "items": [
            {
                "id": int(r["id"]),
                "slug": r["slug"],
                "name": r["name"],
                "kind": r["kind"],
                "district": r["district"],
                "local_area": r["local_area"],
                "city_name": r["city_name"],
                "distance_from_bhubaneswar_km": (
                    float(r["distance_from_bhubaneswar_km"])
                    if r["distance_from_bhubaneswar_km"] is not None
                    else None
                ),
                "distance_source": r["distance_source"],
                "drive_time_minutes": r["drive_time_minutes"],
                "tagline": r["tagline"],
                "summary": r["summary"],
                "cover_image_url": r["cover_image_url"],
                "cover_image_alt": r["cover_image_alt"] or f"{r['name']} in Odisha",
                "is_featured": bool(r["is_featured"]),
                "tour_count": int(r["tour_count"] or 0),
            }
            for r in rows
        ],
        "total": len(rows),
    }


@router.get("/destinations/{slug}")
async def get_destination(
    slug: str,
    db: AsyncSession = Depends(get_db),
):
    row = (
        (
            await db.execute(
                text(
                    """
                    SELECT d.*, c.name AS city_name,
                           st.name AS state_name
                      FROM destinations d
                      JOIN cities c ON c.id = d.city_id
                      LEFT JOIN states st ON st.id = d.state_id
                     WHERE d.slug = :slug AND d.is_published
                     LIMIT 1
                    """
                ),
                {"slug": slug},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(404, "Destination not found")

    tours = await _tour_cards(db, int(row["id"]))
    city_id, vehicles = await _cab_quotes(db, row["distance_from_bhubaneswar_km"])
    route_slug = await db.scalar(
        text(
            """
            SELECT slug FROM cab_routes
             WHERE destination_id = :did AND is_active
             ORDER BY sort_order, id LIMIT 1
            """
        ),
        {"did": row["id"]},
    )

    distance = row["distance_from_bhubaneswar_km"]
    nearby_params: dict = {"id": row["id"]}
    if distance is not None:
        order = (
            "ABS(COALESCE(d2.distance_from_bhubaneswar_km, 9999) - :distance), d2.name"
        )
        nearby_params["distance"] = distance
    else:
        order = "d2.display_order, d2.name"
    nearby = (
        (
            await db.execute(
                text(
                    f"""
                    SELECT d2.slug, d2.name, d2.kind, d2.cover_image_url,
                           d2.cover_image_alt, d2.distance_from_bhubaneswar_km
                      FROM destinations d2
                     WHERE d2.is_published AND d2.id <> :id
                     ORDER BY {order}
                     LIMIT 4
                    """
                ),
                nearby_params,
            )
        )
        .mappings()
        .all()
    )

    return {
        "id": int(row["id"]),
        "slug": row["slug"],
        "name": row["name"],
        "kind": row["kind"],
        "tagline": row["tagline"],
        "summary": row["summary"],
        "description": row["description"],
        "geography": {
            "city_id": int(row["city_id"]),
            "city_name": row["city_name"],
            "state_id": int(row["state_id"]) if row["state_id"] else None,
            "state_name": row["state_name"],
            "district": row["district"],
            "local_area": row["local_area"],
            "latitude": float(row["latitude"]) if row["latitude"] is not None else None,
            "longitude": (
                float(row["longitude"]) if row["longitude"] is not None else None
            ),
        },
        "distance": {
            "from_city": PRICING_CITY,
            "km": float(distance) if distance is not None else None,
            "source": row["distance_source"],
            "drive_time_minutes": row["drive_time_minutes"],
        },
        "best_time": row["best_time"],
        "ideal_duration": row["ideal_duration"],
        "media": _media(row),
        "highlights": row["highlights"] or [],
        "faqs": row["faqs"] or [],
        "seo": {
            "title": row["seo_title"],
            "description": row["seo_description"],
            "keywords": row["seo_keywords"],
            "canonical_path": f"/destinations/{row['slug']}",
        },
        "tours": tours,
        "cabs": {
            "pricing_city_id": city_id,
            "pricing_city": PRICING_CITY if city_id else None,
            "route_slug": route_slug,
            "vehicles": vehicles,
            "self_drive_href": "/self-drive",
        },
        "nearby": [
            {
                "slug": r["slug"],
                "name": r["name"],
                "kind": r["kind"],
                "cover_image_url": r["cover_image_url"],
                "cover_image_alt": r["cover_image_alt"] or f"{r['name']} in Odisha",
                "distance_from_bhubaneswar_km": (
                    float(r["distance_from_bhubaneswar_km"])
                    if r["distance_from_bhubaneswar_km"] is not None
                    else None
                ),
            }
            for r in nearby
        ],
        "updated_at": row["updated_at"],
    }
