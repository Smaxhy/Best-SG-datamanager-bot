"""One player's credit from one Discord log message (a message can credit several players)."""

from datetime import datetime, timezone
from sqlalchemy import BigInteger, Float, Integer, String, DateTime, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from models.base import Base


class LogEntry(Base):
    __tablename__ = "log_entries"
    __table_args__ = (UniqueConstraint("message_id", "player_key", name="uq_log_entry_message_player"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    channel_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    scan_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    player_key: Mapped[str] = mapped_column(String(100), nullable=False)   # name_key of the logged username
    username: Mapped[str] = mapped_column(String(100), nullable=False)     # sheet username credited
    lore_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    sheet_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    ep: Mapped[float] = mapped_column(Float, default=0)
    tp: Mapped[float] = mapped_column(Float, default=0)
    mp: Mapped[float] = mapped_column(Float, default=0)
    status: Mapped[str] = mapped_column(String(30), default="success")  # success | skipped_ranklocked | skipped_trainingban
    dm_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    dm_name: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True
    )
