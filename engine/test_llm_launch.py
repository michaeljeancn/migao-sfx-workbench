# -*- coding: utf-8 -*-
"""本地模型启动降级测试：GPU 不可用 → CPU；端口被占 → 换端口。

用「假 llama-server」真实占端口，不用真显卡；跑完不留进程。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ENG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ENG not in sys.path:
    sys.path.insert(0, ENG)


def port_free(port):
    s = socket.socket()
    s.settimeout(0.5)
    try:
        s.connect(("127.0.0.1", int(port)))
        return False
    except OSError:
        return True
    finally:
        s.close()


def wait_port(port, timeout=20.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not port_free(port):
            return True
        time.sleep(0.2)
    return False


def free_port(start=8080, end=8120):
    for p in range(start, end + 1):
        if port_free(p):
            return p
    return None


class LaunchPlanTest(unittest.TestCase):
    """纯逻辑：起始端口与候选端口表。"""

    def test_start_port_prefers_env_then_8080(self):
        import migao_engine as E
        old = os.environ.get("MIGAO_LLM_ENDPOINT")
        try:
            os.environ["MIGAO_LLM_ENDPOINT"] = "http://127.0.0.1:9005/v1"
            self.assertEqual(E._llm_start_port(), 9005)
            os.environ.pop("MIGAO_LLM_ENDPOINT", None)
            self.assertEqual(E._llm_start_port(), 8080)
        finally:
            if old is None:
                os.environ.pop("MIGAO_LLM_ENDPOINT", None)
            else:
                os.environ["MIGAO_LLM_ENDPOINT"] = old

    def test_candidate_ports_ordered_and_unique(self):
        import migao_engine as E
        ports = E._llm_candidate_ports(8080)
        self.assertEqual(ports[0], 8080)
        self.assertEqual(len(ports), len(set(ports)))

    def test_build_server_cmd_has_cpu_fallback_flags(self):
        import migao_engine as E
        gpu = E._llm_server_cmd("x.exe", "m.gguf", 8080, gpu=True)
        cpu = E._llm_server_cmd("x.exe", "m.gguf", 8080, gpu=False)
        self.assertIn("99", gpu)
        self.assertIn("0", cpu)
        # 其余参数（模型、端口、上下文）必须完全一致
        strip = lambda L: [x for i, x in enumerate(L) if L[i - 1] not in ("-ngl",)]
        self.assertEqual(strip(gpu), strip(cpu))

    def test_context_matches_serve_py(self):
        """引擎自动拉起与 serve.py 手动拉起必须同一套上下文，否则两条路结果不一致。"""
        import migao_engine as E
        self.assertEqual(str(E._llm_ctx()), "8192")

    def test_no_think_flag_matches_serve_py(self):
        """Qwen3.5 必须带 -rea off；漏了就会正文空串、判断层全崩。

        手动 `serve.py 4b` 有这一条，引擎自动拉起也必须一模一样。
        """
        import migao_engine as E
        cmd = E._llm_server_cmd("x.exe", "Qwen3.5-4B-Q4_K_M.gguf", 8080, gpu=True)
        self.assertIn("-rea", cmd)
        self.assertEqual(cmd[cmd.index("-rea") + 1], "off")

    def test_non_qwen35_has_no_rea_flag(self):
        """别的权重不加 -rea off（llama.cpp 不认这个参数，会直接退出）。"""
        import migao_engine as E
        cmd = E._llm_server_cmd("x.exe", "other-model.gguf", 8080, gpu=True)
        self.assertNotIn("-rea", cmd)

    def test_serve_py_and_engine_cmd_agree(self):
        """把 serve.py 的参数拼法与本函数独立构造一遍，逐项比较。

        锁死「两条启动路径参数必须一致」——历史上已经分叉过一次（-rea off 只写在
        serve.py 里），这次用测试挡住。
        """
        import migao_engine as E
        gguf = "/x/Qwen3.5-4B-Q4_K_M.gguf"
        engine_cmd = E._llm_server_cmd("llama-server.exe", gguf, 9300, gpu=True)
        # 照 serve.py 的构造逻辑独立拼一遍（不 import serve，避免执行其 main）
        serve_cmd = ["llama-server.exe", "-m", gguf, "--host", "127.0.0.1",
                     "--port", "9300", "-ngl", "99", "-c", "8192", "-np", "1",
                     "-rea", "off"]
        self.assertEqual(engine_cmd, serve_cmd)


class PortProbeTest(unittest.TestCase):
    """端口探测本身：三种「占用」形态都必须判为「占用」。

    这里锁的是一个真实故障：旧实现用 connect 探活，把「连接超时」也当成空闲。
    Windows 上某进程 bind+listen 但不 accept（backlog 满），connect 会超时，
    于是引擎以为端口空了、用 SO_REUSEADDR 抢占同一端口起服务，结果流量被原进程
    抢走，探活永远 false，白等两轮 180 秒后退规则模式。
    """

    def test_unbound_port_is_free(self):
        import migao_engine as E
        p = free_port(8100, 8160)
        self.assertTrue(E._port_is_free(p))

    def test_bind_only_port_is_occupied(self):
        """只 bind 不 listen：connect 会超时，但端口其实已被占。"""
        import migao_engine as E
        busy = free_port(8100, 8160)
        held = socket.socket()
        held.bind(("127.0.0.1", busy))
        try:
            self.assertFalse(E._port_is_free(busy))
        finally:
            held.close()

    def test_listening_no_accept_port_is_occupied(self):
        """listen 但不 accept，且 backlog 已被一次连接占满——正是 E2E 出事时的形态。"""
        import migao_engine as E
        busy = free_port(8100, 8160)
        held = socket.socket()
        held.bind(("127.0.0.1", busy))
        held.listen(1)
        try:
            fill = socket.socket()
            fill.settimeout(0.3)
            try:
                fill.connect(("127.0.0.1", busy))
            except OSError:
                pass
            self.assertFalse(E._port_is_free(busy))
        finally:
            try:
                fill.close()
            except Exception:
                pass
            held.close()


class FallbackEntryTest(unittest.TestCase):
    """真实占端口 + 假启动器：验证「GPU 失败 → CPU」「端口被占 → 换端口」。"""

    def test_port_occupied_is_skipped(self):
        import migao_engine as E
        busy = free_port(8090)
        srv = socket.socket()
        srv.bind(("127.0.0.1", busy))
        srv.listen(1)
        try:
            ports = E._llm_candidate_ports(busy)
            self.assertEqual(ports[0], busy)
            picked = E._pick_port(ports)
            self.assertNotEqual(picked, busy, "已占用的端口不能被选中")
            self.assertTrue(port_free(picked))
        finally:
            srv.close()

    def test_gpu_failure_falls_back_to_cpu(self):
        """假启动器：带 -ngl 99 立刻退出（模拟显卡不支持），-ngl 0 正常监听。"""
        import migao_engine as E
        port = free_port(8095)
        with tempfile.TemporaryDirectory() as td:
            script = os.path.join(td, "fake_server.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write(
                    "import sys, time, http.server, socketserver, json\n"
                    "a = sys.argv[1:]\n"
                    "if '99' in a:          # 模拟 Vulkan 加载失败\n"
                    "    sys.stderr.write('ggml_vulkan: failed to load\\n')\n"
                    "    sys.exit(1)\n"
                    "port = int(a[a.index('--port') + 1])\n"
                    "class H(http.server.BaseHTTPRequestHandler):\n"
                    "    def do_GET(self):\n"
                    "        self.send_response(200)\n"
                    "        self.send_header('Content-Type','application/json')\n"
                    "        self.end_headers()\n"
                    "        self.wfile.write(json.dumps({'data':[{'id':'m'}]}).encode())\n"
                    "    def log_message(self, *a): pass\n"
                    "socketserver.TCPServer.allow_reuse_address = True\n"
                    "with socketserver.TCPServer(('127.0.0.1', port), H) as s:\n"
                    "    s.serve_forever()\n")
            exe = sys.executable
            gguf = os.path.join(td, "fake.gguf")
            with open(gguf, "w", encoding="utf-8") as f:
                f.write("x")

            extra = json.dumps({"script": script})
            proc, ep = E._launch_llm_with_fallback(
                exe, gguf, port, timeout_s=25, _fake=extra)
            try:
                self.assertIsNotNone(proc, "GPU 失败后必须靠 CPU 再拉起一次")
                self.assertTrue(ep.endswith("/v1"))
                got = int(ep.split(":")[-1].split("/")[0])
                self.assertTrue(port_free(got) is False, "端口应当已被假服务占据")
            finally:
                if proc and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except Exception:
                        proc.kill()


if __name__ == "__main__":
    unittest.main(verbosity=2)
