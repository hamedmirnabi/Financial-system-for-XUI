from __future__ import annotations

import asyncio
import copy
import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import Settings, get_settings

BYTES_PER_GB = 1024 * 1024 * 1024
_ALNUM_LOWER = "abcdefghijklmnopqrstuvwxyz0123456789"


def _rand_alnum(length: int = 16) -> str:
    import secrets

    return "".join(secrets.choice(_ALNUM_LOWER) for _ in range(length))


def _build_default_credentials(
    *,
    email: str,
    client_uuid: str = "",
    password: str = "",
    sub_id: str = "",
    hysteria_auth: str = "",
) -> tuple[str, str, str, str]:
    """Return (uuid, password, subId, hysteria_auth), auto-filling any empty field.

    subId includes the sanitized username (e.g. `tpkorzs0Lucifer319`).
    """
    import uuid as uuid_lib

    gen_uuid = client_uuid.strip() or str(uuid_lib.uuid4())
    gen_password = password.strip() or _rand_alnum(16)
    gen_hysteria = hysteria_auth.strip() or _rand_alnum(16)
    safe_email = "".join(ch for ch in (email or "").strip() if ch.isalnum() or ch in ("_", "-"))[:32]
    gen_sub = sub_id.strip() or f"{_rand_alnum(8)}{safe_email}"
    return gen_uuid, gen_password, gen_sub, gen_hysteria


@dataclass
class RemoteClient:
    client_uuid: str
    inbound_id: int
    inbound_remark: str
    email: str
    expiry_time_ms: int
    total_bytes: int
    used_bytes: int
    up_bytes: int
    down_bytes: int
    enable: bool
    comment: str = ""
    native_group: str = ""
    raw_client: dict[str, Any] = field(default_factory=dict)


class XUIClientError(RuntimeError):
    """Raised when communicating with the 3x-ui panel fails."""


class BaseXUIClient:
    async def test_connection(self) -> dict[str, Any]:
        raise NotImplementedError

    async def list_inbounds(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def list_clients(self) -> list[RemoteClient]:
        raise NotImplementedError

    async def create_client(
        self,
        *,
        email: str,
        inbound_ids: list[int],
        expiry_time_ms: int,
        total_bytes: int,
        limit_ip: int = 0,
        hwid_limit: int = 0,
        reset_days: int = 0,
        group: str = "",
        comment: str = "",
        tg_id: str = "",
        enable: bool = True,
        client_uuid: str = "",
        password: str = "",
        sub_id: str = "",
        hysteria_auth: str = "",
    ) -> tuple[list[RemoteClient], str]:
        raise NotImplementedError

    async def get_client_sub_id(self, email: str) -> str:
        raise NotImplementedError

    async def get_subscription_base_url(self) -> str:
        raise NotImplementedError

    async def renew_client(
        self,
        inbound_id: int,
        client_uuid: str,
        email: str,
        new_expiry_ms: int,
        new_total_bytes: int,
        reset_traffic: bool = True,
        enable: bool = True,
        raw_client: dict[str, Any] | None = None,
    ) -> RemoteClient:
        raise NotImplementedError

    async def renew_user(
        self,
        *,
        email: str,
        targets: list[tuple[int, str, dict[str, Any]]],
        new_expiry_ms: int,
        new_total_bytes: int,
        reset_traffic: bool = True,
        enable: bool = True,
    ) -> list[RemoteClient]:
        results: list[RemoteClient] = []
        for inbound_id, client_uuid, raw_client in targets:
            updated = await self.renew_client(
                inbound_id=inbound_id,
                client_uuid=client_uuid,
                email=email,
                new_expiry_ms=new_expiry_ms,
                new_total_bytes=new_total_bytes,
                reset_traffic=reset_traffic,
                enable=enable,
                raw_client=raw_client,
            )
            results.append(updated)
        return results

    async def set_client_enable(
        self,
        *,
        email: str,
        targets: list[tuple[int, str, dict[str, Any]]],
        enable: bool,
    ) -> None:
        raise NotImplementedError

    async def get_client_ips(self, email: str) -> list[str]:
        return []

    async def get_server_status(self) -> dict[str, Any]:
        return {"online": False, "cpu_percent": 0.0, "mem_percent": 0.0}

    async def get_online_clients_count(self) -> int:
        return 0

    async def revoke_client_uuid(
        self,
        *,
        email: str,
        targets: list[tuple[int, str, dict[str, Any]]],
    ) -> dict[str, str]:
        raise NotImplementedError


class XUIClient(BaseXUIClient):
    """Async REST client for MHSanaei/3x-ui (v2.x & v3.x).

    Supports:
    - Bearer token auth (`Authorization: Bearer <token>`)
    - Cookie + CSRF fallback (`POST /login` + `GET /csrf-token`)
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.base_url = self.settings.xui_base_url.rstrip("/")
        self._cookies: httpx.Cookies = httpx.Cookies()
        self._csrf_token: str | None = None

    def _build_client(self) -> httpx.AsyncClient:
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.settings.xui_api_token:
            headers["Authorization"] = f"Bearer {self.settings.xui_api_token}"
        return httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            cookies=self._cookies,
            verify=self.settings.xui_verify_ssl,
            timeout=self.settings.xui_timeout_seconds,
            follow_redirects=True,
        )

    async def _ensure_auth(self, client: httpx.AsyncClient) -> None:
        if self.settings.xui_api_token:
            return
        if self._cookies:
            return
        if not self.settings.xui_username or not self.settings.xui_password:
            raise XUIClientError(
                "نه XUI_API_TOKEN و نه XUI_USERNAME/XUI_PASSWORD تنظیم نشده است."
            )

        # Try fetching CSRF token (required in 3x-ui v3.x cookie sessions)
        headers: dict[str, str] = {}
        try:
            csrf_resp = await client.get("/csrf-token")
            if csrf_resp.status_code == 200:
                data = csrf_resp.json()
                token = data.get("obj") or data.get("csrf_token") or data.get("token")
                if isinstance(token, str) and token:
                    self._csrf_token = token
                    headers["x-csrf-token"] = token
        except Exception:
            pass

        resp = await client.post(
            "/login",
            data={
                "username": self.settings.xui_username,
                "password": self.settings.xui_password,
            },
            headers=headers,
        )
        if resp.status_code != 200:
            raise XUIClientError(f"ورود به 3x-ui ناموفق بود (HTTP {resp.status_code}).")
        body = resp.json()
        if not body.get("success", False):
            raise XUIClientError(f"خطای ورود به 3x-ui: {body.get('msg', 'نامشخص')}")
        self._cookies = client.cookies

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        retry_auth: bool = True,
    ) -> dict[str, Any]:
        async with self._build_client() as client:
            await self._ensure_auth(client)
            headers: dict[str, str] = {}
            if not self.settings.xui_api_token and self._csrf_token and method.upper() != "GET":
                headers["x-csrf-token"] = self._csrf_token

            try:
                resp = await client.request(method, path, json=json_body, headers=headers)
            except httpx.HTTPError as exc:
                raise XUIClientError(f"خطا در اتصال به 3x-ui ({self.base_url}): {exc}") from exc

            if resp.status_code in (401, 403) and not self.settings.xui_api_token and retry_auth:
                self._cookies = httpx.Cookies()
                self._csrf_token = None
                return await self._request(method, path, json_body=json_body, retry_auth=False)

            if resp.status_code >= 400:
                raise XUIClientError(f"پاسخ خطا از 3x-ui ({path}): HTTP {resp.status_code} - {resp.text[:250]}")

            try:
                data = resp.json()
            except ValueError as exc:
                raise XUIClientError(f"پاسخ نامعتبر JSON از 3x-ui ({path}).") from exc

            if isinstance(data, dict) and data.get("success") is False:
                raise XUIClientError(f"عملیات 3x-ui ناموفق بود ({path}): {data.get('msg', 'خطای نامشخص')}")
            return data

    async def list_inbounds(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/panel/api/inbounds/list")
        inbounds = data.get("obj") or []
        return [
            {
                "id": int(inb.get("id", 0)),
                "remark": str(inb.get("remark") or f"Inbound-{inb.get('id', 0)}"),
                "protocol": str(inb.get("protocol") or ""),
                "port": int(inb.get("port", 0) or 0),
                "enable": bool(inb.get("enable", True)),
            }
            for inb in inbounds
        ]

    async def get_subscription_base_url(self) -> str:
        if self.settings.xui_sub_base_url:
            return self.settings.xui_sub_base_url.rstrip("/") + "/"
        try:
            data = await self._request("GET", "/panel/api/setting/defaultSettings")
            obj = data.get("obj")
            if isinstance(obj, dict):
                sub_uri = str(obj.get("subURI") or "").strip()
                if sub_uri:
                    return sub_uri.rstrip("/") + "/"
        except XUIClientError:
            pass
        return ""

    async def get_client_sub_id(self, email: str) -> str:
        from urllib.parse import quote

        encoded = quote(email, safe="")
        try:
            data = await self._request("GET", f"/panel/api/clients/get/{encoded}")
            obj = data.get("obj")
            if isinstance(obj, dict):
                sid = str(obj.get("subId") or obj.get("sub_id") or "").strip()
                if sid:
                    return sid
        except XUIClientError:
            pass
        return ""

    async def create_client(
        self,
        *,
        email: str,
        inbound_ids: list[int],
        expiry_time_ms: int,
        total_bytes: int,
        limit_ip: int = 0,
        hwid_limit: int = 0,
        reset_days: int = 0,
        group: str = "",
        comment: str = "",
        tg_id: str = "",
        enable: bool = True,
        client_uuid: str = "",
        password: str = "",
        sub_id: str = "",
        hysteria_auth: str = "",
    ) -> tuple[list[RemoteClient], str]:
        from urllib.parse import quote

        gen_uuid, gen_password, gen_sub, gen_hysteria = _build_default_credentials(
            email=email,
            client_uuid=client_uuid,
            password=password,
            sub_id=sub_id,
            hysteria_auth=hysteria_auth,
        )

        client_obj: dict[str, Any] = {
            "email": email.strip(),
            "id": gen_uuid,
            "password": gen_password,
            "subId": gen_sub,
            "auth": gen_hysteria,
            "totalGB": int(total_bytes),
            "expiryTime": int(expiry_time_ms),
            "limitIp": int(limit_ip),
            "reset": int(reset_days),
            "enable": bool(enable),
            "comment": comment or "",
            "group": group or "",
            "tgId": int(tg_id) if str(tg_id).strip().isdigit() else (str(tg_id).strip() or 0),
        }
        if hwid_limit:
            client_obj["hwidLimit"] = int(hwid_limit)

        payload: dict[str, Any] = {
            "client": client_obj,
            "inboundIds": [int(i) for i in inbound_ids],
        }

        await self._request("POST", "/panel/api/clients/add", json_body=payload)

        # Read back full created record to get server-generated UUID & subId
        created_sub_id = gen_sub
        encoded = quote(email.strip(), safe="")
        try:
            get_resp = await self._request("GET", f"/panel/api/clients/get/{encoded}")
            obj = get_resp.get("obj")
            if isinstance(obj, dict):
                created_sub_id = str(obj.get("subId") or obj.get("sub_id") or created_sub_id).strip()
        except XUIClientError:
            pass

        # Fetch fresh inbound snapshots for this email so local snapshots stay 100% synced
        all_live = await self.list_clients()
        created_rows = [c for c in all_live if c.email.strip().lower() == email.strip().lower()]
        if not created_sub_id and created_rows:
            created_sub_id = str(created_rows[0].raw_client.get("subId") or "").strip()
        return created_rows, created_sub_id

    async def test_connection(self) -> dict[str, Any]:
        clients = await self.list_clients()
        return {
            "ok": True,
            "mode": "bearer_token" if self.settings.xui_api_token else "cookie_login",
            "base_url": self.base_url,
            "clients_count": len(clients),
        }

    async def _fetch_native_groups(self) -> dict[str, str]:
        """Fetch native client groups from 3x-ui v3.x `/panel/api/clients/list`.

        Gracefully returns an empty dict on older 3x-ui v2.x panels that do not expose this endpoint.
        """
        group_map: dict[str, str] = {}
        try:
            data = await self._request("GET", "/panel/api/clients/list")
        except XUIClientError:
            return group_map

        obj = data.get("obj")
        items = obj if isinstance(obj, list) else (obj.get("items") or obj.get("clients") or [] if isinstance(obj, dict) else [])
        for item in items:
            if not isinstance(item, dict):
                continue
            em = str(item.get("email") or "").strip().lower()
            grp = str(
                item.get("group")
                or item.get("groupName")
                or item.get("group_name")
                or ""
            ).strip()
            if em and grp:
                group_map[em] = grp
        return group_map

    async def list_clients(self) -> list[RemoteClient]:
        data = await self._request("GET", "/panel/api/inbounds/list")
        native_groups = await self._fetch_native_groups()
        inbounds = data.get("obj") or []
        results: list[RemoteClient] = []

        for inbound in inbounds:
            inbound_id = int(inbound.get("id", 0))
            remark = str(inbound.get("remark") or f"Inbound-{inbound_id}")

            # Build clientStats map by email
            stats_by_email: dict[str, dict[str, Any]] = {}
            for stat in inbound.get("clientStats") or []:
                em = str(stat.get("email") or "").strip()
                if em:
                    stats_by_email[em] = stat

            raw_settings = inbound.get("settings") or "{}"
            if isinstance(raw_settings, str):
                try:
                    settings_obj = json.loads(raw_settings)
                except ValueError:
                    settings_obj = {}
            elif isinstance(raw_settings, dict):
                settings_obj = raw_settings
            else:
                settings_obj = {}

            for c in settings_obj.get("clients") or []:
                email = str(c.get("email") or "").strip()
                # VLESS/VMess use "id", Trojan/Shadowsocks use "password"
                client_uuid = str(c.get("id") or c.get("password") or email).strip()
                if not client_uuid or not email:
                    continue

                stat = stats_by_email.get(email, {})
                up = int(stat.get("up", 0) or 0)
                down = int(stat.get("down", 0) or 0)
                total_bytes = int(c.get("totalGB", stat.get("total", 0)) or 0)
                expiry_ms = int(c.get("expiryTime", stat.get("expiryTime", 0)) or 0)
                enable = bool(c.get("enable", stat.get("enable", True)))
                comment = str(c.get("comment") or "")
                native_group = str(
                    native_groups.get(email.lower())
                    or c.get("group")
                    or c.get("groupName")
                    or c.get("group_name")
                    or stat.get("group")
                    or stat.get("groupName")
                    or ""
                ).strip()

                results.append(
                    RemoteClient(
                        client_uuid=client_uuid,
                        inbound_id=inbound_id,
                        inbound_remark=remark,
                        email=email,
                        expiry_time_ms=expiry_ms,
                        total_bytes=total_bytes,
                        used_bytes=up + down,
                        up_bytes=up,
                        down_bytes=down,
                        enable=enable,
                        comment=comment,
                        native_group=native_group,
                        raw_client=c,
                    )
                )
        return results

    @staticmethod
    def _v3_record_matches(
        record: dict[str, Any],
        new_expiry_ms: int,
        new_total_bytes: int,
        enable: bool,
    ) -> bool:
        inner = record.get("client") if isinstance(record.get("client"), dict) else record
        try:
            raw_exp = inner.get("expiryTime", inner.get("expiry_time", -1))
            raw_total = inner.get("totalGB", inner.get("total", -1))
            got_exp = int(raw_exp if raw_exp is not None else -1)
            got_total = int(raw_total if raw_total is not None else -1)
            got_enable = bool(inner.get("enable", False))
        except (TypeError, ValueError):
            return False
        # Allow 60s tolerance on expiryTime in case server normalizes/truncates timestamps
        exp_ok = abs(got_exp - int(new_expiry_ms)) <= 60_000
        total_ok = got_total == int(new_total_bytes)
        enable_ok = got_enable == bool(enable)
        return exp_ok and total_ok and enable_ok

    async def _v3_update_and_verify(
        self,
        email: str,
        new_expiry_ms: int,
        new_total_bytes: int,
        reset_traffic: bool = True,
        enable: bool = True,
    ) -> dict[str, Any] | None:
        """Update a client ONCE via 3x-ui v3.x unified client API.

        Returns the updated client dict on success, or None if the server is legacy v2.x
        (HTTP 404 on `/panel/api/clients/get/:email`). If POST /update times out under peak
        DB load, verifies via GET before retrying once so we never falsely fail or duplicate.
        """
        from urllib.parse import quote

        encoded_email = quote(email, safe="")
        try:
            get_resp = await self._request("GET", f"/panel/api/clients/get/{encoded_email}")
            obj = get_resp.get("obj")
            if not isinstance(obj, dict):
                return None
            v3_record = copy.deepcopy(obj)
        except XUIClientError as exc:
            if "HTTP 404" in str(exc):
                return None
            raise

        # Reset traffic FIRST before update so 3x-ui's quota sweep cannot see
        # (up + down >= totalGB) and immediately disable a renewed depleted client.
        if reset_traffic:
            try:
                await self._request("POST", f"/panel/api/clients/resetTraffic/{encoded_email}")
            except XUIClientError as exc:
                if "HTTP 404" in str(exc):
                    return None
                raise

        v3_record["expiryTime"] = int(new_expiry_ms)
        v3_record["totalGB"] = int(new_total_bytes)
        v3_record["enable"] = bool(enable)

        last_err: Exception | None = None
        for attempt in range(2):
            update_ok = False
            try:
                await self._request("POST", f"/panel/api/clients/update/{encoded_email}", json_body=v3_record)
                update_ok = True
            except XUIClientError as exc:
                if "HTTP 404" in str(exc):
                    return None
                last_err = exc
                # Under peak PostgreSQL lock contention in 3x-ui, the write may have
                # succeeded even if the HTTP response timed out — verify via GET below.

            if update_ok:
                # 3x-ui explicitly returned HTTP 200 with success != false.
                # Best-effort read-back to refresh local metadata, never fail on schema diffs.
                try:
                    verify_resp = await self._request("GET", f"/panel/api/clients/get/{encoded_email}")
                    verified = verify_resp.get("obj")
                    if isinstance(verified, dict):
                        verified["expiryTime"] = int(new_expiry_ms)
                        verified["totalGB"] = int(new_total_bytes)
                        verified["enable"] = bool(enable)
                        return verified
                except XUIClientError:
                    pass
                return v3_record

            # Update threw an error/timeout -> check if 3x-ui actually persisted it anyway
            try:
                verify_resp = await self._request("GET", f"/panel/api/clients/get/{encoded_email}")
                verified = verify_resp.get("obj")
                if isinstance(verified, dict) and self._v3_record_matches(
                    verified, new_expiry_ms, new_total_bytes, enable
                ):
                    return verified
                if isinstance(verified, dict):
                    v3_record = copy.deepcopy(verified)
                    v3_record["expiryTime"] = int(new_expiry_ms)
                    v3_record["totalGB"] = int(new_total_bytes)
                    v3_record["enable"] = bool(enable)
            except XUIClientError as verify_exc:
                last_err = verify_exc

            if attempt == 0:
                await asyncio.sleep(0.6)

        detail = f" ({last_err})" if last_err else ""
        raise XUIClientError(
            f"تغییرات کاربر {email} روی سرور 3x-ui تأیید نشد؛ لطفاً دوباره تلاش کنید.{detail}"
        )

    async def renew_user(
        self,
        *,
        email: str,
        targets: list[tuple[int, str, dict[str, Any]]],
        new_expiry_ms: int,
        new_total_bytes: int,
        reset_traffic: bool = True,
        enable: bool = True,
    ) -> list[RemoteClient]:
        verified = await self._v3_update_and_verify(
            email=email,
            new_expiry_ms=new_expiry_ms,
            new_total_bytes=new_total_bytes,
            reset_traffic=reset_traffic,
            enable=enable,
        )
        if verified is not None:
            up_val = 0 if reset_traffic else int(verified.get("up", 0) or 0)
            down_val = 0 if reset_traffic else int(verified.get("down", 0) or 0)
            return [
                RemoteClient(
                    client_uuid=client_uuid,
                    inbound_id=inbound_id,
                    inbound_remark=f"Inbound-{inbound_id}",
                    email=email,
                    expiry_time_ms=int(verified.get("expiryTime", new_expiry_ms) or 0),
                    total_bytes=int(verified.get("totalGB", new_total_bytes) or 0),
                    used_bytes=0 if reset_traffic else (up_val + down_val),
                    up_bytes=up_val,
                    down_bytes=down_val,
                    enable=bool(verified.get("enable", enable)),
                    comment=str(verified.get("comment") or ""),
                    native_group=str(verified.get("group") or verified.get("groupName") or ""),
                    raw_client=verified,
                )
                for inbound_id, client_uuid, _raw in targets
            ]

        # Legacy 3x-ui v2.x fallback: update each inbound individually
        return await super().renew_user(
            email=email,
            targets=targets,
            new_expiry_ms=new_expiry_ms,
            new_total_bytes=new_total_bytes,
            reset_traffic=reset_traffic,
            enable=enable,
        )

    async def set_client_enable(
        self,
        *,
        email: str,
        targets: list[tuple[int, str, dict[str, Any]]],
        enable: bool,
    ) -> None:
        from urllib.parse import quote

        encoded_email = quote(email, safe="")
        try:
            get_resp = await self._request("GET", f"/panel/api/clients/get/{encoded_email}")
            obj = get_resp.get("obj")
            if isinstance(obj, dict):
                v3_record = copy.deepcopy(obj)
                v3_record["enable"] = bool(enable)
                await self._request("POST", f"/panel/api/clients/update/{encoded_email}", json_body=v3_record)
                return
        except XUIClientError as exc:
            if "HTTP 404" not in str(exc):
                raise

        # Legacy 3x-ui v2.x fallback
        live_clients = await self.list_clients()
        for inbound_id, client_uuid, raw_client in targets:
            target = next(
                (c for c in live_clients if c.inbound_id == inbound_id and c.client_uuid == client_uuid),
                None,
            )
            base_client = copy.deepcopy(target.raw_client if target else (raw_client or {}))
            if not base_client:
                base_client = {"id": client_uuid, "email": email}
            base_client["enable"] = bool(enable)
            payload = {
                "id": int(inbound_id),
                "settings": json.dumps({"clients": [base_client]}, ensure_ascii=False),
            }
            await self._request("POST", f"/panel/api/inbounds/updateClient/{client_uuid}", json_body=payload)

    async def renew_client(
        self,
        inbound_id: int,
        client_uuid: str,
        email: str,
        new_expiry_ms: int,
        new_total_bytes: int,
        reset_traffic: bool = True,
        enable: bool = True,
        raw_client: dict[str, Any] | None = None,
    ) -> RemoteClient:
        from urllib.parse import quote

        encoded_email = quote(email, safe="")

        # 1. Try modern MHSanaei/3x-ui v3.x API first
        verified = await self._v3_update_and_verify(
            email=email,
            new_expiry_ms=new_expiry_ms,
            new_total_bytes=new_total_bytes,
            reset_traffic=reset_traffic,
            enable=enable,
        )
        if verified is not None:
            up_val = 0 if reset_traffic else int(verified.get("up", 0) or 0)
            down_val = 0 if reset_traffic else int(verified.get("down", 0) or 0)
            return RemoteClient(
                client_uuid=client_uuid,
                inbound_id=inbound_id,
                inbound_remark=f"Inbound-{inbound_id}",
                email=email,
                expiry_time_ms=int(verified.get("expiryTime", new_expiry_ms) or 0),
                total_bytes=int(verified.get("totalGB", new_total_bytes) or 0),
                used_bytes=0 if reset_traffic else (up_val + down_val),
                up_bytes=up_val,
                down_bytes=down_val,
                enable=bool(verified.get("enable", enable)),
                comment=str(verified.get("comment") or ""),
                native_group=str(verified.get("group") or verified.get("groupName") or ""),
                raw_client=verified,
            )

        # 2. Fallback to legacy 3x-ui v2.x API (/panel/api/inbounds/updateClient/:clientId)
        live_clients = await self.list_clients()
        target = next(
            (c for c in live_clients if c.inbound_id == inbound_id and c.client_uuid == client_uuid),
            None,
        )
        base_client = copy.deepcopy(target.raw_client if target else (raw_client or {}))
        if not base_client:
            base_client = {"id": client_uuid, "email": email}

        base_client["expiryTime"] = int(new_expiry_ms)
        base_client["totalGB"] = int(new_total_bytes)
        base_client["enable"] = bool(enable)

        payload = {
            "id": int(inbound_id),
            "settings": json.dumps({"clients": [base_client]}, ensure_ascii=False),
        }
        await self._request("POST", f"/panel/api/inbounds/updateClient/{client_uuid}", json_body=payload)

        if reset_traffic:
            await self._request("POST", f"/panel/api/inbounds/{inbound_id}/resetClientTraffic/{encoded_email}")

        return RemoteClient(
            client_uuid=client_uuid,
            inbound_id=inbound_id,
            inbound_remark=target.inbound_remark if target else f"Inbound-{inbound_id}",
            email=email,
            expiry_time_ms=int(new_expiry_ms),
            total_bytes=int(new_total_bytes),
            used_bytes=0 if reset_traffic else (target.used_bytes if target else 0),
            up_bytes=0 if reset_traffic else (target.up_bytes if target else 0),
            down_bytes=0 if reset_traffic else (target.down_bytes if target else 0),
            enable=bool(enable),
            comment=str(base_client.get("comment") or ""),
            raw_client=base_client,
        )

    async def get_client_ips(self, email: str) -> list[str]:
        from urllib.parse import quote

        encoded = quote(email, safe="")
        try:
            data = await self._request("POST", f"/panel/api/inbounds/clientIps/{encoded}")
            obj = data.get("obj")
            if isinstance(obj, list):
                return [str(x).strip() for x in obj if str(x).strip()]
            if isinstance(obj, str) and obj.strip() and obj.strip().lower() != "no ip record":
                return [line.strip() for line in obj.splitlines() if line.strip()]
        except Exception:
            pass
        return []

    @staticmethod
    def parse_server_status_obj(obj: dict[str, Any], *, latency_ms: float = 0.0) -> dict[str, Any]:
        """Parse MHSanaei/3x-ui v2.x & v3.x `/panel/api/server/status` payload into normalized telemetry."""
        cpu = float(obj.get("cpu") or 0.0)
        cpu_cores = int(obj.get("cpuCores") or obj.get("cpuCount") or 1)
        cpu_speed_mhz = float(obj.get("cpuSpeedMhz") or 0.0)

        loads_raw = obj.get("loads") or []
        load_1 = float(loads_raw[0]) if len(loads_raw) > 0 else 0.0
        load_5 = float(loads_raw[1]) if len(loads_raw) > 1 else 0.0
        load_15 = float(loads_raw[2]) if len(loads_raw) > 2 else 0.0

        def _usage_triple(node: Any) -> tuple[float, int, int]:
            d = node if isinstance(node, dict) else {}
            cur = int(d.get("current") or 0)
            tot = int(d.get("total") or 0)
            pct = round((cur / tot) * 100.0, 1) if tot > 0 else 0.0
            return pct, cur, tot

        mem_pct, mem_used, mem_total = _usage_triple(obj.get("mem"))
        swap_pct, swap_used, swap_total = _usage_triple(obj.get("swap"))
        disk_pct, disk_used, disk_total = _usage_triple(obj.get("disk"))

        net_io = obj.get("netIO") if isinstance(obj.get("netIO"), dict) else {}
        net_traffic = obj.get("netTraffic") if isinstance(obj.get("netTraffic"), dict) else {}
        xray = obj.get("xray") if isinstance(obj.get("xray"), dict) else {}
        pub_ip = obj.get("publicIP") if isinstance(obj.get("publicIP"), dict) else {}
        app_stats = obj.get("appStats") if isinstance(obj.get("appStats"), dict) else {}

        return {
            "online": True,
            "cpu_percent": round(max(0.0, min(cpu, 100.0)), 1),
            "cpu_cores": max(cpu_cores, 1),
            "cpu_speed_mhz": round(cpu_speed_mhz, 1),
            "load_1": round(load_1, 2),
            "load_5": round(load_5, 2),
            "load_15": round(load_15, 2),
            "mem_percent": mem_pct,
            "mem_used_bytes": mem_used,
            "mem_total_bytes": mem_total,
            "swap_percent": swap_pct,
            "swap_used_bytes": swap_used,
            "swap_total_bytes": swap_total,
            "disk_percent": disk_pct,
            "disk_used_bytes": disk_used,
            "disk_total_bytes": disk_total,
            "net_up_bps": max(int(net_io.get("up") or 0), 0),
            "net_down_bps": max(int(net_io.get("down") or 0), 0),
            "net_sent_bytes": max(int(net_traffic.get("sent") or 0), 0),
            "net_recv_bytes": max(int(net_traffic.get("recv") or 0), 0),
            "tcp_count": max(int(obj.get("tcpCount") or 0), 0),
            "udp_count": max(int(obj.get("udpCount") or 0), 0),
            "xray_state": str(xray.get("state") or "unknown").strip().lower(),
            "xray_version": str(xray.get("version") or "").strip(),
            "xray_error": str(xray.get("errorMsg") or "").strip(),
            "uptime_seconds": max(int(obj.get("uptime") or 0), 0),
            "app_threads": max(int(app_stats.get("threads") or 0), 0),
            "app_mem_bytes": max(int(app_stats.get("mem") or 0), 0),
            "public_ipv4": str(pub_ip.get("ipv4") or "").strip(),
            "public_ipv6": str(pub_ip.get("ipv6") or "").strip(),
            "api_latency_ms": round(latency_ms, 1),
            "error_message": "",
        }

    async def get_server_status(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            data = await self._request("GET", "/panel/api/server/status")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            obj = data.get("obj") or {}
            if not isinstance(obj, dict):
                obj = {}
            return self.parse_server_status_obj(obj, latency_ms=elapsed_ms)
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "online": False,
                "cpu_percent": 0.0,
                "cpu_cores": 1,
                "cpu_speed_mhz": 0.0,
                "load_1": 0.0,
                "load_5": 0.0,
                "load_15": 0.0,
                "mem_percent": 0.0,
                "mem_used_bytes": 0,
                "mem_total_bytes": 0,
                "swap_percent": 0.0,
                "swap_used_bytes": 0,
                "swap_total_bytes": 0,
                "disk_percent": 0.0,
                "disk_used_bytes": 0,
                "disk_total_bytes": 0,
                "net_up_bps": 0,
                "net_down_bps": 0,
                "net_sent_bytes": 0,
                "net_recv_bytes": 0,
                "tcp_count": 0,
                "udp_count": 0,
                "xray_state": "offline",
                "xray_version": "",
                "xray_error": "",
                "uptime_seconds": 0,
                "app_threads": 0,
                "app_mem_bytes": 0,
                "public_ipv4": "",
                "public_ipv6": "",
                "api_latency_ms": round(elapsed_ms, 1),
                "error_message": str(exc)[:300],
            }

    async def get_online_clients_count(self) -> int:
        for path in ("/panel/api/inbounds/onlines", "/panel/api/clients/onlines"):
            try:
                data = await self._request("POST", path)
                obj = data.get("obj")
                if isinstance(obj, list):
                    return len(obj)
                if isinstance(obj, dict):
                    return len(obj.get("items") or obj.get("emails") or [])
            except Exception:
                continue
        return 0

    async def revoke_client_uuid(
        self,
        *,
        email: str,
        targets: list[tuple[int, str, dict[str, Any]]],
    ) -> dict[str, str]:
        import secrets
        import uuid as uuid_lib
        from urllib.parse import quote

        new_uuid = str(uuid_lib.uuid4())
        new_sub_id = secrets.token_hex(8)
        encoded_email = quote(email, safe="")

        # Try 3x-ui v3.x unified update first
        try:
            await self._request(
                "POST",
                f"/panel/api/clients/update/{encoded_email}",
                json_body={"uuid": new_uuid, "subId": new_sub_id},
            )
            return {"uuid": new_uuid, "sub_id": new_sub_id}
        except XUIClientError:
            pass

        # Fallback: update each inbound client record
        for inbound_id, old_uuid, raw_client in targets:
            base = copy.deepcopy(raw_client or {})
            base["id"] = new_uuid
            base["email"] = email
            base["subId"] = new_sub_id
            payload = {
                "id": inbound_id,
                "settings": json.dumps({"clients": [base]}, ensure_ascii=False),
            }
            await self._request("POST", f"/panel/api/inbounds/updateClient/{old_uuid}", json_body=payload)
        return {"uuid": new_uuid, "sub_id": new_sub_id}


class MockXUIClient(BaseXUIClient):
    """In-memory mock 3x-ui panel for local testing, demos, and automated tests."""

    def __init__(self, initial_clients: list[RemoteClient] | None = None) -> None:
        now_ms = int(time.time() * 1000)
        day_ms = 86_400_000
        self._clients: list[RemoteClient] = (
            copy.deepcopy(initial_clients)
            if initial_clients is not None
            else [
                RemoteClient(
                    client_uuid="11111111-1111-1111-1111-111111111111",
                    inbound_id=1,
                    inbound_remark="VLESS-Reality-443",
                    email="Storyo_ali",
                    expiry_time_ms=now_ms + 3 * day_ms,
                    total_bytes=50 * BYTES_PER_GB,
                    used_bytes=38 * BYTES_PER_GB,
                    up_bytes=6 * BYTES_PER_GB,
                    down_bytes=32 * BYTES_PER_GB,
                    enable=True,
                    comment="مشتری ثابت",
                    raw_client={"id": "11111111-1111-1111-1111-111111111111", "email": "Storyo_ali", "flow": "xtls-rprx-vision", "enable": True},
                ),
                RemoteClient(
                    client_uuid="22222222-2222-2222-2222-222222222222",
                    inbound_id=1,
                    inbound_remark="VLESS-Reality-443",
                    email="Storyo_sara",
                    expiry_time_ms=now_ms + 18 * day_ms,
                    total_bytes=100 * BYTES_PER_GB,
                    used_bytes=22 * BYTES_PER_GB,
                    up_bytes=4 * BYTES_PER_GB,
                    down_bytes=18 * BYTES_PER_GB,
                    enable=True,
                    raw_client={"id": "22222222-2222-2222-2222-222222222222", "email": "Storyo_sara", "enable": True},
                ),
                RemoteClient(
                    client_uuid="33333333-3333-3333-3333-333333333333",
                    inbound_id=1,
                    inbound_remark="VLESS-Reality-443",
                    email="Lucifer_reza",
                    expiry_time_ms=now_ms + 5 * day_ms,
                    total_bytes=30 * BYTES_PER_GB,
                    used_bytes=25 * BYTES_PER_GB,
                    up_bytes=3 * BYTES_PER_GB,
                    down_bytes=22 * BYTES_PER_GB,
                    enable=True,
                    raw_client={"id": "33333333-3333-3333-3333-333333333333", "email": "Lucifer_reza", "enable": True},
                ),
                RemoteClient(
                    client_uuid="44444444-4444-4444-4444-444444444444",
                    inbound_id=2,
                    inbound_remark="Trojan-WS",
                    email="AI_dev01",
                    expiry_time_ms=now_ms + 25 * day_ms,
                    total_bytes=0,
                    used_bytes=45 * BYTES_PER_GB,
                    up_bytes=5 * BYTES_PER_GB,
                    down_bytes=40 * BYTES_PER_GB,
                    enable=True,
                    raw_client={"id": "44444444-4444-4444-4444-444444444444", "email": "AI_dev01", "enable": True},
                ),
                RemoteClient(
                    client_uuid="55555555-5555-5555-5555-555555555555",
                    inbound_id=1,
                    inbound_remark="VLESS-Reality-443",
                    email="Free_test1",
                    expiry_time_ms=now_ms + 2 * day_ms,
                    total_bytes=5 * BYTES_PER_GB,
                    used_bytes=1 * BYTES_PER_GB,
                    up_bytes=0,
                    down_bytes=1 * BYTES_PER_GB,
                    enable=True,
                    raw_client={"id": "55555555-5555-5555-5555-555555555555", "email": "Free_test1", "enable": True},
                ),
            ]
        )

    async def test_connection(self) -> dict[str, Any]:
        return {
            "ok": True,
            "mode": "mock",
            "base_url": "mock://3x-ui",
            "clients_count": len(self._clients),
        }

    async def list_inbounds(self) -> list[dict[str, Any]]:
        return [
            {"id": 1, "remark": "VLESS-Reality-443", "protocol": "vless", "port": 443, "enable": True},
            {"id": 2, "remark": "Trojan-WS", "protocol": "trojan", "port": 8443, "enable": True},
        ]

    async def get_subscription_base_url(self) -> str:
        return "https://mock-sub.example.com:2096/sub/"

    async def get_client_sub_id(self, email: str) -> str:
        for c in self._clients:
            if c.email.strip().lower() == email.strip().lower():
                return str(c.raw_client.get("subId") or f"sub_{c.email}")
        return ""

    async def create_client(
        self,
        *,
        email: str,
        inbound_ids: list[int],
        expiry_time_ms: int,
        total_bytes: int,
        limit_ip: int = 0,
        hwid_limit: int = 0,
        reset_days: int = 0,
        group: str = "",
        comment: str = "",
        tg_id: str = "",
        enable: bool = True,
        client_uuid: str = "",
        password: str = "",
        sub_id: str = "",
        hysteria_auth: str = "",
    ) -> tuple[list[RemoteClient], str]:
        import secrets
        import uuid as uuid_lib

        if any(c.email.strip().lower() == email.strip().lower() for c in self._clients):
            raise XUIClientError(f"کاربر با ایمیل {email} از قبل وجود دارد.")

        gen_uuid, gen_password, gen_sub, gen_hysteria = _build_default_credentials(
            email=email,
            client_uuid=client_uuid,
            password=password,
            sub_id=sub_id,
            hysteria_auth=hysteria_auth,
        )
        inbounds_map = {1: "VLESS-Reality-443", 2: "Trojan-WS"}
        created: list[RemoteClient] = []
        for inb_id in inbound_ids:
            rc = RemoteClient(
                client_uuid=gen_uuid,
                inbound_id=int(inb_id),
                inbound_remark=inbounds_map.get(int(inb_id), f"Inbound-{inb_id}"),
                email=email.strip(),
                expiry_time_ms=int(expiry_time_ms),
                total_bytes=int(total_bytes),
                used_bytes=0,
                up_bytes=0,
                down_bytes=0,
                enable=bool(enable),
                comment=comment or "",
                native_group=group or "",
                raw_client={
                    "id": gen_uuid,
                    "email": email.strip(),
                    "password": gen_password,
                    "subId": gen_sub,
                    "auth": gen_hysteria,
                    "group": group or "",
                    "enable": bool(enable),
                    "limitIp": int(limit_ip),
                    "expiryTime": int(expiry_time_ms),
                    "totalGB": int(total_bytes),
                },
            )
            self._clients.append(rc)
            created.append(copy.deepcopy(rc))
        return created, gen_sub

    async def list_clients(self) -> list[RemoteClient]:
        return copy.deepcopy(self._clients)

    async def renew_client(
        self,
        inbound_id: int,
        client_uuid: str,
        email: str,
        new_expiry_ms: int,
        new_total_bytes: int,
        reset_traffic: bool = True,
        enable: bool = True,
        raw_client: dict[str, Any] | None = None,
    ) -> RemoteClient:
        for client in self._clients:
            if client.inbound_id == inbound_id and client.client_uuid == client_uuid:
                client.expiry_time_ms = int(new_expiry_ms)
                client.total_bytes = int(new_total_bytes)
                client.enable = bool(enable)
                if reset_traffic:
                    client.used_bytes = 0
                    client.up_bytes = 0
                    client.down_bytes = 0
                client.raw_client["expiryTime"] = int(new_expiry_ms)
                client.raw_client["totalGB"] = int(new_total_bytes)
                client.raw_client["enable"] = bool(enable)
                return copy.deepcopy(client)
        raise XUIClientError(f"کاربر {email} در حالت Mock یافت نشد.")

    async def set_client_enable(
        self,
        *,
        email: str,
        targets: list[tuple[int, str, dict[str, Any]]],
        enable: bool,
    ) -> None:
        norm = email.strip().lower()
        for client in self._clients:
            if client.email.strip().lower() == norm:
                client.enable = bool(enable)
                client.raw_client["enable"] = bool(enable)

    async def get_client_ips(self, email: str) -> list[str]:
        norm = email.strip().lower()
        for client in self._clients:
            if client.email.strip().lower() == norm:
                ips = client.raw_client.get("_mock_ips")
                if isinstance(ips, list):
                    return list(ips)
                return ["185.10.20.30"]
        return []

    async def get_server_status(self) -> dict[str, Any]:
        import math

        t = time.time()
        wave = (math.sin(t / 45.0) + 1.0) * 0.5  # smooth 0..1 wave
        cpu = round(24.0 + wave * 28.5, 1)
        mem_total = 8 * BYTES_PER_GB
        mem_used = int(mem_total * (0.44 + wave * 0.14))
        swap_total = 2 * BYTES_PER_GB
        swap_used = int(swap_total * 0.12)
        disk_total = 80 * BYTES_PER_GB
        disk_used = int(disk_total * 0.37)
        return {
            "online": True,
            "cpu_percent": cpu,
            "cpu_cores": 4,
            "cpu_speed_mhz": 2800.0,
            "load_1": round(0.75 + wave * 1.15, 2),
            "load_5": round(0.92 + wave * 0.72, 2),
            "load_15": round(0.88 + wave * 0.41, 2),
            "mem_percent": round((mem_used / mem_total) * 100.0, 1),
            "mem_used_bytes": mem_used,
            "mem_total_bytes": mem_total,
            "swap_percent": 12.0,
            "swap_used_bytes": swap_used,
            "swap_total_bytes": swap_total,
            "disk_percent": 37.0,
            "disk_used_bytes": disk_used,
            "disk_total_bytes": disk_total,
            "net_up_bps": int((8.5 + wave * 14.2) * 1024 * 1024),
            "net_down_bps": int((18.0 + wave * 26.5) * 1024 * 1024),
            "net_sent_bytes": 1480 * BYTES_PER_GB,
            "net_recv_bytes": 2340 * BYTES_PER_GB,
            "tcp_count": int(420 + wave * 260),
            "udp_count": int(145 + wave * 110),
            "xray_state": "running",
            "xray_version": "25.3.6",
            "xray_error": "",
            "uptime_seconds": 14 * 86400 + 6 * 3600 + 42 * 60,
            "app_threads": 28,
            "app_mem_bytes": 96 * 1024 * 1024,
            "public_ipv4": "91.107.247.150",
            "public_ipv6": "2a01:4f8:c012::1",
            "api_latency_ms": round(38.0 + wave * 24.0, 1),
            "error_message": "",
        }

    async def get_online_clients_count(self) -> int:
        return len([c for c in self._clients if c.enable])

    async def revoke_client_uuid(
        self,
        *,
        email: str,
        targets: list[tuple[int, str, dict[str, Any]]],
    ) -> dict[str, str]:
        import secrets
        import uuid as uuid_lib

        new_uuid = str(uuid_lib.uuid4())
        new_sub_id = secrets.token_hex(8)
        norm = email.strip().lower()
        found = False
        for client in self._clients:
            if client.email.strip().lower() == norm:
                client.client_uuid = new_uuid
                client.raw_client["id"] = new_uuid
                client.raw_client["subId"] = new_sub_id
                found = True
        if not found:
            raise XUIClientError(f"کاربر {email} در حالت Mock یافت نشد.")
        return {"uuid": new_uuid, "sub_id": new_sub_id}


_mock_singleton: MockXUIClient | None = None


def get_xui_client(settings: Settings | None = None) -> BaseXUIClient:
    global _mock_singleton
    cfg = settings or get_settings()
    if cfg.xui_mock_mode:
        if _mock_singleton is None:
            _mock_singleton = MockXUIClient()
        return _mock_singleton
    return XUIClient(cfg)
