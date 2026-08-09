"""审核状态轮询器。

发布提交后，平台通常需要走一个审核流程：
  - 抖音：发布后立即可见（但有内容审核队列）
  - 小红书：审核中 → 已发布/未通过
  - B站：审核中 → 已发布/未通过
  - 头条：待审核/审核中 → 已发布
  - 百家号：审核中 → 已发布

不同平台的「状态查询接口」差异很大：
  - 抖音创作中心有 /aweme/v1/creator/data/item/manage/...
  - 小红书创作中心有 /api/sns/v1/creator/note/user/posted
  - B站 studio 有 /api/creator/article/list 等

各平台适配器自己实现 check_status() 函数，本模块只负责：
  - 统一轮询调度
  - 状态变更事件推送
  - 退出条件（达到终态 / 超时）
  - 落盘到 MONITOR_DIR
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Awaitable, Callable

from .progress import get_default_ctx

log = logging.getLogger(__name__)


class ReviewState(str, Enum):
    PENDING = "pending"            # 待提交/审核队列中
    REVIEWING = "reviewing"        # 审核中
    APPROVED = "approved"          # 已通过/已发布
    REJECTED = "rejected"          # 未通过
    UNKNOWN = "unknown"            # 未知


# 终态（不再轮询）
TERMINAL = {ReviewState.APPROVED, ReviewState.REJECTED}


# 平台适配器需实现的 check_status
# (video_id) -> {"state": ReviewState, "message": str, "url": str|None, "raw": ...}
CheckStatusFn = Callable[[str], Awaitable[dict]]


@dataclass
class MonitorResult:
    platform: str
    video_id: str
    final_state: ReviewState
    message: str = ""
    url: str | None = None
    elapsed_seconds: float = 0.0


async def poll_status(
    platform: str,
    video_id: str,
    check: CheckStatusFn,
    *,
    poll_every: float = 30.0,
    max_wait: float = 3600.0,
    auto_stop_on_terminal: bool = True,
) -> MonitorResult:
    """轮询审核状态。

    Args:
        platform: 平台 code
        video_id: 平台返回的视频 ID
        check: 平台特定的查询实现
        poll_every: 轮询间隔（秒）
        max_wait: 最大等待（秒）
        auto_stop_on_terminal: 达到终态自动停止
    """
    ctx = get_default_ctx()
    await ctx.emit(platform, "review_state",
                   f"开始轮询审核状态 video_id={video_id}")

    start = datetime.now()
    last_state: ReviewState | None = None
    last_url: str | None = None
    last_message: str = ""
    elapsed = 0.0

    while elapsed < max_wait:
        try:
            r = await check(video_id)
            state = ReviewState(r.get("state", "unknown"))
            message = r.get("message", "")
            url = r.get("url")
        except Exception as e:  # noqa: BLE001
            log.debug("[%s] 查询审核状态失败：%s", platform, e)
            state = ReviewState.UNKNOWN
            message = f"查询失败：{e}"
            url = None

        # 状态变化才推送事件
        if state != last_state or message != last_message:
            await ctx.emit(
                platform, "review_state",
                f"状态: {state.value}（{message}）",
                state=state.value,
                url=url,
            )
            last_state = state
            last_url = url
            last_message = message

        if auto_stop_on_terminal and state in TERMINAL:
            return MonitorResult(
                platform=platform, video_id=video_id,
                final_state=state, message=message, url=url,
                elapsed_seconds=(datetime.now() - start).total_seconds(),
            )

        await asyncio.sleep(poll_every)
        elapsed = (datetime.now() - start).total_seconds()

    await ctx.emit(platform, "review_state",
                   f"达到最大等待 {max_wait}s，停止轮询",
                   state=last_state.value if last_state else "unknown")
    return MonitorResult(
        platform=platform, video_id=video_id,
        final_state=last_state or ReviewState.UNKNOWN,
        message=f"超时（{int(elapsed)}s）：{last_message}",
        url=last_url,
        elapsed_seconds=elapsed,
    )