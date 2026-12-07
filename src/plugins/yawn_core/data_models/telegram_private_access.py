"""Telegram-only private access; one user's consent is specific to one Bot."""

from nonebot_plugin_orm import Model
from sqlalchemy import BigInteger, false
from sqlalchemy.orm import Mapped, mapped_column


class TelegramPrivateAccess(Model):
    bot_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    started_at: Mapped[int | None] = mapped_column(BigInteger)
    blocked_at: Mapped[int | None] = mapped_column(BigInteger)
    revoked: Mapped[bool] = mapped_column(default=False, server_default=false())

    @property
    def active(self) -> bool:
        return (
            not self.revoked
            and self.started_at is not None
            and (self.blocked_at is None or self.blocked_at < self.started_at)
        )
