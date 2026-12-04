#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""书级基调层（L0 全书基调 / L1 场景族重映射）。

解决的问题
----------
原有链路：`段落文本 → 27 个 role_word → ROLE_WORD_DEFAULT_BGM（一张跨书共用的固定表）`。
这张表对任何书都一样，所以「庄严」永远是「管风琴·神圣」、「恐惧」永远是
「电子·黑暗」。词表再细也改变不了这一点，因为输入里根本没有「这是哪本书」。
本模块在段落判断之前先注入书级基调，把同一个描述词重映射成该书专属的音乐语汇。

三层关系
--------
  L0 全书基调（本模块 / book_tone.json）：题材、风格标签、叙事口吻、编制总谱、禁用项
       —— 决定「这本书总体该是什么声音」，一本书只定一次。
  L1 场景族重映射（本模块）：27 个 role_word 归成 11 族，按书给出具体编配/织体/检索词
       —— 决定「同一场庄严，在这本书里该怎么写」。
  L2 段落微调（既有链路，不变）：0.6B 窄任务选词 / 规则层启发式 / 用户 Reaper 样音口味档
       —— 决定「这一段此刻是哪一种情绪」。

联网的准确定位
--------------
联网**只用于制作阶段预填**：读公开分类/简介/风格标签 → 生成草稿卡 → 人工确认 →
固化成本地 JSON。桌面应用运行时只读本地文件，不联网、
不抓网页、不上传书稿。理由：平台标签互相冲突（本书被四个站点标成三种主分类）、
百科页含剧透且随时会变、离线包不该有网络依赖。

纯标准库、零算力、不占显卡、不训练；card 为 None 时所有入口返回 None / 原值，
调用方据此回退到 v4 原逻辑，保证零回归。
"""
import argparse
import copy
import json
import os
import datafiles
import re
# 用户语言的枚举（章节基调 / 音乐风格 / 整体基调 / 大风格 / 停止点）只在
# tone_schema 里定义一份；本模块只负责「把用户选的词展开成可执行描述」。
# 两处各抄一份必然漂移：11-15 就出现过界面还挂着旧的 8 项、新定的 10 项对不上。
import tone_schema as TS

DEFAULT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "book_tone.json")

# 6 族时代 → 11 族时代的族名迁移。老卡（用户自建、或旧版起草卡）里写的是旧名，
# 拆分后新族名对不上就会查不到 cue、整段回落到 palette 兜底（全书一个味）。
# 载入时统一改名，用户不必重做基调卡。
_FAMILY_RENAME = {
    "压迫与恐惧": "压迫与紧张",
    "悲怆与收束": "悲怆",
    "空旷与未知": "空旷与空灵",
}


# ---------------------------------------------------------------------------
# 1. 载入 / 匹配
# ---------------------------------------------------------------------------
def load_tone(path=None):
    """读基调卡。文件不存在或非法时抛错由调用方处理，不静默降级。

    两种结构都吃：
      · 整份 `book_tone.json`（含 books）—— 正常形态；
      · 单张卡（含 families / match）—— 选择页起草出来的草稿就是这种，
        这里自动包一层 books，并继承默认文件里的通用层（场景修正 + 词→族映射），
        这样 `--tone tone_draft_某书.json` 可以直接试跑，不必先手工并库。
    """
    p = path or DEFAULT_PATH
    # 仓库里的 book_tone.json 只留通用规则（家族词表 / 场景修正），
    # 具体书的基调卡在本机 book_tone.local.json 里（不入库）。这里合并后
    # 行为与拆分前完全一致；别人 clone 公开仓库时拿到的是「没有这本书」。
    data = datafiles.load(p)
    if isinstance(data, dict) and "books" in data:
        return data
    if isinstance(data, dict) and "families" in data:
        key = (data.get("match") or ["未命名书"])[0]
        # 老卡族名迁移：6 族时代写的是「压迫与恐惧 / 悲怆与收束 / 空旷与未知」，
        # 不迁移就会新族查不到 cue，整段落到 palette 兜底（全书一个味）。
        fams = data.get("families") or {}
        for old, new in _FAMILY_RENAME.items():
            if old in fams and new not in fams:
                fams[new] = fams.pop(old)
        data["families"] = fams
        out = {"_schema_version": data.get("_schema_version", 1),
               "books": {key: data},
               "_single_card": True}
        if os.path.exists(DEFAULT_PATH) and os.path.abspath(p) != os.path.abspath(DEFAULT_PATH):
            with open(DEFAULT_PATH, encoding="utf-8") as f:
                base = json.load(f)
            for k in ("scene_modifiers", "family_words", "_field_glossary"):
                if k in base:
                    out[k] = base[k]
            # 老卡只写了 6 族：用默认书卡里的同名族 cue 补齐缺的那几族。
            # 优先借 match 有交集的书卡（同一本书口味才对），否则借第一本。
            dflt = base.get("books") or {}
            donor = None
            for pat in (data.get("match") or []):
                for _bk, _bc in dflt.items():
                    if pat in (_bc.get("match") or [_bk]):
                        donor = _bc
                        break
                if donor:
                    break
            if donor is None:
                donor = next(iter(dflt.values()), None)
            if donor:
                dfams = donor.get("families") or {}
                for fam in (out.get("family_words") or {}):
                    if fam not in fams and fam in dfams:
                        fams[fam] = copy.deepcopy(dfams[fam])
            # 卡内自带 family_words 时做合并而非整体覆盖，
            # 否则老卡只列了 6 族的词，新族的词就全丢了。
            own_fw = data.get("family_words")
            if isinstance(own_fw, dict) and own_fw:
                merged = dict(out.get("family_words") or {})
                merged.update(own_fw)
                out["family_words"] = merged
        return out
    raise ValueError("这不是基调卡：%s（需要整份 book_tone.json 或单张书卡）" % p)


def tone_for_book(tone, *paths):
    """按路径（改稿名优先）匹配书卡，返回 (书名, 卡)；未命中返回 (None, None)。"""
    books = tone.get("books", {})
    for p in paths:
        name = os.path.basename(p or "")
        for key, card in books.items():
            for pat in card.get("match", [key]):
                if pat and pat in name:
                    return key, card
    return None, None


def family_of(tone, word):
    """role_word → 场景族名；未收录返回空串。"""
    for fam, words in tone.get("family_words", {}).items():
        if word in words:
            return fam
    return ""


# ---------------------------------------------------------------------------
# 2. L1 重映射：段级配乐对象 → 书级音乐语汇
# ---------------------------------------------------------------------------
def retarget(seg, card, tone, text="", vary=0):
    """把一段配乐（0.6B 成品或规则层补位）重写成该书专属描述。

    返回 dict：{type, genre, cue, search, family, matched, inherited}
    inherited 保留原始 type/genre/role_word，便于追溯与统计，不写进文档。
    card 为 None 时返回 None。

    `text` 为段首正文，用于「降权」判定（见 _cue_for）：家族若配了 cue_when，
    **默认走降权版**，只有正文真的写到该场景（祭坛/圣殿/祈祷…）才回落到完整版。
    这样评审里一句「这个风格不太对」只是把权重压下去，不是把整族禁掉——
    后面真需要这种风格的章节仍然拿得到。
    """
    if card is None:
        return None
    # 容忍把 make_ctx() 的 (tone_dict, card) 整个传进来：这个函数的第三个参数
    # 是「含 family_words 的整份基调表」，但调用方很容易顺手传成 ctx
    # （参数顺序是 music_line(seg, card, tone)，一混就 AttributeError）。
    if isinstance(tone, (list, tuple)):
        tone = tone[0] if tone and isinstance(tone[0], dict) else {}
    elif not isinstance(tone, dict):
        tone = {}
    word = seg.get("role_word", "") or ""
    fam = family_of(tone, word)
    entry = card.get("families", {}).get(fam) if fam else None
    inherited = {"bgm_type": seg.get("bgm_type", ""),
                 "bgm_genre": seg.get("bgm_genre", ""),
                 "role_word": word}
    if not entry or not entry.get("cue"):
        # 无描述词 / 卡未填该族：先退「松弛与日常」——绝大多数无情绪段落是
        # 日常叙述，用该族的 cue 比把「全书总谱」塞进逐段建议更可读；
        # 总谱是配置说明，读起来不像音乐指令。日常族也没有才回落总谱。
        daily = (card.get("families") or {}).get("松弛与日常") or {}
        if daily.get("cue"):
            entry = _with_feel(daily, "松弛与日常")
            entry, alt_label = _pick_alt(entry, seg, card.get("alt_ratio", 0) or 0,
                                         force_idx=(vary - 1) if vary > 0 else None)
            cue, search, _s = _cue_for(entry, text, "松弛与日常")
            return {"type": entry.get("type", "") or inherited["bgm_type"],
                    "genre": entry.get("genre", "") or inherited["bgm_genre"],
                    "cue": cue, "search": search,
                    "family": "松弛与日常", "matched": True,
                    "inherited": inherited, "strong": False, "alt": alt_label}
        return {"type": inherited["bgm_type"], "genre": inherited["bgm_genre"],
                "cue": card.get("palette", {}).get("core", ""),
                "search": "", "family": fam or "未分族", "matched": False,
                "inherited": inherited}
    entry = _with_feel(entry, fam)
    entry, alt_label = _pick_alt(entry, seg, card.get("alt_ratio", 0) or 0,
                                 force_idx=(vary - 1) if vary > 0 else None)
    cue, search, strong = _cue_for(entry, text, fam)
    return {"type": entry.get("type", "") or inherited["bgm_type"],
            "genre": entry.get("genre", "") or inherited["bgm_genre"],
            "cue": cue, "search": search,
            "family": fam, "matched": True, "inherited": inherited,
            "strong": strong, "alt": alt_label}


def _with_feel(entry, fam):
    """给族条目补上 feel（这一族的音乐情绪标签词）。

    优先级：卡里显式写的 feel > _FAMILY_SPEC 的族 feel > 卡里原来的 cue。

    为什么要有这层兜底：老卡的 cue 是旧模板拼出来的配器串（「弦乐四重奏 +
    混合管弦 + …：持续低音托底」），用户 2026-11-15 明确说这些对他是废话。
    卡里没有 feel 时按族换成音乐情绪标签词，老卡不必重做也能出对文案；族名认不出
    （用户自建的族）时才退回原 cue——宁可保留他自己写的字，也不硬套一个语气。
    """
    if entry.get("feel"):
        return entry
    f = _FAMILY_FEEL.get(fam)
    if not f:
        return entry
    e = dict(entry)
    e["feel"] = f
    return e


def _pick_alt(entry, seg, ratio, force_idx=None):
    """按段起始行号确定性地抽「换口味」变体：没选中的风格偶尔出现，不是被禁掉。

    用行号做散列而不是随机数——同一份稿子重跑必须得到同一行文字，
    否则「改一次变一次」无法评审、也无法比对。

    force_idx 不为 None 时跳过概率、直接取第 idx 个变体：调用方在「同一族
    在本章已出现过」时用它强制错开，避免相邻同族段逐字重复。
    """
    alts = entry.get("alt") or []
    if not alts:
        return entry, ""
    try:
        n = int(seg.get("start") or 0)
    except (TypeError, ValueError):
        n = 0
    if force_idx is None:
        if not ratio:
            return entry, ""
        if ((n * 2654435761 + 7919) % 1000) / 1000.0 >= ratio:
            return entry, ""
        pick = n % len(alts)
    else:
        pick = force_idx % len(alts)
    alt = alts[pick]
    merged = {k: v for k, v in entry.items() if k != "alt"}
    # 只认显式的 feel：老卡的 alt.cue 同样是配器串，不能拿来当音乐情绪标签词用。
    if alt.get("feel"):
        merged["feel"] = alt["feel"]
    merged["cue"] = alt.get("cue", entry.get("cue", ""))
    merged["search"] = alt.get("search", entry.get("search", ""))
    merged["type"] = alt.get("type") or entry.get("type", "")
    merged.pop("cue_when", None)
    return merged, alt.get("label", "")


# 同族同章第 2 段起补的情绪层次标签（同族没有 alt 变体时尤其需要）。
# 以前这里写的是织体指令与文学性描写句，用户 2026-11-15 14:33 已否决；
# 现在只补一个层次标签（更压抑 / 渐紧 / 转沉 …），不换风格，只让同族相邻段落
# 的情绪力度有区分，且全部取自 MUSIC_MOOD_WORDS。
_VARY_PHRASES = [
    "",
    "更压抑",
    "渐紧",
    "转沉",
    "更空",
    "渐缓",
]


def _vary_phrase(vary):
    if vary <= 0:
        return ""
    return _VARY_PHRASES[vary % len(_VARY_PHRASES)]


# 配器 / 织体 / 声学技术词：这些是给编曲看的施工说明，不是给用户看的音乐情绪标签词。
# 老卡、旧 scene_modifiers / ENV_HINTS / cue_when 里还留着这类字；渲染层一律
# 不让它们进成品音乐行（用户 2026-11-15：配器、编曲、音色说明都是废话）。
# 只在本模块内定义，re 已在文件顶部 import，不引入新的 import 循环。
_ARRANGEMENT_PAT = re.compile(
    "织体|配器|编制|低频|高频|中频|泛音|和声|旋律|调性|调式|音高|音色"
    "|混响|残响|尾音|声场|延音|踏板|脉冲|铺底|托底|叠录|噪点|颗粒"
    "|反向|失真|音墙|节拍|拍子|节奏|速度|主导动机|对位|渐强|渐弱"
    "|加宽|放宽|收薄|声部|长音|拨奏|颤弓|滑音|不谐和|嗡鸣|吟哦|吟诵"
    "|底噪|厚度|质感|金属机械|管风琴|大提琴|钢琴|弦乐|铜管|木管|战鼓"
    "|竖琴|西塔琴|风笛|甘美兰|班卓|锡哨|手鼓|合唱|人声|独奏|合成器"
    "|采样|鼓机|定音鼓|萨克斯|木琴|吉他|口琴|拨弦|低音"
    "|国风古风|影视交响|古典管弦|蓝调爵士|流行嘻哈|世界民族|乡村民谣"
    "|摇滚朋克|金属与核|电子舞曲|氛围环境|阿卡贝拉|童风滑稽|游戏动漫"
    "|国风|交响|古典|爵士|流行|摇滚|金属|民谣|嘻哈|影视|乡村|电子|管弦|动漫"
)


def _is_arrangement(s):
    """这句话是不是配器/织体施工说明（而不是可直接对上音乐的情绪标签词）。"""
    return bool(s and _ARRANGEMENT_PAT.search(s))


# 音乐情绪标签词：全书音乐推荐行唯一允许的取值范围。用户 2026-11-15 14:33
# 否决了文学性描写句（比喻/叙事/身体反应/抽象意境），要求只写直接、可检索、
# 能据此对上音乐的情绪标签词；1–3 个词用「、」连接，禁止配器/风格名。
# 五组常量与数据层都只能从这里取词，这里是唯一词表真源。
MUSIC_MOOD_WORDS = frozenset({
    # 11 个场景族
    "肃穆", "庄严", "神圣", "崇敬", "诡秘", "阴森", "压抑", "苍凉", "神秘",
    "惶恐", "阴冷", "恐怖", "惊悚", "惊骇", "战栗",
    "紧绷", "窒息", "焦灼", "胁迫", "肃杀", "危急", "沉重",
    "诡谲", "邪异", "不安", "离奇",
    "悲怆", "哀恸", "凄婉", "沉痛", "绝望", "哀伤",
    "荒凉", "萧索", "空寂", "死寂", "苍茫", "寂寥",
    "温暖", "宁静", "闲适", "恬淡", "轻缓", "安稳",
    "轻快", "诙谐", "明快", "欢欣", "俏皮", "活泼",
    "空灵", "辽阔", "旷远", "澄澈", "超脱",
    "迷惘", "恍惚", "游离", "失神", "飘忽", "茫然",
    "激昂", "亢奋", "紧迫", "壮烈", "凌厉", "昂扬",
    # 环境/场景气质
    "萧瑟", "幽深", "幽闭", "清冷", "喧嚣", "冷硬", "潮湿", "空旷",
    "沉静", "开阔", "晦暗",
    # 同族层次
    "更压抑", "渐紧", "转沉", "更空", "渐缓", "更冷",
    # 中性兜底
    "平静", "含蓄", "中性", "内敛",
})

# 文学性描写/比喻/叙事/身体反应的禁用词。旧卡 feel、旧 scene_modifiers /
# ENV_HINTS 里还留着这类字，三道出口一律挡住、回退到标签词。
# ---- 标签词上限（用户 12-04 定） --------------------------------------
# 音乐行最多 3 个标签词：第 1 个可以是主要配器或主风格，第 2、3 个必须是
# 情绪或氛围词。词一多就搜不到素材，推荐的初衷就没了（旧口径把 cue + 场景
# 修饰 + 层次递进串在一起，907 条里有 899 条是 5–6 个词）。
MUSIC_TAG_MAX = 3

# 主要配器白名单：只收能直接当检索词的具体乐器／编组。
MUSIC_INSTRUMENTS = frozenset({
    "钢琴", "吉他", "民谣吉他", "电吉他", "贝斯", "萨克斯风", "萨克斯",
    "琵琶", "二胡", "古筝", "古琴", "竹笛", "箫", "唢呐", "扬琴",
    "小提琴", "中提琴", "大提琴", "低音提琴", "竖琴", "管风琴", "手风琴",
    "长笛", "单簧管", "双簧管", "口琴", "手鼓", "战鼓", "定音鼓", "木琴",
    "马林巴", "弦乐", "弦乐四重奏", "合唱", "合成器", "电子合成器",
    "管乐", "独奏大提琴",
})

# 主风格闭集：一件乐器覆盖不了整段气质时（如史诗场面、摇滚段落），允许
# 模型给一个主风格当首位检索词。第 2、3 位仍只收情绪/氛围词。
MUSIC_STYLES = frozenset({
    "摇滚", "交响乐", "交响金属", "爵士", "流行", "民谣", "国风", "金属",
    "管弦乐", "古典", "蓝调", "乡村", "电子", "史诗", "环境音景",
})
MUSIC_PRIMARY = MUSIC_INSTRUMENTS | MUSIC_STYLES

# 同族层次词：同一情绪的程度递进（「更空」「渐紧」）。当检索词搜不出东西，
# 也不该占掉三个名额之一。
_TIER_WORDS = frozenset({"更压抑", "渐紧", "转沉", "更空", "渐缓", "更冷"})


def cap_tags(cue, seg=None, extra=()):
    """把一段音乐描述收成「最多 3 个标签词」，首词可以是主要配器或主风格。

    用户口径（12-04）：最多 3 个；第 1 个可以是主要配器（钢琴、吉他、萨克斯风、
    琵琶、二胡…）或主风格（摇滚、交响乐、爵士、国风…），第 2、3 个必须是情绪
    或氛围词。关键词一多，搜出来的素材就对不上号，推荐等于没有。
    只保留白名单里的词：情绪/氛围取 MUSIC_MOOD_WORDS，首位取 MUSIC_PRIMARY；
    其余（织体、声学、文学性描写、层次词）一律丢掉，宁可只剩两个词。
    """
    toks = []
    for src in (cue,) + tuple(extra):
        for t in re.split("[、,，;；／/\\s]+", str(src or "")):
            t = t.strip("。.（）()·「」")
            if t:
                toks.append(t)
    if not toks:
        return ""
    # 模型给的 bgm_type 是「主乐器/主风格」的第一来源，优先于 cue 里的
    # bgm_genre（无基调路径把 genre 放在 cue 里，否则「古典、钢琴」会丢钢琴）。
    instr = ""
    bt = str((seg or {}).get("bgm_type") or "").strip()
    if bt in MUSIC_PRIMARY:
        instr = bt
    if not instr:
        for t in toks:
            if t in MUSIC_PRIMARY:
                instr = t
                break
    moods = []
    for t in toks:
        if t in _TIER_WORDS or t not in MUSIC_MOOD_WORDS:
            continue
        if t not in moods:
            moods.append(t)
    tags = (([instr] if instr else []) + moods)[:MUSIC_TAG_MAX]
    if not tags:
        # 一个受控词都没有：先把文学性描写剔掉，剩下的前几个词只是兜底；
        # 全是描写就退到中性词——宁可少说，也不能把一整句比喻当检索词。
        tags = [t for t in toks if not _is_literary(t)][:MUSIC_TAG_MAX]
    if not tags:
        tags = ["中性"]
    return "、".join(tags)


def music_tags(line):
    """从「（音乐起）：A、B、C（作用域）｜…」里取出标签词列表，供校验用。"""
    body = str(line or "")
    body = re.sub(r"^（音乐起）：", "", body)
    body = re.sub(r"｜.*$", "", body)
    body = re.sub(r"（[^）]*）", "", body)
    return [t for t in re.split("[、,，;；\\s]+", body.strip("。 ")) if t]

_LITERARY_PAT = re.compile(
    "像|仿佛|似的|宛如|恍若|不对劲|一凉|喘|压过来|缩|说不出话|说不出|心里|心头"
    "|心口|脸上|脚下|脚底|整个人|一直|不肯|没人|没有|不敢|隔着|坠|往下坠|空气"
    "|哪里|什么|慢慢|缓缓|静静|轻轻|悄悄|反而|明明|其实|可就是|先于|一寸"
    "|散得远|贴着|绕|断断续续|没人说出口|不由得|禁不住|忍不住|透不过气"
    "|睁不开眼|闹哄哄|清清楚楚|沉甸甸|空荡荡|莫名|不知|发白|多余|显得"
)


def _is_literary(s):
    """这句话是不是文学性描写（而不是可直接对上音乐的情绪标签词）。

    两道判据：命中禁用词表 → 文学；或拆开后不是「1–3 个受控标签词用「、」连接」
    （夹带了 MUSIC_MOOD_WORDS 之外的字，或配器串/风格名/自造词）→ 同样按
    非标签处理、回退。后者不依赖禁用词表列全，是「只输出标签词」的硬保证。
    """
    if not s:
        return False
    if _LITERARY_PAT.search(s):
        return True
    for tok in re.split("[、,，;； ]+", s):
        if tok and tok not in MUSIC_MOOD_WORDS:
            return True
    return False


# feel 缺失时的中性音乐情绪标签词：按族条目的 type/genre 确定性挑一个，
# 绝不把老卡里存着的配器 cue 裸输出成推荐。
_NEUTRAL_FEELS = (
    "平静",
    "含蓄",
    "中性",
    "内敛",
)


def _neutral_feel(entry):
    seed = "%s|%s" % (entry.get("type", ""), entry.get("genre", ""))
    return _NEUTRAL_FEELS[sum(seed.encode("utf-8")) % len(_NEUTRAL_FEELS)]


def _cue_for(entry, text, fam=None):
    """这一族要说的情绪标签词：降权版（默认）/ 完整版（正文命中 cue_when 的场景词）。

    硬约束：返回值永远是可直接对上音乐的情绪标签词，不是文学句、不是配器串。
    数据层并行改标签词期间，旧卡残留的文学 feel / 配器 cue 一律被过滤回退：
    _safe() 同时挡 _is_arrangement 与 _is_literary；都不行时用该族 _FAMILY_FEEL
    标签（正常链路，retarget 传入 fam）或 _neutral_feel()（最坏兜底）接住。
    cue_when 形如 {"祭坛|圣殿|祈祷": {"feel": "…", "search": "…"}} 或直接给字符串，
    键按正则用 re.search 匹配段首正文；dict/字符串分支同样走 _safe()。
    返回 (情绪标签词, search, 是否用了完整版)。
    """
    def _safe(s):
        return bool(s) and not _is_arrangement(s) and not _is_literary(s)

    def _fallback():
        return _FAMILY_FEEL.get(fam or "") or _neutral_feel(entry)

    # 主句：feel 优先；cue 仅当它自己是标签词时才顶上；否则族/中性标签兜底。
    cue = ""
    for cand in (entry.get("feel"), entry.get("cue", "")):
        if _safe(cand):
            cue = cand
            break
    if not _safe(cue):
        cue = _fallback()
    search = entry.get("search", "")
    when = entry.get("cue_when") or {}
    if not when or not text:
        return cue, search, False
    for pat, alt in when.items():
        if pat.startswith("_"):
            continue
        if not re.search(pat, text):
            continue
        if isinstance(alt, dict):
            # 命中分支同样不许裸输出文学/配器：找不到标签词就回落到本族主句。
            out = ""
            for cand in (alt.get("feel"), alt.get("cue", "")):
                if _safe(cand):
                    out = cand
                    break
            return (out or cue, alt.get("search", search) or search, True)
        return (alt if _safe(alt) else cue), search, True
    return cue, search, False


def segment_text(chapter, seg, window=12):
    """取配乐段**起始处**的正文（clean，已剥对白），供声学空间修正使用。

    只看开头 window 行：音乐起决定空间感；若用整段上百行正文，几乎必然
    撞到「房间/夜」这类泛词，修正就退化成每段都一样的噪声。
    """
    s = int(seg.get("start", 0))
    e = min(int(seg.get("end", 0)), s + window)
    return "".join(p.get("clean", "") for p in chapter.get("paragraphs", [])
                   if s <= p["line"] <= e)


def modifier_for(tone, text, limit=1, cue=""):
    """按正文命中场景词，返回最多 limit 条音乐情绪标签词。

    旧 scene_modifiers 里还留着「石质长混响」「节奏顶得更紧」「拉长尾音」
    这类配器/织体/声学施工说明——用户 2026-11-15 明确不要。命中也过滤掉，
    不让音乐行后面突然冒出「低频收薄」之类的话；只留音乐情绪标签词。
    短语若已在主句 cue 里出现（词级重合）就跳过，避免同一标签重复，也避免
    各族 modifier 一字不差。
    """
    if not text:
        return ""
    hits = []
    cue_words = set(t for t in re.split("[、,，;；]", cue) if t) if cue else set()
    for pat, phrase in tone.get("scene_modifiers", {}).items():
        if pat.startswith("_"):
            continue
        if re.search(pat, text) and not _is_arrangement(phrase) and not _is_literary(phrase):
            core = phrase.lstrip("；;")
            if core and any(tok in cue_words for tok in core.split("、") if tok):
                continue
            hits.append(phrase)
        if len(hits) >= limit:
            break
    return "".join(hits)


# 段级环境标签 → 一句织体/空间提示。配乐段会带上它所属段落的环境标签
# （风声 / 雨声 / 海浪 / 城市 …），相邻同族段落若处在不同环境，补这句就能读起来不一样，
# 缓解「一本书只有几种音乐描述、相邻逐字重复」的问题。只在确实有可识别环境时给，
# 不强行给，避免没有信息时反而注入噪声。
ENV_HINTS = {
    "风声": "萧瑟", "狂风": "喧嚣", "微风": "沉静",
    "雨声": "阴冷", "雨": "潮湿", "雷": "压抑",
    "海浪": "辽阔", "海": "开阔", "浪": "苍茫",
    "城市": "喧嚣", "街": "喧嚣", "火": "焦灼",
    "火焰": "焦灼", "脚步": "沉静", "石板": "清冷",
    "森林": "幽深", "树林": "潮湿", "鸟": "沉静",
    "雪": "清冷", "马蹄": "苍茫", "洞穴": "幽闭",
    "水": "沉静", "溪": "清冷", "虫鸣": "沉静", "机甲": "冷硬",
}


def env_hint(seg):
    envs = seg.get("envs") or []
    if not envs:
        return ""
    for e in envs:
        if e in ENV_HINTS:
            v = ENV_HINTS[e]
            # 旧值里残留的文学句/配器串一律不进成品音乐行。
            if _is_literary(v) or _is_arrangement(v):
                return ""
            return v
    return ""


# ---------------------------------------------------------------------------
# 正文音乐判定（确定性、零模型）：环境 / 情绪 / 氛围 三层
# ---------------------------------------------------------------------------
# 为什么需要它：音乐风格（genre/role_word）由模型或规则默认给出，实测都不可靠——
# 0.6B 会把「惊慌失措」标成「开心」、把不同场景一律标「空旷」甚至空值；规则匹配
# 不到关键词时又全部落到默认「空旷」。于是相邻段同款、且与正文脱节。
#
# 三种作用域是产品既有定义（建议文档配乐表头，2026-11-15 定），不是这里新造的：
#   环境 = 有源可听：现场演奏 / 音响播放 / 吟唱，**不反映情绪**；
#   氛围 = 场景总体感觉：热闹、宁静、压抑、庄严……也包括阳光、花香这类场景要素；
#   情绪 = 替角色说内心：开心、悲伤、紧张……
#
# 优先级 **环境 > 情绪 > 氛围**（用户 2026-11-16 明确）：
#   ① 正文写了「乐队吹奏着舒心的曲调」，这段音乐就是场景里发出来的。角色此刻
#      害怕还是高兴都不改变这一点——环境盖过情绪；
#   ② 有明确情绪词就听情绪的（情绪最常见，也最能说明这段替谁说话）；
#   ③ 两头都没有时，氛围必须接住。「清晨的阳光」「花香」本身就是氛围提示，
#      以前这里直接返回 None，让上游的「恐惧」原样过审——开场配成惶恐阴冷，
#      用户实测就是这个原因（11-16）。
# 三层全不命中才返回 None（例如整段都是对白与系统面板），交给调用方兜底。

# ① 环境音乐源：声源 + 发声行为双条件。只看「吟唱」不够——第十五章
#    「他神色肃穆，吟唱道：夜晚的主宰……」是施法咒语；第五十五章「拿出一把竖琴，
#    夸张的吟唱道」才是真音乐，差别就在有没有乐器。只看「乐队」也不够（可能只是
#    介绍职业）。两个在同一句附近才算数。
_ENV_MUSIC_SRC = (
    r"乐队|乐师|琴师|歌女|歌手|吟游诗人|唱诗班|圣歌队|合唱团|留声机|收音机"
    r"|唱片|唱机|八音盒|管风琴|竖琴|竖笛|长笛|小提琴|大提琴|钢琴|手风琴"
    r"|号角|军号|战鼓|手鼓|琵琶|古琴|二胡|笛子|唢呐")
_ENV_MUSIC_ACT = (
    r"演奏|弹奏|吹奏|拨奏|拉奏|抚琴|击鼓|敲鼓|播放|放起|开着|唱起|歌唱|唱歌"
    r"|吟唱|哼唱|哼着|吟诵|奏响|齐奏|合奏|独奏|乐声|歌声|琴声|笛声|鼓声"
    r"|曲调|小调|曲子|歌谣|圣歌|颂歌|号子")
# 「死亡、战争、杀戮成为了这个世界的主旋律」是比喻（全书 4 处），必须先剥掉，
# 否则「主旋律」里的「旋律」会和邻句的「乐队」凑成假环境音乐。
_ENV_MUSIC_METAPHOR = re.compile(
    r"[^。！？；\n]{0,14}(?:成为|化作|化为|成了|是|变成)[^。！？；\n]{0,10}主旋律")

# 环境音乐落哪一族：看**场景**，不看角色心情（环境不反映情绪）。
# 酒馆里的琴是热闹、教堂里的圣歌是神圣、行军号角是紧张。判不出场景返回空串，
# 此时只把作用域改成「环境」，味道沿用上游——宁可保留，也不凭空给一个。
_ENV_MUSIC_FAMILY = [
    (r"酒馆|客栈|宴|舞会|庆典|市集|集市|街|人群|欢呼|笑声|花园|茶会|聚会", "开心"),
    (r"教堂|神殿|圣殿|祭坛|唱诗|圣歌|弥撒|婚礼|祈祷", "神圣"),
    (r"战场|行军|营地|号角|战鼓|冲锋|厮杀|决斗|军阵", "紧张"),
    (r"宫廷|王宫|大殿|贵族|仪仗|加冕|朝会", "庄严"),
    (r"荒野|旷野|山谷|海边|雪原|天空|林间|湖畔|旅途", "空旷"),
    (r"欢|笑|轻快|民谣|小调|舞曲", "开心"),
]

# 环境乐的**编制**：正文明确写出乐器/编制时，这一段的「类型」由正文定，
# 查表与口味档都不许改（2026-11-16 用户：「如果有明确的说明，当然不应该覆盖，
# 但如果只是说奏乐，那就无所谓了」）。只说「奏乐/演奏/弹着曲调」不算——没有编制，
# 交给口味档按族特化，这时覆盖是合理的，因为正文没给约束。
# 顺序=优先级：长词在前，避免「弦乐」吃掉「弦乐四重奏」、单字「箫」吃掉「排箫」。
_ENV_INSTRUMENT = [
    (r"大提琴独奏|独奏大提琴", "独奏大提琴"),
    (r"弦乐四重奏|四重奏", "弦乐四重奏"),
    (r"管风琴|教堂风琴", "管风琴"),
    (r"唱诗班|合唱|圣咏|众赞|齐唱", "合唱"),
    (r"钢琴|羽管键琴|古钢琴", "钢琴"),
    (r"竖琴|小提琴|中提琴|大提琴|低音提琴|二胡|古筝|古琴|琵琶|弦乐|提琴", "弦乐"),
    (r"战鼓|军鼓|定音鼓|鼓号|擂鼓|鼓声", "战鼓"),
    (r"吉他|鲁特琴|琉特琴|曼陀林", "民谣吉他"),
    (r"合成器|电子乐", "电子"),
    (r"吹奏|吹打|铜管|管乐|号手|吹响|吹起|小号|长号|圆号|大号|长笛|短笛|竖笛|笛子|笛声|横笛|排箫|风笛|唢呐|笙|箫声", "管乐"),
]


def scan_env_instrument(text):
    """正文有没有明确写出这段环境乐的编制：返回类型词，没写返回空串。

    只在**已判定为环境乐**的段上调用（「有人在奏乐」是前提，见 scan_scene_music），
    所以单命乐器词即可，不再要求与发声行为同句：文本已过了 _env_music_seg 的双条件。
    只说「奏着舒缓的曲调」「有演奏声」而没写乐器时返回空串——正文没给编制约束，
    这时让口味档/族表去特化才是对的（用户 11-16：「只是说奏乐，那就无所谓了」）。
    """
    t = text or ""
    if not t.strip():
        return ""
    for pat, typ in _ENV_INSTRUMENT:
        if re.search(pat, t):
            return typ
    return ""

# ② 情绪：替角色说内心。命中越靠前越优先（恐惧/紧张先于松弛，避免把紧张场面
#    判成开心）。这里**只收情绪**——庄严/诡谲/荒凉/宁静是场景给人的总体感觉，
#    属于氛围，交给第三层，别再混在情绪表里抢先。
_PROSE_EMOTION = [
    (r"惊慌|慌乱|惊恐|恐惧|害怕|心惊|心慌|胆寒|战栗|颤抖|冷汗|毛骨悚然|不寒而栗"
     r"|骇然|恐怖|惊悚|惊骇|胆怯|心惊肉跳|魂飞魄散|腿软|头皮发麻", "恐惧"),
    (r"紧张|凝重|紧绷|对峙|一触即发|剑拔弩张|杀意|杀机|逼视|戒备"
     r"|危险|凶险|肃杀|心悬|咬牙切齿|咬牙|发颤|发抖|哆嗦|颤声|攥紧|握紧"
     r"|心跳如鼓|屏住呼吸", "紧张"),
    (r"愤怒|暴怒|咆哮|盛怒|怒不可遏|狂怒|怒火|杀红|勃然大怒|脸色铁青", "愤怒"),
    (r"悲伤|悲痛|哭泣|泪水|哀伤|绝望|心碎|哽咽|落泪|凄然|怆然|哀恸"
     r"|痛不欲生|肝肠寸断", "悲伤"),
    (r"迷茫|恍惚|失神|呆滞|发呆|呆呆|困惑|错愕|怔住|茫然|不知所措|愣住"
     r"|一头雾水|莫名其妙", "迷茫"),
    (r"欢喜|喜悦|愉快|轻松|欢声|雀跃|舒心|开怀|欢天喜地|笑出声|大笑", "开心"),
]

# ③ 氛围：场景总体感觉，这是「没有明确情绪时必须接住」的那一层，所以词表按
#    **场景要素**收（光、气味、天气、空间、场所），不能只收情绪状貌词。用户
#    11-16：「阳光花香本质上就是氛围提示词」。同段多个要素按此表顺序取最靠前的
#    一个——具体场所（市集/神殿）比笼统状态（安静）更说明问题。
#    右列必须能在 family_words 里找到族，否则等于没判（retarget 会退「松弛与日常」）。
_PROSE_AMBIENCE = [
    (r"市集|集市|街市|叫卖|吆喝|人声鼎沸|喧闹|嘈杂|围观|酒馆|客栈|宴席|觥筹"
     r"|舞会|庆典|欢庆|篝火|赶集|人群|熙攘", "热闹"),
    (r"阳光|日光|晨光|朝阳|暖阳|晴空|明媚|夕阳|暮色|花香|芬芳|清香|微风|春风"
     r"|鸟鸣|露珠|花园|庭院|炉火|壁炉|茶香|饭香|面包|被褥|软枕", "温馨"),
    (r"静谧|安静|悄然|无声|万籁俱寂|安详|平和|沉睡|熟睡|鼾声", "宁静"),
    (r"荒原|荒野|旷野|雪原|高天|云海|天际|无边无际|空荡|空旷|回音|寂寥"
     r"|寥廓|辽阔|渺小|苍茫|山谷|海面|平原", "空旷"),
    (r"废墟|断壁|残垣|焦土|枯枝|白骨|尸骸|荒芜|寸草不生|死城|腐坏|朽烂", "荒凉"),
    (r"神殿|圣殿|祭坛|教堂|经卷|香火|圣像|祈祷|诵经|钟声|庄严|肃穆|隆重", "神圣"),
    (r"浓雾|迷雾|雾气|暗巷|幽深|月下|月光|尘封|蛛网|霉味|潮气|古旧|废弃"
     r"|阴森|诡秘|诡异|邪异|阴冷", "诡谲"),
    (r"压抑|窒息|沉闷|逼仄|铁窗|牢房|地牢|喘不过气", "压抑"),
]

ROLE_OF_WORD = {}
for _pat, _w in _PROSE_EMOTION:
    ROLE_OF_WORD.setdefault(_w, "情绪")
for _pat, _w in _PROSE_AMBIENCE:
    ROLE_OF_WORD.setdefault(_w, "氛围")


def _env_music_seg(text):
    """这段正文有没有写「场景里正在放音乐」；返回命中片段，没有返回空串。

    双条件：声源与发声行为相距 60 字内同时出现。判前先剥掉「成为…主旋律」
    这类比喻（全书 4 处，都是修辞，不是有人在奏乐）。
    """
    t = _ENV_MUSIC_METAPHOR.sub("", text or "")
    if not t:
        return ""
    for m in re.finditer(_ENV_MUSIC_SRC, t):
        seg = t[max(0, m.start() - 24): m.end() + 48]
        if re.search(_ENV_MUSIC_ACT, seg):
            return seg
    return ""


def scan_scene_music(text):
    """按正文判这段该是什么音乐：返回 (role_word, role) 或 None。

    role ∈ {"环境","情绪","氛围"}，优先级 环境 > 情绪 > 氛围（见本节顶部）。
    环境判不出场景族时返回 ("", "环境")——作用域成立、味道交给上游。
    三层全不命中返回 None：调用方自己兜底（首条用本章基调，其余保留原判）。
    """
    t = text or ""
    if not t.strip():
        return None
    seg = _env_music_seg(t)
    if seg:
        for pat, word in _ENV_MUSIC_FAMILY:
            if re.search(pat, seg):
                return word, "环境"
        # 音乐源附近没写场所时再看整段：一句「唯有乐队的演奏还在进行」
        # 单看不出口味，但它所在的场景（「王宫花园」）说得清。
        for pat, word in _ENV_MUSIC_FAMILY:
            if re.search(pat, t):
                return word, "环境"
        return "", "环境"
    for pat, word in _PROSE_EMOTION:
        if re.search(pat, t):
            return word, "情绪"
    for pat, word in _PROSE_AMBIENCE:
        if re.search(pat, t):
            return word, "氛围"
    return None


def scan_emotion(text):
    """兼容入口：语义已扩成三层，见 scan_scene_music。

    precision 的切段逻辑只取 [0] 当切点依据（情绪/氛围/环境的变化都该是换乐点），
    返回结构不变，所以保留这个老名字，免得调用点各改一遍。
    """
    return scan_scene_music(text)


# 认不出族时的记录（进程内），只为调试/统计；**绝不写进成品**（见 music_line）。
_UNMATCHED = []


def effective_seg(seg, text="", first=False, mood_feel=""):
    """这段配乐最终该用哪个作用域与描述词。单一口径，渲染与族序预取都调它。

    ① 正文三层判定命中就用正文的（环境 > 情绪 > 氛围）。环境音乐连作用域一起
       改成「环境」——它是场景里放出来的声音，不反映角色心情。
    ② 三层全不命中且是本章第一条时，用本章主基调定调。走到这里说明连场景要素
       都没写（整段对白/系统面板），此时按本章定调比沿用上游可靠：分析阶段按
       「片」判主导情绪，一段上百行的戏只要中段出现一句「战栗」，整段就判成
       恐惧（11-16 用户实测：开场阳光花香，配乐却是惶恐阴冷）。
    都不命中时原样返回（不猜）。
    """
    hit = scan_scene_music(text)
    if hit:
        word, role = hit
        cur_w = (seg.get("role_word") or "").strip()
        cur_r = (seg.get("role") or "").strip()
        if (word and cur_w != word) or cur_r != role:
            seg = dict(seg)
            if word:
                seg["role_word"] = word
            seg["role"] = role
    elif first and mood_feel:
        _words = [w.strip() for w in re.split("[、,，]", mood_feel) if w.strip()]
        _cur = (seg.get("role_word") or "").strip()
        if _words and _cur not in _words:
            seg = dict(seg)
            seg["role_word"] = _words[0]
            seg["role"] = "氛围"
    return seg


def music_line(seg, card, tone, first=False, text="", vary=0, mood_note="",
               mood_feel=""):
    """生成「（音乐起）」主体文本；card 为 None 时返回 None（调用方走原逻辑）。

    输出格式（用户 2026-11-15 定）：
        （音乐起）：<这段是什么音乐情绪>，<场景气质标签>（作用域·描述词）｜找素材：<检索词>
    只保留三样对用户有用的东西：这段是什么音乐情绪、它是什么性质、去哪儿找。
    首位可写主乐器或主风格（用户 12-04 放宽）；编曲/本书基调一律不写——那些
    是给编曲的施工说明，不是推荐。

    first 参数保留只为兼容调用方口径（本章第一条），不再额外附全书总谱与
    禁用清单：把「本书风格：…；基调：…；少用：…」塞进某一行的音乐指令里，
    等于在推荐里自述来历，用户读到的仍是重复他自己选过的东西。
    """
    # first 现在有两个用处：标本章暗流（见 scope）、首条按主基调定调（见 effective_seg）。
    seg = effective_seg(seg, text, first, mood_feel)
    r = retarget(seg, card, tone, text=text, vary=vary)
    if r is None:
        return None
    role = seg.get("role", "") or ""
    word = seg.get("role_word", "") or ""
    scope = "·".join(x for x in (role, word) if x)
    # 本章「主+次」里的次项（暗流）：判断层一直拿它做取舍，成品里却只剩主基调的
    # 描述词——翻到「轻松为主、底下发凉」那一章，后期只看得到轻快，会把暗流段落
    # 配成纯轻松。整章同一条暗流，条条重复就是噪音，所以只标每章第一条。
    if first and mood_note:
        # 描述词恰好就是次基调时不再标（「氛围·诡谲；暗流：诡谲」读起来像事故）。
        _extra = [w for w in mood_note.split("、") if w and w not in scope]
        if _extra:
            scope = ((scope + "；暗流：" + "、".join(_extra)) if scope
                     else ("暗流：" + "、".join(_extra)))
    # 同一族在全本会出现很多次：按该段实际场景追加声学空间修正，
    # 并补一句段级环境（风/雨/海/城…）织体，避免「一本书只有 6 种音乐描述」、
    # 相邻同族段落逐字重复这种新的通用化。
    modifier = modifier_for(tone, text, limit=2, cue=r["cue"]) if r["matched"] else ""
    envmod = env_hint(seg)
    if envmod and envmod not in modifier:
        modifier = (modifier + "；" + envmod) if modifier else ("；" + envmod)
    # 同族第 2 段起补一句织体差异。
    # 原来只在「该族没有 alt」时才补；但有 alt 的族换的只是编配，中间那句
    # 「上行线条与推进节奏…但整体压暗…」照样一字不差，同一族出现几十次时
    # 读起来仍然是同一条（11-14 实测：同一句 84 次）。序号按段起始行号取，
    # 与 alt 的轮换（按出现次数）错开，两者组合出来的形态更多，且仍然确定：
    # 同一份稿重跑得到同一行字。
    if vary > 0:
        try:
            _seed = int(seg.get("start") or 0)
        except (TypeError, ValueError):
            _seed = 0
        vp = _vary_phrase(1 + (_seed // 7) % (len(_VARY_PHRASES) - 1))
        if vp and vp not in modifier:
            modifier = (modifier + "；" + vp) if modifier else ("；" + vp)
    # 标签词收到最多 3 个：cue 里的情绪词优先，scene 修饰与层次词只用来补位，
    # 且只补受控词。多出来的织体说明宁可丢掉，也不能撑成 6 个词（12-04）。
    _tags = cap_tags(r["cue"], seg, extra=(modifier, envmod))
    parts = ["（音乐起）：" + (_tags or r["cue"])]
    # 作用域（角色·描述词）要留：它回答「这段是什么性质」，不是风格说明。
    if scope:
        parts.append("（" + scope + "）")
    # 〔换口味：风格名〕〔本书风格/基调/少用〕〔基调兜底〕三块全部删掉：
    #   前两块是把用户自己选的风格再念一遍（用户 2026-11-15：这是废话，
    #   不是推荐）；「基调兜底」属于「自述来源」尾注，成品里不该出现。
    #   认不出族时只在进程内累计一笔，供调试与统计，绝不写进文档。
    if not r["matched"]:
        _UNMATCHED.append((seg.get("role_word") or "", r.get("family") or ""))
    if r["search"]:
        parts.append("｜找素材：" + r["search"])
    return "".join(parts)


def make_ctx(tone, *paths):
    """构造传给渲染器的上下文 `(tone_dict, card)`；无卡返回 None。"""
    _, card = tone_for_book(tone, *paths)
    return (tone, card) if card else None


def resolve_tone(spec, *paths):
    """CLI 用：None/'off' → 不启用；'auto' → 默认卡；其它 → 指定 JSON 路径。

    返回 `(tone_dict, card)` 或 None（未启用 / 未命中书卡，都走 v4 原逻辑）。
    """
    if not spec or spec.lower() in ("off", "none", "0", "false"):
        return None
    tone = load_tone(DEFAULT_PATH if spec.lower() == "auto" else spec)
    return make_ctx(tone, *paths)


def music_line_ctx(seg, ctx, first=False, text="", vary=0, mood_note="",
                    mood_feel=""):
    """渲染器唯一入口：ctx 为 None / 无卡时返回 None，调用方据此回退原逻辑。"""
    if not ctx:
        return None
    tone, card = ctx
    if card is None:
        return None
    return music_line(seg, card, tone, first=first, text=text, vary=vary,
                      mood_note=mood_note, mood_feel=mood_feel)


def tone_header(card, name=""):
    """一行「本书基调」说明，供对照文档/生成页展示，不插进正文。"""
    if not card:
        return "（无基调卡）"
    meta_cat = " / ".join(card.get("category", [])[:3])
    tags = "、".join(card.get("tone_tags", [])[:5])
    return (f"{name}｜分类：{meta_cat}｜风格：{tags}｜"
            f"总谱：{card.get('palette', {}).get('core', '')}")


# ---------------------------------------------------------------------------
# 3. 对照：同一描述词在不同书里落到什么音乐
# ---------------------------------------------------------------------------
def compare(tone, words, books=None):
    """返回 [(书名, 词, 场景族, cue, search)]，用于证明「不是同一套通用建议」。"""
    cards = tone.get("books", {})
    keys = books or list(cards)
    rows = []
    for key in keys:
        card = cards[key]
        for w in words:
            seg = {"role": "氛围", "role_word": w,
                   "bgm_type": "", "bgm_genre": ""}
            r = retarget(seg, card, tone)
            rows.append((key, w, r["family"], r["cue"], r["search"]))
    return rows


# ---------------------------------------------------------------------------
# 4. 草稿生成：只从「网上抄来的分类/标签」起一个骨架，人工再补
#    纯规则、离线、零算力；不联网，也不假装能自动判断风格
# ---------------------------------------------------------------------------
_COLD = ("黑暗", "恐怖", "惊悚", "末世", "科幻", "赛博", "悬疑", "克苏鲁", "废土")
_WARM_EPIC = ("史诗", "奇幻", "神话", "古典", "仙侠", "历史", "武侠")
_LIGHT = ("幽默", "轻松", "日常", "搞笑", "治愈", "甜", "校园")
_GAME = ("游戏", "系统", "无限流", "网文", "穿越", "面板", "副本")


def draft_from_meta(name, category="", tags="", one_line="", setting="", narration=""):
    """输入从书籍页复制来的分类/简介/风格标签，输出待人工确认的基调卡骨架。"""
    blob = " ".join([category, tags, one_line, setting, narration])
    hints = []
    if any(k in blob for k in _COLD):
        hints.append("冷调低频、电子/工业质感，避免明亮与凯旋感")
    if any(k in blob for k in _WARM_EPIC):
        hints.append("声学编制为主，考虑地域化配器与主导动机；先确认是否要避开类型套路")
    if any(k in blob for k in _LIGHT):
        hints.append("小型编制、短句、留白；幽默段落与严肃段落要能明确切换")
    if any(k in blob for k in _GAME):
        hints.append("允许游戏化/电子音色入侵；注意每轮规则变化是否要换音色层")
    core = "；".join(hints) if hints else "（待补）请写明全书音乐总谱一句话"
    fam_names = ["仪式与神圣", "压迫与恐惧", "悲怆与收束",
                 "松弛与日常", "空旷与未知", "进行与冲突"]
    return {
        "match": [name],
        "status": "草稿·待人工确认",
        "source": ["（制作阶段从书籍页复制；记录站点与检索日期）"],
        "category": [category] if category else [],
        "one_line": one_line,
        "tone_tags": [t.strip() for t in tags.replace("、", ",").split(",") if t.strip()],
        "setting": setting,
        "narration": narration,
        "palette": {
            "core": core,
            "instruments": [],
            "avoid": [],
            "tempo_mode": "",
            "reference_direction": "（用户自己的参考曲目/剧集配乐，优先级高于网上简介）"
        },
        "families": {f: {"type": "", "genre": "", "cue": "", "search": ""}
                     for f in fam_names},
        "music_policy": merge_music_policy(None),
        "_todo": "6 个场景族的 cue / search 需人工填写；留空会自动降级到通用映射并标〔基调兜底〕"
    }


# ---------------------------------------------------------------------------
# 4b. 从「用户自己选的方向」起草卡
#     为什么需要这一节：口味是个人的，而且是**按书变**的。同一个人写末世和写
#     都市日常，要的声音完全不同；别人的口味档再准，也只是别人的。所以新书
#     的第一步不是套口味档，而是问用户三个问题，再把答案组合成可执行描述。
#     纯规则、离线、零算力：不猜风格，只把用户的选择展开成编配。
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 音乐风格（用户自选，主 1 辅 2，14 项）
#
# 单一真源是 tone_schema.MUSIC_STYLES：清单、顺序、文案、检索词都在那里，
# 本文件只把它摊平成起草卡与界面要用的字段。
#
# **没有 instruments**：用户 2026-11-15 原话「推荐音乐时，不要再写配器、编曲选择，
# 也不要重复音乐风格，这些对用户来说都是废话……音色、和声、旋律线这些专业说明
# 也尽量不要，除非构成搜索选择」。旧表里的「弦乐四重奏 / 铜管 / 定音鼓」整列删掉，
# 说明职责交给 feel（这一段的音乐情绪标签词），找素材交给 search。
# ---------------------------------------------------------------------------
# 卡里的粗类型只是内部标签（判断层与统计用），不进成品文案。
_STYLE_TYPE = {
    "guofeng": "民乐", "film": "交响乐", "classical": "弦乐", "jazz": "爵士",
    "pop": "流行", "world": "世界民族", "folk": "民谣吉他", "rock": "摇滚",
    "metal": "金属", "edm": "电子", "ambient": "环境音景", "acappella": "人声",
    "kidtoon": "打击乐", "game": "游戏原声",
}

# 旧 DIRECTIONS 的 key 还有存量：老卡、老选择文件、CATEGORIES 的默认方向里
# 仍写着 electronic / acoustic / kids。acoustic / kids 由 tone_schema.STYLE_ALIAS
# 归一；「electronic」没有对应新项，按最接近的氛围环境接住——不接，老项目
# 重新起草时用户的风格选择会被当成「未选」丢掉。
_LEGACY_STYLE = {"electronic": "ambient"}


def dir_key(key):
    """音乐风格 key 归一：14 项新 key、旧 10 项 key、旧中文标签都吃得下。

    返回 "" 表示认不出。调用方据此决定报错还是回落默认——绝不静默替换成
    另一个风格（那会让用户以为自己选的东西生效了）。
    """
    k = TS.style_key(key)
    if k:
        return k
    return _LEGACY_STYLE.get(str(key or "").strip(), "")


DIRECTIONS = {}
for _k, _v in TS.MUSIC_STYLES.items():
    DIRECTIONS[_k] = {"label": _v["label"], "hint": _v["hint"],
                      "type": _STYLE_TYPE.get(_k, ""),
                      "search": _v["search"], "feel": _v["feel"]}

# ---------------------------------------------------------------------------
# 音效画像（SFX profile）：类型决定「特殊音效」用多少、用哪一类
#
# 用户判据（2026-11-11）：
#   · 奇幻／玄幻／科幻（不分男女频、儿童、出版）→ 大量使用特殊音效；
#   · 越贴近现实，特殊音效越少（但不可能完全没有）；
#   · 喜剧会出现现实里根本没有的滑稽音效（也是特殊音效）。
# 结论：音效不是音乐的附属品，**类型 + 基调共同决定这本有声书的听感**。
#
# 「特殊音效」＝现实中录不到、必须设计／合成出来的声；
# 「实录」＝脚步、门轴、器物碰撞、自然风雨这类能现场收音的声。
# 这个区分必须可统计、可配额，否则「按类型控制用量」只是句空话。
# ---------------------------------------------------------------------------
SFX_FAMILIES = {
    "real": {"label": "实录", "hint": "可现场收音：脚步、门轴、器物、风雨",
             "search": "foley", "examples": ["脚步声", "木门开合", "玻璃轻碰"]},
    "narrative": {"label": "影视化叙事", "hint": "转场、内心、主观听觉、情绪处理——现实里不响，但写实题材也必须有",
                  "search": "transition whoosh riser", "examples": ["转场 whoosh", "主观心跳（近麦）", "会议室人声远景（低通）"],
                  "subs": ["transition", "inner", "crowd", "emotion"]},
    "magic": {"label": "魔法 / 能量", "hint": "法术、符文、能量涌动、法阵",
              "search": "magic energy", "examples": ["符文浮现", "能量迸发低频", "法阵启动"]},
    "tech": {"label": "机械 / 科技", "hint": "伺服、气闸、引擎、全息、系统提示",
             "search": "sci-fi servo", "examples": ["伺服电机转动", "气闸开启", "系统提示音"]},
    "creature": {"label": "生物异响", "hint": "兽吼、扑翼、鳞甲、巨物脚步",
                 "search": "monster growl", "examples": ["野兽咆哮", "翼膜扇动", "巨物脚步"]},
    "uncanny": {"label": "超自然异响", "hint": "空间撕裂、低频错位、说不出的怪",
                "search": "eerie drone", "examples": ["空间撕裂", "虚空低频", "低频错位"]},
    "cartoon": {"label": "卡通滑稽", "hint": "现实不存在：boing、滑哨、bonk、zip",
                "search": "cartoon sfx", "examples": ["卡通滑倒（boing）", "滑哨下行", "卡通闷响（bonk）"]},
    "space": {"label": "巨构 / 空间", "hint": "巨大空腔、失重、非日常空间感",
              "search": "vast space", "examples": ["巨大空间回响", "失重低频"]},
}

# 三档「离现实的距离」。density 只作用于简配／中配的目标条数（精配是全量候选，
# 砍条数是人工的艺术取舍，不该由分类替他决定），special_ratio 是给后期的占比建议。
SFX_PROFILES = {
    "fantastic": {
        "label": "幻想 · 特殊音效 35–70%（可铺满）",
        "hint": "魔法／科技／怪物／异空间是日常，特殊音效是主力，实录只做底",
        "density": 1.30,
        "lines_per_100": 18,
        "special_ratio": (0.35, 0.70),
        "families": ["narrative", "magic", "tech", "creature", "space", "uncanny"],
        "search": ["magic", "sci-fi", "monster", "whoosh"],
        "note": "特殊音效可以“设计得很满”，一场大战整段铺满都成立；但要成组出现"
                "（能量+空间+生物），别用一条孤零零的合成音顶替一整场戏。",
    },
    "hybrid": {
        "label": "半写实 · 特殊音效 15–40%",
        "hint": "现实底子 + 少量超自然（内力、灵异、穿越机制、系统提示）",
        "density": 1.00,
        "lines_per_100": 12,
        "special_ratio": (0.15, 0.40),
        "families": ["narrative", "magic", "creature", "uncanny"],
        "search": ["subtle magic", "eerie"],
        "note": "特殊音效只给“真的超出常识”的那一下；其余仍按实录处理，"
                "否则会显得整本书都在飘。",
    },
    "grounded": {
        "label": "写实 · 特殊音效 5–20%",
        "hint": "以实录为主，「不该有设计声」是误解：转场、内心、主观听觉都属于这一类",
        "density": 0.85,
        "lines_per_100": 7,
        "special_ratio": (0.05, 0.20),
        "families": ["narrative"],
        "search": ["foley", "room tone", "transition whoosh"],
        "note": "写实不等于没有设计声。转场的那一下、内心活动的近麦心跳、会议室里被推远的"
                "人声、爱情来临时的空气凝滞——这些现场都录不到，但没有就会像念稿。"
                "所以下限是 5%，不能归零；同时宁可少，也不要用明显合成音去「加戏」。",
    },
}

# 百分比是**基线**，不是闸门：
#   SFX_FLOOR 是硬底线——写实书也不能 0%（转场/内心/主观听觉躲不掉）；
#   SFX_CEIL 放到 1.0——上限只是「全书平均水位」，单场戏允许铺满，
#   一场纯心理戏整段都是设计声是合理的，全书均值自然会回到区间内。
#   所以任何档位都不做硬裁，超出只提示、不拦。
SFX_FLOOR = 0.05
SFX_CEIL = 1.0

# 基调对音效画像的加成：喜剧／儿童轻快 → 卡通滑稽；诡谲 → 超自然异响。
# 这是「叠加」不是「替换」——都市喜剧仍然是写实底，只是允许蹦出 boing。
SFX_MOOD_BOOST = {
    "comic": {"add": ["cartoon"], "ratio_add": 0.12, "density_add": 0.12,
              "note": "喜剧允许现实里没有的滑稽音效，但只在“笑点”上用，不要每句都弹。"},
    "light": {"add": [], "ratio_add": 0.03, "density_add": 0.0,
              "note": ""},
    "weird": {"add": ["uncanny"], "ratio_add": 0.06, "density_add": 0.0,
              "note": "诡谲靠“错位”不靠“堆效果”：一条不对劲的低频，比十声怪响有用。"},
    "airy": {"add": ["space"], "ratio_add": 0.04, "density_add": -0.05,
             "note": ""},
    "dark": {"add": [], "ratio_add": 0.03, "density_add": 0.0,
             "note": "黑暗向的特殊音效要低频化，避免高频怪声变成“鬼片提示”。"},
    "daily": {"add": [], "ratio_add": 0.0, "density_add": -0.04,
              "note": "日常段落最容易多给音效：靠环境底噪和动作声说话，别加戏。"},
    "warm": {"add": [], "ratio_add": 0.0, "density_add": -0.03,
             "note": "温情靠空气声、衣料、呼吸这些细节，设计声越少越亲。"},
    "tragic": {"add": ["space"], "ratio_add": 0.04, "density_add": 0.0,
               "note": "悲壮的重量来自空间与静默，不是音效条数；大场面要成组出现。"},
    "sad": {"add": [], "ratio_add": -0.02, "density_add": -0.05,
            "note": "伤感越静越疼：宁可留白，也别用音效去填沉默。"},
    "stunning": {"add": ["space", "uncanny"], "ratio_add": 0.06, "density_add": 0.05,
                 "note": "奇观要有专属音色：同一个奇观反复出现时，要能一听就知道是它。"},
    "hot": {"add": [], "ratio_add": 0.02, "density_add": 0.03,
            "note": "打斗要成组出现（动作+材质+空间），别用一条孤零零的合成音顶一场戏。"},
}

# ---------------------------------------------------------------------------
# 章节基调（每章一个）：决定「这一章读起来什么感觉」。
#
# 内容**全部由 tone_schema.CHAPTER_MOODS 生成**，本文件只把音乐情绪标签词摊到音乐行
# 真正会用到的那几个位置：mod（这一章的总体感觉）、三条叠加语（第二基调的转折）、
# 默认风格、速度。字段形状保持不变（label/hint/genre/mod/lay/lay_static/
# lay_calm/directions/tempo），因为界面、选择页、起草卡都在读它。
#
# 音乐行只写**音乐情绪标签词**：用户 2026-11-15 14:33 否决了文学性描写句，
# 明确要「音乐本身反映的是什么情绪、能对应什么音乐」的直接标签词（惶恐、阴冷、
# 恐怖、惊悚），禁止比喻/叙事/身体反应/抽象意境句，也不写配器与编曲施工说明。
# 旧文里「去装饰、去明亮」「低频脉冲压在底下」这类施工说明全部删掉。
#
# 一本书常常**同时是两个基调**（比如「黑暗热血」），主基调定整体感觉，
# 第二基调只补一句转折（lay），按该族的能量档取词，避免两句话互相打架。
# ---------------------------------------------------------------------------
# 三条叠加语 = 同一件事的三个力度（drive / static / calm）。
_MOOD_LAY = {
    "daily": ("安稳", "闲适", "恬淡"),
    "weird": ("诡谲", "阴森", "不安"),
    "warm": ("温暖", "宁静", "轻缓"),
    "light": ("轻快", "明快", "活泼"),
    "dark": ("惊悚", "阴冷", "压抑"),
    "tragic": ("悲怆", "沉痛", "哀伤"),
    "comic": ("诙谐", "俏皮", "欢欣"),
    "hot": ("激昂", "紧迫", "亢奋"),
    "sad": ("哀恸", "凄婉", "苍凉"),
    "airy": ("空灵", "辽阔", "澄澈"),
    "stunning": ("壮烈", "肃穆", "崇敬"),
}

# 速度：BPM 是有用的检索线索（找素材时按它筛），所以保留数字，但不写
# 「节拍明确」这类空话——那是没有信息量的评语。
_MOOD_TEMPO = {
    "daily": "慢，70–90", "weird": "不规则，可快可慢，刻意错拍",
    "warm": "中速，80–100", "light": "中速，90–120",
    "dark": "慢，60–70", "tragic": "中慢，60–85",
    "comic": "中速，100–120，可突然停下", "hot": "中快，100–130",
    "sad": "很慢，50–70", "airy": "极慢或无节拍",
    "stunning": "慢起，50–70，之后放开",
}

# 没有对应整体基调的章节基调（日常/滑稽/热血/空灵/惊艳）用这张兜底表。
_MOOD_DIR_FALLBACK = {
    "daily": ["folk", "ambient"], "comic": ["kidtoon", "jazz"],
    "hot": ["film", "rock"], "airy": ["ambient", "classical"],
    "stunning": ["film", "game"],
}


def _mood_directions(mkey):
    """章节基调 → 默认音乐风格（主 1 辅 2）。

    从整体基调反查，而不是在本文件另抄一张表：整体基调（全书气质）与章节基调
    是两套词，但指向的音乐方向应当一致——「悬疑惊悚」这本书的「诡谲」一章，
    默认方向就该是它给的那几个。查不到再退兜底表，最后退影视交响（最百搭）。
    """
    out = []
    for t in TS.BOOK_TONES.values():
        if t.get("mood") != mkey:
            continue
        for s in (t.get("styles") or []):
            if s in TS.MUSIC_STYLES and s not in out:
                out.append(s)
    return (out or list(_MOOD_DIR_FALLBACK.get(mkey) or ["film"]))[:3]


def _moods_from_schema():
    """tone_schema.CHAPTER_MOODS → 本模块的 MOODS（保留旧字段形状）。

    为什么还留着 MOODS 这个名字：界面（make_app_page / style_picker）、起草卡、
    音效画像都在按 key 读它，改名会把三处调用一起炸掉；而 key 与旧 8 项完全兼容
    （hot/dark/light/warm/tragic/weird/airy/comic），老卡/老选择不必转换。
    """
    out = {}
    for k, v in TS.CHAPTER_MOODS.items():
        lay, lay_static, lay_calm = _MOOD_LAY.get(k, ("", "", ""))
        out[k] = {
            "label": v["label"], "hint": v["hint"],
            # genre 只是卡里的短标签；「这一章是什么音乐情绪」由 mod 承担。
            "genre": v["label"],
            "mod": v["feel"],
            "lay": lay, "lay_static": lay_static, "lay_calm": lay_calm,
            "directions": _mood_directions(k),
            "tempo": _MOOD_TEMPO.get(k, ""),
        }
    return out


MOODS = _moods_from_schema()

# 风格偏好里「其他类型偶尔出现」的比例：没勾的类型不是禁掉，只是少出现。
# 0.18 ≈ 每 5–6 条音乐里有 1 条换口味，够避免全书一个味，又不会跑偏。
ALT_RATIO = 0.18

# 音乐政策：判断层拿它当「该留几段」的标尺，出稿护栏拿它当「最多删多少」的底线。
# 为什么必须有：判断层过去只拿到 `palette.core` 一句话，不知道这本书每章
# 该有多少音乐，只能按普通有声书的直觉判——判删率因此飘忽（0.5B 到 3.5B
# 从 28% 一路到 75%），3.5B 还出现整章清空。标尺给出来，它才有参照。
# 这里是**通用起点值**，不按书名/路径写死；用户可以在「风格基调编辑」里改。
MUSIC_POLICY_DEFAULT = {
    "keep_per_chapter": [2, 3],       # 每章大致保留几段（区间）
    "min_keep": 1,                    # 单章至少保留几段（护栏用）
    "max_cut_ratio": 0.6,             # 单章判删上限比例（护栏用）
    "no_music_when": [
        "纯说明、设定交代",
        "连续对白且没有动作",
        "同一场景内的过渡叙述",
    ],
    "long_hold_when": [
        "单场对峙、仪式、赶路",
        "情绪铺陈到一个转折点",
    ],
}


def merge_music_policy(user):
    """用户改过的音乐政策覆盖默认值，没写的项沿用默认（不整块替换）。"""
    out = copy.deepcopy(MUSIC_POLICY_DEFAULT)
    if isinstance(user, dict):
        for k, v in user.items():
            if v not in (None, "", [], {}):
                out[k] = v
    return out

# 「明确不要」：写进全书禁用清单，任何场景族都不得违反（用户可一个都不选）
AVOID_OPTIONS = {
    "organ": "管风琴 / 教堂合唱",
    "heroic": "明亮凯旋铜管",
    "sweet_piano": "甜美钢琴",
    "heavy": "重型失真吉他",
    "hiphop": "说唱 / 嘻哈节拍",
    "folk_sing": "民谣弹唱",
    "swing": "爵士即兴 / 摇摆",
    "all_synth": "纯合成器（无真乐器）",
    "pop_beat": "流行鼓点",
    "choir": "人声合唱",
}

# 频道：有声书后期不分男女频，但「这本书原本发在哪」决定**可选类型**与默认基调。
# 频道只改默认值、并过滤作品类型下拉框里的选项，用户随时能改。
CHANNELS = {
    "male": {"label": "男频", "hint": "起点中文网那套分类", "source": "起点中文网",
             "default_mood": "hot", "default_directions": ["film"]},
    "female": {"label": "女频", "hint": "晋江那套频道（言情 / 纯爱 / 百合 / 无CP）",
               "source": "晋江文学城",
               "default_mood": "warm", "default_directions": ["pop", "acoustic"]},
    "publish": {"label": "出版 / 文学", "hint": "纸质出版物：文学、社科、传记、经管…",
                "source": "人民文学出版社等出版目录",
                "default_mood": "warm", "default_directions": ["classical", "acoustic"]},
    "kids": {"label": "儿童 / 少儿", "hint": "儿童文学、童话绘本、科普、儿歌",
             "source": "少儿社 / 童书线",
             "default_mood": "light", "default_directions": ["kids", "acoustic"]},
    "any": {"label": "不区分 / 通用", "hint": "不确定来源，按通用模板起步",
            "source": "", "default_mood": "warm", "default_directions": ["film"]},
}

# 作品类型按频道分组，**频道决定这张表**（换频道，下拉框里的选项跟着换）。
# 来源不是一家站，而是各自最权威的那一家：
#   男频 → 起点中文网 13 个大类
#   女频 → 晋江文学城频道（言情 4 + 纯爱 4 + 百合 / 无CP / 衍生 / 二次元 / 短篇…）
#          起点女生网没有百合/纯爱，女频主要在晋江，所以这里以晋江为准
#   出版 → 人民文学出版社的图书门类（小说 / 古典 / 译作 / 诗歌散文 / 戏剧 / 理论…）
#          再补出版行业通用的社科、经管、生活、教材
#   儿童 → 少儿社与童书线的常见门类（含儿歌童谣，这类书音乐占比很高）
CATEGORIES = {
    # —— 男频（起点中文网）——
    "xuanhuan": {"label": "玄幻", "hint": "东方玄幻、异世大陆、高武", "channel": "male",
                 "directions": ["film", "world"], "mood": "hot"},
    "qihuan": {"label": "奇幻", "hint": "西幻、剑与魔法、蒸汽超凡", "channel": "male",
               "directions": ["film", "classical"], "mood": "tragic"},
    "wuxia": {"label": "武侠", "hint": "江湖、门派、刀剑", "channel": "male",
              "directions": ["world", "film"], "mood": "tragic"},
    "xianxia": {"label": "仙侠", "hint": "修真、飞升、宗门", "channel": "male",
                "directions": ["world", "acoustic"], "mood": "airy"},
    "dushi": {"label": "都市", "hint": "都市生活、异能、文娱", "channel": "male",
              "directions": ["pop", "jazz"], "mood": "light"},
    "xianshi": {"label": "现实", "hint": "现实题材、年代、行业", "channel": "male",
                "directions": ["acoustic", "jazz"], "mood": "warm"},
    "junshi": {"label": "军事", "hint": "战争、谍战、军旅", "channel": "male",
               "directions": ["film", "metal"], "mood": "tragic"},
    "lishi": {"label": "历史", "hint": "古代史、穿越、王朝", "channel": "male",
              "directions": ["classical", "world"], "mood": "tragic"},
    "youxi": {"label": "游戏", "hint": "网游、电竞、副本", "channel": "male",
              "directions": ["game", "electronic"], "mood": "hot"},
    "tiyu": {"label": "体育", "hint": "竞技、球队、赛事", "channel": "male",
             "directions": ["pop", "metal"], "mood": "hot"},
    "kehuan": {"label": "科幻", "hint": "太空、赛博、末世", "channel": "male",
               "directions": ["electronic", "film"], "mood": "dark"},
    "zhutian": {"label": "诸天无限", "hint": "诸天、无限流、副本穿梭", "channel": "male",
                "directions": ["film", "electronic"], "mood": "hot"},
    "xuanyi": {"label": "悬疑", "hint": "灵异、推理、惊悚", "channel": "male",
               "directions": ["electronic", "jazz"], "mood": "weird"},

    # —— 女频（晋江文学城频道）——
    "guyan": {"label": "古代言情", "hint": "古言、宫廷、宅斗、种田", "channel": "female",
              "directions": ["classical", "world"], "mood": "warm"},
    "xiandai": {"label": "现代言情", "hint": "都市情感、豪门、婚恋", "channel": "female",
                "directions": ["pop", "acoustic"], "mood": "warm"},
    "xianhuan_xy": {"label": "幻想现言", "hint": "现代背景带幻想、异能、古穿今", "channel": "female",
                    "directions": ["film", "pop"], "mood": "light"},
    "chuanyue": {"label": "古代穿越", "hint": "穿越、重生、随身空间", "channel": "female",
                 "directions": ["classical", "world"], "mood": "light"},
    "qihuan_f": {"label": "奇幻言情", "hint": "西幻、异世、龙与魔法", "channel": "female",
                 "directions": ["world", "film"], "mood": "hot"},
    "weilai": {"label": "未来游戏悬疑", "hint": "星际、末世、副本、悬疑", "channel": "female",
               "directions": ["electronic", "game"], "mood": "weird"},
    "danmei_modern": {"label": "纯爱 · 现代", "hint": "都市纯爱（耽美）", "channel": "female",
                      "directions": ["pop", "jazz"], "mood": "warm"},
    "danmei_ancient": {"label": "纯爱 · 古代", "hint": "古代纯爱（耽美）", "channel": "female",
                       "directions": ["classical", "world"], "mood": "warm"},
    "danmei_future": {"label": "纯爱 · 幻想未来", "hint": "幻想 / 星际 / 未来的纯爱", "channel": "female",
                      "directions": ["film", "electronic"], "mood": "warm"},
    "baihe": {"label": "百合", "hint": "女性之间的情感", "channel": "female",
              "directions": ["pop", "acoustic"], "mood": "warm"},
    "wucp": {"label": "无 CP", "hint": "不谈感情，剧情向", "channel": "female",
             "directions": ["film", "electronic"], "mood": "hot"},
    "yansheng": {"label": "衍生 / 同人", "hint": "动漫影视小说同人", "channel": "female",
                 "directions": ["pop", "film"], "mood": "light"},
    "erciyuan": {"label": "二次元言情", "hint": "综漫、乙女、二次元背景", "channel": "female",
                 "directions": ["pop", "electronic"], "mood": "light"},
    "duanpian": {"label": "短篇", "hint": "短篇、单元、一次性故事", "channel": "female",
                 "directions": ["acoustic"], "mood": "warm"},
    "juchang": {"label": "女生剧场", "hint": "对话体 / 剧本式，节奏靠台词", "channel": "female",
                "directions": ["jazz", "acoustic"], "mood": "warm"},

    # —— 出版 / 文学（人民文学出版社的门类 + 出版行业通用门类）——
    "wenxue": {"label": "文学小说", "hint": "中国当代长篇 / 中短篇", "channel": "publish",
               "directions": ["classical", "acoustic"], "mood": "warm"},
    "gudian": {"label": "古典文学", "hint": "古典小说、诗词、文集", "channel": "publish",
               "directions": ["classical", "world"], "mood": "warm"},
    "waiwen": {"label": "外国文学 / 译作", "hint": "翻译文学、外国经典", "channel": "publish",
               "directions": ["classical", "film"], "mood": "tragic"},
    "shige": {"label": "诗歌散文", "hint": "诗集、散文、随笔", "channel": "publish",
              "directions": ["acoustic"], "mood": "airy"},
    "xiju": {"label": "戏剧 / 剧本", "hint": "话剧、戏曲、影视剧本", "channel": "publish",
             "directions": ["jazz", "acoustic"], "mood": "warm"},
    "zhuanji": {"label": "传记纪实", "hint": "人物传记、纪实、口述史", "channel": "publish",
                "directions": ["classical", "film"], "mood": "tragic"},
    "sheke": {"label": "社科人文", "hint": "历史、哲学、社会学、文化", "channel": "publish",
              "directions": ["acoustic", "world"], "mood": "warm"},
    "jingguan": {"label": "经管励志", "hint": "商业、管理、自我提升", "channel": "publish",
                 "directions": ["pop", "electronic"], "mood": "hot"},
    "shenghuo": {"label": "生活健康", "hint": "饮食、养生、心理、亲子", "channel": "publish",
                 "directions": ["acoustic", "jazz"], "mood": "light"},
    "jiaocai": {"label": "教材教辅 / 工具书", "hint": "教材、教辅、词典、工具书", "channel": "publish",
                "directions": ["acoustic"], "mood": "warm"},

    # —— 儿童 / 少儿 ——
    "ertong": {"label": "儿童文学", "hint": "中长篇儿童小说、校园故事", "channel": "kids",
               "directions": ["kids", "acoustic"], "mood": "light"},
    "tonghua": {"label": "童话绘本", "hint": "童话、绘本、睡前故事", "channel": "kids",
                "directions": ["kids", "classical"], "mood": "warm"},
    "kepu": {"label": "科普百科", "hint": "自然、宇宙、动物、十万个为什么", "channel": "kids",
             "directions": ["kids", "electronic"], "mood": "light"},
    "yuyan": {"label": "寓言故事", "hint": "寓言、成语、民间故事", "channel": "kids",
              "directions": ["world", "kids"], "mood": "light"},
    "erge": {"label": "儿歌童谣", "hint": "儿歌、童谣、律动；音乐占比高", "channel": "kids",
             "directions": ["kids", "acoustic"], "mood": "light"},
    "qingshaonian": {"label": "青少年成长", "hint": "青春、冒险、成长向", "channel": "kids",
                     "directions": ["pop", "film"], "mood": "hot"},

    # —— 共用 ——
    "qingxiaoshuo": {"label": "轻小说", "hint": "二次元、同人衍生、轻松向", "channel": "male,female",
                     "directions": ["pop", "acoustic"], "mood": "light"},
    "other": {"label": "其他 / 不确定", "hint": "按最百搭的影视管弦起步", "channel": "both",
              "directions": ["film"], "mood": "warm"},
}

# 类型 → 音效画像。**音乐与音效是两个维度，分开成表**：
#   CATEGORIES 决定「这本该是什么音乐」，
#   CATEGORY_SFX 决定「这本该有多少、哪一类特殊音效」。
# 一条类型只能有一个画像；没登记的按 hybrid（半写实）起步，并在文档里标「未登记」。
CATEGORY_SFX = {
    # —— 男频 ——
    "xuanhuan": "fantastic",     # 玄幻：魔法、异兽、异空间
    "qihuan": "fantastic",       # 奇幻：剑与魔法、龙
    "wuxia": "hybrid",           # 武侠：内力与冷兵器，超自然只在“那一下”
    "xianxia": "fantastic",      # 仙侠：法术、飞升、法器
    "dushi": "grounded",         # 都市：实录为主（异能都市按 hybrid 改）
    "xianshi": "grounded",
    "junshi": "grounded",        # 军事：枪炮爆炸录得到，不算特殊音效
    "lishi": "grounded",
    "youxi": "fantastic",        # 游戏：系统提示、技能音、副本空间
    "tiyu": "grounded",
    "kehuan": "fantastic",       # 科幻：机械、能量、巨构空间
    "zhutian": "fantastic",      # 诸天无限：每个副本一套异世界声
    "xuanyi": "hybrid",          # 悬疑：灵异部分才需要设计声

    # —— 女频 ——
    "guyan": "grounded",
    "xiandai": "grounded",
    "xianhuan_xy": "hybrid",     # 幻想现言：现代底 + 异能
    "chuanyue": "hybrid",        # 穿越：机制声有，古代环境仍是实录
    "qihuan_f": "fantastic",
    "weilai": "fantastic",       # 未来游戏悬疑：星际/末世/副本
    "danmei_modern": "grounded",
    "danmei_ancient": "grounded",
    "danmei_future": "fantastic",
    "baihe": "grounded",
    "wucp": "hybrid",
    "yansheng": "hybrid",        # 衍生同人：跟着原作世界观走，取中
    "erciyuan": "hybrid",        # 二次元：夸张演出多，靠 comic 基调再放开
    "duanpian": "grounded",
    "juchang": "grounded",

    # —— 出版 ——
    "wenxue": "grounded",
    "gudian": "grounded",
    "waiwen": "grounded",
    "shige": "grounded",
    "xiju": "hybrid",            # 戏剧：舞台调度、锣鼓点，允许一点非写实
    "zhuanji": "grounded",
    "sheke": "grounded",
    "jingguan": "grounded",
    "shenghuo": "grounded",
    "jiaocai": "grounded",

    # —— 儿童 ——
    "ertong": "hybrid",          # 儿童文学：拟人、想象
    "tonghua": "fantastic",      # 童话：会说话的动物、魔法
    "kepu": "hybrid",            # 科普：宇宙/动物有设计声，但整体偏实录
    "yuyan": "hybrid",
    "erge": "grounded",          # 儿歌：音乐为主，音效极少
    "qingshaonian": "hybrid",

    # —— 共用 ——
    "qingxiaoshuo": "hybrid",
    "other": "hybrid",
}

# 频道对音效的默认加成：儿童类允许卡通音效，即使类型是写实的
CHANNEL_SFX_BOOST = {
    "kids": {"add": ["cartoon"], "ratio_add": 0.05, "density_add": 0.0,
             "note": "儿童向允许卡通化处理：摔倒给 boing、惊讶给滑哨，情绪更直给。"},
    "male": {"add": [], "ratio_add": 0.0, "density_add": 0.0, "note": ""},
    "female": {"add": [], "ratio_add": 0.0, "density_add": 0.0, "note": ""},
    "publish": {"add": [], "ratio_add": -0.02, "density_add": -0.05,
                "note": "出版/文学类整体更克制，特殊音效宁少勿多。"},
    "any": {"add": [], "ratio_add": 0.0, "density_add": 0.0, "note": ""},
}

# 用户可手动覆盖画像（风格页那一行下拉）：默认跟随类型
SFX_OVERRIDES = {
    "auto": {"label": "跟随类型（推荐）", "key": None},
    "more": {"label": "再多一点特殊音效", "key": "more"},
    "less": {"label": "再少一点特殊音效", "key": "less"},
    "cartoon": {"label": "卡通滑稽（喜剧向）", "key": "cartoon"},
}

# 十一个场景族：只写音乐情绪标签词，**不写配器、不写混响与远近、不写文学性描写**。
# 用户 2026-11-15 首次口径（原话）：「推荐…都是在描述这段音乐要的是什么感觉，
# 体现什么情绪、氛围或者环境」；但 14:33 用户否决了把它理解成文学性描写句，明确要
# 「音乐本身反映的是什么情绪、能对应什么音乐」的直接标签词（惶恐、阴冷、恐怖、
# 惊悚），禁止比喻/叙事/身体反应/抽象意境句。所以第 3 位从「配器+织体」换成了
# feel（音乐情绪标签词）。
#
# feel 比章节基调的 feel 更细：章节基调说的是「这一章整体怎么样」，
# 族说的是「这一场具体是哪一种音乐情绪」。两者不复用同一组标签——同一族在一章里
# 出现十几次，标签串一重复，用户就会觉得「又是一样的推荐」。
#
# 场景气质由通用层 scene_modifiers 按正文场景词补（教堂、森林、海浪…），
# 族里再写一遍就会出现同一标签反复出现的问题。
# 第 5 位是能量档（drive / calm / static）：第二基调的叠加语按档取标签，
# 否则推进档与收敛档会同时出现在一条音乐行里。
# 元组仍是 5 位（第 3 位由配器描述改成 feel），tone_schema 的族名校验按 x[0] 取，
# 解包点只有 draft_from_choice 一处，改文案不改结构。
_FAMILY_SPEC = [
    ("仪式与神圣", ["庄严", "神圣", "隆重", "吟唱"],
     "肃穆、庄严", "ritual", "static"),
    ("恐惧", ["恐惧", "惊骇", "毛骨悚然"],
     "惶恐、阴冷", "horror", "drive"),
    ("压迫与紧张", ["压抑", "紧张", "窒息", "对峙", "杀意", "危险"],
     "紧绷、窒息", "tension", "drive"),
    ("诡谲", ["诡谲", "诡异", "阴森", "邪异", "神秘"],
     "诡谲、阴森", "eerie", "static"),
    ("悲怆", ["悲愤", "悲伤", "决绝", "凄然"],
     "悲怆、苍凉", "sad", "calm"),
    ("荒凉", ["萧索", "荒凉", "废墟", "死寂"],
     "荒凉、萧索", "desolate", "static"),
    ("松弛与日常", ["热闹", "宁静", "温馨"],
     "温暖、宁静", "calm", "calm"),
    ("轻快与诙谐", ["开心", "释然", "狂喜", "爱意"],
     "轻快、明快", "playful", "drive"),
    ("空旷与空灵", ["空旷", "空灵"],
     "空灵、辽阔", "space", "static"),
    ("迷茫与恍惚", ["迷茫", "恍惚", "失神"],
     "迷惘、恍惚", "adrift", "static"),
    ("进行与冲突", ["愤怒", "演奏", "播放", "环境音源"],
     "激昂、紧迫", "action", "drive"),
]

# 族名 → feel：渲染音乐行时按族取这句（老卡没有 feel 字段时靠它接住，
# 否则老卡里存着的配器串会照原样出现在成品里——那正是用户要删的东西）。
_FAMILY_FEEL = {x[0]: x[2] for x in _FAMILY_SPEC}


def _mood_keys(moods):
    """把主/次基调规整成列表：接受 "dark" / ["dark","hot"] / "dark,hot"。

    重复值按「先出现的留下」去重：界面上「主基调」「第二基调」是两个独立下拉，
    用户同一个选了两遍（或老版本的选择文件里存了 ["hot","hot"]）时，第二项没有任何
    信息量，直接当没选即可。以前这里放行、到 draft_from_choice 才报
    「主基调和第二基调不能是同一个」，用户要等基础识别跑完十分钟才看到这句报错
    （2026-11-14 实测），所以改成规整而不是报错。
    """
    if isinstance(moods, str):
        moods = [x.strip() for x in moods.replace("，", ",").split(",")]
    out = []
    for m in (moods or []):
        if m and m not in out:
            out.append(m)
    return out


def sfx_profile_for(category="", moods=None, channel="", override="", force_key=""):
    """类型 + 基调 + 频道 → 这本有声书的音效画像（可被用户一键覆盖）。

    force_key: 强制某个档位（fantastic/hybrid/grounded），用于命令行或界面手动改；
               不传则按类型查表。

    返回 dict：
      key/label/hint   画像档位与其说明
      density          简配/中配的目标条数乘数（精配不裁，见 precision）
      special_ratio    (下限, 上限)：特殊音效应占全部音效的比例
      families         允许进池的题材族（喂给 sfx_events.detect_events）
      families_zh      上者的中文名，供文档/界面显示
      search           检索补充词（英文），给音效搜索链接用
      notes            叠加说明（喜剧/儿童/诡谲各自的用法提醒）
      basis            画像依据，写进文档可追溯（类型/基调/频道/覆盖）
    """
    cat = category if category in CATEGORY_SFX else ""
    if force_key in SFX_PROFILES:
        base_key = force_key
    else:
        base_key = CATEGORY_SFX.get(cat) or "hybrid"
    base = SFX_PROFILES[base_key]
    fams = [f for f in base["families"] if f in SFX_FAMILIES and f != "real"]
    lo, hi = base["special_ratio"]
    density = base["density"]
    notes, moods_used = [], []

    for mk in _mood_keys(moods):
        b = SFX_MOOD_BOOST.get(mk)
        if not b:
            continue
        moods_used.append(mk)
        for f in b["add"]:
            if f not in fams:
                fams.append(f)
        lo += b["ratio_add"]
        hi += b["ratio_add"]
        density += b["density_add"]
        if b.get("note"):
            notes.append(b["note"])

    cb = CHANNEL_SFX_BOOST.get(channel) or {}
    if cb:
        for f in cb["add"]:
            if f not in fams:
                fams.append(f)
        lo += cb["ratio_add"]
        hi += cb["ratio_add"]
        density += cb["density_add"]
        if cb.get("note"):
            notes.append(cb["note"])

    ov = override if override in ("more", "less", "cartoon") else ""
    if ov == "more":
        lo += 0.10
        hi += 0.10
        density += 0.10
        notes.append("你手动把特殊音效用量的档位往上调了：多出来的部分给“场景性的大动效”，"
                     "不要平摊到每一句。")
    elif ov == "less":
        lo -= 0.08
        hi -= 0.08
        density -= 0.10
        notes.append("你手动把特殊音效用量的档位往下压了：保留最必要的几处，其余用实录＋环境底噪顶。")
    elif ov == "cartoon":
        if "cartoon" not in fams:
            fams.append("cartoon")
        lo += 0.06
        hi += 0.06
        notes.append("已按喜剧/卡通处理：滑稽音效优先于拟真音效，笑点处可以明显“不像真的”。")

    density = round(max(0.60, min(1.60, density)), 2)
    # 下限是硬底线：怎么减都不许归零（写实书也有转场/内心/主观听觉）
    lo = round(max(SFX_FLOOR, min(0.90, lo)), 2)
    # 上限只是平均水位，放到 1.0 —— 单场戏允许铺满
    hi = round(min(SFX_CEIL, max(lo + 0.05, hi)), 2)

    basis = []
    if cat:
        basis.append("类型 " + CATEGORIES[cat]["label"])
    elif category:
        basis.append("类型未登记（%s）" % category)
    if force_key in SFX_PROFILES:
        basis.append("手动指定档位 " + SFX_PROFILES[force_key]["label"])
    if moods_used:
        basis.append("基调 " + "/".join(MOODS.get(m, {}).get("label", m) for m in moods_used))
    if channel and channel in CHANNELS:
        basis.append("频道 " + CHANNELS[channel]["label"])
    if ov:
        basis.append("手动覆盖 " + SFX_OVERRIDES[ov]["label"])

    return {
        "key": base_key, "label": base["label"], "hint": base["hint"],
        "density": density, "special_ratio": [lo, hi],
        "special_floor": SFX_FLOOR, "fill_allowed": True,
        "elastic": "百分比是全书基线，不是闸门：单场戏可以铺满，全书均值仍回到区间；"
                   "低于 5% 才需要干预（转场/内心/主观听觉至少占这些）。",
        "lines_per_100": max(2, int(round(base.get("lines_per_100", 10)
                                         + {"more": 3, "less": -3, "cartoon": 1}.get(ov, 0)))),
        "families": fams,
        "families_zh": [SFX_FAMILIES[f]["label"] for f in fams],
        "search": list(base["search"]),
        "notes": notes, "basis": basis,
        "category": cat, "channel": channel, "moods": moods_used,
        "override": ov, "registered": bool(cat),
        "style_note": base["note"],
    }


def sfx_families(profile):
    """画像里可用的题材族（real 不是规则族，不进 detect_events）。"""
    if not profile:
        return None
    return [f for f in profile.get("families", []) if f in sfx_events_families()]


def sfx_events_families():
    """惰性取 sfx_events 支持的族名，避免两模块循环 import。"""
    try:
        import sfx_events
        return set(sfx_events.family_names())
    except Exception:
        return {"magic", "tech", "creature", "space", "uncanny", "cartoon"}


def sfx_for_card(card, override="", key=""):
    """从基调卡取音效画像；卡里没存就用卡的选择记录重算（老卡也兼容）。

    老卡（v5 之前生成的）没有 "sfx" 字段，但 _from_choice 里记了类型/基调/频道，
    所以能按新规则补算，不必让用户重选一遍。
    """
    if not card:
        return None
    if not key and not override:
        if card.get("sfx"):
            return card["sfx"]
        if not card.get("_from_choice"):
            return None
    fc = card.get("_from_choice") or {}
    moods = fc.get("moods") or ([fc["mood"]] if fc.get("mood") else [])
    return sfx_profile_for(fc.get("category", ""), moods, fc.get("channel", ""),
                           override=override, force_key=key)


def sfx_summary(profile):
    """一行说明：给终端输出、文档头与界面显示用。"""
    if not profile:
        return "未启用（旧行为：只有通用规则，不区分题材）"
    lo, hi = profile["special_ratio"]
    fams = "／".join(profile["families_zh"]) or "无"
    s = "%s｜题材族：%s｜基线 %d%%–%d%%，下限不可归零、单场戏可铺满" % (
        profile["label"], fams, round(lo * 100), round(hi * 100))
    if profile["basis"]:
        s += "；依据：" + " + ".join(profile["basis"])
    return s


def _style_keys(styles):
    """把风格偏好规整成有序列表（第一个是主风格）。"""
    if isinstance(styles, str):
        styles = [x.strip() for x in styles.replace("，", ",").split(",")]
    out = []
    for x in (styles or []):
        if x and x not in out:
            out.append(x)
    return out


LAY_KEY = {"drive": "lay", "calm": "lay_calm", "static": "lay_static"}


def _blend(md, md2, tier="drive"):
    """两个基调拼成一句：主基调定整体情绪，第二基调只补一句转折语。

    不把两段 feel 直接连起来——两个标签串并排会读成自相矛盾；叠加语是
    事先写好的一句转折，保证两段合起来仍然成立（如 黑暗 + 热血 → 激昂）。

    第二基调的叠加语按族的能量档挑一个，否则会自相矛盾：
      drive  推进族（压迫/进行）→ 「激昂」「紧迫」这类推进标签
      calm   轻织体族（松弛/悲怆）→ 「轻缓」「哀伤」这类收敛标签
      static 不推进族（神圣/空旷）→ 「肃穆」「空灵」这类静态标签
    三档是同一件事的三个力度，任一档都不会和该族自己的标签打架。
    """
    if not md2:
        return md["mod"]
    lay = md2.get(LAY_KEY.get(tier, "lay")) or md2.get("lay")
    return "%s；%s" % (md["mod"], lay)


def _style_chain(keys):
    """风格 key 列表 → 归一后的有序列表（认不出的原样留着，交给上层报错）。

    归一放在这里是为了老数据：旧 10 项 key（acoustic / kids / electronic）与
    旧中文标签都还能对上，用户在两版之间的选择不会因为升级被清零。
    认不出的**不静默丢掉**——静默丢会让用户以为选上了，实际没生效。
    """
    out = []
    for k in (keys or []):
        nk = dir_key(k) or k
        if nk and nk not in out:
            out.append(nk)
    return out


def draft_from_choice(book, channel="", category="", moods=None, styles=None, avoids=(),
                      note="", setting="", sfx_override="", grade="", music_policy=None,
                      tones=(), genre_class=""):
    """把「类型 + 基调（可两个）+ 音乐风格」组合成一张可执行的基调卡（草稿）。

    channel:  CHANNELS 的 key（male / female / any）；空串 = 没选
    category: CATEGORIES 的 key；空串 = 没选。同时用来查**大风格**
              （tone_schema.class_of：决定音乐与音效的重心比例，写进卡里给判断层）
    moods:    主基调 + 可选第二基调（章节基调 key），str 或 list；空 = 跟随分类/频道默认
    styles:   音乐风格（tone_schema.MUSIC_STYLES 的 key，有序，第一个为主，主 1 辅 2）；
              空 = 用分类默认。旧的 10 项 key 与旧中文标签会被归一，不报错
    tones:    整体基调（tone_schema.BOOK_TONES 的 key，可多个）——作品级气质，
              与章节基调是两套词；判断层拿它当「这本书整体往哪儿走」的参照
    genre_class: 大风格覆盖值（tone_schema.GENRE_CLASSES 的 key）。界面上是
              「跟随类型」+ 可手改的小下拉；空串＝按作品类型自动映射。
              不传进来，用户手改的大风格会在下一次保存时被类型默认值冲掉。
    avoids:   AVOID_OPTIONS 的 key（保留给命令行/老流程；页面上不再问）
    sfx_override: 旧版的「音效用量」覆盖（more / less / cartoon）；界面已改用 grade，
                  这里只为老卡/命令行兼容保留
    grade:    制作精度（simple / basic / advanced / full）。只记进 _from_choice 供界面回填，
              真正影响条数的是出稿时传给 precision 的 --grade；
              「精度管多少条、画像管什么味」，两者不互相覆盖

    三题全空 → 返回 None，表示**没有内容可起草**，调用方不写卡文件。
    注意：这里只描述命令行 `--from-choice` 的起草卡路径。页面 `style_picker.py` 的「跳过」
    是另一条路径（写 `skip:true / tone_mode:auto`，出稿按书名匹配 `book_tone.json`），
    两者不要混为一谈；真正「不套基调」只有出稿时显式传 `--tone off`。
    没勾的风格**不禁用**，只是低频率出现（ALT_RATIO），避免全书一个味道。
    不认识的值直接报错，不静默降级——静默降级会让用户以为选上了。

    各族 cue 现在只写**音乐情绪标签词**：族标签 + 这一章的基调标签，不再拼配器清单
    （用户 2026-11-15 明确说「弦乐四重奏 + 混合管弦 + …」这类对他是废话）。
    同时保留旧字段形状（cue / search / alt），老读取点照常工作。

    除了音乐，还会写一张**音效画像**（card["sfx"]）：类型决定特殊音效的
    用量与品类（幻想类多、写实类少、喜剧允许卡通滑稽），基调与频道再叠加。
    """
    if not book:
        raise ValueError("缺书名")
    # 基调与风格都先归一：老卡/老选择文件里存的是旧 key 或中文标签，
    # 直接比对会全部判成「不认识」，用户要在跑完十分钟后才看到报错。
    mk = [TS.mood_key(m) or m for m in _mood_keys(moods)]
    tone_keys = [t for t in (tones or []) if t in TS.BOOK_TONES]
    sk = _style_chain(_style_keys(styles))
    # 风格留空 → 按整体基调推（用户 2026-11-15「如果留空，就要通过上面的整体基调来改了」）。
    # 界面 JS 已经推好并存进 styles；这里是命令行 / 老流程的兜底，
    # 保证不经过页面时也不会退回分类默认、把用户选的整体基调丢掉。
    if not sk and tone_keys:
        sk = _style_chain([TS.style_key(s) for s in TS.tone_styles(tone_keys)])
    if not channel and not category and not mk and not sk and not tone_keys:
        return None
    if len(mk) > 2:
        raise ValueError("基调最多选两个（主 + 一个叠加），现在给了 %d 个：%s"
                         % (len(mk), "、".join(mk)))
    if channel and channel not in CHANNELS:
        raise ValueError("不认识的频道：%s（可选：%s）" % (channel, "、".join(CHANNELS)))
    if category and category not in CATEGORIES:
        raise ValueError("不认识的分类：%s（可选：%s）"
                         % (category, "、".join(CATEGORIES)))
    bad_m = [m for m in mk if m not in MOODS]
    if bad_m:
        raise ValueError("不认识的基调：%s（可选：%s）" % ("、".join(bad_m), "、".join(MOODS)))
    # 主/次重复不在这里报错：_mood_keys 已经按「先出现的留下」去重（见其说明）。
    bad_s = [d for d in sk if d not in DIRECTIONS]
    if bad_s:
        raise ValueError("不认识的音乐风格：%s（可选：%s）" % ("、".join(bad_s), "、".join(DIRECTIONS)))
    bad_a = [a for a in (avoids or []) if a not in AVOID_OPTIONS]
    if bad_a:
        raise ValueError("不认识的禁用项：%s" % "、".join(bad_a))

    cat = CATEGORIES.get(category) or {}
    ch = CHANNELS.get(channel) or {}
    cat_chs = [x for x in (cat.get("channel") or "").split(",") if x]
    if channel and cat_chs and "both" not in cat_chs and channel not in cat_chs:
        raise ValueError("分类「%s」不属于%s，请换一个（或把频道改成不区分）"
                         % (cat.get("label"), ch.get("label", channel)))

    # 基调：页面选的优先；没选就跟随分类，再不行跟频道默认
    if mk:
        mood_keys, mood_source = mk, "页面选择"
    else:
        mood_keys = [cat.get("mood") or ch.get("default_mood") or "warm"]
        mood_source = "按分类的常见调性（你没选基调）"
    md = MOODS[mood_keys[0]]
    md2 = MOODS[mood_keys[1]] if len(mood_keys) > 1 else None
    # 风格：页面选的优先；没选就用分类默认（分类表里还写着旧的 electronic /
    # acoustic / kids，过一遍 dir_key 才不会在 DIRECTIONS 上 KeyError）。
    ds = _style_chain(sk or list(cat.get("directions") or ch.get("default_directions")
                                 or MOODS[mood_keys[0]].get("directions") or ["film"]))[:3]
    if not ds:
        ds = ["film"]
    prim = DIRECTIONS[ds[0]]
    # 没勾的风格：低频变体（不禁用），最多取 3 个，避免卡无限膨胀
    alt_ds = [d for d in DIRECTIONS if d not in ds][:3]

    families = {}
    for name, _words, feel, srh, tier in _FAMILY_SPEC:
        mood_txt = _blend(md, md2, tier=tier)
        # 一段说「这一场是什么音乐情绪」，一段说「这一章整体压在哪」。
        # 不再拼配器清单：用户 2026-11-15「弦乐四重奏 + 混合管弦 + 弦乐群 +
        # 大提琴…这些对用户来说都是废话」。
        cue = "%s；%s" % (feel, mood_txt) if mood_txt else feel
        alts = []
        for d in alt_ds:
            info = DIRECTIONS[d]
            alt_feel = "%s；%s" % (feel, info["feel"])
            alts.append({
                "label": info["label"],
                "type": info["type"],
                # feel 与 cue 写同一句：渲染层读 feel，老读取点仍读 cue。
                "feel": alt_feel,
                "cue": alt_feel,
                "search": "%s %s" % (info["search"], srh),
            })
        families[name] = {
            "type": prim["type"],
            "genre": md["genre"],
            # feel 是这一族的主文案；cue 保留给「按原字段读」的老代码与对照输出。
            "feel": feel,
            "cue": cue,
            "search": "%s %s" % (prim["search"], srh),
            "alt": alts,
        }

    cat_label = cat.get("label", "")
    mood_label = md["label"] + (("／" + md2["label"]) if md2 else "")
    sfx_prof = sfx_profile_for(category, mood_keys, channel, sfx_override)
    # palette.core 是全书总谱一句话：只写音乐情绪标签词，不写编制，也不把三个风格
    # 的标签串拼成一串——那是列表，不是「一句话」。
    core = "%s；整体%s。" % (prim["feel"], md["mod"])
    if md2:
        # 第二个基调只留一句底色，不铺开——它只补转折，不换风格。
        core = core[:-1] + "，底下还压着一层「%s」。" % md2["label"]
    # 大风格：默认按作品类型自动映射，界面上手动改过的优先。
    # 只认枚举里的 key，乱传的值不进卡（防旧配置里残留的中文标签）。
    cls = (genre_class if genre_class in TS.GENRE_CLASSES
           else TS.class_of(category))
    card = {
        "match": [book],
        "status": "草稿·由作品类型与基调生成，待样章校准",
        "source": ["用户在选择页里自己定的作品类型、基调与音乐风格（不是网上标签，"
                   "也不是任何人的历史口味）"],
        "category": [cat_label] if cat_label else [],
        "genre_class": cls,
        "book_tones": list(tone_keys),
        "one_line": "",
        "tone_tags": [x for x in (cat_label, md["label"], md2["label"] if md2 else "") if x],
        "style_prefs": ds,
        "style_labels": [DIRECTIONS[d]["label"] for d in ds],
        "alt_ratio": ALT_RATIO,
        "setting": setting,
        "narration": "",
        "palette": {
            "core": core,
            # 不再写 instruments：配器是给编曲的施工说明，用户既看不懂也用不上，
            # 留着只会诱导下游再把「编制清单」拼回音乐行里。
            "avoid": [AVOID_OPTIONS[a] for a in (avoids or [])],
            "tempo_mode": md["tempo"] if not md2 else "%s（主：%s）" % (md["tempo"], md["label"]),
            "reference_direction": "以本书的类型、基调与样章评审为准；"
                                   "他人的口味档、网上简介都只作参考，不覆盖这里。",
        },
        "families": families,
        "sfx": sfx_prof,
        "music_policy": merge_music_policy(music_policy),
        "_from_choice": {
            "book": book, "channel": channel, "category": category,
            "genre_class": cls,
            "book_tones": list(tone_keys),
            "moods": mood_keys, "mood": mood_keys[0],
            "mood_source": mood_source,
            "styles": ds,
            "style_source": "页面选择" if sk else "按分类的默认风格（你没挑音乐风格）",
            "alt_ratio": ALT_RATIO,
            "avoids": list(avoids or []), "note": note,
            "sfx_override": sfx_override or "auto",
            "grade": grade or "",
            "rule": "要改方向就回到「音乐风格」页重选（会自动备份旧卡）；"
                    "样章评审只做微调。",
        },
        "_todo": "出第一章样章后，按评审处置微调各族 feel；确认后把 status 改成「已确认」。",
    }
    if note:
        card["_from_choice"]["user_note"] = note
    return card


# ---------------------------------------------------------------------------
# 5. CLI
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="书级基调卡：查看 / 对照 / 起草")
    ap.add_argument("--file", default=DEFAULT_PATH)
    ap.add_argument("--list", action="store_true", help="列出全部书卡")
    ap.add_argument("--compare", default="", help="逗号分隔的描述词，如 庄严,紧张,宁静")
    ap.add_argument("--books", default="", help="对照限定书名，逗号分隔")
    ap.add_argument("--draft", default="", help="书名：生成草稿卡骨架（从网上标签抄，需人工补）")
    ap.add_argument("--category", default="")
    ap.add_argument("--tags", default="")
    ap.add_argument("--one-line", default="")
    ap.add_argument("--from-choice", default="", help="风格选择结果 json（用户在页面上选的），据此起草卡")
    ap.add_argument("--styles", "--directions", dest="styles", default="",
                    help="音乐风格，逗号分隔、第一个是主风格，如 film,metal")
    ap.add_argument("--mood", "--moods", dest="mood", default="",
                    help="基调，可两个：dark,hot（第一个是主基调）")
    ap.add_argument("--cat", default="", help="作品类型，如 xuanhuan / kehuan / baihe（见 CATEGORIES）")
    ap.add_argument("--channel", default="",
                    help="频道：male / female / publish / kids / any")
    ap.add_argument("--avoids", default="", help="明确不要，如 organ,heroic")
    ap.add_argument("--tones", default="",
                    help="整体基调（可多个，逗号分隔），如 light_humor,adventure；"
                         "见 tone_schema.BOOK_TONES")
    ap.add_argument("--note", default="")
    ap.add_argument("--book", default="", help="书名（--from-choice 未带书名时用）")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    tone = load_tone(a.file)

    if a.from_choice or (a.styles and a.mood):
        if a.from_choice:
            with open(a.from_choice, encoding="utf-8") as f:
                ch = json.load(f)
            book = a.book or ch.get("book", "")
            chan = ch.get("channel") or ""
            cat = ch.get("category") or ""
            moods = ch.get("moods") or ([ch["mood"]] if ch.get("mood") else [])
            styles = ch.get("styles") or ch.get("directions") or None
            avoid = ch.get("avoids") or []
            note = ch.get("note") or ""
            tones = ch.get("tones") or ch.get("book_tones") or []
        else:
            book, chan, cat = a.book, a.channel, a.cat
            moods = _mood_keys(a.mood)
            styles = _style_keys(a.styles) or None
            avoid = [x.strip() for x in a.avoids.replace("，", ",").split(",") if x.strip()]
            note = a.note
            tones = [x.strip() for x in a.tones.replace("，", ",").split(",") if x.strip()]
        card = draft_from_choice(book, chan, cat, moods, styles, avoid, note, tones=tones)
        if card is None:
            print("分类和基调都没选 —— 没有内容可起草，未生成基调卡文件。")
            print("  这里说的是命令行起草卡；页面上「跳过」是另一回事："
                  "选择写进 我的基调选择.json（skip:true, tone_mode:auto），"
                  "出稿时按书名自动匹配 book_tone.json（等价于 --tone auto）。")
            print("  想强制不套基调，出稿时显式传 --tone off。")
            return
        text = json.dumps(card, ensure_ascii=False, indent=2)
        if a.out:
            with open(a.out, "w", encoding="utf-8") as f:
                f.write(text + "\n")
            print("按你的方向起草好了：" + a.out)
            print("  分类：" + (card["category"][0] if card["category"] else "未分类")
                  + "｜基调：" + MOODS[card["_from_choice"]["mood"]]["label"])
            print("  音乐风格：" + ("＋".join(card.get("style_labels") or []) or "按类型默认"))
            print("  11 个场景族已填，出样章后可在评审页继续微调。")
        else:
            print(text)
        return

    if a.draft:
        card = draft_from_meta(a.draft, a.category, a.tags, a.one_line)
        text = json.dumps(card, ensure_ascii=False, indent=2)
        if a.out:
            with open(a.out, "w", encoding="utf-8") as f:
                f.write(text + "\n")
            print("草稿卡已写入：" + a.out)
        else:
            print(text)
        return

    if a.list:
        for name, card in tone["books"].items():
            print("- " + name + "｜" + card["status"])
            print("  " + tone_header(card, name))
        return

    if a.compare:
        words = [w.strip() for w in a.compare.replace("、", ",").split(",") if w.strip()]
        books = [b.strip() for b in a.books.split(",") if b.strip()] or None
        cur = None
        for name, w, fam, cue, search in compare(tone, words, books):
            if name != cur:
                print("\n===== " + name + " =====")
                print(tone_header(tone["books"][name], name))
                cur = name
            print(f"  [{w} / {fam}] {cue}")
            if search:
                print("      找素材：" + search)
        return

    print("用法：python tone_layer.py --list | --compare 庄严,紧张,宁静 | "
          "--draft 书名 --tags 黑暗奇幻,反英雄 --out 草稿.json")


if __name__ == "__main__":
    main()
