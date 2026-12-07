from pydantic import BaseModel


class AdminStats(BaseModel):
    users: int
    news: int
    comments: int
    active_events: int
