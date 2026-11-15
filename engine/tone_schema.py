# -*- coding: utf-8 -*-
"""基调 / 风格 / 大风格的用户语言层（单一真源）。

为什么单独成文件
----------------
tone_layer.py 已经 1400 行，混着「用户能选的词」和「把词展开成编配」两种东西。
判断层（judge）、渲染层（render_docx）、界面（make_app_page）都要查这些枚举，
各自抄一份必然漂移——所以枚举只在这里定义，别处一律 import。

四层概念，不要混
----------------
1. 作品类型  CATEGORIES（40+ 项：玄幻/武侠/都市…）—— 细分类，决定音效画像。
2. 大风格    GENRE_CLASSES（6 项）—— 由类型自动映射，决定**音乐与音效的重心与占比**。
   用户 2026-11-15：「小说的大风格只能是音效和音乐的类型提示，一定程度帮到我们
   选择大致范围，或者说音效和音乐选择上的重心」。所以它管比例，不管具体曲目。
3. 整体基调  BOOK_TONES（10 项：轻松幽默/浪漫唯美…反英雄）—— 全书气质。
   **音乐风格留空时由它推默认值**（用户原话：「如果留空，就要通过上面的整体基调来改了」）。
4. 章节基调  CHAPTER_MOODS（11 项）
   —— 每章一个。判断层通读后给初判，用户在评审页可改。
   用户 2026-11-15 逐字给出 10 项：日常/诡谲/温情/轻松/黑暗/悲壮/滑稽/热血/
   伤感/惊艳。实现另保留旧 8 项里的「空灵」，合计 11 项。
   2026-11-15 13:15 用户明确选择保留这 11 项，故不再删减。

音乐风格 MUSIC_STYLES（14 项）是用户自选，主 1 辅 2。
"""

# ---------------------------------------------------------------------------
# 一、大风格：由作品类型映射，管「音乐/音效的重心与占比」
#
# share 是**主类型占比**，不是闸门：用户 2026-11-15 原话
#   「国风音乐（主音乐类型），虽然不代表就不会选择其他音乐类型，但确实会少很多，
#     其他类型大概只占 10% 左右」
# 所以 remain 那部分不是禁掉，是「偶尔换口味」，交给 alt_ratio 抽签。
# keep_modern 是「看起来不相关的现代音效至少要留多少」——中式古典书里没有汽车，
# 但法术可能造出类似手机的声音，所以不能归零。
# ---------------------------------------------------------------------------
GENRE_CLASSES = {
    "cn_classic": {
        "label": "中式古典",
        "hint": "武侠、仙侠、玄幻、古代言情、历史、宫斗",
        "music": {
            "primary": ["guofeng", "world", "classical"],
            "remain": ["film", "ambient", "game"],
            "share": 0.90,
        },
        "sfx": {
            "focus": ["刀剑", "打斗", "短促清爽的身体动作", "法术/内力"],
            "keep_modern": 0.05,
            "note": "汽车、火车、飞机、手机、电器几乎不出现；但异术可能造出类似的声，"
                    "所以这类现代音效至少保留 5%，不要一刀切禁掉。",
        },
    },
    "west_classic": {
        "label": "西式古典",
        "hint": "西幻、剑与魔法、中世纪、龙与地下城、欧陆宫廷",
        "music": {
            "primary": ["classical", "film", "world"],
            "remain": ["guofeng", "ambient"],
            "share": 0.90,
            "note": "中国人或日本人写的仿奇幻（国内多称「西幻」）偶尔出现中式音乐，"
                    "占比很小（约 10%），所以仍列在 remain 里而不是禁掉。",
        },
        "sfx": {
            "focus": ["刀剑/铠甲", "魔法", "巨兽", "城堡空间"],
            "keep_modern": 0.05,
            "note": "与中式古典同理：不是没有现代声，而是极少。",
        },
    },
    "modern": {
        "label": "现代近代",
        "hint": "都市、言情、现实、职场、校园、近代历史",
        "music": {
            "primary": [],          # 无固定偏向：以用户自选的风格为准
            "remain": [],
            "share": None,
            "note": "限制很少，没有特别偏向的音乐，靠用户自选风格决定。"
                    "例外：近代偏历史向的作品（老上海、抗战、民国这类年代背景），"
                    "音乐要偏向那个时代的特色。",
        },
        "sfx": {
            "focus": ["实录为主", "现代设备", "城市环境", "交通"],
            "keep_modern": 1.0,
            "note": "",
        },
    },
    "crossover": {
        "label": "穿越",
        "hint": "穿越、重生、反复穿越",
        "music": {
            "primary": [],
            "remain": [],
            "share": None,
            "follow": "穿越后的世界",
            "note": "无论原作什么风格，都以穿越后的世界为主方向："
                    "向古代穿越按中式/西式古典，向现代或近代穿越按现代近代。"
                    "反复穿越多个世界的，按混杂（每个世界一套）。",
        },
        "sfx": {
            "focus": ["穿越机制声", "两个世界的环境差异"],
            "keep_modern": 1.0,
            "note": "穿越瞬间的机制声是本书独有的招牌音，要成对设计"
                    "（出发侧 + 抵达侧），不要只给一声 whoosh。",
        },
    },
    "mixed": {
        "label": "混杂 / 多世界",
        "hint": "无限流、诸天、全架空、蒸汽朋克、赛博朋克、游戏",
        "music": {
            "primary": [],
            "remain": [],
            "share": None,
            "per_world": True,
            "substyles": {
                "steampunk": ["classical", "jazz", "rock"],
                "cyberpunk": ["edm", "metal", "ambient"],
                "open_world": [],       # 全架空：无音乐偏向
                "game": [],             # 游戏类：看游戏背景设定
            },
            "note": "无限流/诸天/反复穿越的每个世界各有一套风格，不要全书混成一锅；"
                    "全架空没有音乐偏向；蒸汽朋克偏古典+爵士+朋克摇滚；"
                    "赛博朋克偏电子舞曲+金属与核+氛围环境；游戏类看背景设定。",
        },
        "sfx": {
            "focus": ["随世界切换", "异空间/机制声"],
            "keep_modern": 1.0,
            "note": "每换一个世界，环境底噪必须整套换掉——这是听众分辨「到哪了」的主要线索。",
        },
    },
    "future": {
        "label": "未来科幻",
        "hint": "太空、星际、末世、赛博、机甲",
        "music": {
            "primary": ["classical", "edm", "ambient"],
            "remain": ["film", "metal", "world"],
            "share": 0.80,
            "note": "两个极端为主：纯古典或纯电子，合计约 80%，其余才是别的类型。"
                    "有特别设定（如废土民谣、太空歌剧）时按设定走，这也能从用户的"
                    "风格选择上看出来。",
        },
        "sfx": {
            "focus": ["特殊音效", "动效", "虚构环境"],
            "keep_modern": 1.0,
            "note": "音效更偏特殊音效，动效也不少，但很多不是拟音或实录能满足的；"
                    "场景/环境/氛围音效同样更多是虚构效果，而非实录。",
        },
    },
}

# 作品类型 → 大风格。**每个类型都必须有归属**，否则判断层拿不到配比。
# 穿越类按「穿越后世界」默认：古代穿越归中式古典，古穿今归现代近代。
CATEGORY_CLASS = {
    # 男频
    "xuanhuan": "cn_classic", "qihuan": "west_classic", "wuxia": "cn_classic",
    "xianxia": "cn_classic", "dushi": "modern", "xianshi": "modern",
    "junshi": "modern", "lishi": "cn_classic", "youxi": "mixed",
    "tiyu": "modern", "kehuan": "future", "zhutian": "mixed",
    "xuanyi": "modern",
    # 女频
    "guyan": "cn_classic", "xiandai": "modern", "xianhuan_xy": "modern",
    # 穿越单列成「按穿越后的世界」，不直接归中式古典：归了之后模型只看到
    # 「90% 国风」，看不到「穿越到哪就按哪」这条更重要的规则。
    "chuanyue": "crossover", "qihuan_f": "west_classic", "weilai": "future",
    "danmei_modern": "modern", "danmei_ancient": "cn_classic",
    "danmei_future": "future", "baihe": "modern", "wucp": "mixed",
    "yansheng": "mixed", "erciyuan": "mixed", "duanpian": "modern",
    "juchang": "modern",
    # 出版
    "wenxue": "modern", "gudian": "cn_classic", "waiwen": "west_classic",
    "shige": "modern", "xiju": "modern", "zhuanji": "modern",
    "sheke": "modern", "jingguan": "modern", "shenghuo": "modern",
    "jiaocai": "modern",
    # 儿童
    "ertong": "modern", "tonghua": "west_classic", "kepu": "modern",
    "yuyan": "cn_classic", "erge": "modern", "qingshaonian": "modern",
    # 共用
    "qingxiaoshuo": "mixed", "other": "modern",
}

# ---------------------------------------------------------------------------
# 二、整体基调（全书气质，10 项）
#
# 用户 2026-11-15：「常见的小说基调确实都偏向情感基调，我们可以用传统文学作品+
# 网络小说的综合体为准」。所以这是**作品级**标签，不是段落氛围。
# styles 是「音乐风格留空时」的默认值——用户明确要求这个回退路径。
# mood 是章节基调的倾向（判断层没有足够正文时会用它兜底）。
# ---------------------------------------------------------------------------
BOOK_TONES = {
    "light_humor": {
        "label": "轻松幽默", "hint": "读着不累、有笑点",
        "styles": ["pop", "folk", "jazz"],
        "mood": "light",
        "sfx": "允许卡通化，但只在笑点上，不要每句都弹",
    },
    "romantic": {
        "label": "浪漫唯美", "hint": "情感线为主、氛围感强",
        "styles": ["classical", "ambient", "folk"],
        "mood": "warm",
        "sfx": "克制，宁可留白；重点是空气与人声的细节",
    },
    "adventure": {
        "label": "瑰丽冒险", "hint": "大开大合、世界观奇观",
        "styles": ["film", "game", "world"],
        "mood": "stunning",
        "sfx": "奇观要有专属音色，同一奇观反复出现时要能听出来是它",
    },
    "realistic": {
        "label": "现实批判", "hint": "写实、社会性、人物命运",
        "styles": ["folk", "jazz", "ambient"],
        "mood": "sad",
        "sfx": "实录为主，靠环境细节说话，少加戏",
    },
    "thriller": {
        "label": "悬疑惊悚", "hint": "压迫、不安、解不开",
        "styles": ["ambient", "jazz", "metal"],
        "mood": "weird",
        "sfx": "低频与错位优先，高频怪声容易变成鬼片提示",
    },
    "timetravel": {
        "label": "时空穿越", "hint": "古今交叠、机制设定",
        "styles": ["film", "guofeng", "ambient"],
        "mood": "stunning",
        "sfx": "穿越机制声是招牌，要成对设计（出发侧 + 抵达侧）",
    },
    "scifi": {
        "label": "科幻未来", "hint": "科技、星际、末世",
        "styles": ["edm", "ambient", "classical"],
        "mood": "stunning",
        "sfx": "特殊音效为主，环境音更多虚构而非实录",
    },
    "mystery": {
        "label": "解密探案", "hint": "线索、推理、真相",
        "styles": ["jazz", "classical", "ambient"],
        "mood": "weird",
        "sfx": "细节声要「被听见」：翻页、金属轻碰、远处的门——推理靠它们",
    },
    "war_epic": {
        "label": "战争史诗", "hint": "大时代、群像、牺牲",
        "styles": ["film", "metal", "classical"],
        "mood": "tragic",
        "sfx": "大战整段铺满成立，但要成组出现，别用一条孤零零的合成音顶一场戏",
    },
    "antihero": {
        "label": "反英雄", "hint": "灰色主角、道德困境、反套路",
        "styles": ["rock", "metal", "jazz"],
        "mood": "dark",
        "sfx": "不干净的处理反而对味：失真、粗糙、故意不合拍",
    },
}

# 判断视角：整体基调不只是「音乐口味」，它同时决定「这一章该怎么读」。
# 用户 2026-11-15 实测：《我就是大灾变》整体基调是「瑰丽冒险+反英雄」，模型却把
# 76% 的章判成「诡谲」——因为判基调的 prompt 从来没有把整体基调喂进去，每章都在
# 真空里判。真空里读恐怖场面当然只剩「诡谲」，可这本书的主角根本不害怕。
# 视角只跟**基调种类**走（反英雄永远是「主角不是被吓的那一方」），不针对某本书写死。
_TONE_POV = {
    "light_humor": "主角在玩笑里应对，别把场面判得比实际更沉",
    "romantic": "重心在人和人的关系与情绪，不在事件本身",
    "adventure": "看探索和发现带来的兴奋，不是危险有多大",
    "realistic": "看人的处境和代价，不喊口号、不煽情",
    "thriller": "危险是真实的，主角同样在被压迫——这一档允许压到底",
    "timetravel": "看机制带来的错位与陌生，不是穿越者本人的恐惧",
    "scifi": "看设定带来的惊奇与陌生感",
    "mystery": "重心是线索浮出来的那一下，不是血腥程度",
    "war_epic": "看群体的命运和代价，不是个人恐惧",
    "antihero": "主角不是被吓的那一方：他从容、甚至享受。"
                "别把正文里的血腥、诡异、怪物直接判成压抑",
}
for _tk, _tv in _TONE_POV.items():
    if _tk in BOOK_TONES:
        BOOK_TONES[_tk]["pov"] = _tv

# ---------------------------------------------------------------------------
# 三、章节基调（每章一个，11 项）
#
# 用户 2026-11-15 逐字给出 10 项：日常/诡谲/温情/轻松/黑暗/悲壮/滑稽/热血/
# 伤感/惊艳。实现另保留旧 8 项里的「空灵」，合计 11 项；旧 8 项 key 沿用
# hot/dark/light/warm/tragic/weird/comic/airy，老数据不用转换。
# 2026-11-15 13:15 用户明确选择保留这 11 项。
#
# family 指向 tone_layer._FAMILY_SPEC 的族名；energy 决定叠加语取哪一档。
# feel 只写**音乐情绪标签词**：用户 2026-11-15 否决文学性描写句，要直接、可检索、
# 反映音乐本身表达的情绪的标签词，1–3 个用「、」连接，词取自 tone_layer.MUSIC_MOOD_WORDS。
# ---------------------------------------------------------------------------
CHAPTER_MOODS = {
    "daily": {"label": "日常", "hint": "过日子、过渡、不推进",
              "family": "松弛与日常", "energy": "calm",
              "feel": "平静、闲适",
              "verdict": "这种段落最容易多给音乐，判断时要收着"},
    "weird": {"label": "诡谲", "hint": "怪、不安、说不出的错位",
              "family": "诡谲", "energy": "static",
              "feel": "诡谲、离奇",
              "verdict": "靠一条不对的低频就够，不需要堆怪声"},
    "warm": {"label": "温情", "hint": "暖、克制、有人味",
             "family": "松弛与日常", "energy": "calm",
             "feel": "温暖、恬淡",
             "verdict": "宁可留白，别用旋律去催泪"},
    "light": {"label": "轻松", "hint": "愉快、不费劲",
              "family": "轻快与诙谐", "energy": "drive",
              "feel": "轻快、明快",
              "verdict": "轻可以，但别抢台词"},
    "dark": {"label": "黑暗", "hint": "压抑、冷、不给你喘息",
             "family": "压迫与紧张", "energy": "drive",
             "feel": "压抑、晦暗",
             "verdict": "低频化，避免高频变成鬼片提示"},
    "tragic": {"label": "悲壮", "hint": "沉重、牺牲、大时代",
               "family": "悲怆", "energy": "calm",
               "feel": "悲怆、壮烈",
               "verdict": "编制大但要克制，别把悲伤写成煽情"},
    "comic": {"label": "滑稽", "hint": "好笑、夸张",
              "family": "轻快与诙谐", "energy": "drive",
              "feel": "诙谐、俏皮",
              "verdict": "笑点让位给音效，音乐别一直铺"},
    "hot": {"label": "热血", "hint": "往上冲、要燃",
            "family": "进行与冲突", "energy": "drive",
            "feel": "激昂、昂扬",
            "verdict": "这种段落该有音乐，不要因为「太满」就删"},
    "sad": {"label": "伤感", "hint": "失落、离别、回不去",
            "family": "悲怆", "energy": "calm",
            "feel": "哀伤、寂寥",
            "verdict": "越静越疼，别用音乐填满沉默"},
    "airy": {"label": "空灵", "hint": "通透、稀薄、出世",
             "family": "空旷与空灵", "energy": "static",
             "feel": "空灵、超脱",
             "verdict": "泛音要留着，别用低频把空间填实"},
    "stunning": {"label": "惊艳", "hint": "奇观、被打动的那一下",
                 "family": "仪式与神圣", "energy": "static",
                 "feel": "神圣、崇敬",
                 "verdict": "这种段落值得长铺，甚至可以盖过对白"},
}

# 旧词兼容：老卡/老选择文件里可能出现中文标签或更老的 key。
# 「空灵」独立保留，不并入「惊艳」——两者是不同判断（出世通透 vs 奇观冲击）。
# 章节基调按用户 2026-11-15 逐字给出的 10 项，另保留旧 8 项里的「空灵」，
# 共 11 项；2026-11-15 13:15 用户明确选择保留这 11 项。
MOOD_ALIAS = {"日常": "daily"}


# ---------------------------------------------------------------------------
# 四、音乐风格（14 项）
#
# 用户 2026-11-15 定的清单与顺序，**照抄不改**。
# 没有 instruments 字段：用户明确不要配器/编曲说明（「这些对用户来说都是废话」）。
# feel 是默认的音乐情绪标签词，具体段落会再叠音乐情绪标签词作修正。
# search 给找素材用，必须能直接搜到东西。
# ---------------------------------------------------------------------------
MUSIC_STYLES = {
    "guofeng": {"label": "国风古风", "hint": "民乐、古意、江湖气",
                "search": "chinese traditional guzheng erhu",
                "feel": "辽阔、苍茫"},
    "film": {"label": "影视交响", "hint": "电影配乐，叙事感强，最百搭",
             "search": "cinematic orchestral",
             "feel": "昂扬、开阔"},
    "classical": {"label": "古典管弦", "hint": "交响、室内乐，克制耐听",
                  "search": "classical orchestral chamber",
                  "feel": "庄严、内敛"},
    "jazz": {"label": "蓝调爵士", "hint": "冷爵士、暗色萨克斯、慢布鲁斯",
             "search": "cool jazz blues saxophone",
             "feel": "游离、晦暗"},
    "pop": {"label": "流行嘻哈", "hint": "流行、R&B、说唱节拍",
            "search": "pop rnb hiphop beat",
            "feel": "明快、欢欣"},
    "world": {"label": "世界民族", "hint": "地域与年代感，手鼓、笛、拨弦",
              "search": "ethnic world percussion",
              "feel": "旷远、荒凉"},
    "folk": {"label": "乡村民谣", "hint": "木吉他、口琴，亲密不抢戏",
             "search": "acoustic folk guitar",
             "feel": "温暖、闲适"},
    "rock": {"label": "摇滚朋克", "hint": "电吉他、鼓组、粗糙直接",
             "search": "rock punk guitar",
             "feel": "喧嚣、凌厉"},
    "metal": {"label": "金属与核", "hint": "失真、双踩、breakdown",
              "search": "metal core heavy",
              "feel": "窒息、沉重"},
    "edm": {"label": "电子舞曲", "hint": "合成器、律动、能量",
            "search": "edm electronic synth beat",
            "feel": "冷硬、亢奋"},
    "ambient": {"label": "氛围环境", "hint": "持续音、颗粒、无节拍",
                "search": "ambient drone texture",
                "feel": "空寂、空旷"},
    "acappella": {"label": "阿卡贝拉", "hint": "纯人声、无乐器",
                  "search": "acappella vocal choir",
                  "feel": "澄澈、轻缓"},
    "kidtoon": {"label": "童风滑稽", "hint": "木琴、玩具钢琴、俏皮打击",
                "search": "quirky playful cartoon",
                "feel": "俏皮、活泼"},
    "game": {"label": "游戏动漫", "hint": "史诗混合、战斗循环、世界观展开",
             "search": "epic game soundtrack",
             "feel": "激昂、壮烈"},
}

# 旧 DIRECTIONS 的 key 兼容：acoustic/kids 已并入 folk/kidtoon。
STYLE_ALIAS = {"acoustic": "folk", "kids": "kidtoon"}

# 旧 DIRECTIONS 的**中文标签**也兼容：老项目「风格基调.json」里存的是中文，
# 不认这些标签，老项目全部会退成「未选」，用户的风格选择就白丢了。
STYLE_LABEL_ALIAS = {
    "影视 / 管弦": "film", "古典 / 室内乐": "classical",
    "爵士 / 布鲁斯": "jazz", "世界 / 民族": "world",
    "金属 / 核": "metal", "流行 / R&B / Hiphop": "pop",
    "电子 / 氛围": "ambient", "器乐独奏 / 民谣": "folk",
    "童趣 / 轻巧": "kidtoon", "游戏原声 / 史诗混合": "game",
}


# ---------------------------------------------------------------------------
# 五、音乐停止点
#
# 用户 2026-11-15：音乐的停止**不是 100% 在转场**。
# 这三组是判断层判「这里该不该停」的判据，也是渲染层写（音乐止）时的理由来源。
# ---------------------------------------------------------------------------
STOP_RULES = {
    "common": [
        ("calm_end", "情绪平缓下来、不需要继续维持", "自然收尾或淡出，不需要硬切"),
        ("mood_shift", "情绪或氛围要转换之前", "在转换发生前收，给下一段留出空场"),
        ("transition", "场景转场", "最常规的停止点"),
    ],
    "keep_across_transition": [
        ("emotion_bridge", "强烈的情绪跨场景延续",
         "例：主要角色死去/受伤，多个不同场景的人都在同一情绪里——音乐不该断"),
        ("sub_scene", "同一大场景里的不同小场景",
         "例：从馆门外一路走进馆内各子馆，还是同一个空间，音乐继续"),
        ("reality_shift", "虚实转换",
         "例：做噩梦醒来仍心跳不已——音乐可以不停，在逐渐镇定的过程中淡出"),
    ],
    "rare": [
        ("contrast", "没换场景但情节反差（滑稽章节最常见）",
         "同一空间里气氛突然变了，音乐要停"),
        ("source_ends", "环境里的音乐源自己结束",
         "例：角色正在听的戏曲刚好唱完——停的是那个声源，不是配乐"),
    ],
}


# ---------------------------------------------------------------------------
# 六、查询函数
# ---------------------------------------------------------------------------
def category_key(what):
    """作品类型归一化：吃 key / 中文标签 / 列表。

    必须容忍列表：基调卡里存的是 `"category": ["奇幻"]`（中文标签），
    不是 key。不归一就会出现「奇幻的书被当成现代近代」这种静默错配——
    实测老卡直接传进 class_of 会落到 default 分支。
    """
    if isinstance(what, (list, tuple)):
        for x in what:
            k = category_key(x)
            if k:
                return k
        return ""
    if not what:
        return ""
    s = str(what).strip()
    if s in CATEGORY_CLASS:
        return s
    try:                                  # 延迟导入：tone_layer 反过来要用本模块
        import tone_layer
        for k, v in tone_layer.CATEGORIES.items():
            if v.get("label") == s:
                return k
    except Exception:
        pass
    return ""


def class_of(category):
    """作品类型 → 大风格 key。没登记的按 modern（限制最少，靠用户风格选）。"""
    return CATEGORY_CLASS.get(category_key(category) or "", "modern")


def class_info(category):
    """作品类型 → 大风格完整定义（含占比与音效倾向）。"""
    return GENRE_CLASSES.get(class_of(category), GENRE_CLASSES["modern"])


def class_music_hint(category):
    """大风格 → 一句给模型看的音乐重心说明。无偏向的返回空串。"""
    c = class_info(category)
    m = c.get("music") or {}
    share = m.get("share")
    if not share:
        return ""
    names = [_style_label(k) for k in (m.get("primary") or [])]
    if not names:
        return ""
    return "本书大风格是「%s」：音乐重心在 %s，约占 %d%%，其余类型只作偶尔换口味（约 %d%%）。" % (
        c["label"], "、".join(names), int(round(share * 100)),
        int(round((1 - share) * 100)))


def class_sfx_hint(category):
    """大风格 → 一句给模型看的音效重心说明。"""
    c = class_info(category)
    s = c.get("sfx") or {}
    bits = []
    if s.get("focus"):
        bits.append("音效重心：%s" % "、".join(s["focus"]))
    km = s.get("keep_modern")
    if isinstance(km, (int, float)) and km < 1.0:
        bits.append("现代类音效（车/机/手机/电器）几乎不出现，但至少保留 %d%%"
                    "（异术可能造出类似的声）" % int(round(km * 100)))
    if s.get("note"):
        bits.append(s["note"])
    return "；".join(bits)


def tone_styles(tones):
    """整体基调 → 默认音乐风格列表（用户留空风格时的回退）。"""
    out = []
    for t in (tones or []):
        for s in ((BOOK_TONES.get(t) or {}).get("styles") or []):
            if s not in out:
                out.append(s)
    return out


def tone_mood(tones):
    """整体基调 → 章节基调的兜底倾向（判断层拿不到正文时用）。"""
    for t in (tones or []):
        m = (BOOK_TONES.get(t) or {}).get("mood")
        if m:
            return m
    return "daily"


def mood_key(key):
    """章节基调 key 归一化：吃英文 key、中文标签、旧别名。"""
    if not key:
        return ""
    k = str(key).strip()
    if k in CHAPTER_MOODS:
        return k
    if k in MOOD_ALIAS:
        return MOOD_ALIAS[k]
    for mk, mv in CHAPTER_MOODS.items():
        if mv["label"] == k:
            return mk
    return ""


def mood_info(key):
    return CHAPTER_MOODS.get(mood_key(key)) or CHAPTER_MOODS["daily"]


def style_key(key):
    if not key:
        return ""
    k = str(key).strip()
    if k in MUSIC_STYLES:
        return k
    if k in STYLE_ALIAS:
        return STYLE_ALIAS[k]
    if k in STYLE_LABEL_ALIAS:
        return STYLE_LABEL_ALIAS[k]
    for sk, sv in MUSIC_STYLES.items():
        if sv["label"] == k:
            return sk
    return ""


def _style_label(key):
    return (MUSIC_STYLES.get(style_key(key)) or {}).get("label", key)


def style_info(key):
    return MUSIC_STYLES.get(style_key(key)) or {}


def style_options():
    """界面下拉：[(key, label, hint)]，顺序即用户定的顺序。"""
    return [(k, v["label"], v["hint"]) for k, v in MUSIC_STYLES.items()]


def mood_options():
    return [(k, v["label"], v["hint"]) for k, v in CHAPTER_MOODS.items()]


def tone_options():
    return [(k, v["label"], v["hint"]) for k, v in BOOK_TONES.items()]


def class_options():
    return [(k, v["label"], v["hint"]) for k, v in GENRE_CLASSES.items()]


def stop_block():
    """停止点判据 → 紧凑提示词段落。判断层与渲染层共用同一套说法。

    三组各压成一行：common / keep_across_transition / rare 共 8 条判据一条
    不少，但省掉冗长举例，避免把判断层 _SYS 整段提示词撑长。判断层直接调用
    本函数，不再另写一份手写说明。
    """
    def names(group):
        return "；".join(what for _k, what, _how in STOP_RULES[group])
    return "\n".join([
        "常见停止点（默认按这个判，音乐要停）：%s。" % names("common"),
        "转场时也不要停的情形（优先于上面）：%s。" % names("keep_across_transition"),
        "少见但要认得（同样要停）：%s。" % names("rare"),
    ])


def selftest():
    ok = 0
    total = 0

    def chk(cond, msg):
        nonlocal ok, total
        total += 1
        if cond:
            ok += 1
        else:
            print("  FAIL %s" % msg)

    chk(len(GENRE_CLASSES) == 6, "大风格 6 项")
    chk(len(BOOK_TONES) == 10, "整体基调 10 项")
    # 章节基调 11 项 = 用户 2026-11-15 逐字给出的 10 项 + 保留旧 8 项里的「空灵」
    chk(len(CHAPTER_MOODS) == 11, "章节基调 11 项（用户 10 项 + 空灵）")
    chk(all(k in CHAPTER_MOODS for k in
            ("hot", "dark", "light", "warm", "tragic", "weird", "airy", "comic")),
        "老 8 项全在")
    chk(len(MUSIC_STYLES) == 14, "音乐风格 14 项")
    chk(all(class_of(k) in GENRE_CLASSES for k in CATEGORY_CLASS), "类型映射全覆盖")
    chk(class_of("wuxia") == "cn_classic", "武侠→中式古典")
    chk(class_of("qihuan") == "west_classic", "西幻→西式古典")
    chk(class_of("kehuan") == "future", "科幻→未来科幻")
    chk(class_of("zhutian") == "mixed", "诸天→混杂")
    chk(class_of("") == "modern", "空类型→现代近代")
    chk(mood_key("airy") == "airy", "空灵保留为独立项")
    chk(mood_key("空灵") == "airy", "空灵中文名可查")
    chk(mood_key("热血") == "hot", "中文标签可查")
    chk(mood_key("daily") == "daily", "日常 key")
    chk(style_key("acoustic") == "folk", "旧 acoustic→乡村民谣")
    chk(style_key("kids") == "kidtoon", "旧 kids→童风滑稽")
    chk(style_key("古典 / 室内乐") == "classical", "旧中文标签可查")
    chk("90%" in class_music_hint("wuxia"), "中式古典给出 90% 占比")
    chk("80%" in class_music_hint("kehuan"), "未来科幻给出 80% 占比")
    chk(class_music_hint("dushi") == "", "现代近代不给占比")
    chk("5%" in class_sfx_hint("wuxia"), "中式古典保留 5% 现代声")
    chk(tone_styles(["romantic"])[0] == "classical", "浪漫唯美默认古典")
    chk(tone_mood(["war_epic"]) == "tragic", "战争史诗倾向悲壮")
    chk("转场" in stop_block() and "虚实转换" in stop_block(), "停止点判据成段")
    chk(all(_style_label(k) for k in MUSIC_STYLES), "风格标签非空")
    # 每个章节基调的族必须真实存在于 tone_layer._FAMILY_SPEC
    try:
        import tone_layer
        fams = {x[0] for x in tone_layer._FAMILY_SPEC}
        chk(all(v["family"] in fams for v in CHAPTER_MOODS.values()),
            "章节基调的族都存在")
    except Exception as e:                        # 单独跑本模块时不强求
        print("  skip 族校验：%s" % e)
    print("tone_schema selftest: %d/%d" % (ok, total))
    return ok == total


if __name__ == "__main__":
    import sys
    sys.exit(0 if selftest() else 1)
