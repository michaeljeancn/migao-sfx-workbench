# -*- coding: utf-8 -*-
"""「改描述」备注自动预填 —— 无头 Chrome 真点击回归。

加载真正交付的 评审_应用版.html，注入测试建议（uid 必须是整数，与真实
评审数据一致），模拟用户依次点「修改 → 改描述」，读回备注框的值；再验证
不会覆盖用户已改的字、离开时把原封不动的预填清掉（否则会被当成用户写的
备注交上去）。

用法：python _t_verify/note_probe.py
"""
import json
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "评审_应用版.html"
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")

PROBE = r"""
<script>
(function(){
  var out={};
  try{
    var make=function(uid,line){
      return {uid:uid,line:line,after:false,kind:'sfx',
        text:'（音效）：测试用轻响。｜找素材：some words〔本书风格：测试〕',
        provenance:'规则层',trigger:'测试用轻响',bucket:'单独音效',para:'测试正文'};
    };
    // uid 用整数：真实 评审数据.json 里就是 0,1,2…，卡片模板把 uid 直接拼进
    // onchange="onDisp(<uid>)"，字符串 uid 会变成未定义变量。
    window.__loadReview({recs:[make(101,10),make(102,11)],meta:{},sample:null});
    var ta1=document.querySelector('textarea[data-note="101"]');
    var ta2=document.querySelector('textarea[data-note="102"]');
    out.cardBuilt=!!(ta1&&ta2);
    out.startsEmpty=!!(ta1&&ta1.value==='');

    // ① 点「修改 → 改描述」→ 备注应自动填好描述正文（无类型标签、无素材段）
    document.querySelector('input[name=d101][value=modify]').click();
    out.subShown=document.getElementById('sub101').style.display==='block';
    document.querySelector('input[name=m101][value=rewrite]').click();
    out.autofill=ta1.value;
    out.bodyClean=(ta1.value==='测试用轻响。');
    out.hintHasAuto=(document.getElementById('mhint101').textContent||'').indexOf('已经把')>=0;
    out.payloadNote=(buildPayload().entries[0]||{}).note;

    // ② 用户自己改过（只加一项）→ 来回切二级单选都不许覆盖
    ta1.value='测试用轻响，数据流的声音。';
    document.querySelector('input[name=m101][value=move]').click();
    out.keepsUserEditOnMove=(ta1.value==='测试用轻响，数据流的声音。');
    document.querySelector('input[name=m101][value=rewrite]').click();
    out.noOverwrite=(ta1.value==='测试用轻响，数据流的声音。');

    // ③ 原封不动的预填内容，离开「修改」时必须清掉，别混进处置
    document.querySelector('input[name=d102][value=modify]').click();
    document.querySelector('input[name=m102][value=rewrite]').click();
    out.secondAutofilled=(ta2.value==='测试用轻响。');
    document.querySelector('input[name=d102][value=keep]').click();
    out.clearedOnLeave=(ta2.value==='');
    out.keptNotInPayload=buildPayload().entries.every(function(e){
      return !(e.line===11 && e.disposition==='keep');});
  }catch(e){out.error=String(e&&e.message||e);}
  document.title='NOTETEST '+JSON.stringify(out);
})();
</script>
"""


def main():
    html = SRC.read_text(encoding="utf-8")
    dst = ROOT / "_t_verify" / "_note_probe.html"
    dst.write_text(html.replace("</body>", PROBE + "</body>"), encoding="utf-8")
    prof = Path(tempfile.mkdtemp(prefix="noteprof"))
    base = [str(CHROME), "--headless=new", "--disable-gpu", "--no-first-run",
            "--disable-extensions", f"--user-data-dir={prof}",
            "--window-size=1440,940", "--virtual-time-budget=4000"]
    dom = subprocess.run(base + ["--dump-dom", dst.as_uri()], capture_output=True,
                         text=True, encoding="utf-8", errors="replace",
                         timeout=120).stdout
    m = re.search(r"<title>NOTETEST (.*?)</title>", dom, re.S)
    if not m:
        print("FAIL 没拿到探针结果（页面可能没跑起来）")
        return 1
    d = json.loads(m.group(1))
    checks = [
        ("卡片已构建", d.get("cardBuilt")),
        ("初始备注为空", d.get("startsEmpty")),
        ("点「修改」展开二级选项", d.get("subShown")),
        ("点「改描述」自动填入描述正文", d.get("bodyClean")),
        ("填入内容不含类型标签/素材段", d.get("autofill") == "测试用轻响。"),
        ("提示文案说明已自动填好", d.get("hintHasAuto")),
        ("处置里带上预填的新描述", d.get("payloadNote") == "测试用轻响。"),
        ("用户改过的字切到改位置时不丢", d.get("keepsUserEditOnMove")),
        ("切回改描述不覆盖用户改的字", d.get("noOverwrite")),
        ("第二张卡也自动填好", d.get("secondAutofilled")),
        ("离开「修改」时清掉未改动的预填", d.get("clearedOnLeave")),
        ("清理后不会当成处置交上去", d.get("keptNotInPayload")),
    ]
    bad = 0
    for name, ok in checks:
        print(("PASS  " if ok else "FAIL  ") + name)
        bad += 0 if ok else 1
    if d.get("error"):
        print("页面内异常：" + d["error"])
        bad += 1
    print("autofill = " + repr(d.get("autofill")))
    print(f"合计 {len(checks)-bad}/{len(checks)} 通过")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
