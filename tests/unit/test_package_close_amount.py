"""Package cab trips must close at their sold price, not the per-km fare.

Doc Ref: BRD Part 3 §35 (fare engine), §36 (city-based pricing); migration 0098.
Driver-app regression: an 8h/80km Sedan package sold at ₹2,055 was being closed
at the per-km formula's ₹1,210, under-billing the customer and shrinking the
partner payout and commission with it.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.modules.booking.services.rental_booking import package_close_amount

START = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)

SNAPSHOT = {
    "mode": "PACKAGE",
    "days": 1,
    "package_hours": 8,
    "package_km": 80,
    "applied": {
        "total": "2055.00",
        "extra_km_rate": "12.00",
        "extra_hour_rate": "120.00",
    },
}


def test_package_closes_at_sold_total_within_allowance() -> None:
    total = package_close_amount(
        SNAPSHOT,
        distance_km=Decimal("80"),
        started_at=START,
        ended_at=START + timedelta(hours=6),
    )

    assert total == Decimal("2055.00")


def test_extra_kilometres_are_billed_at_the_snapshot_rate() -> None:
    total = package_close_amount(
        SNAPSHOT,
        distance_km=Decimal("100"),
        started_at=START,
        ended_at=START + timedelta(hours=7),
    )

    assert total == Decimal("2295.00")  # 2055 + 20 km × ₹12


def test_extra_hours_are_billed_at_the_snapshot_rate() -> None:
    total = package_close_amount(
        SNAPSHOT,
        distance_km=Decimal("80"),
        started_at=START,
        ended_at=START + timedelta(hours=10),
    )

    assert total == Decimal("2295.00")  # 2055 + 2 h × ₹120


def test_paused_time_does_not_bill_as_extra_hours() -> None:
    total = package_close_amount(
        SNAPSHOT,
        distance_km=Decimal("80"),
        started_at=START,
        ended_at=START + timedelta(hours=10),
        paused_seconds=2 * 3600,
    )

    assert total == Decimal("2055.00")


def test_per_km_booking_is_left_to_the_per_km_engine() -> None:
    assert (
        package_close_amount(
            {"mode": "PER_KM"},
            distance_km=Decimal("20"),
            started_at=START,
            ended_at=START + timedelta(hours=1),
        )
        is None
    )


def test_snapshot_without_a_total_is_not_used() -> None:
    assert (
        package_close_amount(
            {**SNAPSHOT, "applied": {**SNAPSHOT["applied"], "total": "0"}},
            distance_km=Decimal("80"),
            started_at=START,
            ended_at=START + timedelta(hours=6),
        )
        is None
    )
