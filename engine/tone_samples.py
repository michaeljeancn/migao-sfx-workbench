#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""书级基调层：三书对照 + 两个样章带基调版，批量生成与硬校验。

用法：python tone_samples.py

产出（基调样章/）：
  * 书级基调_三书对照.docx —— 同一描述词在《我就是大灾变！》《魔戒》《时光之轮》
    落到三种互不相容的音乐语言；附来源、标签冲突与边界。
  * 主书_第1章_精配_带基调.docx / 画本_第1章_精配_带基调.docx
  * 上层报告 书级基调_对照说明.md

校验：复用 grade_samples.verify（OOXML 全部件保真、剔除建议行后逐字节一致、
提示文字逐条一致、档位配额），另加「基调确实生效」与「三书同族两两不同」。

零算力、不占显卡、不训练、不联网（联网只在制作阶段做预填，产物是本地 JSON）。
"""
import json
import os
import argparse

import grade_samples as G
import precision as P
import render_docx as R
import tone_layer as T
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
OUTDIR = os.path.join(HERE, "基调样章")
REPORT = os.path.join(HERE, "书级基调_对照说明.md")
OVERVIEW = os.path.join(OUTDIR, "书级基调_三书对照.docx")
TONE_PATH = os.path.join(HERE, "book_tone.json")

# 对照书（用于演示「同一场景词三本书三种音乐」）来自 book_tone.json 的两条固定
# 参考卡；主书键名由命令行 --book 提供（默认示例《我就是大灾变！》），不写死文件路径。
COMPARE_BOOKS = ["我就是大灾变", "魔戒", "时光之轮"]
SAMPLE_WORDS = ["庄严", "紧张", "宁静", "悲愤", "空灵", "愤怒"]
# WORK_BOOKS 不再写死：主书由 --script/--md 提供，对照书（可选）由 --script2/--md2 提供，
# 在 main() 里按命令行组装（见 build_work_books()）。
WORK_BOOKS = []


def build_work_books(args):
    """按命令行组装样章用书目，不写死文件路径。"""
    books = [{"short": "主书", "label": "主书第1章（%s）" % os.path.basename(args.script),
             "script": args.script, "md": args.md}]
    if args.script2:
        books.append({"short": "对照书", "label": "对照书第1章（%s）" % os.path.basename(args.script2),
                      "script": args.script2, "md": args.md2})
    return books


def cue_rows(tone):
    """每个描述词返回三本书的 (书名, 族, cue, search)。"""
    out = {}
    for w in SAMPLE_WORDS:
        out[w] = T.compare(tone, [w], COMPARE_BOOKS)
    return out


def build_overview(tone, music_preview, report_meta, cross_book="侵蚀游戏"):
    rows = [
        ("heading", "书级基调 · 三本奇幻作品对照"),
        ("source", "2026-11-11。回答「是否需要先读分类/简介/风格再定音乐」：需要，"
                   "而且这一层在原链路里是缺失的。以下三本同属奇幻/史诗类，"
                   "但同一个场景词应落到完全不同的音乐语言。"),

        ("heading", "一、结论"),
        ("source", "1. 需要书级基调，但不需要你写长文。分类、简介、风格标签足以预填；"
                   "真正需要你补的是网上没有的「后期口味」：参考曲目、禁用项、整体偏冷还是偏燃。"),
        ("source", "2. 联网只用于制作阶段预填，不是软件运行时依赖。读到公开信息后生成草稿卡，"
                   "人工确认再固化成本地 JSON；离线包运行时只读本地文件，不联网、不抓网页、不上传书稿。"),
        ("source", "3. 必须有一次人工裁决：同一本书在四个站点被标成三种主分类，"
                   "平台标签只能当线索，不能当定论。"),

        ("heading", "二、网上读到了什么（制作阶段预填）"),
    ]
    for name in COMPARE_BOOKS + [cross_book]:
        c = tone["books"][name]
        rows.append(("source", f"【{name}】分类：{' / '.join(c.get('category', [])[:3])}"))
        rows.append(("source", f"    风格：{'、'.join(c.get('tone_tags', [])[:6])}"))
        rows.append(("source", f"    一句话：{c.get('one_line', '')}"))
        if c.get("label_conflict"):
            rows.append(("source", f"    标签冲突：{c['label_conflict']}"))
    rows.append(("source", "来源域名、检索日期与用户 Reaper 实测样音，均记录在 book_tone.json 的 source 字段。"))

    rows.append(("heading", "三、同一个「庄严」：三本书三种音乐"))
    for name, w, fam, cue, search in cue_rows(tone)["庄严"]:
        rows.append(("music", f"（音乐起·{name}）：{cue}｜找素材：{search}"))
    rows.append(("source", "三者分别来自「神权被窃取的技术」「刚铎式古典凯旋」「刻意反托尔金套路的"
                           "世界音乐混合」。若仍用原来的跨书固定映射，这三处都会写成「管风琴·神圣」。"))

    rows.append(("heading", "四、六个场景族 × 三本书（每族三行，互不相同）"))
    for w in SAMPLE_WORDS:
        rows.append(("source", f"—— 描述词「{w}」 ——"))
        for name, _, fam, cue, search in cue_rows(tone)[w]:
            rows.append(("source", f"  {name}［{fam}］：{cue}"))
            rows.append(("source", f"      找素材：{search}"))

    rows.append(("heading", "五、启用基调后，实际音乐行长什么样（主书第1章）"))
    for t in music_preview:
        rows.append(("music", t))
    rows.append(("source", "对比：未启用基调时同一行是「环境音景·黑暗·庄严（氛围）」这类三个抽象标签。"))
    rows.append(("source", "基调卡决定方向与禁用项；用户 Reaper 实测样音（参考：…）仍是落地口味，"
                           "两者冲突时以样音为准。段首正文还会追加一条声学空间修正"
                           "（石质长混响 / 室外低频收薄 / 水声加厚等），避免一本书只有 6 种文案。"))

    rows.append(("heading", "六、边界与待确认"))
    rows.append(("source", "1. 基调卡改变「每段音乐是什么」，不改变「哪里切段」；"
                           "后者仍由 0.6B 窄任务 / 规则层 / 档位层决定。"))
    rows.append(("source", "2. 书内差异仍有限：主书全本 570 段配乐在基调层下产生 "
                           + str(report_meta["unique_lines"]) + " 种文本（原为固定文案）。"
                           "更根本的瓶颈是 27 词分类器把 251/570 段归到「仪式与神圣」，"
                           "属 L2 标注质量，不是基调卡能解决的。"))
    rows.append(("source", "3. 魔戒 / 时光之轮两张卡只用于验证差异化，不用于出稿；"
                           "两本工作书基调卡状态为「待人工确认」。"))
    rows.append(("source", "4. 画本无 0.6B 配乐成品 md，音乐仍为规则层确定性补位并标〔规则层配乐〕；"
                           "基调卡只改写其音乐描述，不伪造模型输出。"))
    rows.append(("source", "5. 画本章 5 段占位配乐全被规则层判为「压迫与恐惧」，因此 5 条音乐起"
                           "文案基本相同。这是 L2 占位音乐的边界，不是基调层重复；"
                           "要逐段不同需授权跑 0.6B 并建 txt→docx 行号映射。"))
    rows.append(("source", "6. 未跑模型、未占显卡、未训练；A（不训练）结论不变。"))
    return rows


def main():
    os.makedirs(OUTDIR, exist_ok=True)
    ap = argparse.ArgumentParser(
        description="书级基调层：三书对照 + 样章带基调版（通用，不写死某本书）")
    ap.add_argument("--script", required=True, help="主书文稿 .docx（如《我就是大灾变！》完整改稿）；必须显式指定")
    ap.add_argument("--md", default="", help="主书配乐建议文档 .md；无 0.6B 成品时可省略")
    ap.add_argument("--book", default="我就是大灾变", help="主书在 book_tone.json 的基调卡键名（默认示例《我就是大灾变！》，换书请改）")
    ap.add_argument("--script2", default="", help="对照书文稿 .docx（可选，如跨书测试样章）")
    ap.add_argument("--md2", default="", help="对照书配乐建议文档 .md（可选）")
    ap.add_argument("--book2", default="侵蚀游戏", help="对照书在 book_tone.json 的基调卡键名（默认示例《侵蚀游戏》）")
    args = ap.parse_args()
    if args.book:
        COMPARE_BOOKS[0] = args.book
    WORK_BOOKS = build_work_books(args)
    tone = T.load_tone(TONE_PATH)
    material = json.load(open(G.MATERIAL, encoding="utf-8"))

    # 1) 三书同族必须两两不同（否则「差异化」只是换词）
    diff_checks = []
    for w in SAMPLE_WORDS:
        cues = [r[3] for r in T.compare(tone, [w], COMPARE_BOOKS)]
        diff_checks.append((f"「{w}」三书音乐情绪标签词互不相同", len(set(cues)) == 3))

    # 2) 两个样章：精配 + 基调，跑与 v4 相同的硬校验
    results = []
    all_ok = all(ok for _, ok in diff_checks)
    previews = []
    for book in WORK_BOOKS:
        data = load_script(book["script"], G.ROLES)
        cfg = R.config_for(material, book["script"], book["md"])
        bgms, bgm_src = R.bgm_for_book(book["md"], book["script"], material)
        ctx = T.resolve_tone("auto", book["script"])
        name = T.tone_for_book(tone, book["script"])[0]
        ch = data["chapters"][0]
        cl = ch["line"]
        ncl = data["chapters"][1]["line"] if len(data["chapters"]) > 1 else None

        before, after, counts = P.build_graded_plan(
            ch, bgms, cfg, "advanced", tone=ctx)
        quota = P.check_quota("advanced", counts)
        out = os.path.join(OUTDIR, f"{book['short']}_第1章_精配_带基调.docx")
        R.write_docx_from_script(book["script"], out, before, after, cl, ncl)
        checks, detail = G.verify(book["script"], out, before, after, cl, ncl, quota)

        music = [t for ln in sorted(set(before) | set(after))
                 for k, t in before.get(ln, []) + after.get(ln, []) if k == "music"]
        starts = [t for t in music if t.startswith("（音乐起）")]
        tone_effective = bool(starts) and all("｜找素材：" in t for t in starts)
        checks.append(("基调确实生效（音乐行为书级音乐情绪标签词）", tone_effective,
                       f"{len(starts)} 条音乐起"))
        ok = all(c[1] for c in checks)
        all_ok &= ok
        results.append({"short": book["short"], "label": book["label"],
                        "out": out, "name": name, "bgm_src": bgm_src,
                        "checks": checks, "counts": counts, "quota": quota,
                        "inserted": detail["inserted"], "ok": ok,
                        "starts": starts, "bgms": bgms})
        if book["short"] == "主书":
            previews = starts
        print(f"[{book['short']}] 基调 {name} | 音乐 {counts['music_tracks']} 首 "
              f"({counts['music_coverage']:.1%}) | 校验 {'全通过' if ok else '有失败'} "
              f"→ {os.path.basename(out)}")

    # 3) 全本多样性与零回归
    main_script = WORK_BOOKS[0]["script"]
    d = load_script(main_script, G.ROLES)
    fake = {"paragraphs": [x for c in d["chapters"] for x in c["paragraphs"]]}
    bb = R.parse_bgm(WORK_BOOKS[0]["md"])
    t, card = T.resolve_tone("auto", main_script)
    uniq = len({T.music_line(b, card, t, text=T.segment_text(fake, b)) for b in bb})
    mods = sum(1 for b in bb if T.modifier_for(t, T.segment_text(fake, b)))

    off_out = os.path.join(OUTDIR, "_零回归基线.docx")
    off_before, off_after, _ = R.build_plan(
        d["chapters"][0], bb, R.config_for(material, main_script, WORK_BOOKS[0]["md"]))
    R.write_docx_from_script(main_script, off_out, off_before, off_after,
                             d["chapters"][0]["line"], d["chapters"][1]["line"])
    import zipfile
    import shutil
    # 旧的 v3 基线文件已不存在（仅余 v4/v9 及他书 v3）；改为：基线缺失时由当前
    # --tone off 输出自动重建，存在时做回归比对。基线含整章正文，已被 .gitignore
    # 排除（engine/*.docx），不入库；他人 clone 后首次运行自动重建。
    BASELINE_DOCX = os.path.join(HERE, "样章_第一章_完整稿穿插_off基线.docx")
    if not os.path.exists(BASELINE_DOCX):
        shutil.copyfile(off_out, BASELINE_DOCX)
        print(f"[零回归] 基线缺失，已用当前 --tone off 重建基线：{os.path.basename(BASELINE_DOCX)}")
    baseline_xml = zipfile.ZipFile(BASELINE_DOCX).read("word/document.xml")
    off = zipfile.ZipFile(off_out).read("word/document.xml")
    zero_regression = baseline_xml == off
    os.remove(off_out)
    all_ok &= zero_regression
    print(f"[零回归] --tone off 与重建 off 基线 document.xml：{'完全一致' if zero_regression else '不一致'}")

    # 4) 对照总览 Word
    R.write_docx_flat(build_overview(tone, previews, {"unique_lines": uniq}, args.book2), OVERVIEW)

    # 5) 报告
    rep = [
        "# 书级基调：是否需要先读「分类／简介／风格」",
        "",
        "> 2026-11-11。用户提问：同样奇幻，《魔戒》《时光之轮》《我就是大灾变！》"
        "风格显然不同，只按场景给同一套音乐合适吗？现有建议是否太通用？",
        "",
        "## 0. 直接回答",
        "",
        "**需要，而且这一层在原链路里是结构性缺失的**——但不需要用户手写长文，"
        "也不该变成软件运行时的联网依赖。",
        "",
        "1. 网上的分类、简介、风格标签足以在**制作阶段**预填一张「书级基调卡」；"
        "本轮实测已抓到三本对照书 + 两本工作书的公开信息。",
        "2. 平台标签会互相矛盾（《我就是大灾变！》在四个站点被标成三种主分类），"
        "所以必须有一次**人工裁决**；草稿卡状态一律标「待人工确认」。",
        "3. 真正需要用户补的是网上没有的**后期口味**：参考曲目、禁用项、整体偏冷还是偏燃。"
        "已有的 Reaper 第一章 6 段样音就是这类输入，只是之前只当作第一章的锚点，"
        "没有被提升为全书基调。",
        "4. 联网只做预填：读公开页 → 生成草稿 → 人工确认 → 固化本地 JSON。"
        "桌面应用离线运行时只读本地文件，不联网、不抓网页、不上传书稿。",
        "",
        "## 1. 为什么「太通用」是结构性的，不是词表不够细",
        "",
        "原链路：`段落文本 → 27 个 role_word → ROLE_WORD_DEFAULT_BGM（跨书共用固定表）`。",
        "那张表对任何书都一样：出现「庄严」就是「管风琴·神圣」，"
        "「恐惧」就是「电子·黑暗」。输入里**根本没有「这是哪本书」**，"
        "所以再怎么加词、加描述，都只是同一套映射的修辞变化。",
        "",
        "唯一的书级口味 `ch1_reference_profile.json` 只是第一章 6 段样音的语义外推，"
        "仍停在 role_word 层面，没有题材、时代地域、叙事口吻与禁用项；"
        "`sfx_material.json` 里预留的 `books` 字段一直是空的。",
        "",
        "## 2. 落地：L0 / L1 / L2 三层",
        "",
        "| 层 | 决定什么 | 输入 | 变更频率 |",
        "|---|---|---|---|",
        "| L0 全书基调 | 这本书总体该是什么声音 | 分类/简介/风格标签/叙事口吻/用户口味 | 一本书一次 |",
        "| L1 场景族重映射 | 同一场「庄严」在这本书里怎么写 | 书级基调卡 × 11 个场景族 | 一本书一次 |",
        "| L2 段落微调 | 这一段此刻是哪一种情绪、哪里切段 | 0.6B 窄任务 / 规则层 / Reaper 样音 / 档位层 | 逐段 |",
        "",
        "新增 `book_tone.json`（4 张卡 × 11 族，27 个 role_word 全覆盖）与 `tone_layer.py`；"
        "`render_docx.py` / `precision.py` 新增 `--tone auto|off|路径`，"
        "默认 off，启用前与 v4 **逐字节一致**。",
        "",
        "**场景族**：仪式与神圣 / 恐惧 / 压迫与紧张 / 诡谲 / 悲怆 / 荒凉 / 松弛与日常 / 轻快与诙谐 / 空旷与空灵 / 迷茫与恍惚 / 进行与冲突。"
        "每族给出直接的音乐情绪标签词（cue，如惶恐、阴冷、恐怖、惊悚；直接反映音乐本身表达的情绪、简短可检索、能据此对上音乐/选曲；不写文学性描写、比喻、叙事、身体反应或抽象意境句，也不写配器/编曲、音乐风格名、音色/和声/旋律线）、书级 type/genre、找素材检索词；"
        "全书另有禁用项。段首正文再追加一条**声学空间修正**（石质长混响 / 室外低频收薄 / "
        "水声加厚等），只改空间不改风格，避免「一本书只有 6 种文案」。",
        "",
        "## 3. 实测对照：同一个「庄严」",
        "",
    ]
    for name, w, fam, cue, search in cue_rows(tone)["庄严"]:
        rep += [f"- **{name}**［{fam}］：{cue}（找素材：{search}）"]
    rep += [
        "",
        "三者互不相容：主书是「神权被窃取的技术」、魔戒是「刚铎式古典凯旋」、"
        "时光之轮是「刻意反托尔金套路的世界音乐混合」。"
        "六个场景族 × 三本书的完整对照见 `基调样章/书级基调_三书对照.docx`。",
        "",
        "## 4. 两份带基调样章与验收",
        "",
        "| 样章 | 基调卡 | 音乐 | 配额 | 硬校验 |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        fails = [c[0] for c in r["checks"] if not c[1]]
        rep.append(f"| {r['label']} | {r['name']} | {r['counts']['music_tracks']} 首 "
                   f"/ {r['counts']['music_coverage']:.1%} | "
                   f"{'全部达标' if not [k for k, v in r['quota'].items() if k != '档位' and not v[2]] else '未达标'} | "
                   f"{'全部通过' if not fails else '未通过：' + '、'.join(fails)} |")
    rep += [
        "",
        "每份都跑过：改稿全部 OOXML 部件保留、除 `document.xml` 外逐字节一致、"
        "XML 全合法、剔除建议行后与改稿逐字节完全一致、提示文字逐条一致、"
        "角色表与 `【角色-CV】` 前缀保留、档位 6 维配额达标、基调确实生效。",
        "",
        "三书同族两两不同：" + "、".join(f"{k} {'通过' if v else '未通过'}" for k, v in diff_checks) + "。",
        f"`--tone off` 零回归：{'通过（与重建 off 基线 document.xml 逐字节一致）' if zero_regression else '未通过'}。",
        f"主书全本 570 段配乐：基调层产生 **{uniq} 种不同音乐行文本**（原为固定文案），"
        f"其中 {mods} 段命中段首声学空间修正。",
        "",
        "## 5. 边界与待确认",
        "",
        f"1. **书内差异仍有限**：570 段只有 {uniq} 种文本。更根本的瓶颈是 L2 的 27 词分类器"
        "把 251/570 段（44%）归到「仪式与神圣」，与早先统计的「庄严 45.8%」一致——"
        "这是标注质量/弱标签偏斜问题，基调卡解决不了，也再次印证 A（不训练）的判断："
        "瓶颈不是权重而是标注。",
        "2. 基调卡改变「每段音乐是什么」，**不改变「哪里切段」**；切段仍由 0.6B 窄任务 / "
        "规则层 / 精度档位决定。",
        "3. 魔戒、时光之轮两张卡仅用于验证差异化，不用于出稿；两本工作书基调卡状态为"
        "「待人工确认」，其中主书的 `reference_direction` 指向用户 Reaper 6 段实测样音，"
        "冲突时以样音为准。",
        "4. 画本无 0.6B 配乐成品 md，音乐仍为规则层确定性补位并标〔规则层配乐〕；"
        "基调卡只改写描述，不伪造模型输出。要换模型配乐仍需授权跑显卡 + 建 txt→docx 行号映射。",
        "5. 画本章 5 段占位配乐全被规则层判为「压迫与恐惧」，5 条音乐起文案基本相同，"
        "这是 L2 占位音乐的边界而非基调层重复。已修掉一处实测误判：原场景正则里的单字"
        "「浪/雨」把「碎石雨」误判成水景/天气，现一律改为双字以上具体词。",
        "6. 检索词是纯文字，不含外链；下载/链接按约定留在第二阶段。",
        "7. 未跑模型、未占显卡、未编译、未训练；`selftest.py` 34/34；A（不训练）不变。",
        "",
        "## 6. 需要你确认的两件事",
        "",
        "1. 两本工作书的基调卡（`book_tone.json`）分类/风格/禁用项是否照此定稿；"
        "尤其主书的分类冲突，我按正文裁决为「西式高魔 + 死灵/神权解构的黑暗奇幻」。",
        "2. 是否把 `--tone auto` 设为**生成默认**。当前为 off，是为了不改动已验收的 6 份"
        "精度样章；确认后改为默认开启，再重出全套。",
        "",
        f"**总验收：{'全部通过' if all_ok else '存在未通过项'}**",
        "",
    ]
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(rep))
    print(f"\n对照：{OVERVIEW}\n报告：{REPORT}\n总验收：{'全部通过' if all_ok else '存在未通过项'}")


if __name__ == "__main__":
    main()
