#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""穿插稿 v2 的发声事件规则层（纯标准库、零算力、不占显卡）。

范式变更：v1 是「抽象标签命中即出声」，会把「黑色碎发」判成碎裂、
「玻璃棺材般的器皿」判成玻璃碰撞、「冬狼标本」判成狼嚎。
v2 改为「叙述里出现**发声动作**才出声」，且每个声音都带原文依据。

输入只吃 `parse_script_docx.py` 的 `action_text`（对白／系统面板／OS 心声已剥离）。
输出：`{行号: {"sounds":[...], "evidence":[...]}}` + 场景列表。

三层确定性判据：
  1. 事件动词表 → 具象声音（含能量／魔法等非实录设计类音效）
  2. 分句级语境过滤：假设／否定／比喻不出声（L52「想抓住」、L109「犹如刀刃」）
  3. 人声归属：主配角笑哭喊交声音演员；只有龙套才作为音效

不动 0.6B / 27 词表 / GBNF / 参考档 —— 与 A（不训练）不冲突。
"""
import re

import scene_map

# ---------------------------------------------------------------------------
# 1. 语境过滤（按分句，不是整行）
#    反例：某行「如刀刃切开豆腐般，缓慢又坚定地插入了……」——
#    前半是比喻要挡，后半是真实动作要留。
# ---------------------------------------------------------------------------
HYPOTHESIS = re.compile(
    r"想|要是|如果|假如|本想|差点|没能|并没有|似乎|似是|像是|就像|仿佛|"
    r"怀疑|恐怕|也许|或许|可能|很难|难以|没等|没再|不再|未能|并未|"
    r"曾经|将要|可见|说不定")
SIMILE = re.compile(r"犹如|如.{0,10}般|像.{0,10}般|如同|好似|仿佛|似.{0,4}的")
CLAUSE_SPLIT = re.compile(r"[，。；！？、,;!?]")

# ---------------------------------------------------------------------------
# 2. 发声事件表（基础档：一条规则给 1–3 个具体声）
#    simile=True 的规则额外受比喻过滤（材质／实体类，避免「如金属摩擦般」）
#    kind: action 动作 / energy 能量·魔法 / voice 人声（需龙套归属）
#    cls:  音效类别（real 实录 / magic 魔法能量 / tech 机械科技 /
#          creature 生物异响 / uncanny 超自然异响 / cartoon 卡通滑稽）。
#          不写则按 kind 推导：energy→magic，其余→real。
#          类别用于「按作品类型控制特殊音效用量」，见 SOUND_CLASS / class_of()。
#    fams: 只有作品音效画像（tone_layer.SFX_PROFILES）包含这些族时才启用。
#          **不带 fams 的规则＝全书通用、一直启用**；带 fams 的是题材专属素材，
#          写实类书籍不会被塞进「卡通滑倒」「伺服电机」这种声。
# ---------------------------------------------------------------------------
EVENT_RULES = [
    # --- 移动与接触 ---
    {"id": "footstep", "kind": "action",
     "re": r"迈开步伐|漫步|走下楼梯|走了出去|走到|走回|跟上|转身离开|转过身离开|离开了",
     "exclude": r"花香|清香|气味|味道|清风|阳光|影子|目光|思绪|声音.{0,6}漫步",
     "sounds": ["脚步声"]},
    {"id": "door", "kind": "action",
     "re": r"推开.{0,8}门|推开门|门被推开|关上.{0,4}门|合上.{0,4}门",
     "sounds": ["木门开合", "门轴吱呀"]},
    {"id": "struggle", "kind": "action",
     "re": r"用力挣扎|挣扎|挣脱",
     "sounds": ["挣扎动作声", "绳索绷紧"]},
    {"id": "grab", "kind": "action",
     "re": r"抓住|攥紧|一把抓|抓在",
     "sounds": ["抓住／攥紧的声响"]},
    {"id": "pick", "kind": "action",
     "re": r"拿起|抓起|取出",
     "sounds": ["拿起物件的轻响"]},
    {"id": "putdown", "kind": "action",
     "re": r"放下|放在这|放在地",
     "sounds": ["躯体落地的闷响"]},
    {"id": "drag", "kind": "action",
     "re": r"拖在地上|拖行|拖着",
     "sounds": ["人体拖行声", "衣料摩擦", "脚步声"]},
    {"id": "sit", "kind": "action",
     "re": r"坐在|坐下|落座",
     "sounds": ["衣料摩擦（坐下）"]},
    {"id": "insert", "kind": "action",
     "re": r"插入了|塞入|塞进|嵌入",
     "sounds": ["钝性嵌入动效"]},
    {"id": "dig", "kind": "action",
     "re": r"挖了出来|挖出|血肉分离",
     "sounds": ["血肉分离声"]},
    {"id": "ignite", "kind": "action",
     "re": r"点燃|点起|擦燃",
     "sounds": ["点火／火苗窜起"]},
    # --- 能量／魔法／异质环境（用户明确：可以是非实录音效）---
    {"id": "flame_surge", "kind": "energy",
     "re": r"喷涌而出|喷涌|火焰蒸腾|火焰腾起",
     "sounds": ["火焰喷涌／蒸腾", "能量迸发低频"]},
    {"id": "energy_boil", "kind": "energy",
     "re": r"沸腾起来|沸腾|翻滚不休",
     "sounds": ["能量池低频嗡鸣", "液体翻滚"]},
    {"id": "rune", "kind": "energy",
     "re": r"升起.{0,12}符文|魔法符文|符文浮现|勾勒出.{0,8}符文",
     "sounds": ["符文浮现的电流感"]},
    {"id": "burn_out", "kind": "energy",
     "re": r"燃烧殆尽|化为飞灰|随风而逝|火焰熄灭",
     "sounds": ["火焰收束", "余烬细响"]},
    {"id": "gesture", "kind": "energy",
     "re": r"魔法手势|法师之手|虚无的手|抬起.{0,6}骨指",
     "sounds": ["法术流动的微响"]},
    {"id": "panel", "kind": "energy",
     "re": r"浮现出.{0,6}面板|面板.{0,4}亮起",
     "sounds": ["界面浮现的轻响"]},
    {"id": "stone_door", "kind": "energy",
     "re": r"石门泛起.{0,10}涟漪",
     "sounds": ["石门涟漪的低频震荡"]},
    # --- 材质／实体类：必须有明确发声动词，且受比喻过滤 ---
    {"id": "glass", "kind": "action", "simile": True,
     "re": r"玻璃.{0,6}(?:碰撞|相碰|碎裂|敲击)|酒杯相碰|杯盏碰撞",
     "sounds": ["玻璃轻碰／碎裂"]},
    {"id": "blade", "kind": "action", "simile": True,
     "re": r"刀剑出鞘|挥刃|刀剑交击|金属出鞘",
     "sounds": ["金属出鞘", "刀剑交击"]},
    {"id": "metal", "kind": "action", "simile": True,
     "re": r"金属.{0,4}(?:碰撞|摩擦声|撞击)",
     "sounds": ["金属碰撞"]},
    {"id": "wolf", "kind": "action", "cls": "creature", "simile": True,
     "re": r"狼嚎|低沉喘息",
     "sounds": ["狼嚎"]},
    # 「哀鸣的巨龙灵魂」只依据「哀鸣」出声，绝不凭「龙」补翅膀
    {"id": "creature_wail", "kind": "action", "cls": "creature",
     "re": r"哀鸣",
     "sounds": ["悠长哀鸣"]},
    # --- 通用题材无关（v3 跨书测试新增：都市／枪战／现代场景）---
    # 纪律与上面一致：只认「明确发声动词或拟声」，绝不认名词存在。
    {"id": "gunshot", "kind": "action",
     "re": r"枪声(?:炸响|响起|大作|回荡)|枪响|开枪|扣动扳机|哒哒哒|——砰|——嘭",
     "sounds": ["枪声"]},
    {"id": "explosion", "kind": "action",
     "re": r"爆炸声|剧烈的爆炸|轰然炸裂|炸开|炸裂|轰的一声|——嘭",
     "sounds": ["爆炸冲击", "碎片飞溅"]},
    {"id": "debris", "kind": "action",
     "re": r"石屑飞溅|碎石弹射|碎石雨|哗啦啦|碎屑.{0,8}(?:砸|落|飞)|碎石砸中",
     "sounds": ["碎石滚落", "碎屑洒落"]},
    {"id": "shutter", "kind": "action",
     "re": r"卷闸门.{0,12}(?:砸中|撞击|响起|拉下|升起)|哐哐声|铝合金卷闸门.{0,10}发出的",
     "sounds": ["金属卷闸门受击", "金属板震动"]},
    {"id": "radio", "kind": "action",
     "re": r"耳麦.{0,12}(?:发出|响起|滋滋|电流)|无线电.{0,10}(?:传来|响起)|机械声.{0,8}响起|机械倒计时声音",
     "exclude": r"骤然停下|戛然而止|彻底安静",
     "sounds": ["耳麦电流杂音", "无线电底噪"]},
    # 只认「起身」：转过头是头部动作、与地面无交互；转过身离开的脚
    # 步已由 footstep 规则给出，不在这里重复造音。
    {"id": "stand_up", "kind": "action",
     "re": r"站起身来|站了起来|猛地起身|站起身",
     "sounds": ["衣料摩擦", "脚步轻响"]},
    {"id": "impact", "kind": "action",
     "re": r"往地上一砸|砸在.{0,8}(?:地|墙|门)|摔在地上|撞上了|撞击声",
     "exclude": r"目光|视线|眼神|心里|心头",
     "sounds": ["撞击声"]},

    # --- 日常器物与人体动作（2026-11-11 全书覆盖补强）---
    # 起因：全书 102.8 万字只命中 1146 个声（0.12 声/百字），远低于精配建议；
    # 抽样核对发现漏的是「抬箱、开锁、数钱、走下台阶、递接、翻卷宗」这类
    # 高频日常动作——旧表只认少数几个变体（如只认「站起身」不认「站起了身」）。
    # 纪律不变：**只认明确发声动作，不认名词存在**；一律标 real（实录），
    # 不带 fams（任何题材都成立），比喻句由 simile/exclude 挡掉。
    {"id": "carry_heavy", "kind": "action", "cls": "real",
     "re": r"抬着.{0,10}(?:木箱|箱子|箱|担架|尸体|货物|石板)|搬到|搬动|搬走|挪动.{0,6}(?:箱|柜|椅|桌|石)",
     "exclude": r"搬家|搬出.{0,4}(?:理由|借口|说辞)",
     "sounds": ["沉重搬运声", "木箱摩擦地面"]},
    {"id": "lock_open", "kind": "action", "cls": "real",
     "re": r"锁(?:被|已)?(?:打开|撬开|解开|取下)|开锁|锁舌|钥匙.{0,6}(?:转动|插进|拧|拨)",
     "exclude": r"封锁|枷锁|锁链|锁定|眉头",
     "sounds": ["锁舌弹开", "钥匙转动"]},
    {"id": "coins", "kind": "action", "cls": "real",
     "re": r"金币.{0,8}(?:堆|散|碰撞|叮当|洒|滚)|银币.{0,6}(?:堆|散|碰撞|滚)|钱币.{0,6}(?:碰撞|滚动|叮当)|叮当作响",
     "exclude": r"堆积如山|如山|堆成|已经堆|散落一地.{0,4}(?:尸|骨)",
     "sounds": ["钱币碰撞", "金币落堆"]},
    {"id": "stairs", "kind": "action", "cls": "real",
     "re": r"走下.{0,4}(?:台阶|楼梯|阶梯)|拾级而下|踏上了.{0,4}(?:台阶|楼梯)",
     "sounds": ["脚步（台阶）"]},
    {"id": "paper_handling", "kind": "action", "cls": "real", "simile": True,
     "re": r"翻(?:动|开|找|阅).{0,8}(?:书|纸|页|档案|文件|文献|卷宗)|"
           r"撕(?:开|裂|碎|下).{0,6}(?:纸|信|页|卷|布)|"
           r"展开.{0,6}(?:卷轴|羊皮|图纸|地图|卷宗)|卷起.{0,6}(?:卷轴|图纸|卷宗)",
     "exclude": r"神性|灵魂|胸腔|天空|大地|空间|位面|心",
     "sounds": ["纸张翻动", "羊皮卷展开"]},
    {"id": "hand_over", "kind": "action", "cls": "real", "simile": True,
     "re": r"递给|接过|塞给他|塞到她|塞进.{0,4}手|交到.{0,6}手上",
     "exclude": r"接过.{0,4}(?:话|话题|责任|使命)",
     "sounds": ["器物交接轻响"]},
    {"id": "tap_knock", "kind": "action", "cls": "real",
     "re": r"敲了敲|拍(?:了|了拍).{0,4}(?:肩|手|桌|门|背|头)|敲响|敲击|踢开|踹开|跺了跺脚",
     "exclude": r"拍了拍.{0,4}(?:胸口|胸脯)保证|暗暗|心里",
     "sounds": ["敲击声", "拍打声"]},
    {"id": "pour_liquid", "kind": "action", "cls": "real", "simile": True,
     "re": r"倒(?:了|满|进|入).{0,4}(?:酒|水|茶|汤|药|红茶|咖啡)|斟(?:了|满|酒|茶)|"
           r"洒(?:了|落|在).{0,6}(?:地|桌|身|衣)|泼(?:了|出).{0,6}(?:水|酒|血)",
     "exclude": r"如同|仿佛|好像|冷水|凉水|一盆",
     "sounds": ["液体倒入杯中", "水声"]},
    {"id": "fabric_tight", "kind": "action", "cls": "real",
     "re": r"握紧.{0,4}(?:拳|双拳|手掌|手|肩)|攥紧了|扯(?:下|开|住).{0,6}(?:衣|袍|布|帘)|衣料.{0,4}(?:摩擦|窸窣)",
     "exclude": r"握住.{0,4}(?:命运|真理|权力|主动)",
     "sounds": ["衣料摩擦", "关节轻响"]},
    # 「跪」多数是姿势/礼节（跪在地上祈祷、单膝跪行礼），不是发声动作。
    # 只有真摔、真砸地、被威压压得跪倒才有「膝盖落地 + 身体跌倒」这组声。
    # 旧规则 `跪(?:下|倒|在|了)` 会把全书所有祷告跪拜都标成跌倒（实测 86 处）。
    {"id": "kneel_fall", "kind": "action", "cls": "real",
     "re": r"跌(?:倒|坐|落)|摔倒|栽倒|瘫(?:倒|坐)|"
           r"重重(?:地|的)?跪|噗通一声?跪|双膝.{0,4}(?:砸|磕|撞)地|"
           r"跪倒(?:在|于)?地|跪不?稳|膝(?:头|盖)?一软.{0,4}跪",
     "exclude": r"跪拜礼|跪坐的礼节|跌跌撞撞|差点|险些|几乎|摇摇欲坠|的危险",
     "sounds": ["膝盖落地", "身体跌倒"]},

    # =======================================================================
    # 题材专属素材（带 fams）：默认**不启用**，只有作品音效画像点名才进池。
    # 纪律与上面完全一致：只认「明确发声动作 / 拟声」，不认名词存在。
    # 「巨龙的鳞片很美」不出声，「鳞片刮过石面」才出声。
    # =======================================================================

    # --- 生物异响（奇幻 / 玄幻 / 仙侠 / 怪物题材；写实书不给）---
    {"id": "beast_roar", "kind": "action", "cls": "creature", "fams": ["creature"], "simile": True,
     "re": r"咆哮|嘶吼|低吼|兽吼|怒吼出声",
     "exclude": r"内心|心中|无声",
     "sounds": ["野兽咆哮", "喉音低频"]},
    {"id": "wing_flap", "kind": "action", "cls": "creature", "fams": ["creature"],
     "re": r"扑翼|振翅|翅膀扇动|翼膜.{0,6}(?:扇|振|展开)",
     "sounds": ["翼膜扇动", "一阵扑翼"]},
    {"id": "scale_scrape", "kind": "action", "cls": "creature", "fams": ["creature"], "simile": True,
     "re": r"鳞片.{0,6}(?:摩擦|刮|蹭|相碰)|甲壳.{0,6}(?:碰撞|摩擦)",
     "sounds": ["鳞甲摩擦", "甲壳相碰"]},
    {"id": "giant_step", "kind": "action", "cls": "creature", "fams": ["creature"],
     "re": r"沉重的脚步|巨物.{0,6}(?:踩|踏|落地)|大地.{0,4}(?:震动|颤抖)|轰然踏下",
     "exclude": r"目光|心头",
     "sounds": ["巨物脚步", "低频震动"]},

    # --- 魔法 / 超自然（奇幻 / 玄幻 / 仙侠 / 灵异）---
    {"id": "spell_chant", "kind": "energy", "cls": "magic", "fams": ["magic", "uncanny"],
     "re": r"念动咒语|吟诵咒文|咒语.{0,4}(?:响起|念出)|低声吟唱",
     "sounds": ["咒语低吟", "魔力汇聚"]},
    {"id": "magic_array", "kind": "energy", "cls": "magic", "fams": ["magic"],
     "re": r"法阵.{0,6}(?:亮起|浮现|转动|成形)|魔法阵.{0,4}(?:启动|展开)",
     "sounds": ["法阵启动的嗡鸣", "符文环转"]},
    {"id": "mist_surge", "kind": "energy", "cls": "magic", "fams": ["magic", "uncanny"],
     "re": r"(?:黑雾|血雾|灰雾).{0,6}(?:翻涌|涌动|扩散|涌出)|雾气翻涌",
     "sounds": ["雾气翻涌", "低频涌动"]},
    {"id": "void_tear", "kind": "energy", "cls": "uncanny", "fams": ["magic", "space", "uncanny"],
     "re": r"空间.{0,4}(?:撕裂|裂缝|扭曲)|虚空.{0,6}(?:裂开|张开)|裂隙.{0,4}展开",
     "sounds": ["空间撕裂", "虚空低频"]},
    {"id": "vast_space", "kind": "action", "cls": "space", "fams": ["space"],
     "re": r"失重|无重力|空间.{0,4}(?:无限|折叠|延展)|巨大的空腔",
     "sounds": ["巨大空间回响", "失重低频"]},

    # --- 机械 / 科技（科幻 / 赛博 / 未来 / 游戏；写实书不给）---
    {"id": "servo", "kind": "action", "cls": "tech", "fams": ["tech"],
     "re": r"伺服|液压.{0,4}(?:泄压|启动)|机械臂.{0,6}(?:转动|开合)|齿轮咬合",
     "sounds": ["伺服电机转动", "液压泄压"]},
    {"id": "airlock", "kind": "action", "cls": "tech", "fams": ["tech"],
     "re": r"气闸.{0,6}(?:开启|关闭|泄压)|舱门.{0,4}(?:滑开|开启)|泄压声",
     "sounds": ["气闸开启", "气压泄放"]},
    {"id": "engine", "kind": "action", "cls": "tech", "fams": ["tech"],
     "re": r"引擎.{0,6}(?:轰鸣|点火|启动)|推进器.{0,4}点火|涡轮.{0,4}(?:加速|啸叫)",
     "sounds": ["引擎低频轰鸣", "涡轮加速"]},
    {"id": "hologram", "kind": "energy", "cls": "tech", "fams": ["tech"],
     "re": r"全息.{0,6}(?:投影|展开|亮起)|投影.{0,4}(?:亮起|展开)|光屏.{0,4}(?:亮起|弹开)",
     "sounds": ["全息投影启动", "界面展开"]},
    {"id": "sys_alert", "kind": "energy", "cls": "tech", "fams": ["tech"],
     "re": r"警报.{0,6}(?:响起|大作)|提示音.{0,4}响起|滴的一声|电子音.{0,4}响起",
     "sounds": ["系统提示音", "电子警报"]},
    {"id": "drone_pass", "kind": "action", "cls": "tech", "fams": ["tech"],
     "re": r"无人机.{0,6}(?:掠过|飞过|嗡鸣)|飞行器.{0,4}(?:掠过|降落)|电机嗡鸣",
     "sounds": ["飞行器掠过", "电机嗡鸣"]},
    {"id": "beam_charge", "kind": "energy", "cls": "tech", "fams": ["tech"],
     "re": r"(?:激光|光束|粒子束).{0,6}(?:发射|射出|亮起)|充能.{0,4}(?:完成|嗡鸣)",
     "sounds": ["能量充能", "光束发射"]},

    # --- 卡通滑稽（喜剧 / 儿童；现实中不存在的滑稽音效）---
    # 这类声只服务「好笑」，不是拟真：同样是摔倒，写实书给闷响、喜剧给 boing。
    {"id": "cartoon_slip", "kind": "action", "cls": "cartoon", "fams": ["cartoon"],
     "re": r"脚下一滑|四脚朝天|一屁股坐(?:在|到)?地上|摔了个",
     "sounds": ["卡通滑倒（boing）", "滑哨下行"]},
    {"id": "cartoon_boing", "kind": "action", "cls": "cartoon", "fams": ["cartoon"],
     "re": r"弹了起来|被弹开|蹦起|弹簧.{0,4}(?:弹|响)",
     "sounds": ["弹簧 boing", "卡通弹跳"]},
    {"id": "cartoon_bonk", "kind": "action", "cls": "cartoon", "fams": ["cartoon"],
     "re": r"一头撞(?:上|在)|脑袋.{0,4}磕|梆的一声",
     "sounds": ["卡通闷响（bonk）", "木鱼式梆"]},
    {"id": "cartoon_zip", "kind": "action", "cls": "cartoon", "fams": ["cartoon"],
     "re": r"一溜烟|窜了出去|拔腿就跑|撒腿就跑",
     "sounds": ["卡通疾跑（zip）", "脚步打转"]},
    {"id": "cartoon_gulp", "kind": "action", "cls": "cartoon", "fams": ["cartoon"],
     "re": r"咽了口(?:口水|唾沫)|咕咚一声",
     "sounds": ["卡通吞咽（gulp）"]},
    {"id": "cartoon_pop", "kind": "action", "cls": "cartoon", "fams": ["cartoon"],
     "re": r"噗的一声|气球.{0,4}爆|眼珠.{0,4}转了转",
     "exclude": r"血|伤口",
     "sounds": ["卡通爆裂（pop）", "眼珠转动（滑哨）"]},

    # --- 影视化叙事（写实题材也必须有；现场录不到，靠设计、加工与主观化）---
    # 用户判据（2026-11-11）：再写实的故事也不可能是 0%——
    # 转场、内心活动、会议、爱情来临的那一下，靠的是主观听觉与过渡处理，
    # 这些声不在现实里「响」，所以既不是实录，也不是魔法。
    # sub 是**检索子类**（素材库按目录找），不改判定、不改配额：
    #   transition 转场 / inner 内心与主观听觉 / crowd 会议与群像 / emotion 情感时刻
    {"id": "narr_inner", "kind": "action", "cls": "narrative", "fams": ["narrative"], "sub": "inner",
     "re": r"心里(?:想|说|一紧|一沉|一凉)|心想|脑海(?:里|中)|记忆(?:里|中)|回想起",
     "sounds": ["主观心跳（近麦）", "低频压迫层"]},
    {"id": "narr_flashback", "kind": "action", "cls": "narrative", "fams": ["narrative"], "sub": "transition",
     "re": r"多年前|那一年|记得那(?:天|时)|往事(?:浮现|涌)|回忆(?:起|涌)",
     "sounds": ["闪回 whoosh（反向）", "混响拉远"]},
    {"id": "narr_heartbeat", "kind": "action", "cls": "narrative", "fams": ["narrative"], "sub": "inner",
     "re": r"心跳(?:加快|加速|声)|怦然心动|心口(?:一紧|发紧)",
     "sounds": ["心跳（近麦）", "血液流动低频"]},
    {"id": "narr_silence", "kind": "action", "cls": "narrative", "fams": ["narrative"], "sub": "inner",
     "re": r"沉默(?:了)?(?:片刻|良久|许久|下来)|安静下来|没有人说话|一片死寂|空气(?:仿佛)?凝固",
     "sounds": ["空气底噪收窄", "耳鸣（安静时的自鸣）"]},
    # 表现心情的短音效／主观听觉：用户口径明确「这类属于单点音效，不在场景
    # 长音效范围内」，不进 scene_bed 的 1/100、不被其收编，留在 narrative
    # 单点链路。收词刻意避开 scene_bed.EMOTION_CUES（心跳如鼓/心脏狂跳…）
    # 与 SILENCE_CUES（万籁俱寂/连风都停了/彻底心碎…），不与之抢词。
    {"id": "narr_tinnitus", "kind": "action", "cls": "narrative", "fams": ["narrative"], "sub": "inner",
     "re": r"耳鸣|嗡的一声|耳边(?:一嗡|嗡|发嗡)|耳朵里(?:嗡|轰)|嗡鸣|脑子里嗡",
     "sounds": ["耳鸣（高频自鸣）", "骤然抽空的留白"]},
    {"id": "narr_hold_breath", "kind": "action", "cls": "narrative", "fams": ["narrative"], "sub": "inner",
     "re": r"屏住呼吸|屏息|不敢出声|不敢喘|连呼吸都(?:停|屏|放轻)|大气都不敢出|噤声|抿住嘴",
     "sounds": ["呼吸屏住的静默", "衣料与身体的极轻摩擦"]},
    {"id": "narr_sound_vanish", "kind": "action", "cls": "narrative", "fams": ["narrative"], "sub": "inner",
     "re": r"世界突然安静|什么也听不见|声音全都消失|声音(?:戛然而止|突然消失|一下没了)|四周(?:骤然|突然)安静",
     "exclude": r"万籁俱寂|连风都停了|彻底心碎",
     "sounds": ["环境声骤然抽空", "高频留白"]},
    {"id": "narr_meeting", "kind": "action", "cls": "narrative", "fams": ["narrative"], "sub": "crowd",
     "re": r"会议室|开会|会议(?:室|上)|汇报(?:工作|进度)|在座",
     "sounds": ["会议室人声远景（低通）", "椅子挪动与纸页"]},
    {"id": "narr_love", "kind": "action", "cls": "narrative", "fams": ["narrative"], "sub": "emotion",
     "re": r"四目相对|目光(?:交汇|相遇|相对)|呼吸(?:一滞|停住)|时间(?:仿佛)?(?:静止|停滞)",
     "sounds": ["空气凝滞（低频铺底）", "时间放慢的处理声"]},
    {"id": "narr_timepass", "kind": "action", "cls": "narrative", "fams": ["narrative"], "sub": "transition",
     "re": r"日复一日|日子一天天|一晃(?:就是)?|入夜|天光(?:大亮|渐亮)",
     "sounds": ["时间流逝 riser", "环境底噪渐变"]},
]

# 人声单独处理：只有龙套归属才作为音效，主配角交声音演员
VOICE_RULES = [
    {"re": r"惨叫声?|一声惨叫|嘶喊", "sounds": ["龙套惨叫声", "空旷回响"]},
    {"re": r"呜呜", "sounds": ["被堵住嘴的闷哼"]},
    {"re": r"抽噎|哭声", "sounds": ["抽噎哭声"]},
    {"re": r"低呼|惊呼|尖叫", "sounds": ["短促惊呼"]},
    {"re": r"笑声|猥琐一笑|讪讪一笑|恶劣的笑", "sounds": ["短促笑声"]},
]

# ---------------------------------------------------------------------------
# 2b. 音效类别：区分「实录声」与「特殊音效」
#     用户判据（2026-11-11）：类型本身决定特殊音效的用量——
#     奇幻／玄幻／科幻（不分男女频、儿童、出版）大量使用特殊音效；
#     越贴近现实越少（但不可能完全没有）；
#     喜剧会用到现实里根本没有的滑稽音效（也是特殊音效）。
#     所以「这个声是真录的还是设计出来的」必须成为可统计、可配额的字段，
#     否则「按类型控制用量」无从下手。
# ---------------------------------------------------------------------------
CLASS_ZH = {
    "real": "实录（可现场收音）",
    "narrative": "影视化 / 心理声学（现实里不响，靠设计与主观化）",
    "magic": "魔法 / 能量",
    "tech": "机械 / 科技",
    "creature": "生物异响",
    "uncanny": "超自然异响",
    "space": "巨构 / 空间",
    "cartoon": "卡通滑稽（现实不存在）",
}
# 特殊音效＝非实录。real 之外的都算。
# narrative 单列：它是**任何题材都必须有**的那一部分（转场、内心、主观听觉），
# 所以三档画像都会带上它——写实书的特殊音效不可能归零，最少也有 5%。
SPECIAL_CLASSES = {"magic", "tech", "creature", "uncanny", "space", "cartoon", "narrative"}


def class_of(rule):
    """规则所属类别：显式 cls 优先，其次 energy→magic，其余→real。"""
    return rule.get("cls") or ("magic" if rule.get("kind") == "energy" else "real")


# 声音名 → 类别（同名以先出现者为准；用于给已完成的声音倒查类别）
SOUND_CLASS = {}
for _r in EVENT_RULES:
    for _s in _r["sounds"]:
        SOUND_CLASS.setdefault(_s, class_of(_r))
for _r in VOICE_RULES:
    for _s in _r["sounds"]:
        SOUND_CLASS.setdefault(_s, "real")
del _r, _s

# 影视化叙事的 4 个检索子类。**只用于找声/统计，不参与配额与门控**：
# 配额仍按整个 narrative 算（写实书那 5%），子类只解决「去素材库哪个目录找」。
NARRATIVE_SUBS = {
    "transition": {"label": "转场", "hint": "场景切换、时间跳跃、闪回；短促上扫/反向 whoosh/riser",
                   "search": "transition whoosh riser"},
    "inner": {"label": "内心与主观听觉", "hint": "心跳、耳鸣、低频压迫、底噪收窄；贴耳近麦质感",
              "search": "heartbeat tinnitus subjective"},
    "crowd": {"label": "会议与群像", "hint": "人声远景、椅子与纸页、公共空间底噪；低通处理",
              "search": "crowd walla office room tone"},
    "emotion": {"label": "情感时刻", "hint": "时间放慢、空气凝滞、留白；音乐让位，声效补情绪",
                "search": "emotional airy stop time"},
}

SOUND_SUB = {}
for _r in EVENT_RULES:
    if _r.get("sub"):
        for _s in _r["sounds"]:
            SOUND_SUB.setdefault(_s, _r["sub"])
# 转场 whoosh 由 detect_events 在场景切换处自动补，不在规则表里
SOUND_SUB.setdefault("转场 whoosh（短促上扫）", "transition")
del _r, _s


def sub_of(sound):
    """叙事类声音 → 检索子类；非叙事返回空串。只影响找声，不影响判定。"""
    if sound in SOUND_SUB:
        return SOUND_SUB[sound]
    if re.search(r"转场|whoosh|闪回|riser", sound):
        return "transition"
    if re.search(r"心跳|耳鸣|血液流动|底噪收窄|低频压迫|空气凝滞", sound):
        return "inner"
    if re.search(r"人声远景|会议室|椅子", sound):
        return "crowd"
    if re.search(r"时间放慢|时间流逝", sound):
        return "emotion"
    return ""


def narrative_breakdown(events):
    """{子类: 条数}——回答「写实书那 5% 到底长什么样」。"""
    out = {}
    for v in events.values():
        for s in v["sounds"]:
            if sound_class(s) != "narrative":
                continue
            k = sub_of(s) or "other"
            out[k] = out.get(k, 0) + 1
    return out


def sound_class(sound):
    """声音名 → 类别。未收录的按 real 处理（宁可少算特殊音效）。"""
    if sound in SOUND_CLASS:
        return SOUND_CLASS[sound]
    # 兜底：名字里带明显设计声特征
    if re.search(r"转场|whoosh|闪回|riser|心跳（近麦）|耳鸣|底噪收窄|人声远景|"
                 r"时间放慢|空气凝滞|主观听觉", sound):
        return "narrative"
    if re.search(r"能量|符文|魔力|法术|虚空|空间撕裂|全息|伺服|液压|引擎|涡轮|"
                 r"警报|系统提示|卡通|boing|滑哨|bonk|zip|gulp|pop", sound):
        return "magic" if re.search(r"能量|符文|魔力|法术|虚空", sound) else "tech"
    return "real"


def is_special(sound):
    return sound_class(sound) in SPECIAL_CLASSES


def rules_for(families=None):
    """当前可用的动作规则：不带 fams 的永远可用；带 fams 的需画像点名。"""
    fams = set(families or [])
    return [r for r in EVENT_RULES
            if not r.get("fams") or (fams & set(r["fams"]))]


def family_names():
    """规则里出现过的题材族（供画像校验／文档列出）。"""
    out = set()
    for r in EVENT_RULES + VOICE_RULES:
        out.update(r.get("fams") or [])
    return sorted(out)

# ---------------------------------------------------------------------------
# 3. 场景：由 scene_map 的状态机判定（地点/时间/情绪三类转场）
#    这里只保留「按书补充锚点」的通道（config["scene_anchors"]，走 .local.json，
#    不入库），不再有任何写死某本书的锚点——11-14 之前那 4 个锚点是本书专属的，
#    换成别的书直接 0 场景，环境铺底／转场／音乐起止全部失去依据。
# ---------------------------------------------------------------------------
def _register_scene_sounds():
    for spec in scene_map.PLACES.values():
        for s in spec["sounds"]:
            SOUND_CLASS.setdefault(s, sound_class(s))
    for s in scene_map.EXIT_SOUNDS:
        SOUND_CLASS.setdefault(s, sound_class(s))


_register_scene_sounds()

# 转场 = 明确的空间跳转句；与「音乐止」完全解耦。
# 仍然保留是因为它比位移动词更「文学化」（下一瞬／眼前一黑／场地重置），
# 作为 scene_map 位移动词判据的补充，命中即补一条地点转场。
TRANSITION_RE = re.compile(
    r"下一瞬|下一刻|眼前一(?:黑|花)|黑暗.{0,12}撕破|一道光明.{0,8}袭来|"
    r"场地重置|场景.{0,6}切换|天地.{0,6}(?:翻转|变换)")

# ---------------------------------------------------------------------------
# 4. 角色归属
# ---------------------------------------------------------------------------
def extra_aliases(cast, config=None):
    """龙套别名：角色表名字 + 拆词 + 按书补充。"""
    aliases = set()
    for c in cast or []:
        if not c.get("is_extra"):
            continue
        n = c["name"]
        aliases.add(n)
        for part in re.split(r"的|、|／|/", n):
            if len(part) >= 2:
                aliases.add(part)
    for x in (config or {}).get("extra_aliases", []):
        aliases.add(x)
    return sorted(aliases, key=len, reverse=True)


def main_names(cast):
    return [c["name"] for c in (cast or [])
            if not c.get("is_extra") and c.get("level") != "未知"]


def voice_owner(text, mains, extras):
    for a in extras:
        if a in text:
            return "extra"
    for n in mains:
        if n in text:
            return "main"
    return "unknown"


# ---------------------------------------------------------------------------
# 5. 检测
# ---------------------------------------------------------------------------
def detect_events(paragraphs, cast=None, config=None, dedup_window=3,
                  max_sounds=5, scenes=None, sfx_families=None):
    """返回 {行号: {"sounds":[...], "evidence":[...], "classes":[...]}}，只吃 action_text。

    sfx_families: 作品音效画像点名的题材族（如 ["magic","creature"]）。
      None / 空 = 只启用全书通用规则，题材专属素材（机械、卡通、兽吼…）不进池
      —— 旧调用方逐字不变，零回归。传了才按类型放开对应的特殊音效。
    """
    extras = extra_aliases(cast, config)
    mains = main_names(cast)
    disabled = set((config or {}).get("disable_rules", []))
    scene_by_line = {s["line"]: s for s in (scenes or [])}
    out, recent = {}, []   # recent: [(行号, 声音)]，按绝对行距去重

    for p in paragraphs:
        if not p.get("detectable"):
            continue
        ln = p["line"]
        text = p["action_text"]
        owner = voice_owner(text, mains, extras)      # 整行归属，供无主分句回退
        sounds, evidence = [], []

        for clause in CLAUSE_SPLIT.split(text):
            clause = clause.strip()
            if not clause or HYPOTHESIS.search(clause):
                continue
            simile = bool(SIMILE.search(clause))
            # 人声归属按分句判，避免「某配角笑…那个犯人…」被整行误归龙套
            clause_owner = voice_owner(clause, mains, extras)
            if clause_owner == "unknown":
                clause_owner = owner

            rules = [(r, False) for r in rules_for(sfx_families)
                     if r["id"] not in disabled]
            rules += [(r, True) for r in VOICE_RULES]  # 第二项 = 是否人声
            for rule, is_voice in rules:
                if is_voice and clause_owner != "extra":
                    continue
                if rule.get("simile") and simile:
                    continue
                if rule.get("exclude") and re.search(rule["exclude"], clause):
                    continue
                m = re.search(rule["re"], clause)
                if not m:
                    continue
                for s in rule["sounds"]:
                    if s not in sounds:
                        sounds.append(s)
                        # 每个声音都记原文依据：行号 / 触发词 / 声音词
                        evidence.append((ln, m.group(0), s))

        # 转场：场景明确切换处补一条过渡声。写实题材的「必须有」多半就出在这里
        # ——正文未必写「与此同时」，但影视化处理仍然要一个转场动效。
        # 只在画像点名 narrative 时生效，不传画像时逐字不变。
        if sfx_families and "narrative" in sfx_families:
            sc = scene_by_line.get(ln)
            if sc and sc.get("transition"):
                s = "转场 whoosh（短促上扫）"
                if s not in sounds:
                    sounds.append(s)
                    evidence.append((ln, "（场景切换）", s))

        # 去重按绝对行号距离（不是事件条数），场景环境声也计入
        if recent:
            seen = {s for l0, s in recent if ln - l0 <= dedup_window}
            sounds = [s for s in sounds if s not in seen]
            evidence = [e for e in evidence if e[2] in set(sounds)]

        if not sounds:
            continue
        sounds = sounds[:max_sounds]
        out[ln] = {"sounds": sounds, "evidence": evidence,
                   "classes": [sound_class(s) for s in sounds]}
        recent.extend((ln, s) for s in sounds)
        if ln in scene_by_line:
            recent.extend((ln, s) for s in scene_by_line[ln]["sounds"])
        recent = ([(l, s) for l, s in recent if ln - l <= dedup_window]
                  if dedup_window else [])
    return out


def detect_scenes(paragraphs, config=None):
    """返回场景列表：[{id, place, line, start, end, sounds, transition, tkind, why}]。

    主判据在 scene_map（地点/时间/情绪三类转场 + 场景区间），
    config["scene_anchors"] 只作**按书补充**：命中即插一条更强的场景边界
    （按书声景比通用词表准），但仍不写死任何一本书。
    """
    cfg = config or {}
    scenes, _trs = scene_map.detect(paragraphs, cfg)
    for a in cfg.get("scene_anchors", []):
        for p in paragraphs:
            if not p.get("detectable"):
                continue
            if not re.search(a["re"], p.get("action_text") or ""):
                continue
            ln = p["line"]
            if any(s["line"] == ln for s in scenes):
                continue
            hit = next((s for s in scenes if s["start"] <= ln <= s["end"]), None)
            if hit:                      # 切分原区间
                hit["end"] = ln - 1
            scenes.append({"id": a["id"], "place": a["id"], "line": ln,
                           "start": ln, "end": (hit["end"] if hit else ln),
                           "sounds": list(a["sounds"]), "transition": True,
                           "tkind": "place", "why": "按书锚点「%s」" % a["id"]})
    scenes.sort(key=lambda s: s["start"])
    # 重算 end：每个场景到下一个场景开始为止，末段到章末
    for i, s in enumerate(scenes):
        s["end"] = (scenes[i + 1]["start"] - 1) if i + 1 < len(scenes) \
            else (paragraphs[-1]["line"] if paragraphs else s["start"])
        if s["end"] < s["start"]:
            s["end"] = s["start"]
    return scenes


def detect_transitions(scenes):
    """三类转场点（地点/时间/情绪），供（转场）标记与音乐切分用。"""
    return [{"line": s["line"], "kind": s.get("tkind"), "place": s.get("place"),
             "why": s.get("why")} for s in scenes if s.get("transition")]


def summarize(events, scenes):
    all_sounds = [s for v in events.values() for s in v["sounds"]]
    special = [s for s in all_sounds if is_special(s)]
    return {"event_lines": len(events),
            "sound_hits": len(all_sounds),
            "special_sounds": len(special),
            "special_ratio": round(len(special) / len(all_sounds), 4) if all_sounds else 0.0,
            "scenes": len(scenes),
            "transitions": sum(1 for s in scenes if s["transition"])}
