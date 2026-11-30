# 对比记录：ROCm 10 vs Vulkan 数据明细（RX 7600 / Qwen3.5-4B Q4_K_M）

日期：2026-11-30。用途：**查数据**。结论与推理过程见 `实测_2026-11-30_ROCm10_vs_Vulkan_RX7600.md`；本文只列逐条原始数据、两轮对比与快速查询入口。

所有数字来自同一模型文件、同一 llama.cpp 构建 b12244（commit d5bbcd1f3），只有后端不同。

## 快速查询

| 我想知道 | 看这里 | 一句话答案 |
|---|---|---|
| 该不该为 AMD 换 ROCm | [结论](#五最终结论) | 不换，维持 Vulkan |
| decode（逐字生成）谁快 | [微基准](#二微基准-llama-benchtik/s) / [真实 API](#三真实-api-llama-server) | 基本一致，56–64 t/s，差 2–4% 且方向不稳 |
| prefill（读 prompt）谁快 | [真实 API](#三真实-api-llama-server) | ROCm 快约 33%（空闲），首次干扰轮低估成 7.7% |
| 端到端一次请求差多少 | [真实 API A-B-A](#三真实-api-llama-server) | 空闲下 ROCm 快 0.42 秒（2.53 vs 2.95 s） |
| "pp512 性能悬崖"是真的吗 | [两轮对比](#四两轮对比干扰轮--空闲轮) | 假的，外部 GPU 负载干扰，已撤回 |
| ROCm 部署要什么 | [部署事实](#六部署事实) | 官方包不带 HIP 运行库，需另下约 1 GB pip wheel |
| 原始数据在哪 | [附：原始产物](#附原始产物) | 原始文件已清理，逐条数字已收录本文 |

## 一、测试环境

| 项 | 值 |
|---|---|
| GPU | AMD Radeon RX 7600（gfx1102，RDNA3，8 GB） |
| CPU | Intel i5-10400F，6 线程 |
| 模型 | Qwen3.5-4B Q4_K_M，2.73 GB（`migao-sfx/models/Qwen3.5-4B-Q4_K_M.gguf`） |
| 构建 | llama.cpp b12244，commit d5bbcd1f3，两后端同版本 |
| Vulkan 运行时 | 项目现用 `migao-sfx/runtime`（包内同款） |
| ROCm 运行时 | 官方 `llama-b12244-bin-win-rocm-10.0-x64.zip` + AMD pip `rocm-sdk-*-10.0.0` 提取的 HIP 运行库 |
| 启动参数 | `-ngl 99 -c 8192 -np 1`（与项目实际一致，未覆盖 ubatch，默认 512） |

## 二、微基准 llama-bench（tok/s）

### 2.1 首次轮（用户在跑大量显卡应用，有干扰）

| 场景 | Vulkan | ROCm | 当时记录 |
|---|---:|---:|---|
| pp256 | 1367.6 | 1934.4 | ROCm +41% |
| pp384 | 1412.8 | 2002.3 | ROCm +42% |
| pp512（ubatch=512） | 1451.9 | **267.4** | 误判为"ROCm 骤慢 5.4 倍" |
| pp512（ubatch=256） | — | 1971.9 | 一度归因为 ubatch 边界 |
| pp1024（ubatch=512） | 1457.4 | **281.0** | 误判为"骤慢 5.2 倍" |
| tg64 | 62.7 | 61.5 | 持平 |
| tg128 | 64.1 | 57.3 | ROCm -11% |
| tg256 | 64.6 | 63.3 | 持平 |

### 2.2 空闲重跑轮（A-B-B-A 对称顺序，GPU 监控确认空闲）

| 序 | 后端 | p | prefill (t/s) | ubatch |
|---|---|---|---:|---:|
| 1 | ROCm | 512 | 1785.8 | 512 |
| 2 | Vulkan | 512 | 1443.0 | 512 |
| 3 | Vulkan | 512 | 1440.3 | 512 |
| 4 | ROCm | 512 | 2025.6 | 512 |
| 5 | ROCm | 256 | 1939.3 | 512 |
| 6 | Vulkan | 256 | 1367.2 | 512 |
| 7 | Vulkan | 256 | 1380.5 | 512 |
| 8 | ROCm | 256 | 1937.2 | 512 |

| 场景 | Vulkan | ROCm | 结论 |
|---|---:|---:|---|
| pp512 | 1440.3 / 1443.0 | 1785.8 / 2025.6 | ROCm 快 25–40% |
| pp256 | 1367.2 / 1380.5 | 1937.2 / 1939.3 | ROCm 快约 41%（与首次一致） |

**关键点**：pp512 用默认 ubatch=512 也不再慢——首次的 267 t/s 不再出现。干扰是单边、中途发生的（同轮 ROCm 的 pp256 正常而 pp512 异常）。

## 三、真实 API（llama-server）

长 prompt（2352 token）+ 64 输出，关闭 prefix cache，每次不同 prompt。

### 3.1 首次轮（顺序执行、两服务曾同开抢资源）

| 后端 | prefill (t/s) | decode (t/s) | wall |
|---|---:|---:|---:|
| Vulkan | 1309.9 | 58.4 | 2.93 s |
| ROCm | 1411.1 | 59.9 | 2.77 s |

注：两服务同开时 Vulkan 一度假掉到 9 t/s（无效数据）；且首次脚本后两轮 prompt_n 只有 4（命中缓存），属无效数据，均已剔除。

### 3.2 空闲重跑轮（A-B-A 交替独占：Vulkan → ROCm → Vulkan）

| 段 | 后端 | run | wall (s) | prefill (t/s) | decode (t/s) | prompt_n |
|---|---|---|---:|---:|---:|---:|
| 1 | Vulkan | 1 | 2.966 | 1280.5 | 56.74 | 2352 |
| 1 | Vulkan | 2 | 2.974 | 1320.3 | 55.72 | 2352 |
| 1 | Vulkan | 3 | 3.046 | 1277.1 | 58.43 | 2352 |
| 2 | ROCm | 1 | 2.760 | 1380.5 | 59.96 | 2352 |
| 2 | ROCm | 2 | 2.529 | 1721.4 | 59.12 | 2352 |
| 2 | ROCm | 3 | 2.470 | 1785.9 | 58.52 | 2352 |
| 3 | Vulkan | 1 | 2.911 | 1296.1 | 58.53 | 2352 |
| 3 | Vulkan | 2 | 2.962 | 1316.6 | 57.08 | 2352 |
| 3 | Vulkan | 3 | 2.932 | 1336.3 | 56.71 | 2352 |

中位数汇总：

| 后端 | 段 | wall (s) | prefill (t/s) | decode (t/s) |
|---|---|---:|---:|---:|
| Vulkan | 1（开头） | 2.97 | 1280.5 | 56.74 |
| Vulkan | 3（收尾） | 2.93 | 1316.6 | 57.08 |
| ROCm | 2（中间） | 2.53 | 1721.4 | 59.12 |

**有效性证据**：Vulkan 首尾两段几乎重合（prefill 1280/1317、decode 56.7/57.1、wall 2.97/2.93），说明测试期间没有随时间漂移的干扰，A-B-A 可比。ROCm 首轮 prefill 1380.5 偏低（冷启动），后两轮 1721/1786 为稳态。

## 四、两轮对比：干扰轮 vs 空闲轮

| 指标 | 首次（干扰） | 空闲重跑 | 变化 |
|---|---:|---:|---|
| ROCm pp512 | 267.4 | 1785.8 / 2025.6 | 误判撤回，实际为 Vulkan 的 1.25–1.4 倍 |
| 真实 API ROCm prefill 优势 | +7.7% | +33% | 首次低估 |
| 真实 API wall 差 | 0.16 s | 0.42 s | 首次低估 |
| decode 差 | 2–11% | 2–4% | 均判定为基本持平 |
| GPU 3D 引擎占用 | 有外部负载（未监控） | 均值 4.4%、峰值 8.1%，无 >20% 样本 | 空闲确认 |

**干扰机制**：首次是先 Vulkan 后 ROCm 的顺序执行，用户的大显卡应用负载在 ROCm 段中途闯入，造成单边异常；顺序执行让偏差被错记到后端头上。修正为确认 GPU 空闲 + A-B-A 交替顺序 + 每次不同 prompt 关缓存。

## 五、最终结论

1. **撤回"pp512/pp1024 性能悬崖"**：外部负载假象，非 ubatch 边界、非 ROCm 缺陷。空闲下 ROCm prefill 稳定且更快。
2. **decode 基本持平**：56–64 t/s，差 2–4% 方向不稳，是短输出场景真正瓶颈，换 ROCm 无收益。
3. **端到端只省 0.42 秒/请求**：本地 4B 短输入短输出，prefill 优势只能兑现一小部分；真实使用若 GPU 有其他负载，空闲优势能否保持未经对称验证。
4. **部署成本远大于收益**：ROCm 需额外约 1 GB pip wheel + 架构专用 Tensile 数据 + 严格版本绑定；Vulkan 解压即用、跨厂通吃。
5. **维持现状**：默认走云端，本地 4B 仅离线兜底。即使按对 ROCm 最有利的空闲数据也不换。

## 六、部署事实

- ROCm 10 官方 zip **不含 HIP 驱动/运行库**：只有 `ggml-hip.dll`、`amdhip64_7.dll`、`amd_comgr.dll`、`rocm_kpack.dll`，缺 `hipblas.dll`、`rocblas.dll`、Tensile 数据，`--list-devices` 为空。
- 混用本机 ROCm 5.7 库 → `hipblasGemmEx unknown error`（ABI 不兼容）。
- 正解：AMD pip 源 `https://stable.repo.amd.com/rocm/whl-next/` 下 `rocm-sdk-core` / `rocm-sdk-device-gfx1102` / `rocm-sdk-libraries` 三个 10.0.0 wheel，复制 DLL 与 `rocblas/library/*gfx1102*` 到运行目录。参考 `woaooooo/llama-cpp-amd-windows`。
- 装元包 `rocm[device-gfx1102]==10.0.0` 会踩 H 盘缓存权限 + 缺 setuptools；直接下三个子 wheel 解压最快。

## 附：原始产物（已清理）

测试产物（约 6.6 GB）原在项目 `.build/_rocm_test/`，未入库、未动 `runtime/` 与发布包；**2026-11-30 晚按用户要求全部删除**。关键数字已逐条收录在本文第 二、三、四节，无需原始文件即可查询。

删除前包含：

| 文件 | 内容 |
|---|---|
| `micro_idle_rerun.txt` | 空闲微基准 8 条 llama-bench CSV 原始行 → 数字见 [2.2](#22-空闲重跑轮a-b-b-a-对称顺序gpu-监控确认空闲) |
| `api_idle_aba2.txt` | 空闲 A-B-A 真实 API 9 次请求原始 JSON → 数字见 [3.2](#32-空闲重跑轮a-b-a-交替独占vulkan--rocm--vulkan) |
| `api_idle_aba.txt` | 有缓存漏洞的第一版 A-B-A（后两轮 prompt_n=4，作废） |
| `gpu_idle_monitor.log` | 微基准期 GPU 3D 引擎占用采样（90 样本）→ 汇总见 [四](#四两轮对比干扰轮--空闲轮) |
| `rocm.zip` / `rocm/`、`wheels/`、`wheel_extract/`、`venv/` | ROCm 运行时、pip wheel、解压产物与临时环境 → 重建步骤见 [六](#六部署事实) |

测试局限：单卡（RX 7600 / gfx1102）、单模型、短输出；ROCm 10.0 用 pip wheel 补库而非官方 HIP SDK（Windows 本就没有官方 HIP SDK 10.0）；真实使用场景常伴随其他 GPU 负载，有负载时未做 A-B-A 对照；不外推到其他 AMD 架构或更大模型。
