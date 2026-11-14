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
            entry = daily
            entry, alt_label = _pick_alt(entry, seg, card.get("alt_ratio", 0) or 0,
                                         force_idx=(vary - 1) if vary > 0 else None)
            cue, search, _s = _cue_for(entry, text)
            return {"type": entry.get("type", "") or inherited["bgm_type"],
                    "genre": entry.get("genre", "") or inherited["bgm_genre"],
                    "cue": cue, "search": search,
                    "family": "松弛与日常", "matched": True,
                    "inherited": inherited, "strong": False, "alt": alt_label}
        return {"type": inherited["bgm_type"], "genre": inherited["bgm_genre"],
                "cue": card.get("palette", {}).get("core", ""),
                "search": "", "family": fam or "未分族", "matched": False,
                "inherited": inherited}
    entry, alt_label = _pick_alt(entry, seg, card.get("alt_ratio", 0) or 0,
                                 force_idx=(vary - 1) if vary > 0 else None)
    cue, search, strong = _cue_for(entry, text)
    return {"type": entry.get("type", "") or inherited["bgm_type"],
            "genre": entry.get("genre", "") or inherited["bgm_genre"],
            "cue": cue, "search": search,
            "family": fam, "matched": True, "inherited": inherited,
            "strong": strong, "alt": alt_label}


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
    merged["cue"] = alt.get("cue", entry.get("cue", ""))
    merged["search"] = alt.get("search", entry.get("search", ""))
    merged["type"] = alt.get("type") or entry.get("type", "")
    merged.pop("cue_when", None)
    return merged, alt.get("label", "")


# 同族第 2 段起、且该族没有 alt 变体时的织体差异句。
# 不改风格、只改织体层，让相邻同族段读起来不是同一条建议。
_VARY_PHRASES = [
    "",
    "织体再薄一层，只留骨架音与气口",
    "同一动机挪低八度，尾音拖长",
    "节奏打散成不规则断点，留白加大",
    "后面垫一层反向混响，声场更宽",
    "去掉高频，只留低频推移与颗粒",
]


def _vary_phrase(vary):
    if vary <= 0:
        return ""
    return _VARY_PHRASES[vary % len(_VARY_PHRASES)]


def _cue_for(entry, text):
    """家族 cue 的取值：降权版（默认）/ 完整版（正文命中 cue_when 的场景词）。

    cue_when 形如 {"祭坛|圣殿|祈祷": {"cue": "…", "search": "…"}} 或直接给字符串。
    键同样按正则用 re.search 匹配段首正文。
    返回 (cue, search, 是否用了完整版)。
    """
    cue = entry.get("cue", "")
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
            return (alt.get("cue", cue) or cue,
                    alt.get("search", search) or search, True)
        return alt or cue, search, True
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


def modifier_for(tone, text, limit=1):
    """按正文命中场景词，返回最多 limit 条「空间/织体」修正短语。"""
    if not text:
        return ""
    hits = []
    for pat, phrase in tone.get("scene_modifiers", {}).items():
        if pat.startswith("_"):
            continue
        if re.search(pat, text):
            hits.append(phrase)
        if len(hits) >= limit:
            break
    return "".join(hits)


# 段级环境标签 → 一句织体/空间提示。配乐段会带上它所属段落的环境标签
# （风声 / 雨声 / 海浪 / 城市 …），相邻同族段落若处在不同环境，补这句就能读起来不一样，
# 缓解「一本书只有几种音乐描述、相邻逐字重复」的问题。只在确实有可识别环境时给，
# 不强行给，避免没有信息时反而注入噪声。
ENV_HINTS = {
    "风声": "外层叠一层风声织体", "狂风": "风声拉满", "微风": "稀疏风声掠过",
    "雨声": "雨声铺底", "雨": "雨声铺底", "雷": "远雷压底",
    "海浪": "低频加一层水声厚度", "海": "水声厚度", "浪": "浪节律托着",
    "城市": "城市底噪托着", "街": "街道底噪", "火": "火声质感",
    "火焰": "火声质感", "脚步": "石质脚点", "石板": "石质脚点",
    "森林": "林间空气声", "树林": "林间空气声", "鸟": "零星鸟鸣",
    "雪": "雪地虚化高频", "马蹄": "马蹄点状", "洞穴": "洞穴干混响",
    "水": "水声厚度", "溪": "溪流点状", "虫鸣": "夜间虫鸣", "机甲": "金属机械质感",
}


def env_hint(seg):
    envs = seg.get("envs") or []
    if not envs:
        return ""
    for e in envs:
        if e in ENV_HINTS:
            return ENV_HINTS[e]
    return ""


# ---------------------------------------------------------------------------
# 正文情绪扫描（确定性、零模型）
# ---------------------------------------------------------------------------
# 为什么需要它：音乐风格（genre/role_word）由模型或规则默认给出，实测都不可靠——
# 0.6B 模型会把「惊慌失措」标成「开心」、把不同场景一律标「空旷」甚至空值；
# 规则模式匹配不到关键词时又全部落到默认「空旷」。于是相邻段同款、且与正文脱节。
# 这里直接按正文里的情绪用词判定段落真实情绪，落到基调卡已有的家族上，作为
# 渲染时的纠正。命中越靠前的规则优先（恐惧/紧张优先于松弛，避免把紧张场面判成开心）。
_PROSE_EMOTION = [
    (r"惊慌|慌乱|惊恐|恐惧|害怕|心惊|心慌|胆寒|战栗|颤抖|冷汗|毛骨悚然|不寒而栗"
     r"|骇然|恐怖|惊悚|惊骇|胆怯|心惊肉跳|魂飞魄散|腿软|头皮发麻", "恐惧", "情绪"),
    (r"紧张|凝重|紧绷|对峙|一触即发|剑拔弩张|压迫|窒息|杀意|杀机|逼视|戒备"
     r"|危险|凶险|肃杀|战栗|心悬|咬牙切齿|咬牙|发颤|发抖|哆嗦|颤声|攥紧|握紧"
     r"|心跳如鼓|屏住呼吸", "紧张", "情绪"),
    (r"愤怒|暴怒|咆哮|盛怒|怒不可遏|狂怒|怒火|杀红|勃然大怒|脸色铁青", "愤怒", "情绪"),
    (r"悲伤|悲痛|哭泣|泪水|哀伤|绝望|心碎|哽咽|落泪|凄然|怆然|哀恸"
     r"|痛不欲生|肝肠寸断", "悲伤", "情绪"),
    (r"迷茫|恍惚|失神|呆滞|发呆|呆呆|困惑|错愕|怔住|茫然|不知所措|愣住"
     r"|一头雾水|莫名其妙", "迷茫", "情绪"),
    (r"欢喜|喜悦|温暖|温馨|愉快|轻松|欢声|雀跃|舒心|开怀|欢天喜地", "开心", "情绪"),
    (r"庄严|肃穆|神圣|祈祷|圣歌|礼拜|祭坛|神殿|圣殿|弥撒|吟诵", "神圣", "氛围"),
    (r"阴森|诡秘|邪异|诡异|凶兆|不详|邪门|冷笑|阴笑|狞笑|皮笑肉不笑"
     r"|不怀好意|意味深长|轻轻一笑|淡淡一笑|似笑非笑|嘴角.{0,3}(?:勾起|上扬|翘起)",
     "诡谲", "氛围"),
    (r"荒凉|萧索|破败|废墟|荒芜|死寂|荒僻|寸草不生", "荒凉", "氛围"),
    (r"宁静|寂静|安详|平和|静谧|幽静", "宁静", "氛围"),
]

ROLE_OF_WORD = {}
for _pat, _w, _r in _PROSE_EMOTION:
    ROLE_OF_WORD.setdefault(_w, _r)


def scan_emotion(text):
    """按正文用词判段落真实情绪，返回 (role_word, role) 或 None。

    只用基调卡 family_words 里已收录的描述词，保证能落到 11 个家族之一；
    命中越靠前越优先；无明确情绪词返回 None（不猜，保留原有判断）。
    """
    if not text:
        return None
    for pat, word, role in _PROSE_EMOTION:
        if re.search(pat, text):
            return word, role
    return None


def music_line(seg, card, tone, first=False, text="", vary=0):
    """生成「（音乐起）」主体文本；card 为 None 时返回 None（调用方走原逻辑）。

    音乐行不再是三个抽象标签，而是：具体编配/织体 + 作用域 · 描述词 +
    找素材检索词；本章第一条额外附全书总谱与禁用项，让后期知道依据。
    """
    # 正文情绪优先：模型/规则给的风格常与正文脱节（惊慌→开心、不同场景→空旷）。
    # 若正文有明确情绪用词，就用它替换 role_word，落到对应家族，纠正上游误判。
    hit = scan_emotion(text)
    if hit:
        word, role = hit
        if (seg.get("role_word") or "").strip() != word:
            seg = dict(seg)
            seg["role_word"] = word
            seg["role"] = role
    r = retarget(seg, card, tone, text=text, vary=vary)
    if r is None:
        return None
    role = seg.get("role", "") or ""
    word = seg.get("role_word", "") or ""
    scope = "·".join(x for x in (role, word) if x)
    # 同一族在全本会出现很多次：按该段实际场景追加声学空间修正，
    # 并补一句段级环境（风/雨/海/城…）织体，避免「一本书只有 6 种音乐描述」、
    # 相邻同族段落逐字重复这种新的通用化。
    modifier = modifier_for(tone, text, limit=2) if r["matched"] else ""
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
    parts = ["（音乐起）：" + r["cue"] + modifier]
    if r.get("alt"):
        parts.append("〔换口味：" + r["alt"] + "〕")
    if scope:
        parts.append("（" + scope + "）")
    if not r["matched"]:
        parts.append("〔基调兜底〕")
    if r["search"]:
        parts.append("｜找素材：" + r["search"])
    if first:
        # 只给短标签，不把整段总谱塞进某一行的音乐指令里（否则会与本段
        # 的具体编配读起来像互相矛盾，例如开场轻松段却附一句「冷调……」）。
        tags = "、".join(card.get("tone_tags", [])[:3])
        styles = "、".join(card.get("style_labels", [])[:3])
        avoid = "、".join(card.get("palette", {}).get("avoid", [])[:2])
        bits = []
        if styles:
            bits.append("本书风格：" + styles)
        if tags:
            bits.append("基调：" + tags)
        if avoid:
            bits.append("少用：" + avoid)
        if bits:
            parts.append("〔" + "；".join(bits) + "〕")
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


def music_line_ctx(seg, ctx, first=False, text="", vary=0):
    """渲染器唯一入口：ctx 为 None / 无卡时返回 None，调用方据此回退原逻辑。"""
    if not ctx:
        return None
    tone, card = ctx
    if card is None:
        return None
    return music_line(seg, card, tone, first=first, text=text, vary=vary)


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
        "_todo": "6 个场景族的 cue / search 需人工填写；留空会自动降级到通用映射并标〔基调兜底〕"
    }


# ---------------------------------------------------------------------------
# 4b. 从「用户自己选的方向」起草卡
#     为什么需要这一节：口味是个人的，而且是**按书变**的。同一个人写末世和写
#     都市日常，要的声音完全不同；别人的口味档再准，也只是别人的。所以新书
#     的第一步不是套口味档，而是问用户三个问题，再把答案组合成可执行描述。
#     纯规则、离线、零算力：不猜风格，只把用户的选择展开成编配。
# ---------------------------------------------------------------------------
DIRECTIONS = {
    "film": {
        "label": "影视 / 管弦", "hint": "电影配乐、管弦乐；叙事感强，最百搭",
        "type": "交响乐", "search": "cinematic",
        "instruments": ["弦乐群", "铜管", "木管", "定音鼓"],
        "texture": "分段进入的长线条，主题动机可辨",
    },
    "classical": {
        "label": "古典 / 室内乐", "hint": "弦乐四重奏、钢琴、木管；克制、耐听",
        "type": "弦乐", "search": "classical",
        "instruments": ["弦乐四重奏", "大提琴", "室内钢琴", "木管"],
        "texture": "声部对话、动机发展，不靠音效堆叠",
    },
    "jazz": {
        "label": "爵士 / 布鲁斯", "hint": "冷爵士、暗色萨克斯、慢布鲁斯；适合悬疑与都市",
        "type": "爵士", "search": "jazz",
        "instruments": ["低音提琴", "弱音小号", "电钢琴", "刷鼓"],
        "texture": "松散律动、留白即兴，和声偏暗",
    },
    "world": {
        "label": "世界 / 民族", "hint": "手鼓、笛、拨弦、人声吟唱；给地域与年代感",
        "type": "世界民族", "search": "ethnic",
        "instruments": ["手鼓", "笛", "拨弦", "人声吟唱"],
        "texture": "循环节奏与口头传统式旋律，音色粗粝",
    },
    "metal": {
        "label": "金属 / 核", "hint": "失真吉他、双踩、breakdown；适合战斗与爆点",
        "type": "摇滚", "search": "metal",
        "instruments": ["失真吉他", "低音贝斯", "双踩鼓", "采样人声"],
        "texture": "riff 推进与 breakdown，重音成块",
    },
    "pop": {
        "label": "流行 / R&B / Hiphop", "hint": "鼓机、贝斯、键盘和声；适合都市、青春、日常",
        "type": "流行", "search": "rnb",
        "instruments": ["鼓机", "贝斯", "键盘", "和声人声"],
        "texture": "循环律动与副歌式段落，hook 清晰",
    },
    "electronic": {
        "label": "电子 / 氛围", "hint": "合成器持续音、暗色氛围；科幻、悬疑、末世常用",
        "type": "电子", "search": "ambient",
        "instruments": ["合成器持续音", "低频嗡鸣", "颗粒噪声", "失真采样"],
        "texture": "层叠持续音与颗粒音色，节拍可无",
    },
    "acoustic": {
        "label": "器乐独奏 / 民谣", "hint": "一把吉他、一架钢琴；亲密、低成本、不抢戏",
        "type": "民谣吉他", "search": "acoustic",
        "instruments": ["木吉他", "钢琴", "口琴", "手风琴"],
        "texture": "单件乐器为主，织体稀疏、呼吸感强",
    },
    "kids": {
        "label": "童趣 / 轻巧", "hint": "木琴、马林巴、玩具钢琴、轻打击；明亮、不用低频压迫",
        "type": "打击乐", "search": "kids",
        "instruments": ["马林巴", "木琴", "玩具钢琴", "轻打击"],
        "texture": "短小重复的动机，音色明亮、不用低频压迫",
    },
    "game": {
        "label": "游戏原声 / 史诗混合", "hint": "管弦＋合成器＋战鼓；适合副本、战斗、世界观展开",
        "type": "环境音景", "search": "epic",
        "instruments": ["混合管弦", "战鼓", "合成器", "合唱人声"],
        "texture": "分层的循环段落，可无缝进战斗",
    },
}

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
}

# 基调：网文读者用来描述「这本书读起来什么感觉」的词，7 个足够覆盖常见类型。# 每个基调只改三件事：和声冷暖、织体密疏、节奏推进——不改书级风格。
# 一本书常常**同时是两个基调**（比如「黑暗热血」「温情轻松」），所以主基调外可再叠一个：
# 主基调决定和声与节奏，第二基调只补一句「lay」（叠加语），避免两套描述互相打架。
MOODS = {
    "hot": {"label": "热血", "hint": "往上冲、要燃、有推进感",
            "genre": "热血", "mod": "上行线条与推进节奏，重音有力、少留白",
            "lay": "但推力明确，重音成块、一直往前顶",
            "lay_static": "低频脉冲压在底下，重音不落在表面，只在转折处顶一下",
            "lay_calm": "但节奏收着，只留一点向前的意思",
            "directions": ["game", "film"],
            "tempo": "中快，100–130，节拍明确"},
    "dark": {"label": "黑暗", "hint": "压抑、冷、不给你喘息",
             "genre": "黑暗", "mod": "暗色和声与低频压迫，去装饰、去明亮",
             "lay": "但整体压暗，去装饰、去明亮",
             "lay_static": "底色再压暗一层，去装饰、去明亮",
             "lay_calm": "但底色压暗，去装饰、去明亮",
             "directions": ["electronic", "film"],
             "tempo": "慢，60–70，小调或无明显调性"},
    "light": {"label": "轻松", "hint": "幽默、日常、读着不累",
              "genre": "轻快", "mod": "轻织体、跳跃节奏，允许俏皮与短促停顿",
              "lay": "但织体轻、留白多，不压人",
              "lay_static": "但更轻，留白多、不压人",
              "lay_calm": "但更轻，留白多、不压人",
              "directions": ["pop", "acoustic"],
              "tempo": "中速，90–120，节奏有弹性"},
    "warm": {"label": "温情", "hint": "暖、克制、有人味",
             "genre": "温暖", "mod": "暖色音色、中等动态、不压迫",
             "lay": "但音色偏暖，动态收窄、不逼人",
             "lay_static": "音色再暖一点，动态更窄",
             "lay_calm": "但音色偏暖，动态更窄",
             "directions": ["acoustic", "jazz"],
             "tempo": "中速，80–100，节拍稳定"},
    "tragic": {"label": "悲壮", "hint": "沉重、牺牲、大时代",
               "genre": "悲壮", "mod": "宽动态与下行线条，大编制但克制铺陈",
               "lay": "但线条下行、编制大而克制",
               "lay_static": "线条再往下沉一点，编制大而克制",
               "lay_calm": "但线条往下沉，编制大而克制",
               "directions": ["film", "classical"],
               "tempo": "中慢，60–85，长句、大口径呼吸"},
    "weird": {"label": "诡谲", "hint": "怪、不安、说不出的错位",
              "genre": "诡谲", "mod": "错位节拍与不谐和音程，刻意不解决",
              "lay": "但节拍错位、和声刻意不解决",
              "lay_static": "和声刻意不解决，留一点错位感",
              "lay_calm": "但和声不解决，留一点错位感",
              "directions": ["electronic", "jazz"],
              "tempo": "不规则、可变速，刻意错拍"},
    "airy": {"label": "空灵", "hint": "通透、稀薄、出世",
             "genre": "空灵", "mod": "高频泛音、极轻动态、大量留白",
             "lay": "但高频泛音多、空间拉得很大",
             "lay_static": "泛音再多一点，空间更大",
             "lay_calm": "但泛音多、空间大",
             "directions": ["world", "acoustic"],
             "tempo": "极慢或无明显节拍"},
    "comic": {"label": "滑稽", "hint": "好笑、夸张、允许卡通音效",
              "genre": "诙谐", "mod": "轻巧断奏与俏皮音色，留出笑点停顿、允许滑音",
              "lay": "但织体更碎、停顿更多，笑点让位给音效",
              "lay_static": "更碎更轻，停顿多、几乎不铺底",
              "lay_calm": "但织体更碎、停顿更多",
              "directions": ["jazz", "pop"],
              "tempo": "中速，100–120，断奏多、可突然停顿"},
}

# 风格偏好里「其他类型偶尔出现」的比例：没勾的类型不是禁掉，只是少出现。
# 0.18 ≈ 每 5–6 条音乐里有 1 条换口味，够避免全书一个味，又不会跑偏。
ALT_RATIO = 0.18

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

# 六个场景族：只写「这一段要干什么」（织体/密度/推进），**不写混响与远近**——
# 空间感由通用层 scene_modifiers 按正文场景词补（教堂→石质长混响、实验室→近场干声），
# 卡里再写一遍就会出现「石质长混响…近场干声」这种自相矛盾的两句话。
# 最后一列是能量档（drive / calm / static）：第二基调的叠加语按档取词，
# 否则「不推进」和「一直往前顶」会同时出现在一句话里。
_FAMILY_SPEC = [
    ("仪式与神圣", ["庄严", "神圣", "隆重", "吟唱"],
     "持续低音托底与长音人声，垂直和声、不推进", "ritual", "static"),
    ("恐惧", ["恐惧", "惊骇", "毛骨悚然"],
     "骤然切入的不谐和音与心跳式低频脉冲，短残响、直接给惊吓点", "horror", "drive"),
    ("压迫与紧张", ["压抑", "紧张", "窒息", "对峙", "杀意", "危险"],
     "低频脉冲与不谐和音程，呼吸式起伏、无明确调性，声音贴耳", "tension", "drive"),
    ("诡谲", ["诡谲", "诡异", "阴森", "邪异", "神秘"],
     "颗粒化噪点与反向混响，音高游移，像有东西在暗处听", "eerie", "static"),
    ("悲怆", ["悲愤", "悲伤", "决绝", "凄然"],
     "单声部下行走句，长残响，留白多于音", "sad", "calm"),
    ("荒凉", ["萧索", "荒凉", "废墟", "死寂"],
     "风蚀底噪与长残响，几乎无音高内容，留白压倒一切", "desolate", "static"),
    ("松弛与日常", ["热闹", "宁静", "温馨"],
     "轻织体与可辨识的短旋律，节拍稳", "calm", "calm"),
    ("轻快与诙谐", ["开心", "释然", "狂喜", "爱意"],
     "短句拨奏与木管点缀，节奏轻跳、略带干冷反讽", "playful", "drive"),
    ("空旷与空灵", ["空旷", "空灵"],
     "稀疏点状音与长尾，大空间、无节拍", "space", "static"),
    ("迷茫与恍惚", ["迷茫", "恍惚", "失神"],
     "单音点落与延音踏板，音与音之间大片空白、无和声推进", "adrift", "static"),
    ("进行与冲突", ["愤怒", "演奏", "播放", "环境音源"],
     "有节拍的推进织体，重音清晰、与动作同步", "action", "drive"),
]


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
    """两个基调拼成一句：主基调定和声与节奏，第二基调只补一句转折语。

    不把两段 mod 直接连起来——「暗色和声…」+「上行线条…」会读成自相矛盾；
    叠加语是事先写好的一句转折，保证两句话合起来仍然成立（黑暗热血 = 压着往前顶）。

    第二基调的叠加语按族的能量档挑一句，否则会自相矛盾：
      drive  推进族（压迫/进行）→ 「但推力明确，重音成块、一直往前顶」
      calm   轻织体族（松弛/悲怆）→ 「但节奏收着，只留一点向前的意思」
      static 不推进族（神圣/空旷）→ 「低频脉冲压在底下，重音不落在表面」
    三句话是同一件事的三个力度，任一档都不会和该族自己的织体打架。
    """
    if not md2:
        return md["mod"]
    lay = md2.get(LAY_KEY.get(tier, "lay")) or md2.get("lay")
    return "%s；%s" % (md["mod"], lay)


def _instrument_pool(ds):
    """按方向交替取乐器，保证混搭时每个方向都露脸（否则排后面的一个都用不上）。"""
    pools = [DIRECTIONS[d]["instruments"] for d in ds]
    out, i = [], 0
    while len(out) < 6 and any(i < len(p) for p in pools):
        for p in pools:
            if i < len(p) and p[i] not in out and len(out) < 6:
                out.append(p[i])
        i += 1
    return out


def draft_from_choice(book, channel="", category="", moods=None, styles=None, avoids=(),
                      note="", setting="", sfx_override="", grade=""):
    """把「类型 + 基调（可两个）+ 音乐风格」组合成一张可执行的基调卡（草稿）。

    channel:  CHANNELS 的 key（male / female / any）；空串 = 没选
    category: CATEGORIES 的 key；空串 = 没选
    moods:    主基调 + 可选第二基调（MOODS 的 key），str 或 list；空 = 跟随分类/频道默认
    styles:   音乐风格偏好（DIRECTIONS 的 key，有序，第一个为主）；空 = 用分类默认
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

    除了音乐，还会写一张**音效画像**（card["sfx"]）：类型决定特殊音效的
    用量与品类（幻想类多、写实类少、喜剧允许卡通滑稽），基调与频道再叠加。
    """
    if not book:
        raise ValueError("缺书名")
    mk = _mood_keys(moods)
    sk = _style_keys(styles)
    if not channel and not category and not mk and not sk:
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
    # 风格：页面选的优先；没选就用分类默认
    ds = sk or list(cat.get("directions") or ch.get("default_directions")
                    or MOODS[mood_keys[0]].get("directions") or ["film"])
    if len(ds) > 3:
        ds = ds[:3]
    prim = DIRECTIONS[ds[0]]
    # 没勾的风格：低频变体（不禁用），最多取 3 个，避免卡无限膨胀
    alt_ds = [d for d in DIRECTIONS if d not in ds][:3]

    instruments = _instrument_pool(ds)
    head = " + ".join(instruments[:4])
    if len(ds) > 1:
        head += "（%s混搭）" % "／".join(DIRECTIONS[d]["label"] for d in ds)
    labels = "、".join(DIRECTIONS[d]["label"] for d in ds)

    families = {}
    for name, _words, texture, srh, tier in _FAMILY_SPEC:
        mood_txt = _blend(md, md2, tier=tier)
        # 族的纹理是「这一段要干什么」，不能被第二方向的整体纹理盖掉；
        # 混搭只体现在乐器编制上，不拼贴两套织体。
        alts = []
        for d in alt_ds:
            info = DIRECTIONS[d]
            alts.append({
                "label": info["label"],
                "type": info["type"],
                "cue": "%s：%s；%s" % (" + ".join(info["instruments"][:3]), texture, mood_txt),
                "search": "%s %s" % (info["search"], srh),
            })
        families[name] = {
            "type": prim["type"],
            "genre": md["genre"],
            "cue": "%s：%s；%s" % (head, texture, mood_txt),
            "search": "%s %s" % (prim["search"], srh),
            "alt": alts,
        }

    cat_label = cat.get("label", "")
    mood_label = md["label"] + (("／" + md2["label"]) if md2 else "")
    sfx_prof = sfx_profile_for(category, mood_keys, channel, sfx_override)
    core = "%s%s为底，%s；整体%s。" % (
        ("%s类；" % cat_label) if cat_label else "",
        labels,
        "／".join(DIRECTIONS[d]["texture"] for d in ds) if len(ds) > 1
        else DIRECTIONS[ds[0]]["texture"], mood_label)
    card = {
        "match": [book],
        "status": "草稿·由作品类型与基调生成，待样章校准",
        "source": ["用户在选择页里自己定的作品类型、基调与音乐风格（不是网上标签，"
                   "也不是任何人的历史口味）"],
        "category": [cat_label] if cat_label else [],
        "one_line": "",
        "tone_tags": [x for x in (cat_label, md["label"], md2["label"] if md2 else "") if x],
        "style_prefs": ds,
        "style_labels": [DIRECTIONS[d]["label"] for d in ds],
        "alt_ratio": ALT_RATIO,
        "setting": setting,
        "narration": "",
        "palette": {
            "core": core,
            "instruments": instruments,
            "avoid": [AVOID_OPTIONS[a] for a in (avoids or [])],
            "tempo_mode": md["tempo"] if not md2 else "%s（主：%s）" % (md["tempo"], md["label"]),
            "reference_direction": "以本书的类型、基调与样章评审为准；"
                                   "他人的口味档、网上简介都只作参考，不覆盖这里。",
        },
        "families": families,
        "sfx": sfx_prof,
        "_from_choice": {
            "book": book, "channel": channel, "category": category,
            "moods": mood_keys, "mood": mood_keys[0],
            "mood_source": mood_source,
            "styles": ds,
            "style_source": "页面选择" if sk else "按分类的默认编制（你没挑音乐风格）",
            "alt_ratio": ALT_RATIO,
            "avoids": list(avoids or []), "note": note,
            "sfx_override": sfx_override or "auto",
            "grade": grade or "",
            "rule": "要改方向就回到「音乐风格」页重选（会自动备份旧卡）；"
                    "样章评审只做微调。",
        },
        "_todo": "出第一章样章后，按评审处置微调各族 cue；确认后把 status 改成「已确认」。",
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
            avoids = ch.get("avoids") or []
            note = ch.get("note") or ""
        else:
            book, chan, cat = a.book, a.channel, a.cat
            moods = _mood_keys(a.mood)
            styles = _style_keys(a.styles) or None
            avoids = [x.strip() for x in a.avoids.replace("，", ",").split(",") if x.strip()]
            note = a.note
        card = draft_from_choice(book, chan, cat, moods, styles, avoids, note)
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
            print("  编制：" + " + ".join(card["palette"]["instruments"][:4]))
            print("  6 个场景族已填，出样章后可在评审页继续微调。")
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
