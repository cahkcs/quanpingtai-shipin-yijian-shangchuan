"""抖音半自动发布器（B 方案）。

背景：抖音 vod.bytedanceapi.com 的预上传/完成上传需要 AWS4-HMAC-SHA256
签名（凭证是页面内加密下发的 STS token，外部无法获取）；create_v2 业务
接口需要 a_bogus/msToken（混淆 JS 生成）。纯 Python 无法复现。

方案（B，浏览器辅助，不逆向任何签名）：
  1. 用用户登录过的 profile 打开发布页（非 headless，用户可见上传过程）
  2. 注入 <input type="file"> 触发页面自己的上传 SDK —— 它内部处理
     AWS4 签名、分片、合并，全程由官方 JS 完成
  3. hook 网络：统计 tos 分片请求字节数 → 精确上传进度；
     捕获 CommitUploadInner 完成响应 → 拿到 Vid
  4. 上传完成后，用页面 fetch 发 create_v2（同域请求会被抖音拦截器
     自动加 a_bogus/msToken）—— 发布内容完全由我们控制
  5. 关闭浏览器

优点：零签名逆向、进度可见、一次登录长期可用。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

# 发布页（上传 SDK 在这里加载）
PUBLISH_URL = "https://creator.douyin.com/creator-micro/content/post/video"
CREATE_URL = "https://creator.douyin.com/web/api/media/aweme/create_v2/"
VOD_HOST = "vod.bytedanceapi.com"
TOS_MARK = "upload/v1/"
PART_MARK = "phase=transfer"
INIT_MARK = "phase=init"


class DouyinPublishError(Exception):
    """抖音半自动发布异常。"""


class DouyinPublisher:
    """一次发布会话：浏览器辅助上传 + 页面签名发布。"""

    def __init__(self):
        self._pw = None
        self._ctx = None
        self._page = None
        # 上传状态
        self._uploaded_bytes = 0
        self._file_size = 0
        self._upload_id = ""
        self._vid = ""
        self._init_ok = False
        self._commit_seen = False
        self._done = asyncio.Event()
        # 回调（进度/事件）
        self._on_progress: Callable[[float, str], None] | None = None
        self._on_event: Callable[[str, str], None] | None = None
        self._lock = asyncio.Lock()

    # ---------- 生命周期 ----------

    @classmethod
    async def create(cls, profile_dir: str | Path, *,
                     on_progress: Callable[[float, str], None] | None = None,
                     on_event: Callable[[str, str], None] | None = None,
                     headless: bool = False) -> "DouyinPublisher":
        """启动浏览器 + 打开发布页 + hook 网络。

        headless 默认 False（抖音风控 + 用户可见上传过程）。
        """
        from playwright.async_api import async_playwright
        self = cls()
        self._on_progress = on_progress
        self._on_event = on_event
        self._pw = await async_playwright().start()
        profile = Path(profile_dir)
        profile.mkdir(parents=True, exist_ok=True)

        # 优先用系统 Chrome/Edge（登录态更稳），回退 playwright-chromium
        last_err = None
        for ch in ("chrome", "msedge", None):
            try:
                kwargs = dict(
                    user_data_dir=str(profile),
                    headless=headless,
                    args=["--no-first-run",
                          "--disable-blink-features=AutomationControlled"],
                    viewport={"width": 1280, "height": 900},
                    locale="zh-CN", timezone_id="Asia/Shanghai",
                )
                if ch:
                    kwargs["channel"] = ch
                self._ctx = await self._pw.chromium.launch_persistent_context(**kwargs)
                log.info("抖音发布浏览器内核：%s", ch or "playwright-chromium")
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
                continue
        if self._ctx is None:
            await self._pw.stop()
            raise DouyinPublishError(f"浏览器启动失败：{last_err}")

        self._page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
        await self._hook_network()
        await self._page.goto(PUBLISH_URL, wait_until="domcontentloaded", timeout=45_000)

        # 检查登录态；未登录则导航到登录入口等用户扫码（登录态存 profile，长期复用）
        logged_in = await self._check_login()
        if not logged_in:
            self._emit_event("login_required",
                             "抖音未登录，正在打开登录页，请扫码（仅首次需要）")
            try:
                await self._page.goto(
                    "https://creator.douyin.com/creator-micro/content/post/video",
                    wait_until="domcontentloaded", timeout=45_000)
            except Exception:  # noqa: BLE001
                pass
            deadline = time.time() + 300
            while time.time() < deadline:
                if await self._check_login():
                    self._emit_event("login_ok", "抖音登录成功")
                    break
                await asyncio.sleep(2)
            else:
                raise DouyinPublishError("等待扫码登录超时（5 分钟），请重试")
            # 登录后重新进入发布页（扫码页可能停留或跳转）
            try:
                await self._page.goto(PUBLISH_URL,
                                      wait_until="domcontentloaded", timeout=45_000)
            except Exception:  # noqa: BLE001
                pass

        # 等上传 SDK 加载（lib-byted-uploader）
        for _ in range(20):
            sdk_loaded = await self._page.evaluate(
                "() => Array.from(document.scripts).some(s => /uploader|sdk-glue/i.test(s.src))")
            if sdk_loaded:
                log.info("抖音上传 SDK 已加载")
                break
            await asyncio.sleep(1)
        return self

    async def _check_login(self) -> bool:
        """通过 cookie 判断是否已登录（sessionid / sid_tt 任一存在）。"""
        try:
            cookies = await self._ctx.cookies()
            names = {c["name"] for c in cookies if c.get("value")}
            return bool(names & {"sessionid", "sid_tt", "uid_tt"})
        except Exception:  # noqa: BLE001
            return False

    # ---------- 网络 hook ----------

    async def _hook_network(self) -> None:
        """hook 上传进度 + 完成响应（拿 Vid）。"""
        page = self._page
        ctx = self._ctx

        # 1) 上传进度：tos 分片请求的 body 字节累加
        async def on_request(req):
            url = req.url
            if TOS_MARK in url and PART_MARK in url:
                try:
                    body = req.post_data_buffer
                    n = len(body) if body else 0
                except Exception:  # noqa: BLE001
                    n = 0
                if n:
                    async with self._lock:
                        self._uploaded_bytes += n
                        pct = min(self._uploaded_bytes / self._file_size, 1.0) \
                            if self._file_size else 0.0
                    self._emit_progress(pct,
                                        f"已上传 {self._uploaded_bytes // 1024 // 1024} MB"
                                        f" / {self._file_size // 1024 // 1024} MB")
            # 记录 init 请求（拿到 uploadid 的 URL 标记）
            if TOS_MARK in url and INIT_MARK in url:
                async with self._lock:
                    self._init_ok = True

        # 2) 完成上传响应 → Vid
        async def on_response(resp):
            url = resp.url
            if VOD_HOST in url and "CommitUploadInner" in url and "upload_id" in url:
                try:
                    body = await resp.body()
                    data = json.loads(body)
                    results = ((data.get("Result") or {}).get("Results") or [])
                    if results:
                        vid = results[0].get("Vid", "")
                        if vid:
                            async with self._lock:
                                self._vid = vid
                                self._commit_seen = True
                            self._emit_event("upload_done", f"上传完成 video_id={vid}")
                            self._done.set()
                except Exception as e:  # noqa: BLE001
                    log.debug("解析完成上传响应失败：%s", e)

        page.on("request", on_request)
        page.on("response", on_response)

        # 3) 保险：abort 页面自己可能触发的 create_v2（防止重复发布）
        async def on_create(route):
            await route.abort()

        await ctx.route("**/web/api/media/aweme/create_v2/**", on_create)

    # ---------- 上传 ----------

    async def upload(self, video_path: str | Path) -> str:
        """注入视频文件触发页面上传，等待完成，返回 Vid。

        上传进度通过 on_progress 回调实时推送。
        """
        path = Path(video_path)
        if not path.exists():
            raise DouyinPublishError(f"视频文件不存在：{path}")
        self._file_size = path.stat().st_size

        # 注入隐藏 file input（若页面已有 input[type=file] 则复用）
        has_input = await self._page.evaluate(
            "() => !!document.querySelector('input[type=file]')")
        if not has_input:
            await self._page.evaluate(
                """() => {
                    const i = document.createElement('input');
                    i.type = 'file';
                    i.id = '__pub_file';
                    i.style.display = 'none';
                    i.setAttribute('accept', 'video/*');
                    document.body.appendChild(i);
                }""")
        self._emit_event("upload_start", "注入视频文件，触发页面上传…")
        await self._page.set_input_files(
            "input[type=file]", str(path))

        # 等上传完成（最长 30 分钟）
        deadline = time.time() + 30 * 60
        while time.time() < deadline:
            if self._vid:
                return self._vid
            # 兜底：页面缩略图出现也视为完成（拿不到 Vid 时）
            await asyncio.sleep(1)
        raise DouyinPublishError(
            f"上传超时（30 分钟），已上传 {self._uploaded_bytes // 2**20} MB"
            f" / {self._file_size // 2**20} MB")

    # ---------- 发布 ----------

    async def publish(self, body: dict) -> dict:
        """用页面 fetch 发 create_v2（自动签名），返回响应 dict。

        body 由调用方构造（标题/文案/标签/video_id 等）。
        """
        if not self._vid:
            raise DouyinPublishError("尚未拿到 Vid，无法发布")
        self._emit_event("submit_start", "正在提交发布…")
        result = await self._page.evaluate(
            """async (args) => {
                const resp = await fetch(args.url + '?read_aid=2906&aid=1128&support_h265=1', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    credentials: 'include',
                    body: JSON.stringify(args.body),
                });
                const text = await resp.text();
                let json = null;
                try { json = JSON.parse(text); } catch(e) {}
                return {status: resp.status, ok: resp.ok, json: json, text: text.slice(0, 2000)};
            }""",
            {"url": CREATE_URL, "body": body},
        )
        if not result.get("ok"):
            raise DouyinPublishError(
                f"发布请求失败：HTTP {result.get('status')} {result.get('text', '')[:200]}")
        return result.get("json") or {}

    # ---------- 工具 ----------

    def _emit_progress(self, pct: float, msg: str) -> None:
        if self._on_progress:
            try:
                self._on_progress(pct, msg)
            except Exception:  # noqa: BLE001
                pass

    def _emit_event(self, kind: str, msg: str) -> None:
        if self._on_event:
            try:
                self._on_event(kind, msg)
            except Exception:  # noqa: BLE001
                pass

    async def close(self) -> None:
        try:
            if self._ctx:
                await self._ctx.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._pw:
                await self._pw.stop()
        except Exception:  # noqa: BLE001
            pass
