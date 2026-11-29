"""Minimal Instagram Graph API client for a professional account.

Publishing needs a public image URL. Direct messages are not handled: the
Instagram Messaging API requires a separate Meta app review.
"""

from __future__ import annotations

import time

import requests


class InstagramError(RuntimeError):
    pass


class InstagramClient:
    def __init__(self, user_id: str, access_token: str, graph_version: str,
                 session: requests.Session | None = None):
        self.user_id = user_id
        self._token = access_token
        self._base = f"https://graph.facebook.com/{graph_version}/"
        self._http = session or requests.Session()
        self._username: str | None = None

    def _request(self, method: str, path: str, **params):
        params["access_token"] = self._token
        try:
            if method == "GET":
                resp = self._http.get(self._base + path, params=params, timeout=30)
            else:
                resp = self._http.post(self._base + path, data=params, timeout=30)
            body = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise InstagramError(f"{path}: request failed ({type(exc).__name__})") from None
        if "error" in body:
            raise InstagramError(f"{path}: {body['error'].get('message', 'unknown error')}")
        return body

    @property
    def username(self) -> str:
        if self._username is None:
            self._username = self._request("GET", self.user_id, fields="username")["username"]
        return self._username

    def publish_photo(self, image_url: str, caption: str, wait_seconds: int = 60) -> str:
        container = self._request("POST", f"{self.user_id}/media", image_url=image_url, caption=caption)["id"]
        deadline = time.time() + wait_seconds
        while True:
            status = self._request("GET", container, fields="status_code").get("status_code")
            if status == "FINISHED":
                break
            if status in ("ERROR", "EXPIRED") or time.time() > deadline:
                raise InstagramError(f"media container {container} status {status}")
            time.sleep(3)
        media_id = self._request("POST", f"{self.user_id}/media_publish", creation_id=container)["id"]
        return self._request("GET", media_id, fields="permalink").get("permalink", media_id)

    def recent_media(self, limit: int = 10) -> list[dict]:
        return self._request("GET", f"{self.user_id}/media", fields="id,caption", limit=limit).get("data", [])

    def comments(self, media_id: str) -> list[dict]:
        return self._request(
            "GET", f"{media_id}/comments", fields="id,text,username,timestamp"
        ).get("data", [])

    def reply(self, comment_id: str, text: str) -> None:
        self._request("POST", f"{comment_id}/replies", message=text)

    def hide(self, comment_id: str) -> None:
        self._request("POST", comment_id, hide="true")
