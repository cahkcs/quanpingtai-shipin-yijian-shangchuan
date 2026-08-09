"""一键多平台发布 - 桌面版（CustomTkinter）。

主窗口布局：
  ┌──────────────────────────────────────────────┐
  │  标题栏：一键多平台发布 · 账号状态            │
  ├──────────────────────────────────────────────┤
  │  左侧：平台卡片列表（滚动）                   │
  │        - 状态徽章 / 账号 / cookie / 过期时间   │
  │        - 按钮：扫码登录 · 接口检测 · 删除     │
  ├──────────────────────────────────────────────┤
  │  右侧 tab：                                   │
  │    「发布」：视频/标题/描述/标签/平台多选      │
  │    「日志」：实时进度 + 审核状态              │
  └──────────────────────────────────────────────┘

不内嵌浏览器。扫码登录时调用系统 Chrome/Edge（仅此用途）。
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

import customtkinter as ctk

# 让打包后的 exe 也能找到项目内的模块
if getattr(sys, "frozen", False):
    _BASE = Path(sys._MEIPASS)  # type: ignore[attr-defined]
else:
    _BASE = Path(__file__).resolve().parents[2]

sys.path.insert(0, str(_BASE))

from ..core import cookies as cookie_store
from ..core.content import Content
from ..core.runner import publish
from ..platforms import REGISTRY

log = logging.getLogger(__name__)

APP_TITLE = "一键多平台发布"
ICONS = {
    "douyin": "🎵", "kuaishou": "⚡", "xiaohongshu": "📕", "shipinhao": "🎬",
    "bilibili": "📺", "zhihu": "💡", "baijiahao": "📰", "toutiao": "📱",
    "youtube": "▶️", "facebook": "👥",
}

STATE_STYLE = {
    "valid": ("✅ 有效", "#2fa95f"),
    "stale": ("⚠️ 待验证", "#c8891a"),
    "expired": ("❌ 已过期", "#d63b3b"),
    "missing": ("— 未导入", "#6b7280"),
}


# ---------------- 后台任务线程 ----------------


class TaskRunner(threading.Thread):
    """在后台线程跑 asyncio 任务（扫码/验证/发布），结果回 UI 线程。"""

    def __init__(self, app, coro, on_done=None):
        super().__init__(daemon=True)
        self.app = app
        self.coro = coro
        self.on_done = on_done

    def run(self):
        try:
            result = asyncio.run(self.coro)
            if self.on_done:
                self.app.after(0, lambda: self.on_done(result))
        except Exception as e:  # noqa: BLE001
            tb = traceback.format_exc()
            self.app.after(0, lambda: self.app.log(f"后台任务异常: {e}\n{tb}"))


# ---------------- 主窗口 ----------------


class MainApp(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("1180x720")
        self.minsize(980, 620)

        # 状态
        self._platform_rows: dict[str, dict] = {}
        self._cards: dict[str, ctk.CTkFrame] = {}
        self._buttons: dict[str, dict[str, ctk.CTkButton]] = {}

        # 外观（跟随系统）
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self._build_ui()
        self.refresh_all()
        self.after(30000, self._auto_refresh)  # 30s 自动刷新

    # ---------------- UI 构建 ----------------

    def _build_ui(self) -> None:
        # 顶部标题
        header = ctk.CTkFrame(self, height=56, corner_radius=0, fg_color="transparent")
        header.pack(fill="x")
        header.pack_propagate(False)
        ctk.CTkLabel(header, text="🐍 一键多平台发布",
                     font=ctk.CTkFont(size=20, weight="bold")).pack(side="left", padx=20)
        self.header_stat = ctk.CTkLabel(header, text="", font=ctk.CTkFont(size=13))
        self.header_stat.pack(side="right", padx=20)

        # 主体：左右分栏
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=12, pady=(4, 12))

        # 左侧：平台卡片
        left = ctk.CTkFrame(body, width=430, corner_radius=10)
        left.pack(side="left", fill="y", padx=(0, 8))
        left.pack_propagate(False)

        ctk.CTkLabel(left, text="📱 账号状态",
                     font=ctk.CTkFont(size=15, weight="bold")).pack(anchor="w", padx=14, pady=(12, 6))

        self.scroll = ctk.CTkScrollableFrame(left, width=410)
        self.scroll.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        # 右侧：tab
        right = ctk.CTkFrame(body, corner_radius=10)
        right.pack(side="left", fill="both", expand=True)

        self.tabs = ctk.CTkTabview(right)
        self.tabs.pack(fill="both", expand=True, padx=10, pady=10)
        self.tab_publish = self.tabs.add("📤 发布")
        self.tab_log = self.tabs.add("📡 日志")

        self._build_publish_tab()
        self._build_log_tab()

    def _build_publish_tab(self) -> None:
        p = self.tab_publish
        p.grid_columnconfigure(1, weight=1)
        p.grid_rowconfigure(7, weight=1)

        def row(r):
            return r

        # 文件
        ctk.CTkLabel(p, text="媒体文件").grid(row=0, column=0, sticky="e", padx=6, pady=6)
        file_frame = ctk.CTkFrame(p, fg_color="transparent")
        file_frame.grid(row=0, column=1, sticky="ew", padx=6, pady=6)
        self.file_path_var = ctk.StringVar()
        ctk.CTkEntry(file_frame, textvariable=self.file_path_var,
                     placeholder_text="选择视频/图片文件路径…").pack(side="left", fill="x", expand=True)
        ctk.CTkButton(file_frame, text="浏览…", width=70,
                      command=self._pick_file).pack(side="right", padx=(6, 0))

        # 封面
        ctk.CTkLabel(p, text="封面").grid(row=1, column=0, sticky="e", padx=6, pady=6)
        cover_frame = ctk.CTkFrame(p, fg_color="transparent")
        cover_frame.grid(row=1, column=1, sticky="ew", padx=6, pady=6)
        self.cover_path_var = ctk.StringVar()
        ctk.CTkEntry(cover_frame, textvariable=self.cover_path_var,
                     placeholder_text="封面图（可选）").pack(side="left", fill="x", expand=True)
        ctk.CTkButton(cover_frame, text="浏览…", width=70,
                      command=self._pick_cover).pack(side="right", padx=(6, 0))

        # 标题
        ctk.CTkLabel(p, text="标题").grid(row=2, column=0, sticky="e", padx=6, pady=6)
        self.title_var = ctk.StringVar()
        ctk.CTkEntry(p, textvariable=self.title_var).grid(row=2, column=1, sticky="ew", padx=6, pady=6)

        # 描述
        ctk.CTkLabel(p, text="描述").grid(row=3, column=0, sticky="ne", padx=6, pady=6)
        self.desc_text = ctk.CTkTextbox(p, height=90)
        self.desc_text.grid(row=3, column=1, sticky="ew", padx=6, pady=6)

        # 标签
        ctk.CTkLabel(p, text="标签").grid(row=4, column=0, sticky="e", padx=6, pady=6)
        self.tags_var = ctk.StringVar()
        ctk.CTkEntry(p, textvariable=self.tags_var,
                     placeholder_text="逗号分隔，如：摄影, 旅行").grid(
            row=4, column=1, sticky="ew", padx=6, pady=6)

        # 平台多选
        ctk.CTkLabel(p, text="平台").grid(row=5, column=0, sticky="ne", padx=6, pady=6)
        platforms_frame = ctk.CTkFrame(p, fg_color="transparent")
        platforms_frame.grid(row=5, column=1, sticky="ew", padx=6, pady=6)
        self.platform_checks: dict[str, ctk.BooleanVar] = {}
        row_buttons = []
        for i, (code, cls) in enumerate(REGISTRY.items()):
            var = ctk.BooleanVar(value=False)
            self.platform_checks[code] = var
            cb = ctk.CTkCheckBox(platforms_frame, text=f"{ICONS.get(code, '📡')} {cls.name}",
                                 variable=var, font=ctk.CTkFont(size=12))
            row_buttons.append(cb)
            if len(row_buttons) == 3:
                frame_row = ctk.CTkFrame(platforms_frame, fg_color="transparent")
                frame_row.pack(anchor="w", pady=1)
                for b in row_buttons:
                    b.pack(side="left", padx=8)
                row_buttons = []
        if row_buttons:
            frame_row = ctk.CTkFrame(platforms_frame, fg_color="transparent")
            frame_row.pack(anchor="w", pady=1)
            for b in row_buttons:
                b.pack(side="left", padx=8)

        # 定时
        ctk.CTkLabel(p, text="定时").grid(row=6, column=0, sticky="e", padx=6, pady=6)
        self.publish_at_var = ctk.StringVar()
        ctk.CTkEntry(p, textvariable=self.publish_at_var,
                     placeholder_text="留空立即发布；如 2026-08-10 09:00").grid(
            row=6, column=1, sticky="ew", padx=6, pady=6)

        # 底部操作
        bottom = ctk.CTkFrame(p, fg_color="transparent")
        bottom.grid(row=7, column=0, columnspan=2, sticky="sew", padx=6, pady=10)
        self.post_btn = ctk.CTkButton(bottom, text="🚀 开始发布", height=38,
                                      command=self._do_publish)
        self.post_btn.pack(side="right")
        self.no_poll_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(bottom, text="不轮询审核状态", variable=self.no_poll_var,
                        font=ctk.CTkFont(size=12)).pack(side="right", padx=12)

    def _build_log_tab(self) -> None:
        self.log_box = ctk.CTkTextbox(self.tab_log, font=ctk.CTkFont(
            family="Consolas", size=12), wrap="word")
        self.log_box.pack(fill="both", expand=True, padx=8, pady=8)
        self.log_box.configure(state="disabled")

    # ---------------- 平台卡片 ----------------

    def refresh_all(self, result: Any = None) -> None:
        """刷新所有平台卡片 + 头部统计。"""
        rows = cookie_store.status_summary()
        self._platform_rows = {r["code"]: r for r in rows}

        valid = sum(1 for r in rows if r["state"] == "valid")
        stale = sum(1 for r in rows if r["state"] == "stale")
        expired = sum(1 for r in rows if r["state"] == "expired")
        missing = sum(1 for r in rows if r["state"] == "missing")
        self.header_stat.configure(
            text=f"✅{valid}  ⚠️{stale}  ❌{expired}  —{missing}")

        # 首次构建卡片
        if not self._cards:
            for r in rows:
                self._make_card(r)
        # 更新已有卡片
        for code, r in rows.items() if isinstance(rows, dict) else []:
            pass
        for r in rows:
            self._update_card(r)

    def _make_card(self, row: dict) -> None:
        code = row["code"]
        frame = ctk.CTkFrame(self.scroll, corner_radius=8)
        frame.pack(fill="x", padx=4, pady=4)
        self._cards[code] = frame

        # 行1：图标 + 平台名 + 状态徽章
        line1 = ctk.CTkFrame(frame, fg_color="transparent")
        line1.pack(fill="x", padx=8, pady=(8, 2))
        ctk.CTkLabel(line1, text=ICONS.get(code, "📡"),
                     font=ctk.CTkFont(size=18)).pack(side="left")
        ctk.CTkLabel(line1, text=row["name"],
                     font=ctk.CTkFont(size=14, weight="bold")).pack(side="left", padx=(8, 0))
        self._badges = {}
        badge = ctk.CTkLabel(line1, text="", font=ctk.CTkFont(size=12, weight="bold"),
                             corner_radius=4)
        badge.pack(side="right")
        self._badges[code] = badge

        # 行2：账号 + cookie 信息
        line2 = ctk.CTkLabel(frame, text="", font=ctk.CTkFont(size=11),
                             text_color="#9aa4b2", anchor="w", justify="left")
        line2.pack(fill="x", padx=8, pady=(0, 4))
        self._info_labels = {}
        self._info_labels[code] = line2

        # 行3：按钮
        line3 = ctk.CTkFrame(frame, fg_color="transparent")
        line3.pack(fill="x", padx=8, pady=(2, 8))
        btn_login = ctk.CTkButton(line3, text="📷 扫码登录", height=26,
                                  font=ctk.CTkFont(size=11),
                                  command=lambda c=code: self.do_login(c))
        btn_login.pack(side="left", padx=(0, 4))
        btn_verify = ctk.CTkButton(line3, text="🔍 接口检测", height=26,
                                   font=ctk.CTkFont(size=11),
                                   command=lambda c=code: self.do_verify(c))
        btn_verify.pack(side="left", padx=4)
        btn_del = ctk.CTkButton(line3, text="🗑 删除", height=26, fg_color="#5a2d2d",
                                hover_color="#7a3d3d", font=ctk.CTkFont(size=11),
                                command=lambda c=code: self.do_delete(c))
        btn_del.pack(side="left", padx=4)
        self._buttons[code] = {"login": btn_login, "verify": btn_verify,
                               "delete": btn_del}
        self._update_card(row)

    def _update_card(self, row: dict) -> None:
        code = row["code"]
        if code not in self._cards:
            return
        state = row["state"]
        label, color = STATE_STYLE.get(state, (state, "#6b7280"))
        self._badges[code].configure(text=f"  {label}  ",
                                     fg_color=color, text_color="#ffffff")

        # 信息行
        info_parts = []
        if row.get("has_cookie"):
            if row.get("account", {}).get("name"):
                info_parts.append(f"👤 {row['account']['name']}")
            info_parts.append(f"🍪 {row.get('cookie_count', 0)} 条")
            if row.get("earliest_expiry"):
                info_parts.append(f"⏰ 过期 {row['earliest_expiry']}")
            if row.get("last_verified_at"):
                info_parts.append(f"🕒 {row['last_verified_at'][5:16]}")
            if row.get("verify_message"):
                info_parts.append(f"📡 {row['verify_message']}")
        else:
            info_parts.append("未导入 cookie")
        self._info_labels[code].configure(text="  ·  ".join(info_parts))

        # 按钮可用性
        has = row.get("has_cookie", False)
        self._buttons[code]["verify"].configure(
            state="normal" if has else "disabled",
            fg_color="#2a3a5c" if has else "#333a44")
        self._buttons[code]["delete"].configure(
            state="normal" if has else "disabled",
            fg_color="#5a2d2d" if has else "#333a44")

    # ---------------- 操作 ----------------

    def do_login(self, code: str) -> None:
        self.log(f"[{code}] 开始扫码登录（会弹出浏览器窗口）…")
        cls = REGISTRY[code]
        adapter = cls(channel=None)
        self._buttons[code]["login"].configure(state="disabled", text="扫码中…")

        async def job():
            try:
                return await adapter.login_via_http()
            finally:
                self.after(0, lambda: self._buttons[code]["login"].configure(
                    state="normal", text="📷 扫码登录"))

        TaskRunner(self, job(), on_done=lambda ok: self._login_done(code, ok)).start()

    def _login_done(self, code: str, ok: bool) -> None:
        self.log(f"[{code}] 登录{'成功' if ok else '失败/超时'}。")
        self.refresh_all()

    def do_verify(self, code: str) -> None:
        self.log(f"[{code}] 接口检测 cookie 有效性…")
        self._buttons[code]["verify"].configure(state="disabled", text="检测中…")

        async def job():
            try:
                return await cookie_store.verify_platform(code)
            finally:
                self.after(0, lambda: self._buttons[code]["verify"].configure(
                    state="normal", text="🔍 接口检测"))

        TaskRunner(self, job(), on_done=lambda r: self._verify_done(code, r)).start()

    def _verify_done(self, code: str, row: dict) -> None:
        msg = row.get("verify_message") or row.get("message", "")
        self.log(f"[{code}] 检测结果：{row.get('state')} — {msg}")
        self.refresh_all()

    def do_delete(self, code: str) -> None:
        if cookie_store.delete(code):
            self.log(f"[{code}] cookie 已删除。")
        else:
            self.log(f"[{code}] 没有 cookie。")
        self.refresh_all()

    # ---------------- 发布 ----------------

    def _pick_file(self) -> None:
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            title="选择媒体文件",
            filetypes=[("视频/图片", "*.mp4 *.mov *.avi *.mkv *.jpg *.jpeg *.png"),
                       ("所有文件", "*.*")])
        if path:
            self.file_path_var.set(path)

    def _pick_cover(self) -> None:
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            title="选择封面",
            filetypes=[("图片", "*.jpg *.jpeg *.png"), ("所有文件", "*.*")])
        if path:
            self.cover_path_var.set(path)

    def _do_publish(self) -> None:
        file_path = self.file_path_var.get().strip()
        if not file_path:
            self.log("❌ 请先选择媒体文件。")
            self.tabs.set("📤 发布")
            return
        title = self.title_var.get().strip()
        if not title:
            self.log("❌ 标题不能为空。")
            self.tabs.set("📤 发布")
            return
        selected = [c for c, v in self.platform_checks.items() if v.get()]
        if not selected:
            self.log("❌ 请至少选择一个平台。")
            self.tabs.set("📤 发布")
            return

        # 定时解析
        publish_at = None
        pa = self.publish_at_var.get().strip()
        if pa:
            try:
                publish_at = datetime.fromisoformat(pa.replace(" ", "T"))
            except Exception:  # noqa: BLE001
                self.log("❌ 定时格式错误，示例：2026-08-10 09:00")
                return

        content = Content(
            files=[Path(file_path)],
            title=title,
            description=self.desc_text.get("1.0", "end").strip(),
            tags=[t for t in self.tags_var.get().replace("，", ",").split(",") if t.strip()],
            cover=Path(self.cover_path_var.get().strip()) if self.cover_path_var.get().strip() else None,
            publish_at=publish_at,
        )
        self.log(f"🚀 发布到 {len(selected)} 个平台：{', '.join(selected)}")
        self.tabs.set("📡 日志")

        def log_cb(ev):
            mark = {"upload_progress": "⏫", "upload_done": "✅", "review_state": "🔎",
                    "done": "🎉", "failed": "❌"}.get(ev.kind, "•")
            pct = f" ({int(ev.progress * 100)}%)" if ev.progress is not None else ""
            self.log(f"{mark} [{ev.platform}] {ev.message}{pct}")

        async def job():
            from ..core.progress import PublishContext, set_default_ctx, ConsoleSubscriber
            ctx = PublishContext(task_id="gui-publish", jsonl=False, silent=True)
            ctx.bus.subscribe(lambda ev: self.after(0, lambda: log_cb(ev)))
            set_default_ctx(ctx)
            try:
                results = await publish(content, selected,
                                        concurrent=True,
                                        no_poll=self.no_poll_var.get())
                ok = sum(r.ok for r in results)
                self.log(f"✅ 完成：{ok}/{len(results)}")
                self.refresh_all()
            except Exception as e:  # noqa: BLE001
                self.log(f"❌ 发布异常：{e}")

        TaskRunner(self, job()).start()

    # ---------------- 日志 ----------------

    def log(self, text: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{ts}] {text}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _auto_refresh(self) -> None:
        self.refresh_all()
        self.after(30000, self._auto_refresh)


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    app = MainApp()
    app.mainloop()


if __name__ == "__main__":
    main()