# -*- coding: utf-8 -*-
"""判断缓存 mood 读写一致性探针（C1 回归）。

跑法：cd engine && python _t_verify/verify_cache_mood.py

只测「写缓存 → 出稿读缓存」这一段：判断层把本章基调写进指纹后，
出稿侧必须能用同样的 mood 把裁定读回来。现有三个验证脚本都没覆盖它。
纯临时目录、零算力、不调模型、不碰任何项目数据。
"""
import io, os, sys, shutil, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import judge

OK = [0]
BAD = [0]


def chk(cond, name, got=""):
    if cond:
        OK[0] += 1
        print("  OK   " + name)
    else:
        BAD[0] += 1
        print("  FAIL " + name + "  " + str(got))


CH = {"title": "探针章", "paragraphs": [{"line": 1, "text": "他推开门。"}], "line": 1}
GRADE = "advanced"
PATCHES = []
VERDICT = {"music": {"1": {"keep": False, "stop": "stop"}},
           "transitions": {}, "sfx": {}}


def key_of(pdir, mood):
    """写侧口径：与 judge_chapter（judge.py:716）完全一致。"""
    tone = judge.load_tone_card(pdir)
    return "%s#%s" % (CH["title"],
                      judge.fingerprint(CH, tone, PATCHES, GRADE, mood))


def write_like_judge_chapter(pdir, mood):
    cache = judge.load_cache(pdir)
    cache["chapters"][key_of(pdir, mood)] = VERDICT
    judge.save_cache(pdir, cache)


def read_like_render_docx(pdir, no):
    """出稿侧口径：render_docx.py:1271 现在的调用方式。"""
    try:
        mood = judge.get_mood(pdir, no)
    except Exception:
        mood = ""
    return judge.cached_verdict(pdir, CH, None, PATCHES, GRADE, mood=mood)


def main():
    print("== 1. 两处写侧 fp 一致（都带 mood）==")
    d = tempfile.mkdtemp(prefix="fx_mood_")
    judge.set_mood(d, 1, "dark", src="model")
    mood = judge.get_mood(d, 1)
    chk(mood == "dark", "章节基调.json 读到本章 mood", mood)
    k_chapter = key_of(d, mood)
    before = set(judge.load_cache(d)["chapters"])
    judge._save_verdict(d, CH, PATCHES, GRADE, VERDICT, mood)   # 另一处写侧
    written = set(judge.load_cache(d)["chapters"]) - before
    chk(written == {k_chapter},
        "_save_verdict 与 judge_chapter 写侧 fp 相同", written)

    print("== 2. 写→读往返：出稿侧命中 ==")
    write_like_judge_chapter(d, mood)
    got = read_like_render_docx(d, 1)
    chk(got is not None and got.get("music", {}).get(1) == {"keep": False, "stop": "stop"},
        "带 mood 写、带 mood 读 → 命中裁定", got)
    old = judge.cached_verdict(d, CH, None, PATCHES, GRADE)   # 修复前读侧口径
    chk(old is None, "修复前读侧（不带 mood）应落空", old)

    print("== 3. 静默降级：文件缺失 / JSON 损坏 ==")
    d2 = tempfile.mkdtemp(prefix="fx_mood_")
    chk(judge.get_mood(d2, 1) == "", "无 章节基调.json → mood 为空", judge.get_mood(d2, 1))
    write_like_judge_chapter(d2, "")
    chk(read_like_render_docx(d2, 1) is not None, "文件缺失也能写读一致")
    d3 = tempfile.mkdtemp(prefix="fx_mood_")
    io.open(os.path.join(d3, judge.MOOD_FILE), "w", encoding="utf-8").write("{坏 json")
    try:
        chk(judge.get_mood(d3, 1) == "", "JSON 损坏 → 静默降级不抛异常")
    except Exception as e:
        chk(False, "JSON 损坏 → 静默降级不抛异常", e)

    for x in (d, d2, d3):
        shutil.rmtree(x, ignore_errors=True)

    print("\n== 结果 ==\n  %d 通过 / %d 失败" % (OK[0], BAD[0]))
    return 1 if BAD[0] else 0


if __name__ == "__main__":
    sys.exit(main())
