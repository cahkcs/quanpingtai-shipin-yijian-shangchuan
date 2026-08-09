"""百家号（HTTP Cookie 路线）。

⚠️ 重要：逆向要点
  - 百度账号登录态靠 BDUSS + STOKEN + BAIDUID 三个 cookie
  - 百家号创作中心是 https://baijiahao.baidu.com
  - 视频上传走的是百度统一的文件服务 bfs 后端（bos.baidu.com）
  - 完整 endpoint 需要实际抓包确认，本文件标注了 TODO

参考抓包流程：
  1. Chrome → 开发者工具 → Network → 勾选 Preserve log
  2. 在百家号后台手动上传一个视频并发布
  3. 过滤出 mp4 上传请求 + /article/v2 接口
  4. 按本文件标注的字段填

⚠️ 如果 endpoint 抓包后变了，只需修改本文件底部 BFS_UPLOAD_URL /
ARTICLE_PUBLISH_URL 常量即可。
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime
from pathlib import Path

import httpx

from ..core.base import PublishResult, LoginRequired
from ..core.content import Content
from ..core.http_base import HttpPlatform
from ..core.http import PublishHttpError
from ..core.progress import get_default_ctx

log = logging.getLogger(__name__)


# TODO: 根据实际抓包确认以下 endpoint
BFS_UPLOAD_URL = "https://bos.baidu.com/v3/file/upload"  # 占位，需要替换
ARTICLE_PUBLISH_URL = (
    "https://baijiahao.baidu.com/pc/article/v2/publish"   # 占位，需要替换
)
ARTICLE_STATUS_URL = "https://baijiahao.baidu.com/pc/article/v2/manage"  # 占位


class Baijiahao(HttpPlatform):
    code = "baijiahao"
    name = "百家号"
    default_mode = "http"
    supports_video = True
    supports_image = False

    http_base_url = "https://baijiahao.baidu.com"
    http_referer = "https://baijiahao.baidu.com/builder/rc/edit?type=videoV2"
    # 探测：百家号未登录跳转 passport.baidu.com
    verify_page_url = "https://baijiahao.baidu.com/builder/rc/home"
    verify_login_redirects = ("passport.baidu", "login.baidu", "sso")

    # 百度登录态关键 cookie
    http_auth_cookie_names = ("BDUSS", "STOKEN")

    async def is_logged_in_via_http(self) -> bool:
        """调用一个轻量接口验证 cookie 有效。"""
        try:
            from ..core.http import HttpClient
            async with HttpClient(self.code, base_url=self.http_base_url) as client:
                cookies = client.require_cookies()
                # 拉一下用户信息接口（具体 path 需抓包确认；这里用一个常见的）
                resp = await client.get(
                    "/builder/rc/api/user/info",  # TODO 实际接口
                    cookies=cookies,
                )
                return resp.status_code == 200
        except Exception as e:  # noqa: BLE001
            log.debug("百家号 cookie 校验失败：%s", e)
            return False

    async def publish_video_via_http(self, c: Content, client, cookies: dict) -> PublishResult:
        """完整流程：上传 → 提交 → 等待审核。"""
        ctx = get_default_ctx()
        await ctx.emit(self.code, "submit_start",
                       f"开始发布 {c.title[:30]} 到百家号")

        # ============ 阶段 1：上传视频 ============
        video_id = await self._upload_video(c, client, cookies)

        # ============ 阶段 2：提交文章 ============
        await ctx.emit(self.code, "submit_progress",
                       f"视频已上传 video_id={video_id}，开始提交文章")
        result = await self._publish_article(c, video_id, client, cookies)
        result.extra["video_id"] = video_id
        return result

    async def _upload_video(self, c: Content, client: "HttpClient",
                            cookies: dict) -> str:
        """百度统一文件服务 (BFS) 上传视频。

        实际 endpoint 和签名需要抓包确认，本实现给出一段通用模板。
        抓包时找以下请求：
          1. POST bfs/.../preupload  → 拿到 upload_id / slice_size
          2. POST bfs/.../upload?part=N → 分片
          3. POST bfs/.../finish  → 返回 video_id

        替代方案：如果你的 BFS endpoint 抓包后是另一种结构，按抓包结果替换。
        """
        file_path = c.video
        file_size = file_path.stat().st_size
        ctx = get_default_ctx()
        await ctx.emit(self.code, "upload_start",
                       f"上传 {file_path.name}（{file_size // 1024 // 1024} MB）")

        # TODO: 真实 endpoint 待抓包；下面是占位逻辑
        # 实际 endpoint 大概率形如：
        #   POST https://baijiahao.baidu.com/api/content_video/upload_init
        #   POST https://upload.baidu.com/bfs/.../upload?part=N&upload_id=...
        #   POST https://baijiahao.baidu.com/api/content_video/upload_finish

        # 这里给出一个**完整可读但需要替换 endpoint** 的占位实现
        try:
            # 1) init
            init_resp = await client.post_json(
                "/api/content_video/upload_init",   # TODO 真实路径
                json_body={
                    "title": c.title[:30],
                    "size": file_size,
                    "ext": "mp4",
                    "type": "video",
                },
                cookies=cookies,
            )
            upload_id = init_resp.get("upload_id")
            chunk_size = init_resp.get("chunk_size", 5 * 1024 * 1024)
            upload_url = init_resp.get("upload_url")
            if not upload_id or not upload_url:
                raise PublishHttpError(f"init 响应缺字段：{init_resp}")
        except PublishHttpError as e:
            raise PublishHttpError(
                f"百家号 init 失败（很可能 endpoint 待抓包确认）：{e}\n"
                f"  请参考 platforms/baijiahao.py 顶部的 TODO 注释。",
                status=e.status,
            )

        # 2) 分片上传
        sha1 = hashlib.sha1()
        uploaded = 0
        idx = 0
        chunk_size = chunk_size or 5 * 1024 * 1024
        with file_path.open("rb") as f:
            while uploaded < file_size:
                f.seek(uploaded)
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                sha1.update(chunk)
                # PUT 单片到 init 返回的 upload_url
                r = await client.put(
                    f"{upload_url}&part={idx}",
                    content=chunk,
                    cookies=cookies,
                    headers={
                        "Content-Range": f"bytes {uploaded}-{uploaded + len(chunk) - 1}/{file_size}",
                    },
                )
                if not r.is_success:
                    raise PublishHttpError(
                        f"分片 {idx} 上传失败：{r.status_code} {r.text[:200]}"
                    )
                uploaded += len(chunk)
                idx += 1
                await ctx.emit(self.code, "upload_progress",
                               f"已上传 {uploaded // 1024 // 1024} MB / {file_size // 1024 // 1024} MB",
                               progress=uploaded / file_size)

        # 3) finish
        finish_resp = await client.post_json(
            "/api/content_video/upload_finish",   # TODO
            json_body={
                "upload_id": upload_id,
                "size": file_size,
                "sha1": sha1.hexdigest(),
                "parts": idx,
            },
            cookies=cookies,
        )
        video_id = finish_resp.get("video_id") or finish_resp.get("id", "")
        if not video_id:
            raise PublishHttpError(f"finish 响应缺 video_id：{finish_resp}")
        await ctx.emit(self.code, "upload_done",
                       f"上传完成 video_id={video_id}",
                       progress=1.0, video_id=video_id)
        return video_id

    async def _publish_article(self, c: Content, video_id: str,
                                client: "HttpClient",
                                cookies: dict) -> PublishResult:
        """提交文章（标题 + 简介 + 视频 + 标签）。"""
        ctx = get_default_ctx()
        # TODO: 真实 payload 字段需抓包确认；下面是常见字段名
        payload = {
            "title": c.title[:30],
            "content": c.description.strip(),
            "video_id": video_id,
            "cover": str(c.cover) if c.cover else "",  # 占位
            "tags": c.tags[:10] if c.tags else [],
            "category": "科技",   # 占位
            "is_original": True,  # 原创声明（默认勾选）
            "publish_type": 0,    # 0=立即发布，1=定时
        }
        if c.publish_at:
            payload["publish_type"] = 1
            payload["publish_time"] = c.publish_at.isoformat()

        resp = await client.post_json(
            "/api/article/publish",   # TODO 真实路径
            json_body=payload,
            cookies=cookies,
        )
        article_id = resp.get("article_id") or resp.get("id", "")
        url = f"https://baijiahao.baidu.com/s/{article_id}" if article_id else None
        await ctx.emit(self.code, "submit_done",
                       f"已提交 article_id={article_id}", article_id=article_id)

        result = PublishResult(platform=self.name, ok=True)
        result.stage = "submitted"
        result.message = "已提交，等待审核"
        result.url = url
        return result

    async def check_status_via_http(self, video_id: str, client, cookies: dict) -> dict:
        """查询审核状态（pending/reviewing/approved/rejected）。"""
        try:
            resp = await client.post_json(
                "/api/article/status",  # TODO 真实路径
                json_body={"article_id": video_id},
                cookies=cookies,
            )
            # TODO: 根据真实响应解析
            status = resp.get("status", "unknown")
            url = resp.get("url")
            state_map = {
                "0": "pending",       # 待审核
                "1": "reviewing",     # 审核中
                "2": "approved",      # 已通过
                "3": "rejected",      # 未通过
                "pass": "approved",
                "reject": "rejected",
                "review": "reviewing",
            }
            return {"state": state_map.get(str(status), "unknown"),
                    "message": resp.get("message", f"status={status}"),
                    "url": url}
        except Exception as e:  # noqa: BLE001
            return {"state": "unknown", "message": f"查询失败：{e}", "url": None}