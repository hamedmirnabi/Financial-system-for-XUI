from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx

from app.services.notification_service import normalize_proxy_url

logger = logging.getLogger("xui_billing.bot.api")


class TelegramBotAPI:
    """Async Telegram Bot API wrapper with HTTP/SOCKS5 proxy auto-fallback."""

    def __init__(self, bot_token: str, proxy_url: str = "") -> None:
        self.bot_token = (bot_token or "").strip()
        self.raw_proxy_url = (proxy_url or "").strip()
        self._working_proxy: str | None = None
        self._proxy_resolved = False

    def _candidate_proxies(self) -> list[str | None]:
        norm = normalize_proxy_url(self.raw_proxy_url)
        if not norm:
            return [None]
        if self._proxy_resolved:
            return [self._working_proxy]
        cands: list[str | None] = [norm]
        if norm.startswith("http://"):
            cands.append("socks5://" + norm[len("http://"):])
        elif norm.startswith("socks5://"):
            cands.append("http://" + norm[len("socks5://"):])
        return cands

    async def _call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        *,
        files: dict[str, Any] | None = None,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        if not self.bot_token:
            return {"ok": False, "description": "Missing bot token"}
        url = f"https://api.telegram.org/bot{self.bot_token}/{method}"
        last_err = ""
        for pxy in self._candidate_proxies():
            try:
                kwargs: dict[str, Any] = {"timeout": timeout}
                if pxy:
                    kwargs["proxy"] = pxy
                async with httpx.AsyncClient(**kwargs) as client:
                    if files:
                        resp = await client.post(url, data=payload or {}, files=files)
                    else:
                        resp = await client.post(url, json=payload or {})
                data = resp.json()
                self._working_proxy = pxy
                self._proxy_resolved = True
                if not data.get("ok"):
                    logger.warning("Telegram %s error: %s", method, data.get("description"))
                return data
            except Exception as exc:
                last_err = str(exc)
                self._proxy_resolved = False
                logger.warning("Telegram %s transport error (proxy=%s): %s", method, bool(pxy), exc)
        return {"ok": False, "description": last_err}

    async def delete_webhook(self, drop_pending_updates: bool = False) -> dict[str, Any]:
        return await self._call(
            "deleteWebhook",
            {"drop_pending_updates": drop_pending_updates},
            timeout=15.0,
        )

    async def set_chat_menu_button(self, web_app_url: str, text: str = "🛍 فروشگاه") -> dict[str, Any]:
        url = (web_app_url or "").strip()
        if not url.startswith("https://"):
            return {"ok": False, "description": "Mini App URL must use HTTPS"}
        return await self._call(
            "setChatMenuButton",
            {
                "menu_button": {
                    "type": "web_app",
                    "text": text,
                    "web_app": {"url": url},
                }
            },
            timeout=15.0,
        )

    async def get_updates(self, offset: int = 0, timeout: int = 25) -> list[dict[str, Any]]:
        res = await self._call(
            "getUpdates",
            {"offset": offset, "timeout": timeout, "allowed_updates": ["message", "callback_query"]},
            timeout=float(timeout + 10),
        )
        if res.get("ok") and isinstance(res.get("result"), list):
            return res["result"]
        if not res.get("ok"):
            logger.warning("Telegram getUpdates failed: %s", res.get("description") or res)
        return []

    async def send_message(
        self,
        chat_id: str | int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "chat_id": str(chat_id),
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            body["reply_markup"] = reply_markup
        return await self._call("sendMessage", body)

    async def edit_message_text(
        self,
        chat_id: str | int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "chat_id": str(chat_id),
            "message_id": int(message_id),
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            body["reply_markup"] = reply_markup
        return await self._call("editMessageText", body)

    async def send_photo(
        self,
        chat_id: str | int,
        photo: str,
        caption: str = "",
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "chat_id": str(chat_id),
            "photo": photo,
            "caption": caption,
            "parse_mode": parse_mode,
        }
        if reply_markup is not None:
            body["reply_markup"] = reply_markup
        return await self._call("sendPhoto", body)

    async def send_photo_bytes(
        self,
        chat_id: str | int,
        photo_bytes: bytes,
        filename: str = "qrcode.png",
        caption: str = "",
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
    ) -> dict[str, Any]:
        import json as _json

        form: dict[str, Any] = {
            "chat_id": str(chat_id),
            "caption": caption,
            "parse_mode": parse_mode,
        }
        if reply_markup is not None:
            form["reply_markup"] = _json.dumps(reply_markup, ensure_ascii=False)
        return await self._call(
            "sendPhoto",
            form,
            files={"photo": (filename, photo_bytes, "image/png")},
            timeout=30.0,
        )

    async def send_document(
        self,
        chat_id: str | int,
        file_path: Path,
        caption: str = "",
    ) -> dict[str, Any]:
        with open(file_path, "rb") as fh:
            return await self._call(
                "sendDocument",
                {"chat_id": str(chat_id), "caption": caption},
                files={"document": (file_path.name, fh, "application/gzip")},
                timeout=60.0,
            )

    async def answer_callback_query(
        self,
        callback_query_id: str,
        text: str = "",
        show_alert: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            body["text"] = text[:190]
            body["show_alert"] = show_alert
        return await self._call("answerCallbackQuery", body)

    async def get_chat_member(self, channel: str, user_id: str | int) -> dict[str, Any]:
        return await self._call("getChatMember", {"chat_id": channel, "user_id": int(user_id)})

    async def download_file_bytes(self, file_id: str) -> bytes:
        meta = await self._call("getFile", {"file_id": file_id})
        if not meta.get("ok"):
            raise RuntimeError(f"خطا در دریافت مسیر فایل از تلگرام: {meta.get('description', 'نامشخص')}")
        file_path = str((meta.get("result") or {}).get("file_path") or "").strip()
        if not file_path:
            raise RuntimeError("مسیر فایل از تلگرام دریافت نشد.")
        url = f"https://api.telegram.org/file/bot{self.bot_token}/{file_path}"
        last_err = ""
        for pxy in self._candidate_proxies():
            try:
                kwargs: dict[str, Any] = {"timeout": 60.0}
                if pxy:
                    kwargs["proxy"] = pxy
                async with httpx.AsyncClient(**kwargs) as client:
                    resp = await client.get(url)
                if resp.status_code == 200:
                    self._working_proxy = pxy
                    self._proxy_resolved = True
                    return resp.content
                last_err = f"HTTP {resp.status_code}"
            except Exception as exc:
                last_err = str(exc)
                self._proxy_resolved = False
        raise RuntimeError(f"دانلود فایل از تلگرام ناموفق بود: {last_err}")

