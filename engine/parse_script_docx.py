#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""已分配角色的完整改稿 → 结构化输入（穿插稿 v2 的输入层）。

纯标准库解析 OOXML，零算力、不改动源文档。
关键事实（2026-11-11 实测）：
  * 改稿 w:p 段落数 = 原 txt 行数 = 30524，**逐行一一对应**；
    去掉【角色-性别】前缀后对齐率 99.85%（其余是改稿的少量文字订正）。
  * 因此旧 markdown 成品里的绝对行号 1..30524 可**直接沿用**，无需重新映射。
  * 角色前缀 6666 个 / 205 角色，与 `角色分配表.md` 的结算口径一致。
  * 每章 = 1 个 Heading2 + 紧随其后的 6 列角色表（本章出场角色）+ 正文段落。

用途：把「角色归属」接进音效判据 —— 主配角的笑/哭/喊交声音演员不算音效，
只有龙套的才算；并保留原文的角色前缀供后期制作对照。

用法：
  python parse_script_docx.py --chapter 1 --stats
  python parse_script_docx.py --chapter 1 --out script_ch1.json
  python parse_script_docx.py --all --out script_all.json
"""
import argparse
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
# 跨书兼容：主书是【角色-男/女(-OS)?】，画本是【角色-CV名】
#   group(1)=角色名 / group(2)=性别或 CV / group(3)=OS
ROLE_RE = re.compile(r"【([^】]+?)-(男|女|[^】\-]+?)(?:-(OS))?】")
SYSTEM_RE = re.compile(r"【[^】]*】")
# 系统声部是「补丁」：纯文本里的系统对白常常**没有双引号**，只能靠【】认出来
# （用户口径 11-26）。不认这一段，它会掉进叙述或对白，被judge判给某个人。
SYSTEM_ONLY_RE = re.compile(r"(?:【[^】]*】)+")
# 跨行系统块（§42）：开括号在上一行、闭括号在后面某行的【…】整段都是系统信息。
# 用户口径（12-03）：没有发言人交代的【】之内一律算系统，跨行也一样。
# OPEN：整行以【开头且本行没有】→ 开块；CLOSE：行内出现】→ 闭块。
SYSTEM_OPEN_RE = re.compile(r"^【[^】]*$")
SYSTEM_CLOSE_RE = re.compile(r"】")
# 书信护栏：抬头带「亲启/敬启/致X」的【…】是有落款人的私信，不是系统面板。
# 用户口径（12-03）：只有「没有发言人交代的【】」才算系统。
BOOK_LETTER_RE = re.compile(r"^【[^】]{0,16}(?:亲启|敬启|台鉴|惠启|启[：:]|致[：:]|吾儿)")
CHAPTER_RE = re.compile(r"^第[一二三四五六七八九十百千零〇\d]+\s*章")


def _load_style_names(z):
    """styleId → 样式名小写。画本章标题用 styleId='3'，名称才是 'heading 3'。"""
    names = {}
    try:
        st = z.read("word/styles.xml").decode("utf-8")
    except KeyError:
        return names
    for m in re.finditer(r'<w:style\b[^>]*w:styleId="([^"]+)"[^>]*>(.*?)</w:style>', st, re.S):
        nm = re.search(r'<w:name\s+w:val="([^"]+)"', m.group(2))
        if nm:
            names[m.group(1)] = nm.group(1).lower()
    return names


def _is_heading(style, style_names, text):
    s = (style_names.get(style) or style).lower()
    return (s.startswith("heading") or s.startswith("标题")
            or bool(CHAPTER_RE.match(text.strip())))


def _infer_level(name):
    """无外部层级表（或不属于本书）时的内置启发式。"""
    if "龙套" in name:
        return "龙套"
    if "系统" in name:
        return "系统声部"
    return "次要配角"


def _scan_speech(s, inside=False, cont_lead=True):
    """按中文双引号逐字符切分「叙述 / 对白」，支持跨行延续。

    inside 为上一行结束时是否仍在对白中；返回 (叙述, 对白, 结束时是否仍在对白中)。
    叙述片段用于事件检测，对白片段一律不参与（用户判据：对白是角色说的话，不是做的动作）。

    cont_lead（12-15 口径）：跨段对白的中间段、行首出现开引号时，它是**排版补的
    起始引号**，不开启新的说话槽。标准写法是「每段头补一个左引号、只在最后一段
    段末补右引号」；只看左引号个数会数出多个对白，把一个人的话当成两个人。
    本书的写法更省（中间段干脆不放左引号），那条路径不经过这里，行为不变。
    """
    narr, speech = [], []
    buf_n, buf_s = [], []
    for ch in s:
        if not inside and ch == "“":
            if buf_n:
                narr.append("".join(buf_n))
                buf_n = []
            inside = True
            buf_s.append(ch)
        elif inside and ch == "”":
            buf_s.append(ch)
            speech.append("".join(buf_s))
            buf_s = []
            inside = False
        elif cont_lead and inside and ch == "“" and not "".join(buf_s).strip():
            # 同一对引号跨段时，第二段起的那个左引号是排版补的，不算新的开口。
            # 仅限**段首**：句中嵌套的引号（「他说，“走吧。”」）照旧保留。
            continue
        else:
            (buf_s if inside else buf_n).append(ch)
    if buf_n:
        narr.append("".join(buf_n))
    if buf_s:
        speech.append("".join(buf_s))
    return "".join(narr), "".join(speech), inside


# 单引号整行包裹 = 想的话（内心独白）。要求内部没有第二种引号、且不是
# 「‘回档’这样强大的能力」那种短专名——那条首尾不成对，天然被挡。
_SQ_OS = re.compile(r"^‘[^‘’“”]{4,}’$")

# 无引号的内心独白：第三人称小说里突然插一句「我……」。
# 用户判据（11-26）：一直用第三人称描述，突然插入一句「我」怎么怎么样，
# 大概率是 OS，不需要引号就能判。四条同时满足才收，宁少不错。
_P_FIRST = re.compile(r"(?<![自各])我(?!们)")
_P_SECOND = re.compile(r"[你您]")
_P_SAY = re.compile(r"(说道|问道|笑道|答道|喊道|叫道|沉声|低声|轻声|开口|回答|"
                    r"嘀咕|暗道|心道|想道|喃喃|怒吼|咆哮)")
_OS_HEAD = 8          # 第一人称必须出现在句首 8 字内


def looks_like_os(t):
    """这一行像不像没有引号的内心独白。

    · 全行没有任何引号——有任意一种就说明是排版过的对白或单引号 OS；
    · 「我」在句首 8 字内——叙述里的「他说我」不在句首，不收；
    · 没有第二人称——有「你/您」是在跟人说话，那是漏开引号的对白；
    · 没有引述动词——「说道/心道」出现说明在写「谁在说」，不是谁在想。
    """
    if not t or len(t) < 4 or any(q in t for q in "“”‘’"):
        return False
    m = _P_FIRST.search(t)
    if not m or m.start() > _OS_HEAD:
        return False
    # 「我」得是主语，不能是宾语：「他看着我」「德亚告诉我」不是内心独白。
    # 句首到「我」之间出现第三人称，或紧贴着看/对/让这类词，都不收。
    head = t[:m.start()]
    if re.search(r"(他|她|它|他们|她们|它们)", head):
        return False
    tail = head.rstrip(" 　，,、")
    if tail and tail[-1] in "对向朝给让被把跟与和看望听叫请找问拉扶推拦等带替为":
        return False
    if _P_SECOND.search(t) or _P_SAY.search(t):
        return False
    return True


def os_rule_enabled(texts):
    """这本书适不适合用「突然出现我 = OS」这条规则。

    第一人称小说通篇都是「我」，那条规则会把正常叙述全判成内心独白。
    所以先看全书占比：超过 15% 的行是「行首我 + 无引号」，就认定是第一人称
    写法，规则关掉。短文本用绝对条数（20 条）兜底，避免几行样本就下结论。
    """
    texts = list(texts or [])
    n = 0
    for t in texts:
        s = (t or "").strip()
        if len(s) < 6 or any(q in s for q in "“”‘’"):
            continue
        m = _P_FIRST.search(s)
        if m and m.start() <= _OS_HEAD and not _P_SECOND.search(s):
            n += 1
    if len(texts) < 150:
        return n < 20
    return n / float(len(texts)) < 0.15


def classify_line_st(stripped, is_os=False, in_speech=False, os_enabled=True,
                     in_system=False):
    """classify_line 的带状态版本：多返回一位「结束时是否仍在跨行系统块里」。

    跨行系统（§42）：没有发言人交代的【】内是系统信息，开括号未闭合时，
    后续行（哪怕没有【】）继续算系统，直到某行出现】。第19章 L1702-1705
    就是这种写法——开在 L1702、合在 L1705，旧版只有 L1706 被认成系统。

    单行口径与 classify_line 完全一致；只在检测到「以【开头且无】」时进入块。
    """
    if in_system:
        # 块内行：整行算系统；本行闭合】就复位，否则延续。
        still = not SYSTEM_CLOSE_RE.search(stripped)
        return "system", "", stripped, in_speech, still
    if not stripped:
        return "blank", "", "", in_speech, False
    if SYSTEM_ONLY_RE.fullmatch(stripped):
        return "system", "", stripped, in_speech, False
    if SYSTEM_OPEN_RE.match(stripped) and not BOOK_LETTER_RE.match(stripped):
        # 开括号未闭合：进入跨行系统块（书信抬头除外——有落款人，不是系统）
        return "system", "", stripped, in_speech, True
    k, a, s, ins = classify_line(stripped, is_os, in_speech, os_enabled)
    return k, a, s, ins, False


def classify_line(stripped, is_os=False, in_speech=False, os_enabled=True):
    """把一行切成 (kind, action_text, speech_text, 结束时的 in_speech)。

    txt 与 docx 两条解析路径共用这一处口径，避免同一本书换格式出两种结果。
    三种「看着像叙述、其实不是」的写法在这里认掉，否则会被事件检测当成动作：
      · 系统面板【…】整行；
      · 内心独白：单引号 ‘…’ 整行包裹（本书 214 行），或原稿自带 -OS 前缀；
      · 漏开引号的对白：行内有 ” 但没有 “，且上一行不在对白里（本书 6 行）。
    用户口径（11-26）：这三种都是人声，不是音效，也不能拿去推「谁做了什么」。
    """
    if not stripped:
        return "blank", "", "", in_speech
    if SYSTEM_ONLY_RE.fullmatch(stripped):
        return "system", "", stripped, in_speech
    if _SQ_OS.match(stripped):
        return "inner", "", stripped, False
    if is_os and "“" not in stripped and "”" not in stripped:
        return "inner", "", stripped, False
    if "”" in stripped and "“" not in stripped and not in_speech:
        # 前引号丢在上一段（或跨章重置）了：整行仍是角色说的话，本行收尾。
        return "dialogue", "", stripped, False
    if os_enabled and not in_speech and looks_like_os(stripped):
        # 没有引号的「我……」，在第三人称叙述里就是内心独白（本书 81 行）。
        # in_speech 必须为假：多段对白的中间段也没有引号，那是对白不是 OS。
        return "inner", "", stripped, False
    was_cont = in_speech
    narr, speech, ins = _scan_speech(stripped, in_speech)
    action_text = narr.strip(" 　“”")
    speech_text = speech.strip()
    if was_cont and not action_text:
        kind = "speech_cont"       # 跨行对白延续/收尾，旧版误判为 narration
    elif not action_text:
        kind = "dialogue"          # 对白起始行（含开引号未闭合）
    elif speech_text:
        kind = "mixed"
    else:
        kind = "narration"
    return kind, action_text, speech_text, ins


# ---- 引号里到底是不是「人在说话」---------------------------------------
# 用户口径（12-02）：拟声词（轰/咔嚓/嗖/噗嗤）**不算对白**，它是物体、自然或
# 动作发出的声音；但角色笑声（哈哈哈）、惊叫（啊————）、沉默（……）仍然是
# 角色的对白，不能一起划掉。两者在文本上极像，只能靠字表分开。
#
# 字表是照本书实测填的：「昂————」「昂昂昂昂」全书 27 处全是巨龙/骨龙的叫声；
# 「吼————」也都是龙吼；「噗嗤」是刺入肉体、喷血的声音。而「我命令——」虽然
# 也带破折号，却是被截断的台词，必须留在对白里——所以判据是「全部由拟声字组成」
# 而不是「带破折号」。
_ONOMAT = ("轰隆隆", "轰隆", "轰轰轰", "轰轰", "轰", "咔嚓", "咔", "啪", "砰", "咚",
           "嘭", "哗啦", "哗", "唰", "咻", "嗖", "叮当", "叮", "嗡", "咕噜", "咕",
           "嘎", "吱", "嗵", "哐", "铛", "滴答", "滴", "嗒", "簌簌", "簌",
           "撕拉", "刺啦", "撕", "滋", "呱", "呲", "锵", "噗嗤", "噗", "嗤",
           "噼里啪啦", "噼", "昂", "吼", "呜")
# 人嘴发出的声音：笑、哭、惊呼、惨叫、应答、沉吟。这些是**对白**（用户 12-19：
# 惨叫、大笑、哭泣、喘气等只要标在双引号对白内就算角色台词；只有哗啦/刺啦/
# 嗖 这类物体、动作声才是音效）。「嗷」「嘶」全书实测也是角色（兽人/虫）的叫声。
_VOICE = ("啊啊啊", "啊", "呀", "哎", "唉", "嘿", "哈哈", "哈", "呵", "嘻", "嗯",
          "唔", "哦", "噢", "咦", "喂", "哼", "呃", "呜呜", "呐", "咯", "哟",
          "嘛", "吧", "呸", "嘘", "呵呵", "嘻嘻", "嘿嘿", "嗷", "嘶")
# 引号里除了这些没有别的：短促、无实义，才可能是拟声或纯人声。
_EDGE_RE = re.compile(r"[\s　“”‘’\"'—–\-~～…‥\.。，,！!？?、；;：:（）()【】]+")


def _alt_re(words):
    return re.compile("^(?:" + "|".join(sorted(words, key=len, reverse=True)) + ")+$")


_ONO_RE = _alt_re(_ONOMAT)
_VOICE_RE = _alt_re(_VOICE)


def classify_speech(speech):
    """引号内内容是哪种声音："onomat" 拟声 / "voice" 纯人声 / "normal" 正常台词。

    只判「短且全部由单一类字组成」的情况，长句一律 normal——正常台词里出现
    「轰」或「啊」太常见，不该被划成拟声。
    """
    s = (speech or "").strip()
    core = _EDGE_RE.sub("", s)
    if not core:
        return "voice" if s else ""      # 只剩「……」「！！」：是角色的反应
    if len(core) > 10:
        return "normal"
    if _ONO_RE.match(core):
        # 12-19：全书 11 处「呜」里 10 处是号角声（「呜呜————」带破折号），
        # 只有 ch31「呜呜呜！！」是人嘴的惨叫（后叙：德亚发出‘呜呜’的声音）。
        # 号角声全带破折号尾，带「！/？」尾的「呜」才是角色台词，返还人声。
        if re.fullmatch(r"呜+", core) and re.search(r"[！!？?][”\"」』]?$", s):
            return "voice"
        return "onomat"
    if _VOICE_RE.match(core):
        return "voice"
    return "normal"


def label_speech_kinds(chapters):
    """给每个段落补 `speech_kind`，供对白归属与画本渲染分流。

    不动 kind（下游全按 kind 分支，改它风险太大），只加一个旁路标记。
    """
    for ch in chapters or []:
        for p in ch.get("paragraphs") or []:
            if p.get("kind") in ("dialogue", "mixed", "speech_cont", "inner"):
                p["speech_kind"] = classify_speech(
                    p.get("speech_text") or p.get("clean") or "")
    return chapters


def _text(node):
    return "".join(t.text or "" for t in node.iter(W + "t"))


def _hex6(v):
    """只放行 6 位十六进制色值；auto / themeColor / 带 # 之外的脏值一律不带。"""
    v = (v or "").strip().lstrip("#")
    return "#" + v.upper() if re.fullmatch(r"[0-9A-Fa-f]{6}", v) else ""


def _runs(node):
    """按 run 取文字 + 底纹色/字色，供界面样章 1:1 还原原稿配色。

    实测原稿用的是 run 级 `w:rPr/w:shd@w:fill` + `w:rPr/w:color@w:val`（成对），
    **不是** `w:highlight`。只认 6 位十六进制，避免把 OOXML 里的 auto /
    themeColor 之类塞进 HTML。相邻同色 run 合并，一句话不会拆成几十个 span。
    整段都没颜色就返回 []，前端自动退回纯文本，不白撑大评审数据。
    """
    out = []
    for r in node.iter(W + "r"):
        txt = "".join(t.text or "" for t in r.iter(W + "t"))
        if not txt:
            continue
        bg = fg = ""
        rPr = r.find(W + "rPr")
        if rPr is not None:
            shd = rPr.find(W + "shd")
            if shd is not None:
                bg = _hex6(shd.get(W + "fill"))
            color = rPr.find(W + "color")
            if color is not None:
                fg = _hex6(color.get(W + "val"))
        if out and out[-1]["bg"] == bg and out[-1]["fg"] == fg:
            out[-1]["text"] += txt
        else:
            out.append({"text": txt, "bg": bg, "fg": fg})
    if not any(x["bg"] or x["fg"] for x in out):
        return []
    return out


def _para_style(p):
    pPr = p.find(W + "pPr")
    if pPr is None:
        return ""
    s = pPr.find(W + "pStyle")
    return s.get(W + "val") if s is not None else ""


def _load_role_levels(md_path):
    """角色名 → 层级（主角/主要配角/次要配角/系统声部/龙套）。"""
    levels = {}
    if not os.path.exists(md_path):
        return levels
    lines = open(md_path, encoding="utf-8").read().splitlines()
    try:
        start = next(i for i, l in enumerate(lines) if l.startswith("## 四、角色总表"))
    except StopIteration:
        return levels
    for l in lines[start + 1:]:
        if not l.startswith("|") or l.startswith("|---"):
            continue
        c = [x.strip() for x in l.strip().strip("|").split("|")]
        if len(c) >= 2 and c[0] and c[0] != "角色名":
            levels[c[0]] = c[1]
    return levels


def _cast_from_table(tbl, levels):
    rows = tbl.findall(W + "tr")
    if not rows:
        return []
    cast = []
    for r in rows[1:]:
        cells = [_text(c).strip() for c in r.findall(W + "tc")]
        if len(cells) < 6 or not cells[2]:
            continue
        name = cells[2]
        level = levels.get(name) or _infer_level(name)
        cast.append({
            "name": name,
            "cv": cells[1],
            "gender": cells[3],
            "desc": cells[4],
            "lines": cells[5],
            "level": level,
            "is_extra": level == "龙套",
        })
    return cast


# ---------------------------------------------------------------------------
# 派生层级：无外部《角色分配表.md》（或覆盖过低=疑似别书）时，从
# 「嵌入角色表 + 正文【角色-CV】前缀」推导 角色名→层级。
# 设计原则（铁律#6：不写死某本书）：
#   * 跨书不写死绝对阈值，用「书内相对频次」分档；
#   * 角色描述里的显式关键词（主角/配角/龙套/系统…）优先于频次；
#   * 外部表已匹配到本书的角色仍作覆盖，精校过的层级不丢。
# 层级取值同外部表：主角 / 主要配角 / 次要配角 / 系统声部 / 龙套。
# ---------------------------------------------------------------------------
_LEVEL_KW = [
    ("龙套", "龙套"), ("路人", "龙套"), ("群众", "龙套"), ("炮灰", "龙套"),
    ("主角", "主角"), ("男主", "主角"), ("女主", "主角"), ("第一主角", "主角"),
    ("反派", "主要配角"), ("最终敌人", "主要配角"), ("boss", "主要配角"), ("BOSS", "主要配角"),
    ("配角", "主要配角"), ("重要角色", "主要配角"),
    ("系统", "系统声部"),
]


def _derive_level_from_desc(desc):
    if not desc:
        return None
    for kw, lvl in _LEVEL_KW:
        if kw in desc:
            return lvl
    return None


def derive_levels(chapters):
    """从嵌入角色表与正文前缀派生 角色名→层级；无可用数据返回 {}。"""
    stats = {}
    for ch in chapters:
        cid = id(ch)
        for e in ch.get("cast", []) or []:
            n = e.get("name")
            if not n:
                continue
            s = stats.setdefault(n, {"ch": set(), "desc": "", "lines": 0})
            s["ch"].add(cid)
            if not s["desc"] and e.get("desc"):
                s["desc"] = e["desc"]
            try:
                s["lines"] += int("".join(c for c in str(e.get("lines", "")) if c.isdigit()))
            except (ValueError, TypeError):
                pass
        for p in ch.get("paragraphs", []) or []:
            for sp in p.get("speakers", []) or []:
                if not sp:
                    continue
                s = stats.setdefault(sp, {"ch": set(), "desc": "", "lines": 0})
                s["ch"].add(cid)
    if not stats:
        return {}
    n = len(stats)
    # 四档口径只有一处：role_discover.levels_for / level_by_rank。这里不另写
    # 阈值，否则同一个人在「有前缀改稿」和「纯文本原稿」两条路上会判出不同层级。
    # 排序也在那边做（台词占比 + 2×章数占比），这里只把数据喂进去。
    import role_discover as RD
    levels = {}
    rest = []
    for name, s in stats.items():
        lvl = _derive_level_from_desc(s["desc"])
        if lvl:
            levels[name] = lvl      # 描述里写明「主角/龙套/系统」的，人工口径优先
        else:
            rest.append((name, s["lines"], len(s["ch"])))
    levels.update(RD.levels_for(rest, len(chapters)))
    return levels


def _apply_levels(chapters, levels):
    """把派生/外部层级回填进各章 cast（level + is_extra）。"""
    for ch in chapters:
        for e in ch.get("cast", []) or []:
            lvl = levels.get(e.get("name"))
            if lvl:
                e["level"] = lvl
                e["is_extra"] = (lvl == "龙套")


def _drop_toc_duplicates(chapters):
    r"""删除「目录」造成的重复空章（2026-11-15 修 F2）。

    许多 docx/txt 在正文前有一段目录，形如连续的「第001章 生死」「第002章 …」。
    这些行同样以「第X章」开头，会被 `_is_heading` 当成章标题 → 造出一批**没有
    段落**的空章，而正文真正的那一章排在后面。后果：`judge --chapters 1-20`
    选到的是目录条目（0 段落 → 0 场景 / 0 事件），判断层对整本书「失明」——
    实测《守夜人之梦界入侵》923 章里 461 章是目录空章，前 20 章全空。

    规则：某章无段落、且标题（去空白/去尾点线后）与后面某个**有段落**的章标题
    相同 → 判为目录条目丢弃。没有目录的书（每章都有正文）逐字不变；整本全空
    时不动（避免把空稿误删成 0 章，令下游以为没有章节）。
    """
    def _norm(t):
        s = re.sub(r"\s+", "", t or "")
        s = re.sub(r"[.．·…\u2026]+$", "", s)   # 目录常见尾部点线
        return s
    content = {_norm(c.get("title")) for c in chapters if c.get("paragraphs")}
    if not content:
        return chapters
    return [c for c in chapters
            if c.get("paragraphs") or _norm(c.get("title")) not in content]


def _load_text_script(path, role_md_path=None, lines_override=None):
    """纯文本 / Markdown（以及 .doc 提取出的文本行）→ 与 docx 分支同构的结构。

    用户上传的多半是 txt：没有样式、没有角色表，但**每行就是一个段落**，
    行号天然等于文件行号（1 起算），正好对上 `项目.json` 的 `line_base`。
    章节按「第X章」或 Markdown 标题切；对白/叙述的拆分复用 docx 分支同一套
    正则与 `_scan_speech`，保证两种源稿的检测口径一致（否则同一本书换个格式，
    建议会变样）。
    """
    levels = _load_role_levels(role_md_path) if role_md_path else {}
    if lines_override is not None:
        raw = list(lines_override)          # .doc：doc_reader 已提取好的文本行
    else:
        with open(path, encoding="utf-8", errors="replace") as f:
            raw = f.read().splitlines()

    os_ok = os_rule_enabled(raw)       # 第一人称小说要关掉「突然出现我=OS」
    chapters, cur, in_speech, in_system, line_no = [], None, False, False, 0
    for text in raw:
        line_no += 1
        head = text.strip().lstrip("#").strip()
        if head and (CHAPTER_RE.match(head) or (text.lstrip().startswith("#") and len(head) <= 40)):
            cur = {"title": head, "line": line_no, "cast": [], "paragraphs": []}
            chapters.append(cur)
            in_speech = False
            in_system = False
            continue
        if cur is None:
            if not text.strip():
                continue
            cur = {"title": "未分章/前言", "line": 1, "cast": [], "paragraphs": []}
            chapters.append(cur)

        speakers = [m.group(1) for m in ROLE_RE.finditer(text)]
        is_os = any(m.group(3) for m in ROLE_RE.finditer(text))
        clean = ROLE_RE.sub("", text)
        stripped = clean.strip()
        # 对白/独白/面板的切分口径只有一处：classify_line_st（两条解析路径共用）
        kind, action_text, speech_text, in_speech, in_system = classify_line_st(
            stripped, is_os, in_speech, os_ok, in_system)
        cur["paragraphs"].append({
            "line": line_no, "text": text, "clean": clean,
            "speakers": speakers, "os": is_os, "kind": kind,
            "action_text": action_text, "speech_text": speech_text,
            "detectable": bool(action_text), "runs": [],
        })

    # 角色表：纯文本没有表，就按本章出场频次推（只影响「龙套音效算不算」这一条判据）
    for ch in chapters:
        cnt = {}
        for p in ch["paragraphs"]:
            for s in p["speakers"]:
                cnt[s] = cnt.get(s, 0) + 1
        ranked = sorted(cnt.items(), key=lambda kv: -kv[1])[:40]
        ch["cast"] = [{
            "name": n, "cv": "", "gender": "", "desc": "", "lines": str(c),
            "level": levels.get(n) or _infer_level(n),
            "is_extra": (levels.get(n) or _infer_level(n)) == "龙套",
        } for n, c in ranked]

    # 无外部层级表时，从正文【角色-CV】前缀按跨章频次派生（书内相对分档）
    if not levels:
        derived = derive_levels(chapters)
        if derived:
            levels = derived
            _apply_levels(chapters, levels)
    _doc = set()
    for ch in chapters:
        for e in ch.get("cast", []) or []:
            if e.get("name"):
                _doc.add(e["name"])
    _cov = (len(_doc & set(levels)) / len(_doc)) if _doc else 0.0
    level_source = ("外部层级表" if (levels and _cov >= 0.2)
                    else ("派生（正文频次）" if levels else "纯文本（无角色表）"))
    chapters = label_speech_kinds(_drop_toc_duplicates(chapters))
    return {"source": os.path.basename(path), "role_levels": len(levels),
            "level_source": level_source,
            "level_coverage": round(_cov, 3), "global_cast": [], "total": line_no,
            "chapters": chapters, "plain_text": True}


def load_script(docx_path, role_md_path=None):
    """返回 {source, total, chapters:[{title, line, cast, paragraphs:[...]}]}。

    · .docx —— 走 OOXML（本章标题＋角色表＋正文，保改稿格式）；
    · .doc  —— 老式 Word 二进制（OLE2），纯标准库 doc_reader 提取正文后走纯文本分支；
    · .txt/.md —— 走纯文本分支 `_load_text_script`，**行号就是文件行号**，
      与 `项目.json` 里 `line_base.count` 同一口径（用户文稿多为 txt）。

    paragraphs 每项：
      line        绝对行号（= 原 txt 行号）
      text        改稿原文（含【角色-性别】前缀），用于渲染，永不裁剪
      clean       去掉角色前缀后的文本（保留对白，供人工查证）
      action_text **事件检测的唯一输入**：只含叙述，已剥离对白／系统面板／OS 心声
      speech_text 被剥离的对白／面板／心声内容（保留但不参与检测）
      detectable  action_text 是否非空
      speakers    本行出现的角色名列表
      os          是否 OS 心声
      kind        narration / dialogue / mixed / speech_cont / system / inner / blank
                  speech_cont = 跨行对白延续行（无角色前缀，旧版会误判为叙述）

    用户判据（2026-11-11）：「通常对白里面的内容可以忽略，这是角色说的话，
    而不是他/她/它做的动作」→ 检测只吃 action_text，对白整段不进规则层。
    """
    if role_md_path is None:
        # 角色表按文稿就近解析（项目相关，不写死某本书）：从文稿所在目录向上找
        # 角色分配表.md；找不到则留空（_load_role_levels 返回 {}，覆盖率 0 →
        # 退化为内置启发式，见下方 coverage 判定）。
        _d = os.path.dirname(os.path.abspath(docx_path))
        role_md_path = ""
        for _ in range(4):
            _cand = os.path.join(_d, "角色分配表.md")
            if os.path.exists(_cand):
                role_md_path = _cand
                break
            _parent = os.path.dirname(_d)
            if _parent == _d:
                break
            _d = _parent
    _ext = os.path.splitext(docx_path)[1].lower()
    if _ext in (".txt", ".md"):
        return _load_text_script(docx_path, role_md_path)
    if _ext == ".doc":
        # 老式 Word 二进制（OLE2）：纯标准库提取正文后，复用与 txt 同一套
        # 章节/角色/对白解析，保证换格式不出稿口径不变；输出仍是 docx，不受影响。
        import doc_reader
        lines = doc_reader.read_doc_text(docx_path)
        return _load_text_script(docx_path, role_md_path, lines_override=lines)
    levels = _load_role_levels(role_md_path)

    z = zipfile.ZipFile(docx_path)
    body = ET.fromstring(z.read("word/document.xml")).find(W + "body")
    style_names = _load_style_names(z)

    # 外部层级表可能属于另一本书（如 A 书的《角色分配表.md》对 B 书覆盖率≈0），
    # 覆盖率过低时自动退化为内置启发式，避免所有角色都变成「未知」。
    doc_names = set()
    for tbl in body.iter(W + "tbl"):
        for r in tbl.findall(W + "tr")[1:]:
            cells = [_text(c).strip() for c in r.findall(W + "tc")]
            if len(cells) >= 6 and cells[2]:
                doc_names.add(cells[2])
    coverage = (len(doc_names & set(levels)) / len(doc_names)) if (levels and doc_names) else 0.0
    use_external = (coverage >= 0.2)
    level_source = "外部层级表" if use_external else "待派生"

    chapters, cur, line_no = [], None, 0
    in_speech = False          # 跨行对白状态，按章重置
    in_system = False          # 跨行系统块状态，按章重置
    os_ok = os_rule_enabled([_text(n) for n in body.iter(W + "p")])
    pre_tables = []            # 首个章标题之前遇到的表（画本：全书总表 + 第一章角色表）
    pending_cast = None        # 当前章已有正文后遇到的表 → 属于下一章
    global_cast = None

    for node in body:
        tag = node.tag
        if tag == W + "tbl":
            cast = _cast_from_table(node, levels)
            if cur is None:
                pre_tables.append(cast)
            elif any(p["text"].strip() for p in cur["paragraphs"]):
                pending_cast = cast          # 画本：角色表在**下一章标题之前**
            else:
                cur["cast"] = cast           # 主书：角色表在**本章标题之后**
            continue
        if tag != W + "p":
            continue
        line_no += 1
        text = _text(node)
        style = _para_style(node)
        if _is_heading(style, style_names, text):
            cur = {"title": text.strip(), "line": line_no, "cast": [], "paragraphs": []}
            if pending_cast:
                cur["cast"] = pending_cast
                pending_cast = None
            elif pre_tables:
                if len(pre_tables) > 1:
                    global_cast = pre_tables[0]      # 40 行的全书角色总表
                cur["cast"] = pre_tables[-1]
                pre_tables = []
            chapters.append(cur)
            in_speech = False
            in_system = False
            continue
        if cur is None:
            # 章标题之前的空段落（画本封面留白）：行号照常递增，但不建立「前言」伪章，
            # 否则 --chapter 1 会选错章、角色表也会挂到伪章上。
            if not text.strip():
                continue
            cur = {"title": "未分章/前言", "line": 1, "cast": [], "paragraphs": []}
            chapters.append(cur)
        speakers = [m.group(1) for m in ROLE_RE.finditer(text)]
        is_os = any(m.group(3) for m in ROLE_RE.finditer(text))
        clean = ROLE_RE.sub("", text)
        stripped = clean.strip()
        # 对白/独白/面板的切分口径只有一处：classify_line_st（两条解析路径共用）
        kind, action_text, speech_text, in_speech, in_system = classify_line_st(
            stripped, is_os, in_speech, os_ok, in_system)
        cur["paragraphs"].append({
            "line": line_no, "text": text, "clean": clean,
            "speakers": speakers, "os": is_os, "kind": kind,
            "action_text": action_text, "speech_text": speech_text,
            "detectable": bool(action_text), "runs": _runs(node),
        })
    # 无高覆盖的外部层级表（无 md 或疑似别书）→ 从嵌入角色表 + 正文前缀派生层级，
    # 让换书无需手工建表也能拿到「龙套声归音效 / 主配声归演员」的判定。
    if not use_external:
        derived = derive_levels(chapters)
        if derived:
            ext_matched = {k: v for k, v in levels.items() if k in doc_names}
            derived.update(ext_matched)          # 外部已匹配到本书的项仍优先
            levels = derived
            level_source = "派生（嵌入表+正文频次）" + (" + 外部已匹配" if ext_matched else "")
            _apply_levels(chapters, levels)
            _doc = set()
            for ch in chapters:
                for e in ch.get("cast", []) or []:
                    if e.get("name"):
                        _doc.add(e["name"])
            coverage = (len(_doc & set(levels)) / len(_doc)) if _doc else 0.0
        else:
            level_source = "内置启发式"
            levels = {}
    chapters = label_speech_kinds(_drop_toc_duplicates(chapters))
    return {"source": os.path.basename(docx_path),
            "role_levels": len(levels), "level_source": level_source,
            "level_coverage": round(coverage, 3), "global_cast": global_cast or [],
            "total": line_no, "chapters": chapters}


def selftest():
    """钉住四条分类口径：系统面板 / 单引号 OS / 漏开引号对白 / 无引号 OS。

    这几条直接决定「哪一行算人说的话」，出错会连累事件检测与角色归属，
    所以每条都要有正例和反例。
    """
    C = classify_line
    # ① 系统面板
    assert C("【姓名：德亚】")[0] == "system"
    # ①b 跨行系统（§42）：开括号未闭合 → 块内整段（含无【】的行）都算系统，】收尾。
    CS = classify_line_st
    k, a, s, ins, sys1 = CS("【你为了学习亚伯.杜瓦尔的技术，历经千辛万苦终于找到了他。")
    assert k == "system" and sys1 is True, (k, a, s, sys1)
    k, a, s, ins, sys2 = CS("亚伯.杜瓦尔要你为他展现属于你的诚意，你欣然接受。",
                            in_system=sys1)
    assert k == "system" and sys2 is True, (k, a, s, sys2)
    k, a, s, ins, sys3 = CS("直到你们中超过一半的人死亡，才会终止它的杀戮，你必须待在房间中】",
                            in_system=sys2)
    assert k == "system" and sys3 is False, (k, a, s, sys3)
    # 反例：普通叙述行不该开系统块；单行完整【】不延续
    assert CS("他推开门，走了进去。")[4] is False
    assert CS("【任务：完成考验】")[4] is False
    # 反例：有落款人的跨行书信不算系统（「德亚亲启：…你的老师——伊尔文】」）
    k, a, s, ins, sys4 = CS("【德亚亲启：")
    assert k != "system" and sys4 is False, (k, a, s, sys4)
    # ② 单引号整行 = 内心独白
    assert C("‘我为什么要来这里。’")[0] == "inner"
    # ② 反例：短专名引用不是 OS（首尾不成对）
    assert C("‘回档’这样强大的能力，也有许多限制。")[0] == "narration"
    assert C("‘砰！’")[0] == "narration"
    # ③ 漏开引号的对白：有右引号无左引号、且不在对白中
    k, a, s, ins = C("记住，你是要成为巫妖王的男人！”")
    assert k == "dialogue" and not a and "巫妖王" in s and ins is False, (k, a, s)
    # ③ 反例：正在对白中时，中间段是对白延续，不是新的对白起始
    k2, a2, s2, _ = C("还有别的办法，你想想看。", in_speech=True)
    assert k2 == "speech_cont" and not a2, (k2, a2)
    # ④ 无引号内心独白：行首「我」+ 无引号 + 无第二人称 + 无引述动词
    assert C("我不能辜负老师的期望，一定要成为一位魔道巨擘！")[0] == "inner"
    assert C("我这是被调戏了？")[0] == "inner"
    # ④ 反例：对白中间段即使以「我」开头也不能判 OS
    assert C("我可不想因为一时的欢愉，而让自己的寿命终结于此。",
             in_speech=True)[0] == "speech_cont"
    # ④ 反例：有「您」是在跟人说话，不是想
    assert C("您知道的，我过去混迹在一些灰色边缘地带。")[0] != "inner"
    # ④ 反例：「我」不在句首（叙述里的「他看着我」）
    assert C("他看着我，什么也没说。")[0] == "narration"
    # ④ 开关：第一人称小说整本关闭该规则
    assert os_rule_enabled(["我走进房间，看着窗外的雨。"] * 300) is False
    assert os_rule_enabled(["　　他推门进来，看了一眼。"] * 300) is True
    # ⑥ 跨段对白的标准写法（用户 12-15）：每段头补左引号、只在最后一段段末
    #    补右引号。同一对引号跨三段，不能把后两段当成新的开口；只保留文字，
    #    不保留那个排版补的左引号。
    k, a, s, i1 = C("“第一段话，")
    assert k == "dialogue" and i1 is True, (k, a, s, i1)
    k, a, s, i2 = C("“第二段接着说，", in_speech=i1)
    assert k == "speech_cont" and s and "“" not in s, (k, a, s, i2)
    k, a, s, i3 = C("“第三段收尾。”", in_speech=i2)
    assert k == "speech_cont" and i3 is False, (k, a, s, i3)
    # 反例：句中嵌套的引号不是排版补的，必须原样保留
    k, a, s, _ = C("“他说，“走吧。””")
    assert s.count("“") == 2 and "走吧" in s, (k, s)
    # 反例：本书的写法（中间段没有左引号）结果不变
    k, a, s, _ = C("第二段接着说，", in_speech=True)
    assert k == "speech_cont" and s == "第二段接着说，", (k, s)
    # ⑤ 引号里是不是「人在说话」（用户 12-02 口径）：拟声词不算对白，
    #    但笑声、惊叫、沉默仍是角色发声，两者只差一个字，必须分开钉住。
    assert classify_speech("轰————") == "onomat"
    assert classify_speech("咔嚓——") == "onomat"
    assert classify_speech("哗啦————") == "onomat"          # 物体/动作声
    assert classify_speech("刺啦————") == "onomat"
    assert classify_speech("昂昂昂昂————————") == "onomat"   # 本书 27 处全是龙吟
    assert classify_speech("噗嗤！") == "onomat"
    assert classify_speech("嗖————") == "onomat"
    assert classify_speech("哈哈哈！") == "voice"
    assert classify_speech("啊啊啊啊啊——————") == "voice"   # 惊叫算对白
    assert classify_speech("呜呜呜！！") == "voice"          # 12-19 用户口径：哭泣/惨叫算对白
    assert classify_speech("呜呜————") == "onomat"          # 号角声（全书真值均为空）
    assert classify_speech("嗷！！") == "voice"
    assert classify_speech("嘶嘶嘶————") == "voice"
    assert classify_speech("嗯。") == "voice"
    assert classify_speech("……") == "voice"                # 沉默是角色的反应
    assert classify_speech("我命令——") == "normal"          # 台词被截断，不是拟声
    assert classify_speech("德亚大人！") == "normal"
    assert classify_speech("退婚？") == "normal"
    # 长句里出现拟声字不算拟声：正常台词常带「轰」「啊」
    assert classify_speech("这一击轰在了他的护盾上，溅起一片火星。") == "normal"
    print("parse_script_docx selftest: 通过（系统面板/单引号OS/漏引号对白/无引号OS/拟声分流）")


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="解析已分配角色的完整改稿")
    ap.add_argument("--docx", default="", help="待解析文稿（.docx/.doc/.txt/.md）；必须显式指定，不写死某本书")
    ap.add_argument("--selftest", action="store_true", help="只跑分类口径自检")
    ap.add_argument("--roles", default=None, help="角色分配表 .md；缺省时按文稿位置就近解析")
    ap.add_argument("--chapter", type=int, default=1)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--stats", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        selftest()
        return
    if not a.docx:
        ap.error("需要 --docx（或 --selftest）")

    data = load_script(a.docx, a.roles)
    print(f"源文件 {data['source']} | 段落 {data['total']} | 章节 {len(data['chapters'])} "
          f"| 角色层级表 {data['role_levels']} 人")
    out_chs = data["chapters"] if a.all else [data["chapters"][a.chapter - 1]]
    if a.stats:
        for ch in (out_chs[:3] if a.all else out_chs):
            kinds = {}
            speakers = {}
            for p in ch["paragraphs"]:
                kinds[p["kind"]] = kinds.get(p["kind"], 0) + 1
                for s in p["speakers"]:
                    speakers[s] = speakers.get(s, 0) + 1
            print(f"\n[{ch['title']}] L{ch['line']} 段落 {len(ch['paragraphs'])}")
            print("  段落类型:", kinds)
            print("  事件检测输入: 可检测行 %d / 忽略行 %d（对白·延续·面板·心声）" % (
                sum(1 for p in ch["paragraphs"] if p["detectable"]),
                sum(1 for p in ch["paragraphs"] if not p["detectable"])))
            print("  本章角色表:")
            for c in ch["cast"]:
                print(f"    {c['name']:<10} {c['level']:<6} 台词 {c['lines']:<4} "
                      f"{'龙套→人声算音效' if c['is_extra'] else '主配/系统→人声交演员'}")
            print("  角色前缀出现:", speakers)
        if not a.all:
            ch = out_chs[0]
            print("\n  含动作叙述行样例（只看 action_text，对白已剥离）:")
            n = 0
            for p in ch["paragraphs"]:
                if p["detectable"] and re.search(
                        r"迈开步伐|挣扎|转身|抓住|拖在地上|坐|点燃|喷涌|沸腾|燃烧|塞入|推开",
                        p["action_text"]):
                    print(f"    L{p['line']}: {p['action_text'].strip()[:60]}")
                    n += 1
                    if n >= 12:
                        break
    if a.out:
        payload = data if a.all else {"source": data["source"],
                                      "chapter": out_chs[0]}
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        print(f"\n已写出 {a.out} ({os.path.getsize(a.out) / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
