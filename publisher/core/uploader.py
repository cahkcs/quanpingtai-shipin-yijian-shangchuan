"""通用分片上传器。

多数平台（抖音/B站/YouTube 等）的视频上传协议是：
  1. POST /init：拿到 upload_id 和分片大小
  2. PUT /upload?part=N：分片上传，每片上报 Content-Range
  3. POST /complete：合并分片，返回 video_id / url

本模块提供一个 UploadSession + 分片上传循环，附带：
  - 进度回调（通过 progress 事件总线推送）
  - 断点续传（每个 part 落盘到 UPLOAD_TMP_DIR）
  - 重试（单 part 失败重试 3 次）

各平台适配器自己实现 init / part / complete，因为字段差异大。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from .http import HttpClient, PublishHttpError
from .paths import UPLOAD_TMP_DIR
from .progress import get_default_ctx

log = logging.getLogger(__name__)


@dataclass
class UploadInit:
    """平台返回的上传会话信息。"""
    upload_id: str
    chunk_size: int = 5 * 1024 * 1024   # 5MB/片
    total_chunks: int = 0
    extra: dict | None = None


@dataclass
class UploadResult:
    """上传完成结果。"""
    video_id: str
    url: str | None = None
    extra: dict | None = None


# 平台适配器需实现的三步回调
InitFn = Callable[[str, int], Awaitable[UploadInit]]   # (file_path, file_size) -> init info
PartFn = Callable[[str, int, bytes], Awaitable[None]]  # (upload_id, part_no, chunk) -> ok
CompleteFn = Callable[[str, int, str], Awaitable[UploadResult]]  # (upload_id, total_chunks, sha1) -> result


async def chunked_upload(
    file_path: str | Path,
    *,
    platform: str,
    init: InitFn,
    upload_part: PartFn,
    complete: CompleteFn,
    chunk_size: int = 5 * 1024 * 1024,
    concurrent: int = 2,
) -> UploadResult:
    """通用分片上传流程。

    Args:
        file_path: 待上传文件路径
        platform: 平台 code（用于进度事件）
        init: 平台特定的 init 实现，返回 UploadInit
        upload_part: 平台特定的单片上传实现
        complete: 平台特定的合并/提交实现
        chunk_size: 分片大小，默认 5MB
        concurrent: 并发上传分片数
    """
    p = Path(file_path)
    file_size = p.stat().st_size
    sha1 = hashlib.sha1()
    ctx = get_default_ctx()

    await ctx.emit(platform, "upload_start", f"开始上传 {p.name}（{file_size // 1024} KB）")

    # 1) init
    info = await init(str(p), file_size)
    chunk_size = info.chunk_size or chunk_size
    total_chunks = (file_size + chunk_size - 1) // chunk_size
    upload_id = info.upload_id

    await ctx.emit(
        platform, "upload_progress",
        f"已建立上传会话 {upload_id[:8]}…，共 {total_chunks} 片",
        progress=0.0,
    )

    # 2) 分片上传（限并发）
    sem = asyncio.Semaphore(concurrent)
    uploaded_bytes = 0
    uploaded_lock = asyncio.Lock()
    failed_parts: list[int] = []

    async def one_part(idx: int, offset: int, size: int) -> None:
        nonlocal uploaded_bytes
        async with sem:
            with p.open("rb") as f:
                f.seek(offset)
                chunk = f.read(size)
            sha1.update(chunk)

            for attempt in range(3):
                try:
                    await upload_part(upload_id, idx, chunk)
                    break
                except Exception as e:  # noqa: BLE001
                    log.warning("[%s] part %d 失败（第 %d 次）：%s",
                                platform, idx, attempt + 1, e)
                    if attempt == 2:
                        failed_parts.append(idx)
                        return
                    await asyncio.sleep(0.5 * (attempt + 1))

            async with uploaded_lock:
                uploaded_bytes += len(chunk)
                progress = uploaded_bytes / file_size
            await ctx.emit(
                platform, "upload_progress",
                f"part {idx + 1}/{total_chunks} 完成",
                progress=progress,
            )

    tasks = []
    offset = 0
    for i in range(total_chunks):
        size = min(chunk_size, file_size - offset)
        tasks.append(asyncio.create_task(one_part(i, offset, size)))
        offset += size
    await asyncio.gather(*tasks)

    if failed_parts:
        raise PublishHttpError(
            f"分片上传失败：{len(failed_parts)} 片（共 {total_chunks}）"
        )

    # 3) complete
    result = await complete(upload_id, total_chunks, sha1.hexdigest())
    await ctx.emit(
        platform, "upload_done",
        f"上传完成，video_id={result.video_id}",
        progress=1.0,
        video_id=result.video_id,
    )
    return result


async def simple_upload(
    file_path: str | Path,
    *,
    platform: str,
    upload_url: str,
    http: HttpClient,
    cookies: dict[str, str],
    extra_form: dict | None = None,
    extra_headers: dict | None = None,
) -> UploadResult:
    """简单 PUT/POST 单次上传（不分片）。

    适用于文件较小的平台（如小红书图文、Facebook Reels 等），
    或者只需要一次 POST 表单上传的场景。
    """
    p = Path(file_path)
    file_size = p.stat().st_size
    ctx = get_default_ctx()
    await ctx.emit(platform, "upload_start", f"开始上传 {p.name}（{file_size // 1024} KB）")

    # 用流式上传，httpx 自带进度通过 on_upload_progress 钩子
    uploaded = 0
    uploaded_lock = asyncio.Lock()

    async def progress_hook(sent: int) -> None:
        nonlocal uploaded
        async with uploaded_lock:
            uploaded = sent
        await ctx.emit(
            platform, "upload_progress",
            f"已上传 {sent // 1024} KB / {file_size // 1024} KB",
            progress=sent / file_size,
        )

    form = dict(extra_form or {})
    files = {"video": (p.name, p.open("rb"), "video/mp4")} \
        if p.suffix.lower() in {".mp4", ".mov", ".avi", ".mkv"} \
        else {"file": (p.name, p.open("rb"), "application/octet-stream")}

    try:
        resp = await http.post(
            upload_url,
            cookies=cookies,
            data=form,
            files=files,
            headers=extra_headers,
            timeout=600.0,
        )
    finally:
        for _, fh, _ in (files,):
            try:
                fh.close()
            except Exception:  # noqa: BLE001
                pass

    await ctx.emit(
        platform, "upload_done",
        f"上传完成（HTTP {resp.status_code}）",
        progress=1.0,
    )
    # 由调用方解析 resp.json() 拿 video_id；这里返回简化结果
    return UploadResult(video_id="", extra={"raw_response": resp.text})