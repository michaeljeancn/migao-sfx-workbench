# -*- coding: utf-8 -*-
"""把评审反馈转成可回灌的补丁（原型）。

吃 review_harness.py 导出的 feedback.json（或手改 feedback_template.json），
重跑全书管线，按「同类触发词精确匹配」做传播，产出四张补丁 + 一份纪要：
  - exclusions_patch.json   删除（备注写了「全文都不需要X」则按词传播全书）
  - additions_patch.json    评审页「新增其他类型」加进来的条目
  - position_fixes.json     改位置：从备注取「提前2行 / 移到第67行」这类明确位移
  - tone_overrides.json     改描述：备注文字直接作为新描述替换原文
  - 反馈闭环_纪要.md         人读的处理纪要

四张补丁都由 `render_docx.py --patch-dir <目录>` 一次性回灌到交付稿，
少传一个就会漏掉一种处置。

传播模型（原型）：entry.trigger 与全书建议的 trigger 精确相等即视为「同类」。
  - sfx / sfx_combo / sfx_scene 的 trigger 是发声词或场景 id；
  - music 的 trigger 是 role_word（基调族）。
已知增强方向：真实部署应把「发声词」细化到「专名作用域」排除
（现有 exclusion_terms.json 即按专名排除，比发声词全局排除更安全）。
"""
import argparse
import json
import os
import datafiles
import re
import shutil

import render_docx
import tone_layer
from parse_script_docx import load_script

from review_harness import collect_chapter_suggestions


# 备注里的「整本指令」：如「全文都不需要脚步声」「全书不需要木门开合」
# 取「全文/全书 + 不需要/不要/不用/禁用/删除/去掉」后紧跟的那个词，作为精确传播目标。
# 这样同一条里并列的多个音效（脚步声，木门开合，门轴吱呀）只会删用户点名的那一个。
_GLOBAL_VERB = re.compile(
    r"(?:全文|全书)(?:都|也)?(?:不需要|不要|不用|禁用|删掉|删除|去掉)")


def parse_global_terms(note):
    """从备注抽取「全文都不需要X」里的目标词 X（可多个，用「、」分隔）。

    做法：定位「全文/全书 + 不需要…」动词，取其后到句末的一小段，再按「、」和引号拆词。
    只认正序写法，避免反向写法把前面的字也吞进来。
    """
    if not note:
        return []
    terms = []
    for vm in _GLOBAL_VERB.finditer(note):
        tail = re.split(r"[，。；,;！!？?\n]", note[vm.end():], maxsplit=1)[0]
        for part in re.split(r"[、／/「」『』“”‘’\"'《》]", tail):
            t = part.strip().strip(" ：:")
            if t and t not in terms:
                terms.append(t)
    return terms


def clean_rewrite_text(note):
    """「改描述」备注 → 真正写进稿子的新描述。

    两层清洗，都是幂等的：
    1. 剥类型标签：用户常把卡片上整句「（音效）：脚步声。」复制进备注，
       而 render_docx._pref_split 会自己保留前缀，不剥就出现「（音效）：（音效）：…」。
    2. 剥「全书都改成X」这类范围词（范围只影响 scope，不是描述内容）。
    """
    raw = re.sub(r"^\s*（[^）]{1,8}）：\s*", "", (note or "").strip()).strip()
    new = re.sub(
        r"^\s*(?:全书|全文|本书)?\s*(?:都|全)?\s*(?:改成|改为|换成|变为)\s*[：:，,]?\s*",
        "", raw).strip()
    return new or raw


def parse_move(note):
    """从「改位置」的备注里取确定性的位移：返回 (delta, target)。

    支持：提前2行 / 上移两行 / 往后1行 / 下移3行 / 移到第67行 / 放到第67行。
    认不出就返回 (0, None)，只记录、不改稿——不猜。
    """
    if not note:
        return 0, None
    cn = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
          "七": 7, "八": 8, "九": 9, "十": 10}

    def num(s):
        s = s.strip()
        if s.isdigit():
            return int(s)
        return cn.get(s, 0)

    m = re.search(r"(?:移到|放到|挪到|应在)第\s*(\d+)\s*行", note)
    if m:
        return 0, int(m.group(1))
    m = re.search(r"(提前|上移|往上|向上|往前|延后|下移|往下|向下|往后)\s*"
                  r"([0-9一二两三四五六七八九十]+)\s*行", note)
    if m:
        n = num(m.group(2))
        if not n:
            return 0, None
        return (-n if m.group(1) in ("提前", "上移", "往上", "向上", "往前") else n), None
    return 0, None


def promote_exclusions(excl, book_name, cfg_path):
    """把删除补丁沉淀成「按书排除词」，下次生成 md 时自动生效。

    只增不删、先备份；配置里已存在的词不重复写。
    """
    if not os.path.exists(cfg_path):
        print(f"⚠ 找不到配置文件 {cfg_path}，跳过沉淀")
        return []
    raw = datafiles.load(cfg_path)                 # 合并 <名>.local.json 的按书条目
    books = raw.setdefault("books", {})
    key = next((k for k in books if k and k in book_name), None)
    if not key:
        print(f"⚠ 配置文件里没有本书（{book_name}）的键，跳过沉淀")
        return []
    terms = []
    for x in excl:
        for t in (x.get("terms") or []):
            if t and t not in terms:
                terms.append(t)
        tg = (x.get("trigger") or "").strip()
        if not x.get("terms") and tg and tg not in terms:
            terms.append(tg)
    new = [t for t in terms if t not in books[key]]
    if not new:
        print("沉淀：没有新增的排除词（配置里已有），未改动文件")
        return []
    shutil.copyfile(cfg_path, cfg_path + ".bak")
    books[key].extend(new)
    json.dump(raw, open(cfg_path, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"已沉淀进 {os.path.basename(cfg_path)}［{key}］：{'、'.join(new)}"
          f"（原文件已备份为 .bak）")
    return new


def scan_book(data, mat, cfg, grade, tone, bgms, limit=0):
    """重跑全书（或前 limit 章），返回所有建议记录列表。"""
    chs = data["chapters"][:limit] if limit else data["chapters"]
    all_recs = []
    for ch in chs:
        recs, _ = collect_chapter_suggestions(ch, bgms, cfg, grade, tone)
        for r in recs:
            r["chapter"] = ch["title"]
        all_recs.extend(recs)
    return all_recs


def main():
    ap = argparse.ArgumentParser(description="反馈 → 补丁（原型）")
    ap.add_argument("--feedback", default="feedback.json")
    ap.add_argument("--script", default=None, help="缺省读 feedback.meta.script")
    ap.add_argument("--roles", default="../角色分配表.md")
    ap.add_argument("--md", default=None)
    ap.add_argument("--limit-chapters", type=int, default=0,
                    help="0=全书；N=只扫前 N 章（演示用）")
    ap.add_argument("--patch-dir", default="反馈补丁")
    ap.add_argument("--promote", action="store_true",
                    help="把删除补丁沉淀进排除配置（默认 exclusion_terms.json），"
                         "下次生成 md 时自动生效，不必每次带补丁")
    ap.add_argument("--config", default="exclusion_terms.json",
                    help="--promote 要写的配置文件（会先备份 .bak）")
    a = ap.parse_args()

    fb = json.load(open(a.feedback, encoding="utf-8"))
    meta = fb.get("meta", {})
    entries = fb.get("entries", [])
    script = a.script or meta.get("script")
    md = a.md or meta.get("md")
    grade = meta.get("grade", "精配")
    tone_mode = meta.get("tone", "off")
    if not script:
        raise SystemExit("feedback 未带 script，且未传 --script")

    data = load_script(script, a.roles)
    mat = datafiles.load("sfx_material.json")
    cfg = render_docx.config_for(mat, script, md or "")
    tone = tone_layer.resolve_tone(tone_mode, script)
    bgms, _ = render_docx.bgm_for_book(md or "", script, mat)

    print(f"扫描：{data['source']} ｜ 全书 {len(data['chapters'])} 章"
          f"{'（限定前 %d 章）' % a.limit_chapters if a.limit_chapters else ''}")
    all_recs = scan_book(data, mat, cfg, grade, tone, bgms, a.limit_chapters)
    n_action = sum(1 for e in entries if e.get("disposition") != "keep")
    print(f"  全书建议点 {len(all_recs)} 条；反馈条目 {len(entries)} 条"
          f"（其中非保留 {n_action} 条）")

    excl, tone_ov, pos_fix, adds = [], [], [], []
    for e in entries:
        trig = e.get("trigger", "").strip()
        disp = e.get("disposition", "keep")
        note = e.get("note", "")
        if disp == "keep":
            continue
        if disp == "add":   # 用户在评审页“新增”的音效/音乐，落到交付稿
            adds.append({"line": e.get("line"), "kind": e.get("kind"),
                         "text": e.get("text"), "bucket": e.get("bucket"),
                         "note": note})
            print(f"  新增 {e.get('text')!r} → 第{e.get('line')}行")
            continue
        # 同类匹配：trigger 精确相等，且同类 kind
        fam = {"sfx", "sfx_combo", "sfx_scene"} if e["kind"] in (
            "sfx", "sfx_combo", "sfx_scene") else {e["kind"]}
        if disp == "delete":
            terms = parse_global_terms(note)
            propagate = bool(terms)
            warn = ""
            if terms:
                # 备注写了「全文都不需要X」→ 按词精确传播：只命中文本里含 X 的建议，
                # 同一行并列的其他音效（木门开合、门轴吱呀）不会跟着被删。
                matches = [r for r in all_recs
                           if any(t in (r.get("text") or "") for t in terms)]
                label = "、".join(terms)
                if not matches:
                    # 全局词在全书一次都没命中（多半备注写了占位/含糊词，如“哪一种声音”）：
                    # 退回「只删本行这一条」，避免静默零效果，并记警告供人工核对。
                    matches = [r for r in all_recs
                               if r["trigger"] == trig and r["kind"] in fam
                               and r["line"] == e.get("line")]
                    propagate = False
                    label = trig
                    warn = f"全局词 {terms} 未命中任何建议，已退回单条删除"
            else:
                # 没写全局词 → 只锁本行的这一条（不传播）
                matches = [r for r in all_recs
                           if r["trigger"] == trig and r["kind"] in fam
                           and r["line"] == e.get("line")]
                label = trig
            n = len(matches)
            chs_hit = sorted({m["chapter"] for m in matches}) if matches else []
            excl.append({
                "trigger": label, "kind": e["kind"],
                "propagate": propagate, "terms": terms,
                "matches": n, "chapters_hit": chs_hit,
                "note": note, "bucket": e.get("bucket", ""),
                "line": e.get("line"), "warning": warn,
            })
            tag = "（按词传播）" if (terms and propagate) else "（单条）"
            if warn:
                print("  ⚠ " + warn)
            print(f"  删除 {label!r} {tag} → 命中 {n} 条 / {len(chs_hit)} 章")
        elif disp == "move":
            matches = [r for r in all_recs
                       if r["trigger"] == trig and r["kind"] in fam]
            delta, target = parse_move(note)
            pos_fix.append({"line": e.get("line"), "trigger": trig,
                            "kind": e["kind"], "note": note,
                            "delta": delta, "target": target,
                            "matches": len(matches)})
            how = (f"{delta:+d} 行" if delta else
                   (f"移到第 {target} 行" if target else "未写明位移，仅记录"))
            print(f"  改位置 {trig!r} → {how}（备注：{note or '无'}）")
        elif disp == "rewrite":
            matches = [r for r in all_recs
                       if r["trigger"] == trig and r["kind"] in fam]
            if e["kind"] == "music":
                # 音乐行有固定结构（「（音乐起）：描述词（作用域·词；暗流）」），整行替换会
                # 把结构冲掉（变成「（音乐起）：管风琴」）。用户在音乐条上写的类型/风格，
                # 由 render_docx.apply_chapter1_style 学成规则、同步全书同类段；
                # 音乐行要改的本来就是类型/风格，不是文案。
                print(f"  音乐改描述 {trig!r} → 学类型/风格并同步同类段（备注：{note}）")
                continue
            scope = "all" if re.search(r"(全文|全书)", note or "") else "line"
            new_text = clean_rewrite_text(note)
            tone_ov.append({"line": e.get("line"), "trigger": trig,
                            "kind": e["kind"], "note": note,
                            "new_text": new_text,
                            "scope": scope, "matches": len(matches)})
            print(f"  改描述 {trig!r} → 新描述：{new_text or '（空，未生效）'}"
                  f"（{'全书同类' if scope == 'all' else '仅本行'}）")

    os.makedirs(a.patch_dir, exist_ok=True)
    json.dump(excl, open(os.path.join(a.patch_dir, "exclusions_patch.json"),
                         "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    json.dump(tone_ov, open(os.path.join(a.patch_dir, "tone_overrides.json"),
                            "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    json.dump(pos_fix, open(os.path.join(a.patch_dir, "position_fixes.json"),
                            "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    json.dump(adds, open(os.path.join(a.patch_dir, "additions_patch.json"),
                         "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    lines = ["# 反馈闭环处理纪要", "",
             f"- 书稿：{data['source']}",
             f"- 扫描范围：{'前 %d 章' % a.limit_chapters if a.limit_chapters else '全书 %d 章' % len(data['chapters'])}",
             f"- 全书建议点：{len(all_recs)} 条；用户反馈：{len(entries)} 条", ""]
    lines += ["## 1. 排除补丁（exclusions_patch.json）",
              "可并入 `exclusion_terms.json`：把下面词加进对应书的排除项。"
              "「按词传播」= 备注里写了「全文都不需要X」，只排除这一种声音；"
              "「单条」= 只锁本行、不传播。", ""]
    for x in excl:
        tag = "【按词传播】" if (x.get("terms") and x.get("propagate")) else "【单条】"
        warn = f" ｜ ⚠ {x['warning']}" if x.get("warning") else ""
        lines.append(f"- `{x['trigger']}`（{x['kind']}）{tag}"
                     f" 命中 {x['matches']} 条 / {len(x['chapters_hit'])} 章"
                     + (f" ｜ 备注：{x['note']}" if x['note'] else "") + warn)
    lines += ["", "## 2. 改描述（tone_overrides.json，会直接改交付稿文案）",
              "备注里的文字被当作**新描述**，替换原描述（保留「（音效）：」这类前缀）；"
              "写了「全文/全书」则同类一起改。", ""]
    for x in tone_ov:
        lines.append(f"- `{x['trigger']}`（{x['kind']}）"
                     f"{'全书同类' if x.get('scope') == 'all' else '仅本行'}"
                     f" → 新描述：{x.get('new_text') or '（空，未生效）'}")
    lines += ["", "## 3. 改位置（position_fixes.json，会直接改交付稿位置）", ""]
    for x in pos_fix:
        if x.get("delta"):
            how = f"{x['delta']:+d} 行"
        elif x.get("target"):
            how = f"移到第 {x['target']} 行"
        else:
            how = "未写明位移（只记录，未改稿）"
        lines.append(f"- L{x['line']} `{x['trigger']}` → {how}"
                     f" ｜ 备注：{x['note'] or '（无）'}")
    lines += ["", "## 4. 用户新增建议（additions_patch.json）",
              "这些是第 67 行这类「在某行自己加音效/音乐」的需求，已记录行号与描述；"
              "运行 `render_docx ... --additions 反馈补丁/additions_patch.json` 重新生成交付稿即可落地。", ""]
    for x in adds:
        lines.append(f"- L{x['line']} [{x['kind']}] {x['text']}"
                     + (f" ｜ 备注：{x['note']}" if x['note'] else ""))
    open(os.path.join(a.patch_dir, "反馈闭环_纪要.md"), "w", encoding="utf-8").write("\n".join(lines))
    print(f"\n补丁已写入：{a.patch_dir}/")
    print("  exclusions_patch.json / tone_overrides.json / position_fixes.json / additions_patch.json / 反馈闭环_纪要.md")

    if a.promote:
        cfgp = a.config if os.path.isabs(a.config) else os.path.join(
            os.path.dirname(os.path.abspath(__file__)), a.config)
        promote_exclusions(excl, os.path.basename(a.md or a.script or ""), cfgp)


if __name__ == "__main__":
    main()
