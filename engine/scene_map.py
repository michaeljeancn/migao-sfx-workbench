#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""场景状态机：地点 / 时间 / 情绪三类转场（唯一真源）。

旧实现只有 4 个硬编码锚点（卧室清晨 / 空旷别墅大厅 / 地下室石门 / 魔法实验室），
那是某一本书的场景。别的书直接 0 场景，于是环境铺底、转场、音乐起止全部没有
依据——11-14 用户实测「走出实验室」既不切场也不标转场，根因就在这里。

判据按用户 2026-11-10 的原话：
  转场 = 故事场景切换，含三类（不互斥、可同时发生）
    ① 地点转场（一地→另一地）
    ② 时间转场（时间跳跃）
    ③ 情绪转场（如悲→欢）
  转场发生时，环境/氛围/音乐三者皆可能随之改变。

设计原则：
  * 不认「书」，只认词类：场所名词（通用类别表）× 位移动词 × 时间词 × 情绪极性。
  * 静态描写提到场所**不切场**（「他想起实验室的样子」）——必须有位移动词。
  * 场景 = 两条边界之间的区间，因此每个场景都有 start 与 end，
    不再「一个场景从锚点一直延伸到下一个锚点」。
  * 边界太密时合并（相距 < MIN_GAP 行的同类边界只留一个），
    否则一句「走出门，穿过走廊，进了大厅」会切出三段 1 行的场景。
"""
import re

# ---------------------------------------------------------------------------
# 1. 场所类别 → 声景（通用类别，覆盖奇幻／现代／古风；不写死任何一本书）
#    每类给 3–4 个可叠加的具体声，数量足够撑起「场景搭建 ≥3 个叠加音效」。
# ---------------------------------------------------------------------------
PLACES = {
    "实验室": {
        "words": ["实验室", "试验台", "实验台", "器皿架"],
        "sounds": ["实验室低频嗡鸣", "玻璃器皿轻碰", "液体气泡翻滚", "远处仪器滴答"],
    },
    "室内": {
        "words": ["卧室", "卧房", "房间", "屋里", "屋内", "室内", "客厅", "书房",
                  "厨房", "餐厅", "起居室", "寝室", "客房", "办公室", "会议室"],
        "sounds": ["室内房间底噪", "木质结构轻响", "窗外远处人声", "布料与家具细响"],
    },
    "大厅": {
        "words": ["大厅", "正厅", "前厅", "殿堂", "议事厅", "宴会厅", "礼堂"],
        "sounds": ["大空间混响", "脚步回声", "远处门轴轻响", "空气流动低鸣"],
    },
    "走廊": {
        "words": ["走廊", "过道", "回廊", "甬道", "楼梯", "阶梯"],
        "sounds": ["长廊脚步回声", "远处门扇开合", "通风低鸣", "石壁轻微震颤"],
    },
    "地牢": {
        "words": ["地牢", "牢房", "囚室", "监牢", "刑房", "地下室", "地窖"],
        "sounds": ["地下空腔回响", "铁链轻碰", "凝结水滴落", "石壁渗水细响"],
    },
    "神殿": {
        "words": ["神殿", "教堂", "寺庙", "圣堂", "祭坛", "神龛", "修道院"],
        "sounds": ["高穹混响", "极静底噪", "远处钟声余韵", "烛火轻微爆响"],
    },
    "庭院": {
        "words": ["庭院", "院子", "花园", "后花园", "草坪", "回廊外"],
        "sounds": ["微风掠过枝叶", "远处鸟鸣", "细碎虫声", "远处人声低语"],
    },
    "街道": {
        "words": ["街道", "大街", "巷子", "小巷", "广场", "集市", "市集", "码头",
                  "港口", "城门", "城墙", "街区"],
        "sounds": ["人群远处嘈杂", "车轮碾过石面", "摊贩吆喝余音", "旗帜与布料拍动"],
    },
    "森林": {
        "words": ["森林", "树林", "林子", "密林", "丛林", "林地", "山谷", "原野",
                  "草原", "荒野", "雪原", "沙漠"],
        "sounds": ["林间风声", "枝叶摩擦", "远处鸟兽", "踩踏枯枝落叶"],
    },
    "洞穴": {
        "words": ["洞穴", "洞窟", "山洞", "岩洞", "溶洞", "矿洞", "隧道"],
        "sounds": ["洞穴空腔回响", "滴水回声", "低频地鸣", "碎石滑落"],
    },
    "水边": {
        "words": ["河边", "湖边", "海边", "湖畔", "河岸", "海岸", "沙滩", "渡口",
                  "桥上", "船头", "甲板"],
        "sounds": ["水声拍击", "水面细碎流动", "风声夹水汽", "远处水鸟"],
    },
    "营房": {
        "words": ["军营", "营地", "营帐", "校场", "兵营", "马厩"],
        "sounds": ["远处操练余音", "甲片摩擦", "篝火噼啪", "旗帜拍打"],
    },
    "酒馆": {
        "words": ["酒馆", "客栈", "旅店", "茶馆", "酒楼", "饭馆", "食堂"],
        "sounds": ["人声嘈杂", "杯盏碰撞", "桌椅拖动", "炉火轻响"],
    },
    "藏书": {
        "words": ["图书馆", "藏书室", "书库", "档案室", "藏书阁"],
        "sounds": ["极静室内底噪", "纸张翻动", "木架轻响", "远处脚步压低"],
    },
    "秘境": {
        "words": ["秘境", "幻境", "结界", "异空间", "传送门", "魔法门", "祭坛空间"],
        "sounds": ["低频能量嗡鸣", "空间扭曲气流", "细碎回响", "远处非自然震颤"],
    },
    "废墟": {
        "words": ["废墟", "遗迹", "残垣", "荒村", "战场", "尸场"],
        "sounds": ["穿堂风声", "远处塌落", "灰烬与碎石细响", "空旷回响"],
    },
}
# 离开某处时的过渡声景：不知道下一站在哪，但要给出「空场 + 脚步」的过渡感
EXIT_SOUNDS = ["空间过渡低频", "脚步回响", "远处环境底噪"]

_WORD2PLACE = {}
for _k, _v in PLACES.items():
    for _w in _v["words"]:
        _WORD2PLACE[_w] = _k
del _k, _v, _w

# ---------------------------------------------------------------------------
# 2. 位移动词：地点转场的必要条件
#    「从魔法门中走出了这间实验室」= 离开动词 + 场所 → 切场
#    「他想起实验室的样子」= 无位移动词 → 不切场
# ---------------------------------------------------------------------------
ENTER_RE = re.compile(
    r"(?:走|跑|冲|闯|踏|跨|迈|钻|潜|踱|挤|涌|退)(?:进|入|到|上|回)|"
    r"进(?:入|了|到)|来到|抵达|到达|返回|回到|重回|赶往|赶到|赶回|"
    r"(?:推开|拉开|撞开|踹开).{0,6}(?:门|闸|入口)|步入|进入|"
    r"往.{0,8}(?:走去|行去|赶去|过去)|朝.{0,8}(?:走去|行去|过去)"
)
LEAVE_RE = re.compile(
    r"走出|走离|离开|退出|退出了|出了|迈出|踏出|离去|告辞|转身.{0,4}(?:走|离)|"
    r"(?:穿|越|跨)过.{0,8}(?:门|通道|出口|入口)|撤离|逃离|逃出|溜出"
)
CROSS_RE = re.compile(r"穿过|越过|跨过|透过|翻过|绕过")

# ---------------------------------------------------------------------------
# 2·五、非叙事语境：说明性段落与回忆，不产生场景边界
#       「玩家每升 10 级就必须进入副本」不是人在移动；
#       「之前曾来到这栋别墅」是背景交代，不是此刻的转场。
#       闪回式转场留给模型复核（规则层不猜）。
# ---------------------------------------------------------------------------
NON_NARRATIVE_RE = re.compile(
    r"玩家|游戏里|系统|规则|设定|副本|等级上限|属性|技能栏|"
    r"之前|曾经|当年|从前|那时|早年|回忆|记得|据说|传说|"
    r"如果|假如|若是|万一|按道理|理论上"
)

# ---------------------------------------------------------------------------
# 3. 时间转场：时间跳跃句
#    裸时段词（清晨/正午/深夜/黄昏）在描写里到处都是（「清晨的阳光」），
#    不足以说明时间推进；必须带「到了/已是/又是一个」或「时分」才算。
# ---------------------------------------------------------------------------
TIME_RE = re.compile(
    r"翌日|次日|第二天|隔天|隔日|第三天|三天后|数日后|几日后|当日夜|当晚|"
    r"半月后|一个月后|一月后|数月后|半年后|一年后|数年|多年后|十年后|百年后|"
    r"与此同时|同一时刻|此时此刻|就在此时|而在.{0,6}此时|"
    r"入夜|夜幕降临|天色渐暗|天色微明|天亮了|黎明|破晓|拂晓|"
    r"(?:到了|已是|又是一个|直到).{0,6}(?:清晨|正午|深夜|半夜|黄昏|日落|午夜)|"
    r"(?:清晨|正午|深夜|黄昏|午夜)时分|"
    r"天亮以后|过了(?:一会儿|片刻|半晌|许久|好一阵)"
)

# ---------------------------------------------------------------------------
# 4. 情绪转场：极性反转（弱判据，规则层只给候选；语义由模型复核）
# ---------------------------------------------------------------------------
MOOD_POS = re.compile(
    r"笑出声|大笑|欢笑|欣喜|喜悦|欣慰|温暖|轻松|雀跃|开怀|满意|宽慰|安心|"
    r"希望|期待|兴奋|愉悦|幸福"
)
MOOD_NEG = re.compile(
    r"死寂|冰冷|寒意|恐惧|绝望|悲|痛苦|巨痛|愤怒|杀意|肃杀|恐惧|惊恐|"
    r"颤栗|战栗|阴冷|窒息|压迫|哀|哭|怒吼|暴怒|狂怒"
)

# 相邻边界的最小间隔：小于它就并成一次转场（「走出门，穿过走廊，进了大厅」）
MIN_GAP = 3
# 情绪反转的最小间隔，避免一句话里正负词交替就切一次
MOOD_GAP = 8

_CLAUSE = re.compile(r"[。！？；!?;，,]")


def _clauses(text):
    return [c for c in _CLAUSE.split(text or "") if c.strip()]


def place_in(text):
    """返回 (类别, 命中的词)。取最长匹配（"实验室" 优先于 "室内"），
    同类多词时取文本里最靠后的那个——「从魔法门中走出了这间实验室」应判实验室。"""
    best = None
    for w, kind in _WORD2PLACE.items():
        i = text.rfind(w)
        if i >= 0:
            cand = (i, len(w), kind, w)
            if best is None or cand[:2] > best[:2]:
                best = cand
    return (best[2], best[3]) if best else (None, None)


def _sounds_for(kind, leaving=False):
    if leaving or not kind:
        return list(EXIT_SOUNDS)
    return list(PLACES[kind]["sounds"])


def _polarity(text):
    pos = len(MOOD_POS.findall(text or ""))
    neg = len(MOOD_NEG.findall(text or ""))
    if pos == neg:
        return 0
    return 1 if pos > neg else -1


def _mood_word(text, sign):
    """取一个代表词，让判断层看到「凭什么判这是情绪反转」。"""
    pat = MOOD_POS if sign > 0 else MOOD_NEG
    m = pat.search(text or "")
    return m.group(0) if m else ""


def detect(paragraphs, config=None):
    """返回 (scenes, transitions)。

    scenes      = [{id, place, line, start, end, sounds, transition, tkind, why}]
    transitions = [{line, kind, place, why}]  三类都收，按行号排序

    config 可给 {"place_words": {词: 类别}, "scene_sounds": {行号: [声…]}} 做按书补充，
    但**不再接受整本书写死的锚点**。
    """
    cfg = config or {}
    extra_words = cfg.get("place_words") or {}
    for w, kind in extra_words.items():
        _WORD2PLACE.setdefault(w, kind)

    boundaries = []     # (line, kind, place, why)
    place_hint = {}     # 行号 → 该行提到的场所类别（用于补段声景）
    last_polarity, last_mood_line = 0, None

    for p in paragraphs:
        if not p.get("detectable"):
            continue
        ln = p["line"]
        t = (p.get("action_text") or "").strip()
        if not t:
            continue
        # 说明性/回忆性段落不产生边界（不是此刻的移动）
        if NON_NARRATIVE_RE.search(t):
            continue

        hit_place = None
        hit_enter = hit_leave = False
        # 记下**命中的那个词**：判断层要拿 why 去复核，只写「进入未指明场所」
        # 等于让它凭空猜（实测 4B 对这种候选全盖章「是」）。
        enter_word = leave_word = ""
        for cl in _clauses(t):
            kind, w = place_in(cl)
            if kind and hit_place is None:
                hit_place = kind
            if not enter_word:
                mw = ENTER_RE.search(cl)
                if mw:
                    hit_enter, enter_word = True, mw.group(0)
            if not leave_word:
                mw = LEAVE_RE.search(cl)
                if mw:
                    hit_leave, leave_word = True, mw.group(0)
        # 整行没命中场所词时，再试一次整行（分句可能把「走进」和「大厅」切开）
        if hit_place is None:
            kind, w = place_in(t)
            if kind:
                hit_place = kind
        if not enter_word:
            mw = ENTER_RE.search(t)
            if mw:
                hit_enter, enter_word = True, mw.group(0)
        if not leave_word:
            mw = LEAVE_RE.search(t)
            if mw:
                hit_leave, leave_word = True, mw.group(0)

        # 每行命中的场所都记下来：它是「这段戏发生在哪」的直接证据。
        # 章首段往往没有位移动词（「我在实验室里坐了一整夜」直接开始），
        # 靠这些提示就能补出场声景，不必非要一个进入动词。
        if hit_place:
            place_hint[ln] = hit_place

        if hit_leave and hit_place:
            boundaries.append((ln, "place", hit_place,
                               "离开「%s」（命中「%s」）" % (hit_place, leave_word or "离开")))
        elif hit_enter and hit_place:
            boundaries.append((ln, "place", hit_place,
                               "进入「%s」（命中「%s」）" % (hit_place, enter_word or "进入")))
        elif hit_enter and not hit_place:
            boundaries.append((ln, "place", None,
                               "有位移词「%s」，但没写出场所" % (enter_word or "?")))
        else:
            m = TIME_RE.search(t)
            if m:
                boundaries.append((ln, "time", hit_place, "时间跳跃「%s」" % m.group(0)))
            else:
                pol = _polarity(t)
                if (pol and last_polarity and pol != last_polarity
                        and (last_mood_line is None or ln - last_mood_line >= MOOD_GAP)):
                    _w = _mood_word(t, pol)
                    boundaries.append((ln, "mood", hit_place,
                                       "情绪反转（%s）" % (_w or "极性翻转")))
                    last_mood_line = ln
                if pol:
                    last_polarity = pol

    # 合并过密的边界：同类且相距 < MIN_GAP 只留第一个
    kept = []
    for b in boundaries:
        if kept and b[0] - kept[-1][0] < MIN_GAP and b[1] == kept[-1][1]:
            continue
        kept.append(b)

    if not paragraphs:
        return [], []

    first_ln = paragraphs[0]["line"]
    last_ln = paragraphs[-1]["line"]

    scenes = []
    if not kept or kept[0][0] > first_ln:
        # 章首到第一个边界之间也是一段场景；不足 MIN_GAP 行就并进下一段，
        # 否则「开场」会占掉一个场景搭建名额却只覆盖一两行（实测第一章 1 行）。
        if not kept or kept[0][0] - first_ln >= MIN_GAP:
            scenes.append({"id": "开场", "place": None, "line": first_ln,
                           "start": first_ln,
                           "end": (kept[0][0] - 1 if kept else last_ln),
                           "sounds": _sounds_for(None), "transition": False,
                           "tkind": None, "why": "章首"})
        elif kept:
            kept[0] = (first_ln,) + tuple(kept[0][1:])
    for i, (ln, kind, place, why) in enumerate(kept):
        nxt = kept[i + 1][0] - 1 if i + 1 < len(kept) else last_ln
        leaving = why.startswith("离开")
        scenes.append({
            "id": (place or ("情绪转折" if kind == "mood" else "过渡")),
            "place": place, "line": ln, "start": ln, "end": max(ln, nxt),
            "sounds": _sounds_for(place, leaving=leaving),
            "transition": True, "tkind": kind, "why": why,
        })

    # 段内没写进入动词时，用段内出现过的场所词补声景：
    # 第二章整章都在实验室，「开场」段不该给「空间过渡低频」这种过渡音。
    for s in scenes:
        if s.get("place"):
            continue
        inside = [h for ln, h in sorted(place_hint.items())
                  if s["start"] <= ln <= s["end"]]
        if inside:
            s["place"] = inside[0]
            s["id"] = inside[0]
            s["sounds"] = _sounds_for(inside[0], leaving=s["why"].startswith("离开"))

    # 段长与是否值得单独搭一组环境声：
    #   转场点照标（剧作上那确实是换场），但只覆盖 1–2 行的段不值得占一个搭建名额，
    #   它的行数并给前一段，只保留转场标记（build_ok=False）。
    for s in scenes:
        s["span"] = s["end"] - s["start"] + 1
        s["raw_span"] = s["span"]
        s["build_ok"] = s["span"] >= MIN_GAP
    for i, s in enumerate(scenes):
        if i > 0 and not s["raw_span"] >= MIN_GAP:
            scenes[i - 1]["end"] = max(scenes[i - 1]["end"], s["end"])
            scenes[i - 1]["span"] = scenes[i - 1]["end"] - scenes[i - 1]["start"] + 1

    # 同一行重复建场景（地点+情绪同点）只留信息量更大的地点
    dedup = []
    for s in scenes:
        if dedup and dedup[-1]["line"] == s["line"]:
            if s["tkind"] == "place":
                dedup[-1] = s
            continue
        dedup.append(s)
    return dedup, [{"line": s["line"], "kind": s["tkind"], "place": s["place"],
                    "why": s["why"]} for s in dedup if s["transition"]]


def scene_at(scenes, line):
    """某行属于哪个场景（末段兜底）。"""
    for s in scenes:
        if s["start"] <= line <= s["end"]:
            return s
    return scenes[-1] if scenes else None


def selftest():
    ok = fail = 0

    def case(name, text, want_kind):
        nonlocal ok, fail
        paras = [{"line": 1, "detectable": True, "action_text": text}]
        _, trs = detect(paras)
        got = trs[0]["kind"] if trs else None
        if got == want_kind:
            ok += 1
        else:
            fail += 1
            print("  ✗ %s\n      %s\n      期望 %s 实得 %s" % (name, text, want_kind, got))

    case("地点·走出实验室", "德亚躬身行了一礼，从魔法门中走出了这间实验室。", "place")
    case("地点·走进大殿", "他推开沉重的木门，走进了大殿。", "place")
    case("地点·回到房间", "她回到自己的房间，把门关上。", "place")
    case("时间·翌日", "翌日清晨，阳光落在窗台上。", "time")
    case("时间·三天后", "三天后，消息传到了王都。", "time")
    case("时间·与此同时", "与此同时，另一边的战场上。", "time")
    case("地点·静态提及不切场", "他想起实验室里那些瓶瓶罐罐。", None)
    case("地点·纯对白不切场", "“实验室里有什么？”他问道。", None)
    case("时间·普通叙述不切场", "他抬起手，看了看掌心的纹路。", None)

    # 场景必须有 end，且首尾覆盖全章
    paras = [{"line": 1, "detectable": True, "action_text": "他站在房里。"},
             {"line": 2, "detectable": True, "action_text": "他走出了房间。"},
             {"line": 3, "detectable": True, "action_text": "卡米尔在门前等着。"},
             {"line": 4, "detectable": True, "action_text": "“您要出门？”"}]
    sc, trs = detect(paras)
    if sc and sc[0]["start"] == 1 and sc[-1]["end"] == 4 and all(
            s["end"] >= s["start"] for s in sc):
        ok += 1
    else:
        fail += 1
        print("  ✗ 场景区间覆盖：%s" % sc)

    print("scene_map selftest: %d/%d" % (ok, ok + fail))
    return fail == 0


if __name__ == "__main__":
    import sys
    sys.exit(0 if selftest() else 1)
