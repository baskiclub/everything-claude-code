"""Minimal Telegram Bot API client (https://core.telegram.org/bots/api)."""

from __future__ import annotations

import requests


class TelegramError(RuntimeError):
    pass


class TelegramClient:
    def __init__(self, token: str, session: requests.Session | None = None):
        self._base = f"https://api.telegram.org/bot{token}/"
        self._http = session or requests.Session()

    def call(self, method: str, params: dict | None = None, http_timeout: float = 30):
        payload = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            resp = self._http.post(self._base + method, json=payload, timeout=http_timeout)
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            # Never include the URL: it contains the bot token.
            raise TelegramError(f"{method}: request failed ({type(exc).__name__})") from None
        if not data.get("ok"):
            raise TelegramError(f"{method}: {data.get('description', 'unknown error')}")
        return data["result"]

    def get_updates(self, offset: int | None, wait: int = 25) -> list[dict]:
        return self.call(
            "getUpdates",
            {"offset": offset, "timeout": wait, "allowed_updates": ["message", "callback_query"]},
            http_timeout=wait + 10,
        )

    def send_message(self, chat_id, text: str, *, reply_markup: dict | None = None,
                     reply_to: int | None = None, html: bool = False) -> dict:
        return self.call("sendMessage", {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML" if html else None,
            "reply_markup": reply_markup,
            "reply_parameters": {"message_id": reply_to, "allow_sending_without_reply": True} if reply_to else None,
            "link_preview_options": {"is_disabled": True},
        })

    def send_photo(self, chat_id, photo_url: str, caption: str, *, html: bool = False) -> dict:
        return self.call("sendPhoto", {
            "chat_id": chat_id, "photo": photo_url, "caption": caption,
            "parse_mode": "HTML" if html else None,
        })

    def delete_message(self, chat_id, message_id: int) -> None:
        self.call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text or None})

    def clear_buttons(self, chat_id, message_id: int) -> None:
        self.call("editMessageReplyMarkup", {
            "chat_id": chat_id, "message_id": message_id, "reply_markup": {"inline_keyboard": []},
        })


def post_link(channel_id: str, message: dict) -> str:
    """Public link to a channel post, when the channel has a username."""
    username = message.get("chat", {}).get("username") or (channel_id[1:] if channel_id.startswith("@") else "")
    if username:
        return f"https://t.me/{username}/{message['message_id']}"
    return f"сообщение {message['message_id']} в канале {channel_id}"
