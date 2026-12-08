const std = @import("std");
const runner = @import("runner");
const native_sdk = @import("native_sdk");
const win_icon = @import("win_icon.zig");

pub const panic = std.debug.FullPanic(native_sdk.debug.capturePanic);

/// 桌面壳里没有本地服务：评审页点「确认修改完毕」时，通过原生 bridge
/// 把处置 JSON 直接写到 exe 同级的 我的处置.json，供 apply_feedback.py 消费。
/// 浏览器/本地服务模式仍走原来的同源 POST /submit，互不影响。
const save_command = "migao.saveFeedback";
const feedback_path = "我的处置.json";

/// 「本书风格」菜单里重选基调/风格（或跳过）时，把选择写到
/// exe 同级 我的基调选择.json；桌面包已带生成引擎，这里保存的只是待应用的选择，
/// 下次出稿时读取。跳过写 tone_mode=auto。
const tone_command = "migao.saveTone";
const tone_path = "我的基调选择.json";

// ===== 文稿项目（原稿）骨架 =====
// 规格见 音效音乐建议工具_proto/migao_project.py。桌面壳按同一 schema 创建
// 项目.json；过程材料挂项目目录，成品放原稿同级。
const create_command = "migao.project.create";
const describe_command = "migao.project.describeSource";
const read_command = "migao.fs.readText";
const chunk_command = "migao.fs.readTextChunk";
const chunk_bytes = 128 * 1024;
const write_command = "migao.fs.writeText";
const mkdir_command = "migao.fs.ensureDir";
const appdata_command = "migao.fs.appData";
const exists_command = "migao.fs.exists";
const quit_command = "migao.app.quit";

/// 「帮助 → 报告问题」的两条出口。都交给系统默认程序（Windows 走 ShellExecuteW），
/// **不走 native-sdk.os.openUrl**：那条路要过 security.navigation.external_links 的
/// 编译期策略，实测连白名单里的 GitHub 地址也会被判 NavigationDenied，
/// 用户只能改注册表或组策略才能发出去，不能让普通用户去折腾。
/// 为防止页面被注入后乱开程序，这里自己卡死两个前缀 + 长度上限。
const feedback_mail_command = "migao.feedback.mail";
const feedback_open_command = "migao.feedback.open";
const feedback_mail_to = "mailto:michaeljeancn@outlook.com";
const feedback_issue_prefix = "https://github.com/michaeljeancn/migao-sfx-feedback/";
const release_root = "https://github.com/michaeljeancn/migao-sfx-workbench/releases";
const release_prefix = "https://github.com/michaeljeancn/migao-sfx-workbench/releases/";
const site_root = "https://michaeljeancn.github.io";
const site_prefix = "https://michaeljeancn.github.io/";
/// 「推荐素材」的两个搜索地址也走这条 ShellExecuteW 出口（页面统一 preventDefault + 桥命令）。
/// 只认这两个站点/路径前缀，避免被注入任意网址拉起系统程序。
const material_fs_prefix = "https://freesound.org/search/?q=";
const material_aigei_prefix = "https://www.aigei.com/s?type=cc_music&q=";
/// 设置页「去申请 API Key」的五个固定地址。只认精确前缀，用户输入不到这里。
const key_deepseek_prefix = "https://platform.deepseek.com/api_keys";
const key_qwen_prefix = "https://dashscope.console.aliyun.com/apiKey";
const key_glm_prefix = "https://open.bigmodel.cn/usercenter/apikeys";
const key_kimi_prefix = "https://platform.moonshot.cn/console/api-keys";
const key_openai_prefix = "https://platform.openai.com/api-keys";

const project_file = "项目.json";
const project_dir_suffix = ".文稿工作台";
const appdata_rel = "\\米糕声音坊\\文稿工作台";
const source_max = 64 * 1024 * 1024;

/// 只允许本地页面调用；外部导航已被 app.json 的 allowed_origins 挡住。
/// 资产页在 Windows 上的虚拟 origin 见 webview2_host.cpp 的 kAssetVirtualOrigin。
const save_origins = [_][]const u8{
    "zero://app",
    "zero://inline",
    "https://native-sdk-app.localhost",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:8765",
    "http://127.0.0.1:8799",
    "file://local",
};

// 写 JSON 字符串（Windows 路径含反斜杠，必须转义；中文 UTF-8 原样输出）。
fn writeJsonString(w: *std.Io.Writer, s: []const u8) !void {
    const digits = "0123456789abcdef";
    try w.writeByte('"');
    for (s) |c| {
        switch (c) {
            '"' => try w.writeAll("\\\""),
            '\\' => try w.writeAll("\\\\"),
            '\n' => try w.writeAll("\\n"),
            '\r' => try w.writeAll("\\r"),
            '\t' => try w.writeAll("\\t"),
            else => {
                if (c < 0x20) {
                    try w.writeAll("\\u00");
                    try w.writeByte(digits[c >> 4]);
                    try w.writeByte(digits[c & 0xf]);
                } else {
                    try w.writeByte(c);
                }
            },
        }
    }
    try w.writeByte('"');
}

fn writeStrField(w: *std.Io.Writer, key: []const u8, value: []const u8, comma: bool) !void {
    try w.writeByte('"');
    try w.writeAll(key);
    try w.writeAll("\":");
    try writeJsonString(w, value);
    if (comma) try w.writeByte(',');
    try w.writeByte('\n');
}

fn writeNumField(w: *std.Io.Writer, key: []const u8, value: i64, comma: bool) !void {
    var nb: [24]u8 = undefined;
    const ns = try std.fmt.bufPrint(&nb, "{d}", .{value});
    try w.writeByte('"');
    try w.writeAll(key);
    try w.writeAll("\":");
    try w.writeAll(ns);
    if (comma) try w.writeByte(',');
    try w.writeByte('\n');
}

fn writeBoolField(w: *std.Io.Writer, key: []const u8, value: bool, comma: bool) !void {
    try w.writeByte('"');
    try w.writeAll(key);
    try w.writeAll("\":");
    try w.writeAll(if (value) "true" else "false");
    if (comma) try w.writeByte(',');
    try w.writeByte('\n');
}

/// 取 payload 里的字符串字段。必须 dupe 出来再 deinit：
/// parsed.value 里的 string 指向解析器的临时分配，直接返回会在 deinit 后
/// 变成悬垂指针（Windows 路径转 UTF-16 时会读野指针并段错误）。
/// 调用方负责 free 返回的切片。
fn strField(context: *App, payload: []const u8, key: []const u8) ![]u8 {
    if (payload.len == 0) return try context.gpa.dupe(u8, "");
    const parsed = std.json.parseFromSlice(std.json.Value, context.gpa, payload, .{}) catch
        return try context.gpa.dupe(u8, "");
    defer parsed.deinit();
    const s: []const u8 = switch (parsed.value) {
        .object => |o| blk: {
            const v = o.get(key) orelse break :blk "";
            break :blk switch (v) { .string => |t| t, else => "" };
        },
        else => "",
    };
    return try context.gpa.dupe(u8, s);
}

fn okWithPath(output: []u8, path: []const u8) ![]const u8 {
    var w = std.Io.Writer.fixed(output);
    try w.writeAll("{\"ok\":true,\"path\":");
    try writeJsonString(&w, path);
    try w.writeByte('}');
    return w.buffered();
}

fn okTrue(output: []u8) ![]const u8 {
    return std.fmt.bufPrint(output, "{{\"ok\":true}}", .{});
}

// ===== 旧通道：处置 / 基调选择 =====

fn saveFeedback(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    const self: *App = @ptrCast(@alignCast(context));
    const payload = invocation.request.payload;
    if (payload.len == 0 or std.mem.eql(u8, payload, "null")) return error.EmptyFeedback;
    // Zig 0.16：std.fs.cwd() 已移除，路径 API 走 std.Io.Dir + init.io
    try std.Io.Dir.cwd().writeFile(self.io, .{ .sub_path = feedback_path, .data = payload });
    return okWithPath(output, feedback_path);
}

fn saveTone(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    const self: *App = @ptrCast(@alignCast(context));
    const payload = invocation.request.payload;
    if (payload.len == 0 or std.mem.eql(u8, payload, "null")) return error.EmptyToneChoice;
    try std.Io.Dir.cwd().writeFile(self.io, .{ .sub_path = tone_path, .data = payload });
    return okWithPath(output, tone_path);
}

// ===== 通用文件原语（页面按项目 schema 读写过程材料） =====

fn fsReadText(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    const self: *App = @ptrCast(@alignCast(context));
    const path = try strField(self, invocation.request.payload, "path");
    defer self.gpa.free(path);
    if (path.len == 0) return error.MissingPath;
    // 文件还不存在不是错误：页面在任务开始前就会轮询状态文件。
    // 之前这里抛 FileNotFound，被记成 bridge 错误，"报告问题"里全是噪音。
    const data = std.Io.Dir.cwd().readFileAlloc(self.io, path, self.gpa, std.Io.Limit.limited(8 * 1024 * 1024)) catch |err| switch (err) {
        error.FileNotFound => {
            var w = std.Io.Writer.fixed(output);
            try w.writeAll("{\"ok\":false,\"missing\":true,\"text\":\"\"}");
            return w.buffered();
        },
        else => return err,
    };
    defer self.gpa.free(data);
    var w = std.Io.Writer.fixed(output);
    try w.writeAll("{\"ok\":true,\"text\":");
    try writeJsonString(&w, data);
    try w.writeByte('}');
    return w.buffered();
}

// 大文件分片读：页面读 4MB+ 的角色判定数据时走这里，避开桥接层 1MB 结果上限。
// 按换行切块，保证 UTF-8 边界安全；页面把 text 逐片拼接后再 JSON.parse。
fn fsReadTextChunk(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    const self: *App = @ptrCast(@alignCast(context));
    const payload = invocation.request.payload;
    const path = try strField(self, payload, "path");
    defer self.gpa.free(path);
    if (path.len == 0) return error.MissingPath;
    const off_text = try strField(self, payload, "offset");
    defer self.gpa.free(off_text);
    var offset = std.fmt.parseInt(usize, off_text, 10) catch 0;
    const data = std.Io.Dir.cwd().readFileAlloc(self.io, path, self.gpa, std.Io.Limit.limited(8 * 1024 * 1024)) catch |err| switch (err) {
        error.FileNotFound => {
            var w = std.Io.Writer.fixed(output);
            try w.writeAll("{\"ok\":false,\"missing\":true,\"text\":\"\"}");
            return w.buffered();
        },
        else => return err,
    };
    defer self.gpa.free(data);
    if (offset > data.len) offset = data.len;
    var end = @min(offset + chunk_bytes, data.len);
    if (end < data.len) {
        var cut = end;
        while (cut > offset and data[cut - 1] != '\n') cut -= 1;
        if (cut > offset) end = cut;
    }
    var w = std.Io.Writer.fixed(output);
    try w.writeAll("{\"ok\":true,\"text\":");
    try writeJsonString(&w, data[offset..end]);
    var tail: [96]u8 = undefined;
    const tail_s = try std.fmt.bufPrint(&tail, ",\"next\":{d},\"done\":{s}}}", .{ end, if (end >= data.len) "true" else "false" });
    try w.writeAll(tail_s);
    return w.buffered();
}

fn fsWriteText(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    const self: *App = @ptrCast(@alignCast(context));
    const payload = invocation.request.payload;
    const path = try strField(self, payload, "path");
    defer self.gpa.free(path);
    const text = try strField(self, payload, "text");
    defer self.gpa.free(text);
    if (path.len == 0) return error.MissingPath;
    try std.Io.Dir.cwd().writeFile(self.io, .{ .sub_path = path, .data = text });
    return okWithPath(output, path);
}

fn fsEnsureDir(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    const self: *App = @ptrCast(@alignCast(context));
    const path = try strField(self, invocation.request.payload, "path");
    defer self.gpa.free(path);
    if (path.len == 0) return error.MissingPath;
    try std.Io.Dir.createDirPath(std.Io.Dir.cwd(), self.io, path);
    return okWithPath(output, path);
}

fn fsExists(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    const self: *App = @ptrCast(@alignCast(context));
    const path = try strField(self, invocation.request.payload, "path");
    defer self.gpa.free(path);
    if (path.len == 0) return std.fmt.bufPrint(output, "{{\"ok\":true,\"exists\":false}}", .{});
    std.Io.Dir.accessAbsolute(self.io, path, .{}) catch {
        return std.fmt.bufPrint(output, "{{\"ok\":true,\"exists\":false}}", .{});
    };
    return std.fmt.bufPrint(output, "{{\"ok\":true,\"exists\":true}}", .{});
}

fn appDataPath(self: *App, output: []u8) ![]const u8 {
    const base = self.env_map.get("APPDATA") orelse "";
    var w = std.Io.Writer.fixed(output);
    try w.writeAll("{\"ok\":true,\"appdata\":");
    try writeJsonString(&w, base);
    try w.writeAll(",\"projects\":");
    var pb: [1024]u8 = undefined;
    const projects = try std.fmt.bufPrint(&pb, "{s}{s}\\项目", .{ base, appdata_rel });
    try writeJsonString(&w, projects);
    try w.writeAll(",\"index\":");
    var ib: [1024]u8 = undefined;
    const index = try std.fmt.bufPrint(&ib, "{s}{s}\\项目索引.json", .{ base, appdata_rel });
    try writeJsonString(&w, index);
    try w.writeByte('}');
    return w.buffered();
}

fn fsAppData(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    _ = invocation;
    const self: *App = @ptrCast(@alignCast(context));
    return appDataPath(self, output);
}

fn appQuit(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    _ = context;
    _ = invocation;
    // 菜单「退出」。窗口 close_policy 默认 quit，这里用进程级退出兜底，
    // 避免自绘界面里 window.close() 被 WebView 拦下导致菜单点了没反应。
    _ = try okTrue(output);
    std.process.exit(0);
}

// ===== 引擎（Python）=====

/// 生成类动作由外壳自己拉起引擎跑完，页面只轮询状态文件。
/// 用户全程不碰终端：点「保存基调」就出样章、点「确认修改完毕」就出全书成品。
/// 这里只认固定的几个步骤名，argv 由壳拼装——页面永远不能指定可执行文件或任意参数，
/// 免得页面被注入后变成任意命令执行通道。
/// 必须与 migao_engine.py 的 STEPS 同步，否则页面点按钮会报 BadStep。
const engine_command = "migao.engine.run";
// settings 不是出稿步骤：不需要项目目录，页面传设置目录即可（状态/日志就落在那里，
// 不建 评审 子目录——设置属于这台机器，不该按项目组织）。
const engine_steps = [_][]const u8{ "analyze", "cast", "review", "deliver", "render", "metrics", "settings", "quota" };
const engine_app_rel = "\\engine\\app";
const engine_python_rel = "\\engine\\python\\python.exe";
const engine_script_rel = "\\engine\\app\\migao_engine.py";

fn exeDir(self: *App, buf: []u8) ![]const u8 {
    _ = self;
    if (@import("builtin").os.tag != .windows) return error.Unsupported;
    const GetModuleFileNameW = @extern(*const fn (
        ?*anyopaque,
        [*]u16,
        u32,
    ) callconv(.winapi) u32, .{ .name = "GetModuleFileNameW", .library_name = "kernel32" });
    var wide: [2048]u16 = undefined;
    const n = GetModuleFileNameW(null, &wide, wide.len);
    if (n == 0 or n >= wide.len) return error.ExePathFailed;
    const len = try std.unicode.utf16LeToUtf8(buf, wide[0..n]);
    const full = buf[0..len];
    if (std.mem.lastIndexOfScalar(u8, full, '\\')) |i| return full[0..i];
    return full;
}

fn accessOk(self: *App, path: []const u8) bool {
    std.Io.Dir.accessAbsolute(self.io, path, .{}) catch return false;
    return true;
}

fn engineRun(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    const self: *App = @ptrCast(@alignCast(context));
    const step = try strField(self, invocation.request.payload, "step");
    defer self.gpa.free(step);
    const project = try strField(self, invocation.request.payload, "project");
    defer self.gpa.free(project);
    // 作业号：页面对同一份状态文件轮询，必须先认这个号。
    // 不传的话状态里的 token 为空，页面会读到上一轮残留的 done，秒「完成」。
    const token = try strField(self, invocation.request.payload, "token");
    defer self.gpa.free(token);
    return spawnEngine(self, step, project, token, output);
}

/// 真正干活的一段：拼命令行 → CreateProcessW 拉起引擎 → 返回状态/日志路径。
/// 单独拆出来是为了能脱离 WebView 自检（MIGAO_ENGINE_SELFTEST 环境变量），
/// 发布前在本机直接验「壳能不能把引擎跑起来」。
fn spawnEngine(self: *App, step: []const u8, project: []const u8, token: []const u8, output: []u8) anyerror![]const u8 {
    if (project.len == 0) return error.MissingPath;

    var step_ok = false;
    for (engine_steps) |s| {
        if (std.mem.eql(u8, s, step)) step_ok = true;
    }
    if (!step_ok) return error.BadStep;

    const builtin = @import("builtin");
    if (builtin.os.tag != .windows) return error.Unsupported;

    var dir_buf: [2048]u8 = undefined;
    const dir = try exeDir(self, &dir_buf);
    const py = try std.fmt.allocPrint(self.gpa, "{s}{s}", .{ dir, engine_python_rel });
    defer self.gpa.free(py);
    const script = try std.fmt.allocPrint(self.gpa, "{s}{s}", .{ dir, engine_script_rel });
    defer self.gpa.free(script);
    const app_dir = try std.fmt.allocPrint(self.gpa, "{s}{s}", .{ dir, engine_app_rel });
    defer self.gpa.free(app_dir);

    // 包不完整就立刻说清楚，别让用户盯着一个永远不动的进度条
    if (!accessOk(self, py)) return error.EngineMissing;
    if (!accessOk(self, script)) return error.EngineMissing;

    const is_settings = std.mem.eql(u8, step, "settings") or
        std.mem.eql(u8, step, "quota");
    const status = if (is_settings)
        try std.fmt.allocPrint(self.gpa, "{s}\\_运行状态_{s}.json", .{ project, step })
    else
        try std.fmt.allocPrint(self.gpa, "{s}\\评审\\_运行状态_{s}.json", .{ project, step });
    defer self.gpa.free(status);
    const log = if (is_settings)
        try std.fmt.allocPrint(self.gpa, "{s}\\_运行日志_{s}.txt", .{ project, step })
    else
        try std.fmt.allocPrint(self.gpa, "{s}\\评审\\_运行日志_{s}.txt", .{ project, step });
    defer self.gpa.free(log);
    if (!is_settings) {
        const review_dir = try std.fmt.allocPrint(self.gpa, "{s}\\评审", .{project});
        defer self.gpa.free(review_dir);
        std.Io.Dir.cwd().createDir(self.io, review_dir, .default_dir) catch {};
    }

    // 命令行走自拼装：路径可能含空格与中文，全部加引号；带引号的路径直接拒绝（不猜转义）
    var cmd_buf: [8192]u8 = undefined;
    var w = std.Io.Writer.fixed(&cmd_buf);
    const parts = [_][]const u8{ py, "-u", script, "--step", step, "--project", project, "--status", status };
    for (parts, 0..) |p, i| {
        if (std.mem.indexOfScalar(u8, p, '"') != null) return error.BadPath;
        if (i != 0) try w.writeByte(' ');
        try w.writeByte('"');
        try w.writeAll(p);
        try w.writeByte('"');
    }
    if (token.len > 0) {
        if (std.mem.indexOfScalar(u8, token, '"') != null) return error.BadPath;
        try w.writeAll(" --token \"");
        try w.writeAll(token);
        try w.writeByte('"');
    }
    const cmd = try std.unicode.utf8ToUtf16LeAllocZ(self.gpa, w.buffered());
    defer self.gpa.free(cmd);
    const cwd = try std.unicode.utf8ToUtf16LeAllocZ(self.gpa, app_dir);
    defer self.gpa.free(cwd);
    const log_w = try std.unicode.utf8ToUtf16LeAllocZ(self.gpa, log);
    defer self.gpa.free(log_w);

    const kernel32 = struct {
        const STARTUPINFOW = extern struct {
            cb: u32 = 0,
            lpReserved: ?[*:0]u16 = null,
            lpDesktop: ?[*:0]u16 = null,
            lpTitle: ?[*:0]u16 = null,
            dwX: u32 = 0,
            dwY: u32 = 0,
            dwXSize: u32 = 0,
            dwYSize: u32 = 0,
            dwXCountChars: u32 = 0,
            dwYCountChars: u32 = 0,
            dwFillAttribute: u32 = 0,
            dwFlags: u32 = 0,
            wShowWindow: u16 = 0,
            cbReserved2: u16 = 0,
            lpReserved2: ?*anyopaque = null,
            hStdInput: ?*anyopaque = null,
            hStdOutput: ?*anyopaque = null,
            hStdError: ?*anyopaque = null,
        };
        const PROCESS_INFORMATION = extern struct {
            hProcess: ?*anyopaque = null,
            hThread: ?*anyopaque = null,
            dwProcessId: u32 = 0,
            dwThreadId: u32 = 0,
        };
        const CreateFileW = @extern(*const fn (
            [*:0]const u16,
            u32,
            u32,
            ?*anyopaque,
            u32,
            u32,
            ?*anyopaque,
        ) callconv(.winapi) ?*anyopaque, .{ .name = "CreateFileW", .library_name = "kernel32" });
        const CreateProcessW = @extern(*const fn (
            ?[*:0]const u16,
            [*:0]u16,
            ?*anyopaque,
            ?*anyopaque,
            c_int,
            u32,
            ?*anyopaque,
            ?[*:0]const u16,
            *STARTUPINFOW,
            *PROCESS_INFORMATION,
        ) callconv(.winapi) c_int, .{ .name = "CreateProcessW", .library_name = "kernel32" });
        const CloseHandle = @extern(*const fn (?*anyopaque) callconv(.winapi) c_int, .{
            .name = "CloseHandle",
            .library_name = "kernel32",
        });
    };

    const SECURITY_ATTRIBUTES = extern struct {
        nLength: u32 = 0,
        lpSecurityDescriptor: ?*anyopaque = null,
        bInheritHandle: c_int = 0,
    };
    const GENERIC_WRITE: u32 = 0x4000_0000;
    const FILE_SHARE_RW: u32 = 0x0000_0003;
    const CREATE_ALWAYS: u32 = 2;
    const FILE_ATTRIBUTE_NORMAL: u32 = 0x80;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    const STARTF_USESTDHANDLES: u32 = 0x0000_0100;

    // 引擎自己的输出写到日志：页面可以「查看日志」，用户报错时也有东西可发
    var sa = SECURITY_ATTRIBUTES{ .nLength = @sizeOf(SECURITY_ATTRIBUTES), .bInheritHandle = 1 };
    const hlog = kernel32.CreateFileW(log_w.ptr, GENERIC_WRITE, FILE_SHARE_RW, &sa, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, null);

    var si = std.mem.zeroes(kernel32.STARTUPINFOW);
    si.cb = @sizeOf(kernel32.STARTUPINFOW);
    if (hlog) |h| {
        si.dwFlags = STARTF_USESTDHANDLES;
        si.hStdOutput = h;
        si.hStdError = h;
    }
    var pi = std.mem.zeroes(kernel32.PROCESS_INFORMATION);

    const inherit: c_int = if (hlog != null) 1 else 0;
    const spawned = kernel32.CreateProcessW(
        null,
        cmd.ptr,
        null,
        null,
        inherit,
        CREATE_NO_WINDOW,
        null,
        cwd.ptr,
        &si,
        &pi,
    );
    if (hlog) |h| _ = kernel32.CloseHandle(h);
    if (pi.hThread) |h| _ = kernel32.CloseHandle(h);
    if (pi.hProcess) |h| _ = kernel32.CloseHandle(h);
    if (spawned == 0) return error.SpawnFailed;

    var w2 = std.Io.Writer.fixed(output);
    try w2.writeAll("{\"ok\":true,\"pid\":");
    try w2.print("{}", .{pi.dwProcessId});
    try w2.writeAll(",\"status\":");
    try writeJsonString(&w2, status);
    try w2.writeAll(",\"log\":");
    try writeJsonString(&w2, log);
    try w2.writeByte('}');
    return w2.buffered();
}

// ===== 项目创建 =====

/// 「帮助 → 报告问题」→ 交给系统默认程序打开。
/// 只认两类地址：固定收件人的 mailto:、反馈仓库下的 https。长度设上限，
/// 免得页面被注入后借这个通道拉起任意程序或塞进超长命令行。
/// 只有这两类地址能出门：固定收件人的 mailto、反馈仓库下的 https。
/// 抽成纯函数，自检钩子能直接验「放行」与「拒绝」两侧。
fn feedbackUrlAllowed(url: []const u8) bool {
    if (url.len == 0 or url.len > 12000) return false;
    return std.mem.startsWith(u8, url, feedback_mail_to) or
        std.mem.startsWith(u8, url, feedback_issue_prefix) or
        std.mem.eql(u8, url, release_root) or
        std.mem.startsWith(u8, url, release_prefix) or
        std.mem.eql(u8, url, site_root) or
        std.mem.startsWith(u8, url, site_prefix) or
        std.mem.startsWith(u8, url, material_fs_prefix) or
        std.mem.startsWith(u8, url, material_aigei_prefix) or
        std.mem.startsWith(u8, url, key_deepseek_prefix) or
        std.mem.startsWith(u8, url, key_qwen_prefix) or
        std.mem.startsWith(u8, url, key_glm_prefix) or
        std.mem.startsWith(u8, url, key_kimi_prefix) or
        std.mem.startsWith(u8, url, key_openai_prefix);
}

fn feedbackOpen(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    const self: *App = @ptrCast(@alignCast(context));
    const url = try strField(self, invocation.request.payload, "url");
    defer self.gpa.free(url);
    if (!feedbackUrlAllowed(url)) return error.InvalidUrl;
    try shellOpen(self, url);
    return okTrue(output);
}

/// 交给系统默认程序打开（Windows 走 ShellExecuteW）。抽出来是为了能脱离 WebView 自检。
fn shellOpen(self: *App, url: []const u8) anyerror!void {
    const builtin = @import("builtin");
    if (builtin.os.tag != .windows) return error.Unsupported;

    const wide = try std.unicode.utf8ToUtf16LeAllocZ(self.gpa, url);
    defer self.gpa.free(wide);

    // shell32 已在 build.zig 的 Windows 分支里链接，这里只声明入口。
    const ShellExecuteW = @extern(*const fn (
        ?*anyopaque,
        ?[*:0]const u16,
        [*:0]const u16,
        ?[*:0]const u16,
        ?[*:0]const u16,
        c_int,
    ) callconv(.winapi) isize, .{ .name = "ShellExecuteW", .library_name = "shell32" });

    // 返回值 > 32 表示成功；<= 32 是错误码（没有默认程序时系统会弹选择框）。
    if (ShellExecuteW(null, null, wide.ptr, null, null, 1) <= 32) return error.OpenFailed;
}

fn safeName(buf: []u8, name: []const u8) []const u8 {
    var n: usize = 0;
    for (name) |c| {
        if (n >= buf.len) break;
        const bad = switch (c) {
            '<', '>', ':', '"', '/', '\\', '|', '?', '*' => true,
            else => false,
        };
        buf[n] = if (bad or c < 0x20) '_' else c;
        n += 1;
    }
    var s: usize = 0;
    while (s < n and (buf[s] == ' ' or buf[s] == '.')) s += 1;
    while (n > s and (buf[n - 1] == ' ' or buf[n - 1] == '.')) n -= 1;
    if (n - s == 0) {
        const fallback = "未命名文稿";
        @memcpy(buf[0..fallback.len], fallback);
        return buf[0..fallback.len];
    }
    return buf[s..n];
}

fn sha256Hex(data: []const u8, out: *[64]u8) []const u8 {
    var digest: [32]u8 = undefined;
    std.crypto.hash.sha2.Sha256.hash(data, &digest, .{});
    _ = std.fmt.bufPrint(out, "{x}", .{digest}) catch unreachable;
    return out;
}

fn lineCountOf(raw: []const u8) usize {
    if (raw.len == 0) return 0;
    var n: usize = std.mem.count(u8, raw, "\n");
    // Python str.splitlines()：末尾没有换行时最后一行仍要计入
    if (raw[raw.len - 1] != '\n') n += 1;
    return n;
}

/// 写出一个原稿条目的 JSON（多文稿模型中的一员）。不写外层逗号，调用方负责包进数组/对象。
fn writeSourceObject(
    w: *std.Io.Writer,
    source: []const u8,
    base: []const u8,
    stem: []const u8,
    ext: []const u8,
    raw: []const u8,
    digest: []const u8,
    now: i64,
    is_plain: bool,
    part_label: []const u8,
    status: []const u8,
) !void {
    try w.writeAll("{\n");
    try writeStrField(w, "path", source, true);
    try writeStrField(w, "basename", base, true);
    try writeStrField(w, "stem", stem, true);
    try writeStrField(w, "ext", ext, true);
    try writeNumField(w, "size", @intCast(raw.len), true);
    try writeStrField(w, "sha256", digest, true);
    try writeNumField(w, "mtime", now, true);
    try writeStrField(w, "encoding", "utf-8", true);
    try w.writeAll("\"line_base\":{\n");
    try writeStrField(w, "source_sha256", digest, true);
    try writeNumField(w, "count", @intCast(if (is_plain) lineCountOf(raw) else 0), true);
    try writeNumField(w, "origin", 1, true);
    try writeStrField(w, "status", if (is_plain) "text-ready" else "needs-parse", true);
    try writeStrField(w, "note", "行号从 1 起算，保留空行；与 sfx_tool.py 的全局行号一致", false);
    try w.writeAll("},\n");
    try writeStrField(w, "part_label", part_label, true);
    try writeStrField(w, "status", status, false);
    try w.writeAll("}\n");
}

/// 试着真建目录 + 写探针，失败就回落 AppData（只读盘 / 权限 / 网络盘）。
fn canWriteDir(self: *App, path: []const u8) bool {
    std.Io.Dir.createDirPath(std.Io.Dir.cwd(), self.io, path) catch return false;
    var pb: [2048]u8 = undefined;
    const probe = std.fmt.bufPrint(&pb, "{s}\\.写入探针", .{path}) catch return false;
    std.Io.Dir.cwd().writeFile(self.io, .{ .sub_path = probe, .data = "ok" }) catch return false;
    std.Io.Dir.cwd().deleteFile(self.io, probe) catch {};
    return true;
}

fn projectCreate(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    const self: *App = @ptrCast(@alignCast(context));
    const source = try strField(self, invocation.request.payload, "source");
    defer self.gpa.free(source);
    if (source.len == 0) return error.MissingSource;

    const raw = try std.Io.Dir.cwd().readFileAlloc(self.io, source, self.gpa, std.Io.Limit.limited(source_max));
    defer self.gpa.free(raw);

    var digest_hex: [64]u8 = undefined;
    const digest = sha256Hex(raw, &digest_hex);

    // id = sha256(lowercase(path) + "|" + sha256(原稿))[:16]
    var lower_buf: [4096]u8 = undefined;
    if (source.len > lower_buf.len) return error.PathTooLong;
    for (source, 0..) |c, i| lower_buf[i] = std.ascii.toLower(c);
    var key_buf: [4200]u8 = undefined;
    var kw = std.Io.Writer.fixed(&key_buf);
    try kw.writeAll(lower_buf[0..source.len]);
    try kw.writeByte('|');
    try kw.writeAll(digest);
    var id_hex: [64]u8 = undefined;
    const id_full = sha256Hex(kw.buffered(), &id_hex);
    const pid = id_full[0..16];

    const base = std.Io.Dir.path.basename(source);
    const stem = std.Io.Dir.path.stem(base);
    var name_buf: [512]u8 = undefined;
    const name = safeName(&name_buf, stem);
    // 项目名可编辑、独立于原稿文件名：payload 带了 name 就用它，否则取文档名作默认建议值。
    const req_name = try strField(self, invocation.request.payload, "name");
    defer self.gpa.free(req_name);
    const proj_name = if (req_name.len > 0) blk: {
        var nb: [512]u8 = undefined;
        break :blk safeName(&nb, req_name);
    } else name;
    const parent = std.Io.Dir.path.dirname(source) orelse "";
    const ext = std.Io.Dir.path.extension(base);
    const is_plain = std.ascii.eqlIgnoreCase(ext, ".txt") or
        std.ascii.eqlIgnoreCase(ext, ".md") or std.ascii.eqlIgnoreCase(ext, ".markdown");

    var sib_buf: [4096]u8 = undefined;
    const sibling = try std.fmt.bufPrint(&sib_buf, "{s}\\{s}{s}", .{ parent, name, project_dir_suffix });

    const appdata_base = self.env_map.get("APPDATA") orelse "";
    var fb_buf: [4096]u8 = undefined;
    const fallback = try std.fmt.bufPrint(&fb_buf, "{s}{s}\\项目\\{s}_{s}", .{ appdata_base, appdata_rel, name, pid[0..8] });

    // 优先原稿子目录，放不下才回落 Windows 规范位置
    const use_sibling = canWriteDir(self, sibling);
    const proj_dir = if (use_sibling) sibling else fallback;
    const mode = if (use_sibling) "sibling" else "appdata";
    if (!use_sibling) try std.Io.Dir.createDirPath(std.Io.Dir.cwd(), self.io, fallback);

    var sub_buf: [4096]u8 = undefined;
    for ([_][]const u8{ "样章", "评审" }) |sub| {
        const d = try std.fmt.bufPrint(&sub_buf, "{s}\\{s}", .{ proj_dir, sub });
        std.Io.Dir.createDirPath(std.Io.Dir.cwd(), self.io, d) catch {};
    }

    const now = std.Io.Clock.now(.real, self.io).toSeconds();
    var stat_buf: [4096]u8 = undefined;
    const project_json_path = try std.fmt.bufPrint(&stat_buf, "{s}\\{s}", .{ proj_dir, project_file });
    var output_name_buf: [1024]u8 = undefined;
    const output_name = try std.fmt.bufPrint(&output_name_buf, "{s}_音效音乐建议.docx", .{name});

    // 与 migao_project.py 的 new_project() 同 schema（多文稿：sources[] + primary）；
    // Zig 是桌面侧唯一创建者。
    var jb: [64 * 1024]u8 = undefined;
    var w = std.Io.Writer.fixed(&jb);
    try w.writeAll("{\n");
    try writeStrField(&w, "schema", "migao.project/1", true);
    try writeStrField(&w, "id", pid, true);
    try writeStrField(&w, "name", proj_name, true);
    try w.writeAll("\"sources\":[\n");
    try writeSourceObject(&w, source, base, stem, ext, raw, digest, now, is_plain, "", "opened");
    try w.writeAll("],\n");
    try writeNumField(&w, "primary", 0, true);
    try writeStrField(&w, "project_dir", proj_dir, true);
    try writeStrField(&w, "project_dir_mode", mode, true);
    try writeStrField(&w, "output_dir", parent, true);
    try writeNumField(&w, "created_at", now, true);
    try writeNumField(&w, "updated_at", now, true);
    try writeStrField(&w, "stage", "opened", true);
    try w.writeAll("\"tone\":{},\n");
    try w.writeAll("\"settings\":{\n");
    try writeNumField(&w, "sample_chapters", 1, true);
    try writeStrField(&w, "output_name", output_name, true);
    try writeBoolField(&w, "help_tips", true, false);
    try w.writeAll("},\n\"files\":{},\n\"history\":[]\n}\n");
    try std.Io.Dir.cwd().writeFile(self.io, .{ .sub_path = project_json_path, .data = w.buffered() });

    // 回执只带定位信息；页面随后用 migao.fs.readText 读完整 项目.json。
    var rb: [8192]u8 = undefined;
    var rw = std.Io.Writer.fixed(&rb);
    try rw.writeAll("{\"ok\":true,\"path\":");
    try writeJsonString(&rw, project_json_path);
    try rw.writeAll(",\"id\":");
    try writeJsonString(&rw, pid);
    try rw.writeAll(",\"project_dir\":");
    try writeJsonString(&rw, proj_dir);
    try rw.writeAll(",\"mode\":");
    try writeJsonString(&rw, mode);
    try rw.writeAll(",\"output_dir\":");
    try writeJsonString(&rw, parent);
    try rw.writeAll(",\"appdata\":");
    try writeJsonString(&rw, appdata_base);
    try rw.writeByte('}');
    return std.fmt.bufPrint(output, "{s}", .{rw.buffered()});
}

/// 只计算并返回一份原稿的条目对象（digest / 行号基准 / 文件名），不写盘。
/// 页面拿到后自行追加进当前项目的 sources[]，并更新 项目.json。
/// 这样「加入新文稿」无需再写一份 Zig 的项目合并逻辑。
fn projectDescribeSource(context: *anyopaque, invocation: native_sdk.bridge.Invocation, output: []u8) anyerror![]const u8 {
    const self: *App = @ptrCast(@alignCast(context));
    const source = try strField(self, invocation.request.payload, "source");
    defer self.gpa.free(source);
    if (source.len == 0) return error.MissingSource;

    const raw = try std.Io.Dir.cwd().readFileAlloc(self.io, source, self.gpa, std.Io.Limit.limited(source_max));
    defer self.gpa.free(raw);

    var digest_hex: [64]u8 = undefined;
    const digest = sha256Hex(raw, &digest_hex);

    const base = std.Io.Dir.path.basename(source);
    const stem = std.Io.Dir.path.stem(base);
    const ext = std.Io.Dir.path.extension(base);
    const is_plain = std.ascii.eqlIgnoreCase(ext, ".txt") or
        std.ascii.eqlIgnoreCase(ext, ".md") or std.ascii.eqlIgnoreCase(ext, ".markdown");
    const now = std.Io.Clock.now(.real, self.io).toSeconds();

    var jb: [32 * 1024]u8 = undefined;
    var w = std.Io.Writer.fixed(&jb);
    try writeSourceObject(&w, source, base, stem, ext, raw, digest, now, is_plain, "", "opened");

    var rb: [40 * 1024]u8 = undefined;
    var rw = std.Io.Writer.fixed(&rb);
    try rw.writeAll("{\"ok\":true,\"source\":");
    try rw.writeAll(w.buffered());
    try rw.writeByte('}');
    return std.fmt.bufPrint(output, "{s}", .{rw.buffered()});
}

/// 原生菜单栏（app.json 的 menus）点击后会以 .command 事件进到这里。
/// 转发成页面能监听的 migao.menu 事件，避免「菜单看得见、点了没反应」。
fn menuDetail(name: []const u8, buf: []u8) ![]const u8 {
    return std.fmt.bufPrint(buf, "{{\"command\":\"{s}\"}}", .{name});
}

fn onEvent(context: *anyopaque, rt: *native_sdk.Runtime, event: native_sdk.Event) anyerror!void {
    _ = context;
    switch (event) {
        .command => |cmd| {
            var buf: [256]u8 = undefined;
            const detail = try menuDetail(cmd.name, &buf);
            try rt.emitWindowEvent(cmd.window_id, "migao.menu", detail);
        },
        else => {},
    }
}

const App = struct {
    env_map: *std.process.Environ.Map,
    io: std.Io,
    gpa: std.mem.Allocator,

    fn app(self: *@This()) native_sdk.App {
        return .{
            .context = self,
            .name = "migao-sfx",
            .source = native_sdk.frontend.productionSource(.{ .dist = "frontend/dist" }),
            .source_fn = source,
            .event_fn = onEvent,
        };
    }

    fn source(context: *anyopaque) anyerror!native_sdk.WebViewSource {
        const self: *@This() = @ptrCast(@alignCast(context));
        return native_sdk.frontend.sourceFromEnv(self.env_map, .{
            .dist = "frontend/dist",
            .entry = "index.html",
        });
    }
};

const dev_origins = [_][]const u8{ "zero://app", "zero://inline", "http://127.0.0.1:5173", "http://127.0.0.1:8799" };

/// 内置 dialog / revealPath：页面用它选原稿、另存为、打开项目目录。
/// 官方文档：Dialogs require explicit `builtin_bridge` policy（bridge-security-native-capabilities.md:183）。
const builtin_commands = [_]native_sdk.bridge.CommandPolicy{
    .{ .name = "native-sdk.dialog.openFile", .origins = &save_origins },
    .{ .name = "native-sdk.dialog.saveFile", .origins = &save_origins },
    .{ .name = "native-sdk.os.revealPath", .origins = &save_origins },
    // 「报告问题」提交到 GitHub Issue：目标域名由 app.json 的
    // security.navigation.external_links.allowed_urls 收窄到反馈仓库。
    .{ .name = "native-sdk.os.openUrl", .origins = &save_origins },
};

fn makeHandlers(app: *App) [14]native_sdk.bridge.Handler {
    return .{
        .{ .name = save_command, .context = app, .invoke_fn = saveFeedback },
        .{ .name = tone_command, .context = app, .invoke_fn = saveTone },
        .{ .name = create_command, .context = app, .invoke_fn = projectCreate },
        .{ .name = describe_command, .context = app, .invoke_fn = projectDescribeSource },
        .{ .name = read_command, .context = app, .invoke_fn = fsReadText },
        .{ .name = chunk_command, .context = app, .invoke_fn = fsReadTextChunk },
        .{ .name = write_command, .context = app, .invoke_fn = fsWriteText },
        .{ .name = mkdir_command, .context = app, .invoke_fn = fsEnsureDir },
        .{ .name = appdata_command, .context = app, .invoke_fn = fsAppData },
        .{ .name = exists_command, .context = app, .invoke_fn = fsExists },
        .{ .name = quit_command, .context = app, .invoke_fn = appQuit },
        .{ .name = feedback_mail_command, .context = app, .invoke_fn = feedbackOpen },
        .{ .name = feedback_open_command, .context = app, .invoke_fn = feedbackOpen },
        .{ .name = engine_command, .context = app, .invoke_fn = engineRun },
    };
}

const empty_handlers = [_]native_sdk.bridge.Handler{};

const custom_policies = [_]native_sdk.bridge.CommandPolicy{
    .{ .name = save_command, .origins = &save_origins },
    .{ .name = tone_command, .origins = &save_origins },
    .{ .name = create_command, .origins = &save_origins },
    .{ .name = describe_command, .origins = &save_origins },
    .{ .name = read_command, .origins = &save_origins },
    .{ .name = chunk_command, .origins = &save_origins },
    .{ .name = write_command, .origins = &save_origins },
    .{ .name = mkdir_command, .origins = &save_origins },
    .{ .name = appdata_command, .origins = &save_origins },
    .{ .name = exists_command, .origins = &save_origins },
    .{ .name = quit_command, .origins = &save_origins },
    .{ .name = feedback_mail_command, .origins = &save_origins },
    .{ .name = feedback_open_command, .origins = &save_origins },
    .{ .name = engine_command, .origins = &save_origins },
};

pub fn main(init: std.process.Init) !void {
    var app = App{ .env_map = init.environ_map, .io = init.io, .gpa = init.gpa };

    // 自检钩子（不弹窗）：MIGAO_ENGINE_SELFTEST="review|D://某项目目录"
    // 走与页面按钮完全相同的 spawn 路径，用于发布前验证引擎能被壳拉起来。
    if (init.environ_map.get("MIGAO_ENGINE_SELFTEST")) |spec| {
        var it = std.mem.splitScalar(u8, spec, '|');
        const step = it.next() orelse "review";
        const project = it.next() orelse "";
        var buf: [4096]u8 = undefined;
        const r = spawnEngine(&app, step, project, "", &buf) catch |e| {
            std.debug.print("SELFTEST-FAIL {s}\n", .{@errorName(e)});
            std.process.exit(3);
        };
        std.debug.print("SELFTEST-OK {s}\n", .{r});
        std.process.exit(0);
    }

    // 自检钩子（不弹窗）：MIGAO_FEEDBACK_SELFTEST="https://github.com/michaeljeancn/migao-sfx-feedback/issues/new"
    // 验证「报告问题」这条出口：放行的地址能拉起系统浏览器，别的一律拒绝。
    // 它不许再走 native-sdk.os.openUrl —— 那条路会被编译期外链策略判 NavigationDenied。
    if (init.environ_map.get("MIGAO_FEEDBACK_SELFTEST")) |url| {
        if (!feedbackUrlAllowed(url)) {
            std.debug.print("FBSELFTEST-DENY {s}\n", .{url});
            std.process.exit(4);
        }
        shellOpen(&app, url) catch |e| {
            std.debug.print("FBSELFTEST-FAIL {s}\n", .{@errorName(e)});
            std.process.exit(3);
        };
        std.debug.print("FBSELFTEST-OK {s}\n", .{url});
        std.process.exit(0);
    }

    // handler/policy 必须留在 main 的栈帧里：runWithOptions 全程持有它们。
    var handlers = makeHandlers(&app);
    const dispatcher = native_sdk.BridgeDispatcher{
        .policy = .{ .enabled = true, .commands = &custom_policies },
        .registry = .{ .handlers = &handlers },
    };

    // Windows：native-sdk 窗口类没设 hIcon，任务栏/标题栏会显示系统默认图标。
    // 等窗口出现后主动 WM_SETICON（线程内做，不阻塞启动）。
    win_icon.install();
    try runner.runWithOptions(app.app(), .{
        .app_name = "米稿",
        .window_title = "米稿",
        .bundle_id = "dev.migao.sfx",
        .icon_path = "assets/icon.png",
        .bridge = dispatcher,
        .builtin_bridge = .{ .enabled = true, .commands = &builtin_commands },
        .security = .{
            .navigation = .{ .allowed_origins = &dev_origins },
        },
    }, init);
}

fn testApp() App {
    return App{ .env_map = undefined, .io = std.testing.io, .gpa = std.testing.allocator };
}

fn testDispatcher() native_sdk.BridgeDispatcher {
    return .{
        .policy = .{ .enabled = true, .commands = &custom_policies },
        .registry = .{ .handlers = &empty_handlers },
    };
}

test "app identity and native menu wiring are configured" {
    var app = testApp();
    const a = app.app();
    try std.testing.expectEqualStrings("migao-sfx", a.name);
    try std.testing.expect(a.event_fn != null);
    try std.testing.expect(a.source_fn != null);
}

test "material search urls are allowed while arbitrary urls are rejected" {
    try std.testing.expect(feedbackUrlAllowed(
        "https://freesound.org/search/?q=classical%20tension&f=license:%22Creative+Commons+0%22"));
    try std.testing.expect(feedbackUrlAllowed(
        "https://www.aigei.com/s?type=cc_music&q=classical+tension&dim=commercial_2-commercial_cc0_47_un"));
    try std.testing.expect(feedbackUrlAllowed(feedback_issue_prefix));
    try std.testing.expect(feedbackUrlAllowed(release_root));
    try std.testing.expect(feedbackUrlAllowed(
        "https://github.com/michaeljeancn/migao-sfx-workbench/releases/"));
    try std.testing.expect(feedbackUrlAllowed(
        "https://github.com/michaeljeancn/migao-sfx-workbench/releases/tag/v0.8.0"));
    try std.testing.expect(feedbackUrlAllowed(site_root));
    try std.testing.expect(feedbackUrlAllowed("https://michaeljeancn.github.io/index.html"));
    try std.testing.expect(!feedbackUrlAllowed("https://freesound.org.evil.example/search/?q=x"));
    try std.testing.expect(feedbackUrlAllowed(key_deepseek_prefix));
    try std.testing.expect(feedbackUrlAllowed(key_openai_prefix));
    try std.testing.expect(!feedbackUrlAllowed("https://platform.deepseek.com.evil.example/api_keys"));
    try std.testing.expect(!feedbackUrlAllowed("https://example.com/search?q=x"));
    try std.testing.expect(!feedbackUrlAllowed(""));
}

test "native menu command is forwarded as a page event" {
    var buf: [256]u8 = undefined;
    const detail = try menuDetail("migao.project.new", &buf);
    try std.testing.expectEqualStrings("{\"command\":\"migao.project.new\"}", detail);
}

test "save feedback bridge command writes readable JSON" {
    var app = testApp();
    var handlers = makeHandlers(&app);
    const dispatcher = native_sdk.BridgeDispatcher{
        .policy = .{ .enabled = true, .commands = &custom_policies },
        .registry = .{ .handlers = &handlers },
    };
    var out: [4096]u8 = undefined;
    const raw = "{\"id\":\"t1\",\"command\":\"migao.saveFeedback\",\"payload\":{\"entries\":[{\"line\":1}]}}";
    const resp = dispatcher.dispatch(raw, .{ .origin = "zero://app" }, &out);
    try std.testing.expect(std.mem.indexOf(u8, resp, "\"ok\":true") != null);

    const data = try std.Io.Dir.cwd().readFileAlloc(std.testing.io, feedback_path, std.testing.allocator, std.Io.Limit.limited(1 << 20));
    defer std.testing.allocator.free(data);
    try std.testing.expect(std.mem.indexOf(u8, data, "\"entries\"") != null);
    std.Io.Dir.cwd().deleteFile(std.testing.io, feedback_path) catch {};
}

test "save tone choice writes readable JSON (including skip=auto)" {
    var app = testApp();
    var handlers = makeHandlers(&app);
    const dispatcher = native_sdk.BridgeDispatcher{
        .policy = .{ .enabled = true, .commands = &custom_policies },
        .registry = .{ .handlers = &handlers },
    };
    var out: [4096]u8 = undefined;
    const raw = "{\"id\":\"t2\",\"command\":\"migao.saveTone\",\"payload\":{\"book\":\"测试书\",\"skip\":true,\"tone_mode\":\"auto\"}}";
    const resp = dispatcher.dispatch(raw, .{ .origin = "zero://app" }, &out);
    try std.testing.expect(std.mem.indexOf(u8, resp, "\"ok\":true") != null);

    const data = try std.Io.Dir.cwd().readFileAlloc(std.testing.io, tone_path, std.testing.allocator, std.Io.Limit.limited(1 << 20));
    defer std.testing.allocator.free(data);
    try std.testing.expect(std.mem.indexOf(u8, data, "\"tone_mode\":\"auto\"") != null);
    std.Io.Dir.cwd().deleteFile(std.testing.io, tone_path) catch {};
}

test "save commands are allowed for the packaged asset origin" {
    const dispatcher = testDispatcher();
    try std.testing.expect(dispatcher.policy.allows(save_command, "zero://app"));
    try std.testing.expect(dispatcher.policy.allows(tone_command, "zero://app"));
    try std.testing.expect(dispatcher.policy.allows(create_command, "https://native-sdk-app.localhost"));
    try std.testing.expect(!dispatcher.policy.allows(save_command, "https://evil.example"));
    try std.testing.expect(!dispatcher.policy.allows("migao.other", "zero://app"));
}

test "builtin dialog policy only allows local origins" {
    const policy = native_sdk.BridgePolicy{ .enabled = true, .commands = &builtin_commands };
    try std.testing.expect(policy.allows("native-sdk.dialog.openFile", "zero://app"));
    try std.testing.expect(policy.allows("native-sdk.os.revealPath", "https://native-sdk-app.localhost"));
    try std.testing.expect(!policy.allows("native-sdk.dialog.openFile", "https://evil.example"));
}

test "project.create writes a schema-correct 项目.json with source digest" {
    var map = std.process.Environ.Map.init(std.testing.allocator);
    defer map.deinit();
    try map.put("APPDATA", "C:\\Users\\tester\\AppData\\Roaming");
    var app = App{ .env_map = &map, .io = std.testing.io, .gpa = std.testing.allocator };
    var handlers = makeHandlers(&app);
    const dispatcher = native_sdk.BridgeDispatcher{
        .policy = .{ .enabled = true, .commands = &custom_policies },
        .registry = .{ .handlers = &handlers },
    };

    const dir = "_trash\\proj_test_中文";
    std.Io.Dir.createDirPath(std.Io.Dir.cwd(), std.testing.io, dir) catch {};
    const src = dir ++ "\\测试书.txt";
    try std.Io.Dir.cwd().writeFile(std.testing.io, .{ .sub_path = src, .data = "第一章 起风了\n\n旁白：他抬起头。\n" });

    var req: [2048]u8 = undefined;
    var rw = std.Io.Writer.fixed(&req);
    try rw.writeAll("{\"id\":\"p1\",\"command\":\"migao.project.create\",\"payload\":{\"source\":");
    try writeJsonString(&rw, src);
    try rw.writeAll("}}");
    var out: [8192]u8 = undefined;
    const resp = dispatcher.dispatch(rw.buffered(), .{ .origin = "zero://app" }, &out);
    try std.testing.expect(std.mem.indexOf(u8, resp, "\"ok\":true") != null);
    try std.testing.expect(std.mem.indexOf(u8, resp, "migao.project/1") != null or
        std.mem.indexOf(u8, resp, "\"id\"") != null);

    const parsed = try std.json.parseFromSlice(std.json.Value, std.testing.allocator, resp, .{});
    defer parsed.deinit();
    const obj = parsed.value.object;
    // dispatch 把 handler 结果包在 result 里，取得到 path 就说明项目.json 已落盘
    const result = obj.get("result").?.object;
    const pj_path = result.get("path").?.string;
    const data = try std.Io.Dir.cwd().readFileAlloc(std.testing.io, pj_path, std.testing.allocator, std.Io.Limit.limited(1 << 20));
    defer std.testing.allocator.free(data);
    try std.testing.expect(std.mem.indexOf(u8, data, "\"schema\":\"migao.project/1\"") != null);
    try std.testing.expect(std.mem.indexOf(u8, data, "\"sources\":[") != null);
    try std.testing.expect(std.mem.indexOf(u8, data, "\"primary\":0") != null);
    try std.testing.expect(std.mem.indexOf(u8, data, "\"origin\":1") != null);
    try std.testing.expect(std.mem.indexOf(u8, data, "\"status\":\"text-ready\"") != null);
    try std.testing.expect(std.mem.indexOf(u8, data, "\"count\":3") != null);
    try std.testing.expect(std.mem.indexOf(u8, data, "\"stage\":\"opened\"") != null);

    std.Io.Dir.cwd().deleteTree(std.testing.io, dir) catch {};
}

test "project.describeSource returns a schema-correct source object without writing" {
    var app = testApp();
    var handlers = makeHandlers(&app);
    const dispatcher = native_sdk.BridgeDispatcher{
        .policy = .{ .enabled = true, .commands = &custom_policies },
        .registry = .{ .handlers = &handlers },
    };

    const dir = "_trash\\desc_test_中文";
    std.Io.Dir.createDirPath(std.Io.Dir.cwd(), std.testing.io, dir) catch {};
    const src = dir ++ "\\样章源.txt";
    try std.Io.Dir.cwd().writeFile(std.testing.io, .{ .sub_path = src, .data = "甲\n乙\n丙\n" });

    var req: [2048]u8 = undefined;
    var rw = std.Io.Writer.fixed(&req);
    try rw.writeAll("{\"id\":\"d1\",\"command\":\"migao.project.describeSource\",\"payload\":{\"source\":");
    try writeJsonString(&rw, src);
    try rw.writeAll("}}");
    var out: [8192]u8 = undefined;
    const resp = dispatcher.dispatch(rw.buffered(), .{ .origin = "zero://app" }, &out);
    try std.testing.expect(std.mem.indexOf(u8, resp, "\"ok\":true") != null);
    try std.testing.expect(std.mem.indexOf(u8, resp, "\"sources\"") == null); // 不带外层数组
    try std.testing.expect(std.mem.indexOf(u8, resp, "\"sha256\"") != null);
    try std.testing.expect(std.mem.indexOf(u8, resp, "\"count\":3") != null);
    try std.testing.expect(std.mem.indexOf(u8, resp, "\"part_label\"") != null);

    // 不应落盘任何 项目.json
    try std.testing.expect(std.mem.indexOf(u8, resp, "项目.json") == null);

    std.Io.Dir.cwd().deleteTree(std.testing.io, dir) catch {};
}

test "fs.writeText / fs.readText round-trip on a Chinese absolute path" {
    var app = testApp();
    var handlers = makeHandlers(&app);
    const dispatcher = native_sdk.BridgeDispatcher{
        .policy = .{ .enabled = true, .commands = &custom_policies },
        .registry = .{ .handlers = &handlers },
    };
    const dir = "_trash\\fs_test_中文";
    std.Io.Dir.createDirPath(std.Io.Dir.cwd(), std.testing.io, dir) catch {};
    const path = dir ++ "\\评审\\我的处置.json";
    std.Io.Dir.createDirPath(std.Io.Dir.cwd(), std.testing.io, dir ++ "\\评审") catch {};

    var req: [2048]u8 = undefined;
    var rw = std.Io.Writer.fixed(&req);
    try rw.writeAll("{\"id\":\"w1\",\"command\":\"migao.fs.writeText\",\"payload\":{\"path\":");
    try writeJsonString(&rw, path);
    try rw.writeAll(",\"text\":\"{\\\"书\\\":\\\"中文\\\",\\\"line\\\":7}\"}}");
    var out: [4096]u8 = undefined;
    const wresp = dispatcher.dispatch(rw.buffered(), .{ .origin = "zero://app" }, &out);
    try std.testing.expect(std.mem.indexOf(u8, wresp, "\"ok\":true") != null);

    var req2: [2048]u8 = undefined;
    var rw2 = std.Io.Writer.fixed(&req2);
    try rw2.writeAll("{\"id\":\"r1\",\"command\":\"migao.fs.readText\",\"payload\":{\"path\":");
    try writeJsonString(&rw2, path);
    try rw2.writeAll("}}");
    var out2: [4096]u8 = undefined;
    const rresp = dispatcher.dispatch(rw2.buffered(), .{ .origin = "zero://app" }, &out2);
    try std.testing.expect(std.mem.indexOf(u8, rresp, "中文") != null);

    std.Io.Dir.cwd().deleteTree(std.testing.io, dir) catch {};
}

test "appData command reports the Windows roaming project root" {
    var out: [4096]u8 = undefined;
    var map = std.process.Environ.Map.init(std.testing.allocator);
    defer map.deinit();
    try map.put("APPDATA", "C:\\Users\\tester\\AppData\\Roaming");
    var app = App{ .env_map = &map, .io = std.testing.io, .gpa = std.testing.allocator };
    const resp = try appDataPath(&app, &out);
    try std.testing.expect(std.mem.indexOf(u8, resp, "米糕声音坊") != null);
    try std.testing.expect(std.mem.indexOf(u8, resp, "项目索引.json") != null);
}

test "line base matches Python str.splitlines" {
    try std.testing.expectEqual(@as(usize, 2), lineCountOf("a\nb\n"));
    try std.testing.expectEqual(@as(usize, 2), lineCountOf("a\nb"));
    try std.testing.expectEqual(@as(usize, 0), lineCountOf(""));
    try std.testing.expectEqual(@as(usize, 3), lineCountOf("a\n\nb\n"));
}
