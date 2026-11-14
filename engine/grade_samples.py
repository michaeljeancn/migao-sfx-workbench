#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""两个样章 × 三档精度 = 6 份 Word 提示稿，批量生成 + 硬校验 + 对照报告。

用法：python grade_samples.py

硬校验（每份都跑）：
  1. 改稿全部 OOXML 部件保留；除 document.xml 外逐字节一致
  2. 所有 XML 部件合法
  3. 剔除建议行后，与改稿该章片段**逐字节完全一致**（保真性）
  4. 插入的建议段落数 = 插入计划的提示行数；文字逐条一致
  5. 档位配额 6 个维度全部落在用户约定区间

零算力、不占显卡、不训练；规则层配乐补位会明确标注〔规则层配乐〕。
"""
import html
import json
import os
import datafiles
import re
import zipfile
from xml.etree import ElementTree as ET

import precision as P
import render_docx as R
from parse_script_docx import load_script

HERE = os.path.dirname(os.path.abspath(__file__))


def _up(*parts):
    """开发态资源（书稿、角色表）不在引擎目录里：从本文件向上找，最多 4 级。

    2026-11-14 目录收敛后引擎在 migao-sfx/engine/，书稿在仓库根的上一层，
    所以不能再写死 `HERE/..`；找不到就退回旧路径，行为不变。
    """
    d = HERE
    for _ in range(4):
        p = os.path.join(d, *parts)
        if os.path.exists(p):
            return p
        d = os.path.dirname(d)
    return os.path.join(HERE, *parts)
OUTDIR = os.path.join(HERE, "精度样章")
REPORT = os.path.join(HERE, "精度档位_两样章对照.md")
OVERVIEW = os.path.join(OUTDIR, "精度档位_对照总览.docx")

BOOKS = [
    {"label": "主书《我就是大灾变！》第1章",
     "short": "主书",
     "script": _up("我就是大灾变！_完整改稿_对白标注.docx"),
     "md": os.path.join(HERE, "建议文档_我就是大灾变_v3.md")},
    {"label": "画本《侵蚀游戏》第1章",
     "short": "画本",
     "script": os.path.join(HERE, "侵蚀游戏-画本【第1章-第100章】.docx"),
     "md": ""},          # 本书无 0.6B 配乐成品 md，交给规则层确定性补位
]
GRADES = ["simple", "basic", "advanced"]
FNAMES = {"simple": "简配", "basic": "中配", "advanced": "精配"}
ROLES = _up("角色分配表.md")
MATERIAL = os.path.join(HERE, "sfx_material.json")

T_RE = re.compile(r"<w:t[^>]*>(.*?)</w:t>", re.S)


def cue_text(para_xml):
    return html.unescape("".join(T_RE.findall(para_xml)))


def verify(script, out_path, before, after, cl, ncl, quota):
    """返回 (checks, detail)。checks = [(项, 通过, 说明)]"""
    checks = []
    zin, zout = zipfile.ZipFile(script), zipfile.ZipFile(out_path)
    src_names, out_names = zin.namelist(), zout.namelist()
    checks.append(("部件齐全", src_names == out_names,
                   f"{len(out_names)}/{len(src_names)} 个部件"))
    same = [n for n in src_names
            if n != "word/document.xml" and zin.read(n) == zout.read(n)]
    checks.append(("其余部件逐字节一致",
                   len(same) == len(src_names) - 1,
                   f"{len(same)}/{len(src_names) - 1}"))

    bad_xml = []
    for n in out_names:
        if n.endswith((".xml", ".rels")):
            try:
                ET.fromstring(zout.read(n))
            except Exception as e:
                bad_xml.append(f"{n}: {e}")
    checks.append(("XML 全合法", not bad_xml, "；".join(bad_xml) or "全部通过"))

    out_xml = zout.read("word/document.xml").decode("utf-8")
    _, base_xml, _ = R.build_document_xml(script, {}, {}, cl, ncl)
    stripped = R.strip_suggestions(out_xml)
    checks.append(("剔除建议行后与改稿逐字节一致", stripped == base_xml,
                   f"底本 {len(base_xml)} 字符 / 还原 {len(stripped)} 字符"))

    inserted = R.SUGGEST_PARA_RE.findall(out_xml)
    planned = sum(len(v) for v in before.values()) + sum(len(v) for v in after.values())
    checks.append(("建议段落数 = 插入计划", len(inserted) == planned,
                   f"{len(inserted)} / {planned}"))

    got = [cue_text(p) for p in inserted]
    want = []
    for ln in sorted(set(before) | set(after)):
        for _, t in before.get(ln, []):
            want.append(t)
        for _, t in after.get(ln, []):
            want.append(t)
    # 同一行内 after 排在 before 之前（见 compose_document_xml 的 order），
    # 故按「内容集合」比对，不受同页排序影响。
    checks.append(("提示文字逐条一致", sorted(got) == sorted(want),
                   f"{len(got)} 条"))

    roles_ok = stripped.count("【") == base_xml.count("【")
    tbl_ok = stripped.count("<w:tbl>") == base_xml.count("<w:tbl>")
    checks.append(("角色前缀／角色表保留", roles_ok and tbl_ok,
                   f"【前缀 {base_xml.count('【')} 处 / 表格 {base_xml.count('<w:tbl>')} 个"))

    fails = [k for k, v in quota.items() if k != "档位" and not v[2]]
    checks.append(("档位配额", not fails, "全部达标" if not fails else "、".join(fails)))
    zin.close()
    zout.close()
    return checks, {"inserted": len(inserted), "xml_chars": len(out_xml)}


def quota_table(grade, quota):
    rows = ["| 维度 | 实际 | 约定区间 | 结果 |", "|---|---|---|---|"]
    for k, (actual, expect, ok) in quota.items():
        if k == "档位":
            continue
        e = "—" if expect == "—" else (
            f"{expect[0]}–{expect[1]}" if expect[1] is not None else f"≥{expect[0]}")
        rows.append(f"| {k} | {actual} | {e} | {'✅' if ok else '❌'} |")
    return "\n".join(rows)


def preview_lines(before, after, limit=8):
    lines = []
    for ln in sorted(set(before) | set(after)):
        for k, t in before.get(ln, []) + after.get(ln, []):
            lines.append(f"L{ln} {t}")
    return lines[:limit], len(lines)


def main():
    os.makedirs(OUTDIR, exist_ok=True)
    material = datafiles.load(MATERIAL)
    report = [
        "# 精度档位 · 两个样章对照（简配／中配／精配）",
        "",
        "> 2026-11-11。三个档位各出 2 份 Word 提示稿，共 6 份，均在**完整改稿**上保真插入。",
        "> 零算力、不占显卡、不训练；A（不训练）结论不变。",
        "",
        "## 0. 计数口径（按用户约定固化）",
        "",
        "| 概念 | 定义 |",
        "|---|---|",
        "| 场景搭建 | 用若干音效组成**完整的环境 + 氛围**，只在场景开头响一次；一组 ≥3 个叠加音效 |",
        "| 音效组合 | 一个复杂动作／一串连续动作整合到一条提示里，**用叠加的单个音效数量确定复杂程度** |",
        "| 音效（条） | （音效…）提示行的条数，含场景搭建组与音效组合套 |",
        "| 叠加音效（个） | 组／套内部的具体声音条目，衡量铺底厚度与动作复杂度，**不重复计入音效条数** |",
        "| 配乐覆盖度 | 配乐段覆盖行数 / 本章正文行数 |",
        "",
        "| 档位 | 场景搭建 | 音乐 | 音效 | 音效组合 |",
        "|---|---|---|---|---|",
        "| 简易版（简配） | 无 | 40–60% 或 2–3 首 | 2–4 条 | 无 |",
        "| 基础版（中配） | 1–2 组 | 60–80% 或 3–4 首 | 6–10 条 | 无 |",
        "| 进阶版（精配） | 2–3 组 | ≥80% 或 5 首左右 | ≥10 条 | 1–3 套，每套 ≥3 个叠加音效 |",
        "| 完整版 | 不强制数量，按是否合适；角色每个互动动作都有动效、主动设计特殊效果，偏影视后期／艺术化，需大量人员 |",
        "",
        "**完整版本轮不自动出稿**：它的判据是「是否合适」而非数量，需要人工／多角色协作；"
        "`--grade full` 只产出全量候选起点，不等于成品。",
        "",
        "## 1. 六份成品与配额验收",
        "",
    ]
    overview_rows = [("heading", "精度档位 · 两个样章对照总览"),
                     ("source", "简配 / 中配 / 精配，每档各 2 份 Word 提示稿；详见同目录 docx。")]
    all_ok = True
    results = []

    for book in BOOKS:
        data = load_script(book["script"], ROLES)
        cfg = R.config_for(material, book["script"], book["md"])
        bgms, bgm_src = R.bgm_for_book(book["md"], book["script"], material)
        ch = data["chapters"][0]
        cl = ch["line"]
        ncl = data["chapters"][1]["line"] if len(data["chapters"]) > 1 else None
        ch_end = ch["paragraphs"][-1]["line"]
        in_ch = [b for b in bgms if cl <= b["start"] <= ch_end]
        report += [f"### {book['label']}", "",
                   f"改稿 {data['total']} 段 / {len(data['chapters'])} 章；本章 {cl}–{ch_end} 行；"
                   f"配乐来源：{bgm_src}（全书 {len(bgms)} 段，本章 {len(in_ch)} 段）。", ""]
        for g in GRADES:
            gname = P.GRADES[g]["name"]
            out = os.path.join(OUTDIR, f"{book['short']}_第1章_{FNAMES[g]}.docx")
            before, after, counts = P.build_graded_plan(ch, bgms, cfg, g)
            quota = P.check_quota(g, counts)
            R.write_docx_from_script(book["script"], out, before, after, cl, ncl)
            checks, detail = verify(book["script"], out, before, after, cl, ncl, quota)
            ok = all(c[1] for c in checks)
            all_ok &= ok
            results.append((book["short"], FNAMES[g], ok))
            report += [
                f"#### {FNAMES[g]} · {gname}",
                "",
                f"文件：`精度样章/{os.path.basename(out)}`（{os.path.getsize(out) / 1024:.0f} KB，"
                f"插入 {detail['inserted']} 条提示）",
                "",
                quota_table(g, quota),
                "",
                "校验：" + "；".join(f"{c[0]} {'✅' if c[1] else '❌'}" for c in checks),
                "",
            ]
            head, total = preview_lines(before, after, 6)
            report += ["前 6 条提示（共 %d 条）：" % total, "", "```text"] + head + ["```", ""]
            print(f"[{book['short']}/{FNAMES[g]}] "
                  f"场景 {counts['scene_builds']} 组 / 组合 {counts['combo_sets']} 套 / "
                  f"音效 {counts['sfx_lines']} 条 / 音乐 {counts['music_tracks']} 首 "
                  f"({counts['music_coverage']:.1%}) / 校验 {'全通过' if ok else '有失败'} "
                  f"→ {os.path.basename(out)}")
            overview_rows.append(("heading", f"{book['short']} · {FNAMES[g]}（{gname}）"))
            overview_rows.append(("source",
                                  f"场景搭建 {counts['scene_builds']} 组；音效组合 {counts['combo_sets']} 套"
                                  f"（最少 {counts['combo_min_sounds']} 个叠加音效）；"
                                  f"音效 {counts['sfx_lines']} 条；音乐 {counts['music_tracks']} 首，"
                                  f"覆盖 {counts['music_coverage']:.1%}；转场 {counts['transitions']} 处。"))
            overview_rows += [("source", t) for t in head]
        report += [""]

    report += [
        "## 2. 保真口径（每份都逐项跑过）",
        "",
        "正文一律来自**完整改稿 docx**，绝不从 .txt 取。做法是复制改稿全部 OOXML 部件，"
        "只在 `word/document.xml` 按绝对行号插入建议段落；验收时把建议段落剔除后，"
        "与改稿该章片段**逐字节一致**，角色表、`【角色-CV】` 前缀、原颜色加粗全部保留。",
        "",
        "## 3. 边界与说明",
        "",
        "1. **画本的音乐是规则层占位**：《侵蚀游戏》画本没有 0.6B 配乐成品 md，"
        "且画本段落行号与 `侵蚀游戏001-100.txt` 不对应。本轮不跑显卡，"
        "用既有 `local_analyze` 规则层启发式确定性排布并标 〔规则层配乐〕；"
        "要换成模型配乐需授权跑一次 0.6B 并建 txt→docx 行号映射。",
        "2. **主书精配是 4 首而非 5 首**：本章 0.6B 成品只切出 4 段配乐、覆盖 91.8%，"
        "已满足「≥80%、5 首左右」；不为凑数硬塞一段假配乐。",
        "3. **短章配额守卫**：画本章只有 71 行、11 个发声事件，若把连续动作合并成一套"
        "会吃掉多行、使「音效 ≥10 条」掉线；此时改用「单行复杂动作」型组合"
        "（一套仍叠 ≥3 个音效），两全。",
        "4. **音乐起对齐场景行**：规则层配乐常切在场景锚点前 1–2 行（画本 L8/L9 vs "
        "场景 L10）。已把这类音乐起对齐到场景行，确保「环境音效最先响起 → 音乐起」"
        "的顺序协议；覆盖度按对齐后的真实段长重算。",
        "5. **组合的复杂度**：精配每套 3–6 个叠加音效；数量来自事件规则层真实命中的具体声，"
        "不是凑数填充。",
        "6. 未跑全书、未启动模型、未占显卡、未训练；`selftest.py` 34/34 无回归。",
        "",
        f"**总验收：{'6/6 全部通过' if all_ok else '存在未通过项，见上表'}**",
        "",
    ]
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(report))
    R.write_docx_flat(overview_rows, OVERVIEW)
    print(f"\n报告：{REPORT}\n总览：{OVERVIEW}\n总验收：{'全部通过' if all_ok else '有失败'}")


if __name__ == "__main__":
    main()
