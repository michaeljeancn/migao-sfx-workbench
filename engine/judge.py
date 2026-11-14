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
import os
import re
import time

import tone_layer

JUDGE_VERSION = "1"
CACHE_NAME = "判断缓存.json"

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
    return [ln for ln in dict.fromkeys(keep) if ln in text_at]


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


def patches_from_dir(patch_dir, limit=12):
    """读四张补丁里所有带备注的处置，转成提示词用的示例清单。"""
    if not patch_dir or not os.path.isdir(patch_dir):
        return []
    out = []
    for name in ("exclusions_patch.json", "tone_overrides.json",
                 "position_fixes.json"):
        p = os.path.join(patch_dir, name)
        if not os.path.exists(p):
            continue
        try:
            items = json.load(io.open(p, encoding="utf-8"))
        except Exception:
            continue
        for x in items or []:
            note = (x.get("note") or "").strip()
            if not note:
                continue
            kind = _PATCH_HINT.get(x.get("kind") or "", x.get("kind") or "")
            trig = (x.get("trigger") or "")[:24]
            line = x.get("line") or "?"
            # 备注里已含判断理由的优先（「主角的笑由声音演员录」> 「改成X」）
            reason = note if len(note) <= 40 else note[:40] + "…"
            out.append({"chapter": x.get("chapter") or "", "line": line,
                        "kind": kind, "note": ("%s → %s" % (trig, reason)).strip(" →")})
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
_SYS = (
    "你是有声书后期编辑，负责判断音乐与音效该不该出现在指定位置。\n"    "判断依据依次是：本书风格基调 > 评审时的取舍（当作示例，遇到相似情境照此处理）> 原文语境。\n"
    "音效只来自动作、环境、氛围、情绪；名词本身不发声（提到「龙」「马」「玻璃」不等于有声音）。\n"
    "主要角色的笑、哭、喊由配音演员录制，不算音效；只有群众、怪物、道具发出的才算。\n"
    "转场只在这三种情况下成立：地点转换、时间跳跃、情绪反转。平淡的叙述不是转场。\n"
    "音乐只在情绪或氛围确实需要时出现；纯说明、纯对白、纯动作清单不需要音乐。\n"
)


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
        out.append("- 第%s章 L%s %s：%s" % (
            p.get("chapter", "?"), p.get("line", "?"),
            p.get("kind") or p.get("bucket") or "", note[:60]))
    return "\n".join(out) if out else "（暂无评审意见）"


def build_prompt(chapter, cands, tone, patches):
    text_at = _text_at(chapter)
    blocks, asks = [], []

    for i, m in enumerate(cands["music"], 1):
        blocks.append("[M%d] 音乐段 L%d–L%d，当前候选：%s·%s（%s）\n%s" % (
            i, m["start"], m["end"], m["role_word"] or m["genre"] or "未定",
            m["genre"], m["role"] or "氛围",
            _frag(text_at, _seg_lines(m, text_at))))
        asks.append("M%d 留|删 [作用域 风格]" % i)

    for i, t in enumerate(cands["transitions"], 1):
        blocks.append("[T%d] 候选转场 L%d（规则判为「%s」：%s）\n%s" % (
            i, t["line"], t["kind"] or "未定", t["why"],
            _frag(text_at, range(t["line"] - CTX, t["line"] + CTX + 1))))
        asks.append("T%d 是|否 <地点|时间|情绪>" % i)

    for i, s in enumerate(cands["sfx"], 1):
        blocks.append("[S%d] 候选音效 L%d：%s\n%s" % (
            i, s["line"], "、".join(s["sounds"]),
            _frag(text_at, range(s["line"] - CTX, s["line"] + CTX + 1))))
        asks.append("S%d 留|删" % i)

    body = (
        "【本书基调】\n" + _tone_block(tone) + "\n\n"
        "【评审取舍（示例）】\n" + _patch_block(patches) + "\n\n"
        "【候选点】\n" + "\n\n".join(blocks) + "\n\n"
        "【回答格式】每个候选一行，按顺序，不要解释、不要多余文字、不要新增候选：\n"
        + "\n".join(asks) + "\n"
        "示例（只给格式，内容按实际候选判断）：\nM1 留 氛围 空灵\nM2 删\nT1 是 地点\nS1 删\n"
    )
    return body


# ---------------------------------------------------------------------------
# 4. 解析：逐行「M1 留 氛围 空灵」/「T1 是 地点」/「S1 删 厮杀」
# ---------------------------------------------------------------------------
_RE_LINE = re.compile(r"^\s*([MTS])\s*(\d+)\s+(.+?)\s*$")


def parse_reply(text, cands):
    """返回 {music:{idx:verdict}, transitions:{line:verdict}, sfx:{line:[drop]}}。"""
    out = {"music": {}, "transitions": {}, "sfx": {}}
    for raw in (text or "").splitlines():
        m = _RE_LINE.match(raw)
        if not m:
            continue
        tag, num, rest = m.group(1), int(m.group(2)), m.group(3).strip()
        parts = rest.replace("|", " ").split()
        if not parts:
            continue
        verdict = parts[0]
        if tag == "M":
            if not (1 <= num <= len(cands["music"])):
                continue
            seg = cands["music"][num - 1]
            keep = verdict.startswith("留") or verdict.lower() in ("keep", "y", "yes")
            # 作用域只认三个值，风格词一律沿用候选——0.6B 会凭空写「风格」「氛围感」
            # 这类词，放进去就是给成品塞垃圾描述（实测 M1 被写成「留 氛围 风格」）。
            role = next((x for x in parts[1:] if x in ("环境", "氛围", "情绪")), "")
            out["music"][seg["start"]] = {
                "keep": keep,
                "role": role or seg["role"],
                "word": seg["role_word"],
            }
        elif tag == "T":
            if not (1 <= num <= len(cands["transitions"])):
                continue
            t = cands["transitions"][num - 1]
            yes = verdict.startswith("是") or verdict.lower() in ("y", "yes", "true")
            # 只采纳「是/否」，类别仍用规则判的：0.6B 分不清地点/时间/情绪，
            # 实测第三章 5 个转场（含 2 个情绪反转）全被它答成「地点」。
            out["transitions"][t["line"]] = {"is": yes, "kind": t["kind"]}
        elif tag == "S":
            if not (1 <= num <= len(cands["sfx"])):
                continue
            s = cands["sfx"][num - 1]
            # 判「删」就删整行：0.6B 没有能力从多个声名里挑哪一个，
            # 让它填声名只会照抄示例（实测答出候选里根本没有的「厮杀」）。
            drop = [] if verdict.startswith("留") else list(s["sounds"])
            out["sfx"][s["line"]] = drop
    return out


# ---------------------------------------------------------------------------
# 5. 缓存
# ---------------------------------------------------------------------------
def fingerprint(chapter, tone, patches, grade=""):
    h = hashlib.sha256()
    h.update(JUDGE_VERSION.encode("utf-8"))
    h.update((chapter.get("title") or "").encode("utf-8"))
    for p in chapter.get("paragraphs") or []:
        h.update(("%s\x01%s\x02" % (p.get("line"), p.get("text") or "")).encode("utf-8"))
    # 基调只取名字/标识：整个 card 序列化既慢又可能含非 JSON 类型，
    # 而判断真正依赖的是「哪张卡」，不是它的每个字段。
    tone_sig = ""
    if tone:
        t0 = tone[0] if len(tone) > 0 else None
        c1 = tone[1] if len(tone) > 1 else None
        tone_sig = (t0.get("name") or t0.get("id") or "") if isinstance(t0, dict) else str(t0 or "")
        if isinstance(c1, dict):
            tone_sig += "|" + str(c1.get("name") or c1.get("id") or "")
    h.update(tone_sig.encode("utf-8"))
    h.update(json.dumps(patches or [], ensure_ascii=False, sort_keys=True).encode("utf-8"))
    h.update(str(grade or "").encode("utf-8"))
    return h.hexdigest()[:16]


def cache_path(pdir):
    return os.path.join(pdir, CACHE_NAME)


def load_cache(pdir):
    p = cache_path(pdir)
    if not os.path.exists(p):
        return {"version": JUDGE_VERSION, "chapters": {}}
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return {"version": JUDGE_VERSION, "chapters": {}}
    if d.get("version") != JUDGE_VERSION:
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
    """候选太多时分批。0.6B 上下文 4096：15 个候选的提示词 5110 字（约 3000 token），
    加 1200 token 的思考直接溢出，实测模型返回空串。每批 ≤6 项就稳。"""
    groups, pending, n = [], {"music": [], "transitions": [], "sfx": []}, 0
    for k in ("music", "transitions", "sfx"):
        for it in cands.get(k) or []:
            if n >= size:
                groups.append(pending)
                pending, n = {"music": [], "transitions": [], "sfx": []}, 0
            pending[k].append(it)
            n += 1
    if n:
        groups.append(pending)
    return groups


def judge_chapter(pdir, chapter, cands, tone, patches, backend, grade="",
                  use_cache=True, log=None, no_think=True, batch=6):
    """返回 {"verdict": {...}, "cached": bool, "raw": str}，失败时 verdict 为空。"""
    if tone is None:
        tone = load_tone_card(pdir)
    fp = fingerprint(chapter, tone, patches, grade)
    key = "%s#%s" % (chapter.get("title") or "?", fp)
    cache = load_cache(pdir) if use_cache else {"chapters": {}}
    if use_cache and key in cache["chapters"]:
        return {"verdict": _normalize_verdict(cache["chapters"][key]),
                "cached": True, "raw": ""}

    if not any(cands.values()):
        return {"verdict": {"music": {}, "transitions": {}, "sfx": {}},
                "cached": False, "raw": ""}

    # Qwen3 默认开 thinking，<think> 内容会把输出吃光（实测返回空串）。
    # /no_think 是它的软开关，其他模型当普通文本忽略即可。
    sys_msg = "/no_think\n" + _SYS if no_think else _SYS
    t0 = time.time()
    verdict = {"music": {}, "transitions": {}, "sfx": {}}
    raws, failed = [], 0
    for part in _split_cands(cands, batch):
        prompt = build_prompt(chapter, part, tone, patches)
        try:
            raw = backend.complete(sys_msg, prompt)
        except Exception as e:                   # 模型挂了不能拖垮出稿
            failed += 1
            if log:
                log("判断层：模型调用失败（%s），本批按规则结果出稿" % e)
            continue
        raws.append(raw)
        got = parse_reply(raw, part)
        for k in verdict:
            verdict[k].update(got[k])

    if log:
        log("判断层：%s %d 候选 → %d 条裁定（%.1fs%s）" % (
            chapter.get("title"), sum(len(v) for v in cands.values()),
            sum(len(v) for v in verdict.values()), time.time() - t0,
            "，%d 批失败" % failed if failed else ""))

    if use_cache and not failed:
        cache["chapters"][key] = verdict
        save_cache(pdir, cache)
    return {"verdict": verdict, "cached": False, "raw": "\n".join(raws)}


def cached_verdict(pdir, chapter, tone, patches, grade=""):
    """出稿时只读缓存，不调模型。没有缓存（或指纹不匹配）就返回 None，
    成品按规则结果出——出稿仍是秒级，判断在单独步骤里做。"""
    if not pdir:
        return None
    if tone is None:
        tone = load_tone_card(pdir)
    key = "%s#%s" % (chapter.get("title") or "?",
                     fingerprint(chapter, tone, patches, grade))
    cache = load_cache(pdir)
    hit = (cache.get("chapters") or {}).get(key)
    return _normalize_verdict(hit) if hit else None


def apply_verdict(events, scenes, music, verdict):
    """把裁定量套回规则结果。返回 (events, scenes, music, stats)。"""
    st = {"music_dropped": 0, "music_retuned": 0,
          "transition_dropped": 0, "sfx_dropped": 0}
    if not verdict:
        return events, scenes, music, st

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


def _selftest():
    """离线自测：假后端返回固定回答，验证 候选→提示词→解析→套用→缓存 全链路。"""
    import tempfile
    import parse_script_docx as P

    here = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(here, "..", "..", "..", "文稿",
                       "我就是大灾变！_完整改稿_对白标注.docx")
    d = P.load_script(src)
    ch = d["chapters"][1]
    import sfx_events as E
    scenes = E.detect_scenes(ch["paragraphs"], None)
    bgms = [{"start": 161, "end": 206, "role": "氛围", "role_word": "空灵",
             "bgm_genre": "空灵", "bgm_type": "环境音景"}]
    events = {206: {"sounds": ["笑"], "evidence": [], "classes": []}}
    cands = collect_candidates(ch, scenes, bgms, events)

    class Fake:
        def __init__(self, reply):
            self.reply = reply

        def complete(self, system_text, user_text):
            assert "【候选点】" in user_text
            assert "【评审取舍（示例）】" in user_text
            return self.reply

    ok = fail = 0

    def check(name, cond, extra=""):
        nonlocal ok, fail
        if cond:
            ok += 1
        else:
            fail += 1
            print("  ✗ %s %s" % (name, extra))

    tmp = tempfile.mkdtemp(prefix="judge_")
    try:
        r = judge_chapter(tmp, ch, cands, ("黑暗", {}), [], Fake("M1 删\nS1 删 笑"))
        v = r["verdict"]
        check("音乐被删", v["music"].get(161, {}).get("keep") is False, v)
        check("音效被删", v["sfx"].get(206) == ["笑"], v)

        ev, sc, mu, st = apply_verdict(events, scenes, bgms, v)
        check("音乐段归零", len(mu) == 0, mu)
        check("笑被剔除", 206 not in ev, ev)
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
                           [{"note": "这种内心独白不要音乐", "line": 161}], Fake2())
        check("补丁变了要重判", r3["cached"] is False and Fake2.calls == 1, r3)
        check("保留裁定生效", r3["verdict"]["music"][161]["keep"] is True, r3["verdict"])

        prob = build_prompt(ch, cands, ("黑暗", {}), [{"note": "删", "line": 1}])
        check("提示词含转场候选", "[T" in prob, "")
        check("提示词含音效候选", "[S" in prob, "")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    print("judge selftest: %d/%d" % (ok, ok + fail))
    return fail == 0


def run_project(pdir, chapters=None, server="http://127.0.0.1:8080/v1",
                model="local", api_key="", timeout=400, grade="advanced",
                force=False, log=print):
    """对项目跑判断并把结果写进 `判断缓存.json`。chapters=None 表示全书。"""
    import local_analyze as L
    import parse_script_docx as P
    import render_docx as R
    import sfx_events as E

    proj = json.load(io.open(os.path.join(pdir, "项目.json"), encoding="utf-8"))
    src = proj.get("primary") or (proj.get("sources") or [{}])[0].get("path")
    if not src or not os.path.exists(src):
        raise SystemExit("找不到主稿：%s" % src)
    md = os.path.join(pdir, "建议文档.md")
    pt = patches_from_dir(os.path.join(pdir, "评审", "反馈补丁"))
    data = P.load_script(src)
    bgms, _ = R.bgm_for_book(md, src, None)
    backend = L.LocalServerBackend(base_url=server, model=model,
                                   api_key=api_key, timeout=timeout, max_tokens=1200)
    targets = data["chapters"]
    if chapters:
        targets = [data["chapters"][i - 1] for i in chapters
                   if 0 < i <= len(data["chapters"])]
    log("判断层：%d 章 / 补丁示例 %d 条 / 模型 %s" % (len(targets), len(pt), server))
    hit = done = drop = 0
    for ch in targets:
        try:
            sc = E.detect_scenes(ch["paragraphs"], None)
            bg = [b for b in bgms if ch["line"] <= b["start"] <= ch["paragraphs"][-1]["line"]]
            ev = E.detect_events(ch["paragraphs"], ch.get("cast"), None, sfx_families=[])
            cands = collect_candidates(ch, sc, bg, ev)
            r = judge_chapter(pdir, ch, cands, None, pt, backend, grade=grade,
                              use_cache=not force, log=log)
            if r["cached"]:
                hit += 1
            else:
                done += 1
            v = r["verdict"] or {}
            drop += sum(1 for x in (v.get("music") or {}).values() if not x.get("keep"))
        except Exception as e:
            log("判断层：%s 失败（%s），保留规则结果" % (ch.get("title"), e))
    log("判断层完成：新判 %d 章 / 命中缓存 %d 章 / 判删音乐 %d 段" % (done, hit, drop))
    return {"judged": done, "cached": hit, "music_dropped": drop}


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
