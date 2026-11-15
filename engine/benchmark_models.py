# -*- coding: utf-8 -*-
"""小模型同条件对照评测（0.5B / 0.6B 或其它 GGUF 皆可）。

设计原则：**同一批文本、同一 prompt、同一 GBNF grammar、同一 temp=0**，
唯一变量是权重。所有判据都落到可判读的逐行对照表上，不靠主观印象。

评测四组：
  1) GOLD   24 条跨题材语义题，每条给宽松的「合理描述词集合」——测语义判断力。
  2) BOOK   短书前 2000 行的规则命中行——测覆盖率、描述词分布（坍缩/熵）、耗时。
  3) ROBUST 同一批行换两种切片长度重跑——测答案可复现性（工具要给人用，必须稳定）。
  4) REAPER 用户亲自标注的 6 段 Reaper 样音（主书 L1–143）——段级弱指标，测与人类口味的一致度。

用法：
  # 先起服务：python serve.py 4b     （产品唯一模型；下列旧档位仅复现历史对照）
  python benchmark_models.py --tag 0.5b --out bench_05b.json
  # 换服务：python serve.py 0.6b
  python benchmark_models.py --tag 0.6b --no-think --out bench_06b.json
  python benchmark_models.py --report bench_05b.json bench_06b.json --md 模型对照报告.md
"""
import argparse
import collections
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import local_analyze as la  # noqa: E402

BOOK_TXT = os.path.join(HERE, "超忆神探_有声书口语版.txt")
MAIN_TXT = os.path.join(PARENT, "我就是大灾变！.txt")
CONFIG = os.path.join(HERE, "exclusion_terms.json")

# ---------------------------------------------------------------------------
# GOLD：人工构造的跨题材语义题。合理词集合刻意放宽（2–4 词），
# 只统计「是否明显跑偏」，不追求唯一答案。完整题面会在报告里逐行列出，可自行复核。
# ---------------------------------------------------------------------------
GOLD = [
    ("他握紧刀柄，额角渗出冷汗，连呼吸都放轻了。", ["紧张", "恐惧"], "悬疑·紧绷"),
    ("教堂里唱诗班缓缓吟唱，烛光摇曳。", ["神圣", "庄严", "空灵", "吟唱"], "西幻·神圣"),
    ("孩子扑进母亲怀里，一家人笑作一团。", ["温馨", "开心"], "日常·亲情"),
    ("老人合上眼，嘴角带着释然的笑。", ["释然", "宁静"], "日常·释怀"),
    ("荒原上只剩风声，四下望不见一个人。", ["荒凉", "空旷", "空灵", "萧索"], "荒野·空旷"),
    ("他站在废墟里，一句话也说不出来。", ["迷茫", "悲伤", "荒凉", "萧索"], "灾后·失神"),
    ("她把匕首抵在自己颈上，眼神没有一丝动摇。", ["决绝", "紧张", "压抑"], "决意"),
    ("得知噩耗，他跪在雨里失声痛哭。", ["悲伤", "悲愤"], "噩耗"),
    ("全场屏息，等待判决宣读。", ["压抑", "紧张", "庄严"], "法庭·肃穆"),
    ("诡异的童谣在空荡的走廊里回响。", ["诡谲", "压抑", "恐惧"], "恐怖·诡谲"),
    ("多年后重逢，两人只是相视一笑。", ["释然", "温馨"], "重逢"),
    ("他一把掀翻桌子，怒吼着冲了出去。", ["愤怒", "悲愤"], "暴怒"),
    ("深夜的图书馆，只有翻书声和钟声。", ["宁静", "环境音源"], "夜·静"),
    ("烟花炸开，人群爆发出欢呼。", ["热闹", "狂喜", "开心"], "庆典"),
    ("她终于等到了那封信，喜极而泣。", ["狂喜", "开心", "释然"], "喜讯"),
    ("雪落在无人的站台上，列车早已开走。", ["荒凉", "萧索", "空旷", "宁静", "悲伤"], "离别"),
    ("神像前香火缭绕，众人俯首叩拜。", ["庄严", "神圣", "隆重"], "祭祀"),
    ("他不知道自己该往哪里去。", ["迷茫", "萧索"], "迷失"),
    ("留声机里放着一首老歌，屋里没人说话。", ["播放", "环境音源", "宁静", "萧索"], "有源音乐"),
    ("僧人们低声吟唱，香烟袅袅升起。", ["吟唱", "神圣", "庄严", "空灵", "环境音源"], "仪式"),
    ("庆功宴上觥筹交错，人声鼎沸。", ["热闹", "开心", "隆重"], "宴席"),
    ("他听见身后脚步声越来越近，却不敢回头。", ["紧张", "恐惧", "压抑"], "追逃"),
    ("乐手们举起琴弓，前奏缓缓响起。", ["演奏", "环境音源", "隆重", "庄严"], "现场演奏"),
    ("空荡荡的大厅里，只剩她一个人的回声。", ["空旷", "空灵", "荒凉", "宁静", "压抑"], "空场"),
]

# 用户 Reaper 工程实测的 6 段样音，按参考档 line_range 与 note 里的近似映射
REAPER = [
    (1, 9, ["宁静", "空灵"], "Classical Wonder·轻松"),
    (9, 58, ["庄严", "隆重", "空旷"], "Classical Ms Bent·偏严肃"),
    (62, 79, ["诡谲", "压抑"], "Dark Ambiance·邪恶"),
    (84, 100, ["紧张", "恐惧"], "Red Moon·紧张"),
    (107, 122, ["庄严", "神圣", "空灵"], "The 4th world·庄严"),
    (128, 143, ["隆重", "庄严", "诡谲"], "The ritual·仪式感"),
]


def gold_tagged():
    out = []
    for i, (txt, _ok, _note) in enumerate(GOLD, start=90001):
        a, e = la._rule_tag(txt, [], [])
        out.append((i, txt, a, e))
    return out


def book_tagged(limit=2000):
    lines = open(BOOK_TXT, encoding="utf-8", errors="ignore").read().splitlines()[:limit]
    book = os.path.basename(BOOK_TXT)
    ex = la.load_exclusions(CONFIG, book=book)
    pl = la.load_place_terms(CONFIG, book=book)
    return la.rule_tag_all(lines, exclusions=ex, place_terms=pl)


def reaper_tagged():
    lines = open(MAIN_TXT, encoding="utf-8", errors="ignore").read().splitlines()[:143]
    book = os.path.basename(MAIN_TXT)
    ex = la.load_exclusions(CONFIG, book=book)
    pl = la.load_place_terms(CONFIG, book=book)
    return la.rule_tag_all(lines, exclusions=ex, place_terms=pl)


def run_slices(backend, tagged, max_chars, no_think):
    """返回 (words dict, 秒数, 片数, 原始输出行数 / 期望行数)。"""
    slices = la.make_slices_tagged(tagged, max_chars=max_chars)
    words, raw_lines = {}, 0
    t0 = time.time()
    for sl in slices:
        raw = backend.complete(*la.build_messages_narrow(sl, no_think=no_think),
                               grammar=la.narrow_grammar(sl))
        raw_lines += len(raw.splitlines())
        words.update(la._parse_narrow_reply(raw, sl))
    return words, time.time() - t0, len(slices), raw_lines, len(tagged)


def distribution(words, total):
    cnt = collections.Counter(words.values())
    n = sum(cnt.values())
    h = -sum((c / n) * math.log(c / n) for c in cnt.values()) if n else 0.0
    return {
        "unique": len(cnt),
        "top1": cnt.most_common(1)[0][0] if cnt else "",
        "top1_ratio": round((cnt.most_common(1)[0][1] / n) if n else 0, 4),
        "entropy_norm": round(h / math.log(len(la.ROLE_WORD_VOCAB)), 4),
        "dist": dict(cnt.most_common()),
    }


def evaluate(tag, endpoint, no_think, full_book=False):
    backend = la.LocalServerBackend(base_url=endpoint)
    # 连通性检查：失败时不要静默产出全空结果
    probe = backend.complete("只回复 OK", "OK", grammar='root ::= "OK"')
    if "OK" not in probe:
        raise RuntimeError("服务不可用或 grammar 未生效：%s -> %r" % (endpoint, probe[:200]))

    result = {"tag": tag, "endpoint": endpoint, "no_think": no_think}

    # 1) GOLD 语义题
    gt = gold_tagged()
    gw, sec, nsl, rawl, expl = run_slices(backend, gt, 1000, no_think)
    rows = []
    for i, (txt, ok, note) in enumerate(GOLD, start=90001):
        got = gw.get(i, "")
        rows.append({"line": i, "text": txt, "expect": ok, "note": note,
                     "got": got, "hit": got in ok})
    result["gold"] = {
        "total": len(GOLD), "hit": sum(1 for r in rows if r["hit"]),
        "rate": round(sum(1 for r in rows if r["hit"]) / len(GOLD), 4),
        "seconds": round(sec, 2), "rows": rows,
    }

    # 2) BOOK：覆盖率 / 分布 / 耗时
    bt = book_tagged()
    bw, sec, nsl, rawl, expl = run_slices(backend, bt, 1000, no_think)
    result["book"] = {
        "lines": len(bt), "covered": len(bw),
        "coverage": round(len(bw) / len(bt), 4) if bt else 0,
        "seconds": round(sec, 2), "slices": nsl,
        "raw_lines": rawl, "expected_lines": expl,
        **distribution(bw, len(bt)),
        "words": {str(k): v for k, v in bw.items()},
        "texts": {str(ln): (tx[:60], "/".join(a), "/".join(e)) for ln, tx, a, e in bt},
    }

    # 3) ROBUST：换切片长度重跑，比较同一行答案是否一致
    w700, _, _, _, _ = run_slices(backend, bt, 700, no_think)
    w1400, _, _, _, _ = run_slices(backend, bt, 1400, no_think)
    common = set(w700) & set(w1400)
    same = sum(1 for ln in common if w700[ln] == w1400[ln])
    result["robust"] = {
        "pairs": len(common), "same": same,
        "consistency": round(same / len(common), 4) if common else 0,
        "versus_baseline": round(
            sum(1 for ln in set(bw) & set(w1400) if bw[ln] == w1400[ln]) /
            max(1, len(set(bw) & set(w1400))), 4),
    }

    # 4) REAPER：段级主导词是否落在用户标过的口味附近
    rt = reaper_tagged()
    rw, _, _, _, _ = run_slices(backend, rt, 1000, no_think)
    seg_rows = []
    for a, b, ok, note in REAPER:
        in_seg = [w for ln, w in rw.items() if a <= ln <= b]
        dom = collections.Counter(in_seg).most_common(1)[0][0] if in_seg else ""
        seg_rows.append({"range": [a, b], "note": note, "expect": ok,
                         "lines": len(in_seg), "dominant": dom, "hit": dom in ok})
    result["reaper"] = {
        "hit": sum(1 for r in seg_rows if r["hit"]), "total": len(REAPER),
        "rows": seg_rows,
    }

    # 5) 可选：整本速度（不渲染文档，只跑模型推理）
    if full_book:
        all_lines = open(BOOK_TXT, encoding="utf-8", errors="ignore").read().splitlines()
        book = os.path.basename(BOOK_TXT)
        ft = la.rule_tag_all(all_lines,
                             exclusions=la.load_exclusions(CONFIG, book=book),
                             place_terms=la.load_place_terms(CONFIG, book=book))
        _, sec, nsl, _, _ = run_slices(backend, ft, 1000, no_think)
        result["full"] = {"lines": len(all_lines), "tagged": len(ft),
                          "slices": nsl, "seconds": round(sec, 2)}
    return result


def gold_repeat(endpoint, no_think, out):
    """把 24 道语义题用 5 种切片长度各跑一遍，排除「单次分片运气」。

    工具要给人用，同一行不该因为分片边界变了就换答案；这里同时给出平均分与稳定命中题数。
    """
    backend = la.LocalServerBackend(base_url=endpoint)
    gt = gold_tagged()
    sizes = [600, 800, 1000, 1200, 1500]
    runs, per_question = [], collections.defaultdict(list)
    for mc in sizes:
        w, sec, nsl, _, _ = run_slices(backend, gt, mc, no_think)
        hits = []
        for i, (_txt, ok, _note) in enumerate(GOLD, start=90001):
            hit = w.get(i, "") in ok
            hits.append(hit)
            per_question[i].append(hit)
        runs.append({"max_chars": mc, "hit": sum(hits),
                     "rate": round(sum(hits) / len(hits), 4),
                     "slices": nsl, "seconds": round(sec, 2)})
    res = {
        "endpoint": endpoint, "no_think": no_think, "runs": runs,
        "avg_hit": round(sum(r["hit"] for r in runs) / len(runs), 2),
        "avg_rate": round(sum(r["rate"] for r in runs) / len(runs), 4),
        "stable_hit": sum(1 for v in per_question.values() if all(v)),
        "never_hit": sum(1 for v in per_question.values() if not any(v)),
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    print("=== 语义题多切片重复（%s, no_think=%s） ===" % (endpoint, no_think))
    for r in runs:
        print("  max_chars=%-5d 命中 %2d/24 (%.1f%%)  %d 片  %.1fs" %
              (r["max_chars"], r["hit"], r["rate"] * 100, r["slices"], r["seconds"]))
    print("  平均 %.2f/24 (%.1f%%) | 5 次全中 %d 题 | 5 次全不中 %d 题" %
          (res["avg_hit"], res["avg_rate"] * 100, res["stable_hit"], res["never_hit"]))
    print("  结果 %s" % out)
    return res


def report(paths, md_path):
    data = [json.load(open(p, encoding="utf-8")) for p in paths]
    tags = [d["tag"] for d in data]
    L = ["# 小模型同条件对照报告", "",
         "> 同一批文本 / 同一 prompt / 同一 GBNF grammar / temp=0，唯一变量是权重。",
         "> 服务地址 %s；`--no-think` 见下表。" % data[0]["endpoint"], "",
         "## 汇总", "",
         "| 指标 | %s |" % " | ".join(tags),
         "|---|%s|" % "|".join(["---"] * len(tags))]

    def row(name, key, fmt=lambda v: str(v), pct=False):
        vals = []
        for d in data:
            v = d
            for k in key.split("."):
                v = v[k]
            vals.append(fmt(v))
        L.append("| %s | %s |" % (name, " | ".join(vals)))

    row("语义题命中 / 24", "gold.hit", lambda v: "%d / 24" % v)
    row("语义题命中率", "gold.rate", lambda v: "%.1f%%" % (v * 100))
    row("真实书覆盖行数", "book.covered", lambda v: "%d / %d" % (v, data[0]["book"]["lines"]))
    row("描述词 unique", "book.unique")
    row("最高频词", "book.top1")
    row("最高频词占比（越低越好）", "book.top1_ratio", lambda v: "%.1f%%" % (v * 100))
    row("分布熵 / 最大熵（越高越好）", "book.entropy_norm")
    row("切片鲁棒性（同行同词率）", "robust.consistency", lambda v: "%.1f%%" % (v * 100))
    row("Reaper 6 段口味命中", "reaper.hit", lambda v: "%d / 6" % v)
    row("前 2000 行耗时", "book.seconds", lambda v: "%.1f s" % v)
    if all("full" in d for d in data):
        row("全本 13184 行耗时", "full.seconds", lambda v: "%.1f s" % v)
    row("no_think", "no_think", lambda v: "是" if v else "否")
    L += ["", "> 语义题命中使用宽松合理集合（每题 2–5 个可接受词）；完整题面与逐行答案见下，可自行复核。", ""]

    L += ["## 语义题逐行对照（GOLD 24 题）", "",
          "| # | 原文 | 合理词集合 | %s |" % " | ".join(tags),
          "|---|---|---|%s|" % "|".join(["---"] * len(tags))]
    for i, g in enumerate(data[0]["gold"]["rows"]):
        cells = []
        for d in data:
            r = d["gold"]["rows"][i]
            cells.append("%s%s" % (r["got"] or "—", " ✓" if r["hit"] else " ✗"))
        L.append("| %d | %s | %s | %s |" %
                 (g["line"] - 90000, g["text"], "/".join(g["expect"]), " | ".join(cells)))

    L += ["", "## 真实书抽样对照（短书前 2000 行，取前 30 条规则命中行）", "",
          "| 行 | 原文（截 40 字） | 规则标签 | %s |" % " | ".join(tags),
          "|---|---|---|%s|" % "|".join(["---"] * len(tags))]
    base = data[0]["book"]["texts"]
    keys = sorted(base, key=lambda x: int(x))[:30]
    for k in keys:
        tx, a, e = base[k]
        label = "/".join(x for x in [a, e] if x) or "—"
        cells = [d["book"]["words"].get(k, "—") or "—" for d in data]
        L.append("| L%s | %s | %s | %s |" % (k, tx[:40], label, " | ".join(cells)))

    L += ["", "## 描述词分布（前 8）", ""]
    for d in data:
        top = list(d["book"]["dist"].items())[:8]
        L.append("- **%s**：%s" % (d["tag"], "、".join("%s %d" % (w, n) for w, n in top)))

    L += ["", "## Reaper 6 段（用户亲自标注的样音口味）", "",
          "| 段 | 样音 | 期望 | %s |" % " | ".join(tags),
          "|---|---|---|%s|" % "|".join(["---"] * len(tags))]
    for i, r in enumerate(data[0]["reaper"]["rows"]):
        cells = []
        for d in data:
            rr = d["reaper"]["rows"][i]
            cells.append("%s (%d 行)%s" % (rr["dominant"] or "—", rr["lines"],
                                           " ✓" if rr["hit"] else " ✗"))
        L.append("| L%d–%d | %s | %s | %s |" %
                 (r["range"][0], r["range"][1], r["note"], "/".join(r["expect"]),
                  " | ".join(cells)))
    L += ["", "> Reaper 是段级弱指标：用户标的是整段配乐口味，逐行文本未必体现，仅作参考。", ""]

    md = "\n".join(L) + "\n"
    open(md_path, "w", encoding="utf-8").write(md)
    print("报告已写出：%s" % md_path)
    print(md[:1800])


def main():
    ap = argparse.ArgumentParser(description="小模型同条件对照评测")
    ap.add_argument("--tag", help="本次结果标识，如 0.5b / 0.6b / 0.6b_think")
    ap.add_argument("--out", help="结果 JSON 路径")
    ap.add_argument("--endpoint", default="http://127.0.0.1:8080/v1")
    ap.add_argument("--no-think", action="store_true", help="system 里加 /no_think（Qwen3）")
    ap.add_argument("--full", action="store_true", help="追加整本书推理耗时（约 1–2 分钟）")
    ap.add_argument("--report", nargs="+", help="不连服务，改为汇总若干结果 JSON")
    ap.add_argument("--gold-repeat", action="store_true",
                    help="把 24 道语义题用 5 种切片长度各跑一遍，测稳定性（需 --out）")
    ap.add_argument("--md", default=os.path.join(HERE, "模型对照报告.md"))
    args = ap.parse_args()

    if args.report:
        report(args.report, args.md)
        return
    if args.gold_repeat:
        if not args.out:
            ap.error("--gold-repeat 需要 --out")
        gold_repeat(args.endpoint, args.no_think, args.out)
        return
    if not args.tag or not args.out:
        ap.error("评测模式需要 --tag 与 --out")
    res = evaluate(args.tag, args.endpoint, args.no_think, full_book=args.full)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    print("\n=== %s ===" % args.tag)
    print("语义题   %d/24 (%.1f%%)" % (res["gold"]["hit"], res["gold"]["rate"] * 100))
    print("覆盖率   %d/%d" % (res["book"]["covered"], res["book"]["lines"]))
    print("分布     unique=%d top1=%s %.1f%% 熵=%.3f" %
          (res["book"]["unique"], res["book"]["top1"],
           res["book"]["top1_ratio"] * 100, res["book"]["entropy_norm"]))
    print("鲁棒性   %.1f%%" % (res["robust"]["consistency"] * 100))
    print("Reaper   %d/6" % res["reaper"]["hit"])
    print("耗时     %.1f s (前2000行, %d 片)" % (res["book"]["seconds"], res["book"]["slices"]))
    if "full" in res:
        print("全本     %.1f s (%d 行)" % (res["full"]["seconds"], res["full"]["lines"]))
    print("结果     %s" % args.out)


if __name__ == "__main__":
    main()
