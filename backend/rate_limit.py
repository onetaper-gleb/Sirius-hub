from fastapi import HTTPException
from limits import parse
from slowapi import Limiter

# A single scope makes the budget common to all authenticated endpoints.
limiter = Limiter(key_func=lambda: "")
user_limit = parse("60/minute")


def check_user_rate_limit(uid: str) -> None:
    if not limiter.limiter.hit(user_limit, "authenticated", uid):
        raise HTTPException(status_code=429, detail="Превышен лимит запросов")
