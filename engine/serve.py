# -*- coding: utf-8 -*-
"""本地推理服务启动器。

2026-11-14 目录收敛后的布局：llama.cpp 在 `migao-sfx/runtime/`，
权重在 `migao-sfx/models/`，本目录（engine/）只有脚本。
此脚本负责把三者拼起来，用户不必记长路径。

用法（在本目录下执行）：
    python serve.py --list                # 看有哪些模型
    python serve.py 0.5b                  # Qwen2.5-0.5B
    python serve.py 0.6b                  # Qwen3-0.6B
    python serve.py 0.6b --port 8081 -c 8192
    python serve.py --model 自定义.gguf

服务前台运行，Ctrl+C 停止（释放显存）。另开一个终端跑 sfx_tool.py。
"""
import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(HERE)

# 运行时目录候选：新布局 runtime/，再兼容旧布局与「exe 就在本目录」
RUNTIME_DIRS = [
    os.path.join(PARENT, "runtime"),
    os.path.join(PARENT, "_llama_cpp_运行时"),
    HERE,
]

# 权重目录候选：新布局 models/，再兼容旧布局（gguf 曾直接放在引擎目录）
MODEL_DIRS = [
    os.path.join(PARENT, "models"),
    HERE,
]

MODELS = {
    "0.5b": "qwen2.5-0.5b-instruct-q4_k_m.gguf",
    "0.6b": "Qwen3-0.6B-Q4_K_M.gguf",
}


def find_server():
    for d in RUNTIME_DIRS:
        p = os.path.join(d, "llama-server.exe")
        if os.path.exists(p):
            return p
    return None


def find_model(filename):
    """按 MODEL_DIRS 找权重，返回绝对路径；找不到返回空串。"""
    for d in MODEL_DIRS:
        p = os.path.join(d, filename)
        if os.path.exists(p):
            return p
    return ""


def main():
    ap = argparse.ArgumentParser(description="启动本地 llama-server（运行时独立于本目录）")
    ap.add_argument("model", nargs="?", help="模型别名 0.5b / 0.6b，或完整 gguf 文件名")
    ap.add_argument("--model", dest="model_file", help="显式指定 gguf 文件名（优先于位置参数）")
    ap.add_argument("--list", action="store_true", help="列出可用模型并退出")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("-c", "--ctx", type=int, default=4096, help="上下文长度")
    ap.add_argument("-ngl", type=int, default=99, help="GPU 卸载层数（99=全卸载）")
    ap.add_argument("-np", type=int, default=1, help="并行槽数")
    ap.add_argument("--extra", default="", help="追加给 llama-server 的其它参数（原样字符串）")
    args = ap.parse_args()

    if args.list or not (args.model or args.model_file):
        print("可用模型（查找目录：%s）：" % ", ".join(MODEL_DIRS))
        for k, v in MODELS.items():
            p = find_model(v)
            size = "%.0f MiB" % (os.path.getsize(p) / 1024 / 1024) if p else "缺失"
            print("  %-5s -> %-40s %s" % (k, v, size))
        exe = find_server()
        print("\nllama-server: %s" % (exe or "未找到！请确认 `migao-sfx/runtime/` 存在"
                                            "（或跑 python tools/bootstrap.py 拉取）"))
        return

    exe = find_server()
    if not exe:
        print("错误：找不到 llama-server.exe。期望位置：", RUNTIME_DIRS, file=sys.stderr)
        sys.exit(2)

    name = args.model_file or MODELS.get(args.model, args.model)
    model_path = name if os.path.isabs(name) else find_model(name)
    if not model_path:
        print("错误：找不到权重 %s（查找目录：%s）" % (name, ", ".join(MODEL_DIRS)), file=sys.stderr)
        sys.exit(2)

    cmd = [exe, "-m", model_path, "--host", args.host, "--port", str(args.port),
           "-ngl", str(args.ngl), "-c", str(args.ctx), "-np", str(args.np)]
    if args.extra.strip():
        cmd += args.extra.strip().split()

    no_think = "Qwen3" in os.path.basename(model_path)
    print("权重  : %s" % model_path)
    print("运行时: %s" % exe)
    print("地址  : http://%s:%d/v1" % (args.host, args.port))
    if no_think:
        print("提示  : Qwen3 默认 thinking，跑工具时请给 sfx_tool.py 加 --no-think")
    print("命令  : %s\n" % " ".join('"%s"' % x if " " in x else x for x in cmd))
    sys.exit(subprocess.run(cmd, cwd=os.path.dirname(exe)).returncode)


if __name__ == "__main__":
    main()
