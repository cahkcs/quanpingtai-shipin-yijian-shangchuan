"""小红书创作服务平台适配器。

后台地址：https://creator.xiaohongshu.com
小红书同时支持视频笔记和图文笔记，标题上限 20 字。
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

# 只认头像类元素；导航文本（发布笔记/创作服务）未登录时也会出现
SEL_LOGGED_IN = [
    'div[class*="user-info"] img',
    'img[class*="avatar"]',
    'img[src*="avatar"]',
]
SEL_LOGGED_OUT = [
    'text=扫码登录',
    'text=手机号登录',
    'div[class*="login-container"]',
    'div[class*="login-modal"]',
    'img[class*="qrcode"]',
    'div[class*="qrcode"]',
]
SEL_TAB_VIDEO = ['div:has-text("上传视频") >> nth=0', 'text=上传视频']
SEL_TAB_IMAGE = [
    'div:has-text("上传图文") >> nth=0',
    'text=上传图文',
    'span:has-text("上传图文")',
]
SEL_UPLOAD_INPUT = [
    'input[type="file"]',
    '.upload-input',
    'input[accept*="video"]',
]
SEL_UPLOAD_DONE = [
    'text=上传成功',
    'text=重新上传',
    'div[class*="video-preview"]',
    'text=更换封面',
    'div[class*="img-container"]',
]
SEL_TITLE = [
    'input[placeholder*="填写标题"]',
    'input[placeholder*="标题"]',
    '.d-text input',
    'input[type="text"][maxlength="20"]',
]
SEL_DESC = [
    'div[contenteditable="true"].ql-editor',
    '#quillEditor div[contenteditable="true"]',
    'div[data-placeholder*="输入正文描述"]',
    'div[contenteditable="true"]',
]
SEL_COVER_ENTRY = [
    'text=更换封面',
    'text=设置封面',
    'div[class*="cover"] >> text=编辑',
]
SEL_PUBLISH = [
    'button.publishBtn',
    'div[class*="submit"] button:has-text("发布")',
    'div[class*="publish"] button:has-text("发布")',
    'button:has-text("发布")',
    'button:has-text("发布笔记")',
]
# 发布成功标志
SEL_PUBLISH_OK = [
    'text=发布成功',
    'text=审核中',
    'text=笔记发布成功',
    'text=已发布',
]


class Xiaohongshu(HttpPlatform):
    code = "xiaohongshu"
    name = "小红书"
    default_mode = "http"  # ⚠️ HTTP 路线尚未实现，需要逆向 x-s 签名算法
    home_url = "https://creator.xiaohongshu.com/creator/home"
    creator_url = "https://creator.xiaohongshu.com/publish/publish?source=official"
    supports_video = True
    supports_image = True
    # cookie 探测：小红书创作平台未登录跳转 login.xiaohongshu.com
    verify_page_url = "https://creator.xiaohongshu.com/creator/home"
    http_auth_cookie_names = ("web_session", "a1", "webId")

    async def is_logged_in(self, page: Page) -> bool:
        if "login" in page.url:
            return False
        # cookie 判定：创作者平台登录后有 access-token-creator 会话 cookie
        if not await self.has_login_cookie(
            page, ("access-token-creator.xiaohongshu.com", "galaxy_creator_session_id")
        ):
            return False
        if await find_first(page, SEL_LOGGED_OUT, timeout=1500) is not None:
            return False
        return True

    async def publish_video(self, page: Page, c: Content) -> PublishResult:
        return await self._publish(page, c, is_video=True)

    async def publish_image(self, page: Page, c: Content) -> PublishResult:
        return await self._publish(page, c, is_video=False)

    async def _publish(self, page: Page, c: Content, *, is_video: bool) -> PublishResult:
        r = PublishResult(platform=self.name, ok=False)

        # 1) 切 tab
        r.stage = "switch-tab"
        await human_pause(1, 2)
        await click_first(page, SEL_TAB_VIDEO if is_video else SEL_TAB_IMAGE,
                          timeout=8000)
        await human_pause(1, 2)

        # 2) 上传
        r.stage = "upload"
        files = [c.video] if is_video else c.images
        if not await upload_files(page, SEL_UPLOAD_INPUT, files):
            r.message = "找不到上传入口"
            r.screenshot = await self.snapshot(page, "no-upload-input")
            return r
        print(f"[{self.name}] 已提交{'视频' if is_video else '图片'}，等待处理…")

        # 优化：不等上传完成，表单出现就开始填标题/正文（上传与填写并行）
        if not await wait_form(page, SEL_TITLE + SEL_DESC, label="小红书发布表单"):
            r.stage = "form"
            r.message = "发布表单迟迟未渲染（页面加载慢），请稍后重试"
            r.screenshot = await self.snapshot(page, "form-timeout")
            return r

        # 3) 标题（小红书上限 20 字）
        r.stage = "title"
        missing = []
        await human_pause()
        if not await type_text(page, SEL_TITLE, c.title[:20]):
            print(f"[{self.name}] 警告：标题框未找到")
            missing.append("标题")

        # 4) 正文 + 话题
        r.stage = "description"
        loc = await find_first(page, SEL_DESC, timeout=10_000)
        if loc:
            await loc.click()
            await page.keyboard.press("Control+A")
            await page.keyboard.press("Delete")
            # 正文里剥离 #话题 行（话题由下方循环逐个输入触发变蓝，避免纯文本重复）
            body = c.description.strip()
            body_lines = [l for l in body.splitlines()
                          if l.strip() and not l.strip().startswith("#")]
            body = "\n".join(body_lines).strip()
            if body:
                await loc.type(body, delay=15)
                await page.keyboard.press("Enter")
            # 话题：每个 #tag 后必须补空格才会被识别成标签（黑字变蓝链）
            for tag in c.tags[:10]:  # 小红书标签上限 10 个，超出会被卡住
                t = tag.lstrip("#").strip()
                if not t:
                    continue
                # 实测（2026-08-09）：输入 #话题 后按空格/回车 → 识别成标签
                # （DOM 变 #话题[话题]#，class=tiptap-topic）。点联想列表反而无效。
                await loc.type(f"#{t}", delay=50)
                await asyncio.sleep(0.6)  # 等编辑器处理输入
                await page.keyboard.press("Space")  # 空格触发话题识别
                await asyncio.sleep(0.4)
        else:
            print(f"[{self.name}] 警告：正文框未找到")
            missing.append("正文/话题")

        # 关掉可能还开着的话题联想浮层（会盖住发布按钮）
        await page.keyboard.press("Escape")
        await asyncio.sleep(0.5)

        # 封面：小红书封面为竖版 3:4，优先用竖版封面（本地图，与上传并行）
        if c.cover or c.cover_vertical:
            r.stage = "cover"
            await self._set_cover(page, c)

        # 填表+封面后再等上传完成（发布前必须传完）
        if not await self.wait_upload(
            page, SEL_UPLOAD_DONE, label="视频" if is_video else "图片"
        ):
            r.message = "上传超时"
            r.screenshot = await self.snapshot(page, "upload-timeout")
            return r

        # 声明：小红书发布页需要打开「声明原创」，否则可能提示无法发布
        r.stage = "declaration"
        # 先等可能出现的弹窗遮罩消失（上传完成瞬间偶发），避免拦截点击
        for _ in range(10):
            mask = await find_first(page, ['div.d-modal-mask'], timeout=1500)
            if mask is None:
                break
            await asyncio.sleep(1.5)
        await self._ensure_original_declaration(page)
        await human_pause(0.5, 1)

        # 5) 发布
        r.stage = "publish"
        await human_pause(1, 2)
        # 长表单底部按钮可能懒渲染，先滚到底再重试
        if self.auto_publish:
            ok = await click_first(page, SEL_PUBLISH, timeout=8_000)
            if not ok:
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                await asyncio.sleep(1.5)
                ok = await click_first(page, SEL_PUBLISH, timeout=8_000)
            if ok:
                await asyncio.sleep(5)
                # 验证真的发出去了（点了按钮但内容校验失败时会被静默拦下）
                if await self.verify_published(page, SEL_PUBLISH_OK):
                    r.ok = True
                    r.message = "已点击发布并检测到成功标志"
                else:
                    r.ok = False
                    r.message = "已点击发布但未检测到成功标志，请到小红书后台核实是否发出"
                    r.screenshot = await self.snapshot(page, "publish-unverified")
            else:
                r.ok = False
                r.message = "找不到发布按钮"
                r.screenshot = await self.snapshot(page, "no-publish-btn")
            r.url = page.url
            return r

        # 人工确认模式：诚实报告哪些字段没填上
        r.ok = True
        if missing:
            r.message = f"表单部分填写（{'、'.join(missing)}未自动填入，请手动补），浏览器保持打开等你检查后点发布"
        else:
            r.message = "表单已填写完成，等待人工确认发布"
        r.url = page.url
        return r

    async def _ensure_original_declaration(self, page: Page) -> None:
        """小红书原创声明（实测 2026-08-09 新版结构）。

        新版发布页「添加内容类型声明」下拉，选项分组里含
        「内容来源声明」→「自主拍摄」（=原创）/「来源转载」（=转载）。
        流程：点下拉 → 在选项面板中点「自主拍摄」。旧版 custom-switch 兜底。
        """
        try:
            # 1) 新版：点击「添加内容类型声明」下拉
            opened = await page.evaluate(
                """() => {
                    const sel = [...document.querySelectorAll('div.d-select-wrapper, div.d-select')].find(el => {
                        const t = (el.textContent || '').trim();
                        return /添加内容类型声明/.test(t) && t.length < 20;
                    });
                    if (!sel) return 'not-found';
                    const wrap = sel.closest('div.d-select-wrapper') || sel;
                    // 已选中「自主拍摄」则跳过
                    if (/自主拍摄/.test(wrap.textContent || '')) return 'already';
                    sel.click();
                    return 'opened';
                }"""
            )
            if opened == 'opened':
                await human_pause(1, 1.5)
                # 2) 选项面板里点「自主拍摄」（下拉浮层自带 d-modal-mask，
                #    Playwright 普通点击会被遮罩拦截 → 用 JS 直接点击选项）
                picked = await page.evaluate(
                    """() => {
                        const el = [...document.querySelectorAll('div.d-option, div.d-option-content')].find(el => {
                            const t = (el.textContent || '').trim();
                            return t === '自主拍摄' && el.children.length <= 4;
                        });
                        if (!el) return false;
                        el.click();
                        return true;
                    }"""
                )
                if picked:
                    await human_pause(0.5, 1)
                    # 关闭下拉面板（选完后浮层遮罩还在，不关会挡住后续点击）
                    try:
                        await page.keyboard.press("Escape")
                        await asyncio.sleep(0.5)
                    except Exception:  # noqa: BLE001
                        pass
                    print(f"[{self.name}] 内容来源声明已选「自主拍摄」（原创）")
                    return
                # 3) 兜底：文本点击（force）
                clicked = await click_first(
                    page,
                    ['div.d-option-content:has-text("自主拍摄") >> nth=0',
                     'text=自主拍摄 >> nth=0'],
                    timeout=3000,
                )
                if clicked:
                    await human_pause(0.5, 1)
                    print(f"[{self.name}] 已选「自主拍摄」（force 兜底）")
                    return
            elif opened == 'already':
                print(f"[{self.name}] 内容来源声明已是「自主拍摄」")
                return

            # 4) 旧版：original-wrapper 下 custom-switch-card
            done2 = await page.evaluate(
                """() => {
                    const wrap = document.querySelector('div.original-wrapper, [class*="original-wrapper"]');
                    if (!wrap) return false;
                    const card = wrap.querySelector('div.custom-switch-card, [class*="custom-switch-card"]');
                    if (!card) return false;
                    const isChecked = card.className.includes('checked') || card.className.includes('active')
                        || card.getAttribute('aria-checked') === 'true';
                    if (!isChecked) card.click();
                    return true;
                }"""
            )
            if done2:
                print(f"[{self.name}] 已点击「原创声明」开关（旧版结构）")
                await human_pause(0.5, 1)
                return

            # 5) 通用扫描兜底
            if await ensure_declaration(
                page, ("声明原创", "原创声明", "原创内容声明", "自主拍摄")
            ):
                print(f"[{self.name}] 已勾选「声明原创」（通用扫描）")
                await human_pause(0.5, 1)
                return

            print(f"[{self.name}] 未发现原创声明选项，跳过")
        except Exception as e:  # noqa: BLE001
            print(f"[{self.name}] 勾选原创声明出错（跳过）：{e}")

    async def _set_cover(self, page: Page, c: Content) -> None:
        """小红书自定义封面（参考 social-auto-upload 实测结构）。

        实测：点「设置封面」标题文本无效，必须点击封面预览区
        （cover-plugin-title 的祖先 cover-plugin-preview 内 div.cover > div.default）。
        弹窗：div.d-modal.cover-modal；上传 input[type=file][accept*=image]；
        确定按钮：button.mojito-button:has-text("确定")。
        优先竖版 3:4（小红书封面比例），回退横版。找不到就跳过。
        """
        cover = c.cover_vertical or c.cover
        try:
            # 1) 点击封面预览区（sau 结构：cover-plugin-title 祖先的 .cover > .default）
            cover_dialog = await find_first(
                page,
                ['div.cover-plugin-title:has-text("设置封面") >> xpath=ancestor::div[contains(@class, "cover-plugin-preview")] div.cover div.default',
                 'div[class*="cover-plugin-preview"] div[class*="cover"] div[class*="default"]',
                 'div[class*="cover-plugin-preview"]'],
                timeout=10_000,
            )
            if cover_dialog is None:
                print(f"[{self.name}] 未找到封面预览区，跳过封面")
                return
            await cover_dialog.click(force=True)
            await human_pause(1, 2)

            # 2) 等封面弹窗
            modal = await find_first(
                page, ['div.d-modal.cover-modal', 'div[class*="cover-modal"]'],
                timeout=15_000,
            )
            if modal is None:
                print(f"[{self.name}] 封面弹窗未出现，跳过封面")
                return

            # 3) 上传封面
            await upload_files(
                modal,
                ['input[type="file"][accept*="image"]', 'input[type="file"]'],
                [cover],  # type: ignore[list-item]
            )
            await human_pause(2, 3)

            # 4) 确定
            await click_first(
                page,
                ['div.d-modal.cover-modal button.mojito-button:has-text("确定")',
                 'button.mojito-button:has-text("确定")',
                 'button:has-text("确定")'],
                timeout=8000,
            )
            await human_pause(1, 2)
            print(f"[{self.name}] 封面已上传并确定（{'3:4 竖版' if c.cover_vertical else '4:3 横版'}）")
        except Exception as e:  # noqa: BLE001
            print(f"[{self.name}] 封面设置异常（跳过）：{e}")
