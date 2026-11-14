#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""API Key 的本机加密存储（Windows DPAPI，纯标准库）。

为什么不用明文：设置文件放在 %APPDATA% 下，任何能读这个目录的程序都能拿到 Key；
而 DPAPI 用**当前登录用户**的凭据加密，文件被拷到别的机器/别的账户就解不开。
代价是换机器要重填一次 Key——这是刻意的取舍（用户 2026-11-14 拍板）。

非 Windows（开发机 Mac/Linux 跑测试）没有 DPAPI：`seal()` 抛 `Unavailable`，
调用方据此**不落盘密钥**并在界面说清楚，而不是偷偷降级成明文。
"""
from __future__ import annotations

import base64

PREFIX = "dpapi:"


class Unavailable(RuntimeError):
    """本机没有可用的 DPAPI（非 Windows，或系统调用失败）。"""


def _api():
    """懒加载 crypt32/kernel32，非 Windows 直接抛 Unavailable。"""
    import ctypes
    import ctypes.wintypes as wt

    if not hasattr(ctypes, "windll"):
        raise Unavailable("当前系统没有 Windows DPAPI")

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    return ctypes, wt, DATA_BLOB, ctypes.windll.crypt32, ctypes.windll.kernel32


def _in_blob(ctypes, DATA_BLOB, data):
    buf = ctypes.create_string_buffer(data, len(data))
    return DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def seal(text):
    """明文 → `dpapi:<base64>`。失败抛 Unavailable，绝不返回明文。"""
    if not text:
        return ""
    try:
        ctypes, wt, DATA_BLOB, crypt32, kernel32 = _api()
    except Unavailable:
        raise
    except Exception as e:  # 非 Windows 的各种形态
        raise Unavailable(str(e))
    inp, _keep = _in_blob(ctypes, DATA_BLOB, text.encode("utf-8"))
    out = DATA_BLOB()
    # flags=0：不绑定 UI，不要求提示；描述串只是给工具看
    ok = crypt32.CryptProtectData(ctypes.byref(inp), "migao-sfx", None, None, None, 0,
                                  ctypes.byref(out))
    if not ok:
        raise Unavailable("CryptProtectData 失败（错误码 %s）" % kernel32.GetLastError())
    try:
        raw = ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)
    return PREFIX + base64.b64encode(raw).decode("ascii")


def unseal(token):
    """`dpapi:<base64>` → 明文。不是本机加密的就返回空串（当没设置）。"""
    if not token:
        return ""
    if not token.startswith(PREFIX):
        return ""
    try:
        ctypes, wt, DATA_BLOB, crypt32, kernel32 = _api()
        raw = base64.b64decode(token[len(PREFIX):])
    except Exception:
        return ""
    inp, _keep = _in_blob(ctypes, DATA_BLOB, raw)
    out = DATA_BLOB()
    ok = crypt32.CryptUnprotectData(ctypes.byref(inp), None, None, None, None, 0,
                                    ctypes.byref(out))
    if not ok:
        return ""
    try:
        data = ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def masked(token):
    """界面上显示的占位：只说「已保存」，不回传任何密钥内容。"""
    return "已保存（本机加密）" if token else ""


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        s = seal("sk-test-123456")
        print("seal:", s[:20] + "…")
        print("roundtrip:", unseal(s) == "sk-test-123456")
        print("bad-token:", repr(unseal("garbage")))
    else:
        print(__doc__)
