# -*- coding: utf-8 -*-
"""把用户的评审处置提炼成「本书规则」。

为什么需要这一层
----------------
判断层原本只拿到「逐条示例」：L37 删了「笑」、L3 改成「春天的感觉」。
模型看到的是**模式**，不是**原则**——它能模仿这几行的做法，却学不会
「这本书的笑声不算音效，因为主角的笑是配音演员录的」。实测（4B，同一批候选）
有无示例会让第二章三段音乐全部翻转，说明它抓的是表面特征。

规则层要回答的是「这本书要什么、不要什么」，才能推广到没评审过的章节。

为什么必须程序化
----------------
这是给所有用户的产品，不能靠人工为每本书写规则。所以有两条路：

1. `mine_by_rules()` —— 纯规则，离线可用。从补丁的 op/kind/trigger/note
   拼句子，用户自己写的 note（如「主要角色的笑声都是声音演员录制好的」）
   直接成为规则的正文，因为那是全流程里信息密度最高的一句话。
2. `mine_by_model()` —— 本地/云端模型归纳，能把多条处置压缩成一条原则。
   要求每条规则标注依据行号，解析后逐条核对，行号不存在的直接丢弃。

存 `本书规则.json`（项目顶层，跟项目走）。指纹含补丁内容：处置一变就自动重提炼。
没有补丁的书不生成这个文件，判断层退回通用规则——不假装有口味。
"""
import hashlib
import io
import json
import meter
import os
import re
import time

SCHEMA = "migao.book_rules/2"      # 2: 规则带 use/条件/原文锚点
FILE_NAME = "本书规则.json"
MAX_RULES = 10
MIN_ITEMS = 3          # 少于 3 条处置就不提炼，样本太小学不到东西

# 补丁文件 → 操作类型
_PATCH_FILES = (
    ("exclusions_patch.json", "del"),
    ("tone_overrides.json", "rew"),
    ("position_fixes.json", "pos"),
    ("additions_patch.json", "add"),
)

_KIND_LABEL = {
    "sfx": "音效", "sfx_combo": "音效组合", "sfx_scene": "场景搭建",
    "music": "音乐", "transition": "转场",
}

# 备注里出现这些词，说明用户给的是「理由」而不是「改法」——
# 这类备注最值钱，整理成规则时优先取材。
_REASON_HINT = re.compile(
    r"因为|所以|不是|不该|不要|不能|别|忌|应该|必须|都|一律|凡是|由.{0,8}录|"
    r"主要角色|龙套|旁白|配音|演员|真实|太假|太重|太满|够了|避免|招牌|锚点|留白"
)

# 备注里出现这些词，说明用户在说「不要什么」——这种规则回答的是「该不该有」，
# 对判断层有用。反之（「要更具体」「要收敛」）只是在说怎么写，塞进判断层
# 只会稀释注意力，实测还会被读成「音乐要少」而误删。
_NEG_HINT = re.compile(r"不要|不该|不能|别|忌|避免|不用|不铺|去掉")


# ---------------------------------------------------------------------------
# 1. 读补丁
# ---------------------------------------------------------------------------
def load_patches(pdir):
    """读四张补丁，统一成 [{op, kind, label, line, trigger, note, text}]。"""
    d = os.path.join(pdir or "", "评审", "反馈补丁")
    out = []
    if not os.path.isdir(d):
        return out
    for name, op in _PATCH_FILES:
        p = os.path.join(d, name)
        if not os.path.exists(p):
            continue
        try:
            items = json.load(io.open(p, encoding="utf-8"))
        except Exception:
            continue
        for x in items or []:
            if not isinstance(x, dict):
                continue
            kind = (x.get("kind") or "").strip()
            if not kind:
                continue
            body = (x.get("text") or x.get("new_text") or "").strip()
            out.append({
                "op": op,
                "kind": kind,
                "label": _KIND_LABEL.get(kind, kind),
                "line": x.get("line"),
                "trigger": (x.get("trigger") or "").strip(),
                "note": (x.get("note") or "").strip(),
                "text": body,
            })
    out.sort(key=lambda z: (z.get("line") if isinstance(z.get("line"), int) else 0))
    return out


def _fp(items):
    raw = json.dumps(items, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _clean(s, n=60):
    s = re.sub(r"\s+", " ", (s or "")).strip()
    return s if len(s) <= n else s[:n] + "…"


# 「不要X / 避免X / 别用X」——用户主动排除的声音，是全书禁则的来源
_AVOID_RE = re.compile(r"(?:不要|避免|别用|不能用|不用)([^，。；、,;：:]{1,10})")


def _mine_avoid(items):
    """从备注里抽「本书不要什么」。不猜配器，只摘用户写过的话。"""
    out = []
    for it in items:
        for m in _AVOID_RE.finditer(it.get("note") or ""):
            w = m.group(1).strip(" 　的了着")
            if 1 <= len(w) <= 10 and w not in out:
                out.append(w)
    return out[:6]


def _line_text(pdir, lines):
    """evidence 行的原文片段：`{行号: 前 30 字}`。读不到就返回空，不影响提炼。

    为什么要把原文捞回来：规则写「同类情境要想到这类声音」，可「同类」是什么
    模型并不知道。带上那次处置的原文，它才有具体的对照物——规则说原则，
    原文说场合。这两样一起给，比再多写三条模糊规则有用。
    """
    lines = {x for x in (lines or []) if isinstance(x, int)}
    if not lines or not pdir:
        return {}
    try:
        import parse_script_docx as P
        src = ""
        proj = os.path.join(pdir, "项目.json")
        if os.path.exists(proj):
            d = json.load(io.open(proj, encoding="utf-8")) or {}
            src = d.get("primary") or ((d.get("sources") or [{}])[0]).get("path") or ""
        if not src or not os.path.exists(src):
            return {}
        data = P.load_script(src)
        out = {}
        for ch in data.get("chapters") or []:
            for p in ch.get("paragraphs") or []:
                ln = p.get("line")
                if ln in lines and ln not in out:
                    txt = re.sub(r"[\s\u3000]+", "", p.get("text") or "")
                    if txt:
                        out[ln] = txt[:30]
        return out
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# 2. 规则提炼（离线：不依赖模型）
# ---------------------------------------------------------------------------
def mine_by_rules(items):
    """纯规则提炼。每条都以「用户的原话」为正文，没有原话就用中性陈述。"""
    if not items:
        return []
    rules = []

    # ① 带理由的删除：全流程信息密度最高的一类，一条处置一条规则
    for it in items:
        if it["op"] != "del" or not it["note"]:
            continue
        trig = _clean(it["trigger"], 16)
        body = _clean(it["note"], 48)
        if not body:
            continue
        text = ("「%s」不算%s：%s" % (trig, it["label"], body)
                if trig else ("%s：%s" % (it["label"], body)))
        rules.append({"text": text, "kind": it["label"],
                      "evidence": [it["line"]], "src": "user_note",
                      "use": "judge"})

    # ② 无理由的删除：只收**具体声名**（≤16 字的 trigger）。
    #    为什么扔掉长描述：音乐段被删时 trigger 是上百字的配乐描述，写成
    #    「本样章有 3 处音乐被判为不该出现」会被模型读成「这本书音乐要少」——
    #    实测它因此把第一章 (58,65) 那段原本该留的音乐也删了。用户删的是
    #    「这三处」，不是「这一类」，没有被删理由的删除不该升级成全局倾向。
    #    短 trigger 的声名（笑、剑气、脚步）才有推广价值：它们说明「这个词不算音效」。
    noted = {it["trigger"] for it in items
             if it["op"] == "del" and it["note"] and it["trigger"]}
    bare_by_kind = {}
    for it in items:
        if (it["op"] == "del" and not it["note"] and it["trigger"]
                and len(it["trigger"]) <= 16 and it["trigger"] not in noted):
            bare_by_kind.setdefault(it["label"], []).append(it)
    for label, group in bare_by_kind.items():
        words = [_clean(it["trigger"], 14) for it in group][:6]
        if not words:
            continue
        rules.append({
            "text": "这些%s在本样章被删过，不要因为出现对应名词就加：%s"
                    % (label, "、".join(words)),
            "kind": label,
            "evidence": [it["line"] for it in group],
            "src": "user_del",
            "use": "judge",
        })

    # ③ 带理由的改写：note 写的是「为什么」，不是「改成什么」——这类不给它
    #    塞进下面那条「描述要更具体」的统计里，因为用户说的是一本书的原则
    #    （「武侠不能用电子音」「不要把音乐铺满」），聚合会把原则稀释成语调。
    reasoned = set()
    for it in items:
        if it["op"] != "rew" or not it["note"]:
            continue
        if not _REASON_HINT.search(it["note"]):
            continue
        reasoned.add(id(it))
        rules.append({
            "text": "%s：%s（原建议是「%s」）" % (
                it["label"], _clean(it["note"], 52), _clean(it["trigger"], 12)),
            "kind": it["label"],
            "evidence": [it["line"]],
            "src": "user_note",
            # 说「不要什么」的进判断层；说「怎么写」的只进渲染层
            "use": "judge" if _NEG_HINT.search(it["note"]) else "render",
        })

    # ③·五 纯措辞改写：聚合成倾向，不逐条记录「A 要写成 B」。
    #    逐条写出来只是把处置清单换个说法，占满名额还挤掉真正有原则性的条目
    #    （实测 19 条处置里 6 条改写，逐条生成会吃掉 8 个名额中的 7 个）。
    by_kind = {}
    for it in items:
        if it["op"] == "rew" and it["text"] and it["trigger"] and id(it) not in reasoned:
            by_kind.setdefault(it["label"], []).append(it)
    for label, group in by_kind.items():
        # 倾向按**总字数比**判，不能逐条比：单条里「transition」10 个字符对
        # 「（转场）空间传送的声音」11 个字符，逐条比会判成「扩写」。
        old_n = sum(len(it["trigger"]) for it in group) or 1
        new_n = sum(len(it["text"]) for it in group)
        ratio = new_n / float(old_n)
        if ratio > 1.15:
            trend = "更具体、补足细节"
        elif ratio < 0.87:
            trend = "更收敛、去掉冗余修饰"
        else:
            trend = "换成本书的说法"
        ex = "；".join("「%s」→「%s」" % (_clean(it["trigger"], 10), _clean(it["text"], 16))
                      for it in group[:2])
        rules.append({
            "text": "%s描述要%s（本样章 %d 处改写，例：%s）"
                    % (label, trend, len(group), ex),
            "kind": label,
            "evidence": [it["line"] for it in group],
            "src": "user_rewrite",
            "use": "render",
        })

    # ④ 新增：按类聚合成「什么情境要主动补」，同一个类只出一条规则
    add_by_kind = {}
    for it in items:
        if it["op"] == "add" and it["text"]:
            add_by_kind.setdefault(it["label"], []).append(it)
    for label, group in add_by_kind.items():
        ex = []
        for it in group[:3]:
            body = re.sub(r"^（[^）]{1,10}）：", "", it["text"]).strip()
            body = re.split(r"｜推荐素材", body)[0].strip()
            if body:
                ex.append("「%s」" % _clean(body, 26))
        if not ex:
            continue
        rules.append({
            "text": "本样章在 %d 处主动补过%s：%s——同类情境要想到这类声音"
                    % (len(group), label, "、".join(ex)),
            "kind": label,
            "evidence": [it["line"] for it in group],
            "src": "user_add",
            # 只有 1 处补充是「这一次他想要」，够不上「这本书都要」。
            # 单例留在 render 层当示例，不冒充判断层的规则。
            "use": "judge" if len(group) >= 2 else "case",
        })

    # ⑤ 移动：顺序是一个偏好（声音要在画面前/后）
    for it in items:
        if it["op"] != "pos":
            continue
        rules.append({
            "text": "%s的位置要按画面节奏错开（用户在此处%s）"
                    % (it["label"], _clean(it["note"] or "调整了位置", 16)),
            "kind": it["label"],
            "evidence": [it["line"]],
            "src": "user_pos",
            "use": "render",        # 位置是排版，不回答「该不该有」
        })

    # ⑥ 避免清单：从「带否定的备注」里抽本书不要什么。
    #    至少要 2 个才成条——单个否定词可能只是针对那一处，不是全书禁则。
    avoid = _mine_avoid(items)
    if len(avoid) >= 2:
        rules.append({
            "text": "本书避免这些声音：%s" % "、".join(avoid),
            "kind": "避免",
            "evidence": [it["line"] for it in items
                         if _AVOID_RE.search(it.get("note") or "")],
            "src": "user_note",
            "use": "judge",
        })

    return _dedup_cap(rules)


def _dedup_cap(rules):
    """去掉重复文本，按「判断层要用 > 有用户原话 > 无原话」排序，限制总条数。"""
    seen, out = set(), []
    # 排序即优先级。`use` 放第一位：名额只有 10 个，判断层要用的规则
    # 必须先占住——过去措辞类改写会吃掉 7 个名额，真正能判「该不该有」
    # 的规则反而被挤出提示词。
    use_rank = {"judge": 0, "render": 1, "case": 2}
    # 用户写了理由的处置最可信，其次是「什么不该出现」（排他约束），
    # 再是「什么要主动补」，最后才是措辞层面的改写与位移。
    order = {"user_note": 0, "user_del": 1, "user_add": 2,
             "user_rewrite": 3, "user_pos": 4}
    for r in sorted(rules, key=lambda z: (use_rank.get(z.get("use") or "judge", 1),
                                          order.get(z["src"], 9))):
        key = re.sub(r"\d+", "", r["text"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
        if len(out) >= MAX_RULES:
            break
    for i, r in enumerate(out, 1):
        r["id"] = "R%d" % i
        r.setdefault("use", "judge")
        r["evidence"] = sorted({x for x in r["evidence"] if isinstance(x, int)})
    return out


# ---------------------------------------------------------------------------
# 3. 规则提炼（模型：能把多条处置压成一条原则）
# ---------------------------------------------------------------------------
_SYS = (
    "你是有声书制作顾问。下面是一位制作人在样章评审里做过的处置，"
    "包含原文建议、他的改法、以及他写的理由。\n"
    "请归纳出 5-8 条【本书规则】，供后续章节沿用。\n"
    "要求：\n"
    "1. 只归纳有处置支撑的，不要编造，不要写成通用音效常识；\n"
    "2. 能推广到新章节，不要出现具体行号或整句照抄原文；\n"
    "3. 祈使句，每条 15-40 字；\n"
    "4. 每条末尾用（依据 L行号）标注支撑它的处置，行号必须在给定范围里；\n"
    "5. **必须带适用条件**：用「当…时」「凡是…」开头，或写成「…不算音效」这种排他句。\n"
    "   写不出适用条件的（比如「描述要更具体」）不是规则，不要输出；\n"
    "6. 只写「该不该有」「算不算」，不要写「怎么写」「怎么排版」——那是另一层的事。\n"
    "输出格式：每行一条，形如\n"
    "R1 当主要角色笑或哭时，不标音效（依据 L37）\n"
    "不要解释，不要空行。"
)


def build_prompt(items):
    lines = []
    for it in items:
        tag = {"del": "删除", "rew": "改写", "add": "新增", "pos": "移动"}[it["op"]]
        seg = "L%s %s%s" % (it.get("line"), tag, it["label"])
        if it["trigger"]:
            seg += "：原「%s」" % _clean(it["trigger"], 40)
        if it["text"]:
            seg += " → 「%s」" % _clean(it["text"], 40)
        if it["note"]:
            seg += "（理由：%s）" % _clean(it["note"], 50)
        lines.append(seg)
    return "【处置清单】\n" + "\n".join(lines) + "\n\n请归纳本书规则。"


_RE_RULE = re.compile(r"^\s*R?\d*[.、]?\s*(.+?)\s*[（(]依据\s*([L\d,，\s]+)[）)]\s*$")

# 规则是否「带适用条件」。没有条件的规则（「描述要更具体」）推广不到具体候选点上，
# 降级成示例留在渲染层，不占判断层的注意力名额。
_COND_RE = re.compile(r"当|凡|一律|所有|每次|只要|若|不作为|不算|不要|不得|只用")


def parse_reply(text, items):
    """解析模型输出。行号必须真实存在，否则这条规则丢弃（防编造依据）。"""
    valid = {it["line"] for it in items if isinstance(it.get("line"), int)}
    out = []
    for raw in (text or "").splitlines():
        m = _RE_RULE.match(raw.strip())
        if not m:
            continue
        body = m.group(1).strip(" -—·")
        nums = [int(x) for x in re.findall(r"\d+", m.group(2))]
        ev = [n for n in nums if n in valid]
        if not body or len(body) < 8 or not ev:
            continue
        out.append({"text": body, "kind": "", "evidence": sorted(set(ev)),
                    "src": "model",
                    "use": "judge" if _COND_RE.search(body) else "case"})
    return _dedup_cap(out)[:MAX_RULES]


def mine_by_model(items, backend=None, log=None):
    if not backend or not items:
        return []
    try:
        meter.begin("本书规则")
        raw = backend.complete("/no_think\n" + _SYS, build_prompt(items))
    except Exception as e:
        if log:
            log("规则提炼：模型调用失败（%s），改用规则版" % e)
        return []
    rules = parse_reply(raw, items)
    if log:
        log("规则提炼：模型归纳 %d 条" % len(rules))
    return rules


# ---------------------------------------------------------------------------
# 4. 落盘 / 读取
# ---------------------------------------------------------------------------
def path_of(pdir):
    return os.path.join(pdir or "", FILE_NAME)


def load(pdir):
    p = path_of(pdir)
    if not os.path.exists(p):
        return None
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return None
    return d if isinstance(d, dict) else None


def save(pdir, data):
    p = path_of(pdir)
    try:
        io.open(p, "w", encoding="utf-8").write(
            json.dumps(data, ensure_ascii=False, indent=2))
        return True
    except Exception:
        return False


def ensure(pdir, backend=None, force=False, log=None):
    """保证 `本书规则.json` 存在且与当前补丁一致，返回规则列表。

    补丁一变（用户又评审了一轮），指纹不符 → 自动重提炼。
    模型不在线时退回规则版：宁可粗糙，也不能因为没模型就没有规则。
    """
    items = load_patches(pdir)
    if len(items) < MIN_ITEMS:
        return []
    fp = _fp(items)
    cur = load(pdir)
    if (not force and cur and cur.get("fingerprint") == fp
            and cur.get("schema") == SCHEMA and cur.get("rules")):
        return cur["rules"]

    rules = mine_by_model(items, backend, log) or mine_by_rules(items)
    if not rules:
        return []
    # 附上每条规则那次处置的原文：规则说原则，原文说场合。
    # 读不到正文（未解析的原稿）就跳过，不影响提炼结果。
    ctx = _line_text(pdir, {x for r in rules for x in (r.get("evidence") or [])})
    for r in rules:
        hit = [ctx[x] for x in (r.get("evidence") or []) if x in ctx][:2]
        if hit:
            r["context"] = hit
    data = {
        "schema": SCHEMA,
        "fingerprint": fp,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": rules[0].get("src") if rules[0].get("src") == "model" else "rule",
        "from_items": len(items),
        "rules": rules,
    }
    if save(pdir, data) and log:
        log("本书规则：从 %d 条处置提炼 %d 条（%s）"
            % (len(items), len(rules), "模型" if data["source"] == "model" else "规则"))
    return rules


# ---------------------------------------------------------------------------
# 5. 提示词片段
# ---------------------------------------------------------------------------
def as_prompt(rules, use="judge", limit=MAX_RULES):
    """规则 → 提示词段落。没有规则返回空串，调用方据此跳过整段。

    `use="judge"`（默认）只取回答「该不该有」的规则。写法类（描述要多具体、
    要多收敛、位置怎么排）对留/删没有信息量，实测还会被读成「音乐要少」
    而误删——它们留给渲染层，用 `use="render"` 取；`use=None` 取全部。
    """
    if not rules:
        return ""
    rs = (list(rules) if use is None else
          [r for r in rules if (r.get("use") or "judge") == use])
    lines = []
    for r in rs[:limit]:
        ev = ("（依据 L%s）" % "、L".join(str(x) for x in r["evidence"])
              if r.get("evidence") else "")
        cx = ("（当时在：「%s」）" % "／".join(r["context"])) if r.get("context") else ""
        lines.append("%s %s%s%s" % (r.get("id") or "-", r["text"], ev, cx))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 6. 自测
# ---------------------------------------------------------------------------
def _selftest():
    import shutil
    import tempfile

    ok = fail = 0

    def chk(cond, name):
        nonlocal ok, fail
        if cond:
            ok += 1
        else:
            fail += 1
            print("  FAIL:", name)

    items = [
        {"op": "del", "kind": "sfx", "label": "音效", "line": 37,
         "trigger": "笑", "note": "主要角色的笑声都是声音演员录制好的", "text": ""},
        {"op": "rew", "kind": "sfx", "label": "音效", "line": 64,
         "trigger": "脚步声", "note": "脚步声渐远。", "text": "脚步声渐远。"},
        {"op": "add", "kind": "music", "label": "音乐", "line": 37,
         "trigger": "", "note": "",
         "text": "（音乐起）：低沉的弦乐，略有些紧张｜推荐素材：strings tense"},
        {"op": "pos", "kind": "music", "label": "音乐", "line": 81,
         "trigger": "弦乐四重奏", "note": "3行之后", "text": ""},
    ]
    rules = mine_by_rules(items)
    chk(len(rules) >= 3, "规则条数")
    chk(any("声音演员" in r["text"] for r in rules), "用户理由进正文")
    chk(all(r.get("id") for r in rules), "都有编号")
    chk(all(r["evidence"] for r in rules), "都有依据行")

    prompt = as_prompt(rules)
    chk("R1" in prompt and "依据 L" in prompt, "提示词格式")

    # 分流：判断层只拿「该不该有」，写法类（位置/措辞）留给渲染层。
    # 过去全塞进去，措辞类吃掉名额、还实测被读成「音乐要少」而误删。
    chk(any(r["use"] == "judge" for r in rules), "有判断层规则")
    chk("位置要按画面节奏" not in as_prompt(rules), "判断层不含位置类")
    chk("位置要按画面节奏" in as_prompt(rules, "render"), "渲染层含位置类")

    # 单例新增只当示例：「这一次他想要」够不上「这本书都要」
    add_rules = [r for r in rules if r["src"] == "user_add"]
    chk(add_rules and all(r["use"] == "case" for r in add_rules), "单例新增降为示例")

    # 模型写的规则：没有适用条件的降级为示例
    cond = parse_reply("R1 主角的笑声不作为音效（依据 L37）\n"
                       "R2 音效描述要更具体一些更完整（依据 L64）\n", items)
    chk(len(cond) == 2 and cond[0]["use"] == "judge" and cond[1]["use"] == "case",
        "无条件规则降为示例")

    # 模型输出解析：编造的行号必须被丢弃
    raw = ("R1 主角的笑声不作为音效（依据 L37）\n"
           "R2 音乐要低伏不要明亮（依据 L999）\n"
           "R3 太短（依据 L64）\n"
           "随便一句没有格式的话\n")
    got = parse_reply(raw, items)
    chk(len(got) == 1 and got[0]["evidence"] == [37], "丢弃编造依据")

    tmp = tempfile.mkdtemp()
    try:
        os.makedirs(os.path.join(tmp, "评审", "反馈补丁"))
        io.open(os.path.join(tmp, "评审", "反馈补丁", "exclusions_patch.json"),
                "w", encoding="utf-8").write(json.dumps(
                    [{"line": 37, "kind": "sfx", "trigger": "笑",
                      "note": "主角的笑由配音演员录"}], ensure_ascii=False))
        chk(load_patches(tmp) and ensure(tmp) == [], "少于3条不提炼")

        io.open(os.path.join(tmp, "评审", "反馈补丁", "tone_overrides.json"),
                "w", encoding="utf-8").write(json.dumps(
                    [{"line": 64, "kind": "sfx", "trigger": "脚步声",
                      "new_text": "脚步声渐远"}, {"line": 65, "kind": "music",
                      "trigger": "弦乐", "new_text": "低沉的弦乐"}],
                    ensure_ascii=False))
        r1 = ensure(tmp)
        chk(len(r1) >= 2, "自动提炼")
        chk(os.path.exists(path_of(tmp)), "落盘")
        r2 = ensure(tmp)
        chk(r1 == r2, "指纹命中不重算")
        d = load(tmp)
        chk(d and d["schema"] == SCHEMA, "schema")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("book_rules selftest: %d/%d" % (ok, ok + fail))
    return fail == 0


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(0 if _selftest() else 1)
    if len(sys.argv) > 1:
        _d = sys.argv[1]
        _r = ensure(_d, log=print)
        print(as_prompt(_r) or "（这本书还没有足够处置，未生成规则）")
    else:
        print("book_rules.py <项目目录>    # 提炼并打印本书规则")
        print("book_rules.py --selftest")
