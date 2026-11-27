# -*- coding: utf-8 -*-
"""三处改造的联调验收（不是单元测试）。

跑法：
    cd engine && python _t_verify/verify_v3.py [项目目录]

它拿真实项目跑一遍，把「用户 2026-11-15 提的五条」逐条打出来：
  1. 大风格（6 类）有没有进判断层提示词
  2. 整体基调 / 章节基调（11 项）的身份与落盘
  3. 音乐风格 14 项 + 推荐文案里还有没有配器话
  4. 音乐停止点（转场不停）
  5. 场景长音效（地形/时间/噪音源 + 至少 3 条 + 停止条件）
"""
import io
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENG = os.path.dirname(HERE)
sys.path.insert(0, ENG)

PDIR = (sys.argv[1] if len(sys.argv) > 1 else
        r"D:/喜马拉雅/我就是大灾变！/文稿/我就是大灾变！_完整改稿_对白标注.音效工作台")

FAIL = []


def chk(cond, msg, extra=""):
    print(("  OK   " if cond else "  FAIL ") + msg
          + (("  -> " + str(extra)[:300]) if (extra and not cond) else ""))
    if not cond:
        FAIL.append(msg)


def main():
    import tone_schema as TS
    import tone_layer
    import judge
    import scene_bed
    import scene_map
    import render_docx as R
    import parse_script_docx as P

    print("\n== 1. 枚举 ==")
    chk(len(TS.GENRE_CLASSES) == 6, "大风格 6 类")
    chk(len(TS.BOOK_TONES) == 10, "整体基调 10 项")
    chk(len(TS.CHAPTER_MOODS) == 11, "章节基调 11 项（老 8 + 新 3）")
    chk(len(TS.MUSIC_STYLES) == 14, "音乐风格 14 项")
    chk(set(TS.CHAPTER_MOODS) <= set(tone_layer.MOODS),
        "tone_layer.MOODS 覆盖全部章节基调", sorted(set(TS.CHAPTER_MOODS) - set(tone_layer.MOODS)))
    chk(set(TS.MUSIC_STYLES) <= set(tone_layer.DIRECTIONS),
        "tone_layer.DIRECTIONS 覆盖全部风格", sorted(set(TS.MUSIC_STYLES) - set(tone_layer.DIRECTIONS)))
    # tone_layer.MOODS 的 `mod` 就是音乐情绪标签词（feel 只活在 tone_schema 里）
    chk(all(v.get("mod") for v in tone_layer.MOODS.values()), "每个基调都有音乐情绪标签词(mod)")
    def _mod_ok(mod):
        if not mod:
            return False
        words = mod.split("、")
        return (1 <= len(words) <= 3
                and all(re.fullmatch(r"[\u4e00-\u9fff]+", w) for w in words)
                and all(w in tone_layer.MUSIC_MOOD_WORDS for w in words))
    chk(all(_mod_ok(v.get("mod")) for v in tone_layer.MOODS.values()),
        "基调 mod 均为 1-3 个受控音乐情绪标签词(只含汉字与「、」、取自 MUSIC_MOOD_WORDS)")
    with_inst = [k for k, v in tone_layer.DIRECTIONS.items() if v.get("instruments")]
    chk(not with_inst, "DIRECTIONS 不再带配器", with_inst)

    print("\n== 2. 大风格进提示词 ==")
    for cat, want in [("wuxia", "中式古典"), ("qihuan", "西式古典"),
                      ("dushi", "现代近代"), ("kehuan", "未来科幻")]:
        blk = judge._class_block({"category": cat})
        chk(want in blk, "%s -> %s" % (cat, want), blk)
    w = judge._class_block({"category": "wuxia"})
    chk("90%" in w, "中式古典给出国风 90% 占比", w)
    chk("5%" in w, "中式古典保留 5% 现代音效", w)

    print("\n== 3. 章节基调 ==")
    tmp = os.path.join(HERE, "_mood_tmp")
    if os.path.isdir(tmp):
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    judge.set_mood(tmp, 1, "warm", src="model")
    judge.set_mood(tmp, 2, "daily", src="user")
    judge.set_mood(tmp, 2, "dark", src="model")
    chk(judge.get_mood(tmp, 1) == "warm", "基调可写读")
    chk(judge.get_mood(tmp, 2) == "daily", "模型不覆盖用户", judge.get_mood(tmp, 2))
    chk(judge.parse_mood("这一章读起来很黑暗") == "dark", "parse_mood 认标签")
    chk(judge.parse_mood("") == "", "parse_mood 空串安全")
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

    print("\n== 4. 真实项目：音乐文案 ==")
    proj = json.load(io.open(os.path.join(PDIR, "项目.json"), encoding="utf-8"))
    src = proj.get("primary") or proj["sources"][0]["path"]
    data = P.load_script(src)
    bgms, _ = R.bgm_for_book(os.path.join(PDIR, "建议文档.md"), src, None)
    card = judge._card_of(judge.load_tone_card(PDIR))
    lib = tone_layer.load_tone()
    # 不假设第一章就有配乐段：有的书开头几章是纯叙事，规则层在那里不出 bgm
    # （实测某 255 章原稿全书只有 11 段配乐，第一段在第 3875 行，第一章根本没有）。
    # 取第一个真的有 bgm 的章来验文案，验证的是「文案」，不是「哪一章」。
    bg, ch = [], None
    for c in data["chapters"]:
        hit = [b for b in bgms if c["line"] <= b["start"] <= c["paragraphs"][-1]["line"]]
        if hit:
            bg, ch = hit, c
            break
    chk(bool(bg), "全书至少有一章取得到配乐段", (len(data["chapters"]), len(bgms)))
    BAN = ["弦乐", "管弦", "大提琴", "铜管", "木管", "定音鼓", "小号", "钢琴",
           "吉他", "贝斯", "鼓机", "合成器", "马林巴", "木琴", "拨奏",
           "riff", "双踩", "失真", "音色", "和声", "旋律线", "本书风格"]
    lines = []
    for m in bg[:4]:
        ln = tone_layer.music_line(m, card, lib, text="", vary=0)
        if ln:
            lines.append(ln)
            print("    " + ln[:150])
    chk(bool(lines), "能产出音乐行")
    bad = [w for ln in lines for w in BAN if w in ln]
    chk(not bad, "音乐行不含配器/编曲词", sorted(set(bad)))
    chk(all("（音乐起）" in ln for ln in lines), "音乐行标签正常")

    print("\n== 5. 场景长音效 ==")
    sc, _tr = scene_map.detect(ch["paragraphs"])
    beds = scene_bed.beds(ch, sc, mood_family="不安")
    chk(bool(beds), "场景产出声组", len(beds))
    lens = [len(v["env"]) for v in beds.values()]
    chk(min(lens) >= 3, "每组至少 3 条底噪", lens)
    chk(max(lens) <= 4, "每组不超过 4 条底噪", lens)
    for ln, v in list(beds.items())[:3]:
        print("    L%d %s | %s" % (ln, v["place"] or "(无场所)", "，".join(v["env"])))
        if v["mood"]:
            print("        氛围：" + v["mood"].strip("；"))
    chk(scene_bed.stop_reason("他昏了过去") != "", "昏迷 -> 环境声停")
    chk(scene_bed.stop_reason("他坐下喝了口水") == "", "普通动作不停")
    chk(scene_bed.emotion_cue("心跳如鼓") != "", "极端情绪有情绪音效")
    hit = [n for n, _ in scene_bed.env_layers("河面上飘着雾，已经是深夜")]
    chk("水·河" in hit and "时段·夜晚" in hit, "地理/时间维度命中", hit)

    print("\n== 6. 音乐停止点 ==")
    c_tr = {"music": [{"start": 161, "end": 200, "role": "氛围",
                       "role_word": "诡谲", "genre": "诡谲", "tr": True}],
            "transitions": [], "sfx": []}
    g = judge.parse_reply("M1 留 续 情绪", c_tr)["music"].get(161) or {}
    chk(g.get("stop") == "keep", "答「续」记为 keep", g)
    prompt = judge.build_prompt(ch, c_tr, ("黑暗", {}), [])
    chk("停|续" in prompt, "段末有转场才问停续")
    chk("【本章基调】" not in prompt, "没传 mood 时不硬塞基调行")
    prompt2 = judge.build_prompt(ch, c_tr, ("黑暗", {}), [], mood="dark")
    chk("【本章基调】" in prompt2, "传了 mood 才有本章基调")

    print("\n== 结果 ==")
    if FAIL:
        print("  失败 %d 项：" % len(FAIL))
        for f in FAIL:
            print("   - " + f)
        return 1
    print("  全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
