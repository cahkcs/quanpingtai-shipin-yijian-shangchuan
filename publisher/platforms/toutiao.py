"""今日头条 HTTP Cookie 路线适配器。

⚠️ 逆向要点：
  - 头条号创作中心 = 字节跳动 creator platform
  - 视频上传走西瓜视频（xigua）的接口
  - 关键 cookie：sessionid, sid_tt, uid_tt
  - 接口需要 msToken / X-Bogus / a-bogus 签名（字节系统一风控）

参考抓包流程同百家号：在 Chrome 开发者工具里抓头条号创作中心的
「上传视频」和「发布」请求。

⚠️ 如果 endpoint 抓包后变了，只需修改本文件底部的 endpoint 常量。
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from ..core.base import PublishResult
from ..core.content import Content
from ..core.http_base import HttpPlatform
from ..core.http import PublishHttpError
from ..core.progress import get_default_ctx

log = logging.getLogger(__name__)


# TODO: 根据实际抓包确认
UPLOAD_INIT_URL = "https://mp.toutiao.com/api/pc/media/video/upload_init/"  # 占位
PUBLISH_URL = "https://mp.toutiao.com/api/pc/media/publish/"               # 占位
STATUS_URL = "https://mp.toutiao.com/api/pc/media/article/status/"          # 占位


class Toutiao(HttpPlatform):
    code = "toutiao"
    name = "今日头条"
    default_mode = "http"
    supports_video = True
    supports_image = False

    http_base_url = "https://mp.toutiao.com"
    http_referer = "https://mp.toutiao.com/profile_v4/xigua/upload-video"
    # 探测：头条号未登录跳转 sso.toutiao.com / passport
    verify_page_url = "https://mp.toutiao.com/profile_v4/xigua/upload-video"
    verify_login_redirects = ("sso", "passport", "login", "signin")

    # 字节系登录态关键 cookie
    http_auth_cookie_names = ("sessionid", "sid_tt", "uid_tt")

    async def is_logged_in_via_http(self) -> bool:
        try:
            from ..core.http import HttpClient
            async with HttpClient(self.code, base_url=self.http_base_url) as client:
                cookies = client.require_cookies()
                # 头条号后台拉一下用户信息
                resp = await client.get(
                    "/api/pc/user/info",  # TODO 实际接口
                    cookies=cookies,
                )
                return resp.status_code == 200
        except Exception as e:  # noqa: BLE001
            log.debug("头条 cookie 校验失败：%s", e)
            return False

    async def publish_video_via_http(self, c: Content, client, cookies: dict) -> PublishResult:
        """完整流程：上传 → 提交。"""
        ctx = get_default_ctx()
        await ctx.emit(self.code, "submit_start",
                       f"开始发布 {c.title[:30]} 到今日头条")

        # ============ 阶段 1：上传 ============
        # TODO 真实 endpoint 待抓包；下面是通用占位
        file_size = c.video.stat().st_size
        await ctx.emit(self.code, "upload_start",
                       f"上传 {c.video.name}（{file_size // 1024 // 1024} MB）")

        # 头条号上传通常是单次 PUT + 进度回调，或 resumable upload
        # 实际抓包时记录完整请求 URL + 参数
        try:
            init_resp = await client.post_json(
                "/api/pc/media/video/upload_init/",   # TODO
                json_body={
                    "title": c.title[:30],
                    "size": file_size,
                    "format": "mp4",
                    # 头条号需要 a-bogus / msToken 等签名，按抓包结果补
                },
                cookies=cookies,
            )
        except PublishHttpError as e:
            raise PublishHttpError(
                f"头条 init 失败（endpoint 待抓包确认）：{e}",
                status=e.status,
            )

        upload_id = init_resp.get("upload_id")
        upload_url = init_resp.get("upload_url")
        if not upload_id or not upload_url:
            raise PublishHttpError(f"init 响应缺字段：{init_resp}")

        # 单 PUT 上传
        uploaded = 0
        chunk_size = 5 * 1024 * 1024
        with c.video.open("rb") as f:
            while uploaded < file_size:
                f.seek(uploaded)
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                r = await client.put(
                    upload_url,
                    content=chunk,
                    cookies=cookies,
                    headers={
                        "Content-Range": f"bytes {uploaded}-{uploaded + len(chunk) - 1}/{file_size}",
                    },
                )
                if not r.is_success:
                    raise PublishHttpError(f"上传分片失败：{r.status_code}")
                uploaded += len(chunk)
                await ctx.emit(self.code, "upload_progress",
                               f"已上传 {uploaded // 1024 // 1024} MB",
                               progress=uploaded / file_size)

        # finish
        finish_resp = await client.post_json(
            "/api/pc/media/video/upload_finish/",  # TODO
            json_body={"upload_id": upload_id, "size": file_size},
            cookies=cookies,
        )
        video_id = finish_resp.get("video_id") or finish_resp.get("id", "")

        await ctx.emit(self.code, "upload_done",
                       f"上传完成 video_id={video_id}",
                       progress=1.0, video_id=video_id)

        # ============ 阶段 2：提交文章 ============
        await ctx.emit(self.code, "submit_progress",
                       "开始提交头条号文章")

        # TODO 真实 payload 需抓包
        payload = {
            "video_id": video_id,
            "title": c.title[:30],
            "abstract": c.description.strip()[:200],
            "content": c.description.strip(),
            "tag": ",".join(c.tags[:10]) if c.tags else "",
            "category": "科技",  # 占位
            "original_flag": 1,  # 1=原创
            "publish_time": 0,   # 0=立即
        }
        if c.publish_at:
            payload["publish_time"] = int(c.publish_at.timestamp())

        resp = await client.post_json(
            "/api/pc/media/publish/",  # TODO
            json_body=payload,
            cookies=cookies,
        )
        article_id = resp.get("article_id") or resp.get("id", "")
        url = f"https://www.toutiao.com/w/{article_id}.html" if article_id else None

        result = PublishResult(platform=self.name, ok=True)
        result.stage = "submitted"
        result.message = f"已提交 article_id={article_id}"
        result.url = url
        result.extra = {"video_id": video_id, "article_id": article_id}
        return result

    async def check_status_via_http(self, video_id: str, client, cookies: dict) -> dict:
        """查询头条号文章状态。"""
        try:
            resp = await client.post_json(
                "/api/pc/media/article/status/",   # TODO
                json_body={"article_id": video_id},
                cookies=cookies,
            )
            status = resp.get("status", "unknown")
            url = resp.get("url")
            state_map = {
                "0": "pending", "1": "reviewing", "2": "approved", "3": "rejected",
                "review": "reviewing", "pass": "approved", "reject": "rejected",
            }
            return {"state": state_map.get(str(status), "unknown"),
                    "message": resp.get("message", f"status={status}"),
                    "url": url}
        except Exception as e:  # noqa: BLE001
            return {"state": "unknown", "message": f"查询失败：{e}", "url": None}