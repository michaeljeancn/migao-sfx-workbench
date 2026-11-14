"""数据文件加载：仓库通用版 + 本机专属版自动合并。

2026-11-14 仓库要公开，书味库 / 避用词 / 素材覆盖里的**具体书条目**
属于用户数据（含书名、角色专名、本人风格设定），不能进公开仓库。

约定：
    book_tone.json        ← 入库，只留通用规则（family_words / scene_modifiers）
    book_tone.local.json  ← 不入库，具体书的基调卡
    exclusion_terms.json / .local.json   ← 同上（books / places / notes）
    sfx_material.json    / .local.json   ← 同上（books / book_overrides）

读的时候用本模块的 load()，它把 .local 合并回基础结构；
本机效果与拆分前完全一致，公开仓库里则不含任何一本书的设定。

命令行用法（排查用）：
    python datafiles.py book_tone.json      # 打印合并后某本书是否在
"""
import json
import os

# 这些键是「按书」的，允许由 .local 覆盖/补充
MERGE_KEYS = ("books", "book_overrides", "places", "notes")


def local_path_for(path):
    """book_tone.json → 同目录 book_tone.local.json"""
    d = os.path.dirname(os.path.abspath(path))
    stem = os.path.splitext(os.path.basename(path))[0]
    return os.path.join(d, stem + ".local.json")


def load(path, keys=MERGE_KEYS):
    """读 JSON，并把 <stem>.local.json 里的按书条目合并进来。

    .local 不存在（别人 clone 的公开仓库）时原样返回基础结构，
    调用方拿到的是「没有这本书」的通用数据 —— 与拆分前「书不在库里」等价。
    """
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    lp = local_path_for(path)
    if not os.path.exists(lp):
        return data
    try:
        with open(lp, encoding="utf-8") as f:
            extra = json.load(f)
    except (OSError, ValueError):
        return data            # 本机文件坏了不该拖垮整条链路
    if not isinstance(extra, dict):
        return data
    for k in keys:
        part = extra.get(k)
        if not isinstance(part, dict) or not part:
            continue
        base = data.get(k)
        if not isinstance(base, dict):
            base = {}
            data[k] = base
        base.update(part)
    return data


def save_base(path, data, keys=MERGE_KEYS):
    """写回基础文件时，把按书条目踢出去（它们只属于 .local）。

    用于 style_picker 之类「改库」的路径：新卡进 .local，基础文件保持通用。
    """
    base = dict(data)
    lp = local_path_for(path)
    local = {}
    if os.path.exists(lp):
        try:
            with open(lp, encoding="utf-8") as f:
                local = json.load(f) or {}
        except (OSError, ValueError):
            local = {}
    for k in keys:
        v = base.pop(k, None)
        if isinstance(v, dict) and v:
            local.setdefault(k, {}).update(v)
        base[k] = {}            # 基础文件保留空结构，读代码不必判 None
    with open(path, "w", encoding="utf-8") as f:
        json.dump(base, f, ensure_ascii=False, indent=2)
    if local:
        with open(lp, "w", encoding="utf-8") as f:
            json.dump(local, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    import sys
    p = sys.argv[1] if len(sys.argv) > 1 else "book_tone.json"
    d = load(p)
    print("基础文件:", os.path.abspath(p))
    lp = local_path_for(p)
    print("本机覆盖:", lp, "（存在）" if os.path.exists(lp) else "（不存在）")
    for k in MERGE_KEYS:
        v = d.get(k)
        if isinstance(v, dict):
            print("  %-16s %d 条: %s" % (k, len(v), list(v)[:6]))
