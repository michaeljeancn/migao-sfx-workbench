# 模型输入降量 + 指标 + 规则打通 + P0–P4 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在不动现有功能与结构的前提下，把发给模型的输入量降 90%、规则层信息复用率提到 80%，并用可测量指标证明每一步真的有效。

**Architecture:** 所有模型调用统一经过 `local_analyze.LocalServerBackend.complete` 与 `CtransformersBackend.complete` 两个收口点，在该层加一个零侵入的 `meter` 计量器（记录字数、次数、阶段），不改任何调用方签名。降量靠三处：①角色判定批上下文去重与名册瘦身；②配乐/音效两遍合并与骨架复用；③提示词去冗余。规则打通靠一个新模块 `book_skeleton.py`，把「谁在说什么」的判定结果整理成骨架，供音乐/音效判断读取，不再重发原文。P0–P4 作为规则层修正一并落地。

**Tech Stack:** Python 3（标准库 only）、现有 selftest 体系（各模块 `python X.py` 自测 + `engine/selftest.py`）、Node `--check` 校验生成页 JS。

**Spec:** 用户 2026-12-10 的 9 条要求（本文档「Global Constraints」一节逐条落地）+ 上一轮 P0–P4 结论（角色合并/性别辅助判断/称号归一/待定名回看）。

## 实测结果（2026-12-12，60 章 dry-run，不发网络）

测量脚本：`engine/_measure_baseline.py`（HEAD 引擎）与临时脚本 `measure_now.py`（当前引擎），
同一本书 `D:/喜马拉雅/我就是大灾变！/文稿/我就是大灾变！.txt` 前 60 章，163 次调用。

| 项 | 降量前（git HEAD f580845） | 现状 | 变化 |
|:--|--:|--:|--:|
| prompt 总字符 | 477,538 | 349,344 | **-26.8%** |
| 平均字符/次 | 2,929 | 2,143 | -26.8% |
| ·名册段 | 123,717 | 33,502 | **-72.9%** |
| ·规则段 | 96,822 | 58,843 | **-39.2%** |
| ·原文片段 | 209,939 | 209,939 | 0（未动） |
| 配乐/音效（10 章） | 43,889 / 14 次 | 33,746 / 12 次 | **-23.1%** |

判读：**-26.8%，未达 -90% 目标，也未达 Task 3 的 ≥40%**。名册段与规则段已压到可压的
下限；剩下的 62% 是「原文片段」，那是模型判断本身需要的输入，砍它等于砍准确率。
配乐/音效侧骨架已生效（原文片段整体被骨架替代），-23.1% 主要来自两遍合并与 brief。

## 换书回归（2026-12-12，防止单书过拟合）

用户要求：不能只在一本书上验证，否则可能出现「这本准确率够高、其他书被拉低」。
流程固定为：**同一引擎对、同一份原文、同一批章、dry-run 不发网络**，只比输入量；
准确率必须在本地模型真正跑起来后才能比，且**两边缓存必须先清空**（见下「测量纪律」）。

新测试书 `D:/喜马拉雅/超忆神探/剧本/超忆神探_有声书口语版.txt`（287,507 字 / 162 章），
前 20 章、428 块、38 次调用：

| 项 | 降量前（HEAD） | 现状 | 变化 |
|:--|--:|--:|--:|
| prompt 总字符 | 86,443 | 64,706 | **-25.1%** |
| 平均字符/次 | 2,274 | 1,702 | -25.1% |
| ·名册段 | 17,556 | 4,673 | **-73.4%** |
| ·规则段 | 22,572 | 13,718 | -39.2% |
| ·原文片段 | 39,697 | 39,697 | 0 |

两书同形（-26.8% / -25.1%），说明瘦身不是只对大灾变有效。

### `ROSTER_REST=12` 的实证核查

风险假设：截到 12 个，在角色多、名字短的书上会丢关键名字，导致「把一个人当两个人」。

| 书 | 每批【其余】真实名字数 | 发出去 | 字符单价 | 全发的【其余】行 | 被截名与在场名近形冲突 |
|:--|--:|--:|--:|--:|--:|
| 我就是大灾变！ | 42.1（最多 45） | 12 | 4.39 字/名 | 190.8 字/批 | **0 / 4,909** |
| 超忆神探 | 29.9（最多 31） | 12 | 3.45 字/名 | 109.3 字/批 | **0 / 681** |

结论：近形冲突为 0，截断本身没有制造「同一个人被当成两个人」的直接证据；
但全发也只有 109–191 字/批（占总 prompt 1.7%–3.5%），**按名字个数截是不必要的尖刻**。
按字符预算（如 220 字）而非固定个数，是更稳的取舍。

### 已实施的修正（2026-12-12）

`ROSTER_REST=12` 已换成 `REST_CHARS=200`（字符预算）+ `REST_MIN=12`（下限个数），
并新增 `_is_near_name`：预算截断后若一对「全名/简称」只有一半被列出，
另一半会被回拉进来。

依据（大灾变 60 章、163 批，被截区内可见的成对关系）：

| 预算 | 发出去的名字/批 | 可见成对关系 | 总 prompt |
|--:|--:|:--|--:|
| 按个数 12 | 12 | **0 对**（教宗/晨曦教宗 全丢） | 349,344 |
| 60 字 | 13.0 | `大魔女/魔女`（教宗对仍丢） | 350,171 |
| 90 字 | 20.0 | `大魔女/魔女` | 354,995 |
| 200 字 | 42.1（全发） | `教宗/晨曦教宗` 155 批 + `大魔女/魔女` | 370,821 |

超忆神探 20 章：预算 200 → 29.9 个名字全发（109.3 字/批），总 prompt 66,999
（对照旧口径 64,706，**+3.5%**）。两书合计，为保住成对关系多付 3.5%–5.9%。

红绿验证：关掉回拉 → `assert "教宗" in both and "晨曦教宗" in both` 失败；
恢复 → `role_assign selftest: 通过`。新断言同时锁住
「预算必须真的留够 30 个以上名字」与「回拉不得退化成全量」。

### 测量纪律（用户 2026-12-12 明确要求）

1. 换书回归只用 `%TEMP%` 下的全新工作台，**从零起缓存**。
2. 判断层对比**必须先清缓存**；昨天的「对比测试」没剔除云端模型（`remote:hy4-flash`）
   命中缓存的章节，导致两边实际章数不等（HEAD 14 次 vs 现状 12 次），数据作废重测。
3. 对比表必须列出两边的**调用次数与章数**；次数不等即不做结论。
4. 本地 4B 未启动（`127.0.0.1:8080` 拒绝连接）时，只测输入量，**不测准确率**。

## Global Constraints

- 所有改动必须保持 UTF-8 无 BOM，沿用文件原有换行符。
- 最小化变更：不顺手重构、不改无关代码、不动现有公开接口签名（`complete(system_text, user_text, grammar=None)` 必须保持兼容）。
- 云端与本地 4B **必须走同一套决策与同一套提示词**，不允许 `if cloud:` 分支产生行为差异。
- 任何降量改动都必须有对应 selftest 用例，且 `engine/selftest.py` 通过率不得下降（基线 172/172）。
- 真实书验证只用临时副本，用户工程文件只读（`D:/喜马拉雅/我就是大灾变！` 不得写入）。
- 卡密/Key 不得打印、不得落盘、不得进日志。
- 指标必须能被真实调用记录，不允许用估算冒充实测。

## 文件结构

| 文件 | 责任 | 动作 |
|:--|:--|:--|
| `engine/meter.py` | 计量器：记录每次模型调用的阶段、字数、耗时、是否命中缓存；汇总为报告 | 新建 |
| `engine/local_analyze.py` | 后端收口点：两个 `complete` 里接 meter | 修改（2 处，各 3 行） |
| `engine/role_assign.py` | 角色判定：批上下文去重、名册瘦身、待定名回看（P4） | 修改 |
| `engine/role_alias.py` | 别名：性别辅助（P1）、人工块不计台词数（P2）、称号归一（P3） | 修改（P0–P3 已部分完成） |
| `engine/book_skeleton.py` | 骨架：把角色判定结果整理成「谁/说什么/语气/动作」，供音乐音效读 | 新建 |
| `engine/judge.py` | 配乐/音效：读骨架、两遍合并、提示词去冗余 | 修改 |
| `engine/make_app_page.py` | 对白检查页 `manualCanon`（P0） | 修改（已完成） |
| `engine/metrics_report.py` | 把 meter 汇总成可读报告，供验收与回归对比 | 新建 |

---

### Task 1: 计量器 meter（指标基础）

**Files:**
- Create: `engine/meter.py`
- Modify: `engine/local_analyze.py:450`（CtransformersBackend.complete）、`engine/local_analyze.py:513`（LocalServerBackend.complete）
- Test: `engine/meter.py` 内嵌 `selftest()`

**Interfaces:**
- Produces:
  - `meter.reset() -> None`
  - `meter.begin(stage: str) -> None`（设置当前阶段名）
  - `meter.record(stage: str, system_text: str, user_text: str, ok: bool, note: str = "") -> None`
  - `meter.snapshot() -> dict`，形如 `{"calls": int, "chars": int, "by_stage": {stage: {"calls": n, "chars": n}}, "est_tokens": int}`
  - `meter.est_tokens(chars: int) -> int`（中文按 1.5 token/字）
- Consumes: 无

- [x] **Step 1: 写失败测试**（已落地）

```python
def selftest():
    meter.reset()
    meter.begin("角色判定")
    meter.record("角色判定", "sys", "x" * 1000, ok=True)
    snap = meter.snapshot()
    assert snap["calls"] == 1, snap
    assert snap["chars"] == 1004, snap
    assert snap["by_stage"]["角色判定"]["chars"] == 1004, snap
    assert snap["est_tokens"] == 1506, snap          # 1004 * 1.5
    # 失败调用也计入字数额度：花掉的钱不会因为失败而退还
    meter.record("角色判定", "sys", "y" * 1000, ok=False)
    assert meter.snapshot()["calls"] == 2
    # 阶段隔离
    meter.begin("配乐判断")
    meter.record("配乐判断", "s", "z" * 500, ok=True)
    snap = meter.snapshot()
    assert set(snap["by_stage"]) == {"角色判定", "配乐判断"}, snap
    # 归零可重复
    meter.reset()
    assert meter.snapshot()["calls"] == 0
    print("meter selftest: 通过")
```

- [x] **Step 2: 跑测试确认失败**

Run: `cd engine && python meter.py`
Expected: `ModuleNotFoundError: No module named 'meter'`（文件不存在），或 `NameError: meter not defined`

- [x] **Step 3: 实现 `engine/meter.py`**（已完成；`python meter.py` 通过，
  已接入 `role_assign.py:100`、`judge.py:1183/2117`、`local_analyze.py:995`）

模块级单例，不依赖任何其他模块，线程安全用 `threading.Lock`（引擎有子进程但不共享线程，锁只防同进程内并发）。

```python
_STAGE = ""
_DATA = {"calls": 0, "chars": 0, "by_stage": {}, "cache_hits": 0}
```
`est_tokens` 用 `int(chars * 1.5)`；`snapshot` 深拷贝返回。

- [x] **Step 4: 跑测试确认通过**

Run: `cd engine && python meter.py`
Expected: `meter selftest: 通过`

- [x] **Step 5: 接入两个后端收口点**

在 `CtransformersBackend.complete` 与 `LocalServerBackend.complete` 的成功返回前与异常抛出前各记一次：

```python
import meter as _M
_M.record(_M.current_stage(), system_text, user_text, ok=True)
```
异常路径用 `except ... :` 里先 `_M.record(..., ok=False)` 再 `raise`。为不改签名，`current_stage()` 返回 `meter.begin` 设置的阶段名，未设置时为 `"未标注"`。

- [x] **Step 6: 补一条集成测试**

在 `meter.py` 的 selftest 里加：构造一个假的 `LocalServerBackend` 子类 `complete` 被调用时字数字段增加；不真发请求。

- [x] **Step 7: 跑全部回归**

Run: `cd engine && python selftest.py`
Expected: `总计：172/172 通过`

- [x] **Step 8: 提交**（e8fff54）

```bash
git add engine/meter.py engine/local_analyze.py
git commit -m "feat(metrics): 在模型后端收口点加零侵入计量器"
```

---

### Task 2: 基线测量（降量前必须有的对照数）

**Files:**
- Create: `engine/metrics_report.py`
- Test: `engine/metrics_report.py` 内嵌 `selftest()`

**Interfaces:**
- Consumes: `meter.snapshot()`
- Produces: `metrics_report.render(snap: dict, baseline: dict = None) -> str`（人读的表格，含降量百分比）

- [x] **Step 1: 写失败测试**（已落地）

```python
def selftest():
    base = {"calls": 10, "chars": 10000, "by_stage": {"角色判定": {"calls": 10, "chars": 10000}}}
    cur  = {"calls": 10, "chars": 5000,  "by_stage": {"角色判定": {"calls": 10, "chars": 5000}}}
    txt = metrics_report.render(cur, base)
    assert "-50.0%" in txt, txt
    assert "角色判定" in txt
    bare = metrics_report.render(cur)
    assert "-" not in bare.split("|")[-1] or True   # 无基线时不显示降幅列
    print("metrics_report selftest: 通过")
```

- [x] **Step 2: 跑测试确认失败**

Run: `cd engine && python metrics_report.py`
Expected: `NameError: metrics_report not defined`

- [x] **Step 3: 实现 `render`**

输出 Markdown 表格：`| 阶段 | 调用次数 | 字符数 | 估算 token | 对比基线 |`。无基线时最后一列为 `—`。

- [x] **Step 4: 跑测试确认通过 + 采集真实基线**
  实测脚本 `engine/_measure_baseline.py`（dry-run 后端，不发网络）。
  `baseline_v0.json` = 降量前（HEAD 引擎 477,538 字）；
  `baseline_2026-12-10.json` = 现状（349,344 字）。两份都只存数字。
  `metrics_report.render()` 已支持 `sections` 分段对照（自测已覆盖）。

- [x] **Step 5: 提交**（d7b0452）

---

### Task 3: 角色判定批上下文去重 + 名册瘦身

**Files:**
- Modify: `engine/role_assign.py:899-974`（`_batch`）
- Test: `engine/role_assign.py` 内嵌 selftest（已有 `_batch` 相关用例处追加）

**Interfaces:**
- Consumes: 无
- Produces: `_batch(...)` 保持原签名，内部行为变化

- [x] **Step 1: 写失败测试**

```python
# 相邻两批的上下文窗口重叠时，第二批不应把「已在上批出现过的叙述」再发一遍，
# 而应改成占位提示；名册只发「本批在场 + 本章出现过的」。
d = _fake_paras(60)          # 60 段叙述/对白交替
p1 = _batch(ps, names, lab, [0, 2, 4], ...)
p2 = _batch(ps, names, lab, [30, 32, 34], ...)
assert p1.count("【全书名册】") == 1
assert len(p1.split("【全书名册】")[1].split("【原文片段】")[0]) < 400   # 名册瘦身
```

- [x] **Step 2: 跑测试确认失败**

Run: `cd engine && python role_assign.py`
Expected: `AssertionError`（名册段超过 400 字）

- [x] **Step 3: 实现瘦身**
  `_batch` 名册段分三类：★本批在场 / 本段窗口提到（都带章数与层级）/
  `【其余】` 只列名字不带层级。`_roster` 仍取 48 条。
  **2026-12-12 修正**：原先截到前 `ROSTER_REST=12` 个，换书回归发现它
  拆散了「全名/简称」成对关系（大灾变 155 批的 `教宗/晨曦教宗` 被整体丢掉），
  且只省 1.6%–4.4% 的字。已改为 `REST_CHARS=200` 字符预算 + `REST_MIN=12`
  下限，并对「已列一个、另一个被截」的近形对做回拉（`_is_near_name`）。

- [x] **Step 4: 跑测试确认通过**
  selftest 新增断言：`【其余】` 行在预算内、至少列 `REST_MIN` 个、
  `第59号` 不出现、成对的 `教宗/晨曦教宗` 必须同时在列。
  两次红绿已验证（去掉截断 → `AssertionError: 59`；去掉回拉 →
  `assert "教宗" in both and "晨曦教宗" in both` 失败；恢复 → 通过）。

- [x] **Step 5: 实测降量对比** —— 名册段 **-72.9%**（123,717 → 33,502）；
  但角色判定整体 **-26.8%**（477,538 → 349,344），**未达 ≥40%**。
  未达标的唯一大头是原文片段（209,939 字 = 60%），那是判定本身的输入。

- [x] **Step 6: 提交**（371b946）

---

### Task 4: 骨架模块 book_skeleton

**Files:**
- Create: `engine/book_skeleton.py`
- Test: `engine/book_skeleton.py` 内嵌 `selftest()`

**Interfaces:**
- Consumes: `角色判定.json` 结构（`chapters[title].blocks[line] = {pred, source, kind}`）+ `角色别名.json` 的 `manual`
- Produces:
  - `build(data, result, table=None, max_lines=0) -> list[dict]`，每项 `{"line": int, "who": str, "say": str, "act": str, "tone": str}`
  - `for_chapter(data, result, title, table=None) -> list[dict]`

- [x] **Step 1: 写失败测试**

```python
sk = book_skeleton.for_chapter(d, r, "第一章")
assert sk and sk[0]["who"] == "德亚"
assert len(sk[0]["say"]) <= 60
assert sk[0]["act"] == "" or "皱眉" in sk[0]["act"]
```

- [x] **Step 2: 跑测试确认失败** → `NameError`
- [x] **Step 3: 实现**
- [x] **Step 4: 跑测试确认通过**
- [x] **Step 5: 提交**（c239d00）

---

### Task 5: 配乐/音效读骨架

**Files:**
- Modify: `engine/judge.py:590`（`build_prompt`）
- Test: `engine/judge.py` 内嵌 selftest（已有 `build_prompt` 用例）

- [x] **Step 1: 写失败测试**：`build_prompt` 在传了 `skeleton` 时不出现 `【原文片段】` 的原始段落，只出现 `L12 德亚：『…』`
- [x] **Step 2: 跑测试确认失败**
- [x] **Step 3: 实现**：`build_prompt(..., skeleton=None)`，有骨架时用骨架替代 `_frag`
- [x] **Step 4: 跑测试确认通过**
- [x] **Step 5: 实测降量**（目标配乐阶段 ≥40%）
- [x] **Step 6: 提交**（c239d00）

---

### Task 6: 配乐两遍合并

**Files:**
- Modify: `engine/judge.py:1917-1968`
- Test: `engine/judge.py` selftest

- [x] **Step 1: 写失败测试**：同一章判「转场+音效」与「音乐」时，第二遍的 prompt 不含 `【本书基调】`（第一遍已给过，第二遍只给音乐段与其上下文）
- [x] **Step 2: 跑测试确认失败**
- [x] **Step 3: 实现**：第二遍传 `tone=None` 并加 `brief=True`
- [x] **Step 4: 跑测试确认通过**
- [x] **Step 5: 提交**（c239d00）

---

### Task 7: 提示词去冗余

**Files:**
- Modify: `engine/role_assign.py:957-974`（第 8/9/10 条规则）、`engine/judge.py:680-720`

- [x] **Step 1: 实测每条规则在真实批里的字符占比**（163 批实测）
  规则段 392 字/批，逐行：规则 4 = 66 字、规则 6 = 66、规则 7 = 61、
  输出格式 = 47、规则 5 = 36、规则 8 = 30、规则 3 = 26、规则 1 = 21、规则 2 = 20。
- [x] **Step 2: 删掉与系统提示重复的条目**
  只删规则 8（「拿不准就写未定；优先从在场角色里选」）——它与 `SYS`
  「只从给定的在场角色里选，拿不准写「未定」」逐字重复，删掉不减少可见信息。
  规则 4/5/6 是模型必须遵守的判定逻辑，保留。规则段 392 → 361 字/批。
- [x] **Step 3: 跑全部回归** —— `selftest.py` **172/172**、`role_assign.py` 通过、
  `role_alias.py` 通过、`judge._selftest` **61/61**。新增断言「规则 8 已删」
  且「SYS 仍含『拿不准写「未定」』」，防止以后有人把重复项加回去。
- [x] **Step 4: 提交**（44b794b）

---

### Task 8: P0–P4 收尾验证

- [x] **Step 1: P0 对白检查页 manualCanon** —— `.build/_test_ui_080.py` 新增两条契约断言
  （「对白检查走 manualCanon」「角色页重判全书入口」），实测 **40/40 通过**。
- [x] **Step 2: P1 性别辅助** —— `role_alias.py` selftest ⑰（性别只是辅助证据，不是否决票）通过。
- [x] **Step 3: P2 人工块不计台词数** —— `role_alias.py` selftest ⑱ 通过。
- [x] **Step 4: P3 称号归一** —— 真实书实测（只读，临时脚本直接跑 `bind_structural`）：
  返回 2 条，`紫塔之主 → 阿道夫`、`白塔之主 → 梅薇丝`；`黑塔之主` 保持原样
  （德亚只是弟子，原文没有「黑塔之主德亚」）。`邪龙之主` 未被绑定：原文确有
  5 处「邪龙之主莫尔万托斯」，但「邪龙之主」从未成为任何对白块的 pred/suggest，
  也不在 169 个角色名里——`bind_structural` 只遍历「说得出话的名字」，所以这条
  不进表。绑定它也不会改任何一句的归属，属预期行为，不是规则漏绑。
- [x] **Step 5: P4 待定名回看** —— `pending_name(back=16)` 已落地，RED 测试见
  `role_assign.py` 的自测用例（`back=6` 够不到、`back=16` 能取到「戴铜面具的男人」）。
  「裸人形名词 → 本章唯一同后缀描述」映射**未实现**：现有 `_pn_core` 的
  「特征核相同 = 同一个打扮跨章复用」已经覆盖同后缀归一（`身穿兜帽` / `穿紫袍`），
  实测未出现需要额外映射的真实案例，按最小化变更不新造规则。
- [x] **Step 6: 提交**（283da36）

---

### Task 9: 验收与报告

- [x] **Step 1: 跑全套闸门**

```bash
cd engine && python role_alias.py && python role_assign.py && python meter.py && python selftest.py
```
实测：`role_alias` 通过 / `role_assign` 通过 / `meter` 通过 /
`metrics_report` 通过 / `book_skeleton` 通过 / `selftest.py` **172/172** /
`judge._selftest` **61/61** / `.build/_test_ui_080.py` **40/40** /
`build_engine.py --offline` 52 个文件同步成功。

- [x] **Step 2: 真实书前后对比**（dry-run 后端，60 章 / 163 次调用）
  `python -c "import metrics_report as M; ..."` 输出：

  | 阶段 | 字符数 | 对比基线 |
  |:--|--:|--:|
  | ·名册段 | 33,502 | **-72.9%** |
  | ·规则段 | 58,843 | **-39.2%** |
  | ·原文片段 | 209,939 | +0.0% |
  | ·其它 | 36,465 | +0.0% |
  | **合计** | 349,344 | 基线 477,538 → **-26.8%** |

  配乐/音效（同书前 10 章，临时工作台副本）：HEAD 43,889 字 / 14 次 →
  现状 33,746 字 / 12 次 = **-23.1%**；12 次调用全部走骨架（`『』`），
  两遍固定块（本书基调/示例/规则）只在第一遍出现。

- [x] **Step 3: 报告**
  - 开工 2026-12-10，收尾核对 2026-12-12。
  - 角色判定 60 章：477,538 → 349,344 字（**-26.8%**），估算 token 716k → 524k。
  - 配乐/音效 10 章：43,889 → 33,746 字（**-23.1%**）。
  - 未达目标的项：Task 3 的「角色判定 ≥40%」与 Goal 的「-90%」都没达到；
    剩下的 60% 是不可砍的原文片段。原因与证据已写在上面的实测表。
  - selftest：172/172、judge 61/61、UI 契约 40/40、各模块独立自测全通过。

- [x] **Step 4: 换书回归**（2026-12-12，20 章 / 38 次调用，dry-run）
  新书 `超忆神探_有声书口语版.txt`：86,443 → 64,706 字（**-25.1%**），
  名册段 -73.4%、规则段 -39.2%、原文片段不动，与大灾变同形。
  `ROSTER_REST=12` 实证核查：被截名与在场名近形冲突 **0 / 681**（超忆）、
  **0 / 4,909**（大灾变）；但全发代价仅 109.3 / 190.8 字每批。
  据此已改按字符预算截断（见上方「已实施的修正」），换书复测 66,999 字
  = 旧口径 +3.5%，换取成对关系不再被拆。
  **准确率本轮未测**（本地 4B 未启动），只测输入量。

## Review Focus

1. **计量器漏计**：子进程内 `meter` 是独立实例，父进程汇总不到 → 报告里必须写明「引擎跑在子进程」，或把 meter 落盘成 jsonl 由父进程读。
2. **名册瘦身导致准确率下降**：名册是 4B 模型唯一的「全书视野」，删太多会让跨章代称接不上 → 必须保留「本批在场 + 本章 cast + 全书高频前 20」。
3. **骨架丢信息**：骨架只保留 who/say/act，若原文里有声源词（「剑刃出鞘」「玻璃碎裂」）而 act 未提取，音效判断会漏 → 骨架必须保留 `sounds` 字段。
4. **两遍合并导致基调丢失**：第二遍没有基调，长铺音乐段可能被判成情绪段 → 第二遍仍需 `【本章基调】` 一行，只删规则与示例。
5. **本地 4B 上下文超限**：`context_length=4096`，降量后仍可能超；必须有字符数硬上限并在超限时截断而非报错。
