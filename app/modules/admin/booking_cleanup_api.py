# ============================================================
# WAYTERO — ADMIN BOOKING CLEANUP API
# File: app/modules/admin/booking_cleanup_api.py
# Prefix: /admin/bookings/cleanup  (registered in api/router.py)
# Doc Ref:
#   Admin API §11 — Booking Operations
#   DB Schema Part 4 — Booking Engine
#   DB Schema Part 7 — Finance (payments, settlements)
#
# Two destructive housekeeping actions, both behind the signed-in admin's
# dashboard MPIN:
#
#   1. Delete one master booking and every row that exists only because of it
#      — cabs, hotels, tours, assignments, payments, advances, timelines,
#      notes, notifications, coupons. This is what removes test / duplicate
#      bookings before go-live.
#   2. Reset invoice and booking numbering once the booking tables are empty,
#      so the first real booking is MT-…-00001 and the first invoice is
#      WT-INV-…-00001 again.
#
# Guardrails that are deliberate:
#   • MPIN is checked on the server, not just in the browser.
#   • A booking with a settlement line or a driver cash-collection line is
#     refused: that money has already moved through a payout batch, and
#     deleting the line would leave the batch totals lying. Reverse the
#     settlement first.
#   • Reset is refused while any booking, payment or receipt row remains.
#   • Every delete/reset writes an audit row with what was removed.
# ============================================================

from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.branch_scope import BranchScope, get_branch_scope, require_path_row_scope
from app.core.branch_scope_gate import require_declared_branch_scope
from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.exceptions import BusinessException, ResourceNotFoundException
from app.modules.admin.services.audit_logger import AuditLogger
from app.modules.auth.api import get_auth_service
from app.modules.auth.services import AuthService
from app.shared.responses.base import success_response

# Master bookings outside the caller's branch are invisible here exactly as
# they are on the bookings list — same 404 for "missing" and "not yours".
require_cleanup_scope = require_path_row_scope(
    table="master_bookings",
    id_param="booking_id",
    city_column="city_id",
    allow_unassigned=False,
    label="Booking",
)

router = APIRouter(
    dependencies=[
        Depends(require_roles("SUPER_ADMIN")),
        Depends(require_declared_branch_scope),
        Depends(require_cleanup_scope),
    ]
)


# ════════════════════════════════════════════════════════════════
# SCHEMAS
# ════════════════════════════════════════════════════════════════


class DeleteBookingRequest(BaseModel):
    # The PIN is a second signature on an irreversible action. Six digits is
    # the policy; min_length=6 keeps a truncated value out of the verifier.
    mpin: str = Field(min_length=6, max_length=6)
    reason: Optional[str] = Field(default=None, max_length=255)


class ResetNumberingRequest(BaseModel):
    mpin: str = Field(min_length=6, max_length=6)


class CleanupPreview(BaseModel):
    booking_id: int
    booking_number: str
    customer_name: Optional[str] = None
    customer_mobile: Optional[str] = None
    booking_status: str
    journey_start_date: Optional[str] = None
    created_at: Optional[str] = None
    total_amount: float = 0.0
    counts: dict[str, int]
    money: dict[str, float]
    blockers: list[str]
    can_delete: bool


# Order matters: every statement below deletes rows whose children are already
# gone. Keep new tables next to the parent they hang off, not appended at the
# end, or a later delete will hit a foreign key.
DELETE_STATEMENTS: list[tuple[str, str]] = [
    # Payment ledger children first — they have no cascade back to payments.
    (
        "gst_invoices",
        "DELETE FROM gst_invoices WHERE payment_id IN "
        "(SELECT id FROM payments WHERE master_booking_id = :bid)",
    ),
    (
        "payment_transactions",
        "DELETE FROM payment_transactions WHERE payment_id IN "
        "(SELECT id FROM payments WHERE master_booking_id = :bid)",
    ),
    (
        "refunds",
        "DELETE FROM refunds WHERE payment_id IN "
        "(SELECT id FROM payments WHERE master_booking_id = :bid)",
    ),
    (
        "wallet_recharges",
        "DELETE FROM wallet_recharges WHERE payment_id IN "
        "(SELECT id FROM payments WHERE master_booking_id = :bid)",
    ),
    ("payments", "DELETE FROM payments WHERE master_booking_id = :bid"),
    # Hotel stay children, then split events (both columns), then the stays.
    (
        "hotel_reservation_split_events",
        """
        DELETE FROM hotel_reservation_split_events
        WHERE original_reservation_id IN
              (SELECT id FROM hotel_reservations WHERE master_booking_id = :bid)
           OR new_reservation_id IN
              (SELECT id FROM hotel_reservations WHERE master_booking_id = :bid)
        """,
    ),
    (
        "hotel_reservation_guests",
        "DELETE FROM hotel_reservation_guests WHERE reservation_id IN "
        "(SELECT id FROM hotel_reservations WHERE master_booking_id = :bid)",
    ),
    (
        "hotel_checkins",
        "DELETE FROM hotel_checkins WHERE reservation_id IN "
        "(SELECT id FROM hotel_reservations WHERE master_booking_id = :bid)",
    ),
    (
        "hotel_checkouts",
        "DELETE FROM hotel_checkouts WHERE reservation_id IN "
        "(SELECT id FROM hotel_reservations WHERE master_booking_id = :bid)",
    ),
    (
        "reservation_cancellations",
        "DELETE FROM reservation_cancellations WHERE hotel_reservation_id IN "
        "(SELECT id FROM hotel_reservations WHERE master_booking_id = :bid)",
    ),
    (
        "tds_deduction_records",
        """
        DELETE FROM tds_deduction_records
        WHERE cab_booking_id IN
              (SELECT id FROM cab_bookings WHERE master_booking_id = :bid)
           OR hotel_reservation_id IN
              (SELECT id FROM hotel_reservations WHERE master_booking_id = :bid)
        """,
    ),
    # Offers / disbursements tied to this booking or its services.
    (
        "pending_coupon_disbursements",
        """
        DELETE FROM pending_coupon_disbursements
        WHERE master_booking_id = :bid
           OR cab_booking_id IN
              (SELECT id FROM cab_bookings WHERE master_booking_id = :bid)
           OR hotel_reservation_id IN
              (SELECT id FROM hotel_reservations WHERE master_booking_id = :bid)
           OR tour_booking_id IN
              (SELECT id FROM tour_bookings WHERE master_booking_id = :bid)
        """,
    ),
    (
        "booking_cancellation_requests",
        """
        DELETE FROM booking_cancellation_requests
        WHERE master_booking_id = :bid
           OR cab_booking_id IN
              (SELECT id FROM cab_bookings WHERE master_booking_id = :bid)
           OR hotel_reservation_id IN
              (SELECT id FROM hotel_reservations WHERE master_booking_id = :bid)
           OR tour_booking_id IN
              (SELECT id FROM tour_bookings WHERE master_booking_id = :bid)
        """,
    ),
    # coupon_usages has ON DELETE RESTRICT against master_bookings: this is the
    # row that would otherwise fail the whole delete.
    (
        "coupon_usages",
        """
        DELETE FROM coupon_usages
        WHERE master_booking_id = :bid
           OR cab_booking_id IN
              (SELECT id FROM cab_bookings WHERE master_booking_id = :bid)
           OR hotel_reservation_id IN
              (SELECT id FROM hotel_reservations WHERE master_booking_id = :bid)
           OR tour_booking_id IN
              (SELECT id FROM tour_bookings WHERE master_booking_id = :bid)
        """,
    ),
    # A split stay can point at an original reservation outside this booking;
    # null those links so the self-FK does not hold the rows down.
    (
        "hotel_original_links",
        """
        UPDATE hotel_reservations SET original_reservation_id = NULL
        WHERE original_reservation_id IN
              (SELECT id FROM hotel_reservations WHERE master_booking_id = :bid)
        """,
    ),
    (
        "hotel_advance_payments",
        "DELETE FROM hotel_advance_payments WHERE master_booking_id = :bid",
    ),
    (
        "hotel_reservations",
        "DELETE FROM hotel_reservations WHERE master_booking_id = :bid",
    ),
    # Cab trip execution + cash / advance records.
    (
        "driver_trip_points",
        "DELETE FROM driver_trip_points WHERE cab_booking_id IN "
        "(SELECT id FROM cab_bookings WHERE master_booking_id = :bid)",
    ),
    (
        "trip_distance_reviews",
        "DELETE FROM trip_distance_reviews WHERE cab_booking_id IN "
        "(SELECT id FROM cab_bookings WHERE master_booking_id = :bid)",
    ),
    (
        "driver_cash_collection_items",
        "DELETE FROM driver_cash_collection_items WHERE cab_booking_id IN "
        "(SELECT id FROM cab_bookings WHERE master_booking_id = :bid)",
    ),
    (
        "payment_qr_codes",
        """
        DELETE FROM payment_qr_codes
        WHERE master_booking_id = :bid
           OR cab_booking_id IN
              (SELECT id FROM cab_bookings WHERE master_booking_id = :bid)
        """,
    ),
    ("payment_orders", "DELETE FROM payment_orders WHERE master_booking_id = :bid"),
    ("advance_payments", "DELETE FROM advance_payments WHERE master_booking_id = :bid"),
    (
        "cab_booking_assignments",
        "DELETE FROM cab_booking_assignments WHERE cab_booking_id IN "
        "(SELECT id FROM cab_bookings WHERE master_booking_id = :bid)",
    ),
    # Tour children, then the tour bookings.
    (
        "tour_participants",
        "DELETE FROM tour_participants WHERE tour_booking_id IN "
        "(SELECT id FROM tour_bookings WHERE master_booking_id = :bid)",
    ),
    (
        "tour_advance_payments",
        "DELETE FROM tour_advance_payments WHERE tour_booking_id IN "
        "(SELECT id FROM tour_bookings WHERE master_booking_id = :bid)",
    ),
    (
        "tour_booking_charges",
        "DELETE FROM tour_booking_charges WHERE tour_booking_id IN "
        "(SELECT id FROM tour_bookings WHERE master_booking_id = :bid)",
    ),
    (
        "tour_bookings",
        "DELETE FROM tour_bookings WHERE master_booking_id = :bid",
    ),
    # Cab rows before booking_services (hotel_reservations.booking_service_id).
    ("cab_bookings", "DELETE FROM cab_bookings WHERE master_booking_id = :bid"),
    # The master booking's own children.
    (
        "booking_timelines",
        "DELETE FROM booking_timelines WHERE master_booking_id = :bid",
    ),
    (
        "booking_cancellations",
        "DELETE FROM booking_cancellations WHERE master_booking_id = :bid",
    ),
    ("booking_reviews", "DELETE FROM booking_reviews WHERE master_booking_id = :bid"),
    (
        "booking_documents",
        "DELETE FROM booking_documents WHERE master_booking_id = :bid",
    ),
    ("booking_notes", "DELETE FROM booking_notes WHERE master_booking_id = :bid"),
    ("booking_contacts", "DELETE FROM booking_contacts WHERE master_booking_id = :bid"),
    ("booking_services", "DELETE FROM booking_services WHERE master_booking_id = :bid"),
    # Soft references: these rows name the booking but carry no FK.
    ("booking_events", "DELETE FROM booking_events WHERE master_booking_id = :bid"),
    (
        "notification_outbox",
        "DELETE FROM notification_outbox WHERE booking_id = :bid",
    ),
    (
        "customer_care_logs",
        "DELETE FROM customer_care_logs WHERE booking_id = :bid",
    ),
    ("settlement_items", "DELETE FROM settlement_items WHERE booking_id = :bid"),
    ("master_bookings", "DELETE FROM master_bookings WHERE id = :bid"),
]


async def _booking_header(db: AsyncSession, booking_id: int) -> dict[str, Any]:
    row = (
        (
            await db.execute(
                text(
                    """
                    SELECT mb.id, mb.booking_number, mb.booking_status,
                           mb.journey_start_date, mb.created_at, mb.total_amount,
                           c.first_name, c.last_name, u.mobile_number
                    FROM master_bookings mb
                    JOIN customers c ON c.id = mb.customer_id
                    LEFT JOIN users u ON u.id = c.user_id
                    WHERE mb.id = :bid
                    """
                ),
                {"bid": booking_id},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise ResourceNotFoundException("Booking", booking_id)
    return dict(row)


async def _cleanup_counts(db: AsyncSession, booking_id: int) -> dict[str, Any]:
    row = (
        (
            await db.execute(
                text(
                    """
                    SELECT
                      (SELECT COUNT(*) FROM cab_bookings
                        WHERE master_booking_id = :bid) AS cabs,
                      (SELECT COUNT(*) FROM hotel_reservations
                        WHERE master_booking_id = :bid) AS hotels,
                      (SELECT COUNT(*) FROM tour_bookings
                        WHERE master_booking_id = :bid) AS tours,
                      (SELECT COUNT(*) FROM cab_booking_assignments
                        WHERE cab_booking_id IN (SELECT id FROM cab_bookings
                          WHERE master_booking_id = :bid)) AS assignments,
                      (SELECT COUNT(*) FROM payments
                        WHERE master_booking_id = :bid) AS payments,
                      (SELECT COALESCE(SUM(amount), 0) FROM payments
                        WHERE master_booking_id = :bid) AS payments_total,
                      (SELECT COUNT(*) FROM advance_payments
                        WHERE master_booking_id = :bid) AS advances,
                      (SELECT COALESCE(SUM(amount - refunded_amount), 0)
                        FROM advance_payments
                        WHERE master_booking_id = :bid
                          AND status = 'ACTIVE') AS advances_held,
                      (SELECT COUNT(*) FROM booking_timelines
                        WHERE master_booking_id = :bid) AS timeline_events,
                      (SELECT COUNT(*) FROM booking_notes
                        WHERE master_booking_id = :bid) AS notes,
                      (SELECT COUNT(*) FROM booking_documents
                        WHERE master_booking_id = :bid) AS documents,
                      (SELECT COUNT(*) FROM coupon_usages
                        WHERE master_booking_id = :bid) AS coupon_usages,
                      (SELECT COUNT(*) FROM notification_outbox
                        WHERE booking_id = :bid) AS notifications,
                      (SELECT COUNT(*) FROM settlement_items
                        WHERE booking_id = :bid) AS settlement_items,
                      (SELECT COUNT(*) FROM driver_cash_collection_items
                        WHERE cab_booking_id IN (SELECT id FROM cab_bookings
                          WHERE master_booking_id = :bid)) AS cash_collection_items
                    """
                ),
                {"bid": booking_id},
            )
        )
        .mappings()
        .first()
    )
    return dict(row) if row else {}


def _preview_payload(header: dict[str, Any], counts: dict[str, Any]) -> dict[str, Any]:
    names = ["first_name", "last_name"]
    customer_name = " ".join(filter(None, [header.get(n) for n in names])) or None

    blockers: list[str] = []
    if int(counts.get("settlement_items") or 0) > 0:
        blockers.append(
            "This booking is part of a partner settlement. Reverse that "
            "settlement line before deleting the booking."
        )
    if int(counts.get("cash_collection_items") or 0) > 0:
        blockers.append(
            "This booking is in a driver cash-collection batch. Reverse or "
            "reconcile that batch before deleting the booking."
        )

    return {
        "booking_id": int(header["id"]),
        "booking_number": header["booking_number"],
        "customer_name": customer_name,
        "customer_mobile": header.get("mobile_number"),
        "booking_status": header["booking_status"],
        "journey_start_date": (
            header["journey_start_date"].isoformat()
            if header.get("journey_start_date")
            else None
        ),
        "created_at": (
            header["created_at"].isoformat() if header.get("created_at") else None
        ),
        "total_amount": float(header.get("total_amount") or Decimal("0")),
        "counts": {
            "cabs": int(counts.get("cabs") or 0),
            "hotels": int(counts.get("hotels") or 0),
            "tours": int(counts.get("tours") or 0),
            "assignments": int(counts.get("assignments") or 0),
            "payments": int(counts.get("payments") or 0),
            "advances": int(counts.get("advances") or 0),
            "timeline_events": int(counts.get("timeline_events") or 0),
            "notes": int(counts.get("notes") or 0),
            "documents": int(counts.get("documents") or 0),
            "coupon_usages": int(counts.get("coupon_usages") or 0),
            "notifications": int(counts.get("notifications") or 0),
            "settlement_items": int(counts.get("settlement_items") or 0),
            "cash_collection_items": int(counts.get("cash_collection_items") or 0),
        },
        "money": {
            "payments_total": float(counts.get("payments_total") or Decimal("0")),
            "advances_held": float(counts.get("advances_held") or Decimal("0")),
        },
        "blockers": blockers,
        "can_delete": not blockers,
    }


# ════════════════════════════════════════════════════════════════
# PREVIEW — GET /admin/bookings/cleanup/{booking_id}/preview
# ════════════════════════════════════════════════════════════════


@router.get("/{booking_id}/preview", tags=["Admin Booking Cleanup"])
async def preview_booking_cleanup(
    booking_id: int,
    db: AsyncSession = Depends(get_db),
):
    """What deleting this booking would remove, and whether it is allowed."""
    header = await _booking_header(db, booking_id)
    counts = await _cleanup_counts(db, booking_id)
    return success_response(
        "Booking cleanup preview retrieved successfully",
        _preview_payload(header, counts),
    )


# ════════════════════════════════════════════════════════════════
# DELETE — POST /admin/bookings/cleanup/{booking_id}/delete
# ════════════════════════════════════════════════════════════════


@router.post("/{booking_id}/delete", tags=["Admin Booking Cleanup"])
async def delete_booking(
    booking_id: int,
    payload: DeleteBookingRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service),
    scope: BranchScope = Depends(get_branch_scope),
):
    """Delete one booking and all of its dependent rows, after MPIN check.

    The row is locked first so two admins cannot race the same booking, and
    the whole graph is removed in one transaction: either every child goes or
    the booking stays exactly as it was.
    """
    locked = (
        await db.execute(
            text("SELECT id FROM master_bookings WHERE id = :bid FOR UPDATE"),
            {"bid": booking_id},
        )
    ).scalar_one_or_none()
    if locked is None:
        raise ResourceNotFoundException("Booking", booking_id)

    header = await _booking_header(db, booking_id)
    counts = await _cleanup_counts(db, booking_id)
    preview = _preview_payload(header, counts)
    if preview["blockers"]:
        raise BusinessException(
            message=preview["blockers"][0],
            code="BOOKING_DELETE_BLOCKED",
            details={"blockers": preview["blockers"]},
        )

    # Server-side PIN verification. Deliberately after the blockers check so a
    # pointless PIN attempt is not counted against the admin's lockout budget.
    await auth_service.verify_mpin(user_id=UUID(current_user["sub"]), mpin=payload.mpin)

    deleted: dict[str, int] = {}
    for table, sql in DELETE_STATEMENTS:
        result = await db.execute(text(sql), {"bid": booking_id})
        if result.rowcount:
            deleted[table] = int(result.rowcount)

    await AuditLogger.log_event(
        db,
        module_name=AuditLogger.MODULE_BOOKING,
        action_type="BOOKING_DELETED",
        user_id=current_user.get("sub"),
        entity_name="master_booking",
        entity_id=booking_id,
        old_values={
            "booking_number": preview["booking_number"],
            "customer_name": preview["customer_name"],
            "booking_status": preview["booking_status"],
            "journey_start_date": preview["journey_start_date"],
            "total_amount": preview["total_amount"],
            "reason": payload.reason,
            "counts": preview["counts"],
            "money": preview["money"],
        },
        new_values={"deleted_rows": deleted},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )

    return success_response(
        f"Booking {preview['booking_number']} deleted.",
        {
            "booking_id": booking_id,
            "booking_number": preview["booking_number"],
            "deleted_rows": deleted,
        },
    )


# ════════════════════════════════════════════════════════════════
# NUMBERING — GET /admin/bookings/cleanup/numbering
#             POST /admin/bookings/cleanup/numbering/reset
# ════════════════════════════════════════════════════════════════


async def _numbering_state(db: AsyncSession) -> dict[str, Any]:
    counts = (
        (
            await db.execute(
                text(
                    """
                    SELECT
                      (SELECT COUNT(*) FROM master_bookings) AS master_bookings,
                      (SELECT COUNT(*) FROM cab_bookings) AS cab_bookings,
                      (SELECT COUNT(*) FROM hotel_reservations) AS hotel_reservations,
                      (SELECT COUNT(*) FROM tour_bookings) AS tour_bookings,
                      (SELECT COUNT(*) FROM payments) AS payments,
                      (SELECT COUNT(*) FROM advance_payments) AS advance_payments
                    """
                )
            )
        )
        .mappings()
        .one()
    )
    sequences = (
        (
            await db.execute(
                text("SELECT kind, last_seq FROM invoice_sequences ORDER BY kind")
            )
        )
        .mappings()
        .all()
    )
    data = {key: int(value or 0) for key, value in dict(counts).items()}
    data["invoice_sequences"] = [
        {"kind": row["kind"], "last_seq": int(row["last_seq"] or 0)}
        for row in sequences
    ]
    data["can_reset"] = all(
        data[key] == 0
        for key in (
            "master_bookings",
            "cab_bookings",
            "hotel_reservations",
            "tour_bookings",
            "payments",
            "advance_payments",
        )
    )
    return data


@router.get("/numbering", tags=["Admin Booking Cleanup"])
async def numbering_state(db: AsyncSession = Depends(get_db)):
    """Whether numbering can be reset, and where each counter currently is."""
    return success_response(
        "Numbering state retrieved successfully", await _numbering_state(db)
    )


@router.post("/numbering/reset", tags=["Admin Booking Cleanup"])
async def reset_numbering(
    payload: ResetNumberingRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service),
):
    """Put invoice and booking numbering back to 1 — only on an empty database.

    Booking numbers are read off the booking tables (`MAX + 1`), so an empty
    table already restarts at 00001. Invoice and payment numbers come from
    `invoice_sequences`, and this zeroes those counters. The tables are locked
    for the check and the reset so a booking created in between cannot slip
    past the emptiness guard.
    """
    await db.execute(
        text(
            "LOCK TABLE master_bookings, cab_bookings, hotel_reservations, "
            "tour_bookings, payments, advance_payments, invoice_sequences "
            "IN EXCLUSIVE MODE"
        )
    )
    state = await _numbering_state(db)
    if not state["can_reset"]:
        raise BusinessException(
            message=(
                "Numbering can only be reset when no bookings, payments or "
                "receipts exist."
            ),
            code="NUMBERING_RESET_NOT_ALLOWED",
            details={
                "counts": {
                    key: state[key]
                    for key in (
                        "master_bookings",
                        "cab_bookings",
                        "hotel_reservations",
                        "tour_bookings",
                        "payments",
                        "advance_payments",
                    )
                }
            },
        )

    await auth_service.verify_mpin(user_id=UUID(current_user["sub"]), mpin=payload.mpin)

    before = state["invoice_sequences"]
    await db.execute(
        text(
            "UPDATE invoice_sequences SET last_seq = 0, updated_at = NOW() "
            "WHERE last_seq <> 0"
        )
    )

    await AuditLogger.log_event(
        db,
        module_name=AuditLogger.MODULE_BOOKING,
        action_type="BOOKING_NUMBERING_RESET",
        user_id=current_user.get("sub"),
        entity_name="invoice_sequences",
        old_values={"invoice_sequences": before},
        new_values={"invoice_sequences": "all counters reset to 0"},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )

    return success_response(
        "Numbering reset. The next booking and invoice start from 1.",
        await _numbering_state(db),
    )
