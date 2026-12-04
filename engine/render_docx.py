#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""原稿穿插稿 Word 渲染器 v3（基于「完整改稿」保真插入）。

零第三方依赖：手写最小 OOXML（zipfile + XML），与桌面外壳侧同构；引擎不重写。

输入：**已分配角色的完整改稿 docx**（不是纯 txt）+ 现有 markdown 成品（只取配乐段）
      + 按书配置 + 发声事件规则层（sfx_events.py）
输出：.docx = 完整改稿的全部内容（章标题样式 / 章首角色分配表 / 【角色-性别】前缀 /
      原有颜色与加粗 / 页眉页脚等）+ 行间（音效）/（音乐起）/（音乐止）/（转场）

v3 相对 v2 的关键修正（2026-11-11 用户指出「用的还是 txt 版本」）：
  * v1 用的是纯 txt，没有角色前缀、没有章首角色表 → 已废弃。
  * v2 用改稿段落文本，但重新渲染成新 docx，丢掉了 255 个章首角色分配表和全部 run 格式。
  * v3 改为**在改稿原始 document.xml 上按绝对行号插入建议段落**，其余字节原样保留；
    所有 18 个 OOXML 部件原样复制（styles / numbering / comments / theme / docProps …）。
    这才是「包含角色分配和对白划分的那个版本」。

v1 的四个错误（用户 6 张截图评审）已全部纠正：
  1. 位置反转：环境音效在场景开头最先响起 → 音乐起紧跟其后 → 单点音效在发声行**上方**。
     用户纲领：「这是提示，不是描述（描述有正文完成）」。
  2. 音符解耦：（音乐止）独立成行，**不再自带（转场）**；转场只在明确的场景切换句。
  3. 发声判据换成「叙述里的发声动作」，不再按名词标签命中出声（见 sfx_events.py）。
  4. 环境音效不跨场景沿用；含能量／魔法等非实录设计类；转场处重发新场景环境。

用法：
  python render_docx.py --chapter 1 --out 样章_第一章_完整稿穿插_v3.docx --preview 20
  python render_docx.py --all --out 全书穿插稿_v3.docx
  python render_docx.py --chapter 1 --grade 精配 --out 样章_精配.docx
  python render_docx.py --chapter 1 --grade 精配 --tone auto --out 样章_精配_带基调.docx
  python render_docx.py --chapter 1 --flat --out 对照_纯文本重渲染.docx   # 调试用旧模式

v4（2026-11-11）：新增 --grade 精度档位层（precision.py）。
  简配 / 中配 / 精配 三档按配额编排场景搭建、音效组合、音效条数、
  音乐首数与覆盖度；不带 --grade 时行为与 v3 完全一致（零回归）。

v5（2026-11-11）：新增 --tone 书级基调层（book_tone.json + tone_layer.py）。
  原链路「段落 → 27 个描述词 → 一张跨书共用的固定映射表」天生通用化：
  任何书出现「庄严」都是「管风琴·神圣」。启用基调卡后，同一描述词按书的
  分类/风格/叙事口吻重映射成该书专属的编配、织体与检索词，音乐行不再是
  三个抽象标签。默认 off，不启用时与 v4 逐字节一致（零回归）。
"""
import argparse
import json
import os
import datafiles
import re
import sys
import zipfile
from xml.sax.saxutils import escape

import judge
import precision
import role_render
import scene_bed
import sfx_events
import tone_layer
import tone_schema as TS
import voice_ann as VA
from parse_script_docx import load_script

ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

# 建议段落的识别式：_paragraph() 给建议行加的固定底纹 + 固定行距。
# 用于验收时把建议行从成品里剔除，再与改稿逐字节比对（保真性硬指标）。
SUGGEST_FILLS = ("EDF3F8", "E2F0D9", "FCE4D6", "F3EDF8", "FFF2CC")
SUGGEST_PARA_RE = re.compile(
    r'<w:p><w:pPr><w:shd w:val="clear" w:color="auto" w:fill="[0-9A-F]{6}"/>'
    r'<w:spacing[^>]*/></w:pPr>.*?</w:p>', re.S)


def strip_suggestions(xml):
    """去掉所有插入的建议段落，还原出「改稿底本」的 document.xml。"""
    return SUGGEST_PARA_RE.sub("", xml)


# ---------------------------------------------------------------------------
# 1. 配乐段：从现有 markdown 成品读，按绝对行号筛选（避开章数不一致）
# ---------------------------------------------------------------------------
def parse_md_sfx(md_path):
    """解析「逐行音效线索」表 → {章标题: {行号: [声音…]}}。

    这张表是 sfx_tool 那一步的产物（模型校验/补充过），出稿时必须优先采用——
    否则模型算完的东西只停在 md 里，成品全靠出稿时的规则重新检测，
    评审看到 21 条、成品只给 2 条（2026-11-14 用户实测第 250/254 章）。
    """
    out, title, sec = {}, None, None
    for l in open(md_path, encoding="utf-8").read().splitlines():
        if l.startswith("## "):
            title, sec = l[3:].strip(), None
            continue
        if l.startswith("### "):
            sec = "sfx" if "音效线索" in l else None
            continue
        if sec != "sfx" or not title or not l.startswith("|"):
            continue
        c = [x.strip() for x in l.strip().strip("|").split("|")]
        if len(c) < 2 or not c[0].isdigit():
            continue
        ws = [w.strip() for w in re.split(r"[，,、]", c[1]) if w.strip()]
        if not ws:
            continue
        d = out.setdefault(title, {}).setdefault(int(c[0]), [])
        for w in ws:
            if w not in d:
                d.append(w)
    return out


def md_sfx_for_chapter(md_sfx, title):
    """按章标题取 md 的音效线索；标题空白差异容错，取不到返回 None。"""
    if not md_sfx or not title:
        return None
    if title in md_sfx:
        return md_sfx[title]
    key = re.sub(r"\s+", "", title)
    for k, v in md_sfx.items():
        if re.sub(r"\s+", "", k) == key:
            return v
    return None


def sfx_for_book(md_path, script_path, material=None):
    """md 的音效线索只在「这份 md 就是这本书的」时才用，否则返回空（退回规则）。"""
    if not md_path or not os.path.exists(md_path):
        return {}, ""
    if not same_book(md_path, script_path, material):
        return {}, ""
    d = parse_md_sfx(md_path)
    n = sum(len(v) for v in d.values())
    return d, "建议文档.md（%d 条音效线索，%d 章）" % (n, len(d))



def parse_bgm(md_path):
    bgms, sec = [], None
    for l in open(md_path, encoding="utf-8").read().splitlines():
        if l.startswith("### "):
            sec = "bgm" if "配乐段落" in l else None
            continue
        if sec != "bgm" or not l.startswith("|"):
            continue
        c = [x.strip() for x in l.strip().strip("|").split("|")]
        if len(c) < 9 or not c[0].isdigit() or not re.fullmatch(r"L\d+", c[1]):
            continue
        m = re.search(r"样音《([^》]+)》", c[8])
        bgms.append({"start": int(c[1][1:]), "end": int(c[2][1:]),
                     "role": c[3], "role_word": c[4],
                     "bgm_type": c[5], "bgm_genre": c[6],
                     "ref": m.group(1) if m else ""})
    return bgms


# ---------------------------------------------------------------------------
# 样章风格重套（轻量，不重跑模型）：用户在样章（评审过的章节）里确认的配乐类型/风格，
# 推导成口味档套用到全书其余章节同 role 的段落，使自动建议贴近用户在样章的实际审美。
# 仅当传 --feedback 且档内确有音乐处置时才生效，否则保持原样。
# 规则：只改「样章从未用过的风格」的段，保留样章本身已有的多样性；样章段原样不动。
# ---------------------------------------------------------------------------
# 描述词里能识别的中文「类型/风格」词表（与 sfx_tool.BGM_TYPE_EN/GENRE_EN 同源，内联避免反向依赖）。
_CH1_TYPE_CN = ["交响金属", "环境音景", "弦乐四重奏", "独奏大提琴", "民谣吉他", "交响乐",
                "钢琴", "弦乐", "电子", "合唱", "管风琴", "战鼓", "管乐", "爵士", "摇滚",
                "流行", "世界民族", "打击乐", "古琴", "古筝", "笛子", "二胡", "琵琶",
                "小提琴", "大提琴", "竖琴", "合成器", "八音盒", "风笛", "人声", "哼鸣", "钟声"]
_CH1_GENRE_CN = ["史诗", "黑暗", "氛围", "神圣", "诡谲", "悲壮", "伤感", "欢快", "紧张",
                 "空灵", "工业", "民俗", "古典", "冷冽", "温暖", "庄严", "萧索", "荒凉",
                 "温馨", "隆重", "明朗", "阴郁", "轻快", "激昂", "柔美", "苍凉", "诙谐",
                 "神秘", "磅礴", "静谧", "灵动", "哀婉", "抒情", "恢弘", "肃穆", "戏谑",
                 "俏皮", "慵懒", "缥缈"]


def _ch1_words_from_text(text):
    """从用户改写/新增的音乐描述抠出类型/风格中文词（长词优先，避免「弦乐」误吞「弦乐四重奏」）。"""
    t = text or ""
    types, genres = [], []
    for w in sorted(_CH1_TYPE_CN, key=len, reverse=True):
        if w in t and w not in types:
            types.append(w)
    for w in sorted(_CH1_GENRE_CN, key=len, reverse=True):
        if w in t and w not in genres:
            genres.append(w)
    return types, genres


_NEG_CUE = re.compile(r"不要|不用|别用|别要|去掉|删掉|删去|不是|避免|不需要")


def _negated(note, word):
    """备注里的这个词是不是被否定了（「不要钢琴」「别用弦乐」）。

    不挡否定语气，「把钢琴换成弦乐」会被抠成「用钢琴 + 用弦乐」两条相反的规则。
    """
    hits = [m.start() for m in re.finditer(re.escape(word), note)]
    if not hits:
        return True

    def _neg_at(i):
        # 只看同一个分句内的前缀：「不要钢琴，换成弦乐」里的「弦乐」不该被前面的「不要」否掉
        head = re.split(r"[，。；、,;！!？?\n]", note[:i])[-1][-8:]
        return bool(_NEG_CUE.search(head))

    return all(_neg_at(i) for i in hits)


def _role_of_desc_word(word):
    """描述词 → 作用域。旧 feedback 没有 role 字段时兜底（环境/氛围/情绪三张词表）。"""
    import local_analyze as LA
    w = (word or "").strip()
    if not w:
        return ""
    if w in LA.ROLE_ENV_WORDS:
        return "环境"
    if w in LA.ROLE_ATMO_WORDS:
        return "氛围"
    if w in LA.ROLE_EMO_WORDS:
        return "情绪"
    return ""


def _sample_range(meta, entries, chapters):
    """样章 = 用户评审过的那一整章，不是「他动过的那几行」。

    评审页导出时「保留且没写备注」的条目在页面就被滤掉了，靠 entries 行号算范围
    会把样章缩成一条缝——缝外那些用户刚看过并点了保留的段，就被当成「全书其他段」
    改掉，正好违背「没提或保留不受影响」。
    """
    lab = (meta or {}).get("chapter") or ""
    def _whole(ch):
        ps = ch.get("paragraphs") or []
        return ch.get("line", 0), (ps[-1]["line"] if ps else ch.get("line", 0))
    if chapters:
        if isinstance(lab, str) and lab:
            for ch in chapters:
                if lab in (ch.get("title") or ""):
                    return _whole(ch)
        idx = (meta or {}).get("chapter_index")
        if isinstance(idx, int) and 1 <= idx <= len(chapters):
            return _whole(chapters[idx - 1])
        if isinstance(idx, list) and idx:
            starts = set(idx)
            hit = [ch for ch in chapters if ch.get("line") in starts]
            if hit:
                return (min(ch.get("line", 0) for ch in hit),
                        max(_whole(ch)[1] for ch in hit))
    lines = [e.get("line") for e in entries if isinstance(e.get("line"), int)]
    return (min(lines), max(lines)) if lines else (0, -1)


def apply_chapter1_style(bgms, feedback, chapters=None):
    """学习人工评审：只认用户明确改写的音乐条，一票即学，扩散到全书同类段。

    用户 11-16：「人工评审本来就高于预设，要学习用户评审的结果，并同步到所有
    类似的情况下；如果用户没有提或者评审页上做了保留，那不受影响。」

    旧版按「样章多数 (type,genre) 共识」推导、再把全书同 role 段染一遍——用户没
    表态的段也会被改，正是这条要求的反例，已删除。现在只认写了备注、且备注点明
    类型/风格的那几条；保留（keep）与没动过的条目不产生任何规则。

    「类似」的粒度 = 作用域 + 描述词（音乐行上的味道词，如「氛围·温馨」）。
    描述词为空、或该作用域下只有一条人工意见时退到作用域级；同作用域有多条都
    没描述词、彼此又矛盾的，不猜，保持原判。
    人工意见高于正文编制锁定（type_locked）：用户说了算；样章整章原样不动。

    返回 (改动的段数, 规则数)。
    """
    if not feedback:
        return 0, 0
    entries = [e for e in (feedback.get("entries") or [])
               if isinstance(e.get("line"), int)]
    if not entries:
        return 0, 0
    sample_min, sample_max = _sample_range(feedback.get("meta"), entries, chapters)

    # ---- 1. 学：人工明确改写（rewrite/add 且备注点明类型或风格）
    rules = {}
    for e in entries:
        if (e.get("kind") or "") != "music":
            continue
        if e.get("disposition") not in ("rewrite", "add"):
            continue
        note = e.get("note") or ""
        t2, g2 = _ch1_words_from_text(note)
        t2 = [w for w in t2 if not _negated(note, w)]
        g2 = [w for w in g2 if not _negated(note, w)]
        if not (t2 or g2):
            continue      # 备注只说「不对」没说要改成什么：不学，别瞎改全书
        word = (e.get("role_word") or "").strip()
        role = (e.get("role") or "").strip() or _role_of_desc_word(word)
        rules[(role, word)] = {"type": t2[0] if t2 else "",
                               "genre": g2[0] if g2 else "",
                               "note": note.strip()[:40]}
    if not rules:
        return 0, 0

    # ---- 2. 用：先精确到 (作用域, 描述词)，再退作用域级
    by_word = {k: v for k, v in rules.items() if k[1]}
    by_role = {}
    for (r, w), v in rules.items():
        if not w:
            by_role.setdefault(r, []).append(v)

    n = 0
    for b in bgms:
        s = b.get("start", 0)
        if sample_min <= s <= sample_max:   # 样章整章：用户看过并（可能）保留的部分
            continue
        role = (b.get("role") or "").strip()
        word = (b.get("role_word") or "").strip()
        rule = by_word.get((role, word))
        if rule is None:
            cand = by_role.get(role) or []
            rule = cand[0] if len(cand) == 1 else None   # 多条矛盾就不猜
        if rule is None:
            continue
        cur_t = (b.get("bgm_type") or "").strip()
        cur_g = (b.get("bgm_genre") or "").strip()
        changed = False
        if rule["type"] and rule["type"] != cur_t:
            b["bgm_type"] = rule["type"]
            changed = True
        if rule["genre"] and rule["genre"] != cur_g:
            b["bgm_genre"] = rule["genre"]
            changed = True
        if changed:
            n += 1
    return n, len(rules)

def config_for(material, *paths):
    """按书覆盖项：只放专名/别名/场景锚点，不硬编码行号。

    按传入路径顺序逐个匹配（调用方先传 --script），避免默认 md 成品文件名
    把另一本书的配置误命中。
    """
    overrides = material.get("book_overrides", {})
    for p in paths:
        name = os.path.basename(p)
        for key, cfg in overrides.items():
            if key in name:
                return cfg
    return {}


def bgm_for_book(md_path, script_path, material, no_bgm=False):
    """配乐成品 md 必须属于同一本书，否则会按行号张冠李戴。

    画本类稿件没有 0.6B 成品 md，且行号与 txt 不对应；此时返回空表，
    由 precision.py 的规则层确定性补位（并标注〔规则层配乐〕）。
    """
    if no_bgm or not md_path or not os.path.exists(md_path):
        return [], "无（--no-bgm / 无成品）"

    if not same_book(md_path, script_path, material):
        return [], "跨书不匹配（跳过该 md）"
    return parse_bgm(md_path), "0.6B 成品 md"


_SRC_LINE_RE = re.compile(r"源文件[：:]\s*`?([^`\n]+?)`?\s*$", re.M)


def md_owner(md_path):
    """建议文档头部写的「源文件」文件名；没写返回空串。

    这是 md 自己记的来源，比拿文件名猜书名可靠——桌面版把每个项目的建议文档
    统一叫 `建议文档.md`，文件名里根本没有书名。
    """
    try:
        with open(md_path, encoding="utf-8", errors="replace") as f:
            head = f.read(2000)
    except OSError:
        return ""
    m = _SRC_LINE_RE.search(head)
    return os.path.basename(m.group(1).strip()) if m else ""


def same_book(md_path, script_path, material=None):
    """建议文档是不是这本书的。

    顺序：
      1. md 头部写了「源文件：xxx.docx」→ 与书稿文件名比对（项目模式下唯一可靠的一条）；
      2. 头部没写（老 md / 手工稿）→ 退回按书名关键词比（book_overrides 的 key）。
    以前只有第 2 条，而项目模式的 md 叫「建议文档.md」，永远匹配不上书名，
    于是整本书的配乐都落到规则层兜底（全篇「氛围·空旷」）——这才是
    「音乐建议全一样」的真根因，不在下游的措辞环节。
    """
    owner = md_owner(md_path)
    if owner:
        return owner == os.path.basename(script_path)
    keys = list(((material or {}).get("book_overrides") or {}).keys())
    if not keys:
        return False
    sk = next((k for k in keys if k in os.path.basename(script_path)), "")
    mk = next((k for k in keys if k in os.path.basename(md_path)), "")
    return bool(sk) and sk == mk


# ---------------------------------------------------------------------------
# 2. 编排：位置协议 + 转场解耦（输出「按绝对行号的插入计划」）
# ---------------------------------------------------------------------------
def chapter_mood_family(pdir, chapter_no, cap=12):
    """章基调 → 一句 feel 片段，给场景长音效的氛围层用。

    为什么截到 cap 字：场景音效行只需要交代「这一场要给人什么感受」，整段 feel
    （二十几字）会把音效行撑得比正文还长，后期反而抓不到重点。
    拿不到基调（没判过、项目里没这个文件）返回空串——场景与环境声不依赖基调
    也能成立，缺它只是少一句语气。
    """
    if not pdir or not chapter_no:
        return ""
    try:
        # get_mood 可能返回「主+次」复合串：氛围层只跟主基调走，
        # 次基调是判断层的取舍暗流，不该让场景长音效跟着换味。
        key = judge.get_mood(pdir, chapter_no).split("+")[0]
        if not TS.mood_key(key):
            # 没有这一章的基调（多数项目还没跑到判基调这一步）就返回空串。
            # 不能让 mood_info("") 退成「日常」——那会给全书每一场挂上
            # 「平稳、不打扰」的语气，而这本书可能整章都是压着的。
            return ""
        feel = TS.mood_info(key).get("feel") or ""
    except Exception:
        return ""
    return feel[:cap]


def chapter_mood_note(pdir, chapter_no):
    """本章「次基调」→ 音乐行里的「；暗流：X」；只有主基调时返回空串。

    为什么要它：判断层用「主+次」决定留哪段音乐，成品却只写得出主基调的描述词。
    一章「轻松为主、底下发凉」的戏，后期按纯轻松配，暗流段落就白判了。
    只在每章第一条音乐行标一次（见 tone_layer.music_line），不逐条重复。
    """
    if not pdir or not chapter_no:
        return ""
    try:
        keys = [p for p in judge.get_mood(pdir, chapter_no).split("+")
                if TS.mood_key(p)]
        if len(keys) < 2:
            return ""
        labels = [(TS.mood_info(k) or {}).get("label") or k for k in keys[1:]]
        return "、".join(labels)
    except Exception:
        return ""


def chapter_mood_feel(pdir, chapter_no):
    """本章主基调的 feel 词（如「轻快、明快」），给首条音乐段定调用。

    为什么要它：分析阶段按「片」判主导情绪，一段上百行的开场戏只要中段出现一句
    「让人战栗」，整段就被判成恐惧——音乐一起就是惶恐、阴冷，跟这一章定下的
    「轻松」完全拧着（11-16 用户实测）。首条音乐段的段首若是清晨、花香这种没有
    明确情绪的正文，就按本章主基调定调，而不是让后文的一个词决定开场。
    没判过基调的章返回空串：宁可维持上游判断，也不凭空给一个味道。
    """
    if not pdir or not chapter_no:
        return ""
    try:
        key = judge.get_mood(pdir, chapter_no).split("+")[0]
        if not TS.mood_key(key):
            return ""
        return TS.mood_info(key).get("feel") or ""
    except Exception:
        return ""


def build_plan(chapter, bgms, cfg, max_items=6, dedup_window=3, tone=None, additions=None,
               sfx_profile=None, mood_family="", sfx_stops=None, judge_verdict=None,
               emotion_state=None, mood_note="", mood_feel=""):
    """返回 (before, after, stats)。

    before[行号] = 该行**之前**要插入的 [(kind, text)]；after[行号] = 该行之后。
    行号是改稿/原 txt 的绝对行号，可直接定位 document.xml 里的顶层 w:p。
    tone = tone_layer.make_ctx() 的 (tone_dict, card)；None 时音乐行走 v3 原逻辑。
    sfx_profile = 音效画像；None 时只跑通用规则（与 v3 逐字节一致）。
    mood_family = 该章基调的感觉片段（见 chapter_mood_family），给场景长音效的氛围层。
    sfx_stops = {行号: 停止理由}，由 precision.sfx_stops 算好传进来；None 时不算。
    judge_verdict = 判断层裁定（只读）；music[start].stop=="keep" 时不写（音乐止）。
    emotion_state = 整本书共用的 dict（{"credit": 0.0, "used": 0}），实现情绪长音效
                    约 1/100 的跨章配额；与 precision.fam_seen 同一套路。None 时单章独立。
    """
    paras = chapter["paragraphs"]
    scenes = sfx_events.detect_scenes(paras, cfg)
    events = sfx_events.detect_events(paras, chapter["cast"], cfg,
                                      dedup_window=dedup_window, scenes=scenes,
                                      sfx_families=tone_layer.sfx_families(sfx_profile))
    start = chapter["line"]
    end = paras[-1]["line"] if paras else start
    scene_by_line = {s["line"]: s for s in scenes}
    # 场景长音效：场所底噪 + 地理/时间/噪音维度，由 scene_bed 统一搭。
    # 取正文走 scene_bed.bed_line()；氛围/情绪长音效另走专门的行，别混进同一行。
    try:
        st = emotion_state if isinstance(emotion_state, dict) else {}
        beds = scene_bed.beds(chapter, scenes, mood_family=mood_family,
                              emotion_state=st)
    except Exception:
        # 场景声是「更好」不是「必须」，任何异常都静默降级，绝不中断出稿。
        beds = {}
    if sfx_stops is None:
        sfx_stops = precision.sfx_stops(chapter, scenes)

    music_start, music_end = {}, {}
    mi = 0
    _fam_seen = {}
    for b in bgms:
        if not (start <= b["start"] <= end):
            continue
        _txt = tone_layer.segment_text(chapter, b)
        _vary = 0
        if tone:
            # 先套正文情绪纠正再取族名，才能与 music_line 内部口径一致
            _m2 = tone_layer.effective_seg(b, _txt, first=(mi == 0),
                                           mood_feel=mood_feel)
            _pre = tone_layer.retarget(_m2, tone[1], tone[0], text=_txt)
            _fam = (_pre or {}).get("family") or ""
            _vary = _fam_seen.get(_fam, 0)
            _fam_seen[_fam] = _vary + 1
        line = tone_layer.music_line_ctx(
            b, tone, first=(mi == 0), text=_txt, vary=_vary,
            mood_note=mood_note, mood_feel=mood_feel)
        if line is None:                      # 未启用基调：v3 原逻辑，逐字节零回归
            # 没有基调卡也要守住「最多 3 个标签词」：bgm_type/genre/role_word
            # 三个字段直接串起来会变成 3 个词以上，且 genre 常是风格名（12-04）。
            _desc = tone_layer.cap_tags(
                "、".join(x for x in (b["bgm_genre"], b["role_word"]) if x),
                b, extra=(b.get("bgm_type"),))
            desc = _desc or "·".join(
                x for x in (b["bgm_type"], b["bgm_genre"], b["role_word"]) if x)
            line = "（音乐起）：" + desc + "（" + b["role"] + "）"
        if b["ref"]:
            line += "（参考：" + b["ref"] + "）"
        music_start.setdefault(b["start"], []).append(line)
        # 音乐止与正式路径 precision.build_graded_plan 同一口径：
        # 判断层判「续」(stop=keep) 时这里不该停，整行都不写；判「停」或没问过照写。
        # 只写「（音乐止）」三个字：判断层产的是 stop=停/续，没有 stop_reason 字段；
        # 成品也不该出现自述来源/判据的说明。
        # 键兼容 int/str：裁定从 JSON 读回来时是字符串，行号在这里是整数。
        _mv = (judge_verdict.get("music") or {}) if judge_verdict else {}
        _v = _mv.get(b["start"]) or _mv.get(str(b["start"])) or {}
        if _v.get("stop") != "keep":
            music_end.setdefault(b["end"], []).append("（音乐止）")
        mi += 1

    before, after = {}, {}
    for p in paras:
        ln = p["line"]
        pre = []
        silence_reason = ""   # 全静默执行说明（非空=本行要写停止指令）

        # (a) 场景开头：转场 → 环境音效（最先响起）→ 情绪长音效/全静默 → 音乐起 → 正文
        sc = scene_by_line.get(ln)
        if sc:
            if sc["transition"]:
                pre.append(("transition", "（转场）"))
            # 场景长音效用 scene_bed 搭出来的那一组（场所底噪 + 地理/时间/噪音），
            # 不再直接用 sfx_events 给的两条笼统底噪：用户 2026-11-15 的原话是
            # 「每到一个场景都必须先要『搭建场景』」，两句底噪等于没搭。
            bed = beds.get(ln) or {}
            merged = list(bed.get("env") or sc["sounds"])
            for s in events.get(ln, {}).get("sounds", []):
                if s not in merged:
                    merged.append(s)
            # 正文统一走 scene_bed.bed_line()（含 mood、含结尾句号），
            # 降级路径不再丢 mood；bed_line 只排 env/mood，把吞并的瞬时音塞进 env。
            v = dict(bed)
            v["env"] = merged
            try:
                body = scene_bed.bed_line(v, max_items)
            except Exception:
                # A 组 bed_line 暂时不可用：退回 env + mood 手工拼，绝不中断出稿。
                body = "，".join(merged[:max_items]) + (
                    ("；" + str(bed.get("mood") or "").lstrip("；"))
                    if bed.get("mood") else "") + "。"
            # bed_line 已含结尾句号，别再补第二个；时间转场单独带出。
            _shift = precision._time_shift(bed.get("note"))
            if _shift:
                _core = body[:-1] if body.endswith("。") else body
                body = _core + "（" + _shift + "）。"
            pre.append(("sfx", "（音效）：" + body))
            # 情绪长音效 / 全静默：持续性的主观声，不写成普通点状（音效）行。
            # emotion 非空时 emotion_long 恒 True（旧结构无该键则默认放行）。
            _silence = (bed.get("silence") or "").rstrip("。")
            _emo = bed.get("emotion") or ""
            _end = bed.get("emotion_end") or ""
            if _silence:
                pre.append(("sfx", "（全静默）：" + _silence + "。"))
                silence_reason = _silence
            elif _emo and bed.get("emotion_long", True):
                pre.append(("sfx",
                            "（情绪长音效）：" + _emo +
                            ("；" + _end if _end else "") + "。"))
        elif ln in events:
            # (b) 单点音效：放在发出声音那一行的**上方**
            pre.append(("sfx", "（音效）：" +
                        "，".join(events[ln]["sounds"][:max_items]) + "。"))

        # (c) 音乐起紧跟在场景开头的音效行之后
        for m in music_start.get(ln, []):
            pre.append(("music", m))
        if pre:
            before[ln] = pre
        # (d) 音乐止独立成行，绝不带转场；同一行还有场景长音效的停止时，
        #     音效止排在音乐止之前（先收环境，再收音乐，听感才顺）。
        _aft = [("music", m) for m in music_end.get(ln, [])]
        if silence_reason:
            # 全静默 = 真停止指令：after 里真的插入（音效止）（音乐止），
            # 音效止排最前；没有配乐段在此收尾也要补一条音乐止。
            if not any(t == "（音乐止）" for _, t in _aft):
                _aft.append(("music", "（音乐止）"))
            _aft.insert(0, ("sfx", "（音效止）：" +
                            precision._silence_brief(silence_reason)))
        elif sfx_stops.get(ln):
            _aft.insert(0, ("sfx", "（音效止）：" + sfx_stops[ln]))
        if _aft:
            after[ln] = _aft

    # 用户评审时“新增”的音效/音乐：按行号插入 before（单点类）
    if additions:
        for ad in additions:
            ln = ad.get("line")
            k = ad.get("kind")
            t = ad.get("text")
            if ln is None or not k or not t:
                continue
            before.setdefault(ln, []).append((k, t))

    stats = {
        "event_lines": len(events), "scenes": len(scenes),
        "transitions": sum(1 for s in scenes if s["transition"]),
        "bgm_segments": sum(len(v) for v in music_start.values()),
        "sfx_lines": sum(1 for v in before.values() for k, _ in v if k == "sfx"),
        "music_lines": sum(1 for v in before.values() for k, _ in v if k == "music")
                       + sum(1 for v in after.values() for k, _ in v if k == "music"),
        "source_lines": sum(1 for p in paras if p["text"].strip()),
    }
    return before, after, stats


def rows_from_plan(chapter, before, after):
    """任意插入计划 → 扁平 rows（--flat 调试用）。"""
    rows = [("heading", chapter["title"])]
    for p in chapter["paragraphs"]:
        ln = p["line"]
        rows.extend(before.get(ln, []))
        if p["text"].strip():
            rows.append(("source", p["text"]))
        rows.extend(after.get(ln, []))
    return rows


def build_rows(chapter, bgms, cfg, max_items=6, dedup_window=3):
    """调试用：纯文本重渲染（不保留改稿格式），返回扁平 rows。"""
    before, after, stats = build_plan(chapter, bgms, cfg, max_items, dedup_window)
    return rows_from_plan(chapter, before, after), stats


# ---------------------------------------------------------------------------
# 3.0 素材搜索地址：评审彩色块 / 评审框 / 成品 Word 三处共用的唯一真源
# ---------------------------------------------------------------------------
# 评审页 JS 从这里注入 MATSPEC，成品 Word 也从这里取标签与地址模板。
# 任何一处要改搜索站、改措辞，三处一起变，杜绝「评审框有两个地址、Word 只剩关键词」。
MATERIAL_LINK_SPEC = {
    "labels": ["🔍 搜素材（Freesound·CC0免费）", "（或爱给网·免费商用CC0）"],
    "freesound": "https://freesound.org/search/?q={q}&f=license:%22Creative+Commons+0%22",
    "aigei": "https://www.aigei.com/s?type=cc_music&q={q}&dim=commercial_2-commercial_cc0_47_un",
}

# 与 JS encodeURIComponent 一致的不转义字符集合，保证页面与 Word 的地址逐字相同。
_JS_URI_UNESCAPED = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.!~*'()")
HYPERLINK_REL_TYPE = ("http://schemas.openxmlformats.org/officeDocument/"
                      "2006/relationships/hyperlink")


def js_uri_encode(s):
    """Python 版 encodeURIComponent（按 UTF-8 字节百分号编码）。"""
    out = []
    for b in str(s).encode("utf-8"):
        c = chr(b)
        out.append(c if c in _JS_URI_UNESCAPED else "%%%02X" % b)
    return "".join(out)


def material_query(terms):
    """「｜推荐素材：…」的检索词精简为最具体的 1–2 个词（与评审页同口径）。"""
    first = terms.split("/")[0].strip()
    ws = [w for w in first.split(" ") if w]
    return " ".join(ws[-2:]) or first


def material_links(terms):
    """恒返回两个 (标签, 可点搜索地址)；页面与 Word 都调这一个口径。"""
    core = material_query(terms)
    q1 = js_uri_encode(core)
    q2 = q1.replace("%20", "+")
    return [(MATERIAL_LINK_SPEC["labels"][0],
             MATERIAL_LINK_SPEC["freesound"].replace("{q}", q1)),
            (MATERIAL_LINK_SPEC["labels"][1],
             MATERIAL_LINK_SPEC["aigei"].replace("{q}", q2))]


# 建议文本尾部的「书级基调说明」「系统来源自述」不展示给用户：
# 风格是用户自己选的，再强调一遍是多余；建议本来就能改，标「系统暂定 / 系统兜底」
# 也没意义。只在显示层剥，原始数据不动——review_harness.classify() 还靠
# 原文里的〔规则层配乐〕判来源与「音乐待你确认」分类，删了会改分类结果。
# 这段正则同时注入评审页 JS（MATSPEC.tail_note_re），页面与 Word 共用唯一真源。
_NOTE_WORDS = (r"(?:本书风格|本书基调|本书整体风格|全书基调|全书禁用|本书避用"
               r"|基调兜底|基调：|少用：|规则层配乐|系统暂定|系统兜底)")
TAIL_NOTE_PATTERN = (
    r"[（(][^）)]*" + _NOTE_WORDS + r"[^）)]*[）)]"
    r"|[〔\[][^〕\]]*" + _NOTE_WORDS + r"[^〕\]]*[〕\]]"
)
_TAIL_NOTE_RE = re.compile(TAIL_NOTE_PATTERN)

# 剩下的纯词汇归一：只作用在剥完尾注后仍可能存在的裸文本上，不新增任何说明。
_VOCAB_REPLACES = (
    ("｜找素材：", "｜推荐素材："),
    ("全书基调：", "本书整体风格："),
    ("全书禁用：", "本书避用："),
)
_REF_RE = re.compile(r"（参考：[^）]*）")
MATERIAL_RE = re.compile(r"｜(?:找素材|推荐素材)：([^（〔]+)")


def strip_tail_notes(text):
    """剥掉尾部书级基调 / 系统来源自述，正文里的（氛围·压抑）等括号不受影响。"""
    return _TAIL_NOTE_RE.sub("", str(text or ""))


def normalize_vocab(text):
    s = strip_tail_notes(text)
    for a, b in _VOCAB_REPLACES:
        s = s.replace(a, b)
    return _REF_RE.sub("", s)


# 单份文档内的外部地址登记表：url -> rId。以 migaoMat 前缀命名，避开改稿自带的
# rIdN（保真模式会原样复制改稿的 rels 部件，不能猜下一个编号）。
_LINK_RELS = {}


def _reset_link_rels():
    _LINK_RELS.clear()


def _rid_for(url):
    if url not in _LINK_RELS:
        _LINK_RELS[url] = "migaoMat%d" % (len(_LINK_RELS) + 1)
    return _LINK_RELS[url]


def _hyperlink_xml(label, url):
    rpr = ('<w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/>'
           '<w:sz w:val="21"/></w:rPr>')
    return ('<w:hyperlink r:id="%s" w:history="1">%s</w:hyperlink>'
            % (_rid_for(url), _run(label, rpr)))


def merge_hyperlink_rels(rels_xml, links=None):
    """把 _LINK_RELS 写进 word/_rels/document.xml.rels（External + 去重）。"""
    links = _LINK_RELS if links is None else links
    if not links:
        return rels_xml
    add = "".join(
        '<Relationship Id="%s" Type="%s" Target="%s" TargetMode="External"/>'
        % (rid, HYPERLINK_REL_TYPE, escape(url, {'"': "&quot;"}))
        for url, rid in links.items())
    if "</Relationships>" in rels_xml:
        return rels_xml.replace("</Relationships>", add + "</Relationships>", 1)
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/'
            'package/2006/relationships">' + add + "</Relationships>")


# ---------------------------------------------------------------------------
# 3. 建议段落的 OOXML（直接格式，不依赖 styles.xml 里未定义的样式）
# ---------------------------------------------------------------------------
def _run(text, rpr=""):
    t = escape(ILLEGAL_XML.sub("", text))
    return f'<w:r>{rpr}<w:t xml:space="preserve">{t}</w:t></w:r>'


def _prefix_run(label, who, colors):
    """正文段首的角色前缀 run：字色 + 底色，与画本同一个人同一个颜色。"""
    fg, bg = (colors or {}).get(who, ("333333", "F2F2F2"))
    rpr = ('<w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="24"/>'
           '<w:color w:val="%s"/><w:shd w:val="clear" w:color="auto" '
           'w:fill="%s"/></w:rPr>' % (fg, bg))
    return _run(label, rpr)


def _paragraph(kind, text, pre=None):
    if kind == "raw":
        # 已经拼好的 XML（章标题 + 本章角色清单表），原样落进正文
        return text
    if kind == "heading":
        ppr = '<w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
        return f"<w:p>{ppr}{_run(text)}</w:p>"
    if kind == "source":
        if pre:
            # 整段上色，与画本／完整改稿同一套：段落底纹 + 文字同色 + 前缀加粗。
            # 只给前缀上色时，一页十几句对白看不出谁在说（用户 12-03 的截图）。
            label, who, colors = pre
            fg, bg = (colors or {}).get(who, ("333333", "F2F2F2"))
            return role_render.flat_dialogue_p(text, label, fg, bg)
        return f"<w:p>{_run(text)}</w:p>"
    # 建议行：浅底纹 + 加粗彩色前缀
    # 单点音效蓝 / 场景搭建绿 / 音效组合橙 / 音乐紫 / 转场橙黄
    fills = {"sfx": "EDF3F8", "sfx_scene": "E2F0D9", "sfx_combo": "FCE4D6",
             "music": "F3EDF8", "transition": "FFF2CC"}
    colors = {"sfx": "1F4E79", "sfx_scene": "375623", "sfx_combo": "C55A11",
              "music": "7030A0", "transition": "9C6500"}
    fill, color = fills.get(kind, "EDF3F8"), colors.get(kind, "1F4E79")
    ppr = ('<w:pPr><w:shd w:val="clear" w:color="auto" w:fill="' + fill + '"/>'
           '<w:spacing w:before="60" w:after="60"/></w:pPr>')
    text = normalize_vocab(text)
    m = re.match(r"^(（[^）]+）：)(.*)$", text)
    prefix, rest = (m.group(1), m.group(2)) if m else (text, "")
    bold = f'<w:rPr><w:b/><w:color w:val="{color}"/><w:sz w:val="24"/></w:rPr>'
    plain = '<w:rPr><w:color w:val="333333"/><w:sz w:val="24"/></w:rPr>'
    # 「｜推荐素材：关键词」→ 两个真超链接；尾部书级基调 / 系统来源自述已在
    # normalize_vocab 里剥掉，与评审框、样章彩色块三处信息完全一致。
    # 超链接的 r:id 由 _LINK_RELS 登记，写包时补进 rels。
    body, pos = [], 0
    for hit in MATERIAL_RE.finditer(rest):
        body.append(_run(rest[pos:hit.start()], plain))
        body.append(_run("｜", plain))
        links = material_links(hit.group(1))
        body.append(_hyperlink_xml(*links[0]))
        body.append(_run(" ", plain))
        body.append(_hyperlink_xml(*links[1]))
        pos = hit.end()
    body.append(_run(rest[pos:], plain))
    return f"<w:p>{ppr}{_run(prefix, bold)}{''.join(body)}</w:p>"


# ---------------------------------------------------------------------------
# 4. 保真写出：在完整改稿的 document.xml 上按行号插入，其余字节原样保留
# ---------------------------------------------------------------------------
# 只匹配顶层关心的标签；\b 避免误匹配 w:pPr / w:tblPr / w:tblGrid
TOP_TAG_RE = re.compile(r"<(/?)(w:p|w:tbl|w:sectPr)\b[^>]*>")


def _body_nodes(inner):
    """返回 [(name, start, end, line)]，line 仅对顶层 w:p 递增，tbl 不占行号。

    与 parse_script_docx.load_script 的行号体系完全一致：表格不计数、章标题计数。
    """
    nodes, line = [], 0
    depth, start, cur = 0, None, None
    for m in TOP_TAG_RE.finditer(inner):
        closing = bool(m.group(1))
        name = m.group(2)
        selfclose = m.group(0).endswith("/>")
        if not closing and depth == 0:
            start, cur = m.start(), name
        if closing:
            depth -= 1
        elif not selfclose:
            depth += 1
        if depth == 0 and start is not None:
            if cur == "w:p":
                line += 1
            nodes.append((cur, start, m.end(), line if cur == "w:p" else None))
            start, cur = None, None
    return nodes


def compose_document_xml(xml, before, after,
                         chapter_line=None, next_chapter_line=None):
    """在改稿 document.xml 上插入建议段落，返回 (new_xml, base_xml, n_edit)。

    base_xml = 未插任何建议行时的改稿底本，供验收逐字节比对。
    chapter_line / next_chapter_line 给定时裁出单章样章（含该章角色表与 sectPr）。
    """
    _reset_link_rels()   # 每份文档单独登记外部搜索地址，避免串到上一份
    m = re.search(r"<w:body\s*>", xml)
    if not m:
        raise ValueError("改稿 document.xml 里找不到 <w:body>")
    b0, b1 = m.end(), xml.rfind("</w:body>")
    head, inner, tail = xml[:b0], xml[b0:b1], xml[b1:]

    nodes = _body_nodes(inner)
    starts = {n[3]: n[1] for n in nodes if n[0] == "w:p"}
    ends = {n[3]: n[2] for n in nodes if n[0] == "w:p"}
    sect = "".join(inner[n[1]:n[2]] for n in nodes if n[0] == "w:sectPr")

    if chapter_line is not None:
        cut0 = starts.get(chapter_line)
        if cut0 is None:
            raise ValueError(f"找不到章标题行 L{chapter_line}")
        # 画本把「本章角色分配表」放在章标题**之前**，样章必须一并保留；
        # 主书的表在标题之后，紧邻的前一个顶层节点不是表格，不受影响。
        idx = next((i for i, n in enumerate(nodes)
                    if n[0] == "w:p" and n[3] == chapter_line), None)
        if idx and nodes[idx - 1][0] == "w:tbl":
            cut0 = min(cut0, nodes[idx - 1][1])
        if next_chapter_line and next_chapter_line in starts:
            cut1 = starts[next_chapter_line]
            j = next((i for i, n in enumerate(nodes)
                      if n[0] == "w:p" and n[3] == next_chapter_line), None)
            # 画本下一章的角色表也在标题之前，不属于本章样章，须一并排除。
            if j and nodes[j - 1][0] == "w:tbl":
                cut1 = min(cut1, nodes[j - 1][1])
        else:
            cut1 = len(inner)
        inner_new, base = inner[cut0:cut1] + sect, cut0
    else:
        inner_new, base = inner, 0

    limit = base + len(inner_new)
    edits = {}   # 相对偏移 -> [(order, xml)]；order=0 的 after 排在 order=1 的 before 之前
    for ln, items in before.items():
        off = starts.get(ln)
        if off is None or not (base <= off < limit):
            continue
        edits.setdefault(off - base, []).append(
            (1, "".join(_paragraph(k, t) for k, t in items)))
    for ln, items in after.items():
        off = ends.get(ln)
        if off is None or not (base <= off <= limit):
            continue
        edits.setdefault(off - base, []).append(
            (0, "".join(_paragraph(k, t) for k, t in items)))

    buf, pos = [], 0
    for off in sorted(edits):
        if off > pos:
            buf.append(inner_new[pos:off])
        for _, snippet in sorted(edits[off], key=lambda x: x[0]):
            buf.append(snippet)
        pos = off
    buf.append(inner_new[pos:])
    new_xml = head + "".join(buf) + tail
    base_xml = head + inner_new + tail
    return new_xml, base_xml, len(edits)


def actor_maps(pdir):
    """{角色: 演员} 与 {角色: 性别}，出稿时把前缀写成【角色-演员-性别】。

    两个文件都是后补的台账（演员统筹定人、用户在表格里改性别），读不到就当
    没有——前缀退回【角色-性别】，也就是这一版之前的样子，绝不因此中断出稿。
    """
    actors, genders = {}, {}
    if not pdir:
        return actors, genders
    try:
        import actor_cast as AC
        import role_ledger as RL
        genders = RL.load_genders(pdir)
        result = {}
        p = os.path.join(pdir, "角色判定.json")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                result = json.load(f)
        _ac = AC.load(pdir)
        if _ac.get("assign"):
            actors = AC.expand(_ac["assign"], AC.cast_index(result),
                               aliases=AC.alias_table(pdir))
    except Exception:
        pass
    return actors, genders


def line_labels(pdir):
    """{行号: (角色, 是否OS)}：纯文本源没有前缀，靠角色判定补。

    宽松读取：旧版规则判的缓存里 pred / kind 都在，改一次演员不该逼用户重判。
    口径与画本一致（`role_render.owner_of`）：pred 没定就用 suggest，并剔掉身份词
    ——画本出稿前会把 suggest 补位成 pred，这里不跟上的话，那几章在画本里有角色表、
    有整段上色，标注稿却是一段裸文字（12-03 实测 4 章：112/153/220/249）。
    """
    out = {}
    if not pdir:
        return out
    p = os.path.join(pdir, "角色判定.json")
    if not os.path.exists(p):
        return out
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return out
    try:
        import role_assign as _RA
        idw = _RA._ident_words()
    except Exception:
        idw = set()
    for ch in (d.get("chapters") or {}).values():
        for ln, b in (ch.get("blocks") or {}).items():
            who = role_render.owner_of(b)
            # 不再按身份词过滤：画本照写「【大主教-男】」，标注稿却判成「待定」，
            # 同一句在两份成品里对不上（12-04 实测 47 行：银龙 23、大主教 19…）。
            # 两份成品必须同源同口径——画本有名字，标注稿就得是同一个名字。
            if who:
                out[str(ln)] = (who, (b or {}).get("kind") == "inner")
            elif (b or {}).get("kind") == "system":
                # 画本给系统面板挂【系统】（判定期 pred 常是空，靠 kind 认），
                # 标注稿少了这一条，同一段在两份成品里就一个有名字一个没名字
                # （12-04 实测 79 段）。系统面板也是要念的，不能裸着。
                out[str(ln)] = ("系统", False)
            elif ((b or {}).get("kind") in ("dialogue", "mixed", "inner",
                                           "speech_cont")
                  # 拟声词也是 dialogue（「啪！」「咔嚓——」），它没有发言人。
                  # 给它挂「待定」等于让配音去念拟声，还白占一个角色槽位
                  # （12-04：全书 128 个拟声块全被标成待定对白）。
                  and (b or {}).get("source") != "拟声"):
                # 判不出是谁，也绝不能让这一行退化成裸段落：标注稿里没有前缀，
                # 配音会把整句当成叙述直接漏掉（12-04 第 20 章实测）。
                # 这里给「待定」是**兜底**，真正的修法在判定层——判不出就该落
                # 一个待定指称（role_assign.pending_name），而不是留空。
                out[str(ln)] = ("待定", (b or {}).get("kind") == "inner")
    return out


def build_document_xml(script_path, before, after,
                       chapter_line=None, next_chapter_line=None,
                       actors=None, genders=None):
    """只读版：算出 (成品 xml, 底本 xml, 插入处数)，不写文件。"""
    with zipfile.ZipFile(script_path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    # 先改写再插建议行：底本（base_xml）与成品必须是同一份，否则验收比对会
    # 把「前缀多了一个演员名」当成保真度问题报出来。
    xml, _n = role_render.relabel_xml(xml, actors, genders)
    return compose_document_xml(xml, before, after, chapter_line, next_chapter_line)


def write_docx_from_script(script_path, out_path, before, after,
                           chapter_line=None, next_chapter_line=None,
                           actors=None, genders=None):
    """复制改稿全部部件，仅在 word/document.xml 指定行号前后插入建议段落。

    actors / genders 给定时，段首【德亚-男】一并改写成【德亚-张三-男】——
    音效标注稿的前缀过去直接沿用原稿，演员永远进不去。
    """
    zin = zipfile.ZipFile(script_path)
    xml = zin.read("word/document.xml").decode("utf-8")
    xml, n_label = role_render.relabel_xml(xml, actors, genders)
    new_xml, _, n_edit = compose_document_xml(
        xml, before, after, chapter_line, next_chapter_line)
    names = zin.namelist()
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/document.xml":
                data = new_xml.encode("utf-8")
            elif item.filename == "word/_rels/document.xml.rels" and _LINK_RELS:
                # 改稿自带的 rels 原样保留，只追加本次用到的外部搜索地址。
                data = merge_hyperlink_rels(data.decode("utf-8")).encode("utf-8")
            zout.writestr(item, data)
        if _LINK_RELS and "word/_rels/document.xml.rels" not in names:
            zout.writestr("word/_rels/document.xml.rels",
                          merge_hyperlink_rels("").encode("utf-8"))
    zin.close()
    write_docx_from_script.last_labels = n_label
    return n_edit


# ---------------------------------------------------------------------------
# 5. 调试用：纯文本重渲染（不保留改稿格式）
# ---------------------------------------------------------------------------
CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""

PKG_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:docDefaults>
<w:rPrDefault><w:rPr><w:rFonts w:ascii="微软雅黑" w:eastAsia="微软雅黑" w:hAnsi="微软雅黑" w:cs="微软雅黑"/><w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="200" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault>
</w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/>
<w:pPr><w:spacing w:after="200" w:line="276" w:lineRule="auto"/></w:pPr>
<w:rPr><w:rFonts w:ascii="微软雅黑" w:eastAsia="微软雅黑" w:hAnsi="微软雅黑"/><w:sz w:val="28"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>
<w:pPr><w:spacing w:before="360" w:after="240"/><w:outlineLvl w:val="0"/></w:pPr>
<w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>
</w:styles>"""

W_NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')


def write_docx_flat(rows, out_path):
    _reset_link_rels()
    # 行可以是 (kind, text)，也可以带第三个元素 (kind, text, 前缀)——前缀是
    # (标签, 角色名, 色表)，给纯文本源补【角色-演员-性别】用。
    body = "".join(_paragraph(r[0], r[1], r[2] if len(r) > 2 else None) for r in rows)
    sect = ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
            'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>')
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           f'<w:document {W_NS}><w:body>{body}{sect}</w:body></w:document>')
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES.encode("utf-8"))
        z.writestr("_rels/.rels", PKG_RELS.encode("utf-8"))
        z.writestr("word/_rels/document.xml.rels",
                   merge_hyperlink_rels(DOC_RELS).encode("utf-8"))
        z.writestr("word/styles.xml", STYLES.encode("utf-8"))
        z.writestr("word/document.xml", doc.encode("utf-8"))


# ---------------------------------------------------------------------------
def _pref_split(t):
    """「（音效）：脚步声。」→ ("（音效）：", "脚步声。")；无前缀返回 ("", t)。"""
    m = re.match(r"^(（[^）]{1,8}）：)", t)
    if m:
        return m.group(1), t[m.end():]
    return "", t


# 整行判定的前缀：这些行是一条完整指令（不是声音清单），摘词/改描述必须整条来。
# 「（音效止）」是场景长音效的收点；「（情绪音效）」「（情绪长音效）」「（全静默）」
# 这三类也都是完整指令：前者是用户旧项目补丁里已有的前缀（必须保留，删了历史补丁
# 会被按逗号拆坏），后两者是情绪长音效与全静默的执行说明——不登记的话，回写补丁
# 时会被当成「（音效）」的声音清单去拆逗号，把理由句拆成半截。
_WHOLE_LINE_PREF = ("（音乐起）", "（配乐）", "（音乐止）", "（音效止）",
                    "（情绪音效）", "（情绪长音效）", "（全静默）", "（转场）")


def _drop_terms(t, terms):
    """从一条建议里摘掉点名的那几种声音，同行并列的其他声音保留。

    「（音效）：脚步声，木门开合，门轴吱呀。」+ 词「脚步声」
      → 「（音效）：木门开合，门轴吱呀。」
    返回：改后的文本；整条都被摘空时返回 None。

    配乐／转场**不是声音清单**，是一条完整指令，按逗号拆会把
    「弦乐四重奏 + 混合管弦 + 失真吉他 + 大提琴（古典…）：有节拍的推进织体」
    里的乐器段当成一个「声」摘掉，剩下半句没主体的描述。这类一律整条判定。
    """
    pref, body = _pref_split(t)
    if pref.startswith(_WHOLE_LINE_PREF):
        return None if any(w in t for w in terms) else t
    m = re.search(r"（[^（）]*）。?$", body)
    tail = m.group(0) if m else ""
    core = (body[:m.start()] if m else body).rstrip("。")
    parts = [p for p in core.split("，") if p.strip()]
    kept = [p for p in parts if not any(w in p for w in terms)]
    if len(kept) == len(parts):
        return t                     # 没命中这一条
    if not kept:
        return None                  # 这一条整个没了
    out = pref + "，".join(kept)
    if tail:
        out += tail if tail.endswith("。") else tail + "。"
    else:
        out += "。"
    return out


def apply_patches(before, after, adds=None, excl=None, positions=None,
                  rewrites=None):
    """把评审反馈的四类补丁回灌到插入计划，返回统计。

    顺序：改位置 → 改描述 → 删除 → 新增。
    先改后删，避免"先删掉就定位不到"；新增放最后，避免新增条目被删除规则误伤。
    """
    stat = {"moved": 0, "rewritten": 0, "removed": 0, "added": 0}

    # 1) 改位置：只动备注里指名的那一行，按明确位移（±N 行 / 第 N 行）挪
    for p in (positions or []):
        trig = (p.get("trigger") or "").strip()
        delta, target = p.get("delta") or 0, p.get("target")
        src = p.get("line")
        if not trig or src is None or not (delta or target):
            continue
        for d in (before, after):
            items = [it for it in d.get(src, []) if trig in it[1]]
            if not items:
                continue
            d[src] = [it for it in d[src] if trig not in it[1]]
            if not d[src]:
                del d[src]
            dest = target or (src + delta)
            before.setdefault(dest, []).extend(items)
            stat["moved"] += len(items)

    # 2) 改描述：备注文字直接当新描述，保留「（音效）：」这类前缀
    #    两种落地方式，取决于这一行装了几个声：
    #    a) 单条音效行 → 整行替换（前缀保留）。
    #    b) 组合行／场景搭建行 → 与普通条目一致，**整句替换**（前缀保留）。
    #       组合行虽是「一次连续动作的叠加清单」，也不再只换点名的那个声；
    #       用户 11-13 拍板把这条与普通条目统一，见下方 _pref_split。
    #    scope=line 的那一行若已被并入组合行（正文变成 L106–L109 一条），
    #    按行号找不到独立条目 —— 解析组合行尾部的区间把它找回来，
    #    否则用户的处置会静默失效（2026-11-11 实测：脚步声略慢 少了一处）。
    def _combo_span(t):
        m = re.search(r"L(\d+)\s*[–—\-~]\s*L?(\d+)", t)
        return (int(m.group(1)), int(m.group(2))) if m else None

    for r in (rewrites or []):
        trig = (r.get("trigger") or "").strip()
        new = (r.get("new_text") or "").strip()
        if not trig or not new:
            continue
        scope = r.get("scope", "line")
        tgt = r.get("line")
        hit = False
        for d in (before, after):
            for ln in list(d):
                if scope != "all" and ln != tgt:
                    continue
                out = []
                for k, t in d[ln]:
                    if trig not in t:
                        out.append((k, t))
                        continue
                    # 所有条目一律「整句替换」：备注里的描述就是新的一整句，
                    # 类型前缀由 _pref_split 自动保留。组合/场景搭建类以前只替换
                    # trigger 那个词，与普通条目行为不一致，用户 11-13 拍板统一。
                    pref, _o = _pref_split(t)
                    out.append((k, pref + new))
                    stat["rewritten"] += 1
                    hit = True
                d[ln] = out
        if scope != "all" and not hit and tgt is not None:
            for d in (before, after):
                done = False
                for ln in list(d):
                    for i, (k, t) in enumerate(d[ln]):
                        span = _combo_span(t)
                        if span and span[0] <= tgt <= span[1] and trig in t:
                            pref, _o = _pref_split(t)
                            d[ln][i] = (k, pref + new)
                            stat["rewritten"] += 1
                            hit = done = True
                            break
                    if done:
                        break
                if done:
                    break
        if not hit:
            # 这一行原来的建议被组合行吞并了（连续动作合并，且叠加上限已满），
            # 用户的处置无处可落 —— 补一条独立行，保证处置一定生效。
            # 宁可多一条明确的行，也不能让用户的修改静默消失。
            if tgt is not None and scope != "all":
                pref = "（配乐）：" if (r.get("kind") == "music") else "（音效）："
                before.setdefault(tgt, []).append(("sfx", pref + new))
                stat["rewritten"] += 1
            else:
                print(f"  ⚠ 改描述未落地：L{tgt} {trig!r}（全书范围内没有对应建议）")

    # 3) 删除
    #    · propagate（备注写了「全文都不需要X」）→ 按词扫全书；
    #    · 单条（没写全局词）→ **只动用户点名那一行**。
    #      以前两条都扫全书：用户删一行的「身体跌倒」，全书同文本的都被删，
    #      删掉的量（一次 792 条）远远超过他自己的处置，成品会莫名为空。
    gterms, local = [], []
    for x in (excl or []):
        ts = [t for t in (x.get("terms") or []) if t]
        tg = (x.get("trigger") or "").strip()
        if x.get("propagate") and ts:
            for t in ts:
                if t not in gterms:
                    gterms.append(t)
        else:
            key = ts[0] if ts else tg
            if key:
                local.append((x.get("line"), key, x.get("kind") or ""))

    def _sweep(only_line, terms):
        n = 0
        for d in (before, after):
            for ln in ([only_line] if only_line is not None else list(d)):
                if ln not in d:
                    continue
                kept = []
                for k, t in d[ln]:
                    nt = _drop_terms(t, terms)
                    if nt is None:
                        n += 1                      # 整条被删
                    else:
                        if nt != t:
                            n += 1                  # 只摘掉其中一种声音
                        kept.append((k, nt))
                if kept:
                    d[ln] = kept
                else:
                    del d[ln]
        return n

    def _same_family(kind):
        if kind in ("sfx", "sfx_scene", "sfx_combo", "scene"):
            return ("sfx", "sfx_scene", "sfx_combo")
        return (kind,) if kind else ("sfx", "sfx_scene", "sfx_combo",
                                     "music", "transition")

    def _drop_by_kind(line, kind):
        """该行按文本对不上时，退一步：删掉同行同类的第一条。

        为什么要退这一步：用户是在**上一次**生成的评审页上点的删除，而建议文档
        重生成后同一行的措辞会变（模型换了判断），trigger 就再也对不上了。
        仍然只动他自己点名的那一行，绝不因为对不上就去全书扫——
        「删一条、全书同措辞的都没了」比「多留一条」严重得多。
        """
        fam = _same_family(kind)
        for d in (before, after):
            for k, t in d.get(line, []):
                if k in fam:
                    d[line] = [(kk, tt) for kk, tt in d[line] if (kk, tt) != (k, t)]
                    if not d[line]:
                        del d[line]
                    return 1
        return 0

    for line, term, kind in local:
        n = _sweep(line, [term])
        if n == 0 and line is not None:
            n = _drop_by_kind(line, kind)
        stat["removed"] += n
    if gterms:
        stat["removed"] += _sweep(None, gterms)

    # 4) 新增：评审页加进来的条目挂在该行之前
    for ad in (adds or []):
        ln, k, t = ad.get("line"), ad.get("kind"), ad.get("text")
        if ln is None or not k or not t:
            continue
        before.setdefault(ln, []).append((k, t))
        stat["added"] += 1
    return stat


def resolve_sfx(spec, card):
    """--sfx 取值 → 音效画像 dict / None（None = 不区分题材，旧行为）。

    off        不加题材规则，只有通用动作声（v4 及以前的行为）
    auto       有基调卡就用卡里的画像；没卡则不启用
    fantastic / hybrid / grounded   强制某一档（幻想要更多、写实要更少）
    more / less / cartoon          在卡的基础上手动上调／下调／转卡通
    """
    s = (spec or "auto").strip()
    if s in ("off", "none", "0"):
        return None
    if s == "auto":
        return tone_layer.sfx_for_card(card) if card else None
    if s in tone_layer.SFX_PROFILES:
        return tone_layer.sfx_for_card(card, key=s) if card else \
            tone_layer.sfx_profile_for(force_key=s)
    if s in ("more", "less", "cartoon"):
        return tone_layer.sfx_for_card(card, override=s) if card else \
            tone_layer.sfx_profile_for(override=s)
    raise SystemExit("未知的 --sfx 取值：%s（可用：auto/off/fantastic/hybrid/grounded/"
                     "more/less/cartoon）" % spec)


# 「导入新书 → 先选基调 → 可跳过 → 跳过才 auto」写下的选择文件。
# 桌面壳写到 exe 同级，style_picker 写到 proto 目录；两处都要能找到。
TONE_CHOICE_NAMES = ("我的基调选择.json", "style_choice.json")


def load_tone_choice(here, script_path):
    """返回 (选择 dict, 路径) 或 (None, None)；取最近一次且书名对得上的那份。"""
    dirs = [here,
            # 2026-11-14 目录收敛：外壳在 migao-sfx/shell/，旧的 _tooling/probe/shelltest 只作兼容
            os.path.join(here, "..", "shell",
                         "zig-out", "package", "win", "bin"),
            os.path.join(here, "..", "shell", "zig-out", "bin"),
            os.path.join(here, "..", "_tooling", "probe", "shelltest",
                         "zig-out", "package", "win", "bin")]
    book = os.path.splitext(os.path.basename(script_path))[0]
    best, best_path, best_m = None, None, -1
    for d in dirs:
        for name in TONE_CHOICE_NAMES:
            p = os.path.join(d, name)
            if not os.path.isfile(p):
                continue
            try:
                with open(p, encoding="utf-8") as f:
                    c = json.load(f)
            except Exception:
                continue
            b = (c.get("book") or "").strip()
            if b and b not in book and book not in b:
                continue  # 别的书的选择不串味
            m = os.path.getmtime(p)
            if m > best_m:
                best, best_path, best_m = c, p, m
    return best, best_path


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="在完整改稿上生成音效穿插稿 Word（不写死某本书）")
    ap.add_argument("--script", required=True, help="待渲染文稿（.docx/.doc/.odt/.txt/.md）；必须显式指定，不写死某本书")
    ap.add_argument("--roles", default=None, help="角色分配表 .md；缺省时按文稿位置就近解析")
    ap.add_argument("--md", default=None, help="配乐成品 md；本书无 0.6B 成品时可省略")
    ap.add_argument("--material", default=os.path.join(here, "sfx_material.json"))
    ap.add_argument("--out", default=os.path.join(here, "样章_第一章_穿插稿.docx"))
    ap.add_argument("--chapter", type=int, default=1, help="第几章（1 起）")
    ap.add_argument("--all", action="store_true", help="全书（默认只出样章）")
    ap.add_argument("--flat", action="store_true", help="调试：纯文本重渲染，不保留改稿格式")
    ap.add_argument("--no-bgm", action="store_true",
                    help="不插音乐行（跨书测试用：该书尚无 0.6B 配乐成品 md）")
    ap.add_argument("--max-items", type=int, default=6, help="单条音效行最多几个具体声")
    ap.add_argument("--dedup-window", type=int, default=3, help="N 行内同一声音不重复")
    ap.add_argument("--grade", default=None,
                    help="精度档位：simple/basic/advanced/full 或 简配/中配/精配/完整版")
    ap.add_argument("--combo-gap", type=int, default=4,
                    help="音效组合：连续动作的最大行间隔")
    ap.add_argument("--tone", default="off",
                    help="书级基调卡：off（默认，v4 原样）/ auto（按书名匹配）/ JSON 路径")
    ap.add_argument("--sfx", default="auto",
                    help="音效画像（类型决定特殊音效用量）：auto（默认，有基调卡就跟卡）/ "
                         "off（不区分题材，旧行为）/ fantastic / hybrid / grounded / "
                         "more / less / cartoon")
    ap.add_argument("--preview", type=int, default=0, help="打印前 N 行到 stdout")
    ap.add_argument("--additions", default=None,
                    help="用户新增建议补丁 JSON（apply_feedback 产出的 additions_patch.json），"
                         "把评审页里“在某行新增音效/音乐”的需求并入交付稿")
    ap.add_argument("--exclusions", default=None,
                    help="删除补丁 JSON（apply_feedback 产出的 exclusions_patch.json）："
                         "把评审页里“删除/全文都不需要X”的处置真正落到交付稿")
    ap.add_argument("--patch-dir", default=None,
                    help="反馈补丁目录（apply_feedback --patch-dir 的产出）："
                         "自动回灌 新增/删除/改位置/改描述 四类补丁，避免漏传")
    ap.add_argument("--feedback", default=None,
                    help="用户评审处置（我的处置.json）：出稿前按样章口味重套全书配乐风格，"
                         "不重跑模型；缺省不启用")
    ap.add_argument("--project", default=None,
                    help="项目目录（放演员分配.json / 角色性别.json / 角色判定.json）："
                         "给了就把段首前缀写成【角色-演员-性别】。缺省按 --md 所在目录认")
    a = ap.parse_args()

    # 2026-11-12 用户定：导入新书先让用户选基调，可以跳过；**只有跳过时**才回落 auto。
    # --tone 默认值仍是 off（不是无条件 auto）；只有选择文件明确写了 skip=true、
    # 且命令行没有显式 --tone 时，才自动按书名匹配 book_tone.json。
    tone_choice, tone_choice_path = load_tone_choice(here, a.script)
    if "--tone" not in sys.argv[1:] and tone_choice and tone_choice.get("skip"):
        a.tone = "auto"

    patch_dir = a.patch_dir

    gkey = precision.grade_key(a.grade) if a.grade else None
    tone_ctx = tone_layer.resolve_tone(a.tone, a.script)
    tone_name, tone_card = (tone_layer.tone_for_book(tone_ctx[0], a.script)
                            if tone_ctx else (None, None))
    sfx_profile = resolve_sfx(a.sfx, tone_card)
    data = load_script(a.script, a.roles)
    material = datafiles.load(a.material)          # 合并 <名>.local.json 的按书条目
    cfg = config_for(material, a.script, a.md)
    bgms, bgm_src = bgm_for_book(a.md, a.script, material, a.no_bgm)

    if a.feedback and os.path.exists(a.feedback):
        try:
            _fb = json.load(open(a.feedback, encoding="utf-8"))
        except Exception:
            _fb = None
        if _fb:
            _n, _p = apply_chapter1_style(bgms, _fb, data.get("chapters"))
            if _p:
                print(f"人工评审已同步：按你在样章指定的类型/风格，改了 {_n} 段配乐（全书其余章节），规则 {_p} 条")
    print("改稿 %s | %d 段 / %d 章 | 层级 %s | 配乐 %s %d 段 | 按书配置 %s | 档位 %s | 基调 %s" % (
        data['source'], data['total'], len(data['chapters']),
        data['level_source'], bgm_src, len(bgms),
        '命中' if cfg else '无',
        (precision.GRADES[gkey]['name'] if gkey else '未指定（v3 原样）'),
        tone_name or '未启用'))
    print("音效线索 出稿时规则检测（建议文档的音效表只作找声清单，不进成品）")
    if tone_choice:
        mode = "跳过 → auto（按书名匹配）" if tone_choice.get("skip") else "选了具体基调"
        print(f"基调选择 {mode} | 来源 {os.path.basename(tone_choice_path)} "
              f"| 本次出稿 --tone {a.tone}")
    # 配乐 md 的来源必须写在脸上：不写清文件名与时间，就会重演「界面新、数据旧」。
    if os.path.exists(a.md):
        import time as _t
        _mtime = _t.strftime("%Y-%m-%d %H:%M", _t.localtime(os.path.getmtime(a.md)))
        _gap = (os.path.getmtime(a.script) - os.path.getmtime(a.md)) / 60.0
        print(f"配乐来源 {os.path.basename(a.md)}（{_mtime} 生成）")
        if _gap > 30:
            print(f"⚠ 提醒：这份建议文档比书稿旧 {_gap/60:.1f} 小时。"
                  f"若规则或基调卡刚改过，请先重算建议文档再出稿。")
    if sfx_profile:
        print(f"音效画像 {tone_layer.sfx_summary(sfx_profile)}")
    elif tone_card and not tone_card.get("sfx") and not tone_card.get("_from_choice"):
        print("音效画像 未启用（这张基调卡是旧版，没记类型/基调，无法推断用量）。"
              "可加 --sfx fantastic|hybrid|grounded 直接指定，"
              "或回「音乐风格」页重选一次（会补上画像）。")

    if a.all:
        targets, idx = data["chapters"], None
    else:
        idx = a.chapter - 1
        targets = [data["chapters"][idx]]

    before, after, rows = {}, {}, []
    flat_plan = []   # --flat 的正文要等补丁回灌之后再排，否则用户的处置进不了成品
    # 同族配乐计数跨章累计：每章从零开始会让每章第一段同族音乐都拿到同一条描述，
    # 全书上千条配乐就会大面积重样（11-14 实测：同一句出现 84 次）。
    fam_seen = {}
    # 情绪长音效约 1/100 的配额跨章累计：整本书只建这一个 dict，逐章把同一个对象
    # 传进两条出稿链路（build_graded_plan / build_plan）→ scene_bed.beds。
    # 与 fam_seen 同一套路；两条链路共用它，避免各自从零算导致每章都冒出心跳。
    emotion_state = {"credit": 0.0, "used": 0}
    # 跨章场景延续（2026-12-03 用户口径）：本章开头与上一章结尾强连接时
    # （场景未变、情节延续），场景搭建必须一致。逐章把上章末场景带进来，
    # 末场景本身带转场标记的清零（主角已换地方，下章该重新搭）。
    scene_carry = {}
    # 判断层缓存：模型（在「判断」步骤里）对候选点做的取舍。
    # 出稿只读不调模型，所以仍是秒级；没有缓存就按规则结果出。
    _pdir = os.path.dirname(os.path.abspath(a.md)) if a.md else ""
    # 演员与性别：音效标注稿的前缀要跟画本一致（【角色-演员-性别】）。
    # --project 优先；没传就按 --md 所在目录（就是项目目录）认。
    _actors, _genders = actor_maps(a.project or _pdir)
    if _actors:
        print("对白前缀带演员：%d 个角色已指派，%d 个角色有性别"
              % (len(_actors), len(_genders)))
    elif _genders:
        print("对白前缀带性别：%d 个角色（还没有演员分配）" % len(_genders))
    _patch_dir = a.patch_dir or os.path.join(_pdir, "评审", "反馈补丁")
    _patches = judge.patches_from_dir(_patch_dir)
    # 人工选段标注：即使判断层没跑（模型离线），也要按标注撤掉人声音效。
    _anns = VA.load(_pdir) if _pdir else {"annotations": []}
    _levels, _result = {}, {}
    try:
        with open(os.path.join(_pdir, "角色判定.json"), encoding="utf-8") as _f:
            _result = json.load(_f)
        _levels = VA.levels_from_result(_result)
    except Exception:
        pass
    # 平排（纯文本源）要自己补前缀，配色与画本共用项目的色表，两边同一个人同色。
    # 只按「有没有演员/性别」取是不够的：章首角色清单表和对白整段上色都要色表，
    # 没指派演员时也得取（用户 12-03：画本有的表与上色，标注稿必须一样有）。
    _labels, _colors, _profiles = {}, {}, {}
    if a.flat and _pdir:
        _labels = line_labels(_pdir)
        try:
            import role_ledger as _RL
            _colors = role_render.color_map(_result, _RL.load(_pdir)) if _result else {}
        except Exception:
            _colors = {}
        try:
            import role_profile as _RP
            _profiles = (_RP.load(_pdir) or {}).get("roles") or {}
        except Exception:
            _profiles = {}
    _known = set(_actors) | set(_genders) | {v[0] for v in _labels.values()}
    try:
        import role_assign as _RA2
        _idw = _RA2._ident_words()
    except Exception:
        _idw = set()

    def _chapter_xml(no, ch):
        """章标题 + 本章角色清单表：与画本 flat_cast_table 同一套写法。"""
        x = role_render.flat_chapter_head(no, ch.get("title"))
        rec = (_result.get("chapters") or {}).get(ch.get("title")) or {}
        cast = {}
        for e in rec.get("cast") or []:
            if e.get("name"):
                cast.setdefault(e["name"], e)
        lines_of = {}
        for b in (rec.get("blocks") or {}).values():
            # 与对白前缀同一口径（pred → suggest、剔身份词），否则表的台词数
            # 会跟下面正文里打了前缀的行数对不上
            who = role_render.owner_of(b)
            if who and who not in _idw:
                lines_of[who] = lines_of.get(who, 0) + 1
        if lines_of:
            x += role_render.flat_cast_table(
                sorted(lines_of.items(), key=lambda kv: (-kv[1], kv[0])),
                cast=cast, colors=_colors, genders=_genders,
                actors=_actors, profiles=_profiles)
        return x
    _jhit = 0
    for ch in targets:
        # 章号按全书取（不是循环序号）：--chapter N 时 targets 只有一章，
        # 循环序号永远是 1，会把第 5 章读成第 1 章。判断缓存的 mood 也按它取。
        try:
            _no = data["chapters"].index(ch) + 1
        except ValueError:
            _no = 0
        # 带本章 carry 的 cfg 副本；原 cfg 全书共用，不能原地改。
        _cfg = sfx_events.scene_map.with_carry(cfg, scene_carry)
        # tone 传 None：让 judge 自己读项目基调卡，与生成缓存时的口径完全一致。
        # 传 tone_ctx 会让指纹对不上（它是 (tone_dict, card)，而缓存用 (名字, card)），
        # 结果就是缓存永远查不到、判断层等于没接（实测第二章音乐没被删）。
        # mood 必须与写侧一致：写缓存时 judge_chapter 带本章基调进指纹，
        # 出稿不带就永远 miss（判断层裁定静默失效）。只读失败静默降级。
        try:
            _mood = judge.get_mood(_pdir, _no) if _pdir else ""
        except Exception:
            _mood = ""
        _va = VA.for_chapter(_anns, ch.get("title"))
        _jv = judge.cached_verdict(_pdir, ch, None, _patches,
                                   gkey or "", mood=_mood,
                                   voice=VA.signature(_va)) if _pdir else None
        if _va:
            try:
                _vsc = sfx_events.detect_scenes(ch["paragraphs"], _cfg)
                _vev = sfx_events.detect_events(
                    ch["paragraphs"], ch.get("cast"), _cfg, scenes=_vsc,
                    sfx_families=tone_layer.sfx_families(sfx_profile))
                _jv = VA.apply_to_verdict(_jv, VA.drops(_va, _vev, _levels))
            except Exception:
                pass                      # 标注是优化项，绝不中断出稿
        if _jv:
            _jhit += 1
        # 逐章基调 → 场景长音效的氛围句。
        _mf = chapter_mood_family(_pdir, _no)
        # 次基调单独取：氛围层只跟主基调，音乐行的「暗流」标注才用它。
        _mn = chapter_mood_note(_pdir, _no)
        # 主基调的 feel：首条音乐段在段首没有情绪依据时用它定调。
        _mfl = chapter_mood_feel(_pdir, _no)
        if gkey:
            b, f, st = precision.build_graded_plan(
                ch, bgms, _cfg, gkey, combo_gap=a.combo_gap, max_items=a.max_items,
                tone=tone_ctx, sfx_profile=sfx_profile, fam_seen=fam_seen,
                judge_verdict=_jv, mood_family=_mf, emotion_state=emotion_state,
                mood_note=_mn, mood_feel=_mfl)
        else:
            b, f, st = build_plan(ch, bgms, _cfg, max_items=a.max_items,
                                  dedup_window=a.dedup_window, tone=tone_ctx,
                                  sfx_profile=sfx_profile, mood_family=_mf,
                                  judge_verdict=_jv, emotion_state=emotion_state,
                                  mood_note=_mn, mood_feel=_mfl)
        before.update(b)
        after.update(f)
        if gkey:
            quota = precision.check_quota(gkey, st, sfx_profile)
            bad = [k for k, v in quota.items() if k != "档位" and not v[2]]
            print(f"[{ch['title']} / {st.get('sfx_grade') or precision.GRADES[gkey]['name']}] "
                  f"场景搭建 {st['scene_builds']} 组 / 组合 {st['combo_sets']} 套"
                  f"（每套≥{st['combo_min_sounds']} 声）/ 音效 {st['sfx_lines']} 条 / "
                  f"音乐 {st['music_tracks']} 首（覆盖 {st['music_coverage']:.1%}）/ "
                  f"转场 {st['transitions']} / 正文 {st['source_lines']} 行 "
                  f"| 配额 {'全部达标' if not bad else '未达标：' + '、'.join(bad)}")
            if st.get("sfx_source_note"):
                print("  " + st["sfx_source_note"])
            if sfx_profile:
                tgt = st.get("sfx_ratio_target") or [0, 0]
                print(f"  交付稿音效 {st['sfx_special']}/{st['sfx_sounds']} 个为特殊音效"
                      f"（{st['sfx_special_ratio']:.0%}，画像基线 {tgt[0]:.0%}–{tgt[1]:.0%}，"
                      f"下限 {sfx_profile.get('special_floor', 0.05):.0%} 不可归零、单场戏可铺满；"
                      f"候选池 {st['sfx_cand_special']}/{st['sfx_cand_sounds']} = "
                      f"{st['sfx_cand_ratio']:.0%}，题材族 "
                      f"{'／'.join(st.get('sfx_families') or []) or '无'}）")
                subs = st.get("sfx_narrative_subs") or {}
                if subs:
                    order = ["transition", "inner", "crowd", "emotion", "other"]
                    txt = "／".join(
                        "%s %d" % (sfx_events.NARRATIVE_SUBS.get(k, {}).get("label", "其他"),
                                   subs[k]) for k in order if subs.get(k))
                    print(f"  叙事类拆分（找声用）：{txt}")
                sug = st.get("sfx_suggest_lines") or 0
                if sug:
                    diff = st["sfx_lines"] - sug
                    # 精配／完整版＝全量候选（sfx_target 为 None 或 unlimited），
                    # 只提示「还能挖多少」，不判「偏少」——裁不裁是后期的事
                    nodef = precision.GRADES[gkey] if gkey else {}
                    unlimited = bool(nodef.get("unlimited")) or nodef.get("sfx_target") is None
                    if unlimited:
                        # 精配／完整版是全量候选起点，只提示「还能挖多少」，不判「偏少」
                        tip = ("正文里还有约 %d 处可挖的发声动作（不强制，取舍在你）" % -diff
                               if diff < -max(2, sug // 4) else "覆盖已足够")
                    elif diff < -max(2, sug // 4):
                        # 简配／中配是「按档交付」：条数由用户选的精度拍板，
                        # 画像建议（类型默认密度 18 条/百行）只是参考。
                        # 拿画像判「偏少」，等于用户主动选了简配还被告知少给 22 条——这是误导。
                        _lo, _hi = nodef.get("sfx_lines", (None, None))
                        cap = ("%d 条" % _lo) if _hi is None else ("%d–%d 条" % (_lo, _hi))
                        tip = ("按「%s」配额交付（%s）：正文另有约 %d 处可挖，"
                               "想更密就上调制作精度" % (precision.grade_short(gkey), cap, -diff))
                    else:
                        tip = ("条数合适" if abs(diff) <= max(2, sug // 4)
                               else "偏多 %d 条：可按画像删掉最弱的几处" % diff)
                    print(f"  按画像建议 {sug} 条（{sfx_profile.get('lines_per_100')} 条/百行），"
                          f"当前 {st['sfx_lines']} 条 → {tip}")
                advice = precision.sfx_trim_advice(b, sfx_profile)
                if advice:
                    shown = "；".join("L%d 舍「%s」" % (ln, s) for ln, s in advice[:6])
                    tail = "（共 %d 处）" % len(advice) if len(advice) > 6 else ""
                    print(f"  可执行的减法：{shown}{tail}")
                elif st["sfx_special_ratio"] < tgt[0] - 0.05:
                    print("  注：正文本身的特殊动作就少，画像是上限不是指标——"
                          "想更满只能后期叠设计层，别凭空造声。")
        else:
            print(f"[{ch['title']}] 事件行 {st['event_lines']} / 场景 {st['scenes']} "
                  f"/ 转场 {st['transitions']} / 配乐段 {st['bgm_segments']} "
                  f"/ 音效行 {st['sfx_lines']} / 音乐行 {st['music_lines']} "
                  f"/ 正文 {st['source_lines']} 行")
        # 末场景 → 下一章的 carry。judge_verdict 可能删过场景，但场景表本身
        # 由 detect_scenes 定，重算一次即可（纯规则、无副作用）。
        try:
            scene_carry = sfx_events.scene_map.carry_from(
                sfx_events.detect_scenes(ch["paragraphs"], _cfg))
        except Exception:
            scene_carry = {}
        if a.flat:
            flat_plan.append(ch)   # 只记章节；正文用回灌后的 before/after 重排

    # 四类补丁一次性回灌（少传一个参数就会漏掉一种处置，所以推荐 --patch-dir）
    def _load(fname, explicit=None):
        if explicit:
            return json.load(open(explicit, encoding="utf-8"))
        if patch_dir:
            p = os.path.join(patch_dir, fname)
            if os.path.exists(p):
                return json.load(open(p, encoding="utf-8"))
        return None

    adds = _load("additions_patch.json", a.additions)
    excl = _load("exclusions_patch.json", a.exclusions)
    pos = _load("position_fixes.json")
    rew = _load("tone_overrides.json")
    if any(x for x in (adds, excl, pos, rew)):
        st2 = apply_patches(before, after, adds, excl, pos, rew)
        print(f"已回灌反馈补丁：新增 {st2['added']} / 删除 {st2['removed']} / "
              f"改位置 {st2['moved']} / 改描述 {st2['rewritten']}")
        if st2["removed"]:
            print("  ⚠ 上方配额按删除前统计；若因此不达档，需调高 --grade 或补别处音效")

    if a.flat:
        # 顺序在这里才定：before/after 已经被 apply_patches 改过，
        # 提前排好的 rows 会让「新增/删除/改位置」全部静默失效（11-13 实测）。
        # 用合并后的 before/after 重排：apply_patches 可能整条替换，子 dict 未必同步
        for _ch in flat_plan:
            # 章标题 + 本章角色清单表：与画本同一套（用户 12-03 点名要「章节后是角色表格」）
            _i = data["chapters"].index(_ch) + 1
            rows.append(("raw", _chapter_xml(_i, _ch)))
            # 纯文本源本身没有【角色】前缀，画本那套是引擎补的。这里照同一份
            # 判定补上，配音拿到的标注稿才会和画本一样看得出「谁、谁配的」。
            for p in _ch["paragraphs"]:
                ln = p["line"]
                rows.extend(before.get(ln, []))
                if p["text"].strip():
                    text = role_render.relabel_text(p["text"], _actors, _genders)
                    hit = _labels.get(str(ln))
                    pre = None
                    # 原稿自带前缀的段落不再补一条；认前缀只看「方括号里第一个词
                    # 是不是已知角色」——系统提示也写成【…】，不能一律当成前缀。
                    head = text.lstrip()
                    already = False
                    if head.startswith("【"):
                        e = head.find("】")
                        if 0 < e <= 40:
                            already = head[1:e].split("-")[0].strip() in _known
                    if hit and not already:
                        who, is_os = hit
                        pre = (role_render.label_of(who, _actors.get(who),
                                                    _genders.get(who), is_os),
                               who, _colors)
                    rows.append(("source", text, pre) if pre else ("source", text))
                rows.extend(after.get(ln, []))
        write_docx_flat(rows, a.out)
        total = len(rows)
        print(f"[调试模式 --flat] 已生成：{a.out}（{total} 段，改稿格式未保留）")
    else:
        if a.all:
            cl = ncl = None
        else:
            cl = targets[0]["line"]
            nxt = data["chapters"][idx + 1]["line"] if idx + 1 < len(data["chapters"]) else None
            ncl = nxt
        n_edit = write_docx_from_script(a.script, a.out, before, after, cl, ncl,
                                        actors=_actors, genders=_genders)
        n_lab = getattr(write_docx_from_script, "last_labels", 0)
        print(f"[保真模式] 已生成：{a.out}（插入 {n_edit} 处；"
              f"改稿全部部件/角色表/对白前缀/原格式原样保留"
              + (f"；对白前缀改写 {n_lab} 处带上演员" if n_lab else "") + "）")

    print(f"文件大小 {os.path.getsize(a.out) / 1024:.0f} KB")
    if a.preview:
        print("--- 预览（按行号列出插入计划）---")
        for ln in sorted(set(before) | set(after))[:a.preview]:
            for k, t in before.get(ln, []):
                print(f"  L{ln:<4} ↑ {k:<10} {t[:100]}")
            for k, t in after.get(ln, []):
                print(f"  L{ln:<4} ↓ {k:<10} {t[:100]}")


if __name__ == "__main__":
    main()
