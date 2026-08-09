"""快手创作者服务平台适配器。

后台地址：https://cp.kuaishou.com
快手没有独立标题字段，标题和正文合并在「作品描述」里，上限约 500 字。
"""
from __future__ import annotations

import asyncio

from playwright.async_api import Page

from ..core.base import (
    PublishResult,
    click_first,
    ensure_declaration,
    find_first,
    human_pause,
    upload_files,
    wait_form,
)
from ..core.content import Content
from ..core.http_base import HttpPlatform

# 只认头像/用户信息元素；「发布作品」「作品管理」文本未登录时也可能渲染
SEL_LOGGED_IN = [
    'div[class*="user-info"] img',
    'img[class*="avatar"]',
    'img[src*="avatar"]',
]
SEL_LOGGED_OUT = [
    'text=扫码登录',
    'text=手机号登录',
    'div[class*="login"]',
    'div[class*="qrcode"]',
    'img[class*="qrcode"]',
]
SEL_UPLOAD_INPUT = [
    'input[type="file"][accept*="video"]',
    'input[type="file"]',
]
SEL_UPLOAD_DONE = [
    'text=上传成功',
    'text=重新上传',
    'text=更换封面',
    'div[class*="video-preview"]',
]
SEL_DESC = [
    '#work-description-edit',
    'div[class*="description"] div[contenteditable="true"]',
    'div[data-placeholder*="描述"]',
    'div[contenteditable="true"]',
]
SEL_PUBLISH = [
    'div[class*="footer"] button:has-text("发布")',
    'button:has-text("发布")',
    'button[type="button"]:has-text("发布")',
]
SEL_CONFIRM = [
    'button:has-text("确认发布")',
    'div[class*="modal"] button:has-text("确定")',
]


class Kuaishou(HttpPlatform):
    code = "kuaishou"
    name = "快手"
    default_mode = "http"  # ⚠️ HTTP 路线尚未实现，需要逆向 kwai18 签名
    home_url = "https://cp.kuaishou.com/profile"
    creator_url = "https://cp.kuaishou.com/article/publish/video"
    supports_video = True
    supports_image = True
    # cookie 探测：快手创作平台未登录跳转 passport.kuaishou.com
    verify_page_url = "https://cp.kuaishou.com/profile"
    http_auth_cookie_names = ("kuaishou.web.api.ph", "did")

    async def is_logged_in(self, page: Page) -> bool:
        if "passport" in page.url or "login" in page.url:
            return False
        # cookie 判定：快手登录后有 passToken
        if not await self.has_login_cookie(page, ("passToken",)):
            return False
        if await find_first(page, SEL_LOGGED_OUT, timeout=1500) is not None:
            return False
        return True

    async def publish_video(self, page: Page, c: Content) -> PublishResult:
        r = PublishResult(platform=self.name, ok=False)

        r.stage = "upload"
        await human_pause(1, 2)
        if not await upload_files(page, SEL_UPLOAD_INPUT, [c.video]):
            r.message = "找不到视频上传入口"
            r.screenshot = await self.snapshot(page, "no-upload-input")
            return r
        print(f"[{self.name}] 已提交视频，等待转码…")

        if not await self.wait_upload(page, SEL_UPLOAD_DONE):
            r.message = "视频上传超时"
            r.screenshot = await self.snapshot(page, "upload-timeout")
            return r

        # 快手：标题+正文+话题 合并到描述框
        # 并发发布时页面渲染慢，先等表单就绪再填
        if not await wait_form(page, SEL_DESC, label="快手发布表单"):
            r.stage = "form"
            r.message = "发布表单迟迟未渲染（页面加载慢），请稍后重试"
            r.screenshot = await self.snapshot(page, "form-timeout")
            return r

        r.stage = "description"
        await human_pause()
        parts = [c.title.strip()]
        if c.description.strip():
            parts.append(c.description.strip())
        body = "\n".join(p for p in parts if p)

        loc = await find_first(page, SEL_DESC, timeout=10_000)
        if loc:
            await loc.click()
            await page.keyboard.press("Control+A")
            await page.keyboard.press("Delete")
            await loc.type(body[:480], delay=15)
            await page.keyboard.press("Enter")
            for tag in c.tags:
                t = tag.lstrip("#").strip()
                if not t:
                    continue
                await loc.type(f"#{t}", delay=50)
                await asyncio.sleep(1.4)
                picked = await click_first(
                    page,
                    ['div[class*="tag-item"] >> nth=0',
                     f'li:has-text("{t}") >> nth=0'],
                    timeout=1800,
                )
                if not picked:
                    await page.keyboard.press("Space")
                await asyncio.sleep(0.4)
        else:
            print(f"[{self.name}] 警告：描述框未找到")

        # 封面
        if c.cover:
            r.stage = "cover"
            try:
                if await click_first(page, ['text=更换封面', 'text=设置封面'],
                                     timeout=6000):
                    await human_pause(1, 2)
                    await upload_files(
                        page,
                        ['input[type="file"][accept*="image"]', 'input[type="file"]'],
                        [c.cover],
                    )
                    await human_pause(2, 3)
                    await click_first(
                        page,
                        ['button:has-text("确定")', 'button:has-text("确认")'],
                        timeout=8000,
                    )
            except Exception as e:  # noqa: BLE001
                print(f"[{self.name}] 未找到封面入口，已跳过（封面可选）：{e}")

        # 声明：勾选原创/自制（找不到则跳过，不阻塞发布）
        r.stage = "declaration"
        await ensure_declaration(page, ("原创声明", "声明原创", "原创内容", "自制"))
        await human_pause(0.5, 1)

        r.stage = "publish"
        await human_pause(1, 2)
        if self.auto_publish:
            ok = await click_first(page, SEL_PUBLISH, timeout=10_000)
            if ok:
                await asyncio.sleep(2)
                await click_first(page, SEL_CONFIRM, timeout=5000)
                await asyncio.sleep(4)
            r.ok = ok
            r.message = "已点击发布" if ok else "找不到发布按钮"
            if not ok:
                r.screenshot = await self.snapshot(page, "no-publish-btn")
            r.url = page.url
            return r

        r.ok = True
        r.message = "表单已填写完成，等待人工确认发布"
        r.url = page.url
        return r

    async def publish_image(self, page: Page, c: Content) -> PublishResult:
        r = PublishResult(platform=self.name, ok=False, stage="switch-tab")
        await page.goto("https://cp.kuaishou.com/article/publish/atlas",
                        wait_until="domcontentloaded")
        await human_pause(2, 3)

        r.stage = "upload"
        if not await upload_files(
            page, ['input[type="file"][accept*="image"]', 'input[type="file"]'],
            c.images
        ):
            r.message = "找不到图片上传入口"
            return r
        await human_pause(4, 6)

        r.stage = "description"
        body = "\n".join(p for p in [c.title.strip(), c.description.strip()] if p)
        loc = await find_first(page, SEL_DESC, timeout=10_000)
        if loc:
            await loc.click()
            await loc.type(f"{body}\n{c.tag_text()}"[:480], delay=15)

        # 声明：勾选原创/自制（找不到则跳过，不阻塞发布）
        r.stage = "declaration"
        await ensure_declaration(page, ("原创声明", "声明原创", "原创内容", "自制"))
        await human_pause(0.5, 1)

        r.stage = "publish"
        if self.auto_publish:
            ok = await click_first(page, SEL_PUBLISH, timeout=10_000)
            r.ok = ok
            r.message = "已点击发布" if ok else "找不到发布按钮"
            return r
        r.ok = True
        r.message = "表单已填写完成，等待人工确认发布"
        return r
