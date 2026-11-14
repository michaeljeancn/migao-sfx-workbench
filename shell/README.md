# Shelltest

A minimal native-sdk desktop app with a web frontend.

## Setup

`zig build dev`, `zig build run`, and `zig build package` install frontend dependencies automatically. To install them explicitly, run:

```sh
npm install --prefix frontend
```

The build defaults to the SDK that ships with this repo's toolchain,
addressed relative to this directory (no absolute paths baked in):

```text
../.toolchain/node_modules/@native-sdk/cli
```

`release_app.py` passes an absolute path through `NATIVE_SDK_PATH`, so packaging
does not depend on this default. For a plain `zig build` elsewhere, either put the
SDK at that relative location or override it:

```sh
zig build -Dnative-sdk-path=/path/to/native-sdk
```

## Commands

```sh
zig build dev
zig build run
zig build test
zig build package
native doctor --manifest app.json
```

`zig build dev` starts the frontend dev server from `app.json`, waits for it, and launches the native shell with `NATIVE_SDK_FRONTEND_URL`.

Frontend:

- Type: vite
- Production assets: `frontend/dist`
- Dev URL: `http://127.0.0.1:5173/`

## Web Engines

The generated app defaults to the system WebView. On macOS you can switch to Chromium/CEF with:

```sh
native cef install
zig build run -Dplatform=macos -Dweb-engine=chromium
```

`native cef install` downloads Native SDK's prepared CEF runtime, including the native wrapper library.

For one-command local setup, opt into build-time install:

```sh
zig build run -Dplatform=macos -Dweb-engine=chromium -Dcef-auto-install=true
```

Use `-Dcef-dir=/path/to/cef` when you keep CEF outside the platform default under `third_party/cef`.

```sh
native doctor --web-engine chromium
```

Diagnostics:

- Set `NATIVE_SDK_LOG_DIR` to override the platform log directory during development.
- Set `NATIVE_SDK_LOG_FORMAT=text|jsonl` to choose persistent log format.
