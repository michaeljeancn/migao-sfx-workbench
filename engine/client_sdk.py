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
import base64
import hashlib
import hmac
import json
import re
import urllib.error
import urllib.parse
import urllib.request

PREFIX = "MG-"
CARD_RE = re.compile(r"^MG-([A-Za-z]{2})([0-9]{2})-([A-Za-z0-9]{4})$")
_MASTER = {}


def _url(base_url, sharecode, path):
    return "{}{}?sharecode={}".format(
        str(base_url or "").rstrip("/"), path,
        urllib.parse.quote(str(sharecode or "")))


def _json(req, timeout=20):
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
        return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:200].replace("\n", " ")
        raise RuntimeError("HTTP %d %s" % (e.code, detail.strip()))
    except Exception as e:
        raise RuntimeError(str(e))


def fetch_version(base_url, sharecode, timeout=12):
    """公开版本号；失败返回 None，不抛异常。"""
    try:
        req = urllib.request.Request(
            _url(base_url, sharecode, "/api/version"),
            headers={"Accept": "application/json", "User-Agent": "migao-sfx"})
        d = _json(req, timeout)
        return str(d.get("version") or "") if d.get("ok") else None
    except Exception:
        return None


def _stream(master, prefix, ts, size):
    out, i = b"", 0
    while len(out) < size:
        out += hmac.new(master, ("%s|%s|%s" % (prefix, ts, i)).encode(),
                        hashlib.sha256).digest()
        i += 1
    return out


def fetch_key(base_url, sharecode, card, timeout=20):
    """按卡取真实上游 Key（只放内存）；失败抛 RuntimeError。"""
    c = card_normalize(card)
    if not c:
        raise RuntimeError("没有卡密")
    try:
        parse_card(c)
    except ValueError:
        raise RuntimeError("卡密格式不对")
    req = urllib.request.Request(
        _url(base_url, sharecode, "/api/key"),
        data=json.dumps({"card": c}, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Accept": "application/json",
                 "User-Agent": "migao-sfx"},
        method="POST")
    d = _json(req, timeout)
    if not d.get("ok"):
        raise RuntimeError(str(d.get("error") or "取 Key 失败"))
    if str(d.get("alg") or "") != "scrypt+hmac-xor-v1":
        raise RuntimeError("不认识的 Key 封装算法：%s" % d.get("alg"))
    ts = int(d.get("ts") or 0)
    if ts <= 0:
        raise RuntimeError("Key 时间戳无效")
    blob = base64.urlsafe_b64decode(str(d.get("ct") or "") +
                                    "=" * (-len(str(d.get("ct") or "")) % 4))
    if len(blob) < 17:
        raise RuntimeError("Key 密文长度不对")
    body, tag = blob[:-16], blob[-16:]
    master = _MASTER.get(c)
    if master is None:
        master = hashlib.scrypt(c.encode("utf-8"),
                                salt=b"quota-keywrap-v1",
                                n=2 ** 14, r=8, p=1, dklen=32,
                                maxmem=64 * 1024 * 1024)
        _MASTER[c] = master
    mac = _stream(master, "mac", ts, len(body))
    want = hmac.new(mac[:32], body, hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(want, tag):
        raise RuntimeError("Key 校验失败")
    enc = _stream(master, "enc", ts, len(body))
    plain = bytes(a ^ b for a, b in zip(body, enc))
    try:
        key = plain.decode("utf-8")
    except UnicodeDecodeError:
        raise RuntimeError("Key 解码失败")
    if not key:
        raise RuntimeError("服务端返回空 Key")
    return key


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
