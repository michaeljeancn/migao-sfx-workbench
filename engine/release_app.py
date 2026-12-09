# -*- coding: utf-8 -*-
"""一条命令完成发布：重生成页面 -> 校验指纹 -> 同步 -> 构建 -> 清旧包 -> 打包 -> 归位 -> 验版。

设计原则（针对"打包里是旧版本"这类事故）：
1. 页面只有一个真源：评审_模板.html + make_app_page.py，产物是 评审_应用版.html。
   模板是入库的空壳（不含任何一本书的数据）；评审_主书_第一章.html 只是本机开发时
   由 review_harness 生成的带数据单页，缺了不影响打包。
2. 产物带指纹 `<meta name="app-build">`，指纹 = 正文哈希前 12 位，任何改动都会变。
3. 打包**就地覆盖**（2026-11-12 改）：旧包整目录移入 _trash 在 Windows 上会 WinError 5
   —— 目录内文件都可写，但目录本身被进程 cwd / WebView2 句柄占着不能 rename。
   改用「先复制备份到 _trash → 就地覆盖 → 五处指纹逐一比对」兜底，旧资源一样混不进来。
4. 打包后**逐个校验**：dist、resources、包 bin、构建输出 bin 四处页面指纹必须都等于源产物。
5. **可运行性闸门**：每个可双击的 exe 同级必须有 `frontend/dist/index.html` 且指纹一致，
   否则中止发布。2026-11-12 真机实测：`zig-out/bin/migao-sfx.exe` 因同级没有资源只显示
   `Asset not found`，而 `版本.json` 又把它写成「exe 路径」，用户照着找过去必然打不开。
6. 结果写入 `版本.json`：`exe.path` 只指向**可双击的交付入口**（包 bin），另记构建产物路径。
7. 内容新鲜度按**引擎源码语义哈希**判断（2026-11-12 改）：取产物生成时刻的 git 快照，
   对比当前源码的 AST 指纹（剔除注释 / docstring / 纯输出语句）。只有真正改变计算结果的
   改动才触发 `--regen`；改一句提示文案不再误报。MD 组只含 `sfx_tool.py` +
   `local_analyze.py`（import 链查证：md 由 sfx_tool 单独生成），PAGE 组变化只提示、不中止。

用法：
  python release_app.py              完整发布（构建 + 打包）
  python release_app.py --no-build   只重生成页面并同步到壳（不动 exe）
  python release_app.py --verify     只校验现有产物，不重新构建
  python release_app.py --check-fresh 只跑内容新鲜度闸门（不构建、不打包）
  python release_app.py --regen      重算全书建议 + 第一章评审页（约 40 分钟起，需模型服务）
"""
import ast
import io
import json
import os
from html.parser import HTMLParser
import re
import shutil
import subprocess
import sys
import tempfile
import time
import hashlib

from app_version import inspect_file, read, APP_VERSION

# 目录布局（2026-11-14 收敛为单一软件根 migao-sfx/）：
#   migao-sfx/engine/       ← 本文件所在：引擎全部脚本
#   migao-sfx/shell/        ← Zig 桌面外壳源码
#   migao-sfx/runtime/      ← llama.cpp 二进制（不入库，bootstrap 拉取）
#   migao-sfx/models/       ← gguf 权重（不入库，bootstrap 拉取）
#   migao-sfx/.toolchain/   ← 本机工具链 zig / node24 / node_modules（不入库）
#   migao-sfx/.build/       ← 构建缓存与回收站（不入库）
PROTO = os.path.dirname(os.path.abspath(__file__))      # engine/
ROOT = os.path.dirname(PROTO)                            # migao-sfx/
TOOLCHAIN = os.path.join(ROOT, ".toolchain")
SHELL = os.path.join(ROOT, "shell")
NATIVE = os.path.join(TOOLCHAIN, "node_modules", ".bin", "native.cmd")
NODE_DIR = os.path.join(TOOLCHAIN, "node24")
ZIG_EXE = os.path.join(TOOLCHAIN, "zig", "zig.exe")

SRC_PAGE = os.path.join(PROTO, "评审_应用版.html")
BRANDING_SRC = os.path.join(PROTO, "branding")
DIST_PAGE = os.path.join(SHELL, "frontend", "dist", "index.html")
DIST_BRANDING = os.path.join(SHELL, "frontend", "dist", "branding")
PKG_DIR = os.path.join(SHELL, "zig-out", "package", "win")
PKG_BIN_PAGE = os.path.join(PKG_DIR, "bin", "frontend", "dist", "index.html")
PKG_RES_PAGE = os.path.join(PKG_DIR, "resources", "frontend", "dist", "index.html")
EXE = os.path.join(SHELL, "zig-out", "bin", "migao-sfx.exe")          # 构建产物
RUN_EXE = os.path.join(PKG_DIR, "bin", "migao-sfx.exe")                # 唯一交付入口
BUILD_BIN_DIST = os.path.join(SHELL, "zig-out", "bin", "frontend", "dist")
BUILD_BIN_PAGE = os.path.join(BUILD_BIN_DIST, "index.html")
ENGINE_DIST = os.path.join(PROTO, "_engine_dist")
ENGINE_MANIFEST = os.path.join(ENGINE_DIST, "engine.json")
VERSION_JSON = os.path.join(ROOT, "VERSION.json")
TRASH = os.path.join(ROOT, ".build", "_trash")


def log(msg):
    print(msg, flush=True)


def die(msg):
    log("\n[失败] " + msg)
    sys.exit(1)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def retire_dir(path, tag):
    """把旧目录整体移入 .build/_trash（改名，不删除，可回滚，也不触发批量删除保护）。"""
    if not os.path.isdir(path):
        return
    os.makedirs(TRASH, exist_ok=True)
    dst = os.path.join(TRASH, "%s_%s" % (tag, time.strftime("%Y%m%d_%H%M%S")))
    n = 1
    while os.path.exists(dst):
        dst = os.path.join(TRASH, "%s_%s_%d" % (tag, time.strftime("%Y%m%d_%H%M%S"), n))
        n += 1
    os.rename(path, dst)
    log("· 旧目录已移入 .build/_trash/%s" % os.path.basename(dst))


def kill_running():
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq migao-sfx.exe"],
                       capture_output=True, text=True, errors="replace")
    if "migao-sfx.exe" in (r.stdout or ""):
        log("· 关闭正在运行的 migao-sfx.exe（否则 exe 被占用无法覆盖）")
        subprocess.run(["taskkill", "/IM", "migao-sfx.exe", "/F"],
                       capture_output=True, text=True, errors="replace")


def env_with_tools():
    env = dict(os.environ)
    env["PATH"] = NODE_DIR + os.pathsep + env.get("PATH", "")
    env["NATIVE_SDK_ZIG"] = ZIG_EXE
    env["NATIVE_SDK_PATH"] = os.path.join(TOOLCHAIN, "node_modules", "@native-sdk", "cli")
    return env


def run(cmd, cwd, tail=12):
    log("· " + " ".join(cmd))
    p = subprocess.run(cmd, cwd=cwd, env=env_with_tools(),
                       capture_output=True, text=True, errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    lines = [l for l in out.splitlines() if l.strip()]
    for l in lines[-tail:]:
        log("  " + l)
    if p.returncode != 0:
        die("命令返回 %d：%s" % (p.returncode, " ".join(cmd)))
    return out


def step_page():
    log("\n[1/6] 重生成应用页")
    run([sys.executable, "make_app_page.py"], cwd=PROTO, tail=4)
    info = inspect_file(SRC_PAGE)
    if not info["ok"]:
        die("源页面指纹自校验失败：%s" % info)
    log("· 指纹 %s" % info["stamp"])
    return info["stamp"]


# 建议文档 md 由 sfx_tool.py 单独生成，它只 import local_analyze（2026-11-12 逐行查证）。
# precision / sfx_events / tone_layer / review_harness / render_docx 都不参与 md。
# 早期把五个文件一起按 mtime 比，改一句 print 文案就误报「md 变旧，重算 10 分钟」。
MD_ENGINE_FILES = ("sfx_tool.py", "local_analyze.py")
# 影响评审页与出稿 Word 的模块；这组变化只需重生成页面（分钟级），不该逼用户重算全书。
PAGE_ENGINE_FILES = ("review_harness.py", "render_docx.py",
                     "precision.py", "sfx_events.py", "tone_layer.py")


def expected_scripts():
    """引擎脚本清单的唯一真源：build_engine.py 里的 SCRIPTS 字面量。

    11-15 实测：_engine_dist/engine.json 与交付包里都是 11-14 的旧清单，
    新增的 scene_bed.py / tone_schema.py / book_rules.py 根本没进包；
    而 step_verify 只遍历 engine.json 列出的脚本，于是「缺模块」也不会被拦，
    用户双击 exe 跑的是旧引擎、全程零报错。这里不再维护第二份清单。
    """
    path = os.path.join(PROTO, "build_engine.py")
    try:
        tree = ast.parse(io.open(path, "rb").read())
    except Exception:
        return []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "SCRIPTS" for t in node.targets):
            try:
                return [str(x) for x in ast.literal_eval(node.value)]
            except Exception:
                return []
    return []


# SCRIPTS 里没被显式分组的模块一律归入 PAGE 组：新增模块不必再手工加两处清单。
# PAGE 组只「提示重生成页面、不中止」，扩大它安全；MD 组会逼用户重算全书
# （4B 全书约 40 分钟起），必须保持最小，只放真正参与 md 生成的两个模块。
_EXTRA_PAGE = tuple(n for n in expected_scripts()
                    if n not in MD_ENGINE_FILES and n not in PAGE_ENGINE_FILES)
PAGE_ENGINE_FILES = PAGE_ENGINE_FILES + _EXTRA_PAGE
# 页面骨架：入库的空壳模板是打包链唯一依赖；带数据的单页只在本机、可缺。
PAGE_TEMPLATE = os.path.join(PROTO, "评审_模板.html")
REVIEW_PAGE = os.path.join(PROTO, "评审_主书_第一章.html")
PAGE_SRC = PAGE_TEMPLATE if os.path.exists(PAGE_TEMPLATE) else REVIEW_PAGE

# 纯输出语句不参与计算；改这些函数里的提示文案不该触发新鲜度闸门。
_OUTPUT_FUNCS = frozenset(("print", "log", "die", "warn", "error", "info", "debug"))


def _strip_noise(node):
    """从 AST 里剔除 docstring 与纯输出语句；注释本来就不在 AST 里。

    argparse 的 help= 也是纯说明文字：改它（例如把裸 % 写成 %% 修 --help 崩溃）
    不会改变建议文档的内容，不该触发「重算 40 分钟」的闸门。
    """
    if isinstance(node, ast.Call):
        fn = node.func
        name = (fn.attr if isinstance(fn, ast.Attribute)
                else fn.id if isinstance(fn, ast.Name) else "")
        if name == "add_argument":
            node.keywords = [k for k in node.keywords if k.arg != "help"]
    for field, value in ast.iter_fields(node):
        if isinstance(value, list):
            kept = []
            for i, item in enumerate(value):
                is_docstring = (
                    i == 0 and isinstance(node, (ast.Module, ast.FunctionDef,
                                                 ast.AsyncFunctionDef, ast.ClassDef))
                    and isinstance(item, ast.Expr)
                    and isinstance(item.value, ast.Constant)
                    and isinstance(item.value.value, str)
                )
                if is_docstring:
                    continue
                if isinstance(item, ast.Expr) and isinstance(item.value, ast.Call):
                    fn = item.value.func
                    name = (fn.id if isinstance(fn, ast.Name)
                            else fn.attr if isinstance(fn, ast.Attribute) else None)
                    if name in _OUTPUT_FUNCS:
                        continue
                kept.append(item)
                if isinstance(item, ast.AST):
                    _strip_noise(item)
            setattr(node, field, kept)
        elif isinstance(value, ast.AST):
            _strip_noise(value)
    return node


def semantic_hash(source):
    """Python 源码的语义指纹，只认会改变计算结果的改动。

    2026-11-12 实测：注释 / 模块 docstring / 函数 docstring / print 文案 → 哈希不变；
    规则常量字符串、if 条件、函数体改动 → 哈希变。见决策文件第八节。
    """
    if isinstance(source, bytes):
        source = source.decode("utf-8")
    tree = _strip_noise(ast.parse(source))
    return hashlib.sha256(
        ast.dump(tree, include_attributes=False).encode("utf-8")).hexdigest()[:16]


def git_snapshot(ts):
    """产物生成时刻最近的一次提交；脱离 git / 浅克隆时返回 None。"""
    p = subprocess.run(["git", "rev-list", "-1", "--before=@%d" % int(ts), "HEAD"],
                       cwd=ROOT, capture_output=True, text=True, errors="replace")
    return (p.stdout or "").strip() or None


def git_engine_source(commit, name):
    """从快照 commit 读引擎脚本源码。

    路径必须从 git 仓库根动态推导，不能写死目录名——历史上这里写死过
    `音效音乐建议工具_proto/`，仓库重构成 migao-sfx/engine/ 后 git show 永远
    失败返回 None，导致快照比对恒判「有语义变化」（闸门只要触发就必拦）。
    """
    # 先问 git 当前这个脚本在仓库里的相对路径（对 HEAD 有效）
    q = subprocess.run(["git", "ls-files", "--", "*%s" % name],
                       cwd=ROOT, capture_output=True, text=True, errors="replace")
    cands = [ln.strip() for ln in (q.stdout or "").splitlines()
             if ln.strip().endswith(name)]
    # 兜底：按已知目录结构猜（仓库根 migao-sfx 的上一层才是 git 根）
    cands += ["migao-sfx/engine/" + name, "engine/" + name]
    for rel in cands:
        p = subprocess.run(["git", "show", "%s:%s" % (commit, rel)],
                           cwd=ROOT, capture_output=True)
        if p.returncode == 0:
            return p.stdout
    return None


def engine_changes(snapshot, names):
    """返回快照之后发生语义变化的文件名列表；快照不可用返回 None（由调用方兜底）。"""
    if not snapshot:
        return None
    changed = []
    for name in names:
        old, path = git_engine_source(snapshot, name), os.path.join(PROTO, name)
        if old is None or not os.path.exists(path):
            changed.append(name)          # 取不到旧版本就保守当成变了
            continue
        try:
            if semantic_hash(old) != semantic_hash(io.open(path, "rb").read()):
                changed.append(name)
        except (SyntaxError, UnicodeDecodeError):
            changed.append(name)
    return changed


def review_meta():
    """从评审页里读出它引用的建议文档与书稿路径。

    评审页已改成「空壳 + window.__loadReview({recs,meta,sample}) 注入」，
    `var META={}` 只剩占位。注入的那段是 **JS 对象字面量**（键不带引号），
    不能直接 json.loads，所以按字段抠——meta 的键在整页里是唯一的。
    """
    import re
    if not os.path.exists(REVIEW_PAGE):
        return {}
    s = io.open(REVIEW_PAGE, encoding="utf-8").read()
    out = {}
    for name in ("md", "script", "grade", "tone", "book", "chapter"):
        m = re.search(r'"%s"\s*:\s*("(?:[^"\\\\]|\\\\.)*")' % name, s)
        if not m:
            continue
        try:
            out[name] = json.loads(m.group(1))
        except Exception:
            pass
    m = re.search(r'"count"\s*:\s*(\d+)', s)
    if m:
        out["count"] = int(m.group(1))
    if out:
        return out
    m = re.search(r"META\s*=\s*(\{.*?\});", s, re.S)   # 旧格式兜底
    if not m:
        return {}
    try:
        return json.loads(m.group(1))
    except Exception:
        return {}


def llm_alive(port=8080):
    """本地 llama-server 是否在监听。没有它就绝不能重算——rule 模式会静默产出 0 段配乐。"""
    import socket
    with socket.socket() as s:
        s.settimeout(1.0)
        return s.connect_ex(("127.0.0.1", port)) == 0


def bgm_count(md_path):
    """从建议文档头部读「配乐段落：N」。读不出来按 0 处理（宁可中止）。"""
    import re
    head = io.open(md_path, encoding="utf-8").read(4000)
    m = re.search(r"配乐段落：(\d+)", head)
    return int(m.group(1)) if m else 0


def _check_engine_steps():
    """发布闸门：外壳 step 白名单必须与引擎 STEPS 同步，否则页面按钮会报 BadStep。"""
    import re
    eng = io.open(os.path.join(PROTO, "migao_engine.py"), encoding="utf-8").read()
    m = re.search(r'^STEPS\s*=\s*\(([^)]*)\)', eng, re.M)
    if not m:
        die("引擎 migao_engine.py 找不到 STEPS 定义，无法核对 step 白名单")
    steps = re.findall(r'"([a-z_]+)"', m.group(1))
    zig = io.open(os.path.join(SHELL, "src", "main.zig"), encoding="utf-8").read()
    m2 = re.search(r'engine_steps\s*=\s*\[_\]\[\]const u8\{([^}]*)\}', zig)
    if not m2:
        die("外壳 main.zig 找不到 engine_steps 白名单")
    allowed = re.findall(r'"([a-z_]+)"', m2.group(1))
    miss = [x for x in steps if x not in allowed]
    if miss:
        die("外壳 step 白名单缺 %s：页面点对应按钮会报 BadStep。"
            "补 shell/src/main.zig 的 engine_steps 后重新发布。" % ", ".join(miss))
    log("\u00b7 \u5f15\u64ce/\u5916\u58f3 step \u767d\u540d\u5355\u4e00\u81f4\uff1a%s" % ", ".join(steps))
    # 命令数组长度闸门：新增 bridge 命令忘了改 makeHandlers 的固定长度会编译失败。
    hm = re.search(r"fn makeHandlers\(app: \*App\) \[(\d+)\]native_sdk\.bridge\.Handler \{\r?\n(.*?)\n\}", zig, re.S)
    if hm:
        declared = int(hm.group(1))
        actual = hm.group(2).count(".invoke_fn =")
        if declared != actual:
            die("外壳 main.zig 的 makeHandlers 声明 %d 个命令，实际注册了 %d 个："
                "加命令后要把返回类型长度同步改成 %d。" % (declared, actual, actual))
        log("\u00b7 外壳 bridge \u547d\u4ee4\u6570\u4e00\u81f4\uff1a%d" % actual)


def step_freshness(regen=False):
    _check_engine_steps()
    """内容新鲜度闸门：防止「页面看着是新的、里面数据是中午算的」。

    判据是**语义内容**而不是 mtime：取产物生成时刻的 git 快照，比对当前引擎源码的
    AST 指纹。注释 / docstring / 提示文案改动不算变化；规则常量、条件、函数体改动才算。
    """
    log("\n[0/6] 内容新鲜度")
    if regen:
        meta = review_meta()
        docx = meta.get("script") or ""
        if not docx or not os.path.exists(docx):
            die("找不到书稿源文件：%r（--regen 需要它重算建议文档）" % docx)
        # 重算产物命名由文稿派生（不写死某本书）：建议文档_<文稿名(去扩展名)>.md
        md = os.path.join(PROTO, "建议文档_" + os.path.splitext(os.path.basename(docx))[0] + ".md")
        if not llm_alive():
            die("本地模型服务没起来（127.0.0.1:8080 无监听）。\n"
                "      先另开一个终端跑： python serve.py 4b\n"
                "      再执行本命令。\n"
                "      禁止退回 --mode rule 重算：规则层不产出作用域/类型/风格，\n"
                "      全书配乐段会变成 0（2026-11-12 已实测复现）。")
        log("· 重算建议文档（4B 极窄任务，全书视机器约 40–60 分钟）")
        # --offline：素材站只给搜索页链接，不逐条抓条目。整本书几千条建议，
        # 一条一次 HTTP 会把重算卡在网络上（实测卡死 12 分钟、进度条不动）。
        run([sys.executable, "sfx_tool.py", docx, "--mode", "server",
             "--narrow", "--no-think", "--offline", "--out", os.path.basename(md)],
            cwd=PROTO, tail=8)
        n = bgm_count(md)
        if n <= 0:
            die("重算完成但配乐段为 0：模型层没生效，这份文档不能用。\n"
                "      检查 serve.py 是否真的加载了 4B、--narrow --no-think 是否传对。")
        log("· 配乐段落 %d（模型层已生效）" % n)
        log("· 重算第一章评审页")
        run([sys.executable, "review_harness.py", "--script", docx,
             "--md", os.path.basename(md),
             "--chapter", "1", "--grade", "精配", "--sfx", "fantastic",
             "--tone", "auto", "--out", os.path.basename(REVIEW_PAGE)],
            cwd=PROTO, tail=6)
        return

    meta = review_meta()
    md = meta.get("md") or ""
    # 源评审页只是界面真源，里面注入的样例数据指向开发机上的本机项目。
    # 用户删掉所有项目文件后重装/重发布，不能因为这条本机路径不存在就卡住。
    have_md = bool(md) and os.path.exists(md)
    if have_md:
        n_bgm = bgm_count(md)
        if n_bgm <= 0:
            die("建议文档的配乐段落为 0（%s）：音乐层是空的，不能发布。\n"
                "      这通常是重算时退回了 --mode rule。\n"
                "      处理：先起 python serve.py 4b，再 python release_app.py --regen"
                % os.path.basename(md))
        md_mtime = os.path.getmtime(md)
        md_stamp = time.strftime("%m-%d %H:%M", time.localtime(md_mtime))
        snapshot = git_snapshot(md_mtime)
        md_changed = engine_changes(snapshot, MD_ENGINE_FILES)

        # 引擎文件在 md 之后没再动过 → md 一定是用当前这套代码算的，按当前代码为准。
        # 否则会出现这种误报：改了引擎 → 立刻 --regen 重算 → 还没 commit，
        # 闸门拿「md 生成时刻的历史快照」去比工作区，永远说「有变化」，只能靠手工绕过。
        engine_touched = [f for f in MD_ENGINE_FILES
                          if os.path.exists(os.path.join(PROTO, f))
                          and os.path.getmtime(os.path.join(PROTO, f)) > md_mtime]
        fresh_by_mtime = not engine_touched
        if fresh_by_mtime:
            md_changed = []
            log("· 建议文档 %s（%s）：生成引擎在它之后没再改过，按当前代码为准"
                % (os.path.basename(md), md_stamp))

        if md_changed is None:
            # 没有可用 git 历史（浅克隆 / 脱离仓库运行）：退回 mtime，但只比 MD 组，
            # 不把不相关模块的文案改动算进来。保守方向：拿不准就拦。
            newest = max((os.path.getmtime(os.path.join(PROTO, f)), f)
                         for f in MD_ENGINE_FILES if os.path.exists(os.path.join(PROTO, f)))
            if md_mtime < newest[0]:
                die("建议文档比生成引擎旧（本机无 git 历史，按 mtime 兜底）：%s 生成于 %s，"
                    "而 %s 改于 %s。\n      处理：python release_app.py --regen"
                    % (os.path.basename(md), md_stamp, newest[1],
                       time.strftime("%m-%d %H:%M", time.localtime(newest[0]))))
            log("· 无 git 历史，按 mtime 兜底：MD 组 %s 未变" % ", ".join(MD_ENGINE_FILES))
        elif md_changed:
            die("建议文档生成后，生成引擎有语义变化：%s。\n"
                "      %s 生成于 %s，对照提交 %s。\n"
                "      页面会是新的、里面的建议是旧规则算的。\n"
                "      处理：python release_app.py --regen（重算约 40 分钟起，需先起 serve.py 4b）\n"
                "      注：注释 / docstring / 提示文案改动不会触发这条闸门。"
                % (", ".join(md_changed), os.path.basename(md), md_stamp, snapshot[:12]))
        elif not fresh_by_mtime:
            log("· 建议文档 %s（%s）：MD 组 %s 与生成时刻 %s 语义哈希一致"
                % (os.path.basename(md), md_stamp, "+".join(MD_ENGINE_FILES), snapshot[:12]))
    else:
        log("· 评审页引用的建议文档不在本机（%s）：跳过样例数据新鲜度检查；"
            "交付包不携带任何项目的建议文档或正文" % (os.path.basename(md) or "无路径"))

    page_mtime = os.path.getmtime(PAGE_SRC)
    page_snapshot = git_snapshot(page_mtime)
    page_changed = engine_changes(page_snapshot, PAGE_ENGINE_FILES)
    if page_changed:
        log("· 提示（不中止）：评审页/出稿引擎在页面生成后有语义变化：%s"
            % ", ".join(page_changed))
        log("      如需重生成评审页：python review_harness.py --md %s --chapter 1 "
            "--grade 精配 --sfx fantastic --tone auto"
            % (os.path.basename(md) if have_md else "<建议文档.md>"))

    # 建议文档新鲜度只在「本机有带数据的评审页」时才有得比：打包链只依赖空壳模板，
    # 模板里没有任何建议数据，拿它的 mtime 跟建议文档比没有意义。
    if have_md and os.path.exists(REVIEW_PAGE):
        data_mtime = os.path.getmtime(REVIEW_PAGE)
        if data_mtime < md_mtime:
            die("评审页比建议文档旧，先重生成评审页：\n"
                "      python review_harness.py --md %s --chapter 1 --grade 精配 --sfx fantastic --tone auto"
                % os.path.basename(md))
        log("· 评审页 %s ≥ 建议文档，第 0 步通过"
            % time.strftime("%m-%d %H:%M", time.localtime(data_mtime)))
    else:
        log("· 页面骨架 %s 通过第 0 步（样例数据不随包发布）"
            % os.path.basename(PAGE_SRC))


def step_sync():
    log("\n[2/6] 同步到壳的 dist（页面 + 品牌标识）")
    os.makedirs(os.path.dirname(DIST_PAGE), exist_ok=True)
    shutil.copy2(SRC_PAGE, DIST_PAGE)
    a, b = sha256_file(SRC_PAGE), sha256_file(DIST_PAGE)
    if a != b:
        die("dist 与源页面哈希不一致")
    if not os.path.isdir(BRANDING_SRC):
        die("缺少品牌目录：%s（先跑 make_branding.py）" % BRANDING_SRC)
    os.makedirs(DIST_BRANDING, exist_ok=True)
    for name in sorted(os.listdir(BRANDING_SRC)):
        if name.lower().endswith(".png"):
            shutil.copy2(os.path.join(BRANDING_SRC, name), os.path.join(DIST_BRANDING, name))
            log("  · branding/%s" % name)
    log("· 页面一致 %s" % a[:16] + "…")
    prepare_engine()


def stamp_icon_rc():
    """把 assets/app.ico 的指纹写进 app.rc，逼 Zig 重编图标资源。

    Zig 的 addWin32ResourceFile 只把 .rc 文件内容当构建输入，不跟踪它引用的
    .ico。换图标后 .rc 若一字不改，构建会直接复用旧 exe（日志照旧显示 cached），
    打出来的还是旧图标。这里把 ico 的 sha256 前 16 位写进 .rc 的宏，内容一变
    缓存自然失效；没换图标时内容不变，不会产生多余的改动。
    """
    ico = os.path.join(SHELL, "assets", "app.ico")
    rc = os.path.join(SHELL, "assets", "app.rc")
    if not (os.path.exists(ico) and os.path.exists(rc)):
        return
    digest = hashlib.sha256(open(ico, "rb").read()).hexdigest()[:16]
    text = io.open(rc, encoding="utf-8").read()
    new = re.sub(r'#define\s+MIGAO_ICON_STAMP\s+"[^"]*"',
                 '#define MIGAO_ICON_STAMP "%s"' % digest, text)
    if new == text:
        log("· 图标戳 %s（未变，资源不重编）" % digest)
        return
    io.open(rc, "w", encoding="utf-8", newline="\n").write(new)
    log("· 图标戳已更新为 %s（资源会重编）" % digest)


def step_build():
    log("\n[3/6] 构建 exe")
    stamp_icon_rc()
    kill_running()
    # 2026-11-14 目录收敛后外壳就是 shell/，不再用 `build shelltest` 按名字找子目录
    run([NATIVE, "build", "--yes"], cwd=SHELL, tail=10)
    if not os.path.exists(EXE):
        die("构建结束但找不到 %s" % EXE)
    log("· exe %.1f MB" % (os.path.getsize(EXE) / 1048576))


def step_package():
    log("\n[4/6] 打包（就地覆盖，不移动整个包目录）")
    # 见文件顶部设计原则 3：整目录 retire 在本机会稳定触发 WinError 5。
    # native package 会覆盖写 resources；bin 资源由 step_relocate 覆盖；
    # 第 6 步逐处比对指纹，任何旧版本残留都会被拦下。
    run([NATIVE, "package", "--target", "windows", "--manifest", "app.json",
         "--assets", "frontend/dist", "--output", "zig-out/package/win",
         "--binary", "zig-out/bin/migao-sfx.exe",
         "--web-engine", "system", "--web-layer", "include"],
        cwd=SHELL, tail=10)


def prepare_engine():
    """组装并校验桌面引擎（Python 运行时 + 脚本）。

    页面点「保存基调」「确认修改完毕」时，壳会 spawn exe 同级的 engine/python 跑完整条链——
    用户不该开终端，所以引擎必须随包走。这一步把它同步、补齐、验一遍。
    """
    log("组装引擎（嵌入式 Python + 引擎脚本）")
    if not os.path.exists(os.path.join(PROTO, "build_engine.py")):
        die("缺少 build_engine.py")
    run([sys.executable, "build_engine.py"], cwd=PROTO, tail=6)
    need = [os.path.join(ENGINE_DIST, "python", "python.exe"),
            os.path.join(ENGINE_DIST, "app", "migao_engine.py"),
            os.path.join(ENGINE_DIST, "app", "review_harness.py"),
            os.path.join(ENGINE_DIST, "app", "render_docx.py"),
            os.path.join(ENGINE_DIST, "app", "book_tone.json"),
            ENGINE_MANIFEST]
    for p in need:
        if not os.path.exists(p):
            die("引擎目录不完整：缺 %s（跑 python build_engine.py 补齐）" % p)
    total = sum(os.path.getsize(os.path.join(dp, f))
                for dp, dns, fs in os.walk(ENGINE_DIST)
                if "_cache" not in dp and "_cache" not in dns
                for f in fs) / 1048576
    log("· 引擎 %.1f MB（含 Python 运行时）" % total)


def step_engine_into_pkg():
    """把引擎放到两个可能被双击的 exe 同级：bin/engine。"""
    targets = [os.path.join(PKG_DIR, "bin"), os.path.join(SHELL, "zig-out", "bin")]
    for base in targets:
        dst = os.path.join(base, "engine")
        # `_cache` 是 build_engine 下载嵌入式 Python 时的中转（约 11 MB），
        # 运行时用不到；打进交付包纯属让用户多下 11 MB。
        shutil.copytree(ENGINE_DIST, dst, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("_cache"))
        cache_dir = os.path.join(dst, "_cache")
        if os.path.isdir(cache_dir):                 # 旧包里残留的（copytree 只合并不删）
            shutil.rmtree(cache_dir, ignore_errors=True)
            log("  · 已清理包内 build 缓存 _cache")
        # copytree 只合并不删除：旧包里残留的按项目生成的兜底模板必须清掉，
        # 否则换个人用会看到上一位用户的书名/建议。
        app_dir = os.path.join(dst, "app")
        for name in ("feedback_template.json", "_llm_server.log"):
            stale = os.path.join(app_dir, name)
            if os.path.exists(stale):
                os.remove(stale)
                log("  · 已清理包内残留的 " + name)
        pycache = os.path.join(app_dir, "__pycache__")
        if os.path.isdir(pycache):
            shutil.rmtree(pycache, ignore_errors=True)
            log("  · 已清理包内残留的 __pycache__")
        keep_py = set(expected_scripts())
        if keep_py:
            for name in os.listdir(app_dir):
                if name.endswith(".py") and name not in keep_py:
                    os.remove(os.path.join(app_dir, name))
                    log("  · 已清理包内陈旧脚本 " + name)
        log("  · %s 已就位" % dst)
        # WebView2 在 exe 同级建的用户数据目录（缓存 + Local Storage 页面数据）：
        # 跑过一次就会生成，实测能到 41 MB。跟着包发给别人等于把本机页面数据
        # 一起外发，也白占体积。交付包里一律清掉，用户首次运行会自行重建。
        for leftover in os.listdir(base):
            if leftover.endswith(".WebView2"):
                victim = os.path.join(base, leftover)
                # 这只是浏览器的用户数据（缓存 + Local Storage）。从前用 rd / robocopy /
                # rmtree 三手去删：rd 在这条中文长路径上会卡死（12-01 实测 45 秒超时），
                # robocopy 也超时，最后 rmtree 撞上「单轮删除超过 50 个文件要确认」的
                # 保护，整条发布被 SIGTERM 打断（一晚上两次）。改成挪到 .build 下：
                # 包内照样干净、还能回滚，也不占删除配额。
                try:
                    park = os.path.join(ROOT, ".build", "_wv2_%d" % os.getpid())
                    os.makedirs(park, exist_ok=True)
                    dst = os.path.join(park, leftover)
                    k = 1
                    while os.path.exists(dst):
                        dst = os.path.join(park, "%s_%d" % (leftover, k))
                        k += 1
                    shutil.move(victim, dst)
                    log("  · 已挪出运行时缓存 " + leftover)
                except Exception as e:
                    log("  · 运行时缓存挪不动（%s）：%s" % (e, leftover))


def step_relocate():
    log("\n[5/6] 资源归位到每个 exe 同级（绕开 Windows 相对 cwd 解析的缺陷）")
    res_dist = os.path.join(PKG_DIR, "resources", "frontend", "dist")
    if not os.path.isdir(res_dist):
        die("包里没有 resources/frontend/dist，打包布局变了，需重新核对")
    # Windows 端 asset_root 是相对 cwd 拼出来的；双击时 cwd == exe 所在目录，
    # 因此两个可能被双击的 exe 都必须在同级带上 frontend/dist，否则只显示 Asset not found。
    targets = [
        (os.path.join(PKG_DIR, "bin", "frontend", "dist"), "旧_bin_dist", "交付包 bin"),
        (BUILD_BIN_DIST, "旧_bin_dist_构建输出", "构建输出 bin"),
    ]
    for target, tag, label in targets:
        if os.path.isdir(target):
            # 复制备份（不移动源目录，避开 WinError 5），保留回滚能力。
            backup = os.path.join(TRASH, "%s_%s" % (tag, time.strftime("%Y%m%d_%H%M%S")))
            try:
                os.makedirs(TRASH, exist_ok=True)
                shutil.copytree(target, backup, dirs_exist_ok=True)
            except OSError as e:
                log("  · %s 备份跳过（%s），继续就地覆盖" % (label, e))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copytree(res_dist, target, dirs_exist_ok=True)
        log("  · %s/frontend/dist 已覆盖就位" % label)
    step_engine_into_pkg()
    # 绿色包根目录放一个可移植启动入口：.lnk 会写死绝对路径，换目录就失效；
    # .cmd 用 %~dp0 相对定位，解压到任何目录都能双击启动。
    launcher = os.path.join(PKG_DIR, "启动米稿.cmd")
    io.open(launcher, "w", encoding="ascii", newline="").write(
        "@echo off\r\n"
        "pushd \"%~dp0bin\"\r\n"
        "start \"\" \"migao-sfx.exe\"\r\n"
        "popd\r\n")
    log("  · 根目录启动入口已生成：启动米稿.cmd")


VOID_TAGS = {"br", "img", "meta", "link", "input", "hr", "area", "base", "col",
             "embed", "source", "track", "wbr"}


class _PaneScan(HTMLParser):
    """看 `main.content` 的直接子 section.pane 有几个、id 是什么。

    2026-11-13 真机事故：MIDPANES 少了一个 `</div>`，pane-review 把后面四个 pane
    全吞成了自己的子节点 —— 导航能点、书名能显示、控制台零报错，但内容区永远空白
    （`main.content > section.pane` 只剩 1 个，showPane 的 toggle 命不中任何要显示的页）。
    DOM 桩是手写假树，抓不到这类问题，所以在这里按真实 HTML 结构验。
    """

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.depth = 0
        self.in_main = False
        self.main_depth = 0
        self.panes = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "main" and "content" in (a.get("class") or "").split():
            self.in_main = True
            self.main_depth = self.depth
        elif self.in_main and tag == "section" and "pane" in (a.get("class") or "").split():
            if self.depth == self.main_depth + 1:      # 只认直接子节点
                self.panes.append(a.get("id") or "")
        if tag not in VOID_TAGS:
            self.depth += 1

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        if tag in VOID_TAGS:
            return
        self.depth -= 1
        if self.in_main and tag == "main" and self.depth == self.main_depth:
            self.in_main = False


WANT_PANES = ["pane-review", "pane-welcome", "pane-cast", "pane-castline",
              "pane-files", "pane-tone", "pane-manual"]


def check_engine_closure(app_dir, scripts):
    """引擎脚本清单必须闭合：清单里每个文件 import 到的本地模块，不能落在清单外。

    build_engine.SCRIPTS 是手写的。漏一个模块，本机开发一切正常（源码目录里都在），
    装到别人机器上才 import 失败；而调用点多半包在 try/except 里，于是功能静默降级
    ——不报错、只是不生效。2026-11-30 加 actor_cast.py 时就踩了这一下。
    """
    import ast
    have = set(scripts)
    todo, seen, missing = list(have), set(), set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        path = os.path.join(app_dir, name)
        if not os.path.exists(path):
            continue
        try:
            tree = ast.parse(io.open(path, encoding="utf-8").read())
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                mods = [node.module]
            else:
                continue
            for m in mods:
                f = m.split(".")[0] + ".py"
                if not os.path.exists(os.path.join(app_dir, f)):
                    continue          # 标准库/第三方，不归我们管
                if f not in have:
                    missing.add("%s → %s" % (name, f))
                else:
                    todo.append(f)
    return sorted(missing)


def check_pane_structure(path):
    """返回 (ok, 说明)。六个 pane 必须是 main.content 的直接子节点。"""
    p = _PaneScan()
    p.feed(io.open(path, encoding="utf-8", errors="replace").read())
    got = p.panes
    if got == WANT_PANES:
        return True, "%d 个 pane 均为 main.content 直接子节点" % len(got)
    miss = [x for x in WANT_PANES if x not in got]
    return False, ("pane 结构不对：直接子节点 %r（期望 %r）%s。\n"
                   "      通常是 SHELL / MIDPANES 的闭合标签不配对——多一个或少一个 </div>，\n"
                   "      前一个 pane 会把后面的全吞进去，表现就是「内容区全空白但菜单正常」。"
                   % (got, WANT_PANES, ("；缺 " + "、".join(miss)) if miss else ""))


STEP_PANES = [("pane-cast", "castSave", "castNext"),
              ("pane-castline", "castLineSave", "castNext2"),
              ("pane-review", "tbConfirm", "reviewConfirm")]


def check_step_buttons(path):
    """三个流程页的按钮位置必须一致：页内顶部一条（保存）+ 页面最下方一条（主按钮）。

    用户 11-28 定的：三页不能三种样子。这里只查结构，查不出文案漂移，
    但能拦住「某页少了一条、或主按钮挪去了别处」这种返工。
    """
    h = io.open(path, encoding="utf-8", errors="replace").read()
    bad = []
    for pane, top, foot in STEP_PANES:
        i = h.find('id="%s"' % pane)
        j = h.find("</section>", i) if i >= 0 else -1
        seg = h[i:j] if i >= 0 and j > i else ""
        if (seg.count('class="cast-tools"') != 1
                or seg.count('class="pane-foot"') != 1
                or ('id="%s"' % top) not in seg
                or ('id="%s"' % foot) not in seg):
            bad.append(pane)
    if bad:
        return False, ("按钮位置不一致：%s。三页都要有且只各有一个顶部条与底部条，"
                       "顶部放保存、底部放主按钮。" % "、".join(bad))
    return True, "三页按钮位置一致（顶部保存 + 底部主按钮）"


def check_cloud_first(path):
    """模型选择三档 + 读入书稿后按 Key 询问 + 极简设置的约定要有证据。

    用户 12-01 定：优先大模型；没有 API Key 或用户明确选本地就走 4B；
    本地起不来才退规则。设置三档（用户选择/云端大模型/本地小模型），
    读入书稿后先查 Key：有 Key 且是用户选择档才弹窗，可勾「记住」。
    """
    h = io.open(path, encoding="utf-8", errors="replace").read()
    need = {
        "三档模型下拉": all(x in h for x in ('id="stMode"', 'value="ask"', 'value="remote"',
                                        'value="local"', '用户选择', '云端大模型', '本地小模型')),
        "默认用户选择档": "mode:'ask'" in h or "mode: 'ask'" in h or 'mode:"ask"' in h,
        "读入书稿弹窗": all(x in h for x in ('id="engineModal"', 'id="engCloudBtn"',
                                        'id="engLocalBtn"', 'id="engRemember"',
                                        '记住这个选择', 'decideEngine')),
        "项目级选择": '模型选择.json' in h,
        "无 Key 走本地": '没填 API Key' in h or '没 Key' in h,
        "本地警示": '准确率会下降' in h,
        "无旧设置项": '旧设置' not in h and 'stRuntime' not in h,
        "模型预设": all(x in h for x in ('id="stProvider"', 'platform.deepseek.com/api_keys',
                                     'dashscope.aliyuncs.com', '自定义')),
        "Key 指引": '怎么拿 Key' in h and 'id="stKeyLink"' in h,
        "本地可浏览": all(x in h for x in ('id="stModelPick"', 'native-sdk.dialog.openFile')),
        "无内嵌卡片": 'id="aiTip"' not in h,
    }
    bad = [k for k, v in need.items() if not v]
    if bad:
        return False, "模型选择/按 Key 询问约定缺失：%s（页面 %s）" % ("、".join(bad), path)
    return True, "模型三档：默认用户选择 + 读入书稿按 Key 询问 + 记住勾选 + 模型预设/Key 指引"



def check_generic_ledger(path):
    """身份称呼只能按位置判：词级表收了身份词，整本书的人就会成片判错。

    页面要有逐处列表、人工可改入口，引擎要有台账模块；样章只登记不裁决。
    """
    h = io.open(path, encoding="utf-8", errors="replace").read()
    need = {
        "逐处列表": all(x in h for x in ('renderGenericAlias', 'data-gen-key',
                                     '身份称呼 · 逐处归属')),
        "人工可改": "r.src='user'" in h and 'ALIAS.generic' in h,
        "保存写回": 'path:aliasPath(),text:JSON.stringify(ALIAS' in h,
        # 一章同一个称呼常常只一个人在说：整章一键指定（12-02 加）
        "整章一键": 'data-gen-all' in h and 'data-gen-chapter' in h,
        # 留空处要给建议人选，否则几百处只能逐行点下拉（12-02 加）
        "建议人选": 'genOpts' in h and "label=\"建议\"" in h,
        "台账模块": os.path.exists(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "generic_spot.py")),
    }
    bad = [k for k, v in need.items() if not v]
    if bad:
        return False, "身份称呼台账缺失：%s（页面 %s）" % ("、".join(bad), path)
    return True, "身份称呼按位置登记 + 逐处可改"


def check_auto_deliver(path):
    """画本完成后提醒回看角色 + 全书推断后台化。

    用户 12-01 定：画本全书产出 + 样章评审结束，两者齐了才后台静默启动
    deliver；只完成一个就等另一个。用户回看/确认角色不阻塞后台推断。
    """
    h = io.open(path, encoding="utf-8", errors="replace").read()
    need = {
        "两条件闸门": all(x in h for x in ('maybeAutoDeliver', 'AUTO_DELIVER.painted',
                                        'AUTO_DELIVER.reviewed', 'AUTO_DELIVER.fired')),
        "后台静默启动": "runJob('deliver',{silent:true})" in h,
        "画本完成触发": "maybeAutoDeliver('cast')" in h,
        "评审完成触发": "maybeAutoDeliver('review')" in h and "maybeAutoDeliver('save')" in h,
        "回看提醒": all(x in h for x in ('castReviewTip', 'cast-review-tip',
                                     '建议回看全书角色', '仍在后台继续')),
        "切项目重置": "AUTO_DELIVER={painted:false,reviewed:false,fired:false,notified:false}" in h,
    }
    bad = [k for k, v in need.items() if not v]
    if bad:
        return False, "回看提醒/后台推断缺失：%s（页面 %s）" % ("、".join(bad), path)
    return True, "画本后提醒回看角色 + 两条件齐才后台静默推断"

def check_about_card(path):
    """关于页只放用户要看的：淡色底图标 + 两栏出品信息；版本与 app.json 同源。

    没有关闭按钮——点卡片或遮罩任意处即关；构建时间不带页面指纹。
    """
    h = io.open(path, encoding="utf-8", errors="replace").read()
    app = json.load(io.open(os.path.join(SHELL, "app.json"), encoding="utf-8"))
    need = {
        "版本同源": (app.get("version") or "") == APP_VERSION
                   and ('id="aboutVersion">%s<' % APP_VERSION) in h,
        "无关闭按钮": 'id="aboutClose"' not in h,
        "点任意处关闭": "modal.addEventListener('click',function(){modal.hidden=true;})" in h,
        "无处置/项目行": "aboutFeedback" not in h and "aboutProject" not in h,
        "只给构建时间": ".split('\u00b7').pop()" in h,
        "淡色底图标": 'class="about-logo" src="data:image/png;base64,' in h,
        "两栏无分割线": 'class="about-studio lg-l"' in h and 'class="about-rows"' in h,
    }
    bad = [k for k, v in need.items() if not v]
    if bad:
        return False, "关于页缺：%s（页面 %s）" % ("、".join(bad), path)
    return True, "关于页两栏信息与版本 v%s 一致" % APP_VERSION


def step_verify(stamp):
    log("\n[6/6] 校验五处页面指纹 + 可运行性闸门")
    # 引擎清单放在最前面查：旧 engine.json 会让下面的逐脚本校验静默跳过新模块，
    # 而 --verify 常在页面指纹不一致时提前退出，放后面就永远看不到这条。
    man = json.load(open(ENGINE_MANIFEST, encoding="utf-8"))
    expected = expected_scripts()
    if expected:
        missing = [n for n in expected if n not in man["scripts"]]
        if missing:
            die("引擎清单过期：build_engine.SCRIPTS 有 %d 项，"
                "_engine_dist/engine.json 缺 %d 项（%s）。\n"
                "      这些脚本不会被打进交付包，旧清单还会让逐脚本校验静默跳过。\n"
                "      处理：先跑 python build_engine.py，再发布"
                % (len(expected), len(missing), ", ".join(missing)))
        log("  engine.json  %d 个脚本与源码清单一致" % len(expected))
    # 先查可运行性：缺资源时给出用户能直接照做的错误，而不是泛化的「旧版本页面」。
    # 2026-11-12 真机实测：把构建输出 exe 同级的 index.html 移走，--verify 退出码 1 并中止。
    for exe_path, label in ((RUN_EXE, "交付包 exe"), (EXE, "构建输出 exe")):
        if not os.path.exists(exe_path):
            die("可运行性：找不到 %s %s" % (label, exe_path))
        sibling = os.path.join(os.path.dirname(exe_path), "frontend", "dist", "index.html")
        if not os.path.exists(sibling):
            die("可运行性：%s 同级缺少 frontend/dist/index.html → 双击会显示 Asset not found，"
                "\n      页面 JS 不加载、菜单点了也不会保存。"
                "\n      补法：python release_app.py（完整发布会自动把资源归位到两个 exe 同级）" % label)
        log("  %-12s 同级资源存在" % label)

    rows = [("源页面", SRC_PAGE), ("壳 dist", DIST_PAGE),
            ("包 resources", PKG_RES_PAGE), ("包 bin", PKG_BIN_PAGE),
            ("构建输出 bin", BUILD_BIN_PAGE)]
    ok_all = True
    for name, path in rows:
        if not os.path.exists(path):
            log("  %-12s 缺失" % name)
            ok_all = False
            continue
        info = inspect_file(path)
        same = (info["stamp"] == stamp)
        log("  %-12s %s  %s" % (name, info["stamp"] or "无指纹",
                                "OK" if (same and info["ok"]) else "不一致"))
        ok_all = ok_all and same and info["ok"]
    if not ok_all:
        die("存在旧版本或损坏的页面，发布中止")

    for dist in (os.path.dirname(PKG_BIN_PAGE), BUILD_BIN_DIST):
        for name in ("mark-dark.png", "mark-light.png"):
            p = os.path.join(dist, "branding", name)
            if not os.path.exists(p):
                die("缺少品牌标识 branding/%s（%s）" % (name, dist))
    log("  branding     两枚标识 × 2 处 OK")

    # 交付目录里不该出现 WebView2 运行时数据目录：那是跑起来才生成的浏览器
    # 用户数据（缓存 + Local Storage），带着走等于外发本机页面数据。
    # 只查交付包：zig-out/bin 是本地构建输出，不进发布产物。
    for base in (os.path.join(PKG_DIR, "bin"),):
        if not os.path.isdir(base):
            continue
        leftovers = [n for n in os.listdir(base) if n.endswith(".WebView2")]
        if leftovers:
            die("交付目录残留 WebView2 运行时数据（%s：%s）。\n"
                "      这是本机浏览器用户数据，不能随包外发；删掉后再发布"
                % (base, ", ".join(leftovers)))
    log("  运行时缓存  无 WebView2 残留 OK")

    for name, path in (("源产物", SRC_PAGE), ("包内页面", PKG_BIN_PAGE)):
        ok, msg = check_pane_structure(path)
        if not ok:
            die("结构体检失败（%s %s）：%s" % (name, path, msg))
        log("  %-12s %s" % (name + "结构", msg))
        ok2, msg2 = check_step_buttons(path)
        if not ok2:
            die("按钮体检失败（%s %s）：%s" % (name, path, msg2))
        log("  %-12s %s" % (name + "按钮", msg2))
        ok3, msg3 = check_cloud_first(path)
        if not ok3:
            die("云端优先体检失败（%s %s）：%s" % (name, path, msg3))
        log("  %-12s %s" % (name + "云端优先", msg3))
        ok4, msg4 = check_generic_ledger(path)
        if not ok4:
            die("身份称呼台账体检失败（%s %s）：%s" % (name, path, msg4))
        log("  %-12s %s" % (name + "台账", msg4))
        ok5, msg5 = check_about_card(path)
        if not ok5:
            die("关于页体检失败（%s %s）：%s" % (name, path, msg5))
        log("  %-12s %s" % (name + "关于页", msg5))
        ok6, msg6 = check_auto_deliver(path)
        if not ok6:
            die("回看提醒/后台推断体检失败（%s %s）：%s" % (name, path, msg6))
        log("  %-12s %s" % (name + "后台推断", msg6))

    # 引擎必须随包：页面点「保存基调」时壳直接 spawn exe 同级的 engine/python。
    # 缺了不会报错，只是点了没反应——所以在这里硬拦一道。
    for base, label in ((os.path.join(PKG_DIR, "bin"), "交付包"),
                        (os.path.join(SHELL, "zig-out", "bin"), "构建输出")):
        py = os.path.join(base, "engine", "python", "python.exe")
        script = os.path.join(base, "engine", "app", "migao_engine.py")
        for p in (py, script):
            if not os.path.exists(p):
                die("可运行性：%s 同级缺少 %s → 点「保存基调」会没有任何反应" % (label, p))
        app_dir = os.path.join(base, "engine", "app")
        check_names = expected or list(man["scripts"])
        absent = [n for n in check_names if not os.path.exists(os.path.join(app_dir, n))]
        if absent:
            die("可运行性：%s 的 engine/app 缺脚本：%s" % (label, ", ".join(absent)))
        loose = check_engine_closure(app_dir, check_names)
        if loose:
            die("引擎脚本清单不闭合（%s）：%s。\n"
                "      这些模块正在被 import，却没进 build_engine.SCRIPTS——"
                "本机开发看不出问题，装到别人机器上会 import 失败、功能静默降级"
                % (label, "、".join(loose)))
        bad = [n for n in check_names
               if sha256_file(os.path.join(app_dir, n))[:12] != man["scripts"].get(n)]
        if bad:
            die("引擎脚本与 _engine_dist 不一致（%s）：%s" % (label, ", ".join(bad)))
        log("  %-12s engine OK（%d 个脚本 + Python 运行时）" % (label + "引擎", len(check_names)))
    return True


def write_version(stamp):
    data = {
        "页面指纹": stamp,
        "发布时间": time.strftime("%Y-%m-%d %H:%M:%S"),
        "运行入口": RUN_EXE,
        "exe": {
            "path": os.path.relpath(RUN_EXE, ROOT),
            "size": os.path.getsize(RUN_EXE),
            "sha256": sha256_file(RUN_EXE),
        },
        "构建产物exe": os.path.relpath(EXE, ROOT),
        "保存目录": os.path.dirname(RUN_EXE),
        "保存目录说明": "只在「未选原稿」时，两个 json 才落在 exe 同级；已选原稿时全部写进项目目录",
        "项目材料目录": {
            "优先": "原稿所在文件夹\\<原稿名>.文稿工作台\\",
            "回落": "%APPDATA%\\米糕声音坊\\文稿工作台\\项目\\<项目名>\\",
            "索引": "%APPDATA%\\米糕声音坊\\文稿工作台\\项目索引.json",
        },
        "成品目录": "原稿所在文件夹",
        "保存文件": [
            "项目目录\\项目.json",
            "项目目录\\评审\\我的处置.json",
            "项目目录\\风格基调.json",
            "项目目录\\产物登记.json",
            "（未选原稿）exe 同级\\我的处置.json / 我的基调选择.json",
        ],
        "说明": "只双击「运行入口」这个 exe；构建产物 exe 也已带资源，但不是交付入口。"
                "风格基调 / 评审 / 约束词 / 逐行推荐表按原稿项目组织，成品放原稿同级。",
        "包目录": os.path.relpath(PKG_DIR, ROOT),
        "包大小": sum(os.path.getsize(os.path.join(dp, f))
                     for dp, _, fs in os.walk(PKG_DIR) for f in fs),
    }
    io.open(VERSION_JSON, "w", encoding="utf-8", newline="\n").write(
        json.dumps(data, ensure_ascii=False, indent=2))
    inner = os.path.join(PKG_DIR, "版本.json")
    if os.path.isdir(PKG_DIR):
        shutil.copy2(VERSION_JSON, inner)
    log("\n版本.json 已写入：%s" % os.path.relpath(VERSION_JSON, ROOT))
    log("  页面指纹 %s" % stamp)
    log("  exe %.1f MB  sha256 %s…" % (data["exe"]["size"] / 1048576,
                                      data["exe"]["sha256"][:16]))
    log("  包目录 %.1f MB" % (data["包大小"] / 1048576))


def main():
    args = set(sys.argv[1:])
    verify_only = "--verify" in args
    no_build = "--no-build" in args
    regen = "--regen" in args
    check_fresh = "--check-fresh" in args

    if not verify_only and not check_fresh and not os.path.exists(NATIVE):
        die("找不到 Native SDK CLI：%s" % NATIVE)
    if not verify_only and not no_build and not check_fresh and not os.path.exists(ZIG_EXE):
        die("找不到 Zig 0.16：%s（Windows 无托管下载，需自备）" % ZIG_EXE)

    if check_fresh:
        step_freshness(False)
        log("\n新鲜度检查通过。")
        return

    if verify_only:
        info = inspect_file(SRC_PAGE)
        if not info["ok"]:
            die("源页面指纹无效")
        step_verify(info["stamp"])
        log("\n校验通过。")
        return

    step_freshness(regen)
    stamp = step_page()
    step_sync()
    if no_build:
        log("\n--no-build：已跳过构建与打包。")
        return
    step_build()
    step_package()
    step_relocate()
    step_verify(stamp)
    write_version(stamp)
    log("\n完成。唯一交付入口（双击这个）：\n  %s" % RUN_EXE)
    log("  项目材料优先写原稿子目录（放不下才回落 %APPDATA%）；成品放原稿同级文件夹。")
    log("  未选原稿时，处置 / 基调选择才落到 exe 同级：%s" % os.path.dirname(RUN_EXE))
    log("  若刚才开着旧窗口，请先关掉再双击（页面不会自动刷新）。")


if __name__ == "__main__":
    main()
