#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""角色色表：把「这个名字是什么颜色」存下来，改名、重出都不掉色。

颜色本来是按名字算的（role_render.make_color），算出来的好处是同一个名字
永远是同一个颜色、不用存。但用户在页面里把「亚伯」改成「亚伯.杜瓦尔」之后，
名字变了颜色就跟着变，全书这个人从头换一种底色，看着像换了一个人。

所以第一次算出来就写进项目的「角色色表.json」，以后一律认这份：

    {"version": 2, "colors": {"德亚": {"fg": "951818", "bg": "F8EAEA"}}}

version 2：配色从「按名字取连续色相」换成「36 色相 × 4 明度档的槽位」，
详见 role_render._slots()。老表照样能读（只认 fg/bg 两个值）。

页面改名时把旧名的颜色挪给新名（页面自己搬，避免引擎为了一个色值被叫起来）。
判定重跑出现的新名字，引擎这边补算并写回。
"""
import io
import json
import os

VERSION = 2
COLOR_FILE = "角色色表.json"
GENDER_FILE = "角色性别.json"


def path(pdir):
    return os.path.join(pdir or "", COLOR_FILE)


def load(pdir):
    p = path(pdir)
    if not os.path.exists(p):
        return {}
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return {}
    colors = (d or {}).get("colors")
    if not isinstance(colors, dict):
        return {}
    out = {}
    for k, v in colors.items():
        k = str(k or "").strip()
        if not k or not isinstance(v, dict):
            continue
        fg, bg = str(v.get("fg") or "").strip(), str(v.get("bg") or "").strip()
        if len(fg) == 6 and len(bg) == 6:
            out[k] = {"fg": fg.upper(), "bg": bg.upper()}
    return out


def save(pdir, colors):
    p = path(pdir)
    body = {"version": VERSION,
            "colors": {k: {"fg": v["fg"], "bg": v["bg"]}
                       for k, v in (colors or {}).items()
                       if isinstance(v, dict) and v.get("fg") and v.get("bg")}}
    tmp = "%s.%d.tmp" % (p, os.getpid())
    try:
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(body, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True
    except OSError:
        try:
            with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                json.dump(body, f, ensure_ascii=False, indent=1)
            return True
        except OSError:
            return False


def ensure(pdir, colors):
    """把新算出来的配色并进色表（只增不改），返回合并后的全表。"""
    saved = load(pdir)
    fresh = False
    for name, (fg, bg) in (colors or {}).items():
        if name in saved:
            continue
        saved[name] = {"fg": fg, "bg": bg}
        fresh = True
    if fresh:
        save(pdir, saved)
    return saved


def _gpath(pdir):
    return os.path.join(pdir or "", GENDER_FILE)


def load_genders(pdir):
    """{角色: 男/女}。用户改过的、原稿前缀里读出来的，都记在这一份。"""
    p = _gpath(pdir)
    if not os.path.exists(p):
        return {}
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return {}
    g = (d or {}).get("genders")
    if not isinstance(g, dict):
        return {}
    out = {}
    for k, v in g.items():
        k, v = str(k or "").strip(), str(v or "").strip()
        if k and v in ("男", "女"):
            out[k] = v
    return out


def save_genders(pdir, genders):
    p = _gpath(pdir)
    body = {"version": VERSION,
            "genders": {k: v for k, v in (genders or {}).items() if v in ("男", "女")}}
    tmp = "%s.%d.tmp" % (p, os.getpid())
    try:
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(body, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True
    except OSError:
        try:
            with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                json.dump(body, f, ensure_ascii=False, indent=1)
            return True
        except OSError:
            return False


def merge_genders(pdir, found):
    """把扫描到的性别并进台账：已有的人工设定不覆盖，只补空缺。"""
    saved = load_genders(pdir)
    fresh = 0
    for k, v in (found or {}).items():
        if k not in saved and v in ("男", "女"):
            saved[k] = v
            fresh += 1
    if fresh:
        save_genders(pdir, saved)
    return saved


def selftest():
    import tempfile
    d = tempfile.mkdtemp()
    assert load(d) == {}
    assert save(d, {"甲": {"fg": "112233", "bg": "AABBCC"}})
    got = load(d)
    assert got["甲"] == {"fg": "112233", "bg": "AABBCC"}, got
    # 已有颜色不被覆盖，新角色补进来
    merged = ensure(d, {"甲": ("FFFFFF", "000000"), "乙": ("445566", "DDEEFF")})
    assert merged["甲"]["fg"] == "112233", merged
    assert merged["乙"] == {"fg": "445566", "bg": "DDEEFF"}, merged
    assert load(d)["乙"]["bg"] == "DDEEFF"
    # 坏文件不炸，当作没有
    io.open(path(d), "w", encoding="utf-8").write("{坏的")
    assert load(d) == {}
    # 性别台账：已有的人工设定优先，扫描结果只补空缺
    assert load_genders(d) == {}
    save_genders(d, {"甲": "女", "乙": "不男不女", "丙": "男"})
    assert load_genders(d) == {"甲": "女", "丙": "男"}, load_genders(d)
    merged_g = merge_genders(d, {"甲": "男", "丙": "女", "丁": "男"})
    assert merged_g == {"甲": "女", "丙": "男", "丁": "男"}, merged_g
    for f in os.listdir(d):
        os.remove(os.path.join(d, f))
    os.rmdir(d)
    print("role_ledger selftest: 通过")


if __name__ == "__main__":
    selftest()
