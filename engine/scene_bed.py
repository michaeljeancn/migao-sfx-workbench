# -*- coding: utf-8 -*-
"""场景长音效：每到一个场景，先把「这是哪儿」搭出来。

用户 2026-11-15 的原话（这是本模块唯一的判据来源）：
  「每个场景，都有它独特的场景长音效，绝大多数第一考虑的就是环境音效：
   比如室内还是室外、城市还是乡村、有没有特别说明过的地形（水体都会有持续声响，
   河、海、湖等；山谷、林地、草原、农场，都是有不同的环境音的）、有没有特别说明过的
   噪音源（工厂、服务器机房、交通工具等等）、是一天中的什么时间、是一年中的什么季节
   等等，所以每到一个场景都必须先要『搭建场景』」

为什么单独成模块
----------------
scene_map.py 管「场景边界在哪」（位移动词、场所词、情绪转折），
本模块管「这个场景里持续响什么」。两件事混在一个文件里，
改一处边界判定就会误伤音效组合，反之亦然。

四层叠加，从下往上
------------------
  1. 场所底噪   必给：由 scene_map.PLACES 的 18 类场所给出（室内/走廊/神殿…）
  2. 地理层     有就叠：水体 / 地形 / 植被 / 土质
  3. 时间层     有就叠：一天中的时段 / 季节
  4. 人造噪音   有就叠：机房、工厂、交通、市集、码头…

再叠两层**不是环境音**的（用户明确区分过）：
  5. 氛围音效   一多半场景：这一场要给人什么感受，文字往往没明说
  6. 情绪音效   约 1/100：只收「持续性长音效」这一稀有子类（如主观心跳一直铺着）；
                全静默是停止动作独立成 silence；表现心情的短音效属单点音效，
                交回 sfx_events.py，不在这里收、不占 1/100。

停止条件独立函数，因为「该放什么」和「什么时候停」是两个问题。
"""

import re

# ---------------------------------------------------------------------------
# 地理层：用户点名的三类——水体、地形、土质
# 词表要带上下文（「河面」而不是「河」），否则「如何」「江湖」会误命中。
# ---------------------------------------------------------------------------
WATER = {
    "海": {"words": ["海边", "海面", "海浪", "潮水", "沙滩", "海岸", "海风", "浪涛"],
           "sounds": ["海浪持续拍击", "海风与浪声"]},
    "湖": {"words": ["湖面", "湖畔", "湖水", "湖边", "湖心", "水波荡漾"],
           "sounds": ["湖面细碎水声", "远处水鸟"]},
    "河": {"words": ["河面", "河水", "河岸", "河边", "河畔", "溪流", "小溪",
                     "江水", "江面", "湍急"],
           "sounds": ["河水持续流动", "水流拍岸"]},
    "瀑布": {"words": ["瀑布", "水帘", "飞流"],
             "sounds": ["瀑布轰鸣持续", "水雾中的低频"]},
    "雨": {"words": ["下雨", "雨声", "暴雨", "细雨", "雨水", "雨点"],
           "sounds": ["雨打瓦面持续", "檐下滴水"]},
}

TERRAIN = {
    "山谷": {"words": ["山谷", "峡谷", "谷底", "山坳", "回声在山"],
             "sounds": ["山谷回声拉得很长", "高处风过岩壁"]},
    "林地": {"words": ["林间", "树梢", "枝叶", "松林", "密林", "树影", "灌木"],
             "sounds": ["枝叶摩擦沙沙", "林间鸟叫"]},
    "草原": {"words": ["草原", "草浪", "牧草", "旷野", "原野"],
             "sounds": ["风过草浪", "远处空旷"]},
    "农场": {"words": ["田地", "麦田", "稻田", "农舍", "牧场", "牲畜", "庄稼"],
             "sounds": ["风吹作物", "远处牲畜与鸡鸣"]},
    "雪原": {"words": ["雪地", "积雪", "风雪", "冰面", "雪原", "冰原"],
             "sounds": ["踩雪咯吱", "风雪低频呼啸"]},
    "沙漠": {"words": ["沙丘", "风沙", "戈壁", "荒漠", "沙地"],
             "sounds": ["风沙摩擦", "极干的风声"]},
    "山地": {"words": ["山脊", "崖壁", "岩壁", "绝壁", "山坡", "峰顶"],
             "sounds": ["高山风声", "碎石滚落"]},
}

# 土质只命中「脚步落在什么上」，与地理层并存（石阶 + 水声可以同时成立）
FOOTING = {
    "石": {"words": ["石阶", "石板", "石路", "青石", "石砖"],
           "sounds": ["石面脚步声硬回响"]},
    "木": {"words": ["木地板", "木楼梯", "甲板", "木板"],
           "sounds": ["木质脚步闷响"]},
    "泥": {"words": ["泥地", "泥土", "小径", "土路"],
           "sounds": ["泥地脚步松软"]},
    "草": {"words": ["草地", "草坪", "草丛"],
           "sounds": ["踩草细响"]},
}

TIME_OF_DAY = {
    "清晨": {"words": ["黎明", "破晓", "清晨", "拂晓", "天刚亮", "鸡鸣", "天亮",
                       "晨光", "朝阳", "东方泛白"],
             "sounds": ["清晨鸟鸣稀疏", "远处鸡鸣"]},
    "正午": {"words": ["正午", "中午", "晌午", "烈日当空"],
             "sounds": ["正午蝉声", "热气里的低频嗡鸣"]},
    "黄昏": {"words": ["黄昏", "傍晚", "夕阳", "日落", "天色渐暗"],
             "sounds": ["归鸟", "远处炊烟与人声"]},
    "夜晚": {"words": ["夜里", "入夜", "晚上", "深夜", "半夜", "月色", "星光下",
                       "夜色", "夜幕", "星光"],
             "sounds": ["夜虫持续", "远处犬吠"]},
}

SEASON = {
    "春": {"words": ["春天", "初春", "开春", "融雪"],
           "sounds": ["融雪滴水", "春鸟"]},
    "夏": {"words": ["夏天", "盛夏", "酷暑", "蝉鸣"],
           "sounds": ["蝉声压顶", "闷热的空气声"]},
    "秋": {"words": ["秋天", "深秋", "落叶", "秋风"],
           "sounds": ["落叶被风卷起", "干冷的风"]},
    "冬": {"words": ["冬天", "寒冬", "隆冬", "大雪封"],
           "sounds": ["寒风穿隙", "积雪压枝"]},
}

# 人造噪音源：用户点名「工厂、服务器机房、交通工具」
NOISE = {
    "机房": {"words": ["机房", "服务器", "主机房", "数据中心"],
             "sounds": ["服务器风扇持续高频", "硬盘读写细响"]},
    "工厂": {"words": ["工厂", "车间", "流水线", "厂区"],
             "sounds": ["机械持续轰鸣", "金属规律撞击"]},
    "工地": {"words": ["工地", "施工", "脚手架"],
             "sounds": ["远处敲击与电钻", "重物落地"]},
    "交通": {"words": ["车流", "马路", "街道上", "高速", "引擎", "鸣笛", "汽车"],
             "sounds": ["车流低频持续", "远处鸣笛"]},
    "市集": {"words": ["集市", "市集", "市场", "摊贩", "叫卖"],
             "sounds": ["人群嘈杂起伏", "叫卖声此起彼伏"]},
    "码头": {"words": ["码头", "港口", "货轮", "缆绳"],
             "sounds": ["汽笛长鸣", "缆绳与铁链"]},
    "车站": {"words": ["车站", "站台", "候车", "月台", "列车"],
             "sounds": ["站内广播回响", "列车进站低频"]},
    "医院": {"words": ["医院", "病房", "诊室", "走廊尽头"],
             "sounds": ["推车轮子滚动", "远处广播与仪器滴答"]},
    "学校": {"words": ["教室", "校园", "操场", "上课铃"],
             "sounds": ["远处读书声", "上课铃余韵"]},
}

# ---------------------------------------------------------------------------
# 情绪音效＝场景长音效体系里约 1/100 的稀有子类：必须是**持续性、
# 跟场景一起铺着、有收点**的长音效。用户原话点名「极端紧张时的心跳声」。
# 表现心情的短音效（耳鸣／嗡的一声／屏住呼吸／不敢出声／心跳加快…）
# 属于单点音效，交回 sfx_events.py 的 narrative 链路，不在这里收、不占 1/100。
# 描述只讲「是什么、怎么铺」，收点统一交给 emotion_end 字段——两处都写会
# 拼成「…随本场结束淡出）；随本场结束淡出。」（B 组拼接重复）。
# ---------------------------------------------------------------------------
EMOTION_CUES = [
    (r"心跳(如鼓|剧烈|如擂|擂鼓)|心脏狂跳|心擂|怦怦直跳|"
     r"心跳声.{0,6}(?:不止|一直|不停|持续)",
     "主观心跳（近麦，随本场一直铺着）"),
]

# 「完全寂静」不是音效，是一条**停止动作**：停下所有音乐和音效、用高强度
# 混响把环境音效最后一声拉成尾音。由 silence_cue() 消费，产出**纯执行说明**，
# 写进返回 dict 的 silence 字段，绝不写进 emotion。
# 说明串不带「全静默：」标签——渲染端统一加「（全静默）：」前缀，自带标签
# 会拼成「（全静默）：全静默：…」（B 组实测重复），故由源头去掉。
SILENCE_CUES = [
    (r"彻底心碎|彻底.{0,4}(?:安静|寂静)|死一般.{0,4}(?:寂静|安静)|"
     r"连风都停了|万籁俱寂|心碎得.{0,4}(?:万籁|听不见)|"
     r"世界.{0,4}(?:按下|陷入).{0,2}静音|什么声音都没有了",
     "停掉本场所有音乐与环境声，只留高强度混响把最后一声拉成尾音"),
]

# 主体听不到声音的四种状况（场景长音效要在这里停）
# 只收**确定听不见**的：昏迷、死亡、捂耳、耳鸣。
# 不收「转身离开／走出房间」——那本身就是场景切换，新场景的环境声会自然覆盖，
# 再标一条「音效止」等于同一件事说两遍（实测全书 634 行命中，全是这类泛词）。
DEAF_RE = re.compile(
    r"昏(了|倒|迷)|失去意识|不省人事|断气|咽气|"
    r"捂住(了)?(耳|双耳)|堵住耳朵|塞住耳朵|耳朵里只有")

# 「正在离开场景」也是用户点名的停止条件，但只在**离开后声音明确
# 消失/远去**时才算（普通「转身离开／走出房间」不收——那本身就是场景切换，
# 实测全书 634 行全是这类泛词，收了会淹没成品）。正则刻意收窄到
# 「身后的声音断了」「走远了，再也听不见」这类明确表述。
EXIT_DEAF_RE = re.compile(
    r"身后的声音(?:断|消失|戛然而止)|"
    r"声音(?:被)?(?:关|隔|甩|留|堵)在(?:门|身后|门外)|"
    r"(?:走远|远去|离开|走出|步出)[^。；！？]{0,10}再也听不(?:见|到)|"
    r"再也听不(?:见|到)[^。；！？]{0,6}(?:身后的|那边的)?声音|"
    r"(?:脚步声|人声|喧闹|嘈杂)[^。；！？]{0,6}(?:渐渐|慢慢)?(?:远去|远了|听不见|消失)")

# 强烈情绪起伏会让持续声被"抽掉"一下。
# 判据用**身体反应**而不是情绪名词：写「恐惧」「震惊」的书到处都是（实测数百次），
# 而真正需要抽掉环境声的是「喘不上气」「眼前一黑」这种生理层面的瞬间。
SHOCK_RE = re.compile(
    r"浑身(一震|发抖|僵硬|发冷)|腿一软|站不住|喘不上气|呼吸一滞|"
    r"耳边(嗡|什么也听不见|一片轰鸣)|眼前(一黑|发黑)|天旋地转|"
    r"心跳到嗓子|后背发凉|汗毛(竖|倒)起")


def stops(chapter, scenes=None, limit=3):
    """一章里该标「（音效止）」的位置，{line: 理由}。

    限流的理由：用户说这是**少数情况**（"少数情况：场景主体角色听不到声音的
    各种状况、时间转场、强烈的情绪起伏"）。不加限流时，正文里所有「心头一紧」
    都会标一条，成品会被「音效止」塞满，反而看不见真正的收点。
    """
    out = {}
    for p in (chapter.get("paragraphs") or []):
        ln = p.get("line")
        t = (p.get("text") or "").strip()
        if ln is None or not t:
            continue
        r = stop_reason(t)
        if r:
            out[ln] = r
            if len(out) >= limit:
                break
    return out


# scene_map 定义的「离开某处」过渡声。章首不该用它们（开场没有「上一场」）。
try:
    import scene_map as _sm
    _EXIT_SOUNDS = set(_sm.EXIT_SOUNDS)
except Exception:
    _EXIT_SOUNDS = set()


def _bitsum(n):
    """确定性散列：把行号打散成 0–99。

    用乘法散列而不是取模：场景行号常常只相隔 3–8 行，`% 100` / `% 2` 会让
    相邻场景落进同一区间，出现「连着几个都有、接着一个都没有」，
    而要求是「约一半场景有氛围层」。
    """
    return ((int(n) * 2654435761 + 7919) >> 4) % 100


# 场所的室内外属性：只用来决定「底噪不足三条时补哪一句」。
# 洞穴算半室内（有回响但风能进来），放在室外侧更安全——室内底噪会把它压死。
INDOOR_PLACES = {"实验室", "室内", "大厅", "走廊", "地牢", "神殿",
                 "酒馆", "藏书", "营房"}
_INDOOR_FILL = ["室内空气低鸣", "窗外远处人声", "隔壁的动静"]
_OUTDOOR_FILL = ["远处环境流动", "风穿过开阔地", "开阔的空间底噪"]
# 没有场所的场景（情绪转折、过渡、章首）用最中性的一层，
# 别硬塞「窗外」「隔壁」——不知道有没有窗，写错了比不写更响。
_NEUTRAL_FILL = ["空气流动低鸣", "极远的模糊人声"]

# 氛围层的句式。同一个 mood 会在全书出现上百次，只写一句就是
# 「同一句重复 615 次」（11-14 踩过一次：同一句 84 次）。四种形态轮换，
# 加上每章基调不同，实际重复率能压下去。
_MOOD_PHRASES = [
    "；这一场要给人「%s」的感受",
    "；氛围往「%s」上压，但别铺满",
    "；听得出是「%s」，可没人说出口",
    "；空气里带着「%s」，一直不散",
]


def _scan(text, table, limit=2):
    """在正文里找某张表的命中项，按出现顺序，最多 limit 个。"""
    out = []
    for name, spec in table.items():
        for w in spec["words"]:
            if w in text:
                out.append((text.index(w), name, spec["sounds"]))
                break
        if len(out) >= limit:
            break
    out.sort(key=lambda x: x[0])
    return [(n, s) for _i, n, s in out]


def env_layers(text):
    """正文 → 地理/时间/噪音维度命中。返回 [(维度名, [声…])]，按「先写的先叠」。"""
    hits = []
    for name, sounds in _scan(text, WATER, 1):
        hits.append(("水·" + name, sounds))
    for name, sounds in _scan(text, TERRAIN, 1):
        hits.append(("地形·" + name, sounds))
    for name, sounds in _scan(text, FOOTING, 1):
        hits.append(("脚步·" + name, sounds))
    for name, sounds in _scan(text, NOISE, 1):
        hits.append(("噪音·" + name, sounds))
    for name, sounds in _scan(text, TIME_OF_DAY, 1):
        hits.append(("时段·" + name, sounds))
    for name, sounds in _scan(text, SEASON, 1):
        hits.append(("季节·" + name, sounds))
    return hits


def emotion_cue(text):
    """极端情绪 → 一条**持续性长音效**描述（绝大多数场景没有）。

    表现心情的短音效（耳鸣／屏住呼吸／心跳加快…）不在这里，
    它们属于单点音效，走 sfx_events.py 的 narrative 链路。
    """
    for pat, cue in EMOTION_CUES:
        if re.search(pat, text):
            return cue
    return ""


def silence_cue(text):
    """「完全寂静」→ 一条全静默**执行说明**（停止动作），或 ""。

    用户原话：停下所有音乐和音效、用高强度混响把环境音效最后一声拉成尾音。
    它不是音效、也不进 emotion，而是写进返回 dict 的 silence 字段。
    """
    for pat, cue in SILENCE_CUES:
        if re.search(pat, text):
            return cue
    return ""


# 位移词写在句尾的转场句：前半句人物还在上一场。
# 「看着马车缓缓消失在街角，然后带着一丝不舍，默默回到自己的小房间里」——
# 这一行不能拿来给新场景铺环境，否则室外声被带进室内（《守夜人》第 2 章 L119）。
_TAIL_MOVE_AHEAD_RE = re.compile(
    r"(?:看着|目送|望着|注视).{0,24}(?:消失|驶离|走远|远去)|"
    r"(?:消失|驶离|走远).{0,12}(?:街角|远处|视野)"
)
def _tail_move_at_end(text):
    """最后一个分句本身就是一个短的位移句——「然后…默默回到自己的小房间里」。

    不能只看句尾有没有位移词：「随后回到房间，坐下吃起早饭」的位移词在句中，
    后半句还有别的动作，人物已经落位，这一行仍可作新场景的环境证据。
    """
    parts = [c for c in re.split(r"[。！？；!?;，,]", text or "") if c.strip()]
    if not parts:
        return False
    last = parts[-1]
    return (len(last) <= 20
            and bool(re.search(r"回到|走进|来到|返回|钻进|跑回|进入", last)))


def _scene_text(chapter, scene, window=None):
    """取场景开头的正文（默认前 6 行）。整段几百行必然撞到泛词。

    位移词在句尾的转场行只跳过该行本身；转场标记仍留在原行，
    场景搭建的证据从下一行起算，避免把上一场的声音带进来。
    """
    n = window or 6
    lo, hi = scene["start"], min(scene["end"], scene["start"] + n)
    paras = chapter.get("paragraphs") or []
    if scene.get("transition"):
        for p in paras:
            if p.get("line") != lo:
                continue
            head = (p.get("text") or "").strip()
            if (_TAIL_MOVE_AHEAD_RE.search(head)
                    and _tail_move_at_end(head)):
                lo += 1
            break
    buf = []
    for p in paras:
        ln = p.get("line")
        if ln is None or ln < lo or ln > hi:
            continue
        t = (p.get("text") or "").strip()
        if t:
            buf.append(t)
    return "\n".join(buf)


def beds(chapter, scenes, mood_family="", max_env=4, max_mood=1, emotion_state=None):
    """每个场景 → 一组场景长音效。

    返回 {line: {...}}，dict 字段（契约固定，渲染端按这些名字接线）：
      env          必给，1–4 条：场所底噪 + 命中的地理/时间/噪音维度
      mood         一多半场景有：这一场要给人什么感受（规则模板，不是环境音）
      note         场景边界理由 / 时间转场说明
      place / layers
      emotion      约 1/100：只放**持续性长音效**描述；短音效一律不进
      emotion_long emotion 非空时恒 True，明确告诉渲染端这是长音效
      emotion_end  收点说明（如「随本场结束淡出」）
      silence      全静默的执行说明；空串=无

    emotion_state: 跨章共享的 {"credit": 0.0, "used": 0}。每成功搭出一组
      环境声积 0.01，攒满 1.0 且本场命中长音效/全静默 cue 才采纳一次
      （credit -= 1.0、used += 1）。命中率硬上限 1/100，且不会连续出现；
      不传时自建临时 state，保证单章调用不崩。短音效根本不进 beds，不受限流。
    """
    if emotion_state is None:
        emotion_state = {"credit": 0.0, "used": 0}
    emotion_state.setdefault("credit", 0.0)
    emotion_state.setdefault("used", 0)
    out = {}
    prev_text = None
    for s in scenes:
        if not s.get("build_ok", True):
            # 只覆盖 1–2 行的段不值得单独搭一组环境声（scene_map 已标记）
            continue
        text = _scene_text(chapter, s)
        env = list(s.get("sounds") or [])[:2]
        # 章首没有场所时，scene_map 给的是「空间过渡低频／脚步回响」——
        # 那是「离开某处」的过渡声，开场根本没离开过，听着像上一场没走完。
        # 换成通用底噪，等地理层命中再往上叠。
        if not s.get("place"):
            env = [x for x in env if x not in _EXIT_SOUNDS] or ["远处环境底噪"]
        layers = env_layers(text)
        # 维度最多补 2 条，且不与已有声重复——成品行太长没人看
        for _name, sounds in layers:
            if len(env) >= max_env:
                break
            for x in sounds:
                if x not in env and len(env) < max_env:
                    env.append(x)
        # 场景搭建至少三条：用户说「每到一个场景都必须先要搭建场景」，
        # 两条底噪叠不出空间感。地理/时间维度没命中时按室内外补通用层。
        if len(env) < 3:
            if not s.get("place"):
                fill = _NEUTRAL_FILL
            elif s.get("place") in INDOOR_PLACES:
                fill = _INDOOR_FILL
            else:
                fill = _OUTDOOR_FILL
            for x in fill:
                if len(env) >= 3:
                    break
                if x not in env:
                    env.append(x)
        if not env:
            continue

        # 1/100 稀有度：每成功搭出一组环境声攒 0.01。跨章共享同一个 state，
        # 攒满 1.0 且本场命中 cue 才采纳，确定性、不随机、不会连续出现。
        emotion_state["credit"] += 0.01

        # 氛围层：规则模板（_MOOD_PHRASES 四形态 + mood_family），不引模型。
        # 用户原话：「一多半场景也会有对应的氛围音效」——命中门槛约 60%。
        # 用行号做确定性散列，不用随机；不能用 start % 2，相邻场景行号
        # 会一起命中或一起不命中（实测第一章 8 个场景全有氛围层）。
        _h = _bitsum(int(s.get("start") or 0))
        mood = ""
        if mood_family and _h < 60:
            mood = _MOOD_PHRASES[_h % len(_MOOD_PHRASES)] % mood_family

        # 长音效 / 全静默 cue：仅当 credit 攒满才采纳，一次消耗 1.0。
        cue_long = emotion_cue(text)
        cue_sil = silence_cue(text)
        emo, emo_long, emo_end, sil = "", False, "", ""
        if emotion_state["credit"] >= 1.0 and (cue_long or cue_sil):
            emotion_state["credit"] -= 1.0
            emotion_state["used"] += 1
            if cue_long:
                emo = cue_long
                emo_long = True
                emo_end = "随本场结束淡出"
            if cue_sil:
                sil = cue_sil

        note = ""
        if s.get("why") and not str(s["why"]).startswith("章首"):
            note = str(s["why"])
        # 时间转场：相邻场景时段变化写进 note（契约不允许加新字段，
        # 追加一句让渲染端自然带出）。
        if prev_text is not None:
            to_stop, to_add = time_change(prev_text, text)
            if to_stop or to_add:
                seg = "时间转场：停%s、加%s" % (
                    "／".join(to_stop) or "旧时段声",
                    "／".join(to_add) or "新时段声")
                note = (note + "；" if note else "") + seg
        prev_text = text
        out[s["line"]] = {"env": env[:max_env], "mood": mood,
                          "emotion": emo, "emotion_long": emo_long,
                          "emotion_end": emo_end, "silence": sil,
                          "note": note,
                          "place": s.get("place") or "",
                          "layers": [n for n, _ in layers]}
    return out


def bed_line(v, max_items=4):
    """一组场景声 → 成品「（音效）：…」行里的正文（不含标签、不含句号前的空格）。

    放在这里而不是渲染层各自拼：成品里同一类行必须长得一样，
    两个调用点（精配 precision / 降级 render）各写一遍必然漂移。
    """
    if not v:
        return ""
    bits = "，".join((v.get("env") or [])[:max_items])
    if v.get("mood"):
        bits += v["mood"]
    return bits + "。"


def stop_reason(text, next_scene=None):
    """场景长音效该不该在这一段停（返回理由，空串=按场景切换自然结束）。

    用户 2026-11-15：「场景类长音效的停止，正常情况下是到场景切换时，但也要考虑少数情况：
    场景主体角色听不到声音的各种状况（昏迷、死亡、捂住耳朵、正在离开场景等）、
    时间转场（需要分辨什么音效要停止，以及需要增加什么音效）、
    强烈的情绪起伏（震惊、恐惧、伤心等等）」
    """
    if DEAF_RE.search(text or ""):
        m = DEAF_RE.search(text)
        return "主体听不到：%s" % m.group(0)
    if SHOCK_RE.search(text or ""):
        m = SHOCK_RE.search(text)
        return "情绪起伏抽掉持续声：%s" % m.group(0)
    if EXIT_DEAF_RE.search(text or ""):
        m = EXIT_DEAF_RE.search(text)
        return "离开场景、声音消失：%s" % m.group(0)
    return ""


def time_change(prev_text, now_text):
    """时间转场：两段文本的时段维度不同 → 返回 (要停的, 要加的)。"""
    a = dict(_scan(prev_text or "", TIME_OF_DAY, 1))
    b = dict(_scan(now_text or "", TIME_OF_DAY, 1))
    if a and b and set(a) != set(b):
        old = list(a.values())[0]
        new = list(b.values())[0]
        return ([x for x in old if x not in new], [x for x in new if x not in old])
    return ([], [])


def selftest():
    ok = total = 0

    def chk(cond, msg):
        nonlocal ok, total
        total += 1
        if cond:
            ok += 1
        else:
            print("  FAIL %s" % msg)

    hits = [n for n, _ in env_layers("河面上飘着雾，已经是深夜")]
    chk("水·河" in hits, "识别河流")
    chk("时段·夜晚" in hits, "识别夜晚")
    chk(len(env_layers("他走进河边，夜深了")) >= 1, "河边/夜深 至少命中一层")
    chk([n for n, _ in env_layers("机房里的服务器一直响")] == ["噪音·机房"], "识别机房且不误命中")
    chk([n for n, _ in env_layers("他如何是好")] == [], "「如何」不误命中河流")
    chk([n for n, _ in env_layers("草原上的风吹过牧草")] == ["地形·草原"], "识别草原")
    chk(emotion_cue("他心跳如鼓，几乎听不见别的声音") != "", "识别心跳")
    chk(emotion_cue("他走进房间坐下") == "", "普通段落无情绪音效")
    chk(stop_reason("他昏了过去") != "", "昏迷是停止条件")
    chk(stop_reason("他捂住了耳朵") != "", "捂耳是停止条件")
    # 「转身离开／走出房间」本身就是场景切换，新场景的环境声会自然覆盖，
    # 不该再标一条音效止（实测全书 600+ 行都是这类泛词）。
    chk(stop_reason("他转身离开了这里") == "", "普通离场不单独标停")
    chk(stop_reason("他坐下喝了口水") == "", "普通动作不停")
    chk(len(stops({"paragraphs": [{"line": i, "text": "他喘不上气，眼前一黑"}
                                  for i in range(1, 9)]})) <= 3, "音效止每章限流")
    old, new = time_change("夜色深沉", "天亮了，晨光透进来")
    chk(old and "夜虫持续" in old[0], "时间转场给出要停的声")
    chk(new and "清晨鸟鸣稀疏" in new[0], "时间转场给出要加的声")

    # 句尾位移的转场行不做环境证据（第 2 章 L119：人还在街角就铺室内音）
    ch_tail = {"paragraphs": [
        {"line": 1, "text": "吕亮道了谢，看着马车缓缓消失在街角，然后默默回到自己的小房间里。"},
        {"line": 2, "text": "房间内部简洁到有些冷清，床、桌、椅子。"}]}
    sc_tail = {"line": 1, "start": 1, "end": 2, "transition": True,
               "place": "室内", "sounds": ["室内房间底噪", "木质结构轻响"],
               "why": "进入「室内」", "build_ok": True}
    tail_text = _scene_text(ch_tail, sc_tail)
    chk("消失在街角" not in tail_text, "句尾位移转场行不当环境证据")
    chk("房间内部" in tail_text, "证据从下一行起算")
    ch_head = {"paragraphs": [
        {"line": 1, "text": "吕亮看着马车消失在街角，随后回到房间，坐下吃起早饭。"},
        {"line": 2, "text": "房间内部简洁到有些冷清，床、桌、椅子。"}]}
    chk("消失在街角" in _scene_text(ch_head, sc_tail), "位移词在句中的行仍留作证据")

    # beds 的结构
    ch = {"paragraphs": [{"line": i, "text": "他走进河边的木屋，外面下着细雨"} for i in range(1, 20)]}
    scenes = [{"line": 1, "start": 1, "end": 19, "sounds": ["室内房间底噪", "木质结构轻响"],
               "place": "室内", "why": "章首", "build_ok": True}]
    b = beds(ch, scenes, mood_family="不安")
    chk(1 in b, "场景产出底噪")
    chk(len(b[1]["env"]) <= 4, "环境声不超过 4 条")
    chk(len(b[1]["env"]) >= 3, "场景搭建至少 3 条（不满 3 条要补通用层）")
    chk(any("水·" in x or "雨" in x for x in b[1]["layers"]) or "雨打瓦面持续" in b[1]["env"],
        "叠上了雨")

    # ---- 长短音效拆分：短音效 cue 不进 emotion_cue ----
    for w in ["耳鸣", "嗡的一声", "世界突然安静", "什么也听不见",
              "声音全都消失", "屏住呼吸", "不敢出声", "连呼吸都停了",
              "心跳加快", "心跳加速", "怦然心动", "心口一紧"]:
        chk(emotion_cue(w) == "", "短音效不进 emotion_cue：%s" % w)
    chk(emotion_cue("他心跳如鼓，几乎听不见别的声音") != "", "长音效心跳仍识别")

    # ---- 全静默：silence_cue 识别，且不进 emotion ----
    chk(silence_cue("彻底心碎，万籁俱寂") != "", "silence_cue 识别彻底心碎")
    chk(silence_cue("连风都停了，死一般寂静") != "", "silence_cue 识别完全寂静")
    _sil = silence_cue("万籁俱寂")
    chk("停掉本场所有音乐" in _sil and "高强度混响" in _sil and "尾音" in _sil,
        "全静默说明写明停声+混响尾音")
    chk(emotion_cue("万籁俱寂，连风都停了") == "", "全静默不进 emotion_cue")
    chk(silence_cue("他走进房间坐下") == "", "普通段落无全静默")

    # ---- 4 个契约字段存在且正确（预置 credit 令场景必采纳）----
    st = {"credit": 0.99, "used": 0}
    ch1 = {"paragraphs": [{"line": 1, "text": "他心跳如鼓，走进房间"}]}
    sc1 = [{"line": 1, "start": 1, "end": 1, "sounds": ["室内房间底噪"],
            "place": "室内", "why": "测试", "build_ok": True}]
    v1 = beds(ch1, sc1, emotion_state=st)[1]
    for key in ["env", "mood", "note", "place", "layers",
                "emotion", "emotion_long", "emotion_end", "silence"]:
        chk(key in v1, "返回 dict 含契约字段 %s" % key)
    chk(v1["emotion"] != "", "预置 credit 命中长音效")
    chk(v1["emotion_long"] is True, "emotion_long 恒 True")
    chk("淡出" in v1["emotion_end"], "emotion_end 写明收点")
    chk(v1["silence"] == "", "无全静默时 silence 为空串")
    chk(st["used"] == 1 and st["credit"] < 1.0, "采纳消耗一次 credit/used")

    # 只命中全静默时，emotion 为空、silence 非空、emotion_long 为 False
    st2 = {"credit": 0.99, "used": 0}
    ch2 = {"paragraphs": [{"line": 1, "text": "彻底心碎，万籁俱寂，走进房间"}]}
    v2 = beds(ch2, sc1, emotion_state=st2)[1]
    chk(v2["emotion"] == "" and v2["emotion_long"] is False,
        "全静默不写进 emotion")
    chk(v2["silence"] != "", "全静默写进 silence")

    # ---- 1/100 限流：200 场景全命中 cue，采纳 ≤ 2，跨章共享 state 累计 ----
    ch200 = {"paragraphs": [{"line": i,
                             "text": "他心跳如鼓，万籁俱寂，走出房间"}
                            for i in range(1, 401)]}
    scenes200 = [{"line": 2 * i + 1, "start": 2 * i + 1, "end": 2 * i + 2,
                  "sounds": ["室内房间底噪"], "place": "室内", "why": "测试",
                  "build_ok": True} for i in range(200)]
    shared = {"credit": 0.0, "used": 0}
    b_a = beds(ch200, scenes200[:100], mood_family="不安", emotion_state=shared)
    b_b = beds(ch200, scenes200[100:], mood_family="不安", emotion_state=shared)
    adopted = sum(1 for v in list(b_a.values()) + list(b_b.values())
                  if v["emotion"] or v["silence"])
    chk(adopted <= 2, "200 场景全命中 cue，采纳数 ≤ 2（实测 %d）" % adopted)
    chk(shared["used"] == adopted, "跨章共享 state 累计 used 与实际采纳一致")
    chk(shared["used"] <= 2, "跨章累计采纳 ≤ 2")

    # 不传 emotion_state 也不崩、行为安全（自建临时 state）
    b_tmp = beds(ch200, scenes200[:10], mood_family="不安")
    chk(len(b_tmp) == 10, "不传 emotion_state 时单章调用不崩")

    # ---- 氛围层比例 > 50%（规则模板，非引模型）----
    ch100 = {"paragraphs": [{"line": i, "text": "他走进河边的木屋"}
                            for i in range(1, 201)]}
    scenes100 = [{"line": 2 * i + 1, "start": 2 * i + 1, "end": 2 * i + 2,
                  "sounds": ["室内房间底噪"], "place": "室内", "why": "测试",
                  "build_ok": True} for i in range(100)]
    b_mood = beds(ch100, scenes100, mood_family="不安")
    with_mood = sum(1 for v in b_mood.values() if v["mood"])
    chk(with_mood > 50, "氛围层比例 > 50%%（实测 %d/100）" % with_mood)

    # ---- 离开场景窄正则：普通离场仍不标停 ----
    chk(stop_reason("他走出门，身后的声音断了") != "", "离开后声音明确消失要标停")
    chk(stop_reason("他走远了，再也听不见身后的喧闹") != "", "走远听不见要标停")
    chk(stop_reason("他转身离开了这里") == "", "普通转身离开仍不标停")
    chk(stop_reason("他走出房间") == "", "普通走出房间仍不标停")

    print("scene_bed selftest: %d/%d" % (ok, total))
    return ok == total


if __name__ == "__main__":
    import sys
    sys.exit(0 if selftest() else 1)
