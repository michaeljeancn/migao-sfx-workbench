# -*- coding: utf-8 -*-
"""文稿项目（原稿）骨架：目录决策、项目.json schema、产物关联与登记。

用户 2026-11-12 定的规格：
- 选择文稿 = **原稿**；最终生成的文稿是**成品**，放在原稿同级文件夹。
- 一份项目对应**一本书**，可含**多份原稿文件**（例如原文被拆成 5 个章节区间文件）。
  项目名可编辑、独立于原稿文件名；工程配置里始终记着每份原稿的真实路径与文件名。
- 风格基调 / 样章 / 评审 / 只适用这份原稿的约束词 / 逐行推荐表等过程材料，
  优先放原稿所在目录下的项目子目录；放不下（只读、权限、网络盘）时
  回落到 Windows 规范位置 %APPDATA%\\米糕声音坊\\文稿工作台\\项目\\<项目名>。
- 所有过程文档必须能反查原稿：每个产物都带 project_id / source_sha256 / line_base，
  供后续 Reaper 脚本或 VST3 按行号索引。

这个文件是**规格与引擎侧读写工具**，不是桌面壳的运行时依赖：
桌面壳（Zig）按同一 schema 创建项目.json，页面按同一 schema 写产物，
Python 引擎（sfx_tool / render_docx）用本模块读取并登记产物。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import time
import unicodedata

SCHEMA = "migao.project/1"
PROJECT_DIR_SUFFIX = ".文稿工作台"
APPDATA_PARTS = ("米糕声音坊", "文稿工作台", "项目")
# 改名前的目录名：只用于读，不用于写（老项目的索引还在那里）
LEGACY_APPDATA_PARTS = ("米糕声音坊", "音效工作台", "项目")
INDEX_NAME = "项目索引.json"
PROJECT_FILE = "项目.json"
ARTIFACT_INDEX = "产物登记.json"

SOURCE_EXTS = (".txt", ".md", ".markdown", ".docx", ".doc", ".odt")
OUTPUT_SUFFIX = "_画本_音效标注.docx"

# 流程七步的阶段值（用户 2026-11-12 给的目标工作流）
STAGES = ("opened", "identified", "toned", "sampled", "reviewed", "delivered")
STAGE_LABELS = {
    "opened": "已选原稿",
    "identified": "已识别",
    "toned": "已定基调",
    "sampled": "已出样章",
    "reviewed": "已评审",
    "delivered": "已出成品",
}

# 项目内的固定子路径。所有过程材料都挂在这里，绝不散落到 exe 同级。
ARTIFACTS = {
    "识别报告.json": "识别报告.json",
    "风格基调.json": "风格基调.json",
    "约束词.json": "约束词.json",
    "评审": "评审",
    "我的处置.json": os.path.join("评审", "我的处置.json"),
    "逐行推荐表.jsonl": "逐行推荐表.jsonl",
}

# 桌面原型阶段仍需本机 Python 引擎执行的步骤：给出确切命令，不假装桌面能算。
ENGINE_STEPS = {
    "identify": "python sfx_tool.py --script <原稿> --report",
    "tone": "python style_picker.py --book <书名> --serve 8766",
    "sample": "python render_docx.py --chapter 1 --grade 精配 --tone auto --sfx fantastic",
    "deliver": "python render_docx.py --all --grade 精配 --tone auto --sfx fantastic --patch-dir 反馈补丁_本次",
    # 评审页 + 评审数据：桌面应用按项目读取 --data-out 那份 json
    "review": "python review_harness.py --script <原稿> --md <建议文档.md> --chapter 1 --grade 精配 --sfx fantastic",
}


def _norm(path: str) -> str:
    return os.path.normpath(os.path.abspath(os.path.expanduser(path)))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def project_id(source_path: str, content_sha256: str) -> str:
    """同一路径 + 同一内容 = 同一项目；原稿改了就是新项目，不会串稿。"""
    key = os.path.normcase(_norm(source_path)) + "|" + content_sha256
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def stem_of(source_path: str) -> str:
    return os.path.splitext(os.path.basename(source_path))[0]


def safe_name(name: str) -> str:
    """Windows 文件名非法字符 + 首尾空白/点；中文原样保留。"""
    bad = '<>:"/\\|?*'
    out = "".join("_" if c in bad else c for c in name)
    out = "".join(c for c in out if unicodedata.category(c) != "Cc")
    return (out.strip().rstrip(".") or "未命名文稿")[:80]


def appdata_root() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return _norm(os.path.join(base, *APPDATA_PARTS))


def fallback_dir(source_path: str, pid: str) -> str:
    return _norm(os.path.join(appdata_root(), safe_name(stem_of(source_path)) + "_" + pid[:8]))


def sibling_dir(source_path: str) -> str:
    """原稿所在目录下的项目子目录（不是原稿文件内部，文件没有子目录）。"""
    return _norm(os.path.join(os.path.dirname(_norm(source_path)),
                              safe_name(stem_of(source_path)) + PROJECT_DIR_SUFFIX))


def output_path(source_path: str, output_name: str | None = None) -> str:
    return _norm(os.path.join(os.path.dirname(_norm(source_path)),
                              output_name or (safe_name(stem_of(source_path)) + OUTPUT_SUFFIX)))


def decide_project_dir(source_path: str, pid: str, probe=None) -> tuple[str, str]:
    """优先原稿子目录，失败回落 AppData。probe 用于注入可写性检查（自测用）。

    返回 (project_dir, mode)；mode ∈ {"sibling", "appdata"}。
    """
    sib = sibling_dir(source_path)
    test = probe or _writable
    if test(sib):
        return sib, "sibling"
    return fallback_dir(source_path, pid), "appdata"


def _writable(path: str) -> bool:
    """真去试着建一次目录；只读盘 / 权限不足时会抛异常。"""
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".写入探针")
        with io.open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
        return True
    except OSError:
        return False


def line_count_of(text: str) -> int:
    """行号基准：与 sfx_tool.py 的全局行号一致，1 起算，保留空行。"""
    return len(text.splitlines())


def source_obj(src: str, raw: bytes, digest: str, encoding: str = "utf-8",
               part_label: str = "", status: str = "opened") -> dict:
    """构造一份原稿条目（多文稿项目中的一员）。"""
    src = _norm(src)
    is_plain = src.lower().endswith((".txt", ".md", ".markdown"))
    text = raw.decode(encoding, errors="replace") if is_plain else ""
    st = os.stat(src) if os.path.isfile(src) else None
    return {
        "path": src,
        "basename": os.path.basename(src),
        "stem": stem_of(src),
        "ext": os.path.splitext(src)[1].lower(),
        "size": len(raw),
        "sha256": digest,
        "mtime": int(st.st_mtime) if st else int(time.time()),
        "encoding": encoding,
        "line_base": {
            "source_sha256": digest,
            "count": line_count_of(text),
            "origin": 1,
            # docx/odt 的行号要由 parse_script_docx.load_script() 解析后才能定，
            # 原型阶段如实标「待识别」，不拿 0 行冒充基准。
            "status": "text-ready" if is_plain else "needs-parse",
            "note": "行号从 1 起算，保留空行；与 sfx_tool.py 的全局行号一致",
        },
        "part_label": part_label,
        "status": status,
        "generated_at": None,
    }


def new_project(source_path: str, name: str | None = None, content: bytes | str | None = None,
                encoding: str = "utf-8", probe=None, part_label: str = "") -> dict:
    """创建项目对象（不写盘）。content 为 None 时从磁盘读原稿。

    name 是可编辑的项目名，独立于原稿文件名：
    不传时取文档名作默认建议值，但用户随时可以在项目设置里改，
    工程配置里始终记着原稿的真实路径与文件名，二者不绑定。
    """
    src = _norm(source_path)
    if content is None:
        with io.open(src, "rb") as f:
            raw = f.read()
    else:
        raw = content.encode(encoding) if isinstance(content, str) else bytes(content)
    digest = sha256_bytes(raw)
    pid = project_id(src, digest)
    s = source_obj(src, raw, digest, encoding, part_label)
    proj_dir, mode = decide_project_dir(src, pid, probe=probe)
    now = int(time.time())
    proj_name = safe_name(name) if name else safe_name(stem_of(src))
    return {
        "schema": SCHEMA,
        "id": pid,
        "name": proj_name,
        "sources": [s],
        "primary": 0,
        "project_dir": proj_dir,
        "project_dir_mode": mode,
        "output_dir": os.path.dirname(src),
        "created_at": now,
        "updated_at": now,
        "stage": "opened",
        "tone": {},
        "settings": {
            "sample_chapters": 1,
            "output_name": safe_name(stem_of(src)) + OUTPUT_SUFFIX,
            "help_tips": True,
        },
        "files": {},
        "history": [],
    }


def write_project(project: dict, project_dir: str | None = None) -> str:
    d = project_dir or project["project_dir"]
    os.makedirs(d, exist_ok=True)
    os.makedirs(os.path.join(d, "评审"), exist_ok=True)
    p = os.path.join(d, PROJECT_FILE)
    # 写到哪，项目就算在哪；否则后续 write_artifact 会按旧目录写散。
    project["project_dir"] = _norm(d)
    project["updated_at"] = int(time.time())
    with io.open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(project, f, ensure_ascii=False, indent=2)
    return p


def flatten_source(s: dict, proj: dict | None = None) -> dict | None:
    """把一条原稿记录理成扁平结构（path/stem/sha256 都在本层）。

    早先界面的兼容分支把整个 source 对象写进了 path，于是 path 是 dict、
    stem 是 "[object Object]"、sha256 是空。读的时候顺手自愈，老项目不用重建。
    没有可用路径就返回 None，由调用方剔除。
    """
    if not isinstance(s, dict):
        return None
    inner = s.get("path")
    inner = inner if isinstance(inner, dict) else {}
    out = dict(inner)
    out.update({k: v for k, v in s.items() if k != "path"})
    path = s.get("path") if isinstance(s.get("path"), str) else inner.get("path")
    if not isinstance(path, str) or not path:
        return None
    out["path"] = path
    stem = out.get("stem")
    if not isinstance(stem, str) or not stem or stem == "[object Object]":
        out["stem"] = os.path.splitext(os.path.basename(path))[0]
    if not out.get("sha256"):
        out["sha256"] = inner.get("sha256") or (proj or {}).get("source_sha256") or ""
    if not isinstance(out.get("line_base"), dict):
        out["line_base"] = (proj or {}).get("line_base") or {}
    return out


def read_project(project_dir_or_file: str) -> dict:
    p = _norm(project_dir_or_file)
    if os.path.isdir(p):
        p = os.path.join(p, PROJECT_FILE)
    with io.open(p, encoding="utf-8") as f:
        d = json.load(f)
    if d.get("schema") != SCHEMA:
        raise ValueError("不是本项目格式：%s" % (d.get("schema") or "缺 schema"))
    # 兼容旧单 source 字段：包裹成 sources[0]，不丢老项目。
    if "sources" not in d:
        if "source" in d:
            d["sources"] = [d["source"]]
            d["primary"] = 0
        else:
            d["sources"] = []
    d["sources"] = [x for x in (flatten_source(s, d) for s in (d["sources"] or [])) if x]
    d.setdefault("primary", 0)
    if d["primary"] >= len(d["sources"]):
        d["primary"] = max(0, len(d["sources"]) - 1)
    d.setdefault("tone", {})
    d.setdefault("settings", {})
    d["settings"].setdefault("help_tips", True)
    return d


def add_source(project: dict, source_path: str, content=None, encoding: str = "utf-8",
               part_label: str = "", status: str = "opened") -> dict:
    """追加一份原稿。同内容（同 sha256）只记一次，避免重复。返回更新后的 project。"""
    src = _norm(source_path)
    if content is None:
        with io.open(src, "rb") as f:
            raw = f.read()
    else:
        raw = content.encode(encoding) if isinstance(content, str) else bytes(content)
    digest = sha256_bytes(raw)
    for s in project.get("sources", []):
        if s.get("sha256") == digest:
            return project
    s = source_obj(src, raw, digest, encoding, part_label, status)
    project.setdefault("sources", []).append(s)
    return project


def remove_source(project: dict, idx: int) -> dict:
    """移除指定序号的原稿；同时修正 primary 索引。留空了就保持空列表（用户可再添加）。"""
    sources = project.get("sources", [])
    if 0 <= idx < len(sources):
        sources.pop(idx)
        if project.get("primary", 0) >= len(sources):
            project["primary"] = max(0, len(sources) - 1)
    return project


def set_primary(project: dict, idx: int) -> dict:
    if 0 <= idx < len(project.get("sources", [])):
        project["primary"] = idx
    return project


def output_path_for(project: dict, src_obj: dict) -> str:
    return _norm(os.path.join(os.path.dirname(src_obj["path"]),
                             safe_name(src_obj["stem"]) + OUTPUT_SUFFIX))


def primary_source(project: dict) -> dict:
    """多文稿项目里当前作为「主文稿」的那一份（决定输出命名、基调按书名匹配）。"""
    sources = project.get("sources") or []
    if not sources:
        raise ValueError("项目还没有任何原稿")
    return sources[project.get("primary", 0) % len(sources)]


def attach(project: dict, payload: dict) -> dict:
    """第 7 条：任何过程产物都带上原稿坐标，后续 Reaper / VST3 才能按行号索引。"""
    ps = primary_source(project)
    out = dict(payload)
    out["project_id"] = project["id"]
    out["source"] = ps["path"]
    out["source_sha256"] = ps["sha256"]
    out["line_base"] = ps["line_base"]
    return out


def artifact_path(project: dict, key: str) -> str:
    rel = ARTIFACTS.get(key, key)
    return os.path.join(project["project_dir"], rel)


def write_artifact(project: dict, key: str, payload: dict, register: bool = True) -> str:
    """写一份带原稿坐标的产物 JSON，并登记到 产物登记.json。"""
    p = artifact_path(project, key)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(attach(project, payload), f, ensure_ascii=False, indent=2)
    if register:
        register_artifact(project, key, p)
    return p


def register_artifact(project: dict, key: str, path: str, kind: str = "") -> dict:
    """成品 / 样章 / 评审页等不一定由本模块写，也能登记。"""
    idx_path = os.path.join(project["project_dir"], ARTIFACT_INDEX)
    idx = {}
    if os.path.isfile(idx_path):
        try:
            with io.open(idx_path, encoding="utf-8") as f:
                idx = json.load(f)
        except (OSError, ValueError):
            idx = {}
    rec = attach(project, {
        "key": key,
        "path": _norm(path),
        "kind": kind or key,
        "registered_at": int(time.time()),
    })
    idx[key] = rec
    with io.open(idx_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(idx, f, ensure_ascii=False, indent=2)
    project.setdefault("files", {})[key] = _norm(path)
    return rec


def read_index() -> list[dict]:
    """最近项目索引。改名后新目录里没有时，回退读旧目录，别让「最近打开」凭空清空。"""
    cands = [os.path.join(appdata_root(), INDEX_NAME)]
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    cands.append(_norm(os.path.join(base, *LEGACY_APPDATA_PARTS, INDEX_NAME)))
    for p in cands:
        if not os.path.isfile(p):
            continue
        try:
            with io.open(p, encoding="utf-8") as f:
                return json.load(f).get("projects", [])
        except (OSError, ValueError):
            continue
    return []


def touch_index(project: dict) -> str:
    """最近项目索引。索引放 AppData（跨所有项目），项目本体仍按原稿组织。"""
    root = appdata_root()
    os.makedirs(root, exist_ok=True)
    p = os.path.join(root, INDEX_NAME)
    items = [x for x in read_index() if x.get("id") != project["id"]]
    items.insert(0, {
        "id": project["id"],
        "name": project["name"],
        "source": project["source"]["path"],
        "project_dir": project["project_dir"],
        "output_dir": project["output_dir"],
        "stage": project.get("stage", "opened"),
        "opened_at": int(time.time()),
    })
    with io.open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"schema": SCHEMA, "projects": items[:20]}, f,
                  ensure_ascii=False, indent=2)
    return p


def cli_commands(project: dict) -> dict:
    """桌面原型里展示给用户的本机引擎命令（桌面包已带生成引擎，这里只给等价的本机命令供参考）。
    默认针对「主文稿」生成；多文稿时请用 cli_commands_for_source 逐份生成。"""
    try:
        ps = primary_source(project)
    except ValueError:
        return {}
    return cli_commands_for_source(project, project.get("primary", 0))


def cli_commands_for_source(project: dict, idx: int) -> dict:
    """多文稿：针对第 idx 份原稿生成命令。"""
    sources = project.get("sources") or []
    if not sources or idx >= len(sources):
        return {}
    ps = sources[idx]
    stem = safe_name(ps["stem"])
    out = {}
    for k, template in ENGINE_STEPS.items():
        cmd = template.replace("<原稿>", ps["path"]).replace("<书名>", stem)
        if k == "deliver":
            cmd += " --out " + output_path_for(project, ps)
        elif k == "sample":
            cmd += " --out " + os.path.join(project["project_dir"], "评审",
                                            "样章评审.html")
        out[k] = cmd
    return out


# ---------------- 自测（不碰用户数据） ----------------

def _selftest() -> None:
    import tempfile
    with tempfile.TemporaryDirectory(prefix="migao_proj_") as td:
        src = os.path.join(td, "测试书 第一版.txt")
        with io.open(src, "w", encoding="utf-8", newline="\n") as f:
            f.write("第一章 起风了\n\n旁白：他抬起头。\n第二章 落雨\n")
        p = new_project(src)
        assert p["schema"] == SCHEMA and len(p["id"]) == 16
        assert p["sources"][0]["line_base"]["count"] == 4, p["sources"][0]["line_base"]
        assert p["sources"][0]["line_base"]["status"] == "text-ready"
        assert p["project_dir_mode"] == "sibling", p["project_dir_mode"]
        assert p["project_dir"] == sibling_dir(src)
        assert os.path.dirname(output_path(src)) == os.path.dirname(_norm(src))
        # 默认项目名取文档名，但独立于 source.stem，可改
        assert p["name"] == "测试书 第一版"
        assert p["sources"][0]["stem"] == "测试书 第一版"

        p2 = new_project(src, content=io.open(src, "rb").read())
        assert p2["id"] == p["id"], "同路径同内容必须同 id"
        p3 = new_project(src, content="改过的正文\n")
        assert p3["id"] != p["id"], "原稿改了必须是新项目"
        p4 = new_project(src, probe=lambda _x: False)
        assert p4["project_dir_mode"] == "appdata" and APPDATA_PARTS[0] in p4["project_dir"]

        path = write_project(p, os.path.join(td, "项目A"))
        got = read_project(path)
        assert got["id"] == p["id"]
        assert os.path.isdir(os.path.join(td, "项目A", "评审"))

        wp = write_artifact(got, "风格基调.json", {"tone_mode": "choice", "moods": ["dark"]})
        art = json.load(io.open(wp, encoding="utf-8"))
        assert art["project_id"] == got["id"] and art["source_sha256"] == got["sources"][0]["sha256"]
        assert art["line_base"]["origin"] == 1
        assert "风格基调.json" in json.load(io.open(
            os.path.join(td, "项目A", ARTIFACT_INDEX), encoding="utf-8"))

        cmds = cli_commands(got)
        assert "render_docx.py" in cmds["deliver"] and "sfx_tool.py" in cmds["identify"]
        assert "评审" in cmds["sample"]

        # 项目名独立于原稿文件名，可编辑
        p_name = new_project(src, name="我的项目A（乱七八糟原名）")
        assert p_name["name"] == "我的项目A（乱七八糟原名）", p_name["name"]
        assert p_name["sources"][0]["stem"] == "测试书 第一版"
        assert p_name["sources"][0]["basename"] == "测试书 第一版.txt"

        # 多文稿：加入第二份、去重、移除、设主文稿
        src2 = os.path.join(td, "续篇 第二章.txt")
        io.open(src2, "w", encoding="utf-8", newline="\n").write("第三章 风停了\n\n旁白：他笑了。\n")
        add_source(got, src2, part_label="第101-200章")
        assert len(got["sources"]) == 2, got["sources"]
        assert got["sources"][1]["part_label"] == "第101-200章"
        # 同内容不重复追加
        add_source(got, src2)
        assert len(got["sources"]) == 2, "同内容应去重"
        set_primary(got, 1)
        assert got["primary"] == 1
        cs2 = cli_commands(got)
        assert src2 in cs2["identify"], cs2["identify"]
        assert "续篇 第二章_画本_音效标注.docx" in cs2["deliver"], cs2["deliver"]
        remove_source(got, 1)
        assert len(got["sources"]) == 1 and got["primary"] == 0

        # 旧单 source 字段可被 read_project 兼容
        legacy = {"schema": SCHEMA, "id": "x" * 16, "name": "老项目",
                  "source": {"path": src, "sha256": "deadbeef", "stem": "测试书 第一版"},
                  "line_base": {"count": 4, "origin": 1, "status": "text-ready"}}
        io.open(os.path.join(td, "项目A", "项目.json"), "w", encoding="utf-8").write(
            json.dumps(legacy, ensure_ascii=False))
        mig = read_project(os.path.join(td, "项目A"))
        assert mig["sources"][0]["sha256"] == "deadbeef" and mig["primary"] == 0

        # 中文 / 非法字符项目名
        assert safe_name('a<>:"b/\\c|?*d  ') == "a____b__c___d", safe_name('a<>:"b/\\c|?*d  ')
        assert safe_name("《测试书》/草稿") == "《测试书》_草稿", safe_name("《测试书》/草稿")
        assert safe_name("   ") == "未命名文稿"
        assert safe_name("...") == "未命名文稿"
    print("migao_project selftest: OK (schema / 目录决策 / 回落 / 行号基准 / 产物关联 / 命令)")


if __name__ == "__main__":
    _selftest()
