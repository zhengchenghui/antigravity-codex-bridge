<div align="center">
  <img src="plugin/assets/logo.svg" width="68" height="68" alt="Codex Bridge Logo" />
  <h1>Codex Bridge</h1>
  <p><strong>Dual-Engine Local Engineering Bridge &amp; Visual Cockpit for Google Antigravity × OpenAI Codex</strong></p>
  <p>No-Git Isolated Sandbox Execution · Per-File Diff Review &amp; Time-Machine Rollback · Standalone Dual-Engine Quota &amp; Cost Telemetry · Zero Ports &amp; Zero Credential Scraping</p>
  <p><code>v2.0.0</code> · MIT License · Antigravity 2.0+ · Python &gt;= 3.11 · Windows</p>
  <p>
    <a href="README.md">简体中文</a> · <strong>English</strong>
  </p>
  <p>
    <a href="#interface-preview">Preview</a> ·
    <a href="#key-features">Features</a> ·
    <a href="#installation--quick-start">Quick Start</a> ·
    <a href="#daily-workflow--prompts">Usage</a> ·
    <a href="#mcp-tools--architecture">Architecture</a> ·
    <a href="#welcome--community">Community</a>
  </p>
</div>

<p align="center">
  <img src="docs/images/overview.png" alt="Codex Bridge Dual-Engine Overview Cockpit" width="100%" />
</p>

> **Codex Bridge** runs locally over standard MCP `stdio` and the MCP Apps (`SEP-1865`) specification: it lets your **currently selected Antigravity conversation model** act as the Lead Architect (requirements clarification, system design, diff review, and independent verification) while delegating heavy coding, multi-file refactoring, and bug fixes to the official local **Codex CLI** inside an **isolated sandbox copy** — **no Git required, zero risk to your source files, zero context bloat**, plus a built-in standalone **Codex × Google Antigravity** real-time quota and token-cost cockpit with zero third-party plugin dependencies.

---

## Interface Preview

<table>
  <tr>
    <th width="50%">Dual-Engine Overview Cockpit (Codex × Antigravity)</th>
    <th width="50%">Dual-Engine Quota Co-Pilot (Live Balance &amp; Calibration)</th>
  </tr>
  <tr>
    <td>
      <img src="docs/images/overview.png" alt="Dual-Engine Overview" width="100%" />
      <p>Aggregate or filter requests, tokens, prompt-cache hit rates, USD costs, and cache savings across both engines. Includes a dual-engine cost ratio bar, interactive 7×30 heatmap, project health strips, per-model cost/throughput breakdown tables, and a 24-hour stacked work-rhythm chart.</p>
    </td>
    <td>
      <img src="docs/images/quota.png" alt="Dual-Engine Quota Cockpit" width="100%" />
      <p>Natively combines official <code>agy usage --json</code> output with local Codex rollout logs to track 5-hour and 7-day windows side-by-side — complete with automatic plan nameplates (e.g. ChatGPT Plus / Google AI Ultra), burst burn rates, ETA projections, 100%-bucket capacity calibration, and estimated runs by reasoning effort.</p>
    </td>
  </tr>
  <tr>
    <th>Request Events &amp; Sandbox Diff Review</th>
    <th>Plain-Language Engine Policy &amp; Maintenance</th>
  </tr>
  <tr>
    <td>
      <img src="docs/images/events.png" alt="Request Events and Diff Review" width="100%" />
      <p>Track live execution phases and step timings, inspect Unified or Split syntax-highlighted diffs, cherry-pick individual files for Partial Apply, continue tasks on the same cached Codex thread, trigger one-click lossless Rollback, and export CSV / JSON reports.</p>
    </td>
    <td>
      <img src="docs/images/settings.png" alt="Engine Policy and Health Check" width="100%" />
      <p>Human-friendly controls with one-click scenario presets (Daily Fast / Deep Architecture / Budget Lite), custom accessible dropdowns, idle-hang protection, one-click sandbox disk cleanup, redacted cross-device config import/export, and a 5-point environment health check.</p>
    </td>
  </tr>
</table>

---

## Key Features

- **Lead Architect × Sandbox Executor Division of Labor**
  - **Lead Controller (Active Antigravity Model)**: Use whichever model you select in your Antigravity chat to clarify goals, define file boundaries, inspect real `unified diff` output, and verify independent test results.
  - **Execution Engine (Local Codex CLI)**: Edits code and runs test suites inside an isolated sandbox copy, then atomically applies verified changes back to your workspace with automatic backup snapshots.
- **No-Git Isolated Sandboxes + Time-Machine Rollback**
  - **Mode A No-Git Sandbox**: Works on any plain local folder without requiring Git. Automatically excludes `node_modules`, `.venv`, `.env`, keys, and build artifacts when creating task sandboxes.
  - **Zero-Copy Read-Only Mode (`read_only`)**: Run deep architecture audits, root-cause investigations, and performance reviews directly under read-only sandbox policies without copying files.
  - **Drift Detection & Multi-Generation Backups**: SHA-256 baseline checks prevent clobbering concurrent manual edits. Every apply archives original files and a `rollback_manifest.json` under `%LOCALAPPDATA%\antigravity-codex-bridge\backups\`, supporting full or per-file rollback at any time.
- **100% Standalone Dual-Engine Quota & Usage Telemetry**
  - **Google Antigravity**: Invokes the official first-party `agy usage --json` CLI silently (`CREATE_NO_WINDOW`, cached locally with non-blocking background refresh) for live 5h / 7d remaining quota percentages, and parses local `conversations/*.db` SQLite databases in strict zero-sidecar read-only mode (`immutable=1` / temp WAL staging) for exact model tokens, cache hit rates, TPS, and USD cost savings.
  - **ChatGPT / Codex**: Passively tails official `~/.codex/sessions/*.jsonl` rollout logs for rate-limit curves, credit balance, and calibrated token usage.
- **Dual-Side Cache Preservation & Anti-Hang Protection**
  - **Zero Main-Chat Context Bloat**: All 15+ UI management endpoints use `visibility: ["app"]`, hiding them completely from the main conversation model's tool budget.
  - **90%+ Prompt Cache Reuse**: Follow-up refinements (`task_id` continuation) automatically resume the exact Codex `thread_id`.
  - **Process-Tree Supervision**: Uses Windows Job Objects to terminate runaway grandchild processes cleanly on timeout, combines rollout liveness checks for idle-stall detection, and automatically recovers orphaned jobs on restart.
- **Strict Security & Compliance Boundaries**
  - Pure local `stdio` MCP transport — **zero listening TCP/HTTP ports, zero API reverse-proxying, zero access to `auth.json` / OAuth tokens / system keyrings, and zero CDP script injection into the Antigravity client**. Secrets and Bearer tokens are automatically redacted from logs.

---

## Installation & Quick Start

### Prerequisites

1. **Windows 10 / 11** with **Antigravity Desktop 2.0+** installed (having the official `agy` CLI available enables live Antigravity quota percentage sync).
2. **Python 3.11+**.
3. Official **Codex CLI** installed and signed in (`codex login status` shows `Logged in using ChatGPT`).

### Option 1: Copy-Paste One Prompt to Your AI Agent (Recommended, Zero CLI Needed)

You don't need to run any terminal commands yourself — simply **copy the entire prompt below** and paste it to **Antigravity** (or Claude Code / Codex / Cursor), and your AI assistant will clone, install, register, and verify the plugin automatically:

```text
Please automatically install and configure the Codex Bridge plugin for me: https://github.com/zhengchenghui/antigravity-codex-bridge
Follow these steps:
1. Clone or pull the repository into a dedicated local directory (e.g. ~/.gemini/antigravity/sources/antigravity-codex-bridge), then read README_EN.md (or README.md) and docs/INSTALL_AGENT.md carefully.
2. Run the official .\install.ps1 installer to set up the isolated Python virtual environment and register the Antigravity plugin, preserving all my existing plugins, account settings, and chat history without force-closing the app.
3. Verify the generated plugin files, check my local codex login status, run a quick unit test sanity check, and report the installation status along with a couple of example prompts I can try right away.
```

> Full automated agent instructions are documented in [docs/INSTALL_AGENT.md](docs/INSTALL_AGENT.md).

#### Ready-to-Use Prompts After Installation

Once **Codex Bridge** is enabled in Antigravity **Plugins**, open any local project folder and send prompts like these in your normal chat:

```text
# 1. Feature implementation or refactoring in an isolated sandbox (auto-verified & safely applied with backup)
Use codex-bridge to implement [describe your feature/refactor], add unit tests, verify all checks pass, and safely apply the changes back to my workspace.

# 2. Zero-copy read-only architecture or bug diagnosis (zero files modified)
Use codex-bridge in read_only mode to investigate [bug / memory leak / performance bottleneck] in this workspace and give me a root-cause report with exact file and line references.

# 3. High-cache follow-up refinement on the same Codex thread (90%+ prompt cache hit)
Continue the previous codex-bridge task with this adjustment: [describe your feedback], re-run verification, and apply the update.

# 4. Instant lossless rollback
Roll back the last codex-bridge apply to restore my files to their previous state.
```

### Option 2: Manual One-Command PowerShell Install

If you prefer running terminal commands directly, open PowerShell and run:

```powershell
git clone https://github.com/zhengchenghui/antigravity-codex-bridge.git
cd antigravity-codex-bridge
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

Then open **Antigravity → Plugins**, make sure **Codex Bridge** is toggled on, and click **Codex Bridge** in the left sidebar (or from the right-hand auxiliary pane `+` menu) to open the visual cockpit.

---

## Daily Workflow & Prompts

### Keyboard Shortcuts in the Visual Cockpit

| Shortcut | Action |
| :--- | :--- |
| `Ctrl + K` / `⌘ + K` | Open the Global Command Palette (tab jump, quick dispatch, project filter, health check) |
| `1` / `2` / `3` / `4` | Switch between **Overview · Events · Quota · Settings** |
| `R` | Force-refresh live dual-engine quota snapshots and job status |
| `/` | Focus the Request Events search bar |
| `?` | Open keyboard shortcuts reference dialog |
| `Esc` | Dismiss open dropdowns, modals, or drawers layer by layer |

---

## MCP Tools & Architecture

### Lean Model-Facing MCP Toolset

| Tool | Description |
| :--- | :--- |
| `submit` | Launch a new task (`write` isolated sandbox or `read_only` analysis) or continue an existing `task_id` on the same cached thread, with bounded long-polling |
| `status` | Long-poll live phase progress, step count, and verification state via `after_revision` |
| `read_result` | Fetch change summaries, `unified diff` previews, full single-file diffs (`entry_id`), and redacted check output tails on demand |
| `apply` | Verify zero source drift, back up affected files, and atomically write all (or selected) files back to the workspace |
| `rollback` | Validate `rollback_manifest.json` hashes and losslessly restore applied files to their pre-apply state |
| `cancel` | Terminate an active Codex process tree cleanly while preserving the sandbox state |
| `open_codex_bridge` | Open the persistent sidebar / full-page visual cockpit (`global` & `aux_pane`) |

### Repository Layout

```text
antigravity-codex-bridge/
├── plugin/                         # Standard Antigravity plugin bundle (deployed by install.ps1)
│   ├── plugin.json                 # Plugin manifest & starter prompts
│   ├── assets/logo.svg             # Vector plugin icon
│   ├── rules/AGENTS.md             # Dual-model orchestration & safe apply/rollback rules
│   └── skills/codex-bridge-workflow/SKILL.md
├── src/ag_codex_bridge/            # Python MCP server core
│   ├── server.py                   # MCP stdio server & single-file UI resource host
│   ├── manager.py                  # Task lifecycle, sandbox orchestration & analytics engine
│   ├── codex_runner.py             # Official Codex CLI runner, JSONL stream parser & secret redactor
│   ├── antigravity_quota.py        # Official `agy usage` quota provider, snapshot mirror & calibration
│   ├── antigravity_local_db.py     # Zero-sidecar Antigravity SQLite WAL + Protobuf usage reader
│   ├── snapshot.py                 # SHA-256 snapshots, Unified Diff, atomic apply & rollback
│   ├── verifier.py                 # Independent verification command runner
│   ├── db.py                       # SQLite WAL state & telemetry store
│   ├── winjob.py                   # Windows Job Object process-tree supervisor
│   ├── cli_apply.py                # Standalone CLI fallback for list / apply / rollback / unlock
│   └── ui_dist/app.html            # Pre-built single-file MCP App bundle (works out of the box without Node.js)
├── ui/                             # TypeScript + esbuild frontend source
│   ├── src/                        # Modular views, custom accessible selects, modals & exporters
│   └── build.mjs                   # Single-file inline HTML bundler
├── tests/                          # 41 unit & end-to-end automated tests
├── docs/                           # Screenshots & AI Agent installation spec (INSTALL_AGENT.md)
├── install.ps1 / uninstall.ps1     # One-command Windows installer & uninstaller
├── config.example.json             # Sample configuration template
└── pyproject.toml                  # Python package metadata
```

---

## CLI Fallback & Development

### Command-Line Fallback (`ag-codex-apply`)

```powershell
# List recent tasks and active project safety locks
.\.venv\Scripts\python.exe -m ag_codex_bridge.cli_apply list

# Safely apply a completed task back to the source directory (with automatic backup)
.\.venv\Scripts\python.exe -m ag_codex_bridge.cli_apply apply <task_id>

# Roll back the latest apply for a task
.\.venv\Scripts\python.exe -m ag_codex_bridge.cli_apply rollback <task_id>

# Discard an unwanted sandbox or clear a project quarantine lock
.\.venv\Scripts\python.exe -m ag_codex_bridge.cli_apply discard <task_id>
.\.venv\Scripts\python.exe -m ag_codex_bridge.cli_apply clear-quarantine <project_id>
```

### Rebuilding the UI & Running Tests

```powershell
# 1. Rebuild the single-file MCP App UI (requires Node.js >= 20)
cd ui
npm install
node build.mjs

# 2. Run the full 41-test suite
cd ..
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

### Disabling or Uninstalling

- **Pause Temporarily**: Toggle **Codex Bridge** off in **Antigravity → Plugins** (takes effect live without restart; task history and backups remain intact).
- **Uninstall**:
  ```powershell
  # Remove plugin registration while keeping task history & backups
  powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1

  # Remove plugin registration AND delete %LOCALAPPDATA%\antigravity-codex-bridge runtime data
  powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1 -PurgeData
  ```

---

## Welcome & Community

Everyone is warmly welcome to try, share, and build upon **Codex Bridge**!

If you use **Google Antigravity** alongside **ChatGPT / Codex**, we hope this **"Lead Architect + Isolated Sandbox Executor + Dual-Engine Quota Cockpit"** workflow helps you get the best of both ecosystems while keeping your source files safe and your token budgets crystal clear.

- **Feedback & Ideas**: Found an edge case or have a feature request? Open an issue anytime on [GitHub Issues](https://github.com/zhengchenghui/antigravity-codex-bridge/issues).
- **Pull Requests Welcome**: Contributions (such as macOS / Linux cross-platform support, new verification presets, or UI enhancements) are very welcome!
- **Star the Repo**: If Codex Bridge makes your daily AI engineering smoother, consider giving the repository a **Star** on GitHub!

---

## License

Released under the [MIT License](LICENSE). Free to use, modify, and distribute.
