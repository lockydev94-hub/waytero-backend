# ============================================================
# WAYTERO — PARTNER BOOKING API
# File: app/modules/partner/booking_api.py
# Prefix: /partners  (registered in api/router.py)
# Endpoints:
#   GET  /partners/me/bookings                   — list partner's assigned cab bookings
#   GET  /partners/me/bookings/{booking_number}  — booking detail + assign resources
#   POST /partners/me/bookings/{booking_number}/assign-driver — assign driver+vehicle
# Doc Ref:
#   Booking API §17 — Assign Driver (Partner action)
#   BRD Part 3 §42  — Driver Assignment after partner acceptance
#   DB Schema Part 4 §7-8 — cab_bookings, cab_booking_assignments
# ============================================================

import math
from decimal import Decimal
from datetime import datetime, timedelta, timezone
from typing import Optional, List

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy import select, func, and_, or_, desc, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.modules.booking import services as advance_service
from app.modules.booking.services import breakdown as breakdown_service
from app.modules.booking.models import (
    MasterBooking,
    CabBooking,
    CabBookingAssignment,
    BookingTimeline,
)
from app.modules.partner.models import Partner
from app.modules.customer.models import Customer
from app.modules.driver.models import Driver, DriverAvailability
from app.modules.vehicle.models import Vehicle, VehicleCategory
from app.modules.master.models import City
from app.modules.auth.models.user import User
from app.shared.responses.base import success_response

router = APIRouter()
logger = logging.getLogger(__name__)


# Terminal booking states where the partner's assignment may legitimately be
# closed (close-trip stamps closed_at with reason TRIP_COMPLETED). In these
# states the original partner must still be able to read and run downstream
# steps (collect-payment, view pricing) even with no open assignment row.
_PARTNER_TERMINAL_STATUSES = frozenset(
    {
        "COMPLETED",
        "COMPLETED_PAYMENT_PENDING",
        "SETTLEMENT_PENDING",
        # A settled trip closes its assignment row, so without this the
        # booking vanished from the partner's list the moment admin settled it.
        "SETTLED",
        "CANCELLED",
        "REFUNDED",
    }
)


async def _partner_owned_cab_ids(db: AsyncSession, partner_id: int) -> list[int]:
    """Cab bookings this partner should still see in their list and counts.

    While the trip is live, "mine" means an OPEN assignment row. That is what
    makes a fan-out round honest — all three partners asked are being asked — and
    what hides the bookings that are no longer the partner's: refused, timed out,
    closed because another partner took the trip, or reassigned away. Once the
    booking reached a terminal state the row is closed by definition, so every
    partner who worked it keeps it for invoices, settlement and audit.
    """
    rows = (
        (
            await db.execute(
                select(CabBookingAssignment.cab_booking_id)
                .join(CabBooking, CabBooking.id == CabBookingAssignment.cab_booking_id)
                .where(
                    CabBookingAssignment.partner_id == partner_id,
                    or_(
                        CabBookingAssignment.closed_at.is_(None),
                        CabBooking.booking_status.in_(_PARTNER_TERMINAL_STATUSES),
                        # A driver decline/offer expiry closes the row but the
                        # booking is still with this partner and must stay
                        # visible so they can assign another driver.
                        CabBookingAssignment.close_reason.in_(
                            ("DRIVER_DECLINED", "OFFER_EXPIRED")
                        ),
                    ),
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


# ════════════════════════════════════════════════════════════════
# HELPERS
# ════════════════════════════════════════════════════════════════


async def _resolve_partner_id(db: AsyncSession, user_uuid: str) -> int:
    """
    Resolve the Partner row ID from the authenticated user's UUID.
    Raises 404 if user has no partner profile.
    """
    from uuid import UUID

    p = (
        await db.execute(select(Partner).where(Partner.user_id == UUID(user_uuid)))
    ).scalar_one_or_none()
    if not p:
        raise HTTPException(404, "Partner profile not found for this user.")
    return p.id


async def _notify_booking_updated(
    db: AsyncSession,
    *,
    service_type: str,
    master_booking_id: int,
    service_id: int,
    booking_number: str,
    service_status: str,
    action: str,
    payment_status=None,
    partner_ids=None,
):
    """Best-effort realtime fan-out so open booking pages on both portals
    refresh when a cab/tour status changes. Never blocks the caller."""
    try:
        from app.modules.notification.services.booking_notifications import (
            notify_booking_updated,
        )

        await notify_booking_updated(
            db,
            service_type=service_type,
            master_booking_id=master_booking_id,
            service_id=service_id,
            booking_number=booking_number,
            service_status=service_status,
            action=action,
            payment_status=payment_status,
            partner_ids=partner_ids or [],
        )
    except Exception as _exc:  # pragma: no cover - best-effort
        import logging as _log

        _log.getLogger("waytero.partner").warning(
            "partner.booking_ws_notify_failed bn=%s err=%s", booking_number, _exc
        )


async def _log_timeline(
    db: AsyncSession, master_booking_id: int, event_type: str, description: str
):
    entry = BookingTimeline(
        master_booking_id=master_booking_id,
        event_type=event_type,
        event_description=description,
        event_timestamp=datetime.now(timezone.utc),
    )
    db.add(entry)


# ════════════════════════════════════════════════════════════════
# SCHEMAS
# ════════════════════════════════════════════════════════════════


class BookingListItem(BaseModel):
    booking_number: str
    master_booking_number: str
    master_booking_id: int
    booking_status: str
    trip_type: Optional[str]
    pickup_location: Optional[str]
    drop_location: Optional[str]
    pickup_datetime: Optional[str]
    journey_start_date: Optional[str]
    amount: float
    final_amount: Optional[float] = None
    actual_distance: Optional[float] = None
    partner_payout: float
    customer_name: str
    customer_mobile: Optional[str]
    vehicle_category: Optional[str]
    driver_id: Optional[int]
    driver_name: Optional[str]
    driver_mobile: Optional[str]
    vehicle_reg: Optional[str]
    assigned_at: Optional[str]

    class Config:
        from_attributes = True


class BookingListResponse(BaseModel):
    total: int
    page: int
    limit: int
    pages: int
    items: List[BookingListItem]


class TimelineEvent(BaseModel):
    event_type: str
    event_description: Optional[str]
    event_timestamp: str


class AvailableDriver(BaseModel):
    id: int
    driver_code: str
    full_name: str
    mobile: str
    status: str
    availability_status: str


class AvailableVehicle(BaseModel):
    id: int
    registration_number: str
    make: Optional[str]
    model: Optional[str]
    color: Optional[str]
    status: str
    category_name: Optional[str]
    availability_status: str


class AssignmentInfo(BaseModel):
    assignment_id: int
    assigned_at: Optional[str]
    assignment_type: Optional[str]
    driver_id: Optional[int]
    driver_name: Optional[str]
    driver_mobile: Optional[str]
    driver_code: Optional[str]
    vehicle_id: Optional[int]
    vehicle_reg: Optional[str]
    vehicle_make: Optional[str]
    vehicle_model: Optional[str]
    vehicle_color: Optional[str]
    # Partner acceptance gate (migration 0039)
    accepted_at: Optional[str] = None
    rejected_at: Optional[str] = None
    rejection_reason_code: Optional[str] = None
    rejection_notes: Optional[str] = None
    acceptance_deadline: Optional[str] = None


class AdvanceInfo(BaseModel):
    """The live advance on this booking. Doc Ref: BRD Part 3 §45."""

    id: int
    receipt_number: str
    amount: float
    payment_mode: str
    received_by: str
    reference_note: Optional[str] = None
    status: str
    collected_by_role: str
    collected_at: Optional[str] = None


class BookingDetail(BaseModel):
    booking_number: str
    master_booking_number: str
    master_booking_id: int
    booking_status: str
    master_status: str
    trip_type: Optional[str]
    vehicle_category: Optional[str]
    pickup_location: Optional[str]
    drop_location: Optional[str]
    pickup_datetime: Optional[str]
    estimated_distance: float
    estimated_amount: float
    final_amount: float
    partner_payout: float
    city_name: Optional[str]
    journey_start_date: Optional[str]
    journey_end_date: Optional[str]
    payment_status: str
    total_amount: float
    total_paid_amount: float
    remarks: Optional[str]
    customer_name: str
    customer_mobile: Optional[str]
    customer_email: Optional[str]
    # Trip execution fields (for driver assistance panel)
    trip_start_km: Optional[float]
    trip_end_km: Optional[float]
    trip_started_at: Optional[str]
    trip_ended_at: Optional[str]
    actual_distance: Optional[float]
    payment_mode: Optional[str]
    payment_collected_by: Optional[str]
    cash_pending_at: Optional[str]
    coupon_discount: float
    advance_paid: float
    advance: Optional[AdvanceInfo] = None
    invoice_number: Optional[str]
    assignment: AssignmentInfo
    timeline: List[TimelineEvent]
    available_drivers: List[AvailableDriver]
    available_vehicles: List[AvailableVehicle]
    # Partner acceptance gate (migration 0039) — cab-level fields so the
    # booking detail page can render the Accept/Reject banner + countdown.
    acceptance_deadline: Optional[str] = None
    acceptance_status: Optional[str] = (
        None  # "PENDING" | "ACCEPTED" | "REJECTED" | "TIMEOUT" | None
    )
    pending_partner_id: Optional[int] = None
    # Offer + coupon snapshot for the accept banner / detail rows
    # (migration 0077). coupon is None when the booking has no coupon.
    offer: Optional[dict] = None
    coupon: Optional[dict] = None
    # Live commission/payout for this partner, so the offer and detail screens
    # do not show ₹0.00 until the trip is closed.
    commission_preview: Optional[float] = None
    payout_preview: Optional[float] = None


class AssignDriverRequest(BaseModel):
    driver_id: int
    vehicle_id: int


class RejectBookingRequest(BaseModel):
    """Partner rejection payload. `reason_code` must be one of the codes
    listed by GET /me/reject-reasons. `notes` is required when reason is
    OTHER, optional otherwise.
    """

    reason_code: str
    notes: Optional[str] = None


# ════════════════════════════════════════════════════════════════
# BOOKING COUNTS — GET /partners/me/bookings/counts
# Returns actionable booking counts for sidebar badge + topbar.
# Actionable = ASSIGNED (needs driver) + DRIVER_ASSIGNED + STARTED
# ════════════════════════════════════════════════════════════════


@router.get("/me/bookings/counts", tags=["Partner Bookings"])
async def get_partner_booking_counts(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns booking counts grouped by status for the sidebar badge.
    - actionable: PENDING_PARTNER_ACCEPTANCE + ASSIGNED + DRIVER_ASSIGNED + STARTED
    - pending_acceptance: PENDING_PARTNER_ACCEPTANCE only (needs partner accept/reject)
    - pending_driver: ASSIGNED only (needs driver assignment)
    - in_progress: DRIVER_ASSIGNED + STARTED
    - total_active: all non-terminal bookings

    Note: the partner only sees cabs they still hold an open offer or
    assignment for (or a finished trip they worked), so a cab that was
    reassigned away — or lost to another partner in a fan-out round — does
    not inflate these counts.
    """
    partner_id = await _resolve_partner_id(db, current_user["sub"])

    owned_ids = await _partner_owned_cab_ids(db, partner_id)

    if not owned_ids:
        return {
            "actionable": 0,
            "pending_acceptance": 0,
            "pending_driver": 0,
            "in_progress": 0,
            "total_active": 0,
        }

    rows = (
        (
            await db.execute(
                select(
                    CabBooking.booking_status, func.count(CabBooking.id).label("cnt")
                )
                .where(CabBooking.id.in_(owned_ids))
                .group_by(CabBooking.booking_status)
            )
        )
        .mappings()
        .all()
    )

    counts: dict[str, int] = {r["booking_status"]: int(r["cnt"]) for r in rows}

    pending_acceptance = counts.get("PENDING_PARTNER_ACCEPTANCE", 0)
    pending_driver = counts.get("ASSIGNED", 0)
    in_progress = counts.get("DRIVER_ASSIGNED", 0) + counts.get("STARTED", 0)
    actionable = pending_acceptance + pending_driver + in_progress
    terminal = {"COMPLETED", "SETTLED", "SETTLEMENT_PENDING", "CANCELLED"}
    total_active = sum(v for k, v in counts.items() if k not in terminal)

    return {
        "actionable": actionable,
        "pending_acceptance": pending_acceptance,
        "pending_driver": pending_driver,
        "in_progress": in_progress,
        "total_active": total_active,
    }


# ════════════════════════════════════════════════════════════════
# LIST PARTNER BOOKINGS — GET /partners/me/bookings
# Returns all cab bookings assigned to this partner's ID,
# most recent first, with optional status/trip_type filter.
# Doc Ref: Booking API §24, BRD Part 3 §42
# ════════════════════════════════════════════════════════════════


@router.get(
    "/me/bookings", response_model=BookingListResponse, tags=["Partner Bookings"]
)
async def list_partner_bookings(
    status: Optional[str] = Query(None, description="Cab booking status filter"),
    trip_type: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Return the cab bookings this partner still holds an open offer or
    assignment for (plus finished trips they worked). Cabs reassigned away,
    refused, timed out or lost to another partner in a fan-out round are not
    returned. Enriched with customer info, vehicle category, and latest driver
    assignment.
    """
    partner_id = await _resolve_partner_id(db, current_user["sub"])

    # Same ownership rule as /me/bookings/counts, so the badge and the list
    # always agree.
    assigned_cab_ids = await _partner_owned_cab_ids(db, partner_id)

    if not assigned_cab_ids:
        return BookingListResponse(total=0, page=page, limit=limit, pages=1, items=[])

    # Query cab bookings
    q = select(CabBooking).where(CabBooking.id.in_(assigned_cab_ids))
    if status:
        q = q.where(CabBooking.booking_status == status.upper())
    if trip_type:
        q = q.where(CabBooking.trip_type == trip_type.upper())

    total = (
        await db.execute(select(func.count()).select_from(q.subquery()))
    ).scalar() or 0
    offset = (page - 1) * limit
    rows = (
        (
            await db.execute(
                q.options(selectinload(CabBooking.assignments))
                .order_by(desc(CabBooking.created_at))
                .offset(offset)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )

    # Build enriched list items
    items = []
    for cb in rows:
        mb = (
            await db.execute(
                select(MasterBooking).where(MasterBooking.id == cb.master_booking_id)
            )
        ).scalar_one_or_none()

        # Customer info
        cust = cust_user = None
        if mb:
            cust = (
                await db.execute(select(Customer).where(Customer.id == mb.customer_id))
            ).scalar_one_or_none()
            if cust:
                cust_user = (
                    await db.execute(select(User).where(User.id == cust.user_id))
                ).scalar_one_or_none()

        # Vehicle category
        cat_name = None
        if cb.vehicle_category_id:
            cat = (
                await db.execute(
                    select(VehicleCategory).where(
                        VehicleCategory.id == cb.vehicle_category_id
                    )
                )
            ).scalar_one_or_none()
            cat_name = cat.category_name if cat else None

        # Latest assignment for this partner. We keep closed (historical) rows
        # visible so the detail page can show the full history; the active row
        # is just whichever is most recent.
        latest = None
        partner_assigns = [
            a for a in (cb.assignments or []) if a.partner_id == partner_id
        ]
        if partner_assigns:
            latest = sorted(partner_assigns, key=lambda a: a.assigned_at, reverse=True)[
                0
            ]

        driver_id = driver_name = driver_mobile = vehicle_reg = None
        assigned_at = None
        if latest:
            assigned_at = latest.assigned_at.isoformat() if latest.assigned_at else None
            if latest.driver_id:
                driver_id = latest.driver_id
                drv = (
                    await db.execute(
                        select(Driver).where(Driver.id == latest.driver_id)
                    )
                ).scalar_one_or_none()
                if drv:
                    driver_name = drv.full_name
                    driver_mobile = drv.mobile
            if latest.vehicle_id:
                veh = (
                    await db.execute(
                        select(Vehicle).where(Vehicle.id == latest.vehicle_id)
                    )
                ).scalar_one_or_none()
                vehicle_reg = veh.registration_number if veh else None

        items.append(
            BookingListItem(
                booking_number=cb.booking_number,
                master_booking_number=mb.booking_number if mb else "",
                master_booking_id=mb.id if mb else 0,
                booking_status=cb.booking_status,
                trip_type=cb.trip_type,
                pickup_location=cb.pickup_location,
                drop_location=cb.drop_location,
                pickup_datetime=(
                    cb.pickup_datetime.isoformat() if cb.pickup_datetime else None
                ),
                journey_start_date=(
                    mb.journey_start_date.isoformat()
                    if mb and mb.journey_start_date
                    else None
                ),
                amount=float(cb.estimated_amount or 0),
                final_amount=(
                    float(cb.final_amount) if cb.final_amount is not None else None
                ),
                actual_distance=(
                    float(cb.actual_distance)
                    if cb.actual_distance is not None
                    else None
                ),
                partner_payout=float(cb.partner_payout or 0),
                customer_name=cust.full_name if cust else "—",
                customer_mobile=cust_user.mobile_number if cust_user else None,
                vehicle_category=cat_name,
                driver_id=driver_id,
                driver_name=driver_name,
                driver_mobile=driver_mobile,
                vehicle_reg=vehicle_reg,
                assigned_at=assigned_at,
            )
        )

    return BookingListResponse(
        total=total,
        page=page,
        limit=limit,
        pages=math.ceil(total / limit) if total else 1,
        items=items,
    )


# ════════════════════════════════════════════════════════════════
# BOOKING DETAIL — GET /partners/me/bookings/{booking_number}
# Returns full cab booking detail + available drivers & vehicles
# Doc Ref: Booking API §17, BRD Part 3 §42
# ════════════════════════════════════════════════════════════════


@router.get(
    "/me/bookings/{booking_number}",
    response_model=BookingDetail,
    tags=["Partner Bookings"],
)
async def get_partner_booking_detail(
    booking_number: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    response: Response = None,
):
    """
    Full detail for a cab booking assigned to this partner.
    Includes timeline, latest assignment, and available driver/vehicle lists.
    """
    partner_id = await _resolve_partner_id(db, current_user["sub"])

    # Fetch the cab booking
    cb = (
        await db.execute(
            select(CabBooking)
            .options(
                selectinload(CabBooking.assignments),
            )
            .where(CabBooking.booking_number == booking_number)
        )
    ).scalar_one_or_none()
    if not cb:
        raise HTTPException(404, "Cab booking not found.")

    # Confirm partner owns this booking (any historical row counts; the detail
    # page surfaces the full handover timeline).
    partner_assigns = [a for a in (cb.assignments or []) if a.partner_id == partner_id]
    if not partner_assigns:
        raise HTTPException(403, "You are not assigned to this booking.")

    # Master booking
    mb = (
        await db.execute(
            select(MasterBooking)
            .options(selectinload(MasterBooking.timelines))
            .where(MasterBooking.id == cb.master_booking_id)
        )
    ).scalar_one_or_none()

    # Customer
    cust = cust_user = None
    if mb:
        cust = (
            await db.execute(select(Customer).where(Customer.id == mb.customer_id))
        ).scalar_one_or_none()
        if cust:
            cust_user = (
                await db.execute(select(User).where(User.id == cust.user_id))
            ).scalar_one_or_none()

    # City
    city_name = None
    if mb and mb.city_id:
        city = (
            await db.execute(select(City).where(City.id == mb.city_id))
        ).scalar_one_or_none()
        city_name = city.name if city else None

    # Vehicle category
    cat_name = None
    if cb.vehicle_category_id:
        cat = (
            await db.execute(
                select(VehicleCategory).where(
                    VehicleCategory.id == cb.vehicle_category_id
                )
            )
        ).scalar_one_or_none()
        cat_name = cat.category_name if cat else None

    # Latest assignment for this partner — prefer the active one (closed_at IS
    # NULL) so a handover doesn't leave the partner portal surfacing closed rows,
    # but fall back to the most recent assignment overall once the trip is closed
    # (close-trip sets closed_at, which would otherwise make this list empty).
    open_assigns = [a for a in partner_assigns if a.closed_at is None]
    latest_assign = sorted(
        open_assigns if open_assigns else partner_assigns,
        key=lambda a: a.assigned_at,
        reverse=True,
    )[0]

    driver_name = driver_mobile = driver_code = None
    vehicle_reg = vehicle_make = vehicle_model = vehicle_color = None

    if latest_assign.driver_id:
        drv = (
            await db.execute(select(Driver).where(Driver.id == latest_assign.driver_id))
        ).scalar_one_or_none()
        if drv:
            driver_name = drv.full_name
            driver_mobile = drv.mobile
            driver_code = drv.driver_code

    if latest_assign.vehicle_id:
        veh = (
            await db.execute(
                select(Vehicle).where(Vehicle.id == latest_assign.vehicle_id)
            )
        ).scalar_one_or_none()
        if veh:
            vehicle_reg = veh.registration_number
            vehicle_make = veh.vehicle_brand
            vehicle_model = veh.vehicle_model
            vehicle_color = getattr(veh, "color", None)

    # Timeline from master booking
    timeline_events = []
    if mb and mb.timelines:
        for t in sorted(mb.timelines, key=lambda x: x.event_timestamp, reverse=True):
            timeline_events.append(
                TimelineEvent(
                    event_type=t.event_type or "",
                    event_description=t.event_description,
                    event_timestamp=t.event_timestamp.isoformat(),
                )
            )

    # Available drivers for this partner (APPROVED/ACTIVE, not already on active trip)
    active_driver_ids_q = (
        select(CabBookingAssignment.driver_id)
        .join(CabBooking, CabBooking.id == CabBookingAssignment.cab_booking_id)
        .where(
            CabBooking.booking_status.in_(["ASSIGNED", "DRIVER_ASSIGNED", "STARTED"]),
            CabBookingAssignment.driver_id.is_not(None),
        )
    )
    active_driver_ids = set((await db.execute(active_driver_ids_q)).scalars().all())

    drivers_q = (
        select(Driver)
        .where(
            and_(
                Driver.partner_id == partner_id,
                Driver.status.in_(["APPROVED", "ACTIVE"]),
            )
        )
        .order_by(Driver.full_name)
    )
    drivers = (await db.execute(drivers_q)).scalars().all()

    available_drivers = []
    for d in drivers:
        avail = (
            await db.execute(
                select(DriverAvailability).where(DriverAvailability.driver_id == d.id)
            )
        ).scalar_one_or_none()
        avail_status = avail.availability_status if avail else "OFFLINE"
        available_drivers.append(
            AvailableDriver(
                id=d.id,
                driver_code=d.driver_code,
                full_name=d.full_name,
                mobile=d.mobile,
                status=d.status,
                availability_status=(
                    "BUSY" if d.id in active_driver_ids else avail_status
                ),
            )
        )

    # Available vehicles for this partner (APPROVED/ACTIVE, matching category if set)
    active_vehicle_ids_q = (
        select(CabBookingAssignment.vehicle_id)
        .join(CabBooking, CabBooking.id == CabBookingAssignment.cab_booking_id)
        .where(
            CabBooking.booking_status.in_(["ASSIGNED", "DRIVER_ASSIGNED", "STARTED"]),
            CabBookingAssignment.vehicle_id.is_not(None),
        )
    )
    active_vehicle_ids = set((await db.execute(active_vehicle_ids_q)).scalars().all())

    veh_q = select(Vehicle).where(
        and_(
            Vehicle.partner_id == partner_id, Vehicle.status.in_(["APPROVED", "ACTIVE"])
        )
    )
    if cb.vehicle_category_id:
        veh_q = veh_q.where(Vehicle.vehicle_category_id == cb.vehicle_category_id)
    vehicles = (
        (await db.execute(veh_q.order_by(Vehicle.registration_number))).scalars().all()
    )

    available_vehicles = []
    for v in vehicles:
        vc_name = None
        if v.vehicle_category_id:
            vc = (
                await db.execute(
                    select(VehicleCategory).where(
                        VehicleCategory.id == v.vehicle_category_id
                    )
                )
            ).scalar_one_or_none()
            vc_name = vc.category_name if vc else None
        available_vehicles.append(
            AvailableVehicle(
                id=v.id,
                registration_number=v.registration_number,
                make=v.vehicle_brand,
                model=v.vehicle_model,
                color=getattr(v, "color", None),
                status="BUSY" if v.id in active_vehicle_ids else v.status,
                category_name=vc_name,
                availability_status=(
                    "BUSY" if v.id in active_vehicle_ids else "AVAILABLE"
                ),
            )
        )

    # Coupon discount (from coupon_usages table, consistent with trip-assist endpoints)
    from sqlalchemy import func as _func_d
    from app.modules.admin.coupon_models import CouponUsage as _CouponUsage_d

    coupon_q = await db.execute(
        select(_func_d.sum(_CouponUsage_d.discount_applied)).where(
            _CouponUsage_d.master_booking_id == cb.master_booking_id
        )
    )
    coupon_discount_val = float(coupon_q.scalar() or 0)

    # Offer + coupon snapshot for the accept banner (migration 0077).
    offer_info = None
    if getattr(cb, "offer_id", None):
        orow = (
            (
                await db.execute(
                    text("SELECT title, slug, image_url FROM offers WHERE id = :oid"),
                    {"oid": cb.offer_id},
                )
            )
            .mappings()
            .first()
        )
        if orow:
            offer_info = dict(orow)
    coupon_info = None
    crow = (
        (
            await db.execute(
                text(
                    """
                    SELECT co.coupon_code, cu.coupon_type, cu.discount_applied,
                           cu.partner_share, cu.platform_share
                    FROM coupon_usages cu JOIN coupons co ON co.id = cu.coupon_id
                    WHERE cu.cab_booking_id = :cbid
                    """
                ),
                {"cbid": cb.id},
            )
        )
        .mappings()
        .first()
    )
    if crow:
        coupon_info = {
            "code": crow["coupon_code"],
            "type": crow["coupon_type"],
            "discount_amount": float(crow["discount_applied"]),
            "partner_share": float(crow["partner_share"]),
            "platform_share": float(crow["platform_share"]),
        }

    # Advance comes from advance_payments, not total_paid_amount — that field is
    # a running "paid so far" total and is overwritten at final payment. The net
    # is what still counts against the fare; a refunded part of it does not.
    advance_row = await advance_service.get_active_advance(db, cb.id)
    advance_paid_val = float(advance_row["net_amount"]) if advance_row else 0.0
    advance_summary_val = advance_service.advance_summary(advance_row)

    # Live payout preview. Before close, cab_bookings.partner_payout is still
    # zero, and showing that as "Your payout" told partners they would earn
    # nothing. Resolve the same rule the close will use instead.
    preview_fare = float(cb.final_amount or cb.estimated_amount or 0)
    payout_preview = float(cb.partner_payout or 0)
    if payout_preview <= 0 and preview_fare > 0:
        from app.modules.admin.services import CommissionService
        from app.modules.booking.services.settlement_math import (
            compute_close_economics,
        )

        preview_rule = await CommissionService.resolve(
            db,
            city_id=mb.city_id if mb else None,
            service_type="CAB",
            for_date=(
                cb.pickup_datetime.date() if cb.pickup_datetime is not None else None
            ),
            partner_id=partner_id,
        )
        payout_preview = float(
            compute_close_economics(
                final_amount=preview_fare, commission=preview_rule
            ).partner_payout
        )
    commission_preview = max(preview_fare - payout_preview, 0.0)

    # Prevent browser from caching booking detail — payment/invoice state must always be fresh
    if response is not None:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"

    return BookingDetail(
        booking_number=cb.booking_number,
        master_booking_number=mb.booking_number if mb else "",
        master_booking_id=mb.id if mb else 0,
        booking_status=cb.booking_status,
        master_status=mb.booking_status if mb else "",
        trip_type=cb.trip_type,
        vehicle_category=cat_name,
        pickup_location=cb.pickup_location,
        drop_location=cb.drop_location,
        pickup_datetime=cb.pickup_datetime.isoformat() if cb.pickup_datetime else None,
        estimated_distance=float(cb.estimated_distance or 0),
        estimated_amount=float(cb.estimated_amount or 0),
        final_amount=float(cb.final_amount or 0),
        partner_payout=float(cb.partner_payout or 0),
        city_name=city_name,
        journey_start_date=(
            mb.journey_start_date.isoformat() if mb and mb.journey_start_date else None
        ),
        journey_end_date=(
            mb.journey_end_date.isoformat() if mb and mb.journey_end_date else None
        ),
        payment_status=mb.payment_status if mb else "",
        total_amount=float(mb.total_amount or 0) if mb else 0,
        total_paid_amount=float(mb.total_paid_amount or 0) if mb else 0,
        remarks=mb.remarks if mb else None,
        customer_name=cust.full_name if cust else "—",
        customer_mobile=cust_user.mobile_number if cust_user else None,
        customer_email=cust_user.email if cust_user else None,
        # Trip execution fields
        trip_start_km=float(cb.trip_start_km) if cb.trip_start_km is not None else None,
        trip_end_km=float(cb.trip_end_km) if cb.trip_end_km is not None else None,
        trip_started_at=cb.trip_started_at.isoformat() if cb.trip_started_at else None,
        trip_ended_at=cb.trip_ended_at.isoformat() if cb.trip_ended_at else None,
        actual_distance=(
            float(cb.actual_distance) if cb.actual_distance is not None else None
        ),
        payment_mode=cb.payment_mode,
        payment_collected_by=cb.payment_collected_by,
        cash_pending_at=cb.cash_pending_at,
        coupon_discount=coupon_discount_val,
        commission_preview=commission_preview,
        payout_preview=payout_preview,
        offer=offer_info,
        coupon=coupon_info,
        advance_paid=advance_paid_val,
        advance=AdvanceInfo(**advance_summary_val) if advance_summary_val else None,
        invoice_number=cb.invoice_number,
        assignment=AssignmentInfo(
            assignment_id=latest_assign.id,
            assigned_at=(
                latest_assign.assigned_at.isoformat()
                if latest_assign.assigned_at
                else None
            ),
            assignment_type=latest_assign.assignment_type,
            driver_id=latest_assign.driver_id,
            driver_name=driver_name,
            driver_mobile=driver_mobile,
            driver_code=driver_code,
            vehicle_id=latest_assign.vehicle_id,
            vehicle_reg=vehicle_reg,
            vehicle_make=vehicle_make,
            vehicle_model=vehicle_model,
            vehicle_color=vehicle_color,
            # Partner acceptance gate (migration 0039)
            accepted_at=(
                latest_assign.accepted_at.isoformat()
                if latest_assign.accepted_at
                else None
            ),
            rejected_at=(
                latest_assign.rejected_at.isoformat()
                if latest_assign.rejected_at
                else None
            ),
            rejection_reason_code=latest_assign.rejection_reason_code,
            rejection_notes=latest_assign.rejection_notes,
            acceptance_deadline=(
                latest_assign.acceptance_deadline.isoformat()
                if latest_assign.acceptance_deadline
                else None
            ),
        ),
        # Cab-level acceptance fields — duplicated from the cab row so the
        # partner detail page can render countdown/status without joining.
        acceptance_deadline=(
            cb.acceptance_deadline.isoformat() if cb.acceptance_deadline else None
        ),
        acceptance_status=(
            "PENDING"
            if cb.booking_status == "PENDING_PARTNER_ACCEPTANCE"
            else (
                "ACCEPTED"
                if latest_assign.accepted_at is not None
                else (
                    "REJECTED"
                    if latest_assign.rejected_at is not None
                    else (
                        "TIMEOUT"
                        if latest_assign.rejection_reason_code == "TIMEOUT"
                        else None
                    )
                )
            )
        ),
        pending_partner_id=cb.pending_partner_id,
        timeline=timeline_events,
        available_drivers=available_drivers,
        available_vehicles=available_vehicles,
    )


# ════════════════════════════════════════════════════════════════
# PARTNER ACCEPTANCE / REJECTION
# Doc Ref: BRD Part 3 §42 — Driver Assignment after partner acceptance
#
# After admin assigns a cab booking the partner gets a 10-minute
# window to accept or reject. Accept flips the cab to ASSIGNED (the
# status the rest of the partner workflow already understands).
# Reject returns the cab to PENDING_ASSIGNMENT so admin can pick a
# different partner.
#
# Both endpoints are scoped to the latest assignment for this partner;
# if the admin has reassigned the cab away, the partner's accept/reject
# attempt is rejected with 410 Gone.
# ════════════════════════════════════════════════════════════════


@router.post(
    "/me/bookings/{booking_number}/accept",
    tags=["Partner Bookings"],
)
async def partner_accept_booking(
    booking_number: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Partner accepts an admin-assigned cab booking.

    Flips cab.booking_status from PENDING_PARTNER_ACCEPTANCE to ASSIGNED,
    stamps accepted_at on the latest assignment row, and clears the
    acceptance deadline / pending partner pointer on the cab.

    Returns 410 Gone if the acceptance window has already expired (the
    sweeper would have moved it back by now, but guard explicitly).
    """
    partner_id = await _resolve_partner_id(db, current_user["sub"])
    # Serialize against rejection, admin reassignment and the timeout worker
    # BEFORE loading assignments or testing the current offer.
    await db.execute(
        select(CabBooking)
        .options(selectinload(CabBooking.assignments))
        .where(CabBooking.booking_number == booking_number.strip().upper())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    _, cb, partner_assigns = await _get_partner_cab_booking(
        db, booking_number, partner_id
    )

    # Status guard
    if cb.booking_status != "PENDING_PARTNER_ACCEPTANCE":
        raise HTTPException(
            400,
            f"Cannot accept: booking is '{cb.booking_status}'. "
            "Acceptance is only valid when status is PENDING_PARTNER_ACCEPTANCE.",
        )

    # Deadline guard
    now = datetime.now(timezone.utc)
    if cb.acceptance_deadline is None or cb.acceptance_deadline <= now:
        raise HTTPException(
            410,
            f"Acceptance window has expired (deadline {cb.acceptance_deadline}). "
            "Please refresh — admin will reassign.",
        )

    # This partner's own live offer. An auto-assign round puts several partners'
    # rows open at the same time and leaves pending_partner_id NULL, so the rows
    # — not the single pointer column — are what says who is being asked.
    latest = _current_offer_row(cb, partner_id)
    if latest is None:
        raise HTTPException(410, "This offer is no longer current. Please refresh.")

    from app.modules.booking.services.coupon_dispatch import (
        ensure_coupon_partner_eligible,
    )

    await ensure_coupon_partner_eligible(db, cb, partner_id)
    latest.accepted_at = now
    cb.booking_status = "ASSIGNED"
    cb.partner_responded_at = now
    cb.acceptance_deadline = None
    cb.pending_partner_id = None

    # The other partners in the round never answered — they were simply beaten
    # to the trip. Closing their rows is what drops their popups; the reason
    # code says so and is deliberately not recorded as a refusal.
    from app.modules.booking.services.auto_assign import close_open_offers
    from app.modules.partner.constants import (
        SYSTEM_REJECT_REASON_ACCEPTED_BY_ANOTHER,
    )

    answered_elsewhere = await close_open_offers(
        db,
        cb.id,
        reason=SYSTEM_REJECT_REASON_ACCEPTED_BY_ANOTHER,
        now=now,
        exclude_partner_id=partner_id,
        note=f"Partner {partner_id} accepted the trip first.",
    )
    other_partner_ids = [int(pid) for pid in answered_elsewhere]

    await _log_timeline(
        db,
        cb.master_booking_id,
        "PARTNER_ACCEPTED",
        f"Partner accepted cab {cb.booking_number}. Awaiting driver assignment."
        + (
            f" {len(answered_elsewhere)} simultaneous offer(s) closed as accepted "
            "by another partner."
            if answered_elsewhere
            else ""
        ),
    )
    # Notification dispatch may commit internally. Finish the lifecycle first.
    await db.commit()

    # ── Realtime: notify any other open partner tabs (Doc Ref: BRD Part 7 §155) ──
    try:
        from app.modules.notification.realtime import manager as _rt
        from uuid import UUID as _UUID

        await _rt.send_to_user(
            _UUID(current_user["sub"]),
            {
                "event": "BOOKING_PARTNER_RESPONDED",
                "data": {
                    "cab_booking_number": cb.booking_number,
                    "master_booking_id": cb.master_booking_id,
                    "decision": "ACCEPTED",
                    "cab_status": "ASSIGNED",
                },
            },
        )
        # The partners that lost this trip in a fan-out round still have a
        # popup open on their screen — tell each of them it is over.
        if other_partner_ids:
            from app.modules.partner.models import Partner as _Partner

            nudged = (
                await db.execute(
                    select(_Partner.id, _Partner.user_id).where(
                        _Partner.id.in_(other_partner_ids)
                    )
                )
            ).all()
            for _pid, partner_user in nudged:
                if partner_user is None:
                    continue
                await _rt.send_to_user(
                    partner_user,
                    {
                        "event": "BOOKING_PARTNER_RESPONDED",
                        "data": {
                            "cab_booking_number": cb.booking_number,
                            "master_booking_id": cb.master_booking_id,
                            "decision": "ACCEPTED_BY_ANOTHER",
                            "cab_status": "ASSIGNED",
                        },
                    },
                )
        # Admin-side refresh nudge — admin tabs subscribed to the
        # booking channel pick this up and refetch.
        await _rt.broadcast(
            {
                "event": "BOOKING_ADMIN_REFRESH",
                "data": {
                    "cab_booking_number": cb.booking_number,
                    "master_booking_id": cb.master_booking_id,
                    "new_status": "ASSIGNED",
                    "reason": "PARTNER_ACCEPTED",
                },
            }
        )
    except Exception as _ws_exc:  # pragma: no cover
        import logging as _log

        _log.getLogger("waytero.partner").warning(
            "partner_accept.ws_notify_failed err=%s", _ws_exc
        )

    await _notify_booking_updated(
        db,
        service_type="CAB",
        master_booking_id=cb.master_booking_id,
        service_id=cb.id,
        booking_number=cb.booking_number,
        service_status="ASSIGNED",
        action="PARTNER_ACCEPTED",
        partner_ids=[partner_id],
    )

    return {
        "success": True,
        "message": "Booking accepted",
        "cab_status": "ASSIGNED",
        "accepted_at": now.isoformat(),
    }


@router.post(
    "/me/bookings/{booking_number}/reject",
    tags=["Partner Bookings"],
)
async def partner_reject_booking(
    booking_number: str,
    payload: RejectBookingRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Partner rejects an admin-assigned cab booking.

    Required: reason_code (one of REJECT_REASON_CODES).
    Optional: notes — REQUIRED when reason_code is "OTHER".

    Returns the cab to PENDING_ASSIGNMENT so admin can reassign.
    """
    from app.modules.partner.constants import REJECT_REASON_CODES
    from app.modules.booking.services.coupon_dispatch import (
        cancel_if_coupon_exhausted,
        record_coupon_response_availability,
    )

    partner_id = await _resolve_partner_id(db, current_user["sub"])
    await db.execute(
        select(CabBooking)
        .options(selectinload(CabBooking.assignments))
        .where(CabBooking.booking_number == booking_number.strip().upper())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    mb, cb, partner_assigns = await _get_partner_cab_booking(
        db, booking_number, partner_id
    )

    if cb.booking_status != "PENDING_PARTNER_ACCEPTANCE":
        raise HTTPException(
            400,
            f"Cannot reject: booking is '{cb.booking_status}'. "
            "Rejection is only valid when status is PENDING_PARTNER_ACCEPTANCE.",
        )

    if payload.reason_code not in REJECT_REASON_CODES:
        raise HTTPException(
            400,
            f"Unknown reject reason '{payload.reason_code}'. "
            f"Valid: {', '.join(sorted(REJECT_REASON_CODES))}",
        )

    notes = (payload.notes or "").strip()
    if payload.reason_code == "OTHER" and not notes:
        raise HTTPException(400, "notes is required when reason_code is OTHER.")

    now = datetime.now(timezone.utc)
    # This partner's own live offer row(s). In a fan-out round several partners
    # hold an offer at once and pending_partner_id is NULL, so the rows decide
    # who may answer — a partner whose offer was already closed or answered
    # elsewhere gets 410 and stops seeing the buttons.
    latest = _current_offer_row(cb, partner_id)
    if latest is None:
        raise HTTPException(410, "This offer is no longer current. Please refresh.")
    if cb.acceptance_deadline is None or cb.acceptance_deadline <= now:
        # An expired offer is a timeout, never evidence of a human refusal.
        raise HTTPException(410, "Acceptance window has expired. Please refresh.")

    await record_coupon_response_availability(db, cb, latest)
    latest.rejected_at = now
    latest.rejection_reason_code = payload.reason_code
    latest.rejection_notes = notes or None
    latest.closed_at = now
    latest.close_reason = "PARTNER_REJECTED"
    # The chain below reads the assignment table with SQL; the refusal has to be
    # visible to it or the round would look still-open.
    await db.flush()

    # Who gets asked next is the chain's decision, not this endpoint's:
    # other live offers in the round keep the booking pending, auto-assign
    # publishes the next group, and with the switch off the cab simply goes
    # back to the admin queue like it always did.
    from app.modules.booking.services.auto_assign import advance_after_offers_closed

    outcome, _offered = await advance_after_offers_closed(
        db,
        cb,
        city_id=mb.city_id,
        now=now,
        reason_for_next_round=(
            f"partner {partner_id} declined ({payload.reason_code})"
        ),
    )
    await db.refresh(cb)
    cancelled = await cancel_if_coupon_exhausted(db, cb)

    label = payload.reason_code
    notes_part = f" | notes: {notes}" if notes else ""
    await _log_timeline(
        db,
        mb.id,
        "PARTNER_REJECTED",
        f"Partner rejected cab {cb.booking_number}. Reason: {label}{notes_part}. "
        f"Cab status: {cb.booking_status}.",
    )
    await db.commit()

    # ── Realtime: notify any other open partner tabs (Doc Ref: BRD Part 7 §155) ──
    try:
        from app.modules.notification.realtime import manager as _rt
        from uuid import UUID as _UUID

        await _rt.send_to_user(
            _UUID(current_user["sub"]),
            {
                "event": "BOOKING_PARTNER_RESPONDED",
                "data": {
                    "cab_booking_number": cb.booking_number,
                    "master_booking_id": mb.id,
                    "decision": "REJECTED",
                    "reason_code": payload.reason_code,
                    "cab_status": cb.booking_status,
                },
            },
        )
        await _rt.broadcast(
            {
                "event": "BOOKING_ADMIN_REFRESH",
                "data": {
                    "cab_booking_number": cb.booking_number,
                    "master_booking_id": mb.id,
                    "new_status": cb.booking_status,
                    "reason": "PARTNER_REJECTED",
                    "rejection_reason_code": payload.reason_code,
                },
            }
        )
    except Exception as _ws_exc:  # pragma: no cover
        import logging as _log

        _log.getLogger("waytero.partner").warning(
            "partner_reject.ws_notify_failed err=%s", _ws_exc
        )

    await _notify_booking_updated(
        db,
        service_type="CAB",
        master_booking_id=mb.id,
        service_id=cb.id,
        booking_number=cb.booking_number,
        service_status=cb.booking_status,
        action="PARTNER_REJECTED",
        partner_ids=[partner_id],
    )

    return {
        "success": True,
        "message": (
            "Booking cancelled; all eligible coupon partners declined or timed out"
            if cancelled
            else (
                "Booking rejected; the trip is still being offered to partners"
                if cb.booking_status == "PENDING_PARTNER_ACCEPTANCE"
                else "Booking rejected; returned to PENDING_ASSIGNMENT"
            )
        ),
        "cab_status": cb.booking_status,
        # What the offer chain decided after this refusal: WAITING means other
        # partners in the round are still being asked, NEXT_ROUND means a new
        # group was asked, FOR_HUMAN / EXHAUSTED mean the queue is the admin's.
        "chain_outcome": outcome,
        "rejected_at": now.isoformat(),
        "reason_code": payload.reason_code,
    }


@router.get(
    "/me/reject-reasons",
    tags=["Partner Bookings"],
)
async def list_reject_reasons():
    """
    Return the partner-facing reject reason catalogue. Static — no DB.
    Mirrors the codes validated by POST /me/bookings/{bn}/reject.
    """
    from app.modules.partner.constants import REJECT_REASONS

    return {"items": REJECT_REASONS}


# ════════════════════════════════════════════════════════════════
# ASSIGN DRIVER — POST /partners/me/bookings/{booking_number}/assign-driver
# Partner assigns their own driver + vehicle to the cab booking.
# Doc Ref: Booking API §17, BRD Part 3 §42
# Guard: cab must be ASSIGNED (partner already set), not STARTED/COMPLETED
# Guard: driver and vehicle must belong to this partner and be APPROVED/ACTIVE
# ════════════════════════════════════════════════════════════════


@router.post(
    "/me/bookings/{booking_number}/assign-driver",
    tags=["Partner Bookings"],
)
async def partner_assign_driver(
    booking_number: str,
    payload: AssignDriverRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Partner assigns their own driver + vehicle to a cab booking.
    - cab must be status ASSIGNED (partner already selected by admin)
    - driver must be APPROVED/ACTIVE and belong to this partner
    - vehicle must be APPROVED/ACTIVE and belong to this partner
    - vehicle_category_id of vehicle must match cab booking (soft check, warn only)
    Updates cab booking status to DRIVER_ASSIGNED.
    Logs timeline event.
    Doc Ref: BRD Part 3 §42, Booking API §17
    """
    partner_id = await _resolve_partner_id(db, current_user["sub"])

    # Fetch cab booking
    cb = (
        await db.execute(
            select(CabBooking)
            .options(selectinload(CabBooking.assignments))
            .where(CabBooking.booking_number == booking_number)
        )
    ).scalar_one_or_none()
    if not cb:
        raise HTTPException(404, "Cab booking not found.")

    # Ownership check — must be the partner on the active assignment. A driver
    # decline or offer expiry closes the row but does not move the booking away
    # from the partner, so that row is reopened when they assign a replacement.
    partner_assigns = [
        a
        for a in (cb.assignments or [])
        if a.partner_id == partner_id and a.closed_at is None
    ]
    if not partner_assigns:
        reclaimable = [
            a
            for a in (cb.assignments or [])
            if a.partner_id == partner_id
            and a.close_reason in ("DRIVER_DECLINED", "OFFER_EXPIRED")
        ]
        if reclaimable and cb.booking_status in ("ASSIGNED", "DRIVER_ASSIGNED"):
            partner_assigns = [max(reclaimable, key=lambda a: (a.assigned_at, a.id))]
        else:
            raise HTTPException(
                410,
                "This booking is no longer with you — it was handed over to "
                "another partner after a vehicle breakdown.",
            )

    # Status guard — can only assign driver when status is ASSIGNED
    if cb.booking_status not in ("ASSIGNED", "DRIVER_ASSIGNED"):
        raise HTTPException(
            400,
            f"Cannot assign driver: booking is '{cb.booking_status}'. "
            "Booking must be in ASSIGNED or DRIVER_ASSIGNED status.",
        )

    # Driver guard
    driver = (
        await db.execute(select(Driver).where(Driver.id == payload.driver_id))
    ).scalar_one_or_none()
    if not driver:
        raise HTTPException(404, "Driver not found.")
    if driver.partner_id != partner_id:
        raise HTTPException(400, "Driver does not belong to your fleet.")
    if driver.status not in ("APPROVED", "ACTIVE"):
        raise HTTPException(
            400,
            f"Driver is not eligible (status: {driver.status}). Must be APPROVED or ACTIVE.",
        )

    # Expire this driver's unanswered offers before checking busy state. An
    # offer that timed out is not a live commitment, and leaving the row open
    # would both block the next assignment and violate the partial unique index.
    await db.execute(
        text(
            """
            UPDATE cab_bookings cb
               SET booking_status = 'ASSIGNED',
                   needs_attention = 'DRIVER_OFFER_EXPIRED',
                   updated_at = NOW()
              FROM cab_booking_assignments a
             WHERE a.cab_booking_id = cb.id
               AND a.driver_id = :did
               AND a.closed_at IS NULL
               AND a.offer_status = 'PENDING'
               AND a.offer_expires_at IS NOT NULL
               AND a.offer_expires_at < NOW()
               AND cb.booking_status = 'DRIVER_ASSIGNED'
            """
        ),
        {"did": payload.driver_id},
    )
    await db.execute(
        text(
            """
            UPDATE cab_booking_assignments
               SET offer_status = 'EXPIRED', closed_at = NOW(),
                   close_reason = 'OFFER_EXPIRED'
             WHERE driver_id = :did
               AND closed_at IS NULL
               AND offer_status = 'PENDING'
               AND offer_expires_at IS NOT NULL
               AND offer_expires_at < NOW()
            """
        ),
        {"did": payload.driver_id},
    )

    # One live assignment per driver. The partial unique index is the final
    # guarantee; checking here lets the partner portal explain why rather than
    # surfacing an IntegrityError. Exclude this booking's own row so changing
    # the vehicle on the same assignment stays allowed.
    current_assignment = next(
        (
            a
            for a in (cb.assignments or [])
            if a.partner_id == partner_id and a.closed_at is None
        ),
        None,
    )
    busy = (
        await db.execute(
            select(CabBookingAssignment.id).where(
                CabBookingAssignment.driver_id == payload.driver_id,
                CabBookingAssignment.closed_at.is_(None),
                CabBookingAssignment.offer_status.in_(("PENDING", "ACCEPTED")),
                CabBookingAssignment.id
                != (current_assignment.id if current_assignment else -1),
            )
        )
    ).first()
    if busy is not None:
        raise HTTPException(
            409,
            "This driver already has a live booking or an unanswered offer. "
            "Wait for it to finish, expire or be declined before assigning another.",
        )

    # Vehicle guard
    vehicle = (
        await db.execute(select(Vehicle).where(Vehicle.id == payload.vehicle_id))
    ).scalar_one_or_none()
    if not vehicle:
        raise HTTPException(404, "Vehicle not found.")
    if vehicle.partner_id != partner_id:
        raise HTTPException(400, "Vehicle does not belong to your fleet.")
    if vehicle.status not in ("APPROVED", "ACTIVE"):
        raise HTTPException(
            400,
            f"Vehicle is not eligible (status: {vehicle.status}). Must be APPROVED or ACTIVE.",
        )

    # Update the active assignment (closed_at IS NULL) so a prior handover
    # row is never mutated.
    open_assigns = [a for a in partner_assigns if a.closed_at is None]
    latest_assign = max(
        open_assigns or partner_assigns,
        key=lambda a: (a.assigned_at, a.id),
    )
    latest_assign.driver_id = payload.driver_id
    latest_assign.vehicle_id = payload.vehicle_id
    # A (re)assignment starts a fresh driver-side offer. The partner's own
    # acceptance is `accepted_at`, which is deliberately left untouched — the
    # driver's decision is a separate fact.
    offer_now = datetime.now(timezone.utc)
    latest_assign.offer_status = "PENDING"
    latest_assign.offered_at = offer_now
    latest_assign.offer_expires_at = offer_now + timedelta(seconds=60)
    latest_assign.driver_accepted_at = None
    latest_assign.driver_declined_at = None
    latest_assign.driver_decline_reason = None
    latest_assign.driver_decline_notes = None
    latest_assign.closed_at = None
    latest_assign.close_reason = None

    # Advance cab booking status
    cb.booking_status = "DRIVER_ASSIGNED"

    # Log to master booking timeline
    await _log_timeline(
        db,
        cb.master_booking_id,
        "DRIVER_ASSIGNED",
        f"Partner assigned driver '{driver.full_name}' and vehicle '{vehicle.registration_number}' to cab {cb.booking_number}.",
    )
    # get_db auto-commits on success.

    await _notify_booking_updated(
        db,
        service_type="CAB",
        master_booking_id=cb.master_booking_id,
        service_id=cb.id,
        booking_number=cb.booking_number,
        service_status="DRIVER_ASSIGNED",
        action="ASSIGN_DRIVER",
        partner_ids=[partner_id],
    )

    # A real push to the driver, not just the partner portal refresh. The app
    # counts down the 60-second offer window from this timestamp.
    try:
        from app.modules.notification.services.booking_notifications import (
            driver_assignment_offered,
        )

        await driver_assignment_offered(
            db,
            driver_id=driver.id,
            partner_id=partner_id,
            master_booking_id=cb.master_booking_id,
            cab_booking_number=cb.booking_number,
            pickup_location=cb.pickup_location,
            drop_location=cb.drop_location,
            pickup_datetime=(
                cb.pickup_datetime.isoformat() if cb.pickup_datetime else None
            ),
            estimated_distance_km=(
                float(cb.estimated_distance) if cb.estimated_distance else None
            ),
            estimated_amount=(
                float(cb.estimated_amount) if cb.estimated_amount else None
            ),
            expires_at_iso=latest_assign.offer_expires_at.isoformat(),
        )
    except Exception:  # pragma: no cover - notification must never block assignment
        pass

    return {
        "success": True,
        "message": (
            "Driver and vehicle assigned. The driver has 60 seconds to accept "
            "in the WayTero Partner Driver app."
        ),
        "cab_status": "DRIVER_ASSIGNED",
        "driver_name": driver.full_name,
        "vehicle_reg": vehicle.registration_number,
        "offer_expires_at": latest_assign.offer_expires_at.isoformat(),
    }


# ════════════════════════════════════════════════════════════════
# PARTNER TRIP ASSISTANCE
# Partners can help drivers who cannot operate the driver app.
# Allowed actions (mirrors admin trip-assist but SCOPED TO PARTNER):
#   POST /me/bookings/{bn}/start-trip      — Start trip on driver's behalf
#   POST /me/bookings/{bn}/close-trip      — Close trip on driver's behalf
#   GET  /me/bookings/{bn}/pricing         — Pricing preview for close-trip
#   POST /me/bookings/{bn}/collect-payment — Collect CASH or WALLET payment
#   GET  /me/bookings/{bn}/download-invoice — Download PDF invoice
#   GET  /me/bookings/{bn}/customer-wallet  — Customer wallet balance
#
# NOT allowed (admin-only):
#   - settle booking
#   - change commission
#   - any action outside this partner's own assignment
#
# Doc Ref: BRD Part 3 §43-45, BRD Part 6 §129, §147
# ════════════════════════════════════════════════════════════════


class PartnerTripStartRequest(BaseModel):
    start_km: float
    start_datetime: datetime


class PartnerTripCloseRequest(BaseModel):
    end_km: Decimal
    end_datetime: datetime
    final_amount: Decimal


class PartnerCollectPaymentRequest(BaseModel):
    payment_mode: str  # CASH | WALLET
    payment_collected_by: str  # DRIVER | PARTNER


def _current_offer_row(cb, partner_id: int):
    """The offer row this partner is still allowed to answer, or None.

    An auto-assign round asks several partners at the same time and leaves
    `pending_partner_id` NULL — a single column cannot name a group — so the
    open, unanswered assignment rows are what says who is being asked. A partner
    whose row was already answered, refused, timed out or closed because another
    partner took the trip has nothing to answer and must get 410 Gone so the FE
    stops showing the Accept/Reject buttons.
    """
    mine = [
        a
        for a in cb.assignments
        if a.partner_id == partner_id
        and a.closed_at is None
        and a.accepted_at is None
        and a.rejected_at is None
        and a.rejection_reason_code is None
    ]
    return max(mine, key=lambda a: (a.assigned_at, a.id), default=None)


async def _get_partner_cab_booking(
    db: AsyncSession,
    booking_number: str,
    partner_id: int,
) -> tuple:
    """
    Fetch cab_booking + master_booking scoped to this partner.

    Raises:
      404 — booking / master booking not found
      403 — partner has no assignment row for this cab at all
      410 — cab is currently PENDING_PARTNER_ACCEPTANCE but the
            pending_partner_id has been reassigned away from this
            partner (admin reassigned, or sweeper timed out)
    """
    cb = (
        await db.execute(
            select(CabBooking)
            .options(selectinload(CabBooking.assignments))
            .where(CabBooking.booking_number == booking_number.strip().upper())
        )
    ).scalar_one_or_none()
    if not cb:
        raise HTTPException(404, f"Booking '{booking_number}' not found.")

    partner_assigns = [a for a in cb.assignments if a.partner_id == partner_id]
    if not partner_assigns:
        raise HTTPException(403, "You are not authorized to manage this booking.")

    # Active-assignment guard — after a handover (migration 0041) the
    # original partner's row is closed; they must not be allowed to mutate
    # the booking that's now with a different partner. Skip this for
    # terminal states: close-trip also closes the assignment (reason
    # TRIP_COMPLETED), so a finished booking must not be locked out of
    # downstream steps like collect-payment.
    if cb.booking_status not in _PARTNER_TERMINAL_STATUSES:
        active_partner_assigns = [a for a in partner_assigns if a.closed_at is None]
        reclaimable = [
            a
            for a in partner_assigns
            if a.close_reason in ("DRIVER_DECLINED", "OFFER_EXPIRED")
        ]
        if not active_partner_assigns and reclaimable:
            active_partner_assigns = reclaimable
        if not active_partner_assigns:
            raise HTTPException(
                410,
                "This booking is no longer with you — another partner accepted "
                "it, it was reassigned, or it was handed over after a vehicle "
                "breakdown. You may view it for audit but cannot start, close "
                "or modify it.",
            )

    # Guard against stale assignments from a prior admin reassignment:
    # if the cab is currently in PENDING_PARTNER_ACCEPTANCE, only the
    # partner in pending_partner_id is allowed to accept / reject. A
    # previously-assigned-but-no-longer-pending partner gets 410 Gone so
    # the FE can refetch and stop showing the action buttons.
    if (
        cb.booking_status == "PENDING_PARTNER_ACCEPTANCE"
        and cb.pending_partner_id is not None
        and cb.pending_partner_id != partner_id
    ):
        raise HTTPException(
            410,
            "This cab has been reassigned to another partner. "
            "Please refresh — your accept/reject no longer applies.",
        )

    mb = (
        await db.execute(
            select(MasterBooking)
            .options(selectinload(MasterBooking.timelines))
            .where(MasterBooking.id == cb.master_booking_id)
        )
    ).scalar_one_or_none()
    if not mb:
        raise HTTPException(404, "Master booking not found.")

    return mb, cb, partner_assigns


# ── START TRIP ────────────────────────────────────────────────────────────────


@router.post(
    "/me/bookings/{booking_number}/start-trip",
    summary="Partner starts trip on driver's behalf",
    tags=["Partner Bookings"],
)
async def partner_start_trip(
    booking_number: str,
    payload: PartnerTripStartRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    partner_id = await _resolve_partner_id(db, current_user["sub"])
    mb, cb, _ = await _get_partner_cab_booking(db, booking_number, partner_id)

    if cb.booking_status != "DRIVER_ASSIGNED":
        raise HTTPException(
            400,
            f"Cannot start trip: booking is '{cb.booking_status}'. "
            "Trip can only be started when status is DRIVER_ASSIGNED.",
        )
    if payload.start_km < 0:
        raise HTTPException(400, "Start KM cannot be negative.")

    cb.trip_start_km = Decimal(str(payload.start_km))
    cb.trip_started_at = payload.start_datetime
    cb.booking_status = "STARTED"

    # ── The rental clock starts at hand-over, not at the booked hour ──────
    # A Cab Rent is a duration the customer bought: "two days from now". If the
    # driver hands the car over late, the customer loses that time unless the
    # window moves with the clock, and the packet that says what was included
    # would be describing a rental that did not happen. The window is therefore
    # re-anchored on the actual start and the snapshot records both.
    rental_note: Optional[str] = None
    rental_clock: Optional[dict] = None
    if (cb.trip_type or "").upper() == "DAILY" and cb.trip_started_at:
        from datetime import timedelta

        from app.modules.booking.services.fare import rental_days_from

        snapshot = dict(cb.rate_snapshot or {})
        days = int(snapshot.get("days") or 0) or rental_days_from(
            cb.pickup_datetime, cb.return_datetime
        )
        days = max(1, days)
        included_hours = int(snapshot.get("included_hours") or 12)
        expected_end = cb.trip_started_at + timedelta(days=days)
        snapshot["rental_clock"] = {
            "started_at": cb.trip_started_at.isoformat(),
            "days": days,
            "included_hours": included_hours * days,
            "expected_end": expected_end.isoformat(),
        }
        cb.return_datetime = expected_end
        cb.rate_snapshot = snapshot
        rental_clock = snapshot["rental_clock"]
        rental_note = (
            f" Rental clock started at {cb.trip_started_at.isoformat()} — "
            f"{days} day(s), {included_hours * days} hours included, "
            f"rental ends {expected_end.isoformat()}."
        )

    # Migration 0041: snapshot the odometer onto the active assignment so the
    # audit trail records which km-reading each driver started from, even
    # after a mid-trip vehicle swap. Also flip the active vehicle/driver to
    # ON_TRIP — those statuses were defined in the schema but never wired up.
    active_assign = next(
        (a for a in (cb.assignments or []) if a.closed_at is None), None
    )
    if active_assign is not None:
        active_assign.km_at_assignment_start = Decimal(str(payload.start_km))
    await breakdown_service.mark_resources_on_trip(
        db,
        vehicle_id=active_assign.vehicle_id if active_assign else None,
        driver_id=active_assign.driver_id if active_assign else None,
        on_trip=True,
    )

    if mb.booking_status not in ("COMPLETED", "CLOSED", "CANCELLED"):
        mb.booking_status = "IN_PROGRESS"

    await _log_timeline(
        db,
        mb.id,
        "TRIP_STARTED_BY_PARTNER",
        f"Partner started trip for {cb.booking_number} on driver's behalf. "
        f"Start KM: {payload.start_km}, Started at: {payload.start_datetime.isoformat()}."
        + (rental_note or ""),
    )
    # get_db auto-commits on success.

    await _notify_booking_updated(
        db,
        service_type="CAB",
        master_booking_id=mb.id,
        service_id=cb.id,
        booking_number=cb.booking_number,
        service_status="STARTED",
        action="START_TRIP",
        partner_ids=[partner_id],
    )

    return {
        "success": True,
        "message": "Trip started successfully.",
        "cab_status": "STARTED",
        "trip_start_km": payload.start_km,
        "trip_started_at": payload.start_datetime.isoformat(),
        # Present only on a Cab Rent: when the paid-for window began and ends.
        "rental_clock": rental_clock,
    }


# ── PRICING PREVIEW ───────────────────────────────────────────────────────────


@router.get(
    "/me/bookings/{booking_number}/pricing",
    summary="Get pricing rule + calculated amount preview",
    tags=["Partner Bookings"],
)
async def partner_get_pricing(
    booking_number: str,
    end_km: float = None,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    partner_id = await _resolve_partner_id(db, current_user["sub"])
    mb, cb, _ = await _get_partner_cab_booking(db, booking_number, partner_id)

    city = (
        await db.execute(select(City).where(City.id == mb.city_id))
    ).scalar_one_or_none()

    from app.modules.admin.services import DefaultPricingService

    rule_data = None
    if cb.vehicle_category_id and mb.city_id and cb.trip_type:
        effective = await DefaultPricingService.get_effective_rule(
            db, mb.city_id, cb.vehicle_category_id, cb.trip_type
        )
        if effective:
            rule_data = {
                "base_fare": float(effective["base_fare"] or 0),
                "per_km_rate": float(effective["per_km_rate"] or 0),
                "minimum_km": int(effective["minimum_km"] or 0),
                "driver_allowance": float(effective["driver_allowance"] or 0),
                "night_charge": float(effective["night_charge"] or 0),
                "driver_allowance_type": effective.get(
                    "driver_allowance_type", "PER_TRIP"
                ),
                "night_charge_type": effective.get("night_charge_type", "FIXED"),
                "toll": float(effective.get("toll") or 0),
                "source": effective.get("source", "unknown"),
            }

    calculated_amount = None
    actual_distance = None
    if end_km is not None and cb.trip_start_km is not None:
        actual_distance = max(0.0, end_km - float(cb.trip_start_km))
        if rule_data:
            from app.modules.booking.services.fare import calculate_fare, trip_days_from

            # Pass both ends so night_charge fires when the trip falls in
            # the night window. Use the API parameter end_km and the
            # recorded trip_start_km as the start. trip_days from
            # pickup→return_datetime lets PER_DAY rules compute correctly
            # for a round trip.
            from datetime import datetime as _dt, timezone as _tz

            now_ist = _dt.now(_tz.utc)
            calculated_amount = float(
                calculate_fare(
                    rule_data,
                    actual_distance,
                    start_dt=now_ist,
                    end_dt=now_ist,
                    trip_type=cb.trip_type,
                    trip_days=trip_days_from(cb.pickup_datetime, cb.return_datetime),
                )
            )

    return {
        "booking_number": booking_number,
        "city_name": city.name if city else None,
        "trip_type": cb.trip_type,
        "trip_start_km": float(cb.trip_start_km) if cb.trip_start_km else None,
        "estimated_distance": (
            float(cb.estimated_distance) if cb.estimated_distance else None
        ),
        "estimated_amount": float(cb.estimated_amount) if cb.estimated_amount else None,
        "pricing_rule": rule_data,
        "actual_distance": actual_distance,
        "calculated_amount": calculated_amount,
    }


# ── CLOSE TRIP ────────────────────────────────────────────────────────────────


@router.post(
    "/me/bookings/{booking_number}/close-trip",
    summary="Partner closes trip on driver's behalf",
    tags=["Partner Bookings"],
)
async def partner_close_trip(
    booking_number: str,
    payload: PartnerTripCloseRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    from app.modules.admin.services import DefaultPricingService
    from app.modules.admin.models import SystemConfiguration

    partner_id = await _resolve_partner_id(db, current_user["sub"])
    mb, cb, partner_assigns = await _get_partner_cab_booking(
        db, booking_number, partner_id
    )

    if cb.booking_status != "STARTED":
        raise HTTPException(
            400,
            f"Cannot close trip: booking is '{cb.booking_status}'. "
            "Trip must be in STARTED status to close.",
        )

    start_km = cb.trip_start_km
    if start_km is not None and payload.end_km < start_km:
        raise HTTPException(
            400,
            f"End KM ({payload.end_km:.1f}) cannot be less than start KM "
            f"({start_km:.1f}). Odometer can only increase.",
        )

    if cb.trip_started_at:
        from datetime import timezone as _tz

        end_dt = payload.end_datetime
        start_dt = cb.trip_started_at
        if end_dt.tzinfo is None:
            end_dt = end_dt.replace(tzinfo=_tz.utc)
        if start_dt.tzinfo is None:
            start_dt = start_dt.replace(tzinfo=_tz.utc)
        if end_dt < start_dt:
            raise HTTPException(400, "End datetime cannot be before trip start time.")

    if payload.final_amount <= 0:
        raise HTTPException(400, "Final amount must be greater than 0.")

    # Fare sanity check (±50% of calculated fare — warn only, not hard-block for partner)
    # Doc Ref: BRD Part 3 §35 — uses the shared fare formula in
    # app.modules.booking.services.fare so admin/partner cannot drift.
    fare_warning = None
    calculated_fare = None
    fare_rule = None
    # Package trips are priced by the card, not the per-km formula; the check
    # below would reject their own honest total as a >50% deviation.
    from app.modules.booking.services.rental_booking import is_package_booking

    if (
        not is_package_booking(cb.rate_snapshot)
        and cb.vehicle_category_id
        and mb.city_id
        and cb.trip_type
    ):
        effective = await DefaultPricingService.get_effective_rule(
            db, mb.city_id, cb.vehicle_category_id, cb.trip_type
        )
        if effective:
            from app.modules.booking.services.fare import calculate_fare, trip_days_from

            fare_rule = effective
            actual_dist = (
                (payload.end_km - start_km) if start_km is not None else payload.end_km
            )
            calculated_fare = calculate_fare(
                effective,
                actual_dist,
                start_dt=cb.trip_started_at,
                end_dt=payload.end_datetime,
                trip_type=cb.trip_type,
                trip_days=trip_days_from(cb.pickup_datetime, cb.return_datetime),
            )
            if calculated_fare > 0:
                deviation_pct = (
                    abs(payload.final_amount - calculated_fare) / calculated_fare * 100
                )
                if deviation_pct > 50:
                    raise HTTPException(
                        400,
                        f"Final amount ₹{payload.final_amount:.2f} deviates {deviation_pct:.1f}% "
                        f"from calculated fare ₹{calculated_fare:.2f} (allowed ±50%).",
                    )
                elif deviation_pct > 20:
                    fare_warning = (
                        f"Note: Final amount ₹{payload.final_amount:.2f} deviates "
                        f"{deviation_pct:.1f}% from calculated fare ₹{calculated_fare:.2f}."
                    )

    actual_distance = (
        payload.end_km - cb.trip_start_km
        if cb.trip_start_km is not None
        else payload.end_km
    )
    if actual_distance < 0:
        actual_distance = Decimal("0.00")

    # Commission, payout and GST — the same code the admin desk runs. This used
    # to be a second hand-written copy of that arithmetic, and the two drifted:
    # a flat-rate city was charged 10% here, and rounding happened on floats.
    from app.modules.admin.services import CommissionService
    from app.modules.booking.services.settlement_math import (
        commission_snapshot,
        compute_close_economics,
        money,
    )

    # The partner closing the trip is the partner the commission is calculated
    # for, so the rule is looked up in their city — same resolution order the
    # admin desk runs (city → platform-wide → tagged default).
    p = (
        await db.execute(select(Partner).where(Partner.id == partner_id))
    ).scalar_one_or_none()
    p_city_id = p.city_id if p else None

    commission_rule = await CommissionService.resolve(
        db,
        city_id=p_city_id,
        service_type="CAB",
        for_date=payload.end_datetime.date() if payload.end_datetime else None,
        partner_id=partner_id,
    )

    gst_cfg_rows = (
        (
            await db.execute(
                select(SystemConfiguration).where(
                    SystemConfiguration.config_key.in_(["GST_ENABLED", "GST_RATE"])
                )
            )
        )
        .scalars()
        .all()
    )
    gst_cfg = {r.config_key: (r.config_value or "").strip() for r in gst_cfg_rows}
    gst_enabled = gst_cfg.get("GST_ENABLED", "false").lower() == "true"

    econ = compute_close_economics(
        final_amount=payload.final_amount,
        commission=commission_rule,
        gst_enabled=gst_enabled,
        gst_rate_percent=gst_cfg.get("GST_RATE", "5"),
    )
    final_dec = econ.final_amount
    platform_commission = econ.platform_commission
    partner_payout = econ.partner_payout
    gst_rate_pct = econ.gst_rate_pct
    gst_amount_dec = econ.gst_amount

    cb.trip_end_km = payload.end_km
    cb.trip_ended_at = payload.end_datetime
    cb.final_amount = final_dec
    cb.actual_distance = actual_distance
    cb.platform_commission = platform_commission
    cb.partner_payout = partner_payout
    cb.booking_status = "COMPLETED"
    # Migration 0041: close the active assignment so subsequent handover-aware
    # queries don't pick up a stale open row. Also release the vehicle/driver
    # back to ACTIVE / OFFLINE so the resources become assignable again.
    closed_id = await breakdown_service.close_assignment_on_trip_complete(
        db, cab_booking_id=cb.id, end_km=cb.trip_end_km
    )
    closed_assign = (
        next((a for a in (cb.assignments or []) if a.id == closed_id), None)
        if closed_id is not None
        else None
    )
    if closed_assign is not None:
        await breakdown_service.mark_resources_on_trip(
            db,
            vehicle_id=closed_assign.vehicle_id,
            driver_id=closed_assign.driver_id,
            on_trip=False,
        )
    cb.gst_rate = gst_rate_pct
    cb.gst_amount = gst_amount_dec
    cb.is_tax_invoice = gst_enabled
    # The rule as applied, frozen on the booking (migration 0086) — identical
    # payload to the admin close, so a settlement is provable whichever desk
    # closed the trip.
    cb.commission_config_snapshot = commission_snapshot(
        econ,
        fare_close_check=(
            None
            if fare_rule is None
            else {
                "rule_id": fare_rule.get("rule_id"),
                "rule_table": fare_rule.get("rule_table"),
                "city_id": fare_rule.get("city_id"),
                "pricing_source": fare_rule.get("source"),
                "calculated_fare": str(calculated_fare) if calculated_fare else None,
                "accepted_final_amount": str(final_dec),
            }
        ),
    )

    mb.total_amount = final_dec
    mb.booking_status = "COMPLETED"

    # The booking's own coupon column, not a SUM over the master booking's
    # coupon_usages — a master can carry a hotel/tour with its own coupon. This
    # matches the admin close and what settlement re-validates against.
    coupon_discount = money(cb.coupon_discount)
    advance_paid = Decimal(
        str(await advance_service.get_advance_amount(db, cb.id) or 0)
    )
    # Balance is computed on the gross (fare + GST when it is a tax invoice), so
    # it matches the customer-facing invoice PDF.
    balance_due = advance_service.compute_balance_due(
        final_amount=final_dec,
        coupon_discount=coupon_discount,
        advance_paid=advance_paid,
        gst_amount=gst_amount_dec,
        is_tax_invoice=gst_enabled,
    )

    commission_label = (
        f"{econ.commission.commission_type} {econ.commission.value}"
        if econ.commission.commission_type == "FLAT"
        else f"{econ.commission.value}% of fare"
    )
    # The fare moved from a quote to the closed figure, so the master's payment
    # state is re-derived from the ledger against the new amount. Flush first:
    # the close writes went in through the ORM and `autoflush=False` would hide
    # them from the derive's raw-SQL read of `cb.final_amount`.
    from app.modules.booking.services import payments as payments_service

    await db.flush()
    await payments_service.derive_master_payment_status(db, mb.id)
    await db.refresh(mb)
    await _log_timeline(
        db,
        mb.id,
        "TRIP_CLOSED_BY_PARTNER",
        f"Partner closed trip for {cb.booking_number} on driver's behalf. "
        f"End KM: {payload.end_km:.1f} | Distance: {actual_distance:.1f} km | "
        f"Final: ₹{final_dec:.2f} | Coupon: −₹{coupon_discount:.2f} | "
        f"Advance: −₹{advance_paid:.2f} | Balance due: ₹{balance_due:.2f} | "
        f"Commission ({commission_label}, {econ.commission.source}"
        f"{f' rule #{econ.commission.rule_id}' if econ.commission.rule_id else ''}): "
        f"₹{platform_commission:.2f} | Partner payout: ₹{partner_payout:.2f}"
        + (f" | {fare_warning}" if fare_warning else ""),
    )
    # get_db auto-commits on success.

    await _notify_booking_updated(
        db,
        service_type="CAB",
        master_booking_id=mb.id,
        service_id=cb.id,
        booking_number=cb.booking_number,
        service_status="COMPLETED",
        action="CLOSE_TRIP",
        payment_status=mb.payment_status,
        partner_ids=[partner_id],
    )

    # ── Email: trip completed to the customer ──
    try:
        from app.infrastructure.email import send_event_email

        cust_row = (
            await db.execute(
                select(User.email, Customer.first_name, Customer.last_name)
                .join(Customer, Customer.user_id == User.id)
                .where(Customer.id == mb.customer_id)
            )
        ).first()
        if cust_row and cust_row.email:
            name = (
                " ".join(filter(None, [cust_row.first_name, cust_row.last_name]))
                or "there"
            )
            await send_event_email(
                db,
                event_type="booking_completed",
                to_email=cust_row.email,
                to_name=name,
                context={
                    "name": name,
                    "service": "Cab",
                    "booking_number": cb.booking_number,
                    "message": (
                        "Your trip is complete — thank you for riding with WayTero. "
                        "Your tax invoice is available in your bookings."
                    ),
                    "details": [
                        ("Pickup", cb.pickup_location or ""),
                        ("Drop", cb.drop_location or ""),
                    ],
                    "amount": float(final_dec),
                    "amount_label": "Trip fare",
                },
                related_type="CAB_BOOKING",
                related_id=cb.id,
            )
    except Exception:  # pragma: no cover — email must never break bookings
        pass

    return {
        "success": True,
        "message": "Trip closed successfully."
        + (f" Warning: {fare_warning}" if fare_warning else ""),
        "cab_status": "COMPLETED",
        "trip_end_km": float(payload.end_km),
        "actual_distance": float(actual_distance),
        "final_amount": float(final_dec),
        "calculated_fare": float(calculated_fare) if calculated_fare else None,
        "fare_warning": fare_warning,
        "coupon_discount": float(coupon_discount),
        "advance_paid": float(advance_paid),
        "balance_due": float(balance_due),
        "platform_commission": float(platform_commission),
        "commission_type": econ.commission.commission_type,
        "commission_percent": float(econ.commission_percent),
        "commission_value": float(econ.commission.value),
        "commission_source": econ.commission.source,
        "partner_payout": float(partner_payout),
        "gst_enabled": gst_enabled,
        "gst_rate": float(gst_rate_pct),
        "gst_amount": float(gst_amount_dec),
    }


# ── CUSTOMER WALLET BALANCE ───────────────────────────────────────────────────


@router.get(
    "/me/bookings/{booking_number}/customer-wallet",
    summary="Get customer wallet balance for a booking",
    tags=["Partner Bookings"],
)
async def partner_get_customer_wallet(
    booking_number: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    from sqlalchemy import text as _text2

    partner_id = await _resolve_partner_id(db, current_user["sub"])
    mb, cb, _ = await _get_partner_cab_booking(db, booking_number, partner_id)

    wallet_row = (
        (
            await db.execute(
                _text2(
                    "SELECT id, available_balance, hold_balance, wallet_status FROM customer_wallets WHERE customer_id = :cid"
                ),
                {"cid": mb.customer_id},
            )
        )
        .mappings()
        .one_or_none()
    )

    if not wallet_row:
        return {
            "customer_id": mb.customer_id,
            "wallet_found": False,
            "available_balance": 0.0,
            "hold_balance": 0.0,
            "wallet_status": None,
        }

    return {
        "customer_id": mb.customer_id,
        "wallet_found": True,
        "available_balance": float(wallet_row["available_balance"] or 0),
        "hold_balance": float(wallet_row["hold_balance"] or 0),
        "wallet_status": wallet_row["wallet_status"],
    }


# ── COLLECT PAYMENT ───────────────────────────────────────────────────────────


@router.post(
    "/me/bookings/{booking_number}/collect-payment",
    summary="Partner collects payment after trip completion",
    tags=["Partner Bookings"],
)
async def partner_collect_payment(
    booking_number: str,
    payload: PartnerCollectPaymentRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    from sqlalchemy import text as _text3

    partner_id = await _resolve_partner_id(db, current_user["sub"])
    mb, cb, _ = await _get_partner_cab_booking(db, booking_number, partner_id)

    if cb.booking_status != "COMPLETED":
        raise HTTPException(
            400,
            f"Cannot collect payment: booking is '{cb.booking_status}'. Must be COMPLETED.",
        )

    # Lock the cab row FOR UPDATE so two concurrent requests cannot both pass
    # the duplicate-payment guard below (TOCTOU race). The second request
    # blocks here until the first commits, then re-reads the committed
    # payment_mode and is rejected.
    locked_cb = (
        await db.execute(
            select(CabBooking).where(CabBooking.id == cb.id).with_for_update()
        )
    ).scalar_one_or_none()
    if locked_cb is not None:
        cb = locked_cb

    # ── Duplicate payment guard ───────────────────────────────────────────────
    if cb.payment_mode:
        raise HTTPException(
            400,
            f"Payment already recorded for this booking (mode: {cb.payment_mode}). "
            "Duplicate payment collection is not allowed.",
        )

    mode = payload.payment_mode.upper()
    if mode not in {"CASH", "WALLET"}:
        raise HTTPException(
            400, "Only CASH or WALLET payment is supported from the partner portal."
        )

    collector = payload.payment_collected_by.upper()
    if collector not in {"DRIVER", "PARTNER"}:
        raise HTTPException(400, "payment_collected_by must be DRIVER or PARTNER.")

    from app.modules.booking.services.settlement_math import money

    # The closed fare only. `estimated_amount` is a quote, and paying against it
    # left the booking with no commission, no payout and no snapshot.
    final = cb.final_amount
    if not final or final <= 0:
        raise HTTPException(
            400, "Final amount is not set. Close the trip before collecting payment."
        )

    commission = cb.platform_commission or Decimal("0.00")
    payout = cb.partner_payout or money(final)

    coupon_discount = money(cb.coupon_discount)
    advance_paid = money(await advance_service.get_advance_amount(db, cb.id))
    balance_due = advance_service.compute_balance_due(
        final_amount=money(final),
        coupon_discount=coupon_discount,
        advance_paid=advance_paid,
        gst_amount=getattr(cb, "gst_amount", 0) or 0,
        is_tax_invoice=bool(getattr(cb, "is_tax_invoice", False)),
    )

    cb.payment_mode = mode
    cb.payment_collected_by = collector
    cb.booking_status = "SETTLEMENT_PENDING"  # Move to settlement flow after payment

    if mode == "CASH":
        cb.cash_pending_at = "DRIVER"
        cb.cash_amount_due = balance_due
        await _log_timeline(
            db,
            mb.id,
            "PAYMENT_CASH_COLLECTED",
            f"Cash payment ₹{balance_due:.2f} collected by {collector}. "
            f"Fare: ₹{final:.2f} | Coupon: −₹{coupon_discount:.2f} | Advance: −₹{advance_paid:.2f}. "
            "Cash pending at: DRIVER.",
        )

    elif mode == "WALLET":
        wallet_row = (
            (
                await db.execute(
                    _text3(
                        "SELECT id, available_balance, wallet_status FROM customer_wallets WHERE customer_id = :cid FOR UPDATE"
                    ),
                    {"cid": mb.customer_id},
                )
            )
            .mappings()
            .one_or_none()
        )

        if not wallet_row:
            raise HTTPException(400, "Customer wallet not found.")
        if wallet_row["wallet_status"] != "ACTIVE":
            raise HTTPException(
                400,
                f"Customer wallet is '{wallet_row['wallet_status']}' — cannot process payment.",
            )

        avail = money(wallet_row["available_balance"])
        if avail < balance_due:
            raise HTTPException(
                400,
                f"Insufficient wallet balance. Required: ₹{balance_due:.2f} | "
                f"Available: ₹{avail:.2f} | Shortfall: ₹{money(balance_due - avail):.2f}. "
                "Customer must recharge their wallet before payment.",
            )

        new_balance = money(avail - balance_due)
        await db.execute(
            _text3(
                "UPDATE customer_wallets SET available_balance = :bal, updated_at = NOW() WHERE id = :wid"
            ),
            {"bal": new_balance, "wid": wallet_row["id"]},
        )
        await db.execute(
            _text3(
                """
                INSERT INTO customer_wallet_ledger
                    (customer_wallet_id, transaction_reference, reference_type,
                     debit_amount, credit_amount, balance_after, narration, created_at)
                VALUES (:wid, :ref, 'CAB_PAYMENT', :debit, 0, :bal_after, :narration, NOW())
            """
            ),
            {
                "wid": wallet_row["id"],
                "ref": cb.booking_number,
                "debit": balance_due,
                "bal_after": new_balance,
                "narration": f"CAB trip payment — {cb.booking_number} | Fare ₹{final:.2f} | "
                f"Coupon −₹{coupon_discount:.2f} | Advance −₹{advance_paid:.2f} | "
                f"Deducted ₹{balance_due:.2f}",
            },
        )
        cb.cash_pending_at = "NONE"
        await _log_timeline(
            db,
            mb.id,
            "PAYMENT_WALLET_COLLECTED",
            f"Wallet payment ₹{balance_due:.2f} deducted. New balance: ₹{new_balance:.2f}. "
            f"Commission: ₹{float(commission):.2f} | Partner payout: ₹{float(payout):.2f}.",
        )

    # The balance just handed over becomes a ledger line, and the master's
    # payment state is re-derived from that ledger (advance held + this balance,
    # less anything refunded) — not assumed here. A trip an advance already
    # covered in full moves no money now, so it records no balance line, but its
    # state is still derived rather than hard-coded 'PAID'. These two columns are
    # deliberately NOT set on the ORM object: the derive writes them with raw SQL
    # and an ORM assignment flushed at commit would clobber the derived value.
    from app.modules.booking.services import payments as payments_service

    await payments_service.record_final_payment(
        db,
        master_booking_id=mb.id,
        cab_booking_id=cb.id,
        amount=balance_due,
        payment_mode=mode,
        received_by=collector,
        collected_by_role="PARTNER",
    )
    await payments_service.derive_master_payment_status(db, mb.id)

    # Auto-generate invoice number from the counter. The MAX-over-invoice_number
    # version this replaces was racy: two payments read the same maximum and both
    # wrote the same number, and a rolled-back payment burned the next one. The
    # counter takes a row lock and is spent inside this transaction, so it
    # commits or rolls back with the payment itself.
    if not cb.invoice_number:
        from app.modules.booking.services.numbering import next_invoice_number

        _new_invoice = await next_invoice_number(db, "CAB")
        cb.invoice_number = _new_invoice
        await _log_timeline(
            db,
            mb.id,
            "INVOICE_AUTO_GENERATED",
            f"Invoice {_new_invoice} auto-generated at payment collection by partner. "
            f"Mode: {mode} | Collected by: {collector}.",
        )

    # Read the number before committing: a failed commit expires the ORM object,
    # and touching an expired attribute here would raise a second error that
    # hides the real reason the commit failed.
    cab_number = cb.booking_number
    try:
        await db.commit()
    except Exception as _commit_err:
        logger.exception(
            "partner_collect_payment.commit_failed booking=%s err=%s",
            cab_number,
            _commit_err,
        )
        await db.rollback()
        cb_refresh = (
            await db.execute(
                select(CabBooking).where(CabBooking.booking_number == cab_number)
            )
        ).scalar_one_or_none()
        if cb_refresh and cb_refresh.payment_mode:
            # Payment was already committed by a concurrent request — treat as duplicate
            raise HTTPException(
                400,
                f"Payment already recorded (concurrent request). Mode: {cb_refresh.payment_mode}.",
            )
        raise HTTPException(500, f"Payment commit failed: {str(_commit_err)}")

    await _notify_booking_updated(
        db,
        service_type="CAB",
        master_booking_id=mb.id,
        service_id=cb.id,
        booking_number=cb.booking_number,
        service_status="SETTLEMENT_PENDING",
        action="COLLECT_PAYMENT",
        payment_status="PAID",
        partner_ids=[partner_id],
    )

    # ── Email: payment received + invoice ready to the customer ──
    try:
        from app.infrastructure.email import send_event_email

        cust_row = (
            await db.execute(
                select(User.email, Customer.first_name, Customer.last_name)
                .join(Customer, Customer.user_id == User.id)
                .where(Customer.id == mb.customer_id)
            )
        ).first()
        if cust_row and cust_row.email:
            name = (
                " ".join(filter(None, [cust_row.first_name, cust_row.last_name]))
                or "there"
            )
            await send_event_email(
                db,
                event_type="payment_received",
                to_email=cust_row.email,
                to_name=name,
                context={
                    "name": name,
                    "service": "Cab",
                    "booking_number": cb.booking_number,
                    "message": (
                        f"Payment of ₹{balance_due:,.2f} received via {mode} for your trip. "
                        "Your tax invoice has been generated automatically."
                    ),
                    "details": [
                        ("Booking", cb.booking_number),
                        ("Trip fare", f"₹{final:,.2f}"),
                        ("Balance paid", f"₹{balance_due:,.2f}"),
                        ("Mode", mode),
                        ("Invoice no.", cb.invoice_number or ""),
                    ],
                    "amount": balance_due,
                    "amount_label": "Amount received",
                },
                related_type="CAB_BOOKING",
                related_id=cb.id,
            )
    except Exception:  # pragma: no cover — email must never break payments
        pass

    return {
        "success": True,
        "message": "Payment recorded successfully.",
        "payment_mode": mode,
        "payment_collected_by": collector,
        "final_amount": float(final),
        "coupon_discount": float(coupon_discount),
        "advance_paid": float(advance_paid),
        "balance_due": float(balance_due),
        "platform_commission": float(commission),
        "partner_payout": float(payout),
        "cash_pending_at": cb.cash_pending_at,
        "invoice_number": cb.invoice_number,
        "booking_status": cb.booking_status,
    }


# ── DOWNLOAD INVOICE ──────────────────────────────────────────────────────────


@router.get(
    "/me/bookings/{booking_number}/download-invoice",
    summary="Partner downloads PDF invoice for completed booking",
    tags=["Partner Bookings"],
)
async def partner_download_invoice(
    booking_number: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    from fastapi import Response
    from app.modules.admin.models import SystemConfiguration
    from app.modules.admin.invoice_pdf_service import generate_invoice_pdf
    from app.modules.booking.services.settlement_math import money
    from datetime import timezone as _tz3

    partner_id = await _resolve_partner_id(db, current_user["sub"])
    mb, cb, _ = await _get_partner_cab_booking(db, booking_number, partner_id)

    # A voided invoice is a cancelled tax document. It stays downloadable-
    # nothing; the customer's money moved back through cancellation and the
    # number must never be re-issued against the same booking. Checked before
    # the status gate so the partner is told the document was voided rather
    # than told to complete a trip that will never complete.
    if cb.invoice_voided_at:
        raise HTTPException(
            400,
            f"Invoice {cb.invoice_number} was voided"
            + (f" ({cb.invoice_void_reason})" if cb.invoice_void_reason else "")
            + ". Download is not available for a voided invoice.",
        )
    if cb.booking_status not in ("COMPLETED", "SETTLEMENT_PENDING", "SETTLED"):
        raise HTTPException(
            400,
            f"Invoice only available for completed bookings (current: {cb.booking_status}).",
        )
    if not cb.payment_mode:
        raise HTTPException(400, "Record payment before downloading invoice.")
    if not cb.invoice_number:
        raise HTTPException(
            400,
            "Invoice number not found. Collect payment first to auto-generate invoice.",
        )

    config_rows = (
        (
            await db.execute(
                select(SystemConfiguration).where(
                    SystemConfiguration.config_key.in_(
                        [
                            "PLATFORM_NAME",
                            "PLATFORM_LOGO_URL",
                            "BUSINESS_LEGAL_NAME",
                            "BUSINESS_GST_NUMBER",
                            "BUSINESS_REGISTERED_ADDRESS",
                            "SUPPORT_EMAIL",
                            "SUPPORT_PHONE",
                            "GST_ENABLED",
                            "GST_RATE",
                        ]
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    cfg = {row.config_key: (row.config_value or "") for row in config_rows}

    cust = (
        await db.execute(select(Customer).where(Customer.id == mb.customer_id))
    ).scalar_one_or_none()
    cust_user = None
    if cust:
        cust_user = (
            await db.execute(select(User).where(User.id == cust.user_id))
        ).scalar_one_or_none()

    city = (
        await db.execute(select(City).where(City.id == mb.city_id))
    ).scalar_one_or_none()

    cat_name = driver_name = vehicle_reg = vehicle_model = partner_name = None
    if cb.vehicle_category_id:
        vc = (
            await db.execute(
                select(VehicleCategory).where(
                    VehicleCategory.id == cb.vehicle_category_id
                )
            )
        ).scalar_one_or_none()
        cat_name = vc.category_name if vc else None

    p = (
        await db.execute(select(Partner).where(Partner.id == partner_id))
    ).scalar_one_or_none()
    if p:
        partner_name = p.business_name or f"Partner #{p.id}"

    if cb.assignments:
        # Active only — handovered/closed rows must not surface as current.
        active = next(
            (a for a in cb.assignments if a.closed_at is None),
            None,
        )
        latest = (
            active
            or sorted(cb.assignments, key=lambda a: a.assigned_at, reverse=True)[0]
        )
        if latest.driver_id:
            d = (
                await db.execute(select(Driver).where(Driver.id == latest.driver_id))
            ).scalar_one_or_none()
            if d:
                driver_name = d.full_name
        if latest.vehicle_id:
            v = (
                await db.execute(select(Vehicle).where(Vehicle.id == latest.vehicle_id))
            ).scalar_one_or_none()
            if v:
                vehicle_reg = v.registration_number
                vehicle_model = (
                    f"{v.vehicle_brand or ''} {v.vehicle_model or ''}".strip() or None
                )

    # The invoice prints this cab booking's own coupon. SUM over the master's
    # coupon_usages put a hotel or tour coupon on the cab invoice and made the
    # PDF disagree with the balance the partner just collected.
    coupon_discount = money(cb.coupon_discount)
    advance_paid = money(await advance_service.get_advance_amount(db, cb.id))

    pdf_bytes = generate_invoice_pdf(
        invoice_number=cb.invoice_number,
        cab_booking_number=cb.booking_number,
        booking_number=mb.booking_number,
        invoice_date=datetime.now(_tz3.utc),
        customer_name=cust.full_name if cust else None,
        customer_mobile=cust_user.mobile_number if cust_user else None,
        city_name=city.name if city else None,
        pickup_location=cb.pickup_location,
        drop_location=cb.drop_location,
        trip_type=cb.trip_type,
        vehicle_category_name=cat_name,
        vehicle_reg=vehicle_reg,
        vehicle_model=vehicle_model,
        driver_name=driver_name,
        partner_name=partner_name,
        trip_started_at=cb.trip_started_at,
        trip_ended_at=cb.trip_ended_at,
        trip_start_km=float(cb.trip_start_km) if cb.trip_start_km is not None else None,
        trip_end_km=float(cb.trip_end_km) if cb.trip_end_km is not None else None,
        actual_distance=(
            float(cb.actual_distance) if cb.actual_distance is not None else None
        ),
        estimated_amount=float(cb.estimated_amount) if cb.estimated_amount else None,
        final_amount=float(cb.final_amount or 0),
        night_charge=float(cb.night_charge_amount or 0),
        coupon_discount=coupon_discount,
        advance_paid=advance_paid,
        payment_mode=cb.payment_mode,
        payment_collected_by=cb.payment_collected_by,
        platform_commission=(
            float(cb.platform_commission) if cb.platform_commission else None
        ),
        is_tax_invoice=bool(getattr(cb, "is_tax_invoice", False)),
        gst_rate=float(cb.gst_rate) if getattr(cb, "gst_rate", None) else 0.0,
        gst_amount=float(cb.gst_amount) if getattr(cb, "gst_amount", None) else 0.0,
        platform_name=cfg.get("PLATFORM_NAME", "WayTero"),
        platform_logo_url=cfg.get("PLATFORM_LOGO_URL", ""),
        business_legal_name=cfg.get("BUSINESS_LEGAL_NAME", ""),
        business_gst_number=cfg.get("BUSINESS_GST_NUMBER", ""),
        business_registered_address=cfg.get("BUSINESS_REGISTERED_ADDRESS", ""),
        support_email=cfg.get("SUPPORT_EMAIL", ""),
        support_phone=cfg.get("SUPPORT_PHONE", ""),
    )

    filename = f"Invoice_{cb.invoice_number}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ════════════════════════════════════════════════════════════════
# ADVANCE PAYMENT — partner side
#
# The partner can take an advance on a booking assigned to them, and the money
# then sits on the partner side of the ledger until settlement nets it off.
#
# Two asymmetries against the admin routes, both deliberate:
#   • received_by is restricted to PARTNER | DRIVER. A partner cannot record the
#     platform as having received money — that is the platform's own assertion,
#     and it decides the settlement direction.
#   • There is no void route. Releasing the one-advance-per-booking lock is a
#     platform decision; a partner who mis-keys an advance asks admin to void it.
#
# All other rules come from the shared service, so the two portals cannot drift.
#
# Doc Ref: BRD Part 3 §45 — Advance collection & settlement custody
# ════════════════════════════════════════════════════════════════


class PartnerCollectAdvanceRequest(BaseModel):
    amount: float
    payment_mode: str  # CASH | UPI
    received_by: str  # PARTNER | DRIVER
    reference_note: Optional[str] = None


@router.get(
    "/me/bookings/{booking_number}/advance",
    summary="Partner views the advance on a booking + collection eligibility",
    tags=["Partner Bookings"],
)
async def partner_get_advance(
    booking_number: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    partner_id = await _resolve_partner_id(db, current_user["sub"])
    _, cb, _ = await _get_partner_cab_booking(db, booking_number, partner_id)

    data = await advance_service.get_eligibility(db, cb.id)
    # The partner form never offers ADMIN, so filter it out of the options the
    # service reports rather than letting the UI render a receiver it can't send.
    data["allowed_receivers"] = [
        r for r in data["allowed_receivers"] if r != advance_service.RECEIVER_ADMIN
    ]
    data["modes_by_receiver"] = {
        r: m
        for r, m in data["modes_by_receiver"].items()
        if r != advance_service.RECEIVER_ADMIN
    }
    if data["can_collect"] and not data["allowed_receivers"]:
        data["can_collect"] = False
        data["blocked_reason"] = (
            "No driver is assigned yet — assign a driver before collecting an advance."
        )

    return success_response("Advance details retrieved successfully", data)


@router.post(
    "/me/bookings/{booking_number}/advance",
    summary="Partner collects an advance payment from the customer",
    tags=["Partner Bookings"],
)
async def partner_collect_advance(
    booking_number: str,
    payload: PartnerCollectAdvanceRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    partner_id = await _resolve_partner_id(db, current_user["sub"])
    _, cb, _ = await _get_partner_cab_booking(db, booking_number, partner_id)

    receiver = (payload.received_by or "").strip().upper()
    if receiver not in advance_service.PARTNER_SIDE_RECEIVERS:
        raise HTTPException(
            400,
            "A partner can only record an advance as received by PARTNER or DRIVER. "
            "Ask admin to record advances collected by the platform.",
        )

    advance = await advance_service.create_advance(
        db,
        cab_booking_id=cb.id,
        amount=payload.amount,
        payment_mode=payload.payment_mode,
        received_by=receiver,
        user_id=current_user["sub"],
        source_role="PARTNER",
        reference_note=payload.reference_note,
    )

    return success_response(
        f"Advance of Rs. {float(advance['amount']):,.2f} recorded. "
        f"Receipt {advance['receipt_number']}.",
        {
            "receipt_number": advance["receipt_number"],
            "amount": float(advance["amount"]),
            "payment_mode": advance["payment_mode"],
            "received_by": advance["received_by"],
            "collected_at": (
                advance["collected_at"].isoformat() if advance["collected_at"] else None
            ),
            "fare": advance["fare"],
            "balance_after_advance": advance["balance_after_advance"],
        },
    )


@router.get(
    "/me/bookings/{booking_number}/advance/receipt",
    summary="Partner downloads the advance payment receipt PDF",
    tags=["Partner Bookings"],
)
async def partner_download_advance_receipt(
    booking_number: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    partner_id = await _resolve_partner_id(db, current_user["sub"])
    _, cb, _ = await _get_partner_cab_booking(db, booking_number, partner_id)

    doc = await advance_service.build_receipt_pdf(db, cb.id)
    return Response(
        content=doc["pdf"],
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{doc["filename"]}"'},
    )


# ════════════════════════════════════════════════════════════════
# BREAKDOWN / SWAP — partner-side surface
# Doc Ref: Spec section "Cab Breakdown → Vehicle Swap (in-trip)"
#
# Partners get two endpoints (under the same /me/bookings/{n}/... path):
#   POST /me/bookings/{booking_number}/report-breakdown
#     — partner reports on driver's behalf; partner can self-serve when
#       the driver can't reach the app.
#   POST /me/bookings/{booking_number}/swap-vehicle
#     — same-partner swap, only to a vehicle/driver belonging to the
#       partner themselves. Honours PARTNER_SELF_SERVE_SWAP_ENABLED.
#
# Cross-partner handover is admin-only — partner can't hand off to another
# partner (admin must arrange that).
# ════════════════════════════════════════════════════════════════


class _PartnerReportBreakdownRequest(BaseModel):
    reason_code: str
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    notes: Optional[str] = None


class _PartnerSwapVehicleRequest(BaseModel):
    new_vehicle_id: int
    new_driver_id: int
    notes: Optional[str] = None


@router.post(
    "/me/bookings/{booking_number}/report-breakdown",
    tags=["Partner Bookings"],
    summary="Partner reports a vehicle breakdown for an active booking",
)
async def partner_report_breakdown(
    booking_number: str,
    payload: _PartnerReportBreakdownRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Partner logs a breakdown on behalf of their driver. Validated the
    same way as the admin endpoint — the booking must be in DRIVER_ASSIGNED
    or STARTED, the partner must own the active assignment. Re-reporting
    an already-broken-down booking just refreshes the location/notes.
    """
    from decimal import Decimal
    from uuid import UUID as _UUID

    partner_id = await _resolve_partner_id(db, current_user["sub"])
    _, cb, _ = await _get_partner_cab_booking(db, booking_number, partner_id)

    snapshot = await breakdown_service.report_breakdown(
        db,
        cab_booking_id=cb.id,
        reported_by=breakdown_service.REPORTER_PARTNER,
        reported_by_user_id=(
            _UUID(current_user["sub"]) if current_user.get("sub") else None
        ),
        reporter_partner_id=partner_id,
        reporter_driver_id=None,
        reason_code=payload.reason_code,
        latitude=(
            Decimal(str(payload.latitude)) if payload.latitude is not None else None
        ),
        longitude=(
            Decimal(str(payload.longitude)) if payload.longitude is not None else None
        ),
        notes=payload.notes,
    )
    return success_response(
        "Breakdown reported by partner",
        snapshot,
    )


@router.post(
    "/me/bookings/{booking_number}/swap-vehicle",
    tags=["Partner Bookings"],
    summary="Partner self-serves a swap to their own other vehicle/driver",
)
async def partner_swap_vehicle(
    booking_number: str,
    payload: _PartnerSwapVehicleRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Same as admin POST /admin/cab-ops/breakdown/{cab_id}/swap-same-partner
    but called from the partner portal. Restricted to swapping within the
    partner's own fleet. Cross-partner handover is admin-only.

    Behaviour mirrors the spec: same partner → payout/commission unchanged.
    """
    from uuid import UUID as _UUID

    partner_id = await _resolve_partner_id(db, current_user["sub"])
    _, cb, _ = await _get_partner_cab_booking(db, booking_number, partner_id)

    snapshot = await breakdown_service.swap_vehicle_same_partner(
        db,
        cab_booking_id=cb.id,
        new_vehicle_id=payload.new_vehicle_id,
        new_driver_id=payload.new_driver_id,
        performed_by=breakdown_service.REPORTER_PARTNER,
        performed_by_user_id=(
            _UUID(current_user["sub"]) if current_user.get("sub") else None
        ),
        performed_by_partner_id=partner_id,
    )
    return success_response(
        "Vehicle swapped within your fleet",
        snapshot,
    )


@router.get(
    "/me/breakdown/reasons",
    tags=["Partner Bookings"],
    summary="Breakdown reasons exposed to the partner portal",
)
async def list_breakdown_reasons_for_partner(
    current_user: dict = Depends(get_current_user),
):
    from app.modules.partner.constants import BREAKDOWN_REASONS

    return success_response(
        "Breakdown reasons",
        {"items": BREAKDOWN_REASONS},
    )
