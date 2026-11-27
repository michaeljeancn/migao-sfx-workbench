#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Word 批注（comments.xml）：把「原文是什么、为什么改」写在正文旁边。

用户口径（11-10 定样式，2026-11-26 重申）：修正**不改原文**，只贴一条批注，
让用户自己判断要不要改回来。所以批注不是日志，是给人看的说明，锚在正文那一段上。

做法与 11-10 那份改稿一致（`word/comments.xml` + `commentRangeStart/End` +
`commentReference`），只是这次由应用自己生成：
  * 保留原稿自带的批注（改稿里有 18 条），新批注 id 接着往后排；
  * 原稿没有 comments.xml 时补一份，并把 rels / Content_Types / 样式一并补齐；
  * 锚点按**段落**：Word 里一段一锚，跨 run 也稳（11-10 就是这么做的）。

零第三方依赖：只拼 XML 字符串，ET 部分由调用方传入已解析的元素。
"""
import datetime
import re
from xml.sax.saxutils import escape

NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
AUTHOR = "校对"
INITIALS = "JD"

_ID_RE = re.compile(r'<w:comment\s[^>]*w:id="(\d+)"')

# 原稿没带批注时，要把这三样补进包里，否则 Word 打开会报「内容不可读」。
CONTENT_TYPES_OVERRIDE = (
    '<Override PartName="/word/comments.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.'
    'comments+xml"/>')
RELS_ENTRY = (
    '<Relationship Id="rIdComments" Type="http://schemas.openxmlformats.org/'
    'officeDocument/2006/relationships/comments" Target="comments.xml"/>')
STYLES_SNIPPET = (
    '<w:style w:type="paragraph" w:styleId="CommentText"><w:name w:val="annotation text"/>'
    '<w:basedOn w:val="Normal"/><w:rPr><w:sz w:val="20"/></w:rPr></w:style>'
    '<w:style w:type="character" w:styleId="CommentReference">'
    '<w:name w:val="annotation reference"/><w:rPr><w:sz w:val="16"/></w:rPr></w:style>')

HEAD = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:comments xmlns:w="%s">' % NS)


def now_iso():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ")


def max_id(xml):
    """原稿里已有的最大批注 id；没有批注返回 0。"""
    ids = [int(m) for m in _ID_RE.findall(xml or "")]
    return max(ids) if ids else 0


def comment_xml(cid, text, author=AUTHOR, date=None, initials=INITIALS):
    """一条批注。正文里换行会撑坏批注框，统一压成单段。"""
    t = re.sub(r"\s*\n\s*", " ", str(text or "")).strip()
    return ('<w:comment w:id="%d" w:author="%s" w:date="%s" w:initials="%s">'
            '<w:p><w:r><w:t xml:space="preserve">%s</w:t></w:r></w:p></w:comment>'
            % (cid, escape(author), date or now_iso(), escape(initials), escape(t)))


def merge_comments(old_xml, texts, author=AUTHOR, date=None, initials=INITIALS):
    """把若干条批注并进已有 comments.xml，返回 (新 xml, [(id, 文字)])。

    `texts` 按顺序分配 id：原稿最大 id + 1 起，绝不覆盖原有 18 条。
    """
    date = date or now_iso()
    base = old_xml or HEAD + "</w:comments>"
    nid = max_id(base)
    items = []
    for t in texts or []:
        nid += 1
        items.append((nid, t))
    add = "".join(comment_xml(cid, t, author, date, initials) for cid, t in items)
    if "</w:comments>" not in base:                 # 极端情况：部件残缺，重建外壳
        base = HEAD + base + "</w:comments>"
    return base.replace("</w:comments>", add + "</w:comments>"), items


def anchor_el(p, cid, ns=NS):
    """把整段包进 commentRangeStart…commentRangeEnd（元素版，供 ET 路径）。

    顺序按 11-10 那份改稿：**引用 run 在 commentRangeEnd 之前**（Word 正常显示）。
    """
    import xml.etree.ElementTree as ET
    start = ET.Element("{%s}commentRangeStart" % ns)
    start.set("{%s}id" % ns, str(cid))
    ref_run = ET.Element("{%s}r" % ns)
    rpr = ET.SubElement(ref_run, "{%s}rPr" % ns)
    rst = ET.SubElement(rpr, "{%s}rStyle" % ns)
    rst.set("{%s}val" % ns, "CommentReference")
    ref = ET.SubElement(ref_run, "{%s}commentReference" % ns)
    ref.set("{%s}id" % ns, str(cid))
    end = ET.Element("{%s}commentRangeEnd" % ns)
    end.set("{%s}id" % ns, str(cid))
    pos = 1 if p.find("{%s}pPr" % ns) is not None else 0
    p.insert(pos, start)
    p.append(ref_run)
    p.append(end)
    return p


def markers(cid):
    """(起始标记, 结束标记+引用) 两段字符串，供自己拼段落的渲染器（flat）。"""
    if not cid:
        return "", ""
    start = '<w:commentRangeStart w:id="%d"/>' % cid
    end = ('<w:r><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr>'
           '<w:commentReference w:id="%d"/></w:r><w:commentRangeEnd w:id="%d"/>'
           % (cid, cid))
    return start, end


def selftest():
    old = (HEAD + '<w:comment w:id="7" w:author="X" w:initials="X"><w:p/></w:comment>'
           + "</w:comments>")
    x, items = merge_comments(old, ["甲", "乙"], date="2026-11-26T00:00:00Z")
    assert [i for i, _t in items] == [8, 9], items
    assert x.count("<w:comment ") == 3
    assert "甲" in x and 'w:id="7"' in x
    x2, items2 = merge_comments(None, ["只有一条"])
    assert items2[0][0] == 1 and x2.startswith("<?xml") and "只有一条" in x2
    s, e = markers(3)
    assert 'w:id="3"' in s and "commentRangeEnd" in e
    assert markers(0) == ("", "")
    print("docx_comment selftest: 通过")


if __name__ == "__main__":
    selftest()
