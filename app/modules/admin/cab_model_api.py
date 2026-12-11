# ============================================================
# WAYTERO — ADMIN CAB MODEL MASTER
# File: app/modules/admin/cab_model_api.py
# Prefix: /admin/cab-models  (registered in api/router.py)
# Doc Ref: DB Schema Part 3 §10-11 (vehicle_categories), migration 0112
#
# The rate card prices a class (SEDAN, MUV, …); this master names the actual
# cars in that class so the website can list a Swift Dzire and a Honda Amaze
# separately. A model never carries a price: it inherits the rate class it is
# attached to, so the listing and the checkout quote the same sheet.
#
#   GET    /cab-models                  full master, including inactive
#   GET    /cab-models/rate-classes     classes the form can attach a car to
#   POST   /cab-models                  create
#   PATCH  /cab-models/{model_id}       edit
#   DELETE /cab-models/{model_id}       remove (bookings keep their history)
#
# Media and SEO are optional: a car saved with only a name still appears, and
# the website falls back to its category image. Branch gate classifies the
# read as global and the writes as super_only — this is platform taxonomy.
# ============================================================

import json
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db

router = APIRouter()


# ── Schemas ──────────────────────────────────────────────────


class CabModelOut(BaseModel):
    id: int
    vehicle_category_id: int
    category_name: str
    category_image_url: Optional[str] = None
    vehicle_class: str
    vehicle_label: Optional[str] = None
    name: str
    slug: str
    seating_capacity: Optional[int] = None
    luggage_capacity: Optional[int] = None
    description: Optional[str] = None
    image_url: Optional[str] = None
    icon_url: Optional[str] = None
    features: List[str] = []
    seo_title: Optional[str] = None
    seo_description: Optional[str] = None
    seo_keywords: Optional[str] = None
    display_order: int = 0
    is_featured: bool = False
    is_active: bool = True
    booking_count: int = 0
    available_vehicles: int = 0


class CabModelCreate(BaseModel):
    vehicle_category_id: int = Field(..., gt=0)
    vehicle_class: str = Field(..., min_length=1, max_length=40)
    name: str = Field(..., min_length=2, max_length=120)
    slug: Optional[str] = Field(None, max_length=160)
    seating_capacity: Optional[int] = Field(None, ge=1, le=80)
    luggage_capacity: Optional[int] = Field(None, ge=0, le=20)
    description: Optional[str] = Field(None, max_length=2000)
    image_url: Optional[str] = Field(None, max_length=1000)
    icon_url: Optional[str] = Field(None, max_length=1000)
    features: List[str] = Field(default_factory=list)
    seo_title: Optional[str] = Field(None, max_length=120)
    seo_description: Optional[str] = Field(None, max_length=320)
    seo_keywords: Optional[str] = Field(None, max_length=500)
    display_order: int = Field(0, ge=0, le=9999)
    is_featured: bool = False
    is_active: bool = True


class CabModelUpdate(BaseModel):
    vehicle_category_id: Optional[int] = Field(None, gt=0)
    vehicle_class: Optional[str] = Field(None, min_length=1, max_length=40)
    name: Optional[str] = Field(None, min_length=2, max_length=120)
    slug: Optional[str] = Field(None, max_length=160)
    seating_capacity: Optional[int] = Field(None, ge=1, le=80)
    luggage_capacity: Optional[int] = Field(None, ge=0, le=20)
    description: Optional[str] = Field(None, max_length=2000)
    image_url: Optional[str] = Field(None, max_length=1000)
    icon_url: Optional[str] = Field(None, max_length=1000)
    features: Optional[List[str]] = None
    seo_title: Optional[str] = Field(None, max_length=120)
    seo_description: Optional[str] = Field(None, max_length=320)
    seo_keywords: Optional[str] = Field(None, max_length=500)
    display_order: Optional[int] = Field(None, ge=0, le=9999)
    is_featured: Optional[bool] = None
    is_active: Optional[bool] = None


class RateClassOut(BaseModel):
    vehicle_class: str
    vehicle_label: str
    seating_capacity: Optional[int] = None
    vehicle_category_id: Optional[int] = None
    category_name: Optional[str] = None
    model_count: int = 0


# ── Helpers ──────────────────────────────────────────────────


def _slugify(value: str) -> str:
    out = value.lower().replace("+", "").replace("/", " ")
    cleaned = "".join(ch if ch.isalnum() else "-" for ch in out)
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned.strip("-")


async def _assert_class_matches_category(
    db: AsyncSession, vehicle_class: str, category_id: int
) -> None:
    """A car's class and category must agree.

    Without this check an admin can attach a Sedan model to the MUV category,
    and the website would show it as a 7-seater while pricing it from the
    Sedan card. The class row is the authority for the mapping.
    """
    row = (
        (
            await db.execute(
                text(
                    """
                    SELECT vehicle_category_id
                      FROM cab_rental_rates
                     WHERE vehicle_class = :vehicle_class
                     ORDER BY city_id NULLS FIRST
                     LIMIT 1
                    """
                ),
                {"vehicle_class": vehicle_class},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown rate class '{vehicle_class}'.",
        )
    mapped = row.get("vehicle_category_id")
    if mapped is not None and int(mapped) != int(category_id):
        raise HTTPException(
            status_code=400,
            detail=(
                f"Rate class '{vehicle_class}' belongs to a different vehicle "
                "category. Pick the category that rate class is mapped to."
            ),
        )
    exists = (
        await db.execute(
            text(
                "SELECT 1 FROM vehicle_categories "
                "WHERE id = :id AND is_active = TRUE"
            ),
            {"id": category_id},
        )
    ).scalar()
    if not exists:
        raise HTTPException(status_code=400, detail="Vehicle category not found.")


_SELECT = """
    SELECT m.id, m.vehicle_category_id, m.vehicle_class, m.name, m.slug,
           m.seating_capacity, m.luggage_capacity, m.description,
           m.image_url, m.icon_url, m.features, m.seo_title,
           m.seo_description, m.seo_keywords, m.display_order,
           m.is_featured, m.is_active,
           c.category_name, c.image_url AS category_image_url,
           r.vehicle_label,
           (SELECT COUNT(*) FROM cab_bookings b WHERE b.cab_model_id = m.id)
               AS booking_count,
           (SELECT COUNT(*) FROM vehicles v
             WHERE v.cab_model_id = m.id
               AND v.status = 'ACTIVE'
               AND v.deleted_at IS NULL) AS available_vehicles
      FROM cab_models m
      JOIN vehicle_categories c ON c.id = m.vehicle_category_id
      LEFT JOIN LATERAL (
          SELECT vehicle_label
            FROM cab_rental_rates
           WHERE vehicle_class = m.vehicle_class
           ORDER BY city_id NULLS FIRST
           LIMIT 1
      ) r ON TRUE
"""


def _row_out(row) -> CabModelOut:
    data = dict(row)
    features = data.get("features")
    if isinstance(features, str):
        try:
            features = json.loads(features)
        except ValueError:
            features = []
    data["features"] = features or []
    data["booking_count"] = int(data.get("booking_count") or 0)
    data["available_vehicles"] = int(data.get("available_vehicles") or 0)
    return CabModelOut(**data)


# ── Routes ───────────────────────────────────────────────────


@router.get("", response_model=List[CabModelOut], tags=["Cab Models"])
async def list_cab_models(
    active_only: bool = Query(False),
    category_id: Optional[int] = Query(None, gt=0),
    q: Optional[str] = Query(None, max_length=80),
    db: AsyncSession = Depends(get_db),
):
    sql = _SELECT + " WHERE TRUE"
    params: dict = {}
    if active_only:
        sql += " AND m.is_active = TRUE"
    if category_id:
        sql += " AND m.vehicle_category_id = :category_id"
        params["category_id"] = category_id
    if q:
        sql += " AND (m.name ILIKE :q OR m.slug ILIKE :q)"
        params["q"] = f"%{q.strip()}%"
    sql += " ORDER BY m.display_order, c.category_name, m.name"
    rows = (await db.execute(text(sql), params)).mappings().all()
    return [_row_out(r) for r in rows]


@router.get("/rate-classes", response_model=List[RateClassOut], tags=["Cab Models"])
async def list_rate_classes(db: AsyncSession = Depends(get_db)):
    """Every class on the card, with the category it maps to and how many
    cars are already attached. The form uses this so a class is chosen from
    the sheet, not typed from memory."""
    rows = (
        (
            await db.execute(
                text(
                    """
                    SELECT r.vehicle_class,
                           MAX(r.vehicle_label) AS vehicle_label,
                           MAX(r.seating_capacity) AS seating_capacity,
                           MAX(r.vehicle_category_id) AS vehicle_category_id,
                           MAX(c.category_name) AS category_name,
                           COUNT(m.id) AS model_count
                      FROM cab_rental_rates r
                      LEFT JOIN vehicle_categories c
                             ON c.id = r.vehicle_category_id
                      LEFT JOIN cab_models m
                             ON m.vehicle_class = r.vehicle_class
                     GROUP BY r.vehicle_class
                     ORDER BY MAX(r.vehicle_label)
                    """
                )
            )
        )
        .mappings()
        .all()
    )
    return [
        RateClassOut(
            vehicle_class=r["vehicle_class"],
            vehicle_label=r["vehicle_label"] or r["vehicle_class"],
            seating_capacity=r["seating_capacity"],
            vehicle_category_id=r["vehicle_category_id"],
            category_name=r["category_name"],
            model_count=int(r["model_count"] or 0),
        )
        for r in rows
    ]


@router.post("", response_model=CabModelOut, status_code=201, tags=["Cab Models"])
async def create_cab_model(payload: CabModelCreate, db: AsyncSession = Depends(get_db)):
    await _assert_class_matches_category(
        db, payload.vehicle_class, payload.vehicle_category_id
    )
    slug = _slugify(payload.slug or payload.name)
    if not slug:
        raise HTTPException(status_code=400, detail="Enter a valid model name.")
    duplicate = (
        await db.execute(
            text("SELECT 1 FROM cab_models WHERE slug = :slug"), {"slug": slug}
        )
    ).scalar()
    if duplicate:
        raise HTTPException(
            status_code=409,
            detail=f"Another cab model already uses the slug '{slug}'.",
        )

    model_id = (
        await db.execute(
            text(
                """
                INSERT INTO cab_models (
                    vehicle_category_id, vehicle_class, name, slug,
                    seating_capacity, luggage_capacity, description,
                    image_url, icon_url, features, seo_title, seo_description,
                    seo_keywords, display_order, is_featured, is_active
                ) VALUES (
                    :vehicle_category_id, :vehicle_class, :name, :slug,
                    :seating_capacity, :luggage_capacity, :description,
                    :image_url, :icon_url, CAST(:features AS jsonb),
                    :seo_title, :seo_description, :seo_keywords,
                    :display_order, :is_featured, :is_active
                ) RETURNING id
                """
            ),
            {
                **payload.model_dump(exclude={"features", "slug"}),
                "slug": slug,
                "features": json.dumps(payload.features),
            },
        )
    ).scalar_one()

    row = (
        (await db.execute(text(_SELECT + " WHERE m.id = :id"), {"id": model_id}))
        .mappings()
        .one()
    )
    return _row_out(row)


@router.patch("/{model_id}", response_model=CabModelOut, tags=["Cab Models"])
async def update_cab_model(
    model_id: int,
    payload: CabModelUpdate,
    db: AsyncSession = Depends(get_db),
):
    current = (
        (await db.execute(text(_SELECT + " WHERE m.id = :id"), {"id": model_id}))
        .mappings()
        .first()
    )
    if not current:
        raise HTTPException(status_code=404, detail="Cab model not found.")

    vehicle_class = payload.vehicle_class or current["vehicle_class"]
    category_id = (
        payload.vehicle_category_id
        if payload.vehicle_category_id is not None
        else int(current["vehicle_category_id"])
    )
    if payload.vehicle_class is not None or payload.vehicle_category_id is not None:
        await _assert_class_matches_category(db, vehicle_class, category_id)

    if payload.slug is not None and not payload.slug.strip():
        raise HTTPException(status_code=400, detail="Slug cannot be empty.")
    slug = (
        _slugify(payload.slug)
        if payload.slug is not None
        else _slugify(payload.name or current["name"])
    )
    clash = (
        await db.execute(
            text("SELECT 1 FROM cab_models WHERE slug = :slug AND id <> :id"),
            {"slug": slug, "id": model_id},
        )
    ).scalar()
    if clash:
        raise HTTPException(
            status_code=409,
            detail=f"Another cab model already uses the slug '{slug}'.",
        )

    fields = payload.model_dump(exclude_unset=True, exclude={"features", "slug"})
    fields.update({"slug": slug, "id": model_id, "vehicle_class": vehicle_class})
    assignments = [f"{key} = :{key}" for key in fields if key != "id"]
    if payload.features is not None:
        fields["features"] = json.dumps(payload.features)
        assignments.append("features = CAST(:features AS jsonb)")
    assignments.append("updated_at = NOW()")
    await db.execute(
        text(f"UPDATE cab_models SET {', '.join(assignments)} WHERE id = :id"),
        fields,
    )
    row = (
        (await db.execute(text(_SELECT + " WHERE m.id = :id"), {"id": model_id}))
        .mappings()
        .one()
    )
    return _row_out(row)


@router.delete("/{model_id}", tags=["Cab Models"])
async def delete_cab_model(model_id: int, db: AsyncSession = Depends(get_db)):
    existing = (
        await db.execute(
            text("SELECT name FROM cab_models WHERE id = :id"), {"id": model_id}
        )
    ).scalar()
    if not existing:
        raise HTTPException(status_code=404, detail="Cab model not found.")
    # Bookings keep their own snapshot of what was sold; the FK is SET NULL so
    # removing a discontinued car does not erase booking history.
    await db.execute(text("DELETE FROM cab_models WHERE id = :id"), {"id": model_id})
    return {"success": True, "message": f"Cab model '{existing}' deleted."}
