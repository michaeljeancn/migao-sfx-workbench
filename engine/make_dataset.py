#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
弱监督训练数据生成（本机可跑，零训练依赖）
==========================================
为「0.5B 专用配乐分类器」造 (文本行 -> 描述词) 样本，不靠人工标几万行。

三路信号一致性投票：
  ① reference：ch1_reference_profile.json 的 line_range 锚定
     —— 用户在 Reaper 里亲自选的 6 段样音，是全库唯一的【金标准】。
  ② heuristic：local_analyze._ROLE_HEURISTIC 的关键词 -> 描述词映射（跨书通用）。
  ③ teacher：--teacher-cues 指定的模型输出（3B/1.5B/0.5B 皆可），
     如 .cache/teacher_cues_05b.json，由 analyze_hybrid/analyze_narrow 导出。

判定：≥2 路一致 -> train.jsonl（高置信）；仅 1 路 -> train.jsonl（标 low_conf）；
      多路冲突 -> review.jsonl（交人工审，通常只有几百条）。
      仅 reference 命中 -> 直接金标准，不参与冲突判定。

输出格式（每行一条 JSON，供 LoRA SFT）：
  {"text": "...", "ctx": "动作:.. 环境:..", "label": "宁静",
   "sources": ["reference","heuristic"], "confidence": "high", "book": "...", "line": 12}

用法：
  python make_dataset.py                          # 只用 ①+②，零依赖
  python make_dataset.py --teacher-cues .cache/teacher_cues_05b.json
  python make_dataset.py --books ../我就是大灾变！.txt 超忆神探_有声书口语版.txt

训练配方（本机 Python 3.13 且缺 torch/peft，建议在 Python 3.11 独立 venv 或云端跑）：
  1) 底座：Qwen/Qwen2.5-0.5B-Instruct（safetensors），或 Qwen/Qwen3.5-0.8B
     （后者官方定位就是 task-specific fine-tuning，但需最新版 llama.cpp 推理）。
  2) LoRA SFT：LLaMA-Factory / TRL，completion-only loss（只算 label token 的 loss），
     序列 <128 token，r=16, alpha=32, lr=2e-4, 3 epochs, batch 16。
     输入模板固定为 `原文 | ctx`，输出固定为 `label` 一个词。
  3) 评测：留一本没训过的书做跨书测试 + selftest.py 的跨题材用例；
     指标 = label 准确率 / 词表合规率 / 全本耗时。不要只看训练损失。
  4) 合并 LoRA -> 转 GGUF -> llama-quantize Q4_K_M -> 放回本目录，
     用 --narrow 直接接线（推理端不需要任何 Python 训练栈）。
  5) 【口味解耦】个人口味（Reaper 样音）只留在 ch1_reference_profile.json 查表层，
     绝不烘进模型权重，否则换一个用户就要重训。
"""
import argparse
import collections
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
import local_analyze as la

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

# role + note 关键字 -> 描述词（把 Reaper 实选段翻成可训练的标签）
NOTE_WORD = [("轻松", "宁静"), ("舒缓", "宁静"), ("严肃", "庄严"),
             ("邪恶", "诡谲"), ("紧张", "紧张"), ("仪式感", "隆重"),
             ("庄严", "庄严"), ("苍凉", "萧索"), ("绝望", "悲愤")]


def label_from_reference(ln, rules):
    for r in rules:
        lr = r.get("line_range")
        if not lr or len(lr) != 2 or not (lr[0] <= ln <= lr[1]):
            continue
        role, note = r.get("role", ""), r.get("note", "")
        bucket = {"环境": la.ROLE_ENV_WORDS, "氛围": la.ROLE_ATMO_WORDS,
                  "情绪": la.ROLE_EMO_WORDS}.get(role, [])
        for kw, w in NOTE_WORD:
            if kw in note and w in bucket:
                return w
        # 回退：按 type/genre 反查
        for w in bucket:
            if la.ROLE_WORD_DEFAULT_BGM.get(w) == (r.get("type"), r.get("genre")):
                return w
        return bucket[0] if bucket else None
    return None


def label_from_heuristic(text):
    for kw, item in la._ROLE_HEURISTIC:
        if kw in text:
            return item[1]
    return None


def main():
    ap = argparse.ArgumentParser(description="生成 0.5B 专用分类器的弱监督训练数据")
    ap.add_argument("--books", nargs="*", default=[
        _up("我就是大灾变！.txt"),
        os.path.join(HERE, "超忆神探_有声书口语版.txt")])
    ap.add_argument("--reference", default=os.path.join(HERE, "ch1_reference_profile.json"))
    ap.add_argument("--teacher-cues", default=None, help="模型导出的 cues JSON（可选第三路信号）")
    ap.add_argument("--limit-lines", type=int, default=None, help="每本只取前 N 行")
    ap.add_argument("--out", default=os.path.join(HERE, "train.jsonl"))
    ap.add_argument("--review", default=os.path.join(HERE, "review.jsonl"))
    ap.add_argument("--min-confidence", choices=["gold", "high", "low"], default="low",
                    help="写进 train.jsonl 的最低置信档（默认 low=全收，微调建议 high）")
    ap.add_argument("--balance", type=int, default=0,
                    help="每个标签最多保留 N 条，缓解类别偏斜（0=不限制，建议 300）")
    args = ap.parse_args()

    rules = []
    if os.path.exists(args.reference):
        with open(args.reference, encoding="utf-8") as f:
            rules = json.load(f).get("rules", [])
    teacher = {}
    if args.teacher_cues and os.path.exists(args.teacher_cues):
        with open(args.teacher_cues, encoding="utf-8") as f:
            for c in json.load(f):
                if c.get("role_word"):
                    teacher[c["line"]] = c["role_word"]

    train, review = [], []
    stat = collections.Counter()
    for path in args.books:
        if not os.path.exists(path):
            print(f"  跳过（未找到）：{path}")
            continue
        book = os.path.basename(path)
        lines = open(path, encoding="utf-8", errors="ignore").read().splitlines()
        if args.limit_lines:
            lines = lines[:args.limit_lines]
        ex = la.load_exclusions(os.path.join(HERE, "exclusion_terms.json"), book=book)
        pl = la.load_place_terms(os.path.join(HERE, "exclusion_terms.json"), book=book)
        is_main = "我就是大灾变" in book
        for ln, raw in enumerate(lines, 1):
            text = raw.strip()
            if not text:
                continue
            a, e = la._rule_tag(text, ex, pl)
            if not (a or e):
                continue  # 与推理时一致：只训规则命中的行
            votes = {}
            if is_main:
                w = label_from_reference(ln, rules)
                if w:
                    votes["reference"] = w
            w = label_from_heuristic(text)
            if w:
                votes["heuristic"] = w
            # 教师标签只在与本书行号一致时采用（cues 来自短书全本）
            if teacher and book.startswith("超忆神探") and ln in teacher:
                votes["teacher"] = teacher[ln]
            if not votes:
                continue
            uniq = set(votes.values())
            ctx = f"动作:{'/'.join(a) or '无'} 环境:{'/'.join(e) or '无'}"
            rec = {"text": text, "ctx": ctx, "book": book, "line": ln,
                   "sources": sorted(votes), "votes": votes}
            if "reference" in votes:
                rec["label"], rec["confidence"] = votes["reference"], "gold"
                train.append(rec); stat["gold"] += 1
            elif len(uniq) == 1:
                rec["label"] = next(iter(uniq))
                rec["confidence"] = "high" if len(votes) >= 2 else "low"
                train.append(rec); stat[rec["confidence"]] += 1
            else:
                review.append(rec); stat["review"] += 1

    rank = {"gold": 0, "high": 1, "low": 2}
    pool = [r for r in train if rank[r["confidence"]] <= rank[args.min_confidence]]
    if args.balance:
        import random
        random.seed(42)
        random.shuffle(pool)
        cnt, kept = collections.Counter(), []
        for r in pool:
            if cnt[r["label"]] < args.balance:
                kept.append(r)
                cnt[r["label"]] += 1
        pool = kept
    with open(args.out, "w", encoding="utf-8") as f:
        for r in pool:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(args.review, "w", encoding="utf-8") as f:
        for r in review:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    print("=== 弱监督数据集 ===")
    print(f"  原始弱标签 {len(train)} 条  （金标准 {stat['gold']} / 高置信 {stat['high']} / 低置信 {stat['low']}）")
    print(f"  train.jsonl 实际写入 {len(pool)} 条（筛选: {args.min_confidence}, "
          f"每类上限 {args.balance or '不限'}）")
    print(f"  review.jsonl {len(review)} 条  （信号冲突，交人工审）")
    if pool:
        c = collections.Counter(r["label"] for r in pool)
        print("  标签分布:", dict(c.most_common(10)))
        print(f"  最大类占比 {100*c.most_common(1)[0][1]/len(pool):.1f}%")
        print("  按书分布:", dict(collections.Counter(r["book"] for r in pool)))
    print("\n提示：低置信占比高时不要直接微调——先人工审 review.jsonl，")
    print("      再用 --min-confidence high --balance 300 做类平衡筛选。")


if __name__ == "__main__":
    main()
