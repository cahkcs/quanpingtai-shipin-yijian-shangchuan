"""Web 面板（FastAPI + Jinja2 + WebSocket）。

启动：pub web [--host 127.0.0.1] [--port 8765]

功能：
  - 主页：所有平台账号状态 + cookie 过期信息 + 一键扫码导入 / 删除
  - 发布表单：填标题 / 简介 / 选平台 / 上传视频
  - WebSocket：实时推送上传进度 + 审核状态
  - 历史回执：data/output/receipt-*.json
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import (
    FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import cookies as cookie_store
from .content import Content
from .paths import OUTPUT_DIR, MONITOR_DIR, UPLOAD_TMP_DIR
from .progress import (
    ConsoleSubscriber, EventBus, ProgressEvent, PublishContext, set_default_ctx,
)
from .runner import publish
from ..platforms import REGISTRY, resolve

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
WEB_DIR = ROOT / "web"


# ---------------- WebSocket 集中器 ----------------


class WSManager:
    """管理所有 WebSocket 连接 + 广播事件。"""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def broadcast(self, event: ProgressEvent) -> None:
        if not self._clients:
            return
        data = event.to_dict()
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(data)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)


ws_manager = WSManager()


class WSSubscriber:
    """把 ProgressEvent 转发给所有 WebSocket 客户端。"""

    async def __call__(self, event: ProgressEvent) -> None:
        await ws_manager.broadcast(event)


# ---------------- 后台任务管理 ----------------


_task_registry: dict[str, asyncio.Task] = {}


def track_task(task_id: str, task: asyncio.Task) -> None:
    _task_registry[task_id] = task


def is_task_running(task_id: str) -> bool:
    t = _task_registry.get(task_id)
    return t is not None and not t.done()


# ---------------- FastAPI App ----------------


def create_app() -> FastAPI:
    app = FastAPI(title="一键多平台发布 - Web 面板")
    app.state.ws_manager = ws_manager

    if WEB_DIR.exists():
        app.mount(
            "/static",
            StaticFiles(directory=str(WEB_DIR / "static")),
            name="static",
        )

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        return HTMLResponse((WEB_DIR / "templates" / "index.html").read_text(
            encoding="utf-8",
        ))

    # ---------- API: 平台状态 ----------

    @app.get("/api/platforms")
    async def api_platforms() -> JSONResponse:
        return JSONResponse(cookie_store.status_summary())

    @app.get("/api/platforms/{code}")
    async def api_platform(code: str) -> JSONResponse:
        s = cookie_store.load(code)
        if s is None:
            return JSONResponse({"code": code, "has_cookie": False, "state": "missing"})
        st = s.status()
        st["cookies"] = [
            {
                "name": c.name, "domain": c.domain, "path": c.path,
                "expires_at": c.expires_at(), "expires": c.expires,
                "http_only": c.http_only, "secure": c.secure,
            }
            for c in s.cookies
        ]
        return JSONResponse(st)

    # ---------- API: cookie 管理 ----------

    @app.delete("/api/cookies/{code}")
    async def api_delete_cookie(code: str) -> JSONResponse:
        if cookie_store.delete(code):
            return JSONResponse({"ok": True})
        return JSONResponse({"ok": False, "message": "没有 cookie"}, status_code=404)

    @app.post("/api/cookies/import/{code}")
    async def api_import_cookie(code: str, file: UploadFile = File(...)) -> JSONResponse:
        # 把上传文件存到临时目录
        tmp = UPLOAD_TMP_DIR / f"{code}-{uuid.uuid4().hex}.json"
        with tmp.open("wb") as f:
            shutil.copyfileobj(file.file, f)
        try:
            ok = cookie_store.import_from_file(code, tmp)
            return JSONResponse({"ok": ok})
        finally:
            tmp.unlink(missing_ok=True)

    @app.post("/api/cookies/login/{code}")
    async def api_login_cookie(code: str) -> JSONResponse:
        """触发浏览器扫码登录。"""
        if code not in REGISTRY:
            return JSONResponse({"ok": False, "message": "未知平台"}, status_code=400)
        if is_task_running(f"login:{code}"):
            return JSONResponse({"ok": False, "message": "该平台正在登录中"}, status_code=409)
        task_id = f"login:{code}"

        adapter = REGISTRY[code]()
        ctx = PublishContext(task_id=task_id, jsonl=True, silent=False)
        ctx.bus.subscribe(WSSubscriber())  # WebSocket 实时转发
        set_default_ctx(ctx)

        async def run_login():
            try:
                await adapter.login_via_http()
            except Exception as e:  # noqa: BLE001
                await ctx.emit(code, "failed", f"登录失败：{e}")
            finally:
                await ctx.emit(code, "done", "登录任务结束")

        task = asyncio.create_task(run_login())
        track_task(task_id, task)
        return JSONResponse({"ok": True, "task_id": task_id})

    @app.post("/api/verify/{code}")
    async def api_verify(code: str) -> JSONResponse:
        """重新 ping 平台，确认 cookie 仍然有效。"""
        if code not in REGISTRY:
            return JSONResponse({"ok": False, "message": "未知平台"}, status_code=400)
        adapter = REGISTRY[code]()
        ok = await adapter.is_logged_in_via_http()
        if ok:
            cookie_store.mark_verified(code)
        return JSONResponse({"ok": ok})

    # ---------- API: 发布 ----------

    @app.post("/api/post")
    async def api_post(
        file: UploadFile = File(...),
        title: str = Form(...),
        description: str = Form(""),
        tags: str = Form(""),
        publish_at: str = Form(""),
        cover: UploadFile | None = File(None),
        platforms: str = Form(...),
        no_poll: str = Form("false"),
    ) -> JSONResponse:
        """提交发布任务，返回 task_id 让前端监听 WebSocket。"""
        # 保存视频
        tmp_video = UPLOAD_TMP_DIR / f"video-{uuid.uuid4().hex}-{file.filename}"
        with tmp_video.open("wb") as f:
            shutil.copyfileobj(file.file, f)

        cover_path = None
        if cover and cover.filename:
            cover_path = UPLOAD_TMP_DIR / f"cover-{uuid.uuid4().hex}-{cover.filename}"
            with cover_path.open("wb") as f:
                shutil.copyfileobj(cover.file, f)

        # 构造 Content
        platform_list = [p.strip() for p in platforms.split(",") if p.strip()]
        try:
            content = Content(
                files=[tmp_video],
                title=title,
                description=description,
                tags=[t for t in tags.replace("，", ",").split(",") if t.strip()],
                cover=cover_path,
                publish_at=datetime.fromisoformat(publish_at) if publish_at else None,
            )
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "message": f"内容构造失败：{e}"},
                                status_code=400)

        # 创建 ctx（含 WebSocket 订阅）
        task_id = f"post-{uuid.uuid4().hex[:8]}"
        ctx = PublishContext(task_id=task_id, jsonl=True, silent=False)
        ctx.bus.subscribe(WSSubscriber())
        set_default_ctx(ctx)

        async def run_post():
            try:
                results = await publish(
                    content, platform_list,
                    concurrent=True, no_poll=(no_poll.lower() == "true"),
                )
                # 终态事件
                ok_all = all(r.ok for r in results)
                await ctx.emit("summary", "done" if ok_all else "failed",
                               f"发布完成：{sum(r.ok for r in results)}/{len(results)}")
            except Exception as e:  # noqa: BLE001
                await ctx.emit("summary", "failed", f"发布异常：{e}")
            finally:
                # 清理临时文件（发布成功后保留 cover 引用方便用户查看）
                tmp_video.unlink(missing_ok=True)
                if cover_path:
                    cover_path.unlink(missing_ok=True)

        task = asyncio.create_task(run_post())
        track_task(task_id, task)
        return JSONResponse({"ok": True, "task_id": task_id})

    # ---------- API: 历史 ----------

    @app.get("/api/receipts")
    async def api_receipts() -> JSONResponse:
        files = sorted(OUTPUT_DIR.glob("receipt-*.json"), reverse=True)
        items = []
        for f in files[:20]:
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                d["_file"] = f.name
                items.append(d)
            except Exception:  # noqa: BLE001
                continue
        return JSONResponse(items)

    @app.get("/api/monitor")
    async def api_monitor(task_id: str | None = None) -> JSONResponse:
        """读 monitor jsonl 文件。task_id 留空则列最近一个。"""
        files = sorted(MONITOR_DIR.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        target = None
        if task_id:
            for f in files:
                if task_id in f.name:
                    target = f
                    break
        else:
            target = files[0] if files else None
        if target is None:
            return JSONResponse({"events": []})
        events = []
        with target.open("r", encoding="utf-8") as fp:
            for line in fp:
                try:
                    events.append(json.loads(line))
                except Exception:  # noqa: BLE001
                    continue
        return JSONResponse({"file": target.name, "events": events})

    # ---------- WebSocket ----------

    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket):
        await ws_manager.connect(websocket)
        try:
            # 启动时推送当前状态
            await websocket.send_json({
                "platform": "system", "kind": "hello",
                "message": "WebSocket 已连接",
                "ts": datetime.now().isoformat(),
            })
            while True:
                # 保持连接（前端不会发消息，仅接收）
                try:
                    await asyncio.wait_for(websocket.receive_text(), timeout=30)
                except asyncio.TimeoutError:
                    # 心跳
                    try:
                        await websocket.send_json({"kind": "heartbeat"})
                    except Exception:  # noqa: BLE001
                        break
        except WebSocketDisconnect:
            pass
        finally:
            ws_manager.disconnect(websocket)

    return app


# ---------------- 入口 ----------------


def run(host: str = "127.0.0.1", port: int = 8765) -> None:
    """启动 Web 面板。"""
    import uvicorn
    app = create_app()
    print(f"\n  🚀 Web 面板已启动: http://{host}:{port}\n")
    uvicorn.run(app, host=host, port=port, log_level="info")