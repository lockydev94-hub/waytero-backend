# ============================================================
# WAYTERO — NOTIFICATION PAYLOAD JSON SAFETY
# File: tests/unit/test_notification_payload_safety.py
# Doc Ref: BRD Part 7 §155 — Notification engine
#
# The outbox `data` column is JSONB. Pricing hands dispatch() Decimal money,
# datetimes and UUIDs, which asyncpg refuses to encode — the resulting 500
# rolled back the booking that produced the notification. These tests pin the
# single normalisation point that keeps that from happening again.
# ============================================================

import json
from datetime import date, datetime, time, timezone
from decimal import Decimal
from enum import Enum
from uuid import UUID

from app.modules.notification.services import _json_safe


class Channel(Enum):
    SMS = "sms"


def test_decimal_money_becomes_float():
    payload = _json_safe({"amount": Decimal("183.48")})
    assert payload == {"amount": 183.48}
    assert isinstance(payload["amount"], float)


def test_timestamps_and_uuids_become_strings():
    moment = datetime(2026, 11, 25, 13, 28, tzinfo=timezone.utc)
    payload = _json_safe(
        {
            "pickup_at": moment,
            "day": date(2026, 11, 25),
            "slot": time(10, 0),
            "booking_uuid": UUID("f4a5b295-01bc-4a6b-9239-59b939400ecd"),
        }
    )
    assert payload["pickup_at"] == moment.isoformat()
    assert payload["day"] == "2026-11-25"
    assert payload["slot"] == "10:00:00"
    assert payload["booking_uuid"] == "f4a5b295-01bc-4a6b-9239-59b939400ecd"


def test_nested_payload_is_sanitised_recursively_and_serialises():
    payload = _json_safe(
        {
            "fare": {"total": Decimal("178.20"), "taxes": [Decimal("0.00")]},
            "channel": Channel.SMS,
            "lines": (Decimal("1.10"), {"km": Decimal("6.4")}),
        }
    )
    assert payload["fare"] == {"total": 178.2, "taxes": [0.0]}
    assert payload["channel"] == "sms"
    assert payload["lines"] == [1.1, {"km": 6.4}]
    # The actual failure was at encode time, so prove the encoded form works.
    assert json.loads(json.dumps(payload)) == payload


def test_plain_json_values_pass_through_unchanged():
    payload = {"ok": True, "count": 3, "name": "Bhubaneswar", "empty": None}
    assert _json_safe(payload) == payload
