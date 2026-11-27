# -*- coding: utf-8 -*-
"""身份称呼的**位置级**归属台账。

「魔女」「伯爵」这类词是类名，不是某个人的别名：一本书里可以同时有四个
魔女、三家伯爵。样章往往只有一个，规则还会因此算出「全书唯一」——样本
越干净，错得越彻底。所以这里只按**处**记账：哪章哪行的身份词在说话人
位置、这一处指谁；词级对应表永远不收身份词。

台账存在 角色别名.json 的 generic 字段：

    {身份词: {"章号|行号": {line, chapter, text, speech, before, after,
                            who, src, why}}}

src = "" 未判 / "model" 模型判的 / "user" 你改的（重判不覆盖人工）。
"""
import io
import json
import os
import re

VERSION = "1"

try:
    from role_rules import _IDENT as _IDS
except Exception:
    _IDS = ()

_WORDS = sorted([w for w in (_IDS or ()) if w], key=len, reverse=True)
_WORD_RE = re.compile("|".join(re.escape(w) for w in _WORDS)) if _WORDS else None

# 说话动词：必须紧跟身份词，才算它在说话
_SPEAK = re.compile(r"(道|说|问|喊|笑|答|叹|催促|嘟囔|冷哼|低语|开口|沉声|轻声|嚷|吼)")
# 受话人结构：「德亚看着魔女道」说话人是德亚
_ADDR = re.compile(r"(看着|看向|望着|盯着|注视|注视着|打量|瞥了|扫了|对着|朝|向|跟|和|与|询问)")
# 集合量词：「两位魔女」「所有伯爵」不是一个人
_QUANT = re.compile(r"(两|三|四|五|六|七|八|九|十|众|所有|一群|几位|数名|多名|一众|全|诸|每|任何)")
# 身份词落在从句里：「没想到魔女大人会询问他的名字，忙不迭回道」说话人是男子。
_SUB = re.compile(r"(没想到|没料到|察觉|发现|意识|看到|看见|听见|听到|想到|想起|"
                  r"知道|感觉|感到|鉴于|关于|对于|除了|因为|虽然|如果|由于|随着|趁着|等到|直到)")
_DIALOG = ("dialogue", "mixed", "inner", "speech_cont")

_SYS = ("你是有声书的对白归属判定器。判断指定称呼在原文里指的是谁。"
        "只从候选里选一个名字；候选里没有、或这一处看不出指谁，就写「未定」，不要猜。"
        "只输出 JSON：{\"who\":\"名字\"}")


def _clip(s):
    return re.sub(r"\s+", " ", (s or "").strip())[:120]


def _mask_quotes(t):
    """把引号内容等长抹掉，索引仍可对回原文（缩短字符串会让位置全错）。"""
    out = list(t or "")
    for a, b in (("“", "”"), ("‘", "’")):
        start = -1
        for i, c in enumerate(out):
            if c == a and start < 0:
                start = i
            elif c == b and start >= 0:
                for k in range(start, i + 1):
                    out[k] = "，"
                start = -1
    start = -1                       # ASCII 双引号起止同字符，只能交替配对
    for i, c in enumerate(out):
        if c == "\"":
            if start < 0:
                start = i
            else:
                for k in range(start, i + 1):
                    out[k] = "，"
                start = -1
    return "".join(out)


def _is_spot(raw, mask, m):
    """身份词在这一段是不是说话人本身（不是呼语、受话人、集合称呼）。"""
    w = m.group(0)
    s, e = m.span()
    left = mask[max(0, s - 14):s]
    cut = max(left.rfind(c) for c in "，。；！？、\n")
    head = left[cut + 1:]
    if _ADDR.search(head) or _QUANT.search(head[-3:]) or _SUB.search(head):
        return False
    # 「魔女，要不要喝杯红茶？」是对着她说话，不是她在说
    if re.match(re.escape(w) + r"[，,]\s*[“\"‘]", raw[s:]):
        return False
    return bool(_SPEAK.search(mask[e:e + 36]))


def _around(paras, i, step):
    out = []
    j = i + step
    while len(out) < 2 and 0 <= j < len(paras):
        p = paras[j] or {}
        t = p.get("clean") or p.get("text") or ""
        if t.strip():
            out.append(t)
        j += step
    return list(reversed(out)) if step < 0 else out


def collect(data, scope=None):
    """扫出身份词出现在说话人位置的每一处。只登记，不判是谁。

    scope 是章号下标列表；传了就只扫这些章（样章阶段）。
    """
    out = {}
    if _WORD_RE is None:
        return out
    for ci, ch in enumerate(data.get("chapters") or []):
        if scope is not None and ci not in scope:
            continue
        paras = ch.get("paragraphs") or []
        for i, p in enumerate(paras):
            if p.get("kind") not in _DIALOG:
                continue
            raw = p.get("action_text")
            if raw is None:
                raw = p.get("clean") or p.get("text") or ""
            if not raw or not _WORD_RE.search(raw):
                continue
            mask = _mask_quotes(raw)
            for m in _WORD_RE.finditer(mask):
                w = m.group(0)
                if not _is_spot(raw, mask, m):
                    continue
                ln = p.get("line") or (i + 1)
                key = "%d|%s" % (ci + 1, ln)
                rec = {"line": ln, "chapter": ch.get("title") or "", "word": w,
                       "text": _clip(raw), "speech": _clip(p.get("speech_text") or ""),
                       "before": [_clip(x) for x in _around(paras, i, -1)],
                       "after": [_clip(x) for x in _around(paras, i, 1)],
                       "who": "", "src": ""}
                out.setdefault(w, {}).setdefault(key, rec)
    return out


def merge(old, spots):
    """新登记的位置合进旧台账：人工裁决永远保留，旧模型判定只在原文没变时留。"""
    old = old or {}
    out = {}
    for w, items in (spots or {}).items():
        prev = old.get(w) or {}
        d = {}
        for k, rec in items.items():
            p = prev.get(k) or {}
            keep = (p.get("src") == "user" or
                    (p.get("who") and p.get("who") != "未定"
                     and p.get("text") == rec.get("text")))
            if keep:
                rec["who"] = p.get("who") or ""
                rec["src"] = p.get("src") or "model"
                rec["why"] = p.get("why") or ""
            d[k] = rec
        if d:
            out[w] = d
    return out


def stats(table):
    out = {}
    for w, items in (table or {}).items():
        todo = sum(1 for r in items.values()
                   if not r.get("who") or r.get("who") == "未定")
        out[w] = {"total": len(items), "done": len(items) - todo, "todo": todo}
    return out


def candidates(result, title):
    """本章名册优先，不够再补全书常出场的人；身份词不当候选。"""
    chs = (result or {}).get("chapters") or {}
    ch = chs.get(title) or {}
    seen, out = set(), []
    for e in ch.get("cast") or []:
        n = e.get("name")
        if n and n not in ("系统", "未定") and n not in _IDS and n not in seen:
            seen.add(n)
            out.append(n)
    if len(out) < 24:
        freq = {}
        for c in chs.values():
            for e in c.get("cast") or []:
                n = e.get("name")
                if n and n not in ("系统", "未定") and n not in _IDS:
                    freq[n] = freq.get(n, 0) + 1
        for n, _n in sorted(freq.items(), key=lambda x: -x[1]):
            if n not in seen:
                seen.add(n)
                out.append(n)
            if len(out) >= 24:
                break
    return out[:24]


def near_name(rec, word, cands):
    """原文已把专名紧挨身份词写出来：「卡文迪许伯爵」「魔女梅薇丝」。

    这是确定性事实，不必问模型——也就不给它机会改错。定语隔在中间
    （「晨曦教会的教宗」）不算，仍交给上下文判定。
    """
    text = rec.get("text") or ""
    at = text.find(word)
    if at < 0:
        return ""
    left = text[max(0, at - 8):at]
    right = text[at + len(word):at + len(word) + 8]
    hits = [c for c in cands
            if c and c not in _IDS and (left.endswith(c) or right.startswith(c))]
    return max(hits, key=len) if hits else ""


def build_prompt(rec, word, cands):
    u = "【候选】" + "、".join(cands) + "\n"
    before, after = rec.get("before") or [], rec.get("after") or []
    if before:
        u += "【上文】" + " ".join(before[-2:]) + "\n"
    u += "【本段·说话人的描写】" + (rec.get("text") or "") + "\n"
    if after:
        u += "【下文】" + " ".join(after[:2]) + "\n"
    return u + "问题：本段里「%s」指的是谁在说话？" % word


def parse_name(raw, cands):
    m = re.search(r"[\"“]?who[\"”]?\s*[:：]\s*[\"“]([^\"”]+)", raw or "")
    v = m.group(1).strip() if m else ""
    if not v:
        for c in sorted(cands, key=len, reverse=True):
            if c in (raw or ""):
                v = c
                break
        if not v:
            v = "未定" if "未定" in (raw or "") else ""
    for c in sorted(cands, key=len, reverse=True):
        if v and (v == c or v.startswith(c) or c.startswith(v)):
            return c
    return "未定"


def judge(result, data, table, backend, progress=None):
    """只对未定位置逐处问模型；人工改过和已判过的不重复烧钱。"""
    titles = {i + 1: (ch.get("title") or "")
              for i, ch in enumerate(data.get("chapters") or [])}
    called = failed = 0
    for w in sorted(table):
        items = table[w] or {}
        for key in sorted(items):
            rec = items[key]
            if rec.get("src") == "user":
                continue
            if rec.get("who") and rec.get("who") != "未定":
                continue
            try:
                no = int(key.split("|")[0])
            except Exception:
                no = 0
            cands = candidates(result, titles.get(no, ""))
            if not cands:
                continue
            known = near_name(rec, w, cands)
            if known:
                rec["who"] = known
                rec["src"] = "rule"
                continue
            if backend is None:        # 没模型也把带专名的确定项填上，其余留人工
                continue
            try:
                raw = backend.complete(_SYS, build_prompt(rec, w, cands))
            except Exception:
                failed += 1
                continue
            rec["who"] = parse_name(raw, cands)
            rec["src"] = "model"
            called += 1
            if progress:
                progress(called, failed, w, rec)
    return {"called": called, "failed": failed}


def apply(result, data, table):
    """把已定的位置归属写回行级 pred；只补未定行，不覆盖独立判断。"""
    # 台账的位置键用章标题 + 行号；章号只用于分组展示，别拿它来查表。
    by = {}
    for items in (table or {}).values():
        for rec in items.values():
            by["%s|%s" % (rec.get("chapter"), rec.get("line"))] = rec
    filled = left = 0
    for title, ch in (result or {}).get("chapters", {}).items():
        for ln, b in (ch.get("blocks") or {}).items():
            rec = by.get("%s|%s" % (title, ln))
            if not rec:
                continue
            who = rec.get("who")
            if not who or who == "未定" or b.get("pred") != "未定":
                left += 1
                continue
            b["pred"] = who
            b["source"] = "人工" if rec.get("src") == "user" else "位置判定"
            b["auto"] = True
            b["why"] = "身份称呼按上下文判定"
            filled += 1
    return {"filled": filled, "left": left}


def selftest():
    m = _mask_quotes('魔女说道：“你好。”魔女笑了')
    assert len(m) == len('魔女说道：“你好。”魔女笑了') and "你好" not in m
    raw = '德亚看着魔女道：“别动。”'
    mask = _mask_quotes(raw)
    hit = [x.group(0) for x in _WORD_RE.finditer(mask) if _is_spot(raw, mask, x)]
    assert not hit, hit
    raw = '魔女，要不要喝杯红茶？'
    mask = _mask_quotes(raw)
    assert not [x for x in _WORD_RE.finditer(mask) if _is_spot(raw, mask, x)]
    raw = '魔女继续催促道：“快些。”'
    mask = _mask_quotes(raw)
    assert [x.group(0) for x in _WORD_RE.finditer(mask) if _is_spot(raw, mask, x)]
    data = {"chapters": [{"title": "第一章", "paragraphs": [
        {"line": 7, "kind": "dialogue", "action_text": '魔女继续催促道：“快些。”',
         "clean": '魔女继续催促道：“快些。”', "speech_text": "快些。"}]}]}
    spots = collect(data)
    assert spots.get("魔女") and "1|7" in spots["魔女"], spots
    old = {"魔女": {"1|7": {"who": "拉弥娅", "src": "user", "text": spots["魔女"]["1|7"]["text"]}}}
    merged = merge(old, spots)
    assert merged["魔女"]["1|7"]["who"] == "拉弥娅"
    result = {"chapters": {"第一章": {"blocks": {
        "7": {"pred": "未定"}}}}}
    st = apply(result, data, merged)
    assert st["filled"] == 1 and result["chapters"]["第一章"]["blocks"]["7"]["pred"] == "拉弥娅"
    assert result["chapters"]["第一章"]["blocks"]["7"]["source"] == "人工"
    assert parse_name('{"who":"拉弥娅"}', ["拉弥娅", "德亚"]) == "拉弥娅"
    assert parse_name("没看明白", ["拉弥娅"]) == "未定"


if __name__ == "__main__":
    selftest()
    print("generic_spot selftest OK")
