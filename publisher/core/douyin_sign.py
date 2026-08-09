"""抖音 a_bogus / msToken 签名服务。

核心思路：a_bogus 由抖音混淆 JS（webmssdk.js）动态生成，无法纯 Python 复现。
方案：用 Playwright 打开抖音创作中心页面（后台保持），**让页面自己的 JS
算签名**，我们只通过 evaluate 拿到结果 → 签名交给浏览器，上传/发布走 HTTP。

签名函数在页面里通常暴露为：
  window._webmsxyw(url_or_query, params)  → 返回带 a_bogus 的完整 query/url
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
from pathlib import Path

log = logging.getLogger(__name__)

# 运行时数据重定向（防 C 盘写入）
_BASE = Path(__file__).resolve().parents[2]
_RT = _BASE / ".runtime"
(_RT / "tmp").mkdir(parents=True, exist_ok=True)
# 浏览器内核目录：优先 <root>/.ms-playwright（迁移位置）
_PW = _BASE / ".ms-playwright"
if not _PW.exists():
    _PW = _RT / "ms-playwright"
_PW.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_PW))
os.environ["TEMP"] = str(_RT / "tmp")
os.environ["TMP"] = str(_RT / "tmp")


class DouyinSigner:
    """后台常驻的抖音签名器。

    用法（异步）：
        signer = await DouyinSigner.create(profile_dir)
        query = await signer.sign(url_or_query)   # 返回追加了 a_bogus 的 query
        await signer.close()
    """

    def __init__(self):
        self._pw = None
        self._browser = None
        self._page = None
        self._ready = False
        self._lock = asyncio.Lock()

    @classmethod
    async def create(cls, profile_dir: str | Path, *, headless: bool = True,
                     channel: str | None = None) -> "DouyinSigner":
        """启动一个后台浏览器并导航到抖音创作中心。"""
        from playwright.async_api import async_playwright
        self = cls()
        self._pw = await async_playwright().start()
        profile = Path(profile_dir)
        profile.mkdir(parents=True, exist_ok=True)
        last_err = None
        for ch in (channel, "chrome", "msedge", None):
            try:
                kwargs = dict(
                    user_data_dir=str(profile),
                    headless=headless,
                    args=["--no-first-run", "--disable-blink-features=AutomationControlled"],
                    viewport={"width": 1280, "height": 800},
                    locale="zh-CN", timezone_id="Asia/Shanghai",
                )
                if ch:
                    kwargs["channel"] = ch
                self._browser = await self._pw.chromium.launch_persistent_context(**kwargs)
                log.info("签名浏览器内核：%s", ch or "playwright-chromium")
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
                continue
        if self._browser is None:
            await self._pw.stop()
            raise RuntimeError(f"签名浏览器启动失败：{last_err}")

        self._page = self._browser.pages[0] if self._browser.pages else await self._browser.new_page()
        try:
            await self._page.goto(
                "https://creator.douyin.com/creator-micro/home",
                wait_until="domcontentloaded", timeout=45_000,
            )
        except Exception as e:  # noqa: BLE001
            log.debug("导航到创作中心失败（可接受）：%s", e)
        # 等待签名 JS 加载（最长 15s）
        for _ in range(15):
            ok = await self._page.evaluate("typeof window._webmsxyw !== 'undefined'")
            if ok:
                self._ready = True
                break
            await asyncio.sleep(1)
        log.info("签名器就绪：%s", self._ready)
        return self

    async def sign(self, url_or_query: str) -> str:
        """为 URL 或 query 生成 a_bogus，返回追加签名后的完整 URL/query。

        调用页面内的 _webmsxyw 计算签名。
        """
        async with self._lock:
            if not self._ready:
                raise RuntimeError("签名器未就绪（webmssdk.js 未加载）")
            try:
                result = await self._page.evaluate(
                    """(input) => {
                        if (typeof window._webmsxyw === 'function') {
                            return window._webmsxyw(input);
                        }
                        return null;
                    }""",
                    url_or_query,
                )
                if not result:
                    raise RuntimeError("_webmsxyw 返回空")
                return result
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(f"签名失败：{type(e).__name__}: {e}") from e

    async def page_request(self, method: str, url: str,
                           body: dict | None = None,
                           headers: dict | None = None) -> dict:
        """在页面上下文里发 fetch 请求。

        关键：页面里的 fetch 会被抖音的 axios/fetch 拦截器**自动签名**
        （自动追加 a_bogus / msToken / AWS4 等），我们无需手动算签名。
        返回值：解析后的 JSON dict。
        """
        async with self._lock:
            js = """
            async (args) => {
                const opts = {method: args.method, credentials: 'include'};
                if (args.body !== null) {
                    opts.headers = {'Content-Type': 'application/json'};
                    opts.body = JSON.stringify(args.body);
                }
                if (args.headers) {
                    opts.headers = Object.assign(opts.headers || {}, args.headers);
                }
                const resp = await fetch(args.url, opts);
                const text = await resp.text();
                let json = null;
                try { json = JSON.parse(text); } catch(e) {}
                return {status: resp.status, ok: resp.ok, json: json, text: text.slice(0, 2000)};
            }
            """
            try:
                result = await self._page.evaluate(js, {
                    "method": method,
                    "url": url,
                    "body": body,
                    "headers": headers,
                })
                return result
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(f"页面请求失败：{type(e).__name__}: {e}") from e

    async def is_ready(self) -> bool:
        return self._ready

    async def close(self) -> None:
        try:
            if self._browser:
                await self._browser.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._pw:
                await self._pw.stop()
        except Exception:  # noqa: BLE001
            pass


# ---------------- 全局单例（跨请求复用） ----------------

_signer: DouyinSigner | None = None
_signer_lock = threading.Lock()


async def get_signer(profile_dir: str | Path) -> DouyinSigner:
    """获取全局签名器（懒启动，复用）。"""
    global _signer
    if _signer is None or not _signer._ready:
        async with asyncio.Lock():
            if _signer is None or not _signer._ready:
                if _signer:
                    try:
                        await _signer.close()
                    except Exception:  # noqa: BLE001
                        pass
                _signer = await DouyinSigner.create(profile_dir)
    return _signer


async def close_signer() -> None:
    global _signer
    if _signer:
        try:
            await _signer.close()
        except Exception:  # noqa: BLE001
            pass
        _signer = None