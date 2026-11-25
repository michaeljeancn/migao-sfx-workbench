#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""画本与全书角色表：把角色判定结果写回原稿副本，原稿永远只读。

画本 = 原稿逐字不变，只在每个对白块前插入【角色-性别(-OS)】着色前缀；
角色表 = CSV，与画本同源（台词数/出场章数从同一份判定结果统计）。

配色按角色名稳定派生，不写死书名、不写死角色；深浅两套底色都保证字可读。
"""
import colorsys
import csv
import hashlib
import io
import os
import re
import zipfile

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
    label = "【%s%s】" % (who, suffix)
    return ('<w:r><w:rPr><w:color w:val="%s"/><w:shd w:val="clear" '
            'w:color="auto" w:fill="%s"/></w:rPr>'
            '<w:t xml:space="preserve">%s</w:t></w:r>') % (fg, bg, label)


def write_painted_docx(script_path, result, out_path):
    """复制原稿全部部件，仅在对白段首插一个着色前缀 run。返回插入数。"""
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
    new_xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = new_xml if item.filename == "word/document.xml" else zin.read(item.filename)
            zout.writestr(item, data)
    return inserted


def write_role_csv(result, out_path):
    """全书角色分配表；台词数与出场章数从同一份判定结果统计。"""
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
    fields = ["序号", "CV", "角色名", "性别", "层级", "角色描述",
              "台词数", "出场章数", "配色HEX", "别名"]
    with io.open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(fields)
        for i, nm in enumerate(sorted(rows), 1):
            e = seen.get(nm) or {}
            r = rows[nm]
            w.writerow([i, e.get("cv") or "", nm, e.get("gender") or "",
                        e.get("level") or "", e.get("desc") or "",
                        r["lines"], len(r["chapters"]), colors.get(nm, ("", ""))[0], ""])
    return len(rows)


def selftest():
    result = {"chapters": {"测试": {
        "cast": [{"name": "甲", "gender": "男", "level": "主角", "desc": "少年"}],
        "blocks": {"2": {"line": 2, "kind": "mixed", "pred": "甲"}}}}}
    c = color_map(result)
    assert c["甲"][0] and len(c["甲"][0]) == 6
    assert re.match(r"<w:r>", _prefix_run("甲", "男", False, c))
    print("role_render selftest: 通过")


if __name__ == "__main__":
    selftest()
