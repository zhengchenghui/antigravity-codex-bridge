开启 `codex-bridge` 插件期间，遵守以下协作分工规则：

- **Antigravity 当前对话模型主控**：使用当前 Antigravity 对话中所选择的模型担任主控，负责需求澄清、方案设计、代码只读分析、任务派发，以及审查 `read_result` 的真实 `unified diff` 与独立验收结果。
- **Codex CLI 执行**：涉及本地项目代码编写、重构与修 Bug，优先激活 `codex-bridge-workflow` Skill 并通过 `codex-bridge` MCP（`submit` / `status` / `cancel` / `read_result` / `apply` / `rollback`）委派给本机 Codex CLI 在隔离副本中执行。默认直接使用当前 Antigravity 对话打开的本地工作区路径（调用 `submit(workspace_dir=...)` 即可自动安全接入隔离副本），仅当用户明确指定其他已注册项目代号时传 `project_id`；按任务难度在 `submit` 时传 `reasoning_effort`（文案/CSS/单文件小修传 `low` 或 `medium`，复杂重构/多模块架构/疑难排查传 `high`）及可选 `model`、`timeout_seconds`；若遇 `IDLE_TIMED_OUT` 或超时但已保留 `thread_id`，优先复用 `task_id` 续轮以命中缓存。
- **写入隔离**：严禁在存在在途任务时直接修改用户原目录或任务副本；纯分析、问答、文档草拟或经用户明确口头授权的极小微调可由当前主控模型直接处理。
- **审核通过直接回写 + 保底回退**：当当前主控模型审查 `read_result` 的真实 `unified diff` 与独立验收结果确认通过且无越界改动（`out_of_scope` 为空）后，**直接调用 `apply(task_id=..., expected_snapshot_id=...)` 安全回写原目录**（回写前自动做冲突校验并生成完整保底备份 `rollback_manifest.json`）。若回写后用户不满意，可随时在对话里让当前主控模型调用 `rollback(task_id=...)`，或在侧边栏 **Codex Bridge → 请求事件** 一键点击 **「回退到上一步」**（也可执行 `cli_apply rollback <task_id>`）无损还原。
