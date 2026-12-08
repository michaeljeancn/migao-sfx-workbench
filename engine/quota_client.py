#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""米稿卡密额度服务客户端（额度入口：POST /api/checkin；版本：GET /api/version）。

只上传「卡密 + 累计已消耗字数」；真实 API Key 永不经过这里。
"""
import json
import time
import urllib.error
import urllib.request

import client_sdk
import quota_config as QC
from app_version import APP_VERSION

_UA = "migao-sfx/" + APP_VERSION


class QuotaError(RuntimeError):
    pass


def _read_json(req, timeout=12):
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        code = e.code
        try:
            body = e.read().decode("utf-8", "replace")
            data = json.loads(body)
            msg = data.get("error") or ("HTTP %d" % code)
        except Exception:
            msg = "HTTP %d" % code
        if code == 503:
            raise QuotaError("busy:" + msg)
        raise QuotaError(msg)
    except Exception as e:
        raise QuotaError(str(e))
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        raise QuotaError("服务器返回不是 JSON")
    if not isinstance(data, dict):
        raise QuotaError("服务器返回格式不对")
    return data


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _float(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def checkin(card, consumed, timeout=12):
    """POST /api/checkin → 服务器结果（字段原样保留）。"""
    c = client_sdk.card_normalize(card)
    if not c:
        raise QuotaError("没有填写卡密")
    try:
        client_sdk.parse_card(c)
    except ValueError:
        raise QuotaError("卡密格式不对")
    try:
        n = int(consumed)
    except (TypeError, ValueError):
        raise QuotaError("累计消耗不是整数")
    if n < 0:
        raise QuotaError("累计消耗不能为负")
    body = json.dumps({"card": c, "consumed": n},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        QC.checkin_url(), data=body,
        headers={"Content-Type": "application/json",
                 "Accept": "application/json",
                 "User-Agent": _UA})
    try:
        data = _read_json(req, timeout)
    except QuotaError as e:
        # 503 是数据库忙，按文档稍后重试一次，不弹错误。
        if str(e).startswith("busy:"):
            time.sleep(1.0)
            data = _read_json(req, timeout)
        else:
            raise
    if not data.get("ok"):
        raise QuotaError(str(data.get("error") or "签到失败"))
    out = dict(data)
    for k in ("grant", "remaining", "total", "heartbeat_sec"):
        out[k] = _int(out.get(k), 0)
    for k in ("charge", "budget_total", "budget_remaining"):
        out[k] = _float(out.get(k), 0.0)
    out["keyword"] = str(out.get("keyword") or "").upper()
    out["version"] = str(out.get("version") or "")
    out["status"] = str(out.get("status") or "")
    out["capped"] = bool(out.get("capped"))
    return out


def version(timeout=12):
    """GET /api/version（公开只读，不需要卡密）。"""
    req = urllib.request.Request(
        QC.version_url(),
        headers={"Accept": "application/json",
                 "User-Agent": _UA})
    data = _read_json(req, timeout)
    if not data.get("ok"):
        raise QuotaError(str(data.get("error") or "取版本号失败"))
    return {"ok": True, "version": str(data.get("version") or "")}


def health(timeout=12):
    req = urllib.request.Request(
        QC.health_url(),
        headers={"Accept": "application/json",
                 "User-Agent": _UA})
    return _read_json(req, timeout)


def selftest():
    for bad in ("", "not-a-card"):
        try:
            checkin(bad, 0)
        except Exception:
            pass
        else:
            raise AssertionError("非法卡密应报错")
    print("quota_client selftest: 通过")


if __name__ == "__main__":
    import sys
    if "--health" in sys.argv:
        print(json.dumps(health(), ensure_ascii=False))
    else:
        selftest()
