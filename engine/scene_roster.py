# -*- coding: utf-8 -*-
"""场景角色清单（x）与累计角色清单（y）：给规则和模型一张能对比的表。

米糕哥 12-15 的方案（此前一直没落地，这是第一次实现）：

  x = 本场景角色清单：场景内出现过的每一个角色，连同它的特征一起列出
      （真名 / 身份称呼 / 外貌特征 / 是否开口 / 被谁称呼）。
      场景内的判定与模型裁决**只认这张表**——角色不在这张表里，就不可能被选中。
  y = 累计角色清单：走过一遍的场景并入 y；新场景的 x 与 y 比对，
      特征或名字重合的并成同一个人（保留唯一值），不重合的作为新角色追加。

为什么必须落盘成清单而不是「现算现用」：
  · 现有 _scene_people 从「已判出的结果」反推参与者，判不出的块永远进不了表，
    表越判越空（331 个双人场景里 107 个表不足 2 人）——正反馈。
  · 规则层与模型层都需要同一份东西去对比：没有表，规则只能在候选里瞎挑，
    模型也只能在光秃秃的名字里选，选错的成本一样高。
  · 这张表是**临时产物**（每本书每场景一份），落 QA 目录或项目工作台，
    不进版本库；判完即可丢弃，不承担事实真源的角色。

表里的条目（每条一个角色）：
  name     ：显示名（真名优先；没有真名时用场景里最具体的称呼）
  kind     ：real（真名）/ ident（身份称呼：管家、魔女）/ feature（外貌特征：银发少年）
  aliases  ：场景内出现过的其它写法（「德亚少爷」「亚伯」）
  features ：外貌/职务/种族等特征词，用于与 y 比对合并
  speaks   ：场景内是否真的开口（True/False/None=未定）
  lines    ：场景内被明确指向的行号列表
"""
import json
import os
import re

SPEECH_KINDS = ("dialogue", "mixed", "speech_cont", "inner")
# 场景内出现「X少爷 / X大人」这类称呼，说明 X 在场
VOCATIVE = ("少爷", "大人", "小姐", "先生", "阁下", "殿下", "陛下", "老师",
            "师傅", "主人", "阁下", "阁下")
# 外貌/身份特征词：与 y 比对时用来判「是不是同一个人」
FEATURE_RX = re.compile(
    r"(银发|金发|白发|红发|黑发|长发|短发|秃头|独眼|瞎眼|瘸|瘦|胖|高大|矮小|"
    r"少女|少年|老者|老人|男人|女人|男孩|女孩|孩童|孩童|侍女|仆从|"
    r"精灵|半精灵|兽人|龙人|魔族|人族|天使|恶魔|骑士|法师|牧师|祭司|"
    r"卫兵|侍卫|佣兵|商贩|商人|狱卒|囚犯|奴隶|管家|侍女|女仆|执事)")


def _line(p):
    try:
        return int((p or {}).get("line") or 0)
    except (TypeError, ValueError):
        return 0


def build_x(paras, blocks, lo, hi, names, carry=None):
    """本场景角色清单。返回 [{name, kind, aliases, features, speaks, lines}]。"""
    import role_assign as RA
    import role_rules as RR

    ent = {}

    def get(n, kind="real"):
        if not n:
            return None
        if n not in ent:
            ent[n] = {"name": n, "kind": kind, "aliases": [], "features": [],
                      "speaks": None, "lines": []}
        return ent[n]

    for n in (carry or ()):
        get(n)
    for i, p in enumerate(paras or []):
        if not (lo <= _line(p) <= hi):
            continue
        b = (blocks or {}).get(i) or {}
        who = str(b.get("pred") or "").strip()
        if who and who != RA.UNK and not RA._LOBBY_RX.match(who):
            e = get(who)
            if e:
                e["speaks"] = True
                e["lines"].append(_line(p))
        t = p.get("clean") or p.get("text") or ""
        lead = RA._lead_text(p)
        kind = p.get("kind") or ""
        if kind in SPEECH_KINDS:
            for pos, nm in RR.names_in(lead, names):
                if RR.has_attr(lead[pos:]):
                    e = get(nm)
                    if e:
                        e["speaks"] = True
                        e["lines"].append(_line(p))
            nm = RR.self_intro(p.get("speech_text") or "")
            if nm:
                e = get(nm)
                if e:
                    e["speaks"] = True
            # 台词里的称呼：「德亚少爷」→ 德亚在场（说话的是别人）
            for pos, nm in RR.names_in(t, names):
                tail = t[pos + len(nm):pos + len(nm) + 3]
                if any(tail.startswith(v) for v in VOCATIVE):
                    e = get(nm)
                    if e and nm + tail[:2] not in e["aliases"]:
                        e["aliases"].append(nm + tail[:2])
        else:
            for pos, nm in RR.names_in(t, names):
                e = get(nm)
                if not e:
                    continue
                tail = t[pos + len(nm):pos + len(nm) + 3]
                if any(tail.startswith(v) for v in VOCATIVE):
                    e["aliases"].append(nm + tail[:2])
                head = t[max(0, pos - 6):pos]
                for m in FEATURE_RX.finditer(head):
                    if m.group(0) not in e["features"]:
                        e["features"].append(m.group(0))
            for cl in RR.clauses(t):
                s = RR.subject_of(cl, names)
                if s:
                    e = get(s)
                    if e:
                        for m in FEATURE_RX.finditer(cl):
                            if m.group(0) not in e["features"]:
                                e["features"].append(m.group(0))
    return [ent[k] for k in ent]


def merge_y(y, x):
    """新场景的 x 并入累计表 y；名字/别名/特征重合视为同一人。

    合并规则（按可信度从高到低）：
      ① 名字完全相同 → 同一人；
      ② 一方是另一方的子串（亚伯 / 亚伯.杜瓦尔）→ 同一人，保留长名；
      ③ 别名相同（都被人叫「德亚少爷」）→ 同一人；
      ④ 特征至少一个相同且只有一方有真名 → 把无名的并进有真名的；
      ⑤ 都不重合 → 作为新角色追加。
    合并方向永远是「有着落的那边」，绝不把有真名的并进无名的那边。
    """
    out = {e["name"]: dict(e) for e in y}

    def feats(e):
        return set(e.get("features") or [])

    for e in x:
        nm = e.get("name")
        if not nm:
            continue
        hit = None
        # ①②④：在 y 里找它或它的长辈
        for k, old in out.items():
            if k == nm or k.startswith(nm) or nm.startswith(k):
                hit = k
                break
            if k + "." in nm or nm + "." in k:
                hit = k
                break
        if hit is None:
            # ③ 别名
            for k, old in out.items():
                if set(old.get("aliases") or []) & set(e.get("aliases") or []):
                    hit = k
                    break
        if hit is None:
            # ④ 特征重合 + 一方没有真名
            f = feats(e)
            for k, old in out.items():
                if f and (f & feats(old)) and not (e.get("kind") == "real"
                                                   and old.get("kind") == "real"):
                    hit = k
                    break
        if hit is None:
            out[nm] = dict(e)
            continue
        old = out[hit]
        # 真名优先：hit 不是真名而本次是真名，改名到本次
        if e.get("kind") == "real" and old.get("kind") != "real":
            out.pop(hit)
            e2 = dict(e)
            e2["aliases"] = list({hit, *e.get("aliases", []),
                                  *old.get("aliases", [])})
            e2["lines"] = list(old.get("lines") or []) + list(e.get("lines") or [])
            e2["speaks"] = e2.get("speaks") or old.get("speaks")
            out[nm] = e2
            continue
        old["aliases"] = list({*(old.get("aliases") or []),
                               *(e.get("aliases") or [])})
        old["features"] = list({*(old.get("features") or []),
                                *(e.get("features") or [])})
        old["lines"] = list(old.get("lines") or []) + list(e.get("lines") or [])
        if e.get("speaks"):
            old["speaks"] = True
    return [out[k] for k in out]


def dump(pdir, name, x=None, y=None):
    """落盘：项目工作台里的临时清单（不进版本库，判完即可删）。"""
    if not pdir:
        return ""
    try:
        os.makedirs(pdir, exist_ok=True)
    except OSError:
        return ""
    p = os.path.join(pdir, name)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump({"x": x or [], "y": y or []}, fh, ensure_ascii=False, indent=1)
    return p
