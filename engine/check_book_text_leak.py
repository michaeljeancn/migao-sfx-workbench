# -*- coding: utf-8 -*-
"""小说原文泄漏闸门（2026-11-12 用户口径）。

规则（用户原话）：
  「和全文正文相关的内容剔除在 Git 之外，但结论、针对性的各种调整可以保留，
    零星词句（少于 200 字的分段），都没有问题。」

所以判定不是"出现任何一个字就算违规"，而是：
  · 入库文件里出现 **≥ 200 字连续原文**（去空白后比对）→ 违规
  · 少于 200 字的引用、举例、判据 → 允许

做法：
  1. 把每本书正文按「去空白后的字符流」处理（换行、空格、全角空格都不算差异）；
  2. 以 200 字为窗口、40 字为步长取所有窗口，存成集合（只存哈希，省内存）；
  3. 扫描 `git ls-files`（或指定文件）的文本内容，同样按 200 字窗口滑一遍；
  4. 命中即报「文件 + 书 + 首次命中位置」。

用法：
  python check_book_text_leak.py                       # 扫全部入库文件
  python check_book_text_leak.py --files a.md b.html   # 只扫指定文件
  python check_book_text_leak.py --window 200 --step 40
退出码：0 无违规；1 有违规（可直接用于提交前闸门）。
"""
import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def _find_book(name):
    """书稿留在本机、不放仓库：从引擎目录向上找，再找 .local/其他书样本。

    2026-11-14 目录收敛后引擎在 migao-sfx/engine/，书稿在仓库根的上一层；
    其它书的样本归到 migao-sfx/.local/其他书样本/。都找不到就返回空（跳过该书）。
    """
    cands = []
    d = HERE
    for _ in range(4):
        cands.append(os.path.join(d, name))
        cands.append(os.path.join(d, ".local", "其他书样本", name))
        d = os.path.dirname(d)
    for p in cands:
        if os.path.exists(p):
            return p
    return ""


def _book_candidates(extra=()):
    """自动发现本机书稿（.txt）：仓库根、各级上级、.local/其他书样本/，以及外部指定目录。

    仓库搬出书稿目录后（2026-12-04），自动发现走不到书稿所在的那棵树，
    主书会静默漏扫。所以额外接受三类来源，按优先级：
      --book-dir 参数 > 环境变量 MIGAO_BOOK_DIRS > .local/book_dirs.json
    三者都只影响「去哪找别人的书」，不写死任何路径。

    不写死任何书名 —— 这是给其他用户的产品，别人的书放在哪都能扫到；
    仓库本身不含这些文件（.gitignore 已覆盖），所以公开也没关系。
    """
    roots, d = [], HERE
    for _ in range(4):
        roots.append(d)
        roots.append(os.path.join(d, ".local", "其他书样本"))
        d = os.path.dirname(d)
    roots.extend([x for x in extra if x])
    found, seen = [], set()
    for r in roots:
        if not os.path.isdir(r):
            continue
        for fn in sorted(os.listdir(r)):
            if not fn.lower().endswith(".txt"):
                continue
            p = os.path.join(r, fn)
            if not os.path.isfile(p) or p in seen:
                continue
            seen.add(p)
            found.append((os.path.splitext(fn)[0], p))
    return found


# 本机书稿（不进 Git）；自动发现，缺哪本就不扫哪本，不报错
BOOKS = _book_candidates()

# 评审页产物：单页评审由 review_harness 生成、内联本章数据（本机开发用，不入库）；
# 桌面包里的 评审_应用版.html 由 make_app_page 清空数据后生成。两者都属生成物，
# 必然含正文，因此不参与「入库文件泄漏」扫描。
ALLOW = (
    "script_ch1.json",
    "评审_主书_第一章.html",
    "评审_应用版.html",
    "评审_样章_第一章.html",
    "ch1_reference_profile.json",
    "ch1_reference_profile.local.json",
)

MAX_FILE_BYTES = 8 * 1024 * 1024
TEXT_EXT = (".md", ".py", ".json", ".html", ".txt", ".zon", ".zig", ".js", ".css", ".yaml", ".yml")


def norm(text):
    """去所有空白字符，得到连续字符流。"""
    return "".join(text.split())


def windows_of(stream, size, step):
    """→ set(sha1 前 16 位, 起始下标)"""
    out = {}
    if len(stream) < size:
        return out
    for i in range(0, len(stream) - size + 1, step):
        h = hashlib.sha1(stream[i:i + size].encode("utf-8")).hexdigest()[:16]
        out.setdefault(h, i)
    return out


def git_files():
    p = subprocess.run(["git", "-c", "core.quotepath=false", "ls-files", "-z"],
                       cwd=ROOT, capture_output=True)
    return [f for f in p.stdout.decode("utf-8").split("\0") if f]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", nargs="*", help="只扫这些文件（默认扫 git 入库文件）")
    ap.add_argument("--window", type=int, default=200, help="连续原文阈值（字），默认 200")
    ap.add_argument("--step", type=int, default=40, help="窗口步长，默认 40")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--book-dir", nargs="*",
                    help="额外书稿目录（仓库不在书稿目录下时用；也可设 MIGAO_BOOK_DIRS）")
    a = ap.parse_args()

    extra = list(a.book_dir or [])
    if not extra:
        env = os.environ.get("MIGAO_BOOK_DIRS", "")
        extra = [x for x in re.split(r"[;；]", env) if x.strip()]
    if not extra:
        cfg = os.path.join(ROOT, ".local", "book_dirs.json")
        if os.path.exists(cfg):
            try:
                extra = [x for x in json.load(io.open(cfg, encoding="utf-8")) if x]
            except Exception:
                extra = []
    books_found = (BOOKS + _book_candidates(extra)) if extra else BOOKS
    seen_paths = set()
    books = {}
    for name, path in books_found:
        if path in seen_paths:
            continue
        seen_paths.add(path)
        if not os.path.exists(path):
            continue
        stream = norm(io.open(path, encoding="utf-8", errors="ignore").read())
        books[name] = (path, stream, windows_of(stream, a.window, a.step))
        if not a.quiet:
            print("书：《%s》正文 %d 字，%d 个 %d 字窗口" % (name, len(stream), len(books[name][2]), a.window))
    if not books:
        print("没找到任何书稿正文，闸门无法执行 —— 视为失败。")
        return 1

    files = a.files if a.files else git_files()
    scanned = skipped = 0
    hits = []
    for rel in files:
        if any(rel.endswith(x) for x in ALLOW):
            skipped += 1
            continue
        # Windows 上 "剧本\..\书名.txt" 这类混合分隔符会解析失败，先规范化
        path = rel if os.path.isabs(rel) else os.path.abspath(os.path.join(ROOT, rel))
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_FILE_BYTES:
            continue
        if not rel.lower().endswith(TEXT_EXT):
            continue
        try:
            raw = io.open(path, encoding="utf-8", errors="ignore").read()
        except Exception:
            continue
        scanned += 1
        stream = norm(raw)
        if len(stream) < a.window:
            continue
        for i in range(0, len(stream) - a.window + 1, a.step):
            h = hashlib.sha1(stream[i:i + a.window].encode("utf-8")).hexdigest()[:16]
            for name, (_p, _s, idx) in books.items():
                if h in idx:
                    hits.append((rel, name, i))
                    break
            if hits and hits[-1][0] == rel:
                break

    print()
    if hits:
        print("=== 违规：发现 ≥%d 字连续原文 ===" % a.window)
        for rel, name, pos in hits:
            print("  %s  ← 《%s》（该文件第 %d 字起命中）" % (rel, name, pos))
        print("违规文件 %d 个；样章放行 %d 个；已扫 %d 个文件。" % (len(hits), skipped, scanned))
        return 1
    print("通过：已扫 %d 个文件，未发现 ≥%d 字连续原文；样章放行 %d 个。" % (scanned, a.window, skipped))
    return 0


if __name__ == "__main__":
    sys.exit(main())
