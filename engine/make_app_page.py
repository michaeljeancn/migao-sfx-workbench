# -*- coding: utf-8 -*-
"""把评审页包一层桌面应用骨架，生成 评审_应用版.html（不改原文件、不改 JS 逻辑）。

产物带版本指纹 `<meta name="app-build" content="hash · 时间">`：
- hash = 去掉指纹行后的全文 sha256 前 12 位，任何改动都会变；
- 状态栏右下角显示同一串，截图即可确认版本；
- `check_stamp(path)` 可校验任意副本是否被改过 / 是不是旧版。
"""
import io, os, re, sys, time, hashlib, json, base64
import tone_layer
import tone_schema
import precision
import migao_project
import text_metrics
import quota_config
from app_version import STAMP_RE as _STAMP_RE, APP_VERSION

TEXT_RULE_JSON = json.dumps(text_metrics.METRIC_VERSION)
QUOTA_PUBLIC_JSON = json.dumps({
    "base_url": quota_config.QUOTA_SERVICE.get("base_url", ""),
    "sharecode": quota_config.QUOTA_SERVICE.get("sharecode", ""),
}, ensure_ascii=False)

# 页面骨架真源：入库的空壳模板。带数据的单页（评审_主书_第一章.html）由
# review_harness 在本机生成、不入库，只用于直接打开评审。两者 DOM 结构完全
# 相同，区别只有末尾 window.__loadReview(...) 里有没有某一本书的数据。
SRC_TEMPLATE = "评审_模板.html"
SRC_DATA = "评审_主书_第一章.html"
DST = "评审_应用版.html"


def _pick_src(argv):
    """--src 显式指定；否则模板优先，模板不在才退回本机数据页。"""
    for i, a in enumerate(argv):
        if a == "--src" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--src="):
            return a.split("=", 1)[1]
    if os.path.exists(SRC_TEMPLATE):
        return SRC_TEMPLATE
    if os.path.exists(SRC_DATA):
        print("  · 未找到 %s，退回本机数据页 %s" % (SRC_TEMPLATE, SRC_DATA))
        return SRC_DATA
    raise SystemExit("缺少页面骨架：%s 与 %s 都不在 %s"
                     % (SRC_TEMPLATE, SRC_DATA, os.getcwd()))


SRC = _pick_src(sys.argv[1:])
BRANDING = "branding"


def _opts(d):
    """把基调层选项表转成 [{k,label}]，选项永远跟 tone_layer 同步、不写死。"""
    return [{"k": k, "label": (v.get("label") if isinstance(v, dict) else str(v))}
            for k, v in d.items()]


def _class_hints():
    """作品风格 → 界面提示语（音乐占比 / 音效倾向）。

    用 GENRE_CLASSES 的结构化字段生成给用户看的一句话，不再拼接给模型看的
    长句——那些句子带重复说明（keep_modern 与 note 说的是同一件事），
    直接摊在界面上读着累。占比与重心仍然只来自 tone_schema，界面不另抄数字。
    """
    out = {}
    for ck, cv in tone_schema.GENRE_CLASSES.items():
        m = cv.get("music") or {}
        s = cv.get("sfx") or {}
        share = m.get("share")
        names = [(tone_schema.style_info(k) or {}).get("label") or k
                 for k in (m.get("primary") or [])]
        if share and names:
            music = "音乐重心在%s，约占 %d%%；其余 %d%% 只作偶尔换口味。" % (
                "、".join(names), int(round(share * 100)),
                int(round((1 - share) * 100)))
        elif m.get("follow"):
            music = "音乐跟随「%s」：按那里定，不按原作类型。" % m["follow"]
        elif m.get("per_world"):
            music = "每个世界各一套风格，随世界整套切换。"
        else:
            music = "音乐没有固定偏向，由你选的风格决定。"
        km = s.get("keep_modern")
        sfx = "音效重心：%s" % "、".join(s.get("focus") or [])
        if isinstance(km, (int, float)) and km < 1:
            sfx += "；现代类音效（车/机/手机/电器）仍保留 %d%%（异术可能造出类似的声）" % (
                int(round(km * 100)))
        out[ck] = {
            "label": cv.get("label", ck),
            "hint": cv.get("hint", ""),
            "music": music,
            "sfx": sfx,
        }
    return out


TONE_OPTS_JSON = json.dumps({
    "channels": _opts(tone_layer.CHANNELS),
    "categories": _opts(tone_layer.CATEGORIES),
    # 基调/风格/整体基调/作品风格四层枚举一律取 tone_schema（单一真源），
    # 不在界面里另抄一份：抄一份必然和判断层漂移（用户 2026-11-15 定的新清单）。
    "moods": _opts(tone_schema.CHAPTER_MOODS),      # 章节基调 11 项（评审页逐章改）
    "styles": _opts(tone_schema.MUSIC_STYLES),      # 音乐风格 14 项
    "tones": _opts(tone_schema.BOOK_TONES),         # 整体基调 10 项（全书气质）
    "classes": _opts(tone_schema.GENRE_CLASSES),    # 作品风格 6 项（由类型映射）
    "class_of": dict(tone_schema.CATEGORY_CLASS),   # 类型 → 作品风格
    "class_hint": _class_hints(),                   # 作品风格 → 音乐占比 / 音效倾向
    "tone_styles": {k: (v.get("styles") or [])
                    for k, v in tone_schema.BOOK_TONES.items()},
    # 老项目「风格基调.json」里存的是旧 key / 旧中文标签：读回来时先按 tone_schema
    # 的别名表归一，否则下拉选不中，用户当年选的风格会看着像没选。
    "style_alias": dict(list(tone_schema.STYLE_ALIAS.items())
                        + list(tone_schema.STYLE_LABEL_ALIAS.items())
                        # 老文件里的 electronic 已由 tone_layer 自己接住（→氛围环境），
                        # 界面回填也用同一张表，免得用户当年选的风格看着像没选
                        + list(getattr(tone_layer, "_LEGACY_STYLE", {}).items())),
    "sfx": _opts(tone_layer.SFX_OVERRIDES),
    # 制作精度四档：唯一真源在 precision.GRADES，界面不另抄一份
    "grades": precision.grade_options(),
    "grade_note": precision.GRADE_NOTE,
}, ensure_ascii=False)

# 流程步骤的本机命令只从 migao_project.py 取，页面不另写一份，避免两边分叉。
ENGINE_STEPS_JSON = json.dumps(migao_project.ENGINE_STEPS, ensure_ascii=False)

html = io.open(SRC, encoding="utf-8").read()

CSS = """
/* ===== 视觉系统：Intercom 语言 × 中文阅读适配 =====
   取自 _tooling/DESIGN.md：暖白画布 #faf9f6、燕麦描边 #dedbd6、近黑 #111111、
   Fin Orange #ff5600 单一强调色、4px 按钮 / 8px 卡片、零投影、8 的倍数留白。
   中文适配（原文是西文营销站，直接照搬会难读）：
   · 标题字距：-2.4px@80px 的负字距对汉字是「挤字」，改为 -0.01em ~ -0.02em；
   · 行高：西文 1.5 → 中文正文 1.8、原文 1.95；
   · 字号：Display 80px 降为 28px（桌面应用不需要海报级标题），正文 16px→13.5/14px 换取信息密度；
   · 字重：Intercom 标题用 400，汉字 400 会「发虚」，标题统一 600，标签 500；
   · 强调色只用于焦点环、选中态、刻度轨与警示边，占比 ≤5%。 */
:root{
  color-scheme:light;
  /* 文字四档：ink 标题 / ink-80 正文 / ink-60 次要 / ink-50 辅助 / ink-30 元信息。
     2026-11-13 整体加深一档：原来 13.5px + #7b7b78 的正文在 2K 屏上「发灰发淡」。 */
  --ink:#0e0e0d; --ink-80:#2a2a26; --ink-60:#3f3f39; --ink-50:#55554f; --ink-30:#6f6f68;
  --cream:#faf9f6; --paper:#ffffff; --card:#ffffff; --oat:#dcd8d0; --sand:#c9c4ba;
  --hover:#f6f3ee; --hair:#efece5; --hair-2:#e7e2d9;
  --bar:#111111; --bar-dim:#b3afa8; --bar-ink:#d8d3ca; --on-ink:#ffffff;
  --scrim:rgba(17,17,17,.42);
  --fin:#ff5600; --fin-soft:#fff3ec;
  --blue:#2b7fc4; --green:#0f7a35; --red:#b81c1c; --pink:#c81f5c;
  --p-prov-model-bg:#e8f2fb; --p-prov-model-fg:#12507d;
  --p-prov-music-bg:#fbe9e9; --p-prov-music-fg:#94181a;
  --p-prov-rule-bg:#e7f7ec;  --p-prov-rule-fg:#12612d;
  --p-prov-tone-bg:#fde9f0;  --p-prov-tone-fg:#a4154a;
  --p-prov-none-bg:#f1eeea;  --p-prov-none-fg:#494943;
  /* 建议块的四种颜色：音乐 / 音效 / 场景组合 / 转场。浅色下用低饱和底 + 深字，深色反一反 */
  --mus-bg:#fdeef4; --mus-line:#f3d3e1; --mus-bar:#c81f5c; --mus-fg:#a4154a;
  --sfx-bg:#eef6ef; --sfx-line:#d5e8d9; --sfx-bar:#0f7a35; --sfx-fg:#12612d;
  --scn-bg:#f3f5ea; --scn-line:#e0e6cb; --scn-bar:#5f7a1d; --scn-fg:#4a6016;
  --trn-bg:#edf2f9; --trn-line:#d6e2f2; --trn-bar:#2b7fc4; --trn-fg:#1c5a8c;
  --ok:#146c33; --warn:#8a5a12; --bad:#a01a1a;
  --warn-bg:#fff3ec; --warn-line:#f6d5c1; --warn-ink:#8a3a12; --warn-ink-2:#6d2c0b;
  --shadow-tip:0 12px 32px rgba(17,17,17,.10);
  --shadow-modal:0 24px 64px rgba(17,17,17,.16);
  --r-btn:4px; --r-nav:6px; --r-card:8px;
  --sans:"Source Han Sans SC","Noto Sans SC","Source Han Sans CN","思源黑体",
         "Microsoft YaHei","PingFang SC",system-ui,sans-serif;
  --mono:ui-monospace,"Cascadia Mono",Consolas,monospace;
}
/* 深色模式：同一套语义变量换值，组件样式一行都不用改 */
html[data-theme="dark"]{
  color-scheme:dark;
  --ink:#f6f4ef; --ink-80:#e8e4dc; --ink-60:#c8c4bc; --ink-50:#aaa69e; --ink-30:#8f8b83;
  --cream:#131312; --paper:#1b1b19; --card:#212120; --oat:#2f2f2c; --sand:#403f3b;
  --hover:#252522; --hair:#282825; --hair-2:#33332e;
  --bar:#0a0a09; --bar-dim:#a8a49d; --bar-ink:#d3cfc7; --on-ink:#131312;
  --scrim:rgba(0,0,0,.62);
  --fin:#ff6a1a; --fin-soft:#2b1a0f;
  --blue:#6fb3ea; --green:#4ec97a; --red:#ff7b7b; --pink:#ff79a9;
  --p-prov-model-bg:#12283a; --p-prov-model-fg:#a5d0f2;
  --p-prov-music-bg:#331717; --p-prov-music-fg:#f2a2a2;
  --p-prov-rule-bg:#132b1b;  --p-prov-rule-fg:#8fdcab;
  --p-prov-tone-bg:#331724;  --p-prov-tone-fg:#f5a5c4;
  --p-prov-none-bg:#272725;  --p-prov-none-fg:#cfcbc3;
  --mus-bg:#2a151d; --mus-line:#43222f; --mus-bar:#ff79a9; --mus-fg:#ffb3cd;
  --sfx-bg:#152417; --sfx-line:#21382a; --sfx-bar:#4ec97a; --sfx-fg:#9fe0b4;
  --scn-bg:#1e2314; --scn-line:#2f3822; --scn-bar:#a8c46a; --scn-fg:#d3e2a8;
  --trn-bg:#141f2b; --trn-line:#22303f; --trn-bar:#6fb3ea; --trn-fg:#b6d8f6;
  --ok:#7ee08a; --warn:#f0b95c; --bad:#ff8a8a;
  --warn-bg:#2b1a0f; --warn-line:#4a2c17; --warn-ink:#f0b071; --warn-ink-2:#ffc898;
  --shadow-tip:0 12px 32px rgba(0,0,0,.55);
  --shadow-modal:0 24px 64px rgba(0,0,0,.6);
}
/* ===== 启动屏 splash：首帧即渲染，盖住页面加载/初始化空白 =====
   纯 CSS + 内联结构，不依赖 JS 加载；配色全走主题变量，跟随深浅主题。
   WebView2 冷启动最初几百毫秒仍可能露白，用 body 暖白背景弱化（不再纯白刺眼）。 */
#splash{position:fixed;inset:0;z-index:9999;display:flex;flex-direction:column;
  align-items:center;justify-content:center;gap:0;background:var(--cream);
  transition:opacity .28s ease;opacity:1}
#splash.out{opacity:0;pointer-events:none}
#splash .sp-mark{width:72px;height:72px;display:flex;align-items:center;justify-content:center;
  margin-bottom:22px}
#splash .sp-mark img{max-width:72px;max-height:72px;object-fit:contain}
#splash .sp-name{font-size:21px;font-weight:600;letter-spacing:-.01em;color:var(--ink)}
#splash .sp-studio{font-size:13px;color:var(--ink-50);margin-top:5px;letter-spacing:.06em}
#splash .sp-bar{width:180px;height:3px;border-radius:2px;background:var(--hair-2);
  margin-top:30px;overflow:hidden}
#splash .sp-bar i{display:block;height:100%;width:18%;background:var(--fin);
  border-radius:2px;transition:width .35s ease;animation:sp-creep 1.4s ease-out forwards}
@keyframes sp-creep{from{width:8%}to{width:34%}}
#splash .sp-tip{font-size:13px;color:var(--ink-50);margin-top:14px;min-height:20px}
html,body{height:100%;overflow:hidden}
body{margin:0;background:var(--cream);color:var(--ink-80);font-size:15px;line-height:1.8;
  font-family:var(--sans)}
:focus-visible{outline:2px solid rgba(255,86,0,.5);outline-offset:2px}
::selection{background:var(--fin-soft);color:var(--ink)}
/* 原生滚动条也收成暖灰，不用系统亮蓝 */
*{scrollbar-color:var(--sand) transparent;scrollbar-width:thin}
button{font-family:inherit;cursor:pointer}

/* ===== 骨架：顶栏（近黑）+ 侧栏（纸白）+ 内容（暖白）+ 状态栏 ===== */
.app{display:flex;flex-direction:column;height:100vh;background:var(--cream)}
.topbar{flex:0 0 56px;height:56px;display:flex;align-items:center;gap:18px;padding:0 22px;
  background:var(--bar);color:#fff}
.brand{display:flex;align-items:center;gap:9px;line-height:1.15;white-space:nowrap}
.brand .bi{height:28px;width:auto;max-width:66px;display:block;flex:0 0 auto}
.brand b{font-size:15px;font-weight:600;letter-spacing:-.01em;display:block}
.brand small{display:block;font-family:var(--mono);font-size:12.5px;letter-spacing:.05em;
  color:var(--bar-dim);margin-top:2px}
.sep{width:1px;height:20px;background:rgba(255,255,255,.14);flex:0 0 1px}
.doc-meta{flex:1;min-width:0;display:flex;align-items:baseline;gap:10px;white-space:nowrap}
.docname{flex:0 1 auto;min-width:0;font-size:14px;color:var(--bar-ink);white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis}
.doc-count{flex:0 0 auto;font-size:12px;color:var(--bar-dim);letter-spacing:.02em}
.about-rows a{color:var(--fin);text-decoration:none}
.about-rows a:hover{text-decoration:underline}
.proj-chip{flex:0 0 auto;font-size:13px;color:#dad5cc;border:1px solid rgba(255,255,255,.26);
  border-radius:var(--r-btn);padding:4px 10px;max-width:260px;white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis}
.proj-chip.on{color:#fff;border-color:rgba(255,255,255,.32)}
.proj-chip.on::before{content:"";display:inline-block;width:6px;height:6px;border-radius:50%;
  background:var(--fin);margin-right:7px;vertical-align:1px}
.tb-actions{display:flex;gap:8px;flex:0 0 auto}
/* 设置：低频入口，做成图标放在主按钮右侧，不跟「确认/保留」抢注意力 */
.tb-gear{display:inline-flex;align-items:center;justify-content:center;width:34px;height:34px;
  border:1px solid var(--oat);background:var(--paper);color:var(--ink-60);border-radius:4px;cursor:pointer}
.tb-gear:hover{border-color:var(--ink);color:var(--ink)}
.tb-gear:focus-visible{outline:2px solid var(--fin);outline-offset:1px}
.tb-gear svg{width:18px;height:18px;flex:0 0 auto;display:block}
.proj-grid input[type=password]{letter-spacing:.08em}
.set-note{font-size:13px;line-height:1.65;color:var(--ink-60);margin-top:10px}
.upd-notes{font-size:13px;line-height:1.7;color:var(--ink-60);white-space:pre-wrap;
  max-height:220px;overflow:auto;margin:12px 0;padding:10px 12px;
  background:var(--paper-2);border:1px solid var(--hair-2);border-radius:6px}
/* 设置里的「本地模型」下载卡片：默认国内代理、可切官方源 */
.mdl-box{border:1px solid var(--oat);border-radius:8px;padding:12px 14px;margin-top:12px}
.mdl-title{font-size:13px;font-weight:600;color:var(--ink);margin-bottom:8px}
.mdl-status{font-size:13px;line-height:1.6;color:var(--ink-60);margin-bottom:8px}
.mdl-status.ready{color:var(--ok)}
.mdl-src{display:flex;gap:18px;align-items:center;margin:8px 0;flex-wrap:wrap}
.mdl-src label{font-size:13.5px;color:var(--ink);display:inline-flex;align-items:center;gap:5px;cursor:pointer}
.mdl-src input{margin:0;accent-color:var(--fin)}
.mdl-bar{height:6px;border-radius:4px;background:var(--oat);overflow:hidden;margin:9px 0 3px}
.mdl-bar>i{display:block;height:100%;width:0;background:var(--fin);transition:width .2s ease}
.mdl-log{font-size:12.5px;line-height:1.5;color:var(--ink-60);white-space:pre-wrap;word-break:break-all;
  font-family:ui-monospace,Consolas,monospace;max-height:76px;overflow:auto;margin-top:5px}

/* ===== 按钮：4px 直角、无投影，主按钮hover反白（Intercom 的招牌交互） ===== */
.btn{border:1px solid transparent;border-radius:var(--r-btn);padding:8px 15px;font-size:14px;
  font-weight:500;white-space:nowrap;transition:background .15s ease,color .15s ease,
  border-color .15s ease,transform .12s ease}
.btn:active{transform:scale(.97)}
.btn-primary{background:var(--ink);color:var(--on-ink)}
.btn-primary:hover{background:var(--paper);color:var(--ink);border-color:var(--ink)}
.btn-cta{background:var(--paper);color:var(--ink);border-color:var(--paper)}
.btn-cta:hover{background:var(--cream)}
.btn-ghost{background:transparent;color:#fff;border-color:rgba(255,255,255,.26)}
.btn-ghost:hover{background:rgba(255,255,255,.1);border-color:rgba(255,255,255,.48)}
.btn-outline{background:var(--paper);color:var(--ink);border-color:var(--oat)}
.btn-outline:hover{border-color:var(--ink)}

/* ===== 侧栏 ===== */
.appbody{flex:1;display:flex;min-height:0}
.sidebar{width:226px;flex:0 0 226px;background:var(--paper);border-right:1px solid var(--oat);
  padding:20px 12px 14px;display:flex;flex-direction:column;gap:2px;overflow:auto}
.nav-label{font-family:var(--mono);font-size:12.5px;letter-spacing:.08em;color:var(--ink-50);
  padding:0 10px 10px}
.nav{display:flex;align-items:center;gap:9px;padding:10px 12px;border:0;border-radius:var(--r-nav);
  background:transparent;color:var(--ink-80);font-size:15px;text-align:left;width:100%;
  transition:background .15s ease,color .15s ease}
.nav:hover{background:var(--hover)}
.nav.active{background:var(--ink);color:var(--on-ink)}
.nav .n{margin-left:auto;font-family:var(--mono);font-size:12.5px;color:var(--ink-50)}
/* 「已完成」是字不是数字，别用等宽字体那套 */
.nav .n.done{font-family:inherit;font-size:11px;letter-spacing:.02em;color:var(--ok)}
.nav.active .n.done{color:rgba(255,255,255,.75)}
.nav i{font-style:normal;font-family:var(--mono);font-size:12px;color:var(--ink-50);
  width:14px;flex:0 0 14px;text-align:center}
.nav.active i{color:rgba(255,255,255,.55)}
.nav.active .n{color:rgba(255,255,255,.55)}
.nav.gen-locked{opacity:.38;pointer-events:none}
.side-note{margin-top:auto;padding:14px 10px 0;border-top:1px solid var(--oat);
  font-size:13px;line-height:1.8;color:var(--ink-60)}
/* 底部一行：左＝米糕声音坊标记（点开关于），右＝深浅色开关 */
.side-foot{margin-top:12px;display:flex;align-items:center;justify-content:space-between;gap:8px}
.studio-btn{border:0;background:transparent;padding:3px;border-radius:var(--r-nav);
  display:flex;align-items:center;justify-content:center;transition:background .15s ease}
.studio-btn img{height:30px;width:auto;display:block}
.studio-btn:hover{background:var(--hover)}
.studio-btn:active{transform:scale(.96)}
.lg-d{display:none!important}
html[data-theme="dark"] .lg-l{display:none!important}
html[data-theme="dark"] img.lg-d{display:block!important}
.theme-btn{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--oat);
  background:var(--paper);color:var(--ink-60);border-radius:var(--r-btn);padding:6px 10px;
  font-size:13px;white-space:nowrap;transition:border-color .15s,color .15s}
.theme-btn:hover{border-color:var(--ink);color:var(--ink)}
.theme-btn .ti{display:inline-flex;width:14px;height:14px;align-items:center;justify-content:center}
.theme-btn .ti svg{display:block}
/* 深色下「选中」不反白：--ink 在深色里是近白，整块白底会把眼睛钉住。
   改成一层淡淡的提亮，跟主按钮（--ink 实心 + 深字）分工不同。 */
/* 顶栏是全站唯一恒定的深底（--bar），所以主按钮要恒亮：浅色主题用纸白，深色主题用米白，
   否则深色模式下 --paper 变深，按钮会糊进黑条里。 */
html[data-theme="dark"] .btn-cta{background:#f2efe9;border-color:#f2efe9;color:#111}
html[data-theme="dark"] .btn-cta:hover{background:#ffffff}
html[data-theme="dark"] .nav.active{background:rgba(255,255,255,.12);color:var(--ink)}
html[data-theme="dark"] .nav.active .n{color:rgba(255,255,255,.5)}
html[data-theme="dark"] .file-badge.gen{background:rgba(255,255,255,.14);
  border-color:rgba(255,255,255,.18);color:var(--ink)}

/* ===== 内容区 ===== */
.content{flex:1;overflow:auto;background:var(--cream);padding:0 0 40px;position:relative}
.pane{display:none}
.pane.active{display:block}
/* 三个表单/文档类面板统一左右留白，子块共用 712px 内容宽（760 − 48） */
#pane-files,#pane-tone,#pane-manual,#pane-cast,#pane-castline{padding:0 24px}
/* 角色标注：统计 / 工具条 / 回合卡 */
/* 角色确认：一个人一行，只回答「谁是谁」 */
.cast-roles{margin:16px 0 4px;border-top:1px solid var(--oat)}
.cast-role-row{display:flex;align-items:baseline;gap:12px;padding:8px 2px;
  border-bottom:1px solid var(--oat);font-size:14px}
.cast-role-row b{font-weight:600;color:var(--ink)}
.cast-role-row .lv{font-size:12.5px;color:var(--fin);flex:0 0 auto}
.cast-role-row .ds{font-size:12.5px;color:var(--ink-50);flex:1;min-width:0;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cast-role-row .cn{font-family:var(--mono);font-size:12.5px;color:var(--ink-50);flex:0 0 auto}
.cast-stats{display:flex;gap:18px;flex-wrap:wrap;padding:14px 0;color:var(--ink);
  border-bottom:1px solid var(--oat);font-size:15px}
.cast-stats b{color:var(--fin);font-size:17px}
/* 工具条吸顶：改到页面任何位置都能保存，不用滚回顶部找按钮（用户 11-28） */
.cast-tools{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0;padding:10px 0;
  position:sticky;top:0;z-index:22;background:var(--cream);border-bottom:1px solid var(--oat)}
/* 底部操作条：普通页脚，排在内容后面。以前用 sticky 常驻，会盖住表格最后几行 */
.pane-foot{display:flex;align-items:center;gap:12px;justify-content:space-between;
  position:static;background:var(--cream);
  border-top:1px solid var(--oat);padding:10px 0;margin-top:20px}
.pane-foot .foot-note{font-size:13px;color:var(--ink-50);line-height:1.5}
.pane-foot .foot-acts{display:flex;align-items:center;gap:12px;flex:0 0 auto}
.foot-link{background:none;border:0;padding:0;color:var(--fin);font:inherit;font-size:13px;
  text-decoration:underline;text-underline-offset:3px;cursor:pointer}
.foot-link:hover{color:var(--ink)}
#reviewTop{position:static;margin:0;padding:10px 16px;flex:0 0 auto;
  background:var(--paper);border-bottom:1px solid var(--oat)}
#pane-review .pane-foot{position:static;margin:0;padding:10px 16px;flex:0 0 auto;
  background:var(--paper)}
.cast-tools label{font-size:14px;color:var(--ink)}
.cast-tools .ct-hint{margin-left:auto;font-size:12.5px;color:var(--ink-50)}
  /* 需要判断的角色：角色名前一个红点，点开就是原文段落 */
  .ev-tog{display:inline-block;width:14px;height:14px;line-height:13px;text-align:center;
    font-size:11px;color:var(--ink-50);cursor:pointer;border-radius:3px;margin-right:4px;
    user-select:none;vertical-align:1px}
  .ev-tog:hover{background:rgba(0,0,0,.06);color:var(--ink)}
  .ev-tog.on{background:var(--ink);color:#fff}
  .ev-dot{display:inline-block;width:6px;height:6px;border-radius:50%;background:#e03131;
    margin-left:4px;flex:0 0 auto}
  .ev-row>td{padding:0!important;background:#fffdfc}
  .ev-box{margin:2px 6px 8px;padding:9px 12px 10px;border:1px solid #f0b4ac;
    border-left:3px solid #e03131;border-radius:4px;background:#fff7f6}
  .ev-head{font-size:13px;color:#b32a1f;margin-bottom:6px}
  .ev-head b{font-weight:600}
  .ev-act{display:inline-flex;gap:6px;margin-left:8px;vertical-align:1px}
  .ev-act button{font:inherit;font-size:12px;padding:1px 9px;border-radius:11px;
    border:1px solid #f0b4ac;background:#fff;color:#b32a1f;cursor:pointer}
  .ev-act button:hover{background:#e03131;color:#fff;border-color:#e03131}
  .ev-p{margin:5px 0;padding-left:9px;border-left:2px solid #f3d3ce}
  .ev-where{font-size:12px;color:var(--ink-50)}
  .ev-line{font-size:13.5px;line-height:1.55;color:var(--ink);white-space:pre-wrap;
    word-break:break-word}
  .ev-foot{margin-top:6px;font-size:12px;color:var(--ink-50)}
  .cell-bio{color:var(--ink)}
  .cell-bio.miss{color:var(--ink-30)}
/* 只在叙述里出现、全书 0 句台词的名字：不是角色，只报个数（点开能看到是哪些） */
.role-silent{margin-left:14px;color:var(--ink-50);cursor:help;border-bottom:1px dotted var(--ink-30)}
/* 性别没判出来：显示「未定」，值仍是空，双击可填 */
.cell-unset{color:var(--ink-30)}
/* 性别是稳定分桶猜的（原文没有任何线索）：跟一个「猜」字，别让演员照着定行当 */
.g-guess{margin-left:4px;font-size:11px;padding:0 4px;border-radius:3px;
  color:var(--warn,#b26a00);background:rgba(178,106,0,.12);cursor:help}
.cast-tools .btn{flex:0 0 auto}
/* 状态文字只占工具条右侧的余量：写长了会把「补齐档案 / 同步到文稿」挤出屏幕 */
#roleStat{flex:1 1 auto;min-width:0;text-align:right;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap}
/* 角色名一行：[▸] 名字 [红点]。名字的 .cell 是块级（整格可点、可编辑），
   红点直接跟在后面会被挤到第二行，所以统一放进一个 flex 里 */
.role-name{display:flex;align-items:center}
.role-name>.cell{flex:1 1 auto;min-width:0}
.role-todo{color:var(--ink-60)}
.role-quiet{margin-left:14px;color:var(--ink-50)}
.role-sug{color:var(--ink-60)}
.role-sug a{color:var(--fin);cursor:pointer;margin-left:6px;text-decoration:underline}
.role-need{color:var(--ink-60)}
.cast-hint{font-size:13px;color:var(--ink-50);margin-bottom:14px}
.cast-tx{cursor:text;border-radius:3px}
.cast-tx:hover{background:var(--fin-soft)}
/* 角色选择弹层：自绘。原生 datalist 只列「跟框里已有的字匹配」的项，预置的龙套/音效会被滤掉 */
.role-pop{position:fixed;z-index:60;max-height:280px;overflow:auto;background:var(--paper);
  border:1px solid var(--oat);border-radius:8px;box-shadow:0 10px 28px rgba(0,0,0,.14);padding:4px}
.role-pop button{display:flex;justify-content:space-between;gap:10px;width:100%;text-align:left;
  background:none;border:0;padding:7px 9px;border-radius:6px;font-size:13px;color:var(--ink);
  cursor:pointer;font-family:inherit}
.role-pop button:hover{background:var(--fin-soft)}
.role-pop button em{color:var(--fin);font-style:normal;font-size:12px}
.rp-empty{padding:8px 9px;color:var(--ink-50);font-size:12px}
.alias-done{margin-top:10px}
.alias-done summary{font-size:13px;color:var(--ink-50);cursor:pointer;padding:4px 0}
.cast-block{margin:16px 0 0;border-top:1px solid var(--oat);padding-top:10px}
.cast-block>summary{font-size:14px;font-weight:600;color:var(--ink);cursor:pointer;padding:4px 0}
/* 标一段（半句/笑声）的弹窗：双击才出来，不再常驻占顶部 */
.cast-sel-pop{position:fixed;inset:0;z-index:70;background:rgba(24,22,18,.3);
  display:flex;align-items:flex-start;justify-content:center;padding-top:12vh}
.cast-sel-pop[hidden]{display:none}
.csp-box{background:#fff;border-radius:10px;box-shadow:0 18px 50px rgba(0,0,0,.22);
  width:min(560px,92vw);padding:16px 18px}
.csp-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px}
.csp-tx{font-size:13px;background:var(--fin-soft);border-radius:6px;padding:8px 10px;
  margin-bottom:10px;line-height:1.5;color:var(--ink)}
.csp-row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.csp-row label{font-size:13px;color:var(--ink)}
.csp-hint{font-size:12px;color:var(--ink-50);margin-top:8px}
.cast-alias{max-width:860px;margin:16px 0 6px}
.cast-alias:empty{display:none}
.cast-alias h4{font-size:14px;color:var(--ink);margin:0 0 4px;font-weight:600}
.cast-alias .ca-tip{font-size:13px;color:var(--ink-50);margin:0 0 10px;line-height:1.6}
.alias-row{display:flex;gap:10px;align-items:center;padding:7px 10px;margin-bottom:6px;
  border:1px solid var(--oat);border-radius:8px;background:var(--paper);font-size:14px}
.alias-row .ar-from{color:var(--fin);white-space:nowrap;min-width:130px}
.alias-row .ar-arrow{color:var(--ink-50)}
.alias-row .ar-why{font-size:13px;color:var(--ink-50);white-space:nowrap}
.alias-row select{flex:1;max-width:240px;font-size:14px;padding:3px 6px}
.alias-ev{margin:2px 0 9px;padding:5px 12px;border-left:2px solid var(--fin);
  background:var(--cream);font-size:13px;color:var(--ink-60);line-height:1.65}
.alias-ev summary{cursor:pointer;color:var(--fin);outline:none}
.alias-ev .ev-cand{padding:6px 0;border-top:1px solid var(--oat)}
/* 声音演员：一人可配多角，龙套按性别整批挂 */
.cast-actors{max-width:860px;margin:14px 0 6px}
.cast-actors .ca-tip{font-size:13px;color:var(--ink-50);margin:0 0 10px;line-height:1.6}
.actor-bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:10px 0}
.actor-stat{font-size:13px;color:var(--ink-50)}
/* 角色表：一行一个角色，能选、能复制、能拖填，和 Excel 一个手感 */
.role-grid-wrap{margin:14px 0 4px;border:1px solid var(--oat);border-radius:10px;
  overflow:auto;max-height:min(64vh,760px);background:var(--paper);position:relative}
.role-grid{border-collapse:separate;border-spacing:0;width:100%;table-layout:fixed;
  font-size:13.5px}
.role-grid th{position:sticky;top:0;z-index:3;background:#EFEAE0;color:#1A1A1A;
  font-weight:600;font-size:12.5px;text-align:left;padding:0;border-bottom:1px solid #DDD8CE;
  border-right:1px solid rgba(0,0,0,.05);white-space:nowrap;cursor:pointer;user-select:none}
.role-grid th .th-in{display:flex;align-items:center;gap:6px;padding:8px 9px}
.role-grid th .th-f{margin-left:6px;color:#948B7D;font-size:9px;letter-spacing:.04em}
.role-grid th.on{background:#E1D9CA}
.role-grid th.on .th-f{color:#ff5600}
.role-grid td{padding:0;border-bottom:1px solid rgba(0,0,0,.055);
  border-right:1px solid rgba(0,0,0,.04);vertical-align:middle}
.role-grid td .cell{display:block;padding:6px 9px;min-height:20px;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap;color:#262626}
/* 性别列直接下拉：选项 男/女/未定；不要求用户输入 */
.role-grid td .gsel{display:block;width:100%;box-sizing:border-box;border:0;
  background:transparent;font:inherit;font-size:13.5px;color:#262626;
  padding:6px 18px 6px 9px;cursor:pointer;appearance:none;-webkit-appearance:none;
  background-image:linear-gradient(45deg,transparent 50%,#8a8378 50%),
    linear-gradient(135deg,#8a8378 50%,transparent 50%);
  background-position:calc(100% - 12px) 50%,calc(100% - 8px) 50%;
  background-size:4px 4px,4px 4px;background-repeat:no-repeat}
.role-grid td .gsel:focus{outline:2px solid #ff5600;outline-offset:-2px}
.role-grid td.num .cell{text-align:right;font-family:var(--mono);font-size:12.5px;color:#4A453D}
.role-grid td.sel{background-color:rgba(255,86,0,.09)}
.role-grid td.edit{padding:0}
.role-grid td.edit input{width:100%;box-sizing:border-box;border:0;outline:2px solid #ff5600;
  background:#fff;font:inherit;font-size:13px;color:#1a1a1a;padding:5px 8px}
.role-grid td.dirty .cell{text-decoration:underline;text-decoration-style:dotted;
  text-decoration-color:#ff5600;text-underline-offset:3px}
.role-fill{position:fixed;width:9px;height:9px;background:#ff5600;border:1.5px solid #fff;
  border-radius:2px;cursor:crosshair;z-index:6;box-shadow:0 0 0 1px rgba(0,0,0,.15)}
.role-empty{padding:28px;text-align:center;color:var(--ink-50);font-size:14px}
.ev-merge{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:10px 0 4px;
  padding:9px 10px;border:1px dashed var(--oat);border-radius:8px;background:var(--paper)}
.ev-merge input{width:220px;box-sizing:border-box;border:1px solid var(--oat);border-radius:6px;
  padding:5px 8px;font:inherit;font-size:13px;background:#fff;color:#1a1a1a}
.ev-merge button{border:1px solid var(--oat);background:var(--paper);border-radius:6px;
  padding:4px 9px;font:inherit;font-size:12.5px;cursor:pointer;color:var(--ink)}
.ev-merge button:hover{border-color:var(--fin);color:var(--fin)}
.ev-merge .ev-merge-tip{font-size:12px;color:var(--ink-50);line-height:1.5;flex:1 1 100%}
.ev-merge .ev-merge-src{display:inline-flex;align-items:center;gap:6px;padding:2px 0;
  font-size:12.5px;color:var(--ink)}
.role-filterpop{position:fixed;z-index:66;background:var(--paper);border:1px solid var(--oat);
  border-radius:9px;box-shadow:0 14px 34px rgba(0,0,0,.18);padding:7px;min-width:168px;
  max-height:300px;overflow:auto}
.role-filterpop[hidden]{display:none}
.role-filterpop .rf-search{width:100%;box-sizing:border-box;margin-bottom:6px;border:1px solid var(--oat);
  border-radius:6px;padding:6px 8px;font:inherit;font-size:13px;background:#fff;color:#1a1a1a}
.role-filterpop .rf-empty{padding:10px 8px;color:var(--ink-50);font-size:12.5px}
.role-filterpop .rf-item{display:flex;gap:8px;align-items:center;padding:5px 8px;border-radius:5px;
  font-size:13px;color:var(--ink);cursor:pointer;white-space:nowrap}
.role-filterpop .rf-item:hover{background:var(--fin-soft)}
.role-filterpop .rf-item.on{background:var(--oat)}
.role-filterpop .rf-all{font-weight:600;border-bottom:1px solid var(--oat);margin-bottom:4px;
  border-radius:0}
.role-filterpop .rf-n{margin-left:auto;font-family:var(--mono);font-size:11.5px;color:var(--ink-50)}
.role-msg{font-size:12.5px;line-height:1.6;padding:6px 0;color:var(--warn)}
.role-msg:empty{display:none}
.role-paste{margin:10px 0 0;border:1px solid var(--oat);border-radius:9px;padding:10px 12px;
  background:var(--paper)}
.role-paste[hidden]{display:none}
.role-paste-bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:8px 0 0}
.role-paste textarea{width:100%;box-sizing:border-box;font-family:var(--mono);font-size:13px;
  border:1px solid var(--oat);border-radius:7px;padding:8px;background:#fff;color:#1a1a1a}
.actor-stat b{color:var(--fin);font-size:15px}
.actor-paste{margin:4px 0 10px}
.actor-paste>summary{font-size:13px;color:var(--fin);cursor:pointer;padding:4px 0}
.actor-paste textarea{width:100%;box-sizing:border-box;font-family:var(--mono);font-size:13px;
  line-height:1.6;border:1px solid var(--oat);border-radius:8px;padding:8px 10px;
  background:var(--paper);color:var(--ink);resize:vertical;margin-top:6px}
.actor-warn{font-size:13px;color:var(--warn);line-height:1.7;margin:4px 0 10px}
.actor-warn:empty{display:none}
.actor-groups{display:flex;flex-direction:column;gap:6px;margin:10px 0 4px}
.actor-rows{max-height:420px;overflow:auto;display:flex;flex-direction:column;gap:6px;
  padding-right:4px;margin-top:6px}
.actor-row{display:flex;align-items:center;gap:10px;padding:6px 10px;border:1px solid var(--oat);
  border-radius:8px;background:var(--paper);font-size:14px}
.actor-row.grp{background:var(--cream)}
.actor-row .an{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink)}
.actor-row .alv{font-size:12.5px;color:var(--fin);flex:0 0 auto}
.actor-row .acount{font-size:12.5px;color:var(--ink-50);flex:0 0 auto}
.actor-row input{width:150px;flex:0 0 auto;font-size:14px;padding:3px 6px}

.alias-ev .ev-cand:first-of-type{border-top:0}
.alias-ev .ev-why{color:var(--ink);margin-bottom:4px}
.alias-ev .ev-side{margin:4px 0 2px;color:var(--ink-50)}
.alias-ev .ev-block{margin:3px 0 7px;padding-left:9px;border-left:2px solid var(--sand)}
.alias-ev .ev-where{font-size:12px;color:var(--ink-50)}
.alias-ev .ev-line{white-space:pre-wrap;word-break:break-word}
.alias-ev .ev-hit{color:var(--ink);font-weight:600}
.alias-ev .ev-say{color:var(--ink-50)}
.gen-h{margin:16px 0 4px;font-size:14px;color:var(--ink)}
.gen-group{margin-top:8px}
.gen-row{display:flex;gap:8px;align-items:center;padding:7px 0;border-top:1px solid var(--oat);flex-wrap:wrap}
.gen-row:first-of-type{border-top:0}
.gen-where{font-size:12px;color:var(--ink-50);min-width:78px}
.gen-ctx{font-size:13px;color:var(--ink);flex:1 1 220px;word-break:break-word}
.gen-row select{font-size:13px;padding:4px 6px;max-width:170px}
.gen-ch{margin:6px 0 10px}
.gen-ch-head{display:flex;gap:10px;align-items:center;padding:5px 0 3px;border-top:1px dashed var(--oat)}
.gen-ch-name{font-size:12px;color:var(--ink-50);flex:1}
.gen-ch-head select{font-size:12px;padding:3px 5px;max-width:180px}
.gen-ch .gen-row{padding-left:10px}
.cast-anns{max-width:860px;margin:14px 0 22px}
.cast-ann{display:flex;gap:10px;align-items:baseline;padding:7px 10px;margin-bottom:6px;
  border:1px solid var(--oat);border-radius:8px;background:var(--paper);font-size:14px}
.cast-ann .ca-k{color:var(--fin);white-space:nowrap}
.cast-ann .ca-t{flex:1;line-height:1.6}
.cast-ann button{margin-left:auto}
.cast-turns{max-width:860px}
.cast-turn{border:1px solid var(--oat);border-radius:8px;background:var(--paper);
  margin:0 0 14px;padding:12px 14px}
.cast-turn.done{border-color:var(--ok);background:var(--paper)}
.cast-turn-head{display:flex;align-items:center;gap:10px;margin-bottom:8px;font-size:13px;color:var(--ink-50)}
.cast-turn-head button{margin-left:auto}
.cast-line{display:flex;gap:10px;align-items:flex-start;padding:5px 0;border-top:1px dashed var(--oat)}
.cast-line:first-of-type{border-top:0}
.cast-line .ln{font-family:var(--mono);font-size:12.5px;color:var(--ink-50);min-width:52px}
.cast-line .tx{flex:1;font-size:15px;line-height:1.6;word-break:break-word}
.cast-line select,.cast-line input{font-size:14px;max-width:200px;padding:2px 5px}
.cast-line .auto{font-size:12px;color:var(--ok);white-space:nowrap}
.cast-empty{padding:30px 0;color:var(--ink-50);font-size:15px}
.content.pr-review{overflow:hidden;padding:0}

/* 本次统计：一行摘要，下滚收起 / 上滚出现 */
.statsbar{flex:0 0 auto;height:50px;display:flex;align-items:center;gap:26px;overflow:hidden;
  padding:0 24px;background:var(--paper);border-bottom:1px solid var(--oat);
  transition:height .18s ease,opacity .18s ease}
.statsbar.hide{height:0;opacity:0;border-bottom-color:transparent}
.statsbar .sb-t{font-family:var(--mono);font-size:12.5px;letter-spacing:.06em;color:var(--ink-60)}
.statsbar .sb-i{display:flex;align-items:baseline;gap:5px;white-space:nowrap}
.statsbar .sb-i b{font-size:16.5px;font-weight:600;color:var(--ink);letter-spacing:-.01em;
  font-variant-numeric:tabular-nums}
.statsbar .sb-i span{font-size:13.5px;color:var(--ink-60)}

/* ===== 启动页：短标题 + 一段正文 + 两个按钮 + 最近打开列表 ===== */
.welcome{max-width:800px;margin:0 auto;padding:84px 28px 80px}
.welcome .eyebrow{font-family:var(--mono);font-size:12.5px;letter-spacing:.06em;
  color:var(--ink-60);margin-bottom:18px}
.welcome h2{font-size:34px;line-height:1.35;font-weight:600;color:var(--ink);
  letter-spacing:-.02em;margin:0 0 16px}
.welcome p{font-size:16px;line-height:1.9;color:var(--ink-60);margin:0 0 32px;
  max-width:34em}
.welcome .wbtns{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:44px}
.welcome .wbtns .btn{padding:11px 22px;font-size:15px}
.set-block{display:grid;grid-template-columns:100px 1fr;gap:13px 15px;grid-column:1/-1}
.set-block[hidden]{display:none}
.set-guide{font-size:12.5px;line-height:1.65;color:var(--ink-60);background:var(--oat);border-radius:8px;padding:8px 10px}
.set-guide b{color:var(--ink);font-weight:600}
.set-guide .lnk{border:0;background:none;color:var(--focus);font-size:12.5px;cursor:pointer;padding:0 0 0 6px;text-decoration:underline}
.set-lnk{border:0;background:none;color:var(--ink-60);font-size:12px;cursor:pointer;padding:0;text-decoration:underline}
.model-pick{display:flex;gap:8px;align-items:center}
.model-pick input{flex:1;min-width:0}
.model-pick button{white-space:nowrap;padding:8px 12px;font-size:13px}
.set-hint{font-size:12px;line-height:1.6;color:var(--ink-50);margin:0}
.set-errbar{margin-top:14px;padding:10px 12px;border-radius:8px;background:rgba(160,26,26,.09);border:1px solid var(--bad);color:var(--bad);font-size:13px;line-height:1.6;display:flex;align-items:center;gap:12px}
.set-errbar[hidden]{display:none}
.set-errbar span{flex:1}
.set-errbar button{border:1px solid var(--bad);background:none;color:var(--bad);border-radius:6px;padding:4px 12px;font-size:12.5px;cursor:pointer;white-space:nowrap}
.k .err-dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--bad);margin-left:6px;vertical-align:middle}
input.field-err,select.field-err{border-color:var(--bad)!important}
.fr-card{width:520px;max-width:calc(100vw - 48px);text-align:left;padding:26px 28px}
.fr-card h3{font-size:20px;margin:0 0 10px;color:var(--ink)}
.fr-card p{font-size:14px;line-height:1.8;color:var(--ink-60);margin:0 0 18px}
.fr-btns{display:flex;flex-direction:column;gap:10px}
.fr-btns .btn{width:100%;padding:11px 16px;font-size:14px}
.fr-skip{border:0;background:none;color:var(--ink-50);font-size:13px;cursor:pointer;padding:6px}
.eng-remember{display:flex;align-items:center;gap:8px;margin-top:16px;font-size:13px;color:var(--ink-60);cursor:pointer}
.eng-remember input{width:16px;height:16px;cursor:pointer;accent-color:var(--focus)}
.recent-box{background:var(--paper);border:1px solid var(--oat);border-radius:var(--r-card);
  overflow:hidden}
.recent-head{display:flex;align-items:baseline;justify-content:space-between;gap:12px;
  padding:16px 20px;border-bottom:1px solid var(--oat)}
.recent-head b{font-size:14.5px;font-weight:600;color:var(--ink)}
.recent-head span{font-family:var(--mono);font-size:13px;letter-spacing:.03em;color:var(--ink-60)}
.recent-rows{max-height:372px;overflow:auto}
.recent-row{display:flex;align-items:center;gap:16px;padding:14px 20px;cursor:pointer;
  border-bottom:1px solid var(--hair);transition:background .12s ease}
.recent-row:last-child{border-bottom:0}
.recent-row:hover{background:var(--hover)}
.recent-row.missing{opacity:.55}
.rr-ic{flex:0 0 30px;width:30px;height:30px;border-radius:var(--r-btn);
  border:1px solid var(--oat);background:var(--cream);color:var(--ink-60);
  display:flex;align-items:center;justify-content:center;font-size:13px}
.rr-main{flex:1;min-width:0}
.rr-name{font-size:15.5px;font-weight:600;color:var(--ink);white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis}
.rr-name .rr-book{font-weight:400;color:var(--ink-60);font-size:14px;margin-left:8px}
.rr-path{font-family:var(--mono);font-size:13px;color:var(--ink-60);white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis;margin-top:4px}
.rr-date{flex:0 0 auto;font-family:var(--mono);font-size:13.5px;color:var(--ink-60);
  font-variant-numeric:tabular-nums}
.rr-x{flex:0 0 auto;width:26px;height:26px;border:0;background:transparent;
  color:var(--ink-50);border-radius:var(--r-btn);font-size:18px;line-height:1}
.rr-x:hover{background:var(--fin-soft);color:var(--fin)}
.rr-empty{padding:22px 20px;color:var(--ink-60);font-size:14px;line-height:1.9}

/* ===== 逐条评审：样章原文直接排版，建议做成彩色块（点色块＝打开这一条） =====
   用户 2026-11-13：两列太复杂。左列本来就是「看稿」，右列每条控件都一样，
   只有文字与类型不同 —— 所以合成一份稿子：正文照排，建议按行插在正文上，
   整块可点，点开才弹出那一条的处置面板。 */
#pane-review.active{display:flex;flex-direction:column;height:100%;min-height:0}
.ms-area{flex:1;min-height:0;position:relative;display:flex}
.ms-wrap{flex:1;min-height:0;overflow:auto;background:var(--cream);padding:0 34px 90px;
  scrollbar-width:none}
.ms-wrap::-webkit-scrollbar{width:0;height:0}  /* 右侧已有刻度轨，不再叠一条系统滚动条 */
.ms-doc{max-width:880px;margin:0 auto;padding:26px 30px 0}
.ms-head{border-bottom:1px solid var(--oat);padding:0 0 18px;margin-bottom:16px}
.ms-h1{font-size:22px;font-weight:600;color:var(--ink);letter-spacing:-.01em;line-height:1.5}
.ms-h2{margin-top:7px;font-size:13.5px;color:var(--ink-60)}
.ms-h2 b{color:var(--ink);font-weight:600;font-variant-numeric:tabular-nums}
.ms-h3{margin-top:10px;font-size:13.5px;color:var(--ink-60);line-height:1.85}
.ms-ch{margin:22px 0 6px;padding:6px 0 8px 14px;border-left:4px solid var(--ink);
  font-size:18px;font-weight:700;color:var(--ink)}
/* 本章基调：每章标题之下、正文之前一行。用户 2026-11-15：评审时要能按章改，
   旧的整体基调描述不了「这一段」的氛围。 */
.ms-chmood{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0 0 14px;
  padding:8px 12px;background:var(--paper);border:1px solid var(--oat);
  border-radius:var(--r-card)}
.ms-chmood .k{font-size:13.5px;font-weight:600;color:var(--ink-80)}
.ms-chmood .k2{font-size:13px;color:var(--ink-50);margin-left:-3px}
.ms-chmood select{font-size:13.5px;padding:5px 9px;border:1px solid var(--oat);
  border-radius:var(--r-btn);background:var(--paper);color:var(--ink);font-family:inherit}
.ms-chmood select:focus{outline:2px solid var(--fin);outline-offset:1px;border-color:var(--fin)}
.ms-chmood .src{font-size:13px;color:var(--ink-50)}
.ms-chmood .src.user{color:var(--ink);font-weight:600}
.ms-chmood .src.model{color:var(--ink-50)}
.ms-chmood .tip{font-size:13px;color:var(--ink-30);margin-left:auto}
.ms-l{display:flex;align-items:flex-start}
.ms-num{flex:0 0 52px;text-align:right;padding:12px 12px 0 0;font-family:var(--mono);
  font-size:12.5px;color:var(--ink-30);user-select:none}
.ms-body{flex:1;min-width:0;padding-bottom:2px}
.ms-t{margin:6px 0;font-size:16.5px;line-height:2.05;color:var(--ink);
  white-space:pre-wrap;word-break:break-word}
/* 源稿配色 1:1 还原：底纹色+字色都来自 docx 的 run，色值不改。
   深浅主题只调排版（深色下给色块多留一点内边距），不反色、不换成软件配色。 */
.ms-t .ms-run{padding:1px 2px;border-radius:2px;
  -webkit-box-decoration-break:clone;box-decoration-break:clone}
html[data-theme="dark"] .ms-t .ms-run{padding:2px 3px}
.msb{display:block;width:100%;text-align:left;font-family:inherit;cursor:pointer;
  border:1px solid var(--k-line);border-left:3px solid var(--k-bar);
  background:var(--k-bg);border-radius:6px;padding:9px 13px;margin:7px 0;
  transition:border-color .12s ease,box-shadow .12s ease}
.msb:hover{border-color:var(--k-bar)}
.msb:focus-visible{outline:2px solid var(--fin);outline-offset:1px}
.msb-h{display:flex;align-items:center;gap:8px;font-family:var(--mono);font-size:12.5px;
  letter-spacing:.03em;color:var(--k-fg);margin-bottom:5px}
.msb-k{font-weight:600}
.msb-q{background:var(--paper);border:1px solid var(--k-line);border-radius:3px;
  padding:1px 7px;color:var(--k-fg)}
.msb-d{margin-left:auto;width:8px;height:8px;border-radius:50%;background:transparent;
  border:1px solid var(--k-line)}
.msb.done .msb-d{background:var(--ok);border-color:var(--ok)}
.msb-t{display:block;font-size:15px;line-height:1.95;color:var(--ink)}
.k-mus{--k-bg:var(--mus-bg);--k-line:var(--mus-line);--k-bar:var(--mus-bar);--k-fg:var(--mus-fg)}
.k-sfx{--k-bg:var(--sfx-bg);--k-line:var(--sfx-line);--k-bar:var(--sfx-bar);--k-fg:var(--sfx-fg)}
.k-scn{--k-bg:var(--scn-bg);--k-line:var(--scn-line);--k-bar:var(--scn-bar);--k-fg:var(--scn-fg)}
.k-trn{--k-bg:var(--trn-bg);--k-line:var(--trn-line);--k-bar:var(--trn-bar);--k-fg:var(--trn-fg)}
/* 源评审页的卡片容器：不显示了，但必须留在 DOM 里——处置、问题类型、备注、新增都在里面 */
.review-cards{display:none!important}

/* 评审卡片：白底 + 燕麦描边 + 8px 圆角 + 无投影，来源只用左侧 3px 色条区分 */
.para{margin:16px 24px;padding:18px 20px;background:var(--paper);border:1px solid var(--oat);
  border-left:3px solid var(--sand);border-radius:var(--r-card);box-shadow:none;max-width:940px}
.lineno{font-family:var(--mono);font-size:12.5px;letter-spacing:.04em;color:var(--ink-60);
  margin-bottom:8px}
.ptext{font-size:16px;line-height:1.95;color:var(--ink);margin-bottom:14px;white-space:pre-wrap}
.card{border:1px solid var(--oat);border-left:3px solid var(--sand);border-radius:6px;
  background:var(--card);padding:13px 15px;margin:10px 0;color:var(--ink-80)}
.card.prov-model{border-left-color:var(--blue)}
.card.prov-rule-music{border-left-color:var(--red)}
.card.prov-rule{border-left-color:var(--green)}
.card.prov-tone{border-left-color:var(--pink)}
.card.prov-unknown{border-left-color:var(--sand)}
.ctext{background:var(--hover);border:1px solid var(--hair-2);border-radius:6px;font-size:15.5px;
  font-weight:500;line-height:1.9;color:var(--ink);padding:11px 13px;margin:5px 0 13px;
  white-space:pre-wrap}
.card-head{display:flex;gap:8px;align-items:center;font-size:13px;margin-bottom:9px;
  flex-wrap:wrap;color:var(--ink-60)}
.card-head .k{font-weight:600;color:var(--ink);font-size:14px}
.card-head .p{border-radius:3px;padding:3px 9px;font-size:12.5px;font-weight:500;
  color:var(--ink-60);background:var(--cream)}
.card-head .p.prov-model{background:var(--p-prov-model-bg);color:var(--p-prov-model-fg)}
.card-head .p.prov-rule-music{background:var(--p-prov-music-bg);color:var(--p-prov-music-fg)}
.card-head .p.prov-rule{background:var(--p-prov-rule-bg);color:var(--p-prov-rule-fg)}
.card-head .p.prov-tone{background:var(--p-prov-tone-bg);color:var(--p-prov-tone-fg)}
.card-head .p.prov-unknown{background:var(--p-prov-none-bg);color:var(--p-prov-none-fg)}
.card-head .b{background:var(--paper);border:1px solid var(--oat);padding:3px 9px;
  border-radius:3px;font-size:12.5px;color:var(--ink-60)}
.acts{display:flex;flex-wrap:wrap;gap:4px 4px;align-items:center;font-size:14px;
  margin-bottom:9px}
.acts-label{font-weight:600;color:var(--ink);margin-right:0}
.acts label{display:inline-flex;align-items:center;gap:5px;padding:5px 4px;
  border-radius:var(--r-nav);color:var(--ink-80);font-weight:400;cursor:pointer}
.acts label:hover{background:var(--cream)}
.acts input[type=radio]{accent-color:var(--fin);width:14px;height:14px;margin:0}
.acts select{font-family:inherit;font-size:14px;padding:5px 9px;border:1px solid var(--oat);
  border-radius:var(--r-btn);background:var(--paper);color:var(--ink)}
.prop{display:inline-flex;gap:6px;align-items:center;background:var(--paper);padding:5px 11px;
  border-radius:var(--r-btn);border:1px solid var(--oat);color:var(--ink);font-weight:500;
  font-size:14px;cursor:pointer}
.prop:hover{border-color:var(--fin);color:var(--fin)}
.matlink,.matlink2{color:var(--ink);font-weight:500;text-decoration:underline;
  text-decoration-color:var(--sand);text-underline-offset:3px;cursor:pointer}
.matlink2{font-size:14px}
.matlink:hover,.matlink2:hover{color:var(--fin);text-decoration-color:var(--fin)}
.addbtn{background:var(--ink);color:var(--on-ink);border:0;padding:7px 13px;
  border-radius:var(--r-btn);font-size:14px;margin:4px 0}
.addform,.subpanel{background:var(--cream);border:1px dashed var(--oat);border-radius:6px;
  padding:11px 13px;font-size:13.5px;line-height:1.9;color:var(--ink-80);margin:6px 0}
.addform{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.subpanel{display:block}
.addform select,.subpanel select{font-size:13.5px;padding:5px 9px;color:var(--ink)}
.addinput{font-size:13.5px;padding:6px 9px;border:1px solid var(--oat);border-radius:var(--r-btn);
  min-width:220px;background:var(--paper);color:var(--ink);font-family:inherit}
.addcard{border-left-color:var(--ink-30);border-left-style:dashed}
.addcard .k{color:var(--ink)}
.subpanel label{color:var(--ink-80);font-weight:500;cursor:pointer;margin-right:12px}
.hint-inline{display:block;color:var(--ink-60);font-size:13px;margin-top:6px;line-height:1.8}
.delhint{background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn-ink);
  padding:9px 11px;border-radius:6px;line-height:1.9;font-size:13.5px}
.delhint b{color:var(--warn-ink-2)}
.note-label{font-size:13px;color:var(--ink-60);margin-bottom:6px;line-height:1.8}
.note-block textarea{width:100%;min-height:60px;box-sizing:border-box;font-size:13.5px;
  padding:8px 10px;border:1px solid var(--oat);border-radius:var(--r-btn);resize:vertical;
  background:var(--paper);color:var(--ink);font-family:inherit;line-height:1.75}

/* ===== 每行「+」：任意行都能手工新建一条建议（含音乐、含原本没有建议的行） ===== */
.ms-l{position:relative}
.ms-add{position:absolute;left:-27px;top:9px;width:22px;height:22px;padding:0;
  border:1px solid var(--oat);border-radius:50%;background:var(--paper);color:var(--ink-60);
  font-size:16px;line-height:19px;text-align:center;cursor:pointer;z-index:2;
  opacity:.55;transition:opacity .12s,border-color .12s,background .12s}
.ms-l:hover .ms-add,.ms-add:focus-visible{opacity:1;border-color:var(--fin);color:var(--fin)}
.ms-add:hover{background:var(--fin-soft)}
.msb-add{cursor:pointer}
.msb-rm{margin-left:auto;width:22px;height:22px;padding:0;border:0;border-radius:var(--r-btn);
  background:transparent;color:var(--ink-60);font-size:17px;line-height:20px;cursor:pointer}
.msb-rm:hover{background:var(--fin-soft);color:var(--fin)}

/* ===== 右侧刻度轨：WorkBuddy 式缩略滚动条（每条建议一个刻度） ===== */
.ms-rail{position:absolute;right:0;top:0;bottom:0;width:30px;z-index:6;cursor:pointer}
.ms-rail .tick{position:absolute;right:10px;width:10px;height:2px;border-radius:1px;
  background:var(--sand);transition:width .12s,right .12s,background .12s}
.ms-rail .tick.k-mus{background:var(--mus-bar);opacity:.5}
.ms-rail .tick.k-sfx{background:var(--sfx-bar);opacity:.5}
.ms-rail .tick.k-scn{background:var(--scn-bar);opacity:.5}
.ms-rail .tick.k-trn{background:var(--trn-bar);opacity:.5}
.ms-rail .tick.has{width:16px;right:7px;height:3px;opacity:.9}
.ms-rail .tick:hover{width:18px;right:5px;background:var(--fin);opacity:1}
.ms-rail .tick.on{width:16px;right:6px;opacity:1}
.ms-rail .view{position:absolute;right:2px;width:3px;min-height:10px;border-radius:2px;
  background:var(--fin);opacity:.75;pointer-events:none}
.ms-rail .tip{position:absolute;right:34px;display:none;width:290px;z-index:30;
  background:var(--paper);border:1px solid var(--oat);border-radius:var(--r-card);
  padding:11px 13px;box-shadow:var(--shadow-tip);pointer-events:none}
.ms-rail .tip.on{display:block}
.ms-rail .tip b{display:block;font-family:var(--mono);font-size:12.5px;letter-spacing:.04em;
  color:var(--ink-60);margin-bottom:5px;font-weight:500}
.ms-rail .tip span{display:block;font-size:13.5px;color:var(--ink-80);line-height:1.8;
  max-height:5.4em;overflow:hidden}

/* ===== 手工新增弹窗 ===== */
.modal .new-card{width:600px;max-width:calc(100vw - 56px);text-align:left;padding:0;
  display:flex;flex-direction:column;overflow:hidden}
.nm-body{padding:18px 20px 6px;overflow:auto}
.nm-row{margin-bottom:14px}
.nm-row label{display:block;font-size:13.5px;font-weight:600;color:var(--ink);margin-bottom:6px}
.nm-row select,.nm-row textarea{width:100%;box-sizing:border-box;font-family:inherit;
  font-size:14.5px;color:var(--ink);background:var(--paper);border:1px solid var(--oat);
  border-radius:var(--r-btn);padding:8px 10px}
.nm-row textarea{min-height:82px;resize:vertical;line-height:1.8}
.nm-hint{font-size:13px;color:var(--ink-60);line-height:1.85;background:var(--cream);
  border:1px solid var(--hair-2);border-radius:var(--r-card);padding:10px 12px}
.nm-err{margin-top:10px;font-size:13.5px;color:var(--bad)}

/* ===== 评审弹窗：一条建议一个面板（卡片本体从隐藏容器搬进来） ===== */
.modal .rv-card{width:860px;max-width:calc(100vw - 64px);max-height:calc(100vh - 72px);text-align:left;
  padding:0;display:flex;flex-direction:column;overflow:hidden}
.rv-head{display:flex;align-items:center;gap:12px;padding:14px 20px;
  border-bottom:1px solid var(--oat)}
.rv-line{font-size:14.5px;font-weight:600;color:var(--ink)}
.rv-nav{margin-left:auto;display:flex;align-items:center;gap:8px}
.rv-nav button{border:1px solid var(--oat);background:var(--paper);color:var(--ink-80);
  border-radius:var(--r-btn);padding:5px 11px;font-size:13.5px}
.rv-nav button:hover{border-color:var(--ink);color:var(--ink)}
.rv-pos{font-family:var(--mono);font-size:12.5px;color:var(--ink-50);min-width:54px;
  text-align:center;font-variant-numeric:tabular-nums}
.rv-x{border:0;background:transparent;color:var(--ink-50);font-size:22px;line-height:1;
  padding:0 4px;border-radius:var(--r-btn)}
.rv-x:hover{color:var(--fin)}
.rv-body{flex:1;min-height:0;overflow:auto;padding:16px 20px 4px}
.rv-body .card{margin:0}
.rv-foot{display:flex;gap:10px;justify-content:flex-end;padding:12px 20px 16px;
  border-top:1px solid var(--oat);background:var(--paper)}
.rv-foot button{border:1px solid var(--oat);background:var(--paper);color:var(--ink);
  border-radius:var(--r-btn);padding:8px 15px;font-size:14px}
.rv-foot button:hover{border-color:var(--ink)}
.rv-foot button.rv-ok{background:var(--ink);border-color:var(--ink);color:var(--on-ink)}

/* ===== 「下一步」弹窗：每一步做完都得把人送到下一步，不能停在「已保存」 ===== */
.modal .next-card{width:760px;max-width:calc(100vw - 56px);max-height:88vh;overflow:auto;
  text-align:left;padding:26px 28px 22px}
.next-t{font-size:20px;font-weight:600;color:var(--ink);letter-spacing:-.01em}
.next-d{font-size:14px;color:var(--ink-60);line-height:1.9;margin-top:8px}
.next-sum{margin-top:16px;font-size:13.5px;color:var(--ink-80);line-height:1.95;
  background:var(--cream);border:1px solid var(--oat);border-radius:var(--r-card);padding:12px 14px}
.next-sum b{color:var(--ink)}
.next-sum .ns-f{font-family:var(--mono);font-size:12.5px;color:var(--ink-60);word-break:break-all}
.next-label{margin-top:16px;font-size:13px;color:var(--ink-60)}
.next-card .cmd-box{user-select:all;line-height:1.85}
.next-btns{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px}
.next-wait{margin-top:12px;font-size:13px;color:var(--ink-50);line-height:1.8;min-height:18px}
/* ===== 生成进度（保存基调 / 确认修改完毕 之后自动跑）===== */
.modal .job-card{width:720px;max-width:calc(100vw - 56px);max-height:88vh;overflow:auto;
  padding:22px 24px 18px;text-align:left}
.job-t{font-size:20px;font-weight:600;color:var(--ink);letter-spacing:-.01em}
.job-d{font-size:14px;color:var(--ink-60);line-height:1.9;margin-top:8px}
.job-sum{margin-top:12px;font-size:13.5px;color:var(--ink-80);line-height:1.9}
.job-bar{margin-top:16px;height:6px;border-radius:3px;background:var(--oat);overflow:hidden}
.job-bar i{display:block;height:100%;width:2%;border-radius:3px;background:var(--fin);
  transition:width .35s ease}
.job-line{display:flex;justify-content:space-between;gap:12px;margin-top:9px;
  font-size:13px;color:var(--ink-60)}
.job-line #jobPct{font-family:var(--mono);font-size:12.5px;color:var(--ink-50)}
.job-log{margin-top:12px;max-height:190px;overflow:auto;white-space:pre-wrap;word-break:break-all;
  font-family:var(--mono);font-size:12.5px;line-height:1.7;color:var(--ink-60);
  background:var(--cream);border:1px solid var(--oat);border-radius:8px;padding:10px 12px}
.job-btns{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px}
.job-wait{margin-top:12px;font-size:13px;color:var(--ink-50);line-height:1.8;
  word-break:break-all;min-height:18px}
/* ===== 报告问题（帮助 → 报告问题 / F2）===== */
.modal .fb-card{width:840px;max-width:calc(100vw - 56px);max-height:88vh;overflow:auto;
  padding:22px 24px 18px;text-align:left}
.fb-t{font-size:20px;font-weight:600;color:var(--ink);letter-spacing:-.01em}
.fb-d{font-size:13.5px;color:var(--ink-60);line-height:1.9;margin-top:8px}
.fb-d b{color:var(--ink);font-weight:500}
.fb-err{margin-top:14px;background:var(--cream);border:1px solid var(--oat);
  border-left:3px solid var(--warn);border-radius:8px;padding:11px 14px}
.fb-err-h{font-size:13px;color:var(--ink-80);font-weight:500;line-height:1.7}
.fb-err-h b{color:var(--ink);font-weight:600}
.fb-err-b{margin-top:7px;font-family:var(--mono);font-size:12.5px;line-height:1.75;
  color:var(--ink-80);max-height:104px;overflow:auto;white-space:pre-wrap;word-break:break-all}
.fb-err-b .fb-e{display:block;padding:2px 0}
.fb-env{margin-top:14px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));
  gap:7px 20px;font-size:13px;color:var(--ink-80);background:var(--cream);
  border:1px solid var(--oat);border-radius:8px;padding:12px 14px}
.fb-env .fb-k{font-family:var(--mono);font-size:12.5px;color:var(--ink-50);
  letter-spacing:.04em;margin-right:6px}
#fbText{margin-top:14px;width:100%;height:286px;resize:vertical;box-sizing:border-box;
  font-family:var(--mono);font-size:12.5px;line-height:1.75;color:var(--ink);
  background:var(--paper);border:1px solid var(--oat);border-radius:8px;padding:12px 14px}
#fbText:focus{outline:none;border-color:var(--ink)}
.fb-btns{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px;align-items:center}
.fb-hint{margin-top:10px;font-size:13px;color:var(--ink-50);line-height:1.8;min-height:18px}
.review-empty{max-width:460px;margin:130px auto;text-align:center;color:var(--ink-50);
  font-size:14.5px;line-height:1.95;padding:0 24px}
.review-empty b{display:block;font-size:22px;font-weight:600;color:var(--ink);
  letter-spacing:-.01em;margin-bottom:10px}
.review-empty .re-actions{display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin:18px 0 10px}
.review-empty .re-hint{font-size:13px;color:var(--ink-50);line-height:1.85}
.review-empty .re-hint code{font-family:var(--mono);font-size:12.5px;background:var(--cream);
  border:1px solid var(--oat);border-radius:3px;padding:1px 5px}
.review-note{font-size:13.5px;color:var(--warn-ink);background:var(--warn-bg);
  border-bottom:1px solid var(--warn-line);padding:11px 24px;line-height:1.85}

/* ===== 项目文件 ===== */
.pane-head{max-width:712px;margin:42px auto 10px;padding:0;font-size:14px;
  color:var(--ink-60);line-height:1.9}
.pane-head.em{color:var(--warn-ink);border-left:2px solid var(--warn-line);padding-left:12px}
.file-list{list-style:none;max-width:712px;margin:16px auto;padding:0}
.file-item{display:flex;align-items:center;gap:14px;padding:16px 18px;border:1px solid var(--oat);
  border-radius:var(--r-card);background:var(--paper);margin-bottom:10px}
.file-item.primary{border-color:var(--ink)}
.file-ord{flex:0 0 18px;text-align:right;font-family:var(--mono);font-size:12.5px;
  color:var(--ink-50);user-select:none}
.file-empty{list-style:none;padding:22px;color:var(--ink-60);font-size:14px;line-height:1.9;
  border:1px dashed var(--oat);border-radius:var(--r-card);background:var(--paper)}
.file-main{flex:1;min-width:0}
.file-name{font-weight:600;color:var(--ink);font-size:15.5px;white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis}
.file-meta{font-family:var(--mono);font-size:13px;color:var(--ink-60);margin-top:4px;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.file-meta + .file-meta{color:var(--ink-50)}
.file-badge{font-size:12.5px;padding:3px 9px;border-radius:3px;border:1px solid var(--oat);
  background:var(--cream);color:var(--ink-60);white-space:nowrap}
.file-badge.gen{background:var(--ink);border-color:var(--ink);color:var(--on-ink)}
.file-act{display:flex;gap:6px;flex:0 0 auto}
.mini{border:1px solid var(--oat);background:var(--paper);color:var(--ink-80);
  border-radius:var(--r-btn);padding:6px 10px;font-size:13.5px;transition:border-color .15s}
.mini:hover{border-color:var(--ink);color:var(--ink)}
.mini.danger{color:var(--bad);border-color:var(--warn-line)}
.mini.danger:hover{border-color:var(--red);background:var(--warn-bg)}
.mini:disabled{opacity:.35}
.mini.primary{border-color:var(--ink);color:var(--ink);font-weight:500}
.mini.primary:hover{background:var(--ink);color:var(--on-ink)}
.add-file{display:block;max-width:712px;margin:6px auto 28px;padding:0}
.add-file button{width:100%;padding:16px;border:1px dashed var(--sand);background:var(--paper);
  color:var(--ink-60);border-radius:var(--r-card);font-size:14px;transition:border-color .15s,
  color .15s}
.add-file button:hover{border-color:var(--ink);color:var(--ink)}

/* ===== 风格基调编辑 ===== */
.tone-note{max-width:712px;margin:0 auto 22px;padding:18px 20px;background:var(--paper);
  border:1px solid var(--oat);border-radius:var(--r-card);font-size:13.5px;color:var(--ink-60);
  line-height:1.95}
.tone-note b{color:var(--ink)}
.tone-note code{font-family:var(--mono);font-size:12.5px;background:var(--cream);
  border:1px solid var(--oat);border-radius:3px;padding:1px 5px}
.tone-grid{max-width:712px;margin:0 auto;padding:0;display:grid;
  grid-template-columns:1fr 1fr;gap:18px 20px}
.tone-grid label{display:block;font-size:13.5px;color:var(--ink-80);font-weight:500}
.tone-grid .full{grid-column:1 / -1}
.tone-grid select,.tone-grid input{width:100%;margin-top:6px;padding:9px 11px;font-size:14px;
  border:1px solid var(--oat);border-radius:var(--r-btn);background:var(--paper);
  color:var(--ink);font-family:inherit}
.tone-grid textarea{font-family:inherit}
/* 精度说明：跟着下拉走，解释「这一档会做成什么样」。字号 13 是辅助信息下限。 */
.tone-grade-hint{font-size:13px;line-height:1.75;color:var(--ink-50);margin-top:-8px}
.tone-grade-hint b{color:var(--ink-80);font-weight:600}
.tone-grade-hint .g-note{display:block;margin-top:3px;color:var(--ink-30)}
/* 层级说明：作品风格 / 整体基调的「这是哪一层」提示，贴在对应控件下面。
   字号 13 是辅助信息下限，不再往下压。 */
.tone-hint{font-size:13px;line-height:1.75;color:var(--ink-50);margin-top:-8px}
.tone-hint b{color:var(--ink-80);font-weight:600}
.tone-hint .lead{color:var(--ink);font-weight:600}
.tone-hint .sub{color:var(--ink-30)}
.tone-btns{max-width:712px;margin:26px auto 0;padding:0;display:flex;gap:10px;flex-wrap:wrap}
.tone-btns button{flex:0 0 auto;padding:9px 16px;border-radius:var(--r-btn);
  border:1px solid var(--oat);background:var(--paper);color:var(--ink);font-size:14px}
.tone-btns button:hover{border-color:var(--ink)}
.tone-btns button.primary{background:var(--ink);border-color:var(--ink);color:var(--on-ink);
  font-weight:500}
.tone-btns button.ghost{border-color:transparent;color:var(--ink-50)}
.tone-btns button.ghost:hover{color:var(--ink)}
.tone-stat{max-width:712px;margin:16px auto 0;padding:0;font-size:13.5px;color:var(--ink-60);
  min-height:18px;line-height:1.8}
.tone-stat.ok{color:var(--ok)}
.tone-stat.err{color:var(--bad)}

/* ===== 使用手册 ===== */
.manual{max-width:712px;margin:44px auto;padding:0;font-size:15px;line-height:1.95;
  color:var(--ink-80)}
.manual h3{color:var(--ink);font-size:19px;font-weight:600;letter-spacing:-.01em;
  margin:44px 0 14px}
.manual h3:first-child{margin-top:0}
.manual ol,.manual ul{padding-left:22px;margin:10px 0}
.manual code{background:var(--cream);border:1px solid var(--oat);border-radius:3px;
  padding:1px 5px;font-family:var(--mono);font-size:12.5px}
.manual .step{background:var(--paper);border:1px solid var(--oat);border-radius:var(--r-card);
  padding:18px 20px;margin-bottom:12px;font-size:14px;color:var(--ink-80);line-height:1.95}
.manual .step b{color:var(--ink)}
/* 精度四档对照表：表格比连排文字好扫，但不要投影和斑马纹（与整体零投影一致） */
.manual .grade-tbl{width:100%;border-collapse:collapse;margin:12px 0 4px;font-size:13.5px;
  background:var(--paper);border:1px solid var(--oat)}
.manual .grade-tbl th,.manual .grade-tbl td{padding:9px 11px;text-align:left;
  border-bottom:1px solid var(--hair-2);color:var(--ink-80);line-height:1.7;vertical-align:top}
.manual .grade-tbl th{background:var(--cream);color:var(--ink);font-weight:600;font-size:13px;
  white-space:nowrap}
.manual .grade-tbl tr:last-child td{border-bottom:0}
.manual .grade-tbl td:first-child{color:var(--ink);font-weight:600;white-space:nowrap}
.flow-card{background:var(--paper);border:1px solid var(--oat);border-left:3px solid var(--sand);
  border-radius:var(--r-card);padding:15px 17px;margin-bottom:10px}
.flow-card.done{border-left-color:var(--green)}
.flow-card.here{border-left-color:var(--fin)}
.flow-h{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.flow-n{width:22px;height:22px;border-radius:50%;border:1px solid var(--oat);
  background:var(--cream);color:var(--ink-60);font-family:var(--mono);font-size:12.5px;
  display:flex;align-items:center;justify-content:center;flex:0 0 auto}
.flow-card.done .flow-n{background:var(--ink);border-color:var(--ink);color:var(--on-ink)}
.flow-t{font-size:15px;font-weight:600;color:var(--ink)}
.flow-b{font-size:12.5px;padding:3px 9px;border-radius:3px;background:var(--cream);
  border:1px solid var(--oat);color:var(--ink-60)}
.flow-b.ok{background:#e9fbef;border-color:#c7ecd5;color:#146c33}
.flow-d{font-size:13.5px;color:var(--ink-80);line-height:1.9;margin-top:8px}
.flow-p{font-family:var(--mono);font-size:12.5px;color:var(--ink-60);background:var(--cream);
  border:1px solid var(--oat);border-radius:var(--r-btn);padding:6px 9px;margin-top:8px;
  word-break:break-all;line-height:1.75}
.cmd-box{font-family:var(--mono);font-size:12.5px;color:var(--ink);background:var(--cream);
  border:1px solid var(--oat);border-radius:var(--r-btn);padding:9px 11px;margin-top:8px;
  word-break:break-all;line-height:1.75}
.flow-btns{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.flow-btns button{border:1px solid var(--oat);background:var(--paper);color:var(--ink-80);
  border-radius:var(--r-btn);padding:7px 12px;font-size:13.5px}
.flow-btns button:hover{border-color:var(--ink);color:var(--ink)}
.flow-btns button.pri{background:var(--ink);border-color:var(--ink);color:var(--on-ink)}

/* ===== 弹窗 ===== */
.modal{position:fixed;inset:0;background:var(--scrim);z-index:60;display:flex;
  align-items:center;justify-content:center;padding:24px}
.modal-card{background:var(--paper);border:1px solid var(--oat);border-radius:12px;
  padding:32px 34px 28px;width:400px;text-align:center;box-shadow:var(--shadow-modal)}
.about-logo{width:104px;height:auto;display:block;margin:0 auto 16px;border-radius:20px}
.about-name{font-size:19px;font-weight:600;color:var(--ink);letter-spacing:-.01em}
.about-sub{font-size:13.5px;color:var(--ink-60);margin-top:6px}
/* 出品信息两栏：左＝工作室标记，右＝信息列（靠左对齐）；两栏之间不画分割线 */
.about-meta{margin:22px 0 0;padding-top:18px;border-top:1px solid var(--oat);
  display:flex;align-items:center;justify-content:center;gap:20px;text-align:left}
.about-studio{width:64px;height:auto;flex:0 0 auto;display:block;opacity:.92}
.about-rows{font-size:13.5px;color:var(--ink-80);line-height:1.95}
.about-rows .k{display:inline-block;min-width:38px;margin-right:10px;color:var(--ink-60)}
.about-rows b{color:var(--ink);font-weight:600}
.about-rows .mono{font-family:var(--mono);font-size:12.5px}
.about-card{cursor:pointer}
.proj-card{width:640px;max-width:calc(100vw - 48px);text-align:left;max-height:86vh;overflow:auto}
.proj-grid{display:grid;grid-template-columns:100px 1fr;gap:13px 15px;font-size:13.5px;
  align-items:center;margin:18px 0}
.proj-grid .k{color:var(--ink-60);font-size:13px}
.proj-grid .v{color:var(--ink);word-break:break-all;font-family:var(--mono);font-size:12.5px}
.proj-grid input,.proj-grid select{width:100%;padding:8px 10px;font-size:13.5px;
  border:1px solid var(--oat);border-radius:var(--r-btn);background:var(--paper);
  color:var(--ink);font-family:inherit}
.proj-grid .set-short{width:100%;max-width:360px}
.proj-grid .set-short[type=password]{letter-spacing:.06em}

/* ===== 状态栏 ===== */
.statusbar{flex:0 0 34px;height:34px;display:flex;align-items:center;gap:18px;padding:0 22px;
  background:var(--paper);border-top:1px solid var(--oat);font-size:13px;
  color:var(--ink-60);white-space:nowrap;overflow:hidden}
.statusbar #stat{overflow:hidden;text-overflow:ellipsis;flex:0 1 auto}
.statusbar .sp{flex:1}
.statusbar .proj-path{font-family:var(--mono);font-size:12.5px;color:var(--ink-50);
  overflow:hidden;text-overflow:ellipsis;max-width:340px}
/* 页面指纹只在「报告问题」的诊断信息里给开发者看，不在状态栏打扰用户 */
.statusbar .buildtag{display:none}
/* 放到后台后常驻的「查看进度」入口：fixed 悬浮在右下角，不依赖状态栏，
   进度窗关了也能随时调回来。z-index 低于 modal(60)，弹窗打开时不会盖住它。 */
.statusbar .job-restore{position:fixed;right:24px;bottom:48px;z-index:40;
  font:inherit;font-size:13.5px;line-height:1.6;padding:9px 15px;
  border:1px solid var(--fin);border-radius:var(--r-btn);box-shadow:var(--shadow-tip);
  background:var(--paper);color:var(--fin);cursor:pointer;white-space:nowrap;font-weight:600}
.statusbar .job-restore:hover{background:var(--fin-soft)}
.statusbar .job-restore.is-done{border-color:var(--ok);color:var(--ok)}
.statusbar .job-restore.is-error{border-color:var(--warn);color:var(--warn)}
.cast-review-tip{position:fixed;left:50%;bottom:48px;transform:translateX(-50%);z-index:45;
  max-width:min(560px,92vw);padding:14px 18px;border:1px solid var(--fin);border-radius:var(--r-btn);
  box-shadow:var(--shadow-tip);background:var(--paper);color:var(--ink);font:inherit;font-size:13.5px;line-height:1.7}
.cast-review-tip .crt-t{font-weight:700;color:var(--fin);margin-bottom:4px}
.cast-review-tip .crt-b{margin-bottom:10px}
.cast-review-tip .crt-a{display:flex;gap:8px;justify-content:flex-end}
.cast-review-tip button{font:inherit;font-size:13px;padding:5px 12px;border-radius:var(--r-btn);cursor:pointer;border:1px solid var(--fin)}
.cast-review-tip #crtGo{background:var(--fin);color:#fff}
.cast-review-tip #crtClose{background:var(--paper);color:var(--fin)}
.find-hit{outline:2px solid var(--fin);outline-offset:2px;background:var(--fin-soft)}
.help-hint{font-size:13px;color:var(--ink-60);margin-top:6px;line-height:1.75}
body.help-off .help-hint{display:none!important}
[hidden]{display:none!important}
"""

SHELL = """
<div id="splash" role="status" aria-live="polite">
  <div class="sp-mark"><img class="lg-l" src="__SPLASH_MARK_L__" alt=""><img class="lg-d" src="__SPLASH_MARK_D__" alt=""></div>
  <div class="sp-name">米糕声音坊</div>
  <div class="sp-studio">米稿</div>
  <div class="sp-bar"><i id="splashBar"></i></div>
  <div class="sp-tip" id="splashTip">正在启动…</div>
</div>
<div class="app">
<!-- 无自绘菜单栏：唯一菜单是宿主的系统原生菜单栏（文件/编辑/视图/项目/生成/帮助） -->
<header class="topbar">
  <div class="brand"><img class="bi" src="__BRAND_ICON__" alt=""><span><b>米稿</b><small>米糕声音坊</small></span></div>
  <div class="sep"></div>
  <div class="doc-meta"><div class="docname" id="docname">&nbsp;</div><span class="doc-count" id="docCount"></span></div>
  <div class="proj-chip" id="projChip" title="当前文稿项目；文件菜单可切换">未选原稿</div>
  <div class="tb-actions" id="tbActions">
    <button class="tb-gear" id="tbGear" title="设置：模型 / 云端接口 / API Key（Ctrl+,）" aria-label="设置"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.6 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.6a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9v.09a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg></button>
  </div>
</header>
<div class="appbody">
<aside class="sidebar">
  <div class="nav-label">工作区</div>
  <button class="nav" data-pane="files"><i>1</i>项目文件<span class="n" id="navFiles">0</span></button>
  <button class="nav" data-pane="tone"><i>2</i>风格基调</button>
  <button class="nav" data-pane="cast"><i>3</i>角色确认<span class="n" id="navCast">0</span></button>
  <button class="nav" data-pane="castline"><i>4</i>样章对白检查<span class="n" id="navLine">0</span></button>
  <button class="nav" data-pane="review"><i>5</i>样章音效检查<span class="n" id="navCount">0</span></button>
  <button class="nav" data-pane="manual"><i>6</i>使用手册</button>
  <div class="side-note">
    <div class="help-hint">所有过程材料都挂在原稿子目录里，成品放在原稿同级。</div>
    <div class="side-foot">
      <button class="studio-btn" id="aboutBtn" title="关于 米稿">
        <img class="lg-l" src="__MARK_DARK__" alt="米糕声音坊">
        <img class="lg-d" src="__MARK_LIGHT__" alt="">
      </button>
      <button class="theme-btn" id="themeBtn" title="切换浅色 / 深色">
        <span class="ti" id="themeIcon"><svg viewBox="0 0 24 24" width="14" height="14"
          fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"
          stroke-linejoin="round"><path d="M20.4 14.6A8.6 8.6 0 1 1 9.4 3.6a6.9 6.9 0 0 0 11 11Z"/></svg></span><span id="themeLabel">深色</span>
      </button>
    </div>
  </div>
</aside>
<main class="content">
<section id="pane-review" class="pane">
  <div class="cast-tools" id="reviewTop" hidden>
    <span class="ct-hint">这几章的音效与音乐改完就点右边确认；全书成品在下一步生成。</span>
    <button class="btn btn-ghost" id="tbKeep" onclick="if(typeof markAllKeep==='function')markAllKeep()" title="把还没动过的建议全部按「保留」处理">全部保留</button>
    <button class="btn btn-cta" id="tbConfirm" onclick="submitFeedback()" title="点一下就算确认，工具会拿去更新全书（Ctrl+S）">确认修改完毕</button>
  </div>
  <div class="statsbar" id="statsbar"></div>
  <div class="review-empty" id="reviewEmpty" hidden>
    <b>还没有打开项目</b>
    用「文件 → 新建项目…」选一份原稿开始，评审会显示在这里。
  </div>
  <div class="ms-area">
    <div class="ms-wrap" id="reviewWrap">
      <div class="ms-doc" id="manuscript"></div>
    </div>
    <div class="ms-rail" id="msRail" title="刻度：每一条建议；悬停看摘要，点击跳到那一行，也可以按住拖动"></div>
  </div>
  <div class="review-cards" id="reviewCards" hidden>
"""

MIDPANES = """  </div>
  <div class="pane-foot" id="reviewFoot">
    <div class="foot-note" id="reviewFootNote">这几章的音效与音乐改完就点右边确认；全书成品在下一步生成。</div>
    <div class="foot-acts">
      <button class="btn btn-primary" id="reviewConfirm">确认修改完毕</button>
    </div>
  </div>
</section>
<section id="pane-welcome" class="pane">
  <div class="welcome">
    <div class="eyebrow">米稿 · 文稿工作台</div>
    <h2>从一份原稿开始</h2>
    <p>选一份原稿（txt / md / docx / doc / odt），就能逐行看音效与音乐建议。原文被拆成多份时，
       建好项目后在「项目文件」里逐份加入，不用重复选风格基调。</p>
    <div class="wbtns">
      <button class="btn btn-primary" id="wlNew">新建项目</button>
      <button class="btn btn-outline" id="wlOpen">打开项目</button>
    </div>
    <div class="recent-box">
      <div class="recent-head"><b>最近打开</b><span>最多 10 个 · 按修改日期排序</span></div>
      <div class="recent-rows" id="recentList"></div>
    </div>
  </div>
</section>
<section id="pane-cast" class="pane">
  <div class="pane-head" id="castHead">角色确认：这一页只定「谁是谁」——同一个人的几种叫法归到一个人，认错人的在这里改。表里改的角色名、称呼、声音演员、性别、小传、每句对白归谁，都会在「同步到文稿」时一起写进画本、角色表、音效标注。保存只记住表里的修改，不动已经生成的文稿。</div>
  <div class="cast-tools">
    <button class="btn btn-outline" id="roleActorPick">导入分配表</button>
    <button class="btn btn-outline" id="roleActorPaste">粘贴两列</button>
    <span class="ct-hint" id="roleStat"></span>
    <button class="btn btn-outline" id="roleGender" hidden>补齐档案</button>
    <button class="btn btn-outline" id="roleSync" hidden>同步到文稿</button>
    <button class="btn btn-primary" id="castSave">保存</button>
  </div>
  <details class="role-paste" id="rolePasteBox" hidden>
    <summary>把「角色名⇥演员」两列贴进来（逗号、制表符、中文逗号都认）</summary>
    <textarea id="rolePasteText" rows="5" placeholder="角色名,演员&#10;林晚,张三&#10;陈默,李四"></textarea>
    <div class="role-paste-bar">
      <button class="btn btn-outline" id="rolePasteGo">导入这两列</button>
      <span class="ct-hint">龙套可以整批写「龙套（男）,李四」或「龙套,群杂」</span>
    </div>
  </details>
  <div class="role-msg" id="roleMsg"></div>
  <div class="role-grid-wrap" id="roleGridWrap">
    <table class="role-grid" id="roleGrid"></table>
  </div>
  <datalist id="roleMergeTargets"></datalist>
  <div class="role-filterpop" id="roleFilterPop" hidden></div>
  <details class="cast-block" id="castAliasBox">
    <summary id="castAliasSum">角色表 · 称呼对应</summary>
    <div class="cast-alias" id="castAlias"></div>
  </details>
  <div class="pane-foot" id="castFoot">
    <div class="foot-note" id="castFootNote">确认完点右边保存；保存后进入下一步，逐句看对白归谁。</div>
    <div class="foot-acts">
      <button class="foot-link" id="castRebuild" hidden>重判全书</button>
      <button class="btn btn-primary" id="castNext">保存，下一步：样章对白检查</button>
    </div>
  </div>
</section>
<section id="pane-castline" class="pane">
  <div class="pane-head" id="castLineHead">样章对白检查：看一段来回对白，确认每一句是谁说的。行末的角色框点开就是整张角色表，没有的名字直接打；龙套选「龙套（男）/（女）/龙套」，纯音效选「音效」。</div>
  <div class="cast-stats" id="castStats"></div>
  <div class="cast-tools">
    <label>章节 <select id="castChapter"></select></label>
    <span class="ct-hint">改完先存，再去看样章音效</span>
    <button class="btn btn-primary" id="castLineSave">保存</button>
  </div>
  <div class="cast-hint" id="castTopHint">模型给的建议排在最上面；判得不对就直接改，改完点保存。</div>
  <div class="cast-turns" id="castTurns"></div>
  <details class="cast-block" id="castAnnBox">
    <summary>已经单独标过的小段（半句、笑声）</summary>
    <div class="cast-anns" id="castAnns"></div>
  </details>
  <div class="pane-foot" id="castLineFoot">
    <div class="foot-note" id="castLineFootNote">改完点右边保存；保存后进下一步看音效与音乐。</div>
    <div class="foot-acts">
      <button class="foot-link" id="castGen" hidden>全书还没判 · 现在判完</button>
      <button class="btn btn-primary" id="castNext2">保存，下一步：样章音效检查</button>
    </div>
  </div>
  <div class="cast-sel-pop" id="castSelPop" hidden>
    <div class="csp-box">
      <div class="csp-head"><b>标这一段</b>
        <button type="button" class="btn btn-ghost" id="castSelClose">关</button></div>
      <div class="csp-tx" id="castSelWho"></div>
      <div class="csp-row">
        <label>算什么 <select id="castAnnKind">
          <option>对白</option><option>OS</option><option>演员录制</option></select></label>
        <label>角色 <input id="castAnnRole" list="castRoleList" placeholder="未定（可手输）"></label>
        <button class="btn btn-primary" id="castAnnAdd">就标这一段</button>
      </div>
      <div class="csp-hint" id="castSelHint">双击整句默认标整句；只想标半句，先拖选那几个字再双击。</div>
    </div>
  </div>
</section>
<datalist id="castRoleList"></datalist>
<section id="pane-files" class="pane">
  <div class="pane-head">项目文件（只列原稿，顺序即生成顺序；原文被拆成多份时把每一份都加进来，按统一风格处理，不用重复选基调）</div>
  <ul class="file-list" id="fileList"></ul>
  <div class="add-file"><button id="addFileBtn">＋ 打开新文件（可多选，加入原稿）</button></div>
  <div class="pane-head em" style="margin-top:0">★ 主文稿决定全书基调与成品；切到主文稿后再生成，即按新主文稿重算。删除只从项目里去掉，原文件不动；至少要保留一份。</div>
</section>
<section id="pane-tone" class="pane">
  <div class="pane-head">风格基调编辑：顺序是「作品类型 → 作品风格（自动归属）→ 整体基调（全书气质）→ 音乐风格（自己选）」。
    每一章的基调不在这里定：模型读正文时逐章判断，评审页那一章开头可单独改。
    导入时先选，之后可随时回来改。选择写进项目「风格基调.json」（带原稿哈希与行号基准）。</div>
  <div class="tone-note">
    选择写进<b>当前项目的 风格基调.json</b>（带原稿内容哈希与行号基准），样章数量一并保存；
    没选原稿时退回程序所在目录的 <code>我的基调选择.json</code>。<br>
    桌面版<b>已带生成引擎</b>，生成类步骤在后台跑、进度见状态栏；这里保存的只是选择，不会当场重算全书。
  </div>
  <div class="tone-grid">
    <label class="full">书名<input id="tnBook" type="text" placeholder="《书名》"></label>
    <label>频道<select id="tnCh"></select></label>
    <label>作品类型<select id="tnCat"></select></label>
    <label class="full">作品风格（按作品类型自动归属；想改就改，改成「跟随类型」即回到自动）
      <select id="tnClass"></select></label>
    <div class="full tone-hint" id="tnClassHint"></div>
    <label>整体基调（主）<select id="tnTone"></select></label>
    <label>整体基调（次，可不选）<select id="tnTone2"></select></label>
    <div class="full tone-hint">整体基调说的是<b>整本书</b>的气质，不是某一段的氛围。
      它用来推默认音乐风格，也是模型判不出某章基调时的兜底；逐章的味道仍由模型读正文给。</div>
    <div class="full tone-hint">章节基调不在这里选：模型通读正文时<b>逐章判断</b>，评审页那一章开头可单独改。这里定的是<b>全书</b>的气质，不代替某一章的味道。</div>
    <label>音乐风格（主）<select id="tnSt1"></select></label>
    <label>音乐风格（次选 1，可不选）<select id="tnSt2"></select></label>
    <label>音乐风格（次选 2，可不选）<select id="tnSt3"></select></label>
    <div class="full tone-hint" id="tnStyleAuto"></div>
    <label>制作精度<select id="tnGrade" title="决定场景搭建、音乐首数、音效条数与音效组合的规模；不影响「什么味」"></select></label>
    <label>样章数量<select id="tnSample">
      <option value="1">第一章</option><option value="3">头三章</option>
    </select></label>
    <div class="full tone-grade-hint" id="tnGradeHint"></div>
    <label class="full">补充说明<textarea id="tnNote" rows="2" placeholder="例如：少用凯旋式铜管、偏冷、参考曲目…"
      style="width:100%;margin-top:6px;padding:8px 10px;font-size:14px;border:1px solid #dedbd6;
             border-radius:4px;font-family:inherit;line-height:1.8;resize:vertical"></textarea></label>
  </div>
  <div class="tone-btns">
    <button class="primary" id="tnSave">保存这次选择</button>
    <button id="tnSkip">跳过，按书名自动匹配</button>
    <button class="ghost" id="tnClose">关闭</button>
  </div>
  <div class="tone-stat" id="tnStat"></div>
</section>
<section id="pane-manual" class="pane">
  <div class="manual" id="manualBox"></div>
</section>
</main>
</div>
</div>
"""

FOOTER = """<footer class="statusbar">
  <span id="stat">就绪</span>
  <button class="job-restore" id="jobRestore" hidden></button>
  <span class="sp"></span>
  <span class="proj-path" id="projPath" title="项目目录（过程材料都在这里）"></span>
  <span id="chapinfo"></span>
  <span id="progress"></span>
  <span id="buildtag" class="buildtag"
        title="页面版本指纹：改动页面会变；和 版本.json 对不上就是旧版"></span>
</footer>
<div class="modal" id="aboutModal" hidden>
  <div class="modal-card about-card" role="dialog" aria-modal="true"
       aria-label="关于本应用" title="点任意处关闭">
    <img class="about-logo" src="__ABOUT_ICON__" alt="米稿">
    <div class="about-name">米稿</div>
    <div class="about-sub">有声书文稿AI处理工具</div>
    <div class="about-meta">
      <img class="about-studio lg-l" src="__STUDIO_MARK_DARK__" alt="米糕声音坊">
      <img class="about-studio lg-d" src="__STUDIO_MARK_LIGHT__" alt="">
      <div class="about-rows">
        <div><span class="k">出品</span><a href="https://michaeljeancn.github.io" id="aboutStudioLink">米糕声音坊</a></div>
        <div><span class="k">版本</span><span id="aboutVersion">__APP_VERSION__</span></div>
        <div><span class="k">构建</span><span class="mono" id="aboutBuild">—</span></div>
        <div><span class="k">版权</span><span>© 2026 米糕声音坊</span></div>
      </div>
    </div>
  </div>
</div>
<div class="modal" id="quotaModal" hidden>
  <div class="modal-card proj-card" role="dialog" aria-modal="true" aria-label="米稿专用 Key 额度">
    <div class="about-name">米稿专用测试 Key 额度已经用完</div>
    <div class="about-sub">米稿专用测试Key额度已经用完，请联系厂商更换。</div>
    <div class="flow-btns"><button class="pri" id="quotaClose">知道了</button></div>
  </div>
</div>
<div class="modal" id="updateModal" hidden>
  <div class="modal-card proj-card" role="dialog" aria-modal="true" aria-label="检查更新">
    <div class="about-name" id="updTitle">检查更新</div>
    <div class="about-sub" id="updDesc"></div>
    <div class="upd-notes" id="updNotes" hidden></div>
    <div class="flow-btns">
      <button class="pri" id="updGo" hidden>打开下载页</button>
      <button id="updClose">关闭</button>
    </div>
  </div>
</div>
<div class="modal" id="rvModal" hidden>
  <div class="modal-card rv-card" role="dialog" aria-modal="true" aria-label="这一条的评审">
    <div class="rv-head">
      <span class="rv-line" id="rvLine">—</span>
      <span class="rv-nav">
        <button id="rvPrev" title="上一条（←）">上一条</button>
        <span class="rv-pos" id="rvPos">—</span>
        <button id="rvNext" title="下一条（→）">下一条</button>
      </span>
      <button class="rv-x" id="rvClose" title="收起（Esc）">×</button>
    </div>
    <div class="rv-body" id="rvBody"></div>
    <div class="rv-foot">
      <button id="rvBack">保留</button>
      <button class="rv-ok" id="rvKeepNext">确定</button>
    </div>
  </div>
</div>
<div class="modal" id="newModal" hidden>
  <div class="modal-card new-card" role="dialog" aria-modal="true" aria-label="手工新增建议">
    <div class="rv-head">
      <span class="rv-line" id="nmTitle">手工新增建议</span>
      <button class="rv-x" id="nmClose" title="关闭（Esc）">×</button>
    </div>
    <div class="nm-body">
      <div class="nm-row"><label for="nmKind">建议类型</label>
        <select id="nmKind"></select></div>
      <div class="nm-row"><label for="nmText">描述</label>
        <textarea id="nmText" rows="3" placeholder="例如：低沉的弦乐铺底，压住这一段的情绪"></textarea></div>
      <div class="nm-hint">这一行原本没有建议也能建。写「（音乐止）」可以标一段音乐的结束；
        描述自带「（xx）：」前缀时不会重复添加。新建的建议会随「确认修改完毕」写进交付稿，
        也可以点样章里这条建议右上角的 × 移除。</div>
      <div class="nm-err" id="nmErr" hidden></div>
    </div>
    <div class="rv-foot">
      <button id="nmRemove" hidden>移除这条新增</button>
      <button id="nmCancel">取消</button>
      <button class="rv-ok" id="nmSave">添加这条建议</button>
    </div>
  </div>
</div>
<div class="modal" id="jobModal" hidden>
  <div class="modal-card job-card" role="dialog" aria-modal="true" aria-label="正在生成">
    <div class="job-t" id="jobTitle">正在生成</div>
    <div class="job-d" id="jobDesc"></div>
    <div class="job-sum" id="jobSum"></div>
    <div class="job-bar"><i id="jobBar"></i></div>
    <div class="job-line"><span id="jobStage">准备中…</span><span id="jobTime"></span><span id="jobPct"></span></div>
    <pre class="job-log" id="jobLog" hidden></pre>
    <div class="job-btns">
      <button class="btn btn-outline" id="jobLogToggle">看日志</button>
      <button class="btn btn-outline" id="jobBg">放到后台</button>
      <button class="btn btn-outline" id="jobReveal" hidden>打开所在文件夹</button>
      <button class="btn btn-primary" id="jobReport" hidden>报告问题</button>
    </div>
    <div class="job-wait" id="jobWait"></div>
  </div>
</div>
<div class="modal" id="fbModal" hidden>
  <div class="modal-card fb-card" role="dialog" aria-modal="true" aria-label="报告问题">
    <div class="fb-t">报告问题</div>
    <div class="fb-d">下面这段会自动带上<b>出错信息</b>和<b>运行环境</b>，不含书名、正文和文件路径。
      你可以在最上面补一句当时在做什么，然后选一种方式发给我。</div>
    <div class="fb-err" id="fbErr" hidden>
      <div class="fb-err-h">这次会带上 <b id="fbErrN">0</b> 条出错记录（已脱敏：不含书名、正文、路径）</div>
      <div class="fb-err-b" id="fbErrB"></div>
    </div>
    <div class="fb-env" id="fbEnv"></div>
    <textarea id="fbText" spellcheck="false" aria-label="反馈内容（可编辑）"></textarea>
    <div class="fb-btns">
      <button class="btn btn-primary" id="fbIssue">用 GitHub 提交</button>
      <button class="btn btn-outline" id="fbMail">用邮件发送</button>
      <button class="btn btn-outline" id="fbCopy">复制</button>
      <button class="btn btn-outline" id="fbSave">存成文件</button>
      <button class="btn btn-outline" id="fbClose">关闭</button>
    </div>
    <div class="fb-hint" id="fbHint"></div>
  </div>
</div>
<div class="modal" id="projModal" hidden>
  <div class="modal-card proj-card" role="dialog" aria-modal="true" aria-label="项目设置">
    <div class="about-name">项目设置</div>
    <div class="about-sub">原稿是项目主体；成品放原稿同级文件夹</div>
    <div class="proj-grid">
      <div class="k">项目名</div><input id="pmName" type="text" placeholder="默认取原稿名，可改">
      <div class="k">原稿</div><div class="v" id="pmSource">—</div>
      <div class="k">项目目录</div><div class="v" id="pmDir">—</div>
      <div class="k">成品目录</div><div class="v" id="pmOut">—</div>
      <div class="k">项目 ID</div><div class="v" id="pmId">—</div>
      <div class="k">内容哈希</div><div class="v" id="pmSha">—</div>
      <div class="k">行号基准</div><div class="v" id="pmLine">—</div>
      <div class="k">当前阶段</div><div class="v" id="pmStage">—</div>
      <div class="k">样章数量</div>
      <select id="pmSample"><option value="1">第一章</option><option value="3">头三章</option></select>
      <div class="k">成品文件名</div><input id="pmOutName" type="text">
    </div>
    <div class="flow-btns">
      <button class="pri" id="pmSave">保存设置</button>
      <button id="pmReveal">在资源管理器中显示</button>
      <button id="pmClose">关闭</button>
    </div>
    <div class="tone-stat" id="pmStat"></div>
  </div>
</div>
<div class="modal" id="setModal" hidden>
  <div class="modal-card proj-card" role="dialog" aria-modal="true" aria-label="设置">
    <div class="about-name">设置</div>
    <div class="about-sub">读入书稿时会先看你有没有填 API Key：有就让你选云端大模型还是本地 4B，选一次可以记住；没填就直接用本地 4B。</div>
    <div class="proj-grid">
      <div class="k" id="lbMode">判断模型</div>
      <select id="stMode">
        <option value="ask">用户选择（每次读入书稿时问）</option>
        <option value="remote">云端大模型（更准，需要 API Key）</option>
        <option value="local">本地小模型 4B（准确率会下降）</option>
      </select>
      <div id="cloudBox" class="set-block">
        <div class="k">厂商</div>
        <select id="stProvider"></select>
        <div class="k"></div>
        <div class="set-guide" id="stKeyGuide"></div>
        <div id="migaoCardBox" class="set-block">
          <div class="k" id="lbCard">米稿卡密</div>
          <input id="stCard" class="set-short" type="password" autocomplete="off" spellcheck="false" placeholder="MG-AB12-CD34">
          <div class="k"></div>
          <p class="set-hint">卡密用于区分用户与额度，只发额度服务器，不发大模型；不填则不显示剩余额度。</p>
          <p class="set-hint">额度按书稿总字数扣一次：同一本书重跑、重判、改演员都不会再扣；原文变长只补差额。</p>
          <div class="k"></div>
          <div><button class="set-lnk" id="stClearCard" type="button">删除已保存的卡密</button></div>
        </div>
        <div class="k" id="lbKey">API Key</div>
        <input id="stKey" class="set-short" type="password" autocomplete="off" spellcheck="false" placeholder="粘贴申请到的 Key；留空＝不改">
        <div class="k"></div>
        <div><button class="set-lnk" id="stClearKey" type="button">删除已保存的 Key</button></div>
        <div class="k" id="lbTimeout">超时（秒）</div>
        <select id="stTimeout" class="set-short">
          <option value="30">30 秒（快）</option>
          <option value="60">60 秒（推荐）</option>
          <option value="120">120 秒（慢，长章稳妥）</option>
          <option value="300">300 秒（很慢，网络差时）</option>
        </select>
        <div id="stCustomBox" class="set-block" hidden>
          <div class="k" id="lbEndpoint">云端地址</div>
          <input id="stEndpoint" type="text" spellcheck="false" placeholder="https://…/v1">
          <div class="k" id="lbRModel">模型名</div>
          <input id="stRModel" type="text" spellcheck="false" placeholder="模型 id">
        </div>
      </div>
      <div id="localBox" class="set-block" hidden>
        <div class="k" id="lbModel">本地模型</div>
        <div class="model-pick">
          <input id="stModel" type="text" spellcheck="false" placeholder="留空＝用随包推荐的 Qwen3.5-4B">
          <button id="stModelPick" type="button">浏览…</button>
        </div>
        <div class="k"></div>
        <p class="set-hint">默认会连同推荐的 Qwen3.5-4B 一起装好，不用你操心。不想用它时，点「浏览」指定其他 .gguf 模型。</p>
      </div>
      <div class="k">分析方式</div>
      <select id="stNarrow">
        <option value="1">逐行选词（快，推荐）</option>
        <option value="0">多字段 JSON（慢、吃内存）</option>
      </select>
    </div>
    <div class="mdl-box" id="mdlBox">
      <div class="mdl-title">本地模型（Qwen3.5-4B · 约 2.7 GB）· 准确率低于云端，仅供明确不想用大模型时</div>
      <div class="mdl-status" id="mdlStatus">正在检测是否已安装…</div>
      <div class="mdl-src">
        <label><input type="radio" name="mdlSrc" value="mirror" checked> 国内代理（推荐，快）</label>
        <label><input type="radio" name="mdlSrc" value="official"> 官方源（HuggingFace）</label>
      </div>
      <button id="mdlDownload">下载并安装</button>
      <div class="mdl-bar" id="mdlBarWrap" hidden><i id="mdlBarFill"></i></div>
      <div class="mdl-log" id="mdlLog" hidden></div>
    </div>
    <div class="set-errbar" id="stErrBar" hidden>
      <span id="stErrMsg"></span>
      <button id="stErrOk" type="button">知道了</button>
    </div>
    <div class="flow-btns">
      <button class="pri" id="stSave">保存</button>
      <button id="stClose">关闭</button>
    </div>
    <div class="tone-stat" id="stStat"></div>
    <div class="set-note">Key 只有这台电脑能解开（Windows 本机加密），换机器要重新填。<br>
      设置文件：<span id="stPath">%APPDATA%\\米糕声音坊\\文稿工作台\\设置.json</span></div>
  </div>
<div class="modal" id="firstRunModal" hidden>
  <div class="modal-card fr-card" role="dialog" aria-modal="true" aria-label="首次设置">
    <h3>先选一种判断方式</h3>
    <p>填 API Key 用云端大模型，能读懂上下文，角色、对白、音效判得更准。
       只有你明确不想用大模型时，才选本地 4B——准确率会下降。以后随时能在「设置」里改。</p>
    <div class="fr-btns">
      <button class="btn btn-primary" id="frKeyBtn">去设置 · 填 API Key（推荐）</button>
      <button class="btn btn-outline" id="frLocalBtn">不用大模型，改本地 4B（准确率会下降）</button>
      <button class="fr-skip" id="frSkipBtn" type="button">以后再说</button>
    </div>
  </div>
</div>
<div class="modal" id="engineModal" hidden>
  <div class="modal-card fr-card" role="dialog" aria-modal="true" aria-label="选择判断模型">
    <h3>这本书用哪种模型判断？</h3>
    <p id="engTip">检测到已填 API Key。云端大模型能读懂上下文，判得更准；本地 4B 快一些，但准确率会下降。</p>
    <div class="fr-btns">
      <button class="btn btn-primary" id="engCloudBtn">云端大模型（更准）</button>
      <button class="btn btn-outline" id="engLocalBtn">本地 4B（准确率会下降）</button>
    </div>
    <label class="eng-remember"><input type="checkbox" id="engRemember"> 记住这个选择，以后不再问</label>
  </div>
</div>

</div>
"""

JS = """
// ===== 桌面壳交互 =====
(function(){
  var NATIVE = !!(window.zero && typeof window.zero.invoke==='function');
  function native(cmd,payload){
    if(!NATIVE) return Promise.reject(new Error('no-native'));
    return window.zero.invoke(cmd,payload||{}).catch(function(err){
      // 桥接命令失败常常就是「点了没反应」的真因，留痕给「报告问题」用。
      // 轮询类调用会反复失败，pushErr 内部按命令做了去重。
      if(typeof pushErr==='function')pushErr('bridge',cmd+'：'+((err&&err.message)||err));
      throw err;
    });
  }
  var ENGINE_STEPS = __ENGINE_STEPS__;
  var TEXT_RULE = __TEXT_RULE__;
  var QUOTA_PUBLIC = __QUOTA_PUBLIC__;
  var SCHEMA = 'migao.project/1';
  var BS = String.fromCharCode(92);
  function pjoin(a,b){
    a=String(a||''); b=String(b||'');
    while(a.length&&(a.slice(-1)===BS||a.slice(-1)==='/'))a=a.slice(0,-1);
    while(b.length&&(b.charAt(0)===BS||b.charAt(0)==='/'))b=b.slice(1);
    return a+BS+b;
  }
  function esc(s){
    return String(s==null?'':s).replace(/[&<>"']/g,function(c){
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
    });
  }
  // 素材搜索地址（彩色块里、评审框里都可能出现）统一交给壳的 ShellExecuteW 出口，
  // 不走 WebView 的编译期外链导航策略；捕获阶段截断，免得点链接顺带弹出处置卡。
  document.addEventListener('click',function(e){
    var t=e.target;
    if(!t||!t.closest)return;
    var a=t.closest('a.matlink,a.matlink2');
    if(!a)return;
    var u=a.getAttribute('href')||'';
    if(!u)return;
    e.preventDefault();e.stopPropagation();
    openUrl(u).catch(function(){try{window.open(u,'_blank');}catch(err){}});
  },true);
  // 只取文件名主干：反斜杠用 fromCharCode 取，避免在 Python 模板串里转义
  function stemOf(p){
    var s=String(p||''),i=Math.max(s.lastIndexOf('/'),s.lastIndexOf(String.fromCharCode(92)));
    if(i>=0)s=s.slice(i+1);
    return s.replace(/[.][A-Za-z0-9]+$/,'');
  }
  function stat(t,c){
    var s=document.getElementById('stat');
    if(s){s.textContent=t;s.style.color=c||'var(--ink-60)';}
  }
  function nowSec(){return Math.floor(Date.now()/1000);}
  function primarySource(){
    if(PROJ&&PROJ.sources&&PROJ.sources.length){
      var i=(PROJ.primary|0)%PROJ.sources.length;
      return PROJ.sources[i]||PROJ.sources[0];
    }
    return null;
  }
  // 原稿记录自愈。早先「兼容单 source 老项目」那段分支把整个 source 对象当成路径塞进 path，
  // 于是 path 是对象、stem 是 "[object Object]"、sha256 是空 —— 引擎侧 os.path.exists 收到
  // dict 直接 TypeError，用户看到的就是「这一步没跑完」。这里理平，坏数据不再往下传。
  function fixSources(p){
    var src0=Array.isArray(p.sources)?p.sources:[],fixed=false;
    function flat(s){
      if(!s||typeof s!=='object')return null;
      var inner=(s.path&&typeof s.path==='object')?s.path:null;
      var path=(typeof s.path==='string'&&s.path)?s.path:((inner&&typeof inner.path==='string')?inner.path:'');
      if(!path)return null;
      var o={},k;
      if(inner){for(k in inner)o[k]=inner[k];fixed=true;}
      for(k in s){if(k!=='path')o[k]=s[k];}
      o.path=path;
      if(typeof o.stem!=='string'||!o.stem||o.stem==='[object Object]'){o.stem=stemOf(path);fixed=true;}
      if(!o.sha256){o.sha256=(inner&&inner.sha256)||p.source_sha256||'';fixed=true;}
      if(!o.line_base||typeof o.line_base!=='object'){o.line_base=p.line_base||{};fixed=true;}
      return o;
    }
    var list=src0.map(flat).filter(function(x){return !!x;});
    if(list.length!==src0.length)fixed=true;
    if(!list.length&&p.source){
      var one=flat((typeof p.source==='string')?{path:p.source,sha256:p.source_sha256||''}:p.source);
      if(one){list=[one];fixed=true;}
    }
    return {list:list,fixed:fixed};
  }
  function attach(o){
    var x={},k;for(k in o)x[k]=o[k];
    var ps=primarySource();
    if(PROJ){x.project_id=PROJ.id;
      if(ps){x.source=ps.path;x.source_sha256=ps.sha256;x.line_base=ps.line_base;}}
    return x;
  }
  function projFile(p){return pjoin(PROJ.project_dir,p);}
  function writeJson(path,obj){
    return native('migao.fs.writeText',{path:path,text:JSON.stringify(obj,null,2)});
  }
  // 桥接层单次结果上限 1MB；角色判定.json 可达数 MB，读失败时自动改分片。
  function readJson(path){
    return native('migao.fs.readText',{path:path}).then(function(r){
      if(!r||!r.ok)throw new Error('read-failed');
      return JSON.parse(r.text);
    }).catch(function(){return readJsonChunked(path);});
  }
  function readJsonChunked(path){
    var buf='',at=0,n=0;
    function next(){
      if(++n>256)throw new Error('too-many-chunks');
      return native('migao.fs.readTextChunk',{path:path,offset:String(at)}).then(function(r){
        if(!r||!r.ok)throw new Error('read-failed');
        buf+=r.text||'';
        if(r.done)return JSON.parse(buf);
        at=r.next;
        return next();
      });
    }
    return next();
  }
  function ensureDir(path){return native('migao.fs.ensureDir',{path:path});}

  var PROJ=null,PROJ_PATH='',APPDATA=null,RECENT=[],FOCUS_STEP='',QUOTA_INFO={};
  // 本项目评审数据：ready=已载入本项目自己的数据；stale=有数据但不是这份原稿算的
  var REVIEW={ready:false,count:0,meta:null,sample:null,path:'',stale:false};
  // 书名只取文件名第一段，不把「_完整改稿_对白标注.docx」这类工程后缀显示给用户
  var rawBook=(META.book||'').replace(/\\.[A-Za-z0-9]+$/,'');
  var bookName=rawBook.split('_')[0]||rawBook;

  // 手册里只展示占位示例路径，绝不把当前项目的真实书名/路径画给别人看
  // （软件会大量分发，手册截图里带真实书名=泄露；真实路径仍可从「资源管理器中显示」打开）。
  function demoDocPath(){return '［原稿文件夹］'+BS+'［文稿名］.docx';}
  function demoFilePath(f){return demoDocPath()+'.文稿工作台'+BS+f;}
  // ===== 工作流程（目标七步；状态来自真实落盘文件，不假装已生成）=====
  var FLOW_STEPS=[
    {k:'source',n:'选择原稿',d:'选 txt / md / docx / doc / odt 原稿。项目 ID 由「路径 + 内容哈希」生成，原稿改了就是新项目。',file:null,cmd:null},
    {k:'identify',n:'基础识别、分章节、是否有角色分配表',d:'引擎已支持 txt/md/docx/doc/odt 读取、章节切分与两种角色表布局识别；识别报告存进项目目录。',file:'识别报告.json',cmd:'identify'},
    {k:'toned',n:'选类型 / 整体基调 / 音乐风格 / 制作精度',d:'作品风格由类型自动归属，可手动改；音乐风格留空就按整体基调推。不选就是通用基调；随时可以回来改。制作精度（简配／中配／精配／完整版）与样章数量也在这页定。',file:'风格基调.json',cmd:'tone'},
    {k:'cast',n:'角色确认（谁是谁）',d:'从正文里认人，同一个人的几种叫法并成一个人。认不准的会摆出来等你看证据。',file:'角色判定.json',cmd:'cast'},
    {k:'sample',n:'出样章（音效与音乐）',d:'角色与对白定下来之后，再按基调出样章的音效与音乐。',file:'样章评审.html',cmd:'sample'},
    {k:'reviewed',n:'样章音效检查（逐条改）',d:'生成后评审数据落在 评审 / 评审数据.json（带原稿哈希），打开本项目自动读取；处置写到 评审 / 我的处置.json。',file:'我的处置.json',cmd:'review'},
    {k:'delivered',n:'生成全书音效与音乐推荐（成品）',d:'成品放原稿同级文件夹；逐行推荐表只留项目内部，随时准备给后续 Reaper / VST3 调用。',file:'成品',cmd:'deliver'},
    {k:'rebuild',n:'回退重改与版本关联',d:'不满意就回来改基调、改评审再生成。所有过程文档都带 project_id / source_sha256 / line_base，保证还能读回来继续改。',file:null,cmd:'rebuild'}
  ];
  // 流程卡上的按钮 → 由程序直接执行的作业（不再给命令）
  var STEPRUN={identify:'analyze',cast:'cast',sample:'review',reviewed:'review',delivered:'deliver'};
  var STEPRUN_LABEL={analyze:'开始样章分析',cast:'判全书角色',review:'生成样章评审',deliver:'生成全书成品'};
  function commandFor(key, src){
    if(!PROJ)return '（先用「文件 → 新建项目…」选一份原稿）';
    if(key==='rebuild')return '改完基调与评审后，重跑第 4、6 步命令；项目 ID 不变，产物登记会更新。';
    var ps=src||primarySource();
    if(!ps)return '（还没选主文稿）';
    var t=ENGINE_STEPS[key]||'';
    t=t.replace('<原稿>',ps.path).replace('<书名>',PROJ.name);
    // 命令模板里写的是「精配」：换成项目实际选的档位，免得用户改了精度、命令却还是精配
    t=t.replace('--grade 精配','--grade '+gradeShort((PROJ&&PROJ.grade)||gradeDefault()));
    if(key==='reviewed'){
      // 评审数据必须落进本项目：桌面打开项目时只认 评审/评审数据.json
      // 建议文档也指到项目目录，命令里不留 <占位符>——复制就能跑
      var md=pjoin(PROJ.project_dir,'建议文档.md');
      t=(ENGINE_STEPS.review||'python review_harness.py --script <原稿>')
        .replace('<原稿>',ps.path).replace('<建议文档.md>',md);
      var sc=(PROJ.settings&&PROJ.settings.sample_chapters)||1;
      return t+' --tone auto'
        +' --chapters '+sc
        +' --out "'+pjoin(projFile('评审'),'样章评审.html')+'"'
        +' --data-out "'+pjoin(projFile('评审'),'评审数据.json')+'"';
    }
    if(key==='deliver')t+=' --out '+pjoin(PROJ.output_dir,
      (PROJ.settings&&PROJ.settings.output_name)||(PROJ.name+'.docx'));
    if(key==='sample')t+=' --out '+pjoin(projFile('评审'),'样章评审.html');
    return t;
  }
  function copyText(t){
    try{
      if(navigator.clipboard&&navigator.clipboard.writeText){
        return navigator.clipboard.writeText(t).then(function(){stat('命令已复制','var(--ok)');},
          function(){stat('复制失败，请手动选中命令框文字','var(--warn)');});
      }
    }catch(e){}
    var ta=document.createElement('textarea');ta.value=t;
    ta.style.position='fixed';ta.style.opacity='0';document.body.appendChild(ta);ta.select();
    try{document.execCommand('copy');stat('命令已复制','var(--ok)');}
    catch(e){stat('复制失败，请手动选中命令框文字','var(--warn)');}
    document.body.removeChild(ta);return Promise.resolve();
  }
  function reveal(path){
    if(!NATIVE){stat('打开目录需要桌面应用','var(--warn)');return;}
    native('native-sdk.os.revealPath',{path:path}).catch(function(){
      stat('打不开目录：'+path,'var(--warn)');
    });
  }
  function registerArtifact(key){
    if(!PROJ){stat('先新建项目，才能登记产物','var(--warn)');return;}
    native('native-sdk.dialog.openFile',{title:'登记已有产物：'+key,allowMultiple:false}).then(function(files){
      var p=files&&files[0];if(!p)return;
      var idxPath=projFile('产物登记.json');
      return readJson(idxPath).catch(function(){return {};}).then(function(idx){
        idx[key]=attach({key:key,path:p,kind:key,registered_at:nowSec()});
        return writeJson(idxPath,idx);
      }).then(function(){
        PROJ.files=PROJ.files||{};PROJ.files[key]=p;
        return writeProjectFile();
      }).then(function(){stat('已登记产物 → '+p,'var(--ok)');renderFlow();});
    }).catch(function(e){stat('登记失败：'+((e&&e.message)||e),'var(--warn)');});
  }
  // ===== 生成：由程序自己跑完，用户只填信息、点按钮 =====
  // 桌面壳 spawn 打包在 exe 同级的引擎（engine/python + engine/app），页面轮询状态文件显示进度。
  // 页面上**不出现任何命令**：让用户去终端跑代码＝这个流程没做完。
  var JOBDEF={
    review:{t:'正在生成样章评审',
      d:'按你刚保存的风格与基调铺音乐与音效。跑完自动载入评审页，不用回来点按钮。'},
    deliver:{t:'正在生成全书成品',
      d:'按你确认过的处置重算全书，成品「<书名>_画本_音效标注.docx」放到源文本同一级文件夹。'},
    analyze:{t:'正在分析样章',
      d:'只读你选的前几章：分章节、标音效点。全书留到出稿时一次读完，现在不重复烧算力。'},
    render:{t:'正在同步到文稿',
      d:'按你在角色表里的修改，更新画本、角色表、音效标注和录制清单；对白归属的其他内容不动。'},
    cast:{t:'正在标注角色与对白',
      d:'规则先写确定的，模型给预选；建工程后就后台开跑，状态栏「查看进度」随时能看。'
        +'画本与角色表放到原稿同级，剩下的到「角色确认」和「样章对白检查」里改。'}
  };
  var JOB={step:'',token:'',status:'',log:'',timer:null,busy:false,bg:false,
           silent:false,last:null};
  // ===== 生成锁：生成窗口弹出/进行期间，锁住确认类控件 + 隐藏评审区 =====
  // 防止用户没反应过来多点几次「确认修改完毕／全部保留」，或在评审区误触。
  // 原生菜单对应项（保留 / 生成*）在 onNativeMenu 里被拦截；评审区强制切到
  // 「项目文件」并禁止切回，直到生成结束解锁。
  var GEN_LOCK=false;
  function setGenLock(on){
    GEN_LOCK=!!on;
    var keep=document.getElementById('tbKeep'),conf=document.getElementById('tbConfirm');
    if(keep)keep.disabled=GEN_LOCK;
    if(conf)conf.disabled=GEN_LOCK;
    var rnav=document.querySelector('.nav[data-pane="review"]');
    if(rnav)rnav.classList.toggle('gen-locked',GEN_LOCK);
    if(GEN_LOCK){
      if(currentPane()!=='files')showPane('files');
      stat('正在生成，评审区已锁定；完成后会自动解锁','var(--ink-60)');
    }
  }
  function currentPane(){
    var s=document.querySelector('main.content > section.pane.active');
    return s?String(s.id||'').replace('pane-',''):'';
  }
  function toneLabel(group,key){
    var a=(typeof TONEOPTS!=='undefined'&&TONEOPTS&&TONEOPTS[group])||[];
    for(var i=0;i<a.length;i++){if(String(a[i].k)===String(key))return a[i].label;}
    return String(key||'');
  }
  function toneSummary(){
    if(!PROJ)return Promise.resolve('');
    return readJson(toneFilePath()).then(function(o){
      if(!o||typeof o!=='object')return '（这一页还没存过风格基调）';
      var p=[],ss=(o.styles||[]).filter(Boolean);
      if(o.channel)p.push(toneLabel('channels',o.channel));
      if(o.category)p.push(toneLabel('categories',o.category));
      if(ss.length)p.push(ss.map(function(k){return toneLabel('styles',k);}).join(' / '));
      if(o.grade)p.push('精度 '+gradeShort(o.grade));
      if(o.skip)p.push('按书名自动匹配');
      p.push('样章 '+(o.sample_chapters||1)+' 章');
      return p.join(' · ');
    }).catch(function(){return '（风格基调.json 没读到，点「打开项目文件夹」看一眼）';});
  }
  // ----- 生成作业：跑起来 → 轮询状态文件 → 跑完自动进下一步 -----
  function jobEl(id){return document.getElementById(id);}
  // 放到后台后，状态栏留一个常驻入口：进度窗关了也能随时调回来。
  // kind: 'running'(生成中) / 'done'(已完成) / 'error'(出错)；null=隐藏。
  function setJobRestore(kind,text){
    var b=jobEl('jobRestore');if(!b)return;
    if(!kind){b.hidden=true;b.onclick=null;return;}
    b.hidden=false;b.textContent=text||'';
    b.className='job-restore'+(kind==='done'?' is-done':(kind==='error'?' is-error':''));
    b.onclick=function(){
      var m=jobEl('jobModal');if(m)m.hidden=false;
      if(kind!=='running')setJobRestore(null); // 已结束：看过就不再占状态栏
    };
  }
  // 「视图 → 显示后台运行进度」的统一入口：把进度窗调回来。
  // 本页有作业记录（在跑或刚结束）就直接显示；页面刷新过则 resumeJob 从状态文件恢复；
  // 都没有才明确提示，不让用户对着空窗猜。
  function showJobProgress(){
    var m=jobEl('jobModal');if(!m)return;
    if(JOB.step){
      // 按当前作业重设标题并画出最近状态：用户要看到「现在在做哪一步」，
      // 不是上一次遗留的标题或空白窗口。
      openJobModal(JOB.step);
      if(JOB.last)paintJob(JOB.last);
      m.hidden=false;JOB.bg=false;setJobRestore(null);
      if(!JOB.busy)stat('这是上一次生成的结果','var(--ink-60)');
      return;
    }
    // resumeJob 是异步读状态文件；「没有作业」的提示必须由它在流程真正走完后回调，
    // 不能在这里同步判断 JOB.busy——那样会在恢复成功前就误报「没有生成」。
    resumeJob(function(){stat('当前没有正在进行的生成','var(--ink-60)');});
  }
  function stopJobPoll(){if(JOB.timer){clearInterval(JOB.timer);JOB.timer=null;}}
  function setJobPct(p){
    var b=jobEl('jobBar');if(b)b.style.width=Math.max(2,Math.min(100,p||0))+'%';
    var t=jobEl('jobPct');if(t)t.textContent=(p?Math.round(p)+'%':'');
  }
  function openJobModal(step){
    var d=JOBDEF[step]||{},m=jobEl('jobModal');if(!m)return;
    jobEl('jobTitle').textContent=d.t||'正在生成';
    jobEl('jobDesc').textContent=d.d||'';
    jobEl('jobSum').textContent=PROJ?PROJ.name:'';
    jobEl('jobStage').textContent='准备中…';
    jobEl('jobWait').textContent='';
    jobEl('jobLog').textContent='';jobEl('jobLog').hidden=true;
    jobEl('jobLogToggle').textContent='看日志';
    jobEl('jobBg').textContent='放到后台';
    jobEl('jobBg').hidden=false;
    jobEl('jobReveal').hidden=true;
    jobEl('jobReport').hidden=true;
    setJobPct(2);
    JOB.bg=false;m.hidden=false;
  }
  function paintJob(s){
    setJobPct(s.pct||0);
    jobEl('jobStage').textContent=s.stage||'生成中…';
    jobEl('jobWait').textContent=s.detail||'';
    if(s.log)jobEl('jobLog').textContent=s.log;
    // 已用时长要走起来：整本书要跑几分钟，进度条在某个阶段会到顶，
    // 如果连秒数都不动，看着就像卡死了。
    jobEl('jobTime').textContent=fmtElapsed(s.elapsed);
  }
  function fmtElapsed(sec){
    if(sec==null||isNaN(sec))return '';
    sec=Math.max(0,Math.floor(sec));
    var m=Math.floor(sec/60),r=sec%60;
    return '已用 '+(m?(m+' 分 '):'')+r+' 秒';
  }
  function fmtNum(n){
    var v=Number(n);
    if(!isFinite(v))return '0';
    try{return v.toLocaleString('zh-CN');}catch(e){return String(v);}
  }
  // ===== 角色标注「建工程即跑」：走统一进度表，静默后台跑 =====
  // 它跟基调无关，建完工程就启动。不弹窗、不锁基调页，但写状态文件，
  // 状态栏「查看进度」随时能看到实时进度与日志；跑完若基调已存，
  // 同一个进度窗口接着出样章评审，全程知道在哪一步。
  function startCastEarly(){
    if(!PROJ||!NATIVE||JOB.busy)return Promise.resolve(false);
    return runJob('cast',{silent:true});
  }
  // 启动一次生成。opts.silent=true：静默后台、不弹窗不锁页，但记进进度表；
  // opts.quiet=true：不弹窗但仍占用前台进度（保留旧调用语义）。
  function runJob(step,opts){
    opts=opts||{};
    if(!PROJ){stat('先新建项目，选一份原稿','var(--warn)');return Promise.resolve(false);}
    if(!NATIVE){stat('自动生成需要桌面版；浏览器预览没有引擎通道','var(--warn)');return Promise.resolve(false);}
    if(JOB.busy){stat('正在生成中，等这一步跑完','var(--warn)');return Promise.resolve(false);}
    var token=String(Date.now())+'-'+Math.random().toString(36).slice(2,7);
    JOB.step=step;JOB.token=token;JOB.status='';JOB.log='';JOB.busy=true;
    JOB.silent=!!opts.silent;JOB.last=null;
    setJobRestore(null);   // 清掉上一轮后台作业的残留入口
    if(!opts.quiet&&!opts.silent)openJobModal(step);
    if(!opts.silent)setGenLock(true);
    stat(opts.silent?('后台已开始'+(JOBDEF[step]||{}).t+'（可从状态栏看进度）')
                    :((JOBDEF[step]||{}).t||'正在生成…'),'var(--ink-60)');
    if(opts.silent)setJobRestore('running',(JOBDEF[step]||{}).t+' · 查看进度');
    return native('migao.engine.run',{step:step,project:PROJ.project_dir,token:token}).then(function(r){
      if(!r||r.ok!==true)throw new Error('engine-not-started');
      JOB.status=r.status||'';JOB.log=r.log||'';
      startJobPoll();
      return true;
    }).catch(function(e){
      JOB.busy=false;
      var msg=String((e&&e.message)||e||'');
      if(/EngineMissing|engine-not-started/i.test(msg))
        failJob('这份安装包不完整：缺少 engine 目录（引擎没随包放进来）。请用完整安装包重新解压。');
      else failJob('没能启动生成引擎：'+msg);
      return false;
    });
  }
  function startJobPoll(){
    stopJobPoll();
    if(!JOB.status)return;
    JOB.timer=setInterval(function(){
      native('migao.fs.readText',{path:JOB.status}).then(function(r){
        if(!r||r.ok!==true||!r.text)return;
        var s;
        try{s=JSON.parse(r.text);}catch(e){return;}
        // 状态文件是「按步骤」命名的，上一轮的 done 会一直留着。
        // 必须严格按作业号比对（空号也算不符）：否则刚点开始就会读到上次的结果，秒「完成」。
        if(String(s.token||'')!==JOB.token)return;
        if(s.state==='running'){JOB.last=s;paintJob(s);}
        else if(s.state==='done'){stopJobPoll();finishJob(s);}
        else if(s.state==='error'){stopJobPoll();failJob(s.error||'未知错误',s);}
      }).catch(function(){});
    },700);
  }
  // 全书音效/音乐推断（deliver）的启动闸：画本已全书产出 + 样章评审已结束，
  // 两者齐了才在后台静默启动——用户回看角色、逐条确认时不弹窗不锁页，互不打断。
  var AUTO_DELIVER={painted:false,reviewed:false,fired:false,notified:false};
  // 用户在对白页点了「保存，下一步」，但全书角色/对白还没判完：
  // cast 跑完就别让他再点第二次，直接接着出样章评审。
  var CAST_THEN_REVIEW=false;
  function maybeAutoDeliver(reason){
    if(!PROJ||!NATIVE||JOB.busy)return false;
    if(reason==='cast')AUTO_DELIVER.painted=true;          // 画本刚全书产出
    else if(PROJ.cast_all===true)AUTO_DELIVER.painted=true;
    // 评审生成后 REVIEW.ready 才为真；用户在评审页点确认保存也算评审结束。
    if(reason==='save')AUTO_DELIVER.reviewed=true;
    else if(reason==='review'&&REVIEW&&REVIEW.ready)AUTO_DELIVER.reviewed=true;
    if(AUTO_DELIVER.fired)return false;
    if(!AUTO_DELIVER.painted||!AUTO_DELIVER.reviewed)return false;
    AUTO_DELIVER.fired=true;
    stat('全书音效与音乐推断已在后台开始，你可以继续回看角色','var(--ok)');
    return runJob('deliver',{silent:true});
  }
  // 画本完成后的非阻塞提醒：角色是自动判的，可能有错，请回看全书并把拿不准的确认掉。
  // 用悬浮提示条而不是模态框——后台推断照跑，用户想看就看、想关就关。
  function castReviewTip(){
    if(AUTO_DELIVER.notified||!PROJ)return;
    AUTO_DELIVER.notified=true;
    var nUn=castManualCount();
    var nAlias=((ALIAS&&ALIAS.unresolved)||[]).length+Object.keys((ALIAS&&ALIAS.pending)||{}).length;
    var nTodo=nUn+nAlias;
    var box=document.createElement('div');box.className='cast-review-tip';
    box.innerHTML='<div class="crt-t">画本已生成 · 建议回看全书角色</div>'
      +'<div class="crt-b">角色是软件自动判断的，不可能全对。'
      +(nTodo?('当前有 <b>'+nTodo+'</b> 处待确认（对白 '+nUn+'、称呼 '+nAlias+'）。'):'')
      +'你可以逐条确认；音效与音乐推断不受影响，仍在后台继续。</div>'
      +'<div class="crt-a"><button id="crtGo" type="button">去回看角色</button>'
      +'<button id="crtClose" type="button">稍后</button></div>';
    document.body.appendChild(box);
    var go=document.getElementById('crtGo'),cl=document.getElementById('crtClose');
    if(go)go.onclick=function(){box.parentNode&&box.parentNode.removeChild(box);showPane('cast');};
    if(cl)cl.onclick=function(){box.parentNode&&box.parentNode.removeChild(box);};
  }
  function finishJob(s){
    JOB.busy=false;
    setGenLock(false);
    var step=JOB.step,res=s.result||{};
    // 静默作业（如全书成品自动推断）也会在右下角挂「正在生成 · 查看进度」；
    // 收口不能只看 JOB.bg——它没被用户「放到后台」，bg 一直是 false，入口会永远停在“正在生成”。
    if(JOB.bg || JOB.silent){
      var doneText=step==='deliver'?'全书成品已生成 · 查看结果'
        :(step==='review'?'样章评审已生成 · 查看结果'
        :(step==='cast'?'角色确认好了 · 去确认':'已完成 · 查看结果'));
      setJobRestore('done',doneText);
    }
    jobEl('jobBg').textContent='关闭';
    jobEl('jobReport').hidden=true;
    setJobPct(100);
    jobEl('jobStage').textContent='完成';
    if(step==='review'){
      var n=res.recs||0;
      jobEl('jobTitle').textContent='样章评审已生成';
      jobEl('jobDesc').textContent='共 '+n+' 条建议，正在载入评审页…';
      jobEl('jobWait').textContent=res.data||'';
      loadReviewForProject().then(function(ok){
        if(!ok){jobEl('jobWait').textContent='评审数据读不出来：'+(res.data||'');return;}
        if(JOB.bg)closeJobModal();
        if(!JOB.bg)setTimeout(closeJobModal,600);
        paintProject();showPane('review');renderManuscript();
        stat('已生成并载入样章评审：'+REVIEW.count+' 条','var(--ok)');
        maybeAutoDeliver('review');   // 评审齐了：若画本已全书产出就接后台推断
      });
    }else if(step==='deliver'){
      var out=res.docx||'';
      jobEl('jobTitle').textContent='全书成品已生成';
      jobEl('jobDesc').textContent='Word 已经放到原稿同级的文件夹，可以直接打开看。';
      jobEl('jobWait').textContent=out;
      jobEl('jobReveal').hidden=false;
      jobEl('jobReveal').onclick=function(){if(out)reveal(out);};
      PROJ.stage='delivered';
      PROJ.files=PROJ.files||{};if(out)PROJ.files['成品']=out;
      rememberDocs(res);
      PROJ.sync_pending=false;   // 刚出的全套成品就是最新的
      writeProjectFile().catch(function(){});
      renderFlow();paintProject();
      stat('全书成品已生成 → '+out,'var(--ok)');
    }else if(step==='render'){
      rememberDocs(res);  // 同一次会话里也要知道文稿已经生成
      markDocSynced();    // 三份文稿已按最新角色表重写，按钮可以收起
      var didG=!!res.genders,didB=!!res.bios,bs=[];
      if(didG)bs.push('按原文判了 '+res.genders+' 人的性别');
      if(didB)bs.push('给 '+res.bios+' 人写了小传');
      var left=(res.unknown||0)+(res.bios_missing||0);
      jobEl('jobTitle').textContent=(didG||didB)?'角色档案补上了':'文稿已同步';
      jobEl('jobDesc').textContent=(didG||didB)
        ?(bs.join('，')+'；画本、角色表、音效标注都已更新。'
          +(left?('还有 '+left+' 项原文里没线索，表里留空可手填——点角色名前的 ▸ 看原文自己定。'):''))
        :'画本、角色表、音效标注和录制清单都按你在角色表里的修改更新了。';
      jobEl('jobWait').textContent=(res.painted||'')+(res.table?'\\n'+res.table:'');
      jobEl('jobReveal').hidden=false;
      jobEl('jobReveal').onclick=function(){if(res.painted)reveal(res.painted);};
      // 重读一遍工程文件：补齐档案之后表里的性别、小传要立刻变，不能等重开窗口
      loadCastForProject().then(function(){
        paintProject();
        var gi=document.getElementById('roleGender');
        if(gi){gi.disabled=false;gi.textContent='补齐档案';}
        if(didG||didB){
          var m=document.getElementById('roleMsg');
          if(m)m.innerHTML='<span style="color:var(--ok)">已补齐：'+bs.join('，')+'。'
            +(left?('还有 <b>'+left+'</b> 人原文里没线索，双击「未定 / 未写」自己填'):'')
            +'</span>';
        }
      });
      stat('已同步到文稿 → '+(res.painted||''),'var(--ok)');
    }else if(step==='cast'){
      if(PROJ){
        if(res.text_count!=null)PROJ.text_count=res.text_count;
        if(res.text_rule!=null)PROJ.text_rule=res.text_rule;
        if(res.source_counts)applySourceCounts(res.source_counts);
        if(res.quota!==undefined)PROJ.quota=res.quota;
        if(res.quota&&res.quota.source==='card'&&res.quota.remaining!=null){
          QUOTA_INFO={remaining:res.quota.remaining,total:res.quota.total,
                      status:res.quota.status,has_card:true};
        }else if(res.quota===undefined||!res.quota||res.quota.source!=='card'){
          QUOTA_INFO={};
        }
        paintProject();
      }
      if(res.quota&&res.quota.exhausted)showQuotaExhausted();
      rememberDocs(res);  // 刚写出的画本/角色表路径，供同步按钮判断
      markDocSynced();    // 这次刚写出画本与角色表，内容就是最新的
      var wasSilent=!!JOB.silent;
      jobEl('jobTitle').textContent='角色确认好了';
      jobEl('jobDesc').textContent='画本和角色表放在源稿同级；演员录制清单留在项目目录；剩下的到「角色确认」「样章对白检查」里改。';
      jobEl('jobWait').textContent=(res.painted||'')
        +(res.recording?'\\n'+res.recording:'');
      jobEl('jobReveal').hidden=false;
      jobEl('jobReveal').onclick=function(){if(res.painted)reveal(res.painted);};
      loadCastForProject().then(function(){
        paintProject();
        var doneMsg='角色已确认：规则 '+(res.rule||0)+' 条、模型建议 '+(res.model||0)+' 条';
        // 只有米稿卡密用户会看到额度：告诉他们这次重判没有扣费，免得以为按调用次数计费。
        if(res.quota&&res.quota.source==='card'&&res.quota.delta===0)
          doneMsg+='；本工程已扣过字数，这次重判不额外扣费';
        if(wasSilent){
          // 建工程后静默跑的那一次：别抢用户正在看的基调页，也别替他跳到样章。
          // 顺序是「基调 → 角色与对白 → 样章」（用户 11-28），跑完只把入口放到状态栏。
          setJobRestore('done','角色确认好了 · 去确认');
          var rb=jobEl('jobRestore');
          if(rb)rb.onclick=function(){showPane('cast');setJobRestore(null);};
          stat(doneMsg+' → 到「样章对白检查」逐句确认','var(--ok)');
          if(CAST_THEN_REVIEW){
            CAST_THEN_REVIEW=false;
            if(!REVIEW||!REVIEW.ready||!REVIEW.count){runJob('review');}
          }
          return;
        }
        if(!JOB.bg)setTimeout(closeJobModal,600);
        showPane('cast');
        stat(doneMsg,'var(--ok)');
        castReviewTip();              // 非阻塞提醒：回看全书角色、确认拿不准的项
        maybeAutoDeliver('cast');     // 画本齐了：若样章已评审就接后台推断
      });
    }else{
      jobEl('jobTitle').textContent='样章分析完了';
      jobEl('jobDesc').textContent='你选的前几章已经读完、分好章，音效点也标好了。全书等出稿时再读。';
      jobEl('jobWait').textContent=res.md||'';
      renderFlow();
      stat('样章分析完成 → '+(res.md||''),'var(--ok)');
    }
  }
  function failJob(msg,s){
    JOB.busy=false;
    setGenLock(false);
    if(JOB.bg || JOB.silent)setJobRestore('error','出错 · 查看原因');
    var badStep=JOB.step||'review';
    var badName=(JOBDEF[badStep]||{}).t||badStep;
    openJobModal(badStep);
    jobEl('jobTitle').textContent=badName+' · 这一步没跑完';
    jobEl('jobDesc').textContent='出错步骤：'+badName+'。下面是原因；修不了就把现场发给我（会带上出错信息）。';
    jobEl('jobStage').textContent='出错';
    jobEl('jobWait').textContent=msg;
    if(s&&s.log)jobEl('jobLog').textContent=s.log;
    jobEl('jobLog').hidden=false;
    jobEl('jobLogToggle').textContent='收起日志';
    jobEl('jobBg').textContent='关闭';
    jobEl('jobReveal').hidden=false;
    jobEl('jobReveal').onclick=function(){if(PROJ)reveal(PROJ.project_dir);};
    jobEl('jobReport').hidden=false;
    setJobPct(100);
    jobEl('jobBar').style.background='var(--warn)';
    stat(msg,'var(--warn)');
    // 「补齐档案」点下去会把按钮锁成「正在补…」，失败也要还原，不然用户以为它死了
    var gb=document.getElementById('roleGender');
    if(gb){gb.disabled=false;gb.textContent='补齐档案';}
    var rm=document.getElementById('roleMsg');
    if(rm&&badStep==='render')rm.innerHTML='<span style="color:var(--bad)">补齐档案没跑完：'+esc(msg)+'</span>';
    // 引擎是子进程，它报的错页面 error 事件根本捕不到 → 「报告问题」里只剩
    // 「没有捕获到异常」，用户看到的正是「点了没带上出错信息」。这里主动记一笔。
    if(typeof pushErr==='function')pushErr('engine',msg,String((s&&s.log)||'').slice(-1600));
    paintSyncButton();   // 同步失败时按钮要回来，用户关掉文档可以再试
  }
  function closeJobModal(){var m=jobEl('jobModal');if(m)m.hidden=true;}
  // 页面重载 / 切回来：上一次还在跑就接着看，别让进度凭空消失
  function resumeJob(onNone){
    if(!PROJ||!NATIVE||JOB.busy){if(onNone)onNone();return;}
    // render 也要认：补齐档案走的就是这一步，重开窗口得能看到它还在跑
    var steps=['render','review','deliver','analyze','cast'];
    (function next(i){
      if(i>=steps.length){if(onNone)onNone();return;}
      var p=pjoin(PROJ.project_dir,'评审/_运行状态_'+steps[i]+'.json');
      native('migao.fs.readText',{path:p}).then(function(r){
        if(!r||r.ok!==true||!r.text)return next(i+1);
        var s;
        try{s=JSON.parse(r.text);}catch(e){return next(i+1);}
        if(s.state!=='running')return next(i+1);
        if(!s.updated_at||(Date.now()/1000-s.updated_at)>600)return next(i+1);
        JOB.step=steps[i];JOB.token=s.token||'';JOB.status=p;JOB.busy=true;
        openJobModal(steps[i]);setGenLock(true);paintJob(s);startJobPoll();
      }).catch(function(){next(i+1);});
    })(0);
  }
  (function bindJob(){
    var t=jobEl('jobLogToggle');
    if(t)t.onclick=function(){
      var lg=jobEl('jobLog');if(!lg)return;
      lg.hidden=!lg.hidden;
      t.textContent=lg.hidden?'看日志':'收起日志';
    };
    var b=jobEl('jobBg');
    if(b)b.onclick=function(){
      // 跑着的时候是「放到后台」：窗口关掉但作业继续，状态栏留常驻入口可随时调回
      if(JOB.busy){
        JOB.bg=true;closeJobModal();
        stat('生成继续在后台跑，跑完会提示你','var(--ink-60)');
        setJobRestore('running','生成中 · 查看进度');
      }else closeJobModal();
    };
    var rp=jobEl('jobReport');
    if(rp)rp.onclick=function(){openFeedback();};
    var rv=jobEl('jobReveal');
    if(rv&&!rv.onclick)rv.onclick=function(){if(PROJ)reveal(PROJ.project_dir);};
  })();

  // 旧名字保留：其它地方还在调 openNextStep('sample'|'deliver')
  function openNextStep(k){
    if(k==='sample'){
      // 样章是按「每句归谁」铺音乐音效的，角色没定就生成等于让模型替用户拍板。
      // 这里只把人送到该去的页；生成动作留在对白页底部的「保存，下一步」。
      goPane(CAST?'castline':'cast');
      stat('先确认角色与对白，再生成样章——对白页底部「保存，下一步」就会出样章','var(--ink-60)');
      return Promise.resolve(false);
    }
    if(k==='deliver')return runJob('deliver');
  }

  function renderFlow(){
    var box=document.getElementById('flowSteps');if(!box)return;
    var note=document.getElementById('flowNote');
    if(note)note.innerHTML='<b>这些步骤由软件自己跑</b>：你只管选文稿、定基调、看样章、点确认，'
      +'生成与写盘都在后台完成（点上面的按钮就行，不用打开终端）。<br>'
      +'项目材料放原稿子目录，成品放原稿同级文件夹；每个产物都带项目 ID 与原稿哈希，随时能读回来接着改。';
    box.innerHTML='';
    FLOW_STEPS.forEach(function(s,i){
      var has = s.k==='source' ? !!PROJ
        : (s.k==='cast' ? !!(PROJ&&PROJ.cast_all!==undefined)
        : (PROJ&&PROJ.files&&PROJ.files[s.file]));
      var card=document.createElement('div');
      card.className='flow-card'+(has?' done':'')+(FOCUS_STEP===s.k?' here':'');
      card.setAttribute('data-step',s.k);
      var ps=primarySource();
      var h='<div class="flow-h"><span class="flow-n">'+(i+1)+'</span>'
        +'<span class="flow-t">'+esc(s.n)+'</span>'
        +'<span class="flow-b'+(has?' ok':'')+'">'+(has?'已有产物':'待生成')+'</span></div>'
        +'<div class="flow-d">'+esc(s.d)+'</div>';
      if(PROJ&&s.k==='source')h+='<div class="flow-p">'+esc(demoDocPath())+'</div>';
      if(PROJ&&has&&s.file&&s.file!=='成品')h+='<div class="flow-p">'+esc(demoFilePath(s.file))+'</div>';
      // 每一步只给「点一下就跑」的按钮，不给命令：用户不该知道、也不该去跑脚本
      var runStep=STEPRUN[s.k];
      if(s.cmd){
        h+='<div class="flow-btns">';
        if(runStep)h+='<button data-fa="run" data-run="'+runStep+'" data-step="'+s.k+'">'+STEPRUN_LABEL[runStep]+'</button>';
        if(s.k==='toned')h+='<button data-fa="pane" data-pane="tone" data-step="'+s.k+'">去选风格与基调</button>';
        h+='</div>';
      }else if(s.file&&PROJ){
        h+='<div class="flow-btns">'
          +(PROJ.files&&PROJ.files[s.file]?'<button data-fa="open" data-step="'+s.k+'" data-file="'+esc(s.file)+'">在资源管理器中显示</button>':'')
          +'</div>';
      }
      card.innerHTML=h;box.appendChild(card);
    });
  }
  boxFlowEvents();
  function boxFlowEvents(){
    var box=document.getElementById('flowSteps');if(!box||box.__wired)return;
    box.__wired=true;
    box.addEventListener('click',function(e){
      var b=e.target.closest?e.target.closest('button[data-fa]'):null;
      if(!b)return;
      var fa=b.getAttribute('data-fa'),step=b.getAttribute('data-step'),file=b.getAttribute('data-file');
      if(fa==='run'){
        runJob(b.getAttribute('data-run'));
      }else if(fa==='pane'){
        showPane(b.getAttribute('data-pane')||'tone');
      }else if(fa==='register'){
        registerArtifact(file||step);
      }else if(fa==='open'&&PROJ&&PROJ.files[file]){
        reveal(PROJ.files[file]);
      }
    });
  }

  // ===== 本项目评审数据 =====
  // 每一份评审都属于某个项目：生成样章时落一份 json 到 项目目录/评审/评审数据.json（带原稿哈希），
  // 打开项目时按它装载。页面自身不带任何一本书的内容——否则换一本书会看到上一本的稿子。
  function reviewDataPath(){return PROJ?pjoin(PROJ.project_dir,'评审/评审数据.json'):'';}
  function clearReview(){
    REVIEW.ready=false;REVIEW.count=0;REVIEW.meta=null;REVIEW.sample=null;REVIEW.stale=false;
    CHMOOD=null;   // 章节基调跟着项目走：换项目/清空时不能留着上一本的
    if(window.__loadReview)window.__loadReview({recs:[],meta:{},sample:null});
  }
  function loadReviewForProject(){
    clearReview();
    if(!PROJ)return Promise.resolve(false);
    var p=reviewDataPath();REVIEW.path=p;
    // 章节基调先于评审数据读：两者都读完了再渲染，否则第一屏的下拉是空的。
    return loadChapterMoods().then(function(){
      return native('migao.fs.exists',{path:p});
    }).then(function(r){
      if(!(r&&r.ok&&r.exists))return false;
      return readJson(p).then(function(d){
        if(!d||d.schema!=='migao.review/1'||!Array.isArray(d.recs))return false;
        // 这份数据得是这份原稿算出来的：先比内容哈希，再退回路径
        var ps=primarySource()||{};
        var sameSha=!!(d.source&&d.source.sha256&&ps.sha256&&d.source.sha256===ps.sha256);
        var samePath=!!(d.meta&&d.meta.script&&ps.path&&normPath(d.meta.script)===normPath(ps.path));
        if(!sameSha&&!samePath){REVIEW.stale=true;return false;}
        var n=window.__loadReview?window.__loadReview({recs:d.recs,meta:d.meta,sample:d.sample}):0;
        REVIEW.ready=true;REVIEW.count=n||0;REVIEW.meta=d.meta||{};REVIEW.sample=d.sample||null;
        return true;
      });
    }).catch(function(){return false;});
  }
  // ===== 角色标注：按回合复核（数据只在项目目录，页面不内嵌正文）=====
  var CAST=null,CASTTEXT={},CASTANN={version:'1',annotations:[]},castSel=null;
  function castPath(){return PROJ?pjoin(PROJ.project_dir,'角色判定.json'):'';}
  function castTextPath(){return PROJ?pjoin(PROJ.project_dir,'对白原文.json'):'';}
  function castAnnPath(){return PROJ?pjoin(PROJ.project_dir,'对白标注.json'):'';}
  function aliasPath(){return PROJ?pjoin(PROJ.project_dir,'角色别名.json'):'';}
  function rosterPath(){return PROJ?pjoin(PROJ.project_dir,'角色名册.json'):'';}
  // 云端对全书名册的整体判断（谁是真角色）：只影响角色表的行集合，
  // 不动台词归属。删掉这个文件即回到规则名册，可回退。
  var ROSTER=null;
  // 称呼对应表：同一个人的不同叫法（真名／称谓／「穿红衣的男人」）。
  // 软件先自己记下并用证据合并，这里只让你纠正——人工改过的条目不回退。
  var ALIAS={aliases:{},unresolved:[],rejected:[],candidates:{},pending:{},generic:{},manual:{},new_roles:[]};
  function canonOf(n){
    var a=ALIAS.aliases||{},seen={},cur=n;
    while(a[cur]&&!seen[cur]){seen[cur]=1;cur=a[cur].to||cur;}
    return cur;
  }
  // 手工角色合并：与自动别名分开存，只影响角色表与出稿，可逐条分离。
  function manualCanon(n){
    var m=(ALIAS&&ALIAS.manual)||{},seen={},cur=String(n||'');
    while(m[cur]&&!seen[cur]){
      seen[cur]=1;
      var v=m[cur],nxt=(v&&typeof v==='object')?v.to:v;
      if(!nxt||nxt===cur)break;
      cur=String(nxt);
    }
    return cur;
  }
  function manualSources(name){
    var m=(ALIAS&&ALIAS.manual)||{},out=[];
    Object.keys(m).forEach(function(k){if(k!==name&&manualCanon(k)===name)out.push(k);});
    return out.sort();
  }
  function manualValue(name,fn){
    var v=fn(name);
    if(v)return v;
    var src=manualSources(name);
    for(var i=0;i<src.length;i++){v=fn(src[i]);if(v)return v;}
    return null;
  }
  function aliasTargets(){
    var names={},ks=CAST&&CAST.chapters?Object.keys(CAST.chapters):[];
    ks.forEach(function(t){(CAST.chapters[t].cast||[]).forEach(function(e){
      if(e&&e.name&&e.name!=='系统')names[e.name]=1;});});
    Object.keys(ALIAS.aliases||{}).forEach(function(k){names[ALIAS.aliases[k].to]=1;});
    return Object.keys(names).sort();
  }
  function applyAliasToCast(){
    if(!CAST||!CAST.chapters)return;
    Object.keys(CAST.chapters).forEach(function(t){
      var ch=CAST.chapters[t],seen={},out=[];
      (ch.cast||[]).forEach(function(e){
        if(!e)return;
        e.name=canonOf(e.name);
        if(seen[e.name])return;
        seen[e.name]=1;out.push(e);
      });
      ch.cast=out;
      Object.keys(ch.blocks||{}).forEach(function(k){
        var b=ch.blocks[k];if(!b)return;
        if(b.pred&&b.pred!=='未定'&&b.pred!=='系统')b.pred=canonOf(b.pred);
        if(b.suggest&&b.suggest!=='未定'&&b.suggest!=='系统')b.suggest=canonOf(b.suggest);
      });
    });
  }
  // 候选证据：出处 + 前后各两段原文 + 那句的台词。用户看完再决定合不合。
  function evHitHtml(h,label){
    if(!h)return '';
    var a=(h.before||[]).map(function(x){return '<div class="ev-line">'+escCast(x)+'</div>';});
    a.push('<div class="ev-line ev-hit">'+escCast(h.text||'')+'</div>');
    a=a.concat((h.after||[]).map(function(x){return '<div class="ev-line">'+escCast(x)+'</div>';}));
    if(h.speech)a.push('<div class="ev-line ev-say">台词：'+escCast(h.speech)+'</div>');
    return '<div class="ev-block"><div class="ev-where">'+escCast(label)+
      ' · '+escCast(h.chapter||'?')+' · 行'+escCast(h.line||'?')+'</div>'+a.join('')+'</div>';
  }
  function evSideHtml(hits,label){
    if(!hits||!hits.length)return '';
    return '<div class="ev-side"><b>'+escCast(label)+'</b>'+
      hits.map(function(h){return evHitHtml(h,'出处');}).join('')+'</div>';
  }
  function aliasEvidenceHtml(r){
    if(r.cand&&r.cand.length){
      return '<details class="alias-ev"><summary>证据（'+r.cand.length+' 个可能）</summary>'+
        r.cand.map(function(c){
          var ev=c.ev||{};
          return '<div class="ev-cand"><div class="ev-why">'+
            escCast(c.basis||'候选')+'：'+escCast(c.why||'')+'</div>'+
            evSideHtml(ev.from,'「'+r.from+'」')+
            evSideHtml(ev.to,'「'+c.to+'」')+'</div>';
        }).join('')+'</details>';
    }
    if(r.pend&&r.pend.samples&&r.pend.samples.length){
      return '<details class="alias-ev"><summary>证据</summary><div class="ev-cand">'+
        '<div class="ev-why">'+escCast(r.pend.ev||'待定')+'</div>'+
        evSideHtml(r.pend.samples,'「'+r.from+'」')+'</div></details>';
    }
    return '';
  }
  // 身份称呼按位置列出：同一个词在不同章可能是不同的人。
  // 默认折叠，只报「全书 N 处、已定 X、待定 Y」；点开才看上下文。
  // 身份称呼按位置列出：同一个词在不同章可能是不同的人。
  // 默认折叠，只报「全书 N 处、已定 X、待定 Y」；点开先按章分组——
  // 一章通常只有一个该身份的人在说话，所以每章给一个「本章全部设为」。
  function genTitle(r,k){
    return (r&&r.chapter)||('第'+String(k).split('|')[0]+'章');
  }
  function genOpts(who,sug){
    var opts=aliasTargets(),used={},rest=[],h='';
    (sug||[]).forEach(function(n){
      if(used[n]||opts.indexOf(n)<0)return;used[n]=1;
      h+='<option value="'+escCast(n)+'"'+(n===who?' selected':'')+'>'+escCast(n)+' ★</option>';
    });
    if(h)h='<optgroup label="建议">'+h+'</optgroup>';
    rest=opts.filter(function(n){return !used[n];});
    if(rest.length){
      h+='<optgroup label="其他角色">'+rest.map(function(n){
        return '<option value="'+escCast(n)+'"'+(n===who?' selected':'')+'>'+escCast(n)+'</option>';
      }).join('')+'</optgroup>';
    }
    return h;
  }
  function renderGenericAlias(){
    var g=ALIAS.generic||{},words=Object.keys(g);
    if(!words.length)return '';
    words.sort(function(a,b){
      return Object.keys(g[b]||{}).length-Object.keys(g[a]||{}).length;});
    var h=['<h4 class="gen-h">身份称呼 · 逐处归属</h4>',
      '<p class="ca-tip">同一个称呼在书里可能指不同的人；只改你看的那一处，别的地方不动。'+
      '下拉里带 ★ 的是按「同章同称呼、全书同称呼、本章出场」推的建议，可以改成任何角色。</p>'];
    words.forEach(function(w){
      var items=g[w]||{},ks=Object.keys(items);
      ks.sort(function(a,b){
        var x=Number(String(a).split('|')[0]),y=Number(String(b).split('|')[0]);
        if(x!==y)return x-y;
        // 行号要按数字比：「12|15」排在「12|3」后面，不能按字符串
        return Number(String(a).split('|')[1]||0)-Number(String(b).split('|')[1]||0);});
      var done=0;
      ks.forEach(function(k){var v=(items[k]||{}).who;if(v&&v!=='未定')done++;});
      // 按章分组：key 的章号能对上，但正文标题更直观，两处都留着
      var groups=[],gidx={};
      ks.forEach(function(k){
        var t=genTitle(items[k]||{},k);
        if(!gidx[t]){gidx[t]={title:t,keys:[]};groups.push(gidx[t]);}
        gidx[t].keys.push(k);
      });
      var body=groups.map(function(gr){
        var rows=gr.keys.map(function(k){
          var r=items[k]||{},who=r.who||'未定',ctx=r.text||'';
          if(r.speech)ctx+=' ／ '+r.speech;
          var mark=(r.src==='user'?'<span class="ar-why">你改过</span>'
                   :(r.src==='rule'?'<span class="ar-why">原文带专名</span>'
                   :(r.src==='等同声明'?'<span class="ar-why">原文写明</span>'
                   :((who==='未定'&&r.sug&&r.sug.length)
                     ?'<span class="ar-why">建议 '+escCast(r.sug.slice(0,2).join('／'))+'</span>':''))));
          return '<div class="gen-row"><span class="gen-where">第'+escCast(String(k).split('|')[0])+
            '章 · 行'+escCast(r.line||String(k).split('|')[1])+'</span>'+
            '<span class="gen-ctx">'+escCast(ctx)+'</span>'+
            '<select data-gen-word="'+escCast(w)+'" data-gen-key="'+escCast(k)+'">'+
            '<option value="未定"'+(who==='未定'?' selected':'')+'>（未定）</option>'+
            genOpts(who,r.sug)+'</select>'+mark+'</div>';
        });
        // 「本章全部设为」的建议取本章所有处的并集：只取第一处会漏掉
        // 第一处没建议、后面才有的情况。
        var sug0=[];
        gr.keys.forEach(function(k){
          ((items[k]||{}).sug||[]).forEach(function(n){
            if(sug0.indexOf(n)<0)sug0.push(n);});
        });
        return '<div class="gen-ch"><div class="gen-ch-head">'+
          '<span class="gen-ch-name">'+escCast(gr.title)+' · '+gr.keys.length+' 处</span>'+
          '<select data-gen-all="'+escCast(w)+'" data-gen-chapter="'+escCast(gr.title)+'">'+
          '<option value="">本章全部设为…</option>'+genOpts('',sug0)+'</select>'+
          '</div>'+rows.join('')+'</div>';
      }).join('');
      h.push('<details class="alias-done gen-group"><summary>'+escCast(w)+' · 全书 '+ks.length+
        ' 处，已定 '+done+'，待定 '+(ks.length-done)+'</summary>'+body+'</details>');
    });
    return h.join('');
  }
  function renderAlias(){
    var box=document.getElementById('castAlias');if(!box)return;
    var rows=[],seen={};
    Object.keys(ALIAS.aliases||{}).forEach(function(k){
      var v=ALIAS.aliases[k]||{};
      if(!v.to||seen[k])return;seen[k]=1;
      rows.push({from:k,to:v.to,why:v.why||'',bad:v.bad||null});
    });
    (ALIAS.unresolved||[]).forEach(function(n){
      if(seen[n])return;seen[n]=1;
      rows.push({from:n,to:'',why:'待定'});
    });
    Object.keys(ALIAS.candidates||{}).forEach(function(n){
      if(seen[n])return;seen[n]=1;
      var c=ALIAS.candidates[n]||[];
      rows.push({from:n,to:'',why:'候选',cand:c});
    });
    (ALIAS.rejected||[]).forEach(function(n){
      if(seen[n])return;seen[n]=1;
      rows.push({from:n,to:'',why:'已断开'});
    });
    // 待定角色表：前文只有代称／身份称呼／简称，真名还没露的人。
    // 它是产物不是日志——后文出现同位声明或接替时，下一轮会自己从这里消失。
    Object.keys(ALIAS.pending||{}).forEach(function(n){
      if(seen[n])return;seen[n]=1;
      var p=ALIAS.pending[n]||{};
      rows.push({from:n,to:p.may||'',why:'待定',pend:p});
    });
    // 「称呼对应」全为空但身份称呼台账有内容时，这一段仍要显示。
    var genHtml=renderGenericAlias();
    if(!rows.length&&!genHtml){
      box.innerHTML='';
      var s0=document.getElementById('castAliasSum');
      if(s0)s0.textContent='角色表 · 称呼对应（都已对齐）';
      return;
    }
    var opts=aliasTargets();
    function aliasRowHtml(r){
      var why='';
      if(r.bad)why='原文误写 '+(r.bad.n||1)+' 处';
      else if(r.why==='已断开')why='已断开';
      else if(r.why==='候选'&&r.cand&&r.cand.length){
        why='可能是 '+r.cand[0].to+'（隔 '+(r.cand[0].gap||0)+' 章接上）';
      }
      else if(r.to&&r.why==='同章自称')why='本章自称';
      else if(r.why==='待定'&&r.pend){
        var pd=r.pend;
        why=(pd.ev||'还没判断出是谁')+
            (pd.first?(' · 第'+pd.first+(pd.last>pd.first?('–'+pd.last):'')+'章'):'')+
            (pd.speech?(' · '+pd.speech+' 句'):'');
      }
      var order=(r.cand||[]).map(function(c){return c.to;});
      var row='<div class="alias-row"><span class="ar-from">'+escCast(r.from)+'</span>'+
        '<span class="ar-arrow">'+(r.to?'→':'？')+'</span>'+
        '<select data-alias-from="'+escCast(r.from)+'">'+
        '<option value="">（独立，不合并）</option>'+
        opts.slice().sort(function(a,b){
          var ia=order.indexOf(a),ib=order.indexOf(b);
          if(ia<0&&ib<0)return 0; if(ia<0)return 1; if(ib<0)return -1; return ia-ib;
        }).map(function(n){return '<option value="'+escCast(n)+'"'+
          (n===r.to?' selected':'')+'>'+escCast(n)+
          (order.indexOf(n)===0?'（可能是）':'')+'</option>';}).join('')+
        '</select>'+(why?'<span class="ar-why">'+escCast(why)+'</span>':'')+'</div>';
      return '<div class="alias-entry">'+row+aliasEvidenceHtml(r)+'</div>';
    }
    // 软件能自己定的不占地方：只把「认不准、等你拍板」的摆出来，已对齐的收进折叠。
    // 原文误写那类仍留在外面——它带画本批注，用户要能看见改了哪几处。
    var needRows=rows.filter(function(r){return !!r.bad||r.why==='待定'||r.why==='候选';});
    var doneRows=rows.filter(function(r){return needRows.indexOf(r)<0;});
    var h=[];
    if(needRows.length){
      h.push('<h4>称呼对应 · 需要你定 '+needRows.length+' 条</h4>',
        '<p class="ca-tip">同一个人的不同叫法。点开「证据」能看每个说法出自哪一章哪一行、前后原文和那句台词；'+
        '认不准就选一个，或者选「独立，不合并」。</p>');
      needRows.forEach(function(r){h.push(aliasRowHtml(r));});
    }else if(doneRows.length){
      h.push('<p class="ca-tip">称呼对应：软件已经自己对齐了 '+doneRows.length+' 条，没有需要你判断的。</p>');
    }
    if(doneRows.length){
      h.push('<details class="alias-done"><summary>已自动对齐 '+doneRows.length+
        ' 条（点开可查、可改）</summary>'+doneRows.map(function(r){return aliasRowHtml(r);}).join('')+
        '</details>');
    }
    h.push(genHtml);
    box.innerHTML=h.join('');
    var sum=document.getElementById('castAliasSum');
    if(sum)sum.textContent='角色表 · 称呼对应'+
      (needRows.length?('（'+needRows.length+' 条等你定）'):'（都已对齐）');
    Array.prototype.forEach.call(box.querySelectorAll('select[data-alias-from]'),function(sel){
      sel.onchange=function(){
        var from=sel.getAttribute('data-alias-from'),to=sel.value;
        if(!ALIAS.aliases)ALIAS.aliases={};
        if(!ALIAS.unresolved)ALIAS.unresolved=[];
        if(!ALIAS.rejected)ALIAS.rejected=[];
        if(ALIAS.candidates)delete ALIAS.candidates[from];   // 点过就不再提示
        if(ALIAS.pending)delete ALIAS.pending[from];
        var ri=ALIAS.rejected.indexOf(from),ui=ALIAS.unresolved.indexOf(from);
        if(to){
          ALIAS.aliases[from]={to:to,src:'user',why:'你指定'};
          if(ui>=0)ALIAS.unresolved.splice(ui,1);
          if(ri>=0)ALIAS.rejected.splice(ri,1);
        }else{
          delete ALIAS.aliases[from];
          if(ui>=0)ALIAS.unresolved.splice(ui,1);
          if(ri<0)ALIAS.rejected.push(from);   // 断开就记住：规则下次不许再合回来
        }
        writeJson(aliasPath(),ALIAS).catch(function(){});
        applyAliasToCast();
        fillCastRoles();renderAlias();renderCast();renderCastAnns();
      };
    });
    // 身份称呼：只改这一处的归属，写回台账并同步这一行对白，别处不动。
    function setGenOne(w,k,v){
      if(!ALIAS.generic)ALIAS.generic={};
      if(!ALIAS.generic[w])ALIAS.generic[w]={};
      var r=ALIAS.generic[w][k]||{};
      r.who=v;r.src='user';ALIAS.generic[w][k]=r;
      var ln=String(r.line||String(k).split('|')[1]),title=r.chapter||'';
      var ch=(CAST&&CAST.chapters)?CAST.chapters[title]:null;
      var b=ch&&ch.blocks?ch.blocks[ln]:null;
      if(b){b.pred=(v==='未定'?'未定':v);b.source='人工';b.auto=(v!=='未定');b.why='你改的身份称呼';}
      return b;
    }
    Array.prototype.forEach.call(box.querySelectorAll('select[data-gen-key]'),function(sel){
      sel.onchange=function(){
        var w=sel.getAttribute('data-gen-word'),k=sel.getAttribute('data-gen-key'),v=sel.value;
        setGenOne(w,k,v);
        writeJson(aliasPath(),ALIAS).catch(function(){});
        renderAlias();renderCast();renderCastAnns();
        stat('这一处已改成 '+(v||'未定')+'；点保存写盘','var(--ok)');
      };
    });
    // 一章里同一个称呼通常只有一个人在说：「伯爵」出现 7 次，选一次全部归位。
    // 你手改过、且改成了别的名字的那几处不覆盖——批量是省事，不是橡皮擦。
    Array.prototype.forEach.call(box.querySelectorAll('select[data-gen-all]'),function(sel){
      sel.onchange=function(){
        var w=sel.getAttribute('data-gen-all'),t=sel.getAttribute('data-gen-chapter'),v=sel.value;
        if(!v)return;
        var items=(ALIAS.generic&&ALIAS.generic[w])||{},n=0,skip=0;
        Object.keys(items).forEach(function(k){
          var r=items[k]||{};
          if(genTitle(r,k)!==t)return;
          var old=r.who||'未定';
          if(r.src==='user'&&old!==v){skip++;return;}
          setGenOne(w,k,v);n++;
        });
        writeJson(aliasPath(),ALIAS).catch(function(){});
        renderAlias();renderCast();renderCastAnns();
        stat(t+' 的「'+w+'」'+(v==='未定'?'清空':'设为 '+v)+' '+n+' 处'+
          (skip?('，跳过你手改过的 '+skip+' 处'):'')+'；点保存写盘','var(--ok)');
      };
    });
  }
  function castColor(n){
    // 一律走色表：画本是浅底深字，页面只有字色，取同一个 fg 才对得上号。
    // 色表里没有的名字（刚判出来的新角色）按引擎同一套量化色相现算一个。
    return colorOf(n).fg;
  }
  function escCast(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
  function castManualCount(){
    var s=(CAST&&CAST.stats)||{};
    if(typeof s.unfilled==='number')return s.unfilled;
    return Math.max(0,(s.blocks||0)-(s.rule||0));
  }
  function castEmpty(msg){
    var td=document.getElementById('castTurns');
    if(td)td.innerHTML='<div class="cast-empty">'+msg+'</div>';
  }
  function loadCastForProject(){
    CAST=null;CASTTEXT={};CASTANN={version:'1',annotations:[]};castSel=null;
    ALIAS={aliases:{},unresolved:[],rejected:[],candidates:{},generic:{},manual:{},new_roles:[]};
    var ab=document.getElementById('castAlias');if(ab)ab.innerHTML='';
    var st=document.getElementById('castStats');if(st)st.textContent='';
    var td=document.getElementById('castTurns');if(td)td.innerHTML='';
    var ae=document.getElementById('castAnns');if(ae)ae.innerHTML='';
    var nv=document.getElementById('navCast');if(nv)nv.textContent='';
    var hint=document.getElementById('castSelHint');
    if(hint)hint.textContent='在下面正文里双击整句，或拖选几个字。';
    if(!PROJ)return Promise.resolve(false);
    return Promise.all([
      readJson(castPath()),
      readJson(castTextPath()).catch(function(){return {};}),
      readJson(castAnnPath()).catch(function(){return {annotations:[]};}),
      readJson(aliasPath()).catch(function(){return null;}),
      readJson(actorPath()).catch(function(){return null;}),
      readJson(genderPath()).catch(function(){return null;}),
      readJson(colorPath()).catch(function(){return null;}),
      readJson(rosterPath()).catch(function(){return null;}),
      readJson(profilePath()).catch(function(){return null;}),
      // 分片索引：说明上一次保存还没被引擎拼回整档（几 MB 的文件只能切开写）
      readJson(pjoin(PROJ.project_dir,'角色判定.分片.json')).catch(function(){return null;})
    ]).then(function(all){
      var d=all[0];
      if(!d||!d.chapters){
        castEmpty((JOB.busy&&JOB.step==='cast')?'全书对白正在后台判，判完这里逐章列出来（状态栏可看进度）。':'还没有对白数据：到「角色确认」页点底部「全书角色还没判 · 现在判完」。');
        CAST=null;renderRoleGrid();
        return false;
      }
      CAST=d;CASTTEXT=(all[1]&&all[1].lines)||{};
      CASTANN={version:'1',annotations:(all[2]&&all[2].annotations)||[]};
      ALIAS=(all[3]&&(all[3].aliases||all[3].rejected||all[3].pending||all[3].generic||all[3].manual||all[3].new_roles))?all[3]:{aliases:{},unresolved:[],rejected:[],candidates:{},pending:{},generic:{},manual:{},new_roles:[]};
      if(!ALIAS.manual)ALIAS.manual={};
      if(!Array.isArray(ALIAS.new_roles))ALIAS.new_roles=[];
      var _ac=all[4];
      ACTORS=(_ac&&_ac.assign)?{version:1,assign:_ac.assign,unknown:_ac.unknown||[]}
        :{version:1,assign:{},unknown:[]};
      GENRAW=((all[5]&&typeof all[5]==='object')?all[5]:{});
      GENDERS=GENRAW.genders||{};
      GENDERS_ASKED=(GENRAW.unknown&&typeof GENRAW.unknown==='object')?GENRAW.unknown:{};
      ROLE_COLORS=((all[6]||{}).colors)||{};
      ROSTER=all[7]&&all[7].verdict?all[7]:null;
      PROFILE=(all[8]&&all[8].roles)?all[8]:{version:1,roles:{}};
      ROLE_FILTER={};ROLE_SEL=null;ROLE_DIRTY=false;CAST_DIRTY=false;
      applyAliasToCast();
      var sel=document.getElementById('castChapter');
      if(sel){
        sel.innerHTML='';
        Object.keys(d.chapters).forEach(function(t){
          var o=document.createElement('option');o.value=t;o.textContent=t;sel.appendChild(o);
        });
        sel.onchange=function(){fillCastRoles();renderCast();renderCastAnns();};
      }
      fillCastRoles();renderAlias();renderCast();renderCastAnns();
      renderRoleGrid();roleGridEvents();
      // 分片还没合并：表里显示的是旧档，别让用户以为改动丢了
      if(all[9]&&all[9].n){
        roleNote('上次保存的「角色判定」还是分片状态（'+(all[9].n|0)+' 片），还没拼回整档：'
          +'点「同步到文稿」就会写回，再打开才是新数据','var(--warn)');
      }
      return true;
    }).catch(function(){
      castEmpty('角色判定数据读不出来。到「角色确认」页点底部「现在判完」重跑一次；一直失败就把项目目录发我。');
      return false;
    });
  }
  function fillCastRoles(){
    var dl=document.getElementById('castRoleList');
    if(!dl)return;
    var names=[],selCh=document.getElementById('castChapter'),title=selCh?selCh.value:'';
    var ch=CAST&&CAST.chapters?(CAST.chapters[title]||CAST.chapters[Object.keys(CAST.chapters)[0]]):null;
    if(ch)names=(ch.cast||[]).map(function(e){return e.name;}).filter(Boolean);
    // 本节已经标过的名字也放进候选：手输一次，后面直接选。
    (CASTANN.annotations||[]).forEach(function(a){
      if((!title||a.chapter===title)&&a.role&&names.indexOf(a.role)<0)names.push(a.role);
    });
    (ALIAS.new_roles||[]).forEach(function(n){if(n&&names.indexOf(n)<0)names.push(n);});
    // 预置选项：判得出性别的龙套分男女桶；判不出的用不带性别的「龙套」，
    // 由用户在这里决定；音效表示没有说话人。
    var fixed=['龙套（男）','龙套（女）','龙套','音效'];
    fixed.forEach(function(n){if(names.indexOf(n)<0)names.unshift(n);});
    dl.innerHTML=names.map(function(n){return '<option value="'+esc(n)+'"></option>';}).join('');
  }
  // ===== 角色选择弹层 =====
  // 为什么要自绘：原生 datalist 只显示「和框里已有的字匹配」的项，框里写着「德亚」时
  // 下拉只剩「林晚」，用户以为没有龙套/音效可选。这里一次列全，建议项置顶。
  var rolePopEl=null;
  function castNamePool(){
    var out=[],seen={};
    function add(n){if(n&&n!=='未定'&&!seen[n]){seen[n]=1;out.push(n);}}
    var title=(document.getElementById('castChapter')||{}).value||'';
    var ch=(CAST&&CAST.chapters)?CAST.chapters[title]:null;
    if(ch)(ch.cast||[]).forEach(function(e){add(e.name);});
    Object.keys((CAST&&CAST.chapters)||{}).forEach(function(k){
      ((CAST.chapters[k]||{}).cast||[]).forEach(function(e){add(e.name);});
    });
    (ALIAS.new_roles||[]).forEach(add);
    (CASTANN.annotations||[]).forEach(function(a){add(a.role);});
    return out;
  }
  function closeRolePop(){
    if(rolePopEl&&rolePopEl.parentNode)rolePopEl.parentNode.removeChild(rolePopEl);
    rolePopEl=null;
  }
  function openRolePop(input){
    closeRolePop();
    var ln=input.getAttribute('data-role');
    var title=(document.getElementById('castChapter')||{}).value||'';
    var ch=(CAST&&CAST.chapters)?CAST.chapters[title]:null;
    var b=(ch&&ch.blocks&&ch.blocks[String(ln)])||{};
    var sug=(b.pred&&b.pred!=='未定')?b.pred:
            ((b.suggest&&b.suggest!=='未定')?b.suggest:'');
    var q=(input.value||'').trim();
    // 顺序就是建议顺序：模型给的那个 → 三档特殊项 → 本章角色 → 全书角色
    var head=[];
    if(sug)head.push(sug);
    ['龙套（男）','龙套（女）','龙套','音效'].forEach(function(n){if(head.indexOf(n)<0)head.push(n);});
    var all=head.concat(castNamePool().filter(function(n){return head.indexOf(n)<0;}));
    if(q)all=all.filter(function(n){return n.indexOf(q)>=0;});
    var pop=document.createElement('div');
    pop.className='role-pop';pop.id='castRolePop';
    pop.innerHTML=all.length?all.map(function(n){
      return '<button type="button" data-role-pick="'+escCast(n)+'">'+escCast(n)+
        (n===sug?'<em>建议</em>':'')+'</button>';
    }).join(''):'<div class="rp-empty">没有匹配的名字，直接手输就行。</div>';
    document.body.appendChild(pop);
    var r=input.getBoundingClientRect();
    pop.style.left=Math.round(r.left)+'px';
    pop.style.top=Math.round(r.bottom+4)+'px';
    pop.style.minWidth=Math.max(190,r.width)+'px';
    pop.querySelectorAll('[data-role-pick]').forEach(function(btn){
      btn.onmousedown=function(ev){     // mousedown 早于 blur，不然弹层先被关掉
        ev.preventDefault();
        input.value=btn.getAttribute('data-role-pick');
        closeRolePop();
        input.dispatchEvent(new Event('change'));
      };
    });
    rolePopEl=pop;
  }
  document.addEventListener('mousedown',function(ev){
    if(!rolePopEl)return;
    if(rolePopEl.contains(ev.target))return;
    var t=ev.target;
    if(t&&t.getAttribute&&t.getAttribute('data-role')!==null)return;   // 点的是另一个角色框
    closeRolePop();
  });

  // 行内标注写进对白标注.json（选段标注用的同一份数据，走同一条 voice_ann 链路）。
  // 一个角色框选择就决定这行的处理，不再拆成「人声 / 龙套」两列：
  //   真实角色 / 未定 → 普通对白，人声交回规则与模型（删掉行内标注）；
  //   龙套（男/女）    → level=龙套（可出音效），性别留在 role 里给后期看；
  //   音效            → 没有说话人，直接删掉这行的角色标注。
  function castAnnForLine(ln){
    var title=(document.getElementById('castChapter')||{}).value||'';
    for(var i=0;i<(CASTANN.annotations||[]).length;i++){
      var a=CASTANN.annotations[i];
      if(a.chapter===title && String(a.line)===String(ln) && a.source==='行内')return a;
    }
    return null;
  }
  function dropLineAnn(ln){
    var ann=castAnnForLine(ln);
    if(ann){var i=CASTANN.annotations.indexOf(ann);if(i>=0)CASTANN.annotations.splice(i,1);}
  }
  function isLongRole(role){return /^龙套(?:（[男女]）)?\\d*$/.test(role);}
  function syncLineRole(ln,role){
    if(role==='音效'||!isLongRole(role)){dropLineAnn(ln);return;}
    var title=(document.getElementById('castChapter')||{}).value||'';
    var text=CASTTEXT[String(ln)]||'';
    var ann=castAnnForLine(ln);
    if(!ann){ann={id:'row'+Date.now()+'_'+ln,chapter:title,line:parseInt(ln,10),
      start:0,end:text.length,source:'行内',note:''};CASTANN.annotations.push(ann);}
    ann.role=role;ann.text=text;ann.kind='对白';ann.level='龙套';
  }
  // 角色确认页：把每一章的 cast 汇总成一张人名单，只回答「谁是谁」。
  // ===== 声音演员分配 =====
  // 划角色、改对白的时候通常还没定演员，所以分配单独存一份，跟角色判定互不影响：
  // 后补、换人都不重判，出稿时由引擎并进角色表 CV 列与演员录制清单。
  // 龙套存成组键（@龙套男/@龙套女），一个人挂一次，不逐行点。
  var ACTORS = {version:1,assign:{},unknown:[]};
  function actorPath(){return PROJ?pjoin(PROJ.project_dir,'演员分配.json'):'';}
  function actorRoles(){
    var out={};
    if(!CAST)return out;
    Object.keys(CAST.chapters||{}).forEach(function(t){
      var ch=CAST.chapters[t]||{};
      (ch.cast||[]).forEach(function(e){
        var n=e&&e.name;if(!n||out[n])return;
        out[n]={level:e.level||'',gender:e.gender||''};
      });
    });
    return out;
  }
  function actorGroupOf(meta){
    var g=String((meta&&meta.gender)||'');
    return /男/.test(g)?'@龙套男':(/女/.test(g)?'@龙套女':'@龙套');
  }
  function actorNameOf(nm){
    var idx=actorRoles();
    if(!idx[nm])return '';
    var asg=ACTORS.assign||{};
    if(asg[nm])return asg[nm];
    if(idx[nm].level!=='龙套')return '';
    return asg[actorGroupOf(idx[nm])]||asg['@龙套']||'';
  }
  function actorSet(nm,v){
    if(!ACTORS.assign)ACTORS.assign={};
    v=String(v||'').trim();
    // 已经分配演员的角色不允许清空：清空会让三份文稿对同一个角色给出不同写法。
    // 要换人就直接填新演员名，不能删成空。
    if(!v&&actorNameOf(nm)){
      stat('「'+nm+'」已经有声音演员了，不能清空；要换人，直接输入新的演员名','var(--warn)');
      return Promise.resolve();
    }
    if(v)ACTORS.assign[nm]=v;else delete ACTORS.assign[nm];
    return saveActors();
  }
  function saveActors(){
    if(!PROJ)return Promise.resolve();
    return writeJson(actorPath(),ACTORS).catch(function(e){
      stat('演员分配没存上：'+((e&&e.message)||e),'var(--warn)');
    });
  }
  // ===== 同步按钮：有文稿 + 有改动才出现 =====
  // 保存只写项目里的角色资料；要让已经生成的文稿跟着变，才需要「同步到文稿」。
  // 没生成过文稿、或生成后没改过东西，按钮都不出现，免得用户以为点了没反应。
  function syncDocPaths(){
    var f=(PROJ&&PROJ.files)||{};
    return [f['画本.docx'],f['角色表.xlsx'],f['成品']].filter(Boolean);
  }
  function pathParts(p){
    p=String(p||'');
    var i=Math.max(p.lastIndexOf(BS),p.lastIndexOf('/'));
    return i<0?['',p]:[p.slice(0,i),p.slice(i+1)];
  }
  // Word/WPS 打开文稿时在同目录留 ~$ 锁文件；LibreOffice 用 .~lock.<名>#。
  // Word 对长文件名会把前 1–2 个字替换成 ~$，所以几种写法都查。
  function officeLockPaths(p){
    var q=pathParts(p),d=q[0],b=q[1],out=[pjoin(d,'~$'+b)];
    if(b.length>1)out.push(pjoin(d,'~$'+b.slice(1)));
    if(b.length>2)out.push(pjoin(d,'~$'+b.slice(2)));
    out.push(pjoin(d,'.~lock.'+b+'#'));
    return out;
  }
  var SYNC_CHECK_TOKEN=0;
  function paintSyncButton(){
    var btn=document.getElementById('roleSync');
    if(!btn)return;
    var save=document.getElementById('castSave');
    var next=document.getElementById('castNext');
    var note=document.getElementById('castFootNote');
    // 同步按钮出现时，两个“保存”都收起来：同步本身会先完整保存，
    // 避免用户在同一页看到两个含义接近、结果不同的按钮。
    function setSyncUi(on){
      btn.hidden=!on;
      if(save)save.hidden=on;
      if(next)next.hidden=on;
      var rb=document.getElementById('castRebuild');
      if(rb)rb.hidden=on||!CAST;
      if(note){
        if(on)note.textContent='改完点上方「同步到文稿」；同步完成后可以继续下一步。';
        else if(typeof paintCastFoot==='function')paintCastFoot();
      }
    }
    var pending=!!(PROJ&&(PROJ.sync_pending||ROLE_DIRTY||CAST_DIRTY));
    if(!pending||JOB.busy){setSyncUi(false);return;}
    var docs=syncDocPaths();
    if(!docs.length){setSyncUi(false);return;}
    var tok=++SYNC_CHECK_TOKEN;
    Promise.all(docs.map(function(p){
      return native('migao.fs.exists',{path:p}).then(function(r){return !!(r&&r.exists);})
        .catch(function(){return false;});
    })).then(function(ok){
      if(tok!==SYNC_CHECK_TOKEN)return;
      setSyncUi(ok.some(Boolean));   // 少于一份文稿就说明还没生成
    });
  }
  function markSyncPending(){
    if(!PROJ)return;
    PROJ.sync_pending=true;
    writeProjectFile().catch(function(){});
    paintSyncButton();
  }
  function markDocSynced(){
    if(PROJ&&PROJ.sync_pending){
      PROJ.sync_pending=false;
      writeProjectFile().catch(function(){});
    }
    paintSyncButton();
  }
  // 生成/同步完成后把这次写出的文稿路径记进当前页面内存；
  // 只等下次打开项目读 项目.json 的话，同一次会话里同步按钮会误以为“还没有文稿”。
  function rememberDocs(res){
    if(!PROJ||!res)return;
    PROJ.files=PROJ.files||{};
    if(res.painted)PROJ.files['画本.docx']=res.painted;
    if(res.table)PROJ.files['角色表.xlsx']=res.table;
    if(res.recording)PROJ.files['演员录制清单.csv']=res.recording;
    if(res.docx)PROJ.files['成品']=res.docx;
  }
  function firstOpenDoc(){
    var docs=syncDocPaths();
    if(!docs.length)return Promise.resolve('');
    var checks=[];
    docs.forEach(function(p){
      officeLockPaths(p).forEach(function(lp){
        checks.push(native('migao.fs.exists',{path:lp}).then(function(r){
          return (r&&r.exists)?p:'';
        }).catch(function(){return '';}));
      });
    });
    return Promise.all(checks).then(function(hits){
      return hits.filter(Boolean)[0]||'';
    });
  }
  function actorStats(){
    var idx=actorRoles(),got=0,names={};
    Object.keys(idx).forEach(function(n){if(actorNameOf(n))got++;});
    Object.keys(ACTORS.assign||{}).forEach(function(k){names[ACTORS.assign[k]]=1;});
    return {total:Object.keys(idx).length,assigned:got,
            actors:Object.keys(names).length,left:Object.keys(idx).length-got};
  }
  // 分配表里的名字 → 本子的角色名：先认正名，再认别名表里的其他叫法。
  function actorCanon(nm){
    var n=String(nm||'').trim().replace(/^[\\s"'“”]+|[\\s"'“”]+$/g,'');
    if(!n)return '';
    if(/^龙套[（(]?\\s*男/.test(n))return '@龙套男';
    if(/^龙套[（(]?\\s*女/.test(n))return '@龙套女';
    if(/^(龙套|群杂|群演|群众)\\d*$/.test(n))return '@龙套';
    var idx=actorRoles();
    if(idx[n])return n;
    var flat=n.replace(/[\\s·・]/g,'');
    if(idx[flat])return flat;
    var bare=flat.replace(/[（(][^）)]*[）)]/g,'');
    if(idx[bare])return bare;
    var al=(ALIAS&&ALIAS.aliases)||{};
    var hit=[al[n],al[flat]].filter(Boolean)[0];
    if(hit&&hit.to&&idx[hit.to])return hit.to;
    return '';
  }
  function actorParse(text){
    var out=[];
    String(text||'').replace(/^\\uFEFF/,'').replace(/\\r\\n?/g,'\\n').split('\\n').forEach(function(line,i){
      var s=line.trim();
      if(!s||s.charAt(0)==='#')return;
      var parts;
      if(s.indexOf('\\t')>=0)parts=s.split('\\t');
      else if(s.indexOf('，')>=0&&s.indexOf(',')<0)parts=s.split('，');
      else if(s.indexOf(';')>=0&&s.indexOf(',')<0)parts=s.split(';');
      else parts=s.split(',');
      if(parts.length<2)return;
      var a=parts[0].trim().replace(/^["'“”]+|["'“”]+$/g,'');
      var b=parts[1].trim().replace(/^["'“”]+|["'“”]+$/g,'');
      if(!a||!b)return;
      if(i===0&&/^(角色|角色名|人物|人名|cv|演员|配音)/i.test(a))return;
      out.push([a,b]);
    });
    return out;
  }
  function actorImport(text){
    var rows=actorParse(text);
    if(!rows.length){stat('没读到「角色,演员」两列，确认一下复制或选的文件对不对','var(--warn)');return Promise.resolve();}
    var un=[],ok=0;
    if(!ACTORS.assign)ACTORS.assign={};
    rows.forEach(function(r){
      var nm=actorCanon(r[0]);
      if(!nm){if(un.indexOf(r[0])<0)un.push(r[0]);return;}
      ACTORS.assign[nm]=r[1];ok++;
    });
    ACTORS.unknown=un;
    return saveActors().then(function(){
      ROLE_DIRTY=true;      // 导入即改动，提醒用户点「同步到文稿」
      markSyncPending();
      renderRoleGrid();
      stat('导入 '+rows.length+' 行：认下 '+ok+' 个角色'+
        (un.length?('，'+un.length+' 个名字这本书里没有'):''),un.length?'var(--warn)':'var(--ok)');
    });
  }
  // ===== 角色表：一行一个角色，能选、能复制、能拖填 =====
  // 台词数与出场章数从判定缓存现算（和引擎 role_rows 同一个口径）：不另存，
  // 重判之后这两个数自己就变。
  var GENDERS={};        // 角色 → 男/女（原稿前缀扫出来的 + 模型判的 + 用户改的）
  var GENRAW={};         // 角色性别.json 原样保留：里面还有 auto（模型判的依据），
  var GENDERS_ASKED={};  // 模型看过原文、判不出的人：留空手填，别再反复问
                         // 存盘时不能只写 genders，否则重判时会把用户改过的当成自动结果
  var ROLE_COLORS={};    // 角色 → {fg,bg}，与画本里同一个颜色
  var ROLE_VIEW=[];      // 当前筛选后显示的行
  var ROLE_SILENT=[];    // 只在叙述里出现、全书 0 句台词的名字（不进角色表）
  var BIO_AGES=['儿童','少年','青年','中年','老年','暮年'];
  var PROFILE={version:1,roles:{}};  // 角色档案.json：小传 + 原文段落（引擎写，页面改）
  var ROLE_EV={};        // 展开着原文描述区的角色名
  var ROLE_SEL=null;     // {r0,c0,r1,c1}：选区（含锚点与焦点）
  var ROLE_FILL_DRAG=false;  // 正在拖填充柄：拖的时候别重画，否则红点会被替换掉
  var ROLE_FILTER={};    // 列下标 → 只显示这个值
  var ROLE_DIRTY=false;  // 有改动没写盘
  // CAST 本体（角色判定.json）动没动过。它 4.7MB，而桥接层单条消息上限 1MB
  // （native-sdk bridge.max_message_bytes），整份写必然被拒；所以只有真改了
  // cast/blocks（改名、描述、对白归属）才尝试写，纯改演员/性别/小传不碰它。
  var CAST_DIRTY=false;
  // 只看「台词全靠推断」的角色。用户 12-01 问「能不能把有对白但没识别出来的
  // 角色列出来」——他们不是没进表，是判定期停在未定、只给了 suggest，以前按
  // pred 统计就查无此人。现在进表了，但得能一眼圈出来逐个核对。
  var ROLE_ONLY_SUG=false;
  var ROLE_COLS=[
    {k:'name',t:'角色名',w:142,lock:1},
    {k:'actor',t:'声音演员',w:118},
    {k:'gender',t:'性别',w:58},
    {k:'bio',t:'角色小传（年龄 · 性格 · 身份）',w:340},
    {k:'lines',t:'台词数',w:70,num:1,ro:1},
    {k:'chapters',t:'出场章数',w:82,num:1,ro:1},
    {k:'first_chapter',t:'首次出场',w:128,ro:1},
    {k:'last_chapter',t:'最后出场',w:128,ro:1},
    {k:'alias',t:'别名',w:178,lock:1}
  ];
  function genderPath(){return PROJ?pjoin(PROJ.project_dir,'角色性别.json'):'';}
  function profilePath(){return PROJ?pjoin(PROJ.project_dir,'角色档案.json'):'';}
  // 小传显示成一行：青年 · 嘴上刻薄，下手却留三分 · 北境卫队队长
  function bioText(row){
    if(!row)return '';
    return [row.age,row.trait,row.ident].filter(Boolean).join(' · ');
  }
  function profOf(n){return (PROFILE&&PROFILE.roles&&PROFILE.roles[n])||null;}
  function colorPath(){return PROJ?pjoin(PROJ.project_dir,'角色色表.json'):'';}
  // 配色必须与引擎算出来的一模一样（role_render.role_hue + hsl），否则画本是
  // 一个色、表格里是另一个色，用户对不上号。
  function roleHue(n){
    var h=0,s=String(n);for(var i=0;i<s.length;i++)h=(h*31+s.charCodeAt(i))>>>0;
    return h%360;
  }
  function hslHex(hd,sat,light){
    var s=sat/100,l=light/100,c=(1-Math.abs(2*l-1))*s,hp=hd/60,
        x=c*(1-Math.abs(hp%2-1)),r=0,g=0,b=0;
    if(hp<1){r=c;g=x;}else if(hp<2){r=x;g=c;}else if(hp<3){g=c;b=x;}
    else if(hp<4){g=x;b=c;}else if(hp<5){r=x;b=c;}else{r=c;b=x;}
    var m=l-c/2;
    return [r+m,g+m,b+m].map(function(v){
      var t=Math.round(v*255);return (t<16?'0':'')+t.toString(16).toUpperCase();
    }).join('');
  }
  function colorOf(n){
    if(!ROLE_COLORS[n]){
      // 与引擎 role_render._slots() 对齐：色相量化到 10°，字色压深保证可读
      var h=(Math.round(roleHue(n)/10)*10)%360;
      ROLE_COLORS[n]={fg:hslHex(h,72,26),bg:hslHex(h,50,94)};
    }
    return ROLE_COLORS[n];
  }
  function aliasesOf(role){
    var al=(ALIAS&&ALIAS.aliases)||{},out=[];
    Object.keys(al).forEach(function(k){if(((al[k]||{}).to||k)===role)out.push(k);});
    return out.sort();
  }
  // 名册裁决：模型判掉的（身份词/修饰语）不建行，归并的按规范名统计。
  // 只作用于角色表视图；blocks 的 pred 一个字没动（台词归属判定不变）。
  function rosterName(n){
    var v=(ROSTER&&ROSTER.verdict)||{};
    while(v[n]&&v[n].action==='merge'&&v[n].to&&v[n].to!==n)n=v[n].to;
    return n;
  }
  function rosterDropped(n){
    var v=(ROSTER&&ROSTER.verdict)||{},seen={};
    while(v[n]&&!seen[n]){
      seen[n]=1;
      if(v[n].action==='drop')return true;
      if(v[n].action==='merge'&&v[n].to)n=v[n].to;else break;
    }
    return false;
  }
  function roleRowsAll(){
    var by={},seen={};
    if(!CAST)return [];
    Object.keys(CAST.chapters||{}).forEach(function(t){
      var ch=CAST.chapters[t]||{};
      (ch.cast||[]).forEach(function(e){
        var n=e&&e.name;if(!n)return;
        n=rosterName(n);if(rosterDropped(n))return;
        n=manualCanon(n);
        var r=by[n]||(by[n]={name:n,level:'',desc:'',gender:'',lines:0,chapters:0,
                             first_chapter:'',last_chapter:''});
        if(!r.level&&e.level)r.level=e.level;
        if(!r.desc&&e.desc)r.desc=e.desc;
        if(!r.gender&&e.gender)r.gender=e.gender;
        // 性别是哈希猜的（原文没线索）：表里要标出来，演员别照着定行当。
        if(e.gender_guess)r.genderGuess=true;
        // 猜的句数也要累加：龙套声部横跨几十章，只靠布尔标记时 39 个声部里
        // 37 个都标「猜」，演员没法判断该不该核。给数量才看得出这个声部是
        // 「354 块里 132 块」还是「12 块里 1 块」。
        if(e.lines_n||e.guess_n){
          r.guessN=(r.guessN||0)+(e.guess_n||0);
          r.linesN=(r.linesN||0)+(e.lines_n||0);
        }
      });
      var bl=ch.blocks||{};
      Object.keys(bl).forEach(function(ln){
        // 有效归属：pred 优先，判定期未定但给了 suggest 的也算这个人。
        // 只认 pred 会让 68 个「台词全在未定档」的角色变成 0 句被筛掉——用户
        // 在画本里明明看到【艾伦-男】说了 4 句，表里却查无此人（12-01）。
        var bb=bl[ln]||{},p=bb.pred,isSys=bb.kind==='system';
        if(isSys)p='系统';
        if(!p||p==='未定')p=bb.suggest;
        if(!p||p==='未定')return;
        var sure=isSys||!!(bb.pred&&bb.pred!=='未定');
        p=rosterName(p);if(rosterDropped(p))return;
        p=manualCanon(p);
        var r=by[p]||(by[p]={name:p,level:'',desc:'',gender:'',lines:0,sug:0,chapters:0,
                             first_chapter:'',last_chapter:''});
        r.lines++;
        if(!sure)r.sug=(r.sug||0)+1;
        if(!r.first_chapter)r.first_chapter=t;
        r.last_chapter=t;
        if(!seen[p])seen[p]={};
        if(!seen[p][t]){seen[p][t]=1;r.chapters++;}
      });
    });
    (ALIAS.new_roles||[]).forEach(function(n){
      n=manualCanon(n);if(!n)return;
      if(!by[n])by[n]={name:n,level:'',desc:'',gender:'',lines:0,sug:0,chapters:0,
                       first_chapter:'',last_chapter:'',is_new:true};
      else by[n].is_new=true;
    });
    var order={'主角':0,'双主角':0,'主要配角':1,'配角':2,'次要配角':2,'龙套':3,'系统声部':4};
    var list=Object.keys(by).map(function(k){return by[k];});
    list.forEach(function(r){
      r.merged_from=manualSources(r.name);
      r.actor=manualValue(r.name,function(n){return actorNameOf(n);})||'';
      r.gender=manualValue(r.name,function(n){return GENDERS[n];})||r.gender||'';
      r.color=colorOf(r.name).bg;
      r.alias=aliasesOf(r.name).concat(r.merged_from).join('；');
      var pa=manualValue(r.name,function(n){return profOf(n);});
      r.bio=bioText(pa);
      r.samples=(pa&&pa.samples)||[];
      // 需要用户判断的三种：性别没定、小传没写、这个角色在「称呼对应」里还是待定。
      // 「还没判」和「问了也判不出」是两件事：后者不再算缺口，免得按钮一直亮着
      r.askedG=!r.gender&&r.lines>0&&r.level!=='系统声部'&&!!GENDERS_ASKED[r.name];
      r.needG=!r.gender&&r.lines>0&&r.level!=='系统声部'&&!r.askedG;
      // 龙套（男/女）和「音效」是占位不是人，永远不会有小传，别让它一直算缺口
      r.needB=!/^龙套/.test(r.name)&&r.name!=='音效'&&(!pa||!pa.trait||!pa.ident);
      // 角色归属还没定（称呼对应里还是待定）：这类最该看原文，判错了整段都归错人。
      r.needP=!!(ALIAS&&ALIAS.pending&&ALIAS.pending[r.name]);
      r.need=r.needG||r.needB||r.needP;
    });
    list.sort(function(a,b){
      var oa=order[a.level],ob=order[b.level];
      oa=(oa===undefined?9:oa);ob=(ob===undefined?9:ob);
      if(oa!==ob)return oa-ob;
      if(a.lines!==b.lines)return b.lines-a.lines;
      return a.name.localeCompare(b.name,'zh');
    });
    // 角色＝说过话的人（用户 12-01 再确认）。模型逐句猜说话人时会报出一些只在
    // 叙述里出现过的名字——它们被补进 cast 只是为了让下拉里选得到，但全书没有一句
    // 最终落到他名下，那就不是角色（艾伦/报童/船长这类）。这些行不进角色表，
    // 也不进 xlsx（xlsx 本来就按 pred 统计）；只报个数，不静默吞掉。
    var silent=[];
    list=list.filter(function(r){
      if(r.lines>0||r.level==='系统声部'||r.is_new)return true;
      silent.push(r.name);return false;
    });
    ROLE_SILENT=silent;
    return list;
  }
  function roleVal(r,c){
    var row=ROLE_VIEW[r];if(!row)return '';
    var v=row[ROLE_COLS[c].k];
    return v==null?'':String(v);
  }
  function selBox(){
    if(!ROLE_SEL)return null;
    return {r0:Math.min(ROLE_SEL.r0,ROLE_SEL.r1),r1:Math.max(ROLE_SEL.r0,ROLE_SEL.r1),
            c0:Math.min(ROLE_SEL.c0,ROLE_SEL.c1),c1:Math.max(ROLE_SEL.c0,ROLE_SEL.c1)};
  }
  function paintRoleStat(all){
    var el=document.getElementById('roleStat');if(!el)return;
    var st=actorStats();
    // 工具条只留三个数：角色、已指派、演员。缺什么写在表下面一行——
    // 挤在工具条里会把右边两个按钮顶出屏幕（用户 12-01 截图）。
    el.innerHTML='<b>'+all.length+'</b> 个角色 ｜ 已指派 <b>'+st.assigned+'</b> ｜ '+
      '<b>'+st.actors+'</b> 位演员';
    var noG=0,noB=0,noP=0,noA=0;
    all.forEach(function(r){
      if(r.needG)noG++;
      if(r.askedG)noA++;
      if(r.needB)noB++;
      if(r.needP)noP++;
    });
    var bits=[];
    if(noG)bits.push('<b>'+noG+'</b> 人性别未定');
    if(noB)bits.push('<b>'+noB+'</b> 人还没有小传');
    if(noP)bits.push('<b>'+noP+'</b> 个称呼还没确认指谁');
    var s='';
    if(bits.length){
      s+='<div class="role-todo"><span class="role-need">'+bits.join(' · ')+'</span>：'+
         '点角色名前的 ▸ 看原文自己定'+(noB?'，或点「补齐档案」让模型一次写完':'')+'。</div>';
    }
    if(noA){
      s+='<span class="role-quiet">另有 <b>'+noA+'</b> 人模型看过原文确实没线索，'+
         '不会再问，双击「未定」直接填</span>';
    }
    var sugN=0;
    all.forEach(function(r){if(r.sug&&r.sug>=r.lines)sugN++;});
    if(sugN){
      s+='<div class="role-sug"><b>'+sugN+'</b> 个角色的台词全部来自上下文推断（判定期停在「未定」，'+
        '只给了建议）：'+
        (ROLE_ONLY_SUG?'<a id="roleSugTog">显示全部角色</a>'
                      :'<a id="roleSugTog">只看这些</a>')+'</div>';
    }
    if(ROLE_SILENT.length){
      s+='<span class="role-silent" title="'+esc(ROLE_SILENT.slice(0,40).join('、'))+'">'+
         '另有 <b>'+ROLE_SILENT.length+'</b> 个名字只在叙述里出现，没算作角色</span>';
    }
    var un=ACTORS.unknown||[];
    if(un.length){
      s+='<div>导入时这 '+un.length+' 个名字书里没有：<b>'+
        un.slice(0,10).map(escCast).join('、')+(un.length>10?'…':'')+
        '</b>。多半是写法不同（简称、全名），先在「称呼对应」里并成一个人再导。</div>';
    }
    var msg=document.getElementById('roleMsg');
    if(msg)msg.innerHTML=s;
    var tog=document.getElementById('roleSugTog');
    if(tog)tog.onclick=function(){ROLE_ONLY_SUG=!ROLE_ONLY_SUG;renderRoleGrid();};
    var gb=document.getElementById('roleGender');
    if(gb){
      gb.hidden=!((noG>0||noB>0)&&PROJ&&PROJ.cast_all===true);
      gb.title=(noG||noB)
        ?('按原文判 '+noG+' 人的性别、给 '+noB+' 人写小传，写完自动重写画本与角色表')
        :'';
      // 补档案要跑一分钟：跑完（或失败）把按钮还原，否则一直停「正在补…」
      if(!(JOB.busy&&JOB.step==='render')){gb.disabled=false;gb.textContent='补齐档案';}
      // 兜底绑定：这段函数每次画表都会跑（表都出来了，说明它跑到了），
      // 比初始化时那一次绑定可靠——12-01 用户点了没反应就是那一处没接上。
      if(!gb.dataset.wired){gb.dataset.wired='1';gb.onclick=fillProfiles;}
    }
  }
  // 原文描述区：只给「需要判断」的角色看原文，不改写、不概括——用户要的是原话。
  function evRowHtml(r){
    var cols=ROLE_COLS.length;
    var pa=profOf(r.name)||{};
    var ps=r.samples||[];
    var h=['<tr class="ev-row"><td colspan="'+cols+'"><div class="ev-box">'];
    if(r.needP){
      h.push('<div class="ev-head">这个称呼还没确认指谁 —— 看几句原文，'+
        '定下来到「称呼对应」合并</div>');
    }
    if(r.needG){
      h.push('<div class="ev-head">性别还没定 —— 看几句原文再定'+
        '<span class="ev-act">'+
        '<button data-setg="男" data-name="'+escCast(r.name)+'">男</button>'+
        '<button data-setg="女" data-name="'+escCast(r.name)+'">女</button>'+
        '</span></div>');
    }else if(r.needB){
      h.push('<div class="ev-head">还没有小传 —— 按下面的原文写一句，或在表里双击「未写」</div>');
    }else{
      h.push('<div class="ev-head" style="color:var(--ink-50)">原文里的出场段落</div>');
    }
    if(!ps.length){
      if(r.desc)h.push('<div class="ev-p"><span class="ev-where">判定时记下的一句</span>'+
        '<div class="ev-line">'+escCast(r.desc)+'</div></div>');
      else h.push('<div class="ev-foot">这个角色在原文里没找到段落（多半是称呼变体），'+
        '去「称呼对应」看它并到了谁。</div>');
    }
    ps.forEach(function(p){
      h.push('<div class="ev-p"><span class="ev-where">'+escCast(p.ch||'')+
        (p.line?' · 第'+escCast(p.line)+'行':'')+'</span>'+
        '<div class="ev-line">'+escCast(p.text||'')+'</div></div>');
    });
    h.push('<div class="ev-merge">'+
      '<input list="roleMergeTargets" data-mergeto="'+escCast(r.name)+'" '+
      'placeholder="输入或选择要合并到的角色">'+
      '<button type="button" data-mergefrom="'+escCast(r.name)+'">合并到该角色</button>'+
      '<input data-newrole="'+escCast(r.name)+'" placeholder="新建角色名（同名分离用）">'+
      '<button type="button" data-createrole="'+escCast(r.name)+'">新建角色</button>'+
      (r.is_new&&r.lines===0
        ?('<button type="button" data-delnewrole="'+escCast(r.name)+'">删除这个空角色</button>')
        :'')+
      ((r.merged_from&&r.merged_from.length)
        ?('<span style="font-size:12.5px;color:var(--ink-50)">已合并：</span>'+
          r.merged_from.map(function(n){
            return '<span class="ev-merge-src">'+escCast(n)+
              '<button type="button" data-splitfrom="'+escCast(n)+'">分离</button></span>';
          }).join(''))
        :'')+
      '<div class="ev-merge-tip">手工合并只影响角色表与出稿，不改原文；'+
      '合并错了点「分离」即可恢复。新建角色用于同名不同人：建好后到「样章对白检查」把对应台词改到新角色。</div>'+
      '</div>');
    h.push('<div class="ev-foot">全书 '+r.lines+' 句台词 · 出现在 '+r.chapters+' 章'+
      (pa.src==='user'?' · 小传你改过，重跑不会覆盖':'')+'</div>');
    h.push('</div></td></tr>');
    return h.join('');
  }
  function toggleEv(name){
    if(ROLE_EV[name])delete ROLE_EV[name];else ROLE_EV[name]=1;
    renderRoleGrid();
  }
  // 展开区里直接点「男/女」：等于在性别格子里填，不用再双击找格子。
  function setGenderQuick(name,g){
    GENDERS[name]=g;ROLE_DIRTY=true;
    renderRoleGrid();
    stat('「'+name+'」按 '+g+' 记下了，记得保存','var(--ok)');
  }
  function paintRoleSel(){
    var grid=document.getElementById('roleGrid');if(!grid)return;
    var cells=grid.querySelectorAll('td[data-r]'),i;
    for(i=0;i<cells.length;i++){
      cells[i].classList.remove('sel');
      cells[i].style.boxShadow='';
    }
    var b=selBox();if(!b)return;
    for(i=0;i<cells.length;i++){
      var r=+cells[i].getAttribute('data-r'),c=+cells[i].getAttribute('data-c');
      if(r<b.r0||r>b.r1||c<b.c0||c>b.c1)continue;
      // 整块只画一圈边：内部格子只铺淡色，边线按「是不是边界」逐格拼
      var sh=[];
      if(r===b.r0)sh.push('inset 0 2px 0 0 #ff5600');
      if(r===b.r1)sh.push('inset 0 -2px 0 0 #ff5600');
      if(c===b.c0)sh.push('inset 2px 0 0 0 #ff5600');
      if(c===b.c1)sh.push('inset -2px 0 0 0 #ff5600');
      cells[i].classList.add('sel');
      if(sh.length)cells[i].style.boxShadow=sh.join(',');
    }
  }
  function renderRoleGrid(){
    var grid=document.getElementById('roleGrid');
    if(!grid)return;
    var all=CAST?roleRowsAll():[];
    if(ROLE_ONLY_SUG){
      all=all.filter(function(r){return r.sug&&r.sug>=r.lines;});
    }
    ROLE_VIEW=all.filter(function(r){
      var ok=true;
      Object.keys(ROLE_FILTER).forEach(function(ci){
        var v=ROLE_FILTER[ci];
        if(v==null)return;
        if(String(r[ROLE_COLS[+ci].k]==null?'':r[ROLE_COLS[+ci].k])!==v)ok=false;
      });
      return ok;
    });
    var h='<colgroup>'+ROLE_COLS.map(function(c){
      return '<col style="width:'+c.w+'px">';}).join('')+'</colgroup>';
    h+='<thead><tr>'+ROLE_COLS.map(function(c,i){
      var on=ROLE_FILTER[i]!=null;
      return '<th data-c="'+i+'" class="'+(on?'on':'')+'" title="'+
        (on?('正在只看「'+(ROLE_FILTER[i]||'空')+'」，点开可以改或取消'):'点开按这一列筛选')+
        '"><div class="th-in">'+c.t+
        '<span class="th-f">'+(on?'筛选':'▾')+'</span></div></th>';
    }).join('')+'</tr></thead>';
    if(!ROLE_VIEW.length){
      h+='<tbody><tr><td colspan="'+ROLE_COLS.length+'"><div class="role-empty">'+
        (all.length?'没有符合筛选的角色（点表头可以取消筛选）'
          :((JOB.busy&&JOB.step==='cast')
            ?'全书角色正在后台判，判完这里自动列出全书角色（状态栏可看进度）'
            :'还没有角色：点页面底部「全书角色还没判 · 现在判完」'))+
        '</div></td></tr></tbody>';
    }else{
      h+='<tbody>'+ROLE_VIEW.map(function(r,ri){
        var bg='background:#'+r.color;
        var body=ROLE_COLS.map(function(c,ci){
          var v=r[c.k]==null?'':String(r[c.k]);
          var ph=(c.k==='gender'&&!v);
          var missBio=(c.k==='bio'&&!v);
          // 台词数带星号 = 其中有靠上下文推断补的句子。不带标记的话，配音会
          // 把「1460 句」全当成逐句判过的（用户 12-01 要的是不漏人，也别骗人）。
          var tip=v;
          if(c.k==='lines'&&r.sug){v+='*';tip=v+'：其中 '+r.sug+' 句是按上下文推断的，可在「样章对白检查」里逐句核对';}
          var inner;
          if(c.k==='gender'){
            var gtip=ph?'性别还没判出来，从下拉选「男」或「女」'
              :(r.genderGuess?(r.guessN?
                 ('性别是猜的：这个声部 '+r.linesN+' 句台词里有 '+r.guessN+
                  ' 句判不出性别、按稳定分桶填的；录音前请先核实')
                 :'性别是按稳定分桶猜的：原文没有线索，录音前请先核实')
                : '点一下改性别');
            inner='<select class="gsel" data-r="'+ri+'" data-c="'+ci+'" title="'+gtip+'">'+
              '<option value=""'+(v?'':' selected')+'>未定</option>'+
              '<option value="男"'+(v==='男'?' selected':'')+'>男</option>'+
              '<option value="女"'+(v==='女'?' selected':'')+'>女</option>'+
              '</select>'+
              (r.genderGuess&&v?'<span class="g-guess" title="'+gtip+'">'+
                '猜'+(r.guessN?(' '+r.guessN+'/'+r.linesN):'')+'</span>':'');
          }else{
            inner='<span class="cell'+(missBio?' cell-bio miss':'')+'" title="'+
              escCast(missBio?'还没有小传：双击可以自己写，或点「补齐档案」让模型写':tip)+'">'+
              escCast(missBio?'未写':v)+'</span>';
          }
          if(c.k==='name'){
            var on=!!ROLE_EV[r.name];
            // 红点只给「这个称呼还没确认指谁」：那是真要人拍的一票。性别未定、小传
            // 没写都能批量补，115 行全标红只会让人看不见重点（用户 12-01 截图）。
            inner='<div class="role-name">'+
              '<span class="ev-tog'+(on?' on':'')+'" data-ev="'+escCast(r.name)+'" title="'+
              (r.need?'这个角色还有要你定的事：点开看几句原文':'看原文段落')+'">'+
              (on?'▾':'▸')+'</span>'+inner+
              (r.needP?'<span class="ev-dot" title="这个称呼还没确认指谁"></span>':'')+
              '</div>';
          }
          return '<td data-r="'+ri+'" data-c="'+ci+'" class="'+
            (c.num?'num ':'')+(c.ro?'ro ':'')+(c.lock?'lock':'')+'">'+inner+'</td>';
        }).join('');
        var out='<tr data-r="'+ri+'" style="'+bg+'">'+body+'</tr>';
        if(ROLE_EV[r.name])out+=evRowHtml(r);
        return out;
      }).join('')+'</tbody>';
    }
    grid.innerHTML=h;
    var dl=document.getElementById('roleMergeTargets');
    if(dl){
      dl.innerHTML=aliasTargets().map(function(n){
        return '<option value="'+escCast(n)+'"></option>';}).join('');
    }
    paintRoleSel();
    paintRoleStat(all);   // 状态行 + 缺什么 + 导入时认不出的名字，都在这里出
    paintRoleFill();
    paintSyncButton();
  }
  // 取消选中：红点（填充柄）跟着一起消失。从前只有重新渲染整张表才会去掉，
  // 点空白、按 Esc 都不动，红点就一直挂在屏幕上（用户 12-01）。
  function clearRoleSel(){
    var d=document.querySelector('.role-fill');if(d)d.remove();
    if(!ROLE_SEL)return;
    ROLE_SEL=null;ROLE_FILL_DRAG=false;
    paintRoleSel();
  }
  function paintRoleFill(){
    var old=document.querySelector('.role-fill');if(old)old.remove();
    var b=selBox(),grid=document.getElementById('roleGrid');
    if(!b||!grid)return;
    var td=grid.querySelector('td[data-r="'+b.r1+'"][data-c="'+b.c1+'"]');
    if(!td||ROLE_COLS[b.c1].ro)return;
    var tr=td.getBoundingClientRect();
    // 单元格滚出可视区就不再挂红点：它是 fixed 定位，留在屏幕上会像悬在半空，
    // 看着像「红点跟着屏幕走、不跟表格走」（用户 12-01）。
    var wrap=document.getElementById('roleGridWrap');
    if(wrap){
      var wr=wrap.getBoundingClientRect();
      if(tr.bottom<wr.top+2||tr.top>wr.bottom-2)return;
    }
    var d=document.createElement('div');
    d.className='role-fill';
    d.style.left=(tr.right-6)+'px';
    d.style.top=(tr.bottom-6)+'px';
    document.body.appendChild(d);
    d.onmousedown=function(ev){
      ev.preventDefault();ev.stopPropagation();
      var srcRows=[],srcN=b.r1-b.r0+1,i,toR=-1;
      for(i=b.r0;i<=b.r1;i++)srcRows.push(ROLE_VIEW[i]);
      ROLE_FILL_DRAG=true;
      function move(e2){
        var el=document.elementFromPoint(e2.clientX,e2.clientY);
        var cell=el&&el.closest?el.closest('td[data-r]'):null;
        if(!cell)return;
        toR=+cell.getAttribute('data-r');
        var cr=cell.getBoundingClientRect();
        // 往上拖时红点贴目标行的上边、往下贴上边之外的下边。
        // 从前一律取 max(tr.bottom, cell.bottom)，红点只会往下走（用户 12-01）。
        d.style.top=((toR<b.r0?cr.top:cr.bottom)-6)+'px';
      }
      function up(){
        document.removeEventListener('mousemove',move);
        document.removeEventListener('mouseup',up);
        ROLE_FILL_DRAG=false;
        if(toR<0||(toR>=b.r0&&toR<=b.r1)){paintRoleFill();return;}
        var down=toR>b.r1,filled=0,skipped=0;
        var from=down?b.r1+1:b.r0-1,step=down?1:-1;
        for(var r=from;down?r<=toR:r>=toR;r+=step){
          var src=srcRows[((r-b.r0)%srcN+srcN)%srcN],tgt=ROLE_VIEW[r];
          if(!src||!tgt)continue;
          for(var c=b.c0;c<=b.c1;c++){
            var col=ROLE_COLS[c];
            if(col.lock||col.ro){skipped++;continue;}
            setCell(r,c,src[col.k],true);filled++;
          }
        }
        if(filled)ROLE_DIRTY=true;
        renderRoleGrid();
        stat(filled?((down?'向下':'向上')+'填充 '+filled+' 格'+
                    (skipped?'（角色名与别名不参与）':'')):'没有可填的列',
             filled?'var(--ok)':'var(--warn)');
      }
      document.addEventListener('mousemove',move);
      document.addEventListener('mouseup',up);
    };
  }
  function roleNameTaken(n,self){
    var list=roleRowsAll(),i;
    for(i=0;i<list.length;i++)if(list[i].name===n&&list[i].name!==self)return true;
    var al=(ALIAS&&ALIAS.aliases)||{};
    for(var k in al)if(k===n&&((al[k]||{}).to||k)!==self)return true;
    return false;
  }
  // 同一章里出现两条同名 cast（合并之后必然出现）：留一条，缺的字段从被丢的那条补。
  function dedupeCast(){
    Object.keys(CAST&&CAST.chapters||{}).forEach(function(t){
      var ch=CAST.chapters[t]||{};
      if(!ch.cast||!ch.cast.length)return;
      var seen={},out=[];
      ch.cast.forEach(function(e){
        if(!e||!e.name){out.push(e);return;}
        var k=seen[e.name];
        if(k){
          if(!k.cv&&e.cv)k.cv=e.cv;
          if(!k.gender&&e.gender)k.gender=e.gender;
          if(!k.desc&&e.desc)k.desc=e.desc;
          return;
        }
        seen[e.name]=e;out.push(e);
      });
      ch.cast=out;
    });
  }
  function mergeRole(old,nw){
    if(!CAST||!old||!nw||old===nw)return;
    renameRole(old,nw);
    dedupeCast();
    // 小传：被并掉的那份如果不是空的、而留下的那份缺，就顶上去
    var pr=(PROFILE&&PROFILE.roles)||{};
    if(pr[old]){
      var a=pr[old],b=pr[nw]||(pr[nw]={});
      ['age','trait','ident'].forEach(function(k){if(!b[k]&&a[k])b[k]=a[k];});
      if(!b.samples&&a.samples)b.samples=a.samples;
      delete pr[old];
    }
    ROLE_EV[old]=false;
    CAST_DIRTY=true;ROLE_DIRTY=true;
    stat('已把「'+old+'」并进「'+nw+'」：对白归属、演员、性别、小传都合过来了，记得点保存',
         'var(--ok)');
  }
  // 手工合并：单独存映射，不重写角色判定；点「分离」即可恢复来源角色。
  function mergeRoleManual(from,to){
    from=String(from||'').trim();to=String(to||'').trim();
    if(!from||!to){stat('先输入或选择要合并到的角色','var(--warn)');return;}
    if(from===to){stat('不能把角色合并到自己','var(--warn)');return;}
    var names=roleRowsAll().map(function(r){return r.name;});
    if(names.indexOf(to)<0){stat('目标角色不在当前角色表：'+to,'var(--warn)');return;}
    if(manualCanon(to)===from){stat('不能循环合并','var(--warn)');return;}
    var final=manualCanon(to);
    if(!ALIAS.manual)ALIAS.manual={};
    ALIAS.manual[from]={to:final,src:'user'};
    // 演员/性别/小传/配色：目标缺失时从被合来源补一份，分离后来源仍保留原值。
    if(ACTORS&&ACTORS.assign&&!actorNameOf(final)){
      var act=actorNameOf(from);if(act){ACTORS.assign[final]=act;}
    }
    if(!GENDERS[final]&&GENDERS[from])GENDERS[final]=GENDERS[from];
    if(!ROLE_COLORS[final]&&ROLE_COLORS[from])ROLE_COLORS[final]=ROLE_COLORS[from];
    var pf=profOf(from);
    if(pf&&!profOf(final)){
      if(!PROFILE.roles)PROFILE.roles={};
      PROFILE.roles[final]=JSON.parse(JSON.stringify(pf));
    }
    ROLE_EV[from]=false;
    ROLE_EV[final]=1;
    ROLE_DIRTY=true;
    writeJson(aliasPath(),ALIAS).catch(function(){});
    renderRoleGrid();
    stat('已把「'+from+'」合并到「'+final+'」；合并错了可点「分离」恢复','var(--ok)');
  }
  function splitRoleManual(from){
    from=String(from||'').trim();
    if(!ALIAS.manual||!ALIAS.manual[from]){
      stat('「'+from+'」没有手工合并记录','var(--warn)');return;
    }
    delete ALIAS.manual[from];
    ROLE_DIRTY=true;
    writeJson(aliasPath(),ALIAS).catch(function(){});
    renderRoleGrid();
    stat('已分离「'+from+'」：下次出稿按独立角色处理','var(--ok)');
  }
  // 新建空角色：同名不同人时先建一个名字，再到「样章对白检查」逐句分配。
  function createRoleManual(name){
    name=String(name||'').trim();
    if(!name){stat('先输入新角色名','var(--warn)');return;}
    var rows=roleRowsAll();
    for(var i=0;i<rows.length;i++){
      if(rows[i].name===name){stat('角色表里已经有「'+name+'」','var(--warn)');return;}
    }
    if(aliasTargets().indexOf(name)>=0){
      stat('「'+name+'」已被其他角色使用或合并，换个名字','var(--warn)');return;
    }
    if(!ALIAS.new_roles)ALIAS.new_roles=[];
    if(ALIAS.new_roles.indexOf(name)<0)ALIAS.new_roles.push(name);
    ROLE_DIRTY=true;
    ROLE_EV[name]=1;
    writeJson(aliasPath(),ALIAS).catch(function(){});
    renderRoleGrid();
    stat('已新建空角色「'+name+'」；到「样章对白检查」把对应台词改到它，角色表就会统计','var(--ok)');
  }
  function deleteRoleManual(name){
    name=String(name||'').trim();
    if(!ALIAS.new_roles)return;
    var i=ALIAS.new_roles.indexOf(name);
    if(i<0)return;
    ALIAS.new_roles.splice(i,1);
    ROLE_DIRTY=true;
    writeJson(aliasPath(),ALIAS).catch(function(){});
    renderRoleGrid();
    stat('已删除空角色「'+name+'」','var(--ok)');
  }
  function renameRole(old,nw){
    if(!CAST)return;
    Object.keys(CAST.chapters||{}).forEach(function(t){
      var ch=CAST.chapters[t]||{};
      (ch.cast||[]).forEach(function(e){if(e&&e.name===old)e.name=nw;});
      var bl=ch.blocks||{};
      Object.keys(bl).forEach(function(ln){
        var b=bl[ln]||{};
        if(b.pred===old)b.pred=nw;
        if(b.suggest===old)b.suggest=nw;
        if(b.cand&&b.cand.length)b.cand=b.cand.map(function(x){return x===old?nw:x;});
      });
    });
    var al=(ALIAS&&ALIAS.aliases)||{};
    Object.keys(al).forEach(function(k){
      var v=al[k]||{};
      if(((v.to)||k)!==old)return;
      if(k===old){
        delete al[k];
        v.to=nw;al[nw]=v;
      }else v.to=nw;
    });
    var asg=ACTORS.assign||{};
    if(asg[old]!==undefined){asg[nw]=asg[old];delete asg[old];}
    if(GENDERS[old]){GENDERS[nw]=GENDERS[old];delete GENDERS[old];}
    if(ROLE_COLORS[old]){ROLE_COLORS[nw]=ROLE_COLORS[old];delete ROLE_COLORS[old];}
    CAST_DIRTY=true;
    ROLE_DIRTY=true;
  }
  function setAliases(role,text){
    var want=String(text||'').split(/[；;、,，]/).map(function(x){return x.trim();})
      .filter(Boolean),bad=[];
    var al=ALIAS.aliases||(ALIAS.aliases={});
    aliasesOf(role).forEach(function(k){if(want.indexOf(k)<0)delete al[k];});
    want.forEach(function(k){
      if(k===role)return;
      if(roleNameTaken(k,role)){bad.push(k);return;}
      if(!al[k])al[k]={};
      al[k].to=role;
    });
    if(bad.length)stat('这些名字已经属于别的角色，没写进去：'+bad.join('、'),'var(--warn)');
    ROLE_DIRTY=true;
  }
  // 小传在表里是一整行文字，存盘拆回三段：年龄档认得出就当年龄，剩下的
  // 第一段性格、其余身份。用户改过就标 src=user，重跑不覆盖。
  function setBio(role,val){
    var parts=String(val||'').split(/[·|｜]/).map(function(x){return x.trim();})
      .filter(Boolean);
    var cur=profOf(role)||{};
    var row={age:cur.age||'',trait:'',ident:'',src:'user',
             samples:cur.samples||[]};
    if(parts.length&&BIO_AGES.indexOf(parts[0])>=0){row.age=parts.shift();}
    if(parts.length===1)row.trait=parts[0];
    else if(parts.length>=2){row.trait=parts[0];row.ident=parts.slice(1).join(' · ');}
    if(!row.age&&!row.trait&&!row.ident){
      stat('小传别空着：写「青年 · 性格 · 身份」，段之间用「·」隔开','var(--warn)');
      return;
    }
    PROFILE.roles[role]=row;
    ROLE_DIRTY=true;
  }
  function setDesc(role,val){
    Object.keys(CAST.chapters||{}).forEach(function(t){
      ((CAST.chapters[t]||{}).cast||[]).forEach(function(e){
        if(e&&e.name===role)e.desc=val;
      });
    });
    CAST_DIRTY=true;
    ROLE_DIRTY=true;
  }
  function setCell(r,c,val,silent){
    var row=ROLE_VIEW[r];if(!row)return;
    var col=ROLE_COLS[c],name=row.name;
    val=String(val==null?'':val).trim();
    if(col.ro)return;
    if(col.k==='name'){
      if(row.merged_from&&row.merged_from.length){
        stat('这个角色有手工合并的来源，先展开并「分离」后再改名','var(--warn)');return;
      }
      if(!val||val===name){if(!silent)renderRoleGrid();return;}
      // 改成已有的名字 = 把这两个人并成一个。从前一律按「角色名不能重复」拦掉，
      // 用户想把「老周」并进「周伯远」根本改不动（用户 12-01）。
      if(roleNameTaken(val,name))mergeRole(name,val);
      else renameRole(name,val);
    }else if(col.k==='alias'){
      setAliases(name,val);
    }else if(col.k==='actor'){
      if(!ACTORS.assign)ACTORS.assign={};
      // 已经填过演员的角色不能清空（包括龙套通过分组继承来的演员）。
      // 清空后画本/角色表会去掉演员、音效稿却保留旧前缀，三份稿会不一致。
      if(!val&&actorNameOf(name)){
        stat('「'+name+'」已经有声音演员了，不能清空；要换人，直接输入新的演员名','var(--warn)');
        if(!silent)renderRoleGrid();
        return;
      }
      if(val)ACTORS.assign[name]=val;else delete ACTORS.assign[name];
      ROLE_DIRTY=true;
    }else if(col.k==='gender'){
      if(val&&val!=='男'&&val!=='女'){
        stat('性别只能从下拉选「男」或「女」；没定选「未定」，画本里就不写','var(--warn)');
        if(!silent)renderRoleGrid();
        return;
      }
      if(val)GENDERS[name]=val;else delete GENDERS[name];
      ROLE_DIRTY=true;
    }else if(col.k==='bio'){
      setBio(name,val);
    }
    if(!silent)renderRoleGrid();
  }
  function editCell(r,c){
    // 性别列是单元格内的下拉，不再弹文本框
    var col=ROLE_COLS[c];
    if(!col||col.k==='gender')return;
    var grid=document.getElementById('roleGrid');
    var td=grid&&grid.querySelector('td[data-r="'+r+'"][data-c="'+c+'"]');
    if(!td||td.classList.contains('ro'))return;
    var row=ROLE_VIEW[r];if(!row)return;
    var cur=roleVal(r,c);
    td.classList.add('edit');
    td.innerHTML='<input type="text" value="'+escCast(cur)+'">';
    var inp=td.querySelector('input');
    inp.focus();inp.select();
    var done=false;
    function finish(ok){
      if(done)return;done=true;
      var v=ok?inp.value:null;
      td.classList.remove('edit');
      if(ok)setCell(r,c,v);
      else renderRoleGrid();
    }
    inp.onkeydown=function(ev){
      if(ev.key==='Enter'){ev.preventDefault();finish(true);}
      else if(ev.key==='Escape'){ev.preventDefault();finish(false);}
      else if(ev.key==='Tab'){
        ev.preventDefault();finish(true);
        ROLE_SEL={r0:r,c0:Math.min(c+1,ROLE_COLS.length-1),
                  r1:r,c1:Math.min(c+1,ROLE_COLS.length-1)};
        paintRoleSel();paintRoleFill();
      }
    };
    inp.onblur=function(){finish(true);};
  }
  function tsvOfSel(){
    var b=selBox();if(!b)return '';
    var out=[];
    for(var r=b.r0;r<=b.r1;r++){
      var line=[];
      for(var c=b.c0;c<=b.c1;c++)line.push(roleVal(r,c));
      out.push(line.join('\\t'));
    }
    return out.join('\\n');
  }
  function fillFromTSV(text){
    var b=selBox();if(!b)return;
    var rows=String(text||'').replace(/\\r\\n?/g,'\\n').replace(/\\n$/,'').split('\\n');
    var filled=0,skipped=0,blocked=0;
    rows.forEach(function(line,ri){
      var cells=line.split('\\t');
      if(cells.length===1&&line.indexOf(',')>=0)cells=line.split(',');
      cells.forEach(function(v,ci){
        var r=b.r0+ri,c=b.c0+ci;
        if(r>=ROLE_VIEW.length)return;
        if(c>=ROLE_COLS.length){skipped++;return;}
        var col=ROLE_COLS[c];
        if(col.lock||col.ro){blocked++;return;}
        if(!String(v==null?'':v).trim())return;
        setCell(r,c,v,true);filled++;
      });
    });
    if(filled)ROLE_DIRTY=true;
    renderRoleGrid();
    stat('填入 '+filled+' 格'+(blocked?('；角色名与别名只能一格一格改，跳过 '+blocked+' 格'):''),
         blocked?'var(--warn)':'var(--ok)');
  }
  // 关闭筛选菜单：连同那条「点别处就关」的监听一起摘掉。
  // 从前只在关的时候删、每次打开又加一条，点几次菜单就挂几条监听。
  var ROLE_FILTER_CLOSE=null;
  function hideRoleFilterPop(){
    var pop=document.getElementById('roleFilterPop');
    if(pop){pop.hidden=true;pop.removeAttribute('data-c');}
    if(ROLE_FILTER_CLOSE){
      document.removeEventListener('mousedown',ROLE_FILTER_CLOSE);
      ROLE_FILTER_CLOSE=null;
    }
  }
  function openRoleFilter(ci,th){
    var pop=document.getElementById('roleFilterPop');if(!pop)return;
    // 点的是刚打开的那一列 → 收起（同一处开关，不用去别处点一下）
    if(!pop.hidden&&pop.getAttribute('data-c')===String(ci)){hideRoleFilterPop();return;}
    var all=roleRowsAll(),cnt={},total=0;
    all.forEach(function(r){
      var v=String(r[ROLE_COLS[ci].k]==null?'':r[ROLE_COLS[ci].k]);
      cnt[v]=(cnt[v]||0)+1;total++;
    });
    var keys=Object.keys(cnt).sort(function(a,b){
      if(ROLE_COLS[ci].num)return (parseFloat(b)||0)-(parseFloat(a)||0);
      return a.localeCompare(b,'zh');
    });
    // 「显示全部」和「（空）」不能都靠空值 data-v 表达：空值那一项也是空串，
    // 点「（空）」会走进「取消筛选」的分支，表格纹丝不动（12-01 用户实测）。
    // 这里给「显示全部」一个独立标记 data-all，空值项照样走 data-v=""。
    // 未筛选时全部空心、「显示全部」高亮；筛起来之后只有命中的那一项实心。
    // 从前未筛选也把每一项画成实心点，看着像「同时在筛很多值」。
    var cur=ROLE_FILTER[ci];
    pop.innerHTML='<input class="rf-search" id="rfSearch" type="text" autocomplete="off" '+
      'placeholder="输入角色名/值筛选…"><div id="rfList"></div>';
    var list=pop.querySelector('#rfList');
    function paint(q){
      q=String(q||'').trim().toLowerCase();
      var shown=keys.filter(function(k){return !q||k.toLowerCase().indexOf(q)>=0;});
      var h='<div class="rf-item rf-all'+(cur==null?' on':'')+'" data-all="1">显示全部 '+
        '<span class="rf-n">'+total+'</span></div>';
      shown.forEach(function(k){
        var on=(cur!=null&&cur===k);
        h+='<div class="rf-item'+(on?' on':'')+'" data-v="'+escCast(k)+'">'+
          '<span>'+(on?'●':'○')+'</span>'+
          '<span>'+(k||'（空）')+'</span><span class="rf-n">'+cnt[k]+'</span></div>';
      });
      if(!shown.length)h+='<div class="rf-empty">没有匹配的值</div>';
      list.innerHTML=h;
      list.querySelectorAll('.rf-item').forEach(function(it){
        it.onclick=function(){
          if(it.getAttribute('data-all'))delete ROLE_FILTER[ci];
          else ROLE_FILTER[ci]=it.getAttribute('data-v')||'';
          hideRoleFilterPop();renderRoleGrid();
        };
      });
    }
    paint('');
    var search=pop.querySelector('#rfSearch');
    if(search){
      search.oninput=function(){paint(search.value);};
      search.onkeydown=function(ev){
        if(ev.key==='Escape'){ev.preventDefault();hideRoleFilterPop();}
        else if(ev.key==='Enter'){ev.preventDefault();var first=list.querySelector('.rf-item[data-v]');if(first)first.click();}
      };
    }
    pop.setAttribute('data-c',ci);
    var r=th.getBoundingClientRect();
    pop.style.left=Math.max(8,Math.min(r.left,innerWidth-196))+'px';
    pop.style.top=(r.bottom+4)+'px';
    pop.hidden=false;
    if(search)setTimeout(function(){search.focus();},0);
    // 点别处关闭；但点表头不关——表头自己的 mousedown 会开/收，
    // 这里再关一次就等于「刚打开就被关掉」（用户 12-01：筛完想再筛一次，点表头没反应）。
    if(ROLE_FILTER_CLOSE)document.removeEventListener('mousedown',ROLE_FILTER_CLOSE);
    ROLE_FILTER_CLOSE=function(ev){
      if(pop.contains(ev.target))return;
      var t2=ev.target&&ev.target.closest?ev.target.closest('th'):null;
      if(t2&&t2.getAttribute('data-c')!=null)return;
      hideRoleFilterPop();
    };
    document.addEventListener('mousedown',ROLE_FILTER_CLOSE);
  }
  // 无引擎通道时也能把表格渲染出来对版式（与 __loadReview 同类，不影响正常使用）
  window.__rolePreview=function(o){
    o=o||{};
    CAST=o.cast||{chapters:{}};
    ACTORS={version:1,assign:o.actors||{},unknown:o.unknown||[]};
    GENDERS=o.genders||{};ROLE_COLORS=o.colors||{};
    ALIAS=o.alias||{aliases:{},manual:{},new_roles:[]};
    if(!ALIAS.manual)ALIAS.manual={};
    if(!Array.isArray(ALIAS.new_roles))ALIAS.new_roles=[];
    if(o.pane)showPane(o.pane);
    renderRoleGrid();roleGridEvents();
    return roleRowsAll().length;
  };
  function roleGridEvents(){
    var grid=document.getElementById('roleGrid');
    if(!grid||grid.getAttribute('data-bound'))return;
    grid.setAttribute('data-bound','1');
    var dragging=false,anchor=null;
    grid.addEventListener('mousedown',function(ev){
      // 性别下拉要自己接住点击，不能被单元格选择逻辑 preventDefault 掉
      if(ev.target.closest&&ev.target.closest('select.gsel'))return;
      // 合并/新建角色的输入框和按钮也自己处理，别触发表格选区
      if(ev.target.closest&&ev.target.closest('input[data-mergeto],input[data-newrole]'))return;
      var cb=ev.target.closest?ev.target.closest('button[data-createrole]'):null;
      if(cb){
        var ni=cb.parentNode?cb.parentNode.querySelector('input[data-newrole]'):null;
        createRoleManual(ni?ni.value:'');
        ev.preventDefault();return;
      }
      var db=ev.target.closest?ev.target.closest('button[data-delnewrole]'):null;
      if(db){deleteRoleManual(db.getAttribute('data-delnewrole'));ev.preventDefault();return;}
      var mb=ev.target.closest?ev.target.closest('button[data-mergefrom]'):null;
      if(mb){
        var from=mb.getAttribute('data-mergefrom');
        var inp=mb.parentNode?mb.parentNode.querySelector('input[data-mergeto]'):null;
        mergeRoleManual(from,inp?inp.value:'');
        ev.preventDefault();return;
      }
      var sb=ev.target.closest?ev.target.closest('button[data-splitfrom]'):null;
      if(sb){splitRoleManual(sb.getAttribute('data-splitfrom'));ev.preventDefault();return;}
      var th=ev.target.closest?ev.target.closest('th'):null;
      if(th){openRoleFilter(+th.getAttribute('data-c'),th);ev.preventDefault();return;}
      var tg=ev.target.closest?ev.target.closest('.ev-tog'):null;
      if(tg){toggleEv(tg.getAttribute('data-ev'));ev.preventDefault();return;}
      var gb=ev.target.closest?ev.target.closest('button[data-setg]'):null;
      if(gb){setGenderQuick(gb.getAttribute('data-name'),gb.getAttribute('data-setg'));
             ev.preventDefault();return;}
      var td=ev.target.closest?ev.target.closest('td[data-r]'):null;
      if(!td)return;
      if(td.classList.contains('edit'))return;
      var r=+td.getAttribute('data-r'),c=+td.getAttribute('data-c');
      if(ev.shiftKey&&ROLE_SEL){
        ROLE_SEL.r1=r;ROLE_SEL.c1=c;
      }else{
        ROLE_SEL={r0:r,c0:c,r1:r,c1:c};
        anchor={r:r,c:c};
      }
      dragging=true;
      paintRoleSel();paintRoleFill();
      ev.preventDefault();
    });
    grid.addEventListener('mousemove',function(ev){
      if(!dragging||!anchor)return;
      var td=ev.target.closest?ev.target.closest('td[data-r]'):null;
      if(!td)return;
      var r=+td.getAttribute('data-r'),c=+td.getAttribute('data-c');
      if(r===ROLE_SEL.r1&&c===ROLE_SEL.c1)return;
      ROLE_SEL.r0=anchor.r;ROLE_SEL.c0=anchor.c;ROLE_SEL.r1=r;ROLE_SEL.c1=c;
      paintRoleSel();
    });
    document.addEventListener('mouseup',function(){dragging=false;anchor=null;paintRoleFill();});
    // 点表格以外的地方、按 Esc 都取消选中：红点不该一直挂在屏幕上（用户 12-01）
    document.addEventListener('mousedown',function(ev){
      if(!ROLE_SEL||ROLE_FILL_DRAG)return;
      var el=ev.target;
      if(el&&el.closest&&(el.closest('#roleGrid')||el.closest('#roleFilterPop')))return;
      clearRoleSel();
    },true);
    document.addEventListener('keydown',function(ev){
      if(ev.key!=='Escape'||!ROLE_SEL)return;
      if(ev.target&&ev.target.tagName==='INPUT')return;
      clearRoleSel();
    });
    // 表格自己滚（.role-grid-wrap）不冒泡到 window，只能在捕获阶段接；
    // 滚动后重画红点，它才会跟着单元格走（用户 12-01：红点浮在原地）。
    document.addEventListener('scroll',function(){
      if(ROLE_SEL&&!ROLE_FILL_DRAG)paintRoleFill();
    },true);
    grid.addEventListener('change',function(ev){
      var sel=ev.target.closest?ev.target.closest('select.gsel'):null;
      if(!sel)return;
      setCell(+sel.getAttribute('data-r'),+sel.getAttribute('data-c'),sel.value);
    });
    grid.addEventListener('dblclick',function(ev){
      if(ev.target.closest&&ev.target.closest('select.gsel'))return;
      var td=ev.target.closest?ev.target.closest('td[data-r]'):null;
      if(!td)return;
      editCell(+td.getAttribute('data-r'),+td.getAttribute('data-c'));
    });
    grid.addEventListener('keydown',function(ev){
      if(ev.target.tagName==='INPUT'||ev.target.tagName==='SELECT')return;
      var b=selBox();if(!b)return;
      var r=b.r1,c=b.c1,moved=false;
      if(ev.key==='ArrowDown'){r=Math.min(r+1,ROLE_VIEW.length-1);moved=true;}
      else if(ev.key==='ArrowUp'){r=Math.max(r-1,0);moved=true;}
      else if(ev.key==='ArrowRight'){c=Math.min(c+1,ROLE_COLS.length-1);moved=true;}
      else if(ev.key==='ArrowLeft'){c=Math.max(c-1,0);moved=true;}
      else if(ev.key==='Enter'){editCell(b.r0,b.c0);ev.preventDefault();return;}
      else if(ev.key==='Tab'){c=Math.min(c+1,ROLE_COLS.length-1);moved=true;}
      if(moved){
        ev.preventDefault();
        ROLE_SEL={r0:r,c0:c,r1:r,c1:c};
        paintRoleSel();paintRoleFill();
      }
    });
    grid.addEventListener('copy',function(ev){
      if(!ROLE_SEL)return;
      ev.preventDefault();
      var t=tsvOfSel();
      if(ev.clipboardData){ev.clipboardData.setData('text/plain',t);}
      stat('已复制 '+t.split('\\n').length+' 行','var(--ok)');
    });
    grid.addEventListener('paste',function(ev){
      if(!ROLE_SEL)return;
      ev.preventDefault();
      var t=(ev.clipboardData&&ev.clipboardData.getData('text/plain'))||'';
      if(t)fillFromTSV(t);
    });
  }

  function renderCast(){
    if(!CAST)return;
    var s=CAST.stats||{},manual=castManualCount();
    var head=document.getElementById('castLineHead');
    if(head)head.textContent=(s.discovered
      ? '样章对白检查：角色是从正文里发现的候选，可能漏人或认错——每一句都看一遍，行末的角色框里选或手输新名字；'
        + '龙套选「龙套（男）/（女）/龙套」（判不出性别的用不带括号的「龙套」），纯音效选「音效」（这行就不算人说话了），改完点保存。'
      : '样章对白检查：规则确定的已自动写好，剩下的看一段来回对白就知道谁在说，不对的直接改；'
        + '每行角色都能就地改，龙套与纯音效也有对应选项。');
    var box=document.getElementById('castStats');
    var inferred=Math.max(0,(s.filled||0)-(s.rule||0));
    if(box)box.innerHTML='对白块 <b>'+(s.dialogue||s.blocks||0)+'</b> ｜ 规则自动 <b>'+(s.rule||0)+
      '</b> ｜ 交替推断 <b>'+inferred+'</b> ｜ 待你改 <b>'+manual+'</b>';
    var nv=document.getElementById('navLine');
    if(nv){
      // 一句都不用改 = 这一关过了。成品已经出过（stage=delivered）也算过了——
      // 用户重开项目看到「395」会以为还要再逐句过一遍（用户 12-01）。
      // 真有没定的，把条数放进 title，点进去照样能看到。
      var okLine=!!(CAST&&PROJ&&PROJ.cast_all===true&&(!manual||PROJ.stage==='delivered'));
      nv.textContent=okLine?'已完成':(CAST?(manual||''):'');
      nv.className='n'+(okLine?' done':'');
      nv.title=(manual&&okLine)?('还有 '+manual+' 句没定，点进来可以逐句改'):'';
    }
    paintCastFoot();
    renderRoleGrid();roleGridEvents();
    var sel=document.getElementById('castChapter');
    var keys=Object.keys(CAST.chapters);
    if(!sel||!keys.length)return;
    var ch=CAST.chapters[sel.value]||CAST.chapters[keys[0]]||{};
    var blocks=ch.blocks||{},turns=ch.turns||[],host=document.getElementById('castTurns');
    if(!host)return;
    if(!turns.length){host.innerHTML='<div class="cast-empty">这一章没有对白。</div>';return;}
    var names=(ch.cast||[]).map(function(e){return e.name;}).filter(Boolean),h=[];
    turns.forEach(function(t,ti){
      h.push('<div class="cast-turn'+(t.auto?' done':'')+'" data-turn="'+ti+'">');
      // 只显示这一段有几句来回，不放「确认整段」这种按钮：
      // 判断错了用户会直接改，判断对了也没什么要确认的。
      h.push('<div class="cast-turn-head">回合 '+(t.id||ti+1)+' · '+t.lines.length+' 块</div>');
      t.lines.forEach(function(ln){
        var b=blocks[String(ln)]||{},opts=[];
        (b.cand||[]).concat(names,[b.pred,b.suggest]).forEach(function(n){
          if(n&&n!=='未定'&&opts.indexOf(n)<0)opts.push(n);
        });
        if(!opts.length)opts.push('未定');
        var who=b.kind==='system'?'系统':((b.pred&&b.pred!=='未定')?b.pred:
                ((b.suggest&&b.suggest!=='未定')?b.suggest:'未定'));
        // 角色表用 manualCanon 应用了手工合并，对白检查从前不用，同一句在
        // 角色表里叫「高等精灵」、在对白检查里还叫「小男孩」——用户以为手工
        // 合并被重判盖掉了（12-10）。显示层统一走同一张表。
        if(who!=='未定'&&who!=='系统')who=manualCanon(who)||who;
        var full=CASTTEXT[String(ln)]||b.text||'';
        h.push('<div class="cast-line"><span class="ln">L'+ln+'</span>');
        h.push('<span class="cast-tx tx" data-line="'+ln+'" style="color:'+castColor(who)+'">'+escCast(full)+'</span>');
        h.push('<label>角色<input data-role="'+ln+'" value="'+escCast(who)+'" placeholder="未定"></label>');
        var tag=b.auto?'已定':(b.source==='龙套'?'龙套':(b.source==='回合推断'?'推断':(b.source==='交叉建议'?'交叉':(who!=='未定'?'建议':'待定'))));
        h.push('<span class="auto">'+tag+'</span></div>');
      });
      h.push('</div>');
    });
    host.innerHTML=h.join('');
    // 角色框一个选择就够：写 pred，并同步行内标注（龙套男女 / 音效清空）。
    // 点开先弹整张角色表（建议置顶）——不是每个人都记得住名字；原生 datalist 会按
    // 框里已有的字过滤，正好把「龙套／音效」全滤掉，所以不用它（用户 11-28 实测）。
    host.querySelectorAll('input[data-role]').forEach(function(el){
      el.onfocus=function(){openRolePop(el);};
      el.onclick=function(){openRolePop(el);};
      el.oninput=function(){openRolePop(el);};
      el.onblur=function(){setTimeout(closeRolePop,180);};
      el.onchange=function(){
        var ln=el.getAttribute('data-role'),who=el.value||'未定';
        var card=el.closest('.cast-turn');
        var b=blocks[String(ln)];
        if(b){b.pred=(who==='音效'?'未定':who);b.source='人工';b.auto=true;}
        syncLineRole(ln,who);
        var tx=card?card.querySelector('.cast-tx[data-line="'+ln+'"]'):null;
        if(tx)tx.style.color=castColor(who);
        stat('已改 L'+ln+(who==='音效'?'（已清说话人）':'')+'；点保存写盘','var(--ok)');
      };
    });
  }
  // 保存前把页面上的角色框落回数据：用户没改也要固化，否则只显示建议、没定的块
  // 存盘后还是「未定」。但只有真改过才标 source=人工——示例池靠这个判断
  // 「哪几处是模型选错的」，把没动的也标人工，示例就全废了。
  function syncRoleInputs(){
    var sc=document.getElementById('castChapter'),title=sc?sc.value:'';
    var ch=(CAST&&CAST.chapters&&CAST.chapters[title])||null;
    if(!ch||!ch.blocks)return;
    document.querySelectorAll('#castTurns input[data-role]').forEach(function(el){
      var ln=el.getAttribute('data-role'),who=el.value||'未定';
      var b=ch.blocks[String(ln)];if(!b)return;
      var now=(who==='音效'?'未定':who);
      var was=(b.pred&&b.pred!=='未定')?b.pred:
              ((b.suggest&&b.suggest!=='未定')?b.suggest:'未定');
      // 框里显示的是合并后的名字，数据里还是旧名；两边先折到同一张表再比，
      // 否则用户没动过也会被当成「人工改过」，把干净的建议标成人工（12-10）。
      if(was!=='未定'&&was!=='系统')was=manualCanon(was)||was;
      b.pred=now;
      if(now!==was){b.source='人工';CAST_DIRTY=true;}
      syncLineRole(ln,who);
    });
  }
  // ===== 选段标注：双击整句 / 拖选短语 → 对白 / OS / 演员录制 =====
  function castOffset(el,node,off){
    var r=document.createRange();r.setStart(el,0);r.setEnd(node,off);
    return r.toString().length;
  }
  function castSentence(text,pos){
    var start=0,end=text.length,i,punct='。？！；!?;…';
    for(i=pos-1;i>=0;i--){if(punct.indexOf(text.charAt(i))>=0){start=i+1;break;}}
    for(i=pos;i<text.length;i++){if(punct.indexOf(text.charAt(i))>=0){end=i+1;break;}}
    return {start:start,end:end};
  }
  function castPick(whole){
    var s=window.getSelection();
    if(!s||s.rangeCount<1||(!whole&&s.isCollapsed))return null;
    var rg=s.getRangeAt(0),el=s.anchorNode;
    while(el&&el!==document){
      if(el.nodeType===1&&el.classList&&el.classList.contains('cast-tx'))break;
      el=el.parentNode;
    }
    if(!el||!el.hasAttribute('data-line'))return null;
    var endEl=s.focusNode;
    while(endEl&&endEl!==document){
      if(endEl.nodeType===1&&endEl.classList&&endEl.classList.contains('cast-tx'))break;
      endEl=endEl.parentNode;
    }
    if(endEl!==el)return null;                 // 不跨行选，范围按单行字符偏移存
    var text=el.textContent||'',pos=castOffset(el,rg.startContainer,rg.startOffset),a,b;
    if(whole){var q=castSentence(text,pos);a=q.start;b=q.end;}
    else{a=pos;b=castOffset(el,rg.endContainer,rg.endOffset);if(b<a){var t=a;a=b;b=t;}}
    if(b<=a)return null;
    return {line:parseInt(el.getAttribute('data-line'),10),start:a,end:b,text:text.slice(a,b)};
  }
  function castNotePick(whole){
    var got=castPick(whole);if(!got)return;
    castSel=got;
    var who=document.getElementById('castSelWho');
    if(who)who.textContent='L'+got.line+'：'+got.text.slice(0,60)+(got.text.length>60?'…':'');
    // 预填这一行现在的判断：多数时候只改类型，不用重打名字。
    var rl=document.getElementById('castAnnRole');
    if(rl&&!rl.value){
      var title=(document.getElementById('castChapter')||{}).value||'';
      var ch=(CAST&&CAST.chapters)?CAST.chapters[title]:null;
      var b=(ch&&ch.blocks&&ch.blocks[String(got.line)])||{};
      var cur=(b.pred&&b.pred!=='未定')?b.pred:
              ((b.suggest&&b.suggest!=='未定')?b.suggest:'');
      if(cur)rl.value=cur;
    }
    var pop=document.getElementById('castSelPop');
    if(pop)pop.hidden=false;
    if(rl)rl.focus();
  }
  function closeCastSel(){
    var pop=document.getElementById('castSelPop');
    if(pop)pop.hidden=true;
  }
  function renderCastAnns(){
    var box=document.getElementById('castAnns');if(!box)return;
    var sc=document.getElementById('castChapter'),title=sc?sc.value:'';
    var list=(CASTANN.annotations||[]).map(function(a,i){return {a:a,i:i};})
      // 行内标注就在「回合」里显示，别在这里再列一遍。
      .filter(function(x){return (!title||x.a.chapter===title)&&x.a.source!=='行内';});
    if(!list.length){box.innerHTML='<div class="cast-hint">本章还没有选段标注。</div>';return;}
    box.innerHTML=list.map(function(x){
      var a=x.a;
      return '<div class="cast-ann"><span class="ca-k">L'+a.line+' · '+escCast(a.kind||'')
        +' · '+escCast(a.role||'未定')+'</span>'
        +'<span class="ca-t">'+escCast(a.text||'')+'</span>'
        +'<button type="button" class="btn btn-ghost" data-ai="'+x.i+'">移除</button></div>';
    }).join('');
  }
  (function bindCastSelection(){
    var host=document.getElementById('castTurns');
    if(host){
      host.addEventListener('dblclick',function(){castNotePick(true);});
      host.addEventListener('mouseup',function(){castNotePick(false);});
    }
    var box=document.getElementById('castAnns');
    if(box)box.onclick=function(e){
      var b=e.target&&e.target.closest?e.target.closest('[data-ai]'):null;
      if(!b)return;
      var i=parseInt(b.getAttribute('data-ai'),10);
      if(!isNaN(i)&&CASTANN.annotations[i]){
        CASTANN.annotations.splice(i,1);renderCastAnns();
        stat('已移除这条选段标注，记得保存','var(--ok)');
      }
    };
    var add=document.getElementById('castAnnAdd');
    if(add)add.onclick=function(){
      if(!castSel){stat('先在正文里双击整句，或拖选一段','var(--warn)');return;}
      var kd=document.getElementById('castAnnKind'),rl=document.getElementById('castAnnRole'),
          sc=document.getElementById('castChapter');
      var kind=kd?kd.value:'对白',role=rl?rl.value:'',title=sc?sc.value:'';
      var ch=CAST&&CAST.chapters?CAST.chapters[title]:null;
      if(!role&&ch){
        var b=ch.blocks&&ch.blocks[String(castSel.line)];
        if(b&&b.pred&&b.pred!=='未定')role=b.pred;
      }
      var level='';
      (ch&&ch.cast||[]).forEach(function(e){if(e.name===role)level=e.level||'';});
      CASTANN.annotations.push({id:'u'+Date.now(),chapter:title,line:castSel.line,
        start:castSel.start,end:castSel.end,kind:kind,role:role,level:level,
        text:castSel.text,source:'人工',note:''});
      castSel=null;renderCastAnns();
      var hint=document.getElementById('castSelHint');
      if(hint)hint.textContent='已标注；点保存写盘。';
      stat('已标注这段：'+kind+(role?' · '+role:''),'var(--ok)');
    };
  })();
  // 桥接层单条消息上限 1MB（native-sdk bridge.max_message_bytes）：超过就整条被拒
  // 「Bridge request is too large」。角色判定.json 4.7MB，从前每次保存都整份写，
  // 必然失败——而失败只写进底部状态栏，用户看到的就是「点了没反应」（12-01）。
  // 桥接层单条消息上限 1MB，而且是**UTF-8 字节**（native-sdk bridge.max_message_bytes）。
  // 注意不能拿 text.length 当大小：一个汉字 3 字节，4.7MB 的文件按字符算只有 1.6M，
  // 看着没超，实际早就超了。所有判断都走 byteLen。
  var WRITE_LIMIT=900*1024;   // 保守阈值，留出 JSON 转义与 path 的余量
  var SHARD_BYTES=640*1024;   // 每片实际字节数
  function byteLen(s){
    try{return new TextEncoder().encode(s).length;}
    catch(e){var n=0;for(var i=0;i<s.length;i++){var c=s.charCodeAt(i);
      n+=c<0x80?1:(c<0x800?2:3);}return n;}
  }
  // 超过桥接上限就别写：被拒的提示是英文错误码，用户看不懂；这里给中文原因。
  // 传 {path,text} 而不是两个位置参数：发布闸门按 path:xxxPath(),text:JSON.stringify(XXX
  // 认「台账/角色表确实写回」，写法变了闸门就误报缺失。
  function writeCapped(req,label){
    var text=req&&req.text;
    if(text&&byteLen(text)>WRITE_LIMIT){
      stat((label||'这份数据')+'太大（'+(byteLen(text)/1048576).toFixed(1)
        +'MB），超出单次写盘上限，这次没写回','var(--warn)');
      return Promise.resolve(false);
    }
    return native('migao.fs.writeText',{path:req.path,text:text});
  }
  // 按 UTF-8 字节切片，切点回退到字符边界（续字节形如 10xxxxxx），
  // 否则会把一个汉字切两半，拼回来是乱码。
  function splitByBytes(text,maxBytes){
    var enc=new TextEncoder(),dec=new TextDecoder(),buf=enc.encode(text);
    var out=[],i=0;
    while(i<buf.length){
      var end=Math.min(i+maxBytes,buf.length);
      while(end<buf.length&&(buf[end]&0xC0)===0x80)end--;
      if(end<=i)end=Math.min(i+maxBytes,buf.length);
      out.push(dec.decode(buf.subarray(i,end)));
      i=end;
    }
    return out;
  }
  // 几 MB 的角色判定只能切开写：桥接层单条消息 1MB 上限，整份必被拒。
  // 引擎入口会把分片拼回（migao_engine.merge_cast_shards）；索引最后写，
  // 引擎只认索引齐的那一次，写一半不会把原档弄坏。
  function writeCastShards(text){
    var dir=pjoin(PROJ.project_dir,'角色判定.分片');
    var parts=splitByBytes(text,SHARD_BYTES),chain=Promise.resolve();
    for(var i=0;i<parts.length;i++){
      (function(i){
        chain=chain.then(function(){
          return native('migao.fs.ensureDir',{path:dir});
        }).then(function(){
          return native('migao.fs.writeText',{
            path:pjoin(dir,('00'+i).slice(-3)+'.json'),text:parts[i]});
        });
      })(i);
    }
    return chain.then(function(){
      return writeJson(pjoin(PROJ.project_dir,'角色判定.分片.json'),
        {v:1,n:parts.length,bytes:byteLen(text)});
    });
  }
  // light=true：只写小文件，不写几 MB 的「角色判定.json」。
  // 角色页能改的是演员/性别/小传/别名，分别落在各自的小文件里；只有改名、描述、
  // 对白归属会动 cast 本体，靠 CAST_DIRTY 兜住，不会因为省一次写盘把改动丢掉。
  function saveCast(opts){
    opts=opts||{};
    if(!CAST||!PROJ){
      stat((JOB.busy&&JOB.step==='cast')
        ? '全书角色正在后台判，判完这里自动变成全书角色，不用再点'
        : '角色判定还没跑完，先等它结束','var(--warn)');
      return Promise.resolve(false);
    }
    syncRoleInputs();
    var txt=null;
    if(CAST_DIRTY||!opts.light){
      try{txt=JSON.stringify(CAST,null,2);}catch(e){txt=null;}
    }
    var castBig=!!(txt&&byteLen(txt)>WRITE_LIMIT);
    var castWrite=!txt?Promise.resolve()
      :(castBig?writeCastShards(txt)
               :native('migao.fs.writeText',{path:castPath(),text:txt}));
    return castWrite
      .then(function(){
        return writeCapped({path:castAnnPath(),text:JSON.stringify(CASTANN,null,2)},'对白标注');
      })
      .then(function(){
        return writeCapped({path:aliasPath(),text:JSON.stringify(ALIAS,null,2)},'称呼对应表');
      })
      .then(function(){
        return writeJson(genderPath(),Object.assign({},GENRAW,{version:1,genders:GENDERS}));
      })
      .then(function(){
        var cols={};
        Object.keys(ROLE_COLORS).forEach(function(k){cols[k]=ROLE_COLORS[k];});
        return writeJson(colorPath(),{version:1,colors:cols});
      })
      .then(function(){
        return writeCapped({path:profilePath(),text:JSON.stringify(PROFILE,null,2)},'角色档案');
      })
      .then(function(){return saveActors();})
      .then(function(){
        var dirty=ROLE_DIRTY||CAST_DIRTY;
        ROLE_DIRTY=false;CAST_DIRTY=false;
        var f=(PROJ&&PROJ.files)||{};
        var hasDocs=!!(f['画本.docx']||f['角色表.xlsx']||f['成品']);
        if(dirty&&hasDocs)PROJ.sync_pending=true;
        function afterSave(){
          paintSyncButton();
          stat(castBig?'已保存（角色很多，分几段保存，下次同步会自动拼好）':'已保存','var(--ok)');
          return true;
        }
        if(dirty&&hasDocs)
          return writeProjectFile().catch(function(){}).then(afterSave);
        return afterSave();
      })
      .catch(function(e){stat('保存失败：'+(e&&e.message||e),'var(--bad)');return false;});
  }
  // 页脚说明：只在「全书还没判」时露出判全书的入口，平时它是一行小字。
  function paintCastFoot(){
    // 两页各有一条页脚说明：角色页讲「谁是谁」，对白页讲「每句归谁」。
    // 以前两条都用 id=castFootNote，getElementById 只命中第一个，对白页那条永远不变。
    var el=document.getElementById('castFootNote'),el2=document.getElementById('castLineFootNote');
    var g=document.getElementById('castGen');
    var rb=document.getElementById('castRebuild');
    if(!el)return;
    // 规则升级不再自动作废缓存（12-12 用户定）：判不判这本书由用户自己点。
    // 有判定结果就在页脚露「重判」入口，要不要按新规则重跑由用户决定。
    var partial=!!(PROJ&&PROJ.cast_all!==true);
    if(rb){
      // 只判了样章时对白页已经有「全书角色还没判 · 现在判完」，那是同一件事，
      // 角色页不再重复放一个重判入口。同步按钮出现时也收起来（同步会先整份保存）。
      var syncOn=!!(document.getElementById('roleSync')&&!document.getElementById('roleSync').hidden);
      rb.hidden=!(CAST&&!partial)||syncOn;
      rb.textContent='重判全书'+(CAST&&CAST.version?('（当前结果 v'+CAST.version+'）'):'');
    }
    var n=(CAST&&CAST.scope&&CAST.scope.length)||0;
    if(el)el.textContent='确认完点右边保存；保存后进下一步，逐句看对白归谁。';
    if(partial){
      if(el2)el2.textContent=(n?('这次只判了前 '+n+' 章；'):'全书角色还没判；')
        +'全书角色判完才能出成品。';
      if(g){
        g.hidden=false;
        g.textContent='全书角色还没判 · 现在判完';
        g.onclick=castRunAll;
      }
    }else{
      if(el2)el2.textContent='改完点右边保存；保存后进下一步看音效与音乐。';
      if(g)g.hidden=true;
    }
  }
  function castRunAll(){
    // 建工程时先在后台判样章：别让用户再点一次撞引擎的文件锁。
    if(JOB.busy&&JOB.step==='cast'){stat('角色判定正在跑，等它结束再点','var(--warn)');return;}
    // 判全书：样章只判前几章，这一步才把剩下几百章判完，判完才有画本与角色表。
    if(PROJ){PROJ.settings=PROJ.settings||{};PROJ.settings.cast_scope='all';}
    (PROJ?writeProjectFile():Promise.resolve()).then(function(){runJob('cast');})
      .catch(function(){runJob('cast');});
  }
  function castRebuildAll(){
    // 规则升级后要按新规则重判：写一次 cast_force，引擎跑完自己把它清掉，
    // 免得以后每次跑角色确认都重算全书。原文没变时缓存照常可用，只有点了这里才重算。
    if(JOB.busy&&JOB.step==='cast'){stat('角色判定正在跑，等它结束再点','var(--warn)');return;}
    if(!PROJ){stat('先建一个项目','var(--warn)');return;}
    if(!CAST){stat('还没有角色判定结果，直接点「现在判完」就行','var(--warn)');return;}
    var n=Object.keys((CAST&&CAST.chapters)||{}).length;
    if(!confirm('按当前规则把全书重新判一遍？\\n共 '+n+' 章，要跑一阵；你改过的角色名、演员、性别、小传都会保留，只重算每句对白归谁。'))return;
    PROJ.settings=PROJ.settings||{};
    PROJ.settings.cast_scope='all';
    PROJ.settings.cast_force=true;
    writeProjectFile().then(function(){runJob('cast');})
      .catch(function(){runJob('cast');});
  }
  var castRebuildBtn=document.getElementById('castRebuild');
  if(castRebuildBtn)castRebuildBtn.onclick=castRebuildAll;
  var _csc=document.getElementById('castSelClose');
  if(_csc)_csc.onclick=closeCastSel;
  var _csp=document.getElementById('castSelPop');
  if(_csp)_csp.onclick=function(ev){if(ev.target===_csp)closeCastSel();};
  var castSaveBtn=document.getElementById('castSave');
  if(castSaveBtn)castSaveBtn.onclick=function(){
    // 只有对白检查页会改 pred（角色判定.json），角色页不必陪它写一遍 4.7MB。
    return saveCast({light:activePane()!=='castline'});
  };
  // 整张角色表就是编辑面：导入分配表只是批量填「声音演员」这一列。
  var rolePickBtn=document.getElementById('roleActorPick');
  if(rolePickBtn)rolePickBtn.onclick=function(){
    if(!PROJ){stat('先建一个项目，再把分配表导进来','var(--warn)');return;}
    native('native-sdk.dialog.openFile',{title:'选演员分配表（CSV：角色,演员）',allowMultiple:false})
      .then(function(files){
        var p=files&&files[0];if(!p)return;
        if(/\.(xlsx|xls)$/i.test(p)){
          stat('xlsx 先在 Excel 里「另存为 CSV UTF-8」再导；也可以直接从表里复制两列贴进来','var(--warn)');
          return;
        }
        return native('migao.fs.readText',{path:p}).then(function(r){
          if(!r||!r.ok)throw new Error('read-failed');
          if(String(r.text||'').indexOf('\uFFFD')>=0){
            stat('这个 CSV 不是 UTF-8，中文会乱码：在 Excel 里另存为「CSV UTF-8」，或直接复制两列贴进来','var(--warn)');
            return;
          }
          return actorImport(r.text);
        });
      }).catch(function(e){stat('导入失败：'+((e&&e.message)||e),'var(--warn)');});
  };
  var rolePasteBtn=document.getElementById('roleActorPaste');
  var rolePasteBox=document.getElementById('rolePasteBox');
  if(rolePasteBtn)rolePasteBtn.onclick=function(){
    if(rolePasteBox)rolePasteBox.hidden=!rolePasteBox.hidden;
    if(rolePasteBox&&!rolePasteBox.hidden){
      var ta=document.getElementById('rolePasteText');
      if(ta)ta.focus();
    }
  };
  var rolePasteGo=document.getElementById('rolePasteGo');
  if(rolePasteGo)rolePasteGo.onclick=function(){
    var ta=document.getElementById('rolePasteText');
    if(!ta||!ta.value.trim()){stat('先把两列贴进来','var(--warn)');return;}
    actorImport(ta.value).then(function(){
      ta.value='';
      if(rolePasteBox)rolePasteBox.hidden=true;
    });
  };
  // 同步：先落盘再让引擎重写画本。改了的格子在「同步」之前只存在内存里。
  var roleSyncBtn=document.getElementById('roleSync');
  if(roleSyncBtn)roleSyncBtn.onclick=function(){
    if(!PROJ||!CAST){roleNote('角色判定还没出，先跑一次','var(--warn)');return;}
    if(JOB.busy){roleNote('正在生成中，等这一步跑完再同步','var(--warn)');return;}
    roleNote('正在保存并准备同步，约 10 秒…','var(--ink-60)');
    // 先完整保存一次再同步：否则引擎读到的还是上一次保存的角色表，
    // 用户明明点了同步，文稿里却还是旧内容。
    saveCast().then(function(ok){
      if(!ok)return false;
      return firstOpenDoc().then(function(openDoc){
        if(openDoc){
          alert('「'+pathParts(openDoc)[1]+'」正在 Word 或 WPS 里打开。请先关闭这份文档，再点「同步到文稿」。');
          roleNote('文稿还开着：先关闭文档，再同步','var(--warn)');
          paintSyncButton();
          return false;
        }
        return runJob('render').then(function(started){
          paintSyncButton();
          return started;
        });
      });
    });
  };
  var castLineSaveBtn=document.getElementById('castLineSave');
  if(castLineSaveBtn)castLineSaveBtn.onclick=function(){return saveCast();};
  // 「补齐档案」= 判性别 + 取原文段落 + 写小传，写完顺手重写成品。
  // 12-01 用户点了没反应：一是前面 saveCast 先写 4.7MB「角色判定.json」，几秒里界面
  // 一点变化都没有；二是失败提示只写进底部状态栏，人在表格这里看不到。现在：
  // 点下去立刻回一句、只写小文件、任何一步出错都把原因写到表格正上方。
  function roleNote(html,color){
    var m=document.getElementById('roleMsg');
    if(m)m.innerHTML='<span style="color:'+(color||'var(--ink-60)')+'">'+html+'</span>';
    var s=document.getElementById('stat');
    if(s)s.textContent=String(m?m.textContent:html||'').slice(0,80);
  }
  function fillProfiles(){
    if(!PROJ){roleNote('先打开一个项目','var(--warn)');return;}
    if(!CAST){roleNote('角色判定还没出，先跑一次','var(--warn)');return;}
    if(JOB.busy){roleNote('正在生成中（'+((JOBDEF[JOB.step]||{}).t||JOB.step)+'），等这一步跑完再补齐','var(--warn)');return;}
    var missG=0,missB=0;
    roleRowsAll().forEach(function(r){
      if(r.needG)missG++;
      if(r.needB)missB++;
    });
    if(!missG&&!missB){roleNote('性别和小传都齐了','var(--ok)');return;}
    var btn=document.getElementById('roleGender');
    if(btn){btn.disabled=true;btn.textContent='正在补…';}
    roleNote('正在补齐：性别 '+(missG||0)+' 人、小传 '+(missB||0)+' 人（按设置走云端/本地，'
      +'一个书名下约 1 分钟，进度看弹窗）…','var(--ink-60)');
    saveCast({light:true}).then(function(){
      // 不单独开一步：外壳的 step 白名单编在 exe 里，加一步要重编整个外壳。
      // 走「同步」通道——先落标记文件，引擎看到就先判性别、取原文、写小传再重写成品。
      return writeJson(pjoin(PROJ.project_dir,'补全档案.json'),{v:1});
    }).then(function(){
      return runJob('render');
    }).then(function(started){
      if(started===false){
        roleNote('引擎没启动：看窗口底部那行提示（正在跑别的步骤/安装包不完整会这样）','var(--bad)');
        if(btn){btn.disabled=false;btn.textContent='补齐档案';}
      }
    }).catch(function(e){
      roleNote('补齐档案没跑起来：'+((e&&e.message)||e),'var(--bad)');
      if(btn){btn.disabled=false;btn.textContent='补齐档案';}
    });
  }
  // 用事件委托：这个按钮藏在工具条里，前面任何一段绑定抛错都会让 onclick 根本没挂上
  // （表现就是「点了完全没反应」）。委托不依赖绑定顺序，按钮在不在都能接住。
  document.addEventListener('click',function(ev){
    var t=ev.target;
    if(t&&t.id==='roleGender'&&!t.dataset.wired){ev.preventDefault();fillProfiles();}
  },true);
  // 底部主按钮：一个动作同时完成「保存 + 进下一步」，不用先存再切页（用户 11-28）。
  var castNextBtn=document.getElementById('castNext');
  if(castNextBtn)castNextBtn.onclick=function(){
    saveCast().then(function(){
      showPane('castline');renderCast();
      stat('已保存角色与称呼 → 接着逐句看对白归谁','var(--ok)');
    });
  };
  var castNext2Btn=document.getElementById('castNext2');
  if(castNext2Btn)castNext2Btn.onclick=function(){
    saveCast().then(function(){
      // 样章对白看完了：全书对白归属还没判就立刻接上（12-01 用户定）。
      // 它要跑一阵，用户先不用等——判完自动接样章评审，见 finishJob('cast')。
      if(PROJ&&PROJ.cast_all!==true&&!(JOB.busy&&JOB.step==='cast')){
        CAST_THEN_REVIEW=true;
        PROJ.settings=PROJ.settings||{};PROJ.settings.cast_scope='all';
        writeProjectFile().catch(function(){});
        runJob('cast',{silent:true});
        stat('全书对白正在后台判，判完自动出样章评审','var(--ink-60)');
        return;
      }
      if(!REVIEW||!REVIEW.ready||!REVIEW.count){runJob('review');return;}
      showPane('review');renderManuscript();
      stat('已保存对白 → 接着看样章的音效与音乐','var(--ok)');
    });
  };

  var reviewConfBtn=document.getElementById('reviewConfirm');
  if(reviewConfBtn)reviewConfBtn.onclick=function(){submitFeedback();};

  // ===== 项目状态显示 =====
  function normPath(s){
    s=String(s||'').toLowerCase();
    var bs=String.fromCharCode(92),out='';
    for(var i=0;i<s.length;i++){out+=(s.charAt(i)===bs?'/':s.charAt(i));}
    while(out.indexOf('//')>=0)out=out.split('//').join('/');
    return out;
  }
  function reviewMatchesProject(){
    var ps=primarySource();
    return !!(PROJ&&ps&&META&&META.script&&normPath(ps.path)===normPath(META.script));
  }
  function activePane(){
    var s=document.querySelector('main.content > section.pane.active');
    return s?String(s.id||'').replace('pane-',''):'';
  }
  function paintReviewGate(){
    var rv=document.getElementById('reviewWrap'),re=document.getElementById('reviewEmpty');
    var sb=document.getElementById('statsbar'),note=document.getElementById('reviewNote');
    var has=!!PROJ&&REVIEW.ready;
    if(rv)rv.hidden=!has;
    if(re)re.hidden=has;
    if(sb)sb.hidden=!has;
    if(re&&!has)renderReviewEmpty(re);
    else if(has&&rv&&!rv.querySelector('.ms-l'))renderManuscript();
  }
  // 空状态分两种：没项目 / 有项目但本项目还没出样章。后者要能把人推回流程里。
  function renderReviewEmpty(re){
    if(!PROJ){
      re.innerHTML='<b>还没有打开项目</b>用「文件 → 新建项目…」选一份原稿开始，评审会显示在这里。';
      return;
    }
    var bk=PROJ.book_name||PROJ.name;
    var why=REVIEW.stale?'（找到的评审数据不是按这份原稿算的，已忽略）':'';
    var toned=!!(PROJ.files&&PROJ.files['风格基调.json']);
    re.innerHTML='<b>本书还没有样章评审</b>'
      +'《'+esc(bk)+'》这个项目里还没有本项目的评审数据'+why+'。'
      +(toned?'风格与基调已经存好了，下一步是按它出样章。':'还没定风格与基调——先选，再出样章。')
      +'<div class="re-actions">'
      +(toned?'<button class="btn btn-primary" id="reGen">下一步：确认角色与对白</button>'
             :'<button class="btn btn-primary" id="reTone">先定风格与基调</button>')
      +'<button class="btn btn-outline" id="reReload">已生成，重新载入</button>'
      +'<button class="btn btn-outline" id="reManual">怎么生成样章</button></div>'
      +'<div class="re-hint">样章评审会写进本项目的 <code>评审/评审数据.json</code>，打开项目时自动读取；'
      +'换一本书不会看到上一本的稿子。</div>';
    var b1=document.getElementById('reTone');
    if(b1)b1.onclick=function(){showPane('tone');stat('先定风格与基调，再生成样章','var(--ink-60)');};
    var b1b=document.getElementById('reGen');
    if(b1b)b1b.onclick=function(){openNextStep('sample');};
    var b2=document.getElementById('reReload');
    if(b2)b2.onclick=function(){
      stat('正在重新读取本项目的评审数据…','var(--ink-60)');
      loadReviewForProject().then(function(ok){
        paintProject();
        if(ok){showPane('review');stat('已载入本项目的样章评审（'+REVIEW.count+' 条）','var(--ok)');}
        else stat('还是没找到本项目的评审数据：'+reviewDataPath(),'var(--warn)');
      });
    };
    var b3=document.getElementById('reManual');
    if(b3)b3.onclick=function(){showPane('manual');};
  }
  // 三页的顶部主按钮统一：各自页内一条（.cast-tools），位置相同。
  function paintTbActions(){
    var rt=document.getElementById('reviewTop');
    if(rt)rt.hidden=!(PROJ&&REVIEW.ready&&currentPane()==='review');
  }
  function paintProject(){
    var chip=document.getElementById('projChip'),pp=document.getElementById('projPath');
    var dn=document.getElementById('docname'),tb=document.getElementById('tbActions');
    var dc=document.getElementById('docCount');
    if(PROJ){
      if(chip){chip.textContent='项目：'+PROJ.name;chip.className='proj-chip on';chip.title=(primarySource()||{}).path||'';}
      // 左上角显示的是「书名」，不是项目名：书名可在风格基调编辑里改，改完这里跟着变
      if(dn)dn.textContent='《'+(PROJ.book_name||PROJ.name)+'》';
      if(dc){
        var txt='';
        if(PROJ.text_count!=null)txt='全文 '+fmtNum(PROJ.text_count)+' 字';
        // 额度只在米稿卡密用户下出现：QUOTA_INFO 由卡密签到/刷新填入，
        // 本地 4B 与自填 Key 用户走不到这里，也就不会看到任何扣费文案。
        var hasQ=!!(QUOTA_INFO&&QUOTA_INFO.remaining!=null);
        if(hasQ)txt+=(txt?' ':'')+'（'+fmtNum(QUOTA_INFO.remaining)+'字）';
        dc.textContent=txt;dc.hidden=!txt;
        dc.title=hasQ?'括号里是卡密剩余额度。额度按书稿总字数扣一次：同一本书重跑、重判、改演员都不会再扣；原文变长只补差额。':'';
      }
      if(pp){pp.textContent='项目 '+PROJ.project_dir;pp.title=PROJ.project_dir;}
    }else{
      if(chip){chip.textContent='未选原稿';chip.className='proj-chip';chip.title='文件 → 新建项目…';}
      // 还没建项目就不该有书名，也不该有处置按钮（它们属于评审界面）
      if(dn)dn.textContent='';
      if(dc){dc.textContent='';dc.hidden=true;}
      if(pp){pp.textContent='';pp.title='';}
    }
    // 处置按钮属于「本项目的评审」：没有本项目评审数据时不该出现
    paintTbActions();
    paintReviewGate();
    applyHelp();
    renderFlow();
    var nf=document.getElementById('navFiles');
    if(nf)nf.textContent=(PROJ&&PROJ.sources)?PROJ.sources.length:0;
    var nc=document.getElementById('navCount');
    if(nc)paintNavCount((PROJ&&REVIEW.ready)?REVIEW.count:0);
    paintSyncButton();
  }

  // ===== 最近项目索引（放在应用数据目录，跨项目）=====
  function loadIndex(){
    if(!APPDATA||!APPDATA.index)return Promise.resolve([]);
    return readJson(APPDATA.index).catch(function(){return {projects:[]};}).then(function(d){
      RECENT=(d&&d.projects)||[];return RECENT;
    });
  }
  function touchIndex(){
    if(!PROJ||!APPDATA||!APPDATA.index)return Promise.resolve();
    RECENT=RECENT.filter(function(x){return x.id!==PROJ.id;});
    RECENT.unshift({id:PROJ.id,name:PROJ.name,book_name:PROJ.book_name||'',
      source:(primarySource()||{}).path||'',
      project_dir:PROJ.project_dir,output_dir:PROJ.output_dir,
      files:(PROJ.sources||[]).length,stage:PROJ.stage||'opened',
      updated_at:PROJ.updated_at||nowSec(),opened_at:nowSec()});
    RECENT=RECENT.slice(0,20);
    return ensureDir(APPDATA.projects).catch(function(){}).then(function(){
      return writeJson(APPDATA.index,{schema:SCHEMA,projects:RECENT});
    }).catch(function(){});
  }
  function writeProjectFile(){
    if(!PROJ||!PROJ_PATH)return Promise.resolve();
    PROJ.updated_at=nowSec();
    return writeJson(PROJ_PATH,PROJ);
  }
  // 音效检查这一关过没过：出过成品 + 有评审数据。过了就显示「已完成」，
  // 不再挂一个「50 条」让人以为还有 50 条没看（用户 12-01）。
  function paintNavCount(n){
    var nc=document.getElementById('navCount');
    if(!nc)return;
    if(n==null)n=(PROJ&&REVIEW.ready)?REVIEW.count:0;
    var done=!!(PROJ&&PROJ.stage==='delivered'&&REVIEW&&REVIEW.ready&&REVIEW.count);
    nc.textContent=done?'已完成':n;
    nc.className='n'+(done?' done':'');
  }
  // 打开项目时该落在哪一页：按「第一个还没做完的事」走。
  // 从前一律跳「样章音效检查」，用户明明刚出完成品、重开还回到那一页（12-01）。
  function progressPane(){
    if(!PROJ)return 'welcome';
    var f=PROJ.files||{};
    if(PROJ.stage==='delivered'||f['画本.docx'])return 'tone';   // 成品已出：回去调基调
    if((PROJ.stage||'opened')==='opened')return 'tone';          // 基调还没定
    if(PROJ.cast_all!==true)return 'cast';                       // 全书角色没判完
    if(REVIEW&&REVIEW.ready&&REVIEW.count)return 'review';       // 有评审数据：音效检查
    return 'castline';                                           // 剩下的：逐句对白
  }
  // 文稿列表按单稿显示字数；旧项目缺 text_count 时轻量补算（不跑模型、不签到）。
  function applySourceCounts(counts){
    if(!PROJ||!Array.isArray(counts))return;
    (PROJ.sources||[]).forEach(function(s,i){
      if(s&&counts[i]!=null)s.text_count=counts[i];
    });
    var fs=document.getElementById('pane-files');
    if(fs&&fs.classList.contains('active'))renderFiles();
  }
  var METRICS_TOKEN='';
  function backfillTextCount(){
    if(!PROJ||!NATIVE||JOB.busy)return Promise.resolve(false);
    var need=(PROJ.text_rule!==TEXT_RULE)||(PROJ.sources||[]).some(function(s){
      return s&&(s.text_rule!==TEXT_RULE||s.text_count==null);
    });
    if(!need)return Promise.resolve(false);
    var dir=PROJ.project_dir;
    var token='metrics-'+Date.now()+'-'+Math.random().toString(36).slice(2,6);
    METRICS_TOKEN=token;
    return native('migao.engine.run',{step:'metrics',project:dir,token:token}).then(function(r){
      if(!r||r.ok!==true||!r.status)return false;
      var tries=0;
      return new Promise(function(resolve){
        function retry(){
          if(++tries>40)return resolve(false);
          setTimeout(tick,500);
        }
        function tick(){
          if(METRICS_TOKEN!==token)return resolve(false);
          native('migao.fs.readText',{path:r.status}).then(function(x){
            if(!x||x.ok!==true||!x.text)return retry();
            var s;
            try{s=JSON.parse(x.text);}catch(e){return retry();}
            if(String(s.token||'')!==token)return retry();
            if(s.state==='done'){
              var res=s.result||{};
              if(PROJ&&PROJ.project_dir===dir){
                if(res.text_count!=null)PROJ.text_count=res.text_count;
                if(res.text_rule!=null)PROJ.text_rule=res.text_rule;
                applySourceCounts(res.source_counts);
                paintProject();
              }
              resolve(true);
            }else if(s.state==='error'){
              resolve(false);
            }else{
              retry();
            }
          }).catch(retry);
        }
        tick();
      });
    }).catch(function(){return false;});
  }
  function openProjectAt(path){
    return readJson(path).then(function(p){
      if(p.schema!==SCHEMA)throw new Error('不是本项目格式');
      p.settings=p.settings||{};
      // 兼容早先只有单个 source 的项目：补成 sources[]，否则「项目文件」看不到已有原稿
      // fixSources 负责理平坏记录（path 被写成整个 source 对象那种），修过就回写
      var fx=fixSources(p);
      p.sources=fx.list;
      if(typeof p.primary!=='number'||p.primary<0||p.primary>=p.sources.length)p.primary=0;
      p.book_name=p.book_name||'';   // 书名与项目名分开：书名只在风格基调编辑里改
      PROJ=p;PROJ_PATH=path;
      // 切项目：重置全书推断的自动启动标记，避免把上一个项目的状态带过来误触发。
      // 打开旧项目不自动跑全书——自动启动只发生在本次会话的「画本完成/评审完成」事件点。
      if(typeof AUTO_DELIVER!=='undefined')AUTO_DELIVER={painted:false,reviewed:false,fired:false,notified:false};
      if(typeof CAST_THEN_REVIEW!=='undefined')CAST_THEN_REVIEW=false;
      return (fx.fixed?writeProjectFile():Promise.resolve()).then(function(){
        return touchIndex();
      });
    }).then(function(){
      return loadReviewForProject().then(function(ok){
        return loadCastForProject().then(function(){return ok;});
      });
    }).then(function(ok){
      paintProject();
      paintReviewMeta();
      backfillTextCount();
      var pane=progressPane();
      showPane(pane);
      if(pane==='tone')stat('已打开项目 '+PROJ.name+'：成品已经出过，接下来是风格基调',
                           'var(--ink-60)');
      else if(pane==='cast')stat('已打开项目 '+PROJ.name+'：全书角色还没判完','var(--ink-60)');
      else if(ok)stat('已打开项目 '+PROJ.name+'，载入本项目样章评审 '+REVIEW.count+' 条','var(--ok)');
      else stat('已打开项目 '+PROJ.name+'：还没有本项目的样章评审，先定风格与基调','var(--ink-60)');
      resumeJob();   // 上次生成还没跑完就接着显示，别让进度凭空消失
    });
  }

  // ===== 文件 / 项目菜单动作 =====
  function newProject(){
    if(!NATIVE){stat('选原稿需要桌面应用（浏览器预览没有原生文件对话框）','var(--warn)');return;}
    native('native-sdk.dialog.openFile',{title:'选择原稿（txt / md / docx / doc / odt）',
      allowMultiple:false,allowDirectories:false}).then(function(files){
      var p=files&&files[0];
      if(!p){stat('已取消选择原稿','var(--ink-50)');return;}
      if(!/\\.(txt|md|markdown|docx|doc|odt)$/i.test(p)){stat('不支持的文稿格式：'+p,'var(--warn)');return;}
      stat('正在建立项目…','var(--ink-50)');
      return native('migao.project.create',{source:p}).then(function(r){
        if(!r||!r.ok)throw new Error('project-create-failed');
        return openProjectAt(r.path);
      }).then(function(){
        // 角色名册一律全书判（12-01 用户定：一添加文档就马上跑全书获取角色）。
        // 必须在引擎起跑前落盘——只判一两章的角色表没有确认价值。
        if(PROJ){PROJ.settings=PROJ.settings||{};PROJ.settings.cast_scope='all';}
        return writeProjectFile();
      }).then(function(){
        // 读入书稿后先查 Key、定模型（12-01 定），选定后才起后台角色判定。
        return decideEngine();
      }).then(function(){
        // 角色标注跟基调无关：建完工程就让它在后台跑，用户同时选风格基调。
        startCastEarly();
        // 新建完就去定风格与基调（这是流程第 3 步）；项目名可在「项目 → 项目设置」里改
        showPane('tone');
        stat('项目已建立：全书角色正在后台判，你先定风格与基调','var(--ok)');
      });
    }).catch(function(e){stat('新建项目失败：'+((e&&e.message)||e),'var(--warn)');});
  }
  function openProjectDialog(){
    if(!NATIVE){stat('打开项目需要桌面应用','var(--warn)');return Promise.resolve();}
    return native('native-sdk.dialog.openFile',
      {title:'打开项目：选项目文件夹里的 项目.json',allowMultiple:false})
      .then(function(files){
        var p=files&&files[0];
        if(!p){stat('已取消打开项目','var(--ink-50)');return;}
        if(!/[.]json$/i.test(p)){stat('请选项目文件夹里的 项目.json（这次选的是 '+p+'）','var(--warn)');return;}
        return openProjectAt(p);
      }).catch(function(e){
        stat('打开失败：'+((e&&e.message)||e)+'；请确认选的是项目目录里的 项目.json','var(--warn)');
      });
  }
  function recentProjects(){
    showPane('welcome');
    refreshRecent();
    stat('从「最近打开」里点一个项目即可继续','var(--ink-50)');
  }
  // ===== 「最近打开」列表：Word 式启动列表，最多 10 个，带路径与修改日期 =====
  function fmtWhen(ts){
    ts=Number(ts||0);if(!ts)return '';
    var d=new Date(ts*1000),now=new Date();
    var pad=function(n){return (n<10?'0':'')+n;};
    var hm=pad(d.getHours())+':'+pad(d.getMinutes());
    if(d.toDateString()===now.toDateString())return '今天 '+hm;
    var y=new Date(now.getTime()-86400000);
    if(d.toDateString()===y.toDateString())return '昨天 '+hm;
    var days=Math.floor((now.getTime()-d.getTime())/86400000);
    if(days<7)return '周'+'日一二三四五六'.charAt(d.getDay())+' '+hm;
    if(d.getFullYear()===now.getFullYear())return (d.getMonth()+1)+'月'+d.getDate()+'日';
    return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());
  }
  function renderRecent(rows){
    var box=document.getElementById('recentList');if(!box)return;
    box.innerHTML='';
    if(!rows.length){
      box.innerHTML='<div class="rr-empty">还没有打开过项目。点上面的「新建项目」选一份原稿就能开始。</div>';
      return;
    }
    rows.forEach(function(r){
      var row=document.createElement('div');
      row.className='recent-row'+(r.ok?'':' missing');
      row.setAttribute('data-id',r.id||'');
      var title=r.name||'(未命名项目)';
      var meta=r.ok?((r.source||r.dir)+(r.files?' · '+r.files+' 份原稿':''))
        :('找不到 项目.json（可能被移动或删除）：'+r.dir);
      row.innerHTML='<div class="rr-ic">文</div><div class="rr-main">'
        +'<div class="rr-name">'+esc(title)
        +(r.book&&r.book!==title?'<span class="rr-book">《'+esc(r.book)+'》</span>':'')+'</div>'
        +'<div class="rr-path">'+esc(meta)+'</div></div>'
        +'<div class="rr-date">'+esc(fmtWhen(r.updated))+'</div>'
        +'<button class="rr-x" title="从列表移除（磁盘上的项目文件不动）">\u00d7</button>';
      row.addEventListener('click',function(){
        if(!r.ok){stat('这个项目的 项目.json 读不到：'+r.dir,'var(--warn)');return;}
        openProjectAt(pjoin(r.dir,'项目.json')).catch(function(e){
          stat('打开失败：'+((e&&e.message)||e),'var(--warn)');
        });
      });
      var x=row.querySelector('.rr-x');
      if(x)x.addEventListener('click',function(e){e.stopPropagation();removeRecent(r.id);});
      box.appendChild(row);
    });
  }
  function removeRecent(id){
    RECENT=RECENT.filter(function(x){return x.id!==id;});
    if(APPDATA&&APPDATA.index){
      writeJson(APPDATA.index,{schema:SCHEMA,projects:RECENT}).catch(function(){});
    }
    var box=document.getElementById('recentList');
    if(box){
      var row=box.querySelector('.recent-row[data-id="'+id+'"]');
      if(row&&row.parentNode)row.parentNode.removeChild(row);
      if(!box.querySelector('.recent-row')){
        box.innerHTML='<div class="rr-empty">还没有打开过项目。点上面的「新建项目」选一份原稿就能开始。</div>';
      }
    }
    stat('已从「最近打开」里移除（磁盘上的项目文件不动）','var(--ink-50)');
  }
  // 索引只记「上次打开过谁」；真正的修改日期与书名从各自的 项目.json 读，
  // 这样外面改过项目、搬过目录都能反映出来（读不到就标成「找不到」）。
  function refreshRecent(){
    var box=document.getElementById('recentList');
    if(!box)return Promise.resolve([]);
    if(!NATIVE){
      box.innerHTML='<div class="rr-empty">桌面应用才会记录「最近打开」；浏览器预览请从「文件 → 打开项目…」进入。</div>';
      return Promise.resolve([]);
    }
    return loadIndex().then(function(list){
      var top=list.filter(function(x){return x&&x.project_dir;}).slice(0,10);
      if(!top.length){
        box.innerHTML='<div class="rr-empty">还没有打开过项目。点上面的「新建项目」选一份原稿就能开始。</div>';
        return [];
      }
      box.innerHTML='<div class="rr-empty">正在读取最近打开的 '+top.length+' 个项目…</div>';
      return Promise.all(top.map(function(x){
        return readJson(pjoin(x.project_dir,'项目.json')).then(function(p){
          var arr=(p.sources||[]).slice();
          var ps=arr.length?arr[((p.primary|0)%arr.length)]:null;
          return {id:p.id||x.id,name:p.name||x.name||'',book:p.book_name||x.book_name||'',
            dir:p.project_dir||x.project_dir,source:(ps&&ps.path)||x.source||'',
            files:arr.length,updated:p.updated_at||x.updated_at||x.opened_at,ok:true};
        }).catch(function(){
          return {id:x.id,name:x.name||'',book:x.book_name||'',dir:x.project_dir,
            source:x.source||'',files:x.files||0,updated:x.updated_at||x.opened_at,ok:false};
        });
      })).then(function(rows){
        rows.sort(function(a,b){return (b.updated||0)-(a.updated||0);});
        renderRecent(rows);
        // 顺手把最新读到的书名 / 修改日期写回索引，下次启动直接用
        if(APPDATA&&APPDATA.index){
          var byId={};rows.forEach(function(r){byId[r.id]=r;});
          RECENT=RECENT.map(function(x){
            var r=byId[x.id];if(!r)return x;
            x.name=r.name||x.name;x.book_name=r.book||x.book_name;
            x.files=r.files||x.files;x.source=r.source||x.source;
            if(r.updated)x.updated_at=r.updated;
            return x;
          });
          writeJson(APPDATA.index,{schema:SCHEMA,projects:RECENT}).catch(function(){});
        }
        return rows;
      });
    }).catch(function(){
      box.innerHTML='<div class="rr-empty">项目索引读不到；可以用上面的「打开项目」直接选 项目.json。</div>';
      return [];
    });
  }
  function openProjModal(focusSample){
    if(!PROJ){stat('还没有项目：先「文件 → 新建项目…」选原稿','var(--warn)');return;}
    var s=PROJ.settings||{},ps=primarySource();
    document.getElementById('pmName').value=PROJ.name||'';
    document.getElementById('pmSource').textContent=ps?ps.path:'(未选原稿)';
    document.getElementById('pmDir').textContent=PROJ.project_dir;
    document.getElementById('pmOut').textContent=PROJ.output_dir;
    document.getElementById('pmId').textContent=PROJ.id;
    document.getElementById('pmSha').textContent=ps?ps.sha256:'';
    document.getElementById('pmLine').textContent=ps&&ps.line_base?(ps.line_base.count+' 行，从 '
      +ps.line_base.origin+' 起算 · '+ps.line_base.status):'';
    document.getElementById('pmStage').textContent=PROJ.stage||'opened';
    document.getElementById('pmSample').value=String(s.sample_chapters||1);
    document.getElementById('pmOutName').value=s.output_name||'';
    document.getElementById('pmStat').textContent='';
    document.getElementById('projModal').hidden=false;
    if(focusSample)document.getElementById('pmSample').focus();
  }
  function saveProjectSettings(){
    if(!PROJ)return;
    PROJ.settings=PROJ.settings||{};
    var nm=(document.getElementById('pmName').value||'').trim();
    if(nm&&nm!==PROJ.name)PROJ.name=nm;
    PROJ.settings.sample_chapters=parseInt(document.getElementById('pmSample').value,10)||1;
    PROJ.settings.output_name=document.getElementById('pmOutName').value||PROJ.settings.output_name;
    writeProjectFile().then(function(){
      document.getElementById('projModal').hidden=true;
      stat('项目设置已保存','var(--ok)');paintProject();
      touchIndex();
    }).catch(function(){stat('设置未保存','var(--warn)');});
  }
  function saveProjectAs(){
    if(!PROJ){stat('先新建项目，才能另存项目清单','var(--warn)');return;}
    native('native-sdk.dialog.saveFile',{title:'导出项目清单副本',
      defaultName:PROJ.name+'_项目清单.json'}).then(function(p){
      if(!p)return null;
      return writeJson(p,PROJ);
    }).then(function(r){
      if(r)stat('已导出项目清单副本（项目本体仍在原目录）','var(--ok)');
    }).catch(function(){stat('另存失败','var(--warn)');});
  }
  function closeProject(){
    PROJ=null;PROJ_PATH='';paintProject();showPane('welcome');refreshRecent();
    stat('已关闭项目；文件都保留在磁盘上，可从「最近打开」再进来','var(--ink-50)');
  }
  function flowStep(key){
    FOCUS_STEP=key;goPane('manual');renderFlow();
    var el=document.querySelector('.flow-card[data-step="'+key+'"]');
    if(el)el.scrollIntoView({block:'center'});
  }
  // ===== 启动屏：boot 完成后淡出；首帧就绪即收起，不再强制等待 =====
  function splashProgress(pct,tip){
    var bar=document.getElementById('splashBar'),t=document.getElementById('splashTip');
    if(bar){bar.style.animation='none';bar.style.width=pct+'%';} // 接管后停掉 CSS 爬升动画
    if(t&&tip)t.textContent=tip;
  }
  function finishSplash(){
    splashProgress(100,'就绪');
    var el=document.getElementById('splash');
    if(!el)return;
    var wait=0;   // 首帧已就绪就立刻淡出，不再强制等 620ms
    setTimeout(function(){
      el.classList.add('out');
      var done=function(){if(el&&el.parentNode)el.parentNode.removeChild(el);};
      el.addEventListener('transitionend',done,{once:true});
      setTimeout(done,450); // 过渡事件没触发时的兜底
    },wait);
  }
  try{splashProgress(42,'正在准备界面…');}catch(e){}

  function boot(){
    // 启动空白：不自动恢复上次项目，让用户自己选打开（用户 2026-11-12 明确要求）。
    paintProject();applyHelp();
    // 启动空白：还没有项目就停在引导页（新建 / 打开 / 最近打开列表）；有项目才进评审
    showPane(PROJ?'review':'welcome');
    // 若已有项目（将来恢复上次项目 / 内外调用传入），同样要按项目装载评审数据
    if(PROJ)loadReviewForProject().then(function(ok){
      loadCastForProject();
      paintProject();paintReviewMeta();showPane(ok?'review':'tone');
    });
    if(NATIVE){
      native('migao.fs.appData',{}).then(function(d){
        if(d&&d.ok)APPDATA={appdata:d.appdata,projects:d.projects,index:d.index};
        return loadIndex();
      }).then(function(){return refreshRecent();})
        .catch(function(){/* 索引读不到不影响启动 */});
    }else{
      refreshRecent();
    }
    // 首屏骨架已渲染完成 → 收起启动屏（异步的索引/评审加载不阻塞首屏）
    finishSplash();
    // 首屏立刻可操作；有卡密时再后台补一次额度，不阻塞启动。
    setTimeout(function(){refreshQuotaStatus();},250);
    // 启动静默检查更新：公开版本接口不需要卡密，失败才回落到引擎。
    setTimeout(function(){checkUpdates(false);},1200);
  }

  // ===== 本书风格与基调：菜单里可随时回头改，选择真落盘 =====
  var TONEOPTS = __TONE_OPTS__;
  // 作品风格的归属表与「留空 → 按整体基调推风格」的映射表都由 Python 侧内联进来
  // （tone_schema 是单一真源，JS 拿不到那个模块，所以只能在生成时抄一份数据）。
  var CLASSOF=(TONEOPTS&&TONEOPTS.class_of)||{};
  var CLASSHINT=(TONEOPTS&&TONEOPTS.class_hint)||{};
  var TONESTYLES=(TONEOPTS&&TONEOPTS.tone_styles)||{};
  var STYLEALIAS=(TONEOPTS&&TONEOPTS.style_alias)||{};
  var STYLELABEL={};(TONEOPTS.styles||[]).forEach(function(x){STYLELABEL[x.k]=x.label;});
  var MOODLABEL={};(TONEOPTS.moods||[]).forEach(function(x){MOODLABEL[x.k]=x.label;});
  function fillSel(id,list,blank){
    var s=document.getElementById(id); if(!s)return;
    s.innerHTML='';
    if(blank){var o=document.createElement('option');o.value='';o.textContent=blank;s.appendChild(o);}
    list.forEach(function(x){var o=document.createElement('option');o.value=x.k;o.textContent=x.label;s.appendChild(o);});
  }
  function val(id){var e=document.getElementById(id);return e?e.value:'';}
  var toneModal=document.getElementById('toneModal'), tnStat=document.getElementById('tnStat');
  function setToneStat(t,cls){if(tnStat){tnStat.textContent=t||'';tnStat.className='tone-stat'+(cls?' '+cls:'');}}
  // 打开这一页就把已经存过的配置读出来（用户 2026-11-13：每次都空着，容易让人疑惑）
  function setSel(id,v){
    var e=document.getElementById(id);
    if(!e||v==null||v==='')return false;
    for(var i=0;i<e.options.length;i++){if(e.options[i].value===v){e.value=v;return true;}}
    return false;
  }
  // 同一组下拉不能选同一个：整体基调主/次、音乐风格（主）↔ 次选 1/2。
  // 以前这里没有联动，用户把两个下拉选成同一个，选择文件就原样存着重复项，
  // 出稿时引擎才报错——而且要等基础识别跑完十分钟才看到（2026-11-14 用户实测）。
  // 现在重复项直接置灰，选重了立刻清空第二项。
  function uniqList(a){var o=[];a.forEach(function(x){if(x&&o.indexOf(x)<0)o.push(x);});return o;}
  function pairLock(a,b){
    var s1=val(a),s2=document.getElementById(b);
    if(!s2)return;
    [].forEach.call(s2.options,function(o){o.disabled=!!s1&&o.value===s1;});
    if(s1&&s2.value===s1)s2.value='';
  }
  function syncToneSel(){
    pairLock('tnTone','tnTone2');
    var ids=['tnSt1','tnSt2','tnSt3'];
    ids.forEach(function(id,i){
      var s=document.getElementById(id);if(!s)return;
      var used=ids.filter(function(x,j){return j!==i&&val(x);}).map(function(x){return val(x);});
      [].forEach.call(s.options,function(o){
        o.disabled=!!o.value&&used.indexOf(o.value)>=0&&o.value!==s.value;
      });
    });
  }
  // ===== 作品风格：由作品类型归属，用户可覆盖 =====
  // 用户 2026-11-15：「小说的作品风格只能是音效和音乐的类型提示，一定程度帮到我们
  // 选择大致范围」——所以这里只解释「归到哪一类、意味着什么占比」，不做选择闸门。
  function effClass(){
    var pick=val('tnClass');
    if(pick)return pick;
    return CLASSOF[val('tnCat')]||'';
  }
  function paintClassHint(){
    var el=document.getElementById('tnClassHint');
    if(!el)return;
    el.textContent='';
    var ck=effClass(),c=ck?CLASSHINT[ck]:null;
    if(!c){
      el.textContent='选了作品类型后，这里会显示它归到哪个作品风格，以及这一类对音乐占比与音效重心的要求。';
      return;
    }
    function add(tag,cls,txt){var e=document.createElement(tag);e.className=cls;e.textContent=txt;el.appendChild(e);return e;}
    add('span','lead','作品风格：'+c.label);
    var catLabel='';
    for(var i=0;i<TONEOPTS.categories.length;i++){
      if(TONEOPTS.categories[i].k===val('tnCat'))catLabel=TONEOPTS.categories[i].label;
    }
    if(catLabel)add('span','','　作品类型「'+catLabel+'」归到这里'+(val('tnClass')?'（你手动改的）':'')+'。');
    else add('span','','　（还没选作品类型）');
    el.appendChild(document.createElement('br'));
    add('span','',c.music);
    if(c.sfx){
      el.appendChild(document.createElement('br'));
      add('span','',c.sfx+'。');
    }
  }
  // ===== 音乐风格留空 → 按整体基调推 =====
  // 用户 2026-11-15：「用户自主选择的音乐风格…如果留空，就要通过上面的整体基调来改了」
  function autoStyles(){
    var out=[];
    uniqList([val('tnTone'),val('tnTone2')]).forEach(function(t){
      (TONESTYLES[t]||[]).forEach(function(s){if(out.indexOf(s)<0)out.push(s);});
    });
    return out.slice(0,3);   // 后端最多拿三个做「主 + 搭配」
  }
  function paintStyleAuto(){
    var el=document.getElementById('tnStyleAuto');
    if(!el)return;
    el.textContent='';
    function add(tag,cls,txt){var e=document.createElement(tag);e.className=cls;e.textContent=txt;el.appendChild(e);}
    if(val('tnSt1')){
      add('span','sub','音乐风格已自己选，不再按整体基调推导。把上面三个音乐风格改回留空，就回到自动。');
      return;
    }
    var s=autoStyles();
    if(!s.length){
      add('span','sub','音乐风格留空、整体基调也没选：按作品类型的常见风格出稿。选一个整体基调，这里会写出具体是哪几种。');
      return;
    }
    add('span','lead','音乐风格留空 → 将按整体基调推出：');
    add('span','','　'+s.map(function(k){return STYLELABEL[k]||k;}).join('、'));
    el.appendChild(document.createElement('br'));
    add('span','sub','（取前 3 个直接填进上面三个下拉；想自己定就自己选）');
  }
  // ===== 制作精度（四档）=====
  // 精度管「多少」：场景搭建组数、音乐首数与覆盖度、音效条数、音效组合套数。
  // 书味管「什么味」：类型/基调/风格仍走 tone_layer 的音效画像，两者正交、互不覆盖。
  var GRADE_LIST=(typeof TONEOPTS!=='undefined'&&TONEOPTS&&TONEOPTS.grades)||[];
  function gradeDefault(){return 'advanced';}   // 与引擎缺省一致：没选过就是精配
  function paintGradeHint(){
    var el=document.getElementById('tnGradeHint');
    if(!el)return;
    var k=val('tnGrade')||gradeDefault(),hit=null;
    for(var i=0;i<GRADE_LIST.length;i++){if(GRADE_LIST[i].k===k){hit=GRADE_LIST[i];break;}}
    el.textContent='';
    var b=document.createElement('b');b.textContent='这一档会这样做：';el.appendChild(b);
    el.appendChild(document.createTextNode((hit&&hit.hint)||'—'));
    if(TONEOPTS&&TONEOPTS.grade_note){
      var s=document.createElement('span');s.className='g-note';
      s.textContent=TONEOPTS.grade_note;el.appendChild(s);
    }
  }
  function gradeShort(k){
    for(var i=0;i<GRADE_LIST.length;i++){
      if(GRADE_LIST[i].k===k)return GRADE_LIST[i].short||GRADE_LIST[i].label;
    }
    return '—';
  }
  // 书名：项目名是「原文件名」，用户看的是「书名」。
  // 新建项目时 项目.json 里 book_name 是空的，只认它就会出现空白框（用户 2026-11-14 报的问题），
  // 所以再往下退两级：主稿文件名 → 项目名，同样去掉扩展名与「_完整改稿_对白标注」这类工程后缀。
  function cleanBook(s){
    // 这段是塞进 JS 的 Python 字符串：反斜杠要写四层，落到页面上才是 /[\\/]/
    s=String(s||'').split(/[\\\\/]/).pop().replace(/\\.[A-Za-z0-9]+$/,'');
    return (s.split('_')[0]||s).trim();
  }
  function deriveBook(){
    if(PROJ&&PROJ.book_name)return PROJ.book_name;
    var ps=(typeof primarySource==='function')?primarySource():null;
    var c=cleanBook((ps&&ps.path)||(PROJ&&PROJ.name)||'');
    return c||bookName||'';
  }
  function applyTone(o){
    if(!o||typeof o!=='object')return 0;
    var n=0;
    var bk=document.getElementById('tnBook');
    if(bk&&o.book){bk.value=o.book;n++;}
    if(setSel('tnCh',o.channel))n++;
    if(setSel('tnCat',o.category))n++;
    if(setSel('tnClass',o.genre_class))n++;
    // 整体基调（全书气质）：选了才带出，空着就是没选
    var ts=(o.tones||[]).filter(Boolean);
    if(ts.length){setSel('tnTone',ts[0]);if(ts[1])setSel('tnTone2',ts[1]);n++;}
    // 风格：存的时候是自动推出来的（styles_auto），就不能回填成「用户自己选的」，
    // 否则下次打开看着像手动选了，用户改整体基调整本也不跟着变。
    // 老文件里的旧 key / 旧中文标签先按 tone_schema 的别名表归一，再回填。
    var ss=(o.styles||[]).filter(Boolean).map(function(k){return STYLEALIAS[k]||k;});
    if(o.styles_auto!==true&&ss.length){
      setSel('tnSt1',ss[0]);if(ss[1])setSel('tnSt2',ss[1]);if(ss[2])setSel('tnSt3',ss[2]);n++;
    }
    // 读回来的档位同时记到 PROJ：流程卡上的命令文案要跟项目实际档位一致
    if(o.grade){if(PROJ)PROJ.grade=o.grade;if(setSel('tnGrade',o.grade))n++;}
    var nt=document.getElementById('tnNote');if(nt&&o.note){nt.value=o.note;n++;}
    if(setSel('tnSample',String(o.sample_chapters||'')))n++;
    syncToneSel();   // 老文件里存过 ["hot","hot"] 这类重复项：带出来时顺手清掉第二项
    paintGradeHint();
    paintClassHint();
    paintStyleAuto();
    return n;
  }
  function toneFilePath(){return PROJ?projFile('风格基调.json'):'我的基调选择.json';}
  function loadTone(){
    var f=toneFilePath();
    if(!NATIVE){
      setToneStat('浏览器预览读不到本机配置；桌面应用打开这个面板会自动带出已保存的风格基调。');
      return Promise.resolve(false);
    }
    setToneStat('正在读取已保存的风格基调…');
    return readJson(f).then(function(o){
      var n=applyTone(o);
      if(n)setToneStat('已带入存过的配置：'+f+'　（要改就改完点「保存这次选择」）','ok');
      else setToneStat('读到了 '+f+'，但里面没有这一页能带入的选项（可能是别的版本写的）：选完点「保存这次选择」覆盖。');
      return true;
    }).catch(function(){
      setToneStat('这个项目还没存过风格基调（'+f+' 不存在）：选完点「保存这次选择」就会写下第一份。');
      return false;
    });
  }
  function initTone(){
    fillSel('tnCh',TONEOPTS.channels,'不限');
    fillSel('tnCat',TONEOPTS.categories,'未选（点「跳过」按书名自动匹配）');
    fillSel('tnClass',[{k:'',label:'跟随类型'}].concat(TONEOPTS.classes));
    fillSel('tnTone',TONEOPTS.tones,'未选');
    fillSel('tnTone2',TONEOPTS.tones,'不选');
    fillSel('tnSt1',TONEOPTS.styles,'留空 → 按整体基调推');
    fillSel('tnSt2',TONEOPTS.styles,'不填');
    fillSel('tnSt3',TONEOPTS.styles,'不填');
    ['tnTone','tnTone2','tnSt1','tnSt2','tnSt3'].forEach(function(id){
      var s=document.getElementById(id);
      if(s)s.onchange=function(){syncToneSel();paintStyleAuto();};
    });
    // 换类型 → 作品风格提示跟着变（用户没手动改作品风格时才跟着类型走）
    var cs=document.getElementById('tnCat');
    if(cs)cs.onchange=paintClassHint;
    var cl=document.getElementById('tnClass');
    if(cl)cl.onchange=paintClassHint;
    // 精度是「四选一」，不给空白项：留空项会和列表第一项同名，下拉里出现两个「跟随类型」（旧版 bug）
    fillSel('tnGrade',GRADE_LIST);
    var gs=document.getElementById('tnGrade');
    if(gs){gs.onchange=paintGradeHint;setSel('tnGrade',(PROJ&&PROJ.grade)||gradeDefault());}
    paintGradeHint();
    var b=document.getElementById('tnBook');
    if(b)b.value=deriveBook();
    var nt=document.getElementById('tnNote');if(nt)nt.value='';
    // 还没读到配置文件时也要先画一遍，别让两行说明空着
    paintClassHint();
    paintStyleAuto();
    loadTone();
  }
  var TONE_FROM=null;
  function navNow(){var n=document.querySelector('.nav.active');return n?(n.dataset.pane||''):'';}
  // 打开基调窗口前记下来路：关掉只是取消编辑，不该把人送去别的步骤。
  function openTone(){TONE_FROM=navNow();goPane('tone');}
  function saveTone(payload){
    setToneStat('正在保存…');
    payload.sample_chapters=parseInt(val('tnSample')||'1',10)||1;
    var finish=function(t,ok,color){
      setToneStat(t,ok?'ok':'err');
      stat(t,color||(ok?'var(--ok)':'var(--warn)'));
    };
    // 已选原稿：写进项目目录的 风格基调.json，带原稿坐标；样章数量一并落到项目设置。
    if(NATIVE&&PROJ){
      var p=projFile('风格基调.json');
      return ensureDir(PROJ.project_dir).catch(function(){}).then(function(){
        return writeJson(p,attach(payload));
      }).then(function(r){
        if(!r||!r.ok)throw new Error('write-failed');
        PROJ.settings=PROJ.settings||{};
        PROJ.settings.sample_chapters=payload.sample_chapters;
        // 书名与项目名分开存：这里改的是书名，左上角《…》跟着变（项目名仍在「项目设置」里改）
        if(payload.book)PROJ.book_name=payload.book;
        if(payload.grade)PROJ.grade=payload.grade;
        PROJ.stage='toned';PROJ.files=PROJ.files||{};PROJ.files['风格基调.json']=p;
        return writeProjectFile();
      }).then(function(){
        paintProject();
        finish('已保存基调选择 → '+p+'（样章 '+payload.sample_chapters+' 章 · 精度 '+gradeShort(payload.grade)+'）',true);
        renderFlow();
        // 角色标注在建工程时就已后台启动，并记进统一进度表。
        // 这里不新起一个进度窗口：若它还在跑，直接把当前进度调出来给用户看；
        // 角色标注一跑完会自动在同一窗口接着出样章评审（见 finishJob）。
        if(JOB.busy&&JOB.step==='cast'){
          showJobProgress();
          stat('基调已保存；角色确认正在后台跑，跑完就能逐句看对白','var(--ok)');
        }else{
          // 不替用户直接出样章：先让他把角色与对白改对（用户 11-28 定的顺序）。
          showPane('cast');
          stat('基调已保存 → 接着确认角色与对白','var(--ok)');
        }
      }).catch(function(){finish('未保存：项目目录不可写，请重试',false);});
    }
    if(NATIVE){
      return native('migao.saveTone',payload).then(function(r){
        if(!r||r.ok!==true)throw new Error('save-failed');
        finish('已保存基调选择 → '+(r.path||'我的基调选择.json')+'（未选原稿）',true);
      }).catch(function(){
        finish('未保存：基调选择只在内存里，请重试',false);
      });
    }
    // 浏览器 / --serve 没有原生写盘通道：下载兜底，并如实说明放哪
    var blob=new Blob([JSON.stringify(payload,null,2)],{type:'application/json'});
    var a=document.createElement('a');a.href=URL.createObjectURL(blob);
    a.download='我的基调选择.json';a.click();
    finish('已下载 我的基调选择.json；请放到程序所在目录，下次出稿生效',true);
  }
  function skipTone(){saveTone({book:val('tnBook')||deriveBook(),skip:true,tone_mode:'auto',
    grade:val('tnGrade')||gradeDefault()});}
  var tnSave=document.getElementById('tnSave');
  if(tnSave)tnSave.addEventListener('click',function(){
    var cat=val('tnCat');
    if(!cat){setToneStat('还没选「作品类型」。不想选就点「跳过，按书名自动匹配」。','err');return;}
    // 音乐风格留空＝按整体基调推（用户 2026-11-15 要求的回退路径）。
    // 推到什么就存什么：出稿时不必再算一遍，也不会出现「界面写的和出稿用的不一样」。
    var picks=uniqList([val('tnSt1'),val('tnSt2'),val('tnSt3')]);
    var auto=!picks.length;
    saveTone({book:val('tnBook')||deriveBook(),channel:val('tnCh'),category:cat,
      genre_class:val('tnClass')||'',
      tones:uniqList([val('tnTone'),val('tnTone2')]),
      styles:auto?autoStyles():picks,
      styles_auto:auto,
      grade:val('tnGrade')||gradeDefault(),
      note:(document.getElementById('tnNote')||{}).value||'',
      skip:false,tone_mode:'choice'});
  });
  var tnSkip=document.getElementById('tnSkip');
  if(tnSkip)tnSkip.addEventListener('click',skipTone);
  var tnClose=document.getElementById('tnClose');
  if(tnClose)tnClose.addEventListener('click',function(){
    var back=TONE_FROM||(PROJ?'cast':'welcome');TONE_FROM=null;showPane(back);
  });
  paintReviewMeta();

  var navs=[].slice.call(document.querySelectorAll('.nav[data-pane]'));
  // ===== 逐条评审：样章原文直接排版，建议做成彩色块；点色块＝打开这一条的评审 =====
  // 数据全部来自本项目 评审/评审数据.json：sample 是正文，recs 是建议。
  // 卡片本体仍由源评审页脚本生成（处置 / 问题类型 / 新增 / 备注都在里面），这里只在点击时把它
  // 搬进弹窗、关掉再放回原位 —— buildPayload() 永远在同一份 DOM 里取答案，不改源页逻辑。
  var MSORD=[],rvUid=null,rvHome=null;
  function recList(){
    // 与源页同一口径：音乐「结束」这类用户不敏感的不列；
    // 「每行 +」手工新增的条目也要画进样章，否则用户看不见自己刚建的东西。
    var base=(window.SEED||[]).filter(function(r){return !(r.kind==='music'&&r.after);});
    var adds=(window.__reviewAdds?window.__reviewAdds():[]).map(function(e){
      return {uid:e.uid,line:e.line,after:false,kind:e.kind,text:e.text,
        bucket:e.type||e.bucket,provenance:'用户新增',added:true};
    });
    return base.concat(adds);
  }
  function recOf(uid){
    var a=recList();
    for(var i=0;i<a.length;i++){if(String(a[i].uid)===String(uid))return a[i];}
    return null;
  }
  function kindMeta(k){
    var m={music:['mus','音乐'],transition:['trn','转场'],sfx_scene:['scn','场景'],
      sfx_combo:['scn','音效组合'],sfx:['sfx','音效']}[k];
    return {c:m?m[0]:'sfx',n:m?m[1]:'建议'};
  }
  // 纯文本兜底（源页脚本整段缺失时用），正常路径一律走下面的 msHTML。
  // 这里的尾注剥离与 render_docx.TAIL_NOTE_PATTERN 同源；源页脚本在时直接用注入版。
  // 书级基调说明是用户自己选的、系统暂定/兜底标了也没意义，一律不展示。
  var msTailRE=/[（〔](?:本书风格|本书基调|本书整体风格|全书基调|全书禁用|本书避用|基调兜底|基调：|少用：|规则层配乐|系统暂定|系统兜底)[^）〕]*[）〕]/g;
  function msText(s){
    var t=String(s||'');
    t=window.__stripTailNotes?window.__stripTailNotes(t):t.replace(msTailRE,'');
    return t.replace(/｜找素材：/g,'｜推荐素材：')
      .replace(/全书基调：/g,'本书整体风格：').replace(/全书禁用：/g,'本书避用：')
      .replace(/（参考：[^）]*）/g,'');
  }
  // 彩色块与评审框共用源页注入的 __materialHTML：同一套词汇 + 尾注剥离 + 两个搜索地址。
  // 以前块里只留「推荐素材：英文关键词」，和评审框、成品 Word 三处信息对不上。
  function msHTML(s){
    if(typeof window.__materialHTML==='function')return window.__materialHTML(s);
    return esc(msText(s));
  }
  function blockHTML(r){
    var m=kindMeta(r.kind);
    if(r.added){
      // 手工新增：不是处置卡，点开是「编辑这条新增」，右上角 × 直接移除。
      return '<div class="msb k-'+m.c+' msb-add" data-uid="'+esc(r.uid)+'" data-line="'+r.line+'">'
        +'<span class="msb-h"><span class="msb-k">'+m.n+' · 手工新增</span>'
        +'<span class="msb-q">'+esc(r.bucket||'')+'</span>'
        +'<button type="button" class="msb-rm" data-rm="'+esc(r.uid)+'" title="移除这条新增">×</button></span>'
        +'<span class="msb-t">'+msHTML(r.text)+'</span></div>';
    }
    // 用 div + role=button：<button> 里再嵌两个 <a> 是非法 HTML，链接会点不动。
    return '<div class="msb k-'+m.c+'" role="button" tabindex="0" data-uid="'+r.uid+'">'
      +'<span class="msb-h"><span class="msb-k">'+m.n+'</span>'
      +'<span class="msb-q">'+esc(r.bucket||'')+'</span><span class="msb-d"></span></span>'
      +'<span class="msb-t">'+msHTML(r.text)+'</span></div>';
  }
  function hex6(v){
    var s=String(v||'').trim().replace(/^#/,'');
    return /^[0-9A-Fa-f]{6}$/.test(s)?'#'+s.toUpperCase():'';
  }
  // 源稿配色 1:1 还原：按 run 上色，色值就是 docx 里的 w:shd/w:color。
  // 安全：色值只认 6 位十六进制；文字一律 esc。
  // 兜底：runs 拼不回原句就退回纯文本 —— 宁可没颜色，绝不能让样章缺字。
  function msLineHTML(l){
    var runs=(l&&l.runs)||[],plain=String((l&&l.text)||'');
    if(!runs.length)return esc(plain);
    var out='',joined='';
    runs.forEach(function(r){
      var t=String((r&&r.text)||'');
      if(!t)return;
      joined+=t;
      var bg=hex6(r&&r.bg),fg=hex6(r&&r.fg),st='';
      if(bg)st+='background:'+bg+';';
      if(fg)st+='color:'+fg+';';
      out+=st?('<span class="ms-run" style="'+st+'">'+esc(t)+'</span>'):esc(t);
    });
    if(joined.replace(/\\s/g,'')!==plain.replace(/\\s/g,''))return esc(plain);
    return out;
  }
  // ===== 本章基调（每章一个，11 项）=====
  // 用户 2026-11-15：「原来那 8 个像是小说某一部分段落的氛围，代表不了整部作品」
  // ——所以基调落到「章」上：判断层通读后给初判，用户在评审页每章开头可改。
  // 存项目根的 章节基调.json：
  //   {"schema":"migao.chapter_moods/1",
  //    "chapters":{"1":{"mood":"dark","src":"model","conf":0.8,"note":""}}}
  // 键是全书章序字符串。src=user 是铁律标记：用户改过的，模型不许再推翻。
  var CHMOOD=null;
  function chMoodPath(){return PROJ?pjoin(PROJ.project_dir,'章节基调.json'):'';}
  function chMoodOf(no){
    var c=(CHMOOD&&CHMOOD.chapters&&CHMOOD.chapters[String(no)])||null;
    return (c&&c.mood)?c:null;
  }
  function chMoodSrcText(c){
    if(!c)return '（模型没判这一章）';
    if(c.src==='user')return '你改过 · 模型不会再覆盖';
    if(c.src==='default')return '按整体基调的默认值';
    return '模型判的';
  }
  function chMoodHTML(ch){
    var no=(ch&&ch.chapter)?String(ch.chapter):'';
    if(!no)return '';
    var cur=chMoodOf(no);
    // 主/次两个下拉：一章可以同时是「轻松为主、底下有诡谲的暗流」，
    // 单下拉表达不了（用户 2026-11-15 的第一章就是这个组合）。
    function sel(cls,val,ph){
      var v=val||'';
      var o='<option value=""'+(v?'':' selected')+'>'+esc(ph)+'</option>'
        +(TONEOPTS.moods||[]).map(function(x){
          return '<option value="'+x.k+'"'+(v===x.k?' selected':'')+'>'
            +esc(x.label)+'</option>';
        }).join('');
      return '<select class="'+cls+'" data-ch="'+esc(no)+'">'+o+'</select>';
    }
    return '<div class="ms-chmood" data-ch="'+esc(no)+'">'
      +'<span class="k">本章基调</span>'
      +'<span class="k2">主</span>'+sel('chmood',cur?cur.mood:'','未判（选一个）')
      +'<span class="k2">次</span>'+sel('chmood2',(cur&&cur.mood2)?cur.mood2:'','无（只一种味）')
      +'<span class="src'+(cur?(' '+esc(cur.src||'')):'')+'" data-src="'+esc(no)+'">'
      +esc(chMoodSrcText(cur))+'</span>'
      +'<span class="tip">第 '+esc(no)+' 章 · 只影响这一章，不动全书</span></div>';
  }
  function paintChMoodSrc(no){
    var el=document.querySelector('.ms-chmood .src[data-src="'+no+'"]');
    if(!el)return;
    var c=chMoodOf(no);
    el.textContent=chMoodSrcText(c);
    el.className='src'+(c?(' '+(c.src||'')):'');
  }
  function loadChapterMoods(){
    CHMOOD=null;
    if(!PROJ||!NATIVE)return Promise.resolve(false);
    var p=chMoodPath();
    return native('migao.fs.exists',{path:p}).then(function(r){
      if(!(r&&r.ok&&r.exists))return false;
      return readJson(p).then(function(d){
        if(!d||typeof d!=='object')return false;
        CHMOOD=d;
        CHMOOD.chapters=(d.chapters&&typeof d.chapters==='object')?d.chapters:{};
        return true;
      });
    }).catch(function(){return false;});
  }
  // 改一章就写一次整份文件：章节基调.json 由判断层产出（judge.set_mood），
  // 所以写前要**重读一次**再并入这一章——出稿时判断层可能刚判好别的章，
  // 拿着打开项目时那份旧表整份覆盖，会把模型刚写的结果冲掉。
  // src:"user" 是铁律标记：judge.set_mood 见到 user 记录就不许模型再改。
  function setChapterMood(no,key,key2){
    no=String(no||'');
    if(!no)return;
    function patch(base){
      if(!base||typeof base!=='object')base={};
      base.schema='migao.chapter_moods/1';
      base.chapters=(base.chapters&&typeof base.chapters==='object')?base.chapters:{};
      if(key){
        var rec={mood:key,src:'user',conf:1.0,
          note:(base.chapters[no]||{}).note||''};
        // 次基调只在和主基调不同时存，避免「主轻松、次轻松」这种无意义记录。
        if(key2&&key2!==key)rec.mood2=key2;
        base.chapters[no]=rec;
      }else delete base.chapters[no];
      return base;
    }
    CHMOOD=patch(CHMOOD||{});
    paintChMoodSrc(no);
    if(!PROJ||!NATIVE){
      stat('没选原稿：这一章的基调只在这次打开里有效，不会被保存','var(--warn)');
      return;
    }
    var p=chMoodPath();
    readJson(p).catch(function(){return null;}).then(function(fresh){
      CHMOOD=patch(fresh);
      return writeJson(p,CHMOOD);
    }).then(function(r){
      if(!r||!r.ok)throw new Error('write-failed');
      stat('已记下第 '+no+' 章基调：'+(key?(MOODLABEL[key]||key):'未判')
        +'（你选的，模型不会再改）','var(--ok)');
    }).catch(function(){
      stat('本章基调没保存成功（项目目录不可写），请重试','var(--warn)');
    });
  }
  function renderManuscript(){
    var box=document.getElementById('manuscript');
    if(!box)return;
    MSORD=[];
    var recs=recList();
    var S=window.SAMPLE||null;
    var lines=(S&&S.lines)?S.lines:[];
    // 没有建议但有正文时也要排版：每行的「+」就是用户手工插入建议的入口。
    if(!lines.length&&!recs.length){box.innerHTML='';buildRail();return;}
    var textOf={},runsOf={},nums={},by={},sepOf={};
    lines.forEach(function(l){var k=String(l.line);textOf[k]=l.text||'';
      runsOf[k]=l.runs||[];nums[k]=1;if(l.sep)sepOf[k]=l;});
    recs.forEach(function(r){var k=String(r.line);(by[k]=by[k]||[]).push(r);nums[k]=1;});
    var sorted=Object.keys(nums).map(Number).sort(function(a,b){return a-b;});
    var plines=lines.filter(function(l){return !l.sep;}).length;
    var M=REVIEW.meta||{},bk=(S&&S.book)||M.book||'';
    bk=String(bk).replace(/[.](docx|doc|txt|md|odt)$/i,'');
    var h='<div class="ms-head"><div class="ms-h1">'+esc(M.chapter||'样章')+'</div>'
      +'<div class="ms-h2">'+(bk?('《'+esc(bk)+'》 · '):'')+(plines||sorted.length)+' 段 · '
      +recs.length+' 条建议 · 已处置 <b id="msDone">0</b> 条</div>'
      +'<div class="ms-h3">彩色的块就是这一行的音效 / 音乐建议，点一下打开评审；'
      +'处置完按「下一条」继续。默认全部「保留」，不动它也算确认。</div></div>';
    sorted.forEach(function(n){
      var k=String(n),tx=textOf[k],rs=by[k]||[];
      if(sepOf[k]){
        h+='<div class="ms-ch" data-line="'+n+'">'+esc(tx||'')+'</div>';
        h+=chMoodHTML(sepOf[k]);   // 章标题之后、正文之前：这一章的基调
        return;
      }
      if(!tx&&!rs.length)return;
      h+='<div class="ms-l" data-line="'+n+'">'
        +'<button type="button" class="ms-add" data-add="'+n+'" '
        +'title="在第 '+n+' 行手工新增一条建议（含音乐）" aria-label="在第 '+n+' 行新增建议">+</button>'
        +'<div class="ms-num">'+n+'</div><div class="ms-body">';
      rs.forEach(function(r){if(!r.after){
        if(!r.added)MSORD.push(String(r.uid));   // 手工新增没有处置卡，不进「上一条/下一条」
        h+=blockHTML(r);
      }});
      if(tx)h+='<p class="ms-t">'+msLineHTML({text:tx,runs:runsOf[k]})+'</p>';
      rs.forEach(function(r){if(r.after){MSORD.push(String(r.uid));h+=blockHTML(r);}});
      h+='</div></div>';
    });
    box.innerHTML=h;
    if(!box.__bound){
      box.__bound=true;
      box.addEventListener('click',function(e){
        var t=e.target;
        // ① 手工新增块右上角的 ×
        var rm=t;
        while(rm&&rm!==box&&!(rm.getAttribute&&rm.getAttribute('data-rm')))rm=rm.parentNode;
        if(rm&&rm!==box&&rm.getAttribute('data-rm')){
          e.preventDefault();
          if(window.__removeSuggestion)window.__removeSuggestion(rm.getAttribute('data-rm'));
          stat('已移除这条新增','var(--ok)');
          return;
        }
        // ② 每行前面的浮动 +
        var add=t;
        while(add&&add!==box&&!(add.getAttribute&&add.getAttribute('data-add')))add=add.parentNode;
        if(add&&add!==box&&add.getAttribute('data-add')){
          e.preventDefault();openNew(add.getAttribute('data-add'),null);return;
        }
        // ③ 建议块：原有的打开处置卡；手工新增的打开编辑弹窗
        while(t&&t!==box&&!(t.getAttribute&&t.getAttribute('data-uid')))t=t.parentNode;
        if(!t||t===box)return;
        e.preventDefault();
        if(t.classList&&t.classList.contains('msb-add')){
          openNew(t.getAttribute('data-line'),t.getAttribute('data-uid'));return;
        }
        openCard(t.getAttribute('data-uid'));
      });
      // 彩色块改成 div[role=button] 后补键盘可达（Enter / 空格），链接上不触发。
      box.addEventListener('keydown',function(e){
        if(e.key!=='Enter'&&e.key!==' ')return;
        if(e.target&&e.target.closest&&e.target.closest('a'))return;
        var t=e.target;
        while(t&&t!==box&&!(t.getAttribute&&t.getAttribute('data-uid')))t=t.parentNode;
        if(!t||t===box||t.getAttribute('role')!=='button')return;
        e.preventDefault();openCard(t.getAttribute('data-uid'));
      });
      // 本章基调：改了就落盘，不再等「确认修改完毕」——
      // 基调是书级信息，和逐条处置不是一件事，漏点确认也不该丢。
      box.addEventListener('change',function(e){
        var s=e.target;
        if(!s||!s.classList)return;
        // 主、次两个下拉都走这里：永远**一起读**再提交，
        // 这样先选次、后选主也不会把次丢掉（写入侧只认一次完整状态）。
        if(!s.classList.contains('chmood')&&!s.classList.contains('chmood2'))return;
        var no=s.getAttribute('data-ch');
        var m=document.querySelector('.chmood[data-ch="'+no+'"]');
        var m2=document.querySelector('.chmood2[data-ch="'+no+'"]');
        setChapterMood(no,m?m.value:'',m2?m2.value:'');
      });
    }
    syncBlocks();
    buildRail();
  }
  // ===== 右侧刻度轨：WorkBuddy 式缩略滚动条 =====
  // 一条建议一个刻度；悬停出「第N行 + 摘要」，点击/拖动跳转，滚动时高亮视口内刻度。
  // 旧版两列评审有过 #revRail，02:0x 改单列时一并删了；这里按新的 #reviewWrap 重建。
  var RAIL=[],railDragging=false;
  function buildRail(){
    var rail=document.getElementById('msRail'),wrap=document.getElementById('reviewWrap');
    if(!rail||!wrap)return;
    var lines=[].slice.call(wrap.querySelectorAll('.ms-l'));
    if(!lines.length){RAIL=[];rail.innerHTML='';return;}
    var H=rail.clientHeight||400,pad=8,span=Math.max(1,H-pad*2),h='';
    RAIL=lines.map(function(el,i){
      var ln=el.getAttribute('data-line')||String(i+1);
      var blocks=[].slice.call(el.querySelectorAll('.msb'));
      var kind='',sum='';
      if(blocks.length){
        var k=blocks[0].querySelector('.msb-k'),t=blocks[0].querySelector('.msb-t');
        kind=k?(k.textContent||'').trim():'';
        sum=t?(t.textContent||'').trim():'';
      }
      var p=el.querySelector('.ms-t');
      if(p){
        var tx=(p.textContent||'').replace(/\\s+/g,' ').trim();
        sum=(sum?sum+'　｜　':'')+tx.slice(0,60)+(tx.length>60?'…':'');
      }
      var km=/k-(mus|sfx|scn|trn)/.exec(blocks.length?blocks[0].className:'');
      return {line:ln,kind:kind,sum:sum,k:km?km[1]:'',el:el};
    });
    RAIL.forEach(function(d,i){
      var top=pad+span*(RAIL.length>1?i/(RAIL.length-1):0);
      h+='<div class="tick'+(d.k?' k-'+d.k+' has':'')+'" data-i="'+i+'" data-line="'+d.line+'" '
        +'style="top:'+Math.round(top)+'px"></div>';
    });
    h+='<div class="view" id="railView"></div><div class="tip" id="railTip"><b></b><span></span></div>';
    rail.innerHTML=h;
    if(!rail.__bound){
      rail.__bound=true;
      rail.addEventListener('mouseover',function(e){
        var t=e.target;
        if(!t||!t.classList||!t.classList.contains('tick'))return;
        var d=RAIL[Number(t.getAttribute('data-i'))]||{};
        var tip=rail.querySelector('.tip');if(!tip)return;
        tip.querySelector('b').textContent='第 '+d.line+' 行'+(d.kind?(' · '+d.kind):'');
        tip.querySelector('span').textContent=d.sum||'（这一行有建议）';
        var top=parseFloat(t.style.top)||0;
        tip.style.top=Math.max(4,Math.min(top-14,(rail.clientHeight||400)-92))+'px';
        tip.classList.add('on');
      });
      rail.addEventListener('mouseout',function(e){
        if(e.target&&e.target.classList&&e.target.classList.contains('tick')){
          var tip=rail.querySelector('.tip');if(tip)tip.classList.remove('on');
        }
      });
      rail.addEventListener('click',function(e){
        var t=e.target;
        if(!t||!t.classList||!t.classList.contains('tick'))return;
        var d=RAIL[Number(t.getAttribute('data-i'))];
        if(d&&d.el&&wrap){
          var y=d.el.offsetTop;
          wrap.scrollTop=Math.max(0,y-46);
        }
        railSync();
      });
      rail.addEventListener('mousedown',function(e){
        if(e.target&&e.target.classList&&e.target.classList.contains('tick'))return;
        railDragging=true;railDrag(e);e.preventDefault();
      });
      document.addEventListener('mousemove',function(e){if(railDragging)railDrag(e);});
      document.addEventListener('mouseup',function(){railDragging=false;});
    }
    if(!wrap.__railBound){
      wrap.__railBound=true;
      wrap.addEventListener('scroll',function(){railSync();},{passive:true});
    }
    railSync();
  }
  function railDrag(e){
    var rail=document.getElementById('msRail'),wrap=document.getElementById('reviewWrap');
    if(!rail||!wrap)return;
    var r=rail.getBoundingClientRect(),pad=8;
    var f=Math.max(0,Math.min(1,(e.clientY-r.top-pad)/Math.max(1,r.height-pad*2)));
    wrap.scrollTop=f*Math.max(0,wrap.scrollHeight-wrap.clientHeight);
  }
  function railSync(){
    var rail=document.getElementById('msRail'),wrap=document.getElementById('reviewWrap');
    if(!rail||!wrap)return;
    var H=rail.clientHeight||400,pad=8,span=Math.max(1,H-pad*2);
    var total=Math.max(1,wrap.scrollHeight),vh=wrap.clientHeight||1,st=wrap.scrollTop;
    var view=rail.querySelector('.view');
    if(view){
      view.style.top=(pad+span*st/total)+'px';
      view.style.height=Math.max(10,span*Math.min(1,vh/total))+'px';
    }
    [].slice.call(rail.querySelectorAll('.tick')).forEach(function(t){
      var d=RAIL[Number(t.getAttribute('data-i'))];
      if(!d||!d.el)return;
      var y=d.el.offsetTop;
      t.classList.toggle('on',y>=st-16&&y<st+vh);
    });
  }
  window.addEventListener('resize',function(){buildRail();});

  // ===== 手工新增弹窗：任意行（含没有建议的行）都能建一条，类型含「音乐」 =====
  var nmModal=document.getElementById('newModal'),nmLine=0,nmUid=null;
  function nmErr(msg){
    var e=document.getElementById('nmErr');
    if(e){e.textContent=msg||'';e.hidden=!msg;}
  }
  function closeNew(){if(nmModal)nmModal.hidden=true;nmUid=null;}
  function openNew(line,uid){
    nmLine=Number(line)||0;nmUid=uid||null;
    var title=document.getElementById('nmTitle'),kind=document.getElementById('nmKind'),
        text=document.getElementById('nmText'),save=document.getElementById('nmSave'),
        rm=document.getElementById('nmRemove');
    if(!title||!kind||!text||!save)return;
    title.textContent='第 '+nmLine+' 行 · '+(nmUid?'编辑这条新增':'手工新增建议');
    save.textContent=nmUid?'保存修改':'添加这条建议';
    if(rm)rm.hidden=!nmUid;
    var types=window.__addTypes?window.__addTypes():
      ['单独音效','音效组合','场景氛围搭建','转场','音乐'];
    kind.innerHTML=types.map(function(t){return '<option>'+esc(t)+'</option>';}).join('');
    if(nmUid){
      var list=window.__reviewAdds?window.__reviewAdds():[],e=null;
      for(var i=0;i<list.length;i++)if(String(list[i].uid)===String(nmUid))e=list[i];
      if(!e){stat('这条新增已经不在了','var(--warn)');return;}
      kind.value=e.type||types[0];
      text.value=String(e.text||'').replace(/^（[^）]{1,8}）：/,'');
    }else{
      kind.value='音乐';   // 默认给最缺的能力：插一段配乐
      text.value='';
    }
    nmErr('');
    if(nmModal)nmModal.hidden=false;
    setTimeout(function(){text.focus();},0);
  }
  (function bindNewModal(){
    var x=document.getElementById('nmClose'),c=document.getElementById('nmCancel'),
        s=document.getElementById('nmSave'),r=document.getElementById('nmRemove');
    if(x)x.onclick=closeNew;
    if(c)c.onclick=closeNew;
    if(nmModal)nmModal.addEventListener('click',function(e){if(e.target===nmModal)closeNew();});
    if(s)s.onclick=function(){
      var kind=document.getElementById('nmKind'),text=document.getElementById('nmText');
      var wasEdit=!!nmUid;
      var res=wasEdit
        ? window.__updateSuggestion(nmUid,kind.value,text.value)
        : window.__addSuggestion(nmLine,kind.value,text.value);
      if(!res||!res.ok){nmErr((res&&res.msg)||'没能添加，请再试一次');return;}
      closeNew();
      stat(wasEdit?'已保存这条新增':('已在第 '+nmLine+' 行新增一条'+kind.value+'建议'),'var(--ok)');
    };
    if(r)r.onclick=function(){
      if(!nmUid)return;
      if(window.__removeSuggestion)window.__removeSuggestion(nmUid);
      closeNew();stat('已移除这条新增','var(--ok)');
    };
  })();
  // 手工新增（源页 ADDS）变化后，样章和刻度轨都要重画
  window.__onAddChange=function(){renderManuscript();};
  function dispOf(uid){
    var el=document.querySelector('input[name="d'+uid+'"]:checked');
    var nt=document.querySelector('textarea[data-note="'+uid+'"]');
    return {v:el?el.value:'keep',note:nt?(nt.value||'').trim():''};
  }
  function syncBlocks(){
    var done=0;
    [].slice.call(document.querySelectorAll('.msb')).forEach(function(b){
      var d=dispOf(b.getAttribute('data-uid'));
      var on=!!((d.v&&d.v!=='keep')||d.note);
      b.classList.toggle('done',on);
      if(on)done++;
    });
    var el=document.getElementById('msDone');if(el)el.textContent=done;
    return done;
  }
  // ===== 评审弹窗：一次只看一条，处置控件原样搬进来 =====
  var rvModal=document.getElementById('rvModal'),rvBody=document.getElementById('rvBody');
  function detachCard(){
    if(!rvUid)return;
    var c=document.querySelector('#rvBody .card[data-uid="'+rvUid+'"]');
    if(c&&rvHome&&rvHome.appendChild)rvHome.appendChild(c);
    // 「新增其他类型」产生的卡片没有原位置，收回隐藏容器（buildPayload 仍读得到）
    [].slice.call(rvBody.querySelectorAll('.addcard')).forEach(function(x){
      var holder=document.getElementById('reviewCards');if(holder)holder.appendChild(x);
    });
    rvUid=null;rvHome=null;rvBody.innerHTML='';
    syncBlocks();
  }
  function closeCard(){detachCard();if(rvModal)rvModal.hidden=true;}
  function openCard(uid){
    var c=document.querySelector('#reviewCards .card[data-uid="'+uid+'"]');
    if(!c){stat('这一条没有可处置的卡片','var(--warn)');return;}
    detachCard();
    rvUid=String(uid);rvHome=c.parentNode;
    rvBody.appendChild(c);rvBody.scrollTop=0;
    var r=recOf(uid)||{},i=MSORD.indexOf(String(uid));
    var ln=document.getElementById('rvLine');
    if(ln)ln.textContent='第 '+(r.line||'?')+' 行 · '+kindMeta(r.kind).n;
    var ps=document.getElementById('rvPos');
    if(ps)ps.textContent=(i>=0?(i+1):'?')+' / '+MSORD.length;
    if(rvModal)rvModal.hidden=false;
  }
  function stepCard(d){
    if(!MSORD.length)return;
    var i=MSORD.indexOf(rvUid);
    if(i<0)i=0;
    var j=i+d;
    if(j<0){stat('已经是第一条');return;}
    if(j>=MSORD.length){stat('已经是最后一条');return;}
    openCard(MSORD[j]);
  }
  (function bindReviewModal(){
    var x=document.getElementById('rvClose');if(x)x.onclick=closeCard;
    // 「保留」＝这条不改：勾回保留（会顺手清掉备注）再收起，不替你翻页。
    var b=document.getElementById('rvBack');if(b)b.onclick=function(){
      var e=document.querySelector('input[name="d'+rvUid+'"][value="keep"]');
      if(e){e.checked=true;e.dispatchEvent(new Event('change',{bubbles:true}));}
      syncBlocks();closeCard();
    };
    var pv=document.getElementById('rvPrev');if(pv)pv.onclick=function(){stepCard(-1);};
    var nx=document.getElementById('rvNext');if(nx)nx.onclick=function(){stepCard(1);};
    // 「确定」＝按当前处置收下这条并关掉：不再自动跳下一条——
    // 顶栏已有「上一条 / 下一条」，跳跃该由用户自己决定（12-01 用户提的）。
    var kp=document.getElementById('rvKeepNext');
    if(kp)kp.onclick=function(){syncBlocks();closeCard();};
    if(rvModal)rvModal.addEventListener('click',function(e){if(e.target===rvModal)closeCard();});
    document.addEventListener('keydown',function(e){
      if(nmModal&&!nmModal.hidden){
        if(e.key==='Escape'){e.preventDefault();closeNew();}
        return;
      }
      if(!rvModal||rvModal.hidden)return;
      var tg=e.target||{},typing=/^(INPUT|TEXTAREA|SELECT)$/.test(tg.tagName||'');
      if(e.key==='Escape'){e.preventDefault();closeCard();}
      else if(!typing&&e.key==='ArrowLeft'){e.preventDefault();stepCard(-1);}
      else if(!typing&&e.key==='ArrowRight'){e.preventDefault();stepCard(1);}
    });
    // 弹窗里点「新增其他类型」：新卡片要出现在眼前，否则用户以为没加上
    var ra=window.renderAddCard;
    if(typeof ra==='function'){
      window.renderAddCard=function(ln,entry){
        ra(ln,entry);
        if(rvModal&&!rvModal.hidden&&rvBody){
          var c=document.getElementById('addcard'+entry.uid);
          if(c)rvBody.appendChild(c);
        }
      };
    }
  })();
  // 顶部「本次统计」：往下滚收起，往上滚再出现
  (function bindStatsHeadroom(){
    var bar=document.getElementById('statsbar'),el=document.getElementById('reviewWrap');
    if(!bar||!el)return;
    var last=0;
    el.addEventListener('scroll',function(){
      var y=el.scrollTop||0;
      if(y<=6){bar.classList.remove('hide');last=y;return;}
      var d=y-last;
      if(d>10){bar.classList.add('hide');last=y;}
      else if(d<-10){bar.classList.remove('hide');last=y;}
    },{passive:true});
  })();

  function showPane(p){
    // 生成锁：进行期间禁止切回评审区（只暴露「项目文件」），避免误触确认
    if(GEN_LOCK&&p==='review')return;
    var sec=document.getElementById('pane-'+p);
    if(!sec)return;
    [].slice.call(document.querySelectorAll('main.content > section.pane')).forEach(function(s){
      s.classList.toggle('active', s.id==='pane-'+p);
    });
    var ct=document.querySelector('main.content');
    if(ct)ct.classList.toggle('pr-review', p==='review');
    navs.forEach(function(n){n.classList.toggle('active', n.dataset.pane===p);});
    paintTbActions();
    var sb=document.getElementById('statsbar');
    if(sb)sb.classList.remove('hide');
    paintReviewGate();
    if(p!=='review')closeCard();
    if(p==='review')renderManuscript();
    else if(p==='cast'){if(CAST){renderRoleGrid();roleGridEvents();}else loadCastForProject();}
    else if(p==='castline'){if(CAST)renderCast();else loadCastForProject();}
    else if(p==='files')renderFiles();
    else if(p==='manual')renderManual();
    else if(p==='tone')initTone();
  }
  // goPane 给菜单 / 快捷键用：找到对应 nav 并触发（统一走 showPane）
  function goPane(p){
    var n=document.querySelector('.nav[data-pane="'+p+'"]');
    if(n)n.click();else showPane(p);
  }
  navs.forEach(function(n){
    n.addEventListener('click',function(){showPane(n.dataset.pane);});
  });

  // 统计条的数字来自当前项目的评审数据，不能是打包时的常量
  function renderStatsBar(){
    var bar=document.getElementById('statsbar');
    if(!bar)return;
    if(!REVIEW.ready){bar.innerHTML='';return;}
    var M=REVIEW.meta||{},SC=M.counts||{};
    var items=[['建议总数',REVIEW.count,'条'],
      ['单独音效',SC.sfx_lines||0,'条'],
      ['音效组合',SC.combo_sets||0,'组'],
      ['场景搭建',SC.scene_builds||0,'处'],
      ['音乐',SC.music_tracks||0,'段'],
      ['转场',SC.transitions||0,'处'],
      ['音乐覆盖',Math.round((SC.music_coverage||0)*100),'%']];
    var h='<div class="sb-t">本次统计</div>';
    items.forEach(function(c){
      h+='<div class="sb-i"><span>'+c[0]+'</span><b>'+c[1]+'</b><span>'+c[2]+'</span></div>';
    });
    bar.innerHTML=h;
  }
  // 章节名 / 条数只在本项目有数据时才写，避免把别的书的名字留在标题栏
  function paintReviewMeta(){
    var M=REVIEW.meta||{},n=REVIEW.ready?REVIEW.count:0;
    var chap=M.chapter||'';
    document.title='米稿'+(chap?(' · '+chap):'');
    var nc=document.getElementById('navCount');if(nc)paintNavCount(n);
    var ci=document.getElementById('chapinfo');
    if(ci)ci.textContent=chap?(chap+' · '+(M.grade||'')+' · '+n+' 条建议'):'';
    renderStatsBar();
  }

  function refresh(){
    var done=0;
    SEED.forEach(function(r){
      var el=document.querySelector('input[name="d'+r.uid+'"]:checked');
      if(el&&el.value!=='keep')done++;
    });
    var pg=document.getElementById('progress');
    if(pg)pg.textContent='已调整 '+done+' / '+SEED.length;
    syncBlocks();
  }
  refresh();

  var bt=document.getElementById('buildtag');
  var bm=document.querySelector('meta[name="app-build"]');
  if(bt&&bm)bt.textContent=bm.getAttribute('content');

  // ===== 浅色 / 深色模式：只切 <html data-theme>，颜色全在 CSS 变量里 =====
  // 记忆写在 localStorage['migao.theme']，WebView2 的用户数据目录随包走，重启还记得。
  var THEME_KEY='migao.theme';
  function themeNow(){
    return document.documentElement.getAttribute('data-theme')==='dark'?'dark':'light';
  }
  function paintTheme(t){
    var dark=(t==='dark');
    if(dark)document.documentElement.setAttribute('data-theme','dark');
    else document.documentElement.removeAttribute('data-theme');
    var ic=document.getElementById('themeIcon');
    var lb=document.getElementById('themeLabel');
    var MOON='<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor"'
      +' stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">'
      +'<path d="M20.4 14.6A8.6 8.6 0 1 1 9.4 3.6a6.9 6.9 0 0 0 11 11Z"/></svg>';
    var SUN='<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor"'
      +' stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">'
      +'<circle cx="12" cy="12" r="4.1"/>'
      +'<path d="M12 2.6v2.1M12 19.3v2.1M2.6 12h2.1M19.3 12h2.1'
      +'M5.3 5.3l1.5 1.5M17.2 17.2l1.5 1.5M18.7 5.3l-1.5 1.5M6.8 17.2l-1.5 1.5"/></svg>';
    if(ic)ic.innerHTML=dark?SUN:MOON;
    if(lb)lb.textContent=dark?'浅色':'深色';
    var b=document.getElementById('themeBtn');
    if(b)b.title=dark?'切回浅色模式':'切到深色模式';
  }
  function initTheme(){
    var t='light';
    try{t=localStorage.getItem(THEME_KEY)||'light';}catch(e){}
    paintTheme(t);
    var b=document.getElementById('themeBtn');
    if(b)b.onclick=function(){
      var nxt=themeNow()==='dark'?'light':'dark';
      paintTheme(nxt);
      try{localStorage.setItem(THEME_KEY,nxt);}catch(e){}
      stat(nxt==='dark'?'已切到深色模式':'已切回浅色模式');
    };
  }
  initTheme();

  var modal=document.getElementById('aboutModal');
  var ab=document.getElementById('aboutBtn');
  var abBuild=document.getElementById('aboutBuild');
  // 只给用户看构建时间：meta 是「指纹 · 时间」，指纹不进界面
  if(abBuild&&bm)abBuild.textContent=(bm.getAttribute('content')||'').split('·').pop().trim()||'—';
  if(ab&&modal){
    ab.addEventListener('click',function(){modal.hidden=false;});
    // 没有关闭按钮：卡片和遮罩点哪儿都关，Esc 也保留
    modal.addEventListener('click',function(){modal.hidden=true;});
    document.addEventListener('keydown',function(e){
      if(e.key==='Escape'){
        modal.hidden=true;
        if(toneModal)toneModal.hidden=true;
        var um=document.getElementById('updateModal');if(um)um.hidden=true;
        var qm=document.getElementById('quotaModal');if(qm)qm.hidden=true;
      }
    });
  }
  var as=document.getElementById('aboutStudioLink');
  if(as)as.addEventListener('click',function(e){
    e.preventDefault();
    openUrl('https://michaeljeancn.github.io').catch(function(){});
  });
  function showQuotaExhausted(){
    var qm=document.getElementById('quotaModal');if(qm)qm.hidden=false;
  }
  (function bindQuota(){
    var qm=document.getElementById('quotaModal'),qc=document.getElementById('quotaClose');
    if(qc)qc.onclick=function(){if(qm)qm.hidden=true;};
  })();

  // ===== 检查更新：启动静默查一次；帮助菜单点开时无论有没有更新都给结果 =====
  var UPD_CHECKING=false;
  function appVersion(){
    var el=document.getElementById('aboutVersion');
    return ((el&&el.textContent)||'0.0.0').replace(/^v/i,'').trim();
  }
  function verParts(v){
    return String(v||'').replace(/^v/i,'').split(/[.\-+]/).map(function(x){
      var n=parseInt(x,10);return isNaN(n)?0:n;});
  }
  function verNewer(a,b){
    var x=verParts(a),y=verParts(b),n=Math.max(x.length,y.length);
    for(var i=0;i<n;i++){
      var xv=x[i]||0,yv=y[i]||0;
      if(xv!==yv)return xv>yv;
    }
    return false;
  }
  function showUpdate(title,desc,notes,url){
    var m=document.getElementById('updateModal');
    if(!m)return;
    document.getElementById('updTitle').textContent=title;
    document.getElementById('updDesc').textContent=desc||'';
    var nb=document.getElementById('updNotes');
    nb.textContent=notes||'';nb.hidden=!notes;
    var go=document.getElementById('updGo');
    go.hidden=!url;
    go.onclick=url?function(){openUrl(url).catch(function(){
      stat('打不开下载页：'+url,'var(--warn)');});}:null;
    m.hidden=false;
  }
  var updClose=document.getElementById('updClose');
  if(updClose)updClose.onclick=function(){
    var m=document.getElementById('updateModal');if(m)m.hidden=true;
  };
  function runQuotaStep(){
    if(!NATIVE)return Promise.reject(new Error('浏览器模式不能检查更新'));
    return setDir().then(function(dir){
      var token='quota-'+Date.now()+'-'+Math.random().toString(36).slice(2,7);
      var status=pjoin(dir,'_运行状态_quota.json');
      return native('migao.engine.run',{step:'quota',project:dir,token:token}).then(function(r){
        if(!r||r.ok!==true)throw new Error('引擎没有启动');
        return new Promise(function(res,rej){
          var n=0;
          var tm=setInterval(function(){
            n++;
            native('migao.fs.readText',{path:status}).then(function(x){
              if(!x||x.ok!==true||!x.text)return;
              var s;try{s=JSON.parse(x.text);}catch(e){return;}
              if(String(s.token||'')!==token)return;
              if(s.state==='done'){clearInterval(tm);res(s.result||{});}
              else if(s.state==='error'){clearInterval(tm);rej(new Error(s.error||'检查失败'));}
            }).catch(function(){});
            if(n>90){clearInterval(tm);rej(new Error('等太久了，没收到服务器结果'));}
          },250);
        });
      });
    });
  }
  function quotaPublicVersion(){
    var q=QUOTA_PUBLIC||{};
    if(!q.base_url)return Promise.reject(new Error('缺少额度服务器配置'));
    var url=String(q.base_url).replace(/\/$/,'')+'/api/version?sharecode='+encodeURIComponent(q.sharecode||'');
    return fetch(url,{cache:'no-store'}).then(function(r){
      if(!r.ok)throw new Error('HTTP '+r.status);
      return r.json();
    }).then(function(d){
      if(!d||d.ok!==true)throw new Error((d&&d.error)||'版本接口失败');
      return {ok:true,version:String(d.version||'')};
    });
  }
  function hasSavedCard(){
    if(!NATIVE)return Promise.resolve(false);
    return setDir().then(function(dir){
      return native('migao.fs.readText',{path:pjoin(dir,'设置.json')});
    }).then(function(r){
      if(!r||r.ok!==true||!r.text)return false;
      var c={};try{c=JSON.parse(r.text);}catch(e){return false;}
      if(c.llm&&c.llm.mode==='local')return false;
      var rm=(c.llm&&c.llm.remote)||{};
      return !!rm.card_enc;
    }).catch(function(){return false;});
  }
  function refreshQuotaStatus(){
    if(!NATIVE)return Promise.resolve(false);
    return hasSavedCard().then(function(has){
      if(!has){QUOTA_INFO={};paintProject();return false;}
      return runQuotaStep().then(function(res){
        if(res&&res.has_card&&res.remaining!=null){
          QUOTA_INFO=res;paintProject();return true;
        }
        QUOTA_INFO={};paintProject();return false;
      }).catch(function(){return false;});
    });
  }
  function checkUpdates(manual){
    if(UPD_CHECKING){if(manual)stat('正在检查更新…','var(--ink-60)');return;}
    UPD_CHECKING=true;
    var cur=appVersion();
    var get=quotaPublicVersion().catch(function(){return runQuotaStep();});
    get.then(function(res){
      UPD_CHECKING=false;
      if(!res||res.ok!==true){
        if(manual){
          showUpdate('检查更新失败','暂时连不上米稿额度服务器，请稍后再试。');
        }
        return;
      }
      if(res.has_card&&res.remaining!=null){
        QUOTA_INFO=res;paintProject();
      }else if(res.has_card===false){
        QUOTA_INFO={};paintProject();
      }
      var ver=String(res.version||'').replace(/^v/i,'').trim();
      if(ver&&verNewer(ver,cur)){
        showUpdate('发现新版本 v'+ver,'当前版本 v'+cur+'。下载后覆盖安装即可。','',
                   'https://github.com/michaeljeancn/migao-sfx-workbench/releases/');
      }else if(manual){
        showUpdate('已是最新版本','当前版本 v'+cur+'，服务器版本 v'+(ver||cur)+'。');
      }
    }).catch(function(e){
      UPD_CHECKING=false;
      if(manual)showUpdate('检查更新失败',String((e&&e.message)||e||'请稍后再试。'));
    });
  }

  // ===== 确认按钮：优先写进项目目录，失败才回落旧通道 =====
  // 已选原稿 → 项目目录/评审/我的处置.json（带 project_id / source_sha256 / line_base）；
  // 未选原稿 → 桌面壳写 exe 同级 我的处置.json；浏览器 / --serve 沿用同源 POST /submit。
  // 只有真保存成功才显示绿色；任何失败都如实显示琥珀色「未保存」。
  function saveLegacy(payload,n,prefix){
    var body=JSON.stringify(payload,null,2);
    stat('正在提交…','var(--ink-50)');
    var job;
    try{
      if(NATIVE){
        job=native('migao.saveFeedback',payload).then(function(r){
          if(!r||r.ok!==true)throw new Error('save-failed');
          return '已保存 '+n+' 条'+(r.path?' → '+r.path:'');
        });
      }else{
        job=fetch('submit',{method:'POST',headers:{'Content-Type':'text/plain;charset=UTF-8'},body:body})
          .then(function(r){ if(!r.ok) throw new Error('bad'); return r.text(); })
          .then(function(t){
            // 只有真服务会回「已保存 N 条」；静态资源回的是 HTML，不能只看状态码。
            if(t.indexOf('已保存')!==0) throw new Error('no-server');
            return t;
          });
      }
    }catch(e){ job=Promise.reject(e); }
    return job.then(function(t){
      stat((prefix?prefix+'；':'')+'已确认 ✓ '+t+'，可以继续推进','var(--ok)');
    }).catch(function(){
      window.__lastPayload=body;
      stat('未保存：保存通道没回应（'+n+' 条只在内存里）','var(--warn)');
    });
  }
  function saveProject(){
    var payload=buildPayload();
    var n=payload.entries.length;
    if(!PROJ||!NATIVE)return saveLegacy(payload,n);
    var p=pjoin(projFile('评审'),'我的处置.json');
    stat('正在保存项目…','var(--ink-50)');
    return ensureDir(projFile('评审')).catch(function(){}).then(function(){
      return writeJson(p,attach(payload));
    }).then(function(r){
      if(!r||!r.ok)throw new Error('write-failed');
      PROJ.stage='reviewed';PROJ.files=PROJ.files||{};PROJ.files['我的处置.json']=p;
      return writeProjectFile();
    }).then(function(){
      stat('已确认 ✓ 保存 '+n+' 条 → '+p,'var(--ok)');
      renderFlow();
      // 已确认处置＝评审结束：若画本也已全书产出，就后台接全书推断；
      // 否则照旧显式出成品（maybeAutoDeliver 返回 false 表示没启动）。
      if(!maybeAutoDeliver('save'))openNextStep('deliver');
    }).catch(function(){
      return saveLegacy(payload,n,'项目目录写入失败，已回落旧通道');
    });
  }
  // 出成品要用全书的对白归属；只判了样章就出稿，成品会缺两百多章的角色。
  // 引擎会拒，但那要等全书分析跑完才报，不如在点下去的时候就说清楚。
  function guardDeliver(){
    if(PROJ&&PROJ.cast_all===false){
      goPane('castline');
      stat('全书角色还没判完：点页面底部「全书角色还没判 · 现在判完」，判完再出成品','var(--warn)');
      return false;
    }
    return true;
  }
  window.submitFeedback=function(){
    if(!guardDeliver())return;
    saveProject();
  };

  var zoomLevel=1;
  function applyZoom(silent){
    var app=document.querySelector('.app');
    if(app){
      app.style.zoom=zoomLevel;
      // zoom 只按倍率放大绘制，不会把「可用宽度」同步缩小 —— 结果 150% 时右侧一截直接跑到窗口外，
      // 「未选原稿」「确认修改完毕」点不到，下边状态栏也看不见。
      // 把逻辑尺寸按 1/倍率 反算回去，缩放后再乘回来正好铺满视口。
      var w=document.documentElement.clientWidth;
      var h=document.documentElement.clientHeight;
      if(w>0)app.style.width=(w/zoomLevel)+'px';
      if(h>0)app.style.height=(h/zoomLevel)+'px';
    }
    if(!silent)stat('缩放 '+Math.round(zoomLevel*100)+'%');
  }
  // 拖动窗口 / 最大化都要重算，否则固定 px 会留下白边
  window.addEventListener('resize',function(){applyZoom(true);});
  applyZoom(true);
  // 打开项目时自愈旧数据：早期「头三章合并」每章都从 uid=0 重新编号，
  // 同一份评审数据里会有多个同 uid 的条目。uid 是卡片 DOM id / 单选组名 /
  // 备注框索引的唯一键，重名时 onDisp 会去改隐藏容器里另一张同名卡片，
  // 弹窗里点「修改 / 新增 / 删除」界面毫无变化。只在 uid 重复或非法时按
  // 数组顺序重编，本来合法的数据原样保留；这样旧 评审数据.json 不用重新生成。
  (function(){
    var orig=window.__loadReview;
    if(typeof orig!=='function')return;
    window.__loadReview=function(data){
      var rs=data&&data.recs;
      if(Object.prototype.toString.call(rs)==='[object Array]'){
        var seen={},bad=false;
        rs.forEach(function(r){
          var u=r.uid,k=String(u);
          if(typeof u!=='number'||!isFinite(u)||u<0||u!==Math.floor(u)||seen[k])bad=true;
          seen[k]=1;
        });
        if(bad)rs.forEach(function(r,i){r.uid=i;});
      }
      return orig(data);
    };
  })();
  function resetAll(){
    SEED.forEach(function(r){
      var k=document.querySelector('input[name="d'+r.uid+'"][value="keep"]');
      if(k)k.checked=true;
      var note=document.querySelector('textarea[data-note="'+r.uid+'"]');
      if(note)note.value='';
    });
    HIST.push(CUR);CUR=snap();HFUT=[];refresh();
    stat('已清除所有处置');
  }
  // ===== 撤销 / 重做：按处置快照，程序回写不会触发 change，不会自我循环 =====
  var HIST=[],HFUT=[],CUR=null;
  function snap(){
    var a=[];SEED.forEach(function(r){
      var el=document.querySelector('input[name="d'+r.uid+'"]:checked');
      var note=document.querySelector('textarea[data-note="'+r.uid+'"]');
      a.push([r.uid,el?el.value:'keep',note?note.value:'']);
    });return a;
  }
  function restore(a){
    a.forEach(function(x){
      var k=document.querySelector('input[name="d'+x[0]+'"][value="'+x[1]+'"]');
      if(k)k.checked=true;
      var note=document.querySelector('textarea[data-note="'+x[0]+'"]');
      if(note)note.value=x[2];
    });
    refresh();
  }
  function undo(){if(!HIST.length){stat('没有可撤销的操作');return;}
    HFUT.push(CUR);CUR=HIST.pop();restore(CUR);stat('已撤销');}
  function redo(){if(!HFUT.length){stat('没有可重做的操作');return;}
    HIST.push(CUR);CUR=HFUT.pop();restore(CUR);stat('已重做');}
  // ===== 查找：定位到含关键字的原文 / 建议卡片 =====
  var findQ='',findIdx=0;
  function clearHits(){
    [].slice.call(document.querySelectorAll('.find-hit')).forEach(function(x){x.classList.remove('find-hit');});
  }
  function doFind(next){
    if(!next){
      var q=window.prompt('查找原文或建议中的文字：',findQ||'');
      if(q===null)return;
      findQ=String(q).trim();findIdx=0;
    }
    if(!findQ){stat('没有输入查找内容');return;}
    clearHits();
    var cards=[].slice.call(document.querySelectorAll('.ms-l'));
    var hits=cards.filter(function(x){return (x.textContent||'').indexOf(findQ)>=0;});
    if(!hits.length){stat('没有找到「'+findQ+'」','var(--warn)');return;}
    var el=hits[findIdx%hits.length];findIdx=(findIdx+1)%hits.length;
    el.classList.add('find-hit');el.scrollIntoView({block:'center'});
    stat('找到 '+hits.length+' 处，当前第 '+(hits.indexOf(el)+1)+' 处');
  }
  var LAST_ACT={};
  function doAct(a){
    // 生成锁：进行期间拦截确认类动作（保留 / 生成 / 切回评审 / 清除处置），
    // 与 onNativeMenu 的菜单拦截保持一致，键盘快捷键也一并挡住。
    if(GEN_LOCK&&(a==='keepall'||a==='reset'||a==='pane:review'||
        a.indexOf('generate:')===0)){
      stat('正在生成，请等这一步跑完（评审区已锁定）','var(--warn)');
      return;
    }
    // 宿主快捷键与页面 keydown 可能同时触发同一个动作；合并窗口防保存两次。
    // 缩放类用 60ms：同一毫秒级的双触发照样合并，但人手连按（>80ms）不会被吞掉。
    var t=Date.now(), win=/^zoom/.test(a)?60:220;
    if(LAST_ACT[a]&&t-LAST_ACT[a]<win)return;
    LAST_ACT[a]=t;
    act(a);
    if(a==='export'){saveProject();}
    else if(a==='project-new'){newProject();}
    else if(a==='project-open'){openProjectDialog();}
    else if(a==='project-recent'){recentProjects();}
    else if(a==='project-addfile'){addSource();}
    else if(a==='project-removefile'){goPane('files');stat('在「项目文件」里点某份的「移除」即可','var(--ok)');}
    else if(a==='project-saveas'){saveProjectAs();}
    else if(a==='project-reveal'){
      if(PROJ)reveal(PROJ.project_dir);else stat('还没有项目：先「文件 → 新建项目…」','var(--warn)');
    }
    else if(a==='project-info'){openProjModal();}
    else if(a==='project-close'){closeProject();}
    else if(a==='app-quit'){native('migao.app.quit',{}).catch(function(){});}
    else if(a==='undo'){undo();}
    else if(a==='redo'){redo();}
    else if(a==='find'){doFind(false);}
    else if(a==='findnext'){doFind(true);}
    else if(a==='reload'){location.reload();}
    else if(a==='keepall'){
      if(typeof markAllKeep==='function')markAllKeep();
      HIST.push(CUR);CUR=snap();HFUT=[];refresh();
      stat('已全部按「保留」处理');
    }
    else if(a==='reset'){resetAll();}
    else if(a==='about'){if(modal)modal.hidden=false;}
    else if(a==='feedback'){openFeedback();}
    else if(a==='app-settings'){openSettings();}
    else if(a==='check-update'){checkUpdates(true);}
    else if(a==='job-progress'){showJobProgress();}
    else if(a==='tone'){openTone();}
    else if(a==='tone-skip'){skipTone();}
    else if(a==='help-tips'){toggleHelp();}
    else if(a==='generate:one'){generateOne();}
    else if(a==='generate:new'){generateNew();}
    else if(a==='generate:all'){generateAll();}
    else if(a.indexOf('pane:')===0){goPane(a.slice(5));}
    else if(a==='zoomin'){zoomLevel=Math.min(2,zoomLevel+0.1);applyZoom();}
    else if(a==='zoomout'){zoomLevel=Math.max(0.7,zoomLevel-0.1);applyZoom();}
    else if(a==='zoomreset'){zoomLevel=1;applyZoom();}
    else if(a==='flow:identify'){flowStep('identify');}
    else if(a==='flow:sampleCount'){openProjModal(true);}
    else if(a==='flow:outputDir'){
      if(!PROJ)stat('还没有项目：先「文件 → 新建项目…」','var(--warn)');
      else ensureDir(PROJ.output_dir).catch(function(){}).then(function(){reveal(PROJ.output_dir);});
    }
    else if(a==='flow:sample'){flowStep('sample');}
    else if(a==='flow:sampleView'){
      if(PROJ&&PROJ.files&&PROJ.files['样章评审.html'])reveal(PROJ.files['样章评审.html']);
      else {flowStep('sample');stat('还没有生成样章评审；点「生成样章评审」出样章','var(--warn)');}
    }
    else if(a==='flow:deliver'){flowStep('delivered');}
    else if(a==='flow:rebuild'){flowStep('rebuild');openTone();}
  }
  CUR=snap();
  document.addEventListener('change',function(e){
    if(e.target&&e.target.name&&e.target.name.charAt(0)==='d'){
      HIST.push(CUR);if(HIST.length>60)HIST.shift();HFUT=[];CUR=snap();refresh();
    }
  });
  // 快捷键（与原生菜单并列；桌面里两者可能同时触发，由 doAct 去重）
  document.addEventListener('keydown',function(e){
    var k=e.key;
    if(e.ctrlKey&&!e.shiftKey&&!e.altKey){
      if(k==='s'){e.preventDefault();doAct('export');}
      else if(k==='r'){e.preventDefault();doAct('reload');}
      else if(k==='z'){e.preventDefault();doAct('undo');}
      else if(k==='y'){e.preventDefault();doAct('redo');}
      else if(k==='f'){e.preventDefault();doAct('find');}
      else if(k==='1'){e.preventDefault();doAct('pane:files');}
      else if(k==='2'){e.preventDefault();doAct('pane:tone');}
      else if(k==='3'){e.preventDefault();doAct('pane:review');}
      else if(k==='4'){e.preventDefault();doAct('pane:manual');}
      else if(k==='='||k==='+'){e.preventDefault();doAct('zoomin');}
      else if(k==='-'){e.preventDefault();doAct('zoomout');}
      else if(k==='0'){e.preventDefault();doAct('zoomreset');}
    }else if(e.ctrlKey&&e.shiftKey&&(k==='K'||k==='k')){
      e.preventDefault();doAct('keepall');
    }else if(k==='F1'){e.preventDefault();doAct('pane:manual');}
    else if(k==='F2'){e.preventDefault();doAct('feedback');}
    else if(k==='F3'){e.preventDefault();doAct('findnext');}
  });

  // ===== 原生菜单栏（app.json menus）→ Zig event_fn → migao.menu 事件 =====
  // 每个菜单项都必须映射到上面真实存在的动作，不允许「点了没反应」。
  var NATIVE_MENU={
    'migao.project.new':'project-new','migao.project.open':'project-open',
    'migao.project.recent':'project-recent','migao.project.addFile':'project-addfile',
    'migao.project.removeFile':'project-removefile','migao.project.save':'export',
    'migao.project.saveas':'project-saveas','migao.project.reveal':'project-reveal',
    'migao.project.info':'project-info',
    'migao.project.close':'project-close','migao.app.quit':'app-quit',
    'migao.edit.undo':'undo','migao.edit.redo':'redo',
    'migao.edit.find':'find','migao.edit.findnext':'findnext',
    'migao.pane.files':'pane:files','migao.pane.tone':'pane:tone',
    'migao.pane.cast':'pane:cast','migao.pane.castline':'pane:castline',
    'migao.pane.review':'pane:review',
    'migao.pane.manual':'pane:manual','migao.pane.help':'pane:manual',
    'migao.zoom.in':'zoomin','migao.zoom.out':'zoomout','migao.zoom.reset':'zoomreset',
    'migao.reload':'reload','migao.view.progress':'job-progress',
    'migao.tone':'pane:tone','migao.tone.skip':'tone-skip','migao.about':'about',
    'migao.keepall':'keepall','migao.reset':'reset',
    'migao.generate.one':'generate:one','migao.generate.new':'generate:new','migao.generate.all':'generate:all',
    'migao.help.tips':'help-tips','migao.save':'export','migao.feedback':'feedback',
    'migao.settings':'app-settings','migao.checkupdate':'check-update'
  };
  function onNativeMenu(x){
    var d=(x&&x.detail)?x.detail:x;
    var c=d&&d.command;
    // 生成锁：进行期间，保留 / 生成* 这类确认类命令全部拦截（等效禁用），
    // 防止用户在评审区反复点确认或在菜单里误触发重复生成。
    if(GEN_LOCK&&(c==='migao.keepall'||c==='migao.reset'||
        (c&&c.indexOf('migao.generate.')===0))){
      stat('正在生成，请等这一步跑完（评审区已锁定）','var(--warn)');
      return;
    }
    if(NATIVE_MENU[c])doAct(NATIVE_MENU[c]);
  }
  // 只监听 CustomEvent，不要同时用 window.zero.on：
  // 宿主 window.zero._emit(name,detail) 内部既回调 on() 注册的监听、又派发 CustomEvent，
  // 两个都监听会让一次菜单点击执行两遍动作（保存写两次、提示弹两遍）。
  window.addEventListener('native-sdk:migao.menu',function(e){onNativeMenu(e);});

  // ===== 新增：文件管理 / 帮助提示 / 生成 / 两列样章 / 使用手册 =====
  function helpOn(){return PROJ?PROJ.settings.help_tips!==false:true;}
  function applyHelp(){document.body.classList.toggle('help-off',!helpOn());}
  function setHelp(on){
    if(PROJ){PROJ.settings=PROJ.settings||{};PROJ.settings.help_tips=on;writeProjectFile();}
    applyHelp();
  }
  function toggleHelp(){var on=!helpOn();setHelp(on);stat('功能说明提示：'+(on?'开':'关'),'var(--ok)');}
  function addSource(){
    // 没有项目时这一步等价于新建项目：用户允许跳过引导，就不能让「打开新文件」变成死按钮
    if(!PROJ)return newProject();
    if(!NATIVE){stat('加入新文稿需要桌面应用（浏览器预览没有原生文件对话框）','var(--warn)');return Promise.reject();}
    PROJ.sources=PROJ.sources||[];
    return native('native-sdk.dialog.openFile',{title:'选择要加入的原稿（可多选：txt / md / docx / doc / odt）',allowMultiple:true})
      .then(function(files){
        if(!files||!files.length){stat('已取消加入原稿','var(--ink-50)');return;}
        var added=[],skipped=[];
        stat('正在读取 '+files.length+' 份原稿…','var(--ink-50)');
        return files.reduce(function(chain,f){
          return chain.then(function(){
            if(!/[.](txt|md|markdown|docx|doc|odt)$/i.test(f)){skipped.push(stemOf(f)||f);return;}
            return native('migao.project.describeSource',{source:f}).then(function(r){
              if(!r||!r.ok||!r.source)throw new Error('describe-failed: '+f);
              var s=r.source;
              var dup=PROJ.sources.some(function(x){return x.sha256&&x.sha256===s.sha256;})
                ||added.some(function(x){return x.sha256===s.sha256;});
              if(dup){skipped.push(s.stem||s.path);return;}
              PROJ.sources.push(s);added.push(s);
            });
          });
        },Promise.resolve()).then(function(){
          return writeProjectFile();
        }).then(function(){
          paintProject();
          var fs=document.getElementById('pane-files');
          if(fs&&fs.classList.contains('active'))renderFiles();
          if(!added.length){
            stat('没有加入新原稿'+(skipped.length?('（已在项目里或不支持：'+skipped.join('、')+'）'):''),'var(--warn)');
            return;
          }
          stat('已加入 '+added.length+' 份原稿'+(skipped.length?('；跳过 '+skipped.length+' 份（重复或不支持）'):''),'var(--ok)');
        });
      }).catch(function(e){stat('加入原稿失败：'+((e&&e.message)||e),'var(--warn)');});
  }
  function removeSource(idx){
    if(!PROJ)return;
    if(PROJ.sources.length<=1){stat('至少要保留一份原稿，否则项目进行不下去','var(--warn)');return;}
    var s=PROJ.sources[idx];
    if(!confirm('确定从项目移除「'+(s.stem||s.path)+'」？\\n（只是从项目里去掉，原文件不动）'))return;
    var wasPrimary=(PROJ.primary===idx);
    PROJ.sources.splice(idx,1);
    if(wasPrimary)PROJ.primary=0;
    else if(idx<PROJ.primary)PROJ.primary--;
    writeProjectFile().then(function(){
      paintProject();
      var fs=document.getElementById('pane-files');
      if(fs&&fs.classList.contains('active'))renderFiles();
      stat('已移除 '+(s.stem||s.path),'var(--ok)');
    });
  }
  function setPrimary(idx){
    if(!PROJ)return;
    if(idx===PROJ.primary){stat('这份已是主文稿','var(--ink-50)');return;}
    PROJ.primary=idx;
    writeProjectFile().then(function(){
      paintProject();
      var fs=document.getElementById('pane-files');
      if(fs&&fs.classList.contains('active'))renderFiles();
      touchIndex();
      stat('已设为主文稿 → '+(PROJ.sources[idx].stem||PROJ.sources[idx].path),'var(--ok)');
    });
  }
  function renderFiles(){
    var box=document.getElementById('fileList');if(!box)return;
    if(!PROJ){
      box.innerHTML='<li class="file-empty">还没有项目。点下面的「打开新文件」选一份原稿，就当场建一个新项目；'
        +'已有项目用「文件 → 打开项目…」。</li>';
      return;
    }
    box.innerHTML='';
    PROJ.sources.forEach(function(s,i){
      var lb=s.line_base||{};
      var meta=(lb.count?lb.count+' 行':'');
      if(s.text_count!=null)meta+=(meta?' · ':'')+fmtNum(s.text_count)+' 字';
      if(lb.status&&lb.status!=='text-ready')meta+=' · '+lb.status;
      var li=document.createElement('li');
      li.className='file-item'+(i===PROJ.primary?' primary':'');
      li.innerHTML='<div class="file-ord">'+(i+1)+'</div>'
        +'<div class="file-main"><div class="file-name">'+esc(s.stem||s.path)+'</div>'
        +'<div class="file-meta">'+esc(s.path||'')+'</div>'
        +'<div class="file-meta">'+esc(meta)+'</div></div>'
        +'<div class="file-badge'+(i===PROJ.primary?' gen':'')+'">'+(i===PROJ.primary?'★ 主文稿':'原稿')+'</div>'
        +'<div class="file-act">'
        +'<button class="mini" data-act="up" data-i="'+i+'" title="上移"'+(i===0?' disabled':'')+'>↑</button>'
        +'<button class="mini" data-act="down" data-i="'+i+'" title="下移"'
        +(i===PROJ.sources.length-1?' disabled':'')+'>↓</button>'
        +(i===PROJ.primary?'':'<button class="mini primary" data-act="primary" data-i="'+i+'">设为主文稿</button>')
        +'<button class="mini danger" data-act="remove" data-i="'+i+'"'
        +(PROJ.sources.length<=1?' disabled title="至少要保留一份原稿"':'')+'>移除</button>'
        +'</div>';
      box.appendChild(li);
    });
    [].slice.call(box.querySelectorAll('button[data-act]')).forEach(function(b){
      b.addEventListener('click',function(){
        if(b.disabled)return;
        var i=parseInt(b.getAttribute('data-i'),10),a=b.getAttribute('data-act');
        if(a==='primary')setPrimary(i);
        else if(a==='up')moveSource(i,-1);
        else if(a==='down')moveSource(i,1);
        else removeSource(i);
      });
    });
  }
  // 调整原稿顺序（顺序即生成顺序）；主文稿跟着那份文稿走，不跟位置走
  function moveSource(idx,d){
    if(!PROJ)return;
    var j=idx+d;
    if(j<0||j>=PROJ.sources.length)return;
    var arr=PROJ.sources,t=arr[idx];arr[idx]=arr[j];arr[j]=t;
    if(PROJ.primary===idx)PROJ.primary=j;
    else if(PROJ.primary===j)PROJ.primary=idx;
    writeProjectFile().then(function(){
      paintProject();renderFiles();
      stat('已调整顺序：'+(arr[j].stem||arr[j].path)+' → 第 '+(j+1)+' 位','var(--ok)');
    });
  }
  function renderGen(){
    var box=document.getElementById('genBox');if(!box)return;
    if(!PROJ){box.innerHTML='<div class="pane-head" style="color:#9c9fa5">还没有项目：先「文件 → 新建项目…」选原稿。</div>';return;}
    var ps=primarySource();
    box.innerHTML='<div class="step">生成由软件自己完成，你不用输命令：<br>'
      +'· <b>样章评审</b>：在「样章对白检查」页底部点「保存，下一步」，按当前基调出前几章的样章；<br>'
      +'· <b>生成全书成品</b>：按你确认过的处置重算全书，Word 放在原稿同一级文件夹。</div>'
      +'<div style="margin-top:12px;display:flex;gap:10px;flex-wrap:wrap">'
      +'<button class="btn btn-primary" id="genReview">下一步：确认角色与对白</button>'
      +'<button class="btn btn-outline" id="genDeliver">生成全书成品</button></div>'
      +(ps?'<div class="flow-p" style="margin-top:10px">主文稿示例：'+esc(demoDocPath())+'</div>':'');
    var a=document.getElementById('genReview'),b=document.getElementById('genDeliver');
    if(a)a.onclick=function(){openNextStep('sample');};
    if(b)b.onclick=function(){if(guardDeliver())runJob('deliver');};
  }
  function renderManual(){
    var box=document.getElementById('manualBox');if(!box)return;
    box.innerHTML=''
      +'<h3>〇、这个软件是干什么的</h3>'
      +'<div class="step">你把一本小说（txt / word 文件）交给它，它帮你算出<b>每一句对白是谁说的</b>，'
      +'再把结果写成一份给配音员用的「画本」：每句话前面标着说话人和性别，同一角色全书同一个颜色。'
      +'顺带标出哪里该加音乐、哪里该加音效。<br>'
      +'它<b>不改你的原稿</b>——原文件只读，所有成品另存一份，放在原稿旁边。</div>'
      +'<h3>一、工作流程</h3><div id="flowSteps"></div>'
      +'<b>1 项目文件</b> → <b>2 风格基调</b> → <b>3 角色确认</b> → <b>4 样章对白检查</b> → '
      +'<b>5 样章音效检查</b> → <b>生成成品</b>（右上角或页面底部的「确认修改完毕」）。'
      +'每一页底部都有「保存，下一步」，改到哪都能就地保存，不用滚回页面顶上找按钮。</div>'
      +'<h3>二、样章音效检查怎么用</h3>'
      +'<div class="step">1. 每段原文下面是系统给的音效 / 音乐建议，颜色只表示「这条是怎么来的」，不是好坏。<br>'
      +'2. 每条默认「保留」；不要就选处置：改位置 / 改描述 / 新增其他类型 / 删除。<br>'
      +'3. 拿不准的留着不动，把「问题类型」改一下留给后面判断。<br>'
      +'4. 想让全书都不出现某种声音，就在备注里写「全文都不需要X」；只删这一条直接选「删除」。<br>'
      +'5. 这只是<b>辅助工具</b>：AI 给的是参考，<b>它不会也不应该代替你思考</b>——哪条不对、该改成什么，都由你定；拿不准就先留着。<br>'
      +'6. 全部看完，点页面底部（或右上角）「确认修改完毕」：处置先存进项目目录，软件随即开始按这些处置重算全书，跑完直接告诉你成品放在哪。</div>'
      +'<h3>三、制作精度怎么选（四档）</h3>'
      +'<div class="step">风格基调编辑页的<b>「制作精度」决定给多少</b>：场景搭建几组、音乐几首、音效几条、音效组合几套。'
      +'它和「作品类型 / 基调」是两件事——后者决定<b>什么味</b>，两个一起用、互不覆盖。'
      +'<table class="grade-tbl"><thead><tr><th>档位</th><th>场景搭建</th><th>音乐</th><th>音效</th><th>音效组合</th></tr></thead><tbody>'
      +'<tr><td>简配</td><td>不做</td><td>2–3 首（覆盖 40–60%）</td><td>2–4 条</td><td>不做</td></tr>'
      +'<tr><td>中配</td><td>1–2 组</td><td>3–4 首（覆盖 60–80%）</td><td>6–10 条</td><td>不做</td></tr>'
      +'<tr><td>精配</td><td>2–3 组</td><td>5 首左右（覆盖 80% 以上）</td><td>10 条以上</td><td>1–3 套，每套至少 3 个叠加音效</td></tr>'
      +'<tr><td>完整版</td><td>按需</td><td>放在真正合适的位置</td><td>按需：每个互动动作都有动效</td><td>按需，特殊效果主动构思</td></tr>'
      +'</tbody></table>'
      +'<div style="margin-top:10px">数量按<b>成品 8–10 分钟</b>估算，是参考值不是硬限制：单场戏可以铺满，全书均值回到档位区间即可。'
      +'<b>完整版不设上限</b>，条数会远多于常规量级，偏影视后期，需要你自己做取舍。<br>'
      +'改了档位要<b>重新生成样章</b>才看得到差别——样章和成品都按这个档位算。没选过的一律按精配。</div></div>'
      +'<h3>四、多份文稿 / 拆书</h3>'
      +'<div class="step">原文特别大、被拆成多份（如《某书-画本【第1章-第100章】》等）时：<b>直接打开项目 → 文件 → 打开新文件</b>把每份加进来。'
      +'风格基调 / 样章评审按统一设置沿用，<b>不用重复选</b>；切到「主文稿」后再生成，即按新主文稿重算。删除只从项目里去掉，原文件不动。</div>'
      +'<h3>五、生成样章与成品</h3><div id="genBox"></div>'
      +'<h3>五·二、角色确认（谁是谁）</h3>'
      +'<div class="step">左侧「角色确认」列出从正文里认出的人，连同档位与出现章数。'
      +'这一页只回答「谁是谁」：同一个人的几种叫法（真名、称谓、「穿红衣的男人」）在下方「称呼对应」里并成一个人。'
      +'软件已经确定的收起来，只把拿不准的摆出来，点「证据」能看到出自哪一章、哪一句。<br>'
      +'<b>魔女、伯爵这类身份称呼不是某个人的别名</b>：按上下文逐处判（先填 API Key 更准），'
      +'在「身份称呼 · 逐处归属」里按章列出，每处只改这一行，不牵连别处。<br>'
      +'认错人会让整本书的对白都错位，所以这一页先过一遍再往下走。改完点底部「保存，下一步：样章对白检查」。</div>'
      +'<h3>五·三、样章对白检查（每句归谁）</h3>'
      +'<div class="step">左侧「样章对白检查」按章列出对白，一段来回对白放在一起看：'
      +'行末的角色框点开就是整张角色表，模型给的建议排在最上面，没有的名字直接打。<br>'
      +'每一条对白行只需选<b>角色</b>：真实角色名（可手输新名字）走演员录制；'
      +'<b>龙套（男）/（女）</b>表示龙套人声、可出音效；<b>龙套</b>表示判不出性别、需要你定的龙套（在演员表里定）；<b>音效</b>表示这句没有说话人，直接删掉这行的角色标注。'
      +'主配角的笑、哭、叫喊归声音演员。<br>'
      +'<b>「龙套1」「龙套2」是不分性别的群众声部</b>：软件没能从原文读出这群人的性别，'
      +'就按同一场里出现的先后编成 1、2、3，交给你在演员表里定——不同场次不会重名，'
      +'同一场里前面出现过的龙套后面不会再换号。<br>'
      +'<b>判得出性别的仍写成「龙套（男）」「龙套（女）」</b>，可以直接按性别批量挂一个演员。<br>'
      +'一句话里只标某几个字（如一声笑）时，<b>双击那一句</b>，想标半句就先拖选那几个字再双击。<br>'
      +'<b>角色和对白都是全书判的</b>：建工程后就在后台跑，判完这里列出的就是全书角色，不用你再点一次；'
      +'判完才有完整画本（<书名>_画本.docx）与角色表（<书名>_角色表.xlsx），都放在源稿同级，原稿只读不改。'
      +'演员录制清单留在项目目录。</div>'
      +'<h3>五·四、样章音效检查（音效与音乐）</h3>'
      +'<div class="step">左侧「样章音效检查」逐行给出音效与音乐建议，改完点底部「确认修改完毕」，软件按你的处置重算全书；'
      +'全书成品（<书名>_画本_音效标注.docx）也在源稿同级。</div>'
      +'<h3>六、遇到问题怎么办</h3>'
      +'<div class="step">'
      +'<b>① 先试最简单的两步</b>：关掉软件重开一次；还不行就点右上角齿轮（或按 Ctrl+,）看看 Key 填了没有。<br>'
      +'<b>② 页面白屏 / 点了没反应 / 弹出看不懂的错误</b>：点下面的「报告问题」按钮，软件会自动把出错信息、版本号、系统环境打包发给我：'
      +'<button class="btn btn-outline" id="manualFeedback" style="margin-left:6px">报告问题</button>'
      +'也可以按 <b>F2</b>，或走菜单「帮助 → 报告问题…」。'
      +'发出去之前你可以先看一眼。<b>报告里不会带书名、正文和文件路径</b>。<br>'
      +'<b>③ 判得不对</b>（例如角色张冠李戴）：这不是故障，直接在「角色确认」页改；'
      +'改完点保存，下次重判会保留你的修改。<br>'
      +'<b>④ 想要某个称呼判得更准</b>：不用等我发新版——词表在软件的 <code>engine/role_terms.json</code> 里，'
      +'把认不出的称呼按格式加进对应数组，重启软件就生效。'
      +'</div>'
      +'<h3>七、日常维护（基本不用管）</h3>'
      +'<div class="step">'
      +'<b>换书</b>：文件 → 新建项目…，选新原稿，旧项目不会丢，可以从「最近打开」回去。<br>'
      +'<b>同一个书章拆成几个文件</b>：文件 → 打开新文件，把其余几份加进同一个项目。<br>'
      +'<b>重判全书</b>：角色确认页里点重判；你手改过的行不会被覆盖。<br>'
      +'<b>数据存在哪</b>：项目文件夹（跟着书走，整个文件夹拷走就带走全部进度）；'
      +'设置与 Key 在 <code>%APPDATA%\\米糕声音坊\\文稿工作台\\设置.json</code>（不跟书走）。<br>'
      +'<b>备份</b>：把项目文件夹整个复制一份就是备份；原稿文件本身永不改动。'
      +'</div>'
      +'<h3>八、设置：优先用云端大模型（本地 4B 准确率会下降）</h3>'
      +'<div class="step">推荐先填 <b>API Key</b> 用云端大模型：它能读上下文，角色、对白、音效判得更准。'
      +'只有你明确不想用大模型时，才在设置里选「只用本地 4B」——准确率会下降。点右上角<b>齿轮</b>、按 <b>Ctrl+,</b>，或走菜单「编辑 → 设置…」。'
      +'第一次启动会弹窗问你选哪种；以后点右上角<b>齿轮</b>、按 <b>Ctrl+,</b>，或走菜单「编辑 → 设置…」随时改。'
      +'<button class="btn btn-outline" id="manualSettings" style="margin-left:6px">打开设置</button>'
      +'<div style="margin-top:8px">'
      +'① <b>分析引擎</b>三选一：米稿卡密／第三方 API（云端大模型，推荐最准）／本地小模型 4B（准确率会下降）；不提供手动纯规则档。<br>'
      +'② <b>厂商</b>：选米稿专用、混元 Hy4-flash、DeepSeek、通义千问、智谱、Kimi 或 GPT，地址和模型名会自动填好，你不用管；'
      +'选「自定义」才需要自己填。每项下面有「怎么拿 Key」和「去申请」链接。<br>'
      +'③ <b>API Key</b> 粘贴一次就本机加密保存，换电脑要重新填。<br>'
      +'④ <b>本地模型</b>：只有选「只用本地 4B」时才出现。默认会连同推荐的 Qwen3.5-4B 一起装好；'
      +'不想用它时点「浏览」指定别的 .gguf 文件。<br>'
      +'⑤ 设置存在 <code>%APPDATA%\\米糕声音坊\\文稿工作台\\设置.json</code>，<b>不随项目走</b>；'
      +'你选的基调卡则相反，存在项目文件夹里，整个项目搬走书味也还在。<br>'
      +'⑥ <b>云端连不上会自动退本地 4B</b>：Key 失效、地址或模型名填错、断网、限流时，'
      +'先改用本机 4B 继续跑（准确率会下降），<b>不会直接变成规则结果</b>；'
      +'如果本机 4B 也不可用，会先弹窗询问你是否按纯规则继续——你同意才跑，拒绝就停止，'
      +'绝不静默降级。每次降级都会在状态栏和日志里写明原因。</div></div>';
    renderFlow();renderGen();
    var mfb=document.getElementById('manualFeedback');
    if(mfb)mfb.onclick=openFeedback;
    var ms=document.getElementById('manualSettings');
    if(ms)ms.onclick=openSettings;
  }
  function generateOne(){
    if(!PROJ){stat('还没有项目：先「文件 → 新建项目…」','var(--warn)');return;}
    var ps=primarySource();if(!ps){stat('还没选主文稿','var(--warn)');return;}
    if(guardDeliver())runJob('deliver');
  }
  function generateNew(){
    addSource().then(function(){
      if(!PROJ||!PROJ.sources.length)return;
      if(guardDeliver())runJob('deliver');
    }).catch(function(){});
  }
  function generateAll(){
    if(!PROJ){stat('还没有项目：先「文件 → 新建项目…」','var(--warn)');return;}
    if(guardDeliver())runJob('deliver');
  }

  // ===== 弹窗 / 引导页按钮绑定 =====
  var pmSave=document.getElementById('pmSave');if(pmSave)pmSave.onclick=saveProjectSettings;
  var pmClose=document.getElementById('pmClose');if(pmClose)pmClose.onclick=function(){document.getElementById('projModal').hidden=true;};
  var pmReveal=document.getElementById('pmReveal');if(pmReveal)pmReveal.onclick=function(){if(PROJ)reveal(PROJ.project_dir);};
  // 首次启动弹窗：没配过模型才弹一次，关掉后写标记，不再打扰。
  // 用户说「不该内嵌在欢迎页里」——这是引导，不是欢迎页的一部分。
  var FIRSTRUN_FLAG='首次引导_已显示.json', FIRSTRUN_DONE=false;
  function chooseLocal(){
    var delta={llm:{mode:'local',local:{},remote:{},narrow:true}};
    setStat('正在切到本地 4B…');
    return setDir().then(function(dir){
      return native('migao.fs.ensureDir',{path:dir}).then(function(){
        return native('migao.fs.writeText',{path:pjoin(dir,'设置_待保存.json'),text:JSON.stringify(delta)});
      }).then(function(){return runSettingsStep(dir);});
    }).then(function(){
      QUOTA_INFO={};paintProject();
      setStat('已切到本地 4B：准确率会下降；想更准随时回设置填 API Key','var(--warn)');
    });
  }
  function markFirstRun(){
    FIRSTRUN_DONE=true;
    var m=document.getElementById('firstRunModal');if(m)m.hidden=true;
    if(!NATIVE)return Promise.resolve();
    return setDir().then(function(dir){
      return native('migao.fs.ensureDir',{path:dir}).then(function(){
        return native('migao.fs.writeText',{path:pjoin(dir,FIRSTRUN_FLAG),text:'{}'});
      });
    }).catch(function(){});
  }
  function maybeFirstRun(){
    if(FIRSTRUN_DONE||!NATIVE)return;
    setDir().then(function(dir){
      return native('migao.fs.readText',{path:pjoin(dir,'设置.json')}).catch(function(){return null;})
        .then(function(r){
          return native('migao.fs.readText',{path:pjoin(dir,FIRSTRUN_FLAG)})
            .then(function(x){return {cfg:r,seen:!!(x&&x.ok===true)};})
            .catch(function(){return {cfg:r,seen:false};});
        });
    }).then(function(o){
      var cfg={};try{cfg=JSON.parse((o.cfg&&o.cfg.text)||'{}');}catch(e){}
      var llm=cfg.llm||{},rm=llm.remote||{},m=llm.mode||'remote';
      var configured=!!((rm.key_enc||rm.card_enc)&&m!=='off')||m==='local'||m==='off';
      if(!configured&&!o.seen){var box=document.getElementById('firstRunModal');if(box)box.hidden=false;}
    }).catch(function(){});
  }
  var frKey=document.getElementById('frKeyBtn');if(frKey)frKey.onclick=function(){markFirstRun();openSettings();};
  var frLocal=document.getElementById('frLocalBtn');if(frLocal)frLocal.onclick=function(){
    markFirstRun();
    chooseLocal().catch(function(e){setStat('没切换成功：'+((e&&e.message)||e),'var(--warn)');});
  };
  var frSkip=document.getElementById('frSkipBtn');if(frSkip)frSkip.onclick=function(){markFirstRun();};
  var frModal=document.getElementById('firstRunModal');
  if(frModal)frModal.addEventListener('click',function(e){if(e.target===frModal)markFirstRun();});
  maybeFirstRun();

  // ===== 读入书稿后选模型（12-01 定）=====
  // 有 Key + 用户选择档 → 弹窗让用户定；没 Key → 直接本地 4B，不打扰。
  // 选一次写项目级「模型选择.json」（本次生效）；勾「记住」再写全局 mode。
  function writeProjectChoice(mode){
    if(!PROJ||!PROJ.project_dir||!NATIVE)return Promise.resolve();
    var file=pjoin(PROJ.project_dir,'模型选择.json');
    return native('migao.fs.writeText',{path:file,text:JSON.stringify({mode:mode})});
  }
  function setGlobalMode(mode){
    var delta={llm:{mode:mode,local:{},remote:{},narrow:true}};
    return setDir().then(function(dir){
      return native('migao.fs.ensureDir',{path:dir}).then(function(){
        return native('migao.fs.writeText',{path:pjoin(dir,'设置_待保存.json'),text:JSON.stringify(delta)});
      }).then(function(){return runSettingsStep(dir);});
    }).then(function(s){
      if(mode==='local'){QUOTA_INFO={};paintProject();}
      else{refreshQuotaStatus();}
      return s;
    });
  }
  function decideEngine(){
    if(!NATIVE)return Promise.resolve();
    return setDir().then(function(dir){
      return native('migao.fs.readText',{path:pjoin(dir,'设置.json')}).catch(function(){return null;})
        .then(function(r){
          var cfg={};try{cfg=JSON.parse((r&&r.text)||'{}');}catch(e){}
          var llm=cfg.llm||{},rm=llm.remote||{},mode=llm.mode||'ask';
          var hasKey=!!(rm.key_enc||rm.card_enc);       // 卡密或普通 Key 都算已配置
          // 用户已经在设置里定死（云端/本地）：按定的走，只落到项目级供引擎统一读。
          if(mode==='remote'||mode==='local'){
            if(mode==='remote'&&!hasKey){             // 选了云端却没 Key → 规则要求走本地
              stat('选了云端大模型但还没填 Key，这本书先用本地 4B；填好 Key 可重开书稿再选','var(--warn)');
              return writeProjectChoice('local');
            }
            return writeProjectChoice(mode);
          }
          // ask（用户选择）：没 Key 直接本地；有 Key 才弹窗问。
          if(!hasKey){
            stat('没填 API Key，这本书直接用本地 4B；想更准可在「设置」填 Key','var(--ink-50)');
            return writeProjectChoice('local');
          }
          return new Promise(function(resolve){
            var box=document.getElementById('engineModal');
            if(!box){resolve();return;}
            box.hidden=false;
            function finish(mode,remember){
              box.hidden=true;
              var chain=writeProjectChoice(mode);
              if(remember)chain=chain.then(function(){return setGlobalMode(mode);});
              chain.catch(function(e){stat('模型选择没存上：'+((e&&e.message)||e),'var(--warn)');})
                .then(function(){
                  stat('这本书用'+(mode==='remote'?'云端大模型':'本地 4B')+'判断'+(remember?'，已记住':'（只限这本书）'),'var(--ok)');
                  resolve();
                });
            }
            var cb=setId('engRemember');
            var cloud=setId('engCloudBtn'),local=setId('engLocalBtn');
            if(cloud)cloud.onclick=function(){finish('remote',!!(cb&&cb.checked));};
            if(local)local.onclick=function(){finish('local',!!(cb&&cb.checked));};
          });
        });
    }).catch(function(e){stat('选模型时出了点问题，先按默认继续：'+((e&&e.message)||e),'var(--warn)');});
  }
  var engModal=document.getElementById('engineModal');
  if(engModal)engModal.addEventListener('click',function(e){if(e.target===engModal&&!NATIVE)engModal.hidden=true;});
  var wlNew=document.getElementById('wlNew');if(wlNew)wlNew.onclick=function(){newProject();};
  var wlOpen=document.getElementById('wlOpen');if(wlOpen)wlOpen.onclick=function(){openProjectDialog();};
  var addFileBtn=document.getElementById('addFileBtn');if(addFileBtn)addFileBtn.onclick=addSource;
  ['projModal'].forEach(function(id){
    var m=document.getElementById(id);
    if(m)m.addEventListener('click',function(e){if(e.target===m)m.hidden=true;});
  });
  // 菜单/快捷键之外，也把动作挂到 window，方便页面内其它入口直接调用
  window.newProject=newProject;
  window.openProjectDialog=openProjectDialog;
  window.recentProjects=recentProjects;

  // ===== 报告问题（帮助 → 报告问题 / F2）=====
  // 一次点击就把「当时在做什么 + 异常 + 运行环境」送到开发者手上。
  // 隐私：不带书名、正文、文件路径；项目只带 id 前 8 位。
  var FB_ISSUE='https://github.com/michaeljeancn/migao-sfx-feedback/issues/new';
  var FB_MAIL='mailto:michaeljeancn@outlook.com';
  var FB_MAXURL=7000;
  var ERRLOG=[],ACTLOG=[],ERRDEDUP={};
  try{
    var _el=localStorage.getItem('migao.errlog');
    if(_el){var _a=JSON.parse(_el);if(_a&&_a.length)ERRLOG=_a.slice(-20);}
    // 读走就清空：本次会话的记录由 pushErr 重新写，别把旧记录一轮轮累积下去
    localStorage.removeItem('migao.errlog');
  }catch(e){}
  // 上次运行留下的记录：标出来，否则用户会以为是这次出的错。
  // 旧记录可能是加脱敏之前存的，读回时再过一遍。
  ERRLOG.forEach(function(r){r.prev=true;r.msg=scrub(r.msg);r.stack=scrub(r.stack);});

  function pad2(n){return n<10?'0'+n:''+n;}
  // 脱敏：页面自身路径只留文件名+行列；磁盘绝对路径只留盘符。
  // 书稿目录和文件名都可能含书名，教程式地「只带路径方便定位」会直接把人家的书名发出去。
  function scrub(s){
    var t=String(s==null?'':s);
    t=t.replace(/file:\\/\\/\\/[^\\s"'<>()]+/g,function(m){
      var seg=m.split('/');
      return '<应用>/'+seg[seg.length-1];
    });
    t=t.replace(/[A-Za-z]:\\\\[^\\s"'，。；）)]*/g,function(m){return m.slice(0,2)+'\\\\…';});
    return t;
  }
  function fmtTime(ms){
    var d=new Date(ms||Date.now());
    return pad2(d.getHours())+':'+pad2(d.getMinutes())+':'+pad2(d.getSeconds());
  }
  function stampName(){
    var d=new Date();
    return ''+d.getFullYear()+pad2(d.getMonth()+1)+pad2(d.getDate())+'_'+pad2(d.getHours())+pad2(d.getMinutes());
  }
  function pushErr(kind,msg,stack){
    var text=String(msg==null?'':msg);
    var key=kind+'|'+text.slice(0,120);
    var t=Date.now();
    // 轮询类命令会反复失败：同一句话 30 秒内只记一条，免得把真错误挤掉
    if(ERRDEDUP[key]&&t-ERRDEDUP[key]<30000)return;
    ERRDEDUP[key]=t;
    ERRLOG.push({t:t,kind:kind,msg:scrub(text).slice(0,500),stack:scrub(stack).slice(0,1600)});
    if(ERRLOG.length>20)ERRLOG.shift();
    try{
      // 只落盘本次会话的记录，上次运行的已在弹窗里看过
      localStorage.setItem('migao.errlog',JSON.stringify(ERRLOG.filter(function(r){return !r.prev;})));
    }catch(e){}
  }
  window.__migaoErrors=function(){return ERRLOG.slice();};

  function act(tag){
    var t=Date.now(),last=ACTLOG[ACTLOG.length-1];
    if(last&&last.what===tag&&t-last.t<800)return;
    ACTLOG.push({t:t,what:String(tag)});
    if(ACTLOG.length>14)ACTLOG.shift();
  }

  window.addEventListener('error',function(e){
    if(!e)return;
    var st=(e.error&&e.error.stack)||((e.filename||'')+':'+(e.lineno||0)+':'+(e.colno||0));
    pushErr('js',e.message||'脚本错误',st);
  });
  window.addEventListener('unhandledrejection',function(e){
    var r=e&&e.reason;
    pushErr('promise',(r&&r.message)||r||'未处理的 Promise 拒绝',r&&r.stack);
  });

  function envPairs(){
    var ua=navigator.userAgent||'';
    var mm=ua.match(/Windows NT ([\\d.]+)/);
    var os=mm?('Windows NT '+mm[1]):'未知系统';
    var wv=ua.match(/Edg\\/([\\d.]+)/);
    if(wv)os+=' · WebView2 '+wv[1];
    var nav=document.querySelector('.nav.active');
    var pane=nav?String(nav.textContent||'').replace(/^[0-9]+/, '').trim():'—';
    // 启动页没有高亮导航，按当前显示的 pane 反查名字，别写成「—」
    var paneNames={review:'样章音效检查',welcome:'启动页',files:'项目文件',tone:'风格基调',
      cast:'角色确认',castline:'样章对白检查',manual:'使用手册'};
    var actEl=document.querySelector('.pane.active');
    if(actEl){
      var pid=String(actEl.id||'').replace('pane-','');
      if(paneNames[pid])pane=paneNames[pid];
    }
    var vel=document.getElementById('aboutVersion');
    var ver=vel&&vel.textContent?vel.textContent.trim():'—';
    var bel=document.getElementById('buildtag');
    var build=bel&&bel.textContent?bel.textContent.trim():'—';
    var theme=document.documentElement.getAttribute('data-theme')==='dark'?'深色':'浅色';
    var zoom=Math.round((typeof zoomLevel==='number'?zoomLevel:1)*100);
    var proj='未打开';
    if(typeof PROJ!=='undefined'&&PROJ){
      var n=(PROJ.sources&&PROJ.sources.length)||0;
      proj='已打开（id '+String(PROJ.id||'').slice(0,8)+'，'+n+' 份原稿）';
    }
    return [
      ['应用','米稿 '+ver],
      ['页面版本',build],
      ['系统',os],
      ['界面',theme+' · 缩放 '+zoom+'% · 当前面板：'+pane],
      ['项目',proj],
      ['时间',new Date().toLocaleString('zh-CN',{hour12:false})]
    ];
  }

  function diagText(withLog){
    var L=[];
    L.push('## 当时在做什么');
    L.push('（在这里补一句：点了什么、看到什么，比如「点确认修改完毕之后白屏」）');
    L.push('');
    L.push('## 出错信息');
    if(!ERRLOG.length){
      L.push('（没有捕获到异常。如果是「点了没反应」这类现象，请在上面写清楚）');
    }else{
      ERRLOG.slice(-6).forEach(function(e){
        L.push('- ['+fmtTime(e.t)+'] '+(e.prev?'上次运行 · ':'')+e.kind+'：'+e.msg);
        if(e.stack)L.push('```'+'\\n'+e.stack+'\\n'+'```');
      });
    }
    L.push('');
    L.push('## 运行环境');
    envPairs().forEach(function(kv){L.push('- '+kv[0]+'：'+kv[1]);});
    if(withLog&&ACTLOG.length){
      L.push('');
      L.push('## 最近操作');
      ACTLOG.slice(-10).forEach(function(a){L.push('- '+fmtTime(a.t)+' '+a.what);});
    }
    return L.join('\\n');
  }

  function fbTitle(){
    var last=ERRLOG[ERRLOG.length-1];
    return ('[错误反馈] '+(last?('['+last.kind+'] '+last.msg):'手动反馈')).slice(0,90);
  }
  function issueUrl(){
    var title=fbTitle(),body=diagText(true);
    var u=FB_ISSUE+'?title='+encodeURIComponent(title)+'&body='+encodeURIComponent(body);
    // GitHub 的 query 约 8KB 上限；中文编码后一字约 9 字节，超了先丢操作日志，再截正文
    if(u.length>FB_MAXURL)u=FB_ISSUE+'?title='+encodeURIComponent(title)+'&body='+encodeURIComponent(diagText(false));
    var guard=0;
    while(u.length>FB_MAXURL&&guard<12){
      body=body.slice(0,Math.floor(body.length*0.75))+'\\n\\n（内容过长已截断，完整版请点「复制」）';
      u=FB_ISSUE+'?title='+encodeURIComponent(title)+'&body='+encodeURIComponent(body);
      guard++;
    }
    return u;
  }
  function mailUrl(){
    var body=diagText(true);
    if(body.length>900)body=body.slice(0,900)+'\\n\\n（已截断，完整版可在弹窗里点「复制」）';
    return FB_MAIL+'?subject='+encodeURIComponent(fbTitle())+'&body='+encodeURIComponent(body);
  }
  // 走壳自己的桥命令（Windows 上直接 ShellExecuteW），**不用** native-sdk.os.openUrl：
  // 那条路要过 security.navigation.external_links 的编译期策略，连白名单里的 GitHub 地址
  // 都会被判「URL is not allowed by navigation policy」，用户得改注册表或组策略才能发出去。
  // 这里也刻意不用 native()：发反馈本身失败不该再往错误记录里塞一条，免得越攒越乱。
  function openUrl(u){
    if(!NATIVE){try{window.open(u,'_blank');}catch(e){}return Promise.resolve({ok:true});}
    return window.zero.invoke('migao.feedback.open',{url:u});
  }
  function fbHint(t,c){
    var el=document.getElementById('fbHint');
    if(el){el.textContent=t||'';el.style.color=c||'var(--ink-50)';}
  }
  function fbValue(){
    var ta=document.getElementById('fbText');
    return (ta&&ta.value)||diagText(true);
  }

  function openFeedback(){
    var m=document.getElementById('fbModal');
    if(!m)return;
    var env=document.getElementById('fbEnv');
    if(env){
      env.innerHTML=envPairs().map(function(kv){
        return '<div><span class="fb-k">'+esc(kv[0])+'</span>'+esc(kv[1])+'</div>';
      }).join('');
    }
    // 把「这次到底带上了什么」摆到最上面：以前错误只躺在下面的文本框里，
    // 用户看不到，就以为没带上（引擎失败的错还根本进不来，见 failJob）。
    var box=document.getElementById('fbErr');
    var list=document.getElementById('fbErrB');
    var num=document.getElementById('fbErrN');
    if(box&&list&&num){
      if(ERRLOG.length){
        box.hidden=false;
        num.textContent=ERRLOG.length;
        list.innerHTML=ERRLOG.slice(-3).map(function(e){
          var when=fmtTime(e.t)+(e.prev?'（上次运行）':'');
          return '<span class="fb-e">['+esc(when)+'] '+esc(e.kind)+'：'+esc(e.msg)+'</span>';
        }).join('');
      }else{
        box.hidden=true;
        num.textContent='0';
        list.innerHTML='';
      }
    }
    var ta=document.getElementById('fbText');
    if(ta)ta.value=diagText(true);
    fbHint(ERRLOG.length?('已带上 '+ERRLOG.length+' 条错误记录，确认无误就选一种方式发出去。')
                        :'暂时没有捕获到异常，可以把现象写在最上面。');
    m.hidden=false;
    if(ta){ta.focus();ta.setSelectionRange(0,0);ta.scrollTop=0;}
  }

  // 桥命令失败时给的是英文错误码，直接甩给用户没意义，翻成人话。
  function humanOpenErr(err){
    var m=String((err&&err.message)||err||'');
    if(/OpenFailed|open-failed/i.test(m))return '系统里没有能打开它的程序';
    if(/InvalidUrl/i.test(m))return '地址没通过校验';
    if(/Unsupported/i.test(m))return '这个平台暂不支持';
    if(/not allowed by navigation/i.test(m))return '被系统的外链策略拦住了';
    return m||'未知原因';
  }
  function fbIssue(){
    var u=issueUrl();
    fbHint('正在打开浏览器…');
    openUrl(u).then(function(r){
      if(r&&r.ok===false)throw new Error('open-failed');
      fbHint('已在浏览器里打开预填好的反馈页，点「Submit new issue」就发出去了。','var(--ok)');
    }).catch(function(err){
      fbHint('没能打开浏览器（'+humanOpenErr(err)+'）。改用「用邮件发送」，或者点「复制」把内容直接发给我。','var(--warn)');
    });
  }
  function fbMail(){
    var u=mailUrl();
    if(!NATIVE){
      try{window.open(u,'_blank');}catch(e){}
      fbHint('已尝试打开邮件程序。','var(--ok)');
      return;
    }
    fbHint('正在打开邮件程序…');
    native('migao.feedback.mail',{url:u}).then(function(){
      fbHint('已交给系统邮件程序，确认收件人后点发送就好。','var(--ok)');
    }).catch(function(err){
      fbHint('没有可用的邮件程序（'+humanOpenErr(err)+'）。可以用「用 GitHub 提交」或「复制」。','var(--warn)');
    });
  }
  function fbCopy(){
    copyText(fbValue());
    fbHint('已复制到剪贴板。','var(--ok)');
  }
  function fbSave(){
    var text=fbValue();
    if(!NATIVE){fbHint('浏览器模式不能写本地文件，用「复制」吧。','var(--warn)');return;}
    native('migao.fs.appData',{}).then(function(r){
      var base=(r&&r.appdata)||'';
      if(!base)throw new Error('取不到用户目录');
      var dir=pjoin(pjoin(pjoin(base,'米糕声音坊'),'文稿工作台'),'反馈');
      return native('migao.fs.ensureDir',{path:dir}).then(function(){
        var f=pjoin(dir,'反馈_'+stampName()+'.txt');
        return native('migao.fs.writeText',{path:f,text:text}).then(function(){
          fbHint('已存成文件：'+f,'var(--ok)');
          reveal(dir);
        });
      });
    }).catch(function(err){
      fbHint('保存失败：'+((err&&err.message)||err)+'。可以用「复制」。','var(--warn)');
    });
  }

  (function bindFeedback(){
    var m=document.getElementById('fbModal');if(!m)return;
    var q=function(id){return document.getElementById(id);};
    if(q('fbIssue'))q('fbIssue').onclick=fbIssue;
    if(q('fbMail'))q('fbMail').onclick=fbMail;
    if(q('fbCopy'))q('fbCopy').onclick=fbCopy;
    if(q('fbSave'))q('fbSave').onclick=fbSave;
    if(q('fbClose'))q('fbClose').onclick=function(){m.hidden=true;};
    m.addEventListener('click',function(e){if(e.target===m)m.hidden=true;});
  })();
  window.__openFeedback=openFeedback;
  window.__migaoDiag=function(){return diagText(true);};

  // ===== 设置：模型 / 云端接口 / API Key =====
  // 设置属于「这台机器」，放 %APPDATA%\米糕声音坊\文稿工作台\设置.json，不随项目走。
  // 密钥绝不从页面直接落盘：页面把明文写进 设置_待保存.json，再让引擎那一步过 DPAPI
  // 加密、合并进正式设置、删掉暂存——磁盘上只留密文（keyvault.py）。
  var SETDIR = '', SETCACHE = null, SETCLEAR = false, SETCLEAR_CARD = false;
  function setId(id){return document.getElementById(id);}
  function setStat(msg,color){var el=setId('stStat');if(el){el.textContent=msg||'';el.style.color=color||'var(--ink-60)';}}
  // 失败反馈：红条写明错在哪；红点按错误文字落到对应字段，认不出＝标「分析引擎」。
  var SETERR_FIELDS=[
    {lb:'lbKey',inp:'stKey',re:/key|密钥|api/i},
    {lb:'lbTimeout',inp:'stTimeout',re:/超时|timeout|等太久|没收到结果/i},
    {lb:'lbModel',inp:'stModel',re:/本地模型|gguf|runtime|qwen/i},
    {lb:'lbEndpoint',inp:'stEndpoint',re:/地址|endpoint|接口/i},
    {lb:'lbRModel',inp:'stRModel',re:/模型名/i},
    {lb:'lbMode',inp:'stMode',re:/./}                 // 兜底
  ];
  function clearSetErr(){
    SETERR_FIELDS.forEach(function(f){
      var el=setId(f.lb);if(el){var d=el.querySelector('.err-dot');if(d)d.remove();}
      var ip=setId(f.inp);if(ip)ip.classList.remove('field-err');
    });
    var bar=setId('stErrBar');if(bar)bar.hidden=true;
  }
  function showSetErr(msg){
    clearSetErr();
    var m=String(msg||''),bar=setId('stErrBar'),txt=setId('stErrMsg');
    if(bar)bar.hidden=false;
    if(txt)txt.textContent=m;
    setStat('');                                   // 错误只留在红条，别两处重复
    var vis=function(f){var el=setId(f.lb);return !!(el&&el.getClientRects&&el.getClientRects().length);};
    var cands=SETERR_FIELDS.filter(function(f){return f.re.test(m);});
    var hit=cands.filter(vis)[0]||SETERR_FIELDS[SETERR_FIELDS.length-1]; // 命中项不可见则回退「分析引擎」
    if(hit){
      var lb=setId(hit.lb),ip=setId(hit.inp);
      if(lb){var d=document.createElement('span');d.className='err-dot';lb.appendChild(d);}
      if(ip)ip.classList.add('field-err');
    }
  }
  function setDir(){
    if(SETDIR)return Promise.resolve(SETDIR);
    return native('migao.fs.appData',{}).then(function(r){
      var base=(r&&r.appdata)||'';
      if(!base)throw new Error('取不到用户目录');
      SETDIR=pjoin(pjoin(base,'米糕声音坊'),'文稿工作台');
      return SETDIR;
    });
  }
  // 云端模型预设：国产在前、国外在后。地址随选择自动填，用户不用碰。
  // 2026-11 核对：deepseek-chat 已弃用，改用 deepseek-flash。
  // Key 按服务商分开存（设置.json 的 llm.remote.keys），换一家不覆盖上一家。
  function epNorm(ep){
    ep=String(ep||'').trim().replace(/\/$/,'');
    if(!ep)return '';
    if(/\/chat\/completions$/.test(ep))ep=ep.replace(/\/chat\/completions$/,'');
    if(!/\/v\d+[a-z0-9]*$/.test(ep))ep+='/v1';
    return ep;
  }
  // 这家存过 Key 没有：看 keys 表（磁盘原文）或 keys_saved（引擎 public 回传），
  // 老设置没有这两项时回落到 key_enc——它只代表「当前这家」。
  function epHasKey(rm,ep){
    rm=rm||{};var k=epNorm(ep||rm.endpoint);
    if(!k)return false;
    var ks=rm.keys||{}, saved=rm.keys_saved||{};
    if(ks[k]||saved[k])return true;
    return !!rm.key_enc && epNorm(rm.endpoint)===k;
  }
  var PROVIDERS=[
    {id:'migao',name:'米稿专用（推荐）',ep:'https://tokenhub.tencentmaas.com/v1',
     model:'hy4-flash',
     tip:'内置 Key；请在下方填写你的米稿卡密（用于区分用户与额度）',
     key:''},
    {id:'deepseek',name:'DeepSeek（国产）',ep:'https://api.deepseek.com/v1',model:'deepseek-flash',
     tip:'注册后到左侧「API Keys」创建并复制',key:'https://platform.deepseek.com/api_keys'},
    {id:'hy4flash',name:'腾讯混元 Hy4-flash（国产）',ep:'https://tokenhub.tencentmaas.com/v1',
     model:'hy4-flash',
     tip:'到腾讯云 TokenHub 控制台创建 API Key（不是 CAM 的 SecretId/SecretKey）',
     key:'https://console.cloud.tencent.com/tokenhub'},
    {id:'qwen',name:'通义千问 Qwen（国产）',ep:'https://dashscope.aliyuncs.com/compatible-mode/v1',model:'qwen-plus',
     tip:'到阿里云百炼控制台 → 「API-Key 管理」创建并复制',key:'https://dashscope.console.aliyun.com/apiKey'},
    {id:'glm',name:'智谱 GLM（国产）',ep:'https://open.bigmodel.cn/api/paas/v4',model:'glm-4-flash',
     tip:'注册后到「API Key」页创建并复制',key:'https://open.bigmodel.cn/usercenter/apikeys'},
    {id:'kimi',name:'Kimi / Moonshot（国产）',ep:'https://api.moonshot.cn/v1',model:'moonshot-v1-8k',
     tip:'注册后到「API Key 管理」创建并复制',key:'https://platform.moonshot.cn/console/api-keys'},
    {id:'gpt',name:'OpenAI GPT（国外）',ep:'https://api.openai.com/v1',model:'gpt-4o-mini',
     tip:'注册后到「API keys」→ Create new secret key',key:'https://platform.openai.com/api-keys'},
    {id:'custom',name:'自定义（自己填地址和模型名）',ep:'',model:'',
     tip:'填服务商给的 OpenAI 兼容地址与模型 id。',key:''}
  ];
  function providerOf(ep){
    for(var i=0;i<PROVIDERS.length-1;i++){
      var p=PROVIDERS[i];
      // 米稿专用与混元共用同一个地址，老设置没有 provider 字段时按普通混元认，
      // 不能把所有旧用户都显示成「米稿专用」。
      if(p.id==='migao')continue;
      if(ep&&p.ep.toLowerCase()===String(ep).toLowerCase().replace(/\/$/,''))return p;
    }
    return PROVIDERS[PROVIDERS.length-1];
  }
  function providerById(id){
    for(var i=0;i<PROVIDERS.length;i++)if(PROVIDERS[i].id===id)return PROVIDERS[i];
    return null;
  }
  function syncProvider(){
    var sel=setId('stProvider');if(!sel)return;
    if(!sel.options.length){
      sel.innerHTML=PROVIDERS.map(function(p){
        return '<option value="'+p.id+'">'+escCast(p.name)+'</option>';}).join('');
    }
    var p=PROVIDERS.filter(function(x){return x.id===sel.value;})[0]||PROVIDERS[PROVIDERS.length-1];
    if(setId('stEndpoint'))setId('stEndpoint').value=p.ep||'';
    if(setId('stRModel'))setId('stRModel').value=p.model||'';
    var box=setId('stCustomBox');if(box)box.hidden=(p.id!=='custom');
    var isMigao=(p.id==='migao');
    if(setId('migaoCardBox'))setId('migaoCardBox').hidden=!isMigao;
    if(setId('lbKey'))setId('lbKey').hidden=isMigao;
    if(setId('stKey'))setId('stKey').hidden=isMigao;
    if(setId('stClearKey'))setId('stClearKey').hidden=isMigao;
    var g=setId('stKeyGuide');
    if(g){
      g.innerHTML='<b>怎么拿 Key：</b>'+escCast(p.tip)+
        (p.key?' <button class="lnk" id="stKeyLink" type="button">去申请 ↗</button>':'');
      var l=setId('stKeyLink');
      if(l)l.onclick=function(){openUrl(p.key).catch(function(){try{window.open(p.key,'_blank');}catch(e){}});};
    }
    // 切换服务商时，Key 输入框的提示跟着换：这家存过就写「已保存」，
    // 没存过写「不设置」——Key 现在是按服务商分开存的，不能拿上一家的状态糊弄。
    if(setId('stKey')){
      var rm=(SETCACHE&&SETCACHE.llm&&SETCACHE.llm.remote)||{};
      setId('stKey').value='';SETCLEAR=false;
      setId('stKey').placeholder=epHasKey(rm,p.ep)?'已保存（本机加密）；留空＝不改':'留空＝不设置';
    }
    if(setId('stCard')){
      var rc=(SETCACHE&&SETCACHE.llm&&SETCACHE.llm.remote)||{};
      var cardSaved=!!(rc.card_saved||rc.card_enc);
      setId('stCard').value='';SETCLEAR_CARD=false;
      setId('stCard').placeholder=cardSaved
        ?'已保存（本机加密）；留空＝不改'
        :'必须填写；例如 MG-HY12-9K2Q';
    }
  }
  function syncMode(){
    var m=setId('stMode');if(!m)return;
    var cb=setId('cloudBox');if(cb)cb.hidden=(m.value==='local');
    var lb=setId('localBox');if(lb)lb.hidden=(m.value!=='local');
  }
  function setDefaults(){return {llm:{mode:'ask',local:{},remote:{},narrow:true}};}
  function fillSettings(cfg){
    var llm=(cfg&&cfg.llm)||{}, l=llm.local||{}, r=llm.remote||{};
    if(setId('stMode'))setId('stMode').value=(llm.mode&&llm.mode!=='auto')?llm.mode:'ask';
    if(setId('stModel'))setId('stModel').value=l.model||'';
    if(setId('stEndpoint'))setId('stEndpoint').value=r.endpoint||'';
    if(setId('stRModel'))setId('stRModel').value=r.model||'';
    if(setId('stProvider')){
      var pv=providerById(r.provider);
      setId('stProvider').value=(pv||providerOf(r.endpoint)).id;
    }
    syncMode();syncProvider();
    if(setId('stTimeout')){
      var to=parseInt(r.timeout,10)||60, sel=setId('stTimeout');
      // 老设置里可能是手填的任意秒数：下拉没有该选项时归到最接近的一档。
      if(!sel.querySelector('option[value="'+to+'"]')){
        var opts=[30,60,120,300], best=opts[0];
        for(var oi=0;oi<opts.length;oi++)if(Math.abs(opts[oi]-to)<Math.abs(best-to))best=opts[oi];
        to=best;
      }
      sel.value=String(to);
    }
    if(setId('stNarrow'))setId('stNarrow').value=(llm.narrow===false)?'0':'1';
    if(setId('stKey')){
      setId('stKey').value='';SETCLEAR=false;               // 明文不回传，只改不读
      setId('stKey').placeholder=r.key_saved?'已保存（本机加密）；留空＝不改':'留空＝不设置';
    }
    if(setId('stCard')){
      setId('stCard').value='';SETCLEAR_CARD=false;
      setId('stCard').placeholder=r.card_saved?'已保存（本机加密）；留空＝不改':'必须填写；例如 MG-HY12-9K2Q';
    }
  }
  function openSettings(){
    var m=setId('setModal');if(!m)return;
    m.hidden=false;
    clearSetErr();
    setStat('正在读取设置…');
    setDir().then(function(dir){
      if(setId('stPath'))setId('stPath').textContent=pjoin(dir,'设置.json');
      return native('migao.fs.readText',{path:pjoin(dir,'设置.json')}).then(function(r){
        if(r&&r.ok===true&&r.text){
          try{SETCACHE=JSON.parse(r.text);}catch(e){SETCACHE=null;}
        }
      }).catch(function(){});                                // 没存过设置很正常
    }).then(function(){
      var cfg=SETCACHE||setDefaults();
      if(cfg.llm&&cfg.llm.remote)cfg.llm.remote.key_saved=!!cfg.llm.remote.key_enc;
      if(cfg.llm&&cfg.llm.remote)cfg.llm.remote.card_saved=!!cfg.llm.remote.card_enc;
      fillSettings(cfg);
      setStat('改完点「保存」即生效并关闭；不填也能出稿','var(--ink-60)');
      refreshMdlStatus();
    }).catch(function(e){
      fillSettings(setDefaults());
      setStat('读不到设置（'+((e&&e.message)||e)+'），可以先按默认填','var(--warn)');
      refreshMdlStatus();
    });
  }
  function settingsDelta(){
    var d={llm:{
      mode:setId('stMode')?setId('stMode').value:'ask',
      local:{runtime:((((SETCACHE||{}).llm||{}).local||{}).runtime)||'',
             model:(setId('stModel').value||'').trim()},
      remote:{endpoint:(setId('stEndpoint').value||'').trim(),
              model:(setId('stRModel').value||'').trim(),
              provider:(setId('stProvider').value||''),
              timeout:parseInt(setId('stTimeout').value,10)||60},
      narrow:setId('stNarrow').value!=='0'
    }};
    var k=(setId('stKey').value||'').trim();
    if(k)d.llm.remote.key=k;
    if(SETCLEAR)d.llm.remote.clear_key=true;
    var c=(setId('stCard').value||'').trim();
    if(c)d.llm.remote.card=c;
    if(SETCLEAR_CARD)d.llm.remote.clear_card=true;
    return d;
  }
  // 调引擎的 settings 步骤：顺手把待保存的改动加密合并，然后回报「找到哪些模型」
  function runSettingsStep(dir){
    var token='set-'+Date.now()+'-'+Math.random().toString(36).slice(2,7);
    var status=pjoin(dir,'_运行状态_settings.json');
    return native('migao.engine.run',{step:'settings',project:dir,token:token}).then(function(r){
      if(!r||r.ok!==true)throw new Error('引擎没有启动起来');
      return new Promise(function(res,rej){
        var n=0;
        var tm=setInterval(function(){
          n++;
          native('migao.fs.readText',{path:status}).then(function(x){
            if(!x||x.ok!==true||!x.text)return;
            var s;try{s=JSON.parse(x.text);}catch(e){return;}
            if(String(s.token||'')!==token)return;
            if(s.state==='done'){clearInterval(tm);res(s);}
            else if(s.state==='error'){clearInterval(tm);rej(new Error(s.error||'引擎报错'));}
          }).catch(function(){});
          if(n>80){clearInterval(tm);rej(new Error('等太久了，没收到结果'));}
        },250);
      });
    }).then(function(s){
      var res=s.result||{}, cfg=res.cfg||setDefaults();
      if(cfg.llm&&cfg.llm.remote)cfg.llm.remote.key_saved=!!cfg.llm.remote.key_saved;
      SETCACHE=cfg;fillSettings(cfg);
      var bits=[];
      if(res.note)bits.push(res.note);
      bits.push(res.model?('本地模型：'+res.model):'没找到本地模型（点「浏览」指定 .gguf，或改用云端）');
      var sm=setId('stMode');
      if(sm&&sm.value==='local')bits.push('你选了本地 4B：准确率会下降，判断不了的可以改设置用云端');
      else if(sm&&sm.value==='ask')bits.push('用户选择：读入书稿时再问你用哪个模型');
      setStat(bits.join('；'),'var(--ok)');
      return s;
    }).catch(function(e){showSetErr('没存上：'+((e&&e.message)||e));});
  }
  function saveSettings(){
    if(!NATIVE){showSetErr('浏览器模式不能保存设置，请在桌面应用里用');return;}
    var card=(setId('stCard')?setId('stCard').value:'').trim()
      .replace(/\s+/g,'').toUpperCase();
    if(card&&setId('stCard'))setId('stCard').value=card;
    if(card&&!/^MG-[A-Za-z]{2}[0-9]{2}-[A-Za-z0-9]{4}$/.test(card)){
      showSetErr('卡密格式不对：应为 MG-XX00-XXXX（示例 MG-HY12-9K2Q）');
      return;
    }
    setStat('正在保存…');
    var delta=settingsDelta();
    setDir().then(function(dir){
      return native('migao.fs.ensureDir',{path:dir}).then(function(){
        return native('migao.fs.writeText',{path:pjoin(dir,'设置_待保存.json'),
                                           text:JSON.stringify(delta)});
      }).then(function(){return runSettingsStep(dir);});
    }).then(function(s){
      if(!s)return;                                  // runSettingsStep 内部已报错提示，留页面让用户改
      clearSetErr();
      var m=setId('setModal');if(m)m.hidden=true;    // 保存即关闭，符合桌面软件习惯
      stat('设置已保存','var(--ok)');                // 全局状态栏提示，别让用户以为没生效
      refreshQuotaStatus();
    }).catch(function(e){showSetErr('保存失败：'+((e&&e.message)||e));});
  }
  // ===== 本地模型下载（设置页卡片）=====
  // 不改桌面壳的步骤白名单：页面只写「下载模型_请求.json」{source}，
  // 地址/校验全在引擎里从随包 assets.json 读，页面碰不到 URL，防注入。
  function mdlStatus(msg,ready){
    var el=setId('mdlStatus');if(!el)return;
    el.textContent=msg;el.className='mdl-status'+(ready?' ready':'');
  }
  function mdlBase(p){  // 取路径末段（反斜杠/正斜杠都当分隔符，避开正则里的转义）
    p=String(p||'');var i=Math.max(p.lastIndexOf(String.fromCharCode(92)),p.lastIndexOf('/'));
    return i<0?p:p.slice(i+1);
  }
  function refreshMdlStatus(){
    mdlStatus('正在检测是否已安装…',false);
    setDir().then(function(dir){
      var token='dl-'+Date.now()+'-'+Math.random().toString(36).slice(2,7);
      var status=pjoin(dir,'_运行状态_settings.json');
      return native('migao.engine.run',{step:'settings',project:dir,token:token}).then(function(r){
        if(!r||r.ok!==true)throw new Error('引擎没启动');
        return new Promise(function(res,rej){
          var n=0;
          var tm=setInterval(function(){
            n++;
            native('migao.fs.readText',{path:status}).then(function(x){
              if(!x||x.ok!==true||!x.text)return;
              var s;try{s=JSON.parse(x.text);}catch(e){return;}
              if(String(s.token||'')!==token)return;
              if(s.state==='done'){clearInterval(tm);res(s);}
              else if(s.state==='error'){clearInterval(tm);rej(new Error(s.error||'引擎报错'));}
            }).catch(function(){});
            if(n>48){clearInterval(tm);rej(new Error('检测超时'));}
          },250);
        });
      });
    }).then(function(s){
      var m=(s.result||{}).model||'';
      if(m)mdlStatus('已安装：'+mdlBase(m)+'（判断层可用）',true);
      else mdlStatus('未安装本地模型：现在点「下载并安装」即可（约 2.7 GB）。不装也能用，按规则出稿、质量粗一些。',false);
    }).catch(function(e){mdlStatus('检测失败：'+((e&&e.message)||e),false);});
  }
  function downloadModel(){
    if(!NATIVE){setStat('下载模型需要桌面应用','var(--warn)');return;}
    var btn=setId('mdlDownload');
    var radio=document.querySelector('input[name="mdlSrc"]:checked');
    var source=radio?radio.value:'mirror';
    var label=source==='official'?'官方源':'国内代理';
    if(btn)btn.disabled=true;
    var barWrap=setId('mdlBarWrap'),barFill=setId('mdlBarFill'),logEl=setId('mdlLog');
    if(barWrap)barWrap.hidden=false;if(logEl){logEl.hidden=false;logEl.textContent='';}
    if(barFill)barFill.style.width='0%';
    mdlStatus('准备从'+label+'下载（约 2.7 GB，请保持联网）…',false);
    setDir().then(function(dir){
      return native('migao.fs.ensureDir',{path:dir}).then(function(){
        return native('migao.fs.writeText',{path:pjoin(dir,'下载模型_请求.json'),
          text:JSON.stringify({source:source})});
      }).then(function(){
        var token='dl-'+Date.now()+'-'+Math.random().toString(36).slice(2,7);
        var status=pjoin(dir,'_运行状态_settings.json');
        return native('migao.engine.run',{step:'settings',project:dir,token:token}).then(function(r){
          if(!r||r.ok!==true)throw new Error('引擎没启动');
          return new Promise(function(res,rej){
            var n=0;
            var tm=setInterval(function(){
              n++;
              native('migao.fs.readText',{path:status}).then(function(x){
                if(!x||x.ok!==true||!x.text)return;
                var s;try{s=JSON.parse(x.text);}catch(e){return;}
                if(String(s.token||'')!==token)return;
                if(Number(s.pct)>=0&&barFill)barFill.style.width=(Math.min(100,s.pct|0))+'%';
                if(logEl)logEl.textContent=(s.log||s.detail||'');
                mdlStatus((s.detail||s.stage||'正在下载…')+'  '+(s.pct|0)+'%',false);
                if(s.state==='done'){clearInterval(tm);res(s);}
                else if(s.state==='error'){clearInterval(tm);rej(new Error(s.error||'下载出错'));}
              }).catch(function(){});
              // 约 2.7GB，慢网可能十几分钟：700ms × 1400 ≈ 16 分钟
              if(n>1400){clearInterval(tm);rej(new Error('下载超时，可再点一次继续（已下的文件会校验跳过）'));}
            },700);
          });
        });
      });
    }).then(function(s){
      var m=(s.result||{}).model||'';
      if(m){mdlStatus('安装完成：'+mdlBase(m)+'（判断层可用）',true);
            if(barFill)barFill.style.width='100%';
            setStat('本地模型已就绪','var(--ok)');}
      else {mdlStatus('下载结束但没找到模型，请看下方日志或换个源重试。',false);}
      if(btn)btn.disabled=false;
    }).catch(function(e){
      mdlStatus('下载失败：'+((e&&e.message)||e),false);
      if(btn)btn.disabled=false;
    });
  }
  (function bindSettings(){
    var m=setId('setModal');
    if(setId('tbGear'))setId('tbGear').onclick=openSettings;
    if(!m)return;
    if(setId('stSave'))setId('stSave').onclick=saveSettings;
    if(setId('stProvider'))setId('stProvider').onchange=syncProvider;
    if(setId('stMode'))setId('stMode').onchange=syncMode;
    if(setId('stModelPick'))setId('stModelPick').onclick=function(){
      native('native-sdk.dialog.openFile',{title:'选本地模型（.gguf）',allowMultiple:false}).then(function(files){
        var p=files&&files[0];if(!p)return;
        if(setId('stModel'))setId('stModel').value=p;
        setStat('已选：'+p,'var(--ok)');
      }).catch(function(e){setStat('没打开选择器：'+((e&&e.message)||e),'var(--warn)');});
    };
    if(setId('mdlDownload'))setId('mdlDownload').onclick=downloadModel;
    if(setId('stClearKey'))setId('stClearKey').onclick=function(){
      SETCLEAR=true;setId('stKey').value='';
      setId('stKey').placeholder='保存后删除已存的 Key';
      setStat('点「保存」后才会真正删除','var(--warn)');
    };
    if(setId('stClearCard'))setId('stClearCard').onclick=function(){
      SETCLEAR_CARD=true;setId('stCard').value='';
      setId('stCard').placeholder='保存后删除已存的卡密';
      setStat('点「保存」后才会真正删除卡密','var(--warn)');
    };
    if(setId('stClose'))setId('stClose').onclick=function(){m.hidden=true;};
    if(setId('stErrOk'))setId('stErrOk').onclick=clearSetErr;
    m.addEventListener('click',function(e){if(e.target===m)m.hidden=true;});
    document.addEventListener('keydown',function(e){
      if((e.ctrlKey||e.metaKey)&&(e.key===','||e.key==='，')){
        e.preventDefault();
        if(!m.hidden)m.hidden=true;else openSettings();
      }
    },true);
  })();

  boot();
})();
"""

# 0.5) 侧栏标记：原图 640×589 下半是字标，缩到 27px 不可辨；
#      只取上方均衡器图形，裁净透明边后压成方形，内联成 data URI。
def _mark_uri(path, px=112):
    try:
        from PIL import Image
        im = Image.open(path).convert("RGBA")
        w, h = im.size
        a = im.split()[3]
        # 从上往下找出第一段连续「有像素」的行：那就是均衡器图形；
        # 再往下是字标，被一整段空行隔开（固定比例裁会切掉柱脚，所以按 alpha 扫）。
        row_ink = [a.crop((0, y, w, y + 1)).getbbox() is not None for y in range(h)]
        top = next(i for i, v in enumerate(row_ink) if v)
        bot = top
        while bot < h and row_ink[bot]:
            bot += 1
        bars = im.crop((0, top, w, bot))
        bb = bars.getbbox()
        if not bb:
            raise ValueError("empty alpha")
        bars = bars.crop(bb)
        scale = px / float(bars.size[1])                     # 按高度缩放，保持原始长宽比
        bars = bars.resize((max(1, int(round(bars.size[0] * scale))), px), Image.LANCZOS)
        buf = io.BytesIO()
        bars.save(buf, "PNG", optimize=True)
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as e:                                    # 装不上 Pillow 就退回原文件引用
        print("  ! 侧栏标记未能内联（%s），改用原文件" % e)
        return "branding/" + os.path.basename(path)


def _png_uri(path, px):
    """整张图标等比缩到 px 后内联：界面里当应用标识用，不裁切。"""
    try:
        from PIL import Image
        im = Image.open(path).convert("RGB")
        w, h = im.size
        s = px / float(max(w, h))
        im = im.resize((max(1, int(round(w * s))), max(1, int(round(h * s)))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as e:
        print("  ! 图标未能内联（%s），改用原文件" % e)
        return "branding/" + os.path.basename(path)

SHELL = SHELL.replace("__MARK_DARK__", _mark_uri(os.path.join(BRANDING, "mark-dark.png")))
SHELL = SHELL.replace("__MARK_LIGHT__", _mark_uri(os.path.join(BRANDING, "mark-light.png")))
# 启动屏标识：浅色主题显示 dark 版图形、深色主题显示 light 版（复用 .lg-l/.lg-d 规则）
SHELL = SHELL.replace("__SPLASH_MARK_L__", _mark_uri(os.path.join(BRANDING, "mark-dark.png")))
SHELL = SHELL.replace("__SPLASH_MARK_D__", _mark_uri(os.path.join(BRANDING, "mark-light.png")))
# 应用图标：顶栏用透明底图形标记（深色栏上只剩文稿与箭头，和标题栏图标同源），
# 关于页用淡色底（浅色卡片上是一块淡米色圆角底板）。
# 关于弹窗在 FOOTER 里、顶栏在 SHELL 里，两处都要填。
_FILLS = [("__BRAND_ICON__", _png_uri(os.path.join(BRANDING, "app-mark.png"), 128)),
          ("__ABOUT_ICON__", _png_uri(os.path.join(BRANDING, "app-icon-light.png"), 312)),
          ("__STUDIO_MARK_DARK__", _mark_uri(os.path.join(BRANDING, "mark-dark.png"), 72)),
          ("__STUDIO_MARK_LIGHT__", _mark_uri(os.path.join(BRANDING, "mark-light.png"), 72)),
          ("__APP_VERSION__", APP_VERSION)]
for _k, _v in _FILLS:
    SHELL = SHELL.replace(_k, _v)
    FOOTER = FOOTER.replace(_k, _v)

# 1) 覆盖 CSS 插到 </style> 前
i = html.index("</style>")
html = html[:i] + CSS + html[i:]

# 1.5) 主题预置脚本紧跟在 </style> 之后：首帧就按上次的选择上色，不闪白
THEME_BOOT = ('<script>try{if(localStorage.getItem("migao.theme")==="dark")'
              'document.documentElement.setAttribute("data-theme","dark");}catch(e){}</script>')
_j = html.index("</style>") + len("</style>")
html = html[: _j] + THEME_BOOT + html[_j:]

# 2) body 开头到 <div id="index"> 换成新壳
start = html.index("</head><body>") + len("</head><body>")
end = html.index('<div id="index">')
html = html[:start] + SHELL + html[end:]

# 3) 评审卡片之后（<div class="bar"> 之前）补上其余四个 pane，并闭合 main/appbody/app；
#    再把 .bar..<script> 换成弹窗。
#    【状态栏归位】MIDPANES 末尾依次闭合 </main> / appbody / app；FOOTER 必须插在
#    app 闭合（最后一个 </div>）之前，否则它落在 .app 外面，而 .app 是 100vh、
#    body overflow:hidden —— 状态栏被挤出视口，永远看不见（2026-11-16 实测）。
b0 = html.index('<div class="bar">')
b1 = html.index("<script>", b0)
_mid = MIDPANES
_close = _mid.rfind("</div>")            # app 的闭合 div
assert _close > _mid.rfind("</main>"), "MIDPANES 结构变了：找不到 app 闭合 div"
_mid = _mid[:_close] + FOOTER + "\n" + _mid[_close:]
html = html[:b0] + _mid + html[b1:]

# 4) JS 追加到最后一个 </script> 前（基调选项在生成时注入，永远跟 tone_layer 同步）
j = html.rindex("</script>")
html = html[:j] + JS.replace("__TONE_OPTS__", TONE_OPTS_JSON).replace(
    "__ENGINE_STEPS__", ENGINE_STEPS_JSON).replace(
    "__TEXT_RULE__", TEXT_RULE_JSON).replace(
    "__QUOTA_PUBLIC__", QUOTA_PUBLIC_JSON) + html[j:]

# 4.4) 产物不带任何一本书的数据：评审内容由桌面壳按项目读取 项目目录/评审/评审数据.json。
#      源页自己仍保留内联数据（它作为单页评审工具单独打开时要用），但不能进桌面包——
#      否则换一本书的用户会看到上一本的稿子（用户 2026-11-13 实测指出）。
_before = len(html)
html = re.sub(r"(?m)^var SEED=[^\n]*$", "var SEED=[];", html, count=1)
html = re.sub(r"(?m)^var META=[^\n]*$", "var META={};", html, count=1)
html = re.sub(r"(?m)^var SAMPLE=[^\n]*$", "var SAMPLE=null; window.__SAMPLE__=null;", html, count=1)
html = html.replace("window.__loadReview({recs:SEED,meta:META,sample:SAMPLE});",
                    "window.__loadReview({recs:[],meta:{},sample:null});")


def _blank_review_payload(h):
    """把内联注入的评审数据换成空对象，保留调用（页面逻辑不变）。

    源页现在把数据以字面量形式塞进 `window.__loadReview({recs:[...],meta:{...},sample:{...}})`，
    只清 `var SEED/META/SAMPLE` 是不够的——正文和 recs 全在那段字面量里，
    会被原样带进桌面包（别的用户打开就看见这本书的稿子）。这里按括号配平整段替换。
    """
    key = "window.__loadReview({"
    i = h.find(key)
    if i < 0:
        return h
    start = i + len(key) - 1          # 指向 '{'
    depth, j, in_str, esc = 0, start, False, False
    while j < len(h):
        c = h[j]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                break
        j += 1
    return h[:start] + "{recs:[],meta:{},sample:null}" + h[j + 1:]


html = _blank_review_payload(html)
assert "var SEED=[];" in html and "var SAMPLE=null;" in html, "内联评审数据未清空"
assert "__loadReview({recs:[],meta:{},sample:null})" in html, "注入的评审数据未清空"
assert '"uid":' not in html, "产物里还残留评审条目（会把这本书的稿子发给别的用户）"
print("  内联评审数据已清空：%d → %d 字节" % (_before, len(html)))

# 4.5) 标题：不再沿用评审页的「样章评审 · 文件名.docx · 章节」
html = re.sub(r"<title>[\s\S]*?</title>",
              "<title>米稿</title>", html, count=1)

# 4.6) 已删除：桌面壳判定脚本（2026-11-12）。页面里不再有自绘菜单，
#      无需区分桌面壳 / 浏览器，也就不必在 <head> 注入判定脚本。

# 5) 版本指纹：先算出正文哈希，再把指纹写进 <head>
_body_sha = hashlib.sha256(html.encode("utf-8")).hexdigest()[:12]
_stamp = '%s · %s' % (_body_sha, time.strftime("%Y-%m-%d %H:%M"))
# 内容没变就沿用原指纹（含原时间），避免每次重生成都产生无意义的 diff
if os.path.exists(DST):
    _old = _STAMP_RE.search(io.open(DST, encoding="utf-8").read())
    if _old and _old.group(1).split(" · ")[0] == _body_sha:
        _stamp = _old.group(1)
_full = _STAMP_RE.sub("", html)
_h = _full.index("</head>")
html = _full[:_h] + '<meta name="app-build" content="%s">\n' % _stamp + _full[_h:]

assert hashlib.sha256(_STAMP_RE.sub("", html).encode("utf-8")).hexdigest()[:12] == _body_sha, \
    "指纹自校验失败：注入改变了正文哈希"

io.open(DST, "w", encoding="utf-8", newline="\n").write(html)
print("written %s  %d bytes  build=%s" % (DST, os.path.getsize(DST), _stamp))
