"""自动化抓包工具：用 Playwright 监听浏览器网络请求，抓取平台发布接口。

用法（CLI）：
    pub sniff douyin --wait 600

流程：
  1. 打开浏览器（带该平台已有 cookie / 或重新扫码）
  2. 导航到创作中心上传页
  3. 用户手动上传一个视频、填写标题，点发布（或停在表单页）
  4. 本工具自动记录所有 POST/PUT/XHR/fetch 请求：
       - URL（含 query 参数 → 签名参数如 X-Bogus / msToken）
       - 请求头（含关键 cookie、签名 header）
       - 请求体（JSON 表单 / 分片上传）
       - 响应状态码 + 响应体（截断）
  5. 按 Enter 结束，保存到 data/sniff/<platform>-<ts>.json

输出 JSON 结构：
  {
    "platform": "douyin",
    "sniffed_at": "...",
    "requests": [
      {
        "method": "POST",
        "url": "https://...",
        "headers": {"...": "..."},
        "post_data": "...",       // JSON 或表单或空
        "status": 200,
        "response": "...",        // 截断
        "is_upload": true,        // 判断为上传/发布请求
      }, ...
    ]
  }

⚠️ 抓包结果仅用于学习与个人内容分发，请遵守各平台服务条款。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# 判断"可能是上传/发布接口"的 URL 特征（平台相关，命中任一即标记）
UPLOAD_HINTS = (
    "upload", "upload_video", "publish", "create", "post", "send",
    "aweme/v1/web/im", "creator/data", "article", "content",
    "video/create", "part/init", "part/upload", "part/complete",
    "client/add", "vu/client", "upos", "bos", "bfs", "vod",
    "media/upload", "fe-api", "web/api", "dinamic", "note",
)

# 明显无关的静态资源 / 统计 / 广告
SKIP_HINTS = (
    ".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg",
    ".woff", ".ttf", ".ico", ".map", "beacon", "collect", "monitor",
    "report", "log.gif", "analytics", "statsig", "dns", "cgi-bin",
    "favicon", "hm.baidu", "growingio", "sensorsdata", "perf",
)


def _looks_relevant(method: str, url: str) -> bool:
    """判断一个请求是否值得记录（POST/PUT 且不是静态资源）。"""
    if method not in ("POST", "PUT", "PATCH"):
        return False
    low = url.lower()
    if any(s in low for s in SKIP_HINTS):
        return False
    return True


def _is_upload_request(method: str, url: str, headers: dict) -> bool:
    low = url.lower()
    if any(h in low for h in UPLOAD_HINTS):
        return True
    # multipart/form-data 一般是上传
    ct = (headers.get("content-type") or "").lower()
    if "multipart/form-data" in ct:
        return True
    return False


def _truncate(s: str, limit: int = 1500) -> str:
    if s is None:
        return ""
    if len(s) <= limit:
        return s
    return s[:limit] + f"...[truncated {len(s)} chars]"


async def sniff_platform(
    platform: str,
    start_url: str,
    *,
    wait_seconds: int = 600,
    channel: str | None = None,
    out_dir: Path | None = None,
    on_event=None,
) -> Path | None:
    """执行一次抓包会话。

    Args:
        platform: 平台 code
        start_url: 打开的起始页（创作中心上传页）
        wait_seconds: 最长等待秒数（用户手动操作的时间）
        channel: 浏览器内核
        out_dir: 输出目录，默认 data/sniff
        on_event: 进度回调（可选）
    """
    from playwright.async_api import async_playwright
    from . import cookies as cookie_store
    from .paths import PROFILE_DIR, DATA_DIR

    def emit(msg: str):
        print(f"  📡 {msg}", flush=True)
        if on_event:
            try:
                on_event({"message": msg})
            except Exception:  # noqa: BLE001
                pass

    out_dir = out_dir or (DATA_DIR / "sniff")
    out_dir.mkdir(parents=True, exist_ok=True)

    # 重定向运行时数据到项目目录（防 C 盘写入）
    _rt = Path(__file__).resolve().parents[2] / ".runtime"
    (_rt / "tmp").mkdir(parents=True, exist_ok=True)
    _pw = Path(__file__).resolve().parents[2] / ".ms-playwright"
    if not _pw.exists():
        _pw = _rt / "ms-playwright"
    _pw.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_pw))
    os.environ["TEMP"] = str(_rt / "tmp")
    os.environ["TMP"] = str(_rt / "tmp")

    profile = PROFILE_DIR / platform
    profile.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []

    emit(f"打开浏览器（{platform}）… 请登录后手动上传一次视频并点发布")
    emit("正在监听网络请求，上传/发布接口会被自动记录…")

    async with async_playwright() as pw:
        ctx = None
        last_err = None
        for ch in (channel, "chrome", "msedge", None):
            try:
                kwargs = dict(
                    user_data_dir=str(profile),
                    headless=False,
                    args=["--no-first-run", "--disable-blink-features=AutomationControlled"],
                    viewport={"width": 1440, "height": 900},
                    locale="zh-CN", timezone_id="Asia/Shanghai",
                )
                if ch:
                    kwargs["channel"] = ch
                ctx = await pw.chromium.launch_persistent_context(**kwargs)
                log.info("浏览器内核：%s", ch or "playwright-chromium")
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
                log.debug("启动 %s 失败：%s", ch, e)
                continue
        if ctx is None:
            raise RuntimeError(
                f"无法启动浏览器：{last_err}。请确认已安装 Chrome/Edge"
                f"或执行 playwright install chromium")

        page = ctx.pages[0] if ctx.pages else await ctx.new_page()

        # ---- 监听请求 ----
        async def on_request(request):
            try:
                method = request.method
                url = request.url
                if not _looks_relevant(method, url):
                    return
                headers = dict(request.headers)
                post_data = ""
                try:
                    post_data = request.post_data or ""
                except Exception:  # noqa: BLE001
                    pass
                records.append({
                    "method": method,
                    "url": url,
                    "headers": headers,
                    "post_data": _truncate(post_data, 2000),
                    "is_upload": _is_upload_request(method, url, headers),
                    "captured_at": datetime.now().isoformat(timespec="seconds"),
                })
                if _is_upload_request(method, url, headers):
                    emit(f"🎯 捕获上传/发布请求: {method} {url[:110]}")
            except Exception as e:  # noqa: BLE001
                log.debug("record request failed: %s", e)

        async def on_response(response):
            try:
                # 给刚记录的请求补状态码 + 响应体
                url = response.url
                for rec in reversed(records):
                    if rec["url"] == url and "status" not in rec:
                        rec["status"] = response.status
                        if response.status >= 400 or rec.get("is_upload"):
                            try:
                                body = await response.text()
                                rec["response"] = _truncate(body, 2000)
                            except Exception:  # noqa: BLE001
                                rec["response"] = ""
                        break
            except Exception as e:  # noqa: BLE001
                log.debug("record response failed: %s", e)

        ctx.on("request", on_request)
        ctx.on("response", on_response)

        # ---- 打开起始页 ----
        try:
            await page.goto(start_url, wait_until="domcontentloaded", timeout=60_000)
        except Exception as e:  # noqa: BLE001
            emit(f"打开起始页异常（可忽略）：{e}")

        # ---- 等待用户操作 ----
        emit("=" * 56)
        emit("  请在浏览器中：")
        emit("    1. 登录（如需）")
        emit("    2. 手动上传一个视频")
        emit("    3. 填写标题/文案，点「发布」")
        emit(f"  最多等待 {wait_seconds} 秒，完成后回到这里按 Enter")
        emit("=" * 56)

        # 等待 Enter（后台线程）或超时
        import threading
        enter_flag = threading.Event()

        def _wait_enter():
            try:
                input()
                enter_flag.set()
            except Exception:  # noqa: BLE001
                enter_flag.set()

        t = threading.Thread(target=_wait_enter, daemon=True)
        t.start()

        waited = 0
        while not enter_flag.is_set() and waited < wait_seconds:
            await asyncio.sleep(1)
            waited += 1
            if waited % 60 == 0:
                emit(f"已等待 {waited}s，可随时按 Enter 结束…")

        # ---- 保存 ----
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        out = out_dir / f"{platform}-{ts}.json"
        payload = {
            "platform": platform,
            "sniffed_at": datetime.now().isoformat(timespec="seconds"),
            "start_url": start_url,
            "total_requests": len(records),
            "requests": records,
        }
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")

        upload_reqs = [r for r in records if r.get("is_upload")]
        emit("")
        emit(f"✅ 抓包完成：共 {len(records)} 个相关请求，"
             f"其中 {len(upload_reqs)} 个疑似上传/发布接口")
        emit(f"   已保存到：{out}")

        try:
            await ctx.close()
        except Exception:  # noqa: BLE001
            pass
        return out