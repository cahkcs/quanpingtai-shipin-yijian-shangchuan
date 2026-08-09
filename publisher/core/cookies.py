"""Cookie 存储、过期判断、导入。

每个平台的 cookie 存在 data/cookies/<platform>.json：
{
  "platform": "douyin",
  "updated_at": "2026-08-09T16:30:00",        # 导入时间
  "last_verified_at": "2026-08-09T16:32:00",  # 最近一次验证可用
  "source": "browser" | "file" | "oauth",     # 导入来源
  "account": {"name": "...", "avatar": "..."}, # 可选：登录后抓取
  "cookies": [
    {"name": "sessionid", "value": "...", "domain": ".douyin.com",
     "path": "/", "expires": 1234567890, "httpOnly": true, "secure": false},
    ...
  ]
}

「过期」判定：
  - 任何 cookie 的 expires < 当前时间 → 已过期
  - expires == -1 / None → 会话 cookie（关闭浏览器就失效）
  - 所有 cookie 都没设 expires → 显示「无过期时间，可能短期有效」
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .paths import COOKIE_DIR

# 注意：不要在这里 `from ..platforms import REGISTRY`——
# platforms/__init__ -> http_base -> http -> cookies 会形成循环导入。
# REGISTRY 只在需要时于函数内延迟导入。

log = logging.getLogger(__name__)


@dataclass
class CookieEntry:
    """单条 cookie。"""
    name: str
    value: str
    domain: str = ""
    path: str = "/"
    expires: float | None = None          # Unix timestamp（None = 会话 cookie）
    http_only: bool = False
    secure: bool = False
    same_site: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "CookieEntry":
        # Playwright/浏览器导出的「会话 cookie」expires 为 -1（或 0），
        # 表示关闭浏览器即失效，并非已过期。归一为 None。
        exp = d.get("expires")
        if exp is not None and (isinstance(exp, (int, float)) and exp <= 0):
            exp = None
        return cls(
            name=d.get("name", ""),
            value=d.get("value", ""),
            domain=d.get("domain", ""),
            path=d.get("path", "/"),
            expires=exp,
            http_only=d.get("httpOnly", d.get("http_only", False)),
            secure=d.get("secure", False),
            same_site=d.get("sameSite", d.get("same_site", "")),
        )

    def is_expired(self) -> bool | None:
        """None 表示「无 expires，会话 cookie，可能短期有效」。"""
        if self.expires is None:
            return None
        return self.expires < time.time()

    def expires_at(self) -> str:
        if self.expires is None:
            return "会话"
        try:
            return datetime.fromtimestamp(self.expires).strftime("%Y-%m-%d %H:%M")
        except Exception:  # noqa: BLE001
            return "-"


@dataclass
class CookieStore:
    platform: str
    cookies: list[CookieEntry] = field(default_factory=list)
    updated_at: str = ""
    last_verified_at: str = ""
    source: str = ""
    account: dict[str, Any] = field(default_factory=dict)

    # ---------- 基础查询 ----------

    def as_requests_cookies(self) -> dict[str, str]:
        return {c.name: c.value for c in self.cookies if c.value}

    def value_for(self, name: str) -> str | None:
        for c in self.cookies:
            if c.name == name:
                return c.value
        return None

    # ---------- 过期判断 ----------

    def status(self) -> dict[str, Any]:
        """返回详细状态：valid / expired / stale。

        判定规则：
          - 任一 cookie 已过期 → expired
          - 有 cookie 是会话（expires=None）且没 last_verified_at → stale
          - last_verified_at 距今 > 24h → stale（建议重新验证）
          - 其他 → valid
        """
        expired = []
        session_count = 0
        persistent_count = 0
        earliest_expiry: float | None = None
        for c in self.cookies:
            r = c.is_expired()
            if r is True:
                expired.append(c.name)
            elif r is None:
                session_count += 1
            else:
                persistent_count += 1
                if earliest_expiry is None or c.expires < earliest_expiry:
                    earliest_expiry = c.expires

        # 判定
        if expired:
            state = "expired"
            message = f"已过期：{', '.join(expired[:3])}"
        elif not self.cookies:
            state = "missing"
            message = "无 cookie"
        elif session_count == len(self.cookies):
            state = "stale"
            message = "全部为会话 cookie（浏览器关闭即失效）"
        elif session_count > 0 and persistent_count == 0:
            state = "stale"
            message = "全部为会话 cookie"
        elif self.last_verified_at:
            try:
                lv = datetime.fromisoformat(self.last_verified_at)
                age_hours = (datetime.now() - lv).total_seconds() / 3600
                if age_hours > 48:
                    state = "stale"
                    message = f"上次验证 {int(age_hours)} 小时前，建议重新验证"
                else:
                    state = "valid"
                    message = f"有效（{int(age_hours)}h 前验证）"
            except Exception:  # noqa: BLE001
                state = "valid"
                message = "有效"
        else:
            state = "valid"
            message = "有效（未验证）"

        earliest_str = (
            datetime.fromtimestamp(earliest_expiry).strftime("%Y-%m-%d %H:%M")
            if earliest_expiry else None
        )

        return {
            "platform": self.platform,
            "state": state,
            "message": message,
            "cookie_count": len(self.cookies),
            "session_count": session_count,
            "persistent_count": persistent_count,
            "earliest_expiry": earliest_str,
            "earliest_expiry_ts": earliest_expiry,
            "updated_at": self.updated_at,
            "last_verified_at": self.last_verified_at,
            "source": self.source,
            "account": self.account,
            "expired_cookies": expired,
        }


# ---------------- 落盘 / 读取 ----------------


def cookie_path(platform: str) -> Path:
    p = COOKIE_DIR / f"{platform}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def load(platform: str) -> CookieStore | None:
    p = cookie_path(platform)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        cs = CookieStore(
            platform=data.get("platform", platform),
            updated_at=data.get("updated_at", ""),
            last_verified_at=data.get("last_verified_at", ""),
            source=data.get("source", ""),
            account=data.get("account", {}),
        )
        cs.cookies = [CookieEntry.from_dict(c) for c in data.get("cookies", [])]
        return cs
    except Exception as e:  # noqa: BLE001
        log.warning("读取 cookie 失败 %s: %s", p, e)
        return None


def save(store: CookieStore) -> Path:
    p = cookie_path(store.platform)
    if not store.updated_at:
        store.updated_at = datetime.now().isoformat(timespec="seconds")
    p.write_text(
        json.dumps(
            {
                "platform": store.platform,
                "updated_at": store.updated_at,
                "last_verified_at": store.last_verified_at,
                "source": store.source,
                "account": store.account,
                "cookies": [
                    {
                        "name": c.name, "value": c.value,
                        "domain": c.domain, "path": c.path,
                        "expires": c.expires,
                        "httpOnly": c.http_only, "secure": c.secure,
                        "sameSite": c.same_site,
                    }
                    for c in store.cookies
                ],
            },
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )
    return p


def mark_verified(platform: str) -> None:
    s = load(platform)
    if s is None:
        return
    s.last_verified_at = datetime.now().isoformat(timespec="seconds")
    save(s)


def delete(platform: str) -> bool:
    p = cookie_path(platform)
    if p.exists():
        p.unlink()
        return True
    return False


def list_all() -> dict[str, CookieStore | None]:
    from ..platforms import REGISTRY
    return {code: load(code) for code in REGISTRY}

# ---------------- 导入 ----------------


def import_from_file(platform: str, path: str | Path) -> bool:
    """从外部文件导入（浏览器扩展 EditThisCookie / Cookie-Editor 导出格式）。

    支持多种 JSON 格式：
      - EditThisCookie 数组：[{name, value, domain, ...}, ...]
      - 我们的格式：{platform, cookies: [...]}
      - Playwright storage_state：{cookies: [...]}
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    cookies = _normalize_cookies(raw)
    if not cookies:
        return False

    store = CookieStore(
        platform=platform,
        cookies=[CookieEntry.from_dict(c) for c in cookies],
        updated_at=datetime.now().isoformat(timespec="seconds"),
        source="file",
    )
    save(store)
    return True


def import_from_playwright(platform: str, storage_state: dict) -> bool:
    """导入 Playwright 导出的 storage_state.cookies。"""
    cookies = storage_state.get("cookies", [])
    if not cookies:
        return False
    store = CookieStore(
        platform=platform,
        cookies=[CookieEntry.from_dict(c) for c in cookies],
        updated_at=datetime.now().isoformat(timespec="seconds"),
        source="browser",
    )
    save(store)
    return True


def _normalize_cookies(raw: Any) -> list[dict]:
    """把各种格式的 cookie 数据归一化成统一列表。"""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        if "cookies" in raw and isinstance(raw["cookies"], list):
            return raw["cookies"]
        # 一些扩展导出是 {"name": "value", ...} 形式
        return [{"name": k, "value": v} for k, v in raw.items()]
    return []


# ---------------- 浏览器扫码导出 cookies ----------------


async def import_from_browser(
    platform: str,
    home_url: str,
    *,
    wait_seconds: int = 300,
    channel: str | None = None,
    on_progress=None,
) -> bool:
    """打开浏览器，让用户扫码登录，从 profile 导出 cookies 到 data/cookies/<platform>.json。

    这是浏览器在本项目里的唯一作用。
    """
    from playwright.async_api import async_playwright
    from .paths import PROFILE_DIR

    # ⚠️ 重定向运行时数据到项目目录（E 盘），禁止写 C 盘：
    #   - 浏览器内核路径 PLAYWRIGHT_BROWSERS_PATH
    #   - 临时目录 TEMP/TMP（浏览器启动时创建的临时 profile 会写这里）
    import os as _os
    from pathlib import Path as _Path
    _root = _Path(__file__).resolve().parents[2]
    _rt = _root / ".runtime"
    (_rt / "tmp").mkdir(parents=True, exist_ok=True)
    # 浏览器内核目录：优先 <root>/.ms-playwright（迁移位置），
    # 不存在则用 .runtime/ms-playwright 让 playwright install 装到这里
    _pw = _root / ".ms-playwright"
    if not _pw.exists():
        _pw = _rt / "ms-playwright"
    _pw.mkdir(parents=True, exist_ok=True)
    _os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_pw))
    _os.environ["TEMP"] = str(_rt / "tmp")
    _os.environ["TMP"] = str(_rt / "tmp")

    log.info("[%s] 打开浏览器扫码（最多 %ds）...", platform, wait_seconds)

    profile = PROFILE_DIR / platform
    profile.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as pw:
        ctx = None
        last_err: Exception | None = None
        # 优先复用系统已安装的 Chrome/Edge（扫码窗口更接近真人浏览器），
        # 全部不可用时回退到 Playwright 自带内核（需 playwright install chromium）
        order = [channel] if channel else ["chrome", "msedge", None]
        for ch in order:
            try:
                kwargs = dict(
                    user_data_dir=str(profile),
                    headless=False,
                    args=["--no-first-run", "--disable-blink-features=AutomationControlled"],
                    viewport={"width": 1440, "height": 900},
                    locale="zh-CN", timezone_id="Asia/Shanghai",
                )
                if ch:
                    kwargs["channel"] = ch
                ctx = await pw.chromium.launch_persistent_context(**kwargs)
                log.info("扫码登录使用浏览器内核：%s", ch or "playwright-chromium")
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
                log.debug("启动浏览器 %s 失败: %s", ch, e)

        if ctx is None:
            raise RuntimeError(
                "无法启动浏览器，请确认已安装 Chrome/Edge，"
                f"或执行 playwright install chromium。最后错误：{last_err}"
            )

        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(home_url, wait_until="domcontentloaded")
        print(f"\n[{platform}] 请在浏览器中扫码登录（最多 {wait_seconds}s）…")
        if on_progress:
            try:
                on_progress({"kind": "login_started", "message": "等待扫码…"})
            except Exception:  # noqa: BLE001
                pass

        ok = False
        for i in range(wait_seconds):
            await asyncio.sleep(1)
            if i % 30 == 29:
                print(f"[{platform}] 仍在等待登录…（{i + 1}s）")
            cookies = await ctx.cookies()
            if cookies and _looks_logged_in(cookies):
                # 连续两次拿到相同的 cookie 才认账
                await asyncio.sleep(1)
                cookies2 = await ctx.cookies()
                if _same_keys(cookies, cookies2):
                    ok = True
                    break

        if not ok:
            print(f"[{platform}] 等待超时。")
            await ctx.close()
            return False

        # 抓取账号信息（可选）
        account: dict[str, Any] = {}
        try:
            account = await _extract_account(page)
        except Exception:  # noqa: BLE001
            pass

        # 导出
        store = CookieStore(
            platform=platform,
            cookies=[CookieEntry.from_dict(c) for c in cookies],
            updated_at=datetime.now().isoformat(timespec="seconds"),
            last_verified_at=datetime.now().isoformat(timespec="seconds"),
            source="browser",
            account=account,
        )
        save(store)
        print(f"[{platform}] cookie 已导出到 {cookie_path(platform)}")
        await ctx.close()
        if on_progress:
            try:
                on_progress({"kind": "login_done",
                             "message": f"已导出 {len(cookies)} 条 cookie"})
            except Exception:  # noqa: BLE001
                pass
        return True


def _looks_logged_in(cookies: list[dict]) -> bool:
    """粗略判断登录态：关键 cookie 存在。"""
    have = {c.get("name", "") for c in cookies}
    # 各平台通用的登录标志 cookie（粗判）
    keys = [
        "sessionid", "sid_tt", "uid_tt",     # 字节系
        "BDUSS", "STOKEN", "BAIDUID",          # 百度系
        "web_session", "a1", "webId",          # 小红书
        "DedeUserID", "SESSDATA", "bili_jct",  # B站
        "sid", "q_c1",                          # 知乎
        "did", "kuaishou.web.api.ph",          # 快手
        "c_user",                                # Facebook
        "SID", "SAPISID", "HSID",               # Google
    ]
    return any(k in have for k in keys)


def _same_keys(c1: list[dict], c2: list[dict]) -> bool:
    n1 = {c.get("name") for c in c1}
    n2 = {c.get("name") for c in c2}
    return n1 == n2


async def _extract_account(page) -> dict[str, Any]:
    """从页面抓账号信息（昵称 / 头像 / id）。"""
    return await page.evaluate(
        """() => {
            // 1) 尝试 __INITIAL_STATE__ / window.__NEXT_DATA__
            const tryExtract = (obj) => {
                if (!obj || typeof obj !== 'object') return null;
                const out = {};
                if (obj.userInfo) {
                    out.name = obj.userInfo.nickname || obj.userInfo.name;
                    out.id = obj.userInfo.userId || obj.userInfo.id;
                    out.avatar = obj.userInfo.avatarUrl || obj.userInfo.avatar;
                }
                return Object.keys(out).length ? out : null;
            };
            try {
                const s = window.__INITIAL_STATE__;
                if (s) { const r = tryExtract(s); if (r) return r; }
            } catch (e) {}
            try {
                const d = window.__NEXT_DATA__;
                if (d?.props?.pageProps) {
                    const r = tryExtract(d.props.pageProps);
                    if (r) return r;
                }
            } catch (e) {}
            // 2) DOM：找头像 img 的 alt/title/aria-label
            const img = document.querySelector('img[class*="avatar"]');
            if (img) {
                return {
                    name: img.alt || img.getAttribute('aria-label') || '',
                    avatar: img.src,
                };
            }
            return {};
        }"""
    )


# ---------------- 便捷 CLI 入口（不依赖浏览器） ----------------


def status_summary() -> list[dict]:
    """所有平台的 cookie 状态汇总，用于 CLI / Web 展示。"""
    from ..platforms import REGISTRY
    rows = []
    for code, cls in REGISTRY.items():
        s = load(code)
        mode = getattr(cls, "default_mode", "http")
        if s is None:
            rows.append({
                "code": code, "name": cls.name,
                "mode": mode, "has_cookie": False,
                "state": "missing", "message": "未导入",
                "cookie_count": 0, "session_count": 0,
                "persistent_count": 0, "earliest_expiry": None,
                "updated_at": "", "last_verified_at": "",
                "source": "", "account": {},
                "supports_video": cls.supports_video,
                "supports_image": cls.supports_image,
            })
        else:
            st = s.status()
            st.update({
                "code": code, "name": cls.name, "mode": mode,
                "has_cookie": True,
                "supports_video": cls.supports_video,
                "supports_image": cls.supports_image,
            })
            rows.append(st)
    return rows


async def verify_platform(code: str) -> dict[str, Any]:
    """调用平台接口探测 cookie 是否有效，并把结果写回存储。

    这是「接口检测过期」算法的核心入口：
      1. 本地 expires 已过期 → 直接判 expired（不调接口）
      2. 否则调 verify_via_http() 探测
      3. 探测 ok → 刷新 last_verified_at → 状态 valid
      4. 探测失败 → 更新 last_verified_at（记录失败时间）→ 状态 expired
      5. 探测无法判定（ok=None，如接口需要签名）→ 维持本地判断

    返回 status_summary() 中对应平台的一行（更新后）。
    """
    from ..platforms import REGISTRY
    if code not in REGISTRY:
        return {"code": code, "error": "未知平台"}

    cls = REGISTRY[code]
    s = load(code)
    base = status_summary()
    row = next((r for r in base if r["code"] == code), {})

    if s is None:
        return row  # 未导入

    local = s.status()
    # 本地已过期：不用调接口，直接判死
    if local["state"] == "expired":
        row["state"] = "expired"
        row["message"] = "本地 cookie 已过期"
        row["verify_result"] = "skipped"
        return row

    # 调用接口探测
    adapter = cls()
    probe = await adapter.verify_via_http()
    row["verify_result"] = "ok" if probe.get("ok") is True else (
        "failed" if probe.get("ok") is False else "unknown"
    )
    row["verify_message"] = probe.get("message", "")

    if probe.get("account"):
        s.account = probe["account"]
    s.last_verified_at = datetime.now().isoformat(timespec="seconds")
    save(s)

    if probe.get("ok") is False:
        row["state"] = "expired"
        row["message"] = f"接口探测失败：{probe.get('message', '')}"
    elif probe.get("ok") is True:
        row["state"] = "valid"
        row["message"] = f"接口探测通过（{datetime.now().strftime('%H:%M')}）"
        row["account"] = s.account
        row["last_verified_at"] = s.last_verified_at
    else:
        # 无法探测：维持本地状态，message 补充说明
        row["message"] = f"{local['message']}；无法自动探测（{probe.get('message', '')}）"
    return row