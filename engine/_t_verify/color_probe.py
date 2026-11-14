# -*- coding: utf-8 -*-
"""样章配色 1:1 还原 —— 无头 Chrome 真实 DOM 回归。

加载交付用的 评审_应用版.html，**只在测试副本里**把 IIFE 内的三个函数
暴露给探针（产品文件一个字不改），注入带 runs 的样章数据，真实调用
renderManuscript()，检查渲染出的 DOM：色块、原色值、文字完整、无 runs 的
段落仍为纯文本、脏色值被拒、runs 拼不回原句时退回纯文本。

用法：python _t_verify/color_probe.py
"""
import json
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "评审_应用版.html"
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")

# 只在内存里的测试副本上追加一行导出，源文件保持原样
NEEDLE = "  boot();\n})();"
EXPORT = """  boot();
  window.__probe={REVIEW:REVIEW,render:renderManuscript,lineHTML:msLineHTML};
})();"""

PROBE = r"""
<script>
(function(){
  var out={};
  try{
    var sample={book:'测试书',chapter:'第一章',lines:[
      {line:1,text:'　　蓝色对白，无色旁白。',runs:[
        {text:'　　',bg:'',fg:''},
        {text:'蓝色对白',bg:'#E8F0FC',fg:'#1F4E9C'},
        {text:'，无色旁白。',bg:'',fg:''}]},
      {line:2,text:'纯文本段落',runs:[]}
    ]};
    var rec={uid:1,line:1,after:false,kind:'sfx',text:'（音效）：测试轻响。',
      provenance:'规则层',trigger:'测试轻响',bucket:'单独音效',para:'测试正文'};
    window.__loadReview({recs:[rec],meta:{},sample:sample});
    var P=window.__probe;
    P.REVIEW.ready=true;P.REVIEW.count=1;P.REVIEW.meta={};P.REVIEW.sample=sample;
    P.render();
    var h=document.getElementById('manuscript').innerHTML;
    out.rendered=h.length>100;
    out.hasSpan=h.indexOf('class="ms-run"')>=0;
    out.hasBlue=(h.indexOf('background:#E8F0FC')>=0 && h.indexOf('color:#1F4E9C')>=0);
    out.textKept=(h.indexOf('蓝色对白')>=0 && h.indexOf('无色旁白')>=0);
    out.pureLine=h.indexOf('纯文本段落')>=0;
    out.spanCount=(h.match(/class="ms-run"/g)||[]).length;
    // 只认 6 位十六进制：脏色值必须被丢掉，不能进 style
    out.badColorRejected=(P.lineHTML({text:'X',runs:[
      {text:'X',bg:'javascript:alert(1)',fg:'auto'}]})==='X');
    // runs 拼不回原句就退回纯文本，绝不让样章缺字
    out.fallback=(P.lineHTML({text:'完整原句',runs:[
      {text:'缺了一',bg:'#E8F0FC',fg:'#1F4E9C'}]})==='完整原句');
    out.escaped=(P.lineHTML({text:'<b>&</b>',runs:[
      {text:'<b>&</b>',bg:'#E8F0FC',fg:''}]}).indexOf('&lt;b&gt;')>=0);
  }catch(e){out.error=String(e&&e.message||e);}
  document.title='COLORTEST '+JSON.stringify(out);
})();
</script>
"""


def main():
    html = SRC.read_text(encoding="utf-8")
    if html.count(NEEDLE) != 1:
        print(f"FAIL 找不到唯一的 JS 结尾（找到 {html.count(NEEDLE)} 处），页面结构可能变了")
        return 1
    html = html.replace(NEEDLE, EXPORT, 1)
    dst = ROOT / "_t_verify" / "_color_probe.html"
    dst.write_text(html.replace("</body>", PROBE + "</body>"), encoding="utf-8")
    prof = Path(tempfile.mkdtemp(prefix="colorprof"))
    base = [str(CHROME), "--headless=new", "--disable-gpu", "--no-first-run",
            "--disable-extensions", f"--user-data-dir={prof}",
            "--window-size=1440,940", "--virtual-time-budget=4000"]
    dom = subprocess.run(base + ["--dump-dom", dst.as_uri()], capture_output=True,
                         text=True, encoding="utf-8", errors="replace",
                         timeout=120).stdout
    m = re.search(r"<title>COLORTEST (.*?)</title>", dom, re.S)
    if not m:
        print("FAIL 没拿到探针结果（页面可能没跑起来）")
        return 1
    d = json.loads(m.group(1))
    checks = [
        ("样章真的渲染出来了", d.get("rendered")),
        ("渲染出 .ms-run 色块", d.get("hasSpan")),
        ("底色/字色就是源稿原色值", d.get("hasBlue")),
        ("正文一个字都没丢", d.get("textKept")),
        ("无 runs 的段落仍是纯文本", d.get("pureLine") and d.get("spanCount") == 1),
        ("脏色值被拒（不进 style）", d.get("badColorRejected")),
        ("runs 拼不回原句时退回纯文本", d.get("fallback")),
        ("文字做了 HTML 转义", d.get("escaped")),
    ]
    static = [
        ("renderManuscript 确实用了 msLineHTML", "msLineHTML({text:tx,runs:runsOf[String(n)]})" in html),
        ("页面带 .ms-t .ms-run 样式", ".ms-t .ms-run" in html),
        ("深色主题只调排版不改色", 'html[data-theme="dark"] .ms-t .ms-run' in html),
        ("应用页没烘进任何书稿色值数据", "#E8F0FC" not in SRC.read_text(encoding="utf-8")),
    ]
    bad = 0
    for name, ok in checks + static:
        print(("PASS  " if ok else "FAIL  ") + name)
        bad += 0 if ok else 1
    if d.get("error"):
        print("页面内异常：" + d["error"])
        bad += 1
    print(f"合计 {len(checks)+len(static)-bad}/{len(checks)+len(static)} 通过")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
