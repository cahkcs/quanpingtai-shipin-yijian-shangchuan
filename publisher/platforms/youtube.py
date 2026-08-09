"""YouTube 适配器（OAuth 2.0 路线）。

YouTube / Google 不允许用 cookie 调 Data API，只能走 OAuth 2.0 标准流程。
本适配器使用 google-auth-oauthlib + google-api-python-client。

⚠️ 重要提醒（与旧 browser 路线一致）：
未通过 Google 合规审核的 API 项目上传的视频会被强制锁定为 private。
要公开发布，必须在 Google Cloud Console 提交 OAuth 审核（YouTube API
    /youtube.force-ssl scope 需要安全审核）。

登录命令：
    pub cookies login youtube
    → 弹出浏览器走 OAuth，需要 client_id / client_secret
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from ..core.base import PublishResult, LoginRequired
from ..core.content import Content
from ..core.http_base import HttpPlatform
from ..core.progress import get_default_ctx

log = logging.getLogger(__name__)


class YouTube(HttpPlatform):
    code = "youtube"
    name = "YouTube"
    default_mode = "http"
    supports_video = True
    supports_image = False

    http_base_url = "https://www.googleapis.com"
    http_referer = "https://studio.youtube.com/"
    needs_proxy = True

    # YouTube OAuth scope
    http_auth_cookie_names = ()  # OAuth 路线不用 cookie，靠 access_token

    async def verify_via_http(self) -> dict[str, Any]:
        """OAuth token 探测：调 channels.mine=true 确认 token 有效。"""
        from ..core.oauth import OAuthConfig, get_valid_access_token
        import httpx

        cfg = OAuthConfig(platform="youtube", client_id="", client_secret="",
                          auth_url="", token_url="")
        token = await get_valid_access_token(cfg)
        if not token:
            return {"ok": False, "message": "token 失效或缺失，请重新授权", "account": None}
        try:
            async with httpx.AsyncClient(timeout=20) as c:
                r = await c.get(
                    "https://www.googleapis.com/youtube/v3/channels",
                    params={"part": "snippet", "mine": "true"},
                    headers={"Authorization": f"Bearer {token}"},
                )
                if not r.is_success:
                    return {"ok": False,
                            "message": f"YouTube API HTTP {r.status_code}",
                            "account": None}
                items = r.json().get("items", [])
                if not items:
                    return {"ok": False, "message": "token 有效但未找到频道", "account": None}
                acc = {"name": items[0].get("snippet", {}).get("title", "")}
                return {"ok": True, "message": "OAuth token 有效", "account": acc}
        except Exception as e:  # noqa: BLE001
            return {"ok": None, "message": f"探测异常：{type(e).__name__}", "account": None}

    async def login_via_http(self) -> bool:
        """跑一次 OAuth 授权流。需要环境变量 YT_CLIENT_ID / YT_CLIENT_SECRET。"""
        import os
        client_id = os.environ.get("YT_CLIENT_ID")
        client_secret = os.environ.get("YT_CLIENT_SECRET")
        if not client_id or not client_secret:
            print(
                f"[{self.name}] 需要环境变量 YT_CLIENT_ID / YT_CLIENT_SECRET。"
                f"在 https://console.cloud.google.com/apis/credentials 创建 OAuth 客户端。"
            )
            return False
        from ..core.oauth import OAuthConfig, run_auth_flow
        cfg = OAuthConfig(
            platform="youtube",
            client_id=client_id, client_secret=client_secret,
            auth_url="https://accounts.google.com/o/oauth2/v2/auth",
            token_url="https://oauth2.googleapis.com/token",
            scopes=(
                "https://www.googleapis.com/auth/youtube.upload",
                "https://www.googleapis.com/auth/youtube.force-ssl",
            ),
        )
        token = await run_auth_flow(cfg)
        return token is not None

    async def is_logged_in_via_http(self) -> bool:
        from ..core.oauth import load_token
        return load_token("youtube") is not None

    async def publish_video_via_http(self, c: Content, client, cookies: dict) -> PublishResult:
        """通过 YouTube Data API v3 上传视频。

        接口：POST /upload/youtube/v3/videos?uploadType=resumable
        1. 创建 video resource（snippet / status）
        2. 上传分片（resumable upload）
        3. 返回 video_id
        """
        from ..core.uploader import UploadResult
        from ..core.oauth import OAuthConfig, get_valid_access_token
        import httpx

        cfg = OAuthConfig(
            platform="youtube", client_id="", client_secret="",
            auth_url="", token_url="",
        )
        token = await get_valid_access_token(cfg)
        if not token:
            raise LoginRequired(f"{self.name} token 失效，请重新运行 pub cookies login youtube")

        ctx = get_default_ctx()
        await ctx.emit(self.code, "submit_start", "准备上传到 YouTube")

        # 1) 创建 resumable upload session
        metadata = {
            "snippet": {
                "title": c.title[:100],
                "description": c.description.strip() or c.title,
                "tags": c.tags[:500] if c.tags else [],
                "categoryId": "22",   # People & Blogs（默认；用户可覆盖）
            },
            "status": {
                "privacyStatus": "public",  # 公开（如要 unlisted/private，修改这里）
                "selfDeclaredMadeForKids": False,
            },
        }

        proxy = client.proxy()
        async with httpx.AsyncClient(timeout=600, proxy=proxy) as http:
            init_url = "https://www.googleapis.com/upload/youtube/v3/videos" \
                       "?uploadType=resumable&part=snippet,status"
            r = await http.post(
                init_url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json; charset=utf-8",
                    "X-Upload-Content-Type": "video/mp4",
                    "X-Upload-Content-Length": str(c.video.stat().st_size),
                },
                json=metadata,
            )
            if r.status_code not in (200, 308):
                raise Exception(f"YouTube init 失败 {r.status_code}: {r.text[:500]}")
            upload_url = r.headers.get("Location")
            if not upload_url:
                raise Exception("YouTube init 未返回 upload_url")

            # 2) 分片上传（10MB/chunk）
            chunk_size = 10 * 1024 * 1024
            file_size = c.video.stat().st_size
            await ctx.emit(self.code, "upload_progress",
                           f"开始上传 {c.video.name}（{file_size // 1024 // 1024} MB）",
                           progress=0.0)

            uploaded = 0
            with c.video.open("rb") as f:
                while uploaded < file_size:
                    f.seek(uploaded)
                    chunk = f.read(chunk_size)
                    end = uploaded + len(chunk) - 1
                    r = await http.put(
                        upload_url,
                        headers={
                            "Authorization": f"Bearer {token}",
                            "Content-Range": f"bytes {uploaded}-{end}/{file_size}",
                        },
                        content=chunk,
                        timeout=600,
                    )
                    if r.status_code in (200, 201):
                        data = r.json()
                        video_id = data.get("id", "")
                        url = f"https://youtu.be/{video_id}"
                        await ctx.emit(self.code, "upload_done",
                                       f"上传完成 video_id={video_id}", progress=1.0,
                                       video_id=video_id, url=url)
                        result = PublishResult(platform=self.name, ok=True)
                        result.url = url
                        result.extra = {"video_id": video_id, "kind": "youtube#video"}
                        return result
                    elif r.status_code == 308:
                        # Resume incomplete：读 Range header
                        rng = r.headers.get("Range", "")
                        if rng.startswith("bytes=0-"):
                            uploaded = int(rng.split("-")[1]) + 1
                        else:
                            uploaded += len(chunk)
                        await ctx.emit(self.code, "upload_progress",
                                       f"已上传 {uploaded // 1024 // 1024} MB",
                                       progress=uploaded / file_size)
                    else:
                        raise Exception(f"YouTube upload chunk 失败 {r.status_code}: {r.text[:500]}")

        # 理论上循环里已经 return；这里兜底
        result = PublishResult(platform=self.name, ok=False)
        result.message = "上传未返回 video_id"
        return result

    async def check_status_via_http(self, video_id: str, client, cookies: dict) -> dict:
        """查询 YouTube 视频状态（隐私、审核中、版权等）。"""
        from ..core.oauth import OAuthConfig, get_valid_access_token
        import httpx

        cfg = OAuthConfig(platform="youtube", client_id="", client_secret="",
                          auth_url="", token_url="")
        token = await get_valid_access_token(cfg)
        if not token:
            return {"state": "unknown", "message": "token 失效", "url": None}

        proxy = client.proxy()
        async with httpx.AsyncClient(timeout=30, proxy=proxy) as http:
            r = await http.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={"part": "status,processingDetails", "id": video_id},
                headers={"Authorization": f"Bearer {token}"},
            )
            if not r.is_success:
                return {"state": "unknown", "message": f"HTTP {r.status_code}", "url": None}
            items = r.json().get("items", [])
            if not items:
                return {"state": "unknown", "message": "未找到视频", "url": None}
            item = items[0]
            upload_status = item.get("status", {}).get("uploadStatus", "")
            privacy = item.get("status", {}).get("privacyStatus", "")
            processing = item.get("processingDetails", {}).get("processingStatus", "")
            url = f"https://youtu.be/{video_id}"

            state = {
                "uploading": "pending",
                "uploaded": "reviewing",
                "processed": "approved",
                "failed": "rejected",
                "deleted": "rejected",
                "rejected": "rejected",
            }.get(upload_status, "unknown")
            msg = f"uploadStatus={upload_status}, privacy={privacy}, processing={processing}"
            return {"state": state, "message": msg, "url": url}