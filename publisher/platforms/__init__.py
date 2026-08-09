"""平台注册表。新增平台时在 REGISTRY 里加一行即可。"""
from __future__ import annotations

from ..core.http_base import HttpPlatform
from .baijiahao import Baijiahao
from .bilibili import Bilibili
from .douyin import Douyin
from .facebook import Facebook
from .kuaishou import Kuaishou
from .shipinhao import Shipinhao
from .toutiao import Toutiao
from .xiaohongshu import Xiaohongshu
from .youtube import YouTube
from .zhihu import Zhihu

# BasePlatform 是 HttpPlatform 的父类，可以放心替换
REGISTRY: dict[str, type[HttpPlatform]] = {
    Douyin.code: Douyin,
    Kuaishou.code: Kuaishou,
    Xiaohongshu.code: Xiaohongshu,
    Shipinhao.code: Shipinhao,
    Bilibili.code: Bilibili,
    Zhihu.code: Zhihu,
    Baijiahao.code: Baijiahao,
    Toutiao.code: Toutiao,
    YouTube.code: YouTube,
    Facebook.code: Facebook,
}

# 中文名 / 常见别名 -> code
ALIASES: dict[str, str] = {
    "抖音": "douyin", "dy": "douyin", "tiktok-cn": "douyin",
    "快手": "kuaishou", "ks": "kuaishou",
    "小红书": "xiaohongshu", "xhs": "xiaohongshu", "红书": "xiaohongshu",
    "视频号": "shipinhao", "微信视频号": "shipinhao", "sph": "shipinhao",
    "哔哩哔哩": "bilibili", "b站": "bilibili", "B站": "bilibili",
    "bili": "bilibili", "bzhan": "bilibili",
    "知乎": "zhihu", "zh": "zhihu",
    "百家号": "baijiahao", "bjh": "baijiahao", "百度百家号": "baijiahao",
    "头条": "toutiao", "今日头条": "toutiao", "tt": "toutiao",
    "油管": "youtube", "yt": "youtube",
    "脸书": "facebook", "fb": "facebook",
}

ALL_CODES = list(REGISTRY.keys())


def resolve(name: str) -> str:
    """把用户输入的平台名归一化成 code。"""
    key = name.strip()
    if key in REGISTRY:
        return key
    low = key.lower()
    if low in REGISTRY:
        return low
    if key in ALIASES:
        return ALIASES[key]
    if low in ALIASES:
        return ALIASES[low]
    raise KeyError(
        f"未知平台：{name}。可用：{', '.join(ALL_CODES)}"
    )


def get(name: str, **kwargs) -> BasePlatform:
    return REGISTRY[resolve(name)](**kwargs)


def display_name(code: str) -> str:
    return REGISTRY[code].name
