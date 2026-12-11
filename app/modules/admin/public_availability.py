# ============================================================
# WAYTERO — PUBLIC SERVICE AVAILABILITY API
# File: app/modules/admin/public_availability.py
# Doc Ref: Hard Service Availability (plan: rosy-vent-shrew)
# Prefix: /public  (registered in api/router.py)
#
#   GET /public/availability — per service: is it switched on AND is there
#   real supply, plus the city ids where that supply lives.
#
# The website hides a vertical ENTIRELY (nav, footer, sections, pages→404,
# sitemap, llms.txt) when active is false or supply_count is 0, and uses
# city_ids to answer "we don't serve that area" honestly instead of showing
# an empty result list. One endpoint rather than composing the three search
# feeds: a page needs one consistent snapshot, and three partial-failure
# modes across nav + sitemap + homepage is how half-hidden services appear.
#
# The snapshot itself lives in services/availability.py so the landing-page
# payload filters on the same numbers this endpoint publishes.
# ============================================================

from typing import Any, Dict

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.admin.services.availability import build_availability_snapshot

router = APIRouter()

_CACHE_CONTROL = "public, max-age=60, s-maxage=300, stale-while-revalidate=600"


@router.get(
    "/availability",
    response_model=Dict[str, Any],
    summary="Service switch + real supply counts per vertical (no auth)",
)
async def get_availability(
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    response.headers["Cache-Control"] = _CACHE_CONTROL
    return await build_availability_snapshot(db)
