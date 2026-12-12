# -*- coding: utf-8 -*-
"""把 meter 的计数渲染成对照表：改前 vs 改后，一眼看出降了多少。"""


def selftest():
    base = {"calls": 10, "chars": 10000,
            "by_stage": {"角色判定": {"calls": 10, "chars": 10000}}}
    cur = {"calls": 10, "chars": 5000,
           "by_stage": {"角色判定": {"calls": 10, "chars": 5000}}}
    txt = render(cur, base)
    assert "-50.0%" in txt, txt
    assert "角色判定" in txt, txt
    bare = render(cur)
    assert "对比基线" in bare
    # 阶段消失时也要显示「已移除」，不能静默丢行
    gone = render({"calls": 0, "chars": 0, "by_stage": {}}, base)
    assert "角色判定" in gone and "-100.0%" in gone, gone
    # 供应商真实 token：有就显示实测，没有就明确写「未回报」，
    # 绝不能拿 est_tokens 顶上去——用户要拿它跟模型工作台逐次对数。
    with_tok = dict(cur, prompt_tokens=1200, completion_tokens=80, tokens_reported=10)
    txt = render(with_tok)
    assert "1200" in txt and "80" in txt, txt
    assert "实测" in txt, txt
    txt = render(cur)
    assert "未回报" in txt, txt
    # 基线带 sections（降量前分段实测）：本次也带 sections 时，分段行要按
    # 两边的实测值对照（名册瘦身的收益在表里是能对上的数字，不是一句说法）。
    with_sec = dict(base, sections={"roster": 10000, "frag": 0, "rules": 0, "other": 0})
    cur_sec = dict(cur, sections={"roster": 4000, "frag": 1000,
                                  "rules": 0, "other": 0})
    txt = render(cur_sec, with_sec)
    assert "| ·名册段 | 10 | 4000 |" in txt, txt
    assert "-60.0%" in txt, txt          # 10000 → 4000
    # 基线有 sections、本次没有：那是「没测」，不能报成 -100% 的收益
    txt = render(cur, with_sec)
    assert "·名册段" not in txt, txt
    # 坏基线不抛异常：基线文件是给人看的，读坏了不能把报表整挂
    assert load_baseline("//nonexistent") == {}
    print("metrics_report selftest: 通过")


def _row(name, c, chars, base_row):
    tok = int(chars * 1.5)
    if base_row is None:
        delta = "新增"
    else:
        b = int(base_row.get("chars") or 0)
        if b == 0:
            delta = "—"
        else:
            delta = "%+.1f%%" % (100.0 * (chars - b) / b)
    return "| %s | %d | %d | %d | %s |" % (name, c, chars, tok, delta)


def load_baseline(path):
    """读基线 JSON；坏文件返回 {}。基线只存数字（不含原文），可直接进仓库。"""
    import io
    import json
    try:
        return json.load(io.open(path, encoding="utf-8"))
    except Exception:
        return {}


def _sections_to_stages(snap, sections):
    """把「角色判定」按提示词分段（名册/原文片段/规则/其它）拆成几行。

    meter 只按阶段计数，无法区分同一阶段内部的构成。sections 是在**同一个
    测量脚本、同样 60 章**下测出来的字面量（基线一次、本次一次），两次口径
    相同，直接 1:1 对比即可——按比例换算反而会把「原文片段没动」报成 +3%。
    """
    if not sections:
        return {}
    calls = int((snap or {}).get("calls") or 0)
    return {name: {"calls": calls, "chars": int(sections.get(k) or 0)}
            for k, name in (("roster", "·名册段"), ("frag", "·原文片段"),
                            ("rules", "·规则段"), ("other", "·其它"))}


def render(cur, baseline=None):
    """返回 Markdown 表格。baseline 为空时最后一列写「—」。"""
    out = ["| 阶段 | 调用次数 | 字符数 | 估算 token | 对比基线 |",
           "|:--|--:|--:|--:|--:|"]
    base_stages = dict((baseline or {}).get("by_stage") or {})
    # 基线可以带 sections（降量前的分段实测）：展开成分段行，与当前 sections 对照。
    for k, r in sorted(_sections_to_stages(baseline or {},
                                           (baseline or {}).get("sections")).items()):
        base_stages.setdefault(k, r)
    # 不能改写调用方传进来的 cur：render 是只读渲染，同一个 snapshot 可能被多次渲染。
    cur_stages = dict((cur.get("by_stage") or {}))
    section_rows = []
    for k, r in sorted(_sections_to_stages(cur, cur.get("sections")).items()):
        if k in base_stages:
            section_rows.append((k, r))
    seen = []
    for k, r in section_rows:
        out.append(_row(k, r.get("calls", 0), r.get("chars", 0), base_stages.get(k)))
        seen.append(k)
    for k in sorted(cur_stages):
        out.append(_row(k, cur_stages[k].get("calls", 0),
                        cur_stages[k].get("chars", 0), base_stages.get(k)))
        seen.append(k)
    # 基线有、现在没有的阶段：只有阶段行（不含分段）= 这条路真被砍掉了才写；
    # 分段行（`·名册段` 这类）在本次没有 sections 时，是「没测」不是「砍了」，
    # 报 -100% 会误导成收益。基线 by_stage 本来就是空的，不必补。
    for k in sorted((baseline or {}).get("by_stage") or {}):
        if k in seen:
            continue
        out.append(_row(k, 0, 0, (baseline or {})["by_stage"][k]))
    out.append(_row("**合计**", cur.get("calls", 0), cur.get("chars", 0),
                    {"chars": (baseline or {}).get("chars", 0)} if baseline else None))
    out.append("")
    out.append("估算 token：总计 **%d**（按 1.5 token/字上限估）"
               % int(cur.get("chars", 0) * 1.5))
    # 供应商实测 token：这是唯一能跟模型工作台对上的数。
    # 没回报时写「未回报」而不是写 0——0 会被误读成"没花钱"。
    p_tok, c_tok = cur.get("prompt_tokens"), cur.get("completion_tokens")
    if p_tok is not None or c_tok is not None:
        out.append("实测 token：prompt **%s**、completion **%s**（%d/%d 次调用回报）"
                   % ("—" if p_tok is None else p_tok,
                      "—" if c_tok is None else c_tok,
                      cur.get("tokens_reported") or 0, cur.get("calls") or 0))
    else:
        out.append("实测 token：**未回报**（该接口未返回 usage，只能看估算列）")
    if baseline:
        b = int(baseline.get("chars") or 0)
        if b:
            out.append("相对基线：**%+.1f%%**（%d → %d 字）"
                       % (100.0 * (cur.get("chars", 0) - b) / b,
                          b, cur.get("chars", 0)))
    return "\n".join(out)


if __name__ == "__main__":
    selftest()
