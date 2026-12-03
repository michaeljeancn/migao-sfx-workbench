# -*- coding: utf-8 -*-
"""页面版本指纹的唯一规则：写入方（make_app_page.py）与校验方（release_app.py）共用。"""
import io, re, hashlib

# 应用版本号：页面「关于」与 shell/app.json 同一口径，发版只改这里。
APP_VERSION = "1.0.0"

STAMP_RE = re.compile(r'<meta name="app-build" content="([^"]*)">\n?')


def read(path):
    return io.open(path, encoding="utf-8").read()


def stamp_of(html):
    m = STAMP_RE.search(html)
    return m.group(1) if m else None


def inspect(html):
    """返回 {'stamp','body_hash','ok'}；ok=False 表示内容被改过或指纹缺失。"""
    s = stamp_of(html)
    body_hash = hashlib.sha256(STAMP_RE.sub("", html).encode("utf-8")).hexdigest()[:12]
    claimed = s.split(" · ")[0] if s else None
    return {"stamp": s, "body_hash": body_hash, "ok": bool(claimed) and claimed == body_hash}


def inspect_file(path):
    return inspect(read(path))
