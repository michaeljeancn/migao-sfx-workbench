#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""角色档案：原文段落（给用户判断用）+ 小传（给配音找感觉用）。

两样东西，别混：
  · **原文段落**＝书里的话，一个字不改。用户拿它判断「这人到底是谁 / 是男是女」。
    以前只有 cast.desc 一句、还是模型转述的，判断时不够用。
  · **小传**＝高度概括：年龄段、性格一句话、身份一句话。模型写，用户可改。

为什么小传要拆成三段：配音找感觉靠的是「青年 / 嘴上刻薄下手留三分 / 北境卫队队长」
这三件事，写成一段散文反而不好用。年龄段固定枚举，方便以后按年龄筛演员。

存盘 `角色档案.json`：
  {"version":1,"roles":{"德亚":{"age":"青年","trait":"…","ident":"…",
                                "src":"model","samples":[{"ch":"第一章","line":12,"text":"…"}]}}}
不变式：`src="user"` 的条目重跑不动它——用户改过就是改过了。
"""
import io
import json
import meter
import os
import re

from role_gender import parse_obj as _parse_obj

VERSION = 1
NAME = "角色档案.json"

AGES = ("儿童", "少年", "青年", "中年", "老年", "暮年")

PER = 5              # 每个角色给用户看几段原文
SEG = 150            # 每段截多长（太长反而不好扫）
BATCH = 8            # 一次问几个角色

_SYS = ("你是中文小说的选角助理。给你若干角色名，以及这些角色在原文里出现过的段落。"
        "为每个角色写一份小传，只写三样，供配音演员快速找到感觉：\n"
        "- age：年龄段，只能从 儿童/少年/青年/中年/老年/暮年 里选一个。"
        "原文没明说就按身份、谈吐、别人对他的称呼推一个最可能的；实在推不出写「未知」。\n"
        "- trait：性格特征，一句话，8 到 20 个字，要具体（例：嘴上刻薄，下手却留三分），"
        "不要「勇敢善良」「性格复杂」这种空话。\n"
        "- ident：身份、职业、在故事里的位置，一句话，不超过 20 个字。\n"
        "只依据给出的原文，不要编造原文没写的经历，不要写成长段介绍。"
        "只输出一个 JSON 对象，键是角色名，值是 "
        "{\"age\":\"\",\"trait\":\"\",\"ident\":\"\"}，不要输出任何其他文字。")


# ---------------------------------------------------------------- 存盘

def _path(pdir):
    return os.path.join(pdir, NAME)


def load(pdir):
    try:
        with io.open(_path(pdir), encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            return {"version": VERSION, "roles": {}}
    except Exception:
        return {"version": VERSION, "roles": {}}
    d.setdefault("version", VERSION)
    if not isinstance(d.get("roles"), dict):
        d["roles"] = {}
    return d


def save(pdir, d):
    tmp = _path(pdir) + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(d, ensure_ascii=False, indent=1))
    os.replace(tmp, _path(pdir))


def get(pdir, name):
    return (load(pdir).get("roles") or {}).get(name) or {}


# ---------------------------------------------------------------- 原文段落

def _paras(data):
    for ch in (data or {}).get("chapters") or []:
        title = (ch.get("title") or ch.get("name") or "").strip()
        for p in ch.get("paragraphs") or []:
            t = (p.get("clean") or p.get("text") or "").strip()
            if t:
                yield title, p.get("line"), t


def _queries(n):
    """一个角色名在正文里可能怎么出现：原名、「众卫兵」里的「卫兵」、龙套去掉性别后缀。"""
    q = [n]
    if n.startswith("众") and len(n) > 2:
        q.append(n[1:])
    m = re.match(r"^(.*?)[（(](男|女)[）)](?:\d+)?\s*$", n)
    # 「龙套（男）」是占位不是人：去掉括号只剩「龙套」，会在正文里撞上
    # 「银龙套个近乎」这种词。宁可没样本，也不要给用户看错的原文。
    if m and m.group(1) and m.group(1) != "龙套":
        q.append(m.group(1))
    # 「龙套1」「龙套（男）2」都是群众声部占位：「龙套1」拿去正文里搜只会撞上
    # 「戴龙套」这类无关字串，宁可没样本。
    if n in ("龙套", "音效") or re.fullmatch(r"龙套(?:[（(](?:男|女)[）)])?\d*", n):
        return []
    return q


def samples(data, names, per=PER, seg=SEG):
    """每个角色挑几段原文：首现、首现之后、中段、末段，再加一段带对白的。

    挑完按行号排序，用户从上往下读就是故事顺序，不用自己拼。
    「众卫兵」这类群体声部在正文里写的是「卫兵」，剥掉「众」再找一遍；
    找不到就空着——群体本来就没有「这个人」的原文。
    """
    want = {n: _queries(str(n)) for n in names if n}
    hits = {n: [] for n in want}
    for title, line, t in _paras(data):
        for n, qs in want.items():
            # 原名优先：已经有段落的，不再用剥过的词来凑
            if any(q in t for q in qs):
                hits[n].append({"ch": title, "line": line, "text": t})
    out = {}
    for n, rows in hits.items():
        if not rows:
            out[n] = []
            continue
        k = len(rows)
        talk = [r for r in rows if ("道：" in r["text"] or "：“" in r["text"]
                                    or ":“" in r["text"])]
        picks = [rows[0],
                 rows[min(k - 1, 1)],
                 rows[k // 2],
                 (talk[min(len(talk) - 1, k // 2)] if talk
                  else rows[min(k - 1, k // 2 + 1)]),
                 rows[-1]]
        seen, keep = set(), []
        for r in picks:
            key = (r["line"], r["text"][:20])
            if key in seen:
                continue
            seen.add(key)
            keep.append({"ch": r["ch"], "line": r["line"],
                         "text": r["text"][:seg]})
            if len(keep) >= per:
                break
        keep.sort(key=lambda r: (r.get("line") or 0))
        out[n] = keep
    return out


# ---------------------------------------------------------------- 小传

def _clean_age(v):
    s = str(v or "").strip()
    if not s:
        return ""
    for a in AGES:
        if a in s:
            return a
    return ""


def _clean_line(v, limit=40):
    s = re.sub(r"\s+", "", str(v or "").strip())
    s = s.strip("「」\"'，,。；;")
    return s[:limit]


# 名字里自带年龄线索的，模型缺席时也能定一段
_NAME_AGE = (
    ("儿童", ("孩童", "幼童", "小孩", "孩子", "孤儿")),
    ("少年", ("少年", "少女", "少爷", "小姐", "学徒")),
    ("青年", ("青年",)),
    ("中年", ("中年",)),
    ("老年", ("老者", "老头", "老人", "老汉", "老妇", "长老", "老约翰")),
    ("暮年", ("老朽", "将死", "垂暮")),
)


def rules(names, gender=None):
    """没模型时的兜底：只从名字里认年龄，性格与身份留空让人填。

    故意不猜性格——「看名字编性格」比留空更坏，配音会照着编的演。
    """
    out = {}
    for n in names:
        s = str(n or "")
        age = ""
        for a, words in _NAME_AGE:
            if any(w in s for w in words):
                age = a
                break
        if age:
            out[n] = {"age": age, "trait": "", "ident": ""}
    return out


def judge(smap, backend, progress=None, batch=BATCH):
    """模型写小传。smap 是 samples() 的结果。返回 {'bios':{}, 'failed':n}"""
    names = [n for n in smap if smap[n]]
    bios, failed = {}, 0
    total = max(1, (len(names) + batch - 1) // batch)
    for i in range(0, len(names), batch):
        grp = names[i:i + batch]
        parts = []
        for n in grp:
            body = "\n".join("[%s·第%s行] %s" % (r.get("ch") or "", r.get("line") or "",
                                                r["text"]) for r in smap[n])
            parts.append("【%s】\n%s" % (n, body))
        try:
            meter.begin("角色小传")
            raw = backend.complete(_SYS, "角色与原文：\n\n" + "\n\n".join(parts)
                                   + "\n\n只输出 JSON 对象。")
        except Exception:
            failed += 1
            raw = ""
        got = _parse_obj(raw)
        if not got:
            failed += 1
        for n in grp:
            v = got.get(n)
            if not isinstance(v, dict):
                continue
            bio = {"age": _clean_age(v.get("age")),
                   "trait": _clean_line(v.get("trait")),
                   "ident": _clean_line(v.get("ident"))}
            if bio["age"] or bio["trait"] or bio["ident"]:
                bios[n] = bio
        if progress:
            progress(min(total, i // batch + 1), total, grp[-1])
    return {"bios": bios, "failed": failed}


def apply(pdir, bios, smap=None, src="model", keep_user=True):
    """把判出来的小传写进档案；用户改过的（src=user）不动。返回新增条数。"""
    d = load(pdir)
    roles = d["roles"]
    smap = smap or {}
    n = 0
    for name, bio in (bios or {}).items():
        cur = roles.get(name) or {}
        if keep_user and cur.get("src") == "user":
            if smap.get(name) and not cur.get("samples"):
                cur["samples"] = smap[name]
                roles[name] = cur
            continue
        row = {"age": bio.get("age") or "",
               "trait": bio.get("trait") or "",
               "ident": bio.get("ident") or "",
               "src": src}
        if smap.get(name):
            row["samples"] = smap[name]
        roles[name] = row
        n += 1
    save(pdir, d)
    return n


def attach_samples(pdir, smap, per=PER):
    """只补原文段落，不碰小传（用户改过的也补，样本是事实不是判断）。"""
    d = load(pdir)
    roles = d["roles"]
    changed = 0
    for name, rows in (smap or {}).items():
        cur = roles.get(name)
        if cur is None:
            roles[name] = {"age": "", "trait": "", "ident": "", "src": "",
                           "samples": rows}
            changed += 1
            continue
        if cur.get("samples") != rows:
            cur["samples"] = rows
            changed += 1
    save(pdir, d)
    return changed


def text_of(row):
    """小传显示成一行：青年 · 嘴上刻薄，下手却留三分 · 北境卫队队长"""
    if not row:
        return ""
    parts = [row.get("age") or "", row.get("trait") or "", row.get("ident") or ""]
    return " · ".join([p for p in parts if p])


def missing(pdir, names):
    """还没有小传、或者只有年龄一项的人。"""
    roles = load(pdir).get("roles") or {}
    out = []
    for n in names:
        r = roles.get(n) or {}
        if not (r.get("trait") and r.get("ident")):
            out.append(n)
    return out


# ---------------------------------------------------------------- 自测

def _selftest():
    data = {"chapters": [
        {"title": "第一章", "paragraphs": [
            {"line": 1, "clean": "德亚推开门，屋里很冷。"},
            {"line": 2, "clean": "德亚道：“谁在里面？”"},
            {"line": 3, "clean": "“是我。”卡米尔低声道。"},
            {"line": 4, "clean": "德亚走了进去。"},
            {"line": 5, "clean": "德亚看了卡米尔一眼。"},
            {"line": 6, "clean": "德亚最后关上了门。"},
        ]},
        {"title": "第二章", "paragraphs": [
            {"line": 7, "clean": "老管家把钥匙交给德亚。"},
        ]},
    ]}
    s = samples(data, ["德亚", "不存在"])
    assert 3 <= len(s["德亚"]) <= 5, s["德亚"]
    assert s["德亚"][0]["text"].startswith("德亚推开门")
    assert s["德亚"][-1]["text"].startswith("老管家")
    assert s["不存在"] == []
    assert [r["line"] for r in s["德亚"]] == sorted(r["line"] for r in s["德亚"])

    r = rules(["老者", "德亚", "少年卡米尔"])
    assert r["老者"]["age"] == "老年", r
    assert r["少年卡米尔"]["age"] == "少年"
    assert "德亚" not in r
    assert "老管家" not in r            # 只有「老」一个字不算证据
    assert r["老者"]["trait"] == ""       # 不猜性格

    assert _clean_age("大概三十来岁，青年") == "青年"
    assert _clean_age("说不清") == ""
    assert _clean_line("「嘴上刻薄，下手却留三分。」") == "嘴上刻薄，下手却留三分"
    assert _queries("龙套（女）2") == [] and _queries("龙套（男）3") == []

    row = {"age": "青年", "trait": "冷淡", "ident": "", "src": "model"}
    assert text_of(row) == "青年 · 冷淡"
    assert text_of({}) == ""
    print("role_profile selftest: 通过")


if __name__ == "__main__":
    _selftest()
