import asyncio

import httpx
from fastapi import Depends, FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def test_stats_and_shared_user_limit(monkeypatch):
    monkeypatch.setenv("DB_USER", "")
    monkeypatch.setenv("DB_PASSWORD", "")
    monkeypatch.setenv("DB_NAME", "")
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

    from admin.routes import router
    from auth.auth_routes import get_current_user
    from auth.security import create_access_token
    from database.database import Base, get_db
    from database.models import Comments, Events, News, Topics, User
    from rate_limit import limiter

    async def run():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db:
            db.add_all(
                [
                    User(
                        id="admin",
                        email="admin@example.test",
                        role="admin",
                        hashed_password="unused",
                    ),
                    User(
                        id="student",
                        email="student@example.test",
                        role="student",
                        hashed_password="unused",
                    ),
                    User(
                        id="council",
                        email="council@example.test",
                        role="council",
                        hashed_password="unused",
                    ),
                    News(id="news", title="Title", content="Text", author_id="admin"),
                    Topics(id="topic", title="Topic", anon=False),
                    Comments(
                        id="comment",
                        topic_id="topic",
                        user_id="student",
                        content="Text",
                    ),
                    Events(
                        id="active",
                        status="published",
                        news_id="news",
                        event_start="x",
                        event_end="y",
                        location="x",
                        max_partic=1,
                        cur_partic=0,
                    ),
                    Events(
                        id="finished",
                        status="finished",
                        news_id="news",
                        event_start="x",
                        event_end="y",
                        location="x",
                        max_partic=1,
                        cur_partic=0,
                    ),
                ]
            )
            await db.commit()

        async def override_db():
            async with sessions() as db:
                yield db

        tokens = {
            uid: create_access_token({"sub": uid})
            for uid in ("admin", "student", "council")
        }
        limiter.reset()
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_db] = override_db

        @app.get("/first")
        @app.get("/second")
        async def protected(user: dict = Depends(get_current_user)):
            return {"uid": user["uid"]}

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:

            async def get(path, token):
                return await client.get(
                    path,
                    headers={"Authorization": f"Bearer {tokens.get(token, token)}"},
                )

            result = await get("/admin/stats", "admin")
            assert result.status_code == 200
            assert result.json() == {
                "users": 3,
                "news": 1,
                "comments": 1,
                "active_events": 1,
            }
            assert (await get("/admin/stats", "student")).status_code == 403
            assert (await get("/admin/stats", "council")).status_code == 403
            assert (await get("/admin/stats", "invalid")).status_code == 401
            assert (await client.get("/admin/stats")).status_code in (401, 403)
            limiter.reset()
            for index in range(60):
                assert (
                    await get("/first" if index % 2 else "/second", "student")
                ).status_code == 200
            assert (await get("/second", "student")).status_code == 429
            assert (await get("/first", "admin")).status_code == 200
        await engine.dispose()
        limiter.reset()

    asyncio.run(run())
