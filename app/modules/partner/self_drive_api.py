# ============================================================
# WAYTERO — PARTNER SELF-DRIVE RENTAL
# File: app/modules/partner/self_drive_api.py
# Prefix: /partners  (registered in app/api/router.py)
# Doc Ref: Docs/01_Business_Requirements/SELF_DRIVE_CAR_RENTAL_V1.md
#
# The partner accepts the rental, performs the joint hand-over inspection
# (odometer, fuel, photos, OTP) and the return inspection. The partner never
# edits money: extra hours, fuel shortfall, damage and the deposit are decided
# by the office on the admin close screen.
# ============================================================

import json
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.modules.partner.models import Partner
from sqlalchemy import select

router = APIRouter()


async def _partner_id(db: AsyncSession, user_uuid: str) -> int:
    p = (
        await db.execute(select(Partner).where(Partner.user_id == UUID(user_uuid)))
    ).scalar_one_or_none()
    if not p:
        raise HTTPException(404, "Partner profile not found for this user.")
    return p.id


class AcceptIn(BaseModel):
    vehicle_id: Optional[int] = Field(None, gt=0)
    note: Optional[str] = Field(None, max_length=500)


class RejectIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500)


class InspectionIn(BaseModel):
    odometer_km: float = Field(..., ge=0)
    fuel_percent: int = Field(..., ge=0, le=100)
    photos: List[str] = Field(default_factory=list)
    damage_notes: Optional[str] = Field(None, max_length=2000)
    accessories: List[str] = Field(default_factory=list)
    checklist: List[str] = Field(default_factory=list)
    customer_otp_verified: bool = False


def _out(row) -> dict:
    data = dict(row)
    for key in (
        "per_day_price",
        "rental_amount",
        "security_deposit",
        "final_amount",
        "paid_amount",
        "extra_hour_amount",
        "fuel_shortfall_amount",
        "damage_amount",
        "challan_amount",
        "platform_commission",
        "partner_payout",
    ):
        if key in data:
            data[key] = float(data.get(key) or 0)
    return data


_SELECT = """
    SELECT b.*, c.name AS car_name, c.slug AS car_slug, c.image_url AS car_image_url,
           ci.name AS city_name, v.registration_number AS vehicle_registration
      FROM self_drive_bookings b
      LEFT JOIN self_drive_cars c ON c.id = b.self_drive_car_id
      LEFT JOIN cities ci ON ci.id = b.city_id
      LEFT JOIN vehicles v ON v.id = b.vehicle_id
"""


async def _mine(db: AsyncSession, partner_id: int, booking_id: int):
    row = (
        (
            await db.execute(
                text(_SELECT + " WHERE b.id = :id AND b.partner_id = :pid"),
                {"id": booking_id, "pid": partner_id},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(404, "Self-drive booking not found.")
    return row


@router.get("/me/self-drive/bookings", tags=["Partner Self-Drive"])
async def list_my_rentals(
    status: Optional[str] = Query(None, max_length=40),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    pid = await _partner_id(db, current_user["sub"])
    sql = _SELECT + " WHERE b.partner_id = :pid"
    params: dict = {"pid": pid}
    if status:
        sql += " AND b.status = :status"
        params["status"] = status.upper()
    sql += " ORDER BY b.created_at DESC LIMIT 200"
    rows = (await db.execute(text(sql), params)).mappings().all()
    return [_out(r) for r in rows]


@router.get("/me/self-drive/bookings/{booking_id}", tags=["Partner Self-Drive"])
async def get_my_rental(
    booking_id: int,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    pid = await _partner_id(db, current_user["sub"])
    row = await _mine(db, pid, booking_id)
    out = _out(row)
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
    out["inspections"] = [dict(i) for i in inspections]
    return out


@router.post("/me/self-drive/bookings/{booking_id}/accept", tags=["Partner Self-Drive"])
async def accept_rental(
    booking_id: int,
    payload: AcceptIn,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    pid = await _partner_id(db, current_user["sub"])
    row = await _mine(db, pid, booking_id)
    if row["status"] != "PENDING_PARTNER_ACCEPTANCE":
        raise HTTPException(
            status_code=409, detail="This rental is not awaiting your acceptance."
        )

    vehicle_id = payload.vehicle_id or row["vehicle_id"]
    if not vehicle_id:
        raise HTTPException(
            status_code=400, detail="Pick the car that will be handed over."
        )
    vehicle = (
        (
            await db.execute(
                text(
                    "SELECT id, partner_id, is_self_drive, status FROM vehicles "
                    "WHERE id = :id AND deleted_at IS NULL"
                ),
                {"id": vehicle_id},
            )
        )
        .mappings()
        .first()
    )
    if not vehicle or vehicle["partner_id"] != pid:
        raise HTTPException(status_code=400, detail="That car is not in your fleet.")
    if not vehicle["is_self_drive"] or vehicle["status"] != "ACTIVE":
        raise HTTPException(
            status_code=400, detail="That car is not active for self-drive rentals."
        )
    clash = (
        await db.execute(
            text(
                "SELECT 1 FROM self_drive_bookings WHERE vehicle_id = :vid "
                "AND status = 'ON_RENT' AND id <> :id LIMIT 1"
            ),
            {"vid": vehicle_id, "id": booking_id},
        )
    ).scalar()
    if clash:
        raise HTTPException(status_code=409, detail="That car is already out on rent.")

    await db.execute(
        text(
            "UPDATE self_drive_bookings SET status = 'ASSIGNED', vehicle_id = :vid, "
            "updated_at = NOW() WHERE id = :id"
        ),
        {"vid": vehicle_id, "id": booking_id},
    )
    await db.execute(
        text(
            "INSERT INTO booking_timelines "
            "(master_booking_id, event_type, event_description, event_timestamp) "
            "VALUES (:mb, 'SELF_DRIVE_ACCEPTED', :description, NOW())"
        ),
        {
            "mb": row["master_booking_id"],
            "description": payload.note or "Partner accepted the self-drive rental.",
        },
    )
    return await get_my_rental(booking_id, current_user, db)


@router.post("/me/self-drive/bookings/{booking_id}/reject", tags=["Partner Self-Drive"])
async def reject_rental(
    booking_id: int,
    payload: RejectIn,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    pid = await _partner_id(db, current_user["sub"])
    row = await _mine(db, pid, booking_id)
    if row["status"] != "PENDING_PARTNER_ACCEPTANCE":
        raise HTTPException(
            status_code=409, detail="This rental is not awaiting your acceptance."
        )
    await db.execute(
        text(
            "UPDATE self_drive_bookings SET status = 'PENDING_ASSIGNMENT', "
            "partner_id = NULL, vehicle_id = NULL, updated_at = NOW() WHERE id = :id"
        ),
        {"id": booking_id},
    )
    await db.execute(
        text(
            "INSERT INTO booking_timelines "
            "(master_booking_id, event_type, event_description, event_timestamp) "
            "VALUES (:mb, 'SELF_DRIVE_REJECTED', :description, NOW())"
        ),
        {"mb": row["master_booking_id"], "description": payload.reason},
    )
    return {"success": True, "message": "Rental declined and returned to the office."}


@router.post(
    "/me/self-drive/bookings/{booking_id}/handover", tags=["Partner Self-Drive"]
)
async def handover(
    booking_id: int,
    payload: InspectionIn,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    pid = await _partner_id(db, current_user["sub"])
    row = await _mine(db, pid, booking_id)
    if row["status"] != "ASSIGNED":
        raise HTTPException(
            status_code=409, detail="This rental is not ready for hand-over."
        )
    if not payload.photos:
        raise HTTPException(
            status_code=400, detail="At least one hand-over photo is required."
        )

    now = datetime.now(timezone.utc)
    # The rental clock starts at hand-over, not at the booked time, so a late
    # hand-over never costs the customer a day.
    return_due = now + timedelta(days=int(row["days"] or 1))
    await db.execute(
        text(
            "INSERT INTO self_drive_inspections "
            "(booking_id, kind, odometer_km, fuel_percent, photos, damage_notes, "
            "accessories, checklist, customer_otp_verified, recorded_by_user_id, "
            "recorded_by_role, recorded_at) "
            "VALUES (:id, 'HANDOVER', :odo, :fuel, CAST(:photos AS jsonb), :damage, "
            "CAST(:accessories AS jsonb), CAST(:checklist AS jsonb), :otp, :uid, "
            "'PARTNER', NOW())"
        ),
        {
            "id": booking_id,
            "odo": payload.odometer_km,
            "fuel": payload.fuel_percent,
            "photos": json.dumps(payload.photos),
            "damage": payload.damage_notes,
            "accessories": json.dumps(payload.accessories),
            "checklist": json.dumps(payload.checklist),
            "otp": payload.customer_otp_verified,
            "uid": current_user["sub"],
        },
    )
    await db.execute(
        text(
            "UPDATE self_drive_bookings SET status = 'ON_RENT', "
            "handed_over_at = :now, return_due_at = :due, updated_at = NOW() "
            "WHERE id = :id"
        ),
        {"now": now, "due": return_due, "id": booking_id},
    )
    await db.execute(
        text(
            "INSERT INTO booking_timelines "
            "(master_booking_id, event_type, event_description, event_timestamp) "
            "VALUES (:mb, 'SELF_DRIVE_HANDED_OVER', :description, NOW())"
        ),
        {
            "mb": row["master_booking_id"],
            "description": f"Handed over at {now:%d %b %Y %H:%M}; "
            f"return due {return_due:%d %b %Y %H:%M}.",
        },
    )
    return await get_my_rental(booking_id, current_user, db)


@router.post("/me/self-drive/bookings/{booking_id}/return", tags=["Partner Self-Drive"])
async def return_rental(
    booking_id: int,
    payload: InspectionIn,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    pid = await _partner_id(db, current_user["sub"])
    row = await _mine(db, pid, booking_id)
    if row["status"] != "ON_RENT":
        raise HTTPException(status_code=409, detail="This rental is not on rent.")
    if not payload.photos:
        raise HTTPException(
            status_code=400, detail="At least one return photo is required."
        )

    await db.execute(
        text(
            "INSERT INTO self_drive_inspections "
            "(booking_id, kind, odometer_km, fuel_percent, photos, damage_notes, "
            "accessories, checklist, customer_otp_verified, recorded_by_user_id, "
            "recorded_by_role, recorded_at) "
            "VALUES (:id, 'RETURN', :odo, :fuel, CAST(:photos AS jsonb), :damage, "
            "CAST(:accessories AS jsonb), CAST(:checklist AS jsonb), :otp, :uid, "
            "'PARTNER', NOW())"
        ),
        {
            "id": booking_id,
            "odo": payload.odometer_km,
            "fuel": payload.fuel_percent,
            "photos": json.dumps(payload.photos),
            "damage": payload.damage_notes,
            "accessories": json.dumps(payload.accessories),
            "checklist": json.dumps(payload.checklist),
            "otp": payload.customer_otp_verified,
            "uid": current_user["sub"],
        },
    )
    await db.execute(
        text(
            "UPDATE self_drive_bookings SET status = 'RETURNED', returned_at = NOW(), "
            "updated_at = NOW() WHERE id = :id"
        ),
        {"id": booking_id},
    )
    await db.execute(
        text(
            "INSERT INTO booking_timelines "
            "(master_booking_id, event_type, event_description, event_timestamp) "
            "VALUES (:mb, 'SELF_DRIVE_RETURNED', :description, NOW())"
        ),
        {
            "mb": row["master_booking_id"],
            "description": "Car returned; the office will finalise the bill "
            "and the deposit.",
        },
    )
    return await get_my_rental(booking_id, current_user, db)
