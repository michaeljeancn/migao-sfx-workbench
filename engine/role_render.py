#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""画本与全书角色表：把角色判定结果写回原稿副本，原稿永远只读。

画本 = 原稿逐字不变，只在每个对白块前插入【角色-性别(-OS)】着色前缀；
角色表 = CSV，与画本同源（台词数/出场章数从同一份判定结果统计）。

原文里的错字（同字换位／同音异写）改成什么、为什么改，不写进正文，只贴 Word
批注（docx_comment）——用户自己决定要不要改回来。

配色按角色名稳定派生，不写死书名、不写死角色；深浅两套底色都保证字可读。
"""
import colorsys
import copy
import os
import re
import zipfile
from xml.sax.saxutils import escape, unescape

import docx_comment as DC

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def role_hue(name):
    """角色名 → 色相。djb2，和页面 castColor 同一套，两边算出来才是同一个颜色。"""
    h = 0
    for ch in str(name):
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return h % 360


def _hsl_hex(hdeg, sat, light):
    r, g, b = colorsys.hls_to_rgb((hdeg % 360) / 360.0, light, sat)
    return "%02X%02X%02X" % (int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))


_LABEL_RE = re.compile(r"^\s*【([^】]{1,60})】")


def parse_label(s):
    """【德亚-男】【德亚-张三-男-OS】→ (德亚, 男)。

    原稿里的角色前缀是性别的现成真值：判定缓存里 gender 长期是空的，但用户
    手上这份稿子每一句都写着 -男/-女。拿它当证据比让模型猜准得多。
    """
    m = _LABEL_RE.match(str(s or ""))
    if not m:
        return "", ""
    parts = m.group(1).split("-")
    name = (parts[0] or "").strip()
    g = ""
    for p in parts[1:]:
        p = p.strip()
        if p in ("男", "女"):
            g = p
    return name, g


def scan_genders(data):
    """从原稿段落前缀里投票出「角色 → 性别」，只收有性别的。"""
    votes = {}
    for ch in (data or {}).get("chapters") or []:
        for p in ch.get("paragraphs") or []:
            name, g = parse_label(p.get("text") or p.get("clean") or "")
            if name and g:
                votes.setdefault(name, {}).setdefault(g, 0)
                votes[name][g] += 1
    out = {}
    for name, cnt in votes.items():
        out[name] = sorted(cnt.items(), key=lambda kv: -kv[1])[0][0]
    return out


def scan_genders_docx(path):
    """docx 原稿里扫性别：段落内跨 run 的【德亚-男】拼起来再认。"""
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8")
    except Exception:
        return {}
    paras = []
    for seg in re.split(r"</w:p>", xml):
        t = "".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", seg, re.S))
        if t:
            paras.append({"text": t})
    return scan_genders({"chapters": [{"paragraphs": paras}]})


# ---- 角色配色：60 色相 × 5 底纹 × 4 字色 = 1200 个槽 ----------------------
# 以前是 h % 360 直接取色，色相连续，233 个角色里相邻色相差 0° 的一大把
# （实测 232 对间隔 <10°），一页里几个人同时说话根本分不出来。现在色相按 6°
# 量化，同色相再分五层底纹、每层四种字色深浅——三个维度正交，槽位才够大书用。
# 每个槽都验过对比度（WCAG ≥ 4.6:1）：用户要的是"颜色多"，但前提是字看得清，
# 所以黄色相会被压暗成橄榄色——不压到那一步，浅底上的黄字根本读不了。
# 6° 一档共 60 个色相：前 40 名角色（按台词数）要一人一个色相，45 档勉强够。
# 用户 12-04：「前 40 个角色，颜色不能一样」。
# 容量：60 × 5 × 4 = 1200 槽。用户 12-04：「超过 180 个角色的书很多，这本书
# 体量已经很小了」——有声书 300~500 人有台词很常见，按千级备料；真用光了再
# 退化成"复用底色、另配字色"，绝不落灰。
# ---- 角色配色：40 色相 × 4 字色 × 5 底纹 = 800 格固定表 --------------------
# 用户 12-04：「固定排列，40 个颜色之后就更换字色，这样更简单，不需要计算」。
# 所以这里不再按名字算哈希、也不再比较颜色之间的距离，只维护一张固定序列：
# 先把 40 个颜色发完，再把同一批颜色换一档更深的字色发第二轮；四层字色用完，
# 换下一层底纹重来。第 n 名优先拿第 n 格，只有"同一章里已经有这个颜色"时顺延一格。
# 色相顺序为什么长这样：前 20 个每隔 18° 一个（0,18,…,342），第 21-40 个填在
# 中间（9,27,…,351）。前 20 名是主要角色，两两至少隔 18°——8° 的「紫 vs 紫」
# 并排都分不出，18° 才够看；后 20 个填缝，只影响第 21-40 名。
# 每格都验过对比度（WCAG ≥ 4.6:1）：用户要"颜色多"，但前提是字看得清，所以
# 黄色相会被压暗成橄榄色——不压到那一步，浅底上的黄字根本读不了。
_HUES = tuple(range(0, 360, 18)) + tuple(range(9, 360, 18))      # 40 个
_TOP_UNIQUE = 40        # 前 40 名：一格一人，色相互不相同
_TIERS = ((0.945, 0.50), (0.905, 0.52), (0.865, 0.54), (0.825, 0.56),
          (0.790, 0.58))
_FG_VARS = 4            # 同一底色配四种深字色：一轮发完换字色
_FG_SAT = 0.72
_MIN_CONTRAST = 4.6
_FG_SAT = 0.72
_MIN_CONTRAST = 4.6


def _srgb_lin(v):
    v = v / 255.0
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _lum(hx):
    r, g, b = (int(hx[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _srgb_lin(r) + 0.7152 * _srgb_lin(g) + 0.0722 * _srgb_lin(b)


def contrast_ratio(a, b):
    """WCAG 对比度。正文字号（四号）按 AA 要 4.5 以上。"""
    la, lb = _lum(a), _lum(b)
    if la < lb:
        la, lb = lb, la
    return (la + 0.05) / (lb + 0.05)


def _hex_hue(hx):
    try:
        r, g, b = (int(hx[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
        return colorsys.rgb_to_hls(r, g, b)[0] * 360
    except Exception:
        return 0.0


_SLOTS = None


def _slots():
    """固定排列表：[(色相, 档位, 字色, 底色)]，共 40 × 4 × 5 = 800 格。

    顺序就是用户要的：40 个颜色发完，换一档字色再来一轮；四层字色发完，换下
    一层底纹重来。不做任何距离计算，第 n 名查第 n 格即可。
    """
    global _SLOTS
    if _SLOTS is not None:
        return _SLOTS
    out, seen = [], set()
    for t, (bgl, bgs) in enumerate(_TIERS):
        shades = [(h, _hsl_hex(h, bgs, bgl)) for h in _HUES]
        for v in range(_FG_VARS):
            for h, bg in shades:
                # 起点按档位、字色层递减，再逐级压深直到对比度达标
                light, fg = 0.34 - 0.025 * t - 0.045 * v, None
                while light >= 0.06:
                    cand = _hsl_hex(h, _FG_SAT, light)
                    if cand not in seen and contrast_ratio(cand, bg) >= _MIN_CONTRAST:
                        fg = cand
                        break
                    light -= 0.01
                if fg is None:      # 理论上不会发生；真要发生就跳过这一格
                    continue
                seen.add(fg)
                out.append((h, t, fg, bg))
    _SLOTS = tuple(out)
    return _SLOTS
def _reuse_color(used_fg):
    """槽位真用光（千人以上的书）才走到这里：复用已有底色，另配一个没被用过
    的深字色。绝不返回灰色——那是把角色从"难分辨"降级成"完全没标"。"""
    for h, _t, _fg, bg in _slots():
        for light in range(40, 4, -1):
            cand = _hsl_hex(h, _FG_SAT, light / 100.0)
            if cand not in used_fg and contrast_ratio(cand, bg) >= _MIN_CONTRAST:
                return cand, bg
    return "333333", "F2F2F2"


def make_color(name):
    """(字色, 底色)：按名字取一个固定槽位，浅底 + 同色系深字。"""
    h = role_hue(name)
    hi = min(_HUES, key=lambda x: abs(((x - h) + 180) % 360 - 180))
    for slot in _slots():
        if slot[0] == hi and slot[1] == 0:
            return slot[2], slot[3]
    return _slots()[0][2], _slots()[0][3]



def _cast_graph(result):
    """(全部角色, 台词数, 共现表)：同章有台词的人算见过面。"""
    counts, groups = {}, []
    for ch in (result.get("chapters") or {}).values():
        roles = set()
        for b in (ch.get("blocks") or {}).values():
            p = str((b or {}).get("pred") or "").strip()
            if p and p != "未定":
                counts[p] = counts.get(p, 0) + 1
                roles.add(p)
        if roles:
            groups.append(roles)
    cooc = {}
    for roles in groups:
        for a in roles:
            cooc.setdefault(a, set()).update(roles - {a})
    return set(counts), counts, cooc


def _pick_slots(todo, counts, cooc, have, taken):
    """按名次取固定色序：第 n 名优先拿第 n 格，同章撞色才顺延一格。

    前 40 名各自独占一格、色相互不相同（前 20 名间隔 18°）；第 41 名起重新
    从第一个颜色开始，只是换一档更深的字色——这样五百人的书也只用几十种颜色，
    页面上不会像打翻的调色盘（用户 12-04：「其他角色就算是配色复用，往往也
    不会有��少次出场」）。
    """
    slots = _slots()
    everyone = set(todo) | set(have)
    rank = {n: i for i, n in enumerate(
        sorted(everyone, key=lambda n: (-counts.get(n, 0), n)))}
    n_slot = len(slots)
    for name in sorted(todo, key=lambda n: (-counts.get(n, 0), n)):
        nb = {(have[m][0], have[m][1]) for m in cooc.get(name, ()) if m in have}
        start = rank.get(name, 0) % n_slot
        pick = None
        for k in range(n_slot):
            i = (start + k) % n_slot
            if rank[name] < _TOP_UNIQUE and i in taken:
                continue        # 前 40 名一格一人，不和别人共用
            if (slots[i][2], slots[i][3]) in nb:
                continue        # 同一章里已经有人是这个颜色了，顺延
            pick = i
            break
        if pick is None:        # 800 格都被同章占满（真实书不会发生）
            have[name] = _reuse_color({c[0] for c in have.values()})
            continue
        h, t, fg, bg = slots[pick]
        if rank[name] < _TOP_UNIQUE:
            taken[pick] = name
        have[name] = (fg, bg)
def assign_colors(result):
    """按"同章不同色"重排全表：{角色: (字色, 底色)}。"""
    names, counts, cooc = _cast_graph(result)
    have, taken = {}, {}
    _pick_slots(names, counts, cooc, have, taken)
    return have


def color_map(result, saved=None):
    """{角色名: (字色HEX, 底色HEX)}，同名全书一致。

    saved 是项目里的色表（{角色: {fg,bg}}）：有就沿用。颜色按名字派生的话，
    用户在页面里改一次名，全书这个人的底色就全跳了——所以第一次生成后存下来，
    以后改名、重出都认这份。调用方用 `set(colors) - set(saved)` 拿新增项写回。

    新出现的名字不再按哈希硬塞（那样容易和已有的撞），而是挑一个离"同章
    出现过的人"最远的空槽：页面上并排的两个人颜色一定是分开的。
    """
    saved = saved or {}
    names, counts, cooc = _cast_graph(result)
    out, taken, fg2i = {}, {}, {s[2]: i for i, s in enumerate(_slots())}
    for name in sorted(names):
        s = saved.get(name)
        if isinstance(s, dict) and s.get("fg") and s.get("bg"):
            out[name] = (str(s["fg"]).upper(), str(s["bg"]).upper())
            i = fg2i.get(out[name][0])
            if i is not None:
                taken.setdefault(i, name)
    todo = [n for n in names if n not in out]
    if todo:
        _pick_slots(todo, counts, cooc, out, taken)
    return out


def label_of(who, actor, gender, is_os):
    """【角色-演员-性别-OS】，空的那段整段省掉。

    用户 2026-11-30 定的写法：演员是配音统筹后补的，没定演员就是【德亚-男】，
    没定性别就不带性别——不拿演员的字去猜，也不填占位符。
    """
    parts = [str(who)]
    if actor:
        parts.append(str(actor))
    if gender:
        parts.append(str(gender))
    if is_os:
        parts.append("OS")
    return "【%s】" % "-".join(parts)


def _co_of(b, who):
    """主说话人之外的 co_speakers（去重、跳过未定/系统/与主说话人相同的）。"""
    out = []
    if not isinstance(b, dict):
        return out
    for c in b.get("co_speakers") or []:
        c = str(c or "").strip()
        if c and c not in out and c != who and c not in ("未定", "待定", "系统"):
            out.append(c)
    return out


def heads_of(label0, who, co, colors, cast=None, actors=None, genders=None,
             is_os=False):
    """多前缀：主前缀 + 每个 co_speaker 一条，返回 [(标签, 配色)]。

    主前缀原样沿用调用方算好的 label0；co 的标签按同一套 label_of 规则补，
    配色用各自的角色色（同一角色在整本书里颜色不变）。
    """
    out = [(label0, (colors or {}).get(who, ("333333", "F2F2F2")))]
    for c in co or []:
        ce = (cast or {}).get(c) or {}
        lab = label_of(c, (actors or {}).get(c) or ce.get("actor"),
                       (genders or {}).get(c) or _gender_of(ce), is_os)
        out.append((lab, (colors or {}).get(c, ("333333", "F2F2F2"))))
    return out


# ---- 已有成品的前缀改写 ------------------------------------------------
# 音效标注稿不是这里生成的（render_docx 在原稿上插建议行，前缀来自原稿本身），
# 所以用户补了演员之后，它得单独改。用同一套 label_of，两份成品的写法才不会分家。
_WT_RE = re.compile(r"(<w:t(?![^>]*/>)[^>]*>)(.*?)(</w:t>)", re.S)


def _split_label(head):
    """'【德亚-张三-男-OS】' → (角色, 演员, 性别, 是否OS, 右括号下标)。

    返回 None 表示这不是角色前缀（比如【】系统面板提示——角色名是空的）。
    """
    if not str(head or "").startswith("【"):
        return None
    end = head.find("】")
    if end < 0 or end > 40:
        return None
    parts = [x.strip() for x in head[1:end].split("-")]
    who = parts[0]
    if not who:
        return None
    actor, gender, is_os = "", "", False
    for p in parts[1:]:
        if p in ("男", "女"):
            gender = p
        elif p.upper() == "OS":
            is_os = True
        elif p:
            actor = p
    return who, actor, gender, is_os, end


# 句中前缀用整段扫描，和段首那个 _LABEL_RE 不是一回事。**不能同名**：
# 同名会把这个名额被覆盖掉，parse_label() 拿到的正则没有捕获组，
# m.group(1) 直接抛 IndexError，scan_genders() 一进就炸（v0.9.7 起潜伏）。
_LABEL_INLINE_RE = re.compile(r"【[^【】]{1,40}】")


def _label_reps(text, actors, genders):
    """整段里所有角色前缀的改写清单 [(起, 止, 新前缀)]。

    从前只认段首，句中「他点头道：【德亚-男】“…”」永远改不到——音效标注稿
    整段贴着叙述，陆陆续续攒下 1934 处只带性别的前缀，用户看到的就是
    「画本有演员、音效稿没有」。这里按整段找，位置由调用方落回 run。
    """
    reps = []
    for m in _LABEL_INLINE_RE.finditer(text):
        got = _split_label(m.group(0))
        if not got:
            continue
        who, actor0, gender0, is_os, end = got
        actor = (actors or {}).get(who) or actor0
        gender = (genders or {}).get(who) or gender0
        label = label_of(who, actor, gender, is_os)
        if label == m.group(0):
            continue
        reps.append((m.start(), m.start() + end + 1, label))
    return reps


def relabel_text(text, actors=None, genders=None):
    """纯文本段落：把【…】角色前缀换成带演员的写法，认出角色的才动。"""
    s = str(text or "")
    reps = _label_reps(s, actors, genders)
    if not reps:
        return s
    out, pos = [], 0
    for s0, s1, label in reps:
        out.append(s[pos:s0])
        out.append(label)
        pos = s1
    out.append(s[pos:])
    return "".join(out)


def _relabel_seg(seg, actors, genders):
    """段内所有【…】前缀按 run 逐段替换成带演员的写法。

    前缀常被 Word 拆成两三个 run（【甲 / -男】），所以按字符区间落回各 run，
    只抠掉旧前缀、在新前缀的首个字符位置写回，run 的字体/底色一个字节不动。
    整段切分而不是只看段首：句中的对白前缀同样要跟上（音效标注稿就是这么写的）。
    """
    runs = list(_WT_RE.finditer(seg))
    if not runs:
        return seg, 0
    text = "".join(m.group(2) for m in runs)
    reps = _label_reps(text, actors, genders)
    if not reps:
        return seg, 0
    texts, cur, ri = [], 0, 0
    for m in runs:
        t = m.group(2)
        a, b = cur, cur + len(t)
        cur = b
        piece, pos = [], a
        while pos < b:
            while ri < len(reps) and reps[ri][1] <= pos:
                ri += 1          # 这一段旧前缀已经整个抠完
            if ri >= len(reps) or reps[ri][0] >= b:
                piece.append(t[pos - a:b - a])
                break            # 本 run 剩下的都是正文
            r0, r1, lab = reps[ri]
            if r0 > pos:
                piece.append(t[pos - a:r0 - a])
                pos = r0
                continue
            if pos == r0:
                piece.append(escape(lab))   # 旧前缀起点：换成新写法
            pos = min(r1, b)                # 跳过旧前缀（可能跨到下一个 run）
        texts.append("".join(piece))
    buf, last = [], 0
    for i, m in enumerate(runs):
        buf.append(seg[last:m.start(2)])
        buf.append(texts[i])
        last = m.end(2)
    buf.append(seg[last:])
    return "".join(buf), len(reps)


def relabel_xml(xml, actors=None, genders=None):
    """document.xml 里每个段落开头的【…】改成带演员的写法，返回 (新xml, 改了几处)。

    按 </w:p> 切段而不是整体扫：前缀只可能出现在段首，切段后拼 w:t 文本，
    跨 run 也能认全；run 的字色、底色、字体属性一个字节都不动。
    """
    if not actors and not genders:
        return xml, 0
    out, pos, n = [], 0, 0
    for m in re.finditer(r"</w:p>", xml):
        seg = xml[pos:m.end()]
        new, hit = _relabel_seg(seg, actors, genders)
        out.append(new)
        n += hit
        pos = m.end()
    out.append(xml[pos:])
    return "".join(out), n


def office_lock_paths(path):
    """Word/WPS/LibreOffice 打开文档时可能留在同目录的锁文件。

    Word 对长文件名会把前两个字换成 `~$`（实测：「我就是大灾变！…」→
    「~$是大灾变！…」），所以原样和去头两字两种都要查；LibreOffice 用
    `.~lock.<文件名>#`。同步前查到任何一个，就先让用户关文档。
    """
    d = os.path.dirname(path)
    b = os.path.basename(path)
    out = [os.path.join(d, "~$" + b)]
    if len(b) > 1:
        out.append(os.path.join(d, "~$" + b[1:]))
    if len(b) > 2:
        out.append(os.path.join(d, "~$" + b[2:]))
    out.append(os.path.join(d, ".~lock." + b + "#"))
    return out


def office_locked(path):
    """返回这份文稿现存的锁文件列表；空列表表示没发现它被打开。"""
    return [p for p in office_lock_paths(path) if os.path.exists(p)]


_TBL_RE = re.compile(r"<w:tbl\b.*?</w:tbl>", re.S)
_TR_RE = re.compile(r"<w:tr\b.*?</w:tr>", re.S)
_TC_RE = re.compile(r"<w:tc\b.*?</w:tc>", re.S)
_WT_RE = re.compile(r"(<w:t(?:\s[^>]*)?>)(.*?)(</w:t>)", re.S)


def _cell_text(cell):
    return unescape("".join(m.group(2) for m in _WT_RE.finditer(cell))).strip()


def _set_cell_text(cell, value):
    """只改单元格里的文字，保留 run/段落格式；多段 w:t 时其余清空。

    文字已经是目标值就不动、也不算改动数——否则重复点「同步」会每次报
    「又改了 2576 处」，用户以为在反复写入。
    """
    ms = list(_WT_RE.finditer(cell))
    if not ms:
        return cell, False
    if _cell_text(cell) == str(value).strip() and len(ms) == 1:
        return cell, False
    out, last, first = [], 0, True
    for m in ms:
        out.append(cell[last:m.start()])
        out.append(m.group(1) + (escape(str(value)) if first else "") + m.group(3))
        first = False
        last = m.end()
    out.append(cell[last:])
    return "".join(out), True


def update_cast_tables_xml(xml, actors=None, genders=None):
    """把现成 docx 每章角色表的 CV / 性别列更新到最新。

    只改表格里的文字，不碰前缀、正文和表格格式。返回改动单元格数。
    没有「角色名 / CV」表头的表一律不动。
    """
    actors = actors or {}
    genders = genders or {}
    if not actors and not genders:
        return xml, 0
    changed = 0

    def upd_table(m):
        nonlocal changed
        table = m.group(0)
        rows = list(_TR_RE.finditer(table))
        if not rows:
            return table
        header = None
        for i, rm in enumerate(rows):
            cells = list(_TC_RE.finditer(rm.group(0)))
            texts = [_cell_text(c.group(0)) for c in cells]
            if any("角色名" in x for x in texts):
                header = (i, texts)
                break
        if header is None:
            return table
        hi, texts = header

        def col(name):
            for j, x in enumerate(texts):
                if name in x:
                    return j
            return -1

        ci, ri, gi = col("CV"), col("角色名"), col("性别")
        if ci < 0 or ri < 0:
            return table
        parts, last = [], 0
        for i, rm in enumerate(rows):
            parts.append(table[last:rm.start()])
            row = rm.group(0)
            if i > hi:
                cells = list(_TC_RE.finditer(row))
                if len(cells) > max(ci, ri):
                    name = _cell_text(cells[ri].group(0))
                    new_cells = []
                    for j, cm in enumerate(cells):
                        cell = cm.group(0)
                        if j == ci and actors.get(name):
                            cell, ok = _set_cell_text(cell, actors[name])
                            changed += 1 if ok else 0
                        elif j == gi and genders.get(name):
                            cell, ok = _set_cell_text(cell, genders[name])
                            changed += 1 if ok else 0
                        new_cells.append((cm, cell))
                    # 用原行位置重建，避免改坏单元格之间的 XML
                    rp, rl = [], 0
                    for cm, cell in new_cells:
                        rp.append(row[rl:cm.start()])
                        rp.append(cell)
                        rl = cm.end()
                    rp.append(row[rl:])
                    row = "".join(rp)
            parts.append(row)
            last = rm.end()
        parts.append(table[last:])
        return "".join(parts)

    return _TBL_RE.sub(upd_table, xml), changed


def rewrite_labels_docx(path, actors=None, genders=None):
    """就地改一份现成 docx 的段首前缀，其余部件原样搬。

    给「同步到文稿」用：用户只改了演员，没必要重跑一遍配乐与音效规则
    （分钟级），但音效标注稿的前缀得跟上画本。改不动（文件被 Word 占用等）
    就抛出去，调用方提示下次出稿会重写。
    """
    if not actors and not genders:
        return 0
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with zipfile.ZipFile(path) as zin:
        new, n = relabel_xml(zin.read("word/document.xml").decode("utf-8"),
                             actors, genders)
        new, nt = update_cast_tables_xml(new, actors, genders)
        if not n and not nt:
            return 0
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "word/document.xml":
                    data = new.encode("utf-8")
                zout.writestr(item, data)
    os.replace(tmp, path)
    return n + nt


def _prefix_run(label, who, colors):
    fg, bg = colors.get(who, ("333333", "F2F2F2"))
    return ('<w:r><w:rPr><w:color w:val="%s"/><w:shd w:val="clear" '
            'w:color="auto" w:fill="%s"/></w:rPr>'
            '<w:t xml:space="preserve">%s</w:t></w:r>') % (fg, bg, escape(label))


def _take_label(node, W, limit=60):
    """把段首已有的【…】从各 run 里摘掉（跨 run 也认）。

    原稿本来就带【德亚-男】的角色前缀（6647 处），只在没有前缀的段前插会让
    这批块永远拿不到演员。摘掉旧的、统一按新写法插一条，格式与配色才一致。
    返回 (是否摘到, 旧前缀里的性别)——旧前缀是性别的唯一现成证据，不能跟着丢掉。
    """
    seq, buf = [], ""
    for r in node.findall(W + "r"):
        for t in r.findall(W + "t"):
            seq.append((t, t.text or ""))
            buf += t.text or ""
        if "】" in buf:
            break
    s = buf.lstrip()
    if not s.startswith("【"):
        return False, ""
    # 连续多个前缀（原稿 ch15「【汉妮-女】【艾达-女】」）一并摘掉，只留性别。
    g, n_end, rest = "", 0, s
    while rest.startswith("【"):
        end = rest.find("】")
        if end < 0 or end + 1 > limit:
            break
        for part in rest[1:end].split("-")[1:]:
            part = part.strip()
            if part in ("男", "女"):
                g = part
        n_end += end + 1
        rest = rest[end + 1:]
    if not n_end:
        return False, ""
    drop = (len(buf) - len(s)) + n_end
    for t, txt in seq:
        if drop <= 0:
            break
        if len(txt) <= drop:
            t.text = ""
            drop -= len(txt)
        else:
            t.text = txt[drop:]
            drop = 0
    return True, g


def _gender_of(e, actor=None):
    """只认角色性别。

    旧代码在性别判不出来时拿 `cv` 的首字顶替（cv 是演员名，会变成 -张）；
    cv 恒为空时看不出来，有了演员就是错的前缀。现在不兜底，没有就不写。
    """
    g = str((e or {}).get("gender") or "")
    return "男" if "男" in g else ("女" if "女" in g else "")


def _by_line(comments):
    """[(行号, 文字)] → {行号: 文字}；同一段落了多条就并成一条。"""
    out = {}
    for c in comments or []:
        ln = int(c.get("line") or 0)
        if ln <= 0 or not c.get("text"):
            continue
        out[ln] = (out[ln] + " " if ln in out else "") + c["text"]
    return out


_DLG_OPEN_CH = "“「『"


def _place_label(node, lab_el, who, colors, W):
    """把前缀 run 放到**第一处左引号**前，只给引号里的台词上色。

    保真路径（原稿本来就是 docx）从前把前缀一律插在段首：一段「他抬头看了看
    天，低声道：“走吧。”」整段被当成台词，叙述也跟着染了色，与 txt 源画本的
    内联写法不一致（用户 12-04 拿两份成品对照指出）。
    缩进是原稿里的「　　」文字，前缀要落在缩进之后、引号之前。
    返回 True = 已按内联放好；False = 整段没有引号（内心独白／系统提示），
    由调用方退回段首。
    """
    import copy
    import xml.etree.ElementTree as ET

    ns = W[1:-1]

    def _styled(src_run, text, fg, bg):
        """照原 run 复制一份，换成这段文字并加上角色色与字符底纹。"""
        r = copy.deepcopy(src_run)
        r.find(W + "t").text = text
        rpr = r.find(W + "rPr")
        if rpr is None:
            rpr = ET.Element(W + "rPr")
            r.insert(0, rpr)
        for tag, attrs in (("color", {"val": fg}),
                           ("shd", {"val": "clear", "color": "auto",
                                    "fill": bg})):
            for old in rpr.findall(W + tag):
                rpr.remove(old)
            el = ET.SubElement(rpr, W + tag)
            for k2, v2 in attrs.items():
                el.set("{%s}%s" % (ns, k2), v2)
        return r

    fg, bg = (colors or {}).get(who, ("333333", "F2F2F2"))
    for r in node.findall(W + "r"):
        ts = r.findall(W + "t")
        txt = "".join(x.text or "" for x in ts)
        if txt.lstrip().startswith("【"):
            return False          # 系统面板：里面的引号是技能名，不内联
        hits = [txt.find(c) for c in _DLG_OPEN_CH if txt.find(c) >= 0]
        if not hits:
            continue
        k = min(hits)
        if len(ts) != 1:
            return False          # 一个 run 里多段 w:t，拆开容易丢格式，退回段首
        pre, rest = txt[:k], txt[k:]
        # 只认与左引号配对的那一个右引号：“他说‘走’吧” 不能停在’
        end = rest.find(_DLG_PAIRS.get(rest[0], "”"))
        dlg, tail = (rest[:end + 1], rest[end + 1:]) if end >= 0 else (rest, "")
        ts[0].text = pre
        cur = list(node).index(r)
        labs = lab_el if isinstance(lab_el, (list, tuple)) else [lab_el]
        for k, lk in enumerate(labs):
            node.insert(cur + 1 + k, lk)
        cur += len(labs)
        if dlg:
            node.insert(cur + 1, _styled(r, dlg, fg, bg))
            cur += 1
        if tail:
            t2 = copy.deepcopy(r)
            t2.find(W + "t").text = tail
            node.insert(cur + 1, t2)
        return True
    return False


_DLG_CLOSE_CH = "”」』"

def write_painted_docx(script_path, result, out_path, comments=None,
                       actors=None, colors=None, genders=None):
    """复制原稿全部部件，只在每个对白段首放一个着色前缀 run。返回写入数。

    comments=[{line, text}] 时顺带贴批注（锚在整段上，原稿自带的批注不动）。
    actors 是展开后的「角色 → 演员」，colors 是稳定色表算出来的配色
    （不传就现算，重出时颜色会跳）。
    """
    import xml.etree.ElementTree as ET
    ET.register_namespace("w", W[1:-1])
    zin = zipfile.ZipFile(script_path)
    xml = zin.read("word/document.xml").decode("utf-8")
    root = ET.fromstring(xml)
    body = root.find(W + "body")
    paras = [n for n in body if n.tag == W + "p"]
    blocks = {}
    for ch in result["chapters"].values():
        for ln, b in ch["blocks"].items():
            blocks[int(ln)] = b
    colors = colors or color_map(result)
    # 判不出人人的那句：给个中性灰，和角色色区分开，一眼知道「这里还没定」
    colors.setdefault("未定", ("8A8A8A", "F5F0E6"))
    actors = actors or {}
    names = {}
    for ch in result["chapters"].values():
        for e in ch.get("cast") or []:
            if e.get("name") and e["name"] not in names:
                names[e["name"]] = e
    inserted = 0
    for idx, node in enumerate(paras, 1):
        b = blocks.get(idx)
        if not b:
            continue
        # 拟声词（轰/咔嚓/嗖/噗嗤）不是对白：不加角色前缀，原样留着。
        # 原稿若自带旧前缀也一并摘掉——那一行本来就被当成台词误标了。
        if b.get("source") == "拟声":
            if b.get("labeled"):
                _take_label(node, W)
            continue
        # 与音效标注稿同一口径：pred 没定就用 suggest（role_render.owner_of）。
        # 从前这里只读 pred，判定期留下的 suggest 被白白丢掉，同一句在画本里
        # 就成了「未定」、在标注稿里却有名字（12-04 实测 817 行对不上）。
        who = owner_of(b)
        if not who or who == "未定":
            # 判定期彻底没招的行。从前这里直接跳过，那句对白在画本里就成了
            # 没有前缀的裸段落，配音当它是叙述——整句漏掉（用户 12-01：
            # 「对白是不能漏掉的，漏掉就会产生严重误判」）。
            # 系统提示本来就该挂「系统」；对白/内心挂【未定】，灰色，
            # 让人一眼看见还没指认，而不是悄悄消失。
            k = b.get("kind")
            if k == "system":
                who = "系统"
            elif k in ("dialogue", "speech_cont", "mixed", "inner"):
                who = "未定"
            else:
                continue
        e = names.get(who) or {}
        # 原稿自带【德亚-男】的块：先摘掉旧前缀再按新写法插回去，否则演员永远
        # 进不去（6647 段都走这条）。摘不到（形态异常）就跳过，不叠两条前缀。
        old_g = ""
        if b.get("labeled"):
            ok, old_g = _take_label(node, W)
            if not ok:
                continue
        lab = label_of(who, actors.get(who) or e.get("actor"),
                       (genders or {}).get(who) or _gender_of(e) or old_g,
                       b.get("kind") == "inner")
        # 多人齐说：主前缀 + 每个 co_speaker 一条前缀（各自配色），
        # 拼成多个 <w:r> 一次插好。
        co = _co_of(b, who)
        frag = ('<root xmlns:w="%s">' % W[1:-1]
                + "".join(_prefix_run(l2, w2, colors)
                          for l2, w2 in
                          [(lab, who)] + [(label_of(c, actors.get(c) or (names.get(c) or {}).get("actor"),
                                                     (genders or {}).get(c) or _gender_of(names.get(c) or {}),
                                                     b.get("kind") == "inner"), c)
                                           for c in co])
                + "</root>")
        r = list(ET.fromstring(frag))
        ppr = node.find(W + "pPr")
        # 有「叙述 + 引号」的段落：前缀贴到引号前，叙述保持原色；其余（纯对白、
        # 内心独白）仍放段首。与 txt 源画本同一套位置，两份成品不打架。
        if not _place_label(node, r, who, colors, W):
            pos = 1 if ppr is not None else 0
            for k, rk in enumerate(r):
                node.insert(pos + k, rk)
        inserted += 1

    # 批注：只在有内容的段上贴；原稿没有 comments.xml 时整套部件一起补。
    # 段落序号就是行号，越界的行（换行口径不同时会有）直接不贴——留一条没有锚点
    # 的批注会在 Word 批注栏里挂空，比不贴更糟。
    notes = _by_line(comments)
    notes = {ln: t for ln, t in notes.items() if 1 <= ln <= len(paras)}
    has_cm = "word/comments.xml" in zin.namelist()
    cm_xml, items = None, []
    if notes:
        old = zin.read("word/comments.xml").decode("utf-8") if has_cm else None
        cm_xml, items = DC.merge_comments(old, [notes[ln] for ln in sorted(notes)])
        for (cid, _t), ln in zip(items, sorted(notes)):
            if 1 <= ln <= len(paras):
                DC.anchor_el(paras[ln - 1], cid)
    new_xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = new_xml if item.filename == "word/document.xml" else zin.read(item.filename)
            if item.filename == "word/comments.xml" and cm_xml is not None:
                data = cm_xml.encode("utf-8")
            zout.writestr(item, data)
        if cm_xml is not None and not has_cm:
            zout.writestr("word/comments.xml", cm_xml.encode("utf-8"))
            _add_comment_parts(zout, zin)
    zin.close()
    return inserted


def _add_comment_parts(zout, zin):
    """原稿没有批注部件：补 rels / Content_Types / 样式，否则 Word 打不开。"""
    rels = zin.read("word/_rels/document.xml.rels").decode("utf-8")
    types = zin.read("[Content_Types].xml").decode("utf-8")
    styles = zin.read("word/styles.xml").decode("utf-8")
    if "comments.xml" not in rels:
        rels = rels.replace("</Relationships>", DC.RELS_ENTRY + "</Relationships>")
        zout.writestr("word/_rels/document.xml.rels", rels.encode("utf-8"))
    if "/word/comments.xml" not in types:
        types = types.replace("</Types>", DC.CONTENT_TYPES_OVERRIDE + "</Types>")
        zout.writestr("[Content_Types].xml", types.encode("utf-8"))
    if "CommentReference" not in styles:
        styles = styles.replace("</w:styles>", DC.STYLES_SNIPPET + "</w:styles>")
        zout.writestr("word/styles.xml", styles.encode("utf-8"))


def can_preserve_docx(script_path):
    """只有带 word/document.xml 的 OOXML 原稿才能走「逐字保真」那条路。"""
    try:
        with zipfile.ZipFile(script_path) as z:
            return "word/document.xml" in z.namelist()
    except Exception:
        return False


_FLAT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""

_FLAT_PKG_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

_FLAT_DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

_FLAT_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:docDefaults><w:rPrDefault><w:rPr>
<w:rFonts w:ascii="微软雅黑" w:eastAsia="微软雅黑" w:hAnsi="微软雅黑" w:cs="微软雅黑"/>
<w:sz w:val="28"/><w:szCs w:val="28"/>
</w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="200" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault>
</w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>
<w:qFormat/><w:pPr><w:spacing w:after="200" w:line="276" w:lineRule="auto"/></w:pPr>
<w:rPr><w:rFonts w:ascii="微软雅黑" w:eastAsia="微软雅黑" w:hAnsi="微软雅黑"/>
<w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>
<w:rPr><w:b/><w:sz w:val="36"/><w:szCs w:val="36"/></w:rPr></w:style>
</w:styles>"""

_FLAT_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _flat_para(text, prefix_xml="", heading=False, cid=None):
    ppr = '<w:pPr><w:pStyle w:val="Heading1"/></w:pPr>' if heading else ""
    c0, c1 = DC.markers(cid)
    return ('<w:p>' + ppr + c0 + prefix_xml
            + '<w:r><w:t xml:space="preserve">' + escape(str(text or ""))
            + '</w:t></w:r>' + c1 + '</w:p>')


def _strip_label_text(s, limit=60):
    """纯文本里的段首【…】摘掉，返回 (正文, 旧前缀里的性别)。

    连续多个前缀（「【汉妮-女】【艾达-女】“…”」）一并摘掉。
    """
    raw = str(s or "")
    head = raw.lstrip()
    if not head.startswith("【"):
        return raw, ""
    g, n_end, rest = "", 0, head
    while rest.startswith("【"):
        end = rest.find("】")
        if end < 0 or end + 1 > limit:
            break
        for part in rest[1:end].split("-")[1:]:
            part = part.strip()
            if part in ("男", "女"):
                g = part
        n_end += end + 1
        rest = rest[end + 1:]
    if not n_end:
        return raw, ""
    return head[n_end:].lstrip(), g


def _flat_run(text, bold=False, color=None, size=None, shd=None):
    """一个 run。color/size/shd 只影响这一段，不吃全局样式。"""
    rpr = ""
    if bold:
        rpr += "<w:b/>"
    if color:
        rpr += '<w:color w:val="%s"/>' % color
    if shd:
        rpr += '<w:shd w:val="clear" w:color="auto" w:fill="%s"/>' % shd
    if size:
        rpr += '<w:sz w:val="%d"/><w:szCs w:val="%d"/>' % (size, size)
    body = '<w:t xml:space="preserve">%s</w:t>' % escape(str(text or ""))
    if not rpr:
        return "<w:r>" + body + "</w:r>"
    return "<w:r><w:rPr>" + rpr + "</w:rPr>" + body + "</w:r>"


def _flat_cell(w, runs, fill=None):
    shd = ('<w:shd w:val="clear" w:color="auto" w:fill="%s"/>' % fill) if fill else ""
    return ('<w:tc><w:tcPr><w:tcW w:w="%d" w:type="dxa"/>%s'
            '<w:vAlign w:val="center"/></w:tcPr>'
            '<w:p><w:pPr><w:spacing w:line="240" w:lineRule="auto"/>'
            '<w:ind w:firstLine="0" w:left="0"/></w:pPr>%s</w:p></w:tc>'
            % (w, shd, runs))


# 本章角色清单表的六列（twips，合计 9026 = 页宽减左右各 1 英寸）
# 宽度按四号字算：一个汉字 280 twips、单元格左右各留 80 边距，「序号」要 720
# 才放得下一行，给 760；原来 640 会让表头折成「序/号」两行（12-04 实测）。
_FLAT_COLS = ((760, "序号"), (1200, "CV"), (2200, "角色名"),
              (760, "性别"), (3086, "角色描述"), (1020, "台词数"))


def _chapter_no(i):
    return "%03d" % (i + 1)


def _strip_ch_prefix(title):
    """'第一章 死灵学派' → '死灵学派'。标题编号由 _chapter_no 统一给三位。"""
    return re.sub(r"^\s*第[零一二三四五六七八九十百千0-9]+[章节回]\s*",
                  "", str(title or "")).strip()


def flat_chapter_head(no, title):
    """章标题一行：三位编号 + 章名，微软雅黑 18pt 加粗。

    画本与音效标注稿共用这一个写法。两份成品的章标题必须长得一样，否则配音
    在画本里找「005 死灵学派」、在标注稿里看到「第五章 死灵学派」，会当成两份材料。
    """
    n = str(no)
    if n.isdigit():
        n = "%03d" % int(n)          # 与画本 _chapter_no 同一个三位写法
    return ('<w:p><w:pPr><w:spacing w:before="360" w:after="160"/>'
            '<w:outlineLvl w:val="0"/></w:pPr>%s</w:p>'
            % _flat_run(n + " " + _strip_ch_prefix(title), bold=True, size=32))


def flat_cast_table(rows, cast=None, colors=None, genders=None,
                    actors=None, profiles=None):
    """本章角色清单表：序号 / CV / 角色名 / 性别 / 角色描述 / 台词数。

    rows 是 [(角色, 台词数)]，由调用方排好序（台词多的在上）。每行用这个角色的
    浅色，与角色表、对白前缀同一个人同一个颜色。没有角色时返回空串——不出空表。
    表后补一行空段，免得正文贴着表格。
    """
    if not rows:
        return ""
    cast = cast or {}
    colors = colors or {}
    actors = actors or {}
    profiles = profiles or {}
    bs = ("<w:top w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"D9D2C5\"/>"
          "<w:left w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"D9D2C5\"/>"
          "<w:bottom w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"D9D2C5\"/>"
          "<w:right w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"D9D2C5\"/>"
          "<w:insideH w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"D9D2C5\"/>"
          "<w:insideV w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"D9D2C5\"/>")
    tbl = ['<w:tbl><w:tblPr><w:tblW w:w="9026" w:type="dxa"/>'
           '<w:tblBorders>' + bs + '</w:tblBorders>'
           '<w:tblLayout w:type="fixed"/><w:tblCellMar>'
           '<w:left w:w="80" w:type="dxa"/><w:right w:w="80" w:type="dxa"/>'
           '</w:tblCellMar></w:tblPr><w:tblGrid>']
    tbl.append("".join('<w:gridCol w:w="%d"/>' % w for w, _t in _FLAT_COLS))
    tbl.append('</w:tblGrid><w:tr><w:trPr><w:tblHeader/></w:trPr>')
    for w, name in _FLAT_COLS:
        tbl.append(_flat_cell(w, _flat_run(name, bold=True), "EFE8DC"))
    tbl.append("</w:tr>")
    for k, (who, n) in enumerate(rows, 1):
        e = cast.get(who) or {}
        fg, bg = colors.get(who, ("333333", "F5F5F5"))
        pr = profiles.get(who) or {}
        desc = " · ".join([x for x in (pr.get("trait"), pr.get("ident")) if x]) \
            or str(e.get("desc") or "")
        if len(desc) > 46:
            desc = desc[:46] + "…"
        g = (genders or {}).get(who) or _gender_of(e)
        cells = ((760, str(k)),
                 (1200, actors.get(who) or e.get("cv") or ""),
                 (2200, who), (760, g), (3086, desc), (1020, str(n)))
        tbl.append("<w:tr>")
        for cw, val in cells:
            tbl.append(_flat_cell(cw, _flat_run(val, color=fg), bg))
        tbl.append("</w:tr>")
    tbl.append("</w:tbl>")
    tbl.append('<w:p><w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/>'
               '<w:ind w:firstLine="0"/></w:pPr></w:p>')
    return "".join(tbl)


_DLG_PAIRS = {"“": "”", "「": "」", "『": "』"}
_DLG_OPEN = "".join(_DLG_PAIRS)
_DLG_CLOSE = "".join(_DLG_PAIRS.values())


def split_dialogue_spans(text):
    """把一段话切成 [(是否引号内, 片段)]；没有引号时整段算叙述。

    两条必须守住的边界（12-04 实测各踩过一次）：
    ① 整段以【开头 = 系统面板（【你使用了0环法术‘抄写术’】），里面的‘’
      是技能名不是台词，一律不切；
    ② 引号必须**成对**：“他说‘走’吧” 里的‘’不能提前把“”闭合，
      否则台词会被切成半句，前缀插进句子中间。
    """
    s = str(text or "")
    if s.lstrip().startswith("【"):
        return [(False, s)]
    out, buf, cur = [], [], None
    for ch in s:
        if cur is None:
            if ch in _DLG_PAIRS:
                if buf:
                    out.append((False, "".join(buf)))
                    buf = []
                cur = ch
            buf.append(ch)
        else:
            buf.append(ch)
            if ch == _DLG_PAIRS.get(cur):
                out.append((True, "".join(buf)))
                buf = []
                cur = None
    if buf:
        out.append((cur is not None, "".join(buf)))
    return out

def flat_dialogue_p(text, label, fg, bg, c0="", c1=""):
    """一句对白：前缀紧贴**第一处引号**，只给引号里的台词上色。

    照《完整改稿_对白标注》的实际 run 结构（用户 12-04 拿两份成品对比指出）：
      ｜　　司祭少年神色呆呆的看着对方的美貌，喃喃自语道：【角色-男】“其实……”
    叙述文字保持原本黑色，只有台词那几个字上色。从前把前缀顶到段首、整段
    染色，读起来像是「整段都是这个人说的」——叙述句被算进了台词，配音也
    分不清哪一句要念（用户：角色标识要对齐台词，不是对齐整段）。
    · 缩进仍走段落首行两字，与叙述段对齐；段首「　　」在这里去掉；
    · 前缀后面不留空格；底纹是字符底纹，只盖文字不铺满整行；
    · 没有引号的对白（内心独白、无引号台词）整段就是台词，前缀贴段首。
    """
    ppr = ('<w:spacing w:after="200" w:line="276" w:lineRule="auto"/>'
           '<w:ind w:firstLineChars="200" w:firstLine="560"/>')
    body = re.sub(r"^[\u3000\s]+", "", str(text or ""))
    if isinstance(label, (list, tuple)):
        # \u591a\u4eba\u9f50\u8bf4\uff1a[(\u6807\u7b7e, (fg, bg)), ...] \u6bcf\u4e2a\u524d\u7f00\u7528\u81ea\u5df1\u7684\u914d\u8272
        head = "".join(_flat_run(l2, bold=True, color=c2[0], shd=c2[1])
                       for l2, c2 in label if l2)
    else:
        head = _flat_run(label, bold=True, color=fg, shd=bg) if label else ""
    spans = split_dialogue_spans(body)
    if not any(q for q, _ in spans):
        return ('<w:p><w:pPr>' + ppr + '</w:pPr>' + c0 + head
                + _flat_run(body, color=fg, shd=bg) + c1 + '</w:p>')
    parts, placed = [], False
    for quoted, seg in spans:
        if quoted and not placed:
            parts.append(head)
            placed = True
        parts.append(_flat_run(seg, color=fg, shd=bg) if quoted else _flat_run(seg))
    return ('<w:p><w:pPr>' + ppr + '</w:pPr>' + c0 + "".join(parts) + c1 + '</w:p>')


# 裸着用也说得通的爵位/职务词。它们在名册里同时出现「伯爵」和「卡文迪许伯爵」
# 时，指的往往是同一个人，不是两个角色。
# 只收世俗爵位与王室称谓。教宗 / 主教 / 将军 这类不进来：同一本书里可能同时
# 有晨曦教宗和暗月教宗、两个将军，把裸词并到其中一个就是把人搞混（12-01 实测：
# 第 65/86 章的「教宗」在讲暗月教会，而「晨曦教宗」是另一个教会的人）。
_RANKS = ("伯爵", "公爵", "侯爵", "子爵", "男爵", "亲王",
          "国王", "王后", "王子", "公主")


def merge_rank_generic(result):
    """把裸爵位词并到那个「完整称谓」上；不是一个人就不动。

    判据用台词数：只有当完整称谓那个人在整个爵位里绝对领先（≥10 句且是第二名
    的 5 倍以上）才敢归。本书实测：「伯爵」55 句，卡文迪许伯爵 97 句、洛朗 6、
    奥斯丁 3——归卡文迪许；而「公爵」是哈德逊 37 / 罗特列克 26 / 坎贝尔 8，
    本来就是混着叫的，一个字都不动。
    返回 [(裸词, 真名), ...]。
    """
    cnt = {}
    for ch in (result.get("chapters") or {}).values():
        for b in (ch.get("blocks") or {}).values():
            p = str((b or {}).get("pred") or "").strip()
            if p and p != "未定":
                cnt[p] = cnt.get(p, 0) + 1
    names = set(cnt)
    for ch in (result.get("chapters") or {}).values():
        for e in ch.get("cast") or []:
            if (e or {}).get("name"):
                names.add(e["name"])
    out = []
    for bare in list(cnt):
        if bare not in _RANKS or cnt.get(bare) < 3:
            continue
        cands = [n for n in names if n != bare and n.endswith(bare)]
        if not cands:
            continue
        cands.sort(key=lambda n: -cnt.get(n, 0))
        top = cnt.get(cands[0], 0)
        second = cnt.get(cands[1], 0) if len(cands) > 1 else 0
        if top < 10 or top < second * 5:
            continue
        tgt = cands[0]
        n = 0
        for ch in (result.get("chapters") or {}).values():
            for b in (ch.get("blocks") or {}).values():
                if not isinstance(b, dict):
                    continue
                if str(b.get("pred") or "").strip() == bare:
                    b["pred"] = tgt
                    n += 1
                if str(b.get("suggest") or "").strip() == bare:
                    b["suggest"] = tgt
            cast = ch.get("cast") or []
            ch["cast"] = [e for e in cast if (e or {}).get("name") != bare]
        cnt[tgt] = cnt.get(tgt, 0) + n
        out.append((bare, tgt))
    return out


def write_painted_flat_docx(data, result, out_path, comments=None,
                            actors=None, colors=None, genders=None, profiles=None):
    """txt/md/doc/odt 没有 OOXML 底本，按画本格式重排一份。

    版式按用户最初定的画本（12-01 对齐）：
      1. 每章一行标题：三位编号 + 章名，微软雅黑 18pt 加粗；
      2. 标题紧跟本章角色清单表：序号 / CV / 角色名 / 性别 / 角色描述 / 台词数，
         每行用这个角色的浅色（与角色表、画本前缀同色）；
      3. 正文微软雅黑小四、1.5 倍行距、首行缩进两字；
      4. 对白整段上色：段落底纹 + 文字都用这个角色的颜色，前缀【角色-性别】加粗。
         从前只有一段裸文字，章标题、角色清单、上色全没有，等于丢了画本的意义。
    """
    colors = colors or color_map(result)
    colors.setdefault("未定", ("8A8A8A", "F5F0E6"))
    actors = actors or {}
    profiles = profiles or {}
    by_ch = result.get("chapters") or {}
    cast_of = {}
    for t, ch in by_ch.items():
        m = {}
        for e in ch.get("cast") or []:
            if e.get("name") and e["name"] not in m:
                m[e["name"]] = e
        cast_of[t] = m
    notes = _by_line(comments)
    cid_of, cm_xml, items = {}, None, []
    if notes:
        cm_xml, items = DC.merge_comments(None, [notes[ln] for ln in sorted(notes)])
        cid_of = {ln: cid for (cid, _t), ln in zip(items, sorted(notes))}
    body, inserted = [], 0
    for i, ch in enumerate(data.get("chapters") or []):
        title = str(ch.get("title") or "")
        rec = by_ch.get(title) or {}
        blocks = rec.get("blocks") or {}
        cast = cast_of.get(title) or {}
        lines_of = {}
        for b in blocks.values():
            who = owner_of(b)
            if who and who != "未定":
                lines_of[who] = lines_of.get(who, 0) + 1
        # 1 章标题
        body.append(flat_chapter_head(_chapter_no(i), title))
        # 2 本章角色清单（与音效标注稿同一套表：flat_cast_table）
        if lines_of:
            body.append(flat_cast_table(
                sorted(lines_of.items(), key=lambda kv: (-kv[1], kv[0])),
                cast=cast, colors=colors, genders=genders,
                actors=actors, profiles=profiles))
        # 3 正文 / 对白
        for p in ch.get("paragraphs") or []:
            text = p.get("clean") or p.get("text") or ""
            b = blocks.get(str(p.get("line"))) or {}
            who = owner_of(b) if isinstance(b, dict) else ""
            onomat = b.get("source") == "拟声"
            if onomat:
                # 拟声词不是对白：不加前缀、不上角色底色，正文照原样排。原稿自带
                # 的旧前缀一并摘掉——那一行本来就被当成台词误标了。
                who = ""
                if b.get("labeled"):
                    text, _old_g2 = _strip_label_text(text)
            if (not who or who == "未定") and not onomat:
                # 同上：没定人的对白不能变成裸段落，否则配音当叙述漏掉。
                _k = b.get("kind")
                who = "系统" if _k == "system" else (
                    "未定" if _k in ("dialogue", "speech_cont", "mixed", "inner") else "")
            c0, c1 = DC.markers(cid_of.get(int(p.get("line") or 0)))
            lab, fg, bg = "", None, None
            if who:
                e = cast.get(who) or {}
                lab = label_of(who, actors.get(who) or e.get("actor"),
                               (genders or {}).get(who) or _gender_of(e),
                               b.get("kind") == "inner")
                if b.get("labeled"):
                    text, old_g = _strip_label_text(text)
                    if old_g and not ((genders or {}).get(who) or _gender_of(e)):
                        lab = label_of(who, actors.get(who) or e.get("actor"), old_g,
                                       b.get("kind") == "inner")
                fg, bg = colors.get(who, ("333333", "F2F2F2"))
                co = _co_of(b, who)
                if co:
                    lab = heads_of(lab, who, co, colors, cast, actors, genders,
                                   b.get("kind") == "inner")
                inserted += 1
            if bg:
                # 整段上色：段落底纹 + 文字同色 + 前缀加粗（与音效标注稿同一套写法）
                body.append(flat_dialogue_p(text, lab, fg, bg, c0, c1))
            else:
                ppr = ('<w:spacing w:after="200" w:line="276" w:lineRule="auto"/>'
                       '<w:ind w:firstLineChars="200" w:firstLine="560"/>')
                body.append('<w:p><w:pPr>' + ppr + '</w:pPr>' + c0
                            + _flat_run(text) + c1 + '</w:p>')
    sect = ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
            'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>')
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document ' + _FLAT_NS + '><w:body>' + "".join(body) + sect
           + '</w:body></w:document>')
    types, rels, styles = _FLAT_TYPES, _FLAT_DOC_RELS, _FLAT_STYLES
    if cm_xml is not None:
        types = types.replace("</Types>", DC.CONTENT_TYPES_OVERRIDE + "</Types>")
        rels = rels.replace("</Relationships>", DC.RELS_ENTRY + "</Relationships>")
        styles = styles.replace("</w:styles>", DC.STYLES_SNIPPET + "</w:styles>")
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zout:
        zout.writestr("[Content_Types].xml", types.encode("utf-8"))
        zout.writestr("_rels/.rels", _FLAT_PKG_RELS.encode("utf-8"))
        zout.writestr("word/_rels/document.xml.rels", rels.encode("utf-8"))
        zout.writestr("word/styles.xml", styles.encode("utf-8"))
        zout.writestr("word/document.xml", doc.encode("utf-8"))
        if cm_xml is not None:
            zout.writestr("word/comments.xml", cm_xml.encode("utf-8"))
    return inserted

def _bio_text(row):
    """小传一行：青年 · 嘴上刻薄，下手却留三分 · 北境卫队队长。"""
    if not row:
        return ""
    return " · ".join([str(row.get(k) or "") for k in ("age", "trait", "ident")
                       if row.get(k)])


def owner_of(b):
    """一句对白的有效归属：pred 优先，未定就用 suggest。

    系统面板（kind=system）永远归「系统」，不能因为判定期给了一个 pred
    就把它写成某个角色——否则【你使用了…】会变成【德亚…】。
    """
    if not isinstance(b, dict):
        return ""
    if str(b.get("kind") or "") == "system":
        return "系统"
    who = str(b.get("pred") or "").strip()
    if who and who != "未定":
        return who
    who = str(b.get("suggest") or "").strip()
    return "" if who == "未定" else who


def is_suggest_fill(b):
    """这句的归属是不是「推断补的」——出稿补位时打了 pred_src，或者原始就停在未定。"""
    if not isinstance(b, dict):
        return False
    if str(b.get("pred_src") or "") == "suggest":
        return True
    return str(b.get("pred") or "").strip() in ("", "未定")


def _manual_map(table):
    if isinstance(table, dict):
        m = table.get("manual")
    else:
        m = getattr(table, "manual", None) if table is not None else None
    return m if isinstance(m, dict) else {}


def manual_canon(name, table=None):
    """手工合并链：司祭少年 → 年轻神父；循环时停在已访问节点。"""
    cur = str(name or "")
    m = _manual_map(table)
    seen = set()
    while cur in m and cur not in seen:
        seen.add(cur)
        v = m[cur]
        nxt = v.get("to") if isinstance(v, dict) else v
        nxt = str(nxt or "")
        if not nxt or nxt == cur:
            break
        cur = nxt
    return cur


def manual_sources(name, table=None):
    """哪些角色被手工合并进了 name（不含 name 自己）。"""
    out = []
    for k in _manual_map(table):
        if k != name and manual_canon(k, table) == name:
            out.append(k)
    return sorted(out)


def _meta(name, mapping, table, empty=None):
    """合并后角色的演员/性别/小传/配色：目标缺失时取被合并来源的第一份。"""
    mapping = mapping or {}
    v = mapping.get(name)
    if v not in (None, "", {}):
        return v
    for s in manual_sources(name, table):
        v = mapping.get(s)
        if v not in (None, "", {}):
            return v
    return empty


def canonical_result(result, table=None):
    """返回手工合并后的 result 副本；原判定缓存不动，分离时可逆。"""
    if not _manual_map(table):
        return result
    out = copy.deepcopy(result)
    for _title, ch in (out.get("chapters") or {}).items():
        cast, seen = [], {}
        for e in (ch.get("cast") or []):
            if not isinstance(e, dict):
                continue
            nm = manual_canon(e.get("name"), table)
            if not nm:
                continue
            e = dict(e)
            e["name"] = nm
            old = seen.get(nm)
            if old is not None:
                for k in ("cv", "gender", "desc", "level", "actor"):
                    if not old.get(k) and e.get(k):
                        old[k] = e[k]
                continue
            seen[nm] = e
            cast.append(e)
        ch["cast"] = cast
        for b in (ch.get("blocks") or {}).values():
            if not isinstance(b, dict):
                continue
            for k in ("pred", "suggest"):
                v = str(b.get(k) or "")
                if v and v not in ("未定", "系统"):
                    b[k] = manual_canon(v, table)
            if isinstance(b.get("cand"), list):
                b["cand"] = [manual_canon(x, table) if x not in ("未定", "系统") else x
                             for x in b["cand"]]
    return out


def canonical_map(mapping, table=None):
    """演员/性别/小传/配色表按手工合并归并；目标已有值优先。"""
    if not _manual_map(table) or not isinstance(mapping, dict):
        return mapping
    out = {}
    for k, v in mapping.items():
        out.setdefault(manual_canon(k, table), v)
    for k, v in mapping.items():
        if manual_canon(k, table) == k:
            out[k] = v
    return out


def role_rows(result, table=None, actors=None, colors=None, genders=None,
              profiles=None):
    """整张角色表的行数据，页面与 xlsx 共用一套口径。

    返回 [{name, actor, gender, level, desc, lines, chapters,
           first_chapter, last_chapter, color, alias, bad}]，
    顺序是「档位 → 台词多的在前」，与页面一致。台词数与出场章数从同一份判定
    结果统计，不另存——判定重跑之后这两个数才跟着变。
    """
    rows, seen, guess = {}, {}, {}
    for title, ch in result["chapters"].items():
        for e in ch.get("cast") or []:
            nm = manual_canon((e or {}).get("name"), table)
            if not nm:
                continue
            if nm not in seen:
                seen[nm] = e
            # 龙套声部里有性别待定的块（12-14 起落「龙套N」）：要带到角色表里，
            # 演员才知道该不该核。
            # lines_n/guess_n 是每章各自的数量，全书同名要累加。
            gg = guess.setdefault(nm, {"flag": False, "lines": 0, "guess": 0})
            if e.get("gender_guess"):
                gg["flag"] = True
            gg["lines"] += int(e.get("lines_n") or 0)
            gg["guess"] += int(e.get("guess_n") or 0)
        for b in ch["blocks"].values():
            who = manual_canon(owner_of(b), table)
            if not who:
                continue
            r = rows.setdefault(who, {"lines": 0, "sug": 0, "chapters": set(),
                                      "first_chapter": title,
                                      "last_chapter": title})
            r["lines"] += 1
            if is_suggest_fill(b):
                r["sug"] += 1
            r["chapters"].add(title)
            r["last_chapter"] = title
    colors = colors or color_map(result)
    alias = {}
    if table is not None:
        for a, v in (table.aliases or {}).items():
            to = v.get("to") or a
            alias.setdefault(to, []).append(a)
    order = {"主角": 0, "双主角": 0, "主要配角": 1, "配角": 2, "次要配角": 2,
             "龙套": 3, "系统声部": 4}
    out = []
    for nm in rows:
        e = seen.get(nm) or {}
        r = rows[nm]
        lv = e.get("level") or ""
        ms = manual_sources(nm, table)
        als = list(alias.get(nm) or [])
        als.extend(ms)
        gender = _meta(nm, genders, table) or _gender_of(e)
        # 用户没手填、而这一桶里有性别待定的块：把「待定几句/共几句」写在性别列里。
        # 演员拿到角色表就能看见该不该核；手填过的人不再标（用户已经拍板）。
        gg = guess.get(nm) or {}
        if gender and gg.get("flag") and not _meta(nm, genders, table):
            gender += "（猜 %d/%d）" % (gg.get("guess") or 0, gg.get("lines") or 0)
        out.append({"name": nm,
                    "actor": _meta(nm, actors, table) or e.get("actor") or "",
                    "gender": gender,
                    "level": lv,
                    "desc": e.get("desc") or "",
                    "bio": _bio_text(_meta(nm, profiles, table)),
                    "lines": r["lines"],
                    "sug": r.get("sug", 0),
                    "chapters": len(r["chapters"]),
                    "first_chapter": r.get("first_chapter", ""),
                    "last_chapter": r.get("last_chapter", ""),
                    "color": (_meta(nm, colors, table)
                              or ("333333", "F2F2F2"))[1],
                    "alias": "；".join(als)})
    out.sort(key=lambda x: (order.get(x["level"], 9), -x["lines"], x["name"]))
    return out


# 台词数带星号 = 其中有靠上下文推断（suggest）补的句子，不是逐句判定的。
# 不给标记的话，配音会以为「1460 句」都是实锤；给个星号至少知道要留神。
ROLE_HEADER = ["角色名", "声音演员", "性别", "角色小传", "台词数*", "出场章数",
               "首次出场", "最后出场", "别名"]
ROLE_HEADER_NOTE = ("* 含推断归属的句子（判定期未定、按上下文补的）；"
                    "性别列写「（猜 N/M）」表示该声部 M 句台词里 N 句判不出性别、"
                    "按稳定分桶填的，录音前请先核实")


def write_role_xlsx(result, out_path, table=None, actors=None, colors=None,
                    genders=None, profiles=None):
    """全书角色表（xlsx）。没有序号、没有配色 HEX 列——序号在表里没用，配色

    直接染在整行上，和画本里这个人的底色一致，一眼对得上。
    """
    import xlsx_out
    rows = role_rows(result, table, actors, colors, genders, profiles)
    return xlsx_out.write_sheet(
        out_path, ROLE_HEADER,
        [[r["name"], r["actor"], r["gender"], r["bio"],
          ("%d*" % r["lines"]) if r.get("sug") and r["sug"] >= r["lines"]
          else r["lines"],
          r["chapters"], r["first_chapter"], r["last_chapter"], r["alias"]]
         for r in rows],
        fills=[r["color"] for r in rows],
        widths=[18, 14, 7, 46, 11, 10, 22, 22, 26],
        num_cols=(4, 5),
        sheet="角色表")


def selftest():
    result = {"chapters": {"测试": {
        "cast": [{"name": "甲", "gender": "男", "level": "主角", "desc": "少年"}],
        "blocks": {"2": {"line": 2, "kind": "mixed", "pred": "甲"}}}}}
    c = color_map(result)
    assert c["甲"][0] and len(c["甲"][0]) == 6
    # 系统面板永远归系统；单引号不是对白起点，双引号里的单引号不截断
    assert owner_of({"kind": "system", "pred": "德亚"}) == "系统"
    s1 = "说明你‘死亡回归’的能力没发动。"
    assert split_dialogue_spans(s1) == [(False, s1)], split_dialogue_spans(s1)
    s2 = "“你‘死亡回归’的能力来自本能。”"
    assert split_dialogue_spans(s2) == [(True, s2)], split_dialogue_spans(s2)
    h1 = flat_dialogue_p(s1, "【甲-男】", "333333", "FFFFFF")
    assert h1.find("【甲-男】") < h1.find("说明你")
    # 成品 docx 的每章表格：只改 CV/性别文字，不动表格结构
    tbl = ('<w:tbl><w:tr><w:tc><w:t>CV</w:t></w:tc>'
           '<w:tc><w:t>角色名</w:t></w:tc><w:tc><w:t>性别</w:t></w:tc></w:tr>'
           '<w:tr><w:tc><w:t></w:t></w:tc><w:tc><w:t>甲</w:t></w:tc>'
           '<w:tc><w:t></w:t></w:tc></w:tr></w:tbl>')
    nt, ncell = update_cast_tables_xml(tbl, {"甲": "张三"}, {"甲": "男"})
    assert ncell == 2 and "张三" in nt and ">男<" in nt, (nt, ncell)
    # 前缀：演员、性别、OS 各自可有可无，空的那段整段不出现
    assert label_of("德亚", "张三", "男", False) == "【德亚-张三-男】"
    assert label_of("德亚", "", "男", False) == "【德亚-男】"
    assert label_of("德亚", "张三", "", False) == "【德亚-张三】"
    assert label_of("德亚", "", "", True) == "【德亚-OS】"
    assert label_of("德亚", "张三", "女", True) == "【德亚-张三-女-OS】"
    # 性别判不出来就不写，不拿 cv（演员名）的首字顶替
    assert _gender_of({"gender": ""}) == "" and _gender_of({"gender": "女性"}) == "女"
    assert re.match(r"<w:r>", _prefix_run(label_of("甲", "张三", "男", False), "甲", c))
    assert "【甲-张三-男】" in _prefix_run(label_of("甲", "张三", "男", False), "甲", c)
    # 稳定色表：给了就沿用，改名不掉色
    c2 = color_map(result, {"甲": {"fg": "112233", "bg": "AABBCC"}})
    assert c2["甲"] == ("112233", "AABBCC"), c2["甲"]

    # 配色硬条件（用户 12-04）：前 40 名一人一个色相，且每个槽都够对比度。
    # 以前是 h % 360 连续取色，233 个角色里 232 对色相相差不到 10°，看不出谁是谁。
    big = {"chapters": {"第%d章" % i: {"blocks": {
        "1": {"line": 1, "pred": "甲%02d" % i},
        "2": {"line": 2, "pred": "甲%02d" % ((i + 1) % 44)}}}
        for i in range(44)}}
    cc = assign_colors(big)
    assert len(cc) == 44, len(cc)
    top = list(cc)[:40]          # dict 顺序即分配顺序（台词多的在前）
    assert len({round(_hex_hue(cc[n][0])) for n in top}) == 40, \
        len({round(_hex_hue(cc[n][0])) for n in top})
    assert all(contrast_ratio(*cc[n]) >= 4.5 for n in cc)
    import tempfile
    flat = os.path.join(tempfile.gettempdir(), "role_render_flat_selftest.docx")
    n = write_painted_flat_docx(
        {"chapters": [{"title": "测试", "paragraphs": [
            {"line": 2, "text": "甲开口。", "clean": "甲开口。"}]}]},
        result, flat, actors={"甲": "张三"})
    assert n == 1 and zipfile.is_zipfile(flat)
    with zipfile.ZipFile(flat) as z:
        assert "【甲-张三-男】" in z.read("word/document.xml").decode("utf-8")
    os.remove(flat)

    # 原稿自带旧前缀【甲-男】：先摘掉再按新写法插一条，不能叠成两条
    import xml.etree.ElementTree as ET
    ET.register_namespace("w", W[1:-1])
    para = ET.fromstring('<w:p xmlns:w="%s"><w:r><w:rPr><w:color w:val="1F4E79"/>'
                         '</w:rPr><w:t>【甲-男】</w:t></w:r><w:r><w:t>甲开口。</w:t></w:r></w:p>'
                         % W[1:-1])
    assert _take_label(para, W)
    texts = [t.text or "" for t in para.iter(W + "t")]
    assert texts[0] == "" and texts[1] == "甲开口。", texts

    # 批注：贴在原文写错的那一段上，正文文字一个不改，包里四件套齐（含 rels/类型）
    flat2 = os.path.join(tempfile.gettempdir(), "role_render_flat_comment.docx")
    n2 = write_painted_flat_docx(
        {"chapters": [{"title": "测试", "paragraphs": [
            {"line": 1, "text": "梅维斯说道。", "clean": "梅维斯说道。"},
            {"line": 2, "text": "甲开口。", "clean": "甲开口。"}]}]},
        result, flat2,
        comments=[{"line": 1, "text": "原文此处写作「梅维斯」……"}])
    assert n2 == 1, n2
    with zipfile.ZipFile(flat2) as z:
        doc = z.read("word/document.xml").decode("utf-8")
        assert 'commentRangeStart w:id="1"' in doc and "梅维斯说道。" in doc
        assert z.read("word/comments.xml").decode("utf-8").count("<w:comment ") == 1
        assert "comments.xml" in z.read("word/_rels/document.xml.rels").decode("utf-8")
        assert "comments+xml" in z.read("[Content_Types].xml").decode("utf-8")
        assert "CommentReference" in z.read("word/styles.xml").decode("utf-8")
    os.remove(flat2)

    # 角色表：xlsx，九列不带序号与配色 HEX，整行染这个角色的底色
    class _T(object):
        aliases = {"梅维斯": {"to": "梅薇丝", "bad": {"form": "梅维斯"}}}
    tb = os.path.join(tempfile.gettempdir(), "role_render_selftest.xlsx")
    import xlsx_out
    n3 = write_role_xlsx({"chapters": {"测试": {"cast": [
        {"name": "梅薇丝", "gender": "女", "level": "配角", "desc": "见谁都笑"}],
        "blocks": {"1": {"pred": "梅薇丝"}}}}}, tb, _T(), actors={"梅薇丝": "王五"},
        profiles={"梅薇丝": {"age": "青年", "trait": "见谁都笑", "ident": "酒馆老板"}})
    assert n3 == 1, n3
    got = xlsx_out.read_sheet(tb)
    assert got[0] == ROLE_HEADER, got[0]
    assert got[1] == ["梅薇丝", "王五", "女", "青年 · 见谁都笑 · 酒馆老板",
                      "1", "1", "测试", "测试", "梅维斯"], got[1]
    # 小传缺失时留空，不拿 desc（判定时记的一句原文）顶替——两者不是一回事
    assert _bio_text(None) == "" and _bio_text({"age": "老年"}) == "老年"
    # 龙套声部性别是猜的：角色表性别列带「猜 N/M」，同名跨章要累加；
    # 用户手填过的（genders 里有）不再标，那是已经拍板的答案。
    n4 = write_role_xlsx({"chapters": {"测试": {"cast": [
        {"name": "龙套（男）", "gender": "男", "level": "龙套",
         "gender_guess": True, "lines_n": 2, "guess_n": 1},
        {"name": "龙套（女）", "gender": "女", "level": "龙套"}],
        "blocks": {"1": {"pred": "龙套（男）"}, "2": {"pred": "龙套（女）"}}},
        "第二章": {"cast": [
            {"name": "龙套（男）", "gender": "男", "level": "龙套",
             "lines_n": 3, "guess_n": 2}], "blocks": {}}}}, tb)
    got2 = xlsx_out.read_sheet(tb)
    # 表按档位/台词数排序，不能按行号断言，按角色名查。
    by2 = {r[0]: r for r in got2[1:]}
    assert by2["龙套（男）"][2] == "男（猜 3/5）", got2
    assert by2["龙套（女）"][2] == "女", got2      # 没标猜的不加装饰
    n5 = write_role_xlsx({"chapters": {"测试": {"cast": [
        {"name": "龙套（男）", "gender": "男", "level": "龙套",
         "gender_guess": True, "lines_n": 5, "guess_n": 3}],
        "blocks": {"1": {"pred": "龙套（男）"}}}}},
        tb, genders={"龙套（男）": "女"})
    assert xlsx_out.read_sheet(tb)[1][2] == "女", "手填性别不该被「猜」污染"
    assert n4 == 2 and n5 == 1, (n4, n5)
    with zipfile.ZipFile(tb) as z:
        st = z.read("xl/styles.xml").decode("utf-8")
        bg = color_map({"chapters": {"测试": {"cast": [], "blocks": {"1": {"pred": "梅薇丝"}}}}})["梅薇丝"][1]
        assert "FF%s" % bg in st, bg
    os.remove(tb)

    # 已有成品的前缀改写：音效标注稿走这条（它在原稿上加工，前缀是原稿自带的）
    A, G = {"甲": "张三"}, {"甲": "男"}
    assert relabel_text("【甲-男】甲开口。", A, G) == "【甲-张三-男】甲开口。"
    assert relabel_text("【甲-男】甲开口。", {}, {}) == "【甲-男】甲开口。"      # 没台账不动
    assert relabel_text("【】系统面板提示", A, G) == "【】系统面板提示"          # 不是角色前缀
    assert relabel_text("甲开口。", A, G) == "甲开口。"
    # 已经是新写法：不动（幂等，重复同步不会叠成【甲-张三-张三-男】）
    assert relabel_text("【甲-张三-男】甲开口。", A, G) == "【甲-张三-男】甲开口。"
    # OS 保住，性别按台账纠正
    assert relabel_text("【甲-女-OS】内心", A, G) == "【甲-张三-男-OS】内心"
    # 句中的对白前缀（「他点头道：【甲-男】“…”」）：音效标注稿整段贴着叙述，
    # 前缀不在段首。旧实现只看段首，导致 1934 处句中前缀永远拿不到演员。
    assert relabel_text("他点头道：【甲-男】“走吧。”", A, G) == \
        "他点头道：【甲-张三-男】“走吧。”", relabel_text("他点头道：【甲-男】“走吧。”", A, G)
    assert relabel_text("　　【甲-男】“走吧。”", A, G) == "　　【甲-张三-男】“走吧。”"
    assert relabel_text("保管【甲-男】‘魔女教团’的人发现不了。”", A, G) == \
        "保管【甲-张三-男】‘魔女教团’的人发现不了。”"
    assert relabel_text("他点头道：【甲-张三-男】“走吧。”", A, G) == \
        "他点头道：【甲-张三-男】“走吧。”"
    # 跨 run：Word 常把【甲-男】拆成两个 run，只换第一个会留下「-男】」
    para = ('<w:p><w:r><w:t>【甲</w:t></w:r><w:r><w:rPr><w:shd w:val="clear" '
            'w:fill="FFF0DF"/></w:rPr><w:t>-男】甲开口。</w:t></w:r></w:p>')
    new, hit = relabel_xml("<w:body>%s</w:body>" % para, A, G)
    assert hit == 1, new
    assert "【甲-张三-男】" in new and "甲开口。" in new, new
    assert "-男】甲开口" not in new, "旧前缀的尾巴没清干净"
    assert 'w:fill="FFF0DF"' in new, "run 的底色不能被改掉"
    assert relabel_xml(new, A, G)[1] == 0, "再改一遍应当没得改"
    # 空台账 / 无前缀：一处都不动
    assert relabel_xml(new, {}, {}) == (new, 0)
    # 就地改 docx：其他部件逐字节不变
    src = os.path.join(tempfile.gettempdir(), "role_render_relabel.docx")
    write_painted_flat_docx(
        {"chapters": [{"title": "测试", "paragraphs": [
            {"line": 2, "text": "甲开口。", "clean": "甲开口。"}]}]},
        result, src, actors={})
    n_rw = rewrite_labels_docx(src, A, G)
    assert n_rw >= 1, n_rw
    with zipfile.ZipFile(src) as z:
        assert "【甲-张三-男】" in z.read("word/document.xml").decode("utf-8")
    # 再点一次「同步」不该报改动（表格单元格若每次都算改动，用户会以为在反复写）
    assert rewrite_labels_docx(src, A, G) == 0
    os.remove(src)
    # Office/WPS 打开文稿时会在同目录留下锁文件；同步前必须认出来
    d = tempfile.mkdtemp()
    doc = os.path.join(d, "测试_画本.docx")
    open(doc, "w").close()
    assert office_locked(doc) == []
    # Word 对长文件名会把前两个字换成 ~$（实测：我就是大灾变！… → ~$是大灾变！…）
    lock = os.path.join(d, "~$试_画本.docx")
    open(lock, "w").close()
    assert office_locked(doc) == [lock]
    os.remove(lock)
    lock2 = os.path.join(d, ".~lock.测试_画本.docx#")
    open(lock2, "w").close()
    assert office_locked(doc) == [lock2]
    os.remove(lock2)
    os.remove(doc)
    os.rmdir(d)
    print("role_render selftest: 通过")


if __name__ == "__main__":
    selftest()
