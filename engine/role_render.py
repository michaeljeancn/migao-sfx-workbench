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
import csv
import hashlib
import io
import os
import re
import zipfile
from xml.sax.saxutils import escape

import docx_comment as DC

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def color_map(result):
    """{角色名: (字色HEX, 底色HEX)}，同名全书一致。"""
    names = set()
    for ch in result["chapters"].values():
        for b in ch["blocks"].values():
            if b.get("pred") and b["pred"] != "未定":
                names.add(b["pred"])
    out = {}
    for name in sorted(names):
        h = int(hashlib.sha256(name.encode("utf-8")).hexdigest()[:8], 16) / 0xFFFFFFFF
        r, g, b = colorsys.hls_to_rgb(h, 0.34, 0.52)
        fg = "%02X%02X%02X" % (int(r * 255), int(g * 255), int(b * 255))
        r, g, b = colorsys.hls_to_rgb(h, 0.92, 0.55)
        bg = "%02X%02X%02X" % (int(r * 255), int(g * 255), int(b * 255))
        out[name] = (fg, bg)
    return out


def _prefix_run(who, gender, is_os, colors):
    fg, bg = colors.get(who, ("333333", "F2F2F2"))
    suffix = "-%s" % gender if gender else ""
    if is_os:
        suffix += "-OS"
    label = "【%s%s】" % (escape(str(who)), escape(str(suffix)))
    return ('<w:r><w:rPr><w:color w:val="%s"/><w:shd w:val="clear" '
            'w:color="auto" w:fill="%s"/></w:rPr>'
            '<w:t xml:space="preserve">%s</w:t></w:r>') % (fg, bg, label)


def _by_line(comments):
    """[(行号, 文字)] → {行号: 文字}；同一段落了多条就并成一条。"""
    out = {}
    for c in comments or []:
        ln = int(c.get("line") or 0)
        if ln <= 0 or not c.get("text"):
            continue
        out[ln] = (out[ln] + " " if ln in out else "") + c["text"]
    return out


def write_painted_docx(script_path, result, out_path, comments=None):
    """复制原稿全部部件，仅在对白段首插一个着色前缀 run。返回插入数。

    comments=[{line, text}] 时顺带贴批注（锚在整段上，原稿自带的批注不动）。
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
    colors = color_map(result)
    names = {}
    for ch in result["chapters"].values():
        for e in ch.get("cast") or []:
            if e.get("name") and e["name"] not in names:
                names[e["name"]] = e
    inserted = 0
    for idx, node in enumerate(paras, 1):
        b = blocks.get(idx)
        # 原稿已带【角色-性别】前缀的块不再插，避免重复；它的颜色本来就在源 run 里。
        if not b or not b.get("pred") or b["pred"] == "未定" or b.get("labeled"):
            continue
        if b["pred"] in names:
            label = re.sub(r"[^A-Za-z\u4e00-\u9fa5]", "", str(names[b["pred"]].get("cv") or ""))[:2]
            gender = str(names[b["pred"]].get("gender") or "")
            gender = "男" if "男" in gender else ("女" if "女" in gender else label[:1])
        else:
            gender = ""
        frag = ('<root xmlns:w="%s">' % W[1:-1]
                + _prefix_run(b["pred"], gender, b["kind"] == "inner", colors)
                + "</root>")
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


def write_painted_flat_docx(data, result, out_path, comments=None):
    """txt/md/doc/odt 没有 OOXML 底本：按同一套角色前缀重排成可打开的画本。

    comments=[{line, text}] 时把批注一并写进包里（这类来源没有原稿批注）。
    """
    blocks = {}
    for ch in result.get("chapters", {}).values():
        for ln, b in ch.get("blocks", {}).items():
            blocks[str(ln)] = b
    colors = color_map(result)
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
            prefix = ""
            b = blocks.get(str(p.get("line")))
            if b and b.get("pred") and b["pred"] != "未定" and not b.get("labeled"):
                who = b["pred"]
                if who in names:
                    label = re.sub(r"[^A-Za-z\u4e00-\u9fa5]", "",
                                   str(names[who].get("cv") or ""))[:2]
                    gender = str(names[who].get("gender") or "")
                    gender = "男" if "男" in gender else ("女" if "女" in gender else label[:1])
                else:
                    gender = ""
                prefix = _prefix_run(who, gender, b.get("kind") == "inner", colors)
                inserted += 1
            body.append(_flat_para(p.get("clean") or p.get("text") or "",
                                   prefix, bool(p.get("sep")),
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


def write_role_csv(result, out_path, table=None, actors=None):
    """全书角色分配表；台词数与出场章数从同一份判定结果统计。

    table 给定时把「同一人的其他叫法」写进别名列；其中原文写错的那种标出
    「原文误写」，与画本里的批注对上号——用户在表里也能一眼看到要改哪里。
    actors 是「角色 → 演员」，来自项目里的演员分配；它不存进判定缓存，
    每次出稿现并，所以后补演员、换演员都不需要重判，也不会被判定覆盖。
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
    colors = color_map(result)
    alias = {}
    if table is not None:
        for a, v in (table.aliases or {}).items():
            to = v.get("to") or a
            mark = "（原文误写）" if v.get("bad") else ""
            alias.setdefault(to, []).append(a + mark)
    fields = ["序号", "CV", "角色名", "性别", "层级", "角色描述",
              "台词数", "出场章数", "配色HEX", "别名"]
    with io.open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(fields)
        for i, nm in enumerate(sorted(rows), 1):
            e = seen.get(nm) or {}
            r = rows[nm]
            cv = (actors or {}).get(nm) or e.get("cv") or ""
            w.writerow([i, cv, nm, e.get("gender") or "",
                        e.get("level") or "", e.get("desc") or "",
                        r["lines"], len(r["chapters"]), colors.get(nm, ("", ""))[0],
                        "；".join(alias.get(nm) or [])])
    return len(rows)


def selftest():
    result = {"chapters": {"测试": {
        "cast": [{"name": "甲", "gender": "男", "level": "主角", "desc": "少年"}],
        "blocks": {"2": {"line": 2, "kind": "mixed", "pred": "甲"}}}}}
    c = color_map(result)
    assert c["甲"][0] and len(c["甲"][0]) == 6
    assert re.match(r"<w:r>", _prefix_run("甲", "男", False, c))
    import tempfile
    flat = os.path.join(tempfile.gettempdir(), "role_render_flat_selftest.docx")
    n = write_painted_flat_docx(
        {"chapters": [{"title": "测试", "paragraphs": [
            {"line": 2, "text": "甲开口。", "clean": "甲开口。"}]}]},
        result, flat)
    assert n == 1 and zipfile.is_zipfile(flat)
    with zipfile.ZipFile(flat) as z:
        assert "【甲" in z.read("word/document.xml").decode("utf-8")
    os.remove(flat)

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

    # 角色表：别名列写出「原文误写」，与画本批注对得上
    class _T(object):
        aliases = {"梅维斯": {"to": "梅薇丝", "bad": {"form": "梅维斯"}}}
    csv_path = os.path.join(tempfile.gettempdir(), "role_render_selftest.csv")
    write_role_csv({"chapters": {"测试": {"cast": [], "blocks": {
        "1": {"pred": "梅薇丝"}}}}}, csv_path, _T())
    with io.open(csv_path, encoding="utf-8-sig") as f:
        body = f.read()
    assert "梅维斯（原文误写）" in body, body
    os.remove(csv_path)
    print("role_render selftest: 通过")


if __name__ == "__main__":
    selftest()
