"""OAuth 2.0 流程（用于 YouTube / Facebook 这类只能用官方 API 的平台）。

这两个平台的 cookie 路线无法走通（Google / Meta 不允许用 cookie 调 API），
必须用官方 OAuth 2.0：
  - YouTube Data API v3：scope youtube.upload / youtube.force-ssl
  - Facebook Graph API：scope pages_manage_posts, pages_read_engagement,
    publish_video, etc.

本地流程（device flow 不适用，这俩都是 web flow）：
  1. 启动本地 HTTP server 监听回调端口
  2. 浏览器打开授权 URL（让用户授权）
  3. 回调接口拿到 code，换取 access_token + refresh_token
  4. refresh_token 长期保存到 data/oauth/<platform>.json
  5. 每次请求前用 refresh_token 换 access_token
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import webbrowser
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, parse_qs

import httpx

from .paths import OAUTH_DIR

log = logging.getLogger(__name__)


@dataclass
class OAuthConfig:
    platform: str
    client_id: str
    client_secret: str
    auth_url: str
    token_url: str
    redirect_uri: str = "http://127.0.0.1:8765/callback"
    scopes: tuple[str, ...] = ()

    def authorize_url(self, state: str) -> str:
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "state": state,
            "scope": " ".join(self.scopes),
            "access_type": "offline",   # 关键：要 refresh_token
            "prompt": "consent",        # 强制出确认页，确保拿到 refresh_token
        }
        return f"{self.auth_url}?{urlencode(params)}"


def token_path(platform: str) -> Path:
    p = OAUTH_DIR / f"{platform}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def load_token(platform: str) -> dict | None:
    p = token_path(platform)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def save_token(platform: str, token: dict) -> None:
    p = token_path(platform)
    token.setdefault("saved_at", datetime.now().isoformat())
    p.write_text(
        json.dumps(token, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


async def exchange_code(cfg: OAuthConfig, code: str) -> dict:
    """code → token."""
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(
            cfg.token_url,
            data={
                "client_id": cfg.client_id,
                "client_secret": cfg.client_secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": cfg.redirect_uri,
            },
            headers={"Accept": "application/json"},
        )
        r.raise_for_status()
        return r.json()


async def refresh(cfg: OAuthConfig, refresh_token: str) -> dict:
    """refresh_token → 新 access_token。"""
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(
            cfg.token_url,
            data={
                "client_id": cfg.client_id,
                "client_secret": cfg.client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            headers={"Accept": "application/json"},
        )
        r.raise_for_status()
        return r.json()


async def get_valid_access_token(cfg: OAuthConfig) -> str | None:
    """获取一个有效的 access_token；过期则自动 refresh。"""
    tk = load_token(cfg.platform)
    if tk is None:
        return None
    expires_at = tk.get("expires_at")
    access = tk.get("access_token")
    if expires_at and access:
        try:
            ea = datetime.fromisoformat(expires_at)
        except Exception:  # noqa: BLE001
            ea = None
        if ea is None or ea <= datetime.now(timezone.utc).astimezone().replace(tzinfo=None):
            # 过期 → refresh
            rt = tk.get("refresh_token")
            if not rt:
                return None
            try:
                new = await refresh(cfg, rt)
            except Exception as e:  # noqa: BLE001
                log.error("refresh_token 失败：%s", e)
                return None
            tk.update(new)
            tk["expires_at"] = datetime.now().isoformat()
            save_token(cfg.platform, tk)
            return tk.get("access_token")
    return access


# ---------------- 本地回调 HTTP server ----------------


class _CallbackHandler(BaseHTTPRequestHandler):
    """OAuth 回调处理器。"""

    def do_GET(self):  # noqa: N802
        from urllib.parse import urlparse
        parsed = urlparse(self.path)
        if parsed.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return
        qs = parse_qs(parsed.query)
        self.server.code = qs.get("code", [""])[0]   # type: ignore[attr-defined]
        self.server.state = qs.get("state", [""])[0]  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            "<h1>授权成功！</h1><p>可以关闭此窗口返回程序。</p>".encode("utf-8")
        )

    def log_message(self, format, *args):  # noqa: A002
        log.debug("OAuth callback: " + format, *args)


async def run_auth_flow(cfg: OAuthConfig) -> dict | None:
    """跑一次完整的 OAuth 授权流程，保存 token 后返回。

    1. 启动本地 8765 端口回调
    2. 打开浏览器到授权 URL
    3. 用户授权后回调拿到 code
    4. code 换 token（含 refresh_token）
    5. 保存
    """
    state = secrets.token_urlsafe(16)
    auth_url = cfg.authorize_url(state)

    # 端口固定 8765，redirect_uri 同步修改
    server = HTTPServer(("127.0.0.1", 8765), _CallbackHandler)
    server.code = ""   # type: ignore[attr-defined]
    server.state = ""  # type: ignore[attr-defined]

    import threading
    t = threading.Thread(target=server.handle_request, daemon=True)
    t.start()

    print(f"\n[{cfg.platform}] 请在浏览器中完成授权：\n  {auth_url}\n")
    webbrowser.open(auth_url)

    # 等回调（最多 5 分钟）
    for _ in range(300):
        import asyncio
        await asyncio.sleep(1)
        if getattr(server, "code", ""):
            break
    else:
        print("等待授权超时（5 分钟）。")
        return None

    if server.state != state:  # type: ignore[attr-defined]
        print("state 不匹配，可能被 CSRF 攻击；拒绝。")
        return None

    code = server.code  # type: ignore[attr-defined]
    token = await exchange_code(cfg, code)
    save_token(cfg.platform, token)
    print(f"[{cfg.platform}] 授权成功，token 已保存。")
    return token