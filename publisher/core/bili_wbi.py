"""B站 wbi 签名算法实现。

算法来源：bilibili-API-collect（已公开文档，字符打乱表 mixinKeyEncTab 为
平台 JS 静态资源中公开的常量，非逆向产物）。

流程：
  1. 从 https://api.bilibili.com/x/web-interface/nav 获取 img_key / sub_key
  2. 将两 key 拼接后按 mixinKeyEncTab 打乱取前 32 位 → mixin_key
  3. 请求参数加 wts（当前时间戳），按键名排序后 URL 编码，拼 mixin_key
  4. 对结果做 MD5 → w_rid
"""
from __future__ import annotations

import hashlib
import time
import urllib.parse
from functools import reduce

# 公开常量：img_key + sub_key 拼接后的字符重排索引表
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5,
    49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55,
    40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57,
    62, 11, 36, 20, 34, 44, 52,
]


def get_mixin_key(orig: str) -> str:
    """对 img_key+sub_key 进行字符顺序打乱，取前 32 位。"""
    return reduce(lambda s, i: s + orig[i], MIXIN_KEY_ENC_TAB, "")[:32]


def enc_wbi(params: dict, img_key: str, sub_key: str) -> dict:
    """为请求参数添加 wbi 签名（wts + w_rid）。"""
    mixin_key = get_mixin_key(img_key + sub_key)
    curr_time = round(time.time())
    params["wts"] = curr_time
    # 按键名排序
    params = dict(sorted(params.items()))
    # 过滤 value 中的 "!'()" 字符
    params = {k: "".join(c for c in str(v) if c not in "!'()")
              for k, v in params.items()}
    # URL 编码（大写字母，空格 %20）
    query = urllib.parse.urlencode(params)
    query = query.replace("%2F", "/").replace("%3A", ":")
    w_rid = hashlib.md5((query + mixin_key).encode()).hexdigest()
    params["w_rid"] = w_rid
    return params
