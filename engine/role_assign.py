#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""说话人判定：规则给锚点，模型按原文顺序填空，交叉验证后交人工按回合确认。

为什么不全自动（实测口径，见 .build/P1/P2/P3d 报告）：
  规则 v14  32.4% / 99.2%   —— 只写这一层
  模型整段  约 78~80%        —— 只做预选建议，不直接写盘
  交替+主语一致 94~96%       —— 两个独立信号一致时才自动写
  其余                       —— 按「回合」复核（操作量比逐句少 60%）

纯标准库；服务地址由调用方给（桌面版复用本地 8080 的 llama-server）。
"""
import hashlib
import io
import json
import os
import re
import urllib.request

import role_rules

VERSION = "1"
CACHE_NAME = "角色判定.json"

WINDOW = 20          # 候选锚点窗口（块）
BATCH_UNK = 5        # 每批待填块
MAX_SPAN = 44        # 批内最大跨度
GAP = 2              # 回合允许夹的最多叙述段
UNK = "未定"

SPEECH_KINDS = ("dialogue", "mixed", "inner", "speech_cont", "system")
SYS = ("你是有声书画本的对白归属判定器。按原文顺序阅读，判断每句对白是谁说的。"
       "只从给定的在场角色里选，拿不准写「未定」。只输出 JSON。")


def txt(p):
    return re.sub(r"\s+", " ", p.get("clean") or p.get("text") or "").strip()


def _chat(server, messages, max_tokens=600, temp=0.0):
    """OpenAI 兼容 chat；server 形如 http://127.0.0.1:8080/v1。"""
    url = server.rstrip("/") + "/chat/completions"
    body = json.dumps({"model": "local", "messages": messages,
                       "max_tokens": max_tokens, "temperature": temp,
                       "chat_template_kwargs": {"enable_thinking": False}},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        d = json.loads(r.read().decode("utf-8"))
    return d["choices"][0]["message"]["content"]


def parse_obj(raw):
    raw = re.sub(r"</?think>", "", raw or "")
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return {}
    try:
        got = json.loads(m.group(0))
    except Exception:
        return {}
    return got if isinstance(got, dict) else {}


def _is_block(p):
    return (p.get("kind") in SPEECH_KINDS
            or bool((p.get("speakers") or [None])[0]))


def _candidates(paras, names, lab, grp, freq):
    """v3 候选：规则锚点 + 窗口内叙述提及 + 本章高频 top3（实测召回 94.7%）。"""
    out = []
    for j in range(max(0, grp[0] - WINDOW), min(len(paras), grp[-1] + WINDOW + 1)):
        if j in lab and lab[j][0] not in (UNK, "系统") and lab[j][0] not in out:
            out.append(lab[j][0])
        if j not in lab:
            t = txt(paras[j])
            for nm in role_rules.names_in(t, names):
                if nm[1] not in out:
                    out.append(nm[1])
    for nm in sorted(names, key=lambda n: (-freq.get(n, 0), n))[:3]:
        if nm not in out:
            out.append(nm)
    return [n for n in out if n != "系统"]


def _info(ch):
    d = {}
    for e in ch.get("cast") or []:
        nm = e.get("name")
        if not nm or nm in d:
            continue
        bits = [x for x in (e.get("level"), e.get("gender"), e.get("desc")) if x]
        d[nm] = "·".join(bits)[:34]
    return d


def _batch(paras, names, lab, grp, info, freq):
    cand = _candidates(paras, names, lab, grp, freq)
    ctx, no2line, no = [], {}, 0
    for j in range(max(0, grp[0] - 6), min(len(paras), grp[-1] + 7)):
        q = paras[j]
        t = txt(q)[:110]
        if not t:
            continue
        if j in lab:
            if lab[j][0] == "系统":
                continue
            ctx.append("  〔%s〕%s" % (lab[j][0], t))
        elif j in grp:
            no += 1
            no2line[no] = paras[j]["line"]
            ctx.append("  〔%d〕%s" % (no, t))
        else:
            ctx.append("  〔叙述〕" + t)
    L = ["== 待判断的对白块 ==", "【在场角色】（只能从这些人里选）"]
    for n in cand:
        L.append("  %s%s" % (n, "（" + info.get(n, "") + "）" if info.get(n) else ""))
    L.append("【原文片段】（按原文顺序；标了名字的是已确定的，带编号的是待填）")
    L += ctx
    L += ["", "请判断每个编号的对白是谁说的。规则：",
          "1. 只能从【在场角色】里选；",
          "2. 看紧邻的〔叙述〕——写谁的动作/神态，通常就是谁在说；",
          "3. 对话是来回交替的：上一个是 A，这一句多半换成另一个人；",
          "4. 台词里在称呼某人的（「X，你…」），被称呼的人不是说话人；",
          "5. 叙述里常用身份/特征指人（如「精灵少年」「为首女巫」「骑士队长」），"
          "要对应到【在场角色】里的名字；对不上就是未定。",
          "6. 拿不准就写「未定」，不要猜。",
          '只输出 JSON：{"1":"名字","2":"名字"}']
    return cand, no2line, "\n".join(L)


def _turns(paras, blocks):
    """回合 = 连续对白块，中间最多夹 GAP 个非对白段。"""
    out, cur, gap = [], [], 0
    for i, p in enumerate(paras):
        if i not in blocks:
            gap += 1
            if cur and gap > GAP:
                out.append(cur)
                cur = []
            continue
        if cur and gap > GAP:
            out.append(cur)
            cur = []
        gap = 0
        cur.append(i)
    if cur:
        out.append(cur)
    return out


def _alt(turn, blocks, names):
    """交替推断：回合内只有 2 人且有锚点时才推，否则返回空字典。"""
    people = []
    for i in turn:
        who = blocks[i]["pred"]
        if who == UNK:                       # 规则没判的用模型建议扩出「这一回合有谁」
            who = blocks[i]["suggest"]
        if who and who != UNK and who not in people:
            people.append(who)
    if len(people) != 2:
        return {}
    anchors = [(k, blocks[i]["pred"]) for k, i in enumerate(turn)
               if blocks[i]["pred"] in people]
    if not anchors:
        return {}
    pred = [None] * len(turn)
    for k, who in anchors:
        pred[k] = who
    k0 = anchors[0][0]
    for k in range(k0 + 1, len(turn)):
        other = [p for p in people if p != pred[k - 1]]
        pred[k] = other[0] if other else pred[k - 1]
    for k in range(k0 - 1, -1, -1):
        other = [p for p in people if p != pred[k + 1]]
        pred[k] = other[0] if other else pred[k + 1]
    return {turn[k]: pred[k] for k in range(len(turn))
            if blocks[turn[k]]["source"] != "规则"}


def _next_subject(paras, i, names):
    if i + 1 >= len(paras) or paras[i + 1].get("kind") != "narration":
        return None
    return role_rules.unique_narr_wide("", txt(paras[i + 1]), names)


def assign(data, server=None, chapters=None, progress=None):
    """data = parse_script_docx.load_script() 的结果。

    返回 {version, source, chapters: {标题: {cast, blocks, turns}}, stats}。
    blocks 的键是行号；每条含 pred / source / cand / suggest / auto。
    """
    chs = data["chapters"]
    if chapters:
        chs = [chs[i] for i in chapters if 0 <= i < len(chs)]
    result, stats = {}, {"blocks": 0, "rule": 0, "model": 0, "cross": 0,
                         "manual": 0, "batches": 0}
    for ch in chs:
        paras = ch["paragraphs"]
        # 「系统」必须留在名字表里：系统面板要判成系统块，过滤掉会让自动层白丢一类。
        names = [e["name"] for e in (ch.get("cast") or []) if e.get("name")]
        if not names:
            continue
        info, freq = _info(ch), {}
        for p in paras:
            for w in (p.get("speakers") or []):
                freq[w] = freq.get(w, 0) + 1
        lab, blocks = {}, {}
        for i, p in enumerate(paras):
            if not _is_block(p):
                continue
            stats["blocks"] += 1
            pred, why = role_rules.decide(p, i, paras, names)
            if pred and role_rules.is_vocative(p.get("speech_text") or "", pred):
                pred, why = None, "呼语否决"
            rec = {"line": p["line"], "kind": p["kind"], "text": txt(p)[:160],
                   "pred": pred or UNK, "source": "规则" if pred else UNK,
                   "why": why, "cand": [], "suggest": UNK, "auto": bool(pred),
                   "labeled": bool((p.get("speakers") or [None])[0])}
            if pred:
                lab[i] = (pred, why)
                stats["rule"] += 1
            blocks[i] = rec

        unknown = [i for i, b in blocks.items()
                   if b["pred"] == UNK and b["kind"] != "system"]
        k = 0
        while k < len(unknown) and server:
            grp = [unknown[k]]
            k += 1
            while k < len(unknown) and len(grp) < BATCH_UNK \
                    and unknown[k] - grp[0] <= MAX_SPAN:
                grp.append(unknown[k])
                k += 1
            cand, no2line, prompt = _batch(paras, names, lab, grp, info, freq)
            try:
                raw = _chat(server, [{"role": "system", "content": SYS},
                                     {"role": "user", "content": prompt}])
            except Exception:
                continue                         # 服务不可用：保留空建议，交给人工
            stats["batches"] += 1
            got = parse_obj(raw)
            by_line = {b["line"]: b for b in blocks.values()}
            for no, ln in no2line.items():
                b = by_line.get(ln)
                if b is not None:
                    who = got.get(str(no)) or got.get("T%d" % no) or UNK
                    if isinstance(who, dict):
                        who = who.get("who") or UNK
                    who = re.sub(r"[^\u4e00-\u9fa5A-Za-z.·]", "", str(who)).strip() or UNK
                    b["cand"] = cand
                    b["suggest"] = who if who in cand else UNK
                    stats["model"] += 1

        # 交叉验证：模型建议与两个独立信号一致才自动写盘
        for turn in _turns(paras, blocks):
            alt = _alt(turn, blocks, names)
            for i in turn:
                b = blocks[i]
                if b["pred"] != UNK or b["suggest"] == UNK:
                    continue
                prev = None
                for j in range(i - 1, -1, -1):
                    if j in blocks and blocks[j]["pred"] != UNK:
                        prev = blocks[j]["pred"]
                        break
                s = _next_subject(paras, i, names)
                # 两个独立信号一致时提高建议可信度，但不自动写盘：
                # 实测产品口径下这一档只有 84~92%（论文口径 94% 依赖 gold 两人回合），
                # 达不到「自动部分基本无错」的门槛。自动只走规则层，其余交人工确认。
                if (alt.get(i) and alt[i] == b["suggest"]) or \
                   (s and s == b["suggest"] and prev != b["suggest"]):
                    b["source"] = "交叉建议"
                    stats["cross"] += 1
                else:
                    stats["manual"] += 1
        turns = []
        for n, turn in enumerate(_turns(paras, blocks), 1):
            turns.append({"id": n, "lines": [blocks[i]["line"] for i in turn],
                          "people": sorted({blocks[i]["pred"] for i in turn
                                            if blocks[i]["pred"] != UNK}),
                          "auto": all(blocks[i]["auto"] for i in turn)})
        result[ch["title"]] = {
            "cast": [{"name": e.get("name"), "cv": e.get("cv"), "gender": e.get("gender"),
                      "level": e.get("level"), "desc": e.get("desc")}
                     for e in (ch.get("cast") or [])],
            "blocks": {str(b["line"]): b for b in blocks.values()},
            "turns": turns,
        }
        if progress:
            progress(ch["title"], stats)
    return {"version": VERSION, "source": data.get("source") or "",
            "chapters": result, "stats": stats}


def fingerprint(data):
    """源稿路径 + 正文哈希 + 规则口径 → 缓存键（不读 mtime，语义变化才重算）。"""
    h = hashlib.sha256()
    h.update(VERSION.encode("utf-8"))
    h.update((data.get("source") or "").encode("utf-8"))
    for ch in data["chapters"]:
        for p in ch["paragraphs"]:
            h.update(("%s\x01%s\x02" % (p.get("line"), p.get("text") or "")).encode("utf-8"))
    return h.hexdigest()[:16]


def load(pdir):
    p = os.path.join(pdir, CACHE_NAME)
    if not os.path.exists(p):
        return None
    try:
        d = json.load(io.open(p, encoding="utf-8"))
        return d if d.get("version") == VERSION else None
    except Exception:
        return None


def save(pdir, data):
    """旁路写失败绝不中断主流程。"""
    p = os.path.join(pdir, CACHE_NAME)
    tmp = "%s.%d.tmp" % (p, os.getpid())
    try:
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True
    except OSError:
        try:
            with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            return True
        except OSError:
            return False


def selftest():
    """不用模型：规则层 + 回合切分 + 缓存往返。"""
    paras = [
        {"line": 1, "kind": "narration", "clean": "甲推开门。", "text": "甲推开门。",
         "speakers": [], "speech_text": ""},
        {"line": 2, "kind": "mixed", "clean": "甲说道：「走吧。」", "text": "甲说道：「走吧。」",
         "speakers": [], "speech_text": "「走吧。」"},
        {"line": 3, "kind": "dialogue", "clean": "「不去。」", "text": "「不去。」",
         "speakers": [], "speech_text": "「不去。」"},
    ]
    data = {"source": "selftest", "chapters": [
        {"title": "测试", "line": 1,
         "cast": [{"name": "甲", "gender": "男", "level": "主角", "desc": ""}],
         "paragraphs": paras}]}
    r = assign(data)
    b = r["chapters"]["测试"]["blocks"]
    assert b["2"]["pred"] == "甲" and b["2"]["source"] == "规则", b["2"]
    assert len(r["chapters"]["测试"]["turns"]) >= 1
    assert fingerprint(data) == fingerprint(data)
    print("role_assign selftest: 通过")


if __name__ == "__main__":
    selftest()
