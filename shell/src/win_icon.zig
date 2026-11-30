//! Windows 运行时窗口图标。
//!
//! 【为什么需要这个文件】
//! native-sdk 的 Windows 后端注册窗口类时 `WNDCLASSEXW.hIcon` / `hIconSm` 都留空
//! （webview2_host.cpp 的 registerClass）。Win32 对 hIcon == NULL 的处理是
//! 「由系统提供默认图标」——不是「用 exe 里的第一个图标资源」，所以标题栏、
//! 任务栏、Alt-Tab 全部显示系统空白图标。`app.rc` 把品牌 ico 编进 exe 资源段
//! 只解决了「资源管理器/快捷方式」看到的文件图标，管不到运行中的窗口。
//!
//! 【怎么修】
//! 窗口创建后主动发 WM_SETICON，把 exe 里 id=1 的图标挂到大/小两个槽位。
//! native-sdk 不给窗口句柄，这里起一个短命线程轮询本进程的顶层窗口，
//! 按类名 `NativeSdkWindowsHost` 认准主窗口，设完即退出（最多等 30 秒）。
//! 找不到类名时退回到「本进程第一个可见顶层窗口」，避免 SDK 改类名后失效。

const std = @import("std");
const builtin = @import("builtin");

/// app.rc 里的 `1 ICON "app.ico"`，资源 id 固定为 1。
const icon_resource_id: usize = 1;

const native_class = "NativeSdkWindowsHost";

const WM_SETICON: u32 = 0x0080;
const ICON_SMALL: usize = 0;
const ICON_BIG: usize = 1;
const IMAGE_ICON: u32 = 1;
const LR_DEFAULTSIZE: u32 = 0x0040;
const SM_CXSMICON: c_int = 49;
const SM_CYSMICON: c_int = 50;
const GCLP_HICON: c_int = -14;
const GCLP_HICONSM: c_int = -34;

var self_pid: u32 = 0;
var target: ?*anyopaque = null;
var fallback: ?*anyopaque = null;

/// 轮询本进程的顶层窗口，挑出主窗口。
fn enumProc(hwnd: *anyopaque, _: isize) callconv(.winapi) c_int {
    const GetWindowThreadProcessId = @extern(*const fn (*anyopaque, ?*u32) callconv(.winapi) u32, .{
        .name = "GetWindowThreadProcessId",
        .library_name = "user32",
    });
    const IsWindowVisible = @extern(*const fn (*anyopaque) callconv(.winapi) c_int, .{
        .name = "IsWindowVisible",
        .library_name = "user32",
    });
    const GetClassNameW = @extern(*const fn (*anyopaque, [*]u16, c_int) callconv(.winapi) c_int, .{
        .name = "GetClassNameW",
        .library_name = "user32",
    });

    var pid: u32 = 0;
    _ = GetWindowThreadProcessId(hwnd, &pid);
    if (pid != self_pid) return 1;
    if (IsWindowVisible(hwnd) == 0) return 1;
    if (fallback == null) fallback = hwnd;

    var buf: [64]u16 = undefined;
    const n = GetClassNameW(hwnd, &buf, buf.len);
    if (n > 0) {
        const cls = buf[0..@intCast(n)];
        const want = [_]u16{ 'N', 'a', 't', 'i', 'v', 'e', 'S', 'd', 'k', 'W', 'i', 'n', 'd', 'o', 'w', 's', 'H', 'o', 's', 't' };
        if (std.mem.eql(u16, cls, &want)) {
            target = hwnd;
            return 0; // 找到主窗口，停止枚举
        }
    }
    return 1;
}

/// 给窗口挂上 exe 内嵌的图标。
fn applyTo(hwnd: *anyopaque) void {
    const GetModuleHandleW = @extern(*const fn (?[*]const u16) callconv(.winapi) ?*anyopaque, .{
        .name = "GetModuleHandleW",
        .library_name = "kernel32",
    });
    const LoadImageW = @extern(*const fn (?*anyopaque, *const anyopaque, u32, c_int, c_int, u32) callconv(.winapi) ?*anyopaque, .{
        .name = "LoadImageW",
        .library_name = "user32",
    });
    const SendMessageW = @extern(*const fn (*anyopaque, u32, usize, isize) callconv(.winapi) isize, .{
        .name = "SendMessageW",
        .library_name = "user32",
    });
    const GetSystemMetrics = @extern(*const fn (c_int) callconv(.winapi) c_int, .{
        .name = "GetSystemMetrics",
        .library_name = "user32",
    });
    // 少数 shell 扩展 / Alt-Tab 实现读的是窗口类图标，类里是 NULL 时它们照样给默认图。
    // 设一次对同类后续窗口也生效。
    const SetClassLongPtrW = @extern(*const fn (*anyopaque, c_int, isize) callconv(.winapi) isize, .{
        .name = "SetClassLongPtrW",
        .library_name = "user32",
    });

    const hinst = GetModuleHandleW(null);
    // MAKEINTRESOURCE(1)：不是字符串指针，直接把 id 当指针传。
    const name: *const anyopaque = @ptrFromInt(icon_resource_id);

    // 大图标：任务栏按钮与 Alt-Tab 读这个槽位；LR_DEFAULTSIZE 让系统按当前 DPI 取。
    const big = LoadImageW(hinst, name, IMAGE_ICON, 0, 0, LR_DEFAULTSIZE);
    if (big) |h| {
        const v: isize = @intCast(@intFromPtr(h));
        _ = SendMessageW(hwnd, WM_SETICON, ICON_BIG, v);
        _ = SetClassLongPtrW(hwnd, GCLP_HICON, v);
    }

    // 小图标：标题栏读这个槽位，按系统小图标尺寸取，避免糊。
    const cx = GetSystemMetrics(SM_CXSMICON);
    const cy = GetSystemMetrics(SM_CYSMICON);
    const small = LoadImageW(hinst, name, IMAGE_ICON, cx, cy, 0);
    if (small) |h| {
        const v: isize = @intCast(@intFromPtr(h));
        _ = SendMessageW(hwnd, WM_SETICON, ICON_SMALL, v);
        _ = SetClassLongPtrW(hwnd, GCLP_HICONSM, v);
    }
}

fn worker() void {
    const EnumWindows = @extern(*const fn (*const fn (*anyopaque, isize) callconv(.winapi) c_int, isize) callconv(.winapi) c_int, .{
        .name = "EnumWindows",
        .library_name = "user32",
    });
    const Sleep = @extern(*const fn (u32) callconv(.winapi) void, .{
        .name = "Sleep",
        .library_name = "kernel32",
    });

    var i: usize = 0;
    while (i < 200) : (i += 1) { // 200 × 150ms = 30s
        target = null;
        fallback = null;
        _ = EnumWindows(enumProc, 0);
        if (target orelse fallback) |hwnd| {
            applyTo(hwnd);
            return;
        }
        Sleep(150);
    }
}

/// 在 `runWithOptions` 之前调用：窗口一出现就把品牌图标挂上去。
pub fn install() void {
    if (builtin.os.tag != .windows) return;
    const GetCurrentProcessId = @extern(*const fn () callconv(.winapi) u32, .{
        .name = "GetCurrentProcessId",
        .library_name = "kernel32",
    });
    self_pid = GetCurrentProcessId();
    // 线程起不来不影响主体功能，图标退化成系统默认。
    const t = std.Thread.spawn(.{}, worker, .{}) catch return;
    t.detach();
}
