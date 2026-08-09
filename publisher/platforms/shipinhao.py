"""微信视频号（微信视频号助手）适配器。

后台地址：https://channels.weixin.qq.com
注意：视频号短标题 6~16 字，描述另算；登录态相对容易过期，建议定期 check。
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
    type_text,
    upload_files,
    wait_form,
)
from ..core.content import Content
from ..core.http_base import HttpPlatform

# 只认账号信息/头像类元素；「发表视频」等入口文本未登录时也可能渲染
SEL_LOGGED_IN = [
    'div[class*="finder-info"] img',
    'div[class*="account-info"] img',
    'img[class*="avatar"]',
    'img[src*="avatar"]',
]
SEL_LOGGED_OUT = [
    'text=扫码登录',
    'text=微信扫码',
    'div[class*="login"]',
    'div[class*="qrcode"]',
    'img[class*="qrcode"]',
]
SEL_UPLOAD_INPUT = [
    'input[type="file"][accept*="video"]',
    'input[type="file"]',
]
SEL_UPLOAD_DONE = [
    'text=删除',
    'text=更换封面',
    'div[class*="video-preview"]',
    'text=上传完成',
]
SEL_DESC = [
    'div[class*="input-editor"]',
    'div[contenteditable="true"][data-placeholder*="描述"]',
    'div[contenteditable="true"]',
]
SEL_SHORT_TITLE = [
    'input[placeholder*="概括视频主要内容"]',
    'input[placeholder*="短标题"]',
    'input[placeholder*="标题"]',
]
SEL_PUBLISH = [
    'button:has-text("发表")',
    'div[class*="form-btns"] button:has-text("发表")',
    'button:has-text("发布")',
]
# 发布成功标志
SEL_PUBLISH_OK = [
    'text=发表成功',
    'text=发布成功',
    'text=审核中',
    'text=已发表',
]


class Shipinhao(HttpPlatform):
    code = "shipinhao"
    name = "视频号"
    default_mode = "http"  # ⚠️ HTTP 路线尚未实现，微信视频号内部 API 加密复杂
    home_url = "https://channels.weixin.qq.com/platform"
    creator_url = "https://channels.weixin.qq.com/platform/post/create"
    supports_video = True
    supports_image = True
    # cookie 探测：视频号助手未登录跳转 login.weixin.qq.com
    verify_page_url = "https://channels.weixin.qq.com/platform"
    verify_login_redirects = ("login.weixin", "login.wx", "passport", "sso")
    http_auth_cookie_names = ("wxsid", "wxuin", "skey")

    async def is_logged_in(self, page: Page) -> bool:
        if "login" in page.url:
            return False
        # cookie 判定：视频号登录后有 wxuin + sessionid
        if not await self.has_login_cookie(page, ("wxuin",)):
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
        print(f"[{self.name}] 已提交视频，等待处理…")

        if not await self.wait_upload(page, SEL_UPLOAD_DONE):
            r.message = "视频上传超时"
            r.screenshot = await self.snapshot(page, "upload-timeout")
            return r

        # 描述（视频号把标题也放在描述开头）
        # 并发发布时页面渲染慢，先等表单就绪再填
        if not await wait_form(page, SEL_DESC, label="视频号发布表单"):
            r.stage = "form"
            r.message = "发布表单迟迟未渲染（页面加载慢），请稍后重试"
            r.screenshot = await self.snapshot(page, "form-timeout")
            return r

        r.stage = "description"
        await human_pause()
        loc = await find_first(page, SEL_DESC, timeout=10_000)
        if loc:
            await loc.click()
            await page.keyboard.press("Control+A")
            await page.keyboard.press("Delete")
            body = "\n".join(
                p for p in [c.title.strip(), c.description.strip()] if p
            )
            await loc.type(body, delay=15)
            await page.keyboard.press("Enter")
            for tag in c.tags:
                t = tag.lstrip("#").strip()
                if not t:
                    continue
                await loc.type(f"#{t}", delay=50)
                await asyncio.sleep(1.2)
                await page.keyboard.press("Space")
        else:
            print(f"[{self.name}] 警告：描述框未找到")

        # 短标题：6~16 字，太短会报错
        r.stage = "short-title"
        short = c.title.strip()[:16]
        if len(short) < 6:
            short = (short + "　精彩内容分享")[:16]
        await type_text(page, SEL_SHORT_TITLE, short)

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
                        page, ['button:has-text("确定")', 'button:has-text("确认")'],
                        timeout=8000)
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
                await asyncio.sleep(5)
                # 验证真的发出去了，防止点了按钮但被校验静默拦下
                if await self.verify_published(page, SEL_PUBLISH_OK):
                    r.ok = True
                    r.message = "已点击发表并检测到成功标志"
                else:
                    r.ok = False
                    r.message = "已点击发表但未检测到成功标志，请到视频号助手核实是否发出"
                    r.screenshot = await self.snapshot(page, "publish-unverified")
            else:
                r.ok = False
                r.message = "找不到发表按钮"
                r.screenshot = await self.snapshot(page, "no-publish-btn")
            r.url = page.url
            return r

        r.ok = True
        r.message = "表单已填写完成，等待人工确认发布"
        r.url = page.url
        return r

    async def publish_image(self, page: Page, c: Content) -> PublishResult:
        r = PublishResult(platform=self.name, ok=False, stage="upload")
        await human_pause(1, 2)
        if not await upload_files(
            page, ['input[type="file"][accept*="image"]', 'input[type="file"]'],
            c.images
        ):
            r.message = "找不到图片上传入口"
            return r
        await human_pause(4, 6)

        r.stage = "description"
        loc = await find_first(page, SEL_DESC, timeout=10_000)
        if loc:
            await loc.click()
            body = "\n".join(
                p for p in [c.title.strip(), c.description.strip()] if p
            )
            await loc.type(f"{body}\n{c.tag_text()}", delay=15)

        short = c.title.strip()[:16]
        if len(short) < 6:
            short = (short + "　精彩内容分享")[:16]
        await type_text(page, SEL_SHORT_TITLE, short)

        # 声明：勾选原创/自制（找不到则跳过，不阻塞发布）
        r.stage = "declaration"
        await ensure_declaration(page, ("原创声明", "声明原创", "原创内容", "自制"))
        await human_pause(0.5, 1)

        r.stage = "publish"
        if self.auto_publish:
            ok = await click_first(page, SEL_PUBLISH, timeout=10_000)
            r.ok = ok
            r.message = "已点击发表" if ok else "找不到发表按钮"
            return r
        r.ok = True
        r.message = "表单已填写完成，等待人工确认发布"
        return r
