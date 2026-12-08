#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发布 GitHub Release，并把版本号同步到额度服务器。

前置条件：
  - 已 bump engine/app_version.py，并完成 release_app.py 打包；
  - 源码、tag 已推送到 GitHub（脚本会检查远端 tag，不替你提交）；
  - .build/release/migao-sfx_<version>_windows_x64.zip 存在。

用法：
  python tools/publish_release.py --dry-run
  python tools/publish_release.py
  python tools/publish_release.py --formal --notes docs/发布_xxx.md

GitHub Token 从 git credential 读取；开发 Token 由 sync_server_version.py 读取。
"""
import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "engine"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import app_version
import sync_server_version as SV


API = "https://api.github.com"


def run(cmd):
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout or "").strip()[:300])
    return (p.stdout or "").strip()


def repo_info():
    url = run(["git", "config", "--get", "remote.origin.url"])
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?$", url)
    if not m:
        raise RuntimeError("无法从 origin 解析 GitHub 仓库：%s" % url)
    return m.group(1), m.group(2)


def github_token():
    p = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    for line in (p.stdout or "").splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1]
    raise RuntimeError("git credential 里没有 GitHub Token")


def api(method, url, token, data=None, ctype="application/json"):
    body = None
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8") if ctype == "application/json" else data
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "migao-publish-release",
        "Content-Type": ctype,
    }
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=120) as r:
        raw = r.read().decode("utf-8", "replace")
        return json.loads(raw) if raw else {}


def release_body(version, asset, size, sha, notes="", formal=False):
    body = """## 米稿 v{ver} {kind}

### 发行包
- 文件：`{asset}`
- 平台：Windows x64 绿色版
- 大小：{size:,} 字节
- SHA256：`{sha}`
- 解压后双击 `bin\\migao-sfx.exe`

### 说明
- {note}
""".format(ver=version, kind="正式版" if formal else "测试版",
           asset=asset, size=size, sha=sha,
           note="本版为正式版。" if formal else "本版为测试版，正式版待用户测试稳定后升级。")
    if notes:
        body += "\n---\n\n" + notes.strip() + "\n"
    return body


def main():
    ap = argparse.ArgumentParser(description="发布 GitHub Release 并同步服务器版本号")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不发请求")
    ap.add_argument("--formal", action="store_true", help="正式版名称（默认标注测试版；均不使用 GitHub 预发布标记）")
    ap.add_argument("--notes", default="", help="附加到 Release 正文的 Markdown 文件")
    a = ap.parse_args()

    ver = app_version.APP_VERSION
    if not SV.VERSION_RE.match(ver):
        raise SystemExit("版本号不合法：%r" % ver)
    tag = "v" + ver
    asset = "migao-sfx_%s_windows_x64.zip" % ver
    zip_path = os.path.join(ROOT, ".build", "release", asset)
    if not os.path.exists(zip_path):
        raise SystemExit("找不到发行包：%s\n先运行 python engine/release_app.py" % zip_path)
    sha = hashlib.sha256(open(zip_path, "rb").read()).hexdigest()
    size = os.path.getsize(zip_path)

    owner, repo = repo_info()
    remote_tag = run(["git", "ls-remote", "--tags", "origin", "refs/tags/" + tag])
    if not remote_tag:
        raise SystemExit("远端没有 tag %s：先 git tag %s && git push origin %s" % (tag, tag, tag))
    dirty = run(["git", "status", "--porcelain"])
    if dirty:
        raise SystemExit("工作区不干净，先把发布改动提交/推送：\n" + dirty[:800])

    notes = ""
    if a.notes:
        notes = io.open(a.notes, encoding="utf-8").read()

    if a.dry_run:
        print("repo=%s/%s tag=%s asset=%s" % (owner, repo, tag, asset))
        print("zip=%s size=%d sha256=%s" % (zip_path, size, sha))
        print("test_version=%s server=%s" % (not a.formal, SV._url()))
        print("dry-run：未发任何请求")
        return 0

    token = github_token()
    base = "%s/repos/%s/%s" % (API, owner, repo)
    try:
        rel = api("GET", base + "/releases/tags/" + tag, token)
        print("Release 已存在：%s" % rel.get("html_url"))
        assets = {x.get("name"): x for x in (rel.get("assets") or [])}
        if asset in assets and int(assets[asset].get("size") or 0) != size:
            raise SystemExit(
                "Release 资产大小与本地不一致：远端 %s，本地 %s；请先核对再发布"
                % (assets[asset].get("size"), size))
        if asset not in assets:
            print("补传资产：%s" % asset)
            with open(zip_path, "rb") as f:
                data = f.read()
            api("POST", "https://uploads.github.com/repos/%s/%s/releases/%s/assets?name=%s"
                % (owner, repo, rel["id"], asset), token, data=data, ctype="application/zip")
        if rel.get("draft") or rel.get("prerelease"):
            rel = api("PATCH", base + "/releases/" + str(rel["id"]), token,
                      {"draft": False, "prerelease": False})
            print("Release 已发布（非预发布）：%s" % rel.get("html_url"))
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        body = release_body(ver, asset, size, sha, notes, a.formal)
        rel = api("POST", base + "/releases", token, {
            "tag_name": tag,
            "name": tag if a.formal else tag + "（测试版）",
            "body": body,
            "draft": True,
            "prerelease": False,
        })
        with open(zip_path, "rb") as f:
            data = f.read()
        api("POST", "https://uploads.github.com/repos/%s/%s/releases/%s/assets?name=%s"
            % (owner, repo, rel["id"], asset), token, data=data, ctype="application/zip")
        rel = api("PATCH", base + "/releases/" + str(rel["id"]), token,
                  {"draft": False, "prerelease": False})
        print("Release 已创建：%s" % rel.get("html_url"))

    try:
        got = SV.set_version(ver)
        print("服务器版本已同步：%s" % got)
    except Exception as e:
        print("Release 已发布，但服务器版本同步失败：%s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
