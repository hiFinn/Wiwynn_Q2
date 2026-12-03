"""Session-scoped HTTP client. Credentials are never cached across users."""
from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import requests


API_BASE_URL = os.getenv("API_BASE_URL", "http://localhost:8000").rstrip("/")
API_URL = f"{API_BASE_URL}/api/v1"


class ApiError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def websocket_url() -> str:
    parts = urlsplit(API_BASE_URL)
    return urlunsplit(("wss" if parts.scheme == "https" else "ws", parts.netloc, parts.path.rstrip("/") + "/api/v1/ws", "", ""))


class ApiClient:
    def __init__(self, token: str = ""):
        self.token = token

    def request(self, method: str, path: str, *, binary: bool = False, **kwargs: Any) -> Any:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            response = requests.request(method, API_URL + path, headers=headers, timeout=(5, 35), **kwargs)
        except requests.RequestException as exc:
            raise ApiError("無法連線至後端服務，請稍後重試。") from exc
        if not response.ok:
            try:
                body = response.json()
                detail = body.get("detail", body.get("message", "請求失敗"))
                if isinstance(detail, list):
                    detail = "；".join(
                        f"{'.'.join(str(part) for part in item.get('loc', []))}: {item.get('msg', '格式錯誤')}"
                        if isinstance(item, dict) else str(item)
                        for item in detail
                    )
                elif isinstance(detail, dict):
                    detail = detail.get("message", str(detail))
                message = str(detail)
            except (ValueError, AttributeError):
                message = "後端服務暫時無法處理此請求。"
            raise ApiError(message, response.status_code)
        if binary:
            return response.content
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise ApiError("後端回傳的資料格式無法讀取，請檢查服務位址或稍後重試。") from exc

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self.request("POST", path, **kwargs)

    def patch(self, path: str, **kwargs: Any) -> Any:
        return self.request("PATCH", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> Any:
        return self.request("DELETE", path, **kwargs)
