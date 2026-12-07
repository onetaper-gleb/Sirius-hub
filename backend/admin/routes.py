from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.schemas import AdminStats
from auth.auth_routes import require_admin_role
from database.database import get_db
from database.models import Comments, Events, EventStatus, News, User

router = APIRouter(prefix="/admin", tags=["Admin"])


@router.get("/stats", response_model=AdminStats)
async def get_stats(
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_admin_role),
):
    async def count(model, *conditions):
        result = await db.execute(
            select(func.count()).select_from(model).where(*conditions)
        )
        return result.scalar_one()

    return AdminStats(
        users=await count(User),
        news=await count(News),
        comments=await count(Comments),
        active_events=await count(Events, Events.status == EventStatus.published.value),
    )
