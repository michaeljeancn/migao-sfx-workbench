#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""精度档位层（grade）：把「全量候选」按档位配额编排成提示稿插入计划。

用户约定（2026-11-11）：
  * **场景搭建**：用若干音效组成「完整的环境 + 氛围」，只在场景开头响一次。
    它不是一条单点音效，而是一组叠加音效；组内单个音效数量决定铺底的厚度。
  * **音效组合**：一个复杂动作、或一串连续动作的音效整合到一条提示里；
    **用叠加的单个音效数量来确定复杂程度**。
  * 「音效 N 个」= N 条（音效…）提示行（含场景搭建组与音效组合套，
    因为它们本身也是音效提示行）；组内／套内的具体声叫「叠加音效」，
    用来衡量场景铺底厚度与动作复杂度，不重复计入「音效条数」。

四档（本模块只自动产出前三档；完整版不强制数量、偏艺术化，需人工/影视后期，
这里仅给出「全量候选起点」）：
  简配：场景搭建 0 组 / 音乐 2-3 首(40-60%) / 音效 2-4 条 / 组合 0 套
  中配：场景搭建 1-2 组 / 音乐 3-4 首(60-80%) / 音效 6-10 条 / 组合 0 套
  精配：场景搭建 2-3 组 / 音乐 5 首左右(≥80%) / 音效 ≥10 条 /
        组合 1-3 套，每套叠加音效 ≥3 个

输入：parse_script_docx 的一章 + 0.6B 配乐成品段（可为空）+ 按书配置
输出：与 render_docx.build_plan 同构的 (before, after, stats)

纯标准库、零算力、不占显卡、不训练；配乐缺失时用既有规则层
（local_analyze._rule_tag / _ROLE_HEURISTIC）确定性补位并标注〔规则层配乐〕。

v5：可选 tone=(tone_dict, card) —— 书级基调层（tone_layer.py），把同一描述词
按书重映射成专属编配/织体/检索词；不传时音乐行与 v4 逐字节一致。
"""
import itertools
import re

import judge
import local_analyze
import scene_bed
import sfx_events
import sound_source
import tone_layer

# ---------------------------------------------------------------------------
# 1. 档位配额表
#    sfx_lines  = 单点音效提示行的条数区间（None 表示不设上限＝全量）
#    scene_builds / combos / music_tracks = 组／套／首的区间
#    coverage = 配乐覆盖度区间（配乐段行数 / 本章正文行数）
# ---------------------------------------------------------------------------
GRADES = {
    "simple": {
        "name": "简易版（简配）",
        # short / hint 只给界面与日志用：下拉必须短，解释放下面一行。
        # 数字是「成品 8–10 分钟」的参考量，不是硬闸门（见 GRADE_NOTE）。
        "short": "简配",
        "label": "简配（简易版）",
        "hint": "场景搭建 0 组 · 音乐 2–3 首（覆盖 40–60%）· 音效 2–4 条 · 无音效组合",
        "scene_builds": (0, 0),
        "sfx_lines": (2, 4), "sfx_target": 3, "sounds_per_line": 1,
        "combos": (0, 0), "combo_min_sounds": 3,
        "music_tracks": (2, 3), "music_target": 3, "coverage": (0.40, 0.60),
    },
    "basic": {
        "name": "基础版（中配）",
        "short": "中配",
        "label": "中配（基础版）",
        "hint": "场景搭建 1–2 组 · 音乐 3–4 首（覆盖 60–80%）· 音效 6–10 条 · 无音效组合",
        "scene_builds": (1, 2),
        "sfx_lines": (6, 10), "sfx_target": 6, "sounds_per_line": 2,
        "combos": (0, 0), "combo_min_sounds": 3,
        "music_tracks": (3, 4), "music_target": 4, "coverage": (0.60, 0.80),
    },
    "advanced": {
        "name": "进阶版（精配／高配）",
        "short": "精配",
        "label": "精配（进阶版／高配）",
        "hint": "场景搭建 2–3 组 · 音乐 5 首左右（覆盖 80% 以上）· 音效 10 条以上 · "
                "音效组合 1–3 套（每套至少 3 个叠加音效）",
        "scene_builds": (2, 3),
        "sfx_lines": (10, None), "sfx_target": None, "sounds_per_line": None,
        "combos": (1, 3), "combo_min_sounds": 3,
        "music_tracks": (4, 6), "music_target": 5, "coverage": (0.80, 1.00),
    },
    "full": {
        "name": "完整版（人工／影视后期，不强制数量）",
        "short": "完整版",
        "label": "完整版（影视后期级）",
        "hint": "不设数量上限：按剧情实际需要配置，场景贴近现实、角色的每个互动动作都有动效，"
                "特殊效果主动构思，音乐放在合适的位置。偏影视后期，条数会远多于常规范畴，需人工取舍",
        "unlimited": True,
        "scene_builds": (0, None),
        "sfx_lines": (0, None), "sfx_target": None, "sounds_per_line": None,
        "combos": (0, None), "combo_min_sounds": 3,
        "music_tracks": (0, None), "music_target": None, "coverage": (0.0, 1.00),
    },
}

# 界面与手册共用的一句话：数字是参考量，不是闸门。
GRADE_NOTE = "数量按成品 8–10 分钟估算，是参考值不是硬限制：单场戏可以铺满，全书均值回到档位区间即可。"

GRADE_ALIASES = {"简配": "simple", "简易版": "simple", "中配": "basic", "基础版": "basic",
                 "精配": "advanced", "高配": "advanced", "进阶版": "advanced",
                 "完整版": "full"}

GRADE_ORDER = ("simple", "basic", "advanced", "full")


def grade_short(name):
    """把档位 key／中文别名／全名都归一成界面用的短名；认不出就回「精配」。"""
    key = GRADE_ALIASES.get(name, name)
    if key not in GRADES:
        return GRADES["advanced"]["short"]
    return GRADES[key].get("short") or GRADES[key]["name"]


def grade_options():
    """界面下拉的四档：[{k, label, hint}]，顺序固定从简到全。

    label 是显式写的短名，不从 name 里裁字——裁字符串在「进阶版（精配／高配）」
    这种带两个括号的写法上会拼出错字。
    """
    out = []
    for k in GRADE_ORDER:
        g = GRADES[k]
        out.append({"k": k, "label": g.get("label") or g.get("short") or g["name"],
                    "short": g.get("short") or g["name"],
                    "hint": g.get("hint", "")})
    return out


def grade_key(name):
    key = GRADE_ALIASES.get(name, name)
    if key not in GRADES:
        raise ValueError(f"未知档位 {name!r}，可选：{', '.join(GRADES)}")
    return key


def grade_with_profile(g, profile):
    """按音效画像微调档位配额：只动简配／中配的目标与上限。

    为什么只动这两档：精配/完整版是「全量候选起点」，砍条数是人工的艺术取舍，
    不该由类型分类替他决定。简配/中配是「粗配交付」，条数本来就由档位拍板，
    这时类型才有资格说话——幻想类需要更多音效点，写实类给多了反而假。
    """
    if not profile or g.get("unlimited") or g.get("sfx_target") is None:
        return g
    d = float(profile.get("density", 1.0))
    tgt = max(1, int(round(g["sfx_target"] * d)))
    lo, hi = g["sfx_lines"]
    new_hi = None if hi is None else max(tgt, int(round(hi * d)))
    return dict(g, sfx_target=tgt, sfx_lines=(lo, new_hi),
                _profile=profile.get("label", ""))


def _pref_of(profile):
    """类别偏好分：正数＝多用，负数＝少用。没有画像就不加分（零回归）。

    narrative（影视化叙事）在三档里都是正分：写实书的特殊音效几乎全靠它
    ——转场、内心、主观听觉。如果对写实类把「特殊」一律压负分，
    就会把它压低到 0%，那正是错的。
    """
    if not profile:
        return {}
    key = profile.get("key")
    if key == "fantastic":
        return {"magic": 2, "tech": 2, "creature": 2, "space": 2, "uncanny": 2,
                "narrative": 1, "cartoon": 1, "real": 0}
    if key == "grounded":
        return {"real": 1, "narrative": 2, "magic": -1, "tech": -1, "creature": -1,
                "space": -1, "uncanny": -1, "cartoon": -2}
    return {"real": 1, "narrative": 1, "magic": 0, "tech": 1, "creature": 0,
            "space": 0, "uncanny": 1, "cartoon": 0}


def pref_score(sounds, profile):
    pref = _pref_of(profile)
    if not pref:
        return 0
    return sum(pref.get(sfx_events.sound_class(s), 0) for s in sounds or [])


# ---------------------------------------------------------------------------
# 2. 显著性：档位降级时优先保留「听得见、推动情节」的音效
# ---------------------------------------------------------------------------
_LOUD = re.compile(
    r"枪|爆炸|惨叫|嘶喊|尖叫|惊呼|撞击|碎裂|碎片|火焰|喷涌|能量|符文|拖行|"
    r"哀鸣|出鞘|交击|涟漪|机械|电子|碎石|卷闸门|无线电|轰|震|沸腾|龙套|"
    r"倒计时|门轴|关门|点燃|嵌入|血肉")
_QUIET = re.compile(r"底噪|回声|余韵|轻响|微响|空气|摩擦|轻摆|轻微|寂静|嗡鸣|掠过|气流")


def salience(sound):
    if _LOUD.search(sound):
        return 2
    if _QUIET.search(sound):
        return 0
    return 1


# ---------------------------------------------------------------------------
# 3. 全量候选
# ---------------------------------------------------------------------------
# 同章同一个声音最多标几处：连续同声是真实的（脚步一路走），但同一章里
# 同一个声音出现十几次只是重复，没有信息量。
# 注意：过去把第 254 章 22 条「龙」当成 0.6B 后段塌缩，是误判——
# 真正原因是规则层把名词当音效（见 sound_source.py），现已从源头修掉。
MD_SFX_REPEAT = 3


def merge_md_events(events, md_sfx, start, end, repeat=MD_SFX_REPEAT, text_at=None):
    """【当前不参与出稿，仅供对照分析】

    11-14 曾用它把建议文档的音效表并进成品，实测是降级：md 的音效表由规则层
    产出（local_analyze 的裸词映射，narrow 模式下小模型只挑音乐描述词、从不判断
    有没有声音），而且没有成品这层的人声归属。于是「战斗中」→ 厮杀、
    「嘲笑金钱」→ 笑、「骷髅的笑声」→ 笑 这些都会被搬进 Word，而这三种情况
    出稿时的 detect_events 一条都不会报。

    留在库里是因为它仍是比对「md 说法 vs 出稿规则」差异的工具，
    但 render_docx / review_harness 已不再调用。要用请显式传参，别接回默认路径。

    返回 (events, from_md_lines, dropped_repeat, dropped_noun)。
    """
    if not md_sfx:
        return events, 0, 0, 0
    out, seen, dropped, nounless = {}, {}, 0, 0
    for ln in sorted(md_sfx):
        if not (start <= ln <= end):
            continue
        text = (text_at or {}).get(ln, "")
        cands = []
        for s in md_sfx[ln]:
            if not s:
                continue
            ss = sound_source.resolve(s, text) if text_at else None
            if ss is None:                      # 不是声源：本身就是声音
                if text_at and sound_source.blocked_out(s, text):
                    nounless += 1
                    continue
                cands.append(s)
                continue
            if not ss:
                nounless += 1                   # 有声源、没发声动作 → 不出声
                continue
            cands.extend(ss)
        ss = []
        for s in cands:
            n = seen.get(s, 0)
            if n >= repeat:
                dropped += 1
                continue
            seen[s] = n + 1
            if s not in ss:
                ss.append(s)
        if ss:
            out[ln] = {"sounds": ss, "evidence": [{"from": "md"}],
                       "classes": [sound_source.class_of(s) or sfx_events.sound_class(s)
                                   for s in ss],
                       "from_md": True}
    n_md = len(out)
    for ln, ev in (events or {}).items():
        if ln not in out:
            out[ln] = ev
    return out, n_md, dropped, nounless


def inventory(chapter, bgms, cfg, g, sfx_families=None):
    paras = chapter["paragraphs"]
    scenes = sfx_events.detect_scenes(paras, cfg)
    if g.get("unlimited"):
        events = sfx_events.detect_events(paras, chapter["cast"], cfg,
                                          dedup_window=0, max_sounds=99, scenes=scenes,
                                          sfx_families=sfx_families)
    else:
        events = sfx_events.detect_events(paras, chapter["cast"], cfg,
                                          dedup_window=3, max_sounds=5, scenes=scenes,
                                          sfx_families=sfx_families)
    start = chapter["line"]
    end = paras[-1]["line"] if paras else start
    return {
        "paras": paras, "scenes": scenes, "events": events,
        "start": start, "end": end, "span": max(1, end - start + 1),
        "bgms": [dict(b, source="md") for b in bgms if start <= b["start"] <= end],
    }



# ---------------------------------------------------------------------------
# 4. 场景搭建：优先开场场景 + 明确转场后的新场景，其余按行序补足
# ---------------------------------------------------------------------------
def choose_scene_builds(scenes, lo, hi):
    if hi == 0 or not scenes:
        return []
    # 只覆盖 1–2 行的段不值得单独搭一组环境声（它的行已并给前一段），
    # 但它的转场标记照旧保留——由 build_graded_plan 的 (a) 统一标。
    usable = [s for s in scenes if s.get("build_ok", True)]
    if not usable:
        return []
    ordered = [usable[0]]
    ordered += [s for s in usable[1:] if s["transition"]]
    ordered += [s for s in usable[1:] if s not in ordered]
    return ordered[:hi if hi is not None else len(ordered)]


# ---------------------------------------------------------------------------
# 5. 音效组合：复杂动作（单行 ≥3 声）或连续动作（相邻若干行合并）
# ---------------------------------------------------------------------------
def combo_clusters(events, skip_lines, gap=4, max_span=8, max_sounds=6):
    clusters, cur = [], []

    def flush():
        nonlocal cur
        if cur:
            sounds = []
            for x in cur:
                for s in events[x]["sounds"]:
                    if s not in sounds:
                        sounds.append(s)
            clusters.append({"lines": list(cur), "line": cur[0], "sounds": sounds})
            cur = []

    def merged(lines):
        acc = []
        for x in lines:
            for s in events[x]["sounds"]:
                if s not in acc:
                    acc.append(s)
        return acc

    for ln in sorted(events):
        if ln in skip_lines:
            flush()
            continue
        if cur and (ln - cur[-1] > gap or ln - cur[0] > max_span):
            flush()
        # 累加后若超过一套的合理规模，先把前面的连续动作收成一套，
        # 当前这行单独起一套（保留「单行复杂动作」这种最理想的组合）。
        if cur and len(merged(cur + [ln])) > max_sounds:
            flush()
        cur.append(ln)
    flush()
    return clusters


def choose_combos(clusters, lo, hi, min_sounds, events=None, skip_lines=None):
    """候选 = 连续动作簇 + 「单行复杂动作」（一行本身叠了 ≥N 个音效）。

    贪心挑不重叠的候选，按叠加音效数量降序 —— 复杂度由「单个音效的数量」定。
    lo 下限由上层配额守卫兜底（短章允许少选几套以保住音效条数）。
    """
    cands = list(clusters)
    if events:
        for ln, v in events.items():
            if ln in (skip_lines or set()) or len(v["sounds"]) < min_sounds:
                continue
            cands.append({"lines": [ln], "line": ln, "sounds": list(v["sounds"])})
    ok = [c for c in cands if len(c["sounds"]) >= min_sounds]
    ok.sort(key=lambda c: (-len(c["sounds"]), len(c["lines"]), c["line"]))
    n = hi if hi is not None else len(ok)
    picked, used = [], set()
    for c in ok:
        if any(ln in used for ln in c["lines"]):
            continue
        picked.append(c)
        used.update(c["lines"])
        if len(picked) >= n:
            break
    return picked[:n]


# ---------------------------------------------------------------------------
# 6. 单点音效：按章均匀分桶，每桶挑最显著的一条（保证降级后仍铺满全章）
# ---------------------------------------------------------------------------
def choose_singles(events, excluded, target, sounds_per_line, start, span, hi, profile=None):
    pool = [ln for ln in sorted(events) if ln not in excluded]
    if target is None:                       # 精配／完整版＝全量
        return [(ln, _trim(events[ln]["sounds"], sounds_per_line, profile)) for ln in pool]
    n = min(target, hi if hi is not None else 99, len(pool))
    if n <= 0:
        return []
    picked = []
    for i in range(n):
        b0 = start + span * i // n
        b1 = start + span * (i + 1) // n
        cand = [ln for ln in pool if b0 <= ln < b1 and ln not in picked]
        if not cand:
            cand = [ln for ln in pool if ln not in picked]
        if not cand:
            break
        best = max(cand, key=lambda ln: (
            sum(salience(s) for s in events[ln]["sounds"])
            + pref_score(events[ln]["sounds"], profile),
            len(events[ln]["sounds"]), -ln))
        picked.append(best)
    # 分桶命中不足时，用剩余最显著的行补齐
    if len(picked) < n:
        rest = [ln for ln in pool if ln not in picked]
        rest.sort(key=lambda ln: (-(sum(salience(s) for s in events[ln]["sounds"])
                                    + pref_score(events[ln]["sounds"], profile)), ln))
        picked += rest[:n - len(picked)]
    return [(ln, _trim(events[ln]["sounds"], sounds_per_line, profile))
            for ln in sorted(picked)]


def _trim(sounds, limit, profile=None):
    if not limit:
        return list(sounds)
    pref = _pref_of(profile)
    return sorted(sounds, key=lambda s: -(salience(s)
                                          + (pref.get(sfx_events.sound_class(s), 0)
                                             if pref else 0)))[:limit]


# ---------------------------------------------------------------------------
# 7. 配乐：优先复用 0.6B 成品段；无成品时用规则层确定性补位
# ---------------------------------------------------------------------------
_MODERN_HEURISTIC = [
    ("枪", ["情绪", "紧张", "电子", "紧张"]),
    ("爆炸", ["情绪", "恐惧", "交响金属", "史诗"]),
    ("车", ["情绪", "紧张", "电子", "工业"]),
    ("门", ["氛围", "压抑", "电子", "黑暗"]),
]


def rule_music(text):
    """规则层兜底：环境/动作标签 → (作用域, 描述词, 类型, 风格)。

    作用域由正文三层判定定（环境 > 情绪 > 氛围，与渲染层同一个函数），
    味道（描述词/类型/风格）仍由启发式给——两者是两件事：作用域说的是
    「这段音乐在场景里干什么」，味道说的是「它听起来像什么」。
    以前这里把两者混在一起翻关键词表，于是「夜」一律判诡谲、
    「阳光花香」什么都不命中，最后只能落到末尾的「氛围·空旷」。
    """
    actions, envs = local_analyze._rule_tag(text)
    tags = list(envs) + list(actions)
    t = text or ""
    # 威胁道具优先：枪口抵住/扣扳机/匕首逼住，这类场面的配乐基调是紧张，
    # 不该因为同段里有「痛苦/平静」之类的词就落到空旷或悲伤。
    if re.search(r"枪口|扳机|左轮|手枪|枪械|刀锋|匕首|利刃|掐住|扼住|抵住|瞄准", t):
        return ["情绪", "紧张", "战鼓", "紧张"]

    # ---- 先算味道基准 ----
    base = None
    # 「笑」不能一律当开心。local_analyze 会把 冷笑/嘲笑/嗤笑/狞笑/苦笑 统一
    # 归一成「笑」标签（音效侧需要这个事件，那是声源，保留不动），但配乐侧
    # 必须区分：冷笑是压迫/诡谲，不是欢快。只有确证正面（笑容/大笑/欢声）才给开心。
    if "笑" in tags:
        neg = re.search(r"冷笑|嘲笑|嗤笑|讥笑|狞笑|苦笑|阴笑|哼笑|嗤之以鼻|皮笑肉不笑", t)
        pos = re.search(r"笑容|微笑|大笑|笑出声|欢声|欢笑|开怀|喜笑|笑闹|乐不可支", t)
        cool = re.search(r"淡淡|轻描淡写|不置可否|意味深长|玩味|勾唇|唇角|眯起|眯眼", t)
        if neg or (not pos and cool):
            base = ["氛围", "诡谲", "电子", "诡谲"]
        elif not pos:
            # 光秃秃的「一笑 / 轻笑 / 笑了一声」不足以判开心，退回中性
            base = ["氛围", "宁静", "钢琴", "氛围"]
    if base is None:
        for kw, quad in _MODERN_HEURISTIC + list(local_analyze._ROLE_HEURISTIC):
            if kw in tags:
                base = list(quad)
                break
    if base is None:
        base = ["氛围", "空旷", "环境音景", "氛围"]

    # ---- 再用正文三层判定定作用域 ----
    hit = tone_layer.scan_scene_music(t)
    if hit and hit[0]:
        return [hit[1], hit[0], base[2], base[3]]
    if hit:
        # 环境音乐源成立但判不出场景族：作用域保留「环境」，味道沿用基准。
        return [hit[1], base[1], base[2], base[3]]
    return base


def synthetic_segments(chapter, k, start, end, coverage_mid):
    span = max(1, end - start + 1)
    seg_len = max(4, int(round(span * coverage_mid / max(1, k))))
    segs = []
    for i in range(k):
        b0 = start + span * i // k
        b1 = start + span * (i + 1) // k
        center = (b0 + b1) // 2
        s = max(b0, center - seg_len // 2)
        e = min(b1 - 1, s + seg_len - 1)
        if e < s:
            e = s
        # 只看段首（与 tone_layer.segment_text 同窗口）：配乐段的基调由「这段怎么
        # 开始」决定。用整段 20+ 行会把后面另一种情绪带进来，出现「掏枪段判成悲伤」。
        text = "".join(p.get("clean", "") for p in chapter["paragraphs"]
                       if s <= p["line"] <= min(e, s + 12))
        role, word, typ, genre = rule_music(text)
        segs.append({"start": s, "end": e, "role": role, "role_word": word,
                     "bgm_type": typ, "bgm_genre": genre, "ref": "", "source": "rule"})
    return segs


def _clamp_segments(segs, start, end):
    out = []
    for s in sorted(segs, key=lambda x: x["start"]):
        a = max(start, min(end, int(s["start"])))
        b = max(a, min(end, int(s["end"])))
        if out and a <= out[-1]["end"]:
            a = out[-1]["end"] + 1
        if a > end or b < a:
            continue
        d = dict(s)
        d["start"], d["end"] = a, b
        out.append(d)
    return out


def _covered(segs):
    return sum(s["end"] - s["start"] + 1 for s in segs)


def _adjust_coverage(segs, start, end, lo_c, hi_c):
    """把段长微调进覆盖度区间；只动 end，不动音乐身份与起点。"""
    span = max(1, end - start + 1)
    lo_n, hi_n = int(span * lo_c), span - 1 if hi_c >= 1.0 else int(span * hi_c)
    segs = _clamp_segments(segs, start, end)
    total = _covered(segs)
    if total > hi_n:                                  # 过长：从最长段的尾部收
        while total > hi_n:
            cand = [s for s in segs if s["end"] - s["start"] + 1 > 4]
            if not cand:
                break
            s = max(cand, key=lambda x: x["end"] - x["start"])
            s["end"] -= 1
            total -= 1
    elif total < lo_n:                                # 过短：向后面的空隙延伸
        for i, s in enumerate(segs):
            room = (segs[i + 1]["start"] - 1 if i + 1 < len(segs) else end) - s["end"]
            if room <= 0:
                continue
            add = min(room, lo_n - total)
            s["end"] += add
            total += add
            if total >= lo_n:
                break
    return segs


def _emotion_split(chapter, segs, max_span=40, min_span=6, scene_lines=None):
    """把超长的配乐段切开，切点优先级：场景边界 > 段内情绪转折 > 均分。

    为什么要切：0.6B 常给出上百行一段（实测第一章 L3–L142），一段一乐在后期
    根本没法用，也必然和正文情绪脱节。

    11-14 用户实测的教训：旧版只按 max_span=40 **硬切**，46 行的段被拦腰切成
    40 + 6，于是同一段戏里出现两次「空灵」、6 行后又「音乐止」。现在：
      ① 段内有场景转场行，就切在转场上（那是戏本身换场，不是凑长度）；
      ② 没有转场才看情绪转折；
      ③ 两者都没有仍超长，才**均分**（不再切出 40+6 这种尾巴）。
    末段短于 min_span 一律并回前一段——宁可略超 max_span，也不要一个 6 行的碎段。
    """
    out = []
    scene_lines = sorted(scene_lines or [])
    para = {p["line"]: p.get("clean", "") for p in chapter.get("paragraphs", [])}
    for seg in segs:
        try:
            s, e = int(seg.get("start", 0)), int(seg.get("end", 0))
        except (TypeError, ValueError):
            out.append(seg)
            continue
        if e - s + 1 <= max_span:
            out.append(seg)
            continue

        cuts = [s]
        # ① 场景边界优先
        for ln in scene_lines:
            if s + min_span <= ln <= e - min_span + 1 and ln - cuts[-1] >= min_span:
                cuts.append(ln)
        cuts.append(e + 1)

        # ② 段内仍超长的块，用情绪转折点补切
        pieces = []
        for i in range(len(cuts) - 1):
            a, b = cuts[i], cuts[i + 1] - 1
            if b < a:
                continue
            if b - a + 1 <= max_span:
                pieces.append((a, b))
                continue
            seq = []
            for ln in range(a, b + 1):
                hit = tone_layer.scan_emotion(para.get(ln, ""))
                seq.append(hit[0] if hit else None)
            last = None
            for k, v in enumerate(seq):
                seq[k] = last if v is None else v
                last = seq[k]
            last = None
            for k in range(len(seq) - 1, -1, -1):
                seq[k] = last if seq[k] is None else seq[k]
                last = seq[k]
            sub = [a]
            for k in range(1, len(seq)):
                ln = a + k
                if seq[k] != seq[k - 1] and ln - sub[-1] >= min_span:
                    sub.append(ln)
            sub.append(b + 1)
            for j in range(len(sub) - 1):
                x, y = sub[j], sub[j + 1] - 1
                if y >= x:
                    pieces.append((x, y))

        # ③ 仍超长的块均分（不再切出「40 + 6」这种尾巴）
        balanced = []
        for a, b in pieces:
            n = b - a + 1
            if n <= max_span:
                balanced.append((a, b))
                continue
            parts = -(-n // max_span)          # ceil
            step = max(min_span, -(-n // parts))
            x = a
            while x <= b:
                y = min(b, x + step - 1)
                balanced.append((x, y))
                x = y + 1
            # 末段过短并入前一段
            if (len(balanced) >= 2
                    and balanced[-1][1] - balanced[-1][0] + 1 < min_span
                    and balanced[-1][0] - 1 == balanced[-2][1]):
                balanced[-2] = (balanced[-2][0], balanced[-1][1])
                balanced.pop()

        for a, b in balanced:
            d = dict(seg)
            d["start"], d["end"] = a, b
            txt = "".join(para.get(l, "") for l in range(a, min(b, a + 12) + 1))
            hit = tone_layer.scan_emotion(txt)
            if hit:
                d["role_word"], d["role"] = hit
                d["bgm_genre"] = hit[0]
            out.append(d)
    return out


def choose_music(chapter, inv, g):
    lo_t, hi_t = g["music_tracks"]
    lo_c, hi_c = g["coverage"]
    start, end, span = inv["start"], inv["end"], inv["span"]
    # 模型给的段常跨几十上百行（0.6B 尤甚），先按段内情绪转折拆细再选，
    # 否则「一段一乐」实际上是一百行一乐，既没法用也必然与正文脱节。
    # 切点优先用场景转场行：戏换场就是音乐该换的地方，比凑 max_span 准。
    _scene_cuts = [s["line"] for s in (inv.get("scenes") or []) if s.get("transition")]
    pool = _emotion_split(chapter, list(inv["bgms"]), scene_lines=_scene_cuts)

    if g.get("unlimited"):
        segs = _clamp_segments(pool, start, end)
        if not segs:                      # 无成品 md 也要给出配乐起点
            segs = synthetic_segments(chapter, 5, start, end, 0.90)
        return segs, _covered(segs) / span

    target = g["music_target"]
    mid_cov = (lo_c + min(hi_c, 0.95)) / 2
    # 0.6B 成品段连下限都不够时，才用规则层补位（明确标注，不冒充模型输出）。
    # 成品段已够下限就不硬凑「5 首左右」——避免为了数量硬塞一段假配乐。
    if len(pool) < (lo_t or 1):
        need = max(0, target - len(pool))
        cands = synthetic_segments(chapter, target, start, end, mid_cov)
        covered = [(b["start"], b["end"]) for b in pool]
        free = [s for s in cands
                if not any(a <= s["end"] and s["start"] <= b for a, b in covered)]
        rest = [s for s in cands if s not in free]
        pool += (free + rest)[:need]
    kmin = lo_t if lo_t is not None else 1
    kmax = min(hi_t if hi_t is not None else len(pool), len(pool))
    mid = (lo_c + min(hi_c, 0.95)) / 2

    # 环境乐（有源可听）是硬事实，不能被「覆盖率/首数」优化挤掉：先锁定，
    # 再在其余段里挑组合。11-16 实测：第 45 章王宫花园的乐队段被规则补位段替掉，
    # 宴会「欢声雷动」播成了「情绪·恐惧」。
    env_fixed = [b for b in pool if (b.get("role") or "") == "环境"]
    if env_fixed and len(env_fixed) <= kmax:
        rest_pool = [b for b in pool if (b.get("role") or "") != "环境"]
        klo = max(0, kmin - len(env_fixed))
        khi = max(0, kmax - len(env_fixed))
    else:
        env_fixed, rest_pool, klo, khi = [], pool, kmin, kmax

    best, best_key = None, None
    for k in range(klo, khi + 1):
        for combo in itertools.combinations(rest_pool, k):
            segs = _clamp_segments(list(env_fixed) + list(combo), start, end)
            if not segs:
                continue
            cov = _covered(segs) / span
            in_band = lo_c - 1e-9 <= cov <= hi_c + 1e-9
            dist = 0.0 if in_band else min(abs(cov - lo_c), abs(cov - hi_c))
            key = (0 if in_band else 1, dist, abs(k - target), -k, cov)
            if best_key is None or key < best_key:
                best_key, best = key, segs
    if best is None:
        best = _clamp_segments(pool, start, end)
    best = _adjust_coverage(best, start, end, lo_c, hi_c)
    # 去掉「无依据兜底段」（2026-12-03 用户口径：音乐本身不该太频繁出现）。
    # synthetic_segments 按 target 均分整章造段，段首扫不到情绪词时落默认
    # 「氛围·空旷」——那不是「这段该配乐」，只是「没词可判」的占位。
    # 这类段若照常交给模型判，模型没有「这段根本不该有音乐」的选项，
    # 只能在留/删里选，于是空旷段被当成真候选（第 6 章 5 段里 4 段是这种）。
    # 只剔除「规则补位 + 兜底空旷 + 无环境乐源」的段；正文自带/md 给的段
    # 即使叫空旷也保留（那是分析阶段的产物，不是机械均分）。
    # 至少留 1 段：章首要有个配乐起点，不能因为全书无情绪词就整章无音乐。
    kept = [s for s in best
            if not (s.get("source") == "rule"
                    and (s.get("role_word") or "") == "空旷"
                    and (s.get("role") or "") != "环境")]
    if not kept:
        kept = best[:1]
    if kept is not best:
        best = _clamp_segments(kept, start, end)
    return best, _covered(best) / span


# ---------------------------------------------------------------------------
# 8. 编排成插入计划（与 render_docx.build_plan 同构）
# ---------------------------------------------------------------------------
def _mood_family(tone, override=""):
    """基调卡的主基调 → 一句感觉词（场景氛围层用）。

    氛围音效是「这一场要给人什么感受」，和章节基调同源。卡里的主基调是
    全书默认值，逐章细化由判断层写进 `章节基调.json`：出稿层算好了就从
    override 传进来，这里只是拿不到时的兜底。
    """
    try:
        import tone_schema as TS
        card = tone[1] if isinstance(tone, (list, tuple)) and len(tone) > 1 else tone
        # 卡里没有 `moods`：基调存的是 `tone_tags`（["黑暗"] 这种中文标签）。
        # 只认 moods 会让氛围层永远不出现，且不报错——典型的静默失效。
        ms = ((card or {}).get("moods") or (card or {}).get("tone_tags")
              or (card or {}).get("mood") or "")
        if isinstance(ms, str):
            ms = [x.strip() for x in ms.replace("，", ",").split(",") if x.strip()]
        if ms:
            # tone_tags 里混着作品类型（实测 `["奇幻","黑暗","热血"]`），
            # 取第一个能归一成基调的，别把「奇幻」当成基调（会静默落到 daily）。
            for x in ms:
                if not TS.mood_key(x):
                    continue
                feel = TS.mood_info(x).get("feel") or ""
                # 按标点截，不要硬截字数：「平稳、不打扰，像背景里的一」这种半句
                # 塞进成品里读着像断线（实测截到「的一」）。
                return (re.split(r"[，,；;。]", feel)[0] or feel)[:12]
    except Exception:
        pass
    return ""


def _beds_for(chapter, scenes, tone, max_items=6, mood_family="", emotion_state=None):
    """场景长音效（scene_bed 组合）。失败返回空表，调用方退回旧的四条固定声。

    为什么容错到这种程度：场景声是「更好」，不是「必须」。一个可选模块的异常
    不该让整本书出不了稿。

    mood_family 逐章传进来（出稿层按 `章节基调.json` 算好）；拿不到才回落到
    卡里的主基调——那一层是全书默认值，用它顶所有的章会把每章写成同一个感觉。

    emotion_state 是整本书共用的 dict（{"credit": 0.0, "used": 0}），把
    「情绪长音效约 1/100」的配额做成跨章累计。与 fam_seen 同一套路：由调用方
    在整本书循环外建一次，逐章把同一个对象传进来。None 时单章独立、不共享。
    """
    st = emotion_state if isinstance(emotion_state, dict) else {}
    try:
        return scene_bed.beds(chapter, scenes,
                              mood_family=mood_family or _mood_family(tone),
                              max_env=min(4, max(3, max_items)),
                              emotion_state=st)
    except Exception:
        # 场景声是「更好」不是「必须」，任何异常都静默降级，绝不中断出稿。
        return {}


def _time_shift(note):
    """note 里只挑「时间转场：停 X、加 Y」给后期。

    beds() 把时段变化追加在 note 里（契约不许加新字段）；note 还可能带场景边界
    理由 why，那是内部判据，不该摊给后期。两处渲染链路共用这一个提取口径。
    """
    m = re.search(r"时间转场：[^；]+", note or "")
    return m.group(0) if m else ""


def _silence_brief(s):
    """全静默执行说明 → （音效止）用的短理由：去掉「全静默：」前缀、取首句。"""
    s = re.sub(r"^全静默[:：]\s*", "", (s or "").strip())
    return (re.split(r"[，,；;。]", s)[0].strip() or "全静默")[:16]


def sfx_stops(chapter, scenes, per_scene=1):
    """逐行找「场景长音效该在这里停」的位置 → {行号: 理由}。

    场景长音效正常到场景切换自然结束，所以只找少数例外（判据在 scene_bed）：
    主体听不到（昏迷/死亡/捂耳/离开）、强烈情绪起伏把持续声抽掉一下。

    每场最多 per_scene 条：这两类判据在网文里出现得很密（「愣住」「恐惧」
    「昏了过去」），不设上限的话几百字就挂一条（音效止），成品会被这些行淹没；
    停一次就够说明「这一场在这里断了」。

    只在进过场景的行里判：章首第一段之前还没有长音效可停。
    """
    if not chapter:
        return {}
    starts = sorted(s["line"] for s in (scenes or []) if s.get("build_ok", True))
    if not starts:
        return {}
    out, used, cur = {}, {}, None
    for p in chapter.get("paragraphs") or []:
        ln = p.get("line")
        if ln is None:
            continue
        while starts and ln >= starts[0]:
            cur = starts.pop(0)          # 进入下一个场景：可停点重新计数
        if cur is None or used.get(cur, 0) >= per_scene:
            continue
        why = scene_bed.stop_reason(p.get("text") or "")
        if not why:
            continue
        out[ln] = why
        used[cur] = used.get(cur, 0) + 1
    return out


def build_graded_plan(chapter, bgms, cfg, grade, combo_gap=4, max_items=6, tone=None,
                      sfx_profile=None, fam_seen=None, judge_verdict=None,
                      mood_family="", emotion_state=None, mood_note="", mood_feel="",
                      music_meta=None):
    key = grade_key(grade)
    g = grade_with_profile(GRADES[key], sfx_profile)
    fams = tone_layer.sfx_families(sfx_profile)
    inv = inventory(chapter, bgms, cfg, g, sfx_families=fams)

    events, scenes = inv["events"], inv["scenes"]
    # 判断层（模型）的裁定先落到规则结果上，再做场景搭建/组合/配额——
    # 否则删掉的行还会被组合吃掉、被配额算进去，等于没删。
    jst = {}
    if judge_verdict:
        events, scenes, _no_music, j1 = judge.apply_verdict(events, scenes, [], judge_verdict)
        jst.update(j1)
    start, end, span = inv["start"], inv["end"], inv["span"]

    builds = choose_scene_builds(scenes, *g["scene_builds"])
    build_lines = {s["line"] for s in builds}

    clusters = combo_clusters(events, build_lines, gap=combo_gap)
    if g.get("unlimited"):
        # 完整版起点：所有动作都单独出提示，组合只做「标注」不做「合并」，
        # 保证候选最全，艺术化取舍留给人工／后期团队。
        clusters = [c for c in clusters if len(c["lines"]) == 1]
    combos = choose_combos(clusters, g["combos"][0], g["combos"][1],
                           g["combo_min_sounds"], events, build_lines)

    # 合并型组合会吃掉若干行；若导致「音效条数」不够下限，逐套回退成单点提示
    def line_count(cs):
        consumed = {ln for c in cs for ln in c["lines"]}
        singles = [ln for ln in events if ln not in consumed and ln not in build_lines]
        return len(cs) + len(singles) + len(builds)

    lo_sfx = g["sfx_lines"][0]
    while len(combos) > g["combos"][0] and line_count(combos) < lo_sfx:
        combos.pop()
    # 短章（如 71 行的画本第 1 章）候选本就不多：合并型组合会吃掉多行，
    # 导致「音效条数」掉到下限以下。此时改用「单行复杂动作」型组合，
    # 一套仍叠 ≥3 个音效，但不吞掉相邻行。
    if line_count(combos) < lo_sfx:
        single = choose_combos([c for c in clusters if len(c["lines"]) == 1],
                               g["combos"][0], g["combos"][1],
                               g["combo_min_sounds"], events, build_lines)
        if line_count(single) >= lo_sfx:
            combos = single
    combo_lines = {ln for c in combos for ln in c["lines"]}

    singles = choose_singles(events, build_lines | combo_lines,
                             g["sfx_target"], g["sounds_per_line"],
                             start, span, g["sfx_lines"][1], profile=sfx_profile)

    music, coverage = choose_music(chapter, inv, g)
    if judge_verdict:
        # 护栏参数跟基调卡走：`music_policy.max_cut_ratio / min_keep`。
        # 不传也能跑（judge 默认 0.6 / 1），传了才能按书调。
        _mp = (judge._card_of(tone) or {}).get("music_policy")
        _no_ev, _no_sc, music, j2 = judge.apply_verdict({}, [], music, judge_verdict,
                                                       policy=_mp)
        jst["music_dropped"] = j2.get("music_dropped", 0)
        jst["music_retuned"] = j2.get("music_retuned", 0)
        jst["music_guarded"] = j2.get("music_guarded", 0)
        coverage = _covered(music) / span if music else 0.0

    # 音乐起若落在场景开头之后 1–2 行，对齐到场景行：保证
    # 「环境音效最先响起 → 音乐起紧跟其后 → 正文」的顺序协议
    # （画本的规则层配乐常切在 L8/L9，而场景锚点在 L10）。
    for m in music:
        near = [s for s in sorted(build_lines) if m["start"] < s <= m["start"] + 2]
        if near and near[0] <= m["end"]:
            # 只挪「插入位置」，不挪「判定用文本的起点」：段首那句常常就是环境证据
            # （「王宫花园中……乐队吹奏着舒心的曲调」），起点一挪这句就被切出窗口，
            # 环境乐退回情绪（11-16 实测：花园乐队段播成了「情绪·恐惧」）。
            m.setdefault("_text_start", m["start"])
            m["start"] = near[0]
    music = _clamp_segments(music, start, end)
    coverage = _covered(music) / span

    before, after = {}, {}
    scene_by_line = {s["line"]: s for s in scenes}

    def add(ln, kind, text):
        before.setdefault(ln, []).append((kind, text))

    # (a) 转场：所有明确场景切换句都标，与场景搭建是否入选无关
    for s in scenes:
        if s["transition"] and s["line"] not in build_lines:
            add(s["line"], "transition", "（转场）")

    # (b) 场景搭建：环境 + 氛围，一组 ≥3 个具体声，并吞掉同行的瞬时音
    # 声音组合改由 scene_bed 算：用户 2026-11-15 要求「每到一个场景都必须先要
    # 搭建场景」——室内外、水体（河/湖/海不同）、地形（山谷/林地/草原/农场不同）、
    # 时段、季节、人造噪音源都要算进去。只在 scene_map.PLACES 取四个固定声做不到：
    # 那里「水边」把河海湖塞成一组、「森林」把山谷草原雪原沙漠塞成一组。
    bed_map = _beds_for(chapter, scenes, tone, max_items,
                        mood_family=mood_family, emotion_state=emotion_state)
    # 场景长音效的停止点（少数例外：主体听不到、强烈情绪抽掉持续声）
    stops = sfx_stops(chapter, scenes)
    silence_stops = {}   # 全静默行 → 短理由，after 里要真写（音效止）（音乐止）
    for s in builds:
        ln = s["line"]
        if s["transition"]:
            add(ln, "transition", "（转场）")
        bed = bed_map.get(ln) or {}
        sounds = list(bed.get("env") or s["sounds"])
        for x in events.get(ln, {}).get("sounds", []):
            if x not in sounds:
                sounds.append(x)
        # 正文统一走 scene_bed.bed_line()（含 mood、含结尾句号），两条链路不再漂移。
        # bed_line 只排 env/mood，把同行吞并的瞬时音一起塞进 env 再交给它。
        v = dict(bed)
        v["env"] = sounds
        try:
            body = scene_bed.bed_line(v, max_items)
        except Exception:
            # A 组 bed_line 暂时不可用：退回 env + mood 手工拼，绝不中断出稿。
            body = "，".join(sounds[:max_items]) + (
                ("；" + str(bed.get("mood") or "").lstrip("；"))
                if bed.get("mood") else "") + "。"
        # bed_line 已含结尾句号，把统计备注接在句号之前，别再补第二个句号。
        core = body[:-1] if body.endswith("。") else body
        _shift = _time_shift(bed.get("note"))
        if _shift:
            core += "（" + _shift + "）"
        add(ln, "sfx_scene",
            "（音效·场景搭建）：" + core +
            "（%s，%d 个叠加音效）。" % (s["id"], len(sounds[:max_items])))
        # 情绪长音效 / 全静默：都是持续性的主观声，不写成普通点状（音效）行。
        # emotion 非空时 emotion_long 恒 True（旧结构无该键则默认放行）。
        _silence = (bed.get("silence") or "").rstrip("。")
        _emo = bed.get("emotion") or ""
        _end = bed.get("emotion_end") or ""
        if _silence:
            add(ln, "sfx", "（全静默）：" + _silence + "。")
            silence_stops[ln] = _silence_brief(_silence)
        elif _emo and bed.get("emotion_long", True):
            add(ln, "sfx",
                "（情绪长音效）：" + _emo + ("；" + _end if _end else "") + "。")

    # (c) 音效组合：复杂动作 / 连续动作整合，用叠加音效数量标复杂度
    for c in combos:
        sounds = c["sounds"][:max_items]
        if len(c["lines"]) > 1:
            note = f"连续动作 L{c['lines'][0]}–L{c['lines'][-1]}"
        else:
            note = f"复杂动作 L{c['lines'][0]}"
        add(c["line"], "sfx_combo",
            "（音效·组合）：" + "，".join(sounds) +
            f"（{note}，共 {len(sounds)} 个叠加音效）。")

    # (d) 单点音效：放在发声行上方
    for ln, sounds in singles:
        add(ln, "sfx", "（音效）：" + "，".join(sounds) + "。")

    # (e) 音乐起紧跟同行音效行之后；音乐止独立成行、不带转场
    # 同族计数：**跨章累计**才算「同一族出现过几次」。
    # 以前每个 build_graded_plan 调用（= 一章）都从零开始，于是每章第一段同族音乐
    # 都拿到主 cue，全书 1201 条配乐里有 84 条一模一样。传同一个 dict 进来即可。
    _fam_seen = fam_seen if fam_seen is not None else {}
    for i, m in enumerate(music):
        _mtext = dict(m, start=m["_text_start"]) if m.get("_text_start") else m
        _txt = tone_layer.segment_text(chapter, _mtext)
        _vary = 0
        _mm = m          # 这条音乐行最终生效的作用域/描述词（有基调时取三层判定结果）
        if tone:
            # 预取族名时先套用正文情绪纠正，否则拿原始 role_word 算出的族
            # 和 music_line 内部实际用的族不一致，序号会错位。
            # 与 music_line 同一口径取最终描述词，否则族序会和实际渲染错位
            # （首条按本章基调定调后换了族，轮换序号却还按旧族算）。
            _m2 = tone_layer.effective_seg(m, _txt, first=(i == 0),
                                           mood_feel=mood_feel)
            _mm = _m2
            _pre = tone_layer.retarget(_m2, tone[1], tone[0], text=_txt)
            _fam = (_pre or {}).get("family") or ""
            _vary = _fam_seen.get(_fam, 0)
            _fam_seen[_fam] = _vary + 1
        line = tone_layer.music_line_ctx(
            m, tone, first=(i == 0), text=_txt, vary=_vary,
            mood_note=mood_note, mood_feel=mood_feel)
        if line is None:                      # 未启用基调：v4 原逻辑，零回归
            desc = "·".join(x for x in (m["bgm_type"], m["bgm_genre"], m["role_word"]) if x)
            line = "（音乐起）：" + desc + "（" + m["role"] + "）"
        if m.get("ref"):
            line += "（参考：" + m["ref"] + "）"
        if m.get("source") == "rule":
            line += "〔规则层配乐〕"
        add(m["start"], "music", line)
        if music_meta is not None:
            # 评审页/反馈要按「作用域+描述词」认同类；md 段的 role_word 是段首值，
            # 拆段后同一条配乐行可能换了味道，所以这里记渲染实际生效的那一份。
            music_meta[m["start"]] = {
                "role": (_mm.get("role") or "").strip(),
                "role_word": (_mm.get("role_word") or "").strip(),
                "type": (m.get("bgm_type") or "").strip(),
                "genre": (m.get("bgm_genre") or "").strip(),
                "end": m.get("end", m["start"]),
            }
        # 停止判定：模型判「续」＝这里不该停（强烈情绪跨场景延续、同一大场景的
        # 子场景、虚实转换），不写音乐止；判「停」或没问过，照原样停。
        # 用户 2026-11-15：「音乐的停止不是 100% 在转场的」。
        # 成品里只写「（音乐止）」三个字：判断层给的是 stop=停/续，没有
        # stop_reason 这个字段；也不该把判据/来源的说明摊给后期看。
        if m.get("stop") != "keep":
            after.setdefault(m["end"], []).append(("music", "（音乐止）"))

    # 场景长音效的停止：插在该行 after 的最前，排在（音乐止）之前——
    # 先收环境、再收音乐，听感才顺；同一行两者都有时顺序反了会很怪。
    for ln, why in stops.items():
        if ln in silence_stops:      # 全静默那一行只留一条停止指令，别叠两条音效止
            continue
        after.setdefault(ln, []).insert(0, ("sfx", "（音效止）：" + why))
    # 全静默 = 真停止指令：同一行 after 里真的插入（音效止）与（音乐止），
    # 音效止排最前（先收环境、再收音乐）。没有配乐段在此收尾也要补一条音乐止。
    for ln, why in silence_stops.items():
        aft = after.setdefault(ln, [])
        if not any(t == "（音乐止）" for _, t in aft):
            aft.append(("music", "（音乐止）"))
        aft.insert(0, ("sfx", "（音效止）：" + why))

    # 同一行内的顺序：转场 → 场景搭建 → 组合／单点 → 音乐起
    order = {"transition": 0, "sfx_scene": 1, "sfx_combo": 2, "sfx": 2, "music": 3}
    for ln in before:
        before[ln].sort(key=lambda x: order.get(x[0], 9))

    counts = {
        "scene_builds": len(builds),        "combo_sets": len(combos),
        "combo_min_sounds": min((len(c["sounds"]) for c in combos), default=0),
        "sfx_lines": sum(1 for v in before.values()
                         for k, _ in v if k in ("sfx", "sfx_combo", "sfx_scene")),
        "music_tracks": len(music),
        "music_coverage": round(coverage, 4),
        "music_lines": sum(1 for v in before.values() for k, _ in v if k == "music")
                       + sum(1 for v in after.values() for k, _ in v if k == "music"),
        "transitions": sum(1 for s in scenes if s["transition"]),
        "source_lines": sum(1 for p in chapter["paragraphs"] if p["text"].strip()),
        "event_candidates": len(events),
        "scene_candidates": len(scenes),
        "bgm_candidates": len(inv["bgms"]),
        "rule_bgm": sum(1 for m in music if m.get("source") == "rule"),
        "chapter_lines": span,
        "chapter_start": start, "chapter_end": end,
        "judge": jst,
    }
    # 音效画像的实际效果。注意区分两种口径，不能混：
    #   候选池 = 正文里所有被测出的声（事实，正文有什么就是什么）
    #   交付稿 = 真正写进（音效…）行的声（编排与配额取舍后的结果）
    all_sounds = [s for v in events.values() for s in v["sounds"]]
    cand_special = sum(1 for s in all_sounds if sfx_events.is_special(s))
    plan_text = "\n".join(t for v in before.values() for k, t in v
                          if k in ("sfx", "sfx_combo", "sfx_scene"))
    used = {s for s in sfx_events.SOUND_CLASS if s in plan_text}
    used_special = sum(1 for s in used if sfx_events.is_special(s))
    counts["sfx_sounds"] = len(used)
    counts["sfx_special"] = used_special
    counts["sfx_special_ratio"] = round(used_special / len(used), 4) if used else 0.0
    counts["sfx_cand_sounds"] = len(all_sounds)
    counts["sfx_cand_special"] = cand_special
    counts["sfx_cand_ratio"] = (round(cand_special / len(all_sounds), 4)
                                if all_sounds else 0.0)
    counts["sfx_profile"] = (sfx_profile or {}).get("label", "")
    counts["sfx_ratio_target"] = list((sfx_profile or {}).get("special_ratio") or [])
    counts["sfx_families"] = (sfx_profile or {}).get("families_zh") or []
    # 叙事类交付稿按 4 个检索子类拆开：转场/内心/会议/情感。
    # 只统计不改判定——配额仍按整个 narrative 算，子类回答「去素材库哪个目录找」。
    # 注意：转场 whoosh 由 detect_events 自动补，不在 EVENT_RULES 里，
    # 所以不能只遍历 SOUND_CLASS，要按 SOUND_SUB（含自动补的那条）对 plan_text 扫描。
    subs = {}
    for s, k in sfx_events.SOUND_SUB.items():
        if s in plan_text:
            subs[k] = subs.get(k, 0) + 1
    counts["sfx_narrative_subs"] = subs
    counts["sfx_grade"] = g["name"]
    lp = (sfx_profile or {}).get("lines_per_100")
    counts["sfx_suggest_lines"] = int(round(span * lp / 100.0)) if lp else 0
    return before, after, counts


# ---------------------------------------------------------------------------
# 9. 配额验收
# ---------------------------------------------------------------------------
def sfx_trim_advice(before, profile, limit=None):
    """精配／完整版不自动裁条数，但按画像给出**可执行的减法清单**。

    为什么不硬删：精配是「全量候选起点」，删什么留给后期；硬删会让人以为
    正文里没这个动作。这里只标「哪一行的哪个声建议舍掉」，让减法是可见、可逆的。
    返回 [(行号, 声音)]，按「最弱优先」排序；每行至少保留一个声，不整行清空。
    """
    if not profile:
        return []
    lo, hi = profile.get("special_ratio") or [0, 1]
    floor = float(profile.get("special_floor") or 0.05)
    rows = []
    for ln, items in sorted(before.items()):
        texts = [t for k, t in items if k in ("sfx", "sfx_combo", "sfx_scene")]
        if not texts:
            continue
        text = "，".join(texts)
        sounds = [s for s in sfx_events.SOUND_CLASS if s in text]
        if not sounds:
            continue
        specials = [s for s in sounds if sfx_events.is_special(s)]
        for s in specials:
            rows.append((salience(s), ln, s, len(sounds)))
    total = 0
    for ln, items in before.items():
        for k, t in items:
            if k in ("sfx", "sfx_combo", "sfx_scene"):
                total += sum(1 for s in sfx_events.SOUND_CLASS if s in t)
    keep = int(round(hi * total)) if total else 0
    over = len(rows) - keep
    if over <= 0:
        return []
    # 上限是**弹性水位**，不是闸门：只有全书平均明显超出（hi 以上 8 个百分点）
    # 才给清单；单场戏铺满、整段心理描写全是设计声，都算合理，不该被点名删。
    # 下限也是硬的：清单永远不会把特殊音效压到 floor（5%）以下。
    if total and (len(rows) / total) <= hi + 0.08:
        return []
    over = min(over, len(rows) - int(round(floor * total)))
    if over <= 0:
        return []
    rows.sort(key=lambda x: (x[0], x[1]))
    out = []
    for sal, ln, s, n_sounds in rows:
        if len(out) >= over:
            break
        if n_sounds <= 1:          # 该行只有这一个声，删了就哑了，跳过
            continue
        out.append((ln, s))
    return out


def check_quota(grade, counts, sfx_profile=None):
    key = grade_key(grade)
    g = grade_with_profile(GRADES[key], sfx_profile)
    if g.get("unlimited"):
        return {"档位": (g["name"], "不强制数量（仅全量候选起点）", True)}

    def in_range(v, rg):
        lo, hi = rg
        return (lo is None or v >= lo) and (hi is None or v <= hi)

    rows = {
        "场景搭建（组）": (counts["scene_builds"], g["scene_builds"],
                       in_range(counts["scene_builds"], g["scene_builds"])),
        "音效（条）": (counts["sfx_lines"], g["sfx_lines"],
                     in_range(counts["sfx_lines"], g["sfx_lines"])),
        "音效组合（套）": (counts["combo_sets"], g["combos"],
                      in_range(counts["combo_sets"], g["combos"])),
        "每套叠加音效（个）": (
            "—" if not g["combos"][1] else counts["combo_min_sounds"],
            "—" if not g["combos"][1] else (g["combo_min_sounds"], None),
            True if not g["combos"][1]
            else counts["combo_min_sounds"] >= g["combo_min_sounds"]),
        "音乐（首）": (counts["music_tracks"], g["music_tracks"],
                    in_range(counts["music_tracks"], g["music_tracks"])),
        "配乐覆盖度": (counts["music_coverage"], g["coverage"],
                   in_range(counts["music_coverage"], g["coverage"])),
    }
    rows["档位"] = (g["name"], "—", all(v[2] for v in rows.values()))
    return rows
