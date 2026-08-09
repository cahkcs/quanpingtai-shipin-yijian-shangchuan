"""HTTP 客户端基类。

为平台适配器提供：
  - cookie 注入（从 cookies.py 加载）
  - User-Agent 等公共头
  - 自动重试
  - 错误归一化（抛出统一的 PublishHttpError）
  - 进度回调钩子（用于上传）
  - 代理配置（仅海外平台走代理）
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
from typing import Any

import httpx

from . import cookies as cookie_store
from .progress import get_default_ctx

log = logging.getLogger(__name__)

# 与 Playwright 保持一致的 UA
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

OVERSEAS = {"youtube", "facebook"}


class PublishHttpError(Exception):
    """平台 HTTP 调用失败（统一异常类型）。"""

    def __init__(self, message: str, *, status: int | None = None,
                 url: str | None = None, body: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.url = url
        self.body = body


class HttpClient:
    """平台适配器用的 HTTP 客户端。

    用法：
        client = HttpClient("douyin", base_url="https://creator.douyin.com")
        cookies = client.load_cookies()
        resp = await client.get("/api/...", cookies=cookies)
        data = resp.json()
    """

    def __init__(self, platform: str, *, base_url: str = "",
                 referer: str = "", timeout: float = 30.0,
                 proxy: str | None = None) -> None:
        self.platform = platform
        self.base_url = base_url.rstrip("/")
        self.referer = referer
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self._proxy = proxy if proxy is not None else self._pick_proxy()

    @staticmethod
    def _pick_proxy() -> str | None:
        """海外平台（YouTube/Facebook）走代理；国内平台始终直连。

        参考 core/browser.py 的代理策略：PUBLISHER_PROXY > HTTPS_PROXY > HTTP_PROXY。
        """
        # 注意：调用方根据 platform 决定是否传 proxy
        return None

    def proxy(self) -> str | None:
        if self.platform in OVERSEAS:
            return (
                os.environ.get("PUBLISHER_PROXY")
                or os.environ.get("HTTPS_PROXY")
                or os.environ.get("HTTP_PROXY")
            )
        return None

    def _common_headers(self, cookie_header: str = "") -> dict[str, str]:
        h = {
            "User-Agent": DEFAULT_UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        if self.referer:
            h["Referer"] = self.referer
        if cookie_header:
            h["Cookie"] = cookie_header
        return h

    async def __aenter__(self) -> "HttpClient":
        proxy = self.proxy()
        self._client = httpx.AsyncClient(
            timeout=self.timeout,
            follow_redirects=True,
            headers=self._common_headers(),
            proxy=proxy,
        )
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:  # noqa: BLE001
                pass
            self._client = None

    # ---------- cookie 加载 ----------

    def load_cookies(self) -> dict[str, str] | None:
        s = cookie_store.load(self.platform)
        if s is None:
            return None
        return s.as_requests_cookies()

    def load_cookie_value(self, name: str) -> str | None:
        s = cookie_store.load(self.platform)
        if s is None:
            return None
        return s.value_for(name)

    def require_cookies(self) -> dict[str, str]:
        s = cookie_store.load(self.platform)
        if s is None or not s.cookies:
            raise FileNotFoundError(
                f"{self.platform} 没有 cookie，请先运行：pub cookies login {self.platform}"
            )
        return s.as_requests_cookies()

    # ---------- 请求封装 ----------

    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        if not self.base_url:
            return path
        return f"{self.base_url}/{path.lstrip('/')}"

    async def request(self, method: str, path: str, *, cookies: dict[str, str] | None = None,
                      headers: dict[str, str] | None = None,
                      params: dict | None = None,
                      json_body: Any = None,
                      data: Any = None,
                      files: Any = None,
                      content: Any = None,
                      timeout: float | None = None,
                      retries: int = 3,
                      follow_redirects: bool | None = None) -> httpx.Response:
        """通用请求封装：自动注入 cookie + 自动重试。"""
        assert self._client is not None, "HttpClient 必须用 async with 进入"
        url = self._url(path)
        hdrs = dict(self._client.headers)
        if cookies:
            hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        if headers:
            hdrs.update(headers)

        last_err: Exception | None = None
        for attempt in range(retries):
            try:
                resp = await self._client.request(
                    method, url, headers=hdrs, params=params,
                    json=json_body, data=data, files=files, content=content,
                    timeout=timeout or self.timeout,
                    follow_redirects=follow_redirects,
                )
                # 4xx / 5xx 不重试（业务错误）
                if resp.status_code >= 500:
                    raise PublishHttpError(
                        f"{method} {path} -> {resp.status_code}",
                        status=resp.status_code, url=url, body=resp.text[:500],
                    )
                return resp
            except (httpx.RequestError, PublishHttpError) as e:
                last_err = e
                if attempt == retries - 1:
                    break
                # 退避：0.5s, 1s, 2s
                wait = 0.5 * (2 ** attempt) + random.uniform(0, 0.3)
                log.debug("[%s] 请求失败，%.1fs 后重试：%s", self.platform, wait, e)
                await asyncio.sleep(wait)
        raise PublishHttpError(
            f"{method} {path} 失败（重试 {retries} 次）：{last_err}",
            url=url,
        )

    async def get(self, path: str, **kwargs) -> httpx.Response:
        return await self.request("GET", path, **kwargs)

    async def post(self, path: str, **kwargs) -> httpx.Response:
        return await self.request("POST", path, **kwargs)

    async def post_json(self, path: str, body: Any, *, expect_json: bool = True,
                        **kwargs) -> Any:
        """POST 并解析 JSON。错误抛出 PublishHttpError。"""
        resp = await self.post(path, json_body=body, **kwargs)
        if not resp.is_success:
            raise PublishHttpError(
                f"POST {path} -> {resp.status_code}: {resp.text[:500]}",
                status=resp.status_code, url=str(resp.url), body=resp.text[:500],
            )
        if not expect_json:
            return resp
        try:
            return resp.json()
        except Exception as e:  # noqa: BLE001
            raise PublishHttpError(
                f"POST {path} 响应不是 JSON：{e}",
                status=resp.status_code, url=str(resp.url), body=resp.text[:500],
            )

    async def get_json(self, path: str, **kwargs) -> Any:
        resp = await self.get(path, **kwargs)
        if not resp.is_success:
            raise PublishHttpError(
                f"GET {path} -> {resp.status_code}",
                status=resp.status_code, url=str(resp.url), body=resp.text[:500],
            )
        try:
            return resp.json()
        except Exception as e:  # noqa: BLE001
            raise PublishHttpError(
                f"GET {path} 响应不是 JSON：{e}",
                status=resp.status_code, url=str(resp.url), body=resp.text[:500],
            )