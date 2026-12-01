# -*- coding: utf-8 -*-
"""评审 + 反馈收集器（原型）：把一章样章生成可在浏览器里逐条处置的评审页。

设计目标（见《穿插稿规格_v2.md》第 16 节）：
  1. 不让用户滚 256 章 —— 只列出「有建议的行」+ 原文并排，点一下跳过去；
  2. 每条建议带来源/置信标签，人优先看低置信与占位；
  3. 系统按启发式预填「可疑桶」，人可改；
  4. 每条四选一处置：保留 / 修改（改位置 或 改描述）/ 新增其他类型 / 删除；
     「新增其他类型」限定与条目类型不同（同类只改描述，避免重复新增）；
     全书级删除不走开关，改由备注写「全文都不需要脚步声」按词精确传播；
  5. 点底部「确认修改完毕」即算提交（页面自己把处置交回工具，用户不必管文件），
     再由 apply_feedback.py 转成规则/基调/排除三张补丁。

纯标准库；依赖 render_docx / precision / tone_layer / sfx_events / parse_script_docx。
"""
import argparse
import hashlib
import html
import json
import os
import datafiles
import re
import sys
import time

import precision
import render_docx
import sfx_events
import tone_layer
from parse_script_docx import load_script

PROV_CLASS = {
    "模型判断": "prov-model",
    "规则层配乐（占位）": "prov-rule-music",
    "规则层（确定性）": "prov-rule",
    "基调层/规则层": "prov-tone",
    "未知": "prov-unknown",
}
# 给普通人看的来源说明（导出数据仍保留内部名，便于下游处理）。
# 只用中性的「怎么来的」，不用「系统暂定 / 本书风格」这类自述：
# 风格是用户自己选的，每条都强调一遍多余；建议本来就能改，标「暂定」也没意义。
PROV_DISPLAY = {
    "模型判断": "AI 生成（较可信）",
    "规则层配乐（占位）": "规则补位",
    "规则层（确定性）": "系统规则生成",
    "基调层/规则层": "场景匹配",
    "未知": "未知",
}
# 问题类型：面向后期人员，不用“桶”等开发术语
BUCKETS = ["音乐待你确认", "音乐", "音乐止", "场景氛围搭建", "音效组合", "单独音效", "转场",
           "演员台词被误当音效", "名词被误判发声", "风格不对", "可能漏了音效", "其他"]


def classify(kind, text):
    """从 (kind, text) 反推来源、可疑桶、同类触发词。"""
    if kind == "music" and "（音乐止）" in text:
        # 音乐止是规则按配乐段尾算出来的（render_docx 里 music_end），不是模型写的。
        # 过去落在「音乐」桶、trigger 还是空串：用户删它时没法做同类传播，
        # 来源还被标成「模型判断」。单独成类，用户才能自己拿主意
        # （音乐在哪里收，比模型推荐更该由人定）。
        return "系统规则生成", "音乐止", "（音乐止）"
    if kind == "music":
        placeholder = "〔规则层配乐〕" in text
        # 不写具体模型档位：产品只用 4B，页面再写「0.6B」会让用户以为跑错了模型。
        prov = "规则层配乐（占位）" if placeholder else "模型判断"
        bucket = "音乐待你确认" if placeholder else "音乐"
        m = re.search(r"（音乐起）：(.*?)(?:（|〔)", text)
        trigger = m.group(1).strip() if m else ""
        return prov, bucket, trigger
    if kind == "sfx_scene":
        prov = "基调层/规则层"
        bucket = "场景氛围搭建"
        m = re.search(r"）（([^），]+)，", text) or re.search(r"（([^），]+)，", text)
        trigger = m.group(1).strip() if m else ""
        return prov, bucket, trigger
    if kind == "sfx_combo":
        prov = "规则层（确定性）"
        bucket = "音效组合"
        m = re.search(r"）：(.*?)（", text, re.S)
        trigger = m.group(1).strip() if m else ""
        return prov, bucket, trigger
    if kind == "sfx" and text.startswith(("（情绪长音效）", "（全静默）")):
        # 情绪长音效（持续铺）与全静默（停止动作）属场景长音效体系，
        # 不是点状单点音效：归「场景氛围搭建」，trigger 取整句，别按逗号截半截。
        m = re.search(r"）：(.*?)。", text, re.S)
        return "基调层/规则层", "场景氛围搭建", (m.group(1).strip() if m else "")
    if kind == "sfx":
        prov = "规则层（确定性）"
        bucket = "单独音效"
        m = re.search(r"）：(.*?)。", text, re.S)
        trigger = m.group(1).strip() if m else ""
        trigger = trigger.split("，")[0].strip()  # 取首个发声词作传播键
        return prov, bucket, trigger
    if kind == "transition":
        return "规则层（确定性）", "转场", "transition"
    return "未知", "其他", ""


def collect_chapter_suggestions(chapter, bgms, cfg, grade, tone, sfx_profile=None,
                                fam_seen=None, mood_note="", mood_feel=""):
    """跑一遍管线，返回该章所有建议点的结构化记录（供评审与反馈两用）。

    sfx_profile 必须与出稿时一致（同一个 --sfx），否则评审页看到的音效条数
    与真正交付的稿子对不上——评审就成了看另一本书。
    音效只走规则（与成品同一条路径）：建议文档的音效表不进评审、也不进成品。
    """
    music_meta = {}
    before, after, counts = precision.build_graded_plan(
        chapter, bgms, cfg, grade, tone=tone, sfx_profile=sfx_profile,
        fam_seen=fam_seen, mood_note=mood_note, mood_feel=mood_feel,
        music_meta=music_meta)
    recs = []
    uid = 0
    para_by_line = {p["line"]: p for p in chapter["paragraphs"]}
    for ln in sorted(set(before) | set(after)):
        _mm = music_meta.get(ln) or {}
        for kind, text in before.get(ln, []):
            prov, bucket, trigger = classify(kind, text)
            recs.append({
                "uid": uid, "line": ln, "after": False, "kind": kind,
                "text": text, "provenance": prov, "bucket": bucket,
                "trigger": trigger,
                "para": para_by_line.get(ln, {}).get("text", ""),
                "role": _mm.get("role", ""),
                "role_word": _mm.get("role_word", ""),
            })
            uid += 1
        for kind, text in after.get(ln, []):  # 音乐止
            prov, bucket, trigger = classify(kind, text)
            recs.append({
                "uid": uid, "line": ln, "after": True, "kind": kind,
                "text": text, "provenance": prov, "bucket": bucket,
                "trigger": trigger,
                "para": para_by_line.get(ln, {}).get("text", ""),
                "role": _mm.get("role", ""),
                "role_word": _mm.get("role_word", ""),
            })
            uid += 1
    return recs, counts


def build_html(meta, recs, style_page="", sample=None):
    seed = json.dumps(recs, ensure_ascii=False)
    style_link = ('<a class="sec" href="%s" target="_blank" '
                  'title="改类型 / 基调 / 音乐风格，改完回来重新出样章">'
                  '改这本书的音乐风格</a>' % html.escape(style_page)) if style_page else ""
    meta_json = json.dumps(meta, ensure_ascii=False)
    sample_json = json.dumps(sample, ensure_ascii=False) if sample else "null"
    prov_disp = json.dumps(PROV_DISPLAY, ensure_ascii=False)
    buckets = json.dumps(BUCKETS, ensure_ascii=False)
    # 两个素材搜索地址的标签/模板 + 尾注剥离正则由 render_docx 注入：
    # 评审框、样章彩色块、成品 Word 三处共用同一份定义，不会各写一套。
    mat_spec = json.dumps(dict(render_docx.MATERIAL_LINK_SPEC,
                               tail_note_re=render_docx.TAIL_NOTE_PATTERN),
                          ensure_ascii=False)
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>样章评审 · {html.escape(meta['book'])} · {html.escape(meta['chapter'])}</title>
<style>
 body{{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;margin:0;
   background:#eef1f5;color:#1a1a1a;font-size:14px}}
 header{{position:sticky;top:0;background:#1f2a37;color:#fff;padding:10px 16px;
   z-index:10;box-shadow:0 2px 6px rgba(0,0,0,.2)}}
 header h1{{font-size:16px;margin:0 0 4px}}
 .summary{{font-size:12px;opacity:.9}}
 .legend{{font-size:12px;margin-top:6px;line-height:1.8}}
 .legend b{{font-weight:600}}
 .lg{{display:inline-block;margin-right:10px;padding:2px 8px;border-radius:3px;
   font-size:11px;color:#fff}}
 .prov-model{{background:#1F4E79;color:#fff}}
 .prov-rule-music{{background:#C0392B;color:#fff}}
 .prov-rule{{background:#2E7D32;color:#fff}}
 .prov-tone{{background:#7030A0;color:#fff}}
 .prov-unknown{{background:#777;color:#fff}}
 .help{{background:#33425a;color:#e8edf3;font-size:12px;padding:8px 16px;line-height:1.7}}
 .help summary{{cursor:pointer;font-weight:600;color:#fff;font-size:13px}}
 .help b{{color:#ffd479}}
 #index{{background:#fff;border-bottom:1px solid #ddd;padding:8px 16px;font-size:12px;
   display:flex;flex-wrap:wrap;gap:6px;align-items:center}}
 #index a{{color:#1F4E79;text-decoration:none;padding:2px 6px;border:1px solid #cdd;
   border-radius:3px}}
 #index a:hover{{background:#eef}}
 .para{{background:#fff;margin:10px 16px;padding:10px 12px;border-radius:6px;
   border-left:4px solid #9aa5b1;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
 .lineno{{font-weight:700;color:#1F4E79;margin-bottom:4px;font-size:13px}}
 .ptext{{white-space:pre-wrap;line-height:1.55;margin-bottom:8px;color:#333}}
 .card{{border:1px solid #d0d5dd;border-left:5px solid #2E7D32;border-radius:5px;
   padding:8px 10px;margin:6px 0;background:#fff}}
 .card.prov-rule-music{{border-left-color:#C0392B}}
 .card.prov-model{{border-left-color:#1F4E79}}
 .card.prov-tone{{border-left-color:#7030A0}}
 .card.prov-rule{{border-left-color:#2E7D32}}
 .card.prov-unknown{{border-left-color:#777}}
 .card-head{{display:flex;gap:8px;align-items:center;font-size:12px;margin-bottom:6px;
   flex-wrap:wrap}}
 .card-head .k{{font-weight:700;color:#1a1a1a}}
 .card-head .p{{padding:1px 8px;border-radius:3px;font-size:11px;color:#fff}}
 .card-head .b{{background:#fff;border:1px solid #b9c2cf;padding:1px 8px;border-radius:3px;
   font-size:11px;color:#1a1a1a}}
 .ctext{{font-size:14px;font-weight:600;margin:2px 0 8px;white-space:pre-wrap;
   color:#111;background:#eef3fb;padding:6px 8px;border-radius:4px}}
 .acts{{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center;font-size:14px;margin-bottom:8px}}
 .acts-label{{font-weight:700;color:#1a1a1a;margin-right:2px}}
 .acts label{{color:#1a1a1a;font-weight:600;cursor:pointer}}
 .acts input[type=radio]{{accent-color:#2E7D32;width:17px;height:17px;vertical-align:-3px;margin:0 3px 0 0}}
 .acts select{{font-size:13px;padding:3px 6px;color:#1a1a1a}}
 .prop{{display:inline-flex;gap:5px;align-items:center;background:#fff4e5;padding:4px 10px;
   border-radius:4px;border:1px solid #f0c36d;color:#6b4e00;font-weight:600;cursor:pointer}}
 .matlink{{color:#1F4E79;font-weight:700;text-decoration:underline;cursor:pointer}}
 .matlink2{{color:#1F4E79;text-decoration:underline;cursor:pointer;font-size:13px}}
 .addbtn{{background:#1F4E79;color:#fff;border:0;padding:5px 12px;border-radius:4px;
   cursor:pointer;font-size:13px;margin:4px 0}}
 .addform{{margin:6px 0;padding:6px 8px;background:#f5f7fa;border:1px dashed #b9c2cf;
   border-radius:4px;display:flex;flex-wrap:wrap;gap:8px;align-items:center}}
 .addform select{{font-size:13px;padding:3px 6px;color:#1a1a1a}}
 .addinput{{font-size:13px;padding:3px 6px;border:1px solid #cdd;border-radius:4px;min-width:200px}}
 .addcard{{border-left-color:#1F4E79;border-left-style:dashed}}
 .addcard .k{{color:#1F4E79}}
 .subpanel{{margin:4px 0 8px;padding:8px 10px;background:#f5f7fa;border:1px dashed #b9c2cf;
   border-radius:4px;font-size:13px;line-height:1.9}}
 .subpanel label{{color:#1a1a1a;font-weight:600;cursor:pointer;margin-right:12px}}
 .subpanel select{{font-size:13px;padding:3px 6px;color:#1a1a1a}}
 .hint-inline{{display:block;color:#5b6470;font-size:12px;margin-top:5px;line-height:1.6}}
 .delhint{{color:#7a4b00;background:#fff4e5;border:1px solid #f0c36d;padding:7px 9px;
   border-radius:4px;line-height:1.7}}
 .delhint b{{color:#5a3600}}
 .note-block{{margin-top:4px}}
 .note-label{{font-size:12px;color:#555;margin-bottom:3px}}
 .note-block textarea{{width:100%;min-height:50px;box-sizing:border-box;font-size:13px;
   padding:6px 8px;border:1px solid #cdd;border-radius:4px;resize:vertical;
   font-family:inherit}}
 .bar{{position:sticky;bottom:0;background:#1f2a37;color:#fff;padding:8px 16px;
   display:flex;gap:12px;align-items:center;flex-wrap:wrap}}
 .bar .hint{{font-size:12px;opacity:.85}}
 button{{background:#2E7D32;color:#fff;border:0;padding:6px 14px;border-radius:4px;
   cursor:pointer;font-size:13px}}
 button.sec{{background:#555}}
</style></head><body>
<header><h1>样章评审 · {html.escape(meta['book'])}</h1>
<div class="summary">{html.escape(meta['chapter'])} ｜ 档位 {html.escape(meta['grade'])} ｜
基调 {html.escape(meta['tone'])} ｜ 建议点 {meta['count']} 条</div>
<div class="summary" style="margin-top:5px;color:#ffd479">提示：这是<b>辅助参考</b>，不是必须照做的清单——多数建议可直接跳过，只改你觉得不对的即可。</div>
<div class="legend">
 <b>来源颜色：</b>
 <span class="lg prov-model">AI 生成（较可信）</span>
 <span class="lg prov-rule-music">规则补位</span>
 <span class="lg prov-rule">系统规则生成</span>
 <span class="lg prov-tone">场景匹配</span>
 <span style="color:#cbd5e1">（每种颜色只表示「这条建议是怎么来的」，不是好坏）</span>
</div></header>
<details class="help">
 <summary>使用说明（点开看）</summary>
 <div>
   1. 这份评审页是<b>辅助参考</b>，不是必须完成的作业：系统标了它觉得「这里可能需要音效或音乐」的地方，你看一眼即可，不必全改。<br>
   2. 每条建议默认「保留」。觉得不对时，<b>处置</b>从四种里选一个：<br>
   &nbsp;&nbsp;· <b>修改</b>——位置或描述不对；再选「改位置 / 改描述」，并在备注写清要改成什么样。<br>
   &nbsp;&nbsp;· <b>新增其他类型</b>——这一行还缺别的音效/音乐（类型必须和本条不同）。<b>同一类型请用「修改」</b>，别在这里重复新增，否则反而多干活。<br>
   &nbsp;&nbsp;· <b>删除</b>——这条完全不该有。<br>
   3. 想<b>整本都不要</b>某种声音？不用一条条点，直接在备注里写「<b>全文都不需要脚步声</b>」这种话——系统只去掉这一种声音，同一行里并列的木门开合、门轴吱呀不会跟着被删。<br>
   4. 拿不准的先留着，把「问题类型」改成你觉得可能的那类，留给后面再判断，<b>不必现在决定</b>。<br>
   5. 处理完想改的之后，点底部绿色按钮<b>确认</b>即可——工具会按你的处置更新全书，没动过的保持原样。<br>
   <b>备注</b>写你自己的判断（为什么删、希望改成什么样），可留空。
 </div>
</details>
<div id="index"><b>跳到建议行：</b></div>
<div id="review"></div>
<div class="bar">
 <button id="okbtn" onclick="submitFeedback()">确认修改完毕</button>
 <button class="sec" onclick="markAllKeep()">全部保留（没改的都留着）</button>
 {style_link}
 <span class="hint">想改的都改完了，点绿色按钮确认就行；没动过的默认保留。</span>
 <span id="stat"></span>
</div>
<script>
// 评审数据由外部注入：桌面壳打开项目时把该项目的评审数据传进来。
// 页面自身不带任何一本书的内容（否则换一本书会看到上一本的稿子）。
const MATSPEC={mat_spec};
var SEED=[];
var META={{}};
var SAMPLE=null; window.__SAMPLE__=null;
const BUCKETS={buckets};
const PROVD={prov_disp};
// 音乐结束这类信息用户不敏感，不列入评审（只展示音乐开始 / 音效 / 转场等用户更关心的）
var VIEW=[], byLine={{}};
// 用户在某行“新增”的建议（评审页原生能力，不在 SEED 内）
const ADDS=[];
// 「音乐」必须能手工新增：用户要在没有建议的行（例第 37 行）插一段配乐。
// 前缀与管线里 music 行的写法一致（tone_layer.music_line 用「（音乐起）：」）。
const KINDMAP={{'单独音效':'sfx','音效组合':'sfx_combo','场景氛围搭建':'sfx_scene',
  '转场':'transition','音乐':'music','音乐止':'music'}};
const PREFIX={{'单独音效':'（音效）：','音效组合':'（音效·组合）：',
  '场景氛围搭建':'（场景）：','转场':'（转场）：','音乐':'（音乐起）：',
  '音乐止':'（音乐止）'}};
// 「音乐止」与「音乐」同 kind（都是 music 行），但是另一种建议：
// 一段配乐该在哪里收，用户比模型更有数。
const ADDABLE=['单独音效','音效组合','场景氛围搭建','转场','音乐','音乐止'];
var CARDINFO={{}};   // uid → {{line,kind}}，供“新增其他类型”确定行号/排除同类
let ADDUID=0;
// 只有拿到本项目的数据才会构建两列；没有数据时保持空壳
function buildReviewDOM(){{
VIEW = SEED.slice();
// 音乐止不再滤掉（过去是 SEED.filter 排除 kind==='music' && after）。
// 音乐在哪里收，比模型推荐更该由人定：评审页要能看到每一处音乐止，
// 能改位置、能删、也能在别处手动加一条。
byLine={{}};
VIEW.forEach(function(r){{byLine[r.line]=byLine[r.line]||[];byLine[r.line].push(r);}});
// 索引
const idx=document.getElementById('index');
Object.keys(byLine).map(Number).sort((a,b)=>a-b).forEach(ln=>{{
  const a=document.createElement('a');a.href='#L'+ln;a.textContent='第'+ln+'行';idx.appendChild(a);
}});
// 评审块
const rev=document.getElementById('review');
idx.innerHTML='';
rev.innerHTML='';
Object.keys(byLine).map(Number).sort((a,b)=>a-b).forEach(ln=>{{
  const wrap=document.createElement('div');wrap.className='para';wrap.id='L'+ln;
  const head=document.createElement('div');head.className='lineno';head.textContent='第'+ln+'行';
  wrap.appendChild(head);
  const pt=document.createElement('div');pt.className='ptext';
  pt.textContent=(byLine[ln][0].para||'（无正文，建议行）');wrap.appendChild(pt);
  byLine[ln].forEach(r=>{{
    const pcls=r.provenance==='模型判断'?'prov-model':
      r.provenance==='规则层配乐（占位）'?'prov-rule-music':
      r.provenance==='基调层/规则层'?'prov-tone':'prov-rule';
    const kindlabel={{transition:'转场',sfx_scene:'场景氛围搭建',sfx_combo:'音效组合',
      sfx:'单独音效',music:(r.after?'音乐结束':'音乐开始')}}[r.kind]||r.kind;
    const pdisp=PROVD[r.provenance]||r.provenance;
    const c=document.createElement('div');c.className='card '+pcls;c.setAttribute('data-uid',r.uid);
    CARDINFO[r.uid]={{line:r.line,kind:r.kind,text:r.text}};
    c.innerHTML='<div class="card-head"><span class="k">'+kindlabel+'</span>'+
      '<span class="p '+pcls+'">'+pdisp+'</span>'+
      '<span class="b">问题类型：'+r.bucket+'</span></div>'+
      '<div class="ctext">'+displayText(r.text)+'</div>'+
      '<div class="acts"><span class="acts-label">你的处置：</span>'+
      '<label><input type="radio" name="d'+r.uid+'" value="keep" checked onchange="onDisp('+r.uid+')">保留</label>'+
      '<label><input type="radio" name="d'+r.uid+'" value="modify" onchange="onDisp('+r.uid+')">修改</label>'+
      '<label><input type="radio" name="d'+r.uid+'" value="add" onchange="onDisp('+r.uid+')">新增其他类型</label>'+
      '<label><input type="radio" name="d'+r.uid+'" value="delete" onchange="onDisp('+r.uid+')">删除</label></div>'+
      '<div class="subpanel" id="sub'+r.uid+'" style="display:none"></div>'+
      '<div class="acts" style="margin:0"><span class="acts-label">问题类型：</span>'+
      '<select data-uid="'+r.uid+'" title="你觉得这条最可能是什么问题；选不准就保持默认">'+BUCKETS.map(b=>
        '<option'+(b===r.bucket?' selected':'')+'>'+b+'</option>').join('')+'</select>'+
      '<span class="hint-inline" style="display:inline;margin-left:8px">只是帮你归类，选它不会因此改全书</span></div>'+
      '<div class="note-block"><div class="note-label">你的备注（可留空）：'+
      (r.kind==='music' ? '<span class="hint-inline" style="display:block;margin-top:3px;padding:4px 6px;background:#fdf7ee;border-left:2px solid #ff5600;color:#6b4a12">音乐条写<b>具体的词</b>：比「开心」更进一步＝「兴奋」，别写「多一点开心／再开心一点」；要混合就写「主要是开心，略带忧郁」。程度词（再…一点、多了、不够）说明还没想清，系统只能猜。</span>' : '')+
      '选了「改位置」就写挪几行（如「提前2行」）；选了「改描述」，<b>原描述会自动填好</b>，'+
      '在上面改一处或往后加一项就行，不用整句重打；'+
      '选了「删除」又想整本去掉某种声音，写「全文都不需要脚步声」</div>'+
      '<textarea data-note="'+r.uid+'" placeholder="例如：音乐类型不对 / 音效位置应提前两行 / 全文都不需要脚步声"></textarea></div>';
    wrap.appendChild(c);
  }});
  rev.appendChild(wrap);
}});
return VIEW.length;
}}
// 桌面壳打开项目后调用：装入该项目的评审数据并重绘两列
window.__loadReview=function(data){{
  SEED=(data&&data.recs)||[];
  // uid 必须全表唯一且是非负整数：它是卡片 id / 单选组名 / 备注框索引的唯一键，
  // 也是内联 onDisp(uid) 的数字实参。早期「头三章合并」的数据每章都从 0 重新
  // 编号，重名会让处置面板改到隐藏容器里另一张卡片上。只在有问题时重编，
  // 本来合法的数据原样保留。
  (function(){{
    var seen={{}},bad=false;
    SEED.forEach(function(r){{
      var u=r.uid,k=String(u);
      if(typeof u!=='number'||!isFinite(u)||u<0||u!==Math.floor(u)||seen[k])bad=true;
      seen[k]=1;
    }});
    if(bad)SEED.forEach(function(r,i){{r.uid=i;}});
  }})();
  META=(data&&data.meta)||{{}};
  SAMPLE=(data&&data.sample)||null;
  window.__SAMPLE__=SAMPLE;
  ADDS.length=0;CARDINFO={{}};ADDUID=0;
  return buildReviewDOM();
}};
window.__reviewCount=function(){{return VIEW.length;}};
window.__reviewRecs=function(){{return VIEW;}};   // 桌面壳排彩色块用：同一份过滤后的清单
window.__reviewMeta=function(){{return META;}};
window.__reviewSample=function(){{return SAMPLE;}};
window.__loadReview({{recs:{seed},meta:{meta_json},sample:{sample_json}}});
function escapeHtml(s){{return (s||'').replace(/[&<>]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;'}}[c]));}}
function escAttr(s){{return escapeHtml(s).replace(/"/g,'&quot;').replace(/'/g,'&#39;');}}
// 两个搜索地址：标签与模板都来自 Python 侧 render_docx.MATERIAL_LINK_SPEC。
// 关键词精简为最具体的 1-2 个词，避免一堆形容词搜不到；检索词只取到第一个
// 括号/方括号为止，别把任何说明文字塞进 URL（旧版这里会污染检索词）。
window.__matLinksHTML=function(terms){{
  var first=terms.split('/')[0].trim();
  var ws=first.split(' ').filter(function(x){{return x;}});
  var core=ws.slice(-2).join(' ')||first;
  var fsUrl=MATSPEC.freesound.replace('{{q}}',encodeURIComponent(core));
  var agUrl=MATSPEC.aigei.replace('{{q}}',encodeURIComponent(core).replace(/%20/g,'+'));
  return '｜<a class="matlink" href="'+escAttr(fsUrl)+'" target="_blank" rel="noopener" '+
    'title="已为你精简为可搜关键词：'+escAttr(core)+'（Freesound 已限定 Creative Commons 0 / CC0，免费可商用）">'+escAttr(MATSPEC.labels[0])+'</a>'+
    ' <a class="matlink2" href="'+escAttr(agUrl)+'" target="_blank" rel="noopener" '+
    'title="爱给网 CC协议配乐库，已限定「可商用(含CC0/公共版权)」">'+escAttr(MATSPEC.labels[1])+'</a>';
}};
// 一条建议文本 → 评审框 / 样章彩色块 / 成品 Word 三处同口径的展示内容。
// 尾部的书级基调说明、系统来源自述按 MATSPEC.tail_note_re 剥掉：风格是用户自己选的，
// 再强调一遍多余；建议本来就能改，标「系统暂定 / 系统兜底」也没意义。
// 只剥显示层，原始评审数据不动——classify() 还靠〔规则层配乐〕判来源与分类。
// 纯文本逐段转义，只有两个搜索地址是生成的 <a>。
window.__stripTailNotes=function(s){{
  return s.replace(new RegExp(MATSPEC.tail_note_re,'g'),'');
}};
window.__materialHTML=function(raw){{
  var s=window.__stripTailNotes(String(raw||''))
   .replace(/｜找素材：/g,'｜推荐素材：')
   .replace(/全书基调：/g,'本书整体风格：').replace(/全书禁用：/g,'本书避用：')
   .replace(/（参考：[^）]*）/g,'');  // 参考曲是你自己定的成品曲，不是搜索来的
  var re=/｜(?:找素材|推荐素材)：([^（〔]+)/g,out='',last=0,m;
  while((m=re.exec(s))){{
    out+=escapeHtml(s.slice(last,m.index))+window.__matLinksHTML(m[1]);
    last=re.lastIndex;
  }}
  return out+escapeHtml(s.slice(last));
}};
function displayText(s){{return window.__materialHTML(s);}}
// 用户新增音乐：从自由描述里抽关键词，补上和评审框一致的两条搜索链接，
// 这样手动加的音乐在评审卡 / 样章 / 成品 Word 三处格式都一致（都有两个可点地址）。
var MUSIC_KW_MAP={{'古典':'classical','交响':'orchestral','交响乐':'orchestral','电子':'electronic',
  '钢琴':'piano','弦乐':'strings','合唱':'choir','管风琴':'organ','民谣':'folk guitar',
  '吉他':'guitar','爵士':'jazz','摇滚':'rock','流行':'pop','世界':'world music','打击乐':'percussion',
  '环境音景':'ambient','氛围':'ambient','史诗':'epic','黑暗':'dark','诡谲':'eerie','悲壮':'tragic',
  '伤感':'sad','悲伤':'sad','欢快':'upbeat','欢乐':'upbeat','紧张':'tense','空灵':'ethereal',
  '工业':'industrial','民俗':'folk','神圣':'sacred','压抑':'oppressive','庄严':'solemn','庄重':'solemn',
  '宁静':'calm','平静':'calm','空旷':'spacious','荒凉':'desolate','温馨':'warm','温暖':'warm',
  '冷冽':'cold','寒冷':'cold','战斗':'battle','战争':'war','恐怖':'horror','神秘':'mysterious',
  '浪漫':'romantic','激昂':'uplifting','柔和':'soft','轻柔':'soft','强烈':'intense','复古':'retro',
  '现代':'modern','古风':'ancient','中国风':'chinese','东方':'eastern','沉重':'heavy','轻快':'light',
  '忧郁':'melancholy','希望':'hopeful','宏大':'grand','科技':'sci-fi','悬疑':'suspense'}};
var MUSIC_FILLER=/[的略有些很比较一点意味感觉显得非常十分有点稍些之气感之着了]/g;
function musicSearchTerms(desc){{
  var s=String(desc||'').replace(/[，。、；：,.;:！!？?（）()【】\\[\\]""''《》<>~～\\/\\-—_]/g,' ')
    .replace(MUSIC_FILLER,'').replace(/\\s+/g,' ').trim();
  var en=[],keys=Object.keys(MUSIC_KW_MAP).sort(function(a,b){{return b.length-a.length;}});
  keys.forEach(function(k){{ if(s.indexOf(k)>=0){{en.push(MUSIC_KW_MAP[k]);s=s.split(k).join(' ');}} }});
  en=en.filter(function(x,i){{return en.indexOf(x)===i;}}).slice(0,4);
  if(!en.length){{
    var ws=s.split(' ').filter(function(x){{return x.length>=2;}});
    en=ws.slice(0,3);
  }}
  return en.join(' ')||'background music';
}}
function enrichMusicDesc(desc){{
  desc=String(desc||'').trim();
  if(/｜(?:找素材|推荐素材)：/.test(desc))return desc;   // 用户已自带检索词
  var kw=musicSearchTerms(desc);
  return desc+'｜推荐素材：'+kw;
}}
function buildPayload(){{
  const out=[];
  VIEW.forEach(function(r){{
    const val=(document.querySelector('input[name=d'+r.uid+']:checked')||{{}}).value||'keep';
    if(val==='add')return;   // “新增其他类型”在 ADDS 里单独输出；本条原样保留
    let disp=val;
    if(val==='modify'){{
      const sub=(document.querySelector('input[name=m'+r.uid+']:checked')||{{}}).value||'rewrite';
      disp=sub;   // move / rewrite
    }}
    const bucket=document.querySelector('select[data-uid="'+r.uid+'"]').value;
    const note=document.querySelector('textarea[data-note="'+r.uid+'"]').value;
    out.push({{line:r.line,after:r.after,kind:r.kind,text:r.text,provenance:r.provenance,
      trigger:r.trigger,bucket:bucket,disposition:disp,propagate:false,note:note,
      role:r.role||'',role_word:r.role_word||''}});
  }});
  const kept=out.filter(x=>x.disposition!=='keep'||x.note.trim());
  const adds=ADDS.map(function(e){{
    return {{line:e.line,after:false,kind:e.kind,text:e.text,provenance:'用户新增',
      trigger:'',bucket:e.bucket,disposition:'add',propagate:false,note:e.note}};
  }});
  return {{meta:META,entries:kept.concat(adds)}};
}}
// 点一下就算确认：直接交给工具，用户不需要知道存成什么、存在哪
function submitFeedback(){{
  const payload=buildPayload();
  const body=JSON.stringify(payload,null,2);
  const n=payload.entries.length;
  const stat=document.getElementById('stat');
  stat.style.color='#cbd5e1';
  stat.textContent='正在确认…';
  function done(){{
    stat.style.color='#7ee08a';
    stat.textContent='已确认 ✓ 收到 '+n+' 条处置（没动过的按保留算），可以继续推进';
  }}
  function fallback(){{
    try{{
      const blob=new Blob([body],{{type:'application/json'}});
      const a=document.createElement('a');a.href=URL.createObjectURL(blob);
      a.download='我的处置.json';a.click();
    }}catch(e){{}}
    done();
  }}
  try{{
    fetch('submit',{{method:'POST',headers:{{'Content-Type':'text/plain;charset=UTF-8'}},body:body}})
      .then(function(r){{ if(!r.ok) throw new Error('bad'); return r.text(); }})
      .then(function(){{ done(); }})
      .catch(function(){{ fallback(); }});
  }}catch(e){{ fallback(); }}
}}
function markAllKeep(){{
  SEED.forEach(r=>{{const el=document.querySelector('input[name=d'+r.uid+'"][value=keep]');
    if(el)el.checked=true;}});
}}
// 「改描述」是整句替换，但用户往往只想改一处或加一项（例：只加「数据流的声音」）。
// 切到「改描述」时把这条的描述正文预填进备注，用户直接在上面补字即可，不用整句复制。
// 预填的是「描述正文」：去掉类型标签（（音效）：，成品会自动保留）、素材检索段与内部标注。
function noteBody(uid){{
  return ((CARDINFO[uid]||{{}}).text||'').trim()
    .replace(/^（[^）]{{1,8}}）：/,'')
    .split(/[｜|]/)[0]
    .replace(/〔[^〕]*〕/g,'')
    .trim();
}}
function fillAuto(uid){{
  const ta=document.querySelector('textarea[data-note="'+uid+'"]');
  if(!ta)return;
  const body=noteBody(uid);
  if(!body)return;
  // 用户自己写过、或已经改过预填内容，就绝不覆盖。
  const was=ta.getAttribute('data-auto')==='1';
  if(ta.value.trim() && (!was || ta.value!==ta.getAttribute('data-autoval')))return;
  ta.value=body;
  ta.setAttribute('data-auto','1');
  ta.setAttribute('data-autoval',body);
}}
function clearAuto(uid){{
  const ta=document.querySelector('textarea[data-note="'+uid+'"]');
  if(!ta)return;
  // 只清掉「原封不动的预填内容」；用户改过的留着，别把人家打的字弄丢。
  if(ta.getAttribute('data-auto')==='1' && ta.value===ta.getAttribute('data-autoval'))
    ta.value='';
  ta.removeAttribute('data-auto');ta.removeAttribute('data-autoval');
}}
function onMod(uid){{
  const h=document.getElementById('mhint'+uid);
  if(!h)return;
  const v=(document.querySelector('input[name=m'+uid+']:checked')||{{}}).value||'move';
  if(v==='rewrite'){{
    fillAuto(uid);
    h.innerHTML='改描述：已经把<b>这条的原描述填进备注</b>了——想加一项就直接在末尾接着写'+
      '（例：补一句「，数据流的声音」），想改其中一处就只改那几个字。'+
      '不用整句重打；类型标签（音效）：会自动保留。想全书同类一起改，在备注里带上「全书」。';
  }}else{{
    clearAuto(uid);
    h.innerHTML='改位置：在下方备注写<b>明确挪几行</b>，例如「提前2行」「移到第67行」。'+
      '写不清楚的只记录、不改稿。';
  }}
}}
function onDisp(uid){{
  clearAuto(uid);   // 离开「修改」时别把预填内容当成用户写的备注交上去
  const val=(document.querySelector('input[name=d'+uid+']:checked')||{{}}).value||'keep';
  // 选「保留」＝这一条不改，备注里还留着字会自相矛盾（用户 12-01 提的）。
  // 这时连预填内容一起清掉：保留状态下的备注不会被采用，留着只会让人以为改了。
  if(val==='keep'){{
    const ta0=document.querySelector('textarea[data-note="'+uid+'"]');
    if(ta0){{ta0.value='';ta0.removeAttribute('data-auto');ta0.removeAttribute('data-autoval');}}
  }}
  const sub=document.getElementById('sub'+uid);
  if(!sub)return;
  if(val==='modify'){{
    sub.style.display='block';
    sub.innerHTML='<span class="acts-label">改成：</span>'+
      '<label><input type="radio" name="m'+uid+'" value="move" checked onchange="onMod('+uid+')">改位置</label>'+
      '<label><input type="radio" name="m'+uid+'" value="rewrite" onchange="onMod('+uid+')">改描述</label>'+
      '<div class="hint-inline" id="mhint'+uid+'">改位置：在下方备注写<b>明确挪几行</b>，例如「提前2行」「移到第67行」。写不清楚的只记录、不改稿。</div>';
  }}else if(val==='add'){{
    sub.style.display='block';
    const info=CARDINFO[uid]||{{}};
    const opts=ADDABLE.filter(function(t){{return t==='音乐止'||KINDMAP[t]!==info.kind;}});
    sub.innerHTML='<span class="acts-label">在本行再加一条【不同类型】的建议（本条保留不动）：</span>'+
      '<select id="addkind'+uid+'">'+opts.map(function(t){{return '<option>'+t+'</option>';}}).join('')+'</select> '+
      '<input id="addtext'+uid+'" class="addinput" placeholder="描述，例如：传送门的嗡鸣声"> '+
      '<button onclick="confirmAddInline('+uid+')">添加这条新建议</button>'+
      '<div class="hint-inline">如果要改的是同一类型（本来就是音效、只想改描述），请选上面的「修改」，不要在这里重复新增。</div>';
  }}else if(val==='delete'){{
    sub.style.display='block';
    sub.innerHTML='<div class="delhint">想<b>整本都去掉</b>？不用一条条删，直接在下方<b>备注</b>里写清楚要去掉哪种声音，例如：<b>全文都不需要脚步声</b>。'+
      '系统只去掉这一种声音，同一行里并列的木门开合、门轴吱呀不会跟着被删。</div>';
  }}else{{
    sub.style.display='none';sub.innerHTML='';
  }}
}}
// 描述自己带了「（xx）：」前缀（例如写「（音乐止）」）就不再套一层，避免出现双前缀。
function addText(type,desc){{
  desc=String(desc||'').trim();
  if(type==='音乐止')return '（音乐止）';   // 音乐止只是一行标记，不带描述
  return /^（[^）]{{1,8}}）：/.test(desc)?desc:(PREFIX[type]||'（音效）：')+desc;
}}
// 新增条目的 uid 用 'a' 前缀：不能与 SEED 的数字 uid 撞车（评审页靠 uid 定位 DOM）。
function nextAddUid(){{return 'a'+(++ADDUID);}}
function confirmAddInline(uid){{
  const info=CARDINFO[uid]||{{}};
  const sel=document.getElementById('addkind'+uid), inp=document.getElementById('addtext'+uid);
  if(!sel||!inp)return;
  const type=sel.value, desc0=inp.value.trim();
  const isEnd=(type==='音乐止');
  if(!desc0 && !isEnd){{alert('请填写要新增的描述');return;}}
  if(!isEnd && KINDMAP[type]===info.kind){{alert('同一类型请用「修改」，不要重复新增');return;}}
  const desc=isEnd?'':((KINDMAP[type]==='music')?enrichMusicDesc(desc0):desc0);
  const entry={{line:info.line,type:type,kind:KINDMAP[type],text:addText(type,desc),
    note:'',bucket:type,disposition:'add',uid:nextAddUid(),after:false,provenance:'用户新增'}};
  ADDS.push(entry);
  renderAddCard(info.line,entry);
  inp.value='';
  if(window.__onAddChange)window.__onAddChange();
}}
function renderAddCard(ln,entry){{
  let wrap=document.getElementById('L'+ln);
  if(!wrap){{   // 该行原本没有任何建议卡：新建一个最小块
    wrap=document.createElement('div');wrap.className='para';wrap.id='L'+ln;
    const h=document.createElement('div');h.className='lineno';h.textContent='第'+ln+'行（新增）';
    wrap.appendChild(h);document.getElementById('review').appendChild(wrap);
    const a=document.createElement('a');a.href='#L'+ln;a.textContent='第'+ln+'行';
    document.getElementById('index').appendChild(a);
  }}
  const c=document.createElement('div');c.className='card addcard';c.id='addcard'+entry.uid;
  c.setAttribute('data-uid',entry.uid);
  c.innerHTML='<div class="card-head"><span class="k">待新增</span>'+
    '<span class="b">'+escapeHtml(entry.type||'')+'</span></div>'+
    '<div class="ctext">'+displayText(entry.text)+'</div>'+
    '<div class="acts"><button onclick="removeAdd(&quot;'+entry.uid+'&quot;)">移除这条新增</button>'+
    '<span class="note-label">（确认后会写入交付稿，并随“重新生成”落地）</span></div>';
  wrap.appendChild(c);
}}
function removeAdd(uid){{
  const i=ADDS.findIndex(function(e){{return String(e.uid)===String(uid);}});
  if(i>=0)ADDS.splice(i,1);
  const c=document.getElementById('addcard'+uid);if(c)c.remove();
  if(window.__onAddChange)window.__onAddChange();
}}
// ===== 桌面壳「每行 + 手工新建」用的接口：任意行都能建，含没有建议的行 =====
window.__reviewAdds=function(){{return ADDS;}};
window.__addTypes=function(){{return ADDABLE.slice();}};
window.__addSuggestion=function(line,type,desc){{
  desc=String(desc||'').trim();
  if(!KINDMAP[type])return {{ok:false,msg:'请选择建议类型'}};
  const isEnd=(type==='音乐止');            // 音乐止不需要描述，只要行号
  if(!desc && !isEnd)return {{ok:false,msg:'先写一句描述再添加'}};
  const ln=Number(line);
  if(!isFinite(ln)||ln<1)return {{ok:false,msg:'行号不对'}};
  if(!isEnd && KINDMAP[type]==='music')desc=enrichMusicDesc(desc);
  const entry={{line:ln,type:type,kind:KINDMAP[type],text:addText(type,desc),
    note:'',bucket:type,disposition:'add',uid:nextAddUid(),after:false,provenance:'用户新增'}};
  ADDS.push(entry);
  renderAddCard(ln,entry);
  if(window.__onAddChange)window.__onAddChange();
  return {{ok:true,entry:entry}};
}};
window.__updateSuggestion=function(uid,type,desc){{
  const e=ADDS.find(function(x){{return String(x.uid)===String(uid);}});
  if(!e)return {{ok:false,msg:'这条新增已经不在了'}};
  desc=String(desc||'').trim();
  if(!KINDMAP[type])return {{ok:false,msg:'请选择建议类型'}};
  const isEnd=(type==='音乐止');
  if(!desc && !isEnd)return {{ok:false,msg:'先写一句描述再保存'}};
  e.type=type;e.kind=KINDMAP[type];e.bucket=type;
  if(!isEnd && KINDMAP[type]==='music')desc=enrichMusicDesc(desc);
  e.text=addText(type,desc);
  const c=document.getElementById('addcard'+uid);
  if(c){{
    const b=c.querySelector('.b');if(b)b.textContent=type;
    const t=c.querySelector('.ctext');if(t)t.innerHTML=displayText(e.text);
  }}
  if(window.__onAddChange)window.__onAddChange();
  return {{ok:true,entry:e}};
}};
window.__removeSuggestion=function(uid){{removeAdd(uid);return {{ok:true}};}};
</script></body></html>"""


def _port_free(p):
    """端口是否真的空闲。

    Windows 上 SO_REUSEADDR 允许两个进程绑同一个端口（后绑的会「偷走」连接，
    或者干脆收不到请求），所以不能只靠 bind 是否抛异常来判断——先连一下。
    """
    import socket
    s = socket.socket()
    s.settimeout(0.25)
    try:
        s.connect(("127.0.0.1", p))
        return False
    except OSError:
        return True
    finally:
        s.close()


def start_sink(out_path, port, page_name):
    """起一个只干一件事的本地小服务：收页面点「确认修改完毕」后 POST 上来的处置。

    这样用户点按钮就是「确认」，不用去文件管理器里找导出的 json。
    页面同源 POST /submit → 直接落到 out_path；页面若被当成普通文件打开（file://），
    fetch 会失败，页面自动退回「静默下载」兜底，用户仍然只看到「已确认」。
    """
    import http.server
    import threading

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, fmt, *args):   # 不出访问日志，免得刷屏
            pass

        def _cors(self):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            if self.path.split("?")[0].rstrip("/") != "/submit":
                self.send_error(404)
                return
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                data = json.loads(raw.decode("utf-8"))
                n = len(data.get("entries") or [])
                tmp = out_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                os.replace(tmp, out_path)
                code, body = 200, "已保存 %d 条" % n
            except Exception as e:            # noqa: BLE001 — 任何一种失败都如实回给页面
                code, body = 500, "写入失败：%s" % e
            b = body.encode("utf-8")
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    for p in range(port, port + 20):
        if not _port_free(p):
            continue
        try:
            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", p), Handler)
        except OSError:
            continue
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, p
    return None, None


def main():
    ap = argparse.ArgumentParser(description="样章评审 + 反馈收集器（原型）")
    # 不再默认指向某一本书：换个人用就会静默读错稿子（用户 2026-11-13 明确要求）
    ap.add_argument("--script", default=None, help="原稿（必填）：txt / md / docx / doc / odt")
    ap.add_argument("--roles", default="../角色分配表.md")
    ap.add_argument("--md", default=None, help="建议文档（必填）：由 sfx_tool.py 生成")
    ap.add_argument("--grade", default="精配")
    ap.add_argument("--sfx", default="auto",
                    help="音效画像：auto（默认，跟卡）/ off / fantastic / hybrid / grounded / more / less / cartoon")
    ap.add_argument("--tone", default="auto",
                    help="auto / off / 路径；建议评审时用 auto 才能看到基调层描述")
    ap.add_argument("--chapter", type=int, default=1)
    ap.add_argument("--chapters", type=int, default=0,
                    help="头 N 章模式：把前 N 章合并到同一份样章评审（与 --chapter 互斥；>1 时生效）")
    ap.add_argument("--out", default="评审_样章_第一章.html")
    ap.add_argument("--serve", type=int, default=0, metavar="PORT",
                    help="起本地小服务（如 8765），页面点「确认修改完毕」直接落盘到 --submit-out；"
                         "用 http://127.0.0.1:PORT/<页面名> 打开评审页")
    ap.add_argument("--style-page", default="",
                    help="「改音乐风格」按钮指向的页面（默认自动找同目录的 风格方向.html）")
    ap.add_argument("--submit-out", default="我的处置.json",
                    help="页面确认后写到哪里（下游 apply_feedback.py --feedback 读它）")
    ap.add_argument("--data-out", default="",
                    help="评审数据 json（桌面应用按项目读取；默认与 --out 同目录的 评审数据.json）")
    a = ap.parse_args()

    if not a.script:
        ap.error("缺少 --script <原稿>：评审要按你的稿子算，不再默认某一本书")
    if not a.md:
        ap.error("缺少 --md <建议文档.md>：先跑 sfx_tool.py 生成建议文档")
    data = load_script(a.script, a.roles)
    mat = datafiles.load(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      "sfx_material.json"))
    cfg = render_docx.config_for(mat, a.script, a.md)
    tone = tone_layer.resolve_tone(a.tone, a.script)
    tone_card = tone_layer.tone_for_book(tone[0], a.script)[1] if tone else None
    sfx_profile = render_docx.resolve_sfx(a.sfx, tone_card)
    bgms, _ = render_docx.bgm_for_book(a.md, a.script, mat)
    # 样章数量：--chapters N 表示「头 N 章」合并到同一份评审；否则按 --chapter 单章。
    nch = a.chapters if (a.chapters and a.chapters > 1) else 0
    chapters_to_do = (data["chapters"][:nch] if nch
                      else [data["chapters"][a.chapter - 1]])

    sample_lines = []
    recs = []
    counts = None
    fam_seen = {}          # 同族配乐跨章累计，评审页与成品口径一致
    # 章序（从 1 起，全书口径）：章节基调存在项目根的 章节基调.json 里，
    # 键就是章序字符串。评审页只出 1 章或头 3 章，但键必须对得上全书。
    chno_of = {id(c): i for i, c in enumerate(data["chapters"], 1)}
    for ch in chapters_to_do:
        # 章标题作为分隔标记插入（用标题自身的行号，与正文段落不冲突）。
        sample_lines.append({"line": ch.get("line"), "text": ch.get("title", ""),
                             "sep": True, "runs": [],
                             "chapter": chno_of.get(id(ch), 0)})
        sample_lines.extend([
            {"line": p.get("line"), "text": p.get("text", ""),
             "runs": p.get("runs") or []}
            for p in ch.get("paragraphs", [])])
        # 评审页的音乐行必须与成品逐字一致：次基调的「暗流」标注、首条按主基调
        # 定调，都照出稿口径带过来。
        _pdir = os.path.dirname(os.path.abspath(a.md))
        _no = chno_of.get(id(ch), 0)
        _mn = render_docx.chapter_mood_note(_pdir, _no)
        _mfl = render_docx.chapter_mood_feel(_pdir, _no)
        r, c = collect_chapter_suggestions(ch, bgms, cfg, a.grade, tone,
                                          sfx_profile=sfx_profile,
                                          fam_seen=fam_seen, mood_note=_mn,
                                          mood_feel=_mfl)
        recs.extend(r)
        if counts is None:
            counts = dict(c)
        else:
            # 只合并 meta["counts"] 真正消费的那 6 个数值键。
            # build_graded_plan 返回的 counts 里还有嵌套 dict（sfx_narrative_subs）、
            # 字符串（sfx_profile）、列表（sfx_families / sfx_ratio_target）等，
            # 它们没有「相加」语义，跨章相加会触发 TypeError（dict + int）。
            for k in ("scene_builds", "combo_sets", "sfx_lines",
                      "music_tracks", "music_coverage", "transitions"):
                counts[k] = (counts.get(k) or 0) + (c.get(k) or 0)

    # 每章的 collect_chapter_suggestions 都从 uid=0 起算。多章合并若直接 extend，
    # uid 会大量重复——而 uid 是评审页里卡片 id / 单选组名 / 备注框索引的唯一键；
    # 重名时 onDisp 会去改隐藏容器里另一张同 uid 的卡片，弹窗里点「修改 / 新增 /
    # 删除」看起来毫无变化（2026-11-13 用户实测）。合并后统一重新编号；单章模式等价于不变。
    for i, r in enumerate(recs):
        r["uid"] = i

    label = ("第1–%d章" % len(chapters_to_do)) if nch else chapters_to_do[0].get("title", "")
    sample = {"book": data["source"], "chapter": label,
              "lines": sample_lines}

    # 评审页只展示用户关心的项（音乐结束不询问），计数与模板都按"可评审项"来
    review_recs = [r for r in recs
                   if not (r["kind"] == "music" and r["after"])]
    meta = {
        "book": data["source"], "chapter": label, "grade": a.grade,
        "tone": a.tone, "count": len(review_recs),
        "sfx": tone_layer.sfx_summary(sfx_profile),
        "script": os.path.abspath(a.script), "md": os.path.abspath(a.md),
        "chapter_index": ([c.get("line") for c in chapters_to_do] if nch
                          else a.chapter),
        "counts": {k: counts.get(k) for k in
                   ("scene_builds", "combo_sets", "sfx_lines",
                    "music_tracks", "music_coverage", "transitions")},
    }
    style_page = a.style_page
    if not style_page and os.path.exists(os.path.join(os.path.dirname(os.path.abspath(a.out))
                                                     or ".", "风格方向.html")):
        style_page = "风格方向.html"
    # 桌面应用不再内联这本书的数据：另存一份项目可读的评审数据，打开项目时按需装入
    src_sha = ""
    try:
        h = hashlib.sha256()
        with open(a.script, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        src_sha = h.hexdigest()
    except OSError:
        src_sha = ""
    review_data = {"schema": "migao.review/1", "generated_at": int(time.time()),
                   "source": {"path": os.path.abspath(a.script), "sha256": src_sha},
                   "meta": meta, "recs": recs, "sample": sample}
    data_out = a.data_out or os.path.join(
        os.path.dirname(os.path.abspath(a.out)) or ".", "评审数据.json")
    for _d in (os.path.dirname(os.path.abspath(a.out)), os.path.dirname(os.path.abspath(data_out))):
        if _d:
            os.makedirs(_d, exist_ok=True)
    with open(data_out, "w", encoding="utf-8") as f:
        json.dump(review_data, f, ensure_ascii=False, indent=2)

    html_doc = build_html(meta, recs, style_page, sample)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(html_doc)
    # 同时落一份可手改的模板（导出失败时的兜底）
    tmpl = {"meta": meta,
            "entries": [{"line": r["line"], "kind": r["kind"], "text": r["text"],
                         "provenance": r["provenance"], "trigger": r["trigger"],
                         "bucket": r["bucket"], "disposition": "keep",
                         "propagate": False, "note": ""} for r in review_recs]}
    # 兜底模板必须跟着项目走，不能按 cwd 写：桌面引擎的 cwd 是包内 engine/app，
    # 写在那里等于把这本书的书名/路径/建议烘进发布包，换个人用就看到别人的稿子。
    tmpl_path = os.path.join(os.path.dirname(os.path.abspath(data_out)) or ".",
                             "feedback_template.json")
    with open(tmpl_path, "w", encoding="utf-8") as f:
        json.dump(tmpl, f, ensure_ascii=False, indent=2)
    print(f"评审页：{a.out}（{len(recs)} 条建议点）")
    print(f"评审数据：{data_out}（桌面应用打开项目时读这份）")
    print(f"兜底模板：{tmpl_path}（页面无法回传时才用得上）")
    print("配额预览：", meta["counts"])

    if a.serve:
        httpd, port = start_sink(os.path.abspath(a.submit_out), a.serve,
                                 os.path.basename(a.out))
        if not httpd:
            print("错误：本地服务启动失败（端口被占用？）", file=sys.stderr)
            return
        print(f"\n评审页地址：http://127.0.0.1:{port}/{os.path.basename(a.out)}")
        print(f"用户点「确认修改完毕」→ 直接写到 {a.submit_out}")
        print("Ctrl+C 结束。")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            print("\n已停止。")


if __name__ == "__main__":
    main()
