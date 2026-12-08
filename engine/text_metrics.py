#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯文字计数（去标点、空白、符号）。

额度/卡密逻辑已迁到 card_state.py（本地累计消耗）与 quota_client.py（/api/checkin）。
本模块不再保存任何 Key 或额度台账。
"""
import unicodedata


def pure_text_count(value):
    """统计纯文字：只算字母/数字（中文按字母），去标点、空白、符号。"""
    if isinstance(value, dict):
        parts = []
        for ch in (value.get("chapters") or []):
            for p in (ch.get("paragraphs") or []):
                if isinstance(p, dict):
                    parts.append(str(p.get("clean") or p.get("text") or ""))
        text = "\n".join(parts)
    else:
        text = str(value or "")
    return sum(1 for ch in text if unicodedata.category(ch)[0] in ("L", "N"))


def count_sources(proj, primary_path="", primary_data=None, loader=None):
    """统计项目所有原稿的纯文字数；按 sha 缓存到 sources[].text_count。"""
    total = 0
    for src in (proj.get("sources") or []):
        if not isinstance(src, dict):
            continue
        path = str(src.get("path") or "")
        sha = str((src.get("line_base") or {}).get("source_sha256")
                  or src.get("sha256") or "")
        if "text_count" in src and sha and src.get("text_sha") == sha:
            total += int(src.get("text_count") or 0)
            continue
        if primary_data is not None and path and path == primary_path:
            n = pure_text_count(primary_data)
        elif loader and path:
            try:
                n = pure_text_count(loader(path))
            except Exception:
                continue
        else:
            continue
        src["text_count"] = n
        src["text_sha"] = sha
        total += n
    return total


def fmt_count(n):
    try:
        return "{:,}".format(int(n))
    except (TypeError, ValueError):
        return "0"


def selftest():
    assert pure_text_count("你好，世界！\nA1") == 6
    data = {"chapters": [{"paragraphs": [
        {"clean": "第一句，有标点。"},
        {"clean": "ABC 123"},
    ]}]}
    assert pure_text_count(data) == 6 + 3 + 3
    proj = {"sources": [
        {"path": "a.txt", "sha256": "s1"},
        {"path": "b.txt", "sha256": "s2"},
    ]}

    def _load(path):
        return {"chapters": [{"paragraphs": [
            {"clean": "你好，世界！" if path == "a.txt" else "A1"}]}]}

    assert count_sources(proj, loader=_load) == 6, proj
    assert proj["sources"][0]["text_count"] == 4, proj
    assert count_sources(proj, loader=lambda p: (_ for _ in ()).throw(RuntimeError())) == 6
    print("text_metrics selftest: 通过")


if __name__ == "__main__":
    selftest()
