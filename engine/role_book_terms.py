#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""本书专属词表：扫描时自动建立，和通用词表分工。

用户 12-15 口径：
  「除了通用的词汇表，每本书在扫描的时候，也要建立本书专属通用词汇表，
    这样可以减少通用词汇表的数量，而且也更有适应性，例如"苏赛塔尼"这种
    专有名词。」
  「专有身份词和通用身份词往往有直接联系，比如你把精灵写入通用词汇表里面了，
    那在本书规则扫描的时候，就很容易把木精灵、半精灵、高等精灵等等也分辨出来，
    写入本书的专有身份词表。」
  「反复出现的专有名词，也是一样的；虽然不在通用词汇表里面，但在这本书里
    它反复地出现，规则马上就能扫描到，从而列出专有词汇表」

三层分工（越往下越窄，越窄越准）：
  ① 通用词表 role_terms.json   —— 跨书稳定、随书增长会很慢
  ② 本书词表 <项目>/本书术语.json —— 由通用词做模板 + 高频专名自动发现
  ③ 场景参与者                —— 由 ② 再收窄到「这个场景里真的在说话的人」

本模块只负责 ①② 之间的**发现与增补**，不参与判定。所有词条都可人工改。

结构（写在项目目录，跟项目走，不入公开仓库）：
    {
      "schema": "migao.book_terms/1",
      "source_sha": "…",              # 文本指纹：换了稿子要重扫
      "identity": ["木精灵", "半精灵", "高等精灵", …],   # 本书的类名/身份词
      "places":   ["苏赛塔尼", "英格鲁", "纳尔波", "艾布拉纳", …],  # 世界专名
      "people":   ["德亚", "梅薇丝", …],                  # 高频专名（多为角色）
      "checked":  {"木精灵": 1, …}    # 人工否决过的词，不再自动加回
    }
"""
import collections
import json
import os
import re

SCHEMA = "migao.book_terms/1"
FILENAME = "本书术语.json"

# 通用词表里的**类名词干**：拿它们做模板，在本书里找「X精灵 / 精灵X」这类
# 更具体的称呼。只认能当中心语的词（不是称号、不是敬称）。
_CLASS_STEMS = ("精灵", "矮人", "兽人", "龙", "人", "巫师", "法师", "骑士",
                "祭司", "主教", "女巫", "魔女", "圣女", "修士", "修女", "德鲁伊")

# 自动收「本书专名」的模板：这些后缀几乎只在世界设定里出现，不在人身上。
_PLACE_RX = re.compile(
    r"([一-龥]{2,6})(?:王国|帝国|公国|联邦|城邦|教会|教团|神殿|教廷|"
    r"王庭|首都|王都|帝都|大陆|山脉|雨林|森林|平原|海峡|海港|港口|议会)")
# 向左扩展时**必须截断**的字：虚词、量词、代词、介词、助动词、数词。
# 第一版忘了这一步，「就是苏赛塔尼」「一个半精灵」「七环的法师」全被当成词收进来了。
_CUT_CH = set("的了着和与或是在到向于对把将被这那都请让使给又也还才就"
              "却便已曾要想应该率带领算作为有从自若此每个位只些两三四五六"
              "七八九十一几多少众某各半全最更很太极不无未非而则经不"
              "，。；！？、\n\r：“”‘’《》【】（）()…·—－ \t　"
              # 位移动词/动作动词：它们常黏在专名前（「前往纳尔波」「灭掉苏赛塔尼」）
              "往去来攻打灭拿下来到进出逃跑冲赶返"
              # 常用虚词首字：挡住「虽然/恐怕/根据/甚至」这类
              "虽恐很据甚或如若因所并且但")
# 量词/数词开头的整段前缀（「一位」「三个」「九环的」）在扩展时整块切掉
_QUANT_HEAD = re.compile(
    r"(?:[一二三四五六七八九十百千万几两多每各半众某]|一|两)(?:位|个|只|名|群|条|头|环|级)?"
    r"(?:的|(?=[一-龥]{1,3}的))?$")
# 左扩展尾部的量词单字：剥掉它才能让「些高等精灵」变成「高等精灵」
_QUANT_TAIL = set("些个位只名群条头环级")


def _left_extend(blob, pos, back=4):
    """从 pos 向左取一个不带虚词的串，遇到 _CUT_CH 就停。返回 (串, 起点)。"""
    start = pos
    n = 0
    while start > 0 and n < back:
        ch = blob[start - 1]
        if ch in _CUT_CH:
            break
        start -= 1
        n += 1
    w = blob[start:pos]
    # 切完还要再刮掉残留在开头的量词（「一」+「位」已被 _CUT_CH 挡，但
    # 「九环」里的「九」不是 _CUT_CH，靠这条补）
    m = _QUANT_HEAD.search(w)
    if m:
        w = w[m.end():]
    return w, pos - len(w)


def _iter_text(paragraphs):
    for p in paragraphs or ():
        yield (p.get("clean") or p.get("text") or "")


def _blob(paragraphs):
    return "\n".join(_iter_text(paragraphs))


def _independent(blob, w, cnt, base):
    """这串是不是**独立成词**：它后面接别的汉字的次数远少于它自身出现的次数。

    「苏赛塔尼」510 处，而「是苏赛塔尼」「的苏赛塔尼」加起来只有几十处 →
    独立；「苏赛」几乎总是「苏赛塔尼」的前半截 → 不独立。
    base 是整数串频次表（用于取「w + 后继字」的频次）。
    """
    if not w or cnt < 3:
        return False
    ext = 0
    for ch in _HAN_CHARS:
        ext += base.get(w + ch, 0)
    return cnt >= 2 * ext and cnt > ext


_HAN_CHARS = "".join(chr(c) for c in range(0x4E00, 0x9FA6))



def discover(paragraphs, generic_identity, generic_group, min_places=3,
             min_people=30):
    """从一本书的正文里抽出本书词表（三张表）。

    paragraphs 是一章的段落列表；调用方通常传全书所有段落。
    generic_identity / generic_group 是通用词表，用来：
      · 做类名模板（「精灵」→ 找「木精灵/半精灵/高等精灵」）
      · 排除通用词本身（它们不该再进本书表）
    返回 {identity, places, people}。**不做判定**，只产出候选。
    """
    blob = _blob(paragraphs)
    known = set(generic_identity or ()) | set(generic_group or ())

    # ── ⓪ 先把全文的 2-4 字汉字串数一遍：后面三张表都靠它判「独立成词」 ──
    base = {}
    for m in re.finditer(r"[一-龥]{2,4}", blob):
        w = m.group(0)
        base[w] = base.get(w, 0) + 1

    # ── ① 以通用类名为模板，找本书特有的「限定词 + 类名」 ──────────────
    # 只向左扩展（类名本身是中心语，前面的限定词修饰它）：
    #   「木精灵」成立；「个精灵/些精灵」里的「个/些」是量词，要先剥掉。
    # 限定词只认 1-2 字：3 字以上几乎一定是「加西亚枢机主教」这种人名+头衔，
    # 进了表就会把真人当类名抹平（实测这是最大的脏源）。
    ids = {}
    for stem in _CLASS_STEMS:
        if stem not in known:
            continue
        for m in re.finditer(re.escape(stem), blob):
            pos = m.start()
            pre, _p0 = _left_extend(blob, pos, back=3)
            # 「那些高等精灵」左扩展会拿到「些高等」：连续剥掉尾部量词，
            # 剩下才是真正的限定词。不剥就永远凑不出「高等精灵」这个键。
            for _ in range(2):
                if pre and pre[-1] in _QUANT_TAIL:
                    pre = pre[:-1]
                else:
                    break
            if not pre or len(pre) > 2 or pre[0] in _CUT_CH:
                continue
            w = pre + stem
            # 后加限定只认「族」这类真正改变所指的词
            post = blob[pos + len(stem):pos + len(stem) + 1]
            w2 = stem + post if post == "族" else ""
            for cand in (w, w2):
                if not cand or cand in known or len(cand) > 6:
                    continue
                ids[cand] = ids.get(cand, 0) + 1
    identity = sorted(w for w in ids
                      if ids[w] >= 5
                      and _independent(blob, w, base.get(w, 0), base))

    # ── ② 世界专名：靠「专名 + 机构/地类后缀」的结构，并且左右都要切干净 ──
    # 判据是「这个候选后面**从不**接别的实词」：真专名「苏赛塔尼」后面只会接
    # 「的/王/联」，不会接「欲/觉」；而「知道」「以及」后面能接任何字，因此
    # 它们不成词。这条比词频更硬，是靠后缀结构反推出的。
    pl = {}
    for m in _PLACE_RX.finditer(blob):
        tail = m.group(1)
        cut = 0
        for k in range(len(tail)):
            if tail[k] in _CUT_CH:
                cut = k + 1
        w = tail[cut:]
        if len(w) < 2 or w in known:
            continue
        pl[w] = pl.get(w, 0) + 1
    # 地名发现（12-15 用户给的正解）：**后缀先行**，不是靠词频猜。
    #   「地名的发现和判断，其实应该先判断有没有跟着：王国、帝国、公国等等
    #    表示国家的名字先，只要有，那么基本可以判定这个词就是国名，
    #    然后再通过高频抽取…城市、区域也是同理…至少会出现一次标准名称标示
    #    它是国，还是省（行省、州等等），或者是城市、县郡等等行政划分，
    #    甚至一个国家的首都名字和国家名字一样，也很容易就能判定出来了」
    #
    # 落到实现上是三级漏斗：
    #   ① 锚定：<词> + 国家后缀，一次就够（「苏赛塔尼王国」出现在第 30 行）
    #   ② 扩展：已锚定的国名再带出它下辖的行政区（「苏赛塔尼首都艾布拉纳」）
    #   ③ 兜底：<词> + 行政区后缀出现 >=2 次，或 <词> + 地类后缀 >=3 次
    # 这样「苏赛塔尼」不需要靠 541 次的重复去猜，它一次「王国」就够了。
    places = sorted(_discover_places(blob, known, pl, min_places))

    # ── ③ 高频专名：反复出现且首尾都不是虚词的 2-4 字串 ───────────────
    # 只作为**人工复核清单**，不当角色名用（角色由 role_discover 负责）。
    pe = {}
    for m in re.finditer(r"[一-龥]{2,4}", blob):
        w = m.group(0)
        if w in known or w in places or w in identity:
            continue
        if w[0] in _CUT_CH or w[-1] in _CUT_CH:
            continue
        pe[w] = pe.get(w, 0) + 1
    # people 也是候选清单。只保留「后缀能接的人物动词/称谓」那一档：
    # 人名后面接的是「说/道/看/笑」这类固定的一小撮，地名后面是「王国/城」。
    people = sorted(w for w in pe
                    if pe[w] >= min_people
                    and _independent(blob, w, base.get(w, 0), base)
                    and _never_extends(blob, w, _PERSON_OK_HEAD, max_kinds=40))

    return {"identity": identity, "places": places, "people": people}


# 国家/政权后缀：见到就基本可断定是国名（用户原话「只要有，基本可以判定」）
_NATION_SUF = ("王国", "帝国", "公国", "联邦", "城邦", "王朝", "皇朝", "王国",
               "神国", "共和国", "自治领", "联合王国")
# 行政区后缀：行省/州/郡/府/道/领
_REGION_SUF = ("行省", "省", "州", "郡", "府", "道", "领", "领地", "总督区",
               "辖区", "自治区", "大区", "区")
# 城市后缀
_CITY_SUF = ("城", "市", "镇", "村", "港", "要塞", "城堡", "都城", "首都", "王都",
             "帝都", "首府", "主城")
# 地类后缀：山脉/森林/海域等自然地理
_GEO_SUF = ("山脉", "山", "峰", "岭", "森林", "雨林", "树林", "草原", "平原",
            "沙漠", "海峡", "海", "洋", "湖", "河", "江", "谷", "岛", "大陆",
            "洞窟", "洞穴", "秘境", "深渊")
# 机构后缀（和地名一样会干扰人名判定，一起收）
_ORG_SUF = ("教会", "教团", "教廷", "神殿", "圣殿", "议会", "议会", "兄弟会",
            "商会", "公会", "学派", "学院", "高塔", "塔", "骑士团", "佣兵团")
_ALL_SUF = set(_NATION_SUF) | set(_REGION_SUF) | set(_CITY_SUF) | \
    set(_GEO_SUF) | set(_ORG_SUF)


# 专名的字符类：**直接排除虚词**，这样正则捕获的串天然不含「的/在/是/这」。
# 第一版用 ([一-龥]{2,6}) 再事后切，结果「什么苏赛塔尼王国」被整串收进来，
# 切完变成「什么苏赛塔尼」——切错了方向。用负字符类从源头就没有这个问题。
_NC = "[^%s]" % "".join(re.escape(c) for c in sorted(_CUT_CH))


def _left_clean(blob, w, cap=600):
    """w 的左边界干净率：出现时前面是虚词/标点/行首的比例。

    这是**结构判据**，不认任何一本书的词。真专名的左侧是被句法约束的
    （「在苏赛塔尼」「前往纳尔波」），而「知道」「帮助」「以及」这类常用词
    可以出现在任何字后面（实测 61%/60%/46%），所以干净率明显偏低。
    苏赛塔尼 82%、纳尔波 87%、艾布拉纳 86% 都远高于常用词。
    """
    total = clean = 0
    pos = 0
    while total < cap:
        i = blob.find(w, pos)
        if i < 0:
            break
        total += 1
        if i == 0 or blob[i - 1] in _CUT_CH:
            clean += 1
        pos = i + len(w)
    return (clean / total) if total else 0.0


# 说话槽：名字 + 短状语 + 说话动词 + 冒号引号。**不允许跨标点**——放宽一档
# 就会把「教会的大主教这时说道」里的「教会」也算成说话人（实测）。
_SPEAK_RX = re.compile(
    r"^[^。！？\n，、：；]{0,8}"
    r"(?:说到|说道|说|问道|问|答道|答|喊道|喊|喝道|喝|吼道|吼|笑道|冷笑|"
    r"低声道|沉声道|轻声道|大声道|大叫|回答|吩咐|下令)"
    r"(?:着|道)?[：:]")


def _speaks(blob, w, cap=400):
    """w 有没有被当说话人用过（>=1 次就够——地名不会自己说话）。"""
    pos = 0
    total = 0
    while total < cap:
        i = blob.find(w, pos)
        if i < 0:
            break
        total += 1
        if _SPEAK_RX.match(blob[i + len(w):i + len(w) + 14]):
            return True
        pos = i + len(w)
    return False


def _discover_places(blob, known, struct_hits, min_hits=2):
    """三级漏斗抽地名。返回 set。struct_hits 是「<词>+后缀」结构命中的原始表。

    places 的唯一用途是**把地名从「疑似人名」里排掉**，所以精度优先：
    错收一个地名，代价是一个真人被排除（角色丢失，致命）；
    漏收一个地名，代价只是多一次无效判定。
    """
    out = set()

    def add(w, min_left=0.7):
        # 不做「砍字」：窗口里多出来的左字（「入利默里克」的「入」）不会冒充
        # 人名，而砍错会直接把真专名砍成残片（「苏赛塔尼」541 次 / 「赛塔尼」
        # 也是 541 次，频次分辨不了，实测砍成了「塔尼」）。多收一个废串的代价
        # 远小于错砍一个真地名，所以只靠下面四个闸门筛。
        #
        # 但**黏在左侧的动词/限定词必须剥干净**：6 字窗口是从后缀往前数的，
        # 「杀死晨曦王国」「我们帝国」都会连动词一起进候选。
        # 注意频次闸门用的是**剥之前的原串**：剥完变成「帝国」579 次是通用
        # 后缀的次数，不是这个词的次数，「我们帝国」全文只出现 1 次。
        if not w or blob.count(w) < 3:
            return
        w = _strip_head(w)
        if not w or len(w) < 2 or len(w) > 6 or w in known:
            return
        # 剥完只剩后缀本身（「王国」「帝国」「联邦」）——它是构词成分不是地名
        if w in _ALL_SUF:
            return
        if w[0] in _CUT_CH or w[-1] in _CUT_CH:
            return
        if _left_clean(blob, w) < 0.7:
            return
        if not _independent(blob, w, blob.count(w), struct_hits):
            return
        # **地名不会自己说话**：这个词只要在「X 道：“…”」的说话槽里出现过一次，
        # 它就至少还兼着人名，绝不能进排除表。实测苏赛塔尼既是国名，也是第
        # 90-92 章那个率军攻城的角色本人（真值 22 段标的就是他）。
        if _speaks(blob, w):
            return
        out.add(w)

    # ① 锚定：国家后缀命中即可（用户给的第一条判据）。
    #    但**标示必须真的贴在名字上**：要求「名字+后缀」这整条结构在全文
    #    出现 >=2 次。「苏赛塔尼王国」32 次是真国名；「我们帝国」「其他人类
    #    联邦」全文 1 次，那只是窗口从句子中间切出来的片段（实测）。
    for suf in _NATION_SUF:
        for m in re.finditer("(%s{2,6})" % _NC + re.escape(suf), blob):
            g = m.group(1)
            if blob.count(g + suf) >= 2:
                add(g)

    # ② 扩展：国名带出的下辖地名（「苏赛塔尼首都艾布拉纳」）。
    #    **同时收「国名+后缀」这条完整结构本身**：否则「纳尔波帝国」只收进
    #    「纳尔波」，而正文里大量写法是「纳尔波帝国的」。完整名也要作为地名
    #    排除，不然当人称时会误判。
    nations = set(out)
    for nat in nations:
        for suf in _NATION_SUF + _REGION_SUF:
            full = nat + suf
            # 这里必须走同一套闸门：直接 out.add(full) 会让「我们帝国」
            # （「我们」+「帝国」，全文 1 次）绕过频次检查混进来。
            if blob.count(full) >= 3 and _left_clean(blob, full) >= 0.7:
                out.add(full)
        for suf in ("首都", "王都", "帝都", "首府", "主城", "行省", "领地", "省"):
            # 「<国><行政区后缀><地名>」：右边那截才是下辖地名
            for m in re.finditer(re.escape(nat) + re.escape(suf)
                                 + "(%s{2,5})" % _NC, blob):
                add(m.group(1))

    # ③ 兜底：行政区/城市/地类/机构后缀。这些后缀不唯一（一城可能叫「城」也可能
    #   叫「市」），所以按用户说的「至少出现一次标准名称标示」：结构命中 >=2 次，
    #   且该词在全文重复 >=3 次。
    #   另外再剥一次**左侧的动词/虚词残留**：正则的负字符类能挡住单字，但
    #   「前往纳尔波」这种两字动词需要事后剪：候选的每个「后缀位置」都要求
    #   它整串能独立成词（_independent 已做），这里只补前缀剪短。
    for suf, need in ((("|".join(_REGION_SUF)), 2),
                      (("|".join(_CITY_SUF)), 2),
                      (("|".join(_GEO_SUF)), 3),
                      (("|".join(_ORG_SUF)), 3)):
        for m in re.finditer("(%s{2,6})(?:" % _NC + suf + ")", blob):
            cand = m.group(1)
            prefer = [_strip_verb_head(cand)]
            for c in prefer + [cand]:
                if c and struct_hits.get(c, 0) >= need and blob.count(c) >= 3:
                    add(c)
                    break
    return out


# 常黏在专名前的两字动词/介词短语（「前往/来到/攻打/拿下/逃亡」）
_VERB_HEAD = ("前往", "来到", "回到", "又来", "赶往", "前往", "攻打", "进攻",
              "拿下", "灭掉", "摧毁", "消灭", "支援", "投靠", "帮助", "借用",
              "掌控", "保住", "继承", "返回", "逃亡", "支援", "前往", "进入",
              "离开", "前往", "前往", "直通", "位于", "靠近", "抵达", "占领",
              "覆灭", "颠覆", "背叛", "支持", "协助", "帮助", "还是", "虽然",
              "恐怕", "毕竟", "根据", "甚至", "以及", "而且", "但是", "不过")


def _strip_verb_head(w):
    """把「前往纳尔波」剪成「纳尔波」：从前缀动词表里逐个剥。"""
    w = w or ""
    for v in _VERB_HEAD:
        if w.startswith(v) and len(w) > len(v) + 1:
            w = w[len(v):]
            break
    return w


# 「整座/全部/所有/这个」这类**限定前缀**（量词、指示代词、范围词），
# 6 字窗口会把它们一起吞进来：「整座苏赛塔尼」「我们帝国」。实测这十几条
# 全是这种黏连产物，真正的地名（苏赛塔尼/纳尔波/艾布拉纳/英格鲁）一条不沾。
_LIMIT_HEAD = re.compile(
    r"^(?:整个|整座|全部|所有|每个|这个|那个|那些|这些|我们|你们|他们|她们|"
    r"它们|咱们|自己|其他|别的|别人|任何|某个|某些|一些|许多|大量|少量|无数|"
    r"可以|能够|可能|需要|必须|应该|想要|打算|试图|准备|决定|"
    r"借用|掌控|执掌|符合|躲避|颠覆|征服|统治|统治着|占领|攻打|进攻|投靠|"
    r"效忠|勾结|背叛|毁灭|拯救|救助|保卫|守护|逃离|离开|返回|抵达|前往|"
    r"来到|进入|路过|经过|穿过|属于|以及|或者|还是|但是|不过|而且|所以|"
    r"因为|如果|虽然|即使|尽管|无论|终于|突然|立刻|马上)")


def _strip_head(w):
    """剥掉左侧的限定/动词前缀，剥到剥不动为止。"""
    w = w or ""
    for _ in range(3):
        m = _LIMIT_HEAD.match(w)
        if not m or len(w) <= m.end() + 1:
            break
        w = w[m.end():]
    return w


# 「后面接的东西是有限的」：真专名的右侧边界稳定——它后面只会接虚词，或者
# 接一组固定的名词后缀（王国/帝国/教会…）。常用词「知道」「以及」则能接任何字。
_NEVER_OK = set("的了着和与或是在到向于对把将被这那都请让使给又也还才就"
                "，。；！？、\n\r：“”‘’《》【】（）()…·—－ \t")
# 专名后面允许出现的实词起始字（后缀词表的首字）。这是**通用**的一组
# 「机构/地类」首字，不绑定任何一本书。
_PLACE_OK_HEAD = set("王帝公联城教神殿廷主公首都大山脉雨林森平海港议"
                     "国族领区州府县镇村岛陆漠原谷洞塔庭堡宫楼街巷场")
# 人物专名后面允许的：称谓/动词/助词，或直接标点
_PERSON_OK_HEAD = set("说笑问答道看听走站坐想喊叫点摇皱抬转沉默低声轻声"
                      "冷沉惊冷微淡漠淡然的了着和与是在到向对把将被这那"
                      "大先祖老小男女们地得之")


def _never_extends(blob, w, ok_head, cap=4000, max_kinds=10, ratio=0.35):
    """w 的右侧边界是否稳定：后继字**种类**少，且绝大多数落在放行集里。

    第一版要求「后继字必须是虚词」，把「苏赛塔尼王国」「苏赛塔尼首都」也否了。
    改为看**多样性**：真专名「苏赛塔尼」541 处只有 20 来种后继字（的/王/，/第/
    和/教…），而常用词「知道」能接几十种且很少有集中项。判据：
      · 后继字种类 <= max_kinds；
      · 落在 ok_head ∪ 虚词 的比例 >= ratio。
    这两条都是**结构**判据，不认任何一本书的词。
    """
    if not w:
        return False
    kinds = collections.Counter()
    pos = 0
    total = 0
    while total < cap:
        i = blob.find(w, pos)
        if i < 0:
            break
        nxt = blob[i + len(w):i + len(w) + 1]
        if nxt:
            kinds[nxt] += 1
            total += 1
        pos = i + len(w)
    if total < 3:
        return False
    if len(kinds) > max_kinds:
        return False
    ok = sum(c for ch, c in kinds.items()
             if ch in _NEVER_OK or ch in ok_head)
    return ok >= ratio * total


def path_for(project_dir):
    """项目目录 → 本书词表路径。没给目录时返回空串（调用方跳过）。"""
    if not project_dir:
        return ""
    if os.path.isdir(project_dir):
        return os.path.join(project_dir, FILENAME)
    d = os.path.dirname(project_dir)
    return os.path.join(d, FILENAME) if d else ""


def load(project_dir):
    """读本书词表；不存在/坏掉返回空表（绝不因它中断判定链路）。"""
    p = path_for(project_dir)
    if not p or not os.path.exists(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def save(project_dir, book, source_sha=""):
    """写本书词表。人工否决过的词（checked 里标 0）不会被自动加回。"""
    p = path_for(project_dir)
    if not p or not isinstance(book, dict):
        return False
    old = load(project_dir)
    denied = set(w for w, v in (old.get("checked") or {}).items() if not v)
    out = {"schema": SCHEMA, "source_sha": source_sha or old.get("source_sha", "")}
    for k in ("identity", "places", "people"):
        vals = [w for w in (book.get(k) or ()) if w and w not in denied]
        out[k] = sorted(set(vals))
    out["checked"] = old.get("checked") or {}
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        return True
    except OSError:
        return False


def source_sha(paragraphs):
    """正文指纹：换了稿子（哪怕只改一段）就要重扫本书词表。"""
    import hashlib
    h = hashlib.sha1()
    for t in _iter_text(paragraphs):
        h.update(t.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def ensure(project_dir, paragraphs, generic_identity, generic_group):
    """拿到本书词表：已存在且正文没变就复用，否则扫一遍并落盘。

    绝不抛异常、绝不中断判定链：任何一步失败都退回空表/旧表。
    """
    if not project_dir:
        return {}
    old = load(project_dir)
    try:
        sha = source_sha(paragraphs)
    except Exception:
        return old
    if old and old.get("source_sha") == sha and old.get("identity") is not None:
        return old
    try:
        book = discover(paragraphs, generic_identity, generic_group)
    except Exception:
        return old
    book["source_sha"] = sha
    try:
        save(project_dir, book, source_sha=sha)
    except Exception:
        pass
    return book


def as_identity(project_dir):
    """本书的类名词集合：判定层拿它和通用词表并起来用。"""
    return set(load(project_dir).get("identity") or ())


def as_places(project_dir):
    """本书的世界专名：用于把地名从「疑似人名」里排除。"""
    return set(load(project_dir).get("places") or ())
