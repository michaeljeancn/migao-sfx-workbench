# -*- coding: utf-8 -*-
"""音乐止消费端探针：两条出稿路径对 stop=续 的处理必须一致。

只测「判断层裁定 → 成品行」这一段，其余依赖用最小桩替掉：
场景/音效/氛围都不参与，避免把探针绑死在某一本书的数据上。
"""
import io, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sfx_events, scene_bed, precision, tone_layer, render_docx

PARAS = [{"line": 1, "text": "他推开门。"}, {"line": 2, "text": "屋里没有人。"}]
CHAPTER = {"paragraphs": PARAS, "line": 1, "cast": [], "title": "探针"}
BGMS = [{"start": 1, "end": 2, "ref": "", "bgm_type": "氛围",
         "bgm_genre": "空旷", "role_word": "空旷", "role": "氛围"}]

# 桩：只让音乐段走完，别把真实规则层拖进来
sfx_events.detect_scenes = lambda *a, **k: []
sfx_events.detect_events = lambda *a, **k: {}
sfx_events.detect_scenes_orig = None
scene_bed.beds = lambda *a, **k: {}
precision.sfx_stops = lambda *a, **k: {}
tone_layer.segment_text = lambda *a, **k: ""
tone_layer.sfx_families = lambda *a, **k: {}
tone_layer.music_line_ctx = lambda *a, **k: None

OK = [0]
BAD = [0]


def chk(cond, name, got=""):
    if cond:
        OK[0] += 1
        print("  OK   " + name)
    else:
        BAD[0] += 1
        print("  FAIL " + name + "  " + str(got))


def music_end_lines(verdict):
    b, f, st = render_docx.build_plan(CHAPTER, BGMS, {}, judge_verdict=verdict)
    return [t for ln in sorted(f) for kind, t in f[ln] if kind == "music"]


print("== 降级路径 render_docx.build_plan ==")
# 键是字符串（裁定从 JSON 读回来就是这样）
v_keep = {"music": {"1": {"keep": True, "stop": "keep"}}}
v_stop = {"music": {"1": {"keep": True, "stop": "stop"}}}
v_none = {"music": {"1": {"keep": True, "stop": ""}}}
chk(music_end_lines(v_keep) == [], "判「续」不写音乐止", music_end_lines(v_keep))
chk(music_end_lines(v_stop) == ["（音乐止）"], "判「停」写纯音乐止", music_end_lines(v_stop))
chk(music_end_lines(v_none) == ["（音乐止）"], "没问过时照原样写", music_end_lines(v_none))
chk(music_end_lines(None) == ["（音乐止）"], "没有裁定时照原样写", music_end_lines(None))
# 键是整数（内存里现算的裁定）
v_int = {"music": {1: {"keep": True, "stop": "keep"}}}
chk(music_end_lines(v_int) == [], "整数行号键的「续」也生效", music_end_lines(v_int))

print("== 正式路径不再从不存在的裁定字段取停止理由 ==")
# 只查「从裁定字典里读 stop_reason 字段」这类引用：.get("stop_reason") /
# bgm["stop_reason"]。scene_bed.stop_reason(...) 是模块里真实存在的函数，
# 注释里「没有 stop_reason 字段」是正确说明，两者都不该被误伤。
FIELD_REF = re.compile(r"""get\(\s*['"]stop_reason['"]|\[\s*['"]stop_reason['"]\s*\]""")
chk(FIELD_REF.search('_v.get("stop_reason")') is not None,
    "探针能抓到真实字段引用")
chk(FIELD_REF.search('scene_bed.stop_reason(text)') is None,
    "探针不误伤 scene_bed.stop_reason 调用")
for name, mod in (("precision.py", "precision.py"), ("render_docx.py", "render_docx.py")):
    src = io.open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), name),
                  encoding="utf-8").read()
    chk(not FIELD_REF.search(src), name + " 无 stop_reason 裁定字段引用")

print("\n== 结果 ==\n  %d 通过 / %d 失败" % (OK[0], BAD[0]))
sys.exit(1 if BAD[0] else 0)
