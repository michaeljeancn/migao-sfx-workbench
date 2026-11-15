# -*- coding: utf-8 -*-
"""整条链路的一致性测试：同一输入、同一命令，跑两遍是否给同样结果。

用户要问的其实是这个——从「行号+音效音乐建议」到「评审页」这一整条链，
交接给小模型（Qwen3-0.6B）重跑时，能不能复现我这边已经交付的结果。

本脚本只测**模型真正负责的那一段**：逐行挑描述词（narrow）。
每遍都另起**独立子进程**跑（同一进程内连跑会命中服务热态，永远显示一致，
这正是最容易误判"很稳"的坑），再逐行比较。
只测这一段，是因为下游（精度配额 / 基调 / 渲染 / 评审页）是纯 Python 确定性代码，
变量只有模型这一处。

用法：先 `python serve.py 0.6b`，再
    python test_pipeline_consistency.py --limit-lines 200 --passes 3
"""
import argparse
import collections
import json
import os
import subprocess
import sys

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
sys.path.insert(0, HERE)

import local_analyze as la  # noqa: E402
import sfx_tool  # noqa: E402


def build(limit):
    txt = _up("我就是大灾变！.txt")
    lines, _h = sfx_tool.read_text_lines(txt)
    lines = lines[:limit]
    book = os.path.basename(txt)
    cfg_path = os.path.join(HERE, "exclusion_terms.json")
    ex = la.load_exclusions(cfg_path, book=book)
    pt = la.load_place_terms(cfg_path, book=book)
    tagged = la.rule_tag_all(lines, exclusions=ex, place_terms=pt)
    slices = la.make_slices_tagged(tagged, max_chars=1000)
    return lines, tagged, slices


def run_pass(backend, slices):
    """完整跑一遍：每片一次调用，返回 {行号: 描述词} 与原始输出。"""
    words, raws = {}, []
    for sl in slices:
        raw = backend.complete(*la.build_messages_narrow(sl, no_think=True),
                               grammar=la.narrow_grammar(sl))
        raws.append(raw)
        words.update(la._parse_narrow_reply(raw, sl))
    return words, raws


def main():
    ap = argparse.ArgumentParser(description="链路一致性：同输入多跑几遍比对")
    ap.add_argument("--limit-lines", type=int, default=200)
    ap.add_argument("--passes", type=int, default=3)
    ap.add_argument("--endpoint", default="http://127.0.0.1:8080/v1")
    ap.add_argument("--worker", help="内部用：只跑一遍并把词表写成 json")
    a = ap.parse_args()

    # 关键：每遍必须**独立进程**跑。同一进程内连跑会命中服务端热态，
    # 3 遍永远 100% 一致——那正是最容易误判"很稳"的坑（实测跨进程才塌）
    if a.worker:
        lines, _tagged, slices = build(a.limit_lines)
        w, _raws = run_pass(la.LocalServerBackend(base_url=a.endpoint), slices)
        json.dump(w, open(a.worker, "w", encoding="utf-8"), ensure_ascii=False)
        return

    lines, tagged, slices = build(a.limit_lines)
    print(f"输入 {len(lines)} 行 → 规则命中 {len(tagged)} 行 → {len(slices)} 片"
          f"（每遍独立进程跑，模拟真实交付）\n")

    runs = []
    for i in range(a.passes):
        tmp = os.path.join(HERE, "_pass%d.json" % i)
        subprocess.run([sys.executable, os.path.abspath(__file__),
                        "--worker", tmp,
                        "--limit-lines", str(a.limit_lines),
                        "--endpoint", a.endpoint], check=True)
        runs.append(json.load(open(tmp, encoding="utf-8")))
        os.remove(tmp)
        print(f"  第 {i + 1} 遍：{len(runs[-1])} 行有词")

    base = {int(k): v for k, v in runs[0].items()}
    print("\n" + "=" * 66)
    print("逐行比对（以第 1 遍为基准）")
    print("=" * 66)
    all_same = True
    for i, r in enumerate(runs[1:], 2):
        w = {int(k): v for k, v in r.items()}
        common = set(base) & set(w)
        same = sum(1 for ln in common if base[ln] == w[ln])
        diff = sorted(ln for ln in common if base[ln] != w[ln])
        only_a = sorted(set(base) - set(w))
        only_b = sorted(set(w) - set(base))
        print(f"第 1 遍 vs 第 {i} 遍：共有 {len(common)} 行，"
              f"一致 {same}（{same * 100 / len(common):.1f}%），"
              f"翻转 {len(diff)}，仅前者有 {len(only_a)}，仅后者有 {len(only_b)}")
        for ln in diff[:12]:
            ctx = next((t for l, t, _a, _e in tagged if l == ln), "")
            print(f"   L{ln}: {base[ln]} → {w[ln]}   ｜原文：{ctx[:34]}")
        if diff:
            all_same = False

    # 词分布：看是否某一遍退化成单一词（比逐行翻转更该警惕）
    print("\n词分布（前 5）")
    for i, r in enumerate(runs, 1):
        top = collections.Counter(r.values()).most_common(5)
        print(f"  第 {i} 遍：{top}")

    print("\n" + "=" * 66)
    print("结论：%s" % ("多遍完全一致（确定性 OK）" if all_same
                     else "**多遍不一致** —— 同一输入无法复现同一交付物"))


if __name__ == "__main__":
    main()
