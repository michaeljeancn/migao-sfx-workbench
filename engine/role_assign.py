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
import meter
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
# 15：身份词退出角色名（用户 12-02 定口径：同时有人名和身份时优先人名）——
#     ① 台账证明指多人的身份词，不再当 pred，也不进回合继承；
#     ② 全书只指一个人的身份词（国王=柯尔卡迪二世）词级换成真名，台词直接归他；
#     ③ 拟声词（轰/咔嚓/嗖/噗嗤）不算对白，不判归属、不进回合，走音效通道，
#        而 哈哈哈/啊——/…… 仍是角色发声，照判。
# 16：发现层认「专名+封号」（12-02）——「帕林子爵」「裴迪南大公」这类贵族全书
#     只带封号出场，从不单独露名字。旧版 `_clean` 按虚词切只剩「弯腰」「这时」
#     这类残体，人整条丢失，候选池里没有他，身份词「首相」也就无处可指，云端
#     同样只能留空。名册变了、候选池就变了，旧判定必须重算。
# 17：残体判据跳过光秃秃的类名（12-02）——「洛朗伯爵」独立出现 5 次，「伯爵」
#     全书五百多次，_free 恒为负，于是被当成残体删掉。类名是不是角色由
#     `generic_names`（有两个以上具体称呼才剔）判，不该在残体这一步判死。
# 18：待定角色名（12-03）——判不出人的对白按「先外貌、后场景」落占位名，
#     不再留给「未定」。这样后文真名一露，特征合并才有东西可并（第5章
#     花园里那个盯梢的人，没有名字就永远接不到第15章的艾伦）。
# 22：待定名先于补位（12-07）——场景切换/泛称身份词不再硬接上一说话人；
#     无特征时落「第N章龙套（男/女）」，同章同性别加序号。旧缓存必须重判。
# 23：章节龙套最终收口（12-07）——各章临时名并成「龙套（男/女）」两个群众声部；
#     性别未知的稳定随机分桶，不再在角色表里生成几百个章节龙套。
# 24：① 交替推断只认引导语，不扫台词正文；② 终补不跨场景、不接远距离说话人；
#     ③ 收口保留临时名里的序号（龙套（女）2 不再并成 龙套（女））。
# 25：① 第四级加「场景默认性别」（role_scene.json），只补原文完全没提的档；
#     ② 龙套收口时，cast 里已有条目的桶也补写 lines_n / guess_n / gender_guess
#        （此前一丢，演员录制清单就是空的）；③ 称呼词表迁到 role_terms.json。
#     旧缓存不自动作废：`load` 不再按版本号拒读，是否重判由用户在页面决定。
# 26：匿名头衔落龙套时补性别（12-13）——「记者/警察/学生」这类词面不带性别的
#     头衔，改走 _lobby_gender 同一套四级漏斗（引导语→本段→邻段→场景先验）；
#     此前只有「词面性别」一条来源，判不出就哈希随机，侵蚀游戏 6 个匿名头衔块
#     全被随机成「女」而真值全男。来源记 `bare:<漏斗档>`，仍可见「为什么」。
# 27：群众台词不落实名（12-14，MIGAO_CROWD_SPLIT=1，默认关）——规则层
#     「本章唯一角色」兜底、待定指称与兜底补位的「接续/后接」在群众口吻的块上
#     弃权，落龙套。词表在 role_terms.json 的 crowd_evidence，不含裸「们」。
# 28：① 断性别泄漏（12-14）——`_narr_txt` 优先读上游切好的 `action_text`，
#     不再拿 `clean` 按引号正则剥台词；未闭合引号会让整段台词原样留下，
#     大灾变 79 个龙套块的性别就是这么被台词正文（女神/女士/父亲）定出来的，
#     泄漏派 59.5% 对、全判男 84.8%，净亏 20 块。② 龙套按**场景内次序**编号：
#     判得出性别的仍是「龙套（男/女）N」，判不出性的不再哈希随机分男女，
#     落「龙套N」（数字 = 同场第几人，跨场合并），由用户在演员表里决定。
#     实测声部数：侵蚀 37→21、大灾变 41→38、超忆 31→31，没有膨胀。
#     ③ 漏斗加「自称」档（role_terms.self_fem/self_male）：台词正文里「老夫」
#     「本小姐」是唯一能拿台词判的档（指向说话人自己，不可能指别人）；
#     实测大灾变改对 2 块、改错 0（84.59→84.67%）。
#     旧缓存必须重判（收口名形状与性别来源都变了）。
# 29：① 场景优先（12-15/16）——新增 scene_assign / scene_roster 两模块，参与者表
#     改由「场景边界 + 六条来源、只进不退」建立，不再从已判结果反推（旧表 331 个
#     双人场景只有 224 个凑够两人，真值开口人覆盖 52.9%；新表 315 个 / 95.2%，
#     覆盖 69.3%，平均候选 2.2 → 4.2）。
#     ② `_candidates` 按场景收窄候选池，但**空场景表不收窄**：空表等于「这场一个
#     人都没判出来」，照它收窄会把候选池清空，模型拿到空选项只能弃权或瞎猜。
#     ③ `is_possessive` 在 pos==0 时直接返回 False——句首名字不可能是定语，旧逻辑
#     被「紧紧的/惊奇的」这类副词里的「的」误判成定语，整句弃权后被回合推断抢走。
#     ④ 发现层剥叠字状语（`_ADV_AA`）：「德亚轻轻的拍了拍」不再只剥到「德亚轻轻」。
#     ⑤ 本书专属词表（role_book_terms）作为名册补充来源。
#     旧缓存必须重判（候选池构成变了）。
VERSION = "29"
CACHE_NAME = "角色判定.json"

WINDOW = 20          # 候选锚点窗口（块）
BATCH_UNK = 10       # 每批待填块：一个多人回合整段交给模型
MAX_SPAN = 60        # 批内最大跨度
GAP = 2              # 回合允许夹的最多叙述段
NEAR_FILL = 3        # 兜底补位最多跨越的对白句数：再远就不是同一个人在说话
ROSTER_TOP = 48      # 全书名册进 prompt 的条数（约 800 token，4B 也扛得住）
REST_CHARS = 200     # 【其余】名单的字符预算（只用于「别把一个人当两个人」）
REST_MIN = 12        # 预算内至少列几个名字，免得短书名把清单削到没有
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
        meter.begin("角色判定")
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


# 原文会明写某人这一段不说话：「拉弥娅也是安安静静的站在一旁…不发一言」。
# 这类句子是硬证据：本章没有他的引导语对白，就不能把别人的话判给他。
# 第 19 章 1733 就是这么写的，判定仍然把高等精灵的两句对白给了拉弥娅。
_SILENT_RX = re.compile(
    r"不发一言|一言不发|沉默不语|默不作声|一声不吭|没有说话|没有开口|不发一词|"
    r"安安静静|安静静的站|静静站在")
_SAY_RX = re.compile(r"道|说道|问道|答道|笑道|喊道|叫道|开口|低语|喃喃|冷哼")


def _mute_names(paras, names):
    """本章被写明不说话、且全章没有引导语的角色。

    条件是**双重的**：① 名字附近有「不发一言」这类描写；② 全章找不到
    「名字 + 说话动词」的引导语。只满足 ① 就断言，会把「沉默良久才开口」
    的人误伤。
    """
    blob = "\n".join(txt(p) for p in (paras or []))
    out = set()
    for n in names or []:
        if not n or n not in blob:
            continue
        if re.search(re.escape(n) + r"[^。！？\n]{0,24}?" + _SAY_RX.pattern, blob):
            continue
        for m in re.finditer(re.escape(n), blob):
            if _SILENT_RX.search(blob[m.end():m.end() + 40]):
                out.add(n)
                break
    return out


def _candidates(paras, names, lab, grp, freq, mute=None, scene_people=None,
                scene_ix=None):
    """候选池：**本场景参与者**（用户口径：对白按场景判断，不按章）。

    旧实现把「窗口内叙述提到的所有在册名」「本章高频 top3」「本章抽取的
    外貌指称」全塞进候选，等于让模型在几十个人里挑——候选越多错得越自信。
    章29 实测：亚伯.杜瓦尔在 2417 出场（下一个场景），却因为「同在本章」
    进了精灵对话的候选池。

    现在只给三类：
      ① 场景内已判定的说话人（lab）；
      ② 场景内引导语里带说话动词的在册名；
      ③ 场景内**没有真名、只有特征指称**的人（「银发小男孩」），这类必须
         留着，否则「叙述常以身份指人」的台词模型完全没有可选项。
    """
    ban = mute or ()
    out = []
    # A/B 开关：MIGAO_NO_CAND_FILTER=1 退回旧候选池（不筛纯特征词、只扫本回合
    # 窗口）。候选池每一次改动都会同时影响「选对」和「选错」，必须能单独立标记
    # 才能隔离出是哪个子改动造成的（前 50 章 v10n50 实测 766，比上一轮 772 低）。
    _old_pool = os.environ.get("MIGAO_NO_CAND_FILTER") == "1"
    # 空场景表等于「这个场景一个人都没判出来」——此时按它收窄会把候选池清空，
    # 模型拿到空选项就只能瞎猜或全部弃权（12-16 实测：同一个批次，空表时候选池
    # 只剩 1 个，None 时有 5 个）。场景表**只在真有内容时**才用来收窄。
    if scene_people:
        for n in scene_people:
            # 场景清单里也会混进纯特征词（高等精灵/银龙/低下头）：那是叙述里
            # 抽出来的类名，`scene_roster` 只按「出现过」收人，没按「能不能当
            # 称呼」筛。模型见词就抄，章29 三块真值梅薇丝全抄成「高等精灵」
            # （全量实测 104 块出现该违规词）——这里必须用同一个 `_cand_ok`。
            # **真名无条件放行**：名册（names）里的是模型/规则已确认的角色，
            # 「精灵王」「亡灵大法师」「众木精灵」都是真角色，不能被 `_cand_ok`
            # 的通用属性判据误伤。只筛场景清单里那些没有真名的指称。
            if n and n != "系统" and n not in out and n not in ban \
                    and (_old_pool or n in names or _cand_ok(n)):
                out.append(n)
        # 场景内只写了特征、没写真名的人：补进候选（模型才能照抄叙述里的称呼）。
        # 用户 12-17：「如果确实原文有『司祭少年』，且经过扫描，全文都没有再
        # 出现过，确实可以当作专指」——所以 `_pn_ident` 产出的描述性指称要进池；
        # 纯特征词（银发/黑发/高等精灵）由 `_cand_ok` 挡掉。
        # scene_ix = 本场景全部段落（没有时退回本回合窗口）。
        _span = (range(max(0, grp[0] - WINDOW),
                       min(len(paras), grp[-1] + WINDOW + 1))
                 if _old_pool else
                 (scene_ix or range(max(0, grp[0] - WINDOW),
                                    min(len(paras), grp[-1] + WINDOW + 1))))
        for j in _span:
            if j in lab:
                continue
            t = txt(paras[j])
            for nm in (_pn_hair(t), _pn_ident(t)):
                if nm and nm not in out and _plausible_name(nm) \
                        and (_old_pool or _cand_ok(nm)) and nm not in ban:
                    out.append(nm)
        # 同一人的「身份称呼」与真名同时进候选会制造噪音：例如 ch2 的「老师」是
        # 德亚对伊尔文的称呼，却和「伊尔文」并列，模型容易选最近主语「德亚」。
        # 只在称呼本身作为呼语出现在本场景台词里、且场景里已有真名候选时剔掉它。
        out = _drop_vocative_titles(out, paras, _span)
        return out
    # 没有场景信息时（单测/旧数据）退回旧口径。
    # 场景内**叙述交代过的描述性指称**（「司祭少年」「黑袍人」「晨光女神的
    # 司祭」）必须进池：用户 12-17 定的「按场景取角色、场景里所有的人列出来」，
    # 也是「结合场景给出专指、缩小范围」。实测 738 块判错块里 348 块（47.2%）
    # 的正确答案**根本不在候选池**——ch25 真值「司祭少年」，池里四个名字没有
    # 一个是它；ch17 真值费奇，池里只有拉弥娅/德亚/卡米尔。这不是模型的问题，
    # 是规则没给人。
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
    for j in range(max(0, grp[0] - WINDOW), min(len(paras), grp[-1] + WINDOW + 1)):
        if j in lab:
            continue
        t = txt(paras[j])
        for nm in (_pn_hair(t), _pn_ident(t)):
            if nm and nm not in out and _plausible_name(nm) \
                    and _cand_ok(nm) and nm not in ban:
                out.append(nm)
    return [n for n in out if n != "系统" and n not in ban]


_CAND_BAD_WORD = ("低下头", "低头", "灵魂", "面纱", "面具", "人类", "骷髅")


_ALIAS_TITLES = ("老师", "师父", "师傅", "大人", "陛下", "殿下", "少爷", "小姐",
                 "先生", "女士", "阁下")


def _drop_vocative_titles(out, paras, span):
    """去掉仅作为呼语出现的身份称呼候选（与场景内真名候选同指时）。"""
    have_real = [n for n in out if n not in _ALIAS_TITLES]
    if not have_real:
        return out
    hit = set()
    for j in span:
        if j >= len(paras):
            continue
        p = paras[j]
        sp = p.get("speech_text") or ""
        if not sp:
            continue
        for t in _ALIAS_TITLES:
            if t not in out or t in hit:
                continue
            for m in re.finditer(re.escape(t), sp):
                tail = sp[m.end():m.end() + 1]
                if tail in ("，", "！", "？", "、", "。", "…", "”", " "):
                    hit.add(t)
                    break
    return [n for n in out if n not in hit]


def _cand_ok(s):
    """这个指称能不能作为候选**交给模型选**（用户 12-17 三条口径）。

    候选池里的每一项模型都会照着抄，所以只放「能当角色名的」：
      · 纯特征词（银发/黑发/金发/高等精灵/疤痕）不进——常见发色不是专指，
        稀有发色单独也还不是称呼；它们进池只会把真名挤掉（章29 三块实错，
        真值梅薇丝，模型照抄了池里的「高等精灵」）。
      · 四要素合成（司祭少年/黑袍人/疤痕男子）要进——这是「结合场景给出
        专指、缩小范围」那条，也是 `_pn_hair`/`_pn_shape` 的产出。
    """
    s = str(s or "")
    if not s or s in _CAND_BAD_WORD:
        return False
    # 只有发色/身体维度、没有身份没有种族没有人形词 → 纯特征词
    if re.match(r"^[%s]发$" % "".join(_PN_HAIR_RARE + ("金", "黑", "白", "红",
                                                       "灰", "棕", "褐")), s):
        return False
    if any(w in s for w in _PN_BODY_WORDS) and not any(
            w in s for w in _PN_IDENT_TAIL + ("壮汉", "大汉", "汉子", "老者")
    ) and not any(w in s for w in _PN_IDENT + _PN_RACE_WORDS):
        return False
    if any(w in s for w in _PN_RACE_WORDS) and not any(
            w in s for w in _PN_IDENT_TAIL + ("壮汉", "大汉", "汉子", "老者")
    ) and not any(w in s for w in _PN_IDENT):
        return False
    return True


def _info(ch):
    d = {}
    for e in ch.get("cast") or []:
        nm = e.get("name")
        if not nm or nm in d:
            continue
        bits = [x for x in (e.get("level"), e.get("gender"), e.get("desc")) if x]
        d[nm] = "·".join(bits)[:34]
    return d


# 纯亲属称呼不是角色名：真值里说话人一律写真名（父亲→卡文迪许伯爵/
# 苏赛塔尼国王），模型偶尔会把「父亲」当新角色写进 cast，升级后跨章扩散
# 把国王的台词全抢走（12-18 全量实测 10 块）。只精确匹配，复合名如
# 「雷蒙德母亲」不受影响。
_KIN_NAMES = frozenset((
    "妈妈", "爸爸", "母亲", "父亲", "奶奶", "爷爷", "外婆", "外公",
    "姥姥", "姥爷", "阿姨", "叔叔", "舅舅", "姑姑", "伯伯", "婶婶",
    "大娘", "大爷", "哥哥", "姐姐", "弟弟", "妹妹", "儿子", "女儿",
    "老婆", "老公", "丈夫", "妻子", "嫂子", "姐夫", "妹夫", "父母", "爹", "娘"))


def _plausible_name(s):
    """模型报的名字得像一个「称呼」，不能是一句描述。

    【阿奇尔】【魔女】【老管家】【高等精灵】【亚伯.杜瓦尔】是称呼；
    【加西亚家族的小少爷】【晨光女神的司祭】是描述——谁会这么叫一个人？
    这类进了角色表只会让用户困惑该不该合并。
    """
    if not s:
        return False
    if s in _KIN_NAMES or s in _CAND_BAD_WORD:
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


def _group_core_words():
    """群体声部词表：role_terms.json 优先，读不到用上面的内置常量。"""
    try:
        import role_terms as RT
        g = RT.group_core()
        if g:
            return g
    except Exception:
        pass
    return GROUP_CORE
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


# ── 待定角色名（用户口径 12-03）────────────────────────────────────────────
# 判不出人的对白不能一直挂着「未定」：后面真名一露，要靠特征并过去
# （role_alias.feature_merge），没名字就无从合并——第5章花园里那个盯梢的人
# 和第15章的艾伦，就是因为前者没有名字而永远对不上。
# 取名顺序是**先外貌、后场景**：外貌能跨章对上，场景只能说明他在哪儿。
_PN_PLACE = ("花园", "庭院", "走廊", "过道", "大厅", "酒馆", "酒窖", "厨房",
             "书房", "卧室", "阳台", "牢房", "地牢", "帐篷", "教堂", "神殿",
             "马车", "门口", "门外", "街角", "街道", "集市", "广场", "城墙",
             "城门", "瞭望塔", "塔楼", "码头", "港口", "甲板", "山谷", "洞穴",
             "森林", "树林")

_PN_ROLE = (
    (re.compile(r"监视|窥测|窥探|盯梢|盯着|偷看|打量"), "监视者"),
    (re.compile(r"守卫|把守|警戒|巡逻|站岗|巡查"), "守卫"),
    (re.compile(r"看守|看门|守着"), "看守"),
    (re.compile(r"驾车|赶车|车夫|驭者|驭手"), "车夫"),
    (re.compile(r"侍立|伺候|侍奉|随侍"), "侍从"),
)

# 身份称呼：原文常写「司祭少年」「晨光女神的司祭」「年轻的司祭」，真名要到很
# 后面才出现。这类词本身就是原文用的称呼，直接当占位名，不必等外貌描写。
# 12-04 第 20 章：「司祭少年神色呆呆的…」三类指称一个都没抽到，只能留未定。
_PN_IDENT = ("大主教", "红衣主教", "司祭", "祭司", "司铎", "神父", "主教", "牧师",
             "修士", "修女", "侍从", "侍女", "仆从", "管家", "车夫", "守卫",
             "卫兵", "士兵", "水手", "商人", "摊主", "工匠", "学徒", "酒保",
             "掌柜", "传令兵", "副官", "书记官")
_PN_IDENT_TAIL = ("少年", "少女", "青年", "男子", "女子", "男人", "女人",
                  "老者", "老人", "人")
_PN_IDENT_RX = re.compile(
    r"(%s)(%s)?" % ("|".join(_PN_IDENT), "|".join(_PN_IDENT_TAIL)))
# 「有着一头华丽银白色长发的少年」——先抽颜色+毛发，拼成「银发少年」。
# 只认颜色词，别的形容词太泛（「华丽」「秀丽」不带信息，也拼不成名字）。
# 长颜色词排在短的前面：「银白色长发」要抽成「银发」，不是「白发」。
# 抽出来先归一成单字色，头发就叫「银发/白发/黑发」。
_PN_HAIR = re.compile(
    r"(银白|雪白|乌黑|金黄|花白|红|黑|白|银|金|青|灰|绿|蓝|紫|褐|棕|粉)(?:色)?"
    r"(?:的)?(?:长|短|卷|直|披肩)?(发|头发|发丝|长发|短发|卷发|须)")
_PN_HAIR_ONE = {"银白": "银", "雪白": "白", "乌黑": "黑", "金黄": "金"}
_PN_HAIR_TAIL = re.compile(
    r"%s\s*$" % ("|".join(_PN_IDENT_TAIL)))

# 能**单独**当特指的稀有发色（用户 12-17 反复强调）：「发色除了比较稀有的
# （蓝色、银色、绿色这些），其他的都没办法作为真正的特征，必须组合出来才可
# 以」。金/黑/白/红/棕/褐 在网文里几十个人都有，「金发男子」「黑发男子」既不
# 是专指也无法桥接真名——它们进候选池只会把真名挤掉（章29 实测「高等精灵」
# 三块全错，真值是梅薇丝）。
_PN_HAIR_RARE = ("蓝", "银", "绿", "紫", "青", "粉")

# 身体特征（用户 12-17）：没有发色的人靠这些东西同样能当特指。
_PN_BODY_WORDS = ("疤痕", "刀疤", "伤疤", "眼疤", "疤脸", "独眼", "瞎眼", "断臂",
                  "独臂", "断腿", "跛脚", "纹身", "刺青", "胎记", "光头", "秃头",
                  "蒙面", "面纱", "面具", "假肢", "义肢", "麻子", "黑痣", "泪痣",
                  "疤")
# 种族词（四要素里的「种族」）：用户 12-17 明确要把它并进特指。
_PN_RACE_WORDS = ("高等精灵", "木精灵", "半精灵", "精灵", "兽人", "半兽人",
                  "龙人", "半龙人", "银龙", "黑龙", "矮人", "人类", "魔族",
                  "吸血鬼", "天使", "恶魔", "亡灵", "骷髅", "狼人")

_PN_MAX = 10        # 占位名上限：再长就不像名字，不如退回场景


def _pn_short(s):
    """描述性指称当名字用：剥指示词、限长、过质检。不合格返回空（退场景）。"""
    s = re.sub(r"^(?:这个|那个|这些|那些|一个|两个|几个|某个|一位|那位|这位|[这那])",
               "", s or "")
    if not (2 <= len(s) <= _PN_MAX):
        return ""
    return _pn_ok(s)


# 名字末尾的人形名词（长的排前面，「年轻人」先于「人」）。剥掉它剩下的就是
# 这个人的特征核，用来判断两处写的是不是同一个打扮。
_PN_TAIL_END = re.compile(
    r"(?:男人|女人|少年|少女|年轻人|中年人|老者|老人|男子|女子|身影|汉子|大汉|"
    r"壮汉|姑娘|婆婆|老头|胖子|瘦子|青年|侍女|仆从|侍卫|人)$")


def _pn_core(n):
    """名字的特征核：「身穿兜帽的女子」→「身穿兜帽」。太短的不算核。

    剥不掉人形名词的是场景名（「城墙守卫」），没有「长什么样」的信息，
    不许参与归并——否则一个城墙守卫能被并到另一个城墙守卫上。
    """
    raw = n or ""
    s = _PN_TAIL_END.sub("", raw)
    if s == raw:
        # 剥不掉尾巴的，只有身份称呼本身够格当特征核（「司祭」）——场景名
        # （「城墙守卫」）照样不算，否则一个城墙守卫能并到另一个身上。
        return raw if raw in _PN_IDENT else ""
    s = s.rstrip("的")
    # 同一身打扮的两种写法归一个核：「身穿紫袍」/「穿着紫袍」
    s = s.replace("身穿", "穿").replace("穿着", "穿")
    s = s.replace("身披", "披").replace("披着", "披")
    return s if len(s) >= 2 else ""


def _pn_scene(text):
    """没有外貌时的场景名：「花园」+「监视者」→「花园监视者」。

    地点按表序取第一个命中的（表里「花园/庭院/走廊」这类**固定场所**排在
    「马车/门口/街道」这类**过路处**前面）：原文「德亚的马车远去时，别墅
    对面的花园中正有一双眼睛盯着这里」，按出现顺序会取到「马车监视者」，
    而那人显然在花园里。
    """
    place = ""
    for w in _PN_PLACE:
        if w in text:
            place = w
            break
    if not place:
        return ""
    for rx, suffix in _PN_ROLE:
        if rx.search(text):
            # 「马车」+「车夫」不该叠成「马车车夫」
            if place[-1:] == suffix[:1]:
                return place + suffix[1:]
            return place + suffix
    return ""


# 命名专用的宽松人形名词尾：判定层 `_TAIL` 没有「汉子/大汉/姑娘/婆婆」这些，
# 漏掉就直接退回场景名了。这里只影响**取名字**，不参与谁在说话的判定。
_PN_TAIL = (r"(?:男人|女人|少年|少女|年轻人|中年人|老者|老人|男子|女子|身影|人"
            r"|汉子|大汉|壮汉|姑娘|婆婆|老头|胖子|瘦子|青年|侍女|仆从|侍卫)")
# 特征与尾巴之间不许夹虚词：宽松到 `[一-龥]{0,3}` 时，会切出「疤被人」
# 「穿着神职人」「蒙德一个人」这类根本不是指称的东西（实测全书 35 个待定名里 3 个）。
_NFILL = r"[^\s的了着是在和与对白把被给让对向过个]"
_PN_BARE = re.compile(
    r"((?:穿|戴|披|裹|蒙面|遮|持|握|拄|抱|扛)" + _NFILL + r"{1,4}(?:的)?" + _PN_TAIL +
    r"|(?:独眼|独臂|断臂|断腿|跛脚|疤痕|疤脸|纹身|光头|秃头)" + _NFILL + r"{0,2}" + _PN_TAIL +
    r"|(?:红|黑|白|银|金|青|灰|绿|蓝|紫|褐|棕|花白)"
    r"(?:衣|袍|衫|甲|巾|纱|冠|帽|靴|斗篷|披风|面纱|发|须)" + _NFILL + r"{0,2}" + _PN_TAIL + r")")
_PN_VERB = re.compile(r"(?:说|道|问|答|笑|喊|叫|吼|喝|喃喃|低语|开口|冷哼)")

# 名字得像个人：抽象词、数量词、虚词开头的都不是
_PN_BAD_HEAD = re.compile(
    r"^(?:更|最|很|太|都|也|还|又|才|就|不|没|只|连|把|被|让|给|对|向|朝"
    r"|位|个|名|条|张|群|些)")      # 量词残字：说明前面被截断了（「位身穿着…」）
_PN_BAD_WORD = re.compile(
    r"青睐|喜欢|尊敬|信任|期望|欢迎|注意|重视|好感|印象|感觉|态度|事情|东西|时候|"
    r"样子|语气|声音|表情|眼神|目光|心思|意思|意见|办法|计划|情况|关系|问题|原因|结果|"
    r"之城|王国|帝国|城市|大陆|世界|教团的人|家族的人")
_PN_BAD_MID = re.compile(r"[一二两三四五六七八九十几多][个位名只群种张把支条件岁次]")
_PN_VIRT_END = re.compile(r"[的了着是在和与把被给让对向过]$")


def _pn_ok(s):
    """这个字符串能不能当人名用。空串表示不能用。"""
    if not s or _PN_BAD_HEAD.match(s) or _PN_BAD_WORD.search(s):
        return ""
    if _PN_BAD_MID.search(s):
        return ""                     # 「蒙德一个人」是把数量词切进来了
    core = _PN_TAIL_END.sub("", s)
    if core != s and _PN_VIRT_END.search(core.rstrip("的")):
        return ""                     # 「疤被人」：特征部分以虚词收尾
    return s


# 「德亚并肩」「德亚并未」「德亚当即」这类**前向粘连词**：真名后面紧跟虚词/
# 副词，被切词当成了名字的一部分。它们在名册里各占一行、在 cand 里挤掉真
# 名字，还把 `_full_form` 的成绩算错（德亚 ⊂ 德亚并）。作用域只限「已等于
# 名册里另一个名字 + 虚词尾巴」的形态，不会伤到「并肩」本身是名字部分的字。
_PN_GLUE = re.compile(
    r"(?:并|且|也|还|又|就|都|却|才|正|刚|当即|也是|并未|并不|立刻|马上|随即|"
    r"仍然|依旧|当时|当然)+")


def _pn_glued(s, names=()):
    """把「真名 + 虚词残尾」切回真名；切不回去返回原串。

    只认**名册里存在的**真名，不凭空造：优先匹配名册里的写法（「德亚.卡文迪许」
    这种全形也能命中），名册里没有时再看剥掉虚词尾的那截本身是不是名册里的
    短名（「德亚也不是」→「德亚」）。
    """
    t = str(s or "")
    got = []
    for n in (names or ()):
        if len(n) < len(t) and t.startswith(n) and _PN_GLUE.fullmatch(t[len(n):]):
            got.append(n)
    if got:
        return max(got, key=len)
    # 名册里没有这个写法（只有全形「德亚.卡文迪许」）：在任意切点试剥，
    # 剥下的尾巴必须是纯虚词，剩下的那截至少 2 字。
    for k in range(len(t) - 1, 1, -1):
        if _PN_GLUE.fullmatch(t[k:]):
            return t[:k]
    return t


def _pn_ident(text):
    """句首的身份称呼：「司祭少年神色呆呆的…」→「司祭少年」。

    只认句首（前 10 字内），且整句是说话行——中段出现的「那位司祭」多半
    是叙述里提到的人，不是正在说话的那个。
    """
    head = (text or "").lstrip("　 \t")
    head = re.sub(r"^(?:这时|此时|那个|这位|那位|一个)", "", head)
    m = _PN_IDENT_RX.match(head[:10])
    if not m:
        # 「晨光女神的司祭露出恍然的神色」：身份称呼被定语隔开了，取「的」后面那个
        m2 = re.search(r"的(%s)(%s)?" % ("|".join(_PN_IDENT),
                                         "|".join(_PN_IDENT_TAIL)), head[:12])
        if not m2:
            return ""
        s = m2.group(1) + (m2.group(2) or "")
        return s if _pn_ok(s) else ""
    s = m.group(1) + (m.group(2) or "")
    return s if _pn_ok(s) else ""


def _pn_body(text):
    """身体特征当名字：原文只写「左眼角有道疤痕的男子」，没有发色也没有身份。

    用户 12-17：「居然只有毛发么？…万一一个人没写发色，但写了『左眼角有道
    疤痕』，你就不用了么？」。所以取原文那个特征词 + 人形词，跟毛发同权。
    """
    s = str(text or "")
    core = ""
    for w in sorted(_PN_BODY_WORDS, key=len, reverse=True):
        if w in s:
            core = w
            break
    if not core:
        return ""
    tail = ""
    t = _PN_HAIR_TAIL.search(s)
    if t:
        tail = t.group(0)
    return _pn_ok(core + tail)


def _pn_hair(text):
    """外貌长句抽成短名：四要素合成（外貌 + 身份 + 种族 + 性别）。

    用户 12-17 定的结构：「外貌特征+身份+性别+种族，当未能确定真名的时候，
    应该都这样来」。旧写法只拼「色 + 发 + 人形词」，于是原文写了「有着一头
    金色头发的男子」就得到「金发男子」这种**纯外貌**名——而纯外貌不是专指
    （全书好几个人都是金发），既不能当角色名，也没法桥接到真名。

    现在按原文顺序拼：身份/种族词（司祭、圣骑士、高等精灵…）+ 外貌（毛发或
    身体特征）+ 人形词。拼出来的仍是同一个人的特指时，`_pn_core` 会把它归并。
    """
    if not text:
        return ""
    ident = _pn_ident(text)
    race = ""
    for w in sorted(_PN_RACE_WORDS, key=len, reverse=True):
        if w in text:
            race = w
            break
    appearance = ""
    head_color = ""
    m = _PN_HAIR.search(text)
    if m:
        head_color = _PN_HAIR_ONE.get(m.group(1), m.group(1))
        appearance = head_color + "发"
    if not appearance:
        appearance = _pn_body(text)
    # **只有种族词的名字不成立**（「骷髅」「人类」「精灵男人」）：种族/性别是
    # 通用属性，不是专指。用户 12-17：「没有真名，就不能用通用身份或者单纯的
    # 外貌特征作为角色名」。v10 实测：放开种族后「骷髅/人类/精灵男人」这类
    # 块从 8 涨到 21，且**一个都没对**（模型只会在候选池里挑它，抢掉真名）。
    # 所以要求至少还有一个**特指要素**：外貌（毛发/身体特征）或身份称呼。
    if not (ident or appearance):
        return ""
    # 常见发色单独不成立（见 _PN_HAIR_RARE）：只能和身份/种族组合。
    # 只判**真的写了发色**的情况；身体特征（疤痕男子）不受这条约束——
    # 用户原话是「发色除了比较稀有的…其他的都没办法作为真正的特征」，
    # 说的是颜色，不是「左眼角有道疤痕」。
    if head_color and not ident and not race and head_color not in _PN_HAIR_RARE:
        return ""
    tail = ""
    t = _PN_HAIR_TAIL.search(text)
    if t:
        tail = t.group(0)
    if not tail:
        # 原文这一段没写人形词（「一个纹身的壮汉」里的「壮汉」不在表里）：
        # 单靠特征词当名字太短，补一个原文出现过的人形词，否则拼出来不像称呼。
        for w in ("壮汉", "大汉", "汉子", "男子", "女子", "少女", "少年",
                  "老者", "男人", "女人"):
            if w in text:
                tail = w
                break
    head = race or ident
    # 已经带了人形词就不再重复拼：`独眼老者` 后面的 `老者` 是同一个词，
    # 拼成「独眼老者老者」；`疤痕男子` 同理。身份词自带尾巴时也跳过。
    if tail and ((head and head.endswith(tail))
                 or appearance.endswith(tail)):
        tail = ""
    name = (head or "") + appearance + tail
    return _pn_ok(name)


def _pn_shape(text):
    """四要素版的「长句→短名」：外貌 + 种族/身份 + 人形词，且**一律不重复**。

    `_pn_hair` 只认紧挨着的「色+发」「疤/独眼」；原文写「拥有着晨曦之力，金发
    的少女」这类带定语、色词与人形词隔开几个字的句子，它抓不到，整句就被当成
    名字（「金发的少女」）。用户 12-17：「没有真名，就不能用通用身份或者单纯
    的外貌特征作为角色名」——外貌 + 身份/种族 + 人形词这种**四要素合成**才是
    合法的特指名。
    """
    s = str(text or "")
    if not s:
        return ""
    ident = ""
    m = _PN_IDENT_RX.search(s)
    if m:
        ident = m.group(1) + (m.group(2) or "")
    race = ""
    for w in sorted(_PN_RACE_WORDS, key=len, reverse=True):
        if w in s:
            race = w
            break
    app = ""
    head_color = ""
    hm = _PN_HAIR.search(s)
    if hm:
        head_color = _PN_HAIR_ONE.get(hm.group(1), hm.group(1))
        app = head_color + "发"
    if not app:
        app = _pn_body(s)
    tail = ""
    t = _PN_HAIR_TAIL.search(s)
    if t:
        tail = t.group(0)
    if not tail:
        for w in ("壮汉", "大汉", "汉子", "男子", "女子", "少女", "少年",
                  "老者", "男人", "女人"):
            if w in s:
                tail = w
                break
    head = ident or race
    # **没有人形维度就只是人形词本身**（「身穿黑袍的高大男人」会抽出「男人」）：
    # 这种不是指称，是通用属性，v10 实测它们进候选池只会抢掉真名。
    if not (app or head):
        return ""
    # 常见发色单独不成立（见 _PN_HAIR_RARE），必须组合身份/种族。
    # 只判真的写了发色；身体特征不受这条约束。
    if head_color and not head and head_color not in _PN_HAIR_RARE:
        return ""
    # 三段之间只要有一方是另一方的前缀/后缀就不再重复拼。
    def overlap(a, b):
        return bool(a and b) and (a.startswith(b) or b.startswith(a)
                                  or a.endswith(b) or b.endswith(a))
    if overlap(head, app):
        head = ""
    if overlap(head, tail):
        tail = ""
    if overlap(app, tail):
        tail = ""
    return _pn_ok((head or "") + app + tail)


# ---------------------------------------------------------------------------
# 特征名块的兑现（用户 12-17：「没有真名，就不能用通用身份或者单纯的外貌特征
# 作为角色名」）。**只对已经是纯外貌特征名**的块生效（全书当前 10 块），影响面
# 可控；判据全部复用已有两条链，不另起体系：
#   ① 称谓层（同 role_identity.titled_claims 的语义）：本场景内有在册说话人
#      当面称呼「X殿下/大人」、且那句台词在跟对方说话（含您/你）→ 那个 X 就是他；
#      序数写法按名册归一（「第一王子」→「大王子」）。
#   ② 归属层（同 scene_roster.build_x 的语义）：块后紧邻叙述里唯一同性别在册名。
#   ③ 点名层：本场景某句对白点了 2 个以上在册名（「好久不见了，A、B、C」），
#      按特征名的性别收窄到唯一一人。
# 三条都不成立 → 这个名字本身就不成立（第 87 章「黑发男子」：原文黑发是旁边
# 女子的），按特征名性别落龙套，绝不留纯外貌当角色名。
_FEAT_TITLE_W = ("王子", "王女", "王储", "公主", "殿下", "陛下", "大人",
                 "少爷", "小姐")
_FEAT_ORD = {"第一": "大", "第二": "二", "第三": "三", "第四": "四", "第五": "五"}
_FEAT_SEX_F = ("她", "少女", "女子", "女人", "姑娘", "女孩", "娇喝", "小姐",
               "女士", "夫人")
_FEAT_SEX_M = ("他", "男子", "男人", "少年", "男孩", "壮汉", "汉子", "老者",
               "老汉", "老头")
# 特征名里必须有「人」：只有毛发/身体特征词、没有人形名词的（第 66 章
# 「面纱」）是物件不是角色，不能当名字桥接到某个人。
_FEAT_HUMAN = ("男子", "男人", "女子", "女人", "少年", "少女", "男孩", "女孩",
               "姑娘", "汉子", "大汉", "壮汉", "老者", "老头", "老汉", "青年",
               "人", "者")


def _title_targets(text, inbook):
    """原文用「X殿下/大人」称呼谁：返回名册里的写法（序数先归一）。"""
    out = []
    s = str(text or "")
    for w in _FEAT_TITLE_W:
        i = s.find(w)
        while i >= 0:
            raw = w
            head = s[max(0, i - 2):i]
            if len(head) == 2 and head[0] == "第" and head[1] in "一二三四五":
                raw = _FEAT_ORD["第" + head[1]] + w
            elif head[-1:] in tuple("大小二三四五"):
                raw = head[-1] + w
            if raw in inbook and raw not in out:
                out.append(raw)
            i = s.find(w, i + 1)
    return out


def _feat_sex(name, near=""):
    """特征名的性别：名字里的「男子/少女」优先，写不出再看紧邻叙述。"""
    s = str(name or "")
    f = any(w in s for w in ("少女", "女子", "女人", "女孩")) or \
        any(w in near for w in _FEAT_SEX_F)
    m = any(w in s for w in ("男子", "男人", "少年", "男孩")) or \
        any(w in near for w in _FEAT_SEX_M)
    if f and not m:
        return "女"
    if m and not f:
        return "男"
    return ""


def _near_subjects(paras, ix, inbook):
    """块**之后**紧邻叙述里的「主语名字」，供特征名归属用。

    只收两类，都是「这句话在讲谁」：
      ① 小句主语（`德亚定住脚步` / `第一王子厌恶的掩着鼻子`）；
      ② 引导语里带说话动词的名字（`莎莉丝特喃喃自语着`）。
    「神秘的少女…望向德亚」的德亚是宾语，不收——它是被看的人，不是说话的人
    （第 19 章 L1741 实测：收宾语会把银发少女错判成德亚）。
    """
    import role_rules as RR

    out = []
    if ix is None:
        return out
    # 只能跨 `speech_cont`（同一句引号被排版折成多段），**不能**跨
    # `dialogue`/`mixed`：那是**另一个说话人的回合**，它后面的叙述属于那个
    # 人，不是本块的收口。第 19 章 L1741 实测：旧写法一路跨过 1742「德亚
    # 不敢多看她…冷笑道」和 1743/1744，最后在 1745「德亚的话无疑…」收出
    # 「德亚」，把这一句少女的对白判成了德亚。
    end = ix
    while end + 1 < len(paras) and \
            (paras[end + 1].get("kind") or "") == "speech_cont":
        end += 1
    for j in range(end + 1, min(len(paras), end + 4)):
        p = paras[j] or {}
        k = p.get("kind") or ""
        if k in ("dialogue", "mixed", "inner"):
            break                   # 下一个说话人的回合，叙述不是本块的
        if k in _SPEECH_KINDS:
            continue
        t = p.get("clean") or p.get("text") or ""
        for cl in RR.clauses(t):
            s = RR.subject_strict(cl, inbook)
            if s and s in inbook and s not in out:
                out.append(s)
        # 引导语主语（「X 喃喃自语着」）：名字 + 带说话动词的引导语
        for nm in inbook:
            pos = t.find(nm)
            while pos >= 0:
                if _SAY_RX.search(t[pos + len(nm):pos + len(nm) + 8]) \
                        and nm not in out:
                    out.append(nm)
                pos = t.find(nm, pos + 1)
    return out


def _feat_intro_after(paras, ix, feat):
    """块之后的紧邻叙述，是不是**在介绍这个特征人本身**。

    原文常先出声、后介绍（45 章实测）：
      3830“我们的德亚先生，竟然能和那个蛆虫一样的女人交流”
      3831“当德亚…时，一道嘲弄的声音突然传来。”
      3832“德亚定住脚步，他见着…一位…有着一头灿烂金发的男子拦住了他的路。”
    “一道嘲弄的声音”就是 3830 的说话人，3832 把这个声音介绍成金发男子。
    3831/3832 里的“德亚”是被拦住的人（听众），不是说话人——同性别指名
    据此把 3830 判成德亚，真值是**大王子**。

    判据只认字面：块后三段的某个小句里，同时出现该特征词（金发/银发/
    疤痕…）和一个人形词（男子/少女…）。这表示那句话在描述这个人。
    """
    import role_alias as RAL
    import role_rules as RR

    hair, _age = RAL._feature_units(feat)
    if not hair or ix is None:
        return False
    for j in range(ix + 1, min(len(paras or ()), ix + 4)):
        p = paras[j] or {}
        if (p.get("kind") or "") in ("dialogue", "mixed", "inner"):
            break
        t = p.get("clean") or p.get("text") or ""
        for cl in RR.clauses(t):
            if not any(h in cl for h in hair):
                continue
            if any(w in cl for w in _FEAT_HUMAN):
                return True
    return False


def _sex_hint(name):
    import role_gender as RG
    return RG.name_hint(name) or ""


def _bridge_features(paras, blocks, stats, names, book=None, ch_no=1):
    """纯外貌特征块 → 真名（判据见上）。返回改动的块数。"""
    import role_alias as RAL

    inbook = {n for n in list(names or ()) + list(book or ())
              if n and n != "系统"}
    if not inbook or not blocks:
        return 0
    feats = []
    for i, b in blocks.items():
        # 必须同时看 pred 与 suggest：`_fill_unowned` 见到 suggest 就不再动这一块，
        # pred 会一直是「未定」，最后由 `_final_fill` 才把 suggest 提成 pred。
        # 只读 pred 的话，这 4 块（45章3830、176章20203、87章7775/7794/7796）
        # 根本进不了 feats，桥接等于没跑（v10 实测）。
        for key in ("pred", "suggest"):
            v = str((b or {}).get(key) or "").strip()
            if v in (UNK, "系统", ""):
                continue
            hair, age = RAL._feature_units(v)
            if not (hair and age):
                continue
            # 只有毛发/身体特征、没有人的（「面纱」）是物件，不是特征名。
            if not any(w in v for w in _FEAT_HUMAN):
                continue
            # **不能**用「在不在册」来筛：`_final_fill` 会把这些特征名直接
            # 补进 cast（45 章「金发男子」、68 章「脸上留有疤痕的男子」都
            # 这样进了 names），先判在册就把它们全挡在门外、桥接等于没跑。
            feats.append((i, v, key))
            break
    if not feats:
        return 0
    ix_of = {}
    for i, p in enumerate(paras or ()):
        ix_of.setdefault((p or {}).get("line"), i)
    spans = _scene_spans(paras)
    # ① 场景内的称谓收口：每个场景各自统计，唯一才用
    scene_title = {}
    for i, b in blocks.items():
        sp = str((b or {}).get("pred") or "")
        if sp not in inbook:
            continue
        st = (b or {}).get("speech_text") or (b or {}).get("text") or ""
        if not re.search(r"[您你]", str(st)):
            continue
        sk = _scene_of(spans, (b or {}).get("line"))
        for w in _title_targets(st, inbook):
            scene_title.setdefault(sk, [])
            if w not in scene_title[sk]:
                scene_title[sk].append(w)
    # ③ 场景内的点名组：一句对白点了 >=2 个在册名
    scene_party = {}
    for i, b in blocks.items():
        sp = str((b or {}).get("pred") or "")
        st = str((b or {}).get("speech_text") or (b or {}).get("text") or "")
        hits = [n for _p, n in role_rules.names_in(st, inbook)
                if n in inbook and n != sp]
        if len(hits) < 2:
            continue
        sk = _scene_of(spans, (b or {}).get("line"))
        scene_party.setdefault(sk, set()).update(hits)
    changed = 0
    for i, v, _key in feats:
        ix = ix_of.get((blocks.get(i) or {}).get("line"))
        if ix is None:
            ix = i if i < len(paras or ()) else None
        near = "".join((paras[j].get("text") or "")
                       for j in range(ix + 1, min(len(paras), ix + 4)) \
                       ) if ix is not None else ""
        # 引号被排版成多段的（speech_cont），收口叙述在整段话**结束之后**：
        # 3818 的「莎莉丝特喃喃自语着」在 3822，只取 ix+1..+3 会漏掉。
        if ix is not None:
            tail_ix = ix
            while tail_ix + 1 < len(paras) and \
                    (paras[tail_ix + 1].get("kind") or "") in _SPEECH_KINDS:
                tail_ix += 1
            near += "".join((paras[j].get("text") or "")
                            for j in range(tail_ix + 1,
                                           min(len(paras), tail_ix + 4)))
        # 块**之前**的紧邻叙述同样有归属力（原文常见「X 喃喃自语着。」跟在
        # 对白后面，那是**同一人的自语**；3818 莎莉丝特 → 3822「莎莉丝特喃喃
        # 自语着」就是这种）。只看后文会把这种块错误地甩给远方的同性别角色。
        back = "".join((paras[j].get("text") or "")
                       for j in range(max(0, ix - 3), ix)) \
            if ix is not None else ""
        sex = _feat_sex(v, near)
        sk = _scene_of(spans, (blocks.get(i) or {}).get("line"))
        new, why = "", ""
        # 先看后文是不是**在介绍这个特征人本身**（45 章 3830 实测）。
        # 若是，紧邻叙述里的名字是被拦住的人/听众，不能当说话人——
        # 让位给下面的场景称谓收口（该场景唯一收口就是大王子）。
        intro_feat = _feat_intro_after(paras, ix, v)
        # 顺序很关键：**最近邻指名优先于场景称谓收口**。45 章场景里既有一个
        # 「第一王子殿下」（3834，指向 3830 的金发男子），也有「莎莉丝特喃喃
        # 自语着」（3822，指向 3818 的自语）；先跑称谓收口会把 3818 也钉成
        # 大王子，把本来对/本来错的位置一起改坏。
        if ix is not None and not intro_feat:
            # 归属看**主语**，不看「提到」：L1741「神秘的少女…突然望向德亚」
            # 里的德亚是被看的人，不是说话的人。只认两种主语证据：
            #   ① 紧邻叙述的小句主语（`德亚定住脚步`）；
            #   ② 对白引导语里带说话动词的名字（`莎莉丝特喃喃自语着`）。
            near_subj = _near_subjects(paras, ix, inbook)
            # 性别只作**否决**，不作必要条件：role_gender 猜不出「莎莉丝特」
            # 这类音译名的性别（返回空），当必要条件就会把唯一合法的归属人
            # 筛掉（45 章 3818 实测）。
            got = [n for n in near_subj if n != v
                   and not (RAL._feature_units(n)[0] and RAL._feature_units(n)[1])
                   and _sex_hint(n) in ("", sex)]
            if len(got) == 1:
                new, why = got[0], "同性别指名"
            # 后文没指名时才看前文；前文命中要求那一行在对白之后立刻收口
            # （自语/低声说），否则叙述里随便点到的名字会把说话人偷走。
            if not new:
                got = [n for n in inbook if n in back and _sex_hint(n) == sex]
                if len(got) == 1 and re.search(r"自语|喃喃|低声|嘀咕", back):
                    new, why = got[0], "自语归属"
        cands = scene_title.get(sk) or []
        if not new and len(cands) == 1:
            new, why = cands[0], "称谓收口"
        if not new and sex:
            got = [n for n in (scene_party.get(sk) or ()) if _sex_hint(n) == sex]
            if len(got) == 1:
                new, why = got[0], "点名组收窄"
        b = blocks.get(i) or {}
        if new and new != v:
            b["pred"] = new
            b["source"] = why
            b["why"] = ((b.get("why") or "") + "·" + why).strip("·")
            stats["bridge_feat"] = stats.get("bridge_feat", 0) + 1
            changed += 1
        # 判不出名字时**不在这里落龙套**：银白发那条链（role_alias 的
        # feature_identities → scene_spec_identities）排在本轮之后，它要拿
        # 「银发少女/银发少年」当输入才能解出梅薇丝。先落龙套等于把链的输
        # 入掐断——v10 实测 19/20 章 5 块因此从梅薇丝掉成龙套。判不掉的
        # 由 resolve 之后 `_drop_feature_names` 统一收口。
    return changed


def _drop_feature_names(result, paras_map, stats):
    """收口：经过银白发链仍然只是纯外貌特征名的块 → 按性别落龙套。

    必须在 `role_alias.resolve` 之后跑（那时「银发少女」这类已经被解成真名），
    且要在 `_final_fill` 之前——这些块的 suggest 往往有更好的答案，让补位
    顺手提上来。用户口径（12-17）：没有真名，就不能用单纯的外貌特征当角色名。
    """
    import role_alias as RAL

    n = 0
    for title, ch in (result or {}).items():
        paras = paras_map.get(title) or []
        ix_of = {}
        for i, p in enumerate(paras):
            ix_of.setdefault(p.get("line"), i)
        by_ix = {}
        for k, b in (ch.get("blocks") or {}).items():
            by_ix[int(k)] = b
        ch_no = _chapter_no_of(title)
        for k, b in sorted(by_ix.items()):
            v = str((b or {}).get("pred") or "").strip()
            sg = str((b or {}).get("suggest") or "").strip()
            # suggest 也要查：这一层排在 `_final_fill` 之前，而 `_final_fill`
            # 见到 pred 空、suggest 有值就直接提成 pred——只查 pred 的话，
            # 「面纱」「疤痕男人」「黑龙伤疤」会原样升格成角色名（全量实测
            # 46 个 pred/suggest 槽位、8 个 cast 条目）。先把坏值的 suggest
            # 清掉，再按 pred 那一路收口。
            def _bad(x):
                """这个名字能不能当角色名（用户 12-17：不能只有外貌特征）。

                成立条件：有毛发/身体维度 + 有年龄或人形词。
                只有身体单元、没有人的（「面纱」「黑龙伤疤」）是物件/部位，
                不是某个人——66 章那句「快看，是那个漂亮姐姐来了」的说话人
                是小孩，190 章那段是黑龙，真值都没把这些词当角色名。
                """
                if not x or x in (UNK, "系统"):
                    return False
                h, a = RAL._feature_units(x)
                if not (h and a):
                    return False
                if not any(w in x for w in _FEAT_HUMAN):
                    return True      # 没有人形词：物件/部位（面纱、黑龙伤疤）
                # h == a = 只有一个身体特征单元、没有年龄/人形**维度**
                # （「疤痕男人」的「男人」是后缀，不构成第二维）：一维不算特指。
                return h == a

            if _bad(sg):
                b["suggest"] = UNK
                sg = UNK
            if v in ("", UNK, "系统") or not _bad(v):
                continue
            sex = _feat_sex(v)
            # 银白发链（scene_spec_identities）只写 suggest，不覆盖已有 pred；
            # 这里若直接落龙套，`_final_fill` 见到 pred 非空就再也不会把
            # suggest 提上来——第 19/20 章那 4 块（suggest=梅薇丝）就是这么
            # 掉成龙套的（全量 v10 实测）。suggest 是真名就先用它。
            sg_hair, sg_age = RAL._feature_units(sg)
            if sg and sg not in (UNK, "系统") and not (sg_hair and sg_age):
                b["pred"] = sg
                b["source"] = "链收口"
                b["why"] = ((b.get("why") or "") + "·链收口").strip("·")
                n += 1
                continue
            b["pred"] = _fallback_name(ch_no, str(b.get("text") or ""),
                                       gender=sex or "")
            b["source"] = "特征名不成立"
            b["why"] = ((b.get("why") or "") + "·特征名不成立").strip("·")
            n += 1
        # 角色表里同样的名字也要退出来，否则画本前缀、角色表、演员表三份
        # 对不上（全量实测 8 个条目：金发男子/面纱/疤痕男子/疤痕男人/
        # 脸上留有疤痕的男子/黑发男子/黑龙伤疤）。
        # 只退**还有块在用它**之外的条目：仍有块写着这个名字时先留着，
        # 免得画本前缀指向一个角色表里查无此人的名字。
        used = set()
        for b in (ch.get("blocks") or {}).values():
            for k2 in ("pred", "suggest"):
                x = str((b or {}).get(k2) or "").strip()
                if x:
                    used.add(x)
        keep = []
        for e in (ch.get("cast") or []):
            nm = str((e or {}).get("name") or "").strip()
            h, a = RAL._feature_units(nm)
            bad = bool(h and a) and (not any(w in nm for w in _FEAT_HUMAN)
                                     or h == a)
            if bad and nm not in used:
                continue
            keep.append(e)
        ch["cast"] = keep
    if n:
        stats["feat_dropped"] = stats.get("feat_dropped", 0) + n
    return n


def _chapter_no_of(title):
    """章标题 → 章号（「第一百二十七章 …」→ 127）；解析不出来按 1。"""
    s = str(title or "")
    m = re.search(r"第([零一二三四五六七八九十百千\d]+)章", s)
    if not m:
        return 1
    t = m.group(1)
    d = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
         "六": 6, "七": 7, "八": 8, "九": 9}
    if t.isdigit():
        return int(t)
    total, cur = 0, 0
    for ch in t:
        if ch in d:
            cur = d[ch]
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
        elif ch == "千":
            total += (cur or 1) * 1000
            cur = 0
    return total + cur or 1


def _pn_speech(text):
    """说话位置上的宽松指称：指称后面紧跟说话动词才算。

    判定层 `speech_mentions` 只认 `_TAIL` 里的人形名词（没有「汉子/大汉」
    这些），所以「那个穿黑衣的汉子低声说道」抽不出来，这类块就只能未定。
    这里补一层，但**必须**要求后面跟说话动词，否则叙述里的人也会被当说话人。
    """
    out = []
    for m in _PN_BARE.finditer(text or ""):
        if not _PN_VERB.search((text or "")[m.end():m.end() + 10]):
            continue
        s = _pn_short(m.group(1))
        if s and s not in out:
            out.append(s)
    return out


def _pn_mentions(text):
    """取名字用的指称：先走判定层的严格版，抽不到再走宽松版。"""
    import role_alias as RAL

    got = [s for s in RAL.mentions(text) if _pn_ok(s)]
    if got:
        return got
    out = []
    for m in _PN_BARE.finditer(text or ""):
        s = _pn_short(m.group(1))
        if s and s not in out:
            out.append(s)
    return out


# 角色+性别：后文常写「冒险者女性」「女性冒险者」，这是可区分的行为/身份特征。
# 只收常见角色词，避免把「女性人」「男性者」这种残句拼成名字。
_PN_ROLE_WORDS = ("冒险者", "魔法师", "法师", "剑士", "弓手", "骑士", "战士",
                  "士兵", "卫兵", "守卫", "商人", "农夫", "仆从", "侍女",
                  "侍卫", "工匠", "猎人", "盗贼", "刺客", "学者", "祭司",
                  "神官", "贵族", "平民", "旅人", "佣兵", "船长", "水手",
                  "学徒", "学生", "老师", "医师", "病人", "囚犯", "狱卒",
                  "园丁", "工人", "管家", "仆人", "队长", "团长", "女巫", "男巫")
_PN_GENDER_WORDS = ("女性", "男性", "女子", "男子", "女人", "男人")
_PN_ROLE_GENDER = re.compile(
    r"(?:%s)(?:%s)|(?:%s)(?:%s)" % (
        "|".join(_PN_ROLE_WORDS), "|".join(_PN_GENDER_WORDS),
        "|".join(_PN_GENDER_WORDS), "|".join(_PN_ROLE_WORDS)))


def _pn_role_gender(text):
    """「冒险者女性」/「女性冒险者」→ 统一的「女性冒险者」；取第一个。"""
    for m in _PN_ROLE_GENDER.finditer(str(text or "")):
        s = m.group(0)
        for g in _PN_GENDER_WORDS:
            if s.startswith(g):
                return g + s[len(g):]
            if s.endswith(g):
                return g + s[:-len(g)]
    return ""


def _terms_hints():
    """性别提示词表：role_terms.json 优先，读不到回退下面的内置常量。

    用户 12-13：认不出的称呼直接加数据（都市/古风/军事/末世都补过了），
    不再需要为新增一个「男配」跑一次改码打包。
    """
    try:
        import role_terms as RT
        return RT.gender_hints()
    except Exception:
        return _PN_FEM_HINT, _PN_MALE_HINT, _PN_MASK


_PN_FEM_HINT = ("她", "女性", "女子", "少女", "姑娘", "女人", "妇人", "魔女",
                "女巫", "侍女", "小姐", "夫人", "女士")
_PN_MALE_HINT = ("他", "男性", "男子", "少年", "男人", "汉子", "老者", "先生",
                 "骑士", "修士")
# 「他」「她」是**子串**判据，很容易被别的词带进来：他人在此、他们、他娘、
# 她俩。这些都不是「指一个人」。12-12 实测：大灾变 191 块、超忆神探 48 块
# 的龙套性别就是靠这类词定出来的（「也是有其他房产」判成男性）。
# 只列**明确不是指人**的写法。像「他妈」「他娘」「他家」这类要留：
# 「他妈妈连声问道」里的「他」确实指一个男性，一刀切会把真线索也挖掉。
_PN_MASK = ("他妈的", "他娘的", "其他", "他人", "他们", "她们", "他俩", "她俩",
            "他处", "他乡", "他日", "他年", "他物")


# 同段出现 ≥2 个人名时，「他/她」归属不明，只剩强称谓可用。这两张表是
# 12-12 实测留下的一批，独立于主词表：主表可以随便加新称呼，强称谓不能
# 跟着膨胀，否则「女郎/女孩」这类在双人场景里也会被当成确定线索。
_PN_STRONG_FEM = ("女性", "少女", "姑娘", "女人", "妇人", "女巫", "侍女",
                  "夫人", "女士")
_PN_STRONG_MALE = ("男性", "少年", "男人", "汉子", "老者", "先生", "骑士",
                   "修士")


def _pn_masked(s):
    """把「他/她」的非人称用法挖掉，只留真正指人的代词。

    不删除而是替换成顿号：替换成长度不同的字符串会改变位置，这里只做
    「有没有」判断，所以换成等长的占位符最安全。
    """
    for w in _terms_hints()[2]:
        if w in s:
            s = s.replace(w, "　" * len(w))
    return s
# 场景切换：中间叙述出现别人/多人，不能把上一说话人接过来。
_PN_OTHER_PEOPLE = re.compile(
    r"一男一女|两人|二人|他们|她们|众人|争吵|对面|旁边|另外|其他|一群|几个|双方|人群")

_NARRATION_KINDS = frozenset({"narration", "mixed"})
_QUOTE_RX = re.compile(r"“[^”]*”|\"[^\"]*\"|「[^」]*」")


def _narr_txt(p):
    """段落里的叙述部分，只留旁白/动作。

    12-14 实测：上游解析已经给每个段切出 `action_text`（只含引号外的叙述），
    这里却拿 `clean` 再按引号正则替换。遇到没闭合的引号（跨段对白、章节
    中途断开的引号），正则整段不匹配，台词正文就原样留了下来——大灾变
    79 个龙套块的性别完全由台词里的「女神/女士/父亲」定出，真值男 67 女 12，
    泄漏派 59.5% 对，全判男 84.8%，净亏 20 块。所以：有 `action_text` 就用它
    （空串也照用，那是「这行只有台词」），没有（单测构造的段落）才回退正则。
    """
    q = p or {}
    act = q.get("action_text")
    if isinstance(act, str):
        return act
    s = q.get("clean") or q.get("text") or ""
    s = _QUOTE_RX.sub("。", s)
    return s


def _self_gender(paras, ix):
    """台词正文里的**自称**：唯一能拿台词判说话人性别的证据。

    用户 12-14：对白里的「先生/小姐」是呼语，指向听话人，不能判说话人；
    但「老夫」「本小姐」「妾身」是说话人指自己，指向唯一。所以在漏斗之前
    单独查这一档——台词正文里出现且只出现一种性别的自称，就是硬证据。
    两种自称都有（男女对骂里抄到别人的自称）→ 不判，落下一档。
    """
    if ix is None:
        return ""
    seq = paras or []
    if not (0 <= ix < len(seq)):
        return ""
    p = seq[ix] or {}
    s = str(p.get("speech_text") or "")
    if not s:
        # 单测构造的段落没有 speech_text：有引号就取引号里的内容，否则整段。
        t = str(p.get("clean") or p.get("text") or "")
        q = re.findall(r"“[^”]*”|\"[^\"]*\"|「[^」]*」", t)
        s = " ".join(q) if q else t
    if not s:
        return ""
    try:
        import role_terms as RT
        fem, male = RT.self_terms()
    except Exception:
        return ""
    f = any(w in s for w in fem)
    m = any(w in s for w in male)
    if f == m:
        return ""
    return "女" if f else "男"


def _lobby_gender(paras, ix, lead, names=None, genre_class=""):
    """龙套性别的漏斗，从强到弱，前一档成立就不再往下问。

    ⓪ 台词里的自称（「老夫」「本小姐」）——唯一能拿台词判的档，12-14 新增；
    ① 引导语性别词（「她低声说」「少女道」）——说话人就在这句里，最可信；
    ② 本段叙述（去掉台词后的旁白）——同一段里的动作/称呼；
    ③ 相邻两段叙述——同一场景内紧邻的旁白，仍算「这人这时的描写」。
       两边都有线索时必须一致；互相矛盾就落到第④级，不挑一边猜。
    ④ 场景先验（role_scene.json）——只补「原文完全没提」的档；
    ⑤ 都没有 → 返回空，收口时落「龙套N」（不带性别，12-14 起不再哈希猜男女），
       并标 is_random 让人知道这些块的性别待用户定。

    第②③级只看叙述、不看台词内容：台词里「她走了」说的是别人，
    拿它判说话人性别正是旧版 70% 准确率的来源。
    """
    g = _self_gender(paras, ix)
    if g:
        return g, "self_say"
    g = _gender_hint(lead, names)
    if g:
        return g, "lead"
    if ix is None:
        return "", "none"
    seq = paras or []
    if 0 <= ix < len(seq):
        g = _gender_hint(_narr_txt(seq[ix]), names)
        if g:
            return g, "self_narr"
        # 紧邻的叙述段：先往后（常是「说完」后的动作），再往前。
        # 段间常夹 blank 空行，必须跳过——否则 ±1 全是空行，这一级永远不命中。
        #
        # 12-12 实测：两边的叙述**互相矛盾**时（后一段说「他」、前一段说「她」），
        # 原实现取了先扫到的后一段。实测大灾变 101/2992 = 3.38%、超忆神探
        # 25/908 = 2.75% 的龙套块落在这种两边打架的局面里，两本不同题材的书
        # 比例接近，说明这不是个别章节的问题。所以这里先各取一边，一致才认，
        # 矛盾就往下走随机档，让演员看到「这条是猜的」而不是一条看起来有
        # 出处的错性别。
        side = {}
        for step, tag in ((1, "next_narr"), (-1, "prev_narr")):
            seen = 0
            j = ix + step
            while 0 <= j < len(seq) and seen < 2:
                kind = seq[j].get("kind")
                if kind in _NARRATION_KINDS:
                    g = _gender_hint(_narr_txt(seq[j]), names)
                    if g:
                        side[tag] = g
                        break
                    seen += 1
                elif kind != "blank":
                    break          # 撞上别的对白块就不是同一段来回了
                j += step
        if side.get("next_narr") and side.get("prev_narr"):
            if side["next_narr"] != side["prev_narr"]:
                # 两边各说一个性别 → 不猜；但性别隔离场所（女浴室/舰桥）
                # 这类场景规则本身足够硬，允许它定夺。
                g, _ = _scene_gender(paras, ix, genre_class, contested=True)
                return (g, "scene") if g else ("", "none")
            return side["next_narr"], "both_narr"
        if side.get("next_narr"):
            return side["next_narr"], "next_narr"
        if side.get("prev_narr"):
            return side["prev_narr"], "prev_narr"
    # ⑤ 场景先验（role_scene.json）：以上四级都没有线索时才用。
    #    用户 12-13 口径：女浴室里龙套连说十句也不该随机换性别；战场上出现
    #    女性声音原文一定会提一句。所以这一档只在「原文完全没提」时生效。
    g, _ = _scene_gender(paras, ix, genre_class)
    if g:
        return g, "scene"
    return "", "none"


def _scene_gender(paras, ix, genre_class="", contested=False):
    """场景默认性别。返回 (性别, 组名)；判不出给 ("", "")。

    只读场景词，不读台词内容——和四级漏斗同一口径：台词里说「她」是别人。
    """
    try:
        import role_terms as RT
    except Exception:
        return "", ""
    if not paras or ix is None:
        return "", ""
    blob = RT.scene_window_blob(paras, ix)
    name, ent = RT.scene_hit(blob, genre_class)
    if not ent:
        return "", ""
    mode = ent.get("mode") or "none"
    if mode != "strong" and contested:
        # 两侧叙述各指一个性别时，只有性别隔离类场景能定夺；其余保持不猜。
        return "", ""
    g = ent.get("gender") or ""
    if g not in ("男", "女"):
        return "", ""
    return g, name


def _gender_hint(text, names=None):
    """一段文本里的性别线索：只男女单向才算，双证冲突返回空。

    这是四级漏斗每一级共用的判据，抽出来才能逐级验证而不重复逻辑。
    names 是已知角色名：同段里出现别人时，人称代词的指向就不唯一
    （「魏东拍拍他的后背。他跟于和搭档多年」里的「他」是魏东还是于和说不清），
    这一级宁可放弃，改由下一级或随机兜底，不拿不确定的代词定性别。
    """
    _FE, _MA, _ = _terms_hints()
    s = _pn_masked(str(text or ""))
    f = any(w in s for w in _FE)
    m = any(w in s for w in _MA)
    if names and (f or m):
        others = [n for n in names if len(n) >= 2 and n in s]
        if len(others) >= 2:
            # 至少两个人名同段：代词归属不明，只有强称谓（少女/老者）还能用。
            # 强称谓单独成表：不能拿「含女/男字」去筛，「少年」「老者」
            # 「骑士」都不含「男」字，筛一遍会把男性线索整片挖掉。
            f = any(w in s for w in _PN_STRONG_FEM)
            m = any(w in s for w in _PN_STRONG_MALE)
    return "女" if (f and not m) else ("男" if (m and not f) else "")


def _fallback_name(chapter_no, text, used=None, gender=None):
    """无特征时的可区分标识：第N章龙套（男/女），同章同性别自动加序号。

    gender 可外部传入（四级漏斗前三级得出的结论）；不传就只看 text。
    """
    if gender not in ("男", "女"):
        gender = _gender_hint(text)
    base = "第%s章龙套%s" % (chapter_no, ("（%s）" % gender) if gender else "")
    used = set(used or ())
    if base not in used:
        return base
    n = 2
    while ("%s%d" % (base, n)) in used:
        n += 1
    return "%s%d" % (base, n)


# 最终收口：章节龙套只是判定过程的临时名，交付时应并成少量群众声部。
# 名字形如「第106章龙套」「第210章龙套4」「第23章龙套（女）2」。
_LOBBY_RX = re.compile(r"^第\d+章龙套(?:（([男女])）)?(\d*)$")
# 收口后的固定名：「龙套（男）」「龙套（女）2」；判不出性别的按场景次序
# 编号「龙套1」「龙套2」（12-14 用户口径：没有性别就不分男女，由用户决定）。
_LOBBY_FINAL_RX = re.compile(r"^龙套(?:（([男女])）)?\d*$")


def _lobby_bucket(name, gender="", ordinal=None):
    """章节龙套 → 「龙套（男/女）N」或「龙套N」。

    12-14 用户口径：判得出性别的仍分男女桶；**判不出性别的不再哈希随机分男女**，
    也不留空，改写成不带性别的「龙套1、龙套2…」，由用户在演员表里决定。
    随机分桶那版的问题是它凭空给了一个性别：侵蚀 6 个匿名头衔块全被判成「女」，
    真值全男——猜错的性别比留白更误导演员。

    ordinal 由 _collapse_lobby 按**场景内出现次序**算好传进来；不传才退回临时名
    自带的序号（`第23章龙套（女）2` → 2），单测与旧缓存走这条。
    """
    s = str(name or "").strip()
    m = _LOBBY_RX.match(s)
    if not m:
        return ""
    g = m.group(1) or str(gender or "").strip()
    if g not in ("男", "女"):
        g = ""
    if ordinal is None:
        n = m.group(2)
        n = int(n) if n else 1
    else:
        n = int(ordinal or 1)
    if n < 1:
        n = 1
    if g:
        return "龙套（%s）%s" % (g, "" if n <= 1 else str(n))
    return "龙套%s" % ("" if n <= 1 else str(n))


def _scene_ordinals(paras, blocks, word=None):
    """按**场景内出现次序**给龙套临时名编序号：{临时名: 序号}。

    用户 12-14：不同场景里的龙套不是同一批人——场景一换，前面的龙套就
    不会再出现，所以序号从 1 重新数，演员只需要派「龙套1、龙套2」，
    不用惦记是第几场出现的，名字里也不带场景前缀。
    同一场里同性别（或同「未定」族）的不同临时名按首次出现排 1、2、3；
    同一临时名出现在多场时取第一次的序号（跨场合并成一个声部，正是要的）。
    落不进任何场景的块单独计一族，按章内次序编号，避免被并进某个场的 1 号。
    拿不到段落（单测/旧数据）时返回空表，调用方退回临时名自带的序号。

    `word` 给了就改为给这个**裸身份词**按场景编号：返回
    {块键: 本章内场景序号}；同一场景里同一个词共用一个号，场景一换 +1。
    跨章连续编号由调用方（_demote_bare_titles）用偏移接上。
    """
    out = {}
    if not paras or not blocks:
        return out
    # 与对白归属用同一份场景切分（含到达证据合并、情绪边界并回），
    # 避免龙套编号边界与对白场景边界对不上。
    spans = [(lo, hi) for lo, hi, _k in _scene_spans(paras)]

    def scene_key(ln):
        for k, (lo, hi) in enumerate(spans):
            if lo <= ln <= hi:
                return k
        return -1

    def lineno(b):
        try:
            return int((b or {}).get("line") or 0)
        except (TypeError, ValueError):
            return 0

    if word is not None:
        w = str(word).strip()
        cur_sk, n = object(), 0
        for bk, b in sorted(list(blocks.items()),
                            key=lambda kv: lineno(kv[1])):
            if not isinstance(b, dict):
                continue
            if w not in (str(b.get("pred") or "").strip(),
                         str(b.get("suggest") or "").strip()):
                continue
            sk = scene_key(lineno(b))
            if sk != cur_sk:
                n += 1
                cur_sk = sk
            out[bk] = n
        return out

    cnt = {}
    for b in sorted(list(blocks.values()), key=lineno):
        ln = lineno(b)
        sk = scene_key(ln)
        for f in ("pred", "suggest"):
            nm = str((b or {}).get(f) or "").strip()
            m = _LOBBY_RX.match(nm)
            if not m:
                continue
            g = m.group(1) or ""
            fam = (sk, g)
            if (fam, nm) in cnt:
                continue
            cnt[fam] = cnt.get(fam, 0) + 1
            if nm not in out:
                out[nm] = cnt[fam]
    return out


def _collapse_lobby(result, stats, paras_map=None):
    """把各章的「第N章龙套…」并成少量固定群众声部。

    用户 12-07：最终整合时不再区分几百个章节龙套，否则龙套（男/女）这个
    通用声部就没有意义。12-14 改为**按场景内次序**编号：判得出性别的仍是
    「龙套（男/女）N」，判不出性别的不再哈希随机分男女，落「龙套N」由用户
    决定（随机给的性别猜错了，比留白更误导演员）。序号跨场同名合并，
    跨章也合并，演员只按「龙套1、龙套2」派一次。
    """
    total = 0
    # 匿名头衔落龙套的跨章编号状态：同一称呼每进一个新场景序号 +1。
    _bare_seen, _bare_n, _bare_uid = {}, {}, [0]
    # assign() 传进来的是 {章标题: 章}；测试与其他辅助函数常传 {"chapters": {...}}，
    # 两种形状都认，免得调用方各自拆包。
    book = result
    if isinstance(result, dict) and isinstance(result.get("chapters"), dict):
        book = result.get("chapters")
    for title, ch in (book or {}).items():
        cast = list(ch.get("cast") or [])
        blocks = ch.get("blocks") or {}
        base_of, groups = {}, {}
        _chp = (paras_map or {}).get(title) or []
        ord_of = _scene_ordinals(_chp, blocks)
        _spans = _scene_spans(_chp) if _chp else []

        def _ln_of(blk):
            try:
                return int((blk or {}).get("line") or 0)
            except (TypeError, ValueError):
                return 0

        # 匿名头衔落龙套的块按「称呼 × 场景」编号：同一称呼换场景才 +1，
        # 同场景同称呼共号；收口后不再把不同场景的同一称呼并成一个桶
        # （用户 12-16：即使是龙套，同一称呼也必须区分 1、2）。
        for b in sorted(blocks.values(), key=_ln_of):
            lb = b.get("lobby")
            if not isinstance(lb, dict) or not lb.get("from"):
                continue
            w = str(lb.get("from") or "")
            g = str(lb.get("gender") or "")
            if g not in ("男", "女"):
                g = ""
            ln = _ln_of(b)
            sk = next((k for lo, hi, k in _spans if lo <= ln <= hi), -1)
            gk = (title, sk, w)
            if gk not in _bare_seen:
                _bare_n[w] = _bare_n.get(w, 0) + 1
                _bare_uid[0] += 1
                _bare_seen[gk] = (_bare_n[w], _bare_uid[0])
            n, uid = _bare_seen[gk]
            name = "第0章龙套%s%d" % (("（%s）" % g) if g else "", uid)
            lb["name"] = name
            ord_of[name] = n

        def add_name(name, gender=""):
            key = str(name or "")
            if not key or key in base_of:
                return
            base = _lobby_bucket(key, gender, ordinal=ord_of.get(key))
            if not base:
                return
            base_of[key] = base
            groups.setdefault(base, []).append(key)

        # 先收 cast（带性别），再收 pred/suggest；同一章里同一性别的多个不同
        # 临时名，按名称稳定排序编成 龙套（女）、龙套（女）2、龙套（女）3。
        for e in cast:
            add_name(e.get("name"), e.get("gender"))
        for b in blocks.values():
            for k in ("pred", "suggest"):
                add_name(b.get(k))
            # 匿名头衔落下来的行（_demote_bare_titles 标的 lobby）：原词不是
            # 「第N章龙套」的形状，得先给它一个能进桶的临时名，才能归进群众声部。
            lb = b.get("lobby")
            if isinstance(lb, dict) and lb.get("from"):
                g = str(lb.get("gender") or "")
                name = lb.get("name")
                if not name:
                    # 形状必须能被 _lobby_bucket 认出来（「第N章龙套（男）」），
                    # 自己另起一个名字会落不进桶，最后整条被丢掉。
                    # 章号 0 是为了免撞其他章的临时名；这类块没有按场编号，
                    # 同性别并进同一个桶（匿名头衔本来就是「一群人」）。
                    name = _fallback_name(0, "", None, gender=g)
                    lb["name"] = name
                add_name(name, g)
        if not groups:
            continue
        # 序号跟着临时名走，不再按名字顺序重编：`第23章龙套（女）2` 收口后
        # 仍是 `龙套（女）2`，与 `龙套（女）` 是两个可分别派演员的声部。
        mapping = {}
        for base, names in groups.items():
            for name in names:
                mapping[name] = base
        use = {}

        def note(bucket, ent=None, blk=None):
            slot = use.setdefault(bucket, {"cv": "", "desc": "",
                                           "lines": 0, "guess_lines": 0})
            if ent:
                slot["cv"] = slot["cv"] or str(ent.get("cv") or "")
                slot["desc"] = slot["desc"] or str(ent.get("desc") or "")
            if blk:
                slot["lines"] += 1
                if blk.get("is_random"):
                    # 这个声部里有对白块的性别判不出来（12-14 起不再哈希猜，
                    # 直接落「龙套N」由用户定）：演员表要能看见这批是待定的。
                    #
                    # 还记**数量**：一个声部横跨几十章，桶里只要有一句是猜的，
                    # 整桶就被标成「猜的」。实测大灾变 255 章：39 个声部里 37 个
                    # 被标猜——这不是「几乎全靠猜」，是布尔标记把聚合口径撑爆了。
                    # 给数量（按块口径 2992 块里 1453 块是猜的，49%），演员才能
                    # 判断这个声部要不要核。
                    slot["guess_lines"] += 1

        for e in cast:
            final = mapping.get(str(e.get("name") or ""))
            if final:
                note(final, e)
                total += 1
        for b in blocks.values():
            # 一个块 pred 与 suggest 常是同一个临时名，逐个计数会把同一句
            # 台词算两遍（实测大灾变 63 块被记成 63 次 note，实际台词远少于此）。
            # 所以一个块只 note 一次，但要尽量带上块自己的 is_random。
            done = None
            # 匿名头衔落下来的行：它的 pred 还是原来的「神父」，先换成临时名，
            # 再按桶写回。性别已确定就记 scene/lead 之类来源，没线索才标随机。
            lb = b.get("lobby")
            if isinstance(lb, dict) and lb.get("name"):
                b["gender_src"] = lb.get("gender_src") or "bare"
                if not lb.get("gender"):
                    b["is_random"] = True
                b["lobby"] = dict(lb, done=True)
                for k in ("pred", "suggest"):
                    if str(b.get(k) or "") == str(lb.get("from") or ""):
                        b[k] = lb["name"]
            for k in ("pred", "suggest"):
                final = mapping.get(str(b.get(k) or ""))
                if final:
                    b[k] = final
                    done = done or final
            if done:
                note(done, None, b)
                total += 1
            cand = b.get("cand") or []
            if cand:
                new = []
                for v in cand:
                    v = mapping.get(str(v or ""), v)
                    if v not in new:
                        new.append(v)
                b["cand"] = new
        for t in (ch.get("turns") or []):
            people = []
            for v in (t.get("people") or []):
                v = mapping.get(str(v or ""), v)
                if v not in people:
                    people.append(v)
            t["people"] = people
        new_cast, have = [], set()
        for e in cast:
            nm = e.get("name")
            if str(nm or "") in mapping:
                continue
            if nm in have:
                continue
            fm = _LOBBY_FINAL_RX.match(str(nm or ""))
            if fm:
                e = dict(e)
                # 「龙套N」没有性别位：保留原值，不能拿 None 把用户填的性别冲掉。
                e["gender"] = fm.group(1) or (e.get("gender") or "")
                e["level"] = "龙套"
                e["is_extra"] = True
            new_cast.append(e)
            have.add(nm)
        for bucket in sorted(use):
            slot = use[bucket]
            fm = _LOBBY_FINAL_RX.match(bucket)
            if bucket in have:
                # 这个桶在 cast 里已经有条目了（常见于 _final_fill 先一步把
                # 龙套名塞进 cast）：不能直接跳过，否则 lines_n / guess_n /
                # gender_guess 三样一个都写不进去，演员录制清单会只剩表头。
                # 条目本身不重建，只补统计与层级字段。
                for e in new_cast:
                    if e.get("name") != bucket:
                        continue
                    e["gender"] = fm.group(1) or (e.get("gender") or "")
                    e["level"] = "龙套"
                    e["is_extra"] = True
                    if slot.get("guess_lines"):
                        e["gender_guess"] = True
                    e["lines_n"] = slot.get("lines") or 0
                    e["guess_n"] = slot.get("guess_lines") or 0
                    break
                continue
            ent = {"name": bucket, "cv": slot.get("cv") or "",
                   "gender": (fm.group(1) or "") if fm else "",
                   "desc": slot.get("desc") or "群众龙套（按场景次序编号）",
                   "lines": "", "level": "龙套", "is_extra": True}
            if slot.get("guess_lines"):
                # 这一桶里有一部分块的性别没读出来（gender 为空）：标出来让演员先核。
                ent["gender_guess"] = True
            # 让演员看得见「这个声部里几句是猜的、一共几句」——
            # gender_guess 是布尔聚合，255 章下来几乎每桶都有猜的，只看它
            # 等于没有信息；数量才能区分「354 块里 132 块」和「12 块里 1 块」。
            ent["lines_n"] = slot.get("lines") or 0
            ent["guess_n"] = slot.get("guess_lines") or 0
            new_cast.append(ent)
            have.add(bucket)
        ch["cast"] = new_cast
    if stats is not None:
        stats["lobby_merged"] = stats.get("lobby_merged", 0) + total
    return total


def _turn_alternate(result, stats=None, paras_map=None):
    """纯对白链里的两人交替修正（保守 v5）。

    只处理「相邻对白单元」组成的链（单元=根块 dialogue + 紧随 speech_cont，
    中间不得夹 narration/mixed）；链内任一 root 来源为强归属
    （后叙/前叙/引导/呼语/规则）就跳过；前置 mixed 锚点必须是该句的主语
    在说才可信。只有链内相邻同人或链首与可信锚点同人时才重排；形如
    X-Y-X 且可信锚点为第三人时把 Y 改为锚点。返回改动块数。
    """
    book = result
    if isinstance(result, dict) and isinstance(result.get("chapters"), dict):
        book = result.get("chapters")
    paras_map = paras_map or {}
    total = 0
    strong = ("后叙归属", "前叙归属", "引导归属", "呼语修正", "规则")

    def _plain(x):
        s = str(x or "")
        return (bool(s) and s not in (UNK, "系统")
                and not s.startswith("龙套") and not s.startswith("众"))

    for title, ch in (book or {}).items():
        paras = paras_map.get(title) or []
        if not paras:
            continue
        blocks = ch.get("blocks") or {}
        mp = _attr_cast_names(ch.get("cast"))
        items = []
        for p in paras:
            ln = p.get("line")
            items.append((p, blocks.get(str(ln)) if ln is not None else None))
        units = []
        cur_unit = None
        for idx, (p, b) in enumerate(items):
            if b is None:
                cur_unit = None
                continue
            k = b.get("kind")
            if k in ("dialogue", "mixed"):
                cur_unit = {"root": idx, "cont": []}
                units.append(cur_unit)
            elif k == "speech_cont" and cur_unit is not None:
                cur_unit["cont"].append(idx)
            else:
                cur_unit = None

        def _directly_adjacent(ua, ub):
            if ub != ua + 1:
                return False
            for k in range(units[ua]["root"] + 1, units[ub]["root"]):
                if paras[k].get("kind") != "speech_cont":
                    return False
            return True

        def _root_b(ui):
            return items[units[ui]["root"]][1]

        def _anchor_ok(root_idx, pred):
            p = paras[root_idx]
            if p.get("kind") != "mixed":
                return False
            clean = p.get("clean") or p.get("text") or ""
            before = re.split(r"[“「\"]", clean, maxsplit=1)[0]
            nlist = sorted(mp.keys(), key=len, reverse=True)
            last_nm = None
            for cl in role_rules.clauses(before):
                s = cl.strip()
                if not s:
                    continue
                nm = _attr_head_subject(s, nlist)
                if nm:
                    last_nm = nm
                has = False
                for m in _ALT_SPV_RE.finditer(s):
                    if _attr_has_speech(s, m):
                        has = True
                        break
                if not has:
                    continue
                nm = nm or last_nm
                if nm and _attr_same(pred, mp.get(nm, "")):
                    return True
                if s.startswith(pred) or s.startswith(pred.split(".")[0]):
                    return True
                if nm:
                    last_nm = None
            return False

        for ui in range(len(units)):
            b = _root_b(ui)
            if b.get("kind") != "dialogue" or b.get("source") == "拟声":
                continue
            if b.get("source") in strong:
                continue
            chain = [ui]
            j = ui + 1
            while (j < len(units) and _root_b(j).get("kind") == "dialogue"
                   and _root_b(j).get("source") != "拟声"
                   and _directly_adjacent(chain[-1], j)):
                chain.append(j)
                j += 1
            if len(chain) < 2:
                continue
            if (ui > 0 and _root_b(ui - 1).get("kind") == "dialogue"
                    and _directly_adjacent(ui - 1, ui)):
                continue
            prev_pred = None
            if (ui > 0 and _root_b(ui - 1).get("kind") == "mixed"
                    and _directly_adjacent(ui - 1, ui)):
                pv = _root_b(ui - 1).get("pred")
                if _plain(pv) and mp and _anchor_ok(units[ui - 1]["root"], pv):
                    prev_pred = pv
            if any(_root_b(ui2).get("source") in strong for ui2 in chain):
                continue
            seq = [_root_b(ui2) for ui2 in chain]
            names = []
            for b2 in seq:
                n = b2.get("pred")
                if _plain(n) and n not in names:
                    names.append(n)
            if prev_pred and prev_pred not in names and len(names) == 2:
                pat = [b2.get("pred") == names[0] for b2 in seq]
                if (len(seq) >= 3
                        and all(pat[k] == (k % 2 == 0) for k in range(len(seq)))
                        and prev_pred != names[0]):
                    for ui2 in chain:
                        b2 = _root_b(ui2)
                        if b2.get("source") in strong:
                            continue
                        if b2.get("pred") == names[1]:
                            b2["pred"] = prev_pred
                            b2["source"] = "交替修正"
                            total += 1
                            for ci in units[ui2]["cont"]:
                                cb = items[ci][1]
                                if cb.get("source") in strong:
                                    continue
                                if cb.get("pred") != prev_pred:
                                    cb["pred"] = prev_pred
                                    cb["source"] = "延续"
                    continue
            if len(names) == 1 and prev_pred and prev_pred != names[0]:
                names.append(prev_pred)
            if len(names) != 2:
                continue
            dup = any(seq[k].get("pred") == seq[k - 1].get("pred")
                      for k in range(1, len(seq)))
            anchor_dup = (prev_pred in names and seq[0].get("pred") == prev_pred)
            if not (dup or anchor_dup):
                continue
            cur_spk = seq[0].get("pred")
            if cur_spk not in names:
                cur_spk = names[0]
            if anchor_dup or (prev_pred in names and prev_pred == cur_spk):
                cur_spk = [n for n in names if n != cur_spk][0]
            for ui2 in chain:
                b = _root_b(ui2)
                if b.get("source") in strong:
                    continue
                old = b.get("pred")
                other = [n for n in names if n != cur_spk][0]
                if _plain(old) and old != cur_spk:
                    b["pred"] = cur_spk
                    b["source"] = "交替修正"
                    total += 1
                    for ci in units[ui2]["cont"]:
                        cb = items[ci][1]
                        if cb.get("source") in strong:
                            continue
                        if cb.get("pred") != cur_spk:
                            cb["pred"] = cur_spk
                            cb["source"] = "延续"
                cur_spk = other
    if stats is not None and total:
        stats["turn_alt"] = stats.get("turn_alt", 0) + total
    return total


_ALT_SPV_RE = re.compile(
    r"说道|问道|答道|回道|应道|笑道|冷笑道|苦笑道|怒道|喝道|喊道|叫道|骂道|"
    r"低声道|沉声道|冷声道|平静道|淡淡道|开口道|解释道|补充道|提醒道|反问道|追问道|"
    r"回答|解释|提醒|催促|建议|询问|反问|追问|嘀咕|喃喃|嘟囔|开口|"
    r"道|说|问|答|喊|叫")


_SPEECH_VERB_RE = re.compile(
    r"回了一句|回了一句道|回了句|回答道|回应道|接口道|插嘴道|"
    r"说道|问道|答道|回道|应道|笑道|冷笑道|苦笑道|怒道|喝道|喊道|叫道|骂道|"
    r"低声道|沉声道|冷声道|平静道|淡淡道|开口道|解释道|补充道|提醒道|反问道|追问道|"
    r"回答|解释|提醒|催促|建议|询问|反问|追问|嘀咕|喃喃|嘟囔|开口|"
    r"道|说|问|答|喊|叫")
_SPEECH_BAD_COMP = {
    "知道", "味道", "难道", "一道", "街道", "通道", "报道", "频道",
    "人道", "天道", "大道", "正道", "霸道", "门道", "地道", "车道",
    "听说", "虽说", "小说", "传说", "据说", "学说", "解说", "劝说"}
_SPEECH_NEG_RE = re.compile(r"[不没别]")


def _attr_plain(x):
    s = str(x or "")
    return (bool(s) and s not in (UNK, "系统")
            and not s.startswith("龙套") and not s.startswith("众"))


def _attr_same(a, b):
    a, b = str(a or ""), str(b or "")
    return a == b or (bool(a) and bool(b) and (a in b or b in a))


def _attr_cast_names(cast):
    """plain 角色名 → 规范名；带点/间隔号的全名额外登记第一段短名。"""
    mp = {}
    for e in cast or []:
        n = str(e.get("name") or "")
        if not _attr_plain(n) or n in role_rules._IDENT or n == "高等精灵":
            continue
        mp[n] = n
        if "." in n or "·" in n:
            short = re.split(r"[.·]", n)[0]
            if len(short) >= 2:
                mp.setdefault(short, n)
    return mp


_ATTR_TITLE_SUF = ("红衣大主教", "大主教", "执政官", "大祭司", "伯爵", "公爵",
                   "子爵", "男爵", "侯爵", "亲王", "王子", "公主", "王后",
                   "女王", "国王", "皇帝", "首相", "主教", "祭司", "管家",
                   "侍者", "骑士", "法师", "将军", "元帅", "族长", "长老",
                   "老板", "队长", "团长")
_ATTR_TITLE_HON = ("大人", "陛下", "殿下", "阁下", "少爷", "小姐", "先生",
                   "女士", "老师", "夫人")


def _attr_title_mp(mp, paras):
    """泛称头衔（伯爵大人/国王陛下）→ 本章具名角色；逐段给出别名表。

    用户 12-16 规则：泛称身份词按场景/上下文归属消歧（「苏赛塔尼的国王」
    就是苏赛塔尼国王）。只绑定唯一候选，或正文最近一处明确提到的持有者；
    多个候选且无明确近证时不猜。返回与 paras 对齐的 {别名: 规范名} 列表。
    """
    groups = {}
    for n in sorted(set(mp.values())):
        for suf in _ATTR_TITLE_SUF:
            if n.endswith(suf) and len(n) - len(suf) >= 2:
                groups.setdefault(suf, []).append(n)
                break
    active = {s: (v[0] if len(v) == 1 else None) for s, v in groups.items()}
    out = []
    for p in paras:
        t = p.get("clean") or p.get("text") or ""
        for s, v in groups.items():
            if len(v) == 1:
                continue
            hits = [c for c in v if c[:-len(s)] in t or c in t]
            if len(hits) == 1:
                active[s] = hits[0]
            elif len(hits) > 1:
                active[s] = None
        am = {}
        for s, c in active.items():
            if not c:
                continue
            am[s] = c
            for h in _ATTR_TITLE_HON:
                am[s + h] = c
        out.append(am)
    return out


def _attr_head_subject(cl, nlist):
    s = cl.strip()
    for n in nlist:
        if s.startswith(n) and role_rules.subject_strict(cl, nlist) == n:
            return n
    return None


def _attr_has_speech(cl, m):
    v = m.group(0)
    pre = cl[max(0, m.start() - 2):m.start()]
    if _SPEECH_NEG_RE.search(pre[-1:]):
        return False
    if v == "道" and pre.endswith("知"):
        return False
    if v == "说" and pre.endswith(("也就", "再", "也", "听", "虽", "据", "小", "传", "学", "解", "劝")):
        return False
    if v == "建议" and pre.endswith(("的", "个", "项", "些")):
        return False
    if len(v) == 1 and (pre[-1:] + v) in _SPEECH_BAD_COMP:
        return False
    tail = cl[m.end():]
    if v == "说":
        if tail.startswith("的"):
            return False
        if tail[:1] in ("着", "了"):
            tail = tail[1:]
        if tail.startswith(("出了", "出声", "出口", "出了声", "出了口")):
            return True
        return tail == "" or tail[0] in "，。！？：、”"
    if len(v) == 1:
        if tail[:1] in ("着", "了"):
            tail = tail[1:]
        if v in ("喊", "叫") and tail.startswith(("出了声", "出口")):
            return True
        return tail == "" or tail[0] in "，。！？：、”"
    return True


_ATTR_THOUGHT_RE = re.compile(
    r"(?:心中|心里|内心|暗自|暗暗|心底|暗道|心想)[^，。]{0,4}$")


def _attr_speech_ok(narr, m):
    """排除内心想法（心中/暗自…）与「叫喊」名词化。"""
    pre = narr[max(0, m.start() - 8):m.start()]
    if _ATTR_THOUGHT_RE.search(pre):
        return False
    if m.group(0) in ("喊", "叫") and pre.endswith("叫"):
        return False
    return True


def _attr_narr_speaker(narr, mp):
    """叙述句里用主语 + 说话动词定出说话人；冒号结尾视为引出下一句，跳过。"""
    if narr.rstrip().endswith(("：", ":")):
        return ""
    nlist = sorted(mp.keys(), key=len, reverse=True)
    last = None
    for cl in role_rules.clauses(narr):
        s = cl.strip()
        if not s:
            continue
        nm = _attr_head_subject(cl, nlist)
        if nm:
            last = nm
        for m in _SPEECH_VERB_RE.finditer(s):
            if not _attr_has_speech(s, m):
                continue
            if not _attr_speech_ok(s, m):
                continue
            who = nm or last
            if who:
                return mp.get(who, "")
    return ""


_ATTR_SOUND_RX = re.compile(
    r"嗓音|声音|声线|传出|响起|开口|惊呼|惨叫|笑声|怒吼|叹息|叹气|咳嗽|"
    r"话音|语气|出声")
_ATTR_SOUND_LOC = re.compile(r"的(?:身旁|身边|旁边|周围|面前|身后)")


def _attr_narr_sound_speaker(narr, mp):
    """后叙没有说话动词、但句首主语 + 嗓音/声音来源：如「伊尔文……传出……嗓音」。"""
    if narr.rstrip().endswith(("：", ":")):
        return ""
    s = narr.strip()
    if not _ATTR_SOUND_RX.search(s):
        return ""
    nlist = sorted(mp.keys(), key=len, reverse=True)
    for cl in role_rules.clauses(s):
        nm = _attr_head_subject(cl, nlist)
        if nm:
            # 「德亚的身旁传来…声音」是方位不是说话人
            if _ATTR_SOUND_LOC.search(cl):
                continue
            # 「德亚没有出声」「还没出声」是否定，不是发声
            if _ATTR_SOUND_RX.search(cl) and all(
                    re.search(r"[不没未无别]",
                              cl[max(0, m.start() - 2):m.start()])
                    for m in _ATTR_SOUND_RX.finditer(cl)):
                continue
            return mp.get(nm, "")
    return ""


_E1_Q_RE = re.compile(r"[？?][”\"」』]?$")
_E1_BARE_RE = re.compile(r"[“”\"「」『』…．.。！？!?~～—－\-\s　，,、；;：:]")
_LET_OUT_RE = re.compile(r"让([一-龥]{2,5}?)(?:发出了|发出)")
# 12-20 后叙无动词交替归属：只对「没被任何规则判死」的弱来源生效。
_F5_WEAK_SRC = ("", "未定", "接续", "交叉建议", "回合推断", "拟声", "龙套")
# 后叙里出现这些词说明写的是 X 的内心活动，不是 X 在同别人说话。
_INNER_WORDS = ("暗道", "心想", "心中", "内心", "暗笑", "心下", "心里",
                "想了想", "想起", "想到", "思索", "琢磨", "默念", "回忆")


def _attr_in_text(sp, name):
    """name（或其全名第一段）是否出现在台词里。"""
    if not sp or not name:
        return False
    if "." in name or "·" in name:
        if re.split(r"[.·]", name)[0] in sp:
            return True
    return name in sp


def _post_narration_attr(result, stats=None, paras_map=None):
    """对白单元后紧跟的叙述明确给出说话人时，覆盖该单元说话人。

    单元 = 一个 dialogue 块 + 紧跟的 speech_cont 块；只认句首主语 + 说话
    动词。返回改动块数。
    """
    paras_map = paras_map or {}
    total = 0
    for title, ch in (result or {}).items():
        paras = paras_map.get(title) or []
        if not paras:
            continue
        blocks = ch.get("blocks") or {}
        mp = _attr_cast_names(ch.get("cast"))
        if not mp:
            continue
        tmap = _attr_title_mp(mp, paras)
        alias_line = {p.get("line"): tmap[i] for i, p in enumerate(paras)
                      if p.get("line") is not None and tmap[i]}
        items = []
        for p in paras:
            if p.get("kind") == "blank":
                continue
            ln = p.get("line")
            items.append((p, blocks.get(str(ln)) if ln is not None else None))
        for i, (p, b) in enumerate(items):
            if not (b and b.get("kind") == "dialogue"
                    and p.get("kind") in ("dialogue", "mixed")):
                continue
            unit = [(p, b)]
            j = i + 1
            while j < len(items):
                q, bb = items[j]
                if bb and bb.get("kind") == "speech_cont" and q.get("kind") in ("speech_cont", "mixed"):
                    unit.append((q, bb))
                    j += 1
                else:
                    break
            if j >= len(items):
                continue
            q2, _b2 = items[j]
            if q2.get("kind") == "system":
                # 12-20 对白后紧跟「【你使用了…】」系统面板：施法者即主角
                stxt = (q2.get("clean") or q2.get("text") or "").strip()
                if stxt.startswith("【你使用"):
                    hero = ""
                    for e in (ch.get("cast") or []):
                        if ((e.get("level") or "") == "主角"
                                and _attr_plain(e.get("name"))):
                            hero = e.get("name")
                            break
                    if hero:
                        for _q, bb in unit:
                            if not _attr_same(bb.get("pred"), hero):
                                bb["pred"] = hero
                                bb["source"] = "系统归属"
                                total += 1
                continue
            if q2.get("kind") != "narration":
                continue
            narr = q2.get("clean") or q2.get("text") or ""
            mp2 = mp
            am = alias_line.get(q2.get("line"))
            if am:
                mp2 = dict(mp)
                for _k, _v in am.items():
                    mp2.setdefault(_k, _v)
            who = _attr_narr_speaker(narr, mp2)
            if not who:
                who = _attr_narr_sound_speaker(narr, mp2)
            if not who:
                # 12-20 「疼痛让X发出…」：X 在名册内才算（全书 4 例，2 例有增益）
                lm = _LET_OUT_RE.search(narr)
                if lm:
                    x = lm.group(1)
                    who = mp2.get(x, "")
                    if not who:
                        for k in sorted(mp2.keys(), key=len, reverse=True):
                            if x in k:
                                who = mp2[k]
                                break
            if not who:
                # 12-19 E1 回声问句：台词极短（去标点 ≤7 字）且以问号收尾，
                # 紧邻后叙句首具名 X 却无说话动词（「“大王子？”巴伦愕然的看向德亚」）
                # ——这个问句是 X 的反应，不是原说话人。离线全书 11 例全中 0 误伤。
                sp0 = (p.get("speech_text") or "").strip()
                if (sp0 and _E1_Q_RE.search(sp0)
                        and len(_E1_BARE_RE.sub("", sp0)) <= 7
                        and not narr.endswith(("：", ":"))):
                    nlist = sorted(mp2.keys(), key=len, reverse=True)
                    for cl in role_rules.clauses(narr):
                        nm = _attr_head_subject(_attr_strip_adv(cl), nlist)
                        if nm:
                            who2 = mp2.get(nm, "")
                            if (_attr_plain(who2)
                                    and not _attr_same(who2, b.get("pred"))):
                                who = who2
                        break   # 只看句首第一小句：时间/状语开头（“就在这时，…”）不算
            if not who:
                # 12-20 后叙无动词的交替归属（离线全书 gain 12 / harm 0）：
                # 这句是弱来源判的、上一句也是同一人、当前这个名字只在台词里
                # 被称呼/提起，后叙句首却点了另一个具名 X 且没有内心独白迹象
                # （“贵安，坎贝尔大人。”泰丽莎立刻抛下了德亚迎了上去）——
                # 说明台词是被称呼的人在应答，X 才是说话人。
                nb = b.get("pred")
                # 单元紧前的叙述句首主语就是当前人 → 前叙已经点明是他在说，
                # 后叙里的 X 只是别处的动作，不能反推（ch114 伊尔文授课）。
                pre_ok = True
                k = i - 1
                while k >= 0 and items[k][1] and items[k][1].get("kind") == "speech_cont":
                    k -= 1
                if k >= 0 and items[k][0].get("kind") == "narration":
                    pn = items[k][0].get("clean") or items[k][0].get("text") or ""
                    mp3 = dict(mp2)
                    am3 = alias_line.get(items[k][0].get("line"))
                    if am3:
                        for _k3, _v3 in am3.items():
                            mp3.setdefault(_k3, _v3)
                    for cl in role_rules.clauses(pn):
                        nm3 = _attr_head_subject(_attr_strip_adv(cl),
                                                 sorted(mp3.keys(), key=len, reverse=True))
                        if nm3 and _attr_same(mp3.get(nm3, ""), nb):
                            pre_ok = False
                        break
                if ((b.get("source") or "") in _F5_WEAK_SRC and nb and pre_ok):
                    prev_spk = ""
                    for k in range(i - 1, -1, -1):
                        pb = items[k][1]
                        if pb and pb.get("kind") in ("dialogue", "mixed"):
                            prev_spk = pb.get("pred") or ""
                            break
                    nlist = sorted(mp2.keys(), key=len, reverse=True)
                    # 紧邻上一段（含 mixed 引导语）已经提过 X → 这里是在接着
                    # 写 X 的动作，不是他在说话（ch132「让马坦惊呼道」后的
                    # 「马坦连忙低下头去」）。
                    pv_txt = ""
                    if i - 1 >= 0:
                        pv_txt = (items[i - 1][0].get("clean")
                                  or items[i - 1][0].get("text") or "")
                    for cl in role_rules.clauses(narr):
                        nm = _attr_head_subject(_attr_strip_adv(cl), nlist)
                        if not nm:
                            break
                        x = mp2.get(nm, "")
                        sp0 = (p.get("speech_text") or "").strip()
                        nt = narr.lstrip()
                        if (_attr_plain(x)
                                and prev_spk and _attr_same(prev_spk, nb)
                                and not _attr_in_text(sp0, x)
                                and not (pv_txt and _attr_in_text(pv_txt, x))
                                and not nt.startswith(x + "的")
                                and "让" not in nt.split(x, 1)[-1][:6]
                                and not any(w in narr for w in _INNER_WORDS)):
                            who = x
                        break   # 只看句首第一小句，同 E1
            if not who:
                continue
            for _q, bb in unit:
                old = bb.get("pred")
                if _attr_plain(old) and not _attr_same(old, who):
                    bb["pred"] = who
                    bb["source"] = "后叙归属"
                    total += 1
        # 同段引导语：mixed 段冒号/逗号前最后一句叙述主语是泛称头衔
        # （「伯爵大人一咬牙，决定…：『好…』」），按别名表归属。
        if alias_line:
            for p, b in items:
                if not (b and b.get("kind") == "mixed" and p.get("kind") == "mixed"):
                    continue
                am = alias_line.get(p.get("line"))
                if not am:
                    continue
                sp = p.get("speech_text") or ""
                clean = p.get("clean") or p.get("text") or ""
                pos = clean.find(sp) if sp else -1
                before = clean[:pos] if pos >= 0 else ""
                if not before or not before.rstrip().endswith(("：", ":", "，", ",")):
                    continue
                nlist = sorted(am.keys(), key=len, reverse=True)
                who = ""
                for cl in role_rules.clauses(before):
                    nm = _attr_head_subject(cl, nlist)
                    if nm:
                        who = am.get(nm, "")
                if not who:
                    continue
                old = b.get("pred")
                if _attr_plain(old) and not _attr_same(old, who):
                    b["pred"] = who
                    b["source"] = "引导归属"
                    total += 1
    if stats is not None and total:
        stats["post_narr"] = stats.get("post_narr", 0) + total
    return total


def _pre_narration_attr(result, stats=None, paras_map=None):
    """对白前紧邻叙述以冒号引出时，用别名主语归属（「国王陛下…问道：」）。"""
    paras_map = paras_map or {}
    total = 0
    for title, ch in (result or {}).items():
        paras = paras_map.get(title) or []
        if not paras:
            continue
        blocks = ch.get("blocks") or {}
        mp = _attr_cast_names(ch.get("cast"))
        if not mp:
            continue
        tmap = _attr_title_mp(mp, paras)
        alias_line = {p.get("line"): tmap[i] for i, p in enumerate(paras)
                      if p.get("line") is not None and tmap[i]}
        items = []
        for p in paras:
            if p.get("kind") == "blank":
                continue
            ln = p.get("line")
            items.append((p, blocks.get(str(ln)) if ln is not None else None))
        for i, (p, b) in enumerate(items):
            if not (b and b.get("kind") == "dialogue"
                    and p.get("kind") == "dialogue"):
                continue
            if i == 0:
                continue
            prev, _pb = items[i - 1]
            if prev.get("kind") != "narration":
                continue
            narr = (prev.get("clean") or prev.get("text") or "").strip()
            if not narr.endswith(("：", ":")):
                continue
            am = alias_line.get(prev.get("line"))
            if not am:
                continue
            body = narr.rstrip("：:")
            if _attr_narr_speaker(body, mp):
                continue
            mp2 = dict(mp)
            for _k, _v in am.items():
                mp2.setdefault(_k, _v)
            who = _attr_narr_speaker(body, mp2)
            if not who:
                who = _attr_narr_sound_speaker(body, mp2)
            if not who:
                continue
            unit = [(p, b)]
            j = i + 1
            while j < len(items):
                q, bb = items[j]
                if (bb and bb.get("kind") == "speech_cont"
                        and q.get("kind") in ("speech_cont", "mixed")):
                    unit.append((q, bb))
                    j += 1
                else:
                    break
            for _q, bb in unit:
                old = bb.get("pred")
                if _attr_plain(old) and not _attr_same(old, who):
                    bb["pred"] = who
                    bb["source"] = "前叙归属"
                    total += 1
    if stats is not None and total:
        stats["pre_narr"] = stats.get("pre_narr", 0) + total
    return total


_VOC_HON = ("大人", "陛下", "殿下", "少爷", "小姐", "老师", "先生", "女士", "阁下")


def _attr_is_vocative(sp, pred):
    """pred（或全名第一段）在台词里带后置敬称/逗号称呼 = 呼语，不是说话人。"""
    forms = [pred]
    if "." in pred or "·" in pred:
        forms.append(re.split(r"[.·]", pred)[0])
    for fm in forms:
        if not fm:
            continue
        for m in re.finditer(re.escape(fm), sp):
            tail = sp[m.end():]
            if tail[:2] in _VOC_HON or tail[:1] in ("，", "！", "？", "、", "啊", "呀"):
                return True
    return False


def _vocative_attr(result, stats=None, paras_map=None):
    """说话人 pred 在台词里是在称呼别人时，用同段/下一句叙述主语替换。"""
    paras_map = paras_map or {}
    total = 0
    for title, ch in (result or {}).items():
        paras = paras_map.get(title) or []
        if not paras:
            continue
        blocks = ch.get("blocks") or {}
        mp = _attr_cast_names(ch.get("cast"))
        if not mp:
            continue
        nlist = sorted(mp.keys(), key=len, reverse=True)
        tmap = _attr_title_mp(mp, paras)
        alias_line = {p.get("line"): tmap[i] for i, p in enumerate(paras)
                      if p.get("line") is not None and tmap[i]}
        items = []
        for p in paras:
            if p.get("kind") == "blank":
                continue
            ln = p.get("line")
            items.append((p, blocks.get(str(ln)) if ln is not None else None))
        for i, (p, b) in enumerate(items):
            if not (b and b.get("kind") in ("dialogue", "mixed", "speech_cont")):
                continue
            old = str(b.get("pred") or "")
            if not _attr_plain(old):
                continue
            sp = p.get("speech_text") or ""
            if not sp or not _attr_is_vocative(sp, old):
                continue
            if "我叫" in sp or "叫我" in sp:
                continue
            cand = None
            clean = p.get("clean") or p.get("text") or ""
            if p.get("kind") == "mixed":
                pos = clean.find(sp)
                before = clean[:pos] if pos >= 0 else clean
                cand = _attr_head_subject(before, nlist) or _attr_narr_speaker(before, mp)
            if not cand:
                j = i + 1
                while (j < len(items) and items[j][1]
                       and items[j][1].get("kind") == "speech_cont"):
                    j += 1
                while j < len(items):
                    q2, _b2 = items[j]
                    if q2.get("kind") != "narration":
                        break
                    narr = q2.get("clean") or q2.get("text") or ""
                    am = alias_line.get(q2.get("line")) or {}
                    mp2 = dict(mp)
                    for _k, _v in am.items():
                        mp2.setdefault(_k, _v)
                    nlist2 = sorted(mp2.keys(), key=len, reverse=True)
                    nm = _attr_head_subject(narr, nlist) or \
                        _attr_head_subject(narr, nlist2)
                    if nm:
                        cand = mp2.get(nm, "")
                        if cand:
                            break
                    j += 1
            if cand and _attr_plain(cand) and not _attr_same(old, cand):
                b["pred"] = cand
                b["source"] = "呼语修正"
                total += 1
    if stats is not None and total:
        stats["voc_chg"] = stats.get("voc_chg", 0) + total
    return total


_MULTI_V_PRE = re.compile(
    r"([一-鿿.]{2,6}?)(?:和|与|跟|、)([一-鿿.]{2,6}?)(?:两人|二人|他们|她们)?"
    r"(?:异口同声|齐声|同声|不约而同|同时|一同|一起)(?:地)?(?:说|道|喊|叫)")
_MULTI_PAREN = re.compile(r"([一-鿿.]{2,6})（([一-鿿.]{2,6})）")
_MULTI_PAIR = re.compile(
    r"([一-鿿.]{2,6}?)(?:与|和)([一-鿿.]{2,4}?)(?:姐妹|兄弟|兄妹|姐弟|双胞胎)")
_MULTI_WE = re.compile(r"我们(?:两人|二人|俩|两个|姐妹|兄弟)")
_MULTI_TWO = re.compile(r"两位|两人|二人|姐妹俩|双胞胎")
_MULTI_BAD = ("王女", "王子", "公主", "陛下", "大人", "殿下", "公爵", "伯爵",
              "子爵", "男爵", "侯爵", "先生", "小姐", "大人", "女巫", "法师",
              "骑士", "士兵", "国王", "王后", "首相", "长老", "族长")


def _attr_multi_speaker(result, stats=None, paras_map=None):
    """多人齐说：导语「X和Y异口同声道：」/ 同段「X（Y）」/ 同章搭档
    「X与Y姐妹」+ 后叙「两位…」时，在块上加 co_speakers（其余说话人）。
    只追加字段，不动 pred 语义（pred 仍是第一人，交替链/统计/计分不受影响）。
    """
    paras_map = paras_map or {}
    total = 0
    for title, ch in (result or {}).items():
        paras = paras_map.get(title) or []
        if not paras:
            continue
        blocks = ch.get("blocks") or {}
        mp = _attr_cast_names(ch.get("cast"))
        if not mp:
            continue
        items = [(p, blocks.get(str(p.get("line"))) if p.get("line") is not None else None)
                 for p in paras if p.get("kind") != "blank"]
        pairs = {}
        # A: 导语多人短语 + B: 台词括注 / 叙述搭档句
        for i, (p, b) in enumerate(items):
            clean = p.get("clean") or p.get("text") or ""
            sp = p.get("speech_text") or ""
            for m in _MULTI_V_PRE.finditer(clean):
                a, c = m.group(1), m.group(2)
                if len(a) >= 2 and a in mp and c in mp and a != c:
                    pairs.setdefault(c, a)
                    pairs.setdefault(a, c)
                    if b and b.get("kind") in ("dialogue", "mixed"):
                        if _multi_mark(b, a if _attr_same(b.get("pred"), a)
                                       or not _attr_same(b.get("pred"), c) else c, a, c):
                            total += 1
            if p.get("kind") in ("dialogue", "mixed") and sp:
                for m in _MULTI_PAREN.finditer(sp):
                    a, c = m.group(1), m.group(2)
                    if a in mp and len(c) <= 4 and not any(w in c for w in _MULTI_BAD):
                        pairs.setdefault(c, a)
                        pairs.setdefault(a, c)
                        if b:
                            if _multi_mark(b, a, a, c):
                                total += 1
            for m in _MULTI_PAIR.finditer(clean):
                a, c = m.group(1), m.group(2)
                if a in mp and len(c) == 2 and not any(w in c for w in _MULTI_BAD):
                    pairs.setdefault(c, a)
                    pairs.setdefault(a, c)
        if not pairs:
            continue
        for i, (p, b) in enumerate(items):
            if not (b and b.get("kind") in ("dialogue", "mixed")):
                continue
            pred = str(b.get("pred") or "")
            other = pairs.get(pred)
            if not other or _attr_same(pred, other):
                continue
            if b.get("co_speakers"):
                continue
            unit_sp = [p.get("speech_text") or ""]
            j = i + 1
            while j < len(items) and items[j][1] and \
                    items[j][1].get("kind") == "speech_cont":
                unit_sp.append(items[j][0].get("speech_text") or "")
                j += 1
            joined = "".join(unit_sp)
            narr = ""
            if j < len(items) and items[j][0].get("kind") == "narration":
                narr = items[j][0].get("clean") or items[j][0].get("text") or ""
            trg = (_MULTI_PAREN.search(joined) or _MULTI_WE.search(joined)
                   or (_MULTI_TWO.search(narr) if narr else None))
            if not trg:
                continue
            if _multi_mark(b, pred, pred, other):
                total += 1
        # 把多人其它人补进 cast（带性别，供渲染前缀用）
        for nm in pairs:
            if nm and nm not in {e.get("name") for e in (ch.get("cast") or [])}:
                ent = {"name": nm, "cv": "", "gender": "", "lines": "",
                       "desc": "多人齐说补位", "level": "次要配角", "is_extra": False}
                try:
                    import role_gender as RG
                    g = RG.name_rule(nm) or RG.name_hint(nm)
                    if g in ("男", "女"):
                        ent["gender"] = g
                except Exception:
                    pass
                ch.setdefault("cast", []).append(ent)
    if stats is not None and total:
        stats["multi_spk"] = stats.get("multi_spk", 0) + total
    return total


def _multi_mark(b, pred, a, c):
    """在块上追加 co_speakers（说话人之外的另一个人）；有新增返回 True。"""
    other = c if _attr_same(pred, a) else a
    if _attr_same(pred, other):
        return False
    cs = b.setdefault("co_speakers", [])
    if other not in cs:
        cs.append(other)
        return True
    return False


_ROLE_W = ("二王子", "大王子", "三王子", "四王子", "五王子", "王子",
           "王后", "王妃", "皇后", "侍者", "侍女", "年轻贵族")
_ROLE_RX = re.compile("|".join(re.escape(w) for w in
                               sorted(_ROLE_W, key=len, reverse=True)))
_ROLE_DIRECT = re.compile(
    r"^(?:在)?(?:他|她|他们|众人|身旁|身边|一旁|不远处|身后|身前|面前|"
    r"旁边|吧台后|吧台前|门口|门外|门旁|屋中|屋里|台上|台下|对面)?"
    r"(?:的|后面|旁边)?(?:的)?(" + _ROLE_RX.pattern + r")")
_ROLE_YOU = re.compile(r"^有[^，。]{0,12}?的(" + _ROLE_RX.pattern + r")")
_ATTR_ADV = ("但是", "随后", "于是", "这时", "此时", "此刻", "紧接着", "紧跟着",
             "很快的", "很快", "然后", "接着", "同时", "不过")


def _attr_strip_adv(s):
    s = s.strip().lstrip("　 ")
    for a in _ATTR_ADV:
        if s.startswith(a):
            return s[len(a):]
    return s


def _attr_role_head(cl):
    """句首（含「…的」定语后）的缺册身份主语：身旁的侍者 / 而王后…"""
    s = _attr_strip_adv(cl)
    if not s:
        return None
    m = _ROLE_DIRECT.match(s)
    if m:
        pre = s[:m.start(1)]
        if not pre or pre.endswith("的") or pre in ("在", "他", "她", "他们", "众人"):
            if s[m.end():m.end() + 1] in ("的", "之"):
                return None
            return m.group(1).rstrip("们")
    m = _ROLE_YOU.match(s)
    if m:
        return m.group(1).rstrip("们")
    return None


def _attr_speaker_has_verb(cl, rx=None):
    for m in (rx or _SPEECH_VERB_RE).finditer(cl):
        if _attr_has_speech(cl, m) and _attr_speech_ok(cl, m):
            return True
    return False


def _attr_role_attribution(narr, mp, nlist=None):
    """窄口径：只认句首身份词/具名主语 + 说话动词定说话人。"""
    if nlist is None:
        nlist = sorted(mp.keys(), key=len, reverse=True)
    last = None
    for cl in role_rules.clauses(narr):
        s = cl.strip()
        if not s:
            continue
        who = None
        if nlist:
            nm = _attr_head_subject(_attr_strip_adv(cl), nlist)
            if nm:
                who = mp.get(nm, nm)
        if who:
            last = who
            if _attr_speaker_has_verb(s):
                return who
            continue
        role = _attr_role_head(cl)
        if role:
            has_named = any(n and n in s for n in nlist)
            if not has_named:
                last = role
                if _attr_speaker_has_verb(s):
                    return role
                continue
        if _attr_speaker_has_verb(s) and last:
            return last
    return None


def _attr_prev_narr_subject(paras, idx, mp, nlist):
    """紧邻前一段叙述（跳过 blank，遇对白即停）的句首主语。"""
    j = idx - 1
    while j >= 0 and paras[j].get("kind") == "blank":
        j -= 1
    if j < 0:
        return None
    p = paras[j]
    if p.get("kind") not in ("narration", "mixed"):
        return None
    t = p.get("clean") or p.get("text") or ""
    if p.get("kind") == "mixed":
        t = re.split(r"[“「\"]", t, maxsplit=1)[0]
    for cl in role_rules.clauses(t):
        nm = _attr_head_subject(_attr_strip_adv(cl), nlist)
        if nm:
            return mp.get(nm, nm)
        role = _attr_role_head(cl)
        if role:
            return role
        break
    return None


def _attr_add_cast(ch, name):
    have = {e.get("name") for e in (ch.get("cast") or [])}
    if name in have:
        return
    ch.setdefault("cast", []).append(
        {"name": name, "cv": "", "gender": "", "lines": "",
         "desc": "规则归属补位", "level": "龙套", "is_extra": True})


def _role_narration_attr(result, stats=None, paras_map=None):
    """身份/代词引导归属：mixed 段（听见她/他、王后…道、他…道回指上段）
    与对白前叙冒号句、后叙（含缺册身份主语）的窄口径归属。"""
    paras_map = paras_map or {}
    total = 0
    for title, ch in (result or {}).items():
        paras = paras_map.get(title) or []
        if not paras:
            continue
        blocks = ch.get("blocks") or {}
        mp = _attr_cast_names(ch.get("cast"))
        if not mp:
            continue
        nlist = sorted(mp.keys(), key=len, reverse=True)
        for idx, p in enumerate(paras):
            ln = p.get("line")
            b = blocks.get(str(ln)) if ln is not None else None
            if not b or b.get("kind") not in ("dialogue", "mixed"):
                continue
            kind = p.get("kind")
            who = None
            tag = ""
            if kind == "mixed":
                clean = p.get("clean") or p.get("text") or ""
                before = re.split(r"[“「\"]", clean, maxsplit=1)[0]
                m = re.search(r"(?:听见|听到|只听|又听)(她|他)", before)
                if m and _attr_speaker_has_verb(before):
                    prev_subj = _attr_prev_narr_subject(paras, idx, mp, nlist)
                    main = None
                    for cl in role_rules.clauses(before.split(m.group(0))[0]):
                        nm = _attr_head_subject(cl, nlist)
                        if nm:
                            main = mp.get(nm, nm)
                    if prev_subj and prev_subj != main:
                        who, tag = prev_subj, "mixed"
                if not who:
                    w2 = _attr_role_attribution(before, mp, nlist)
                    if w2 and w2 not in mp:
                        who, tag = w2, "mixed"
                if not who and re.match(
                        r"^(?:这一[次回]|这次|随后|然后|这时)?[他她]",
                        _attr_strip_adv(before)):
                    if _attr_speaker_has_verb(before):
                        prev_subj = _attr_prev_narr_subject(paras, idx, mp, nlist)
                        if prev_subj and prev_subj not in mp and \
                                _ROLE_RX.fullmatch(prev_subj):
                            who, tag = prev_subj, "mixed"
            elif kind == "dialogue":
                if idx > 0 and paras[idx - 1].get("kind") == "narration":
                    prev = paras[idx - 1]
                    narr = (prev.get("clean") or prev.get("text") or "").strip()
                    if narr.endswith(("：", ":")):
                        w2 = _attr_role_attribution(narr.rstrip("：:"), {})
                        if w2:
                            who, tag = w2, "pre"
                if not who:
                    j = idx + 1
                    while j < len(paras) and paras[j].get("kind") == "speech_cont":
                        j += 1
                    if j < len(paras) and paras[j].get("kind") == "narration":
                        narr = (paras[j].get("clean") or paras[j].get("text") or "").strip()
                        if narr and not narr.endswith(("：", ":")):
                            w2 = _attr_narr_speaker(narr, mp)
                            if not w2:
                                w2 = _attr_narr_sound_speaker(narr, mp)
                            if w2:
                                who, tag = w2, "post"
                            else:
                                w3 = _attr_role_attribution(narr, {})
                                if w3:
                                    who, tag = w3, "post"
            if not who:
                continue
            old = b.get("pred")
            if _attr_same(old, who):
                continue
            b["pred"] = who
            b["source"] = ("引导归属" if tag == "mixed" else
                           ("前叙归属" if tag == "pre" else "后叙归属"))
            total += 1
            if who not in mp:
                _attr_add_cast(ch, who)
            # 同步本根块紧随的 speech_cont（只同步本次改动的根块）
            j = idx + 1
            while j < len(paras):
                q = paras[j]
                if q.get("kind") != "speech_cont":
                    break
                qb = blocks.get(str(q.get("line"))) if q.get("line") is not None else None
                if qb and qb.get("kind") == "speech_cont":
                    if qb.get("source") in ("延续", "未定", "规则") and \
                            not _attr_same(qb.get("pred"), who):
                        qb["pred"] = who
                        qb["source"] = "延续"
                        total += 1
                j += 1
    if stats is not None and total:
        stats["role_narr"] = stats.get("role_narr", 0) + total
    return total


_UNIT_STRONG = ("后叙归属", "前叙归属", "引导归属", "呼语修正", "规则")


def _sync_unit_strong(result, stats=None, paras_map=None):
    """单元内 speech_cont 已有强归属而根块仍是别人时，以强归属为准同步。

    窄口径：只处理 dialogue 根块 + 紧随 speech_cont 单元；根块本身是强归属
    或拟声时不动。呼语修正/后叙等有时只改中了 speech_cont、漏掉根块，
    同一段引号被拆成两个人。返回改动块数。
    """
    paras_map = paras_map or {}
    total = 0
    for title, ch in (result or {}).items():
        paras = paras_map.get(title) or []
        if not paras:
            continue
        blocks = ch.get("blocks") or {}
        items = []
        for p in paras:
            if p.get("kind") == "blank":
                continue
            ln = p.get("line")
            items.append((p, blocks.get(str(ln)) if ln is not None else None))
        i = 0
        while i < len(items):
            p, b = items[i]
            if not (b and b.get("kind") == "dialogue"
                    and p.get("kind") == "dialogue"):
                i += 1
                continue
            if b.get("source") in _UNIT_STRONG or b.get("source") == "拟声":
                i += 1
                continue
            conts = []
            j = i + 1
            while (j < len(items) and items[j][1]
                   and items[j][1].get("kind") == "speech_cont"):
                conts.append(items[j])
                j += 1
            sc = [(q, bb) for q, bb in conts
                  if bb.get("source") in _UNIT_STRONG and bb.get("pred")]
            if sc:
                who = sc[-1][1].get("pred")
                if who and not _attr_same(who, b.get("pred")):
                    b["pred"] = who
                    b["source"] = "延续同步"
                    total += 1
                    for q, bb in conts:
                        if bb.get("source") in _UNIT_STRONG:
                            continue
                        if not _attr_same(bb.get("pred"), who):
                            bb["pred"] = who
                            bb["source"] = "延续"
                            total += 1
            i = j if j > i else i + 1
    if stats is not None and total:
        stats["unit_sync"] = stats.get("unit_sync", 0) + total
    return total


def _scene_break(paras, lo, hi, names, who):
    """(lo, hi) 行之间是否有场景切换证据：别人名字或“多人/争吵”等信号。"""
    for p in paras or ():
        ln = p.get("line") or 0
        if not (lo < ln < hi):
            continue
        if (p.get("kind") or "") in ("dialogue", "mixed", "inner", "speech_cont"):
            continue
        t = p.get("clean") or p.get("text") or ""
        if _PN_OTHER_PEOPLE.search(t):
            return True
        for n in names or ():
            if n and n != who and n in t:
                return True
    return False
    return False


_CROWD_PARTS = None


def _crowd_parts():
    """严判据词表：(未具名主体, 说话动词, 死亡反证)。role_terms.json 优先。"""
    global _CROWD_PARTS
    if _CROWD_PARTS is None:
        try:
            import role_terms as RT
            subj, verb, dead = RT.crowd_parts()
        except Exception:
            subj = ("一人", "两人", "三人", "数人", "数个", "一队人", "一群",
                    "几个", "其中一人", "有人", "对方", "人群", "众人")
            verb = ("说道", "问道", "答道", "喊道", "叫道", "应道", "吼道",
                    "说", "问", "喊", "叫", "吼", "应", "答", "传来", "话语")
            dead = ("生前", "临死", "遗言", "咽气", "断气", "最后一条信息")
        _CROWD_PARTS = (tuple(subj or ()), tuple(verb or ()), tuple(dead or ()))
    return _CROWD_PARTS


def _next_body(paras, i, count=2):
    """对白后第 1..count 个正文段（跳过 blank 空行）。"""
    out = []
    for j in range(i + 1, len(paras or ())):
        q = paras[j] or {}
        if not (q.get("clean") or q.get("text") or "").strip():
            continue
        out.append(q)
        if len(out) >= count:
            break
    return out


_ANAPH_HEAD = ("说着", "说完", "接着", "随即", "然后", "便", "跟着", "于是")


def _crowd_tail_unnamed(paras, i, names, count=2, who=None):
    """S1：本句没有明确归属，紧跟的叙述点明了一拨「没名字的人」在说。

    条件（全部满足）：引导语为空；后第一段是叙述且含未具名主体+说话动词；
    不含本章任何角色名、也不含**正在继承的那个说话人**（出现名字=归属明确，
    不能动）；不以「说着/说完/便」这类承前省略开头；后第二段不是对白
    （否则那段叙述可能是下一句的铺垫）。
    12-14 修：`who` 必须一起查——本章名册经常是空的（发现层没给 cast），
    只看名册时「两人不再说话」会被当成一群人，把魏东的台词改判成龙套。
    """
    if _lead_text(paras[i] if i < len(paras) else {}).strip():
        return False
    subj, verb, _dead = _crowd_parts()
    nb = _next_body(paras, i, count)
    if not nb or nb[0].get("kind") not in _NARRATION_KINDS:
        return False
    t = txt(nb[0])
    if not (any(w in t for w in subj) and any(w in t for w in verb)):
        return False
    # 必须是**归属句式**，而且不能是否定式——只出现「说」字不算证据。
    if _CROWD_NEG_RX.search(t) or not _CROWD_ATTR_RX.search(t):
        return False
    if who and who in t:
        return False
    if any(n and n in t for n in (names or ())):
        return False
    if t.startswith(_ANAPH_HEAD):
        return False
    if len(nb) > 1 and nb[1].get("kind") == "dialogue":
        return False
    return True


# 「…都/纷纷/齐声…道：」：主谓一致且以说话动词收尾。中间不许夹逗号，
# 否则就是「…众人目光都望来，他又是道：」这种旁衬（说话人明确是「他」）。
_CROWD_LEAD_RX = re.compile(r"(都|纷纷|齐声|一起)[^，。；]{0,10}"
                            r"(道|说|喊|叫|应|答|吼)：?$")

# 真正的**归属句式**：「应了句」「说道：」「传来…话语」。12-14 实测：
# 只要「说」字出现就当真会误伤——「两人不再说话」「和他这么说话的人」
# 都是在描述、不是在归属（大灾变 3914、超忆神探 4313/4559 就是这么错的）。
_CROWD_ATTR_RX = re.compile(
    r"(道|说|问|喊|叫|吼|应|答)(了句|着|道|道：|：|:)"
    r"|传来[^。；]{0,24}(话语|声音|信息|消息)"
    r"|(都|纷纷|齐声|一起)[^，。；]{0,8}(应|答|道|说|喊)")
# 否定式不是归属：「两人不再说话」「没人应声」。
_CROWD_NEG_RX = re.compile(r"(不|没|未|无人|没人)[^，。；]{0,4}(说|出声|开口|应|答|吭声)")


def _crowd_lead_plural(paras, i, names):
    """S2：本句引导语自己写着「一拨人」在说（「各分队队长都立刻…应道：」）。"""
    p = paras[i] if i < len(paras) else {}
    lead = _lead_text(p).strip()
    if not lead or len(lead) > 80:
        return False
    if not _CROWD_LEAD_RX.search(lead):
        return False
    subj, _verb, _dead = _crowd_parts()
    if not any(w in lead for w in subj):
        return False
    return not any(n and n in lead for n in (names or ()))


def _crowd_dead_tail(paras, i, count=2):
    """S3：紧跟的叙述说这句是「生前/遗言」传来的——说话人已经不是活人。"""
    if _lead_text(paras[i] if i < len(paras) else {}).strip():
        return False
    _subj, _verb, dead = _crowd_parts()
    for q in _next_body(paras, i, count):
        t = txt(q)
        if any(w in t for w in dead):
            return True
    return False


def _crowd_line(paras, i, names=None, who=None):
    """这一句是不是「一拨没名字的人在说」。

    只读引号之外的归属文字与紧跟的叙述——台词正文里「我们/你们/大家」是在
    跟一群人说话，不是一群人在说，读进去会大面积误伤（12-14 实测：宽词表
    版本在超忆神探误伤 80 块实名，改成下面三条严判据后三本书都是零误伤）。
    `who` 是本来要继承的说话人：叙述里出现他就说明归属明确，不能改判。
    """
    if not paras or not (0 <= i < len(paras)):
        return False
    return (_crowd_tail_unnamed(paras, i, names, who=who)
            or _crowd_lead_plural(paras, i, names)
            or _crowd_dead_tail(paras, i))


def _lead_text(p):
    """一段的引导语：优先 action_text，没有就取引号前的部分。

    台词正文里被称呼的人（「X，你…」）不是说话人，判说话人只能看引导语。
    """
    p = p or {}
    s = p.get("action_text") or ""
    if not s:
        s = re.split(r"[“「\"]", p.get("clean") or p.get("text") or "", maxsplit=1)[0]
    return s


def pending_name(paras, i, back=16):
    """给判不出人的对白起一个待定角色名；证据不唯一时返回空串。

    ① 说话行自己写了是谁（「穿红衣的男人说道」）→ 直接用；
    ② 往前 back 段，最近的一段有描述性指称 → 用它；
       同一段里出现两个以上不同指称 → 分不清是谁，返回空（宁可留未定）；
    ③ 都没外貌 → 「地点 + 角色」拼场景名。

    back 放宽到 16（用户 12-10 P4）：作者常先铺几行环境描写，隔七八段才交代
    说话人。旧的 6 段够不到，对白只能留「未定」。放宽不改变判定强度——
    「一段两个指称就不猜」「太长就退场景」这些闸门都还在，窗口变长只是多看到
    一点原文，不会凭空造名字。
    """
    import role_alias as RAL

    p = paras[i] or {}
    act = p.get("action_text") or ""
    own = RAL.speech_mentions(act) or _pn_speech(act) or _pn_hair(act) or _pn_ident(act)
    if not own and (p.get("kind") or "") not in (
            "dialogue", "mixed", "inner", "speech_cont"):
        own = _pn_mentions(txt(p))
    if len(own) > 1:
        return ""
    if own:
        return _pn_short(own[0])

    texts = []
    for j in range(i - 1, max(-1, i - back - 1), -1):
        if j < 0:
            break
        t = txt(paras[j])
        if not t:
            continue
        if (paras[j].get("kind") or "") in (
                "dialogue", "mixed", "inner", "speech_cont"):
            texts.append(t)          # 对白里提到的人不是描写，只给场景用
            continue
        texts.append(t)
        got = _pn_mentions(t)
        if len(got) > 1:
            break                    # 一段里两个指称，分不清，退场景
        if got:
            n = _pn_short(got[0])
            if n:
                return n
            break                    # 太长，退回场景
    # 前文没有特征时，再往后看一段：作者常在后一句才交代「冒险者女性」。
    # 只看到第一段叙述；没有特征就停，不继续向更远处猜。
    for j in range(i + 1, min(len(paras), i + 4)):
        p = paras[j] or {}
        if (p.get("kind") or "") in ("dialogue", "mixed", "inner", "speech_cont"):
            continue
        t = txt(p)
        if not t:
            continue
        got = _pn_role_gender(t)
        if got:
            return got
        got = _pn_mentions(t)
        if len(got) > 1:
            break
        if got:
            n = _pn_short(got[0])
            if n:
                return n
            break
        scene = _pn_scene(t)
        if scene:
            return scene
        break
    return _pn_scene(" ".join(texts))


# 章首这些词说明人正在散场，别把上一章的人硬塞进本章候选。
_EXIT_RX = re.compile(
    r"离开|告辞|告退|退下|散去|走远|转身离去|消失在|只剩下|独自离开|送走了")
_CARRY_HEAD = 6          # 只看章首这几段有没有离场描写
_CARRY_LEVEL = ("主角", "主要配角")


def _carry_cast(found, prev, paras):
    """跨章在场延续：把上一章在场的主要角色补进本章候选。

    作者常连续几章只写「少年」「魔女小姐」「精灵先生」，真名隔几章才再提。
    本章文本里没有名字 ≠ 这个人不在场：第 20 章拉弥娅全程说话，原文一次都
    没写「拉弥娅」，`cast_for_chapter` 只认本章命中，本章候选只剩德亚和卡米尔，
    模型连选她的机会都没有，三句对白只好判未定（12-04）。

    只带主角与主要配角：龙套本来就多，带进来只会干扰判断；章首就在散场的
    章不补，避免把已经离场的人拉回来。
    """
    have = {e.get("name") for e in (found or [])}
    head, n = "", 0
    for p in paras or []:
        t = txt(p)
        if not t:
            continue
        head += t
        n += 1
        if n >= _CARRY_HEAD:
            break
    if _EXIT_RX.search(head):
        return found
    out = list(found or [])
    for e in prev or []:
        nm = (e or {}).get("name")
        if not nm or nm in have or nm == "系统":
            continue
        if ((e or {}).get("level") or "") not in _CARRY_LEVEL:
            continue
        out.append({"name": nm, "cv": "", "gender": "", "desc": "",
                    "lines": str(e.get("lines") or 0),
                    "level": e.get("level"), "is_extra": False, "carry": True})
        have.add(nm)
    return out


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
    # ⓪ 前向粘连词先切回真名（「德亚并」→「德亚」）：这类词是切词把虚词尾巴
    # 并进了名字，v10 实测 14+9+4 块被写成「德亚并/德亚也是/德亚当即」。
    # 只是**同一本书里已经有真名**时才合并；切不回去的一律不动。
    for n in names:
        base = _pn_glued(n, names)
        if base == n:
            continue
        if base in names:
            canon[n] = base
            continue
        # 「德亚」不在册、只有「德亚.卡文迪许」时按西式全名归一（同 ① 判据）
        full = [m for m in names if m.startswith(base) and _SEP_NAME.search(m)]
        if full:
            canon[n] = min(full, key=len)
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


def _deglue(result, stats):
    """把 pred/cast/cand 里的前向粘连词切回真名（「德亚并」→「德亚.卡文迪许」）。

    只在**同名去掉虚词尾后能对上已有写法**时合并：整本书里必须已经有人叫那个
    短名（或它的全形），否则原样保留。目标按「全书出现最多的那个写法」定——
    「德亚」有全形「德亚.卡文迪许」时归到全形，只有短名时归到短名。
    """
    cnt = {}
    for ch in (result.get("chapters") or result or {}).values():
        for b in (ch.get("blocks") or {}).values():
            for k in ("pred", "suggest"):
                n = str((b or {}).get(k) or "").strip()
                if n and n not in (UNK, "系统"):
                    cnt[n] = cnt.get(n, 0) + 1
    if not cnt:
        return
    names = set(cnt)
    fixed = {}
    for n in names:
        base = _pn_glued(n, names)
        if base == n:
            continue
        # 找 base 在册的写法：先看同名，再看全形（德亚 ⊂ 德亚.卡文迪许）
        tgt = ""
        if base in cnt:
            tgt = base
        else:
            full = [m for m in cnt if m.startswith(base)
                    and _SEP_NAME.search(m) and len(m) > len(base)]
            if full:
                tgt = max(full, key=lambda m: (cnt[m], -len(m)))
        if tgt:
            fixed[n] = tgt
    if not fixed:
        return
    n_fix = 0
    for ch in (result.get("chapters") or result or {}).values():
        cast = ch.get("cast") or []
        keep, seen = [], set()
        for e in cast:
            n = (e or {}).get("name")
            if n in fixed:
                e["name"] = fixed[n]
                n_fix += 1
                n = fixed[n]
            # 改名之后必须再去重一次：cast 的去重排在 resolve 里、本函数之前，
            # 「德亚并」改成「德亚.卡文迪许」会和已有的那一条撞成两条同名人
            # （第 20 章实测），角色表里就凭空多出一个角色。
            if n and n in seen:
                continue
            if n:
                seen.add(n)
            keep.append(e)
        ch["cast"] = keep
        for b in (ch.get("blocks") or {}).values():
            for k in ("pred", "suggest"):
                v = str((b or {}).get(k) or "").strip()
                if v in fixed:
                    b[k] = fixed[v]
                    n_fix += 1
            cd = (b or {}).get("cand") or []
            if cd:
                b["cand"] = [fixed.get(str(x), x) for x in cd]
    stats["deglue"] = n_fix
    return fixed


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


def _is_near_name(a, b):
    """一个是另一个的子串，即「全名/简称」关系（教宗 ⊂ 晨曦教宗）。

    只用于【其余】截断时保住成对关系，不参与归属判定本身。
    刻意不认「等长一字之差」：第1号/第2号、张三/张四 都只差一个字，
    但那是两个人——按那个口径会把整张名册当成同一人链一起拉回来。
    """
    if not a or not b or a == b:
        return False
    if min(len(a), len(b)) < 2:
        return False
    return a in b or b in a




def _batch(paras, names, lab, grp, info, freq, roster=None, desc_hint=None,
           mute=None, scene_people=None, scene_ix=None, ref_map=None):
    cand = _candidates(paras, names, lab, grp, freq, mute=mute,
                       scene_people=scene_people, scene_ix=scene_ix)
    # 场景内指称解析出的规范名（如专有称号 紫塔之主）补进候选，模型才选得到。
    if ref_map:
        for v in ref_map.values():
            vs = [v] if isinstance(v, str) else list(v or [])
            for x in vs:
                if x and x not in cand and x != UNK:
                    cand.append(x)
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
    # 全书名册已废（12-15，用户口径）。原实现把 41 个名字挤成【其余】一长串
    # 塞进每一批，理由是「防规则出错、给模型备选」。实际后果正好相反：模型
    # 面对「对方道：」时从 41 个人里挑最像的一个，挑到德亚——候选越多，错得
    # 越自信（章29 实测）。候选池现在只由【本场景参与者】给出。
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
    # 场景内指称解析（含临时双人绑定）：只在本场景生效，给模型理解叙述称呼用。
    try:
        import scene_ref as _SRB
        _bf = _SRB.scene_brief(ref_map or {})
        if _bf:
            L += _bf
    except Exception:
        pass
    L.append("【原文片段】（按原文顺序；标了名字的是已确定的，带编号的是待填）")
    L += ctx
    # 规则说明从 397 字压到约 330 字：① 规则 1、9 与 SYS 逐字重复（SYS 已说
    # "只从给定的在场角色里选，拿不准写「未定」"），已在开头合并成一条；
    # ② 规则 7 里的书内角色名（拉弥娅、德亚.卡文迪许）是具体作品的字面量，
    # 换成本书真实的候选名示例——既不把别的书的名字发给模型，也不再硬编码。
    # 规则顺序保持原编号语义，自测断言「规则段 < 400 字」仍然成立。
    L += ["", "请判断每个编号的对白是谁说的。规则：",
          "1. 看紧邻〔叙述〕里写谁的动作/神态；",
          "2. 对话交替，上一句是 A 就换人；",
          "3. 台词里被称呼的人（「X，你…」）不是说话人；",
          "4. 叙述常以身份/特征指人（如「精灵少年」），要对应到【在场角色】"
          "里的人名；对不上就照抄叙述里那个称呼，不要编造；",
          "5. 名单外的人名，只有叙述里明确写着他在说话时才能写，且用原文的字；"
          "本章名册里的其他人也可以写，但必须原文确实出现；",
          "6. 一律写名字（如「张三」「李四」），不写身份称呼（魔女、国王、伯爵）"
          "——那是类名，一本书里常有几个人；确实没名字才用身份称呼；",
          "7. 引号里只是物体/自然的声音（轰、咔嚓、嗖、砰）写「音效」；"
          "但 哈哈哈、啊——、嗯、…… 是人发出的，仍判给说话人；",
          # 补「真名+称呼同指」与「后叙主语优先」两条，解决候选里真名（伊尔文）
          # 和泛称（老师）并存时模型被最近主语/呼语带走（前 50 章 4B A/B +2 块）。
          "8. 同一人既有真名又有身份称呼时写真名；候选里的身份称呼与真名可能是同一人；",
          "9. 紧邻〔叙述〕的主语（尤其是对白后的后叙主语）优先于台词里被称呼的人；拿不准写「未定」；",
          # 原第 8 条「拿不准写未定、优先从在场角色里选」与 SYS 逐字重复
          # （SYS 已写「只从给定的在场角色里选，拿不准写「未定」」），
          # 删除不减少模型可见信息；省下 30 字/批（用户 12-10 降量）。
          '只输出一个 JSON 对象：键是编号，值是名字，如 {"1":"甲"}。不加解释、不换键名。']
    return cand, no2line, "\n".join(L)


def _turns(paras, blocks):
    """回合 = 连续对白块，中间最多夹 GAP 个非对白段。"""
    out, cur, gap = [], [], 0
    for i, p in enumerate(paras):
        b = blocks.get(i)
        # 拟声词不是对白（轰/咔嚓/嗖）：不参与回合交替。留在回合里会让整串
        # 「上一个人说的」错位一格——这一句本来就不是人在说。
        if i not in blocks or (b or {}).get("source") == "拟声":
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


def _alt(turn, blocks, names, prev=None, paras=None, scene_people=None):
    """交替推断：**场景内**恰好 2 人时，按对白来回把每一句都填上。

    有锚点（规则/模型已定的说话人）就从锚点向两边推；没有锚点时用
    「上一回合最后说话人」反推第一句。推出来的只是建议，页面显示给用户改。

    12-15 改（用户口径：对白按场景判断）：参与者表由调用方按**场景**给出
    （`_scene_people`），不再拿本章名册或「附近叙述里提到的人」补足。
    章29 实测：亚伯.杜瓦尔属于下一个场景，却因为「同在本章」被补进精灵
    对话的候选，交替一错整段跟着错。场景里凑不满 2 人就不交替——3 人以上
    本来就要靠引导语/代称判，强行交替只会把第三个人的台词并给前两位。
    """
    # 参与者以**本回合**为准：交替描述的是这一段来回，不是整场所有说过话的人。
    # 12-15 实测修正：先前把 scene_people 全部塞进来，一个场景里有三四段对话、
    # 三四个说话人时 len(people) != 2 立刻成立，`_alt` 整段放弃，190 块因此掉成
    # 龙套（A/B：83.69% → 82.85%）。场景只用来**排除**场景外的人，不负责凑人数。
    scene_set = None
    if scene_people is not None:
        scene_set = set(n for n in scene_people if n and n != UNK)
    people = []
    for i in turn:
        who = blocks[i]["pred"]
        if who == UNK:                       # 规则没判的用模型建议扩出「这一回合有谁」
            who = blocks[i]["suggest"]
        if not who or who == UNK or who in people:
            continue
        if scene_set is not None and who not in scene_set:
            continue                         # 不在这个场景的人，不参与本回合交替
        people.append(who)
    if len(people) < 2:
        # 凑不满两人时，用引导语里出现过的角色补足（不是只有「没有场景信息」才补）。
        # 12-16 修：场景表**只做排除，不负责凑人数**。原写法 `and scene_people is
        # None` 让「传了场景表」等于「禁掉兜底」，而场景表是从已判定的 pred 里
        # 收人的——此刻大量 pred 还是 UNK，表往往只有 0~1 人（实测 1051 次调用
        # 里空表 150 次、单人 223 次）。结果交替推断从「多数能推」变成「一律放弃」，
        # 前 50 章净丢 35 块（54.86% → 50.95%）。用户 12-16 口径：场景表只用于
        # 需要区分同一个身份词指不同人的场合，不能反过来影响其他规则。
        # 只看引导语/动作，不扫台词正文：台词里被称呼的人（「X，你…」）不是说话人。
        if paras:
            text = " ".join(_lead_text(paras[i]) if 0 <= i < len(paras) else ""
                            for i in turn)
        else:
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


def _adj_narr_name(paras, ix, names):
    """紧邻叙述段里的唯一主语（跳过 blank，只认紧跟的那一段）。

    12-13 实测（侵蚀游戏前 100 章，画本当真值）：642 条「真为具名·我落群演」
    里，366 条（57%）夹在裸对白中间，且前/后**紧邻叙述段**里就写着人名
    （「苟霍战战兢兢的站起身来…」→ `"终……终于停下来了吗？"`）。原来只按
    相邻对白接续，不看叙述里的人名，于是全落龙套。这里只取紧随其后的那一段
    叙述（不许跳过别的对白块，撞上对白即返回 None），命中率最高：
    unique_narr_wide 口径下 134 绑定 / 102 判对 / 0 误伤真群演。
    """
    if not paras or ix is None:
        return None, None
    for j in range(ix + 1, len(paras)):
        p = paras[j] or {}
        kind = p.get("kind")
        if kind == "blank":
            continue
        if kind not in _NARRATION_KINDS:
            return None, None
        t = p.get("clean") or p.get("text") or ""
        if not t.strip():
            return None, None
        # 多人同段由 unique_narr_wide 自己判：它按分句主语逐个收候选，收出两个
        # 以上就返回 None。这里不再另加「出现两人名就放弃」的粗筛——实测那样会
        # 误杀 53 条正确的（「苟霍看着连汐的背影」里连汐是宾语，说话人仍是苟霍）。
        return role_rules.unique_narr_wide("", t, names), p.get("line")
    return None, None


# ---------------------------------------------------------------------------
# 场景层（12-15，用户口径：「对白也是按照场景来判断」）
#
# 场景是第一层单位，章只是「场景+章节」双边界里的兜底边界：一个场景可以
# 跨章延续，但它一定是同一个场景。对白分配**先在场景内做**，场景里判不出
# 才回落龙套，绝不拿「本章名册」或「附近提到过的人」当候选池
# （章29 实测：亚伯.杜瓦尔在 2417 出场，属于下一个场景，却因为「在本章里」
# 被塞进精灵对话的候选池，模型只能从错的人里挑）。
# ---------------------------------------------------------------------------

_SPEECH_KINDS = ("dialogue", "mixed", "speech_cont", "inner")

# 代称：**指向**（场景内另一个人），不是弃权信号。原文用这些词写说话人时，
# 说话人一定是场景里那个「不是被称呼的人」的另一个；只有一个候选就判给他。
_ADDR_OTHER = ("对方", "这个家伙", "那家伙", "这家伙", "此人", "那人", "这个人",
               "那个人", "另一位", "彼方")
# 带名字的呼语前缀（「老东西你知道吗」这类不算，必须后面跟逗号/感叹）
_VOC_PUNCT = "，,！!：:"


def _scene_spans(paras):  # noqa: C901
    """本章的场景切分：[(起始行, 结束行, 序号)]，按行号升序。

    scene_map 已经把「往神殿的最高层走去」「数年」这类转变识别好了，
    但此前只用于给龙套编序号，对白分配完全没用它。这里把它接到判定层。

    **只认地点/时间边界，不认情绪边界**（12-15 实测修正）：
    scene_map 的转场有三类（place/time/mood），那是为**声景与配乐**做的判据——
    情绪一变就该换背景音乐。但情绪不是「人换了地方」：第 1 章 L100「犯人升起了
    希望」、L110「德亚泛起恐惧」都落在同一段伊尔文与德亚的对话中间。拿它当
    归属边界，一段连续对话就被劈成两截，每截里 `_scene_people` 都凑不满两个人，
    `_alt` 只能放弃 → 190 块掉成龙套（A/B 实测：合格 83.69% → 82.85%）。
    所以凡 kind == "mood" 的边界一律并进前一段。

    拿不到场景（模块缺失/单测旧数据）时返回空表，调用方退回原口径。
    """
    if not paras:
        return []
    try:
        import scene_map as SM
        scenes, _ = SM.detect(paras)
    except Exception:
        return []
    # 用户 12-15 再纠正（关键）：不能只看单句的「走/走去/离开」——
    # 「走了、走去，不代表他们还在路上；而是**下一句话的开头**，是否已经到了。
    #  如果是转身离开，下一句话是两个人边走边说，这就是在路上，场景还在延续；
    #  下一句话是两人到了目的地，那就是场景转换。
    #  所以只用走了、离开了等等来做单一判断不正确」。
    # 判据改为：**看边界后的第一句有没有到达证据**。
    plaus = _arrival_hint(paras)
    spans = []
    for s in scenes or ():
        try:
            lo, hi = int(s.get("start") or 0), int(s.get("end") or 0)
        except (TypeError, ValueError):
            continue
        if hi <= 0:
            continue
        merge = False
        if spans:
            if str(s.get("tkind") or "") == "mood":
                merge = True        # 情绪起伏不是换场（见上）
            elif not plaus.get(lo, False):
                merge = True        # 边界后没有「到了」的证据：还在路上，延续
            elif _speech_split(paras, spans[-1][1], lo):
                # 对白与它的归属叙述被切开：第 176 章 L20203「是谁？！」
                # 与 L20204「一声娇喝…一位…少女」就是被「来到」切开的。
                # 候选池随后只剩上一场的人，说话人只能落特征名（性别反了）。
                merge = True
        if merge:
            spans[-1] = (spans[-1][0], max(spans[-1][1], hi), spans[-1][2])
            continue
        spans.append((lo, hi, len(spans)))
    return spans


# 到达证据：下一句/紧邻句写明「已经到了」才算真的换场。
# 反面证据（还在路上）：边走边说、途中、路上、前往…的途中。
_ARRIVE_RX = re.compile(
    r"(?:来到|抵达|到达|进了|走进|走入|踏入|步入|跨入|闯入|跑进|冲进|潜入|"
    r"回到了|返回了|站在|坐落在|出现在|映入眼帘|眼前是|面前是|推开了?"
    r"[^，。；！？]{0,6}(?:门|入口|大门|房门))")
_ONROAD_RX = re.compile(
    r"(?:边走边|一边走|一路上|路上|途中|沿途|沿路|走来|走着|赶路|在去的路上|"
    r"(?:走|行|赶)了?[^，。；！？]{0,8}(?:分钟|刻钟|小时|天|日)|"
    r"穿过|经过|路过|绕过|前往)")
_ARRIVE_PRONOUN = re.compile(r"(?:他们|两人|几人|众人|一行人|我们|你|他|她)\s*(?:才|终于|已经)?到")

# 归属叙述里的发声动词：紧跟在对白后面、解释「是谁发出的声音」。
# 除标准说话动词外，还要认「娇喝/传来/发声/厉斥」这类原文常用写法。
_SPEECH_LEAD_RX = re.compile(
    r"(?:%s|传来|响起|发出|娇喝|喝斥|厉斥|斥责|厉声|怒喝|声音|嗓音)"
    % "|".join(re.split(r"\|", role_rules.SPEECH_VERB)))


def _arrival_hint(paras):
    """每个场景起点行 → 该处是否**有到达证据**（True=真的换场了）。

    刻意只看边界行与它后面紧邻的 2 段：到达是局部的叙述事实，跨太远就变成
    「后来他们到了」的追述，不再是这一处的换场。
    """
    out = {}
    if not paras:
        return out
    by_ln = {}
    for p in paras:
        by_ln[p.get("line")] = (p.get("clean") or p.get("text") or "")
    lines = sorted(by_ln)
    order = {ln: k for k, ln in enumerate(lines)}
    for ln in lines:
        t = by_ln.get(ln, "")
        # 本句：既有到达又有路上叙述时，以「路上」为准（边走边说仍是延续）
        if _ARRIVE_RX.search(t) and not _ONROAD_RX.search(t):
            out[ln] = True
            continue
        # 本句没写到达就看紧接的下一段：作者常先写「动身」再写「到了」
        k = order.get(ln)
        nxt = by_ln.get(lines[k + 1], "") if k is not None and k + 1 < len(lines) else ""
        out[ln] = bool(_ARRIVE_RX.search(nxt) and not _ONROAD_RX.search(nxt)) or \
            bool(_ARRIVE_PRONOUN.search(nxt))
    return out


def _speech_split(paras, hi, lo):
    """场景边界 hi｜lo 是否切开了「对白 + 紧接着的归属叙述」。

    用户 12-17 点破的第 176 章：L20203「是谁？！」被划进上一场，
    L20204「一声娇喝从树林深处传来…一位…少女，她正握着长剑厉声大斥」
    却是这一句的归属叙述，被「来到」判成换场。于是 20203 的候选池只剩
    上一场景的人（德亚/拉弥娅/梅薇丝），模型只能挑唯一的特征名，性别与
    20204 写的「少女」「她」完全相反。

    判据只看边界两侧各一段，且要求**严格相邻**（作者写归属叙述一定是紧跟
    对白的那一句），隔一段就不再猜。
    """
    by_ln = {}
    for p in paras or ():
        try:
            by_ln[int(p.get("line") or 0)] = p
        except (TypeError, ValueError):
            continue
    pre, nxt = by_ln.get(int(hi or 0)), by_ln.get(int(lo or 0))
    if not pre or not nxt:
        return False
    if (pre.get("kind") or "") not in _SPEECH_KINDS:
        return False
    if (nxt.get("kind") or "") in _SPEECH_KINDS:
        return False
    lead = nxt.get("action_text")
    if lead is None:
        lead = re.split(r"[“「\"]", nxt.get("clean") or nxt.get("text") or "",
                        maxsplit=1)[0]
    # 归属叙述必须带说话/发声动词（娇喝、传来、喊道…），纯环境描写不算
    return bool(_SPEECH_LEAD_RX.search(lead or ""))


def _scene_of(spans, line):
    """行号 → 场景序号；落不进任何场景返回 -1（跨场景的块单独算一族）。"""
    try:
        ln = int(line or 0)
    except (TypeError, ValueError):
        return -1
    for lo, hi, k in spans:
        if lo <= ln <= hi:
            return k
    return -1


def _scene_people(paras, blocks, spans, sk, names):
    """场景参与者表：这个场景里**出现过的人**（用户 12-17 口径：按场景取角色）。

    旧写法只收「引导语里带说话动词的在册名」，而作者交代人物常用叙述：
    第 176 章 L20210「伤势不轻的梵妮和朱利安瞪大了眼睛」——梵妮因此进不了
    候选池，L20203「是谁？！」只能落成特征名「金发男子」，性别与紧接着的
    L20204「一声娇喝…少女，她正…」完全相反。

    现在直接复用场景角色清单 `scene_roster.build_x`：范围严格限制在
    [lo, hi] 内，所以「下一个场景才出场的亚伯」仍然进不来——旧注释担心的
    串人是**跨场景**带来的，不是场景内带来的。
    """
    if sk < 0:
        return []
    lo, hi = spans[sk][0], spans[sk][1]
    try:
        import scene_roster as SR
        got = [e["name"] for e in SR.build_x(paras, blocks, lo, hi, names)]
    except Exception:
        got = []
    people = [n for n in got if n and n != "系统" and not _LOBBY_RX.match(n)]
    # 场景清单建不出来（单测旧数据）时退回旧口径，别让候选池直接空掉。
    if people:
        return people
    for i, p in enumerate(paras or []):
        ln = p.get("line")
        try:
            ln = int(ln or 0)
        except (TypeError, ValueError):
            continue
        if not (lo <= ln <= hi):
            continue
        b = (blocks or {}).get(i) or {}
        who = str(b.get("pred") or "").strip()
        if who and who != UNK and not _LOBBY_RX.match(who) and who not in people:
            people.append(who)
    return people


def _scene_ref_getter(paras, spans, all_names, prof):
    """场景索引 -> (surface->规范名/集合, 专有称号, 本场景临时角色)；按需计算并缓存。"""
    cache = {}

    def get(sk):
        if sk in cache:
            return cache[sk]
        mp, titles, cast0 = {}, [], []
        try:
            if sk >= 0 and spans and prof:
                import scene_ref as SR
                lo, hi = spans[sk][0], spans[sk][1]
                text = "\n".join(
                    (p.get("clean") or p.get("text") or "")
                    for p in paras
                    if lo <= int(p.get("line") or 0) <= hi)
                if hasattr(SR, "scene_bindings"):
                    mp, _pr, _sf, titles, cast0 = SR.scene_bindings(
                        text, all_names, prof)
                else:
                    mp, _pr, _sf, titles = SR.resolve_scene(text, all_names, prof)
        except Exception:
            mp, titles, cast0 = {}, [], []
        cache[sk] = (mp, titles, cast0)
        return cache[sk]

    return get


def _scene_group_speaker(p, i, paras, rmap):
    """场景双人绑定：本场景把身份词绑成了两人组，且这一段有齐说/双人证据时，
    返回 [第一人, 其余人...]；否则返回 None。只在当前场景的 rmap 生命周期内生效。"""
    if not rmap or not paras or not (0 <= i < len(paras)):
        return None
    groups = [(sf, sorted(nm)) for sf, nm in rmap.items()
              if isinstance(nm, (set, frozenset, list, tuple)) and len(nm) == 2]
    if not groups:
        return None
    kind = p.get("kind")
    if kind not in ("dialogue", "mixed"):
        return None
    clean = p.get("clean") or p.get("text") or ""
    sp = p.get("speech_text") or ""
    pos = clean.find(sp) if sp else -1
    lead = clean[:pos] if pos >= 0 else ""
    # 引导语里已写明别的角色名当主语 → 不是双人齐说（呼语「魔女大人」不算）
    scalars = [v for v in rmap.values() if isinstance(v, str)]
    for s in scalars:
        if s and len(s) >= 2:
            for m in re.finditer(re.escape(s), lead):
                tail = lead[m.end():m.end() + 2]
                if tail[:2] not in ("大人", "小姐", "少爷", "殿下", "陛下", "先生"):
                    return None
    # 后叙：跳过 speech_cont，取紧邻叙述
    j = i + 1
    while j < len(paras) and paras[j].get("kind") == "speech_cont":
        j += 1
    narr = ""
    if j < len(paras) and paras[j].get("kind") == "narration":
        narr = paras[j].get("clean") or paras[j].get("text") or ""
    for sf, nm in groups:
        # ① 台词里以第一人称自报二人身份（「仆人汉妮（艾达）」「我们汉妮与艾达」）
        if all(n in sp for n in nm) and re.search(
                r"(?:我|仆|属下|在下|小的|我们)", sp):
            return nm
        # ② 台词自称「我们两人/二人/俩」且提到该身份词或旁证
        if re.search(r"我们(?:两人|二人|俩|两个)", sp) and sf in (sp + lead + narr):
            return nm
        # ③ 后叙主语是复数 + 该身份词（「两位女巫恭声说道」）
        pat = r"(?:两位|两个|二位|这对|双胞胎)[^，。；]{0,4}" + re.escape(sf)
        if narr and re.search(pat, narr):
            return nm
        # ④ 台词内以该身份词自称（「我们…女巫」）
        if re.search(r"我们[^，。]{0,8}" + re.escape(sf), sp):
            return nm
    return None




def _fill_unowned(paras, blocks, stats, generic, chapter_no=1, names=None,
                  genre_class=""):
    """兜底：对白不能留空；只有连续对白才继承相邻说话人。

    用户口径（12-04、12-07）：连续对白沿用上一/下一说话人；中间出现其他角色、
    「一男一女/两人/争吵」等场景切换，或本句引导语写着泛称身份词（魔女/卫兵），
    就不能硬接上一说话人——没有可区分特征时落「第N章龙套（男/女）」，同章同
    性别自动加序号。只在「模型与规则都没给出任何名字」时执行，不覆盖已有判定。
    source 记「接续」/「后接」/「龙套」，页面照样按低置信标出来给人复核。
    """
    names = [n for n in (names or []) if n]

    def own(i):
        b = blocks.get(i) or {}
        for f in ("pred", "suggest"):
            v = str(b.get(f) or "").strip()
            if v and v != UNK and v not in (generic or set()):
                return v
        return None

    def line_of(i):
        try:
            return int((blocks.get(i) or {}).get("line") or 0)
        except (TypeError, ValueError):
            return 0

    # blocks 的键在 assign 里是段落下标，在单测里可能直接是行号：按 line 反查，
    # 不能拿它直接索引 paras。
    line2i = {}
    for ix, p in enumerate(paras or ()):
        ln = (p or {}).get("line")
        if ln is not None:
            line2i[ln] = ix

    def para_at(i):
        ln = line_of(i)
        if ln in line2i:
            return line2i[ln]
        if isinstance(i, int) and 0 <= i < len(paras or ()):
            return i
        return None

    def attr_text(i):
        ix = para_at(i)
        return _lead_text(paras[ix] if ix is not None else {})

    def has_identity(i):
        s = attr_text(i)
        return any(g and g in s for g in (generic or ()))

    dlg = [i for i in sorted(blocks)
           if (blocks[i].get("kind") in ("dialogue", "mixed", "inner", "speech_cont")
               and blocks[i].get("source") != "拟声")]
    n = len(dlg)
    if not n:
        return 0
    prev_at, nxt_at = [None] * n, [None] * n
    last = None
    for k in range(n):
        prev_at[k] = last
        if own(dlg[k]):
            last = dlg[k]
    last = None
    for k in range(n - 1, -1, -1):
        nxt_at[k] = last
        if own(dlg[k]):
            last = dlg[k]
    used = set(names)
    for b in blocks.values():
        for f in ("pred", "suggest"):
            v = str((b or {}).get(f) or "").strip()
            if v and v != UNK:
                used.add(v)
    done = 0
    for k, i in enumerate(dlg):
        if own(i):
            continue
        b = blocks[i]
        p_at, q_at = prev_at[k], nxt_at[k]
        p = own(p_at) if p_at is not None else ""
        q = own(q_at) if q_at is not None else ""
        # 当前句的引导语如果只有「魔女」「卫兵」这类泛称，不能把上一句的
        # 柯尔卡迪接过来——那正是身份词清理前最容易造出的误判。
        identity_here = has_identity(i)
        # 12-14 新增（MIGAO_CROWD_SPLIT=1，默认关）：群众台词不接实名。
        # 原来只看距离与场景切换，不看「这句是不是一群人在说」——侵蚀游戏里
        # 苟霍说完一句群众的喊话，后面 17 块群众台词被「接续」一路并进主角。
        ix0 = para_at(i)
        _cw_on = (os.environ.get("MIGAO_CROWD_SPLIT") == "1"
                  and ix0 is not None)
        # 群众闸门要带上「本来要继承的是谁」：紧跟的叙述里出现他，就说明归属
        # 明确，不能改判（本章名册常常是空的，只看名册拦不住）。
        p_crowd = _cw_on and bool(p) and _crowd_line(paras, ix0, names, p)
        q_crowd = _cw_on and bool(q) and _crowd_line(paras, ix0, names, q)
        # 距离上限：隔了好几句对白的说话人已经不是「同一段来回」，不能硬接。
        prev_ok = (bool(p) and not p_crowd and k - prev_at[k] <= NEAR_FILL
                   and not identity_here
                   and not _scene_break(paras, line_of(p_at), line_of(i), names, p))
        next_ok = (bool(q) and not q_crowd and nxt_at[k] - k <= NEAR_FILL
                   and not identity_here
                   and not _scene_break(paras, line_of(i), line_of(q_at), names, q))
        if prev_ok:
            who, how = p, "接续"
        elif next_ok:
            who, how = q, "后接"
        else:
            # 12-13 新增（MIGAO_ADJ_NARR，默认关）：紧邻叙述段唯一主语。
            # 实测空名册 344（25.58%）→ 397（29.52%），但灌入画本名册后两种
            # 口径都停在 419（31.15%）——名册里同名多指（红衣幸子/筱崎幸子）
            # 让 wide 口径收不出唯一主语，收益被吃掉。影响面：大灾变 617 块、
            # 超忆神探 174 块改判，尚未逐条核对真值，所以先做成开关，默认关。
            ix = para_at(i)
            sub, sub_line = ((None, None) if os.environ.get("MIGAO_ADJ_NARR") != "1"
                             else _adj_narr_name(paras, ix, names))
            if (sub and not identity_here and sub != UNK
                    and not _scene_break(paras, line_of(i), sub_line or 0,
                                         names, sub)):
                who, how = sub, "邻段"
            else:
                # 四级漏斗判性别（引导语 → 本段叙述 → 相邻叙述 → 随机兜底）。
                # 只在「引导语+同段+邻段叙述」都无线索时才落随机，并打上
                # is_random 让页面和演员表能看出这条是猜的，不是读出来的。
                g, gsrc = _lobby_gender(paras, ix, attr_text(i), names,
                                        genre_class)
                who = _fallback_name(chapter_no, attr_text(i), used, gender=g)
                used.add(who)
                how = "龙套"
        b["pred"] = who
        b["source"] = how
        if how == "龙套":
            # 记下性别线索的来源，页面/演员表能区分「读出来的」和「猜的」。
            b["gender_src"] = gsrc
            if gsrc == "none":
                b["is_random"] = True
        b["why"] = ((b.get("why") or "") + "·" + how).strip("·")
        key = {"接续": "fill_prev", "后接": "fill_next", "邻段": "fill_narr",
               "龙套": "fill_extra"}[how]
        stats[key] = stats.get(key, 0) + 1
        done += 1
    return done

def _final_fill(result, stats, paras_map=None):
    """最后一道：把「未定」全部补掉（在身份词清理之后跑）。

    身份词清理会把 pred 打回「未定」，而身份词（大主教／卫兵／银龙）正是
    判不出人时最常见的答案。用户口径（12-04）：对白不能留未定——漏一句，
    配音就整句不念。这里按两档补：① suggest 有名字就提成 pred；
    ② 仍空的接同章近邻说话人（前→后，不超过 NEAR_FILL 句、不跨场景），
    再不行取本章主说话人。paras_map 是 {章标题: 段落}，给了才能判场景与
    间距；没给就只按相邻句补。
    """
    DLG = ("dialogue", "mixed", "inner", "speech_cont")
    # 只有省略号/标点的对白块：不发声，判给谁都不影响配音（用户 12-15）。
    # 真值里这 84 块有 37 块标成德亚、其余多是「众XX」，没有可判依据；
    # 一律按「系统」沉底，既不留空也不占用角色台词数。
    DOTS_ONLY = re.compile(r"^[\s　…．.。！？!?~～—－\-、，,：:；;]+$")
    paras_map = paras_map or {}
    promoted = filled = 0
    for title, ch in (result or {}).items():
        blocks = ch.get("blocks") or {}
        chp = paras_map.get(title) or []
        names = [e.get("name") for e in (ch.get("cast") or []) if e.get("name")]

        def line_of(k):
            try:
                return int((blocks.get(k) or {}).get("line") or 0)
            except (TypeError, ValueError):
                return 0

        def far(k1, k2, who):
            """两句之间是不是另一个场景/隔了别人：跨场景就不算近邻。"""
            if not chp:
                return False
            lo, hi = line_of(k1), line_of(k2)
            if lo > hi:
                lo, hi = hi, lo
            return _scene_break(chp, lo, hi, names, who)

        dlg = [k for k in sorted(blocks, key=lambda x: int(x))
               if (blocks[k] or {}).get("kind") in DLG
               and (blocks[k] or {}).get("source") != "拟声"]
        if not dlg:
            continue

        def own(k):
            b = blocks[k] or {}
            v = str(b.get("pred") or "").strip()
            if v and v != UNK:
                return v
            v = str(b.get("suggest") or "").strip()
            return v if v and v != UNK else ""

        for k in dlg:
            b = blocks[k]
            if str(b.get("pred") or "").strip() not in ("", UNK):
                continue
            # 只有省略号：先沉到「系统」，不必费劲猜它属于谁（用户 12-15：
            # 不发声，判给谁都不影响演员；视作无效对白）。
            body = re.sub(r"[“”「」\"]|[\s　]",
                          "", str(b.get("text") or ""))
            if body and DOTS_ONLY.match(body):
                b["pred"] = "系统"
                b["source"] = "省略号"
                b["auto"] = True
                b["why"] = "只有省略号/标点，视作无效对白"
                promoted += 0
                continue
            sg = str(b.get("suggest") or "").strip()
            if sg and sg != UNK:
                b["pred"] = sg
                promoted += 1
        n = len(dlg)
        prev_at, nxt_at = [None] * n, [None] * n
        last = None
        for i in range(n):
            prev_at[i] = last
            if own(dlg[i]):
                last = i
        last = None
        for i in range(n - 1, -1, -1):
            nxt_at[i] = last
            if own(dlg[i]):
                last = i
        cnt = {}
        for k in dlg:
            v = own(k)
            if v:
                cnt[v] = cnt.get(v, 0) + 1
        top = sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if cnt else ""
        for i, k in enumerate(dlg):
            b = blocks[k]
            if str(b.get("pred") or "").strip() not in ("", UNK):
                continue
            # 只接受「近邻 + 不跨场景」的说话人：隔了三句以上、中间又写了
            # 别人/一群人，那是另一场对话，接过来就是串人（12-12）。
            p_at, q_at = prev_at[i], nxt_at[i]
            p = own(dlg[p_at]) if p_at is not None and i - p_at <= NEAR_FILL else ""
            q = own(dlg[q_at]) if q_at is not None and q_at - i <= NEAR_FILL else ""
            if p and far(dlg[i], dlg[p_at], p):
                p = ""
            if q and far(dlg[i], dlg[q_at], q):
                q = ""
            # top 是无条件兜底：宁可落本章主说话人，也不能留「未定」。
            who = p or q or top
            if not who:
                continue
            b["pred"] = who
            if str(b.get("source") or "") in ("", "未定"):
                b["source"] = "接续" if p else ("后接" if q else "兜底")
            b["why"] = ((b.get("why") or "") + "·终补").strip("·")
            filled += 1
        # 补位用的名字可能是身份词清理时刚从 cast 里删掉的：不补回名单，
        # 画本有前缀、角色表却没有这个人，三份成品又对不上。
        have = {(e or {}).get("name") for e in (ch.get("cast") or [])}
        for k in dlg:
            w = str((blocks[k] or {}).get("pred") or "").strip()
            if not w or w == UNK or w in have:
                continue
            ch.setdefault("cast", []).append(
                {"name": w, "cv": "", "gender": "", "lines": "",
                 "desc": "判定补位（原为身份词或待定）", "level": "龙套",
                 "is_extra": True})
            have.add(w)
        # 跨段对白的收口（12-15 用户点名）：一对双引号括住的长对白被排版成
        # 多个段落时，后段是 speech_cont（无引号、无引导语），它**必然**与这一对
        # 引号的根段是同一个人。原来只在「紧邻上一块」上做这一步继承，而那个
        # 时刻上一块往往还是「未定」，继承落空之后每行各自兜底成了不同龙套——
        # 实测第 3 章卡米尔的一整段话被拆成「龙套4/龙套（男）/龙套（女）2」三
        # 个人；全书 2208 行延续里有 1044 行与根段分了不同的人。
        # 这里在补位之后按段落链统一：根段是谁，整段就是谁。
        root_w = None
        for k in dlg:
            kind = (blocks[k] or {}).get("kind")
            if kind in ("dialogue", "mixed", "inner"):
                root_w = str((blocks[k] or {}).get("pred") or "").strip() or None
            elif kind == "speech_cont":
                if not root_w:
                    continue
                w = str((blocks[k] or {}).get("pred") or "").strip()
                if w == root_w:
                    continue
                # 只改「根段已确定、本行不是根段那个人」的情况；根段本身是
                # 龙套时也照抄——至少保证同一段话是同一个人（不再拆成几个人）。
                blocks[k]["pred"] = root_w
                if str(blocks[k].get("source") or "") in ("", UNK):
                    blocks[k]["source"] = "延续"
                blocks[k]["why"] = ((blocks[k].get("why") or "") + "·同段").strip("·")
                stats["cont_root"] = stats.get("cont_root", 0) + 1
    stats["final_promote"] = stats.get("final_promote", 0) + promoted
    stats["final_fill"] = stats.get("final_fill", 0) + filled
    return promoted + filled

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
    # 有真名的角色绝不能落龙套（用户 12-17：「类似已经有真名还落到龙套绝对
    # 不能存在」）。真名判定沿用 role_alias 的口径：排除特征名/身份词/泛称。
    # 这类角色被分到龙套，成品里就会按「龙套的人声当音效」处理，等于没有演员。
    import role_alias as RAL
    _IDENT = _ident_words()
    for name, lv in list(levels.items()):
        if lv != RD.LEVEL_EXTRA:
            continue
        if not RAL._looks_like_real_name(name) or name in _IDENT:
            continue
        if RAL._is_identity_word(name):
            continue
        levels[name] = RD.LEVEL_MINOR
    for ch in (result.get("chapters") or {}).values():
        for e in ch.get("cast") or []:
            if e.get("name") == "系统" or (e.get("name") or "").startswith("众"):
                continue      # 系统声部与群体声部不参与四档：它们不是「一个人」
            lv = levels.get(e.get("name"))
            if lv:
                e["level"] = lv
    return levels


_TITLE_FEM = ("修女", "女仆", "侍女", "宫女", "嬷嬷", "尼姑", "道姑", "圣女",
              "公主", "女王", "女巫", "魔女", "大魔女", "夫人", "小姐",
              "寡妇", "丫鬟", "丫头", "接生婆", "奶妈", "婆婆", "女兵",
              "女警", "护士", "女生", "学姐", "班花", "女记者", "女记者",
              "女医生", "女老板", "花魁", "妓女", "舞女", "歌女", "女帝")
_TITLE_MALE = ("神父", "牧师", "主教", "大主教", "教皇", "教宗", "祭司",
               "大祭司", "修士", "道士", "和尚", "方丈", "道长", "骑士",
               "圣骑士", "男仆", "男兵", "男警", "小伙子", "少年", "大爷",
               "老汉", "大叔", "先生", "国王", "皇帝", "王子", "公子",
               "少爷", "太监", "车夫", "船夫", "铁匠", "屠夫", "店小二")


def _title_gender(word):
    """身份词词面自带的性别。判不出给空串（不猜）。"""
    w = str(word or "")
    if not w:
        return ""
    if w in _TITLE_FEM:
        return "女"
    if w in _TITLE_MALE:
        return "男"
    return ""


# 裸身份词里「指多人但台词/章数满足并行条件②」的，需要拆成序号专指。
# 由 _demote_bare_titles 填，收口时按场景内次序编号（海盗1/海盗2/…）。
_SPLIT_BARE = {}


def _demote_bare_titles(result, stats=None, paras_map=None, genre_class="",
                        data=None):
    """纯身份词当角色名 → **两条并行判据都不成立**才落龙套。

    用户 2026-12-16 当面纠正（此前我把这条记反了，代码也按错的实现了）：
    保留判据是**两条并行条件**，满足**任意一条**即保留为正式角色：
      ① 专指：该词在本书只指同一个实体（台账 titled_claims 能证明）；
      ② （对白 >5 句 且 出场 >1 章）：两条同时满足。
    不是「缺一即龙套」。专指本身就是独立的保留理由，不需要再凑台词数。

    保留后要做**整合**（实体+头衔）：`国王`→`苏赛塔尼国王`、
    `教母`→`众生之母教会教母`。归不了实体但满足②的，用序号构造专指
    （`海盗1`/`海盗2`），不要并成一个桶。

    掉下来的行不改 pred 的具体文本，而是标一个 `lobby` 让 _collapse_lobby
    按性别归桶——保住「这一句确实有人说话」，同时不再冒充一个角色。

    只处理**纯身份词**：名字里带具体人名成分（「管家凯尔特」）的不在此列，
    那是原文给的称呼，任务书里说的「身份词+人名连写」由 role_rules 处理。

    性别（12-13 修）：先看词面（神父/修女），词面不带性别的（记者/警察/学生）
    再走 _lobby_gender 同一套四级漏斗 + 场景先验——这些块的上下文往往写着
    「警察…回答道」「学生…嘀咕道」，原实现直接给空串，收口时哈希随机分桶，
    实测侵蚀游戏 6 个匿名头衔块全被随机判成「女」，真值全男。
    """
    ident = _ident_words()
    _SPLIT_BARE.clear()                    # 模块级：每次调用重新算
    lines, chs, gens = {}, {}, {}
    for title, ch in (result or {}).items():
        for b in (ch.get("blocks") or {}).values():
            w = str(b.get("pred") or "").strip()
            if not w or w == UNK or w == "系统" or w.startswith("众"):
                continue
            if w not in ident:
                continue
            lines[w] = lines.get(w, 0) + 1
            chs.setdefault(w, set()).add(title)
            if b.get("gender_src"):
                gens.setdefault(w, str(b.get("gender_src")))
    demoted = 0
    paras_map = paras_map or {}
    # 专指性判据（12-15 修，用户亲自指出的 bug）：
    # 原实现拿「>5 句 + >1 章」当「专指」，而「银龙」35 句 / 39 章恰好两项都
    # 满足，于是被当成「这本书的固定角色」放过了——可它明明指两个人
    # （亚摩斯 第145-146章 / 伊格妮丝 第150章起）。用户原话：「这本书里"银龙"
    # 应该不止一个吧？并非专指」。
    #
    # 正确判据来自台账：role_identity 的 titled_claims 已经能从原文「头衔+人名」
    # 连写里认出谁是谁（实测：银龙→亚摩斯/伊格妮丝、魔女→梅薇丝/拉弥娅、
    # 教宗→柯尔卡迪二世/格莉丝塔芙）。一个词在台账里指向 >=2 个人 → 它就是
    # 类名，必须降级；只指一个人（半精灵→卡米尔、木精灵→阿普顿）→ 保留。
    # 台账拿不到（新项目/无 data）时退回原来的三条判据，行为不变。
    amb, uniq_map, claims_by_ch = set(), {}, {}
    try:
        import role_identity as _RI
        if data is not None:
            known = set()
            for ch in (result or {}).values():
                for e in ch.get("cast") or []:
                    n = str((e or {}).get("name") or "")
                    if n and not _RI._bare_ident(n):
                        known.add(n)
            # 不能只拿 BARE_TITLES 里的词去查台账：「首相」这类不在裸头衔表
            # 但在身份词表里的词，台账能证明它只指一个真名（首相→帕林子爵），
            # 漏掉就会一直以身份词显示。lines 的键已先过 _ident_words()。
            bare_words = sorted(lines)
            claims = []
            for ch in data.get("chapters") or []:
                title = ch.get("title") or ""
                cs = _RI.titled_claims(ch.get("paragraphs") or [],
                                       known, bare_words, min_hits=1)
                claims.extend(cs)
                for c in cs:
                    b, n = _RI._pair_of(c)
                    if b and n:
                        claims_by_ch.setdefault(b, {}).setdefault(
                            title, set()).add(n)
            for c in _RI.ambiguous_titled(claims):
                amb.add(c.get("bare") or "")
            for c in _RI.unique_titled(claims):
                b, n = _RI._pair_of(c)
                if b and n:
                    uniq_map[b] = n
    except Exception:
        amb, uniq_map, claims_by_ch = set(), {}, {}

    for w in list(lines):
        n_lines = lines[w]
        n_chs = len(chs.get(w, ()))
        # 出口①：有真名证据（台账证明这个称呼只指一个已知角色）→ 合并真名。
        if w in uniq_map:
            tgt = uniq_map[w]
            for title, ch in (result or {}).items():
                new_cast, have = [], set()
                for e in (ch.get("cast") or []):
                    nm = str((e or {}).get("name") or "")
                    if nm == w:
                        e = dict(e or {})
                        e["name"] = tgt
                        nm = tgt
                    if nm in have:
                        continue
                    have.add(nm)
                    new_cast.append(e)
                ch["cast"] = new_cast
                for b in (ch.get("blocks") or {}).values():
                    if not isinstance(b, dict):
                        continue
                    for k in ("pred", "suggest"):
                        if str(b.get(k) or "") == w:
                            b[k] = tgt
            if stats is not None:
                stats["bare_merged"] = stats.get("bare_merged", 0) + 1
            continue
        # 出口①·按章：台账在同一章只指向一个真名 → 该章合并真名。
        resolved = {}
        if w in amb:
            ch_map = claims_by_ch.get(w, {})
            resolved = {t: next(iter(ns)) for t, ns in ch_map.items()
                        if len(ns) == 1}
            if resolved:
                for title, tgt in resolved.items():
                    ch = (result or {}).get(title)
                    if not isinstance(ch, dict):
                        continue
                    new_cast, have = [], set()
                    for e in (ch.get("cast") or []):
                        nm = str((e or {}).get("name") or "")
                        if nm == w:
                            e = dict(e or {})
                            e["name"] = tgt
                            nm = tgt
                        if nm in have:
                            continue
                        have.add(nm)
                        new_cast.append(e)
                    ch["cast"] = new_cast
                    for b in (ch.get("blocks") or {}).values():
                        if not isinstance(b, dict):
                            continue
                        for k in ("pred", "suggest"):
                            if str(b.get(k) or "") == w:
                                b[k] = tgt
                if stats is not None:
                    stats["bare_merged"] = stats.get("bare_merged", 0) + 1
        # 出口②：台账证明指多人（归不了实体）且仍有剩余块，对白 >5 句且跨章 →
        # 按场景内次序拆号（海盗1/海盗2…），跨章连续编号；同场同词共号。
        # 若已有按章能落到唯一真名的章节（如银龙：书中明确台账指亚摩斯/
        # 伊格妮丝），其余无台账章不硬造带编号的假名——实测大灾变 50 块里
        # 未解析章若拆成银龙N 会让生造 +39、致命合格率降 0.52pt（这些块
        # 多是我们把别人台词错标成银龙），故仍走出口③落龙套更诚实。
        rem = 0
        for ch in (result or {}).values():
            for b in (ch.get("blocks") or {}).values():
                if isinstance(b, dict) and w in (
                        str(b.get("pred") or ""), str(b.get("suggest") or "")):
                    rem += 1
        if rem and w in amb and not resolved and n_lines > 5 and n_chs > 1:
            _SPLIT_BARE[w] = True
            if stats is not None:
                stats["bare_split"] = stats.get("bare_split", 0) + 1
            base = 0
            for title, ch in (result or {}).items():
                blocks = ch.get("blocks") or {}
                chp = paras_map.get(title) or []
                local = _scene_ordinals(chp, blocks, word=w)
                hits = [bk for bk, b in blocks.items()
                        if isinstance(b, dict) and w in (
                            str(b.get("pred") or ""),
                            str(b.get("suggest") or ""))]
                if hits and not local:
                    local = {bk: 1 for bk in hits}
                mx = max(local.values()) if local else 0
                cast = list(ch.get("cast") or [])
                tmpl = next((e for e in cast
                             if str((e or {}).get("name") or "") == w), None)
                cast = [e for e in cast
                        if str((e or {}).get("name") or "") != w]
                have = {str((e or {}).get("name") or "") for e in cast}
                for bk, v in local.items():
                    b = blocks.get(bk)
                    if not isinstance(b, dict):
                        continue
                    nm = "%s%d" % (w, base + v)
                    for k in ("pred", "suggest"):
                        if str(b.get(k) or "") == w:
                            b[k] = nm
                    if nm not in have:
                        e = dict(tmpl) if isinstance(tmpl, dict) else {}
                        e["name"] = nm
                        cast.append(e)
                        have.add(nm)
                ch["cast"] = cast
                base += mx
            continue
        # ② 成立但台账未证明指多人：保持整词（整合成实体+头衔）。
        if w not in amb and n_lines > 5 and n_chs > 1:
            continue
        # 出口③：其余（不足 5 句、单章、或指多人但不够拆号条件）→ 落龙套。
        for title, ch in (result or {}).items():
            chp = paras_map.get(title) or []
            ix_of = {}
            for i, p in enumerate(chp):
                ix_of.setdefault(p.get("line"), i)
            cast = [e for e in (ch.get("cast") or [])
                    if str((e or {}).get("name") or "") != w]
            if len(cast) != len(ch.get("cast") or []):
                ch["cast"] = cast
            for b in (ch.get("blocks") or {}).values():
                for k in ("pred", "suggest"):
                    if str(b.get(k) or "") == w:
                        # 记原名与性别线索，收口时按性别入桶。
                        # 来源一律记成 bare 系列：这批块的出身是「匿名头衔」，
                        # 不能拿漏斗的 none 覆盖掉，否则演员表分不清「这个词
                        # 本身定的」和「上下文读的」。
                        gs = "bare"
                        # 性别先看词面（神父/修女/女仆 本身就写着性别）；
                        # 词面不带性别的（记者/警察/学生）走 _lobby_gender
                        # 同一套四级漏斗，上下文写着「警察…回答道」就能定下来。
                        g = _title_gender(w) or ""
                        if not g and chp:
                            ix = ix_of.get(b.get("line"))
                            if ix is not None:
                                g, gsrc = _lobby_gender(
                                    chp, ix, _lead_text(chp[ix]), None,
                                    genre_class)
                                if g and gsrc != "none":
                                    gs = "bare:" + gsrc
                        if not g:
                            g = _gender_hint(w) or ""
                        b["lobby"] = {"from": w, "gender_src": gs,
                                      "gender": g}
                        if k == "pred":
                            demoted += 1
    if stats is not None and demoted:
        stats["bare_demoted"] = stats.get("bare_demoted", 0) + demoted
    return demoted


# 本书词表里的类名（「亡灵法师/戒灵骑士/愿望魔女」这类只在这本书里成立的称呼）。
# 由 assign() 在开头按项目目录扫一次填进来；单测/无项目目录时保持空集，
# _ident_words() 的行为与引入本书词表之前完全一致。
_BOOK_IDENT = set()


def _ident_words():
    """身份/种族/职务词闭集：这些是**类名**，不是某一个人的名字。

    词表已固化到 role_terms.json（用户 12-13：认不出的称呼加数据，不改代码）；
    读不到才回退 role_rules._IDENT 这批内置常量。本书词表（role_book_terms）
    是第三层：只在这本书里成立的类名，由扫描自动发现，人工可改。
    """
    out = set()
    try:
        import role_terms as RT
        out |= set(RT.identity() or ())
    except Exception:
        pass
    try:
        out |= set(getattr(role_rules, "_IDENT", ()) or ())
    except Exception:
        pass
    try:
        import role_discover as RD
        out |= set(getattr(RD, "_GENERIC_TITLE", ()) or ())
    except Exception:
        pass
    out |= _BOOK_IDENT
    return out


def _ident_plan(alias_path):
    """身份词退出角色名的执行计划：(要剔的词, {词: 唯一指代})。

    用户口径（12-02）：显示名**优先角色名字**；没有真名，才用**不重复**的别称
    或身份名。所以身份词只有在台账证明它指多个人时才该从角色表里退出来；
    台账还没判过的词（新项目、刚建工程）保持原样——不能因为一次升级就把
    别人的角色表清空。

      · 已判 >=3 处 → 进入处理范围（有样本才敢下结论）；
      · 其中占比 >=80% 指一个人 → 词级绑成那个真名，台词直接归他；
      · 占比不足 → 该词确实指多人，只从 names 剔掉，逐处判。
    """
    if not alias_path:
        return set(), {}
    try:
        import role_alias as RAL
    except Exception:
        return set(), {}
    path = alias_path
    if os.path.isdir(path):
        path = os.path.join(path, "角色别名.json")
    if not os.path.exists(path):
        return set(), {}
    try:
        table = RAL.Table(path)
    except Exception:
        return set(), {}
    ident = _ident_words()
    uniq = RAL.ident_unique(table.generic)
    drop = set()
    for w, items in (table.generic or {}).items():
        if w not in ident:
            continue
        # 判据用**登记处数**，不是已判处数：模型判不出的词（大萨满 8 处、首相
        # 5 处全判成未定）会一直停在未判，永远进不了 drop，角色表里就长期挂着
        # 二十多句的类名。登记 >=3 处只说明「这个词在说话位反复出现」——只有
        # 类名才会这样，一个人名不会反复以「大萨满」的形式被标注。
        if len(items or {}) >= RAL.IDENT_UNIQUE_MIN:
            drop.add(w)
    return drop, uniq


# ── 裸身份词 → 带归属的实体名（用户 12-15 亲自定的规则）─────────────
# 用户原话：「必须在出现这种通用身份的时候，先给场景或者归属，结合这个词造出
# 合适的身份；下次再碰上单独的身份，就结合场景/归属，判断是不是同一个角色」。
# 举例：「最开始出现的国王，就是苏赛塔尼国王」——归属地始终在苏赛塔尼王国境内，
# 这个国王就一直是同一个；「经过一段时间以后主角成了国王」——场景大变化，
# 归属变了就立新实体，不会和旧的那个冲突。
#
# 为什么必须这么做：真值把身份词本身当角色名用了 506 块
# （国王 122 / 教宗 88 / 大祭司 58 / 大魔女 34 / 副官 22…），而我方 pred 里
# 这些裸词是 **0 个**——全被 _demote_bare_titles 扫进龙套。凡原文写了
# 「头衔+真名」的块我基本都对（教宗 73/88、副官 21/22），凡只有裸头衔的全散。
# 所以缺的不是判断力，是「给这个裸词建一个可追踪的实体」这一步。
_AFFIL_SUFFIX = ("王国", "帝国", "教会", "教团", "教廷", "帝国", "家族", "一族",
                 "王庭", "皇族", "庭", "领")
# 归属词前面不能是这些：它们不是地名/机构，是量词、副词、代词、动词短语。
# 「些巨龙全部」「请大家」「绝大部」这些是实跑出来的噪声，必须挡掉。
_AFFIL_BAD = ("这个", "那个", "一个", "这位", "那位", "两位", "的", "了", "着",
              "是", "和", "与", "或", "在", "到", "向", "对", "把", "将", "被",
              "些", "请", "绝大", "全部", "大部", "各位", "所有", "每个")
_AFFIL_BAD_CH = ("都", "请", "让", "使", "给", "又", "也", "还", "才", "就",
                 "却", "便", "已", "曾", "要", "想", "应", "该", "率", "带",
                 "领", "让", "算", "作", "为", "是", "有", "从", "在", "到",
                 "向", "对", "把", "将", "被", "自", "若", "此", "那", "这",
                 "每", "两", "个", "位", "们", "之", "地", "得", "况", "愤",
                 "怒", "于", "与", "和", "或", "而", "则", "经")
# 向左取最长串时遇到这些就断开：虚词、代词、助动词、标点、空白。
# 这就是「只记前缀不考虑后缀」的反向处理——前缀不能无限粘。
_AFFIL_CUT = tuple("的了着和与或是在到向对把将被这那都请让使给又也还才就"
                   "却便已曾要想应该率带领算作为有从自若此每个位们之地得于"
                   "而则经不无未非最更很太极几两一些所其该")
_AFFIL_CUT += tuple("，。；！？、\n\r：“”‘’《》【】（）()…·—－- \t")


def _affil_before(t, pos, word, back=12):
    """身份词前面紧邻的**机构/国族**归属（`<词>` 带后缀），没有返回空串。

    只在**同一个小句**里往回看，遇标点就停：「晨曦教会的教宗」→ 晨曦教会；
    「他来到王宫，见到了国王」→ 空（隔逗号）。这是硬约束，不许跨小句。

    归属必须是「专有指称 + 后缀」的结构，且专名部分不能是副词/量词/动词
    （「些巨龙全部」「请大家」这类是实跑出来的误抽）。宁可漏，不许错：
    归属一旦抽错，整章所有裸身份词都会被绑到错的实体上，比不判更糟。
    """
    head = t[max(0, pos - back):pos]
    cut = max(head.rfind(c) for c in "，。；！？、\n：:“”‘’")
    head = head[cut + 1:]
    for suf in _AFFIL_SUFFIX:
        i = head.rfind(suf)
        if i < 0:
            continue
        j = i
        while (j > 0 and (i - j) < 6 and head[j - 1].isalpha()
               and head[j - 1] not in "的了着和与或是在到向对把将被这那"):
            j -= 1
        core = head[j:i + len(suf)]
        core = core.replace("的", "")
        # 归属词本体的首字必须是专名用字（虚词/量词/副词/助动词开头的不是地名）
        if len(core) < len(suf) + 2 or core in _AFFIL_BAD:
            continue
        if core[0] in _AFFIL_BAD_CH:
            continue
        if word in core:
            continue
        return core
    return ""


def _affil_lexicon(data):
    """全书实体词表：地名/机构/家族/王庭——**只从「实体+身份词」的连写里取**。

    用户 12-15：归属分「环境、场景、时间线」三层，这里抽的是**环境**。
    上一版按后缀枚举 + 词频，结果 414 条里大半是「但是帝国」「他看向帝国」
    这种介词/副词碎片。根因是：只看「后接后缀」是纯字符匹配，不问这个片段
    在这句话里是不是一个**可以指人的东西**。

    改法（结构约束，不是词频约束）：候选必须出现在
    `实体 + 的? + 身份词` 这种连写里——「苏赛塔尼国王」「晨曦教会的教宗」
    「卡文迪许家的领」「精灵王庭的大祭司」。这种结构天然只收得出真正
    会被身份词指代的环境名；「但是帝国」「他看向帝国」后面跟的不是身份词，
    在结构上就不成立，一条都进不来。

    返回 {实体名}。纯数据，不依赖任何具体书。
    """
    if not data:
        return set()
    ident = _ident_words()
    if not ident:
        return set()
    blob = []
    for ch in data.get("chapters") or []:
        for p in ch.get("paragraphs") or []:
            t = (p.get("action_text") or "") + (p.get("speech_text") or "")
            if t:
                blob.append(t)
    text = "\n".join(blob)
    texts = blob        # 逐段列表：「同段共现」要按段数数，不能按整本书串

    # 身份词按长度降序，长的优先匹配（「大祭司」先于「祭司」）
    iw = sorted(ident, key=len, reverse=True)
    # 结构：后缀词尾 → 可选的「的」→ 身份词；实体名 = 后缀前 2~4 字
    pat = "(%s)(的)?(?P<id>%s)" % (
        "|".join(re.escape(s) for s in _AFFIL_SUFFIX),
        "|".join(re.escape(w) for w in iw))
    seen = set()
    for m in re.finditer(pat, text):
        suf = m.group(1)
        s = m.start(1)
        # 从后缀位置**向左取最长汉字串**，遇虚词/标点就断——不是左截 2~8 字
        # 枚举。左截会造出「塔尼教会」（塔尼∩苏赛塔尼教会里，但它自己出现
        # 15 次 > 苏赛塔尼教会 13 次，反而杀不掉）；向左取最长串天然得到
        # 「苏赛塔尼教会」，不会有半截词。
        j = s
        while j > 0 and s - j < 9 and text[j - 1] not in _AFFIL_CUT:
            j -= 1
        core = text[j:s] + suf
        core = core.replace("的", "").strip()
        if len(core) < len(suf) + 2:
            continue
        if not all("一" <= ch_ <= "龥" for ch_ in core):
            continue
        if core in _AFFIL_BAD:
            continue
        if any(w in core for w in ident):
            continue
        seen.add(core)

    # 唯一判据：**按原文真实频率**（米糕哥 12-15 亲口指出的判法）。
    # 真名以完整形态独立出现的次数一定压过它套在任何短句里的次数——
    # 「晨曦教会」259 次 vs「了晨曦教会」17 次，一遍就死。
    cnt = {c: text.count(c) for c in seen}
    lex = {c for c, n in cnt.items() if n >= 3}
    out = set()
    for a in lex:
        if not _affil_keep(a, lex, cnt):
            continue
        out.add(a)

    # 第二遍（米糕哥 12-16）：「国家名不包括国家制度」。上面只收「后缀+身份词
    # **紧挨**」的结构，于是「英格鲁王国」（全书 71 次）一条都进不来——原文
    # 从没写过「英格鲁王国国王」，只写「英格鲁王国」。架空文里「华夏」「东洋」
    # 就是国名本身，不要求它后面跟身份词。
    #
    # 闸门不是词频而是**同段与身份词共现的段数**：真名 5~84 段，动词碎片
    # （支持帝国 3、贪污王国 2、知道帝国 1）全在 3 段以下，分得很干净。
    segs = texts
    if os.environ.get("MIGAO_AFFIL_LEX2") == "0":
        return out          # 隔离实验用：关掉第二遍，退回老行为
    pat2 = re.compile("(%s)" % "|".join(re.escape(s) for s in _AFFIL_SUFFIX))
    extra = set()
    for m in pat2.finditer(text):
        suf = m.group(1)
        s = m.start(1)
        j = s
        while j > 0 and s - j < 9 and text[j - 1] not in _AFFIL_CUT:
            j -= 1
        core = (text[j:s] + suf).replace("的", "").strip()
        if len(core) < len(suf) + 2:
            continue
        if not all("一" <= ch_ <= "龥" for ch_ in core):
            continue
        if core in _AFFIL_BAD or core[0] in _AFFIL_BAD_CH:
            continue
        if any(w in core for w in ident):
            continue
        if core in seen or core in out:
            continue
        n = sum(1 for t in segs if core in t and any(w in t for w in ident))
        if n >= 5:
            extra.add(core)
    out |= extra
    return out


def _affil_keep(a, lex, cnt):
    """`a` 是不是真名：只要有一个同族候选比它更常出现，`a` 就是它的碎片。

    两个方向都算「同族」：
      · b 是 a 的后缀延长版（a = 「了晨曦教会」，b = 「晨曦教会」）→ a 是拼盘；
      · a 是 b 的后缀截断版（a = 「塔尼教会」，b = 「苏赛塔尼教会」）→ a 是碎片。
    真名的特征就是：在原文里以完整形态独立出现得最多，
    「晨曦教会」210 次一定多于「了晨曦教会」3 次——这就是判据本身。
    """
    for b in lex:
        if b == a or cnt[b] < cnt[a]:
            continue
        # a 只是 b 的前半截（「塔尼教会」⊂「苏赛塔尼教会」，不是后缀对齐）
        if len(b) > len(a) and a in b:
            return False
        # a 是 b 粘了前后缀的拼盘（「了晨曦教会」→「晨曦教会」）
        if len(b) < len(a) and a.endswith(b):
            return False
    return True


def _ident_affil_entity(t, word):
    """本段里该身份词带归属时，返回实体名（「晨曦教会教宗」）；否则空串。

    带归属的实体名与裸词**是两个实体**：前者有确定指代范围，后者只有在
    「全书只指一个归属」时才能由 `_ident_affil_unique` 收进来。
    """
    try:
        import generic_spot as GS
    except Exception:
        return ""
    if not GS or not GS._WORD_RE:
        return ""
    mask = GS._mask_quotes(t or "")
    for m in GS._WORD_RE.finditer(mask):
        if m.group(0) != word:
            continue
        if not GS._is_spot(t, mask, m):
            continue
        aff = _affil_before(t, m.start(), word)
        if aff:
            return aff + word
    return ""


def _ident_affil_unique(data, ident):
    """全书每个身份词在「说话位」上出现过哪些归属；只有一个归属的才算唯一。

    返回 {身份词: 归属}。判据是本节的硬事实，不看频率、不看模型：
      · 只要该词在说话位带过 >=2 个不同归属 → 不唯一（国王/教宗/大祭司这类）；
      · 有归属但一个都没带过（裸用为主）→ 也不唯一，交给下游按章判。
    这样「苏赛塔尼国王」这类只有唯一归属的词能确定下来，而「国王」这种
    同时出现「苏赛塔尼国王/英格鲁王/我王」的，绝不会被整词绑给一个人。
    """
    try:
        import generic_spot as GS
    except Exception:
        return {}
    if not GS or not GS._WORD_RE:
        return {}
    per = {}
    for ch in (data or {}).get("chapters") or []:
        for p in ch.get("paragraphs") or []:
            if (p.get("kind") or "") not in (
                    "dialogue", "mixed", "inner", "speech_cont"):
                continue
            raw = p.get("action_text")
            if raw is None:
                raw = p.get("clean") or ""
            if not raw or not GS._WORD_RE.search(raw):
                continue
            mask = GS._mask_quotes(raw)
            for m in GS._WORD_RE.finditer(mask):
                w = m.group(0)
                if w not in ident or not GS._is_spot(raw, mask, m):
                    continue
                aff = _affil_before(raw, m.start(), w)
                if aff:
                    per.setdefault(w, set()).add(aff)
    return {w: sorted(a)[0] for w, a in per.items() if len(a) == 1}


def _affil_of_text(t, word):
    """一段原文里，该身份词带归属时返回归属（「苏赛塔尼」），否则空串。"""
    try:
        import generic_spot as GS
    except Exception:
        return ""
    if not t or not GS or not GS._WORD_RE:
        return ""
    mask = GS._mask_quotes(t)
    for m in GS._WORD_RE.finditer(mask):
        if m.group(0) != word:
            continue
        aff = _affil_before(t, m.start(), word)
        if aff:
            return aff
    return ""


def _affil_speaker_word(p, ch_affil):
    """本段说话位站着哪个身份词（没有返回空串）。判据与 `_affil_of_speaker` 同。"""
    try:
        import generic_spot as GS
    except Exception:
        return ""
    raw = p.get("action_text")
    if raw is None:
        raw = p.get("clean") or ""
    if not raw or not GS or not GS._WORD_RE:
        return ""
    mask = GS._mask_quotes(raw)
    for m in GS._WORD_RE.finditer(mask):
        w = m.group(0)
        if w in ch_affil and GS._is_spot(raw, mask, m):
            return w
    return ""


# 「弱来源」= 没有直接证据、靠邻居或兜底推出来的判定。说话位的身份词比它们硬。
_WEAK_SRC = ("接续", "后接", "龙套", "叙述唯一主语", "兜底", "下一行纯引导", "邻段")


def _is_weak_source(why):
    s = str(why or "")
    return any(s.startswith(w) for w in _WEAK_SRC)


def _attributed_elsewhere(t, ent, pred):
    """本段有没有把说话权明确交给**另一个人**（「X看向Y，说道：」）。

    有的话，说话位上的身份词只能算被提及，不能抢。零误伤的护栏。
    """
    if not t or not pred or not ent:
        return False
    s = str(pred)
    if s.startswith("龙套"):
        return False
    for mk in ("说道", "道：", "问道", "喊道", "笑道", "答道", "低声道"):
        i = t.find(mk)
        if i <= 0:
            continue
        head = t[max(0, i - 12):i]
        if s in head and ent not in head:
            return True
    return False


def _affil_of_speaker(p, ch_affil):
    """本段站在说话位的身份词 → 实体名（带归属或裸词）。

    与 `_ident_speaker` 同一套说话位判据（`GS._is_spot`）。归属取值优先级：
      ① 本段自己写了「X的<词>」→ 用本段的归属（这一处最硬）；
      ② 否则用本章该词的主归属（`_chapter_affil`）。
    后者是用户 12-15 的原话：「结合当前归属地始终在苏赛塔尼王国境内，
    就可以确定这个国王一直是同一个」——原文整章只写「国王陛下」时，
    场景归属必须顶上，否则这一层拿不到任何东西。
    """
    try:
        import generic_spot as GS
    except Exception:
        return ""
    raw = p.get("action_text")
    if raw is None:
        raw = p.get("clean") or ""
    if not raw or not GS or not GS._WORD_RE:
        return ""
    mask = GS._mask_quotes(raw)
    for m in GS._WORD_RE.finditer(mask):
        w = m.group(0)
        if w not in ch_affil or not GS._is_spot(raw, mask, m):
            continue
        own = _affil_before(raw, m.start(), w)
        a = own or ch_affil[w]
        if a:
            return a + w
    return ""


def _chapter_affil(paras, words, lex=None):
    """本章每个身份词的主归属：{词: 归属}。

    用户 12-15 的判据是「**场景归属**」，不是同句归属：整章从头到尾只写
    「国王陛下」，原文一个「X的国王」都没有，靠同句永远拿不到。

    两层：
      ① 同句归属（「X的<词>」「X<词>」），本章出现最多的那个；一章两个归属
         占第二 >= 35% 就留空（本章确实有两个人共享这个身份）；
      ② 场景归属：本章没写「X的<词>」时，用**本章提及最多的同类实体**当归属。
         关键是「同类」——国王找国名，教宗找教会。用户 12-15：
         「苏赛塔尼就是国家名，苏赛塔尼教会只是苏赛塔尼的国家教会……
          毕竟真正的教会是晨曦教会」——碰上「晨曦教会」这一章，教宗的归属
         就是晨曦教会，不会再是苏赛塔尼。

    这两条是纯计数，不看模型，任何书都能跑。
    """
    per = {}
    chap_text = []
    for p in paras or []:
        if (p.get("kind") or "") in ("blank", "onomat"):
            continue
        t = txt(p)
        if not t:
            continue
        chap_text.append(t)
        for w in words:
            if w not in t:
                continue
            for m in _affil_hits(t, w):
                per.setdefault(w, {})
                per[w][m] = per[w].get(m, 0) + 1
    out = {}
    for w, cnt in per.items():
        if not cnt:
            continue
        tot = sum(cnt.values())
        top, n = max(cnt.items(), key=lambda kv: kv[1])
        if n < 2 or tot <= 0:
            continue
        if tot - n >= n * 0.54:          # 第二归属 >= 35%
            continue
        out[w] = top

    # ② 场景归属：本章哪个专名最常和这个身份词**一起出现**，就是它的归属。
    # 判据是共现，不是后缀分类——用户 12-15 的原话：
    # 「专有名词要看出现最大的频率……用场景、归属等等信息来做专有身份判断」。
    # 本章只讲晨曦教会，教宗的归属就是晨曦教会；本章讲苏赛塔尼王国，
    # 国王的归属就是苏赛塔尼。一章里两个实体都高频、差距不够大，就留空。
    if lex and chap_text:
        # 词类配对：国王只可能属于政体，教宗只可能属于教会。不分词类就会
        # 造出「晨曦教会国王」（12-15 实测净负的根因）。
        kinds = {}
        for e in lex:
            k = _affil_kind(e)
            if k:
                kinds.setdefault(k, []).append(e)
        for w in words:
            if w in out:
                continue             # 同句归属优先，场景只补空缺
            ik = _ident_kind(w)
            pool = lex if not ik else set(kinds.get(ik) or ())
            if not pool:
                continue
            # 共现按**归属核心**匹配，不按实体全名。原文写的是「苏赛塔尼的
            # 领土」「苏赛塔尼国王」，不会写「苏赛塔尼联合王国国王」；
            # 拿全名去 count 永远是 0——这正是这一层此前对「国王」全部
            # 返回 None 的直接原因。核心 = _affil_place(实体名)。
            #
            # 核心相同的实体必须**合并计数**：词表里同时有「苏赛塔尼王国」
            # 和「苏赛塔尼联合王国」，两者核心都是「苏赛塔尼」。分开算会让
            # 同一个国名的次数被劈成两半，第 50 章因此落到 None。
            core_of = {}
            for e in pool:
                core = _affil_place(e)
                if core:
                    core_of[core] = core        # 键=核心，值=核心（直接按核心计数）
            # 第一层：同一段内共现（最硬的场景证据）。
            hits = {}
            for t in chap_text:
                if w not in t:
                    continue
                for core in core_of:
                    c = t.count(core)
                    if c:
                        hits[core] = hits.get(core, 0) + c
            # 第二层（用户 12-15 口径）：「结合当前归属地始终在苏赛塔尼
            # 王国境内，就可以确定这个国王一直是同一个」。整章只写
            # 「国王陛下」、国名全在别的段里时，同段共现是 0 或个位数——
            # 变成**整章共现**才算得出归属。实测第 40/46/48/49/50 章
            # 都是这样：国王在 12~74 段里说话，苏赛塔尼一次都不在这些段里。
            #
            # 注意触发条件是 `max < 2` 而不是 `not hits`：第 50 章同段只
            # 碰上一次「苏赛塔尼」，hits 非空却达不到阈值，旧写法直接
            # continue，整章那 8 次根本没数过——这才是它落到 None 的原因。
            if not hits or max(hits.values()) < 2:
                hits = {}
                for t in chap_text:
                    for core in core_of:
                        c = t.count(core)
                        if c:
                            hits[core] = hits.get(core, 0) + c
            if not hits:
                continue
            top, n = max(hits.items(), key=lambda kv: kv[1])
            second = max([c for e, c in hits.items() if e != top] or [0])
            if n < 2 or second >= n * 0.6:
                continue             # 证据薄，或本章两个归属都重（在两地跳）
            base = top
            if w in base:
                continue             # 「晨曦教会」里的「教」不能再造「晨曦教会教宗」
            out[w] = base
    return out


_AFFIL_PLACE_SUFFIX = ("联合王国", "王国", "帝国")
# 实体的「类型」不靠后缀分类——那正是用户 12-15 否掉的做法：
# 「晨曦教会现在与苏赛塔尼教会等价，但它不只在苏赛塔尼境内存在；
#  万一晨曦教会的教宗不是苏赛塔尼教会的教宗，按后缀归类就会错」。
# 改成：实体就是一个原文高频的专名；身份词找的是**本章与它共现**的那个实体，
# 同类判断交给共现次数本身，不由后缀决定。
_AFFIL_KIND_SUFFIX = {}


def _affil_kind(ent):
    """实体名 → 类别（政体 / 教会 / 家族领地）。纯后缀结构，不看语义。"""
    e = str(ent or "")
    for suf in ("联合王国", "王国", "帝国", "公国", "皇朝", "王庭"):
        if e.endswith(suf):
            return "政体"
    for suf in ("教会", "教团", "教廷", "教会", "审判庭"):
        if e.endswith(suf):
            return "教会"
    for suf in ("家族", "领", "一族"):
        if e.endswith(suf):
            return "家族"
    return ""


# 身份词 → 它能归属的类别。用户 12-15：「国王找国名」。
#
# 关键边界（用户 12-16 明确指出）：**只有行政划分有场景归属**——国家、省份、
# 城市、乡镇。教会、协会、教团这类组织可以横跨多个国家、多个场景（哪个国家
# 都可能有晨曦教会），它们**不是地域**，没有「当前所在地」这回事。
# 所以这张表只用来判断「某个身份词能不能被国名限定」，不参与场景时间线。
#
# 早期版本把教会/家族也写进来并让它们参与地域归属，等于假设「教宗属于当前
# 所在国的教会」——换个国家就换了教宗，这在多国共奉一个教会的世界观里是错的。
# 现在只保留政体一类；教会/家族身份词的归属交给章内的同句结构（「晨曦教会的
# 教宗」）去认，那种写法本身就是原文给的硬证据，不需要场景推断。
_IDENT_KIND = {}
for _w in ("国王", "女王", "王后", "王妃", "王子", "公主", "王女", "王储",
           "国王陛下", "女王陛下", "大公", "皇帝", "女皇", "皇后", "皇太子"):
    _IDENT_KIND[_w] = "政体"


def _ident_kind(w):
    """身份词 → 它能被哪一类**行政地域**限定；不是地域相关的返回空。"""
    return _IDENT_KIND.get(str(w or ""), "")


def _affil_place(ent):
    """实体 → 能直接接身份词的归属前缀。

    国名脱掉「王国/帝国/联合王国」——「苏赛塔尼联合王国」541 次里真正独立
    成词的是「苏赛塔尼」，用户原话也是「苏赛塔尼国王」，不会说
    「苏赛塔尼联合王国国王」。教会/家族/领地保留全名：原文就是
    「晨曦教会教宗」「卡文迪许家的领」这种写法。
    """
    for suf in _AFFIL_PLACE_SUFFIX:
        if ent.endswith(suf):
            core = ent[:-len(suf)]
            if len(core) >= 2:
                return core
    return ent


_MOVE_WORDS = ("前往", "来到", "抵达", "进入", "离开", "回到", "返回", "赶往",
               "踏上", "进军", "入侵", "逃往", "动身去", "迁往")


def _book_affil_stream(chs, words, lex=None):
    """全书**顺序**判每个身份词的归属：{章号idx: {词: 归属}}。

    米糕哥 12-16 亲定的三条规则（不是每章独立投票，是全书一条时间线）：

      ① 开场就明确主角在哪一国；没有地域变动时，默认其他国家名称不用考虑。
      ② 地域变动往往明确告知（「来到X」「前往X」）；变动之后的章节默认都在
         新国。小的跳回插叙也会告知国名，跳回主角时回到已经变动过的国家。
      ③ 时间变动、国王换人时，作者会明确指出「X国的国王」，把真名替换上，
         和原来的国王区分开；此后遇到「国王」必须对到这个角色上。

    所以是一个状态机：`cur` 是当前归属，① 由第 1 章最常出现的政体核心定，
    ② 由旁白里的移动词改写，③ 由「X的国王」这种指名直接覆盖。
    没有任何线索的章沿用 `cur`——这正是规则 ① 说的「默认其他国家不用考虑」。

    这样第 47/48 章（整章只写「国王陛下」、国名一次都不出现）也能落到
    正确归属上；而旧的 `_chapter_affil` 每章独立投票，这两章永远是 None。
    """
    if not chs:
        return {}
    if lex is None:
        lex = set()
    # 按类别分池：国王找国名、教宗找教会、伯爵找家族（用户 12-15 原话）。
    # 不分池就会造出「苏赛塔尼伯爵」「晨曦教会国王」（12-16 实测过）。
    by_kind = {}
    for e in lex:
        k = _affil_kind(e)
        if not k:
            continue
        c = _affil_place(e)
        if len(c) >= 2:
            by_kind.setdefault(k, set()).add(c)
    cores = by_kind.get("政体") or set()
    if not cores:
        return {}

    def _paras(ch):
        return [txt(p) for p in (ch.get("paragraphs") or [])
                if (p.get("kind") or "") not in ("blank", "onomat") and txt(p)]

    def _narr(ch):
        return [p.get("action_text") or "" for p in (ch.get("paragraphs") or [])
                if p.get("action_text")]

    # ① 开场：第 1 章里出现最多的政体核心
    first = _paras(chs[0])
    cnt0 = {c: sum(t.count(c) for t in first) for c in cores}
    cnt0 = {c: n for c, n in cnt0.items() if n}
    cur = max(cnt0.items(), key=lambda kv: kv[1])[0] if cnt0 else ""

    idents = tuple(w for w in words if _ident_kind(w))
    # 身份词按类别归到对应池：国王只能拿政体核心，教宗只能拿教会名。
    pool_of = {w: (by_kind.get(_ident_kind(w)) or set()) for w in idents}
    out = {}
    for ci, ch in enumerate(chs):
        texts = _paras(ch)
        # 本章主题国：出现最多的那个政体核心。③ 的指名只有落在这个国上，
        # 才算「场景换了主人」；路过的外国君主只是提及。
        # 第 40 章实测：「作为苏赛塔尼的国王，他也想如纳尔波的皇帝一样」——
        # 不设这道闸，时间线会被「纳尔波的皇帝」拽到纳尔波去。
        cnt = {c: sum(t.count(c) for t in texts) for c in cores}
        dom = max(cnt.items(), key=lambda kv: kv[1])[0] if cnt else ""
        if not cnt.get(dom):
            dom = ""

        named = None                    # ③ 本章有没有明确指名
        for t in texts:
            if named:
                break
            for w in sorted(idents, key=len, reverse=True):
                for c in sorted(pool_of.get(w) or (), key=len, reverse=True):
                    if (c + w) in t or (c + "的" + w) in t:
                        named = (w, c)
                        break
                if named:
                    break
        # ② 地域变动：只看旁白（台词里的「我要前往X」是意图，不是已发生）
        for nar in _narr(ch):
            hits = [(nar.find(mv + c), mv + c, c)
                    for mv in _MOVE_WORDS for c in cores if nar.find(mv + c) >= 0]
            if hits:
                cur = min(hits)[2]
        if named:
            w, c = named
            # 每个词都有自己的归属：本章写了「X的皇帝」，就记到「皇帝」名下。
            out.setdefault(ci, {})[w] = c
            # 只有指名落在本章主题国上，才推动整条政体时间线（规则③的本意：
            # 作者用「新的X国国王」区分新旧国王）。路过的外国君主不推动。
            if _ident_kind(w) == "政体" and c and c == dom:
                cur = c
        if cur:
            for w in idents:
                if _ident_kind(w) == "政体" and cur in (pool_of.get(w) or ()):
                    out.setdefault(ci, {}).setdefault(w, cur)
    return out


def _affil_hits(t, word):
    """一段里该词带的全部归属（可能多个）。"""
    try:
        import generic_spot as GS
    except Exception:
        return []
    if not t or not GS or not GS._WORD_RE:
        return []
    mask = GS._mask_quotes(t)
    out = []
    for m in GS._WORD_RE.finditer(mask):
        if m.group(0) != word:
            continue
        a = _affil_before(t, m.start(), word)
        if a:
            out.append(a)
    return out


def _ident_speaker(p, unique_map):
    """本段里站在说话位、且全书只指一个人的身份词 → 返回那个人。

    「国王陛下大笑道：」这种，规则拿不到人名（names 里已经没有「国王」了），
    但台账证明本书的国王只有柯尔卡迪二世一个，那这就是确定事实，不必问模型。
    """
    if not unique_map:
        return None
    try:
        import generic_spot as GS
    except Exception:
        return None
    raw = p.get("action_text")
    if raw is None:
        raw = p.get("clean") or ""
    if not raw or not GS._WORD_RE:
        return None
    mask = GS._mask_quotes(raw)
    for m in GS._WORD_RE.finditer(mask):
        w = m.group(0)
        if w in unique_map and GS._is_spot(raw, mask, m):
            return unique_map[w]
    return None


def assign(data, server=None, chapters=None, progress=None, alias_path=None,
           backend=None, roster_path=None, genre_class=""):
    """data = parse_script_docx.load_script() 的结果。

    返回 {version, source, chapters: {标题: {cast, blocks, turns}}, stats}。
    blocks 的键是行号；每条含 pred / source / cand / suggest / auto。
    alias_path 是项目目录下的「角色别名.json」，传了才读写对应表。
    backend 是统一模型后端（local_analyze.LocalServerBackend）：云端模式下
    由它带 Authorization 与模型名；不给就按 server 直连（离线实验用）。
    roster_path 是项目目录：给了且后端是云端时，让模型整体判断一次名册
    （谁是真角色），只改 cast，不动本函数产出的 blocks 判定。
    genre_class 是这本书的大风格（tone_schema.GENRE_CLASSES 的 key），只用于
    场景默认性别的作用域判定；不给就只启用不挑风格的场景组。
    """
    chs = data["chapters"]
    # 只判样章时，章号仍按全书算：第 23 章的龙套标识不能写成「第1章」。
    ch_no_by_id = {id(c): k + 1 for k, c in enumerate(chs)}
    if chapters:
        chs = [chs[i] for i in chapters if 0 <= i < len(chs)]
    use_llm = bool(server or backend)
    # 本书词表：按项目目录扫一次（有就复用），拿到本书专有的类名/地名/高频专名。
    # 用户 12-15：通用词表之外还要有本书词表，否则「木精灵/高等精灵」这类
    # 只在这本书里成立的称呼永远要靠模型去猜。
    global _BOOK_IDENT
    _BOOK_IDENT = set()
    book_terms = {}
    if alias_path:
        try:
            import role_book_terms as BT
            import role_terms as RT
            book_terms = BT.ensure(alias_path, [p for c in data.get("chapters") or ()
                                                for p in (c.get("paragraphs") or ())],
                                   RT.identity(), RT.group_core()) or {}
            _BOOK_IDENT = set(book_terms.get("identity") or ())
        except Exception:
            book_terms = {}
    # 身份词（魔女/国王/伯爵…）不当角色名：用户 12-02 定的显示名口径。
    ident_words = _ident_words()
    ident_drop, ident_unique_map = _ident_plan(alias_path)
    result, stats = {}, {"blocks": 0, "rule": 0, "model": 0, "cross": 0,
                         "manual": 0, "batches": 0, "model_fail": 0}
    for k in ("identity", "places", "people"):
        vals = book_terms.get(k) or ()
        if vals:
            stats["book_" + k] = len(vals)
    # 全书实体词表（国名/教会/家族/领地）：场景归属的环境层，只算一次。
    # 每章重算会让 22 万字的书多扫 N 遍，且结果与章无关。
    try:
        affil_lex = _affil_lexicon(data)
    except Exception:
        affil_lex = set()
    if affil_lex:
        stats["affil_lex"] = len(affil_lex)
    # 全书顺序归属状态机（米糕哥 12-16 三条规则）：开场国 → 地域变动 → 明确
    # 指名 → 其余沿用。只扫一遍全书，与章无关地算出每章每个身份词的归属。
    # 关键：它以**全书** chs 为输入，所以第 47/48 章那种整章不写国名的章
    # 也能拿到归属；按章独立投票是拿不到的。
    # 只判样章时 chs 是子集，要靠 id→全书章号 映射回状态机的下标。
    _book_ix = {id(c): k for k, c in enumerate(data["chapters"])}
    try:
        book_affil = {} if os.environ.get("MIGAO_STREAM_AFFIL") == "0" else _book_affil_stream(
            data["chapters"], (ident_drop or set()) | _ident_words(),
            lex=affil_lex)
    except Exception:
        book_affil = {}
    if book_affil:
        stats["affil_chapters"] = len(book_affil)
    # 上次用户手改过的块，重判时带回来（规则一改就整本重算，不能让用户白改）。
    prev_manual = _manual_prev(roster_path)
    if prev_manual:
        stats["manual_prev"] = sum(len(v) for v in prev_manual.values())
    catalog = None      # 全书角色发现：只在遇到「无角色表」的原稿时算一次
    used_discover = False   # 走过发现路径才重定档，别覆盖外部层级表的精校结果
    # 全书名册只算一次，之后每批都带上——这是给 4B 模型的「全书视野」。
    roster = _roster(data) if (use_llm and len(chs) > 1) else []
    if roster:
        stats["roster"] = len(roster)
    # 场景层建清单要的是**全书名册**，跟用不用模型无关（默认开，
    # MIGAO_SCENE_FIRST=0 仅用于 A/B 关闭）。
    # backend=None 时 roster 是空的（上面按 use_llm 算），但正文里能发现 61 个
    # 人名；不发现的话场景表永远只有本章那几个人，清单等于没用。
    scene_book = []
    if os.environ.get("MIGAO_SCENE_FIRST") != "0":
        try:
            import role_discover as RD0
            cat0 = RD0.discover(data)
            scene_book = [r.get("name") for r in cat0 if r.get("name")]
            stats["scene_book"] = len(scene_book)
        except Exception as exc:
            stats["scene_book_err"] = str(exc)[:60]
    if roster and not scene_book:
        scene_book = [r.get("name") for r in roster if r.get("name")]
    # 系统声部是网文的强制默认角色（用户 12-15）：「系统」在第一次碰上之前
    # 全书都发现不出来，但它是【】面板的合法归属方。没有它，所有【】块在
    # 首章会全部判不出；有了它，除非后文出现「系统与非主角互动」的明确反证，
    # 一律按系统算——这是基础正确率的一部分，不能当成错误。
    if "系统" not in scene_book:
        scene_book.append("系统")
    # 场景内指称解析（2026-12-18）：全书只建真名多维档案；解析严格按场景。
    scene_prof = {}
    if os.environ.get("MIGAO_SCENE_REF") != "0" and scene_book:
        try:
            import scene_ref as SR1
            scene_prof = SR1.build_profiles(data.get("chapters") or [], scene_book)
            stats["scene_ref_names"] = len(scene_prof)
        except Exception as exc:
            stats["scene_ref_err"] = str(exc)[:60]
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
    # 待定名的特征核 → 已用名。跨章共用：「身穿兜帽的女子」和「身穿兜帽的人」
    # 是同一个打扮，模型在不同章可能给出不同的人形名词尾，要归到同一个名字上，
    # 否则角色表里会凭空多出一个人，后文也没法一次并掉。
    pn_core = {}
    # 本场景里作为独立称呼保留的专有称号/场景规范名，收尾的全局别名归一不得
    # 用全书对应表把它们改回别处的真名（否则「紫塔之主」会被写成「阿道夫」）。
    scene_keep_names = set()
    paras_map = {}          # 章标题 → 段落：终补要判场景与间距
    prev_cast = []          # 上一章的角色表：跨章在场延续用
    for ci, ch in enumerate(chs, 1):
        ch_no = ch_no_by_id.get(id(ch), ci)
        paras = ch["paragraphs"]
        # 「系统」必须留在名字表里：系统面板要判成系统块，过滤掉会让自动层白丢一类。
        names = [e["name"] for e in (ch.get("cast") or []) if e.get("name")]
        # 身份词不当显示名：台账证明「魔女/伯爵/公爵」这类词指多个人时，把它们从
        # 角色表里退出来——否则角色表会多出一条 143 句的「魔女」，而它并不是一个人。
        # 唯一指代的词（本书事实上只有柯尔卡迪二世一个国王）在这里顺带换成真名。
        if not names:
            # 没有【角色-性别】前缀的纯文本（用户常直接拿 txt 建项目）：
            # 以前整章 continue，界面就只剩空白——没有章节、没有正文、没法标。
            # 现在先从正文里发现角色，再照样产出可复核的块。
            if catalog is None:
                import role_discover as RD
                catalog = RD.discover(data)
            found = RD.cast_for_chapter(paras, catalog) if catalog else []
            found = _carry_cast(found, prev_cast, paras)
            if found:
                ch["cast"] = found
                names = [e["name"] for e in found]
                used_discover = True
                stats["discovered"] = stats.get("discovered", 0) + len(found)
            else:
                stats["no_cast"] = stats.get("no_cast", 0) + 1
        # 剔除必须放在发现层之后：txt 原稿没有角色前缀，cast 是刚发现的，早一步剔
        # 等于剔了个空表，发现层再把「魔女/国王」放回来。
        if ident_drop and names:
            hit = [n for n in names if n in ident_drop]
            if hit:
                keep = [e for e in ch["cast"] if e.get("name") not in ident_drop]
                have = set(e.get("name") for e in keep)
                for n in hit:
                    tgt = ident_unique_map.get(n)
                    if tgt and tgt not in have:
                        old_e = next((e for e in ch["cast"]
                                      if e.get("name") == n), {}) or {}
                        keep.append({"name": tgt, "cv": "",
                                     "gender": old_e.get("gender") or "",
                                     "desc": old_e.get("desc") or "", "lines": "",
                                     "level": old_e.get("level") or "次要配角"})
                        have.add(tgt)
                ch["cast"] = keep
                names = [e["name"] for e in keep]
                stats["ident_dropped"] = stats.get("ident_dropped", 0) + len(hit)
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
        # 「系统」是强制默认角色（用户 12-15）：【】面板在第一次出现时，全书
        # 发现层还没见到「系统」这个词，本章 cast 里就没有它，decide 会把整章
        # 【】判成未定。网文里【】默认就是系统面板，先把它补进本章名字表。
        if "系统" not in names:
            names.append("系统")
            ch.setdefault("cast", []).append(
                {"name": "系统", "cv": "", "gender": "", "lines": "",
                 "desc": "系统声部（面板/提示）", "level": "系统声部",
                 "is_extra": True})
        # 本章每个身份词的唯一归属（用户 12-15 规则）：归属不变 → 同一实体。
        aff_words = (ident_drop or set()) | set(generic or ())
        if os.environ.get("MIGAO_CHAFFIL") == "0":
            aff_words = set()
        try:
            ch_affil = (_chapter_affil(paras, aff_words, lex=affil_lex)
                        if aff_words else {})
        except Exception:
            ch_affil = {}
        # 全书顺序状态机的结论优先：它是按米糕哥三条规则算的时间线，
        # 章内投票只在它没有结论时兜底（例如全书一个政体都没识别出来）。
        _bk = book_affil.get(_book_ix.get(id(ch), -1)) or {}
        if _bk:
            ch_affil = dict(ch_affil, **_bk)
        aff_new = set()
        chapter_spans = _scene_spans(paras)
        _scene_temp = {}       # 场景序号 -> 本场景临时绑定的真名（换场释放）
        ref_names = list(dict.fromkeys(list(scene_book or []) + list(names)))
        _ref_get = (_scene_ref_getter(paras, chapter_spans, ref_names, scene_prof)
                    if scene_prof and ref_names else None)
        for i, p in enumerate(paras):
            if not _is_block(p):
                continue
            stats["blocks"] += 1
            # 拟声词不是对白（用户 12-02）：轰/咔嚓/嗖/噗嗤 是物体、自然或动作
            # 发出的声音，没有「谁说的」这回事。块本身照原样留着（画本里还要
            # 出现），只是不判归属、不进回合、不算台词数——它走音效通道。
            if p.get("speech_kind") == "onomat":
                blocks[i] = {"line": p["line"], "kind": p["kind"], "text": txt(p)[:160],
                             "pred": UNK, "source": "拟声", "why": "拟声词，不是对白",
                             "cand": [], "suggest": UNK, "auto": False,
                             "labeled": False, "speech_kind": "onomat"}
                stats["onomat"] = stats.get("onomat", 0) + 1
                continue
            _rmap = {}
            if _ref_get is not None:
                _sk_tmp = _scene_of(chapter_spans, p.get("line"))
                _r3 = _ref_get(_sk_tmp)
                _rmap, _rtitles = _r3[0], _r3[1]
                _rcast = _r3[2] if len(_r3) > 2 else []
                if _rtitles:
                    scene_keep_names.update(_rtitles)
                for _tn in (_rcast or ()):
                    if _tn not in names:
                        _g0 = ""
                        try:
                            import role_gender as _RG0
                            _g0 = _RG0.name_rule(_tn) or _RG0.name_hint(_tn) or ""
                        except Exception:
                            pass
                        ch.setdefault("cast", []).append(
                            {"name": _tn, "cv": "", "gender": _g0,
                             "desc": "场景临时绑定", "lines": "",
                             "level": "次要配角", "is_extra": False})
                    if _sk_tmp >= 0:
                        _scene_temp.setdefault(_sk_tmp, [])
                        if _tn not in _scene_temp[_sk_tmp]:
                            _scene_temp[_sk_tmp].append(_tn)
            _narr_p = p.get("action_text")
            if _narr_p is None:
                _narr_p = txt(p) or ""
                _sp0 = p.get("speech_text") or ""
                if _sp0:
                    _narr_p = _narr_p.replace(_sp0, "")
            # 规则层只让「本段叙述里实际出现的称呼」参与；整场景注入会误伤
            # 纯对白/无关块（12-18 ch27/39 实测）。
            _rmap_n = {sf: nm for sf, nm in _rmap.items()
                       if sf in (_narr_p or "")
                       and not isinstance(nm, (set, frozenset, list, tuple))}
            _rule_names = list(names)
            for _sf0 in _rmap_n:
                if _sf0 not in _rule_names:
                    _rule_names.append(_sf0)
            pred, why = role_rules.decide(p, i, paras, _rule_names)
            if pred in _rmap_n:
                pred = _rmap_n[pred]
            _pair_co = []
            _pg = _scene_group_speaker(p, i, paras, _rmap)
            if _pg:
                pred, why = _pg[0], "场景双人绑定"
                _pair_co = list(_pg[1:])
                stats["scene_pair"] = stats.get("scene_pair", 0) + 1
            # 12-14 新增（MIGAO_CROWD_SPLIT=1，默认关）：规则层最后那条兜底
            # 「本章唯一角色」会把群众喊话回填给主角——本章名册只有一个实名时，
            # 任何判不出的台词都会落到他头上（侵蚀游戏 297/307 就是这种块）。
            # 群众台词弃权，交给下游 _fill_unowned（那里同样过了闸门）落龙套。
            if (pred and why == "本章唯一角色"
                    and os.environ.get("MIGAO_CROWD_SPLIT") == "1"
                    and _crowd_line(paras, i, names, pred)):
                pred, why = None, "群众台词"
            if pred in generic:
                pred, why = None, "泛称不判"
            # 身份词不能占 pred（用户 12-02：同时有人名和身份时优先人名）。
            # 占了就会被当成一个人名在回合里继承，一路传给后面几十句。
            # 只用 ident_drop（台账已证明指多人的词）：没证据的词保持原样，
            # 否则会出现「cast 里挂着这个角色、台词却一句不剩」的空角色。
            # 群体声部例外：本段/邻段有「士兵们/齐声/纷纷」这类旁证时，pred 稍后
            # 会被归一成「众士兵」——那是一群人齐声说话的真实声音实体，不是拿
            # 类名顶替某个人。加了「…道：」的明确归属就不算群体。
            if pred in ident_drop:
                as_group = (pred in _group_core_words() and _plural_near(paras, i)
                            and not _attributed_here(txt(p)))
                if not as_group:
                    pred, why = None, "身份词待定"
            if not pred:
                hit = _ident_speaker(p, ident_unique_map)
                if hit:
                    pred, why = hit, "身份词唯一指代"
                    stats["ident_fill"] = stats.get("ident_fill", 0) + 1
            # 用户 12-15 亲定的规则：「国王」这类裸身份词先用**归属**立实体——
            # 「苏赛塔尼国王」在归属地不变时一直指同一个人；场景/归属一变
            # （主角加冕、换了教会）就是另一个人（`_chapter_affil`）。
            #
            # 关键修正（12-16）：触发条件原来是 `not pred`，而「国王」恰恰是
            # 规则**判出来了**的裸身份词，于是这一步对全书 163 句「国王」
            # 一次都没跑过。现在两种入口都进：
            #   ① 规则什么都没判（not pred）→ 从本段说话位取归属词；
            #   ② 规则判出了**裸身份词**（pred 有词、且该词本身在身份词表里）
            #      → 直接把这个裸词升级成「归属+词」，例如 国王→苏赛塔尼国王。
            # ② 是本轮的主体：它把「通用身份」变成「专有身份」，此后同一个
            # 归属下永远是同一个实体，换了国家就是另一个实体，不会再串。
            if ch_affil and os.environ.get("MIGAO_IDENT_AFFIL") != "0":
                # ②' 说话位身份词优先（12-16 实测：前 50 章改对 6、改错 0）。
                # 真值把「国王陛下大笑道：」这种旁白写明说话人的块直接标「国王」，
                # 而规则层经常先把它判给「接续」的前一句主语或落成龙套。这里
                # 只要本段说话位站着某个身份词，就用「归属+身份词」覆盖**弱来源**。
                # 强来源（同句主语/自我介绍/模型）不动：那是更硬的证据。
                #
                # 只做**政体类**（国王/女王/皇帝…）：这一类有"一个国家只有一个"
                # 的硬约束，归属+词才真的指向一个人。教会/家族类可以做，但
                # 「老师」「魔女」这种泛称一旦被拼成「苏赛塔尼老师」并写进 cast，
                # 角色表就多出一个不存在的人，第 1 章的回合推断当场失效
                # （12-16 实测：整个第 1 章 5 块从对变错）。所以其余身份词不碰。
                if (os.environ.get("MIGAO_SPK_AFFIL") != "0"
                        and _ident_kind(_affil_speaker_word(p, ch_affil)) == "政体"
                        and _is_weak_source(why)):
                    ent = _affil_of_speaker(p, ch_affil)
                    if ent and not _attributed_elsewhere(txt(p), ent, pred):
                        pred, why = ent, "身份词按归属"
                        stats["ident_affil"] = stats.get("ident_affil", 0) + 1
                        if ent not in names:
                            aff_new.add(ent)
                elif (not pred
                      and _ident_kind(_affil_speaker_word(p, ch_affil)) == "政体"):
                    ent = _affil_of_speaker(p, ch_affil)
                    if ent:
                        pred, why = ent, "身份词按归属"
                        stats["ident_affil"] = stats.get("ident_affil", 0) + 1
                        aff_new.add(ent)
                elif str(pred) in ch_affil and _ident_kind(pred) == "政体":
                    # 本段自己写了「苏赛塔尼国王」时优先用本段的归属，
                    # 否则用本章的主归属（第 46 章 34 段讲国王、国名在别的段）。
                    own = _affil_of_text(txt(p), str(pred))
                    base = own or ch_affil.get(str(pred)) or ""
                    if base:
                        ent = base + str(pred)
                        if ent not in names:
                            aff_new.add(ent)
                        pred, why = ent, "身份词按归属"
                        stats["ident_affil"] = stats.get("ident_affil", 0) + 1
            if pred and role_rules.is_vocative(p.get("speech_text") or "", pred):
                pred, why = None, "呼语否决"
            # 规则层从台词里认出的人名（「我叫阿普顿.绿叶」）而本章角色表里没有：
            # 发现层把他记成了泛称「木精灵」，靠自报姓名才浮出来。这是确定事实，
            # 必须补进 cast——否则页面下拉选不到、角色表缺人、成品画本里这行是
            # 一个查无此人的名字。层级先给次要配角，relevel 再按台词数重定。
            if pred and why == "自我介绍" and pred not in names:
                ch.setdefault("cast", []).append(
                    {"name": pred, "cv": "", "gender": "", "desc": "",
                     "lines": "", "level": "次要配角"})
                names.append(pred)
                info[pred] = ""
                stats["intro_new"] = stats.get("intro_new", 0) + 1
            if pred:
                pred = _full_form(pred, txt(p), names)
            rec = {"line": p["line"], "kind": p["kind"], "text": txt(p)[:160],
                   "pred": pred or UNK, "source": "规则" if pred else UNK,
                   "why": why, "cand": [], "suggest": UNK, "auto": bool(pred),
                   "labeled": bool((p.get("speakers") or [None])[0]),
                   "speech_kind": p.get("speech_kind") or ""}
            if pred and _pair_co:
                _co2 = [c for c in _pair_co if c and c != pred]
                if _co2:
                    rec["co_speakers"] = _co2
            if pred:
                lab[i] = (pred, why)
                stats["rule"] += 1
            blocks[i] = rec

        # 用户手改过的块：直接恢复，不再交给模型（模型会把它当没判过的重新猜，
        # 改一条丢一条，用户白改）。放在 unknown 之前，模型就看不见这些行了。
        man = prev_manual.get(ch["title"]) or {}
        if man:
            for b in blocks.values():
                nm = man.get(b["line"])
                if nm:
                    b["pred"], b["source"], b["auto"] = nm, "人工", False
                    stats["manual_keep"] = stats.get("manual_keep", 0) + 1

        # 本章明写不说话的人：候选里剔掉，模型硬选也挡掉（见 _mute_names）
        mute = _mute_names(paras, list(names))
        if mute:
            stats["mute"] = stats.get("mute", 0) + len(mute)
        unknown = [i for i, b in blocks.items()
                   if b["pred"] == UNK and b["kind"] != "system"
                   and b.get("source") != "拟声"]
        text_by_line = {p["line"]: txt(p) for p in paras}
        line2i = {p["line"]: i for i, p in enumerate(paras)}
        # 场景切分已在本章规则循环前算好（chapter_spans），这里直接复用。
        k = 0
        while k < len(unknown) and use_llm:
            grp = [unknown[k]]
            k += 1
            while k < len(unknown) and len(grp) < BATCH_UNK \
                    and unknown[k] - grp[0] <= MAX_SPAN:
                grp.append(unknown[k])
                k += 1
            # 候选池按**场景**给，不给全书名册（12-15 用户口径）。
            _spans = chapter_spans
            _sk = _scene_of(_spans, paras[grp[0]].get("line")) if _spans else -1
            _sp = (_scene_people(paras, blocks, _spans, _sk, names)
                   if _spans else None)
            # 本场景的**全部段落**，不只是本回合前后 8 段：用户 12-17 定的是
            # 「场景里所有的人都列出来」。实测 738 块判错里 348 块（47.2%）的
            # 正确答案根本不在候选池（ch25 司祭少年、ch17 费奇）。
            _six = None
            if _spans and _sk >= 0:
                _lo, _hi = _spans[_sk][0], _spans[_sk][1]
                _six = [j for j, q in enumerate(paras)
                        if _lo <= (q.get("line") or 0) <= _hi]
            _rmap = _ref_get(_sk)[0] if _ref_get is not None else {}
            cand, no2line, prompt = _batch(paras, names, lab, grp, info, freq,
                                           None, desc_hint, mute=mute,
                                           scene_people=_sp, scene_ix=_six,
                                           ref_map=_rmap)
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
                    if _rmap:
                        who = _rmap.get(who, who)
                    # 模型判定「这段引号里不是话，是物体发出的声音」。
                    # 只在规则没判成人声、且不是纯人声（哈哈哈/啊/嗯）时接受——
                    # 用户口径（12-02）：笑声、惊叫是角色的对白，不能划成拟声。
                    if who in ("音效", "拟音", "声音"):
                        if b["pred"] == UNK and b.get("speech_kind") != "voice":
                            b["source"] = "拟声"
                            b["why"] = "模型判为拟声，不是对白"
                            b["speech_kind"] = "onomat"
                            b["suggest"] = UNK
                            stats["onomat_model"] = stats.get("onomat_model", 0) + 1
                        continue
                    if who in ident_drop:
                        # 模型写了身份称呼：全书只指一个人时换成真名，否则留空。
                        who = ident_unique_map.get(who) or UNK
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
                    if who in mute:
                        # 原文明写他这一段不发一言（第 19 章拉弥娅），就算模型
                        # 硬选了他也要挡掉——交给后面的待定指称重新落名。
                        who = UNK
                    # 候选池只给场景内的人（12-15），但闸门不能因此收窄成
                    # 「只认候选」：模型自己认出本章名册里的人（候选里没有、
                    # 原文也确实有这个人），那是有依据的判断，不该被打回未定。
                    # 12-15 selftest 实测：候选只剩「甲」时，模型答的「乙」
                    # 被这道闸门吞掉，suggest 变回「未定」。
                    ok = (who != UNK and who not in _KIN_NAMES
                          and who not in _CAND_BAD_WORD
                          and (who in cand or grp or who in names
                               or (who in blob_ch and _plausible_name(who))))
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
        # 场景参与者表在这里算一次，供整章的交替推断与代称解析共用
        # （用户口径：对白也按场景判，不按章）。
        scene_spans = chapter_spans
        scene_tab = {}
        outer_prev = None
        for turn in _turns(paras, blocks):
            sk = _scene_of(scene_spans, paras[turn[0]].get("line"))
            if sk not in scene_tab:
                scene_tab[sk] = _scene_people(paras, blocks, scene_spans, sk,
                                              names) if scene_spans else []
            alt = _alt(turn, blocks, names, outer_prev, paras,
                       scene_people=scene_tab[sk] if scene_spans else None)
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

        # 交叉建议 / 回合推断 已经是判定的答案，从前只写 suggest：画本读 pred、
        # 标注稿读 suggest，同一句话在两份成品里就成了两个人（12-04 实测）。
        # 现在统一落到 pred，source 保留原标记，页面仍按低置信筛得出来给人复核。
        for b in blocks.values():
            if b["pred"] != UNK:
                continue
            sg = str(b.get("suggest") or "").strip()
            if not sg or sg == UNK or sg in (generic or set()):
                continue
            if b.get("source") not in ("交叉建议", "回合推断", "建议", "模型建议"):
                continue
            b["pred"] = sg
            stats["promote"] = stats.get("promote", 0) + 1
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
                if v in _group_core_words():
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

        # 待定角色名必须先于补位：还判不出人的对白，按「先外貌、后场景」落
        # 一个有区分度的名字。若先走 _fill_unowned，上一句的德亚/柯尔卡迪会把
        # 花园监视者、身份词待定句全部接走，特征名根本没机会出现（12-07）。
        # 只写 pred 不动其余字段；后面真名一露，role_alias.feature_merge 会按
        # 特征把它整体并过去（角色级合并，不逐句回填）。
        pn_add = []
        for i, b in blocks.items():
            if b["kind"] not in ("dialogue", "mixed", "inner", "speech_cont"):
                continue
            if b["pred"] != UNK or b["suggest"] != UNK:
                continue
            # 群众台词不落实名：MIGAO_CROWD_SPLIT 打开时这路也要跳过，否则
            # 「群众喊话」先被赐一个特征名，兜底闸门再准也拦不住。待定名只来自
            # 「外貌/场景」叙述，所以这里不传 who——没有可继承的说话人。
            if (os.environ.get("MIGAO_CROWD_SPLIT") == "1"
                    and _crowd_line(paras, i, names)):
                continue
            nm = pending_name(paras, i)
            if not nm:
                continue
            core = _pn_core(nm)
            if core and core in pn_core:
                nm = pn_core[core]       # 同一特征核复用同一个名字
            elif core:
                pn_core[core] = nm
            b["pred"] = nm
            b["source"] = "待定"
            b["why"] = ((b.get("why") or "") + "·待定指称").strip("·")
            if nm not in pn_add:
                pn_add.append(nm)
            stats["pending_named"] = stats.get("pending_named", 0) + 1
        # 按归属判出的身份实体（「苏赛塔尼国王」）必须进角色表，否则页面下拉
        # 选不到、成品画本印刷出查无此人的名字。层级先给次要配角，relevel 会按
        # 实际台词数重定。
        if aff_new:
            have = {e.get("name") for e in (ch.get("cast") or [])}
            for n in sorted(aff_new):
                if n in have:
                    continue
                ch.setdefault("cast", []).append(
                    {"name": n, "cv": "", "gender": "", "lines": "",
                     "desc": "身份称呼（按归属的实体）", "level": "次要配角"})
                have.add(n)
                names.append(n)
            stats["ident_affil_new"] = stats.get("ident_affil_new", 0) + len(aff_new)
        if pn_add:
            have = {e.get("name") for e in (ch.get("cast") or [])}
            for n in pn_add:
                if n in have:
                    continue
                ch.setdefault("cast", []).append(
                    {"name": n, "cv": "", "gender": "", "lines": "",
                     "desc": "待定指称（真名后文才出现）", "level": "龙套",
                     "is_extra": False})
                have.add(n)
                names.append(n)

        # 场景优先补位（默认开，MIGAO_SCENE_FIRST=0 仅用于 A/B 关闭）：
        # 整场参与者表 + 场景内对白链一次性裁决，不按对白句数截断。
        # 必须排在 _fill_unowned 之前——后者是句子口径的近邻补位，先跑就把
        # 场景链砍断了。
        if os.environ.get("MIGAO_SCENE_FIRST") != "0":
            try:
                import scene_assign as SA
                # 建清单必须用全书名册：本章 cast 常常只有一两个人，场景里
                # 其他角色不在册，names_in 抓不到，表就空（见 probe_roster_build）。
                book_names = scene_book or names
                SA.fill_scene_first(paras, blocks, stats, names,
                                    book=book_names, spans=chapter_spans)
            except Exception as exc:
                stats["scene_err"] = str(exc)[:80]
        # 兜底：交替与模型都没给名字的对白，只有连续对白才接相邻说话人。
        # 一句对白都不能留「未定」——漏掉的话配音整句不念（12-04）。
        _fill_unowned(paras, blocks, stats,
                      set(generic or ()) | set(ident_drop or ()),
                      chapter_no=ch_no, names=names,
                      genre_class=genre_class)
        # 纯外貌特征名的兑现（用户 12-17）：必须排在所有补位之后——它要看到
        # 场景内**最终**谁在说话，才知道称谓/点名组指的是谁。
        if os.environ.get("MIGAO_NO_FEAT_BRIDGE") != "1":
            _bridge_features(paras, blocks, stats, names, book=scene_book,
                             ch_no=ch_no)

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
        paras_map[ch["title"]] = paras
        result[ch["title"]] = {
            "cast": [{"name": e.get("name"), "cv": e.get("cv"), "gender": e.get("gender"),
                      "level": e.get("level"), "desc": e.get("desc")}
                     for e in (ch.get("cast") or [])
                     if e.get("name") not in generic],
            "blocks": {str(b["line"]): b for b in blocks.values()},
            "turns": turns,
        }
        prev_cast = [dict(e) for e in (ch.get("cast") or [])]
        if progress:
            progress(ch["title"], stats)
    # 别名归一必须排在重定档之前：同一个人的台词数要先并到一起，
    # 否则层级会按拆开的数目算（「亚伯」和「亚伯.杜瓦尔」各算各的章数）。
    # 对应表（role_alias）是唯一真源：结构归一（写法）+ 自称合并（描述性指称）。
    try:
        import role_alias as RAL
        tab = RAL.Table(alias_path)
        ast = RAL.resolve({"chapters": result}, data, tab, save=bool(alias_path),
                          keep_names=scene_keep_names)
        if ast.get("applied"):
            stats["merged"] = ast["applied"]
        # 对应表是唯一真源，但判定结果里的 pred/cast 还写着**旧写法**。
        # 「帕林首相」刚被结构归一并进「帕林子爵」，画本前缀却还是「帕林首相」，
        # 角色表里就多出一条只有一句台词的重复角色。这里统一走一遍 canon，
        # 和页面里的改名（renameRole）是同一件事，只是由规则自动做。
        n_canon = 0
        for _ch in result.values():
            keep, have = [], set()
            for _e in (_ch.get("cast") or []):
                _n = (_e or {}).get("name")
                if not _n:
                    continue
                _c = tab.canon(_n)
                if _c != _n:
                    n_canon += 1
                if _c in have:
                    continue
                have.add(_c)
                _e["name"] = _c
                keep.append(_e)
            _ch["cast"] = keep
            for _b in (_ch.get("blocks") or {}).values():
                for _k in ("pred", "suggest"):
                    _v = (_b or {}).get(_k)
                    if _v and _v in tab.aliases and _v not in scene_keep_names:
                        _b[_k] = tab.canon(_v)
                        n_canon += 1
                _cand = (_b or {}).get("cand") or []
                if _cand:
                    _b["cand"] = [tab.canon(x) for x in _cand]
        if n_canon:
            stats["alias_canon"] = n_canon
        stats["alias"] = {k: v for k, v in ast.items() if k != "applied"}
        stats["alias_unresolved"] = len(tab.unresolved)
    except Exception:
        # 对应表出问题绝不能挡住判定结果，退回原来的结构归一
        merged = _merge_aliases({"chapters": result})
        if merged:
            stats["merged"] = len(merged)
    # 前向粘连词（「德亚并/德亚也是/德亚当即」）要在对应表之外单独清一遍：
    # 对应表认的是写法与自称，不看切词事故。只切「真名 + 纯虚词尾巴」，
    # 且必须在真名已在册时才会命中（不会凭空造名字）。
    _deglue(result, stats)
    # 收尾兜底：发现层、模型的「名单外名字」、别名合并都可能把身份词又放回
    # cast 或 pred。这里按同一口径再清一遍——身份词不是人名，不占 pred、
    # 不占角色表；唯一指代的换成真名，其余留空等人工/下一轮判。
    # 第二条判据：登记不足 3 处的身份词（银龙/典狱长/高等精灵）台账没有证据，
    # 但看台词来源就知道——一句「…道：」都没有，全靠交替继承。那不是一个人在
    # 说话，是被当成锚点一路传下去的类名。要求「零句规则判出」才剔，宁可少剔。
    _idw = _ident_words()
    _srcs = {}
    for ch in result.values():
        for b in (ch.get("blocks") or {}).values():
            p = str((b or {}).get("pred") or "").strip()
            if p:
                _srcs.setdefault(p, []).append((b or {}).get("source"))
    extra_drop = set()
    for n, ss in _srcs.items():
        if (n in _idw and n not in ident_drop and len(ss) >= 5
                and not any(x == "规则" for x in ss)):
            extra_drop.add(n)
    drop_all = set(ident_drop) | extra_drop
    if extra_drop:
        stats["ident_inherited"] = len(extra_drop)

    if drop_all:
        for ch in result.values():
            keep, have = [], set()
            for e in (ch.get("cast") or []):
                n = (e or {}).get("name")
                if n in drop_all:
                    tgt = ident_unique_map.get(n)
                    if tgt and tgt not in have:
                        e = dict(e)
                        e["name"] = tgt
                        keep.append(e)
                        have.add(tgt)
                    continue
                keep.append(e)
                have.add(n)
            ch["cast"] = keep
            for b in (ch.get("blocks") or {}).values():
                if not isinstance(b, dict):
                    continue
                for k in ("pred", "suggest"):
                    v = str(b.get(k) or "").strip()
                    if v in drop_all:
                        b[k] = ident_unique_map.get(v) or UNK
                if b.get("source") == "拟声":
                    b["pred"] = UNK
                    b["suggest"] = UNK

    # 经过银白发链（feature_identities / scene_spec_identities）之后仍然是
    # 纯外貌特征名的，才认定「这个名字不成立」。必须在 _final_fill 之前：
    # 这些块的 suggest 常是更好的答案，让补位顺手提上来。
    _drop_feature_names(result, paras_map, stats)

    # 身份词清理刚把一批 pred 打回未定，这里补回来（必须在 drop_all 之后）。
    _final_fill(result, stats, paras_map)

    if used_discover:
        # 纯文本路径：层级要按判定后的真实台词数/出场章数重算一遍，
        # 发现阶段那点数只是句法证据的计数，不是最终的口径。
        relevel({"chapters": result}, len(data["chapters"]))   # 只判样章时也要按全书章数算档位    # 名册复核（用户 11-26 定的流程）：规则给候选 → 模型整体判断「谁是真角色」。
    # 名册复核：**云端与本地走同一条路径**（12-16 修）。
    # 原实现带 `not grammar_ok` 条件，只在云端跑，本地 4B 直接跳过——这导致
    # 两边测试拿到的数据不是同一份，任何云端/4B 对比都不成立（用户亲自过问
    # 才发现的）。名册复核的 prompt 只有几十行文本，4B 窗口完全装得下，
    # 真正装不下的是整章正文，不是这一层。
    if roster_path and backend is not None:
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
    # 匿名头衔三条判据（用户 12-13 重申）：纯身份词当角色名，必须同时满足
    # 「专指（全书只指一个人）+ 对白 >5 句 + 出场 >1 章」，缺一即落龙套。
    # 必须在收口之前跑：落成龙套的行要走集体分桶，不能各章散着。
    # MIGAO_NO_BARE_DEMOTE=1：保留裸身份词当角色名（真值把国王/教宗/大祭司
    # 本身当角色名用了 500+ 块，降级成龙头会把这些全变成「实名→龙套」）。
    # 默认仍降级，等 A/B 结果确认后再定默认值。
    if os.environ.get("MIGAO_NO_BARE_DEMOTE") != "1":
        _demote_bare_titles(result, stats, paras_map, genre_class, data)

    # 最终收口：章节龙套只是判定过程的临时名，交付时并成两个群众声部。
    # 放在名册复核之后，避免复核层再从 cast 里看到几百个临时角色。
    _collapse_lobby(result, stats, paras_map)

    # 后叙归属：对白单元后紧跟的叙述（句首主语+说话动词）明确给出说话人。
    try:
        _post_narration_attr(result, stats, paras_map)
    except Exception as e:
        stats["post_narr_error"] = str(e)[:80]
    try:
        _pre_narration_attr(result, stats, paras_map)
    except Exception as e:
        stats["pre_narr_error"] = str(e)[:80]
    # 呼语修正：pred 在台词里是称呼对方（“德亚大人，…”），不是说话人。
    try:
        _vocative_attr(result, stats, paras_map)
    except Exception as e:
        stats["voc_chg_error"] = str(e)[:80]
    # 身份/代词引导归属：mixed 段“听见她说道”“王后…道”“他…道”回指上段，
    # 以及前叙冒号句、后叙缺册身份主语的窄口径归属。
    try:
        _role_narration_attr(result, stats, paras_map)
    except Exception as e:
        stats["role_narr_error"] = str(e)[:80]
    # 单元强归属同步：speech_cont 已有强归属而根块仍是别人时，根块跟随。
    try:
        _sync_unit_strong(result, stats, paras_map)
    except Exception as e:
        stats["unit_sync_error"] = str(e)[:80]

    # 纯对白链两人交替：模型/规则常把连续问答判成同一人，或答句起始人
    # 接错（上一句是甲，下一句仍判甲）。只在链内已有相邻同人重复时纠正，
    # 本来就在交替的链不动。
    try:
        _turn_alternate(result, stats, paras_map)
    except Exception as e:
        stats["turn_alt_error"] = str(e)[:80]
    # 多人齐说：导语「X和Y异口同声道」/「X（Y）」/「X与Y姐妹」+「两位…」→
    # 在块上追加 co_speakers（pred 仍是第一人，渲染拼多前缀，不许影响交替链）。
    try:
        _attr_multi_speaker(result, stats, paras_map)
    except Exception as e:
        stats["multi_spk_error"] = str(e)[:80]

    # 身份台账（role_identity）：只读产出报告，不改 pred。写回开关
    # MIGAO_IDENTITY_APPLY 已删（纯规则 A/B 与基线完全一致，属于无效开关；
    # 12-04 直接写回还改错 1693 行，造出「被国王」这类假角色名）。
    _id_rep = None
    try:
        import role_identity as _RI
        _id_rep = _RI.build(result, data, apply_changes=False)
        stats["identity"] = {"enabled": False, "report": _id_rep["report"]}
    except Exception as e:
        stats["identity"] = {"enabled": False, "error": str(e)[:200]}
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


def _manual_prev(pdir):
    """上次判定里用户手改过的块（source=人工）→ {(章标题, 行号): 名字}。

    用户在页面上点「重判全书」时整本重判。用户手改的那几句必须带回来，
    否则每次调规则都把他改过的内容冲一遍——「不改用户数据」是硬约束。
    这份记录不吃 VERSION 判断：旧版本的结果恰恰是唯一的手改来源。
    """
    if not pdir:
        return {}
    p = os.path.join(pdir, CACHE_NAME)
    if not os.path.exists(p):
        return {}
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return {}
    out = {}
    chs = d.get("chapters") or {}
    if isinstance(chs, list):
        chs = {c.get("title"): c for c in chs}
    for title, ch in chs.items():
        bb = out.setdefault(title, {})
        for b in (ch.get("blocks") or {}).values():
            nm = b.get("pred")
            if b.get("source") == "人工" and nm and nm != UNK:
                bb[b.get("line")] = nm
    return out


def load(pdir):
    """读角色判定缓存。**旧版本也照读，不因版本号拒读。**

    版本号只用于在日志/页面上提示「这份是旧规则判的」，是否重判由用户点
    才跑（12-12 用户定：判定哪本书、什么时候判，不该被规则升级自动绑定）。
    过去按版本号返回 None，等于用户每升一次规则就被强制全书重判一遍。
    """
    p = os.path.join(pdir, CACHE_NAME)
    if not os.path.exists(p):
        return None
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return None
    return d if isinstance(d, dict) else None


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

    # 自我介绍锚点：台词里「我叫X」= 说话人自报姓名，压过叙述推断，也不该被
    # 呼语规则否掉（「我叫艾伦，魔女大人」里的「艾伦，」不是称呼别人）。
    paras3 = [
        {"line": 1, "kind": "mixed",
         "clean": "男子神色惊喜，忙不迭的回道：“我叫艾伦，魔女大人！”",
         "text": "男子神色惊喜，忙不迭的回道：“我叫艾伦，魔女大人！”",
         "speakers": [], "speech_text": "“我叫艾伦，魔女大人！”"},
        {"line": 2, "kind": "mixed",
         "clean": "木精灵德鲁伊语气放缓道：“我叫阿普顿.绿叶。”",
         "text": "木精灵德鲁伊语气放缓道：“我叫阿普顿.绿叶。”",
         "speakers": [], "speech_text": "“我叫阿普顿.绿叶。”"},
    ]
    d3 = {"source": "selftest", "chapters": [
        {"title": "自报姓名", "line": 1,
         "cast": [{"name": "木精灵", "gender": "男", "level": "龙套", "desc": ""}],
         "paragraphs": paras3}]}
    r3 = assign(d3)
    b3 = r3["chapters"]["自报姓名"]["blocks"]
    assert b3["1"]["pred"] == "艾伦" and b3["1"]["source"] == "规则", b3["1"]
    # 身份词（木精灵）是描述不是人名，不构成"叙述冲突"；自报的全名要顶掉泛称。
    assert b3["2"]["pred"] == "阿普顿.绿叶", b3["2"]
    assert any(e["name"] == "阿普顿.绿叶" for e in r3["chapters"]["自报姓名"]["cast"])
    # 抽取函数的边界：宁漏不错，「我是…」一律不认。
    assert role_rules.self_intro("“我叫艾伦，魔女大人！”") == "艾伦"
    assert role_rules.self_intro("“我叫德亚.卡文迪许。”") == "德亚.卡文迪许"
    assert role_rules.self_intro("“我的名字是阿尔弗雷德。”") == "阿尔弗雷德"
    assert role_rules.self_intro("“我是个好人。”") is None
    assert role_rules.self_intro("“我是不会偷看的。”") is None
    assert role_rules.self_intro("“你叫什么名字？”") is None
    assert role_rules.self_intro("“我叫你过来。”") is None
    assert role_rules.self_intro("“我叫声老大怎么了。”") is None
    # 自报姓名天然不是呼语
    assert not role_rules.is_vocative("“我叫艾伦，魔女大人！”", "艾伦")
    assert role_rules.is_vocative("“艾伦，你给我过来！”", "艾伦")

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

    # ⑲ 名册不再进 prompt（12-15 用户口径：漏斗一层层收窄）。
    #    原实现把全书名册塞进每一批，理由是「防止规则出错、给模型备选」；
    #    实际后果相反——模型面对「对方道：」时从 41 个人里挑，挑到德亚。
    #    候选池现在只来自【本场景参与者】，名册只用作 accepts 的兜底白名单。
    class _Cap:
        def __init__(self):
            self.prompts = []

        def complete(self, sys_txt, usr_txt):
            self.prompts.append(usr_txt)
            return "{}"

    roster = [{"name": "第%d号" % i, "chapters": i, "level": "龙套"}
              for i in range(1, 60)]
    roster.insert(0, {"name": "甲", "chapters": 9, "level": "主角"})
    roster.insert(1, {"name": "乙", "chapters": 8, "level": "次要配角"})
    cap = _Cap()
    assign(_bare_case("测试5"), backend=cap)
    ps = _bare_case()["chapters"][0]["paragraphs"]
    cand, no2line, pr = _batch(ps, {"甲", "乙"}, {0: ("甲", "")},
                               [1], {"甲": "", "乙": ""}, {"甲": 10, "乙": 5},
                               roster, None)
    assert "【全书名册】" not in pr, pr[:300]
    assert "第59号" not in pr, pr[:300]
    # 规则说明从 594 字压到 400 字以内；2026-12-18 补第 8/9 条（真名同指、
    # 后叙主语优先）后为 465 字，上限放到 480。
    assert len(pr) - pr.find("请判断每个编号") < 480, len(pr) - pr.find("请判断每个编号")
    # Task 7 去冗余：原第 8 条与 SYS 逐字重复（SYS 已说「只从给定的在场角色里选，
    # 拿不准写「未定」」），删掉它不减少模型可见信息，每批省约 30 字。
    rule_txt = pr[pr.find("请判断每个编号"):]
    assert "拿不准就写「未定」，不要猜；优先从【在场角色】里选" not in rule_txt
    assert "拿不准写「未定」" in SYS, SYS

    # 拟声词不是对白（用户 12-02）：块保留（画本还要原样出现），但不判归属、
    # 不进回合——「轰————」要是算成一句台词，整串交替会错位一格。
    paras5 = [
        {"line": 1, "kind": "narration", "clean": "他推开门。", "text": "他推开门。",
         "speakers": [], "speech_text": "", "speech_kind": ""},
        {"line": 2, "kind": "dialogue", "clean": "“轰————”", "text": "“轰————”",
         "speakers": [], "speech_text": "“轰————”", "speech_kind": "onomat"},
        {"line": 3, "kind": "dialogue", "clean": "“哈哈哈！”", "text": "“哈哈哈！”",
         "speakers": [], "speech_text": "“哈哈哈！”", "speech_kind": "voice"},
    ]
    d5 = {"source": "selftest", "chapters": [
        {"title": "拟声", "line": 1, "cast": [{"name": "德亚", "gender": "男"}],
         "paragraphs": paras5}]}
    r5 = assign(d5)
    b5 = r5["chapters"]["拟声"]["blocks"]
    assert b5["2"]["source"] == "拟声" and b5["2"]["pred"] == UNK, b5["2"]
    assert r5["stats"].get("onomat") == 1
    assert all(2 not in (t.get("lines") or [])
               for t in r5["chapters"]["拟声"]["turns"]), r5["chapters"]["拟声"]["turns"]
    assert b5["3"].get("speech_kind") == "voice"    # 笑声仍算对白，没被一起划走

    # 身份词退出角色名（用户 12-02「同时有人名和身份时优先人名」）。
    # 台账证明「国王」全书只指一个人 → 换成真名；「魔女」指多人 → 只退出，留未定。
    import shutil
    import tempfile
    tmp2 = tempfile.mkdtemp()
    try:
        alias = os.path.join(tmp2, "角色别名.json")
        gen = {}
        for i in range(4):
            gen["%d|%d" % (i, i)] = {"word": "国王", "who": "柯尔卡迪",
                                     "chapter": "身份", "line": i, "src": "model"}
        mg = {}
        for i, n in enumerate(("拉弥娅", "拉弥娅", "梅薇丝")):
            mg["%d|%d" % (10 + i, 10 + i)] = {"word": "魔女", "who": n,
                                              "chapter": "身份", "line": 10 + i,
                                              "src": "model"}
        json.dump({"version": "3", "aliases": {}, "generic": {"国王": gen, "魔女": mg}},
                  io.open(alias, "w", encoding="utf-8"), ensure_ascii=False)
        paras6 = [
            {"line": 1, "kind": "mixed", "clean": "国王陛下大笑道：“好！”",
             "text": "国王陛下大笑道：“好！”", "action_text": "国王陛下大笑道：",
             "speakers": [], "speech_text": "“好！”", "speech_kind": "normal"},
            {"line": 2, "kind": "mixed", "clean": "魔女神色一怔：“什么？”",
             "text": "魔女神色一怔：“什么？”", "action_text": "魔女神色一怔：",
             "speakers": [], "speech_text": "“什么？”", "speech_kind": "normal"},
        ]
        d6 = {"source": "selftest", "chapters": [
            {"title": "身份", "line": 1,
             "cast": [{"name": "柯尔卡迪"}, {"name": "拉弥娅"}, {"name": "梅薇丝"},
                      {"name": "国王"}, {"name": "魔女"}],
             "paragraphs": paras6}]}
        r6 = assign(d6, alias_path=alias)
        c6 = r6["chapters"]["身份"]
        names6 = [e["name"] for e in c6["cast"]]
        assert "国王" not in names6 and "魔女" not in names6, names6
        assert c6["blocks"]["1"]["pred"] == "柯尔卡迪", c6["blocks"]["1"]
        assert c6["blocks"]["1"]["why"] == "身份词唯一指代", c6["blocks"]["1"]
        # 多指代的词不猜：不能把「魔女」当人名传下去，也不能顺手接给上一句的柯尔卡迪；
        # 最终整合时收进「龙套（女）」这个固定声部，不再按章保留几百个临时角色。
        assert c6["blocks"]["2"]["pred"] == "龙套（女）", c6["blocks"]["2"]
        assert any(e["name"] == "龙套（女）" and e.get("level") == "龙套"
                   for e in c6["cast"]), c6["cast"]
        assert not any(str(e.get("name") or "").startswith("第1章龙套")
                       for e in c6["cast"]), c6["cast"]
        assert r6["stats"].get("ident_fill") == 1, r6["stats"]
    finally:
        shutil.rmtree(tmp2, ignore_errors=True)

    # ⑰ 待定角色名：先外貌、后场景；证据不唯一就留未定（宁可空着，不可乱起名）。
    def _pn(text, action=None, kind="dialogue"):
        return {"line": 1, "kind": kind, "clean": text, "text": text,
                "action_text": text if action is None else action,
                "speakers": [], "speech_text": ""}

    ps = [_pn("就在德亚的马车远去时，别墅对面的一片花园中，正有一双眼睛紧紧的盯着这里。",
              kind="narration"),
          _pn("“这位少爷总算有所行动了。”", action="")]
    assert pending_name(ps, 1) == "花园监视者", pending_name(ps, 1)

    ps = [_pn("门口站着一个独眼老者，手里拄着拐杖。", kind="narration"),
          _pn("“你来晚了。”", action="")]
    assert pending_name(ps, 1) == "独眼老者", pending_name(ps, 1)

    # 外貌优先于场景：城墙上有士兵巡逻，但说话的是那个披甲的大汉
    ps = [_pn("城墙上，几名士兵来回巡逻，一个披甲的大汉喊了一声。", kind="narration"),
          _pn("“站住！”", action="")]
    assert pending_name(ps, 1) == "披甲的大汉", pending_name(ps, 1)

    # 一段里两个指称 → 分不清，留空
    ps = [_pn("穿红衣的男人和一个独眼老者对视。", kind="narration"),
          _pn("“动手吧。”", action="")]
    assert pending_name(ps, 1) == "", pending_name(ps, 1)

    # 没有任何特征 → 留空（拟声、无主长对白都属于这一类）
    ps = [_pn("过了一会儿，众人散去了。", kind="narration"), _pn("“……”", action="")]
    assert pending_name(ps, 1) == ""

    # 回看窗口放宽（用户 12-10 P4）：作者常先铺三五行环境，隔七八段才写说话人。
    # 旧的 back=6 够不到，对白只好留「未定」；放宽到 16 段，同一段叙述仍按
    # 「两个指称就不猜」的规则拦着——窗口变长只增加找到证据的机会，不会乱起名。
    ps = ([_pn("夜风卷着落叶掠过街角。", kind="narration")] * 5
          + [_pn("巷子深处，一个戴铜面具的男人靠着墙站着。", kind="narration")]
          + [_pn("远处传来打更的梆子声。", kind="narration")] * 12
          + [_pn("“东西带来了吗？”", action="")])
    # 证据在倒数第 14 段，旧窗口 back=6 够不到，back=16 才看得到
    assert pending_name(ps, len(ps) - 1, back=6) == "", \
        pending_name(ps, len(ps) - 1, back=6)
    assert pending_name(ps, len(ps) - 1) == "戴铜面具的男人", \
        pending_name(ps, len(ps) - 1)
    # 放宽窗口后，一段里两个指称仍然不许猜
    ps = ([_pn("夜色很深。", kind="narration")] * 8
          + [_pn("穿红衣的男人和独眼老者低声说话。", kind="narration")]
          + [_pn("“走吧。”", action="")])
    assert pending_name(ps, len(ps) - 1) == "", pending_name(ps, len(ps) - 1)

    # 特征核相同 = 同一个打扮，跨章要复用同一个名字（「身穿」「穿着」归一）
    assert _pn_core("身穿兜帽的女子") == _pn_core("穿着兜帽的人") == "穿兜帽"
    assert _pn_core("身穿紫袍的老者") == _pn_core("穿着紫袍的男子") == "穿紫袍"
    assert _pn_core("城墙守卫") == ""          # 场景名没有特征核，不参与归并
    # 假名字必须挡住：数量词、虚词切尾、抽象词
    assert _pn_mentions("蒙德一个人站在门口") == []
    assert _pn_mentions("疤被人看到了") == []
    assert _pn_mentions("更得到女神青睐的人") == []
    assert _pn_mentions("穿着神职人员的长袍") == []
    # 「马车」+「车夫」不该叠成「马车车夫」，单字指示词要剥掉
    assert _pn_scene("马车旁，车夫勒住缰绳。") == "马车夫"
    assert _pn_short("那手持巨剑的男人") == "手持巨剑的男人"

    # 端到端：落名要进 pred、进 cast，并标成「待定」而不是「规则」
    d7 = {"source": "selftest", "chapters": [
        {"title": "待定", "line": 1, "cast": [{"name": "德亚"}, {"name": "费奇"}],
         "paragraphs": [
             {"line": 1, "kind": "narration",
              "clean": "花园里，一个身穿灰袍的老者正盯着门口。",
              "text": "花园里，一个身穿灰袍的老者正盯着门口。",
              "action_text": "花园里，一个身穿灰袍的老者正盯着门口。",
              "speakers": [], "speech_text": ""},
             {"line": 2, "kind": "dialogue", "clean": "“他来了。”", "text": "“他来了。”",
              "action_text": "", "speakers": [], "speech_text": "“他来了。”"},
         ]}]}
    r7 = assign(d7)
    b7 = r7["chapters"]["待定"]["blocks"]["2"]
    assert b7["pred"] == "穿灰袍的老者", b7
    assert b7["source"] == "待定", b7
    assert r7["stats"].get("pending_named") == 1, r7["stats"]
    assert any(e["name"] == "穿灰袍的老者" and e["level"] == "龙套"
               for e in r7["chapters"]["待定"]["cast"]), r7["chapters"]["待定"]["cast"]

    # ⑱ 后文特征：前文没有外貌，后一段才写「冒险者女性」→ 女性冒险者
    ps = [_pn("德亚站在旁边，听着一男一女争吵。", kind="narration"),
          _pn("“该死的，我们被诅咒了！”", action=""),
          _pn("冒险者女性像是一只发怒的狮子，对着那个冒险者男性大声喊着。",
              kind="narration")]
    assert pending_name(ps, 1) == "女性冒险者", pending_name(ps, 1)

    # ⑲ 场景切换且无特征：不能抓上一说话人，用章节+龙套标识
    ps = [_pn("“走吧。”", action=""),
          _pn("德亚站在旁边，听着这一男一女争吵。", kind="narration"),
          _pn("“该死的，我们被诅咒了！”", action="")]
    for n, p in enumerate(ps, 1):
        p["line"] = n
    blocks = {1: {"line": 1, "kind": "dialogue", "pred": "德亚", "suggest": UNK},
              3: {"line": 3, "kind": "dialogue", "pred": UNK, "suggest": UNK}}
    st = {}
    _fill_unowned(ps, blocks, st, set(), chapter_no=23, names=["德亚"])
    assert blocks[3]["pred"] == "第23章龙套", blocks[3]
    assert blocks[3]["source"] == "龙套", blocks[3]

    # ⑲b 紧邻叙述段唯一主语：裸对白后面写着「德亚……」就归德亚（12-13，需开关）
    _adj_bak = os.environ.get("MIGAO_ADJ_NARR")
    os.environ["MIGAO_ADJ_NARR"] = "1"
    ps = [_pn("“终于停下来了吗？”", action=""),
          _pn("", kind="blank"),
          _pn("德亚战战兢兢的站起身来。", kind="narration")]
    for n, p in enumerate(ps, 1):
        p["line"] = n
    blocks = {1: {"line": 1, "kind": "dialogue", "pred": UNK, "suggest": UNK}}
    st = {}
    _fill_unowned(ps, blocks, st, set(), chapter_no=3, names=["德亚"])
    assert blocks[1]["pred"] == "德亚" and blocks[1]["source"] == "邻段", blocks[1]
    # 叙述段用代词、主语不明 → 不猜，仍落龙套
    ps = [_pn("“终于停下来了吗？”", action=""),
          _pn("他回头看了一眼贝尔。", kind="narration")]
    for n, p in enumerate(ps, 1):
        p["line"] = n
    blocks = {1: {"line": 1, "kind": "dialogue", "pred": UNK, "suggest": UNK}}
    st = {}
    _fill_unowned(ps, blocks, st, set(), chapter_no=3, names=["德亚", "贝尔"])
    assert blocks[1]["source"] == "龙套", blocks[1]
    if _adj_bak is None:
        del os.environ["MIGAO_ADJ_NARR"]
    else:
        os.environ["MIGAO_ADJ_NARR"] = _adj_bak

    # ⑳ 连续对白（中间没有叙述）仍沿用上一说话人
    ps = [_pn("“走吧。”", action=""), _pn("“好。”", action="")]
    for n, p in enumerate(ps, 1):
        p["line"] = n
    blocks = {1: {"line": 1, "kind": "dialogue", "pred": "德亚", "suggest": UNK},
              2: {"line": 2, "kind": "dialogue", "pred": UNK, "suggest": UNK}}
    st = {}
    _fill_unowned(ps, blocks, st, set(), chapter_no=5, names=["德亚"])
    assert blocks[2]["pred"] == "德亚" and blocks[2]["source"] == "接续", blocks[2]

    # ㉕ 群众台词不接实名（12-14，MIGAO_CROWD_SPLIT，默认关）
    # 开关关着：与今天完全一致，群众喊话照样接上一说话人。
    ps = [_pn("“走吧。”", action=""), _pn("“救命啊！”", action="")]
    for n, p in enumerate(ps, 1):
        p["line"] = n
    blocks = {1: {"line": 1, "kind": "dialogue", "pred": "德亚", "suggest": UNK},
              2: {"line": 2, "kind": "dialogue", "pred": UNK, "suggest": UNK}}
    st = {}
    _fill_unowned(ps, blocks, st, set(), chapter_no=5, names=["德亚"])
    assert blocks[2]["pred"] == "德亚" and blocks[2]["source"] == "接续", blocks[2]
    # 开关打开：尾随叙述「c，j，t 三人……应了句」→ 不接德亚，落龙套。
    _cw_bak = os.environ.get("MIGAO_CROWD_SPLIT")
    os.environ["MIGAO_CROWD_SPLIT"] = "1"
    # 开关打开但没有任何群众证据 → 仍然接续（零误伤护栏）
    blocks = {1: {"line": 1, "kind": "dialogue", "pred": "德亚", "suggest": UNK},
              2: {"line": 2, "kind": "dialogue", "pred": UNK, "suggest": UNK}}
    st = {}
    _fill_unowned(ps, blocks, st, set(), chapter_no=5, names=["德亚"])
    assert blocks[2]["pred"] == "德亚" and blocks[2]["source"] == "接续", blocks[2]
    # 尾随叙述点明一拨没名字的人在说 → 不接德亚，落龙套
    ps = [_pn("“走吧。”", action=""),
          _pn("“明白！”", action=""),
          _pn("砖房里的 c，j，t 三人顿时都立刻应了句。", kind="narration"),
          _pn("他们端起枪冲了出去。", kind="narration")]
    for n, p in enumerate(ps, 1):
        p["line"] = n
    blocks = {1: {"line": 1, "kind": "dialogue", "pred": "德亚", "suggest": UNK},
              2: {"line": 2, "kind": "dialogue", "pred": UNK, "suggest": UNK}}
    st = {}
    _fill_unowned(ps, blocks, st, set(), chapter_no=5, names=["德亚"])
    assert blocks[2]["source"] == "龙套", blocks[2]
    assert blocks[2]["pred"].startswith("第5章龙套"), blocks[2]
    # 同样的叙述里出现本章角色名 → 归属明确，不能动（零误伤护栏）
    ps3 = [_pn("“走吧。”", action=""),
           _pn("“明白！”", action=""),
           _pn("德亚和另外两人一齐应了句。", kind="narration")]
    for n, p in enumerate(ps3, 1):
        p["line"] = n
    blocks = {1: {"line": 1, "kind": "dialogue", "pred": "德亚", "suggest": UNK},
              2: {"line": 2, "kind": "dialogue", "pred": UNK, "suggest": UNK}}
    st = {}
    _fill_unowned(ps3, blocks, st, set(), chapter_no=5, names=["德亚"])
    assert blocks[2]["source"] == "接续", blocks[2]
    # 台词正文里的「我们/大家」不算一群人齐声：只读引号之外的归属文字。
    ps2 = [_pn("“走吧。”", action=""),
           _pn("“我们被诅咒了！大家快跑！”", action="")]
    for n, p in enumerate(ps2, 1):
        p["line"] = n
    blocks2 = {1: {"line": 1, "kind": "dialogue", "pred": "德亚", "suggest": UNK},
               2: {"line": 2, "kind": "dialogue", "pred": UNK, "suggest": UNK}}
    st = {}
    _fill_unowned(ps2, blocks2, st, set(), chapter_no=5, names=["德亚"])
    assert blocks2[2]["source"] == "接续", blocks2[2]
    # 引导语自己写着一拨人在说（「各分队队长都立刻…应道：」）→ 弃权
    ps4 = [_pn("“走吧。”", action=""),
           _pn("“明白！”", action="各分队队长都立刻回声应道：")]
    for n, p in enumerate(ps4, 1):
        p["line"] = n
    blocks = {1: {"line": 1, "kind": "dialogue", "pred": "德亚", "suggest": UNK},
              2: {"line": 2, "kind": "dialogue", "pred": UNK, "suggest": UNK}}
    st = {}
    _fill_unowned(ps4, blocks, st, set(), chapter_no=5, names=["德亚"])
    assert blocks[2]["source"] == "龙套", blocks[2]
    if _cw_bak is None:
        del os.environ["MIGAO_CROWD_SPLIT"]
    else:
        os.environ["MIGAO_CROWD_SPLIT"] = _cw_bak

    # 24 交替推断只认引导语：台词里被称呼的人不能补成第二说话人
    # 24 交替推断只认引导语：台词里被称呼的人不能补成第二说话人
    # 回合里的下标就是段落下标（0 起），与 assign 里 blocks 的键一致。
    ps = [_pn("“德亚，你去哪儿？”", action=""), _pn("“我去花园。”", action="")]
    blocks = {0: {"line": 1, "kind": "dialogue", "pred": UNK, "suggest": "费奇",
                  "source": UNK},
              1: {"line": 2, "kind": "dialogue", "pred": UNK, "suggest": "费奇",
                  "source": UNK}}
    alt = _alt([0, 1], blocks, ["费奇", "德亚"], None, ps)
    assert alt == {}, alt                     # 台词里的德亚不算在场第二人
    ps2 = [_pn("“走吧。”", action="德亚站在门口说道："),
           _pn("“我去花园。”", action="")]
    blocks2 = {0: {"line": 1, "kind": "dialogue", "pred": UNK, "suggest": "费奇",
                   "source": UNK},
               1: {"line": 2, "kind": "dialogue", "pred": UNK, "suggest": UNK,
                   "source": UNK}}
    alt2 = _alt([0, 1], blocks2, ["费奇", "德亚"], "德亚", ps2)
    # 引导语里出现德亚才算在场：两句各归一人，来回推得出来
    assert alt2 and set(alt2.values()) == {"德亚", "费奇"}, alt2

    # 24b 终补不跨场景、不接远距离说话人
    ps = [_pn("德亚说道：“一。”"),
          _pn("“德亚，你在哪儿？”", action=""),
          _pn("“这里。”", action=""),
          _pn("“快来。”", action=""),
          _pn("他站在旁边，听着一男一女争吵。", kind="narration"),
          _pn("“该死的！”", action="")]
    for n, p in enumerate(ps, 1):
        p["line"] = n
    res = {"章一": {"cast": [{"name": "德亚", "level": "主角"}], "blocks": {
        "1": {"line": 1, "kind": "dialogue", "pred": "德亚", "suggest": UNK},
        "2": {"line": 2, "kind": "dialogue", "pred": UNK, "suggest": UNK},
        "3": {"line": 3, "kind": "dialogue", "pred": UNK, "suggest": UNK},
        "4": {"line": 4, "kind": "dialogue", "pred": UNK, "suggest": UNK},
        "6": {"line": 6, "kind": "dialogue", "pred": UNK, "suggest": UNK}}}}
    st = {}
    _final_fill(res, st, {"章一": ps})
    bl = res["章一"]["blocks"]
    assert bl["2"]["pred"] == "德亚" and bl["2"]["source"] == "接续", bl["2"]
    assert bl["3"]["pred"] == "德亚", bl["3"]
    # 第 6 句隔了 3 句对白又跨了场景，近邻不接；top 兜底仍填（绝不留空）
    assert bl["6"]["pred"] == "德亚" and bl["6"]["source"] == "兜底", bl["6"]
    assert bl["6"]["why"].endswith("终补"), bl["6"]

    # 21 无特征落名格式与同章去重
    assert _fallback_name(23, "她站在旁边") == "第23章龙套（女）"
    assert _fallback_name(23, "") == "第23章龙套"
    assert _fallback_name(23, "她", {"第23章龙套（女）"}) == "第23章龙套（女）2"

    # 21b 龙套性别四级漏斗（用户 12-12：龙套不该几乎全靠随机）
    # ① 引导语优先
    assert _gender_hint("她低声道") == "女" and _lobby_gender(None, None, "她低声道")[0] == "女"
    # ② 本段叙述：引导语无线索，但同段旁白写着「少女」
    psn = [{"kind": "narration", "clean": "那名少女回过头。", "text": "那名少女回过头。"},
           {"kind": "mixed", "clean": "“谁？”", "text": "“谁？”"}]
    assert _lobby_gender(psn, 1, "")[0] == "女", _lobby_gender(psn, 1, "")
    # ⓪ 自称档：台词里说话人指自己（「老夫」「本小姐」）→ 唯一能拿台词判的档。
    #    必须是**自称**；同样两个词出现在别人嘴里（呼语）不算。
    pss = [_pn("“老夫行走江湖四十年，从没怕过谁。”", action=""),
           _pn("“本小姐可懒得理你。”", action=""),
           _pn("“老人家，请留步。”", action="")]
    for n, p in enumerate(pss, 1):
        p["line"] = n
        # 没有 speech_text 的段落：_self_gender 回退到引号内的整句
        p["speech_text"] = re.findall(r"“[^”]*”", p["clean"])[0]
    assert _lobby_gender(pss, 0, "") == ("男", "self_say"), _lobby_gender(pss, 0, "")
    assert _lobby_gender(pss, 1, "") == ("女", "self_say"), _lobby_gender(pss, 1, "")
    assert _lobby_gender(pss, 2, "")[0] == "", _lobby_gender(pss, 2, "")
    # 男女自称同时出现（吵架抄到别人嘴里）→ 不判，落下一档
    pss2 = [_pn("“老夫本小姐都不怕！”", action="")]
    assert _lobby_gender(pss2, 0, "")[0] == "", _lobby_gender(pss2, 0, "")
    # ③ 相邻叙述：本段无可判，下一段旁白有线索
    psn2 = [{"kind": "dialogue", "clean": "“站住。”", "text": "“站住。”"},
            {"kind": "narration", "clean": "那位老者拄杖走来。", "text": "那位老者拄杖走来。"}]
    assert _lobby_gender(psn2, 0, "") == ("男", "next_narr"), _lobby_gender(psn2, 0, "")
    # ④ 都没有 → 空，且台词内容不得被拿来判性别
    psn3 = [{"kind": "dialogue", "clean": "“她走了。”", "text": "“她走了。”"}]
    assert _lobby_gender(psn3, 0, "") == ("", "none"), _lobby_gender(psn3, 0, "")
    # 双证冲突也不判
    assert _gender_hint("她又看着他") == ""
    # ⑤ 同段两个以上具名角色时，代词归属不明 → 宁缺勿错
    assert _gender_hint("魏东拍拍他的后背。他跟于和搭档多年。",
                        ["魏东", "于和"]) == ""
    # 只有一个具名角色时照常用代词
    assert _gender_hint("他跟于和搭档多年。", ["于和"]) == "男"
    # ⑥ 相邻叙述中间夹着空白段也要能穿过（真实书段间全是 blank）
    psn4 = [{"kind": "dialogue", "clean": "“站住。”", "text": "“站住。”"},
            {"kind": "blank", "clean": "", "text": ""},
            {"kind": "narration", "clean": "那少女回头。", "text": "那少女回头。"}]
    assert _lobby_gender(psn4, 0, "") == ("女", "next_narr"), _lobby_gender(psn4, 0, "")
    # ⑦ 「他/她」的非人称子串不是线索（12-12 实测：大灾变 191 块、
    #    超忆神探 48 块的龙套性别就是被「其他」「他们」定出来的）
    assert _gender_hint("卡文迪许家在首都也是有其他房产。") == "", _gender_hint(
        "卡文迪许家在首都也是有其他房产。")
    assert _gender_hint("德亚第一时间想到的，是他们家的祖坟。") == ""
    assert _gender_hint("所以他们必须摒弃掉国王那一派。") == ""
    assert _gender_hint("他妈连声问道。") == "男"      # 这个「他」确实指人
    assert _gender_hint("他妈的，快跑。") == ""        # 脏话里的「他」不指人
    # ⑧ 相邻两边叙述互相矛盾 → 不挑一边猜，落随机档
    psn5 = [{"kind": "narration", "clean": "那少女点头。", "text": "那少女点头。"},
            {"kind": "dialogue", "clean": "“进来吧。”", "text": "“进来吧。”"},
            {"kind": "narration", "clean": "那老者转身。", "text": "那老者转身。"}]
    assert _lobby_gender(psn5, 1, "") == ("", "none"), _lobby_gender(psn5, 1, "")
    # 两边一致 → 认，来源标 both_narr（比单边更硬）
    psn6 = [{"kind": "narration", "clean": "那少女点头。", "text": "那少女点头。"},
            {"kind": "dialogue", "clean": "“进来吧。”", "text": "“进来吧。”"},
            {"kind": "narration", "clean": "那少女转身。", "text": "那少女转身。"}]
    assert _lobby_gender(psn6, 1, "") == ("女", "both_narr"), _lobby_gender(psn6, 1, "")

    # ⑤ 场景先验：原文完全没提性别时，性别隔离场所给方向。
    def _sc(blob):
        return [{"kind": "narration", "clean": blob, "text": blob, "line": 1}]
    g, src = _lobby_gender(_sc("女浴室的门被推开，蒸汽涌了出来"), 0, "", ["甲", "乙"])
    assert (g, src) == ("女", "scene"), (g, src)
    # 风格作用域：古装书里「舰桥」不生效
    assert _lobby_gender(_sc("军舰的舰桥"), 0, "", ["甲"], genre_class="cn_classic") \
        == ("", "none")
    assert _lobby_gender(_sc("军舰的舰桥"), 0, "", ["甲"], genre_class="modern")[0] == "男"
    # 普通场景（战场）只在不矛盾档补位；两侧叙述打架时不猜
    assert _lobby_gender(_sc("战场的硝烟还没散"), 0, "", ["甲"])[0] == "男"

    # 匿名头衔三条判据：不足 5 句 / 不足 2 章的纯身份词落龙套，够格的保留。
    res2 = {}
    for title, nm, cnt in (("一", "神父", 3), ("二", "国王", 3),
                           ("三", "国王", 3), ("四", "国王", 3)):
        blk = {}
        for i in range(cnt):
            blk[str(i)] = {"line": i, "kind": "dialogue",
                           "pred": nm, "suggest": nm}
        res2[title] = {"cast": [{"name": nm, "level": "配角"}], "blocks": blk}
    # 匿名头衔的性别补位（VERSION 26）：词面不带性别的「警察」，上下文写着
    # 「警察…回答道」就要读出来，不能只靠词面判不出就哈希随机。
    psn7 = [{"kind": "mixed", "line": 1,
             "clean": "那名警察有些惶恐，汗水顺着他的脸颊落下，回答道：“我们也不清楚。”"},
            {"kind": "blank", "line": 2, "clean": ""}]
    bare7 = {"c1": {"cast": [{"name": "警察"}],
                    "blocks": {"1": {"line": 1, "kind": "mixed", "pred": "警察",
                                     "suggest": "警察"}}}}
    assert _demote_bare_titles(bare7, None, {"c1": psn7}) == 1
    assert bare7["c1"]["blocks"]["1"]["lobby"]["gender"] == "男", \
        bare7["c1"]["blocks"]["1"]["lobby"]
    assert bare7["c1"]["blocks"]["1"]["lobby"]["gender_src"] == "bare:lead", \
        bare7["c1"]["blocks"]["1"]["lobby"]
    bare8 = {"c1": {"cast": [{"name": "记者"}],
                    "blocks": {"1": {"line": 1, "kind": "dialogue", "pred": "记者",
                                     "suggest": "记者"}}}}
    assert _demote_bare_titles(bare8, None, {}) == 1
    assert bare8["c1"]["blocks"]["1"]["lobby"]["gender"] == ""   # 没线索不硬猜
    assert bare8["c1"]["blocks"]["1"]["lobby"]["gender_src"] == "bare"

    # 裸身份词三条出口（用户 12-17 口径）：
    # ① 按章台账能指到唯一真名 → 合并真名（海盗张三/海盗李四各归其人）
    ps_a = [{"line": i, "kind": "dialogue", "clean": "“上！”", "text": "“上！”"}
            for i in (1, 2, 3)]
    ps_a += [{"line": 9, "kind": "narration", "clean": "海盗张三走了过来。",
              "text": "海盗张三走了过来。"}]
    ps_b = [{"line": i, "kind": "dialogue", "clean": "“撤！”", "text": "“撤！”"}
            for i in (1, 2, 3)]
    ps_b += [{"line": 9, "kind": "narration", "clean": "海盗李四喊道。",
              "text": "海盗李四喊道。"}]
    bare_s = {}
    for t, ps in (("第一章", ps_a), ("第二章", ps_b)):
        bl = {str(i): {"line": i, "kind": "dialogue", "pred": "海盗",
                       "suggest": "海盗"} for i in (1, 2, 3)}
        bare_s[t] = {"cast": [{"name": "张三"}, {"name": "李四"},
                              {"name": "海盗", "level": "配角"}], "blocks": bl}
    data_s = {"chapters": [{"title": "第一章", "paragraphs": ps_a},
                           {"title": "第二章", "paragraphs": ps_b}]}
    st_s = {}
    _demote_bare_titles(bare_s, st_s, {"第一章": ps_a, "第二章": ps_b},
                        "", data_s)
    assert bare_s["第一章"]["blocks"]["1"]["pred"] == "张三", \
        bare_s["第一章"]["blocks"]["1"]
    assert bare_s["第二章"]["blocks"]["1"]["pred"] == "李四", \
        bare_s["第二章"]["blocks"]["1"]
    names1 = [e["name"] for e in bare_s["第一章"]["cast"]]
    names2 = [e["name"] for e in bare_s["第二章"]["cast"]]
    assert names1.count("张三") == 1 and "海盗" not in names1, names1
    assert names2.count("李四") == 1 and "海盗" not in names2, names2
    assert st_s.get("bare_merged", 0) >= 1, st_s
    # ①·拆号：同一章台账指多人（章内无法归唯一真名）+ 对白>5句跨章 →
    # 按场景拆号（海盗1/海盗2），不重复 cast
    ps_d = [{"line": 1, "kind": "dialogue", "clean": "“上！”", "text": "“上！”"},
            {"line": 2, "kind": "dialogue", "clean": "“冲！”", "text": "“冲！”"},
            {"line": 3, "kind": "dialogue", "clean": "“杀！”", "text": "“杀！”"},
            {"line": 9, "kind": "narration",
             "clean": "海盗张三和海盗李四同时喊道。",
             "text": "海盗张三和海盗李四同时喊道。"}]
    ps_e = [{"line": 1, "kind": "dialogue", "clean": "“走！”", "text": "“走！”"},
            {"line": 2, "kind": "dialogue", "clean": "“跑！”", "text": "“跑！”"},
            {"line": 3, "kind": "dialogue", "clean": "“撤！”", "text": "“撤！”"}]
    bare_x = {}
    for t, ps in (("第一章", ps_d), ("第二章", ps_e)):
        bl = {str(i): {"line": i, "kind": "dialogue", "pred": "海盗",
                       "suggest": "海盗"} for i in (1, 2, 3)}
        bare_x[t] = {"cast": [{"name": "张三"}, {"name": "李四"},
                              {"name": "海盗", "level": "配角"}], "blocks": bl}
    data_x = {"chapters": [{"title": "第一章", "paragraphs": ps_d},
                           {"title": "第二章", "paragraphs": ps_e}]}
    _demote_bare_titles(bare_x, None, {"第一章": ps_d, "第二章": ps_e},
                        "", data_x)
    assert bare_x["第一章"]["blocks"]["1"]["pred"] == "海盗1", \
        bare_x["第一章"]["blocks"]["1"]
    assert bare_x["第二章"]["blocks"]["1"]["pred"] == "海盗2", \
        bare_x["第二章"]["blocks"]["1"]
    nx1 = [e["name"] for e in bare_x["第一章"]["cast"]]
    nx2 = [e["name"] for e in bare_x["第二章"]["cast"]]
    assert nx1.count("海盗1") == 1 and "海盗" not in nx1, nx1
    assert nx2.count("海盗2") == 1 and "海盗" not in nx2, nx2
    # ② 对白不足 5 句 → 不拆号，标 lobby 落龙套
    bare_t = {"章": {"cast": [{"name": "侍者"}],
                     "blocks": {"1": {"line": 1, "kind": "dialogue",
                                      "pred": "侍者", "suggest": "侍者"},
                                "2": {"line": 2, "kind": "dialogue",
                                      "pred": "侍者", "suggest": "侍者"}}}}
    assert _demote_bare_titles(bare_t, None, {}) == 2
    assert bare_t["章"]["cast"] == [], bare_t["章"]["cast"]
    assert bare_t["章"]["blocks"]["1"]["lobby"]["from"] == "侍者"
    assert bare_t["章"]["blocks"]["1"]["pred"] == "侍者"
    # ③ 真名证据（银龙亚摩斯连写）→ 合并到真名亚摩斯，cast 不重复
    ps_c = [{"line": 1, "kind": "narration", "clean": "银龙亚摩斯睁开双眼。",
             "text": "银龙亚摩斯睁开双眼。"},
            {"line": 2, "kind": "dialogue", "clean": "“谁？”", "text": "“谁？”"}]
    bare_m = {"章": {"cast": [{"name": "亚摩斯"}, {"name": "银龙"}],
                     "blocks": {"2": {"line": 2, "kind": "dialogue",
                                      "pred": "银龙", "suggest": "银龙"}}}}
    data_m = {"chapters": [{"title": "章", "paragraphs": ps_c}]}
    _demote_bare_titles(bare_m, None, {"章": ps_c}, "", data_m)
    assert bare_m["章"]["blocks"]["2"]["pred"] == "亚摩斯", \
        bare_m["章"]["blocks"]["2"]
    cm = [e["name"] for e in bare_m["章"]["cast"]]
    assert cm.count("亚摩斯") == 1 and "银龙" not in cm, cm
    n = _demote_bare_titles(res2)
    assert n == 3, n                          # 神父 3 句 1 章 → 全落
    assert all(e["name"] != "神父" for e in res2["一"]["cast"]), res2["一"]["cast"]
    assert any(e["name"] == "国王" for e in res2["二"]["cast"])   # 9 句 3 章 → 保留
    _collapse_lobby(res2, {})
    assert res2["一"]["cast"] and res2["一"]["cast"][0]["name"].startswith("龙套"), \
        res2["一"]["cast"]
    assert res2["一"]["cast"][0].get("lines_n") == 3, res2["一"]["cast"][0]

    # 22 待定名必须先于补位：上一句是德亚，花园里的人不能变成德亚
    d8 = {"source": "selftest", "chapters": [
        {"title": "待定顺序", "line": 1, "cast": [{"name": "德亚"}, {"name": "费奇"}],
         "paragraphs": [
             {"line": 1, "kind": "mixed", "clean": "德亚说道：“走吧。”",
              "text": "德亚说道：“走吧。”", "action_text": "德亚说道：",
              "speakers": [], "speech_text": "“走吧。”"},
             {"line": 2, "kind": "narration",
              "clean": "别墅对面的一片花园中，正有一双眼睛盯着这里。",
              "text": "别墅对面的一片花园中，正有一双眼睛盯着这里。",
              "action_text": "别墅对面的一片花园中，正有一双眼睛盯着这里。",
              "speakers": [], "speech_text": ""},
             {"line": 3, "kind": "dialogue", "clean": "“他来了。”",
              "text": "“他来了。”", "action_text": "",
              "speakers": [], "speech_text": "“他来了。”"},
         ]}]}
    r8 = assign(d8)
    b8 = r8["chapters"]["待定顺序"]["blocks"]["3"]
    assert b8["pred"] == "花园监视者" and b8["source"] == "待定", b8

    # 27：判不出性别的不再哈希随机分男女，落不带性别的「龙套N」等用户定。
    assert _lobby_bucket("第106章龙套") == "龙套"
    assert _lobby_bucket("第210章龙套4") == "龙套4"
    assert _lobby_bucket("第106章龙套", gender="女") == "龙套（女）"
    # 序号跟着临时名走，不再按名字排序重编。
    assert _lobby_bucket("第23章龙套（女）2") == "龙套（女）2"
    assert _lobby_bucket("第23章龙套（女）2", ordinal=3) == "龙套（女）3"
    assert _lobby_bucket("第23章龙套（男）") == "龙套（男）"
    assert _lobby_bucket("龙套（女）", ordinal=2) == ""
    assert _lobby_bucket("花园监视者") == ""
    assert _lobby_bucket("第106章龙套") == _lobby_bucket("第106章龙套")
    # 28 场景内次序：同一场里按性别族分别从 1 数，不同场各数各的。
    ps_o = [{"line": 1, "kind": "narration", "clean": "他站着。",
             "action_text": "他站着。"},
            {"line": 2, "kind": "narration", "clean": "她坐着。",
             "action_text": "她坐着。"},
            {"line": 3, "kind": "narration", "clean": "他又站着。",
             "action_text": "他又站着。"}]
    bo = {"1": {"line": 1, "pred": "第5章龙套（男）"},
          "2": {"line": 2, "pred": "第5章龙套（女）"},
          "3": {"line": 3, "pred": "第5章龙套（男）2"}}
    oo = _scene_ordinals(ps_o, bo)
    assert oo["第5章龙套（男）"] == 1 and oo["第5章龙套（女）"] == 1, oo
    assert oo["第5章龙套（男）2"] == 2 and oo["第5章龙套（女）"] == 1, oo
    assert _lobby_bucket("第5章龙套（男）2", ordinal=oo["第5章龙套（男）2"]) \
        == "龙套（男）2"
    assert oo["第5章龙套（女）"] == 1
    lobby = {"chapters": {
        "一": {
            "cast": [{"name": "德亚", "level": "主角"},
                     {"name": "第106章龙套", "level": "龙套", "gender": ""},
                     {"name": "第210章龙套4", "level": "龙套", "gender": ""}],
            "blocks": {
                "1": {"pred": "第106章龙套", "suggest": UNK,
                      "cand": ["第210章龙套4", "德亚"]},
                "2": {"pred": "第23章龙套（女）2", "suggest": UNK, "cand": []}},
            "turns": [{"people": ["第106章龙套", "第23章龙套（女）2"]}]},
        "二": {
            "cast": [{"name": "费奇", "level": "主角"},
                     {"name": "第23章龙套（女）", "level": "龙套", "gender": "女"}],
            "blocks": {"3": {"pred": "第23章龙套（女）", "suggest": UNK,
                              "cand": []}},
            "turns": [{"people": ["第23章龙套（女）"]}]}}}
    st = {}
    _collapse_lobby(lobby, st)
    for ch in lobby["chapters"].values():
        names = [e["name"] for e in ch["cast"]]
        assert not any(n.startswith("第") and "章龙套" in n for n in names), names
    # 判得出性别的仍分男女桶；判不出的落「龙套/龙套N」，不再被哈希塞进男女。
    assert "龙套（女）" in [e["name"] for e in lobby["chapters"]["二"]["cast"]]
    assert "龙套" in [e["name"] for e in lobby["chapters"]["一"]["cast"]]
    assert "龙套（男）" not in [e["name"] for e in lobby["chapters"]["一"]["cast"]]
    assert lobby["chapters"]["一"]["blocks"]["2"]["pred"] == "龙套（女）2"
    # 没给 paras 时退回临时名自带的序号：无性别位 → 不带性别的「龙套4」。
    assert lobby["chapters"]["一"]["blocks"]["1"]["pred"] == "龙套"
    assert lobby["chapters"]["一"]["blocks"]["1"]["cand"][0] == "龙套4"
    assert all("章龙套" not in p for p in lobby["chapters"]["一"]["turns"][0]["people"])
    assert "龙套（女）2" in lobby["chapters"]["一"]["turns"][0]["people"]
    assert st.get("lobby_merged", 0) >= 4, st

    # 纯对白链交替：链内相邻同人才纠正；上句甲→链首也判甲时先切乙；
    # 本来就在交替的链不动；叙述段切断链。
    def _ta(rows, prev=None):
        paras = [{"line": ln, "kind": kd, "text": tx} for ln, kd, tx, _n in rows]
        blocks = {str(ln): {"line": ln, "kind": kd, "pred": n, "suggest": UNK}
                  for ln, kd, _tx, n in rows if kd != "narration"}
        res = {"章": {"cast": [{"name": "甲"}, {"name": "乙"}],
                     "blocks": blocks}}
        # 让链前锚点生效：给第一段前补一个非对白段不是必须的，直接喂 prev
        st2 = {}
        old_state = None
        if prev is not None:
            paras = [{"line": 0, "kind": "mixed", "text": "甲说道"}] + paras
            blocks["0"] = {"line": 0, "kind": "mixed", "pred": prev, "suggest": UNK}
        _turn_alternate(res, st2, {"章": paras})
        return res["章"]["blocks"], st2

    b6, s6 = _ta([(1, "mixed", "甲道", "甲"),
                  (2, "dialogue", "问", "甲"),
                  (3, "dialogue", "答", "甲"),
                  (4, "dialogue", "再问", "乙")])
    assert b6["2"]["pred"] == "乙" and b6["3"]["pred"] == "甲" \
        and b6["4"]["pred"] == "乙", b6
    assert s6.get("turn_alt") == 1, s6
    b7, _ = _ta([(1, "dialogue", "问", "甲"),
                 (2, "dialogue", "答", "乙"),
                 (3, "dialogue", "再问", "甲")])
    assert [b7[str(i)]["pred"] for i in (1, 2, 3)] == ["甲", "乙", "甲"]
    b8, _ = _ta([(1, "dialogue", "问", "甲"),
                 (2, "narration", "叙述", "甲"),
                 (3, "dialogue", "答", "甲")])
    assert b8["1"]["pred"] == "甲" and b8["3"]["pred"] == "甲", b8

    # 后叙嗓音/声音归属：句首主语 + 发声名词；方位/否定不归属。
    def _pn(narr, pred, cast=("伊尔文", "德亚.卡文迪许", "阿奇尔", "莎莉丝特")):
        paras = [{"line": 1, "kind": "dialogue", "text": "“……”"},
                 {"line": 2, "kind": "narration", "text": narr}]
        blocks = {"1": {"kind": "dialogue", "pred": pred}}
        res = {"章": {"cast": [{"name": n} for n in cast], "blocks": blocks}}
        st2 = {}
        _post_narration_attr(res, st2, {"章": paras})
        return blocks["1"]["pred"], st2

    assert _pn("伊尔文收拾着器具，传出如金属摩擦一样的嗓音。",
               "德亚.卡文迪许")[0] == "伊尔文"
    assert _pn("阿奇尔话音还没落，德亚扔了个袋子过去。",
               "德亚.卡文迪许")[0] == "阿奇尔"
    assert _pn("德亚笑笑没有出声，只是继续推着轮椅。",
               "莎莉丝特")[0] == "莎莉丝特"
    assert _pn("突然，德亚的身旁传来一道高贵的声音。",
               "莎莉丝特")[0] == "莎莉丝特"
    # 内心想法/名词化「叫喊」不算后叙说话人。
    assert _pn("见着银龙的神情，德亚心中嘀咕，别到时候你来一句。",
               "龙套")[0] == "龙套"
    assert _pn("德亚的连续叫喊，终于是让那头母龙有了反应。",
               "龙套")[0] == "龙套"

    # 后叙无动词的交替归属：弱来源 + 上一句同一人 + 当前人只在台词里被称呼，
    # 后叙句首另一具名 X 才是说话人。
    def _pn2(pred, src, prev, sp, narr, cast=("德亚.卡文迪许", "泰丽莎")):
        paras = [{"line": 1, "kind": "dialogue", "text": "“ ”", "speech_text": sp}]
        if prev:
            paras.insert(0, {"line": 0, "kind": "dialogue", "text": "“ ”",
                             "speech_text": "“好的。”"})
        paras.append({"line": 2, "kind": "narration", "text": narr})
        blocks = {"1": {"kind": "dialogue", "pred": pred, "source": src}}
        if prev:
            blocks["0"] = {"kind": "dialogue", "pred": prev, "source": "规则"}
        res = {"章": {"cast": [{"name": n} for n in cast], "blocks": blocks}}
        st2 = {}
        _post_narration_attr(res, st2, {"章": paras})
        return blocks["1"]["pred"], blocks["1"].get("source")

    assert _pn2("德亚.卡文迪许", "未定", "德亚.卡文迪许",
                "“贵安，坎贝尔大人。”", "泰丽莎立刻抛下了德亚迎了上去。") \
        == ("泰丽莎", "后叙归属")
    # 强来源不动。
    assert _pn2("德亚.卡文迪许", "规则", "德亚.卡文迪许",
                "“贵安，坎贝尔大人。”", "泰丽莎立刻抛下了德亚迎了上去。")[0] \
        == "德亚.卡文迪许"
    # 上一句不是同一人 → 不是交替，不动。
    assert _pn2("德亚.卡文迪许", "未定", "泰丽莎",
                "“贵安，坎贝尔大人。”", "泰丽莎立刻抛下了德亚迎了上去。")[0] \
        == "德亚.卡文迪许"
    # X 自己在台词里（是他在说话）→ 不动。
    assert _pn2("德亚.卡文迪许", "未定", "德亚.卡文迪许",
                "“泰丽莎，别闹了。”", "泰丽莎立刻抛下了德亚迎了上去。")[0] \
        == "德亚.卡文迪许"
    # 内心独白（暗道）→ 不动。
    assert _pn2("亚伯", "未定", "亚伯",
                "“我没有欺骗你们。”", "德亚暗道原来如此。")[0] == "亚伯"
    assert _pn2("梅薇丝", "未定", "梅薇丝",
                "“九环高塔只是松散组织。”", "德亚想了想，老师好像是说过。")[0] \
        == "梅薇丝"
    # 紧邻上一段已提过 X（接着写他的动作）→ 不动。这里用带前叙的三段构造。
    def _pn3(pred, prev, pre_narr, sp, narr, cast=("德亚", "马坦")):
        paras = [{"line": 0, "kind": "mixed", "text": pre_narr,
                  "speech_text": sp},
                 {"line": 2, "kind": "narration", "text": narr}]
        blocks = {"0": {"kind": "mixed", "pred": pred, "source": "未定"}}
        res = {"章": {"cast": [{"name": n} for n in cast], "blocks": blocks}}
        st3 = {}
        _post_narration_attr(res, st3, {"章": paras})
        return blocks["0"]["pred"]

    assert _pn3("德亚", "德亚", "德亚的话让马坦惊呼道：",
                "“……大、大人，您是说免除所有的税？！”",
                "马坦连忙低下头去。") == "德亚"
    # 单元紧前的叙述句首主语就是当前人（前叙已点明）→ 不动。
    assert _pn3("伊尔文", "德亚", "",
                "“这些灵继续往下，抵达了流出界。”",
                "德亚陪着老师走在雨林中，他随手从一旁摘下一片叶子。") \
        == "伊尔文"

    # 身份/代词引导归属：mixed「听见她说道」宾语回指上段主语；
    # mixed 句首缺册身份主语；后叙身份主语；并同步紧随 speech_cont。
    def _ra(paras, cast=("德亚.卡文迪许", "拉弥娅", "柯尔卡迪二世", "门罗")):
        blocks = {}
        for p in paras:
            if p["kind"] in ("dialogue", "mixed", "speech_cont"):
                ln = p["line"]
                blocks[str(ln)] = {"line": ln, "kind": p["kind"],
                                   "pred": p.get("pred") or "未定",
                                   "source": p.get("src") or "未定"}
        res = {"章": {"cast": [{"name": n} for n in cast], "blocks": blocks}}
        st2 = {}
        _role_narration_attr(res, st2, {"章": paras})
        return blocks, res["章"]["cast"], st2

    _b, _c, _s = _ra([
        {"line": 1, "kind": "narration", "text": "拉弥娅伸出纤长的手，抓住了他的袖子。"},
        {"line": 2, "kind": "mixed", "text": "德亚看向魔女，听见她说道：“你和我住一起。”",
         "pred": "德亚.卡文迪许"}])
    assert _b["2"]["pred"] == "拉弥娅" and _b["2"]["source"] == "引导归属", _b
    _b, _c, _s = _ra([
        {"line": 1, "kind": "mixed", "text": "身旁的侍者战战兢兢，忙答道：“陛下，卫兵说……”",
         "pred": "龙套", "src": "龙套"},
        {"line": 2, "kind": "speech_cont", "text": "他们没看到有人潜入。",
         "pred": "龙套", "src": "延续"}])
    assert _b["1"]["pred"] == "侍者" and _b["2"]["pred"] == "侍者", _b
    assert "侍者" in [e["name"] for e in _c], _c
    _b, _c, _s = _ra([
        {"line": 1, "kind": "dialogue", "text": "“只差那么一点！”",
         "pred": "龙套（男）", "src": "龙套"},
        {"line": 2, "kind": "narration", "text": "卡文迪许领，雷克斯.加西亚握紧了拳头，心有不甘的说道。"}],
        cast=("雷克斯.加西亚", "德亚.卡文迪许"))
    assert _b["1"]["pred"] == "雷克斯.加西亚", _b

    # 单元强归属同步：speech_cont 呼语修正后，dialogue 根块跟随。
    _b, _c, _s = _ra([
        {"line": 1, "kind": "dialogue", "text": "“记住，卡米尔，要想骗过敌人。”",
         "pred": "卡米尔", "src": "未定"},
        {"line": 2, "kind": "speech_cont", "text": "首先要骗过自己人。”",
         "pred": "德亚.卡文迪许", "src": "呼语修正"}])
    _sync_unit_strong({"章": {"cast": [{"name": n} for n in
                                       ("德亚.卡文迪许", "拉弥娅", "卡米尔")],
                              "blocks": _b}}, _s, {"章": [
        {"line": 1, "kind": "dialogue", "text": "x", "clean": "x",
         "speech_text": "x"},
        {"line": 2, "kind": "speech_cont", "text": "x", "clean": "x"}]})
    assert _b["1"]["pred"] == "德亚.卡文迪许" and _b["1"]["source"] == "延续同步", _b
    assert _b["2"]["pred"] == "德亚.卡文迪许", _b

    # 亲属称呼/动作短语不得当角色名（模型误报进 cast 会跨章扩散抢台词）
    assert not _plausible_name("父亲") and not _plausible_name("母亲")
    assert not _plausible_name("低下头")
    assert _plausible_name("雷蒙德母亲") and _plausible_name("魔女")
    assert _plausible_name("阿奇尔") and _plausible_name("老管家")

    print("role_assign selftest: 通过")


if __name__ == "__main__":
    selftest()
