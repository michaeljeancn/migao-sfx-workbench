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
import re
import tempfile
import time

import keyvault

_CARD_KEY_CACHE = {}
_CARD_KEY_ERR = {}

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
        # keys：**按服务商分开存**，键是归一化后的接口地址，值是 DPAPI 密文。
        # 以前只有一个 key_enc，换服务商就覆盖上一家的 Key；现在各存各的，
        # 换回哪家自动用回哪把。key_enc 保留作旧设置迁移用（见 normalize）。
        "remote": {"endpoint": "", "model": "", "keys": {}, "key_enc": "",
                   "timeout": 60},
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


def _ep_key(ep):
    """接口地址 → 存 Key 用的稳定键。与引擎 `_norm_endpoint` 同口径：
    去尾部 `/`、去 `/chat/completions`、缺 /vN 补 /v1。这样同一服务商
    不管用户填 `api.x.com` 还是 `api.x.com/v1`，认的是同一把 Key。"""
    ep = str(ep or "").strip().rstrip("/")
    if not ep:
        return ""
    if ep.endswith("/chat/completions"):
        ep = ep[: -len("/chat/completions")]
    if not re.search(r"/v\d+[a-z0-9]*$", ep):
        ep += "/v1"
    return ep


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
    # 按服务商分开的 Key：键统一成归一化地址，丢掉空值。
    raw_keys = llm["remote"].get("keys")
    keys = {}
    if isinstance(raw_keys, dict):
        for k, v in raw_keys.items():
            nk, nv = _ep_key(k), str(v or "").strip()
            if nk and nv:
                keys[nk] = nv
    epk = _ep_key(llm["remote"]["endpoint"])
    # 卡密独立存储，和按服务商分开的 API Key 不混用。
    llm["remote"]["card_enc"] = str(llm["remote"].get("card_enc") or "").strip()
    # 旧设置只有一个 key_enc：**只有在完全没有 keys 表时**才归到当前那家名下。
    # 一旦 keys 里已按服务商存过（新格式），就绝不能再拿 key_enc 去补——
    # 否则用户切到一家没填 Key 的服务商，会把上一家的 Key 迁过去、误用它调云端。
    if not keys and llm["remote"]["key_enc"] and epk:
        keys[epk] = llm["remote"]["key_enc"]
    llm["remote"]["keys"] = keys
    # key_enc 留作「当前服务商那把」的镜像：老代码（含页面直接读磁盘）仍按它判有无。
    # 端点为空时不动它——那种状态下没有「当前服务商」，清了等于丢 Key。
    if epk:
        llm["remote"]["key_enc"] = keys.get(epk, "")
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


def _raw_key(cfg=None):
    cfg = cfg or load()
    r = (cfg.get("llm", {}).get("remote") or {})
    keys = r.get("keys") if isinstance(r.get("keys"), dict) else {}
    token = keys.get(_ep_key(r.get("endpoint"))) or r.get("key_enc") or ""
    return keyvault.unseal(token)


# 卡密关键字 → 真实接口。客户端只按关键字选接口，绝不把某个 Key 发到另一家。
KEY_ROUTES = {
    "HY": {"provider": "hy4flash",
           "endpoint": "https://tokenhub.tencentmaas.com/v1",
           "model": "hy4-flash"},
    "DS": {"provider": "deepseek",
           "endpoint": "https://api.deepseek.com/v1",
           "model": "deepseek-flash"},
    "QW": {"provider": "qwen",
           "endpoint": "https://dashscope.aliyuncs.com/compatible-mode/v1",
           "model": "qwen-plus"},
}


def key_route(keyword):
    return KEY_ROUTES.get(str(keyword or "").upper())


def _card_value(cfg=None):
    """用户填写并本机加密保存的卡密；环境变量仅用于本地测试。"""
    cfg = cfg or load()
    r = (cfg.get("llm", {}).get("remote") or {})
    token = str(r.get("card_enc") or "").strip()
    card = keyvault.unseal(token) if token else ""
    if not card:
        card = os.environ.get("MIGAO_CARD") or ""
    card = str(card or "").strip()
    return card if card.upper().startswith("MG-") else ""


def key_info(cfg=None):
    """当前身份的类型与真实 Key（仅内存）。

    scheme=card：用户卡密 + 服务端按卡下发的真实 Key。
    scheme=plain：用户自己填的普通 API Key，沿用设置里的厂商与地址。
    本地 4B 模式不使用任何云端身份。
    取 Key 失败不阻断卡密签到：key_error=True、real_key 为空，调用方降级本地。
    """
    global _CARD_KEY_ERR
    cfg = cfg or load()
    if str(((cfg.get("llm") or {}).get("mode") or "")) == "local":
        return None
    card = _card_value(cfg)
    if card:
        try:
            import client_sdk
            keyword = client_sdk.parse_card(card)
        except Exception:
            return None
        route = key_route(keyword)
        if not route:
            return None
        real, key_error = "", ""
        try:
            import builtin_card
            real = builtin_card.key_for(keyword)
        except Exception:
            real = ""
        if not real:
            now = time.time()
            hit = _CARD_KEY_CACHE.get(card)
            if hit:
                real = hit
            elif now - _CARD_KEY_ERR.get(card, 0) > 30:
                try:
                    import client_sdk
                    from quota_config import QUOTA_SERVICE as QS
                    real = client_sdk.fetch_key(
                        QS["base_url"], QS["sharecode"], card)
                    _CARD_KEY_CACHE[card] = real
                    _CARD_KEY_ERR.pop(card, None)
                except Exception as e:
                    key_error = str(e)[:160]
                    _CARD_KEY_ERR[card] = now
        info = {"scheme": "card", "card": client_sdk.card_normalize(card),
                "keyword": keyword, "real_key": real}
        if key_error:
            info["key_error"] = key_error
        info.update(route)
        return info
    raw = str(_raw_key(cfg) or "").strip()
    if not raw:
        return None
    # 旧伪装 Key/旧 sk-mg、以及误存到 Key 里的 MG- 卡密，一律不能当普通 Key 发出去。
    if (raw.lower().startswith("mg_") or raw.lower().startswith("sk-mg")
            or raw.lower().startswith("mg-")):
        return None
    return {"scheme": "plain", "keyword": "", "real_key": raw, "raw": raw}


def api_key(cfg=None):
    """取真正用于大模型接口的明文 Key（仅内存）。卡密模式返回服务端下发的 Key。"""
    info = key_info(cfg)
    return info["real_key"] if info else ""


def refresh_card_key(cfg=None):
    """上游 401/403 时静默重取一次；只放内存，不落盘。"""
    cfg = cfg or load()
    card = _card_value(cfg)
    if not card:
        return ""
    _CARD_KEY_CACHE.pop(card, None)
    _CARD_KEY_ERR.pop(card, None)
    try:
        import client_sdk
        from quota_config import QUOTA_SERVICE as QS
        key = client_sdk.fetch_key(QS["base_url"], QS["sharecode"], card)
        _CARD_KEY_CACHE[card] = key
        return key
    except Exception:
        return ""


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
                    if kk in ("key_enc", "key", "keys", "card", "card_enc",
                              "clear_key", "clear_card"):   # 密钥/卡密单独处理
                        continue
                    cur["llm"][k][kk] = vv
        for kk in ("narrow", "temperature"):
            if kk in llm:
                cur["llm"][kk] = llm[kk]

    remote_inc = (llm.get("remote") if isinstance(llm, dict) else {}) or {}
    new_key = remote_inc.get("key")
    # 端点可能在这同一次保存里刚改过（换服务商），Key 要落到**改后的**那家名下。
    epk = _ep_key((cur["llm"]["remote"] or {}).get("endpoint"))
    keys = cur["llm"]["remote"].get("keys")
    if not isinstance(keys, dict):
        keys = {}
    if remote_inc.get("clear_key"):
        if epk:
            keys.pop(epk, None)
        cur["llm"]["remote"]["key_enc"] = ""
        note.append("已删除这个服务商保存的 API Key")
    elif isinstance(new_key, str) and new_key.strip():
        try:
            sealed = keyvault.seal(new_key.strip())
            if epk:
                keys[epk] = sealed
            cur["llm"]["remote"]["key_enc"] = sealed
            note.append("API Key 已本机加密保存（只对这一家生效）")
        except keyvault.Unavailable as e:
            if epk:
                keys.pop(epk, None)
            cur["llm"]["remote"]["key_enc"] = ""
            note.append("这台机器无法加密存储（%s），Key 未保存" % e)
    cur["llm"]["remote"]["keys"] = keys

    new_card = remote_inc.get("card")
    if remote_inc.get("clear_card"):
        cur["llm"]["remote"]["card_enc"] = ""
        note.append("已删除米稿卡密")
    elif isinstance(new_card, str) and new_card.strip():
        try:
            import client_sdk
            norm = client_sdk.card_normalize(new_card)
            client_sdk.parse_card(norm)          # 只接受 MG-XX00-XXXX
            sealed = keyvault.seal(norm)
            cur["llm"]["remote"]["card_enc"] = sealed
            note.append("米稿卡密已本机加密保存")
        except ValueError:
            note.append("卡密格式不对（应为 MG-XX00-XXXX），未保存")
        except keyvault.Unavailable as e:
            note.append("这台机器无法加密存储（%s），卡密未保存" % e)

    cfg = normalize(cur)
    _write(cfg)
    return public(cfg), "；".join(note)


def public(cfg=None):
    """给界面看的一份：永远不含明文，只告诉「有没有存过」。

    keys_saved 是「哪些服务商已经存过 Key」的布尔表（键是归一化地址），
    页面切到某一家时据此提示「已保存／未设置」，不会因为换一家就以为丢了。
    """
    cfg = copy.deepcopy(normalize(cfg or load()))
    r = cfg["llm"]["remote"]
    keys = r.get("keys") if isinstance(r.get("keys"), dict) else {}
    r["keys_saved"] = {k: True for k, v in keys.items() if v}
    r["key_saved"] = bool(r.get("key_enc"))
    r["card_saved"] = bool(r.get("card_enc"))
    r["key_enc"] = ""
    r["card_enc"] = ""
    r["keys"] = {}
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
