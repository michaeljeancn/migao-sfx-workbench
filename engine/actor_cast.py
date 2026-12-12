#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""声音演员分配：把「角色 → 谁配」的关系单独存盘，出稿时并进角色表与录制清单。

背景（用户 2026-11-30 定）：
  · 划角色、改对白的时候，演员通常还没定，角色表的 CV 一列只能空着；
  · 拿到分配结果往往在全书判完之后，所以要能「后补」，补完不重判、不改画本；
  · 一人可配多角；龙套不逐个点，按性别批量挂到两个通用音色上；
  · 分配只影响 CV 列与录制清单，正文与对白归属一个字不动。

为什么不写进角色判定缓存：判定会重跑（换模型、改规则、补章），演员跟判定
不是一回事。混在一起，重判一次演员就没了，也会让判定缓存频繁失效。

组键（界面上是「龙套（男）→ 谁」一行，存盘只存这一条）：
  @龙套男 / @龙套女 按 cast 的性别展开到每个龙套；
  @龙套            性别没标的那本书的兜底。
"""
import io
import json
import os

VERSION = 1
ACTOR_FILE = "演员分配.json"
GROUPS = ("@龙套男", "@龙套女", "@龙套")
_GROUP_GENDER = {"@龙套男": "男", "@龙套女": "女", "@龙套": ""}


def _path(pdir, name=ACTOR_FILE):
    return os.path.join(pdir or "", name)


def blank():
    return {"version": VERSION, "assign": {}}


def load(pdir):
    p = _path(pdir)
    if not os.path.exists(p):
        return blank()
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return blank()
    if not isinstance(d, dict):
        return blank()
    assign = d.get("assign")
    if not isinstance(assign, dict):
        assign = {}
    out = {"version": VERSION, "assign": {}}
    for k, v in assign.items():
        k = str(k or "").strip()
        v = str(v or "").strip()
        if k and v:
            out["assign"][k] = v
    return out


def save(pdir, data):
    p = _path(pdir)
    body = {"version": VERSION,
            "assign": dict((data or {}).get("assign") or {})}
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


def cast_index(result):
    """{角色名: {level, gender, gender_guess, lines_n, guess_n}}，全书同名合并。

    gender_guess=True 表示这个声部的性别是哈希猜的、不是原文读出来的：
    龙套按性别批量挂演员时，猜错性别就要换人，演员表必须能先看见。

    lines_n / guess_n 是这个声部的台词总数与其中「猜的」句数。gender_guess
    是布尔聚合（桶里只要有一句猜的就真），横跨几十章的声部几乎全被标成猜，
    只剩数量才能让演员判断该不该核（12-12 实测：大灾变 39 个声部 37 个标猜）。
    """
    out = {}
    for ch in ((result or {}).get("chapters") or {}).values():
        for e in ch.get("cast") or []:
            nm = (e.get("name") or "").strip()
            if not nm:
                continue
            if nm not in out:
                out[nm] = {"level": e.get("level") or "",
                           "gender": e.get("gender") or "",
                           "gender_guess": bool(e.get("gender_guess")),
                           "lines_n": 0,
                           "guess_n": 0}
            elif e.get("gender_guess"):
                # 同名条目出现过多次：任一条是猜的就当真，不能因为先看到
                # 一条「读出来的」就把这个声部当成确定性别。
                out[nm]["gender_guess"] = True
            # 这两项是每章各自的数量，全书同名合并要**求和**：取最大值的话，
            # 一个横跨 50 章的声部只会记住最多的那一章（12-12 实测大灾变 39 个
            # 声部汇总出 63 块，而按块统计是 2992 个龙套块）。
            out[nm]["lines_n"] += int(e.get("lines_n") or 0)
            out[nm]["guess_n"] += int(e.get("guess_n") or 0)
    return out


def _gender_of(meta):
    g = (meta or {}).get("gender") or ""
    return "男" if "男" in g else ("女" if "女" in g else "")


def alias_table(pdir):
    """项目里的角色别名表（role_alias.Table）；读不到返回 None。

    演员是按「人」填的，判定是按「称呼」记的：用户填「德亚」，画本里写的是
    「德亚.卡文迪许」，不查这张表就永远对不上（12-04 实测 1188 行没有演员）。
    「不同称呼 / 特征代称要合并到同一个人」本来就是别名表的职责，演员分配
    只是复用它的结果，不再自己造一套匹配规则。
    """
    try:
        import role_alias
        return role_alias.Table(os.path.join(str(pdir or ""), role_alias.CACHE_NAME))
    except Exception:
        return None


def expand(assign, index, aliases=None):
    """{角色或组键: 演员} → {角色: 演员}。

    组键只展开到 cast 里层级是「龙套」的人；具体角色直接写谁就是谁。
    没登记的龙套不硬塞——那是统筹还没想到的人，硬填一个演员反而要人工再挑出来。
    aliases 传 role_alias.Table（或它的 aliases 字典）时，先按别名表归一再匹配，
    简称、全名、特征代称只要合并过，写哪一个都能落到同一个人身上。
    """
    amap = getattr(aliases, "aliases", aliases) or {}

    def _canon(name):
        seen, cur = set(), str(name or "")
        while cur in amap and cur not in seen:
            seen.add(cur)
            rec = amap[cur]
            nxt = (rec.get("to") if isinstance(rec, dict) else rec) or cur
            if nxt == cur:
                break
            cur = str(nxt)
        return cur

    group_of = {}
    if amap:
        for nm in index:
            group_of.setdefault(_canon(nm), []).append(nm)
    direct, groups = {}, {}
    for k, v in (assign or {}).items():
        k, v = str(k or "").strip(), str(v or "").strip()
        if not k or not v:
            continue
        if k in _GROUP_GENDER:
            groups[_GROUP_GENDER[k]] = v
        elif k in index:
            direct[k] = v
        else:
            # 写的是别名／简称：归一到正名，这个人的所有称呼一起挂上演员，
            # 免得换个称呼的台词又变成没演员（12-04 德亚 1188 行）。
            for nm in group_of.get(_canon(k), []):
                direct.setdefault(nm, v)
    if groups:
        for nm, meta in index.items():
            if nm in direct or (meta.get("level") or "") != "龙套":
                continue
            g = _gender_of(meta)
            if g in groups:
                direct[nm] = groups[g]
            elif "" in groups:
                direct[nm] = groups[""]
    return direct


def actors_of(assign):
    """名册里出现过的演员名（去重、按名字排）。"""
    names = sorted({str(v).strip() for v in (assign or {}).values() if str(v).strip()})
    return names


def stats(result, assign):
    idx = cast_index(result)
    got = expand(assign, idx)
    return {"roles": len(idx), "assigned": len(got),
            "actors": len(actors_of(assign or {})),
            "groups": len([k for k in (assign or {}) if k in _GROUP_GENDER])}


def selftest():
    idx = {"德亚": {"level": "主角", "gender": "男"},
           "卡米尔": {"level": "主要配角", "gender": "女"},
           "路人甲": {"level": "龙套", "gender": "男"},
           "路人乙": {"level": "龙套", "gender": "女"},
           "某兵": {"level": "龙套", "gender": ""},
           "旁观者": {"level": "龙套", "gender": "男"}}
    a = {"德亚": "张三", "@龙套男": "李四", "@龙套女": "王五",
         "不存在的人": "赵六", "@龙套": "群杂"}
    got = expand(a, idx)
    assert got["德亚"] == "张三", got
    assert got["路人甲"] == "李四" and got["旁观者"] == "李四", got
    assert got["路人乙"] == "王五", got
    assert got["某兵"] == "群杂", got          # 性别没标 → 兜底组
    assert "卡米尔" not in got, got            # 非龙套不吃组键，也不硬塞
    assert "不存在的人" not in got, got
    assert actors_of(a) == sorted(["张三", "李四", "王五", "赵六", "群杂"])
    st = stats({"chapters": {"第一章": {"cast": [
        {"name": k, "level": v["level"], "gender": v["gender"]} for k, v in idx.items()]}}}, a)
    assert st["roles"] == 6 and st["actors"] == 5 and st["groups"] == 3, st
    # 只有性别没标的那一本：@龙套 单独也能兜住
    assert expand({"@龙套": "群杂"}, idx)["某兵"] == "群杂"

    # gender_guess：同名任一条是哈希猜的就整体标猜，不能被先读到的那条洗白
    gi = cast_index({"chapters": {
        "第一章": {"cast": [{"name": "龙套（男）", "gender": "男", "level": "龙套"}]},
        "第二章": {"cast": [{"name": "龙套（男）", "gender": "男", "level": "龙套",
                             "gender_guess": True}]}}})
    assert gi["龙套（男）"]["gender_guess"] is True, gi
    gi2 = cast_index({"chapters": {
        "第一章": {"cast": [{"name": "德亚", "gender": "男", "level": "主角"}]}}})
    assert gi2["德亚"]["gender_guess"] is False, gi2
    # 数量也要透传：布尔标猜不够用，演员要看见「几句里几句是猜的」。
    # 同名跨章要累加——取最大值会把横跨几十章的声部缩成单章数量。
    gi3 = cast_index({"chapters": {
        "第一章": {"cast": [{"name": "龙套（男）", "gender": "男", "level": "龙套",
                             "lines_n": 2, "guess_n": 1}]},
        "第二章": {"cast": [{"name": "龙套（男）", "gender": "男", "level": "龙套",
                             "gender_guess": True, "lines_n": 3,
                             "guess_n": 2}]}}})
    assert gi3["龙套（男）"]["lines_n"] == 5, gi3
    assert gi3["龙套（男）"]["guess_n"] == 3, gi3
    assert gi3["龙套（男）"]["gender_guess"] is True, gi3
    print("actor_cast selftest: 通过")


if __name__ == "__main__":
    selftest()
