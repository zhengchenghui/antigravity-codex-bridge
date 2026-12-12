# Codex Bridge — AI Agent 全自动安装执行规范（`INSTALL_AGENT.md`）

本文档专为执行自动安装任务的 AI Agent（如 Google Antigravity、Claude Code、Codex、Cursor 等）编写。当用户向你发送自动安装提示词时，请严格按以下标准步骤执行，**全程不要修改或删除用户的其他插件、账号配置或现有项目文件**。

---

## 第一步：前置环境只读自检

1. **检查操作系统与 Python 版本**
   - 确认当前系统为 Windows，且已安装 **Python 3.11+**（运行 `python --version`）。
   - 若未检测到 Python 3.11+，请明确告知用户先安装 Python 3.11 或更高版本后重试。
2. **检查本机 Codex CLI 状态**
   - 运行 `codex --version` 与 `codex login status`（若 `codex` 不在 `PATH` 中，也可在安装后由 Codex Bridge 自动发现 Windows Store / AppData 下的 `codex.exe`）。
   - 若尚未登录 ChatGPT 账号，安装流程**照常继续完成**，仅在最终汇报中提醒用户补充执行一次 `codex login`。

---

## 第二步：获取源码到固定本地目录

- 如果当前工作目录**已经是** `antigravity-codex-bridge` 仓库根目录（存在 `install.ps1` 与 `plugin/plugin.json`），直接使用当前目录。
- 如果尚未下载源码，请将仓库克隆到用户目录下的固定源码位置（避免污染用户桌面）：
  ```powershell
  $SrcDir = Join-Path $HOME ".gemini\antigravity\sources\antigravity-codex-bridge"
  New-Item -ItemType Directory -Force -Path (Split-Path -Parent $SrcDir) | Out-Null
  if (Test-Path (Join-Path $SrcDir ".git")) {
      git -C $SrcDir pull --ff-only
  } else {
      git clone https://github.com/zhengchenghui/antigravity-codex-bridge.git $SrcDir
  }
  ```

---

## 第三步：运行统一安装脚本 `install.ps1`

在仓库根目录执行官方安装器：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

该脚本会自动：
1. 创建隔离虚拟环境 `.venv` 并以可编辑模式安装 `antigravity-codex-bridge`；
2. 将 `plugin/` 下的 `plugin.json`、`assets/logo.svg`、`rules/AGENTS.md`、`skills/codex-bridge-workflow/SKILL.md` 及 `README.md` 复制到 `$HOME\.gemini\config\plugins\codex-bridge\`；
3. 自动生成指向 `.venv\Scripts\python.exe` 的 `mcp_config.json`。

---

## 第四步：安装后核验与交付汇报

1. **校验插件文件完整性**：确认以下文件均已生成且非空：
   - `$HOME\.gemini\config\plugins\codex-bridge\plugin.json`
   - `$HOME\.gemini\config\plugins\codex-bridge\mcp_config.json`
   - `$HOME\.gemini\config\plugins\codex-bridge\rules\AGENTS.md`
   - `$HOME\.gemini\config\plugins\codex-bridge\skills\codex-bridge-workflow\SKILL.md`
2. **运行快速健康测试**：
   ```powershell
   .\.venv\Scripts\python.exe -m unittest tests/test_antigravity_quota.py -v
   ```
3. **向用户简明汇报结果**：
   - 告知已安装版本号（`v2.0.0`）与安装路径；
   - 若是在 Antigravity 客户端内，向用户提供一键管理链接：`[Codex Bridge](customization://codex-bridge)`，提示用户在插件页确认开关处于开启状态（若刚首次安装，开关一次或新开对话即可立即在左侧栏看到 **Codex Bridge** 控制台）；
   - 附上 1~2 句立即可用的体验指令（例如：*“现在你可以直接对我说：用 codex-bridge 的只读模式帮我检查一下当前项目的代码结构”*）。

---

## English Agent Quick Reference (`INSTALL_AGENT.md`)

When an English-speaking user asks you to install **Codex Bridge** automatically:
1. **Pre-check**: Confirm Windows + Python `>= 3.11` (`python --version`), and check `codex --version` / `codex login status` (continue installation even if not yet logged in, and remind the user to run `codex login` at the end if needed).
2. **Clone / Pull**: Clone `https://github.com/zhengchenghui/antigravity-codex-bridge.git` into `$HOME\.gemini\antigravity\sources\antigravity-codex-bridge` (unless already inside the repository root).
3. **Install**: Run `powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1` without modifying any other user plugins, credentials, or active sessions.
4. **Verify & Report**: Confirm `$HOME\.gemini\config\plugins\codex-bridge\plugin.json` and `mcp_config.json` exist, run `.\.venv\Scripts\python.exe -m unittest tests/test_antigravity_quota.py -v`, and share `[Codex Bridge](customization://codex-bridge)` along with 1–2 starter prompts.
