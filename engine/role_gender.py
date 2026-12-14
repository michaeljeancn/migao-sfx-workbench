#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""角色性别：模型判，规则兜底，人工最高。

为什么单独一层：性别本来只从原稿前缀（`【德亚-男】`）里扫。用户拿纯文本建工程时
前缀压根不存在，判定缓存里 cast.gender 也一直是空的——于是角色表「性别」整列空白，
配音拿不到这个信息，龙套男女分组也挂不上。

口径（与角色判定一致，规则+模型+约束）：
  1. 原稿前缀是确定事实，最高（role_render.scan_genders 已经扫过，本模块不碰）；
  2. 用户手改的一次就够（`角色性别.json` 里已有值的一律不动）；
  3. 其余交给模型：给「角色名 + 全书首/中/末几句原文」，判 男/女，拿不准写「未知」；
  4. 模型不可用（没 Key、4B 连不上）时退回本地规则：先认「X 是个少女」这类贴名字
     的强称谓，再看全书代称（她/他，目标必须是句子主语、同向 ≥2 句且反向 ≤1 句），
     最后才按姓名做一般判断（英文名/译名尾字/中文高频字）。旧版把任何他/她都算进来，
     实测准确率只有 70%；现在这三层都按「宁缺勿错」加护栏，判不出就留空。

实测（2026-12-01，本书 36 人、原稿前缀做真值）：云端 97.1%（34 对 1 错 1 未知）。
所以主判一定是模型，规则只在模型缺席时用。

存盘：`角色性别.json` 的 `auto` 段记自动结果（含依据句），`genders` 是生效表。
不变式：`genders[k] != auto[k]` 说明用户改过——重判时不动它，只补空缺。
"""
import io
import json
import meter
import os
import re

VERSION = 5

BATCH = 10
MAX_CTX = 4          # 每个角色给模型看几句
SEG = 90             # 每句截多长

_SYS = ("你是中文小说的人物档案助手。给你若干角色名，以及这些角色在原文里出现过的句子，"
        "判断每个角色的性别。优先依据给出的上下文。"
        "如果上下文没有任何性别线索，而角色名是明显的外国译名（常见英文、欧陆或"
        "中东名字的中文写法），可以参考该译名对应的常见原名判断性别；"
        "中文名不要按名字里的单个汉字猜。"
        "拿不准的写「未知」，不要硬填。"
        "只输出一个 JSON 对象：键是角色名，值是 \"男\" 或 \"女\" 或 \"未知\"，"
        "不要输出解释或任何其他文字。")


# ---------------------------------------------------------------- 上下文

def _paras(data):
    out = []
    for ch in data.get("chapters") or []:
        for p in ch.get("paragraphs") or []:
            t = (p.get("clean") or p.get("text") or "").strip()
            if t:
                out.append((p.get("line"), t))
    return out


def _index(data, names):
    """每个角色在全书出现过的所有句子（行号, 文本）。判性别和规则兜底共用。"""
    want = set(names)
    hits = {n: [] for n in want}
    for ln, t in _paras(data):
        for n in want:
            if n in t:
                hits[n].append((ln, t))
    return hits


# 角色名本身就是性别证据的闭集（身份词/群体声部）：
# 「众女巫」只能是女的，「神父」「老者」只能是男的。这类不用问模型，也不该问——
# 模型看见「众女巫」常常答「未知」，白烧一次调用。
_NAME_F = ("女巫", "女仆", "女侍", "修女", "教母", "女神", "王后", "公主",
           "夫人", "太太", "女士", "大妈", "婆婆", "寡妇", "老妇", "祖母",
           "姐姐", "妹妹", "母亲", "妻子", "圣女", "修女长", "女官",
           "女子", "少女", "女孩", "女人", "妇人", "姑娘", "女郎", "女性",
           "老太")
_NAME_M = ("神父", "牧师", "修士", "国王", "王子", "皇帝", "老者", "老头",
           "大叔", "祖父", "父亲", "丈夫", "哥哥", "弟弟", "少爷", "老爷",
           "男仆", "教皇", "教宗", "大主教", "主教",
           "男子", "少年", "男孩", "男人", "汉子", "男性", "小伙", "老先生",
           "男士")


# 代称证据：只认单数人称代词。他们/她们/其 他 都不算——群体或旁指会把
# 别人的性别算到目标角色头上。引号内台词先剥掉：那是角色在说别人。
# 再加三道保守护栏：
#   ① 目标角色必须是句子主语（句首或时间状语之后），「看到玛雅，他……」不算；
#   ② 代词必须位于分句开头或状语之后，「玛雅对他点头」不算（宾语）；
#   ③ 同一句里只要有一个代词位置不合法，整句跳过——避免把宾语代词当成主语。
_SENT_SPLIT = re.compile(r"[。！？!?；;]+")
_CLAUSE_SPLIT = re.compile(r"[，,、：:]+")
_QUOTE_SEG = re.compile(r"“[^”]*”|\"[^\"]*\"|「[^」]*」")
_PRON_F = re.compile(r"她(?!们|俩)")
_PRON_M = re.compile(r"(?<!其)他(?!们|俩|人)")
# 句首允许的时间/承接状语
_LEAD_WORDS = ("后来", "随后", "于是", "这时", "那时", "此时", "此刻", "片刻",
               "终于", "忽然", "突然", "随即", "然后", "当下", "闻言", "见状",
               "说完", "说罢", "话落", "话音")
_LEAD_PAT = "|".join(re.escape(w) for w in _LEAD_WORDS)
# 分句内代词前面允许出现的状语字；出现别的字就说明它可能是宾语/定语
_PRON_LEAD = frozenset("也又却便就还仍正已终忽慢缓轻悄于然即随后闻言见是")
# 非人物声部：系统/旁白之类的「他」不是角色性别
_NON_PERSON = frozenset({"系统", "旁白", "音效", "画外音", "作者"})


def _strip_quotes(text):
    # 用句号占位而不是删空：否则「玛雅说：“雷恩，你走吧。”他转身」会被粘成
    # 一句，雷恩的名字消失、后面的「他」被算到玛雅头上。
    return _QUOTE_SEG.sub("。", str(text or ""))


def _split_sentences(text):
    return [s.strip() for s in _SENT_SPLIT.split(str(text or "")) if s.strip()]


def _pronoun_counts(text, name, all_names):
    """含角色名的句子里的男/女代称句数；归因不确定就跳过。"""
    if not name or name in _NON_PERSON or name.startswith("众"):
        return 0, 0
    f = m = 0
    for sent in _split_sentences(_strip_quotes(text)):
        if name not in sent:
            continue
        if any(o != name and o in sent for o in (all_names or ())):
            continue
        # 目标角色必须是这句的主语：句首或时间状语之后，不能是「看到X」的宾语
        if not re.match(r"^(?:(?:%s)[，,]?)?%s" % (_LEAD_PAT, re.escape(name)), sent):
            continue
        kinds, ok = [], True
        for cl in _CLAUSE_SPLIT.split(sent):
            cl = cl.strip()
            if not cl:
                continue
            for rx, kind in ((_PRON_F, "f"), (_PRON_M, "m")):
                for mm in rx.finditer(cl):
                    pre = cl[:mm.start()]
                    # 代词只认分句开头或状语之后；「对他」「看着他」都不算
                    if pre and not all(ch in _PRON_LEAD for ch in pre[-2:]):
                        ok = False
                        break
                    kinds.append(kind)
                if not ok:
                    break
            if not ok:
                break
        if not ok or not kinds:
            continue
        s = set(kinds)
        if s == {"f"}:
            f += 1
        elif s == {"m"}:
            m += 1
    return f, m


def _pronoun_verdict(f, m):
    """代称证据的判定阈值：同向至少 2 句、反向最多 1 句；否则不下结论。"""
    if f >= 2 and m <= 1:
        return "女"
    if m >= 2 and f <= 1:
        return "男"
    return ""


def name_rule(name):
    """从角色名本身判性别；判不出返回空。"""
    n = str(name or "").strip()
    if not n:
        return ""
    if n.startswith("众") and len(n) > 2:
        n = n[1:]
    # 龙套（男）/龙套（女）：行内标注把性别写在括号里，直接认
    m = re.search(r"[（(](男|女)[）)](?:\d+)?\s*$", n)
    if m:
        return m.group(1)
    n = re.sub(r"[（(][^）)]*[）)]\s*$", "", n)
    # 「女性冒险者」「男性冒险者」：性别词在开头，后面还接着角色词，不能被
    # 「前缀 + 2 字」的长度限制漏掉。
    if n.startswith("女性"):
        return "女"
    if n.startswith("男性"):
        return "男"
    # 前缀也算：「女侍者」「女仆长」不以「女侍」「女仆」结尾，从前漏掉，模型
    # 又看不出来（12-01 实测 女侍者 进了「没线索」名单，其实名字就写着）。
    for w in _NAME_F:
        if n == w or n.endswith(w) or (n.startswith(w) and len(n) <= len(w) + 2):
            return "女"
    for w in _NAME_M:
        if n == w or n.endswith(w) or (n.startswith(w) and len(n) <= len(w) + 2):
            return "男"
    return ""


# ---------------------------------------------------------------- 姓名一般判断
# 只收通用姓名，不写死任何一本书的角色名。英文名查中译名表/拉丁名；
# 中文名查高置信性别字。正反冲突、模糊、群体名一律留空。

_EN_F = frozenset("玛丽 玛莉 玛丽亚 安娜 安妮 伊丽莎白 爱丽丝 艾丽丝 露西 莉莉 "
                  "艾米 艾玛 凯特 凯瑟琳 简 珍妮 苏珊 莎拉 萨拉 罗丝 艾琳 "
                  "海伦 南希 贝蒂 黛安娜 维多利亚 索菲亚 奥利维亚 艾娃 米娅 "
                  "克洛伊 格蕾丝 佐伊 汉娜 瑞秋 蕾切尔 贝拉 莫妮卡 菲比 朱莉 "
                  "朱丽叶 凯蒂 琳达 诺拉 艾拉 塞西莉亚 维奥拉 伊芙 莉迪亚 艾达 "
                  "布丽姬特 杰西卡 丽贝卡 罗拉 安吉拉 辛德瑞拉 克拉拉 莉拉 "
                  "莱拉 宝拉 卡米拉 "
                  # 2026-12-07 常见译名扩表：只收中文写法通常只对应女性的名字。
                  "伊莎贝拉 伊莎贝尔 玛格丽特 玛格丽塔 艾米莉 艾米丽 艾比盖尔 "
                  "阿比盖尔 阿德莱德 阿黛尔 阿涅丝 阿纳斯塔西娅 安娜斯塔西娅 "
                  "叶卡捷琳娜 卡特琳娜 凯瑟琳娜 娜塔莉 娜塔莎 娜塔莉亚 伊琳娜 "
                  "伊莲娜 海伦娜 塞琳娜 塞雷娜 维罗妮卡 瓦妮莎 塔尼亚 塔尼娅 "
                  "索菲 朱莉安娜 茱莉安娜 朱莉娅 茱莉亚 奥黛丽 奥罗拉 贝娅特丽斯 "
                  "比阿特丽斯 卡洛琳 卡罗琳 夏洛特 达芙妮 埃莉诺 艾米莉亚 "
                  "艾米莉娅 菲奥娜 弗洛伦丝 弗洛伦斯 吉娜 格温 格温多琳 海蒂 "
                  "杰奎琳 珍妮弗 詹妮弗 约瑟芬 朱迪丝 朱迪思 凯拉 凯莉 劳拉 "
                  "莉莲 莉莉安 玛德琳 玛蒂尔达 梅根 梅兰妮 米兰达 娜奥米 妮可 "
                  "妮科尔 帕梅拉 波琳 罗莎琳德 罗莎琳达 萨曼莎 桑德拉 西尔维娅 "
                  "斯特拉 塔玛拉 特蕾莎 特蕾西 瓦莱丽 薇薇安 温蒂 伊冯娜 "
                  "阿曼达 费尔南达".split())
_EN_M = frozenset("约翰 杰克 汤姆 威廉 詹姆斯 迈克尔 大卫 丹尼尔 约瑟夫 查尔斯 "
                  "亨利 乔治 爱德华 亚瑟 罗伯特 理查德 托马斯 马克 保罗 彼得 "
                  "弗兰克 史蒂芬 斯蒂芬 安东尼 本杰明 塞缪尔 亚历山大 克里斯托弗 "
                  "马修 卢卡斯 奥利弗 伊森 诺亚 利亚姆 哈里 哈利 威尔 比尔 鲍勃 "
                  "尼克 亚当 卡尔 路易斯 菲利普 霍华德 布鲁斯 克拉克 韦恩 迪克 "
                  "托尼 史蒂夫 艾伦 埃文 加文 欧文 柯林 肖恩 布莱恩 凯文 贾森 "
                  "杰森 杰弗里 罗恩 帕特里克 "
                  # 2026-12-07 常见译名扩表：只收中文写法通常只对应男性的名字。
                  "阿普顿 波文 裴迪南 伊尔凡 奥斯卡 莱昂 莱昂纳多 雨果 维克多 "
                  "文森特 阿德里安 朱利安 塞巴斯蒂安 马克西姆 伊戈尔 德米特里 "
                  "安德烈 米哈伊尔 拉斐尔 埃里克 埃利奥特 艾略特 诺曼 雷蒙德 "
                  "罗杰 罗伊 戈登 斯图尔特 伯纳德 杰拉德 杰拉尔德 兰斯 洛根 "
                  "迈尔斯 佩里 昆汀 雷克斯 塞斯 特洛伊 韦德 温斯顿 扎克 泽维尔 "
                  "伊莱 伊莱亚斯 阿里 哈桑 侯赛因 奥马尔 卡里姆 拉希德 赛义德 "
                  "塔里克 优素福 穆罕默德 艾哈迈德 马哈茂德 阿米尔 法里德 贾马尔 "
                  "皮埃尔 卢克 马塞尔 路易 弗朗索瓦 雅克 迭戈 卡洛斯 胡安 何塞 "
                  "米格尔 安东尼奥 马可 马泰奥 洛伦佐 阿隆索 费尔南多 罗德里戈 "
                  "圣地亚哥 塞德里克 克莱德 柯蒂斯 达里尔 道格拉斯 德怀特 埃德加 "
                  "埃德蒙 费利克斯 弗洛伊德 吉尔伯特 格伦 格雷厄姆 哈维 赫伯特 "
                  "欧内斯特 马尔科姆 马歇尔 马丁 莫里斯 内维尔 珀西 拉尔夫 "
                  "雷金纳德 鲁珀特 斯坦利 西奥多 特伦斯 沃尔特 沃伦 威尔弗雷德".split())
_EN_F_LATIN = frozenset("mary anna annie elizabeth alice lucy lily emily emma "
                        "kate catherine jane jenny susan sarah rose helen nancy "
                        "betty diana victoria sophia olivia eva mia chloe grace "
                        "zoe hannah rachel bella monica phoebe julie juliet linda "
                        "nora ella cecilia viola eve lydia ada".split())
_EN_M_LATIN = frozenset("john jack tom william james michael david daniel joseph "
                        "charles henry george edward arthur robert richard thomas "
                        "mark paul peter frank stephen anthony benjamin samuel "
                        "alexander christopher matthew lucas oliver ethan noah "
                        "liam harry will bill bob nick adam carl louis philip "
                        "howard bruce clark wayne dick tony steve alan evan gavin "
                        "owen colin sean brian kevin jason jeffrey".split())

# 高置信译名尾字：只收几乎不会出现在男性译名里的字。
# 「拉」不在里面：尼古拉/德古拉/哥斯拉/曼德拉都是反例，女性「罗拉」等走姓名表。
_TRANS_F_TAIL = frozenset("娅娜玛莎莉薇琳妮蕾露丝")
# 译名常见用字：出现这些字说明多半是音译名，不能再按中文名的性别字硬判。
# 例：「卡兰希斯」含「兰」，但这是音译，不能判女；「王芳」没有这些字，照常判。
_TRANS_MARK = frozenset("卡尔斯尔特勒希克德坦丁顿森逊翰姆夫治")
# 中文名高频性别字（只在名字部分命中，且正反不冲突时使用）
_HAN_F = frozenset("芳丽娜婷静雪梅兰菊萍玲燕霞娟秀美莉莎薇蕾露蓉瑶琪琳婉妍嫣娇"
                   "媛婧怡欣悦颖慧敏洁倩珊琦璐彤蕊萱芸菲茜妮娅玛"
                   # 2026-12-07：常见且几乎只用于女性的名用字（不含「清/玉/月」等两性字）
                   "花姝淑惠娴婕妤姣妙妃娥莲荷桃杏梨樱珍珠莹晶彩绮黛翠碧红"
                   "甜香馨霜晴梦诗琴依恋爱")
_HAN_M = frozenset("强伟军勇刚毅峰磊涛斌超鹏辉浩宇杰俊凯龙虎建国明亮武雄豪飞"
                   "翔波宏兵权鑫岩松柏山"
                   # 2026-12-07：常见且几乎只用于男性的名用字（不含「华/荣/海/林」等两性字）
                   "壮彪铁钢石柱栋岳森树根旺志忠孝仁义航战猛骏鹰")
_TITLE_TAIL = re.compile(
    r"(大公|伯爵|公爵|子爵|男爵|大人|殿下|陛下|将军|队长|团长|会长|老板)$")
# 职业/生物/群体名的结尾：这些不是个人姓名，不能按字面的性别字硬判。
_ROLE_TAIL = re.compile(
    r"(兵|龙|王|臣|长|员|灵|手|保|师|者|人|骑士|法师|术士|巫师|巫妖|助理|干部"
    r"|主教|教宗|神父|修女|守卫|侍从|仆人|管家|佣兵|海盗|盗贼|刺客|猎人|商人"
    r"|农夫|铁匠|工匠|长老|祭司|先知)$")
# 西式复合名：「布丽姬特.奥斯丁」只看前面的本名段，封号/族名不参与性别判断。
_NAME_SEP = re.compile(r"[.·・]")


def name_hint(name):
    """从姓名本身做一般判断；不确定返回空。"""
    n = str(name or "").strip()
    if not n or n.startswith("众"):
        return ""
    if re.fullmatch(r"[A-Za-z][A-Za-z .'-]*", n):
        key = n.lower().split()[0].replace(".", "")
        if key in _EN_F_LATIN:
            return "女"
        if key in _EN_M_LATIN:
            return "男"
        return ""
    n = _TITLE_TAIL.sub("", n)
    if _NAME_SEP.search(n):
        n = _NAME_SEP.split(n)[0]
    # 先查姓名表：表里的「简」是一字名，不能被长度门槛挡掉；「杰西卡」等
    # 含译名常见字，但表里已确认，应在译名护栏之前命中。
    if n in _EN_F:
        return "女"
    if n in _EN_M:
        return "男"
    # 老约翰 / 小玛丽 / 阿杰克：前缀是称呼，后面的英文名才是性别证据。
    # 只认完整名字，不做包含匹配——「老约翰逊」不能被当成「约翰」。
    m = re.match(r"^(?:老|小|阿|大)(.+)$", n)
    if m:
        if m.group(1) in _EN_F:
            return "女"
        if m.group(1) in _EN_M:
            return "男"
    if len(n) < 2:
        return ""
    if _ROLE_TAIL.search(n):
        return ""
    if any(ch in _TRANS_MARK for ch in n):
        return ""
    if n[-1] in _TRANS_F_TAIL:
        return "女"
    given = n[1:]
    f = any(ch in _HAN_F for ch in given)
    m = any(ch in _HAN_M for ch in given)
    if f and not m:
        return "女"
    if m and not f:
        return "男"
    return ""


def _hint_ok(name, hint, evidence, seen):
    """姓名层能不能用来补这个人。

    没有任何代称/称谓证据 → 可以。
    有证据但不是结论（seen 里有、rules 没定）→ 只有证据方向与姓名一致时才用：
      「波文……他需要」这种单个同向代称，不该压掉明显的「波文=男」；
      「艾琳娜……她……他……」这种正反冲突，仍必须留空。
    """
    if not hint:
        return False
    if name not in seen:
        return True
    e = (evidence or {}).get(name)
    if not e:
        return False
    like_f = bool(e.get("f") or e.get("pf"))
    like_m = bool(e.get("m") or e.get("pm"))
    if hint == "女":
        return like_f and not like_m
    if hint == "男":
        return like_m and not like_f
    return False


def local_resolve(data, names, all_names=None):
    """本地规则能定的性别：身份词 → 强称谓/代称 → 姓名。只返回有结论的人。"""
    names = [n for n in (names or []) if n]
    if not names:
        return {}
    pool = list(all_names or names)
    seen, evidence = set(), {}
    got = rules(data, names, all_names=pool, seen=seen, evidence=evidence)
    out = {}
    for n in names:
        # 姓名层是最低置信兜底：没有证据，或弱证据与姓名同向时才用。
        h = name_hint(n)
        g = (name_rule(n) or got.get(n)
             or (h if _hint_ok(n, h, evidence, seen) else ""))
        if g:
            out[n] = g
    return out


def _contexts(data, names, mode=1):
    """每个角色挑几句原文：首、中、末三段各取一句，优先带对白的。

    mode=2 是给「第一遍拿不准」的人换几个位置再看一眼——同一批句子重问一次，
    答案不会变，白烧调用。
    """
    hits = _index(data, names)
    out = {}
    for n, rows in hits.items():
        if not rows:
            continue
        talk = [r for r in rows if ("道：" in r[1] or "：“" in r[1] or ":“" in r[1])]
        pool = talk or rows
        k = len(pool)
        if mode == 2:
            picks = [pool[k // 4], pool[k // 2 + 1 if k // 2 + 1 < k else k // 2],
                     pool[(3 * k) // 4], pool[-2] if k > 1 else pool[-1]]
        else:
            picks = [pool[0], pool[k // 2], pool[min(k - 1, k // 2 + 1)], pool[-1]]
        seen, ctx = set(), []
        for ln, t in picks:
            if ln in seen:
                continue
            seen.add(ln)
            ctx.append((ln, t[:SEG]))
            if len(ctx) >= MAX_CTX:
                break
        out[n] = ctx
    return out


# ---------------------------------------------------------------- 模型

def parse_obj(raw):
    if not raw:
        return {}
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return {}
    try:
        d = json.loads(m.group(0))
    except Exception:
        return {}
    return d if isinstance(d, dict) else {}


def judge(data, names, backend, progress=None, mode=1):
    """模型判性别。返回 {'genders': {名: 男/女}, 'why': {名: 依据句}, 'unknown': [...], 'failed': n}"""
    ctx = _contexts(data, names, mode=mode)
    todo = [n for n in names if n in ctx]
    genders, why, unknown = {}, {}, []
    failed = 0
    done = 0
    for k in range(0, len(todo), BATCH):
        grp = todo[k:k + BATCH]
        parts = []
        for n in grp:
            lines = "\n".join("%s| %s" % (ln, t) for ln, t in ctx[n])
            parts.append("【%s】\n%s" % (n, lines))
        usr = ("角色与原文：\n\n" + "\n\n".join(parts) +
               "\n\n只输出 JSON，例如 {\"德亚\": \"男\", \"卡米尔\": \"男\"}。"
               "看不出性别的写 \"未知\"。")
        raw, err = "", ""
        try:
            meter.begin("角色性别")
            raw = backend.complete(_SYS, usr)
        except Exception as e:
            err = str(e)
        got = parse_obj(raw)
        if not got:
            failed += 1
        for n in grp:
            g = str((got or {}).get(n) or "").strip()
            if g in ("男", "女"):
                genders[n] = g
                why[n] = (ctx[n][0][1][:40] if ctx[n] else "")
            else:
                unknown.append(n)
        done += len(grp)
        if progress:
            progress(done, len(todo), grp[-1] if grp else "")
    return {"genders": genders, "why": why, "unknown": unknown, "failed": failed}


# ---------------------------------------------------------------- 规则兜底

_FEM = ("少女", "姑娘", "女子", "女人", "妇人", "女孩", "母亲", "姐姐", "妹妹",
        "小姐", "夫人", "太太", "女士", "女仆", "妻子", "寡妇", "老妇", "侍女",
        "女侍", "大妈", "婆婆", "修女", "教母", "王后", "公主", "女巫", "祖母")
_MALE = ("少年", "青年", "男子", "男人", "男孩", "老头", "老者", "父亲", "哥哥",
         "弟弟", "先生", "老爷", "少爷", "大叔", "汉子", "丈夫", "男仆", "国王",
         "王子", "祖父", "神父", "修士")

# 强称谓只认「X 是/个/位 + 少女」这类贴名字的写法；「他/她」走下面的
# _pronoun_counts 严格归因，两者分开计数、分开定门槛。


def rules(data, names, all_names=None, seen=None, evidence=None):
    """强称谓优先，其次代称证据；判不出就留空。

    兜底要扫**全部**出现句，不能只扫给模型看的那 4 句——「X 是个少女」全书往往
    只出现一次，取样取不到就等于没规则。
    all_names：全书角色名（含已有性别的），用于「同句有别人名字就跳过」的护栏；
    不给时退回本次要判的名字。seen：收集「有证据但没下结论」的人，调用方据此
    决定还要不要用姓名层兜底。
    """
    hits = _index(data, names)
    pool = list(all_names or hits)
    out = {}
    for n, rows in hits.items():
        f = m = 0          # 强称谓：一次命中即可
        pf = pm = 0        # 代称：门槛更高，单独计数
        for ln, t in rows:
            kind = _rule_hit(t, n)
            if kind == "女":
                f += 1
            elif kind == "男":
                m += 1
            a, b = _pronoun_counts(t, n, pool)
            pf += a
            pm += b
        if evidence is not None and (f or m or pf or pm):
            evidence[n] = {"f": f, "m": m, "pf": pf, "pm": pm}
        if seen is not None and (f or m or pf or pm):
            seen.add(n)
        g = _pronoun_verdict(pf, pm)
        if f and f > m:
            out[n] = "女"
        elif m and m > f:
            out[n] = "男"
        elif g:
            out[n] = g
    return out


def _rule_hit(text, name):
    """称谓必须紧贴名字（中间只允许「是/一个/位」这类虚词），否则宁可不判。

    严格版实测：覆盖 13%、准确 89%；宽松版（允许跨 8 字）覆盖 20%、准确 71%——
    兜底要的是「判了就别错」，所以取严格版。
    「罗特列克公爵夫人」这种要挡掉：名字后面紧跟的是别人的身份修饰，不是他的性别。
    """
    if not name or name not in text:
        return ""
    tail = r"(?:是|就是|作为|乃是|本)?(?:一)?(?:个|位|名|只)?\s*"
    for kind, words in (("女", _FEM), ("男", _MALE)):
        alt = "|".join(words)
        m = re.search(re.escape(name) + tail + r"(%s)" % alt, text)
        if not m:
            continue
        after = text[m.end():m.end() + 2]
        if after[:2] in ("夫人", "小姐", "先生", "殿下", "陛下", "大人"):
            continue          # 「公爵夫人」：是老婆，不是公爵
        return kind
    return ""


# ---------------------------------------------------------------- 存盘

def cast_names(result, only_spoken=True):
    """要判性别的名字 = 说过话的人（cast ∪ pred）。

    只取 cast 会漏掉「龙套（男）」这种在页面上选出来、没进过 cast 的角色；
    反过来把 cast 里那些全书 0 句台词的（只在叙述里出现、模型猜出来的名字）
    也一起判，是白烧调用——它们根本不进角色表（用户 12-01：角色＝说过话的人）。
    所以默认只判 pred 里出现过的；系统声部即使没台词也要判。
    """
    spoke, out = set(), []
    for ch in ((result or {}).get("chapters") or {}).values():
        for b in (ch.get("blocks") or {}).values():
            # pred 未定但给了 suggest 的也要判：这些人在角色表里占一行（台词数是
            # 按有效归属算的），留空性别/小传等于表里挂着一排半成品。
            n = str((b or {}).get("pred") or "").strip()
            if not n or n == "未定":
                n = str((b or {}).get("suggest") or "").strip()
            if n and n != "未定":
                spoke.add(n)
                if n not in out:
                    out.append(n)
    for ch in ((result or {}).get("chapters") or {}).values():
        for e in (ch.get("cast") or []):
            n = str(e.get("name") or "").strip()
            if not n or n in out:
                continue
            if only_spoken and n not in spoke and n != "系统":
                continue
            out.append(n)
    return out


def _path(pdir):
    return os.path.join(pdir or "", "角色性别.json")


def load_raw(pdir):
    p = _path(pdir)
    if not os.path.exists(p):
        return {"version": VERSION, "genders": {}, "auto": {}}
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception:
        return {"version": VERSION, "genders": {}, "auto": {}}
    if not isinstance(d, dict):
        return {"version": VERSION, "genders": {}, "auto": {}}
    d.setdefault("genders", {})
    d.setdefault("auto", {})
    return d


def apply(pdir, genders, why=None, src="model"):
    """把判出来的性别并进台账：人工改过的不覆盖，只补空缺。

    返回 (写入条数, 合并后的生效表)。
    """
    d = load_raw(pdir)
    cur = d.get("genders") or {}
    auto = d.get("auto") or {}
    why = why or {}
    fresh = 0
    for k, v in (genders or {}).items():
        if v not in ("男", "女"):
            continue
        prev_auto = (auto.get(k) or {}).get("g")
        manual = k in cur and cur[k] != prev_auto   # 与上次自动结果不同 → 用户改的
        auto[k] = {"g": v, "why": why.get(k) or "", "src": src}
        if not manual:
            if cur.get(k) != v:
                fresh += 1
            cur[k] = v
    d["genders"] = {k: v for k, v in cur.items() if v in ("男", "女")}
    d["auto"] = auto
    d["version"] = VERSION
    tmp = "%s.%d.tmp" % (_path(pdir), os.getpid())
    try:
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _path(pdir))
    except OSError:
        pass
    return fresh, d["genders"]


def _dump(pdir, d):
    """整份写回：只有一处写盘点，免得各分支各写一遍、多一个字段就漏。"""
    d["version"] = VERSION
    p = _path(pdir)
    tmp = "%s.%d.tmp" % (p, os.getpid())
    try:
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True
    except OSError:
        try:
            with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
            return True
        except OSError:
            return False


# ---------------------------------------------------------------- 自称（最高优先）
# 原文会写「画女硬说男」这种反转：拉弥娅前 18 章一律用「她」，第 19 章才自己
# 说「我是个男的啊」。模型看前文全是「她」就判女——错得很彻底，而且性别错了
# 演员直接排错声部。角色自己说的话是最高证据，压过模型。
# 只认第一人称直接断言，且整句没有「如果/要是/假如」这类假设语气：
# 「如果我是个男人就好了」不能当证据。
_CLAIM_M = re.compile(
    r"我(?:其实|真的|可|才|本来|本身|确实|的确)?(?:是|就是|为|乃)"
    r"(?:一)?(?:个|位|名)?\s*(?:男的|男人|男性|男子|男孩|男儿)")
_CLAIM_F = re.compile(
    r"我(?:其实|真的|可|才|本来|本身|确实|的确)?(?:是|就是|为|乃)"
    r"(?:一)?(?:个|位|名)?\s*(?:女的|女人|女性|女子|女孩)")
_CLAIM_HYP = re.compile(r"如果|要是|假如|倘若|若|哪怕|即使|就算|除非|万一|是否")


def self_claim(result):
    """角色在自己的台词里报的性别。返回 {名: (男/女, 行号)}。

    只看引号里的内容（有引号时），避免把引导语里的「我」算进来；连续台词
    没有引号的整段算台词。内心独白也算——那是他自己的话。
    """
    out = {}
    for ch in (result.get("chapters") or {}).values():
        for b in (ch.get("blocks") or {}).values():
            if not isinstance(b, dict):
                continue
            if b.get("kind") not in ("dialogue", "mixed", "inner", "speech_cont"):
                continue
            # 只认**已落定**的归属。suggest 是没经过确认的猜测，拿它当事实
            # 会把「这句是我说的」按到错误的人头上（12-04：第 19 章「我是个男的
            # 啊」pred=未定、suggest=拉弥娅，拉弥娅当场被改成男，她 535 行台词
            # 跟着排错声部）。判不出就跳过——宁缺不错，这本书和别的书一样。
            who = str(b.get("pred") or "").strip()
            if not who or who in ("未定", "系统"):
                continue
            t = str(b.get("text") or "")
            quoted = re.findall(r"[\u201c\"]([^\u201d\"]*)[\u201d\"]", t)
            seg = " ".join(quoted) if quoted else t
            if not seg or _CLAIM_HYP.search(seg):
                continue
            if _CLAIM_M.search(seg):
                out.setdefault(who, ("男", b.get("line") or ""))
            elif _CLAIM_F.search(seg):
                out.setdefault(who, ("女", b.get("line") or ""))
    return out


def apply_claims(pdir, result):
    """把自称写进台账：优先级 人工 > 自称 > 模型。

    与 `apply()` 的区别：`apply()` 只补空缺，这里要**能纠正**模型的错判。
    判据仍是「用户有没有手改过」——`genders[k] != auto[k]` 就是手改，绝不动。
    """
    claim = self_claim(result)
    if not claim:
        return 0
    d = load_raw(pdir)
    cur, auto = d.get("genders") or {}, d.get("auto") or {}
    fixed = 0
    for k, (g, ln) in claim.items():
        if g not in ("男", "女"):
            continue
        prev_auto = (auto.get(k) or {}).get("g")
        manual = k in cur and cur[k] != prev_auto
        if manual:
            continue                      # 用户手填的是最终答案
        if cur.get(k) != g:
            fixed += 1
        cur[k] = g
        auto[k] = {"g": g, "why": "第%s行本人自述" % ln, "src": "claim"}
    d["genders"] = {k: v for k, v in cur.items() if v in ("男", "女")}
    d["auto"] = auto
    d["version"] = VERSION
    _dump(pdir, d)
    return fixed


def asked(pdir):
    """模型看过原文、确实判不出的人（`角色性别.json` 的 unknown 段）。

    不记下来，每次「补齐档案」都会把他们重问一遍——实测 15 人烧两分钟，答案
    永远是「未知」。用户 12-01：留空可以，但别反复问同一批人。
    """
    u = load_raw(pdir).get("unknown") or {}
    if isinstance(u, dict):
        return set(k for k in u)
    return set(u)


def mark_unknown(pdir, names):
    if not names:
        return 0
    d = load_raw(pdir)
    u = d.get("unknown")
    if not isinstance(u, dict):
        u = {}
    n = 0
    for k in names:
        if k and k not in u:
            u[k] = 1
            n += 1
    if n:
        d["unknown"] = u
        _dump(pdir, d)
    return n


def resolve_asked(pdir, data, names):
    """模型问过没线索的人：本地新规则能定的补上，返回 {名: 性别}。

    新规则（代称/姓名）上线后，旧工程里已经记进 unknown 的人不该被永远跳过；
    但也不该重新烧一遍模型调用——本地能定就定，定不了继续留空。
    """
    names = [n for n in (names or []) if n]
    if not names:
        return {}
    known = load_raw(pdir).get("genders") or {}
    asked_names = asked(pdir)
    todo = [n for n in names if n not in known and n in asked_names]
    got = local_resolve(data, todo, all_names=names)
    if got:
        apply(pdir, got, src="local")
    return got


def run(pdir, data, names, backend=None, progress=None, log=None, result=None,
        all_names=None):
    """判一轮性别：自称 → 身份词 → 模型两遍 → 强称谓 → 代称 → 姓名。

    `result` 是角色判定结果，给了才能用「角色自己说的话」这一层。
    `all_names` 是全书角色名，用于代称层的「同句有别人名字就跳过」护栏；
    不传时退回本次要判的名字。返回 (改动条数, 未知名单)。
    """
    names = [n for n in (names or []) if n]
    if not names:
        return 0, []
    pool = list(all_names or names)
    # 0) 角色自己说的话：最高优先，能纠正模型的错判（画女硬说男）
    n_claim = apply_claims(pdir, result) if result else 0
    # 1) 名字本身就是证据（众女巫 / 神父 / 龙套（男））
    pre = {n: g for n in names if (g := name_rule(n))}
    n0 = apply(pdir, pre, src="word")[0] if pre else 0
    rest = [n for n in names if n not in pre]

    if backend is None:
        seen, evidence = set(), {}
        got = rules(data, rest, all_names=pool, seen=seen, evidence=evidence)
        n1 = apply(pdir, got, src="rule")[0] if got else 0
        left = [n for n in rest if n not in got]
        # 代称/称谓没有结论时，再从姓名做一般判断（英文名、译名尾字、高频性别字）
        hints = {}
        for n in left:
            h = name_hint(n)
            if _hint_ok(n, h, evidence, seen):
                hints[n] = h
        n2 = apply(pdir, hints, src="name")[0] if hints else 0
        left = [n for n in left if n not in hints]
        if log:
            log("性别：没连上模型，按原文称谓/姓名判出 %d 人（其余留空可手填）"
                % (n0 + n1 + n2))
        return n0 + n1 + n2, left

    # 2) 模型第一遍
    res = judge(data, rest, backend, progress=progress)
    n1 = apply(pdir, res["genders"], res["why"], src="model")[0]
    left = res.get("unknown") or []
    # 调用失败（断网、超时）和「看过确实判不出」要分开：失败的人下一次还得再问，
    # 不能因为一次断网就把他们记成「没线索」。
    fail = res.get("failed") or 0
    # 3) 第一遍拿不准的，换几个位置再看一眼（同一批句子重问答案不会变）
    if left:
        try:
            ctx2 = _contexts(data, left, mode=2)
        except Exception:
            ctx2 = {}
        again = [n for n in left if ctx2.get(n)]
        if again:
            res2 = judge(data, again, backend, progress=None, mode=2)
            n2 = apply(pdir, res2["genders"], res2["why"], src="model2")[0]
            n1 += n2
            fail += res2.get("failed") or 0
            left = [n for n in left if n not in res2["genders"]]
    # 4) 还没有的，退回「X 是个少女」这类写死的称谓 + 代称
    seen, evidence = set(), {}
    got = rules(data, left, all_names=pool, seen=seen,
                evidence=evidence) if left else {}
    n3 = apply(pdir, got, src="rule")[0] if got else 0
    left = [n for n in left if n not in got]
    # 5) 最后从姓名判断：没有证据，或弱证据与姓名同向时才用
    hints = {}
    for n in left:
        h = name_hint(n)
        if _hint_ok(n, h, evidence, seen):
            hints[n] = h
    n4 = apply(pdir, hints, src="name")[0] if hints else 0
    left = [n for n in left if n not in hints]
    if log:
        log("性别：判出 %d 人（名字自带 %d、模型 %d、原文称谓 %d、姓名 %d），%d 人留空"
            % (n0 + n1 + n3 + n4, n0, n1, n3, n4, len(left)))
    if not fail:
        mark_unknown(pdir, left)   # 问过、确实判不出的记下来，下次不再烧一遍
    return n0 + n1 + n3 + n4, left


def selftest():
    import tempfile
    # 模型只能在「上下文没线索 + 明显外国译名」时参考名字常识；
    # 中文名仍不许按字面猜（本地高置信字表负责兜底）。
    assert "外国译名" in _SYS and "中文名" in _SYS
    data = {"chapters": [{"paragraphs": [
        {"line": 1, "clean": "少女抬起头，她就是玛雅。"},
        {"line": 2, "clean": "玛雅是个少女，才十四岁。"},
        {"line": 3, "clean": "玛雅这位少女，胆子比谁都大。"},
        {"line": 4, "clean": "雷恩是个少年，比她大两岁。"},
        {"line": 5, "clean": "雷恩是个少年，肩上背着弓。"},
    ]}]}
    r = rules(data, ["玛雅", "雷恩", "无名"])
    assert r.get("玛雅") == "女" and r.get("雷恩") == "男", r
    assert "无名" not in r
    # 代称证据：同句有别人名字跳过、引号内台词不算、正反冲突留空
    pron = {"chapters": [{"paragraphs": [
        {"line": 10, "clean": "玛雅抬起头，她看了看四周。"},
        {"line": 11, "clean": "玛雅笑了笑，她又低下头。"},
        {"line": 12, "clean": "雷恩握紧剑，他走向门口。"},
        {"line": 13, "clean": "雷恩停住，他没有回头。"},
        {"line": 14, "clean": "玛雅看着雷恩，他笑了。"},
        {"line": 15, "clean": "玛雅说：“他是个好人。”"},
        {"line": 16, "clean": "无名抬头，她叹了口气。"},
        {"line": 17, "clean": "无名低头，他握紧拳头。"},
    ]}]}
    pr = rules(pron, ["玛雅", "雷恩", "无名"])
    assert pr.get("玛雅") == "女" and pr.get("雷恩") == "男", pr
    assert "无名" not in pr, pr
    assert _pronoun_counts("玛雅看着雷恩，他笑了。", "玛雅", ["玛雅", "雷恩"]) == (0, 0)
    assert _pronoun_counts("玛雅说：“他是个好人。”", "玛雅", ["玛雅"]) == (0, 0)
    # 姓名一般判断：英文名中译名、拉丁名、中文高频字；冲突/模糊留空
    assert name_hint("玛丽") == "女" and name_hint("约翰") == "男"
    assert name_hint("Mary") == "女" and name_hint("JOHN") == "男"
    assert name_hint("王芳") == "女" and name_hint("李强") == "男"
    assert name_hint("德亚") == "" and name_hint("众士兵") == ""
    assert name_hint("王芳强") == ""          # 正反冲突
    # 描述性角色名直接写着性别：蓝衣男子 / 红衣女子 / 女性冒险者
    assert name_rule("蓝衣男子") == "男" and name_rule("红衣女子") == "女"
    assert name_rule("女性冒险者") == "女" and name_rule("男性冒险者") == "男"
    # 带前缀的常见英文名：老约翰 / 小玛丽，不能因为「翰」是译名常见字就放弃
    assert name_hint("老约翰") == "男" and name_hint("小玛丽") == "女"
    assert name_hint("老约翰.史密斯") == "男"
    assert name_hint("老约翰逊") == ""       # 只认完整的英文名，不做模糊包含
    assert name_hint("马克杯") == ""         # 不能把物品名当成英文名后缀
    # 文中实际出现的常见译名男名（2026-12-07 用户点名）
    for n in ("阿普顿", "波文", "裴迪南", "伊尔凡"):
        assert name_hint(n) == "男", (n, name_hint(n))
    assert name_hint("裴迪南大公") == "男"   # 封号“大公”要先剥掉再查表
    # 中文名内置高置信性别字：小花 / 壮壮；清不偏男女，不能硬判
    assert name_hint("张小花") == "女" and name_hint("刘壮壮") == "男"
    assert name_hint("叶清") == ""
    assert name_hint("阿曼达") == "女"       # 达是两性译名尾，不能当男性字
    assert name_hint("木精灵小孩子") == ""   # “灵”在种族词里太常见，不能判女
    assert name_hint("王壮丽") == ""         # 壮男 + 丽女，正反冲突留空
    assert name_hint("花荣") == ""           # 花是姓，不能按姓里的字判女
    # 职业/生物/群体名不是个人姓名，不能按字面性别字硬判
    assert name_hint("卫兵") == "" and name_hint("红龙") == ""
    assert name_hint("海军大臣") == "" and name_hint("海军助理") == ""
    # 复合译名只看前面的本名段；封号/族名不参与判断
    assert name_hint("布丽姬特.奥斯丁") == "女"
    assert name_hint("卡兰希斯.翡翠之冠") == ""
    # 正反代称接近时不算「确定」，必须留空
    mixed = {"chapters": [{"paragraphs": [
        {"line": 30, "clean": "古老之灵开口，他说道。"},
        {"line": 31, "clean": "古老之灵停顿，他又开口。"},
        {"line": 32, "clean": "古老之灵叹息，他沉默。"},
        {"line": 33, "clean": "古老之灵低语，她回应。"},
        {"line": 34, "clean": "古老之灵回望，她等待。"},
    ]}]}
    assert "古老之灵" not in rules(mixed, ["古老之灵"])
    # 句子以别的角色为宾语时，他/她不算目标角色的证据
    assert _pronoun_counts("看到玛雅，他愣了一下。", "玛雅", ["玛雅"]) == (0, 0)
    assert _pronoun_counts("玛雅对他点了点头。", "玛雅", ["玛雅"]) == (0, 0)
    # 引号剥离不能把后面的旁白粘进同一句
    assert _pronoun_counts("玛雅说：“雷恩，你走吧。”他转身离开。", "玛雅",
                           ["玛雅", "雷恩"]) == (0, 0)
    # 非人物/群体名不进代称层
    assert _pronoun_counts("系统提示：目标已逃脱，他跑不远。", "系统", ["系统"]) == (0, 0)
    grp = {"chapters": [{"paragraphs": [
        {"line": 40, "clean": "众士兵中，他第一个冲上去。"},
        {"line": 41, "clean": "众士兵里，他又喊了一声。"},
    ]}]}
    assert "众士兵" not in rules(grp, ["众士兵"])
    # 判定池要含全书已知角色：同句有别的名字就跳过代称
    pool = {"chapters": [{"paragraphs": [
        {"line": 42, "clean": "玛雅看着雷恩，他笑了。"},
        {"line": 43, "clean": "玛雅朝雷恩点头，他又笑了。"},
    ]}]}
    assert "玛雅" not in rules(pool, ["玛雅"], all_names=["玛雅", "雷恩"])
    # 姓名层兜底：单个同向代称可用；冲突/不确定证据下不能补
    conf = {"chapters": [{"paragraphs": [
        {"line": 50, "clean": "艾琳娜抬头，她叹了口气。"},
        {"line": 51, "clean": "艾琳娜低头，她又叹了口气。"},
        {"line": 52, "clean": "艾琳娜转身，他握紧拳头。"},
        {"line": 53, "clean": "艾琳娜停住，他没有回头。"},
        {"line": 54, "clean": "艾琳娜沉默，他先开口。"},
    ]}]}
    assert local_resolve(conf, ["艾琳娜"], all_names=["艾琳娜"]) == {}
    weak_m = {"chapters": [{"paragraphs": [
        {"line": 70, "clean": "波文感激不已，他需要那些魔法素材。"},
    ]}]}
    assert local_resolve(weak_m, ["波文"], all_names=["波文"]) == {"波文": "男"}
    weak_f = {"chapters": [{"paragraphs": [
        {"line": 71, "clean": "玛丽抬起头，她笑了笑。"},
    ]}]}
    assert local_resolve(weak_f, ["玛丽"], all_names=["玛丽"]) == {"玛丽": "女"}
    # 强称谓仍要进 local_resolve（asked 名单也能靠它补）
    strong = {"chapters": [{"paragraphs": [
        {"line": 60, "clean": "阿兹是个少女，才十四岁。"},
        {"line": 61, "clean": "阿兹是个少女，胆子很大。"},
    ]}]}
    assert local_resolve(strong, ["阿兹"], all_names=["阿兹"]) == {"阿兹": "女"}
    # 拉尾/译名冲突不能硬判；常见英文名要能命中
    assert name_hint("尼古拉") == "" and name_hint("德古拉") == ""
    assert name_hint("哥斯拉") == "" and name_hint("罗斯") == ""
    assert name_hint("简") == "女" and name_hint("杰西卡") == "女"
    assert name_hint("罗拉") == "女"
    lr = local_resolve(pron, ["玛雅", "雷恩", "无名"], all_names=["玛雅", "雷恩", "无名"])
    assert lr.get("玛雅") == "女" and lr.get("雷恩") == "男", lr
    assert "无名" not in lr, lr
    # 问过没线索的人，本地新规则能定的直接补，不再调模型
    d2 = tempfile.mkdtemp()
    mark_unknown(d2, ["玛雅"])
    got_local = resolve_asked(d2, pron, ["玛雅", "雷恩", "无名"])
    assert got_local == {"玛雅": "女"}, got_local
    assert load_raw(d2)["genders"].get("玛雅") == "女"
    for f in os.listdir(d2):
        os.remove(os.path.join(d2, f))
    os.rmdir(d2)
    # 名字自带性别证据：群体声部、身份词、行内龙套括号
    assert name_rule("众女巫") == "女" and name_rule("神父") == "男"
    assert name_rule("龙套（男）") == "男" and name_rule("黑袍人") == ""
    assert name_rule("龙套（女）2") == "女" and name_rule("龙套（男）3") == "男"
    # 不带性别的「龙套N」必须留空：它正是「性别待用户决定」的那一档。
    assert name_rule("龙套") == "" and name_rule("龙套4") == ""
    d = tempfile.mkdtemp()
    n, g = apply(d, {"玛雅": "女", "雷恩": "男"}, {"玛雅": "第1行"})
    assert n == 2 and g == {"玛雅": "女", "雷恩": "男"}, (n, g)
    # 用户改过（与 auto 不同）→ 重判不动
    raw = load_raw(d)
    raw["genders"]["雷恩"] = "女"
    json.dump(raw, io.open(_path(d), "w", encoding="utf-8"), ensure_ascii=False)
    n2, g2 = apply(d, {"玛雅": "女", "雷恩": "男"})
    assert n2 == 0 and g2["雷恩"] == "女", (n2, g2)
    # 自动结果相同 → 不重复计数
    n3, _ = apply(d, {"玛雅": "女"})
    assert n3 == 0
    # 「问过、确实判不出」要记住：否则每次补齐档案都把这批人重问一遍（实测 15 人 2 分钟）
    assert asked(d) == set()
    assert mark_unknown(d, ["红龙", "绿龙"]) == 2
    assert asked(d) == {"红龙", "绿龙"}
    assert mark_unknown(d, ["红龙"]) == 0
    assert load_raw(d)["genders"].get("雷恩") == "女"   # 记 unknown 不能碰生效表
    for f in os.listdir(d):
        os.remove(os.path.join(d, f))
    os.rmdir(d)
    print("role_gender selftest: 通过")


if __name__ == "__main__":
    selftest()
