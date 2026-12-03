#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""最小 xlsx 写出：一张表、表头带底色、每行按角色染底色、冻结首行、开筛选。

为什么不用 openpyxl：交付包里的 python 是精简运行时，没装这个库；为了一张表塞
进十几兆的依赖不划算。docx 一直是手写 OOXML（docx_comment / role_render），
xlsx 同样只是一个 zip + 几个 XML，写出来 Excel / WPS / 在线表格都能打开。

只支持本项目要用的那一小片：
  · 一种字体、一个表头样式、每行一个纯色底纹；
  · 数字列写数值，其余写内联字符串（inlineStr，省掉 sharedStrings 部件）。
"""
import io
import re
import zipfile
from xml.sax.saxutils import escape

_FONT = "Microsoft YaHei"
_FG = "262626"          # 正文深灰：浅底色上都读得清
_HEAD_FG = "1A1A1A"
_HEAD_BG = "EFEAE0"     # 与关于页淡底同一支

# XML 1.0 不允许的控制字符；混进去 Excel 会判「文件已损坏」
_BAD = re.compile("[%s]" % "".join(
    [chr(c) for c in list(range(0, 9)) + list(range(11, 13)) + list(range(14, 32))]))


def _t(v):
    """单元格文字：去控制字符、去首尾空白以外的换行保留（改名换行会错行，转空格）。"""
    s = "" if v is None else str(v)
    s = _BAD.sub("", s).replace("\r\n", "\n").replace("\r", "\n")
    return s


def _c(ref, s, v=None, num=False):
    """一个 <c>：空值也写出来，否则该格没有底色，整行看着断一截。"""
    if v is None or v == "":
        return '<c r="%s" s="%d"/>' % (ref, s)
    if num:
        # 数字列也允许放文本：角色表里「4*」表示有推断补的句子，写进 <v> 会让
        # Excel 当非法数字，整格显示空白。数字才走 <v>，其余按文本写。
        try:
            float(str(v))
            return '<c r="%s" s="%d"><v>%s</v></c>' % (ref, s, v)
        except (TypeError, ValueError):
            pass
    return ('<c r="%s" s="%d" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>'
            % (ref, s, escape(_t(v))))


def _col(i):
    """0 → A，25 → Z，26 → AA。"""
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def write_sheet(path, header, rows, fills=None, widths=None,
                wrap_cols=(), num_cols=(), sheet="角色表", title_rows=None):
    """header=[列名]，rows=[[值…]]，fills=[每行底色 "RRGGBB" 或 None]（与 rows 等长）。

    widths 给列宽（字符数）；wrap_cols 是会自动换行的列下标（0 起）；
    num_cols 是写数值的列；title_rows 预留（多行表头时指定数据起始行号）。
    """
    rows = list(rows or [])
    fills = list(fills or [])
    ncol = max([len(header or [])] + [len(r) for r in rows] or [1])
    if not ncol:
        ncol = 1

    # 底色去重：同一个颜色只占一格样式，200 个角色一般也就十几个色
    palette, order = {}, []
    for f in fills:
        c = (f or "").upper().strip()
        if c and c not in palette:
            palette[c] = 0                   # 先占位，建 fills 时再回填真实下标
            order.append(c)

    fonts, fills_xml, xfs = [], [], []
    # 0：正文  1：表头
    fonts.append('<font><sz val="11"/><color rgb="FF%s"/><name val="%s"/></font>' % (_FG, _FONT))
    fonts.append('<font><b/><sz val="11"/><color rgb="FF%s"/><name val="%s"/></font>' % (_HEAD_FG, _FONT))
    fills_xml.append('<fill><patternFill patternType="none"/></fill>')
    fills_xml.append('<fill><patternFill patternType="gray125"/></fill>')
    fills_xml.append('<fill><patternFill patternType="solid"><fgColor rgb="FF%s"/>'
                     '<bgColor indexed="64"/></patternFill></fill>' % _HEAD_BG)
    for c in order:
        # 下标必须取真实位置：前面已经有 none / gray125 / 表头三个 fill，
        # 从 1 开始数会让每行都指到 white 或 gray125（Excel 里看就是没底色）。
        palette[c] = len(fills_xml)
        fills_xml.append('<fill><patternFill patternType="solid"><fgColor rgb="FF%s"/>'
                         '<bgColor indexed="64"/></patternFill></fill>' % c)
    HEAD_FILL = 2

    def xf(font, fill, wrap=False, border=0, h=None):
        al = '<alignment vertical="center"%s%s/>' % (
            ' wrapText="1"' if wrap else "", ' horizontal="%s"' % h if h else "")
        xfs.append('<xf numFmtId="0" fontId="%d" fillId="%d" borderId="%d" xfId="0" '
                   'applyFont="1" applyFill="1" applyAlignment="1">%s</xf>'
                   % (font, fill, border, al))
        return len(xfs) - 1

    xf(0, 0)                                  # 0 默认
    xf(1, HEAD_FILL, border=1, h="center")    # 1 表头
    plain_row = xf(0, 0)                      # 2 无底色的数据行
    row_style = {}
    for c in order:
        row_style[c] = xf(0, palette[c])

    borders_xml = ('<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>'
                   '<border><left/><right/><top/><bottom style="thin"><color rgb="FFDDD8CE"/>'
                   '</bottom><diagonal/></border></borders>')

    # ---- sheet ----
    head_h = 24
    xml = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">']
    last_ref = "%s%d" % (_col(ncol - 1), len(rows) + 1)
    xml.append('<dimension ref="A1:%s"/>' % last_ref)
    xml.append('<sheetViews><sheetView workbookViewId="0" tabSelected="1">'
               '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
               '<selection pane="bottomLeft" activeCell="A2" sqref="A2"/></sheetView></sheetViews>')
    xml.append('<sheetFormatPr defaultRowHeight="18"/>')
    widths = list(widths or [])
    if widths:
        cols = []
        for i, w in enumerate(widths[:ncol]):
            cols.append('<col min="%d" max="%d" width="%s" customWidth="1"/>' % (i + 1, i + 1, w))
        xml.append("<cols>%s</cols>" % "".join(cols))
    xml.append('<sheetData>')

    # 表头
    cells = "".join(_c("%s1" % _col(i), 1, h) for i, h in enumerate(header))
    xml.append('<row r="1" ht="%d" customHeight="1">%s</row>' % (head_h, cells))

    for ri, row in enumerate(rows):
        r = ri + 2
        style = row_style.get((fills[ri] or "").upper().strip(), plain_row) if ri < len(fills) else plain_row
        cs = []
        for ci in range(ncol):
            v = row[ci] if ci < len(row) else None
            cs.append(_c("%s%d" % (_col(ci), r), style, v, num=ci in num_cols))
        xml.append('<row r="%d">%s</row>' % (r, "".join(cs)))
    xml.append("</sheetData>")

    if rows or header:
        xml.append('<autoFilter ref="A1:%s"/>' % last_ref)
    xml.append("</worksheet>")
    sheet_xml = "".join(xml)

    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<fonts count="%d">%s</fonts>'
              '<fills count="%d">%s</fills>'
              '%s'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="%d">%s</cellXfs>'
              '<cellStyles count="1"><cellStyle name="常规" xfId="0" builtinId="0"/></cellStyles>'
              '</styleSheet>') % (len(fonts), "".join(fonts),
                                  len(fills_xml), "".join(fills_xml),
                                  borders_xml, len(xfs), "".join(xfs))

    name = re.sub(r"[\[\]:*?/\\]", "_", sheet or "Sheet1")[:31] or "Sheet1"
    workbook = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="%s" sheetId="1" r:id="rId1"/></sheets>'
                '<calcPr calcId="0"/></workbook>') % escape(name)
    wb_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
               '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/'
               '2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
               '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/'
               '2006/relationships/styles" Target="styles.xml"/></Relationships>')
    pkg_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/'
                '2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="xml" ContentType="application/xml"/>'
             '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-'
             'officedocument.spreadsheetml.sheet.main+xml"/>'
             '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-'
             'officedocument.spreadsheetml.worksheet+xml"/>'
             '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-'
             'officedocument.spreadsheetml.styles+xml"/></Types>')

    tmp = path + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("_rels/.rels", pkg_rels)
        z.writestr("xl/workbook.xml", workbook)
        z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        z.writestr("xl/styles.xml", styles)
        z.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    import os
    os.replace(tmp, path)
    return len(rows)


# ---------------------------------------------------------------------------
# 读：只读回「角色名 / 演员」两列，用于把用户在 Excel 里改过的表重新导进来。
# 不做通用 xlsx 解析——只认自家写出去的那张表（inlineStr + sheet1）。
# ---------------------------------------------------------------------------
def read_sheet(path, max_rows=5000):
    """返回 [[单元格文本…]]，行序同表；读不出来返回 []。"""
    import xml.etree.ElementTree as ET
    NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    try:
        with zipfile.ZipFile(path) as z:
            shared = []
            if "xl/sharedStrings.xml" in z.namelist():
                sroot = ET.fromstring(z.read("xl/sharedStrings.xml"))
                for si in sroot.findall(NS + "si"):
                    shared.append("".join(t.text or "" for t in si.iter(NS + "t")))
            root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    except Exception:
        return []
    out = []
    for row in root.iter(NS + "row"):
        vals = []
        for c in row.findall(NS + "c"):
            t = c.get("t") or ""
            if t == "inlineStr":
                txt = "".join(x.text or "" for x in c.iter(NS + "t"))
            elif t == "s":
                v = c.find(NS + "v")
                try:
                    txt = shared[int(v.text)] if v is not None else ""
                except (ValueError, IndexError):
                    txt = ""
            else:
                v = c.find(NS + "v")
                txt = (v.text or "") if v is not None else ""
            ref = c.get("r") or ""
            m = re.match(r"([A-Z]+)(\d+)", ref)
            if m:
                col = 0
                for ch in m.group(1):
                    col = col * 26 + (ord(ch) - 64)
                while len(vals) < col - 1:
                    vals.append("")
            vals.append(txt)
        out.append(vals)
        if len(out) >= max_rows:
            break
    return out


def selftest():
    import os
    import tempfile
    import xml.etree.ElementTree as ET
    p = os.path.join(tempfile.gettempdir(), "xlsx_out_selftest.xlsx")
    n = write_sheet(p, ["角色名", "声音演员", "性别", "台词数"],
                    [["德亚", "张三", "男", 18], ["卡米尔", "", "女", 55],
                     ["路人甲", "李四", "男", 2]],
                    fills=["83D529", "4A32829", "296883"], widths=[16, 14, 8, 10],
                    num_cols=(3,))
    assert n == 3, n
    with zipfile.ZipFile(p) as z:
        names = set(z.namelist())
        assert "[Content_Types].xml" in names and "xl/styles.xml" in names
        for part in names:
            if part.endswith(".xml") or part.endswith(".rels"):
                ET.fromstring(z.read(part))     # 每个部件都得是合法 XML
        sx = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert 'state="frozen"' in sx and "<autoFilter" in sx
        assert 't="inlineStr"' in sx and '<v>18</v>' in sx
        # 底色写在 styles 里，每行引到不同样式
        st = z.read("xl/styles.xml").decode("utf-8")
        assert "FF83D529" in st and "FF4A32829" in st
        # 光有色值不够：单元格 s → cellXfs → fillId → fills 整条链都得指对，
        # 否则 Excel 打开是白底（2026-11-30 实测踩过）。
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        sh = ET.fromstring(sx)
        root = ET.fromstring(st)
        xfs = root.findall(ns + "cellXfs/" + ns + "xf")
        fills_el = root.findall(ns + "fills/" + ns + "fill")

        def cell_fill(ref):
            c = [x for x in sh.iter(ns + "c") if x.get("r") == ref][0]
            fid = int(xfs[int(c.get("s"))].get("fillId"))
            return fills_el[fid].find(".//" + ns + "fgColor").get("rgb")

        assert cell_fill("A2") == "FF83D529", cell_fill("A2")
        assert cell_fill("A3") == "FF4A32829", cell_fill("A3")
    got = read_sheet(p)
    assert got[0][:4] == ["角色名", "声音演员", "性别", "台词数"], got[0]
    assert got[1][0] == "德亚" and got[1][3] == "18", got[1]
    os.remove(p)
    print("xlsx_out selftest: 通过")


if __name__ == "__main__":
    selftest()
