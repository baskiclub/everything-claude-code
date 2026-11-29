"""Content plan: a JSON list of posts with publication times."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

PLATFORMS = ("telegram", "vk", "instagram")
STALE_AFTER_SECONDS = 6 * 3600


@dataclass(frozen=True)
class PlanItem:
    id: str
    topic: str
    publish_at: float
    notes: str = ""
    image_url: str = ""
    platforms: tuple[str, ...] = field(default=PLATFORMS)


def parse_item(raw: dict) -> PlanItem:
    for key in ("id", "topic", "publish_at"):
        if not raw.get(key):
            raise ValueError(f"plan item is missing {key!r}: {raw}")
    when = datetime.fromisoformat(raw["publish_at"])
    if when.tzinfo is None:
        raise ValueError(f"publish_at must include a timezone, e.g. +03:00: {raw['publish_at']}")
    platforms = tuple(raw.get("platforms") or PLATFORMS)
    unknown = set(platforms) - set(PLATFORMS)
    if unknown:
        raise ValueError(f"unknown platforms {sorted(unknown)} in item {raw['id']}")
    return PlanItem(
        id=str(raw["id"]),
        topic=raw["topic"],
        publish_at=when.timestamp(),
        notes=raw.get("notes", ""),
        image_url=raw.get("image_url", ""),
        platforms=platforms,
    )


def load_plan(path: Path) -> list[PlanItem]:
    if not path.exists():
        return []
    return [parse_item(raw) for raw in json.loads(path.read_text(encoding="utf-8"))]


def items_needing_draft(items: list[PlanItem], now: float, lead_minutes: int, has_draft) -> list[PlanItem]:
    """Items whose draft window has opened, that have no draft yet and are not long overdue."""
    lead = lead_minutes * 60
    return [
        item for item in items
        if item.publish_at - lead <= now
        and item.publish_at > now - STALE_AFTER_SECONDS
        and not has_draft(item.id)
    ]
