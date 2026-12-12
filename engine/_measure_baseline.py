# -*- coding: utf-8 -*-
"""基线测量：用 dry-run 后端（不发网络）跑角色判定，量出真实 prompt 总量。

只读用户的工程文件，不写任何东西。输出 JSON 只含数字，不含原文。
用法：
    python _measure_baseline.py <txt路径> [章数上限]
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


class DryRun(object):
    """同后端接口，只量不发送。返回空 JSON，让下游走规则兜底。"""

    def __init__(self):
        self.chars = 0
        self.calls = 0

    def complete(self, system_text, user_text, grammar=None):
        self.calls += 1
        self.chars += len(system_text or "") + len(user_text or "")
        import meter
        meter.record("角色判定", system_text, user_text, ok=True)
        return "{}"


def main():
    import parse_script_docx as PSD
    import role_assign as RA
    import meter

    txt = sys.argv[1]
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    d = PSD.load_script(txt)
    chapters = list(range(min(limit, len(d["chapters"])))) if limit else None
    be = DryRun()
    meter.reset()
    meter.begin("角色判定")
    RA.assign(d, chapters=chapters, backend=be)
    snap = meter.snapshot()
    src = 0
    for c in (d["chapters"] if not chapters else [d["chapters"][i] for i in chapters]):
        for p in c["paragraphs"]:
            src += len((p.get("clean") or p.get("text") or ""))
    out = {
        "chapters": len(chapters) if chapters else len(d["chapters"]),
        "source_chars": src,
        "prompt_chars": snap["chars"],
        "calls": snap["calls"],
        "ratio": round(1.0 * snap["chars"] / src, 2) if src else 0,
        "avg_chars_per_call": int(snap["chars"] / max(1, snap["calls"])),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    dest = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                        "docs", "superpowers", "plans", "baseline_2026-12-10.json")
    try:
        with open(dest, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print("已写入", dest)
    except Exception as e:
        print("未写入基线文件：", e)


if __name__ == "__main__":
    main()
