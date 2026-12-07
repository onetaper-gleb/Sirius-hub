import base64
import binascii
import io
import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query
from PIL import Image
from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from auth.auth_routes import get_current_user, require_council_role
from database.constants import COMMENT_MAX, TITLE_LEN
from database.database import get_db
from database.models import (
    Events,
    EventStatus,
    FavoriteNews,
    News,
    NewsView,
    Registrations,
    RegStatus,
    Topics,
)
from utils.logger import set_logger

from .schemas import (
    EventResponse,
    NewsCreateRequest,
    NewsResponse,
    NewsUpdateRequest,
    NewsViewResponse,
    RegistrationResponse,
    normalize_legacy_event_time,
)

router = APIRouter(
    prefix="/news",
    tags=["News"],
)

logger = logging.getLogger("logs")

MAX_FILE_SIZE = 4 * 1024 * 1024
UPLOAD_DIR = "uploads"
OCCUPIED_REGISTRATION_STATUSES = {
    RegStatus.moderation.value,
    RegStatus.confirmed.value,
}


class NotFound(HTTPException):
    def __init__(self, status_code: int = 404, detail: str = "Not found"):
        super().__init__(status_code=status_code, detail=detail)


async def process_image(image: str | None):
    if not image:

        logger.debug("Image not found")
        return None

    try:
        contents = base64.b64decode(image)
    except (binascii.Error, ValueError):
        logger.warning("Invalid base64 format")
        raise HTTPException(400, "Invalid base64 format")

    if len(contents) > MAX_FILE_SIZE:

        logger.warning(
            f"The file size: {len(contents)}. The file size must not exceed 4 MB"
        )
        raise HTTPException(
            400, f"The file size: {len(contents)}. The file size must not exceed 4 MB."
        )

    try:
        img = Image.open(io.BytesIO(contents))
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")

        img.thumbnail((800, 800))

        os.makedirs(UPLOAD_DIR, exist_ok=True)

        logger.info("image opened, converted to RGB if needed, and resized")

        file_name = f"{uuid.uuid4()}.webp"
        file_path = f"uploads/{file_name}"
        img.save(file_path, format="WEBP", quality=75)

        logger.info(f"Image saved successfully: {file_path}")

        return f"/static/{file_name}"

    except Exception:

        logger.warning("Invalid image format or file corrupted")
        raise HTTPException(400, "Invalid image format or file corrupted")


async def delete_old_image(image_url: str | None) -> None:
    if not image_url:

        logger.debug("Image not found")
        return

    if not image_url.startswith("/static/"):
        return
    file_name = image_url[len("/static/") :]
    if not file_name or Path(file_name).name != file_name or "\\" in file_name:
        return
    old_file_path = Path(UPLOAD_DIR) / file_name
    if old_file_path.is_file() and not old_file_path.is_symlink():
        old_file_path.unlink()
        logger.info("Successful image deletion")


async def get_news_or_404(db: AsyncSession, news_id: str, for_update=False):

    stmt = select(News).where(News.id == news_id)
    if for_update:
        stmt = stmt.with_for_update()

    result = await db.execute(stmt)
    news = result.scalar_one_or_none()

    if not news:
        raise NotFound(status_code=404, detail="Новость не найдена")
    return news


async def get_event_or_404(db: AsyncSession, event_id: str, for_update=False):

    stmt = select(Events).where(Events.id == event_id)
    if for_update:
        stmt = stmt.with_for_update()

    result = await db.execute(stmt)
    event = result.scalar_one_or_none()

    if not event:
        raise NotFound(status_code=404, detail="Событие не найдено")
    return event


async def get_topic_or_404(db: AsyncSession, topic_id: str, for_update=False):

    stmt = select(Topics).where(Topics.id == topic_id)
    if for_update:
        stmt = stmt.with_for_update()

    result = await db.execute(stmt)
    topic = result.scalar_one_or_none()

    if not topic:
        raise NotFound(status_code=404, detail="Топик не найден")
    return topic


def validate_event_status(status: str):
    if status not in [s.value for s in EventStatus]:
        valid_values = ", ".join([s.value for s in EventStatus])
        raise HTTPException(
            status_code=400, detail=f"Недопустимый статус. Доступные: {valid_values}"
        )


def validate_registration_status(status: str):
    if status not in [s.value for s in RegStatus]:
        valid_values = ", ".join([s.value for s in RegStatus])
        raise HTTPException(
            400, f"Недопустимый статус: {status}, доступные: {valid_values}"
        )


def validate_event_data(request):
    if not all(
        [
            request.event_status,
            request.event_start,
            request.event_end,
            request.location,
            request.max_partic,
        ]
    ):
        raise HTTPException(
            status_code=400,
            detail="Для создания события обязательны все поля: event_status, event_start, event_end, location, max_partic",
        )

    validate_event_status(request.event_status)

    if request.max_partic < 1:
        raise HTTPException(status_code=400, detail="max_partic должно быть больше 0")
    validate_event_times(request.event_start, request.event_end)


def validate_event_times(start: datetime, end: datetime):
    start = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
    end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
    if start >= end:
        raise HTTPException(
            status_code=400, detail="Событие должно закончиться после начала"
        )


def validate_topic_title(title: str):
    if len(title) > TITLE_LEN:
        raise HTTPException(400, f"Topic title must not exceed {TITLE_LEN} characters")


@router.post("/", response_model=NewsResponse)
async def create_news(
    request: NewsCreateRequest,
    user: dict = Depends(require_council_role),
    db: AsyncSession = Depends(get_db),
):

    if request.has_event:
        validate_event_data(request)
        logger.debug("Validating event data")

    image_url = await process_image(request.image)
    logger.debug("Processing image from request")

    new_news = News(
        title=request.title,
        content=request.content,
        image_url=image_url,
        author_id=user.get("uid"),
        has_event=request.has_event,
        event_id=None,
        has_topic=request.has_topic,
        topic_id=None,
    )

    db.add(new_news)
    logger.debug("Adding new news record to database session")
    await db.flush()

    if request.has_event:

        new_event = Events(
            status=request.event_status,
            event_start=request.event_start.isoformat(),
            event_end=request.event_end.isoformat(),
            location=request.location,
            max_partic=request.max_partic,
            cur_partic=0,
            is_reg_open=request.is_reg_open,
            news_id=new_news.id,
        )

        db.add(new_event)
        logger.debug("Adding new event record to database session")
        await db.flush()

        new_news.event_id = new_event.id
        logger.debug("Linking event ID to news record")

        db.add(new_news)

    if request.has_topic:
        new_topic = Topics(
            title=request.title,
            anon=request.anon,
            news_id=new_news.id,
        )

        db.add(new_topic)
        logger.debug("Adding new topic record to database session")

        await db.flush()
        new_news.topic_id = new_topic.id
        logger.debug("Linking topic ID to news record")

        db.add(new_news)

    await db.commit()
    logger.info(
        f"Transaction committed successfully: news created. title: {new_news.title}"
    )

    await db.refresh(new_news)
    logger.debug("Refreshing news object")

    if request.has_event:
        await db.refresh(new_event)
        logger.debug("Refreshing event object")
    if request.has_topic:
        await db.refresh(new_topic)
        logger.debug("Refreshing topic object")

    return new_news


@router.put("/{news_id}", response_model=NewsResponse)
async def update_news(
    news_id: str,
    request: NewsUpdateRequest,
    user: dict = Depends(require_council_role),
    db: AsyncSession = Depends(get_db),
):
    news = await get_news_or_404(db, news_id, for_update=True)
    logger.debug("Fetching news by ID")

    has_topic = news.has_topic if request.has_topic is None else request.has_topic
    if has_topic:
        validate_topic_title(news.title if request.title is None else request.title)

    if request.title is not None:
        news.title = request.title
        logger.debug("Title updated")
    if request.content is not None:
        news.content = request.content
        logger.debug("Content updated")
    if request.has_event is not None:
        news.has_event = request.has_event
        logger.debug("Field 'has_event' updated")
    if request.has_topic is not None:
        news.has_topic = request.has_topic
        logger.debug("Field 'has_topic' updated")

    if request.has_event:
        if news.event_id:
            event = await get_event_or_404(db, news.event_id, for_update=True)
            logger.debug("Fetching event by ID")

            if request.event_status is not None:
                validate_event_status(request.event_status)
                event.status = request.event_status
                logger.debug("Status updated")
            if request.event_start is not None:
                event.event_start = request.event_start.isoformat()
                logger.debug("Event_start updated")
            if request.event_end is not None:
                event.event_end = request.event_end.isoformat()
                logger.debug("Event_end updated")
            if request.location is not None:
                event.location = request.location
                logger.debug("Location updated")
            if request.max_partic is not None:
                if request.max_partic < max(1, event.cur_partic):
                    await db.rollback()
                    raise HTTPException(400, "max_partic должно быть больше 0")
                event.max_partic = request.max_partic
                logger.debug("Maximum number of participants updated")
            if request.is_reg_open is not None:
                event.is_reg_open = request.is_reg_open
                logger.debug("Field 'is_reg_open' updated")
            validate_event_times(
                datetime.fromisoformat(normalize_legacy_event_time(event.event_start)),
                datetime.fromisoformat(normalize_legacy_event_time(event.event_end)),
            )

        else:
            validate_event_data(request)
            logger.debug("Validating event data")

            new_event = Events(
                status=request.event_status,
                event_start=request.event_start.isoformat(),
                event_end=request.event_end.isoformat(),
                location=request.location,
                max_partic=request.max_partic,
                cur_partic=0,
                is_reg_open=request.is_reg_open or False,
                news_id=news.id,
            )
            db.add(new_event)
            logger.debug("Adding event record to database session")

            await db.flush()
            news.event_id = new_event.id

    elif request.has_event is False and news.event_id:
        event = await get_event_or_404(db, news.event_id, for_update=True)
        logger.debug("Fetching event by ID")

        if event:
            news.event_id = None
            await db.flush()
            await db.delete(event)
            logger.debug("The existing event has been deleted.")

    old_image_url = None
    if request.image:
        new_image_url = await process_image(request.image)
        old_image_url = news.image_url
        news.image_url = new_image_url

        logger.debug("Image updated")

    if has_topic:
        if news.topic_id:
            topic = await get_topic_or_404(db, news.topic_id, for_update=True)
            logger.debug("Fetching topic by ID")
            if request.title is not None:
                topic.title = request.title
                logger.debug("Title updated")
            if request.anon is not None:
                topic.anon = request.anon
                logger.debug("Anon status updated")

        else:
            new_topic = Topics(
                title=request.title or news.title,
                anon=request.anon,
                news_id=news.id,
            )
            db.add(new_topic)
            logger.debug("Adding topic record to database session")
            await db.flush()
            news.topic_id = new_topic.id

    elif request.has_topic is False and news.topic_id:
        topic = await get_topic_or_404(db, news.topic_id, for_update=True)
        logger.debug("Fetching topic by ID")

        if topic:
            news.topic_id = None
            await db.flush()
            await db.delete(topic)
            logger.debug("The existing topic has been deleted.")

    await db.commit()
    await delete_old_image(old_image_url)
    await db.refresh(news)
    logger.info("Transaction committed: news updated successfully")

    return news


@router.post("/{news_id}/view", response_model=NewsViewResponse)
async def increment_news_view(
    news_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    news = await get_news_or_404(db, news_id, for_update=True)
    viewer_key = str(user["uid"])

    existing = await db.execute(
        select(NewsView.id).where(
            NewsView.news_id == news_id, NewsView.viewer_key == viewer_key
        )
    )
    if existing.scalar_one_or_none() is not None:
        return NewsViewResponse(
            news_id=news.id,
            views_count=news.views_count or 0,
            incremented=False,
        )

    db.add(NewsView(news_id=news_id, viewer_key=viewer_key))
    news.views_count = (news.views_count or 0) + 1
    await db.commit()
    await db.refresh(news)
    return NewsViewResponse(
        news_id=news.id,
        views_count=news.views_count,
        incremented=True,
    )


@router.get("/events/{event_id}", response_model=EventResponse)
async def get_event(
    event_id: str,
    db: AsyncSession = Depends(get_db),
):
    return await get_event_or_404(db, event_id)


@router.post("/{news_id}/favorite", status_code=204)
async def add_favorite_news(
    news_id: str,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_news_or_404(db, news_id, for_update=True)
    favorite = await db.get(FavoriteNews, (user["uid"], news_id))
    if favorite is None:
        db.add(FavoriteNews(user_id=user["uid"], news_id=news_id))
        await db.commit()


@router.delete("/{news_id}/favorite", status_code=204)
async def remove_favorite_news(
    news_id: str,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    favorite = await db.get(FavoriteNews, (user["uid"], news_id))
    if favorite is not None:
        await db.delete(favorite)
        await db.commit()


@router.delete("/{news_id}")
async def delete_news(
    news_id: str,
    user: dict = Depends(require_council_role),
    db: AsyncSession = Depends(get_db),
):
    news_item = await get_news_or_404(db, news_id, for_update=True)
    role = user.get("role", "student")

    if news_item.author_id != user.get("uid") and role not in ["admin", "council"]:
        raise HTTPException(status_code=403, detail="Нет прав на удаление")

    try:

        if news_item.event_id:
            event = await get_event_or_404(db, news_item.event_id, for_update=True)
            if event:
                news_item.event_id = None
                await db.flush()
                await db.delete(event)
        if news_item.topic_id:
            topic = await get_topic_or_404(db, news_item.topic_id, for_update=True)
            if topic:
                news_item.topic_id = None
                await db.flush()
                await db.delete(topic)

        await db.delete(news_item)

        await db.commit()
        await delete_old_image(news_item.image_url)
        return {"status": "success", "message": "Успешное удаление"}

    except NotFound as e:
        await db.rollback()
        raise

    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"Ошибка при удалении: {str(e)}")


@router.get("/", response_model=List[NewsResponse])
async def get_all_news(
    skip: int = 0,
    limit: int = 20,
    search: Optional[str] = Query(default=None, max_length=100),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(News)
    if search and search.strip():
        escaped = (
            search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        pattern = f"%{escaped}%"
        stmt = stmt.where(
            or_(
                News.title.ilike(pattern, escape="\\"),
                News.content.ilike(pattern, escape="\\"),
            )
        )
    result = await db.execute(
        stmt.order_by(News.created_at.desc()).offset(skip).limit(limit)
    )
    news_list = result.scalars().all()
    return news_list


@router.patch("/events/{event_id}", response_model=EventResponse)
async def update_event_status(
    event_id: str,
    status: str = Form(...),
    user: dict = Depends(require_council_role),
    db: AsyncSession = Depends(get_db),
):
    event = await get_event_or_404(db, event_id, for_update=True)

    validate_event_status(status)

    event.status = status
    await db.commit()
    await db.refresh(event)

    return event


@router.post("/events/{event_id}/register", response_model=RegistrationResponse)
async def create_reg(
    event_id: str,
    comment: Optional[str] = Form(default=None, max_length=COMMENT_MAX),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    event = await get_event_or_404(db, event_id, for_update=True)
    if not event.is_reg_open:
        raise HTTPException(status_code=400, detail="Регистрация на событие закрыта")

    result = await db.execute(
        select(Registrations).where(
            Registrations.event_id == event_id, Registrations.user_id == user.get("uid")
        )
    )
    existing_reg = result.scalar_one_or_none()
    if existing_reg:
        raise HTTPException(
            status_code=400, detail="Вы уже зарегистрированы на это событие"
        )

    if event.cur_partic >= event.max_partic:
        status = RegStatus.waiting_list
    else:
        status = RegStatus.moderation
        event.cur_partic += 1

    new_registration = Registrations(
        id=str(uuid.uuid4()),
        event_id=event_id,
        user_id=user.get("uid"),
        status=status.value,
        comment=comment,
    )

    db.add(new_registration)
    await db.commit()
    await db.refresh(new_registration)
    await db.refresh(event)

    return new_registration


@router.delete("/events/{event_id}/register")
async def delete_reg(
    event_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):

    event = await get_event_or_404(db, event_id, for_update=True)
    result = await db.execute(
        select(Registrations)
        .where(
            Registrations.event_id == event_id, Registrations.user_id == user.get("uid")
        )
        .with_for_update()
    )

    registration = result.scalar_one_or_none()
    if not registration:
        raise HTTPException(status_code=404, detail="Регистрация не найдена")

    await db.delete(registration)

    if registration.status in OCCUPIED_REGISTRATION_STATUSES:
        event.cur_partic -= 1

    await db.commit()
    return {"status": "success", "message": "Регистрация успешно отменена"}


@router.get(
    "/events/{event_id}/registrations", response_model=List[RegistrationResponse]
)
async def get_all_part(
    event_id: str,
    user: dict = Depends(require_council_role),
    db: AsyncSession = Depends(get_db),
):

    result = await db.execute(
        select(Registrations)
        .where(Registrations.event_id == event_id)
        .order_by(Registrations.id.asc())
    )
    registrations = result.scalars().all()

    return registrations


@router.patch("/events/{event_id}/{user_id}", response_model=RegistrationResponse)
async def update_part_status(
    event_id: str,
    user_id: str,
    status: str = Form(...),
    user: dict = Depends(require_council_role),
    db: AsyncSession = Depends(get_db),
):
    event = await get_event_or_404(db, event_id, for_update=True)
    news = await get_news_or_404(db, event.news_id)

    if not news:
        raise HTTPException(status_code=404, detail="Новость не найдена")

    result = await db.execute(
        select(Registrations)
        .where(Registrations.event_id == event_id, Registrations.user_id == user_id)
        .with_for_update()
    )

    registration = result.scalar_one_or_none()

    if not registration:
        raise HTTPException(status_code=404, detail="Регистрация не найдена")

    validate_registration_status(status)

    old_status = registration.status
    if (
        old_status not in OCCUPIED_REGISTRATION_STATUSES
        and status in OCCUPIED_REGISTRATION_STATUSES
    ):
        if event.cur_partic < event.max_partic:
            event.cur_partic += 1
        else:
            raise HTTPException(
                status_code=403, detail="Превышено максимальное количество участников"
            )
    elif (
        old_status in OCCUPIED_REGISTRATION_STATUSES
        and status not in OCCUPIED_REGISTRATION_STATUSES
    ):
        event.cur_partic -= 1

    registration.status = status

    await db.commit()
    await db.refresh(registration)
    await db.refresh(event)

    return registration


@router.get("/{news_id}", response_model=NewsResponse)
async def get_news(
    news_id: str,
    db: AsyncSession = Depends(get_db),
):
    return await get_news_or_404(db, news_id)
