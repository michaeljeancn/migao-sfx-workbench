# 第三方组件声明 / Third-Party Notices

米糕声音坊 · 音效工作台（以下简称「本应用」）采用 Apache License 2.0（见 [LICENSE](LICENSE)）。
本声明列出本应用在开发、构建与运行中用到的第三方组件及其许可，便于下游使用者履行各自的许可义务。
协议名称以各组件随附的原始许可文件为准；下面的链接仅作说明。

## 一、随交付包分发或下载的组件

| 组件 | 版本 | 许可 | 版权 / 来源 | 在本应用中的角色 |
|---|---|---|---|---|
| Native SDK (`@native-sdk/cli` / `vercel-labs/native`) | 0.11.1 | Apache-2.0 | Vercel, Inc. | 桌面外壳框架与 WebView 容器；其源码经 Zig 编译进 `migao-sfx.exe` |
| WebView2Loader.dll | 随 Native SDK | BSD-3-Clause | Copyright (C) Microsoft Corporation | WebView2 加载器，随 Windows 绿色包分发 |
| Qwen3.5-4B Q4_K_M (GGUF, unsloth 量化) | 2507 | Apache-2.0 | Qwen (Alibaba Cloud) / unsloth | 本地 4B 兜底模型（云端不可用或用户选择本地档时使用）；用户选择本地模式时在设置页下载，不预置在源码仓库 |
| llama.cpp | b12244 | MIT | ggml-org / Georgi Gerganov | 本地推理运行时（`llama-server` 等），用户在设置页下载 |
| Python (embeddable) | 3.13.9 | PSF License | Python Software Foundation | 随包引擎运行时，位于包内 `engine/python/` |

> WebView2 **运行时本体**是 Windows 系统组件，由目标机器提供或通过系统更新安装；
> 上表的 BSD-3-Clause 仅指随包分发的 `WebView2Loader.dll`。

## 二、仅构建期使用、不随交付包分发的组件

| 组件 | 许可 | 用途 |
|---|---|---|
| Zig | MIT | 编译桌面外壳 |
| Vite | MIT | 前端资源打包 |
| Pillow (PIL) | HPND (Historical Permission Notice and Disclaimer) | 构建期品牌图片处理 |
| Node.js / npm | MIT | 构建期工具链 |

## 三、字体

界面使用**思源黑体 (Source Han Sans)**，许可为 **SIL Open Font License 1.1**。
本应用依赖目标系统已安装的字体，不打包、不转存字体文件。

## 四、素材与模型来源

- 音效/配乐建议中的素材站链接（Freesound、爱给网等）仅指向**搜索页**，不抓取、不转存条目；
  素材的使用须遵守各站点与具体素材的许可（多为 CC0，但以页面标注为准）。
- 模型权重从 ModelScope / HuggingFace 下载，地址与 SHA-256 固化在 `migao-sfx/tools/assets.json`；
  使用前请阅读来源仓库的模型卡与许可。

## 五、商标

「米糕声音坊」及本应用名称、标识为出品方所有。Apache License 2.0 第 6 条明确**不授予**商标或产品名称的使用权；
品牌标识的使用另遵 `migao-sfx/engine/branding/` 相关规范。

---

如需完整许可文本，请访问各组件的项目主页，或查阅交付包内对应目录随附的许可文件。
