#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本地模型接入层（Phase 2 实测用）
================================
- CtransformersBackend：用已安装的 ctransformers 加载本地 GGUF（CPU/gpu_layers 可控）。
  本机已验证 `import ctransformers` 可导入；只需放一个 .gguf 即可真跑（沙箱因大文件下载受限，本机先用 MockBackend 验证链路）。
- MockBackend：实现与 ctransformers 完全一致的 complete(prompt)->str 接口，内部跑规则预筛 + 简单的情绪启发式，
  输出符合 schema 的 JSON，用于在没有模型权重时验证「Prompt→JSON→解析→合并」全链路，并暴露小模型会遇到的问题。
- analyze_local：把全文切成片段(slice)，逐片调模型，解析并合并线索(cue)。

调用方（sfx_tool.py）用法：
    from local_analyze import build_backend, analyze_local, VOCAB
    backend = build_backend(model_path=None)   # None -> 自动选 mock（无 gguf 时）
    cues = analyze_local(lines, backend)
"""

import json
import os
import re
import time
import urllib.error
import urllib.request

import sound_source
import meter as _meter

# ----------------------------------------------------------------------------
# 窄标签词表（约束小模型输出，提升稳定性；与生产版一致）
# ----------------------------------------------------------------------------
ACTION_VOCAB = ["刀剑", "脚步", "马蹄", "门", "钟声", "雷声", "风声", "水声", "火声",
                "爆炸", "鼓", "琴", "狼", "龙", "厮杀", "坠落", "碎裂", "铃声",
                "金属", "玻璃", "笑", "哭", "呼喊", "鸟鸣", "翅膀", "船", "车", "箭", "枪", "拳"]
# 【发声判据】环境词表只收「能落到实际音效上」的音源、声学空间与声学活动。
# 名词/属性本身不发声，四类一律不进本表：
#   ① 纯视觉/天文/静态现象（雾、冰、霞光、日月星光、彩虹）；
#   ② 时间属性（夜/黎明/黄昏/清晨）——夜晚室外的声就是室外环境声（稀疏交给配乐），
#      夜晚房间与白天房间同为「室内」，重点在环境，不在时间；
#   ③ 裸名词「雪」——踩在雪上的本质是脚步+踩雪，归发声动作（见 _rule_tag 的脚步规则）；
#   ④ 行政区划与地名专名（国家/省/市/乡镇/城市名）——「这座城市人声鼎沸」有音效是因为
#      「人声鼎沸」这个声学活动，不是因为「城市」这个词；「小镇叫X、位于Y、隶属Z」的
#      命名/区位/隶属描述与音效无关，一律不标。
# 它们的氛围职责由 tone_layer 氛围词表承担，与本表（→环境音景检索）是两条通路。
# 闪电是唯一例外：必然伴随雷声，在 _RULE_ENV 映射为「雷」，故只留雷不留闪电。
# 「人群/办公室/机房/车间」是声学活动与带明确声源的功能室内空间，收进本表。
ENV_VOCAB = ["雨", "风", "雷", "火", "海", "河", "湖", "山", "森林",
             "洞穴", "城堡", "宫殿", "教堂",
             "沙漠", "战场", "市场", "酒馆", "悬崖", "平原", "草原", "沼泽", "火山", "暴风雨",
             "人群", "办公室", "机房", "车间", "室内", "室外"]
# 音乐「三维」词表：类型(编制/乐器) × 风格(Genre/叙事属性) × 作用域(环境/氛围/情绪)
# —— 第三维「作用域」拆成三类，对应同一段音乐在场景里扮演的角色：
#     环境：音乐在世界里客观存在（有源可听：乐队演奏/音响播放/角色吟唱/环境音源），不反映情绪氛围；
#     氛围：非实景配乐铺出角色所处场景的总体感觉（热闹/宁静/压抑…），不与某角色内心强绑定；
#     情绪：非实景配乐直接替某个角色说出内心状态（开心/悲伤/紧张…）。
#   类型=编制；风格=叙事色彩；作用域+描述词=这段音乐「干什么用」。
BGM_TYPE_VOCAB = ["交响乐", "交响金属", "钢琴", "弦乐", "电子", "合唱", "管风琴",
                  "民谣吉他", "战鼓", "环境音景", "弦乐四重奏", "独奏大提琴",
                  "管乐", "摇滚", "爵士", "流行", "民谣", "国风", "金属",
                  "管弦乐", "古典", "小提琴", "蓝调", "乡村", "史诗"]
BGM_GENRE_VOCAB = ["史诗", "黑暗", "氛围", "神圣", "诡谲", "悲壮", "伤感", "欢快",
                   "紧张", "空灵", "工业", "民俗", "古典"]
# 作用域（第三维的角色分类，模型必选其一，无则空）
ROLE_VOCAB = ["环境", "氛围", "情绪"]
# 各作用域下的「描述词」词表（描述这段音乐的具体味道/存在方式）
ROLE_ENV_WORDS = ["演奏", "播放", "吟唱", "环境音源"]            # 音源/存在方式（diegetic）
ROLE_ATMO_WORDS = ["热闹", "宁静", "空旷", "压抑", "庄严", "诡谲", "神圣",
                   "温馨", "荒凉", "空灵", "隆重", "萧索"]         # 场景总体感觉
ROLE_EMO_WORDS = ["开心", "悲伤", "紧张", "恐惧", "愤怒", "释然", "迷茫",
                  "爱意", "决绝", "狂喜", "悲愤"]                 # 角色内心状态
ROLE_WORD_VOCAB = ROLE_ENV_WORDS + ROLE_ATMO_WORDS + ROLE_EMO_WORDS

VOCAB = {"action": ACTION_VOCAB, "env": ENV_VOCAB,
         "role": ROLE_VOCAB, "role_word": ROLE_WORD_VOCAB,
         "bgm_type": BGM_TYPE_VOCAB, "bgm_genre": BGM_GENRE_VOCAB}

# 两个 prompt（首轮混合判定 / 校验后重问）共用同一句 bgm_type 约束；
# 各抄一份必然漂移，改首位口径时只改这里。
_BGM_TYPE_RULE = ("bgm_type 只填一个主乐器或主风格（如 钢琴/小提琴/弦乐，或 交响乐/摇滚/爵士/国风），"
                  "不确定留空；不要同时填两个。\n\n")

# 规则预筛用的关键词（Mock/真实都先跑一遍，减负）
_RULE_ACTION = {
    # --- 动作 / 事件：本身就是发声行为或声音，命中即成立 ---
    "脚步": "脚步", "马蹄": "马蹄", "爆炸": "爆炸", "厮杀": "厮杀", "战斗": "厮杀",
    "坠落": "坠落", "哭": "哭", "喊": "呼喊",
    # 声音名词（雷声/风声/钟声…）：出现即代表「听到了这个声」；
    # 引申义由 sound_source.TAG_BLOCK 处理（风声=消息、细碎=形容词）。
    "雷声": "雷声", "风声": "风声", "水声": "水声", "火声": "火声", "钟声": "钟声",
    # 碎裂只收「动词+碎」，不收单字「碎」（细碎的光 / 零碎的记忆 / 黑色碎发）
    "碎裂": "碎裂", "碎成": "碎裂", "碎开": "碎裂", "打碎": "碎裂", "砸碎": "碎裂",
    "摔碎": "碎裂", "爆碎": "碎裂", "捏碎": "碎裂", "踩碎": "碎裂", "震碎": "碎裂",
    # 铃声 / 鸟鸣同理：只收带发声的复合表述，不收裸「铃」「鸟」
    "铃声": "铃声", "铃响": "铃声", "摇铃": "铃声", "摇响": "铃声", "叮当": "铃声",
    "鸟鸣": "鸟鸣", "鸟叫": "鸟鸣", "鸟啼": "鸟鸣", "鸟声": "鸟鸣", "啾啾": "鸟鸣",
    # --- 声源（名词）：必须与本行的发声行为共现才成立，判据在 sound_source.py ---
    #     用户判据：龙/马/玻璃只是名词，出现在句子里不等于有声音。
    "剑": "刀剑", "刀": "刀剑", "刀剑": "刀剑", "匕首": "刀剑", "骑马": "马", "马嘶": "马",
    "敲门": "门", "船": "船", "车": "车", "箭": "箭",
    "枪": "枪", "拳": "拳", "鼓": "鼓", "琴": "琴", "狼": "狼", "龙": "龙",
    "金属": "金属", "玻璃": "玻璃", "翅膀": "翅膀",
    # 【复合词优先】"笑/门" 作为单字会命中表情词（笑意/微笑/可笑/玩笑）与专名（门派/名门），
    # 改为只在确为"笑声/开门"等可发声动作时命中。
    "笑声": "笑", "大笑": "笑", "笑出": "笑", "轻笑": "笑", "窃笑": "笑", "哄笑": "笑",
    "狂笑": "笑", "嗤笑": "笑", "嘲笑": "笑", "冷笑": "笑", "一笑": "笑", "失笑": "笑",
    "噗嗤": "笑", "咯咯": "笑", "扑哧": "笑", "娇笑": "笑", "淫笑": "笑", "狞笑": "笑",
    "苦笑": "笑", "笑了一声": "笑", "笑出声": "笑", "笑了起来": "笑",
    "敲门": "门", "推门": "门", "开门": "门", "关门": "门", "门声": "门", "大门": "门",
    "城门": "门", "木门": "门", "铁门": "门", "宫门": "门", "山门": "门", "房门": "门",
    "门被": "门", "撞门": "门", "破门": "门", "门响": "门", "门轴": "门", "门栓": "门",
}
# ----------------------------------------------------------------------------
# 【核心判据：这个标签能不能落到音效/配乐上？】——名词不发声，声学事实才发声。
#   A 自然/天气：雨/风/海/雷… 有明确环境音源与铺底 → 标（受 env_ok 配合词闸门）。
#   B 功能场所：教堂/酒馆/战场/森林/洞穴… 有可辨识的环境声或音乐色彩 → 标。
#   C 声学空间：只有「内 / 外」会改变混响、封闭感 → 标 室内 / 室外。
#     街道/人行道/小巷 = 明确室外声学空间 → 标室外（见 _RULE_PLACE ①）；
#     房间/地下室 = 封闭空间 → 标室内；办公室/机房/车间 = 带明确声源的功能室内空间 → 单列，
#     因为三者声音截然不同（人声电话 / 机器低鸣 / 金属撞击），并成一档会检索错素材。
#     「半夜的办公室没声音」交给下游判断（模型 + 评审页用户），规则层只认空间属性。
#   D 【建筑物名称一律不标】塔/城/楼/大厦/城墙…
#     无论是组织名（九环高塔）、专名（太原城）、头衔（塔主/城主）、动作对象
#     （"那几座高塔活了过来"），还是真实物理建筑（"那几座塔"），
#     都不产生任何音效或配乐信息 —— 判断它属于哪一种毫无意义，故整类标签删除。
#     前后/左右/上下同理：不单独产出标签，其声学差异已由 A/B/C 承载。
#     ★街道不属于建筑物：它不在建筑物内部，是室外声学空间，走 C 标室外。
#   E 【行政区划/地名专名一律不标】国家/省/市/乡镇/区/城市名（"小镇叫X，位于Y，
#     隶属Z""首都巴黎是法国的中心城市"）——命名、区位、隶属都是抽象信息，不发声。
#     ★但「这座城市人声鼎沸」「小镇热闹无比」有音效：声音来自「人声鼎沸」这个
#     声学活动（→ 人群），不是来自「城市/小镇」这个词。名词不发声，声学活动才发声。
#     按书 places 表保留参数兼容旧配置，但不再输出 env 标签。
# ----------------------------------------------------------------------------
_RULE_ENV = {
    # A 自然 / 天气 / 时间（环境音源与铺底）
    # 【发声判据】只收真正能发出环境声的现象。纯视觉/静态自然现象（雾、冰、
    # 霞光、日月星光）不发声，不进本表：它们会被下游当成「环境音景素材」
    # 去检索音效站，给出根本不存在的声。其氛围职责由 tone_layer 氛围词表承担
    # （浓雾→诡谲、月光→诡谲），与本表是两条通路，删掉不影响配乐氛围判断。
    # 发声型词（风雨雷火海河湖火山）另受 sound_source.env_ok 配合词闸门约束。
    # 【闪电例外】闪电本身是光，但自然界与生活中的闪电必然伴随雷声（视觉影响
    # 听觉的少数例子），故映射为「雷」→ 检索打雷音效，而不是自造「闪电声」。
    # 【雪/时间/山裸字不收】雪是名词，踩雪声归脚步（见 _rule_tag）；夜/黎明/黄昏/
    # 清晨是时间属性，声音来自其所在环境（室外/室内），不是时间本身；山是名词，
    # 只认带配合词的方位（山脚/山腰/山上/山道，见 _RULE_PLACE），裸「山」不发声。
    "雨": "雨", "风": "风", "雷": "雷", "闪电": "雷", "火": "火",
    "海": "海", "浪": "海", "河": "河", "湖": "湖",
    "火山": "火山", "暴风雨": "暴风雨",
    # B 功能场所（裸词即表空间）
    "森林": "森林", "树林": "森林", "沙漠": "沙漠", "战场": "战场", "市场": "市场",
    "酒馆": "酒馆", "教堂": "教堂", "宫殿": "宫殿", "城堡": "城堡",
    "悬崖": "悬崖", "平原": "平原", "草原": "草原", "沼泽": "沼泽",
    # B2 声学活动：不是名词发声，而是这句话里有「有声音的事实」。
    # 只收明确的人群/热闹活动，且必须配合词出现（由 _RULE_ACTIVITY 闸门判定）。
    # 行政区划/地名（城市/小镇）本身没有词条，不会标。
    # B3 带明确声源的功能室内空间：三者声音不同，单列便于检索正确素材。
    "办公室": "办公室", "写字楼": "办公室", "办公区": "办公室",
    "机房": "机房", "服务器机房": "机房", "数据中心": "机房",
    "车间": "车间", "厂房": "车间", "工厂": "车间",
    # 洞穴系列（复合词，避免「空洞」误标）
    "洞穴": "洞穴", "山洞": "洞穴", "岩洞": "洞穴", "地洞": "洞穴", "洞窟": "洞穴",
    "溶洞": "洞穴", "幽洞": "洞穴", "魔洞": "洞穴", "秘洞": "洞穴", "深洞": "洞穴",
    "枯洞": "洞穴", "古洞": "洞穴", "洞天": "洞穴",
}

# 【永久不收】的建筑物/行政区位词：它们不携带音效信息，组织名/专名/头衔/真实建筑一视同仁。
# 留档供诊断与回归测试核对，勿加回 _RULE_ENV 或 _RULE_PLACE。
BARE_BUILDING_TERMS = [
    "塔", "城", "楼", "大厦", "高楼", "大楼", "楼房",
    "高塔", "塔楼", "钟塔", "灯塔", "魔法塔", "古塔", "石塔", "铁塔", "箭塔",
    "瞭望塔", "了望塔", "钟楼", "城市", "城墙", "城门", "古城", "都城", "王城",
    "城池", "城楼", "塔尖", "塔身", "塔基",
]

# 声学空间 / 自然地理后缀：只有这些能落到实际音效上。
# 【没有任何一条规则会输出 塔 / 城 / 楼 / 街道】—— 建筑物名称不产生音效标签。
_RULE_PLACE = {
    # ① 内 / 外：改变混响与封闭感，统一收敛到两个声学空间标签
    "屋内": "室内", "屋里": "室内", "房内": "室内", "房里": "室内", "房间里": "室内",
    "室内": "室内", "地下室": "室内", "地窖": "室内", "门内": "室内", "院内": "室内",
    "塔内": "室内", "塔里": "室内", "塔楼里": "室内", "塔楼内": "室内", "高塔内": "室内",
    "高塔里面": "室内", "塔里面": "室内", "殿内": "室内", "宫里": "室内",
    "教堂内": "室内", "教堂里": "室内", "教堂里面": "室内",
    "城堡内": "室内", "城堡里": "室内",
    "楼内": "室内", "楼里": "室内", "楼房里": "室内",
    "大楼内": "室内", "大厦内": "室内", "大厦里": "室内", "大厦里面": "室内",
    "屋外": "室外", "房外": "室外", "门外": "室外", "院外": "室外", "室外": "室外",
    "塔外": "室外", "塔楼外": "室外", "高塔外": "室外", "高塔外面": "室外",
    "塔外面": "室外", "殿外": "室外", "宫外": "室外",
    "教堂外": "室外", "教堂外面": "室外", "城堡外": "室外",
    "楼外": "室外", "大楼外": "室外", "大厦外": "室外",
    # 【室外声学空间】街道/人行道/小巷不在建筑物内部，是明确的室外环境，
    # 需要环境铺底（车流、脚步、人声远景）。只收泛称与功能性室外空间，
    # 具体街道专名（坞城路、范德尔大街）仍不按地名标注——声学事实才是判据。
    "街道": "室外", "街上": "室外", "街头": "室外", "街边": "室外",
    "人行道": "室外", "小巷": "室外", "巷子": "室外", "巷口": "室外",
    "路口": "室外", "广场": "室外", "街角": "室外",
    # ② 自然地理后缀：裸「山」不发声，只有这些带配合词的方位才承载山野环境声
    "山脚": "山", "山顶": "山", "山腰": "山", "山上": "山", "山中": "山",
    "山间": "山", "山谷": "山", "山坡": "山", "山道上": "山", "山路上": "山",
    "林间": "森林", "林中": "森林", "林边": "森林",
    "湖边": "湖", "湖畔": "湖", "湖岸": "湖", "河畔": "河", "河岸": "河", "河边": "河",
    "海边": "海", "海岸": "海", "海滩": "海",
    "洞口": "洞穴", "洞内": "洞穴", "洞里": "洞穴", "洞外": "洞穴",
}
# ----------------------------------------------------------------------------
# 通用负向词表（跨书、与题材无关，确定性、零算力）
# 汉语成语/惯用语借自然物字作比喻，或普通名词恰好含环境字，都会被裸单字规则误收。
# 这类是【通用语言现象】，不必每本书重写；与 Tier2「每本书专名/头衔排除表」分工明确：
#   通用成语比喻 -> 本表；具体书名/人名/组织名/头衔 -> exclusion_terms.json。
# 实测依据：某都市悬疑稿前 2000 行 13 处明确误标中 8 处属此类。
# 注意：只在规则层按【字符区间】剔除，不注入 LLM prompt（3B 对 prompt 长度敏感，
#       加料会过度保守，连真实天气都删掉 —— 实测已验证）。
# ----------------------------------------------------------------------------
GENERIC_NEGATIVE_TERMS = [
    # 风
    "风风火火", "走漏风声", "雷厉风行", "威风", "作风", "风头", "风度", "风格",
    "风险", "风波", "风气", "风口浪尖", "一帆风顺", "风言风语", "风声鹤唳",
    # 雨
    "泪如雨下", "挥汗如雨", "呼风唤雨", "雨后春笋",
    # 山
    "调虎离山", "游山玩水", "开门见山", "人山人海", "山穷水尽", "东山再起", "山盟海誓",
    # 海 / 浪
    "海阔天空", "石沉大海", "海市蜃楼", "浪得虚名",
    # 雾
    "云里雾里", "烟雾弹", "雾里看花", "一头雾水",
    "蒙上一层雾", "蒙着一层雾", "蒙上了一层雾", "眼里蒙雾",
    # 雷
    "如雷贯耳", "大发雷霆", "雷声大雨点小", "像雷劈", "如雷劈",
    # 雪 / 冰
    "雪上加霜", "雪茄", "雪中送炭", "冰天雪地", "冰点", "冷若冰霜",
    "如履薄冰", "冰释前嫌",
    # 火
    "火冒三丈", "火上浇油", "火车站", "火急火燎",
    "灯火", "灯火通明", "灯火阑珊", "怒火", "火气",
    # 街
    "流落街头", "浪迹街头", "街头流浪",
    # 河 / 湖
    "信口开河", "过河拆桥",
    # 跨书通用的「抽象/颜色/触感/地貌」词，含自然物字但不是该自然物
    "脑海", "雨林", "雪白", "雪亮", "冰冷", "冰凉", "火红", "火辣",
]

# 【声学活动词】名词不发声，但这些词本身就是在陈述「有声音的事实」。
# 用户判据：「这座城市人声鼎沸」「小镇热闹无比」肯定有音效——声音来自
# 「人声鼎沸」而非「城市/小镇」；反过来「小镇叫X、位于Y、隶属Z」没有音效。
# 命中即标 env『人群』（环境音景检索词：人群嘈杂/远景人声/叫卖）。
# 只收明确的人群/热闹声学活动，不收「热闹」单字泛用（避免"热闹的讨论"这类抽象）。
ACTIVITY_CUES = [
    "人声鼎沸", "热闹无比", "热闹非凡", "人声嘈杂", "熙熙攘攘", "车水马龙",
    "锣鼓喧天", "沸反盈天", "吵吵嚷嚷", "欢声笑语", "人潮涌动", "万人空巷",
    "喧嚣", "喧闹", "嘈杂", "吆喝声", "叫卖声", "人声喧哗",
]

# 极简 环境/作用域->(作用域,描述词,类型,风格) 启发式（Mock 演示「LLM 能补规则做不了的音乐维度」）
_ROLE_HEURISTIC = [
    ("厮杀", ["情绪", "紧张", "战鼓", "史诗"]), ("雷", ["氛围", "压抑", "电子", "黑暗"]),
    ("雨", ["氛围", "宁静", "钢琴", "氛围"]), ("火", ["情绪", "紧张", "交响乐", "黑暗"]),
    ("教堂", ["氛围", "神圣", "合唱", "神圣"]), ("笑", ["情绪", "开心", "钢琴", "欢快"]),
    ("哭", ["情绪", "悲伤", "独奏大提琴", "伤感"]), ("战场", ["情绪", "紧张", "交响金属", "史诗"]),
    ("龙", ["氛围", "庄严", "交响乐", "史诗"]),
    ("森林", ["氛围", "宁静", "弦乐", "氛围"]), ("洞穴", ["氛围", "诡谲", "电子", "黑暗"]),
    ("宫殿", ["氛围", "庄严", "管风琴", "神圣"]), ("悬崖", ["情绪", "迷茫", "钢琴", "空灵"]),
    ("海", ["氛围", "空旷", "环境音景", "氛围"]),
]


def _gate_actions(actions, text):
    """声源闸门：名词不发声（规则层与模型输出共用同一判据）。

    用户判据：音效出自动作、环境、氛围、情绪，不出自名词。
    「龙」出现在句子里只是声源，必须有吼/振翅/落地/吐息这类发声行为，
    才折算成一条音效；台词提到、种族名、比喻、静态描写一律不出声。
    """
    kept = []
    for a in actions or []:
        if sound_source.is_source(a):
            if not sound_source.resolve(a, text):
                continue
        elif sound_source.blocked_out(a, text):
            continue          # 「风声走漏」「细碎的光」这类引申义
        kept.append(a)
    return kept


def _rule_tag(text, exclusions=None, place_terms=None):
    """规则预筛 + Tier2 名词排除（每本书专有名词/头衔表）。
    exclusions: list[str]，若某关键词命中区间整体落在某排除词区间内，则剔除
    （如 '刘海齐' 含 '海'、'海军' 含 '海'）。可处理一行内多次出现。
    place_terms: 兼容旧配置保留，但【不再产生任何 env 标签】——
    城市/街道专名与建筑物名一样，不携带音效或配乐信息。"""
    # 每本书专名排除表 + 通用成语/惯用语负向表（按字符区间剔除，二者互补）
    exclusions = list(exclusions or []) + GENERIC_NEGATIVE_TERMS
    ex_spans = []
    for term in exclusions:
        if not term:
            continue
        start = 0
        while True:
            i = text.find(term, start)
            if i == -1:
                break
            ex_spans.append((i, i + len(term)))
            start = i + 1
    def good(s, e):
        for es, ee in ex_spans:
            # ① 命中整体落在排除词内（如 '刘海齐' 里的 '海'）
            if es <= s and e <= ee:
                return False
            # ② 命中的【首字】落在排除词内、但词尾越出（专名 + 方位/语法后缀）：
            #    如 '九环高塔' + '塔内/塔上的…'，首字'塔'属于专名，后缀只是语法成分，剔除。
            #    真实地点专名走 places 表，不放 exclude，因此不会误伤真实位置。
            if es <= s < ee:
                return False
        return True
    actions, envs = [], []
    for kw, tag in _RULE_ACTION.items():
        start = 0
        while True:
            i = text.find(kw, start)
            if i == -1:
                break
            if good(i, i + len(kw)) and tag not in actions:
                actions.append(tag)
            start = i + 1
    # 【声源闸门】名词不发声：龙/马/玻璃只是声源，必须与本行的发声行为共现，
    # 才折算成音效。台词提到、专名、比喻、静态描写一律不出声。
    # 唯一真源：sound_source.py（拿不到它的原因时宁可不标）。
    actions = _gate_actions(actions, text)
    # 【雪不是声源，落在脚步上】踩雪的声本质是「脚步声 + 雪被踩到的声音」。
    # 只有「雪/雪地/积雪」与明确行走动词共现时才补脚步，裸「雪」不发声。
    # 先剔除「雪白/雪亮」这类颜色形容词，别让「踩着雪白的玉足」误判成踩雪。
    snow_text = re.sub(r"雪(?:白|亮)", "", text)
    snow_step = re.search(r"雪(?:地|上|中|里)|积雪", snow_text) or re.search(
        r"(?:踏|踩|趟|涉)着?雪|雪(?:被|已)?踩|雪地上.{0,6}(?:走|行)", snow_text)
    if snow_step and re.search(r"走|行|踩|踏|跋|迈|跨|奔|跑|挪|淌|趟", snow_text):
        if "脚步" not in actions:
            actions.append("脚步")
    # 环境规则 = 自然音源 + 功能场所 + 声学空间；不含任何建筑物/地点名称。
    env_rules = list(_RULE_ENV.items()) + list(_RULE_PLACE.items())
    # 「往地下室外走去」里「室外@3」落在「地下室@1..4」内部：室内复合词被切出室外。
    # 更长的室内方位词优先，命中起点落在这些词区间内时，禁止产出『室外』。
    _INDOOR_LONGER = ("地下室", "房间里", "屋子里", "教室内", "办公室内", "机房内")
    _indoor_spans = [(m.start(), m.end()) for w in _INDOOR_LONGER
                     for m in re.finditer(re.escape(w), text)]
    for kw, tag in env_rules:
        start = 0
        while True:
            i = text.find(kw, start)
            if i == -1:
                break
            covered = tag == "室外" and any(s <= i < e for s, e in _indoor_spans)
            if good(i, i + len(kw)) and not covered and tag not in envs:
                envs.append(tag)
            start = i + 1
    # 【环境闸门】风/雨/雷/火/海不是「出现即成立」：要看有没有配合词
    # （吹/刮/起/大/强/烈/风雨交加）。凭空一个「风」字不算有风声。
    # 森林/教堂/夜晚/洞穴这类空间属性不受影响（sound_source.env_ok 直接放行）。
    envs = [e for e in envs if sound_source.env_ok(e, text)]
    # 【声学活动闸门】名词不发声，声学活动才发声：「城市人声鼎沸」「小镇热闹无比」
    # 标『人群』（声音来自活动，不是地名）；纯地名/区位/隶属描述没有活动词，不标。
    # 同样走 good()：被负向表整词剔除的活动词不生效（避免成语/专名误命中）。
    for cue in ACTIVITY_CUES:
        start = 0
        while True:
            i = text.find(cue, start)
            if i == -1:
                break
            if good(i, i + len(cue)) and "人群" not in envs:
                envs.append("人群")
                break
            start = i + 1
    return actions, envs


# ----------------------------------------------------------------------------
# Prompt 构造（严格 schema + 窄词表，约束小模型）
# ----------------------------------------------------------------------------
def build_messages(slice_lines):
    """返回 (system_text, user_text)，供聊天式后端（llama-server/OpenAI 兼容）使用。"""
    sys_msg = (
        "你是有声书音效/音乐标注助手。下面给出若干小说原文行，每行格式为 `L<行号>: <原文>`。\n"
        "任务：判断每行是否包含【值得配乐/音效】的内容（动作声、物理环境声、明显氛围）。\n"
        "只输出**确实包含**相关内容的行；纯对话、无场景/动作/环境描写的行**不要输出任何元素**。\n\n"
        "输出**严格 JSON 数组**，每个元素：\n"
        "{\"line\":<行号整数>, \"action\":[<动作音效词>], \"env\":[<环境词>], "
        "\"role\":\"<环境|氛围|情绪|空>\", \"role_word\":\"<描述词或空>\", "
        "\"bgm_type\":\"<类型或空>\", \"bgm_genre\":\"<风格或空>\"}\n\n"
        "【最严格规则】\n"
        "1. action/env/role/role_word/bgm_type/bgm_genre 的【每一个】词都必须严格来自下方词表，【绝不可自造词】；\n"
        "2. action/env 必须是本行【确实作为场景声/物理环境出现】的标签；比喻、专有名词（组织/人名/国名）、抽象概念不得计入；无则对应列表为 []；\n"
        "   【名词不算音效】龙、马、玻璃、金属、门都是名词，本身不是声音。台词提到、壁画上画着、"
        "种族名/专名、静态描写（「鳞片很美」）都不计入；只有真的发出声音才计入（龙吼、马蹄、玻璃碎裂）。\n"
        "3. 作用域 role 三选一（环境=有源可听的音乐；氛围=场景总体感觉；情绪=角色内心）；无则 role=\"\"、role_word=\"\"；"
        "bgm_type 与 bgm_genre 无则 \"\"。【禁止给每行硬配 BGM】。\n\n"
        "动作音效词表: " + "/".join(ACTION_VOCAB) + "\n"
        "环境词表: " + "/".join(ENV_VOCAB) + "\n"
        "【作用域怎么选，按这个优先级】环境 > 情绪 > 氛围。\n"
        "① 场景里明确写了演奏/弹奏/播放/歌唱/吟唱（有乐器或音源在场）→ 环境，"
        "这一条压过情绪：音乐是场景里发出来的，角色怕不怕都不改变；\n"
        "② 有明确情绪词（恐惧/开心/紧张/愤怒/悲伤/迷茫…）→ 情绪；\n"
        "③ 两者都没有时，必须按场景要素判氛围（阳光/花香/天气/市集/神殿/废墟/"
        "空间开阔或逼仄…）——没有明确情绪不等于没有音乐理由，不要留空；\n"
        "④ 连场景要素都没有（纯对白、纯说明、系统面板）才留空。\n"
        "作用域词表: " + "/".join(ROLE_VOCAB) + "\n"
        "作用域-环境 描述词: " + "/".join(ROLE_ENV_WORDS) + "\n"
        "作用域-氛围 描述词: " + "/".join(ROLE_ATMO_WORDS) + "\n"
        "作用域-情绪 描述词: " + "/".join(ROLE_EMO_WORDS) + "\n"
        "音乐类型词表: " + "/".join(BGM_TYPE_VOCAB) + "\n"
        "音乐风格词表: " + "/".join(BGM_GENRE_VOCAB) + "\n" + _BGM_TYPE_RULE +
        "【示例】\n"
        "输入：\n"
        "L1: 夜风穿过森林，远处传来狼嚎。\n"
        "L2: \"你来了。\"他轻声说道。\n"
        "L3: 教堂的钟声敲响，神圣而肃穆。\n"
        "L4: 壁画上画着九条龙，鳞片闪着暗光。\n"
        "输出：\n"
        "[{\"line\":1,\"action\":[\"狼\"],\"env\":[\"风\",\"森林\"],\"role\":\"\",\"role_word\":\"\",\"bgm_type\":\"\",\"bgm_genre\":\"\"},"
        "{\"line\":3,\"action\":[\"钟声\"],\"env\":[\"教堂\"],\"role\":\"氛围\",\"role_word\":\"神圣\",\"bgm_type\":\"合唱\",\"bgm_genre\":\"神圣\"}]\n"
        "（注意 L2 是纯对话，不输出；L4 只是画上有龙、没有龙发声，action 必须为空。）\n\n"
        "只输出 JSON 数组，不要任何解释文字。"
    )
    user_msg = "\n".join(f"L{ln}: {tx}" for ln, tx in slice_lines)
    return sys_msg, user_msg


def build_prompt(slice_lines):
    """单字符串 prompt（供 ctransformers 等补全式后端）。"""
    sys_msg, user_msg = build_messages(slice_lines)
    return f"{sys_msg}\n\n原文：\n{user_msg}\n\nJSON："


# ----------------------------------------------------------------------------
# 后端接口（统一 complete(prompt)->str）
# ----------------------------------------------------------------------------
class CtransformersBackend:
    """真实本地模型后端（ctransformers 已验证可导入）。"""
    def __init__(self, model_path, gpu_layers=0, context_length=4096, max_new_tokens=600, temperature=0.1):
        from ctransformers import AutoModelForCausalLM
        self.max_new_tokens = max_new_tokens
        self.temperature = temperature
        # 尝试 GBNF grammar 约束 JSON（小模型更稳定）；失败则忽略
        grammar = _gbnf_grammar()
        try:
            self.model = AutoModelForCausalLM.from_pretrained(
                model_path, model_type="qwen2", gpu_layers=gpu_layers,
                context_length=context_length, grammar=grammar)
        except Exception:
            self.model = AutoModelForCausalLM.from_pretrained(
                model_path, model_type="qwen2", gpu_layers=gpu_layers,
                context_length=context_length)

    def complete(self, system_text, user_text, grammar=None):
        prompt = f"{system_text}\n\n原文：\n{user_text}\n\nJSON："
        _M_T0 = time.time()
        try:
            out = self.model(prompt, max_new_tokens=self.max_new_tokens,
                             temperature=self.temperature, stop=["\n\n原文"])
        except Exception:
            _meter.record("", system_text, user_text, ok=False,
                          secs=time.time() - _M_T0)
            raise
        _meter.record("", system_text, user_text, ok=True,
                      secs=time.time() - _M_T0)
        return out


class MockBackend:
    """同接口的 mock：跑规则预筛 + 情绪启发式，输出符合 schema 的 JSON。
    用于在没有权重时验证全链路，并演示 LLM 相对规则多出来的「情绪/BGM」能力。"""
    def __init__(self):
        pass

    def complete(self, system_text, user_text, grammar=None):
        # 从 user_text 抽取 L<num>: 行
        lines = re.findall(r"L(\d+):\s*(.*)", user_text)
        out = []
        for ln, tx in lines:
            actions, envs = _rule_tag(tx)
            role, role_word, bgm_type, bgm_genre = "", "", "", ""
            if actions or envs:  # 只在有动作/环境时才推断作用域，模拟「语义判断」
                r, w, t, g = _mock_role(tx)
                role, role_word, bgm_type, bgm_genre = r, w, t, g
            if actions or envs or role_word:
                out.append({"line": int(ln), "action": actions, "env": envs,
                            "role": role, "role_word": role_word,
                            "bgm_type": bgm_type, "bgm_genre": bgm_genre})
        return json.dumps(out, ensure_ascii=False)


class LocalServerBackend:
    """连接本地 llama-server.exe（OpenAI 兼容 HTTP）。无需 Python 轮子，最稳的实测路径。
    用法：先 `llama-server.exe -m 模型.gguf -p 8080`，本后端 POST 到 /v1/chat/completions。"""
    def __init__(self, base_url="http://127.0.0.1:8080/v1", model="local",
                 temperature=0.0, max_tokens=1500, timeout=180, api_key=""):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.api_key = api_key or ""
        # llama.cpp 的 grammar 字段是本地扩展，云服务会因未知字段直接 400。
        # 只在连本机时用它，其他情况靠提示词要求 JSON。
        self.grammar_ok = ("127.0.0.1" in self.url) or ("localhost" in self.url)
        # DeepSeek 的 flash / v4-pro 默认开思考：最终答案在 content，
        # 思维链在 reasoning_content。不关这个开关时 content 为空、
        # max_tokens 全烧在思维链上——判断层拿到空串，整章按规则出（实测）。
        # 官方开关 thinking.type=disabled 只对 DeepSeek 发；llama.cpp 不认。
        _m = (model or "").lower()
        self.deepseek = ("deepseek.com" in self.url.lower()
                         or _m.startswith("deepseek"))
        # Hy4 flash（腾讯 TokenHub）默认 reasoning_effort=high 开思考，答案在
        # content、思维链在 reasoning_content。TokenHub 是聚合平台（同一地址
        # 还能调 DeepSeek/GLM/Kimi），必须按模型名认，不能按地址认。
        # 关思考发顶层 reasoning_effort=no_think；本地 vLLM 走的是
        # chat_template_kwargs.reasoning_effort，具体以 TokenHub 实测为准。
        self.hy4 = _m.startswith("hy4") or _m.startswith("hunyuan")

    def _headers(self):
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            h["Authorization"] = "Bearer " + self.api_key
        return h

    @staticmethod
    def _note_usage(resp):
        """把响应体里的 usage 记进 meter。没有 usage 就什么都不做。

        只取两个整数，不碰任何正文：文稿不出本机这条底线在这里也成立。
        三家供应商字段名一致（OpenAI 兼容），但给不给全看实现——
        缺的那一项留 None，不拿估算补（补了反而对不上工作台）。
        """
        u = (resp or {}).get("usage") or {}
        _meter.record_tokens(u.get("prompt_tokens"), u.get("completion_tokens"))

    def complete(self, system_text, user_text, grammar=None):
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_text},
                {"role": "user", "content": user_text},
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        # llama.cpp 的 /v1/chat/completions 接受 GBNF grammar：
        # 用受约束解码把小模型锁在词表内，零训练即可消除造词/格式跑偏。
        if grammar and self.grammar_ok:
            payload["grammar"] = grammar
        if self.deepseek:
            payload["thinking"] = {"type": "disabled"}
        elif self.hy4:
            payload["reasoning_effort"] = "no_think"
        else:
            # 本地 Qwen3.5 默认也开思考（12-02 实测：content 为空、答案全在
            # reasoning_content 里，判定一律失败）。llama.cpp 认的是模板参数，
            # 传 enable_thinking=false 后 1.9s→0.3s 且直接出 JSON。
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.url, data=data, headers=self._headers())
        _M_T0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                resp = json.loads(r.read().decode("utf-8"))
            msg = resp["choices"][0]["message"]
            content = msg.get("content") or ""
            # 别的推理模型也可能只回思维链。宁可报错让上层计失败并可见，
            # 也不要把思维链当答案喂给解析（那会静默出规则结果）。
            if not content and msg.get("reasoning_content"):
                raise RuntimeError(
                    "模型只返回了思考内容、没有最终答案（reasoning_content）。"
                    "请在设置里换用非推理模型，或关掉接口的思考模式。")
            _meter.record("", system_text, user_text, ok=True,
                          secs=time.time() - _M_T0)
            self._note_usage(resp)
            return content
        except urllib.error.HTTPError as ex:
            # 卡密模式的 Key 由服务端按卡下发；上游 401/403 先静默重取一次，
            # 用新 Key 重试；仍失败才报错（服务端换 Key 时用户无感）。
            if int(getattr(ex, "code", 0) or 0) in (401, 403) and self.api_key:
                try:
                    import settings as _S
                    new_key = _S.refresh_card_key()
                except Exception:
                    new_key = ""
                if new_key and new_key != self.api_key:
                    self.api_key = new_key
                    req2 = urllib.request.Request(
                        self.url, data=data, headers=self._headers())
                    try:
                        with urllib.request.urlopen(req2, timeout=self.timeout) as r:
                            resp = json.loads(r.read().decode("utf-8"))
                        msg = resp["choices"][0]["message"]
                        content = msg.get("content") or ""
                        if content:
                            self._note_usage(resp)
                            return content
                    except Exception:
                        pass
            # HTTPError 是 URLError 的子类，过去被 `except Exception: return "[]"`
            # 一并吞掉：服务挂掉时每片都返回空，下游当成"无配乐"用默认词补齐，
            # 于是照样生成一份看着正常的稿子（实测 502 时整章退化）。这里必须报错。
            body = ""
            try:
                body = ex.read().decode("utf-8", "ignore")[:200]
            except Exception:
                pass
            _meter.record("", system_text, user_text, ok=False,
                          secs=time.time() - _M_T0)
            raise RuntimeError(
                "模型服务返回 HTTP %s：%s\n"
                "请检查「设置」里的接口地址、模型名与 Key，或确认本地模型服务还在运行。"
                % (ex.code, body or ex.reason)) from ex
        except (urllib.error.URLError, TimeoutError, ConnectionError) as ex:
            # 网络抖动类：重试两次，仍失败则报错——不做"静默返回空"。
            _meter.record("", system_text, user_text, ok=False,
                          secs=time.time() - _M_T0)
            last = ex
            for _ in range(2):
                time.sleep(1)
                try:
                    with urllib.request.urlopen(req, timeout=self.timeout) as r:
                        resp = json.loads(r.read().decode("utf-8"))
                except urllib.error.HTTPError as ex2:
                    raise RuntimeError("本地服务返回 HTTP %s：%s"
                                       % (ex2.code, ex2.reason)) from ex2
                except (urllib.error.URLError, TimeoutError, ConnectionError) as ex2:
                    last = ex2
            raise RuntimeError("连不上模型服务（%s）：%s\n"
                               "请在「设置」里核对接口地址与模型，或改用本地模型。"
                               % (self.url, last)) from last


def build_backend(model_path=None, server_url=None, api_key="", model="", timeout=180):
    """server_url 给定 -> HTTP 后端（本地 llama-server 或任何 OpenAI 兼容云服务）；
    model_path 为 .gguf -> ctransformers；否则 Mock。"""
    if server_url:
        return LocalServerBackend(base_url=server_url, api_key=api_key,
                                  model=model or "local", timeout=timeout)
    if model_path and os.path.exists(model_path):
        return CtransformersBackend(model_path)
    return MockBackend()


# ----------------------------------------------------------------------------
# 切片 + 解析 + 合并
# ----------------------------------------------------------------------------
def make_slices(lines, max_chars=800):
    """lines: list[str]（全局行号从1开始由调用方维护）。返回 [[(ln,tx),...],...]"""
    slices, cur, cur_len, ln = [], [], 0, 0
    for i, tx in enumerate(lines, start=1):
        t = tx.strip()
        if not t:
            continue
        if cur and cur_len + len(t) > max_chars:
            slices.append(cur); cur, cur_len = [], 0
        cur.append((i, t)); cur_len += len(t)
    if cur:
        slices.append(cur)
    return slices


# ----------------------------------------------------------------------------
# 混合架构（规则抓 action/env -> 只对命中行调模型补 mood/bgm）
# 实测验证：1.5B 模型在「从零抽取+严格词表」上不可用（幻觉/不守词表），
# 但把任务收窄为「在给定 action/env 基础上只做 情绪/BGM 分类」时，1.5B 表现正确且在词表内。
# ----------------------------------------------------------------------------
def rule_tag_all(lines, exclusions=None, place_terms=None):
    """对全文做规则预筛，返回 [(ln, tx, action, env), ...] 仅含命中行。"""
    out = []
    for i, tx in enumerate(lines, start=1):
        t = tx.strip()
        if not t:
            continue
        a, e = _rule_tag(t, exclusions, place_terms)
        if a or e:
            out.append((i, t, a, e))
    return out


def load_exclusions(path="exclusion_terms.json", book=None):
    """加载每本书的专有名词/头衔排除表（Tier2）。文件不存在返回 []。

    支持两种结构：
      - 纯列表 / {"exclusions": [...]}：全书通用；
      - {"books": {"书名关键字": [...], ...}, "default": [...]}：按输入文件名
        模糊匹配自动选表（对应「每本书单独判断」），匹配不到则用 default。
    排除词同时用于：①规则层按字符区间剔除误命中（人名/地名/成语比喻里含环境字）；
                    ②注入 LLM prompt 强化语义校验。"""
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    if isinstance(data, list):
        return [str(x) for x in data if x]
    if not isinstance(data, dict):
        return []
    if isinstance(data.get("books"), dict):
        if book:
            for key, terms in data["books"].items():
                if key and key in book:
                    return [str(x) for x in terms if x]
        return [str(x) for x in data.get("default", []) if x]
    return [str(x) for x in data.get("exclusions", []) if x]


def load_place_terms(path="exclusion_terms.json", book=None):
    """加载每本书【真实地点专名】补充表（与排除表同一 JSON）。
    结构：{"places": {"书名关键字": ["太原", "坞城路", ...]}, "places_default": [...]}，
    也支持 {"places": [...]} 全书通用。命中即输出 env『街道』。
    用途：真正交代地点时，行文往往直接写城市/街道名，而非『城/塔/楼』这类建筑物泛称。"""
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    pl = data.get("places")
    if isinstance(pl, list):
        return [str(x) for x in pl if x]
    if isinstance(pl, dict):
        if book:
            for key, terms in pl.items():
                if key and key in book:
                    return [str(x) for x in terms if x]
        return [str(x) for x in (data.get("places_default") or []) if x]
    return []


def make_slices_tagged(tagged, max_chars=800):
    """tagged: [(ln,tx,act,env),...]；按拼接文本长度切片。"""
    slices, cur, cur_len = [], [], 0
    for item in tagged:
        ln, tx, a, e = item
        piece = f"L{ln}: {tx}\n已识别动作: {a} 环境: {e}\n"
        if cur and cur_len + len(piece) > max_chars:
            slices.append(cur); cur, cur_len = [], 0
        cur.append(item); cur_len += len(piece)
    if cur:
        slices.append(cur)
    return slices


def build_messages_hybrid(tagged, exclusions=None):
    """tagged: [(ln,tx,act,env),...]；规则先初筛动作/环境候选，模型再做【校验+三维分类】。
    模型任务：①确认候选动作/环境中哪些是本行真正作为场景声/物理环境出现的（剔除比喻、专有名词、头衔、抽象概念）；
    ②为每行补 作用域(环境/氛围/情绪)+描述词、音乐类型、音乐风格。
    exclusions: 额外强提示本书已确认的专有名词/头衔（任意书名，如机构名/人名），进一步降低漏判。"""
    sys_msg = (
        "你是有声书的【配乐与音效分类器】。下面给出若干小说行，及其已由规则识别的"
        "【候选动作/环境】标签（初筛，可能含误报）。请完成两件事：\n"
        "【任务一·校验动作与环境】只保留候选中【确实作为本行场景声或物理环境出现】的标签；"
        "务必剔除：比喻/形容词（如\"眼里蒙上一层雾\"里的\"雾\"、\"火冒三丈\"里的\"火\"）、"
        "专有名词（组织名/人名/国名/机构名，如\"星海集团\"里的\"海\"、人名\"江雪\"里的\"雪\"）、"
        "头衔（如\"城主\"\"掌门\"里的\"城\"，那是身份不是地点）、抽象概念。"
        "若候选没有合适的，对应列表留空 []。\n"
        "【任务二·三维分类】为每行选择【作用域+描述词】【音乐类型】【音乐风格】：\n"
        "  · 作用域(role) 三选一：环境=音乐在世界里客观存在（有源可听：乐队演奏/音响播放/角色吟唱/环境音源），"
        "不反映角色情绪或氛围；氛围=非实景配乐铺出场景总体感觉（热闹/宁静/压抑…）；"
        "情绪=非实景配乐直接替角色说出内心（开心/悲伤/紧张…）。\n"
        "  · 音乐类型：编制/乐器（交响乐/交响金属/钢琴/弦乐/电子/合唱/管风琴/民谣吉他/战鼓/环境音景/弦乐四重奏/独奏大提琴）\n"
        "  · 音乐风格：叙事属性（史诗/黑暗/氛围/神圣/诡谲/悲壮/伤感/欢快/紧张/空灵/工业/民俗/古典）\n"
        "若该行无明显作用域，role=\"\"、role_word=\"\"；bgm_type 与 bgm_genre 也都=\"\"。"
        "【严禁自造词】，每个词都必须来自下方词表。\n\n"
        + (("【本书已确认专有名词/头衔，候选里出现务必剔除，不得计入动作或环境】："
           + "、".join(exclusions) + "。\n\n") if exclusions else "")
        + "动作音效词表: " + "/".join(ACTION_VOCAB) + "\n"
        "环境词表: " + "/".join(ENV_VOCAB) + "\n"
        "【作用域怎么选，按这个优先级】环境 > 情绪 > 氛围。\n"
        "① 场景里明确写了演奏/弹奏/播放/歌唱/吟唱（有乐器或音源在场）→ 环境，"
        "这一条压过情绪：音乐是场景里发出来的，角色怕不怕都不改变；\n"
        "② 有明确情绪词（恐惧/开心/紧张/愤怒/悲伤/迷茫…）→ 情绪；\n"
        "③ 两者都没有时，必须按场景要素判氛围（阳光/花香/天气/市集/神殿/废墟/"
        "空间开阔或逼仄…）——没有明确情绪不等于没有音乐理由，不要留空；\n"
        "④ 连场景要素都没有（纯对白、纯说明、系统面板）才留空。\n"
        "作用域词表: " + "/".join(ROLE_VOCAB) + "\n"
        "作用域-环境 描述词: " + "/".join(ROLE_ENV_WORDS) + "\n"
        "作用域-氛围 描述词: " + "/".join(ROLE_ATMO_WORDS) + "\n"
        "作用域-情绪 描述词: " + "/".join(ROLE_EMO_WORDS) + "\n"
        "音乐类型词表: " + "/".join(BGM_TYPE_VOCAB) + "\n"
        "音乐风格词表: " + "/".join(BGM_GENRE_VOCAB) + "\n" + _BGM_TYPE_RULE +
        "输出**严格 JSON 数组**，元素：\n"
        "{\"line\":<行号整数>, \"action\":[<校验后动作>], \"env\":[<校验后环境>], "
        "\"role\":\"<环境|氛围|情绪|空>\", \"role_word\":\"<对应描述词或空>\", "
        "\"bgm_type\":\"<类型或空>\", \"bgm_genre\":\"<风格或空>\"}\n\n"
        "【示例】\n"
        "输入：\n"
        "L9: 他拍了拍脸，眼里蒙上一层雾。\n已识别动作: [] 环境: ['雾']\n"
        "L86: 他是【星海集团】的总经理。\n已识别动作: [] 环境: ['海']\n"
        "L102: 教堂的钟声敲响，神圣而肃穆。\n已识别动作: ['钟声'] 环境: ['教堂']\n"
        "输出：\n"
        "[{\"line\":9,\"action\":[],\"env\":[],\"role\":\"\",\"role_word\":\"\",\"bgm_type\":\"\",\"bgm_genre\":\"\"},"
        "{\"line\":86,\"action\":[],\"env\":[],\"role\":\"\",\"role_word\":\"\",\"bgm_type\":\"\",\"bgm_genre\":\"\"},"
        "{\"line\":102,\"action\":[\"钟声\"],\"env\":[\"教堂\"],\"role\":\"氛围\",\"role_word\":\"神圣\",\"bgm_type\":\"合唱\",\"bgm_genre\":\"神圣\"}]\n"
        "（L9 眼里蒙雾是比喻、L86 星海集团是机构名，均非物理环境，剔除。）\n\n"
        "只输出 JSON 数组，不要解释，不要 markdown 代码块。"
    )
    user_lines = [f"L{ln}: {tx}\n已识别动作: {a} 环境: {e}" for (ln, tx, a, e) in tagged]
    return sys_msg, "\n".join(user_lines)


def _parse_role_json(raw, tagged):
    """从模型输出解析 action/env/role/role_word/type/genre，
    返回 {line: (actions, envs, role, role_word, type, genre)}，严格词表过滤。
    带截断恢复：若 JSON 被 max_tokens 切断，尝试截取最后一个完整 item 再补 [] 还原。"""
    s = raw.find("["); e = raw.rfind("]")
    if s == -1 or e == -1 or e <= s:
        return {}
    chunk = raw[s:e + 1]
    try:
        arr = json.loads(chunk)
    except Exception:
        last = chunk.rfind("}")
        if last == -1:
            return {}
        try:
            arr = json.loads(chunk[:last + 1] + "]")
        except Exception:
            return {}
    if not isinstance(arr, list):
        return {}
    valid = {ln for (ln, _, _, _) in tagged}
    text_at = {ln: tx for (ln, tx, _, _) in tagged}
    out = {}
    for item in arr:
        if not isinstance(item, dict):
            continue
        ln = item.get("line")
        if not isinstance(ln, int) or ln not in valid:
            continue
        actions = _gate_actions(
            [x for x in item.get("action", []) if x in ACTION_VOCAB], text_at.get(ln, ""))
        envs = [x for x in item.get("env", []) if x in ENV_VOCAB]
        role = item.get("role", "")
        role_word = item.get("role_word", "")
        if role_word and role_word not in ROLE_WORD_VOCAB:
            role_word = ""
        if role_word:
            if role_word in ROLE_ENV_WORDS:
                role = "环境"
            elif role_word in ROLE_ATMO_WORDS:
                role = "氛围"
            elif role_word in ROLE_EMO_WORDS:
                role = "情绪"
        elif role not in ROLE_VOCAB:
            role = ""
        bgm_type = item.get("bgm_type", "") if item.get("bgm_type", "") in BGM_TYPE_VOCAB else ""
        bgm_genre = item.get("bgm_genre", "") if item.get("bgm_genre", "") in BGM_GENRE_VOCAB else ""
        out[ln] = (actions, envs, role, role_word, bgm_type, bgm_genre)
    return out


def _mock_role(text):
    """Mock：基于关键词给 (role, role_word, type, genre)（仅用于无模型时验证链路）。"""
    role, role_word, bgm_type, bgm_genre = "", "", "", ""
    for kw, (r, w, t, g) in _ROLE_HEURISTIC:
        if kw in text:
            if not role:
                role, role_word = r, w
            if not bgm_type:
                bgm_type = t
            if not bgm_genre:
                bgm_genre = g
    return role, role_word, bgm_type, bgm_genre


def analyze_hybrid(lines, backend, progress=None, exclusions=None, place_terms=None,
                   verify_env=False):
    """混合架构：规则初筛动作/环境候选 -> 模型补【作用域/类型/风格】三维音乐标签。

    【默认 verify_env=False】动作/环境以规则层结果为准，模型对 env 的删减默认不采纳。
    实测依据：3B 小模型删 env 是净负收益——在短书前 2000 行里，纯规则为
    1/13 误标 + 4/4 合理标签，让模型删 env 后误标未减少，却误删了「护城河」「金川东湖」。
    确定性部分交给规则（成语负向表 + 按书排除表），可回归、可复现；
    模型只做它真正擅长且规则做不到的音乐维度分类。
    需要观察模型语义校验效果时，显式传 verify_env=True（或 --verify-env）。
    exclusions: Tier2 每本书名词排除表；place_terms: 本书真实地点专名补充表。"""
    tagged = rule_tag_all(lines, exclusions=exclusions, place_terms=place_terms)
    slices = make_slices_tagged(tagged)
    result_map = {}
    for idx, sl in enumerate(slices):
        if isinstance(backend, MockBackend):
            for (ln, tx, a, e) in sl:
                r, w, t, g = _mock_role(tx)
                result_map[ln] = (a, e, r, w, t, g)
        else:
            # 规则层用完整排除表；prompt 只注入前 12 条 —— 3B 对 prompt 长度敏感，
            # 实测堆料会让小模型过度保守（连真实天气都删掉）。
            raw = backend.complete(*build_messages_hybrid(
                sl, exclusions=(exclusions or [])[:12]))
            result_map.update(_parse_role_json(raw, sl))
        if progress:
            progress(idx + 1, len(slices))
    cues = []
    for (ln, tx, a, e) in tagged:
        ma, me, r, w, t, g = result_map.get(ln, ([], [], "", "", "", ""))
        actions, envs = (ma, me) if verify_env else (a, e)
        cues.append({"line": ln, "action": actions, "env": envs, "role": r, "role_word": w,
                     "bgm_type": t, "bgm_genre": g, "confidence": 0.9, "src": "hybrid"})
    cues.sort(key=lambda c: c["line"])
    return cues


# ----------------------------------------------------------------------------
# 【极窄任务模式 Narrow】为 0.5B/1.5B 这类小模型设计的分工：
#   规则层  -> action / env（确定性，可回归）
#   小模型  -> 只输出【一个】描述词 w（27 选 1 + 空），不做抽取、不做校验、不写解释
#   查表    -> role / bgm_type / bgm_genre 由 w 直接推导（不再让模型生成）
# 输出空间从"7 字段 JSON 数组"压到"1 个词"，小模型几乎不会跑偏；
# 也为后续【蒸馏/微调】留出干净的接口：训练样本就是 (文本行, w) 二元组，
# 用 3B 或人工标注产几千条弱标签即可微调 0.5B 成专用分类器。
# ----------------------------------------------------------------------------
ROLE_WORD_DEFAULT_BGM = {
    "演奏": ("弦乐", "古典"), "播放": ("电子", "氛围"),
    "吟唱": ("合唱", "神圣"), "环境音源": ("环境音景", "氛围"),
    "热闹": ("弦乐", "欢快"), "宁静": ("钢琴", "氛围"),
    "空旷": ("环境音景", "氛围"), "压抑": ("电子", "黑暗"),
    "庄严": ("管风琴", "神圣"), "诡谲": ("电子", "诡谲"),
    "神圣": ("合唱", "神圣"), "温馨": ("钢琴", "古典"),
    "荒凉": ("弦乐", "伤感"), "空灵": ("环境音景", "空灵"),
    "隆重": ("交响乐", "史诗"), "萧索": ("独奏大提琴", "伤感"),
    "开心": ("钢琴", "欢快"), "悲伤": ("独奏大提琴", "伤感"),
    "紧张": ("电子", "紧张"), "恐惧": ("电子", "黑暗"),
    "愤怒": ("交响金属", "史诗"), "释然": ("钢琴", "氛围"),
    "迷茫": ("环境音景", "空灵"), "爱意": ("弦乐", "古典"),
    "决绝": ("战鼓", "史诗"), "狂喜": ("交响乐", "欢快"),
    "悲愤": ("独奏大提琴", "悲壮"),
}


def build_messages_narrow(tagged, no_think=False):
    """极窄任务：每行只选一个描述词，输出纯文本行（不要求 JSON）。
    实测 0.5B 无法稳定输出 JSON 数组（只吐单个对象且会造词），故协议降级为
    `L<行号> <描述词>` 纯文本行；配合 narrow_grammar() 把格式与词表彻底锁死。
    no_think=True：Qwen3 系列默认开启 thinking，需 /no_think 软开关硬关，
    否则 <think> 内容会与 grammar 冲突。Qwen2.5 / Qwen3.5 默认非思考，无需开启。"""
    sys_msg = (
        ("/no_think\n" if no_think else "") +
        "给每一行小说选一个最贴切的描述词，只能从下面这些词里选：\n"
        + "/".join(ROLE_WORD_VOCAB) + "\n"
        "每行输出 `L<行号> <描述词>`，一一对应，不要输出其它文字或解释。\n"
        "示例：L102: 教堂的钟声敲响，神圣而肃穆 -> L102 神圣\n"
    )
    user_lines = [f"L{ln}: {tx}（动作:{'/'.join(a) or '无'} 环境:{'/'.join(e) or '无'}）"
                  for (ln, tx, a, e) in tagged]
    return sys_msg, "\n".join(user_lines)


def narrow_grammar(tagged):
    """GBNF：强制按本片行号逐行输出，且每行只能是词表里的一个词。
    行号/换行/词表都由解码器保证，0.5B 唯一剩下的自由度就是「选哪个词」。
    这是零训练的专用化：把生成模型约束成一个 27 分类器。"""
    words = " | ".join('"' + w + '"' for w in ROLE_WORD_VOCAB)
    seq = ' "\\n" '.join(f'"L{ln} " word' for ln, *_ in tagged)
    return f"root ::= {seq}\nword ::= {words}\n"


_NARROW_LINE_RE = re.compile(r"^\s*L(\d+)\s*[:\s]?\s*(.+?)\s*$")


def _parse_narrow_reply(raw, tagged):
    """按行号对齐 + 词表白名单兜底；漏行/乱序/造词都按「无配乐」保守处理。"""
    valid = {ln for ln, *_ in tagged}
    out = {}
    for line in raw.splitlines():
        m = _NARROW_LINE_RE.match(line)
        if not m:
            continue
        ln = int(m.group(1))
        if ln not in valid:
            continue
        w = next((x for x in ROLE_WORD_VOCAB if x in m.group(2)), "")
        if w:
            out[ln] = w
    return out


def analyze_narrow(lines, backend, progress=None, exclusions=None, place_terms=None,
                   no_think=False):
    """规则定 action/env，小模型只选一个描述词，其余维度查表推导。

    防静默降级：小模型偶尔会整片返回空/乱（实测同一命令连跑 3 次有 1 次某片全漏），
    漏掉的行会被下游当成"无配乐"、用口味档默认词补上，结果文件照常生成但整段被合并。
    所以这里按片核对「期望行数 vs 解析成功行数」，0 命中或命中率过低先重试一次，
    仍不达标就报到 stderr —— 宁可让用户看到告警，也不要静默出一份看着正常的稿子。
    """
    tagged = rule_tag_all(lines, exclusions=exclusions, place_terms=place_terms)
    slices = make_slices_tagged(tagged, max_chars=1000)
    # 后端的 complete 一律传 ""（不改调用方签名），阶段名靠这里钉。
    # 不钉的话这一路全掉进「未标注」，报告里看不出钱花在哪条路上。
    _meter.begin("初步分析")
    result = {}
    low_slices = []
    for idx, sl in enumerate(slices):
        raw = backend.complete(*build_messages_narrow(sl, no_think=no_think),
                               grammar=narrow_grammar(sl))
        got = _parse_narrow_reply(raw, sl)
        rate = len(got) / len(sl) if sl else 1.0
        if rate < 0.6:                     # 整片漏/大面积漏 → 重试一次
            retry = backend.complete(*build_messages_narrow(sl, no_think=no_think),
                                     grammar=narrow_grammar(sl))
            got2 = _parse_narrow_reply(retry, sl)
            if len(got2) > len(got):
                got, rate = got2, len(got2) / len(sl)
        if rate < 0.6:
            low_slices.append((idx + 1, len(sl), len(got), round(rate, 2)))
        result.update(got)
        if progress:
            progress(idx + 1, len(slices))
    if low_slices:
        import sys
        print("[警告] 以下切片模型命中率偏低，相关行会退回默认词（可能合并配乐段）：",
              file=sys.stderr)
        for s in low_slices:
            print("        片 %d/%d：期望 %d 行，解析出 %d 行（%.0f%%）"
                  % (s[0], len(slices), s[1], s[2], s[3] * 100), file=sys.stderr)
        print("        建议重跑该范围；连续出现说明模型/服务不稳。", file=sys.stderr)
    cues = []
    for (ln, tx, a, e) in tagged:
        w = result.get(ln, "")
        if w:
            role = ("环境" if w in ROLE_ENV_WORDS else
                    "氛围" if w in ROLE_ATMO_WORDS else "情绪")
            t, g = ROLE_WORD_DEFAULT_BGM.get(w, ("", ""))
        else:
            role, t, g = "", "", ""
        cues.append({"line": ln, "action": a, "env": e, "role": role, "role_word": w,
                     "bgm_type": t, "bgm_genre": g, "confidence": 0.9, "src": "narrow"})
    cues.sort(key=lambda c: c["line"])
    return cues


def _parse_model_json(raw, slice_lines):
    # 抽取首个 [ 到末个 ] 之间的 JSON
    s = raw.find("["); e = raw.rfind("]")
    if s == -1 or e == -1 or e <= s:
        return []
    try:
        arr = json.loads(raw[s:e + 1])
    except Exception:
        return []
    valid_lines = {ln for ln, _ in slice_lines}
    text_at = dict(slice_lines)
    cues = []
    for item in arr:
        if not isinstance(item, dict):
            continue
        ln = item.get("line")
        if not isinstance(ln, int) or ln not in valid_lines:
            continue
        actions = _gate_actions(
            [x for x in item.get("action", []) if x in ACTION_VOCAB], text_at.get(ln, ""))
        envs = [x for x in item.get("env", []) if x in ENV_VOCAB]
        role = item.get("role", "")
        role_word = item.get("role_word", "")
        if role_word and role_word not in ROLE_WORD_VOCAB:
            role_word = ""
        if role_word:
            if role_word in ROLE_ENV_WORDS:
                role = "环境"
            elif role_word in ROLE_ATMO_WORDS:
                role = "氛围"
            elif role_word in ROLE_EMO_WORDS:
                role = "情绪"
        elif role not in ROLE_VOCAB:
            role = ""
        bgm_type = item.get("bgm_type", "") if item.get("bgm_type", "") in BGM_TYPE_VOCAB else ""
        bgm_genre = item.get("bgm_genre", "") if item.get("bgm_genre", "") in BGM_GENRE_VOCAB else ""
        if actions or envs or role_word:
            cues.append({"line": ln, "action": actions, "env": envs,
                         "role": role, "role_word": role_word,
                         "bgm_type": bgm_type, "bgm_genre": bgm_genre,
                         "confidence": 0.9, "src": "llm"})
    return cues


def analyze_local(lines, backend, progress=None):
    """对全文 lines 跑本地模型，返回 cue 列表。"""
    slices = make_slices(lines)
    all_cues = []
    for idx, sl in enumerate(slices):
        raw = backend.complete(*build_messages(sl))
        cues = _parse_model_json(raw, sl)
        all_cues.extend(cues)
        if progress:
            progress(idx + 1, len(slices))
    # 按行号去重（同一行可能被多片边界重复？不会，切片不重叠）
    all_cues.sort(key=lambda c: c["line"])
    return all_cues


# ----------------------------------------------------------------------------
# GBNF grammar（约束 JSON 结构，降低小模型跑偏概率）
# ----------------------------------------------------------------------------
def _gbnf_grammar():
    return (
        'root ::= "[" (item ("," item)*)? "]"\n'
        'item ::= "{\\"line\\": " int32 "," " \\"action\\": " arr "," " \\"env\\": " arr '
        '"," " \\"role\\": " string "," " \\"role_word\\": " string "," '
        '\\"bgm_type\\": " string "," " \\"bgm_genre\\": " string "}"\n'
        'arr ::= "[" (string ("," string)*)? "]"\n'
        'int32 ::= "-"? [0-9]+\n'
        'string ::= "\\"" [^"\\\\]* "\\""\n'
    )


# ----------------------------------------------------------------------------
# 自测（假 response，不联网、不花钱）
# ----------------------------------------------------------------------------
def selftest():
    """收口点自测：两条**成功返回**路径都必须把 usage 记进 meter。

    主路径与 401 换 Key 后的重连路径都要记——只记主路径的话，长跑里
    换过 Key 的那些调用就对不上模型工作台（用户 12-10 的对账要求）。
    """
    import json as _j
    import urllib.error as _e
    import urllib.request as _u

    import meter as _m

    payload = {"choices": [{"message": {"content": '{"1":"甲"}'}}],
               "usage": {"prompt_tokens": 1234, "completion_tokens": 56}}

    class _Resp(object):
        def __init__(self, obj):
            self._b = _j.dumps(obj, ensure_ascii=False).encode("utf-8")

        def read(self):
            return self._b

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake_urlopen(obj, raise_first=None):
        calls = {"n": 0}

        def _f(req, timeout=None):
            calls["n"] += 1
            if raise_first is not None and calls["n"] == 1:
                raise raise_first
            return _Resp(obj)

        return _f

    orig = _u.urlopen

    # ① 主路径
    _m.reset()
    be = LocalServerBackend(base_url="http://127.0.0.1:8080/v1", model="t", timeout=5)
    _u.urlopen = _fake_urlopen(payload)
    try:
        out = be.complete("系统", "用户")
    finally:
        _u.urlopen = orig
    assert out == '{"1":"甲"}', out
    snap = _m.snapshot()
    assert snap["prompt_tokens"] == 1234, snap
    assert snap["completion_tokens"] == 56, snap
    assert snap["tokens_reported"] == 1, snap

    # ② 401 换 Key 后重连成功，也必须记 usage
    _m.reset()
    import settings as _S
    _S.refresh_card_key = lambda email=None: "新Key"
    be2 = LocalServerBackend(base_url="http://127.0.0.1:8080/v1",
                             model="t", timeout=5, api_key="旧Key")
    _u.urlopen = _fake_urlopen(
        payload, raise_first=_e.HTTPError("http://x", 401, "unauthorized", {}, None))
    try:
        out2 = be2.complete("系统", "用户")
    finally:
        _u.urlopen = orig
        _S.refresh_card_key = lambda email=None: ""
    assert out2 == '{"1":"甲"}', out2
    snap = _m.snapshot()
    assert snap["prompt_tokens"] == 1234, snap
    assert snap["completion_tokens"] == 56, snap

    # ③ 分析阶段必须自己标阶段名：后端 complete 传的是 ""，
    # 不标就会全掉进「未标注」，报告里分不出是哪条路花的钱。
    _m.reset()

    class _Echo(object):
        def complete(self, system_text, user_text, grammar=None):
            _m.record("", system_text, user_text, ok=True)
            return ""

    _u.urlopen = _fake_urlopen(payload)
    try:
        # 命中率告警是故意的（假后端返回空），不该污染自测输出
        import contextlib
        import io as _io
        with contextlib.redirect_stderr(_io.StringIO()):
            analyze_narrow(["雷声滚滚，脚步急促。"], _Echo())
    finally:
        _u.urlopen = orig
    assert set(_m.snapshot()["by_stage"]) == {"初步分析"}, _m.snapshot()
    print("local_analyze selftest: 通过")


if __name__ == "__main__":
    selftest()
