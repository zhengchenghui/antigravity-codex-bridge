<div align="center">
  <img src="plugin/assets/logo.svg" width="68" height="68" alt="Codex Bridge Logo" />
  <h1>Codex Bridge</h1>
  <p><strong>Antigravity × OpenAI Codex 双引擎本地工程协作插件与可视化驾驶舱</strong></p>
  <p>无 Git 隔离沙盒开发 · 逐文件差异审查与时光机回退 · 原生双引擎额度与成本遥测 · 零端口零凭据侵入</p>
  <p><code>v2.0.0</code> · MIT License · Antigravity 2.0+ · Python &gt;= 3.11 · Windows</p>
  <p>
    <strong>简体中文</strong> · <a href="README_EN.md">English</a>
  </p>
  <p>
    <a href="#界面预览">界面预览</a> ·
    <a href="#核心特性">核心特性</a> ·
    <a href="#安装与快速上手">一键安装</a> ·
    <a href="#日常对话协作用法">使用教程</a> ·
    <a href="#mcp-工具与架构说明">架构说明</a> ·
    <a href="#欢迎使用与参与共建">欢迎共建</a>
  </p>
</div>

<p align="center">
  <img src="docs/images/overview.png" alt="Codex Bridge 双引擎概览看板" width="100%" />
</p>

> **Codex Bridge** 通过官方标准 MCP `stdio` 与 MCP App（SEP-1865）协议运行在本地：由 **Antigravity 当前对话所选模型** 担任主控架构师（负责需求澄清、任务拆解、代码审查与验收把关），将繁重的编码、多文件重构与修 Bug 委派给本机官方 **Codex CLI** 在**隔离沙盒副本**中执行——**不需要 Git、不会误改原文件、不污染主对话上下文**，且无需安装任何第三方辅助插件即可独立呈现 **Codex × Google Antigravity** 双引擎实时额度与模型成本大盘。

---

## 界面预览

<table>
  <tr>
    <th width="50%">双引擎概览大盘（Codex × Antigravity）</th>
    <th width="50%">双引擎额度协同驾驶舱（实时余量与满额校准）</th>
  </tr>
  <tr>
    <td>
      <img src="docs/images/overview.png" alt="双引擎概览大盘" width="100%" />
      <p>统一汇总或按引擎单独筛选请求次数、Token、缓存命中率、折算费用与已省金额；内置双引擎成本占比条、7×30 交互热力图、项目健康条带、各模型费用/吞吐明细表与 24 小时双引擎工作节律。</p>
    </td>
    <td>
      <img src="docs/images/quota.png" alt="双引擎额度协同驾驶舱" width="100%" />
      <p>原生通过官方 <code>agy usage --json</code> 与 Codex 本地 Rollout 日志同步展示双边 5 小时窗口与 7 天周限额；自动识别套餐铭牌（如 ChatGPT Plus / Google AI Ultra）、瞬时燃速、预计耗尽时间、100% 满额容量校准及各思考深度预计可派发次数。</p>
    </td>
  </tr>
  <tr>
    <th>请求事件与沙盒代码审查</th>
    <th>直白化引擎策略与安全维护</th>
  </tr>
  <tr>
    <td>
      <img src="docs/images/events.png" alt="请求事件与代码审查" width="100%" />
      <p>实时追踪运行阶段与步骤耗时，支持统一 / 并排（Split）高亮 Diff 审查、单文件勾选局部回写（Partial Apply）、同线程高缓存续轮修复、一键无损回退到上一步，以及 CSV / JSON 报表导出。</p>
    </td>
    <td>
      <img src="docs/images/settings.png" alt="引擎策略与环境体检" width="100%" />
      <p>告别生涩术语，提供「日常极速 / 深度攻坚 / 省额轻改」一键场景预设、自定义无障碍下拉组件、防卡死空闲超时保护、沙盒磁盘一键瘦身、跨设备脱敏配置导入导出与 5 项环境自检。</p>
    </td>
  </tr>
</table>

---

## 核心特性

- **双模型协同，各取所长**
  - **主控端（Antigravity 当前对话模型）**：你在对话栏选择任意主控模型即可无缝指挥，主控模型专注理解业务、规划边界、审查真实 `unified diff` 与独立自检输出。
  - **执行端（本机 Codex CLI）**：在独立沙盒副本中高频读写代码、运行单元测试，审核通过后自动安全回写原目录并生成完整回退快照。
- **无 Git 隔离沙盒 + 时光机级安全回退**
  - **模式 A 无 Git 沙盒**：本地文件夹无需初始化 Git；派发任务时自动过滤 `node_modules` / `.venv` / `.env` / 密钥文件建立干净副本。
  - **零拷贝只读诊断模式（`read_only`）**：针对性能瓶颈排查、架构审计等纯分析任务无需复制沙盒，直接在只读沙盒锁下零风险分析。
  - **冲突保护与多代际时光机**：回写与回退前均自动执行 SHA-256 漂移校验，防止覆盖你在任务期间的手工修改；每次回写自动归档原文件备份至 `%LOCALAPPDATA%\antigravity-codex-bridge\backups\`，支持整单回退或按单文件勾选局部还原。
- **100% 独立原生双引擎额度与用量遥测（零第三方插件依赖）**
  - **Google Antigravity 侧**：直接调用官方公开 CLI `agy usage --json` 静默获取实时 5 小时 / 7 天剩余配额与重置时间（带本地缓存与后台无阻塞刷新），并以无辅助文件写入（`immutable=1` / 临时快照 staging）的方式只读解析本机 `conversations/*.db` 对话库，独立统计全部 Google / Claude 模型的 Token、缓存命中、TPS 与折算成本。
  - **ChatGPT / Codex 侧**：被动只读扫描 `~/.codex/sessions/*.jsonl` 官方日志，自动提取限额曲线与实测单轮消耗。
- **双边省额度与防卡死工程保障**
  - **主对话零噪音**：侧边栏 UI 使用的十余个管理接口全部声明为 `visibility: ["app"]`，对主对话模型完全隐藏，不占用主对话系统提示词预算。
  - **同线程高缓存续轮**：微调返工或超时续跑自动复用同一 Codex `thread_id`，实测 Prompt Cache 命中率稳定在 `90%+`。
  - **进程树守护与孤儿恢复**：基于 Windows Job Object 管控子进程树，结合 Rollout 活性检测「连续无输出卡死超时」，服务意外重启后自动回收孤儿任务并保护现场。
- **严守安全与合规边界**
  - 纯本地 `stdio` 进程通信，**不监听任何网络端口、不做 API 反代转发、不读取任何 `auth.json` / OAuth 令牌或系统凭据库、不向 Antigravity 客户端注入 CDP 调试脚本**；日志与上下文摘要自动脱敏 API Key / Bearer Token。

---

## 安装与快速上手

### 环境要求

1. **Windows 10 / 11**，已安装 **Antigravity Desktop 2.0+**（建议同时确保官方 `agy` CLI 可用，以启用 Antigravity 实时配额百分比直取）。
2. 已安装 **Python 3.11+**。
3. 已安装官方 **Codex CLI** 并完成登录（终端运行 `codex login status` 显示 `Logged in using ChatGPT`）。

### 方式一：复制一段话发给 AI 全自动安装（最省心，零命令行基础推荐）

你完全不需要自己敲任何命令——直接**复制下面整段话**，粘贴发送给 **Antigravity**（或 Claude Code / Codex / Cursor 等支持执行本地终端命令的 AI 助手），AI 就会自动帮你拉取源码、配好虚拟环境、注册好插件并完成自检：

```text
请帮我自动安装并配置好 Codex Bridge 插件：https://github.com/zhengchenghui/antigravity-codex-bridge
请按以下步骤执行：
1. 先克隆或拉取该仓库到本机固定目录（例如 ~/.gemini/antigravity/sources/antigravity-codex-bridge），然后仔细阅读仓库内的 README.md 与 docs/INSTALL_AGENT.md；
2. 严格按照 docs/INSTALL_AGENT.md 的规范运行项目自带的 install.ps1 完成虚拟环境创建与 Antigravity 插件注册，保留我现有的其他插件、账号配置与聊天记录，不要强制关闭当前客户端；
3. 安装完成后，帮我核验插件配置文件与 codex 登录状态，跑一次基础自检测试确认无误，最后告诉我安装结果以及怎么立即开始使用。
```

> AI 执行细节规范可参阅 [AI Agent 全自动安装规范（docs/INSTALL_AGENT.md）](docs/INSTALL_AGENT.md)。

#### 安装好之后，怎么发话让 AI 调用它？（直接复制套用）

装好并启用插件后，你在 Antigravity 里打开任意本地项目文件夹，直接复制或参考下面这几句话发给当前对话 AI 即可：

```text
# 场景 1：让 Codex 在隔离沙盒里写功能 / 重构代码（不碰原文件，验收通过自动安全回写并备份）
用 codex-bridge 帮我实现【这里填你的需求】，写好配套测试并跑通自检后安全回写到原目录，再给我汇报改动摘要。

# 场景 2：零拷贝只读深度排查 Bug 或性能瓶颈（纯分析不改任何文件）
用 codex-bridge 的只读分析模式（read_only）帮我深度排查当前项目的【报错原因 / 架构隐患 / 性能瓶颈】，给我一份定位到具体文件行号的诊断报告。

# 场景 3：对上一轮结果继续微调（自动复用同一 Codex 线程，90%+ 缓存命中省额度）
基于上一轮 codex-bridge 的改动继续优化：【这里填修改意见】，跑通自检后更新回写。

# 场景 4：对回写结果不满意，一键时光机无损还原
把刚才 codex-bridge 回写的那一版代码一键回退（rollback）到修改前的状态。
```

### 方式二：PowerShell 手动一键安装

如果你习惯自己运行终端命令，在 PowerShell 中执行以下三行即可：

```powershell
git clone https://github.com/zhengchenghui/antigravity-codex-bridge.git
cd antigravity-codex-bridge
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

安装脚本会自动完成三步：
1. 在仓库下创建 `.venv` 虚拟环境并安装 `antigravity-codex-bridge`；
2. 将插件清单、分工规则（`AGENTS.md`）与工作流技能（`SKILL.md`）部署至 `~/.gemini/config/plugins/codex-bridge/`；
3. 自动生成指向当前 `.venv\Scripts\python.exe` 的 `mcp_config.json`。

安装完成后，在 Antigravity 左侧 **Plugins（插件）** 中确认 **Codex Bridge** 已开启，左侧栏（及对话右侧分屏 `+` 菜单）即会出现 **Codex Bridge** 入口。

---

## 日常对话协作用法

无需配置复杂参数，默认会自动跟随你在 Antigravity 当前对话中打开的本地工作文件夹：

1. **派发编码或重构任务**
   - *“用 codex-bridge 帮我把用户鉴权中间件重构成异步滑动窗口限流，跑完单元测试通过后直接回写。”*
2. **派发零拷贝只读架构排查**
   - *“用 codex-bridge 的只读模式排查一下当前项目为什么高并发下内存持续增长，只输出根因报告不改文件。”*
3. **同会话高缓存续轮微调**
   - *“刚才回写的限流器把阈值改成可配置参数，让 codex-bridge 在上一轮基础上继续改一下。”*
4. **随时无损回退**
   - 在对话中直接说 *“把刚才那次 codex-bridge 的回写回退掉”*，或打开侧边栏 **Codex Bridge → 请求事件** 点击 **「回退」** 即可一键还原。

### 面板键盘快捷键

| 快捷键 | 功能说明 |
| :--- | :--- |
| `Ctrl + K` / `⌘ + K` | 唤起全局命令面板（跨页跳转、快速派发、项目过滤、一键体检） |
| `1` / `2` / `3` / `4` | 快速切换 **概览 · 请求事件 · 额度 · 设置** 四大页签 |
| `R` | 立即强制刷新双引擎实时额度与任务状态 |
| `/` | 聚焦「请求事件」关键词搜索框 |
| `?` | 打开快捷键速查弹窗 |
| `Esc` | 逐层关闭下拉菜单、详情弹窗或抽屉 |

---

## MCP 工具与架构说明

### 对主控模型暴露的精简工具集

| 工具名 | 作用说明 |
| :--- | :--- |
| `submit` | 创建新任务（`write` 隔离沙盒或 `read_only` 只读分析）或复用 `task_id` 续轮修复，支持有界长轮询等待 |
| `status` | 基于修订号（`after_revision`）长轮询任务实时阶段、步骤计数与验证状态 |
| `read_result` | 按需读取改动摘要、`unified diff` 预览、单文件完整差异（`entry_id`）及脱敏自检日志 |
| `apply` | 校验原目录无冲突后自动备份受影响文件，并将改动（或指定文件子集）原子回写至原工作区 |
| `rollback` | 基于 `rollback_manifest.json` 校验哈希并将回写改动一键无损还原至上一状态 |
| `cancel` | 安全终止在途 Codex 子进程树并保留已有现场 |
| `open_codex_bridge` | 打开常驻侧边栏 / 全屏可视化控制台（`global` & `aux_pane`） |

### 仓库目录结构

```text
antigravity-codex-bridge/
├── plugin/                         # Antigravity 标准插件包（由 install.ps1 自动部署）
│   ├── plugin.json                 # 插件元数据与推荐提示词
│   ├── assets/logo.svg             # 插件矢量图标
│   ├── rules/AGENTS.md             # 双模型协作分工与回写/回退守则
│   └── skills/codex-bridge-workflow/SKILL.md
├── src/ag_codex_bridge/            # Python MCP 服务端核心源码
│   ├── server.py                   # MCP stdio 工具注册与单文件 UI 资源挂载
│   ├── manager.py                  # 任务编排、沙盒生命周期、验收与遥测聚合
│   ├── codex_runner.py             # 官方 Codex CLI 调用、JSONL 流解析与秘钥脱敏
│   ├── antigravity_quota.py        # 官方 agy usage 直取、快照镜像与满额校准
│   ├── antigravity_local_db.py     # 本机 Antigravity SQLite WAL + Protobuf 无侵入解析器
│   ├── snapshot.py                 # 文件快照哈希、Unified Diff、原子回写与时光机回退
│   ├── verifier.py                 # 独立验收自检命令执行器
│   ├── db.py                       # SQLite WAL 任务与指标持久化状态库
│   ├── winjob.py                   # Windows Job Object 进程树管理与孤儿回收
│   ├── cli_apply.py                # 命令行备用回写/回退/解锁工具
│   └── ui_dist/app.html            # 预构建单文件 MCP App 前端（免 Node 开箱即用）
├── ui/                             # TypeScript + esbuild 前端源码与打包脚本
│   ├── src/                        # 模块化视图、自定义下拉、弹窗与导出逻辑
│   └── build.mjs                   # 单文件内联构建脚本
├── tests/                          # 41 项端到端与单元自动化测试套件
├── docs/images/                    # README 界面实机渲染截图
├── install.ps1 / uninstall.ps1     # Windows 一键安装与卸载脚本
├── config.example.json             # 配置文件结构参考示例
└── pyproject.toml                  # Python 包定义
```

---

## 命令行管理与二次开发

### 命令行备用工具（`ag-codex-apply`）

除可视化面板外，也可在终端通过命令行查看或回写/回退任务：

```powershell
# 查看最近任务与项目安全锁列表
.\.venv\Scripts\python.exe -m ag_codex_bridge.cli_apply list

# 安全回写指定任务到原目录（自动备份）
.\.venv\Scripts\python.exe -m ag_codex_bridge.cli_apply apply <task_id>

# 一键回退指定任务的最近一次回写
.\.venv\Scripts\python.exe -m ag_codex_bridge.cli_apply rollback <task_id>

# 丢弃沙盒副本或解除异常中断后的项目安全锁
.\.venv\Scripts\python.exe -m ag_codex_bridge.cli_apply discard <task_id>
.\.venv\Scripts\python.exe -m ag_codex_bridge.cli_apply clear-quarantine <project_id>
```

### 前端重新构建与运行测试套件

如果你修改了 `ui/src/` 下的前端代码，可通过 Node.js（`>= 20`）重新打包单文件 `app.html`：

```powershell
# 1. 重新打包单文件前端 (src/ag_codex_bridge/ui_dist/app.html)
cd ui
npm install
node build.mjs

# 2. 回到根目录运行全量 41 项单元测试
cd ..
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

### 停用与彻底卸载

- **临时停用**：在 Antigravity **Plugins** 页面将 **Codex Bridge** 开关关闭即可实时停用（无需重启，历史记录与备份完好保留）。
- **彻底卸载**：
  ```powershell
  # 仅移除 Antigravity 插件注册（保留历史记录与备份）
  powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1

  # 连同 %LOCALAPPDATA%\antigravity-codex-bridge 运行数据一起彻底清理
  powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1 -PurgeData
  ```

---

## 欢迎使用与参与共建

非常欢迎大家下载、体验并分享 **Codex Bridge**！

如果你也在同时使用 **Google Antigravity** 与 **ChatGPT / Codex**，希望这套“**主控规划审查 + 隔离沙盒编码 + 双引擎实时额度驾驶舱**”的工作流能帮你把两个顶尖 AI 引擎的优势真正拧成一股绳，既省心又省额度。

- **提需求与报 Bug**：遇到任何适配问题或有好玩的点子，欢迎直接在 [GitHub Issues](https://github.com/zhengchenghui/antigravity-codex-bridge/issues) 留言反馈。
- **贡献代码（PR Welcome）**：欢迎提交 Pull Request（例如 macOS / Linux 跨平台适配、更多自检预设、UI 主题扩展等）。
- **点亮 Star 支持**：如果这个插件对你的日常开发有帮助，欢迎右上角点一颗 **Star** 支持项目持续迭代！

---

## 开源许可

本项目采用 [MIT License](LICENSE) 开源许可证，欢迎自由使用、修改与分发。
