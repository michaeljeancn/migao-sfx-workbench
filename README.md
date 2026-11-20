# 米糕声音坊 · 音效工作台

有声书后期用的音效 / 音乐建议工具链：规则库出建议 → 人工评审 → 规则回填 → 全书出稿 → 桌面应用。

工具与具体书目无关——换书只需换基调卡。

- 出品：**米糕声音坊**（音频工作室）
- 源码：`https://github.com/michaeljeancn/migao-sfx-workbench`
- 下载安装包：本仓库 [Releases](https://github.com/michaeljeancn/migao-sfx-workbench/releases)（初版提供 Windows 免安装绿色包）
- 问题反馈：`https://github.com/michaeljeancn/migao-sfx-feedback`（只收 issue）
- 开源协议：[Apache-2.0](LICENSE)（详见文末「开源协议」一节）

---

> **只看结论**：这是一个给有声书后期用的**桌面工具**。下载 Releases 里的 Windows 绿色包 → 解压双击 `migao-sfx.exe` → 选你的书稿 → 定基调 → 逐条看建议并确认 → 软件自动把音效/配乐建议写回 Word。全程不用装 Python、不用开终端、不用配模型。性能瓶颈在音频/文字模型，软件默认自带本地模型；没有显卡也能用（只是慢），也可在设置里改云端接口。

---

## 一、仓库长什么样

**唯一软件根是 `migao-sfx/`**。仓库根目录只放书稿类材料（不入库）与项目记忆。

```
migao-sfx/
├── engine/          Python 引擎：识别 → 建议 → 评审页 → 出稿，全部逻辑在这里
├── shell/           Zig 桌面外壳（app.json / src/main.zig / frontend/）
├── runtime/         llama.cpp 二进制            ← 不入库，tools/bootstrap.py 拉取
├── models/          Qwen3-4B 权重               ← 不入库，tools/bootstrap.py 拉取
├── tools/
│   ├── bootstrap.py 一条命令补齐 runtime + models
│   └── assets.json  下载清单：地址、大小、sha256
├── docs/
│   ├── 决策_桌面外壳与工程约束.md
│   └── 外壳设计_DESIGN.md
├── .toolchain/      zig / node24 / node_modules ← 不入库，本机工具链
├── .build/          构建缓存与回收站            ← 不入库
├── .local/          本书派生数据、其他书样本     ← 不入库
└── VERSION.json     发布记录：页面指纹、exe 路径与 sha256
```

为什么这样收：这三块（引擎 / 外壳 / 推理运行时）曾经分散在三个目录，模型放在引擎目录里、
运行时放父目录、外壳埋在工具目录下。结果是**「模型」这一环既不在仓库、也不在打包清单里**，
桌面版静默退回规则模式，跑 13 秒就“出稿”，谁都没发现。合并成一个软件根之后，
「这条管线有哪些组成」在目录树上就能直接看出来。

## 二、快速开始

```bash
git clone https://github.com/michaeljeancn/migao-sfx-workbench.git
cd 剧本/migao-sfx

# ① 体检：少了什么一目了然（不会下载）
python tools/bootstrap.py --check

# ② 补齐 llama.cpp 运行时 + Qwen3-4B-Instruct-2507 权重（约 2.4 GB）
python tools/bootstrap.py

# ③ 自检
python engine/selftest.py             # 规则自检 136 条
python engine/test_feedback_apply.py  # 反馈回填 21 条
```

`bootstrap.py` 用 `tools/assets.json` 里的清单工作：国内优先 ModelScope，失败回退 HuggingFace；
下载完按 `sha256` 校验，不符就删掉重来，绝不把不认识的权重喂给引擎。

想跑本地模型服务（开发调试用）：

```bash
python engine/serve.py --list     # 看模型在不在
python engine/serve.py 4b         # 前台起在 127.0.0.1:8080
```

> 桌面版**不需要**手动起服务：`migao_engine.py` 会在 `runtime/` + `models/` 找到
> `llama-server.exe` 与 gguf，自己拉起子进程（日志写 `engine/_llm_server.log`）。

## 三、常用命令

```bash
cd migao-sfx/engine

# ⓪ 导入新书第一步：选基调（可跳过；只有跳过才自动 --tone auto）
python style_picker.py --book 书名 --serve 8766 --serve-forever

# 全书出稿
python render_docx.py --all --grade 精配 --tone auto \
  --sfx fantastic --patch-dir 反馈补丁_本次 --out 定稿_全书.docx

# 自检
python selftest.py
python test_feedback_apply.py
python check_book_text_leak.py        # 原文闸门：≥200 字连续原文不得入库，非 0 就不要 push

# 桌面端发布（在 engine/ 下跑，脚本会自动定位 shell/ 与 .toolchain/）
python release_app.py --no-build       # 只重生成页面并同步到壳
python release_app.py --check-fresh    # 只跑内容新鲜度闸门
python release_app.py --verify         # 只校验现有产物版本
python release_app.py                  # 完整发布：重生成 → 同步 → 构建 → 打包 → 归位 → 验版
```

## 四、目录收敛带来的边界（重要）

搬目录不是纯搬家，这些约定跟着变了：

| 事项 | 现在 |
|---|---|
| 交付入口 | `migao-sfx/shell/zig-out/package/win/bin/migao-sfx.exe`（完整路径写在 `VERSION.json` 的 `运行入口`） |
| 引擎找模型 | 从引擎目录向上逐级找 `runtime/` `models/`（也兼容 `_llama_cpp_运行时/` 旧名），无绝对路径 |
| 构建工具链 | `migao-sfx/.toolchain/{zig,node24,node_modules}`，`release_app.py` 按此定位 |
| 回收站 | `migao-sfx/.build/_trash/`（旧包不删除，改名前留档） |
| 书稿类资源 | 由 `_up()` 向上查找，不再写死 `引擎目录/..` |

## 五、版本规则

页面里内嵌一段指纹：

```html
<meta name="app-build" content="be32255ff3e5 · 2026-11-14 01:10">
```

- 指纹 = 去掉该行后的全文 `sha256` 前 12 位。**页面任何改动，指纹必变。**
- 应用状态栏右下角显示同一串，截图即可判断版本；以 `VERSION.json` 的「页面指纹」为准。
- `release_app.py` 发布时比对**五处**：源页面 / 壳 dist / 包 resources / 包 bin / 构建输出 bin，任一处对不上就中止。
- **可运行性闸门**：两个可能被双击的 exe 同级都必须有 `frontend/dist/index.html` 且指纹一致，否则中止发布。
  2026-11-12 真机实测过一次 `Asset not found`，就是这条缺失导致的（详见 `docs/决策_桌面外壳与工程约束.md` §5.2）。
- **内容新鲜度闸门**：第 0 步不按 mtime 比，取产物生成时刻的 git 快照，比对当前引擎源码的 **AST 语义哈希**
  （剔除注释 / docstring / 纯输出语句）。MD 组只含 `sfx_tool.py` + `local_analyze.py`；
  PAGE 组（`review_harness / render_docx / precision / sfx_events / tone_layer`）变化只提示、不中止。
  单独检查：`python release_app.py --check-fresh`。

## 六、桌面外壳

- Native SDK（原 zero-native）v0.11.1 + Zig 0.16.0 + Windows WebView2。
- **唯一交付入口（双击这个）**：`shell/zig-out/package/win/bin/migao-sfx.exe`。
  `shell/zig-out/bin/migao-sfx.exe` 只是**构建产物**，不是交付入口。
- **资源必须与 exe 同级**（`frontend/dist`）：Windows 端 `asset_root` 相对进程 cwd 拼，双击时 cwd = exe 所在目录；
  缺了只显示 `Asset not found`（`webview2_host.cpp:5244` 返回 404，上游 issue #774）。
  `release_app.py` 把资源归位到**两个** exe 同级并逐一校验。
- **保存位置**：已选原稿时，过程材料写进 `原稿所在文件夹\<原稿名>.音效工作台\`（放不下回落
  `%APPDATA%\米糕声音坊\音效工作台\项目\`）；**成品放原稿同级文件夹**。
- **整目录移旧包会 WinError 5**：包内 `migao-sfx.exe.WebView2/` 让 `zig-out/package/win` 无法 rename。
  发布脚本改为「复制备份 → 就地覆盖 → 五处指纹比对」。
- Windows 无托管 Zig 下载，需自备 Zig 0.16.0（上游 issue #773）；放在 `.toolchain/zig/`。

## 七、应用界面（当前发布版）

入口 `engine/评审_应用版.html`，由 `评审_主书_第一章.html` + `make_app_page.py` 生成，**禁止直接改产物**。

| 区域 | 实际内容 |
|---|---|
| 菜单栏 | **唯一一套：系统原生菜单栏**，六组：文件 / 编辑 / 视图 / 项目 / 生成 / 帮助（`app.json` 的 `menus` + `commands`，点击经 Zig `event_fn` → 页面 `migao.menu` 事件）。页面内没有自绘菜单 |
| 顶栏 | 品牌、书名、项目 chip；右上角幽灵按钮全部保留、纸白实心**确认修改完毕**。没有项目时书名留空、两个按钮不出现 |
| 左侧功能区 | 四个入口：**逐条评审 / 项目文件 / 风格基调编辑 / 使用手册**（`Ctrl+1..4`）。左下角＝米糕声音坊标记（点开「关于」）＋深浅色开关 |
| 内容区 | ① 逐条评审＝**带颜色的样章**，建议块压在所属行上下（音乐＝洋红、音效＝绿、场景组合＝橄榄、转场＝蓝），点块弹评审面板；每行左侧浮动 `+` 可手工新增；右侧刻度轨可拖动跳行 ② 项目文件 ③ 风格基调编辑 ④ 使用手册 |
| 底部状态栏 | 就绪 / 项目目录路径 / 章节·档位·条数 / 处理进度 / 页面版本指纹 |
| 启动 | **启动屏 splash 覆盖加载空白**（跟随主题/进度提示/淡出），随后进入引导页；**不自动恢复上次项目**（`restore_state:false`） |

字体：正文用**思源黑体**（SIL OFL），缺失回落微软雅黑；不打包字体文件。
主题：浅色（暖白 `#faf9f6`）/ 深色（`#131312`）两套，只换 CSS 变量，记在 `localStorage['migao.theme']`。

词汇口径：`问题类型`、`第N行`、`推荐素材`、`本书避用`、`本书整体风格`。
主按钮只能叫**「确认修改完毕」**，次按钮只能叫**「全部保留」**。

## 八、流程由软件自己跑

用户只做三件事：**选文稿、定基调、看样章并点确认**。生成与写盘全在后台完成，不需要开终端。

| 用户动作 | 软件自动做什么 | 产出 |
|---|---|---|
| 点「保存基调」 | 基础识别 → 本地模型通读全文 → 生成样章评审 → 自动载入评审页 | `建议文档.md`、`评审\评审数据.json`、`评审\样章评审.html` |
| 点「确认修改完毕」 | 按处置重算全书 → 把建议写回 Word | 原稿同级目录的 `《书名》_音效音乐建议.docx` |

- **引擎随包**：`{exe 同级}/engine/` 放嵌入式 Python 3.13.9 + 引擎脚本（约 15 MB）。
  外壳用 `CreateProcessW` 拉起 `engine/python/python.exe -u engine/app/migao_engine.py`，
  以 `评审\_运行状态_<step>.json` 汇报进度，`评审\_运行日志_<step>.txt` 收 stdout 与崩溃栈。
- **进度窗**：阶段文字 + 百分比 + 已用时长，可「放到后台」；失败时给出「报告问题」。
- **模型层**：`_ensure_llm()` 先探测 `MIGAO_LLM_ENDPOINT`（默认 `127.0.0.1:8080`），没服务就自己 spawn
  `runtime/llama-server.exe`。找不到运行时/权重才降级规则模式，并在日志里说明——**不再静默降级**。
- **离线**：素材站只给可点的搜索页链接，不逐条抓条目（旧版逐条抓取会让整本卡在 58% 十几分钟）。

## 九、仓库内容边界

这个仓库是**产品仓库**，不含任何一本书的内容与创作资料。原则一句话：
**通用规则入库，具体某本书的数据留在本机。**

**不入库**

| 类别 | 内容 | 为什么 |
|---|---|---|
| 书稿 | 正文 `*.txt`、原稿 `*.docx`、`角色分配表.md` | 未发表作品 |
| 样章与处置 | `script_ch1.json`、`评审_主书_第一章.html`、`评审_样章_第一章.html`、`我的处置.json`、`feedback.json` | 含整章正文与真实评审记录 |
| 书味数据 | `book_tone.local.json`、`exclusion_terms.local.json`、`sfx_material.local.json`、`ch1_reference_profile.local.json` | 某本书的基调卡 / 避用专名 / 素材覆盖 / 口味档 |
| 本书实测记录 | `穿插稿规格_v2.md`、`全书核对报告_v7.md`、`style_choice.json`、`tone_draft_*.json` | 角色名 + 行号 + 剧情细节 |
| 本机产物 | `VERSION.json`、`.local/`、`.build/`、`.toolchain/`、`runtime/`、`models/`、`zig-out/`、`_engine_dist/` | 绝对路径 / 二进制 / 构建缓存 |
| AI 协作状态 | `.workbuddy/` | 本机记忆与决策过程 |

**入库**：引擎全部脚本与**通用**规则表、外壳源码、`tools/` 清单与脚本、文档、品牌标识、
`评审_应用版.html`（内联数据已由 `make_app_page.py` 清空）。

**数据分层怎么工作**

`book_tone.json` / `exclusion_terms.json` / `sfx_material.json` / `ch1_reference_profile.json`
入库的都是**通用版**（家族词表、场景修正、env/action 词表；书的条目为空）。
具体某本书的设定放在同目录 `同名.local.json`，由 `datafiles.load()` 读取时合并 ——
本机行为与拆分前完全一致，公开仓库里则不含任一本书。`build_engine.py` 打包前也会先合并，
所以装出来的程序仍带自己的书味。

拿一份公开仓库想跑通自己的书：先 `python tools/bootstrap.py` 补齐模型与运行时，
再用 `python review_harness.py --script 你的原稿.docx --md 你的建议文档.md ...` 生成评审页，
基调卡由界面的「风格基调编辑」或 `style_picker.py` 产出（会写进 `.local`）。

**正文闸门**：整章、连续大段原文（≥200 字）一律不入库。提交前跑
`python engine/check_book_text_leak.py`，它**自动发现**本机书稿（仓库根、各级上级、
`.local/其他书样本/`），命中即中止、不 push。仓库里不写死任何书名。

## 十、品牌

出品：**米糕声音坊**。品牌标识由 `make_branding.py` 从源图派生（只做「纯色底 → 透明」与等比缩放，不改配色）。

- 应用内使用位置：**仅「关于」面板**（浅色底，用 `mark-dark.png`）。
- 标识**不作为应用图标**；bar+wordmark 版本在 24px 以下不可辨，不要塞进顶栏。
- 遵守《米糕声音坊-品牌Logo使用规范》：不拉伸压扁、不加描边阴影、不放大橙色占比、四周留白不小于标记高度 1/4。

---

## 十一、下载与安装（使用者）

1. 打开本仓库 [Releases](https://github.com/michaeljeancn/migao-sfx-workbench/releases)，下载 `migao-sfx-windows-x64-portable-<版本>.zip`。
2. 解压到任意目录（**不要放在系统盘只读位置**），双击 `bin\migao-sfx.exe`。这是免安装绿色包，不需要管理员权限、不写注册表。
3. 首次运行时，在「编辑 → 设置…」里选择模型安装源（默认国内代理，可选官方），点下载把 4B 模型拉到包内 `models/`（约 2.4 GB）。也可以填入自己的云端接口地址与 Key。
4. 之后按「选文稿 → 定基调 → 看样章点确认」三步走，成品 Word 落在原稿同级目录。

> 当前初版只提供 **Windows x64** 绿色包。Linux / macOS 可按下文「快速开始」从源码运行引擎（纯 Python 标准库）；桌面外壳的原生安装包暂未提供。
>
> 卸载：直接删掉解压目录即可；项目数据写在你的原稿文件夹和 `%APPDATA%\米糕声音坊\音效工作台\`，如不再需要一并删除。

---

## 十二、开源协议

**本应用（本项目源码与文档）采用 [Apache License 2.0](LICENSE)。**

选择 Apache-2.0 是为了与项目实际依赖的组件保持一致、且能合规地随包分发：桌面外壳框架 Native SDK 与 Qwen3 模型本身就是 Apache-2.0；Zig / llama.cpp / Vite 是 MIT；嵌入式 Python 是 PSF、字体是 OFL —— 这些都能被 Apache-2.0 项目合法包含。各组件的原始许可与归属见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

| 组件 | 用途 | 协议 | 是否随包分发 |
|---|---|---|---|
| 本项目代码 / 文档 | 引擎、外壳配置、页面、说明 | Apache-2.0 | 是 |
| Native SDK（`vercel-labs/native` v0.11.1） | 桌面外壳 / WebView 容器 | Apache-2.0 | 编译进 exe |
| Qwen3-4B-Instruct-2507（unsloth GGUF） | 本地音乐判断模型 | Apache-2.0 | 用户安装时下载 |
| Zig 0.16.0 | 编译外壳 | MIT | 否（仅构建期） |
| llama.cpp b12244 | 本地推理运行时 | MIT | 用户安装时下载 |
| WebView2 Runtime / WebView2Loader.dll | Windows 系统 WebView 及加载器 | 运行时为系统组件；Loader 为 BSD-3-Clause（Microsoft） | 加载器随包，运行时依赖系统 |
| Python 3.13.9（embeddable） | 随包引擎运行时 | PSF License | 是 |
| Vite 8 / Pillow | 构建期打包 / 图片处理 | MIT / HPND | 否（仅构建期） |
| 思源黑体 Source Han Sans | 界面字体 | SIL OFL 1.1 | 否（系统字体，不打包） |

说明：

- **可商用、可修改、可再分发**，但需保留 LICENSE 与第三方声明、标明改动；详细条款见 [LICENSE](LICENSE)。
- 商标：「米糕声音坊」为出品方标识，Apache-2.0 **不授予**商标使用权（见协议第 6 条）；品牌标识的使用另遵 `migao-sfx/engine/branding/` 相关规范。
- 模型权重与素材站链接各有其独立许可，下载/使用前请遵守来源方条款；本项目链接仅指向搜索页，不转存素材。
- 「不入库」的书稿、项目数据不属于开源范围。

---

面向审听人员的完整说明见 `engine/评审页使用指南.md`。
