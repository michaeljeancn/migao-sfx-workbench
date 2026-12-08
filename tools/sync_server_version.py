#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同步额度服务器的应用版本号（开发接口，不是客户端接口）。

用法：
  python tools/sync_server_version.py              # 把当前 APP_VERSION 推到服务器
  python tools/sync_server_version.py --get        # 读服务器当前版本
  python tools/sync_server_version.py --check      # 不一致时退出 1
  python tools/sync_server_version.py --version 1.2.3

Token 来源（按顺序）：
  1. 环境变量 MIGAO_DEV_TOKEN
  2. 仓库根目录 .local/dev_token（.local/ 已被 .gitignore 忽略）
Token 不会打印、不会进入 URL；请求头用 X-Dev-Token。
"""
import argparse
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "engine"))

import app_version
from quota_config import QUOTA_SERVICE

DEV_PATH = "/api/dev/version"
VERSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


def _token():
    tok = (os.environ.get("MIGAO_DEV_TOKEN") or "").strip()
    if tok:
        return tok
    p = os.path.join(ROOT, ".local", "dev_token")
    try:
        with io.open(p, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _url():
    return "{}{}?sharecode={}".format(
        QUOTA_SERVICE["base_url"].rstrip("/"), DEV_PATH,
        urllib.parse.quote(str(QUOTA_SERVICE.get("sharecode") or "")))


def _request(method, version=None, timeout=20):
    tok = _token()
    if not tok:
        raise RuntimeError(
            "缺少开发 Token：设置 MIGAO_DEV_TOKEN，或把 Token 写到 .local/dev_token")
    data = None
    headers = {"X-Dev-Token": tok, "User-Agent": "migao-sync-version"}
    if method == "POST":
        data = json.dumps({"version": version}, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(_url(), data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:160].replace("\n", " ")
        raise RuntimeError("HTTP %d %s" % (e.code, detail.strip()))
    except Exception as e:
        raise RuntimeError("连不上版本接口：%s" % e)


def get_version():
    d = _request("GET")
    return str(d.get("version") or "")


def set_version(version):
    v = str(version or "").strip()
    if not VERSION_RE.match(v):
        raise ValueError("版本号只允许 1-32 位字母数字 ._-：%r" % version)
    last = None
    for i in range(2):
        try:
            d = _request("POST", v)
            got = str(d.get("version") or "")
            if got and got != v:
                raise RuntimeError("服务器回读版本不一致：%s" % got)
            return got or v
        except RuntimeError as e:
            last = e
            # 数据库忙时服务端约定 503，稍后重试一次。
            if "HTTP 503" not in str(e) or i:
                raise
            time.sleep(1)
    raise last


def main():
    ap = argparse.ArgumentParser(description="同步额度服务器的应用版本号")
    ap.add_argument("--get", action="store_true", help="只读服务器当前版本")
    ap.add_argument("--check", action="store_true", help="与 APP_VERSION 比较，不一致退出 1")
    ap.add_argument("--version", default="", help="指定要推送的版本（默认 APP_VERSION）")
    a = ap.parse_args()
    try:
        if a.get:
            print(get_version())
            return 0
        if a.check:
            remote = get_version()
            local = app_version.APP_VERSION
            print("local=%s server=%s" % (local, remote))
            return 0 if remote == local else 1
        v = (a.version or app_version.APP_VERSION).strip()
        got = set_version(v)
        print("server version = %s" % got)
        return 0
    except Exception as e:
        print("版本同步失败：%s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
