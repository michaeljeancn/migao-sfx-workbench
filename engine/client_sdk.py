#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""客户端卡密 SDK（零依赖、零通信）。

卡密格式：
    MG-{两位字母关键字}{两位数字}-{四位字母数字}
例：MG-AB12-CD34

- 关键字决定客户端连哪个业务系统；
- 卡密只用于 /api/checkin 身份校验；
- 真实 API Key 单独内置，不经过卡密、不发服务器。
"""
import re

PREFIX = "MG-"
CARD_RE = re.compile(r"^MG-([A-Za-z]{2})([0-9]{2})-([A-Za-z0-9]{4})$")


def card_normalize(card):
    """去空白、转大写；只保留卡密字符。"""
    return re.sub(r"\s+", "", str(card or "")).upper()


def parse_card(card):
    """卡密 → 两位关键字；格式不对抛 ValueError。"""
    s = card_normalize(card)
    m = CARD_RE.match(s)
    if not m:
        raise ValueError("bad card")
    return m.group(1).upper()


def selftest():
    assert card_normalize(" mg-ab12-cd34 ") == "MG-AB12-CD34"
    assert parse_card("mg-ab12-cd34") == "AB"
    assert parse_card("MG-HY12-9K2Q") == "HY"
    for bad in ("", "MG-AB12", "AB12-CD34", "MG-1234-CD34"):
        try:
            parse_card(bad)
        except ValueError:
            pass
        else:
            raise AssertionError("应拒绝非法卡密：%r" % bad)
    print("client_sdk selftest: 通过")


if __name__ == "__main__":
    selftest()
