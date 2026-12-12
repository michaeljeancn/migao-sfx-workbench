# -*- coding: utf-8 -*-
"""指称对应表：同一个角色的多种叫法，靠证据合并成一条。

用户口径（11-26）：角色抽取要留一份对应表——有人名的直接对应；突然出现的
新称呼先按新角色记下，后续过程中一旦能确定是已出现过的角色，就合并。

为什么必须这么做：原稿是**按章**叙述的。主角在第三章不认识某人，只能写成
「穿红衣的男人」，到第五章此人才自我介绍「我叫张三」。若每章独立判定，
这就是两个角色——张三前 10 句对白凭空消失，还多出一个查无此人的描述。
所以描述性指称必须先作为**独立角色**记下来（不能丢），再靠证据并回去。

证据三档，只有①②自动合并，③只出候选给用户看：
  ① 自称——同一章里「我叫张三」，且本章只有这一个待定指称 → 合并；
  ② 唯一——全书只有一个待定描述性指称 → 任何一处自称都归它；
  ③ 特征——修饰语（红衣/独眼/银发）与某人小传/其他指称重叠 → 只提示。
反证：两个指称在同一章里**交替说话**，那肯定是两个人，永不合并。

另有一类「同一个人被写成两种字形」：原书错字（卡尔米／卡米尔、梅维斯／
梅薇丝）。这类不靠语义，靠**全文分布**裁决，见下方 `bind_variants`。

对应表落在项目目录 `角色别名.json`，用户可直接改；`src="user"` 的条目
自动合并永不覆盖（人工高于规则）。
"""
import bisect
import io
import json
import meter
import os
import re

VERSION = "3"
CACHE_NAME = "角色别名.json"

# 人形名词：描述性指称的尾巴
_TAIL = r"(?:男人|女人|少年|少女|年轻人|中年人|老者|老人|男子|女子|身影|人)"

# 修饰语里必须有的「可辨识特征」。只有泛称（有的人/这样的人/其他人）或只有
# 年龄（年轻人/老者）都不够——那是泛指，不是某个具体角色。
# 判据：颜色 / 服饰动作 / 身体特征，这三类能区分「哪一个」。
# 动词类特征要「及物」：「穿红衣」是特征，「穿过人群」「持有」「握关于」不是。
# 漏这两个字，末世/都市文里「穿越到人山人海的人」会被当成一个角色（实测 265 种里
# 前 10 就有 4 个是这类动词短语）。
_FEAT = re.compile(
    r"(?:穿(?![越过])|戴|披|裹|遮|持(?![有])|握(?![关手])|拄|抱|扛)"
    r"|独眼|独臂|断臂|断腿|跛|疤|纹身|光头|秃|蒙面|白大褂|"
    r"红|黑|白|银|金|青|灰|绿|蓝|紫|褐|棕|花白")

# 指示词前缀：剥掉它之后还剩特征才算具体（「那个穿红衣的男人」算，「那个年轻人」不算）
_DEMON_PRE = re.compile(r"^(?:这个|那个|这些|那些|一个|两个|三个|几个|某个|几个|一位|那位|这位)")

# 泛指：即使形态像描述性指称，也不是某个具体的人
_GENERIC = set("""
有的人 这样的人 那样的人 那些人 其他的 其他的 无数的 所有的 每个人 任何人
这些人 某些人 别人 他人 旁人 众人 所有人 一个人 两个人 三个人 一群人
这里的人 那里的人 城里的人 村里的人 教团的人 家族的人 手下的人 身边的人
自己的人 对方的人 上面的人 下面的人 外面的人 里面的人 成年的人 年老的人
""".split())

_TAIL_GENERIC = set("有些人 有的人 这种人 那种人 什么人 任何人".split())

# 「…的描述性指称」：允许前面有定语，但整体不能太长
# 修饰语最多 8 字：太宽的 {2,10} 会把前面的动词一起吞掉
# （「看着眼前这个穿红衣的男人」会从「看着」开始匹配成一个长修饰语）
_P_DESC = re.compile(
    r"([\u4e00-\u9fa5]{2,8}的" + _TAIL +
    r"|那(?:个|位|名|只)[\u4e00-\u9fa5]{0,8}" + _TAIL + r")")

# 裸代称：特征 + 人形名词。三类形态，共同前提是「特征落在具象物上」：
#   ① 服饰动作 + 人 —— 持枪人 / 蒙面人 / 披甲人
#   ② 身体特征 + 人 —— 独眼老者 / 光头大汉
#   ③ 颜色 + 服饰/族裔 + 人 —— 黑衣人 / 白种人 / 绿巨人
# ③ 必须夹一个具象物（衣/袍/种/巨…），不能写成「颜色 + 任意 0-3 字」：
# 纯形状扫全书会命中 4586 种，绝大多数是「或者/让人/没有人」；只放宽到颜色也
# 不行——「叶展青两人」「青璇两个人」会把名字里的「青」当颜色（实测占前 20 的 7 个）。
_NOV = r"[^\s的了着是在和与对向把被给让过有关于到去来入出么们这那他她]"
_P_BARE = re.compile(
    r"((?:穿|戴|披|裹|蒙|遮|持|握|拄|抱|扛)" + _NOV + r"{0,2}" + _TAIL +
    r"|(?:独眼|独臂|断臂|断腿|跛|疤|纹身|光头|秃|蒙面)" + _NOV + r"{0,2}" + _TAIL +
    r"|(?:红|黑|白|银|金|青|灰|绿|蓝|紫|褐|棕|花白)"
    r"(?:衣|袍|衫|甲|巾|纱|冠|帽|靴|斗篷|披风|面纱|发|须|种|巨)" + _NOV + r"{0,2}" + _TAIL + r")")

# 无特征的场景泛称（帅哥 / 胖子 / 老者 / 少女）。形状上认不出是谁，但在
# 「本章只有他一个未定人物」时就是唯一的那个人。只在本章内用，不跨章。
_GENERIC_ALIAS = set("""
帅哥 美女 胖子 瘦子 高个 矮个 大个子 小个子 老头 老太太 老者 老人 少女 少年
青年 汉子 大汉 姑娘 女人 男人 少女 小孩 孩子 少年 侍女 仆人 侍卫 士兵 商人
""".split())

# 说话位置：说话动词 或 「：」后接引号。与 role_discover 同源，长词优先。
import role_rules as RR                                  # noqa: E402
_V_LONG = "|".join(sorted(RR.SPEECH_VERB.split("|"), key=len, reverse=True))
_P_SPEAK = re.compile("(?:" + _V_LONG + r")|[：:]\s*[“\"]")

# 自称：可靠的是「我叫X」「称呼我为X」「我的名字是X」。
# 「我就是X」不可靠（「我就是这样的人」「我就是为了他才来找你」），不收。
_P_INTRO = re.compile(
    r"(?:(?<![等请让要教派])我(?:叫|的名字(?:是|叫)|名为)|"
    r"可以(?:叫我|称我为|称呼我为)|"
    r"(?:你|您|阁下|大人)?(?<![等请让])叫我|"
    r"称呼我为)\s*[「“\"']?([\u4e00-\u9fa5A-Za-z.·]{2,12})")

# 自称抽出来是称谓而不是名字：「你应该称呼我为大人」
_INTRO_TITLE = set("""
大人 陛下 阁下 殿下 先生 女士 小姐 少爷 老师 师父 队长 将军 团长 军团长
主教 大主教 教宗 祭司 大祭司 首长 长官 老板 老大 哥哥 姐姐 弟弟 妹妹
""".split())

# 自称抽出来的不能是这些：代词、指示、虚词开头
_INTRO_BAD_HEAD = set("我你他她它这那哪什怎个样些声位名")
_INTRO_BAD_TAIL = set("的了着是在和与对向把被给让使而却便就也都又还只才")
_INTRO_STOP = set("""
这样的人 那个苦主 您虔诚的信徒 你的人 我的朋友 你的朋友 一声 个名字 什么
""".split())

# 「叫我安东尼就好」「我叫马坦，大人」：名字后面粘的语气词要剥掉
_INTRO_TAIL = re.compile(r"(?:就好|就行|就可以了|就行吧|吧|了|啊|呢|哦|嘛|呀|哈)+$")

# 片段边界
_BOUND = set("，。；！？：、 　“”\"'（）()《》\n\t")


def _clean_mention(s):
    """描述性指称只做轻度清理：去空白、去首尾虚词，不动「的」。"""
    s = (s or "").strip(" 　，,、。；;：:")
    if not s:
        return ""
    if s in _GENERIC or s in _TAIL_GENERIC:
        return ""
    if len(s) < 3 or len(s) > 14:
        return ""
    # 泛指形态：以这些开头的一律不是具体角色
    if re.match(r"^(有|这样|那样|其他|其他|所有|每|任何|这些|某些|别|旁|众|一|两|三|几)", s):
        return ""
    # 剥掉指示词后必须还剩可辨识特征，否则「那个年轻人」这类没有区分度
    core = _DEMON_PRE.sub("", s)
    if not _FEAT.search(core):
        return ""
    # 数量词短语不是某个人：「光头几人」「新出三个紫色级别的人」「持一个小时运动量的人」
    if re.search(r"[一二两三四五六七八九十几多][个位名只群种条件张把支人次岁]", core):
        return ""
    # 含介词的短语是「谁对谁做了什么」，不是「这个人是谁」：「叶展青对旁边的人说道」
    if re.search(r"[对向朝跟和与把被让给冲望]", core):
        return ""
    # 指称里不能有人称代词或说话动词
    if re.search(r"(他|她|它|我们|你们|他们|她们|说道|问道|笑道|答道|喊道|叫道)", s):
        return ""
    return s


def mentions(text):
    """一段文本里所有描述性指称（不要求在说话位置）。

    只用于「这个人长什么样」这类特征比对；**判定谁在说话时用 speech_mentions**。
    扫全文会把叙述里的判断句当指称（「坎贝尔公爵是一个正直的人」），不能直接当角色。
    """
    out = []
    for _s, _e, raw in _desc_iter(text or ""):
        s = _clean_mention(raw)
        if s and s not in out:
            out.append(s)
    return out


def speech_mentions(text):
    """只在**说话位置**出现的描述性指称。

    原稿按章叙述：主角第三章还不认识某人，只能写「穿红衣的男人说道」。
    这类指称必须能进候选，否则这 10 句对白无处归属、只能记成「未定」。
    判据与 role_discover 一致：回退到标点取片段，指称要在片段领头。
    """
    out = []
    for m in _P_SPEAK.finditer(text or ""):
        j = m.start()
        while j > 0 and m.start() - j < 16 and text[j - 1] not in _BOUND:
            j -= 1
        d = _desc_at(text[j:m.start()])
        if d and d not in out:
            out.append(d)
    return out


_DESC_PATTERNS = (_P_DESC, _P_BARE)

# 原文自己给出的等同关系：「长发女，也就是红姐」「黑衣人，本名张三」。
# 这是全书里唯一**不需要推断**的合并依据——比时序、比特征都硬。
# 必须要求「新称呼后面紧跟标点」，否则「也就是说」「也就是这家店的店长」
# 这类解释句会被当成命名（实测一本 1000 万字的书里「也就是」出现 710 次，
# 绝大多数是解释，不是命名）。
_P_APPOS = re.compile(
    r"([\u4e00-\u9fa5]{2,6})[，,]\s*"
    r"(?:也就是|本名|真名|原名|又名|外号|名叫|叫做)\s*[，,]?\s*"
    r"([\u4e00-\u9fa5]{2,3})(?=[，,。；！？、”’」』\s]|$)")
_APPOS_STOP = set("""这样 那样 这么 那么 什么 怎么 如此 一样 这些 那些 这样 这种
这时候 此时 现在 刚才 他的 她的 我们 你们 他们 大家 自己""".split())


# 别名形态闸门：自动产出的别名必须「看起来像一个称呼」。
# 「个买他命的人」是 apposition 贪婪匹配吞进来的残片，「就连寂静教会的教宗」
# 把连词一起带进了称呼。用户手动指定的别名（src="user"）豁免——那是合法的
# 合并操作，不是造名。
_ALIAS_BAD_HEAD = ("就连", "而", "个", "这", "那", "他", "她", "它", "把",
                   "被", "让", "给", "在", "从", "对", "向", "跟",
                   "所", "能", "是", "有", "没", "不", "要", "会", "想", "说",
                   "看", "听", "走", "来", "去", "也", "都", "很", "太", "一",
                   "二", "三", "几", "某", "每", "各", "众")
_ALIAS_BAD_TAIL = ("的人", "的", "们", "者", "时候", "地方", "东西")


def alias_shape_ok(s, src="rule"):
    """自动别名形态闸门。用户指定的一律放行。"""
    if src == "user":
        return True
    t = (s or "").strip()
    t = re.sub(r"[\s　]+", "", t)
    if not (2 <= len(t) <= 12):
        return False
    for h in _ALIAS_BAD_HEAD:
        if t.startswith(h):
            return False
    for w in _ALIAS_BAD_TAIL:
        if t.endswith(w):
            return False
    if re.search(r"[，,。！？；：、\s“”‘’]", t):
        return False
    return True


def apposition(text):
    """原文里的等同声明：[(旧称呼, 新称呼, 原句片段)]。

    「长发女，也就是红姐，环视了下四周」→ ("长发女", "红姐", 原句)。
    只认叙述里的声明，不认对白内容（对白里的「也就是说」是角色在解释事情）。
    """
    out = []
    for m in _P_APPOS.finditer(text or ""):
        a, b = m.group(1), m.group(2)
        if a in _APPOS_STOP or b in _APPOS_STOP or a == b:
            continue
        if len(a) < 2 or len(b) < 2:
            continue
        if not alias_shape_ok(a) or not alias_shape_ok(b):
            continue
        seg = (text or "")[max(0, m.start() - 12):m.end() + 12]
        out.append((a, b, seg))
    return out


def _desc_iter(frag):
    """一句话里所有描述性指称的位置（含「X 的 + 人」与「特征 + 人」两种形态）。"""
    out = []
    for rx in _DESC_PATTERNS:
        for m in rx.finditer(frag or ""):
            out.append((m.start(), m.end(), m.group(1)))
    out.sort()
    return out


def _desc_at(frag, strict=True):
    """片段**末尾**是不是一个描述性指称（「穿红衣的男人低声」→「穿红衣的男人」）。

    只认末尾，是因为我们要的是「谁在说话」：名字在片段中间说明说话的是别人。
    strict 还要求指称在片段**领头**——「看着眼前这个穿红衣的男人说道」里
    说话的不是那个男人，前面还有成分。
    """
    frag = (frag or "").strip(" 　")
    if not frag:
        return ""
    best = ""
    for _s, e, raw in _desc_iter(frag):
        # 叙述里常以冒号收尾（「穿红衣的男人说道：」），先剥掉
        tail = frag[e:].rstrip("：: 　")
        # 后面只允许状语（低声/冷冷/忽然…）与说话动词，最多 6 字
        if len(tail) > 6 or re.search(r"[，。；！？：、]", tail):
            continue
        s = _clean_mention(raw)
        if not s:
            continue
        if strict and _s > 0 and not frag[:_s].rstrip().endswith("的"):
            continue
        best = s
    return best


def self_intro(text):
    """一段文本里的自称：返回 [(名字, 原句片段)]。

    Qwen/人工都可能把「我就是这样的人」当自我介绍，所以只认
    「我叫 / 称呼我为 / 我的名字是」，不认「我就是」。
    """
    out = []
    for m in _P_INTRO.finditer(text or ""):
        name = _INTRO_TAIL.sub("", m.group(1) or "")
        if not name or name in _INTRO_STOP or name in _INTRO_TITLE:
            continue
        if name[0] in _INTRO_BAD_HEAD or name[-1] in _INTRO_BAD_TAIL:
            continue
        if re.search(r"(说|道|问|笑|样|些|么|个|声)", name):
            continue
        if len(name) < 2:
            continue
        seg = (text or "")[max(0, m.start() - 10):m.end() + 6].strip()
        out.append((name, seg))
    return out


def _plausible(s):
    """像不像一个称呼（用于过滤自称抽出来的碎片）。"""
    if not s or len(s) < 2 or len(s) > 14:
        return False
    if s in ("系统", "未定"):
        return False
    if s[0] in _INTRO_BAD_HEAD or s[-1] in _INTRO_BAD_TAIL:
        return False
    return True


class Table(object):
    """对应表：alias → 正式名。用户写的条目不覆盖。"""

    def __init__(self, path=None):
        self.path = path
        self.aliases = {}
        self.unresolved = []
        self.rejected = []
        self.candidates = {}     # {代称: [{to, why, score}]}：只提示，不自动合
        self.pending = {}        # 待定角色表：前文出现、真名还没露的角色
        self.generic = {}        # 身份称呼的位置台账（词级表里永远不放身份词）
        self.feat_checked = []   # 特征合并问过模型、没有合并的称呼（避免重复问）
        self.manual = {}         # 手工角色合并：from → to（只影响出稿，可分离）
        self.new_roles = []      # 用户新建的空角色（用于同名分离，等逐句分配）
        self.load()

    def load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            d = json.load(io.open(self.path, encoding="utf-8"))
        except Exception:
            return
        for k, v in (d.get("aliases") or {}).items():
            if isinstance(v, str):
                self.aliases[k] = {"to": v, "src": "auto", "why": ""}
            elif isinstance(v, dict) and v.get("to"):
                self.aliases[k] = v
        self.unresolved = list(d.get("unresolved") or [])
        self.rejected = list(d.get("rejected") or [])
        self.candidates = dict(d.get("candidates") or {})
        self.pending = dict(d.get("pending") or {})
        self.generic = dict(d.get("generic") or {})
        self.feat_checked = list(d.get("feat_checked") or [])
        self.manual = dict(d.get("manual") or {})
        self.new_roles = list(d.get("new_roles") or [])

    def save(self):
        if not self.path:
            return False
        d = {"version": VERSION,
             "aliases": self.aliases,
             "unresolved": self.unresolved,
             "rejected": self.rejected,
             "candidates": self.candidates,
             "pending": self.pending,
             "generic": self.generic,
             "feat_checked": self.feat_checked,
             "manual": self.manual,
             "new_roles": self.new_roles}
        tmp = self.path + ".tmp"
        try:
            with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
            return True
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            return False

    def canon(self, name):
        """查最终名；表里没有就返回原名。"""
        seen = set()
        cur = name
        while cur in self.aliases and cur not in seen:
            seen.add(cur)
            cur = self.aliases[cur].get("to") or cur
        return cur

    def reject(self, alias):
        """用户说「这两个不是一个人」：记下来，自动规则以后不许再合。

        只删条目是不够的——下一次判定规则又会把它合回去，用户等于白改。
        """
        if not alias:
            return False
        if alias not in self.rejected:
            self.rejected.append(alias)
        self.aliases.pop(alias, None)
        if alias in self.unresolved:
            self.unresolved.remove(alias)
        return True

    def bind(self, alias, target, why="", chapter="", src="auto", bad=None):
        """把 alias 绑到 target。用户条目不许被自动合并改掉。

        bad 非空表示「alias 是原文写错的那一种写法」，记下来供角色表与页面标记。
        """
        if not alias or not target or alias == target:
            return False
        # 身份/职务词是**类名**，不是某个人的别名：本书「伯爵」同时是卡文迪许、
        # 奥斯丁、洛朗三家的称呼，「魔女」还分时间/愿望/双生/吞食四个。自动层
        # 一旦把它整词绑给某个人，其余人的台词会成片判错。只有人工可以绑；
        # 位置级归属写进 generic 台账（哪一章哪一行），不进这张词级表。
        # 例外是 src="auto_ident"：台账证明该词全书只指一个人（ident_unique），
        # 这时它确实是那个人的别名，绑上去才不会在角色表里多出一条「国王」。
        if src not in ("user", "auto_ident") and alias in _ident_set():
            return False
        if alias in self.rejected:
            if src != "user":
                return False                 # 用户断开过，规则不许再合
            self.rejected.remove(alias)
        old = self.aliases.get(alias)
        if old and old.get("src") == "user" and src != "user":
            return False
        # 防止 A→B 与 B→A 成环
        if self.canon(target) == alias:
            return False
        rec = {"to": target, "src": src, "why": why, "chapter": chapter}
        if bad:
            rec["bad"] = dict(bad)
        elif old and old.get("bad"):
            rec["bad"] = old["bad"]
        self.aliases[alias] = rec
        if alias in self.unresolved:
            self.unresolved.remove(alias)
        return True


# 称谓前缀：「魔女梅薇丝」是「称谓 + 名字」，合并到「梅薇丝」。
_TITLE_PRE = re.compile(
    r"^(老管家|管家|魔女|大魔女|先生|大人|陛下|小姐|女士|大祭司|大主教|教宗|牧首|"
    r"首相|王后|公主|大王子|二王子|骑士|法师|牧师|祭司|船长|老板|队长|团长|会长|"
    r"主教|大公|公爵|伯爵|子爵|男爵|勋爵|长老|大师|助理|副官|亲信|卫兵|侍者)")
_SEP_NAME = re.compile(r"[.·]")


# 「专名+封号」的两种称呼：爵位与职务。一个人可以既有爵位又有差事
# （「帕林子爵」被国王提拔成「帕林首相」），这两种写法要并成一个人；
# 而两个爵位（哈德逊公爵 / 哈德逊伯爵）通常是父子两代人，**不并**。
_PEER_RANK = ("大公", "公爵", "侯爵", "伯爵", "子爵", "男爵")
_PEER_OFFICE = ("首相", "大臣", "将军", "元帅", "统领", "执政官", "议长")
_PEER_NAME = re.compile("^([\u4e00-\u9fa5]{2,4})(%s)$"
                        % "|".join(_PEER_RANK + _PEER_OFFICE))


def bind_structural(result, table=None, data=None):
    """结构归一：同一个人的几种**写法**，不靠语义就能确定的两种。

      ① 西式全名——短名是长名带中点/句点的前半段（亚伯 ⊂ 亚伯.杜瓦尔）；
      ② 称谓前缀——去掉「魔女/大祭司/伯爵…」后剩下的名字也在表里。
      ③ 同专名的爵位／职务互换（帕林子爵 = 帕林首相）。
      ④ 专属称号——原文写过「紫塔之主阿道夫」这种**称号紧贴人名**的，
         称号就是那个人的头衔（给了 data 才做，要回原文找证据）。

    「国王」与「国王管家」不合并：前缀不是称谓，可能是两个人。

    这几条原在 `role_assign._merge_aliases` 里直接改数据，现在改成写进对应表，
    由 `Table.canon` 统一应用——合并只留一处真源，用户手改的那条才不会被盖。
    """
    table = table or Table(None)
    cnt = {}
    for ch in ((result or {}).get("chapters") or {}).values():
        for b in (ch.get("blocks") or {}).values():
            for k in ("pred", "suggest"):
                n = b.get(k)
                if n and n not in ("未定", "系统"):
                    cnt[n] = cnt.get(n, 0) + 1
    if len(cnt) < 2:
        return []
    names = set(cnt)
    out = []
    tower = _tower_owner(data, names) if data else {}
    for n in sorted(names):
        target, why = None, ""
        for m in sorted(names):
            if m == n or len(m) <= len(n):
                continue
            if _SEP_NAME.search(m) and m.startswith(n):
                target, why = m, "西式全名"
                break
        if not target:
            mt = _TITLE_PRE.match(n)
            if mt and len(n) - mt.end() >= 2:
                short = n[mt.end():]
                if short in cnt:
                    target, why = short, "称谓前缀"
        if not target:
            # ③ 同专名的爵位 / 职务两种称呼：「帕林首相」与「帕林子爵」是一个人。
            #    只看封号部分，专名必须完全一样；两个爵位的组合不并（父子两代）。
            m1 = _PEER_NAME.match(n)
            if m1:
                for m in sorted(names):
                    m2 = _PEER_NAME.match(m) if m != n else None
                    if not m2 or m2.group(1) != m1.group(1):
                        continue
                    a, b = m1.group(2), m2.group(2)
                    mix = ((a in _PEER_RANK and b in _PEER_OFFICE)
                           or (a in _PEER_OFFICE and b in _PEER_RANK))
                    if mix and cnt.get(m, 0) > cnt.get(n, 0):
                        target, why = m, "同专名的爵位与职务"
                        break
        if not target:
            # ④ 专属称号：原文写过「紫塔之主阿道夫」→ 称号就是阿道夫的头衔。
            #    只在**称号后紧贴的唯一人名**时才成立（见 _tower_owner）。
            if n in tower:
                target, why = tower[n], "专属称号"
        if target and table.bind(n, target, why=why, src="auto"):
            out.append((n, target, why))
    return out


# 「X之主」这类专属称号：只有塔主/领主这种全书唯一的头衔才够格，
# 「老板」「队长」不算——那些是通用称谓，交给 _TITLE_PRE。
_OWNER_TITLE = re.compile(r"^[一-龥]{1,2}之主$")


def _tower_owner(data, names):
    """从原文找「称号紧贴人名」的唯一对应：{称号: 人名}。

    判定很窄，只有三种证据同时满足才认：
      ① 原文出现过「称号 + 人名」紧邻（中间无「的」等结构词）；
      ② 这本书里该称号只接这一个名字（接了两个以上就不唯一，不认）；
      ③ 那个人名本身在角色表里出现过（是判定出来的实体）。
    这样「作为黑塔之主的弟子，德亚…」不会被当成「德亚就是黑塔之主」。
    """
    if not data:
        return {}
    corpus = _corpus_text(data)
    if not corpus:
        return {}
    hit, who = {}, {}
    for title in names:
        if not _OWNER_TITLE.match(title):
            continue
        for m in re.finditer(re.escape(title) + "([一-龥]{2,6})", corpus):
            tail = m.group(1)
            for L in range(len(tail), 1, -1):
                if tail[:L] in names and tail[:L] != title:
                    hit.setdefault(title, set()).add(tail[:L])
                    break
    for title, owners in hit.items():
        if len(owners) == 1:
            who[title] = next(iter(owners))
    return who


# ======================= 原文错字／异写 =======================
# 用户口径（11-10 已定、11-26 重申）：原书可能有错字错词，同一个人被写成两种
# 字形。要**根据全文**判断是不是笔误——哪种写法贯穿全书、哪种只在个别处冒出
# 来；确认之后按**第一次出现**的写法合并，并把原错误记下来（不静默改）。
#
# 为什么不能只看字面：雷蒙德／雷克斯 差两字、霍金／霍根 差一字，都是**不同的
# 人**；卡尔米／卡米尔 只是把两个字调了个序。所以字面相似只用来**找候选**，
# 判定靠三条：①读音相同或同字换位 ②全文次数悬殊 ③从不在同一段里并列出现。
VARIANT_MIN = 3          # 2 字名里称谓太多（大祭司／大主教），不做自动判断
VARIANT_RATIO = 0.15     # 少数写法超过多数写法的 15% → 更像两个实体

# 同音字组：组内任一对照视为「同音」。**宁可少收**——表外只是不自动合并，
# 不会误并。刻意按声母韵母分组（不区分声调，错字常同音不同调）。
_HOMO_TEXT = """
威微薇危巍韦围唯维潍违伟伪委萎纬慰卫位味未魏谓畏为
斯丝思司私撕嘶四寺似饲肆嗣祀巳
诗师狮尸失施湿石时十实识食蚀史使始士氏示世市式事侍势视试饰室是适逝释誓仕
米迷谜弥眯靡糜秘密蜜觅泌幂
尔耳儿而饵洱二贰迩珥
奇齐骑棋旗祈祁琦琪崎其期欺漆七妻戚凄栖岂企启起气汽弃器泣契砌
莎沙纱砂杀傻
莉丽利力历厉立粒笠李里理礼离梨犁璃黎篱狸沥例隶栗吏
特忒忑
卡咖咔
拉啦喇
娅亚雅压押鸭牙芽崖哑讶
派湃拍排牌徘
翠脆萃悴淬瘁摧
蒂帝弟第地低底抵滴敌笛迪涤递缔
伊依衣一医仪宜移遗疑姨夷怡意义艺忆议译易益异翼亦役疫毅逸溢乙已以
文纹闻蚊温瘟稳吻问
雷蕾磊累泪类
蒙萌盟檬朦猛梦孟
德得
克刻客课柯珂颗棵科可
金今津斤巾筋禁尽近进劲晋
根跟
三山珊衫善扇闪
林琳霖淋临邻鳞麟
娜纳呐钠
露路卢鲁陆鹿璐禄
西希曦熙溪夕汐膝习席袭洗喜细系戏
托拖脱陀驼
马玛码蚂
穆木牧幕慕墓暮目
萨洒撒
塞赛腮噻
塔踏塌榻
波玻菠拨博伯勃泊柏
弗福夫芙扶符服伏浮府辅复付富
罗洛珞落骆络
艾爱埃哀矮
安庵按暗岸
贝倍备背北杯悲
比毕碧壁必避鼻彼笔
布步部捕卜
采彩菜蔡才财
"""
_SOUND_GROUP = {}
for _gi, _line in enumerate(_HOMO_TEXT.split()):
    for _ch in _line:
        _SOUND_GROUP.setdefault(_ch, _gi)
# 组 id → 组内所有字（建正则字符类用，省得每次都回头扫 _HOMO_TEXT）
_GROUP_CHARS = {}
for _ch, _gi in _SOUND_GROUP.items():
    _GROUP_CHARS.setdefault(_gi, []).append(_ch)

# 称谓／群体词：两条都落在这里就说明是「不同头衔」或「一群人」，不是错字。
_ROLE_WORDS = set("""
祭司 主教 教宗 教母 教士 长老 公爵 伯爵 子爵 男爵 大公 王子 公主 王后 国王
王妃 法师 骑士 士兵 将军 军团长 团长 队长 船长 村长 牧师 萨满 巫妖 海盗 助理
大臣 长官 护卫 随从 仆人 管家 魔女 大王 大帝 修士 修女 圣女 神子 神明 使徒
先知 术士 巫师 德鲁伊 军需官 指挥官 军官 工头 报童 亲信 小弟 水手 佣兵 犯人
少年 少女 老人 老者 男人 女人 孩童 孩子 妇女 守卫 民众 信徒 顾客 贵族 狱卒
女巫 兽人 精灵 矮人 巨龙 黑龙 骨龙 亡灵 恶魔 天使 猎鹰骑士 大祭司 大主教
""".split())
_ROLE_PRE = ("大", "小", "老", "副", "总", "前", "后", "年轻", "年长", "男", "女")
_SPECIES = ("木精灵", "精灵", "兽人", "矮人", "巨龙", "黑龙", "骨龙", "亡灵", "恶魔")


def _is_role_word(n):
    """是不是称谓／群体词（大祭司／精灵守卫／众士兵）。是就不参与错字合并。"""
    if n in _ROLE_WORDS:
        return True
    if n.startswith("众"):
        return True
    for p in _ROLE_PRE:
        if n.startswith(p) and n[len(p):] in _ROLE_WORDS:
            return True
    for sp in _SPECIES:
        if n.startswith(sp) and n[len(sp):] in _ROLE_WORDS:
            return True
    # 「海军大臣」「木精灵孩童」：尾巴是称谓词，前面只是限定语（≤2 字）
    for w in _ROLE_WORDS:
        if n.endswith(w) and 0 < len(n) - len(w) <= 2:
            return True
    return False


def _same_sound(x, y):
    a, b = _SOUND_GROUP.get(x), _SOUND_GROUP.get(y)
    return a is not None and a == b


def _is_subseq(short, long_):
    """短串是不是长串的子序列（增删一字的判据，保序）。"""
    it = iter(long_)
    return all(c in it for c in short)


def variant_evidence(a, b):
    """两个名字**形态上**像不像同一个人的两种写法。返回证据说明或 ""。

    只认两种：同字换位（卡尔米／卡米尔）、同音替换（梅维斯／梅薇丝）。
    「霍金／霍根」读音不同、「雷蒙德／雷克斯」两处都不同音，一律不进候选——
    宁可漏，不可把两个人并成一个。
    """
    if not a or not b or a == b:
        return ""
    if len(a) < VARIANT_MIN or len(b) < VARIANT_MIN:
        return ""
    if a[0] != b[0]:                        # 中文名首字是姓，错在姓上的极少
        return ""
    if a in b or b in a:                    # 结构归一（西式全名）管这种
        return ""
    if _is_role_word(a) or _is_role_word(b):
        return ""
    if len(a) != len(b):
        if abs(len(a) - len(b)) != 1:
            return ""
        short, long_ = (a, b) if len(a) < len(b) else (b, a)
        return "增删一字" if _is_subseq(short, long_) else ""
    diff = [(x, y) for x, y in zip(a, b) if x != y]
    if not diff or len(diff) > 2:
        return ""
    if sorted(a) == sorted(b):
        return "同字换位"
    if all(_same_sound(x, y) for x, y in diff):
        return "同音" if len(diff) == 1 else "同音两处"
    return ""


def _cls(ch):
    """一个字 → 正则字符类（同音字全收；不在表里就只认它自己）。"""
    g = _SOUND_GROUP.get(ch)
    if g is None:
        return re.escape(ch)
    return "[" + "".join(re.escape(c) for c in _GROUP_CHARS.get(g) or [ch]) + "]"


def _variant_re(names):
    """把全部角色名编成**一条**正则：同音替换 + 相邻换位，一次扫完全文。

    为什么要这么做：原文的错写往往根本没成为角色——模型读上下文时直接按正名判了，
    所以从角色表里两两比对是找不到它的。只能在正文里按形状找。
    """
    alts = []
    for n in names:
        if len(n) < VARIANT_MIN:
            continue
        cls = [_cls(c) for c in n]
        alts.append("".join(cls))
        for i in range(len(n) - 1):
            if n[i] != n[i + 1]:
                alts.append("".join(cls[:i]) + re.escape(n[i + 1])
                            + re.escape(n[i]) + "".join(cls[i + 2:]))
    if not alts:
        return None
    return re.compile("|".join(sorted(set(alts), key=len, reverse=True)))


def _full_scan(data):
    """全文索引：拼接文本 + 每段起始偏移 + 每章文本。"""
    parts, offs, chmap = [], [], []
    pos = 0
    for ch in (data or {}).get("chapters") or []:
        t = ch.get("title") or ""
        buf = []
        for p in ch.get("paragraphs") or []:
            s = p.get("clean")
            if s is None:
                s = p.get("text") or ""
            offs.append((pos, p.get("line") or 0))
            parts.append(s)
            buf.append(s)
            pos += len(s) + 1
        chmap.append((t, "\n".join(buf)))
    return "\n".join(parts), offs, chmap


def _line_at(offs, off):
    """字符偏移 → 行号。"""
    if not offs or off < 0:
        return 0
    lo, hi = 0, len(offs) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if offs[mid][0] <= off:
            lo = mid
        else:
            hi = mid - 1
    return offs[lo][1]


def _profile(name, whole, offs, chmap):
    """这个名字在**全文**里的分量：出现次数、首现、覆盖章数。"""
    n = whole.count(name)
    first = whole.find(name)
    return {"n": n, "first": first, "chs": sum(1 for _t, s in chmap if name in s),
            "line": _line_at(offs, first)}


def _decide(a, b, prof):
    """全文裁决：(正名, 错写, 依据, 定名规则) 或 None。

    正名口径（用户 11-10 定）：**以第一次出现的写法为准**；唯一例外是第一次
    只出现一次、后文全部用另一种写法——那第一次那处本身就是笔误，正名取后文。
    """
    pa, pb = prof.get(a) or {}, prof.get(b) or {}
    if pa.get("n", 0) < 1 or pb.get("n", 0) < 1:
        return None                          # 有一边在正文里找不到，无从比
    na, nb = pa["n"], pb["n"]
    big, small = (a, b) if na >= nb else (b, a)
    if min(na, nb) / float(max(na, nb)) > VARIANT_RATIO:
        return None                          # 势均力敌 → 两个实体
    ps = prof[small]
    if ps["chs"] > max(3, prof[big]["chs"] * 0.5):
        return None                          # 少数写法铺得太开 → 不是笔误
    good, bad = (a, b) if pa["first"] <= pb["first"] else (b, a)
    rule = "first"
    if prof[good]["n"] <= 1 and prof[bad]["chs"] >= 2 and prof[bad]["n"] >= 3:
        good, bad = bad, good                # 首现是孤例笔误，正名取后文
        rule = "majority"
    ratio = min(na, nb) / float(max(na, nb))
    return good, bad, "全文 %d:%d（%.0f%%）" % (prof[good]["n"], prof[bad]["n"],
                                                ratio * 100), rule


def _co_paragraph(data, a, b, cap=2):
    """两种写法在**同一段**里出现过几次。

    注意：这**不是**反证。真值样本里「苏塞塔尼／苏赛塔尼」「莎莉斯特／莎莉
    丝特」都有同段混用（作者自己一段里两种写法都写）。留着只做诊断。
    """
    hits = 0
    for ch in (data or {}).get("chapters") or []:
        for p in ch.get("paragraphs") or []:
            s = p.get("clean")
            if s is None:
                s = p.get("text") or ""
            if a in s and b in s:
                hits += 1
                if hits >= cap:
                    return hits
    return hits


def bind_variants(result, data, table=None):
    """把「原文写错的名字」并到正名，并记下错在哪。返回统计。

    只在**角色名**里找：没有说过话的名字（霍金那种一次科普梗）根本不进候选池。
    """
    table = table or Table(None)
    st = {"names": 0, "auto": 0, "skip": 0}
    talk = {}
    for ch in ((result or {}).get("chapters") or {}).values():
        for b in (ch.get("blocks") or {}).values():
            for k in ("pred", "suggest"):
                n = b.get(k)
                if n and n not in ("未定", "系统"):
                    n = table.canon(n)
                    talk[n] = talk.get(n, 0) + 1
        for e in ch.get("cast") or []:
            n = table.canon(e.get("name") or "")
            if n and n not in ("未定", "系统"):
                talk.setdefault(n, 0)
    names = sorted(n for n in talk if len(n) >= VARIANT_MIN and not _is_role_word(n))
    whole, offs, chmap = _full_scan(data)
    # 正文里一次都不出现的名字，_decide() 本来就判不了（它要求两边 n>=1）。
    # 而这些「不出现」的名字绝大多数是兜底占位名「第N章龙套（男）10」：收口
    # （_collapse_lobby）在这之后才跑，所以每个临时名都进来撑大了 O(n²)。
    # 实测 120 章候选 1386 个、其中 1344 个是占位名，只这一处就拖到 100s 以上。
    # 提前剔掉不改变任何结论（它们原本也全部被判「无从比」）。
    absent = [n for n in names if n not in whole]
    if absent:
        names = [n for n in names if n in whole]
    st["names_absent"] = len(absent)
    st["names"] = len(names)
    if not names:
        return st
    prof = {}

    def _prof(n):
        if n not in prof:
            prof[n] = _profile(n, whole, offs, chmap)
        return prof[n]

    def _both(a, b):
        _prof(a)
        _prof(b)
        return prof

    def _record(good, bad, ev, rule, how):
        p, g = _prof(bad), _prof(good)
        info = {"form": bad, "n": p["n"], "line": p["line"], "chs": p["chs"],
                "good_n": g["n"], "good_line": g["line"], "good_chs": g["chs"],
                "rule": rule, "ev": ev}
        if table.bind(bad, good, why="%s，%s" % (ev, how), src="auto", bad=info):
            st["auto"] += 1
            return True
        st["skip"] += 1
        return False

    # ① 两个角色名互为异写（判定层把两种写法都当成了角色）
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            ev = variant_evidence(a, b)
            if not ev:
                continue
            if table.canon(a) != a or table.canon(b) != b:
                continue                     # 已被别的对并走
            dec = _decide(a, b, _both(a, b))
            if not dec:
                st["skip"] += 1
                continue
            good, bad, how, rule = dec
            _record(good, bad, ev, rule, how)

    # ② 正文里的异写根本没成为角色（模型按正名直接判了台词），只能在正文里找：
    #    与某个角色名同音或相邻换位的写法，逐个按全文裁决，能定的才并。
    rx = _variant_re(names)
    if not rx:
        return st
    found = {m.group(0) for m in rx.finditer(whole)} - set(names)
    by_first = {}
    for n in names:
        by_first.setdefault(n[0], []).append(n)
    for f in sorted(found):
        if _is_role_word(f) or f in table.aliases or table.canon(f) != f:
            continue
        for n in by_first.get(f[0]) or []:       # 首字不同的先挡掉，省掉绝大部分比对
            if table.canon(n) != n:
                continue
            ev = variant_evidence(f, n)
            if not ev:
                continue
            dec = _decide(f, n, _both(f, n))
            if not dec:
                continue
            good, bad, how, rule = dec
            if _record(good, bad, ev, rule, how):
                break
    return st


def bad_map(table):
    """{正名: [错写记录]}，给角色表 CSV 与页面用。"""
    out = {}
    for a, v in (table.aliases or {}).items():
        bd = v.get("bad")
        if not bd:
            continue
        rec = dict(bd)
        rec.setdefault("form", a)
        rec.setdefault("ev", (v.get("why") or "").split("，")[0])
        out.setdefault(v.get("to") or a, []).append(rec)
    for v in out.values():
        v.sort(key=lambda r: -(r.get("n") or 0))
    return out


# 错写成因的白话：批注要给读者看，不能只写「同音」两个字。
_EV_TEXT = {"同字换位": "只是把相邻两个字写倒了",
            "同音": "只差一个同音字",
            "同音两处": "差两个同音字",
            "增删一字": "只差一个多写或漏写的字"}


def note_text(good, rec, co=0):
    """一条批注要说清三件事：**原文是什么、为什么改、怎么改回**。

    用户口径（11-10，2026-11-26 重申）：批注是给用户自己判断用的，
    不是替他决定——所以必须写出原文写法，并告诉他改回来的入口在哪。

    co = 两种写法在同一段里并列出现过几次。真值样本里作者会在一段里前后混写
    （11-10 已确认这**不是**「两个人」的反证），所以批注要如实说，不能一口咬定
    「从不同段」——那是假话。
    """
    form = rec.get("form") or ""
    same = _EV_TEXT.get(rec.get("ev") or "") or "写法相近"
    n, ln, chs = rec.get("good_n"), rec.get("good_line"), rec.get("good_chs")
    if n and ln:
        ref = "全文 %d 处作「%s」（首见第 %d 行，覆盖 %d 章）" % (n, good, ln, chs)
    else:
        ref = "全文其余各处均作「%s」" % good
    if co:
        side = "本书还有 %d 段把两种写法混着写，作者自己也没统一；" % co
    else:
        side = "两种写法从不在同一段里并列出现；"
    if rec.get("rule") == "majority":
        why = "首次出现的那一处是孤例，后文一律作「%s」，故以后文为准" % good
    else:
        why = "按第一次出现的写法定名，统一作「%s」" % good
    return ("原文此处写作「%s」，%s；两者%s，%s%s。正文文字未改，若认为原写法没错，"
            "可在应用的「称呼对应」里断开这一条。" % (form, ref, same, side, why))


def variant_notes(data, bad=None):
    """每一处错写都会得到一条批注：[(行号, 文字)]，按行号排序。

    逐处都标，是因为读者翻到哪一处都该看见——只标首见，中间那几处就没人管了。
    """
    forms = {}
    for good, recs in (bad or {}).items():
        for r in recs:
            f = r.get("form")
            if f:
                forms[f] = (good, r)
    out = []
    if not forms:
        return out
    hits, co = {}, {}
    for ch in (data or {}).get("chapters") or []:
        for p in ch.get("paragraphs") or []:
            s = p.get("clean")
            if s is None:
                s = p.get("text") or ""
            for f, (good, _r) in forms.items():
                if f in s:
                    hits.setdefault(f, []).append(p.get("line") or 0)
                    if good in s:
                        co[f] = co.get(f, 0) + 1
    for f, lines in hits.items():
        good, r = forms[f]
        text = note_text(good, r, co.get(f, 0))
        for ln in lines:
            out.append({"line": ln, "text": text})
    out.sort(key=lambda x: x["line"])
    return out


def _chapter_parts(data):
    """{章标题: (叙述, 对白)}，两部分必须分开。

    用户口径（11-11，已多次重申）：**对白里面的内容不能指代角色**——那是角色
    说的话，不是叙述者对他的指称。所以：
      · 抽指称只用 `action_text`（只含叙述，解析层已剥掉对白／面板／OS）；
      · 自我介绍例外，它本身就在对白里，只作**合并证据**，绝不作为角色来源。
    """
    narr, speech = {}, {}
    for ch in (data or {}).get("chapters") or []:
        t = ch.get("title") or ""
        ns, ss = [], []
        for p in ch.get("paragraphs") or []:
            a = p.get("action_text")
            if a is None:                       # 兼容只有 clean 的夹具
                a = p.get("clean") or p.get("text") or ""
            if a:
                ns.append(a)
            s = p.get("speech_text") or ""
            if s:
                ss.append(s)
        narr[t] = "\n".join(ns)
        speech[t] = "\n".join(ss)
    return narr, speech


def _blocks_by_chapter(result):
    """{章标题: [block 列表（按行号排序）]}"""
    out = {}
    for title, ch in ((result or {}).get("chapters") or {}).items():
        bl = ch.get("blocks") or {}
        items = sorted(bl.items(), key=lambda kv: _num(kv[0]))
        out[title] = [b for _k, b in items]
    return out


def _num(k):
    try:
        return int(k)
    except Exception:
        return 0


def _speaker(b):
    return (b.get("pred") if b.get("pred") not in (None, "", "未定")
            else b.get("suggest")) or ""


def _alternates(blocks, a, b):
    """a 与 b 是否在同一章里**交替说话**（相邻两个说话块分属两者）。

    这是「两个指称是同一个人」的反证：同一场景里一来一回，只能是一问一答。
    """
    seq = [_speaker(x) for x in blocks
           if _speaker(x) in (a, b)]
    for i in range(1, len(seq)):
        if seq[i] != seq[i - 1]:
            return True
    return False


def _mention_lines(data, mention):
    """这个指称在**叙述**里出现在哪些章、几次。对白内容不参与。"""
    narr, _sp = _chapter_parts(data)
    hits = {}
    for t, txt in narr.items():
        n = txt.count(mention)
        if n:
            hits[t] = n
    return hits


_LEVEL_WEIGHT = {"主角": 4, "主要配角": 3, "次要配角": 2, "系统声部": 2, "龙套": 1}


def _dedup_cast(cast):
    """合并后同一章可能出现两条同名：去重，保留台词多、层级高的那条。"""
    out, idx = [], {}
    for e in cast or []:
        n = e.get("name") or ""
        if not n:
            continue
        if n not in idx:
            idx[n] = len(out)
            out.append(dict(e))
            continue
        old = out[idx[n]]
        # 台词数取大（可能一条带全书写法、一条只带本章）
        try:
            if int(str(e.get("lines") or 0)) > int(str(old.get("lines") or 0)):
                old["lines"] = e.get("lines")
        except Exception:
            pass
        if not old.get("desc") and e.get("desc"):
            old["desc"] = e["desc"]
        if _LEVEL_WEIGHT.get(e.get("level"), 0) > _LEVEL_WEIGHT.get(old.get("level"), 0):
            old["level"] = e.get("level")
            old["is_extra"] = e.get("is_extra", old.get("is_extra"))
    return out


def _desc_tracks(data):
    """{代称: {chs, n, first, last}}：全书每一个描述性指称出现在哪些章。"""
    out, n = {}, 0
    for ch in (data or {}).get("chapters") or []:
        n += 1
        for p in ch.get("paragraphs") or []:
            if p.get("kind") not in ("dialogue", "mixed", "speech_cont", "inner"):
                continue
            for m in speech_mentions(p.get("action_text") or ""):
                r = out.setdefault(m, {"chs": set(), "n": 0})
                r["chs"].add(n)
                r["n"] += 1
    for r in out.values():
        r["first"], r["last"] = min(r["chs"]), max(r["chs"])
    return out


def _ident_set():
    """身份/种族/职务词闭集，从判定层单一真源取，不在这里另抄一份。"""
    try:
        import role_rules as RR
        return set(getattr(RR, "_IDENT", ()) or ())
    except Exception:
        return set()


IDENT_UNIQUE_RATIO = 0.8     # 主指代占比达到这个线，才认为该词只指一个人
IDENT_UNIQUE_MIN = 3         # 已判处数少于 3，样本不够，不下结论
IDENT_UNIQUE_SECOND = 0.1    # 第二主指代占到 10% 且 >=3 处：这个词归多家，不绑


def ident_unique(table=None):
    """身份词的「唯一指代」：一词全书只指一个人时，它就是那个人的别名。

    用户口径（12-02）：显示名**优先角色名字**；没有真名，才用**不重复**的别称
    或身份名。所以判的不是「哪个最多」，而是「是否足够单一」——用占比而不是
    绝对唯一：台账里「国王」有 1 处误判成「副官」，不该因此丢掉 33/34 的绝对
    优势；而「伯爵」41/53（77%）分属卡文迪许、洛朗、奥斯丁三家，低于阈值，
    仍只能按处判（整词绑给一家，其余两家的台词会成片判错）。

    返回 {身份词: 主指代}；主指代本身是身份词的（「魔女」指「大魔女」）不算，
    那只是把类名换成了另一个类名。
    """
    ident = _ident_set()
    out = {}
    for w, items in (table or {}).items():
        who = {}
        for r in (items or {}).values():
            n = (r or {}).get("who") or ""
            if n and n != "未定":
                who[n] = who.get(n, 0) + 1
        done = sum(who.values())
        if done < IDENT_UNIQUE_MIN:
            continue
        n = max(who, key=lambda k: who[k])
        if who[n] / float(done) < IDENT_UNIQUE_RATIO:
            continue
        # 占比够了还不行：得有**第二个真占有人**才算「不是一个人的专属称呼」。
        # 「伯爵」47/54 是 87%，过得了 80% 的线，可奥斯丁伯爵还有 6 处——把整个
        # 「伯爵」绑给卡文迪许伯爵，那 6 句就搬错人了。误判一两处（国王 35/36
        # 里有一处判成副官）不该毁掉整词，所以门槛给到「>=3 处且 >=10%」。
        second = sorted(who.values(), reverse=True)[1] if len(who) > 1 else 0
        if second >= max(3, IDENT_UNIQUE_SECOND * done):
            continue
        if n in ident or n == w:
            continue
        out[w] = n
    return out


def ident_bind(table=None, why="身份词唯一指代"):
    """把「唯一指代」的身份词绑成那个人的别名。

    只对占比达线的词生效，所以「魔女」「伯爵」「公爵」不会进表——它们仍然只能
    走位置台账。绑上以后 `Table.canon` 会在改名/统计时统一成真名，角色表里就
    不会出现一条 143 句的「魔女」。
    """
    table = table or Table(None)
    out = []
    for w, n in sorted(ident_unique(table.generic).items()):
        if table.bind(w, n, why=why, src="auto_ident"):
            out.append((w, n))
    return out


def _para_text(p):
    a = (p or {}).get("action_text")
    if a is None:
        a = (p or {}).get("clean") or (p or {}).get("text") or ""
    return a or ""


def _clip(s):
    return re.sub(r"\s+", " ", (s or "").strip())[:120]


def _hit(chapter, paras, i):
    """一处原文出处：所在章、行号、本段、前后各两段和台词。"""
    p = paras[i] or {}
    return {
        "chapter": chapter,
        "line": p.get("line") or (i + 1),
        "text": _clip(_para_text(p)),
        "speech": _clip(p.get("speech_text") or ""),
        "before": [x for x in (_clip(_para_text(paras[j]))
                                for j in range(max(0, i - 2), i)) if x],
        "after": [x for x in (_clip(_para_text(paras[j]))
                               for j in range(i + 1, min(len(paras), i + 3))) if x],
    }


def _mention_hits(data, name, limit=2, strict=True):
    """名字作为说话人被提到/出现的原文出处。strict 只认说话位置的指称。"""
    out = []
    for ch in (data or {}).get("chapters") or []:
        title = ch.get("title") or ""
        paras = ch.get("paragraphs") or []
        for i, p in enumerate(paras):
            if p.get("kind") not in ("dialogue", "mixed", "speech_cont", "inner"):
                continue
            a = _para_text(p)
            ok = (name in speech_mentions(a)) if strict else (name in a)
            if not ok:
                continue
            out.append(_hit(title, paras, i))
            if len(out) >= limit:
                return out
    return out


def _pred_hits(data, result, name, limit=2):
    """名字在判定结果里开口说话的原文出处（按行号对齐原文段落）。"""
    by_line = {}
    for title, ch in ((result or {}).get("chapters") or {}).items():
        for k, b in (ch.get("blocks") or {}).items():
            try:
                by_line[int(k)] = (title, b)
            except Exception:
                pass
    out = []
    for ch in (data or {}).get("chapters") or []:
        title = ch.get("title") or ""
        paras = ch.get("paragraphs") or []
        for i, p in enumerate(paras):
            ent = by_line.get(p.get("line"))
            if not ent or ent[1].get("pred") != name:
                continue
            h = _hit(title, paras, i)
            h["chapter"] = ent[0] or title
            out.append(h)
            if len(out) >= limit:
                return out
    return out


def _target_ev(data, result, name):
    h = [x for x in _pred_hits(data, result, name, 4) if x.get("text")][:2]
    if h:
        return h
    return [x for x in _mention_hits(data, name, 4, strict=False) if x.get("text")][:2]


_GENERIC_PERSON = set("""
老太太 老大爷 老者 老人 年轻人 中年人 少年 少女 男人 女人 男子 女子 身影 路人
""".split())


_PREFIX_VERB = re.compile(
    r"有着|有一位|一位|一名|是|看着|说|道|这位|那位|这个|那个|"
    r"名叫|叫做|以及|和|与|在|把|被|给|让|从|对|向|为")


def _full_ident(a, start, w):
    """身份词前若有名词性定语，纳入形成完整称呼（通用规则，不写死词）。

    「晨曦教会的教宗」比裸「教宗」具体：候选按它抽，用户合并后它就是
    真名的别名，符合人工「身份作别名、人名作主名」的做法。
      · 先并入紧邻的身份修饰词（大/首席/总/大主教…）；
      · 再往前取以「的」结尾、且不含动词的短定语。
    挡不住动词时退回裸词，宁可粗也不把句子成分当称呼。
    """
    seg = a[max(0, start - 20):start].rstrip()
    for mod in ("大主教", "大祭司", "大魔女", "大公", "首席", "大", "总"):
        if seg.endswith(mod) and not w.startswith(mod):
            w = mod + w
            seg = seg[:-len(mod)].rstrip()
            break
    if seg.endswith("的"):
        k = len(seg) - 1
        j = k - 1
        while j >= 0 and seg[j] not in "，。；：、！？,.!?;" and not seg[j].isspace():
            j -= 1
        pre = seg[j + 1:k]
        if (1 <= len(pre) <= 10) and not _PREFIX_VERB.search(pre):
            w = pre + "的" + w
    return w


def _bare_ident(name):
    """从可能带前缀的称呼里取回裸身份词，供泛称剔除聚合用。"""
    # 群体声部（众士兵/众贵族）是独立声部，不是「士兵」这个泛称的别名：
    # 它有自己的台词、自己的声部位，混进泛称聚合会被整组剔除。
    if (name or "").startswith("众"):
        return name
    ident = _ident_set()
    best = ""
    for w in ident:
        if w in (name or "") and len(w) > len(best):
            best = w
    return best or name


def _co_name_candidates(data, result, table, known, speakers, limit=3):
    """同位连写：叙述里「教宗柯尔卡迪二世」这类称呼紧接真名。

    短的那一个必须**真的说过话**或者是身份词；长的那一个必须在名册里。
    两边都是书里真实出现过的称呼才出候选，仍然只提示不自动合并——
    「银龙」可能对应好几条龙，得由用户看上下文决定。
    """
    ident = _ident_set()
    short = [w for w in sorted(known, key=len, reverse=True)
             if w and 2 <= len(w) <= 6 and (w in speakers or w in ident)]
    names = [n for n in sorted(known, key=len, reverse=True)
             if n and len(n) >= 2 and n not in ("未定", "系统")]
    if not short or not names:
        return {}
    rx = re.compile(r"(?P<w>" + "|".join(re.escape(w) for w in short)
                    + r")(?P<n>" + "|".join(re.escape(n) for n in names) + r")")
    out, seen = {}, set()
    for ch in (data or {}).get("chapters") or []:
        title = ch.get("title") or ""
        paras = ch.get("paragraphs") or []
        for i, p in enumerate(paras):
            a = _para_text(p)
            for m in rx.finditer(a):
                w, n = m.group("w"), m.group("n")
                if w == n or len(n) <= len(w) or table.canon(n) != n:
                    continue
                full = _full_ident(a, m.start("w"), w)
                if n in _GENERIC_PERSON and n not in speakers:
                    continue                  # 「精灵老太太」是描写，不是名字
                if n not in speakers and not re.search(
                        re.escape(n) + r".{0,14}(?:道|喊道|问道|说道|轻声|微笑).{0,3}：", a):
                    continue                  # 长名得真的说过话，挡「XX公爵领」
                if (full, n) in seen or full in table.aliases or full in table.rejected:
                    continue
                seen.add((full, n))
                seg = re.sub(r"\s+", "", a[max(0, m.start() - 10):m.end() + 14])[:60]
                h = _hit(title, paras, i)
                row = {
                    "to": n, "basis": "同位连写", "gap": 0,
                    "first": 0, "last": 0, "lines": 0, "score": 0.9,
                    "why": "原文写着「%s」——「%s」和「%s」指同一个人；"
                           "不自动合并，你看证据再定" % (seg, full, n),
                    "ev": {"from": [h], "to": _target_ev(data, result, n)},
                    "alias": full,
                }
                cur = out.setdefault(full, [])
                if len(cur) < limit:
                    cur.append(row)
    return out


def _pure_generic_aliases(cands, result, table):
    """纯泛称：身份词 + 候选指向 >=2 个不同真名 + 自身没有任何独立台词。

    「法师」在原文里是「王国首席法师艾维斯」「大法师伊尔文」的身份前缀，
    候选指向三个人，自己一次台词都没有——它不是角色。反过来「教宗」若真有
    独立台词（pred 命中），说明本书把它当独立声部用，必须保留。
    有人工指定（aliases）或人工断开（rejected）的一律不碰。
    """
    ident = _ident_set()
    groups = {}
    for name, rows in (cands or {}).items():
        bare = _bare_ident(name)
        groups.setdefault(bare, set()).update(r.get("to") for r in rows or [])
        if name in table.aliases or name in table.rejected:
            groups.pop(bare, None)          # 人工认过或断开的，整组不动
    out = {bare for bare, tos in groups.items()
           if bare in ident and len(tos) >= 2}
    if not out:
        return out
    spoken = set()
    for ch in (result or {}).get("chapters", {}).values():
        for b in (ch.get("blocks") or {}).values():
            p = b.get("pred")
            if p and p not in ("未定", "系统"):
                spoken.add(p)
    return {n for n in out if n not in spoken}


def temporal_candidates(data, result, table=None, min_n=2, gap=12):
    """代称 → 真名的**时序候选**：某称呼先出现、消失在先，某人随后开口。

    典型情形（用户 11-26 举的）：第 1–50 章只有「黑衣人」在说话，第 51 章
    他自报姓名「我叫张三」，此后全用「张三」。判据：
      · 代称至少说过 2 次（只说一次的「那个人」是临时指代，不是角色）；
      · 真名首次开口章 ≥ 代称最后一次出现章（接替，而不是同时在场）；
      · 两者**从不在同一章同时出现**（同章并存 = 两个人，永不合并）；
      · 间隔不超过 gap 章。
    **只出候选，不自动合并**——代称认人靠上下文，猜错的代价是整段台词归错人。
    """
    tracks = _desc_tracks(data)
    order = {t: i + 1 for i, t in enumerate((result or {}).get("chapters") or {})}
    named = {}
    for title, ch in ((result or {}).get("chapters") or {}).items():
        i = order.get(title, 0)
        for b in (ch.get("blocks") or {}).values():
            who = b.get("pred")
            if not who or who in ("未定", "系统"):
                continue
            r = named.setdefault(who, {"chs": set(), "lines": 0})
            if i:
                r["chs"].add(i)
            r["lines"] += 1
    out = {}
    for alias, tr in tracks.items():
        if tr["n"] < min_n:
            continue
        if table is not None and (alias in table.aliases or alias in table.rejected):
            continue
        best = []
        for nm, r in named.items():
            if nm == alias or not r["chs"]:
                continue
            if tr["chs"] & r["chs"]:
                continue                       # 同章并存：两个人
            first = min(r["chs"])
            if first < tr["last"]:
                continue                       # 名字在代称还在用时已开口：不是接替
            d = first - tr["last"]
            if d > gap:
                continue
            best.append({
                "to": nm, "gap": d, "first": first, "lines": r["lines"],
                "score": round(1.0 / (1 + d), 3),
                "basis": "时序接替",
                "why": "「%s」用到第 %d 章；「%s」从第 %d 章开始说话（%d 句），"
                       "中间隔 %d 章，且从未同章出现" % (alias, tr["last"], nm, first,
                                                        r["lines"], d),
                "ev": {"from": _mention_hits(data, alias, 2),
                       "to": _target_ev(data, result, nm)},
            })
        if best:
            best.sort(key=lambda x: (-x["score"], -x["lines"]))
            out[alias] = best[:3]
    # 同位连写补上「同一章并存、时序判据看不到」的那一类。两边都要是书里
    # 真实出现过的称呼，证据直接给原文句子和上下文，用户看完自己定。
    known = set(named)
    for ch in ((result or {}).get("chapters") or {}).values():
        for e in ch.get("cast") or []:
            n = e.get("name")
            if n and n not in ("未定", "系统"):
                known.add(n)
    for a, rows in _co_name_candidates(data, result, table or Table(None),
                                       known, set(named)).items():
        cur = out.setdefault(a, [])
        have = {r["to"] for r in cur}
        for row in rows:
            if row["to"] not in have and len(cur) < 3:
                cur.append(row)
                have.add(row["to"])
    return out


_KIN_IN_NAME = ("妈妈", "爸爸", "母亲", "父亲", "奶奶", "爷爷", "外婆", "外公",
                "姥姥", "姥爷", "阿姨", "叔叔", "舅舅", "姑姑", "伯伯", "婶婶",
                "大娘", "大爷", "哥哥", "姐姐", "弟弟", "妹妹", "儿子", "女儿",
                "老婆", "老公", "丈夫", "妻子", "嫂子", "姐夫", "妹夫")


def pending_roster(data, result, table=None, min_n=2):
    """待定角色表：前文出现过、还判断不了是谁的人。

    用户口径（11-26）：超长篇里很多角色前几十章只有代称（「黑衣人」「帅哥」）
    或身份称呼（「马超妈妈」），真名要到很后面才出现；人工做画本也是先把它
    列进表里，等后文出现相同特征或明显指代再合。所以这张表本身是产物——
    每条带首末章、说话次数和当前状态，不是中间日志。

    三类进表：
      · 描述性指称（只在说话位置抽，≥ `min_n` 次）——「穿红衣的男人」
      · 身份称呼——名字含亲属词，如「马超妈妈」「黄瑜奶奶」
      · 被更长名字包含的短名——「飞云」⊂「熊猫飞云」，且两者从未同章出现

    已进 `aliases`（合完了）和 `rejected`（用户说不是一个人）的不进表。
    """
    table = table or Table(None)
    out = {}
    order = {t: i + 1 for i, t in enumerate((result or {}).get("chapters") or {})}
    lines, chs = {}, {}
    for title, ch in ((result or {}).get("chapters") or {}).items():
        i = order.get(title, 0)
        for b in (ch.get("blocks") or {}).values():
            who = b.get("pred")
            if not who or who in ("未定", "系统"):
                continue
            lines[who] = lines.get(who, 0) + 1
            if i:
                chs.setdefault(who, set()).add(i)

    def blocked(k):
        return k in table.aliases or k in table.rejected

    for k, tr in _desc_tracks(data).items():
        if tr["n"] < min_n or blocked(k):
            continue
        out[k] = {"first": tr["first"], "last": tr["last"],
                  "speech": lines.get(k, 0),
                  "ev": "只有代称，全书没有出现真名", "status": "待定",
                  "samples": _mention_hits(data, k, 1)}

    names = sorted(chs, key=lambda x: (-lines.get(x, 0), x))
    for n in names:
        if blocked(n) or n in out:
            continue
        if any(w in n for w in _KIN_IN_NAME):
            out[n] = {"first": min(chs[n]), "last": max(chs[n]),
                      "speech": lines.get(n, 0),
                      "ev": "身份称呼，不是真名", "status": "待定",
                      "samples": _mention_hits(data, n, 1, strict=False)}

    # 短名 ⊂ 长名：全都指同一个人的可能性大，但要看有没有并存反证。
    for n in names:
        if blocked(n) or n in out:
            continue
        for m in names:
            if n == m or len(n) >= len(m) or n not in m:
                continue
            if len(m) - len(n) > 3:
                continue
            if lines.get(n, 0) < lines.get(m, 0):
                continue                     # 简称应该比全称更常用
            if chs[n] & chs.get(m, set()):
                continue                     # 同章并存：两个人
            out[n] = {"first": min(chs[n]), "last": max(chs[n]),
                      "speech": lines.get(n, 0), "may": m,
                      "ev": "可能是「%s」的简称，两者从未同章出现" % m,
                      "status": "待定",
                      "samples": _mention_hits(data, n, 1, strict=False)}
            break
    return out


_FM_STOP = set("""
大人 一个 这个 那个 自己 什么 没有 就是 已经 可是 但是 因为 所以 如果 虽然
现在 他们 我们 你们 这样 那样 起来 出来 过来 上去 下来 时候 之后 之前 只是
正在 不得 不知 不过 一样 有些 这些 那些 似乎 仿佛 然后 说着 看着 听着
""".split())

# 2-gram 是切在字上的，会切出跨词边界的假词。含虚词/代词的 gram 一律不算
# 「共同特征」——「首领的奴隶」与「骨架可以」共享的「首的」「的奴」「架可」
# 既低频又无意义，却足以把「教团干部」误合到「安德鲁」（12-03 实测）。
_SUBST_STOP = set("的了是在和与就都也又很我你他她它们这那可没不有过到去来"
                  "上中下个些地得着把被给对向从因所如若并而且但很更最太")


def _role_ctx(data, name, limit=3, result=None, back=3):
    """某角色出现处的原文上下文（含对白与紧邻叙述），供特征比对。

    关键：往前多取 2 段。角色的**外貌/场景描写通常在说话行之前那一句**
    （第15章「一位穿着园艺工人服…往德亚别墅方向窥测的年轻男子」在
    L1352，而「艾伦」第一次出现是 L1353 的说话行）。只取紧邻 1 段就漏掉
    了唯一的辨识特征——实测「花园监视者」和「艾伦」只剩 1 个共同词。

    名字**在原文里搜不到**时退回「按判定块定位」：占位角色名（模型给
    「花园监视者」这类场景绰号）原文从头到尾没有这个词，只靠字符串匹配
    会拿到空上下文，于是连候选都生成不出来。给了 result 就用它的 pred/
    suggest 找到对应行号，再取那一行的上下文。
    """
    out = []
    for ch in (data or {}).get("chapters") or []:
        paras = ch.get("paragraphs") or []
        for i, p in enumerate(paras):
            hit = (name in (p.get("speakers") or [])) or (name in (p.get("text") or ""))
            if not hit:
                continue
            out.append(_ctx_at(paras, i, back))
            if len(out) >= limit:
                return out
    if out or result is None:
        return out
    # 原文搜不到：按判定块反查行号
    for ch in (data or {}).get("chapters") or []:
        paras = ch.get("paragraphs") or []
        at = {p.get("line"): i for i, p in enumerate(paras)}
        for bid, b in ((result.get("chapters") or {}).get(ch.get("title"), {})
                       .get("blocks") or {}).items():
            n = str((b or {}).get("pred") or "")
            if not n or n != name:
                n = str((b or {}).get("suggest") or "")
            if n != name:
                continue
            i = at.get(int(bid)) if str(bid).isdigit() else None
            if i is None:
                continue
            out.append(_ctx_at(paras, i, back))
            if len(out) >= limit:
                return out
    return out


def _ctx_at(paras, i, back=3):
    """第 i 段连同前 back 段、后 1 段的文字。"""
    seg = []
    for j in range(max(0, i - back), min(len(paras), i + 2)):
        t = (paras[j].get("text") or "").strip()
        if t:
            seg.append(_clip(t))
    return "\n".join(seg)



def _bigrams(texts):
    s = set()
    for t in texts:
        t = re.sub(r"[^\u4e00-\u9fa5]", "", t or "")
        for i in range(len(t) - 1):
            g = t[i:i + 2]
            if g not in _FM_STOP:
                s.add(g)
    return s


def _corpus_text(data):
    """全书正文一条字符串，用来查某个共同词是不是稀有词（出现次数少）。"""
    return "".join((p.get("text") or "")
                   for ch in (data or {}).get("chapters") or []
                   for p in ch.get("paragraphs") or [])


def _rare_shared(shared, corpus, cap=80, need=2):
    """共同 2-gram 里，只留「全书出现次数 ≤ cap」的稀有词。

    为什么必须过滤：「一位」「一对」「三十」这种高频功能词会让两个毫不
    相干的角色也"重叠 6 个词"——实测把「众女巫」误合到「汉妮」。真正的
    特征（花园、别墅、窥测、园艺）是低频的。过滤完还要非空才算候选。

    还要挡**跨词边界**的假词：只做 2-gram 不看分词，「首领的奴隶」和
    「骨架可以」会共享「首的」「架可」「的奴」——低频但毫无意义，实测靠
    这些把「教团干部」误合到「安德鲁」。含虚词的 gram 一律不算特征。
    """
    keep = []
    for g in shared:
        if g[0] in _SUBST_STOP or g[1] in _SUBST_STOP:
            continue
        try:
            n = corpus.count(g)
        except Exception:
            n = 999
        if n <= cap:
            keep.append((g, n))
    return keep


_SEX_F_WORD = re.compile(r"(?:女人|女子|少女|姑娘|妇人|女士|公主|女王|女仆|女巫|女郎|老妇|婆婆|小姐|夫人|女孩|姐姐|妹妹|母亲|奶奶)")
_SEX_M_WORD = re.compile(r"(?:男人|男子|少年|老者|老人|老头|大汉|汉子|壮汉|青年|男孩|男仆|王子|公子|少爷|兄长|弟弟|父亲|爷爷|男士)")
_SEX_F_CTX = ("她", "公主", "女士", "少女", "夫人", "小姐", "女王", "女仆", "女子", "女人", "姑娘")
_SEX_M_CTX = ("男子", "男人", "少年", "少爷", "大汉", "汉子", "先生", "王子", "大爷", "老头")


def _sex_word(name):
    """称呼里写明的性别：「手持巨剑的男人」→m，「身穿军服的女子」→f。"""
    n = name or ""
    if _SEX_F_WORD.search(n):
        return "f"
    if _SEX_M_WORD.search(n):
        return "m"
    return ""


def _ctx_sex(texts):
    """从上下文看这个人的性别。压倒性才下结论，含混就返回空（不拦）。"""
    t = "".join(texts or [])
    f = sum(t.count(w) for w in _SEX_F_CTX)
    m = sum(t.count(w) for w in _SEX_M_CTX)
    if f >= 2 and f > m * 1.5:
        return "f"
    if m >= 2 and m > f * 1.5:
        return "m"
    return ""


def _parse_pick(raw, names=None):
    """从模型回话里取候选编号。返回 0 表示「都不是」或没读懂。

    4B 实测常不按格式给数字，而是回 {"pick":"B2"}，甚至直接回候选人名
    （{"pick":"艾伦"}）。三种都认，认不出就当 0——宁可漏合，不能错合。
    """
    txt = raw or ""
    m = re.search(r'"pick"\s*:\s*"?([A-Za-z]?\d+)"?', txt)
    if m:
        v = m.group(1)
        return int(v[1:]) if v[:1].upper() == "B" else int(v)
    m = re.search(r'"pick"\s*:\s*"([^"]{1,20})"', txt)
    if m and names:
        val = m.group(1).strip()
        if val in names:
            return names.index(val) + 1
        for k, nm in enumerate(names, 1):
            if nm and (nm in val or val in nm):
                return k
    return 0


def feature_merge(data, result, table=None, backend=None, max_alias=40,
                  max_cand=4, gap=80, log=None):
    """跨章同特征合并：前面只有描述性称呼、后面才出现真名的人。

    与 temporal_candidates 的区别：那个只看时序接替（谁先消失、谁后开口），
    不看内容；这个看**特征是否对得上**——「别墅对面花园里盯着德亚的人」和
    「往德亚别墅方向窥测的园艺工人」是同一处场景特征。

    只有模型确认「同一个人」才 bind（角色级合并）；bind 之后 resolve 的
    「应用对应表」会自动把 cast 里的名字与所有 pred 一起改掉，不逐句碰。
    规则只负责缩小候选（时序 + 稀有 2-gram 重叠），不单独下结论。
    """
    table = table or Table(None)
    if backend is None:
        return {"merged": 0, "pairs": 0, "skipped": "没有模型"}
    order = {t: i + 1 for i, t in enumerate((result or {}).get("chapters") or {})}
    # 每个角色：出现章节、台词数
    stats = {}
    for title, ch in ((result or {}).get("chapters") or {}).items():
        i = order.get(title, 0)
        for e in ch.get("cast") or []:
            n = e.get("name")
            if n:
                r = stats.setdefault(n, {"chs": set(), "lines": 0})
                if i:
                    r["chs"].add(i)
        for b in (ch.get("blocks") or {}).values():
            n = str((b or {}).get("pred") or "").strip()
            if n and n not in ("未定", "系统"):
                r = stats.setdefault(n, {"chs": set(), "lines": 0})
                if i:
                    r["chs"].add(i)
                # 台词数只数**系统自己判出来的块**。source='人工' 是用户改过的
                # 旧结论，拿它凑台词量会把「小男孩」这种只有人工标注的代称
                # 抬成「台词 >5 的正常配角」，从此进不了候选（用户 12-10）。
                if str((b or {}).get("source") or "") != "人工":
                    r["lines"] += 1
    if not stats:
        return {"merged": 0, "pairs": 0}
    # 真名候选：出现过、且不是「纯描述」的称呼
    named = {n: r for n, r in stats.items()
             if r["chs"] and n not in ("未定", "系统")
             and not mentions(n) and not speech_mentions(n)}
    gram_cache = {}
    corpus = _corpus_text(data)
    ident = _ident_set()
    # 全书自称过的人（「我叫X」）：这些人已经有真名，不是「待认的代称」
    introed = set()
    try:
        for _t, _sp in (_chapter_parts(data)[1] or {}).items():
            for _n, _seg in self_intro(_sp):
                if _plausible(_n):
                    introed.add(_n)
    except Exception:
        introed = set()
    aliases = []
    for a, r in stats.items():
        if not r["chs"] or a in ("未定", "系统"):
            continue
        if a in table.aliases or a in table.rejected:
            continue
        if a in named and r["lines"] > 5:
            continue                      # 台词多的是正常配角，不是待认的代称
        last = max(r["chs"])
        first = min(r["chs"])
        # 群体声部（众X）是一群人齐声说话，不是某个人的代称，不参与合并。
        if a.startswith("众"):
            continue
        # 类名不下结论：两个字的裸名词（狱卒/士卒/老者/骷髅/修女/犯人/信徒/
        # 下属）在书里是「一群人」或「不特定的某个人」，不是某个个体的代称。
        # 身份词闭集（_IDENT）只收了 91 个常见词，挡不住这一批；实测把它们
        # 整词并给真名，全是错的（12-03，Hy4 12 对里错 5 对）。真正的个体
        # 代称要么是描述性指称（穿红衣的男人），要么是场景绰号（花园监视者），
        # 都 ≥3 字。宁可漏合：2 字绰号另有自称/简称档在管。
        if len(a) < 3:
            continue
        # 自己就是真名的不算「只有代称」：书里写过「我叫加西亚」的人，后面
        # 再和别人共享几个词，那是两个人，不是代称露出真名。
        if a in introed:
            continue
        # 家族姓也不是个体：「我们加西亚家」「加西亚家族」——它后面接「家」
        # 就是姓氏，不是某一个人的代称。
        if corpus.count(a + "家") >= 1:
            continue
        # 候选：首现章 > 本称呼末现章（接替），间隔不超过 gap，从不同章
        cands = []
        ga = None
        ctx_a_texts = None
        for b, rb in named.items():
            if b == a or not rb["chs"]:
                continue
            if rb["chs"] & r["chs"]:
                continue                  # 同章并存 = 两个人
            if b.startswith("众"):
                continue                  # 真名候选也不该是群体声部
            if table.canon(b) != b:
                continue                  # 它自己就是别人的别名，别接成链
            if _bare_ident(b) != b:
                continue                  # 「圣骑士肯恩」是身份+名，不是干净的真名
            fb = min(rb["chs"])
            if fb <= last or fb - last > gap:
                continue
            if ga is None:
                ctx_a_texts = _role_ctx(data, a, 4, result)
                ga = _bigrams(ctx_a_texts)
            # A 的上下文里如果直接写着 B 的名字，说明是同一场景里被区分开的
            # 两个实体（「您忠实的仆人汉妮」），不是「这个人后来自报姓名」。
            if any(b in t for t in (ctx_a_texts or [])):
                continue
            ctx_b = gram_cache.get(b)
            if ctx_b is None:
                ctx_b = gram_cache[b] = _role_ctx(data, b, 4, result, back=6)
            # 性别对冲：**只降分、不否决**（用户 12-10）。作者会写「少女…
            # 我是男的啊」，往后又变回女的（伪装／双生／笔误）；把它当否决票
            # 会把整条真线索掐死（银发少女／小男孩／高等精灵就是这么断的）。
            # 反问：从前这里 `continue`，实测「手持巨剑的男人」曾并给
            # 「伊莎玛拉.银心」——那是**共享词本身太泛**（血腥/长剑全是同场景
            # 词），靠降分排序 + 让模型看原文来挡，不靠一刀切。
            sa = _sex_word(a)
            sex_clash = False
            if sa:
                sb = _ctx_sex(ctx_b)
                if sb and sb != sa:
                    sex_clash = True
            gb = _bigrams(ctx_b)
            rare = _rare_shared(ga & gb, corpus)
            if len(rare) < 2:
                continue                  # 没有两个以上的稀有共同词，不用问模型
            score = len(rare) - (2 if sex_clash else 0)
            cands.append({"to": b, "gap": fb - last,
                          "shared": [g for g, _n in rare[:6]],
                          "score": max(1, score), "sex": sex_clash})
        if cands:
            # 性别不一致的排在同分候选之后，但不剔除
            cands.sort(key=lambda x: (-x["score"], 1 if x.get("sex") else 0,
                                      x["gap"]))
            aliases.append({"alias": a, "first": first, "last": last,
                            "cands": cands[:max_cand]})
    # 先剔掉问过的，再截断。反过来的话名额会被旧记录占满——实测全书 57 条
    # 候选、其中 11 条已问过，按 12 条截断后整轮只问了 1 个，排在后面的
    # 「花园监视者」（第5章盯梢的人）根本没被问到，跨章伏笔就接不上。
    aliases = [x for x in aliases if x["alias"] not in table.feat_checked]
    aliases.sort(key=lambda x: (-max(c["score"] for c in x["cands"]),
                                x["last"] - x["first"]))
    merged, pairs = 0, 0
    checked = 0
    for item in aliases[:max_alias]:
        a = item["alias"]
        ctx_a = _role_ctx(data, a, 3, result)
        body = ["【A】只有称呼、没有真名的人物：%s" % a]
        body += ["　" + x.replace("\n", " ") for x in ctx_a]
        body.append("")
        body.append("这本书后面出现的人物：")
        for k, c in enumerate(item["cands"], 1):
            body.append("【B%d】%s（第 %d 章开始出现）" % (k, c["to"], c["gap"] and
                                                      item["last"] + c["gap"]))
            for x in _role_ctx(data, c["to"], 2, result, back=6):
                body.append("　" + x.replace("\n", " "))
        body.append("")
        body.append("请判断【A】与哪个【B】是同一个人。只输出一个 JSON 对象："
                    '{"pick": 编号}；都不是就输出 {"pick": 0}。')
        user = "\n".join(body)
        try:
            meter.begin("角色合并")
            raw = backend.complete(
                "你是小说角色比对器。只判断两段描写是否指同一个人，不猜。只输出 JSON。",
                user)
        except Exception as e:
            if log:
                log("特征合并：「%s」比对失败（%s）" % (a, str(e)[:40]))
            continue
        pairs += 1
        pick = _parse_pick(raw, [c["to"] for c in item["cands"]])
        if 1 <= pick <= len(item["cands"]):
            tgt = item["cands"][pick - 1]["to"]
            if table.bind(a, tgt, why="特征匹配：%s" % "、".join(
                    item["cands"][pick - 1]["shared"]), src="auto_feat"):
                merged += 1
                if log:
                    log("特征合并：「%s」→「%s」（共同特征 %s）"
                        % (a, tgt, "、".join(item["cands"][pick - 1]["shared"])))
        elif pick == 0:
            table.feat_checked.append(a)
            checked += 1
    if checked and table.path:
        table.save()
    return {"merged": merged, "pairs": pairs, "aliases": len(aliases),
            "checked": checked}


def resolve(result, data, table=None, save=False, structural=True,
            variants=True, backend=None, feat_log=None):
    """把多种叫法并回一个人。返回统计。

    顺序：结构归一（写法）→ 错字归一（同字换位/同音）→ 自称合并
          → 跨章特征合并（给了 backend 才做）→ 统一应用。
    只做能确定的几档，剩下记进 unresolved 供页面提示，不猜。
    """
    table = table or Table(None)
    stats = {"bound": 0, "kept": 0, "blocked": 0, "user": 0}
    if structural:
        stats["structural"] = len(bind_structural(result, table, data=data))
    if variants:
        vst = bind_variants(result, data, table)
        stats["variant"] = vst["auto"]
        stats["variant_skip"] = vst["skip"]
    narr, speech = _chapter_parts(data)
    blocks = _blocks_by_chapter(result)

    # 全书收集：待定指称（只来自叙述）、各章自称（来自对白，仅作证据）
    pending = {}
    intros = {}
    for title in narr:
        for name, seg in self_intro(speech.get(title) or ""):
            intros.setdefault(title, []).append((name, seg))
        for d in speech_mentions(narr.get(title) or ""):
            # 已能直接映射到某个已知名字的，不算待定
            if table.canon(d) != d:
                continue
            pending.setdefault(d, {}).setdefault(title, 0)
            pending[d][title] += 1

    # 已知人名（判定结果里出现过的、且不是描述性指称）
    known = set()
    for ch in ((result or {}).get("chapters") or {}).values():
        for e in ch.get("cast") or []:
            n = table.canon(e.get("name") or "")
            if n and not speech_mentions(n) and not mentions(n):
                known.add(n)

    # 原文同位声明：「长发女，也就是红姐」「老侯，也就是侯耀林」。
    # 这是唯一不需要推断的合并依据，直接落表（用户可在页面上断开）。
    # 新称呼必须**真的是一个说过话的人**（在 known 里），否则「巨人丧尸，
    # 也就是爆裂者」「元素巫师，也就是法师」这类定义句会被当成命名。
    appos = {}
    for title in narr:
        for a, b, seg in apposition(narr.get(title) or ""):
            if b not in known or a == b:
                continue
            if a in table.rejected or a in table.aliases or b in table.aliases:
                continue
            appos.setdefault(a, (b, title, seg))
    for a, (b, title, seg) in appos.items():
        if not alias_shape_ok(a):
            # apposition 已经过了一遍闸门，这里防的是别处把 appos 撑脏，
            # 也留下计数：突然变多说明上游正则出了新形态，值得回头看。
            stats["appos_rejected"] = stats.get("appos_rejected", 0) + 1
            continue
        if table.bind(a, b, why="原文声明：%s" % re.sub(r"\s+", "", seg)[:26],
                      chapter=title, src="rule"):
            stats["appos"] = stats.get("appos", 0) + 1

    for d in sorted(pending, key=lambda x: -sum(pending[x].values())):
        # 用户已经指定过的（合并或明确断开），照办
        if d in table.aliases or d in table.rejected:
            stats["user"] += 1
            continue
        target = None
        why = ""
        # ① 同章自称：本章只有这一个待定指称
        for title in pending[d]:
            names = [n for n, _s in intros.get(title) or [] if _plausible(n)]
            if not names:
                continue
            others = [x for x in pending if x != d and title in pending[x]]
            if others:
                continue
            if _alternates(blocks.get(title) or [], d, names[0]):
                stats["blocked"] += 1
                continue
            target, why = names[0], "同章自称"
            break
        # ② 全书唯一：全书就这一个待定描述性指称
        if not target and len(pending) == 1:
            allnames = [n for t in intros.values() for n, _s in t if _plausible(n)]
            if len(set(allnames)) == 1:
                target, why = allnames[0], "全书唯一自称"
        if target and target not in (d,):
            chs = list(pending[d])
            if table.bind(d, target, why=why, chapter=chs[0] if chs else ""):
                stats["bound"] += 1
            continue
        # 剩下的是「还不确定」：留着，页面提示用户
        if d not in table.unresolved:
            table.unresolved.append(d)
        stats["kept"] += 1

    # 跨章特征合并：前面只有描述性称呼、后面才出现真名的人。
    # 必须放在「应用对应表」之前——合并完一次应用，cast 名与所有 pred 一起改，
    # 不用逐句回填。只在有模型时做；规则不单独下结论（0.025 的 n-gram 相似度
    # 单独用会乱合）。
    if backend is not None:
        try:
            fm = feature_merge(data, result, table, backend=backend,
                               log=feat_log)
            stats["feat_merged"] = fm.get("merged", 0)
            stats["feat_pairs"] = fm.get("pairs", 0)
        except Exception as e:
            stats["feat_error"] = str(e)[:60]

    # 应用对应表到判定结果
    applied = 0
    for ch in ((result or {}).get("chapters") or {}).values():
        for e in ch.get("cast") or []:
            n = e.get("name")
            if n and table.canon(n) != n:
                e["name"] = table.canon(n)
                applied += 1
        for b in (ch.get("blocks") or {}).values():
            for k in ("pred", "suggest"):
                n = b.get(k)
                if n and n not in ("未定", "系统") and table.canon(n) != n:
                    b[k] = table.canon(n)
                    applied += 1
        if ch.get("cast"):
            ch["cast"] = _dedup_cast(ch["cast"])
    stats["applied"] = applied
    stats["bad"] = bad_map(table)
    # 代称 → 真名的时序候选：只提示，绝不自动合。用户点了才 bind。
    try:
        cands = temporal_candidates(data, result, table)
    except Exception:
        cands = {}
    # 身份泛称（法师/精灵…）若候选指向多个不同真名，且它自己
    # 从来没有独立台词（pred 命中为 0），它就是「一群人的身份」而非一个人：
    # 从名册里剔除，候选证据仍保留给用户逐句判断。有独立台词的（如本书
    # 「教宗」真有 26 处 pred）必须留着——那是真值里的独立角色，不能一刀切。
    # 判据只看身份词闭集 + 多真名 + 零 pred，不写死任何书名。
    try:
        generic = _pure_generic_aliases(cands, result, table)
    except Exception:
        generic = set()
    if generic:
        stats["generic"] = len(generic)
        for ch in (result or {}).get("chapters", {}).values():
            ch["cast"] = [e for e in (ch.get("cast") or [])
                          if e.get("name") not in generic]
            for b in (ch.get("blocks") or {}).values():
                for k in ("pred", "suggest"):
                    if b.get(k) in generic:
                        b[k] = "未定"
    # 每次重算整体覆盖：用户点过的条目已从 candidates 里删掉，不该再回来。
    table.candidates = cands or {}
    if cands:
        stats["desc_candidates"] = sum(len(v) for v in cands.values())
    # 待定角色表：前文只有代称/身份称呼、真名还没露的人。它是产物不是日志，
    # 后文出现同位声明或时序指代时，下一轮会把人从表里移走。
    try:
        table.pending = pending_roster(data, result, table) or {}
    except Exception:
        table.pending = {}
    if table.pending:
        stats["pending"] = len(table.pending)
    if save:
        table.save()
    return stats


def selftest():
    # ① 描述性指称要抽出来，泛指不要
    assert mentions("穿红衣的男人站在门口") == ["穿红衣的男人"], mentions("穿红衣的男人站在门口")
    assert "有的人" not in mentions("有的人天生含着金钥匙")
    assert "这样的" not in mentions("这样的人才能活着")
    assert mentions("戴银色面具的女人说道") == ["戴银色面具的女人"]
    # 只在说话位置抽：叙述里的判断句不是指称
    assert speech_mentions("穿红衣的男人说道：“别动。”") == ["穿红衣的男人"]
    assert speech_mentions("坎贝尔公爵是一个正直的人。") == []
    assert speech_mentions("看着眼前这个穿红衣的男人说道") == []   # 说话的不是这个男人
    # 对白内容不能指代角色：这句里的「穿红衣的男人」是德亚说的，不是叙述者的指称
    assert speech_mentions("德亚说道：") == []
    assert "穿红衣的男人" not in speech_mentions("德亚说道：")
    # 片段末尾才算说话人
    assert _desc_at("穿红衣的男人低声") == "穿红衣的男人"
    # 只认片段末尾：说话人是「德亚」，不是后面的状语
    # （「德亚对着穿红衣的男人道」这种受话人，在调用本函数之前已由 role_discover._ADDR_TAIL 切掉）
    assert _desc_at("德亚低声") == ""

    # ①-b 裸代称：特征必须落在具象物上。放宽成「颜色 + 任意 0-3 字」时，
    # 名字里的颜色字会被当特征——一本末世长篇里「叶展青两人」「青璇两个人」
    # 「白两人」占了抽出结果前 20 的 7 个，噪声比信号多一倍。
    assert mentions("两名黑衣人站在门口") == ["黑衣人"], mentions("两名黑衣人站在门口")
    assert mentions("持枪人点了点头") == ["持枪人"], mentions("持枪人点了点头")
    assert mentions("蒙面人退到墙角") == ["蒙面人"], mentions("蒙面人退到墙角")
    for bad in ("叶展青两人走进来", "青璇两个人对视一眼", "白两人都笑了",
                "握了人", "持的人", "青在机器人旁边"):
        assert not mentions(bad), (bad, mentions(bad))
    # 数量词短语（光头几人）与介词短语（X 对旁边的人）都不是「某个人」
    assert not mentions("光头几人围了上来"), mentions("光头几人围了上来")
    assert not speech_mentions("叶展青对旁边的人吩咐道：“关门。”")

    # ② 自称：只认「我叫/称呼我为」，不认「我就是」
    assert [n for n, _s in self_intro("我叫艾伦，魔女大人！")] == ["艾伦"]
    assert [n for n, _s in self_intro("你可以称呼我为艾维斯")] == ["艾维斯"]
    assert self_intro("我就是这样的人") == []
    assert self_intro("我就是为了他才来找你") == []
    assert self_intro("等我叫来的人还有明天那支冒险团队到了") == []   # 「等我叫」不是自称
    assert self_intro("你应该称呼我为大人") == []                     # 称谓不是名字
    assert [n for n, _s in self_intro("安东尼.奥斯丁，叫我安东尼就好")] == ["安东尼"]

    # ③ 对应表：绑定、链式查、用户条目不被自动改
    t = Table(None)
    # 身份词是类名：自动层不许整词绑给某个人（本书三个伯爵、四个魔女），
    # 只有人工可以；带具体定语的完整称呼（魔女梅薇丝）不受影响。
    assert hasattr(Table(None), "generic")
    _t = Table(None)
    _t.generic = {"魔女": {"1|7": {"who": "拉弥娅"}}}
    assert "魔女" not in _t.aliases   # 身份词只能按位置记，不能整词绑
    assert not Table(None).bind("魔女", "拉弥娅")
    assert Table(None).bind("魔女", "拉弥娅", src="user")
    assert Table(None).bind("魔女梅薇丝", "梅薇丝")
    assert t.bind("穿红衣的男人", "张三", why="同章自称")
    assert t.canon("穿红衣的男人") == "张三"
    t.bind("张三", "张三.李四", why="x")
    assert t.canon("穿红衣的男人") == "张三.李四"
    t2 = Table(None)
    t2.bind("黑袍人", "老王", src="user")
    assert not t2.bind("黑袍人", "小李")            # 用户写过，不许自动盖
    assert t2.canon("黑袍人") == "老王"
    assert not t2.bind("老王", "黑袍人")            # 不许成环
    # 用户断开过的，规则以后不许再合（人工高于规则）
    t3 = Table(None)
    t3.bind("梅维斯", "梅薇丝", why="同音")
    t3.reject("梅维斯")
    assert t3.canon("梅维斯") == "梅维斯" and "梅维斯" in t3.rejected
    assert not t3.bind("梅维斯", "梅薇丝", why="同音")   # 规则再算一次也不许回来
    assert t3.bind("梅维斯", "梅薇丝", src="user")       # 用户改主意可以再合
    assert "梅维斯" not in t3.rejected and t3.canon("梅维斯") == "梅薇丝"

    # ④ 交替说话是两个人的反证
    bl = [{"pred": "甲"}, {"pred": "乙"}, {"pred": "甲"}]
    assert _alternates(bl, "甲", "乙")
    bl2 = [{"pred": "甲"}, {"pred": "甲"}, {"pred": ""}]
    assert not _alternates(bl2, "甲", "乙")

    # ⑤ 代称 → 真名：跨章时序候选，只出候选不合并
    d6 = {"chapters": []}
    r6 = {"chapters": {}}
    for k in range(1, 6):
        d6["chapters"].append({"title": "第%d章" % k, "paragraphs": [
            {"line": k * 10, "kind": "dialogue",
             "action_text": "黑衣人沉声道：", "speech_text": "走。"}]})
        r6["chapters"]["第%d章" % k] = {"blocks": {str(k * 10): {"pred": "黑衣人"}}}
    for k in range(6, 9):
        d6["chapters"].append({"title": "第%d章" % k, "paragraphs": [
            {"line": k * 10, "kind": "dialogue",
             "action_text": "张三说道：", "speech_text": "我叫张三。"}]})
        r6["chapters"]["第%d章" % k] = {"blocks": {str(k * 10): {"pred": "张三"}}}
    t6 = Table(None)
    c6 = temporal_candidates(d6, r6, t6)
    assert c6.get("黑衣人") and c6["黑衣人"][0]["to"] == "张三", c6
    assert "黑衣人" not in t6.aliases, "候选不许自动合并"
    # 反例：同章并存 = 两个人
    d7 = {"chapters": [
        {"title": "第一章", "paragraphs": [
            {"line": 1, "kind": "dialogue", "action_text": "黑衣人说道："},
            {"line": 2, "kind": "dialogue", "action_text": "黑衣人说道："}]},
        {"title": "第二章", "paragraphs": [
            {"line": 5, "kind": "dialogue", "action_text": "黑衣人说道："},
            {"line": 6, "kind": "dialogue", "action_text": "张三说道："}]}]}
    r7 = {"chapters": {"第一章": {"blocks": {"1": {"pred": "黑衣人"}, "2": {"pred": "黑衣人"}}},
                       "第二章": {"blocks": {"5": {"pred": "黑衣人"}, "6": {"pred": "张三"}}}}}
    assert not temporal_candidates(d7, r7, Table(None)), "同章并存不该出候选"
    # 反例：只出现一次的「那个人」是临时指代，不进候选
    d8 = {"chapters": [
        {"title": "第一章", "paragraphs": [
            {"line": 1, "kind": "dialogue", "action_text": "黑衣人说道："}]},
        {"title": "第二章", "paragraphs": [
            {"line": 5, "kind": "dialogue", "action_text": "张三说道："}]}]}
    r8 = {"chapters": {"第一章": {"blocks": {"1": {"pred": "黑衣人"}}},
                       "第二章": {"blocks": {"5": {"pred": "张三"}}}}}
    assert not temporal_candidates(d8, r8, Table(None)), "只出现一次不该出候选"

    # ⑤ 端到端：张三前章说话，本章只以描述出现，下一章自称
    data = {"chapters": [
        {"title": "第一章", "paragraphs": [
            {"line": 1, "action_text": "张三说道：", "speech_text": "我先走了。"},
            {"line": 2, "action_text": "他推门出去。"}]},
        {"title": "第二章", "paragraphs": [
            {"line": 10, "action_text": "穿红衣的男人说道：", "speech_text": "别动。"},
            {"line": 11, "action_text": "穿红衣的男人低声说道：", "speech_text": "我说了别动。"}]},
        {"title": "第三章", "paragraphs": [
            {"line": 20, "action_text": "张三说道：",
             "speech_text": "我叫张三，你们可以叫我张三。"}]},
    ]}
    res = {"chapters": {
        "第一章": {"cast": [{"name": "张三"}],
                   "blocks": {"1": {"pred": "张三", "suggest": "张三"}}},
        "第二章": {"cast": [{"name": "穿红衣的男人"}],
                   "blocks": {"10": {"pred": "穿红衣的男人", "suggest": "穿红衣的男人"},
                              "11": {"pred": "穿红衣的男人", "suggest": "穿红衣的男人"}}},
        "第三章": {"cast": [{"name": "张三"}],
                   "blocks": {"20": {"pred": "张三", "suggest": "张三"}}},
    }}
    tab = Table(None)
    st = resolve(res, data, tab, save=False)
    assert tab.canon("穿红衣的男人") == "张三", (st, tab.aliases)
    names = {e["name"] for c in res["chapters"].values() for e in c["cast"]}
    assert "穿红衣的男人" not in names, names
    assert res["chapters"]["第二章"]["blocks"]["10"]["pred"] == "张三"
    # ⑥ 结构归一（写法层面）：西式全名、称谓前缀；「国王/国王管家」不并
    res2 = {"chapters": {"第一章": {
        "cast": [], "blocks": {
            "1": {"pred": "亚伯", "suggest": "亚伯"},
            "2": {"pred": "亚伯.杜瓦尔", "suggest": "亚伯.杜瓦尔"},
            "3": {"pred": "魔女梅薇丝", "suggest": "魔女梅薇丝"},
            "4": {"pred": "梅薇丝", "suggest": "梅薇丝"},
            "5": {"pred": "国王", "suggest": "国王"},
            "6": {"pred": "国王管家", "suggest": "国王管家"},
        }}}}
    tab2 = Table(None)
    bind_structural(res2, tab2)
    assert tab2.canon("亚伯") == "亚伯.杜瓦尔", tab2.aliases
    assert tab2.canon("魔女梅薇丝") == "梅薇丝", tab2.aliases
    assert tab2.canon("国王管家") == "国王管家", tab2.aliases
    # ⑥b 同专名的爵位↔职务才并（帕林子爵＝帕林首相），爵位↔爵位不并
    #     （哈德逊公爵/伯爵常是父子两代）。12-02 封号发现层修好之后，这一条
    #     决定画本前缀挂的是真名还是重复角色条目，必须锁住。
    def _peer_res(*names):
        return {"chapters": {"第一章": {"cast": [], "blocks": {
            str(i): {"pred": n, "suggest": n} for i, n in enumerate(names, 1)}}}}
    tp = Table(None)
    bind_structural(_peer_res("帕林子爵", "帕林子爵", "帕林首相", "帕林子爵"), tp)
    assert tp.canon("帕林首相") == "帕林子爵", tp.aliases
    tp2 = Table(None)
    bind_structural(_peer_res("哈德逊公爵", "哈德逊公爵", "哈德逊伯爵"), tp2)
    assert tp2.canon("哈德逊伯爵") == "哈德逊伯爵", tp2.aliases
    # ⑥c 「称号之主 + 人名」紧邻：原文写「紫塔之主阿道夫」「白塔之主梅薇丝」
    #     「邪龙之主莫尔万托斯」——称号是**唯一**的那个人的头衔，不是称呼前缀。
    #     只有「原文里出现过 称号+该名」才算数，不能凭字面把「黑塔之主」并给
    #     德亚（他是黑塔之主的弟子，本人不是黑塔之主）。12-10 实测：
    #     我就是大灾变！里白塔之主/紫塔之主/邪龙之主/黑塔之主 各有唯一人名。
    def _tower_res(text, *names):
        blk = {str(i): {"pred": n, "suggest": n} for i, n in enumerate(names, 1)}
        return ({"chapters": [{"title": "第一章", "paragraphs": [
            {"line": i, "kind": "narration", "text": t,
             "action_text": t, "speech_text": ""} for i, t in enumerate(text, 1)]}]},
            {"chapters": {"第一章": {"cast": [], "blocks": blk}}})
    _d, _r = _tower_res(
        ["紫塔之主阿道夫笑呵呵的道。", "阿道夫在看书。", "紫塔之主翻动奇物。"],
        "阿道夫", "阿道夫", "紫塔之主")
    t3 = Table(None)
    bind_structural(_r, t3, data=_d)
    assert t3.canon("紫塔之主") == "阿道夫", t3.aliases
    # 反例：弟子不是本人——原文从没写过「黑塔之主德亚」
    _d2, _r2 = _tower_res(
        ["作为黑塔之主的弟子，德亚就是这座塔的半个主人。", "德亚点了点头。"],
        "德亚", "黑塔之主")
    t4 = Table(None)
    bind_structural(_r2, t4, data=_d2)
    assert t4.canon("黑塔之主") == "黑塔之主", t4.aliases
    # 反例：同一个称号在原文里接了两个名字 → 称号不唯一，不并
    _d3, _r3 = _tower_res(
        ["紫塔之主阿道夫笑道。", "紫塔之主雷蒙德也笑了。"],
        "阿道夫", "雷蒙德", "紫塔之主")
    t5 = Table(None)
    bind_structural(_r3, t5, data=_d3)
    assert t5.canon("紫塔之主") == "紫塔之主", t5.aliases

    # ⑦ 原文错字：只认同字换位与同音，读音不同的一律不碰
    assert variant_evidence("卡尔米", "卡米尔") == "同字换位"
    assert variant_evidence("阿尔奇", "阿奇尔") == "同字换位"
    assert variant_evidence("梅维斯", "梅薇丝") == "同音两处"
    assert variant_evidence("莎莉斯特", "莎莉丝特") == "同音"
    assert variant_evidence("霍金", "霍根") == ""        # 金/根 不同音：不是错字
    assert variant_evidence("雷蒙德", "雷克斯") == ""    # 蒙/克、德/斯 都不同音
    assert variant_evidence("大祭司", "大主教") == ""    # 两种职位
    assert variant_evidence("精灵少年", "精灵守卫") == ""
    assert _is_role_word("众士兵") and _is_role_word("精灵村长")
    assert not _is_role_word("卡米尔")
    # 全文裁决：以第一次出现的写法为准
    prof = {"卡尔米": {"n": 1, "first": 500, "chs": 1},
            "卡米尔": {"n": 300, "first": 100, "chs": 40}}
    assert _decide("卡尔米", "卡米尔", prof)[:2] == ("卡米尔", "卡尔米")
    # 例外：首现只出现一次、后文全部一致 → 首现那处才是笔误，正名取后文
    prof2 = {"三山": {"n": 1, "first": 10, "chs": 1},
             "三珊": {"n": 40, "first": 400, "chs": 12}}
    assert _decide("三山", "三珊", prof2)[:2] == ("三珊", "三山")
    # 势均力敌 → 两个实体，不判
    assert _decide("甲甲", "甲甲甲", {"甲甲": {"n": 100, "first": 1, "chs": 9},
                                     "甲甲甲": {"n": 90, "first": 2, "chs": 9}}) is None

    # ⑧ 端到端：错字并回正名，并在对应表里记下「原文写错」
    ps = [{"line": 10 + k, "clean": "卡米尔说道。", "action_text": "卡米尔说道。",
           "speech_text": ""} for k in range(10)]
    data2 = {"chapters": [
        {"title": "第一章", "paragraphs": ps},
        {"title": "第二章", "paragraphs": [
            {"line": 500, "clean": "卡尔米说道。", "action_text": "卡尔米说道。",
             "speech_text": ""}]}]}
    res3 = {"chapters": {
        "第一章": {"cast": [{"name": "卡米尔"}],
                   "blocks": {str(10 + k): {"pred": "卡米尔"} for k in range(10)}},
        "第二章": {"cast": [{"name": "卡尔米"}],
                   "blocks": {"500": {"pred": "卡尔米"}}}}}
    tab3 = Table(None)
    st3 = resolve(res3, data2, tab3, save=False)
    assert tab3.canon("卡尔米") == "卡米尔", tab3.aliases
    bd = bad_map(tab3)["卡米尔"]
    assert bd[0]["form"] == "卡尔米" and bd[0]["line"] == 500 and bd[0]["n"] == 1, bd
    assert st3["variant"] == 1, st3
    assert "卡尔米" not in {e["name"] for c in res3["chapters"].values()
                            for e in c["cast"]}

    # ⑨ 批注文字：原文写法、为什么改、怎么改回，三件都要写清
    bd2 = bad_map(tab3)["卡米尔"][0]
    t = note_text("卡米尔", bd2)
    assert "卡尔米" in t and "卡米尔" in t and "称呼对应" in t, t
    assert "正文文字未改" in t, t
    ns = variant_notes(data2, bad_map(tab3))
    assert len(ns) == 1 and ns[0]["line"] == 500, ns
    # 孤例首现的例外：批注要说明「以后文为准」，不能说「按首现定名」
    t2 = note_text("三珊", {"form": "三山", "ev": "同音", "rule": "majority",
                            "good_n": 40, "good_line": 400, "good_chs": 12})
    assert "孤例" in t2 and "三山" in t2, t2
    # 同段混写要如实说（11-10 已确认这不是「两个人」的反证，不能说「从不同段」）
    t3b = note_text("卡米尔", bd2, co=2)
    assert "混着写" in t3b and "从不在同一段" not in t3b, t3b
    assert "从不在同一段" in t

    # ⑩ 正文里的错写根本没成为角色（判定层直接按正名判了台词），也要能抓出来
    ps2 = [{"line": 1 + k, "clean": "卡米尔说道。", "action_text": "卡米尔说道。",
            "speech_text": ""} for k in range(10)]
    ps2.append({"line": 40, "clean": "半精灵仆从卡尔米站在旁边。",
                "action_text": "半精灵仆从卡尔米站在旁边。", "speech_text": ""})
    data4 = {"chapters": [{"title": "第一章", "paragraphs": ps2}]}
    res4 = {"chapters": {"第一章": {
        "cast": [{"name": "卡米尔"}],
        "blocks": {str(1 + k): {"pred": "卡米尔"} for k in range(10)}}}}
    tab4 = Table(None)
    st4 = resolve(res4, data4, tab4, save=False)
    assert tab4.canon("卡尔米") == "卡米尔", (st4, tab4.aliases)
    assert st4["variant"] == 1, st4
    n4 = variant_notes(data4, bad_map(tab4))
    assert len(n4) == 1 and n4[0]["line"] == 40, n4

    # ⑩b 正文里一次都不出现的名字不进两两比对：兜底占位名「第N章龙套（男）10」
    #     在收口（_collapse_lobby）之前就进了角色表，全文一次都不会出现。
    #     它们原本也全被判「无从比」，提前剔掉只是少算 O(n²)，结论不变。
    res5 = {"chapters": {"第一章": {
        "cast": [{"name": "卡米尔"}, {"name": "第9章龙套（男）2"}],
        "blocks": {"1": {"pred": "卡米尔"},
                   "2": {"pred": "第9章龙套（男）2"}}},
        "第二章": {"cast": [{"name": "第9章龙套（男）10"}],
                  "blocks": {"3": {"pred": "第9章龙套（男）10"}}}}}
    data5 = {"chapters": [{"title": "第一章", "paragraphs": [
        {"line": 1, "clean": "卡米尔说道。", "action_text": "卡米尔说道。"}]},
        {"title": "第二章", "paragraphs": []}]}
    tab5 = Table(None)
    st5 = bind_variants(res5, data5, tab5)
    assert st5.get("names_absent") == 2, st5        # 两个占位名在正文里都不出现
    assert st5["names"] == 1, st5                    # 只留下正文里真出现过的卡米尔
    assert not tab5.aliases, tab5.aliases            # 占位名之间不许互相并

    # ⑪ 待定角色表：前文只有代称 / 身份称呼 / 简称的人，要单独列出来
    def _mk(texts, pred=None):
        ps = [{"line": i + 1, "kind": "dialogue", "action_text": t,
               "speech_text": "嗯。"} for i, t in enumerate(texts)]
        dd = {"chapters": [{"title": "第一章", "paragraphs": ps}]}
        rr = {"chapters": {"第一章": {
            "cast": [{"name": pred}] if pred else [],
            "blocks": {str(i + 1): {"pred": pred} for i in range(len(texts))}}}}
        return dd, rr

    # 代称：全书没出现真名 → 待定
    d7, r7 = _mk(["黑衣人沉声道："] * 3, "黑衣人")
    p7 = pending_roster(d7, r7, Table(None))
    assert "黑衣人" in p7 and p7["黑衣人"]["status"] == "待定", p7

    # 身份称呼：含亲属词 → 待定（用户口径：这也是角色名）
    d8, r8 = _mk(["马超妈妈连声问道："] * 3, "马超妈妈")
    p8 = pending_roster(d8, r8, Table(None))
    assert "马超妈妈" in p8 and "身份称呼" in p8["马超妈妈"]["ev"], p8

    # 简称 ⊂ 全称：都指一个人 → 提示可以合，但不自动合
    p9 = pending_roster(
        {"chapters": [{"title": "第一章", "paragraphs": []},
                      {"title": "第二章", "paragraphs": []}]},
        {"chapters": {
            "第一章": {"cast": [{"name": "飞云"}],
                     "blocks": {"1": {"pred": "飞云"}, "2": {"pred": "飞云"},
                                "3": {"pred": "飞云"}}},
            "第二章": {"cast": [{"name": "熊猫飞云"}],
                     "blocks": {"4": {"pred": "熊猫飞云"}}}}},
        Table(None))
    assert p9.get("飞云", {}).get("may") == "熊猫飞云", p9

    # 同章并存：两个人，不许提示合并
    p10 = pending_roster(
        {"chapters": [{"title": "第一章", "paragraphs": []}]},
        {"chapters": {"第一章": {"cast": [{"name": "飞云"}, {"name": "熊猫飞云"}],
                               "blocks": {"1": {"pred": "飞云"},
                                          "2": {"pred": "熊猫飞云"},
                                          "3": {"pred": "飞云"},
                                          "4": {"pred": "熊猫飞云"}}}}},
        Table(None))
    assert "飞云" not in p10, p10

    # 原文同位声明：直接合，且理由写进对应表
    d11 = {"chapters": [{"title": "第一章", "paragraphs": [
        {"line": 1, "kind": "dialogue", "action_text": "长发女，也就是红姐，说道：",
         "speech_text": "快走。"}]}]}
    r11 = {"chapters": {"第一章": {"cast": [{"name": "红姐"}],
                                "blocks": {"1": {"pred": "红姐"}}}}}
    t11 = Table(None)
    resolve(r11, d11, t11, save=False)
    assert t11.canon("长发女") == "红姐", t11.aliases
    assert "原文声明" in (t11.aliases.get("长发女") or {}).get("why", ""), t11.aliases
    # 定义句不许当命名：「巨人丧尸，也就是爆裂者」——爆裂者不是角色
    d12 = {"chapters": [{"title": "第一章", "paragraphs": [
        {"line": 1, "kind": "dialogue", "action_text": "巨人丧尸，也就是爆裂者，很凶。",
         "speech_text": "嗯。"}]}]}
    r12 = {"chapters": {"第一章": {"cast": [{"name": "刘明宇"}],
                                "blocks": {"1": {"pred": "刘明宇"}}}}}
    t12 = Table(None)
    resolve(r12, d12, t12, save=False)
    assert "巨人丧尸" not in t12.aliases, t12.aliases

    # ⑫ 候选必须带出处和上下文：用户看得懂「凭什么认为是一个人」
    ps13 = [
        {"line": 1, "kind": "dialogue", "action_text": "黑袍人低声道：",
         "speech_text": "别出声。", "clean": "黑袍人低声道：「别出声。」"},
        {"line": 2, "kind": "dialogue", "action_text": "黑袍人又问道：",
         "speech_text": "是谁？", "clean": "黑袍人又问道：「是谁？」"},
    ]
    ps14 = [
        {"line": 3, "kind": "dialogue", "action_text": "教宗李三丰注视着门口，说道：",
         "speech_text": "进来。", "clean": "教宗李三丰注视着门口，说道：「进来。」"},
        {"line": 4, "kind": "dialogue", "action_text": "李三丰点头道：",
         "speech_text": "好。", "clean": "李三丰点头道：「好。」"},
    ]
    d13 = {"chapters": [{"title": "第一章", "paragraphs": ps13},
                        {"title": "第二章", "paragraphs": ps14}]}
    r13 = {"chapters": {
        "第一章": {"cast": [{"name": "黑袍人"}],
                 "blocks": {"1": {"pred": "黑袍人"}, "2": {"pred": "黑袍人"}}},
        "第二章": {"cast": [{"name": "教宗"}, {"name": "李三丰"}],
                 "blocks": {"3": {"pred": "李三丰"}, "4": {"pred": "李三丰"}}}}}
    c13 = temporal_candidates(d13, r13, Table(None))
    seq = [x for x in c13.get("黑袍人", []) if x["to"] == "李三丰"]
    assert seq and seq[0]["basis"] == "时序接替", c13
    ev = seq[0]["ev"]
    assert ev["from"][0]["line"] == 1 and "黑袍人" in ev["from"][0]["text"], ev
    assert ev["to"][0]["line"] == 3 and "李三丰" in ev["to"][0]["text"], ev
    co = [x for x in c13.get("教宗", []) if x["to"] == "李三丰"]
    assert co and co[0]["basis"] == "同位连写", c13
    assert "教宗李三丰" in co[0]["why"], co
    assert co[0]["ev"]["from"][0]["line"] == 3, co
    p13 = pending_roster(d13, r13, Table(None))
    assert p13["黑袍人"]["samples"][0]["line"] == 1, p13

    # ⑬ 纯泛称剔除：「法师」候选指向多真名、自己零台词 → 不是角色；
    #     「教宗」虽有同类候选但自己有台词 → 真值里的独立角色，必须留。
    dg = {"chapters": [{"title": "第一章", "paragraphs": [
        {"line": 1, "action_text": "王国首席法师艾维斯注视着众人，说道：",
         "speech_text": "是我。"},
        {"line": 2, "action_text": "九环大法师伊尔文缓缓起身，说道：",
         "speech_text": "你去吧。"}]}]}
    rg = {"chapters": {"第一章": {
        "cast": [{"name": "法师"}, {"name": "艾维斯"}, {"name": "伊尔文"}],
        "blocks": {"1": {"pred": "艾维斯"}, "2": {"pred": "伊尔文"}}}}}
    t14 = Table(None)
    st14 = resolve(rg, dg, t14, save=False)
    assert st14.get("generic") == 1, st14
    names14 = [e["name"] for e in rg["chapters"]["第一章"]["cast"]]
    assert "法师" not in names14 and "艾维斯" in names14, names14
    # 反例：有独立台词的身份词不删
    dg2 = {"chapters": [{"title": "第一章", "paragraphs": [
        {"line": 1, "action_text": "教宗说道：", "speech_text": "神在上。"},
        {"line": 2, "action_text": "教宗柯尔卡迪二世走近，说道：", "speech_text": "是我。"},
        {"line": 3, "action_text": "教宗格莉丝塔芙走近，说道：", "speech_text": "你去。"}]}]}
    rg2 = {"chapters": {"第一章": {
        "cast": [{"name": "教宗"}, {"name": "柯尔卡迪二世"}, {"name": "格莉丝塔芙"}],
        "blocks": {"1": {"pred": "教宗"}, "2": {"pred": "柯尔卡迪二世"},
                   "3": {"pred": "格莉丝塔芙"}}}}}
    st15 = resolve(rg2, dg2, Table(None), save=False)
    assert not st15.get("generic"), st15
    assert any(e["name"] == "教宗" for e in rg2["chapters"]["第一章"]["cast"])

    # ⑭ 身份词带前缀：完整称呼作候选，身份作别名、人名作主名。
    df = {"chapters": [{"title": "第一章", "paragraphs": [
        {"line": 1, "action_text": "晨曦教会的教宗柯尔卡迪二世注视着宫殿，感叹道：",
         "speech_text": "奢华。"},
        {"line": 2, "action_text": "命途教会的教宗萨尔福摇头道：", "speech_text": "不可。"}]}]}
    rf = {"chapters": {"第一章": {
        "cast": [{"name": "教宗"}, {"name": "柯尔卡迪二世"}, {"name": "萨尔福"}],
        "blocks": {"1": {"pred": "柯尔卡迪二世"}, "2": {"pred": "萨尔福"}}}}}
    cf = temporal_candidates(df, rf, Table(None))
    assert set(cf) == {"晨曦教会的教宗", "命途教会的教宗"}, cf
    assert cf["晨曦教会的教宗"][0]["to"] == "柯尔卡迪二世", cf
    assert cf["命途教会的教宗"][0]["basis"] == "同位连写", cf

    # ⑮ 身份词唯一指代（用户 12-02）：显示名优先角色名字，没有真名才用**不重复**
    #    的身份名。1 条误判不能让「国王」失去唯一性；「伯爵」分三家只能逐处判。
    def _g(who, n=1):
        return {"%d|%d" % (i, i): {"who": who, "src": "model"} for i in range(n)}
    gu = {"国王": dict(list(_g("柯尔卡迪", 4).items()) + [("9|9", {"who": "副官"})]),
          "伯爵": dict(list(_g("甲", 2).items()) + list(_g("乙", 1).items())
                       + list(_g("丙", 1).items())),
          "魔女": _g("大魔女", 3),        # 主指代本身是身份词 → 不算绑
          "大主教": _g("某人", 2)}        # 只有 2 处 → 样本不够
    uq = ident_unique(gu)
    assert uq.get("国王") == "柯尔卡迪", uq      # 4/5 = 80%，过线
    assert "伯爵" not in uq, uq                  # 四家分摊，只能逐处判
    # ⑮b 第二占有人护栏（12-02）：占比过 80% 还不够——「伯爵」卡文迪许 47/57
    #     = 82% 过了线，但奥斯丁 6 处、洛朗 4 处，整词绑给一家会把那 10 句搬错人。
    #     「国王」35/1 老二只 1 处，1 条误判不该毁掉整词，仍绑。阈值就是被这两个
    #     真实反例卡出来的，别随手调。
    def _seq(groups):
        o, i = {}, 0
        for who, n in groups:
            for _ in range(n):
                o["%d|%d" % (i, i)] = {"who": who, "src": "model"}
                i += 1
        return o
    gu2 = {
        "伯爵": _seq([("卡文迪许伯爵", 47), ("奥斯丁伯爵", 6), ("洛朗伯爵", 4)]),
        "国王": _seq([("柯尔卡迪二世", 35), ("副官", 1)]),
    }
    uq2 = ident_unique(gu2)
    assert uq2.get("国王") == "柯尔卡迪二世", uq2
    assert "伯爵" not in uq2, uq2                 # 老二 6 处 ≥ max(3, 10%) → 拦下
    assert "魔女" not in uq, uq                  # 换了个类名，仍不是人名
    assert "大主教" not in uq, uq                # 样本不足不下结论
    # 绑上去之后 Table.canon 要能统一成真名
    tb2 = Table(None)
    tb2.generic = gu
    assert ident_bind(tb2) == [("国王", "柯尔卡迪")], tb2.aliases
    assert tb2.canon("国王") == "柯尔卡迪"

    # ⑯ 跨章同特征合并（用户 12-03）：「前面只有代称、后面才出现真名」的人，
    #    按特征对上就并成一个人（角色级合并，不逐句回填）。
    assert _parse_pick('{"pick": 2}') == 2
    assert _parse_pick('{"pick": "B1"}') == 1        # 4B 常回 B 编号
    assert _parse_pick('{"pick": "艾伦"}', ["艾伦", "费奇"]) == 1
    assert _parse_pick('{"pick": 0}') == 0
    assert _parse_pick("胡说八道") == 0
    # 跨词边界的假词不算特征：「首领的奴隶」与「骨架可以」共享的「首的」等
    rs = _rare_shared({"首的", "架可", "骨架", "身穿"}, "首领的奴隶骨架可以身穿甲")
    assert {g for g, _n in rs} == {"骨架", "身穿"}, rs

    ps16 = [{"line": 1, "kind": "narration", "text": "就在德亚的马车远去时，"
             "别墅对面的一片花园中，正有一双眼睛紧紧的盯着这里。",
             "action_text": "就在德亚的马车远去时，别墅对面的一片花园中，"
             "正有一双眼睛紧紧的盯着这里。", "speech_text": ""},
            {"line": 2, "kind": "dialogue", "text": "“嘿，这位少爷总算有所行动了。”",
             "action_text": "“嘿，这位少爷总算有所行动了。”",
             "speech_text": "“嘿，这位少爷总算有所行动了。”"}]
    ps17 = [{"line": 10, "kind": "narration", "text": "拉弥娅走到花园中，一位穿着"
             "园艺工人服的年轻男子正往别墅方向窥测。",
             "action_text": "拉弥娅走到花园中，一位穿着园艺工人服的年轻男子正往别墅"
             "方向窥测。",
             "speech_text": ""},
            {"line": 11, "kind": "dialogue", "text": "“我叫艾伦，魔女大人！”",
             "action_text": "“我叫艾伦，魔女大人！”", "speech_text": "“我叫艾伦。”"}]
    d16 = {"chapters": [{"title": "第一章", "paragraphs": ps16},
                        {"title": "第二章", "paragraphs": ps17}]}
    r16 = {"chapters": {
        "第一章": {"cast": [{"name": "花园监视者"}, {"name": "狱卒"},
                          {"name": "加西亚"}],
                 "blocks": {"2": {"pred": "花园监视者"},
                            "1": {"pred": "狱卒"}}},
        "第二章": {"cast": [{"name": "艾伦"}], "blocks": {"11": {"pred": "艾伦"}}}}}
    # 家族姓：正文出现过「加西亚家」→ 不是某个人的代称
    d16["chapters"][0]["paragraphs"].append(
        {"line": 3, "kind": "narration", "text": "我们加西亚家养的一条狗罢了。",
         "action_text": "我们加西亚家养的一条狗罢了。", "speech_text": ""})

    class _BE(object):
        def __init__(self):
            self.asked = []

        def complete(self, sysmsg, user):
            self.asked.append(user)
            return '{"pick": 1}'

    be16 = _BE()
    t16 = Table(None)
    fm = feature_merge(d16, r16, t16, backend=be16)
    assert len(be16.asked) == 1, [x[:40] for x in be16.asked]   # 只问花园监视者
    assert "花园监视者" in be16.asked[0]
    assert "狱卒" not in be16.asked[0]
    assert be16.asked[0].splitlines()[0].endswith("花园监视者"), be16.asked[0][:60]
    assert fm["merged"] == 1 and t16.canon("花园监视者") == "艾伦", (fm, t16.aliases)
    assert (t16.aliases["花园监视者"] or {}).get("src") == "auto_feat"
    # 合并之后要能一次性把判定结果里所有这个名字改掉（角色级，不逐句回填）
    resolve(r16, d16, t16, save=False)
    assert all(e["name"] != "花园监视者"
               for e in r16["chapters"]["第一章"]["cast"])
    # 问过没合的记下来，下次不再重复问
    class _BE0(object):
        def complete(self, sysmsg, user):
            return '{"pick": 0}'

    t17 = Table(None)
    feature_merge(d16, r16, t17, backend=_BE0())
    assert feature_merge(d16, r16, t17, backend=_BE0())["pairs"] == 0

    # ⑰ 性别只是辅助证据，不是否决票（用户 12-10）：作者常写「少女…我是男的」
    #     再往后又变回女的（伪装／双生／笔误），性别对冲只降分、不拦。
    #     从前这里 `continue`，与「同章并存」一起把银发少女／小男孩／高等精灵
    #     这条真线索整条掐死。
    ps18 = [{"line": 1, "kind": "narration",
             "text": "那是一个个子娇小，有着一头银白色长发的萝莉少女。",
             "action_text": "那是一个个子娇小，有着一头银白色长发的萝莉少女。",
             "speech_text": ""},
            {"line": 2, "kind": "dialogue", "text": "“这里是世界追忆。”",
             "action_text": "“这里是世界追忆。”",
             "speech_text": "“这里是世界追忆。”"}]
    ps19 = [{"line": 10, "kind": "narration",
             "text": "有着一头华丽银白色长发的少年，少年轻轻撩开发丝。",
             "action_text": "有着一头华丽银白色长发的少年，少年轻轻撩开发丝。",
             "speech_text": ""},
            {"line": 11, "kind": "dialogue", "text": "“我是男的啊。”",
             "action_text": "“我是男的啊。”", "speech_text": "“我是男的啊。”"},
            {"line": 12, "kind": "narration", "text": "少年神色平静。",
             "action_text": "少年神色平静。", "speech_text": ""}]
    d18 = {"chapters": [{"title": "第一章", "paragraphs": ps18},
                        {"title": "第二章", "paragraphs": ps19}]}
    r18 = {"chapters": {
        "第一章": {"cast": [{"name": "银发少女"}], "blocks": {"2": {"pred": "银发少女"}}},
        "第二章": {"cast": [{"name": "乖乖女"}], "blocks": {"11": {"pred": "乖乖女"}}}}}
    be18 = _BE()
    t18 = Table(None)
    feature_merge(d18, r18, t18, backend=be18)
    assert be18.asked and "银发少女" in be18.asked[0], be18.asked

    # ⑱ 台词数只数**机器判出来的块**。真实数据（我就是大灾变！）里，
    #     「小男孩」第 19/20/29 章共 27 块，其中 23 块 source='人工'——这是
    #     用户手工改的旧结论，不是书里这个称呼自身的台词量。用它们凑出
    #     「台词 >5 的正常配角」，`feature_merge` 就把「小男孩」当成真配角
    #     挡在门外，和「高等精灵」（第 33 章）永远接不上（用户 12-10）。
    #
    #     为什么包含「未定/延续/接续/后接/待定」：这些是**跑模型之前**就地
    #     推出来的，属于系统自己的判断，书里确实有这么多句归到这个名字下。
    #     只排除 source='人工'——它来自用户，用户改过之后系统再没法自己看。
    def _one_ch(res_row):
        return {"chapters": {"第一章": {"cast": [], "blocks": res_row}}}
    ps21 = [{"line": 1, "kind": "narration",
             "text": "那个银白色长发的男孩站在门口，发丝垂到腰际。",
             "action_text": "那个银白色长发的男孩站在门口，发丝垂到腰际。",
             "speech_text": ""}]
    for k in range(2, 10):
        ps21.append({"line": k, "kind": "dialogue", "text": "“第%d句。”" % k,
                     "action_text": "“第%d句。”" % k, "speech_text": "“第%d句。”" % k})
    d21 = {"chapters": [{"title": "第一章", "paragraphs": ps21},
                        {"title": "第二章", "paragraphs": [
                            {"line": 20, "kind": "narration",
                             "text": "银白色长发垂到腰际，那位精灵少年抬起头。",
                             "action_text": "银白色长发垂到腰际，那位精灵少年抬起头。",
                             "speech_text": ""},
                            {"line": 21, "kind": "dialogue", "text": "“是我。”",
                             "action_text": "“是我。”", "speech_text": "“是我。”"}]}]}
    r21 = {"chapters": {
        "第一章": {"cast": [], "blocks": {
            str(k): {"pred": "小男孩", "source": "人工"} for k in range(2, 10)}},
        "第二章": {"cast": [{"name": "高等精灵"}],
                 "blocks": {"21": {"pred": "高等精灵", "source": "未定"}}}}}
    be21 = _BE()
    t21 = Table(None)
    feature_merge(d21, r21, t21, backend=be21)
    assert be21.asked and "小男孩" in be21.asked[0], ("人工块不该抬高台词数", be21.asked)
    assert t21.canon("小男孩") == "高等精灵", t21.aliases
    # 反例仍然要挡：8 句都是系统自己判的 → 这是真配角，不是待认的代称
    r21b = {"chapters": {
        "第一章": {"cast": [], "blocks": {
            str(k): {"pred": "小男孩", "source": "未定"} for k in range(2, 10)}},
        "第二章": {"cast": [{"name": "高等精灵"}],
                 "blocks": {"21": {"pred": "高等精灵", "source": "未定"}}}}}
    be21b = _BE()
    t21b = Table(None)
    feature_merge(d21, r21b, t21b, backend=be21b)
    assert not be21b.asked, ("系统判出 8 句的是正常配角", be21b.asked)

    print("role_alias selftest: 通过（描述指称/自称/对应表/反证/结构归一/"
          "原文错字/同位声明/待定角色表/候选证据/纯泛称剔除/身份前缀/唯一指代/"
          "跨章特征合并/性别不否决/人工块不构成反证/端到端）")


if __name__ == "__main__":
    selftest()
