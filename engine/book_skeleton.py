#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""骨架：把「原文 + 角色判定结果」整理成一行一行的紧凑结构，给判断层复用。

为什么要有这一层（用户 2026-12-10「规则打通、提高信息复用率」）：
  判断层（配乐/音效）过去只拿到原文切片——它不知道「这句是谁说的」，
  于是同一句对白在角色判定里已经推过一次归属，配乐判断又要重看一遍原文，
  等于把同一份信息推了两遍、发了两遍。骨架让两个判断共用同一份结论：
  `谁 / 说了什么 / 边上做了什么 / 有什么声`。

不重算任何东西：归属来自角色判定（或用户手改），音效来自调用方给的 events。
本模块只做「裁剪 + 拼装」，纯标准库、零算力。
"""

SAY_MAX = 36      # 单句台词截断长度
ACT_MAX = 28      # 单句叙述截断长度


def _cut(s, n):
    s = (s or "").strip()
    if len(s) <= n:
        return s
    return s[:n]


def _who_of(ch_blocks, line):
    """从角色判定结果里取这一行的归属人。没判出来返回空串。"""
    b = (ch_blocks or {}).get(str(line)) or (ch_blocks or {}).get(line) or {}
    who = (b.get("pred") or "").strip()
    if who in ("", "未定"):
        return ""
    return who


def for_chapter(data, result, title, table=None, events=None):
    """把一章整理成骨架：list[dict]，每项一行。

    data: parse_script_docx.load_script 的结果
    result: role_assign.assign 的结果（含 chapters.{title}.blocks）
    title: 章名
    table: role_alias.Table，可选，用来把旧写法归一到正式名
    events: 规则层音效 {行号: {"sounds": [...]}}，可选

    返回项：{"line", "who", "say", "act", "sounds"}
      who    —— 归属人（空串表示不是人声，或未判出）
      say    —— 这一行的台词（截断 SAY_MAX）
      act    —— 这一行的叙述动作（截断 ACT_MAX）
      sounds —— 规则层检出的音效（没有就是空列表）
    """
    ch = None
    for c in (data.get("chapters") or []):
        if c.get("title") == title:
            ch = c
            break
    if ch is None:
        return []
    blocks = ((result or {}).get("chapters") or {}).get(title, {}).get("blocks") or {}
    ev = events or {}
    out = []
    for p in (ch.get("paragraphs") or []):
        ln = p.get("line")
        if not ln:
            continue
        say = _cut(p.get("speech_text") or "", SAY_MAX)
        act = _cut(p.get("action_text") or "", ACT_MAX)
        snd = list((ev.get(ln) or {}).get("sounds") or [])
        if not say and not act and not snd:
            continue                     # 空行/纯系统面板，判断层用不上
        who = _who_of(blocks, ln)
        if who and table is not None:
            try:
                who = table.canon(who) or who
            except Exception:
                pass
        out.append({"line": ln, "who": who, "say": say, "act": act, "sounds": snd})
    return out


def build(data, result, table=None, events=None, max_lines=0):
    """全书骨架：{章名: [骨架行]}。max_lines 只留前 N 章，0 表示全部。"""
    out = {}
    chapters = data.get("chapters") or []
    for i, ch in enumerate(chapters):
        if max_lines and i >= max_lines:
            break
        title = ch.get("title")
        if not title:
            continue
        rows = for_chapter(data, result, title, table=table, events=events)
        if rows:
            out[title] = rows
    return out


def _case():
    return {"source": "selftest", "chapters": [
        {"title": "第一章", "line": 1, "cast": [{"name": "德亚", "gender": "男"}],
         "paragraphs": [
             {"line": 1, "kind": "narration", "clean": "清晨的阳光照进来。",
              "text": "清晨的阳光照进来。", "speakers": [], "speech_text": "",
              "action_text": "清晨的阳光照进来。"},
             {"line": 3, "kind": "dialogue",
              "clean": "“有趣的灵魂不会被注意到。”", "text": "“有趣的灵魂不会被注意到。”",
              "speakers": [], "speech_text": "“有趣的灵魂不会被注意到。”",
              "action_text": ""},
             {"line": 4, "kind": "narration", "clean": "他皱了皱眉，推开门。",
              "text": "他皱了皱眉，推开门。", "speakers": [], "speech_text": "",
              "action_text": "他皱了皱眉，推开门。"},
         ]},
    ]}


def _result():
    return {"chapters": {"第一章": {"blocks": {
        "3": {"line": 3, "pred": "德亚", "source": "规则"},
        "4": {"line": 4, "pred": "德亚", "source": "规则"},
    }}}}


def selftest():
    d = _case()
    r = _result()
    sk = for_chapter(d, r, "第一章")
    assert sk, "骨架不能为空"
    first = [x for x in sk if x["line"] == 3][0]
    assert first["who"] == "德亚", first
    assert len(first["say"]) <= SAY_MAX, first
    assert "皱眉" in [x for x in sk if x["line"] == 4][0]["act"], sk
    # 音效用的是调用方给的 events，不在骨架里重算一遍
    sk = for_chapter(d, r, "第一章", events={4: {"sounds": ["木门开合"]}})
    door = [x for x in sk if x["line"] == 4][0]
    assert door["sounds"] == ["木门开合"], door
    # 未判出归属的行 who 为空串：判断层据此知道「这行没有可用的人声信息」
    r2 = {"chapters": {"第一章": {"blocks": {}}}}
    sk2 = for_chapter(d, r2, "第一章")
    assert all(x["who"] == "" for x in sk2), sk2
    # 全书 build：章名做键，空章不出现
    d2 = {"source": "selftest", "chapters": [
        {"title": "甲章", "line": 1, "cast": [], "paragraphs": _case()["chapters"][0]["paragraphs"]},
        {"title": "空章", "line": 9, "cast": [], "paragraphs": []}]}
    bd = build(d2, {"chapters": {"甲章": {"blocks": {}}}})
    assert list(bd) == ["甲章"], bd
    print("book_skeleton selftest: 通过")


if __name__ == "__main__":
    selftest()
