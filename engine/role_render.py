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
import os
import re
import zipfile
from xml.sax.saxutils import escape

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


def make_color(name):
    """(字色, 底色)：浅底 + 同色系深字，画本与角色表共用。"""
    h = role_hue(name)
    return _hsl_hex(h, 0.52, 0.34), _hsl_hex(h, 0.55, 0.92)


def color_map(result, saved=None):
    """{角色名: (字色HEX, 底色HEX)}，同名全书一致。

    saved 是项目里的色表（{角色: {fg,bg}}）：有就沿用。颜色按名字派生的话，
    用户在页面里改一次名，全书这个人的底色就全跳了——所以第一次生成后存下来，
    以后改名、重出都认这份。调用方用 `set(colors) - set(saved)` 拿新增项写回。
    """
    saved = saved or {}
    names = set()
    for ch in result["chapters"].values():
        for b in ch["blocks"].values():
            if b.get("pred") and b["pred"] != "未定":
                names.add(b["pred"])
    out = {}
    for name in sorted(names):
        s = saved.get(name)
        if isinstance(s, dict) and s.get("fg") and s.get("bg"):
            out[name] = (str(s["fg"]).upper(), str(s["bg"]).upper())
            continue
        out[name] = make_color(name)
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


def _relabel(head, actors, genders):
    """按台账算出新前缀；跟旧的一模一样、或认不出角色时返回 None。"""
    got = _split_label(head)
    if not got:
        return None
    who, actor0, gender0, is_os, end = got
    actor = (actors or {}).get(who) or actor0
    gender = (genders or {}).get(who) or gender0
    label = label_of(who, actor, gender, is_os)
    if label == head[:end + 1]:
        return None
    return label, end


def relabel_text(text, actors=None, genders=None):
    """纯文本段落：段首【…】换成带演员的写法，没演员的角色一个字不动。"""
    s = str(text or "")
    head = s.lstrip()
    got = _relabel(head, actors, genders)
    if not got:
        return s
    label, end = got
    cut = len(s) - len(head)
    return s[:cut] + label + head[end + 1:]


def _relabel_seg(seg, actors, genders):
    runs = list(_WT_RE.finditer(seg))
    if not runs:
        return seg, 0
    text = "".join(m.group(2) for m in runs)
    head = text.lstrip()
    got = _relabel(head, actors, genders)
    if not got:
        return seg, 0
    label, end = got
    # 旧前缀在整段文本里的区间（跳过段首空白），逐 run 抠掉，再把新标签塞回
    # 第一个 run 的开头：前缀常被 Word 拆成两三个 run，只替换第一个会留下「-男】」。
    cut = len(text) - len(head)
    s0, s1 = cut, cut + end + 1
    texts, cur = [], 0
    for m in runs:
        t = m.group(2)
        a, b = cur, cur + len(t)
        cur = b
        d0, d1 = max(s0, a), min(s1, b)
        texts.append(t[:d0 - a] + t[d1 - a:] if d0 < d1 else t)
    texts[0] = texts[0] + escape(label)
    buf, last = [], 0
    for i, m in enumerate(runs):
        buf.append(seg[last:m.start(2)])
        buf.append(texts[i])
        last = m.end(2)
    buf.append(seg[last:])
    return "".join(buf), 1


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
        if not n:
            return 0
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "word/document.xml":
                    data = new.encode("utf-8")
                zout.writestr(item, data)
    os.replace(tmp, path)
    return n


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
    end = s.find("】")
    if end < 0 or end + 1 > limit:
        return False, ""
    g = ""
    for part in s[1:end].split("-")[1:]:
        part = part.strip()
        if part in ("男", "女"):
            g = part
    drop = (len(buf) - len(s)) + end + 1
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
    actors = actors or {}
    names = {}
    for ch in result["chapters"].values():
        for e in ch.get("cast") or []:
            if e.get("name") and e["name"] not in names:
                names[e["name"]] = e
    inserted = 0
    for idx, node in enumerate(paras, 1):
        b = blocks.get(idx)
        if not b or not b.get("pred") or b["pred"] == "未定":
            continue
        who = b["pred"]
        e = names.get(who) or {}
        lab = label_of(who, actors.get(who) or e.get("actor"),
                       (genders or {}).get(who) or _gender_of(e) or old_g,
                       b.get("kind") == "inner")
        # 原稿自带【德亚-男】的块：先摘掉旧前缀再按新写法插回去，否则演员永远
        # 进不去（6647 段都走这条）。摘不到（形态异常）就跳过，不叠两条前缀。
        old_g = ""
        if b.get("labeled"):
            ok, old_g = _take_label(node, W)
            if not ok:
                continue
        frag = ('<root xmlns:w="%s">' % W[1:-1]
                + _prefix_run(lab, who, colors) + "</root>")
        r = list(ET.fromstring(frag))[0]
        ppr = node.find(W + "pPr")
        node.insert(1 if ppr is not None else 0, r)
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
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>
<w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>
</w:styles>"""

_FLAT_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _flat_para(text, prefix_xml="", heading=False, cid=None):
    ppr = '<w:pPr><w:pStyle w:val="Heading1"/></w:pPr>' if heading else ""
    c0, c1 = DC.markers(cid)
    return ('<w:p>' + ppr + c0 + prefix_xml
            + '<w:r><w:t xml:space="preserve">' + escape(str(text or ""))
            + '</w:t></w:r>' + c1 + '</w:p>')


def _strip_label_text(s, limit=60):
    """纯文本里的段首【…】摘掉，返回 (正文, 旧前缀里的性别)。"""
    raw = str(s or "")
    head = raw.lstrip()
    if not head.startswith("【"):
        return raw, ""
    end = head.find("】")
    if end < 0 or end + 1 > limit:
        return raw, ""
    g = ""
    for part in head[1:end].split("-")[1:]:
        part = part.strip()
        if part in ("男", "女"):
            g = part
    return head[end + 1:].lstrip(), g


def write_painted_flat_docx(data, result, out_path, comments=None,
                            actors=None, colors=None, genders=None):
    """txt/md/doc/odt 没有 OOXML 底本：按同一套角色前缀重排成可打开的画本。

    comments=[{line, text}] 时把批注一并写进包里（这类来源没有原稿批注）。
    """
    blocks = {}
    for ch in result.get("chapters", {}).values():
        for ln, b in ch.get("blocks", {}).items():
            blocks[str(ln)] = b
    colors = colors or color_map(result)
    actors = actors or {}
    names = {}
    for ch in result.get("chapters", {}).values():
        for e in ch.get("cast") or []:
            if e.get("name") and e["name"] not in names:
                names[e["name"]] = e
    notes = _by_line(comments)
    cid_of, cm_xml, items = {}, None, []
    if notes:
        cm_xml, items = DC.merge_comments(None, [notes[ln] for ln in sorted(notes)])
        cid_of = {ln: cid for (cid, _t), ln in zip(items, sorted(notes))}
    body, inserted = [], 0
    for ch in data.get("chapters") or []:
        for p in ch.get("paragraphs") or []:
            prefix, text = "", p.get("clean") or p.get("text") or ""
            b = blocks.get(str(p.get("line")))
            if b and b.get("pred") and b["pred"] != "未定":
                who = b["pred"]
                e = names.get(who) or {}
                lab = label_of(who, actors.get(who) or e.get("actor"),
                               (genders or {}).get(who) or _gender_of(e),
                               b.get("kind") == "inner")
                if b.get("labeled"):
                    text, old_g = _strip_label_text(text)
                    if old_g and not ((genders or {}).get(who) or _gender_of(e)):
                        lab = label_of(who, actors.get(who) or e.get("actor"),
                                       old_g, b.get("kind") == "inner")
                prefix = _prefix_run(lab, who, colors)
                inserted += 1
            body.append(_flat_para(text, prefix, bool(p.get("sep")),
                                   cid_of.get(int(p.get("line") or 0))))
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


def role_rows(result, table=None, actors=None, colors=None, genders=None,
              profiles=None):
    """整张角色表的行数据，页面与 xlsx 共用一套口径。

    返回 [{name, actor, gender, level, desc, lines, chapters, color, alias, bad}]，
    顺序是「档位 → 台词多的在前」，与页面一致。台词数与出场章数从同一份判定
    结果统计，不另存——判定重跑之后这两个数才跟着变。
    """
    rows, seen = {}, {}
    for title, ch in result["chapters"].items():
        for e in ch.get("cast") or []:
            nm = e.get("name")
            if nm and nm not in seen:
                seen[nm] = e
        for b in ch["blocks"].values():
            who = b.get("pred")
            if not who or who == "未定":
                continue
            r = rows.setdefault(who, {"lines": 0, "chapters": set()})
            r["lines"] += 1
            r["chapters"].add(title)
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
        out.append({"name": nm,
                    "actor": (actors or {}).get(nm) or e.get("actor") or "",
                    "gender": (genders or {}).get(nm) or _gender_of(e),
                    "level": lv,
                    "desc": e.get("desc") or "",
                    "bio": _bio_text((profiles or {}).get(nm)),
                    "lines": r["lines"],
                    "chapters": len(r["chapters"]),
                    "color": colors.get(nm, ("333333", "F2F2F2"))[1],
                    "alias": "；".join(alias.get(nm) or [])})
    out.sort(key=lambda x: (order.get(x["level"], 9), -x["lines"], x["name"]))
    return out


ROLE_HEADER = ["角色名", "声音演员", "性别", "角色小传", "台词数", "出场章数", "别名"]


def write_role_xlsx(result, out_path, table=None, actors=None, colors=None,
                    genders=None, profiles=None):
    """全书角色表（xlsx）。没有序号、没有配色 HEX 列——序号在表里没用，配色

    直接染在整行上，和画本里这个人的底色一致，一眼对得上。
    """
    import xlsx_out
    rows = role_rows(result, table, actors, colors, genders, profiles)
    return xlsx_out.write_sheet(
        out_path, ROLE_HEADER,
        [[r["name"], r["actor"], r["gender"], r["bio"], r["lines"],
          r["chapters"], r["alias"]] for r in rows],
        fills=[r["color"] for r in rows],
        widths=[18, 14, 7, 46, 9, 10, 26],
        num_cols=(4, 5),
        sheet="角色表")


def selftest():
    result = {"chapters": {"测试": {
        "cast": [{"name": "甲", "gender": "男", "level": "主角", "desc": "少年"}],
        "blocks": {"2": {"line": 2, "kind": "mixed", "pred": "甲"}}}}}
    c = color_map(result)
    assert c["甲"][0] and len(c["甲"][0]) == 6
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

    # 角色表：xlsx，七列不带序号与配色 HEX，整行染这个角色的底色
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
                      "1", "1", "梅维斯"], got[1]
    # 小传缺失时留空，不拿 desc（判定时记的一句原文）顶替——两者不是一回事
    assert _bio_text(None) == "" and _bio_text({"age": "老年"}) == "老年"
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
    assert rewrite_labels_docx(src, A, G) == 1
    with zipfile.ZipFile(src) as z:
        assert "【甲-张三-男】" in z.read("word/document.xml").decode("utf-8")
    os.remove(src)
    print("role_render selftest: 通过")


if __name__ == "__main__":
    selftest()
