#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一步跑完整条链：基础识别 → 样章评审 → 全书成品。

桌面壳（Zig）只负责 spawn 这个脚本，页面轮询状态文件显示进度。
用户全程不需要打开终端，也不需要知道有 Python 这回事。

    python migao_engine.py --step review  --project <项目目录> [--status <状态文件>]
    python migao_engine.py --step deliver --project <项目目录> [--status <状态文件>]
    python migao_engine.py --step analyze --project <项目目录> [--status <状态文件>]

状态文件（JSON，页面每 0.6s 读一次）：
    schema / step / state(running|done|error) / stage / pct / detail
    started_at / updated_at / token / exit / error / result{...}
    log —— 最近若干行输出，页面直接铺在进度条下面
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = "migao.engine/1"
STEPS = ("analyze", "review", "deliver")

# 各步骤在进度条上的区间（0~100）
SPAN = {"analyze": (4, 62), "review": (62, 96), "deliver": (4, 96)}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path, data):
    """原子写：先写 .tmp 再 replace，免得页面读到半截 JSON。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


class Status:
    """状态文件写入器：节流 + 尾部日志。"""

    def __init__(self, path, step, token=""):
        self.path = path
        self.step = step
        self.token = token
        self.started = time.time()
        self.state = "running"
        self.stage = "准备中"
        self.pct = 0
        self.detail = ""
        self.lines = []
        self.error = ""
        self.result = {}
        self.exit = None
        self._last = 0.0
        self._lock = threading.Lock()

    def push(self, line):
        line = (line or "").rstrip()
        if not line:
            return
        self.lines.append(line)
        if len(self.lines) > 14:
            self.lines.pop(0)
        self.detail = line[:200]
        self.flush()

    def flush(self, force=False, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        now = time.time()
        if not force and now - self._last < 0.45:
            return
        self._last = now
        snap = {
            "schema": SCHEMA,
            "step": self.step,
            "state": self.state,
            "stage": self.stage,
            "pct": int(max(0, min(100, self.pct))),
            "detail": self.detail,
            "log": "\n".join(self.lines),
            "started_at": round(self.started, 3),
            "updated_at": round(now, 3),
            "elapsed": round(now - self.started, 1),
            "token": self.token,
            "exit": self.exit,
            "error": self.error,
            "result": self.result,
            "python": sys.version.split()[0],
        }
        with self._lock:
            write_json(self.path, snap)

    def done(self, **result):
        self.pct = 100
        self.state = "done"
        self.exit = 0
        self.result = result
        self.stage = "完成"
        self.flush(force=True)

    def fail(self, msg):
        self.state = "error"
        self.error = str(msg)[:800]
        self.exit = 1
        self.stage = "出错"
        self.flush(force=True)


class EngineError(RuntimeError):
    pass


def run_stage(argv, st, stage, pct_from, pct_to, heartbeat=True):
    """跑一个子进程，输出逐行进状态文件；非 0 退出即抛错。"""
    st.flush(force=True, stage=stage, pct=pct_from, detail="")
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    child = subprocess.Popen(
        argv, cwd=HERE, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    # 心跳：整本书要跑几分钟，中间可能长时间不打印。没有心跳进度条就钉死在 4%，
    # 用户会以为卡死了。这里每 2 秒往前挪一点（上限留在本阶段 96%），有输出时会再校准。
    stop_beat = threading.Event()

    def beat():
        cur = pct_from
        tick = 0
        while not stop_beat.wait(2.0):
            tick += 1
            if cur < pct_to - 4:
                cur = min(pct_to - 4, cur + 0.8)
                st.pct = cur
                st.flush(force=True)
            elif tick % 5 == 0:
                # 到本阶段上限后仍每 10 秒刷一次：界面上的「已用时长」要继续走，
                # 否则进度条钉在 58%、秒数也不动，用户会以为卡死（真实书稿跑全本时必现）。
                st.flush(force=True)

    th = threading.Thread(target=beat, daemon=True) if heartbeat else None
    if th:
        th.start()
    try:
        for line in child.stdout:
            # 子进程每 25 片打一次「片 i/n」：拿它换算真实进度，
            # 全书模型分析要跑好几分钟，只靠心跳会被当成卡住。
            m = re.match(r"\s*片\s*(\d+)\s*/\s*(\d+)", line)
            if m:
                done, total = int(m.group(1)), max(1, int(m.group(2)))
                st.pct = pct_from + (pct_to - pct_from - 2) * done / total
                st.flush(force=True)
            st.push(line)
    finally:
        stop_beat.set()
        if th:
            th.join(timeout=1.0)
        child.stdout.close()
    rc = child.wait()
    if rc != 0:
        tail = " / ".join(st.lines[-3:])
        raise EngineError("%s 失败（退出码 %s）：%s" % (stage, rc, tail or "看日志"))
    st.flush(force=True, pct=pct_to)


# ---------------------------------------------------------------------------
# 项目读取
# ---------------------------------------------------------------------------
def _src_path(src):
    """取一份原稿记录的路径。

    正常是 sources[i]["path"] 字符串。早先界面的兼容分支曾把整个 source 对象
    塞进 path（于是 os.path.exists 收到 dict 直接 TypeError），这里往内层挖一层，
    老项目不用重建也能跑。挖不出来返回空串，交给调用方给可读错误。
    """
    p = src.get("path") if isinstance(src, dict) else src
    while isinstance(p, dict):
        p = p.get("path")
    return p if isinstance(p, str) else ""


def _src_stem(src, path=""):
    """原稿主干名。stem 曾被打成 "[object Object]"，这种就退回文件名。"""
    stem = src.get("stem") if isinstance(src, dict) else ""
    if isinstance(stem, str) and stem and stem != "[object Object]":
        return stem
    base = os.path.basename(path or _src_path(src))
    return os.path.splitext(base)[0]


def load_project(pdir):
    p = os.path.join(pdir, "项目.json")
    proj = read_json(p)
    if not isinstance(proj, dict):
        raise EngineError("这个项目缺少 项目.json，先在「项目文件」里重新打开一次原稿")
    srcs = proj.get("sources") or []
    if not srcs:
        raise EngineError("项目里没有原稿")
    idx = proj.get("primary") or 0
    if not isinstance(idx, int) or idx < 0 or idx >= len(srcs):
        idx = 0
    src = srcs[idx]
    path = _src_path(src)
    if not path or not os.path.exists(path):
        # 主稿记录坏了不该卡死整个项目：在其余原稿里找一个真能用的
        for i, s in enumerate(srcs):
            q = _src_path(s)
            if q and os.path.exists(q):
                idx, src, path = i, s, q
                break
        else:
            raise EngineError("原稿不在原位置了：%s" % (path or "（未记录）"))
    return proj, src, path


def source_label(proj, src):
    return (proj.get("book_name") or _src_stem(src) or "未命名").strip()


def resolve_tone(pdir):
    """把界面上保存的《风格基调.json》变成引擎能吃的基调卡。

    没选（skip / tone_mode=auto）→ 返回 "auto"：按书名匹配 book_tone.json，
    与旧流程完全一致。选了 → 用 tone_layer.draft_from_choice 起草一张卡，
    写到 评审/基调卡.json（每次覆盖，卡是选择的结果不是用户手改的文件）。
    """
    import tone_layer  # 同目录，延迟导入便于 --help 秒退

    sel_path = os.path.join(pdir, "风格基调.json")
    sel = read_json(sel_path)
    if not isinstance(sel, dict):
        return "auto", "还没选基调：按书名自动匹配"
    if sel.get("skip") or (sel.get("tone_mode") == "auto"):
        return "auto", "你选了跳过：按书名自动匹配"
    card = tone_layer.draft_from_choice(
        sel.get("book") or "未命名",
        channel=sel.get("channel") or "",
        category=sel.get("category") or "",
        moods=sel.get("moods") or [],
        styles=sel.get("styles") or [],
        sfx_override=sel.get("sfx_override") or "",
    )
    if not card:
        return "auto", "基调选择是空的：按书名自动匹配"
    out = os.path.join(pdir, "评审", "基调卡.json")
    write_json(out, card)
    return out, "按你的选择起草基调卡"


def tone_match_guard(card_path, src_path):
    """书名不一定出现在文件名里（《XX！.txt》），match 命中不了就等于没套基调。

    这里把原稿文件名与书名一起放进 match，保证 tone_for_book 一定能命中。
    """
    card = read_json(card_path)
    if not isinstance(card, dict):
        return
    names = list(card.get("match") or [])
    base = os.path.basename(src_path)
    stem = os.path.splitext(base)[0]
    for n in (base, stem):
        if n and n not in names:
            names.append(n)
    card["match"] = names
    write_json(card_path, card)


# ---------------------------------------------------------------------------
# 各步骤
# ---------------------------------------------------------------------------
_LLM_PROC = None

# 本地模型权重（按优先级）。0.6B 是主选；0.5B 只在只有它时才用。
_MODEL_FILES = ("Qwen3-0.6B-Q4_K_M.gguf", "qwen2.5-0.5b-instruct-q4_k_m.gguf")
_SERVER_NAMES = ("llama-server.exe", "llama-server")


def _llm_candidates():
    """模型资产可能所在的目录，按优先级排列。

    开发版布局（2026-11-14 收敛后）：`migao-sfx/engine/` 是引擎，
    `migao-sfx/runtime/` 放 llama.cpp，`migao-sfx/models/` 放 gguf，两者都是引擎的兄弟目录。
    交付包是「exe 旁边没有模型，模型放在上层某个目录」。
    所以从引擎目录逐级向上找，每级看自己、看几个常见子目录、再看同级兄弟目录。
    都不写死绝对路径，换机器/换盘符照样能找。
    """
    seen, out = set(), []

    def add(d):
        if not d or not os.path.isdir(d):
            return
        a = os.path.abspath(d)
        if a.lower() in seen:
            return
        seen.add(a.lower())
        out.append(a)

    add(os.environ.get("MIGAO_LLM_HOME"))
    d = HERE
    for _ in range(9):
        add(d)
        for sub in ("_llm", "模型", "models", "runtime", "llama", "_llama_cpp_运行时"):
            add(os.path.join(d, sub))
        parent = os.path.dirname(d)
        if parent == d:
            break
        try:                                    # 兄弟目录最多看 200 个，防止扫盘的卡顿
            for name in sorted(os.listdir(parent))[:200]:
                sub = os.path.join(parent, name)
                if os.path.isdir(sub) and sub != d:
                    add(sub)
                    for sub2 in ("_llama_cpp_运行时", "runtime", "models"):
                        add(os.path.join(sub, sub2))
        except OSError:
            pass
        d = parent
    return out


def _find_llm_assets():
    """返回 (llama-server 路径, gguf 路径)；缺任一则 (None, None)。"""
    dirs = _llm_candidates()
    gguf = ""
    for d in dirs:
        for name in _MODEL_FILES:
            p = os.path.join(d, name)
            if os.path.exists(p):
                gguf = p
                break
        if gguf:
            break
    if not gguf:
        return None, None
    for d in dirs:
        for name in _SERVER_NAMES:
            p = os.path.join(d, name)
            if os.path.exists(p):
                return p, gguf
    return None, None


def _ensure_llm(st):
    """确保本地模型服务可用：已在跑就直接用；没跑就用找到的运行时自己拉起来。

    用户不必开终端（「用户只做三件事」）。找不到运行时/权重时返回 None，
    由调用方降级规则模式并在日志里说明。
    """
    global _LLM_PROC
    endpoint = os.environ.get("MIGAO_LLM_ENDPOINT", "http://127.0.0.1:8080/v1")
    if _llm_alive(endpoint):
        st.push("本地模型服务已在运行：%s" % endpoint)
        return endpoint

    exe, gguf = _find_llm_assets()
    if not exe:
        st.push("未找到本地模型运行时（llama-server）或权重，本次按规则模式出稿")
        return None

    try:
        port = int(urllib.parse.urlparse(endpoint).port or 8080)
    except Exception:
        port = 8080

    st.push("正在启动本地模型（%s）…" % os.path.basename(gguf))
    log_path = os.path.join(HERE, "_llm_server.log")
    try:
        logf = open(log_path, "ab")
        _LLM_PROC = subprocess.Popen(
            [exe, "-m", gguf, "--host", "127.0.0.1", "--port", str(port),
             "-ngl", "99", "-c", "4096", "-np", "1"],
            cwd=os.path.dirname(exe), stdout=logf, stderr=subprocess.STDOUT)
    except Exception as e:
        st.push("启动模型服务失败（%s），改用规则模式" % e)
        return None
    for _ in range(180):
        time.sleep(1)
        if _llm_alive(endpoint, timeout=1.0):
            st.push("模型服务已就绪")
            return endpoint
        if _LLM_PROC.poll() is not None:
            st.push("模型服务启动后退出，改用规则模式（详见 _llm_server.log）")
            return None
    st.push("等待模型服务超时，改用规则模式")
    return None


def _stop_llm():
    """只停引擎自己拉起的那个；用户手动起的服务不动。"""
    global _LLM_PROC
    if _LLM_PROC is not None and _LLM_PROC.poll() is None:
        try:
            _LLM_PROC.terminate()
            _LLM_PROC.wait(timeout=8)
        except Exception:
            try:
                _LLM_PROC.kill()
            except Exception:
                pass
    _LLM_PROC = None


def _md_mode(md):
    """读建议文档头部的「分析模式」：rule / server / 空（认不出来）。"""
    try:
        with open(md, encoding="utf-8", errors="replace") as f:
            head = f.read(1200)
    except OSError:
        return ""
    if "规则预筛" in head or "零算力" in head:
        return "rule"
    if "混合架构" in head or "本地llama" in head or "本地模型" in head:
        return "server"
    return ""


def ensure_md(proj, src_path, pdir, st):
    """建议文档.md：缺了就生成，源稿更新过也重生成。返回路径与是否本次生成。

    深度分析优先：找得到本地模型（llama-server + 0.6B 权重）就用它通读正文判场景与情绪，
    找不到才降级 `--mode rule`，并在日志里说清。模型跑失败会自动回退规则模式重跑。
    模型任务用 `--narrow`（每行只选一个描述词、其余查表推导）：
    实测全书约 9 分钟，且覆盖率接近 100%；hybrid（每行输出多字段 JSON）要 70 分钟以上、
    还有大量空值，不适合当默认。
    端点可用环境变量 MIGAO_LLM_ENDPOINT 覆盖。
    """
    md = os.path.join(pdir, "建议文档.md")
    fresh = os.path.exists(md) and mtime(md) >= mtime(src_path)
    # 已有 md 但它是「规则预筛」产物（比如上次跑的时候模型没起来），
    # 只要现在有模型就重做一遍——否则用户重装软件后点一次，拿到的还是旧规则稿，
    # 会以为「模型根本没生效」。反过来，md 已经是模型产物就不因为服务没起而降级。
    if fresh and _md_mode(md) != "rule":
        st.push("建议文档已是最新，直接用")
        return md, False

    base = [sys.executable, "-u", "sfx_tool.py", src_path, "--out", md, "--offline"]
    rule_argv = base + ["--mode", "rule"]
    endpoint = _ensure_llm(st)
    server_argv = base + ["--mode", "server", "--endpoint", (endpoint or ""), "--narrow"]

    if fresh and not endpoint:
        st.push("建议文档是规则模式产物；当前没有可用模型，先沿用（启动模型后可重做）")
        return md, False

    try:
        if endpoint:
            st.flush(force=True, stage="深度分析：本地模型通读全文、判场景与情绪",
                     pct=SPAN["analyze"][0])
            try:
                run_stage(server_argv, st, "深度分析：本地模型通读全文、判场景与情绪",
                          *SPAN["analyze"])
            except Exception as e:
                st.push("模型分析失败（%s），回退规则模式重跑" % e)
                if os.path.exists(md):
                    try:
                        os.remove(md)
                    except OSError:
                        pass
                st.flush(force=True, stage="基础识别：通读原稿、分章节、标音效点",
                         pct=SPAN["analyze"][0])
                run_stage(rule_argv, st, "基础识别：通读原稿、分章节、标音效点",
                          *SPAN["analyze"])
        else:
            st.flush(force=True, stage="基础识别：通读原稿、分章节、标音效点",
                     pct=SPAN["analyze"][0])
            st.push("本次按规则模式出稿；要按正文做深度判断，需本地模型服务"
                    "（开发版目录运行 `python serve.py 0.6b`）")
            run_stage(rule_argv, st, "基础识别：通读原稿、分章节、标音效点",
                      *SPAN["analyze"])
    finally:
        _stop_llm()

    if not os.path.exists(md):
        raise EngineError("基础识别没有产出 建议文档.md")
    return md, True


def _llm_alive(endpoint, timeout=1.2):
    """本地 llama-server 是否就绪（/models 能通即可）。任何异常都当不可用。"""
    try:
        url = endpoint.rstrip("/") + "/models"
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return 200 <= int(getattr(r, "status", 0) or 0) < 300
    except Exception:
        return False


def step_analyze(ctx, st):
    # ctx = (proj, src, src_path, pdir)；ensure_md 要的是 (proj, src_path, pdir, st)。
    # 这里以前写成 ctx[:3]，把 src（一个 dict）当成了 src_path、把 src_path 当成了
    # 项目目录，分析步骤必然 TypeError。
    proj, _src, src_path, pdir = ctx
    md, _ = ensure_md(proj, src_path, pdir, st)
    st.done(md=md)


def step_review(ctx, st):
    proj, src, src_path, pdir = ctx
    md, fresh = ensure_md(proj, src_path, pdir, st)
    lo = SPAN["review"][0] if fresh else SPAN["review"][0]
    tone, tone_note = resolve_tone(pdir)
    if tone != "auto":
        tone_match_guard(tone, src_path)
    st.push("基调：" + tone_note)

    out_dir = os.path.join(pdir, "评审")
    os.makedirs(out_dir, exist_ok=True)
    html = os.path.join(out_dir, "样章评审.html")
    data = os.path.join(out_dir, "评审数据.json")
    nch = int((proj.get("settings") or {}).get("sample_chapters") or 1)
    nch = max(1, min(nch, 3))

    run_stage([
        sys.executable, "-u", "review_harness.py",
        "--script", src_path,
        "--md", md,
        "--chapters", str(nch),
        "--grade", "精配",
        "--sfx", "auto",
        "--tone", tone,
        "--out", html,
        "--data-out", data,
    ], st, "生成样章评审：按基调铺音乐与音效", lo, SPAN["review"][1])

    if not os.path.exists(data):
        raise EngineError("评审数据没生成出来：" + data)
    recs = read_json(data, {})
    n = len((recs or {}).get("recs") or [])
    # 样章评审就是这份 html（落在 评审/），登记进项目文件，流程卡「在资源管理器中显示」才指得过来
    proj.setdefault("files", {})["样章评审.html"] = html
    write_json(os.path.join(pdir, "项目.json"), proj)
    st.done(data=data, html=html, recs=n, chapter=nch, tone=tone)


def step_deliver(ctx, st):
    proj, src, src_path, pdir = ctx
    md, _ = ensure_md(proj, src_path, pdir, st)
    tone, tone_note = resolve_tone(pdir)
    if tone != "auto":
        tone_match_guard(tone, src_path)
    st.push("基调：" + tone_note)

    settings = proj.get("settings") or {}
    out_dir = proj.get("output_dir") or os.path.dirname(src_path)
    name = settings.get("output_name") or (source_label(proj, src) + "_音效音乐建议.docx")
    if not name.lower().endswith(".docx"):
        name += ".docx"
    out = os.path.join(out_dir, name)

    # 用户点「确认修改完毕」存下的处置，必须先变成四类补丁再出稿。
    # 不接这一步的话，用户改了也白改——成品还是系统原样给的。
    review_dir = os.path.join(pdir, "评审")
    fb = os.path.join(review_dir, "我的处置.json")
    patch_dir = os.path.join(review_dir, "反馈补丁")
    have_patch = False
    if os.path.exists(fb) and mtime(fb) > 0:
        st.push("应用你的评审处置（新增 / 删除 / 改位置 / 改描述）")
        os.makedirs(patch_dir, exist_ok=True)
        run_stage([
            sys.executable, "-u", "apply_feedback.py",
            "--feedback", fb,
            "--script", src_path,
            "--md", md,
            "--patch-dir", patch_dir,
            "--limit-chapters", "0",
        ], st, "应用你的评审处置", SPAN["deliver"][0], 38)
        have_patch = any(
            os.path.exists(os.path.join(patch_dir, f))
            for f in ("additions_patch.json", "exclusions_patch.json",
                      "position_fixes.json", "tone_overrides.json"))
        st.push("处置已转成补丁" if have_patch else "没有需要落到成品的改动，按原建议出稿")
    else:
        st.push("本项目还没有确认处置，按原建议出稿")

    argv = [
        sys.executable, "-u", "render_docx.py",
        "--script", src_path,
        "--md", md,
        "--all",
        "--grade", "精配",
        "--sfx", "auto",
        "--tone", tone,
        "--out", out,
    ]
    if have_patch:
        argv += ["--patch-dir", patch_dir]
    # 样章风格重套：把用户在样章里确认的配乐口味，在出稿时套到全书（不重跑模型）。
    if os.path.exists(fb):
        argv += ["--feedback", fb]
    # txt/md 没有可复用的 Word 版式：走扁平的「重新排版」路径。
    # docx/odt 才走 OOXML 保真（只改 word/document.xml，其余 17 个部件原样搬）。
    if os.path.splitext(src_path)[1].lower() not in (".docx", ".odt"):
        argv.append("--flat")

    run_stage(argv, st, "生成全书成品：把建议写回 Word", 40, SPAN["deliver"][1])

    if not os.path.exists(out):
        raise EngineError("成品没生成出来：" + out)
    st.done(docx=out, tone=tone)


def main():
    ap = argparse.ArgumentParser(description="音效工作台 · 一步跑完整条链（桌面壳调用）")
    ap.add_argument("--step", required=True, choices=STEPS)
    ap.add_argument("--project", required=True, help="项目目录（含 项目.json）")
    ap.add_argument("--status", default="", help="状态文件路径；缺省写 项目目录/评审/_运行状态_<step>.json")
    ap.add_argument("--token", default="", help="页面传的作业号，原样回写，便于丢弃过期状态")
    a = ap.parse_args()

    pdir = os.path.abspath(a.project)
    status_path = a.status or os.path.join(pdir, "评审", "_运行状态_%s.json" % a.step)
    os.makedirs(os.path.dirname(status_path), exist_ok=True)
    st = Status(status_path, a.step, a.token)
    st.flush(force=True, pct=1)

    try:
        proj, src, src_path = load_project(pdir)
        ctx = (proj, src, src_path, pdir)
        {"analyze": step_analyze, "review": step_review, "deliver": step_deliver}[a.step](ctx, st)
    except EngineError as e:
        st.fail(e)
        print("ERROR:", e)
        return 2
    except Exception as e:  # 兜底：把栈写进状态与日志，别让页面只看到「失败」
        st.fail(e)
        st.push(traceback.format_exc(limit=6))
        print("ERROR:", e)
        print(traceback.format_exc())
        return 3
    print("OK", json.dumps(st.result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
