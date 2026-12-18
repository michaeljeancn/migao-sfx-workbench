#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把引擎脚本 + 嵌入式 Python 运行时组装成可以直接分发的 `_engine_dist/`。

    python build_engine.py           # 同步 app 脚本；缺运行时就去取（首次约 11MB）
    python build_engine.py --offline # 只同步脚本，不联网
    python build_engine.py --check   # 只校验目录是否齐备，不写任何文件

为什么要有这一层：桌面壳要自己跑引擎（用户不该开终端），而用户机器上没有
Python。官方 embeddable 包是纯标准库、无安装、可随包分发，引擎又只用标准库，
所以把「python.exe + stdlib.zip」和脚本一起放进包里最省事。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(HERE, "_engine_dist")
PY_DIR = os.path.join(DIST, "python")
APP_DIR = os.path.join(DIST, "app")
CACHE = os.path.join(DIST, "_cache")

PY_VER = "3.13.9"
PY_URL = "https://www.python.org/ftp/python/%s/python-%s-embed-amd64.zip" % (PY_VER, PY_VER)

# 引擎运行时需要的最小脚本集合（桌面端只跑这几条链）
SCRIPTS = [
    "migao_engine.py",
    "sfx_tool.py",
    "judge.py",
    "book_rules.py",
    "local_analyze.py",
    "sound_source.py",
    "tone_layer.py",
    "tone_schema.py",
    "scene_map.py",
    "scene_bed.py",
    "sfx_events.py",
    "datafiles.py",
    "settings.py",
    "keyvault.py",
    "precision.py",
    "render_docx.py",
    "review_harness.py",
    "parse_script_docx.py",
    "role_rules.py",
    "role_assign.py",
    "role_render.py",
    "role_discover.py",
    "role_alias.py",
    "role_identity.py",
    "role_roster.py",
    "generic_spot.py",
    "docx_comment.py",
    "voice_ann.py",
    "actor_cast.py",
    "role_ledger.py",
    "role_gender.py",
    "role_profile.py",
    "role_terms.py",        # 词表/场景先验加载（role_assign 延迟 import）
    "role_book_terms.py",   # 本书专属词表（role_assign 运行时延迟 import）
    "scene_assign.py",      # 场景优先归属（role_assign 运行时延迟 import）
    "scene_roster.py",      # 场景角色清单 x/y（scene_assign 运行时延迟 import）
    "scene_ref.py",         # 场景内称呼→真名解析（role_assign 运行时延迟 import）
    "text_metrics.py",
    "meter.py",             # 判断层/角色层顶层 import，缺它 judge.py 直接 ImportError
    "book_skeleton.py",     # 配乐判断读骨架，缺它会静默回退原文切片
    "metrics_report.py",    # 全书降量验收报告（纯标准库，无运行依赖）
    "client_sdk.py",
    "quota_config.py",
    "quota_client.py",
    "builtin_card.py",
    "card_state.py",
    "xlsx_out.py",
    "doc_reader.py",
    "migao_project.py",
    "apply_feedback.py",
    "app_version.py",
]

# 引擎按相对路径读的数据文件（cwd 就是 app 目录）
DATA = [
    "book_tone.json",
    "sfx_material.json",
    "custom_sites.json",
    "ch1_reference_profile.json",
    "exclusion_terms.json",
    "role_terms.json",      # 身份/群体/性别提示词表（通用版，按书增补走 .local.json）
    "race_terms.json",      # 种族/民族词表（玄幻/仙侠/都市/科幻四域）
    "role_scene.json",      # 场景默认性别（只补「原文没提」的档）
    "assets.json",          # 模型两源地址+sha256；唯一真源在 tools/assets.json，随包复制进 app/
]

# 上面 DATA 里少数文件不在 engine/ 而在别处；这里给出源路径（目标名不变）。
# assets.json 真源在 tools/，引擎下载模型时读包内这份，保证地址只有一处维护。
DATA_SRC = {"assets.json": os.path.join(os.path.dirname(HERE), "tools", "assets.json")}

# 桌面包里必须存在的运行时文件
NEED_RUNTIME = ["python.exe", "python313.dll", "python313.zip"]


def _log(msg):
    print(msg, flush=True)


def runtime_ok():
    return all(os.path.exists(os.path.join(PY_DIR, f)) for f in NEED_RUNTIME)


def write_pth():
    """`._pth` 一存在，解释器就进隔离模式：不再自动把「脚本所在目录」加进 sys.path。

    所以必须显式写进去（相对路径按 _pth 所在目录解析）：
      · python313.zip —— 标准库
      · .             —— 运行时目录本身
      · ..\\app        —— 引擎脚本目录
    不写的话子进程 `import local_analyze` 直接 ModuleNotFoundError。
    """
    pth = os.path.join(PY_DIR, "python313._pth")
    lines = ["python313.zip", ".", "..\\app"]
    with open(pth, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    # 兼容将来升到别的 3.x：按实际文件名找一遍，别写死
    for name in os.listdir(PY_DIR):
        if name.endswith("._pth") and name != "python313._pth":
            with open(os.path.join(PY_DIR, name), "w", encoding="utf-8", newline="\n") as f:
                f.write("\n".join(lines) + "\n")


def fetch_runtime():
    if runtime_ok():
        return
    os.makedirs(CACHE, exist_ok=True)
    zip_path = os.path.join(CACHE, os.path.basename(PY_URL))
    if not os.path.exists(zip_path):
        _log("取嵌入式 Python 运行时：%s" % PY_URL)
        tmp = zip_path + ".part"
        urllib.request.urlretrieve(PY_URL, tmp)
        os.replace(tmp, zip_path)
    else:
        _log("用缓存的运行时包：%s" % zip_path)
    os.makedirs(PY_DIR, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(PY_DIR)
    write_pth()
    if not runtime_ok():
        raise SystemExit("运行时解压后仍缺文件：%s" % ", ".join(NEED_RUNTIME))
    _log("运行时就绪：%s" % PY_DIR)


def sync_app():
    os.makedirs(APP_DIR, exist_ok=True)
    copied = []
    for name in SCRIPTS + DATA:
        src = DATA_SRC.get(name) or os.path.join(HERE, name)
        if not os.path.exists(src):
            raise SystemExit("缺文件：%s" % src)
        dst = os.path.join(APP_DIR, name)
        if name in DATA:
            # 交付数据只取仓库里的通用规则版；本机 <名>.local.json 的按书条目不进包。
            # 否则把某位用户的书名/设定带给别人；项目自己的基调卡跟随项目走，
            # 不靠全局模板，删掉全部项目文件后重装也能从零跑。
            with open(src, encoding="utf-8") as f:
                text = f.read()
            if os.path.exists(dst):
                with open(dst, encoding="utf-8") as f:
                    if f.read() == text:
                        copied.append(name)
                        continue
            with open(dst, "w", encoding="utf-8") as f:
                f.write(text)
            copied.append(name)
            continue
        if os.path.exists(dst) and _same(src, dst):
            copied.append(name)
            continue
        shutil.copy2(src, dst)
        copied.append(name)
    # 运行时产物不能进包：旧版把 feedback_template.json / _llm_server.log 按 cwd 写在
    # engine/app，里面带书名/路径/建议，随包发出去就等于把某位用户的稿子带给别人。
    # 同理，已从 SCRIPTS 移除的旧脚本与 __pycache__ 也不该留着。
    keep = set(SCRIPTS + DATA)
    for name in os.listdir(APP_DIR):
        p = os.path.join(APP_DIR, name)
        if name == "__pycache__" and os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
            _log("  已清理包内缓存目录：" + name)
        elif os.path.isfile(p) and name not in keep:
            os.remove(p)
            _log("  已清理包内陈旧文件：" + name)
    # 引擎版本记录：壳与页面都靠它判断「包里的引擎是不是这次的」
    man = {
        "schema": "migao.engine-dist/1",
        "python": PY_VER,
        "scripts": {n: _sha(os.path.join(APP_DIR, n))[:12] for n in SCRIPTS},
        "data": {n: _sha(os.path.join(APP_DIR, n))[:12] for n in DATA},
    }
    with open(os.path.join(DIST, "engine.json"), "w", encoding="utf-8") as f:
        json.dump(man, f, ensure_ascii=False, indent=1)
    _log("引擎脚本已同步：%d 个文件 → %s" % (len(copied), APP_DIR))
    return man


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _same(a, b):
    try:
        return os.path.getsize(a) == os.path.getsize(b) and _sha(a) == _sha(b)
    except OSError:
        return False


def check():
    missing = []
    if not runtime_ok():
        missing.append("运行时缺：%s" % ", ".join(f for f in NEED_RUNTIME
                                                  if not os.path.exists(os.path.join(PY_DIR, f))))
    for name in SCRIPTS + DATA:
        if not os.path.exists(os.path.join(APP_DIR, name)):
            missing.append("app 缺：%s" % name)
    if missing:
        for m in missing:
            _log("✗ " + m)
        return 1
    _log("✓ 引擎目录齐备：%s" % DIST)
    return 0


def main():
    ap = argparse.ArgumentParser(description="组装 _engine_dist（引擎脚本 + 嵌入式 Python）")
    ap.add_argument("--offline", action="store_true", help="不联网取运行时")
    ap.add_argument("--check", action="store_true", help="只校验，不写文件")
    a = ap.parse_args()
    if a.check:
        return check()
    if not a.offline:
        fetch_runtime()
    elif not runtime_ok():
        _log("！离线模式且运行时缺失：打包会用不了引擎")
    if runtime_ok():
        write_pth()
    sync_app()
    return check()


if __name__ == "__main__":
    sys.exit(main())
