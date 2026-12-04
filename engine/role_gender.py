#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""角色性别：模型判，规则兜底，人工最高。

为什么单独一层：性别本来只从原稿前缀（`【德亚-男】`）里扫。用户拿纯文本建工程时
前缀压根不存在，判定缓存里 cast.gender 也一直是空的——于是角色表「性别」整列空白，
配音拿不到这个信息，龙套男女分组也挂不上。

口径（与角色判定一致，规则+模型+约束）：
  1. 原稿前缀是确定事实，最高（role_render.scan_genders 已经扫过，本模块不碰）；
  2. 用户手改的一次就够（`角色性别.json` 里已有值的一律不动）；
  3. 其余交给模型：给「角色名 + 全书首/中/末几句原文」，判 男/女，拿不准写「未知」；
  4. 模型不可用（没 Key、4B 连不上）时退回规则：只认「X 是个少女」「X 的男子」这类
     明确称谓——实测纯规则覆盖 34%、准确 70%，当兜底可以，不能当主判。

实测（2026-12-01，本书 36 人、原稿前缀做真值）：云端 97.1%（34 对 1 错 1 未知）。
所以主判一定是模型，规则只在模型缺席时用。

存盘：`角色性别.json` 的 `auto` 段记自动结果（含依据句），`genders` 是生效表。
不变式：`genders[k] != auto[k]` 说明用户改过——重判时不动它，只补空缺。
"""
import io
import json
import os
import re

VERSION = 1

BATCH = 10
MAX_CTX = 4          # 每个角色给模型看几句
SEG = 90             # 每句截多长

_SYS = ("你是中文小说的人物档案助手。给你若干角色名，以及这些角色在原文里出现过的句子，"
        "判断每个角色的性别。只依据给出的上下文，不要按名字或印象猜测。"
        "拿不准的写「未知」，不要硬填。"
        "只输出一个 JSON 对象：键是角色名，值是 \"男\" 或 \"女\" 或 \"未知\"，"
        "不要输出解释或任何其他文字。")


# ---------------------------------------------------------------- 上下文

def _paras(data):
    out = []
    for ch in data.get("chapters") or []:
        for p in ch.get("paragraphs") or []:
            t = (p.get("clean") or p.get("text") or "").strip()
            if t:
                out.append((p.get("line"), t))
    return out


def _index(data, names):
    """每个角色在全书出现过的所有句子（行号, 文本）。判性别和规则兜底共用。"""
    want = set(names)
    hits = {n: [] for n in want}
    for ln, t in _paras(data):
        for n in want:
            if n in t:
                hits[n].append((ln, t))
    return hits


# 角色名本身就是性别证据的闭集（身份词/群体声部）：
# 「众女巫」只能是女的，「神父」「老者」只能是男的。这类不用问模型，也不该问——
# 模型看见「众女巫」常常答「未知」，白烧一次调用。
_NAME_F = ("女巫", "女仆", "女侍", "修女", "教母", "女神", "王后", "公主",
           "夫人", "太太", "女士", "大妈", "婆婆", "寡妇", "老妇", "祖母",
           "姐姐", "妹妹", "母亲", "妻子", "圣女", "修女长", "女官")
_NAME_M = ("神父", "牧师", "修士", "国王", "王子", "皇帝", "老者", "老头",
           "大叔", "祖父", "父亲", "丈夫", "哥哥", "弟弟", "少爷", "老爷",
           "男仆", "教皇", "教宗", "大主教", "主教")


def name_rule(name):
    """从角色名本身判性别；判不出返回空。"""
    n = str(name or "").strip()
    if not n:
        return ""
    if n.startswith("众") and len(n) > 2:
        n = n[1:]
    # 龙套（男）/龙套（女）：行内标注把性别写在括号里，直接认
    m = re.search(r"[（(](男|女)[）)]\s*$", n)
    if m:
        return m.group(1)
    n = re.sub(r"[（(][^）)]*[）)]\s*$", "", n)
    # 前缀也算：「女侍者」「女仆长」不以「女侍」「女仆」结尾，从前漏掉，模型
    # 又看不出来（12-01 实测 女侍者 进了「没线索」名单，其实名字就写着）。
    for w in _NAME_F:
        if n == w or n.endswith(w) or (n.startswith(w) and len(n) <= len(w) + 2):
            return "女"
    for w in _NAME_M:
        if n == w or n.endswith(w) or (n.startswith(w) and len(n) <= len(w) + 2):
            return "男"
    return ""


def _contexts(data, names, mode=1):
    """每个角色挑几句原文：首、中、末三段各取一句，优先带对白的。

    mode=2 是给「第一遍拿不准」的人换几个位置再看一眼——同一批句子重问一次，
    答案不会变，白烧调用。
    """
    hits = _index(data, names)
    out = {}
    for n, rows in hits.items():
        if not rows:
            continue
        talk = [r for r in rows if ("道：" in r[1] or "：“" in r[1] or ":“" in r[1])]
        pool = talk or rows
        k = len(pool)
        if mode == 2:
            picks = [pool[k // 4], pool[k // 2 + 1 if k // 2 + 1 < k else k // 2],
                     pool[(3 * k) // 4], pool[-2] if k > 1 else pool[-1]]
        else:
            picks = [pool[0], pool[k // 2], pool[min(k - 1, k // 2 + 1)], pool[-1]]
        seen, ctx = set(), []
        for ln, t in picks:
            if ln in seen:
                continue
            seen.add(ln)
            ctx.append((ln, t[:SEG]))
            if len(ctx) >= MAX_CTX:
                break
        out[n] = ctx
    return out


# ---------------------------------------------------------------- 模型

def _parse_obj(raw):
    if not raw:
        return {}
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return {}
    try:
        d = json.loads(m.group(0))
    except Exception:
        return {}
    return d if isinstance(d, dict) else {}


def judge(data, names, backend, progress=None, mode=1):
    """模型判性别。返回 {'genders': {名: 男/女}, 'why': {名: 依据句}, 'unknown': [...], 'failed': n}"""
    ctx = _contexts(data, names, mode=mode)
    todo = [n for n in names if n in ctx]
    genders, why, unknown = {}, {}, []
    failed = 0
    done = 0
    for k in range(0, len(todo), BATCH):
        grp = todo[k:k + BATCH]
        parts = []
        for n in grp:
            lines = "\n".join("%s| %s" % (ln, t) for ln, t in ctx[n])
            parts.append("【%s】\n%s" % (n, lines))
        usr = ("角色与原文：\n\n" + "\n\n".join(parts) +
               "\n\n只输出 JSON，例如 {\"德亚\": \"男\", \"卡米尔\": \"男\"}。"
               "看不出性别的写 \"未知\"。")
        raw, err = "", ""
        try:
            raw = backend.complete(_SYS, usr)
        except Exception as e:
            err = str(e)
        got = _parse_obj(raw)
        if not got:
            failed += 1
        for n in grp:
            g = str((got or {}).get(n) or "").strip()
            if g in ("男", "女"):
                genders[n] = g
                why[n] = (ctx[n][0][1][:40] if ctx[n] else "")
            else:
                unknown.append(n)
        done += len(grp)
        if progress:
            progress(done, len(todo), grp[-1] if grp else "")
    return {"genders": genders, "why": why, "unknown": unknown, "failed": failed}


# ---------------------------------------------------------------- 规则兜底

_FEM = ("少女", "姑娘", "女子", "女人", "妇人", "女孩", "母亲", "姐姐", "妹妹",
        "小姐", "夫人", "太太", "女士", "女仆", "妻子", "寡妇", "老妇", "侍女",
        "女侍", "大妈", "婆婆", "修女", "教母", "王后", "公主", "女巫", "祖母")
_MALE = ("少年", "青年", "男子", "男人", "男孩", "老头", "老者", "父亲", "哥哥",
         "弟弟", "先生", "老爷", "少爷", "大叔", "汉子", "丈夫", "男仆", "国王",
         "王子", "祖父", "神父", "修士")

# 只认「明确称谓」：角色名后面紧跟 是/个/位/名 + 称谓，或「称谓 + 角色名」。
# 这一层宁缺毋滥——实测把「他/她」算进来会让准确率掉到 70%。
_STRONG_F = re.compile(r"(?:是|个|位|名|作为|这位|那位)?\s*(?:%s)" % "|".join(_FEM))
_STRONG_M = re.compile(r"(?:是|个|位|名|作为|这位|那位)?\s*(?:%s)" % "|".join(_MALE))


def rules(data, names):
    """模型不可用时的兜底：只认画面里写死的称谓，判不出就留空。

    兜底要扫**全部**出现句，不能只扫给模型看的那 4 句——「X 是个少女」全书往往
    只出现一次，取样取不到就等于没规则。
    """
    hits = _index(data, names)
    out = {}
    for n, rows in hits.items():
        f = m = 0
        for ln, t in rows:
            kind = _rule_hit(t, n)
            if kind == "女":
                f += 1
            elif kind == "男":
                m += 1
        if f and f > m:
            out[n] = "女"
        elif m and m > f:
            out[n] = "男"
    return out


def _rule_hit(text, name):
    """称谓必须紧贴名字（中间只允许「是/一个/位」这类虚词），否则宁可不判。

    严格版实测：覆盖 13%、准确 89%；宽松版（允许跨 8 字）覆盖 20%、准确 71%——
    兜底要的是「判了就别错」，所以取严格版。
    「罗特列克公爵夫人」这种要挡掉：名字后面紧跟的是别人的身份修饰，不是他的性别。
    """
    if not name or name not in text:
        return ""
    tail = r"(?:是|就是|作为|乃是|本)?(?:一)?(?:个|位|名|只)?\s*"
    for kind, words in (("女", _FEM), ("男", _MALE)):
        alt = "|".join(words)
        m = re.search(re.escape(name) + tail + r"(%s)" % alt, text)
        if not m:
            continue
        after = text[m.end():m.end() + 2]
        if after[:2] in ("夫人", "小姐", "先生", "殿下", "陛下", "大人"):
            continue          # 「公爵夫人」：是老婆，不是公爵
        return kind
    return ""


# ---------------------------------------------------------------- 存盘

def cast_names(result, only_spoken=True):
    """要判性别的名字 = 说过话的人（cast ∪ pred）。

    只取 cast 会漏掉「龙套（男）」这种在页面上选出来、没进过 cast 的角色；
    反过来把 cast 里那些全书 0 句台词的（只在叙述里出现、模型猜出来的名字）
    也一起判，是白烧调用——它们根本不进角色表（用户 12-01：角色＝说过话的人）。
    所以默认只判 pred 里出现过的；系统声部即使没台词也要判。
    """
    spoke, out = set(), []
    for ch in ((result or {}).get("chapters") or {}).values():
        for b in (ch.get("blocks") or {}).values():
            # pred 未定但给了 suggest 的也要判：这些人在角色表里占一行（台词数是
            # 按有效归属算的），留空性别/小传等于表里挂着一排半成品。
            n = str((b or {}).get("pred") or "").strip()
            if not n or n == "未定":
                n = str((b or {}).get("suggest") or "").strip()
            if n and n != "未定":
                spoke.add(n)
                if n not in out:
                    out.append(n)
    for ch in ((result or {}).get("chapters") or {}).values():
        for e in (ch.get("cast") or []):
            n = str(e.get("name") or "").strip()
            if not n or n in out:
                continue
            if only_spoken and n not in spoke and n != "系统":
                continue
            out.append(n)
    return out


def _path(pdir):
    return os.path.join(pdir or "", "角色性别.json")


def load_raw(pdir):
    p = _path(pdir)
    if not os.path.exists(p):
        return {"version": VERSION, "genders": {}, "auto": {}}
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return {"version": VERSION, "genders": {}, "auto": {}}
    if not isinstance(d, dict):
        return {"version": VERSION, "genders": {}, "auto": {}}
    d.setdefault("genders", {})
    d.setdefault("auto", {})
    return d


def apply(pdir, genders, why=None, src="model"):
    """把判出来的性别并进台账：人工改过的不覆盖，只补空缺。

    返回 (写入条数, 合并后的生效表)。
    """
    d = load_raw(pdir)
    cur = d.get("genders") or {}
    auto = d.get("auto") or {}
    why = why or {}
    fresh = 0
    for k, v in (genders or {}).items():
        if v not in ("男", "女"):
            continue
        prev_auto = (auto.get(k) or {}).get("g")
        manual = k in cur and cur[k] != prev_auto   # 与上次自动结果不同 → 用户改的
        auto[k] = {"g": v, "why": why.get(k) or "", "src": src}
        if not manual:
            if cur.get(k) != v:
                fresh += 1
            cur[k] = v
    d["genders"] = {k: v for k, v in cur.items() if v in ("男", "女")}
    d["auto"] = auto
    d["version"] = VERSION
    tmp = "%s.%d.tmp" % (_path(pdir), os.getpid())
    try:
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _path(pdir))
    except OSError:
        pass
    return fresh, d["genders"]


def _dump(pdir, d):
    """整份写回：只有一处写盘点，免得各分支各写一遍、多一个字段就漏。"""
    d["version"] = VERSION
    p = _path(pdir)
    tmp = "%s.%d.tmp" % (p, os.getpid())
    try:
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True
    except OSError:
        try:
            with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
            return True
        except OSError:
            return False


# ---------------------------------------------------------------- 自称（最高优先）
# 原文会写「画女硬说男」这种反转：拉弥娅前 18 章一律用「她」，第 19 章才自己
# 说「我是个男的啊」。模型看前文全是「她」就判女——错得很彻底，而且性别错了
# 演员直接排错声部。角色自己说的话是最高证据，压过模型。
# 只认第一人称直接断言，且整句没有「如果/要是/假如」这类假设语气：
# 「如果我是个男人就好了」不能当证据。
_CLAIM_M = re.compile(
    r"我(?:其实|真的|可|才|本来|本身|确实|的确)?(?:是|就是|为|乃)"
    r"(?:一)?(?:个|位|名)?\s*(?:男的|男人|男性|男子|男孩|男儿)")
_CLAIM_F = re.compile(
    r"我(?:其实|真的|可|才|本来|本身|确实|的确)?(?:是|就是|为|乃)"
    r"(?:一)?(?:个|位|名)?\s*(?:女的|女人|女性|女子|女孩)")
_CLAIM_HYP = re.compile(r"如果|要是|假如|倘若|若|哪怕|即使|就算|除非|万一|是否")


def self_claim(result):
    """角色在自己的台词里报的性别。返回 {名: (男/女, 行号)}。

    只看引号里的内容（有引号时），避免把引导语里的「我」算进来；连续台词
    没有引号的整段算台词。内心独白也算——那是他自己的话。
    """
    out = {}
    for ch in (result.get("chapters") or {}).values():
        for b in (ch.get("blocks") or {}).values():
            if not isinstance(b, dict):
                continue
            if b.get("kind") not in ("dialogue", "mixed", "inner", "speech_cont"):
                continue
            # 只认**已落定**的归属。suggest 是没经过确认的猜测，拿它当事实
            # 会把「这句是我说的」按到错误的人头上（12-04：第 19 章「我是个男的
            # 啊」pred=未定、suggest=拉弥娅，拉弥娅当场被改成男，她 535 行台词
            # 跟着排错声部）。判不出就跳过——宁缺不错，这本书和别的书一样。
            who = str(b.get("pred") or "").strip()
            if not who or who in ("未定", "系统"):
                continue
            t = str(b.get("text") or "")
            quoted = re.findall(r"[\u201c\"]([^\u201d\"]*)[\u201d\"]", t)
            seg = " ".join(quoted) if quoted else t
            if not seg or _CLAIM_HYP.search(seg):
                continue
            if _CLAIM_M.search(seg):
                out.setdefault(who, ("男", b.get("line") or ""))
            elif _CLAIM_F.search(seg):
                out.setdefault(who, ("女", b.get("line") or ""))
    return out


def apply_claims(pdir, result):
    """把自称写进台账：优先级 人工 > 自称 > 模型。

    与 `apply()` 的区别：`apply()` 只补空缺，这里要**能纠正**模型的错判。
    判据仍是「用户有没有手改过」——`genders[k] != auto[k]` 就是手改，绝不动。
    """
    claim = self_claim(result)
    if not claim:
        return 0
    d = load_raw(pdir)
    cur, auto = d.get("genders") or {}, d.get("auto") or {}
    fixed = 0
    for k, (g, ln) in claim.items():
        if g not in ("男", "女"):
            continue
        prev_auto = (auto.get(k) or {}).get("g")
        manual = k in cur and cur[k] != prev_auto
        if manual:
            continue                      # 用户手填的是最终答案
        if cur.get(k) != g:
            fixed += 1
        cur[k] = g
        auto[k] = {"g": g, "why": "第%s行本人自述" % ln, "src": "claim"}
    d["genders"] = {k: v for k, v in cur.items() if v in ("男", "女")}
    d["auto"] = auto
    d["version"] = VERSION
    _dump(pdir, d)
    return fixed


def asked(pdir):
    """模型看过原文、确实判不出的人（`角色性别.json` 的 unknown 段）。

    不记下来，每次「补齐档案」都会把他们重问一遍——实测 15 人烧两分钟，答案
    永远是「未知」。用户 12-01：留空可以，但别反复问同一批人。
    """
    u = load_raw(pdir).get("unknown") or {}
    if isinstance(u, dict):
        return set(k for k in u)
    return set(u)


def mark_unknown(pdir, names):
    if not names:
        return 0
    d = load_raw(pdir)
    u = d.get("unknown")
    if not isinstance(u, dict):
        u = {}
    n = 0
    for k in names:
        if k and k not in u:
            u[k] = 1
            n += 1
    if n:
        d["unknown"] = u
        _dump(pdir, d)
    return n


def run(pdir, data, names, backend=None, progress=None, log=None, result=None):
    """判一轮性别：自称 → 名字自带证据 → 模型两遍 → 规则兜底。

    `result` 是角色判定结果，给了才能用「角色自己说的话」这一层。返回
    (改动条数, 未知名单)。
    """
    names = [n for n in (names or []) if n]
    if not names:
        return 0, []
    # 0) 角色自己说的话：最高优先，能纠正模型的错判（画女硬说男）
    n_claim = apply_claims(pdir, result) if result else 0
    # 1) 名字本身就是证据（众女巫 / 神父 / 龙套（男））
    pre = {n: name_rule(n) for n in names if name_rule(n)}
    n0 = apply(pdir, pre, src="word")[0] if pre else 0
    rest = [n for n in names if n not in pre]

    if backend is None:
        got = rules(data, rest)
        n1 = apply(pdir, got, src="rule")[0] if got else 0
        if log:
            log("性别：没连上模型，按原文称谓判出 %d 人（其余留空可手填）" % (n0 + n1))
        return n0 + n1, [n for n in rest if n not in got]

    # 2) 模型第一遍
    res = judge(data, rest, backend, progress=progress)
    n1 = apply(pdir, res["genders"], res["why"], src="model")[0]
    left = res.get("unknown") or []
    # 调用失败（断网、超时）和「看过确实判不出」要分开：失败的人下一次还得再问，
    # 不能因为一次断网就把他们记成「没线索」。
    fail = res.get("failed") or 0
    # 3) 第一遍拿不准的，换几个位置再看一眼（同一批句子重问答案不会变）
    if left:
        try:
            ctx2 = _contexts(data, left, mode=2)
        except Exception:
            ctx2 = {}
        again = [n for n in left if ctx2.get(n)]
        if again:
            res2 = judge(data, again, backend, progress=None, mode=2)
            n2 = apply(pdir, res2["genders"], res2["why"], src="model2")[0]
            n1 += n2
            fail += res2.get("failed") or 0
            left = [n for n in left if n not in res2["genders"]]
    # 4) 还没有的，退回「X 是个少女」这类写死的称谓
    got = rules(data, left) if left else {}
    n3 = apply(pdir, got, src="rule")[0] if got else 0
    left = [n for n in left if n not in got]
    if log:
        log("性别：判出 %d 人（名字自带 %d、模型 %d、原文称谓 %d），%d 人留空"
            % (n0 + n1 + n3, n0, n1, n3, len(left)))
    if not fail:
        mark_unknown(pdir, left)   # 问过、确实判不出的记下来，下次不再烧一遍
    return n0 + n1 + n3, left


def selftest():
    import tempfile
    data = {"chapters": [{"paragraphs": [
        {"line": 1, "clean": "少女抬起头，她就是玛雅。"},
        {"line": 2, "clean": "玛雅是个少女，才十四岁。"},
        {"line": 3, "clean": "玛雅这位少女，胆子比谁都大。"},
        {"line": 4, "clean": "雷恩是个少年，比她大两岁。"},
        {"line": 5, "clean": "雷恩是个少年，肩上背着弓。"},
    ]}]}
    r = rules(data, ["玛雅", "雷恩", "无名"])
    assert r.get("玛雅") == "女" and r.get("雷恩") == "男", r
    assert "无名" not in r
    # 名字自带性别证据：群体声部、身份词、行内龙套括号
    assert name_rule("众女巫") == "女" and name_rule("神父") == "男"
    assert name_rule("龙套（男）") == "男" and name_rule("黑袍人") == ""
    d = tempfile.mkdtemp()
    n, g = apply(d, {"玛雅": "女", "雷恩": "男"}, {"玛雅": "第1行"})
    assert n == 2 and g == {"玛雅": "女", "雷恩": "男"}, (n, g)
    # 用户改过（与 auto 不同）→ 重判不动
    raw = load_raw(d)
    raw["genders"]["雷恩"] = "女"
    json.dump(raw, io.open(_path(d), "w", encoding="utf-8"), ensure_ascii=False)
    n2, g2 = apply(d, {"玛雅": "女", "雷恩": "男"})
    assert n2 == 0 and g2["雷恩"] == "女", (n2, g2)
    # 自动结果相同 → 不重复计数
    n3, _ = apply(d, {"玛雅": "女"})
    assert n3 == 0
    # 「问过、确实判不出」要记住：否则每次补齐档案都把这批人重问一遍（实测 15 人 2 分钟）
    assert asked(d) == set()
    assert mark_unknown(d, ["红龙", "绿龙"]) == 2
    assert asked(d) == {"红龙", "绿龙"}
    assert mark_unknown(d, ["红龙"]) == 0
    assert load_raw(d)["genders"].get("雷恩") == "女"   # 记 unknown 不能碰生效表
    for f in os.listdir(d):
        os.remove(os.path.join(d, f))
    os.rmdir(d)
    print("role_gender selftest: 通过")


if __name__ == "__main__":
    selftest()
