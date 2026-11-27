#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
音效辨识与音乐建议工具 · Phase 2 可行性原型（Python）
==================================================
目标：本地核心流水线（规则做确定性判断，模型只做规则做不到的音乐维度）：
    ingest(抽文本+行号) -> segment(章节/段落) -> analyze(规则预筛 + 可选LLM)
    -> match(标签 -> 免版权站搜索链接 + 自定义站点解析) -> render(Markdown)

本原型不依赖任何第三方库（仅标准库），可在无网络的本机直接运行。
桌面外壳走 Zig / Native SDK，本文件逻辑保持不变（本地模型默认、零 API 费用）。

用法：
    python sfx_tool.py 输入文件.txt [--out 输出.md] [--limit-lines N] [--mode rule|local|userkey|builtin]
    python sfx_tool.py 某书.txt --out 建议文档_样章.md --limit-lines 8000
"""

import argparse
import json
import os
import datafiles
import re
import sys
import urllib.parse
import urllib.request
import zipfile
from collections import Counter
from html.parser import HTMLParser
import local_analyze
import sound_source

# ----------------------------------------------------------------------------
# 0. 配置：搜索站点（按国内可访问性分组）
# ----------------------------------------------------------------------------
# A 组：国内可直接访问、确实免费可商用（默认启用）
SITES_A_SFX = [
    {"name": "Pixabay音效", "license": "CC0", "url": "https://pixabay.com/sound-effects/search/{q}/"},
    {"name": "OpenGameArt", "license": "CC0/CC-BY/PD", "url": "https://opengameart.org/?q={q}"},
    {"name": "ZapSplat", "license": "免费档可商用(需注册)", "url": "https://www.zapsplat.com/sound-effect/?s={q}"},
]
SITES_A_BGM = [
    {"name": "Incompetech", "license": "CC-BY(需署名)", "url": "https://incompetech.com/music/royalty-free/?keywords={q}"},
    {"name": "Pixabay音乐", "license": "CC0", "url": "https://pixabay.com/music/search/{q}/"},
    {"name": "ZapSplat音乐", "license": "免费档可商用(需注册)", "url": "https://www.zapsplat.com/music/"},
]
# B 组：海外站点，国内通常需特殊网络（默认关闭，可手动启用或设为自定义）
SITES_B = [
    {"name": "FreeSound", "license": "CC0/CC-BY", "url": "https://freesound.org/search/?q={q}", "group": "B"},
    {"name": "ccMixter", "license": "CC-BY", "url": "http://ccmixter.org/search?query={q}", "group": "B"},
    {"name": "Mixkit", "license": "免商用免署名", "url": "https://mixkit.co/free-sound-effects/", "group": "B"},
    {"name": "YouTube音频库", "license": "免费可商用", "url": "https://studio.youtube.com/", "group": "B"},
]

# ----------------------------------------------------------------------------
# 1. 规则预筛：强信号关键词 -> 标签（零算力，给本地模型减负）
#    【单一规则源】规则表统一放在 local_analyze._RULE_ACTION / _RULE_ENV，
#    避免两份表不一致（曾出现本文件留裸"城"、local_analyze 已改复合词的偏差）。
#    裸单字（洞/塔/马/钟/城/笑/门）一律改用复合词白名单，防止同字误触：
#      "空洞"≠洞穴、"九环高塔"≠塔、"城主"≠城。
#    【地点以位置信息为准】泛指建筑物裸词（塔/城/楼/大厦…）不再触发地点标签，
#    改由 local_analyze._RULE_PLACE 的方位/地理后缀词命中（塔顶/城内/街头…）。
#    Tier2 专有名词/头衔排除表 + 本书地点专名表再由参数兜底。
# ----------------------------------------------------------------------------
def rule_tag_line(text, exclusions=None, place_terms=None):
    """返回 (action[], env[]) 来自规则预筛；exclusions 为 Tier2 排除表，
    place_terms 为本书真实地点专名补充表。"""
    return local_analyze._rule_tag(text, exclusions=exclusions, place_terms=place_terms)


# ----------------------------------------------------------------------------
# 2. ingest：按扩展名抽取纯文本 + 行号
# ----------------------------------------------------------------------------
def read_text_lines(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".txt", ".md", ".markdown"):
        raw = None
        for enc in ("utf-8", "gbk", "gb18030"):
            try:
                with open(path, "r", encoding=enc) as f:
                    raw = f.read()
                break
            except (UnicodeDecodeError, LookupError):
                continue
        if raw is None:
            raise RuntimeError("无法解码文本文件（尝试 utf-8/gbk/gb18030 均失败）")
        if ext in (".md", ".markdown"):
            raw = strip_markdown(raw)
        return raw.splitlines(), None
    elif ext == ".docx":
        return docx_lines(path)
    elif ext == ".odt":
        return odt_lines(path)
    else:
        raise RuntimeError(f"不支持的扩展名：{ext}（仅支持 txt/md/docx/odt）")


def strip_markdown(text):
    # 轻量去标记：保留换行与标题文字，去掉 # * ` > 等符号
    out = []
    for line in text.splitlines():
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = re.sub(r"[*`>_~]", "", line)
        out.append(line)
    return "\n".join(out)


def _docx_style_names(z):
    """styleId -> 样式名小写（与 parse_script_docx 同口径）。"""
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

def _docx_is_heading(style, style_names, text):
    s = (style_names.get(style) or style or "").lower()
    return (s.startswith("heading") or s.startswith("标题")
            or bool(CHAPTER_RE.match(text.strip())))

def docx_lines(path):
    """按「正文段落」取行，**表格内段落不计数**。返回 (lines, headings)：

    lines 为每段纯文本（与 parse_script_docx.load_script 行号体系一致）；
    headings 为「章节标题」所在行的 1 起算行号集合——由段落样式判定，
    兼容「第X章」文本缺失、仅靠标题样式分章的书（如《极恶狂徒》整本书
    用 heading 3 样式分章、标题文字不含"第X章"，旧实现会把它压成 1 章）。
    """
    import xml.etree.ElementTree as ET
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(path) as z:
        try:
            body = ET.fromstring(z.read("word/document.xml")).find(W + "body")
        except KeyError:
            return [], set()
        snames = _docx_style_names(z)
    lines, headings = [], set()
    if body is None:
        return lines, headings
    for node in body:
        if node.tag == W + "tbl":       # 角色表/设定表：不进行号
            continue
        if node.tag != W + "p":
            continue
        text = "".join(t.text or "" for t in node.iter(W + "t"))
        pPr = node.find(W + "pPr")
        style = ""
        if pPr is not None and pPr.find(W + "pStyle") is not None:
            style = pPr.find(W + "pStyle").get(W + "val") or ""
        if _docx_is_heading(style, snames, text):
            headings.add(len(lines) + 1)
        lines.append(text)
    return lines, headings


def odt_lines(path):
    with zipfile.ZipFile(path) as z:
        xml = z.read("content.xml").decode("utf-8", "ignore")
    paras = re.findall(r"<text:p[ >].*?</text:p>", xml, re.S)
    lines = []
    for p in paras:
        line = re.sub(r"<[^>]+>", "", p)
        lines.append(line)
    return lines, set()


# ----------------------------------------------------------------------------
# 3. segment：章节切分（保留全局行号）
# ----------------------------------------------------------------------------
CHAPTER_RE = re.compile(r"^\s*(?:#+\s*)?第\s*[一二三四五六七八九十百零0-9]+\s*[章卷节回部篇]")


def segment(lines, limit_lines=None, exclusions=None, place_terms=None, headings=None):
    chapters = []  # list of {title, cues:[]}
    cur_title = "未分章/前言"
    if limit_lines:
        lines = lines[:limit_lines]
        headings = {i for i in (headings or set()) if i <= limit_lines}
    for idx, line in enumerate(lines, start=1):
        if CHAPTER_RE.match(line) or (headings and idx in headings):
            cur_title = line.strip().lstrip("#").strip() or cur_title
            continue
        if not line.strip():
            continue
        actions, envs = rule_tag_line(line, exclusions, place_terms)
        # 仅在确有强信号时生成 cue（规则预筛零算力）
        if actions or envs:
            cue = {
                "line": idx,
                "text": line.strip(),
                "action": actions,
                "env": envs,
                "role": "",
                "role_word": "",
                "bgm_type": "",
                "bgm_genre": "",
                "confidence": 0.95,
                "src": "rule",
            }
            # 归入当前章节
            if chapters and chapters[-1]["title"] == cur_title and chapters[-1].get("_open"):
                chapters[-1]["cues"].append(cue)
            else:
                chapters.append({"title": cur_title, "cues": [cue], "_open": True})
    return chapters


def chapters_from_cues(cues, lines, headings=None):
    """把 analyze_local 产出的 cue 列表按行号归入对应章节。"""
    title_at = {}
    cur = "未分章/前言"
    for i, line in enumerate(lines, start=1):
        if CHAPTER_RE.match(line) or (headings and i in headings):
            cur = line.strip().lstrip("#").strip() or cur
        title_at[i] = cur
    chapters = []
    for cue in sorted(cues, key=lambda c: c["line"]):
        t = title_at.get(cue["line"], "未分章/前言")
        # 带上原文：名词不发声的判据要按句子看（sound_source），表格也才能写具体声
        if cue.get("text") is None:
            i = cue["line"] - 1
            cue["text"] = (lines[i] if 0 <= i < len(lines) else "").strip()
        if chapters and chapters[-1]["title"] == t:
            chapters[-1]["cues"].append(cue)
        else:
            chapters.append({"title": t, "cues": [cue]})
    return chapters


# ----------------------------------------------------------------------------
# 4. analyze：三模式 Provider（原型默认 rule；local/userkey/builtin 预留并优雅降级）
# ----------------------------------------------------------------------------
def analyze_rule(chapters):
    # 规则已内置在 segment 中；此处为占位，保持接口一致
    return chapters


def call_llm(endpoint, api_key, prompt, timeout=60):
    """调用本地/自带Key的LLM（OpenAI 兼容 / Ollama 风格）。失败返回 None（降级到规则）。"""
    try:
        body = json.dumps({
            "model": os.environ.get("SFX_MODEL", "local-model"),
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
            "response_format": {"type": "json_object"} if "openai" in endpoint else None,
        }).encode("utf-8")
        req = urllib.request.Request(endpoint, data=body, headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}" if api_key else "",
        })
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data
    except Exception as e:
        sys.stderr.write(f"[warn] LLM 调用失败，降级到规则预筛：{e}\n")
        return None


# ----------------------------------------------------------------------------
# 5. match：标签 -> 搜索链接（含自定义站点解析）
# ----------------------------------------------------------------------------
def make_search_url(template, query):
    q = urllib.parse.quote(query)
    return template.replace("{q}", q)


def build_links(cue):
    links = []
    # SFX：用动作或环境标签检索
    sfx_query = (cue["action"][0] if cue["action"] else (cue["env"][0] if cue["env"] else ""))
    if sfx_query:
        for s in SITES_A_SFX:
            links.append((s["name"], make_search_url(s["url"], sfx_query), s["license"]))
    # BGM：用 类型+风格 组合检索（回退作用域描述词）
    q = ""
    if cue.get("bgm_type") and cue.get("bgm_genre"):
        q = f"{cue['bgm_type']} {cue['bgm_genre']}"
    elif cue.get("bgm_type"):
        q = cue["bgm_type"]
    elif cue.get("bgm_genre"):
        q = cue["bgm_genre"]
    elif cue.get("role_word"):
        q = cue["role_word"]
    if q:
        for s in SITES_A_BGM:
            links.append((s["name"], make_search_url(s["url"], q), s["license"]))
    return links


# 自定义站点：可选配置文件 custom_sites.json
def load_custom_sites(path="custom_sites.json"):
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


class LinkExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for k, v in attrs:
                if k == "href" and v:
                    self.links.append(v)


# 抓取预算：整本书动辄几千条建议，一条一次 HTTP 就是几千次请求。
# 曾因此在全书渲染阶段卡住十几分钟（每条都挂在 TLS 连接上），用户看到的是「进度不动」。
# 规则：同 query 只抓一次、整轮最多 FETCH_BUDGET 次、单站点连续失败 2 次就不再试、超时 6 秒。
FETCH_BUDGET = 30
_FETCH_CACHE = {}
_FETCH_FAILS = {}
_OFFLINE = False


def fetch_custom_results(site, query, timeout=6, offline=None):
    """对自定义站点：抓取搜索页并尝试抽取资源链接（best-effort）。
    返回 (search_page_url, extracted_links_or_None)。JS 渲染站点降级为搜索页链接。"""
    global FETCH_BUDGET
    url = make_search_url(site["url"], query)
    if (offline if offline is not None else _OFFLINE) or site.get("needs_js"):
        return url, None
    name = site.get("name") or site["url"]
    if _FETCH_FAILS.get(name, 0) >= 2:
        return url, None
    key = (name, query)
    if key in _FETCH_CACHE:
        return _FETCH_CACHE[key]
    if FETCH_BUDGET <= 0:
        return url, None
    FETCH_BUDGET -= 1
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            html = r.read().decode("utf-8", "ignore")
        if site.get("extract"):
            ex = site["extract"]
            if ex.get("type") == "regex":
                found = re.findall(ex["pattern"], html)
                out = (url, found[:10])
            else:
                # 默认：抽取 <a href>
                p = LinkExtractor()
                p.feed(html)
                out = (url, p.links[:10])
        else:
            out = (url, None)
    except Exception:
        _FETCH_FAILS[name] = _FETCH_FAILS.get(name, 0) + 1
        out = (url, None)
    _FETCH_CACHE[key] = out
    return out


def custom_links_for_cue(cue, custom_sites, offline=None):
    out = []
    query = cue_query(cue)
    if not query:
        return out
    for site in custom_sites:
        url, extracted = fetch_custom_results(site, query, offline=offline)
        if extracted:
            # 取前 3 条作为候选资源链接
            for i, link in enumerate(extracted[:3], 1):
                abs_link = link if link.startswith("http") else urllib.parse.urljoin(url, link)
                out.append((f"{site['name']}#{i}", abs_link, "自定义(请自核许可)"))
        else:
            out.append((site["name"], url, "搜索页(手动)"))
    return out


# ----------------------------------------------------------------------------
# 6. render：Markdown 文档
# ----------------------------------------------------------------------------
# ----------------------------------------------------------------------------
# 5.5 BGM 段落化：把逐行 作用域(role/role_word)/type/genre 聚合成「配乐段落」
#     （一段一乐，切换处才换）。第三维不再是笼统「情绪」，而是
#     环境(有源可听) / 氛围(场景总体感觉) / 情绪(角色内心) 三种角色。
# ----------------------------------------------------------------------------
def _seg_vote(votes):
    """多数投票；空则返回 ''。"""
    if not votes:
        return ""
    return Counter(votes).most_common(1)[0][0]


def _finalize_seg(seg):
    seg["type"] = _seg_vote(seg["type_votes"])
    seg["genre"] = _seg_vote(seg["genre_votes"])
    seg["role"] = _seg_vote(seg["role_votes"])
    seg["role_word"] = _seg_vote(seg["role_word_votes"])
    # role 与 role_word 保持自洽：描述词所属桶反推角色（模型漏标 role 时兜底）
    if seg["role_word"] and not seg["role"]:
        if seg["role_word"] in local_analyze.ROLE_ENV_WORDS:
            seg["role"] = "环境"
        elif seg["role_word"] in local_analyze.ROLE_ATMO_WORDS:
            seg["role"] = "氛围"
        elif seg["role_word"] in local_analyze.ROLE_EMO_WORDS:
            seg["role"] = "情绪"
    # 作用域变化【只标注、不切段】：统计段内角色切换次数，供转场栏显示
    seq = [(r, w) for (_, r, w) in seg.get("role_seq", []) if r or w]
    seg["role_changes"] = sum(
        1 for i in range(1, len(seq))
        if seq[i][0] and seq[i - 1][0] and seq[i][0] != seq[i - 1][0])
    seg["envs"] = sorted(seg["envs"])
    return seg


def _identity_conflict(a_type, a_genre, b_type, b_genre):
    """音乐身份冲突：两边都定义且不同才算换乐；任一缺失视为兼容（沿用当前段）。"""
    return bool((a_type and b_type and a_type != b_type) or
                (a_genre and b_genre and a_genre != b_genre))


def _role_conflict(a, b):
    """作用域冲突只认「环境」这一条硬边界。

    环境乐是「有源可听」（现场演奏/播放/吟唱），它有明确的起止，和 氛围/情绪
    不是同一首曲子能兼顾的东西；氛围 ↔ 情绪只是味道变化，仍按旧规则只标注不切段。
    """
    return bool(a and b and (a == "环境") != (b == "环境"))


def _smooth_music_identity(cues, k=2):
    """去毛刺：孤立一行的类型/风格突变（前后 k 行一致、只有这一行不同）不换乐。
    窄任务模式下 type/genre 由描述词查表推导，描述词逐行抖动会造成大量假切段；
    配乐是「面」，单行的口味抖动应该被段内多数吸收，而不是换一首。"""
    out = [dict(c) for c in cues]
    def key(c):
        return (c.get("bgm_type") or "", c.get("bgm_genre") or "")
    n = len(out)
    for i in range(n):
        # 正文写明了编制的行是硬事实（锁在 type_locked 上），既不参与去毛刺，
        # 也不作为「多数声音」去抹平邻行：单行「乐队吹奏」不是口味抖动。
        if out[i].get("type_locked"):
            continue
        cur = key(out[i])
        if cur == ("", ""):
            continue
        prev = [key(out[j]) for j in range(max(0, i - k), i)
                if key(out[j]) != ("", "") and not out[j].get("type_locked")]
        nxt = [key(out[j]) for j in range(i + 1, min(n, i + k + 1))
               if key(out[j]) != ("", "") and not out[j].get("type_locked")]
        if (prev and nxt and prev[-1] == nxt[0] and cur != prev[-1]
                and all(x == prev[-1] for x in prev) and all(x == nxt[0] for x in nxt)):
            out[i]["bgm_type"], out[i]["bgm_genre"] = prev[-1]
    return out


def _merge_short_segments(segs, min_span, gap):
    """后处理：把过短的段（单行/两行）并入相邻兼容段，消除碎片。
    配乐的实际切换成本很高，一行一乐在后期制作里不可用。"""
    if min_span <= 1 or len(segs) < 2:
        return segs
    out = []
    for seg in segs:
        span = seg["end"] - seg["start"] + 1
        if out and span < min_span:
            prev = out[-1]
            adjacent = (seg["start"] - prev["end"]) <= gap
            conflict = _identity_conflict(prev.get("type"), prev.get("genre"),
                                          seg.get("type"), seg.get("genre"))
            if adjacent and not conflict and not _role_conflict(prev.get("role"), seg.get("role")):
                merged = dict(prev)
                merged["end"] = max(prev["end"], seg["end"])
                merged["envs"] = sorted(set(prev.get("envs", [])) | set(seg.get("envs", [])))
                for k in ("role_votes", "role_word_votes", "type_votes", "genre_votes"):
                    merged[k] = list(prev.get(k, [])) + list(seg.get(k, []))
                merged["role_seq"] = list(prev.get("role_seq", [])) + list(seg.get("role_seq", []))
                merged["count"] = prev.get("count", 1) + seg.get("count", 1)
                merged["ref_note"] = prev.get("ref_note") or seg.get("ref_note")
                merged["type_locked"] = (bool(prev.get("type_locked")) or
                                         bool(seg.get("type_locked")))
                out[-1] = _finalize_seg(merged)
                continue
        out.append(seg)
    # 第二遍：仍是短段的（首段、或与前段身份冲突），尝试并入相邻后段
    final, i = [], 0
    while i < len(out):
        s = out[i]
        if i + 1 < len(out) and (s["end"] - s["start"] + 1) < min_span:
            nxt = out[i + 1]
            if ((nxt["start"] - s["end"]) <= gap and
                    not _identity_conflict(s.get("type"), s.get("genre"),
                                           nxt.get("type"), nxt.get("genre")) and
                    not _role_conflict(s.get("role"), nxt.get("role"))):
                merged = dict(nxt)
                merged["start"] = s["start"]
                merged["envs"] = sorted(set(s.get("envs", [])) | set(nxt.get("envs", [])))
                for k in ("role_votes", "role_word_votes", "type_votes", "genre_votes"):
                    merged[k] = list(s.get(k, [])) + list(nxt.get(k, []))
                merged["role_seq"] = list(s.get("role_seq", [])) + list(nxt.get("role_seq", []))
                merged["count"] = s.get("count", 1) + nxt.get("count", 1)
                merged["ref_note"] = s.get("ref_note") or nxt.get("ref_note")
                merged["type_locked"] = (bool(s.get("type_locked")) or
                                         bool(nxt.get("type_locked")))
                out[i + 1] = _finalize_seg(merged)
                i += 1
                continue
        final.append(s)
        i += 1
    return final


def _new_seg(ln, envs, r, w, t, g, lock=False):
    return {"start": ln, "end": ln, "envs": envs,
            "role_votes": [r] if r else [], "role_word_votes": [w] if w else [],
            "type_votes": [t] if t else [], "genre_votes": [g] if g else [],
            "role_seq": [(ln, r, w)], "count": 1, "type_locked": bool(lock)}


def apply_env_fact(chapters, lines):
    """把「有人在奏乐」这条硬事实钉进作用域，不交给模型自由裁量。

    模型的 narrow 任务只是给每行挑一个描述词，作用域再由描述词查表反推：
    「乐队吹奏着舒心的曲调」里「舒心/轻松」落在氛围桶，环境乐就被标成氛围/情绪，
    段内又被段首的情绪盖住（2026-11-16 用户指正：王宫花园 73 行的段，乐队那句
    播出的是「悲愤」）。情绪/氛围该由模型判（它读得懂上下文），但「有没有人
    在奏乐」是可用规则钉死的物理事实——tone_layer.scan_scene_music 已带双条件
    （声源词 + 发声行为词）且剥掉比喻，命中就直接改作用域。
    """
    import tone_layer
    n = 0
    for ch in chapters:
        for c in ch["cues"]:
            ln = c.get("line") or 0
            if not (0 < ln <= len(lines)):
                continue
            hit = tone_layer.scan_scene_music(lines[ln - 1])
            if hit and hit[1] == "环境":
                c["role"] = "环境"
                if hit[0]:
                    c["role_word"] = hit[0]
                # 正文写明了编制（乐队吹奏/竖琴/管风琴…）→ 类型由正文定，
                # 查表与口味档都不许改；只说「奏着曲调」则留空，交给口味档。
                instr = tone_layer.scan_env_instrument(lines[ln - 1])
                if instr:
                    c["bgm_type"] = instr
                    c["type_locked"] = True
                n += 1
    return n


def build_bgm_segments(chapters, gap=60, reference=None, min_span=5, max_span=150,
                       smooth=2, window=3):
    """把 cue 的 role/role_word/type/genre 聚合成「配乐段落」。

    【切段规则（v3，窗口投票）】只在【接下来一段文本整体换了新的音乐身份】时换乐：
      · 取当前行起 window 行的类型/风格多数票，与当前段主导身份比较；
        单行/两行的口味抖动会被窗口吸收，不再触发换曲（窄任务模型逐行标注更丰富，
        逐行比较会把配乐切得极碎，实测 0.6B 单行段高达 67%）。
      · 作用域(环境/氛围/情绪) 变化 → 一般只标注不切段（记入 role_changes）；
        但**环境是硬边界**：进入环境乐（有源可听）或从中离开必须切段。环境乐与
        情绪乐不可能「一段一乐」兼顾——2026-11-16 用户指正：王宫花园里「乐队
        吹奏着舒心的曲调」被段首的「悲愤」吞掉 55 行，成品播的还是悲愤音景。
      · 跨度超过 max_span 或行间隔超过 gap → 切段，避免一整章只有一段；
      · 之后把 < min_span 行的碎段并入相邻兼容段。
    window=1 时退化为逐行比较（旧行为，供对照实验）。
    返回每段含 start/end/role/role_word/envs/type/genre/count/role_changes。"""
    cues = []
    for ch in chapters:
        for c in ch["cues"]:
            if c.get("bgm_type") or c.get("bgm_genre") or c.get("role_word") or c.get("role"):
                cues.append(c)
    cues.sort(key=lambda c: c["line"])
    if not cues:
        return []
    if smooth:
        cues = _smooth_music_identity(cues, smooth)
    # 【确认换乐】只有「从当前行起连续 window 行的音乐身份完全一致」才认定为真换乐；
    # 只要窗口里出现分歧，就当成逐行口味抖动（返回空身份 -> 不触发切段）。
    # 实测 0.6B 描述词丰富，逐行在 神圣/空灵 之间跳动，多数投票平票时仍会误切；
    # 连续一致性是更贴合后期制作的判据：换一首曲子必须有持续的新场景支撑。
    win_ids = []
    if window > 1:
        for i in range(len(cues)):
            win = cues[i:i + window]
            if len(win) < window:
                win_ids.append(("", ""))
                continue
            keys = {(x.get("bgm_type") or "", x.get("bgm_genre") or "") for x in win}
            win_ids.append(next(iter(keys)) if len(keys) == 1 else ("", ""))
    # 【环境是硬边界】作用域也按同样窗口确认：连续 window 行都是环境才算真环境乐，
    # 避免模型单行误标「环境」把一段配乐切碎。
    win_roles = []
    if window > 1:
        for i in range(len(cues)):
            win = cues[i:i + window]
            rs = {x.get("role") or "" for x in win}
            win_roles.append(next(iter(rs)) if len(win) == window and len(rs) == 1 else "")
    segs, cur = [], None
    for idx, c in enumerate(cues):
        ln = c["line"]
        t = c.get("bgm_type") or ""
        g = c.get("bgm_genre") or ""
        r = c.get("role") or ""
        w = c.get("role_word") or ""
        lock = bool(c.get("type_locked"))
        envs = set(c.get("env") or [])
        if cur is None:
            cur = _new_seg(ln, envs, r, w, t, g, lock)
            continue
        adj = (ln - cur["end"]) <= gap
        too_long = (ln - cur["start"]) > max_span
        cmp_t, cmp_g = win_ids[idx] if win_ids else (t, g)
        conflict = _identity_conflict(_seg_vote(cur["type_votes"]),
                                      _seg_vote(cur["genre_votes"]), cmp_t, cmp_g)
        # 环境行单行即成立：它已被 tone_layer 双条件（声源+发声行为）钉死，
        # 不是逐行口味抖动；其余作用域仍需窗口确认，避免把配乐切碎。
        cmp_r = "环境" if r == "环境" else (win_roles[idx] if win_roles else r)
        env_boundary = _role_conflict(_seg_vote(cur["role_votes"]), cmp_r)
        if adj and not too_long and not conflict and not env_boundary:
            cur["end"] = ln
            for k, v in (("type_votes", t), ("genre_votes", g),
                         ("role_votes", r), ("role_word_votes", w)):
                if v:
                    cur[k].append(v)
            cur["role_seq"].append((ln, r, w))
            cur["envs"] |= envs
            cur["type_locked"] = bool(cur.get("type_locked")) or lock
            cur["count"] += 1
        else:
            segs.append(_finalize_seg(cur))
            cur = _new_seg(ln, envs, r, w, t, g, lock)
    if cur:
        segs.append(_finalize_seg(cur))
    segs = _merge_short_segments(segs, min_span, gap)
    # 套用「参考样音口味」：若段内主导作用域/描述词命中参考档，覆盖其 类型/风格
    if reference:
        for seg in segs:
            apply_reference_profile(seg, reference)
    return segs


def cue_sounds(cue):
    """cue 的动作标签 → 这一行真正发出的**具体声**。

    「龙」不是声音，「龙吟／长吼」才是。声源必须有发声行为（sound_source），
    没有就不出声；本身就是声音的标签（脚步声、碎裂）原样保留。
    cue 没有 text 时退回标签（老数据兼容）。
    """
    text = cue.get("text")
    out = []
    for a in cue.get("action") or []:
        if text is None:
            if a not in out:
                out.append(a)
            continue
        ss = sound_source.resolve(a, text)
        if ss is None:                  # 不是声源
            if not sound_source.blocked_out(a, text) and a not in out:
                out.append(a)
            continue
        for s in ss:
            if s not in out:
                out.append(s)
    return out


def cue_query(cue):
    """检索词：具体声优先，没有具体声才退到环境/作用域描述词。"""
    ss = cue_sounds(cue)
    if ss:
        return sound_source.search_word(ss[0])
    if cue.get("env"):
        return cue["env"][0]
    return cue.get("role_word") or ""


def build_sfx_links(cue):
    """逐行音效线索：用具体声检索音效站（点标注）。"""
    links = []
    q = cue_query(cue)
    if q:
        for s in SITES_A_SFX:
            links.append((s["name"], make_search_url(s["url"], q), s["license"]))
    return links


# ----------------------------------------------------------------------------
# 5.6 音乐搜索：类型/风格/作用域描述词 -> 英文检索词（A 组站点为英文站，中文词命中率差）
#     作用域描述词按三桶分别映射：环境=有源(diegetic)、氛围=场景感、情绪=角色内心。
# ----------------------------------------------------------------------------
BGM_TYPE_EN = {"交响乐": "orchestral", "交响金属": "symphonic metal", "钢琴": "piano",
               "弦乐": "strings", "电子": "electronic", "合唱": "choir", "管风琴": "organ",
               "民谣吉他": "folk guitar", "战鼓": "war drums", "环境音景": "ambient",
               "管乐": "wind ensemble",
               "弦乐四重奏": "string quartet", "独奏大提琴": "cello",
               # 风格选择页会用到的大类（不补这几项，检索词会退化成中文）
               "爵士": "jazz", "摇滚": "rock", "流行": "pop",
               "世界民族": "world music", "打击乐": "percussion"}
BGM_GENRE_EN = {"史诗": "epic", "黑暗": "dark", "氛围": "ambient", "神圣": "sacred",
                "诡谲": "eerie", "悲壮": "tragic", "伤感": "sad", "欢快": "upbeat",
                "紧张": "tense", "空灵": "ethereal", "工业": "industrial", "民俗": "folk",
                "古典": "classical",
                # 气质选项对应的补充（无对应英文会让检索词里混中文）
                "冷冽": "cold", "温暖": "warm"}
# 作用域角色本身（用于检索词前缀，区分「有源音乐 / 氛围铺底 / 情绪配乐」）
ROLE_EN = {"环境": "diegetic source music", "氛围": "atmospheric underscore",
           "情绪": "emotional score"}
# 三桶描述词 -> 英文，与 local_analyze.ROLE_*_WORDS 一一对应
ROLE_WORD_EN = {
    # 环境（有源可听：音源/存在方式）
    "演奏": "live instrumental performance", "播放": "on-source music playback",
    "吟唱": "chanting", "环境音源": "diegetic ambient source",
    # 氛围（场景总体感觉）
    "热闹": "lively festive", "宁静": "calm peaceful", "空旷": "spacious vast",
    "压抑": "oppressive", "庄严": "solemn majestic", "诡谲": "eerie unsettling",
    "神圣": "sacred", "温馨": "warm", "荒凉": "desolate", "空灵": "ethereal",
    "隆重": "ceremonial grand", "萧索": "bleak somber",
    # 情绪（角色内心）
    "开心": "cheerful happy", "悲伤": "sad", "紧张": "tense", "恐惧": "fear horror",
    "愤怒": "angry", "释然": "relieved", "迷茫": "lost wistful",
    "爱意": "romantic loving", "决绝": "resolute", "狂喜": "euphoric",
    "悲愤": "grief-stricken tragic",
}


def build_bgm_links(seg):
    """配乐段落：用 类型+风格 组合检索音乐站（比单风格精确得多）；
    若无类型/风格，回退「作用域描述词 + 角色」（环境/氛围/情绪），仍优于旧的单情绪词。"""
    links = []
    q = ""
    if seg.get("type") and seg.get("genre"):
        q = f"{BGM_TYPE_EN.get(seg['type'], seg['type'])} {BGM_GENRE_EN.get(seg['genre'], seg['genre'])}"
    elif seg.get("type"):
        q = BGM_TYPE_EN.get(seg["type"], seg["type"])
    elif seg.get("genre"):
        q = BGM_GENRE_EN.get(seg["genre"], seg["genre"])
    else:
        w = seg.get("role_word") or ""
        r = seg.get("role") or ""
        parts = [ROLE_WORD_EN.get(w, w)] if w else []
        if r:
            parts.append(ROLE_EN.get(r, r))
        q = " ".join(p for p in parts if p)
    if q:
        for s in SITES_A_BGM:
            links.append((s["name"], make_search_url(s["url"], q), s["license"]))
    return links


# ----------------------------------------------------------------------------
# 5.7 第一章「参考样音」口味档：把用户在第一章手动选的配乐（类型/风格）固化成规则，
#     套用到全书同情绪/同场景的段落上，使自动建议贴近用户实际审美。
# ----------------------------------------------------------------------------
def load_reference_profile(path="ch1_reference_profile.json", book=None):
    """加载参考样音口味档。若档内声明了 "book"（书名关键字），则只在输入文件名
    匹配时生效 —— 避免把 A 书第一章的行号锚定误套到 B 书（行号串味）。

    2026-11-14：仓库里的 ch1_reference_profile.json 是通用空档（公开仓库不带
    具体某本书的口味），本机实档在同目录 ch1_reference_profile.local.json。
    这里 .local 优先，缺失才落到空档 / 调用方给的路径。
    """
    cands = [path]
    if not os.path.isabs(path):
        here_p = os.path.join(os.path.dirname(os.path.abspath(__file__)), path)
        if os.path.abspath(here_p) != os.path.abspath(path):
            cands.append(here_p)
    for c in [datafiles.local_path_for(p) for p in cands] + cands:
        if os.path.exists(c):
            path = c
            break
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            bound = data.get("book")
            if book and bound and bound not in book:
                return []
            if "rules" in data:
                return data["rules"]
        return []
    except Exception:
        return []


def apply_reference_profile(seg, reference):
    """把用户样音口味套用到段上（命中即覆盖，贴近用户实际选曲）：
    - 含 line_range 的规则：段起点落在 [起,止] 内即【精确锚定】（用于第一章实测分段，
      行号为全本全局行号；第一章即 L1–L144，与用户 Reaper 标注一致）；
    - 否则按 when_role(环境/氛围/情绪) / when_role_word(描述词) / when_env(环境标签)
      语义命中覆盖 类型/风格（用于全书其它同口味段落）。多个条件同时给出时取「与」。"""
    role = seg.get("role") or ""
    role_word = seg.get("role_word") or ""
    envs = set(seg.get("envs", []))
    genre = seg.get("genre") or ""
    start = seg.get("start", 0)
    for rule in reference:
        lr = rule.get("line_range")
        if lr and len(lr) == 2:
            if lr[0] <= start <= lr[1]:
                # 正文写明编制时，类型是硬事实，口味档只改风格
                if rule.get("type") and not seg.get("type_locked"):
                    seg["type"] = rule["type"]
                if rule.get("genre"):
                    seg["genre"] = rule["genre"]
                if rule.get("role"):
                    seg["role"] = rule["role"]
                seg["ref_note"] = rule.get("note", "参考样音")
                return
            continue
        when_role = set(rule.get("when_role", []))
        when_word = set(rule.get("when_role_word", []))
        when_env = set(rule.get("when_env", []))
        when_genre = set(rule.get("when_genre", []))
        # 兼容旧档：老规则可能仍写 when_mood，按描述词匹配处理
        if not when_word and rule.get("when_mood"):
            when_word = set(rule["when_mood"])
        if when_role and role not in when_role:
            continue
        if when_word and role_word not in when_word:
            continue
        if when_env and not (when_env & envs):
            continue
        if when_genre and genre not in when_genre:
            continue
        if rule.get("type") and not seg.get("type_locked"):
            seg["type"] = rule["type"]
        if rule.get("genre"):
            seg["genre"] = rule["genre"]
        seg["ref_note"] = rule.get("note", "参考样音")
        return


def build_env_segments(chapters, gap=35):
    """把环境标签聚合成「持续音景段落」（面，有头有尾）：同一环境在文中间隔<=gap行的连续出现合并为一段。
    返回 [{"env":tag,"start":,"end":,"count":}, ...]，按起始行排序。"""
    items = []  # (env_tag, line)
    for ch in chapters:
        for c in ch["cues"]:
            for e in c.get("env", []):
                items.append((e, c["line"]))
    if not items:
        return []
    by_env = {}
    for e, ln in items:
        by_env.setdefault(e, []).append(ln)
    segs = []
    for e, lns in by_env.items():
        lns.sort()
        start, prev, cnt = lns[0], lns[0], 1
        for ln in lns[1:]:
            if ln - prev <= gap:
                prev, cnt = ln, cnt + 1
            else:
                segs.append({"env": e, "start": start, "end": prev, "count": cnt})
                start, prev, cnt = ln, ln, 1
        segs.append({"env": e, "start": start, "end": prev, "count": cnt})
    segs.sort(key=lambda s: s["start"])
    return segs


def build_env_links(seg):
    """环境铺底段落：用环境标签检索音效站（音景/铺底素材）。"""
    links = []
    q = seg["env"]
    if q:
        for s in SITES_A_SFX:
            links.append((s["name"], make_search_url(s["url"], q), s["license"]))
    return links


# 场景类环境标签：用于从一段 env 中提取「场景」描述，支撑叙事转场标注。
# 不含塔/城/楼（建筑物名称不携带音效信息）；街道走『室外』标签，不单列。
# 办公室/机房/车间/人群是带明确声源的功能空间与声学活动，纳入场景识别。
LOCATION_ENV = {"城堡", "宫殿", "教堂", "室内", "室外",
                "森林", "洞穴", "海", "河", "湖", "山", "沙漠", "战场", "市场", "酒馆",
                "悬崖", "平原", "草原", "沼泽", "冰", "火山",
                "办公室", "机房", "车间", "人群"}


def seg_scene(seg):
    """从一段的 env/作用域 提取「场景/地点」描述（地点优先，回退环境或作用域描述词）。"""
    envs = list(seg.get("envs", []))
    locs = [e for e in envs if e in LOCATION_ENV]
    if locs:
        return "·".join(locs)
    if envs:
        return "·".join(envs)
    if seg.get("role_word"):
        return seg["role_word"]
    return "—"


# 时间转场候选词：原文出现即标记为「时间跳跃」转场信号（时间转场）
TIME_JUMP_WORDS = ["第二天", "次日", "翌日", "三天后", "数日后", "几天后", "几年后", "多年以后",
                   "多年后", "光阴", "岁月", "一晃", "转瞬", "转眼", "许久之后", "许久", "醒来时",
                   "再睁眼", "不知过了多久", "时间流逝", "与此同时", "同一时刻"]


def detect_time_jumps(lines):
    """扫描全文，返回含时间跳跃词的行号集合（用于时间转场标注）。"""
    jumps = set()
    for i, line in enumerate(lines, start=1):
        for w in TIME_JUMP_WORDS:
            if w in line:
                jumps.add(i)
                break
    return jumps


# ----------------------------------------------------------------------------
# 6. render：Markdown 文档（音效逐行点标注 + BGM 按段铺）
# ----------------------------------------------------------------------------
def render_markdown(chapters, custom_sites, src_path, mode_label="规则预筛（零算力）",
                    time_jumps=None, reference=None,
                    bgm_gap=60, bgm_min_span=5, bgm_max_span=150, bgm_window=3,
                    offline=None, limit_lines=None):
    L = []
    point_n = sum(1 for c in chapters for x in c["cues"] if x["action"])
    env_n = sum(len(build_env_segments([c])) for c in chapters)
    bgm_n = sum(len(build_bgm_segments([c], gap=bgm_gap, reference=reference,
                                       min_span=bgm_min_span, max_span=bgm_max_span,
                                       window=bgm_window)) for c in chapters)
    L.append(f"# 音效与音乐建议文档（原型）")
    L.append("")
    L.append(f"- 源文件：`{os.path.basename(src_path)}`")
    L.append(f"- 分析模式：{mode_label}")
    # 写了「前 N 行」的 md 只覆盖样章，引擎据此判断能不能复用：评审要的是
    # 前几章，出稿要的是全书，两者不能互相顶替。
    L.append(f"- 覆盖范围：{('前 %d 行' % limit_lines) if limit_lines else '全书'}")
    L.append(f"- 章节数：{len(chapters)}，瞬时音效线索：{point_n}，环境铺底段：{env_n}，配乐段落：{bgm_n}")
    L.append(f"- 搜索站点：默认 A 组（国内可直接访问：Pixabay / OpenGameArt / ZapSplat / Incompetech）")
    if reference:
        L.append(f"- **已套用「第一章参考样音」口味档**：{len(reference)} 条规则，自动建议的类型/风格会向你的实际选曲靠拢")
    if custom_sites:
        L.append(f"- 自定义站点：{', '.join(s['name'] for s in custom_sites)}")
    L.append("")
    L.append("> 阅读说明（三类声音元素 + 转场，性质不同）：")
    L.append("> - **瞬时音效（点）**：某行某声，逐行标注，给音效师。")
    L.append("> - **环境铺底（面）**：风/火/海等持续音景，标注「起始行→结束行」，有头有尾。")
    L.append("> - **配乐 BGM（面）**：按「类型×风格×作用域」分段铺底，标注「起始/结束/转场」，一段一乐。"
             "作用域区分：环境(有源可听)/氛围(场景总体感觉)/情绪(角色内心)。")
    L.append("> - **转场 = 故事场景切换**，含三种（不互斥，可同时发生）："
             "①地点转场（一地→另一地）②时间转场（时间跳跃）③情绪转场（如悲→欢）。"
             "转场发生时，环境/氛围/音乐三者皆可能随之改变。")
    L.append("")
    for ch in chapters:
        cues = ch["cues"]
        if not cues:
            continue
        L.append(f"## {ch['title']}")
        L.append("")
        point_cues = [c for c in cues if cue_sounds(c)]
        if point_cues:
            L.append("### 逐行音效线索（瞬时声·点）")
            L.append("| 行号 | 声音 | 音效搜索链接 |")
            L.append("|---|---|---|")
            for cue in point_cues:
                sfx = build_sfx_links(cue)
                if custom_sites:
                    sfx += custom_links_for_cue(cue, custom_sites, offline=offline)
                link_md = " · ".join(f"[{n}]({u})" for n, u, _ in sfx) if sfx else "—"
                L.append("| {} | {} | {} |".format(cue["line"], "、".join(cue_sounds(cue)), link_md))
        env_segs = build_env_segments([ch], gap=35)
        if env_segs:
            L.append("")
            L.append("### 环境铺底段落（持续音景·面，标注起止与转场）")
            L.append("| 环境 | 起始行 | 结束行 | 持续行数 | 音效搜索 | 转场/接续 |")
            L.append("|---|---|---|---|---|---|")
            for i, seg in enumerate(env_segs, 1):
                el = build_env_links(seg)
                el_md = " · ".join(f"[{n}]({u})" for n, u, _ in el) if el else "—"
                span = seg["end"] - seg["start"] + 1
                if i < len(env_segs) and env_segs[i]["env"] != seg["env"]:
                    cont = f"L{env_segs[i]['start']} 转《{env_segs[i]['env']}》"
                elif i < len(env_segs):
                    cont = "持续铺底（同环境续段）"
                else:
                    cont = "收束（淡出）"
                L.append("| {} | L{} | L{} | {} | {} | {} |".format(
                    seg["env"], seg["start"], seg["end"], span, el_md, cont))
        bgm_segs = build_bgm_segments([ch], gap=bgm_gap, reference=reference,
                                      min_span=bgm_min_span, max_span=bgm_max_span,
                                      window=bgm_window)
        if bgm_segs:
            L.append("")
            L.append("### 配乐段落（BGM·面，标注起止与转场）")
            L.append("> 配乐按「类型 × 风格 × 作用域」三维标注：类型=编制/乐器（交响乐/钢琴/电子…），"
                     "风格=叙事属性（史诗/黑暗/氛围…），作用域=这段音乐在场景里扮演的角色——"
                     "**环境**（有源可听：现场演奏/音响播放/吟唱，不反映情绪）、"
                     "**氛围**（场景总体感觉：热闹/宁静/压抑/庄严…）、"
                     "**情绪**（替角色说内心：开心/悲伤/紧张…）；描述词给出具体味道。"
                     "搜索用「类型+风格」组合（如 *symphonic metal dark*），比单风格精确得多。"
                     "**一段一乐**：只在类型/风格变化、场景跨度过长时换乐；作用域变化只标注不切段"
                     "（段内切换次数见转场栏），过短的碎段自动并入相邻兼容段。")
            L.append("| 段落 | 起始行 | 结束行 | 作用域 | 描述词 | 类型 | 风格 | 音乐搜索 | 场景转场（地点/时间/情绪） |")
            L.append("|---|---|---|---|---|---|---|---|---|")
            for i, seg in enumerate(bgm_segs, 1):
                if i == 1:
                    loc = seg_scene(seg)
                    trans = f"开场·进入「{loc}」"
                elif i < len(bgm_segs):
                    prev = bgm_segs[i - 2]
                    parts = []
                    prev_loc = "·".join(e for e in prev.get("envs", []) if e in LOCATION_ENV) or "—"
                    cur_loc = "·".join(e for e in seg.get("envs", []) if e in LOCATION_ENV) or "—"
                    if prev_loc != cur_loc:
                        parts.append(f"地点：{prev_loc}→{cur_loc}")
                    prev_role = (prev.get("role") or "—") + ("·" + prev["role_word"] if prev.get("role_word") else "")
                    cur_role = (seg.get("role") or "—") + ("·" + seg["role_word"] if seg.get("role_word") else "")
                    if prev_role != cur_role:
                        parts.append(f"情绪/氛围：{prev_role}→{cur_role}")
                    if time_jumps:
                        seg_jump = [j for j in time_jumps if prev["end"] < j <= seg["end"]]
                        if seg_jump:
                            parts.append(f"时间：本段含 L{seg_jump[0]} 跳跃（请核）")
                    if not parts:
                        parts.append("同场景/同作用域延续（无显著转场）")
                    trans = "；".join(parts)
                else:
                    loc = seg_scene(seg)
                    trans = f"收束·淡出（末段，场景「{loc}」）"
                bl = build_bgm_links(seg)
                bl_md = " · ".join(f"[{n}]({u})" for n, u, _ in bl) if bl else "—"
                if seg.get("role_changes"):
                    trans += f"（段内作用域切换 {seg['role_changes']} 次）"
                if seg.get("ref_note"):
                    trans = trans + f"（{seg['ref_note']}）"
                L.append("| {} | L{} | L{} | {} | {} | {} | {} | {} | {} |".format(
                    i, seg["start"], seg["end"],
                    seg.get("role") or "—", seg.get("role_word") or "—",
                    seg.get("type") or "—", seg.get("genre") or "—", bl_md, trans))
        L.append("")
    L.append("> 提示：以上链接指向免版权/可商用站点。下载前请自行核对该条目具体许可"
             "（CC0 无需署名，CC-BY 需署名，部分站点免费档需注册/注明）。平台不托管、不转售任何音频。")
    return "\n".join(L)


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------
def suggest_terms(lines, book, already=None, top_n=40, min_count=3):
    """【新书接入辅助】扫描全书，找出反复出现且内含规则触发字的固定搭配。
    这些串多半是人名/机构名/组织名/成语比喻（该填 exclude），或真实城市/街道名
    （该填 places）。只给候选，最终由人判断——通用规则无法替每本书做这个决定。"""
    single = {k for k in list(local_analyze._RULE_ENV) +
              list(local_analyze._RULE_ACTION) + list(local_analyze._RULE_PLACE) if len(k) == 1}
    cnt, owner, sample = Counter(), {}, {}
    for tx in lines:
        t = tx.strip()
        if not t:
            continue
        for i, ch in enumerate(t):
            if ch not in single:
                continue
            for a in range(4):
                for b in range(4):
                    s = t[i - a: i + 1 + b]
                    if len(s) < 2 or s == ch:
                        continue
                    if not all("\u4e00" <= c <= "\u9fff" for c in s):
                        continue
                    cnt[s] += 1
                    owner.setdefault(s, ch)
                    sample.setdefault(s, t[max(0, i - 8): i + 12])
    skip = set(already or []) | set(local_analyze.GENERIC_NEGATIVE_TERMS)
    skip |= set(local_analyze._RULE_ENV) | set(local_analyze._RULE_ACTION) | set(local_analyze._RULE_PLACE)
    # 首尾为虚词/语法字的窗口（"风的""风不""是龙""车上"）不是专名，直接丢掉
    edge_stop = set("的了不一是有这那就都也把被给和与上下里中后前时个们着过很更还又"
                    "而但却从向对为以之我你他她它咱谁哪什么其或再最已未曾将让使若能可")
    cands = [(n, s, owner[s]) for s, n in cnt.items()
             if n >= min_count and s not in skip
             and s[0] not in edge_stop and s[-1] not in edge_stop]
    cands.sort(key=lambda x: (-x[0] * len(x[1]), -len(x[1])))
    cands = cands[:800]
    # 长串优先：用更完整的高频串替换其中的短串（"文小风" 取代 "小风"）
    cands.sort(key=lambda x: (-len(x[1]), -x[0]))
    keep = []
    for n, s, ch in cands:
        keep = [k for k in keep if not (k[1] in s and n >= k[0] * 0.8)]
        if any(s in k[1] and k[0] >= n * 0.8 for k in keep):
            continue
        keep.append((n, s, ch))
    keep.sort(key=lambda x: (-x[0], -len(x[1])))
    keep = keep[:top_n]
    print(f"\n=== 专名/成语候选（{book}，共扫描 {len(lines)} 行，出现≥{min_count}次）===")
    if not keep:
        print("  未发现明显候选；本书可能不需要按书配置。")
        return
    for i, (n, s, ch) in enumerate(keep, 1):
        print(f"{i:>3}. [{n:>4}次] {s:<10} 含『{ch}』  例：{sample.get(s, '')}")
    print("\n判定指引：")
    print("  ① 人名/组织名/机构名/头衔/成语比喻 → 填 exclusion_terms.json 的 books[\"本书\"]（排除）")
    print("  ② 真实城市/街道/地点专名        → 填 places[\"本书\"]（补地点）")
    print("  ③ 真实天气/物理环境（大风/下雨/山风）不要填，否则会漏标！")
    key = os.path.splitext(book)[0]
    print("\n可直接粘贴的 JSON 片段（请只保留确认过的条目）：")
    print(f'  "{key}": ' + json.dumps([s for _, s, _ in keep[:15]], ensure_ascii=False))
    print()


def main():
    ap = argparse.ArgumentParser(description="音效辨识与音乐建议工具 原型")
    ap.add_argument("input", help="输入文件 .txt/.md/.docx/.odt")
    ap.add_argument("--out", default=None, help="输出 Markdown 路径")
    ap.add_argument("--limit-lines", type=int, default=None, help="只处理前 N 行（样例用）")
    ap.add_argument("--mode", default="rule",
                    choices=["rule", "local", "server", "userkey", "builtin"],
                    help="分析模式（rule=仅规则；local=本地GGUF/无权重用mock；server=连本地llama-server.exe HTTP）")
    ap.add_argument("--model", default=None, help="本地 GGUF 模型路径（local 模式；缺省则用 mock 验证链路）")
    ap.add_argument("--endpoint", default="http://127.0.0.1:8080/v1",
                    help="OpenAI 兼容地址（server 模式）；可以是本地 llama-server，也可以是云端服务")
    ap.add_argument("--api-key", default="",
                    help="云端服务的 Key；缺省读环境变量 MIGAO_API_KEY（桌面版走环境变量，避免出现在进程列表里）")
    ap.add_argument("--model-name", default="",
                    help="云端模型名（如 gpt-4o-mini / qwen-plus）；缺省 local")
    ap.add_argument("--timeout", type=int, default=180,
                    help="单次请求超时秒数（云端慢模型可调到 300）")
    ap.add_argument("--custom", default="custom_sites.json", help="自定义站点配置文件")
    ap.add_argument("--reference", default="ch1_reference_profile.json",
                    help="第一章参考样音口味档（JSON），把你的实际选曲固化为规则套用全书")
    ap.add_argument("--exclusions", default="exclusion_terms.json",
                    help="本书专有名词/头衔排除表（JSON），Tier2 防止组织名/身份头衔被误标为地点环境")
    ap.add_argument("--no-exclusions", action="store_true",
                    help="禁用整份按书配置（排除表+地点表，对照实验用）")
    ap.add_argument("--bgm-gap", type=int, default=60,
                    help="配乐段落允许的最大行间隔（默认 60；调大更连贯）")
    ap.add_argument("--bgm-min-span", type=int, default=5,
                    help="短于此行数的配乐段并入相邻兼容段（默认 5；设 1 关闭合并）")
    ap.add_argument("--bgm-max-span", type=int, default=150,
                    help="单段配乐最大跨度行数（默认 150；调小段落更细）")
    ap.add_argument("--bgm-window", type=int, default=3,
                    help="确认换乐所需的连续同一身份行数（默认 3；设 1 退回逐行比较，单行段会升到约 69%%）")
    ap.add_argument("--suggest-exclusions", action="store_true",
                    help="不生成文档，只扫描本书并输出专名/成语候选，供填写 exclusion_terms.json")
    ap.add_argument("--verify-env", action="store_true",
                    help="让模型参与删改环境标签（默认关闭：实测 3B 会误删真实环境，结果不可预测）")
    ap.add_argument("--narrow", action="store_true",
                    help="极窄任务模式：小模型只选一个描述词，类型/风格查表推导（适合 0.5B/0.6B，速度快）")
    ap.add_argument("--no-think", action="store_true",
                    help="Qwen3 系列专用：注入 /no_think 硬关 thinking（默认 thinking=True，会破坏 grammar）")
    ap.add_argument("--offline", action="store_true",
                    help="不联网：素材站只给可点的搜索页链接，不抓具体条目（桌面版一律用它，"
                         "全书几千条建议逐条抓会把生成卡在网络上）")
    args = ap.parse_args()

    print(f"[1/5] 读取：{args.input}")
    lines, docx_headings = read_text_lines(args.input)
    headings = docx_headings or set()
    lines_lim = lines[:args.limit_lines] if args.limit_lines else lines
    headings_lim = {i for i in headings if i <= len(lines_lim)}
    print(f"      总行数：{len(lines)}")

    if args.suggest_exclusions:
        suggest_terms(lines, os.path.basename(args.input),
                      already=local_analyze.load_exclusions(
                          args.exclusions, book=os.path.basename(args.input)))
        return

    book = os.path.basename(args.input)
    exclusions = [] if args.no_exclusions else local_analyze.load_exclusions(
        args.exclusions, book=book)
    place_terms = [] if args.no_exclusions else local_analyze.load_place_terms(
        args.exclusions, book=book)
    if exclusions:
        print(f"      Tier2 名词排除表：{len(exclusions)} 条（{', '.join(exclusions[:6])}"
              f"{'…' if len(exclusions) > 6 else ''}）")
    if place_terms:
        print(f"      本书地点专名表：{len(place_terms)} 条（{', '.join(place_terms[:6])}"
              f"{'…' if len(place_terms) > 6 else ''}）")
    if not exclusions and not place_terms and not args.no_exclusions:
        print(f"      提示：本书尚无按书配置，可运行 --suggest-exclusions 生成专名候选")

    mode_label = "规则预筛（零算力）"
    if args.mode == "local":
        backend = local_analyze.build_backend(args.model)
        be_name = ("ctransformers:" + args.model) if args.model else "Mock(验证链路)"
        lines_lim = lines[:args.limit_lines] if args.limit_lines else lines
        print(f"[2/5] 混合架构分析（规则抓动作/环境 + 模型校验 + 补作用域/类型/风格；backend={be_name}）")
        def prog(i, n):
            if i % 25 == 0 or i == n:
                print(f"      片 {i}/{n}")
        cues = (local_analyze.analyze_narrow(
                    lines_lim, backend, progress=prog,
                    exclusions=exclusions, place_terms=place_terms,
                    no_think=args.no_think)
                if args.narrow else
                local_analyze.analyze_hybrid(
                    lines_lim, backend, progress=prog,
                    exclusions=exclusions, place_terms=place_terms,
                    verify_env=args.verify_env))
        chapters = chapters_from_cues(cues, lines_lim, headings_lim)
        total = len(cues)
        print(f"      命中章节：{len(chapters)}，线索数：{total}")
        mode_label = f"混合架构-本地模型({be_name})"
        print(f"[3/5] 模型已校验候选并补充 作用域(环境/氛围/情绪)/类型/风格 标签")
    elif args.mode == "server":
        api_key = args.api_key or os.environ.get("MIGAO_API_KEY", "")
        backend = local_analyze.build_backend(server_url=args.endpoint, api_key=api_key,
                                              model=args.model_name, timeout=args.timeout)
        lines_lim = lines[:args.limit_lines] if args.limit_lines else lines
        print(f"[2/5] 连接 OpenAI 兼容服务（{args.endpoint}）混合架构分析")
        def prog(i, n):
            if i % 25 == 0 or i == n:
                print(f"      片 {i}/{n}")
        cues = (local_analyze.analyze_narrow(
                    lines_lim, backend, progress=prog,
                    exclusions=exclusions, place_terms=place_terms,
                    no_think=args.no_think)
                if args.narrow else
                local_analyze.analyze_hybrid(
                    lines_lim, backend, progress=prog,
                    exclusions=exclusions, place_terms=place_terms,
                    verify_env=args.verify_env))
        chapters = chapters_from_cues(cues, lines_lim)
        total = len(cues)
        print(f"      命中章节：{len(chapters)}，线索数：{total}")
        mode_label = f"混合架构-模型服务({args.endpoint})"
        print(f"[3/5] 已通过 HTTP 调用本地模型校验候选并补充 作用域/类型/风格 标签")
    else:
        print(f"[2/5] 章节切分 + 规则预筛（模式={args.mode}）")
        chapters = segment(lines_lim, limit_lines=None,
                           exclusions=exclusions, place_terms=place_terms,
                           headings=headings_lim)
        total = sum(len(c["cues"]) for c in chapters)
        print(f"      命中章节：{len(chapters)}，线索数：{total}")
        if args.mode != "rule":
            print(f"[3/5] LLM 模式({args.mode})：原型未接模型，降级到规则预筛")
        else:
            print(f"[3/5] 规则模式：无需外部依赖")

    # 【环境是硬事实】先钉作用域，再聚合配乐段（否则环境乐会被段首情绪吞掉）
    env_fixed = apply_env_fact(chapters, lines_lim)
    if env_fixed:
        print(f"      环境乐硬事实校正：{env_fixed} 行（有源可听 → 作用域=环境）")

    custom_sites = load_custom_sites(args.custom)
    globals()["_OFFLINE"] = bool(args.offline)
    if args.offline:
        print(f"[4/5] 自定义站点：{len(custom_sites)} 个（离线：只给可点的搜索页链接，不联网抓条目）")
    else:
        print(f"[4/5] 自定义站点：{len(custom_sites)} 个（联网抓取上限 {FETCH_BUDGET} 次）")

    reference = load_reference_profile(args.reference, book=os.path.basename(args.input))
    if reference:
        print(f"[4.5/5] 已加载第一章参考样音口味档：{len(reference)} 条规则")
    elif args.reference and os.path.exists(args.reference):
        print(f"[4.5/5] 参考档与本书不匹配，已跳过（避免行号锚定串味）")

    print(f"[5/5] 渲染 Markdown")
    time_jumps = detect_time_jumps(lines)
    md = render_markdown(chapters, custom_sites, args.input, mode_label=mode_label,
                         time_jumps=time_jumps, reference=reference,
                         bgm_gap=args.bgm_gap, bgm_min_span=args.bgm_min_span,
                         bgm_max_span=args.bgm_max_span, bgm_window=args.bgm_window,
                         offline=args.offline, limit_lines=args.limit_lines)

    out = args.out or (os.path.splitext(args.input)[0] + "_音效建议.md")
    with open(out, "w", encoding="utf-8") as f:
        f.write(md)
    print(f"      已写出：{out}（{len(md)} 字符）")
    print("完成。")


if __name__ == "__main__":
    main()
