"""抖音创作者中心适配器（HTTP Cookie 路线 + 浏览器签名）。

发布流程（基于抓包的真实接口，2026-08-09）：
  1. 预上传凭证：POST vod.bytedanceapi.com/?Action=CommitUploadInner
     → 返回 tos 上传地址 + authorization (SpaceKey JWT)
  2. 分片上传：POST tos-*.douyin.com/upload/v1/<bucket>/<object>
     ?uploadmode=part&phase=init → uploadid → 逐片上传
  3. 完成上传：POST vod.bytedanceapi.com/?Action=CommitUploadInner
     → 返回 Vid (v0200fg...)
  4. 视频检测：POST /aweme/v1/post_assistant/fast_detect/poll
  5. 发布：POST /web/api/media/aweme/create_v2/

⚠️ a_bogus / msToken 由页面 JS 生成（webmssdk.js），无法纯 Python 复现。
   方案：浏览器只负责算签名（core/douyin_sign.py），上传/发布走 HTTP。

⚠️ 逆向平台内部 API 违反服务条款，仅供学习与个人内容分发，风险自担。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.parse
from datetime import datetime
from typing import Any

from ..core.base import PublishResult, LoginRequired
from ..core.content import Content
from ..core.http import HttpClient, PublishHttpError
from ..core.http_base import HttpPlatform
from ..core.progress import get_default_ctx
from ..core.paths import PROFILE_DIR

log = logging.getLogger(__name__)

# 抓包确认的接口
VOD_API = "https://vod.bytedanceapi.com/"
CREATE_URL = "https://creator.douyin.com/web/api/media/aweme/create_v2/"
FAST_DETECT_URL = "https://creator.douyin.com/aweme/v1/post_assistant/fast_detect/poll"


class Douyin(HttpPlatform):
    code = "douyin"
    name = "抖音"
    default_mode = "http"
    home_url = "https://creator.douyin.com/creator-micro/home"
    creator_url = "https://creator.douyin.com/creator-micro/content/upload"
    supports_video = True
    supports_image = True
    # cookie 探测：抖音创作中心未登录会跳转 login.douyin.com / sso.douyin.com
    verify_page_url = "https://creator.douyin.com/creator-micro/home"
    http_auth_cookie_names = ("sessionid", "sid_tt")

    http_base_url = "https://creator.douyin.com"
    http_referer = "https://creator.douyin.com/creator-micro/content/post/video"
    http_timeout = 60.0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._signer = None
        self._user_id = ""

    # ---------- 签名（浏览器代算 a_bogus / msToken） ----------

    async def _get_signer(self):
        if self._signer is None:
            from ..core.douyin_sign import DouyinSigner
            self._signer = await DouyinSigner.create(
                PROFILE_DIR / self.code, headless=True)
        return self._signer

    async def _sign_query(self, base_url: str, params: dict) -> dict:
        """为参数加 msToken + a_bogus 签名。

        方式：构造带基础参数的 URL → 让页面 _webmsxyw 计算 a_bogus →
        拼回 params。msToken 从页面 cookie/localStorage 拿。
        """
        signer = await self._get_signer()
        # 基础参数（与抓包一致）
        params = dict(params)
        params.setdefault("aid", 1128)
        params.setdefault("cookie_enabled", True)
        params.setdefault("screen_width", 1440)
        params.setdefault("screen_height", 900)
        params.setdefault("browser_language", "zh-CN")
        params.setdefault("browser_platform", "Win32")
        params.setdefault("browser_name", "Mozilla")
        params.setdefault("browser_version", "5.0")
        params.setdefault("browser_online", True)
        params.setdefault("timezone_name", "Asia/Shanghai")

        qs = urllib.parse.urlencode(params)
        url = f"{base_url}?{qs}"
        # 页面 JS 算 a_bogus（追加到 query）
        signed = await signer.sign(url)
        # 解析 signed 拿回参数（含 a_bogus）
        if "?" in signed:
            signed_qs = signed.split("?", 1)[1]
        else:
            signed_qs = signed
        merged = dict(urllib.parse.parse_qsl(signed_qs))
        # msToken：从页面拿
        try:
            ms_token = await signer._page.evaluate(
                "() => document.cookie.match(/msToken=([^;]+)/)?.[1] || ''")
            if ms_token:
                merged["msToken"] = ms_token
        except Exception:  # noqa: BLE001
            pass
        return merged

    async def _page_request(self, method: str, url: str,
                            body: dict | None = None) -> dict:
        """页面 fetch（自动签名 a_bogus/msToken/AWS4）。"""
        signer = await self._get_signer()
        return await signer.page_request(method, url, body)

    # ---------- 登录态 ----------

    async def is_logged_in_via_http(self) -> bool:
        from ..core import cookies as cs
        s = cs.load(self.code)
        if s is None or not s.cookies:
            return False
        return bool(s.value_for("sessionid") or s.value_for("sid_tt"))

    async def login_via_http(self) -> bool:
        """复用基类逻辑：有 cookie 先验证，否则扫码。"""
        return await super().login_via_http()

    # ---------- 发布 ----------

    async def publish_video_via_http(self, c: Content, client: HttpClient,
                                     cookies: dict[str, str]) -> PublishResult:
        """抖音视频发布（B 方案：浏览器辅助上传 + 页面签名发布）。

        流程：
          1. 浏览器（用户登录过的 profile）打开发布页，注入视频文件，
             触发页面自己的上传 SDK 完成 预上传(AWS4) → 分片 → 合并，
             hook 网络实时推送上传进度
          2. 上传完成拿到 Vid 后，页面 fetch 发 create_v2（自动签名）
        发布内容（标题/文案/标签）完全由我们控制。
        """
        ctx = get_default_ctx()
        file_path = c.video
        file_size = file_path.stat().st_size

        await ctx.emit(self.code, "submit_start",
                       f"开始发布《{c.title[:30]}》到抖音（浏览器辅助上传）")

        from ..core.douyin_publish import DouyinPublisher

        # 进度/事件回调 → PublishContext
        def on_progress(pct: float, msg: str) -> None:
            asyncio.create_task(
                ctx.emit(self.code, "upload_progress", msg, pct))

        def on_event(kind: str, msg: str) -> None:
            asyncio.create_task(ctx.emit(self.code, kind, msg))

        pub = None
        try:
            pub = await DouyinPublisher.create(
                PROFILE_DIR / self.code,
                on_progress=on_progress,
                on_event=on_event,
            )

            # 1) 上传（页面 SDK 自动处理 AWS4 签名 + 分片，hook 推进度）
            vid = await pub.upload(str(file_path))
            await ctx.emit(self.code, "upload_done",
                           f"上传完成 video_id={vid}", 1.0)

            # 2) 发布（页面 fetch 自动签名）
            body = {
                "item": {
                    "common": {
                        "text": " ".join(x for x in
                                         [c.title, c.description.strip(),
                                          c.tag_text()] if x),
                        "caption": " ".join(x for x in
                                            [c.description.strip(), c.tag_text()] if x),
                        "item_title": c.title[:50],
                        "activity": "[]",
                        "text_extra": "[]",
                        "challenges": "[]",
                        "mentions": "[]",
                        "hashtag_source": "",
                        "hot_sentence": "",
                        "interaction_stickers": "[]",
                        "visibility_type": 0,
                        "download": 1,
                        "timing": 0,
                        "creation_id": f"p{int(time.time() * 1000)}",
                        "media_type": 4,
                        "video_id": vid,
                        "music_source": 0,
                        "music_id": None,
                    },
                    "cover": {
                        "custom_cover_image_height": 1080,
                        "custom_cover_image_width": 810,
                        "poster": "",
                        "poster_delay": 0,
                        "horizontal_custom_cover_image_uri": "",
                        "horizontal_cover_tsp": 0,
                        "horizontal_custom_cover_image_height": 1080,
                        "horizontal_custom_cover_image_width": 1440,
                    },
                },
                "image_option": {"i18n": False},
            }
            resp = await pub.publish(body)
            item_id = resp.get("item_id", "")
            status_code = resp.get("status_code", -1)
            if status_code != 0:
                raise PublishHttpError(f"发布失败：{resp}")
            url = f"https://www.douyin.com/video/{item_id}" if item_id else None

            await ctx.emit(self.code, "submit_done",
                           f"发布成功 item_id={item_id}", 1.0)
            result = PublishResult(platform=self.name, ok=True)
            result.stage = "published"
            result.message = f"已发布（item_id={item_id}）"
            result.url = url
            result.extra = {"video_id": item_id}
            return result
        finally:
            if pub is not None:
                try:
                    await pub.close()
                except Exception:  # noqa: BLE001
                    pass

    async def check_status_via_http(self, video_id: str, client: HttpClient,
                                    cookies: dict[str, str]) -> dict[str, Any]:
        """查询抖音作品状态（审核中/已发布/违规）。"""
        try:
            qs = urllib.parse.urlencode({
                "item_id": video_id, "read_aid": 2906, "aid": 1128,
            })
            result = await self._page_request(
                "GET",
                f"https://creator.douyin.com/web/api/media/aweme/detail/?{qs}",
                body=None,
            )
            data = result.get("json") or {}
            status = (data.get("aweme_detail") or {}).get("status", {})
            review = status.get("review_status", -1)
            url = f"https://www.douyin.com/video/{video_id}"
            # review_status: 0 正常 1 审核中 2 审核失败 其他
            if review == 0:
                return {"state": "approved", "message": "作品已发布", "url": url}
            if review == 2:
                return {"state": "rejected", "message": "审核未通过", "url": url}
            return {"state": "reviewing", "message": f"审核中（review_status={review}）",
                    "url": url}
        except Exception as e:  # noqa: BLE001
            return {"state": "unknown", "message": f"查询失败：{type(e).__name__}",
                    "url": None}


def _json_or_none(text: str) -> dict | None:
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        return None
