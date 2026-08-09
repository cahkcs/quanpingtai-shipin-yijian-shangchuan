"""一键多平台发布 CLI（纯 Cookie 路线）。

浏览器只用于扫码登录导出 cookies；发布全部走 HTTP API。

用法示例：
  pub web                                 # 启动 Web 面板（默认 http://127.0.0.1:8765）
  pub cookies login douyin xiaohongshu    # 弹出浏览器扫码 → 导出 cookies.json
  pub cookies status                       # 查看所有平台 cookie 状态 + 过期时间
  pub cookies import baijiahao --from-file cookies.json
  pub cookies delete douyin                # 删除某平台 cookie
  pub sniff douyin                         # 抓包：手动上传视频，自动记录发布接口
  pub post --file a.mp4 --title "标题" --platforms youtube,facebook
  pub post --content content.json
  pub platforms                            # 列出所有平台
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

from .core import cookies as cookie_store
from .core.content import Content, ContentError
from .core.paths import OUTPUT_DIR
from .core.runner import publish, summary
from .platforms import ALL_CODES, REGISTRY, display_name, resolve


def _setup_log(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("asyncio").setLevel(logging.WARNING)


# ---------------- 子命令 ----------------


async def cmd_cookies_login(args) -> int:
    """扫码登录并导出 cookies。"""
    targets = args.platforms or ALL_CODES
    codes = [resolve(p) for p in targets]
    for code in codes:
        cls = REGISTRY[code]
        adapter = cls(channel=args.channel)
        try:
            ok = await adapter.login_via_http()
        except NotImplementedError:
            print(f"[{adapter.name}] 暂无 OAuth 流程，请用 `pub cookies import` 手动导入。")
            continue
        except Exception as e:  # noqa: BLE001
            print(f"[{adapter.name}] 登录失败：{e}")
            continue
        if not ok:
            print(f"[{adapter.name}] 未完成登录。")
        else:
            print(f"[{adapter.name}] cookie 已导出。")
    return 0


async def cmd_cookies_status(args) -> int:
    """查看所有平台 cookie 状态。"""
    targets = args.platforms or ALL_CODES
    codes = [resolve(p) for p in targets]
    rows = [r for r in cookie_store.status_summary() if r["code"] in codes]

    print(f"\n{'平台':<10}{'code':<14}{'状态':<8}{'cookie':<8}{'最早过期':<18}{'上次验证':<18}{'账号'}")
    print("-" * 96)
    for r in rows:
        mark = {
            "valid": "✅ 有效", "stale": "⚠️ 待验证",
            "expired": "❌ 已过期", "missing": "— 未导入",
        }.get(r["state"], r["state"])
        earliest = r.get("earliest_expiry") or "-"
        last_v = (r.get("last_verified_at") or "-")[:16].replace("T", " ")
        account = ""
        if r.get("account", {}).get("name"):
            account = r["account"]["name"]
        print(f"{r['name']:<10}{r['code']:<14}{mark:<8}"
              f"{(r.get('cookie_count') or 0):<8}"
              f"{earliest:<18}{last_v:<18}{account}")
    print()
    return 0


async def cmd_cookies_import(args) -> int:
    """从外部文件导入 cookie。"""
    if not Path(args.from_file).exists():
        print(f"文件不存在：{args.from_file}", file=sys.stderr)
        return 1
    ok = cookie_store.import_from_file(args.platform, Path(args.from_file))
    if ok:
        print(f"[{args.platform}] 已从 {args.from_file} 导入。")
        return 0
    print(f"[{args.platform}] 导入失败（文件格式？）。", file=sys.stderr)
    return 1


async def cmd_cookies_delete(args) -> int:
    """删除 cookie。"""
    if cookie_store.delete(args.platform):
        print(f"[{args.platform}] cookie 已删除。")
    else:
        print(f"[{args.platform}] 没有 cookie。")
    return 0


async def cmd_cookies_verify(args) -> int:
    """主动验证 cookie 有效性。"""
    targets = args.platforms or ALL_CODES
    codes = [resolve(p) for p in targets]
    for code in codes:
        adapter = REGISTRY[code]()
        try:
            ok = await adapter.is_logged_in_via_http()
        except Exception as e:  # noqa: BLE001
            print(f"[{adapter.name}] 验证异常：{e}")
            continue
        if ok:
            cookie_store.mark_verified(code)
            print(f"[{adapter.name}] ✅ 有效")
        else:
            print(f"[{adapter.name}] ❌ 已失效，请重新 `pub cookies login {code}`")
    return 0


async def cmd_post(args) -> int:
    if args.content:
        content = Content.load(args.content)
    else:
        files = [Path(f) for f in (args.file or [])]
        if not files:
            print("错误：需要 --file 或 --content", file=sys.stderr)
            return 2
        publish_at = datetime.fromisoformat(args.publish_at) if args.publish_at else None
        content = Content(
            files=files,
            title=args.title or "",
            description=args.desc or "",
            tags=args.tags or [],
            cover=Path(args.cover) if args.cover else None,
            publish_at=publish_at,
            location=args.location,
        )

    try:
        content.validate()
    except ContentError as e:
        print(f"内容校验失败：{e}", file=sys.stderr)
        return 2

    platforms = args.platforms or ALL_CODES
    if len(platforms) == 1 and "," in platforms[0]:
        platforms = [p.strip() for p in platforms[0].split(",") if p.strip()]

    print(f"\n媒体类型: {content.media_type}")
    print(f"文件: {', '.join(f.name for f in content.files)}")
    print(f"标题: {content.title}")
    print(f"标签: {content.tag_text() or '(无)'}")
    print(f"目标平台: {', '.join(display_name(c) for c in platforms)}")
    print(f"审核轮询: {'关闭' if args.no_poll else '开启'}\n")

    if args.dry_run:
        print("dry-run：仅校验。")
        out = OUTPUT_DIR / "last-content.json"
        out.write_text(
            json.dumps(content.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"内容包已写入：{out}")
        return 0

    results = await publish(
        content,
        platforms,
        concurrent=not args.serial,
        no_poll=args.no_poll,
    )
    print(summary(results))
    return 0 if all(r.ok for r in results) else 1


def cmd_platforms(args) -> int:
    print(f"\n{'code':<14}{'平台':<10}{'视频':<6}{'图文':<6}")
    print("-" * 40)
    for code, cls in REGISTRY.items():
        print(
            f"{code:<14}{cls.name:<10}"
            f"{'✅' if cls.supports_video else '—':<6}"
            f"{'✅' if cls.supports_image else '—':<6}"
        )
    print()
    return 0


def cmd_web(args) -> int:
    """启动 Web 面板。"""
    from .core.web import run as web_run
    web_run(host=args.host, port=args.port)
    return 0


def cmd_ui(args) -> int:
    """启动桌面版（PySide6，不内嵌浏览器）。"""
    from .ui.qt_app import main as ui_main
    ui_main()
    return 0


async def cmd_sniff(args) -> int:
    """抓包：打开浏览器，用户手动上传视频，自动记录发布接口。"""
    from .core.sniff import sniff_platform
    from .platforms import REGISTRY

    code = resolve(args.platform)
    cls = REGISTRY[code]
    # 优先用 creator_url（创作中心上传页），没有则 home_url
    start = getattr(cls, "creator_url", "") or getattr(cls, "home_url", "")
    if not start:
        print(f"[{cls.name}] 没有可用的起始页 URL", file=sys.stderr)
        return 1
    print(f"\n🔍 开始抓包 [{cls.name}]（{start}）\n")
    print("  请在弹出的浏览器中：")
    print("    1. 登录（如需扫码）")
    print("    2. 手动上传一个视频并填写标题/文案")
    print("    3. 点击「发布」")
    print("  上传/发布接口会被自动记录。完成后回到命令行按 Enter。\n")
    out = await sniff_platform(
        code, start, wait_seconds=args.wait, channel=args.channel,
    )
    return 0 if out else 1


# ---------------- 入口 ----------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pub",
        description="一键多平台内容发布工具（纯 Cookie 路线，浏览器仅用于扫码登录）",
    )
    p.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_channel(parser):
        parser.add_argument(
            "--channel", choices=["chrome", "msedge", "chromium"],
            help="浏览器内核（chrome/msedge/chromium）",
        )

    # --- web / ui 子命令 ---
    web_p = sub.add_parser("web", help="启动 Web 面板（浏览器里查看）")
    web_p.add_argument("--host", default="127.0.0.1", help="监听地址，默认 127.0.0.1")
    web_p.add_argument("--port", type=int, default=8765, help="端口，默认 8765")

    ui_p = sub.add_parser("ui", help="启动桌面版界面（推荐，不内嵌浏览器）")

    # --- sniff 子命令（抓包） ---
    sn = sub.add_parser(
        "sniff",
        help="抓包：打开浏览器手动上传，自动记录发布接口（供开发逆向用）")
    sn.add_argument("platform", help="平台 code（如 douyin / bilibili）")
    sn.add_argument("--wait", type=int, default=600,
                    help="最长等待秒数，默认 600")
    add_channel(sn)
    sn.set_defaults(func=cmd_sniff)

    # --- cookies 子命令组 ---
    cookies_p = sub.add_parser("cookies", help="管理 Cookie / OAuth 登录态")
    cookies_sub = cookies_p.add_subparsers(dest="cookies_cmd", required=True)

    ck_lg = cookies_sub.add_parser("login", help="扫码登录 → 导出 cookies.json")
    ck_lg.add_argument("platforms", nargs="*", help="平台 code，留空则全部")
    ck_lg.add_argument("--wait", type=int, default=300)
    add_channel(ck_lg)
    ck_lg.set_defaults(func=cmd_cookies_login)

    ck_st = cookies_sub.add_parser("status", help="查看 cookie 状态 / 过期时间")
    ck_st.add_argument("platforms", nargs="*")
    ck_st.set_defaults(func=cmd_cookies_status)

    ck_vf = cookies_sub.add_parser("verify", help="主动 ping 平台验证 cookie")
    ck_vf.add_argument("platforms", nargs="*")
    ck_vf.set_defaults(func=cmd_cookies_verify)

    ck_im = cookies_sub.add_parser("import", help="从文件导入 cookie（EditThisCookie 等）")
    ck_im.add_argument("platform", help="平台 code")
    ck_im.add_argument("--from-file", required=True, help="cookie JSON 文件路径")
    ck_im.set_defaults(func=cmd_cookies_import)

    ck_rm = cookies_sub.add_parser("delete", help="删除 cookie")
    ck_rm.add_argument("platform")
    ck_rm.set_defaults(func=cmd_cookies_delete)

    # --- post 子命令 ---
    po = sub.add_parser("post", help="发布内容（HTTP 路线）")
    po.add_argument("--content", help="content.json 路径")
    po.add_argument("--file", nargs="+", help="视频或图片路径")
    po.add_argument("--title", help="标题")
    po.add_argument("--desc", help="正文/描述")
    po.add_argument("--tags", nargs="*", default=[], help="标签，空格分隔")
    po.add_argument("--cover", help="封面图路径")
    po.add_argument("--location", help="地理位置")
    po.add_argument("--publish-at", help="定时发布，如 2026-08-09T20:00")
    po.add_argument("--platforms", nargs="+", help="目标平台，逗号或空格分隔")
    po.add_argument("--no-poll", action="store_true", help="关闭审核状态轮询")
    po.add_argument("--serial", action="store_true", help="串行发布")
    po.add_argument("--dry-run", action="store_true", help="只校验不发布")
    po.set_defaults(func=cmd_post)

    sub.add_parser("platforms", help="列出支持的平台")

    cov = sub.add_parser("cover", help="从视频抽帧生成封面")
    cov.add_argument("--file", required=True)
    cov.add_argument("--title", default="")
    cov.add_argument("--out", help="输出路径（仅横版 4:3）")
    return p


def cmd_cover(args) -> int:
    from .core.cover import compose_cover, compose_covers
    try:
        if args.out:
            out = compose_cover(Path(args.file), args.title,
                                Path(args.out) if args.out else None)
            print(f"封面已生成：{out}")
        else:
            covers = compose_covers(Path(args.file), args.title)
            for key, path in covers.items():
                print(f"封面{key}已生成：{path}")
    except Exception as e:  # noqa: BLE001
        print(f"封面生成失败：{e}", file=sys.stderr)
        return 1
    return 0


async def _dispatch(args) -> int:
    func = getattr(args, "func", None)
    if func is None:
        return 2
    return await func(args)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _setup_log(args.verbose)

    if args.cmd == "platforms":
        return cmd_platforms(args)
    if args.cmd == "web":
        return cmd_web(args)
    if args.cmd == "ui":
        return cmd_ui(args)
    if args.cmd == "cover":
        return cmd_cover(args)

    try:
        return asyncio.run(_dispatch(args))
    except KeyboardInterrupt:
        print("\n已中断。")
        return 130


if __name__ == "__main__":
    sys.exit(main())