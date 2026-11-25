# -*- coding: utf-8 -*-
"""评审页各类处置的落地测试（不需要小模型，纯 Python）。

覆盖：保留 / 改位置 / 改描述 / 删除单条 / 按词全书删除 / 新增。
**不写死行号与原句**：样本在运行时从当前建议文档 + 反馈模板里挑，
规则库一改也不会变成“测试挂了其实是样本过期”。任何一条断言失败都说明
apply_feedback / render_docx.apply_patches 真的有问题。

用法（在 音效音乐建议工具_proto 目录下）：
    python test_feedback_apply.py
"""
import json
import os
import datafiles
import re
import subprocess
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))


def _up(*parts):
    """书稿与角色表在引擎目录之外：向上找，最多 4 级（2026-11-14 目录收敛）。"""
    d = HERE
    for _ in range(4):
        p = os.path.join(d, *parts)
        if os.path.exists(p):
            return p
        d = os.path.dirname(d)
    return os.path.join(HERE, *parts)


SCRIPT = _up("我就是大灾变！_完整改稿_对白标注.docx")
REVIEW_PAGE = "评审_主书_第一章.html"
TMP = "_t_verify"
NEW_TEXT = "更闷的布料摩擦声"

sys.path.insert(0, HERE)
import render_docx as rd         # noqa: E402
import apply_feedback as af      # noqa: E402
import precision                 # noqa: E402
import tone_layer                # noqa: E402


def current_md():
    """评审页里引用的建议文档就是当前流水线用的那份，跟着它走，不写死版本号。

    统一走 release_app.review_meta()：评审页已改成「空壳 + __loadReview 注入」，
    旧的 `var META={...}` 正则只能拿到占位空对象。
    """
    import release_app as ra
    md = (ra.review_meta() or {}).get("md") or ""
    if not md or not os.path.exists(md):
        raise SystemExit("评审页引用的建议文档不存在：%r（先跑 review_harness.py）" % md)
    return os.path.basename(md)


def load_plan(md):
    data = rd.load_script(SCRIPT, _up("角色分配表.md"))
    mat = datafiles.load(os.path.join(HERE, "sfx_material.json"))
    cfg = rd.config_for(mat, SCRIPT, md)
    tone = tone_layer.resolve_tone("auto", SCRIPT)
    bgms, _ = rd.bgm_for_book(md, SCRIPT, mat)
    return precision.build_graded_plan(data["chapters"][0], bgms, cfg, "advanced",
                                       tone=tone)


def texts(d, ln, kind=None):
    return [t for k, t in d.get(ln, []) if kind is None or k == kind]


def strip_prefix(t):
    """「（音效）：木门开合，门轴吱呀。」→「木门开合，门轴吱呀」"""
    s = re.sub(r"^（[^）]*）[：:]\s*", "", t or "")
    return s.strip().rstrip("。．.，,；;、!！?？")


def main():
    MD = current_md()
    tpl_path = os.path.join(HERE, "feedback_template.json")
    if not os.path.exists(tpl_path):
        # 这个模板是 review_harness 每跑一次就覆写的产物（带真实书名与本机路径），
        # 不入库；新克隆的仓库要先在界面里生成一次样章评审才有。
        print("没有 feedback_template.json：先在界面里生成一次样章评审（或跑 review_harness.py）再测")
        return 2
    tpl = json.load(open(tpl_path, encoding="utf-8"))
    SFX_KINDS = ("sfx", "sfx_combo", "sfx_scene")
    E = [e for e in tpl["entries"] if e.get("text") and e.get("kind") in SFX_KINDS]
    before, after_plan, _counts = load_plan(MD)

    flat = Counter(t for v in before.values() for _, t in v)

    def present(line, text):
        return any(t == text for _, t in before.get(line, []))

    def anywhere(text):
        return any(t == text for v in before.values() for _, t in v)

    by_line = {}
    for e in E:
        by_line.setdefault(e["line"], []).append(e)

    used = set()

    def unique_line(pool):
        # 样本必须「文本 + 行号」都还在当前计划里：模板是某次评审的产物，
        # 建议文档重新生成后行号会漂移。只验文本会把 keep 挑到空行上，
        # 而新增又正好插进那一行，于是「保留」的两条断言自相矛盾（11-25 实测）。
        for e in pool:
            if (len(by_line[e["line"]]) == 1 and e["line"] not in used
                    and present(e["line"], e["text"])):
                used.add(e["line"])
                return e
        return None

    keep = unique_line(E)
    if not keep:
        raise SystemExit("样本不足：找不到独占一行的建议")
    keep_line, keep_text = keep["line"], keep["text"]

    move = next((e for e in E if e["line"] >= 4 and flat.get(e["text"]) == 1
                 and present(e["line"], e["text"])
                 and not present(e["line"] - 2, e["text"]) and e["line"] not in used), None)
    if not move:
        raise SystemExit("样本不足：找不到可移动的唯一建议")
    used.add(move["line"])

    rew = next((e for e in E if flat.get(e["text"]) == 1
                and present(e["line"], e["text"]) and e["line"] not in used), None)
    if not rew:
        raise SystemExit("样本不足：找不到唯一的可改写建议")
    used.add(rew["line"])

    # 单条删除只测「单独音效」：场景搭建/组合是整块建议，不属于逐条删除的语义
    dele = next((e for e in E if e["kind"] == "sfx" and flat.get(e["text"]) == 1
                 and present(e["line"], e["text"]) and e["line"] not in used), None)
    if not dele:
        raise SystemExit("样本不足：找不到唯一的可删除单条音效")
    used.add(dele["line"])

    # 按词删除：同一行有两条以上，挑一条抽词
    # 注意：模板是某次评审的产物，规则改过之后里面可能残留「现在已不再生成」的建议。
    # 目标词必须真的出现在当前成品里，否则测的不是补丁而是过期样本。
    word = None
    for line, items in sorted(by_line.items()):
        if len(items) >= 2 and line not in used \
                and all(x.get("kind") in SFX_KINDS for x in items):
            cand = items[-1]
            phrase = strip_prefix(cand["text"])
            if phrase and len(phrase) >= 2 and present(cand["line"], cand["text"]) \
                    and all(phrase not in x["text"] for x in items[:-1]):
                word = (cand, phrase, items[:-1])
                used.add(line)
                break
    if not word:
        # 新版规则会把同一行的多个声音合并成一条，退而验证「只摘点名的那种」：
        # 从一条含逗号的建议里取最后一个声音做目标词，另一条无关建议必须留着。
        cand = next((e for e in E if e["kind"] == "sfx" and "，" in e["text"]
                     and e["line"] not in used and present(e["line"], e["text"])), None)
        if cand:
            segs = [x for x in strip_prefix(cand["text"]).split("，") if len(x) >= 2]
            sib = next((e for e in E if e is not cand and segs
                        and all(x not in e["text"] for x in segs)), None)
            if segs and sib:
                word = (cand, segs[-1], [sib])
                used.add(cand["line"])
    if not word:
        raise SystemExit("样本不足：找不到可用于按词删除的建议")
    word_ent, phrase, siblings = word
    hits_before = sum(1 for v in before.values() for _, t in v if phrase in t)

    # 新增：找一行当前没有任何建议
    top = max(before) if before else 1
    add_line = next(n for n in range(2, top + 2) if not before.get(n))
    ADD_TEXT = "（音效）：测试用的传送门嗡鸣声"

    cases = [
        dict(keep, disposition="keep", note=""),
        dict(move, disposition="move", note="提前2行"),
        dict(rew, disposition="rewrite", note="全书都改成" + NEW_TEXT),
        dict(dele, disposition="delete", note=""),
        dict(word_ent, disposition="delete", note="全文都不需要" + phrase),
        {"line": add_line, "after": False, "kind": "sfx", "text": ADD_TEXT,
         "provenance": "用户新增", "trigger": "", "bucket": "单独音效",
         "disposition": "add", "propagate": False, "note": ""},
    ]

    fb = os.path.join(HERE, "_t_verify_fb.json")
    json.dump({"meta": tpl["meta"], "entries": cases},
              open(fb, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    patch = os.path.join(HERE, TMP)
    out = subprocess.run(
        [sys.executable, "apply_feedback.py", "--feedback", fb, "--md", MD,
         "--limit-chapters", "1", "--patch-dir", patch],
        cwd=HERE, capture_output=True, text=True, encoding="utf-8")
    if out.returncode:
        print(out.stdout, out.stderr)
        return 1

    dump = {f: json.load(open(os.path.join(patch, f), encoding="utf-8"))
            for f in ("exclusions_patch.json", "position_fixes.json",
                      "tone_overrides.json", "additions_patch.json")}
    adds, excl = dump["additions_patch.json"], dump["exclusions_patch.json"]
    pos, rew_patch = dump["position_fixes.json"], dump["tone_overrides.json"]

    base_keep = texts(before, keep_line)
    st = rd.apply_patches(before, after_plan, adds, excl, pos, rew_patch)

    checks = []

    def ck(name, ok, detail=""):
        checks.append((name, bool(ok), detail))

    # 1 保留
    ck("保留：该条未被动过", texts(before, keep_line) == base_keep,
       f"{texts(before, keep_line)}")
    ck("保留：不产生补丁",
       all(not any(x.get("line") == keep_line for x in g)
           for g in (pos, rew_patch, adds))
       and keep_line not in [x.get("line") for x in excl])

    # 2 改位置
    ck("改位置：补丁里有明确位移",
       any(x.get("line") == move["line"] and x.get("delta") == -2 for x in pos),
       f"{pos[:2]}")
    ck("改位置：已挪到目标行",
       present(move["line"] - 2, move["text"]),
       f"line {move['line']-2}: {texts(before, move['line']-2)}")
    ck("改位置：原行已无这条",
       not present(move["line"], move["text"]),
       f"line {move['line']}: {texts(before, move['line'])}")

    # 3 改描述
    ck("改描述：补丁带 line 字段",
       any(x.get("line") == rew["line"] for x in rew_patch), f"{rew_patch[:1]}")
    ck("改描述：范围词已剥掉",
       any(x.get("new_text") == NEW_TEXT for x in rew_patch),
       f"{[x.get('new_text') for x in rew_patch]}")
    ck("改描述：正文已换成新描述",
       any(NEW_TEXT in t for v in before.values() for t in [x[1] for x in v])
       and not anywhere(rew["text"]))
    ck("改描述：前缀保留",
       all(t.startswith("（") for v in before.values() for t in [x[1] for x in v]
           if NEW_TEXT in t),
       f"{[t[:12] for v in before.values() for t in [x[1] for x in v] if NEW_TEXT in t]}")

    # 4 删除单条
    ck("删除单条：该条已消失", not anywhere(dele["text"]))
    ck("删除单条：补丁 propagate=false",
       any(x.get("line") == dele["line"] and x.get("propagate") is False for x in excl),
       f"{[(x.get('line'), x.get('propagate')) for x in excl]}")

    # 5 按词删除：只摘点名的那种，同行其他声音保留
    hits_after = sum(1 for v in before.values() for _, t in v if phrase in t)
    ck("按词删除：点名的那条已消失", not anywhere(word_ent["text"]))
    ck("按词删除：全书含该词的建议变少",
       hits_after < hits_before, f"{hits_before} → {hits_after}")
    # 只断言「同行还留有别的建议」，不再比对文本逐字相等：
    # 11-14 换成场景状态机后，场景搭建的描述本身会变（旧锚点→通用场所声景），
    # 逐字相等会让这条用例在每次改规则时假失败。
    _sib_line = (siblings[0].get("line") if siblings else None)
    _sib_left = [t for ln, v in before.items() if ln == _sib_line for _, t in v]
    ck("按词删除：无关的其他建议保留",
       bool(_sib_left), f"line {_sib_line} 剩余 {_sib_left[:2]}")

    # 6 新增
    ck("新增：已挂到目标行",
       any(ADD_TEXT in t for t in texts(before, add_line)),
       f"line {add_line}: {texts(before, add_line)}")

    # 7 「改描述」备注清洗：整句复制不会双前缀，增量补字原样保留，范围词仍能剥
    ck("改描述：整句复制时剥掉类型标签",
       af.clean_rewrite_text("（音效）：界面浮现的轻响。") == "界面浮现的轻响。",
       repr(af.clean_rewrite_text("（音效）：界面浮现的轻响。")))
    ck("改描述：只补一项时原样保留",
       af.clean_rewrite_text("界面浮现的轻响，数据流的声音") == "界面浮现的轻响，数据流的声音")
    ck("改描述：范围词仍会剥掉",
       af.clean_rewrite_text("全书都改成" + NEW_TEXT) == NEW_TEXT)
    ck("改描述：前缀与范围词同时出现也能剥净",
       af.clean_rewrite_text("（音乐起）：全书都改成低频脉冲") == "低频脉冲")
    mini_before = {10: [("sfx", "（音效）：界面浮现的轻响")]}
    mini_after = {}
    rd.apply_patches(mini_before, mini_after, None, None, None, [{
        "line": 10, "trigger": "界面浮现的轻响", "scope": "line",
        "new_text": af.clean_rewrite_text("（音效）：界面浮现的轻响，数据流的声音")}])
    mini_text = mini_before[10][0][1]
    ck("改描述：真实回灌后没有双前缀且加的那项在稿子里",
       mini_text == "（音效）：界面浮现的轻响，数据流的声音", repr(mini_text))
    # 组合 / 场景搭建类以前只换 trigger 那个词，现已与普通条目统一为整句替换
    combo = "（音效·组合）：脚步声，木门开合，门轴吱呀（3 个叠加音效）"
    combo_before = {20: [("sfx", combo)]}
    rd.apply_patches(combo_before, {}, None, None, None, [{
        "line": 20, "trigger": "脚步声", "scope": "line",
        "new_text": "脚步声，数据流的声音"}])
    combo_after = combo_before[20][0][1]
    ck("组合类改描述：整句替换，不再只换首个发声词",
       combo_after == "（音效·组合）：脚步声，数据流的声音", repr(combo_after))

    print(f"建议文档：{MD}")
    print(f"回灌统计：{st}\n")
    bad = 0
    for name, ok, detail in checks:
        print(("[PASS] " if ok else "[FAIL] ") + name + (f"   {detail}" if not ok else ""))
        bad += 0 if ok else 1
    print(f"\n合计 {len(checks) - bad}/{len(checks)} 通过")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
