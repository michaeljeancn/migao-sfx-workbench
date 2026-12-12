#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""判断层：规则给候选，模型在约束内做判断（不逐行判，只判候选点）。

为什么需要这一层（2026-11-14 用户纠正）：
  规则能判「名词不发声」「主角的笑归配音演员」这类**确定性事实**，
  但判不了「这段戏该不该起乐」「这里算不算转场」「这种情境该不该用这类音乐」。
  评审补丁尤其明显：apply_feedback 的传播模型是 trigger 精确相等，
  用户说「第一章这种情况不该有这种音乐」，后文换了措辞就匹配不到，
  同一个词换个情境又会误删——补丁只有被**理解**才能推广，规则只能匹配字面。

三层分工：
  约束层（规则）：声源闸门、人声归属、场景边界候选、禁则 → 给出候选与硬约束
  判断层（本模块）：在候选点上，结合 基调 + 评审补丁 + 原文 做取舍
  应用层（render_docx）：读缓存，套用判断结果

缓存：项目内 `判断缓存.json`，键 = 章号 + 指纹（原文 / 基调卡 / 补丁 / 判据版本）。
      指纹不变就不重判——出稿仍是秒级；原文、基调或补丁变了才重算该章。

输出格式刻意做成逐行纯文本而不是 JSON：0.6B 输出 JSON 极不稳定（实测会造词、
吐单个对象），但「L<行号> 结论 参数」这种逐行格式它守得住（narrow 模式同理）。
"""
import hashlib
import io
import json
import meter
import os
import re
import sys
import time

import tone_layer
import voice_ann as VA

# 4：候选段的划分口径变了——分析阶段现在会把「环境乐」（有源可听）单独切段，
# 同一章的分段与旧版不同，旧裁定按旧段算的删除锚点会错位，必须作废重判。
# 5：转场判据入 prompt。实测第 2–10 章 21 个盖章转场中约 13 个是误判
# （回溯 / 场景内移动 / 对白情绪 / 句尾位移），旧 prompt 对转场零约束。
# 6：补「物体位移」判据——4B 实测「拿起一颗塞进了嘴里」仍被盖章成地点转场。
# 7：规则层转场候选大幅收紧（第二本大书实测又抓出习惯性情绪、
#    对白标签、名词化希望、窗边/角落/书桌站位、他人进门、假设句等误判）。
#    指纹只含版本+原文+基调+补丁，不含候选集合——不升版会命中旧缓存，
#    新规则在既有项目里等于没生效，必须作废重判。
# 8：跨书实测抓出念头 / 对白 / 旁人 / 泛论里的位移词；
#    prompt 补「旁人进出、视角人物没动」与「打算/泛论不算换场」判据。
# 9：五本书（含两本画本）全书对照后收紧兜底——「有位移词但没写出场所」
#    不再直接出转场候选（原 1375 条中绝大多数是场景内/物体动作，4B 全盖章）；
#    真转场改由通用场所词表与强离场动作链给出，并补描写性情绪守卫。
#    指纹不含候选集合，不升版会命中旧缓存，新规则在既有项目里等于没生效。
# 10：用户裁定四条转场口径——①并行视角算转场（修「数据的分析」误命中据X泛论）；
#    ②虚拟空间须与当前场景明显不同才算（同一介质内钻通道/逃深处/回溯陷阱不算）；
#    ③旁人退缩退场且主视角未动不算转场；④情绪词修饰的「物」（冰冷提示音/兴奋火焰）是描写。
# 11：换 Qwen3.5-4B 配套的判定口径。20 章 A/B 实测：原 prompt 的示例是「S1 删」，
#    3.5 会照抄示例倾向项，音乐删除率 68%（Qwen3 为 18%），把原文明确写的「推开卧室大门」
#    「用力挣扎」「拖在地上前行」全删；它还把「作用域=情绪」当成删除依据。
#    口径三条（具象音效必留 / 情绪≠该删 / 删的理由必须是原文没有）+ 示例改「S1 留」后
#    删除率回到 17%，且判得比 Qwen3 准。换模型与改口径必须同时生效，单改任一边都是退步。
#    旧缓存不删除：版本不符时自动另存「判断缓存_v<旧版>_对照.json」供对照。
# 12：用户新增「选段标注」（对白 / OS / 演员录制）。人声表演高于规则推测，
#     标注的人声不再当音效；指纹同时计入标注内容，改标注后本章自动重判。
# 13：2026-12-03 三处规则修正——①认知框架里的时间词（「他只是知道，再过数年」）
#     不算时间转场；②跨章场景延续（上章末场景无离场时下章开头继承）；
#     ③synthetic 兜底「空旷」段不再作为独立音乐候选，旧裁定必须重算。
# 14：2026-12-03 跨行【】系统块：开括号未闭合时后续行（含无【】的行）都算系统，
#     遇】复位；书信抬头（亲启/敬启等，有落款人）除外。旧角色/判断裁定必须重算。
# 15：2026-12-12 P0-2~P0-5——①同章后续批与音乐第二遍各自带紧凑判据（不再依赖
#     不存在的对话历史）；②有坏批不落盘（半成品不当成品）；③裁定词认不出就弃权
#     （不再把「也许／说不清」当保留）；④指纹计入基调卡实质字段。
#     **旧缓存不再按版本号拒读**：严格按指纹命中/未命中，重判由用户决定
#     （12-12 用户定：判哪本书、什么时候判，不该被规则升级自动绑定）。
JUDGE_VERSION = "15"
CACHE_NAME = "判断缓存.json"


def model_tag(server="", model="local"):
    """这一轮判断是哪个模型的产出的档位标识，只分两档：本地 / 云端某模型。

    缓存头记它、切换时作废旧裁定。为什么必须记：本地 4B 和云端大模型判出来的
    东西不是一个质量，混在一份缓存里，用户切到云端点「出稿」会全部命中原有的
    本地裁定——一章都不重判，界面显示「判断层完成」，他会以为 API 没生效。
    这跟 cast 那边「云端没带 Key 却静默出规则结果」是同一类故障：看起来跑完了。
    """
    url = (server or "").lower()
    if "127.0.0.1" in url or "localhost" in url or not url:
        return "local"
    return "remote:" + (model or "").strip()


def _prepare_cache_for(pdir, mt, log=None):
    """把缓存切到当前模型档；档位变了就先「挂起」旧裁定（另存对照，绝不删）。

    旧缓存没有 model 字段时按 local 认：判断层以前只可能由本地服务跑出来
    （云端模式根本走不到这里），所以「本地 → 本地」不该无谓重跑一轮。

    旧裁定放进 `_stale` 而不是直接丢弃：切到云端后要是第一轮就全军覆没
    （Key 填错、断网、模型名不存在），出稿会用一份空缓存按规则结果出，
    比切换前还差。等本轮真有产出再丢，见 `_settle_stale()`。
    返回 (挂起了几章, 旧档位)。
    """
    cache = load_cache(pdir)
    chapters = cache.get("chapters") or {}
    old = cache.get("model") or "local"
    if old == mt:
        return 0, old
    if not chapters:
        cache["model"] = mt
        save_cache(pdir, cache)
        return 0, old
    if log:
        log("判断层：判断模型从「%s」换成「%s」，旧裁定 %d 章先挂起（已另存对照），这次重判"
            % (old, mt, len(chapters)))
    _keep_old_cache(cache_path(pdir), "%s_%s" % (JUDGE_VERSION, old))
    cache["_stale"] = {"model": old, "chapters": chapters}
    cache["model"] = mt
    cache["chapters"] = {}
    save_cache(pdir, cache)
    return len(chapters), old


def _settle_stale(pdir, done, log=None):
    """本轮跑完后收尾挂起的旧裁定：有产出就丢，一章都没判成才回滚。

    回滚的意义：云端不可用时，用户至少还有切换前那份裁定可用，成品不会
    因为「切了模型但没连上」倒退回纯规则结果。
    """
    cache = load_cache(pdir)
    stale = cache.get("_stale")
    if not stale:
        return ""
    if done > 0:
        cache.pop("_stale", None)
        save_cache(pdir, cache)
        return "drop"
    cache["chapters"] = stale.get("chapters") or {}
    cache["model"] = stale.get("model") or "local"
    cache.pop("_stale", None)
    save_cache(pdir, cache)
    if log:
        log("判断层：本次一章都没判成，已回滚到「%s」的旧裁定（成品不至于比切换前更差）"
            % cache["model"])
    return "rollback"

# 候选点附近取多少行原文：太短模型看不出情境，太长 0.6B 会跑题
CTX = 3
# 单个音乐段两端各取多少行（段中间抽 2 行），控制输入长度
SEG_HEAD = 6


# ---------------------------------------------------------------------------
# 1. 候选收集：只把「需要判断」的点交给模型
# ---------------------------------------------------------------------------
def collect_candidates(chapter, scenes, bgms, events, max_sfx=6):
    """返回 {music, transitions, sfx}，每个都带行号与规则给出的初判。

    原则：候选点越少越准。音乐只判段（每段一次）；转场只判规则判出来的点
    （规则没判的、纯靠语感的转场交给 --full-scan 再说）；音效只判规则检出的
    特殊声（名词/人声/特殊类最容易错）。
    """
    paras = chapter.get("paragraphs") or []
    end = paras[-1]["line"] if paras else chapter.get("line", 0)
    start = chapter.get("line", 0)

    music = []
    for i, b in enumerate(bgms or []):
        try:
            s, e = int(b["start"]), int(b["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (start <= s <= end):
            continue
        music.append({"idx": i, "start": s, "end": e,
                      "role": b.get("role") or "", "role_word": b.get("role_word") or "",
                      "genre": b.get("bgm_genre") or "", "type": b.get("bgm_type") or ""})

    transitions = []
    for s in scenes or []:
        if not s.get("transition"):
            continue
        transitions.append({"line": s["line"], "kind": s.get("tkind") or "",
                            "why": s.get("why") or "", "place": s.get("place") or ""})

    sfx = []
    for ln in sorted(events or {}):
        sounds = (events[ln] or {}).get("sounds") or []
        if not sounds:
            continue
        sfx.append({"line": ln, "sounds": list(sounds)[:4]})
        if len(sfx) >= max_sfx:
            break

    return {"music": music, "transitions": transitions, "sfx": sfx}


# ---------------------------------------------------------------------------
# 2. 原文片段：只取候选附近，控制输入长度
# ---------------------------------------------------------------------------
def _text_at(chapter):
    return {p["line"]: (p.get("text") or p.get("clean") or "")
            for p in chapter.get("paragraphs") or []}


def _frag(text_at, lines, ctx=CTX):
    parts = []
    for ln in lines:
        t = (text_at.get(ln) or "").strip()
        if t:
            parts.append("L%d %s" % (ln, t[:80]))
    return "\n".join(parts)


def _seg_lines(seg, text_at, ctx=SEG_HEAD):
    """音乐段取首 ctx 行 + 尾 ctx 行 + 中间两行，避免整段 200 行塞爆上下文。"""
    s, e = seg["start"], seg["end"]
    keep = list(range(s, min(e, s + ctx - 1) + 1))
    if e - ctx + 1 > s + ctx:
        keep += [e - ctx + 1, e]
    keep += [max(s, (s + e) // 2)]
    return [ln for ln in sorted(dict.fromkeys(keep)) if ln in text_at]


def _seg_patches(seg, patches, limit=12):
    """这一段行号范围内、用户已经做过的处置。

    判断层的候选来自 `建议文档.md`（生成时的旧快照），而用户处置存在补丁里、
    直到出稿的 apply_patches 才回灌——两者是两条支线。不把段内处置摆进来，
    模型就会把「用户刚改过/刚加过音乐」的段落当成空白段重判（实测第一章
    L3-141 被判删，而用户在 L37/L131 各新增了一段音乐起）。
    """
    a, b = seg.get("start"), seg.get("end")
    if not isinstance(a, int) or not isinstance(b, int):
        return []
    hits = [(p.get("line"), p) for p in (patches or [])
            if isinstance(p.get("line"), int) and a <= p["line"] <= b and p.get("note")]
    # 音乐类优先：本段判的是音乐，用户的音乐处置比行内音效更能决定结论。
    # 长段动辄十几条处置，按行号截断会把 L131 这类新增音乐挤出去。
    hits.sort(key=lambda x: (0 if (x[1].get("kind") or "").startswith("音乐") else 1, x[0]))
    return ["- L%d %s%s" % (ln, (p.get("kind") or "") + "：", p["note"])
            for ln, p in hits[:limit]]


# ---------------------------------------------------------------------------
# 2·五、评审补丁 → 示例清单
#   补丁原本只做 trigger 精确相等传播：用户说「主角的笑是配音演员录的」，
#   规则只在那一行删了「笑」，后面同样的情境一概不管。把补丁当示例喂给模型，
#   它才能在别章认出同类情境——这是规则做不到、也不该勉强去做的事。
# ---------------------------------------------------------------------------
_PATCH_HINT = {
    "sfx": "音效", "sfx_combo": "音效组合", "sfx_scene": "场景搭建",
    "music": "音乐", "transition": "转场",
}


def patches_from_dir(patch_dir, limit=40):
    """读四张补丁里的处置，转成提示词用的清单。

    `additions_patch.json` 必须读：用户「新增音乐起」只在出稿阶段回灌
    （render_docx 的 apply_patches），判断层看不到就会把「用户刚加过音乐」
    的段落当成空白再判一遍，甚至判删（实测第一章 L3-141 被删，而用户
    在 L37/L131 各加了一段音乐起）。
    additions 的 note 通常是空串、内容在 `text` 里，不能按 note 过滤。
    """
    if not patch_dir or not os.path.isdir(patch_dir):
        return []
    out = []
    files = (("exclusions_patch.json", "del"), ("tone_overrides.json", "rew"),
             ("position_fixes.json", "pos"), ("additions_patch.json", "add"))
    for name, op in files:
        p = os.path.join(patch_dir, name)
        if not os.path.exists(p):
            continue
        try:
            items = json.load(io.open(p, encoding="utf-8"))
        except Exception:
            continue
        for x in items or []:
            note = (x.get("note") or "").strip()
            text = (x.get("text") or "").strip()
            kind = _PATCH_HINT.get(x.get("kind") or "", x.get("kind") or "")
            if op == "add":
                body = text or note
                if not body:
                    continue
                shown = "新增%s：%s" % (kind or "建议", body[:60])
            else:
                trig = (x.get("trigger") or "")[:24]
                if not note and op != "del":
                    continue
                if not note and not trig:
                    continue
                reason = note if len(note) <= 40 else note[:40] + "…"
                if op == "del" and not note:
                    # 只划掉、没写理由是最常见的删除（本项目三条音乐删除都是空
                    # note）。按 note 过滤会把它们全丢掉，`drop_user_owned` 拿
                    # 不到行号，这一段又被交回给模型——他说不要的地方会被判留。
                    shown = "删除：%s" % trig
                elif op == "pos":
                    # position_fixes 的 note 是「3行之后」这类位移说明，
                    # 套「原 → 新」句式会被读成「改成3行之后」，语义全错。
                    shown = "移动：%s" % reason
                else:
                    # 备注里已含判断理由的优先（「主角的笑由声音演员录」> 「改成X」）
                    shown = ("%s → %s" % (trig, reason)).strip(" →")
            out.append({"chapter": x.get("chapter") or "", "line": x.get("line") or "?",
                        "kind": kind, "op": op, "note": shown})
    # 按行号排，同章的处置聚在一起：分章截断时不会只剩某一类补丁
    out.sort(key=lambda d: (str(d.get("chapter") or ""),
                            d["line"] if isinstance(d["line"], int) else 0))
    return out[:limit]


def load_tone_card(pdir):
    """读项目内 `基调卡.json`（单卡结构），转成提示词用的 (名字, card)。

    不能走 tone_layer.tone_for_book：它期待的是「模板库」结构（books 字段），
    项目卡是单卡，匹配结果永远是 (None, None)——判断层因此拿不到基调，实测
    同一章在「有基调偏好/无基调偏好」下结论相反（M2 空灵一段：删 vs 留）。
    """
    p = os.path.join(pdir or "", "基调卡.json")
    if not pdir or not os.path.exists(p):
        return None
    try:
        card = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return None
    name = (card.get("one_line")
            or " · ".join(card.get("tone_tags") or [])
            or " / ".join(card.get("category") or []))
    return (name if isinstance(name, str) else "", card)


# ---------------------------------------------------------------------------
# 3. 提示词：约束 + 补丁示例 + 候选
# ---------------------------------------------------------------------------
def _stop_rules_text():
    """音乐停止点判据：由 tone_schema.stop_block() 单一真源生成。

    过去 _SYS 手写了一段只覆盖 common/keep 的停止点说明，rare 两条（未换
    场景的情节反差、环境音乐源自己结束）一直没进提示词。这里改为直接调用
    单一真源；tone_schema 不可用或渲染失败时静默降级到一段等价内置文案，
    绝不许让判断层因为读不到枚举而崩掉。
    """
    try:
        import tone_schema as TS
        return TS.stop_block() + "\n"
    except Exception:
        return (
            "常见停止点（默认按这个判，音乐要停）：情绪平缓下来、不需要继续维持；"
            "情绪或氛围要转换之前；场景转场。\n"
            "转场时也不要停的情形（优先于上面）：强烈的情绪跨场景延续；"
            "同一大场景里的不同小场景；虚实转换。\n"
            "少见但要认得（同样要停）：没换场景但情节反差；环境里的音乐源自己结束。\n"
        )


_SYS = (
    "你是有声书后期编辑，负责判断音乐与音效该不该出现在指定位置。\n"
    "判断依据依次是：本书风格基调 > 本书规则 > 评审取舍（示例）> 原文语境。\n"
    "【本书规则】是从这位制作人的评审处置里提炼出来的，代表这本书的口味，\n"
    "比逐条示例更该遵守——示例只说明「那几行当时怎么改」，规则说明「这本书要什么」。\n"
    "音效只来自动作、环境、氛围、情绪；名词本身不发声（提到「龙」「马」「玻璃」不等于有声音）。\n"
    "主要角色的笑、哭、喊由配音演员录制，不算音效；只有群众、怪物、道具发出的才算。\n"
    "转场只在这三种情况下成立：地点转换、时间跳跃、情绪反转。平淡的叙述不是转场。\n"
    "音乐有三种作用：环境（场景里在演奏/播放/吟唱，有源可听）、"
    "氛围（场景总体感觉：热闹/宁静/压抑/庄严）、情绪（替角色说内心）。\n"
    "环境音乐是场景的一部分，不能因为「它不反映情绪」判删；"
    "情绪也不是唯一依据——没有明确情绪时，氛围本身就是起乐的理由"
    "（光线、气味、天气、空间、场所都算）。只有纯说明、纯对白、纯动作清单才不需要音乐。\n"
    + _stop_rules_text()
    + "环境底噪与场景长音效已经由规则层铺好（室内外、地形、时间、季节、噪音源），\n"
    "你只判单点音效，不要重复给环境声。\n"
    "【评审取舍】和【本段内用户已做的处置】是用户拍板的定论，不得推翻：\n"
    "用户标了「新增」的，是这一段里已经存在的音乐/音效，不要当成空白段再判；\n"
    "用户标了「删除」的，已经不在成品里了，不要再算进来。\n"
)


_FW_CACHE = {}


# P0-2：紧凑判定口径。后续批（_cont）与第二遍音乐（brief）都要自带这一块。
# 为什么不能靠「第一批已经说过」：后端每次 complete 只发 [system, user] 两条，
# 没有跨轮历史（local_analyze.py:534-543），上一批的判据不会自动进下文。
# 内容与 build_prompt 里的整块 keep_rule 同义，只是压短；改口径时两处同改。
# 留 `【判定口径` 抬头是有意的：自测拿它判断「这一批有没有判据」。
_KEEP_RULE_COMPACT = (
    "【判定口径（务必遵守）】\n"
    "· 音效对上原文的具体动作/道具/声源就留；不要因为「可有可无」而删。\n"
    "· 音乐作用是「情绪」不等于该删；只有纯信息交代、或与本章基调明显冲突才删。\n"
    "· 判删的理由只能是「原文没这个声音 / 这段音乐无处安放」，不是「不确定」。\n\n"
)


def _family_words():
    """模板库层的族词表（`book_tone.json` 顶层），用于 role_word → 族名。

    单张基调卡里没有 `family_words`（它在库层，跟书卡走的是两个文件），
    所以这里单独读一次并缓存；读不到就让调用方退回「不写族方向」，
    绝不能让判断层因为读不到词表而崩掉。
    """
    if _FW_CACHE:
        return _FW_CACHE.get("w") or {}
    try:
        import tone_layer
        lib = tone_layer.load_tone()
        _FW_CACHE["w"] = lib.get("family_words") or {}
    except Exception:
        _FW_CACHE["w"] = {}
    return _FW_CACHE["w"]


def _family_of_word(word):
    if not word:
        return ""
    for fam, words in _family_words().items():
        if word in words:
            return fam
    return ""


def _family_line(card, word, limit=72):
    """某一段该用哪一族的方向（这一族的 cue 前 limit 字）。

    为什么要把族话术喂给判断层：判断层过去只拿到 `palette.core` 一句话，
    11 个族 1290 字的「什么编制、什么推法、什么质感」全没进去。模型因此
    不知道这本书的「恐惧」和「压迫」不是同一种声音，只能凭通用直觉判删。
    按段选族而不是整包塞：单族 120 字，一批 6 段最多多 700 字，上下文够。
    """
    if not isinstance(card, dict):
        return ""
    fam = _family_of_word(word)
    if not fam:
        return ""
    cue = ((card.get("families") or {}).get(fam) or {}).get("cue") or ""
    if not cue:
        return ""
    cue = re.sub(r"\s+", " ", cue).strip()
    if len(cue) > limit:
        cue = cue[:limit] + "…"
    return "本书「%s」族的方向：%s" % (fam, cue)


def _class_block(card):
    """大风格 → 提示词两三行（这本书该往哪个方向偏）。

    用户 2026-11-15：「小说的大风格只能是音效和音乐的类型提示，一定程度帮到我们
    选择大致范围，或者说音效和音乐选择上的重心」。判断层过去完全没有这个概念，
    模型不知道「中式古典的书不该铺电子鼓」，只能按普通有声书的直觉判。
    老卡没有 category/genre_class 字段时返回空串，不报错也不瞎猜。
    """
    try:
        import tone_schema as TS
    except Exception:
        return ""
    cat = cls = ""
    if isinstance(card, dict):
        cat = card.get("category") or ""
        cls = card.get("genre_class") or ""
    cls = cls or TS.class_of(cat)
    info = TS.GENRE_CLASSES.get(cls)
    if not info:
        return ""
    out = []
    m = info.get("music") or {}
    if m.get("share") and m.get("primary"):
        names = [TS.MUSIC_STYLES[k]["label"] for k in m["primary"]
                 if k in TS.MUSIC_STYLES]
        if names:
            out.append("音乐重心：%s，约占 %d%%，其余类型只作偶尔换口味" % (
                "、".join(names), int(round(m["share"] * 100))))
    s = info.get("sfx") or {}
    if s.get("focus"):
        out.append("音效重心：%s" % "、".join(s["focus"]))
    km = s.get("keep_modern")
    if isinstance(km, (int, float)) and km < 1.0:
        out.append("现代类音效（车/机/手机/电器）几乎不出现，但留 %d%% 给异术"
                   % int(round(km * 100)))
    # note 一律输出：有占比的类别（西式古典/未来科幻）靠它补「西幻中式音乐
    # 约 10%」「纯古典或纯电子为主」这类细节；无占比的类别（现代近代/穿越/
    # 混杂）靠它定方向。只取数据里已有的文字，不另行编造比例或风格名。
    mnote = m.get("note") or ""
    if mnote:
        out.append(mnote if len(mnote) <= 120 else mnote[:120] + "…")
    # 混杂类型的 per_world / substyles：每个世界各一套，子类风格按数据列。
    if m.get("per_world"):
        bits = []
        for sub, styles in (m.get("substyles") or {}).items():
            labs = [TS.MUSIC_STYLES[k]["label"] for k in (styles or [])
                    if k in TS.MUSIC_STYLES]
            bits.append("%s：%s" % (sub, "、".join(labs) if labs else "按各自设定"))
        out.append("多世界：每个世界各用一套音乐风格，互不混用"
                   + ("（" + "；".join(bits) + "）" if bits else ""))
    # sfx.note：未来科幻的「虚构音效/氛围而非实录」等取向都在这里。
    snote = s.get("note") or ""
    if snote:
        out.append(snote if len(snote) <= 120 else snote[:120] + "…")
    if not out:
        return ""
    return "大风格：%s\n%s" % (info["label"], "\n".join(out))


def _tone_block(tone):
    if not tone:
        return "（未指定基调）"
    name, card = tone[0], (tone[1] if len(tone) > 1 else None)
    if isinstance(name, dict):                 # make_ctx 给的是 (tone_dict, card)
        card = card if isinstance(card, dict) else name
        name = name.get("name") or name.get("book") or name.get("tone") or ""
    if not isinstance(card, dict):
        card = {}
    core = (card.get("core") or card.get("mood_core") or
            card.get("one_line") or card.get("tone_tags") or
            (card.get("palette") or {}).get("core") or "")
    avoid = card.get("avoid") or card.get("mood_avoid") or card.get("avoid_tags") or ""
    lines = ["基调：%s" % (name or "未指定")]
    if isinstance(core, (list, tuple)):
        core = "、".join(str(x) for x in core)
    if isinstance(avoid, (list, tuple)):
        avoid = "、".join(str(x) for x in avoid)
    if core:
        lines.append("偏好：%s" % core)
    if avoid:
        lines.append("避免：%s" % avoid)

    # 音乐政策：直接回答「该不该有音乐、该有多少」，是判删的标尺。
    # 过去整段缺失——模型只能按普通有声书的直觉猜，判删率因此飘忽。
    # 老卡没有这个字段：用通用默认，别让「没填过」变成「没有标尺」。
    mp = card.get("music_policy") or getattr(tone_layer, "MUSIC_POLICY_DEFAULT", {}) or {}
    bits = []
    per = mp.get("keep_per_chapter") or []
    if isinstance(per, (list, tuple)) and len(per) == 2:
        bits.append("每章大致保留 %s–%s 段" % (per[0], per[1]))
    elif per:
        bits.append("每章大致保留 %s 段" % per)
    if mp.get("no_music_when"):
        bits.append("这些情况不出乐：%s" % "、".join(mp["no_music_when"]))
    if mp.get("long_hold_when"):
        bits.append("这些情况可以长铺：%s" % "、".join(mp["long_hold_when"]))
    if bits:
        lines.append("音乐政策：%s" % "；".join(bits))

    # 音效密度：这本书本来就密，别按「音效越少越好」的通用直觉删。
    sp = card.get("sfx") or {}
    dense = []
    if sp.get("lines_per_100"):
        dense.append("全书约 %s 行/百行" % sp["lines_per_100"])
    ratio = sp.get("special_ratio") or []
    if isinstance(ratio, (list, tuple)) and len(ratio) == 2:
        dense.append("特殊音效占 %d%%–%d%%" % (ratio[0] * 100, ratio[1] * 100))
    if sp.get("fill_allowed"):
        dense.append("允许单场铺满")
    if dense:
        lines.append("音效密度：%s" % "、".join(dense))
    note = sp.get("style_note") or ""
    if note:
        lines.append("音效取向：%s" % (note if len(note) <= 80 else note[:80] + "…"))

    fams = list((card.get("families") or {}).keys())
    if fams:
        lines.append("本书音乐族：%s" % "、".join(fams))
    # 大风格放在最后：它回答的是「往哪个方向偏」，读完全部细节再看最有用。
    cb = _class_block(card)
    if cb:
        lines.append(cb)
    return "\n".join(lines)


def _patch_block(patches, limit=8):
    """评审取舍当示例喂给模型——这是规则做不到的那部分。"""
    if not patches:
        return "（暂无评审意见）"
    out = []
    for p in patches[:limit]:
        note = (p.get("note") or "").strip()
        if not note:
            continue
        out.append("- %s%s %s：%s" % (
            ("第%s章 " % p["chapter"]) if p.get("chapter") else "",
            "L%s" % p.get("line", "?"),
            p.get("kind") or "", note[:60]))
    return "\n".join(out) if out else "（暂无评审意见）"


def _rules_block(rules):
    """本书规则 → 提示词段落。由 book_rules 从用户处置里提炼，换书自动重提炼。"""
    if not rules:
        return ""
    try:
        import book_rules
        return book_rules.as_prompt(rules)
    except Exception:
        out = []
        for r in rules[:10]:
            if isinstance(r, dict) and r.get("text"):
                out.append("- %s" % r["text"])
        return "\n".join(out)


def _card_of(tone):
    """tone 的两种形态（(名字, 卡) / 单卡 dict）都取出卡本体。"""
    if not tone:
        return {}
    if isinstance(tone, dict):
        return tone if "families" in tone or "palette" in tone else {}
    if isinstance(tone, (list, tuple)) and len(tone) > 1 and isinstance(tone[1], dict):
        return tone[1]
    return {}


def _skel_lines(skeleton, lines):
    """骨架行 → 紧凑文本：`L3 德亚（动作）[声：木门开合]`。

    配乐/音效判断要的不是台词全文——它要的是「这行有没有人声、边上有什么动作、
    有没有声源词」。台词只留一个很短的引子（判情绪用），动作留句首（判场景用），
    声源词必须全留（音效候选就靠它）。这样一行的预算固定，比原文的 80 字切片短。
    """
    parts = []
    for ln in lines:
        r = (skeleton or {}).get(ln) or (skeleton or {}).get(str(ln))
        if r is None:
            continue
        segs = ["L%d" % ln]
        if r.get("who"):
            segs.append(r["who"])
        if r.get("say"):
            segs.append("『%s』" % r["say"][:14])
        if r.get("act"):
            segs.append("（%s）" % r["act"][:20])
        if r.get("sounds"):
            segs.append("[声:%s]" % "、".join(r["sounds"]))
        parts.append(" ".join(segs))
    return "\n".join(parts)


def build_prompt(chapter, cands, tone, patches, rules=None, mood="", voice="",
                 skeleton=None, brief=False):
    text_at = _text_at(chapter)
    card = _card_of(tone)
    blocks, asks = [], []

    def _ctx(lines):
        # 有骨架就用骨架（谁/说什么/什么声），没有才回退到原文切片。
        # 云端与本地 4B 走同一条路：骨架是纯字符串拼装，不依赖算力。
        if skeleton:
            return _skel_lines(skeleton, lines)
        return _frag(text_at, lines)

    for i, m in enumerate(cands["music"], 1):
        seg_p = _seg_patches(m, patches)
        # 作用域与描述词以正文为准：分析阶段的标签是按「片」给的，与段首未必相符
        # （139 行的开场戏里一句「战栗」就能把整段标成情绪·恐惧）。判断层若按错
        # 标签裁，环境音乐会被当成「不反映情绪」删掉、氛围段会被当成情绪段处理。
        # 用与渲染层同一个函数，判断层看到的就成品最终要写的那一个。
        _role = m.get("role") or "氛围"
        _word = m.get("role_word") or ""
        try:
            _hit = tone_layer.scan_scene_music(
                tone_layer.segment_text(chapter, m))
            if _hit and _hit[0]:
                _role, _word = _hit[1], _hit[0]
        except Exception:
            pass                              # 判不出来就用分析阶段的标签
        lbl = _word or m["genre"] or "未定"
        if m["genre"] and m["genre"] != lbl:
            lbl += "·" + m["genre"]          # role_word 与 genre 相同时别写成「诡谲·诡谲」
        head = "[M%d] 音乐段 L%d–L%d，当前候选：%s（%s）" % (
            i, m["start"], m["end"], lbl, _role)
        fam = _family_line(card, _word or m.get("genre") or "")
        if fam:
            head += "\n" + fam
        if m.get("tr"):
            # 段末正好压着转场：这里才需要判「停不停」。
            # 不在转场处一律不提问——每段都问「停|续」会让模型以为「能停就该停」，
            # 实测小模型会照着答「停」，等于把长铺全砍断。
            head += "\n【本段结束处有转场】这一处的音乐停不停？"
        if seg_p:
            # 段内已有用户处置时，必须连处置一起给：长段的原文采样只有
            # 首尾几行，光看原文会以为整段是一段音乐铺到底。
            head += "\n【本段内用户已做的处置（定论）】\n" + "\n".join(seg_p)
        blocks.append(head + "\n" + _ctx(_seg_lines(m, text_at)))
        if m.get("tr"):
            asks.append("M%d 留|删 停|续 [作用域] [描述词]" % i)
        else:
            asks.append("M%d 留|删 [作用域] [描述词]" % i)

    # 转场与音效候选共用一段窗口：同一行常被多个候选的 ±CTX 覆盖，
    # 逐候选重复渲染等于同一句话发好几遍（实测第一章 42 行窗口只 34 行不同，
    # 重复 8 行；整章合起来能省 16%）。合并成一张行号表，只渲染一次，
    # 每个候选只写自己的行号与理由。
    _tl_lines = set()
    for _t in cands["transitions"]:
        _tl_lines |= set(range(_t["line"] - CTX, _t["line"] + CTX + 1))
    for _s in cands["sfx"]:
        _tl_lines |= set(range(_s["line"] - CTX, _s["line"] + CTX + 1))
    _tl_lines = sorted(_tl_lines)

    for i, t in enumerate(cands["transitions"], 1):
        blocks.append("[T%d] 候选转场 L%d（规则判为「%s」：%s）" % (
            i, t["line"], t["kind"] or "未定", t["why"]))
        asks.append("T%d 是|否 <地点|时间|情绪>" % i)

    for i, s in enumerate(cands["sfx"], 1):
        blocks.append("[S%d] 候选音效 L%d：%s" % (
            i, s["line"], "、".join(s["sounds"])))
        asks.append("S%d 留|删" % i)

    if _tl_lines:
        blocks.append("【候选附近原文】（上面的 T/S 候选按行号对照这里）\n"
                      + _ctx(_tl_lines))

    rb = _rules_block(rules)
    # 描述词修正：候选的描述词是 md（0.6B 分析阶段）给的，它按字面词判断——写「死灵
    # 学派」的晴天早晨也会给「诡谲、阴森」。本章基调是 4B 通读后判的，比它可信，
    # 所以允许在明显打架时改一个词。只给基调自己的感觉词，**不给自由发挥的空间**；
    # 拿不准就不写、沿用候选（真阴森的段落照样能留诡谲）。
    word_hint = ""
    if mood:
        try:
            import tone_schema as _TS
            _mi = _TS.mood_info(str(mood).split("+")[0])
            _feels = [x for x in str(_mi.get("feel") or "")
                      .replace("，", "、").split("、") if x]
        except Exception:
            _feels = []
        if _feels:
            word_hint = ("【描述词修正】候选的描述词如果和本章基调明显不符，"
                         "可以在回答里补一个描述词，只能从「%s」里挑；"
                         "拿不准就不写，沿用候选。\n\n" % "、".join(_feels))
    # 分批抬头：一批 6 项时模型看不到「这一章还有别的音乐」，
    # 于是会把「本批这几段」当成整章——整章清空有一半成因在这里。
    scope = ""
    tot, span = cands.get("_total"), cands.get("_span")
    if tot and span and cands.get("music"):
        scope = "（本章音乐候选共 %d 段；本批为第 %d–%d 段）" % (tot, span[0], span[1])
    # 转场判据：旧版只给候选和 ±3 行上下文就问「是|否」，实测第 2–10 章
    # 规则给的 28 个候选里 20 个被盖章、其中约 13 个是回溯/场景内移动/对白情绪
    # 这类「词面上像换场、戏上没换场」的句子。判据写进 prompt，规则层收敛后
    # 这一层仍能把漏网的拦下来。
    trans_rule = ""
    if cands.get("transitions"):
        trans_rule = (
            "【怎么判转场】转场 = 戏里的场景真的换了地方、时间明显跳跃、"
            "或整场情绪基调反转。下面这些**不算转场，答「否」**：\n"
            "  · 对白或转述里提到位移（「你几点到达那里」「他说他跑回家了」）\n"
            "  · 回溯讲背景（「来到这个世界的第二天」「使他可以来到灵界」「回到梦境的原因」）\n"
            "  · 场景内的小移动（「来到他面前」「朝四周走去」「房间里多出了一个人」）\n"
            "  · 物体被移动而非人在移动（「拿起一颗塞进了嘴里」「挖出了六具尸骸」）\n"
            "  · 位移词写在句尾、人还没真正到场（「看着车消失在街角，然后回到房间」）\n"
            "  · 单个角色的表情或心理推进（「跃跃欲试」「并不寄予希望」）不等于整场情绪反转\n"
            "  · 旁人进出一间已有场景而视角人物没动（「魏东不敢再吭声，退出办公室」\n"
            "    「包间门被推开，走进来一位年轻男人」）\n"
            "  · 打算 / 念头 / 泛论里的位移（「得赶回去录档案」「冲进去看便知」\n"
            "    「都说进警局不易…进了刑侦队」）——人还没动，不是换场\n\n"
        )
    # 留/删二分类必须先把「什么情况下才删」说死。实测 Qwen3.5-4B 在原 prompt 下
    # 会把音乐删掉 68%：示例写「S1 删」它就照抄「删」，又把「作用域=情绪」当成
    # 删除依据，连原文明写的开门/挣扎/拖行音效都一并删掉。三条口径 + 示例改「留」
    # 后删除率回到 17%，且比 Qwen3 判得准（详见 .build/P3e_判断层AB_与换模型结论.md）。
    keep_rule = (
        "【判定口径（务必遵守）】\n"
        "· 候选音效若与原文里的具体动作、道具、声源直接对应（开门、脚步、挣扎、拖行、"
        "碰撞、液体、机械运转…），**必须留**；不要因为「可有可无」而删。\n"
        "· 音乐段的作用域是「情绪」时，**不代表该删**。本书允许用音乐替角色表达内心"
        "（恐惧、紧张、悲愤都是常见配乐点），只有这段是纯信息交代、或与本章基调明显冲突时才删。\n"
        "· 判「删」的理由必须是「原文里没有这个声音 / 这段音乐无处安放」，不是「不确定」。\n\n"
    )
    # brief = 本章的第二遍（音乐）：第一遍已经把本书基调、本书规则、评审示例、
    # 转场判据、留删口径都发过一次，第二遍只做音乐取舍，再发一遍纯属重复。
    # 但【本章基调】必须留——Review Focus 4：没有它，长铺音乐段会被判成情绪段。
    #
    # P0-2：这里过去假设「第二遍在同一段对话里」，于是把【判定口径】也省掉了。
    # 实测 LocalServerBackend.complete 每次只发 [system(user 批)] 两条消息，
    # 后端**没有任何跨轮历史**（local_analyze.py:534-543）。结果是最关键的那
    # 一遍音乐判断，恰好丢掉了把删除率从 68% 压到 17% 的三条口径。
    # 所以精简版必须自带一份紧凑口径，不能靠记忆。
    if brief:
        body = (
            _mood_line(mood)
            + word_hint
            + _KEEP_RULE_COMPACT
            + "【候选点】" + scope + "\n" + "\n\n".join(blocks) + "\n\n"
            + "【回答格式】每个候选一行，按顺序，不要解释、不要多余文字：\n"
            + "\n".join(asks) + "\n"
            "示例：M1 留 氛围\nM2 删\n"
        )
        return body
    # 同章后续批（_cont）：本书基调/本书规则/评审示例这几块属于「整本书的口味」，
    # 同章内不变，第一批发过即可。但判法（转场三条 + 留删口径）必须每批自带：
    # 后端不带对话历史，「判法与前面几批相同」这句空指代对小模型等于没给判据。
    # 只保留【本章基调】——它决定音乐段的取舍方向，缺了会判错（Review Focus 4）。
    if cands.get("_cont"):
        body = (
            _mood_line(mood)
            + word_hint
            + (trans_rule if cands.get("transitions") else "")
            + _KEEP_RULE_COMPACT
            + "【候选点】" + scope + "\n" + "\n\n".join(blocks) + "\n\n"
            + "【回答格式】每个候选一行，按顺序，不要解释：\n"
            + "\n".join(asks) + "\n"
        )
        return body
    body = (
        "【本书基调】\n" + _tone_block(tone) + "\n\n"
        + _mood_line(mood)
        + word_hint
        + (("【本书规则】\n" + rb + "\n\n") if rb else "")
        + "【评审取舍（示例）】\n" + _patch_block(patches) + "\n\n"
        + (voice or "")
        + trans_rule
        + "【候选点】" + scope + "\n" + "\n\n".join(blocks) + "\n\n"
        + keep_rule
        + "【回答格式】每个候选一行，按顺序，不要解释、不要多余文字、不要新增候选：\n"
        + "\n".join(asks) + "\n"
        "示例（只给格式，内容按实际候选判断）：\n"
        "M1 留 氛围\nM2 留 氛围 明快\nM3 删\nT1 是 地点\nS1 留\n"
    )
    return body


def _mood_line(mood):
    """本章基调 → 一行上下文。没有基调（老项目没跑过判基调）就返回空串。

    为什么值得单独给一行：整章基调是「这一章整体什么感觉」，而逐段候选只能
    看到 ±几行。不给它，模型会把一章里唯一的轻松段落也按全书基调压暗。

    mood 可能是「主+次」复合串（"light+weird"）：主基调定取舍，次基调只当暗流。
    没有这一层，一章「轻松为主、底下发凉」的戏会被判成纯轻松，音乐就飘了。
    """
    try:
        import tone_schema as TS
    except Exception:
        return ""
    keys = [p for p in str(mood or "").split("+") if TS.mood_key(p)]
    infos = [TS.mood_info(k) for k in keys]
    if not infos:
        return ""
    if len(infos) == 1:
        mi = infos[0]
        return "【本章基调】%s（%s）——判断时以此为准：%s\n\n" % (
            mi["label"], mi["hint"], mi["verdict"])
    a, b = infos[0], infos[1]
    return ("【本章基调】%s为主（%s），底下另有%s的暗流（%s）——"
            "以%s为准：%s；%s只作底色，不要喧宾夺主\n\n" % (
                a["label"], a["hint"], b["label"], b["hint"],
                a["label"], a["verdict"], b["label"]))


# ---------------------------------------------------------------------------
# 4. 解析：逐行「M1 留 氛围 空灵」/「T1 是 地点」/「S1 删 厮杀」
# ---------------------------------------------------------------------------
_RE_LINE = re.compile(r"^\s*([MTS])\s*(\d+)\s+(.+?)\s*$")

# P0-4：回答动词的正/反义词表。只认这些，认不出就弃权。
# 为什么必须列全：过去是「不是留就删」——模型写「保留」「Keep」「删除」这类
# 同义说法时，整行音效被删、转场被判否、音乐被判删，而日志一切正常。
# 弃权的语义：这一条裁定不采纳，该候选沿用规则结果（规则结果不是空，
# 所以不违反「绝不留空」）。
_YES_WORDS = ("留", "保留", "是", "是的", "对", "要", "需要", "有", "确定",
              "keep", "retain", "stay", "y", "yes", "true", "1", "ok", "√")
_NO_WORDS = ("删", "删除", "去掉", "取消", "否", "不", "不是", "没有", "无需",
             "无用", "不算",
             "drop", "cut", "remove", "delete", "discard", "n", "no",
             "false", "0", "×")


def _verdict_word(verdict):
    """回答首词 → True(正) / False(反) / None(认不出，弃权)。

    先归一化再比：去掉标点与空白、转小写，避免「保留，。」这种尾巴影响判定。
    """
    w = re.sub(r"[^\w一-鿿]", "", str(verdict or "")).strip().lower()
    if not w:
        return None
    if w in _YES_WORDS:
        return True
    if w in _NO_WORDS:
        return False
    # 「保留一下」「删除掉」这类带后缀的说法：只在词表命中时算数，
    # 不做前缀模糊匹配——「不用」与「不用删」是两回事，模糊匹配会误判。
    for x in _YES_WORDS:
        if len(x) > 2 and w.startswith(x):
            return True
    for x in _NO_WORDS:
        if len(x) > 2 and w.startswith(x):
            return False
    return None


def parse_reply(text, cands):
    """返回 {music:{idx:verdict}, transitions:{line:verdict}, sfx:{line:[drop]}}。"""
    out = {"music": {}, "transitions": {}, "sfx": {}}
    for raw in (text or "").splitlines():
        m = _RE_LINE.match(raw)
        if not m:
            continue
        tag, num, rest = m.group(1), int(m.group(2)), m.group(3).strip()
        # 复读提示词的模板行不是回答。实测 0.5B 整段复读「T1 是|否 <地点|时间|情绪>」
        # 「S1 是|删」，过去被拆成 parts=['是','否'] 取首项——于是转场全判「是」、
        # 音效全判「删」、音乐全判「留」，判断层静默失效还改了成品，而日志里一切正常。
        # 占位符（竖线/尖括号/方括号）在真实回答里不会出现。
        if any(ch in rest for ch in "|<>[]"):
            continue
        parts = rest.replace("|", " ").split()
        if not parts:
            continue
        verdict = parts[0]
        tail = parts[1:]
        if tag == "M":
            if not (1 <= num <= len(cands["music"])):
                continue
            seg = cands["music"][num - 1]
            keep = _verdict_word(verdict)
            if keep is None:
                # P0-4：认不出正反就弃权——音乐按规则结果（通常保留），
                # 不能因为模型写了个没见过的词就把它删掉。
                continue
            # 段末有转场时多一个「停|续」位。只认这两个字本身：
            # 小模型爱写「停 断」「续 接」，放进去会把作用域位挤掉。
            stop = ""
            if tail and tail[0] in ("停", "续"):
                stop = "stop" if tail[0] == "停" else "keep"
                tail = tail[1:]
            # 作用域只认三个值，风格词一律沿用候选——0.6B 会凭空写「风格」「氛围感」
            # 这类词，放进去就是给成品塞垃圾描述（实测 M1 被写成「留 氛围 风格」）。
            role = next((x for x in tail if x in ("环境", "氛围", "情绪")), "")
            # 描述词只能来自 tone_layer 的受控词表（88 个音乐情绪标签词）。
            # 词表外一律忽略、沿用候选：用户明确否决文学性描写，宁可不动，
            # 也不让模型把「阴森到骨子里」这种句子塞进成品。
            word = seg["role_word"]
            try:
                import tone_layer as _TL
                _vocab = _TL.MUSIC_MOOD_WORDS
            except Exception:
                _vocab = ()
            for x in tail:
                if x in ("环境", "氛围", "情绪"):
                    continue
                if x in _vocab:
                    word = x
                    break
            out["music"][seg["start"]] = {
                "keep": keep,
                "role": role or seg["role"],
                "word": word,
                "stop": stop,
            }
        elif tag == "T":
            if not (1 <= num <= len(cands["transitions"])):
                continue
            t = cands["transitions"][num - 1]
            yes = _verdict_word(verdict)
            if yes is None:
                continue                 # P0-4：认不出的动词弃权，沿用规则的转场标记
            # 只采纳「是/否」，类别仍用规则判的：0.6B 分不清地点/时间/情绪，
            # 实测第三章 5 个转场（含 2 个情绪反转）全被它答成「地点」。
            out["transitions"][t["line"]] = {"is": yes, "kind": t["kind"]}
        elif tag == "S":
            if not (1 <= num <= len(cands["sfx"])):
                continue
            s = cands["sfx"][num - 1]
            # 判「删」就删整行：0.6B 没有能力从多个声名里挑哪一个，
            # 让它填声名只会照抄示例（实测答出候选里根本没有的「厮杀」）。
            keep = _verdict_word(verdict)
            if keep is None:
                continue                 # P0-4：认不出的动词弃权，这一行音效保持原样
            drop = [] if keep else list(s["sounds"])
            out["sfx"][s["line"]] = drop
    return out


# ---------------------------------------------------------------------------
# 5. 缓存
# ---------------------------------------------------------------------------
def fingerprint(chapter, tone, patches, grade="", mood="", voice=""):
    """指纹只认「会让这一章的结果不一样」的输入：正文、基调、补丁、档位、基调、
    选段标注。

    刻意**不含 JUDGE_VERSION**（12-12 用户定）：规则升级不再自动把全书打成
    未命中、被动重判一遍。旧版判据的裁定该怎么处理由用户决定——要按新口径
    重判，把 `run_project(..., force=True)` 的 force 打开即可。
    """
    h = hashlib.sha256()
    h.update((chapter.get("title") or "").encode("utf-8"))
    for p in chapter.get("paragraphs") or []:
        h.update(("%s\x01%s\x02" % (p.get("line"), p.get("text") or "")).encode("utf-8"))
    # P0-5：基调卡不再只取名字/标识。旧写法只哈希 name/id，而 _tone_block
    # 实际把 core / avoid / palette / families / music_policy / sfx 密度全发进了
    # 提示词（judge.py:483-546）。用户改了卡里的音乐政策、名字却没变时，旧裁定
    # 会继续命中——「改了卡却判旧结论」是这个层最隐蔽的一类故障。
    # 代价：指纹一变，已有缓存全部失效，每本书重判一次（已确认接受）。
    # 只取发进提示词的那几个字段，且 sort_keys 序列化：卡里其它字段（备注、
    # 时间戳）不该造成无谓重判。
    tone_sig = ""
    if tone:
        t0 = tone[0] if len(tone) > 0 else None
        c1 = tone[1] if len(tone) > 1 else None
        tone_sig = (t0.get("name") or t0.get("id") or "") if isinstance(t0, dict) else str(t0 or "")
        if isinstance(c1, dict):
            tone_sig += "|" + str(c1.get("name") or c1.get("id") or "")
        card = _card_of(tone)
        if card:
            try:
                tone_sig += "|" + json.dumps(
                    {k: card.get(k) for k in
                     ("core", "mood_core", "avoid", "mood_avoid", "palette",
                      "families", "music_policy", "sfx", "category")},
                    ensure_ascii=False, sort_keys=True, default=str)
            except Exception:
                tone_sig += "|" + repr(sorted(card.keys()))
    h.update(tone_sig.encode("utf-8"))
    h.update(json.dumps(patches or [], ensure_ascii=False, sort_keys=True).encode("utf-8"))
    h.update(str(grade or "").encode("utf-8"))
    # 本章基调变了，判据就变了，旧裁定作废。
    # 只在传了 mood 时才参与哈希：不传 mood 的老调用指纹不变，既有缓存照常命中。
    if mood:
        h.update(("mood\x01%s" % mood).encode("utf-8"))
    # 人工选段标注变了，旧裁定（尤其是人声是不是音效）不能沿用。
    if voice:
        h.update(("voice\x01%s" % voice).encode("utf-8"))
    return h.hexdigest()[:16]


def cache_path(pdir):
    return os.path.join(pdir, CACHE_NAME)


def _keep_old_cache(p, old_ver):
    """判据版本升级：旧缓存照常作废，但先留一份带版本号的对照，绝不删用户数据。

    实测教训：10→11 时用户手上有整本 251 章的旧裁定，直接覆盖就没法对照新旧口径。
    旁路写失败绝不中断主流程（沿用状态文件那套原则）；已有对照文件不覆盖。

    注意（12-12）：`load_cache` 已不再按版本号拒读，这里只在「模型档位切换」
    时调用（旧档位的裁定挂起前另存对照），不再因规则版本升级自动触发。
    """
    try:
        # 非法字符换成下划线而不是删掉：切换模型时 tag 形如「12_remote_deepseek_chat」，
        # 全删会拼成「12remotedeep」，对照文件名就看不出是哪个模型判的。
        tag = re.sub(r"[^0-9A-Za-z]+", "_", str(old_ver or "unknown")).strip("_")[:28] or "unknown"
        dst = os.path.join(os.path.dirname(p), "判断缓存_v%s_对照.json" % tag)
        if os.path.exists(dst):
            return dst
        with io.open(p, "rb") as src, io.open(dst, "wb") as out:
            out.write(src.read())
        return dst
    except OSError:
        return ""


def load_cache(pdir):
    """读判断缓存。**旧版本的也照读，不因版本号拒读。**

    版本升级不等于「用户要求重判」：判不判这本书由用户在页面决定（12-12）。
    旧缓存里的裁定行号与候选键仍然有效，出稿照常能命中；要按新口径重判，
    把 `run_project(..., force=True)` 的 force 打开即可（当前无页面入口）。
    """
    p = cache_path(pdir)
    if not os.path.exists(p):
        return {"version": JUDGE_VERSION, "chapters": {}}
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return {"version": JUDGE_VERSION, "chapters": {}}
    d.setdefault("chapters", {})
    return d


def save_cache(pdir, data):
    """原子写，失败绝不中断主流程（状态文件那套教训）。"""
    p = cache_path(pdir)
    tmp = "%s.%d.tmp" % (p, os.getpid())
    try:
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(data, ensure_ascii=False, indent=1))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True
    except OSError:
        try:
            with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(data, ensure_ascii=False, indent=1))
            return True
        except OSError:
            return False


# ---------------------------------------------------------------------------
# 6. 单章判断（缓存命中就直接返回）
# ---------------------------------------------------------------------------
def _normalize_verdict(v):
    """JSON 会把 int 键写成字符串；缓存读回来必须转回 int，
    否则 apply_verdict 用行号查不到裁定（实测缓存命中后裁定全丢）。"""
    out = {"music": {}, "transitions": {}, "sfx": {}}
    for k in ("music", "transitions", "sfx"):
        for key, val in (v or {}).get(k, {}).items():
            try:
                out[k][int(key)] = val
            except (TypeError, ValueError):
                continue
    return out


def _split_cands(cands, size=6):
    """候选太多时分批。**音乐独立成批；转场与音效可同批。**

    音乐段看的是「这段戏整体什么感觉、配不配乐」，转场/音效看的是「原文这
    一行有没有换场、有没有声源」——两者判据不同，混在一起会互相污染，所以
    音乐永远单独分批。

    转场与音效不必分开：两者都是基于原文的「有/没有」二分类，判据同一套，
    上下文也用同一张行号表（见 build_prompt）。分开批会让固定开销（本书基调
    / 章节基调 / 口径 / 格式，约 755 字）每类各付一次——实测 10 章里第二章
    只有 2 个候选却付了两次，纯浪费 18.8%。合并后按总数切批，仍带 `_total`
    与 `_span`，模型照样知道全局还有多少没送到。
    """
    music_all = list(cands.get("music") or [])
    groups = []
    for i in range(0, len(music_all), size):
        groups.append({"music": music_all[i:i + size], "transitions": [], "sfx": [],
                       "_total": len(music_all),
                       "_span": (i + 1, min(i + size, len(music_all)))})
    ts = ([("t", x) for x in (cands.get("transitions") or [])]
          + [("s", x) for x in (cands.get("sfx") or [])])
    for i in range(0, len(ts), size):
        part = {"music": [], "transitions": [], "sfx": []}
        for kind, item in ts[i:i + size]:
            part["transitions" if kind == "t" else "sfx"].append(item)
        groups.append(part)
    return groups


def judge_chapter(pdir, chapter, cands, tone, patches, backend, grade="",
                  use_cache=True, log=None, no_think=True, batch=6,
                  verdict_base=None, save=True, tag="", rules=None, mood="", voice="",
                  skeleton=None, brief=False):
    """返回 {"verdict": {...}, "cached": bool, "raw": str}，失败时 verdict 为空。

    verdict_base：本批之前的裁定（两遍判断时把第一遍的转场结论带进第二遍）。
    save：写不写缓存。分两遍跑时只有最后一遍落盘，避免同一 key 被写两次。
    tag：日志里的阶段名（「转场」「音乐+音效」）。
    mood：本章基调 key（tone_schema.CHAPTER_MOODS）。进了指纹，改了基调旧裁定自动作废。
    voice：本章人工选段标注（提示词 + 指纹），改标注后本章自动重判。
    """
    if tone is None:
        tone = load_tone_card(pdir)
    fp = fingerprint(chapter, tone, patches, grade, mood, voice)
    key = "%s#%s" % (chapter.get("title") or "?", fp)
    # 无论是否 force 都要先读磁盘：force 只表示「本章不认旧裁定」，
    # 写成 `{"chapters": {}}` 会让每章的 save 覆盖掉前面所有章，
    # 全书重算跑完只剩最后一章（实测 3 章只剩第 3 章）。
    cache = load_cache(pdir)
    if use_cache and key in cache["chapters"]:
        return {"verdict": _normalize_verdict(cache["chapters"][key]),
                "cached": True, "raw": "", "failed": 0, "bad": 0, "batches": 0}

    if not any(cands.values()):
        # 没有候选也要把上一遍的裁定带出去，否则两遍判断时第二遍会把转场结论清掉。
        base = {"music": {}, "transitions": {}, "sfx": {}}
        if verdict_base:
            for k in base:
                base[k].update((verdict_base.get(k) or {}))
        return {"verdict": base, "cached": False, "raw": "",
                "failed": 0, "bad": 0, "batches": 0}

    # Qwen3 默认开 thinking，<think> 内容会把输出吃光（实测返回空串）。
    # /no_think 是它的软开关，其他模型当普通文本忽略即可。
    sys_msg = "/no_think\n" + _SYS if no_think else _SYS
    t0 = time.time()
    verdict = {"music": {}, "transitions": {}, "sfx": {}}
    if verdict_base:
        for k in verdict:
            verdict[k].update((verdict_base.get(k) or {}))
    raws, failed, bad, nb = [], 0, 0, 0
    for _bi, part in enumerate(_split_cands(cands, batch)):
        nb += 1
        # 第一批发全套判据；同章后续批只发候选与本批上下文（固定开销省掉）。
        # brief（第二遍=音乐）本身就是精简版，不再叠加 _cont。
        if _bi > 0 and not brief:
            part["_cont"] = True
        prompt = build_prompt(chapter, part, tone, patches, rules, mood, voice,
                              skeleton=skeleton, brief=brief)
        try:
            meter.begin("配乐音效判断")
            raw = backend.complete(sys_msg, prompt)
        except Exception as e:                   # 模型挂了不能拖垮出稿
            failed += 1
            if log:
                log("判断层：模型调用失败（%s），本批按规则结果出稿" % e)
            continue
        got = parse_reply(raw, part)
        n_got = sum(len(v) for v in got.values())
        # 200 却解析不出任何裁定：返回空串、被 max_tokens 截断、或整段复读模板行。
        # 过去这种批 failed 不涨，于是「整章零裁定」被当成成功写进缓存，出稿时永远
        # 命中这份空裁定——界面显示判完了，实际一条都没判（与 cast 静默降级同类）。
        # 但「某一批没答」和「调用出错」要分开：前者是模型发挥问题，别的批拿到了
        # 就照常缓存（否则每次出稿都重判，云端等于每章白烧一遍）；后者可能是
        # 网络/Key 暂时故障，不落缓存、下次重试。
        if n_got == 0 and any(part.get(k) for k in ("music", "transitions", "sfx")):
            bad += 1
            if log:
                log("判断层：%s 这一批模型没给出可用裁定（%d 字），按规则结果出"
                    % (chapter.get("title") or "?", len(raw or "")))
            continue
        raws.append(raw)
        for k in verdict:
            verdict[k].update(got[k])

    if log:
        log("判断层：%s%s %d 候选 → %d 条裁定（%.1fs%s%s）" % (
            chapter.get("title"), "·" + tag if tag else "",
            sum(len(v) for v in cands.values()),
            sum(len(v) for v in verdict.values()), time.time() - t0,
            "，%d 批调用失败" % failed if failed else "",
            "，%d 批没给出裁定" % bad if bad else ""))

    # force（use_cache=False）只表示「不读旧的」，不代表「不写新的」。
    # 过去这里写成 `use_cache and not failed`，导致重算跑完裁定全丢，
    # 出稿 cached_verdict 永远拿不到，判断层白跑一轮。
    #
    # P0-3：坏批也不许落盘。原来写的是 `bad < nb`——3 批坏 2 批只剩 1 批裁定
    # 也照写缓存，之后 cached_verdict 永远命中这份缺三分之二的裁定，出稿一直
    # 显示「已判」；这正是「看起来跑完了」的那类静默失败。宁可下次重判，
    # 也不把半成品当成成品（云端多烧的那一点 token 买的是可发现性）。
    if save and not failed and bad == 0:
        cache["chapters"][key] = verdict
        save_cache(pdir, cache)
    elif save and (failed or bad):
        if log:
            log("判断层：%s 有 %d 批失败 / %d 批没给出裁定，本次不落缓存，下次重试"
                % (chapter.get("title") or "?", failed, bad))
    return {"verdict": verdict, "cached": False, "raw": "\n".join(raws),
            "failed": failed, "bad": bad, "batches": nb}


def cached_verdict(pdir, chapter, tone, patches, grade="", mood="", voice=""):
    """出稿时只读缓存，不调模型。没有缓存（或指纹不匹配）就返回 None，
    成品按规则结果出——出稿仍是秒级，判断在单独步骤里做。"""
    if not pdir:
        return None
    if tone is None:
        tone = load_tone_card(pdir)
    key = "%s#%s" % (chapter.get("title") or "?",
                     fingerprint(chapter, tone, patches, grade, mood, voice))
    cache = load_cache(pdir)
    hit = (cache.get("chapters") or {}).get(key)
    return _normalize_verdict(hit) if hit else None


GUARD_MIN_SEGS = 3      # 少于 3 段不拦：小样本没有统计意义，单段章本可能是纯说明


def guard_music_cut(music, verdict, policy=None, log=None):
    """单章判删上限：模型不能把一章的音乐删空。

    为什么要代码护栏，而不是只写进提示词：3.5B 实测 20 章里 9 章整章全删，
    0.5B 转场全盖章——「模型会遵守格式」不等于「模型会遵守语义约束」。
    提示词管效果，代码管底线。

    超限时**回填具象段、保留兜底段的删除**：兜底段（genre=氛围，规则层
    `rule_music` 生成的「氛围·空旷」）本来就是最该删的，实测 4B 对它判删
    42.9% 高于具象段 36.0%，这个结构是对的，不该被护栏打折。

    返回 (verdict, 回填条数)。policy 读基调卡的 `music_policy`：
    `max_cut_ratio`（默认 0.6）、`min_keep`（默认 1）。
    """
    mp = policy or {}
    try:
        ratio = float(mp.get("max_cut_ratio") or 0.6)
    except (TypeError, ValueError):
        ratio = 0.6
    try:
        min_keep = max(1, int(mp.get("min_keep") or 1))
    except (TypeError, ValueError):
        min_keep = 1
    total = len(music or [])
    mv = (verdict or {}).get("music") or {}
    if total < GUARD_MIN_SEGS or not mv:
        return verdict, 0

    cut = [m for m in music if (mv.get(m["start"]) or {}).get("keep") is False]
    cap = min(int(total * ratio), total - min_keep)
    if len(cut) <= cap:
        return verdict, 0

    # 兜底段排后（1）、具象段排前（0）；取前 back 个回填 = 先保住具象段。
    # 判据用 `role`（规则层给的作用域：氛围 63 段 / 情绪 23 段），不用 genre：
    # genre=氛围只有 34 段，会把「空灵」「诡谲」「欢快」这些同样是填充铺底的段
    # 误算成具象段，回填时反倒把该删的留下、把该留的删掉。
    def _is_fill(m):
        return (m.get("role") or "") == "氛围" or (m.get("genre") or "") == "氛围"

    order = sorted(cut, key=lambda m: (1 if _is_fill(m) else 0, m.get("start") or 0))
    back = len(order) - cap
    n = 0
    for m in order[:back]:
        v = mv.get(m["start"])
        if not isinstance(v, dict):
            continue
        v["keep"] = True
        v["guarded"] = True
        n += 1
    if n:
        msg = ("本章 %d 段候选判删 %d 段，超过上限 %d 段，回填 %d 段（保留兜底段的删除）"
               % (total, len(cut), cap, n))
        if log:
            log("判断层：" + msg)
        else:
            # 出稿路径不传 log。护栏动作必须留痕——静默回填会让
            # 「模型判了却没生效」变成新的查不出来的故障。
            sys.stderr.write("[judge] " + msg + "\n")
    return verdict, n


def apply_verdict(events, scenes, music, verdict, policy=None, log=None):
    """把裁定量套回规则结果。返回 (events, scenes, music, stats)。"""
    st = {"music_dropped": 0, "music_retuned": 0,
          "transition_dropped": 0, "sfx_dropped": 0, "music_guarded": 0}
    if not verdict:
        return events, scenes, music, st
    if music:
        verdict, st["music_guarded"] = guard_music_cut(music, verdict, policy, log)

    # 音乐：删掉被判「删」的段；改描述按裁定覆盖
    keep = []
    for m in music:
        v = (verdict.get("music") or {}).get(m["start"])
        if v is None:
            keep.append(m)
            continue
        if not v.get("keep"):
            st["music_dropped"] += 1
            continue
        nm = dict(m)
        if v.get("role"):
            nm["role"] = v["role"]
        if v.get("word"):
            nm["role_word"] = v["word"]
            nm["bgm_genre"] = v["word"]
        if nm != m:
            st["music_retuned"] += 1
        # 停止判定单独带出去：它只决定成品里写不写（音乐止），不改描述，
        # 所以放在 retuned 计数之后，免得把「只改了停不停」算成「改了描述」。
        if v.get("stop"):
            nm["stop"] = v["stop"]
        keep.append(nm)

    # 转场：被判「否」的取消转场标记
    tv = verdict.get("transitions") or {}
    for s in scenes:
        v = tv.get(s["line"])
        if v is None:
            continue
        if not v["is"]:
            s["transition"] = False
            s["tkind"] = None
            st["transition_dropped"] += 1
        elif v.get("kind"):
            s["tkind"] = v["kind"]

    # 音效：按裁定删声；删空就整行不标
    for ln, drops in (verdict.get("sfx") or {}).items():
        ev = events.get(int(ln))
        if not ev:
            continue
        left = [s for s in ev.get("sounds", []) if s not in drops]
        st["sfx_dropped"] += len(ev.get("sounds", [])) - len(left)
        if left:
            ev["sounds"] = left
        else:
            events.pop(int(ln), None)
    return events, scenes, keep, st


def _selftest(src=None):
    """离线自测：假后端返回固定回答，验证 候选→提示词→解析→套用→缓存 全链路。

    src 不传时就近找任意 .docx 作自测文稿，不写死某本书；找不到则跳过。
    """
    import tempfile
    import parse_script_docx as P

    here = os.path.dirname(os.path.abspath(__file__))
    if src is None:
        _d = os.path.dirname(here)
        for _ in range(4):
            for _f in os.listdir(_d):
                if _f.lower().endswith(".docx"):
                    src = os.path.join(_d, _f)
                    break
            if src:
                break
            _parent = os.path.dirname(_d)
            if _parent == _d:
                break
            _d = _parent
    if not src or not os.path.exists(src):
        print("[_selftest] 未找到自测文稿，跳过（需本地有一份 .docx 文稿）")
        return
    d = P.load_script(src)
    ch = d["chapters"][1] if len(d["chapters"]) > 1 else d["chapters"][0]
    import sfx_events as E
    scenes = E.detect_scenes(ch["paragraphs"], None)
    # 自测用的假段落必须落在本章行号区间内，否则 collect_candidates 的
    # `start<=s<=end` 过滤会把它们全部丢掉（实测换一本书就整段候选为空，
    # 自测失效却看着「跑过了」）。所以按本章实际行号挪，而不是写死 161/206。
    _lns = [p["line"] for p in (ch.get("paragraphs") or [])] or [ch.get("line", 1)]
    _mid = _lns[len(_lns) // 2]
    _s0 = _lns[len(_lns) // 3]
    _e0 = _lns[-1]
    bgms = [{"start": _s0, "end": _e0, "role": "氛围", "role_word": "空灵",
             "bgm_genre": "空灵", "bgm_type": "环境音景"}]
    events = {_mid: {"sounds": ["笑"], "evidence": [], "classes": []}}
    cands = collect_candidates(ch, scenes, bgms, events)

    class Fake:
        def __init__(self, reply):
            self.reply = reply

        def complete(self, system_text, user_text):
            # 【候选点】每批都有（那是这一批要判的东西）。
            assert "【候选点】" in user_text
            # 评审示例只在每章的**第一批**发（后续批走 _cont，省掉整本书口味）。
            # 但每一批都必须自带判据：【判定口径】或【本章基调】至少有一个。
            # P0-2 之前这里放过了「判法与前面几批相同」这种空指代，等于没判据。
            assert ("【判定口径" in user_text or "【本章基调】" in user_text), \
                user_text[:200]
            return self.reply

    ok = fail = 0

    def check(name, cond, extra=""):
        nonlocal ok, fail
        if cond:
            ok += 1
        else:
            fail += 1
            print("  ✗ %s %s" % (name, extra))

    # 本批候选的真实坐标：问答断言都用它们，不写死行号（换一本书仍成立）。
    m0 = cands["music"][0]["start"] if cands["music"] else _s0
    sfx_ln = cands["sfx"][0]["line"] if cands["sfx"] else _mid

    tmp = tempfile.mkdtemp(prefix="judge_")
    try:
        r = judge_chapter(tmp, ch, cands, ("黑暗", {}), [], Fake("M1 删\nS1 删 笑"))
        v = r["verdict"]
        check("音乐被删", v["music"].get(m0, {}).get("keep") is False, v)
        check("音效被删", v["sfx"].get(sfx_ln) == ["笑"], v)

        ev, sc, mu, st = apply_verdict(events, scenes, bgms, v)
        check("音乐段归零", len(mu) == 0, mu)
        check("笑被剔除", sfx_ln not in ev, ev)
        check("统计正确", st["music_dropped"] == 1 and st["sfx_dropped"] == 1, st)

        # 缓存：同指纹第二次应命中，且不再调模型
        class Boom:
            def complete(self, a, b):
                raise AssertionError("缓存命中时不该再调模型")

        r2 = judge_chapter(tmp, ch, cands, ("黑暗", {}), [], Boom())
        check("缓存命中", r2["cached"] is True, r2)
        check("缓存内容一致", r2["verdict"] == v, r2)

        # 指纹变化（补丁改了）必须重判
        class Fake2:
            calls = 0

            def complete(self, a, b):
                Fake2.calls += 1
                return "M1 留 氛围 空灵\nS1 留"

        r3 = judge_chapter(tmp, ch, cands, ("黑暗", {}),
                           [{"note": "这种内心独白不要音乐", "line": m0}], Fake2())
        # 按类分批后，每类各一批：调用次数应等于分组数（过去混编恒为 1 次）。
        check("补丁变了要重判",
              r3["cached"] is False and Fake2.calls == len(_split_cands(cands, 6)),
              (Fake2.calls, len(_split_cands(cands, 6))))
        check("保留裁定生效", r3["verdict"]["music"][m0]["keep"] is True, r3["verdict"])

        # P0-3：有一批没给出裁定就不能落缓存。构造「音乐批好、转场/音效批空」
        # 的半成品：过去 bad < nb 仍写盘，出稿永远命中这份缺一半的裁定。
        _half = {"music": [{"idx": 0, "start": m0, "end": _e0, "role": "氛围",
                            "role_word": "", "genre": "氛围", "type": ""}],
                 "transitions": [{"line": _lns[len(_lns) // 4], "kind": "地点",
                                  "why": ""}],
                 "sfx": []}
        _hd = tempfile.mkdtemp(prefix="judgehalf_")
        try:
            class Half:
                def __init__(self):
                    self.n = 0

                def complete(self, a, b):
                    self.n += 1
                    # 第一批（音乐）正常答，第二批（转场）答非所问 → bad=1
                    return "M1 留 氛围\n" if self.n == 1 else "我不确定。"

            rh = judge_chapter(_hd, ch, _half, ("黑暗", {}), [], Half())
            check("坏批计数", rh["bad"] == 1 and rh["failed"] == 0, rh)
            check("坏批不落缓存", load_cache(_hd)["chapters"] == {},
                  load_cache(_hd)["chapters"])
            # 全批正常时才落盘（对照组，证明上面的断言不是恒真）
            class AllOk:
                def complete(self, a, b):
                    return "M1 留 氛围\nT1 是 地点\n"

            judge_chapter(_hd, ch, _half, ("黑暗", {}), [], AllOk())
            check("全好才落缓存", len(load_cache(_hd)["chapters"]) == 1,
                  load_cache(_hd)["chapters"])
        finally:
            import shutil
            shutil.rmtree(_hd, ignore_errors=True)

        # P0-4：认不出的动词必须弃权，不能默认成「删/否」。
        # 过去是「不是留就删」，模型写「保留」「Keep」时音效被整行删、转场被判否。
        c44 = {"music": [{"start": m0, "end": _e0, "role": "氛围",
                          "role_word": "空灵", "genre": "空灵", "tr": False}],
               "transitions": [{"line": _lns[len(_lns) // 4], "kind": "地点", "why": ""}],
               "sfx": [{"line": sfx_ln, "sounds": ["推门"]}]}
        g44 = parse_reply("M1 保留\nT1 Keep\nS1 删除", c44)
        check("近义「保留」判留", g44["music"].get(m0, {}).get("keep") is True, g44)
        check("近义「删除」判删", g44["sfx"].get(sfx_ln) == ["推门"], g44)
        check("英文「Keep」判是",
              g44["transitions"].get(_lns[len(_lns) // 4], {}).get("is") is True, g44)
        # 认不出的动词整条丢弃（问题在动词层，不在编号越界）
        g45 = parse_reply("M1 也许\nT1 说不清\nS1 算了", c44)
        check("认不出不许落裁定",
              not g45["music"] and not g45["transitions"] and not g45["sfx"], g45)
        check("认不出回退规则（音乐不被删）",
              "keep" not in (g45["music"].get(m0) or {}), g45)

        # 分批口径：音乐独立成批（判据不同，混编会污染）；转场与音效同批
        # （都是原文「有/没有」的二分类，同一张上下文表），省掉重复的固定开销。
        _g1 = _split_cands({"music": [{"idx": 0, "start": 1, "end": 9, "role": "氛围",
                                       "role_word": "", "genre": "氛围", "type": ""}],
                            "transitions": [{"line": 5, "kind": "地点", "why": ""}],
                            "sfx": [{"line": 7, "sounds": ["笑"]}]}, 6)
        check("音乐单独一批", len(_g1) == 2 and _g1[0]["music"] and not _g1[0]["sfx"], _g1)
        check("转场与音效同批", len(_g1[1]["transitions"]) == 1
              and len(_g1[1]["sfx"]) == 1 and not _g1[1]["music"], _g1)
        # 音乐批要带总数与区间，模型才知道整章还有多少段
        check("音乐批带总数", _g1[0].get("_total") == 1, _g1[0])

        prob = build_prompt(ch, cands, ("黑暗", {}), [{"note": "删", "line": 1}])
        check("提示词含转场候选", "[T" in prob, "")
        check("提示词含音效候选", "[S" in prob, "")

        # 同一章分多批时，本书基调/规则/示例只在**第一批**发一次（同章内不变）。
        # 但判据本身（转场三条 + 留删口径）必须每批自带：后端不带对话历史
        # （local_analyze.py:534-543），「判法与前面几批相同」对模型等于没给。
        # P0-2 修正的就是这一点，所以这里断言的是「判据在、整块口味不在」。
        _mk = {"music": [{"idx": k, "start": 100 + k, "end": 105 + k,
                          "role": "氛围", "role_word": "", "genre": "氛围",
                          "type": ""} for k in range(3)],
               "transitions": [], "sfx": []}
        _g = _split_cands(_mk, 2)
        _p1 = build_prompt(ch, _g[0], ("黑暗", {}), [], mood="light")
        _g[1]["_cont"] = True
        _p2 = build_prompt(ch, _g[1], ("黑暗", {}), [], mood="light")
        check("后续批去掉本书基调", "【本书基调】" not in _p2, _p2[:200])
        check("后续批仍带判定口径", "【判定口径" in _p2, _p2[:200])
        check("后续批仍带本章基调", "【本章基调】" in _p2, _p2[:200])
        check("后续批保留候选", "[M1]" in _p2 or "[M2]" in _p2, _p2[:200])
        check("后续批更短", len(_p2) < len(_p1) * 0.6, (len(_p2), len(_p1)))
        # 转场/音效批（_cont）还要带上转场判据：那几条是「哪些不算转场」，
        # 缺了小模型会把对白里的位移全盖章。
        _gt = _split_cands({"music": [], "transitions": [{"line": 5, "kind": "地点", "why": ""}],
                            "sfx": [{"line": 7, "sounds": ["笑"]}]}, 6)[0]
        _gt["_cont"] = True
        _pt = build_prompt(ch, _gt, ("黑暗", {}), [], mood="light")
        check("后续批带转场判据", "【怎么判转场】" in _pt, _pt[:200])

        # brief（本章第二遍=音乐）：本书基调/规则/示例/转场判据不再重发；
        # 但【本章基调】必须留（Review Focus 4），【判定口径】也必须留——
        # P0-2：第二遍是独立调用、没有对话历史，省掉口径就是让音乐判断
        # 丢掉「情绪≠该删」那三条，删除率会从 17% 退回复盘前的高位。
        mus = {"music": [{"idx": 0, "start": m0, "end": _e0, "role": "氛围",
                          "role_word": "空灵", "genre": "空灵", "type": "环境音景"}],
               "transitions": [], "sfx": []}
        full = build_prompt(ch, mus, ("黑暗", {}), [], mood="light")
        short = build_prompt(ch, mus, ("黑暗", {}), [], mood="light", brief=True)
        check("brief 去掉本书基调", "【本书基调】" not in short, short[:300])
        check("brief 去掉评审示例", "【评审取舍（示例）】" not in short, short[:300])
        check("brief 仍带判定口径", "【判定口径" in short, short[:300])
        check("brief 保留本章基调", "【本章基调】" in short, short[:300])
        check("brief 保留候选点", "[M1]" in short, short[:300])
        check("brief 明显更短", len(short) < len(full) * 0.75,
              (len(short), len(full)))

        # 骨架：传了 skeleton 时，候选段用「L行号 谁：『台词』/（叙述）」这一种紧凑格式，
        # 不再出现 _frag 的整段原文——同一句话角色判定已经判过归属，配乐判断不该
        # 再读一遍原文（用户 12-10「提高信息复用率」）。骨架必须保留音效线索：
        # 原文里的声源词进 sounds 字段，否则音效判断会漏（Review Focus 3）。
        skel = {m0: {"line": m0, "who": "德亚", "say": "“走吧。”",
                     "act": "他皱眉，推开门。",
                     "sounds": ["木门开合"]}}
        sp = build_prompt(ch, cands, ("黑暗", {}), [{"note": "删", "line": 1}],
                          skeleton=skel)
        check("骨架格式出现", "德亚" in sp and "『" in sp, sp[-800:])
        check("骨架段不重复原文", "他皱眉，推开门。" in sp, "")
        check("骨架保留音效线索", "木门开合" in sp, "")
        # 骨架必须比原文切片更短，否则「复用」变成「加料」，降量无从谈起。
        # 用真实章节 + 真实骨架对比：同一批行，原文渲染 vs 骨架渲染，逐章累加。
        try:
            import book_skeleton as _BS
            import role_assign as _RA

            class _Dry:
                def complete(self, a, b, grammar=None):
                    return "{}"

            _r = _RA.assign({"source": "selftest", "chapters": [ch]},
                            backend=_Dry())
            _all = set()
            for _s in cands["sfx"]:
                _all |= set(range(_s["line"] - CTX, _s["line"] + CTX + 1))
            for _t in cands["transitions"]:
                _all |= set(range(_t["line"] - CTX, _t["line"] + CTX + 1))
            _lns = sorted(_all)
            _sk = {x["line"]: x for x in _BS.for_chapter(
                {"chapters": [ch]}, _r, ch.get("title"), events=events)}
            _o = _frag(_text_at(ch), _lns)
            _n = _skel_lines(_sk, _lns)
            if _o and _n:
                check("骨架省字（真实章节）", len(_n) <= len(_o),
                      (len(_n), len(_o)))
        except Exception as _e:
            check("骨架省字（真实章节）", False, "异常：%s" % _e)

        # P0-5：基调卡的实质内容进指纹——改了音乐政策/族表但名字没变，
        # 旧裁定必须失效；只改备注这类不进口径的字段则不该造成无谓重判。
        _tc1 = ("黑暗", {"music_policy": {"keep_per_chapter": [2, 3]},
                         "families": {"恐惧": {"cue": "a"}}})
        _tc2 = ("黑暗", {"music_policy": {"keep_per_chapter": [1, 6]},
                         "families": {"恐惧": {"cue": "a"}}})
        _tc3 = ("黑暗", {"music_policy": {"keep_per_chapter": [2, 3]},
                         "families": {"恐惧": {"cue": "a"}},
                         "note": "这条只给人看"})
        f1 = fingerprint(ch, _tc1, [])
        f2 = fingerprint(ch, _tc2, [])
        check("改了音乐政策要重判", f1 != f2, (f1, f2))
        check("只改备注不重判",
              f1 == fingerprint(ch, _tc3, []), f1)

        # 护栏：9 段全判删时，必须按 60% 上限回填，且只回填具象段
        segs = [{"start": 100 + i * 10, "end": 100 + i * 10 + 5,
                 "genre": ("氛围" if i < 5 else "诡谲")} for i in range(9)]
        v2 = {"music": {s0["start"]: {"keep": False} for s0 in segs},
              "transitions": {}, "sfx": {}}
        v2, n = guard_music_cut(segs, v2, {"max_cut_ratio": 0.6, "min_keep": 1})
        kept = [m for m in segs if v2["music"][m["start"]]["keep"]]
        check("护栏拦住整章清空", n == 4 and len(kept) == 4, (n, len(kept)))
        check("回填的是具象段", all(m["genre"] != "氛围" for m in kept), kept)

        # 基调：音乐政策与音效密度标尺必须进提示词（过去只喂一句偏好）
        card = {"palette": {"core": "低频压迫", "avoid": []},
                "music_policy": {"keep_per_chapter": [2, 3],
                                 "no_music_when": ["纯说明"]},
                "sfx": {"lines_per_100": 18, "special_ratio": [0.38, 0.73],
                        "fill_allowed": True},
                "families": {"恐惧": {"cue": "不谐和音与心跳式低频脉冲"}}}
        tb = _tone_block(("黑暗", card))
        check("基调含音乐政策", "每章大致保留 2–3 段" in tb, tb)
        check("基调含音效密度", "18 行/百行" in tb and "允许单场铺满" in tb, tb)

        # 复读模板不是回答：0.5B 实测整段照抄「T1 是|否 <地点|时间|情绪>」，
        # 过去被解析成「全判是 / 全判删 / 全判留」，判断层静默失效还改了成品。
        echo = parse_reply(
            "T1 是|否 <地点|时间|情绪>\nS1 是|删\nM1 留|删 [作用域 风格]", cands)
        check("复读模板不产生裁定",
              not echo["music"] and not echo["transitions"] and not echo["sfx"], echo)
        check("真实回答仍能解析",
              parse_reply("M1 留 氛围 空灵\nT1 是 地点\nS1 删", cands)
              ["music"].get(m0, {}).get("keep") is True, "")

        # ── 音乐停止点：只有段末压着转场时才问「停|续」 ──────────────────
        c_tr = {"music": [{"start": m0, "end": _e0, "role": "氛围",
                           "role_word": "诡谲", "genre": "诡谲", "tr": True}],
                "transitions": [], "sfx": []}
        g1 = parse_reply("M1 留 停 氛围", c_tr)["music"].get(m0) or {}
        check("转场处答「停」被采纳", g1.get("stop") == "stop", g1)
        g2 = parse_reply("M1 留 续 情绪", c_tr)["music"].get(m0) or {}
        check("答「续」不被当成作用域",
              g2.get("stop") == "keep" and g2.get("role") == "情绪", g2)
        g3 = parse_reply("M1 留 氛围", c_tr)["music"].get(m0) or {}
        check("不答停续时 stop 为空", g3.get("stop") == "", g3)
        c_no = {"music": [dict(c_tr["music"][0], tr=False)],
                "transitions": [], "sfx": []}
        check("段末无转场不问停续",
              "停|续" not in build_prompt(ch, c_no, ("黑暗", {}), []), "")
        check("段末有转场才问停续",
              "停|续" in build_prompt(ch, c_tr, ("黑暗", {}), []), "")

        # ── 章节基调 ────────────────────────────────────────────────────
        pm = build_prompt(ch, cands, ("黑暗", {}), [], mood="dark")
        check("提示词含本章基调", "【本章基调】" in pm and "黑暗" in pm, "")
        check("parse_mood 认中文标签", parse_mood("这一章是黑暗的。") == "dark", "")
        check("parse_mood 不误命中", parse_mood("空") == "", "")
        check("parse_mood 长标签优先", parse_mood("空灵") == "airy", "")
        set_mood(tmp, 9, "weird", src="model")
        check("基调能写盘", get_mood(tmp, 9) == "weird", get_mood(tmp, 9))
        set_mood(tmp, 9, "light", src="model")
        check("模型可覆盖模型", get_mood(tmp, 9) == "light", get_mood(tmp, 9))
        set_mood(tmp, 9, "daily", src="user")
        set_mood(tmp, 9, "dark", src="model")
        check("模型不覆盖用户", get_mood(tmp, 9) == "daily", get_mood(tmp, 9))
        check("缺失文件不抛",
              load_moods(os.path.join(tmp, "nope"))["chapters"] == {}, "")

        cb = _class_block({"category": "wuxia"})
        check("大风格进提示词", "中式古典" in cb and "90%" in cb, cb)
        check("无 category 时退到现代近代", "现代近代" in _class_block({}), "")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    print("judge selftest: %d/%d" % (ok, ok + fail))
    return fail == 0


def drop_user_owned(cands, patches):
    """用户已经处置过的地方，撤出模型候选。

    原则：用户改动＝他要的就是这种感觉，可能故意用不同类型制造反差，
    模型在这里的推荐只有害处——它会把用户的决定推翻。标过「删除」的也不再判：
    `建议文档.md` 里还留着那条旧记录，判了就会把删掉的段又算回来。

    音乐按**段区间**匹配，不能只比段起点：出稿把一章切成 6 段之后，
    用户在 L37、L131 新增的音乐起会落在 (27,57)、(109,133) 这两段**中间**，
    只比起点的话这两段仍会交给模型，他一判删就把用户新加的音乐整段抹掉。
    段内只要有任何一条音乐处置（改/删/移/增），这一段就是用户认领过的。
    音效和转场是行级的，按行号匹配——但**必须按类匹配**：你在 L79 改的是
    「躯体落地的闷响」（音效），同一行的「离开实验室」转场不该因此不判。
    """
    if not patches:
        return cands
    music_lines, sfx_lines, trans_lines = set(), set(), set()
    for p in patches:
        ln, kind = p.get("line"), p.get("kind") or ""
        if not isinstance(ln, int):
            continue
        if kind.startswith("音乐"):
            music_lines.add(ln)
        elif kind.startswith("转场"):
            trans_lines.add(ln)
        else:
            sfx_lines.add(ln)          # 音效 / 音效组合 / 场景搭建
    music = []
    for m in (cands.get("music") or []):
        s, e = m.get("start"), m.get("end")
        if s in music_lines:
            continue
        if isinstance(s, int) and isinstance(e, int) and any(
                isinstance(x, int) and s <= x <= e for x in music_lines):
            continue
        music.append(m)
    sfx = [s for s in (cands.get("sfx") or []) if s.get("line") not in sfx_lines]
    trans = [t for t in (cands.get("transitions") or []) if t.get("line") not in trans_lines]
    out = dict(cands)
    out["music"], out["sfx"], out["transitions"] = music, sfx, trans
    return out


def rule_state(chapter, bgms, pdir, grade="", carry_scene=None):
    """产出**与出稿完全同源**的规则层状态 (inv, g)。

    为什么必须同源：出稿走 `precision.build_graded_plan`，音乐段是 `choose_music`
    切分后的结果（第一章 6 段）；而判断层过去直接读 `bgm_for_book` 的原始段
    （第一章 1 段 L3–141）。两套段对不上，`apply_verdict` 又按 `start` 精确匹配，
    于是模型对音乐的裁定**只对得上每章第一段**，其余段落从未被真正判过——
    这也是「模型说删、成品没删」的由来。

    音效同理：过去这里传 `sfx_families=[]`，出稿传的是基调卡里的真实场景族，
    检出的动作集合本就不一致。
    """
    import precision
    import tone_layer
    import sfx_events as _E

    card = None
    try:
        t = load_tone_card(pdir)
        card = t[1] if t else None
    except Exception:
        card = None
    gkey = grade or _grade_of(pdir)
    try:
        gkey = precision.grade_key(gkey)
    except Exception:
        gkey = "advanced"
    sfx_profile = tone_layer.sfx_for_card(card) if card else None
    g = precision.grade_with_profile(precision.GRADES[gkey], sfx_profile)
    fams = tone_layer.sfx_families(sfx_profile)
    # 跨章场景延续：把上章末场景带进本章 detect，保证强连接时场景搭建一致。
    _cfg = _E.scene_map.with_carry(None, carry_scene)
    inv = precision.inventory(chapter, bgms, _cfg, g, sfx_families=fams)
    return inv, g


def music_of(chapter, inv, g):
    """出稿那一套音乐切分（场景边界 → 情绪转折 → 均分），判断层共用。"""
    import precision
    try:
        segs, _cov = precision.choose_music(chapter, inv, g)
    except Exception:
        segs = list(inv.get("bgms") or [])
    # 转场行：只有段末压着转场时，才需要模型判「音乐在这里停不停」。
    # 用户 2026-11-15：「音乐的停止不是 100% 在转场的」——所以不能默认
    # 每个段末都停，也不能默认都不停，得让它在这类点上做判断。
    tr_lines = set()
    for s in (inv.get("scenes") or []):
        if s.get("transition"):
            try:
                tr_lines.add(int(s["line"]))
            except (KeyError, TypeError, ValueError):
                pass
    out = []
    for b in segs:
        try:
            st, en = int(b["start"]), int(b["end"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"start": st, "end": en,
                    "role": b.get("role") or "",
                    "role_word": b.get("role_word") or "",
                    "genre": b.get("bgm_genre") or "",
                    "type": b.get("bgm_type") or "",
                    "tr": (en in tr_lines or (en + 1) in tr_lines)})
    return out


def _grade_of(pdir):
    """项目档位（《风格基调.json》→ grade），与 migao_engine.grade_for 同口径。

    判断层过去写死 `grade="advanced"`，而缓存指纹含 grade——项目选了中配/完整版时
    两边指纹不同，`cached_verdict` 永远查不到，判断层静默失效。
    """
    p = os.path.join(pdir or "", "风格基调.json")
    if pdir and os.path.exists(p):
        try:
            d = json.load(io.open(p, encoding="utf-8")) or {}
            k = str(d.get("grade") or "").strip()
            if k:
                return k
            ov = str(d.get("sfx_override") or "").strip()
            return {"more": "advanced", "less": "simple",
                    "cartoon": "basic"}.get(ov, "advanced")
        except Exception:
            pass
    return "advanced"


# ---------------------------------------------------------------------------
# 章节基调：通读一章给一个基调，用在两个地方
#   1. 判断层的上下文（「本章整体偏压抑」）——逐段候选只看得到 ±几行，
#      没有这一句，模型会把一章里唯一的轻松段落也按全书基调压暗；
#   2. 用户评审时的起点，他改过就以他的为准，模型不得覆盖。
# 用户 2026-11-15：「模型通读以后，判断这一章节的基调是什么样的，给出一个内部判断，
#   用户在评审的时候也需要给出一个本章基调（放在开始）」
# 文件格式与界面层约定死了，改字段要两边一起改：
#   {"schema":"migao.chapter_moods/1",
#    "chapters":{"1":{"mood":"dark","src":"model","conf":0.8,"note":""}}}
#   src: model / user / default —— user 的权重最高，set_mood 默认不覆盖它。
# ---------------------------------------------------------------------------
MOOD_FILE = "章节基调.json"
MOOD_SCHEMA = "migao.chapter_moods/1"
_MOOD_SYS = (
    "你是有声书编辑。读一段小说节选，判断这一章**整体**是什么基调。\n"
    "基调只描述这一章读起来的整体感觉，不是全书风格，也不是某个段落的气氛。\n"
    "判断时站在主角的位置上：看他此刻是什么心情，不是旁人看着有多可怕。\n"
    "只能从给定选项里挑词，不要自创、不要解释。\n"
)


def _mood_tone_ctx(card):
    """整体基调 → 判章节基调时的校准块（含「这一章该怎么读」的视角）。

    用户 2026-11-15：整体基调是「瑰丽冒险+反英雄」，模型却把 76% 的章判成
    「诡谲」。根因是这里——判基调的 prompt 只喂了【可选基调】【标题】【节选】，
    从来没用过 card 里的整体基调，每章都在真空里判。真空里读怪物和血腥，当然
    只剩「诡谲」；可这本书的主角是反英雄，他根本不害怕。
    视角文本来自 tone_schema._TONE_POV（跟基调种类走，不针对某本书）。
    """
    try:
        import tone_schema as TS
    except Exception:
        return ""
    tones = card.get("book_tones") or card.get("tones") or []
    rows, pows = [], []
    for t in tones:
        d = TS.BOOK_TONES.get(t) or {}
        if not d:
            continue
        rows.append("%s（%s）" % (d.get("label") or t, d.get("hint") or ""))
        if d.get("pov"):
            pows.append(d["pov"])
    if not rows:
        return ""
    out = "【全书基调】%s\n" % " + ".join(rows)
    for p in pows:
        out += "【判断视角】%s\n" % p
    return out


def mood_path(pdir):
    return os.path.join(pdir, MOOD_FILE)


def load_moods(pdir):
    """读 章节基调.json。文件缺失或损坏都返回空表。

    为什么容错到这种程度：基调只是旁路信息，少了它判断层照跑（只是少一句上下文）。
    让它抛异常会把整条出稿流程卡死在一个可选的优化上。
    """
    empty = {"schema": MOOD_SCHEMA, "chapters": {}}
    if not pdir:
        return empty
    p = mood_path(pdir)
    if not os.path.exists(p):
        return empty
    try:
        with io.open(p, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            return empty
        d.setdefault("schema", MOOD_SCHEMA)
        if not isinstance(d.get("chapters"), dict):
            d["chapters"] = {}
        return d
    except Exception:
        return empty


def save_moods(pdir, data):
    """原子写：先写 pid 后缀的临时文件再 replace，避免并发读到半截 JSON。"""
    if not pdir:
        return False
    p = mood_path(pdir)
    try:
        tmp = "%s.%d.tmp" % (p, os.getpid())
        with io.open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False, indent=1))
        os.replace(tmp, p)
        return True
    except Exception:
        return False


def get_mood(pdir, ch):
    """某章已定的基调。有次基调时返回「主+次」复合串（"light+weird"）。

    复合串是刻意的：判断层的上下文、指纹、出稿查缓存都只搬这一个字符串，
    主/次任一变化都会让指纹变、旧裁定自动作废，不用在四处各传一个参数。
    """
    d = load_moods(pdir)
    rec = ((d.get("chapters") or {}).get(str(ch)) or {})
    main = (rec.get("mood") or "").strip()
    sub = (rec.get("mood2") or "").strip()
    if not main:
        return ""
    if sub and sub != main:
        return main + "+" + sub
    return main


def set_mood(pdir, ch, mood, src="model", conf=0.0, note="", force=False,
             mood2=""):
    """写一章基调。**用户改过的默认不许被模型覆盖**——memory 里的铁律：
    用户改过就是肯定他要那种感觉，模型没有资格推翻。

    mood2 是可选的次基调（如「轻松为主、底下有诡谲的暗流」），跟主基调一起存，
    出稿时只影响这一章的判断上下文与指纹。
    返回写入后的记录（dict）。被拒绝覆盖时返回旧记录，不报错。
    """
    d = load_moods(pdir)
    k = str(ch)
    old = (d.get("chapters") or {}).get(k) or {}
    if not force and old.get("src") == "user" and src != "user":
        return old
    rec = {"mood": mood, "src": src,
           "conf": round(float(conf or 0), 2), "note": note or ""}
    m2 = (mood2 or "").strip()
    if m2 and m2 != mood:
        rec["mood2"] = m2
    d.setdefault("chapters", {})[k] = rec
    save_moods(pdir, d)
    return rec


def _digest(chapter, n=40):
    """整章压成一段摘要：每段取首句，最多 n 句。

    为什么不用全文：一章上千行，0.6B 的 4096 上下文装不下；而判基调只需要
    「这一章在讲什么事、什么情绪」，首句足够，长段落的细节对「整体基调」没有增量。
    """
    out = []
    for p in (chapter.get("paragraphs") or []):
        t = (p.get("text") or "").strip()
        if not t:
            continue
        s = (re.split(r"[。！？!?；;]", t, 1)[0] or t).strip()
        if s:
            out.append(s[:40])
        if len(out) >= n:
            break
    return "\n".join(out)


_RE_MOOD_MAIN = re.compile(r"主(?:基调)?\s*[:：]\s*([^\n｜|，,。]+)")
_RE_MOOD_SUB = re.compile(r"次(?:基调)?\s*[:：]\s*([^\n｜|，,。]+)")


def _pick_mood(s):
    """在一小段文字里找基调 key，按标签长度优先，避免短标签吃掉长标签。"""
    try:
        import tone_schema as TS
    except Exception:
        return ""
    best, blen = "", 0
    for k, v in TS.CHAPTER_MOODS.items():
        lab = v.get("label") or ""
        if lab and lab in (s or "") and len(lab) > blen:
            best, blen = k, len(lab)
    return best


def parse_moods(raw):
    """从模型回复里取 (主基调, 次基调)。次基调可以为空。

    先认「主：X / 次：Y」这种结构（正常路径）；模型不听话时退回「全文出现过的
    标签」，按出现先后取第一个当主、下一个不同的当次。
    用户 2026-11-15：一章可以同时是「轻松+诡谲」（轻松优先），单标签表达不了。
    """
    try:
        import tone_schema as TS
    except Exception:
        return "", ""
    text = raw or ""
    main = sub = ""
    m = _RE_MOOD_MAIN.search(text)
    if m:
        main = _pick_mood(m.group(1))
    s = _RE_MOOD_SUB.search(text)
    if s:
        sub = _pick_mood(s.group(1))
    if not main:
        pos = []
        for k, v in TS.CHAPTER_MOODS.items():
            lab = v.get("label") or ""
            i = text.find(lab) if lab else -1
            if i >= 0:
                pos.append((i, -len(lab), k))
        pos.sort()
        if pos:
            main = pos[0][2]
            for _, _, k in pos[1:]:
                if k != main:
                    sub = k
                    break
    if sub == main:
        sub = ""
    return main, sub


def parse_mood(raw):
    """兼容旧调用：只要主基调。"""
    return parse_moods(raw)[0]


def judge_moods(pdir, pairs, tone, backend, log=None, force=False,
                no_think=True):
    """逐章判基调。pairs = [(章序, chapter), ...]，返回 {章序: 复合基调}。

    已有 user 记录、或已有 model 记录且非 force 的章，不重复调模型——
    判基调是额外一次调用，20 章就是 20 次，能省则省。

    **user 记录连 force 也不动**：用户只对样章负责（他看得到的那一两章），
    全书其余章节永远是模型的活。force 只是「重判模型判过的章」，不是「推翻用户」。
    """
    try:
        import tone_schema as TS
    except Exception:
        return {}
    # load_tone_card 返回 (名字, 卡) 元组，必须过一遍 _card_of 才是卡本体。
    card = _card_of(tone) or _card_of(load_tone_card(pdir)) or {}
    # 整体基调没取到就退回项目卡：传 None 的调用点（run_project）本来就不带卡，
    # 而「这本书是什么气质」恰恰是判每章基调的底座，不能缺。
    tones = card.get("book_tones") or card.get("tones") or []
    ctx = _mood_tone_ctx(card)
    opts = "\n".join("%s（%s）" % (v["label"], v["hint"])
                     for v in TS.CHAPTER_MOODS.values())
    out = {}
    dist = {}
    for no, ch in pairs:
        cur = (load_moods(pdir).get("chapters") or {}).get(str(no)) or {}
        if cur.get("mood") and (cur.get("src") == "user" or not force):
            out[no] = get_mood(pdir, no)
            dist[out[no].split("+")[0]] = dist.get(out[no].split("+")[0], 0) + 1
            continue
        prompt = (
            ctx
            + "【可选基调】\n" + opts + "\n\n"
            + "【本章标题】%s\n\n" % (ch.get("title") or "")
            + "【本章节选】\n%s\n\n" % _digest(ch)
            + "【判断要求】\n"
            + "1. 基调是这一章读起来的整体感觉，不是全书气质，也不是某一段的气氛。\n"
            + "2. 站在主角的位置：他此刻是什么心情，不是旁人看着有多可怕。\n"
            + "3. 全书基调只是底色，不要求每章都贴近它；这一章明显更轻、更亮、更燃，就照实判。\n"
            + "4. 不要因为前几章是某个味就一路沿用，每章按自己的正文判。\n"
            + "5. 看这一章**主导发生的事和主导情绪**，不是它的题材名词——魔法、亡灵、\n"
            + "   贵族、神灵这些词本身不是基调。\n"
            + "6. 「惊艳」只给真正出现奇观、被震到的那一下；设定交代、术语解释不算。\n\n"
            + "【回答格式】\n主：<一个基调词>\n"
            + "次：<另一层并存的味，没有就不写这一行>\n")
        key, key2, conf = "", "", 0.0
        try:
            meter.begin("章节基调")
            raw = backend.complete(_MOOD_SYS + ("/no_think\n" if no_think else ""),
                                   prompt)
            key, key2 = parse_moods(raw)
            conf = 0.8 if key else 0.0
        except Exception as e:
            if log:
                log("章节基调：%s 调用失败（%s），按整体基调兜底"
                    % (ch.get("title") or no, e))
        src = "model"
        if not key:
            # 模型没答出来：按整体基调的倾向兜底，并标 src=default，
            # 让界面知道这不是模型判的，用户可以放心改。
            key = TS.tone_mood(tones) if tones else "daily"
            src, conf = "default", 0.0
        rec = set_mood(pdir, no, key, src=src, conf=conf, mood2=key2)
        out[no] = get_mood(pdir, no)
        dist[key] = dist.get(key, 0) + 1
        if log:
            lab = TS.mood_info(key)["label"]
            if key2:
                lab += " + " + TS.mood_info(key2)["label"]
            log("章节基调：第 %d 章 %s → %s（%s）"
                % (no, ch.get("title") or "", lab,
                   (rec or {}).get("src") or src))
    # 塌缩体检：单一基调占 6 成以上就说明判断层又在「一本书一个味」，
    # 这是用户 2026-11-15 明确指出的问题（当时 76% 诡谲），不能静默过去。
    # 阈值定 60% 而不是 50%：瑰丽冒险类的奇观长篇「惊艳」占一半是合理的，
    # 50% 会天天误报，报多了就等于没报。
    if dist and log and sum(dist.values()) >= 10:
        top, n = max(dist.items(), key=lambda kv: kv[1])
        if n * 10 >= sum(dist.values()) * 6:
            log("章节基调：⚠ %s 占 %d/%d（%.0f%%）——单一基调过密，"
                "检查整体基调与判断视角是否生效"
                % (TS.mood_info(top)["label"], n, sum(dist.values()),
                   100.0 * n / sum(dist.values())))
    return out


def _save_verdict(pdir, chapter, patches, grade, verdict, mood="", voice=""):
    """把裁定写进缓存。judge_chapter 会自己写，但「没有候选」那条早退路径不写，
    分两遍跑时第一遍的结论就会丢。mood / voice 必须与 judge_chapter 写侧一致，
    否则这一路落盘的 key 出稿时同样查不到。"""
    tone = load_tone_card(pdir)
    fp = fingerprint(chapter, tone, patches, grade, mood, voice)
    key = "%s#%s" % (chapter.get("title") or "?", fp)
    cache = load_cache(pdir)
    cache["chapters"][key] = verdict
    save_cache(pdir, cache)


def run_project(pdir, chapters=None, server="http://127.0.0.1:8080/v1",
                model="local", api_key="", timeout=400, grade="",
                force=False, log=print, progress=None):
    """对项目跑判断并把结果写进 `判断缓存.json`。chapters=None 表示全书。

    分两遍：**先判转场，再切音乐**。因为音乐该切在「确认过的」场景边界上，
    而被模型否决的转场不该继续当切点——一遍判完的话，音乐段是用未经确认的
    切点算的，出稿再切就会变，两边的段又对不上。
    """
    import local_analyze as L
    import parse_script_docx as P
    import render_docx as R

    proj = json.load(io.open(os.path.join(pdir, "项目.json"), encoding="utf-8"))
    src = proj.get("primary") or (proj.get("sources") or [{}])[0].get("path")
    if not src or not os.path.exists(src):
        raise SystemExit("找不到主稿：%s" % src)
    md = os.path.join(pdir, "建议文档.md")
    pt = patches_from_dir(os.path.join(pdir, "评审", "反馈补丁"))
    data = P.load_script(src)
    # 人工选段标注：对白 / OS / 演员录制。人工高于规则与模型推测，
    # 主配角的人声不出音效，龙套的可以出；OS 一律归演员。
    anns = VA.load(pdir)
    _roles = {}
    try:
        _roles = json.load(io.open(os.path.join(pdir, "角色判定.json"), encoding="utf-8"))
        levels = VA.levels_from_result(_roles)
    except Exception:
        levels = {}
    log("人工选段标注：%d 条" % len(anns.get("annotations") or []))
    bgms, _ = R.bgm_for_book(md, src, None)
    gkey = _grade_of(pdir) if not grade else grade
    # 判断模型档必须先进缓存头：用户从本地 4B 切到云端（或反过来）后点出稿，
    # 若还命中原模型的全书裁定，界面会说「判断层完成」而实际一章都没重判——
    # 那就是 API 白买。档位变了就作废旧裁定，旧文件另存对照。
    mt = model_tag(server, model)
    gone, old_mt = _prepare_cache_for(pdir, mt, log=log)
    backend = L.LocalServerBackend(base_url=server, model=model,
                                   api_key=api_key, timeout=timeout, max_tokens=1200)
    # 保留章序：章节基调要按章号存（"1"…"20"），丢了序号就没法对上。
    pairs = list(enumerate(data["chapters"], 1))
    if chapters:
        pairs = [(i, data["chapters"][i - 1]) for i in chapters
                 if 0 < i <= len(data["chapters"])]
    targets = [c for _n, c in pairs]
    log("判断层：%d 章 / 补丁示例 %d 条 / 档位 %s / 模型 %s"
        % (len(targets), len(pt), gkey,
           ("%s @ %s" % (model, server)) if mt.startswith("remote") else "本地 4B"))

    # 把用户的评审处置提炼成「本书规则」：示例只说明那几行怎么改的，
    # 规则才说明这本书要什么。补丁一变就自动重提炼（指纹判定），
    # 模型不在线时退回规则版——换一本书不需要任何人手工写规则。
    rules = []
    try:
        import book_rules
        rules = book_rules.ensure(pdir, backend, log=log)
    except Exception as e:
        log("本书规则：提炼失败（%s），本次只用示例" % e)

    # 章节基调：先通读一遍再判逐段候选。逐段候选只看得到 ±几行正文，
    # 没有「这一章整体什么感觉」这句，一章里唯一的轻松段落也会被压暗。
    # 单独成一轮、失败只降级不中断——判基调是可选优化，不该卡住出稿。
    try:
        judge_moods(pdir, pairs, None, backend, log=log, force=force)
    except Exception as e:
        log("章节基调：跳过（%s）" % e)
    # 基调以 章节基调.json 为唯一真相源：判完即落盘，而出稿是另一个进程、
    # 只能读文件。写缓存与读缓存都从这里取 mood，避免「本次判基调失败但
    # 文件里还留着旧值」时两边 mood 不一致——那样出稿会永远查不到缓存。
    moods = {no: get_mood(pdir, no) for no, _ in pairs}

    hit = done = drop = fail = 0
    errs = []
    total_ch = len(pairs)
    # 跨章场景延续：与出稿层同一口径，上章末场景带进本章场景检测。
    # 缓存命中的章也要更新（否则跳过一章就断链）。
    scene_carry = {}
    import sfx_events as _SE
    for idx, (no, ch) in enumerate(pairs, 1):
        # 判断层是出稿最慢的一步（全书 30+ 分钟），却长期没有进度反馈——
        # 界面只能钉死在 38%，用户以为卡住。每章报一次真实进度给上层。
        if progress:
            try:
                progress(idx, total_ch)
            except Exception:
                pass
        _carry = scene_carry          # 上章末场景 → 传给本章 rule_state
        try:
            _cfg = _SE.scene_map.with_carry(None, _carry)
            scene_carry = _SE.scene_map.carry_from(
                _SE.detect_scenes(ch["paragraphs"], _cfg))   # 本章末 → 下章
        except Exception:
            scene_carry = {}
        ch_anns = VA.for_chapter(anns, ch.get("title"))
        voice = VA.prompt_block(ch_anns, levels)
        voice_sig = VA.signature(ch_anns)
        try:
            # 已判过且指纹一致的章直接跳过，不必再走两遍。
            if not force and cached_verdict(pdir, ch, None, pt, gkey,
                                           mood=moods.get(no, ""), voice=voice_sig):
                hit += 1
                continue
            bg = [b for b in bgms if ch["line"] <= b["start"] <= ch["paragraphs"][-1]["line"]]
            inv, g = rule_state(ch, bg, pdir, gkey, carry_scene=_carry)
            sc, ev = inv["scenes"], inv["events"]
            # 骨架：角色判定已经判过「这句谁说的」，配乐判断不该再读一遍原文。
            # 用规则层的 events 填 sounds，保证音效判断的线索不丢（Review Focus 3）。
            # 角色判定缺失（用户没跑过）时骨架为空串，build_prompt 自动回退原文。
            ch_skel = {}
            if _roles:
                try:
                    import book_skeleton as BS
                    _tab = None
                    try:
                        import role_alias as _RA
                        _tab = _RA.Table()
                    except Exception:
                        _tab = None
                    rows = BS.for_chapter(data, _roles, ch.get("title"),
                                          table=_tab, events=ev)
                    ch_skel = {r["line"]: r for r in rows}
                except Exception:
                    ch_skel = {}
            # 人工标过「演员录制」的人声不再当音效：候选里撤掉，裁定里也写「删」，
            # 免得第二遍模型又把同一条判回「留」。同行别的物理音效不受影响。
            voice_drop = VA.drops(ch_anns, ev, levels)
            # 音效与转场都不依赖音乐切分，合成第一遍；音乐留到边界定完再切。
            # 先多收一些音效再按用户处置剔除、最后截断——顺序反了的话，
            # 用户在开头几行处置过几条，这一章的音效候选就被剔空（实测第一章
            # 只剩 4 条，全是没被动过的）。
            base = collect_candidates(ch, sc, [], ev, max_sfx=18)
            base = drop_user_owned(base, pt)
            if voice_drop:
                base["sfx"] = [s for s in base["sfx"]
                               if not (set(s.get("sounds") or [])
                                       & set(voice_drop.get(s.get("line"), [])))]
            base["sfx"] = base["sfx"][:6]

            # ── 第一遍：转场 + 音效 ────────────────────────────────────────
            # 两者合成一遍而不是各占一遍：拆开会让模型的上下文变少——实测
            # 「只给转场」时第一章 L110（愤怒升级，不是情绪反转）从「否」退回「是」，
            # 信息越少越像盖章。
            v1 = {"music": {}, "transitions": {}, "sfx": {}}
            for ln, sounds in voice_drop.items():
                v1["sfx"][int(ln)] = list(sounds)
            if base["transitions"] or base["sfx"]:
                r1 = judge_chapter(pdir, ch, base, None, pt, backend, grade=gkey,
                                   use_cache=False, log=log, save=False,
                                   tag="转场+音效", rules=rules,
                                   mood=moods.get(no, ""), voice=voice,
                                   skeleton=ch_skel)
                if r1.get("batches") and (r1.get("failed", 0) + r1.get("bad", 0)) == r1["batches"]:
                    # 第一遍一批都没判成：这一章不能算「已判」，否则上层报
                    # 「新判 N 章」而实际全是规则结果——云端 Key 错时就是这个症状。
                    fail += 1
                    errs.append("%s：%d 批全部没判成" % (ch.get("title"), r1["batches"]))
                    continue
                v1 = r1["verdict"] or v1
                for ln, sounds in voice_drop.items():
                    v1["sfx"][int(ln)] = list(sounds)
                apply_verdict({}, sc, [], v1)      # 原地取消被否的转场标记

            # ── 第二遍：用确认后的边界切音乐 ────────────────────────────────
            # 用户处置过的段（样章里他改过的那些）直接撤出候选：那是定论，
            # 模型不得推翻；没处置过的章（后续章节）照常交给模型判——
            # 评审的意义就是让它学会这本书的口味后，去管后面的章节。
            c2 = drop_user_owned({"music": music_of(ch, inv, g), "transitions": [],
                                  "sfx": []}, pt)
            if c2["music"]:
                r2 = judge_chapter(pdir, ch, c2, None, pt, backend, grade=gkey,
                                   use_cache=False, log=log, verdict_base=v1,
                                   tag="音乐", rules=rules,
                                   mood=moods.get(no, ""), voice=voice_sig,
                                   skeleton=ch_skel, brief=True)
                # 落盘用的必须是 voice_sig（指纹），不是 voice（提示词正文）。
                # 12-03 实测：这里传了 voice，全书 255 章只有 1 章能在出稿时命中
                # ——出稿侧（render_docx / cached_verdict）一律用 voice_ann.signature，
                # 两边指纹对不上，判断层白跑 23 分钟，成品还是规则结果。
                if r2.get("batches") and (r2.get("failed", 0) + r2.get("bad", 0)) == r2["batches"]:
                    # 音乐批全败，但第一遍的转场/音效是真判出来的，必须落盘；
                    # 直接丢弃会让「只有音乐失败」的章连转场结论一起退回规则。
                    fail += 1
                    errs.append("%s：音乐批全部没判成" % ch.get("title"))
                    _save_verdict(pdir, ch, pt, gkey, v1, moods.get(no, ""),
                                  voice=voice_sig)
                    continue
                v = r2["verdict"] or v1
            else:
                # 没有音乐候选就不会走写缓存那条路，第一遍的转场/音效裁定得自己落盘，
                # 否则「样章被用户全处置过」的章会静默丢掉裁定。
                v = v1
                _save_verdict(pdir, ch, pt, gkey, v, moods.get(no, ""), voice=voice_sig)
            done += 1
            drop += sum(1 for x in (v.get("music") or {}).values() if not x.get("keep"))
        except Exception as e:
            fail += 1
            errs.append("%s：%s" % (ch.get("title"), e))
            log("判断层：%s 失败（%s），保留规则结果" % (ch.get("title"), e))
    # 一章都没判成时必须明说。以前无论成败都打「判断层完成」，云端 Key 错、
    # 地址填错、模型名不存在时，用户看到的是「完成」而成品全是规则结果。
    settle = _settle_stale(pdir, done + hit, log=log)
    if fail and not done:
        log("判断层没跑通：%d 章全部失败，成品按规则结果出。首个原因：%s"
            % (fail, errs[0] if errs else "未知"))
    else:
        log("判断层完成：新判 %d 章 / 命中缓存 %d 章 / 判删音乐 %d 段%s"
            % (done, hit, drop, "，%d 章失败" % fail if fail else ""))
    return {"judged": done, "cached": hit, "music_dropped": drop,
            "failed": fail, "first_error": (errs[0] if errs else ""),
            "mtag": mt, "cleared": gone, "prev_mtag": old_mt, "settle": settle}


if __name__ == "__main__":
    import argparse
    import sys
    ap = argparse.ArgumentParser(description="判断层：让模型在规则候选上做取舍")
    ap.add_argument("--project", help="项目目录（含 项目.json / 建议文档.md / 基调卡.json）")
    ap.add_argument("--chapters", help="只判这些章，如 1-3 或 1,5,9（默认全书）")
    ap.add_argument("--server", default="http://127.0.0.1:8080/v1")
    ap.add_argument("--model", default="local")
    ap.add_argument("--api-key", default="")
    ap.add_argument("--timeout", type=int, default=400)
    ap.add_argument("--grade", default="advanced")
    ap.add_argument("--force", action="store_true", help="忽略缓存重判")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        sys.exit(0 if _selftest() else 1)
    if not a.project:
        print("judge.py：判断层（候选收集 / 提示词 / 解析 / 缓存）。")
        print("  跑项目：python judge.py --project <目录> [--chapters 1-3] [--force]")
        print("  自测  ：python judge.py --selftest")
        sys.exit(0)
    chs = None
    if a.chapters:
        chs = []
        for part in a.chapters.split(","):
            part = part.strip()
            if "-" in part:
                x, y = part.split("-", 1)
                chs.extend(range(int(x), int(y) + 1))
            elif part:
                chs.append(int(part))
    run_project(a.project, chs, a.server, a.model, a.api_key, a.timeout,
                a.grade, a.force)
    sys.exit(0)
