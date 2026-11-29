"""Entry point: runs the Telegram, VK, Instagram and scheduler loops."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from .brain import Brain, BrainError
from .community import Community
from .config import Config, load_config
from .instagram import InstagramClient
from .plan import items_needing_draft, load_plan
from .posting import Poster
from .store import Store
from .telegram import TelegramClient
from .vk import VKClient

log = logging.getLogger("social_bot")

HELP = (
    "Команды:\n"
    "/post тема — сделать черновик сейчас\n"
    "/post тема | https://ссылка-на-картинку — то же с картинкой\n"
    "/plan — ближайшие пункты контент-плана\n\n"
    "Ответ на сообщение черновика с текстом правок — переписать черновик."
)


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.store = Store(cfg.db_path)
        self.brain = Brain(cfg.model, cfg.brand_profile)
        self.tg = TelegramClient(cfg.telegram.token)
        self.vk = VKClient(cfg.vk.token, cfg.vk.group_id, cfg.vk.api_version) if cfg.vk else None
        self.ig = (InstagramClient(cfg.instagram.user_id, cfg.instagram.access_token, cfg.instagram.graph_version)
                   if cfg.instagram else None)
        self.poster = Poster(cfg, self.store, self.brain, self.tg, self.vk, self.ig)
        self.community = Community(cfg, self.store, self.brain, self.tg, self.vk, self.ig)
        # Claude calls take seconds; run handlers off the polling threads.
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="handler")

    def _safe(self, fn, *args) -> None:
        try:
            fn(*args)
        except Exception:
            log.exception("handler %s failed", getattr(fn, "__name__", fn))

    # --- Telegram -----------------------------------------------------------

    def handle_update(self, update: dict) -> None:
        if "callback_query" in update:
            self.poster.handle_callback(update["callback_query"])
            return
        message = update.get("message")
        if not message:
            return
        is_admin_dm = (message.get("chat", {}).get("type") == "private"
                       and message.get("from", {}).get("id") == self.cfg.telegram.admin_id)
        if is_admin_dm:
            self.handle_admin(message)
        else:
            self.community.handle_tg_message(message)

    def handle_admin(self, message: dict) -> None:
        text = (message.get("text") or "").strip()
        replied = message.get("reply_to_message")
        if replied and text and not text.startswith("/"):
            draft = self.store.draft_by_control_message(replied["message_id"])
            if draft:
                self.poster.redo(draft, feedback=text)
                return
        if text.startswith("/post"):
            topic, _, image = text[len("/post"):].partition("|")
            if not topic.strip():
                self.tg.send_message(self.cfg.telegram.admin_id, "Напишите тему: /post тема")
                return
            try:
                self.poster.create_draft(f"manual-{uuid.uuid4().hex[:8]}", topic.strip(), "", image.strip(),
                                         list(self.cfg.enabled_platforms), time.time())
            except BrainError as exc:
                self.tg.send_message(self.cfg.telegram.admin_id, f"Не удалось написать пост: {exc}")
            return
        if text.startswith("/plan"):
            now = time.time()
            upcoming = sorted((i for i in load_plan(self.cfg.content_plan_path) if i.publish_at > now),
                              key=lambda i: i.publish_at)[:10]
            lines = [time.strftime("%d.%m %H:%M", time.localtime(i.publish_at)) + f" — {i.topic}" for i in upcoming]
            self.tg.send_message(self.cfg.telegram.admin_id, "\n".join(lines) or "В плане нет будущих постов.")
            return
        self.tg.send_message(self.cfg.telegram.admin_id, HELP)

    def telegram_loop(self) -> None:
        offset = int(self.store.get_kv("tg_offset", "0")) or None
        while True:
            try:
                updates = self.tg.get_updates(offset)
            except Exception as exc:
                log.warning("telegram poll failed: %s", exc)
                time.sleep(5)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                self.store.set_kv("tg_offset", str(offset))
                self.pool.submit(self._safe, self.handle_update, update)

    # --- other loops --------------------------------------------------------

    def vk_loop(self) -> None:
        while True:
            try:
                for event in self.vk.long_poll():
                    self.pool.submit(self._safe, self.community.handle_vk_event, event)
            except Exception as exc:
                log.warning("vk long poll failed: %s", exc)
                time.sleep(10)

    def instagram_loop(self) -> None:
        while True:
            self._safe(self.community.poll_instagram)
            time.sleep(self.cfg.instagram_poll_seconds)

    def scheduler_tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        try:
            plan = load_plan(self.cfg.content_plan_path)
        except ValueError as exc:
            log.error("content plan is invalid: %s", exc)
            plan = []
        for item in items_needing_draft(plan, now, self.cfg.draft_lead_minutes, self.store.has_plan_item):
            try:
                self.poster.create_draft(item.id, item.topic, item.notes, item.image_url,
                                         list(item.platforms), item.publish_at)
            except BrainError as exc:
                log.warning("draft for %s failed: %s", item.id, exc)
        self.poster.publish_due(now)

    def scheduler_loop(self) -> None:
        while True:
            self._safe(self.scheduler_tick)
            time.sleep(30)

    def run(self) -> None:
        loops = [self.telegram_loop, self.scheduler_loop]
        if self.vk:
            loops.append(self.vk_loop)
        if self.ig:
            loops.append(self.instagram_loop)
        for loop in loops:
            threading.Thread(target=loop, name=loop.__name__, daemon=True).start()
        log.info("started: platforms=%s dry_run=%s", ",".join(self.cfg.enabled_platforms), self.cfg.dry_run)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            log.info("stopping")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(threadName)s %(message)s")
    App(load_config()).run()


if __name__ == "__main__":
    main()
