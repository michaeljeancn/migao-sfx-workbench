# -*- coding: utf-8 -*-
"""模型输入计量器：记录每次调用的阶段、字符数、耗时。

为什么要单独一个模块：用户 12-10 要在模型工作台上核对实际发送的 token 量，
而现在全书 255 章跑完，引擎自己也不知道发了多少。计量必须在**唯一的收口点**
记账（`local_analyze` 的两个后端 `complete`），调用方一行都不用改。

只记数字，**不记原文**——用户的文稿不出本机，指标里不能有任何正文片段。
"""
import sys
import threading

_LOCK = threading.Lock()
_STAGE = ""
_DATA = None
# 供应商回报的真实 token 数（usage.prompt_tokens / usage.completion_tokens）。
# 与字符数分开记账：字符数是自己量的，token 数是服务端说的，两者不能互相冒充。
_TOKENS = None


def _fresh():
    return {"calls": 0, "chars": 0, "failed": 0, "cache_hits": 0,
            "secs": 0.0, "by_stage": {}}


def _fresh_tokens():
    # prompt/completion 分两个 reported 标志：有的供应商只给 prompt_tokens，
    # 那一项没给就必须留 None，不能写 0 假装"用了零个 token"。
    return {"prompt": 0, "completion": 0,
            "prompt_reported": 0, "completion_reported": 0, "reported": 0}


_DATA = _fresh()
_TOKENS = _fresh_tokens()
# 自测里用 `meter.reset()` 读起来和调用方一致；模块自身就是这个对象。
meter = sys.modules[__name__]


def reset():
    """清空计数。每次测量前调用。"""
    global _DATA, _TOKENS
    with _LOCK:
        _DATA = _fresh()
        _TOKENS = _fresh_tokens()


def begin(stage):
    """设置当前阶段名，之后 record 没显式给阶段就用它。"""
    global _STAGE
    with _LOCK:
        _STAGE = str(stage or "")


def current_stage():
    with _LOCK:
        return _STAGE or "未标注"


def est_tokens(chars):
    """中文约 1.5 token/字；英文更省，这里按上限估，宁可高估不漏报。"""
    return int(max(0, chars) * 1.5)


def record(stage, system_text, user_text, ok=True, secs=0.0):
    """记一次模型调用。失败也记——失败的请求同样花钱。"""
    global _DATA
    n = len(system_text or "") + len(user_text or "")
    st = str(stage or "") or current_stage()
    with _LOCK:
        _DATA["calls"] += 1
        _DATA["chars"] += n
        _DATA["secs"] += float(secs or 0.0)
        if not ok:
            _DATA["failed"] += 1
        rec = _DATA["by_stage"].setdefault(st, {"calls": 0, "chars": 0, "failed": 0})
        rec["calls"] += 1
        rec["chars"] += n
        if not ok:
            rec["failed"] += 1


def record_tokens(prompt_tokens=None, completion_tokens=None):
    """记供应商回报的真实 token 数（响应体里的 usage 字段）。

    只收数字，连原文一起都不碰：这一层仍然是"文稿不出本机"。
    传 None 表示这家供应商这一项没给，snapshot 里如实留 None；
    绝不拿 est_tokens 的估算去填，否则对不上模型工作台反而更难查。
    """
    with _LOCK:
        if prompt_tokens is not None:
            _TOKENS["prompt"] += int(prompt_tokens)
            _TOKENS["prompt_reported"] += 1
        if completion_tokens is not None:
            _TOKENS["completion"] += int(completion_tokens)
            _TOKENS["completion_reported"] += 1
        if prompt_tokens is not None or completion_tokens is not None:
            _TOKENS["reported"] += 1


def snapshot():
    """返回当前计数（深拷贝，调用方改不影响内部）。"""
    with _LOCK:
        d = dict(_DATA)
        d["by_stage"] = {k: dict(v) for k, v in _DATA["by_stage"].items()}
        d["est_tokens"] = est_tokens(d["chars"])
        # 供应商真实 token：没回报时为 None（与"真的用了 0"区分开）。
        rep_p = _TOKENS["prompt_reported"] > 0
        rep_c = _TOKENS["completion_reported"] > 0
        d["prompt_tokens"] = _TOKENS["prompt"] if rep_p else None
        d["completion_tokens"] = _TOKENS["completion"] if rep_c else None
        d["tokens_reported"] = _TOKENS["reported"]
        return d


def dump(path):
    """把当前计数写到文件，供子进程结束时交给父进程。

    分析阶段跑在子进程里（`run_stage` 起 `sfx_tool.py`），它的 meter 是
    独立实例，父进程内存里看不到。这是让它回到主报告的唯一通道。
    只写数字，**不写原文**——文件落在临时目录，不留不传。
    """
    import json
    import os
    snap = snapshot()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False)
    os.replace(tmp, path)


def merge(path):
    """把另一个进程 dump 出来的计数并进当前实例。文件不存在就静默跳过。

    子进程崩溃时不会有文件——那时不能因此让父进程也崩，
    报告里少一列总比整步失败好。
    """
    global _DATA, _TOKENS
    import json
    try:
        with open(path, encoding="utf-8") as f:
            snap = json.load(f)
    except (OSError, ValueError):
        return False
    with _LOCK:
        _DATA["calls"] += int(snap.get("calls") or 0)
        _DATA["chars"] += int(snap.get("chars") or 0)
        _DATA["failed"] += int(snap.get("failed") or 0)
        _DATA["secs"] += float(snap.get("secs") or 0.0)
        for k, v in (snap.get("by_stage") or {}).items():
            rec = _DATA["by_stage"].setdefault(k, {"calls": 0, "chars": 0, "failed": 0})
            rec["calls"] += int(v.get("calls") or 0)
            rec["chars"] += int(v.get("chars") or 0)
            rec["failed"] += int(v.get("failed") or 0)
        # token 只并"确实回报过"的那部分；没回报就不能凭空加成 0
        n = int(snap.get("tokens_reported") or 0)
        if n:
            if snap.get("prompt_tokens") is not None:
                _TOKENS["prompt"] += int(snap["prompt_tokens"])
                _TOKENS["prompt_reported"] += n
            if snap.get("completion_tokens") is not None:
                _TOKENS["completion"] += int(snap["completion_tokens"])
                _TOKENS["completion_reported"] += n
            _TOKENS["reported"] += n
    return True


def selftest():
    meter.reset()
    meter.begin("角色判定")
    meter.record("角色判定", "sys", "x" * 1000, ok=True)
    snap = meter.snapshot()
    assert snap["calls"] == 1, snap
    assert snap["chars"] == 1003, snap               # "sys"(3) + 1000
    assert snap["by_stage"]["角色判定"]["chars"] == 1003, snap
    assert snap["est_tokens"] == 1504, snap          # int(1003 * 1.5)
    # 失败调用也计入字数额度：花掉的钱不会因为失败而退还
    meter.record("角色判定", "sys", "y" * 1000, ok=False)
    assert meter.snapshot()["calls"] == 2
    assert meter.snapshot()["failed"] == 1
    # 阶段隔离
    meter.begin("配乐判断")
    meter.record("配乐判断", "s", "z" * 500, ok=True)
    snap = meter.snapshot()
    assert set(snap["by_stage"]) == {"角色判定", "配乐判断"}, snap
    # current_stage 没设置时不能崩
    assert meter.current_stage() == "配乐判断"
    meter.begin("")
    assert meter.current_stage() == "未标注"
    # 归零可重复
    meter.reset()
    assert meter.snapshot()["calls"] == 0
    # 供应商回报的真实 token：没回报时必须留 None，不能拿 est_tokens 冒充。
    # 用户 12-10 要在模型工作台逐次对数，这一列对不上就等于没测。
    snap = meter.snapshot()
    assert snap["prompt_tokens"] is None, snap
    assert snap["completion_tokens"] is None, snap
    assert snap["tokens_reported"] == 0, snap
    meter.record_tokens(120, 30)
    snap = meter.snapshot()
    assert snap["prompt_tokens"] == 120, snap
    assert snap["completion_tokens"] == 30, snap
    assert snap["tokens_reported"] == 1, snap
    # 只回报一半也不许崩（有的供应商不给 completion_tokens）
    meter.record_tokens(80, None)
    snap = meter.snapshot()
    assert snap["prompt_tokens"] == 200, snap
    assert snap["completion_tokens"] == 30, snap
    assert snap["tokens_reported"] == 2, snap
    # reset 必须清零，否则长跑多次统计会串数
    meter.reset()
    assert meter.snapshot()["prompt_tokens"] is None
    assert meter.snapshot()["tokens_reported"] == 0
    # 子进程交接：分析阶段跑在子进程里，父进程读不到它的内存计数。
    # dump/merge 是唯一让那份计数回到主报告的路——漏了这条，
    # 全书跑完报告里就永远缺「初步分析」这一列。
    import json as _json
    import os as _os
    import tempfile
    _fd, _path = tempfile.mkstemp(suffix=".json", text=True)
    _os.close(_fd)
    try:
        meter.reset()
        meter.record("初步分析", "s", "u" * 100, ok=True)
        meter.record_tokens(300, 40)
        meter.dump(_path)
        meter.reset()
        assert meter.snapshot()["calls"] == 0
        meter.merge(_path)
        snap = meter.snapshot()
        assert snap["calls"] == 1, snap
        assert snap["by_stage"]["初步分析"]["chars"] == 101, snap
        assert snap["prompt_tokens"] == 300, snap
        assert snap["completion_tokens"] == 40, snap
        assert snap["tokens_reported"] == 1, snap
        # 没写过文件（子进程崩了）时 merge 不能崩，也不能污染计数
        meter.reset()
        meter.merge(_path + ".不存在")
        assert meter.snapshot()["calls"] == 0
    finally:
        for _p in (_path, _path + ".不存在"):
            try:
                _os.remove(_p)
            except OSError:
                pass
    print("meter selftest: 通过")


if __name__ == "__main__":
    selftest()
