#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""应用设置：读写 `%APPDATA%\\米糕声音坊\\文稿工作台\\设置.json`。

设置放**用户目录**而不是项目目录，因为模型路径、API 端点、密钥都是「这台机器」的属性：
同一份书稿换台机器，模型在哪、用什么服务，本来就该重新确认。书味/处置这类
**跟作品走**的东西才放项目目录（见 `基调卡.json`）。

页面不直接改写密钥：它把明文塞进 `remote.key` 一次性提交，这里用 `keyvault`
封成 `key_enc` 再落盘，磁盘上永远没有明文 Key。
"""
from __future__ import annotations

import copy
import json
import os
import tempfile

import keyvault

SCHEMA = "migao.settings/1"
MODES = ("ask", "auto", "local", "remote", "off")

DEFAULTS = {
    "_schema": SCHEMA,
    "llm": {
        # 用户选择优先（12-01 定）：默认 ask——读入书稿后先查有没有 API Key；
        # 有 Key 让用户选云端还是本地（可勾「记住」写回本档），没 Key 直接本地 4B。
        # remote/local 是用户已经定好的档，不再问。off 仅为老设置兼容（纯规则兜底）。
        # auto 旧兼容：语义同 ask。
        "mode": "ask",                      # ask=读入书稿后问（默认）；remote=云端；local=本地 4B；off=纯规则；auto=旧兼容
        "local": {"runtime": "", "model": ""},   # 空 = 自动扫描（runtime 指 llama-server.exe）
        "remote": {"endpoint": "", "model": "", "key_enc": "", "timeout": 60},
        "narrow": True,
        "temperature": 0.2,
    },
}


def app_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "米糕声音坊", "文稿工作台")


def legacy_path():
    """改名前的目录（音效工作台）。老用户的模型路径与接口密钥都在这里，不能丢。"""
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "米糕声音坊", "音效工作台", "设置.json")


def path():
    return os.path.join(app_dir(), "设置.json")


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def normalize(d):
    """把任意来源（界面 / 手改 / 老版本）的设置收成合法形态，不静默改用户的路径。"""
    d = _merge(DEFAULTS, d if isinstance(d, dict) else {})
    d["_schema"] = SCHEMA
    llm = d.setdefault("llm", {})
    if llm.get("mode") not in MODES:
        llm["mode"] = "ask"
    for k in ("local", "remote"):
        if not isinstance(llm.get(k), dict):
            llm[k] = copy.deepcopy(DEFAULTS["llm"][k])
    for k in ("runtime", "model"):
        llm["local"][k] = str(llm["local"].get(k) or "").strip()
    for k in ("endpoint", "model", "key_enc"):
        llm["remote"][k] = str(llm["remote"].get(k) or "").strip()
    try:
        llm["remote"]["timeout"] = max(10, min(600, int(llm["remote"].get("timeout") or 60)))
    except (TypeError, ValueError):
        llm["remote"]["timeout"] = 60
    try:
        llm["temperature"] = max(0.0, min(1.5, float(llm.get("temperature", 0.2))))
    except (TypeError, ValueError):
        llm["temperature"] = 0.2
    llm["narrow"] = bool(llm.get("narrow", True))
    return d


def load():
    """读设置。文件不在/坏了都返回默认值——设置不该拦住用户干活。"""
    for p in (path(), legacy_path()):   # 首次启动读改名前的目录，改一次设置就迁到新目录
        try:
            with open(p, encoding="utf-8") as f:
                return normalize(json.load(f))
        except (OSError, ValueError):
            continue
    return normalize({})


def api_key(cfg=None):
    """取远程模型的明文 Key（仅内存）。没设置或不是本机加密的返回空串。"""
    cfg = cfg or load()
    return keyvault.unseal((cfg.get("llm", {}).get("remote") or {}).get("key_enc"))


def _write(cfg):
    p = path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".设置", suffix=".json", dir=os.path.dirname(p))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return p


def save(payload):
    """界面提交 → 落盘。返回 (public_cfg, note)。

    payload.remote.key 非空 = 换新 Key；clear_key=True = 删掉已存的 Key；
    两者都没有 = 保留原 Key（界面不回传明文，所以不能用「空 = 清空」判断）。
    """
    cur = load()
    inc = payload if isinstance(payload, dict) else {}
    llm = inc.get("llm") if isinstance(inc.get("llm"), dict) else inc
    note = []

    if isinstance(llm, dict) and llm:
        if "mode" in llm:
            cur["llm"]["mode"] = llm["mode"]
        for k in ("local", "remote"):
            if isinstance(llm.get(k), dict):
                for kk, vv in llm[k].items():
                    if kk in ("key_enc", "key"):     # 密钥单独处理
                        continue
                    cur["llm"][k][kk] = vv
        for kk in ("narrow", "temperature"):
            if kk in llm:
                cur["llm"][kk] = llm[kk]

    remote_inc = (llm.get("remote") if isinstance(llm, dict) else {}) or {}
    new_key = remote_inc.get("key")
    if remote_inc.get("clear_key"):
        cur["llm"]["remote"]["key_enc"] = ""
        note.append("已删除保存的 API Key")
    elif isinstance(new_key, str) and new_key.strip():
        try:
            cur["llm"]["remote"]["key_enc"] = keyvault.seal(new_key.strip())
            note.append("API Key 已本机加密保存")
        except keyvault.Unavailable as e:
            cur["llm"]["remote"]["key_enc"] = ""
            note.append("这台机器无法加密存储（%s），Key 未保存" % e)

    cfg = normalize(cur)
    _write(cfg)
    return public(cfg), "；".join(note)


def public(cfg=None):
    """给界面看的一份：永远不含明文，只告诉「有没有存过」。"""
    cfg = copy.deepcopy(normalize(cfg or load()))
    r = cfg["llm"]["remote"]
    r["key_saved"] = bool(r.get("key_enc"))
    r["key_enc"] = ""
    return cfg


def main():
    import argparse
    ap = argparse.ArgumentParser(description="文稿工作台 · 设置（读写 %%APPDATA%% 下的 设置.json）")
    ap.add_argument("--show", action="store_true", help="打印当前设置（不含密钥）")
    ap.add_argument("--path", action="store_true", help="打印设置文件路径")
    ap.add_argument("--set", default="", help="用一段 JSON 覆盖保存，如 '{\"llm\":{\"mode\":\"remote\"}}'")
    a = ap.parse_args()
    if a.path:
        print(path())
        return 0
    if a.set:
        cfg, note = save(json.loads(a.set))
        print(json.dumps({"saved": path(), "note": note, "cfg": cfg}, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps(public(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
