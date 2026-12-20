# -*- coding: utf-8 -*-
"""场景内指称解析：把本场景的身份/特征称呼对到在场真名。

原则（2026-12-18）：
- 解析只在**当前场景**生效，不建全书「代称→真名」词典；同词换场景可不同。
- 跨章只保留每个真名的多维档案（外貌/种族/身份），只收**紧贴姓名**的
  同位或定语，绝不收窗口共现，避免「德亚的魔女」这类噪声。
- 证据强弱：显式同位/同句主语接续 > 本场景在场真名唯一多维匹配。
  歧义、冲突、证据不足一律不解析（宁可不并，不猜）。
- 专有称号（紫塔之主等）在本场景作为独立称呼保留，不强行并到真名。
"""
import re

import role_alias as RAL
import role_rules as RR

SURF_RX = re.compile(
    r"(?:(?:(?!的|之|们|是|在|和|与|对|向|把|被|为|给|同|跟|让|到|过|回|说|道|"
    r"知|只|问|我|你|他|她|它|这|那)[一-龥]){1,3}"
    r"(?:之主|小姐|少爷|大人|夫人|阁下|殿下|陛下))"
    r"|(?:老管家|管家|魔女|女巫|神父|司祭|祭司|牧师|主教|修女|修士|侍女|侍者|仆从|"
    r"老者|老人|少女|少年|青年|男子|女子|女人|男人|姑娘|太太|国王|女王|皇帝|"
    r"皇后|王后|王子|公主|公爵|伯爵|侯爵|子爵|男爵|骑士|法师|术士|圣女|大祭司|"
    r"典狱长|老师|店主|老板|掌柜|酒保|守卫|卫兵|士兵)")
SENT_SPLIT = re.compile(r"(?<=[。！？!?\n])")
TITLE_RX = re.compile(r"(?<![一-龥])[一-龥]{1,2}之主")
STOP_HEAD = "的了是个位名那这他她它在有又都也就才让把向和与对为被给同跟诉请只知问番从到回过道说"
VOC_SUF = ("小姐", "少爷", "大人", "夫人", "阁下", "殿下", "陛下", "先生")
BARE_SURF = set(VOC_SUF) | {"女士", "太太"}
GENERIC_PERSON = {"男人", "女人", "少女", "少年", "青年", "姑娘", "老者", "老人",
                  "女子", "男子", "女人", "太太", "女士"}
IDENT_W = set(RAL._IDENT_TITLE) | set((
    "魔女", "女巫", "神父", "司祭", "祭司", "牧师", "主教", "修女", "修士", "侍女",
    "侍者", "仆从", "管家", "老者", "老人", "少女", "少年", "青年", "男子",
    "女子", "女人", "男人", "姑娘", "国王", "女王", "皇帝", "皇后", "王后",
    "王子", "公主", "公爵", "伯爵", "侯爵", "子爵", "男爵", "骑士", "法师",
    "术士", "圣女", "大祭司", "典狱长", "老师", "老板", "掌柜", "酒保",
    "守卫", "卫兵", "士兵", "人偶", "人偶小姐"))
RACE_W = ("高等精灵", "木精灵", "半精灵", "精灵", "银龙", "黑龙", "红龙",
          "亡灵", "骷髅", "巫妖", "吸血鬼", "龙人")


def _is_noise(n):
    return (not n) or len(n) < 2 or n in ("系统",) or n.endswith(("并", "也是"))


def _sentences(text):
    return [s.strip() for s in SENT_SPLIT.split(text or "") if s.strip()]


def _clean_surf(s):
    while s and s[0] in STOP_HEAD:
        s = s[1:]
    return s


def _norm_surf(s):
    s = _clean_surf(s or "")
    for suf in VOC_SUF:
        if s.endswith(suf) and len(s) - len(suf) >= 2:
            base = s[:-len(suf)]
            if base in IDENT_W or base in ("人偶", "魔女", "公主", "国王", "老管家"):
                return base
    return s


def _ident_at_end(seg):
    for w in sorted(IDENT_W, key=len, reverse=True):
        if seg.endswith(w):
            return w
    for m in SURF_RX.finditer(seg):
        if m.end() == len(seg):
            s = _clean_surf(m.group(0))
            if len(s) >= 2:
                return s
    return ""


def _ident_at_end_prefix(seg):
    seg = seg or ""
    for w in sorted(IDENT_W, key=len, reverse=True):
        if seg.startswith(w):
            return w
    m = SURF_RX.match(seg)
    if m:
        s = m.group(0)
        if len(s) >= 2 and s[0] not in STOP_HEAD:
            return s
    return ""


def _left_dims(seg):
    dims = []
    i = len(seg)
    while i > 0:
        s = seg[:i]
        hit = None
        if s.endswith("的"):
            i -= 1
            continue
        for w in RACE_W:
            if s.endswith(w):
                hit = ("race", w); break
        if not hit:
            w = _ident_at_end(s)
            if w:
                hit = ("ident", w)
        if not hit:
            for w in RAL._FEAT_AGE:
                if s.endswith(w):
                    hit = ("age", w); break
        if not hit:
            for w in RAL._FEAT_BODY:
                if s.endswith(w):
                    hit = ("body", w); break
        if not hit:
            for m in RAL._HAIR_RX.finditer(s):
                if m.end() == i:
                    hit = ("hair", m.group(1)); break
        if not hit:
            break
        dims.append(hit)
        i -= len(hit[1])
    return dims


def build_profiles(chapters, names):
    """真名 -> {ident/race/age/body/hair: {值: 次数}}，只收紧贴姓名的同位/定语。"""
    book = sorted(set(n for n in names if not _is_noise(n)), key=len, reverse=True)
    prof = {n: {} for n in book}

    def add(n, dim, val):
        if not val:
            return
        if dim == "ident":
            val = _norm_surf(val)
            if len(val) < 2 or val in BARE_SURF:
                return
        d = prof.setdefault(n, {}).setdefault(dim, {})
        d[val] = d.get(val, 0) + 1

    for ch in chapters:
        for p in ch.get("paragraphs") or []:
            t = p.get("clean") or p.get("text") or ""
            for s in _sentences(t):
                for pos, n in RR.names_in(s, book):
                    left = s[max(0, pos - 12):pos]
                    for dim, val in _left_dims(left):
                        add(n, dim, val)
                    right = s[pos + len(n):pos + len(n) + 8]
                    m = (re.match(r"^[，,]\s*(?:这位|这个|那个|身为|是|乃|作为)?\s*", right)
                         or re.match(r"^(?:这位|这个|那个|身为|是|乃|作为)\s*", right))
                    if m:
                        rest = right[m.end():]
                    else:
                        if right.startswith(("的", "之", "地", "得")):
                            continue
                        rest = right
                    w = _ident_at_end_prefix(rest)
                    if w:
                        add(n, "ident", w)
    return prof


def _surfaces(scene_text, names):
    name_spans = [(pos, pos + len(nm)) for pos, nm in RR.names_in(scene_text, names)]
    out = []
    for m in SURF_RX.finditer(scene_text):
        a, b = m.start(), m.end()
        if any(a < y and x < b for x, y in name_spans):
            continue
        s = _clean_surf(m.group(0))
        if len(s) < 2 or s in BARE_SURF or s in names:
            continue
        if s not in out:
            out.append(s)
    return out


def _trace_titles(scene_text, names):
    name_spans = [(pos, pos + len(nm)) for pos, nm in RR.names_in(scene_text, names)]
    out = []
    for m in TITLE_RX.finditer(scene_text):
        a, b = m.start(), m.end()
        if any(a < y and x < b for x, y in name_spans):
            continue
        s = _clean_surf(m.group(0))
        if len(s) >= 3 and s not in out:
            out.append(s)
    return out


def _profile_has(prof, name, dim, val, min_n=1):
    d = (prof.get(name) or {}).get(dim) or {}
    for k, c in d.items():
        if c < min_n:
            continue
        if k == val or (len(val) >= 2 and (val in k or k in val)):
            return True
    return False


def _explicit_bind(scene_text, targets, surfaces):
    """显式同位 -> {surface: {target: count}}。

    只认同一小句里紧贴的同位（「魔女拉弥娅」「拉弥娅这位魔女」「阿道夫，紫塔之主」）。
    同句主语接续已删：实测「国王陛下，公主殿下…」「想到德亚…，伯爵大人…」
    这类呼语/话题句会把不同的人串在一起（ch48/ch49 各错 2 块）。
    """
    out = {}
    for sent in _sentences(scene_text):
        unames = sorted(set(n for _p, n in RR.names_in(sent, targets)))
        for sf in surfaces:
            if sf not in sent:
                continue
            for n in unames:
                pat = (re.escape(sf) + r"\s*(?:的)?\s*" + re.escape(n) + r"|"
                       + re.escape(n) + r"[，,\s]*(?:这位|这个|身为|是|乃)?[，,\s]*"
                       + re.escape(sf))
                if re.search(pat, sent):
                    out.setdefault(sf, {})[n] = out.setdefault(sf, {}).get(n, 0) + 1
    return out


_PAIR_PAREN = re.compile(r"([一-龥.]{2,4})[（(]([一-龥.]{2,4})[）)]")
_PAIR_CONJ = re.compile(
    r"([一-龥.]{2,4}?)(?:与|和|跟)([一-龥.]{2,4}?)"
    r"(?:姐妹|兄弟|兄妹|姐弟|两人|二人|双胞胎)")
_PAIR_TWO = re.compile(
    r"(?:两位|两个|二位|这对|双胞胎)[一-龥]{0,3}"
    r"(?:女巫|少女|女子|男子|少年|姐妹|兄弟|法师|骑士|侍女|仆从|"
    r"游荡者|术士|牧师|祭司|士兵|卫兵|老者|老人|姑娘)")
_PAIR_BAD = re.compile(
    r"女巫|魔女|大人|小姐|少爷|仆人|暗月|奇物|追忆|法术|领域|隐藏|传说|"
    r"死灵|学派|专精|献祭|完成|开启|结束|方法|的人|他们|她们|我们|你们")


def scene_cast(scene_text, book_names):
    """本场景临时角色补位：从本场景显式双人并列里抽出不在全书名册的真名。

    只用于当前场景（调用方按场景缓存，换场自动释放），不进全书名册。
    证据要求：括号并列（「汉妮（艾达）」）、连词搭档（「汉妮与艾达姐妹」），
    且至少有一个双人/复数旁证（「两位…」「这对…」「双胞胎」），两人名各在
    场景文本里出现 ≥2 次，避开「以诺语（暗月）」「追忆开启（奇物）」这类术语。
    """
    out = []
    if not scene_text or not _PAIR_TWO.search(scene_text):
        return out
    for rx in (_PAIR_PAREN, _PAIR_CONJ):
        for m in rx.finditer(scene_text):
            a, b = m.group(1), m.group(2)
            if not a or not b or a == b or len(a) < 2 or len(b) < 2:
                continue
            if _PAIR_BAD.search(a) or _PAIR_BAD.search(b):
                continue
            if scene_text.count(a) < 2 or scene_text.count(b) < 2:
                continue
            for n in (a, b):
                if n not in book_names and n not in out:
                    out.append(n)
    return out


def scene_bindings(scene_text, names, prof, extra=None):
    """场景内身份/双人称呼 → 真名或真名集合（只在本场景生效，换场释放）。"""
    names = [n for n in names if not _is_noise(n)]
    cast0 = scene_cast(scene_text, names)
    for n in (extra or ()):
        if n and n not in cast0 and n not in names:
            cast0.append(n)
    all_names = list(names) + [n for n in cast0 if n not in names]
    present = sorted({n for _p, n in RR.names_in(scene_text, all_names)})
    surfs = _surfaces(scene_text, all_names)
    titles = _trace_titles(scene_text, all_names)
    targets = list(dict.fromkeys(list(all_names) + titles))
    expl = _explicit_bind(scene_text, targets, surfs)
    out = {}
    for t in titles:
        out[t] = t
    # 双人身份集合：本场景有「女巫」且出现双人旁证（两位女巫/这对双胞胎女巫/
    # 我们两人是…女巫）时，把身份词绑到场景临时二人组 {汉妮, 艾达}。
    for sf in surfs:
        ns = _norm_surf(sf)
        if ns not in IDENT_W or ns in GENERIC_PERSON or sf in out:
            continue
        if re.search(r"(?:两位|两个|二位|这对|双胞胎)" + re.escape(ns), scene_text) \
                or re.search(r"我们(?:两人|二人|俩)[^，。]{0,6}" + re.escape(ns), scene_text):
            grp = [n for n in cast0 if n not in names]
            if len(grp) == 2:
                out[sf] = set(grp)

    def hits_of(sf):
        ns = _norm_surf(sf)
        if ns in GENERIC_PERSON:
            return []
        return [n for n in present
                if _profile_has(prof, n, "ident", ns, min_n=2)]

    for sf, votes in expl.items():
        if sf not in out and len(votes) == 1:
            tgt = next(iter(votes))
            if _norm_surf(sf) in IDENT_W and len(hits_of(sf)) > 1:
                continue
            out[sf] = tgt
    for sf in surfs:
        if sf in out:
            continue
        hits = hits_of(sf)
        if len(hits) == 1:
            out[sf] = hits[0]
    sents = _sentences(scene_text)
    for sf in surfs:
        if sf in out:
            continue
        if not re.search(re.escape(sf) + r"(?!的)", scene_text):
            continue
        hit = []
        for t in titles:
            if any(sf in s and t in s for s in sents):
                continue
            if any(sf in s and t[0] in s for s in sents):
                hit.append(t)
        if len(hit) == 1:
            out[sf] = hit[0]
    return out, present, surfs, titles, cast0


def resolve_scene(scene_text, names, prof):
    """返回 (map, present, surfaces, titles)；map 只含高置信的 surface->规范名。"""
    out, present, surfs, titles, _cast0 = scene_bindings(scene_text, names, prof)
    return out, present, surfs, titles


def scene_brief(ref_map, limit=12):
    """给提示词的【本场景称呼对应】行；未解析的称呼不编。"""
    rows = [(sf, nm) for sf, nm in ref_map.items() if sf != nm]
    if not rows:
        return []
    out = ["【本场景称呼对应】（仅用于理解叙述里的称呼；台词里被点名的人通常不是说话人，不要据此改判）"]
    for sf, nm in rows[:limit]:
        if isinstance(nm, (set, frozenset, list, tuple)):
            out.append("  %s → %s（本场景两人，可一起作说话人）"
                       % (sf, "、".join(sorted(nm))))
        else:
            out.append("  %s → %s" % (sf, nm))
    return out



def _selftest():
    prof = {
        "拉弥娅": {"ident": {"魔女": 17}},
        "德亚": {"ident": {"魔女": 1, "法师": 8}},
        "梅薇丝": {"ident": {"少女": 6}, "hair": {"银白": 8}},
        "银龙": {"ident": {"少女": 3}, "hair": {"银白": 5}},
        "派翠西娅": {"ident": {"人偶": 7}},
    }
    names = list(prof) + ["阿道夫"]
    # 1) 场景里只有拉弥娅有「魔女」档案（德亚只有 1 次噪声，不够门槛）
    m, pr, sf, tt = resolve_scene("魔女继续催促道：“快走。”\n德亚看她。\n拉弥娅转身。", names, prof)
    assert m.get("魔女") == "拉弥娅", m
    # 2) 银白长发少女：梅薇丝与银龙档案并存，场景里都在 -> 不解析
    m, _, _, _ = resolve_scene("银白长发少女笑了笑。\n梅薇丝点头。\n银龙低吼。", names, prof)
    assert "少女" not in m, m
    # 3) 显式同位：魔女拉弥娅；同句主语接续：派翠西娅…，人偶小姐…
    m, _, _, _ = resolve_scene("魔女拉弥娅冷笑。\n派翠西娅嗤笑一声，人偶小姐将茶杯放下。", names, prof)
    assert m.get("魔女") == "拉弥娅", m
    assert m.get("人偶小姐") == "派翠西娅", m
    # 4) 无证据不合并；专有称号保留
    m, _, _, tt = resolve_scene("身穿紫色法袍的老者悬空坐着。\n紫塔之主翻动书页。", names, prof)
    assert m.get("紫塔之主") == "紫塔之主", m
    assert m.get("老者") == "紫塔之主", m
    # 5) 身份词是类名：艾维斯与伊尔文都在场且都是法师时，同位「首席法师的伊尔文」
    #    不能把整个「法师」绑给伊尔文
    prof2 = dict(prof)
    prof2["艾维斯"] = {"ident": {"法师": 11}}
    prof2["伊尔文"] = {"ident": {"法师": 6}}
    names2 = list(prof2)
    m, _, _, _ = resolve_scene(
        "中年法师说道：“你可以称呼我为艾维斯。”\n"
        "原来是帝国首席法师的伊尔文。\n伊尔文点头，艾维斯微笑。", names2, prof2)
    assert "法师" not in m, m
    print("scene_ref selftest ok")


if __name__ == "__main__":
    _selftest()


