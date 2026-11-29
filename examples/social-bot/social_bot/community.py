"""Automatic replies to messages and comments, plus moderation."""

from __future__ import annotations

import logging
from collections.abc import Callable

from .brain import Brain, BrainError, Decision
from .config import Config
from .store import Store
from .telegram import TelegramClient

log = logging.getLogger(__name__)


class Community:
    def __init__(self, cfg: Config, store: Store, brain: Brain, tg: TelegramClient, vk=None, ig=None):
        self.cfg = cfg
        self.store = store
        self.brain = brain
        self.tg = tg
        self.vk = vk
        self.ig = ig

    def _notify(self, text: str) -> None:
        self.tg.send_message(self.cfg.telegram.admin_id, text[:4000])

    def _act(self, where: str, author: str, text: str, decide: Callable[[], Decision],
             reply: Callable[[str], None], hide: Callable[[], None] | None) -> str:
        """Run Claude's decision and carry it out. Returns the action taken."""
        try:
            decision = decide()
        except BrainError as exc:
            decision = Decision(action="escalate", reply_text="", reason=f"ошибка модели: {exc}")

        action = decision.action
        if action == "hide" and hide is None:
            action = "ignore"
        if action == "reply" and not self.store.take_reply_slot(self.cfg.max_auto_replies_per_hour):
            action = "escalate"
            decision = Decision(action="escalate", reply_text="", reason="достигнут лимит автоответов в час")

        quote = text[:500]
        if self.cfg.dry_run:
            log.info("[dry-run] %s от %s -> %s (%s)", where, author, action, decision.reason)
            return action
        try:
            if action == "reply":
                reply(decision.reply_text)
            elif action == "hide":
                hide()
                self._notify(f"Скрыто ({where}) от {author}: «{quote}»\nПричина: {decision.reason}")
            elif action == "escalate":
                if decision.reply_text.strip():
                    reply(decision.reply_text)
                self._notify(f"Нужен ответ человека ({where}) от {author}:\n«{quote}»\nПричина: {decision.reason}")
        except Exception as exc:
            log.warning("%s: action %s failed: %s", where, action, exc)
            self._notify(f"Не удалось выполнить «{action}» ({where}) от {author}: {exc}\n«{quote}»")
        return action

    # --- Telegram -----------------------------------------------------------

    def handle_tg_message(self, message: dict) -> str | None:
        text = message.get("text") or message.get("caption") or ""
        sender = message.get("from") or {}
        chat = message.get("chat") or {}
        if not text or sender.get("is_bot") or message.get("sender_chat") or message.get("is_automatic_forward"):
            return None
        author = f"@{sender['username']}" if sender.get("username") else sender.get("first_name", "подписчик")
        chat_id, msg_id = chat.get("id"), message.get("message_id")

        def reply(t: str) -> None:
            self.tg.send_message(chat_id, t, reply_to=msg_id)

        if chat.get("type") == "private":
            return self._act("Telegram, личка", author, text,
                             lambda: self.brain.decide_dm("telegram", author, text), reply, None)

        if self.cfg.telegram.discussion_id and chat_id == self.cfg.telegram.discussion_id:
            post = (message.get("reply_to_message") or {})
            post_text = post.get("text") or post.get("caption") or ""
            return self._act("Telegram, комментарии", author, text,
                             lambda: self.brain.decide_comment("telegram", post_text, author, text), reply,
                             lambda: self.tg.delete_message(chat_id, msg_id))
        return None

    # --- VK -----------------------------------------------------------------

    def handle_vk_event(self, event: dict) -> str | None:
        kind = event.get("type")
        obj = event.get("object") or {}
        if event.get("event_id") and not self.store.mark_seen("vk", event["event_id"]):
            return None

        if kind == "message_new":
            message = obj.get("message") or obj
            from_id, text = message.get("from_id", 0), message.get("text", "")
            if from_id <= 0 or not text:
                return None
            author = f"id{from_id}"
            return self._act("VK, сообщения", author, text,
                             lambda: self.brain.decide_dm("vk", author, text),
                             lambda t: self.vk.send_message(message["peer_id"], t), None)

        if kind == "wall_reply_new":
            from_id, text = obj.get("from_id", 0), obj.get("text", "")
            if from_id <= 0 or not text:
                return None
            author, post_id, comment_id = f"id{from_id}", obj["post_id"], obj["id"]

            def decide() -> Decision:
                try:
                    post_text = self.vk.get_post_text(post_id)
                except Exception:
                    post_text = ""
                return self.brain.decide_comment("vk", post_text, author, text)

            return self._act("VK, комментарии", author, text, decide,
                             lambda t: self.vk.reply_comment(post_id, comment_id, t),
                             lambda: self.vk.delete_comment(comment_id))
        return None

    # --- Instagram ----------------------------------------------------------

    def poll_instagram(self) -> int:
        """Process new comments on recent posts. Returns how many were handled."""
        first_run = self.store.get_kv("ig_initialized") != "1"
        own = self.ig.username
        handled = 0
        for media in self.ig.recent_media(limit=10):
            for comment in self.ig.comments(media["id"]):
                if not self.store.mark_seen("instagram", comment["id"]) or first_run:
                    # On the very first run, only remember existing comments: never
                    # answer months-old threads.
                    continue
                if comment.get("username") == own or not comment.get("text"):
                    continue
                author, text, caption = f"@{comment.get('username', '?')}", comment["text"], media.get("caption", "")
                self._act("Instagram, комментарии", author, text,
                          lambda: self.brain.decide_comment("instagram", caption, author, text),
                          lambda t, cid=comment["id"]: self.ig.reply(cid, t),
                          lambda cid=comment["id"]: self.ig.hide(cid))
                handled += 1
        self.store.set_kv("ig_initialized", "1")
        return handled
