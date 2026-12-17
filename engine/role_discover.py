#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""角色发现：从没有【角色-性别】前缀的原稿里找出「这本书有哪些人」。

为什么需要这一层：说话人判定（role_rules）要求传入名字表，而名字表原本来自
改稿里的【角色-性别】前缀。用户从零拿一份 txt 建项目时没有这个前缀，
整本书会判成 0 章、界面全空——角色划分等于没做。

这里只用**可复核的句法证据**发现名字，不猜：
  1) 系统面板【姓名：X】/【角色：X】/【名字：X】——最可靠，通常是主角；
  2) 叙述里的「X低声说 / 笑道 / 问道 / 喊道…」——说话人；
  3) 「X：“…”」——引导语带冒号引号；
  4) 西幻全名「德亚.卡文迪许」归一化到第一段。

发现结果只是**候选**：写进章节角色表、供页面下拉选择与规则层判主语；
最终由用户在「角色标注」页确认。纯标准库，不读写文件。
"""
import re

import role_rules as RR

NAME_CHARS = r"[\u4e00-\u9fa5A-Za-z·\.]"

# 长动词优先，避免「笑道」被「笑」截断
_V_LONG = "|".join(sorted(RR.SPEECH_VERB.split("|"), key=len, reverse=True))
_P_VERB = re.compile("(?:" + _V_LONG + ")")
# 冒号引语。叙述部分（action_text）里的对白已被剥掉引号，所以还要认
# 「以冒号收尾」的形式：「卡米尔：」——不带引号也是引导语。
_P_COLON = re.compile(r"[：:]\s*[“\"]|[：:][ 　]*$")
# 系统面板（【姓名：德亚.卡文迪许】）
_P_PANEL = re.compile(r"【\s*(?:姓名|角色|名字)\s*[：:]\s*([^】]{1,24})】")
# 整段就是一个系统块：系统对白没有双引号，只能靠【】认出来
_P_SYS_BLOCK = re.compile(r"(?:【[^】]*】)+")
# 系统声部语汇：带这些词才像「系统在说话」，
# 否则【姓名：X】这类角色面板会被误算成系统声部。
_SYS_HINT = re.compile(
    r"(系统|提示|叮|任务|奖励|警告|面板|等级|技能|获得|属性|成就|签到|商店|"
    r"解锁|恭喜|选择|消耗|剩余|进度|权限|检测到|已记录)")

# 片段边界：回退取名字时遇到这些就停
_BOUND = set("，。；！？：、 　“”\"'（）()《》\n\t")
_BOUND_OR = re.compile(r"[，。；！？：、 　“”\"'（）()《》\n\t]")

# 虚词：名字片段在这里切开，只取最后一段（「一旁的卡米尔」→「卡米尔」）
_CUT = re.compile(r"[的了着在和与对向被把给让使而却便就也都又还只才正刚已曾将从往朝跟同替为因但可是有没不]")
_CUT_CHARS = set(_CUT.pattern[1:-1])

# 受话介词 + 短名：片段以这种尾巴结尾时，抽到的是听话的人，不是说话的人。
_ADDR_TAIL = re.compile(
    r"(?:对着|冲着|朝着|面向|向着|朝向|对|向|朝|冲|和|跟|与|给)"
    r"[^，。；！？：、\s]{2,8}$")

# 名字后面的状语（「德亚低声说」「卡米尔冷冷的道」）
_ADV_TAIL = re.compile(
    r"(?:低声|高声|沉声|轻声|冷声|大声|小声|柔声|厉声|嘶声|冷笑|苦笑|嗤笑|讥笑|"
    r"微笑|怒|冷|淡淡|平静|缓缓|慢慢|忽然|突然|连忙|急忙|赶紧|点头|摇头|叹气|"
    r"沉声|低声|轻声|又|才|便|就|也|都|还|则|地|的|"
    r"腹诽|暗道|心道|想道|嘀咕|嘟囔|喃喃|补充|解释|提醒|警告|反问|追问|回应|回答|开口|出声|"
    r"认真|恭敬|慌忙|惊讶|低语|直言|气急败坏|更准确|微|沉|淡|"
    # 身体动作 + 「道」：「他夸张的以手抚胸，鞠躬道」——逗号把主语切掉，
    # 片段只剩动作词。尾字黑名单挡不住「鞠躬/欠身」这类，在这里剥。
    r"鞠躬|欠身|行礼|拱手|抱拳|作揖|俯身|直身|侧身|转身|起身|屈膝|抚胸|掩唇|"
    r"捂嘴|颔首|垂眸|垂首|咧嘴|挑眉|眯眼|"
    # 「马超妈妈连声问道」：状语插在称谓和动词之间。这类词尾字是「声」，
    # 不剥掉就会被 `_BAD_TAIL` 当成坏尾巴把整条丢掉——实测一个人 28 次
    # 引导语只认到 1 次。
    r"连声|齐声|同声|异口同声|出声|"
    # 「黄瑜好奇问道」：情绪状语插在名字和动词之间，同上。
    r"好奇|疑惑|纳闷|迟疑|犹豫|不解)+$")
# 叠字状语：「德亚轻轻的拍了拍」→ 剥到「德亚轻轻」，「轻轻」不在上面的表里。
# 中文的 AA 式状语是开放集合（轻轻、慢慢、缓缓、静静、悄悄、匆匆、深深…），
# 逐个列举永远漏，用结构认：**片段尾部是一个 2 字叠词**（前字 == 后字），
# 且剥掉后仍剩 >=2 字。这条只对「名字+叠词状语」生效，真名极少叠字
# （「婷婷」「倩倩」这类叠字小名会误伤，但那种名字在引导语里出现时，
# 名字后面跟的是动词/标点，不会恰好以叠词收尾——收尾的都是状语）。
_ADV_AA = re.compile(r"([一-龥])\1$")
# 片段尾部可能粘着说话动词（「卡米尔笑道：」在冒号处回退会连动词一起带上）
_VERB_TAIL = re.compile("(?:" + _V_LONG + ")$")

# ── 第二遍扫描用的边界 ──────────────────────────────────────────────
# 用户口径（11-26）：「某某角色做了一系列的动作之后才说话，隔得词句更长，也必须算」。
# 例：「刘明宇推开门走进屋子，把背包扔在沙发上，坐下来喘了口气，问道」——主语在
# 三十个字、三个动作之前。第一遍只回退 14 字且遇逗号就停，这类一律抽不出。
#
# 第二遍的边界分两种，不能混：
#   _SENT_STOP  窗口边界（找多远的名字）：句末标点、冒号、换行。
#               「：」也算——冒号后面是引语区，再往前的名字和后面的动词无关。
#   _CLAUSE     小句边界（名字算不算「小句开头」）：逗号也算，顿号不算
#               （「刘明宇、黄瑜一起说道」两者并列，取谁都不对，宁可放弃）。
_SENT_STOP = set("。！？；!?;…\n：:")
_CLAUSE = set("，。！？；：、 　\n\t“”\"'（）()《》")
# 窗口最长多少字：一句话写三百字的长句不多见，但真遇到就别再往前翻，
# 越远越可能是别人的动作。
_WIN = 80
# 小句切分：`_clause_name` 要往回找「有内容的小句」，逐个字符扫太慢。
_P_CLAUSE = re.compile(r"[，。！？；：、 　\n\t“”\"'（）()《》]")
# 动词所在小句以这些开头＝主语是代词。「刘明宇坐下，她说道」不能补成刘明宇。
_PRONOUN_HEAD = ("他们", "她们", "它们", "大家", "众人", "两人", "三人", "所有人",
                 "他", "她", "它", "我", "你", "您")

# 代词 / 身份 / 泛称：不是人名
_STOP = set("""
他 她 它 我 你 您 我们 你们 他们 她们 它们 大家 众人 有人 旁人 对方 自己
那人 这人 此人 两人 三人 所有人 每个人 一个人 男人 女人 老者 少女 少年 孩子
老头 老太太 中年人 年轻人 声音 目光 眼神 表情 心中 心里 脑海 身体 系统 面板
世界 时间 地方 东西 事情 问题 情况 时候 现在 刚才 突然 忽然 随即 接着 然后
于是 这时 此时 只见 只听 半晌 良久 片刻 一边 同时 因此 所以 但是 不过 而且
低声 沉声 冷声 轻声 大声 小声 笑道 苦笑 冷笑 问道 答道 说道 喊道 叫道
认真 恭敬 慌忙 惊讶 低语 直言 紧张 急切 感慨 高呼 冷静 无奈 颔首 沉吟
低呼 应该 如果 虽然 因为 所以 但是 不过 只是 而是 于是 然后 接着 同时
并且 或者 甚至 反而 居然 竟然 果然 当然 也许 大概 似乎 仿佛 好像 终于
任何 高兴 名字 下巴 愕然 断然 沉默 摇头 点头 皱眉 耸肩 苦笑 冷笑 微笑
严肃 镇定 迅速 沉稳 谨慎 温和 冷漠 疲惫 从容 淡然 郑重 犹豫 坚定 尴尬
凝重 惊恐 兴奋 调侃 叹息 惊呼 遗憾 自嘲 玩味 疑惑 嘲讽 愤怒 悲伤 惭愧
得意 轻蔑 鄙夷 赞许 好奇 焦急 烦躁 欣慰 惆怅 黯然 释然 坦然 欣然 漠然
准确 清楚 简单 唯一 无法 之所以 声音 话语 胸膛 魔法 打断 出言 连连 轻轻
任务 提示 警告 奖励 目标 说明 属性 技能 等级 公告 通知 要求 内容 进度
按照 依照 根据 原本 本来 俗话 听到 看到 想到 见到 第三 首先 最终
当即 旋即 随后 随后便 随后他 随后她 其实 比如 至于 值得一 一声 一声惨
一连 个人信息 抽奖次数 日常任务 车辆 马车行
立刻 立即 马上 直接 立马 快速 迅速 连忙 急忙 赶紧 纷纷 率先 第一时间
满脸 一脸 面带 露出 开玩 拿起 竖起拇指 连忙道谢 声音响起 嘴里面 脑袋
头发 手臂 手指 肩膀 身边 椅子 沙发 电话 手机 眼神 语气
安慰 汇报 能够 抱歉 想法 担忧 谦虚 诧异 怒吼 颤颤巍巍 劝解 开始 请求
恐怕 样子 温柔 爽朗 急促 慌张 用力 理智 果断 决定 承认 态度 惊骇 尖锐
愉悦 崩溃 痛苦 期待 哀求 嘶吼 熔岩 神话 武器 成员 姿态 问候 谦卑 真诚
试探 郑重其事 头疼 神色凝重 见此 犹豫片刻 沉默片刻 满脸笑容
咬牙 双眸 眼神 怒火 书籍 天空 黑板 电梯 墙壁 地面 窗外 门口
挑衅 面色狰狞 嘴角勾起 笑容满面 断定 关切 羞愧 高声呼 眼角含泪
弱弱 自信 确实 进化 看法 接起电话 眉头微皱 位置 称赞 回复 面露
集装箱 资料 竖起大拇指 连声道谢 红衣大褂 巡逻小队 作战频 下意识
妈妈 爸爸 母亲 父亲 奶奶 爷爷 外婆 外公 姥姥 姥爷 阿姨 叔叔 舅舅 姑姑
伯伯 婶婶 大娘 大爷 哥哥 姐姐 弟弟 妹妹 儿子 女儿 老婆 老公 丈夫 妻子
嫂子 姐夫 妹夫 儿媳 女婿 孙子 孙女 老爹 老娘 老妈 老爸
压抑 肯定 双方 摇晃 轻哼 招呼 斟酌 抱怨 躬身 蠕动 颔首 垂眸
紧接 如此 抬起 注视 直视 淡漠 讥讽 伴随 暗暗 身旁 凄厉 苟且
哈哈 四人 五六人 十来人 脸上带 而伴随 小队频 耳边 身影 尸体 玻璃
狰狞 撇嘴 恐惧 沙雕 女性 一直 的对
相互 五人 红点 投影 地图 酒杯 寂静 发言 轻柔 报告 惊异 苦恼
准备 稍稍 列车 后面 一切 很快 再次询 结果 祝贺 丧尸 挑战任务
闻言 点头 摇头 皱眉 冷笑 苦笑 惨笑 嗤笑 微笑 沉吟 打量 端详 环视 扫视
抿嘴 咬牙 叹气 拱手 抱拳 欠身 摆手 挥手 转身 起身 站起 走近 后退 低头
抬头 深吸 深吸一口气 沉默 顿了顿 顿了顿才 顿了 愣了 怔了 想了想 看了看

""".split())

# 称谓后缀：抽出来的是「德亚少爷」时去掉
# 通用身份 / 种族 / 职务名词：它们本身不是人名。
# 只有当名册里同时出现 >=2 个「以它结尾或开头」的更长称呼时，才判为泛称。
# 一本书里只有一个「国王」「教宗」时仍可当声部名（真值里也确实如此）——
# 这条按章生效，不写死某本书。
_GENERIC_TITLE = set("""
魔女 女巫 巫师 法师 牧师 祭司 骑士 士兵 战士 猎人 刺客 盗贼 商人 农夫
伯爵 公爵 侯爵 子爵 男爵 国王 女王 王后 王子 公主 教宗 主教 大主教 首相 大臣 将军
队长 团长 会长 船长 老板 酒保 管家 侍者 仆人 保镖 卫兵 狱卒 学徒 学生 弟子 老师
精灵 矮人 兽人 狗头人 哥布林 半精灵 木精灵 高等精灵 半龙人 龙巫妖 银龙 红龙 黑龙 金龙
少女 少年 女子 男子 妇人 老者 孩童 女神 神明 魔王 妖精 幽灵 亡灵 恶魔
""".split())


def generic_names(names):
    """名册里的泛称：X 与 >=2 个更具体的称呼共存（卡文迪许/奥斯丁/洛朗伯爵）。

    只在共存的那一章生效：别的书只有一个「魔女」时她是角色，不该被这条挡掉。

    本闸门在本库长期不触发（实测：魔女 132 章里 ≥2 为 0 章，国王/大主教/
    管家/银龙/大祭司/副官全为 0）。裸头衔的归宿改由 role_identity 的
    「头衔 + 已知人名」升级路径承担，这里逻辑不动。
    """
    ns = [n for n in (names or []) if n]
    out = set()
    for x in _GENERIC_TITLE:
        if x not in ns:
            continue
        vs = [n for n in ns if n != x and len(n) > len(x)
              and (n.endswith(x) or n.startswith(x))]
        if len(vs) >= 2:
            out.add(x)
    return out

_TITLE = re.compile(r"(少爷|小姐|大人|先生|女士|阁下|殿下|陛下|老师|师父|将军|队长|公主|王子)$")
# 敬称的**裸词形**：_TITLE 是正则，这里给 _has_title_head 用的可迭代版本。
_TITLE_CONST = ("少爷", "小姐", "大人", "先生", "女士", "阁下", "殿下", "陛下",
                "老师", "师父", "将军", "队长", "公主", "王子")

# ── 专名 + 封号 ────────────────────────────────────────────────────
# 「帕林子爵」「裴迪南大公」「卡文迪许伯爵」：中文里贵族一律带封号出场，
# 而且往往**从不单独露名字**——本书「帕林」25 处全部带着封号/职务。于是第一遍
# 回退 14 字时窗口里粘着「这时提醒」「弯了弯腰」「小心翼翼的」，按虚词切只剩
# 「弯腰」「这时」这类残体，人被整条丢掉；第二遍又只认已有名册（永不新增），
# 补不回来。结果是一个每逢朝会都开口的首相在角色表里根本不存在，身份词「首相」
# 也就无处可指——云端同样留空，因为候选池里没有这个人，模型只能弃权。
#
# 封号和敬称不同：`_TITLE` 里的「大人/陛下」是称呼，剥掉不影响指认；爵位/职务
# 是这个名字的一部分（角色表一直这么收：卡文迪许伯爵、哈德逊公爵、禁卫军团长）。
_PEER = ("大公|公爵|侯爵|伯爵|子爵|男爵|首相|大臣|将军|元帅|统领|执政官|议长|"
         "枢机主教|主教|大主教|教宗|族长|酋长|长老|军团长|团长")
_P_PEER_WORDS = tuple(_PEER.split("|"))
# _title_name 用的称号库：类名 + 职务 + 敬称。三者都是「可以独立占一个称呼位」
# 的词，所以「<称号><真名>」与「<真名><称号>」都能反过来抠出真名那一截。
_TITLE_BANK = tuple(sorted(set(list(_GENERIC_TITLE) + list(_P_PEER_WORDS)
                               + list(_TITLE_CONST)), key=len, reverse=True))
# \u4e13\u540d\u6bb5\u4e0d\u8bbe\u4e0a\u9650\uff1a\u300c\u5f17\u96f7\u5fb7\u91cc\u514b\u516c\u7235\u300d\u7684\u4e13\u540d\u662f 5 \u5b57\u3001\u300c\u52a0\u897f\u4e9a\u67a2\u673a\u4e3b\u6559\u300d\u7684\u4e13\u540d\u662f
# 3 \u5b57\uff0c\u539f\u6765\u5199\u6b7b {2,4} \u4f1a\u4ece\u7b2c 2 \u4e2a\u5b57\u8d77\u5339\u914d\uff0c\u62bd\u51fa\u6765\u662f\u300c\u96f7\u5fb7\u91cc\u514b\u516c\u7235\u300d\u300c\u897f\u4e9a\u67a2\u673a
# \u4e3b\u6559\u300d\u2014\u2014\u5934\u4e00\u4e2a\u5b57\u88ab\u5403\u6389\uff0c\u771f\u4eba\u6574\u6761\u4e22\u6389\u3002\u6539\u6210\u300c\u5c3d\u53ef\u80fd\u957f\u300d\uff0c\u5b9e\u9645\u53e3\u5f84\u4ea4\u7ed9\u4e0b\u9762
# \u7684\u5408\u6cd5\u6027\u6821\u9a8c\uff08\u4e13\u540d 2-4 \u5b57\u3001\u5c3e\u5b57\u9ed1\u540d\u5355\u3001\u865a\u8bcd\uff09\u53bb\u51b3\u5b9a\u8981\u4e0d\u8981\u3002
_P_TITLED = re.compile(r"[\u4e00-\u9fa5]{2,}(?:" + _PEER + ")")
# 数字/量词/指示词开头的「专名」是短语残体（一位大公、那位伯爵），不是名字
_QUANT_HEAD = set("一二三四五六七八九十百千万几两每各半众某这那哪")


def _titled(s):
    """从一段脏片段里抠出「专名+封号」，认不出返回 ""。

    「首相帕林子爵小心翼翼」→ 帕林子爵：封号前面的「首相」是职务，真名在中间。
    连写的两个人称取后面那个，和 role_rules 里「半精灵卡米尔」是同一条汉语规则
    （定语在前、中心语在后）。
    「裴迪南大公爵的陪伴」→ 裴迪南大公：多出来的「爵」是噪声。
    判据只看结构（2–4 字专名 + 封号），不认识任何一本具体书。
    """
    for m in _P_TITLED.finditer(s or ""):
        name = m.group(0)
        # 抠出来先撞上封号的（「首相帕林」+「子爵」）：剥掉前面的职务，
        # 但要求剩下的部分**自己也以封号结尾**，否则「公爵夫人」会被剥成「夫人」。
        changed = True
        while changed:
            changed = False
            for w in _P_PEER_WORDS:
                if not name.startswith(w) or name == w:
                    continue
                rest = name[len(w):]
                if len(rest) >= 4 and any(rest.endswith(x) for x in _P_PEER_WORDS):
                    name, changed = rest, True
                    break
        # 「裴迪南大公爵」：封号后面多带一个「爵」，归一成「大公」，
        # 否则切出来的专名会是「裴迪南大」——尾字「大」还被尾字黑名单拦掉。
        name = re.sub(r"大公爵$", "大公", name)
        head = name
        for w in _P_PEER_WORDS:
            if head.endswith(w):
                head = head[:-len(w)]
                break
        # 专名那截得像专名：不带虚词、不是我你他那这、尾字不是动作/身体。
        # **不给长度上限**：上限是多少都会漏。「弗雷德里克公爵」5 字、全名带点号
        # 的「伊斯李娜·庆云格格」更长——用字数卡就是在赌这本书的名字都不超过某个
        # 长度，换本书立刻失效。结构上只要「封号前那截没有虚词/动作尾字」就成立。
        if len(head) < 2:
            continue
        if head[0] in _BAD_HEAD or head[0] in _QUANT_HEAD or head in _STOP:
            continue
        if any(c in _CUT_CHARS for c in head):
            continue
        if head[-1] in _BAD_TAIL:
            continue
        return name
    return ""


def _has_peer(name):
    """这个名字是不是「专名+封号」形式（帕林子爵 / 卡文迪许伯爵）。"""
    return bool(_P_TITLED.fullmatch(name or ""))


def _title_name(s):
    """从「称号 X + 真名 Y」的粘连串里抠出 Y。

    「紫塔之主阿道夫」→ 阿道夫，「伊莎玛拉大祭司」→ 伊莎玛拉，「酒馆老板」
    没有后半截 → ""（整词就是称号，保持原样）。
    判据：串里有一个已知称号前缀/后缀，剩下的 >= 2 字就是真名；真名这一截还得
    过尾巴黑名单、不能是虚词开头。这样「紫塔之主阿道夫笑」抠出「阿道夫」，
    而「似笑非笑」「德亚轻轻」不会误伤（它们切不出称号）。
    """
    x = str(s or "")
    for w in _TITLE_BANK:
        if not w or len(x) - len(w) < 2:
            continue
        if x.startswith(w):
            rest = x[len(w):]
            if not _looks_name(rest):
                continue
            return rest
        if x.endswith(w):
            rest = x[:-len(w)]
            if not _looks_name(rest):
                continue
            return rest
    return ""


def _looks_name(s):
    """一截词像不像真名：2-5 字、不以虚词/代词开头、尾字不是动作/身体词。"""
    s = (s or "").strip(" 　.·．")
    if not 2 <= len(s) <= 5:
        return False
    if s[0] in _BAD_HEAD or s[0] in _QUANT_HEAD or s in _STOP:
        return False
    if any(c in _CUT_CHARS for c in s):
        return False
    if s[-1] in _BAD_TAIL and not (len(s) >= 3 and s[-1] in _NAME_TAIL_OK):
        return False
    return True


def _has_title_head(s):
    """片段是不是「已知称号 + 还有 2 字以上」的叠写。

    「紫塔之主阿道夫」「伊莎玛拉大祭司」「酒馆老板」——称呼本身是完整实体名，
    不是「专名+封号」那种结构，所以 _has_peer 认不出，容易被 6 字上限和尾字
    黑名单整条筛掉（紫塔之主真值 28 块、酒馆老板 30 块、大祭司 58 块）。

    判据只看结构，不认识具体书：片段能切出一个**已知称号前缀/后缀**
    （_GENERIC_TITLE 里的类名、_P_PEER_WORDS 里的职务），且切完剩下的部分
    还有 >= 2 字。这样「紫塔之主阿道夫」成立，而「德亚轻轻」「似笑非笑」
    这类不成立。
    """
    x = str(s or "")
    if len(x) < 4:
        return False
    cands = list(_GENERIC_TITLE) + list(_P_PEER_WORDS)
    cands += [w for w in _TITLE_CONST if w]
    for w in cands:
        # 称号在开头：紫塔之主 | 阿道夫
        if x.startswith(w) and len(x) - len(w) >= 2:
            return True
        # 称号在结尾：伊莎玛拉 | 大祭司
        if x.endswith(w) and len(x) - len(w) >= 2:
            return True
    return False

# 「一脸兴奋」「满眼笑意」「一身狼狈」：神态短语被当成说话人。
# 这类结构固定（一/满 + 器官 + 情绪词），与书无关。
_HEAD_NOISE = re.compile(r"^[一满](?:脸|眼|身|头|嘴|手|副|片|阵|声)")

# 尾字黑名单：这些是动作 / 身体 / 抽象名词的常见结尾，不是人名。
# 「语气」「一声」「皱眉」「耸肩」「笑容」「德亚笑」「德亚这时」都在这里被挡掉。
# 「想要说」「一些问题」这类是能愿动词/量词被当成名字，也靠尾字挡。
_BAD_TAIL = set("知声道说笑看想声气容眉肩手眼口心者样么思时后前中里外上下着过"
                 "身体头腿脚背臂指掌膝腰唇齿脸对闪"
                "音疑动头惑个续议叹诽豫惊喜怒悲慌愣呆默色光神情意感觉"
                "要能会敢肯该应些等需该令翼呵来清大"
                # 状语结尾：「悠然」「淡然」「轻语」「低语」被截成名字
                "然语"
                # 切在数量词/代词上：「值得一」「随后他」「一声惨」是半截短语
                "一他她它我你只次条件样们"
                # 单字动作：「刘明宇摸着她的头发笑道」按「着」切得到「刘明宇摸」，
                # 「摸」是动作不是名字。这些字不做名字尾字，任何书都成立。
                "摸拉推抓握抱拍扶拽扯瞥盯瞧抬转站坐躺蹲停哭摇挥摆伸收")
# _BAD_TAIL 的豁免表：这些字在 _BAD_TAIL 里是因为「语气/笑容/身体」这类切词
# 残体会以它们收尾，但它们同时是种族词与音译人名的天然尾字。
# 只对 >= 3 字的词生效（2 字词照旧全拦，「卡拉」这类要靠别的证据浮出来）。
_NAME_TAIL_OK = set("者手神头拉琼娜娅丝丽特曼恩德克儿蒂莎雅琳妮夫杰伦斯敦森摩卡达贝罗戈瓦")
_BAD_HEAD = set("我你他她它人咱您这那哪什怎而并况且的")

# 亲属词：「X的妈妈」是一个角色的名字，不是「妈妈」这个泛称。
# 画本也这么处理（「马超妈妈」单列一个声部、30 句台词），而 `_CUT` 按「的」
# 切只会剩下「妈妈」，于是全书所有人的母亲被合并成同一个「妈妈」。
_KIN = ("妈妈|爸爸|母亲|父亲|奶奶|爷爷|外婆|外公|姥姥|姥爷|"
        "阿姨|叔叔|舅舅|姑姑|伯伯|婶婶|大娘|大爷|"
        "哥哥|姐姐|弟弟|妹妹|儿子|女儿|"
        "老婆|老公|丈夫|妻子|嫂子|姐夫|妹夫|儿媳|女婿|"
        "孙子|孙女|老妈|老爸|老爹|老娘")
_P_KIN = re.compile(r"([\u4e00-\u9fa5]{2,4})的(" + _KIN + r")")
# 同一角色的两种写法：「刘明宇的老妈」和「刘明宇妈妈」是一个人。
_KIN_NORM = {"老妈": "妈妈", "老娘": "妈妈", "娘": "妈妈",
             "老爸": "爸爸", "老爹": "爸爸", "爹": "爸爸"}


def _name_before(text, pos):
    """从 pos 往前回退取一个候选片段（遇标点停），再清洗。

    「A对着B道」里的 B 是受话人，不是说话人。实测全书 2354 处规则命中里有
    164 处（7%）属于这种，抽出来会得到「乌鸦」「拉弥娅」这类错前缀，而画本
    一旦盖上错前缀，用户比看到空更需要返工。所以：片段尾部若是「受话介词+短名」，
    改取介词前面那一段（「德亚对着拉弥娅道」→ 德亚）；取不到就留空不猜。
    """
    j = pos
    while j > 0 and pos - j < 14 and text[j - 1] not in _BOUND:
        j -= 1
    frag = text[j:pos]
    m = _ADDR_TAIL.search(frag)
    if m:
        return _clean(frag[:m.start()])
    return _clean(frag)


def _name_before_ex(text, pos):
    """同 `_name_before`，但多返回一个「这次抽得干不干净」。

    名字在片段最前面就是干净的（「德亚低声」）；前面只剩一个以「的」结尾的
    定语也算（「一旁的伊尔文问道」）。除此之外都说明前头还有被切掉的成分
    （「莎莉丝特不可置信」抽出「置信」、「还是笑容满面」、「换了个话题」），
    抽到的是短语尾巴，不是谁在说话。这个判据不认识任何专有名词，换书也成立。
    """
    j = pos
    while j > 0 and pos - j < 14 and text[j - 1] not in _BOUND:
        j -= 1
    frag = text[j:pos]
    m = _ADDR_TAIL.search(frag)
    if m:
        frag = frag[:m.start()]
    frag = frag.lstrip(" 　")
    # 回退是被 14 字上限截断的（不是撞到标点）：片段开头可能是名字被切了一半。
    # 这时候不认「专名+封号」——否则「…迪许伯爵目光凝视着面前的乌鸦」会抠出
    # 残体「迪许伯爵」，把这一处真正被写到的名字挤掉。
    trunc = j > 0 and text[j - 1] not in _BOUND
    s = _clean(frag, peer=not trunc)
    if not s:
        return "", False
    idx = frag.find(s)
    ok = idx <= 0 or frag[:idx].rstrip().endswith("的")
    # 「真诚的说道」「魔女试探性的问道」：抽出来的是状语，不是说话的人。
    # 结构信号是「名字后面紧跟着被剥掉的那一个的/地」——真名后面跟的是动词、
    # 状语或标点。只看 rest 是不是**恰好**一个「的/地」：那说明 s 是被剥过
    # 尾巴的状语；「德亚淡淡的」这种 rest 是「淡淡的」，是名字后面挂状语，不该否。
    rest = frag[frag.find(s) + len(s):] if s in frag else ""
    if rest.strip() in ("的", "地"):
        ok = False
    # 「首相帕林子爵小心翼翼」：前缀是职务，和封号是同一个名词短语，不是被切掉的
    # 尾巴。封号结构（专名+爵位）本身就能定人，所以这里放行——但只放行「前缀
    # 全是职务词或的」的那种；带地名/定语的（「苏赛塔尼的首相帕林子爵」）仍旧
    # 不算干净，交给第二遍和上下文层去认。
    if not ok and _has_peer(s) and re.fullmatch(
            r"(?:" + "|".join(_P_PEER_WORDS) + r"|的)+", frag[:frag.find(s)] or ""):
        ok = True
    return s, ok


def _last_clause(seg):
    """seg 里最后一个非空小句。「…坐下，说道」的动词前是空壳，真正的动作在上一句。"""
    for c in reversed(_P_CLAUSE.split(seg)):
        c = c.strip(" 　")
        if c:
            return c
    return ""


def _clause_name(text, pos, pat):
    """第二遍：主语隔着一串动作也要认。返回名册里的名字，认不出返回 ""。

    `pat` 是**第一遍确认的名册**编成的正则。所以这一遍永远造不出新名字，只能把
    已有名字的台词数补全——这是它能安全放开窗口长度的全部理由。

    判据都是中文句法的通用性质：
      1) 只在**同一句**里找（句末标点/冒号/换行为界）。跨句的主语是代词的地盘，
         由「跨段延续」层负责，这里不越界——越界的代价是抢那一层的活还做不准；
      2) 名字必须**位于小句开头**（段首或标点之后）。中文主语要么句首要么逗号后，
         宾语不占小句第一位；「看了一眼黄瑜，说道」里的黄瑜前面是「一眼」，被挡掉；
      3) 主语中途换成代词就作废。逐个「小句开头」从左往右看，遇到代词（他/她/
         众人）就把已经认到的名字清掉——「德亚与梅薇丝对视了一眼，他点了点头，
         直言道」不能补成德亚；
      4) 动词前只剩状语（「准确的说」「简单的说」）的，那句话不是谁在说话，不补。
    多个候选时取**离动词最近的**：「刘明宇说完，黄瑜抬起头，说道」是黄瑜在说。
    """
    # ① 窗口：同一句之内，最长 _WIN 字
    start = pos
    while start > 0 and pos - start < _WIN and text[start - 1] not in _SENT_STOP:
        start -= 1
    seg = text[start:pos]

    # ② 动词前只剩状语：「准确的说」「简单的说」——「说」在这里是「换言之」，
    #    没有人说话。判据是状语本身在停用词表里（准确/简单/清楚…），通用于任何书。
    body = _last_clause(seg)
    if body.endswith(("的", "地")) and body[:-1] in _STOP:
        return ""

    # ③ 逐个「小句开头」看谁在主语位，代词出现即作废
    best = ""
    for i in [0] + [m.end() for m in _P_CLAUSE.finditer(seg)]:
        j = i
        while j < len(seg) and seg[j] in " 　":
            j += 1
        rest = seg[j:]
        if not rest:
            continue
        if rest.startswith(_PRONOUN_HEAD):
            best = ""
            continue
        m = pat.match(rest)
        if not m:
            continue
        e = m.end()
        # 「黄瑜的书」「黄瑜的声音」：定语，不是主语
        if e < len(rest) and rest[e] in "的地得":
            continue
        best = m.group(0)
    return best


def _clean(who, peer=True):
    s = (who or "").strip(" 　，,。；;：:！!？?“”\"'、")
    if not s:
        return ""
    # 「首相帕林子爵小心翼翼」「帕林子爵这时提醒」：先把专名+封号抠出来，
    # 后面粘的状语/动作当噪声。抠不出来再走下面原有的切分。
    # `peer=False` 是给「窗口被 14 字截断」的情形用的：那时候片段开头可能是
    # 名字被切了一半（「…迪许伯爵目光凝视着面前的乌鸦」），抠出来的「迪许伯爵」
    # 是残体，还不如按虚词切到片段末尾那个词——虽然也不准，但那是原来的口径。
    t = _titled(s) if peer else ""
    if t:
        return t
    # 「刘明宇的妈妈说道」：`_CUT` 按「的」切只剩「妈妈」，全书所有人的母亲
    # 会被合并成同一个「妈妈」。关系称谓本身就是一个角色的名字，把限定词带上。
    # 限定词要像名字：长度 2–4、不是代词/指示词开头（否则「那个人的妈妈」会
    # 变成「个人妈妈」）。
    # 西式全名先归一到主名：「亚伯.杜瓦尔」「雷克斯.加西亚」「拉弥娅·卡佩」都取
    # 点号前那段。必须放在 `_CUT` 切分**之前**——点在句中时（「雷克斯.加西亚
    # 自信的道」）`_CUT` 会按「的」切成两段，最后一段是动词「道」，点号处理放
    # 在末尾就永远走不到。归一后全名与主名视同一个人，台词归并到主名。
    if ("." in s or "·" in s or "．" in s) \
            and re.match(r"^[\u4e00-\u9fa5]{2,}", s):
        s = re.split(r"[.·．]", s)[0]
    m = _P_KIN.search(s)
    if m and m.group(1) not in _STOP and m.group(1)[0] not in _BAD_HEAD:
        s = m.group(1) + _KIN_NORM.get(m.group(2), m.group(2))
    # 「黄瑜笑着打趣道」「刘明宇摸着她的头发笑道」：中文里「名字 + 着 + 动作」
    # 是最常见的引导语形式，主语在前。而 `_CUT` 是取**最后一段**的（为了把
    # 「一旁的伊尔文」切成「伊尔文」），按「着」切就会取到动作词——实测把
    # 「黄瑜笑着打趣道」抽成「打趣」，真角色反而消失。
    # 所以「着」单独处理：前面那截剥掉动作尾字后像名字，就取它，不像走原路径。
    head = s.split("着", 1)[0] if "着" in s else ""
    while head and head[-1] in _BAD_TAIL:
        head = head[:-1]
    if head and 2 <= len(head) <= 4 and head not in _STOP \
            and head[0] not in _BAD_HEAD:
        s = head
    else:
        parts = [p for p in _CUT.split(s) if p]
        s = parts[-1] if parts else ""
        # 「雷克斯.加西亚自信的道」按「的」切成两段，最后一段是动词「道」。
        # 单字残体不是名字，往前退一段；「自信」由后面的状语剥离处理。
        while len(parts) > 1 and len(s) <= 1:
            parts.pop()
            s = parts[-1]
    # 称谓要和状语/动词一起循环剥：「国王陛下问」先掉「问」才露出「陛下」，
    # 只剥一次就会剩下「陛下」——尾字「下」还会被 _BAD_TAIL 拦掉。
    prev = None
    while prev != s:
        prev = s
        # 「拉弥娅淡淡的道」：先剥掉紧贴动词的「的/地」，状语的「淡淡的」才露出来，
        # 下一步才能被 _ADV_TAIL 剥掉；否则整段「拉弥娅淡淡的」会被当成一个词丢掉，
        # 真正在说话的人反而没了。
        s = re.sub(r"[的地]$", "", s)
        s = _ADV_TAIL.sub("", s)
        s = _VERB_TAIL.sub("", s)
        # 叠字状语：「德亚轻轻」「梅薇丝轻轻」——AA 式状语不在 _ADV_TAIL 的闭集里。
        # 只剥到还剩 >=2 字为止，保住单字名（「琼」「琼琼」这类不剥）。
        m_aa = _ADV_AA.search(s)
        if m_aa and len(s) - 2 >= 2:
            s = s[:m_aa.start()]
        # 称谓剥词要留长度保护：「大王子说道」剥成「子」、「大小姐」剥成「大」，
        # 残体立刻被尾字黑名单拦掉，说话人整条消失（实测大王子 26 句台词、
        # 大祭司/大主教同类）。剥完仍 >= 2 字才认，否则保留原词交给后面判断。
        t2 = _TITLE.sub("", s)
        if len(t2) >= 2:
            s = t2
    s = s.strip(" 　.·．")
    if len(s) < 2:
        return ""
    # 长度上限按结构定，不按字数定。「紫塔之主阿道夫」7 字、「伊斯李娜·庆云格格」
    # 更长——中文的「头衔/称号 + 真名」叠写经常超过 6 字，一刀切 6 字就是拿这本书
    # 的命名习惯赌所有书。只有**没有任何结构证据**的长片段才按长度拒：
    #   · 带封号/职务（_has_peer）→ 结构完整，不设上限；
    #   · 前半堪当称号（在 _GENERIC_TITLE / _TITLE 里的词收尾，如「紫塔之主」
    #     「兽人守护者」「伊莎玛拉大祭司」）→ 也不设上限，交给下游按语料判；
    #   · 其余超过 6 字的，是没有可辨认结构的噪声，照旧拒。
    if len(s) > 6 and not (_has_peer(s) or _has_title_head(s)):
        return ""
    if s in _STOP:
        return ""
    if s[0] in _BAD_HEAD:
        return ""
    # 尾字黑名单：单字残体一律拦；2 字以上只在尾字是「名字常见尾字」时豁免。
    # _BAD_TAIL 是为「语气/笑容/皱眉」这类切词残体建的，但「者/手/神/拉」
    # 恰恰是种族与音译名的天然尾字（兽人守护者、暗杀者、腐败之神、芭芭拉），
    # 一刀切会把真人整条筛掉。
    if s[-1] in _BAD_TAIL and not (len(s) >= 3 and s[-1] in _NAME_TAIL_OK):
        return ""
    if re.fullmatch(r"[的了着在和与对向被把给让使而却便就也都又还只才正刚]", s):
        return ""
    return s


def _iter_text(paragraphs):
    """只产出**叙述**部分。

    用户口径（11-11，已重申多次）：对白里面的内容不能指代角色——那是角色说的话，
    不是叙述者对他的指称。实测：全书 1984 处规则命中里 155 处（7.8%）落在对白
    内容里，抽出来是「一句话」「允许你」「明白」「儿子」这类误抽。
    `action_text` 是解析层剥掉对白／面板／OS 后的叙述，纯对白段为空，自然跳过。
    """
    for p in paragraphs or []:
        a = p.get("action_text")
        if a is None:                      # 兼容只有 clean 的夹具
            a = p.get("clean") or p.get("text") or ""
        yield a



def _is_system_para(p):
    """这一段是不是「系统在说话」。

    判据是整段被【】包住（系统对白没有双引号，只能这么认）。但【姓名：X】
    这种角色面板同样是【】，所以还要命中系统语汇才认——否则主角面板会被
    当成系统声部，等于把主角从角色表里挪走。
    """
    t = (p.get("clean") or p.get("text") or "").strip()
    if not t or not _P_SYS_BLOCK.fullmatch(t):
        return False
    return bool(_SYS_HINT.search(t))


def _has_system_block(paragraphs):
    for p in paragraphs or []:
        if _is_system_para(p):
            return True
    return False


def _guide_hits(text):
    """一段叙述里所有「引导语」的位置：yield (pos, is_colon)。

    两遍扫描共用这一套判据。原因很实在：第二遍的任务是「把第一遍抽不出人的
    引导语补上」，如果两边对「哪些位置算引导语」的看法不一致，补出来的数就
    会和第一遍数的对不上——要么漏补，要么同一句话数两遍。
    """
    for m in _P_COLON.finditer(text):
        yield m.start(), True
    for m in _P_VERB.finditer(text):
        # 「知道 / 道理 / 一道 / 味道 / 下水道」里的「道」不是说话：前一字是常见构词就跳过。
        if m.group(0) == "道" and m.start() > 0 \
                and text[m.start() - 1] in "知味道一通街隧轨霸主公人天地门难报渠赤水管跑走那这每某":
            continue
        # 「似笑非笑道」里的「笑道」是成语的一部分，说话人不在它前面。
        if m.group(0) == "笑道" and m.start() > 0 \
                and text[m.start() - 1] in "非哭开眉":
            continue
        # 「问题 / 顾问 / 学问」里的「问」不是说话。长词优先已经把「问道」
        # 「询问」先匹配掉了，残下的单字「问」基本都是构词。
        if m.group(0) == "问" and text[m.end():m.end() + 1] in ("题", "候", "世", "责"):
            continue
        # 「劝说 / 演说 / 解说 / 学说 / 据说」「询问 / 慰问 / 顾问 / 疑问」：
        # 说话动词被包在合成词里，这句话不是谁在说话。前一字是判据——人名不会
        # 以这些字收尾。第二遍会把这种空位置补成一个人，所以两遍共用这道守卫。
        if m.group(0) == "说" and m.start() > 0 \
                and text[m.start() - 1] in "劝演解学诉传听小评据再":
            continue
        if m.group(0) == "问" and m.start() > 0 \
                and text[m.start() - 1] in "询访慰顾疑学":
            continue
        yield m.start(), False


def discover_chapter(paragraphs):
    """单章发现：返回 (speak, colon, clean, panel)。

    speak = **说话证据次数**（说了几次话），colon = 其中「X：“…”」引导语的次数；
    panel = 系统面板【姓名：X】命中数。

    面板只作排序与线索，**本身不算角色**。用户口径（11-26）：角色必须有对白
    或独白；只在属性面板里露过名字、从没开过口的人不进角色表。
    用「次数」而不是加权值，是为了和总出现次数相减得到「非说话出现」。

    这是**第一遍**：只往回退 14 字、遇标点就停，宁可抽不出也不猜。抽不出的
    那些由 `_recover` 拿名册回头补——第一遍抽出来的任何东西都会被当成新名字，
    所以它不能放开窗口；第二遍只认名册，可以。
    """
    speak, colon, clean, panel = {}, {}, {}, {}
    for text in _iter_text(paragraphs):
        for m in _P_PANEL.finditer(text):
            who = _clean(m.group(1))
            if who:
                panel[who] = panel.get(who, 0) + 1
        for pos, is_colon in _guide_hits(text):
            who, ok = _name_before_ex(text, pos)
            # 只记「抽得干净」的命中：不干净的是短语尾巴（「…然后在屋子里说道」
            # 抽出「屋子里」），算进 speak 会让方位词、状语顶掉真名——实测一本
            # 纯 txt 的长篇里「一旁」以 337 次排到主角位，而真主角被挤出前 120。
            if who and ok:
                speak[who] = speak.get(who, 0) + 1
                clean[who] = clean.get(who, 0) + 1
                if is_colon:
                    colon[who] = colon.get(who, 0) + 1
    return speak, colon, clean, panel


def _recover(texts, pat):
    """第二遍：只补第一遍抽不出的引导语。返回 (speak, colon, clean, n_hole, n_rec)。

    `pat` 是第一遍名册编成的正则，认不出名册里的名字就放弃——**这一遍永不新增
    角色**，只把已有名字的台词数补全。这是它能放心用 80 字窗口的全部理由。
    """
    speak, colon, clean = {}, {}, {}
    n_hole = n_rec = 0
    for text in texts:
        for pos, is_colon in _guide_hits(text):
            who, ok = _name_before_ex(text, pos)
            if who and ok:
                continue                      # 第一遍已经数过，不重复
            n_hole += 1
            who = _clause_name(text, pos, pat)
            if not who:
                continue
            n_rec += 1
            speak[who] = speak.get(who, 0) + 1
            clean[who] = clean.get(who, 0) + 1
            if is_colon:
                colon[who] = colon.get(who, 0) + 1
    return speak, colon, clean, n_hole, n_rec


LEVEL_MAIN = "主角"
LEVEL_SUPPORT = "主要配角"
LEVEL_MINOR = "次要配角"
LEVEL_EXTRA = "龙套"
LEVEL_SYSTEM = "系统声部"


# 分位边界：主要配角 5%、次要配角 28%。
# 口径来源不是拍脑袋，是对着人工《角色分配表》的 205 人真值反推的：
# 真值 主角1 / 主要配角9 / 次要配角47 / 龙套147，对应名次 1 / 前5% / 前28% / 其余。
_SHARE_SUPPORT = 0.05
_SHARE_MINOR = 0.28

# 章数在「定位」里的权重（相对台词占比）。出场章数是定位的强信号：一个角色
# 散在 15 章里只说过一句话，定位上比只在 1 章里说 15 句的人更高——这正是
# 人工把「台词16-22 但只在2-3章出现」判成龙套、把「台词9-13 但散了4-5章」
# 判成次要配角的原因。两本书实测 2.0 附近最稳。
_CHAPTER_W = 2.0


def rank_score(lines, chapters, max_lines, chapters_total):
    """定位分 = 台词占比 + 2×章数占比。两项都按书内最大值归一化，跨书可比。

    刻意不用绝对次数：1981 句在 255 章的书里是主角，同样的 200 句在 900 章的
    书里只是配角；台词量纲两本书能差 60 倍，绝对阈值一定串档。
    """
    return (lines / float(max(1, max_lines))
            + _CHAPTER_W * chapters / float(max(1, chapters_total)))


def level_by_rank(rank, total, chapters, chapters_total, lines=0, system=False):
    """四档定档：名次比例 + 用户 12-17 定的**硬下限**。

    硬下限（米糕哥反复讲的那条）：台词 >5 句且出场 >1 章 → 不是龙套。
    「有真名」这一档更硬：只要是真名角色，就不许落龙套（12-17 明确
    「类似已经有真名还落到龙套绝对不能存在」）。名次比例只在这之后生效。

    唯一真源：发现路径（本模块）与改稿前缀路径（`parse_script_docx.
    derive_levels`）都调这里，改口径只改这一处。
    """
    if system:
        return LEVEL_SYSTEM
    if rank <= 0:
        return LEVEL_MAIN
    lv_rank = LEVEL_EXTRA
    if rank < max(2, int(round(total * _SHARE_SUPPORT))):
        lv_rank = LEVEL_SUPPORT
    elif rank < max(3, int(round(total * _SHARE_MINOR))):
        lv_rank = LEVEL_MINOR
    if lines > HARD_MIN_LINES and chapters > 1 and lv_rank == LEVEL_EXTRA:
        return LEVEL_MINOR          # 台词>5 且跨章：硬下限至少次要配角
    return lv_rank


# 硬下限：台词超过这个数且出场多于 1 章，就不是龙套。
HARD_MIN_LINES = 5


def levels_for(ranked, chapters_total):
    """ranked = [(名字, 台词数, 出场章数)]（顺序随意，这里按定位分重排）。

    两个性质：
    * 完全同数的条目保持同一档——出场与台词都一样的人，不该因为差一位就一个
      主要配角、一个次要配角；
    * 双主角也认：台词到首名六成、且覆盖三成章节的，跟首名一起算主角，
      不因为「排在第二」被降成主要配角。
    """
    n = len(ranked)
    if not n:
        return {}
    max_l = max([t[1] for t in ranked] or [1])
    ordered = sorted(ranked,
                     key=lambda t: (rank_score(t[1], t[2], max_l, chapters_total), t[1]),
                     reverse=True)
    out, prev_key, prev_lv = {}, None, None
    for i, (name, lines, chs) in enumerate(ordered):
        key = (chs, lines)
        if key == prev_key:
            out[name] = prev_lv
            continue
        lv = level_by_rank(i, n, chs, chapters_total, lines)
        if lv != LEVEL_MAIN and lines >= 0.6 * max_l \
                and chs >= 0.3 * max(1, chapters_total):
            lv = LEVEL_MAIN
        prev_key, prev_lv = key, lv
        out[name] = lv
    return out


_NORATIO_FB = {"min_occ": 5, "ratio": 0.5, "tail": ("的", "地", "着", "了", "过"),
               "punct": ("，", "。", "！", "？", "；", "、", "”", "："),
               "prefix": ("随着", "通过", "对于", "按照", "因为", "为了", "除了",
                          "作为", "正在", "还在", "继续", "发出"),
               "name_bad": ("：", ":", "，", ",", "。", "；", ";", "、", "（", "）"),
               "peer_exempt": True}


def nonname_reason(name, blob):
    """这个名字是不是「状语/名词短语/标点碎片」而非人名。返回原因，否则空串。

    三条结构判据（参数在 role_terms.json 的 nonname 段，认不出的词加数据）：
      R1 全书出现 >= min_occ 次，且 >= ratio 的比例后面紧跟虚词/标点——状语
         （「紧紧靠着墙角」「怔怔的看了」）与名词短语（「写着 police 的制服」）
         的形态都长这样；真人名后面跟的是动词或叙述（「德亚」82% 跟汉字）。
      R2 以介词/连词/持续动词开头（「随着苟霍黑色的身影」「通过耳麦」）。
      R3 名字本身含标点（「身体素质综合评价：c」这类面板行，被 ROLE_RE 误当
         角色前缀切出来的）。
    「专名+封号」豁免：状语不可能以爵位/职务结尾，那是结构证据。
    实测零误杀（12-14）：侵蚀 5 个、大灾变 11 个被剔的名字真值台词全为 0；
    真值台词 >= 5 的候选（亚伯/雷克斯/大魔女/高等精灵）一个不碰。
    """
    n = str(name or "")
    if not n:
        return "空"
    try:
        import role_terms as RT
        nn = RT.nonname()
    except Exception:
        nn = _NORATIO_FB
    if nn.get("peer_exempt", True) and _has_peer(n):
        return ""
    if any(c in n for c in nn["name_bad"]):
        return "名字含标点"
    if n.startswith(tuple(nn["prefix"])):
        return "介词/连词/持续动词开头"
    occ = blob.count(n)
    if occ < int(nn["min_occ"]):
        return ""
    tail = tuple(nn["tail"])
    punct = tuple(nn["punct"])
    bad = 0
    start = blob.find(n)
    while start >= 0:
        nxt = blob[start + len(n):start + len(n) + 1]
        if not nxt or nxt in tail or nxt in punct:
            bad += 1
        start = blob.find(n, start + 1)
    if bad / float(occ) >= float(nn["ratio"]):
        return "状语形态 %d/%d" % (bad, occ)
    return ""


def _select_names(speak, clean, colon, blob, min_speak):
    """筛出「像人」的候选，按说话次数排序。返回 [(名字, 说话次数)]，未截断。

    第一遍与第二遍共用同一套过滤。第二遍只认这里的名册成员，所以这个函数的
    口径就是整个发现层的口径——放宽它等于放宽一切，别在这里省事。
    """
    # `min_speak` 只挡「几乎没说过话」的人，不能当硬门槛：有人全书被叙述
    # 反复提到、台词也多，但引导语一处都抽不干净（某书某角色出场
    # 128 次、只在 3 处引导语里露名字）。判据用足迹比——叙述足迹远多于
    # 引导语命中的，是真人名；状语只在引导语前出现，比值贴近 1。
    ranked = []
    for n, c in speak.items():
        if c >= min_speak:
            ranked.append((n, c))
        # 「专名+封号」是结构证据：状语短语不可能以爵位/职务结尾，所以说话次数
        # 被长引导语压到 2–3 次时也收——否则「帕林子爵」全书 8 处引导语只抽干净
        # 3 处，就被 4 次的门槛挡在外面。
        # 冒号不是必要条件
        # 「弗雷德里克公爵目光沉静的说道。」以句号收尾，colon=0；但「说道」
        # 本身就明确归属了说话人。原来要求 colon>=1 会把这类整条挡掉（真值 15 块）。
        elif _has_peer(n) and c >= 1 and blob.count(n) >= 6:
            ranked.append((n, c))
        elif c >= 2 and colon.get(n, 0) >= 1:
            w = blob.count(n)
            if w >= 20 and w >= 10 * c:
                ranked.append((n, c))
    ranked.sort(key=lambda kv: (-kv[1], -colon.get(kv[0], 0)))
    kept = []
    # 候选池取 400：纯文本长篇里「只说过 2 句」的候选能有两千多个，按次数切到 120
    # 会把只说过 2 句、但被叙述反复提到的真角色（泰丽莎全书 36 句台词里只有 2 处
    # 干净引导语）直接切掉。400 × 两次 count 在大书上约 4 秒，可控。
    #
    # 但「专名+封号」不受这个池限制：它们的名字形态本身就是结构证据（状语短语不会
    # 以爵位/职务收尾），不该和状语抢名次。「弗雷德里克公爵」全书只说干净 1 句，
    # speak=1 排在 717 个候选里的第 554 位，被 400 这道线直接切掉（真值 15 块）；
    # 同章里挤进前 400 的反而是「德亚轻轻」这类粘连词。结构完整的直通，不看名次。
    _peer_extra = [kv for kv in ranked[400:] if _has_peer(kv[0])]
    for n, c in ranked[:400] + _peer_extra:
        if not clean.get(n):
            continue                     # 没有一次抽得干净：抽到的是短语尾巴
        # 「立刻回」「大声回」「拿起手机」「一脸兴奋」：是状语短语被切了一半，
        # 不是名字。判据是「以一个已知非人名词开头」，不认具体某本书。
        if _HEAD_NOISE.match(n):
            continue
        if any(n != w and n.startswith(w) and len(n) - len(w) <= 2
               for w in _STOP if len(w) >= 2):
            continue
        total = blob.count(n)
        # 足迹比：真人名在「谁在说话」之外还被叙述反复用到（苟霍走过去 / 苟霍的枪），
        # 出现次数是引导语命中数的十几到上百倍；状语与身体部位只在引导语前出现
        # （「，耳边响起」「，快速说道」），比值 1~3。
        # 这条取代了原来的「段首率」：段首率只在**主语爱放句首**的书上成立，
        # 遇到状语前置写得多的作者（侵蚀游戏：主角苟霍 0.083，状语「立刻」0.047）
        # 就完全没区分度，反而把全书 496 句台词的主角整条筛掉。
        if total < 4:
            continue
        # 12-14 新增：非人名结构判据（状语/名词短语/面板碎片）。放在足迹比之前，
        # 是因为「紧紧」「怔怔」这类状语的出现次数足够多、比值也够高，足迹比拦
        # 不住它们（它们真在叙述里反复出现，只是每次都在状语位置）。
        if nonname_reason(n, blob):
            continue
        # 说得少的人不查足迹比：样本太少，比值没有意义，靠「抽干净过一次」+
        # 叙述里出现过就行（泰丽莎这类全书只 2 处干净引导语）。这类里的状语
        # 由停用词表兜住——它们是封闭集合，不像人名那样无穷。
        # 足迹比不适用于「专名+封号」：贵族的叙述里也常写职务/封号（「首相」
        # 「子爵」），带封号的全名几乎只出现在引导语前——帕林子爵全书 13 次、
        # 说话 6 次，比值 2.2 就被这条当状语删掉。结构上状语不可能以爵位结尾。
        if c >= 3 and total < 3 * c and not _has_peer(n):
            continue
        kept.append((n, c))
    kept.sort(key=lambda kv: -kv[1])
    # 「德亚冷静」「德亚无奈」这类是「名字 + 状语」粘在一起：以更高频的候选开头就丢掉。
    # 「伯爵」是「卡文迪许伯爵」的后缀：低频的那个只是截断碎片，也丢掉。
    # 前缀方向必须比频次：回退取片段时开头会被截断（「刘明」是「刘明宇」的残体），
    # 无条件按前缀删会把**真主角**删掉——实测一本 1000 万字的长篇里主角因此整条消失。
    # 后缀方向要双向查：n 是 o 的后缀（伯爵 / 卡文迪许伯爵），
    # o 是 n 的后缀（刘明宇 / 听到刘明宇），后一种只在 n.endswith(o) 时才是残体。
    names = [n for n, _ in ranked]

    def _free(n, o, c):
        """n 真正独立于 o 出现几次。残体接近 0，真角色不是。

        「教宗」全书 230 次、「晨曦教宗」17 次 → 独立 230 次。它是真角色，只是
        说话多写成「教宗冕下」「教宗大人」，引导语抽不干净、speak 被低估(3)，
        于是被 speak 更高的「晨曦教宗」(4) 当成后缀残体删掉。残体（「刘明」之于
        「刘明宇」）独立出现接近 0——判据就是这条，不看 speak 谁高。

        减法只在「n 比 o 短」时成立：那时 n 是 o 的残体，它的出现全被 o 覆盖
        （「刘明」⊂「刘明宇」）。反方向不能减——早先一律写
        `blob.count(n) - blob.count(o)`，把 o 在全书的所有出现都扣掉，于是
        「弗雷德里克公爵」这种长名只要后缀是常见头衔（公爵 二十多次），账上就
        永远算成残体被删（真值 15 块）；「伊斯李娜·庆云格格」这类长名同理，
        与字数上限无关。
        """
        if len(n) < len(o) and o.startswith(n):
            return blob.count(n) - blob.count(o)
        return blob.count(n)

    # 残体判据要跳过「光秃秃的类名」：「洛朗伯爵」独立出现 5 次，而「伯爵」全书
    # 五百多次，_free 永远是负数，于是被当成残体删掉——可类名本身不是一个人，
    # 它是不是角色由最后 `generic_names` 按「有没有两个以上具体称呼」判。
    def _bare_title(x):
        return x in _GENERIC_TITLE or x in _P_PEER_WORDS
    final = [(n, c) for n, c in kept
             if not any(n != o and n.startswith(o) and speak.get(o, 0) >= c
                        and not _bare_title(o)
                        and _free(n, o, c) < max(2, c)
                        for o in names)
             and not any(n != o and (o.endswith(n)
                                     or (n.endswith(o) and len(n) - len(o) >= 2))
                         and speak.get(o, 0) >= c
                         and not _bare_title(o)
                         and _free(n, o, c) < max(2, c) for o in names)]
    # 泛称：名册里已有两个以上具体称呼时，「伯爵」「魔女」不再作为独立角色。
    g = generic_names([n for n, _ in final])
    return [(n, c) for n, c in final if n not in g]


def discover(data, min_speak=4, limit=60, stats=None):
    """全书发现：返回 [{"name","lines","chapters","panel","level"}]。

    **角色＝说过话的人**：没有任何说话证据（对白或独白）的名字一律不收，
    哪怕他在叙述里被提到几百次。`min_speak` 只用来去掉「只说过一次」的误抽。
    排序看说话次数（面板命中只做同分时的次序），层级由 `level_by_rank` 定。

    **两遍扫描**（用户口径 11-26：做了一串动作之后才说话，隔得长也必须算）：
      第一遍窄——只回退 14 字、遇标点就停，什么都能发现，但抽不出主语；
      第二遍宽——同一句 80 字、可跨逗号，只认第一遍的名册。
    所以第二遍永不新增角色，只把已有名字的台词数补全。全书约七成引导语
    属于「主语在逗号前」这类，第一遍一律抽不出，第二遍是唯一能补的一层。
    """
    speak, colon, clean, panel, seen = {}, {}, {}, {}, {}
    texts, ch_texts, sys_ch, sys_lines = [], [], set(), 0
    n_ch = 0
    for ch in (data or {}).get("chapters") or []:
        n_ch += 1
        paras = ch.get("paragraphs")
        sp, cl, ck, pn = discover_chapter(paras)
        for k, v in sp.items():
            speak[k] = speak.get(k, 0) + v
            seen.setdefault(k, set()).add(n_ch)
        for k, v in cl.items():
            colon[k] = colon.get(k, 0) + v
        for k, v in ck.items():
            clean[k] = clean.get(k, 0) + v
        for k, v in pn.items():
            panel[k] = panel.get(k, 0) + v
        for p in paras or []:
            if _is_system_para(p):
                sys_ch.add(n_ch)
                sys_lines += 1
        # 段首要紧贴行首：夹具里段落带全角缩进（「　　德亚说道」），
        # 不 lstrip 的话「段首出现」统计会全为 0，真人名会被整条筛掉。
        mine = [t.lstrip(" 　\t") for t in _iter_text(paras)]
        ch_texts.append(mine)
        texts.extend(mine)
    blob = "\n".join(texts)
    kept_all = _select_names(speak, clean, colon, blob, min_speak)

    # ── 第二遍：拿名册补「主语在逗号前」的引导语 ──
    # 门：凭什么认定这个名字真在说话，才允许放大它。
    #   「X：“…”」≥2 次 —— 名字后面紧跟冒号引语。状语站不到这个位置：实测
    #                     「如此说道」43 次，冒号形式一次也没有。
    # 为什么要门：第一遍的名册里混着状语与半截动词（「一直」4 次干净命中就能
    # 进来），不设门的话第二遍会把它放大二十倍——从 4 句变 87 句，直接顶进角色表。
    # 但作者也可能通篇写「X说道，“…”」（逗号引语），那样冒号证据整体为 0，
    # 硬按冒号走等于把第二遍关掉。所以先看这本书有没有冒号习惯：名册里有一成
    # 人拿得出冒号证据就按冒号走，否则退回干净引导语次数。
    n_col = sum(1 for n, _ in kept_all if colon.get(n, 0) >= 2)
    by_colon = n_col >= max(1, len(kept_all) // 10)
    if by_colon:
        roster = [n for n, _ in kept_all if colon.get(n, 0) >= 2]
    else:
        roster = [n for n, c in kept_all if c >= 20]
    n_hole = n_rec = 0
    if roster:
        pat = re.compile("|".join(sorted((re.escape(n) for n in roster),
                                        key=len, reverse=True)))
        for i, cts in enumerate(ch_texts, 1):
            sp2, cl2, ck2, hole, rec = _recover(cts, pat)
            n_hole += hole
            n_rec += rec
            for k, v in sp2.items():
                speak[k] = speak.get(k, 0) + v
                seen.setdefault(k, set()).add(i)
            for k, v in cl2.items():
                colon[k] = colon.get(k, 0) + v
            for k, v in ck2.items():
                clean[k] = clean.get(k, 0) + v
    # 补数只改「说了几句」，不改「有没有这个人」——名册成员不会增删。所以这里
    # 按最终次数重排是可逆的：行数更准，人还是那些人。被门挡住的状语拿不到补数，
    # 次数不动，也就不会被顶进角色表。
    kept = sorted(kept_all, key=lambda kv: -speak.get(kv[0], kv[1]))[:limit]
    kept = [(n, speak.get(n, c)) for n, c in kept]
    if stats is not None:
        stats.update({"names": len(roster), "holes": n_hole, "recovered": n_rec,
                      "paras": len(texts), "gate": "冒号" if by_colon else "次数"})
    triples = [(n, c, len(seen.get(n) or ())) for n, c in kept]
    lv = levels_for(triples, n_ch)
    out = []
    for name, cnt, chs in triples:
        out.append({"name": name, "lines": cnt, "chapters": chs,
                    "panel": panel.get(name, 0), "level": lv[name]})
    if sys_ch:
        # 系统声部单独一条，不参与主角/配角分档：它是**人声**，由配音念，
        # 只是定位与人类角色不同类（《角色分配表》里「系统｜系统声部｜女｜
        # 平直无起伏的女声，带轻微电子感｜375 句｜87 章」——有音色就有配音）。
        # 所以 is_extra 必须为 False：它是演员要念的对白，不是音效。
        out.append({"name": "系统", "lines": sys_lines, "chapters": len(sys_ch),
                    "panel": 0, "level": LEVEL_SYSTEM, "system": True})
    return out


_NARR_QUOTE = ("“", "”")

# 身份线索：出现这些词，句子才可能是在**介绍这个人**，而不是在写他做了什么。
_IDENT = re.compile(
    r"(身为|作为|来自|成为|担任|身份|职业|岁|继承|效力|效忠|属下|手下|"
    r"女儿|儿子|父亲|母亲|哥哥|姐姐|弟弟|妹妹|学生|学徒|弟子|"
    r"团长|会长|队长|领主|国王|公爵|伯爵|男爵|骑士|法师|牧师|祭司|商人|船长|"
    r"是[^不]|叫做|名叫|名为)")

# 「德亚笑道：」这类是说话引导语，剥掉后不够长就整句丢弃——它不是小传。
_SPEECH_TAIL = re.compile("(?:" + _V_LONG + "|[道说问答喊叫骂])$")


def _narr(text):
    """剥掉引号内的对白，只留叙述。

    小传绝不引台词：用户口径（11-26）是「改动小传逻辑」，因为引用一句对白
    当小传等于没介绍这个人——分不清是谁在说话。
    """
    out, inside = [], False
    for ch in text:
        if ch == "“":
            inside = True
            continue
        if ch == "”":
            inside = False
            continue
        if not inside:
            out.append(ch)
    return "".join(out)


def bio_for(name, paragraphs, limit=60):
    """角色小传：只从**叙述**里取一句，优先「身份句」，其次「首次登场的叙述句」。

    两样都没有就返回空——空着让用户填，比塞一句台词当小传有用。
    """
    fallback = ""
    for p in paragraphs or []:
        t = (p.get("clean") or p.get("text") or "").strip()
        if not t or name not in t:
            continue
        narr = _narr(t)
        if name not in narr:          # 名字只出现在台词里：这不是介绍
            continue
        for sent in re.split(r"[。！？；]", narr):
            if name not in sent:
                continue
            s = sent.strip(" 　，,、：:；;")
            if len(s) < 6:
                continue
            s = _SPEECH_TAIL.sub("", s).strip(" 　，,、：:；;")
            if len(s) < 6:
                continue
            if _IDENT.search(s):
                return s[:limit]
            if not fallback:
                fallback = s[:limit]
    return fallback


def cast_for_chapter(paragraphs, catalog):
    """本章实际出现的发现结果：只保留本章文本里出现过的名字。

    「系统」例外：它的名字不一定出现在正文里（`【叮！任务完成】` 就没有「系统」
    二字），所以按「本章有没有系统块」收，而不是按字符串命中。
    """
    blob = "\n".join(_iter_text(paragraphs))
    has_sys = _has_system_block(paragraphs)
    out = []
    for e in catalog or []:
        if e.get("system"):
            if has_sys:
                out.append({"name": e["name"], "cv": "", "gender": "", "desc": "",
                            "lines": str(e.get("lines", 0)),
                            "level": LEVEL_SYSTEM, "is_extra": False})
            continue
        if e["name"] in blob:
            out.append({"name": e["name"], "cv": "", "gender": "",
                        "desc": bio_for(e["name"], paragraphs),
                        "lines": str(e.get("lines", 0)),
                        "level": e.get("level") or LEVEL_MINOR,
                        "is_extra": (e.get("level") or "") == LEVEL_EXTRA})
    out.sort(key=lambda e: -int(e.get("lines") or 0))
    return out


def selftest():
    paras = [
        {"line": 1, "clean": "　　德亚.卡文迪许站在镜前，低声说了一句。"},
        {"line": 2, "clean": "　　【姓名：德亚.卡文迪许】"},
        {"line": 3, "clean": "　　“你来了。”"},
        {"line": 4, "clean": "　　卡米尔笑道：“我来了。”"},
        {"line": 5, "clean": "　　一旁的伊尔文问道：“这是谁？”"},
        {"line": 6, "clean": "　　他低声嘟囔着走开。"},
        {"line": 7, "clean": "　　德亚说道：“走吧。”"},
        # 真名要在「谁在说话」之外也被用到，才会被认成角色：
        # 只在引导语里出现的短语（笑容满面 / 迫不及待）会被这条挡掉。
        {"line": 8, "clean": "　　卡米尔站在原地，把门关上了。"},
        {"line": 9, "clean": "　　伊尔文把那封信放回桌上。"},
        {"line": 10, "clean": "　　卡米尔把灯芯挑亮，退回墙角。"},
        {"line": 11, "clean": "　　伊尔文摇头，把信折好收进袖子里。"},
        # 真人名在「谁在说话」之外还有大量叙述足迹（实测真角色是引导语命中数的
        # 3~100 倍）。夹具必须体现这一点，否则会被足迹比当成状语筛掉。
        {"line": 12, "clean": "　　德亚把外套挂上衣架，走到窗边站定。"},
        {"line": 13, "clean": "　　德亚伸手把窗子推开一条缝，冷风灌了进来。"},
        {"line": 14, "clean": "　　德亚回到桌前，把文件一页页摊开。"},
        {"line": 15, "clean": "　　卡米尔把茶端过来，放在桌角。"},
        {"line": 16, "clean": "　　卡米尔退后一步，垂着手站着。"},
        {"line": 17, "clean": "　　卡米尔看了一眼门外，又收回目光。"},
        {"line": 18, "clean": "　　伊尔文把椅子搬到桌边坐下。"},
        {"line": 19, "clean": "　　伊尔文从袖子里取出一支笔。"},
        {"line": 20, "clean": "　　伊尔文在纸上写下两行字，推到中间。"},
    ]
    speak, colon, clean, panel = discover_chapter(paras)
    assert "德亚" in speak and "卡米尔" in speak and "伊尔文" in speak, speak
    assert "他" not in speak and "低声" not in speak, speak
    assert not any("笑道" in k or "问道" in k for k in speak), speak
    assert panel.get("德亚") == 1, panel
    assert colon.get("卡米尔") == 1, colon
    assert clean.get("德亚"), clean

    # ① 角色必须有对白或独白：只在叙述和面板里露过名字、从没开口的人不算角色
    mute = [{"line": 1, "clean": "　　德亚看着远处的城墙，一言不发。"},
            {"line": 2, "clean": "　　【姓名：德亚】"},
            {"line": 3, "clean": "　　他转身离开。"}]
    sp2, _cl2, _ck2, pn2 = discover_chapter(mute)
    assert not sp2, sp2
    assert pn2.get("德亚") == 1, pn2
    assert not discover({"chapters": [{"paragraphs": mute * 3}]}), "没开口的人进了角色表"

    # 「状语＋说话动词」抽出来的尾巴不是人：前面还有被切掉的成分
    line = "　　莎莉丝特不可置信的问道"
    assert _name_before_ex(line, line.index("问道")) == ("置信", False)
    line2 = "　　德亚低声说道"
    assert _name_before_ex(line2, line2.index("说道")) == ("德亚", True)

    # ② 小传只从叙述里取，绝不引台词
    bio_paras = [
        {"line": 1, "clean": "　　“我是德亚，你记住这个名字。”少年冷冷道。"},
        {"line": 2, "clean": "　　德亚是秘密结社的黑塔之主，从不以真面目示人。"},
    ]
    bio = bio_for("德亚", bio_paras)
    assert "黑塔之主" in bio, bio
    assert "记住这个名字" not in bio, bio

    # ③ 系统声部靠【】认（系统对白没有双引号），但角色面板不能被当成系统
    assert _is_system_para({"clean": "　　【叮！任务完成，奖励：一枚银币】"})
    assert not _is_system_para({"clean": "　　【姓名：德亚】"})
    assert _is_system_para({"clean": "　　【系统提示：检测到未知权限】"})

    # ④ 四档按「数量 + 定位」定，不用绝对次数
    assert level_by_rank(0, 40, 200, 255, 400) == LEVEL_MAIN
    assert level_by_rank(1, 40, 60, 255, 90) == LEVEL_SUPPORT      # 前 5%
    assert level_by_rank(5, 40, 12, 255, 20) == LEVEL_MINOR        # 前 28% 之内
    # 用户 12-17 硬下限：对白 >5 句且跨章 → 至少次要配角（不管名次多靠后）。
    assert level_by_rank(30, 40, 5, 255, 8) == LEVEL_MINOR         # 硬下限压过名次
    assert level_by_rank(39, 40, 1, 255, 3) == LEVEL_EXTRA
    assert level_by_rank(0, 40, 200, 255, 400, system=True) == LEVEL_SYSTEM

    # ⑤ 定位分里章数是强信号：台词不少、但只压在一两章的群体戏仍是龙套；
    #    台词少、却散在好几章的是次要配角。这是人工《角色分配表》的口径。
    assert rank_score(12, 5, 1000, 255) > rank_score(22, 3, 1000, 255), \
        "散在多章的次要配角不该排在只压两三章的群体戏后面"

    # ⑥ 双主角：台词到首名六成、章数覆盖三成的，跟首名同档，不降成主要配角
    lv2 = levels_for([("甲", 1000, 200), ("乙", 700, 150), ("丙", 20, 2)], 255)
    assert lv2["甲"] == lv2["乙"] == LEVEL_MAIN, lv2

    # ⑦ 完全同数的条目同档
    lv3 = levels_for([("甲", 500, 100), ("乙", 30, 8), ("丙", 30, 8)], 255)
    assert lv3["乙"] == lv3["丙"], lv3

    # ⑧ 系统声部是人声：有音色就有配音，不能算龙套（is_extra 只认龙套）
    sys_cat = [e for e in discover({"chapters": [{"paragraphs": [
        {"line": 1, "clean": "　　【叮！任务完成，奖励：一枚银币】"},
        {"line": 2, "clean": "　　德亚说道：“走吧。”"},
        {"line": 3, "clean": "　　德亚推开门，走了出去。"},
    ]}]}, min_speak=1) if e.get("name") == "系统"]
    assert sys_cat and sys_cat[0]["level"] == LEVEL_SYSTEM, sys_cat

    # ⑨ 状语冒充主语：判据是**足迹比**——真人名在「谁在说话」之外还被叙述
    #    反复用到（出现次数是引导语命中数的十几到上百倍），状语只在引导语前
    #    出现（比值 1~3）。这条取代了原来的「段首率」：段首率只在**主语爱放
    #    句首**的书上成立，遇到状语前置写得多的作者（实测一本 496 句台词的
    #    主角段首率 0.083，状语「立刻」也有 0.047）就没有区分度，
    #    反而把全书主角整条筛掉。
    spam = [
        {"line": 1, "clean": "　　赵坤伸头看了一眼，快速说道：“走。”"},
        {"line": 2, "clean": "　　赵坤又看了一眼，快速说道：“走。”"},
        {"line": 3, "clean": "　　刘明宇说道：“别急。”"},
        {"line": 4, "clean": "　　刘明宇推开门走了出去。"},
        {"line": 5, "clean": "　　听到响声，众人回头看见，纷纷叫道：“谁？”"},
        {"line": 6, "clean": "　　刘明宇回头看了一眼。"},
        {"line": 7, "clean": "　　刘明宇坐下来，把背包放在桌上，翻出一瓶水喝了大半。"},
        {"line": 8, "clean": "　　刘明宇看了看窗外，天色已经暗了下来，他把灯打开。"},
        {"line": 9, "clean": "　　刘明宇把门锁好，躺在床上想着白天发生的事。"},
    ] * 3
    nm2 = [e["name"] for e in discover({"chapters": [{"paragraphs": spam}]},
                                      min_speak=1)]
    assert "刘明宇" in nm2, nm2
    assert not ({"快速", "头发", "纷纷", "听到"} & set(nm2)), nm2

    # ⑪ 「真诚的说道」「试探性的问道」：抽出来的是状语，不是说话的人。
    #    结构信号是「名字后面紧跟着被剥掉的的/地」，真名后面跟的是动词或标点。
    adv = [
        {"line": 1, "clean": "　　德亚行了一个贵族礼，真诚的说道：“多谢老师。”"},
        {"line": 2, "clean": "　　德亚把书合上，放回架子上。"},
        {"line": 3, "clean": "　　德亚起身往外走。"},
        {"line": 4, "clean": "　　德亚推开门，院子里正下着雪。"},
        {"line": 5, "clean": "　　德亚站在廊下看了一会儿。"},
        {"line": 6, "clean": "　　德亚回到书桌前坐下。"},
        {"line": 7, "clean": "　　德亚说道：“我知道了，你先回去吧。”"},
    ] * 3
    nm3 = [e["name"] for e in discover({"chapters": [{"paragraphs": adv}]},
                                      min_speak=1)]
    assert "德亚" in nm3, nm3
    assert not ({"真诚", "慢慢"} & set(nm3)), nm3
    # 「一脸兴奋」「立刻回」「拿起手机」这类短语不进名单
    assert not ({"一脸兴奋", "立刻回", "拿起手机"} & set(nm3)), nm3

    # ⑩ 切在数量词/代词上的半截短语不是名字
    assert _clean("随后他") == "" and _clean("值得一") == "", "半截短语漏进来了"

    # ⑫ 主语在逗号前、中间隔着一串动作（用户口径 11-26：做了一系列动作之后才
    #    说话，隔得词句更长也必须算）。第二遍拿第一遍的名册回头补，判据是四条
    #    中文句法的通用性质，不认识任何专有名词。
    pat = re.compile("刘明宇|黄瑜|德亚|梅薇丝|拉弥娅")

    def _cn(line, verb):
        return _clause_name(line, line.rfind(verb), pat)

    # 主语隔三个动作、三十个字，仍然是他在说话
    assert _cn("　　刘明宇推开门走进屋子，把背包扔在沙发上，坐下来喘了口气，问道",
               "问道") == "刘明宇"
    # 宾语不占小句第一位：抽到的必须是主语，不是「看了一眼」的那位
    assert _cn("　　刘明宇看了一眼黄瑜，说道", "说道") == "刘明宇"
    # 最近者胜：两个人都占小句开头，说话的是后一个
    assert _cn("　　刘明宇说完，黄瑜抬起头，说道", "说道") == "黄瑜"
    # 主语中途换成代词：不能把前一句的名字搬过来
    assert _cn("　　德亚与梅薇丝对视了一眼，他点了点头，直言道", "直言道") == ""
    assert _cn("　　屋里没人应声，他转过身，说道", "说道") == ""
    # 定语不是主语（「黄瑜的书」）
    assert _cn("　　黄瑜的书掉在地上，说道", "说道") == ""
    # 「准确的说」是「换言之」，没有人说话
    assert _cn("　　拉弥娅想要反抗，但是世界追忆，准确的说", "说") == ""

    # 第二遍**只补已有名字的次数**：名册外的新名字一个也进不来。
    # 「李四」只在抽不出人的位置出现过，所以还在漏——这是第二遍的口径边界，
    # 不是 bug：新角色得先在窄窗口里露过一次（「李四说道」「李四：」）才进名册。
    two = ([
        {"line": 1, "clean": "　　刘明宇把背包放在桌角，翻出一瓶水。"},
        {"line": 2, "clean": "　　刘明宇站起来活动了一下肩膀。"},
        {"line": 3, "clean": "　　刘明宇看了一眼墙上的钟。"},
        {"line": 4, "clean": "　　刘明宇走到门口，把鞋摆正。"},
        {"line": 5, "clean": "　　刘明宇回到沙发前坐下。"},
        {"line": 6, "clean": "　　刘明宇叹了口气，把灯关掉。"},
        {"line": 7, "clean": "　　刘明宇把外套挂上衣架，走到窗边站了一会儿。"},
        {"line": 8, "clean": "　　刘明宇把门锁好，躺在床上。"},
    ] * 3 + [
        {"line": 9, "clean": "　　刘明宇说道：“走。”"},
        {"line": 10, "clean": "　　刘明宇说道：“别急。”"},
        {"line": 11, "clean": "　　李四把书合上，站起来，说道：“好。”"},
        {"line": 12, "clean": "　　刘明宇喝了口水，靠在椅背上，闭上眼，问道：“几点了。”"},
    ])
    st = {}
    cat_two = discover({"chapters": [{"paragraphs": two}]}, min_speak=2, stats=st)
    nm_two = {e["name"] for e in cat_two}
    assert "刘明宇" in nm_two, nm_two
    assert st["recovered"] >= 1, st
    assert st["recovered"] < st["holes"], st
    assert "李四" not in nm_two, "第二遍不该造出新名字：%s" % nm_two

    # ⑬ 「专名+封号」：贵族一律带着封号出场，全书从不单独露名字
    #    （本书「帕林」25 处全写作「帕林子爵」「首相帕林」「帕林首相」）。
    #    引导语又常常很长——「首相帕林子爵小心翼翼的」「帕林子爵这时提醒」——
    #    14 字窗口里粘着状语/动作，按虚词切只剩「这时」「弯腰」这类残体，人被
    #    整条丢掉；第二遍只认已有名册也补不回来。结果是一个每逢朝会都开口的
    #    首相在角色表里根本不存在，身份词「首相」无处可指，云端也只能留空。
    assert _titled("首相帕林子爵小心翼翼") == "帕林子爵"
    assert _titled("帕林子爵这时提醒") == "帕林子爵"
    assert _titled("裴迪南大公爵的陪伴") == "裴迪南大公"   # 多一个「爵」是噪声
    assert _titled("卡文迪许伯爵并没有点评") == "卡文迪许伯爵"
    # 短语不是人名：一位大公 / 年轻的伯爵 / 那位子爵
    assert _titled("一位大公") == "" and _titled("年轻的伯爵") == ""
    assert _titled("那位子爵") == ""
    peer = [
        {"line": 1, "clean": "　　帕林子爵这时提醒道：“陛下，您要留意公主的名声。”"},
        {"line": 2, "clean": "　　首相帕林子爵小心翼翼的问道：“陛下，这样好么？”"},
        {"line": 3, "clean": "　　首相帕林子爵弯了弯腰道：“臣这就去办。”"},
        {"line": 4, "clean": "　　被国王提拔为首相的帕林子爵弯着腰，恭声道：“谢陛下。”"},
        {"line": 5, "clean": "　　帕林子爵唯唯诺诺，连忙赔笑。"},
        {"line": 6, "clean": "　　帕林子爵站在一旁，不敢出声。"},
        {"line": 7, "clean": "　　国王点了点头，帕林子爵这才退下。"},
    ] * 3
    nm_peer = {e["name"] for e in discover({"chapters": [{"paragraphs": peer}]},
                                          min_speak=2)}
    assert "帕林子爵" in nm_peer, nm_peer
    assert "大公爵" not in nm_peer, nm_peer

    # ⑭ 非人名结构判据（12-14）：状语/名词短语/面板碎片不进名册。
    #    判据只看形态，不认识任何一本书——「紧紧靠着墙角」「怔怔的看着」
    #    这类状语全书出现很多次、足迹也比很高，原来的足迹比拦不住。
    assert nonname_reason("怔怔", "怔怔的看着他。怔怔的站在原地。怔怔了一会儿。"
                                  "怔怔的望向远处。怔怔的收回目光。"), "状语漏进来"
    assert nonname_reason("紧紧", "紧紧的握住枪。紧紧的盯着他。紧紧的把住门。"
                                  "紧紧抱住他。紧紧咬着牙。"), "状语漏进来"
    assert nonname_reason("通过耳麦", "通过耳麦低声说道") == "介词/连词/持续动词开头"
    assert nonname_reason("身体素质综合评价：c", "") == "名字含标点"
    # 真人名：后面跟的是动词/叙述，不是虚词；短语率不到阈值
    assert not nonname_reason("德亚", "德亚推开门。德亚说道：“走。”德亚站在廊下。"
                                        "德亚把书合上。德亚看了他一眼。"), "真名被误杀"
    # 「专名+封号」豁免：状语不可能以爵位结尾，这是结构证据
    assert not nonname_reason("帕林子爵", "帕林子爵的。帕林子爵的。帕林子爵的。"
                                            "帕林子爵的。帕林子爵的。"), "封号被误杀"
    adv4 = [
        {"line": 1, "clean": "　　紧紧靠着墙角，他低声说道：“别过来。”"},
        {"line": 2, "clean": "　　紧紧地攥着刀柄，他喘了口气。"},
        {"line": 3, "clean": "　　紧紧地盯着那个人，他又后退了一步。"},
        {"line": 4, "clean": "　　赵坤说道：“别动。”"},
        {"line": 5, "clean": "　　赵坤紧紧咬着牙，一言不发。"},
        {"line": 6, "clean": "　　赵坤紧紧抱住孩子，转身就走。"},
        {"line": 7, "clean": "　　赵坤把门关上，靠在墙边。"},
        {"line": 8, "clean": "　　赵坤站起来，拍了拍身上的土。"},
        {"line": 9, "clean": "　　赵坤回过头，看了他一眼。"},
        {"line": 10, "clean": "　　赵坤坐下，把枪放在膝头。"},
    ] * 3
    nm4 = [e["name"] for e in discover({"chapters": [{"paragraphs": adv4}]},
                                      min_speak=2)]
    assert "紧紧" not in nm4, nm4
    assert "赵坤" in nm4, nm4

    cat = discover({"chapters": [{"paragraphs": paras * 4, "title": "a"}]}, min_speak=2)
    names = [e["name"] for e in cat]
    assert "德亚" in names and "卡米尔" in names, names
    got = cast_for_chapter(paras, cat)
    assert got and all(e["name"] in ("德亚", "卡米尔", "伊尔文") for e in got), got
    print("role_discover selftest: 通过", names[:5])


if __name__ == "__main__":
    selftest()
