"""发布调度器（仅 HTTP 路线）。

浏览器不再参与发布：本项目的浏览器仅用于「扫码登录导出 cookies」。
所有平台适配器都通过 core.http_base.HttpPlatform.run() 走 HTTP API。
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

from .base import PublishResult
from .content import Content
from .paths import OUTPUT_DIR
from .progress import PublishContext, set_default_ctx
from ..platforms import REGISTRY, display_name, resolve


async def publish(
    content: Content,
    platforms: list[str],
    *,
    auto_publish: bool = False,
    concurrent: bool = True,
    no_poll: bool = False,
) -> list[PublishResult]:
    """向多个平台发布同一份内容（HTTP 路线）。

    auto_publish: 保留参数兼容（HTTP 路线下无意义）
    no_poll: 关闭审核状态轮询
    """
    content.validate()
    codes = [resolve(p) for p in platforms]
    unknown = [c for c in codes if c not in REGISTRY]
    if unknown:
        raise KeyError(f"不支持的平台：{unknown}")

    # 任务级事件总线
    task_id = f"task-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    ctx = PublishContext(task_id=task_id, jsonl=True, silent=False)
    set_default_ctx(ctx)

    def _make_adapter(code: str) -> HttpPlatform:
        cls = REGISTRY[code]
        return cls(
            auto_publish=auto_publish,
            ctx=ctx,
            poll_status_after_submit=not no_poll,
        )

    async def one(code: str) -> PublishResult:
        adapter = _make_adapter(code)
        print(f"[{adapter.name}] 开始…")
        try:
            return await adapter.run(content)
        except Exception as e:  # noqa: BLE001
            return PublishResult(
                platform=adapter.name, ok=False, stage="fatal",
                message=f"{type(e).__name__}: {e}",
                finished_at=datetime.now(),
            )

    if not concurrent:
        results = []
        for code in codes:
            results.append(await one(code))
        _save(content, results)
        return results

    tasks = [asyncio.create_task(one(c)) for c in codes]
    results = await asyncio.gather(*tasks)
    _save(content, results)
    return results


def _save(content: Content, results: list[PublishResult]) -> Path:
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    p = OUTPUT_DIR / f"receipt-{ts}.json"
    p.write_text(
        json.dumps(
            {
                "content": content.to_dict(),
                "results": [r.as_dict() for r in results],
            },
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )
    return p


def summary(results: list[PublishResult]) -> str:
    lines = ["", "发布结果:", "-" * 60]
    for r in results:
        mark = "✅" if r.ok else "❌"
        line = f"{mark} {r.platform:<10} {r.message}"
        if r.extra.get("final_state"):
            line += f"  [状态:{r.extra['final_state']}]"
        if r.url:
            line += f"\n   URL: {r.url}"
        lines.append(line)
    ok = sum(1 for r in results if r.ok)
    lines.append("-" * 60)
    lines.append(f"成功 {ok} / 共 {len(results)}")
    return "\n".join(lines)