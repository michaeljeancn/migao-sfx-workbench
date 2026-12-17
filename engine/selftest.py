#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
跨题材规则层回归测试（零算力、无需模型、无需网络）
====================================================
目的：确保规则是【通用汉语规则】，不悄悄拟合某一本书的设定。
运行： python selftest.py
退出码：全部通过 0，有失败 1。

三类检查：
  ① 题材用例：西幻 / 都市悬疑 / 古风 / 科幻 / 日常，跨题材共用一套通用规则，
     不给任何按书配置（places / exclusions 为空），验证「该标的标、不该标的不标」。
  ② 按书配置机制：验证排除表确实可插拔（换一本书换一份配置）。
  ③ 真实书快照：两本书各跑一遍规则层，打印标签分布，便于版本间人工比对回归。

v3 关键判据：建筑物名称（塔/城/楼/大厦/街道/城市名）一律不产生音效标签。
因此「九环高塔是组织还是物理塔」这类问题从规则层彻底消失，无需按书排除。
"""
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
import local_analyze as la

HERE = os.path.dirname(os.path.abspath(__file__))


def _up(*parts):
    """开发态资源（书稿、角色表）不在引擎目录里：从本文件向上找，最多 4 级。

    2026-11-14 目录收敛后引擎在 migao-sfx/engine/，书稿在仓库根的上一层，
    所以不能再写死 `HERE/..`；找不到就退回旧路径，行为不变。
    """
    d = HERE
    for _ in range(4):
        p = os.path.join(d, *parts)
        if os.path.exists(p):
            return p
        d = os.path.dirname(d)
    return os.path.join(HERE, *parts)

# (题材, 原文, 期望 env 含, 期望 env 不含, 期望 action 含, 说明)
CASES = [
    # —— 建筑物：组织/专名/头衔/物理建筑一律不标，只有声学空间与声源才标 ——
    ("西幻", "那几座高塔活了过来", [], ["塔", "室内", "室外"], [], "动作对象，建筑物不产生标签"),
    ("西幻", "九环高塔中的法师们低声交谈", [], ["塔"], [], "组织名+范围词，整类不标"),
    ("西幻", "前往高塔前一定要告诉我", [], ["塔"], [], "时间表达"),
    ("西幻", "回到高塔后他一直没出门", [], ["塔"], [], "时间表达"),
    ("西幻", "他站在塔前面，风很大", ["风"], ["塔"], [], "前后不改变声学环境"),
    ("西幻", "九环高塔的前方一片空地", [], ["塔"], [], "前后不改变声学环境"),
    ("西幻", "塔内传来脚步声", ["室内"], ["塔"], ["脚步"], "内外改变混响→只标声学空间"),
    ("西幻", "塔外下着雨", ["室外", "雨"], ["塔"], [], "内外+天气"),
    ("西幻", "教堂里面很安静", ["教堂", "室内"], ["塔"], [], "功能场所+内部空间"),
    ("西幻", "城墙上方挂着旗", [], ["城"], [], "行政区位不标"),
    ("西幻", "魔力从四座高塔之上灌入天空之城", [], ["塔", "城"], [], "上下/建筑物均不标"),
    ("都市", "城内灯火通明", [], ["城", "火"], [], "灯火非火焰；行政区位不标"),
    ("都市", "大厦下面停着车", [], ["楼"], [], "建筑物不标，停着的车不发声"),
    ("都市", "西城的雪下了一夜", [], ["城", "雪", "夜"], [], "行政区位不标；雪是名词、夜是时间，均不发声"),
    ("古风", "今晚的太原街头很漂亮", ["室外"], ["城", "街道"], [], "太原(行政区划)不标；街头是室外声学空间，要铺底"),
    ("古风", "东城的城主府", [], ["城"], [], "行政区位/头衔不标"),
    ("日常", "楼上有人敲门", [], ["楼"], ["门"], "楼不标，门声保留"),
    ("日常", "屋内生着火", ["室内", "火"], [], [], "封闭空间+真火"),
    ("科幻", "空间站外的风暴越来越猛", ["风"], [], [], "真实天气"),
    ("科幻", "山顶的观测仪被吹坏了", ["山"], [], [], "自然地理后缀保留"),

    # —— 不该标：成语 / 抽象 / 颜色 / 触感 / 专名用字 ——
    ("都市", "得知消息，他泪如雨下", [], ["雨"], [], "成语比喻"),
    ("都市", "于和这是来了手调虎离山", [], ["山"], [], "成语比喻"),
    ("都市", "无数画面从他脑海中闪过", [], ["海"], [], "抽象词"),
    ("都市", "她雪白的脸上没有表情", [], ["雪"], [], "颜色形容词"),
    ("都市", "天边一片火红的晚霞", [], ["火"], [], "颜色形容词"),
    ("都市", "他的眼神略微空洞了一下", [], ["洞穴"], [], "空洞≠洞穴"),
    ("古风", "基尔伯诺雨林深处", [], ["雨"], [], "雨林是地貌不是降雨"),

    # —— 不发声的自然现象：纯视觉/天文/静态不产生环境音标签 ——
    # 用户判据：不是所有自然现象都有声音（雾、霞光、太阳、月亮…）。
    # 这些现象的氛围职责在 tone_layer 氛围词表（浓雾→诡谲），与环境音景是两条通路。
    # 唯一例外：闪电必然伴随雷声，折算为「雷」→ 打雷音效，不自造「闪电声」。
    ("都市", "清晨的雾气渐渐散去，一切都朦胧起来", [], ["雾"], [], "雾是视觉现象不发声"),
    ("西幻", "一道闪电划破夜空，紧接着雷声炸响", ["雷"], ["闪电"], ["雷声"], "闪电折算为打雷，不出闪电声"),
    ("西幻", "一道闪电划破夜空", ["雷"], ["闪电"], [], "无雷字时闪电仍折算为打雷"),
    ("都市", "他快如闪电般冲了出去", [], ["雷", "闪电"], [], "闪电是比喻不出打雷音效"),
    ("都市", "湖面结了一层冰，安静得没有声响", ["湖"], ["冰"], [], "静态冰不发声；湖面有环境声"),
    ("古风", "天边霞光万丈，太阳缓缓升起，月亮尚未隐去", [], [], [], "霞光/太阳/月亮是视觉现象不发声"),

    # —— 时间属性：不单独发声，声音来自其所在的环境 ——
    ("都市", "夜晚的室外一片安静", ["室外"], ["夜", "清晨", "黄昏"], [], "夜晚的声音是室外环境本身，不是时间"),
    ("都市", "夜晚的房间里亮着一盏灯", ["室内"], ["夜"], [], "夜晚房间与白天房间同为室内"),
    ("都市", "清晨的森林里鸟鸣阵阵", ["森林"], ["清晨"], ["鸟鸣"], "清晨不标，声来自森林/鸟鸣"),
    ("都市", "黄昏时分他走在那条街上", [], ["黄昏"], [], "时间词不产生音效标签"),

    # —— 雪：名词不发声，踩雪归脚步；山：裸字不发声，只认配合方位词 ——
    ("都市", "在雪地里一深一浅的走着", [], ["雪"], ["脚步"], "踩雪本质是脚步声"),
    ("都市", "他踏雪而行，留下脚印", [], ["雪"], ["脚步"], "踏雪=脚步"),
    ("都市", "窗外大雪纷飞，一片雪白", [], ["雪"], [], "雪的静态描写不发声"),
    ("都市", "她踩着雪白的玉足走到甲板上", [], [], [], "雪白是形容词，不是踩雪"),
    ("古风", "来到山脚下，山腰上是树林", ["山", "森林"], [], [], "山脚/山腰方位词承载环境"),
    ("古风", "山上的风一阵阵吹来", ["山", "风"], [], [], "山上方位+真实风声"),
    ("古风", "远处是青山与绿水", [], ["山"], [], "青山是视觉不标，不产生山标签"),

    # —— 名词不发声：行政区划/地名不标，声学活动才标 ——
    # 用户判据：「小镇热闹无比 / 城市人声鼎沸」有音效是因为「热闹/鼎沸」这些
    # 声学活动，不是「小镇/城市」这个词；命名、区位、隶属描述与音效无关。
    ("都市", "这座城市人声鼎沸", ["人群"], [], [], "声学活动发声，不是地名发声"),
    ("都市", "小镇上热闹无比", ["人群"], [], [], "热闹是声学活动"),
    ("都市", "小镇叫格林威治，位于王国北部，隶属于第三区", [], [], [], "命名/区位/隶属不发声"),
    ("都市", "首都巴黎是法国的中心城市", [], [], [], "行政区划/地名不发声"),
    ("都市", "城市很大，人口三百万", [], [], [], "抽象人口描述不发声"),
    ("都市", "流落街头多年", [], ["室外"], [], "成语『流落街头』误命中被剔除"),

    # —— 街道/小巷是室外声学空间，要环境铺底 ——
    ("都市", "他走在街道上", ["室外"], [], [], "街道不在建筑物内部，是室外空间"),
    ("都市", "她在小巷里奔跑", ["室外"], [], [], "小巷是室外空间"),
    ("都市", "人行道被踩得咯吱响", ["室外"], ["脚步"], [], "人行道室外+脚步"),
    ("都市", "他转身往地下室外走去", ["室内"], ["室外"], [], "地下室+外不切成室外"),

    # —— 带明确声源的功能室内空间单列，与房间/地下室分开 ——
    ("科幻", "服务器机房里机器嗡嗡作响", ["机房"], [], [], "功能场所单列，不并成笼统室内"),
    ("都市", "车间里锤声叮当", ["车间"], [], [], "车间有独立声学特征"),

    # —— 必须保留：真实环境 / 声源 / 天气 ——
    ("都市", "暴风雨来了，窗外一片模糊", ["暴风雨"], [], [], "真实天气不能误删"),
    ("都市", "金川东湖边的水库口发现一具女尸", ["湖"], [], [], "真实水体"),
    ("西幻", "教堂的钟声敲响，神圣而肃穆", ["教堂"], [], ["钟声"], "真实声源+场所"),
    ("日常", "屋里传来一阵笑声", ["室内"], [], ["笑"], "真实动作声+封闭空间"),
]


def run_cases():
    ok = 0
    print("=== ① 跨题材用例（纯通用规则，无任何按书配置）===")
    for genre, text, want_env, no_env, want_act, note in CASES:
        a, e = la._rule_tag(text)
        miss = [x for x in want_env if x not in e]
        extra = [x for x in no_env if x in e]
        miss_a = [x for x in want_act if x not in a]
        good = not (miss or extra or miss_a)
        ok += good
        flag = "PASS" if good else "FAIL"
        detail = ""
        if not good:
            detail = f"  缺={miss} 多={extra} 动作缺={miss_a}"
        print(f"[{flag}] {genre:<4} {text[:20]:<22} env={e!s:<24} action={a!s:<12} {note}{detail}")
    print(f"小计：{ok}/{len(CASES)} 通过\n")
    return ok, len(CASES)


def run_book_config():
    print("=== ② 按书配置可插拔（换书换配置，不写死在通用规则里）===")
    checks = [
        ("短书排除表挡人名", "文小风站在门口", ["文小风"], "风"),
        ("主书排除表挡机构名", "海军军官走进来", ["海军"], "海"),
    ]
    ok = 0
    for name, text, ex, absent in checks:
        a, e = la._rule_tag(text, ex)
        good = absent not in e
        ok += good
        print(f"[{'PASS' if good else 'FAIL'}] {name}: env={e}")
    # 城市/街道专名不再产生任何地点标签
    a, e = la._rule_tag("太原，坞城路", [], ["太原", "坞城路"])
    good = not any(x in e for x in ("街道", "城", "塔", "楼"))
    ok += good
    print(f"[{'PASS' if good else 'FAIL'}] 地点专名不产生标签: env={e}")
    print(f"小计：{ok}/3 通过\n")
    return ok, 3


def run_book_snapshots():
    print("=== ③ 真实书规则层快照（人工比对版本回归）===")
    # 书稿不入库：要跑真实快照就把样本路径放进环境变量，没有就跳过。
    # 这条只作人工回归对照，本就不计入通过率。
    books = [
        ("西幻长篇", os.environ.get("MIGAO_SAMPLE_BOOK", "")),
        ("都市悬疑", os.environ.get("MIGAO_SAMPLE_BOOK_2", "")),
    ]
    for name, path in books:
        if not os.path.exists(path):
            print(f"  {name}: 未找到 {path}（跳过）")
            continue
        lines = open(path, encoding="utf-8", errors="ignore").read().splitlines()
        book = os.path.basename(path)
        ex = la.load_exclusions(os.path.join(HERE, "exclusion_terms.json"), book=book)
        pl = la.load_place_terms(os.path.join(HERE, "exclusion_terms.json"), book=book)
        hits = 0
        space = 0
        building_leak = 0
        for i, t in enumerate(lines, 1):
            a, e = la._rule_tag(t, ex, pl)
            if a or e:
                hits += 1
            space += sum(1 for x in e if x in ("室内", "室外"))
            building_leak += sum(1 for x in e if x in ("塔", "城", "楼", "街道"))
        print(f"  {name}: {len(lines)} 行 / 命中 {hits} 行 / 声学空间 {space} 处 / "
              f"建筑物标签泄漏 {building_leak} 处（应为 0）/ 按书排除 {len(ex)} 条")


def run_sfx_profile():
    """④ 音效画像：类型决定特殊音效用多少、用哪一类，且不影响写实书。"""
    import sfx_events as se
    import tone_layer as tl

    print("=== ④ 音效画像（类型 → 特殊音效用量；题材规则按需放开）===")
    ok = 0
    n = 0

    def check(name, cond, detail=""):
        nonlocal ok, n
        n += 1
        ok += bool(cond)
        print(f"[{'PASS' if cond else 'FAIL'}] {name}{('  ' + detail) if detail else ''}")

    # (1) 类型 → 档位
    for cat, want, label in [("xuanhuan", "fantastic", "玄幻"), ("kehuan", "fantastic", "科幻"),
                             ("dushi", "grounded", "都市"), ("wenxue", "grounded", "文学"),
                             ("tonghua", "fantastic", "童话"), ("wuxia", "hybrid", "武侠")]:
        p = tl.sfx_profile_for(cat, [], "")
        check(f"{label} → {want}", p["key"] == want, f"实际 {p['key']}")

    # (2) 幻想 > 写实（用量真的不同）
    fant = tl.sfx_profile_for("xuanhuan", ["dark", "hot"], "male")
    grnd = tl.sfx_profile_for("xianshi", ["warm"], "male")
    check("幻想类特殊音效占比高于写实类",
          fant["special_ratio"][1] > grnd["special_ratio"][1],
          f"{fant['special_ratio']} vs {grnd['special_ratio']}")
    check("幻想类配额密度高于写实类", fant["density"] > grnd["density"],
          f"{fant['density']} vs {grnd['density']}")

    # (3) 喜剧：允许卡通滑稽（现实不存在的声），且写实书不给
    comic = tl.sfx_profile_for("xiju", ["comic"], "publish")
    check("喜剧基调 → 加入卡通滑稽族", "cartoon" in comic["families"], str(comic["families"]))
    check("写实类不带卡通族", "cartoon" not in grnd["families"], str(grnd["families"]))

    # (4) 儿童频道加卡通；出版频道更克制
    kid = tl.sfx_profile_for("ertong", ["light"], "kids")
    pub = tl.sfx_profile_for("wenxue", ["warm"], "publish")
    check("儿童频道 → 允许卡通化", "cartoon" in kid["families"], str(kid["families"]))
    check("出版频道更克制", pub["density"] < tl.sfx_profile_for("wenxue", ["warm"], "")["density"],
          f"{pub['density']}")

    # (5) 手动覆盖生效
    more = tl.sfx_profile_for("dushi", ["light"], "male", override="more")
    less = tl.sfx_profile_for("dushi", ["light"], "male", override="less")
    check("手动加/减能改变用量", more["density"] > less["density"],
          f"{more['density']} vs {less['density']}")

    # (6) 未登记类型不崩，按半写实起步并标记
    unk = tl.sfx_profile_for("不存在的类型", [], "")
    check("未登记类型 → hybrid 且标未登记", unk["key"] == "hybrid" and not unk["registered"])

    # (7) 规则开关：题材专属素材只在对应画像下进池
    paras = [{"line": 1, "detectable": True, "action_text": "他脚下一滑，摔了个四脚朝天。",
              "clean": "他脚下一滑，摔了个四脚朝天。"},
             {"line": 2, "detectable": True, "action_text": "伺服电机转动，气闸缓缓开启。",
              "clean": "伺服电机转动，气闸缓缓开启。"}]
    plain = se.detect_events(paras, [], {})
    cartoon_ev = se.detect_events(paras, [], {}, sfx_families=["cartoon"])
    tech_ev = se.detect_events(paras, [], {}, sfx_families=["tech"])
    check("未指定画像时题材素材不进池（零回归）", 1 not in plain and 2 not in plain,
          str({k: v["sounds"] for k, v in plain.items()}))
    check("卡通画像下才出滑稽音效", any("卡通" in s for s in cartoon_ev.get(1, {}).get("sounds", [])),
          str(cartoon_ev.get(1, {}).get("sounds")))
    check("科技画像下才出机械音效", any("伺服" in s for s in tech_ev.get(2, {}).get("sounds", [])),
          str(tech_ev.get(2, {}).get("sounds")))

    # (8) 类别判定：实录 vs 特殊
    check("脚步声算实录", not se.is_special("脚步声"))
    check("能量池嗡鸣算特殊音效", se.is_special("能量池低频嗡鸣"))
    check("卡通滑倒算特殊音效", se.is_special("卡通滑倒（boing）"))

    # (8b) 叙事类 4 个检索子类：只影响找声，不改判定
    check("叙事子类共 4 个", len(se.NARRATIVE_SUBS) == 4, str(list(se.NARRATIVE_SUBS)))
    check("闪回归转场", se.sub_of("闪回 whoosh（反向）") == "transition")
    check("自动转场声归转场", se.sub_of("转场 whoosh（短促上扫）") == "transition")
    check("主观心跳归内心", se.sub_of("主观心跳（近麦）") == "inner")
    check("会议远景归群像", se.sub_of("会议室人声远景（低通）") == "crowd")
    check("时间放慢归情感", se.sub_of("时间放慢的处理声") == "emotion")
    check("非叙事声无子类", se.sub_of("脚步声") == "")
    _bd = se.narrative_breakdown({1: {"sounds": ["转场 whoosh（短促上扫）", "主观心跳（近麦）", "脚步声"]}})
    check("拆分只统计叙事声", _bd == {"transition": 1, "inner": 1}, str(_bd))
    check("叙事族声明了 4 个子类",
          tl.SFX_FAMILIES["narrative"].get("subs") == ["transition", "inner", "crowd", "emotion"])

    # (9) 写实不等于零：下限硬 5%，上限是弹性水位（可铺满）
    check("写实档下限 5%（永不归零）", grnd["special_ratio"][0] >= 0.05,
          str(grnd["special_ratio"]))
    check("写实档上限 20%", abs(grnd["special_ratio"][1] - 0.20) < 1e-6,
          str(grnd["special_ratio"]))
    check("三档都带影视化叙事族",
          all("narrative" in tl.sfx_profile_for(c, [], "")["families"]
              for c in ("xuanhuan", "wuxia", "dushi")),
          str(tl.sfx_profile_for("dushi", [], "")["families"]))
    check("上限是弹性水位、允许铺满",
          bool(grnd.get("fill_allowed")) and tl.SFX_CEIL == 1.0)

    # (10) 写实正文里的转场 / 内心 / 沉默 / 会议 / 情感时刻 → 叙事类设计声
    real_text = [
        {"line": 1, "detectable": True, "action_text": "他心里一沉，没有说话。",
         "clean": "他心里一沉，没有说话。"},
        {"line": 2, "detectable": True, "action_text": "沉默了片刻，会议室里没人抬头。",
         "clean": "沉默了片刻，会议室里没人抬头。"},
        {"line": 3, "detectable": True, "action_text": "四目相对，时间仿佛静止。",
         "clean": "四目相对，时间仿佛静止。"},
    ]
    narr = se.detect_events(real_text, [], {}, sfx_families=["narrative"])
    narr_all = [s for v in narr.values() for s in v["sounds"]]
    check("写实场景能出内心/沉默/会议/情感声",
          any("主观心跳" in s for s in narr_all)
          and any("耳鸣" in s for s in narr_all)
          and any("会议室" in s for s in narr_all)
          and any("空气凝滞" in s for s in narr_all), str(narr_all))
    check("不传画像时叙事规则不进池（零回归）",
          not any("narrative" == se.sound_class(s)
                  for v in se.detect_events(real_text, [], {}).values()
                  for s in v["sounds"]))
    check("叙事类算特殊音效（非实录）",
          se.is_special("转场 whoosh（短促上扫）") and se.is_special("主观心跳（近麦）")
          and se.sound_class("空气凝滞（低频铺底）") == "narrative")

    # 转场：场景明确切换处自动补一条过渡声（写实书 5% 的来源之一）
    fake_scenes = [{"id": "室内", "line": 1, "sounds": [], "transition": True}]
    tr = se.detect_events(real_text[:1], [], {}, scenes=fake_scenes,
                          sfx_families=["narrative"])
    check("转场点自动补过渡声",
          any("转场 whoosh" in s for s in tr.get(1, {}).get("sounds", [])),
          str(tr.get(1, {}).get("sounds")))

    # (11) 喜剧是基调，不是类型：能叠在任何类型上，不改类型档位
    xh_comic = tl.sfx_profile_for("xuanhuan", ["comic"], "male")
    check("喜剧基调可叠在玄幻上（玄幻喜剧仍是幻想档）",
          xh_comic["key"] == "fantastic" and "cartoon" in xh_comic["families"],
          f"{xh_comic['key']}/{xh_comic['families']}")
    check("喜剧基调可叠在写实类型上（都市喜剧不改成幻想档）",
          tl.sfx_profile_for("dushi", ["comic"], "male")["key"] == "grounded"
          and "cartoon" in tl.sfx_profile_for("dushi", ["comic"], "male")["families"])

    # (12) 减法清单是弹性的：没超过水位不给，且不会压到 5% 以下
    import precision as pr
    def mk_before(n_special, n_plain):
        b = {}
        for i in range(n_special):
            b[i + 1] = [("sfx", "（音效）：能量池低频嗡鸣，脚步声。")]
        for j in range(n_plain):
            b[100 + j] = [("sfx", "（音效）：脚步声，衣料摩擦。")]
        return b
    within = pr.sfx_trim_advice(mk_before(2, 8), grnd)     # 20% 水位内
    over = pr.sfx_trim_advice(mk_before(10, 0), grnd)      # 明显超出
    check("未超水位不给减法清单（弹性）", within == [], str(within))
    check("明显超出才给清单", len(over) > 0, str(over[:2]))
    check("清单不会压到下限以下", len(over) <= 10 - int(round(0.05 * 20)), str(len(over)))

    print(f"小计：{ok}/{n} 通过\n")
    return ok, n


def run_mood_note():
    """⑤ 次基调：本章「主+次」的次项要进成品音乐行（只标首条、重复不标）。"""
    import tone_layer as tl

    print("=== ⑤ 次基调 → 音乐行暗流标注 ===")
    ok = 0
    card = {"families": {"松弛与日常": {"type": "氛围", "genre": "轻",
                                        "cue": "温暖、宁静", "search": "warm"}},
            "alt_ratio": 0}
    seg = {"role": "氛围", "role_word": "轻快", "start": 10,
           "bgm_type": "", "bgm_genre": ""}

    def check(name, cond, detail=""):
        nonlocal ok
        ok += bool(cond)
        print("[%s] %s%s" % ("PASS" if cond else "FAIL", name,
                              "" if cond else "  " + detail))

    a = tl.music_line(seg, card, {}, first=True, mood_note="诡谲")
    check("首条音乐行带暗流", "；暗流：诡谲" in (a or ""), str(a))
    b = tl.music_line(seg, card, {}, first=False, mood_note="诡谲")
    check("后续音乐行不重复标暗流", "暗流" not in (b or ""), str(b))
    c = tl.music_line(dict(seg, role_word="诡谲"), card, {}, first=True, mood_note="诡谲")
    check("描述词就是次基调时不再标注", "暗流" not in (c or ""), str(c))
    d = tl.music_line(seg, card, {}, first=True, mood_note="诡谲、紧张")
    check("多个次基调按顿号并列", "；暗流：诡谲、紧张" in (d or ""), str(d))
    print(f"小计：{ok}/4 通过\n")
    return ok, 4


def run_opening_mood():
    """⑥ 正文判定与本章基调的覆盖顺序（三层都不命中才轮到基调）。"""
    import tone_layer as tl

    print("=== ⑥ 正文判定 / 本章基调的覆盖顺序 ===")
    ok = 0
    seg = {"role": "情绪", "role_word": "恐惧", "start": 3, "bgm_type": "",
           "bgm_genre": ""}

    def check(name, cond, detail=""):
        nonlocal ok
        ok += bool(cond)
        print("[%s] %s%s" % ("PASS" if cond else "FAIL", name,
                              "" if cond else "  " + detail))

    plain = "清晨的阳光透过窗户，花香顺着清风漫步在屋中，令人心旷神怡。"
    jealous = "他抑制不住从心底泛起的恐惧，冷汗湿透了后背。"
    # 三层全不命中：纯对白，没有场景要素也没有情绪词。
    dialog = "\u3000\u3000\u201c你来了。\u201d他抬起头，把杯子放下。"

    a = tl.effective_seg(seg, plain, first=True, mood_feel="轻快、明快")
    check("段首有场景要素 → 氛围接住（不是基调）",
          a["role_word"] == "温馨" and a["role"] == "氛围", str(a))
    b = tl.effective_seg(seg, plain, first=False, mood_feel="轻快、明快")
    check("非首条同样按正文判（氛围层不分首末）",
          b["role_word"] == "温馨" and b["role"] == "氛围", str(b))
    c = tl.effective_seg(seg, jealous, first=True, mood_feel="轻快、明快")
    check("正文有明确情绪 → 听正文的", c["role_word"] == "恐惧", str(c))
    d = tl.effective_seg(seg, dialog, first=True, mood_feel="轻快、明快")
    check("三层全不命中 + 首条 → 用本章基调定调",
          d["role_word"] == "轻快" and d["role"] == "氛围", str(d))
    e = tl.effective_seg(seg, dialog, first=False, mood_feel="轻快、明快")
    check("三层全不命中 + 非首条 → 维持上游判断",
          e["role_word"] == "恐惧", str(e))
    f = tl.effective_seg(seg, dialog, first=True, mood_feel="")
    check("没判过基调且三层不命中 → 维持上游判断",
          f["role_word"] == "恐惧", str(f))
    print(f"小计：{ok}/6 通过\n")
    return ok, 6


def run_music_layers():
    """⑦ 环境 / 情绪 / 氛围三层：优先级 环境 > 情绪 > 氛围（用户 11-16 定）。"""
    import tone_layer as tl

    print("=== ⑦ 音乐三层判定（环境 > 情绪 > 氛围）===")
    ok = 0
    seg = {"role": "", "role_word": "", "start": 3, "bgm_type": "", "bgm_genre": ""}

    def check(name, cond, detail=""):
        nonlocal ok
        ok += bool(cond)
        print("[%s] %s%s" % ("PASS" if cond else "FAIL", name,
                              "" if cond else "  " + detail))

    # ① 环境压过情绪：场景里有人在奏乐，角色同时在害怕。
    env = ("王宫花园里，乐队吹奏着舒心的曲调。他站在廊下，"
           "心底泛起熟悉的恐惧。")
    a = tl.scan_scene_music(env)
    check("环境音乐压过情绪（乐队+吹奏 高于 恐惧）",
          a == ("开心", "环境"), str(a))
    # ② 情绪压过氛围：阳光花香里写着明确的恐惧。
    b = tl.scan_scene_music("清晨的阳光与花香里，他只觉得恐惧。")
    check("情绪压过氛围（恐惧 高于 阳光花香）", b == ("恐惧", "情绪"), str(b))
    # ③ 氛围兜底：没有情绪词，场景要素必须接住。
    c = tl.scan_scene_music("清晨的阳光透过窗户，花香顺着清风漫步在屋中。")
    check("没有情绪时氛围接住（阳光花香 → 温馨）", c == ("温馨", "氛围"), str(c))
    # ④ 比喻不算环境音乐。
    d = tl.scan_scene_music("死亡、战争、杀戮成为了这个世界的主旋律。")
    check("「成为…主旋律」是比喻，不算环境音乐", d is None, str(d))
    # ⑤ 无乐器的吟唱是施法咒语，不是音乐。
    e = tl.scan_scene_music("他神色肃穆，吟唱道：夜晚的主宰，亡灵的女王。")
    check("无乐器的吟唱不算环境音乐",
          e is None or e[1] != "环境", str(e))
    # ⑥ 环境成立但判不出场景族：只改作用域，味道沿用上游。
    f = tl.effective_seg(dict(seg, role="情绪", role_word="紧张"),
                         "洛朗弹奏着手中的竖琴。", first=False)
    check("环境判不出场景 → 只改作用域、味道沿用上游",
          f["role"] == "环境" and f["role_word"] == "紧张", str(f))
    print(f"小计：{ok}/6 通过\n")
    return ok, 6


def run_bgm_env_boundary():
    """⑧ 配乐分段：环境乐是硬边界（用户 11-16 指正：花园乐队被悲愤吞掉）。"""
    import sfx_tool as st

    print("=== ⑧ 配乐分段：环境是硬边界 ===")
    ok = 0

    def check(name, cond, detail=""):
        nonlocal ok
        ok += bool(cond)
        print("[%s] %s%s" % ("PASS" if cond else "FAIL", name,
                              "" if cond else "  " + detail))

    def cue(ln, role, word):
        return {"line": ln, "bgm_type": "室内乐", "bgm_genre": "轻松",
                "role": role, "role_word": word, "env": []}

    # 类型/风格全程一致，只有作用域在中途切成「环境」。旧规则「作用域只标注不切段」
    # 会把花园乐队并进段首的悲愤段，成品继续播悲愤音景。
    cues = ([cue(i, "情绪", "悲愤") for i in range(1, 11)] +
            [cue(i, "环境", "热闹") for i in range(11, 14)] +
            [cue(i, "情绪", "悲愤") for i in range(14, 24)])
    segs = st.build_bgm_segments([{"cues": cues}], gap=60, min_span=5, max_span=150)
    roles = [s["role"] for s in segs]
    check("环境乐从情绪段中切出（%d 段）" % len(segs),
          len(segs) == 3 and roles.count("环境") == 1, str(roles))
    env_seg = next((s for s in segs if s["role"] == "环境"), None)
    check("短环境段不被碎段合并吞回",
          bool(env_seg) and env_seg["start"] == 11 and env_seg["end"] == 13,
          str(env_seg))

    # 氛围 ↔ 情绪 只是同一首曲子的味道变化，仍只标注不切段（否则配乐会被切碎）。
    cues2 = ([cue(i, "氛围", "温馨") for i in range(1, 11)] +
             [cue(i, "情绪", "紧张") for i in range(11, 21)])
    segs2 = st.build_bgm_segments([{"cues": cues2}], gap=60, min_span=5, max_span=150)
    check("氛围↔情绪不切段（%d 段）" % len(segs2), len(segs2) == 1, str(len(segs2)))

    # 单行环境乐（正文只一句「乐队吹奏着舒心的曲调」）也必须切段：
    # 它已被规则双条件钉死，不该再等连续 window 行投票。
    cues3 = ([cue(i, "情绪", "悲愤") for i in range(1, 11)] +
             [cue(11, "环境", "热闹")] +
             [cue(i, "情绪", "悲愤") for i in range(12, 22)])
    segs3 = st.build_bgm_segments([{"cues": cues3}], gap=60, min_span=5, max_span=150)
    env3 = [s for s in segs3 if s["role"] == "环境"]
    check("单行环境乐也切段（%d 段）" % len(segs3),
          len(env3) == 1 and env3[0]["start"] == 11 and env3[0]["end"] == 11,
          str([(s["start"], s["end"], s["role"]) for s in segs3]))

    # 编制锁定：正文写明了乐器，类型就是硬事实（用户 11-16：「如果有明确的说明，
    # 当然不应该覆盖，但如果只是说奏乐，那就无所谓了」）。
    import tone_layer as TL
    check("写明编制→管乐（乐队吹奏）",
          TL.scan_env_instrument("王宫花园中，乐队的乐师们正吹奏着舒心的曲调。") == "管乐",
          TL.scan_env_instrument("王宫花园中，乐队的乐师们正吹奏着舒心的曲调。"))
    check("只说奏乐→不限编制",
          TL.scan_env_instrument("远处传来演奏声，曲调舒缓。") == "",
          TL.scan_env_instrument("远处传来演奏声，曲调舒缓。"))

    # 口味档不许改「正文写明编制」的环境段类型，但风格照旧可以染（对照见下一项）
    cues4 = ([cue(i, "情绪", "悲愤") for i in range(1, 9)] +
             [dict(cue(9, "环境", "开心"), bgm_type="管乐", type_locked=True)] +
             [cue(i, "情绪", "悲愤") for i in range(10, 20)])
    ref4 = [{"when_role": ["环境"], "type": "钢琴", "genre": "古典"}]
    segs4 = st.build_bgm_segments([{"cues": cues4}], gap=60, min_span=5,
                                  max_span=150, reference=ref4)
    env4 = [x for x in segs4 if x["role"] == "环境"]
    check("口味档不覆盖正文写明的编制",
          bool(env4) and env4[0]["type"] == "管乐" and env4[0]["genre"] == "古典",
          str([(x["role"], x["type"], x["genre"]) for x in segs4]))

    # 对照：正文没说编制时，口味档照旧可以特化——守卫不能过宽
    cues5 = ([cue(i, "情绪", "悲愤") for i in range(1, 9)] +
             [dict(cue(9, "环境", "演奏"), bgm_type="弦乐")] +
             [cue(i, "情绪", "悲愤") for i in range(10, 20)])
    segs5 = st.build_bgm_segments([{"cues": cues5}], gap=60, min_span=5,
                                  max_span=150, reference=ref4)
    env5 = [x for x in segs5 if x["role"] == "环境"]
    check("没写编制时口味档仍可特化",
          bool(env5) and env5[0]["type"] == "钢琴", str(env5))

    print(f"小计：{ok}/8 通过\n")
    return ok, 8


def run_human_review_learn():
    """⑨ 人工评审：明确改写才学，一票即学，同类扩散；保留 / 未提不受影响。"""
    import render_docx as R

    print("=== ⑨ 人工评审学习（人工 > 预设）===")
    ok = 0

    def check(name, cond, detail=""):
        nonlocal ok
        ok += bool(cond)
        print("[%s] %s%s" % ("PASS" if cond else "FAIL", name, "" if cond else "  " + detail))

    chapters = [
        {"line": 1, "title": "第一章 测试",
         "paragraphs": [{"line": i, "clean": ""} for i in range(1, 21)]},
        {"line": 30, "title": "第二章 测试",
         "paragraphs": [{"line": i, "clean": ""} for i in range(30, 61)]},
    ]
    meta = {"chapter": "第一章 测试", "chapter_index": 1}

    def seg(st, role, word, typ, gen):
        return {"start": st, "end": st + 9, "role": role, "role_word": word,
                "bgm_type": typ, "bgm_genre": gen}

    def fb(entries):
        return {"meta": meta, "entries": entries}

    def ent(line, disp, note, role, word):
        return {"line": line, "kind": "music", "disposition": disp, "note": note,
                "role": role, "role_word": word}

    # ① 用户在「氛围·温馨」上写明改弦乐 → 同类段跟着改，别的味道不动，样章不动
    bg = [seg(10, "氛围", "温馨", "钢琴", "古典"),
          seg(30, "氛围", "温馨", "钢琴", "古典"),
          seg(40, "氛围", "恐惧", "电子", "黑暗")]
    n, p = R.apply_chapter1_style(
        bg, fb([ent(12, "rewrite", "改成弦乐", "氛围", "温馨")]), chapters)
    check("同类段跟随人工意见（%d 段 / %d 规则）" % (n, p),
          n == 1 and bg[1]["bgm_type"] == "弦乐" and bg[1]["bgm_genre"] == "古典",
          str([(x["start"], x["bgm_type"], x["bgm_genre"]) for x in bg]))
    check("样章整章原样（点了保留的也在里面）",
          bg[0]["bgm_type"] == "钢琴" and bg[0]["bgm_genre"] == "古典", str(bg[0]))
    check("不同描述词不跟着改", bg[2]["bgm_type"] == "电子", str(bg[2]))

    # ② 只点保留 / 没提 → 一条规则都不立
    bg2 = [seg(30, "氛围", "温馨", "钢琴", "古典")]
    n2, p2 = R.apply_chapter1_style(
        bg2, fb([ent(12, "keep", "", "氛围", "温馨")]), chapters)
    check("保留/未提不产生规则",
          n2 == 0 and p2 == 0 and bg2[0]["bgm_type"] == "钢琴", "%d/%d" % (n2, p2))

    # ③ 备注只说「不对」没说改成什么 → 不学（不能瞎改全书）
    bg3 = [seg(30, "氛围", "温馨", "钢琴", "古典")]
    n3, p3 = R.apply_chapter1_style(
        bg3, fb([ent(12, "rewrite", "这段不太对", "氛围", "温馨")]), chapters)
    check("没写清改成什么就不学",
          n3 == 0 and p3 == 0 and bg3[0]["bgm_type"] == "钢琴", "%d/%d" % (n3, p3))

    # ④ 否定语气：不要钢琴、换成弦乐 → 只学弦乐，不能反向学成用钢琴
    bg4 = [seg(30, "氛围", "温馨", "钢琴", "古典")]
    n4, p4 = R.apply_chapter1_style(
        bg4, fb([ent(12, "rewrite", "不要钢琴，换成弦乐", "氛围", "温馨")]), chapters)
    check("否定语气不反向学（%d/%d）" % (n4, p4),
          bg4[0]["bgm_type"] == "弦乐", str(bg4[0]))

    # ⑤ 人工意见高于正文编制锁定：环境段锁着管乐，用户说弦乐就弦乐
    bg5 = [seg(30, "环境", "开心", "管乐", "古典")]
    bg5[0]["type_locked"] = True
    n5, p5 = R.apply_chapter1_style(
        bg5, fb([ent(12, "rewrite", "改成弦乐", "环境", "开心")]), chapters)
    check("人工意见压过编制锁定",
          n5 == 1 and bg5[0]["bgm_type"] == "弦乐", str(bg5[0]))

    print(f"小计：{ok}/7 通过\n")
    return ok, 7


def run_role_colors():
    """角色配色：槽位够不够、前 40 名是否一人一色、字够不够清楚。"""
    import role_render as rr
    ok = n = 0

    def check(name, cond, detail=""):
        nonlocal ok, n
        n += 1
        if cond:
            ok += 1
        print(("[PASS] " if cond else "[FAIL] ") + name + (("  " + str(detail)) if detail else ""))

    slots = rr._slots()
    check("配色槽位 ≥120（%d 个）" % len(slots), len(slots) >= 120, len(slots))
    worst = min(rr.contrast_ratio(x[2], x[3]) for x in slots)
    check("每个槽对比度 ≥4.5:1（最低 %.2f）" % worst, worst >= 4.5, round(worst, 2))

    big = {"chapters": {"第%d章" % i: {"blocks": {
        "1": {"line": 1, "pred": "甲%02d" % i},
        "2": {"line": 2, "pred": "甲%02d" % ((i + 1) % 40)}}}
        for i in range(40)}}
    cc = rr.assign_colors(big)
    top = list(cc)[:40]
    hues = {round(rr._hex_hue(cc[x][0])) for x in top}
    check("前 40 名一人一个色相（%d 种）" % len(hues), len(hues) == 40, len(hues))
    check("前 40 名字色互不相同",
          len({cc[x][0] for x in top}) == 40, len({cc[x][0] for x in top}))
    def _gap(i):
        d = abs(rr._hex_hue(cc["甲%02d" % i][0])
                - rr._hex_hue(cc["甲%02d" % ((i + 1) % 40)][0])) % 360
        return min(d, 360 - d)

    check("前 40 名同章两人色相差 ≥8°",
          all(_gap(i) >= 8 for i in range(40)),
          min(_gap(i) for i in range(40)))

    print(f"小计：{ok}/{n} 通过\n")
    return ok, n


def run_delivery_rules():
    """出稿四条硬约束：前缀内联、标签词上限、演员别名归一、对白不留空。

    这几条都是 12-04 成品事故的复现点，必须锁死在自检里——上一次坏掉的
    身份台账 824 行零覆盖，才让假角色名一路走到成品。
    """
    print("=== ⑩ 出稿硬约束（前缀位置 / 标签词 / 演员别名 / 对白不留空）===")
    ok = n = 0

    def check(desc, cond, got=""):
        nonlocal ok, n
        n += 1
        if cond:
            ok += 1
            print("[PASS] " + desc, got)
        else:
            print("[FAIL] " + desc, got)

    import re
    import role_render as rr
    import tone_layer as tl
    import actor_cast as AC

    # ① 前缀贴在引号前，叙述不上色
    x = rr.flat_dialogue_p(
        "司祭少年神色呆呆的看着对方的美貌，喃喃自语道：“其实……男的也不是不行。”",
        "【司祭少年-男】", "3F5368", "EDF1F5")
    runs = re.findall(r"<w:r>(?:<w:rPr>(.*?)</w:rPr>)?<w:t[^>]*>(.*?)</w:t>", x, re.S)
    shaded = [t for r, t in runs if "w:shd" in (r or "")]
    plain = [t for r, t in runs if "w:shd" not in (r or "")]
    check("前缀贴在引号前（段首是叙述，不是前缀）",
          runs and "【" not in runs[0][1] and runs[0][1].startswith("司祭少年"),
          runs[0][1][:12] if runs else "")
    check("叙述不上色（只有前缀与台词带底纹）",
          len(shaded) == 2 and plain and plain[0].startswith("司祭少年"),
          "上色 %d 段 / 不上色 %d 段" % (len(shaded), len(plain)))
    check("引号后的叙述也不上色",
          rr.flat_dialogue_p("“嗯？”德亚疑惑的看向魔女。", "【德亚-男】",
                             "3F5368", "EDF1F5").count("w:shd") == 2)
    sysp = rr.flat_dialogue_p("【你使用了0环法术‘抄写术’】",
                             "【系统-米线-女】", "3F5368", "EDF1F5")
    check("系统面板不往【】里面插前缀",
          sysp.count("<w:r>") == 2, sysp.count("<w:r>"))
    nest = rr.split_dialogue_spans("他说：“他说‘走’吧。”")
    check("嵌套单引号不会提前闭合",
          len(nest) == 2 and nest[1][0] and nest[1][1].endswith("”"), nest)
    check("纯对白（无叙述）前缀在最前",
          rr.flat_dialogue_p("“嗯？”", "【德亚-男】", "3F5368",
                             "EDF1F5").startswith("<w:p><w:pPr>"))

    # ①b 同一个位置规则也要覆盖「原稿本来就是 docx」的保真路径
    import tempfile
    import zipfile
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    tmp = tempfile.mkdtemp(prefix="sfx_fix_")
    src = os.path.join(tmp, "src.docx")
    dst = os.path.join(tmp, "out.docx")
    NS = ("<w:document xmlns:w=\"%s\"><w:body>" % W)
    body = ("<w:p><w:r><w:t>第一章 测试</w:t></w:r></w:p>"
            "<w:p><w:r><w:t xml:space=\"preserve\">　　他抬头看了看天，低声道：“走吧。”</w:t></w:r></w:p>")
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("word/document.xml", NS + body + "<w:sectPr/></w:body></w:document>")
    res = {"chapters": {"第一章 测试": {
        "blocks": {"2": {"line": 2, "kind": "dialogue", "pred": "甲",
                        "source": "规则", "text": "x"}},
        "cast": [{"name": "甲", "gender": "男"}]}}}
    rr.write_painted_docx(src, res, dst, actors={"甲": "声一"},
                          genders={"甲": "男"})
    fx = zipfile.ZipFile(dst).read("word/document.xml").decode("utf-8")
    fruns = re.findall(r"<w:r>(?:<w:rPr>(.*?)</w:rPr>)?<w:t[^>]*>(.*?)</w:t>", fx, re.S)
    fshaded = [t for rp, t in fruns if "w:shd" in (rp or "")]
    # fruns[0] 是章标题，正文段从 fruns[1] 起
    check("docx 源：前缀落在缩进之后、引号之前",
          len(fruns) >= 4 and fruns[1][1].startswith("　　")
          and "【" not in fruns[1][1] and fruns[2][1].startswith("【"),
          [t[:14] for rp, t in fruns])
    check("docx 源：叙述不上色，只染引号里的台词",
          fshaded == ["【甲-声一-男】", "“走吧。”"], fshaded)

    # ② 标签词最多 3 个；首位可配器，其余必须是情绪/氛围词
    long_cue = "惶恐、阴冷；辽阔、苍茫；更空"
    got = tl.cap_tags(long_cue)
    check("6 个词的旧 cue 收到 3 个以内", len(tl.music_tags("（音乐起）：" + got)) <= 3, got)
    check("层次词不当检索词", "更空" not in got, got)
    got2 = tl.cap_tags("肃穆、庄严；神圣、崇敬", {"bgm_type": "钢琴"})
    tags2 = tl.music_tags("（音乐起）：" + got2)
    check("首位可以用主要配器", tags2 and tags2[0] == "钢琴", got2)
    check("第 2、3 位都是情绪/氛围词",
          all(t in tl.MUSIC_MOOD_WORDS for t in tags2[1:]), tags2)
    # 首位可以是主乐器，也可以是主风格（用户 12-04：一件乐器盖不住时放宽到风格）
    check("风格词在闭集里", "摇滚" in tl.MUSIC_STYLES and "交响乐" in tl.MUSIC_STYLES,
          sorted(tl.MUSIC_STYLES))
    rock = tl.cap_tags("肃穆、庄严", {"bgm_type": "摇滚"})
    check("首位可以用主风格", tl.music_tags("（音乐起）：" + rock)[0] == "摇滚", rock)
    sym = tl.cap_tags("肃穆、庄严", {"bgm_type": "交响乐"})
    check("交响乐也能当首位", tl.music_tags("（音乐起）：" + sym)[0] == "交响乐", sym)
    mixed = tl.cap_tags("摇滚、肃穆、庄严、阴冷", None)
    mt = tl.music_tags("（音乐起）：" + mixed)
    check("风格占首位时仍是 3 个以内", len(mt) <= 3 and mt[0] == "摇滚", mt)
    check("第 2/3 位仍只收情绪/氛围词",
          all(t in tl.MUSIC_MOOD_WORDS for t in mt[1:]), mt)
    check("分析词表含风格词",
          all(w in la.BGM_TYPE_VOCAB for w in ("摇滚", "交响乐", "爵士", "国风")),
          la.BGM_TYPE_VOCAB)
    _sys, _usr = la.build_messages_hybrid(
        [(1, "王宫花园里，乐队奏起庄严的乐曲。", [], [])])
    check("提示词要求主乐器或主风格", "主乐器或主风格" in _sys, _sys[:80])
    # 模型给的主乐器不能被 cue 里的风格词挤掉；两个词表必须能互相对上
    prio = tl.cap_tags("古典、庄严", {"bgm_type": "钢琴"})
    check("模型给的主乐器优先于风格词",
          tl.music_tags("（音乐起）：" + prio)[0] == "钢琴", prio)
    check("分析词表都能当首位", set(la.BGM_TYPE_VOCAB) <= tl.MUSIC_PRIMARY,
          sorted(set(la.BGM_TYPE_VOCAB) - tl.MUSIC_PRIMARY))
    check("提示词示例词都在词表里",
          all(w in la.BGM_TYPE_VOCAB for w in
              ("钢琴", "小提琴", "弦乐", "交响乐", "摇滚", "爵士", "国风")),
          la.BGM_TYPE_VOCAB)
    bad = tl.cap_tags("温暖的钢琴像水一样漫过来，压得人喘不过气")
    check("文学性描写不放行（退到中性词）",
          not tl._is_literary(bad) and len(tl.music_tags("（音乐起）：" + bad)) == 1, bad)

    # ③ 演员分配按别名表归一：写简称能落到全名那个人身上
    idx = {"德亚.卡文迪许": {"level": "主角", "gender": "男"},
           "卡米尔": {"level": "主角", "gender": "女"}}
    amap = {"德亚": {"to": "德亚.卡文迪许", "src": "auto", "why": "西式全名"}}
    got3 = AC.expand({"德亚": "米糕", "卡米尔": "米线"}, idx, aliases=amap)
    check("写简称「德亚」能对到「德亚.卡文迪许」",
          got3.get("德亚.卡文迪许") == "米糕", got3)
    check("对不上的角色不会被硬塞演员",
          AC.expand({"不存在的人": "甲"}, idx, aliases=amap) == {})

    # ④ 兜底：任何对白都不能留空
    import role_assign as RA
    paras = []
    blocks = {}
    for i in range(6):
        kind = "dialogue" if i in (1, 2, 4) else "narration"
        paras.append({"kind": kind, "text": "“第%d句”" % i, "line": i})
        blocks[i] = {"line": i, "kind": kind, "pred": "甲" if i == 1 else RA.UNK,
                     "suggest": RA.UNK, "source": "未定", "text": "“第%d句”" % i}
    st = {}
    RA._fill_unowned(paras, blocks, st, set())
    left = [i for i, b in blocks.items()
            if b["kind"] == "dialogue" and b["pred"] == RA.UNK]
    check("无主对白全部接上最近说话人", not left, "剩余 %d 条" % len(left))
    check("兜底结果记了低置信来源", blocks[2].get("source") in ("接续", "后接", "兜底"),
          blocks[2].get("source"))

    # ④b 身份词清理把 pred 打回未定之后，终补必须再补一遍并补回名单
    res = {"t": {
        "cast": [{"name": "甲", "level": "主角"}],
        "blocks": {
            "1": {"line": 1, "kind": "dialogue", "pred": "甲", "suggest": "甲", "source": "规则"},
            "2": {"line": 2, "kind": "dialogue", "pred": "未定", "suggest": "卫兵", "source": "未定"},
            "3": {"line": 3, "kind": "dialogue", "pred": "未定", "suggest": "未定", "source": "未定"},
            "4": {"line": 4, "kind": "narration", "pred": "未定", "suggest": "未定", "source": "未定"}}}}
    st2 = {}
    RA._final_fill(res, st2)
    bl = res["t"]["blocks"]
    check("终补：suggest 提成 pred", bl["2"]["pred"] == "卫兵", bl["2"]["pred"])
    check("终补：仍空的接最近说话人", bl["3"]["pred"] == "卫兵", bl["3"]["pred"])
    check("终补：补位名字回到角色表",
          "卫兵" in {e["name"] for e in res["t"]["cast"]},
          [e["name"] for e in res["t"]["cast"]])
    check("终补：叙述段不受影响", bl["4"]["pred"] == "未定", bl["4"]["pred"])

    print(f"小计：{ok}/{n} 通过\n")
    return ok, n

def run_identity_gates():
    """同人证据链的闸门：可区分特征 vs 类属词、裸头衔、假扮、合并不越界。"""
    import role_identity as RI
    ok = n = 0
    def check(name, cond, got=""):
        nonlocal ok, n
        n += 1
        ok += 1 if cond else 0
        print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else "  ← %s" % (got,)))

    check("类属词不算可区分特征：木精灵",
          "精灵" not in RI._distinct_feats("木精灵"), RI._distinct_feats("木精灵"))
    check("类属词不算可区分特征：高等精灵",
          "精灵" not in RI._distinct_feats("高等精灵"), RI._distinct_feats("高等精灵"))
    check("类属词仍记在类属集里",
          "精灵" in RI._class_words("高等精灵"), RI._class_words("高等精灵"))
    check("发色算可区分特征", "银发" in RI._distinct_feats("银发少女"),
          RI._distinct_feats("银发少女"))
    check("衣着定语算可区分特征", "暗月教服" in RI._distinct_feats("身穿暗月教服的女子"),
          RI._distinct_feats("身穿暗月教服的女子"))
    for t in ("大祭司", "典狱长", "大萨满", "海军大臣", "皇帝", "黑袍人",
              "大王子", "二王子", "王后", "村长", "女仆", "闺蜜", "侍者",
              "亲信", "军官", "低环法师", "禁卫军团长", "龙首", "银龙",
              "绿龙", "黑龙"):
        check("裸头衔被识别：%s" % t, RI._bare_ident(t), RI._ident_of(t))
    check("带定语的具体写法不算裸头衔", not RI._bare_ident("苏赛塔尼国王"),
          RI._bare_ident("苏赛塔尼国王"))
    check("原文定语写法被识别", RI._titled_form("苏赛塔尼国王"))
    check("人名不算裸头衔", not RI._bare_ident("德亚.卡文迪许"))

    # 合并只在「确定是同一人」时发生：同族不并、性别不相容不并、裸头衔不成条。
    L = RI.Ledger()
    e1 = L.new("高等精灵", 10)
    sc = RI.ChapterScan(L, "第X章 测试", ["德亚"])
    got, conf, why = sc.resolve("木精灵", 30)
    check("木精灵不会并进高等精灵", got is not e1, got.display() if got else None)
    check("同族不判确定", conf != "确定", conf)

    L2 = RI.Ledger()
    L2.new("银发少女", 1)
    sc2 = RI.ChapterScan(L2, "第X章 测试", [])
    got2, conf2, why2 = sc2.resolve("银发少年", 5)
    check("银发少年不会并进银发少女", got2 is None or got2.desc != "银发少女",
          got2.display() if got2 else None)

    got3, conf3, why3 = sc2.resolve("大王子", 8)
    check("裸头衔不成条目", got3 is None, got3.display() if got3 else None)

    # 假扮：引导语写黑袍人，台词自称德亚，不能把对白改记到德亚名下。
    L3 = RI.Ledger()
    a = L3.new("德亚", 1)
    L3.rename(a, "德亚")
    L3.new("黑袍人", 2)
    sc3 = RI.ChapterScan(L3, "第X章 测试", ["德亚", "黑袍人"])
    paras = [{"line": 3, "kind": "narration", "clean": "黑袍人压低声音道。",
              "action_text": "黑袍人压低声音道", "text": "黑袍人压低声音道。"},
             {"line": 4, "kind": "dialogue", "clean": "“我叫德亚。”",
              "action_text": "", "speech_text": "我叫德亚。", "text": "“我叫德亚。”"}]
    blocks = {4: {"line": 4, "kind": "dialogue", "speech_text": "我叫德亚。"}}
    sc3.scan(paras, blocks)
    rec = sc3.by_line.get(4) or {}
    check("假扮：仍归说话人", rec.get("entry") is not None and
          rec["entry"].display() == "黑袍人",
          rec["entry"].display() if rec.get("entry") else None)
    check("假扮：不判确定", rec.get("conf") != "确定", rec.get("conf"))
    check("假扮：记下自称", rec.get("claimed") == "德亚", rec.get("claimed"))

    # 边界：描述性指称（银发少年）说「我叫德亚」就是正常自报，不降级。
    L5 = RI.Ledger()
    L5.new("银发少年", 1)
    sc5 = RI.ChapterScan(L5, "第X章 测试", ["德亚"])
    blk5 = {2: {"line": 2, "kind": "dialogue", "speech_text": "我叫德亚。"}}
    sc5.scan([{"line": 1, "kind": "narration", "clean": "银发少年开口。",
               "action_text": "银发少年开口", "text": "银发少年开口。"},
              {"line": 2, "kind": "dialogue", "clean": "“我叫德亚。”",
               "action_text": "", "speech_text": "我叫德亚。", "text": "“我叫德亚。”"}],
             blk5)
    rec5 = sc5.by_line.get(2) or {}
    check("正常自报不降级", rec5.get("conf") == "确定" and
          rec5["entry"].display() == "德亚",
          (rec5.get("conf"), rec5["entry"].display() if rec5.get("entry") else None))

    # 章名造人：只有人/队伍词能当场景名，说明书式的章名一律不产名。
    check("非人群章名不再产名：大命令术的使用规范",
          RI._title_noun("第一章 大命令术的使用规范") == "",
          RI._title_noun("第一章 大命令术的使用规范"))
    check("人群章名仍可用：暗杀小队",
          RI._title_noun("第五章 卫道者与暗杀小队") == "暗杀小队",
          RI._title_noun("第五章 卫道者与暗杀小队"))
    ent = RI.Entry(1, "苏赛塔尼国王", 1)
    ent.add_ident("晨曦教宗")
    check("一人可挂多个身份", len(ent.idents) >= 1, ent.idents)
    check("身份不与真名混同", set(ent.idents) <= {"苏赛塔尼国王", "晨曦教宗", "国王"},
          ent.idents)

    # 写不出地点、章名也不是人群词：不造「成员甲」，交给龙套。
    L6 = RI.Ledger()
    sc6 = RI.ChapterScan(L6, "第一章 大命令术的使用规范", [])
    blk6 = {1: {"line": 1, "kind": "dialogue", "pred": "", "suggest": ""}}
    sc6.scan([{"line": 1, "kind": "dialogue", "clean": "“走吧。”",
               "action_text": "", "speech_text": "走吧。", "text": "“走吧。”"}],
             blk6)
    rep6 = RI.build({"chapters": {"第一章 大命令术的使用规范": {"cast": [],
                                                            "blocks": blk6}}}, None)
    check("无场景时不造成员甲", not any("成员甲" in str(e["display"]) for e in rep6["entries"]),
          [e["display"] for e in rep6["entries"]])
    check("无场景时落龙套标记", blk6[1].get("lobby") is True or
          blk6[1].get("pred") in ("", "未定"),
          (blk6[1].get("lobby"), blk6[1].get("pred")))

    # 别名形态闸门：自动产出必须是「像一个称呼」，用户指定的放行。
    import role_alias as RAL
    check("残片别名被拒：个买他命的人", not RAL.alias_shape_ok("个买他命的人"),
          RAL.alias_shape_ok("个买他命的人"))
    check("连词前缀被拒：就连寂静教会的教宗",
          not RAL.alias_shape_ok("就连寂静教会的教宗"))
    check("连词前缀被拒：而寂静教会的教宗",
          not RAL.alias_shape_ok("而寂静教会的教宗"))
    check("过长别名被拒", not RAL.alias_shape_ok(" A" * 20))
    check("正常别名放行：卡文迪许伯爵", RAL.alias_shape_ok("卡文迪许伯爵"))
    check("用户指定豁免", RAL.alias_shape_ok("就连寂静教会的教宗", src="user"))
    app = RAL.apposition("真正让德亚动杀心的，是那个买他命的人，也就是大王子。")
    check("apposition 不再产出残片",
          not any(a.endswith("的人") for a, _b, _s in app), app)

    # 头衔 + 已知人名，需 ≥2 次才认（一次笔误或转述不构成等同声明）。
    paras = [{"line": 1, "kind": "narration", "clean": "魔女梅薇丝把圣女梅薇丝的头给"},
             {"line": 2, "kind": "narration", "clean": "魔女梅薇丝没有再说话"},
             {"line": 3, "kind": "narration", "clean": "魔女只出现一次的名字甲"}]
    got = RI.titled_claims(paras, {"梅薇丝", "名字甲"}, ["魔女"], min_hits=2)
    check("两次以上才升级", [c[:2] for c in got] == [("魔女", "梅薇丝")], got)
    check("只出现一次的不升级", all(c[1] != "名字甲" for c in got), got)
    # 字面量扫描的三个边界：每段每对只计一次、定语前缀不算、长的头衔先命中
    # 也不能把短头衔的那对吃掉（「木精灵阿普顿」不该算成「精灵阿普顿」）。
    gap = [{"line": 1, "kind": "narration",
            "clean": "魔女梅薇丝走开，魔女梅薇丝又回来"},
           {"line": 2, "kind": "narration", "clean": "半精灵卡米尔站着，木精灵阿普顿坐着"}]
    got2 = RI.titled_claims(gap, {"梅薇丝", "卡米尔", "阿普顿"},
                            ["魔女", "精灵", "木精灵"])
    check("同段只计一次", [(c[0], c[1], c[2]) for c in got2] == [], got2)
    check("定语前缀不算整条头衔",
          not any(c[0] == "精灵" for c in got2), got2)
    # 同一段里两种头衔各命中一次，凑够 2 次才认
    two = [{"line": 1, "kind": "narration", "clean": "木精灵阿普顿说"},
           {"line": 2, "kind": "narration", "clean": "木精灵阿普顿又"}]
    got3 = RI.titled_claims(two, {"阿普顿"}, ["精灵", "木精灵"])
    check("带定语的头衔自身成立", [(c[0], c[1]) for c in got3] == [("木精灵", "阿普顿")],
          got3)

    L4 = RI.Ledger()
    L4.new("魔女", 1)
    me = L4.new("梅薇丝", 2)
    L4.rename(me, "梅薇丝")
    merged = L4.merge_titled("魔女", "梅薇丝")
    check("裸头衔并入具体人", merged is not None and merged.display() == "梅薇丝",
          merged.display() if merged else None)
    check("合并后裸头衔不再是独立条目",
          L4.find_surface("魔女") is L4.find_surface("梅薇丝"),
          L4.find_surface("魔女").display() if L4.find_surface("魔女") else None)

    # 只读模式：绝不改 pred/source/eid/cast，只产出报告。
    r1 = {"version": "t", "chapters": {"第1章 测试": {
        "cast": [{"name": "魔女", "level": "配角"}, {"name": "德亚", "level": "主角"}],
        "blocks": {"1": {"line": 1, "kind": "dialogue", "pred": "魔女",
                         "suggest": "魔女", "source": "规则"}}}}}
    blk1 = r1["chapters"]["第1章 测试"]["blocks"]["1"]
    cast1 = list(r1["chapters"]["第1章 测试"]["cast"])
    _d1 = {"chapters": [{"title": "第1章 测试", "paragraphs": [
        {"line": 1, "kind": "narration", "clean": "德亚推开门道。",
         "action_text": "德亚推开门道", "text": "德亚推开门道。"}]}]}
    rep = RI.build(r1, _d1, apply_changes=False)
    check("只读模式不改 pred", blk1.get("pred") == "魔女", blk1.get("pred"))
    check("只读模式不改 source", blk1.get("source") == "规则", blk1.get("source"))
    check("只读模式不写 eid", "eid" not in blk1, blk1)
    check("只读模式不动 cast", r1["chapters"]["第1章 测试"]["cast"] == cast1,
          r1["chapters"]["第1章 测试"]["cast"])
    check("只读模式仍建台账", len(rep["entries"]) >= 1,
          [e["display"] for e in rep["entries"]])
    check("只读模式产出报告", "report" in rep and rep["report"]["entries"] >= 1,
          list(rep.keys()))
    check("报告列出裸头衔", "魔女" in rep["report"]["bare_titles"],
          rep["report"]["bare_titles"])

    # 一个裸头衔指到多个人时不能当合并白名单（法师→5 人、银龙→2 人）。
    cl = [("法师", "德亚", 3, 1, ""), ("法师", "艾维斯", 5, 2, ""),
          ("银龙", "亚摩斯", 4, 3, ""), ("银龙", "伊格妮丝", 4, 4, ""),
          ("管家", "凯尔特", 10, 5, "")]
    uq = RI.unique_titled(cl)
    check("多义头衔不进拟合并", [c[0] for c in uq] == ["管家"], uq)
    check("多义头衔单独列清单",
          [x["bare"] for x in RI.ambiguous_titled(cl)] == ["法师", "银龙"],
          RI.ambiguous_titled(cl))
    # 报告里是 dict（还带 chapter），不是 5 元组；两种形状都要能判。
    # 255 章全量第一次跑到这里就因为多一个字段解包失败。
    cd = [{"bare": "管家", "name": "凯尔特", "hits": 10, "line": 5,
           "snippet": "", "chapter": "第一章"},
          {"bare": "法师", "name": "德亚", "hits": 3, "line": 1,
           "snippet": "", "chapter": "第一章"},
          {"bare": "法师", "name": "艾维斯", "hits": 5, "line": 2,
           "snippet": "", "chapter": "第二章"}]
    check("报告 dict 形状也能判唯一头衔",
          [RI._pair_of(c)[0] for c in RI.unique_titled(cd)] == ["管家"],
          RI.unique_titled(cd))
    check("报告 dict 形状也能列多义",
          [x["bare"] for x in RI.ambiguous_titled(cd)] == ["法师"],
          RI.ambiguous_titled(cd))
    # 报告里一处命中一条：同一个「魔女梅薇丝」在第 130/154/198 章各一条。
    # 按条目数判多义会把唯一的「魔女＝梅薇丝」误判成多义，和自己白名单打架。
    same = [{"bare": "魔女", "name": "梅薇丝", "hits": 3, "line": 14010,
             "snippet": "", "chapter": "第一百三十章"},
            {"bare": "魔女", "name": "梅薇丝", "hits": 7, "line": 17418,
             "snippet": "", "chapter": "第一百五十四章"},
            {"bare": "魔女", "name": "梅薇丝", "hits": 2, "line": 23973,
             "snippet": "", "chapter": "第一百九十八章"}]
    check("同一对多处命中不算多义", not RI.ambiguous_titled(same),
          RI.ambiguous_titled(same))
    check("同一对多处命中只留一条白名单", len(RI.unique_titled(same)) == 1,
          RI.unique_titled(same))
    check("白名单取命中数最高的那条", RI.unique_titled(same)[0]["hits"] == 7,
          RI.unique_titled(same)[0])
    mixed = same + [{"bare": "教宗", "name": "柯尔卡迪二世", "hits": 4,
                     "line": 6843, "snippet": "", "chapter": "第二十章"},
                    {"bare": "教宗", "name": "格莉丝塔芙", "hits": 2,
                     "line": 27213, "snippet": "", "chapter": "第二百四十章"}]
    check("真多义按人名判", [x["bare"] for x in RI.ambiguous_titled(mixed)] == ["教宗"],
          RI.ambiguous_titled(mixed))
    check("真多义不进白名单", [x.get("bare") for x in RI.unique_titled(mixed)] == ["魔女"],
          RI.unique_titled(mixed))

    # 同样一份结果，写回模式应当仍能补上 pred（阶段二开关打开时行为不变）。
    r2 = {"version": "t", "chapters": {"第1章 测试": {
        "cast": [{"name": "德亚", "level": "主角"}],
        "blocks": {"2": {"line": 2, "kind": "dialogue", "pred": "",
                         "suggest": "", "source": "未定"}}}}}
    _d2 = {"chapters": [{"title": "第1章 测试", "paragraphs": [
        {"line": 1, "kind": "narration", "clean": "德亚推开门。",
         "action_text": "德亚推开门", "text": "德亚推开门。"},
        {"line": 2, "kind": "dialogue", "clean": "“走吧。”",
         "action_text": "", "speech_text": "走吧。", "text": "“走吧。”"}]}]}
    RI.build(r2, _d2, apply_changes=True)
    check("写回模式仍能补 pred",
          r2["chapters"]["第1章 测试"]["blocks"]["2"].get("pred") not in ("", "未定"),
          r2["chapters"]["第1章 测试"]["blocks"]["2"])
    print(f"小计：{ok}/{n} 通过\n")
    return ok, n


def run_scene_assign():
    import scene_assign as SA
    ok, n = SA.selftest()
    print(f"小计：{ok}/{n} 通过\n")
    return ok, n


def run_rule_fallback_gate():
    """两个模型都不可用时：必须先询问用户，拒绝即停，不静默跑纯规则。"""
    import migao_engine as ME
    ok, n = 0, 0

    def check(name, cond, got=""):
        nonlocal ok, n
        n += 1
        ok += 1 if cond else 0
        print(("  ✓ " if cond else "  ✗ ") + name
              + ("" if cond else "  ← %s" % (got,)))

    class _St(object):
        def __init__(self):
            self.lines = []

        def push(self, s):
            self.lines.append(s)

    ME._RULE_FALLBACK_OK[0] = False
    hit = [0]

    def _no(_m):
        hit[0] += 1
        return False
    stopped = False
    try:
        ME._confirm_rule_fallback("云端+4B 都失败", _St(), ask=_no)
    except ME.EngineError:
        stopped = True
    check("两模型都故障：用户拒绝 → 停止不跑规则", stopped and hit[0] == 1,
          (stopped, hit[0]))

    ME._RULE_FALLBACK_OK[0] = False
    st = _St()
    r = ME._confirm_rule_fallback("云端+4B 都失败", st, ask=lambda _m: True)
    check("两模型都故障：用户同意 → 跑规则且状态栏写明",
          r is True and any("纯规则" in x for x in st.lines), st.lines)

    ME._RULE_FALLBACK_OK[0] = False
    old = os.environ.get("MIGAO_RULE_FALLBACK")
    try:
        os.environ["MIGAO_RULE_FALLBACK"] = "no"
        stopped = False
        try:
            ME._confirm_rule_fallback("x", None,
                                      ask=lambda _m: (_ for _ in ()).throw(
                                          AssertionError("不该弹窗")))
        except ME.EngineError:
            stopped = True
        check("环境变量 no 直接拒绝（测试/批处理可复现）", stopped)
        os.environ["MIGAO_RULE_FALLBACK"] = "yes"
        r = ME._confirm_rule_fallback("x", None,
                                      ask=lambda _m: (_ for _ in ()).throw(
                                          AssertionError("不该弹窗")))
        check("环境变量 yes 直接同意", r is True)
    finally:
        if old is None:
            os.environ.pop("MIGAO_RULE_FALLBACK", None)
        else:
            os.environ["MIGAO_RULE_FALLBACK"] = old
        ME._RULE_FALLBACK_OK[0] = False
    print(f"小计：{ok}/{n} 通过\n")
    return ok, n


def main():
    a, b = run_cases()
    c, d = run_book_config()
    e, f = run_sfx_profile()
    g, h = run_mood_note()
    i, k = run_opening_mood()
    m, n = run_music_layers()
    o, p = run_bgm_env_boundary()
    q, r = run_human_review_learn()
    s1, s2 = run_role_colors()
    t1, t2 = run_delivery_rules()
    u1, u2 = run_identity_gates()
    v1, v2 = run_scene_assign()
    w1, w2 = run_rule_fallback_gate()
    run_book_snapshots()
    passed, total = (a + c + e + g + i + m + o + q + s1 + t1 + u1 + v1 + w1,
                     b + d + f + h + k + n + p + r + s2 + t2 + u2 + v2 + w2)
    print(f"\n总计：{passed}/{total} 通过"
          f"（真实书快照不计入通过率，仅作回归对照）")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
