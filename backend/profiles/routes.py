import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.auth_routes import get_current_user, require_council_role
from database.constants import (
    USER_AVATAR_EMOJI_MAX_LEN,
    USER_BIO_MAX_LEN,
    USER_DISPLAY_NAME_MAX_LEN,
    USER_GROUP_CODE_MAX_LEN,
    USER_MESSENGER_HANDLE_MAX_LEN,
)
from database.database import get_db
from database.models import Events, FavoriteNews, News, Registrations, StudyGroup
from database.models import User as DBUser
from news.schemas import EventResponse, NewsResponse

router = APIRouter(
    prefix="/profile",
    tags=["Profile"],
)


class ProfileResponse(BaseModel):
    id: str
    email: str | None
    role: str
    avatar_emoji: str | None
    display_name: str | None
    group_code: str | None
    bio: str | None
    messenger_handle: str | None
    created_at: datetime.datetime

    class Config:
        from_attributes = True


class PublicProfileResponse(BaseModel):
    """Профиль другого пользователя (без email)."""

    id: str
    role: str
    avatar_emoji: str | None
    display_name: str | None
    group_code: str | None
    bio: str | None
    messenger_handle: str | None
    created_at: datetime.datetime

    class Config:
        from_attributes = True


class StudyGroupResponse(BaseModel):
    id: str
    name: str

    class Config:
        from_attributes = True


class StudyGroupBody(BaseModel):
    name: str = Field(min_length=1, max_length=USER_GROUP_CODE_MAX_LEN)

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Название группы не может быть пустым")
        return v


class MyEventResponse(BaseModel):
    event: EventResponse
    news_title: str
    registration_status: str


class ProfileUpdateBody(BaseModel):
    display_name: str | None = Field(default=None, max_length=USER_DISPLAY_NAME_MAX_LEN)
    group_code: str | None = Field(default=None, max_length=USER_GROUP_CODE_MAX_LEN)
    bio: str | None = Field(default=None, max_length=USER_BIO_MAX_LEN)
    messenger_handle: str | None = Field(
        default=None, max_length=USER_MESSENGER_HANDLE_MAX_LEN
    )

    @field_validator("group_code")
    @classmethod
    def strip_group_code(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        return v or None

    @field_validator("display_name", "bio")
    @classmethod
    def strip_optional_text(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        return v or None

    @field_validator("messenger_handle", mode="before")
    @classmethod
    def messenger_strip(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("Messenger handle must be a string")
        v = v.strip()
        if v.startswith("tg/"):
            v = v[3:].strip()
        if v.startswith("@"):
            v = v[1:]
        return v or None


class AvatarPatchBody(BaseModel):
    avatar_emoji: str = Field(..., min_length=1, max_length=USER_AVATAR_EMOJI_MAX_LEN)

    @field_validator("avatar_emoji")
    @classmethod
    def single_emoji_only(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Пустой эмодзи")
        if " " in v:
            raise ValueError("Допустим только один эмодзи")
        return v


async def _get_db_user(db: AsyncSession, uid: str, for_update=False) -> DBUser | None:
    stmt = select(DBUser).where(DBUser.id == uid)
    if for_update:
        stmt = stmt.with_for_update()
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


@router.get("/me", response_model=ProfileResponse)
async def get_my_profile(
    db: AsyncSession = Depends(get_db),
    user_data: dict = Depends(get_current_user),
):
    uid = user_data.get("uid")
    row = await _get_db_user(db, uid)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Пользователь не найден в БД",
        )
    return row


@router.get("/me/events", response_model=list[MyEventResponse])
async def get_my_events(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Events, News.title, Registrations.status)
        .join(Registrations, Registrations.event_id == Events.id)
        .join(News, News.id == Events.news_id)
        .where(Registrations.user_id == user["uid"])
        .order_by(Events.event_start.asc(), Events.id.asc())
    )
    return [
        {"event": event, "news_title": title, "registration_status": status}
        for event, title, status in result.all()
    ]


@router.get("/me/favorites", response_model=list[NewsResponse])
async def get_my_favorite_news(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(News)
        .join(FavoriteNews, FavoriteNews.news_id == News.id)
        .where(FavoriteNews.user_id == user["uid"])
        .order_by(FavoriteNews.created_at.desc(), News.id.asc())
    )
    return result.scalars().all()


@router.get("/user/{user_id}", response_model=PublicProfileResponse)
async def get_user_public_profile(
    user_id: str,
    db: AsyncSession = Depends(get_db),
    _user_data: dict = Depends(get_current_user),
):
    row = await _get_db_user(db, user_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Пользователь не найден.",
        )
    return row


@router.get("/groups", response_model=list[StudyGroupResponse])
async def get_study_groups(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(StudyGroup))
    groups = result.scalars().all()

    return groups


@router.post(
    "/groups", response_model=StudyGroupResponse, status_code=status.HTTP_201_CREATED
)
async def create_study_group(
    body: StudyGroupBody,
    db: AsyncSession = Depends(get_db),
    _user: dict = Depends(require_council_role),
):
    existing = await db.execute(select(StudyGroup).where(StudyGroup.name == body.name))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Группа с таким названием уже существует",
        )
    group = StudyGroup(name=body.name)
    db.add(group)
    await db.commit()
    await db.refresh(group)
    return group


@router.patch("/groups/{group_id}", response_model=StudyGroupResponse)
async def update_study_group(
    group_id: str,
    body: StudyGroupBody,
    db: AsyncSession = Depends(get_db),
    _user: dict = Depends(require_council_role),
):
    result = await db.execute(select(StudyGroup).where(StudyGroup.id == group_id))
    group = result.scalar_one_or_none()
    if group is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Группа не найдена",
        )
    if body.name != group.name:
        dup = await db.execute(select(StudyGroup).where(StudyGroup.name == body.name))
        if dup.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Группа с таким названием уже существует",
            )
    group.name = body.name
    await db.commit()
    await db.refresh(group)
    return group


@router.put("/update", response_model=ProfileResponse)
async def update_profile(
    body: ProfileUpdateBody,
    db: AsyncSession = Depends(get_db),
    user_data: dict = Depends(get_current_user),
):
    uid = user_data.get("uid")
    row = await _get_db_user(db, uid, for_update=True)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Пользователь не найден.",
        )

    data = body.model_dump(exclude_unset=True)

    for key, value in data.items():
        setattr(row, key, value)

    await db.commit()
    await db.refresh(row)
    return row


@router.patch("/avatar", response_model=ProfileResponse)
async def patch_avatar(
    body: AvatarPatchBody,
    db: AsyncSession = Depends(get_db),
    user_data: dict = Depends(get_current_user),
):
    uid = user_data.get("uid")
    row = await _get_db_user(db, uid, for_update=True)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Пользователь не найден.",
        )

    row.avatar_emoji = body.avatar_emoji
    await db.commit()
    await db.refresh(row)
    return row
