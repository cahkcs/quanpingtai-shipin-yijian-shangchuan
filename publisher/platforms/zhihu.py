"""知乎视频发布适配器（实验性）。

知乎没有公开的视频上传 API，走创作中心网页自动化。
创作中心改版频繁，所有关键元素使用候选选择器列表，失效时
优先修改本文件顶部的 SEL_* 常量。

入口：https://www.zhihu.com/creator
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

# 只认头像元素；「提问」「创作中心」入口未登录时也可能渲染
SEL_LOGGED_IN = [
    'img[class*="Avatar"]',
    'div[class*="AppHeader-profile"] img',
    'img[src*="avatar"]',
]
SEL_LOGGED_OUT = [
    'div[class*="SignFlow"]',
    'div[class*="Modal-wrapper"]',
    'text=扫码登录',
    'div[class*="qrcode"]',
]
# 创作中心「发视频」入口（实测 2026-08-09：div.css-pzq508 卡片，点击后弹模态框）
SEL_UPLOAD_ENTRY = [
    'div[class*="css-"]:has-text("发视频") >> nth=0',
    'div[role="button"]:has-text("发视频")',
    'button:has-text("发视频")',
    'a:has-text("发视频")',
    'text=发视频',
]
SEL_UPLOAD_INPUT = [
    # 实测：视频上传 input 在弹窗打开后才出现，accept 含 video
    'input[type="file"][accept*="video"]',
    'input[type="file"][accept*="mp4"]',
    'input[type="file"]',
]
SEL_UPLOAD_DONE = [
    'text=上传成功',
    'text=上传完成',
    'text=重新上传',
    'div[class*="VideoInfo"]',
    'text=选择封面',
]
SEL_TITLE = [
    'input[placeholder*="标题"]',
    'textarea[placeholder*="标题"]',
    'div[class*="Title"] input',
]
SEL_DESC = [
    'div[contenteditable="true"]',
    'textarea[placeholder*="简介"]',
    'textarea[placeholder*="描述"]',
]
SEL_TOPIC_INPUT = [
    'input[placeholder*="话题"]',
    'input[placeholder*="绑定话题"]',
]
SEL_PUBLISH = [
    'button:has-text("发布")',
    'button:has-text("提交")',
]


class Zhihu(HttpPlatform):
    code = "zhihu"
    name = "知乎"
    default_mode = "http"  # ⚠️ HTTP 路线尚未实现，需要逆向 x-zse-96 签名
    home_url = "https://www.zhihu.com"
    creator_url = "https://www.zhihu.com/creator"
    supports_video = True
    supports_image = False
    # cookie 探测：知乎创作者中心未登录跳转 signin 页面
    verify_page_url = "https://www.zhihu.com/creator"
    verify_login_redirects = ("signin", "login", "passport")
    http_auth_cookie_names = ("z_c0", "q_c1")

    async def is_logged_in(self, page: Page) -> bool:
        if "signin" in page.url or "signup" in page.url:
            return False
        # cookie 判定：知乎登录后有 z_c0
        if not await self.has_login_cookie(page, ("z_c0",)):
            return False
        if await find_first(page, SEL_LOGGED_OUT, timeout=1500) is not None:
            return False
        return True

    async def publish_video(self, page: Page, c: Content) -> PublishResult:
        r = PublishResult(platform=self.name, ok=False)

        # 1) 进入发布视频（点击「发视频」后弹出模态框，非跳页；
        #    页面加载慢，先等入口出现）
        r.stage = "entry"
        await human_pause(1, 2)
        entry = await find_first(page, SEL_UPLOAD_ENTRY, timeout=30_000)
        if entry is None:
            r.message = "找不到发视频入口"
            r.screenshot = await self.snapshot(page, "no-upload-entry")
            return r
        try:
            await entry.click()
        except Exception:  # noqa: BLE001
            await entry.click(force=True)
        await human_pause(2, 3)

        # 2) 确认上传弹窗出现（否则 upload_files 会误匹配页面底层的图片 input）
        r.stage = "upload"
        modal_ok = await page.evaluate(
            """() => {
                // 上传视频的模态框/面板特征：出现视频上传 input 或上传区文案
                const inputs = [...document.querySelectorAll('input[type="file"]')];
                const hasVideoInput = inputs.some(el => /video|mp4/.test(el.accept || ''));
                const hasUploadArea = /上传视频|选择视频|拖拽|拖放/.test(document.body.innerText);
                return {hasVideoInput, hasUploadArea,
                        inputs: inputs.map(el => el.accept || '').slice(0, 5)};
            }"""
        )
        print(f"[{self.name}] 上传弹窗检查: {modal_ok}")
        if not (modal_ok["hasVideoInput"] or modal_ok["hasUploadArea"]):
            # 半自动模式：入口点击可能被知乎风控/改版拦截，提示用户手动点「发视频」，
            # 软件等用户上传完成后自动填表（轮询等待视频 input / 上传完成标志）
            print(f"[{self.name}] 「发视频」入口点击未生效，进入半自动模式：请手动点击「发视频」上传视频…")
            for _ in range(60):  # 最多等 5 分钟
                await asyncio.sleep(5)
                st = await page.evaluate(
                    """() => {
                        const inputs = [...document.querySelectorAll('input[type="file"]')];
                        const hasVideoInput = inputs.some(el => /video|mp4/.test(el.accept || ''));
                        const txt = document.body.innerText;
                        return {
                            videoInput: hasVideoInput,
                            uploadDone: /上传成功|上传完成|重新上传/.test(txt),
                            hasTitle: !!document.querySelector('input[placeholder*="标题"], textarea[placeholder*="标题"]'),
                            hasDesc: !!document.querySelector('div[contenteditable="true"]'),
                        };
                    }"""
                )
                print(f"[{self.name}] 半自动等待中… {st}")
                if st["hasTitle"] and st["hasDesc"]:
                    print(f"[{self.name}] 检测到发布表单，继续自动填写")
                    break
            else:
                r.message = "等待人工上传超时，请在浏览器中完成视频上传后重试"
                r.screenshot = await self.snapshot(page, "manual-upload-timeout")
                return r
            # 继续走填表流程（跳到表单等待）
            if not await wait_form(page, SEL_TITLE + SEL_DESC, label="知乎发布表单"):
                r.stage = "form"
                r.message = "发布表单迟迟未渲染（页面加载慢），请稍后重试"
                r.screenshot = await self.snapshot(page, "form-timeout")
                return r
            r.stage = "title"
            await human_pause()
            if not await type_text(page, SEL_TITLE, c.title[:50]):
                print(f"[{self.name}] 警告：标题框未找到")
            r.stage = "description"
            if c.description.strip():
                if not await type_text(page, SEL_DESC, c.description.strip()):
                    print(f"[{self.name}] 警告：简介框未找到")
            r.stage = "publish"
            await human_pause(1, 2)
            if self.auto_publish:
                ok = await click_first(page, SEL_PUBLISH, timeout=10_000)
                if ok:
                    await asyncio.sleep(5)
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
        if not await upload_files(
            page,
            ['input[type="file"][accept*="video"]',
             'input[type="file"][accept*="mp4"]'],
            [c.video],
            retries=3,
        ):
            # 兜底：弹窗内任意 file input（确认 accept 含 video 的前提下）
            if not await upload_files(page, SEL_UPLOAD_INPUT, [c.video], retries=2):
                r.message = "找不到视频上传入口（弹窗可能未打开）"
                r.screenshot = await self.snapshot(page, "no-upload-input")
                return r
        print(f"[{self.name}] 已提交视频，等待处理…")
        if not await self.wait_upload(page, SEL_UPLOAD_DONE, label="视频"):
            r.message = "上传超时"
            r.screenshot = await self.snapshot(page, "upload-timeout")
            return r

        # 3) 标题
        # 并发发布时页面渲染慢，先等表单就绪再填
        if not await wait_form(page, SEL_TITLE + SEL_DESC, label="知乎发布表单"):
            r.stage = "form"
            r.message = "发布表单迟迟未渲染（页面加载慢），请稍后重试"
            r.screenshot = await self.snapshot(page, "form-timeout")
            return r

        r.stage = "title"
        await human_pause()
        if not await type_text(page, SEL_TITLE, c.title[:50]):
            print(f"[{self.name}] 警告：标题框未找到")

        # 4) 简介
        r.stage = "description"
        if c.description.strip():
            if not await type_text(page, SEL_DESC, c.description.strip()):
                print(f"[{self.name}] 警告：简介框未找到")

        # 5) 话题（尽力而为，找不到输入框就跳过）
        r.stage = "topics"
        topic_loc = await find_first(page, SEL_TOPIC_INPUT, timeout=4000)
        if topic_loc:
            for tag in c.tags[:5]:
                t = tag.lstrip("#").strip()
                if not t:
                    continue
                try:
                    await topic_loc.click()
                    await topic_loc.fill(t)
                    await asyncio.sleep(1.5)
                    picked = await click_first(
                        page,
                        [f'div[class*="AutoComplete"] div:has-text("{t}") >> nth=0',
                         f'div:has-text("{t}") >> nth=0'],
                        timeout=2000,
                    )
                    if not picked:
                        await page.keyboard.press("Enter")
                except Exception:  # noqa: BLE001
                    continue

        # 6) 发布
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
