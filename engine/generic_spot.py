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
import meter
import os
import re

VERSION = "2"

try:
    from role_rules import _IDENT as _IDS
except Exception:
    _IDS = ()

_WORDS = sorted([w for w in (_IDS or ()) if w], key=len, reverse=True)
_WORD_RE = re.compile("|".join(re.escape(w) for w in _WORDS)) if _WORDS else None

# 说话动词：必须落在身份词所在的小句链里，才算它在说话
_SPEAK = re.compile(r"(道|说|问|喊|笑|答|叹|催促|嘟囔|冷哼|低语|开口|沉声|轻声|嚷|吼|吩咐|"
                    r"命令|提醒|补充|解释|介绍|喃喃|嘀咕|咕哝|应声|答道|骂道|喝道|叫道|吼道)")
# 受话人结构：「德亚看着魔女道」说话人是德亚
_ADDR = re.compile(r"(看着|看向|望着|盯着|注视|注视着|打量|瞥了|扫了|看了|望了|见到|见着|"
                   r"对着|朝着|冲着|转向|走向|走近|来到|交由|拦住|按住|询问|"
                   r"站在|走在|坐在|靠在|躺在|接过|拿起|端起|"
                   r"朝|向|跟|和|与|给|替|冲)")
# 定语/领属：「跑进典狱长的办公室」「面前的高等精灵」——身份词是修饰语，不是主语
_ATTR_TAIL = ("的",)
# 「副典狱长」「准男爵」不是「典狱长」「男爵」，别把前缀当同一个词
_PREFIX_BAD = "副准代前"
# 「伯爵茶」「修女服」「魔女教团」：词后紧跟名词性后缀，说明这里是复合词
_SUFFIX_BAD = "的们教团会家府宫殿院服茶式间局部司队军夫礼装"
# 小句切分：说话人后面的动作可以跨小句（「典狱长思索了半晌，说道：」），
# 但最多看 3 个小句——再往后就多半换了主语。
_CLAUSE_CUT = "，。；！？、\n"
_TAIL_MAX = 90
_MAX_CLAUSES = 3
# 跨小句时，中间小句出现被动/使役就换了主语（「就是被巨龙发现，从他口中传来大笑」）
_MID_BREAK = re.compile(r"(被|让|令|使得|导致)")

# 「国王是典狱长大人」：两个身份词之间的等同声明。这是原文的确定性事实，
# 不该让模型去猜——12-02 实测「典狱长」6 处云端全判未定，因为逐处只看得到上下
# 各两句，看不到第 118 章这句声明，候选池里也没有国王这号人。
_EQUIV_VERB = r"(?:就是|正是|其实是|便是|是|即)"
_EQUIV_TAIL = r"(?:大人|阁下|殿下|陛下|本人|亲自)"
_EQUIV_RE = (re.compile(r"(?<![副准代前])(%s)\s*(?:，|,)?\s*%s\s*(%s)%s?"
                        % ("|".join(re.escape(w) for w in _WORDS), _EQUIV_VERB,
                           "|".join(re.escape(w) for w in _WORDS), _EQUIV_TAIL))
             if _WORDS else None)
# 「X是Y的…」是定语不是等同：「戒灵骑士是国王的老父亲」——骑士不等于国王。
# 「X是Y教团/职业/体系…」同理。揣测语气（没准/也许/难道…）后面即使句式对
# 也不作数：「那个死灵法师其实是皇帝陛下的私生子？」是猜。
_EQUIV_BAD_NEXT = "的教团会职体军家府宫殿院服茶式间局部司队"
_EQUIV_GUESS = re.compile(r"(没准|也许|可能|大概|说不定|似乎|好像|或许|估计|难道|"
                          r"猜测|怀疑|应该|像是|仿佛)")
# 跨小句只允许「身份词是段首第一成分」，或者前面只有很短的纯状语
# （「顿了一下，魔女眸子微抬」）。整句的主语一旦出现过，后面的身份词多半是宾语。
_LEAD_MAX = 5
# 尊称后缀：「公爵大人」「国王陛下」——真正的主语是前面那个词，不是「大人」
_POSTFIX = ("大人", "陛下", "阁下", "殿下", "先生", "女士")
# 集合量词：「两位魔女」「所有伯爵」不是一个人
_QUANT = re.compile(r"(两|三|四|五|六|七|八|九|十|众|所有|一群|几位|数名|多名|一众|全|诸|每|任何|另一|一位|一名|一个|某个)")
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


def _tail_clauses(mask, e):
    """身份词后面的话按小句切开，最多 _MAX_CLAUSES 段（跨段就换主语了）。"""
    tail = mask[e:e + _TAIL_MAX]
    out, start = [], 0
    for k, c in enumerate(tail):
        if c in _CLAUSE_CUT:
            out.append(tail[start:k])
            start = k + 1
            if len(out) >= _MAX_CLAUSES:
                return out
    out.append(tail[start:])
    return out


def _is_spot(raw, mask, m):
    """身份词在这一段是不是说话人本身（不是呼语、受话人、集合称呼）。"""
    w = m.group(0)
    s, e = m.span()
    # 「副典狱长」里含「典狱长」：前一个字是量级前缀，说的是另一个人
    if s > 0 and mask[s - 1] in _PREFIX_BAD:
        return False
    left = mask[max(0, s - 14):s]
    cut = max(left.rfind(c) for c in "，。；！？、\n")
    head = left[cut + 1:]
    if _ADDR.search(head) or _QUANT.search(head[-3:]) or _SUB.search(head):
        return False
    # 「面前的高等精灵」「秀美绝伦的高等精灵，他问道」：head 以「的」收尾，
    # 身份词处在定语位置，说话的是后面的那个人。这一条挡住了受话人里最大的一类。
    if head.rstrip().endswith(_ATTR_TAIL):
        return False
    # 「典狱长的办公室」「高等精灵们」「伯爵茶」：词后面直接跟后缀/复数，不是主语
    right2 = mask[e:e + 2]
    if right2[:1] in ("的", "们") or (right2[:1] and right2[0] in _SUFFIX_BAD):
        return False
    # 「魔女，要不要喝杯红茶？」是对着她说话，不是她在说
    if re.match(re.escape(w) + r"[，,]\s*[“\"‘]", raw[s:]):
        return False
    # 说话动词可以跨小句，但只在同一段话的小句链里找：
    #   「典狱长神色一怒，又是抽了几鞭子，怒声道：」——真正的说话动词在第三小句。
    # 原来只认第一小句，全书 7 处「X+动作，说道：」全漏采（12-02 实测），角色表
    # 里就一直挂着「典狱长 19 句」这类类名条目。
    # 误采的代价比漏采大（台词会搬到另一个人头上），所以跨小句另设三道闸：
    #   ① 身份词必须是本段第一个成分，前面至多一个短状语；
    #   ② 中间小句不许出现被动/使役（主语已经换了人）；
    #   ③ 受话人/定语两道老护栏（_ADDR、head 以「的」收尾）一步不松。
    clauses = _tail_clauses(mask, e)
    lead = head.strip(" ，,")
    # 「在魔女疑惑的眼神下，德亚道：」「就在国王沉思的时候」：身份词是时间/条件
    # 状语的修饰语，说话的在后面。这类 lead 一定只剩一个介词。
    if lead in ("在", "于", "当", "就在", "正当"):
        return False
    # 「被国王提拔为首相的帕林子爵…」：head 是介词短语，身份词是宾语
    if lead[:1] in ("被", "让", "给", "由", "从", "将", "把"):
        return False
    # 「公爵大人」「国王陛下」：w 是后缀词，前面还有人。真正的主语是前面那一位，
    # 而它自己（公爵/国王）通常也被同一句登记了，这里丢掉不损失信息。
    if lead and w in _POSTFIX:
        return False
    for idx, seg in enumerate(clauses):
        if not (_SPEAK.search(seg) or seg.rstrip().endswith(("：", ":"))):
            continue
        if idx == 0:
            return True
        # 跨小句：身份词必须是本段第一成分，或者前面只有很短的一个状语。
        if len(lead) > _LEAD_MAX:
            return False
        # 换主语的两个标志：后面那句开头就是另一个身份称呼（「…，国王陛下问道」），
        # 或者中间那句是「听到/看到/发现」（感知动词后面跟的才是说话人）。
        if _WORD_RE.search(seg[:6]) and not seg.startswith(w):
            return False
        if _SUB.search(seg):
            return False
        # 说话动词在第三小句时，中间那句若换了主语（被动/使役）就不认。
        if idx >= 2 and _MID_BREAK.search(clauses[1]):
            return False
        return True
    return False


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
    """新登记的位置合进旧台账：人工裁决永远保留，旧模型判定只在原文没变时留。

    判过「未定」的也留：以前只留判出人名的，于是每次跑角色确认都把这几百处未定
    重新问一遍模型（纯白烧，而且每次答案还会飘）。规则版本变了就重判——
    `VERSION` 写进记录里比。
    """
    old = old or {}
    out = {}
    for w, items in (spots or {}).items():
        prev = old.get(w) or {}
        d = {}
        for k, rec in items.items():
            rec["v"] = VERSION
            p = prev.get(k) or {}
            keep = (p.get("src") == "user" or
                    (p.get("src") and p.get("v") == VERSION
                     and p.get("text") == rec.get("text")))
            if keep:
                rec["who"] = p.get("who") or ""
                rec["src"] = p.get("src") or "model"
                rec["why"] = p.get("why") or ""
                rec["m"] = p.get("m") or ""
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


def _cand_stems(c):
    """候选名去掉尾部身份词的主干：「卡文迪许伯爵」→「卡文迪许」。

    角色表的显示名常带身份后缀（卡文迪许伯爵 / 禁卫军团长 / 晨曦教宗），
    而原文里身份词前面写的是**主干**（「卡文迪许伯爵忍不住笑道」）。只拿全名
    去比，这一整类确定性事实就全落到模型手里，4B 一律判成主角（12-02 实测）。
    """
    out = [c]
    for w in _WORDS:
        if c.endswith(w) and len(c) - len(w) >= 2:
            out.append(c[:-len(w)])
            break
    return out


def near_name(rec, word, cands):
    """原文已把专名紧挨身份词写出来：「卡文迪许伯爵」「魔女梅薇丝」。

    这是确定性事实，不必问模型——也就不给它机会改错。定语隔在中间
    （「晨曦教会的教宗」）不算，仍交给上下文判定。
    """
    text = rec.get("text") or ""
    at = text.find(word)
    if at < 0:
        return ""
    left = text[max(0, at - 10):at]
    right = text[at + len(word):at + len(word) + 10]
    hits = []
    for c in cands:
        if not c or c in _IDS:
            continue
        for s in _cand_stems(c):
            if s == c:
                ok = left.endswith(c) or right.startswith(c)
            else:
                # 主干（「卡文迪许」）只在候选本身含这个身份词时才用：
                # 「卡文迪许国王陛下」（第 200 章德亚加冕）不能被 stem 匹配到
                # 「卡文迪许伯爵」——那是他父亲，同一姓氏两个人。
                ok = word in c and (left.endswith(s) or right.startswith(s))
            if ok:
                hits.append((len(s), c))
                break
    return max(hits)[1] if hits else ""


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
    # 判过「未定」的也别重问：同一档模型 + 同一版规则下答过一次了，重问只是白烧，
    # 而且答案每次都不太一样（12-02 实测 370 处里 39 处反复问）。换了档位
    # （本地 4B ↔ 云端）就重问一遍——那本来就是要换答案的场景。
    url = (getattr(backend, "url", "") or "").lower() if backend is not None else ""
    mtag = ("none" if backend is None else
            ("local" if ("127.0.0.1" in url or "localhost" in url) else "remote"))
    called = failed = 0
    for w in sorted(table):
        items = table[w] or {}
        for key in sorted(items):
            rec = items[key]
            if rec.get("src") == "user":
                continue
            try:
                no = int(key.split("|")[0])
            except Exception:
                no = 0
            cands = candidates(result, titles.get(no, ""))
            # 原文写明了名字（「卡文迪许伯爵忍不住笑道」）就是确定性事实，
            # **不因为模型已经判过就放过**：12-02 实测模型把这类全判成主角，
            # 而规则判据一改，旧结果不会自动纠正。规则优先于模型，这里覆盖。
            known = near_name(rec, w, cands) if cands else ""
            if known:
                if rec.get("who") != known or rec.get("src") != "rule":
                    rec["who"] = known
                    rec["src"] = "rule"
                    rec.pop("m", None)
                continue
            # 规则判据升级后，旧规则写下的结论要跟着失效：12-02 加了主干匹配，
            # 又收窄成「候选本身含这个身份词」，「卡文迪许国王陛下」这类旧结论
            # 必须重算，否则一版规则错了就永久留着。
            if rec.get("src") == "rule":
                rec["who"] = ""
                rec["src"] = ""
            if rec.get("who") and rec.get("who") != "未定":
                continue
            # 判过「未定」的也别重问：同一版规则下模型答过一次了，重问只是白烧，
            # 而且答案每次都不太一样（12-02 实测 370 处里 39 处反复问）。
            if (rec.get("src") == "model" and rec.get("v") == VERSION
                    and rec.get("m") == mtag):
                continue
            if not cands:
                continue
            if backend is None:        # 没模型也把带专名的确定项填上，其余留人工
                continue
            try:
                meter.begin("场景发现")
                raw = backend.complete(_SYS, build_prompt(rec, w, cands))
            except Exception:
                failed += 1
                continue
            rec["who"] = parse_name(raw, cands)
            rec["src"] = "model"
            rec["m"] = mtag
            called += 1
            if progress:
                progress(called, failed, w, rec)
    return {"called": called, "failed": failed}


def apply(result, data, table, allow_over=True):
    """把已定的位置归属写回行级 pred。

    两种行会写：
      · pred 还是「未定」—— 补空；
      · pred 就是台账里那个身份词本身（pred="魔女"，台账这一处判的是「拉弥娅」）
        —— **身份让位人名**。这是用户 12-01 定的口径：同时有人名和身份时优先
        人名。以前只补空行，于是「魔女」被写过一次就永久占住 pred，角色表里独立
        成一条 143 句的"角色"，而台账里明明已经判出这处指拉弥娅。
    已经写着具体人名的行一律不动：那可能是另一个人（「他看向魔女」），
    身份词在那里只是受话人，覆盖会把台词搬到错的人头上。
    """
    # 台账的位置键用章标题 + 行号；章号只用于分组展示，别拿它来查表。
    by = {}
    for items in (table or {}).values():
        for rec in items.values():
            by["%s|%s" % (rec.get("chapter"), rec.get("line"))] = rec
    filled = over = left = 0
    for title, ch in (result or {}).get("chapters", {}).items():
        for ln, b in (ch.get("blocks") or {}).items():
            rec = by.get("%s|%s" % (title, ln))
            if not rec:
                continue
            who = rec.get("who")
            if not who or who == "未定":
                left += 1
                continue
            pred = b.get("pred")
            # 这一行的 pred 是不是"身份词占位"：pred 本身是身份词，且就是台账里
            # 被登记的那个词。别的身份词（pred=伯爵，台账记的是魔女）不碰。
            word = rec.get("word")
            is_ident_slot = bool(pred and pred != "未定" and pred in (_IDS or ())
                                 and (not word or pred == word))
            if pred != "未定" and (not is_ident_slot or not allow_over):
                left += 1
                continue
            if who in (_IDS or ()) and who != pred:
                left += 1          # 台账给的是另一个身份词，不算定到人
                continue
            b["pred"] = who
            b["source"] = "人工" if rec.get("src") == "user" else "位置判定"
            b["auto"] = True
            b["why"] = ("身份称呼按上下文判定（身份让位人名）" if is_ident_slot
                        else "身份称呼按上下文判定")
            if is_ident_slot:
                over += 1
            else:
                filled += 1
    return {"filled": filled, "over": over, "left": left}


def bind_unique(result, table):
    """台账证明「这个词全书只指一个人」时，把残留的同名 pred 统一成真名。

    apply 只改得了**台账登记过的那一行**；身份词当角色名的行还有一大半是纯对白行
    ——整段只有引号、没有叙述，采集器无从下手。这些行只有在台账证明该词只指一个人
    时才敢改名，否则就是把别人的台词搬过来。所以这里只吃 ident_unique 的结果
    （已判 >=3 处且主指代 >=80%），占比不足的词原样留着，仍按处判。

    这一步是 12-02「剩下那些也要判出来」的收口：采集放宽 → 逐处判 → 词级绑定，
    角色表里就不再挂「典狱长 19 句」这种类名条目。
    """
    try:
        import role_alias as RAL
    except Exception:
        return {}
    uq = RAL.ident_unique(table) or {}
    # 章内唯一：同一章里这个身份词已判的位置**全部指向同一个人**时，本章剩下的
    # 同名纯对白行也归他。比词级绑定保守一档——「高等精灵」全书指好几个人
    # （阿普顿/精灵大祭司/梅薇丝），但同一章里一般只有一个在说话。
    chap = {}
    for w, items in (table or {}).items():
        for r in (items or {}).values():
            who = r.get("who")
            if not who or who == "未定" or who in (_IDS or ()):
                continue
            chap.setdefault((r.get("chapter"), w), set()).add(who)
    chap = {k: list(v)[0] for k, v in chap.items() if len(v) == 1}
    if not uq and not chap:
        return {}
    hit = {}
    for title, ch in (result or {}).get("chapters", {}).items():
        for b in (ch.get("blocks") or {}).values():
            p = b.get("pred")
            if p in uq:
                b["pred"] = uq[p]
                b["source"] = "身份绑定"
                b["auto"] = True
                b["why"] = "「%s」全书只指一人，显示角色名字" % p
                hit[p] = hit.get(p, 0) + 1
            elif p in (_IDS or ()) and (title, p) in chap:
                b["pred"] = chap[(title, p)]
                b["source"] = "章内唯一"
                b["auto"] = True
                b["why"] = "「%s」本章只指一人，显示角色名字" % p
                hit[p] = hit.get(p, 0) + 1
    return hit


def ident_equiv(data):
    """扫叙述里的等同声明，返回 {身份词: {同一个人的另一个称呼}}。

    原文写的是「他只能是首相，因为国王是典狱长大人」——两个身份词之间的
    等同，是作者直接告诉读者的事实。模型看不到（逐处只给上下各两句，而且
    候选池里没有国王），规则能看见，就该由规则定。
    """
    out = {}
    if not _EQUIV_RE:
        return out
    for ch in data.get("chapters") or []:
        for p in ch.get("paragraphs") or []:
            if (p.get("kind") or "") in ("dialogue", "inner", "speech_cont"):
                continue        # 对白里的「我是…」不可信（自称、吹牛、玩笑）
            t = p.get("clean") or p.get("text") or ""
            if not t:
                continue
            for m in _EQUIV_RE.finditer(t):
                a, b = m.group(1), m.group(2)
                if not a or not b or a == b:
                    continue
                nxt = t[m.end():m.end() + 1]
                if nxt in _EQUIV_BAD_NEXT:
                    continue
                if _EQUIV_GUESS.search(t[max(0, m.start() - 8):m.start()]):
                    continue
                out.setdefault(b, set()).add(a)
                out.setdefault(a, set()).add(b)
    return out


def bind_equiv(result, table, equiv, uq=None):
    """等同声明 → 把「Y 是 X」里 Y 的台词归到 X 的真名上。

    三道护栏，缺一不可：
      · X 自己已经词级绑定出真名（`ident_unique`：>=3 处且主指代 >=80%）——
        没有真名就没有可归的人，「魔女是教宗」这种只是把类名换成类名；
      · Y 的已判处里没出现两个以上不同的人名——出现了说明这本书有好几个 Y，
        一句话绑全部会把别人的台词搬过来；
      · 只改 pred 仍是身份词的行，已经写着具体人名的（可能是另一个 Y）不动。

    返回 ({身份词: 人名}, {身份词: 依据的另一身份词})。
    """
    if not equiv:
        return {}, {}
    if uq is None:
        try:
            import role_alias as RAL
            # 算唯一性时先剔掉「等同声明」自己写进去的记录，否则第二遍跑时
            # 典狱长已经被写满了，uq 里就有了它，反过来又把国王绑一遍——
            # 台账随运行次数变，不是幂等的。
            pure = {}
            for w, items in (table or {}).items():
                d = {k: r for k, r in (items or {}).items()
                     if (r or {}).get("src") != "等同声明"}
                if d:
                    pure[w] = d
            uq = RAL.ident_unique(pure) or {}
        except Exception:
            return {}, {}
    multi = set()
    for w, items in (table or {}).items():
        who = {}
        for r in (items or {}).values():
            n = (r or {}).get("who") or ""
            if n and n != "未定" and n not in (_IDS or ()):
                who[n] = who.get(n, 0) + 1
        done = sum(who.values())
        if not done:
            continue
        # 「多个人」的判据用占比，不是「出现过两个名字就否」：国王 42 处里
        # 41 处是柯尔卡迪二世，剩下 1 处误判不该否掉「国王就是典狱长」。
        # 80% 与 ident_unique 同一口径。
        if done >= 3 and max(who.values()) / float(done) >= 0.8:
            continue
        if len(who) >= 2:
            multi.add(w)
    mapping, basis = {}, {}
    for w in sorted(equiv):
        peers = [p for p in sorted(equiv[w]) if p not in multi]
        if not peers or w in multi:
            continue
        # 依据固定取字典序第一个，保证多遍跑输出一致（basis 只用于提示文案）。
        basis[w] = peers[0]
        for peer in peers:
            if peer in uq:
                mapping[w] = uq[peer]
                basis[w] = peer
                break

    def _clean():
        """幂等：上一轮由「等同声明」写入、这一轮不再成立的，退回空。"""
        if table is None:
            return
        for w in (table or {}):
            if w in mapping:
                continue
            for rec in ((table.get(w) or {}) or {}).values():
                if (rec or {}).get("src") == "等同声明":
                    rec["who"] = ""
                    rec["src"] = ""
                    rec.pop("why", None)

    _clean()
    if not mapping:
        return {}, basis
    for title, ch in (result or {}).get("chapters", {}).items():
        for b in (ch.get("blocks") or {}).values():
            p = b.get("pred")
            if p not in mapping:
                continue
            b["pred"] = mapping[p]
            b["source"] = "等同声明"
            b["auto"] = True
            b["why"] = "原文写明「%s」就是「%s」" % (basis[p], p)
    if table is not None:
        for w, who in mapping.items():
            for rec in ((table.get(w) or {}) or {}).values():
                if rec.get("who") in (None, "", "未定") and rec.get("src") != "user":
                    rec["who"] = who
                    rec["src"] = "等同声明"
                    rec["why"] = "原文写明「%s」就是「%s」" % (basis[w], w)
    return mapping, basis


def suggest(table, result, data, limit=5):
    """给每处身份词算「可能是谁」的建议人选（只提示，不改归属）。

    留空的几百处让用户逐行点下拉太累，而且看到「伯爵」时往往不知道这一章
    有谁在场。三档来源，越靠前越可能：

      1. 同一章同一个称呼的其它处已判出的人名——一章通常只有一个该身份的人在说话
      2. 全书同一个称呼已判出人名的频次——云端判过的「伯爵」基本都是卡文迪许伯爵
      3. 本章出场角色按台词数排（本章名册兜底）

    只写 rec["sug"]；人工改过的不推（页面上他比软件清楚）。本地档判不出人时
    第 1、2 档为空，第 3 档仍然给得出本章有谁——这正是本地档最需要的。
    """
    if not table:
        return 0

    def _ok(n):
        return bool(n) and n != "未定" and n not in (_IDS or ())

    titles = {i + 1: (ch.get("title") or "")
              for i, ch in enumerate((data or {}).get("chapters") or [])}
    # 1/2：台账里已判出的人名。同一份数据两用：同章同词、全书同词。
    wfreq, cw = {}, {}
    for w, items in (table or {}).items():
        for k, r in (items or {}).items():
            n = (r or {}).get("who") or ""
            if not _ok(n):
                continue
            d = wfreq.setdefault(w, {})
            d[n] = d.get(n, 0) + 1
            try:
                no = int(str(k).split("|")[0])
            except Exception:
                continue
            d2 = cw.setdefault((no, w), {})
            d2[n] = d2.get(n, 0) + 1
    # 3：本章出场（pred 频次 + 章名册，没台词的排后面）
    rank = {}
    for title, ch in ((result or {}).get("chapters") or {}).items():
        c = {}
        for b in (ch.get("blocks") or {}).values():
            n = (b or {}).get("pred") or ""
            if _ok(n):
                c[n] = c.get(n, 0) + 1
        for e in ch.get("cast") or []:
            n = (e or {}).get("name") or ""
            if _ok(n):
                c.setdefault(n, 0)
        rank[title] = c

    n_rec = 0
    for w, items in (table or {}).items():
        for k, r in (items or {}).items():
            if not isinstance(r, dict):
                continue
            if r.get("src") == "user":
                r.pop("sug", None)
                continue
            try:
                no = int(str(k).split("|")[0])
            except Exception:
                no = 0
            title = r.get("chapter") or titles.get(no, "")
            sug = []

            def _take(src, cap):
                got = 0
                for n, _c in sorted((src or {}).items(), key=lambda t: (-t[1], t[0])):
                    if cap is not None and got >= cap:
                        break
                    if n in sug:
                        continue
                    sug.append(n)
                    got += 1

            # 三档各留位置：全书同词常有五六个熟人，不设配额会把「本章出场」
            # 全挤掉——而这一章到底有谁在，才是判断「这处的魔女是谁」的关键。
            _take(cw.get((no, w)), 2)
            _take(wfreq.get(w), 2)
            _take(rank.get(title), None)
            sug = sug[:limit]
            if sug:
                r["sug"] = sug
            else:
                r.pop("sug", None)
            n_rec += 1
    return n_rec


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

    # 放宽采集（12-02 用户：剩下的身份词也要判出来，对白不能漏）：
    # 说话动词可以跨到后面 1-2 个小句——原来的「同一小句」漏掉了全书 7 处
    # 「典狱长神色一怒，又是抽了几鞭子，怒声道：」，角色表里就挂着「典狱长 19 句」。
    def spot_of(raw, word):
        mask = _mask_quotes(raw)
        return any(m.group(0) == word and _is_spot(raw, mask, m)
                   for m in _WORD_RE.finditer(mask))
    for good, w in (('典狱长思索了半晌，说道：“……”', "典狱长"),
                    ('典狱长一把推开身旁的狱卒，怒声吼道：“……”', "典狱长"),
                    ('高等精灵少女坐姿端庄，她轻轻的撇了德亚一眼，说道：“……”', "高等精灵"),
                    ('半精灵亲自来到莎莉丝特身后，帮她推着轮椅，说道：“……”', "半精灵")):
        assert spot_of(good, w), good
    # 误采的代价比漏采大：受话人、定语、领属、换主语，一条都不能进来
    for bad, w in (('德亚没有兴趣给这位典狱长解释，他只是平静道：“……”', "典狱长"),
                   ('有下属气喘吁吁的跑进典狱长的办公室，惊慌喊道：“……”', "典狱长"),
                   ('等到副典狱长带着狱卒离开，那只乌鸦才是开口道：“……”', "典狱长"),
                   ('德亚看着面前的典狱长，问道：“……”', "典狱长"),
                   ('他喝了一口伯爵茶，继续道：“……”', "伯爵"),
                   ('在魔女疑惑的眼神下，德亚道：“……”', "魔女"),
                   ('首相帕林子爵就在一旁，国王陛下问道：“……”', "子爵"),
                   ('他紧跟着又是对站在自己身后的半精灵道：“……”', "半精灵")):
        assert not spot_of(bad, w), bad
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

    # 身份让位人名（用户 12-01 口径）：pred 被身份词占着、台账判出是谁 → 覆盖。
    r2 = {"chapters": {"第一章": {"blocks": {
        "7": {"pred": "魔女"},
        "8": {"pred": "拉弥娅"},          # 已经是人名，不许动
        "9": {"pred": "伯爵"},            # 台账记的是魔女，词不匹配，不许动
    }}}}
    def _rec(ln, who, word="魔女"):
        return {"word": word, "who": who, "src": "model",
                "chapter": "第一章", "line": ln}
    t2 = {"魔女": {"1|7": _rec(7, "拉弥娅"), "1|8": _rec(8, "拉弥娅"),
                   "1|9": _rec(9, "拉弥娅"), "1|10": _rec(10, "未定")}}
    st2 = apply(r2, None, t2)
    blk = r2["chapters"]["第一章"]["blocks"]
    assert st2["over"] == 1 and blk["7"]["pred"] == "拉弥娅", st2
    assert blk["7"]["source"] == "位置判定" and "让位" in blk["7"]["why"]
    assert blk["8"]["pred"] == "拉弥娅" and blk["9"]["pred"] == "伯爵", blk
    # 台账给的是另一个身份词 → 不算定到人
    r3 = {"chapters": {"第一章": {"blocks": {"7": {"pred": "魔女"}}}}}
    t3 = {"魔女": {"1|7": _rec(7, "大魔女")}}
    st3 = apply(r3, None, t3)
    assert st3["over"] == 0 and r3["chapters"]["第一章"]["blocks"]["7"]["pred"] == "魔女"

    # 纯对白行没有叙述可采，只能靠唯一性改名：章内唯一 / 词级唯一。
    r4 = {"chapters": {"第一章": {"blocks": {"1": {"pred": "魔女"},
                                             "2": {"pred": "魔女"}}},
                       "第二章": {"blocks": {"3": {"pred": "魔女"}}}}}
    t4 = {"魔女": {"1|1": _rec(1, "拉弥娅")}}
    hit4 = bind_unique(r4, t4)
    b4 = r4["chapters"]
    assert b4["第一章"]["blocks"]["1"]["pred"] == "拉弥娅", b4
    assert b4["第一章"]["blocks"]["2"]["pred"] == "拉弥娅"   # 同章已判同一人 → 跟着改
    assert b4["第二章"]["blocks"]["3"]["pred"] == "魔女"     # 别的章没证据 → 不动
    assert b4["第一章"]["blocks"]["2"]["source"] == "章内唯一"
    assert hit4.get("魔女") == 2, hit4
    # 词级唯一（全书）优先于章内唯一
    t5 = {"魔女": {"%d|%d" % (i, i): _rec(i, "拉弥娅") for i in range(1, 4)}}
    t5["魔女"]["2|9"] = _rec(9, "梅薇丝")
    # 3/4 = 75% 不到线，且同一章里出现两个人 → 既不绑全书也不绑章，原样留着
    r5 = {"chapters": {"第一章": {"blocks": {"1": {"pred": "魔女"}}}}}
    bind_unique(r5, t5)
    assert r5["chapters"]["第一章"]["blocks"]["1"]["pred"] == "魔女", r5
    r6 = {"chapters": {"第一章": {"blocks": {"1": {"pred": "魔女"}}}}}
    t6 = {"魔女": {"%d|%d" % (i, i): _rec(i, "拉弥娅") for i in range(1, 5)}}
    t6["魔女"]["5|9"] = _rec(9, "梅薇丝")
    bind_unique(r6, t6)
    assert r6["chapters"]["第一章"]["blocks"]["1"]["source"] == "身份绑定", r6

    # 建议人选：同章同称呼 > 全书同称呼 > 本章出场；人工改过的不推。
    t7 = {"伯爵": {"1|1": _rec(1, "卡文迪许伯爵"),
                   "1|2": {"line": 2, "chapter": "第一章", "text": "伯爵笑道",
                           "who": "", "src": ""},
                   "3|1": {"line": 1, "chapter": "第三章", "text": "伯爵叹道",
                           "who": "", "src": ""},
                   "5|1": {"line": 1, "chapter": "第五章", "text": "伯爵怒道",
                           "who": "你定的", "src": "user"}}}
    d7 = {"chapters": [{"title": "第一章", "paragraphs": []},
                       {"title": "第三章", "paragraphs": []},
                       {"title": "第五章", "paragraphs": []}]}
    r7 = {"chapters": {"第一章": {"cast": [{"name": "玛丽"}],
                                 "blocks": {"1": {"pred": "玛丽"}}},
                       "第三章": {"cast": [{"name": "汤姆"}], "blocks": {}},
                       "第五章": {"cast": [{"name": "杰克"}], "blocks": {}}}}
    assert suggest(t7, r7, d7) == 3        # 人工改过的不算
    assert t7["伯爵"]["1|2"]["sug"][0] == "卡文迪许伯爵", t7["伯爵"]["1|2"]
    assert "卡文迪许伯爵" in t7["伯爵"]["3|1"]["sug"], t7["伯爵"]["3|1"]
    assert "汤姆" in t7["伯爵"]["3|1"]["sug"], t7["伯爵"]["3|1"]
    assert "sug" not in t7["伯爵"]["5|1"], t7["伯爵"]["5|1"]


if __name__ == "__main__":
    selftest()
    print("generic_spot selftest OK")
