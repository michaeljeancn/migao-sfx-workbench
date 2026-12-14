#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""角色判定用的词表与场景先验：只做数据加载，不含判定逻辑。

三份词表与场景先验原来是 Python 常量（role_rules._IDENT、role_assign.GROUP_CORE /
_PN_FEM_HINT / _PN_MALE_HINT / _PN_MASK），改一个称呼就要动代码、要重新打包。
按用户 12-13 口径固化进 JSON：认不出的词直接加数据，代码不动。

约定与 datafiles.py 一致：
    role_terms.json   ← 入库，通用词表
    role_scene.json   ← 入库，场景默认性别（只补「原文完全没提」的档）
    <名>.local.json   ← 本机增补（按书条目，不进公开仓库）

读失败一律回退内置常量：词表缺了不该让整条判定链停摆。
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))

# 内置兜底：只用最核心的一批，保证 JSON 缺失时链路仍然能跑。
_FALLBACK = {
    "identity": ("精灵", "兽人", "矮人", "吸血鬼", "管家", "侍女", "队长",
                 "将军", "伯爵", "国王", "皇帝", "王子", "公主", "教宗",
                 "主教", "祭司", "长老", "族长", "骑士", "法师", "女巫",
                 "魔女", "修士", "修女", "护卫", "卫兵", "士兵"),
    "group_core": ("士兵", "民众", "信徒", "顾客", "贵族", "狱卒", "犯人",
                   "孩子", "佣兵", "法师", "水手", "护卫", "修女", "女巫",
                   "骑士", "守卫", "卫兵", "学生", "弟子", "仆人", "侍从",
                   "市民", "村民", "观众", "宾客", "商人", "工人", "船员"),
    "gender_fem": ("她", "女性", "女子", "少女", "姑娘", "女人", "妇人",
                   "魔女", "女巫", "侍女", "小姐", "夫人", "女士"),
    "gender_male": ("他", "男性", "男子", "少年", "男人", "汉子", "老者",
                    "先生", "骑士", "修士"),
    "gender_mask": ("他妈的", "他娘的", "其他", "他人", "他们", "她们"),
    # 群体台词判据：本段引号之外出现「众人/齐声/纷纷」这类词，说明这句是一群人在说。
    # 刻意不含裸「们」：「我们/你们」在台词正文里太常见，拿去判归属会大面积误伤。
    "crowd_evidence": ("众人", "众", "群众", "人群", "大伙", "大家", "齐声",
                       "异口同声", "纷纷", "七嘴八舌", "交头接耳", "议论纷纷",
                       "窃窃私语", "喧哗", "嘈杂"),
    # 严判据：未具名主体 + 说话动词（见 role_assign._crowd_tail_unnamed）。
    "crowd_subject": ("一人", "两人", "三人", "四人", "数人", "数个", "多名",
                      "多道", "一队人", "一队", "一拨", "一群", "几个",
                      "其中一人", "其中一", "有人", "对方", "人群", "众人",
                      "各分队", "队长们", "士兵们", "队员们", "手下们"),
    "crowd_speech": ("说道", "问道", "答道", "喊道", "叫道", "应道", "吼道",
                     "笑道", "应了句", "道了句", "说", "问", "喊", "叫", "吼",
                     "应", "答", "传来", "话语", "声音"),
    "crowd_dead": ("生前", "临死", "遗言", "咽气", "断气", "最后一条信息"),
}

_CACHE = {}


def _load(name, keys=("books", "book_overrides", "places", "notes")):
    """读 JSON 并合并 <名>.local.json；任何异常都返回空 dict 交给回退。"""
    try:
        import datafiles
        return datafiles.load(os.path.join(HERE, name), keys) or {}
    except Exception:
        try:
            import json
            with open(os.path.join(HERE, name), encoding="utf-8") as f:
                return json.load(f) or {}
        except Exception:
            return {}


def terms():
    """返回 {identity/group_core/gender_fem/gender_male/gender_mask: tuple}。"""
    if "terms" in _CACHE:
        return _CACHE["terms"]
    raw = _load("role_terms.json")
    out = {}
    for k, fb in _FALLBACK.items():
        v = raw.get(k)
        if isinstance(v, list) and v:
            out[k] = tuple(str(x) for x in v if str(x).strip())
        else:
            out[k] = tuple(fb)
    _CACHE["terms"] = out
    return out


def identity():
    return set(terms()["identity"])


def group_core():
    return set(terms()["group_core"])


def gender_hints():
    t = terms()
    return t["gender_fem"], t["gender_male"], t["gender_mask"]


def crowd_words():
    """群体台词判据词表（12-14 新增，MIGAO_CROWD_SPLIT 用）。"""
    return set(terms()["crowd_evidence"])


def crowd_parts():
    """严判据的三个子表：(未具名主体, 说话动词, 死亡反证)。"""
    t = terms()
    return t["crowd_subject"], t["crowd_speech"], t["crowd_dead"]


_SELF_F_FB = ("本小姐", "老娘", "妾身", "奴家", "本宫", "哀家", "奴婢",
              "小女子", "老身", "本姑娘")
_SELF_M_FB = ("本少爷", "老夫", "本座", "本王", "本大爷", "老子", "本公子",
              "本将军", "本官", "为父", "为兄", "贫道", "贫僧")


def self_terms():
    """自称词表：(女自称, 男自称)。

    12-14 用户口径：对白里的称呼只有当它是**自称**时才构成说话人证据，
    「先生/小姐」是呼语，指向听话人，不能用。所以这里只收第一人称自称。
    """
    if "self" in _CACHE:
        return _CACHE["self"]
    raw = _load("role_terms.json")

    def _seq(k, fb):
        v = raw.get(k)
        if isinstance(v, list) and v:
            return tuple(str(x) for x in v if str(x).strip())
        return tuple(fb)

    _CACHE["self"] = (_seq("self_fem", _SELF_F_FB),
                      _seq("self_male", _SELF_M_FB))
    return _CACHE["self"]


_NONNAME_FB = {
    "min_occ": 5,
    "ratio": 0.5,
    "tail": ("的", "地", "着", "了", "过"),
    "punct": ("，", "。", "！", "？", "；", "、", "”", "："),
    "prefix": ("随着", "通过", "对于", "关于", "按照", "根据", "因为", "为了",
               "除了", "作为", "顺着", "沿着", "正在", "还在"),
    "name_bad": ("：", ":", "，", ",", "。", "；", ";", "、", "（", "）"),
    "peer_exempt": True,
}


def nonname():
    """发现层「非人名」结构判据（12-14）：{"min_occ","ratio","tail","punct",
    "prefix","name_bad","peer_exempt"}。

    字段缺失就回退内置最小集：判据缺了不该让发现层整条停摆（与 datafiles
    一致）。`peer_exempt` 为真时「专名+封号」（帕林子爵）不再走这套判据——
    状语不可能以爵位/职务结尾，这类是结构证据。
    """
    if "nonname" in _CACHE:
        return _CACHE["nonname"]
    raw = _load("role_terms.json").get("nonname")
    if not isinstance(raw, dict):
        raw = {}

    def _seq(k):
        v = raw.get(k)
        if isinstance(v, list) and v:
            return tuple(str(x) for x in v if str(x).strip())
        return tuple(_NONNAME_FB[k])

    def _num(k, lo, hi):
        try:
            v = float(raw.get(k))
        except (TypeError, ValueError):
            return _NONNAME_FB[k]
        return max(lo, min(hi, v))

    _CACHE["nonname"] = {
        "min_occ": int(_num("min_occ", 1, 1000)),
        "ratio": _num("ratio", 0.1, 1.0),
        "tail": _seq("tail"),
        "punct": _seq("punct"),
        "prefix": _seq("prefix"),
        "name_bad": _seq("name_bad"),
        "peer_exempt": bool(raw.get("peer_exempt", True)),
    }
    return _CACHE["nonname"]


def scene_data():
    if "scene" in _CACHE:
        return _CACHE["scene"]
    raw = _load("role_scene.json")
    groups = raw.get("groups") if isinstance(raw.get("groups"), dict) else {}
    win = raw.get("window")
    try:
        win = max(1, min(20, int(win)))
    except (TypeError, ValueError):
        win = 6
    _CACHE["scene"] = {"groups": groups, "window": win}
    return _CACHE["scene"]


def scene_hit(blob, genre_class=None):
    """按词表取场景族。返回 (族名, 组条目) 或 (None, None)。

    同窗口命中多个族：priority 小的优先（性别隔离类排在最前），
    同 priority 时取命中词总长更长的那个（「女浴室」优先于「浴室」）。
    组条目给了 classes 且不含当前大风格时跳过——同一个词在不同风格里
    含义不同（「寝宫」在宫斗里是女声部，在西幻里是君主寝殿）。
    """
    if not blob:
        return None, None
    best = None
    for name, g in (scene_data()["groups"] or {}).items():
        if not isinstance(g, dict):
            continue
        cls = g.get("classes")
        if cls and genre_class and genre_class not in cls:
            continue
        if cls and not genre_class:
            # 不知道是哪类书时，只认“不挑风格”的组，免得把古装规则用错书。
            continue
        hits = [w for w in (g.get("words") or ()) if w and w in blob]
        if not hits:
            continue
        score = (-int(g.get("priority") or 99), sum(len(h) for h in hits))
        if best is None or score > best[0]:
            best = (score, name, g)
    if best is None:
        return None, None
    return best[1], best[2]


def scene_window_blob(paras, ix, win=None):
    """本段 ± win 段的正文拼一起（含 blank 之外的所有段）。"""
    seq = paras or []
    if ix is None or not (0 <= ix < len(seq)):
        return ""
    win = scene_data()["window"] if win is None else win
    lo, hi = max(0, ix - win), min(len(seq), ix + win + 1)
    parts = []
    for j in range(lo, hi):
        p = seq[j] or {}
        parts.append(p.get("clean") or p.get("text") or "")
    return "".join(parts)


def selftest():
    t = terms()
    assert t["identity"] and t["group_core"], t
    sd = scene_data()
    assert sd["window"] >= 1 and isinstance(sd["groups"], dict), sd
    g, e = scene_hit("他推开女浴室的门", None)
    assert (g, e and e.get("gender")) == ("女浴室", "女"), (g, e)
    g2, e2 = scene_hit("军舰的舰桥", "modern")
    assert (g2, e2 and e2.get("gender")) == ("舰桥", "男"), (g2, e2)
    # 风格不符就不该套用
    assert scene_hit("军舰的舰桥", "cn_classic")[0] is None
    cw = crowd_words()
    assert "众人" in cw and "齐声" in cw and "们" not in cw, cw
    nn = nonname()
    assert nn["min_occ"] >= 1 and 0.1 <= nn["ratio"] <= 1.0, nn
    assert "的" in nn["tail"] and "随着" in nn["prefix"], nn
    assert "：" in nn["name_bad"] and nn["peer_exempt"], nn
    cs, cv, cd = crowd_parts()
    assert "三人" in cs and "道了句" in cv and "生前" in cd, (cs, cv, cd)
    print("role_terms selftest OK: identity=%d group=%d scene=%d crowd=%d"
          % (len(t["identity"]), len(t["group_core"]), len(sd["groups"]),
             len(cw)))


if __name__ == "__main__":
    selftest()
