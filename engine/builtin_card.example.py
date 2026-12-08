#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内置卡密与两个真实 API Key 的模板。

复制为 `builtin_card.py` 后填写；`builtin_card.py` 已被 .gitignore 忽略，不会入库。
本地测试也可用环境变量覆盖：
    MIGAO_CARD / MIGAO_KEY_HY / MIGAO_KEY_DS

注意：
  - 真实 Key 不要写日志、不要进设置.json、不要发额度服务器；
  - 卡密与真实 Key 分开存放；
  - 发布包会携带本文件的实际值，请按需吊销/轮换。
"""
import os

CARD = ""
KEYS = {"HY": "", "DS": ""}


def card():
    return (os.environ.get("MIGAO_CARD") or CARD or "").strip()


def key_for(keyword):
    kw = str(keyword or "").upper()
    if kw in ("HY", "DS"):
        return (os.environ.get("MIGAO_KEY_" + kw) or KEYS.get(kw) or "").strip()
    return ""


def has_card():
    return bool(card())
