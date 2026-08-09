"""内容模型：一次发布任务所需的全部素材与文案。"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

VIDEO_EXT = {".mp4", ".mov", ".avi", ".mkv", ".flv", ".wmv", ".webm", ".m4v"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}


class ContentError(Exception):
    """内容校验失败。"""


@dataclass
class PlatformOverride:
    """针对单个平台的文案覆盖，未设置的字段回退到通用文案。"""

    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    topics: list[str] | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Content:
    """一次发布的内容包。

    files: 视频取第一个；图文取全部（按顺序）。
    """

    files: list[Path]
    title: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    # 横版封面（4:3），B站/抖音第一张用
    cover: Path | None = None
    # 竖版封面（3:4），抖音第二张/小红书用；没有时回退到 cover
    cover_vertical: Path | None = None
    # 定时发布，None 表示立即
    publish_at: datetime | None = None
    location: str | None = None
    # 每个平台的差异化覆盖，key 为平台 code
    overrides: dict[str, PlatformOverride] = field(default_factory=dict)

    # ---------- 构造 ----------
    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Content":
        files = [Path(p).expanduser() for p in raw.get("files", [])]
        if not files and raw.get("file"):
            files = [Path(raw["file"]).expanduser()]

        cover = raw.get("cover")
        cover_vertical = raw.get("cover_vertical") or raw.get("cover_v")
        publish_at = raw.get("publish_at")
        overrides: dict[str, PlatformOverride] = {}
        for code, ov in (raw.get("overrides") or {}).items():
            overrides[code] = PlatformOverride(
                title=ov.get("title"),
                description=ov.get("description"),
                tags=ov.get("tags"),
                topics=ov.get("topics"),
                extra=ov.get("extra", {}),
            )

        return cls(
            files=files,
            title=raw.get("title", ""),
            description=raw.get("description", ""),
            tags=list(raw.get("tags", [])),
            cover=Path(cover).expanduser() if cover else None,
            cover_vertical=Path(cover_vertical).expanduser() if cover_vertical else None,
            publish_at=(
                datetime.fromisoformat(publish_at)
                if isinstance(publish_at, str)
                else publish_at
            ),
            location=raw.get("location"),
            overrides=overrides,
        )

    @classmethod
    def load(cls, path: str | Path) -> "Content":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(data)

    # ---------- 属性 ----------
    @property
    def media_type(self) -> str:
        """video | image"""
        if not self.files:
            raise ContentError("未提供任何媒体文件")
        ext = self.files[0].suffix.lower()
        if ext in VIDEO_EXT:
            return "video"
        if ext in IMAGE_EXT:
            return "image"
        raise ContentError(f"无法识别的文件类型：{self.files[0].name}")

    @property
    def video(self) -> Path:
        return self.files[0]

    @property
    def images(self) -> list[Path]:
        return [f for f in self.files if f.suffix.lower() in IMAGE_EXT]

    # ---------- 校验 ----------
    def validate(self) -> None:
        if not self.files:
            raise ContentError("未提供任何媒体文件")
        for f in self.files:
            if not f.exists():
                raise ContentError(f"文件不存在：{f}")
            if f.stat().st_size == 0:
                raise ContentError(f"文件为空：{f}")
        if self.media_type == "video" and len(self.files) > 1:
            raise ContentError("视频发布只支持单个文件")
        if self.cover and not self.cover.exists():
            raise ContentError(f"封面文件不存在：{self.cover}")
        if not self.title.strip():
            raise ContentError("标题不能为空")
        if self.publish_at and self.publish_at <= datetime.now():
            raise ContentError("定时发布时间必须晚于当前时间")
        if self.publish_at and self.publish_at <= datetime.now() + timedelta(hours=2):
            # 各平台（抖音/小红书等）要求定时至少提前 2 小时，否则页面静默拒绝
            raise ContentError("定时发布时间必须至少晚于当前时间 2 小时（平台要求）")

    # ---------- 平台视图 ----------
    def for_platform(self, code: str) -> "Content":
        """返回应用了平台覆盖后的内容副本。"""
        ov = self.overrides.get(code)
        if ov is None:
            return self
        return Content(
            files=self.files,
            title=ov.title if ov.title is not None else self.title,
            description=(
                ov.description if ov.description is not None else self.description
            ),
            tags=ov.tags if ov.tags is not None else self.tags,
            cover=self.cover,
            cover_vertical=self.cover_vertical,
            publish_at=self.publish_at,
            location=self.location,
        )

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["files"] = [str(f) for f in self.files]
        d["cover"] = str(self.cover) if self.cover else None
        d["cover_vertical"] = str(self.cover_vertical) if self.cover_vertical else None
        d["publish_at"] = self.publish_at.isoformat() if self.publish_at else None
        return d

    def tag_text(self, prefix: str = "#", sep: str = " ") -> str:
        """把标签渲染成平台常见的 #话题 文本。"""
        return sep.join(f"{prefix}{t.lstrip('#').strip()}" for t in self.tags if t.strip())
