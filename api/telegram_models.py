"""Tables of the Telegram subscription bot (imported by api/models.py so create_all sees them)."""
from __future__ import annotations

import time

from sqlalchemy import BigInteger, Column
from sqlmodel import Field, SQLModel


def _now() -> float:
    return time.time()


class TelegramSubscriber(SQLModel, table=True):
    __tablename__ = "telegram_subscribers"
    id: int | None = Field(default=None, primary_key=True)
    chat_id: int = Field(sa_column=Column(BigInteger, unique=True, index=True, nullable=False))
    username: str = ""
    first_name: str = ""
    language: str = ""                      # Telegram's language_code guess (kk / ru / en / ...)
    subscribed_ts: float = Field(default_factory=_now)
    last_sent_ts: float | None = None
    sent_count: int = 0
