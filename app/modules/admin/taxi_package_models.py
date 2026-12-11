# ============================================================
# WAYTERO — TAXI PACKAGE MODELS
# File: app/modules/admin/taxi_package_models.py
# Migration: 0122_taxi_packages
# Tables: taxi_packages, taxi_package_vehicles
#
# A taxi package is a fixed-route product: Bhubaneswar → Anugul and back in a
# day, Bhubaneswar → Puri → Konark in a day, and so on. The package owns the
# places, the round-trip distance and the drive time — never the price. Prices
# are quoted from the rate card (OUTSTATION for a day trip, DAILY beyond it),
# exactly like the booking flow, so the card and checkout cannot drift apart.
# `taxi_package_vehicles` only carries an optional negotiated price per
# vehicle category for the packages where the desk wants one.
# ============================================================

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


TRIP_MODES = {"ROUND_TRIP", "ONE_WAY"}
DISTANCE_SOURCES = {"GOOGLE", "HAVERSINE", "MANUAL"}


class TaxiPackage(Base):
    __tablename__ = "taxi_packages"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    slug = Column(String(180), unique=True, nullable=False)
    title = Column(String(200), nullable=False, default="")

    origin_label = Column(String(200), nullable=False)
    destination_label = Column(String(200), nullable=False)
    origin_city_id = Column(
        BigInteger, ForeignKey("cities.id", ondelete="SET NULL"), nullable=True
    )
    destination_city_id = Column(
        BigInteger, ForeignKey("cities.id", ondelete="SET NULL"), nullable=True
    )
    pricing_city_id = Column(
        BigInteger, ForeignKey("cities.id", ondelete="RESTRICT"), nullable=False
    )

    # ROUND_TRIP is the default: a taxi package is usually "go, see, come back".
    trip_mode = Column(String(12), nullable=False, default="ROUND_TRIP")
    days = Column(SmallInteger, nullable=False, default=1)
    # One-way driving distance from Maps; `package_km` is what the passenger is
    # billed for (twice the distance on a round trip).
    distance_km = Column(Numeric(12, 2), nullable=False)
    distance_source = Column(String(10), nullable=False, default="MANUAL")
    package_km = Column(Numeric(12, 2), nullable=False)
    duration_minutes = Column(BigInteger, nullable=False, default=0)

    description = Column(Text, nullable=False, default="")
    highlights = Column(JSONB, nullable=False, default=list)
    inclusions = Column(JSONB, nullable=False, default=list)
    exclusions = Column(JSONB, nullable=False, default=list)
    terms_and_conditions = Column(Text, nullable=False, default="")

    image_url = Column(Text, nullable=True)
    seo_title = Column(String(200), nullable=False, default="")
    seo_description = Column(String(400), nullable=False, default="")
    seo_keywords = Column(Text, nullable=False, default="")

    is_active = Column(Boolean, nullable=False, default=False)
    sort_order = Column(SmallInteger, nullable=False, default=0)
    created_by = Column(String(100), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        Index(
            "idx_taxi_packages_public",
            "sort_order",
            "id",
            postgresql_where="is_active",
        ),
        Index("idx_taxi_packages_pricing_city", "pricing_city_id"),
    )

    def __repr__(self):
        return f"<TaxiPackage {self.slug}>"


class TaxiPackageVehicle(Base):
    """One vehicle category offered on the package, with an optional priced
    override. NULL custom_price means "quote the rate card"."""

    __tablename__ = "taxi_package_vehicles"

    package_id = Column(
        BigInteger,
        ForeignKey("taxi_packages.id", ondelete="CASCADE"),
        primary_key=True,
    )
    vehicle_category_id = Column(
        BigInteger,
        ForeignKey("vehicle_categories.id", ondelete="CASCADE"),
        primary_key=True,
    )
    custom_price = Column(Numeric(12, 2), nullable=True)

    def __repr__(self):
        return f"<TaxiPackageVehicle {self.package_id}/{self.vehicle_category_id}>"
