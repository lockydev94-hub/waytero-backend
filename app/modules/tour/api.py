"""Tour package catalog, approval and fixed-package booking APIs.

Routes are mounted in ``app.api.router`` under the admin, partner, public and
customer-care prefixes.  The same package payload is intentionally used by all
surfaces so an approval edit cannot silently diverge from the customer page.
"""

import re

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, desc, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.modules.admin.models import CommissionRule
from app.modules.auth.models.user import User
from app.modules.booking.models import BookingService, MasterBooking
from app.modules.booking.services.numbering import next_master_booking_number
from app.modules.customer.models import Customer
from app.modules.master.models import City
from app.modules.partner.models import Partner, PartnerService
from app.modules.vehicle.models import VehicleCategory
from app.modules.tour.models import (
    TourBooking,
    TourItinerary,
    TourPackage,
    TourPackageExclusion,
    TourPackageInclusion,
    TourPackageMedia,
    TourPackagePricing,
    TourParticipant,
)


class ItineraryIn(BaseModel):
    day_number: int = Field(ge=1)
    title: str = Field(min_length=2, max_length=255)
    description: Optional[str] = None
    activities: list[str] = Field(default_factory=list)
    overnight_city_id: Optional[int] = None


class PricingIn(BaseModel):
    persons_count: int = Field(ge=1)
    package_price: Decimal = Field(gt=0)
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None


class PackageIn(BaseModel):
    partner_id: Optional[int] = None
    package_name: str = Field(min_length=3, max_length=255)
    slug: Optional[str] = Field(default=None, max_length=120)
    seo_title: Optional[str] = Field(default=None, max_length=120)
    seo_description: Optional[str] = Field(default=None, max_length=320)
    seo_keywords: Optional[str] = Field(default=None, max_length=500)
    package_type: str = "FIXED"
    destination: str = Field(min_length=2, max_length=255)
    city_id: int
    duration_days: int = Field(ge=1, le=90)
    duration_nights: int = Field(ge=0, le=89)
    minimum_persons: int = Field(default=1, ge=1)
    maximum_persons: Optional[int] = Field(default=None, ge=1)
    short_description: Optional[str] = Field(default=None, max_length=500)
    description: Optional[str] = None
    terms_and_conditions: Optional[str] = None
    itinerary: list[ItineraryIn] = Field(default_factory=list)
    inclusions: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    pricing: list[PricingIn] = Field(default_factory=list)
    media: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, v: Optional[str]) -> Optional[str]:
        from app.modules.hotel.validators import SLUG_REGEX

        if v is not None and not SLUG_REGEX.match(v):
            raise ValueError(
                "slug must be lowercase letters, digits and single hyphens"
            )
        return v


class PackageUpdate(BaseModel):
    package_name: Optional[str] = Field(default=None, min_length=3, max_length=255)
    slug: Optional[str] = Field(default=None, max_length=120)
    seo_title: Optional[str] = Field(default=None, max_length=120)
    seo_description: Optional[str] = Field(default=None, max_length=320)
    seo_keywords: Optional[str] = Field(default=None, max_length=500)
    package_type: Optional[str] = None
    destination: Optional[str] = None
    city_id: Optional[int] = None
    duration_days: Optional[int] = Field(default=None, ge=1, le=90)
    duration_nights: Optional[int] = Field(default=None, ge=0, le=89)
    minimum_persons: Optional[int] = Field(default=None, ge=1)
    maximum_persons: Optional[int] = Field(default=None, ge=1)
    short_description: Optional[str] = Field(default=None, max_length=500)
    description: Optional[str] = None
    terms_and_conditions: Optional[str] = None
    itinerary: Optional[list[ItineraryIn]] = None
    inclusions: Optional[list[str]] = None
    exclusions: Optional[list[str]] = None
    pricing: Optional[list[PricingIn]] = None
    media: Optional[list[dict[str, Any]]] = None

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, v: Optional[str]) -> Optional[str]:
        from app.modules.hotel.validators import SLUG_REGEX

        if v is not None and not SLUG_REGEX.match(v):
            raise ValueError(
                "slug must be lowercase letters, digits and single hyphens"
            )
        return v


class StatusIn(BaseModel):
    status: str
    rejection_reason: Optional[str] = None


class ParticipantIn(BaseModel):
    participant_name: str = Field(min_length=2, max_length=255)
    mobile: Optional[str] = None
    age: Optional[int] = Field(default=None, ge=0, le=120)
    gender: Optional[str] = None
    id_type: Optional[str] = None
    id_number: Optional[str] = None


class BookingIn(BaseModel):
    package_id: int
    travel_start_date: date
    persons_count: int = Field(ge=1)
    special_requests: Optional[str] = None
    coupon_code: Optional[str] = Field(default=None, max_length=50)
    # Offer attribution hint (migration 0077) — the server resolves the real
    # offer from the validated coupon + package; a forged slug is ignored.
    offer_slug: Optional[str] = Field(default=None, max_length=160)
    participants: list[ParticipantIn] = Field(default_factory=list)

    @field_validator("coupon_code")
    @classmethod
    def _normalize_coupon(cls, value: Optional[str]) -> Optional[str]:
        return value.strip().upper() or None if value is not None else None


class TourAdvanceIn(BaseModel):
    amount: float = Field(gt=0)
    payment_mode: str  # CASH | ONLINE | UPI | WALLET
    received_by: str = "ADMIN"  # ADMIN | PARTNER | DRIVER
    reference_number: Optional[str] = None
    notes: Optional[str] = None


class TourVehicleAssignIn(BaseModel):
    vehicle_id: Optional[int] = None
    driver_id: Optional[int] = None


class TourTripUpdateIn(BaseModel):
    travel_start_date: Optional[str] = None
    travel_end_date: Optional[str] = None
    persons_count: Optional[int] = Field(default=None, ge=1)
    pickup_location: Optional[str] = None
    pickup_datetime: Optional[str] = None
    hotel_details: Optional[str] = None
    other_details: Optional[str] = None


class TourChargeIn(BaseModel):
    label: str = Field(min_length=2, max_length=255)
    amount: float = Field(gt=0)
    reason: Optional[str] = None


# ── Custom / private tour plan (migration 0109) ──────────────────────────────
# Admin builds these for one customer. The plan is deliberately separate from
# a published package: status CUSTOM keeps it out of the website catalog, while
# the normal tour package columns let the existing booking, partner acceptance,
# invoice and PDF paths work without a second booking engine.


class CustomPlaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    arrival_time: Optional[str] = Field(default=None, max_length=20)
    distance_from_previous_km: float = Field(default=0, ge=0)
    distance_source: Optional[str] = Field(default=None, max_length=20)
    notes: Optional[str] = Field(default=None, max_length=500)


class CustomHotelIn(BaseModel):
    enabled: bool = False
    hotel_name: Optional[str] = Field(default=None, max_length=255)
    address: Optional[str] = Field(default=None, max_length=500)
    category: Optional[str] = Field(default=None, max_length=100)
    room_type: Optional[str] = Field(default=None, max_length=100)
    rooms: int = Field(default=1, ge=1, le=20)
    nights: int = Field(default=1, ge=1, le=30)
    cost: float = Field(default=0, ge=0)
    notes: Optional[str] = Field(default=None, max_length=500)


class CustomDayIn(BaseModel):
    day_number: int = Field(ge=1, le=90)
    title: str = Field(min_length=2, max_length=255)
    description: Optional[str] = None
    places: list[CustomPlaceIn] = Field(default_factory=list)
    hotel: Optional[CustomHotelIn] = None
    other_cost: float = Field(default=0, ge=0)
    notes: Optional[str] = None


class CustomPlanIn(BaseModel):
    customer_id: int
    partner_id: int
    package_name: str = Field(min_length=3, max_length=255)
    destination: str = Field(min_length=2, max_length=255)
    city_id: int
    duration_days: int = Field(ge=1, le=30)
    duration_nights: int = Field(ge=0, le=29)
    travel_start_date: date
    persons_count: int = Field(ge=1)
    minimum_persons: int = Field(default=1, ge=1)
    maximum_persons: Optional[int] = Field(default=None, ge=1)
    pickup_location: Optional[str] = Field(default=None, max_length=500)
    short_description: Optional[str] = Field(default=None, max_length=500)
    description: Optional[str] = None
    cab_category_id: int
    days: list[CustomDayIn] = Field(min_length=1)
    inclusions: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    media: list[str] = Field(default_factory=list)
    toll_cost: float = Field(default=0, ge=0)
    other_cost: float = Field(default=0, ge=0)
    quoted_price: Optional[Decimal] = Field(default=None, gt=0)
    book_now: bool = False
    special_requests: Optional[str] = None
    participants: list[ParticipantIn] = Field(default_factory=list)


class CustomEstimateIn(BaseModel):
    city_id: int
    travel_start_date: date
    duration_days: int = Field(ge=1, le=30)
    cab_category_id: int
    days: list[CustomDayIn] = Field(min_length=1)
    toll_cost: float = Field(default=0, ge=0)
    other_cost: float = Field(default=0, ge=0)


class CustomBookIn(BaseModel):
    partner_id: int
    quoted_price: Decimal = Field(gt=0)
    travel_start_date: date
    persons_count: int = Field(ge=1)
    special_requests: Optional[str] = None
    participants: list[ParticipantIn] = Field(default_factory=list)


class CustomRouteDistanceIn(BaseModel):
    origin: str = Field(min_length=1, max_length=500)
    destination: str = Field(min_length=1, max_length=500)
    origin_hint: Optional[str] = Field(default=None, max_length=255)
    destination_hint: Optional[str] = Field(default=None, max_length=255)


ADMIN_ROLES = ("SUPER_ADMIN", "ADMIN", "CCO", "VERIFICATION_OFFICER")
PARTNER_ROLES = ("PARTNER", "ADMIN", "SUPER_ADMIN")


def _actor_uuid(user: dict) -> Optional[UUID]:
    raw = user.get("sub")
    return UUID(str(raw)) if raw else None


async def _partner_id(db: AsyncSession, user: dict) -> Optional[int]:
    actor = _actor_uuid(user)
    if not actor:
        return None
    return await db.scalar(select(Partner.id).where(Partner.user_id == actor))


async def _customer_id(db: AsyncSession, user: dict) -> Optional[int]:
    actor = _actor_uuid(user)
    if not actor:
        return None
    return await db.scalar(select(Customer.id).where(Customer.user_id == actor))


async def _validate_booking_coupon(
    db: AsyncSession,
    *,
    code: Optional[str],
    customer_id: int,
    package: TourPackage,
    total: Decimal,
):
    if not code:
        return None
    from app.modules.admin.coupon_api import ValidateRequest, validate_coupon

    mobile = await db.scalar(
        select(User.mobile_number)
        .join(Customer, Customer.user_id == User.id)
        .where(Customer.id == customer_id)
    )
    validation = await validate_coupon(
        ValidateRequest(
            coupon_code=code,
            service_type="TOUR",
            city_id=package.city_id,
            booking_amount=total,
            customer_id=customer_id,
            customer_mobile=mobile,
            partner_id=package.partner_id,
            # Offer scope (migration 0077): server-owned booking target.
            tour_package_id=package.id,
            vehicle_category_id=None,
            hotel_id=None,
            hotel_room_category_id=None,
        ),
        db,
        reserve=True,
    )
    if not validation.valid:
        raise HTTPException(400, validation.message)
    return validation


async def _tour_offer_coupon_snapshot(db, tour):
    """(offer, coupon) display snapshot for badges + partner accept banner
    (migration 0077). coupon_usages is the immutable financial truth."""
    from sqlalchemy import text as _text

    offer = None
    if getattr(tour, "offer_id", None):
        orow = (
            (
                await db.execute(
                    _text("SELECT title, slug, image_url FROM offers WHERE id = :oid"),
                    {"oid": tour.offer_id},
                )
            )
            .mappings()
            .first()
        )
        if orow:
            offer = dict(orow)
    coupon = None
    crow = (
        (
            await db.execute(
                _text(
                    """
                    SELECT co.coupon_code, cu.coupon_type, cu.discount_applied,
                           cu.partner_share, cu.platform_share
                    FROM coupon_usages cu JOIN coupons co ON co.id = cu.coupon_id
                    WHERE cu.tour_booking_id = :tid
                    """
                ),
                {"tid": tour.id},
            )
        )
        .mappings()
        .first()
    )
    if crow:
        coupon = {
            "code": crow["coupon_code"],
            "type": crow["coupon_type"],
            "discount_amount": float(crow["discount_applied"]),
            "partner_share": float(crow["partner_share"]),
            "platform_share": float(crow["platform_share"]),
        }
    return offer, coupon


def _slug(name: str, code: str) -> str:
    """SEO-friendly, unique slug for a tour package.

    The package name alone (slugified) is preferred — internal codes like
    ``TP-20260913-0001`` in the URL hurt SEO and CTR. The code is appended
    only when needed to break collisions between same-named packages.
    """
    import re

    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "tour"
    return base


async def _unique_slug(
    db: AsyncSession, base: str, exclude_id: int | None = None
) -> str:
    """Return ``base``, or ``base-2``/``base-3``… until unique among packages."""
    candidate = base
    suffix = 2
    q = select(TourPackage.id).where(TourPackage.slug == candidate)
    if exclude_id is not None:
        q = q.where(TourPackage.id != exclude_id)
    while (await db.scalar(q.limit(1))) is not None:
        candidate = f"{base}-{suffix}"
        suffix += 1
        q = select(TourPackage.id).where(TourPackage.slug == candidate)
        if exclude_id is not None:
            q = q.where(TourPackage.id != exclude_id)
    return candidate


async def _ensure_slug_unique(
    db: AsyncSession, slug: str, exclude_id: int | None = None
) -> None:
    from app.core.exceptions import DuplicateResourceException

    q = select(TourPackage.id).where(TourPackage.slug == slug)
    if exclude_id is not None:
        q = q.where(TourPackage.id != exclude_id)
    if (await db.scalar(q.limit(1))) is not None:
        raise DuplicateResourceException("Tour package", "slug")


async def _new_code(db: AsyncSession) -> str:
    count = await db.scalar(select(func.count(TourPackage.id))) or 0
    return f"TP-{datetime.now(timezone.utc):%Y%m%d}-{int(count) + 1:04d}"


async def _replace_children(
    db: AsyncSession, package_id: int, payload: PackageUpdate | PackageIn
) -> None:
    for model in (
        TourItinerary,
        TourPackageInclusion,
        TourPackageExclusion,
        TourPackagePricing,
        TourPackageMedia,
    ):
        rows = (
            await db.scalars(select(model).where(model.package_id == package_id))
        ).all()
        for row in rows:
            await db.delete(row)
    await db.flush()
    for row in payload.itinerary or []:
        db.add(
            TourItinerary(
                package_id=package_id,
                day_number=row.day_number,
                title=row.title,
                description=row.description,
                activities=row.activities,
                overnight_city_id=row.overnight_city_id,
            )
        )
    for value in payload.inclusions or []:
        if value.strip():
            db.add(
                TourPackageInclusion(
                    package_id=package_id, inclusion_text=value.strip()
                )
            )
    for value in payload.exclusions or []:
        if value.strip():
            db.add(
                TourPackageExclusion(
                    package_id=package_id, exclusion_text=value.strip()
                )
            )
    for row in payload.pricing or []:
        db.add(
            TourPackagePricing(
                package_id=package_id,
                persons_count=row.persons_count,
                package_price=row.package_price,
                effective_from=row.effective_from,
                effective_to=row.effective_to,
            )
        )
    for i, row in enumerate(payload.media or []):
        url = str(row.get("media_url") or row.get("url") or "").strip()
        if url:
            db.add(
                TourPackageMedia(
                    package_id=package_id,
                    media_type=str(row.get("media_type", "IMAGE")),
                    media_url=url,
                    caption=row.get("caption"),
                    display_order=i,
                    is_primary=bool(row.get("is_primary", i == 0)),
                )
            )


async def _package_payload(
    db: AsyncSession, package: TourPackage, include_private: bool = True
) -> dict[str, Any]:
    city_name = await db.scalar(select(City.name).where(City.id == package.city_id))
    partner = (
        await db.execute(
            select(Partner.business_name, Partner.partner_code).where(
                Partner.id == package.partner_id
            )
        )
    ).one_or_none()
    itineraries = (
        await db.scalars(
            select(TourItinerary)
            .where(TourItinerary.package_id == package.id)
            .order_by(TourItinerary.day_number)
        )
    ).all()
    inclusions = (
        await db.scalars(
            select(TourPackageInclusion)
            .where(TourPackageInclusion.package_id == package.id)
            .order_by(TourPackageInclusion.id)
        )
    ).all()
    exclusions = (
        await db.scalars(
            select(TourPackageExclusion)
            .where(TourPackageExclusion.package_id == package.id)
            .order_by(TourPackageExclusion.id)
        )
    ).all()
    pricing = (
        await db.scalars(
            select(TourPackagePricing)
            .where(TourPackagePricing.package_id == package.id)
            .order_by(TourPackagePricing.persons_count)
        )
    ).all()
    media = (
        await db.scalars(
            select(TourPackageMedia)
            .where(TourPackageMedia.package_id == package.id)
            .order_by(TourPackageMedia.display_order)
        )
    ).all()
    # Destination chips (migration 0119): the free-text `destination` column
    # becomes links to the destination pages, so a package earns the place's
    # search demand instead of only mentioning it.
    destination_rows = (
        (
            await db.execute(
                text(
                    """
                    SELECT d.slug, d.name, d.kind, d.cover_image_url,
                           d.cover_image_alt, d.summary,
                           d.distance_from_bhubaneswar_km
                      FROM destination_tour_packages dtp
                      JOIN destinations d ON d.id = dtp.destination_id
                     WHERE dtp.package_id = :pid AND d.is_published
                     ORDER BY dtp.display_order, d.name
                    """
                ),
                {"pid": package.id},
            )
        )
        .mappings()
        .all()
    )
    data = {
        "id": package.id,
        "uuid": str(package.uuid),
        "package_code": package.package_code,
        "slug": package.slug,
        "package_name": package.package_name,
        "seo_title": package.seo_title,
        "seo_description": package.seo_description,
        "seo_keywords": package.seo_keywords,
        "package_type": package.package_type,
        "destination": package.destination,
        "city_id": package.city_id,
        "city_name": city_name,
        "duration_days": package.duration_days,
        "duration_nights": package.duration_nights,
        "minimum_persons": package.minimum_persons,
        "maximum_persons": package.maximum_persons,
        "short_description": package.short_description,
        "description": package.description,
        "terms_and_conditions": package.terms_and_conditions,
        "status": package.status,
        "is_custom": bool(getattr(package, "is_custom", False)),
        "custom_customer_id": getattr(package, "custom_customer_id", None),
        "custom_plan": getattr(package, "custom_plan", None),
        "estimated_cost": float(getattr(package, "estimated_cost", 0) or 0),
        "quoted_price": (
            float(package.quoted_price)
            if getattr(package, "quoted_price", None) is not None
            else None
        ),
        "partner_id": package.partner_id,
        "partner_name": (partner[0] if partner else None),
        "partner_code": (partner[1] if partner else None),
        "rejection_reason": package.rejection_reason,
        "submitted_at": package.submitted_at,
        "approved_at": package.approved_at,
        "activated_at": package.activated_at,
        "created_at": package.created_at,
        "updated_at": package.updated_at,
        "itinerary": [
            {
                "id": x.id,
                "day_number": x.day_number,
                "title": x.title,
                "description": x.description,
                "activities": x.activities or [],
                "overnight_city_id": x.overnight_city_id,
            }
            for x in itineraries
        ],
        "inclusions": [{"id": x.id, "text": x.inclusion_text} for x in inclusions],
        "exclusions": [{"id": x.id, "text": x.exclusion_text} for x in exclusions],
        "pricing": [
            {
                "id": x.id,
                "persons_count": x.persons_count,
                "package_price": float(x.package_price),
                "effective_from": x.effective_from,
                "effective_to": x.effective_to,
            }
            for x in pricing
        ],
        "media": [
            {
                "id": x.id,
                "media_type": x.media_type,
                "media_url": x.media_url,
                "caption": x.caption,
                "is_primary": x.is_primary,
            }
            for x in media
        ],
        "destinations": [
            {
                "slug": d["slug"],
                "name": d["name"],
                "kind": d["kind"],
                "cover_image_url": d["cover_image_url"],
                "cover_image_alt": d["cover_image_alt"] or f"{d['name']} in Odisha",
                "summary": d["summary"],
                "distance_from_bhubaneswar_km": (
                    float(d["distance_from_bhubaneswar_km"])
                    if d["distance_from_bhubaneswar_km"] is not None
                    else None
                ),
            }
            for d in destination_rows
        ],
    }
    if not include_private:
        data.pop("rejection_reason", None)
        data.pop("partner_id", None)
        data.pop("partner_code", None)
        data.pop("custom_customer_id", None)
        data.pop("custom_plan", None)
        data.pop("estimated_cost", None)
        data.pop("quoted_price", None)
    return data


async def _find_package(
    db: AsyncSession, package_id: int, *, own_partner_id: Optional[int] = None
) -> TourPackage:
    stmt = select(TourPackage).where(TourPackage.id == package_id)
    if own_partner_id is not None:
        stmt = stmt.where(TourPackage.partner_id == own_partner_id)
    package = await db.scalar(stmt)
    if not package:
        raise HTTPException(404, "Tour package not found")
    return package


async def _save_package(
    db: AsyncSession,
    payload: PackageIn,
    user: dict,
    *,
    partner_id: int,
    status_value: str,
) -> TourPackage:
    code = await _new_code(db)
    slug = payload.slug or await _unique_slug(db, _slug(payload.package_name, code))
    await _ensure_slug_unique(db, slug)
    package = TourPackage(
        partner_id=partner_id,
        package_code=code,
        slug=slug,
        package_name=payload.package_name,
        seo_title=payload.seo_title,
        seo_description=payload.seo_description,
        seo_keywords=payload.seo_keywords,
        package_type=payload.package_type.upper(),
        destination=payload.destination,
        city_id=payload.city_id,
        duration_days=payload.duration_days,
        duration_nights=payload.duration_nights,
        minimum_persons=payload.minimum_persons,
        maximum_persons=payload.maximum_persons,
        short_description=payload.short_description,
        description=payload.description,
        terms_and_conditions=payload.terms_and_conditions,
        status=status_value,
        created_by=_actor_uuid(user),
        submitted_at=(
            datetime.now(timezone.utc)
            if status_value in {"PENDING_APPROVAL", "ACTIVE"}
            else None
        ),
        approved_at=(datetime.now(timezone.utc) if status_value == "ACTIVE" else None),
        activated_at=(datetime.now(timezone.utc) if status_value == "ACTIVE" else None),
    )
    db.add(package)
    await db.flush()
    await _replace_children(db, package.id, payload)
    return package


async def _commission(db: AsyncSession, package: TourPackage) -> Decimal:
    rule = await db.scalar(
        select(CommissionRule)
        .where(
            CommissionRule.service_type == "TOUR",
            CommissionRule.commission_type == "PERCENTAGE",
            CommissionRule.is_active.is_(True),
            or_(
                CommissionRule.city_id == package.city_id,
                CommissionRule.city_id.is_(None),
            ),
        )
        .order_by(
            CommissionRule.city_id.desc().nullslast(), desc(CommissionRule.created_at)
        )
        .limit(1)
    )
    return Decimal(
        str(rule.commission_value if rule and rule.commission_value is not None else 10)
    ).quantize(Decimal("0.01"))


async def _price_for(
    db: AsyncSession, package: TourPackage, persons: int
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    rows = (
        await db.scalars(
            select(TourPackagePricing)
            .where(TourPackagePricing.package_id == package.id)
            .order_by(TourPackagePricing.persons_count)
        )
    ).all()
    if not rows:
        raise HTTPException(422, "This package has no active pricing slabs")
    if persons < package.minimum_persons or (
        package.maximum_persons and persons > package.maximum_persons
    ):
        raise HTTPException(
            422,
            f"This package accepts {package.minimum_persons}–{package.maximum_persons or 'unlimited'} travellers",
        )
    row = next((r for r in rows if r.persons_count >= persons), rows[-1])
    total = Decimal(row.package_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    percent = await _commission(db, package)
    commission = (total * percent / Decimal("100")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return total, commission, total - commission, percent


# ════════════════════════════════════════════════════════════════
# CUSTOM TOUR PLAN HELPERS
# ════════════════════════════════════════════════════════════════

_CUSTOM_ESTIMATE_TRIP_TYPES = (
    "ROUND_TRIP",
    "OUTSTATION",
    "ONE_WAY",
    "LOCAL",
)


def _custom_days_total_km(days: list[CustomDayIn]) -> float:
    return round(
        sum(
            max(float(place.distance_from_previous_km or 0), 0)
            for day in days
            for place in day.places
        ),
        2,
    )


def _validate_custom_days(
    days: list[CustomDayIn],
    duration_days: int,
    duration_nights: int | None = None,
) -> None:
    if len(days) != duration_days:
        raise HTTPException(
            422,
            f"The itinerary has {len(days)} day(s), but the package duration is "
            f"{duration_days} day(s). Add exactly one itinerary day per package day.",
        )
    if duration_nights is not None and duration_nights != duration_days - 1:
        raise HTTPException(422, "Nights must be exactly one less than days.")
    numbers = sorted(day.day_number for day in days)
    if numbers != list(range(1, duration_days + 1)):
        raise HTTPException(
            422, "Itinerary days must be numbered 1 through duration_days."
        )
    for day in days:
        if not day.places:
            raise HTTPException(
                422,
                f"Day {day.day_number} needs at least one place. Add the places "
                "visited that day so the route and cab estimate are meaningful.",
            )
        if day.hotel and day.hotel.enabled and not (day.hotel.hotel_name or "").strip():
            raise HTTPException(
                422,
                f"Day {day.day_number}: enter the hotel name or turn the hotel off.",
            )


async def _custom_cab_rule(
    db: AsyncSession,
    *,
    city_id: int,
    cab_category_id: int,
    travel_date: date,
):
    """The first effective cab sheet for a custom plan.

    ROUND_TRIP is the natural default for a multi-day tour. The fallbacks keep
    older city sheets (which may only have OUTSTATION / ONE_WAY rows) usable.
    """
    from app.modules.admin.services import DefaultPricingService

    for trip_type in _CUSTOM_ESTIMATE_TRIP_TYPES:
        rule = await DefaultPricingService.get_effective_rule(
            db,
            city_id,
            cab_category_id,
            trip_type,
            for_date=travel_date,
        )
        if rule:
            return rule
    raise HTTPException(
        422,
        "No cab pricing rule is configured for this city and cab type. Set the "
        "round-trip / outstation rate in Settings → Vehicle Pricing first.",
    )


async def _custom_plan_estimate(
    db: AsyncSession, payload: CustomEstimateIn | CustomPlanIn
) -> tuple[dict[str, Any], dict[str, float], dict[str, Any]]:
    """Validate the plan and compute the minimum operating estimate.

    The estimate is what the plan costs the platform before margin: cab
    (base + billed KM + driver allowance + night/toll), hotels entered by the
    admin, and other/toll charges. It is not the customer selling price; that
    is `quoted_price`, set by the admin after review.
    """
    _validate_custom_days(
        payload.days,
        payload.duration_days,
        getattr(payload, "duration_nights", None),
    )

    category = await db.scalar(
        select(VehicleCategory).where(VehicleCategory.id == payload.cab_category_id)
    )
    if not category:
        raise HTTPException(404, "Cab category not found")

    rule = await _custom_cab_rule(
        db,
        city_id=payload.city_id,
        cab_category_id=payload.cab_category_id,
        travel_date=payload.travel_start_date,
    )

    total_km = _custom_days_total_km(payload.days)
    billed_km = max(total_km, float(rule.get("minimum_km") or 0))
    base_fare = float(rule.get("base_fare") or 0)
    per_km_rate = float(rule.get("per_km_rate") or 0)
    distance_charge = round(per_km_rate * billed_km, 2)

    allowance = float(rule.get("driver_allowance") or 0)
    allowance_type = str(rule.get("driver_allowance_type") or "PER_TRIP")
    if allowance_type == "PER_DAY":
        driver_allowance = round(allowance * payload.duration_days, 2)
    elif allowance_type == "PER_KM":
        driver_allowance = round(allowance * billed_km, 2)
    elif allowance_type == "NONE":
        driver_allowance = 0.0
    else:
        driver_allowance = round(allowance, 2)

    night_charge = float(rule.get("night_charge") or 0)
    night_charge_type = str(rule.get("night_charge_type") or "FIXED")
    if night_charge_type == "PERCENTAGE":
        night_total = round((base_fare + distance_charge) * night_charge / 100.0, 2)
    elif night_charge_type == "PER_KM":
        night_total = round(night_charge * billed_km, 2)
    else:
        night_total = round(night_charge, 2)

    hotel_total = round(
        sum(
            float(day.hotel.cost or 0)
            for day in payload.days
            if day.hotel and day.hotel.enabled
        ),
        2,
    )
    day_other_total = round(sum(float(day.other_cost or 0) for day in payload.days), 2)
    rule_toll = float(rule.get("toll") or 0)
    toll_total = round(rule_toll + float(payload.toll_cost or 0), 2)
    other_total = round(day_other_total + float(payload.other_cost or 0), 2)

    cab_total = round(
        base_fare + distance_charge + driver_allowance + night_total + toll_total,
        2,
    )
    estimated_cost = round(cab_total + hotel_total + other_total, 2)

    breakdown = {
        "total_distance_km": total_km,
        "billed_distance_km": round(billed_km, 2),
        "cab_base_fare": round(base_fare, 2),
        "cab_distance_charge": distance_charge,
        "cab_driver_allowance": driver_allowance,
        "cab_night_charge": night_total,
        "cab_toll": round(rule_toll, 2),
        "toll_cost": round(float(payload.toll_cost or 0), 2),
        "hotel_total": hotel_total,
        "other_total": other_total,
        "cab_total": cab_total,
        "estimated_cost": estimated_cost,
    }

    cab_pricing = {
        "category_id": category.id,
        "category_name": category.category_name,
        "trip_type": rule.get("trip_type"),
        "source": rule.get("source"),
        "base_fare": base_fare,
        "minimum_km": float(rule.get("minimum_km") or 0),
        "per_km_rate": per_km_rate,
        "driver_allowance": allowance,
        "driver_allowance_type": allowance_type,
        "night_charge": night_charge,
        "night_charge_type": night_charge_type,
        "toll": rule_toll,
    }

    plan = {
        "version": 1,
        "days": [day.model_dump() for day in payload.days],
        "total_distance_km": total_km,
        "cab": cab_pricing,
        "toll_cost": round(float(payload.toll_cost or 0), 2),
        "other_cost": round(float(payload.other_cost or 0), 2),
        "cost_breakdown": breakdown,
    }
    return plan, breakdown, cab_pricing


def _custom_package_in(
    payload: CustomPlanIn,
    plan: dict[str, Any],
    breakdown: dict[str, float],
) -> PackageIn:
    """Translate the rich custom plan into the existing PackageIn shape.

    The normal TourItinerary rows are kept informative enough for the existing
    customer PDF: place names, drive distance and hotel name all appear in the
    day's activity list.
    """
    itinerary: list[ItineraryIn] = []
    for day in payload.days:
        activities: list[str] = []
        for place in day.places:
            label = place.name.strip()
            if place.arrival_time:
                label = f"{label} ({place.arrival_time})"
            if place.distance_from_previous_km:
                label = (
                    f"{label} - {place.distance_from_previous_km:g} km"
                    f" ({place.distance_source or 'MANUAL'})"
                )
            activities.append(label)
        if day.hotel and day.hotel.enabled:
            hotel_label = day.hotel.hotel_name or "Hotel"
            if day.hotel.category:
                hotel_label = f"{hotel_label} ({day.hotel.category})"
            if day.hotel.cost:
                hotel_label = f"{hotel_label} - Rs. {day.hotel.cost:,.2f}"
            activities.append(f"Hotel: {hotel_label}")
        if day.other_cost:
            activities.append(f"Other charges: Rs. {day.other_cost:,.2f}")
        itinerary.append(
            ItineraryIn(
                day_number=day.day_number,
                title=day.title,
                description=day.description or day.notes,
                activities=activities,
            )
        )

    media = [
        {
            "media_url": url,
            "caption": "",
            "is_primary": i == 0,
            "display_order": i,
            "media_type": "IMAGE",
        }
        for i, url in enumerate(payload.media)
        if url.strip()
    ]
    price = float(payload.quoted_price or breakdown["estimated_cost"] or 0)
    return PackageIn(
        partner_id=payload.partner_id,
        package_name=payload.package_name,
        package_type="CUSTOM",
        destination=payload.destination,
        city_id=payload.city_id,
        duration_days=payload.duration_days,
        duration_nights=payload.duration_nights,
        minimum_persons=payload.minimum_persons,
        maximum_persons=payload.maximum_persons,
        short_description=payload.short_description
        or f"{payload.duration_days}D/{payload.duration_nights}N custom tour",
        description=payload.description
        or f"Private custom tour plan for {payload.destination}.",
        terms_and_conditions=(
            "Private custom tour prepared for one customer. Not a published "
            "catalog package."
        ),
        itinerary=itinerary,
        inclusions=payload.inclusions,
        exclusions=payload.exclusions,
        pricing=(
            [
                PricingIn(
                    persons_count=1,
                    package_price=Decimal(str(price)).quantize(Decimal("0.01")),
                )
            ]
            if price > 0
            else []
        ),
        media=media,
    )


async def _assert_tour_partner(db: AsyncSession, partner_id: int) -> Partner:
    partner = await db.scalar(
        select(Partner).where(Partner.id == partner_id, Partner.status == "ACTIVE")
    )
    if not partner:
        raise HTTPException(404, "Active partner not found")
    service = await db.scalar(
        select(PartnerService.id).where(
            PartnerService.partner_id == partner_id,
            PartnerService.service_type == "TOUR",
            PartnerService.is_active.is_(True),
        )
    )
    if not service:
        raise HTTPException(
            422,
            "This partner does not have the TOUR service enabled. Enable TOUR "
            "for the partner before assigning a custom tour.",
        )
    return partner


async def _create_custom_booking(
    db: AsyncSession,
    *,
    package: TourPackage,
    payload: CustomBookIn,
) -> dict[str, Any]:
    """Create the master + tour booking for a private custom package.

    The normal partner acceptance gate applies: the selected partner gets the
    request popup and must accept before the tour is confirmed.
    """
    if not package.is_custom or not package.custom_customer_id:
        raise HTTPException(422, "This is not a private custom tour package")
    await _assert_tour_partner(db, payload.partner_id)

    total = Decimal(str(payload.quoted_price)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    package.quoted_price = total
    pricing_row = await db.scalar(
        select(TourPackagePricing)
        .where(TourPackagePricing.package_id == package.id)
        .order_by(TourPackagePricing.persons_count)
        .limit(1)
    )
    if pricing_row:
        pricing_row.package_price = total
    else:
        db.add(
            TourPackagePricing(
                package_id=package.id,
                persons_count=1,
                package_price=total,
            )
        )
    percent = await _commission(db, package)
    commission = (total * percent / Decimal("100")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    payout = total - commission
    end_date = payload.travel_start_date + timedelta(days=package.duration_days - 1)

    plan = package.custom_plan or {}
    hotel_lines: list[str] = []
    for day in plan.get("days", []):
        hotel = day.get("hotel") or {}
        if hotel.get("enabled") and hotel.get("hotel_name"):
            hotel_lines.append(
                f"Day {day.get('day_number')}: {hotel['hotel_name']}"
                + (f" ({hotel.get('category')})" if hotel.get("category") else "")
            )

    master = MasterBooking(
        booking_number=await next_master_booking_number(db),
        customer_id=package.custom_customer_id,
        city_id=package.city_id,
        booking_status="PENDING_PAYMENT",
        payment_status="PENDING",
        total_amount=total,
        journey_start_date=payload.travel_start_date,
        journey_end_date=end_date,
        remarks=payload.special_requests,
    )
    db.add(master)
    await db.flush()
    tour = TourBooking(
        master_booking_id=master.id,
        package_id=package.id,
        booking_number=f"TO-{datetime.now(timezone.utc):%Y%m%d}-{str(master.id).zfill(5)}",
        travel_start_date=payload.travel_start_date,
        travel_end_date=end_date,
        pickup_location=plan.get("pickup_location"),
        persons_count=payload.persons_count,
        total_amount=total,
        payment_status="PENDING",
        platform_commission=commission,
        partner_payout=payout,
        booking_status="PENDING_CONFIRMATION",
        special_requests=payload.special_requests,
        itinerary_snapshot=plan,
        hotel_details="\n".join(hotel_lines) or None,
        other_details=(
            f"Custom plan estimate Rs. {float(package.estimated_cost or 0):,.2f}; "
            f"quoted price Rs. {float(total):,.2f}."
        ),
    )
    db.add(tour)
    await db.flush()
    db.add(
        BookingService(
            master_booking_id=master.id,
            service_type="TOUR",
            service_reference_id=tour.id,
            service_status=tour.booking_status,
            service_amount=total,
        )
    )
    for participant in payload.participants:
        db.add(TourParticipant(tour_booking_id=tour.id, **participant.model_dump()))
    await db.flush()

    try:
        from app.modules.notification.services.booking_notifications import (
            partner_tour_booking_requested,
        )

        await partner_tour_booking_requested(
            db,
            partner_id=package.partner_id,
            master_booking_id=master.id,
            tour_booking_id=tour.id,
            tour_booking_number=tour.booking_number,
            package_name=package.package_name or "",
            travel_start_date=payload.travel_start_date.isoformat(),
            persons_count=payload.persons_count,
            total_amount=float(total),
        )
    except Exception:  # pragma: no cover - notifications must never block money
        pass

    return {
        "tour_booking_id": tour.id,
        "master_booking_id": master.id,
        "booking_number": tour.booking_number,
        "master_booking_number": master.booking_number,
        "total_amount": float(total),
        "platform_commission": float(commission),
        "partner_payout": float(payout),
        "booking_status": tour.booking_status,
    }


async def _list_packages(
    db: AsyncSession,
    *,
    statuses: Optional[list[str]] = None,
    partner_id: Optional[int] = None,
    search: Optional[str] = None,
    city_id: Optional[int] = None,
    state_id: Optional[int] = None,
    include_private: bool = True,
) -> list[dict[str, Any]]:
    stmt = select(TourPackage).order_by(desc(TourPackage.created_at))
    if statuses:
        stmt = stmt.where(TourPackage.status.in_(statuses))
    if not include_private:
        # A custom plan must never leak into the public catalog, even if an
        # operator accidentally moves its status to ACTIVE.
        stmt = stmt.where(TourPackage.is_custom.is_(False))
    if partner_id is not None:
        stmt = stmt.where(TourPackage.partner_id == partner_id)
    if city_id is not None:
        stmt = stmt.where(TourPackage.city_id == city_id)
    if state_id is not None:
        # Packages are keyed to a city, so a state filter has to walk through
        # cities — tour_packages has no state_id column.
        stmt = stmt.where(
            TourPackage.city_id.in_(select(City.id).where(City.state_id == state_id))
        )
    if search:
        term = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                TourPackage.package_name.ilike(term),
                TourPackage.destination.ilike(term),
                TourPackage.package_code.ilike(term),
            )
        )
    rows = (await db.scalars(stmt)).all()
    return [
        await _package_payload(db, row, include_private=include_private) for row in rows
    ]


admin_router = APIRouter()
partner_router = APIRouter()
public_router = APIRouter()
care_router = APIRouter()


@admin_router.get("/packages")
async def admin_packages(
    status_filter: Optional[str] = Query(None, alias="status"),
    partner_id: Optional[int] = None,
    search: Optional[str] = None,
    city_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    return await _list_packages(
        db,
        statuses=[status_filter] if status_filter else None,
        partner_id=partner_id,
        search=search,
        city_id=city_id,
    )


@admin_router.post("/packages", status_code=status.HTTP_201_CREATED)
async def admin_create_package(
    payload: PackageIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    if not payload.partner_id:
        raise HTTPException(422, "Select a partner before creating a tour package")
    partner = await db.scalar(select(Partner).where(Partner.id == payload.partner_id))
    if not partner:
        raise HTTPException(404, "Partner not found")
    # Admin-created packages may skip the partner-approval step and go live
    # immediately when the operator trusts the content. The default is to land
    # in DRAFT for admin review/edit before activation. Callers can override
    # by passing status in payload through PATCH later, or by using the
    # dedicated status endpoint after creation.
    tour_service = await db.scalar(
        select(PartnerService.id).where(
            PartnerService.partner_id == payload.partner_id,
            PartnerService.service_type == "TOUR",
            PartnerService.is_active.is_(True),
        )
    )
    if tour_service is None:
        raise HTTPException(
            422, "Enable the TOUR service for this partner before adding a package"
        )
    # Admin-created packages default to ACTIVE — they have been authored by
    # the operator team and should appear on the public catalog immediately.
    package = await _save_package(
        db, payload, user, partner_id=payload.partner_id, status_value="ACTIVE"
    )
    return await _package_payload(db, package)


# ── Custom plan discovery helpers ────────────────────────────────────────────


@admin_router.get("/custom-plans/partners")
async def custom_plan_partners(
    city_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    """Active partners with the TOUR service, for the custom-plan review step."""
    stmt = (
        select(Partner, PartnerService, City)
        .outerjoin(
            PartnerService,
            and_(
                PartnerService.partner_id == Partner.id,
                PartnerService.service_type == "TOUR",
                PartnerService.is_active.is_(True),
            ),
        )
        .outerjoin(City, City.id == Partner.city_id)
        .where(Partner.status == "ACTIVE")
        .order_by(Partner.business_name)
    )
    if city_id is not None:
        stmt = stmt.where(Partner.city_id == city_id)
    rows = (await db.execute(stmt)).all()
    return [
        {
            "id": partner.id,
            "business_name": partner.business_name,
            "owner_name": partner.owner_name,
            "mobile": partner.mobile,
            "city_id": partner.city_id,
            "city_name": city.name if city else None,
            "has_tour_service": service is not None,
        }
        for partner, service, city in rows
    ]


@admin_router.get("/custom-plans/cab-options")
async def custom_cab_options(
    city_id: int,
    travel_date: Optional[date] = None,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    """Cab categories + the effective sheet the custom estimator will use."""
    categories = (
        await db.scalars(
            select(VehicleCategory)
            .where(VehicleCategory.is_active.is_(True))
            .order_by(VehicleCategory.display_order, VehicleCategory.category_name)
        )
    ).all()
    on_day = travel_date or date.today()
    result: list[dict[str, Any]] = []
    for category in categories:
        try:
            rule = await _custom_cab_rule(
                db,
                city_id=city_id,
                cab_category_id=category.id,
                travel_date=on_day,
            )
        except HTTPException:
            continue
        result.append(
            {
                "id": category.id,
                "category_name": category.category_name,
                "seating_capacity": category.seating_capacity,
                "luggage_capacity": category.luggage_capacity,
                "trip_type": rule.get("trip_type"),
                "source": rule.get("source"),
                "base_fare": float(rule.get("base_fare") or 0),
                "minimum_km": float(rule.get("minimum_km") or 0),
                "per_km_rate": float(rule.get("per_km_rate") or 0),
                "driver_allowance": float(rule.get("driver_allowance") or 0),
                "driver_allowance_type": rule.get("driver_allowance_type"),
                "night_charge": float(rule.get("night_charge") or 0),
                "night_charge_type": rule.get("night_charge_type"),
                "toll": float(rule.get("toll") or 0),
            }
        )
    return result


@admin_router.post("/custom-plans/route-distance")
async def custom_plan_route_distance(
    payload: CustomRouteDistanceIn,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    """Google driving distance for one itinerary leg (admin-only helper)."""
    from app.modules.admin.cab_route_distance import resolve_route_distance

    km, source = await resolve_route_distance(
        db,
        payload.origin,
        payload.destination,
        origin_hint=payload.origin_hint,
        destination_hint=payload.destination_hint,
    )
    return {"distance_km": float(km), "source": source}


@admin_router.post("/custom-plans/estimate")
async def custom_plan_estimate(
    payload: CustomEstimateIn,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    plan, breakdown, cab = await _custom_plan_estimate(db, payload)
    return {"plan": plan, "breakdown": breakdown, "cab": cab}


@admin_router.post("/custom-plans", status_code=status.HTTP_201_CREATED)
async def admin_create_custom_plan(
    payload: CustomPlanIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    """Create a private tour plan for one customer, optionally booking it now.

    The package is saved with status CUSTOM, so the public catalog never shows
    it. The selected partner receives the normal tour accept request as soon as
    the booking is created.
    """
    customer = await db.scalar(
        select(Customer).where(Customer.id == payload.customer_id)
    )
    if not customer:
        raise HTTPException(404, "Customer not found")
    city = await db.scalar(select(City.id).where(City.id == payload.city_id))
    if city is None:
        raise HTTPException(404, "City not found")
    if payload.maximum_persons and payload.maximum_persons < payload.minimum_persons:
        raise HTTPException(
            422, "Maximum persons cannot be lower than minimum persons."
        )
    if not (
        payload.minimum_persons
        <= payload.persons_count
        <= (payload.maximum_persons or 10**9)
    ):
        raise HTTPException(
            422,
            f"Traveller count must be between {payload.minimum_persons} and "
            f"{payload.maximum_persons or 'unlimited'}.",
        )
    await _assert_tour_partner(db, payload.partner_id)
    plan, breakdown, _ = await _custom_plan_estimate(db, payload)

    if payload.book_now and not payload.quoted_price:
        raise HTTPException(
            422,
            "Set the final quoted price before creating the booking.",
        )

    package_in = _custom_package_in(payload, plan, breakdown)
    package = await _save_package(
        db,
        package_in,
        user,
        partner_id=payload.partner_id,
        status_value="CUSTOM",
    )
    package.is_custom = True
    package.custom_customer_id = payload.customer_id
    plan["package_name"] = payload.package_name
    plan["destination"] = payload.destination
    plan["pickup_location"] = payload.pickup_location
    package.custom_plan = plan
    package.estimated_cost = Decimal(str(breakdown["estimated_cost"])).quantize(
        Decimal("0.01")
    )
    package.quoted_price = (
        Decimal(str(payload.quoted_price)).quantize(Decimal("0.01"))
        if payload.quoted_price
        else None
    )
    await db.flush()

    booking = None
    if payload.book_now:
        booking = await _create_custom_booking(
            db,
            package=package,
            payload=CustomBookIn(
                partner_id=payload.partner_id,
                quoted_price=payload.quoted_price,
                travel_start_date=payload.travel_start_date,
                persons_count=payload.persons_count,
                special_requests=payload.special_requests,
                participants=payload.participants,
            ),
        )

    return {
        "package": await _package_payload(db, package),
        "estimate": breakdown,
        "booking": booking,
    }


@admin_router.post("/custom-plans/{package_id}/book")
async def admin_book_custom_plan(
    package_id: int,
    payload: CustomBookIn,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    """Turn an already-saved custom plan into a partner-acceptance booking."""
    package = await db.scalar(
        select(TourPackage).where(
            TourPackage.id == package_id, TourPackage.is_custom.is_(True)
        )
    )
    if not package:
        raise HTTPException(404, "Custom tour plan not found")
    await _assert_tour_partner(db, payload.partner_id)
    if package.partner_id != payload.partner_id:
        package.partner_id = payload.partner_id
    booking = await _create_custom_booking(db, package=package, payload=payload)
    return {"package": await _package_payload(db, package), "booking": booking}


@admin_router.post("/partners/{partner_id}/enable-tour-service")
async def enable_tour_service(
    partner_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    """Grant a partner the TOUR service without leaving the tour wizard.

    Mirrors the hotel flow's enable-hotel-service: additive on purpose, since
    the partner-services PATCH is replace-set semantics and reusing it here
    would silently drop the partner's CAB/HOTEL grants. Doc Ref: BRD Part 5.
    """
    from sqlalchemy import text as _text

    partner = await db.scalar(
        select(Partner).where(
            Partner.id == partner_id,
            Partner.status == "ACTIVE",
        )
    )
    if not partner:
        raise HTTPException(404, "Active partner not found")
    await db.execute(
        _text(
            "INSERT INTO partner_services (partner_id, service_type, is_active, "
            "                              created_at) "
            "VALUES (:pid, 'TOUR', TRUE, NOW()) "
            "ON CONFLICT (partner_id, service_type) DO UPDATE SET is_active = TRUE"
        ),
        {"pid": partner_id},
    )
    await db.execute(
        _text(
            "INSERT INTO partner_verification_logs (partner_id, action, remarks, "
            "                                       created_at) "
            "VALUES (:pid, 'ADMIN_SERVICES_UPDATED', :remarks, NOW())"
        ),
        {
            "pid": partner_id,
            "remarks": "TOUR service enabled from the tour package editor",
        },
    )
    return {
        "success": True,
        "message": "TOUR service enabled for this partner",
        "data": {"partner_id": partner_id},
    }


@admin_router.get("/packages/{package_id}")
async def admin_package(
    package_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    return await _package_payload(db, await _find_package(db, package_id))


@admin_router.patch("/packages/{package_id}")
async def admin_update_package(
    package_id: int,
    payload: PackageUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    package = await _find_package(db, package_id)
    values = payload.model_dump(
        exclude_unset=True,
        exclude={"itinerary", "inclusions", "exclusions", "pricing", "media"},
    )
    for key, value in values.items():
        setattr(package, key, value)
    # Slug NEVER auto-regenerates on rename — that silently breaks published
    # URLs/SEO. It changes only when explicitly provided (validated unique).
    if "slug" in values and values["slug"]:
        await _ensure_slug_unique(db, values["slug"], package.id)
    if any(
        x is not None
        for x in (
            payload.itinerary,
            payload.inclusions,
            payload.exclusions,
            payload.pricing,
            payload.media,
        )
    ):
        source = PackageIn.model_validate(
            {
                **{
                    k: getattr(package, k)
                    for k in (
                        "package_name",
                        "package_type",
                        "destination",
                        "city_id",
                        "duration_days",
                        "duration_nights",
                        "minimum_persons",
                        "maximum_persons",
                        "short_description",
                        "description",
                        "terms_and_conditions",
                    )
                },
                **payload.model_dump(exclude_unset=True),
            }
        )
        await _replace_children(db, package.id, source)
    return await _package_payload(db, package)


@admin_router.post("/packages/{package_id}/status")
async def admin_package_status(
    package_id: int,
    payload: StatusIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    package = await _find_package(db, package_id)
    desired = payload.status.upper()
    if desired not in {
        "DRAFT",
        "PENDING_APPROVAL",
        "APPROVED",
        "ACTIVE",
        "INACTIVE",
        "SUSPENDED",
        "REJECTED",
        "CUSTOM",
    }:
        raise HTTPException(422, "Unsupported tour package status")
    if package.is_custom and desired in {"PENDING_APPROVAL", "APPROVED", "ACTIVE"}:
        raise HTTPException(
            422,
            "Custom tour plans are private to one customer and cannot be "
            "published on the website.",
        )
    if desired == "CUSTOM" and not package.is_custom:
        raise HTTPException(
            422, "A CUSTOM package must be created through the custom plan flow."
        )
    if desired == "APPROVED":
        package.approved_at = datetime.now(timezone.utc)
        package.approved_by = _actor_uuid(user)
    if desired == "ACTIVE":
        package.activated_at = datetime.now(timezone.utc)
    package.status = desired
    package.rejection_reason = (
        payload.rejection_reason if desired in {"REJECTED", "DRAFT"} else None
    )
    return await _package_payload(db, package)


@admin_router.get("/bookings")
async def admin_tour_bookings(
    status_filter: Optional[str] = Query(None, alias="status"),
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    stmt = (
        select(TourBooking, TourPackage, MasterBooking, Customer)
        .join(TourPackage, TourPackage.id == TourBooking.package_id)
        .join(MasterBooking, MasterBooking.id == TourBooking.master_booking_id)
        .join(Customer, Customer.id == MasterBooking.customer_id)
        .order_by(desc(TourBooking.created_at))
    )
    if status_filter:
        stmt = stmt.where(TourBooking.booking_status == status_filter)
    rows = (await db.execute(stmt)).all()
    return [
        {
            "id": b.id,
            "booking_number": b.booking_number,
            "package_id": p.id,
            "package_name": p.package_name,
            "customer_id": c.id,
            "customer_name": " ".join(filter(None, [c.first_name, c.last_name])),
            "travel_start_date": b.travel_start_date,
            "travel_end_date": b.travel_end_date,
            "persons_count": b.persons_count,
            "total_amount": float(b.total_amount),
            "platform_commission": float(b.platform_commission),
            "partner_payout": float(b.partner_payout),
            "payment_status": b.payment_status,
            "booking_status": b.booking_status,
            "created_at": b.created_at,
        }
        for b, p, _, c in rows
    ]


@admin_router.post("/bookings/{booking_id}/status")
async def admin_booking_status(
    booking_id: int,
    payload: StatusIn,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    booking = await db.scalar(select(TourBooking).where(TourBooking.id == booking_id))
    if not booking:
        raise HTTPException(404, "Tour booking not found")
    desired = payload.status.upper()
    if desired not in {
        "PENDING_CONFIRMATION",
        "CONFIRMED",
        "IN_PROGRESS",
        "COMPLETED",
        "CANCELLED",
        "SETTLEMENT_PENDING",
        "SETTLED",
    }:
        raise HTTPException(422, "Unsupported tour booking status")
    if desired in {"IN_PROGRESS", "COMPLETED"}:
        raise HTTPException(
            409,
            "The assigned driver starts and closes this tour in the WayTero "
            "driver app. Admin can invoice and settle after closure.",
        )
    booking.booking_status = desired
    return {"id": booking.id, "booking_status": booking.booking_status}


@admin_router.get("/bookings/{booking_id}")
async def admin_booking_detail(
    booking_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    """Return the full tour booking (with master, customer, participants,
    package) so the admin booking-detail page can render every section
    without follow-up calls. Mirrors the hotel booking detail shape."""
    row = (
        await db.execute(
            select(TourBooking, TourPackage, MasterBooking, Customer, User)
            .join(TourPackage, TourPackage.id == TourBooking.package_id)
            .join(MasterBooking, MasterBooking.id == TourBooking.master_booking_id)
            .join(Customer, Customer.id == MasterBooking.customer_id)
            .join(User, User.id == Customer.user_id)
            .where(TourBooking.id == booking_id)
        )
    ).one_or_none()
    if not row:
        raise HTTPException(404, "Tour booking not found")
    tour, package, master, customer, user_row = row
    participants = (
        await db.scalars(
            select(TourParticipant)
            .where(TourParticipant.tour_booking_id == tour.id)
            .order_by(TourParticipant.id)
        )
    ).all()
    offer_snap, coupon_snap = await _tour_offer_coupon_snapshot(db, tour)
    return {
        "id": tour.id,
        "uuid": str(tour.uuid),
        "booking_number": tour.booking_number,
        "master_booking_id": master.id,
        "master_booking_number": master.booking_number,
        "package": {
            "id": package.id,
            "package_code": package.package_code,
            "package_name": package.package_name,
            "destination": package.destination,
            "duration_days": package.duration_days,
            "duration_nights": package.duration_nights,
            "minimum_persons": package.minimum_persons,
            "maximum_persons": package.maximum_persons,
            "slug": package.slug,
        },
        "customer": {
            "id": customer.id,
            "name": " ".join(filter(None, [customer.first_name, customer.last_name])),
            "mobile": user_row.mobile_number,
            "email": user_row.email,
        },
        "customer_id": customer.id,
        "customer_name": " ".join(
            filter(None, [customer.first_name, customer.last_name])
        ),
        "customer_mobile": user_row.mobile_number,
        "customer_email": user_row.email,
        "travel_start_date": tour.travel_start_date,
        "travel_end_date": tour.travel_end_date,
        "persons_count": tour.persons_count,
        "total_amount": float(tour.total_amount),
        "coupon_code": tour.coupon_code,
        "coupon_discount": float(tour.coupon_discount or 0),
        "offer": offer_snap,
        "coupon": coupon_snap,
        "payable_amount": float(tour.payable_amount),
        "platform_commission": float(tour.platform_commission),
        "partner_payout": float(tour.partner_payout),
        "payment_status": tour.payment_status,
        "booking_status": tour.booking_status,
        "special_requests": tour.special_requests,
        "participants": [
            {
                "id": p.id,
                "participant_name": p.participant_name,
                "mobile": p.mobile,
                "age": p.age,
                "gender": p.gender,
            }
            for p in participants
        ],
        "created_at": tour.created_at,
        "updated_at": tour.updated_at,
    }


# ════════════════════════════════════════════════════════════════
# TOUR BOOKING MANAGEMENT (admin) — mirrors the cab/hotel manage flow.
# Advance collection, vehicle/driver assignment, trip edits, additional
# charges, invoice PDF and settlement. Doc Ref: BRD Part 5 §6, Part 3 §45.
# ════════════════════════════════════════════════════════════════


@admin_router.get("/bookings/{booking_id}/manage")
async def admin_tour_booking_manage(
    booking_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    from app.modules.tour.services import get_manage_payload

    return await get_manage_payload(db, booking_id, include_fleet=True)


@admin_router.post("/bookings/{booking_id}/advance")
async def admin_tour_advance_collect(
    booking_id: int,
    payload: TourAdvanceIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    from app.modules.tour.services import collect_advance

    result = await collect_advance(
        db,
        tour_booking_id=booking_id,
        amount=payload.amount,
        payment_mode=payload.payment_mode,
        received_by=payload.received_by,
        user_id=user["sub"],
        source_role="ADMIN",
        reference_number=payload.reference_number,
        notes=payload.notes,
    )
    return {
        "success": True,
        "message": f"Advance of ₹{result['amount']:,.2f} recorded. Receipt {result['receipt_number']}.",
        "data": result,
    }


@admin_router.post("/bookings/{booking_id}/advance/{advance_id}/void")
async def admin_tour_advance_void(
    booking_id: int,
    advance_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    from app.modules.tour.services import void_advance

    reason = (payload.get("reason") or "").strip()
    if len(reason) < 3:
        raise HTTPException(
            422, "A reason (min 3 chars) is required to void an advance"
        )
    result = await void_advance(
        db,
        tour_booking_id=booking_id,
        advance_id=advance_id,
        user_id=user["sub"],
        reason=reason,
    )
    return {
        "success": True,
        "message": f"Advance {result['receipt_number']} voided.",
        "data": result,
    }


@admin_router.get("/bookings/{booking_id}/advance/{advance_id}/receipt")
async def admin_tour_advance_receipt(
    booking_id: int,
    advance_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    from app.modules.tour.services import build_advance_receipt

    doc = await build_advance_receipt(
        db, tour_booking_id=booking_id, advance_id=advance_id
    )
    return Response(
        content=doc["pdf"],
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{doc["filename"]}"'},
    )


@admin_router.post("/bookings/{booking_id}/vehicle")
async def admin_tour_assign_vehicle(
    booking_id: int,
    payload: TourVehicleAssignIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    from app.modules.tour.services import assign_vehicle_driver

    result = await assign_vehicle_driver(
        db,
        tour_booking_id=booking_id,
        vehicle_id=payload.vehicle_id,
        driver_id=payload.driver_id,
        user_id=user["sub"],
    )
    return {"success": True, "message": "Vehicle & driver assigned.", "data": result}


@admin_router.patch("/bookings/{booking_id}")
async def admin_tour_booking_update(
    booking_id: int,
    payload: TourTripUpdateIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    from app.modules.tour.services import update_trip

    values = payload.model_dump(exclude_unset=True)
    result = await update_trip(
        db, tour_booking_id=booking_id, user_id=user["sub"], **values
    )
    return {"success": True, "message": "Booking updated.", "data": result}


@admin_router.post("/bookings/{booking_id}/charges")
async def admin_tour_add_charge(
    booking_id: int,
    payload: TourChargeIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    from app.modules.tour.services import add_charge

    result = await add_charge(
        db,
        tour_booking_id=booking_id,
        label=payload.label,
        amount=payload.amount,
        reason=payload.reason,
        user_id=user["sub"],
        role="ADMIN",
    )
    return {"success": True, "message": "Additional charge added.", "data": result}


@admin_router.get("/bookings/{booking_id}/invoice")
async def admin_tour_invoice(
    booking_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    from app.modules.tour.services import build_invoice

    doc = await build_invoice(db, tour_booking_id=booking_id)
    return Response(
        content=doc["pdf"],
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{doc["filename"]}"'},
    )


@admin_router.get("/bookings/{booking_id}/itinerary")
async def admin_tour_itinerary(
    booking_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    from app.modules.tour.services import build_itinerary

    doc = await build_itinerary(db, tour_booking_id=booking_id)
    return Response(
        content=doc["pdf"],
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{doc["filename"]}"'},
    )


@admin_router.post("/bookings/{booking_id}/settle")
async def admin_tour_settle(
    booking_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    from app.modules.tour.services import settle_booking

    result = await settle_booking(db, tour_booking_id=booking_id, user_id=user["sub"])
    return {"success": True, "message": "Booking settled with partner.", "data": result}


@admin_router.get("/stats")
async def admin_tour_stats(
    db: AsyncSession = Depends(get_db), _: dict = Depends(require_roles(*ADMIN_ROLES))
):
    """KPI numbers for the tour console header cards."""
    from datetime import date as _date

    today = _date.today()
    first_of_month = today.replace(day=1)
    counts_rows = (
        await db.execute(
            select(TourPackage.status, func.count(TourPackage.id)).group_by(
                TourPackage.status
            )
        )
    ).all()
    counts = {row[0]: int(row[1]) for row in counts_rows}
    total_bookings = await db.scalar(select(func.count(TourBooking.id))) or 0
    today_bookings = (
        await db.scalar(
            select(func.count(TourBooking.id)).where(
                func.date(TourBooking.created_at) == today
            )
        )
        or 0
    )
    revenue_today = (
        await db.scalar(
            select(func.coalesce(func.sum(TourBooking.total_amount), 0)).where(
                func.date(TourBooking.created_at) == today
            )
        )
    ) or 0
    revenue_mtd = (
        await db.scalar(
            select(func.coalesce(func.sum(TourBooking.total_amount), 0)).where(
                func.date(TourBooking.created_at) >= first_of_month
            )
        )
    ) or 0
    return {
        "active": counts.get("ACTIVE", 0),
        "pending_review": counts.get("PENDING_APPROVAL", 0),
        "draft": counts.get("DRAFT", 0),
        "rejected": counts.get("REJECTED", 0),
        "suspended": counts.get("SUSPENDED", 0),
        "inactive": counts.get("INACTIVE", 0),
        "total_packages": sum(counts.values()),
        "total_bookings": int(total_bookings),
        "today_bookings": int(today_bookings),
        "revenue_today": float(revenue_today),
        "revenue_mtd": float(revenue_mtd),
    }


@partner_router.get("/packages")
async def partner_packages(
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    partner_id = await _partner_id(db, user)
    if partner_id is None:
        return []
    return await _list_packages(db, partner_id=partner_id)


@partner_router.get("/cities")
async def partner_tour_cities(
    db: AsyncSession = Depends(get_db), _: dict = Depends(require_roles(*PARTNER_ROLES))
):
    rows = (
        await db.execute(
            select(City.id, City.name)
            .where(City.is_active.is_(True))
            .order_by(City.name)
        )
    ).all()
    return [{"id": row.id, "name": row.name} for row in rows]


@partner_router.post("/packages", status_code=status.HTTP_201_CREATED)
async def partner_create_package(
    payload: PackageIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    partner_id = await _partner_id(db, user)
    if partner_id is None:
        raise HTTPException(403, "Partner profile not found")
    service = await db.scalar(
        select(PartnerService.id).where(
            PartnerService.partner_id == partner_id,
            PartnerService.service_type == "TOUR",
            PartnerService.is_active.is_(True),
        )
    )
    if service is None:
        raise HTTPException(403, "Tour packages are not enabled for this partner")
    package = await _save_package(
        db, payload, user, partner_id=partner_id, status_value="DRAFT"
    )
    return await _package_payload(db, package)


@partner_router.get("/packages/{package_id}")
async def partner_package(
    package_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    return await _package_payload(
        db,
        await _find_package(db, package_id, own_partner_id=await _partner_id(db, user)),
    )


class PartnerTourPolicyIn(BaseModel):
    """Per-package cancellation ladder (BRD Part 5 §119). Absent fields keep
    the current stored values; all fields absent keeps defaults/global."""

    cancellation_free_days: Optional[int] = Field(None, ge=0, le=3650)
    cancellation_tier_1_days: Optional[int] = Field(None, ge=0, le=3650)
    refund_percent_tier_1: Optional[float] = Field(None, ge=0, le=100)
    cancellation_tier_2_days: Optional[int] = Field(None, ge=0, le=3650)
    refund_percent_tier_2: Optional[float] = Field(None, ge=0, le=100)
    refund_percent_tier_3: Optional[float] = Field(None, ge=0, le=100)
    refund_percent_last_minute: Optional[float] = Field(None, ge=0, le=100)
    cancellation_policy_text: Optional[str] = Field(None, max_length=5000)


@partner_router.get("/packages/{package_id}/cancellation-policy")
async def partner_tour_package_policy(
    package_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    """Read my package's cancellation ladder. No row yet → return the
    BRD §119 defaults so the UI can prefill, plus a flag that the global
    ladder is currently in effect."""
    package = await _find_package(
        db, package_id, own_partner_id=await _partner_id(db, user)
    )
    row = (
        (
            await db.execute(
                text(
                    """
                SELECT id, tour_package_id, cancellation_free_days,
                       cancellation_tier_1_days, refund_percent_tier_1,
                       cancellation_tier_2_days, refund_percent_tier_2,
                       refund_percent_tier_3, refund_percent_last_minute,
                       cancellation_policy_text, updated_at
                FROM tour_package_policies WHERE tour_package_id = :id
                """
                ),
                {"id": package.id},
            )
        )
        .mappings()
        .first()
    )
    if row:
        return {**dict(row), "has_policy": True}
    return {
        "id": None,
        "tour_package_id": package.id,
        "cancellation_free_days": 30,
        "cancellation_tier_1_days": 15,
        "refund_percent_tier_1": 100.0,
        "cancellation_tier_2_days": 7,
        "refund_percent_tier_2": 75.0,
        "refund_percent_tier_3": 50.0,
        "refund_percent_last_minute": 0.0,
        "cancellation_policy_text": None,
        "updated_at": None,
        "has_policy": False,
    }


@partner_router.put("/packages/{package_id}/cancellation-policy")
async def partner_update_tour_package_policy(
    package_id: int,
    payload: PartnerTourPolicyIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    """Upsert my package's cancellation ladder. The policy engine reads this
    row before the global ladder, so this is the per-package override."""
    package = await _find_package(
        db, package_id, own_partner_id=await _partner_id(db, user)
    )
    vals = payload.model_dump(exclude_none=True)
    if not vals:
        return {
            "success": True,
            "message": "No fields to update.",
            "tour_package_id": package.id,
        }
    existing = (
        await db.execute(
            text("SELECT id FROM tour_package_policies WHERE tour_package_id = :id"),
            {"id": package.id},
        )
    ).first()
    if existing is None:
        defaults = {
            "cancellation_free_days": 30,
            "cancellation_tier_1_days": 15,
            "refund_percent_tier_1": 100.0,
            "cancellation_tier_2_days": 7,
            "refund_percent_tier_2": 75.0,
            "refund_percent_tier_3": 50.0,
            "refund_percent_last_minute": 0.0,
        }
        merged = {**defaults, **vals}
        await db.execute(
            text(
                """
                INSERT INTO tour_package_policies
                    (tour_package_id, cancellation_free_days, cancellation_tier_1_days,
                     refund_percent_tier_1, cancellation_tier_2_days, refund_percent_tier_2,
                     refund_percent_tier_3, refund_percent_last_minute,
                     cancellation_policy_text, created_at, updated_at)
                VALUES (:pid, :fd, :t1d, :t1p, :t2d, :t2p, :t3p, :lm, :txt, NOW(), NOW())
                """
            ),
            {
                "pid": package.id,
                "fd": merged["cancellation_free_days"],
                "t1d": merged["cancellation_tier_1_days"],
                "t1p": merged["refund_percent_tier_1"],
                "t2d": merged["cancellation_tier_2_days"],
                "t2p": merged["refund_percent_tier_2"],
                "t3p": merged["refund_percent_tier_3"],
                "lm": merged["refund_percent_last_minute"],
                "txt": vals.get("cancellation_policy_text"),
            },
        )
    else:
        set_clause = ", ".join(f"{k} = :{k}" for k in vals)
        await db.execute(
            text(
                f"UPDATE tour_package_policies SET {set_clause}, updated_at = NOW() "
                "WHERE tour_package_id = :pid"
            ),
            {**vals, "pid": package.id},
        )
    await db.commit()
    return {
        "success": True,
        "message": "Tour package cancellation policy saved.",
        "tour_package_id": package.id,
    }


@partner_router.patch("/packages/{package_id}")
async def partner_update_package(
    package_id: int,
    payload: PackageUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    package = await _find_package(
        db, package_id, own_partner_id=await _partner_id(db, user)
    )
    if package.is_custom:
        raise HTTPException(409, "Custom tour plans are managed by the admin team.")
    if package.status in {"ACTIVE", "SUSPENDED"}:
        raise HTTPException(409, "Active packages must be edited by admin")
    values = payload.model_dump(
        exclude_unset=True,
        exclude={"itinerary", "inclusions", "exclusions", "pricing", "media"},
    )
    for key, value in values.items():
        setattr(package, key, value)
    # Slug NEVER auto-regenerates on rename — that silently breaks published
    # URLs/SEO. It changes only when explicitly provided (validated unique).
    if "slug" in values and values["slug"]:
        await _ensure_slug_unique(db, values["slug"], package.id)
    if any(
        x is not None
        for x in (
            payload.itinerary,
            payload.inclusions,
            payload.exclusions,
            payload.pricing,
            payload.media,
        )
    ):
        source = PackageIn.model_validate(
            {
                **{
                    k: getattr(package, k)
                    for k in (
                        "package_name",
                        "package_type",
                        "destination",
                        "city_id",
                        "duration_days",
                        "duration_nights",
                        "minimum_persons",
                        "maximum_persons",
                        "short_description",
                        "description",
                        "terms_and_conditions",
                    )
                },
                **payload.model_dump(exclude_unset=True),
            }
        )
        await _replace_children(db, package.id, source)
    return await _package_payload(db, package)


@partner_router.post("/packages/{package_id}/submit")
async def partner_submit_package(
    package_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    package = await _find_package(
        db, package_id, own_partner_id=await _partner_id(db, user)
    )
    if package.is_custom:
        raise HTTPException(409, "Custom tour plans are managed by the admin team.")
    # Validation before submit: must have at least one pricing slab and
    # itinerary day so the admin can review a real product.
    pricing_count = (
        await db.scalar(
            select(func.count(TourPackagePricing.id)).where(
                TourPackagePricing.package_id == package.id
            )
        )
        or 0
    )
    itinerary_count = (
        await db.scalar(
            select(func.count(TourItinerary.id)).where(
                TourItinerary.package_id == package.id
            )
        )
        or 0
    )
    if pricing_count == 0:
        raise HTTPException(
            422, "Add at least one pricing slab before submitting for review"
        )
    if itinerary_count == 0:
        raise HTTPException(
            422, "Add a day-by-day itinerary before submitting for review"
        )
    package.status = "PENDING_APPROVAL"
    package.submitted_at = datetime.now(timezone.utc)
    package.rejection_reason = None
    return await _package_payload(db, package)


# Partner-managed tour booking workflow:
#   PENDING_CONFIRMATION → (partner accepts) → CONFIRMED
#   CONFIRMED            → (assigned driver starts in driver app) → IN_PROGRESS
#   IN_PROGRESS          → (driver closes in driver app) → COMPLETED
#   PENDING_CONFIRMATION | CONFIRMED → (partner cancels) → CANCELLED
#
# Start/Complete are deliberately NOT partner transitions. The assigned
# driver owns execution and payment collection; settlement stays with admin.
TOUR_PARTNER_TRANSITIONS: dict[str, set[str]] = {
    "PENDING_CONFIRMATION": {"CONFIRMED", "CANCELLED"},
    "CONFIRMED": {"CANCELLED"},
    "IN_PROGRESS": set(),
    "COMPLETED": set(),
    "CANCELLED": set(),
}

_TOUR_STATUS_EVENTS = {
    "CONFIRMED": ("BOOKING_ACCEPTED", "accepted"),
    "IN_PROGRESS": ("TOUR_STARTED", "marked as in progress"),
    "COMPLETED": ("TOUR_COMPLETED", "completed"),
    "CANCELLED": ("TOUR_CANCELLED", "cancelled"),
}


@partner_router.get("/bookings")
async def partner_tour_bookings(
    package_id: Optional[int] = None,
    status: Optional[str] = Query(None, description="Filter by booking_status"),
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    """Partner's tour bookings across all their packages, with status
    filter, search and pagination. Powers the Bookings → Tours tab."""
    partner_id = await _partner_id(db, user)
    if partner_id is None:
        return {"items": [], "total": 0, "page": 1, "pages": 1}
    stmt = (
        select(TourBooking, TourPackage, MasterBooking, Customer, User)
        .join(TourPackage, TourPackage.id == TourBooking.package_id)
        .join(MasterBooking, MasterBooking.id == TourBooking.master_booking_id)
        .join(Customer, Customer.id == MasterBooking.customer_id)
        .join(User, User.id == Customer.user_id)
        .where(TourPackage.partner_id == partner_id)
        .order_by(desc(TourBooking.created_at))
    )
    if package_id is not None:
        stmt = stmt.where(TourBooking.package_id == package_id)
    if status:
        stmt = stmt.where(TourBooking.booking_status == status.upper())
    if search and search.strip():
        term = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                TourBooking.booking_number.ilike(term),
                TourPackage.package_name.ilike(term),
                MasterBooking.booking_number.ilike(term),
                (Customer.first_name + " " + Customer.last_name).ilike(term),
            )
        )
    total = (await db.scalar(select(func.count()).select_from(stmt.subquery()))) or 0
    rows = (
        await db.execute(stmt.offset((page - 1) * page_size).limit(page_size))
    ).all()
    items = [
        {
            "id": b.id,
            "booking_number": b.booking_number,
            "master_booking_id": master.id,
            "master_booking_number": master.booking_number,
            "package_id": p.id,
            "package_name": p.package_name,
            "destination": p.destination,
            "customer_id": c.id,
            "customer_name": " ".join(filter(None, [c.first_name, c.last_name])),
            "customer_mobile": u.mobile_number,
            "travel_start_date": b.travel_start_date,
            "travel_end_date": b.travel_end_date,
            "persons_count": b.persons_count,
            "total_amount": float(b.total_amount),
            "platform_commission": float(b.platform_commission),
            "partner_payout": float(b.partner_payout),
            "payment_status": b.payment_status,
            "booking_status": b.booking_status,
            "created_at": b.created_at,
        }
        for b, p, master, c, u in rows
    ]
    return {
        "items": items,
        "total": int(total),
        "page": page,
        "pages": (int(total) + page_size - 1) // page_size if total else 1,
    }


@partner_router.get("/bookings/{booking_id}")
async def partner_tour_booking_detail(
    booking_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    """Full tour booking detail for the owning partner: package, customer,
    participants, money split, special requests and the booking timeline.
    Mirrors the admin tour detail but ownership-scoped to the package."""
    partner_id = await _partner_id(db, user)
    if partner_id is None:
        raise HTTPException(403, "Partner profile not found")
    row = (
        await db.execute(
            select(TourBooking, TourPackage, MasterBooking, Customer, User)
            .join(TourPackage, TourPackage.id == TourBooking.package_id)
            .join(MasterBooking, MasterBooking.id == TourBooking.master_booking_id)
            .join(Customer, Customer.id == MasterBooking.customer_id)
            .join(User, User.id == Customer.user_id)
            .where(TourBooking.id == booking_id)
        )
    ).one_or_none()
    if not row:
        raise HTTPException(404, "Tour booking not found")
    tour, package, master, customer, user_row = row
    if package.partner_id != partner_id:
        raise HTTPException(403, "This booking does not belong to your tour packages")

    participants = (
        await db.scalars(
            select(TourParticipant)
            .where(TourParticipant.tour_booking_id == tour.id)
            .order_by(TourParticipant.id)
        )
    ).all()

    from sqlalchemy import text as _text

    timeline_rows = (
        (
            await db.execute(
                _text(
                    "SELECT event_type, event_description, event_timestamp "
                    "FROM booking_timelines WHERE master_booking_id = :mb "
                    "ORDER BY event_timestamp DESC, id DESC"
                ),
                {"mb": master.id},
            )
        )
        .mappings()
        .all()
    )

    offer_snap, coupon_snap = await _tour_offer_coupon_snapshot(db, tour)
    return {
        "id": tour.id,
        "uuid": str(tour.uuid),
        "booking_number": tour.booking_number,
        "master_booking_id": master.id,
        "master_booking_number": master.booking_number,
        "package": {
            "id": package.id,
            "package_code": package.package_code,
            "package_name": package.package_name,
            "destination": package.destination,
            "duration_days": package.duration_days,
            "duration_nights": package.duration_nights,
            "minimum_persons": package.minimum_persons,
            "maximum_persons": package.maximum_persons,
            "slug": package.slug,
        },
        "customer": {
            "id": customer.id,
            "name": " ".join(filter(None, [customer.first_name, customer.last_name])),
            "mobile": user_row.mobile_number,
            "email": user_row.email,
        },
        "customer_id": customer.id,
        "customer_name": " ".join(
            filter(None, [customer.first_name, customer.last_name])
        ),
        "customer_mobile": user_row.mobile_number,
        "customer_email": user_row.email,
        "travel_start_date": tour.travel_start_date,
        "travel_end_date": tour.travel_end_date,
        "persons_count": tour.persons_count,
        "total_amount": float(tour.total_amount),
        "coupon_code": tour.coupon_code,
        "coupon_discount": float(tour.coupon_discount or 0),
        "offer": offer_snap,
        "coupon": coupon_snap,
        "payable_amount": float(tour.payable_amount),
        "platform_commission": float(tour.platform_commission),
        "partner_payout": float(tour.partner_payout),
        "payment_status": tour.payment_status,
        "booking_status": tour.booking_status,
        "special_requests": tour.special_requests,
        "participants": [
            {
                "id": p.id,
                "participant_name": p.participant_name,
                "mobile": p.mobile,
                "age": p.age,
                "gender": p.gender,
                "id_type": p.id_type,
                "id_number": p.id_number,
            }
            for p in participants
        ],
        "timeline": [
            {
                "event_type": t["event_type"],
                "event_description": t["event_description"],
                "event_timestamp": t["event_timestamp"],
            }
            for t in timeline_rows
        ],
        "created_at": tour.created_at,
        "updated_at": tour.updated_at,
    }


class PartnerTourBookingStatusIn(BaseModel):
    status: str  # CONFIRMED | IN_PROGRESS | COMPLETED | CANCELLED
    reason: Optional[str] = None


@partner_router.post("/bookings/{booking_id}/status")
async def partner_tour_booking_status(
    booking_id: int,
    payload: PartnerTourBookingStatusIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    """Partner manages a tour booking lifecycle (fixed assignment — no
    admin step in between, mirroring the hotel flow):

      Accept:   PENDING_CONFIRMATION → CONFIRMED
      Cancel:   PENDING_CONFIRMATION | CONFIRMED → CANCELLED (reason required)

    Start and completion belong to the assigned driver's app, not the partner:
    only the driver can record the odometer and collect the balance.

    The master booking status is kept in sync, a timeline row is written,
    and the partner's other tabs are told to close any accept popup.
    """
    partner_id = await _partner_id(db, user)
    if partner_id is None:
        raise HTTPException(403, "Partner profile not found")

    booking = await db.scalar(select(TourBooking).where(TourBooking.id == booking_id))
    if not booking:
        raise HTTPException(404, "Tour booking not found")
    package = await db.scalar(
        select(TourPackage).where(TourPackage.id == booking.package_id)
    )
    if not package or package.partner_id != partner_id:
        raise HTTPException(403, "This booking does not belong to your tour packages")

    desired = payload.status.upper()
    if desired in {"IN_PROGRESS", "COMPLETED"}:
        raise HTTPException(
            409,
            "The assigned driver starts and closes this tour in the WayTero "
            "driver app. The partner cannot change execution status.",
        )
    allowed = TOUR_PARTNER_TRANSITIONS.get(booking.booking_status, set())
    if desired not in allowed:
        raise HTTPException(
            400,
            f"Cannot move booking from '{booking.booking_status}' to '{desired}'. "
            f"Allowed transitions: {sorted(allowed) or 'none'}.",
        )
    if desired == "CANCELLED" and not (payload.reason or "").strip():
        raise HTTPException(422, "A reason is required to cancel a tour booking")
    if desired == "IN_PROGRESS" and not (booking.vehicle_id and booking.driver_id):
        raise HTTPException(422, "Assign a vehicle and driver before starting the tour")
    if desired == "COMPLETED" and booking.payment_status != "PAID":
        raise HTTPException(422, "Collect the full payment before completing the tour.")

    booking.booking_status = desired
    if desired == "CANCELLED" and payload.reason:
        booking.special_requests = (
            f"{(booking.special_requests or '').strip()} "
            f"[Cancelled: {payload.reason.strip()}]"
        ).strip()

    # Keep the master booking status in sync.
    master = await db.scalar(
        select(MasterBooking).where(MasterBooking.id == booking.master_booking_id)
    )
    if master:
        _master_map = {
            "CONFIRMED": "CONFIRMED",
            "IN_PROGRESS": "IN_PROGRESS",
            "COMPLETED": "COMPLETED",
            "CANCELLED": "CANCELLED",
        }
        target_master = _master_map[desired]
        if master.booking_status != target_master:
            master.booking_status = target_master

    event_type, verb = _TOUR_STATUS_EVENTS[desired]
    await db.execute(
        text(
            "INSERT INTO booking_timelines "
            "(master_booking_id, event_type, event_description, event_timestamp) "
            "VALUES (:mb, :evt, :desc, NOW())"
        ),
        {
            "mb": booking.master_booking_id,
            "evt": event_type,
            "desc": (
                f"Tour booking {booking.booking_number} {verb} by partner."
                + (
                    f" Reason: {payload.reason.strip()}"
                    if desired == "CANCELLED" and payload.reason
                    else ""
                )
            ),
        },
    )
    await db.commit()

    # ── Email: confirm / complete / cancel to the customer ──
    if master is not None and desired in ("CONFIRMED", "COMPLETED", "CANCELLED"):
        try:
            from app.infrastructure.email import send_event_email

            cust_row = (
                await db.execute(
                    select(User.email, Customer.first_name, Customer.last_name)
                    .join(Customer, Customer.user_id == User.id)
                    .where(Customer.id == master.customer_id)
                )
            ).first()
            if cust_row and cust_row.email:
                package_name = await db.scalar(
                    select(TourPackage.package_name).where(
                        TourPackage.id == booking.package_id
                    )
                )
                name = (
                    " ".join(filter(None, [cust_row.first_name, cust_row.last_name]))
                    or "there"
                )
                if desired == "CONFIRMED":
                    evt, msg = "booking_confirmed", (
                        "Your tour package is confirmed. The itinerary and partner "
                        "details are available in your bookings."
                    )
                elif desired == "COMPLETED":
                    evt, msg = "booking_completed", (
                        "Your tour is complete! Thank you for travelling with WayTero. "
                        "Your tax invoice is available in your bookings."
                    )
                else:
                    evt, msg = "booking_cancelled", (
                        "Your tour booking has been cancelled. Any refund due has been "
                        "processed to your WayTero Wallet per the cancellation policy."
                    )
                await send_event_email(
                    db,
                    event_type=evt,
                    to_email=cust_row.email,
                    to_name=name,
                    context={
                        "name": name,
                        "service": "Tour package",
                        "booking_number": booking.booking_number,
                        "message": msg,
                        "details": [
                            ("Package", package_name or ""),
                            (
                                "Travel start",
                                (
                                    booking.travel_start_date.strftime("%d %b %Y")
                                    if booking.travel_start_date
                                    else ""
                                ),
                            ),
                            ("Travellers", str(booking.persons_count or "")),
                        ],
                        **(
                            {
                                "amount": float(booking.total_amount),
                                "amount_label": "Package amount",
                            }
                            if booking.total_amount
                            else {}
                        ),
                    },
                    related_type="TOUR_BOOKING",
                    related_id=booking.id,
                )
        except Exception:  # pragma: no cover — email must never break bookings
            pass

    # Close the accept popup in the partner's other tabs.
    try:
        from app.modules.notification.realtime import manager as _rt

        await _rt.send_to_user(
            user["sub"],
            {
                "event": "BOOKING_PARTNER_RESPONDED",
                "data": {
                    "service_type": "TOUR",
                    "tour_booking_id": booking.id,
                    "master_booking_id": booking.master_booking_id,
                    "decision": desired,
                },
            },
        )
    except Exception:  # pragma: no cover
        pass

    # Tell online admins the booking is resolved so their accept modal
    # drops it + the ringtone stops (the partner handled it, not the admin).
    try:
        from app.modules.notification.services.booking_notifications import (
            notify_admins_booking_resolved,
        )

        await notify_admins_booking_resolved(
            db,
            service_type="TOUR",
            master_booking_id=booking.master_booking_id,
            service_number=booking.booking_number,
            decision=desired,
        )
    except Exception:  # pragma: no cover - best-effort
        pass

    # Real-time fan-out: refresh the booking pages on both portals.
    try:
        from app.modules.notification.services.booking_notifications import (
            notify_booking_updated,
        )

        await notify_booking_updated(
            db,
            service_type="TOUR",
            master_booking_id=booking.master_booking_id,
            service_id=booking.id,
            booking_number=booking.booking_number,
            service_status=desired,
            action="PARTNER_STATUS_CHANGE",
            payment_status=booking.payment_status,
            partner_ids=[partner_id],
        )
    except Exception:  # pragma: no cover - best-effort
        pass

    return {"id": booking.id, "booking_status": booking.booking_status}


# ════════════════════════════════════════════════════════════════
# TOUR BOOKING MANAGEMENT (partner) — same manage flow as admin, scoped to
# the partner's own packages and fleet. Settlement stays admin-only.
# ════════════════════════════════════════════════════════════════


async def _partner_owns_tour_booking(
    db: AsyncSession, booking_id: int, partner_id: int
) -> TourBooking:
    row = (
        await db.execute(
            select(TourBooking, TourPackage.partner_id)
            .join(TourPackage, TourPackage.id == TourBooking.package_id)
            .where(TourBooking.id == booking_id)
        )
    ).one_or_none()
    if not row:
        raise HTTPException(404, "Tour booking not found")
    if row[1] != partner_id:
        raise HTTPException(403, "This booking does not belong to your tour packages")
    return row[0]


@partner_router.get("/bookings/{booking_id}/manage")
async def partner_tour_booking_manage(
    booking_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    from app.modules.tour.services import get_manage_payload

    partner_id = await _partner_id(db, user)
    if partner_id is None:
        raise HTTPException(403, "Partner profile not found")
    await _partner_owns_tour_booking(db, booking_id, partner_id)
    return await get_manage_payload(db, booking_id, include_fleet=True)


@partner_router.post("/bookings/{booking_id}/advance")
async def partner_tour_advance_collect(
    booking_id: int,
    payload: TourAdvanceIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    from app.modules.tour.services import collect_advance

    partner_id = await _partner_id(db, user)
    if partner_id is None:
        raise HTTPException(403, "Partner profile not found")
    await _partner_owns_tour_booking(db, booking_id, partner_id)
    # The partner side physically collects — force the custody marker so the
    # settlement math nets the money they hold.
    received_by = (payload.received_by or "PARTNER").upper()
    if received_by not in ("PARTNER", "DRIVER"):
        received_by = "PARTNER"
    result = await collect_advance(
        db,
        tour_booking_id=booking_id,
        amount=payload.amount,
        payment_mode=payload.payment_mode,
        received_by=received_by,
        user_id=user["sub"],
        source_role="PARTNER",
        reference_number=payload.reference_number,
        notes=payload.notes,
    )
    return {
        "success": True,
        "message": f"Advance of ₹{result['amount']:,.2f} recorded. Receipt {result['receipt_number']}.",
        "data": result,
    }


@partner_router.post("/bookings/{booking_id}/advance/{advance_id}/void")
async def partner_tour_advance_void(
    booking_id: int,
    advance_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    from app.modules.tour.services import void_advance

    partner_id = await _partner_id(db, user)
    if partner_id is None:
        raise HTTPException(403, "Partner profile not found")
    await _partner_owns_tour_booking(db, booking_id, partner_id)
    reason = (payload.get("reason") or "").strip()
    if len(reason) < 3:
        raise HTTPException(
            422, "A reason (min 3 chars) is required to void an advance"
        )
    result = await void_advance(
        db,
        tour_booking_id=booking_id,
        advance_id=advance_id,
        user_id=user["sub"],
        reason=reason,
    )
    return {
        "success": True,
        "message": f"Advance {result['receipt_number']} voided.",
        "data": result,
    }


@partner_router.get("/bookings/{booking_id}/advance/{advance_id}/receipt")
async def partner_tour_advance_receipt(
    booking_id: int,
    advance_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    from app.modules.tour.services import build_advance_receipt

    partner_id = await _partner_id(db, user)
    if partner_id is None:
        raise HTTPException(403, "Partner profile not found")
    await _partner_owns_tour_booking(db, booking_id, partner_id)
    doc = await build_advance_receipt(
        db, tour_booking_id=booking_id, advance_id=advance_id
    )
    return Response(
        content=doc["pdf"],
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{doc["filename"]}"'},
    )


@partner_router.post("/bookings/{booking_id}/vehicle")
async def partner_tour_assign_vehicle(
    booking_id: int,
    payload: TourVehicleAssignIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    from app.modules.tour.services import assign_vehicle_driver

    partner_id = await _partner_id(db, user)
    if partner_id is None:
        raise HTTPException(403, "Partner profile not found")
    await _partner_owns_tour_booking(db, booking_id, partner_id)
    result = await assign_vehicle_driver(
        db,
        tour_booking_id=booking_id,
        vehicle_id=payload.vehicle_id,
        driver_id=payload.driver_id,
        user_id=user["sub"],
    )
    return {"success": True, "message": "Vehicle & driver assigned.", "data": result}


@partner_router.patch("/bookings/{booking_id}")
async def partner_tour_booking_update(
    booking_id: int,
    payload: TourTripUpdateIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    from app.modules.tour.services import update_trip

    partner_id = await _partner_id(db, user)
    if partner_id is None:
        raise HTTPException(403, "Partner profile not found")
    await _partner_owns_tour_booking(db, booking_id, partner_id)
    values = payload.model_dump(exclude_unset=True)
    result = await update_trip(
        db, tour_booking_id=booking_id, user_id=user["sub"], **values
    )
    return {"success": True, "message": "Booking updated.", "data": result}


@partner_router.post("/bookings/{booking_id}/charges")
async def partner_tour_add_charge(
    booking_id: int,
    payload: TourChargeIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    from app.modules.tour.services import add_charge

    partner_id = await _partner_id(db, user)
    if partner_id is None:
        raise HTTPException(403, "Partner profile not found")
    await _partner_owns_tour_booking(db, booking_id, partner_id)
    result = await add_charge(
        db,
        tour_booking_id=booking_id,
        label=payload.label,
        amount=payload.amount,
        reason=payload.reason,
        user_id=user["sub"],
        role="PARTNER",
    )
    return {"success": True, "message": "Additional charge added.", "data": result}


@partner_router.get("/bookings/{booking_id}/invoice")
async def partner_tour_invoice(
    booking_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    from app.modules.tour.services import build_invoice

    partner_id = await _partner_id(db, user)
    if partner_id is None:
        raise HTTPException(403, "Partner profile not found")
    await _partner_owns_tour_booking(db, booking_id, partner_id)
    doc = await build_invoice(db, tour_booking_id=booking_id)
    return Response(
        content=doc["pdf"],
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{doc["filename"]}"'},
    )


@partner_router.get("/bookings/{booking_id}/itinerary")
async def partner_tour_itinerary(
    booking_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    from app.modules.tour.services import build_itinerary

    partner_id = await _partner_id(db, user)
    if partner_id is None:
        raise HTTPException(403, "Partner profile not found")
    await _partner_owns_tour_booking(db, booking_id, partner_id)
    doc = await build_itinerary(db, tour_booking_id=booking_id)
    return Response(
        content=doc["pdf"],
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{doc["filename"]}"'},
    )


@partner_router.get("/stats")
async def partner_tour_stats(
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_roles(*PARTNER_ROLES)),
):
    partner_id = await _partner_id(db, user)
    if partner_id is None:
        return {
            "active": 0,
            "pending_review": 0,
            "draft": 0,
            "rejected": 0,
            "total_bookings": 0,
            "revenue_lifetime": 0.0,
        }
    counts_rows = (
        await db.execute(
            select(TourPackage.status, func.count(TourPackage.id))
            .where(TourPackage.partner_id == partner_id)
            .group_by(TourPackage.status)
        )
    ).all()
    counts = {row[0]: int(row[1]) for row in counts_rows}
    bookings_count = (
        await db.scalar(
            select(func.count(TourBooking.id))
            .join(TourPackage, TourPackage.id == TourBooking.package_id)
            .where(TourPackage.partner_id == partner_id)
        )
    ) or 0
    revenue = (
        await db.scalar(
            select(func.coalesce(func.sum(TourBooking.partner_payout), 0))
            .join(TourPackage, TourPackage.id == TourBooking.package_id)
            .where(
                TourPackage.partner_id == partner_id,
                TourBooking.booking_status.in_(["COMPLETED", "SETTLED"]),
            )
        )
    ) or 0
    return {
        "active": counts.get("ACTIVE", 0),
        "pending_review": counts.get("PENDING_APPROVAL", 0),
        "draft": counts.get("DRAFT", 0),
        "rejected": counts.get("REJECTED", 0),
        "suspended": counts.get("SUSPENDED", 0),
        "total_packages": sum(counts.values()),
        "total_bookings": int(bookings_count),
        "revenue_lifetime": float(revenue),
    }


@public_router.get("/popular-destinations")
async def public_popular_destinations(
    limit: int = Query(
        6,
        ge=1,
        le=300,
        description=(
            "Cities to return. Default 6 (the homepage grid); the website's "
            "landing-page feeds pass a higher value."
        ),
    ),
    db: AsyncSession = Depends(get_db),
):
    """Cities with the most ACTIVE tour packages — homepage grid, listing
    sidebar, and the tour landing pages' destination index.

    Was hard-capped at 6, which silently capped how many /tour-packages-in-*
    pages could exist at all. The cap is now a parameter; the default keeps
    the homepage's behaviour byte-for-byte.

    One query, including the representative image: the per-city media lookup
    used to be a scalar subquery per row, so a 300-city feed cost 300
    round trips.
    """
    rows = (
        (
            await db.execute(
                text(
                    """
            SELECT d.city_id, d.name, d.state_id, d.state_name,
                   d.package_count, d.from_price, img.media_url AS image_url
              FROM (
                SELECT c.id                AS city_id,
                       c.name              AS name,
                       st.id               AS state_id,
                       st.name             AS state_name,
                       COUNT(DISTINCT tp.id) AS package_count,
                       MIN(p.package_price) AS from_price
                  FROM cities c
                  JOIN states st        ON st.id = c.state_id
                  JOIN tour_packages tp ON tp.city_id = c.id
                       AND tp.status = 'ACTIVE'
                       AND tp.is_custom = FALSE
             LEFT JOIN tour_package_pricing p ON p.package_id = tp.id
                 WHERE c.is_active = TRUE
                 GROUP BY c.id, c.name, st.id, st.name
                 ORDER BY package_count DESC, c.name
                 LIMIT :limit
              ) d
              LEFT JOIN LATERAL (
                SELECT m.media_url
                  FROM tour_package_media m
                  JOIN tour_packages tp2 ON tp2.id = m.package_id
                 WHERE tp2.city_id = d.city_id
                   AND tp2.status = 'ACTIVE'
                   AND tp2.is_custom = FALSE
                   AND m.media_url IS NOT NULL
                 ORDER BY (m.is_primary IS NOT TRUE), tp2.created_at DESC
                 LIMIT 1
              ) img ON TRUE
             ORDER BY d.package_count DESC, d.name
            """
                ),
                {"limit": limit},
            )
        )
        .mappings()
        .all()
    )

    items = [
        {
            "city_id": int(r["city_id"]),
            "name": r["name"],
            "package_count": int(r["package_count"]),
            "image_url": r["image_url"],
            "state_id": int(r["state_id"]),
            "state_name": r["state_name"],
            "from_price": (
                float(r["from_price"]) if r["from_price"] is not None else None
            ),
        }
        for r in rows
    ]
    return {"items": items}


@public_router.get("/suggestions")
async def public_tour_suggestions(
    q: str = Query(..., min_length=1, max_length=100),
    limit: int = Query(8, ge=1, le=20),
    db: AsyncSession = Depends(get_db),
):
    """Autocomplete feed for the hero Tours search.

    Matches ACTIVE tour packages by package name, destination, package code
    or the package's city name (so "Puri", "Bhubaneswar" and "Andaman" all
    surface the packages a customer can actually book). Returns lightweight
    rows for the dropdown — selecting one deep-links straight to
    /tours/{slug}.
    """
    term = f"%{q.strip()}%"
    rows = (
        await db.execute(
            select(TourPackage, City)
            .join(City, City.id == TourPackage.city_id)
            .where(
                TourPackage.status == "ACTIVE",
                TourPackage.is_custom.is_(False),
                or_(
                    TourPackage.package_name.ilike(term),
                    TourPackage.destination.ilike(term),
                    TourPackage.package_code.ilike(term),
                    City.name.ilike(term),
                ),
            )
            .order_by(desc(TourPackage.created_at))
            .limit(limit)
        )
    ).all()
    items = []
    for package, city in rows:
        primary = (
            await db.scalars(
                select(TourPackageMedia)
                .where(
                    TourPackageMedia.package_id == package.id,
                    TourPackageMedia.is_primary.is_(True),
                )
                .limit(1)
            )
        ).first()
        pricing = (
            await db.scalars(
                select(TourPackagePricing)
                .where(TourPackagePricing.package_id == package.id)
                .order_by(TourPackagePricing.persons_count)
            )
        ).all()
        items.append(
            {
                "id": package.id,
                "slug": package.slug,
                "package_name": package.package_name,
                "destination": package.destination,
                "city_name": city.name,
                "duration_days": package.duration_days,
                "duration_nights": package.duration_nights,
                "starting_price": float(
                    min((x.package_price for x in pricing), default=0)
                ),
                "primary_image_url": primary.media_url if primary else None,
            }
        )
    return {"items": items}


@public_router.get("/packages")
async def public_packages(
    destination: Optional[str] = None,
    city_id: Optional[int] = None,
    state_id: Optional[int] = None,
    persons: Optional[int] = None,
    duration: Optional[str] = None,
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    package_type: Optional[str] = None,
    sort: Optional[str] = None,  # "price_asc" | "price_desc" | "newest"
    page: int = Query(1, ge=1),
    page_size: int = Query(12, ge=1, le=48),
    db: AsyncSession = Depends(get_db),
):
    items = await _list_packages(
        db,
        statuses=["ACTIVE"],
        search=destination,
        city_id=city_id,
        state_id=state_id,
        include_private=False,
    )
    if duration:
        try:
            lo, hi = duration.split("-")
            items = [x for x in items if int(lo) <= x["duration_days"] <= int(hi)]
        except (ValueError, AttributeError):
            pass
    if persons:
        items = [
            x
            for x in items
            if x["minimum_persons"] <= persons <= (x["maximum_persons"] or persons)
        ]
    if package_type:
        items = [
            x
            for x in items
            if (x.get("package_type") or "").upper() == package_type.upper()
        ]
    # Filter / sort by price using the starting slab.
    for item in items:
        item["primary_image_url"] = next(
            (m["media_url"] for m in item["media"] if m["is_primary"]),
            item["media"][0]["media_url"] if item["media"] else None,
        )
        item["starting_price"] = min(
            (p["package_price"] for p in item["pricing"]), default=0
        )
    if min_price is not None:
        items = [x for x in items if x["starting_price"] >= min_price]
    if max_price is not None:
        items = [x for x in items if x["starting_price"] <= max_price]
    if sort == "price_asc":
        items.sort(key=lambda x: x["starting_price"])
    elif sort == "price_desc":
        items.sort(key=lambda x: x["starting_price"], reverse=True)
    elif sort == "newest":
        items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    total = len(items)
    start = (page - 1) * page_size
    end = start + page_size
    return {
        "items": items[start:end],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": (total + page_size - 1) // page_size,
    }


@public_router.get("/packages/{slug}")
async def public_package(slug: str, db: AsyncSession = Depends(get_db)):
    package = await db.scalar(
        select(TourPackage).where(
            TourPackage.slug == slug,
            TourPackage.status == "ACTIVE",
            TourPackage.is_custom.is_(False),
        )
    )
    if not package:
        # Legacy URL support: migration 0067 removed the package-code
        # suffix from slugs (…-tp-20260913-0001 → jagannath-dham-…).
        # Resolve old code-style slugs by package_code so pre-migration
        # links keep working instead of 404ing.
        code_match = re.search(r"-?(tp-\d{8}-\d{4,})$", slug.lower())
        if code_match:
            package = await db.scalar(
                select(TourPackage).where(
                    TourPackage.package_code.ilike(code_match.group(1)),
                    TourPackage.status == "ACTIVE",
                    TourPackage.is_custom.is_(False),
                )
            )
    if not package:
        raise HTTPException(404, "Tour package not found")
    data = await _package_payload(db, package, include_private=False)
    data["primary_image_url"] = next(
        (m["media_url"] for m in data["media"] if m["is_primary"]),
        data["media"][0]["media_url"] if data["media"] else None,
    )
    data["starting_price"] = min(
        (p["package_price"] for p in data["pricing"]), default=0
    )
    # Related: other ACTIVE packages in the same city, excluding current.
    related_rows = (
        await db.scalars(
            select(TourPackage)
            .where(
                TourPackage.city_id == package.city_id,
                TourPackage.status == "ACTIVE",
                TourPackage.is_custom.is_(False),
                TourPackage.id != package.id,
            )
            .order_by(desc(TourPackage.created_at))
            .limit(4)
        )
    ).all()
    related = []
    for r in related_rows:
        primary = (
            await db.scalars(
                select(TourPackageMedia).where(
                    TourPackageMedia.package_id == r.id,
                    TourPackageMedia.is_primary.is_(True),
                )
            )
        ).first()
        pricing = (
            await db.scalars(
                select(TourPackagePricing)
                .where(TourPackagePricing.package_id == r.id)
                .order_by(TourPackagePricing.persons_count)
            )
        ).all()
        related.append(
            {
                "id": r.id,
                "slug": r.slug,
                "package_name": r.package_name,
                "destination": r.destination,
                "duration_days": r.duration_days,
                "duration_nights": r.duration_nights,
                "image_url": primary.media_url if primary else None,
                "starting_price": float(
                    min((p.package_price for p in pricing), default=0)
                ),
            }
        )
    data["related"] = related
    return data


@public_router.get("/packages/{slug}/related")
async def public_related(slug: str, db: AsyncSession = Depends(get_db)):
    """Other ACTIVE packages in the same city as ``slug`` (max 6). Used by
    the customer-web detail page 'Other tours in {city}' strip."""
    package = await db.scalar(
        select(TourPackage).where(
            TourPackage.slug == slug,
            TourPackage.status == "ACTIVE",
            TourPackage.is_custom.is_(False),
        )
    )
    if not package:
        raise HTTPException(404, "Tour package not found")
    related_rows = (
        await db.scalars(
            select(TourPackage)
            .where(
                TourPackage.city_id == package.city_id,
                TourPackage.status == "ACTIVE",
                TourPackage.is_custom.is_(False),
                TourPackage.id != package.id,
            )
            .order_by(desc(TourPackage.created_at))
            .limit(6)
        )
    ).all()
    partner_names = (
        dict(
            (
                await db.execute(
                    select(Partner.id, Partner.business_name).where(
                        Partner.id.in_({r.partner_id for r in related_rows})
                    )
                )
            ).all()
        )
        if related_rows
        else {}
    )
    items = []
    for r in related_rows:
        primary = (
            await db.scalars(
                select(TourPackageMedia).where(
                    TourPackageMedia.package_id == r.id,
                    TourPackageMedia.is_primary.is_(True),
                )
            )
        ).first()
        pricing = (
            await db.scalars(
                select(TourPackagePricing)
                .where(TourPackagePricing.package_id == r.id)
                .order_by(TourPackagePricing.persons_count)
            )
        ).all()
        items.append(
            {
                "id": r.id,
                "slug": r.slug,
                "package_name": r.package_name,
                "destination": r.destination,
                "duration_days": r.duration_days,
                "duration_nights": r.duration_nights,
                "minimum_persons": r.minimum_persons,
                "package_type": r.package_type,
                "partner_name": partner_names.get(r.partner_id),
                "image_url": primary.media_url if primary else None,
                "starting_price": float(
                    min((p.package_price for p in pricing), default=0)
                ),
            }
        )
    return {"items": items}


@public_router.get("/packages/{package_id}/quote")
async def public_quote(
    package_id: int, persons: int = Query(..., ge=1), db: AsyncSession = Depends(get_db)
):
    package = await db.scalar(
        select(TourPackage).where(
            TourPackage.id == package_id,
            TourPackage.status == "ACTIVE",
            TourPackage.is_custom.is_(False),
        )
    )
    if not package:
        raise HTTPException(404, "Tour package not found")
    total, commission, payout, percent = await _price_for(db, package, persons)
    return {
        "package_id": package.id,
        "persons_count": persons,
        "total_amount": float(total),
        "platform_commission": float(commission),
        "partner_payout": float(payout),
        "commission_percent": float(percent),
        "currency": "INR",
    }


@public_router.post("/bookings", status_code=status.HTTP_201_CREATED)
async def create_public_booking(
    payload: BookingIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    from app.shared.utilities.mobile import require_real_mobile

    await require_real_mobile(db, user["sub"])

    customer_id = await _customer_id(db, user)
    if customer_id is None:
        raise HTTPException(403, "Customer profile not found")
    package = await db.scalar(
        select(TourPackage).where(
            TourPackage.id == payload.package_id,
            TourPackage.status == "ACTIVE",
            TourPackage.is_custom.is_(False),
        )
    )
    if not package:
        raise HTTPException(404, "Tour package not found")
    if len(payload.participants) > payload.persons_count:
        raise HTTPException(422, "Participant list cannot exceed traveller count")
    total, commission, payout, _ = await _price_for(db, package, payload.persons_count)
    # Reserve before any booking writes; the shared helper records funding
    # under this lock in the same transaction, without committing internally.
    validation = await _validate_booking_coupon(
        db,
        code=payload.coupon_code,
        customer_id=customer_id,
        package=package,
        total=total,
    )
    discount = validation.discount_amount if validation else Decimal("0.00")
    payable = total - discount
    end_date = payload.travel_start_date + timedelta(days=package.duration_days - 1)
    offer_id_used = None
    if validation:
        from app.modules.admin.offer_service import resolve_offer_for_booking

        offer_id_used = await resolve_offer_for_booking(
            db,
            coupon_id=validation.coupon_id,
            service_type="TOUR",
            vehicle_category_id=None,
            hotel_id=None,
            room_category_id=None,
            tour_package_id=package.id,
        )
    master = MasterBooking(
        booking_number=await next_master_booking_number(db),
        customer_id=customer_id,
        city_id=package.city_id,
        booking_status="PENDING_PAYMENT",
        payment_status="PENDING",
        total_amount=total,
        journey_start_date=payload.travel_start_date,
        journey_end_date=end_date,
        remarks=payload.special_requests,
    )
    db.add(master)
    await db.flush()
    tour = TourBooking(
        master_booking_id=master.id,
        package_id=package.id,
        booking_number=f"TO-{datetime.now(timezone.utc):%Y%m%d}-{str(master.id).zfill(5)}",
        travel_start_date=payload.travel_start_date,
        travel_end_date=end_date,
        persons_count=payload.persons_count,
        total_amount=total,
        coupon_code=(
            payload.coupon_code.strip().upper() if payload.coupon_code else None
        ),
        coupon_discount=discount,
        offer_id=offer_id_used,
        payment_status="PAID" if payable == 0 else "PENDING",
        platform_commission=commission,
        partner_payout=payout,
        special_requests=payload.special_requests,
    )
    db.add(tour)
    await db.flush()
    db.add(
        BookingService(
            master_booking_id=master.id,
            service_type="TOUR",
            service_reference_id=tour.id,
            service_status=tour.booking_status,
            service_amount=total,
        )
    )
    for p in payload.participants:
        db.add(TourParticipant(tour_booking_id=tour.id, **p.model_dump()))
    if validation:
        from app.modules.admin.coupon_api import record_coupon_usage

        await record_coupon_usage(
            db,
            validation=validation,
            customer_id=customer_id,
            master_booking_id=master.id,
            tour_booking_id=tour.id,
        )
    if payable == 0:
        master.payment_status = "PAID"
    # Financial writes must succeed before any outbound notification.
    await db.flush()

    # ── Realtime: notify admins (accept modal) + the package's partner ──
    # The package's owner partner is the FIXED assignee for tour bookings —
    # they get their own WS popup to accept/reject and start managing.
    try:
        from app.modules.notification.services.booking_notifications import (
            admin_booking_requested,
            partner_tour_booking_requested,
        )

        await admin_booking_requested(
            db,
            master_booking_id=master.id,
            service_type="TOUR",
            booking_number=tour.booking_number,
            title=f"New tour booking: {tour.booking_number}",
            body=(
                f"{package.package_name} · {payload.travel_start_date} · "
                f"{payload.persons_count} pax. Accept to confirm."
            ),
            data={
                "service_id": tour.id,
                "package_name": package.package_name,
                "travel_start_date": payload.travel_start_date.isoformat(),
                "persons_count": payload.persons_count,
                "amount": float(payable),
            },
        )
        if package.partner_id:
            await partner_tour_booking_requested(
                db,
                partner_id=package.partner_id,
                master_booking_id=master.id,
                tour_booking_id=tour.id,
                tour_booking_number=tour.booking_number,
                package_name=package.package_name or "",
                travel_start_date=payload.travel_start_date.isoformat(),
                persons_count=payload.persons_count,
                total_amount=float(payable),
            )
    except Exception:  # pragma: no cover - never block the booking
        pass

    # ── Email: booking-received confirmation to the customer (if they have
    #    an email on file). Uses the admin-configured SMTP (Settings → Email)
    #    and the branded WayTero template with the platform logo. Never
    #    raises — the engine logs failures and the booking must not break.
    try:
        from app.infrastructure.email import send_event_email

        cust_row = (
            await db.execute(
                select(User.email, Customer.first_name, Customer.last_name)
                .join(Customer, Customer.user_id == User.id)
                .where(Customer.id == customer_id)
            )
        ).first()
        if cust_row and cust_row.email:
            cust_name = (
                " ".join(filter(None, [cust_row.first_name, cust_row.last_name]))
                or "there"
            )
            await send_event_email(
                db,
                event_type="booking_requested",
                to_email=cust_row.email,
                to_name=cust_name,
                context={
                    "name": cust_name,
                    "service": "Tour",
                    "booking_number": tour.booking_number,
                    "message": (
                        "Your tour booking has been received and the tour operator is "
                        "confirming your trip. You'll get another email once it's "
                        "confirmed."
                    ),
                    "details": [
                        ("Package", package.package_name or ""),
                        (
                            "Travel start",
                            payload.travel_start_date.strftime("%d %b %Y"),
                        ),
                        ("Travel end", end_date.strftime("%d %b %Y")),
                        ("Travellers", str(payload.persons_count)),
                    ],
                    "amount": float(payable),
                    "amount_label": "Tour fare",
                },
                related_type="TOUR_BOOKING",
                related_id=tour.id,
            )
    except Exception:  # pragma: no cover — email must never break bookings
        pass

    return {
        "id": tour.id,
        "booking_number": tour.booking_number,
        "master_booking_number": master.booking_number,
        "package_name": package.package_name,
        "travel_start_date": tour.travel_start_date,
        "travel_end_date": tour.travel_end_date,
        "persons_count": tour.persons_count,
        "total_amount": float(total),
        "coupon_code": tour.coupon_code,
        "coupon_discount": float(discount),
        "payable_amount": float(payable),
        "booking_status": tour.booking_status,
        "payment_status": tour.payment_status,
    }


@care_router.get("/tour-booking/{customer_id}/meta")
async def care_tour_meta(
    customer_id: int,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    packages = await _list_packages(db, statuses=["ACTIVE"], include_private=False)
    customer = await db.scalar(select(Customer).where(Customer.id == customer_id))
    if not customer:
        raise HTTPException(404, "Customer not found")
    return {
        "customer": {
            "id": customer.id,
            "name": " ".join(filter(None, [customer.first_name, customer.last_name])),
        },
        "packages": packages,
    }


@care_router.post(
    "/tour-booking/{customer_id}/create", status_code=status.HTTP_201_CREATED
)
async def care_create_tour(
    customer_id: int,
    payload: BookingIn,
    db: AsyncSession = Depends(get_db),
    _: dict = Depends(require_roles(*ADMIN_ROLES)),
):
    customer = await db.scalar(select(Customer).where(Customer.id == customer_id))
    if not customer:
        raise HTTPException(404, "Customer not found")
    package = await db.scalar(
        select(TourPackage).where(
            TourPackage.id == payload.package_id,
            TourPackage.status == "ACTIVE",
            TourPackage.is_custom.is_(False),
        )
    )
    if not package:
        raise HTTPException(404, "Active tour package not found")
    total, commission, payout, _ = await _price_for(db, package, payload.persons_count)
    # Reserve before any booking writes; the shared helper records funding
    # under this lock in the same transaction, without committing internally.
    validation = await _validate_booking_coupon(
        db,
        code=payload.coupon_code,
        customer_id=customer_id,
        package=package,
        total=total,
    )
    discount = validation.discount_amount if validation else Decimal("0.00")
    payable = total - discount
    end_date = payload.travel_start_date + timedelta(days=package.duration_days - 1)
    offer_id_used = None
    if validation:
        from app.modules.admin.offer_service import resolve_offer_for_booking

        offer_id_used = await resolve_offer_for_booking(
            db,
            coupon_id=validation.coupon_id,
            service_type="TOUR",
            vehicle_category_id=None,
            hotel_id=None,
            room_category_id=None,
            tour_package_id=package.id,
        )
    master = MasterBooking(
        booking_number=await next_master_booking_number(db),
        customer_id=customer_id,
        city_id=package.city_id,
        booking_status="CONFIRMED",
        payment_status="PENDING",
        total_amount=total,
        journey_start_date=payload.travel_start_date,
        journey_end_date=end_date,
        remarks=payload.special_requests,
    )
    db.add(master)
    await db.flush()
    tour = TourBooking(
        master_booking_id=master.id,
        package_id=package.id,
        booking_number=f"TO-{datetime.now(timezone.utc):%Y%m%d}-{str(master.id).zfill(5)}",
        travel_start_date=payload.travel_start_date,
        travel_end_date=end_date,
        persons_count=payload.persons_count,
        total_amount=total,
        coupon_code=(
            payload.coupon_code.strip().upper() if payload.coupon_code else None
        ),
        coupon_discount=discount,
        offer_id=offer_id_used,
        payment_status="PAID" if payable == 0 else "PENDING",
        platform_commission=commission,
        partner_payout=payout,
        booking_status="CONFIRMED",
        special_requests=payload.special_requests,
    )
    db.add(tour)
    await db.flush()
    db.add(
        BookingService(
            master_booking_id=master.id,
            service_type="TOUR",
            service_reference_id=tour.id,
            service_status=tour.booking_status,
            service_amount=total,
        )
    )
    for p in payload.participants:
        db.add(TourParticipant(tour_booking_id=tour.id, **p.model_dump()))
    if validation:
        from app.modules.admin.coupon_api import record_coupon_usage

        await record_coupon_usage(
            db,
            validation=validation,
            customer_id=customer_id,
            master_booking_id=master.id,
            tour_booking_id=tour.id,
        )
    if payable == 0:
        master.payment_status = "PAID"
    # Financial writes must succeed before any outbound notification.
    await db.flush()
    return {
        "id": tour.id,
        "booking_number": tour.booking_number,
        "master_booking_number": master.booking_number,
        "total_amount": float(total),
        "coupon_code": tour.coupon_code,
        "coupon_discount": float(discount),
        "payable_amount": float(payable),
        "booking_status": tour.booking_status,
    }
