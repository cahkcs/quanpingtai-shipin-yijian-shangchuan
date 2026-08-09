"""哔哩哔哩创作中心适配器。

HTTP Cookie 路线：
  - wbi 签名：公开算法（见 core/bili_wbi.py）
  - 预上传 → 分片上传 upos → 完成 → 投稿（x/vu/client/add）
  - 审核状态：x/web-interface/view

⚠️ 注意：B站官方对未授权 API 调用有维权历史（bilibili-API-collect
曾因此被律师函关停）。本实现仅供个人学习与个人内容分发，风险自担。
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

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

# 只认头像/用户信息元素；「投稿」「创作中心」文本未登录时也可能渲染
SEL_LOGGED_IN = [
    'div[class*="user-info"] img',
    'img[class*="avatar"]',
    'img[src*="avatar"]',
]
SEL_LOGGED_OUT = [
    'text=扫码登录',
    'text=密码登录',
    'div[class*="login"]',
    'div[class*="qrcode"]',
    'img[class*="qrcode"]',
]
SEL_UPLOAD_INPUT = [
    'input[type="file"][accept*="video"]',
    'input[type="file"]',
]
SEL_UPLOAD_DONE = [
    'text=上传完成',
    'text=重新上传',
    'div[class*="file-name"]',
    'text=已完成',
]
SEL_TITLE = [
    'input[placeholder*="请输入稿件标题"]',
    '.video-title input',
    'input[maxlength="80"]',
    'input[placeholder*="标题"]',
]
SEL_DESC = [
    'div[class*="ql-editor"]',
    '.video-desc div[contenteditable="true"]',
    'div[contenteditable="true"]',
]
SEL_TAG_INPUT = [
    'input[placeholder*="按回车键Enter创建标签"]',
    'input[placeholder*="标签"]',
    '.tag-input input',
]
SEL_PUBLISH = [
    'span:has-text("立即投稿")',
    'button:has-text("立即投稿")',
    'div[class*="submit"] span:has-text("投稿")',
]
# 创作声明下拉（新版 B 站必选，否则无法投稿）
SEL_STATEMENT_TRIGGER = [
    '.bcc-select-input-inner',
    '.bcc-select input',
    'input[placeholder*="创作声明"]',
]
SEL_STATEMENT_OPTION = [
    '.bcc-option:has-text("内容无需标注")',
    'li.bcc-option:has-text("内容无需标注")',
    'text=内容无需标注',
]
# 投稿成功标志
SEL_PUBLISH_OK = [
    'text=投稿成功',
    'text=审核中',
    'text=已投递',
    'text=稿件已提交',
]


class Bilibili(HttpPlatform):
    code = "bilibili"
    name = "哔哩哔哩"
    default_mode = "http"
    home_url = "https://member.bilibili.com/platform/home"
    creator_url = "https://member.bilibili.com/platform/upload/video/frame"
    supports_video = True
    supports_image = False
    # cookie 探测：B站有公开的登录态接口（nav），返回 isLogin
    verify_url = "https://api.bilibili.com/x/web-interface/nav"
    verify_ok_keywords = ("isLogin\":true", "\"isLogin\": true", "bili_status")
    verify_fail_keywords = ("isLogin\":false", "\"isLogin\": false", "code\":-101")
    http_auth_cookie_names = ("SESSDATA", "DedeUserID", "bili_jct")

    http_base_url = "https://member.bilibili.com"
    http_referer = "https://member.bilibili.com/platform/upload/video/frame"
    http_timeout = 60.0

    # ---------- wbi 签名 ----------

    _wbi_keys: tuple[str, str] | None = None

    async def _get_wbi_keys(self, client: "HttpClient",
                            cookies: dict[str, str]) -> tuple[str, str]:
        """从 nav 接口拿 img_key / sub_key（会缓存）。"""
        if self._wbi_keys:
            return self._wbi_keys
        data = await client.get_json(
            "https://api.bilibili.com/x/web-interface/nav", cookies=cookies)
        wbi_img = data["data"]["wbi_img"]
        img_key = wbi_img["img_url"].rsplit("/", 1)[-1].split(".")[0]
        sub_key = wbi_img["sub_url"].rsplit("/", 1)[-1].split(".")[0]
        self._wbi_keys = (img_key, sub_key)
        return self._wbi_keys

    async def _signed_params(self, client: "HttpClient",
                             cookies: dict[str, str],
                             params: dict) -> dict:
        """给参数加 wbi 签名（wts + w_rid）。"""
        from ..core.bili_wbi import enc_wbi
        img_key, sub_key = await self._get_wbi_keys(client, cookies)
        return enc_wbi(dict(params), img_key, sub_key)

    # ---------- 登录态 ----------

    async def is_logged_in_via_http(self) -> bool:
        from ..core import cookies as cs
        s = cs.load(self.code)
        if s is None or not s.cookies:
            return False
        # 需要 SESSDATA + bili_jct（csrf）
        if not (s.value_for("SESSDATA") and s.value_for("bili_jct")):
            return False
        return True

    # ---------- HTTP 发布 ----------

    async def publish_video_via_http(self, c: Content, client: "HttpClient",
                                     cookies: dict[str, str]) -> PublishResult:
        """B站视频投稿完整流程：
        1. 预上传（x/vu/client/add?type=web）拿 upos 上传地址
        2. 分片上传到 upos（带进度回调）
        3. 完成上传
        4. 提交投稿（x/vu/client/add）
        5. 返回 bvid，供审核轮询
        """
        from ..core.progress import get_default_ctx
        from ..core.http import PublishHttpError
        ctx = get_default_ctx()
        file_path = c.video
        file_size = file_path.stat().st_size
        filename = file_path.name
        csrf = cookies.get("bili_jct", "")

        await ctx.emit(self.code, "submit_start",
                       f"开始投稿《{c.title[:30]}》到B站")

        # ---------- 1) 预上传：拿 upos 上传凭证 ----------
        # B站 web 端预上传接口：POST /x/vu/client/add?type=web
        # body: filename / size / profile / copyright 等
        await ctx.emit(self.code, "upload_start",
                       f"预上传 {filename}（{file_size // 1024 // 1024} MB）", 0)
        pre_params = await self._signed_params(client, cookies, {
            "type": "web",
            "filename": filename,
            "size": file_size,
            "profile": "ugcfr/pc2022",
            "copyright": 1,      # 1=原创
            "buvid": cookies.get("buvid3", ""),
        })
        pre = await client.post_json(
            "https://member.bilibili.com/x/vu/client/add",
            json_body=pre_params,
            cookies=cookies,
            headers={"Origin": "https://member.bilibili.com"},
        )
        if pre.get("code") != 0:
            raise PublishHttpError(f"预上传失败：{pre.get('message')} ({pre.get('code')})")
        pre_data = pre.get("data", {})
        upload_url = pre_data.get("upos_uri", "").replace("upos://", "https://")
        upload_id = pre_data.get("upload_id", "")
        if not upload_url or not upload_id:
            raise PublishHttpError(f"预上传响应缺字段：{pre_data}")
        await ctx.emit(self.code, "upload_start",
                       f"已获取上传凭证 upload_id={upload_id[:12]}…", 0.01)

        # ---------- 2) 分片上传到 upos ----------
        # upos 分片：POST <upload_url>?partNumber=N&uploadId=ID&type=web
        # 与抖音不同，B站 upos 直接用 PUT 分片（Content-Range）
        chunk_size = 4 * 1024 * 1024   # 4MB
        uploaded = 0
        part = 1
        with file_path.open("rb") as f:
            while uploaded < file_size:
                f.seek(uploaded)
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                resp = await client.put(
                    upload_url,
                    params={
                        "partNumber": part,
                        "uploadId": upload_id,
                        "type": "web",
                    },
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Content-Length": str(len(chunk)),
                        "X-Upos-Should-Concat": "1",
                    },
                    content=chunk,
                    cookies=cookies,
                    timeout=120,
                )
                if resp.status_code != 200:
                    raise PublishHttpError(
                        f"分片 {part} 上传失败：HTTP {resp.status_code} {resp.text[:200]}")
                uploaded += len(chunk)
                part += 1
                await ctx.emit(self.code, "upload_progress",
                               f"分片 {part - 1} 完成 · {uploaded // 1024 // 1024} MB / {file_size // 1024 // 1024} MB",
                               uploaded / file_size)

        # ---------- 3) 完成上传 ----------
        # 拼接上传的各个 part：POST <upload_url>?output=json&profile=ugcfr/pc2022
        # body 为 parts 数组 JSON
        await ctx.emit(self.code, "upload_done", "分片全部上传完成，提交服务端合并…", 0.98)
        done_params = {
            "output": "json",
            "profile": "ugcfr/pc2022",
            "uploads": json.dumps([i for i in range(1, part)]),
        }
        done_resp = await client.post(
            upload_url,
            params=done_params,
            cookies=cookies,
            headers={"Origin": "https://member.bilibili.com"},
            timeout=120,
        )
        if done_resp.status_code not in (200, 201):
            raise PublishHttpError(
                f"完成上传失败：HTTP {done_resp.status_code} {done_resp.text[:200]}")

        # ---------- 4) 提交投稿 ----------
        await ctx.emit(self.code, "submit_progress", "正在提交稿件信息…")
        submit_params = await self._signed_params(client, cookies, {
            "type": "web",
            "copyright": 1,           # 原创
            "title": c.title[:80],
            "desc": c.description.strip()[:1000] or c.title,
            "tag": ",".join(c.tags[:10]) if c.tags else "",
            "tid": 171,               # 分区：171=生活(默认)，可按需改
            "cover": "",              # 空 = 自动
            "recreate": "-1",
            "videos": json.dumps([{
                "filename": pre_data.get("filename", ""),
                "title": c.title[:80],
                "desc": c.description.strip()[:1000] or c.title,
            }]),
        })
        submit = await client.post_json(
            "https://member.bilibili.com/x/vu/client/add",
            json_body=submit_params,
            cookies=cookies,
            headers={"Origin": "https://member.bilibili.com"},
        )
        if submit.get("code") != 0:
            raise PublishHttpError(f"投稿失败：{submit.get('message')} ({submit.get('code')})")
        bvid = submit.get("data", {}).get("bvid", "")
        url = f"https://www.bilibili.com/video/{bvid}" if bvid else None

        await ctx.emit(self.code, "submit_done",
                       f"投稿成功 bvid={bvid}", 1.0, bvid=bvid)
        result = PublishResult(platform=self.name, ok=True)
        result.stage = "submitted"
        result.message = f"已投稿（bvid={bvid}）"
        result.url = url
        result.extra = {"video_id": bvid}
        return result

    async def check_status_via_http(self, video_id: str, client: "HttpClient",
                                    cookies: dict[str, str]) -> dict[str, Any]:
        """查询稿件审核状态。

        接口：GET https://api.bilibili.com/x/web-interface/view?bvid=...
        state: 1=通过(已发布) 0=未通过 2-5=审核中
        """
        try:
            data = await client.get_json(
                "https://api.bilibili.com/x/web-interface/view",
                params={"bvid": video_id},
                cookies=cookies,
            )
            state = data.get("data", {}).get("state", -1)
            # state: 1 通过；0 未通过；2/3/4/5 审核中
            if state == 1:
                return {"state": "approved", "message": "审核通过，已发布",
                        "url": f"https://www.bilibili.com/video/{video_id}"}
            if state == 0:
                return {"state": "rejected", "message": "审核未通过",
                        "url": None}
            if state in (-2, -1):
                return {"state": "rejected", "message": f"稿件不可见（state={state}）",
                        "url": None}
            return {"state": "reviewing", "message": f"审核中（state={state}）",
                    "url": None}
        except Exception as e:  # noqa: BLE001
            return {"state": "unknown", "message": f"查询失败：{type(e).__name__}",
                    "url": None}

