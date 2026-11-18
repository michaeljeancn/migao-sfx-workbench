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
SYSTEM_ONLY_RE = re.compile(r"(?:【[^】]*】)+")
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


def _scan_speech(s, inside=False):
    """按中文双引号逐字符切分「叙述 / 对白」，支持跨行延续。

    inside 为上一行结束时是否仍在对白中；返回 (叙述, 对白, 结束时是否仍在对白中)。
    叙述片段用于事件检测，对白片段一律不参与（用户判据：对白是角色说的话，不是做的动作）。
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
        else:
            (buf_s if inside else buf_n).append(ch)
    if buf_n:
        narr.append("".join(buf_n))
    if buf_s:
        speech.append("".join(buf_s))
    return "".join(narr), "".join(speech), inside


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
    # 按「出现章数」降序（章数相同按累计台词数）排名，书内相对分档
    ranked = sorted(stats.items(), key=lambda kv: (len(kv[1]["ch"]), kv[1]["lines"]), reverse=True)
    levels = {}
    for i, (name, s) in enumerate(ranked):
        lvl = _derive_level_from_desc(s["desc"])
        if lvl:
            levels[name] = lvl
            continue
        ch_count = len(s["ch"])
        if ch_count == 1:
            levels[name] = "龙套"
        elif i < max(1, round(n * 0.05)):
            levels[name] = "主角"
        elif i < max(2, round(n * 0.20)):
            levels[name] = "主要配角"
        else:
            levels[name] = "次要配角"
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

    chapters, cur, in_speech, line_no = [], None, False, 0
    for text in raw:
        line_no += 1
        head = text.strip().lstrip("#").strip()
        if head and (CHAPTER_RE.match(head) or (text.lstrip().startswith("#") and len(head) <= 40)):
            cur = {"title": head, "line": line_no, "cast": [], "paragraphs": []}
            chapters.append(cur)
            in_speech = False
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
        if not stripped:
            kind, action_text, speech_text = "blank", "", ""
        elif SYSTEM_ONLY_RE.fullmatch(stripped):
            kind, action_text, speech_text = "system", "", stripped
        elif is_os and "“" not in stripped and "”" not in stripped:
            kind, action_text, speech_text = "inner", "", stripped
        else:
            was_cont = in_speech
            narr, speech, in_speech = _scan_speech(stripped, in_speech)
            action_text = narr.strip(" 　“”")
            speech_text = speech.strip()
            if was_cont and not action_text:
                kind = "speech_cont"
            elif not action_text:
                kind = "dialogue"
            elif speech_text:
                kind = "mixed"
            else:
                kind = "narration"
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
    chapters = _drop_toc_duplicates(chapters)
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
        if not stripped:
            kind, action_text, speech_text = "blank", "", ""
        elif SYSTEM_ONLY_RE.fullmatch(stripped):
            # 系统面板【姓名：…】= 系统台词，不是角色动作
            kind, action_text, speech_text = "system", "", stripped
        elif is_os and "“" not in stripped and "”" not in stripped:
            # OS 心声／内心独白：想的内容，不是做的动作
            kind, action_text, speech_text = "inner", "", stripped
        else:
            was_cont = in_speech
            narr, speech, in_speech = _scan_speech(stripped, in_speech)
            # 叙述部分保持原貌：不删【技能名】/‘引用’，那些由后续语境过滤处理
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
    chapters = _drop_toc_duplicates(chapters)
    return {"source": os.path.basename(docx_path),
            "role_levels": len(levels), "level_source": level_source,
            "level_coverage": round(coverage, 3), "global_cast": global_cast or [],
            "total": line_no, "chapters": chapters}


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="解析已分配角色的完整改稿")
    ap.add_argument("--docx", required=True, help="待解析文稿（.docx/.doc/.txt/.md）；必须显式指定，不写死某本书")
    ap.add_argument("--roles", default=None, help="角色分配表 .md；缺省时按文稿位置就近解析")
    ap.add_argument("--chapter", type=int, default=1)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--stats", action="store_true")
    a = ap.parse_args()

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
