#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""说话人判定：规则给锚点，模型按原文顺序填空，交叉验证后交人工按回合确认。

为什么不全自动（实测口径，见 .build/P1/P2/P3d 报告）：
  规则 v14  32.4% / 99.2%   —— 只写这一层
  模型整段  约 78~80%        —— 只做预选建议，不直接写盘
  交替+主语一致 94~96%       —— 两个独立信号一致时才自动写
  其余                       —— 按「回合」复核（操作量比逐句少 60%）

纯标准库；服务地址由调用方给（桌面版复用本地 8080 的 llama-server）。
"""
import hashlib
import io
import json
import os
import re
import urllib.request

import role_rules

# 2：没有【角色-性别】前缀的纯文本不再整章跳过，改为先从正文发现角色；
#    旧缓存（0 章 / 未发现角色）必须作废重算，否则用户升级后仍然看不到内容。
# 3：对白按回合交替填满（模型离线也填），并按「对白块」统计待改数量。
# 4：跨行对白延续（speech_cont）直接继承上一句说话人，不再参与交替。
# 5：兼容 Qwen3.5 返回 {"dialogue_attribution":[…]} 的格式，并强化只输出编号键。
# 6：受话人守卫——「A对着B道」取 A 不取 B（全书 7% 的错前缀来源）；称谓随动词循环剥。
# 7：角色＝说过话的人（面板不算）；四档按「台词数+出场章数+书内相对排位」重定，
#    改稿路径与发现路径共用 level_by_rank；小传只取叙述、不引台词；系统声部靠【】认。
# 8：四档改用「台词占比 + 2×章数占比」的定位分排序 + 5%/28% 分位（对着人工
#    《角色分配表》205 人真值校准，一致率 98.5%）；模型可以报候选之外的人名
#    （必须真在原文出现），把规则抓不到的龙套收进角色表。
# 9：别名归并改走「指称对应表」（role_alias）——结构归一 + 自称合并，落在项目
#    目录 `角色别名.json`，用户可改；描述性指称（「穿红衣的男人」）不再被丢弃。
# 10：一批 5 块 → 10 块。三人以上的回合靠规则外推是负资产（实测交替信号与模型
#    冲突时只有 20.8% 准），正解是**整段交给模型**：同 300 块对照，10 块一批
#    70.7%、5 块 64.7%，20 块不再涨。调用次数同时减半。
# 11：泛称不单独当角色。身份/职务词与 ≥2 个更具体的称呼共存时（卡文迪许/
#    奥斯丁/洛朗伯爵），「伯爵」「魔女」不是人——名册与判定两处一起挡。
# 12：① 模型调用可接统一后端（云端带 Key/模型名，失败上报而不是静默跳过）；
#    ② 同段有更完整写法时取全形（亚伯 → 亚伯.杜瓦尔）；
#    ③ 群体声部：叙述写「士兵们/众士兵/一群士兵」时，裸称呼改写成「众士兵」
#       ——4B 判这类齐声台词只能给到裸身份词（实测 59 处改写，对 34 误伤 5）。
# 13：名册复核——云端把规则候选名册整体判一次「谁是真角色」（剔除身份词/修饰语、
#     归并同一人），只改 cast，不动 blocks/pred。本地 4B 与无后端仍走规则兜底。
VERSION = "13"
CACHE_NAME = "角色判定.json"

WINDOW = 20          # 候选锚点窗口（块）
BATCH_UNK = 10       # 每批待填块：一个多人回合整段交给模型
MAX_SPAN = 60        # 批内最大跨度
GAP = 2              # 回合允许夹的最多叙述段
ROSTER_TOP = 48      # 全书名册进 prompt 的条数（约 800 token，4B 也扛得住）
UNK = "未定"

SPEECH_KINDS = ("dialogue", "mixed", "inner", "speech_cont", "system")
SYS = ("你是有声书画本的对白归属判定器。按原文顺序阅读，判断每句对白是谁说的。"
       "只从给定的在场角色里选，拿不准写「未定」。只输出 JSON。")


def txt(p):
    return re.sub(r"\s+", " ", p.get("clean") or p.get("text") or "").strip()


def _chat(server, messages, max_tokens=600, temp=0.0, backend=None):
    """OpenAI 兼容 chat。

    backend 给了就走统一后端（local_analyze.LocalServerBackend）：云端模式会带
    Authorization 与设置里的模型名，失败会抛错而不是返回空串。没给 backend 时
    保留原来的本机直连路径——离线实验脚本（.build/_e2e_measure.py）用的就是它。
    """
    if backend is not None:
        sys_txt = messages[0]["content"] if messages and messages[0].get("role") == "system" else ""
        usr_txt = messages[-1]["content"] if messages else ""
        return backend.complete(sys_txt, usr_txt)
    url = server.rstrip("/") + "/chat/completions"
    body = json.dumps({"model": "local", "messages": messages,
                       "max_tokens": max_tokens, "temperature": temp,
                       "chat_template_kwargs": {"enable_thinking": False}},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        d = json.loads(r.read().decode("utf-8"))
    return d["choices"][0]["message"]["content"]


def parse_obj(raw):
    raw = re.sub(r"</?think>", "", raw or "")
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return {}
    try:
        got = json.loads(m.group(0))
    except Exception:
        return {}
    if not isinstance(got, dict):
        return {}
    # Qwen3.5-4B 常自作聪明输出 {"dialogue_attribution":[{"speaker":"甲"},…]}。
    # 按顺序映射回编号；没有编号键时这就是唯一能用的信号。
    for k in ("dialogue_attribution", "dialogues", "result", "items"):
        arr = got.get(k)
        if isinstance(arr, list) and arr:
            seq = {}
            for i, item in enumerate(arr, 1):
                if isinstance(item, dict):
                    who = item.get("speaker") or item.get("who") or item.get("name")
                    if who:
                        seq[str(i)] = who
                elif isinstance(item, str) and item.strip():
                    seq[str(i)] = item.strip()
            if seq:
                return seq
    return got


def _is_block(p):
    return (p.get("kind") in SPEECH_KINDS
            or bool((p.get("speakers") or [None])[0]))


def _candidates(paras, names, lab, grp, freq):
    """v3 候选：规则锚点 + 窗口内叙述提及 + 本章高频 top3（实测召回 94.7%）。"""
    out = []
    for j in range(max(0, grp[0] - WINDOW), min(len(paras), grp[-1] + WINDOW + 1)):
        if j in lab and lab[j][0] not in (UNK, "系统") and lab[j][0] not in out:
            out.append(lab[j][0])
        if j not in lab:
            t = txt(paras[j])
            for nm in role_rules.names_in(t, names):
                if nm[1] not in out:
                    out.append(nm[1])
    for nm in sorted(names, key=lambda n: (-freq.get(n, 0), n))[:3]:
        if nm not in out:
            out.append(nm)
    return [n for n in out if n != "系统"]


def _info(ch):
    d = {}
    for e in ch.get("cast") or []:
        nm = e.get("name")
        if not nm or nm in d:
            continue
        bits = [x for x in (e.get("level"), e.get("gender"), e.get("desc")) if x]
        d[nm] = "·".join(bits)[:34]
    return d


def _plausible_name(s):
    """模型报的名字得像一个「称呼」，不能是一句描述。

    【阿奇尔】【魔女】【老管家】【高等精灵】【亚伯.杜瓦尔】是称呼；
    【加西亚家族的小少爷】【晨光女神的司祭】是描述——谁会这么叫一个人？
    这类进了角色表只会让用户困惑该不该合并。
    """
    if not s:
        return False
    # 代词不是角色：模型偶尔会把「他」「众人」当说话人写出来
    if s in ("我", "你", "您", "他", "她", "它", "咱", "我们", "你们", "他们",
             "她们", "它们", "众人", "所有人", "有人", "某人", "对方", "彼此", "祂"):
        return False
    # 「两位女巫」「三名士兵」是人数，不是称呼
    if re.match(r"^(两|二|三|四|五|六|七|八|九|十|几|多|数|一群|一批|一群群)"
                r"?(位|名|个|群|批|伙|众)", s):
        return False
    # 「众士兵」是群体声部（一群人齐声说），不是人数短语：它的「众」是字面的
    # 群体称呼，而且必须真在原文出现过才会走到这里（who in blob_ch 这一关）。
    if s.startswith("众") and 3 <= len(s) <= 5:
        return True
    if len(s) > 6 and not re.search(r"[.·]", s):
        return False
    if "的" in s or "们" in s:
        return False
    return True


# 群体声部：一群没有名字的人齐声说话。真值与画本都写成「众士兵」，而 4B 只能
# 给到裸身份词「士兵」——它不是「某一个人」，所以这条不是判定，是**归一**：
# 叙述里出现「士兵们/众士兵/一群士兵」这类复数旁证时，把裸称呼补成众X。
# 表只收「可能成群出现」的常见群体；并把「魔女/伯爵」这类身份词排除在外，
# 它们成群的情况存在（众女巫/众贵族）但更多时候指某一个人，实测并进来会
# 误伤 125 处（34 对 / 125 错），只保留窄表（34 对 / 5 错）。
GROUP_CORE = set("""
士兵 民众 信徒 顾客 贵族 狱卒 犯人 孩子 佣兵 法师 水手 护卫 修女 女巫 超凡者
教会人员 圣骑士 狗头人 兽人 黑龙 高等精灵 木精灵 骑士 守卫 卫兵 学生 弟子
仆人 侍从 市民 村民 观众 宾客 商人 工人 船员 手下 部下
""".split())
# 复数旁证：只看本段与前后一段。窗口取宽（含台词）比只取叙述多赚 9 处，
# 因为「我们」「你们」本身就是在说一群人。
_PLURAL_EVID = re.compile(r"们|众|齐声|异口同声|纷纷|交头接耳|议论")
# 本段已经写明是谁在说（「黑龙狞笑道：」「士兵们齐声道：」）→ 说话人是明确的
# 一个主体，不该再按「一群人在喊」处理。实测加这道门：34 对 5 错 → 32 对 2 错。
_ATTRIB_HERE = re.compile(r"道\s*[：:]")


def _attributed_here(text):
    """本段引号之前有没有「…道：」这样的说话引导。"""
    q = (text or "").find("“")
    return bool(_ATTRIB_HERE.search(text[:q] if q >= 0 else (text or "")))


def _plural_near(paras, i, span=1):
    """本段 ±span 段里有没有「一群人」的旁证。"""
    lo, hi = max(0, i - span), min(len(paras), i + span + 1)
    t = " ".join(txt(paras[j]) for j in range(lo, hi))
    return bool(_PLURAL_EVID.search(t))


def _full_form(name, text, names):
    """同一段里出现过更完整的写法时取全形：「亚伯」→「亚伯.杜瓦尔」。

    只在 name 本身是本章角色表里的人时生效——模型凭空报的名字不该被套上
    别人的全名。同段取最长的一个（亚伯 ⊂ 亚伯.杜瓦尔，不会取到第三个人）。
    """
    if not name or name not in names or not text:
        return name
    best = name
    for n in names:
        if len(n) > len(best) and best in n and n in text:
            best = n
    return best



# 称谓前缀：「魔女梅薇丝」是「称谓 + 名字」，合并到「梅薇丝」。
_TITLE_PRE = re.compile(
    r"^(老管家|管家|魔女|大魔女|先生|大人|陛下|小姐|女士|大祭司|大主教|教宗|牧首|"
    r"首相|王后|公主|大王子|二王子|骑士|法师|牧师|祭司|船长|老板|队长|团长|会长|"
    r"主教|大公|公爵|伯爵|子爵|男爵|勋爵|长老|大师|助理|副官|亲信|卫兵|侍者)")
_SEP_NAME = re.compile(r"[.·]")


def _merge_aliases(result):
    """同一个角色的几种写法归一，只保留一条。

    模型按原文的称呼报人名，一个人会有多种写法：「亚伯」与「亚伯.杜瓦尔」、
    「梅薇丝」与「魔女梅薇丝」、「老管家凯尔特」与「凯尔特」。不合并的话
    角色表里同一人占两三行，台词数还被拆开，层级也判不准。

    只做两种**有结构依据**的合并，宁缺勿滥：
      ① 西式全名——短名是长名带中点/句点的前半段（亚伯 ⊂ 亚伯.杜瓦尔）；
      ② 称谓前缀——去掉「魔女/大祭司/伯爵…」后剩下的名字在表里。
    「国王」与「国王管家」这种不合并：前缀不是称谓，可能是两个人。
    """
    cnt = {}
    for ch in (result.get("chapters") or {}).values():
        for b in (ch.get("blocks") or {}).values():
            for k in ("pred", "suggest"):
                n = b.get(k)
                if n and n != UNK and n != "系统":
                    cnt[n] = cnt.get(n, 0) + 1
    if len(cnt) < 2:
        return {}
    names = set(cnt)
    canon = {}
    for n in names:
        target = None
        for m in names:
            if m == n or len(m) <= len(n):
                continue
            if _SEP_NAME.search(m) and m.startswith(n):
                target = m
                break
        if not target:
            mt = _TITLE_PRE.match(n)
            if mt and len(n) - mt.end() >= 2:
                short = n[mt.end():]
                if short in cnt:
                    target = short
        if target:
            canon[n] = target
    # 链式归一：「魔女梅维斯」→「梅维斯」→「梅薇丝」只走一层，够用且不会绕圈
    if not canon:
        return {}
    for ch in (result.get("chapters") or {}).values():
        for e in ch.get("cast") or []:
            n = e.get("name")
            if n in canon:
                e["name"] = canon[n]
        for b in (ch.get("blocks") or {}).values():
            for k in ("pred", "suggest"):
                if b.get(k) in canon:
                    b[k] = canon[b[k]]
    return canon


def _roster(data, top=ROSTER_TOP):
    """全书名册：谁在整本书里说过话、说过多少、散在几章。

    逐句判定时把这张表塞进 prompt。模型看不到全书（ctx 8192），但「这本书
    有哪些人、谁重要」只要几百 token 就能带进来——用户口径（11-26）：上下文
    有限不是问题，用辅助记录补；准确率比省时间重要。
    """
    try:
        import role_discover as RD
        rows = RD.discover(data, min_speak=2, limit=max(top, 120))
    except Exception:
        return []
    rows.sort(key=lambda r: (r.get("name") == "系统", -(r.get("lines") or 0)))
    keep = [r for r in rows[:top] if r.get("name")]
    for r in rows:
        if r.get("name") == "系统":
            keep.append(r)
            break
    return keep


def _batch(paras, names, lab, grp, info, freq, roster=None, desc_hint=None):
    cand = _candidates(paras, names, lab, grp, freq)
    ctx, no2line, no = [], {}, 0
    for j in range(max(0, grp[0] - 6), min(len(paras), grp[-1] + 7)):
        q = paras[j]
        t = txt(q)[:110]
        if not t:
            continue
        if j in lab:
            if lab[j][0] == "系统":
                continue
            ctx.append("  〔%s〕%s" % (lab[j][0], t))
        elif j in grp:
            no += 1
            no2line[no] = paras[j]["line"]
            ctx.append("  〔%d〕%s" % (no, t))
        else:
            ctx.append("  〔叙述〕" + t)
    L = ["== 待判断的对白块 ==", "【在场角色】（优先从这里选）"]
    for n in cand:
        L.append("  %s%s" % (n, "（" + info.get(n, "") + "）" if info.get(n) else ""))
    if roster:
        # 全书名册：模型看不到全书，但「这本书有哪些人」可以带进来。
        # 作用有二：① 叙述里的代称（黑袍人/独眼老者）能对上名册里那个人；
        # ② 防止把同一个人当成两个人（简称、称号、全名各算一个）。
        L.append("【全书名册】（这本书里说过话的人，按台词数排序；★=本批在场）")
        for r in roster:
            nm = r.get("name")
            if not nm:
                continue
            if nm == "系统":
                L.append("  系统（系统面板的台词，由配音念，不是音效）")
                continue
            # 只给章数与层级，不给句数：发现层的 lines 是「引导语命中次数」，
            # 不是最终归属后的台词数（德亚 270 vs 实际约 1981），写出来会误导
            # 模型判断谁在主导这段对话。章数与层级是可靠的。
            L.append("  %s%s %d章 %s" % ("★" if nm in names else " ", nm,
                                        r.get("chapters") or 0,
                                        r.get("level") or ""))
    if desc_hint:
        # 本段窗口内真出现过的代称才提，免得把全书几十个代称都塞进来。
        # 这是「辅助记录」的核心：模型不必自己推「黑衣人是谁」，表里已有答案。
        seen = []
        try:
            import role_alias as RAL
            for j in range(max(0, grp[0] - 6), min(len(paras), grp[-1] + 7)):
                for mm in RAL.mentions(paras[j].get("action_text") or ""):
                    if mm in desc_hint and mm not in seen:
                        seen.append(mm)
        except Exception:
            seen = []
        if seen:
            L.append("【叙述里的代称】（本段用到这些称呼时，按这里对到人）")
            for mm in seen[:6]:
                L.append("  %s → 大概率是 %s" % (mm, desc_hint[mm][0]["to"]))
    L.append("【原文片段】（按原文顺序；标了名字的是已确定的，带编号的是待填）")
    L += ctx
    L += ["", "请判断每个编号的对白是谁说的。规则：",
          "1. 优先从【在场角色】里选；",
          "2. 看紧邻的〔叙述〕——写谁的动作/神态，通常就是谁在说；",
          "3. 对话是来回交替的：上一个是 A，这一句多半换成另一个人；",
          "4. 台词里在称呼某人的（「X，你…」），被称呼的人不是说话人；",
          "5. 叙述里常用身份/特征指人（如「精灵少年」「为首女巫」「骑士队长」），"
          "要对应到【在场角色】里的名字；对不上就写叙述里那个称呼本身，不要编造；",
          "6. 名单外的名字只有在叙述里**明确写着他在说话**时才写，且必须用原文里的字；",
          "7. 【全书名册】里的人如果和本段叙述对得上（简称、称号、全名、代称），"
          "写那个人的名字；名册里没有完全对应的，才写叙述里的称呼本身；",
          "8. 拿不准就写「未定」，不要猜。",
          '只输出一个 JSON 对象：键是上面的编号，值是名字，例如 {"1":"甲","2":"乙"}。',
          "不要输出数组、不要加解释、不要换别的键名。"]
    return cand, no2line, "\n".join(L)


def _turns(paras, blocks):
    """回合 = 连续对白块，中间最多夹 GAP 个非对白段。"""
    out, cur, gap = [], [], 0
    for i, p in enumerate(paras):
        if i not in blocks:
            gap += 1
            if cur and gap > GAP:
                out.append(cur)
                cur = []
            continue
        if cur and gap > GAP:
            out.append(cur)
            cur = []
        gap = 0
        cur.append(i)
    if cur:
        out.append(cur)
    return out


def _alt(turn, blocks, names, prev=None):
    """交替推断：回合内恰好 2 人时，按对白来回把每一句都填上。

    有锚点（规则/模型已定的说话人）就从锚点向两边推；没有锚点时用
    「上一回合最后说话人」反推第一句。推出来的只是建议，页面显示给用户改。
    """
    people = []
    for i in turn:
        who = blocks[i]["pred"]
        if who == UNK:                       # 规则没判的用模型建议扩出「这一回合有谁」
            who = blocks[i]["suggest"]
        if who and who != UNK and who not in people:
            people.append(who)
    if len(people) < 2:
        # 没有模型建议时，用「回合内文本里出现过的角色名」补足第二个人。
        # 小说对白是两人来回；只要本回合提到两个角色，就能按交替推。
        text = " ".join((blocks[i].get("text") or "") for i in turn)
        for n in names:
            if n and n != "系统" and n not in people and n in text:
                people.append(n)
                if len(people) == 2:
                    break
    if len(people) != 2:
        return {}
    anchors = [(k, blocks[i]["pred"]) for k, i in enumerate(turn)
               if blocks[i]["pred"] in people]
    pred = [None] * len(turn)
    if not anchors:
        # 一个锚点都没有：用上一回合最后说话人反推第一句（对白交替最稳的规律）。
        # 推出来的只是**建议**，页面会显示出来让用户改，不会自动写盘。
        if not prev or prev not in people:
            return {}
        pred[0] = [p for p in people if p != prev][0]
        for k in range(1, len(turn)):
            pred[k] = [p for p in people if p != pred[k - 1]][0]
        return {turn[k]: pred[k] for k in range(len(turn))
                if blocks[turn[k]]["source"] != "规则"}
    for k, who in anchors:
        pred[k] = who
    k0 = anchors[0][0]
    for k in range(k0 + 1, len(turn)):
        other = [p for p in people if p != pred[k - 1]]
        pred[k] = other[0] if other else pred[k - 1]
    for k in range(k0 - 1, -1, -1):
        other = [p for p in people if p != pred[k + 1]]
        pred[k] = other[0] if other else pred[k + 1]
    return {turn[k]: pred[k] for k in range(len(turn))
            if blocks[turn[k]]["source"] != "规则"}


def _next_subject(paras, i, names):
    if i + 1 >= len(paras) or paras[i + 1].get("kind") != "narration":
        return None
    return role_rules.unique_narr_wide("", txt(paras[i + 1]), names)


def relevel(result, chapters_total=None):
    """按**最终统计**（台词数 + 出场章数）重定四档。

    发现阶段只有句法证据的计数，判定完成后才有真实台词数与出场章数。
    层级直接决定「龙套的人声能不能当音效」，必须用最终数据算；
    台词数与出场章数也正是角色表里给用户看的两列，口径必须一致。
    系统声部不参与分档：它是**人声**（有配音、有音色），只是跟人类角色不同类。
    """
    import role_discover as RD

    stat = {}
    for title, ch in (result.get("chapters") or {}).items():
        for b in (ch.get("blocks") or {}).values():
            who = b.get("pred")
            if not who or who == UNK or who == "系统":
                continue
            s = stat.setdefault(who, {"lines": 0, "chapters": set()})
            s["lines"] += 1
            s["chapters"].add(title)
    if not stat:
        return {}
    total_ch = chapters_total or len(result.get("chapters") or {})
    ranked = sorted(stat.items(),
                    key=lambda kv: (len(kv[1]["chapters"]), kv[1]["lines"]),
                    reverse=True)
    # 定档口径只有一处：role_discover.levels_for（含并列同档）。
    levels = RD.levels_for([(name, s["lines"], len(s["chapters"]))
                            for name, s in ranked], total_ch)
    for ch in (result.get("chapters") or {}).values():
        for e in ch.get("cast") or []:
            if e.get("name") == "系统" or (e.get("name") or "").startswith("众"):
                continue      # 系统声部与群体声部不参与四档：它们不是「一个人」
            lv = levels.get(e.get("name"))
            if lv:
                e["level"] = lv
    return levels


def assign(data, server=None, chapters=None, progress=None, alias_path=None,
           backend=None, roster_path=None):
    """data = parse_script_docx.load_script() 的结果。

    返回 {version, source, chapters: {标题: {cast, blocks, turns}}, stats}。
    blocks 的键是行号；每条含 pred / source / cand / suggest / auto。
    alias_path 是项目目录下的「角色别名.json」，传了才读写对应表。
    backend 是统一模型后端（local_analyze.LocalServerBackend）：云端模式下
    由它带 Authorization 与模型名；不给就按 server 直连（离线实验用）。
    roster_path 是项目目录：给了且后端是云端时，让模型整体判断一次名册
    （谁是真角色），只改 cast，不动本函数产出的 blocks 判定。
    """
    chs = data["chapters"]
    if chapters:
        chs = [chs[i] for i in chapters if 0 <= i < len(chs)]
    use_llm = bool(server or backend)
    result, stats = {}, {"blocks": 0, "rule": 0, "model": 0, "cross": 0,
                         "manual": 0, "batches": 0, "model_fail": 0}
    catalog = None      # 全书角色发现：只在遇到「无角色表」的原稿时算一次
    used_discover = False   # 走过发现路径才重定档，别覆盖外部层级表的精校结果
    # 全书名册只算一次，之后每批都带上——这是给 4B 模型的「全书视野」。
    roster = _roster(data) if (use_llm and len(chs) > 1) else []
    if roster:
        stats["roster"] = len(roster)
    # 代称候选要靠「谁在哪章说过话」才推得出来，而判定还没跑。做法：先用规则层
    # 空跑一遍（不调模型），拿到确定的那部分说话人——足够支撑时序判断。
    desc_hint = {}
    if roster:
        try:
            import role_alias as RAL
            pre = {}
            for ch0 in data.get("chapters") or []:
                ps0 = ch0["paragraphs"]
                ns0 = [e["name"] for e in (ch0.get("cast") or []) if e.get("name")]
                bb0 = {}
                for i0, p0 in enumerate(ps0):
                    if not _is_block(p0):
                        continue
                    pr0, _w0 = role_rules.decide(p0, i0, ps0, ns0)
                    if pr0:
                        bb0[str(p0["line"])] = {"pred": pr0}
                pre[ch0["title"]] = {"blocks": bb0}
            desc_hint = RAL.temporal_candidates(data, {"chapters": pre})
            if desc_hint:
                stats["desc_candidates"] = sum(len(v) for v in desc_hint.values())
        except Exception:
            desc_hint = {}
    for ch in chs:
        paras = ch["paragraphs"]
        # 「系统」必须留在名字表里：系统面板要判成系统块，过滤掉会让自动层白丢一类。
        names = [e["name"] for e in (ch.get("cast") or []) if e.get("name")]
        if not names:
            # 没有【角色-性别】前缀的纯文本（用户常直接拿 txt 建项目）：
            # 以前整章 continue，界面就只剩空白——没有章节、没有正文、没法标。
            # 现在先从正文里发现角色，再照样产出可复核的块。
            if catalog is None:
                import role_discover as RD
                catalog = RD.discover(data)
            found = RD.cast_for_chapter(paras, catalog) if catalog else []
            if found:
                ch["cast"] = found
                names = [e["name"] for e in found]
                used_discover = True
                stats["discovered"] = stats.get("discovered", 0) + len(found)
            else:
                stats["no_cast"] = stats.get("no_cast", 0) + 1
        info, freq = _info(ch), {}
        # 泛称（伯爵/魔女…）：本章同时出现两个以上具体称呼时，它们不是角色。
        # 名册发现层已经剔过一次；这里再挡一遍，防止人工角色表/dict 里还留着。
        try:
            import role_discover as RD
            generic = RD.generic_names(names)
        except Exception:
            generic = set()
        # 本章原文：校验模型报出的人名是不是真在正文里出现过（防编造）
        blob_ch = "\n".join((p.get("clean") or p.get("text") or "") for p in paras)
        fresh = {}      # 模型从叙述里认出、规则没抓到的角色：名字 → 首次出现的行
        for p in paras:
            for w in (p.get("speakers") or []):
                freq[w] = freq.get(w, 0) + 1
        lab, blocks = {}, {}
        for i, p in enumerate(paras):
            if not _is_block(p):
                continue
            stats["blocks"] += 1
            pred, why = role_rules.decide(p, i, paras, names)
            if pred in generic:
                pred, why = None, "泛称不判"
            if pred and role_rules.is_vocative(p.get("speech_text") or "", pred):
                pred, why = None, "呼语否决"
            if pred:
                pred = _full_form(pred, txt(p), names)
            rec = {"line": p["line"], "kind": p["kind"], "text": txt(p)[:160],
                   "pred": pred or UNK, "source": "规则" if pred else UNK,
                   "why": why, "cand": [], "suggest": UNK, "auto": bool(pred),
                   "labeled": bool((p.get("speakers") or [None])[0])}
            if pred:
                lab[i] = (pred, why)
                stats["rule"] += 1
            blocks[i] = rec

        unknown = [i for i, b in blocks.items()
                   if b["pred"] == UNK and b["kind"] != "system"]
        text_by_line = {p["line"]: txt(p) for p in paras}
        line2i = {p["line"]: i for i, p in enumerate(paras)}
        k = 0
        while k < len(unknown) and use_llm:
            grp = [unknown[k]]
            k += 1
            while k < len(unknown) and len(grp) < BATCH_UNK \
                    and unknown[k] - grp[0] <= MAX_SPAN:
                grp.append(unknown[k])
                k += 1
            cand, no2line, prompt = _batch(paras, names, lab, grp, info, freq,
                                           roster, desc_hint)
            try:
                raw = _chat(server, [{"role": "system", "content": SYS},
                                     {"role": "user", "content": prompt}],
                            backend=backend)
            except Exception as e:
                # 服务不可用/鉴权失败：保留空建议交给人工，但**必须上报**。
                # 以前这里是静默 continue——云端没带 Key 时用户只会看到「跑完了，
                # 全是规则结果」，等于花钱买了个空跑（2026-11-30 评估的 P0）。
                stats["model_fail"] = stats.get("model_fail", 0) + 1
                if not stats.get("llm_error"):
                    msg = str(e).strip().splitlines()
                    stats["llm_error"] = (msg[0][:160] if msg else type(e).__name__)
                continue
            stats["batches"] += 1
            got = parse_obj(raw)
            by_line = {b["line"]: b for b in blocks.values()}
            for no, ln in no2line.items():
                b = by_line.get(ln)
                if b is not None:
                    who = got.get(str(no)) or got.get("T%d" % no) or UNK
                    if isinstance(who, dict):
                        who = who.get("who") or UNK
                    who = re.sub(r"[^\u4e00-\u9fa5A-Za-z.·]", "", str(who)).strip() or UNK
                    if who in generic:
                        who = UNK
                    if who != UNK:
                        who = _full_form(who, text_by_line.get(ln, ""), names)
                    b["cand"] = cand
                    # 名单外的名字：模型能从叙述里认出规则抓不到的角色（「阿奇尔」
                    # 「门罗」这类裸对白的人），这是提高召回的主要路子——但必须真在
                    # 原文出现过、且像个称呼，否则就是编人名或描述句，比留空更难查。
                    # 群体声部（众士兵）例外：正文通常写成「士兵们」，字面「众士兵」
                    # 很少出现，所以按「核心词在正文 + 本段有复数旁证」放行。
                    grp = (who.startswith("众") and len(who) >= 3
                           and who[1:] in blob_ch
                           and _plural_near(paras, line2i.get(ln, 0)))
                    ok = who != UNK and (who in cand or grp
                                         or (who in blob_ch and _plausible_name(who)))
                    b["suggest"] = who if ok else UNK
                    if ok and who not in names:
                        fresh[who] = fresh.get(who, 0) + 1
                    stats["model"] += 1

        # 模型认出、规则没抓到的角色：补进本章 cast，页面下拉才选得到。
        # 层级先给「次要配角」——保守方向是把人声归演员；真该是龙套的由
        # relevel 按最终台词数改（那一步只看已确认的 pred，没确认的不擅自动）。
        if fresh:
            have = {e.get("name") for e in (ch.get("cast") or [])}
            added = 0
            for n, cnt in fresh.items():
                if n in have:
                    continue
                # 「亚伯」是「亚伯.杜瓦尔」的简称、「老管家」是「管家凯尔特」的另一种
                # 叫法：同一人不按两个角色算，否则角色表里会出现两条，用户还得自己并。
                if any(n != o and len(o) > len(n) and (o.startswith(n) or o.endswith(n))
                       for o in have):
                    continue
                _grp = n.startswith("众")
                ch.setdefault("cast", []).append(
                    {"name": n, "cv": "", "gender": "",
                     "desc": "群体声部（多人齐声）" if _grp else "",
                     "lines": str(cnt), "level": "龙套" if _grp else "次要配角",
                     "is_extra": _grp})
                names.append(n)
                have.add(n)
                added += 1
            stats["model_new"] = stats.get("model_new", 0) + added

        # 跨行对白延续（speech_cont）一定是上一句的说话人：这是确定性事实，
        # 不参与交替推断，否则会整段错位一格（实测这是交替误判的最大来源）。
        for i, p in enumerate(paras):
            if p.get("kind") != "speech_cont":
                continue
            b = blocks.get(i)
            if not b or b["pred"] != UNK:
                continue
            for j in range(i - 1, -1, -1):
                pb = blocks.get(j)
                if not pb:
                    continue
                who = pb["pred"] if pb["pred"] != UNK else pb.get("suggest")
                if who and who != UNK and who not in generic:
                    b["pred"] = who
                    b["source"] = "延续"
                    b["auto"] = True
                    stats["cont"] = stats.get("cont", 0) + 1
                break

        # 回合交替 + 交叉验证：先把能推的句子填满建议，再判断可信度。
        # 用户要的是「系统填满、我只改错的」，不是「空白等我逐句选」。
        outer_prev = None
        for turn in _turns(paras, blocks):
            alt = _alt(turn, blocks, names, outer_prev)
            for i in turn:
                b = blocks[i]
                if b["pred"] != UNK:
                    continue
                if b["suggest"] == UNK and alt.get(i):
                    # 模型离线时也能把这一句填上（回合内两人来回，交替最稳）。
                    b["suggest"] = alt[i]
                    b["source"] = "回合推断"
                    stats["alt"] = stats.get("alt", 0) + 1
                if b["suggest"] == UNK:
                    stats["manual"] += 1
                    continue
                prev = None
                for j in range(i - 1, -1, -1):
                    if j in blocks and blocks[j]["pred"] != UNK:
                        prev = blocks[j]["pred"]
                        break
                s = _next_subject(paras, i, names)
                # 与独立信号一致时标「交叉建议」，提高可信度；但不自动写盘：
                # 实测产品口径下这一档只有 84~92%，自动只走规则层，其余由用户改。
                if b["source"] == "回合推断":
                    # 回合交替是单一信号，除非另有独立信号印证，否则保持低置信标记，
                    # 让用户在页面上优先看这些行。
                    if s and s == b["suggest"] and prev != b["suggest"]:
                        b["source"] = "交叉建议"
                        stats["cross"] += 1
                elif (alt.get(i) and alt[i] == b["suggest"]) or \
                        (s and s == b["suggest"] and prev != b["suggest"]):
                    b["source"] = "交叉建议"
                    stats["cross"] += 1
                else:
                    stats["manual"] += 1
            # 本回合最后一个有名字的说话人，供下一回合无锚点时反推
            for i in reversed(turn):
                bb = blocks[i]
                who = bb["pred"] if bb["pred"] != UNK else bb.get("suggest")
                if who and who != UNK:
                    outer_prev = who
                    break

        # 群体声部归一：本段前后出现「士兵们/众士兵/一群士兵」这类复数旁证，
        # 而当前给的是裸身份词（士兵/水手/顾客），补成「众士兵」。
        # 为什么不交给模型：这类台词原文没有主语，4B 只能按最近的专名猜，
        # 全书 332 块群体真值它一块都没判对——这是标注口径问题，规则能兜住。
        # 只在对白类块上改，且不改已经确定的专名。
        group_add = []
        for i, b in blocks.items():
            if b["kind"] not in ("dialogue", "mixed", "speech_cont", "inner"):
                continue
            if not _plural_near(paras, i):
                continue
            if _attributed_here(txt(paras[i])):
                continue          # 本段写明是谁在说（「黑龙狞笑道：」）→ 不是齐声
            for k in ("pred", "suggest"):
                v = b[k]
                if v in GROUP_CORE:
                    b[k] = "众" + v
                    stats["group"] = stats.get("group", 0) + 1
                    if k == "pred":
                        b["why"] = ((b.get("why") or "") + "·群体").strip("·")
                    if b["source"] == UNK:
                        b["source"] = "群体"
                    if b[k] not in group_add:
                        group_add.append(b[k])
        if group_add:
            # 群体声部要能在页面下拉里选到，否则下一轮复核改不回去。
            have = {e.get("name") for e in (ch.get("cast") or [])}
            for n in group_add:
                if n in have:
                    continue
                ch.setdefault("cast", []).append(
                    {"name": n, "cv": "", "gender": "", "desc": "群体声部（多人齐声）",
                     "lines": "", "level": "龙套", "is_extra": True})
                have.add(n)
            stats["group_new"] = stats.get("group_new", 0) + len(group_add)

        # 统计口径：只把「需要说话人的对白块」算进分母，系统面板/空段不算。
        talk = filled = 0
        for b in blocks.values():
            if b["kind"] in ("dialogue", "mixed", "inner", "speech_cont"):
                talk += 1
                if b["pred"] != UNK or b["suggest"] != UNK:
                    filled += 1
        stats["dialogue"] = stats.get("dialogue", 0) + talk
        stats["filled"] = stats.get("filled", 0) + filled
        stats["unfilled"] = stats.get("unfilled", 0) + (talk - filled)
        turns = []
        for n, turn in enumerate(_turns(paras, blocks), 1):
            turns.append({"id": n, "lines": [blocks[i]["line"] for i in turn],
                          "people": sorted({blocks[i]["pred"] for i in turn
                                            if blocks[i]["pred"] != UNK}),
                          "auto": all(blocks[i]["auto"] for i in turn)})
        result[ch["title"]] = {
            "cast": [{"name": e.get("name"), "cv": e.get("cv"), "gender": e.get("gender"),
                      "level": e.get("level"), "desc": e.get("desc")}
                     for e in (ch.get("cast") or [])
                     if e.get("name") not in generic],
            "blocks": {str(b["line"]): b for b in blocks.values()},
            "turns": turns,
        }
        if progress:
            progress(ch["title"], stats)
    # 别名归一必须排在重定档之前：同一个人的台词数要先并到一起，
    # 否则层级会按拆开的数目算（「亚伯」和「亚伯.杜瓦尔」各算各的章数）。
    # 对应表（role_alias）是唯一真源：结构归一（写法）+ 自称合并（描述性指称）。
    try:
        import role_alias as RAL
        tab = RAL.Table(alias_path)
        ast = RAL.resolve({"chapters": result}, data, tab, save=bool(alias_path))
        if ast.get("applied"):
            stats["merged"] = ast["applied"]
        stats["alias"] = {k: v for k, v in ast.items() if k != "applied"}
        stats["alias_unresolved"] = len(tab.unresolved)
    except Exception:
        # 对应表出问题绝不能挡住判定结果，退回原来的结构归一
        merged = _merge_aliases({"chapters": result})
        if merged:
            stats["merged"] = len(merged)
    if used_discover:
        # 纯文本路径：层级要按判定后的真实台词数/出场章数重算一遍，
        # 发现阶段那点数只是句法证据的计数，不是最终的口径。
        relevel({"chapters": result}, len(data["chapters"]))   # 只判样章时也要按全书章数算档位
    # 名册复核（用户 11-26 定的流程）：规则给候选 → 模型整体判断「谁是真角色」。
    # 只在云端跑（本地 4B 窗口装不下整块，退回规则名册兜底）；只改 cast，
    # 绝不动上面的 blocks/pred/suggest —— 台词归属判定与准确率基线不变。
    if roster_path and backend is not None and not getattr(backend, "grammar_ok", True):
        try:
            import role_roster as RR
            verdict, rs = RR.judge(data, {"chapters": result}, backend, roster_path)
            stats.update(rs)
            if verdict:
                applied = RR.apply({"chapters": result}, verdict)
                stats["roster_merge"] = applied.get("merge", 0)
                stats["roster_drop"] = applied.get("drop", 0)
        except Exception as e:
            stats["roster_fail"] = 1
            stats["roster_error"] = str(e)[:200]
    return {"version": VERSION, "source": data.get("source") or "",
            "chapters": result, "stats": stats}


def fingerprint(data):
    """源稿路径 + 正文哈希 + 规则口径 → 缓存键（不读 mtime，语义变化才重算）。"""
    h = hashlib.sha256()
    h.update(VERSION.encode("utf-8"))
    h.update((data.get("source") or "").encode("utf-8"))
    for ch in data["chapters"]:
        for p in ch["paragraphs"]:
            h.update(("%s\x01%s\x02" % (p.get("line"), p.get("text") or "")).encode("utf-8"))
    return h.hexdigest()[:16]


def load(pdir):
    p = os.path.join(pdir, CACHE_NAME)
    if not os.path.exists(p):
        return None
    try:
        d = json.load(io.open(p, encoding="utf-8"))
        return d if d.get("version") == VERSION else None
    except Exception:
        return None


def save(pdir, data):
    """旁路写失败绝不中断主流程。"""
    p = os.path.join(pdir, CACHE_NAME)
    tmp = "%s.%d.tmp" % (p, os.getpid())
    try:
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True
    except OSError:
        try:
            with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            return True
        except OSError:
            return False


def selftest():
    """不用模型：规则层 + 回合切分 + 缓存往返。"""
    paras = [
        {"line": 1, "kind": "narration", "clean": "甲推开门。", "text": "甲推开门。",
         "speakers": [], "speech_text": ""},
        {"line": 2, "kind": "mixed", "clean": "甲说道：「走吧。」", "text": "甲说道：「走吧。」",
         "speakers": [], "speech_text": "「走吧。」"},
        {"line": 3, "kind": "dialogue", "clean": "「不去。」", "text": "「不去。」",
         "speakers": [], "speech_text": "「不去。」"},
    ]
    data = {"source": "selftest", "chapters": [
        {"title": "测试", "line": 1,
         "cast": [{"name": "甲", "gender": "男", "level": "主角", "desc": ""}],
         "paragraphs": paras}]}
    r = assign(data)
    b = r["chapters"]["测试"]["blocks"]
    assert b["2"]["pred"] == "甲" and b["2"]["source"] == "规则", b["2"]
    assert len(r["chapters"]["测试"]["turns"]) >= 1
    assert fingerprint(data) == fingerprint(data)
    # 全形：同段出现过更完整的写法才改，没出现就保持原样
    assert _full_form("亚伯", "亚伯.杜瓦尔说道", {"亚伯", "亚伯.杜瓦尔"}) == "亚伯.杜瓦尔"
    assert _full_form("亚伯", "亚伯说道", {"亚伯", "亚伯.杜瓦尔"}) == "亚伯"
    assert _full_form("路人", "路人甲说道", {"亚伯"}) == "路人"
    # 群体声部：有复数旁证才补「众」
    assert _plural_near([{"clean": "士兵们齐声喊道"}], 0)
    assert not _plural_near([{"clean": "德亚推开门。"}], 0)
    paras2 = [
        {"line": 1, "kind": "narration", "clean": "士兵们围了上来。",
         "text": "士兵们围了上来。", "speakers": [], "speech_text": ""},
        {"line": 2, "kind": "dialogue", "clean": "“杀！”", "text": "“杀！”",
         "speakers": [], "speech_text": "“杀！”"},
    ]
    d2 = {"source": "selftest", "chapters": [
        {"title": "群体", "line": 1,
         "cast": [{"name": "士兵", "gender": "男", "level": "龙套", "desc": ""}],
         "paragraphs": paras2}]}
    r2 = assign(d2)
    b2 = r2["chapters"]["群体"]["blocks"]["2"]
    assert (b2["pred"] if b2["pred"] != UNK else b2["suggest"]) == "众士兵", b2
    assert any(e["name"] == "众士兵" for e in r2["chapters"]["群体"]["cast"])

    # 模型后端：云端走统一后端（带 Key/模型名），失败必须计数上报而不是静默跳过
    def _bare_case(title="测试3"):
        ps = [
            {"line": 1, "kind": "narration", "clean": "甲推开门。", "text": "甲推开门。",
             "speakers": [], "speech_text": ""},
            {"line": 2, "kind": "dialogue", "clean": "“走吧。”", "text": "“走吧。”",
             "speakers": [], "speech_text": "“走吧。”"},
        ]
        return {"source": "selftest", "chapters": [
            {"title": title, "line": 1,
             "cast": [{"name": "甲", "gender": "男", "level": "主角", "desc": ""},
                      {"name": "乙", "gender": "女", "level": "次要配角", "desc": ""}],
             "paragraphs": ps}]}

    class _Ok:
        def complete(self, sys_txt, usr_txt):
            return '{"1":"乙"}'

    class _Bad:
        def complete(self, sys_txt, usr_txt):
            raise RuntimeError("HTTP 401：invalid api key")

    r3 = assign(_bare_case(), backend=_Ok())
    assert r3["stats"]["model"] == 1 and r3["stats"]["model_fail"] == 0, r3["stats"]
    assert r3["chapters"]["测试3"]["blocks"]["2"]["suggest"] == "乙"
    r4 = assign(_bare_case("测试4"), backend=_Bad())
    assert r4["stats"]["model_fail"] == 1, r4["stats"]
    assert "401" in (r4["stats"].get("llm_error") or ""), r4["stats"]
    print("role_assign selftest: 通过")


if __name__ == "__main__":
    selftest()
