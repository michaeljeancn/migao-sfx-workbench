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
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = "migao.engine/1"
STEPS = ("analyze", "cast", "review", "deliver", "render", "metrics", "settings", "quota")

# 各步骤在进度条上的区间（0~100）
SPAN = {"analyze": (4, 62), "cast": (4, 92), "review": (62, 96),
        "deliver": (4, 96), "render": (4, 96), "settings": (1, 99)}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


_TMP_LOCK = threading.Lock()
_TMP_SEQ = [0]


def write_json(path, data, retries=5):
    """原子写：先写临时文件再替换，免得页面读到半截 JSON。

    三个 Windows 上真踩过的坑，都在这里兜住：

    1. 页面每 0.6 秒读同一个状态文件，替换偶尔正好撞上还在打开的句柄 → WinError 5。
    2. 临时文件以前固定叫 ``<path>.tmp``。同一个项目并行跑两个引擎进程时，
       一个正往这个 tmp 里写、另一个去 replace 它 —— rename 需要 DELETE 权限，
       而普通写句柄不带这个权限，必然 PermissionError。2026-11-14 那次
       「模型分析失败 → 回退规则模式」就是这么来的（用户点了两次）。
       现在临时名带 pid + 序号，一个进程一个文件，互不相干。
    3. 杀软/索引器短暂占用目标文件。所以带退避重试，最后退化为原地覆盖。
    """
    text = json.dumps(data, ensure_ascii=False, indent=1)
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with _TMP_LOCK:
        _TMP_SEQ[0] += 1
        seq = _TMP_SEQ[0]
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), seq)
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            try:
                f.flush()
                os.fsync(f.fileno())
            except OSError:
                pass
        for i in range(max(1, retries)):
            try:
                os.replace(tmp, path)
                return True
            except OSError:
                if i == max(1, retries) - 1:
                    break
                time.sleep(0.02 * (2 ** i))
        # 退到最后一步：原地覆盖。页面若正好读到半截，它自己会跳过这一拍
        # （轮询处 JSON.parse 失败就 next()，不会当成任务失败）。
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return True
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


CAST_SHARD_DIR = "角色判定.分片"
CAST_SHARD_INDEX = "角色判定.分片.json"


def merge_cast_shards(pdir):
    """把页面分片写出的「角色判定.json」拼回整份。

    为什么要有这条路：桥接层单条消息上限 1MB（native-sdk bridge.max_message_bytes），
    而角色判定.json 在这本书上已经 4.7MB。页面从前整份写，必然被拒
    「Bridge request is too large」——用户看到的就是点了保存/补齐档案毫无反应。
    页面改成每 900KB 写一片、最后写索引；这里在引擎入口拼回并原子替换。

    引擎自己写磁盘，不受桥接限制，所以拼接放在这一侧。
    返回 1 拼好了 / 0 没有分片 / -1 分片不全（保持原文件不动）。
    """
    idx_path = os.path.join(pdir, CAST_SHARD_INDEX)
    if not os.path.exists(idx_path):
        return 0
    idx = read_json(idx_path, {}) or {}
    try:
        n = int(idx.get("n") or 0)
        total = int(idx.get("bytes") or 0)
    except (TypeError, ValueError):
        return 0
    if n <= 0:
        return 0
    parts = []
    for i in range(n):
        p = os.path.join(pdir, CAST_SHARD_DIR, "%03d.json" % i)
        if not os.path.exists(p):
            return -1      # 还没写完：留给下一次引擎启动，别写半份
        with open(p, encoding="utf-8") as f:
            parts.append(f.read())
    text = "".join(parts)
    # total 是页面按 UTF-8 字节算的；Python 的 len() 是字符数，必须换算后再比，
    # 否则中文档永远「长度对不上」，分片永远拼不回去。
    if total and len(text.encode("utf-8")) != total:
        return -1
    try:
        json.loads(text)   # 拼接后必须还是合法 JSON，否则宁可不要
    except ValueError:
        return -1
    dst = os.path.join(pdir, "角色判定.json")
    tmp = "%s.%d.shard.tmp" % (dst, os.getpid())
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, dst)
    shutil.rmtree(os.path.join(pdir, CAST_SHARD_DIR), ignore_errors=True)
    try:
        os.remove(idx_path)
    except OSError:
        pass
    return 1


class StepLock:
    """同一项目、同一步骤只跑一个引擎进程。

    用 Windows 的字节区间锁（msvcrt.locking），而不是「pid 文件 + 查存活」：
    进程不管怎么退出（正常结束、被任务管理器杀掉、崩溃），内核都会在句柄关闭时
    自动释放锁，不会留下需要用户手动删除的僵尸锁。锁文件里同时写 pid 与开始时间，
    纯粹为了在弹提示时说人话。非 Windows（开发机跑单测）退回 pid 判断。
    """

    MAX_AGE = 3600.0

    def __init__(self, status_path, step):
        self.path = os.path.join(os.path.dirname(status_path), "_运行锁_%s.json" % step)
        self.step = step
        self.holder = None
        self._fh = None

    def _holder_info(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = f.read().strip()
            d = json.loads(raw) if raw else None
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    def _close(self):
        if self._fh:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    def acquire(self):
        try:
            self._fh = open(self.path, "a+", encoding="utf-8")
        except OSError:
            return True  # 连锁文件都建不出来就别拦着用户干活
        try:
            import msvcrt

            self._fh.seek(0)
            msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
        except ImportError:
            self._close()
            return True  # 非 Windows：没有 msvcrt，不做互斥
        except OSError:
            prev = self._holder_info()
            t0 = float((prev or {}).get("started_at") or 0)
            if prev and (time.time() - t0) < self.MAX_AGE:
                self.holder = prev
            self._close()
            return False
        try:
            self._fh.seek(0)
            self._fh.truncate()
            self._fh.write(json.dumps({"pid": os.getpid(), "step": self.step,
                                       "started_at": round(time.time(), 3)},
                                      ensure_ascii=False))
            self._fh.flush()
        except OSError:
            pass
        return True

    def release(self):
        if self._fh:
            try:
                import msvcrt

                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            except (ImportError, OSError):
                pass
        self._close()


_GRADE_KEYS = ("simple", "basic", "advanced", "full")
# 旧项目只存过 sfx_override（more / less / cartoon），升级后不能让它悄悄换档：
# 当时"再多一点"约等于现在的精配，"再少一点"约等于简配，卡通介于中配与精配之间取中配。
_OV_TO_GRADE = {"more": "advanced", "less": "simple", "cartoon": "basic"}


def grade_for(pdir):
    """读项目《风格基调.json》的制作精度 → (key, 中文短名)。

    没选过（或老项目没有这个字段）一律给精配：那是本模块此前写死的行为，
    保持它就不会因为升级让既有项目的出稿量突然变少。
    精度管「多少条」，书味（类型/基调/风格）仍由 tone 卡决定，两者互不覆盖。
    """
    sel = read_json(os.path.join(pdir, "风格基调.json"), {}) or {}
    if not isinstance(sel, dict):
        sel = {}
    key = str(sel.get("grade") or "").strip()
    if key not in _GRADE_KEYS:
        key = _OV_TO_GRADE.get(str(sel.get("sfx_override") or "").strip(), "advanced")
    try:
        import precision
        label = precision.grade_short(key)
    except Exception:
        label = {"simple": "简配", "basic": "中配",
                 "advanced": "精配", "full": "完整版"}[key]
    return key, label


def mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


class Status:
    """状态文件写入器：节流 + 尾部日志。"""

    def __init__(self, path, step, token="", project_dir=""):
        self.path = path
        self.step = step
        self.token = token
        self.project_dir = project_dir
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
        self._wfail = 0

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
            try:
                write_json(self.path, snap)
                self._wfail = 0
            except OSError as e:
                # 状态文件只是给人看的旁路记录，写不进去绝不代表分析失败。
                # 2026-11-14：这里抛过一次 WinError 5，把正在跑的模型分析
                # 直接判成失败、降级成规则模式重跑（用户白等 8 分钟）。
                # 现在少报一拍就少报一拍，活的照旧干完。
                self._wfail += 1
                if self._wfail <= 3:
                    try:
                        sys.stderr.write("[warn] 状态文件写不进去（第 %d 次，不影响分析）：%s\n"
                                         % (self._wfail, e))
                        sys.stderr.flush()
                    except Exception:
                        pass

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


def _metrics_tmp():
    """给子进程用的临时指标文件路径（每次跑一个新的，避免读到上次残留）。"""
    import tempfile
    fd, p = tempfile.mkstemp(prefix="migao_metrics_", suffix=".json")
    os.close(fd)
    try:
        os.remove(p)      # mkstemp 建了个空文件；让子进程自己写真的
    except OSError:
        pass
    return p


def run_stage(argv, st, stage, pct_from, pct_to, heartbeat=True, extra_env=None,
              metrics_out=None):
    """跑一个子进程，输出逐行进状态文件；非 0 退出即抛错。

    metrics_out 给了就设 MIGAO_METRICS_OUT，子进程退出前把 meter 计数
    写到该文件；本函数在子进程结束后把它并进父进程的 meter——
    子进程的计数在父进程内存里是看不见的（「初步分析」这一列全靠它）。
    """
    st.flush(force=True, stage=stage, pct=pct_from, detail="")
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    if metrics_out:
        env["MIGAO_METRICS_OUT"] = metrics_out
    # 密钥走环境变量而不是命令行：命令行参数在任务管理器里能看见。
    for k, v in (extra_env or {}).items():
        if v:
            env[k] = v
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
    if metrics_out:
        # 子进程崩了不会有文件，merge 内部静默跳过——少一列好过整步失败。
        try:
            import meter as _M
            _M.merge(metrics_out)
        except Exception:
            pass
        try:
            os.remove(metrics_out)
        except OSError:
            pass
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


_CARD_BEATS = {}


def _card_quota(info, consumed, delta, d):
    q = {"source": "card", "keyword": info.get("keyword", ""),
         "consumed": consumed, "delta": delta}
    q.update({
        "grant": d.get("grant", 0),
        "remaining": d.get("remaining", 0),
        "total": d.get("total", 0),
        "version": d.get("version", ""),
        "status": d.get("status", ""),
        "capped": d.get("capped", False),
        "budget_total": d.get("budget_total", 0),
        "budget_remaining": d.get("budget_remaining", 0),
        "heartbeat_sec": d.get("heartbeat_sec", 0),
    })
    if (str(d.get("status") or "") in ("quota_exhausted", "budget_exhausted")
            or int(d.get("remaining") or 0) <= 0):
        q["exhausted"] = True
    return q


def _card_heartbeat_once(proj, info, consumed):
    """一次心跳签到：更新内存额度与本地状态；失败抛给调用方。"""
    import card_state as CS
    import quota_client as QC
    d = QC.checkin(info.get("card") or "", consumed)
    q = _card_quota(info, consumed, 0, d)
    proj["quota"] = q
    CS.record(info.get("card") or "", consumed, d, delta=0)
    return q


def _start_card_heartbeat(proj, info, consumed, first):
    """长任务心跳：每半小时（或服务端建议更短）签到一次，保持冻结。

    daemon 线程随引擎进程退出而结束；只更新内存里的 proj.quota 和本地状态，
    不碰项目文件，避免和主线程同时写盘。
    """
    card = info.get("card") or ""
    if not card:
        return
    key = (card, str(proj.get("id") or ""))
    th = _CARD_BEATS.get(key)
    if th and th.is_alive():
        return
    hb = int(first.get("heartbeat_sec") or 1800)
    interval = max(60, min(1800, hb))     # 用户确认：最长半小时一次
    stop = threading.Event()

    def run():
        wait = interval
        while not stop.wait(wait):
            try:
                q = _card_heartbeat_once(proj, info, consumed)
                wait = max(60, min(1800, int(q.get("heartbeat_sec") or wait)))
                if q.get("exhausted"):
                    return
            except Exception:
                # 网络失败不打断主任务；下一轮继续。
                continue

    t = threading.Thread(target=run, name="migao-card-heartbeat", daemon=True)
    _CARD_BEATS[key] = t
    t.start()


def _ensure_card_heartbeat(proj):
    """给没有走 apply_text_metrics 的长步骤（如出稿）补一个心跳。"""
    try:
        import settings as S
        import card_state as CS
        info = S.key_info()
        if not info or info.get("scheme") != "card":
            return
        card = info.get("card") or ""
        if not card:
            return
        _start_card_heartbeat(proj, info, CS.load(card).get("consumed", 0), {})
    except Exception:
        pass


def apply_text_metrics(proj, pdir, src_path, data, st):
    """统计全文纯文字数，并按卡密签到；失败只提示，不拦生成。"""
    try:
        import text_metrics as TM
        import parse_script_docx as P
        count = TM.count_sources(
            proj, primary_path=src_path, primary_data=data,
            loader=lambda p: P.load_script(p))
        proj["text_count"] = count
        try:
            import settings as S
            info = S.key_info()
        except Exception:
            info = None
        if info and info.get("scheme") == "card":
            # 卡密只给签到接口；云端 Key 在 settings.key_info 里单独给出。
            # consumed 是累计消耗，必须落盘；同一项目重跑不重复扣。
            import card_state as CS
            import quota_client as QC
            card = info.get("card") or ""
            pid = proj.get("id") or ""
            consumed, delta = CS.charge_project(card, pid, count)
            q = {"source": "card", "keyword": info.get("keyword", ""),
                 "consumed": consumed, "delta": delta}
            try:
                d = QC.checkin(card, consumed)
                q.update({
                    "grant": d.get("grant", 0),
                    "remaining": d.get("remaining", 0),
                    "total": d.get("total", 0),
                    "version": d.get("version", ""),
                    "status": d.get("status", ""),
                    "capped": d.get("capped", False),
                    "budget_total": d.get("budget_total", 0),
                    "budget_remaining": d.get("budget_remaining", 0),
                    "heartbeat_sec": d.get("heartbeat_sec", 0),
                })
                CS.record(card, consumed, d, delta=delta)
                proj["quota"] = q
                status = str(d.get("status") or "")
                if status in ("quota_exhausted", "budget_exhausted") or \
                        int(d.get("remaining") or 0) <= 0:
                    q["exhausted"] = True
                    st.push("米稿专用测试Key额度已经用完，请联系厂商更换。")
                else:
                    st.push("卡密 %s：全文 %s 字，剩余 %s 字（服务端）"
                            % (q["keyword"], TM.fmt_count(count),
                               TM.fmt_count(d.get("remaining", 0))))
                if d.get("capped"):
                    st.push("注意：服务端总金额不足，本轮额度按比例下发（capped）")
                if not q.get("exhausted"):
                    _start_card_heartbeat(proj, info, consumed, d)
            except Exception as e:
                q["error"] = str(e)[:160]
                proj["quota"] = q
                st.push("额度服务器签到失败：%s（已记录累计消耗，下次再报）" % e)
        else:
            proj.pop("quota", None)
        write_json(os.path.join(pdir, "项目.json"), proj)
    except Exception as e:
        st.push("字数/额度统计跳过：%s" % e)


def _source_counts(proj):
    """按 sources 顺序给出每份原稿的纯文字数，供页面列表显示。"""
    out = []
    for s in (proj.get("sources") or []):
        if isinstance(s, dict):
            out.append(int(s.get("text_count") or 0))
        else:
            out.append(0)
    return out


def step_metrics(ctx, st):
    """旧项目补算字数：只统计纯文字并写回，不签到、不扣额度。"""
    import parse_script_docx as PD
    import text_metrics as TM
    proj, src, src_path, pdir = ctx
    st.push("统计全文纯文字数")
    data = PD.load_script(src_path)
    count = TM.count_sources(
        proj, primary_path=src_path, primary_data=data,
        loader=lambda p: PD.load_script(p))
    proj["text_count"] = count
    write_json(os.path.join(pdir, "项目.json"), proj)
    st.push("全文纯文字 %s 字" % TM.fmt_count(count))
    st.done(text_count=count, source_counts=_source_counts(proj),
            text_rule=proj.get("text_rule"))


def source_label(proj, src):
    """成品命名用的书名：项目名称或原稿名，只取第一段工程名。

    与界面 deriveBook/cleanBook 同一口径：「xxx_完整改稿_对白标注.docx」→「xxx」。
    不写死任何书名；换书、拆书、改项目名都从这里派生。
    """
    name = (proj.get("book_name") or _src_stem(src) or "未命名").strip()
    return name.split("_", 1)[0] or name


def resolve_tone(pdir):
    """基调卡**跟项目走**：项目目录顶层的 `基调卡.json` 就是这本书的卡。

    项目自包含是硬要求（2026-11-14 用户拍板）：把整个项目文件夹拷到别的机器，
    书味、处置、成品都还在，不依赖软件目录里的全局书库。所以：

      · 界面选了基调 → 按选择重新起草，写进项目（每次覆盖，卡是选择的结果）
      · 选了跳过 / 没选 → 项目里已有卡就直接用（不重算、也不联外网）
        · 项目没有卡 → 去模板库按书名找一张，**复制进项目**再用
        · 模板也没有 → "auto"：走通用映射，不写卡

    全局 `book_tone.local.json` 从此只当模板库（新书预填 / 对照），不参与出稿。
    """
    import tone_layer  # 同目录，延迟导入便于 --help 秒退
    import tone_schema as TS  # 整体基调 → 章节基调兜底（tone_mood）

    sel_path = os.path.join(pdir, "风格基调.json")
    card_path = os.path.join(pdir, "基调卡.json")
    legacy = os.path.join(pdir, "评审", "基调卡.json")

    # 老项目自愈：卡当年写在 评审/ 下（引擎内部产物），搬到项目顶层。
    # 不删旧文件，老版本软件回退时还认得。
    if not os.path.exists(card_path) and os.path.exists(legacy):
        old = read_json(legacy)
        if isinstance(old, dict) and old.get("families"):
            write_json(card_path, old)

    sel = read_json(sel_path)
    if isinstance(sel, dict) and not (sel.get("skip") or (sel.get("tone_mode") == "auto")):
        # 章节基调不再由「风格基调编辑」页选（用户 2026-11-15）：那一页只定全书气质
        # （tones）。卡里的兜底基调跟着整体基调走（tone_schema.tone_mood），逐章基调由
        # 判断层写 章节基调.json、评审页只改当前章。老选择文件里残留的 moods 一律忽略，
        # 否则它会继续冒充「全书默认章节基调」，和整体基调打架。
        # 只认合法的整体基调 key：存着旧 key 时不要凭空发一个 daily 冒充「页面选择」。
        _tones = [t for t in (sel.get("tones") or []) if t in TS.BOOK_TONES]
        card = tone_layer.draft_from_choice(
            sel.get("book") or "未命名",
            channel=sel.get("channel") or "",
            category=sel.get("category") or "",
            # 兜底基调：整体基调有合法值就由它推，没有就交给分类默认（draft_from_choice
            # 里那句「按分类的常见调性」）——两条路都不再是「用户给整书定章节基调」。
            moods=([TS.tone_mood(_tones)] if _tones else []),
            styles=sel.get("styles") or [],
            # 整体基调（全书气质）：界面「风格基调编辑」里选的那两个。
            # 风格留空时后端也会用它推默认风格（tone_schema.tone_styles），
            # 所以即使 styles 为空也必须传：不然「按整体基调推」这条路径就断了。
            tones=_tones,
            # 大风格可手改（「跟随类型」时为空串，draft_from_choice 会自动映射）。
            # 不传就会在下次保存时被类型默认值冲掉。
            genre_class=sel.get("genre_class") or "",
            sfx_override=sel.get("sfx_override") or "",
            grade=grade_for(pdir)[0],
            # 音乐政策在「风格基调编辑」里可改；没改就用通用默认。
            # 必须从选择文件传进来：这里每次都按 sel 重新起草并覆盖基调卡，
            # 不从 sel 取就等于用户手改的每章保留段数下次保存就没了。
            music_policy=sel.get("music_policy") or None,
        )
        if card:
            write_json(card_path, card)
            return card_path, "按你的选择起草基调卡（存进项目）"

    if os.path.exists(card_path):
        return card_path, "用项目里的基调卡"

    # 项目里还没有卡：从模板库借一张，借完就落进项目，此后不再依赖模板库
    proj = read_json(os.path.join(pdir, "项目.json")) or {}
    names = [(proj.get("book_name") or "").strip()]
    for s in (proj.get("sources") or []):
        if isinstance(s, dict):
            p = s.get("path") or ""
            if p:
                names += [os.path.basename(p), os.path.splitext(os.path.basename(p))[0]]
    names = [n for n in names if n]
    try:
        tpl = tone_layer.load_tone()
        _key, card = tone_layer.tone_for_book(tpl, *names) if names else (None, None)
    except Exception:
        card = None
    if card:
        card = json.loads(json.dumps(card))          # 深拷贝，别把模板库的对象写脏
        card["match"] = list(dict.fromkeys(list(card.get("match") or []) + names))
        write_json(card_path, card)
        return card_path, "从模板库取了这本书的卡，已存进项目"
    return "auto", "项目里没有基调卡：按通用映射出稿（可在「风格基调编辑」里选一次）"


def _book_genre_class(pdir):
    """这本书的大风格（GENRE_CLASSES 的 key），读项目里的基调卡。

    只给场景默认性别判作用域用（女浴室在军旅书里也成立、舰桥在古装书里
    不成立）。卡里 genre_class 合法就直接用；没有卡就按 category 映射；
    都没有返回空串——调用方只启用不挑风格的场景组，不瞎套。
    """
    try:
        import tone_schema as TS
        card = read_json(os.path.join(pdir, "基调卡.json"))
        if isinstance(card, dict):
            gc = card.get("genre_class") or ""
            if gc in TS.GENRE_CLASSES:
                return gc
            cat = card.get("category")
            if isinstance(cat, list):
                cat = cat[0] if cat else ""
            gc = TS.class_of(cat or "")
            if gc:
                return gc
    except Exception:
        pass
    return ""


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

# 本地模型权重（按优先级）。只认 Qwen3.5-4B Q4_K_M（2026-11-26 定案）：
# 0.5B / 0.6B / 1.7B / 3.5B 小档与 Qwen3-4B-Instruct-2507 均已放弃。10→11 的
# 20 章端到端 A/B（角色标注四本 + 音效音乐判断层）证明 3.5 读得更准，前提是
# judge.py 的判定口径同步生效；serve.py 用 -rea off 关掉它的默认思考。
# 整条流水线（分析 + 判断）共用这一个服务，所以只留 4B 一档；
# 用户自己换模型仍走「设置 → 本地模型」手工指定路径。
_MODEL_FILES = ("Qwen3.5-4B-Q4_K_M.gguf",)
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


def _find_llm_assets(prefer=None):
    """返回 (llama-server 路径, gguf 路径)；缺任一则 (None, None)。

    prefer: 设置里手工指定的 `{"runtime": "...exe", "model": "...gguf"}`。
    指定的路径**存在就用它**（用户换自己下载的模型就靠这条）；
    指定了但文件不在，不当成错误——记一笔，继续按目录扫描兜底。
    """
    prefer = prefer or {}
    want_exe = (prefer.get("runtime") or "").strip()
    want_gguf = (prefer.get("model") or "").strip()
    dirs = _llm_candidates()
    # 手工指定的目录也纳入扫描范围（用户可能把模型放在任意盘）
    for p in (want_gguf, want_exe):
        if p:
            d = os.path.dirname(os.path.abspath(p))
            if d not in dirs:
                dirs.insert(0, d)

    gguf = want_gguf if (want_gguf and os.path.exists(want_gguf)) else ""
    if not gguf:                                  # 没指定 / 指定的不在了：找已知文件名
        for d in dirs:
            for name in _MODEL_FILES:
                p = os.path.join(d, name)
                if os.path.exists(p):
                    gguf = p
                    break
            if gguf:
                break
    # 2026-11-18：删除「取目录里第一个 .gguf」的兜底。产品已定案唯一支持 4B
    # （唯一真源 _MODEL_FILES）；该兜底会在 4B 缺失时静默回退到按字母序第一个权重
    # （当前正是已弃用的 0.6B），判断层质量断崖下降而用户无感知。
    # 用户换自己的模型仍走上面的 prefer 显式指定路径，不受此限制。
    if not gguf:
        return None, None

    if want_exe and os.path.exists(want_exe):
        return want_exe, gguf
    for d in dirs:
        for name in _SERVER_NAMES:
            p = os.path.join(d, name)
            if os.path.exists(p):
                return p, gguf
    return None, None


def _norm_endpoint(ep):
    """把用户填的地址收成 `.../v1`：只填主机名时补 /v1，填到 /chat/completions 就退回 /v1。"""
    ep = (ep or "").strip().rstrip("/")
    if not ep:
        return ""
    if ep.endswith("/chat/completions"):
        ep = ep[: -len("/chat/completions")]
    if not re.search(r"/v\d+[a-z0-9]*$", ep):
        ep += "/v1"
    return ep


def _llm_cfg(st=None):
    """读设置里的 llm 段；项目里若有「模型选择.json」（读入书稿后用户当场选的，
    未勾记住只写项目）就覆盖档位。读不到返回默认 ask，绝不让设置问题拦住出稿。
    """
    try:
        import settings as S
        llm = S.load()["llm"]
    except Exception:
        llm, S = {"mode": "ask", "local": {}, "remote": {}}, None
    pdir = getattr(st, "project_dir", "") if st is not None else ""
    if pdir:
        try:
            with open(os.path.join(pdir, "模型选择.json"), encoding="utf-8") as f:
                pick = json.load(f)
            if (pick or {}).get("mode") in ("remote", "local"):
                llm = dict(llm)
                llm["mode"] = pick["mode"]
        except Exception:
            pass
    return llm, S


def _effective_mode(llm):
    """把「设置档位 + 有没有 Key」收成实际后端：remote / local / off。

    用户 12-01 定：优先大模型；没有 API Key，或用户明确选本地，就走本地 4B；
    本地起不来才退规则（off 只在老设置里手工保留）。ask/auto 是「用户选择」档，
    页面在读入书稿后会按 Key 有无弹窗让用户定，定完写回 remote/local；
    若用户没定就跑到引擎（命令行直跑等），按同一条规则兜底：有 Key 云端、没 Key 本地。
    """
    mode = (llm or {}).get("mode") or "ask"
    if mode == "off":
        return "off"
    if mode == "local":
        return "local"
    remote = (llm or {}).get("remote") or {}
    ep = _norm_endpoint(remote.get("endpoint"))
    # Key 按服务商分开存：只看**当前这家**有没有。key_enc 是 settings.normalize
    # 维护的镜像，设置读失败走兜底时可能为空，所以 keys 表也查一遍。
    keys = remote.get("keys") if isinstance(remote.get("keys"), dict) else {}
    has_key = (bool(keys.get(ep)) or bool(remote.get("key_enc"))
               or bool(os.environ.get("MIGAO_API_KEY")))
    return "remote" if (ep and has_key) else "local"


def _probe_remote(endpoint, model, api_key, timeout=10.0):
    """云端可用性探测：发一条 max_tokens=1 的极小请求，一次验证地址 / Key / 模型名。

    只判「能不能跑通」，不判「答得好不好」——2xx 即通过。这样在真正开跑前就能发现
    Key 错、地址错、模型名不存在、限流或断网，而不是跑半小时才在日志尾巴看到成片失败。
    返回 (ok, reason)，reason 直接给用户看。
    """
    url = (endpoint or "").rstrip("/") + "/chat/completions"
    payload = {
        "model": model or "local",
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "temperature": 0,
        "stream": False,
    }
    # DeepSeek 默认开思考会把仅有的 1 个 token 烧在思维链上；这里只要 2xx，关掉更省。
    _m = (model or "").lower()
    if "deepseek.com" in url.lower() or _m.startswith("deepseek"):
        payload["thinking"] = {"type": "disabled"}
    # Hy4 flash 默认开思考：探活只要 2xx，但关掉可省 token、避免
    # 把 max_tokens=1 烧在思维链上（判断层同样按模型名认）。
    if _m.startswith("hy4") or _m.startswith("hunyuan"):
        payload["reasoning_effort"] = "no_think"
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    req = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            code = int(getattr(r, "status", 0) or 0)
            if 200 <= code < 300:
                return True, ""
            return False, "HTTP %d" % code
    except urllib.error.HTTPError as e:
        code = int(getattr(e, "code", 0) or 0)
        if code in (401, 403):
            return False, "Key 无效或无权限（HTTP %d）" % code
        if code == 404:
            return False, "地址或模型名不对（HTTP 404）"
        if code == 429:
            return False, "云端限流（HTTP 429）"
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:120]
        except Exception:
            pass
        return False, ("HTTP %d %s" % (code, detail)).strip()
    except Exception as e:
        return False, "连不上（%s）" % e


# 云端探测结果按进程缓存：同一步骤里 analyze / cast / judge 只探一次，
# 不重复花网络往返；探测失败就整步用本地 4B，不会跑一半又切回云端。
_REMOTE_PROBE = {}


def _remote_probe_cached(endpoint, model, api_key, timeout=10.0):
    key = (endpoint, model, hashlib.sha1((api_key or "").encode("utf-8")).hexdigest()[:8])
    hit = _REMOTE_PROBE.get(key)
    if hit is None:
        hit = _probe_remote(endpoint, model, api_key, timeout=timeout)
        _REMOTE_PROBE[key] = hit
    return hit


_RULE_FALLBACK_OK = [False]


def _confirm_rule_fallback(reason, st=None, ask=None):
    """两个模型都不可用时，询问用户后才允许按纯规则跑（用户 12-17 定）。

    不再静默降级：用户拒绝（或非交互环境无法询问）直接抛 EngineError 终止本步。
    ask 仅供自检注入；Windows 桌面弹出确认框，终端下走 input()。
    """
    if _RULE_FALLBACK_OK[0]:
        return True
    msg = ("云端大模型与本地 4B 都不可用（%s）。\n\n"
           "本次不会自动降级成纯规则结果。是否按「纯规则」继续出稿？\n"
           "（规则模式不运行判断层，质量会明显下降；选「否」请先修复模型）"
           % (reason or "原因未知"))
    env = (os.environ.get("MIGAO_RULE_FALLBACK") or "").strip().lower()
    if env in ("yes", "1", "true", "y", "是"):
        ok = True
    elif env in ("no", "0", "false", "n", "否"):
        ok = False
    elif ask is not None:
        ok = bool(ask(msg))
    elif sys.platform.startswith("win"):
        try:
            import ctypes
            IDYES = 6
            MB_YESNO, MB_ICONQUESTION = 4, 0x20
            r = ctypes.windll.user32.MessageBoxW(
                None, msg, "米稿声音坊", MB_YESNO | MB_ICONQUESTION)
            ok = (r == IDYES)
        except Exception:
            ok = False
    elif sys.stdin is not None and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
        try:
            ok = input(msg + "\n[y/N] ").strip().lower() in ("y", "yes", "是")
        except Exception:
            ok = False
    else:
        ok = False
    if not ok:
        raise EngineError(
            "云端与本地模型都不可用（%s），且未确认按纯规则继续，已停止。"
            "请修复模型后重试。" % (reason or "原因未知"))
    _RULE_FALLBACK_OK[0] = True
    if st is not None:
        try:
            st.push("已确认：本次按纯规则出稿（云端/本地模型均不可用，判断层不运行）")
        except Exception:
            pass
    return True


def _resolve_llm(st, quiet=False, force_local=False):
    """解析本次真正用哪个后端：remote / local / off，并走完降级链。

    云端探测失败 → 只要有本地 4B 就先走 4B；
    两个模型都不可用时**必须询问用户**，确认后才按纯规则跑（off），
    拒绝则抛 EngineError，绝不静默降级。

    返回 (mode, endpoint, model, api_key, timeout)。force_local=True 用于
    「云端跑到一半失败」的运行时重试：跳过探测直接起本地 4B。
    """
    global _LLM_PROC

    def say(msg):
        if not quiet and st is not None:
            try:
                st.push(msg)
            except Exception:
                pass

    llm, _S = _llm_cfg(st)
    mode = "local" if force_local else _effective_mode(llm)
    remote = llm.get("remote") or {}
    cloud_why = ""

    if mode == "off":
        # 老的 off 档：同样必须先问用户，不能因为历史设置就静默裸跑规则。
        _confirm_rule_fallback("模型档位被设为 off（旧设置）", st)
        return "off", None, "", "", 0

    if mode == "remote":
        ep = _norm_endpoint(remote.get("endpoint"))
        rmodel = remote.get("model") or "local"
        try:
            rtimeout = int(remote.get("timeout") or 400)
        except Exception:
            rtimeout = 400
        info = None
        if _S is not None:
            try:
                info = _S.key_info()
            except Exception:
                info = None
        key = info["real_key"] if info else ""
        if not key:
            key = os.environ.get("MIGAO_API_KEY", "")
        # 卡密：关键字决定真实接口，必须覆盖设置里的厂商地址，
        # 绝不能把 DS 的 Key 发到 HY 地址（或反过来）。
        if info and info.get("scheme") == "card":
            kw = info.get("keyword") or ""
            route = _S.key_route(kw)
            if not route:
                say("【云端不可用】卡密关键字「%s」不认识，已停止云端调用" % kw)
                mode = "local"
            else:
                ep = _norm_endpoint(route["endpoint"])
                rmodel = route["model"]
                say("米稿卡密：关键字 %s → %s（%s）"
                    % (kw, route["provider"], rmodel))
        if mode == "remote":
            say("云端大模型：%s（先探一下能不能连上）" % ep)
            ok, cloud_why = _remote_probe_cached(ep, rmodel, key, timeout=10.0)
            if ok:
                say("云端可用，按云端大模型跑")
                return "remote", ep, rmodel, key, rtimeout
            say("【云端不可用】%s；改用本地 4B（准确率会下降；想用云端请到「设置」核对 Key / 地址 / 模型名）"
                % cloud_why)
            mode = "local"

    # local：没 Key、用户明确选本地、或云端探测失败降级——三条都汇到这里。
    say("使用本地 4B：没填 API Key 或你选了本地模型；准确率低于云端大模型"
        "（身份词这类要看上下文的，实测约八成）。想更准可到「设置」填 API Key 改用云端。")
    endpoint = os.environ.get("MIGAO_LLM_ENDPOINT") or "http://127.0.0.1:8080/v1"
    if _llm_alive(endpoint):
        say("本地模型服务已在运行：%s" % endpoint)
        return "local", endpoint, "local", "", 400

    local = llm.get("local") or {}
    exe, gguf = _find_llm_assets(local)
    if local.get("model") and not os.path.exists(local["model"]):
        say("设置里的模型文件不在了：%s（改按自动查找）" % local["model"])
    if not exe:
        # 只支持 4B：找不到就明确告警，且必须经用户确认才转规则模式，
        # 绝不静默回退到 0.6B 等弃用档位或直接裸跑。
        # _find_llm_assets 在缺权重时返回 (None, None)，故运行时/权重两种缺失在此统一提示。
        if cloud_why:
            why = "云端不可用：%s；本机也没有 4B 模型" % cloud_why
        else:
            why = ("未找到可用的本地模型（运行时或唯一支持的 Qwen3.5-4B 权重缺失）；"
                   "请在「设置 → 本地模型」选下载源安装，或指定模型路径")
        say("【重要】" + why)
        _confirm_rule_fallback(why, st)
        return "off", None, "", "", 0

    try:
        port = int(urllib.parse.urlparse(endpoint).port or 8080)
    except Exception:
        port = 8080

    say("正在启动本地模型（%s）…" % os.path.basename(gguf))
    # 启动走统一降级链：端口被占 → 自动顺延；GPU 不可用 → 自动退纯 CPU。
    # 两条都在 `_launch_llm_with_fallback` 里，且每次降级都写进状态栏，
    # 不让用户在「换了显卡的老电脑」上看到「装好了却一直走规则模式」。
    _LLM_PROC, ep = _launch_llm_with_fallback(
        exe, gguf, port, timeout_s=180, st=st)
    if _LLM_PROC is not None and ep:
        return "local", ep, "local", "", 400
    say("本地模型启动失败（GPU 与 CPU 都没起来）")
    _confirm_rule_fallback("本地 4B 启动失败（GPU 与 CPU 都没起来）", st)
    return "off", None, "", "", 0


def _ensure_llm(st, quiet=False):
    """兼容旧调用：只要端点。降级链统一在 `_resolve_llm` 里。"""
    _mode, endpoint, _m, _k, _t = _resolve_llm(st, quiet=quiet)
    return endpoint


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


def _md_limit(md):
    """读建议文档头部声明的覆盖范围：0=全书，正整数=前 N 行，None=老文件（没写，按全书算）。"""
    try:
        with open(md, encoding="utf-8", errors="replace") as f:
            head = f.read(1200)
    except OSError:
        return None
    m = re.search(r"覆盖范围：前\s*(\d+)\s*行", head)
    if m:
        return int(m.group(1))
    if "覆盖范围：全书" in head:
        return 0
    return None


def _md_covers(md, limit_lines):
    """这份建议文档够不够用：要全书就必须是全书；只要求前 N 行时，全书或覆盖更多都算够。"""
    lim = _md_limit(md)
    if lim is None:
        return True          # 老版本产物一律按全书算，不因为升级就全量重跑
    if int(limit_lines or 0) <= 0:
        return lim == 0
    return lim == 0 or lim >= int(limit_lines)


def _sample_limit_lines(src_path, nch):
    """前 N 章的末行行号（1 起，与 `--limit-lines` 同一口径）。

    解析失败就返回 0＝不限制：宁可慢一点，也不能把样章切在章中间。
    """
    try:
        import parse_script_docx as PD
        data = PD.load_script(src_path)
        chs = data.get("chapters") or []
        if not chs:
            return 0
        i = max(0, min(int(nch or 1), len(chs)) - 1)
        pgs = chs[i].get("paragraphs") or []
        if not pgs:
            return 0
        ln = int(pgs[-1].get("line") or 0)
        return ln if ln > 0 else 0
    except Exception:
        return 0


def ensure_md(proj, src_path, pdir, st, limit_lines=0, md_name="建议文档.md", keep_llm=False):
    """建议文档.md：缺了就生成，源稿更新过也重生成。返回路径与是否本次生成。

    深度分析优先：找得到本地模型（llama-server + Qwen3.5-4B 权重）就用它通读正文判场景与情绪，
    找不到才降级 `--mode rule`，并在日志里说清。模型跑失败会自动回退规则模式重跑。
    模型任务用 `--narrow`（每行只选一个描述词、其余查表推导）：
    实测全书约 9 分钟（0.6B 时期数据；4B 约慢 3 倍），且覆盖率接近 100%；
    hybrid（每行输出多字段 JSON）要 70 分钟以上、还有大量空值，不适合当默认。
    端点可用环境变量 MIGAO_LLM_ENDPOINT 覆盖。

    limit_lines>0 时只分析前 N 行，md_name 另起一个文件名：样章评审走这条，
    3 章≈328 行只要 1–2 片，十几秒；全书 3 万行是 175 片、二十多分钟。两份 md
    各自落盘，评审改基调重跑直接复用，出稿（deliver）仍认全书那份。
    """
    md = os.path.join(pdir, md_name)
    fresh = os.path.exists(md) and mtime(md) >= mtime(src_path)
    # 已有 md 但它是「规则预筛」产物（比如上次跑的时候模型没起来），
    # 只要现在有模型就重做一遍——否则用户重装软件后点一次，拿到的还是旧规则稿，
    # 会以为「模型根本没生效」。反过来，md 已经是模型产物就不因为服务没起而降级。
    if fresh and _md_mode(md) != "rule" and _md_covers(md, limit_lines):
        st.push("建议文档已是最新，直接用")
        return md, False

    # 老式 .doc 是 OLE2 二进制，规则层 sfx_tool 不直接读它（保持规则层零改动，
    # 避免"引擎语义变化→建议文档必须重算"的闸门误伤）。在这里先转成同内容的
    # 临时 .txt（doc_reader 纯标准库提取，行号口径与 txt 分支一致），下游照常。
    # 临时文件放项目目录、固定名，mtime 对齐源稿，既不污染用户文稿目录也不会
    # 导致每次都判"源稿更新"而重算。
    ingest_src = src_path
    tmp_doc_txt = os.path.join(pdir, "_doc_ingest.tmp.txt")
    if os.path.splitext(src_path)[1].lower() == ".doc":
        try:
            import doc_reader
            lines = doc_reader.read_doc_text(src_path)
            with open(tmp_doc_txt, "w", encoding="utf-8", newline="\n") as _f:
                _f.write("\n".join(lines))
            os.utime(tmp_doc_txt, (os.path.getmtime(src_path), os.path.getmtime(src_path)))
            ingest_src = tmp_doc_txt
            st.push("已提取 .doc 正文（%d 行）用于规则识别" % len(lines))
        except Exception as _e:
            st.push("【重要】.doc 正文提取失败：%s；请另存为 .docx 后重试" % _e)
            raise

    base = [sys.executable, "-u", "sfx_tool.py", ingest_src, "--out", md, "--offline"]
    if int(limit_lines or 0) > 0:
        base += ["--limit-lines", str(int(limit_lines))]
    rule_argv = base + ["--mode", "rule"]
    # 与判断层/角色判定同一条降级链：云端探测不通 → 本地 4B → 都没有才规则。
    llm, _S = _llm_cfg(st)
    mode, endpoint, _tmodel, _tkey, _ttimeout = _resolve_llm(st)
    if endpoint:
        server_argv = base + ["--mode", "server", "--endpoint", endpoint]
        server_argv += ["--narrow"] if llm.get("narrow", True) else []
        if mode == "remote":
            remote = llm.get("remote") or {}
            if remote.get("model"):
                server_argv += ["--model-name", remote["model"]]
            if remote.get("timeout"):
                server_argv += ["--timeout", str(remote["timeout"])]
    else:
        server_argv = base + ["--mode", "server", "--endpoint", "", "--narrow"]

    # 密钥只进环境变量（命令行参数在任务管理器里可见）。
    # 只有实际走云端才带 Key；降级到本地 4B 时绝不能把云端 Key 递过去。
    child_env = {}
    if endpoint and mode == "remote" and _S is not None:
        try:
            child_env["MIGAO_API_KEY"] = _S.api_key()
        except Exception:
            child_env["MIGAO_API_KEY"] = ""

    if fresh and not endpoint:
        st.push("建议文档是规则模式产物；当前没有可用模型，先沿用（启动模型后可重做）")
        return md, False

    # stage 文案照实说读了多大范围：用户看到「片 75/175」才知道慢在哪；
    # 样章阶段就该写「只读样章前 328 行」，别让人以为又在读全书。
    _lim = int(limit_lines or 0)
    _stage_deep = ("深度分析：只读样章前 %d 行、判场景与情绪" % _lim) if _lim > 0 \
        else "深度分析：模型通读全书、判场景与情绪"
    _stage_rule = "基础识别：只读样章、分章节、标音效点" if _lim > 0 \
        else "基础识别：通读原稿、分章节、标音效点"
    try:
        if endpoint:
            st.flush(force=True, stage=_stage_deep, pct=SPAN["analyze"][0])
            try:
                run_stage(server_argv, st, _stage_deep,
                          *SPAN["analyze"], extra_env=child_env,
                          metrics_out=_metrics_tmp())
            except Exception as e:
                st.push("模型分析失败（%s）" % e)
                # 云端跑到一半失败：先试本地 4B，有就继续跑完，不直接掉到规则。
                # 这正是「云端失败只要有 4B 就先走 4B」对运行时失败的处理。
                retry_argv = None
                if mode == "remote":
                    lm, lep, _lm, _lk, _lt = _resolve_llm(st, force_local=True)
                    if lep:
                        st.push("云端中断，改用本地 4B 重跑这一步（准确率会下降）")
                        server_argv = base + ["--mode", "server", "--endpoint", lep]
                        server_argv += ["--narrow"] if llm.get("narrow", True) else []
                        retry_argv = server_argv
                if os.path.exists(md):
                    try:
                        os.remove(md)
                    except OSError:
                        pass
                ok = False
                if retry_argv:
                    st.flush(force=True, stage=_stage_deep, pct=SPAN["analyze"][0])
                    try:
                        run_stage(retry_argv, st, _stage_deep,
                                  *SPAN["analyze"], extra_env={},
                                  metrics_out=_metrics_tmp())
                        ok = True
                    except Exception as e2:
                        st.push("本地 4B 也没跑通（%s）" % e2)
                        if os.path.exists(md):
                            try:
                                os.remove(md)
                            except OSError:
                                pass
                if not ok:
                    st.push("回退规则模式重跑")
                    st.flush(force=True, stage=_stage_rule, pct=SPAN["analyze"][0])
                    run_stage(rule_argv, st, _stage_rule, *SPAN["analyze"])
        else:
            st.flush(force=True, stage=_stage_rule, pct=SPAN["analyze"][0])
            st.push("本次按规则模式出稿；要按正文做深度判断，可在「设置」里指定模型或填云端接口")
            run_stage(rule_argv, st, _stage_rule, *SPAN["analyze"])
    finally:
        if not keep_llm:
            _stop_llm()

    if not os.path.exists(md):
        raise EngineError("基础识别没有产出 " + md_name)
    return md, True


def _llm_alive(endpoint="http://127.0.0.1:8080/v1", timeout=1.2):
    """本地 llama-server 是否就绪（/models 能通即可）。任何异常都当不可用。

    注意：这个函数曾被定义两遍，后一个把传入的 /v1 当完整 URL 去请求，必然 404，
    于是「模型明明在跑却认不出」——每次 analyze 都自己再拉一个、绑不上端口，最后
    静默降级成规则模式（配乐段落为 0）。现在只保留这一处，且两种写法都认：
    传 /v1 或传 /v1/models 都能判对。
    """
    try:
        url = (endpoint or "").rstrip("/")
        if not url.endswith("/models"):
            url += "/models"
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return 200 <= int(getattr(r, "status", 0) or 0) < 300
    except Exception:
        return False


# ---------------------------------------------------------------- 本地模型启动
# 用户在别的电脑上装完即用，不能因为他换了显卡 / 8080 被占用就起不来。
# 两条降级必须自动完成，且**不许静默**：每次降级都往状态栏写一行，用户能看见。

_LLM_CTX = 8192                  # 与 serve.py 默认 -c 对齐，避免两条路结果不一致
_LLM_PORT_SPAN = 6               # 8080 起往后找几个，找满仍不行才放弃


def _llm_ctx():
    """本地模型上下文长度。与 `serve.py` 的 `-c` 默认值必须一致。"""
    try:
        return int(os.environ.get("MIGAO_LLM_CTX") or _LLM_CTX)
    except ValueError:
        return _LLM_CTX


def _llm_start_port():
    """起始端口：环境变量优先，否则 8080。只影响「自己拉起」，不影响「连已有服务」。"""
    ep = os.environ.get("MIGAO_LLM_ENDPOINT") or ""
    try:
        return int(urllib.parse.urlparse(ep).port or 8080)
    except Exception:
        return 8080


def _port_is_free(port, host="127.0.0.1"):
    """端口是否真的能拿来 bind。用 bind 探，不用 connect 探。

    这里踩过一个真坑：早先用 connect 探活，把「连接超时」也当成空闲。Windows 上
    某进程 bind+listen 却不 accept（backlog 塞满）时，connect 一定超时，于是引擎
    判定端口为空、再用 SO_REUSEADDR 抢占同一端口起服务；流量被原进程抢走，
    `_llm_alive` 永远 false，白等两轮 180 秒后退成规则模式。
    实测三种形态（只 bind / 正常 listen / listen 不 accept）：bind 全都返回
    10048「已被占用」，connect 有两种会超时误判。故 bind 是唯一可靠判据。
    """
    s = socket.socket()
    try:
        s.bind((host, int(port)))
        return True                        # 绑得上 = 真空闲
    except OSError:
        return False                       # 10048/10013 都算被占
    finally:
        try:
            s.close()
        except OSError:
            pass


def _llm_candidate_ports(start=None):
    """端口候选表：起始端口在前，其后依次顺延，用于 8080 被占用时自动换。

    不用 os.bind 试占：Windows 上这里没有 SO_REUSEADDR 语义，绑定能成功但服务
    真正 listen 时才报错，等于制造「看着有空其实不能用」的假阳性。直接 connect
    探活最准：连得上就是有人真的在听。
    """
    base = int(start if start is not None else _llm_start_port())
    out, seen = [], set()
    for i in range(max(1, _LLM_PORT_SPAN)):
        p = base + i
        if p in seen or p > 65535:
            continue
        seen.add(p)
        out.append(p)
    return out


def _pick_port(ports):
    """挑第一个空闲端口；全被占返回 None（调用方据此报错，而不是硬起失败）。"""
    for p in ports:
        if _port_is_free(p):
            return p
    return None


def _llm_server_cmd(exe, gguf, port, gpu=True):
    """构造 llama-server 参数。gpu=False 时纯 CPU 推理。

    GPU 参数是**唯一**在两次尝试间变化的东西：模型、端口、上下文、槽数必须完全
    一致，否则「降级后行为不同」根本没法对照。

    `-rea off` 与 `serve.py` 必须一致：Qwen3.5 是混合思考模型，不关思考时它会把
    token 全烧在 reasoning_content 上，正文回来是空串，判断层一条裁定都解析不到。
    此前这段只写在 serve.py 里、引擎自动拉起时漏了——手动起能跑、自动起却全空，
    正是「同一台机器两种结果」的来源。
    """
    cmd = [exe, "-m", gguf, "--host", "127.0.0.1", "--port", str(port),
           "-ngl", ("99" if gpu else "0"), "-c", str(_llm_ctx()), "-np", "1"]
    if os.path.basename(gguf).startswith("Qwen3.5"):
        cmd += ["-rea", "off"]
    return cmd


def _launch_llm_with_fallback(exe, gguf, start_port, timeout_s=180, st=None, _fake=None):
    """拉起本地模型，带两条自动降级。返回 (proc, endpoint)；失败 (None, "")。

    1. **端口被占** → 顺延下一个空闲端口，并在状态栏说明换了哪个。
    2. **GPU 启动失败** → 用 `-ngl 0` 纯 CPU 重试一次。这是老显卡 / 集显机器的
       唯一生路：仓库里的 runtime 是 Vulkan 版，显卡不支持就会在加载时退出，
       此前没有任何回退，用户看到的就是「装好了却永远走规则模式」。

    _fake 仅供测试：给一个假启动器路径，验证降级链本身跑得对。
    """
    def say(msg):
        if st is not None:
            try:
                st.push(msg)
            except Exception:
                pass

    ports = _llm_candidate_ports(start_port)
    port = _pick_port(ports)
    if port is None:
        say("本地模型：端口 %s 全被占用，无法启动服务" % ports[0])
        return None, ""
    if port != ports[0]:
        say("本地模型：端口 %d 已被占用，改用 %d" % (ports[0], port))

    log_path = os.path.join(HERE, "_llm_server.log")
    endpoint = "http://127.0.0.1:%d/v1" % port
    cwd = os.path.dirname(os.path.abspath(exe)) if exe else HERE

    for gpu in (True, False):
        cmd = _llm_server_cmd(exe, gguf, port, gpu=gpu)
        if _fake:
            # 测试：用 python + 假脚本，脚本里按 -ngl 的值决定成功还是失败
            cmd = [sys.executable, _fake_script_of(_fake)] + cmd[1:]
        label = "GPU(Vulkan)" if gpu else "纯 CPU"
        say("本地模型：正在启动（%s，端口 %d）…" % (label, port))
        try:
            # Popen 会把 fd 复制给子进程，父进程随后关掉自己的句柄不影响它继续写日志；
            # 用 with 保证不泄漏（每次降级都开一次，漏了就是两个句柄）。
            with open(log_path, "ab") as logf:
                proc = subprocess.Popen(cmd, cwd=cwd, stdout=logf,
                                        stderr=subprocess.STDOUT)
        except Exception as e:
            say("本地模型：启动进程失败（%s）" % e)
            return None, ""
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            time.sleep(1)
            if _llm_alive(endpoint, timeout=1.0):
                say("本地模型：已就绪（%s，端口 %d）" % (label, port))
                return proc, endpoint
            if proc.poll() is not None:
                break
        # 没起来 / 中途退出：收尸，不准留僵尸进程占端口
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        if gpu:
            say("本地模型：GPU 启动失败（显卡不支持 Vulkan 或驱动异常），"
                "自动改用纯 CPU 重试——会明显变慢，但能跑完")
        else:
            say("本地模型：纯 CPU 也启动失败，详见 _llm_server.log")
    return None, ""


def _fake_script_of(_fake):
    """测试辅助：_fake 传的是 {'script': '...'} 的 JSON，取脚本路径。"""
    try:
        return (json.loads(_fake) if isinstance(_fake, str) else _fake).get("script", "")
    except Exception:
        return ""


def _llm_target(st, quiet=False):
    """解析当前设置该连哪个模型：返回 (endpoint, model, api_key, timeout)。

    判断层与角色判定共用这一处口径，且与 `_resolve_llm` 同一条降级链：
    云端探测不通 → 本地 4B → 都没有才退回 (None, ...) 走规则。所以这里拿到的
    三元组永远与实际端点自洽——不会出现「本地端点 + 云端模型名」这种错配。
    """
    mode, endpoint, model, api_key, timeout = _resolve_llm(st, quiet=quiet)
    if mode == "off" or not endpoint:
        return None, "", "", 0
    return endpoint, model, api_key, timeout


def _llm_backend(st, max_tokens=1200, quiet=False):
    """按当前设置构造判断层 backend（与 judge.run_project 同一套口径）。

    只给「评审前判样章基调」用：评审页要显示这一章什么味，成品首条音乐段也
    要拿它定调。拿不到模型就返回 None，调用方跳过，不阻断评审。
    """
    endpoint, model, api_key, timeout = _llm_target(st, quiet=quiet)
    if not endpoint:
        return None
    try:
        import local_analyze as L
    except Exception:
        return None
    return L.LocalServerBackend(base_url=endpoint, model=model, api_key=api_key,
                                timeout=timeout, max_tokens=max_tokens)


def _judge_sample_moods(pdir, nch, st):
    """给样章判基调：评审页显示用，也让首条音乐段按这一章的味道定调。

    为什么放在评审前：章节基调以前只在出稿（判断层）时才判，于是评审页永远
    显示「模型没判这一章」，音乐行也拿不到基调——一段上百行的开场戏，分析阶段
    只要在中间读到一句「让人战栗」，整段就被判成恐惧，用户看到的就是
    「清晨阳光 + 惶恐、阴冷」（11-16 用户实测）。评审是用户唯一能改基调的地方，
    基调必须先于评审存在。

    只判样章那 1–3 章（每章一次模型调用），全书基调仍由出稿时的判断层负责。
    模型不在线就跳过：评审照出，只是基调留空、音乐行维持上游判断。
    """
    try:
        import judge
        import parse_script_docx as P
    except Exception as e:
        st.push("章节基调：跳过（%s）" % e)
        return
    proj = read_json(os.path.join(pdir, "项目.json"), {})
    primary = proj.get("primary") or 0
    sources = proj.get("sources") or []
    src = ""
    if sources and 0 <= int(primary) < len(sources):
        src = sources[int(primary)].get("path") or ""
    if not src and sources:
        src = sources[0].get("path") or ""
    if not src or not os.path.exists(src):
        st.push("章节基调：跳过（找不到主稿）")
        return
    try:
        data = P.load_script(src)
        chs = data.get("chapters") or []
    except Exception as e:
        st.push("章节基调：跳过（读稿失败 %s）" % e)
        return
    n = max(1, min(int(nch or 1), len(chs)))
    pairs = [(i, chs[i - 1]) for i in range(1, n + 1)]
    backend = _llm_backend(st)
    if backend is None:
        st.push("章节基调：模型不在线，本次不判（评审页基调留空，出稿时会再判）")
        return
    try:
        out = judge.judge_moods(pdir, pairs, None, backend, log=st.push)
    except Exception as e:
        st.push("章节基调：判失败（%s），评审页基调留空" % e)
        return
    if out:
        st.push("章节基调：" + "；".join(
            "第 %d 章 %s" % (no, judge.get_mood(pdir, no)) for no in sorted(out)))


def step_analyze(ctx, st):
    """样章阶段的基础识别：只读前 N 章，不碰全书。

    全书 3 万行要切 175 片、二十多分钟，而评审只看前几章——先读全书再让用户
    审 3 章，等于白烧一遍算力，出稿时还得再读一次。全书那份留给 deliver：
    用户确认样章之后，才值得花那二十多分钟。
    """
    # ctx = (proj, src, src_path, pdir)；ensure_md 要的是 (proj, src_path, pdir, st)。
    # 这里以前写成 ctx[:3]，把 src（一个 dict）当成了 src_path、把 src_path 当成了
    # 项目目录，分析步骤必然 TypeError。
    proj, _src, src_path, pdir = ctx
    nch = int((proj.get("settings") or {}).get("sample_chapters") or 1)
    nch = max(1, min(nch, 3))
    md, _ = ensure_md(proj, src_path, pdir, st,
                      limit_lines=_sample_limit_lines(src_path, nch),
                      md_name="建议文档_样章.md")
    st.push("本次只分析样章前 %d 章；全书等你在评审页确认后，出稿时一次读完" % nch)
    st.done(md=md)


def _carry_manual(result, old):
    """把上一轮用户改过的块搬回新结果：重判不该把人工意见冲掉。

    只搬 source=人工 且 pred 与原判断不同的那些——那才是他真正动过手的地方。
    返回搬了几处，用来在日志里说清。
    """
    if not old:
        return 0
    n = 0
    for title, och in (old.get("chapters") or {}).items():
        nch = (result.get("chapters") or {}).get(title)
        if not nch:
            continue
        for ln, ob in (och.get("blocks") or {}).items():
            if ob.get("source") != "人工":
                continue
            nb = (nch.get("blocks") or {}).get(ln)
            if nb is None or nb.get("pred") == ob.get("pred"):
                continue
            nb["pred"] = ob.get("pred")
            nb["source"] = "人工"
            nb["auto"] = True
            n += 1
    return n


def write_deliverables(ctx, data, result, tab, st):
    """出三份成品：画本 / 角色表（xlsx）/ 演员录制清单。

    不调模型、不改判定，读一遍数据重写一遍——所以随时可以重跑。页面里改完
    角色表点「同步到文稿」走的就是这里，重复跑结果相同（幂等）。
    """
    import role_render as RR
    import voice_ann as VA
    import actor_cast as AC
    import role_ledger as RL
    import role_assign as RA

    proj, src, src_path, pdir = ctx

    # 出稿兜底：判定期拿不准的行留在「未定」，但给了 suggest（规则或交替推断
    # 给出的人）。配音拿到一句没有前缀的对白等于漏句，比给一个可能不准的名字
    # 严重得多（用户 12-01：「对白是不能漏掉的，漏掉就会产生严重误判」）。
    # 这里只补空位，已经判好的一个字不动。
    filled_by_suggest = 0
    # 身份词不是人名：suggest 里残留的「魔女/国王」不能补回 pred，补上去就是把
    # 类名当成一个角色写进画本（用户 12-02 定的口径：优先人名）。
    _idw = RA._ident_words()
    for _ch in (result.get("chapters") or {}).values():
        for _b in (_ch.get("blocks") or {}).values():
            if not isinstance(_b, dict):
                continue
            _p = str(_b.get("pred") or "").strip()
            if _p and _p != "未定":
                continue
            _s = str(_b.get("suggest") or "").strip()
            if not _s or _s == "未定" or _s in _idw:
                continue
            _b["pred"] = _s
            _b["pred_src"] = "suggest"      # 角色表据此打星号，别当成判定过的
            _b["source"] = _b.get("source") or "建议"
            filled_by_suggest += 1
    if filled_by_suggest:
        st.push("对白补位：%d 句原来没有明确归属，按上下文建议补上了说话人"
                "（要改到「样章对白检查」里逐句看）" % filled_by_suggest)
    # 爵位泛称归一：「伯爵」和「卡文迪许伯爵」是同一个人的两种叫法。判定期按
    # 「说过话就是角色」的口径把两者都留了，出稿前必须并掉，否则角色表里挂着
    # 一个身份词、配音还以为是另一个人（用户 12-01）。
    try:
        merged_ranks = RR.merge_rank_generic(result)
        if merged_ranks:
            st.push("身份词归一：" + "、".join("%s → %s" % (a, b)
                    for a, b in merged_ranks[:8]) + "（画本与角色表已按这个出）")
    except Exception as _e:
        st.push("身份词归一没跑成（%s），这次先按原样出" % _e)

    out_dir = os.path.dirname(src_path)
    base = source_label(proj, src)
    painted = os.path.join(out_dir, base + "_画本.docx")
    table = os.path.join(out_dir, base + "_角色表.xlsx")
    final = os.path.join(out_dir, base + "_画本_音效标注.docx")

    # 先确认文稿没被 Word/WPS 打开：三份里只要有一份开着，就整体不动，
    # 免得写了两份、第三份失败，用户拿到一半新一半旧的结果。
    _locked = [os.path.basename(p) for p in (painted, table, final)
               if os.path.exists(p) and RR.office_locked(p)]
    if _locked:
        raise EngineError(
            "这些文稿正在 Word 或 WPS 里打开：%s。请先关闭它们，再点「同步到文稿」。"
            % "、".join(_locked))

    # 演员是后补的：分配单独存「演员分配.json」，这里现并，改人不用重判。
    actor_map = {}
    try:
        _ac = AC.load(pdir)
        if _ac.get("assign"):
            actor_map = AC.expand(_ac["assign"], AC.cast_index(result),
                                  aliases=AC.alias_table(pdir))
            _as = AC.stats(result, _ac["assign"])
            st.push("演员分配：%d 个角色已指派（%d 位演员%s），写进画本前缀、角色表与录制清单"
                    % (_as["assigned"], _as["actors"],
                       "，含龙套分组 %d 组" % _as["groups"] if _as["groups"] else ""))
    except Exception as e:
        st.push("演员分配没读出来（%s）：这一稿先不带演员，改好再出一次即可" % e)
    # 配色存项目色表：用户改一次名，全书这个人的底色不能跟着变。
    try:
        colors = RR.color_map(result, RL.load(pdir))
        RL.ensure(pdir, colors)
    except Exception:
        colors = RR.color_map(result)
    # 性别：判定缓存里这一列长期是空的，但原稿每句前缀都写着 -男/-女，
    # 扫出来存进「角色性别.json」，用户在表格里改的也认这份。
    try:
        found = RR.scan_genders(data)
        if not found and src_path.lower().endswith((".docx", ".odt")):
            found = RR.scan_genders_docx(src_path)
        genders = RL.merge_genders(pdir, found)
    except Exception:
        genders = {}

    # 原文写错的名字（同字换位／同音异写）已在对应表里并回正名：每一处都贴一条
    # Word 批注说明「原文是什么、为什么改」，正文一个字不改，用户可自行决定改回。
    notes, forms = [], []
    try:
        import role_alias as RAL
        if tab is not None:
            bad = RAL.bad_map(tab)
            notes = RAL.variant_notes(data, bad)
            forms = sorted({r.get("form") for v in bad.values() for r in v})
    except Exception:
        notes, forms = [], []
    # 小传：角色表是给配音看的，「青年 · 嘴上刻薄下手留三分 · 北境卫队队长」
    # 比一句原文摘录好找感觉。判完角色时写进「角色档案.json」，这里只读。
    # 画本的角色清单表也要用它当「角色描述」，所以要先读、再出画本。
    try:
        import role_profile as RP
        profiles = RP.load(pdir).get("roles") or {}
    except Exception:
        profiles = {}
    # 手工角色合并只改出稿副本（role_rows 也按同一张表归并），不动角色判定缓存；
    # 用户在页面点「分离」后，下次出稿自动恢复。
    if tab is not None:
        result = RR.canonical_result(result, tab)
        actor_map = RR.canonical_map(actor_map, tab)
        colors = RR.canonical_map(colors, tab)
        genders = RR.canonical_map(genders, tab)
        profiles = RR.canonical_map(profiles, tab)
    if RR.can_preserve_docx(src_path):
        n = RR.write_painted_docx(src_path, result, painted, comments=notes,
                                  actors=actor_map, colors=colors, genders=genders)
    else:
        # txt/md/doc/odt 没有可保真的 OOXML 底本，按画本格式重排（章标题 +
        # 角色清单表 + 对白整体上色 + 微软雅黑）。
        n = RR.write_painted_flat_docx(data, result, painted, comments=notes,
                                       actors=actor_map, colors=colors,
                                       genders=genders, profiles=profiles)
    m = RR.write_role_xlsx(result, table, tab, actors=actor_map, colors=colors,
                           genders=genders, profiles=profiles)
    # 界面做字符级选段要用完整行文本；角色判定缓存里的 text 只留了前 160 字。
    # 这一步在命中缓存时也会跑：用户改过标注、没改原文，照样能重新导出清单。
    texts = {}
    for ch in data["chapters"]:
        recs = ((result.get("chapters") or {}).get(ch.get("title")) or {}).get("blocks") or {}
        for p in ch.get("paragraphs") or []:
            ln = str(p.get("line"))
            if ln in recs:
                texts[ln] = p.get("clean") or p.get("text") or ""
    VA.save_texts(pdir, texts)
    anns = VA.load(pdir)
    # 录制清单是过程材料，不是给源稿目录的第四份成品；放在项目目录里随项目走。
    recording = os.path.join(pdir, "演员录制清单.csv")
    k = VA.write_recording_csv(result, anns, recording, actors=actor_map)
    proj.setdefault("files", {})["画本.docx"] = painted
    proj["files"]["角色表.xlsx"] = table
    proj["files"]["演员录制清单.csv"] = recording
    proj["cast_all"] = True
    write_json(os.path.join(pdir, "项目.json"), proj)
    st.push("画本写入 %d 个角色前缀；角色表 %d 人；选段标注 %d 条" % (n, m, k))
    if notes:
        st.push("原文有 %d 处名字写法与全书不一致（%s），已在画本对应段落贴批注，"
                "写明原文写法与判断依据；正文未改" % (len(notes), "、".join(forms)))
    # 音效标注稿是另一条链（render_docx 在改稿上插建议行），它的前缀直接沿用
    # 原稿，所以补了演员之后必须单独改一次。不然同步完画本是【德亚-张三-男】、
    # 交付稿还是【德亚-男】，同一个角色两种写法，配音拿到会以为是两个人。
    # 这里只改前缀不重出：重出要跑一遍配乐与音效规则（分钟级），而用户此刻
    # 只是想让名字跟上。
    if os.path.exists(final) and (actor_map or genders):
        try:
            _fn = RR.rewrite_labels_docx(final, actor_map, genders)
            st.push("音效标注稿：%d 处对白前缀已带上演员" % _fn if _fn
                    else "音效标注稿：前缀已经是最新的，没有改")
        except Exception as e:
            st.push("音效标注稿的前缀没改成（%s）：关掉 Word 再同步一次，"
                    "或下次出稿会自动带上" % e)
    return {"painted": painted, "table": table, "recording": recording,
            "prefixes": n, "roles": m, "annotations": k}


def step_render(ctx, st):
    """只重出成品，不重判：页面里改完角色表（演员、性别、改名）点同步走这里。

    判定缓存一行不动——改名改性别是台账上的事，重开一次窗口、重判一次都不该
    把用户改过的东西抹掉。判完之后成品已存在时，这一步只做覆盖写。
    """
    import parse_script_docx as PD
    import role_assign as RA

    proj, src, src_path, pdir = ctx
    # 这里不能用 RA.load：它按规则版本号校验，v11 以前判的项目会被判成「没有」。
    # 同步只读 pred / cast，旧格式里这些字段都在；为了改一次演员就让用户重判
    # 254 章不合理，所以宽松读，版本差只在日志里说一句。
    cache = os.path.join(pdir, RA.CACHE_NAME)
    if not os.path.exists(cache):
        raise EngineError("还没有角色判定：先在「角色确认」里跑一次，判完才能出画本")
    result = read_json(cache)
    if not isinstance(result, dict) or not (result.get("chapters") or {}):
        raise EngineError("角色判定文件读不出来（%s）：到「角色确认」点一次重判" % cache)
    if str(result.get("version") or "") != str(RA.VERSION):
        st.push("这份角色判定是旧版规则判的（v%s，当前 v%s）：按现有结果出，"
                "要更准请到「角色确认」点一次重判" % (result.get("version"), RA.VERSION))
    if proj.get("cast_all") is False:
        raise EngineError(
            "角色判定还只做了样章：到「样章对白检查」页底点「全书还没判 · 现在判完」，判完再同步")
    st.push("读原稿与角色判定")
    data = PD.load_script(src_path)
    fp = RA.fingerprint(data)
    if result.get("fp") and result["fp"] != fp:
        st.push("原稿改过了：画本按新原文重出，角色判定仍是上一轮的（要重新认人请点「全书重判」）")
    tab = None
    try:
        import role_alias as RAL
        tab = RAL.Table(os.path.join(pdir, "角色别名.json"))
    except Exception:
        tab = None
    # 建议人选随同步刷新：老项目没重判过也有（不给建议就得 275 处逐行点下拉）。
    # 只补台账，不改任何归属，也不连模型。
    if tab is not None and getattr(tab, "generic", None):
        try:
            import generic_spot as GS
            if GS.suggest(tab.generic, result, data):
                tab.save()
        except Exception as e:
            st.push("身份称呼建议没算成：%s" % e)
    # 「补全档案」通道：页面写了标记文件才判（性别/小传），判完照常重写成品。
    # 平时同步不走这里，所以「同步到文稿」仍然是秒级、不连模型。
    # 旧的「补判性别.json」继续认，免得还在跑的旧页面失效。
    gres = {}
    for _mk in ("补全档案.json", "补判性别.json", "补写小传.json"):
        marker = os.path.join(pdir, _mk)
        if not os.path.exists(marker):
            continue
        try:
            os.remove(marker)
        except OSError:
            pass
        want = {"补写小传.json": ("samples", "bio")}.get(_mk, ("gender", "samples", "bio"))
        gres = profile_pass(ctx, data, result, st, want=want) or {}
    out = write_deliverables(ctx, data, result, tab, st)
    _stop_llm()
    st.done(data=os.path.join(pdir, RA.CACHE_NAME), **gres, **out)


def profile_pass(ctx, data, result, st, pct=None, want=None):
    """角色档案：判性别 + 取原文段落 + 写小传。

    这三样角色判定都不管，但角色表和配音要用：
      · 性别——纯文本工程没有【角色-男】前缀，cast.gender 一直是空串；
      · 原文段落——用户判断「这人到底是谁」要看原话，不是模型转述的一句；
      · 小传——年龄段/性格一句话/身份一句话，配音照着找感觉。

    为什么合成一趟：三样都要遍历全书、都要模型（小传要），分开跑就是三次调用。
    为什么不单开 --step：外壳的 step 白名单编在 exe 里，加一步就要重编整个外壳
    （zig 全量重编，实测 25 分钟跑不完）。走 render 的标记通道只动引擎脚本。

    want 可只做其中几样：("gender",), ("samples","bio") 等，默认全做。
    返回 {'genders':n,'unknown':k,'bios':n,'bios_missing':k,'samples':n}
    """
    import role_gender as RG
    import role_ledger as RL
    import role_profile as RP
    import role_render as RR

    proj, src, src_path, pdir = ctx
    lo, hi = pct or SPAN.get("render", (4, 96))
    want = tuple(want or ("gender", "samples", "bio"))
    out = {"genders": 0, "unknown": 0, "bios": 0, "bios_missing": 0, "samples": 0}

    # 原稿前缀是确定事实，先并进来：模型就不会去猜它，也不会盖掉它。
    _pre = RR.scan_genders(data)
    if not _pre and src_path.lower().endswith((".docx", ".odt")):
        _pre = RR.scan_genders_docx(src_path)
    if _pre:
        RL.merge_genders(pdir, _pre)
        st.push("原稿前缀里读到 %d 人的性别" % len(_pre))

    names = RG.cast_names(result)
    if not names:
        return out

    # 原文段落本地取，几秒；每次重取（书改过，样本就该跟着变）。
    smap = RP.samples(data, names)
    if "samples" in want:
        RP.attach_samples(pdir, smap)
        out["samples"] = len([n for n in smap if smap[n]])

    _be = [None]

    def backend():
        if _be[0] is None:
            _be[0] = _llm_backend(st, max_tokens=600, quiet=True)
        return _be[0]

    if "gender" in want:
        # 自称先落，且**无条件**执行：性别已经齐了的工程也要过一遍，否则
        # 模型早先判错的人（画女硬说男）永远不会被纠正。
        _nf = RG.apply_claims(pdir, result)
        if _nf:
            st.push("按本人自述更正了 %d 人的性别" % _nf)
        asked = RG.asked(pdir)
        # 「问过但没线索」的不再烧调用；但代称/姓名这类本地新规则能定的要补上，
        # 一次调用都不用（12-01 女侍者、12-04 代称/英文名都曾被永远跳过）。
        _local = RG.resolve_asked(pdir, data, names)
        if _local:
            st.push("按代称/姓名补上 %d 人的性别（模型未再调用）" % len(_local))
        known = RL.load_genders(pdir)
        todo = [n for n in names if n not in known and n not in asked]
        if asked:
            st.push("另有 %d 人模型看过原文确实没线索（不重复问，表里直接填）"
                    % len([n for n in names if n in asked and n not in known]))
        if not todo:
            st.push("性别已经齐了，不用再判")
        else:
            st.push("判 %d 人的性别（已有 %d 人），云端/本地按设置走" % (len(todo), len(known)))

            def gprog(done, total, who):
                st.stage = "判性别 %d/%d（%s）" % (done, total, who)
                st.flush(force=True, pct=lo + (hi - lo) * 0.4 * done / max(1, total))

            n, unk = RG.run(pdir, data, todo, backend(), progress=gprog,
                            log=st.push, result=result, all_names=names)
            out["genders"], out["unknown"] = n, len(unk)

    if "bio" in want:
        miss = RP.missing(pdir, names)
        if not miss:
            st.push("小传已经齐了，不用再写")
        else:
            st.push("给 %d 人写小传（年龄 / 性格 / 身份）" % len(miss))
            smiss = {n: (smap.get(n) or []) for n in miss}
            need = [n for n in miss if smiss.get(n)]

            def bprog(done, total, who):
                st.stage = "写小传 %d/%d（%s）" % (done, total, who)
                st.flush(force=True,
                         pct=lo + (hi - lo) * (0.4 + 0.6 * done / max(1, total)))

            res = {"bios": {}, "failed": 0}
            if need:
                res = RP.judge({n: smiss[n] for n in need}, backend(), progress=bprog)
            got = dict(res.get("bios") or {})
            # 名字自带的年龄（老者/少年/长老）兜底；性格与身份不猜。
            for n, b in RP.rules(miss).items():
                got.setdefault(n, b)
            RP.apply(pdir, got, smiss, src="model")
            out["bios"] = len(got)
            out["bios_missing"] = len(RP.missing(pdir, names))
            if res.get("failed"):
                st.push("小传有 %d 批没连上模型，这些人先留空，可在角色表里手填"
                        % res["failed"])
    _stop_llm()
    return out






def step_cast(ctx, st):
    """角色标注：规则写确定块，模型只给预选，其余按回合留给人工确认。"""
    import parse_script_docx as PD
    import role_assign as RA
    import role_render as RR
    import voice_ann as VA

    proj, src, src_path, pdir = ctx
    st.push("角色确认：读取原稿与角色表")
    data = PD.load_script(src_path)
    apply_text_metrics(proj, pdir, src_path, data, st)
    fp = RA.fingerprint(data)
    cached = RA.load(pdir)
    # 角色名册一律全书判（用户 12-01 明确：一添加文档就马上跑全书获取角色）。
    # 只判一两章的角色表没有确认价值——用户看到的永远是第一章那几个人，
    # 「角色确认」这一步等于白做。11-28 那次「样章不读全书」只该管深度分析
    # （sfx_tool 那 3 万行），不该把角色判定一起缩到样章。
    # 真要退回样章（本地 4B 调试用），显式写 settings.cast_scope="sample"。
    _set = proj.get("settings") or {}
    _want_all = (_set.get("cast_scope") or "all") == "all"
    _nch = max(1, min(int(_set.get("sample_chapters") or 1), 3))
    scope = None if _want_all else list(range(min(_nch, len(data["chapters"]))))
    scope_titles = ([c["title"] for c in data["chapters"]] if scope is None
                    else [data["chapters"][i]["title"] for i in scope])
    # 旧版规则判的缓存也直接命中：版本升级不等于「用户要求重判」。
    # 只有原文变了（fp 不符）或判章范围变了才重算；要按新规则重判，
    # 由用户自己在页面点「重判全书」（settings.cast_force=true 一次性生效）。
    _force = bool((_set or {}).get("cast_force"))
    if _force:
        # 一次性开关：决定重算的这一刻就清掉，不等跑完——否则中途失败会在
        # 之后每次跑角色确认时都重算全书一遍。
        _set.pop("cast_force", None)
        proj["settings"] = _set
        try:
            write_json(os.path.join(pdir, "项目.json"), proj)
        except Exception:
            pass
    if (cached and not _force and cached.get("fp") == fp
            and (cached.get("scope") or []) == scope_titles):
        result = cached
        _ver = str(cached.get("version") or "")
        if _ver and _ver != str(RA.VERSION):
            st.push("沿用上一版规则（v%s）判的角色结果（当前规则 v%s）；"
                    "要按新规则重判，点「角色确认」页的「重判全书」" % (_ver, RA.VERSION))
        else:
            st.push("命中既有角色判定（原文未变，不重算）")
    else:
        # 角色判定也要能用模型：应用自己把本地模型拉起来，用户不需要先开终端。
        # 找不到模型就退回规则 + 回合推断，流程照走，只是预选少一些。
        # 与判断层同一条降级链：云端探测不通 → 本地 4B → 都没有才规则。
        cast_mode, server, _cm, _ck, _ct = _resolve_llm(st, quiet=True)
        if not server:
            st.push("已确认按纯规则继续：本次只跑规则与回合推断，其余留给你在复核界面改")
        # 云端模式必须走统一后端：它带 Authorization 与设置里的模型名。
        # 以前这里把 endpoint 直接塞给 role_assign._chat，请求头没有 Key、
        # 模型名固定写 "local"，云端一次都调不通，还被 except 静默吞掉。
        backend = _llm_backend(st, max_tokens=600, quiet=True) if server else None
        done = [0]
        total = max(1, len(scope_titles))

        def progress(title, stats):
            done[0] += 1
            st.stage = "角色确认：规则锚点 + 整段填空"
            st.flush(force=True, pct=SPAN["cast"][0]
                     + (SPAN["cast"][1] - SPAN["cast"][0]) * done[0] / total)
            st.push("第 %d/%d 章 %s：规则 %d、模型建议 %d"
                    % (done[0], total, title, stats["rule"], stats["model"]))

        # 对应表跟项目走：同一个人的多种叫法（真名/称谓/「穿红衣的男人」）
        # 归到一个人，写回 pdir 供页面改。
        result = RA.assign(data, server=server, backend=backend, chapters=scope,
                           progress=progress,
                           alias_path=os.path.join(pdir, "角色别名.json"),
                           roster_path=pdir,
                           genre_class=_book_genre_class(pdir))
        _st = result.get("stats") or {}
        # 云端整步失败（不是个别批）：只要本机有 4B，就改用 4B 再跑一遍，
        # 而不是把角色预选直接退回规则（用户 12-01 定）。个别批失败不动，
        # 那种情况云端仍然可用，重跑整本不划算。
        if _st.get("model_fail") and not _st.get("model") and cast_mode == "remote":
            _lm, lep, _lmm, _lk, _lt = _resolve_llm(st, force_local=True)
            if lep:
                st.push("云端角色判定没跑通，改用本地 4B 重跑一遍（准确率会下降）")
                try:
                    import local_analyze as L
                    _lb = L.LocalServerBackend(base_url=lep, model="local", api_key="",
                                               timeout=400, max_tokens=600)
                    result = RA.assign(data, server=lep, backend=_lb, chapters=scope,
                                       progress=progress,
                                       alias_path=os.path.join(pdir, "角色别名.json"),
                                       roster_path=pdir,
                                       genre_class=_book_genre_class(pdir))
                    _st = result.get("stats") or {}
                    cast_mode = "local"
                except Exception as _e2:
                    st.push("本地 4B 也没跑通（%s）" % _e2)
            else:
                st.push("云端没跑通，本机也没有可用的 4B，本次按规则结果继续")
        if _st.get("model_fail"):
            if not _st.get("model"):
                # 一次都没成功：这基本就是鉴权/地址/模型名错了，必须让用户看见。
                st.push("【模型没跑通】本步的模型调用全部失败（%d 批），已退回规则结果。"
                        "原因：%s。请到「设置」核对 API 地址、模型名与 Key"
                        % (_st["model_fail"], _st.get("llm_error") or "未知"))
            else:
                st.push("模型有 %d 批没返回（已跳过，其余照常）：%s"
                        % (_st["model_fail"], _st.get("llm_error") or "未知"))
        if _st.get("group"):
            st.push("群体声部：%d 处补成「众X」（叙述里有士兵们/众人等复数旁证）"
                    % _st["group"])
        if backend is not None and not getattr(backend, "grammar_ok", True):
            if _st.get("roster_model"):
                st.push("角色名册已由云端整体判断：归并 %d、剔除 %d（只改角色表，"
                        "台词归属没动；可在角色表/对应表纠正）"
                        % (_st.get("roster_merge", 0), _st.get("roster_drop", 0)))
            elif _st.get("roster_fail"):
                st.push("【名册复核没跑通】%s——本次角色名册按规则结果，"
                        "可在角色表页自行纠正" % (_st.get("roster_error") or "模型无返回"))
            elif _st.get("roster_cached"):
                st.push("角色名册沿用上次云端判断（原文未变，不重复调用）")
        result["fp"] = fp
        result["scope"] = scope_titles
        _n_carry = _carry_manual(result, cached)
        if _n_carry:
            st.push("保留了上次你改过的 %d 处，没被这次重判覆盖" % _n_carry)
        RA.save(pdir, result)

    # 用户可能在页面上改过对应表：命中缓存时也按表重新应用一遍（幂等）。
    # 对应表是「谁是谁」的唯一真源，不能因为没重算判定就忽略用户的改动；
    # 反过来，规则也得在这里再跑一次——否则老项目命中缓存后，新加的错字归并
    # 永远进不了表，画本里也就没有那条批注。
    tab = None
    try:
        import role_alias as RAL
        tab = RAL.Table(os.path.join(pdir, "角色别名.json"))
        # 跨章特征合并要用模型比对两段原文，所以这里要拿后端；拿不到就只做规则档。
        _fm_be = None
        try:
            _fm_be = _llm_backend(st, max_tokens=40, quiet=True)
        except Exception:
            _fm_be = None
        ast = RAL.resolve({"chapters": result.get("chapters") or {}}, data, tab,
                          save=True, structural=False, backend=_fm_be,
                          feat_log=st.push)
        if ast.get("variant"):
            st.push("原文有 %d 种名字写法与全书不一致（同字换位／同音），已并到正名，"
                    "正文未改" % ast["variant"])
        if ast.get("feat_merged"):
            st.push("跨章同特征合并：%d 个只有代称的角色，后面出现真名后并了过来"
                    % ast["feat_merged"])
        if tab.unresolved:
            st.push("有 %d 个称呼还不能确定是谁（%s），已记下；"
                    "后续出现自我介绍等证据会自动合并，也可以在页面上指定"
                    % (len(tab.unresolved), "、".join(tab.unresolved[:3])))
    except Exception:
        tab = None

    # 身份称呼按**位置**判：魔女/伯爵/教宗是类名，一本书里往往好几个人共用。
    # 词级对应表只收专名变体，这里只记「哪章哪行的这一处指谁」。样章阶段只
    # 登记不裁决——样章里通常只有一个魔女，规则会算出「全书唯一」，反而错得更彻底。
    if tab is not None:
        try:
            import generic_spot as GS
            spots = GS.collect(data, scope)
            tab.generic = GS.merge(getattr(tab, "generic", {}) or {}, spots)
            n_spot = sum(v["total"] for v in GS.stats(tab.generic).values())
            if n_spot and scope is None:
                backend = _llm_backend(st, max_tokens=48, quiet=True)
                # 本地 4B 判身份称呼不可信，12-02 实测两轮：把这 400 处里「原文
                # 没写名字」的 16 处判成主角德亚.卡文迪许（只对 2 处），因为它
                # 不知道「这一章德亚在牢里挨抽」。所以本地档**根本不问模型**，
                # 只落原文证据：写明名字的、等同声明的、词级/章内唯一的。
                # 判不准就不判——留未定是能看见的，搬错人是悄悄错的。
                _u0 = (getattr(backend, "url", "") or "").lower() if backend else ""
                _local0 = bool(backend) and ("127.0.0.1" in _u0 or "localhost" in _u0)
                if backend is None or _local0:
                    GS.judge(result, data, tab.generic, None)
                    _rule_n = sum(1 for it in (tab.generic or {}).values()
                                  for r in (it or {}).values()
                                  if r.get("src") == "rule")
                    st.push("身份称呼：本地档只用原文证据（%d 处写明名字），"
                            "判不准的留空给你在角色确认页指定" % _rule_n)
                else:
                    def _spot_progress(done, failed, who, _rec):
                        if done % 10 == 0:
                            st.stage = "角色确认：身份称呼逐处判定 %d 处" % done
                            st.flush(force=True, pct=SPAN["cast"][1])
                            st.push("身份称呼：已逐处判 %d 处（当前 %s）" % (done, who))
                    jr = GS.judge(result, data, tab.generic, backend,
                                  progress=_spot_progress)
                    st.push("身份称呼：逐处判了 %d 处%s"
                            % (jr["called"], ("，%d 处连不上模型" % jr["failed"])
                               if jr["failed"] else ""))
            elif n_spot:
                st.push("身份称呼：样章里先登记 %d 处，不裁决；全书判完再按上下文逐处判" % n_spot)
            ap = GS.apply(result, data, tab.generic)
            if ap["filled"]:
                st.push("身份称呼：写回 %d 行对白归属（只补原本没定的行）" % ap["filled"])
            # 纯对白行没有叙述可采，台账登记不到，只能靠「整词只指一人」这一
            # 事实改名（12-02：身份词不当角色名，显示用角色名字）。这是规则，
            # 与模型档位无关，本地档也跑。
            _bu = GS.bind_unique(result, tab.generic)
            if _bu:
                st.push("身份称呼：%s 全书只指一人，共 %d 行台词改用角色名字"
                        % ("、".join("「%s」" % k for k in sorted(_bu)),
                           sum(_bu.values())))
            # 等同声明是原文的确定性事实（「国王是典狱长大人」），与模型能力无关，
            # 本地档也照跑：这一处能收掉「典狱长」19 句类名条目。
            _eq = GS.ident_equiv(data)
            if _eq:
                _em, _eb = GS.bind_equiv(result, tab.generic, _eq)
                if _em:
                    st.push("身份称呼：原文写明 %s，%d 个称呼改用角色名字"
                            % ("、".join("「%s」就是「%s」" % (_eb[w], w)
                                        for w in sorted(_em)), len(_em)))
                # 没有真名可用（本地档常见：模型不判就不知道「国王」是谁），
                # 但这条等同关系本身是原文写的，直接告诉用户去合并两个称呼。
                _hint = [(w, _eb[w]) for w in sorted(_eb or {})
                         if w not in (_em or {}) and _eb[w] not in (_em or {})
                         and w < _eb[w]]
                if _hint:
                    st.push("身份称呼：原文写明 %s；本机没判出它们的真名，"
                            "可在角色确认页把这两个称呼合并成一个角色"
                            % "、".join("「%s」就是「%s」" % (p, w) for w, p in _hint))
            # 判不准留空的，页面要给「可能是谁」：同章同称呼 > 全书同称呼 >
            # 本章出场。本地档尤其需要——它一个人名都判不出，全章名单是唯一线索。
            _left = sum(1 for it in (tab.generic or {}).values()
                        for r0 in (it or {}).values()
                        if not r0.get("who") or r0.get("who") == "未定")
            GS.suggest(tab.generic, result, data)
            if _left:
                st.push("身份称呼：还有 %d 处没定，角色确认页的下拉已按「同章同称呼／"
                        "全书同称呼／本章出场」列出建议人选" % _left)
            tab.save()
            RA.save(pdir, result)
        except Exception as e:
            st.push("身份称呼台账跳过：%s" % e)

    stats = result.get("stats") or {}
    if stats.get("discovered"):
        st.push("原稿没有角色前缀：已从正文发现角色候选，逐章列在页面下拉里，供你确认或改写")
    if stats.get("scene_err"):
        st.push("场景切分出错，已跳过场景证据：%s" % stats["scene_err"])
    _idst = stats.get("identity") or {}
    if _idst.get("error"):
        st.push("身份台账阶段出错，已跳过：%s" % _idst["error"])

    # 性别：纯文本工程没有【角色-男】前缀，性别整列是空的，配音拿不到、龙套男女分组
    # 也挂不上（12-01 用户实测：183 人全空）。原稿前缀仍是唯一真值（上面已扫过），
    # 用户改过的也不动；剩下的交模型判——实测这个题云端 97%（36 人）。模型连不上
    # 才退回规则，规则只认「X 是个少女」这种写死的称谓（覆盖 13%、准确 89%）。
    # 放在这里：模型还被本步骤占用着，判完正好写成品；_stop_llm 之后就没后端了。
    # 角色档案：性别 + 原文段落 + 小传。角色判定不管这三样，但角色表和配音要用
    # （12-01 用户：183 人性别整列空白；判断角色时只给一句模型转述不够）。
    # 放在这里：模型还被本步骤占用着，判完正好写成品；_stop_llm 之后就没有后端了。
    try:
        profile_pass(ctx, data, result, st, pct=(SPAN["cast"][0], SPAN["cast"][1]))
    except Exception as e:
        st.push("角色档案（性别/小传）：这一步没跑成（%s），可在角色表里手填" % e)

    if scope is not None:
        # 只判了样章：画本按全书逐章写前缀，缺 250 章就是残稿，所以这一步不写成品。
        # 用户改完对白、点出全书时（cast_scope=all）才出画本与角色表。
        st.push("这次只判前 %d 章（%d 块）：先把这几章的对白改对，其余章节等你说「出全书」时再判"
                % (len(scope_titles), stats.get("blocks", 0)))
        _stop_llm()
        proj["cast_all"] = False
        write_json(os.path.join(pdir, "项目.json"), proj)
        st.done(data=os.path.join(pdir, RA.CACHE_NAME), scope="sample",
                chapters=len(scope_titles), blocks=stats.get("blocks", 0),
                text_count=proj.get("text_count"), source_counts=_source_counts(proj),
                text_rule=proj.get("text_rule"), quota=proj.get("quota"))
        return
    # 三份成品一律落在**源文本所在目录**，不受旧项目 output_dir 影响。
    _stop_llm()      # 本步骤自己拉起的模型用完就停，别占着显存
    out = write_deliverables(ctx, data, result, tab, st)
    st.done(data=os.path.join(pdir, RA.CACHE_NAME),
            painted=out["painted"], table=out["table"],
            recording=out["recording"], annotations=out["annotations"],
            rule=stats.get("rule", 0), model=stats.get("model", 0),
            manual=stats.get("manual", 0),
            text_count=proj.get("text_count"), source_counts=_source_counts(proj),
            text_rule=proj.get("text_rule"), quota=proj.get("quota"))


def step_review(ctx, st):
    proj, src, src_path, pdir = ctx
    # 基调与精度先解析：它们只读两个 json，秒级完成。放在 ensure_md 之后的话，
    # 选择文件有问题（如主/第二基调填成同一个）要等基础识别跑完十分钟才报错，
    # 白烧一次模型（2026-11-14 用户实测）。能早失败的一律早失败。
    tone, tone_note = resolve_tone(pdir)
    if tone != "auto":
        tone_match_guard(tone, src_path)
    st.push("基调：" + tone_note)
    grade_key, grade_label = grade_for(pdir)
    st.push("制作精度：" + grade_label + "（决定场景搭建组数、音乐首数与音效条数）")

    nch = int((proj.get("settings") or {}).get("sample_chapters") or 1)
    nch = max(1, min(nch, 3))
    out_dir = os.path.join(pdir, "评审")
    os.makedirs(out_dir, exist_ok=True)
    html = os.path.join(out_dir, "样章评审.html")
    data = os.path.join(out_dir, "评审数据.json")

    # 评审只碰前 N 章，深度分析就只跑到样章末行。原先是整本一起读：255 章 30524 行
    # 要切 175 片、二十多分钟，用户等到 11 分钟还停在「片 75/175」；而样章 3 章
    # 只有 328 行、1–2 片。样章版单独落一份 md，出稿（deliver）仍用全书那份。
    #
    # keep_llm：分析跑完先别卸模型——紧接着要判样章基调，卸了再拉等于白等一次冷启动。
    try:
        md, _ = ensure_md(proj, src_path, pdir, st, keep_llm=True,
                          limit_lines=_sample_limit_lines(src_path, nch),
                          md_name="建议文档_样章.md")
        lo = SPAN["review"][0]

        # 样章基调必须先于评审页：页面上「本章基调」那一行、以及首条音乐段的定调
        # 都读它。模型不在线时静默跳过（评审照出）。
        _judge_sample_moods(pdir, nch, st)

        run_stage([
            sys.executable, "-u", "review_harness.py",
            "--script", src_path,
            "--md", md,
            "--chapters", str(nch),
            "--grade", grade_label,
            "--sfx", "auto",
            "--tone", tone,
            "--out", html,
            "--data-out", data,
        ], st, "生成样章评审：按基调铺音乐与音效", lo, SPAN["review"][1])
    finally:
        _stop_llm()      # 本步骤自己拉起的模型用完就停，别占着显存

    if not os.path.exists(data):
        raise EngineError("评审数据没生成出来：" + data)
    recs = read_json(data, {})
    n = len((recs or {}).get("recs") or [])
    # 样章评审就是这份 html（落在 评审/），登记进项目文件，流程卡「在资源管理器中显示」才指得过来
    proj.setdefault("files", {})["样章评审.html"] = html
    write_json(os.path.join(pdir, "项目.json"), proj)
    st.done(data=data, html=html, recs=n, chapter=nch, tone=tone)


def step_deliver(ctx, st):
    # 进度区间：判断层是出稿最慢的一步（全书 30+ 分钟，占九成以上时间），
    # 过去它钉死在 38% 不动，用户以为卡住。给它大头并能逐章推进；
    # 应用处置与写入 Word 都是秒级到分钟级，各占一小段。
    JUDGE_PCT_LO, JUDGE_PCT_HI = 12, 88
    proj, src, src_path, pdir = ctx
    _ensure_card_heartbeat(proj)
    # 同 step_review：基调/精度先解析，选择文件有问题时秒级报错，不白跑基础识别
    tone, tone_note = resolve_tone(pdir)
    if tone != "auto":
        tone_match_guard(tone, src_path)
    st.push("基调：" + tone_note)
    grade_key, grade_label = grade_for(pdir)
    st.push("制作精度：" + grade_label + "（决定场景搭建组数、音乐首数与音效条数）")

    md, _ = ensure_md(proj, src_path, pdir, st)

    # 角色判定只判了样章时，画本缺后面几百章的角色前缀——这时候出稿等于交残稿。
    # 直接拦住并说清怎么办，比让用户拿到一份没有前缀的成品强。
    # 只有 cast_all 明确为 True 才算「全书角色判完」。
    # 以前判的是 `is False`，老项目里这个字段压根没有（None）时就漏过去了——
    # 12-01 实测正是这样：全书没判、画本与角色表都没生成，成品却照样出了。
    if proj.get("cast_all") is not True:
        raise EngineError(
            "全书角色还没判完：到「角色确认」页底点「全书角色还没判 · 现在判完」，"
            "判完才有完整画本与角色表，再出成品")

    # 最终成品名由书名唯一派生，不接受项目里的旧 output_name 覆盖；
    # 位置始终是源文本所在目录，保证换机器/换项目名也不会散落到别处。
    out_dir = os.path.dirname(src_path)
    name = source_label(proj, src) + "_画本_音效标注.docx"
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
        ], st, "应用你的评审处置", SPAN["deliver"][0], JUDGE_PCT_LO)
        have_patch = any(
            os.path.exists(os.path.join(patch_dir, f))
            for f in ("additions_patch.json", "exclusions_patch.json",
                      "position_fixes.json", "tone_overrides.json"))
        st.push("处置已转成补丁" if have_patch else "没有需要落到成品的改动，按原建议出稿")
    else:
        st.push("本项目还没有确认处置，按原建议出稿")

    # 判断层：规则只给候选与硬约束，取舍交给模型——结合「基调 + 评审补丁 + 原文」。
    # 评审补丁尤其需要它：规则的传播是 trigger 精确相等，用户在第一章说
    # 「主角的笑是配音演员录的」，换一章换句话规则就匹配不到，模型能认出同类情境。
    # 11-30：这里过去用 `_llm_alive()` 探默认的本机 8080，云端模式永远探不到，
    # 于是「音效 / 配乐判断」在云端从不运行、只出规则结果。现在与角色判定同一
    # 口径（_llm_target）：云端带地址、模型名、Key 与超时；本地由引擎自己拉服务。
    jmode, jserver, jmodel, jkey, jtimeout = _resolve_llm(st)
    if jserver:
        st.push("判断层：在规则候选上做取舍（基调 + 评审补丁 + 原文）")
        try:
            import judge

            def judge_progress(i, total):
                # 逐章推进判断层进度：12% 起、到 88% 止，留末端给写入 Word。
                # 判断层是全书最慢的一步（30+ 分钟），过去钉死在 38% 让用户以为卡住。
                st.stage = "判断层：在规则候选上做取舍"
                st.flush(force=True,
                         pct=JUDGE_PCT_LO + (JUDGE_PCT_HI - JUDGE_PCT_LO) * i / max(1, total))

            jr = judge.run_project(pdir, None, server=jserver, model=jmodel,
                                   api_key=jkey, timeout=jtimeout,
                                   log=st.push, progress=judge_progress)
            # 云端判断层整本没跑通：只要本机有 4B，就改用 4B 重判一遍
            # （用户 12-01 定：云端失败 → 有 4B 就走 4B → 没有才规则）。
            # 只在 **一章都没判成、也没有缓存可用** 时重判：这种情况下云端没有
            # 任何结果可保留，切到 4B 不会丢东西；若已判出一部分，则保留云端成果，
            # 失败章按规则出，不推翻重来（否则会把云端好结果也冲掉）。
            if (jr.get("failed") and not jr.get("judged")
                    and not jr.get("cached") and jmode == "remote"):
                _lm, lep, _lmm, _lk, _lt = _resolve_llm(st, force_local=True)
                if lep:
                    st.push("【云端判断层没跑通】改用本地 4B 重判一遍（准确率会下降）")
                    try:
                        jr = judge.run_project(pdir, None, server=lep, model="local",
                                               api_key="", timeout=400,
                                               log=st.push, progress=judge_progress)
                        jmode = "local"
                    except Exception as _e2:
                        st.push("本地 4B 判断也没跑通（%s）" % _e2)
                else:
                    st.push("云端判断层没跑通，本机也没有可用的 4B，按规则结果出")
            # 判断层的成败必须传到界面上：以前无论成败都只打「完成」，
            # Key 错 / 地址错 / 模型名不存在时，用户以为判了，成品其实全是规则结果。
            if jr.get("failed") and not jr.get("judged"):
                st.push("【判断层没跑通】%d 章全部失败，成品按规则结果出。原因：%s"
                        % (jr["failed"], jr.get("first_error") or "未知"))
            elif jr.get("failed"):
                st.push("判断层：%d 章失败（这些章按规则结果出）。首个原因：%s"
                        % (jr["failed"], jr.get("first_error") or "未知"))
            else:
                st.push("判断层完成：新判 %d 章 / 命中缓存 %d 章 / 判删音乐 %d 段"
                        % (jr.get("judged", 0), jr.get("cached", 0),
                           jr.get("music_dropped", 0)))
        except Exception as e:
            st.push("【判断层没跑通】%s（成品按规则结果出）" % e)
    else:
        st.push("判断层跳过：没有可用的模型，成品按规则结果出")

    argv = [
        sys.executable, "-u", "render_docx.py",
        "--script", src_path,
        "--md", md,
        "--all",
        "--grade", grade_label,
        "--sfx", "auto",
        "--tone", tone,
        "--out", out,
        # 演员与性别在项目目录的台账里；不传这一项，交付稿的前缀就只到【角色-性别】
        "--project", pdir,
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

    run_stage(argv, st, "生成全书成品：把建议写回 Word", JUDGE_PCT_HI, SPAN["deliver"][1])

    if not os.path.exists(out):
        raise EngineError("成品没生成出来：" + out)

    # 画本与角色表：cast 判完全书时已经写过一次，这里再写一遍。
    # 三份成品是同一批交付（画本 / 角色表 / 音效标注稿），用户可能在角色表里
    # 改了演员或性别就直接出稿——那一稿的画本前缀必须跟上，不能只更新音效稿。
    # write_deliverables 是幂等的：不调模型、只按当前判定重排一遍。
    try:
        import parse_script_docx as _PD
        import role_assign as _RA
        _res = _RA.load(pdir)
        if not _res:
            raise EngineError("角色判定缓存读不出来")
        _data = _PD.load_script(src_path)
        _tab = None
        try:
            import role_alias as _RAL
            _tab = _RAL.Table(os.path.join(pdir, "角色别名.json"))
        except Exception:
            _tab = None
        _dl = write_deliverables(ctx, _data, _res, _tab, st)
        st.push("画本与角色表已按最新角色判定重写（%s、%s）"
                % (os.path.basename(_dl["painted"]), os.path.basename(_dl["table"])))
    except Exception as e:
        st.push("画本/角色表没写出来（%s）：到「角色确认」页点「同步到文稿」可单独重写" % e)

    st.done(docx=out, tone=tone)


# ---------------------------------------------------------------- 本地模型下载
# 2026-11-19：检测到 4B 缺失时，设置页给「选源下载」入口。不改桌面壳（步骤白名单
# 是防注入的安全边界），复用 settings 步骤作通道：页面写 下载模型_请求.json，
# 引擎按 source（mirror=国内代理 ModelScope 默认 / official=HuggingFace）下载并回报进度。
# 地址与 sha256 的唯一真源是 assets.json（tools/ 下，随包复制到 app/），这里绝不收页面给的 URL。

_DOWNLOAD_SOURCES = ("mirror", "official")


def _asset_root():
    """模型/运行时落点根目录：开发时=migao-sfx/，包内=bin/engine/。
    两者都在 _llm_candidates 的逐级扫描范围内，下完立刻能被找到。"""
    return os.path.dirname(HERE)


def _load_manifest():
    """读资产清单：包内 app/assets.json 优先，开发时退回 tools/assets.json。"""
    for p in (os.path.join(HERE, "assets.json"),
              os.path.join(_asset_root(), "tools", "assets.json"),
              os.path.join(os.path.dirname(_asset_root()), "tools", "assets.json")):
        try:
            with open(p, encoding="utf-8") as f:
                m = json.load(f)
            if m.get("schema") == "migao.assets/1" and m.get("items"):
                return m
        except (OSError, ValueError, TypeError):
            continue
    return None


def _ordered_urls(item, source):
    """按 source 给清单里的地址排序——只从清单选，页面传的任意 URL 一律不认。"""
    urls = [u for u in (item.get("urls") or []) if isinstance(u, str)]
    if source == "official":
        return sorted(urls, key=lambda u: 0 if "huggingface.co" in u else 1)
    return sorted(urls, key=lambda u: 0 if "modelscope.cn" in u else 1)


def _sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract_zip(zip_path, dest_dir, provides=()):
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        tops = {n.split("/")[0] for n in names if n.strip("/")}
        flatten = len(tops) == 1 and all("/" in n for n in names if n.strip("/"))
        os.makedirs(dest_dir, exist_ok=True)
        z.extractall(dest_dir)
        if flatten:
            inner = os.path.join(dest_dir, tops.pop())
            for name in os.listdir(inner):
                src, dst = os.path.join(inner, name), os.path.join(dest_dir, name)
                if os.path.exists(dst):
                    shutil.rmtree(dst) if os.path.isdir(dst) else os.remove(dst)
                shutil.move(src, dst)
            shutil.rmtree(inner, ignore_errors=True)
    miss = [x for x in provides if not os.path.exists(os.path.join(dest_dir, x))]
    if miss:
        raise IOError("解压后缺关键文件：%s" % ", ".join(miss))


def _download_to(urls, dest, size_hint, st, pct_from, pct_to):
    """按 urls 顺序尝试下载到 dest（.part 原子落盘）；失败换下一个源。"""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "migao-sfx/1"})
            with urllib.request.urlopen(req, timeout=30) as r:
                total = int(r.headers.get("Content-Length") or size_hint or 0)
                done = 0
                with open(part, "wb") as f:
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if total:
                            pct = int(pct_from + (pct_to - pct_from) * done / total)
                            st.flush(pct=pct, detail="下载中 %d%% · %s" % (pct, os.path.basename(dest)))
            os.replace(part, dest)
            return
        except Exception as e:                                  # noqa: BLE001
            host = urllib.parse.urlparse(url).netloc or url
            st.push("源失败 %s：%s" % (host, str(e)[:90]))
            try:
                if os.path.exists(part):
                    os.remove(part)
            except OSError:
                pass
    raise IOError("所有下载源都失败：%s" % os.path.basename(dest))


def _download_assets(source, st):
    """按 source 下载运行时与 4B 权重，带 sha256 校验；进度写状态文件供页面轮询。"""
    if source not in _DOWNLOAD_SOURCES:
        raise IOError("未知的下载源：%s" % source)
    man = _load_manifest()
    if not man:
        raise IOError("资产清单 assets.json 缺失，无法下载")
    root = _asset_root()
    items = man["items"]
    total = sum(int(it.get("size") or 0) for it in items) or 1
    done = 0
    for it in items:
        dest = os.path.join(root, it["dest"].replace("/", os.sep))
        want = (it.get("sha256") or "").lower()
        if os.path.exists(dest) and want and _sha256_of(dest) == want:
            st.push("已就绪，跳过：%s" % (it.get("title") or it["id"]))
        else:
            pct_from = int(8 + 84 * done / total)
            pct_to = int(8 + 84 * (done + int(it.get("size") or 0)) / total)
            st.push("开始下载：%s" % (it.get("title") or it["id"]))
            urls = _ordered_urls(it, source)
            if it.get("archive") == "zip":
                tmp = os.path.join(_asset_root(), ".dl_cache", os.path.basename(it["dest"]))
                os.makedirs(os.path.dirname(tmp), exist_ok=True)
                _download_to(urls, tmp, int(it.get("size") or 0), st, pct_from, pct_to)
                if want and _sha256_of(tmp) != want:
                    os.remove(tmp)
                    raise IOError("sha256 不符：%s" % it["id"])
                _extract_zip(tmp, dest, it.get("provides") or ())
                os.remove(tmp)
            else:
                _download_to(urls, dest, int(it.get("size") or 0), st, pct_from, pct_to)
                if want and _sha256_of(dest) != want:
                    os.remove(dest)
                    raise IOError("sha256 不符：%s" % it["id"])
        done += int(it.get("size") or 0)
    st.flush(pct=96, detail="校验完成")


def step_quota(_pdir, st):
    """版本检查：有卡密走签到取版本+额度；没有卡密只取公开版本号。"""
    import settings as S
    import quota_client as QC
    import card_state as CS
    info = S.key_info()
    if info and info.get("scheme") == "card":
        card = info.get("card") or ""
        try:
            consumed = CS.load(card).get("consumed", 0)
            d = QC.checkin(card, consumed)
            CS.record(card, consumed, d, delta=0)
            st.done(ok=True, total=d.get("total", 0),
                    remaining=d.get("remaining", 0),
                    version=d.get("version", ""), status=d.get("status", ""),
                    keyword=d.get("keyword") or info.get("keyword", ""),
                    has_card=True, scheme="card")
            return
        except Exception as e:
            # 卡密签到失败时仍给公开版本号，不耽误检查更新；额度留空。
            try:
                v = QC.version()
                st.done(ok=True, version=v.get("version", ""), total=0,
                        remaining=None, status="quota_error", has_card=True,
                        scheme="card", reason=str(e)[:200],
                        keyword=info.get("keyword", ""))
            except Exception:
                st.done(ok=False, reason=str(e)[:200],
                        keyword=info.get("keyword", ""), has_card=True,
                        scheme="card")
            return
    try:
        v = QC.version()
        st.done(ok=True, version=v.get("version", ""), total=0,
                remaining=None, status="no_card", has_card=False,
                scheme=(info or {}).get("scheme", ""))
    except Exception as e:
        st.done(ok=False, reason=str(e)[:200], has_card=False)


def step_settings(_pdir, st):
    """「设置」步骤：把界面暂存的改动并进 设置.json（顺手加密 Key），再回报可用模型。

    不需要项目目录——设置是这台机器的事。页面把改动写成 `设置_待保存.json`
    （里面有明文 Key），这里过一遍 `settings.save()` 之后立刻删掉那份暂存，
    磁盘上只留 DPAPI 密文。
    """
    import settings as S

    # 下载模型：页面写「下载模型_请求.json」{source}。只在有请求时执行，
    # 且执行完立即删请求文件——settings 会被页面连调（保存/检测），不能重复下载。
    req_path = os.path.join(S.app_dir(), "下载模型_请求.json")
    dl = {}
    if os.path.exists(req_path):
        try:
            with open(req_path, encoding="utf-8") as f:
                dl = json.load(f) or {}
        except (OSError, ValueError):
            dl = {}
        try:
            os.remove(req_path)          # 先删，避免下载中连调再次触发
        except OSError:
            pass
        src = dl.get("source")
        src = src if src in _DOWNLOAD_SOURCES else "mirror"   # 默认国内代理
        st.flush(force=True, pct=2, stage="准备下载", detail="")
        try:
            label = {"mirror": "国内代理", "official": "官方源"}.get(src, src)
            st.push("开始下载本地模型（源：%s）" % label)
            _download_assets(src, st)
            st.push("本地模型下载完成，正在复核")
        except Exception as e:          # noqa: BLE001 下载失败不拦设置保存
            st.push("本地模型下载失败：%s" % e)

    pending = os.path.join(S.app_dir(), "设置_待保存.json")
    note = ""
    if os.path.exists(pending):
        try:
            with open(pending, encoding="utf-8") as f:
                delta = json.load(f)
            _cfg, note = S.save(delta)
            st.push("设置已保存" + ("：" + note if note else ""))
        except Exception as e:
            st.push("设置没存上：%s" % e)
        finally:
            try:
                os.remove(pending)
            except OSError:
                pass

    cfg = S.public()
    llm = cfg.get("llm") or {}
    exe, gguf = _find_llm_assets(llm.get("local") or {})
    if exe and gguf:
        st.push("找到本地模型：%s" % os.path.basename(gguf))
    elif _effective_mode(llm) != "remote":
        st.push("没找到唯一支持的本地模型 Qwen3.5-4B；可在下方「本地模型」选源下载，"
                "或在设置里指定路径、改用云端接口")
    st.done(cfg=cfg, runtime=exe or "", model=gguf or "", note=note, path=S.path(),
            downloaded=bool(dl))


def main():
    ap = argparse.ArgumentParser(description="文稿工作台 · 一步跑完整条链（桌面壳调用）")
    ap.add_argument("--step", required=True, choices=STEPS)
    ap.add_argument("--project", required=True, help="项目目录（含 项目.json）；settings 步骤传设置目录即可")
    ap.add_argument("--status", default="", help="状态文件路径；缺省写 项目目录/评审/_运行状态_<step>.json")
    ap.add_argument("--token", default="", help="页面传的作业号，原样回写，便于丢弃过期状态")
    a = ap.parse_args()

    pdir = os.path.abspath(a.project)
    if a.step in ("settings", "quota"):
        status_path = a.status or os.path.join(pdir, "_运行状态_%s.json" % a.step)
    else:
        status_path = a.status or os.path.join(pdir, "评审", "_运行状态_%s.json" % a.step)
    os.makedirs(os.path.dirname(status_path), exist_ok=True)
    st = Status(status_path, a.step, a.token,
                pdir if a.step not in ("settings", "quota") else "")

    # 同一项目、同一步骤只跑一个引擎进程。用户「点了没反应又点一次」会起第二个，
    # 两个进程抢同一份状态文件 —— 2026-11-14 的 WinError 5 就是这么来的。
    # settings 极快且幂等（页面会连调几次），不锁。
    lock = None if a.step in ("settings", "quota") else StepLock(status_path, a.step)
    if lock is not None and not lock.acquire():
        wait = time.time() - float((lock.holder or {}).get("started_at") or 0)
        label = {"analyze": "样章分析", "review": "生成样章评审",
                 "deliver": "生成成品", "render": "同步到文稿"}.get(a.step, a.step)
        st.fail("上一次「%s」还没跑完（%d 秒前开始），等它结束再点。"
                "重复点会让两个进程抢同一个进度文件；窗口已关掉的话一分钟内会自动释放。"
                % (label, max(0, int(wait))))
        print("BUSY: 上一次还在跑")
        return 4

    try:
        st.flush(force=True, pct=1)

        try:
            if a.step == "settings":
                step_settings(pdir, st)
            elif a.step == "quota":
                step_quota(pdir, st)
            elif a.step == "metrics":
                proj, src, src_path = load_project(pdir)
                step_metrics((proj, src, src_path, pdir), st)
            else:
                # 页面写不动几 MB 的角色判定（桥接单条 1MB），改成写分片；
                # 引擎在入口拼回，再往下一切照旧。
                _shard = merge_cast_shards(pdir)
                if _shard == 1:
                    st.push("角色判定：把页面写的分片拼回整份（单次写盘上限 1MB）")
                elif _shard == -1:
                    st.push("角色判定分片不完整，这次仍按上一份整档跑")
                proj, src, src_path = load_project(pdir)
                ctx = (proj, src, src_path, pdir)
                {"analyze": step_analyze, "cast": step_cast, "review": step_review,
                 "deliver": step_deliver, "render": step_render}[a.step](ctx, st)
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
    finally:
        if lock is not None:
            lock.release()


if __name__ == "__main__":
    sys.exit(main())
