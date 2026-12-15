# 米糕声音坊 · 项目约定

## 记忆位置（2026-12-15 用户指定）

**本项目的记忆只放这里，不要再去 C 盘找：**

- 结构化记忆条目：`memory/claude-memory/`，索引是 `memory/claude-memory/MEMORY.md`
- 项目日志/决策正本：`memory/`（按日期命名的 `.md`、`MEMORY.md`、`技术细节.md`）

`memory/` 与 `.workbuddy/` 都被 `.gitignore` 忽略：日志含书名、角色名、绝对路径，不入库。
C 盘 `~/.claude/projects/d--Dev/memory/` 只是历史副本，**不再写入**，以本项目 `memory/` 为准。

## 编码约定（摘要，完整版见全局 CLAUDE.md）

- 纯标准库 Python，解释器 `H:/python/python.exe`。
- 所有文件 UTF-8 无 BOM，保持原有换行符。
- 单次写入 80–100 行以内，大文件分次增量追加。
- 原文书稿目录 `D:/喜马拉雅/...` **绝对只读**；实验产物落 `QA/`（已被 gitignore）。
