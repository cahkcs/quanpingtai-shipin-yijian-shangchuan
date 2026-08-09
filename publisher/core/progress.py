"""进度事件总线。

HTTP Cookie 路线下，适配器发布过程中会产生多种事件：
  - upload_progress  上传进度（已上传字节 / 总字节）
  - upload_done      上传完成（拿到 video_id / upload_id）
  - submit_progress  提交表单进度（步进式日志）
  - review_state     审核状态变化（pending / reviewing / approved / rejected）
  - log              普通日志

事件经由 EventBus 推送。订阅者可以是：
  - CLI TUI（rich Live 面板）
  - WebSocket 推送（未来 web 面板）
  - 落盘到 MONITOR_DIR 下的状态文件
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)


@dataclass
class ProgressEvent:
    """单条进度事件。"""
    platform: str           # 平台 code（如 "douyin"）
    kind: str               # 事件类型（upload_progress / review_state / log / ...）
    message: str = ""       # 描述
    progress: float | None = None   # 0.0 ~ 1.0，进度类事件用
    extra: dict[str, Any] = field(default_factory=dict)
    ts: datetime = field(default_factory=datetime.now)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["ts"] = self.ts.isoformat()
        return d


Subscriber = Callable[[ProgressEvent], Awaitable[None]]


class EventBus:
    """轻量异步事件总线。"""

    def __init__(self) -> None:
        self._subscribers: list[Subscriber] = []

    def subscribe(self, fn: Subscriber) -> None:
        self._subscribers.append(fn)

    def unsubscribe(self, fn: Subscriber) -> None:
        if fn in self._subscribers:
            self._subscribers.remove(fn)

    async def emit(self, event: ProgressEvent) -> None:
        log.debug("[%s] %s: %s", event.platform, event.kind, event.message)
        for fn in list(self._subscribers):
            try:
                await fn(event)
            except Exception as e:  # noqa: BLE001
                log.debug("订阅者处理事件失败：%s", e)


# ---------------- 便捷订阅者 ----------------


class ConsoleSubscriber:
    """把事件打印到控制台（带 emoji 标记）。"""

    KIND_MARK = {
        "upload_start": "📤",
        "upload_progress": "⏫",
        "upload_done": "✅",
        "upload_failed": "❌",
        "submit_start": "📝",
        "submit_done": "✅",
        "review_state": "🔎",
        "log": "💬",
        "done": "🎉",
        "failed": "❌",
    }

    async def __call__(self, event: ProgressEvent) -> None:
        mark = self.KIND_MARK.get(event.kind, "•")
        line = f"  {mark} [{event.platform}] {event.message}"
        if event.progress is not None:
            pct = int(event.progress * 100)
            line += f"  ({pct}%)"
        print(line, flush=True)


class JsonlSubscriber:
    """把事件落盘到 monitor/<platform>-<task_id>.jsonl，便于后续分析或前端拉取。"""

    def __init__(self, path):
        self.path = path

    async def __call__(self, event: ProgressEvent) -> None:
        try:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event.to_dict(), ensure_ascii=False) + "\n")
        except Exception as e:  # noqa: BLE001
            log.debug("写 jsonl 失败：%s", e)


# ---------------- 单次发布的上下文事件总线 ----------------


class PublishContext:
    """一次发布任务的事件上下文。

    runner.publish() 创建，传入每个适配器。适配器用 bus.emit() 推送事件。
    默认带控制台订阅 + 可选的 jsonl 订阅。
    """

    def __init__(self, task_id: str, *, jsonl: bool = True,
                 silent: bool = False) -> None:
        self.task_id = task_id
        self.bus = EventBus()
        self.silent = silent
        if not silent:
            self.bus.subscribe(ConsoleSubscriber())
        if jsonl:
            from .paths import MONITOR_DIR
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            path = MONITOR_DIR / f"{task_id}-{ts}.jsonl"
            self.bus.subscribe(JsonlSubscriber(path))
            self.jsonl_path = path
        else:
            self.jsonl_path = None

    async def emit(self, platform: str, kind: str, message: str = "",
                   progress: float | None = None, **extra) -> None:
        await self.bus.emit(ProgressEvent(
            platform=platform, kind=kind, message=message,
            progress=progress, extra=extra,
        ))


# 便捷全局默认 ctx（适配器无 ctx 时退化用，CLI 模式下由 runner 注入）
_default_ctx: PublishContext | None = None


def set_default_ctx(ctx: PublishContext | None) -> None:
    global _default_ctx
    _default_ctx = ctx


def get_default_ctx() -> PublishContext:
    global _default_ctx
    if _default_ctx is None:
        _default_ctx = PublishContext(task_id="default", jsonl=False)
    return _default_ctx