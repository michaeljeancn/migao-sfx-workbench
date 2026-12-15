#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""说话人判定规则层（v14）：规则只判有句法证据的块，其余交给模型建议 + 人工确认。

来源：P0 v3 + P1 v5/v14 三轮实测，全书 6666 块基准 32.4% 覆盖 / 99.2% 准确。
纯标准库，不读任何路径、不写任何文件；名字表由调用方从章节角色表传入。

为什么只自动这一层：未判块里 37.3% 连人名都不在附近、20.3% 是纯对白，
单点证据准确率只有 46~75%，达不到自动写盘的门槛（≥98%）。模型只做预选。
"""
import re


# ---- 基础：子句切分 / 名字定位 / 主语 ----

SPEECH_VERB = (
    "说道|问道|答道|回道|应道|笑道|冷笑道|苦笑道|怒道|喝道|喊道|叫道|骂道|"
    "低声道|沉声道|冷声道|嘶声道|平静道|淡淡的道|淡淡的解释道|开口道|开口问|"
    "回答道|解释说|解释道|继续说|接着说|补充道|提醒道|反问道|追问道|"
    "嘟囔|嘀咕|呢喃|喃喃|询问着|问着|喜道|失笑道|迎接道|"
    "说|问|答|道|喊|叫|骂"
)
VERB_RE = re.compile("(?:%s)" % SPEECH_VERB)

OBJ_MARK = ("对着", "对", "向", "朝", "冲", "给", "与", "和", "跟",
            "向着", "朝着", "冲着", "询问着", "问着", "看着", "望着", "盯着", "打量着")
# 分句以这些开头 → 状语/被动/动词短语，不在这里定主语
ADV_HEAD = ("在", "从", "于", "被", "将", "把", "不待", "待到", "待", "等",
            "随着", "听", "见", "看到", "看见", "望着", "看着", "见着",
            "跟在", "坐在", "站在", "靠在", "来自", "处于", "位于")
# 「没想到 / 不料 / 谁知」起头的分句是宾语从句：里面出现的名字是从句主语
# （「没想到魔女大人竟然会询问他的名字」），不是这句的说话人。汉语通用结构。
CLAUSE_OBJ_HEAD = ("没想到", "没料到", "不料", "不想", "谁知", "岂料", "怎知",
                   "哪知", "哪料到", "忽然想到", "忽然想起", "突然想到")
# 身份/种族/职务词：可以写在人名的前面当定语（「半精灵卡米尔」「管家凯尔特」）。
# 汉语定语在前、中心语在后，所以「身份词 + 人名」连写时名字在后一个。
# 这份表只用于**连写**场合，不用于独立判定——「管家道：…」里的管家仍是角色名。
_IDENT = set("""
精灵 半精灵 木精灵 高等精灵 暗精灵 血精灵 兽人 半兽人 矮人 巨人 龙人 龙族 魔族 人族 人类 亡灵 巫妖 吸血鬼 天使 恶魔 神族 海族 羽人 猫人 狼人 管家 侍者 女仆 侍女 仆人 老板 掌柜 队长 团长 将军 元帅 统领 军团长 伯爵 公爵 男爵 子爵 侯爵 国王 皇帝 女王 王子 公主 亲王 大公 教宗 教皇 主教 大主教 祭司 大祭司 长老 族长 酋长 首领 大人 阁下 殿下 陛下 骑士 圣骑士 法师 巫师 女巫 魔女 大魔女 修士 修女 术士 学者 商人 奴隶 学徒 护卫 侍卫 卫兵 士兵 老兵 新兵 死灵法师 德鲁伊 萨满 大萨满 牧首 典狱长 首相
""".split())
CAUSATIVE = ("让", "使", "令")
PRONOUN = ("他们", "她们", "它", "他", "她", "对方", "两人", "众人")

CLAUSE_RE = re.compile(r"[^，。；！？：、\n]+")


def clauses(text):
    return [c for c in CLAUSE_RE.findall(text or "") if c.strip()]


def names_in(text, names):
    hits, taken = [], [False] * len(text)
    for name in sorted(names, key=len, reverse=True):
        if not name:
            continue
        start = 0
        while True:
            i = text.find(name, start)
            if i < 0:
                break
            if not any(taken[i:i + len(name)]):
                for k in range(i, i + len(name)):
                    taken[k] = True
                hits.append((i, name))
            start = i + len(name)
    return sorted(hits)


def is_object(text, pos):
    head = text[max(0, pos - 3):pos]
    return any(head.endswith(m) for m in OBJ_MARK)


def is_possessive(text, pos, name):
    """「X 的…」「X 那…」→ 修饰语，不是主语（允许中间夹 1–2 字：调侃的话语）。

    但名字在**子句最前面**（pos == 0）时不可能是定语——汉语定语必须在中心语
    之前，句首位置只能是主语或呼语。原实现只看后 3 字里有没有「的」，于是
    「拉弥娅紧紧的抿着唇」「卡文迪许伯爵惊奇的看着…」里的副词「紧紧的」
    「惊奇的」把句首主语误判成定语，规则层整句弃权，对白被回合推断抢走
    （12-15 实测情形1 的 173 块错大半出于此）。
    """
    if pos <= 0:
        return False
    tail = text[pos + len(name):pos + len(name) + 3]
    return "的" in tail[:3] or tail[:1] in ("那", "这")


OBJ_TAIL = ("了", "着", "过")


def starts_with_adv(clause):
    s = clause.strip()
    return any(s.startswith(x) for x in ADV_HEAD)


def subject_of(clause, names):
    """分句主语（只认开头 ≤4 字修饰后的人名，排除宾语/领属）。"""
    if starts_with_adv(clause):
        return None
    s0 = clause.strip()
    # 「没想到 X 竟然会询问他」：X 在宾语从句里当主语，不是这句的说话人
    if any(s0.startswith(x) for x in CLAUSE_OBJ_HEAD):
        return None
    # 分句以代词开头 → 主语是代词，后文出现的人名一律不是主语
    if any(s0.startswith(x) for x in PRONOUN):
        return None
    for pos, name in names_in(clause, names):
        if pos > 4:
            return None
        if is_object(clause, pos):
            return None
        if is_possessive(clause, pos, name):
            return None
        # 人名前紧邻动词助词（拦住了国王 / 看了拉弥娅一眼）→ 是宾语
        if any(clause[max(0, pos - 3):pos].endswith(t) for t in OBJ_TAIL):
            return None
        # 「半精灵卡米尔」「管家凯尔特」：身份词在前、真名在后，紧挨着写。
        # 定语在中心语之前，所以取后面那个。**只有连写才取后者**——单独出现的
        # 「管家道：…」仍然返回「管家」，这类词在很多书里本身就是角色名。
        tail = clause[pos + len(name):]
        for p2, n2 in names_in(tail, names):
            if p2 == 0:
                return n2
            break
        return name
    return None


def causative_subject(clause, names):
    """「让/使/令 + 人名」→ 该人名成为后续主语。"""
    for cw in CAUSATIVE:
        i = clause.find(cw)
        if i < 0:
            continue
        seg = clause[i + len(cw):]
        hits = names_in(seg, names)
        if hits:
            return hits[0][1]
    return None


def track_subject_before(before, names):
    subj = None
    answer = None
    for cl in clauses(before):
        s = subject_of(cl, names)
        if s:
            subj = s
        else:
            cs = causative_subject(cl, names)
            if cs:
                subj = cs
            else:
                lead = cl.strip()
                if any(lead.startswith(x) for x in PRONOUN):
                    pass                      # 代词沿用；subj 为空则仍为空
        if VERB_RE.search(cl):
            answer = subj
    return answer


def pick_after(after, names):
    if not after:
        return None
    s = after.strip()
    for pos, name in names_in(s, names):
        if pos > 8:
            return None
        if is_object(s, pos):
            return None
        if VERB_RE.search(s[pos + len(name):pos + len(name) + 14]):
            return name
        return None
    return None


PURE_ATTR_RE = re.compile(
    r"^[^，。！？]{0,6}(?:%s)[的]?[。！？：]?$" % SPEECH_VERB)


def pick_next_line(nxt, names):
    """下一行是「纯引导语」才认：整行除少量修饰外只剩 人名+说话动词+标点。"""
    if not nxt:
        return None
    s = nxt.strip().strip("　 ")
    if len(s) > 26:
        return None
    hits = names_in(s, names)
    if not hits:
        return None
    pos, name = hits[0]
    if pos > 4 or is_object(s, pos):
        return None
    if is_possessive(s, pos, name):
        return None
    body = s[pos:]                      # 从人名到行尾
    if not PURE_ATTR_RE.match(body):
        return None
    if names_in(body[len(name):], names):
        return None
    return name



# ---- v5 收束：宾语标记 / 地点状语 / 否定归属 ----

def norm(s):
    return re.sub(r"\s+", " ", (s or "").replace("　", " ")).strip()


# ---- F4：宾语标记允许中间夹身份词 ----
OBJ_RE = re.compile(r"(对着|对|向着|朝|朝着|冲|冲着|给|与|和|跟|问着|看着|望着|盯着|打量着|看向|望向|瞥向|扫向|瞧向|盯向|走向|问向|打断|喊住|叫住|拦住|拉住|扶住|抓住|拍了拍|看了看)"
                    r"[^，。！？]{0,4}$")
LOC_TAIL = ("身后", "身前", "面前", "身边", "身旁", "旁边", "对面", "眼中", "手里",
            "背上", "肩上", "心里", "口中", "嘴上", "身侧", "座下", "脚下")
NEG_HEAD = ("没", "不", "别", "未", "无需", "无法", "难以")
NON_ATTR_TAIL = ("什么", "话", "过", "着", "的", "了")


def is_object2(text, pos):
    return bool(OBJ_RE.search(text[max(0, pos - 8):pos]))


def locative_after(text, pos, name):
    tail = text[pos + len(name):pos + len(name) + 2]
    return any(tail.startswith(x) for x in LOC_TAIL)


def attr_verb(nxt, name_pos, name_len):
    """名字后面 24 字内的说动词，且不是「没说什么/不再说话」。"""
    seg = nxt[name_pos + name_len:name_pos + name_len + 24]
    for m in VERB_RE.finditer(seg):
        before2 = seg[max(0, m.start() - 2):m.start()]
        if any(before2.endswith(x) for x in NEG_HEAD):
            continue
        tail1 = seg[m.end():m.end() + 1]
        if tail1 in NON_ATTR_TAIL:
            continue
        return True
    return False


def next_strict(nxt, names, pure):
    if not nxt or not pure:
        return None
    hits = names_in(nxt, names)
    if not hits or hits[0][0] != 0:
        return None
    nm = hits[0][1]
    if len(set(h[1] for h in hits)) != 1:
        return None
    if locative_after(nxt, 0, nm):
        return None
    if not attr_verb(nxt, 0, len(nm)):
        return None
    return nm


def unique_narr_local(before, after, names):
    """只看紧邻引号的两小段：引号前最后一个子句、引号后第一个子句。"""
    win = []
    cb = clauses(before)
    ca = clauses(after)
    if cb:
        win.append(cb[-1])
    if ca:
        win.append(ca[0])
    cand = []
    for cl in win:
        nm = subject_of(cl, names)
        if nm and nm not in cand:
            cand.append(nm)
    return cand[0] if len(cand) == 1 else None


# ---- v14 定稿：唯一主语 / 严格下一行 / 呼语否决 ----

TURN = ("却", "但", "可", "然而", "没想到", "结果", "反而", "竟", "谁知", "不料",
        "偏偏", "只是", "不过", "随即", "接着", "然后")
PRON = ("他们", "她们", "它", "他", "她")
ANAPHOR = ("有人", "对方", "声音", "这位", "那位", "此人", "那人", "众人", "大家",
           "两人", "几人", "一道", "一个")
NAME_ALT = None


def names_re(names):
    return "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))


def perceive2(before, names):
    """只听/只见/忽听/就听/只听 + 人名 + 说动词 → 人名。"""
    m = re.search(r"(?:只听|只见|忽听|就听|却听|又听|耳听|眼看)(%s)" % names_re(names),
                  before or "")
    if not m:
        return None
    tail = before[m.end():m.end() + 10]
    if VERB_RE.search(tail) and "的声音" not in tail:
        return m.group(1)
    return None


PERCEIVE = re.compile(r"(看着|望着|盯着|看向|望向|瞥向|扫向|瞧向|打量|对着|朝着|冲向|问向)")


def de_subject(before, names):
    """「…的 + 人名」：前置定语作主语；但「看向/对着…的X」是宾语。"""
    m = re.search(r"的(%s)" % names_re(names), before or "")
    if not m:
        return None
    nm = m.group(1)
    head, tail = before[:m.start()], before[m.end():]
    if PERCEIVE.search(head) or any(x in head for x in ("看向", "望向", "看向", "看",
                                                        "望", "盯", "问向", "打断", "吓")):
        return None
    rest = names_in(tail, names)
    if rest and rest[0][1] != nm:              # 后面还有别的名字（「的X和Y」）→ 不取
        return None
    return nm


COMPOUND_BAD = (
    "知道", "通道", "味道", "难道", "地道", "一道", "街道", "铁道", "霸道", "人道",
    "天道", "大道", "王道", "车道", "跑道", "频道", "报道", "门道", "正道", "邪道",
    "听说", "虽说", "小说", "传说", "据说", "学说", "解说", "劝说",
    "叫喊", "叫声", "名叫", "叫做", "尖叫", "喊叫", "喊声", "呐喊", "呼喊",
    "问题", "学问", "疑问", "顾问", "访问", "慰问", "骂声", "叫骂", "么说", "是说",
)
TAIL_OK = "，。！？：、” \t"


def has_attr(clause):
    """子句里有没有「真正的归属语」：说动词在子句末尾，且不是「知道/通道/一道」这类词。"""
    s = (clause or "").strip()
    for m in VERB_RE.finditer(s):
        j = m.end()
        if j < len(s) and s[j] in "着了":
            j += 1
        if j < len(s) and s[j] not in TAIL_OK:
            continue
        comp = s[max(0, m.start() - 1):m.end()]
        if comp in COMPOUND_BAD:
            continue
        return True
    return False


OBJ_AFTER = ("一眼", "一下", "一大跳", "一声", "一遍", "一会", "一句", "一拳", "一脚")
ADV_EXTRA = ("不等", "未等", "不待", "没等", "待到", "等到", "来到", "走到", "回到",
             "进入", "走向", "赶往", "冲向", "走到", "坐在", "站在", "靠在", "躲在")


def subject_strict(clause, names):
    head = clause.strip()
    if any(head.startswith(x) for x in ADV_HEAD + ADV_EXTRA):
        return None
    # 「没想到魔女大人竟然会询问他的名字」——这是宾语从句，魔女在从句里当主语，
    # 说话的是主句那个人。从这种分句里认名字必错，直接弃权。
    if any(head.startswith(x) for x in CLAUSE_OBJ_HEAD):
        return None
    # 位置一律按 strip 后的 head 计算，不能用 clause。
    # 正文段落带两个全角缩进「　　」，names_in 给出的 pos 因此是 2 而不是 0：
    #   「　　德亚这才点了点头」→ tail = text[4:7] = "这才点"，首字「这」把
    #   is_possessive 的指示词分支点亮，句首主语被当成定语丢掉；
    #   「　　拉弥娅紧紧的抿着唇」同理。反过来「　　在屋里的德亚」又因为多了
    #   两个空格，ADV_HEAD 的「在」匹配不上，地点状语会被当成主语。
    # 12-15 加的 pos <= 0 保护之所以没生效，就是因为拿到了带空格的 pos。
    for pos, nm in names_in(head, names):
        if pos > 4:
            continue
        if is_object2(head, pos):
            continue
        if is_possessive(head, pos, nm):
            continue
        if head[pos + len(nm):pos + len(nm) + 3].startswith(OBJ_AFTER):
            continue
        # 「半精灵卡米尔」「管家凯尔特」：身份词与真名连写，定语在前、名字在后。
        # 三个条件缺一不可：① 前者是身份/种族/职务词（否则「德亚闻言」会取成
        # 「闻言」——闻言是德亚的动作，不是他的名字）② 后者紧挨着 ③ 后者在名册里。
        # 单独出现的「管家道：…」不走这条，仍旧返回它自己。
        if nm in _IDENT:
            tail = head[pos + len(nm):]
            for p2, n2 in names_in(tail, names):
                if p2 == 0:
                    return n2
                break
        return nm
    return None


def unique_narr_local9(before, after, names):
    win = []
    cb = clauses(before)
    ca = clauses(after)
    if cb:
        win.append(cb[-1])
    if ca:
        win.append(ca[0])
    cand = []
    for cl in win:
        nm = subject_strict(cl, names)
        if nm and nm not in cand:
            cand.append(nm)
    return cand[0] if len(cand) == 1 else None


ANAPHOR_W = ("有人", "某人", "对方", "声音", "这位", "那位", "此人", "那人",
             "众人", "一道", "一个")


def unique_narr_wide(before, after, names):
    """整段叙述扫一遍：只有一个人名像主语、且没有任何指代词 → 认。"""
    cand = []
    for seg in (before, after):
        for cl in clauses(seg):
            if any(a in cl for a in ANAPHOR_W):
                return None
            if any(cl.strip().startswith(p) for p in ("他", "她", "他们", "她们")):
                return None
            nm = subject_strict(cl, names)
            if nm and nm not in cand:
                cand.append(nm)
    return cand[0] if len(cand) == 1 else None


def next_strict9(nxt, names, pure):
    if not nxt or not pure:
        return None
    hits = names_in(nxt, names)
    if not hits or hits[0][0] != 0:
        return None
    nm = hits[0][1]
    if len(set(h[1] for h in hits)) != 1:
        return None
    if locative_after(nxt, 0, nm):
        return None
    if not has_attr(nxt[len(nm):len(nm) + 26]):
        return None
    return nm


def last_verb_clause(cls):
    for k in range(len(cls) - 1, -1, -1):
        if has_attr(cls[k]):
            return k
    return None


def same_clause_v7(before, names):
    cls = [c.strip() for c in clauses(before)]
    if not cls:
        return None
    idx = last_verb_clause(cls)
    if idx is None:
        # 引导语里**没有**「…道：」这类归属子句时（「德亚这才点了点头：」
        # 「德亚愕然，他立刻怒了：」「卡文迪许伯爵惊奇的看着自己的二儿子，」），
        # 说话人仍然是引导语的主语——整句只有一个带名字主语就是它。
        # 原实现直接 return None，等于把「X 做了个动作，然后说话」这种最常见的
        # 汉语叙述整句弃权，交给回合推断去猜（12-15 实测：情形1 的 173 块
        # 错里绝大多数是这种）。规则层宁可不判也不能乱判：出现两个人名、
        # 有宾语从句、或有人名当宾语时，仍旧弃权。
        cand = []
        for c0 in cls:
            nm0 = subject_strict(c0, names)
            if nm0 and nm0 not in cand:
                cand.append(nm0)
        if len(cand) == 1 and len(names_in("，".join(cls), names)) == 1:
            return cand[0]
        return None
    cl = cls[idx]

    # G3：转折句只认本句显式名字
    turn = next((t for t in TURN if cl.startswith(t)), None)
    body = cl[len(turn):] if turn else cl

    # G1：代词主语的子句本身不报名字，但**同一引导语内**的代词指代是确定
    # 的——「卡米尔回过神来，他回道：」「伊尔文…点了下头，他对着德亚道：」
    # 里的「他」只能指前一小句的主语。原实现一律 return None，等于把这些
    # 最常见的汉语叙述句式整句弃权，名字明明就在同一句里（12-15 实测：
    # 情形1 的 173 块错里绝大多数是这种）。只在**紧邻前一小句有唯一主语**
    # 时继承；跨句、前句有歧义、或前句本身起于代词，一律仍弃权。
    if any(body.startswith(p) for p in PRON):
        # 往前找同一引导语内的第一个「带名字主语」子句；中途遇到宾语从句、
        # 或另一个也起于代词的子句就停（那说明视角换过人，不再确定）。
        # 「派翠西娅看到德亚的疑惑，她更急了，手舞足蹈的道：」要能跨过
        # 「她更急了」找到派翠西娅。
        for k in range(idx - 1, -1, -1):
            c0 = cls[k]
            if any(c0.startswith(x) for x in CLAUSE_OBJ_HEAD):
                return None
            if any(c0.startswith(p) for p in PRON):
                continue
            s0 = subject_strict(c0, names)
            if s0:
                return s0
            if names_in(c0, names):
                return None          # 前句名字不是主语（宾语/呼语），别猜
        return None
    # G2：指代词 — 指不出来就弃权
    if any(a in body for a in ANAPHOR):
        return None
    # N1：听觉/视觉引出名字
    nm = perceive2(body, names)
    if nm:
        return nm
    # N2：前置定语主语
    nm = de_subject(body, names)
    if nm:
        return nm

    nm = subject_strict(body, names)
    if nm:
        return nm
    if names_in(body, names):
        return None                    # 句中有名字但不是主语 → 宾语/呼语，别猜

    # 主语继承：从最近一个「带名字主语」的子句往回找
    for k in range(idx - 1, -1, -1):
        c = cls[k]
        # 宾语从句（「没想到 X 竟然会询问他」）：这里的主语属于从句，不是说话人；
        # 也不能越过它继续往前找，因为视角已经切到被别人观察的那件事上了。
        if any(c.startswith(x) for x in CLAUSE_OBJ_HEAD):
            return None
        # G4：中间出现**独立的**代词主语 → 指代已换人。
        # 但子句内部嵌着代词（「他对着德亚道」）或子句本身只是省略主语的
        # 动作（「手舞足蹈的道」）不算换人：同一引导语内「A…，她…，…道：」
        # 里的「她」仍指 A。原实现只要子句里出现「，他」就弃权，把
        # 「派翠西娅看到德亚的疑惑，她更急了，手舞足蹈的道：」判成无主。
        if any(c.startswith(p) for p in PRON):
            continue
        if any(("," + p) in c for p in PRON):
            return None
        if any(a in c for a in ("有人", "某人", "对方", "众人", "一道声音")):
            return None
        s = subject_strict(c, names)
        if s:
            return s
        hits = names_in(c, names)
        if hits:
            # 该子句里有人名但不是主语：如果是「的X」定语，取最后一个
            d = de_subject(c, names)
            if d:
                return d
            return None
    return None


def is_vocative(speech, name):
    """本块台词里「名字+逗号/叹号」= 在称呼这个人，他不可能是说话人。

    例外：说话人在这句里自报了同一个名字（「我叫艾伦，魔女大人」「拜尔德，我叫
    拜尔德」）。自报姓名天然不是呼语，否则自我介绍会被自己否掉——实测本书 6 处
    自我介绍全被这条吃掉（2026-12-01）。
    """
    if not speech or not name:
        return False
    if self_intro(speech) == name:
        return False
    for m in re.finditer(re.escape(name), speech):
        tail = speech[m.end():m.end() + 1]
        if tail in ("，", "！", "？", "啊", "呀", "、"):
            return True
        head = speech[max(0, m.start() - 2):m.start()]
        if head.endswith(("大人", "陛下", "殿下", "少爷", "小姐", "老师", "先生")):
            return True
    return False


# ---- v15：引号内自我介绍 -------------------------------------------------
# 「我叫艾伦」「我的名字是雷蒙德」——说话人自己报了名字。这是全书最强的说话人
# 锚点：不依赖叙述推断、不依赖模型，规则层一次就定死。
#
# 只认「叫 / 叫做」，**不认「我是…」**：实测本书 57 处「我是X」里真名不到 6 处，
# 其余全是普通台词（我是个好人 / 我是不会偷看的 / 我是有事吗 / 我是教会的枢机
# 主教），收进来就是灾难。
_INTRO_RE = re.compile(r"(?:我叫做|我叫|我的名字是|我的名字叫)"
                       r"([^\s，。！？、；：“”‘’…—\d]{2,10})")
# 名字里出现这些字 → 「我叫」后面接的不是名字：我叫声老大 / 我叫他过来 / 我叫
# 你好看 / 我叫什么名字 / 我叫上了。宁可漏，不可错——错一个人名会污染整章台词归属。
_INTRO_BAD = re.compile(r"[的是不个这那谁声做怎什他她你我们把被给对向从要想着过来了得大家人事话样]")
_INTRO_TAIL = re.compile(r"[啊呀呢吧哦嘛]$")
# 名字长度：带点号的西式全名可以长（伊尔文.冯.哈布斯堡），纯中文名极少超过 5 字。
# 「大家安静」「我叫上了」这类靠上面的禁用字挡，不靠长度。
_INTRO_MAX_CJK, _INTRO_MAX_DOT = 5, 14


def self_intro(speech):
    """从**台词本体**里抽自我介绍的人名；没有就返回 None。

    只喂 speech_text：叙述里的「他说他叫X」是转述，不是说话人自报，不算。
    露了名就给，无名字返回 None——由调用方决定它是不是冲突。
    """
    if not speech:
        return None
    for m in _INTRO_RE.finditer(speech):
        nm = _INTRO_TAIL.sub("", m.group(1).strip())
        cap = _INTRO_MAX_DOT if ("." in nm or "·" in nm) else _INTRO_MAX_CJK
        if not (2 <= len(nm) <= cap):
            continue
        if _INTRO_BAD.search(nm):
            continue
        return nm
    return None


def decide(p, i, paras, names):
    clean = p.get("clean") or p.get("text") or ""
    speech = p.get("speech_text") or ""
    pos = clean.find(speech) if speech else -1
    before = clean[:pos] if pos >= 0 else clean
    after = clean[pos + len(speech):] if pos >= 0 else ""
    kind = p["kind"]
    if kind == "system":
        return ("系统" if "系统" in names else None), "系统"

    # 引号内自我介绍：说话人自己报了名字，排在一切推断之前。
    # 与叙述锚点给出**另一个具体人名**时弃权——「X 说道：「我叫 Y」」可能是冒充
    # 或者抄错，硬选一个两边都可能是错的，交人工比猜一个强。
    if kind in ("dialogue", "mixed", "speech_cont"):
        nm = self_intro(speech)
        if nm:
            other = unique_narr_local9(before, after, names) if kind == "mixed" else None
            other = other or same_clause_v7(before, names)
            # 「木精灵德鲁伊说道：「我叫阿普顿.绿叶」」不是冲突：身份词只是描述，
            # 自报名才是这个人。只有另一个**具体人名**才算冲突（可能是冒充/抄错）。
            if other and other != nm and other not in _IDENT:
                return None, "自我介绍与叙述冲突"
            return nm, "自我介绍"

    nxt = ""
    if i + 1 < len(paras) and paras[i + 1].get("kind") == "narration":
        nxt = re.sub(r"\s+", " ", paras[i + 1].get("clean") or paras[i + 1].get("text")).strip()

    a = unique_narr_local9(before, after, names) if kind == "mixed" else None
    aw = None
    if not a and kind == "mixed":
        aw = unique_narr_wide(before, after, names)
    s = same_clause_v7(before, names)
    if aw and s and aw != s:
        aw = None
    if a and s and a != s:
        return None, "冲突弃权"
    if a:
        return a, "叙述唯一主语"
    if s:
        return s, "同句主语"
    if aw:
        return aw, "叙述唯一主语(宽)"
    q = pick_after(after, names)
    if q:
        return q, "同句后置"
    if kind != "inner":
        q = pick_next_line(nxt, names)
        if q:
            return q, "下一行纯引导"
    pure = not (before.strip() or after.strip())
    if kind != "inner":
        q = next_strict9(nxt, names, pure)
        if q:
            return q, "下一行严判"
    if len([n for n in names if n != "系统"]) == 1:
        return [n for n in names if n != "系统"][0], "本章唯一角色"
    return None, ""

