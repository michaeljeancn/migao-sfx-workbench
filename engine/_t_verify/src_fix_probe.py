# -*- coding: utf-8 -*-
"""原稿记录自愈的回归：直接从 make_app_page.py 抠出真函数喂给 node 跑。

为什么要这个：用户拿另一版 word 原稿试，报
  engine_load_project → os.path.exists(path) → TypeError: path should be ... not dict
根因是早先「兼容单 source 老项目」的分支把整个 source 对象当路径塞进 path，
于是项目.json 里 sources[0].path 是 dict、stem 是 "[object Object]"。
这个探针守四件事：
  1. 坏记录能被理平（path 变字符串、stem 从文件名来、sha256 回填）
  2. 理平过的数据要能上报 fixed，界面才知道该回写
  3. 老项目（只有 source、没有 sources）照样能补出来
  4. 正常项目不被改动（fixed=false）
"""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "make_app_page.py"
NODE = Path(r"D:\喜马拉雅\我就是大灾变！\剧本\_tooling\node24\node.exe")


def grab(name):
    """从页面模板里按行抠出一个顶层 JS 函数（缩进 2 空格），保证测的是真代码。"""
    text = SRC.read_text(encoding="utf-8")
    m = re.search(r"^  function %s\(.*$" % re.escape(name), text, re.M)
    if not m:
        raise SystemExit("找不到函数：%s" % name)
    lines = text[m.start():].split("\n")
    out = [lines[0]]
    for ln in lines[1:]:
        out.append(ln)
        if ln == "  }":
            break
    else:
        raise SystemExit("函数没闭合：%s" % name)
    return "\n".join(out)


CASES = r"""
var CASES=[];
// 1) 真实坏数据：用户在「另一版 word 原稿」项目里留下的样子
CASES.push({name:'path 被写成整个 source 对象', proj:{
  schema:'migao.project/1', book_name:'我就是大灾变！', primary:0,
  line_base:{source_sha256:'abc',count:0,origin:1,status:'needs-parse'},
  sources:[{
    path:{path:'D:\\文稿\\完整改稿.docx',basename:'完整改稿.docx',stem:'完整改稿',
          ext:'.docx',size:1787076,sha256:'d98d07d0c895',mtime:1},
    stem:'[object Object]', sha256:'',
    line_base:{source_sha256:'abc',count:0,origin:1,status:'needs-parse'}}]
}, want:{fixed:true, n:1, path:'D:\\文稿\\完整改稿.docx', stem:'完整改稿',
         sha:'d98d07d0c895', primary:0}});

// 2) 只有 source、没有 sources 的老项目
CASES.push({name:'老项目只有 source', proj:{
  schema:'migao.project/1', primary:7,
  source:{path:'D:\\文稿\\老书.txt',stem:'老书',sha256:'ff00',ext:'.txt'}
}, want:{fixed:true, n:1, path:'D:\\文稿\\老书.txt', stem:'老书', sha:'ff00', primary:0}});

// 3) source 是裸字符串
CASES.push({name:'source 是字符串', proj:{
  schema:'migao.project/1', source_sha256:'beef', source:'D:\\文稿\\书.md'
}, want:{fixed:true, n:1, path:'D:\\文稿\\书.md', stem:'书', sha:'beef', primary:0}});

// 4) 正常项目：一个字都不许动
CASES.push({name:'正常项目不动', proj:{
  schema:'migao.project/1', primary:0,
  sources:[{path:'D:\\文稿\\好.txt',stem:'好',sha256:'11',
            line_base:{source_sha256:'11',count:9}}]
}, want:{fixed:false, n:1, path:'D:\\文稿\\好.txt', stem:'好', sha:'11', primary:0}});

// 5) 垃圾项（path 是数字）要剔除，好项留下
CASES.push({name:'垃圾项剔除', proj:{
  schema:'migao.project/1', primary:1,
  sources:[{path:123,stem:'x'},{path:'D:\\文稿\\留.docx',stem:'留',sha256:'22'}]
}, want:{fixed:true, n:1, path:'D:\\文稿\\留.docx', stem:'留', sha:'22', primary:0}});

var bad=0;
CASES.forEach(function(c){
  var r=fixSources(c.proj), s=r.list[0]||{}, pr=c.proj;
  pr.sources=r.list;
  if(typeof pr.primary!=='number'||pr.primary<0||pr.primary>=r.list.length)pr.primary=0;
  var got={fixed:r.fixed, n:r.list.length, path:s.path, stem:s.stem, sha:s.sha256, primary:pr.primary};
  var probs=[];
  Object.keys(c.want).forEach(function(k){
    if(String(got[k])!==String(c.want[k]))probs.push(k+'：要 '+c.want[k]+' 实得 '+got[k]);
  });
  if(typeof s.path!=='string')probs.push('path 不是字符串：'+typeof s.path);
  console.log((probs.length?'FAIL  ':'PASS  ')+c.name+(probs.length?('  ← '+probs.join('；')):''));
  if(probs.length)bad++;
});
console.log('TOTAL '+CASES.length+'  FAILED '+bad);
process.exit(bad?1:0);
"""


def main():
    js = "var document={documentElement:{setAttribute:function(){},getAttribute:function(){return '';}}," \
         "getElementById:function(){return null;}};\n" \
         + grab("stemOf") + "\n" + grab("fixSources") + "\n" + CASES
    tmp = ROOT / "_t_verify" / "_src_fix.js"
    tmp.write_text(js, encoding="utf-8")
    if not NODE.exists():
        print("跳过：找不到 node（%s）" % NODE)
        return 0
    p = subprocess.run([str(NODE), str(tmp)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    print(p.stdout.rstrip())
    if p.returncode:
        print(p.stderr.rstrip()[:800])
    return p.returncode


if __name__ == "__main__":
    sys.exit(main())
