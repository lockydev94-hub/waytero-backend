# ============================================================
# WAYTERO — SEED THE SELF-DRIVE PARTNER (idempotent)
# File: scripts/seed_self_drive_partner.py
# Doc Ref: Docs/01_Business_Requirements/SELF_DRIVE_CAR_RENTAL_V1.md
#
# Creates the partner user + partner record, records the Aadhaar/PAN numbers
# (files are uploaded later by the admin — file_url stays empty), and adds one
# physical self-drive vehicle per seeded car so the workflow can be tested.
#
# Run locally:   python -m scripts.seed_self_drive_partner
# Production:    the same script, only after the owner asks for the rollout.
# ============================================================

import asyncio
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import text

from app.core.database import engine
from app.core.security import hash_password

# ── Partner identity (from the Aadhaar / PAN cards) ─────────────────────────
OWNER_NAME = "Anshuman Swain"
BUSINESS_NAME = "Anshuman Swain"
MOBILE = "9827375363"
EMAIL = "anshumanswain260@gmail.com"
ADDRESS_LINE_1 = "Plot No 2262, Near Ayurvedic Hospital"
ADDRESS_LINE_2 = "Bharatpur"
PIN_CODE = "751003"
CITY_NAME = "Bhubaneswar"
DATE_OF_BIRTH = date(2007, 12, 28)
AADHAAR_NUMBER = "5012 5918 8801"
PAN_NUMBER = "UQMPS6953L"

# Local login for the partner app. Change with SELF_DRIVE_PARTNER_PASSWORD.
PASSWORD = "Partner@WayTero1"

# One physical car per seeded self-drive car. Registrations are clearly local
# test plates; the real plates are entered by the admin when the fleet arrives.
VEHICLE_PLATES = (
    "OD02SD0001",
    "OD02SD0002",
    "OD02SD0003",
    "OD02SD0004",
    "OD02SD0005",
    "OD02SD0006",
)


async def main() -> None:
    async with engine.begin() as conn:
        city = (
            await conn.execute(
                text("SELECT id, state_id FROM cities WHERE name ILIKE :name LIMIT 1"),
                {"name": CITY_NAME},
            )
        ).mappings().first()
        if not city:
            raise SystemExit(f"City '{CITY_NAME}' not found — seed master data first.")
        city_id = city["id"]
        state_id = city["state_id"]

        # ── User ────────────────────────────────────────────────────────
        user_id = (
            await conn.execute(
                text("SELECT id FROM users WHERE mobile_number = :mobile"),
                {"mobile": MOBILE},
            )
        ).scalar()
        if not user_id:
            user_id = uuid.uuid4()
            await conn.execute(
                text(
                    """
                    INSERT INTO users (
                        id, user_code, first_name, last_name, mobile_number,
                        email, password_hash, user_type, status,
                        is_mobile_verified, is_email_verified, is_active,
                        created_at, updated_at
                    ) VALUES (
                        :id, :code, :first, :last, :mobile,
                        :email, :password, 'PARTNER', 'ACTIVE',
                        TRUE, TRUE, TRUE, NOW(), NOW()
                    )
                    """
                ),
                {
                    "id": str(user_id),
                    "code": f"USR-{MOBILE[-4:]}",
                    "first": "Anshuman",
                    "last": "Swain",
                    "mobile": MOBILE,
                    "email": EMAIL,
                    "password": hash_password(PASSWORD),
                },
            )
            print(f"user created: {user_id}")
        else:
            await conn.execute(
                text(
                    "UPDATE users SET email = :email, password_hash = :password, "
                    "status = 'ACTIVE', is_active = TRUE, updated_at = NOW() "
                    "WHERE id = :id"
                ),
                {"email": EMAIL, "password": hash_password(PASSWORD), "id": str(user_id)},
            )
            print(f"user exists: {user_id}")

        # ── Partner ─────────────────────────────────────────────────────
        partner = (
            await conn.execute(
                text("SELECT id FROM partners WHERE user_id = :uid"),
                {"uid": str(user_id)},
            )
        ).scalar()
        if not partner:
            partner = (
                await conn.execute(
                    text(
                        """
                        INSERT INTO partners (
                            uuid, user_id, partner_code, partner_type,
                            business_name, owner_name, mobile, email, city_id,
                            office_address_line_1, office_address_line_2,
                            office_city_id, office_state_id, office_postal_code,
                            status, approved_at, onboarding_source,
                            created_at, updated_at
                        ) VALUES (
                            :uuid, :uid, :code, 'INDIVIDUAL',
                            :business, :owner, :mobile, :email, :city,
                            :line1, :line2, :office_city, :state, :pin,
                            'ACTIVE', NOW(), 'SELF_DRIVE',
                            NOW(), NOW()
                        ) RETURNING id
                        """
                    ),
                    {
                        "uuid": str(uuid.uuid4()),
                        "uid": str(user_id),
                        "code": f"PT-SD-{MOBILE[-4:]}",
                        "business": BUSINESS_NAME,
                        "owner": OWNER_NAME,
                        "mobile": MOBILE,
                        "email": EMAIL,
                        "city": city_id,
                        "line1": ADDRESS_LINE_1,
                        "line2": ADDRESS_LINE_2,
                        "office_city": city_id,
                        "state": state_id,
                        "pin": PIN_CODE,
                    },
                )
            ).scalar_one()
            print(f"partner created: {partner}")
        else:
            await conn.execute(
                text(
                    """
                    UPDATE partners SET
                        business_name = :business, owner_name = :owner,
                        mobile = :mobile, email = :email, city_id = :city,
                        office_address_line_1 = :line1,
                        office_address_line_2 = :line2,
                        office_city_id = :city, office_state_id = :state,
                        office_postal_code = :pin,
                        status = 'ACTIVE', approved_at = COALESCE(approved_at, NOW()),
                        updated_at = NOW()
                     WHERE id = :id
                    """
                ),
                {
                    "business": BUSINESS_NAME,
                    "owner": OWNER_NAME,
                    "mobile": MOBILE,
                    "email": EMAIL,
                    "city": city_id,
                    "line1": ADDRESS_LINE_1,
                    "line2": ADDRESS_LINE_2,
                    "state": state_id,
                    "pin": PIN_CODE,
                    "id": partner,
                },
            )
            print(f"partner updated: {partner}")

        # ── Enabled services (CAB covers both cab and self-drive) ───────
        await conn.execute(
            text(
                """
                INSERT INTO partner_services (partner_id, service_type, is_active)
                SELECT :pid, 'CAB', TRUE
                 WHERE NOT EXISTS (
                    SELECT 1 FROM partner_services
                     WHERE partner_id = :pid AND service_type = 'CAB'
                 )
                """
            ),
            {"pid": partner},
        )

        # ── KYC document numbers (files uploaded later by admin) ────────
        for doc_type, number, remarks in (
            (
                "AADHAAR",
                AADHAAR_NUMBER,
                f"Date of birth {DATE_OF_BIRTH:%d/%m/%Y}. Image upload pending (admin).",
            ),
            ("PAN", PAN_NUMBER, "Image upload pending (admin)."),
        ):
            exists = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM partner_documents "
                        "WHERE partner_id = :pid AND document_type = :type LIMIT 1"
                    ),
                    {"pid": partner, "type": doc_type},
                )
            ).scalar()
            if not exists:
                await conn.execute(
                    text(
                        """
                        INSERT INTO partner_documents (
                            partner_id, document_type, document_number, file_url,
                            verification_status, remarks, uploaded_at, verified_at
                        ) VALUES (
                            :pid, :type, :number, '', 'VERIFIED', :remarks,
                            NOW(), NOW()
                        )
                        """
                    ),
                    {
                        "pid": partner,
                        "type": doc_type,
                        "number": number,
                        "remarks": remarks,
                    },
                )
                print(f"document recorded: {doc_type} {number}")

        # ── Fleet: one vehicle per sellable car ─────────────────────────
        cars = (
            (
                await conn.execute(
                    text(
                        "SELECT id, name, seating_capacity, fuel_type, "
                        "vehicle_category_id FROM self_drive_cars "
                        "WHERE is_active = TRUE ORDER BY display_order"
                    )
                )
            )
            .mappings()
            .all()
        )
        for index, car in enumerate(cars):
            if index >= len(VEHICLE_PLATES):
                break
            plate = VEHICLE_PLATES[index]
            if car["vehicle_category_id"] is None:
                category_id = (
                    await conn.execute(
                        text("SELECT id FROM vehicle_categories ORDER BY id LIMIT 1")
                    )
                ).scalar()
            else:
                category_id = car["vehicle_category_id"]
            exists = (
                await conn.execute(
                    text("SELECT 1 FROM vehicles WHERE registration_number = :reg"),
                    {"reg": plate},
                )
            ).scalar()
            if exists:
                await conn.execute(
                    text(
                        "UPDATE vehicles SET partner_id = :pid, city_id = :city, "
                        "is_self_drive = TRUE, self_drive_car_id = :car, "
                        "vehicle_category_id = :cat, status = 'ACTIVE', "
                        "updated_at = NOW() WHERE registration_number = :reg"
                    ),
                    {
                        "pid": partner,
                        "city": city_id,
                        "car": car["id"],
                        "cat": category_id,
                        "reg": plate,
                    },
                )
            else:
                await conn.execute(
                    text(
                        """
                        INSERT INTO vehicles (
                            uuid, partner_id, vehicle_category_id, cab_model_id,
                            self_drive_car_id, is_self_drive, vehicle_code,
                            registration_number, vehicle_brand, vehicle_model,
                            seating_capacity, fuel_type, city_id, status,
                            created_at, updated_at
                        ) VALUES (
                            :uuid, :pid, :cat, NULL,
                            :car, TRUE, :code,
                            :reg, 'Self-drive', :model,
                            :seats, :fuel, :city, 'ACTIVE',
                            NOW(), NOW()
                        )
                        """
                    ),
                    {
                        "uuid": str(uuid.uuid4()),
                        "pid": partner,
                        "cat": category_id,
                        "car": car["id"],
                        "code": f"SD-{index + 1:03d}",
                        "reg": plate,
                        "model": car["name"],
                        "seats": car["seating_capacity"],
                        "fuel": car["fuel_type"],
                        "city": city_id,
                    },
                )
            print(f"vehicle ready: {plate} -> {car['name']}")

        print(
            "\nDone. Partner login:",
            MOBILE,
            "/",
            PASSWORD,
            f"(partner id {partner})",
        )
        print("Aadhaar/PAN stored as numbers only; upload the images from the admin.")


if __name__ == "__main__":
    asyncio.run(main())
    print("Completed at", datetime.now(timezone.utc).isoformat())
