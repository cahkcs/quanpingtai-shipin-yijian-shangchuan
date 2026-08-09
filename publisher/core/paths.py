"""统一路径管理。所有运行数据都放在项目 data/ 下，方便备份和迁移。"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(
    os.environ.get("PUBLISHER_HOME", Path(__file__).resolve().parents[2])
)

DATA_DIR = ROOT / "data"
PROFILE_DIR = DATA_DIR / "profiles"   # 各平台浏览器 profile（含登录态，仅 browser 模式使用）
LOG_DIR = DATA_DIR / "logs"
OUTPUT_DIR = DATA_DIR / "output"      # 生成的 content.json、发布回执
SHOT_DIR = DATA_DIR / "screenshots"   # 失败现场截图
COVERS_DIR = DATA_DIR / "covers"      # 自动生成的封面

# 新架构（HTTP Cookie 路线）使用的目录
COOKIE_DIR = DATA_DIR / "cookies"     # 各平台 cookies.json
OAUTH_DIR = DATA_DIR / "oauth"        # YouTube/Facebook OAuth tokens
UPLOAD_TMP_DIR = DATA_DIR / "uploads" # 上传分片临时目录
MONITOR_DIR = DATA_DIR / "monitor"    # 审核状态轮询记录

for _p in (
    DATA_DIR, PROFILE_DIR, LOG_DIR, OUTPUT_DIR, SHOT_DIR, COVERS_DIR,
    COOKIE_DIR, OAUTH_DIR, UPLOAD_TMP_DIR, MONITOR_DIR,
):
    _p.mkdir(parents=True, exist_ok=True)