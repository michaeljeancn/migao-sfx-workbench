#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""卡密本地状态：累计消耗、项目去重、额度池与上次签到结果。

consumed 必须跨重启保留；同一项目重跑不重复扣，原文变长只补差额。
卡密只存哈希，不落明文；真实 API Key 不在这个文件里。
"""
import hashlib
import io
import json
import os
import tempfile

import client_sdk

FILE = "卡密状态.json"
SCHEMA = "migao.card_state/1"


def _base_dir(base_dir=None):
    if base_dir:
        return base_dir
    try:
        import settings as S
        return S.app_dir()
    except Exception:
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "米糕声音坊", "文稿工作台")


def path(base_dir=None):
    return os.path.join(_base_dir(base_dir), FILE)


def _card_id(card):
    c = client_sdk.card_normalize(card)
    return hashlib.sha256(c.encode("utf-8")).hexdigest()[:16]


def _read(p):
    try:
        d = json.load(io.open(p, encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(p, d):
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".卡密状态", suffix=".json",
                                   dir=os.path.dirname(p))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
            os.replace(tmp, p)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        return True
    except OSError:
        return False


def _entry(card, data=None, base_dir=None):
    data = data if isinstance(data, dict) else _read(path(base_dir))
    cards = data.get("cards")
    if not isinstance(cards, dict):
        cards = {}
    cid = _card_id(card)
    e = cards.get(cid)
    if not isinstance(e, dict):
        e = {"consumed": 0, "pool": 0, "projects": {}, "last": {}}
    if not isinstance(e.get("projects"), dict):
        e["projects"] = {}
    return data, cards, cid, e


def load(card, base_dir=None):
    data, cards, cid, e = _entry(card, base_dir=base_dir)
    return {"card_id": cid, "consumed": int(e.get("consumed") or 0),
            "pool": max(0, int(e.get("pool") or 0)),
            "projects": dict(e.get("projects") or {}),
            "last": dict(e.get("last") or {})}


def charge_project(card, project_id, text_count, base_dir=None):
    """记录本项目的消耗差额，返回 (累计 consumed, 本次增加的 delta)。"""
    data, cards, cid, e = _entry(card, base_dir=base_dir)
    pid = str(project_id or "unknown")
    n = max(0, int(text_count or 0))
    old = int((e.get("projects") or {}).get(pid) or 0)
    delta = max(0, n - old)
    if delta:
        e["consumed"] = int(e.get("consumed") or 0) + delta
        e["projects"][pid] = n
    cards[cid] = e
    _write(path(base_dir), {"schema": SCHEMA, "cards": cards})
    return int(e.get("consumed") or 0), delta


def record(card, consumed, response=None, delta=0, base_dir=None):
    """保存服务端结果；pool = 旧池 + grant - 本轮消耗，remaining 留作服务端权威值。"""
    data, cards, cid, e = _entry(card, base_dir=base_dir)
    e["consumed"] = max(int(e.get("consumed") or 0), int(consumed or 0))
    resp = response or {}
    grant = max(0, int(resp.get("grant") or 0))
    e["pool"] = max(0, int(e.get("pool") or 0) + grant - max(0, int(delta or 0)))
    last = dict(e.get("last") or {})
    for k in ("grant", "remaining", "total", "version", "keyword", "status",
              "charge", "capped", "budget_total", "budget_remaining",
              "heartbeat_sec"):
        if k in resp:
            last[k] = resp[k]
    e["last"] = last
    cards[cid] = e
    _write(path(base_dir), {"schema": SCHEMA, "cards": cards})
    return load(card, base_dir=base_dir)


def selftest():
    import shutil
    tmp = tempfile.mkdtemp()
    try:
        card = "MG-HY12-9K2Q"
        c, d = charge_project(card, "p1", 100, tmp)
        assert (c, d) == (100, 100), (c, d)
        c, d = charge_project(card, "p1", 100, tmp)
        assert (c, d) == (100, 0), (c, d)
        c, d = charge_project(card, "p1", 150, tmp)
        assert (c, d) == (150, 50), (c, d)
        st = record(card, c, {"grant": 300000, "remaining": 4700000,
                              "total": 5000000, "version": "1.0.0",
                              "status": "ok"}, delta=d, base_dir=tmp)
        assert st["consumed"] == 150, st
        assert st["pool"] == 300000 - 50, st
        assert st["last"]["remaining"] == 4700000, st
        c2, d2 = charge_project(card, "p1", 50, tmp)   # 变短不退款
        assert (c2, d2) == (150, 0), (c2, d2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("card_state selftest: 通过")


if __name__ == "__main__":
    selftest()
