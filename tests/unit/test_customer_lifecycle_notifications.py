# ============================================================
# WAYTERO — CUSTOMER LIFECYCLE NOTIFICATION COPY
# File: tests/unit/test_customer_lifecycle_notifications.py
# Doc Ref: BRD Part 7 §155 — Notification engine
#
# Admin, partner and driver actions all funnel through
# notify_booking_updated / notify_hotel_booking_updated. These tests pin the
# customer-facing side of that fan-out: every mapped action produces a usable
# title/body, internal actions stay silent, and the driver's details only ride
# on the event that knows them.
# ============================================================

from app.modules.notification.services.booking_notifications import (
    CUSTOMER_LIFECYCLE_EVENTS,
    customer_lifecycle_message,
)


def test_every_mapped_action_formats_with_a_reference():
    for action, (event_type, title, template) in CUSTOMER_LIFECYCLE_EVENTS.items():
        assert event_type
        assert title
        assert "{ref}" in template, f"{action} would omit the booking reference"
        assert "WC-123" in template.format(ref="WC-123")


def test_partner_acceptance_confirms_the_booking():
    message = customer_lifecycle_message("PARTNER_ACCEPTED", "WC-9001")
    assert message is not None
    event_type, title, body = message
    assert event_type == "BOOKING_CONFIRMED"
    assert title == "Booking confirmed"
    assert "WC-9001" in body


def test_driver_acceptance_carries_name_vehicle_and_mobile():
    message = customer_lifecycle_message(
        "DRIVER_ACCEPTED",
        "WC-9001",
        driver_name="Rakesh Das",
        driver_mobile="9876543210",
        vehicle="OD-02-AB-1234",
    )
    assert message is not None
    _, _, body = message
    assert "Rakesh Das" in body
    assert "OD-02-AB-1234" in body
    assert "9876543210" in body


def test_driver_acceptance_works_without_an_assignment_row():
    # The assignment lookup is best effort; the copy must never depend on it.
    message = customer_lifecycle_message("DRIVER_ACCEPTED", "WC-9001")
    assert message is not None
    _, _, body = message
    assert "WC-9001" in body
    assert "Your driver" in body


def test_internal_actions_do_not_notify_the_customer():
    for action in (
        "HOTEL_SETTLED",
        "HOTEL_IN_HOUSE",
        "SETTLE",
        "ASSIGN_PARTNER",
    ):
        assert customer_lifecycle_message(action, "WC-9001") is None


def test_hotel_checkout_and_cancellation_have_customer_copy():
    checked_out = customer_lifecycle_message("HOTEL_CHECKED_OUT", "HR-778")
    cancelled = customer_lifecycle_message("HOTEL_CANCELLED", "HR-778")
    assert checked_out is not None and checked_out[0] == "HOTEL_CHECKED_OUT"
    assert cancelled is not None and cancelled[0] == "HOTEL_CANCELLED"
