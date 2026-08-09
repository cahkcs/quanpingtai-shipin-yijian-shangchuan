"""Facebook 适配器（Graph API OAuth 路线）。

Facebook / Meta 与 YouTube 一样，cookie 路线走不通：
Graph API 需要 page access token（不是个人 cookie）。

流程：
1. OAuth 授权 → user access token
2. 用 user token 拿长期 page access token
3. 用 page token 通过 /<page-id>/videos 上传视频

需要的 scope：
  - pages_show_list
  - pages_manage_posts
  - pages_read_engagement
  - publish_video
  - business_management（Meta Business Suite 需要）
"""
from __future__ import annotations

import os
import logging
from datetime import datetime
from pathlib import Path

from ..core.base import PublishResult, LoginRequired
from ..core.content import Content
from ..core.http_base import HttpPlatform
from ..core.progress import get_default_ctx

log = logging.getLogger(__name__)


class Facebook(HttpPlatform):
    code = "facebook"
    name = "Facebook"
    default_mode = "http"
    supports_video = True
    supports_image = False

    http_base_url = "https://graph.facebook.com/v22.0"
    http_referer = "https://business.facebook.com/"
    needs_proxy = True

    async def verify_via_http(self) -> dict[str, Any]:
        """OAuth token 探测：调 /me 确认 page token 有效。"""
        from ..core.oauth import load_token
        import httpx

        tk = load_token("facebook")
        if not tk or not tk.get("access_token"):
            return {"ok": False, "message": "token 缺失，请重新授权", "account": None}
        try:
            async with httpx.AsyncClient(timeout=20) as c:
                r = await c.get(
                    "https://graph.facebook.com/v22.0/me",
                    params={"access_token": tk["access_token"]},
                )
                if not r.is_success:
                    return {"ok": False,
                            "message": f"Graph API HTTP {r.status_code}",
                            "account": None}
                acc = {"name": r.json().get("name", ""),
                       "id": r.json().get("id", "")}
                return {"ok": True, "message": "OAuth token 有效", "account": acc}
        except Exception as e:  # noqa: BLE001
            return {"ok": None, "message": f"探测异常：{type(e).__name__}", "account": None}

    async def login_via_http(self) -> bool:
        """OAuth 授权 → user token → 长期 page token → 保存到 oauth/facebook.json"""
        client_id = os.environ.get("FB_APP_ID")
        client_secret = os.environ.get("FB_APP_SECRET")
        if not client_id or not client_secret:
            print(
                f"[{self.name}] 需要环境变量 FB_APP_ID / FB_APP_SECRET。"
                f"在 https://developers.facebook.com/apps/ 创建应用。"
            )
            return False

        from ..core.oauth import OAuthConfig, run_auth_flow
        cfg = OAuthConfig(
            platform="facebook",
            client_id=client_id, client_secret=client_secret,
            auth_url="https://www.facebook.com/v22.0/dialog/oauth",
            token_url="https://graph.facebook.com/v22.0/oauth/access_token",
            scopes=(
                "pages_show_list",
                "pages_manage_posts",
                "pages_read_engagement",
                "publish_video",
                "business_management",
            ),
        )
        user_token = await run_auth_flow(cfg)
        if not user_token:
            return False

        # 把 user token 升级成长期 page token
        import httpx
        async with httpx.AsyncClient(timeout=30) as c:
            # 1) 列用户的 page
            r = await c.get(
                "https://graph.facebook.com/v22.0/me/accounts",
                params={"access_token": user_token["access_token"]},
            )
            if not r.is_success:
                print(f"[{self.name}] 列 page 失败：{r.text[:500]}")
                return False
            pages = r.json().get("data", [])
            if not pages:
                print(f"[{self.name}] 当前账号下没有任何 Page，无法发布视频。")
                return False

            # 2) 取第一个 page 的长期 token（默认；可让用户在配置文件指定）
            page = pages[0]
            page_id = page["id"]
            page_token = page["access_token"]

            # 3) 升级为长期 token（~60 天）
            r2 = await c.get(
                "https://graph.facebook.com/v22.0/oauth/access_token",
                params={
                    "grant_type": "fb_exchange_token",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "fb_exchange_token": page_token,
                },
            )
            if r2.is_success:
                page_token = r2.json().get("access_token", page_token)

        # 保存 page token
        from ..core.oauth import save_token
        save_token("facebook", {
            "access_token": page_token,
            "page_id": page_id,
            "page_name": page.get("name", ""),
            "saved_at": datetime.now().isoformat(),
        })
        print(f"[{self.name}] Page token 已保存（page_id={page_id}, name={page.get('name','')}）")
        return True

    async def is_logged_in_via_http(self) -> bool:
        from ..core.oauth import load_token
        tk = load_token("facebook")
        return tk is not None and tk.get("access_token")

    async def publish_video_via_http(self, c: Content, client, cookies: dict) -> PublishResult:
        """通过 Graph API /<page-id>/videos 上传视频。"""
        from ..core.oauth import load_token
        import httpx

        tk = load_token("facebook")
        if not tk or not tk.get("access_token"):
            raise LoginRequired(f"{self.name} token 失效，请重新登录")
        page_id = tk.get("page_id")
        page_token = tk.get("access_token")
        if not page_id:
            raise Exception("缺少 page_id，请重新登录")

        ctx = get_default_ctx()
        await ctx.emit(self.code, "submit_start",
                       f"开始上传到 Facebook Page {page_id}")

        proxy = client.proxy()
        file_size = c.video.stat().st_size

        # Facebook Graph API 视频：start-upload → transfer → finish
        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, read=600.0), proxy=proxy) as http:
            # 1) start
            r = await http.post(
                f"https://graph.facebook.com/v22.0/{page_id}/video_reels",
                params={
                    "access_token": page_token,
                    "upload_phase": "start",
                    "file_size": file_size,
                },
            )
            if not r.is_success:
                raise Exception(f"FB start 失败 {r.status_code}: {r.text[:500]}")
            data = r.json()
            upload_session_id = data.get("video_id") or data.get("upload_session_id")
            await ctx.emit(self.code, "upload_progress",
                           f"上传会话已建立 {str(upload_session_id)[:12]}…",
                           progress=0.0)

            # 2) transfer（分片）
            chunk_size = 10 * 1024 * 1024
            offset = 0
            with c.video.open("rb") as f:
                while offset < file_size:
                    f.seek(offset)
                    chunk = f.read(chunk_size)
                    r = await http.post(
                        f"https://graph.facebook.com/v22.0/{page_id}/video_reels",
                        params={
                            "access_token": page_token,
                            "upload_phase": "transfer",
                            "upload_session_id": upload_session_id,
                            "start_offset": offset,
                            "video_file_chunk": chunk,
                        },
                    )
                    if not r.is_success:
                        raise Exception(f"FB transfer 失败 {r.status_code}: {r.text[:500]}")
                    offset += len(chunk)
                    await ctx.emit(self.code, "upload_progress",
                                   f"已上传 {offset // 1024 // 1024} MB / {file_size // 1024 // 1024} MB",
                                   progress=offset / file_size)

            # 3) finish
            r = await http.post(
                f"https://graph.facebook.com/v22.0/{page_id}/video_reels",
                params={
                    "access_token": page_token,
                    "upload_phase": "finish",
                    "upload_session_id": upload_session_id,
                    "title": c.title[:100],
                    "description": c.description.strip() or c.title,
                },
            )
            if not r.is_success:
                raise Exception(f"FB finish 失败 {r.status_code}: {r.text[:500]}")
            data = r.json()
            video_id = data.get("video_id", "")
            url = f"https://facebook.com/{video_id}"

        await ctx.emit(self.code, "upload_done",
                       f"上传完成 video_id={video_id}",
                       progress=1.0, video_id=video_id, url=url)
        result = PublishResult(platform=self.name, ok=True)
        result.url = url
        result.extra = {"video_id": video_id}
        return result

    async def check_status_via_http(self, video_id: str, client, cookies: dict) -> dict:
        """查询视频的发布状态。"""
        from ..core.oauth import load_token
        import httpx

        tk = load_token("facebook")
        if not tk:
            return {"state": "unknown", "message": "token 失效", "url": None}
        proxy = client.proxy()
        async with httpx.AsyncClient(timeout=30, proxy=proxy) as http:
            r = await http.get(
                f"https://graph.facebook.com/v22.0/{video_id}",
                params={
                    "access_token": tk["access_token"],
                    "fields": "status,permalink_url",
                },
            )
            if not r.is_success:
                return {"state": "unknown", "message": f"HTTP {r.status_code}", "url": None}
            data = r.json()
            status = data.get("status", {})
            pub = status.get("video_status", "unknown")
            url = data.get("permalink_url")
            state = {
                "ready": "approved",
                "processing": "reviewing",
                "error": "rejected",
            }.get(pub, "unknown")
            return {"state": state, "message": f"video_status={pub}", "url": url}