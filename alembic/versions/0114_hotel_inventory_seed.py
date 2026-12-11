"""seed hotel inventory — WayTero-managed stays in Bhubaneswar

The hotel module, pricing engine and booking flows were already implemented,
but the production catalogue had no hotels at all: `POST
/admin/customer-care/hotel-booking/meta` returned `hotels: []`, so the admin
dashboard and admin app hotel booking forms had nothing to select.

This migration adds the minimum sellable supply — three WayTero-managed stays
in Bhubaneswar (city 5), each with two priced room categories, a policy row and
core amenity mappings — and grants the HOTEL service to the active partner that
will receive hotel bookings.

Content rules:
  * these are WayTero-operated properties, not invented third-party hotels;
  * no review/rating rows are inserted, so the catalogue shows 0 reviews until
    real guests review a stay instead of publishing invented ratings;
  * contact details and street-level postal data stay empty; the address is the
    area-level location only;
  * prices are the WayTero launch tariff and are editable from the admin.

Idempotent: hotels are keyed on slug, room categories on (hotel, name), the
policy row on hotel_id and the partner grant on (partner_id, service_type), so
re-running never duplicates or overwrites admin edits.

Revision: 0114  (down_revision: 0113)
Doc Ref: Docs/01_Business_Requirements/SELF_DRIVE_CAR_RENTAL_V1.md (same
         admin-booked pattern); Docs/21_Hotel_Module_Implementation/02_BACKEND_API.md
"""

import sqlalchemy as sa
from alembic import op

revision = "0114"
down_revision = "0113"
branch_labels = None
depends_on = None

# Stable identifiers used by the idempotent inserts and the downgrade.
_SLUGS = (
    "waytero-stay-patia",
    "waytero-stay-kalinga-nagar",
    "waytero-stay-old-town",
)

_HOTELS = """
    VALUES
        ('waytero-stay-patia', 'WayTero Stay Patia',
         'Patia, Bhubaneswar', 'Patia',
         'STANDARD', 3, 22,
         'A WayTero-managed stay in Patia with Standard and Deluxe rooms, '
         'air conditioning, WiFi, parking and round-the-clock reception.',
         'WayTero Stay Patia is a WayTero-managed property in the Patia '
         'neighbourhood of Bhubaneswar, within easy reach of the IT corridor '
         'and NH-16.\\n\\n'
         'The property offers Standard and Deluxe air-conditioned rooms with '
         'attached bathrooms, hot water, WiFi and television. Deluxe rooms '
         'are larger and take an extra bed. Parking is available on site and '
         'the reception is staffed round the clock.', 200),
        ('waytero-stay-kalinga-nagar', 'WayTero Stay Kalinga Nagar',
         'Kalinga Nagar, Bhubaneswar', 'Kalinga Nagar',
         'PREMIUM', 3, 14,
         'A WayTero-managed stay in Kalinga Nagar with spacious rooms, '
         'air conditioning, WiFi, parking and round-the-clock reception.',
         'WayTero Stay Kalinga Nagar is a WayTero-managed property in the '
         'Kalinga Nagar area, close to the Patia and Chandrasekharpur '
         'business belt.\\n\\n'
         'Rooms are air-conditioned with attached bathrooms, hot water, WiFi '
         'and television; the Deluxe category adds more floor space and an '
         'extra-bed option. On-site parking and a round-the-clock reception '
         'are available for guests arriving late.', 200),
        ('waytero-stay-old-town', 'WayTero Stay Old Town',
         'Old Town, Bhubaneswar', 'Old Town',
         'STANDARD', 2, 10,
         'A WayTero-managed stay in the Old Town area, close to the temple '
         'circuit, with air-conditioned rooms, WiFi and parking.',
         'WayTero Stay Old Town is a WayTero-managed property in Bhubaneswar''s '
         'Old Town, convenient for the Lingaraj temple and the Khandagiri and '
         'Udayagiri caves.\\n\\n'
         'Standard and Deluxe rooms are air-conditioned with attached '
         'bathrooms, hot water, WiFi and television. Parking is available on '
         'site and the reception stays open round the clock.', 200)
"""

_ROOMS = """
    VALUES
        ('waytero-stay-patia', 'Standard Room', 'STANDARD',
         'Air-conditioned room with a double bed, attached bathroom and WiFi.',
         2, 2, 1, 3, FALSE, 500, 'Double Bed', 220, 2200, 10, 0),
        ('waytero-stay-patia', 'Deluxe Room', 'DELUXE',
         'Larger air-conditioned room with a double bed and space for an extra bed.',
         2, 3, 1, 4, TRUE, 600, 'Double Bed', 300, 3000, 8, 1),
        ('waytero-stay-kalinga-nagar', 'Standard Room', 'STANDARD',
         'Air-conditioned room with a double bed, attached bathroom and WiFi.',
         2, 2, 1, 3, FALSE, 500, 'Double Bed', 240, 2800, 8, 0),
        ('waytero-stay-kalinga-nagar', 'Deluxe Room', 'DELUXE',
         'Spacious air-conditioned room with a double bed and an extra-bed option.',
         2, 3, 1, 4, TRUE, 600, 'Double Bed', 340, 3800, 6, 1),
        ('waytero-stay-old-town', 'Standard Room', 'STANDARD',
         'Air-conditioned room with a double bed, attached bathroom and WiFi.',
         2, 2, 1, 3, FALSE, 400, 'Double Bed', 180, 1800, 6, 0),
        ('waytero-stay-old-town', 'Deluxe Room', 'DELUXE',
         'Air-conditioned room with a double bed and space for an extra bed.',
         2, 3, 1, 4, TRUE, 500, 'Double Bed', 240, 2400, 4, 1)
"""

_AMENITY_CODES = (
    "WIFI",
    "AC",
    "TV",
    "PARKING",
    "HOT_WATER",
    "POWER_BACKUP",
    "CCTV",
    "RECEPTION_24H",
)

_STREET = "Bhubaneswar, Odisha"


def upgrade() -> None:
    # ── 1. Hotel service grant for the partner that receives stays ────────
    # hotels.partner_id is NOT NULL and the booking/settlement flow pays the
    # partner, so the first active partner gets the HOTEL grant when none
    # exists yet. Existing grants (any partner) are left untouched.
    op.execute(
        sa.text(
            """
            INSERT INTO partner_services (partner_id, service_type, is_active)
            SELECT p.id, 'HOTEL', TRUE
            FROM partners p
            WHERE p.status = 'ACTIVE' AND p.deleted_at IS NULL
              AND NOT EXISTS (
                SELECT 1 FROM partner_services ps
                WHERE ps.service_type = 'HOTEL' AND ps.is_active = TRUE
              )
            ORDER BY p.id
            LIMIT 1
            ON CONFLICT (partner_id, service_type) DO NOTHING
            """
        )
    )

    # ── 2. Hotels ────────────────────────────────────────────────────────
    # hotel_code comes from the configured prefix and the real sequence the
    # admin create flow uses, so numbering stays consistent. The NOT EXISTS
    # filter runs before the projection, so re-running consumes no sequence
    # values.
    op.execute(
        sa.text(
            f"""
            WITH cfg AS (
                SELECT COALESCE(
                    (SELECT config_value FROM system_configurations
                     WHERE config_key = 'HOTEL_CODE_PREFIX'), 'HTL'
                ) AS prefix
            ),
            src (slug, hotel_name, address, landmark, category_code,
                 star_rating, total_rooms, short_description, description,
                 display_order) AS ({_HOTELS}),
            new_hotels AS (
                SELECT src.*
                FROM src
                WHERE NOT EXISTS (
                    SELECT 1 FROM hotels h WHERE h.slug = src.slug
                )
            )
            INSERT INTO hotels (
                uuid, partner_id, hotel_code, hotel_name, hotel_type,
                hotel_category_id, star_rating, description, short_description,
                city_id, state_id, address, landmark,
                total_rooms, confirmation_mode, room_allocation_mode,
                tax_mode, is_gst_registered, slug,
                is_featured, display_order, status,
                submitted_at, approved_at, activated_at,
                created_at, updated_at
            )
            SELECT
                gen_random_uuid(),
                h.partner_id,
                cfg.prefix || lpad(nextval('hotel_code_seq')::text, 6, '0'),
                nh.hotel_name,
                'HOTEL',
                hc.id,
                nh.star_rating,
                nh.description,
                nh.short_description,
                5,   -- Bhubaneswar
                1,   -- Odisha
                nh.address,
                nh.landmark,
                nh.total_rooms,
                'MANUAL_CONFIRMATION',
                'AT_CHECK_IN',
                'EXCLUSIVE',
                FALSE,
                nh.slug,
                FALSE,
                nh.display_order,
                'ACTIVE',
                NOW(), NOW(), NOW(),
                NOW(), NOW()
            FROM new_hotels nh
            CROSS JOIN cfg
            JOIN hotel_categories hc ON hc.category_code = nh.category_code
            CROSS JOIN LATERAL (
                SELECT ps.partner_id
                FROM partner_services ps
                JOIN partners p ON p.id = ps.partner_id
                WHERE ps.service_type = 'HOTEL' AND ps.is_active = TRUE
                  AND p.status = 'ACTIVE' AND p.deleted_at IS NULL
                ORDER BY ps.partner_id
                LIMIT 1
            ) h
            """
        )
    )

    # Keep the admin's sequence ahead of the codes this migration inserted.
    op.execute(
        sa.text(
            """
            SELECT setval(
                'hotel_code_seq',
                GREATEST(
                    COALESCE((
                        SELECT MAX(substring(hotel_code FROM 4)::int)
                        FROM hotels
                        WHERE hotel_code ~ '^[A-Z]+[0-9]+$'
                    ), 0),
                    1
                ),
                TRUE
            )
            """
        )
    )

    # ── 3. Room categories ───────────────────────────────────────────────
    op.execute(
        sa.text(
            f"""
            WITH src (slug, category_name, room_type, description,
                      base_occupancy, max_adults, max_children, max_occupancy,
                      extra_bed_allowed, extra_bed_charge, bed_type,
                      room_size_sqft, base_price, total_rooms, display_order)
            AS ({_ROOMS})
            INSERT INTO hotel_room_categories (
                hotel_id, category_name, room_type, description,
                base_occupancy, max_adults, max_children, max_occupancy,
                extra_bed_allowed, extra_bed_charge,
                bed_type, room_size_sqft,
                base_price, meal_plan, is_refundable,
                total_rooms, display_order, is_active
            )
            SELECT
                h.id, src.category_name, src.room_type, src.description,
                src.base_occupancy, src.max_adults, src.max_children,
                src.max_occupancy,
                src.extra_bed_allowed, src.extra_bed_charge,
                src.bed_type, src.room_size_sqft,
                src.base_price, 'EP', TRUE,
                src.total_rooms, src.display_order, TRUE
            FROM src
            JOIN hotels h ON h.slug = src.slug AND h.deleted_at IS NULL
            WHERE NOT EXISTS (
                SELECT 1 FROM hotel_room_categories rc
                WHERE rc.hotel_id = h.id
                  AND rc.category_name = src.category_name
            )
            """
        )
    )

    # ── 4. Policy rows (the row the admin policy tab edits) ──────────────
    op.execute(
        sa.text(
            """
            INSERT INTO hotel_policies (hotel_id)
            SELECT h.id FROM hotels h
            WHERE h.slug = ANY(:slugs) AND h.deleted_at IS NULL
            ON CONFLICT (hotel_id) DO NOTHING
            """
        ).bindparams(sa.bindparam("slugs", value=list(_SLUGS)))
    )

    # ── 5. Amenity mappings ──────────────────────────────────────────────
    op.execute(
        sa.text(
            """
            INSERT INTO hotel_amenity_mappings (hotel_id, amenity_id)
            SELECT h.id, a.id
            FROM hotels h
            CROSS JOIN hotel_amenities a
            WHERE h.slug = ANY(:slugs)
              AND h.deleted_at IS NULL
              AND a.amenity_code = ANY(:codes)
              AND a.is_active = TRUE
            ON CONFLICT (hotel_id, amenity_id) DO NOTHING
            """
        ).bindparams(
            sa.bindparam("slugs", value=list(_SLUGS)),
            sa.bindparam("codes", value=list(_AMENITY_CODES)),
        )
    )


def downgrade() -> None:
    # Cascade removes the room categories, policy and amenity mappings. Only
    # the seeded slugs are touched, never admin-created hotels. The HOTEL
    # partner grant is left in place: it is harmless without supply and may
    # have been enabled deliberately.
    op.execute(
        sa.text("DELETE FROM hotels WHERE slug = ANY(:slugs)").bindparams(
            sa.bindparam("slugs", value=list(_SLUGS))
        )
    )
