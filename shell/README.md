# 米糕声音坊 · 文稿工作台（桌面外壳）

这是 Zig + WebView 的桌面壳。仓库根目录是 `migao-sfx/`（项目骨架、Python 引擎、发布脚本都在那里），本目录只放壳与前端资源。

## 前端页面只有一个真源

`frontend/dist/index.html` 是**真实界面**，由 `engine/make_app_page.py` 生成（约 300 KB，内联全部中文界面与评审数据），不入库。发布链路 `engine/release_app.py` 会重新生成并同步到 `frontend/dist/`、`bin/frontend/dist/`、`resources/frontend/dist/` 三处，再校验指纹一致。

`frontend/index.html`、`frontend/src/main.js`、`frontend/src/styles.css` 是 SDK 留下的默认模板（标题 Shelltest，约 818 B），**不参与发布**。

⚠ **不要直接跑 `zig build run` 或 `zig build package`**：这两个步骤依赖 `frontend-build`，它会执行 Vite 构建并清空 `dist/`，把真实页面覆盖成 818 B 的空壳。发布只走 `python engine/release_app.py`，它调用的是 `native build --yes`，不经过 Vite。`zig build test` 是安全的，不会碰前端。

## Setup

构建默认使用本仓库 toolchain 里的 SDK，按本目录相对路径解析（不写死绝对路径）：

```text
../.toolchain/node_modules/@native-sdk/cli
```

`release_app.py` 通过 `NATIVE_SDK_PATH` 传入绝对路径，因此打包不依赖这个默认值。在别处直接 `zig build` 时，把 SDK 放到上述相对位置，或显式指定：

```sh
zig build -Dnative-sdk-path=/path/to/native-sdk
```

只需安装前端模板依赖时（通常不需要，见上面的警告）：

```sh
npm install --prefix frontend
```

## 常用命令

```sh
python engine/release_app.py        # 正式发布：生成页面 → 构建 → 打包 → 校验
python engine/release_app.py --verify   # 只校验现有产物
python engine/release_app.py --check-fresh  # 只跑内容新鲜度闸门
cd engine && python selftest.py     # 引擎离线回归（无需模型）
cd shell && zig build test -Dplatform=null  # 壳逻辑测试（不碰前端）
```

`zig build dev` 会启动 Vite 开发服务器并拉起壳，**同样会覆盖 `dist/`**，除非你明确知道自己在改模板，否则不要跑。

## Web Engines

默认使用系统 WebView。macOS 可切换 CEF：

```sh
native cef install
zig build run -Dplatform=macos -Dweb-engine=chromium
```

`native cef install` 会下载 Native SDK 准备好的 CEF 运行时（含原生包装库）。想让构建阶段自动安装：

```sh
zig build run -Dplatform=macos -Dweb-engine=chromium -Dcef-auto-install=true
```

CEF 不在平台默认位置时用 `-Dcef-dir=/path/to/cef` 指定。

```sh
native doctor --web-engine chromium
```

## Diagnostics

- 设置 `NATIVE_SDK_LOG_DIR` 可改开发期日志目录。
- 设置 `NATIVE_SDK_LOG_FORMAT=text|jsonl` 可选持久化日志格式。
