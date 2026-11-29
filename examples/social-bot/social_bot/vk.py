"""Minimal VK API client for a community (https://dev.vk.com/ru/method)."""

from __future__ import annotations

import random

import requests

API = "https://api.vk.com/method/"


class VKError(RuntimeError):
    pass


class VKClient:
    def __init__(self, token: str, group_id: int, api_version: str, session: requests.Session | None = None):
        self._token = token
        self.group_id = group_id
        self._v = api_version
        self._http = session or requests.Session()

    @property
    def owner_id(self) -> int:
        return -self.group_id

    def call(self, method: str, **params):
        data = {k: v for k, v in params.items() if v is not None}
        data.update(access_token=self._token, v=self._v)
        try:
            body = self._http.post(API + method, data=data, timeout=30).json()
        except (requests.RequestException, ValueError) as exc:
            raise VKError(f"{method}: request failed ({type(exc).__name__})") from None
        if "error" in body:
            err = body["error"]
            raise VKError(f"{method}: [{err.get('error_code')}] {err.get('error_msg')}")
        return body["response"]

    # --- publishing ---------------------------------------------------------

    def upload_wall_photo(self, image_url: str) -> str:
        """Download a public image and attach it to the community wall album."""
        try:
            image = requests.get(image_url, timeout=60)
            image.raise_for_status()
        except requests.RequestException as exc:
            raise VKError(f"cannot download image: {type(exc).__name__}") from None
        server = self.call("photos.getWallUploadServer", group_id=self.group_id)
        try:
            uploaded = self._http.post(
                server["upload_url"], files={"photo": ("image.jpg", image.content)}, timeout=60
            ).json()
        except (requests.RequestException, ValueError) as exc:
            raise VKError(f"photo upload failed ({type(exc).__name__})") from None
        saved = self.call(
            "photos.saveWallPhoto", group_id=self.group_id,
            photo=uploaded["photo"], server=uploaded["server"], hash=uploaded["hash"],
        )[0]
        return f"photo{saved['owner_id']}_{saved['id']}"

    def wall_post(self, message: str, image_url: str = "") -> str:
        attachments = self.upload_wall_photo(image_url) if image_url else None
        result = self.call(
            "wall.post", owner_id=self.owner_id, from_group=1, message=message, attachments=attachments
        )
        return f"https://vk.com/wall{self.owner_id}_{result['post_id']}"

    def get_post_text(self, post_id: int) -> str:
        items = self.call("wall.getById", posts=f"{self.owner_id}_{post_id}")
        # Newer API versions wrap the list in {"items": [...]}.
        items = items.get("items", []) if isinstance(items, dict) else items
        return items[0].get("text", "") if items else ""

    # --- replies and moderation --------------------------------------------

    def send_message(self, peer_id: int, text: str) -> None:
        self.call("messages.send", peer_id=peer_id, message=text, random_id=random.randint(1, 2**31 - 1))

    def reply_comment(self, post_id: int, comment_id: int, text: str) -> None:
        self.call(
            "wall.createComment", owner_id=self.owner_id, post_id=post_id,
            from_group=self.group_id, message=text, reply_to_comment=comment_id,
        )

    def delete_comment(self, comment_id: int) -> None:
        self.call("wall.deleteComment", owner_id=self.owner_id, comment_id=comment_id)

    # --- Bots Long Poll -----------------------------------------------------

    def long_poll(self):
        """Yield events forever. Enable Long Poll API for the community first."""
        server = self.call("groups.getLongPollServer", group_id=self.group_id)
        ts = server["ts"]
        while True:
            try:
                body = self._http.get(
                    server["server"], params={"act": "a_check", "key": server["key"], "ts": ts, "wait": 25},
                    timeout=40,
                ).json()
            except (requests.RequestException, ValueError):
                continue
            failed = body.get("failed")
            if failed == 1:
                ts = body["ts"]
                continue
            if failed in (2, 3):
                server = self.call("groups.getLongPollServer", group_id=self.group_id)
                ts = server["ts"]
                continue
            ts = body.get("ts", ts)
            yield from body.get("updates", [])
