"""通用工具函数 + 基类（发布统一走 HTTP 路线）。

⚠️ 浏览器不再参与发布。这里的 Playwright 工具函数仅作为**兼容导入层**
保留（部分平台文件顶部仍 import 它们），实际发布流程永远不会调用。
浏览器唯一用途：core.cookies.import_from_browser() 扫码登录。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from .paths import SHOT_DIR

log = logging.getLogger(__name__)


@dataclass
class PublishResult:
    platform: str
    ok: bool
    stage: str = ""
    message: str = ""
    url: str | None = None
    screenshot: Path | None = None
    started_at: datetime = field(default_factory=datetime.now)
    finished_at: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "ok": self.ok,
            "stage": self.stage,
            "message": self.message,
            "url": self.url,
            "screenshot": str(self.screenshot) if self.screenshot else None,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "extra": self.extra,
        }


class LoginRequired(Exception):
    """登录态失效。"""


# ================= 兼容导入层（Playwright 工具，实际不调用） =================
# 说明：platforms/*.py 顶部仍 import 以下名字。它们依赖 playwright，
# 仅用于保持模块可导入；发布流程不会走这里。

try:  # pragma: no cover
    from playwright.async_api import Locator, Page, TimeoutError as PWTimeout

    async def find_first(page, selectors, timeout=8000, *, require_visible=True):
        per = max(600, timeout // max(1, len(selectors)))
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if require_visible:
                    await loc.wait_for(state="visible", timeout=per)
                else:
                    await loc.wait_for(state="attached", timeout=per)
                return loc
            except (PWTimeout, Exception):  # noqa: BLE001
                continue
        return None

    async def click_first(page, selectors, timeout=8000) -> bool:
        loc = await find_first(page, selectors, timeout)
        if loc is None:
            return False
        try:
            await loc.click()
            return True
        except Exception:  # noqa: BLE001
            try:
                await loc.click(force=True)
                return True
            except Exception:  # noqa: BLE001
                return False

    async def type_text(page, selectors, text, *, clear=True, delay=18, timeout=8000) -> bool:
        loc = await find_first(page, selectors, timeout)
        if loc is None:
            return False
        try:
            await loc.click()
            if clear:
                await page.keyboard.press("Control+A")
                await page.keyboard.press("Delete")
            await loc.type(text, delay=delay)
            return True
        except Exception:  # noqa: BLE001
            try:
                await loc.fill(text)
                return True
            except Exception:  # noqa: BLE001
                return False

    async def upload_files(page, selectors, files, timeout=15000, retries=3) -> bool:
        for _ in range(retries):
            loc = await find_first(page, selectors, timeout, require_visible=False)
            if loc is not None:
                try:
                    await loc.set_input_files([str(f) for f in files])
                    return True
                except Exception:  # noqa: BLE001
                    pass
            await asyncio.sleep(2)
        return False

    async def human_pause(a: float = 0.6, b: float = 1.4) -> None:
        import random
        await asyncio.sleep(random.uniform(a, b))

    async def wait_form(page, selectors, *, timeout=90_000, step=2.0, label="发布表单") -> bool:
        waited = 0.0
        while waited < timeout:
            loc = await find_first(page, selectors, timeout=int(step * 1000))
            if loc is not None:
                return True
            await asyncio.sleep(step)
            waited += step
        return False

    async def ensure_declaration(page, keywords, *, timeout=5000) -> bool:
        return False

    async def find_first_visible(page, selectors, timeout=8000):
        return await find_first(page, selectors, timeout, require_visible=True)

except ImportError:  # playwright 未安装时这些函数不可用
    async def _missing(*args, **kwargs):
        raise RuntimeError("playwright 未安装，此函数不可用（仅兼容层）")

    find_first = click_first = type_text = upload_files = human_pause = _missing
    wait_form = ensure_declaration = _missing
    find_first_visible = _missing


class BasePlatform:
    """基类占位。所有适配器都继承 core.http_base.HttpPlatform。

    保留本类只为不破坏潜在的外部引用。
    """

    code: str = ""
    name: str = ""
    home_url: str = ""
    creator_url: str = ""
    supports_video: bool = True
    supports_image: bool = False
    default_mode: str = "http"  # 全项目统一走 HTTP

    def __init__(self, *, headless: bool = False, auto_publish: bool = False,
                 keep_open: int = 0, channel: str | None = None,
                 ctx=None, mode: str | None = None) -> None:
        self.headless = headless
        self.auto_publish = auto_publish
        self.keep_open = keep_open
        self.channel = channel
        self.ctx = ctx
        self.mode = mode or self.default_mode

    # 占位接口（实际由 HttpPlatform 实现）
    async def login_via_http(self) -> bool:
        return False

    async def is_logged_in_via_http(self) -> bool:
        return False

    async def publish_video_via_http(self, c, client, cookies):
        raise NotImplementedError

    async def check_status_via_http(self, video_id, client, cookies):
        return {"state": "unknown", "message": "未实现", "url": None}