---
name: codex-bridge-workflow
description: >-
  Orchestrate local development tasks in Antigravity App by delegating coding,
  refactoring, and bug fixes to the local Codex CLI via the `codex-bridge` MCP
  server while the active Antigravity conversation model handles planning, diff review, and acceptance.
  Activate when the user wants Codex/ChatGPT to implement or fix code through
  the `codex-bridge` MCP tools (`submit`, `status`, `cancel`, `read_result`).
---

# Antigravity 当前对话模型 × Codex CLI 双模型开发协作指南（模式 A：无 Git 沙盒副本）

## 1. 角色分工边界
- **Antigravity 当前对话模型（你，主控与审查）**：
  - 负责需求澄清、方案设计、代码只读分析、拆分结构化任务单、审查 `read_result` 的真实 `unified diff` 与独立验收证据。
  - **严格禁止**在目标任务存在在途写入时直接改写用户原项目目录或任务副本目录。纯分析/问答/文档草拟直接完成；若需派发代码修改，统一走 `codex-bridge`。
- **Codex CLI（开发执行）**：
  - 在 `%LOCALAPPDATA%\antigravity-codex-bridge\tasks\<task_id>\workspace` 隔离副本目录中修改代码，绝不触碰用户原目录。

## 2. 标准调用流程（兼顾双边缓存与长轮询）
1. **自动使用当前工作区（或指定项目代号）**：
   - 默认直接传入当前 Antigravity 对话已打开的本地工作区绝对路径 `workspace_dir`（如 `workspace_dir="c:\\path\\to\\project"`），桥接器会自动安全接入并复制隔离副本，**无需强制用户提前去设置页手动填路径**。
   - 若用户明确指定了已注册的其他项目代号或自定义自检命令，再传入 `project_id`。
2. **首轮派发（`submit`，按难度路由模型/思考深度）**：
   - 必填：`request_id`（唯一幂等键，如 `req-<日期时间>-<序号>`）、`workspace_dir`（或 `project_id`）、`goal`、`acceptance_criteria`。
   - 建议填写：`allowed_paths`、`forbidden_paths`、`wait_seconds=45`（有界长轮询，多数原子任务可单次直接返回终态，保护双边缓存）；并按复杂度传递 `reasoning_effort`（文案/CSS/单文件小修用 `low` 或 `medium`，复杂重构/架构/排错用 `high`）与可选 `model`、`timeout_seconds`、`idle_timeout_seconds`。
   - 若返回 `result_ready=false`（长任务仍在运行），`status` 返回体已带 `phase_detail` 和 `step_count` 实时进展；调用 `status(job_id=..., after_revision=..., wait_seconds=45)` 继续等待，不要短间隔空轮询。
3. **审查与按需拉取（`read_result`）**：
   - 首轮返回 `completed` 后，调用 `read_result(job_id=..., include_diff=true, include_log_tail=false)` 检查 `changes`、`diff_preview` 和 `verification` 结果（自检失败时 `checks[].output_tail` 已自动附带脱敏日志尾部）。
   - 若单个文件 diff 被截断，再单独传 `entry_id="e001"` 拉取；仅在失败排查时传 `include_log_tail=true`。
4. **续轮修复（复用 Codex 线程缓存）**：
   - 需要修改或遇到 `IDLE_TIMED_OUT` / `TIMED_OUT` 且保留了 `thread_id` 与残余快照时，**必须**走续轮（传入同一 `task_id`、`previous_job_id`、`expected_snapshot_id=上一轮snapshot_id` 和具体 `feedback`），以复用同一 `thread_id` 吃满 OpenAI Prompt Cache（实测命中率 >90%）。
   - **护栏**：同一子任务最多自动返工 **2 轮**；若连错两次、触及 `out_of_scope`、`AUTH_REQUIRED`、`RATE_LIMITED` 或 `STALE_SNAPSHOT`，立即停止并交由用户拍板。
5. **审核通过直接安全回写（带保底回退备份）**：
   - 审查 `read_result` 的实际 `unified diff` 与独立验收结果全部通过、且 `out_of_scope` 为空后，**直接调用 `apply(task_id=..., expected_snapshot_id=<本次审查通过的 snapshot_id>)`** 将改动安全回写原目录。
   - 桥接器回写前会自动检测原目录是否被人工改过，并把所有受影响的原文件与 `rollback_manifest.json` 备份到 `%LOCALAPPDATA%\antigravity-codex-bridge\backups\<task_id>\<uuid>\`；回写成功后向用户简明汇报改动摘要和备份目录。
   - **一键回退保底**：若用户对回写结果不满意，随时可调用 `rollback(task_id=...)`（或由用户在侧边栏 **Codex Bridge → 请求事件** 点 **「回退到上一步」**，或运行 `cli_apply rollback <task_id>`）完整恢复到回写前的状态；若回退提示冲突，必须先征得用户确认后再传 `force=true`。
