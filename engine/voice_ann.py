#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""对白 / OS / 演员录制 的选段标注（人工高于预设）。

背景：音效建议是按行给的，但对白不是按行划的——一句话里可能只有几个字是
笑声、叫喊或 OS；这些是人声表演，不能当音效。用户可在「角色标注」页双击
整句或拖选一段，指定类型与角色，标注跟着项目走。

口径（用户 2026-11-26 定）：
  · 主配角 / 系统的笑、哭、叫喊归声音演员，不出音效；
  · 龙套 / 群众 / 怪物可以出音效；
  · OS 一律是演员录制，即便说话人是龙套；
  · 人工标注高于规则层与模型推测，规则没认出的人声也按标注走。

纯标准库；旁路写失败绝不中断主流程（沿用项目里其它缓存的写法）。
"""
import csv
import hashlib
import io
import json
import os
import re

VERSION = "1"
ANN_FILE = "对白标注.json"
TEXT_FILE = "对白原文.json"
KINDS = ("对白", "OS", "演员录制")

# 只用于「用户选中的那段」：判断这段是不是人声表演。
VOICE_CUE = re.compile(
    r"惨叫|尖叫|惊呼|嘶喊|低呼|大笑|苦笑|冷笑|讪笑|狞笑|笑声|笑出|笑了|"
    r"哭声|抽噎|呜咽|呜呜|哭|喊|叫|吼|哼|呢喃")
# 只用于「规则层给的音效名」：把这类声音从候选/裁定里撤掉。
VOICE_SOUND = re.compile(r"笑声|哭声|抽噎|惊呼|惨叫|嘶喊|闷哼|人声|哼|喊|叫|吼")


def _blank():
    return {"version": VERSION, "annotations": []}


def _path(pdir, name):
    return os.path.join(pdir or "", name)


def load(pdir):
    p = _path(pdir, ANN_FILE)
    if not os.path.exists(p):
        return _blank()
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return _blank()
    anns = [a for a in (d.get("annotations") or []) if isinstance(a, dict)]
    for i, a in enumerate(anns):
        a.setdefault("id", "a%d" % (i + 1))
        a.setdefault("kind", "对白")
        a.setdefault("role", "")
        a.setdefault("level", "")
        a.setdefault("text", "")
        try:
            a["line"] = int(a.get("line") or 0)
            a["start"] = int(a.get("start") or 0)
            a["end"] = int(a.get("end") or a["start"])
        except (TypeError, ValueError):
            a["line"] = a["start"] = a["end"] = 0
    return {"version": VERSION, "annotations": anns}


def save(pdir, data):
    p = _path(pdir, ANN_FILE)
    body = {"version": VERSION, "annotations": data.get("annotations") or []}
    tmp = "%s.%d.tmp" % (p, os.getpid())
    try:
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(body, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True
    except OSError:
        try:
            with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                json.dump(body, f, ensure_ascii=False, indent=1)
            return True
        except OSError:
            return False


def load_texts(pdir):
    """{行号字符串: 该行去角色前缀后的完整正文}，给界面做字符级选段。"""
    p = _path(pdir, TEXT_FILE)
    if not os.path.exists(p):
        return {}
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return {}
    return d.get("lines") or {}


def save_texts(pdir, lines):
    p = _path(pdir, TEXT_FILE)
    tmp = "%s.%d.tmp" % (p, os.getpid())
    body = {"version": VERSION, "lines": lines}
    try:
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(body, f, ensure_ascii=False, indent=0)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True
    except OSError:
        try:
            with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                json.dump(body, f, ensure_ascii=False, indent=0)
            return True
        except OSError:
            return False


def signature(data):
    """标注一变，判断缓存里的本章裁定就该重算。"""
    items = (data.get("annotations") or []) if isinstance(data, dict) else (data or [])
    blob = json.dumps(items, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def levels_from_result(result):
    out = {}
    for ch in (result or {}).get("chapters", {}).values():
        for e in (ch.get("cast") or []):
            nm = e.get("name")
            if nm and nm not in out:
                out[nm] = e.get("level") or ""
    return out


def for_chapter(data, title):
    if isinstance(data, dict):
        anns = data.get("annotations") or []
    else:
        anns = data or []
    return [a for a in anns if a.get("chapter") == title]


def is_actor_voice(ann, levels=None):
    """这条标注是不是「演员录、不出音效」。龙套人声例外；OS 无例外。"""
    if (ann.get("kind") or "") == "OS":
        return True
    role = ann.get("role") or ""
    lv = (levels or {}).get(role) or ann.get("level") or ""
    if lv == "龙套":
        return False
    return bool(VOICE_CUE.search(ann.get("text") or "")) \
        or ann.get("kind") == "演员录制"


def prompt_block(anns, levels=None):
    """把本章人工标注塞进判断提示词：人工标注高于规则与模型推测。"""
    if not anns:
        return ""
    lines = []
    for a in anns:
        who = a.get("role") or "未定"
        lv = (levels or {}).get(who) or a.get("level") or ""
        who += ("·" + lv) if lv else ""
        seg = a.get("text") or ""
        if is_actor_voice(a, levels):
            lines.append("L%s（%s）%s：「%s」→ 人声表演，由声音演员录制，不要判成音效。"
                         % (a.get("line"), a.get("kind"), who, seg))
        else:
            lines.append("L%s（%s）%s：「%s」→ 龙套人声，可以判成音效。"
                         % (a.get("line"), a.get("kind"), who, seg))
    return ("【人工标注的选段（高于规则与推测）】\n" + "\n".join(lines) + "\n\n")


def drops(anns, events, levels=None):
    """{行号: [要撤掉的人声音效名]}；只撤人声类声音，不动同行的物理音效。"""
    out = {}
    for a in anns or []:
        if not is_actor_voice(a, levels):
            continue
        if not (VOICE_CUE.search(a.get("text") or "") or a.get("kind") == "演员录制"):
            continue
        ln = a.get("line")
        for s in ((events or {}).get(ln, {}) or {}).get("sounds") or []:
            if VOICE_SOUND.search(s) and s not in out.setdefault(ln, []):
                out[ln].append(s)
    return out


def apply_to_verdict(jv, drops_map):
    """把人工标注的撤声写进裁定（模型没跑时出稿也照此执行）。"""
    out = {"music": {}, "transitions": {}, "sfx": {}}
    for k in ("music", "transitions", "sfx"):
        out[k].update((jv or {}).get(k) or {})
    for ln, sounds in (drops_map or {}).items():
        try:
            ln = int(ln)
        except (TypeError, ValueError):
            continue
        cur = list(out["sfx"].get(ln) or [])
        for s in sounds:
            if s not in cur:
                cur.append(s)
        out["sfx"][ln] = cur
    return out


def handling(ann, levels=None):
    role = ann.get("role") or ""
    lv = (levels or {}).get(role) or ann.get("level") or ""
    if lv == "龙套" and ann.get("kind") != "OS":
        return "龙套人声（按音效）"
    if ann.get("kind") == "OS":
        return "OS（演员录制）"
    if ann.get("kind") == "对白":
        return "对白（演员录制）" if is_actor_voice(ann, levels) else "对白（龙套，按音效）"
    return "演员录制（不出音效）"


def write_recording_csv(result, data, out_path, actors=None):
    """全书演员录制清单：给后期的不是书名/路径，而是可直接录的段落。

    actors 给定时多一列「演员」，并按演员分组排——后期拿到表就能一个人一张
    拆出去，不用自己在几百行里挑。没分配演员的排在最后，一眼看得见还缺谁。
    """
    levels = levels_from_result(result)
    titles = list((result or {}).get("chapters", {}).keys())
    anns = []
    for ti, title in enumerate(titles, 1):
        for a in for_chapter(data, title):
            anns.append((ti, title, a))
    if actors:
        # 稳定排序：演员名字典序，同一个人内部仍是章节顺序；未分配的垫底。
        anns.sort(key=lambda r: (actors.get(r[2].get("role") or "") or "\uffff", r[0]))
    fields = ["序号", "演员", "章", "行", "起止", "类型", "角色", "层级",
              "处理", "原文片段", "备注"]
    with io.open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(fields)
        for i, (ti, title, a) in enumerate(anns, 1):
            who = a.get("role") or ""
            w.writerow([i, (actors or {}).get(who) or "", "%d.%s" % (ti, title),
                        a.get("line"),
                        "%d-%d" % (a.get("start", 0), a.get("end", 0)),
                        a.get("kind"), who,
                        (levels or {}).get(who) or a.get("level") or "",
                        handling(a, levels), a.get("text") or "", a.get("note") or ""])
    return len(anns)


def selftest():
    anns = [
        {"chapter": "第一章", "line": 12, "start": 3, "end": 7,
         "kind": "演员录制", "role": "甲", "text": "他大笑起来"},
        {"chapter": "第一章", "line": 20, "start": 0, "end": 4,
         "kind": "演员录制", "role": "路人", "text": "惨叫声"},
        {"chapter": "第一章", "line": 30, "start": 0, "end": 8,
         "kind": "OS", "role": "路人", "text": "我不想死"},
    ]
    levels = {"甲": "主角", "路人": "龙套"}
    assert is_actor_voice(anns[0], levels)
    assert not is_actor_voice(anns[1], levels)
    assert is_actor_voice(anns[2], levels)
    ev = {12: {"sounds": ["短促笑声", "脚步声"]}, 20: {"sounds": ["龙套惨叫声"]}}
    d = drops(anns, ev, levels)
    assert d == {12: ["短促笑声"]}, d
    jv = apply_to_verdict({"music": {}, "transitions": {}, "sfx": {12: ["脚步声"]}}, d)
    assert jv["sfx"][12] == ["脚步声", "短促笑声"], jv
    assert "演员录制" in prompt_block([anns[0]], levels)
    assert signature({"annotations": anns}) == signature({"annotations": anns})
    print("voice_ann selftest: 通过")


if __name__ == "__main__":
    selftest()
