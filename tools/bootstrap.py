#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把仓库缺的大件补齐：llama.cpp 运行时 + Qwen3.5-4B 权重。

    python tools/bootstrap.py            # 缺什么补什么，已有且校验通过就跳过
    python tools/bootstrap.py --check    # 只体检，不下载（CI / 打包前用）
    python tools/bootstrap.py --only model
    python tools/bootstrap.py --force    # 忽略已有文件，全部重下

为什么需要它
------------
仓库不存二进制（`runtime/`、`models/` 都在 .gitignore 里），但「模型在哪、
哪个版本、怎么校验」必须留在版本库里。上一个版本把三样东西分散在三个目录，
模型既不在仓库也不在打包清单里，结果桌面版**静默退回规则模式**，跑 13 秒就
\"出稿\"，谁都没发现。这个脚本就是那条断掉的链：清单（tools/assets.json）+
一条命令 = clone 之后管线是通的。

设计取舍
--------
* 纯标准库，Windows 自带 Python 就能跑，不需要 pip。
* 先下到 `.part` 再改名，中断不会留下半个坏文件冒充成品。
* 校验 sha256，不符就删掉并报错——绝不把不认识的权重喂给引擎。
* 多源回退：ModelScope 优先（国内快），失败自动换 HuggingFace。
* 不写死绝对路径，一切相对 migao-sfx/ 根目录。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)              # migao-sfx/
MANIFEST = os.path.join(HERE, "assets.json")
CACHE = os.path.join(ROOT, ".build", "_cache")

UA = "migao-sfx-bootstrap/1 (+https://github.com/michaeljeancn/migao-sfx-workbench)"
TTY = sys.stdout.isatty()          # 重定向到日志时不要刷 \r 进度条


# ---------------------------------------------------------------- 小工具

def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.1f %s" % (n, unit)
        n /= 1024.0


def sha256_of(path, label=""):
    h = hashlib.sha256()
    total = os.path.getsize(path)
    done = 0
    step = max(1, total // 20)
    nxt = step
    t0 = time.time()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
            done += len(chunk)
            if TTY and done >= nxt and total > 20 * (1 << 20):
                nxt += step
                pct = done * 100 // total
                print("\r  校验 %s %3d%%" % (label or "文件", pct), end="", flush=True)
    if TTY and total > 20 * (1 << 20):
        print("\r  校验 %s 100%%（%.1fs）" % (label or "文件", time.time() - t0))
    return h.hexdigest()


def download(urls, dest, size_hint=0):
    """按顺序尝试多个地址，成功返回 True。"""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    for i, url in enumerate(urls, 1):
        print("  源 %d/%d：%s" % (i, len(urls), url))
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            t0 = time.time()
            with urllib.request.urlopen(req, timeout=30) as r:
                total = int(r.headers.get("Content-Length") or size_hint or 0)
                done = 0
                nxt = 0
                with open(part, "wb") as f:
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if TTY and total and done >= nxt:
                            nxt = done + total // 20
                            pct = done * 100 // total
                            speed = done / max(0.1, time.time() - t0) / 1048576
                            print("\r  %s %3d%%  %s / %s  %.1f MB/s"
                                  % ("下载", pct, human(done), human(total), speed),
                                  end="", flush=True)
            print("\r  下载完成 %s（%.1fs）" % (human(os.path.getsize(part)), time.time() - t0))
            os.replace(part, dest)
            return True
        except Exception as e:                                  # noqa: BLE001
            print("\r  失败：%s: %s" % (type(e).__name__, str(e)[:120]))
            try:
                if os.path.exists(part):
                    os.remove(part)
            except OSError:
                pass
    return False


def extract_zip(zip_path, dest_dir, provides=()):
    os.makedirs(dest_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        # 压缩包可能是「一层目录包着所有文件」，否则直接铺到 dest_dir
        tops = {n.split("/")[0] for n in names if n.strip("/")}
        flatten = len(tops) == 1 and all("/" in n for n in names if n.strip("/"))
        z.extractall(dest_dir)
        if flatten:
            inner = os.path.join(dest_dir, tops.pop())
            for name in os.listdir(inner):
                src = os.path.join(inner, name)
                dst = os.path.join(dest_dir, name)
                if os.path.exists(dst):
                    shutil.rmtree(dst) if os.path.isdir(dst) else os.remove(dst)
                shutil.move(src, dst)
            shutil.rmtree(inner, ignore_errors=True)
    missing = [p for p in provides if not os.path.exists(os.path.join(dest_dir, p))]
    if missing:
        raise SystemExit("解压后缺关键文件：%s" % ", ".join(missing))
    print("  已解压到 %s" % os.path.relpath(dest_dir, ROOT))


# ---------------------------------------------------------------- 主流程

def target_of(item):
    return os.path.join(ROOT, item["dest"].replace("/", os.sep))


def ok(item):
    """文件在、且哈希对得上。

    压缩包解出来的运行时是**目录**，不能对整个目录算哈希：
    改判「provides 里点名的关键文件都在」。
    """
    p = target_of(item)
    if item.get("archive") == "zip":
        if not os.path.isdir(p):
            return False, "缺失"
        miss = [x for x in (item.get("provides") or [])
                if not os.path.exists(os.path.join(p, x))]
        if miss:
            return False, "缺文件：%s" % ", ".join(miss)
        return True, "OK（%d 个关键文件齐）" % len(item.get("provides") or [])
    if not os.path.exists(p):
        return False, "缺失"
    want = (item.get("sha256") or "").lower()
    if not want:
        return True, "存在（清单未给哈希）"
    got = sha256_of(p, os.path.basename(p))
    if got != want:
        return False, "哈希不符（%s… != %s…）" % (got[:12], want[:12])
    return True, "OK"


def install(item, force=False):
    p = target_of(item)
    good, why = (False, "force") if force else ok(item)
    if good:
        print("  ✓ %s：%s" % (item["id"], why))
        return True

    print("  → %s：%s，开始下载" % (item["id"], why))
    if os.path.exists(p) and not force:
        # 已有但不对：改名留档，避免直接覆盖掉用户手动放的文件
        stale = p + ".stale"
        try:
            if os.path.exists(stale):
                shutil.rmtree(stale) if os.path.isdir(stale) else os.remove(stale)
            shutil.move(p, stale)
            print("  旧文件改名保留：%s" % os.path.basename(stale))
        except OSError:
            pass

    os.makedirs(CACHE, exist_ok=True)
    fname = os.path.basename(item["dest"]) or (item["id"] + ".zip")
    tmp = os.path.join(CACHE, fname)
    if not download(item["urls"], tmp, item.get("size") or 0):
        print("  ✗ %s：所有源都失败" % item["id"])
        return False

    want = (item.get("sha256") or "").lower()
    if want:
        got = sha256_of(tmp, fname)
        if got != want:
            os.remove(tmp)
            print("  ✗ %s：下载内容 sha256 不符，已删除。\n     期望 %s\n     实际 %s"
                  % (item["id"], want, got))
            return False
        print("  ✓ 哈希校验通过 %s…" % got[:12])

    if item.get("archive") == "zip":
        extract_zip(tmp, p, item.get("provides") or [])
        os.remove(tmp)
    else:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        os.replace(tmp, p)
        print("  已放置 %s（%s）" % (os.path.relpath(p, ROOT), human(os.path.getsize(p))))
    return True


def extra_models(items):
    """体检用：列出 models/ 下不在资产清单里的 .gguf（历史对照遗留）。"""
    want = {os.path.basename(it["dest"]) for it in items if it["dest"].endswith(".gguf")}
    d = os.path.join(ROOT, "models")
    if not os.path.isdir(d):
        return []
    return sorted(f for f in os.listdir(d)
                  if f.lower().endswith(".gguf") and f not in want)


def main():
    ap = argparse.ArgumentParser(description="拉取 llama.cpp 运行时与本地模型权重")
    ap.add_argument("--check", action="store_true", help="只体检，不下载")
    ap.add_argument("--only", choices=["runtime", "model"], help="只处理其中一项")
    ap.add_argument("--force", action="store_true", help="忽略已有文件，重下")
    a = ap.parse_args()

    with open(MANIFEST, encoding="utf-8") as f:
        man = json.load(f)
    items = man["items"]
    if a.only:
        key = "runtime" if a.only == "runtime" else "models"
        items = [it for it in items if it["dest"].startswith(key)]
        if not items:
            print("清单里没有 --only %s 对应的条目" % a.only)
            return 2

    print("资产清单：%s" % os.path.relpath(MANIFEST, ROOT))
    print("安装根目录：%s\n" % ROOT)

    if a.check:
        bad = 0
        for it in items:
            good, why = ok(it)
            print("  %s %-26s %s" % ("✓" if good else "✗", it["id"], why))
            bad += 0 if good else 1
        print()
        if bad:
            print("缺 %d 项。补齐全：python tools/bootstrap.py" % bad)
            return 1
        extra = extra_models(items)
        if extra:
            print("提示：清单外模型 %d 个（%s）；不参与产品，可在确认后清理：%s"
                  % (len(extra), ", ".join(extra), os.path.join(ROOT, "models")))
        print("全部就绪，桌面版可以走「本地模型通读全文」。")
        return 0

    failed = 0
    for it in items:
        print("[%s] %s" % (it["id"], it.get("title") or ""))
        if not install(it, force=a.force):
            failed += 1
        print()
    if failed:
        print("有 %d 项没装好。" % failed)
        print("国内网络访问 GitHub Release 常被限速：可以只下模型（--only model），")
        print("运行时手动放到 migao-sfx/runtime/ 亦可。")
        return 1
    print("全部就绪。验证：python engine/serve.py --list")
    return 0


if __name__ == "__main__":
    sys.exit(main())
