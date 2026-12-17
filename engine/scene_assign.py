# -*- coding: utf-8 -*-
"""场景优先的对白归属：以场景为坐标系，规则为骨干，模型补血肉。

为什么要另起一个模块（12-15 实测，不是推测）：
  · 现有 `_scene_people` 的参与者表是从「已经判出来的结果」里捞的（①已判定
    说话人 ②引导语带说话动词 ③自称）。判不出的块永远进不了表，表越判越空，
    空表又判不出——正反馈。全书 331 个双人以上场景里，旧表只有 224 个凑得够
    两个人（67.7%），覆盖真值开口人 52.9%。
  · 同一批场景换成六条来源、只进不退的固定表，够两人的 315 个（95.2%），
    覆盖 69.3%，平均候选 2.2 → 4.2。
  · 旧链路里 `NEAR_FILL=3`（隔三句对白就不算同一个人）、`_turns` 的 `GAP=2`、
    `_scene_break`（中间提到别人名字就判换场）都是**句子口径**，完全不认识
    `_scene_spans` 算出的场景边界。同一个场景内的对白链因此被反复砍断。

本模块只做四件事，全部以场景为单位：
  ① 场景内参与者表：六条来源，场景内只进不退，整场固定；
  ② 场景内对白链：判定 `_scene_of` 相同即同一条链，不设对白句数上限；
  ③ 强档规则定锚（引导语主语 + 说话动词 / 紧邻叙述主语）→ 双人场景交替补位；
     ≥3 人时只在锚之间就近补，不强行交替（第三人会说话，交替必然并错）；
  ④ 仍判不出的块标 `needs_model`，交给模型（候选就是本场景参与者表），
     模型也判不出才落龙套。

调用方（role_assign.assign）用环境变量 `MIGAO_SCENE_FIRST=1` 打开，默认关，
便于 A/B 对照后再切换。本模块不 import role_assign（避免循环导入），
所有依赖在函数内延迟导入。
"""

import os
import re


LOBBY_RX = re.compile(r"^第\d+章龙套(?:（([男女])）)?(\d*)$")
SPEECH_KINDS = ("dialogue", "mixed", "speech_cont", "inner")
# 身份/种族/职务词：与人名连写时是同位语（「半精灵卡米尔」），要在场
APPOS_TAIL = ("人", "灵", "女", "男", "子", "士", "官", "爵", "王", "者",
              "使", "徒", "手", "兵", "卫", "师")
# 被称呼者：「X少爷」「X大人」——他在场，但说话的是另一个人
VOCATIVE_TAIL = ("少爷", "大人", "小姐", "先生", "阁下", "殿下", "陛下",
                 "老师", "师傅", "主人")


def _line(p):
    try:
        return int((p or {}).get("line") or 0)
    except (TypeError, ValueError):
        return 0


def participants(paras, blocks, lo, hi, names, carry=None):
    """本场景角色清单（x）：直接走 scene_roster.build_x，返回人名列表。

    `names` 必须是**全书名册**，不是本章 cast（12-15 实测）：第1章判定时
    本章 cast 只有「德亚」，卡米尔不在册，`names_in` 连「卡米尔回过神来」
    都抓不到，场景表只剩 1 人 → 判不出 → 龙套。用全书名册时该场景有 2 人。
    全书 360 个场景里，本章 cast 建表够 2 人的只有 1 个，全书名册 347 个。
    """
    import scene_roster as SR
    x = SR.build_x(paras, blocks, lo, hi, names, carry=carry)
    return [e["name"] for e in x if e.get("name")]


def chains(paras, spans):
    """把对白切成「场景内的对白链」：同一个场景序号就是同一条链。

    与 `_turns` 的区别：`_turns` 只要中间夹了 GAP=2 段叙述就另起一个回合，
    叙述多写两句，同一场对话就被劈开。场景链只认场景边界。
    """
    out, cur, sk_cur = [], [], None
    for i, p in enumerate(paras or []):
        if (p.get("kind") or "") not in SPEECH_KINDS:
            continue
        sk = _scene_index(spans, _line(p))
        if cur and sk != sk_cur:
            out.append((sk_cur, cur))
            cur = []
        cur.append(i)
        sk_cur = sk
    if cur:
        out.append((sk_cur, cur))
    return out


def _scene_index(spans, ln):
    for lo, hi, k in spans or ():
        if lo <= ln <= hi:
            return k
    return -1


def _lead_subject(paras, i, names):
    """这段对白的引导语主语（带说话动词才认）。"""
    import role_rules as RR
    p = (paras or [{}])[i] if 0 <= i < len(paras or []) else {}
    lead = _lead_all(p)
    if not lead:
        return None
    for cl in RR.clauses(lead):
        s = RR.subject_strict(cl, names)
        if s and RR.has_attr(cl):
            return s
    return None


def _lead_all(p):
    """整段引号前的全部文字（action_text 可能只截了一段，这里给全）。"""
    s = (p or {}).get("action_text") or ""
    if s:
        return s
    return re.split(r"[“「\"]", (p or {}).get("clean")
                    or (p or {}).get("text") or "", maxsplit=1)[0]


def _narr_subject(paras, i, names, step, limit=1):
    """紧邻叙述主语。

    12-15 实测：只看**紧邻一段**（limit=1）时正确答案 63.0%；放宽到两段
    就会把「隔了一句的叙述」也算进来，准确率掉到 46.2%。场景内不代表
    任意距离都算邻近，叙述段与对白段之间仍然要挨着。
    """
    import role_rules as RR
    j, k = i + step, 0
    while 0 <= j < len(paras or []) and k < limit:
        p = paras[j]
        if (p.get("kind") or "") in SPEECH_KINDS:
            return None
        s = None
        for cl in RR.clauses(p.get("clean") or p.get("text") or ""):
            s = RR.subject_strict(cl, names) or s
        if s:
            return s
        j += step
        k += 1
    return None



def assign_in_scene(paras, blocks, chain, people, names):
    """一条场景对白链的裁决。返回 {段落下标: (名字, 来源)}。

    顺序（先排先后次序，不做 100% 断言）：
      ① 引导语主语 + 说话动词   —— 强档，直接定锚
      ② 紧邻叙述主语（后、前）  —— 中档；只认本场景参与者
      ③ 场景内恰好两人        —— 锚之间交替补，整条链一次补完，不设句数上限
      ④ 其余                 —— 不猜，留给模型
    """
    got = {}
    anchors = []
    for i in chain:
        s = _lead_subject(paras, i, names)
        if s and s in people:
            got[i] = (s, "引导")
            anchors.append(i)
    for i in chain:
        if i in got:
            continue
        for step in (1, -1):
            s = _narr_subject(paras, i, names, step)
            if s and s in people:
                got[i] = (s, "叙述" if step > 0 else "前叙")
                anchors.append(i)
                break
    if len(people) == 2 and chain:
        a, b = people
        if not anchors:
            return _alternate(chain, blocks, a, b)
        pos = {i: k for k, i in enumerate(chain)}
        anchors.sort()
        k0 = pos[anchors[0]]
        who = got[anchors[0]][0]
        for k in range(k0 + 1, len(chain)):
            who = b if who == a else a
            i = chain[k]
            if i in blocks and got.get(i, (None,))[0] is None:
                got[i] = (who, "交替")
        who = got[anchors[0]][0]
        for k in range(k0 - 1, -1, -1):
            who = b if who == a else a
            i = chain[k]
            if i in blocks and got.get(i, (None,))[0] is None:
                got[i] = (who, "交替")
        for i in [x for x in got if got[x][0] is None]:
            got.pop(i, None)
    return got


def _alternate(chain, blocks, a, b):
    """一个锚都没有的双人链：A 起，交替到底。"""
    out = {}
    who = a
    for i in chain:
        if i in blocks:
            out[i] = (who, "交替")
        who = b if who == a else a
    return out


def fill_scene_first(paras, blocks, stats, names, book=None, carry=None,
                     dump_path=None, spans=None):
    """场景优先补位：按场景链裁决未定块，填不动就标 needs_model。

    `names` 是本章 cast（判定层要用的显示名）；`book` 是**全书名册**——
    建 x 清单必须用它，否则场景里的人来说不进表（见 participants 注释）。

    必须在 `_fill_unowned` 之前调用：那一档是句子口径的近邻补位，先跑就会
    把同一个场景里的对白链按「隔三句」砍断，再没机会用整场信息补。
    `spans` 由调用方（role_assign.assign）每章算一次传入，避免重复切场景。
    """
    import role_assign as RA
    import scene_roster as SR

    if spans is None:
        spans = RA._scene_spans(paras)
    if not spans:
        return 0
    roster_names = list(book or names or [])
    chains_all = chains(paras, spans)
    done, model_mark = 0, 0
    carry_names = list(carry or [])
    cache, xs = {}, {}
    y = [{"name": n, "kind": "real", "aliases": [], "features": [],
          "speaks": None, "lines": []} for n in carry_names]
    for sk, chain in chains_all:
        if sk not in cache:
            lo, hi = next(((a, b) for a, b, k in spans if k == sk), (0, 0))
            x = SR.build_x(paras, blocks, lo, hi, roster_names,
                           carry=carry_names)
            xs[sk] = x
            cache[sk] = [e["name"] for e in x if e.get("name")]
            if cache[sk]:
                # 场景内的人带进下一场（跨场延续），但只在现场有依据时才带
                carry_names = list(cache[sk])
            y = SR.merge_y(y, x)
        people = cache[sk]
        # A/B 结论（2026-12-17）：单人场景强行判给唯一在场者没有收益
        # （前 50 章 602 持平、全书致命 +13，且会把「魔女」这类未入册的人
        # 误判给在场者），因此仍整场跳过，交给后面的旧链路兜底。
        if len(people) < 2:
            continue
        todo = [i for i in chain
                if i in blocks
                and (blocks[i].get("pred") in (None, "", RA.UNK))
                and (blocks[i].get("suggest") in (None, "", RA.UNK))]
        if not todo:
            continue
        got = assign_in_scene(paras, blocks, chain, people, roster_names)
        for i in todo:
            v = got.get(i)
            if not v or not v[0]:
                blocks[i]["needs_model"] = True
                model_mark += 1
                continue
            blocks[i]["pred"] = v[0]
            blocks[i]["source"] = v[1]
            blocks[i]["why"] = ((blocks[i].get("why") or "") + "·" + v[1]).strip("·")
            stats["scene_" + v[1]] = stats.get("scene_" + v[1], 0) + 1
            done += 1
    stats["scene_needs_model"] = stats.get("scene_needs_model", 0) + model_mark
    if dump_path:
        SR.dump(dump_path, os.path.basename(dump_path), x=list(xs.values()),
                y=y)
    return done


def scene_first_on():
    """场景优先默认开；只有显式 MIGAO_SCENE_FIRST=0 才关（仅作 A/B 对照）。"""
    return os.environ.get("MIGAO_SCENE_FIRST") != "0"


def selftest():
    import role_assign as RA
    ok = fail = 0

    def chk(cond, name):
        nonlocal ok, fail
        if cond:
            ok += 1
        else:
            fail += 1
            print("FAIL:", name)

    # ① 单人场景：只有德亚在册时不强行判给德亚（A/B 无收益且会误吞未入册
    # 说话人），保持未定交给后面兜底；拟声块同样不碰。
    ps1 = [
        {"line": 1, "kind": "narration", "clean": "德亚站在门口。",
         "text": "德亚站在门口。"},
        {"line": 2, "kind": "dialogue", "clean": "“你好。”",
         "text": "“你好。”", "action_text": "德亚说："},
    ]
    bk1 = {1: {"line": 2, "kind": "dialogue", "pred": RA.UNK,
               "suggest": RA.UNK}}
    st1 = {}
    fill_scene_first(ps1, bk1, st1, ["德亚"], book=["德亚"],
                     spans=[(1, 2, 0)])
    chk(bk1[1]["pred"] == RA.UNK, "单人场景不强行判给在场者")

    # ② 传入 spans 时不得再重算 _scene_spans
    bak = RA._scene_spans
    RA._scene_spans = lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("不应重算 _scene_spans"))
    try:
        ps2 = list(ps1)
        bk2 = {1: {"line": 2, "kind": "dialogue", "pred": RA.UNK,
                   "suggest": RA.UNK}}
        fill_scene_first(ps2, bk2, {}, ["德亚"], book=["德亚"],
                         spans=[(1, 2, 0)])
        reused = True
    except AssertionError:
        reused = False
    finally:
        RA._scene_spans = bak
    chk(reused, "传入 spans 不重算场景切分")

    # ③ 默认开、显式 0 才关
    old = os.environ.pop("MIGAO_SCENE_FIRST", None)
    try:
        chk(scene_first_on() is True, "默认开")
        os.environ["MIGAO_SCENE_FIRST"] = "0"
        chk(scene_first_on() is False, "0 关闭")
        os.environ["MIGAO_SCENE_FIRST"] = "1"
        chk(scene_first_on() is True, "1 开启")
    finally:
        if old is None:
            os.environ.pop("MIGAO_SCENE_FIRST", None)
        else:
            os.environ["MIGAO_SCENE_FIRST"] = old

    print("scene_assign selftest: %d/%d" % (ok, ok + fail))
    return ok, ok + fail


if __name__ == "__main__":
    import sys
    _ok, _n = selftest()
    sys.exit(0 if _ok == _n else 1)
