# -*- coding: utf-8 -*-
"""音乐方向页（上传书稿后的第一屏）：类型 / 基调 / 音乐风格，三题全用下拉框。

为什么是下拉框而不是卡片墙
--------------------------
24 个分类铺成卡片，一屏放不下，用户选到第 8 行就忘了第 1 行选了什么，
「回看有没有选错」这件事本身比选还费劲。改成下拉框后整张表只有 3 行，
一屏能全部看到，还多了一行实时摘要（「科幻 · 黑暗／热血 · 影视管弦＋金属」），
扫一眼就知道自己选的是什么。

为什么基调可选两个
------------------
一本书常常同时是两个基调：「黑暗」+「热血」是末世爽文的标准味道。
主基调给出这一章的音乐情绪标签词（MOODS[*]["mod"]），第二基调只补一个同族的
音乐情绪标签词（MOODS[*]["lay"]）；叠标语也是标签词、不再是「但…」转折语，不打架。

为什么问「要什么风格」而不是「不要什么」
----------------------------------------
上来就问「明确不要什么」，用户往往答不出——他心里只有「我要像 XX 那种」。
所以第 3 题问**要什么**（主风格 + 最多两个搭配），
没选的类型**不禁用**，只是低频出现（tone_layer.ALT_RATIO ≈ 18%），
由引擎在段级抽签完成；成品音乐推荐行只写音乐情绪标签词（如惶恐、阴冷、恐怖、惊悚），直接反映音乐本身表达的情绪、简短可检索、能据此对上音乐/选曲，
不写文学性描写、比喻、叙事、身体反应或抽象意境句，也不写配器／编曲选择、音乐风格名、音色／和声／旋律线（用户 2026-11-15 新口径）。

可反复修改
----------
页面会读回这本书现有的卡并预填，改完点确认就覆盖（旧卡自动备份 .bak）。
"""
import argparse
import html
import json
import os

import tone_layer
import precision

HERE = os.path.dirname(os.path.abspath(__file__))


# ---------------------------------------------------------------------------
# 1. 预填：把现有卡还原成「三个下拉框里的值」
# ---------------------------------------------------------------------------
def prefill(card):
    """现有卡 → 表单初值。老卡（不是问卷生成的）按 label 反查，风格留空。"""
    cur = {"channel": "", "category": "", "moods": [], "styles": [], "note": "",
           "legacy": False, "grade": ""}
    if not card:
        return cur
    fc = card.get("_from_choice") or {}
    if fc:
        cur["channel"] = fc.get("channel", "") or ""
        cur["category"] = fc.get("category", "") or ""
        cur["moods"] = list(fc.get("moods") or ([fc["mood"]] if fc.get("mood") else []))
        cur["styles"] = list(fc.get("styles") or [])
        cur["note"] = fc.get("note", "") or ""
        # 精度：新卡直接读 grade；老卡只有 sfx_override（more/less/cartoon），按最接近的一档接住
        cur["grade"] = fc.get("grade", "") or {
            "more": "advanced", "less": "simple", "cartoon": "basic",
        }.get(fc.get("sfx_override", "") or "", "")
    else:
        # 老卡：分类/基调能从 label 反查回来，音乐风格信息当初没有记录
        label = (card.get("category") or [""])[0]
        cur["category"] = next((k for k, c in tone_layer.CATEGORIES.items()
                                if c["label"] == label), "")
        tags = card.get("tone_tags") or []
        cur["moods"] = [k for k, m in tone_layer.MOODS.items() if m["label"] in tags][:2]
        cur["legacy"] = True
    if not cur["channel"]:
        chs = (tone_layer.CATEGORIES.get(cur["category"], {}).get("channel") or "any").split(",")
        cur["channel"] = chs[0] or "any"
    cur["moods"] = [m for m in cur["moods"] if m in tone_layer.MOODS][:2]
    # 老卡/老选择文件里存的是旧 10 项 key（acoustic/kids/electronic）或中文标签，
    # 先归一再看是否在 14 项里——不归一会把用户的风格选择整批滤掉，页面回填成「没选」。
    cur["styles"] = [k for k in (tone_layer.dir_key(d) for d in cur["styles"])
                     if k in tone_layer.DIRECTIONS][:3]
    return cur


# ---------------------------------------------------------------------------
# 2. 页面
# ---------------------------------------------------------------------------
def build_page(book, cur=None, card_exists=False):
    cur = cur or prefill(None)
    data = {
        # 分类默认方向里还写着旧的 electronic/acoustic/kids：过一遍 dir_key 再取
        # 标签，否则整页在这里 KeyError（页面打不开，用户什么也选不了）。
        "cats": {k: {"label": c["label"], "hint": c["hint"],
                     "ch": c.get("channel", "both"), "mood": c.get("mood", ""),
                     "styles": "＋".join(
                         tone_layer.DIRECTIONS[x]["label"]
                         for x in (tone_layer.dir_key(d) for d in c.get("directions", []))
                         if x in tone_layer.DIRECTIONS)}
                 for k, c in tone_layer.CATEGORIES.items()},
        "moods": {k: {"label": m["label"], "hint": m["hint"]}
                  for k, m in tone_layer.MOODS.items()},
        "styles": {k: {"label": v["label"], "hint": v["hint"]}
                   for k, v in tone_layer.DIRECTIONS.items()},
        "chans": {k: {"label": v["label"], "hint": v["hint"]}
                  for k, v in tone_layer.CHANNELS.items()},
        # 音效画像：类型决定档位，这里只给页面显示用的那点信息（不做数值重算，
        # 精确占比由后端在确认时算，避免前后端两套算法打架）
        "cat_sfx": {k: {"label": tone_layer.SFX_PROFILES[
                           tone_layer.CATEGORY_SFX.get(k, "hybrid")]["label"],
                        "hint": tone_layer.SFX_PROFILES[
                           tone_layer.CATEGORY_SFX.get(k, "hybrid")]["hint"],
                        "fams": "／".join(
                            tone_layer.SFX_FAMILIES[f]["label"]
                            for f in tone_layer.SFX_PROFILES[
                                tone_layer.CATEGORY_SFX.get(k, "hybrid")]["families"]) or "无（纯实录）"}
                    for k in tone_layer.CATEGORIES},
        "grades": precision.grade_options(),
        "grade_note": precision.GRADE_NOTE,
    }
    note = ""
    if card_exists:
        note = ("<p class='cur'>这本书已经有一张音乐卡。下面填的是<b>你现在用的选择</b>，"
                "改完点确认会覆盖它（旧卡自动存为 .bak），随时可以再回来改。</p>")
        if cur.get("legacy"):
            note += ("<p class='cur'>这张卡是早前按旧办法生成的，当初不是用这三题选的，"
                     "所以下面全是空的。<b>按你现在的想法选一次就好</b>，"
                     "确认后会替换旧卡（旧版已备份）。</p>")
    page = (PAGE.replace("__BOOK__", html.escape(book))
                .replace("__DATA__", json.dumps(data, ensure_ascii=False))
                .replace("__CUR__", json.dumps(cur, ensure_ascii=False))
                .replace("__NOTE__", note))
    return page


PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>第一步 · 这本书的音乐方向 · __BOOK__</title>
<style>
 body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;margin:0;
   background:#eef1f5;color:#1a1a1a;font-size:15px;padding-bottom:96px}
 header{background:#1f2a37;color:#fff;padding:13px 20px}
 header h1{font-size:17px;margin:0 0 5px}
 header .sub{font-size:13px;opacity:.92;line-height:1.7}
 .wrap{max-width:680px;margin:0 auto;padding:0 16px}
 .card{background:#fff;margin:14px 0;padding:14px 16px;border-radius:8px;
   box-shadow:0 1px 3px rgba(0,0,0,.08)}
 .cur{background:#fff8e6;border:1px solid #f0c36d;color:#6b4e00;padding:8px 10px;
   border-radius:5px;font-size:13px;margin:0 0 10px;line-height:1.65}
 .cur b{color:#5a3f00}
 .sum{background:#eaf2fb;border:1px solid #b9d2ea;border-radius:6px;padding:9px 12px;
   font-size:14px;font-weight:700;color:#123a5c;margin:0 0 14px;line-height:1.6}
 .sum .k{font-weight:400;color:#41627f;font-size:12.5px;display:block;margin-bottom:2px}
 .row{display:flex;gap:10px;align-items:center;margin:0 0 12px;flex-wrap:wrap}
 .row:last-child{margin-bottom:0}
 .lb{flex:0 0 96px;font-size:14px;font-weight:700;color:#1a1a1a}
 .lb small{display:block;font-weight:400;color:#5b6572;font-size:12px;margin-top:2px}
 select{flex:1 1 150px;min-width:140px;height:40px;padding:0 10px;font-size:14.5px;
   border:1px solid #cfd6e0;border-radius:6px;background:#fbfcfe;color:#1a1a1a;font-weight:600}
 select:focus{outline:2px solid #cfe0f3;border-color:#1F4E79}
 select:disabled{background:#f1f3f6;color:#8a929c;font-weight:400}
 .hint{font-size:12.5px;color:#4b5563;margin:-4px 0 12px 106px;line-height:1.6}
 .hint b{color:#1a1a1a}
 textarea{width:100%;box-sizing:border-box;min-height:56px;padding:8px 10px;font-size:14px;
   border:1px solid #cfd6e0;border-radius:6px;color:#1a1a1a;font-family:inherit}
 footer{position:fixed;left:0;right:0;bottom:0;background:#fff;border-top:1px solid #d5dbe4;
   padding:10px 20px;display:flex;gap:12px;align-items:center;flex-wrap:wrap;
   box-shadow:0 -2px 8px rgba(0,0,0,.06)}
 button.go{background:#2E7D32;color:#fff;border:0;padding:10px 22px;border-radius:6px;
   font-size:15px;font-weight:700;cursor:pointer}
 button.go:hover{background:#256428}
 button.sec{background:#fff;color:#1a1a1a;border:1px solid #b9c2cf;padding:9px 16px;
   border-radius:6px;font-size:14px;cursor:pointer}
 #stat{font-size:13.5px;color:#1a1a1a;font-weight:600}
 #stat.ok{color:#1b5e20}
 #stat.err{color:#b3261e}
 @media(max-width:560px){.lb{flex-basis:100%}.hint{margin-left:0}}
</style></head><body>
<header><h1>第一步 · 这本书的音乐方向</h1>
<div class="sub">《__BOOK__》　上传书稿后先定方向，大约半分钟。整套只需要四行，
以后想改随时回到这一页。<br>选完点底部绿色按钮，就去出第一章样章；样章里每条建议你都能改。</div></header>

<div class="wrap">
__NOTE__
<div class="card">
  <div class="sum" id="sum"><span class="k">你选的是</span><span id="sumtxt">（还没选）</span></div>

  <div class="row">
    <div class="lb">作品类型<small>决定默认乐器</small></div>
    <select id="ch" title="男频 / 女频只影响默认基调；有声书后期其实不分"></select>
    <select id="cat" title="照起点这类平台的分类，选最接近的；拿不准选「其他 / 不确定」"></select>
  </div>
  <p class="hint" id="cathint">玄幻和都市用的东西完全不一样，所以这题最影响结果。</p>

  <div class="row">
    <div class="lb">全书基调<small>读起来什么感觉</small></div>
    <select id="mood" title="主基调：决定和声与节奏"></select>
    <select id="mood2" title="可再叠一个（比如黑暗 + 热血）；只补一句转折语"></select>
  </div>
  <p class="hint">两个基调可以同时成立：<b>黑暗</b>压着和声，<b>热血</b>给推进，
    合起来就是末世爽文的常见味道。</p>

  <div class="row">
    <div class="lb">音乐风格<small>要什么风格</small></div>
    <select id="st1" title="主风格：绝大多数音乐按它编"></select>
    <select id="st2" title="搭配（可不选）"></select>
    <select id="st3" title="再搭一点（可不选）"></select>
  </div>
  <p class="hint">第一格是<b>主风格</b>（大多数音乐按它编），后两格是搭配。没选的类型
    <b>不会被禁掉</b>，只是偶尔出现（大约五条里一条，由引擎抽签决定，不写进音乐行）；
    音乐行只写<b>音乐情绪标签词</b>（如惶恐、阴冷、恐怖、惊悚），直接反映音乐本身的情绪、简短可检索、能据此对上音乐/选曲；不写文学性描写、比喻、叙事、身体反应或抽象意境句，也不写配器/编曲、音乐风格名、音色/和声/旋律线。真有一类完全不能要，写在下面备注里。</p>

  <div class="row">
    <div class="lb">制作精度<small>给多少，不影响「什么味」</small></div>
    <select id="grade" title="决定场景搭建组数、音乐首数与覆盖度、音效条数、音效组合套数"></select>
  </div>
  <p class="hint" id="gradehint"></p>

  <div class="row" style="align-items:flex-start">
    <div class="lb" style="padding-top:9px">备注<small>可不填</small></div>
    <textarea id="note" style="flex:1 1 260px;min-width:200px"
      placeholder="比如「要像《XX》那种感觉」「第三卷开始要变冷」「完全不要说唱」"></textarea>
  </div>
</div>
</div>

<footer>
 <button class="go" onclick="submitChoice(false)">确认，按这个出样章</button>
 <button class="sec" onclick="submitChoice(true)">跳过，按书名自动匹配（auto）</button>
 <span id="stat"></span>
</footer>

<script>
var BOOK = "__BOOK__", D = __DATA__, CUR = __CUR__;

function el(id){ return document.getElementById(id); }
function opt(v, t, sel){ return '<option value="'+v+'"'+(sel?' selected':'')+'>'+t+'</option>'; }

function fillChans(){
  var s = el('ch'); s.innerHTML = '';
  Object.keys(D.chans).forEach(function(k){
    s.innerHTML += opt(k, D.chans[k].label, k === (CUR.channel || 'any'));
  });
  if(!s.value) s.value = 'any';
}

function fillCats(){
  var ch = el('ch').value, s = el('cat'), keep = s.value || CUR.category || '';
  var groups = {male:'男频', female:'女频', publish:'出版 / 文学',
                kids:'儿童 / 少儿', both:'共用'};
  var buf = opt('', '（不确定 / 其他）', false), byg = {};
  Object.keys(D.cats).forEach(function(k){
    var c = D.cats[k], chs = (c.ch === 'both') ? null : c.ch.split(',');
    if(ch !== 'any' && chs && chs.indexOf(ch) < 0) return;
    var g = (c.ch === 'both') ? 'both' : (ch === 'any' ? chs[0] : ch);
    byg[g] = (byg[g] || '') + opt(k, c.label + '　—　' + c.hint, false);
  });
  if(ch === 'any'){
    Object.keys(groups).forEach(function(g){
      if(byg[g]) buf += '<optgroup label="' + groups[g] + '">' + byg[g] + '</optgroup>';
    });
  } else {
    buf += (byg[ch] || '') + (byg.both || '');
  }
  s.innerHTML = buf;
  if(keep && s.querySelector('option[value="'+keep+'"]')) s.value = keep;
  else { s.value = ''; if(keep){ setStat('换频道后，原来选的类型不属于这一类，已帮你清空。', 'err'); } }
}

function fillMoods(){
  var a = el('mood'), b = el('mood2'), sels = CUR.moods || [];
  a.innerHTML = opt('', '（按类型默认）', !sels[0]);
  b.innerHTML = opt('', '（不加第二个）', !sels[1]);
  Object.keys(D.moods).forEach(function(k){
    a.innerHTML += opt(k, D.moods[k].label + '　—　' + D.moods[k].hint, k === sels[0]);
    b.innerHTML += opt(k, D.moods[k].label, k === sels[1]);
  });
  a.value = sels[0] || ''; b.value = sels[1] || '';
}

function fillStyles(){
  var ids = ['st1','st2','st3'], sels = CUR.styles || [];
  ids.forEach(function(id, i){
    var s = el(id);
    s.innerHTML = opt('', i === 0 ? '（按类型默认）' : '（不搭）', !sels[i]);
    Object.keys(D.styles).forEach(function(k){
      s.innerHTML += opt(k, D.styles[k].label, k === sels[i]);
    });
    s.value = sels[i] || '';
  });
}

function fillGrade(){
  var s = el('grade');
  s.innerHTML = '';
  var pick = CUR.grade || 'advanced';
  D.grades.forEach(function(o){
    s.innerHTML += opt(o.k, o.label, o.k === pick);
  });
  if(!s.value) s.value = 'advanced';
}

function sync(){
  // 第二基调不能与第一个相同：直接灰掉，避免提交才报错
  var m1 = el('mood').value, m2 = el('mood2');
  Array.prototype.forEach.call(m2.options, function(o){
    o.disabled = !!m1 && o.value === m1;
  });
  if(m2.value && m2.value === m1) m2.value = '';

  // 风格三选不能重复
  var pick = [el('st1').value, el('st2').value, el('st3').value];
  ['st2','st3'].forEach(function(id, i){
    var s = el(id), used = pick.filter(function(v, j){ return j !== i+1 && v; });
    Array.prototype.forEach.call(s.options, function(o){
      o.disabled = !!o.value && used.indexOf(o.value) >= 0 && o.value !== s.value;
    });
  });

  var cat = el('cat').value, ch = el('ch').value;
  var catLabel = cat ? D.cats[cat].label : '（未选类型）';
  var moods = [m1, m2.value].filter(Boolean);
  var moodTxt = moods.length ? moods.map(function(k){ return D.moods[k].label; }).join('／')
                : (cat && D.cats[cat].mood ? D.moods[D.cats[cat].mood].label + '（按类型默认）'
                   : '温情（默认）');
  var styles = [el('st1').value, el('st2').value, el('st3').value].filter(Boolean);
  var styleTxt = styles.length ? styles.map(function(k){ return D.styles[k].label; }).join('＋')
                 : '（按类型默认）';
  el('sumtxt').textContent = catLabel + '　·　' + moodTxt + '　·　' + styleTxt;
  el('cathint').innerHTML = cat
    ? '<b>' + D.cats[cat].label + '</b>：' + D.cats[cat].hint +
      '。默认基调 ' + (D.cats[cat].mood ? D.moods[D.cats[cat].mood].label : '温情') +
      '，默认风格 ' + (D.cats[cat].styles || '')
    : '玄幻和都市用的东西完全不一样，所以这题最影响结果。';

  // 两件事分开说：精度管「给多少」，类型画像管「什么味」，互不覆盖
  var gk = el('grade').value || 'advanced', gh = el('gradehint');
  var g = D.grades.filter(function(o){ return o.k === gk; })[0] || {};
  var txt = '「' + (g.label || gk) + '」：' + (g.hint || '—') + '<br>' + (D.grade_note || '');
  if(cat){
    var cs = D.cat_sfx[cat];
    txt += '<br><b>' + D.cats[cat].label + '</b> 的音效味道：' + cs.label + '——'
         + cs.hint + '（题材族：' + cs.fams + '）';
  } else {
    txt += '<br>还没选作品类型：它决定「什么味」（奇幻多用魔法／机械／怪物，都市以实录为主），'
         + '但不会归零——转场、内心、主观听觉靠的都是设计声。';
  }
  gh.innerHTML = txt;
}

function setStat(t, cls){
  var s = el('stat'); s.textContent = t || ''; s.className = cls || '';
}

function collect(empty){
  if(empty) return {book: BOOK, channel:'', category:'', moods:[], styles:[],
                    note:'', grade:'', skip:true};
  return {book: BOOK, channel: el('ch').value, category: el('cat').value,
          moods: [el('mood').value, el('mood2').value].filter(Boolean),
          styles: [el('st1').value, el('st2').value, el('st3').value].filter(Boolean),
          note: el('note').value.trim(),
          grade: el('grade').value || 'advanced',
          skip:false};
}

function submitChoice(empty){
  var p = collect(empty);
  if(!empty && !p.category && !p.moods.length && !p.styles.length){
    setStat('想按这个方向出稿，至少选一下「作品类型」；什么都不想选，点旁边的「跳过，按书名自动匹配」。', 'err');
    return;
  }
  setStat(empty ? '正在切换成按书名自动匹配…' : '正在生成…');
  fetch('submit', {method:'POST', headers:{'Content-Type':'text/plain;charset=UTF-8'},
                   body: JSON.stringify(p)})
   .then(function(r){ return r.text().then(function(t){ return {ok:r.ok, body:t}; }); })
   .then(function(res){
      if(res.ok){ setStat('已确认 ✓ ' + res.body, 'ok'); }
      else { setStat('没存上：' + res.body, 'err'); }
   })
   .catch(function(){
      var blob = new Blob([JSON.stringify(p, null, 2)], {type:'application/json'});
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob); a.download = 'style_choice.json'; a.click();
      setStat('已确认 ✓ 可以继续出样章了。', 'ok');
   });
}

fillChans(); fillCats(); fillMoods(); fillStyles(); fillGrade();
el('ch').addEventListener('change', function(){ fillCats(); sync(); });
['cat','mood','mood2','st1','st2','st3','sfx'].forEach(function(id){
  el(id).addEventListener('change', sync);
});
el('note').value = CUR.note || '';
sync();
</script>
</body></html>
"""


# ---------------------------------------------------------------------------
# 3. 本地小服务：点确认就落盘并起草卡
# ---------------------------------------------------------------------------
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


def merge_card(tone_path, card, overwrite=True):
    """把卡并进 book_tone.json；已有同书卡时默认替换（原文件先备份 .bak）。"""
    with open(tone_path, encoding="utf-8") as f:
        tone = json.load(f)
    books = tone.setdefault("books", {})
    key = (card.get("match") or ["未命名书"])[0]
    hit = next((k for k in books if k == key or key in (books[k].get("match") or [])), None)
    if hit and not overwrite:
        return "exists"
    if hit:
        with open(tone_path + ".bak", "w", encoding="utf-8") as f:
            json.dump(tone, f, ensure_ascii=False, indent=2)
        books[hit] = card
        state = "replaced"
    else:
        books[key] = card
        state = "added"
    with open(tone_path, "w", encoding="utf-8") as f:
        json.dump(tone, f, ensure_ascii=False, indent=2)
    return state


def start_sink(choice_out, card_out, tone_file="", on_card=None, overwrite=True):
    """收页面 POST：起草卡 → 写两个文件（顺带并入书库）。返回 (httpd, port)。"""
    import http.server
    import threading

    def _handle(payload):
        book = (payload.get("book") or "").strip()
        ch = payload.get("channel") or ""
        cat = payload.get("category") or ""
        moods = payload.get("moods") or []
        styles = payload.get("styles") or []
        note = payload.get("note") or ""
        skip = bool(payload.get("skip"))
        try:
            grade = precision.grade_key(payload.get("grade") or "advanced")
        except ValueError:
            grade = "advanced"

        # 2026-11-12 用户定：导入新书先让用户选基调，可以跳过；**只有跳过时**才回落 auto。
        # tone_mode 写进选择文件，出稿脚本据此自动决定 --tone（不必人肉记参数）。
        skipped = skip or (not ch and not cat and not moods and not styles)
        tmp = choice_out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"book": book, "channel": ch, "category": cat, "moods": moods,
                       "styles": styles, "note": note, "grade": grade,
                       "skip": skipped,
                       "tone_mode": "auto" if skipped else "choice"},
                      f, ensure_ascii=False, indent=2)
        os.replace(tmp, choice_out)

        if skipped:
            return ("已跳过基调选择 → 出稿按书名自动匹配（--tone auto）；"
                    "选择已记录，之后可在菜单里回头补选。")

        card = tone_layer.draft_from_choice(book, ch, cat, moods, styles, [], note,
                                            grade=grade)
        tmp = card_out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(card, f, ensure_ascii=False, indent=2)
        os.replace(tmp, card_out)
        if on_card:
            on_card(card)

        fc = card["_from_choice"]
        mood_txt = "／".join(tone_layer.MOODS[m]["label"] for m in fc["moods"])
        msg = "%s · %s · %s 已生成（6 个场景族）" % (
            card["category"][0] if card["category"] else "未分类",
            mood_txt,
            "＋".join(card.get("style_labels") or []) or "按类型默认")
        if card.get("sfx"):
            msg += "；音效画像 " + card["sfx"]["label"]
        if tone_file and os.path.exists(tone_file):
            state = merge_card(tone_file, card, overwrite=overwrite)
            msg += {"added": "，并已并入书库",
                    "replaced": "，并已更新这本书的卡（旧版存为 .bak）",
                    "exists": "；这本书原先已有卡，没动它"}[state]
        return msg

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, fmt, *args):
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
                payload = json.loads(raw.decode("utf-8"))
                body = _handle(payload)
                code = 200
            except Exception as e:            # noqa: BLE001 — 任何一种失败都如实回给页面
                code, body = 400, "没生成：%s" % e
            b = body.encode("utf-8")
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    for p in range(8766, 8786):
        if not _port_free(p):
            continue
        try:
            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", p), Handler)
        except OSError:
            continue
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, p
    return None, None


# ---------------------------------------------------------------------------
# 4. CLI
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="新书第一步：定作品类型、基调与音乐风格，起草基调卡")
    ap.add_argument("--book", required=True, help="书名（写进卡的 match）")
    ap.add_argument("--out", default="风格方向.html")
    ap.add_argument("--serve", type=int, default=0,
                    help="起本地服务并直接用这个端口（如 8766）；0 表示只出文件")
    ap.add_argument("--serve-forever", action="store_true",
                    help="常驻运行，直到你 Ctrl+C（默认起服务后 15 分钟自动退出）")
    ap.add_argument("--choice-out", default="style_choice.json")
    ap.add_argument("--card-out", default="")
    ap.add_argument("--tone-file", default=tone_layer.DEFAULT_PATH,
                    help="书库文件；已有同书卡会被替换（旧版先备份 .bak）")
    ap.add_argument("--no-merge", action="store_true", help="只出草稿，不并进书库")
    ap.add_argument("--no-overwrite", action="store_true",
                    help="已有同书卡时不替换，只留草稿")
    a = ap.parse_args()

    tone = tone_layer.load_tone(a.tone_file)
    tone_name, card = tone_layer.tone_for_book(tone, a.book) if tone else (None, None)
    card_out = a.card_out or ("tone_draft_%s.json" % a.book.replace("/", "_"))

    with open(a.out, "w", encoding="utf-8") as f:
        f.write(build_page(a.book, prefill(card), card_exists=bool(card)))
    print("已生成：%s%s" % (a.out, "（已按现有卡预填，可改）" if card else ""))

    if not a.serve:
        print("直接双击打开即可（此时点确认会退回静默下载）。")
        print("想让「点确认」直接落到文件里，加 --serve 8766。")
        return

    httpd, port = start_sink(a.choice_out, card_out,
                             "" if a.no_merge else a.tone_file,
                             on_card=lambda c: print("草稿卡：%s（%d 族）"
                                                     % (card_out, len(c["families"]))),
                             overwrite=not a.no_overwrite)
    if not httpd:
        print("端口都被占用了，换个 --serve 端口。")
        return
    print("打开：http://127.0.0.1:%d/%s" % (port, os.path.basename(a.out)))
    print("选完点「确认」，卡会写到 %s；%s"
          % (card_out, "常驻中，Ctrl+C 结束。" if a.serve_forever else "15 分钟后自动退出。"))
    import time
    try:
        t_end = None if a.serve_forever else time.time() + 900
        while t_end is None or time.time() < t_end:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
