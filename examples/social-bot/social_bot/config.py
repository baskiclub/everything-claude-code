"""Configuration loaded from environment variables.

A platform is enabled only when all of its credentials are present, so the bot
can run with any subset of Telegram, VK and Instagram.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


@dataclass(frozen=True)
class TelegramConfig:
    token: str
    admin_id: int
    channel_id: str
    discussion_id: int | None


@dataclass(frozen=True)
class VKConfig:
    token: str
    group_id: int
    api_version: str


@dataclass(frozen=True)
class InstagramConfig:
    user_id: str
    access_token: str
    graph_version: str


@dataclass(frozen=True)
class Config:
    telegram: TelegramConfig
    vk: VKConfig | None
    instagram: InstagramConfig | None
    model: str
    brand_profile: str
    content_plan_path: Path
    db_path: Path
    draft_lead_minutes: int
    max_auto_replies_per_hour: int
    instagram_poll_seconds: int
    dry_run: bool
    enabled_platforms: tuple[str, ...] = field(default=())


def load_config() -> Config:
    tg_token = _env("TELEGRAM_BOT_TOKEN")
    admin_id = _env("TELEGRAM_ADMIN_ID")
    if not tg_token or not admin_id:
        # Telegram is mandatory: it is the admin's approval channel.
        raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_ADMIN_ID are required")

    discussion = _env("TELEGRAM_DISCUSSION_ID")
    telegram = TelegramConfig(
        token=tg_token,
        admin_id=int(admin_id),
        channel_id=_env("TELEGRAM_CHANNEL_ID"),
        discussion_id=int(discussion) if discussion else None,
    )

    vk = None
    if _env("VK_TOKEN") and _env("VK_GROUP_ID"):
        vk = VKConfig(
            token=_env("VK_TOKEN"),
            group_id=abs(int(_env("VK_GROUP_ID"))),
            api_version=_env("VK_API_VERSION", "5.199"),
        )

    instagram = None
    if _env("IG_USER_ID") and _env("IG_ACCESS_TOKEN"):
        instagram = InstagramConfig(
            user_id=_env("IG_USER_ID"),
            access_token=_env("IG_ACCESS_TOKEN"),
            graph_version=_env("IG_GRAPH_VERSION", "v21.0"),
        )

    enabled = []
    if telegram.channel_id:
        enabled.append("telegram")
    if vk:
        enabled.append("vk")
    if instagram:
        enabled.append("instagram")

    brand_path = Path(_env("BRAND_PROFILE_PATH", "brand.md"))
    brand_profile = brand_path.read_text(encoding="utf-8") if brand_path.exists() else ""

    return Config(
        telegram=telegram,
        vk=vk,
        instagram=instagram,
        model=_env("CLAUDE_MODEL", "claude-opus-5-5"),
        brand_profile=brand_profile,
        content_plan_path=Path(_env("CONTENT_PLAN_PATH", "content_plan.json")),
        db_path=Path(_env("DB_PATH", "social_bot.sqlite3")),
        draft_lead_minutes=_env_int("DRAFT_LEAD_MINUTES", 120),
        max_auto_replies_per_hour=_env_int("MAX_AUTO_REPLIES_PER_HOUR", 30),
        instagram_poll_seconds=_env_int("IG_POLL_SECONDS", 120),
        dry_run=_env("DRY_RUN").lower() in {"1", "true", "yes"},
        enabled_platforms=tuple(enabled),
    )
