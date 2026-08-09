"""封面生成：从视频抽帧 + 标题文字合成，同时输出 4:3 横版与 3:4 竖版两张。

用法：
  pub cover --file a.mp4 --title "标题文字"
  输出：data/covers/<视频名>-cover-4x3.jpg（1280x960）
        data/covers/<视频名>-cover-3x4.jpg（960x1280）

依赖：opencv-python-headless（抽帧）、Pillow（合成文字）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

from .paths import COVERS_DIR

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

from PIL import Image, ImageDraw, ImageFont

# 中文字体候选（Windows 常见），按优先级
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",  # 微软雅黑粗体
    r"C:\Windows\Fonts\msyh.ttc",  # 微软雅黑
    r"C:\Windows\Fonts\simhei.ttf",  # 黑体
    r"C:\Windows\Fonts\Deng.ttf",  # 等线
    r"C:\Windows\Fonts\simfang.ttf",  # 仿宋
]

# 目标比例（宽, 高）
RATIOS = {
    "4x3": (1280, 960),
    "3x4": (960, 1280),
}
MAX_TITLE_LEN = 30  # 单行最多字符数


def pick_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """选择可用的中文字体；都没有则退回默认字体（中文可能显示为方块）。"""
    for fp in FONT_CANDIDATES:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _extract_frame(video: Path, n_candidates: int = 8) -> np.ndarray | None:
    """在视频 25%~75% 时间范围内均匀采样 n 帧，返回拉普拉斯方差最大的（最清晰）。"""
    if cv2 is None:
        raise RuntimeError("缺少 opencv，请先安装：pip install opencv-python-headless")
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        return None
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        if total <= 0:
            # 无法读取总帧数（部分格式），按 15 秒估算
            total = int(fps * 15)
        start = int(total * 0.25)
        end = int(total * 0.75)
        if end <= start:
            start, end = 0, max(total - 1, 1)
        step = max((end - start) // n_candidates, 1)
        best, best_score = None, -1.0
        for frame_idx in range(start, end, step):
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            score = cv2.Laplacian(gray, cv2.CV_64F).var()
            if score > best_score:
                best_score, best = score, frame
        return best
    finally:
        cap.release()


def _center_crop(img: Image.Image, target_ratio: float) -> Image.Image:
    """从图片中心裁剪出目标宽高比的区域（不拉伸不变形）。"""
    w, h = img.size
    src_ratio = w / h
    if src_ratio > target_ratio:
        # 原图更宽：裁左右
        nw = int(h * target_ratio)
        x0 = (w - nw) // 2
        return img.crop((x0, 0, x0 + nw, h))
    # 原图更高：裁上下
    nh = int(w / target_ratio)
    y0 = (h - nh) // 2
    return img.crop((0, y0, w, y0 + nh))


def _wrap_title(title: str, max_chars: int = 16) -> list[str]:
    """标题按字符数拆行（中文场景），最多两行。"""
    t = title.strip()[: MAX_TITLE_LEN * 2]
    if not t:
        return []
    lines: list[str] = []
    while t and len(lines) < 2:
        if len(t) <= max_chars:
            lines.append(t)
            break
        cut = max_chars
        lines.append(t[:cut])
        t = t[cut:]
    return lines


def _draw_text(img: Image.Image, title: str) -> Image.Image:
    """底部加半透明渐变遮罩 + 居中标题文字（白色 + 描边）。"""
    w, h = img.size
    title_lines = _wrap_title(title) or [" "]  # 无标题也给一条，方便看比例
    overlay_h = int(h * 0.30)

    # 底部渐变遮罩：透明 -> 半透明黑
    gradient = Image.new("L", (1, overlay_h), 0)
    for y in range(overlay_h):
        gradient.putpixel((0, y), int(200 * (y / overlay_h)))
    gradient = gradient.resize((w, overlay_h))
    black = Image.new("RGB", (w, overlay_h), (8, 10, 14))
    black.putalpha(gradient)
    img.paste(black, (0, h - overlay_h), black)

    draw = ImageDraw.Draw(img)

    # 字号自适应：标题最长行宽度 ≈ 85% 画布宽
    font_size = max(int(w / 15), 26)
    longest = max(title_lines, key=len)
    while font_size > 22:
        font = pick_font(font_size)
        if draw.textlength(longest, font=font) <= w * 0.88:
            break
        font_size -= 4

    font = pick_font(font_size)
    line_h = int(font_size * 1.35)
    block_h = line_h * len(title_lines)
    y0 = h - int(overlay_h * 0.55) - block_h // 2
    y0 = max(y0, h - overlay_h + 14)

    for i, line in enumerate(title_lines):
        tw = draw.textlength(line, font=font)
        x = (w - tw) / 2
        y = y0 + i * line_h
        # 描边（粗黑边，提升可读性）
        stroke = max(2, font_size // 12)
        draw.text(
            (x, y), line, font=font, fill=(255, 255, 255),
            stroke_width=stroke, stroke_fill=(0, 0, 0),
        )
    return img


def compose_covers(
    video: Path,
    title: str = "",
    out_dir: Path | None = None,
) -> dict[str, Path]:
    """生成 4:3 与 3:4 两张封面，返回 { '4x3': Path, '3x4': Path }。"""
    if not video.exists():
        raise FileNotFoundError(f"视频不存在：{video}")

    frame = _extract_frame(video)
    if frame is None:
        raise RuntimeError(f"无法读取视频帧：{video}")

    base = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    out_dir = out_dir or COVERS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    results: dict[str, Path] = {}
    for key, (tw, th) in RATIOS.items():
        # 中心裁剪到目标比例后缩放到目标尺寸
        crop = _center_crop(base, tw / th).resize((tw, th), Image.LANCZOS)
        crop = _draw_text(crop, title)
        out = out_dir / f"{video.stem}-cover-{key}.jpg"
        crop.convert("RGB").save(out, "JPEG", quality=92)
        results[key] = out
    return results


def compose_cover(
    video: Path,
    title: str = "",
    out: Path | None = None,
) -> Path:
    """兼容旧接口：只生成 4:3 横版封面并返回路径。"""
    covers = compose_covers(video, title)
    path = covers["4x3"]
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.open(path).convert("RGB").save(out, "JPEG", quality=92)
        return out
    return path


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="pub cover", description="从视频抽帧生成封面")
    p.add_argument("--file", required=True, help="视频路径")
    p.add_argument("--title", default="", help="封面标题文字")
    p.add_argument("--out", help="输出路径（仅横版 4:3），默认 data/covers/<视频名>-cover-4x3.jpg")
    args = p.parse_args(argv)

    try:
        if args.out:
            out = compose_cover(Path(args.file), args.title, Path(args.out))
            print(f"封面已生成：{out}")
        else:
            covers = compose_covers(Path(args.file), args.title)
            for key, path in covers.items():
                print(f"封面{key}已生成：{path}")
    except Exception as e:  # noqa: BLE001
        print(f"封面生成失败：{e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
