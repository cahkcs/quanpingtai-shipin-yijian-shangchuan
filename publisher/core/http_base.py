"""HTTP 路线适配器基类（项目唯一发布路线）。

继承自 BasePlatform，但 BasePlatform 在本项目里已不再用于发布——它现在
只承载一些通用工具函数。HttpPlatform 是所有平台适配器的统一基类。

子类的标准实现模式：
  1. login_via_http():        触发扫码/OAuth 授权，导出 cookie
  2. is_logged_in_via_http(): 校验 cookie 有效性
  3. publish_video_via_http(): 上传 + 提交
  4. check_status_via_http():  查询审核状态
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from .base import BasePlatform, LoginRequired, PublishResult
from .content import Content
from .http import HttpClient, PublishHttpError
from .progress import PublishContext, set_default_ctx

log = logging.getLogger(__name__)


class HttpPlatform(BasePlatform):
    """HTTP Cookie 路线的平台基类。所有平台适配器都继承本类。"""

    http_base_url: str = ""
    http_referer: str = ""
    http_timeout: float = 30.0
    http_auth_cookie_names: tuple[str, ...] = ()
    needs_proxy: bool = False

    def __init__(self, *, headless: bool = False, auto_publish: bool = False,
                 keep_open: int = 0, channel: str | None = None,
                 ctx: PublishContext | None = None,
                 poll_status_after_submit: bool = True,
                 poll_max_wait: float = 1800.0) -> None:
        super().__init__(headless=headless, auto_publish=auto_publish,
                         keep_open=keep_open, channel=channel)
        self.ctx = ctx
        self.poll_status_after_submit = poll_status_after_submit
        self.poll_max_wait = poll_max_wait

    # ---------- HTTP 客户端 ----------

    def make_client(self) -> HttpClient:
        return HttpClient(
            self.code, base_url=self.http_base_url,
            referer=self.http_referer, timeout=self.http_timeout,
        )

    # ---------- 子类钩子 ----------

    async def login_via_http(self) -> bool:
        """扫码登录浏览器流程（默认实现）。子类可以覆盖为 OAuth。

        注意：已有 cookie 时也要先验证有效性——不能因为有 cookie 文件
        就直接返回 True（可能已过期）。验证通过才复用，否则重新扫码。
        """
        from . import cookies
        s = cookies.load(self.code)
        if s and s.cookies:
            st = s.status()
            if st["state"] != "expired":
                # 有 cookie 且本地未过期 → 做一次接口探测确认
                probe = await self.verify_via_http()
                if probe.get("ok") is True:
                    cookies.mark_verified(self.code)
                    return True
                if probe.get("ok") is False:
                    print(f"[{self.name}] cookie 已失效，需要重新扫码登录。")
        # 无 cookie / 已过期 / 探测失败 → 打开浏览器扫码
        ok = await cookies.import_from_browser(
            self.code, self.home_url, channel=self.channel,
        )
        return ok

    async def is_logged_in_via_http(self) -> bool:
        from . import cookies
        s = cookies.load(self.code)
        if s is None or not s.cookies:
            return False
        st = s.status()
        if st["state"] == "expired":
            return False
        if self.http_auth_cookie_names:
            return any(s.value_for(n) for n in self.http_auth_cookie_names)
        return True

    async def publish_video_via_http(self, c: Content, client: HttpClient,
                                     cookies: dict[str, str]) -> PublishResult:
        raise NotImplementedError(f"{self.name} 未实现 HTTP 视频发布")

    async def publish_image_via_http(self, c: Content, client: HttpClient,
                                     cookies: dict[str, str]) -> PublishResult:
        raise NotImplementedError(f"{self.name} 未实现 HTTP 图文发布")

    async def check_status_via_http(self, video_id: str, client: HttpClient,
                                    cookies: dict[str, str]) -> dict[str, Any]:
        return {"state": "unknown", "message": "未实现状态查询", "url": None}

    # ---------- 接口探测 cookie 有效性 ----------

    # 探测方式一：JSON 接口模式
    verify_url: str = ""
    verify_method: str = "GET"
    # 响应中代表「已登录」的关键字（命中任一即视为有效）
    verify_ok_keywords: tuple[str, ...] = ()
    # 响应中代表「未登录」的关键字（命中任一即视为过期）
    verify_fail_keywords: tuple[str, ...] = (
        "login", "登录", "passport", "二维码", "unlogin",
        "need login", "not login", "not_login", "401",
        "qrcode", "扫码", "请登录", "去登录",
    )
    # 探测方式二：页面模式（适用于签名复杂的平台，SPA 后台不跳转）
    verify_page_url: str = ""
    verify_login_redirects: tuple[str, ...] = (
        "login", "passport", "sso", "signin", "login.weixin",
        "passport.bilibili", "accounts.google", "facebook.com/login",
    )
    # 页面内容中明确的未登录标志（SPA 后台未登录时渲染登录浮层）
    verify_page_logout_keywords: tuple[str, ...] = (
        "扫码登录", "请先登录", "请登录", "立即登录", "登录后使用",
        "手机号登录", "账号登录", "qrcode-login", "login_qr",
        "not login", "not_login", "unlogin",
    )
    # 页面内容中明确的已登录标志（头像/用户名区域）
    verify_page_login_keywords: tuple[str, ...] = (
        "用户中心", "个人主页", "退出登录", "账号设置", "消息通知",
    )
    # 有些平台接口需要签名，页面探测也无法确认，标记为不可探测
    verify_supported: bool = True

    async def verify_via_http(self) -> dict[str, Any]:
        """调用平台接口/页面探测 cookie 是否真的有效。

        返回：
          {"ok": bool, "message": str, "account": {...} | None}
          ok=True  → 确认有效
          ok=False → 确认已过期
          ok=None  → 无法确认（不会误报成功）

        子类可覆盖（如 YouTube/Facebook 走 OAuth token 探测）。
        """
        if not self.verify_supported:
            return {"ok": None, "message": "该平台需要签名，无法自动探测", "account": None}

        try:
            async with self.make_client() as client:
                # 模式一：JSON 接口探测
                if self.verify_url:
                    cookies = client.require_cookies()
                    if self.verify_method == "GET":
                        resp = await client.get(self.verify_url, cookies=cookies, retries=1)
                    else:
                        resp = await client.post(self.verify_url, cookies=cookies, retries=1)

                    if resp.status_code != 200:
                        return {"ok": False,
                                "message": f"接口返回 HTTP {resp.status_code}",
                                "account": None}
                    text = resp.text[:5000]
                    lower = text.lower()
                    for kw in self.verify_fail_keywords:
                        if kw.lower() in lower:
                            return {"ok": False,
                                    "message": f"检测到未登录标志：{kw}",
                                    "account": None}
                    if self.verify_ok_keywords:
                        for kw in self.verify_ok_keywords:
                            if kw.lower() in lower:
                                return {"ok": True,
                                        "message": f"接口探测通过（{kw}）",
                                        "account": None}
                    return {"ok": None, "message": "接口响应无法判定（无明确登录标志）",
                            "account": None}

                # 模式二：页面探测（跳转 + 页面内容双重判定）
                page_url = self.verify_page_url or self.home_url
                if page_url:
                    cookies = client.require_cookies()
                    resp = await client.get(page_url, cookies=cookies,
                                            retries=1, follow_redirects=False)
                    final_url = str(resp.url)
                    low_url = final_url.lower()
                    # 1) 跳转到登录域 → 已过期
                    for kw in self.verify_login_redirects:
                        if kw in low_url:
                            return {"ok": False,
                                    "message": f"跳转到登录页：{final_url[:80]}",
                                    "account": None}
                    # 2) 非 200 → 已过期
                    if resp.status_code != 200:
                        return {"ok": False,
                                "message": f"页面返回 HTTP {resp.status_code}",
                                "account": None}
                    # 3) 页面内容：明确的未登录浮层 → 已过期
                    text = resp.text[:20000]
                    for kw in self.verify_page_logout_keywords:
                        if kw in text:
                            return {"ok": False,
                                    "message": f"页面显示登录浮层（{kw}）",
                                    "account": None}
                    # 4) 页面内容：明确的已登录标志 → 有效
                    for kw in self.verify_page_login_keywords:
                        if kw in text:
                            return {"ok": True,
                                    "message": f"页面含已登录标志（{kw}）",
                                    "account": None}
                    # 5) 两者都没有 → 无法确认（宁可不报成功，也不误报）
                    return {"ok": None,
                            "message": "页面未跳转但无法确认登录态（建议扫码重新登录）",
                            "account": None}

                return {"ok": None, "message": "未配置探测方式", "account": None}
        except Exception as e:  # noqa: BLE001
            log.debug("[%s] 接口探测异常：%s", self.name, e)
            return {"ok": None, "message": f"探测异常：{type(e).__name__}", "account": None}

    # ---------- 主流程 ----------

    async def run(self, content: Content, **_) -> PublishResult:
        """唯一发布入口：HTTP 路线。

        接收 filled/release 等参数仅为兼容 BasePlatform 接口，但纯 HTTP
        路线下用不到。
        """
        if self.ctx:
            set_default_ctx(self.ctx)

        c = content.for_platform(self.code)
        media = c.media_type
        result = PublishResult(platform=self.name, ok=False)

        if media == "video" and not self.supports_video:
            result.stage = "precheck"
            result.message = f"{self.name} 适配器暂不支持视频"
            result.finished_at = datetime.now()
            return result
        if media == "image" and not self.supports_image:
            result.stage = "precheck"
            result.message = f"{self.name} 适配器暂不支持图文"
            result.finished_at = datetime.now()
            return result

        try:
            if not await self.is_logged_in_via_http():
                raise LoginRequired(
                    f"{self.name} 没有可用 cookie，请先运行：pub cookies login {self.code}"
                )

            async with self.make_client() as client:
                cookies = client.load_cookies() or {}

                if media == "video":
                    result = await self.publish_video_via_http(c, client, cookies)
                else:
                    result = await self.publish_image_via_http(c, client, cookies)

                # 验证时间刷新
                from . import cookies as cookie_store
                try:
                    cookie_store.mark_verified(self.code)
                except Exception:  # noqa: BLE001
                    pass

                # 审核状态轮询
                if (self.poll_status_after_submit and result.ok
                        and result.extra.get("video_id")):
                    from .monitor import poll_status
                    video_id = result.extra["video_id"]

                    async def check(vid: str) -> dict:
                        return await self.check_status_via_http(vid, client, cookies)

                    mon = await poll_status(
                        self.code, video_id, check,
                        poll_every=30.0, max_wait=self.poll_max_wait,
                    )
                    result.extra["final_state"] = mon.final_state.value
                    if mon.url:
                        result.url = mon.url
                    if mon.final_state.value == "rejected":
                        result.ok = False
                        result.message = f"审核未通过：{mon.message}"
                    else:
                        result.message = f"{result.message} | 状态：{mon.final_state.value}"

        except LoginRequired as e:
            result.ok = False
            result.stage = "login"
            result.message = str(e)
        except PublishHttpError as e:
            result.ok = False
            result.stage = result.stage or "http"
            result.message = f"HTTP 错误：{e}"
            log.exception("[%s] HTTP 错误", self.name)
        except NotImplementedError as e:
            result.ok = False
            result.stage = "todo"
            result.message = f"{self.name} HTTP 路线尚未实现，请参考 platforms/<code>.py 顶部注释补完"
        except Exception as e:  # noqa: BLE001
            result.ok = False
            result.stage = result.stage or "unknown"
            result.message = f"{type(e).__name__}: {e}"
            log.exception("[%s] 发布异常", self.name)

        # ⚠️ 关键：无论成功失败，立即推送终态事件（尤其是失败时）。
        # 并发发布时，若某平台失败但其他平台还在审核轮询（最长 30min），
        # 不推送事件会导致该平台卡片一直停在初始「0% 等待」状态。
        if not result.ok:
            try:
                from .progress import get_default_ctx
                ctx = get_default_ctx()
                await ctx.emit(self.code, "failed",
                               f"{result.message or '发布失败'}",
                               stage=result.stage)
            except Exception:  # noqa: BLE001
                pass
        elif result.extra.get("final_state") == "approved":
            try:
                from .progress import get_default_ctx
                ctx = get_default_ctx()
                await ctx.emit(self.code, "done",
                               "🎉 发布完成", url=result.url)
            except Exception:  # noqa: BLE001
                pass

        result.finished_at = datetime.now()
        return result