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
import tempfile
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

# 用户删光项目文件后也要能测：本地样例不可用时就地造一份最小文稿。
FIXTURE_LINES = [
    "第一章 试验场",
    "　　清晨的阳光照进房间，鸟鸣稀疏。",
    "　　他停了一下，没有立刻说话。",
    "　　屋里很静。",
    "　　他在原地想了一会儿。",
    "　　走廊尽头没有人。",
    "　　林澈推开木门，门轴吱呀。",
    "　　他抬起头。",
    "　　又低下头。",
    "　　远处似乎有人走过。",
    "　　他等了几秒。",
    "　　林澈走过地板，脚步声清晰。",
    "　　他没有回头。",
    "　　墙上的钟停在八点。",
    "　　窗外的光更暗了。",
    "　　他继续向前。",
    "　　林澈倒了一杯水，水声很轻。",
    "　　他喝了一口。",
    "　　桌角有一道旧划痕。",
    "　　他用手摸了摸。",
    "　　他想起点什么。",
    "　　远处敲响三下钟声。",
    "　　没有人回答。",
    "　　他看向门口。",
    "　　走廊依然空着。",
    "　　他深吸一口气。",
    "　　林澈听见电话响起，铃声急促。",
    "　　他接起电话。",
    "　　听筒里只有电流声。",
    "　　他说了一声喂。",
    "　　对方没有出声。",
    "　　林澈摔碎了杯子。",
    "　　他后退一步。",
    "　　雷声响起。",
    "　　他站在门口没有动。",
    "　　四周又安静下来。",
    "　　远处传来一阵风声。",
    "　　他站在门口没有动。",
    "　　四周又安静下来。",
    "　　酒杯落地，玻璃碎裂。",
    "　　他没有说话。",
    "　　剑光一闪，寒芒刺眼。",
]

sys.path.insert(0, HERE)
import render_docx as rd         # noqa: E402
import apply_feedback as af      # noqa: E402
import precision                 # noqa: E402
import tone_layer                # noqa: E402


def build_fixture():
    """没有本机项目文件时，造一份通用测试稿 + 建议文档 + 反馈模板。"""
    td = tempfile.mkdtemp(prefix="migao_fbtest_")
    script = os.path.join(td, "测试书.txt")
    with open(script, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(FIXTURE_LINES) + "\n")
    md = os.path.join(td, "建议文档.md")
    out = subprocess.run(
        [sys.executable, "sfx_tool.py", script, "--out", md,
         "--offline", "--mode", "rule"],
        cwd=HERE, capture_output=True, text=True, encoding="utf-8")
    if out.returncode or not os.path.exists(md):
        raise SystemExit("造测试建议文档失败：\n" + out.stdout + out.stderr)
    review_dir = os.path.join(td, "评审")
    os.makedirs(review_dir, exist_ok=True)
    data_out = os.path.join(review_dir, "评审数据.json")
    html = os.path.join(review_dir, "样章评审.html")
    out = subprocess.run(
        [sys.executable, "review_harness.py", "--script", script, "--md", md,
         "--chapter", "1", "--grade", "精配", "--sfx", "auto",
         "--tone", "auto", "--out", html, "--data-out", data_out],
        cwd=HERE, capture_output=True, text=True, encoding="utf-8")
    tpl = os.path.join(review_dir, "feedback_template.json")
    if out.returncode or not os.path.exists(tpl):
        raise SystemExit("造测试反馈模板失败：\n" + out.stdout + out.stderr)
    return md, script, tpl


def resolve_samples():
    """优先用本机现有评审数据；用户删光项目文件后自动退回自造夹具。"""
    import release_app as ra
    md = (ra.review_meta() or {}).get("md") or ""
    tpl = os.path.join(HERE, "feedback_template.json")
    if md and os.path.exists(md) and os.path.exists(tpl):
        return os.path.basename(md), SCRIPT, tpl
    return build_fixture()


def load_plan(md, script_path):
    roles = _up("角色分配表.md")
    if not os.path.exists(roles):
        roles = None
    data = rd.load_script(script_path, roles)
    mat = datafiles.load(os.path.join(HERE, "sfx_material.json"))
    cfg = rd.config_for(mat, script_path, md)
    tone = tone_layer.resolve_tone("auto", script_path)
    bgms, _ = rd.bgm_for_book(md, script_path, mat)
    return precision.build_graded_plan(data["chapters"][0], bgms, cfg, "advanced",
                                       tone=tone)


def texts(d, ln, kind=None):
    return [t for k, t in d.get(ln, []) if kind is None or k == kind]


def strip_prefix(t):
    """「（音效）：木门开合，门轴吱呀。」→「木门开合，门轴吱呀」"""
    s = re.sub(r"^（[^）]*）[：:]\s*", "", t or "")
    return s.strip().rstrip("。．.，,；;、!！?？")


def main():
    MD, script_for_test, tpl_path = resolve_samples()
    tpl = json.load(open(tpl_path, encoding="utf-8"))
    SFX_KINDS = ("sfx", "sfx_combo", "sfx_scene")
    ALL = [e for e in tpl["entries"] if e.get("text")]
    E = [e for e in ALL if e.get("kind") in SFX_KINDS]
    before, after_plan, _counts = load_plan(MD, script_for_test)

    flat = Counter(t for v in before.values() for _, t in v)

    def present(line, text):
        return any(t == text for _, t in before.get(line, []))

    def anywhere(text):
        return any(t == text for v in before.values() for _, t in v)

    used = set()

    def pick(pool, ok=lambda e: True):
        """样本必须「文本 + 行号」都还在当前计划里，且各用例不抢同一行。"""
        for e in pool:
            if (e["line"] not in used and present(e["line"], e["text"])
                    and ok(e)):
                used.add(e["line"])
                return e
        return None

    # 保留用音效/场景类；改描述可用音乐，不占用稀缺的单点音效样本。
    keep = pick(E, lambda e: flat.get(e["text"]) == 1)
    if not keep:
        raise SystemExit("样本不足：找不到可用的保留建议")
    keep_line, keep_text = keep["line"], keep["text"]

    move = pick(E, lambda e: e["line"] >= 4 and flat.get(e["text"]) == 1
                and not present(e["line"] - 2, e["text"]))
    if not move:
        raise SystemExit("样本不足：找不到可移动的唯一建议")

    rew = pick(E, lambda e: flat.get(e["text"]) == 1)
    if not rew:
        raise SystemExit("样本不足：找不到唯一的可改写建议")

    # 单条删除只测「单独音效」：场景搭建/组合是整块建议，不属于逐条删除的语义；
    # 含逗号的那条留给「按词删除」，用例之间不抢同一行。
    dele = pick([e for e in E if e["kind"] == "sfx" and "，" not in e["text"]],
                lambda e: flat.get(e["text"]) == 1)
    if not dele:
        raise SystemExit("样本不足：找不到唯一的可删除单条音效")

    # 按词删除：从含逗号的单条音效里取最后一个声音，另一条无关建议必须留着。
    # 目标词必须真的出现在当前成品里，否则测的不是补丁而是过期样本。
    cand = pick([e for e in E if e["kind"] == "sfx" and "，" in e["text"]],
                lambda e: flat.get(e["text"]) == 1)
    segs = [x for x in strip_prefix(cand["text"]).split("，") if len(x) >= 2] if cand else []
    sib = next((e for e in ALL if cand and e is not cand and segs
                and all(x not in e["text"] for x in segs)), None)
    if not (cand and segs and sib):
        raise SystemExit("样本不足：找不到可用于按词删除的建议")
    word_ent, phrase, siblings = cand, segs[-1], [sib]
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
