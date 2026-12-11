# ============================================================
# WAYTERO — ADMIN DESTINATIONS API
# File: app/modules/destination/admin_api.py
# Doc Ref: Docs/23_Destination_System/PLAN.md; migration 0119
#
# CRUD plus the auto-fill the owner asked for: type a place name, and the
# backend resolves the slug, the pin, the distance/time from Bhubaneswar, the
# SEO copy, and the tour packages and cab routes that already mention it.
# The admin can override any field before saving. Nothing here prices a trip —
# the public page quotes the fare engine from the saved distance.
# ============================================================

import re
import uuid
from typing import Any, Optional, cast

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import DuplicateResourceException
from app.modules.admin.cab_route_distance import (
    geocode_place,
    google_route_info,
    resolve_route_distance,
)
from app.modules.destination.models import Destination, DestinationTourPackage
from app.modules.master.models import City

router = APIRouter()

KINDS = {
    "TEMPLE",
    "BEACH",
    "LAKE",
    "WILDLIFE",
    "HILL",
    "HERITAGE",
    "ISLAND",
    "WATERFALL",
    "ADVENTURE",
    "CITY",
}
SLUG_REGEX = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SOURCE_CITY = "Bhubaneswar"


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")[:130]


async def unique_slug(
    db: AsyncSession, base: str, exclude_id: Optional[int] = None
) -> str:
    candidate = slugify(base) or "destination"
    n = 2
    while True:
        q = select(Destination.id).where(Destination.slug == candidate)
        if exclude_id is not None:
            q = q.where(Destination.id != exclude_id)
        if (await db.scalar(q.limit(1))) is None:
            return candidate
        candidate = f"{slugify(base)}-{n}"
        n += 1


class DestinationIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    slug: Optional[str] = Field(default=None, max_length=140)
    kind: str = "HERITAGE"
    city_id: int
    state_id: Optional[int] = None
    district: Optional[str] = Field(default=None, max_length=120)
    local_area: Optional[str] = Field(default=None, max_length=160)
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    distance_from_bhubaneswar_km: Optional[float] = Field(default=None, ge=0)
    distance_source: str = "MANUAL"
    drive_time_minutes: Optional[int] = Field(default=None, ge=0, le=2880)
    tagline: Optional[str] = Field(default=None, max_length=200)
    summary: Optional[str] = Field(default=None, max_length=500)
    description: Optional[str] = None
    best_time: Optional[str] = Field(default=None, max_length=200)
    ideal_duration: Optional[str] = Field(default=None, max_length=100)
    cover_image_url: Optional[str] = None
    cover_image_alt: Optional[str] = Field(default=None, max_length=200)
    hero_video_url: Optional[str] = None
    gallery: list[dict[str, Any]] = Field(default_factory=list)
    highlights: list[dict[str, Any]] = Field(default_factory=list)
    faqs: list[dict[str, Any]] = Field(default_factory=list)
    seo_title: Optional[str] = Field(default=None, max_length=120)
    seo_description: Optional[str] = Field(default=None, max_length=320)
    seo_keywords: Optional[str] = Field(default=None, max_length=500)
    is_featured: bool = False
    is_published: bool = False
    display_order: int = 0
    tour_package_ids: list[int] = Field(default_factory=list)
    cab_route_ids: list[int] = Field(default_factory=list)

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        value = (v or "").upper()
        if value not in KINDS:
            raise ValueError(f"kind must be one of {sorted(KINDS)}")
        return value

    @field_validator("distance_source")
    @classmethod
    def _source(cls, v: str) -> str:
        value = (v or "").upper()
        if value not in {"GOOGLE", "HAVERSINE", "MANUAL"}:
            raise ValueError("distance_source must be GOOGLE, HAVERSINE or MANUAL")
        return value

    @field_validator("slug")
    @classmethod
    def _slug(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not SLUG_REGEX.match(v):
            raise ValueError(
                "slug must be lowercase letters, digits and single hyphens"
            )
        return v


class DestinationUpdate(BaseModel):
    """Every field optional; only what is sent is changed.

    List fields use None to mean "leave the existing links alone" and [] to
    mean "unlink everything".
    """

    name: Optional[str] = Field(default=None, min_length=2, max_length=200)
    slug: Optional[str] = Field(default=None, max_length=140)
    kind: Optional[str] = None
    city_id: Optional[int] = None
    state_id: Optional[int] = None
    district: Optional[str] = None
    local_area: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    distance_from_bhubaneswar_km: Optional[float] = Field(default=None, ge=0)
    distance_source: Optional[str] = None
    drive_time_minutes: Optional[int] = Field(default=None, ge=0, le=2880)
    tagline: Optional[str] = None
    summary: Optional[str] = None
    description: Optional[str] = None
    best_time: Optional[str] = None
    ideal_duration: Optional[str] = None
    cover_image_url: Optional[str] = None
    cover_image_alt: Optional[str] = None
    hero_video_url: Optional[str] = None
    gallery: Optional[list[dict[str, Any]]] = None
    highlights: Optional[list[dict[str, Any]]] = None
    faqs: Optional[list[dict[str, Any]]] = None
    seo_title: Optional[str] = None
    seo_description: Optional[str] = None
    seo_keywords: Optional[str] = None
    is_featured: Optional[bool] = None
    is_published: Optional[bool] = None
    display_order: Optional[int] = None
    tour_package_ids: Optional[list[int]] = None
    cab_route_ids: Optional[list[int]] = None

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        value = v.upper()
        if value not in KINDS:
            raise ValueError(f"kind must be one of {sorted(KINDS)}")
        return value

    @field_validator("slug")
    @classmethod
    def _slug(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not SLUG_REGEX.match(v):
            raise ValueError(
                "slug must be lowercase letters, digits and single hyphens"
            )
        return v


class AutoFillIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    district: Optional[str] = Field(default=None, max_length=120)
    city_id: Optional[int] = None
    slug: Optional[str] = None


async def _replace_tours(db: AsyncSession, destination_id: int, ids: list[int]) -> None:
    existing = (
        await db.scalars(
            select(DestinationTourPackage).where(
                DestinationTourPackage.destination_id == destination_id
            )
        )
    ).all()
    for row in existing:
        await db.delete(row)
    await db.flush()
    for index, package_id in enumerate(dict.fromkeys(ids)):
        db.add(
            DestinationTourPackage(
                destination_id=destination_id,
                package_id=int(package_id),
                display_order=index,
            )
        )
    await db.flush()


async def _replace_routes(
    db: AsyncSession, destination_id: int, ids: list[int]
) -> None:
    # A route belongs to one destination; detach it first so re-linking is a
    # move, not a duplicate.
    await db.execute(
        text("UPDATE cab_routes SET destination_id = NULL WHERE destination_id = :d"),
        {"d": destination_id},
    )
    wanted = [int(i) for i in dict.fromkeys(ids)]
    if wanted:
        await db.execute(
            text(
                "UPDATE cab_routes SET destination_id = :d "
                "WHERE id = ANY(CAST(:ids AS BIGINT[]))"
            ),
            {"d": destination_id, "ids": wanted},
        )
    await db.flush()


async def _row(db: AsyncSession, destination_id: int) -> dict[str, Any]:
    row = (
        (
            await db.execute(
                text(
                    """
                    SELECT d.*, c.name AS city_name, st.name AS state_name,
                           (SELECT COUNT(*) FROM destination_tour_packages x
                             WHERE x.destination_id = d.id) AS tour_count,
                           (SELECT COUNT(*) FROM cab_routes r
                             WHERE r.destination_id = d.id) AS route_count
                      FROM destinations d
                      JOIN cities c ON c.id = d.city_id
                      LEFT JOIN states st ON st.id = d.state_id
                     WHERE d.id = :id
                    """
                ),
                {"id": destination_id},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(404, "Destination not found")
    tour_ids = (
        await db.scalars(
            select(DestinationTourPackage.package_id)
            .where(DestinationTourPackage.destination_id == destination_id)
            .order_by(DestinationTourPackage.display_order)
        )
    ).all()
    route_ids = (
        (
            await db.execute(
                text("SELECT id FROM cab_routes WHERE destination_id = :d ORDER BY id"),
                {"d": destination_id},
            )
        )
        .scalars()
        .all()
    )
    return {
        "id": int(row["id"]),
        "slug": row["slug"],
        "name": row["name"],
        "kind": row["kind"],
        "city_id": int(row["city_id"]),
        "city_name": row["city_name"],
        "state_id": int(row["state_id"]) if row["state_id"] else None,
        "state_name": row["state_name"],
        "district": row["district"],
        "local_area": row["local_area"],
        "latitude": float(row["latitude"]) if row["latitude"] is not None else None,
        "longitude": float(row["longitude"]) if row["longitude"] is not None else None,
        "distance_from_bhubaneswar_km": (
            float(row["distance_from_bhubaneswar_km"])
            if row["distance_from_bhubaneswar_km"] is not None
            else None
        ),
        "distance_source": row["distance_source"],
        "drive_time_minutes": row["drive_time_minutes"],
        "tagline": row["tagline"],
        "summary": row["summary"],
        "description": row["description"],
        "best_time": row["best_time"],
        "ideal_duration": row["ideal_duration"],
        "cover_image_url": row["cover_image_url"],
        "cover_image_alt": row["cover_image_alt"],
        "hero_video_url": row["hero_video_url"],
        "gallery": row["gallery"] or [],
        "highlights": row["highlights"] or [],
        "faqs": row["faqs"] or [],
        "seo_title": row["seo_title"],
        "seo_description": row["seo_description"],
        "seo_keywords": row["seo_keywords"],
        "is_featured": bool(row["is_featured"]),
        "is_published": bool(row["is_published"]),
        "display_order": int(row["display_order"]),
        "tour_count": int(row["tour_count"] or 0),
        "route_count": int(row["route_count"] or 0),
        "tour_package_ids": [int(x) for x in tour_ids],
        "cab_route_ids": [int(x) for x in route_ids],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


@router.get("")
async def list_destinations(db: AsyncSession = Depends(get_db)):
    ids = (
        await db.scalars(
            select(Destination.id).order_by(Destination.display_order, Destination.name)
        )
    ).all()
    return {"items": [await _row(db, int(i)) for i in ids]}


@router.get("/{destination_id}")
async def get_destination(destination_id: int, db: AsyncSession = Depends(get_db)):
    return await _row(db, destination_id)


@router.post("", status_code=201)
async def create_destination(
    payload: DestinationIn, db: AsyncSession = Depends(get_db)
):
    if not (await db.get(City, payload.city_id)):
        raise HTTPException(422, "City not found")
    state_id = payload.state_id
    if state_id is None:
        state_id = await db.scalar(
            select(City.state_id).where(City.id == payload.city_id)
        )
    slug = payload.slug or await unique_slug(db, payload.name)
    if payload.slug and not SLUG_REGEX.match(payload.slug):
        raise HTTPException(422, "Invalid slug")
    if await db.scalar(select(Destination.id).where(Destination.slug == slug)):
        raise DuplicateResourceException("Destination", "slug")

    data = payload.model_dump(exclude={"tour_package_ids", "cab_route_ids", "slug"})
    destination = Destination(
        uuid=uuid.uuid4(),
        slug=slug,
        state_id=state_id,
        **data,
    )
    db.add(destination)
    await db.flush()
    new_id = cast(int, destination.id)
    await _replace_tours(db, new_id, payload.tour_package_ids)
    await _replace_routes(db, new_id, payload.cab_route_ids)
    return await _row(db, new_id)


@router.put("/{destination_id}")
async def update_destination(
    destination_id: int,
    payload: DestinationUpdate,
    db: AsyncSession = Depends(get_db),
):
    destination = await db.get(Destination, destination_id)
    if not destination:
        raise HTTPException(404, "Destination not found")
    data = payload.model_dump(
        exclude_unset=True, exclude={"tour_package_ids", "cab_route_ids"}
    )
    if data.get("slug") and data["slug"] != destination.slug:
        if await db.scalar(
            select(Destination.id).where(
                Destination.slug == data["slug"], Destination.id != destination_id
            )
        ):
            raise DuplicateResourceException("Destination", "slug")
    if "city_id" in data and not (await db.get(City, data["city_id"])):
        raise HTTPException(422, "City not found")
    for field, value in data.items():
        setattr(destination, field, value)
    await db.flush()
    if payload.tour_package_ids is not None:
        await _replace_tours(db, destination_id, payload.tour_package_ids)
    if payload.cab_route_ids is not None:
        await _replace_routes(db, destination_id, payload.cab_route_ids)
    return await _row(db, destination_id)


@router.delete("/{destination_id}")
async def delete_destination(destination_id: int, db: AsyncSession = Depends(get_db)):
    destination = await db.get(Destination, destination_id)
    if not destination:
        raise HTTPException(404, "Destination not found")
    await db.delete(destination)
    await db.flush()
    return {"deleted": True}


@router.post("/auto-fill")
async def auto_fill(payload: AutoFillIn, db: AsyncSession = Depends(get_db)):
    """Everything an admin would otherwise type by hand, from one place name."""
    name = payload.name.strip()
    slug = payload.slug or await unique_slug(db, name)

    distance = None
    source = "MANUAL"
    minutes = None
    info = await google_route_info(
        db,
        SOURCE_CITY,
        name,
        origin_hint="Odisha",
        destination_hint=payload.district or "Odisha",
    )
    if info:
        distance, minutes = float(info[0]), int(info[1])
        source = "GOOGLE"
    else:
        try:
            value, resolved_source = await resolve_route_distance(
                db,
                SOURCE_CITY,
                name,
                origin_hint="Odisha",
                destination_hint=payload.district or "Odisha",
            )
            distance, source = float(value), resolved_source
        except Exception:
            distance, source = None, "MANUAL"
    if minutes is None and distance:
        minutes = int(round(distance / 45 * 60))
    if distance is not None:
        distance = round(distance, 1)

    coords = await geocode_place(db, name, hint=payload.district or "Odisha")

    # Tours already describing this place.
    pattern = f"%{name}%"
    tour_rows = (
        (
            await db.execute(
                text(
                    """
                    SELECT tp.id, tp.city_id
                      FROM tour_packages tp
                     WHERE tp.status = 'ACTIVE'
                       AND tp.is_custom = FALSE
                       AND (
                         tp.destination ILIKE :q
                         OR tp.package_name ILIKE :q
                         OR tp.short_description ILIKE :q
                         OR EXISTS (
                           SELECT 1 FROM tour_itineraries ti
                            WHERE ti.package_id = tp.id
                              AND (ti.title ILIKE :q OR ti.description ILIKE :q)
                         )
                       )
                     ORDER BY tp.id
                     LIMIT 12
                    """
                ),
                {"q": pattern},
            )
        )
        .mappings()
        .all()
    )
    route_rows = (
        (
            await db.execute(
                text(
                    """
                    SELECT id, destination_city_id
                      FROM cab_routes
                     WHERE destination_label ILIKE :q OR slug ILIKE :slug
                     ORDER BY sort_order, id
                     LIMIT 10
                    """
                ),
                {"q": pattern, "slug": f"%{slug}%"},
            )
        )
        .mappings()
        .all()
    )

    city_id = payload.city_id
    if city_id is None:
        city_id = next(
            (
                int(r["destination_city_id"])
                for r in route_rows
                if r["destination_city_id"]
            ),
            None,
        ) or next((int(r["city_id"]) for r in tour_rows), None)
    state_id = None
    if city_id:
        state_id = await db.scalar(select(City.state_id).where(City.id == city_id))

    km_text = f"{distance:g}" if distance is not None else None
    if km_text:
        description = (
            f"Book a cab to {name} from Bhubaneswar — {km_text} km"
            + (f", about {minutes // 60} hr {minutes % 60:02d} min" if minutes else "")
            + f". Fixed outstation fares, self-drive cars and {name} tour packages."
        )
    else:
        description = (
            f"Book a cab to {name} from Bhubaneswar. Live outstation fares, "
            f"self-drive cars and {name} tour packages with WayTero."
        )

    existing = await db.scalar(select(Destination.id).where(Destination.slug == slug))

    return {
        "slug": slug,
        "slug_exists": existing is not None,
        "city_id": city_id,
        "state_id": state_id,
        "latitude": coords[0] if coords else None,
        "longitude": coords[1] if coords else None,
        "distance_from_bhubaneswar_km": distance,
        "distance_source": source,
        "drive_time_minutes": minutes,
        "seo_title": f"{name} Cabs & Tour Packages from Bhubaneswar"[:120],
        "seo_description": description[:320],
        "seo_keywords": ", ".join(
            [
                f"{name.lower()} cab",
                f"bhubaneswar to {name.lower()} taxi",
                f"{name.lower()} tour package",
                f"{name.lower()} sightseeing",
            ]
        )[:500],
        "tour_package_ids": [int(r["id"]) for r in tour_rows],
        "cab_route_ids": [int(r["id"]) for r in route_rows],
    }
