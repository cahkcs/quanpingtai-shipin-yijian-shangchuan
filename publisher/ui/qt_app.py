"""一键多平台发布 - 桌面版（PySide6 / Qt）。

主窗口布局：
  ┌────────────────────────────────────────────────────────┐
  │  顶部工具栏：标题 · 全局账号统计 · 刷新按钮              │
  ├───────────────────────────────┬────────────────────────┤
  │  左侧「账号状态」滚动卡片列表    │  QTabWidget：           │
  │  - 平台名 / 状态徽章           │    📤 发布             │
  │  - 账号 / cookie / 过期信息     │    📊 任务进度          │
  │  - 扫码登录 / 接口检测 / 删除    │    📡 日志             │
  └───────────────────────────────┴────────────────────────┘

设计原则：
  - 统一 QSS 主题：所有控件（按钮/输入框/tab/滚动条/进度条）都定义
    normal / hover / pressed / disabled 完整状态，杜绝"样式莫名其妙"
  - 浏览器只用于扫码登录（弹系统 Chrome/Edge），不参与发布
  - 所有运行时数据重定向到项目目录（E 盘），禁止写 C 盘
"""
from __future__ import annotations

import asyncio
import logging
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

# 打包后 exe 也能找到项目模块
if getattr(sys, "frozen", False):
    _BASE = Path(sys._MEIPASS)  # type: ignore[attr-defined]
else:
    _BASE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_BASE))

# ⚠️ 重要：把所有运行时临时数据重定向到项目目录（E 盘），禁止写 C 盘。
# 原因：1) 用户 C 盘空间紧张；2) Playwright 浏览器内核、pip 缓存、
#   浏览器临时 profile 默认都写 C 盘 %LOCALAPPDATA%/%TEMP%，一次运行
#   可产生数百 MB。这里统一指到 <项目根>/.runtime/ 下。
import os as _os
_RUNTIME = _BASE / ".runtime"
_RUNTIME.mkdir(parents=True, exist_ok=True)
_RUNTIME_TMP = _RUNTIME / "tmp"
_RUNTIME_TMP.mkdir(parents=True, exist_ok=True)
_RUNTIME_PIP = _RUNTIME / "pip-cache"
_RUNTIME_PIP.mkdir(parents=True, exist_ok=True)
# 浏览器内核目录：优先 <root>/.ms-playwright（迁移位置）
_RUNTIME_PW = _BASE / ".ms-playwright"
if not _RUNTIME_PW.exists():
    _RUNTIME_PW = _RUNTIME / "ms-playwright"
_RUNTIME_PW.mkdir(parents=True, exist_ok=True)
_os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_RUNTIME_PW))
_os.environ.setdefault("PIP_CACHE_DIR", str(_RUNTIME_PIP))
_os.environ["TEMP"] = str(_RUNTIME_TMP)
_os.environ["TMP"] = str(_RUNTIME_TMP)

from PySide6.QtCore import Qt, QObject, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QLineEdit, QTextEdit, QCheckBox, QTabWidget,
    QScrollArea, QFrame, QFileDialog, QMessageBox, QSplitter,
    QProgressBar, QComboBox, QSizePolicy, QStackedWidget, QToolButton,
)

from publisher.core import cookies as cookie_store
from publisher.core.content import Content
from publisher.core.runner import publish
from publisher.platforms import REGISTRY

log = logging.getLogger(__name__)

APP_TITLE = "一键多平台发布"
ICONS = {
    "douyin": "🎵", "kuaishou": "⚡", "xiaohongshu": "📕", "shipinhao": "🎬",
    "bilibili": "📺", "zhihu": "💡", "baijiahao": "📰", "toutiao": "📱",
    "youtube": "▶️", "facebook": "👥",
}

# ---------------- 全局 QSS 主题 ----------------
# 每个控件都定义完整的 normal/hover/pressed/focus/disabled 状态，
# 避免 Qt 默认样式在禁用/悬停时"变脸"。

QSS = """
* { font-family: "Microsoft YaHei UI", "PingFang SC", sans-serif; }

QMainWindow, QWidget { background-color: #14181f; color: #e6e8eb; }
QMainWindow { background-color: #14181f; }

/* ---------- 标签 ---------- */
QLabel { background: transparent; color: #e6e8eb; }
QLabel[role="dim"] { color: #8b95a3; font-size: 12px; }
QLabel[role="title"] { font-size: 15px; font-weight: bold; }
QLabel[role="stat"] { font-size: 13px; color: #9aa4b2; }

/* ---------- 按钮：完整状态 ---------- */
QPushButton, QToolButton {
    background-color: #2a323e;
    color: #dbe1e8;
    border: 1px solid #39424f;
    border-radius: 6px;
    padding: 6px 14px;
    font-size: 13px;
}
QPushButton:hover, QToolButton:hover {
    background-color: #37414f;
    border-color: #4a5568;
}
QPushButton:pressed, QToolButton:pressed {
    background-color: #1f2730;
}
QPushButton:disabled, QToolButton:disabled {
    background-color: #232a35;
    color: #5c6672;
    border-color: #2a323e;
}
QPushButton:focus, QToolButton:focus { outline: none; }

/* 主按钮（蓝色） */
QPushButton[class="primary"] {
    background-color: #2f6feb;
    color: white;
    border: none;
    font-weight: bold;
    padding: 8px 22px;
}
QPushButton[class="primary"]:hover { background-color: #4a82f0; }
QPushButton[class="primary"]:pressed { background-color: #235bd0; }
QPushButton[class="primary"]:disabled {
    background-color: #3a4455; color: #7c8798;
}

/* 危险按钮（红） */
QPushButton[class="danger"] {
    background-color: #3d2a2e;
    color: #f0a3a3;
    border-color: #5a3a40;
}
QPushButton[class="danger"]:hover { background-color: #552e36; }
QPushButton[class="danger"]:disabled {
    background-color: #232a35; color: #5c6672; border-color: #2a323e;
}

/* 小按钮（卡片内操作） */
QPushButton[class="mini"] {
    padding: 4px 10px; font-size: 12px;
}

/* ---------- 输入框 ---------- */
QLineEdit, QTextEdit, QComboBox {
    background-color: #1d242e;
    color: #e6e8eb;
    border: 1px solid #39424f;
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 13px;
    selection-background-color: #2f6feb;
}
QLineEdit:focus, QTextEdit:focus, QComboBox:focus {
    border-color: #2f6feb;
}
QLineEdit:disabled, QTextEdit:disabled {
    background-color: #1a2029; color: #5c6672;
}
QLineEdit::placeholder { color: #5c6672; }
QComboBox::drop-down {
    border: none; width: 22px;
}
QComboBox::down-arrow {
    image: none; border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid #8b95a3;
    margin-right: 8px;
}
QComboBox QAbstractItemView {
    background-color: #1d242e; color: #e6e8eb;
    border: 1px solid #39424f;
    selection-background-color: #2f6feb;
    outline: none;
}

/* ---------- 复选框 ---------- */
QCheckBox { color: #c9d1d9; font-size: 13px; spacing: 6px; }
QCheckBox::indicator {
    width: 16px; height: 16px;
    border: 1px solid #39424f; border-radius: 4px;
    background-color: #1d242e;
}
QCheckBox::indicator:checked {
    background-color: #2f6feb; border-color: #2f6feb;
}

/* ---------- Tab ---------- */
QTabWidget::pane {
    border: 1px solid #2a323e;
    border-radius: 8px;
    top: -1px;
    background-color: #14181f;
}
QTabBar { background: transparent; }
QTabBar::tab {
    background: transparent;
    color: #8b95a3;
    padding: 8px 18px;
    margin-right: 4px;
    border: none;
    border-bottom: 2px solid transparent;
    font-size: 13px;
}
QTabBar::tab:hover { color: #dbe1e8; }
QTabBar::tab:selected {
    color: #ffffff;
    border-bottom: 2px solid #2f6feb;
}

/* ---------- 滚动区 ---------- */
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical {
    background: transparent; width: 8px; margin: 2px;
}
QScrollBar::handle:vertical {
    background: #3a4455; border-radius: 4px; min-height: 30px;
}
QScrollBar::handle:vertical:hover { background: #4a5568; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 8px; margin: 2px; }
QScrollBar::handle:horizontal {
    background: #3a4455; border-radius: 4px; min-width: 30px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }

/* ---------- 进度条 ---------- */
QProgressBar {
    background-color: #1d242e;
    border: 1px solid #2a323e;
    border-radius: 4px;
    text-align: center;
    color: #dbe1e8;
    min-height: 10px; max-height: 10px;
    font-size: 9px;
}
QProgressBar::chunk {
    background-color: #2f6feb;
    border-radius: 3px;
}

/* ---------- 卡片 ---------- */
QFrame[class="card"] {
    background-color: #1a212b;
    border: 1px solid #2a323e;
    border-radius: 10px;
}
QFrame[class="card"]:hover { border-color: #39424f; }

/* ---------- 分割条 ---------- */
QSplitter::handle { background-color: #2a323e; width: 2px; }

/* ---------- 消息框 ---------- */
QMessageBox { background-color: #1a212b; }
"""


# ---------------- 后台任务线程 ----------------


def _run_coro(coro, on_done, on_error):
    try:
        result = asyncio.run(coro)
        if on_done:
            on_done(result)
    except Exception as e:  # noqa: BLE001
        if on_error:
            on_error(f"{type(e).__name__}: {e}\n{traceback.format_exc()}")


def start_worker(coro, on_done=None, on_error=None):
    """启动后台线程跑 asyncio 任务。"""
    import threading
    t = threading.Thread(
        target=_run_coro, args=(coro, on_done, on_error), daemon=True,
    )
    t.start()


# ---------------- 工具：状态徽章 ----------------


def make_badge(text: str, color: str) -> QLabel:
    """创建一个圆角状态徽章。"""
    b = QLabel(f"  {text}  ")
    b.setStyleSheet(
        f"padding: 3px 10px; border-radius: 10px; font-size: 12px;"
        f"font-weight: bold; color: white; background-color: {color};")
    return b


def badge_color(state: str) -> str:
    return {
        "valid": "#2fa95f", "stale": "#c8891a", "expired": "#d63b3b",
        "missing": "#5c6672",
    }.get(state, "#5c6672")


# ---------------- 平台卡片 ----------------


class PlatformCard(QFrame):
    """账号状态卡片。"""

    def __init__(self, app: "MainApp", row: dict):
        super().__init__()
        self.setProperty("class", "card")
        self.app = app
        self.code = row["code"]
        self._busy = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        # 行1：图标 + 名称 + 状态徽章
        top = QHBoxLayout()
        icon = QLabel(ICONS.get(self.code, "📡"))
        icon.setStyleSheet("font-size: 20px;")
        name = QLabel(row["name"])
        name.setProperty("role", "title")
        top.addWidget(icon)
        top.addWidget(name)
        top.addStretch()
        self.badge = QLabel()
        top.addWidget(self.badge)
        layout.addLayout(top)

        # 行2：账号 / cookie 信息
        self.info = QLabel("")
        self.info.setProperty("role", "dim")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)

        # 行3：操作按钮
        btns = QHBoxLayout()
        btns.setSpacing(6)
        self.btn_login = QPushButton("📷 扫码登录")
        self.btn_login.setProperty("class", "mini")
        self.btn_verify = QPushButton("🔍 接口检测")
        self.btn_verify.setProperty("class", "mini")
        self.btn_delete = QPushButton("🗑 删除")
        self.btn_delete.setProperty("class", "mini")
        self.btn_delete.setProperty("class", "mini danger")
        for b in (self.btn_login, self.btn_verify, self.btn_delete):
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            btns.addWidget(b)
        layout.addLayout(btns)

        self.btn_login.clicked.connect(lambda: self.app.do_login(self.code))
        self.btn_verify.clicked.connect(lambda: self.app.do_verify(self.code))
        self.btn_delete.clicked.connect(lambda: self.app.do_delete(self.code))

        self.update_row(row)

    def update_row(self, row: dict) -> None:
        state = row["state"]
        label = {
            "valid": "✅ 有效", "stale": "⚠️ 待验证",
            "expired": "❌ 已过期", "missing": "未导入",
        }.get(state, state)
        color = badge_color(state)
        self.badge.setStyleSheet(
            f"padding: 3px 10px; border-radius: 10px; font-size: 12px;"
            f"font-weight: bold; color: white; background-color: {color};")
        self.badge.setText(label)

        parts = []
        if row.get("has_cookie"):
            if row.get("account", {}).get("name"):
                parts.append(f"👤 {row['account']['name']}")
            parts.append(f"🍪 {row.get('cookie_count', 0)} 条")
            if row.get("earliest_expiry"):
                parts.append(f"⏰ {row['earliest_expiry']}")
            if row.get("last_verified_at"):
                parts.append(f"🕒 {row['last_verified_at'][5:16]}")
            if row.get("verify_message"):
                parts.append(f"📡 {row['verify_message']}")
        else:
            parts.append("尚未导入 cookie，点「扫码登录」开始")
        self.info.setText("  ·  ".join(parts))

        has = row.get("has_cookie", False)
        # 只在非 busy 状态下同步 enabled（避免打断正在进行的操作）
        if not self._busy:
            self.btn_verify.setEnabled(has)
            self.btn_delete.setEnabled(has)

    def set_busy(self, busy: bool, busy_label: str = "") -> None:
        """忙碌状态：禁用操作按钮并显示进度文字，恢复时全部还原。"""
        self._busy = busy
        self.btn_login.setEnabled(not busy)
        self.btn_verify.setEnabled(not busy)
        self.btn_delete.setEnabled(not busy)
        if busy:
            if busy_label:
                self.info.setText(busy_label)
        else:
            # 恢复默认信息（重新渲染一行）
            from publisher.core import cookies
            s = cookies.load(self.code)
            if s:
                st = s.status()
                row = {"code": self.code, "has_cookie": True, "state": st["state"],
                       "account": s.account,
                       "cookie_count": len(s.cookies),
                       "earliest_expiry": st.get("earliest_expiry"),
                       "last_verified_at": s.last_verified_at,
                       "verify_message": st.get("message")}
                self.update_row(row)


# ---------------- 任务进度卡片 / 面板 ----------------


class TaskCard(QFrame):
    """单平台任务进度卡片。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("class", "card")
        self.code = ""
        self.setMinimumHeight(110)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(14)

        # 左：缩略图占位
        thumb = QFrame()
        thumb.setFixedSize(120, 68)
        thumb.setStyleSheet("""
            QFrame { background-color: #11151c;
                     border: 1px solid #2a323e; border-radius: 6px; }
        """)
        tl = QVBoxLayout(thumb)
        tl.setContentsMargins(4, 4, 4, 4)
        tl.setAlignment(Qt.AlignCenter)
        self.thumb_icon = QLabel("🎬")
        self.thumb_icon.setStyleSheet("font-size: 24px;")
        self.thumb_label = QLabel("video")
        self.thumb_label.setProperty("role", "dim")
        self.thumb_label.setAlignment(Qt.AlignCenter)
        tl.addWidget(self.thumb_icon)
        tl.addWidget(self.thumb_label)
        outer.addWidget(thumb)

        # 中：标题 + 进度
        mid = QVBoxLayout()
        mid.setSpacing(6)

        # 平台 chip + 账号 + 状态
        meta = QHBoxLayout()
        meta.setSpacing(8)
        self.platform_chip = QLabel("")
        self.platform_chip.setProperty("role", "dim")
        self.account_chip = QLabel("")
        self.account_chip.setProperty("role", "dim")
        meta.addWidget(self.platform_chip)
        meta.addWidget(self.account_chip)
        meta.addStretch()
        self.status_chip = QLabel()
        meta.addWidget(self.status_chip)
        mid.addLayout(meta)

        self.title_label = QLabel("(无标题)")
        self.title_label.setProperty("role", "title")
        self.title_label.setWordWrap(True)
        mid.addWidget(self.title_label)

        # 进度条 + 文字
        progress_row = QHBoxLayout()
        progress_row.setSpacing(10)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setMinimumWidth(200)
        progress_row.addWidget(self.progress, 1)
        self.progress_text = QLabel("等待中…")
        self.progress_text.setProperty("role", "dim")
        self.progress_text.setMinimumWidth(120)
        self.progress_text.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        progress_row.addWidget(self.progress_text)
        mid.addLayout(progress_row)

        outer.addLayout(mid, 1)

        # 右：菜单（暂做占位）
        self.menu_btn = QToolButton()
        self.menu_btn.setText("⋯")
        self.menu_btn.setFixedSize(30, 30)
        self.menu_btn.setAutoRaise(True)
        outer.addWidget(self.menu_btn)

        self.set_status("pending", "", 0)

    def bind(self, code: str, title: str, thumb_label: str = "video",
             account: str = "") -> None:
        self.code = code
        cls = REGISTRY.get(code)
        name = cls.name if cls else code
        self.platform_chip.setText(f"{ICONS.get(code, '📡')} {name}")
        if account:
            self.account_chip.setText(f"/ {account}")
        self.title_label.setText(title or "(无标题)")
        self.thumb_label.setText(thumb_label[:18])

    def set_status(self, key: str, msg: str = "", percent: float | None = None) -> None:
        styles = {
            "pending":   ("⏳ 等待",     "#6b7280"),
            "submit":    ("📝 提交中",   "#2f6feb"),
            "uploading": ("⏫ 上传中",   "#2f6feb"),
            "uploaded":  ("✅ 上传完",   "#2fa95f"),
            "submit_ok": ("✅ 已提交",   "#2fa95f"),
            "reviewing": ("🔎 审核中",   "#c8891a"),
            "approved":  ("🎉 已通过",   "#2fa95f"),
            "failed":    ("❌ 失败",     "#d63b3b"),
        }
        label, color = styles.get(key, ("⏳ 等待", "#6b7280"))
        self.status_chip.setStyleSheet(
            f"padding: 3px 10px; border-radius: 10px; font-size: 12px;"
            f"font-weight: bold; color: white; background-color: {color};")
        self.status_chip.setText(label)
        if percent is not None:
            pct = max(0, min(100, int(percent * 100)))
            self.progress.setValue(pct)
            self.progress_text.setText(f"{pct}% · {msg}" if msg else f"{pct}%")
        elif msg:
            self.progress_text.setText(msg)


class TaskBoard(QWidget):
    """任务进度面板。"""

    def __init__(self, app: "MainApp", parent=None):
        super().__init__(parent)
        self.app = app
        self._groups: dict[str, dict] = {}

        # 顶部：搜索 + 过滤 + 统计
        top = QHBoxLayout()
        top.setSpacing(10)
        self.search = QLineEdit()
        self.search.setPlaceholderText("🔍 搜索标题 / 平台…")
        self.search.setMaximumWidth(220)
        self.search.textChanged.connect(self._apply_filter)
        self.filter_status = QComboBox()
        self.filter_status.addItems(["全部状态", "进行中", "已完成", "失败"])
        self.filter_status.setMaximumWidth(120)
        self.filter_status.currentIndexChanged.connect(self._apply_filter)
        self.stat_label = QLabel("共 0 个发布任务")
        self.stat_label.setProperty("role", "stat")
        top.addWidget(self.search)
        top.addWidget(self.filter_status)
        top.addStretch()
        top.addWidget(self.stat_label)

        # 列表
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.list_host = QWidget()
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(10)
        self.list_layout.addStretch()
        self.scroll.setWidget(self.list_host)

        # 底部
        bottom = QHBoxLayout()
        self.btn_clear = QPushButton("🗑 清空已完成")
        self.btn_clear.setProperty("class", "mini")
        self.btn_clear.clicked.connect(self.clear_done)
        self.btn_export = QPushButton("📤 导出数据")
        self.btn_export.setProperty("class", "primary")
        bottom.addWidget(self.btn_clear)
        bottom.addStretch()
        bottom.addWidget(self.btn_export)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(12)
        root.addLayout(top)
        root.addWidget(self.scroll, 1)
        root.addLayout(bottom)

    # ---------- 任务创建 ----------

    def add_task(self, task_id: str, title: str, codes: list[str],
                 thumb: str = "video") -> None:
        group = {"title": title, "cards": {}}
        for code in codes:
            card = TaskCard()
            card.bind(code, title, thumb_label=thumb,
                      account=self._account_for(code))
            group["cards"][code] = card
            self.list_layout.insertWidget(self.list_layout.count() - 1, card)
        self._groups[task_id] = group
        self._update_stat()
        self._apply_filter()

    def _account_for(self, code: str) -> str:
        s = cookie_store.load(code)
        return (s.account.get("name", "") if s and s.account else "")

    # ---------- 事件驱动 ----------

    def on_event(self, ev) -> None:
        card = self._find_card(ev.platform)
        if card is None:
            return
        kind = ev.kind
        if kind == "login_required":
            card.set_status("submit", ev.message, None)
        elif kind == "login_ok":
            card.set_status("submit", "登录成功，准备上传…", None)
        elif kind == "upload_start":
            card.set_status("uploading", ev.message or "上传中…", 0)
        elif kind == "upload_progress":
            card.set_status("uploading", ev.message, ev.progress or 0)
        elif kind == "upload_done":
            card.set_status("uploaded", "上传完成", 1.0)
        elif kind == "submit_start":
            card.set_status("submit", "提交中…", None)
        elif kind == "submit_done":
            card.set_status("submit_ok", "已提交", 1.0)
        elif kind == "review_state":
            state = (ev.extra or {}).get("state", "")
            if state == "approved":
                card.set_status("approved", ev.message, None)
            elif state == "rejected":
                card.set_status("failed", f"未通过：{ev.message}", None)
            else:
                card.set_status("reviewing", ev.message, None)
        elif kind == "done":
            card.set_status("approved", "🎉 完成", None)
        elif kind == "failed":
            card.set_status("failed", ev.message or "失败", None)
        self._update_stat()

    def _find_card(self, code: str) -> "TaskCard | None":
        for group in self._groups.values():
            if code in group["cards"]:
                return group["cards"][code]
        return None

    def mark_all_done(self, results: list) -> None:
        by_code: dict[str, Any] = {}
        for r in results:
            for code, cls in REGISTRY.items():
                if cls.name == r.platform:
                    by_code[code] = r
                    break
        for group in self._groups.values():
            for code, card in group["cards"].items():
                if code in by_code:
                    r = by_code[code]
                    if r.ok:
                        card.set_status("approved",
                                        "🎉 发布成功" + (f" · {r.url}" if r.url else ""),
                                        None)
                    else:
                        card.set_status("failed",
                                        (f"❌ {r.message[:60]}" if r.message else "❌ 失败"),
                                        None)
        self._update_stat()

    # ---------- 过滤 / 统计 ----------

    def _apply_filter(self) -> None:
        kw = (self.search.text() or "").strip().lower()
        status = self.filter_status.currentText()
        for group in self._groups.values():
            for code, card in group["cards"].items():
                visible = True
                if kw:
                    text = (group["title"] + " " + code + " " +
                            card.platform_chip.text()).lower()
                    if kw not in text:
                        visible = False
                if status != "全部状态" and visible:
                    txt = card.status_chip.text()
                    if status == "进行中" and not any(k in txt for k in
                            ("上传", "提交", "审核", "等待")):
                        visible = False
                    elif status == "已完成" and not any(k in txt for k in ("🎉", "✅")):
                        visible = False
                    elif status == "失败" and "❌" not in txt:
                        visible = False
                card.setVisible(visible)

    def _update_stat(self) -> None:
        groups = len(self._groups)
        total = sum(len(g["cards"]) for g in self._groups.values())
        in_progress = failed = success = 0
        for g in self._groups.values():
            for card in g["cards"].values():
                t = card.status_chip.text()
                if "❌" in t:
                    failed += 1
                elif any(k in t for k in ("🎉", "✅")):
                    success += 1
                elif any(k in t for k in ("上传", "提交", "审核", "等待")):
                    in_progress += 1
        self.stat_label.setText(
            f"共 {groups} 个任务 · {total} 平台 · "
            f"进行中 {in_progress} · 成功 {success} · 失败 {failed}")

    def clear_done(self) -> None:
        to_remove = []
        for tid, group in self._groups.items():
            for code, card in list(group["cards"].items()):
                t = card.status_chip.text()
                if "🎉" in t or "❌" in t:
                    to_remove.append((tid, code, card))
        for tid, code, card in to_remove:
            self.list_layout.removeWidget(card)
            card.deleteLater()
            self._groups[tid]["cards"].pop(code, None)
        for tid in list(self._groups.keys()):
            if not self._groups[tid]["cards"]:
                self._groups.pop(tid, None)
        self._update_stat()


# ---------------- 主窗口 ----------------


class MainApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(1280, 800)
        self.setMinimumSize(1080, 660)
        self._cards: dict[str, PlatformCard] = {}
        self._platform_checks: dict[str, QCheckBox] = {}

        self._build_ui()
        self.refresh_all()
        self._start_auto_refresh()

    # ---------- UI ----------

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 顶部工具栏
        toolbar = QWidget()
        toolbar.setStyleSheet("background-color: #1a212b;"
                              "border-bottom: 1px solid #2a323e;")
        tb = QHBoxLayout(toolbar)
        tb.setContentsMargins(20, 12, 20, 12)
        title = QLabel("🐍 一键多平台发布")
        title.setStyleSheet("font-size: 18px; font-weight: bold;")
        self.header_stat = QLabel("")
        self.header_stat.setProperty("role", "stat")
        self.btn_refresh = QPushButton("🔄 刷新")
        self.btn_refresh.setProperty("class", "mini")
        self.btn_refresh.clicked.connect(self.refresh_all)
        tb.addWidget(title)
        tb.addSpacing(16)
        tb.addWidget(self.header_stat)
        tb.addStretch()
        tb.addWidget(self.btn_refresh)
        root.addWidget(toolbar)

        # 主体分栏
        body = QWidget()
        bl = QHBoxLayout(body)
        bl.setContentsMargins(14, 14, 14, 14)
        bl.setSpacing(14)

        # 左：账号状态
        left = QWidget()
        left.setFixedWidth(400)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(8)
        left_title = QLabel("📱 账号状态")
        left_title.setProperty("role", "title")
        ll.addWidget(left_title)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.cards_host = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_host)
        self.cards_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_layout.setSpacing(10)
        self.cards_layout.addStretch()
        self.scroll.setWidget(self.cards_host)
        ll.addWidget(self.scroll, 1)
        bl.addWidget(left)

        # 右：tabs
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        self.tab_publish = QWidget()
        self.tab_tasks = QWidget()
        self.tab_log = QWidget()
        self.tabs.addTab(self.tab_publish, "📤 发布")
        self.tabs.addTab(self.tab_tasks, "📊 任务进度")
        self.tabs.addTab(self.tab_log, "📡 日志")
        rl.addWidget(self.tabs)
        bl.addWidget(right, 1)

        root.addWidget(body, 1)

        # 任务面板
        self.task_board = TaskBoard(self)
        tl = QVBoxLayout(self.tab_tasks)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(self.task_board)

        self._build_publish_tab()
        self._build_log_tab()

    def _build_publish_tab(self) -> None:
        p = self.tab_publish
        layout = QVBoxLayout(p)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)

        def field_label(text):
            lbl = QLabel(text)
            lbl.setStyleSheet("font-size: 13px; color: #8b95a3;")
            return lbl

        # 媒体文件
        grid.addWidget(field_label("媒体文件"), 0, 0)
        file_row = QHBoxLayout()
        self.file_path = QLineEdit()
        self.file_path.setPlaceholderText("选择视频 / 图片文件路径…")
        file_btn = QPushButton("浏览…")
        file_btn.setProperty("class", "mini")
        file_btn.clicked.connect(self._pick_file)
        file_row.addWidget(self.file_path, 1)
        file_row.addWidget(file_btn)
        grid.addLayout(file_row, 0, 1)

        # 封面
        grid.addWidget(field_label("封面"), 1, 0)
        cover_row = QHBoxLayout()
        self.cover_path = QLineEdit()
        self.cover_path.setPlaceholderText("封面图（可选）")
        cover_btn = QPushButton("浏览…")
        cover_btn.setProperty("class", "mini")
        cover_btn.clicked.connect(self._pick_cover)
        cover_row.addWidget(self.cover_path, 1)
        cover_row.addWidget(cover_btn)
        grid.addLayout(cover_row, 1, 1)

        # 标题
        grid.addWidget(field_label("标题"), 2, 0)
        self.title_edit = QLineEdit()
        grid.addWidget(self.title_edit, 2, 1)

        # 描述
        grid.addWidget(field_label("描述"), 3, 0)
        self.desc_edit = QTextEdit()
        self.desc_edit.setMaximumHeight(90)
        grid.addWidget(self.desc_edit, 3, 1)

        # 标签
        grid.addWidget(field_label("标签"), 4, 0)
        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("逗号分隔，如：摄影, 旅行")
        grid.addWidget(self.tags_edit, 4, 1)

        # 平台
        grid.addWidget(field_label("平台"), 5, 0)
        platforms_w = QWidget()
        pw = QGridLayout(platforms_w)
        pw.setSpacing(6)
        # 检查平台是否实现了 HTTP 发布
        from publisher.core.http_base import HttpPlatform as _HP
        self._platform_ready: dict[str, bool] = {}
        for i, (code, cls) in enumerate(REGISTRY.items()):
            impl = cls.__dict__.get("publish_video_via_http") is not None
            self._platform_ready[code] = impl
            label = f"{ICONS.get(code, '📡')} {cls.name}"
            if not impl:
                label += " ⚠️"
            cb = QCheckBox(label)
            if not impl:
                cb.setToolTip(f"{cls.name} 的 HTTP 发布尚未实现（需要逆向签名），"
                              f"勾选后发布会失败")
            self._platform_checks[code] = cb
            pw.addWidget(cb, i // 3, i % 3)
        grid.addWidget(platforms_w, 5, 1)

        # 定时
        grid.addWidget(field_label("定时"), 6, 0)
        self.publish_at_edit = QLineEdit()
        self.publish_at_edit.setPlaceholderText("留空立即发布；如 2026-08-10 09:00")
        grid.addWidget(self.publish_at_edit, 6, 1)

        layout.addLayout(grid)

        # 底部操作
        bottom = QHBoxLayout()
        self.no_poll_cb = QCheckBox("不轮询审核状态")
        self.post_btn = QPushButton("🚀 开始发布")
        self.post_btn.setProperty("class", "primary")
        self.post_btn.setMinimumHeight(36)
        self.post_btn.clicked.connect(self._do_publish)
        bottom.addWidget(self.no_poll_cb)
        bottom.addStretch()
        bottom.addWidget(self.post_btn)
        layout.addLayout(bottom)
        layout.addStretch()

    def _build_log_tab(self) -> None:
        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setStyleSheet("""
            QTextEdit { background-color: #0d1117; color: #c9d1d9;
                        font-family: Consolas, 'Courier New', monospace;
                        font-size: 12px;
                        border: 1px solid #2a323e; border-radius: 6px; }
        """)
        layout = QVBoxLayout(self.tab_log)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.addWidget(self.log_box)

    # ---------- 刷新 ----------

    def refresh_all(self) -> None:
        rows = cookie_store.status_summary()
        valid = sum(1 for r in rows if r["state"] == "valid")
        stale = sum(1 for r in rows if r["state"] == "stale")
        expired = sum(1 for r in rows if r["state"] == "expired")
        missing = sum(1 for r in rows if r["state"] == "missing")
        self.header_stat.setText(
            f"✅ 有效 {valid}   ⚠️ 待验证 {stale}   "
            f"❌ 已过期 {expired}   — 未导入 {missing}")

        for row in rows:
            code = row["code"]
            if code not in self._cards:
                card = PlatformCard(self, row)
                self.cards_layout.insertWidget(self.cards_layout.count() - 1, card)
                self._cards[code] = card
            else:
                self._cards[code].update_row(row)

    def _start_auto_refresh(self) -> None:
        timer = QTimer(self)
        timer.timeout.connect(self.refresh_all)
        timer.start(30_000)

    # ---------- 操作 ----------

    def do_login(self, code: str) -> None:
        card = self._cards.get(code)
        self.log(f"[{code}] 开始扫码登录（将弹出浏览器窗口）…")
        if card:
            card.set_busy(True, "📷 正在打开浏览器扫码…")
        cls = REGISTRY[code]
        adapter = cls(channel=None)

        def done(ok):
            if card:
                card.set_busy(False)
            self.log(f"[{code}] 登录{'成功' if ok else '失败/超时'}。")
            self.refresh_all()

        def err(msg):
            if card:
                card.set_busy(False)
            self.log(f"[{code}] 登录异常：{msg}")
            self.refresh_all()

        start_worker(adapter.login_via_http(), on_done=done, on_error=err)

    def do_verify(self, code: str) -> None:
        card = self._cards.get(code)
        self.log(f"[{code}] 正在调用平台接口检测 cookie…")
        if card:
            card.set_busy(True, "🔍 正在请求平台接口检测…")

        def done(row):
            if card:
                card.set_busy(False)
            msg = row.get("verify_message") or row.get("message", "")
            state = row.get("state", "unknown")
            self.log(f"[{code}] 检测结果：{state} — {msg}")
            self.refresh_all()

        def err(msg):
            if card:
                card.set_busy(False)
            self.log(f"[{code}] 检测异常：{msg}")
            self.refresh_all()

        start_worker(cookie_store.verify_platform(code), on_done=done, on_error=err)

    def do_delete(self, code: str) -> None:
        if cookie_store.delete(code):
            self.log(f"[{code}] cookie 已删除。")
        else:
            self.log(f"[{code}] 没有 cookie。")
        self.refresh_all()

    # ---------- 发布 ----------

    def _pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择媒体文件", "",
            "媒体文件 (*.mp4 *.mov *.avi *.mkv *.jpg *.jpeg *.png);;所有文件 (*.*)")
        if path:
            self.file_path.setText(path)

    def _pick_cover(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择封面", "", "图片 (*.jpg *.jpeg *.png);;所有文件 (*.*)")
        if path:
            self.cover_path.setText(path)

    def _do_publish(self) -> None:
        file_path = self.file_path.text().strip()
        if not file_path:
            QMessageBox.warning(self, "提示", "请先选择媒体文件。")
            return
        title = self.title_edit.text().strip()
        if not title:
            QMessageBox.warning(self, "提示", "标题不能为空。")
            return
        selected = [c for c, cb in self._platform_checks.items() if cb.isChecked()]
        if not selected:
            QMessageBox.warning(self, "提示", "请至少选择一个平台。")
            return

        # 检测未实现的平台 → 提前拦截，避免"0% 卡住"的困惑
        not_ready = [c for c in selected if not self._platform_ready.get(c, False)]
        if not_ready:
            names = "、".join(REGISTRY[c].name for c in not_ready)
            ret = QMessageBox.warning(
                self, "平台尚未实现 HTTP 发布",
                f"以下平台的 HTTP 发布接口尚未实现（需要逆向签名算法）：\n\n"
                f"  {names}\n\n"
                f"勾选它们发布会直接失败。\n\n"
                f"是否去掉这些平台，只发布已实现的平台？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if ret == QMessageBox.Yes:
                selected = [c for c in selected if c not in not_ready]
                for c in not_ready:
                    self._platform_checks[c].setChecked(False)
                if not selected:
                    QMessageBox.warning(self, "提示", "没有可发布的平台了。")
                    return
            else:
                self.log(f"⚠️ 保留未实现平台：{names}（发布会失败）")

        publish_at = None
        pa = self.publish_at_edit.text().strip()
        if pa:
            try:
                publish_at = datetime.fromisoformat(pa.replace(" ", "T"))
            except Exception:  # noqa: BLE001
                QMessageBox.warning(self, "提示", "定时格式错误，示例：2026-08-10 09:00")
                return

        content = Content(
            files=[Path(file_path)],
            title=title,
            description=self.desc_edit.toPlainText().strip(),
            tags=[t for t in self.tags_edit.text().replace("，", ",").split(",") if t.strip()],
            cover=Path(self.cover_path.text().strip()) if self.cover_path.text().strip() else None,
            publish_at=publish_at,
        )
        self.log(f"🚀 发布到 {len(selected)} 个平台：{', '.join(selected)}")
        self.tabs.setCurrentIndex(1)  # 任务进度
        self.post_btn.setEnabled(False)

        task_id = f"task-{datetime.now().strftime('%H%M%S')}"
        thumb_label = Path(file_path).suffix.lstrip(".") or "video"
        self.task_board.add_task(task_id, title, selected, thumb=thumb_label)

        def log_cb(ev):
            mark = {"upload_progress": "⏫", "upload_done": "✅", "review_state": "🔎",
                    "done": "🎉", "failed": "❌"}.get(ev.kind, "•")
            pct = f" ({int(ev.progress * 100)}%)" if ev.progress is not None else ""
            self.log(f"{mark} [{ev.platform}] {ev.message}{pct}")
            QTimer.singleShot(0, lambda e=ev: self.task_board.on_event(e))

        def job():
            from publisher.core.progress import PublishContext, set_default_ctx
            ctx = PublishContext(task_id=task_id, jsonl=False, silent=True)
            ctx.bus.subscribe(log_cb)
            set_default_ctx(ctx)
            return publish(content, selected, concurrent=True,
                           no_poll=self.no_poll_cb.isChecked())

        def done(results):
            self.post_btn.setEnabled(True)
            QTimer.singleShot(0, lambda r=results: self.task_board.mark_all_done(r))
            ok = sum(r.ok for r in results)
            self.log(f"✅ 完成：{ok}/{len(results)}")
            self.refresh_all()

        def err(msg):
            self.post_btn.setEnabled(True)
            self.log(f"❌ 发布异常：{msg}")

        start_worker(job(), on_done=done, on_error=err)

    # ---------- 日志 ----------

    def log(self, text: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_box.append(f"[{ts}] {text}")


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)
    win = MainApp()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
