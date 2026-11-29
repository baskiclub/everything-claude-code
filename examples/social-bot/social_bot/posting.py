"""Drafts, admin approval in Telegram, and publishing to the platforms."""

from __future__ import annotations

import logging
import time
from datetime import datetime

from .brain import Brain
from .config import Config
from .store import Draft, Store
from .telegram import TelegramClient, TelegramError, post_link

log = logging.getLogger(__name__)

LABELS = {"telegram": "Telegram", "vk": "VK", "instagram": "Instagram"}


def _fmt_time(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().strftime("%d.%m %H:%M %Z")


class Poster:
    def __init__(self, cfg: Config, store: Store, brain: Brain, tg: TelegramClient, vk=None, ig=None):
        self.cfg = cfg
        self.store = store
        self.brain = brain
        self.tg = tg
        self.vk = vk
        self.ig = ig

    @property
    def admin(self) -> int:
        return self.cfg.telegram.admin_id

    # --- drafts -------------------------------------------------------------

    def create_draft(self, plan_id: str, topic: str, notes: str, image_url: str,
                     platforms: list[str], publish_at: float, feedback: str = "") -> Draft | None:
        targets = [p for p in platforms if p in self.cfg.enabled_platforms]
        if "instagram" in targets and not image_url:
            targets.remove("instagram")
            self.tg.send_message(self.admin, f"«{topic}»: Instagram пропущен — для него нужна картинка (image_url).")
        if not targets:
            self.tg.send_message(self.admin, f"«{topic}»: нет ни одной подключённой площадки для публикации.")
            return None

        posts = self.brain.write_posts(topic, notes, has_image=bool(image_url), feedback=feedback)
        texts = {p: getattr(posts, p) for p in targets}
        draft = self.store.add_draft(plan_id, topic, notes, image_url, targets, publish_at, texts)
        self.send_for_approval(draft)
        return draft

    def send_for_approval(self, draft: Draft) -> None:
        for platform in draft.platforms:
            header = f"[{LABELS[platform]}] черновик #{draft.id}\n\n"
            self._send_preview(header + draft.texts[platform], html=platform == "telegram")
        when = "сразу после подтверждения" if draft.publish_at <= time.time() else _fmt_time(draft.publish_at)
        image = f"\nКартинка: {draft.image_url}" if draft.image_url else ""
        control = self.tg.send_message(
            self.admin,
            f"Черновик #{draft.id}: {draft.topic}\n"
            f"Площадки: {', '.join(LABELS[p] for p in draft.platforms)}\n"
            f"Публикация: {when}{image}\n\n"
            "Чтобы переписать с правками, ответьте на это сообщение текстом правок.",
            reply_markup={"inline_keyboard": [[
                {"text": "Опубликовать", "callback_data": f"approve:{draft.id}"},
                {"text": "Переписать", "callback_data": f"redo:{draft.id}"},
                {"text": "Отклонить", "callback_data": f"reject:{draft.id}"},
            ]]},
        )
        self.store.set_control_message(draft.id, control["message_id"])

    def _send_preview(self, text: str, html: bool) -> None:
        try:
            self.tg.send_message(self.admin, text[:4096], html=html)
        except TelegramError:
            # Invalid HTML from the model: show it raw so the admin can see the problem.
            self.tg.send_message(self.admin, text[:4096])

    def redo(self, draft: Draft, feedback: str = "") -> None:
        if not self.store.set_status(draft.id, "rejected", expected="pending"):
            self.tg.send_message(self.admin, f"Черновик #{draft.id} уже обработан.")
            return
        self.create_draft(draft.plan_id, draft.topic, draft.notes, draft.image_url,
                          draft.platforms, draft.publish_at, feedback=feedback)

    # --- admin buttons ------------------------------------------------------

    def handle_callback(self, callback: dict) -> None:
        if callback.get("from", {}).get("id") != self.admin:
            self.tg.answer_callback(callback["id"], "Недоступно")
            return
        action, _, raw_id = callback.get("data", "").partition(":")
        draft = self.store.get_draft(int(raw_id)) if raw_id.isdigit() else None
        if draft is None:
            self.tg.answer_callback(callback["id"], "Черновик не найден")
            return
        message = callback.get("message") or {}
        if message.get("message_id"):
            self.tg.clear_buttons(self.admin, message["message_id"])

        if action == "approve":
            ok = self.store.set_status(draft.id, "approved", expected="pending")
            self.tg.answer_callback(callback["id"], "Одобрено" if ok else "Уже обработан")
            if ok:
                self.publish_due()
        elif action == "reject":
            ok = self.store.set_status(draft.id, "rejected", expected="pending")
            self.tg.answer_callback(callback["id"], "Отклонено" if ok else "Уже обработан")
        elif action == "redo":
            self.tg.answer_callback(callback["id"], "Переписываю…")
            self.redo(draft)
        else:
            self.tg.answer_callback(callback["id"], "Неизвестное действие")

    # --- publishing ---------------------------------------------------------

    def publish_due(self, now: float | None = None) -> None:
        for draft in self.store.due_approved(time.time() if now is None else now):
            # Compare-and-set so the scheduler and a button press never publish twice.
            if self.store.set_status(draft.id, "publishing", expected="approved"):
                self.publish(draft)

    def publish(self, draft: Draft) -> None:
        results: dict[str, str] = {}
        failed = False
        for platform in draft.platforms:
            try:
                results[platform] = self._publish_one(platform, draft.texts[platform], draft.image_url)
            except Exception as exc:  # one platform failing must not block the others
                failed = True
                results[platform] = f"ошибка: {exc}"
                log.warning("publish %s draft #%s failed: %s", platform, draft.id, exc)
        self.store.set_results(draft.id, results)
        self.store.set_status(draft.id, "failed" if failed else "published")
        lines = [f"{'Опубликовано частично' if failed else 'Опубликовано'}: #{draft.id} {draft.topic}"]
        lines += [f"{LABELS[p]}: {r}" for p, r in results.items()]
        self.tg.send_message(self.admin, "\n".join(lines))

    def _publish_one(self, platform: str, text: str, image_url: str) -> str:
        if self.cfg.dry_run:
            log.info("[dry-run] %s: %s", platform, text[:80])
            return "dry-run, не опубликовано"
        if platform == "telegram":
            channel = self.cfg.telegram.channel_id
            send = (lambda html: self.tg.send_photo(channel, image_url, text, html=html)) if image_url \
                else (lambda html: self.tg.send_message(channel, text, html=html))
            try:
                message = send(True)
            except TelegramError as exc:
                if "parse" not in str(exc).lower():
                    raise
                message = send(False)
            return post_link(channel, message)
        if platform == "vk":
            return self.vk.wall_post(text, image_url)
        if platform == "instagram":
            return self.ig.publish_photo(image_url, text)
        raise ValueError(f"unknown platform {platform}")
