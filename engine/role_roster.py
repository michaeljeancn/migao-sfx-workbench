#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""角色名册复核：模型整体判断「谁是角色」，只改 cast 名册，不动台词归属。

用户 11-26 定的流程：规则做结构化、模型在整块里整体判断、确认页只做纠正。
现实现里名册由规则从叙述抽名字（半精灵/管家/魔女这类身份词会混进来），
模型只在 8192 窗口里填 suggest，没做「整体判断谁是角色」这一步。

本模块补上这一步，且严格限定边界：
  · 只在云端后端跑（本地 4B 窗口装不下整块，退回规则名册兜底）；
  · 输入全书候选名册 + 每人的证据（小传/台词数），一次调用整体判断；
  · 输出 keep / merge / drop 裁决，只改写各章 cast 的 name/desc，
    **绝不碰 blocks 的 pred/suggest** —— 台词归属判定逻辑与准确率基线不变；
  · 裁决缓存到项目「角色名册.json」，带原文指纹，原文没变不重复调 API；
  · 模型失败/解析空 → 保持规则名册，错误如实上报，不静默降级。

对应表 role_alias 是「谁是谁」的唯一真源；本模块产出的 merge 会写回那里
（src=model），用户仍可在对应表页纠正，纠正优先于模型裁决。
"""
import hashlib
import io
import json
import meter
import os
import re

VERSION = "2"
CACHE_NAME = "角色名册.json"

# 约束以自然语言写进任务书（用户 11-26 原文口径）：
#   同一人全书同名；不许用他/她/某人/众人当角色名；角色＝说过话的人；
#   身份词/修饰语不是角色；实在不行保留，交确认页纠正。
SYS = (
    "你是长篇有声书的角色名册审校员。给你的是规则从正文里抽出的候选人物名单，"
    "每人的证据含小传（正文里介绍他的句子）与台词数。"
    "请整体判断：哪些是真正独立说话的角色，哪些只是身份词、种族/职业、修饰语或代称，"
    "哪些其实是同一个人的不同写法。只输出 JSON，不要解释。"
)

_REQ = (
    "规则：\n"
    "1. 角色＝真正说过话的独立人物；只在叙述里被提到的身份词、种族、职业、"
    "泛称（如「半精灵」「管家」「魔女」「伯爵」单独出现）不是角色，除非它就是"
    "这个人唯一在用的名字且确实有独立台词。\n"
    "2. 同一人全书只用同一个名字；拿两个写法是同一人时，保留最完整、最常出现的"
    "那个作为规范名，另一个归并过去。\n"
    "3. 不要用「他」「她」「某人」「众人」「那人」这类代词当角色名。\n"
    "4. 拿不准就保留（action=keep），把判断留给人；不要因为证据少就删掉真角色。\n"
    "5. 「系统」是系统声部，必须保留。\n\n"
    "输出格式：一个 JSON 对象，键是候选名，值是 "
    '{"action":"keep|merge|drop","to":"归并到的规范名（merge 时必填）",'
    '"why":"不超过20字的理由"}。只输出这个 JSON。\n\n'
)


def fingerprint(data, result):
    """原文 + 规则名册 → 缓存键。原文没变就不重判，避免每次开工程都烧 API。"""
    h = hashlib.sha256()
    h.update(VERSION.encode("utf-8"))
    h.update((data.get("source") or "").encode("utf-8"))
    for ch in (data or {}).get("chapters") or []:
        for p in ch.get("paragraphs") or []:
            h.update(("%s\x01%s\x02" % (p.get("line"), p.get("text") or "")).encode("utf-8"))
    for title in sorted((result or {}).get("chapters") or {}):
        names = sorted(str(e.get("name") or "")
                       for e in ((result["chapters"][title] or {}).get("cast") or []))
        h.update((title + "\x03" + "|".join(names)).encode("utf-8"))
    return h.hexdigest()[:16]


def _collect(result):
    """从判定结果里收集全书名册：name → {desc, lines, chapters, level}。
    lines 只作为证据展示，取自 blocks 的 pred（不改它）。"""
    by = {}
    for title, ch in (result.get("chapters") or {}).items():
        for e in (ch.get("cast") or []):
            n = e and e.get("name")
            if not n:
                continue
            r = by.setdefault(n, {"name": n, "desc": "", "lines": 0,
                                  "chapters": 0, "level": e.get("level") or ""})
            if not r["desc"] and e.get("desc"):
                r["desc"] = e["desc"]
            if not r["level"] and e.get("level"):
                r["level"] = e["level"]
        seen = set()
        for b in (ch.get("blocks") or {}).values():
            p = b.get("pred")
            if p and p != "未定" and p in by:
                by[p]["lines"] += 1
                seen.add(p)
        for n in seen:
            by[n]["chapters"] += 1
    return [by[k] for k in sorted(by, key=lambda x: -by[x]["lines"])]


def build_prompt(rows, limit=120):
    """把候选名册压成一份任务书；每人给小传（截短）与台词数作为整体判断证据。"""
    lines = []
    for r in rows[:limit]:
        desc = re.sub(r"\s+", " ", str(r.get("desc") or "")).strip()[:90]
        lines.append("- %s｜台词%d句/出场%d章｜%s"
                     % (r["name"], r.get("lines", 0), r.get("chapters", 0), desc))
    return (_REQ + "【候选名册】（共 %d 人）\n%s\n"
            % (len(rows[:limit]), "\n".join(lines)))


_DOT_MIX = str.maketrans({"。": ".", "·": ".", "．": ".", "・": "."})


def _key(s):
    """名字归一：点号统一 + 去空白。

    模型会把 `德亚.卡文迪许` 写成 `德亚。卡文迪许`（全角句号，12-16 实测
    4B 236 条全是这样），按原样比对一条都匹配不上，整份裁决被丢掉、
    roster_fail=1，看起来像「模型判断不了」，实际是解析器太严。
    """
    s = str(s or "").strip().translate(_DOT_MIX)
    return re.sub(r"\s+", "", s)


# 单条裁决的完整形态：`"名字": { ... }`，花括号内不允许再套花括号。
# 模型输出被 max_tokens 截断时（4B 上限 1500，一次塞 120 人装不下），
# 整段 json.loads 必失败；用这条正则逐条捞，截断只损失尾巴那一条。
_PAIR_RX = re.compile(r'"[^"\n]+"\s*:\s*\{[^{}]*\}')


def parse_verdict(raw, names):
    """解析模型 JSON；只认候选名单内的名字，merge 目标也必须在名单内。

    12-16 修：整段解析失败时**逐条捞回**，不再一破全丢。实测 4B 返回
    3038 字、断在 `"why": "种族`（未闭合），原实现直接 return {}，
    236 条裁决全废、roster_fail=1，看起来像「模型判断不了」。
    """
    raw = re.sub(r"</?think>", "", raw or "")
    m = re.search(r"\{.*\}", raw, re.S)
    got = None
    if m:
        try:
            got = json.loads(m.group(0))
        except Exception:
            got = None
    if not isinstance(got, dict):
        got = {}
        for pm in _PAIR_RX.finditer(raw):
            try:
                one = json.loads("{" + pm.group(0) + "}")
            except Exception:
                continue
            if isinstance(one, dict):
                got.update(one)
    if not isinstance(got, dict):
        return {}
    allowed = set(names)
    # 归一名 → 原名（保留原文写法，写回时才不会被改成模型拼的变体）
    by_key = {}
    for n in names:
        by_key.setdefault(_key(n), n)
    out = {}
    for k, v in got.items():
        k = str(k).strip()
        real = k if k in allowed else by_key.get(_key(k))
        if not real or not isinstance(v, dict):
            continue
        act = str(v.get("action") or "").strip().lower()
        if act not in ("keep", "merge", "drop"):
            continue
        to = str(v.get("to") or "").strip()
        if act == "merge":
            tgt = to if to in allowed else by_key.get(_key(to))
            if not tgt:
                act = "keep"      # 归并目标不在名册里 → 不敢并，保留
            else:
                to = tgt
        out[real] = {"action": act, "to": to if act == "merge" else "",
                     "why": str(v.get("why") or "")[:40]}
    return out


def apply(result, verdict):
    """把裁决应用到 cast 名册。只改 name，不动 blocks 的 pred/suggest，也不碰对应表。

    对应表 role_alias 里 src=user 的人工归因为是唯一真源，模型绝不写它——
    用户的纠正永远优先。merge 只在 cast 名册里改名（同章已有规范名则去重），
    台词数由角色表按 pred 统计，这里不动 blocks。drop 只从 cast 移除。
    """
    if not verdict:
        return {}
    merge = {k: v["to"] for k, v in verdict.items() if v.get("action") == "merge"}
    drop = {k for k, v in verdict.items() if v.get("action") == "drop"}
    st = {"merge": 0, "drop": 0}
    for title, ch in (result.get("chapters") or {}).items():
        old = ch.get("cast") or []
        new, seen = [], set()
        for e in old:
            n = e.get("name")
            if not n or n in drop:
                st["drop"] += 1
                continue
            if n in merge:
                e = dict(e)
                e["name"] = merge[n]
                st["merge"] += 1
            nn = e.get("name")
            if nn in seen:
                continue
            seen.add(nn)
            new.append(e)
        ch["cast"] = new
    return st


def judge(data, result, backend, path=None):
    """整体判断名册。返回 (verdict, stats)；失败返回 ({}, stats) 让规则兜底。

    **云端与本地 4B 走同一条路径**（12-16 修）：原实现按 grammar_ok 把本地
    直接跳过，导致两次测试的数据条件不同。这一层的 prompt 只有几十行文本，
    本地窗口装得下；装不下整章正文的是别的层。
    """
    stats = {"roster_model": 0, "roster_fail": 0}
    if backend is None:
        return {}, stats                      # 无后端：规则兜底，不调 API
    rows = _collect(result)
    if not rows:
        return {}, stats
    fp = fingerprint(data, result)
    cache_path = os.path.join(path, CACHE_NAME) if path else None
    if cache_path and os.path.exists(cache_path):
        try:
            c = json.load(io.open(cache_path, encoding="utf-8"))
            if c.get("fp") == fp and c.get("version") == VERSION:
                stats["roster_cached"] = len(c.get("verdict") or {})
                return c.get("verdict") or {}, stats
        except Exception:
            pass
    # 分批：本地 4B 的 max_tokens=1500，一次 120 人要输出约 4800 字，
    # 实测必被截断（返回停在 `"why": "种族`）。40 人/批实测 6 批里 3 批
    # 卡在 2990 字（≈1500 token）各丢 2 条；30 人/批约 2250 字，安全。
    # 云端走同一口径，保证两边数据条件一致。
    BATCH = 30
    verdict = {}
    fails = 0
    for i in range(0, len(rows), BATCH):
        part = rows[i:i + BATCH]
        prompt = build_prompt(part, limit=BATCH)
        try:
            meter.begin("名册复核")
            raw = backend.complete(SYS, prompt)
        except Exception as e:
            fails += 1
            stats["roster_error"] = str(e)[:200]
            continue
        verdict.update(parse_verdict(raw, [r["name"] for r in part]))
    stats["batches"] = (len(rows) + BATCH - 1) // BATCH
    if not verdict:
        stats["roster_fail"] = 1
        stats.setdefault("roster_error", "模型返回无法解析")
        return {}, stats
    if fails:
        stats["roster_fail_batches"] = fails
    stats["roster_model"] = len(verdict)
    if cache_path:
        try:
            with io.open(cache_path, "w", encoding="utf-8", newline="\n") as f:
                json.dump({"version": VERSION, "fp": fp, "verdict": verdict},
                          f, ensure_ascii=False, indent=1)
        except Exception:
            pass
    return verdict, stats
