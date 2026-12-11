"""Destination (place) models.

Doc Ref: Docs/23_Destination_System/PLAN.md; migration 0119.

A destination is a place WayTero drives *to* from Bhubaneswar — Puri, Konark,
Chilika, Daringbadi. It is distinct from `master.models.Place`, which is the
pickup-point registry (airport, railway station, city landmarks) behind the
PLACE_CABS landing pages.

`distance_from_bhubaneswar_km` is the only number the fare engine needs: the
public destination page quotes `quote_route_vehicles` with it, so no price is
stored here and a rate-card change applies to every destination immediately.
"""

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class Destination(Base):
    __tablename__ = "destinations"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    uuid = Column(UUID(as_uuid=True), unique=True, nullable=False)
    slug = Column(String(140), unique=True, nullable=False)
    name = Column(String(200), nullable=False)
    kind = Column(String(30), nullable=False, default="HERITAGE")
    city_id = Column(
        BigInteger, ForeignKey("cities.id", ondelete="RESTRICT"), nullable=False
    )
    state_id = Column(
        BigInteger, ForeignKey("states.id", ondelete="SET NULL"), nullable=True
    )
    district = Column(String(120), nullable=True)
    local_area = Column(String(160), nullable=True)
    latitude = Column(Numeric(10, 7), nullable=True)
    longitude = Column(Numeric(10, 7), nullable=True)
    distance_from_bhubaneswar_km = Column(Numeric(12, 2), nullable=True)
    distance_source = Column(String(10), nullable=False, default="MANUAL")
    drive_time_minutes = Column(Integer, nullable=True)
    tagline = Column(String(200), nullable=True)
    summary = Column(String(500), nullable=True)
    description = Column(Text, nullable=True)
    best_time = Column(String(200), nullable=True)
    ideal_duration = Column(String(100), nullable=True)
    cover_image_url = Column(Text, nullable=True)
    cover_image_alt = Column(String(200), nullable=True)
    hero_video_url = Column(Text, nullable=True)
    gallery = Column(JSONB, nullable=False, default=list)
    highlights = Column(JSONB, nullable=False, default=list)
    faqs = Column(JSONB, nullable=False, default=list)
    seo_title = Column(String(120), nullable=True)
    seo_description = Column(String(320), nullable=True)
    seo_keywords = Column(String(500), nullable=True)
    is_featured = Column(Boolean, nullable=False, default=False)
    is_published = Column(Boolean, nullable=False, default=False)
    display_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    tour_links = relationship(
        "DestinationTourPackage",
        back_populates="destination",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        Index("idx_destinations_published", "is_published", "display_order"),
        Index("idx_destinations_city", "city_id"),
    )


class DestinationTourPackage(Base):
    __tablename__ = "destination_tour_packages"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    destination_id = Column(
        BigInteger, ForeignKey("destinations.id", ondelete="CASCADE"), nullable=False
    )
    package_id = Column(
        BigInteger, ForeignKey("tour_packages.id", ondelete="CASCADE"), nullable=False
    )
    display_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)

    destination = relationship("Destination", back_populates="tour_links")

    __table_args__ = (
        UniqueConstraint("destination_id", "package_id", name="uq_destination_tour"),
        Index("idx_destination_tour_package", "package_id"),
    )


__all__ = ["Destination", "DestinationTourPackage"]
