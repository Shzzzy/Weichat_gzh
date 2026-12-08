from sqlalchemy import String, Text
from sqlalchemy.orm import Mapped, mapped_column

from wechat_ops.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class AccountProfile(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "account_profiles"

    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    positioning: Mapped[str] = mapped_column(Text, nullable=False, default="")
    style_guide: Mapped[str] = mapped_column(Text, nullable=False, default="")
    timezone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="Asia/Shanghai",
    )

