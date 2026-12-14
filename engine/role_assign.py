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
VERSION = "28"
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


def _candidates(paras, names, lab, grp, freq, mute=None):
    """候选：规则锚点 + 窗口内叙述提及 + 本章高频 top3 + 本章无名在场者。

    最后那一条是 12-04 补的：原文常连续用代称写同一个人（「银发少女」「司祭
    少年」），真名整章不出现。这类人不在 cast 里，候选里也就没有，模型只能
    从错的人里挑最像的——第 19 章把高等精灵的话判给了拉弥娅，而原文明写
    拉弥娅「不发一言」。候选缺人时模型不会留空，它会自信地选错。
    """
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
    # 本章原文在写、却没有真名的人：把他们的称呼放进候选，模型才有得选。
    for j in range(max(0, grp[0] - WINDOW), min(len(paras), grp[-1] + WINDOW + 1)):
        if j in lab:
            continue
        t = txt(paras[j])
        for nm in (_pn_hair(t), _pn_ident(t)):
            if nm and nm not in out and _plausible_name(nm):
                out.append(nm)
    ban = mute or ()
    return [n for n in out if n != "系统" and n not in ban]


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


def _pn_hair(text):
    """外貌长句抽成短名：「有着一头华丽银白色长发的少年」→「银发少年」。

    原文很少写「银发少年」这种紧凑说法，多是「有着一头…的」铺开一句；
    直接截前 10 字会得到「头华丽银白色长发的」这种废名，所以要按
    「颜色 + 毛发」重组，再接上句末的人形名词。
    """
    if not text:
        return ""
    m = _PN_HAIR.search(text)
    if not m:
        return ""
    color = _PN_HAIR_ONE.get(m.group(1), m.group(1))
    tail = ""
    t = _PN_HAIR_TAIL.search(text)
    if t:
        tail = t.group(0)
    return _pn_ok(color + "发" + tail)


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


def _scene_ordinals(paras, blocks):
    """按**场景内出现次序**给龙套临时名编序号：{临时名: 序号}。

    用户 12-14：不同场景里的龙套不是同一批人——场景一换，前面的龙套就
    不会再出现，所以序号从 1 重新数，演员只需要派「龙套1、龙套2」，
    不用惦记是第几场出现的，名字里也不带场景前缀。
    同一场里同性别（或同「未定」族）的不同临时名按首次出现排 1、2、3；
    同一临时名出现在多场时取第一次的序号（跨场合并成一个声部，正是要的）。
    落不进任何场景的块单独计一族，按章内次序编号，避免被并进某个场的 1 号。
    拿不到段落（单测/旧数据）时返回空表，调用方退回临时名自带的序号。
    """
    out = {}
    if not paras or not blocks:
        return out
    spans = []
    try:
        import scene_map as SM
        scenes, _ = SM.detect(paras)
        spans = [(int(s.get("start") or 0), int(s.get("end") or 0))
                 for s in (scenes or ())]
    except Exception:
        spans = []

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
    # assign() 传进来的是 {章标题: 章}；测试与其他辅助函数常传 {"chapters": {...}}，
    # 两种形状都认，免得调用方各自拆包。
    book = result
    if isinstance(result, dict) and isinstance(result.get("chapters"), dict):
        book = result.get("chapters")
    for title, ch in (book or {}).items():
        cast = list(ch.get("cast") or [])
        blocks = ch.get("blocks") or {}
        base_of, groups = {}, {}
        ord_of = _scene_ordinals((paras_map or {}).get(title) or [], blocks)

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


def _near_names(paras, grp, roster_names, back=6, fwd=6):
    """本段窗口（±6 行）里出现过的名册人名，按出现顺序返回。

    名册只给「本批在场 + 这段窗口提到过的人」——后者才是模型可能要对上的
    代称对象；把全书 49 条都塞进去，模型也不会多用到（用户 12-10 实测）。
    """
    lo = max(0, grp[0] - back)
    hi = min(len(paras), grp[-1] + fwd + 1)
    blob = []
    for j in range(lo, hi):
        for k in ("clean", "text", "action_text"):
            t = paras[j].get(k) or ""
            if t:
                blob.append(t)
    s = "\n".join(blob)
    out = []
    for nm in roster_names:
        if nm and nm in s and nm not in out:
            out.append(nm)
    return out


def _batch(paras, names, lab, grp, info, freq, roster=None, desc_hint=None,
           mute=None):
    cand = _candidates(paras, names, lab, grp, freq, mute=mute)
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
        #
        # 但整份塞进每一批太贵：实测 49 条 759 字，占单批 24%（用户 12-10）。
        # 模型真正用得上的是两类：**本批在场**（★，必须带章数与层级）和
        # **本段窗口提到的人**（可能被代称指到）。其余给一份紧凑的名字清单，
        # 只用来「别把同一个人当两个人」，不需要章数与层级。
        L.append("【全书名册】（这本书里说过话的人，按台词数排序；★=本批在场）")
        near = _near_names(paras, grp, [r.get("name") for r in roster if r.get("name")])
        keep, rest = [], []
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
            if nm in names or nm in near:
                keep.append("  %s%s %d章 %s" % (
                    "★" if nm in names else " ", nm,
                    r.get("chapters") or 0, r.get("level") or ""))
            else:
                rest.append(nm)
        L += keep
        if rest:
            # 【其余】只用来「别把同一个人当两个人」，不需要全书都列。
            # 原按「个数」截到 12：两本书实测被截掉的名字占 61%–71%，
            # 甘省下的字只有 1.6%–4.4%（12→32 的档位对比），代价远大于收益。
            # 改按「字符预算」截：短名书能多列几个，长名书自动少列几个，
            # 不用为每本书拍一个常数。REST_MIN 保证再密的书也留够对照量。
            # 预算是软的：成对关系优先，宁可超一点，也不拆散一个人。
            picked, used = [], 0
            for nm in rest:
                need = (len(nm) + 1) if picked else len(nm)
                if len(picked) >= REST_MIN and used + need > REST_CHARS:
                    break
                picked.append(nm)
                used += need
            # 截断不能把「全名/简称」拆散：若窗口外还留着与已列名字近形的，
            # 一并拉进来。实测大灾变 155 批的「教宗 / 晨曦教宗」正是这种成对，
            # 只剩一个时模型反而更容易判成两个人。
            grew = True
            while grew:
                grew = False
                for nm in rest:
                    if nm in picked:
                        continue
                    if any(_is_near_name(nm, p) for p in picked):
                        picked.append(nm)
                        grew = True
            L.append("  【其余】" + "、".join(picked))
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
          "或【全书名册】里的人名；对不上就照抄叙述里那个称呼，不要编造；",
          "5. 名单外的人名，只有叙述里明确写着他在说话时才能写，且用原文的字；",
          "6. 一律写名字（如「张三」「李四」），不写身份称呼（魔女、国王、伯爵）"
          "——那是类名，一本书里常有几个人；确实没名字才用身份称呼；",
          "7. 引号里只是物体/自然的声音（轰、咔嚓、嗖、砰）写「音效」；"
          "但 哈哈哈、啊——、嗯、…… 是人发出的，仍判给说话人；",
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


def _alt(turn, blocks, names, prev=None, paras=None):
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
        # 没有模型建议时，用「回合内引导语里出现过的角色名」补足第二个人。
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


def _demote_bare_titles(result, stats=None, paras_map=None, genre_class=""):
    """纯身份词当角色名 → 三条判据不齐就落龙套。

    用户 12-13 原话：「专指 + 对白>5句 + 出场>1章，缺一即龙套」。三条都是
    **可数的**，所以这一层不需要模型、也不需要猜：
      · 专指：该词在本书的台词只归到它自己（不与其他具体人名混用）；
      · 对白 >5 句；
      · 出场 >1 章。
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
    for w in list(lines):
        if lines[w] > 5 and len(chs.get(w, ())) > 1:
            continue                     # 三条齐了：身份本身就是这本书的固定角色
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


def _ident_words():
    """身份/种族/职务词闭集：这些是**类名**，不是某一个人的名字。

    词表已固化到 role_terms.json（用户 12-13：认不出的称呼加数据，不改代码）；
    读不到才回退 role_rules._IDENT 这批内置常量。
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
    # 身份词（魔女/国王/伯爵…）不当角色名：用户 12-02 定的显示名口径。
    ident_words = _ident_words()
    ident_drop, ident_unique_map = _ident_plan(alias_path)
    result, stats = {}, {"blocks": 0, "rule": 0, "model": 0, "cross": 0,
                         "manual": 0, "batches": 0, "model_fail": 0}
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
            pred, why = role_rules.decide(p, i, paras, names)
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
        k = 0
        while k < len(unknown) and use_llm:
            grp = [unknown[k]]
            k += 1
            while k < len(unknown) and len(grp) < BATCH_UNK \
                    and unknown[k] - grp[0] <= MAX_SPAN:
                grp.append(unknown[k])
                k += 1
            cand, no2line, prompt = _batch(paras, names, lab, grp, info, freq,
                                           roster, desc_hint, mute=mute)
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
            alt = _alt(turn, blocks, names, outer_prev, paras)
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

        # 兜底：交替与模型都没给名字的对白，只有连续对白才接相邻说话人。
        # 一句对白都不能留「未定」——漏掉的话配音整句不念（12-04）。
        _fill_unowned(paras, blocks, stats,
                      set(generic or ()) | set(ident_drop or ()),
                      chapter_no=ch_no, names=names,
                      genre_class=genre_class)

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
        ast = RAL.resolve({"chapters": result}, data, tab, save=bool(alias_path))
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
                    if _v and _v in tab.aliases:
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

    # 身份词清理刚把一批 pred 打回未定，这里补回来（必须在 drop_all 之后）。
    _final_fill(result, stats, paras_map)

    if used_discover:
        # 纯文本路径：层级要按判定后的真实台词数/出场章数重算一遍，
        # 发现阶段那点数只是句法证据的计数，不是最终的口径。
        relevel({"chapters": result}, len(data["chapters"]))   # 只判样章时也要按全书章数算档位    # 名册复核（用户 11-26 定的流程）：规则给候选 → 模型整体判断「谁是真角色」。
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
    # 匿名头衔三条判据（用户 12-13 重申）：纯身份词当角色名，必须同时满足
    # 「专指（全书只指一个人）+ 对白 >5 句 + 出场 >1 章」，缺一即落龙套。
    # 必须在收口之前跑：落成龙套的行要走集体分桶，不能各章散着。
    _demote_bare_titles(result, stats, paras_map, genre_class)

    # 最终收口：章节龙套只是判定过程的临时名，交付时并成两个群众声部。
    # 放在名册复核之后，避免复核层再从 cast 里看到几百个临时角色。
    _collapse_lobby(result, stats, paras_map)

    # 身份台账（role_identity）：阶段一只读产出报告，不改 pred。
    # 阶段二（MIGAO_IDENTITY_APPLY=1）才启用写回；12-04 直接写回改错 1693 行，
    # 造出「被国王」「你成为了女神的枢机主教成员甲」这类假角色名。
    _id_rep = None
    try:
        import role_identity as _RI
        _id_apply = os.environ.get("MIGAO_IDENTITY_APPLY") == "1"
        _id_rep = _RI.build(result, data, apply_changes=_id_apply)
        if _id_apply:
            stats["identity"] = {"enabled": True,
                                 "entries": _id_rep["stats"]["entries"],
                                 "conflict": _id_rep["stats"].get("conflict", 0)}
        else:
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

    # ⑲ 名册瘦身（用户 12-10「降低发送量」）：全书名册 49 条、759 字，每批都发,
    #    占单批 24%。给模型需要的其实只有两类：**本批在场**的人（★）和
    #    **有可能被他叫到的人**（本章出现过）。其余给个编号清单就够——
    #    模型要的是「别把同一个人当两个人」，不是背下全书人名。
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
    # 单章时 roster 为空（全书模式才带），这里直接测 _batch 的过滤
    ps = _bare_case()["chapters"][0]["paragraphs"]
    cand, no2line, pr = _batch(ps, {"甲", "乙"}, {0: ("甲", "")},
                               [1], {"甲": "", "乙": ""}, {"甲": 10, "乙": 5},
                               roster, None)
    # 名册段：在场的人保留章数层级；其余只留名字，不带章数层级。
    i, j = pr.find("【全书名册】"), pr.find("【原文片段】")
    seg = pr[i:j]
    assert "第50号 50章" not in seg, "不在场的人不该带章数层级"
    assert "甲 9章" in seg, seg[:300]
    assert len(seg) < 400, len(seg)
    # 【其余】按字符预算 REST_CHARS 截，且至少列 REST_MIN 个（用户 12-10 降量）：
    # 本书 roster 58 个不在场的人全发一遍每批多 192 字，而模型真正会对名字的
    # 是本段窗口提到的人（上面已经带章数层级给了）。截断不改变「别把一个人
    # 当两个人」的用途，只是不再把全书背一遍。
    rest_line = next((ln for ln in seg.split("\n") if "【其余】" in ln), "")
    assert rest_line, seg[:300]
    rest_body = rest_line.replace("  【其余】", "", 1)
    rest_names = [x for x in rest_body.split("、") if x]
    assert len(rest_names) >= REST_MIN, len(rest_names)
    # 本组 roster 全是「第N号」，彼此不近形，所以必须严格落在预算内。
    assert len(rest_body) <= REST_CHARS, len(rest_body)
    assert "第59号" not in rest_line, rest_line[:200]
    # 字符预算必须真的留够名字：旧版按「12 个」截，实测超忆神探只发 12/29.9、
    # 大灾变 12/42.1，而 12→32 只贵 1.6%–4.4%。这里用「第N号」这种短名造 58 条，
    # 预算 200 字应能列到 30 个以上；若退回按个数截，这条立刻失败。
    assert len(rest_names) >= 30, len(rest_names)
    # 全名/简称成对关系不能整体丢掉：造一对「教宗 / 晨曦教宗」，并特意把
    # 简称放在预算内、全名排在后面（预算外），回拉必须把全名带进来。
    pair_roster = ([{"name": "教宗", "chapters": 1, "level": "龙套"}]
                   + roster
                   + [{"name": "晨曦教宗", "chapters": 1, "level": "龙套"}])
    _, _, pr2 = _batch(ps, {"甲", "乙"}, {0: ("甲", "")},
                       [1], {"甲": "", "乙": ""}, {"甲": 10, "乙": 5},
                       pair_roster, None)
    seg2 = pr2[pr2.find("【全书名册】"):pr2.find("【原文片段】")]
    rest2 = next((ln for ln in seg2.split("\n") if "【其余】" in ln), "")
    both = [x for x in rest2.replace("  【其余】", "", 1).split("、") if x]
    assert "教宗" in both and "晨曦教宗" in both, rest2[-160:]
    # 回拉只该带进成对的，不该把整个名单拉回全量（那等于没截）。
    # rest 共 59 个（58 个「第N号」+ 晨曦教宗），预算只装得下约 43 个。
    assert len(both) < 59, len(both)
    # 规则说明从 594 字压到 400 字以内：删掉从来没被模型引用的解释性长句
    assert len(pr) - pr.find("请判断每个编号") < 400, len(pr) - pr.find("请判断每个编号")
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

    print("role_assign selftest: 通过")


if __name__ == "__main__":
    selftest()
