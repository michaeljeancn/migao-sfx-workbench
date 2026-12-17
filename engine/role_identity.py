# -*- coding: utf-8 -*-
"""角色身份台账：全书唯一的事实来源。

以前的做法是「每一句各自猜一个人名」——规则猜、模型猜、交替猜、猜不出就落
一个待定名；猜完再在事后用别名表、特征合并、身份词唯一化这些补丁把同一个人
缝回去。补丁一层层加，规则就再也说不清：同一个「神秘少女」，在不同环节既可
能是三个人，也可能一个人都不是（12-04 第 19 章：她的两句被标给了旁边一声
不吭的拉弥娅）。

这一层把归属变成一件事：**台账**。

  · 从第一章起，按行号顺序往下走；
  · 每章先认出「本章出场的人」：有真名的按真名，没有真名的按原文写的外貌、
    身份、环境指称各立一条；
  · 每一句对白必须落到某一条上——落不上就当场按指称立一条，绝不留空；
  · 后面章节出现真名、或出现指向同一个人的别的身份，就把这条改名并合并；
    条目里的引用存的是 id，不是名字，所以前面几十章的对白会自动跟着改；
  · 显示名 = 真名；没有真名 = 第一次出现的可区分指称（再没有才用环境指称）。

判定「两处指称是同一个人」只用三条可解释的规则，不靠模型猜：
  ① 同样的特征（银发 / 司祭 / 独眼）——特征词重合即同一人；
  ② 裸指称（少女 / 少年 / 他）沿「焦点」回溯，只看性别与类属相容的那一条；
  ③ 明写等同（「这个少年的耳朵是尖的……这是一只高等精灵」）——后者并入前者。

模型能做的只有一件事：在两三条候选里挑一条，且必须给得出原文依据。模型说
「都是同一个人」这种整体聚类，实测不可靠（12-04：hy4-flash 与 deepseek 都把
拉弥娅并进了少女组，而原文写着拉弥娅「不发一言」），所以这里不采用。
"""

import re

VERSION = 1

TALK = ("dialogue", "mixed", "inner", "speech_cont")

# 人形名词尾：长的排前面，剥掉它剩下的才是「这个人的特征」。
_HEAD = ("中年人", "年轻人", "男人", "女人", "少年", "少女", "青年", "老者",
         "老人", "老头", "男子", "女子", "身影", "汉子", "大汉", "壮汉",
         "姑娘", "婆婆", "妇人", "女孩", "男孩", "孩童", "孩子", "家伙", "人")

# 身份称呼：本身就能当指称用（司祭少年 / 高等精灵 / 精灵先生）。
_IDENT = ("大主教", "红衣主教", "司祭", "祭司", "司铎", "神父", "主教", "牧师",
          "修士", "修女", "侍从", "侍女", "仆从", "管家", "车夫", "守卫",
          "卫兵", "士兵", "水手", "商人", "摊主", "工匠", "学徒", "酒保",
          "掌柜", "传令兵", "副官", "书记官", "法师", "骑士", "贵族", "精灵",
          "矮人", "兽人", "亡灵", "骷髅", "魔女", "女巫", "教宗", "教皇",
          "国王", "女王", "公主", "王子", "伯爵", "子爵", "男爵", "公爵")

_IDENT_SET = frozenset(_IDENT)

# 裸头衔：整个称呼就是一个身份词。它不能当角色名——一本书可以同时有
# 四个「魔女」、两个「国王」。带定语的写法（苏赛塔尼国王／晨曦教会的教宗）
# 才是可区分的称呼，不在本表内。
BARE_TITLES = frozenset("""
国王 女王 王后 王妃 王子 公主 大王子 二王子 三王子 皇帝 女皇 帝君
教宗 教皇 大主教 红衣主教 主教 大祭司 祭司 司祭 司铎 神父 牧师 修女
魔女 女巫 大魔女 巫师 法师 低环法师 大法师 萨满 大萨满
典狱长 禁卫军团长 军团长 副军团长 团长 队长 将军 元帅 副官 军官 海军大臣
大臣 宰相 管家 老管家 仆从 女仆 侍女 侍者 酒保 车夫 马车夫 报童 村长
商人 摊主 掌柜 老板 士兵 卫兵 守卫 骑士 刺客 杀手 佣兵 水手 船夫 海盗 盗贼
黑袍人 黑衣人 亲信 小弟 闺蜜 冒险者 女性冒险者 男性冒险者
精灵 高等精灵 木精灵 银龙 黑龙 绿龙 红龙 龙首 兽人之王 矮人 兽人
众人 众士兵 众卫兵 众水手 众商人 众木精灵 众高等精灵 众黑龙 众女巫 众守卫
""".split()) | _IDENT_SET

_TITLED_RX = re.compile(
    r"^[一-龥]{2,8}(?:的)?"
    r"(?:教宗|教皇|国王|大主教|主教|大祭司|祭司|魔女|女巫|大臣|皇帝|"
    r"典狱长|大萨满|管家|王子|公主|王后|伯爵|公爵|侯爵|精灵|银龙|黑龙|红龙|绿龙)"
    r"(?:[一二三四五六七八九十\d]+世)?$")


def _titled_form(s):
    """带定语的具体写法：「苏赛塔尼国王」「晨曦教会的教宗」「卡文迪许伯爵」。

    定语任意 2~8 字，整串必须以头衔结尾，所以「国王的愤怒」不算；
    本身就在 BARE_TITLES 里的（如「海军大臣」）一律不算——那是职位名。
    """
    t = _clean(s)
    return t not in BARE_TITLES and bool(_TITLED_RX.match(t))

# 只收性别无歧义的人形名词：用它们判断「这个裸指称能不能指那条」。
_CLS = {}
for _w in ("少女", "女孩", "女子", "女人", "姑娘", "妇人", "修女", "侍女",
           "魔女", "女巫", "女王", "公主", "婆婆", "老太"):
    _CLS[_w] = "女"
for _w in ("少年", "男孩", "男子", "男人", "汉子", "大汉", "壮汉", "老头",
           "老者", "老人", "修士", "司祭", "神父", "国王", "王子", "伯爵"):
    _CLS[_w] = "男"

# 显著的「可区分特征」：发色、瞳色、衣着、身体标记、种族/职业。同类词才算
# 同一人；「娇小」「神秘」「秀丽」这种泛形容不算——它们能形容任何人。
_FEAT_RX = re.compile(
    r"(银白|雪白|乌黑|金黄|花白|红|黑|白|银|金|青|灰|绿|蓝|紫|褐|棕|粉)"
    r"(?:色)?(?:的)?(?:长|短|卷|直|披肩)?(?:发|须)"
    r"|(?:独眼|独臂|断臂|断腿|跛脚|疤脸|刀疤|纹身|光头|秃头)")
_FEAT_IDENT = re.compile("|".join(_IDENT))

# 类属词：说明「这是哪一类人」，不是「这是哪一个人」。
# 木精灵 与 高等精灵 都会命中「精灵」——旧版拿它当特征，两个不同种族的人
# 因此被并成一人（12-11 实测复现）。类属词只用于判断「裸指称能不能指向
# 那一条」，永远不参与合并。
_CLASS_WORDS = frozenset(_IDENT) | frozenset((
    "精灵", "矮人", "兽人", "亡灵", "骷髅", "魔女", "女巫", "人类", "龙族",
    "贵族", "法师", "骑士", "修士", "修女", "神父", "主教", "司祭", "侍女",
    "守卫", "卫兵", "士兵", "商人", "工匠", "学徒",
))
# 「有着…的」「穿着一身…的」这类出场描写
_INTRO_RX = re.compile(
    r"(?:有着|长着|生着|披着|穿着|身穿|身披|一身|戴着|手持|拄着|裹着)"
    r"[^。！？]{1,18}?的([^\s，。！？、：；“”]{2,12})")
# 可区分特征里的衣着定语：「身穿暗月教服的女子」→ 暗月教服。
# 只取「的」前面那截，不会把「女子」当成特征；也不用非贪婪，短词优先。
_CLOTH_RX = re.compile(
    r"(?:身穿|身披|披着|穿着|着一身|一身|裹着)([^。！？，、：；“”]{2,12})的")


def _clean(s):
    return re.sub(r"[\s\u3000]+", "", s or "")


def _head(s):
    """剥掉人形名词尾，返回 (特征部分, 词尾)。"""
    for h in _HEAD:
        if s.endswith(h):
            return s[:-len(h)], h
    return "", ""


def _distinct_feats(s):
    """只含「能区分到具体某个人」的特征：发色/瞳色/身体标记/衣着定语。

    类属词（精灵、魔女、骑士…）说明的是「哪一类」，两个人可能是同一类，
    所以它们不在这里——拿它合并会把木精灵和高等精灵并成一人。
    """
    s = _clean(s)
    out = set()
    for m in _FEAT_RX.finditer(s):
        out.add(m.group(0).replace("色", ""))
    # 衣着/手持物定语：「身穿暗月教服的女子」→ 暗月教服（取「的」之前那段）
    for m in _CLOTH_RX.finditer(s):
        w = m.group(1)
        if len(w) >= 2 and w not in _CLASS_WORDS and w not in _HEAD:
            out.add(w)
    return out


def _class_words(s):
    """这段指称里出现的类属/身份词：只用于判断相容，不用于合并。"""
    s = _clean(s)
    out = set()
    for m in _FEAT_IDENT.finditer(s):
        out.add(m.group(0))
    return out & _CLASS_WORDS


def _feats(s):
    """可区分特征集：旧的对外语义保持不变（显示/兜底用）。"""
    s = _clean(s)
    out = _distinct_feats(s) | _class_words(s)
    return out


def _cls_of(s):
    """性别/类属：只认无歧义的人形名词。"""
    for h in _HEAD:
        if s.endswith(h):
            return _CLS.get(h, "")
    for w in _IDENT:
        if w in s:
            return _CLS.get(w, "")
    return ""


def _bare_ident(s):
    """整个词就是一个身份称呼（司祭/魔女/大王子），不是名字。"""
    return _clean(s) in BARE_TITLES


def _ident_of(s):
    """身份词：司祭 / 精灵 / 守卫。"""
    for w in _IDENT:
        if w in s:
            return w
    return ""


# ---------------------------------------------------------------- 条目

class Entry(object):
    __slots__ = ("id", "name", "surf", "feats", "distinct", "cls", "idents", "desc",
                 "first", "chapters", "lines", "merged_into")

    def __init__(self, eid, desc, line):
        self.id = eid
        self.name = ""          # 真名；空＝还没有真名
        self.surf = {desc} if desc else set()
        self.feats = _feats(desc) if desc else set()
        # 只含可区分特征（发色/标记/衣着定语），合并只看这一集：
        # 类属词即使重合也不足以证明是同一人（木精灵 ≠ 高等精灵）。
        self.distinct = _distinct_feats(desc) if desc else set()
        self.cls = _cls_of(desc) if desc else ""
        # 一个人可以同时挂多个身份（苏赛塔尼国王 / 晨曦教宗），单值会丢证据。
        self.idents = [_ident_of(desc)] if desc and _ident_of(desc) else []
        self.desc = desc        # 第一次出现时原文怎么写的
        self.first = (line, desc)
        self.chapters = []
        self.lines = 0
        self.merged_into = None

    def display(self):
        """显示名：真名优先；没有真名就用第一次出现的可区分指称。"""
        return self.name or self.desc

    def add_surface(self, s):
        if s and len(s) <= 12:
            self.surf.add(s)
        for f in _feats(s or ""):
            self.feats.add(f)
        for f in _distinct_feats(s or ""):
            self.distinct.add(f)
        if not self.cls:
            self.cls = _cls_of(s or "")
        self.add_ident(_ident_of(s or ""))

    def add_ident(self, w):
        """记一个身份词。同一个词只记一次。"""
        w = _clean(w)
        if w and w not in self.idents:
            self.idents.append(w)

    def as_dict(self):
        return {"id": self.id, "name": self.name, "display": self.display(),
                "desc": self.desc, "surfaces": sorted(self.surf),
                "feats": sorted(self.feats), "cls": self.cls,
                "idents": list(self.idents),
                "chapters": self.chapters, "lines": self.lines,
                "first": self.first}


class Ledger(object):
    """一本书的台账。条目 id 稳定，合并只改指针，不改引用。"""

    def __init__(self):
        self.entries = []       # 按建立顺序
        self._by_surf = {}
        self._by_feat = {}
        self.merges = 0

    # -- 查 ---------------------------------------------------------
    def alive(self, e):
        while e.merged_into is not None:
            e = e.merged_into
        return e

    def find_surface(self, s):
        e = self._by_surf.get(_clean(s))
        return self.alive(e) if e else None

    def find_feats(self, feats, cls=""):
        """可区分特征重合最多、且不冲突的那一条。

        只看 `distinct`（发色/标记/衣着定语）：类属词重合（同为精灵）不能
        说明是同一人，木精灵与高等精灵是两个人。
        """
        best, best_n = None, 0
        for f in feats:
            for e in self._by_feat.get(f, ()):
                e = self.alive(e)
                if _bare_ident(e.display()):
                    continue
                # 性别不相容一律不并：银发少年 ≠ 银发少女（同一条描写可以
                # 有不同的人，性别是最便宜的硬闸门）。
                if cls and e.cls and cls != e.cls:
                    continue
                n = len(feats & e.distinct)
                if n > best_n:
                    best, best_n = e, n
        return best

    def new(self, desc, line):
        e = Entry(len(self.entries) + 1, desc, line)
        self.entries.append(e)
        for s in e.surf:
            self._by_surf.setdefault(s, e)
        for f in e.distinct:
            self._by_feat.setdefault(f, []).append(e)
        return e

    def merge_titled(self, bare, name):
        """把「魔女」这条并入「梅薇丝」。原文写明了「魔女梅薇丝」，是强证据。"""
        a = self.find_surface(name)
        if a is None:
            return None
        b = self.find_surface(bare)
        if b is None:
            return self.alive(a)
        if self.alive(b) is self.alive(a):
            return self.alive(a)
        return self.merge(self.alive(a), self.alive(b))

    def rename(self, e, name):
        """给条目一个真名（原来只有指称）。改名不动 id。"""
        e = self.alive(e)
        if not name or e.name == name:
            return e
        other = self.find_surface(name)
        if other is not None and other is not e:
            return self.merge(e, other)
        e.name = name
        e.add_surface(name)
        self._by_surf[name] = e
        for f in _distinct_feats(name):
            self._by_feat.setdefault(f, []).append(e)
        return e

    def merge(self, a, b):
        """b 并入 a（a 保留 id 与显示名）。"""
        a, b = self.alive(a), self.alive(b)
        if a is b:
            return a
        keep, drop = a, b
        if not keep.name and drop.name:
            keep.name = drop.name
            keep.desc = keep.desc or drop.desc
        if not keep.cls:
            keep.cls = drop.cls
        for w in drop.idents:
            keep.add_ident(w)
        keep.surf |= drop.surf
        keep.feats |= drop.feats
        keep.distinct |= drop.distinct
        keep.lines += drop.lines
        drop.merged_into = keep
        drop.lines = 0
        for s in keep.surf:
            self._by_surf[s] = keep
        for f in keep.distinct:
            self._by_feat.setdefault(f, []).append(keep)
        self.merges += 1
        return keep


# 场景指称：没有外貌、也没有名字时，用「哪儿 + 什么身份」立一条。
# 「神殿里…」「落日女士的神殿」→「神殿监视者」这种叫法，原文可能通篇不写名字。
_PLACE = ("神殿", "教堂", "大厅", "走廊", "庭院", "花园", "牢房", "地牢", "马车",
          "酒馆", "集市", "城墙", "城门", "书房", "卧室", "厨房", "码头", "船",
          "森林", "洞穴", "塔楼", "祭坛", "广场", "营帐", "军帐")
_ROLE = ("监视者", "守卫", "侍者", "掌事", "主事", "执事", "主持", "祭司",
         "司祭", "声音", "众人")


def scene_desc(text):
    """从叙述里拼一个场景指称：「神殿」+「监视者」→「神殿监视者」。"""
    t = _clean(text)
    place = ""
    for w in _PLACE:
        if w in t:
            place = w
            break
    if not place:
        return ""
    for w in _ROLE:
        if w in t:
            return place + w
    return place + "中的声音"


# ---------------------------------------------------------------- 指称抽取

_SUBJ_SPLIT = re.compile(r"[，,。！？；：\s]")
_THOUGHT = re.compile(r"^[‘'“\"]{0,2}[‘']")
# 「人」「身影」「家伙」太泛：任何句子都能撞上，不能拿来认主语。
_VAGUE = ("人", "身影", "家伙")
_TERMS = tuple(sorted({w for w in tuple(_HEAD) + tuple(_IDENT)
                       if w not in _VAGUE}, key=len, reverse=True))
_LEAD = re.compile(r"^(?:这时|此时|然后|随后|于是|而|但|却|便|就|又|也|只|"
                   r"那个|这个|那位|这位|一位|一个|两个|几个|某个)+")


def subject_phrase(action_text):
    """引导语里的主语：「少女檀口微张，首先开口道：」→「少女」。

    取第一个小句里**最早出现**的人形名词或身份词，连同它前面的修饰一起算：
    「神秘的少女碧青石般的美眸突然望向德亚」→「神秘的少女」；
    「那个年轻司祭这时才像是慢半拍一样」→「年轻司祭」。

    不取整句作主语：句子后半是动作和宾语，混进来就成了不存在的指称。
    「德亚的话无疑更让人有信任感」这种没有术语的句子直接返回空——它不是
    一句引导语，落名交给焦点。
    """
    t = _clean(action_text)
    if not t:
        return ""
    first = _SUBJ_SPLIT.split(_LEAD.sub("", t))[0]
    best = None
    for term in _TERMS:
        i = first.find(term)
        if i < 0 or i > 6:
            continue
        j = i + len(term)
        # 「少年司祭」= 人形名词再缀一个身份词，取全
        for t2 in _IDENT:
            if first[j:j + len(t2)] == t2:
                j += len(t2)
                break
        cand = first[:j]
        if best is None or i < best[0] or (i == best[0] and len(cand) > len(best[1])):
            best = (i, cand)
    return best[1] if best else ""


def intro_phrases(text):
    """叙述里的出场描写：「有着一头华丽银白色长发的少年」→「银发少年」。"""
    out = []
    t = _clean(text)
    for m in _INTRO_RX.finditer(t):
        tail = m.group(1)
        core = m.group(0)
        head = ""
        for h in _HEAD:
            if tail.endswith(h):
                head = h
                break
        if not head:
            continue
        color = _FEAT_RX.search(core)
        if color:
            c = color.group(0)
            c = c.replace("银白", "银").replace("雪白", "白").replace("乌黑", "黑")
            c = re.sub(r"(色)?(的)?(长|短|卷|直|披肩)?(发|须)$", "", c)
            out.append(c + "发" + head)
        else:
            ident = _FEAT_IDENT.search(core)
            if ident:
                out.append(ident.group(0) + head)
    return out


_INTRO1 = re.compile(r"我(?:叫做|叫|名叫|名字是|名字叫)\s*([^\s，。！？、；“”]{2,8})")
_INTRO2 = re.compile(
    r"我(?:就)?是\s*([\u4e00-\u9fa5]{1,4}(?:[.·•][\u4e00-\u9fa5]{1,8}){1,2})")
_INTRO_BAD = re.compile(r"^(?:一个|个|你们|你|他|她|这|那|谁|什么|法师|骑士|男人|女人)")


def self_intro(speech):
    """台词里自报的名字：「我是亚伯.杜瓦尔」→「亚伯.杜瓦尔」。

    只认带间隔号的姓名，或「我叫X」这种明确句式——「我是一个法师」不是名字。
    """
    t = _clean(speech)
    if not t:
        return ""
    m = _INTRO2.search(t)
    if m and not _INTRO_BAD.match(m.group(1)):
        return m.group(1)
    m = _INTRO1.search(t)
    if m and not _INTRO_BAD.match(m.group(1)):
        return m.group(1)
    return ""


def titled_claims(paras, known_names, bare_titles, min_hits=2):
    """「头衔 + 已知人名」的等同声明：「魔女梅薇丝」= 这个魔女就是梅薇丝。

    这是原文直接写出来的强证据，比特征推断硬得多。限定为**已知角色名**，
    同一对至少出现 min_hits 次才认，避免一次笔误或转述。
    返回 [(头衔, 人名, 次数, 首见行, 首见片段)]。

    实现是**字面量扫描**，不是每条「头衔×人名」都编一个正则：255 章实测
    per-章重编 70 万条正则、98 秒（`re.compile` 占 86 秒）。按首字给人名建
    索引后，一段文本里只需按头衔找位置、再看后面是不是某个已知人名。
    语义与逐对 `b(?:的)?n` 的正则搜索一致：**每段每对只计一次**，取该对
    在本段里的首次命中；首见位置前挂着定语就不计这一对。
    """
    # 已知人名里混着裸头衔（名册有时把「大祭司」也收进来）时必须剔掉：
    # 「精灵大祭司」是「精灵族的大祭司」，不是「精灵」这个人叫大祭司。
    known = [_clean(n) for n in known_names if n and not _bare_ident(n)]
    bare = [_clean(b) for b in (bare_titles or []) if b]
    if not known or not bare:
        return []
    by_first = {}
    for n in known:
        by_first.setdefault(n[0], []).append(n)
    # 定语修饰过的写法不是这个裸头衔本身：「半精灵卡米尔」不能让「精灵」
    # 整条都并到卡米尔身上（另一个人可能是高等精灵）。
    mod_pfx = ("半", "木", "高", "暗", "血", "银", "黑", "红", "绿", "金",
               "大", "小", "老", "女", "男", "众")
    found = {}
    for p in (paras or []):
        if (p.get("kind") or "") not in ("narration", "mixed"):
            continue
        tx = p.get("clean") or p.get("text") or ""
        if not tx:
            continue
        line = p.get("line")
        done = set()              # 本段已裁决过的对：后面的命中不再计
        for b in bare:
            i = tx.find(b)
            while i >= 0:
                j = i + len(b)
                if j < len(tx) and tx[j] == "的":
                    j += 1
                for n in by_first.get(tx[j] if j < len(tx) else "", ()):
                    if n == b or not tx.startswith(n, j):
                        continue
                    k = (b, n)
                    if k in done:          # 本段首次命中已计（或已弃）
                        continue
                    done.add(k)
                    if i > 0 and tx[i - 1] in mod_pfx:
                        continue           # 前面还挂着定语，不是裸头衔
                    if k not in found:
                        found[k] = [0, line,
                                    tx[max(0, i - 6):j + len(n) + 8]]
                    found[k][0] += 1
                i = tx.find(b, i + 1)
    return [(b, n, v[0], v[1], v[2]) for (b, n), v in found.items()
            if v[0] >= min_hits]


def _pair_of(c):
    """一条「头衔+人名」claim → (裸头衔, 人名)。两种形状都认：

    - `titled_claims()` 产出的 5 元组 (裸头衔, 人名, 命中数, 行号, 片段)
    - `build()` 报告里的 dict（还多一个 chapter）
    只读报告用的是 dict；两两比对函数只能挑出前两项，多一个字段就解包失败
    （255 章全量第一次跑到这里就崩了）。
    """
    if isinstance(c, dict):
        return c.get("bare") or "", c.get("name") or ""
    return c[0], c[1]


def unique_titled(claims):
    """只留「一个裸头衔在全书只指一个人」的对——这才是可以自动合并的白名单。

    实测大灾变：「法师」同时指 德亚/艾维斯/伊尔文/阿道夫/梅薇丝，「教宗」
    同时指 柯尔卡迪二世/格莉丝塔芙，「银龙」同时指 亚摩斯/伊格妮丝。
    这些头衔是类名，把整条并进其中任何一个人都会把别人的台词带走。
    多义头衔保留在报告里供人工裁定，但不进拟合并清单。

    同一对在报告里有很多条（一处命中一条），这里按 (头衔, 人名) 去重，
    只留命中数最高的一条——拟合并清单是按「谁并进谁」列的，不是按出现处。
    """
    am, best = {}, {}
    for c in claims:
        b, n = _pair_of(c)
        am.setdefault(b, set()).add(n)
        hit = c.get("hits") if isinstance(c, dict) else c[2]
        k = (b, n)
        if k not in best or (hit or 0) > (best[k][0] or 0):
            best[k] = (hit, c)
    return [best[(b, n)][1] for b in am if len(am[b]) == 1
            for n in sorted(am[b])]


def ambiguous_titled(claims):
    """一个裸头衔指向**多个人**时的明细，供人工裁定。

    必须按**不同人名**去重：报告里一条 claim 是一处命中（「魔女梅薇丝」在
    第 130～212 章各记一条，十几条全是同一个人）。按条目数判「多义」会把
    唯一的「魔女＝梅薇丝」也判成多义，和 `unique_titled` 的白名单自相矛盾
    （255 章全量实测：管家→凯尔特 两条、魔女→梅薇丝 十几条，都只有一个人）。
    """
    am = {}
    for c in claims:
        b, n = _pair_of(c)
        if isinstance(c, dict):
            hit, line, snip = c.get("hits"), c.get("line"), c.get("snippet")
        else:
            hit, line, snip = c[2], c[3], c[4]
        slot = am.setdefault(b, {})
        cur = slot.get(n)
        if cur is None or (hit or 0) > (cur["hits"] or 0):
            slot[n] = {"name": n, "hits": hit, "line": line, "snippet": snip}
    return [{"bare": b, "names": sorted(v.values(),
                                        key=lambda x: -(x["hits"] or 0))}
            for b, v in am.items() if len(v) > 1]


def _short(n):
    """姓名简称：德亚.卡文迪许 → 德亚。原文多数时候只写名。"""
    for sep in (".", "·", "•"):
        if sep in (n or ""):
            head = n.split(sep)[0]
            return head if len(head) >= 2 else n
    return n


_CLAUSE = re.compile(r"[，,。！？；：\s]+")
_SAY = re.compile(r"道|说|问|答|喊|叫|笑道|冷笑|开口|低语|喃喃|冷哼|怒吼|沉声|"
                  r"轻声道|出声|补充|解释|自语")


def speaker_subject(act, names):
    """引导语里「谁在说话」：只看说话动词所在那一小句的主语。

    「德亚认真的聆听着，只听拉弥娅道：」——整句里第一个出现的人名是德亚，
    但说话的是拉弥娅。取全句第一个名字就会把两个人的台词对调（12-04 实测
    第 244 章、第 231 章都是这么错的）。所以：
      ① 找到最后一个说话动词；
      ② 在它所在的小句里取主语；那一句没有主语，就往回找最近一个有小句主语的；
      ③ 一句都没有，才退回整句的第一个名字。
    """
    t = _clean(act)
    if not t:
        return ""
    cls = [c for c in _CLAUSE.split(t) if c]
    if not cls:
        return ""
    vi = None
    for i, c in enumerate(cls):
        if _SAY.search(c):
            vi = i
    order = list(range(vi, -1, -1)) if vi is not None else list(range(len(cls)))
    order += [i for i in range(len(cls)) if i not in order]
    for i in order:
        c = cls[i]
        # 只认出现在小句开头附近的人名：句中的名字多是宾语（「用手指着德亚」），
        # 拿它当主语会把两个人的台词对调。开头没有名字就继续看描写/身份。
        for h in named_in(c, names):
            if c.find(h) <= 4 or c.find(_short(h)) <= 4:
                return h
        ph = intro_phrases(c)
        if ph:
            return ph[0]
        sp = subject_phrase(c)
        if sp:
            return sp
    for c in cls:
        hit = named_in(c, names)
        if hit:
            return hit[0]
    return ""


def named_in(text, names):
    """原句里出现的已知真名（长的优先，避免「亚伯」抢「亚伯.杜瓦尔」）。

    同时认简称：原文写「德亚」的地方不会写全名「德亚.卡文迪许」，只比全名
    等于永远认不出主角——第 19 章的视角人物因此判空，内心独白全落到别人身上。
    """
    t = text or ""
    hit = [n for n in names if n and (n in t or _short(n) in t)]
    hit.sort(key=len, reverse=True)
    out = []
    for n in hit:
        if any(n in o and n != o for o in out):
            continue
        out.append(n)
    return out


# ---------------------------------------------------------------- 逐章解析

class ChapterScan(object):
    """一章的前向扫描：给出每句对白落在台账哪一条上。"""

    def __init__(self, ledger, title, names, muted=None):
        self.L = ledger
        self.title = title
        self.names = list(names or [])
        self.muted = set(muted or ())
        self.focus = []          # 焦点栈：最近出场的主体，栈顶最新
        self.by_line = {}        # line -> {"entry": Entry, "conf": 确定/推断, "ev": str}
        self.last = None         # 本章最近一个确定的说话人
        self.pov = None          # 本章视角人物：叙述里出现最多的名字

    # -- 焦点 -------------------------------------------------------
    def _push(self, e):
        if e is None:
            return
        self.focus = [x for x in self.focus if x is not e]
        self.focus.append(e)

    def _from_focus(self, want_cls="", want_head="", include_bare=False):
        for e in reversed(self.focus):
            e = self.L.alive(e)
            # 裸头衔（魔女/大王子/守卫）不是一个人，焦点永远不该落在它身上。
            # 唯一的例外是判假扮：要认出「黑袍人说自己叫德亚」，就得看一眼
            # 这个裸头衔本身——它不是一个人，恰恰是假扮的标记。
            if _bare_ident(e.display()) and not include_bare:
                continue
            if want_cls and e.cls and e.cls != want_cls:
                continue
            if want_head and e.desc and not e.desc.endswith(want_head) and \
                    not any(s.endswith(want_head) for s in e.surf):
                continue
            return e
        return None

    # -- 指称 → 条目 ------------------------------------------------
    def resolve(self, phrase, line, allow_new=True):
        """把一个指称落到台账条目上。返回 (entry, conf, why)。"""
        p = _clean(phrase)
        if not p:
            return None, "", ""
        # ① 真名
        if p in self.names:
            e = self.L.find_surface(p) or self.L.new(p, line)
            e.add_surface(p)
            self.L.rename(e, p)
            return self.L.alive(e), "确定", "原文名字"
        # ② 同名（以前记过的同一个指称）
        e = self.L.find_surface(p)
        if e is not None:
            return e, "确定", "同一指称"
        # ③ 可区分特征重合：银发少女 / 身穿暗月教服的女子
        # 只按 distinct（发色/标记/衣着）合并；类属词重合不算同人。
        feats = _distinct_feats(p)
        if feats:
            e = self.L.find_feats(feats, _cls_of(p))
            if e is not None and (feats & e.distinct):
                e.add_surface(p)
                return e, "确定", "特征相同（%s）" % "、".join(sorted(feats & e.distinct))
        # ④ 身份词：只在**唯一候选**、且这个称呼本身不是裸头衔时成立。
        #    「司祭少年」可以；裸「魔女」有四个，绝不并。
        ident = _ident_of(p)
        if ident and not _bare_ident(p):
            cand = [x for x in self.L.entries
                    if self.L.alive(x) is x and not _bare_ident(x.display())
                    and ident in (x.surf | x.feats)]
            if len(cand) == 1:
                e = cand[0]
                e.add_surface(p)
                return e, "确定", "身份相同（%s）" % ident
        # ⑤ 裸指称/泛修饰：沿焦点回溯，只看性别相容的那条
        core, head = _head(p)
        if head:
            e = self._from_focus(_cls_of(p), head)
            if e is not None:
                e.add_surface(p)
                return e, "推断", "沿焦点（%s）" % head
            e = self._from_focus("", head)
            if e is not None:
                e.add_surface(p)
                return e, "推断", "沿同类焦点（%s）" % head
        elif p in ("他", "她"):
            e = self._from_focus("男" if p == "他" else "女")
            if e is not None:
                return e, "推断", "代词"
        # 裸头衔不新立条目（即使 allow_new=True）：落龙套由调用方负责。
        if _bare_ident(p):
            return None, "", "裸头衔不成条"
        if not allow_new:
            return None, "", ""
        e = self.L.new(p, line)
        return e, "确定", "新出现的指称"

    # -- 段落 -------------------------------------------------------
    def scan(self, paras, blocks):
        # 视角人物：叙述里出现最多的名字。内心独白没有引导语，只能归他——
        # 「拉弥娅也是安安静静站在一旁」这种叙述提及不是视角转换（12-04：
        # 第 19 章三句内心独白被顺着焦点判给了拉弥娅）。
        cnt = {}
        for p in paras:
            if (p.get("kind") or "") not in ("narration", "mixed"):
                continue
            for nm in named_in(p.get("clean") or "", self.names):
                if nm not in self.muted:
                    cnt[nm] = cnt.get(nm, 0) + 1
        if cnt:
            self.pov = max(cnt.items(), key=lambda kv: kv[1])[0]
        self.rec = {}
        for _ln, _b in (blocks or {}).items():
            if isinstance(_b, dict) and _b.get("line") is not None:
                self.rec[_b["line"]] = _b
        for i, p in enumerate(paras):
            kind = p.get("kind") or ""
            line = p.get("line")
            if kind == "system":
                continue
            act = p.get("action_text") or ""
            text = p.get("clean") or p.get("text") or ""
            # 1) 叙述里的出场描写与新名字：更新焦点
            if kind == "narration":
                for nm in named_in(text, self.names):
                    e = self.L.find_surface(nm) or self.L.new(nm, line)
                    e.add_surface(nm)
                    self.L.rename(e, nm)
                    # 原文明写他这一段不说话（「拉弥娅…不发一言」）：在场，但不进
                    # 焦点——否则下一句的「少女」会被顺着焦点落到他身上（就是
                    # 12-04 第 19 章那处错标）。
                    if nm not in self.muted:
                        self._push(self.L.alive(e))
                for ph in intro_phrases(text):
                    e, _c, _w = self.resolve(ph, line)
                    if e is not None:
                        self._push(e)
                continue
            if kind not in TALK:
                continue
            if p.get("speech_kind") == "onomat":
                continue
            # 2) 说话行：先看引导语主语，再退回焦点
            if self._is_mute_line(act):
                continue
            # 台词里报了名字（「我是亚伯.杜瓦尔」「我叫X」）：这是这个人自己说的，
            # 排在一切推断之前，也算台账里最硬的一条证据。
            said = self_intro(p.get("speech_text") or "")
            if said:
                # 假扮：引导语写的是甲、台词自称乙，且甲乙都已有名有姓时，
                # 台词不能改记到乙名下——那会把两个人的台词对调（12-11 实测：
                # 任何人说「我是德亚」都被记成「本人自报姓名·确定」）。
                host = None
                subj0 = speaker_subject(act, self.names) if act else ""
                if subj0:
                    host, _c, _w = self.resolve(subj0, line, allow_new=False)
                if host is None and said in self.names:
                    # 没有引导语时，「谁在说」只能看焦点：上一段写「黑袍人…道」，
                    # 下一句「我叫德亚」——说话人仍是黑袍人。
                    host = self._from_focus(include_bare=True) or self.last
                host = self.L.alive(host) if host is not None else None
                # 降级条件：说话人已经有真名（且不是他自报的那个），或者说话人
                # 本身是裸头衔（黑袍人/大王子——这类称呼天底下不止一个，正好
                # 就是假扮。银发少年这类描述性指称不算，那句「我叫德亚」仍是自报）。
                if host is not None and (
                        _bare_ident(host.display()) or
                        (host.name and _clean(host.name) != _clean(said))):
                    host.add_surface(said)   # 乙这名字确实出现在这句里
                    self.by_line[line] = {"entry": host, "conf": "推断",
                                          "ev": "自称（存疑：原文另有指称）",
                                          "subj": subj0, "act": act,
                                          "claimed": said}
                    host.lines += 1
                    self.last = host
                    self._push(host)
                    continue
                e = self.L.find_surface(said) or self.L.new(said, line)
                e.add_surface(said)
                self.L.rename(e, said)
                self.by_line[line] = {"entry": self.L.alive(e), "conf": "确定",
                                      "ev": "本人自报姓名", "subj": said}
                self.last = self.L.alive(e)
                self.by_line[line]["entry"].lines += 1
                self._push(self.L.alive(e))
                continue
            # 「有着一头华丽银白色长发的少年，他并不生气…温和笑道：」——主语是
            # 一句出场描写，取不到紧凑指称；先按「颜色+毛发+人形名词」重组。
            subj = speaker_subject(act, self.names)
            ent, conf, why = None, "", ""
            if subj:
                ent, conf, why = self.resolve(subj, line)
            if ent is None:
                # 续行一定是上一句的说话人；纯对白是「谁在说」，没有引导语时
                # 只能认焦点；内心独白归视角人物。
                # 单引号包起来的是心里话（原文习惯）：归视角人物，不归焦点。
                # 「'两人都是神职人员……'」——这一段是德亚在想，顺着焦点会判给
                # 旁边站着的拉弥娅（12-04 第 19 章）。
                thought = _THOUGHT.match(text.lstrip()) or kind == "inner"
                if kind == "speech_cont":
                    ent, conf, why = self.last, "确定", "续上一句"
                elif thought and self.pov:
                    ent = self.L.find_surface(self.pov)
                    if ent is None:
                        ent = self.L.new(self.pov, line)
                        self.L.rename(ent, self.pov)
                    ent, conf, why = ent, "推断", "视角人物"
                if ent is None:
                    ent, conf, why = self._from_focus(), "推断", "焦点"
                if ent is None:
                    ent, conf, why = self.last, "推断", "上一说话人"
                if ent is None:
                    # 台账之外已经有人给过归属（规则/模型）：沿用，并登记进台账，
                    # 后面「续上一句」「同一个人」才接得上。
                    prev = str((self.rec.get(line) or {}).get("pred") or "")
                    if prev and prev != "未定":
                        ent, conf, why = self.resolve(prev, line)
                        conf, why = "推断", "沿用已有归属"
            if ent is None:
                continue
            ent = self.L.alive(ent)
            ent.lines += 1
            if self.title not in ent.chapters:
                ent.chapters.append(self.title)
            self.by_line[line] = {"entry": ent, "conf": conf, "ev": why,
                                  "subj": subj or "", "act": act}
            self.last = ent
            if self.muted and ent.name in self.muted:
                # 原文明写他这一段不发一言：不算他说的，撤掉
                ent.lines -= 1
                del self.by_line[line]
                continue
            self._push(ent)

    @staticmethod
    def _is_mute_line(act):
        return False


# ---------------------------------------------------------------- 对外

def build(result, data=None, log=None, apply_changes=False):
    """建台账。apply_changes=False 时**只读**：绝不改 pred/source/why/eid，
    只产出 report 供比对（写回开关 MIGAO_IDENTITY_APPLY 已删，调用方固定只读）。

    写回口径（apply_changes=True 时）：
      · 台账给「确定」→ 覆盖 pred（源：指代）；
      · 台账给「推断」且原本没归属 → 补上（源：指代推断）；
      · 台账给「推断」但原本有归属 → 保留原判，只记条目 id（合并时一起改）；
      · 台账也落不上的对白 → 标 lobby，由龙套汇总兜底。
    """
    chapters = (result or {}).get("chapters") or {}
    L = Ledger()
    stats = {"entries": 0, "filled": 0, "override": 0, "merged": 0,
             "unresolved": 0}
    report = {"bare_titles": [], "merges_proposed": [], "conflicts": [],
              "bad_aliases": [], "titled_upgrades": [], "ambiguous_titled": [],
              "lobby_pending": 0, "entries": 0}
    paras_by_title = {}
    if data is not None:
        for ch in data.get("chapters") or []:
            paras_by_title[ch.get("title")] = ch.get("paragraphs") or []
    # 全书已知人名与裸头衔：真人名常常到很后面才进 cast（梅薇丝第 40 章才出现），
    # 只按本章 cast 找「头衔+人名」会漏掉绝大多数对。
    all_known, all_bare = set(), set()
    for ch in chapters.values():
        for e in ch.get("cast") or []:
            n = e.get("name") or ""
            if not n or n == "系统":
                continue
            (all_bare if _bare_ident(n) else all_known).add(n)

    for title, ch in chapters.items():
        blocks = ch.get("blocks") or {}
        paras = paras_by_title.get(title) or _paras_from_blocks(blocks)
        names = [e.get("name") for e in (ch.get("cast") or []) if e.get("name")]
        # 身份词（司祭/魔女/伯爵）不是真名：它在叙述里到处都是，当名字用会把
        # 别人的对白吸过来（12-04 第 20 章整章被判给「司祭」）。
        names = [n for n in names if n not in ("系统",) and not _bare_ident(n)]
        scan = ChapterScan(L, title, names)
        # 上一章在场的人：本章继续在场（作者常整章只写「少年」）
        scan.scan(paras, blocks)
        # 「魔女梅薇丝」这种原文等同声明：是全书最硬的一条合并依据。
        # 只落 stats（报告），由 Task 8 的 report["titled_upgrades"] 带出去；
        # 真正合并留给阶段二白名单。
        for n in (e.get("name") for e in (ch.get("cast") or [])):
            if n and _bare_ident(n) and n not in report["bare_titles"]:
                report["bare_titles"].append(n)
        ups = stats.setdefault("titled_upgrades", [])
        for b0, n0, cnt0, ln0, snip0 in titled_claims(
                paras, (all_known | set(scan.names)),
                sorted(all_bare | {x for x in report["bare_titles"]})):
            ups.append({"bare": b0, "name": n0, "hits": cnt0, "line": ln0,
                        "snippet": snip0, "chapter": title})
            report["titled_upgrades"].append(
                {"bare": b0, "name": n0, "hits": cnt0, "line": ln0,
                 "snippet": snip0, "chapter": title})
        for ln, b in blocks.items():
            if not isinstance(b, dict):
                continue
            if b.get("kind") not in TALK:
                continue
            got = scan.by_line.get(b.get("line"))
            cur = str(b.get("pred") or "")
            cur = "" if cur in ("", "未定") else cur
            sug = str(b.get("suggest") or "")
            sug = "" if sug in ("", "未定") else sug
            if got is None:
                continue
            e = got["entry"]
            disp = e.display()
            if apply_changes:
                b["eid"] = e.id
                if got.get("claimed"):
                    b["claimed"] = got["claimed"]
            # 改写已有归属只有一种情况站得住：**引导语里写明了是谁，而原判那个人
            # 在这句引导语里根本没出现**。那是原文与判断直接矛盾，不是两个猜测
            # 对冲（第 19 章：「神秘的少女……笑着道」判给拉弥娅，可这一句里没有
            # 拉弥娅，而原文上一段刚写她「不发一言」）。
            # 反过来，只要原判的人在这句里出现过——哪怕只是宾语——就不动：那是
            # 有原文依据的判断，台账没有资格拿一个指代推断盖掉它。12-04 我上一版
            # 不分青红皂白地盖，把「只听拉弥娅道」判成了德亚，改了 1693 行。
            old_pick = cur or sug
            _act = got.get("act") or ""
            conflict = (bool(got.get("subj")) and got["conf"] == "确定"
                        and got.get("ev") in ("原文名字", "特征相同", "身份相同",
                                              "同一指称", "本人自报姓名")
                        and bool(old_pick) and old_pick not in ("未定", "系统")
                        and _clean(old_pick) not in _clean(_act)
                        and _short(_clean(old_pick)) not in _clean(_act))
            if conflict:
                # 只登记，不改。原文与判断矛盾时，谁对不是我一个人拍脑袋定的：
                # 记下这一行、原判、以及引导语里写的说话人，交给人确认。
                # 12-04 上一版就是在这里直接覆盖，一次改错 1693 行。
                c = {"picked": old_pick, "text_says": disp,
                     "ev": got["ev"], "act": _act[:80],
                     "chapter": title, "line": b.get("line")}
                stats["conflict"] = stats.get("conflict", 0) + 1
                report["conflicts"].append(c)
                if apply_changes:
                    b["conflict"] = dict(c)
            if not cur and not sug:
                # 只在**两个字段都空**时才补：模型已经给了建议的行，说明证据链
                # 还在，补上一句焦点推断只会把它盖掉（实测会改写 4500 行）。
                stats["filled"] += 1
                if apply_changes:
                    b["pred"] = disp
                    b["source"] = "指代"
                    b["why"] = got["ev"]
        # 最后一档：本章一句都没落上的纯对白（没有引导语、没有焦点），按本章
        # 场景立一条「哪儿 + 什么身份」的指称。宁可给他一个「神殿中的声音」，
        # 也不能让这一行在标注稿里变成没有前缀的裸段落——那是配音直接漏掉一句。
        _pool = _scene_entries(scan, paras, title, L)
        _prev = None
        _k = 0
        for ln, b in blocks.items():
            if not isinstance(b, dict) or b.get("kind") not in TALK:
                continue
            if b.get("source") == "拟声":
                continue
            p0 = str(b.get("pred") or "")
            s0 = str(b.get("suggest") or "")
            if p0 not in ("", "未定") or s0 not in ("", "未定"):
                continue
            if not _pool:
                # 没有场景指称：不改 pred，只标 lobby 交给龙套汇总（男/女）。
                # 身份层的职责是指认「是谁」，不是造名——「不明身份的声音」
                # 那种写法只是把「不知道」换了个说法。
                stats["lobby_pending"] = stats.get("lobby_pending", 0) + 1
                report["lobby_pending"] += 1
                if apply_changes:
                    b["lobby"] = True
                continue
            elif len(_pool) == 1:
                _scene = _pool[0]
            else:
                # 甲/乙/丙 轮着来，不要连续两句给同一条
                if _prev is not None:
                    _k = (_pool.index(_prev) + 1) % len(_pool) if _prev in _pool else _k
                _scene = _pool[_k % len(_pool)]
                _prev = _scene
            _scene.lines += 1
            if title not in _scene.chapters:
                _scene.chapters.append(title)
            stats["scene_fill"] = stats.get("scene_fill", 0) + 1
            if apply_changes:
                b["pred"] = _scene.display()
                b["source"] = "场景"
                b["why"] = ((b.get("why") or "") + "·场景指代").strip("·")
                b["eid"] = _scene.id
        # cast 补全：本章每个说话人都要在角色表里（只读模式不动 cast）
        if apply_changes:
            _sync_cast(ch, L, stats)
    stats["entries"] = len([e for e in L.entries if e.merged_into is None])
    stats["merged"] = L.merges
    report["entries"] = stats["entries"]
    # 拟合并对：只留「头衔在全书只指一个人」的对。多义头衔（法师→5 人、
    # 教宗→2 人、银龙→2 人）是类名，不能整条并进其中任何一个。
    report["merges_proposed"] = unique_titled(list(report["titled_upgrades"]))
    report["ambiguous_titled"] = ambiguous_titled(list(report["titled_upgrades"]))
    if log:
        log("身份台账：%d 人，合并 %d 处，补全 %d 行，改写 %d 行"
            % (stats["entries"], stats["merged"], stats["filled"],
               stats["override"]))
    return {"entries": [e.as_dict() for e in L.entries if e.merged_into is None],
            "stats": stats, "report": report}


_TITLE_HEAD = re.compile(r"^第[一二三四五六七八九十百零\d]+章\s*")
# 只认「看得出来是一群人/一支队伍」的名词。章名是作者给这一章起的名，
# 不是人物表：12-04 把「第一章 大命令术的使用规范」当成了人名，
# 造出「大命令术的使用规范成员甲」。
_TITLE_OK_RX = re.compile(r"(小队|众人|人们|士兵|卫兵|居民|村民|宾客|"
                          r"学徒们|少年们|少女们|人群|商队|船员|乘员)")


def _title_noun(title):
    """章名里的**人群**名词：「卫道者与暗杀小队」→「暗杀小队」。

    只在整章没有任何叙述、连地点都写不出来时启用。而且必须是人/队伍词——
    不是人群词的章名返回空串，由龙套兜底（返回值保持 str）。
    """
    t = _TITLE_HEAD.sub("", title or "")
    t = re.split(r"[：:，,。！？]", t)[0]
    parts = [x.strip() for x in re.split(r"[与和、]", t) if x.strip()]
    cand = (parts[-1] if parts else t).strip()
    return cand if _TITLE_OK_RX.search(cand) else ""


def _scene_entries(scan, paras, title, L, n=3):
    """本章的场景指称条目：「神殿」+「监视者」；写不出地点就用章名 + 甲乙丙。

    一串没有名字的纯对白（「队长，看到任务目标了。」「注意一下，不要失手了。」）
    是几个人在轮流说，不是一个人自言自语。给甲乙丙而不是全部塞给同一条，
    演员才能按行分人；同一条只会让整段变成一个人的台词。
    """
    if getattr(scan, "_scene_pool", None):
        return scan._scene_pool
    blob = " ".join((p.get("clean") or "") for p in (paras or [])
                    if (p.get("kind") or "") in ("narration", "mixed"))
    base = scene_desc(blob)
    pool = []
    if base:
        e = L.find_surface(base)
        pool.append(e or L.new(base, (paras[0].get("line") if paras else 0)))
    else:
        noun = _title_noun(title)
        if noun:
            for i in range(n):
                nm = noun + "成员" + "甲乙丙丁戊"[i]
                e = L.find_surface(nm)
                pool.append(e or L.new(nm, (paras[0].get("line") if paras else 0)))
    # 写不出地点、章名也不是人群词：不造名，交龙套兜底。
    # 「大命令术的使用规范成员甲」这种假角色名就是从这里长出来的。
    scan._scene_pool = pool
    return pool


def _paras_from_blocks(blocks):
    out = []
    for ln, b in sorted(blocks.items(), key=lambda kv: int(kv[0])):
        out.append({"line": b.get("line"), "kind": b.get("kind"),
                    "clean": b.get("text") or "", "action_text": "",
                    "speech_text": ""})
    return out


def _sync_cast(ch, L, stats):
    cast = ch.setdefault("cast", [])
    have = {e.get("name") for e in cast}
    for b in (ch.get("blocks") or {}).values():
        if not isinstance(b, dict) or b.get("eid") is None:
            continue
        e = L.entries[b["eid"] - 1] if 0 < b["eid"] <= len(L.entries) else None
        if e is None:
            continue
        e = L.alive(e)
        n = e.display()
        if n and n not in have:
            cast.append({"name": n, "cv": "", "gender": "", "desc": e.desc,
                         "lines": "", "level": "次要配角"})
            have.add(n)
            stats["cast_added"] = stats.get("cast_added", 0) + 1
