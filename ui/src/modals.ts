import type {
  AvailableModel, BackupDrawerState, BurnCurveModalState, CheckItem, ConfirmModalDraft, ContinueDraft, CustomSelectOpt,
  DashboardState, GitStateInfo, ProjectEditorDraft, ProjectItem, QuickDispatchDraft,
} from "./types";
import {
  buildEffortSelectOptions, buildModelSelectOptions, esc, fmtCountdown, fmtDateTime, fmtDurationShort,
  fmtMoney, fmtTokens, readCommaList, renderCustomSelect, splitCmdInput,
} from "./utils";

export const CONTINUE_PRESETS = [
  { label: "修复失败自检", feedback: "请根据失败自检的日志修复问题，并重新运行相关检查。" },
  { label: "继续未完成工作", feedback: "请继续完成上一轮尚未完成的工作，并验证结果。" },
  { label: "审查本轮改动", feedback: "请审查上一轮的改动，修复发现的问题，并补充必要的验证。" },
];

export interface CommandPaletteEntry {
  id: string;
  title: string;
  subtitle: string;
  shortcut?: string;
  action: string;
  arg?: string;
}

export function renderContinueModal(
  draft: ContinueDraft,
  models: AvailableModel[],
  defaultModel: string,
  effortCap: string,
  openId: string | null,
  busy: boolean
): string {
  const modelOpts = buildModelSelectOptions(models, {
    inheritLabel: "沿用项目/全局默认模型",
    fallbackModel: defaultModel,
    currentValue: draft.model,
  });
  const effortOpts = buildEffortSelectOptions(models, draft.model, draft.effort, {
    inheritLabel: "沿用默认思考深度",
    fallbackModel: defaultModel,
    effortCap,
  });
  return `
    <dialog id="continue-modal" class="cb-dialog continue-modal" closedby="any" aria-labelledby="continue-title">
      <div class="card-header">
        <div>
          <h2 id="continue-title" class="card-title">继续上一轮</h2>
          <div class="muted">${esc(draft.projectId)} · <span class="mono">${esc(draft.taskId)}</span> · <span class="kbd">Ctrl+Enter</span> 提交</div>
        </div>
        <button type="button" class="btn" data-action="close-continue" ${busy ? "disabled" : ""}>关闭</button>
      </div>
      <div class="quick-feedback" aria-label="快捷指令">
        ${CONTINUE_PRESETS.map(({ label }, index) =>
          `<button type="button" class="mini-pill" data-action="continue-preset" data-index="${index}" ${busy ? "disabled" : ""}>${esc(label)}</button>`
        ).join("")}
      </div>
      <div class="field">
        <label for="continue-feedback">修复意见</label>
        <textarea id="continue-feedback" rows="5" placeholder="填写本轮要修复或继续的内容" autofocus ${busy ? "readonly" : ""}>${esc(draft.feedback)}</textarea>
      </div>
      <div class="form-grid" style="margin-top:10px">
        <div class="field">
          <label for="c-model-select">本轮模型</label>
          ${renderCustomSelect("c-model-select", modelOpts, draft.model, { full: true, openId, disabled: busy })}
        </div>
        <div class="field">
          <label for="c-effort-select">本轮思考深度</label>
          ${renderCustomSelect("c-effort-select", effortOpts, draft.effort, { full: true, openId, disabled: busy })}
        </div>
      </div>
      ${draft.error ? `<div class="banner error continue-error" role="alert">${esc(draft.error)}</div>` : ""}
      <div class="actions-row">
        <button type="button" class="btn primary" data-action="submit-continue" ${busy ? "disabled" : ""}>
          ${busy ? "正在提交…" : "提交并继续"}
        </button>
        <button type="button" class="btn" data-action="close-continue" ${busy ? "disabled" : ""}>取消</button>
      </div>
    </dialog>
  `;
}

const CHECK_PRESETS: Array<CustomSelectOpt & { argv?: string[] }> = [
  { value: "none", label: "不自动跑检查（默认）", sub: "Codex 改完就汇报，插件不额外跑测试或编译。" },
  { value: "py_unittest", label: "Python 单元测试", sub: "改完自动查找并运行项目里的 unittest 测试。", argv: ["python", "-m", "unittest", "discover", "-v"] },
  { value: "py_pytest", label: "Python Pytest 测试", sub: "改完自动运行项目里的 Pytest 测试，只显示简要结果。", argv: ["pytest", "-q"] },
  { value: "node_test", label: "前端 / Node 测试", sub: "改完自动运行项目配置的 npm 测试。", argv: ["npm.cmd", "test"] },
  { value: "node_build", label: "前端 / Node 编译打包检查", sub: "改完自动打包一次，看看项目能不能正常编译。", argv: ["npm.cmd", "run", "build"] },
  { value: "custom", label: "自定义检查命令（高级）", sub: "自己填写要运行的命令，再选哪些检查每次都要跑。" },
];

const SECRET_IGNORE_PATTERNS = [".git", ".env", ".env.*", "*.pem", "*.key"];
const STANDARD_IGNORE_PATTERNS = ["node_modules", ".venv", "__pycache__", ...SECRET_IGNORE_PATTERNS, "dist", "build"];
export const IGNORE_PRESETS: Array<CustomSelectOpt & { patterns?: string[] }> = [
  { value: "standard", label: "通用推荐（默认）", sub: "跳过依赖、编译产物、Git 记录和可能存有密码的文件。", patterns: STANDARD_IGNORE_PATTERNS },
  { value: "secrets_only", label: "仅跳过密码与敏感文件", sub: "跳过 Git 记录、环境变量文件和密钥，依赖和编译产物照常复制。", patterns: SECRET_IGNORE_PATTERNS },
  { value: "strict_clean", label: "极速精简（跳过大文件与缓存）", sub: "在通用规则上再跳过 MP4 视频、ZIP 压缩包、日志、缓存和测试覆盖率报告。", patterns: [...STANDARD_IGNORE_PATTERNS, "*.mp4", "*.zip", "*.log", ".cache", "coverage"] },
  { value: "custom", label: "自定义跳过规则（高级）", sub: "自己填写要跳过的文件名、文件夹名或通配规则。" },
];

export const PREP_PRESETS: Array<CustomSelectOpt & { commands?: string[][] }> = [
  { value: "none", label: "不需要（默认，绝大多数项目选这个）", sub: "直接复制代码开始修改，不额外安装依赖。", commands: [] },
  { value: "npm_ci", label: "前端离线恢复依赖", sub: "按项目锁定的版本从本机 npm 缓存安装依赖，需要提前下载过。", commands: [["npm.cmd", "ci", "--offline"]] },
  { value: "pnpm_offline", label: "PNPM 离线恢复依赖", sub: "从本机 PNPM 缓存安装依赖，需要提前下载过。", commands: [["pnpm.cmd", "install", "--offline"]] },
  { value: "custom", label: "自定义初始化命令（高级）", sub: "直接输入一行初始化命令（或 JSON 二维数组）。" },
];

function renderProjectPreset(id: string, label: string, options: CustomSelectOpt[], value: string, openId: string | null): string {
  const selected = options.find((option) => option.value === value);
  return `
    <div class="field full">
      <label for="${id}">${label}</label>
      ${renderCustomSelect(id, options, value, { full: true, openId })}
      <div class="field-help">${esc(selected?.sub)}</div>
    </div>
  `;
}

export function renderProjectEditor(
  editingProject: ProjectEditorDraft,
  models: AvailableModel[],
  defaultModel: string,
  effortCap: string,
  busy: boolean,
  openId: string | null,
  gitInfo?: GitStateInfo | null
): string {
  const { checkPreset, ignorePreset, prepPreset, detectedProfile, detectBusy } = editingProject;
  const checkRowsHtml = checkPreset === "custom" ? editingProject.checks_rows
    .map(
      (row, idx) => `
    <div class="check-row">
      <input type="text" data-chk-id="${idx}" placeholder="检查名称 (如 unit)" value="${esc(row.id)}" />
      <input type="text" data-chk-cmd="${idx}" class="mono" placeholder="直接输入命令，如 python -m unittest discover -v" value="${esc(row.cmd)}" />
      <input type="number" data-chk-timeout="${idx}" min="5" value="${esc(row.timeout)}" />
      <button class="btn danger" data-action="rm-check" data-idx="${idx}">删除</button>
    </div>
  `
    )
    .join("") : "";

  const resolvedProjModel = editingProject.codex_model || defaultModel;
  const gitBanner = gitInfo?.is_git
    ? gitInfo.hazards.length
      ? `<div class="banner warning" style="margin-top:8px"><span>${esc(gitInfo.warning)}</span></div>`
      : `<div class="muted" style="margin-top:4px">Git 分支：<span class="mono">${esc(gitInfo.branch || "detached")}</span>（只读探测，未启动 git 进程）</div>`
    : "";

  const detectHtml = detectedProfile
    ? `
      <div class="detect-banner">
        <div class="detect-head">
          <div>
            <strong>环境自动探测结果</strong>
            ${detectedProfile.stacks.length
              ? detectedProfile.stacks.map((st) => `<span class="badge info">${esc(st)}</span>`).join(" ")
              : '<span class="badge">未识别特定技术栈</span>'}
            ${detectedProfile.venv_python ? '<span class="badge ok">已发现虚拟环境</span>' : ""}
          </div>
          ${detectedProfile.recommended_checks.length > 0 || detectedProfile.recommended_ignore_preset !== ignorePreset
            ? `<button type="button" class="btn primary" data-action="apply-detected-profile" ${busy ? "disabled" : ""}>一键启用推荐检查与忽略规则</button>`
            : ""}
        </div>
        ${detectedProfile.recommended_checks.length > 0
          ? `<div class="detect-checks">${detectedProfile.recommended_checks
              .map((c) => `<div class="detect-check-row"><span class="badge ok">${esc(c.check_id)}</span><span>${esc(c.label)}</span><code class="mono">${esc(c.argv.join(" "))}</code></div>`)
              .join("")}</div>`
          : '<div class="muted" style="margin-top:6px">已扫描目录，未发现常见测试或构建脚本入口，可保持当前设置或手动添加检查命令。</div>'}
      </div>
    `
    : "";

  return `
    <div class="card" style="border-color:var(--cb-accent);margin-bottom:12px">
      <div class="card-header">
        <span class="card-title">${editingProject.isNew ? "添加其他本地文件夹" : `修改文件夹设置：${esc(editingProject.project_id)}`}</span>
        <button class="btn" data-action="close-proj-editor">收起</button>
      </div>
      <div class="form-grid">
        <div class="field full">
          <label>电脑里的文件夹位置</label>
          <div class="path-pick-row">
            <input id="f-root" type="text" class="mono" value="${esc(editingProject.root_dir)}" placeholder="点击右侧按钮选择电脑里的文件夹…" />
            <button type="button" class="btn primary" data-action="pick-folder" ${busy ? "disabled" : ""}>浏览选择文件夹…</button>
            <button type="button" class="btn" data-action="detect-project" ${busy || detectBusy ? "disabled" : ""}>${detectBusy ? "探测中…" : "自动探测项目命令"}</button>
          </div>
          <div class="field-help">直接点击「浏览选择文件夹…」在系统窗口中点选即可，选中后会自动扫描技术栈与测试脚本。</div>
          ${gitBanner}
          ${detectHtml}
        </div>
        <div class="field">
          <label>项目代号</label>
          <input id="f-pid" type="text" class="mono" value="${esc(editingProject.project_id)}" ${editingProject.isNew ? "" : "readonly"} placeholder="选完文件夹会自动生成，例如 my_app" />
          <div class="field-help">给这个文件夹起个好记的简称；需要固定指定它时跟当前 Antigravity 主控模型提这个代号就行。</div>
        </div>
        <div class="field">
          <label for="f-timeout">项目单轮超时上限（秒，可选）</label>
          <input id="f-timeout" type="number" min="10" step="1" value="${esc(editingProject.timeout_seconds)}" placeholder="留空沿用全局超时" />
          <div class="field-help">大型测试仓库建议设 600 秒以上，留空继承全局默认超时。</div>
        </div>
        ${renderProjectPreset("f-check-preset", "改完后自动检查什么？", CHECK_PRESETS, checkPreset, openId)}
        ${checkPreset === "custom" ? `
          <div class="field full">
            <label>自定义检查命令列表（检查名 / 直接输入命令 / 最长等待秒数）</label>
            ${checkRowsHtml}
            <div><button class="btn" data-action="add-check">+ 添加一条检查命令</button></div>
          </div>
          <div class="field full">
            <label for="f-req-checks">必跑检查名称（可选）</label>
            <input id="f-req-checks" type="text" class="mono" value="${esc(editingProject.required_checks_text)}" placeholder="例如 unit, lint" />
            <div class="field-help">填上面登记的检查名，用逗号隔开。留空时，插件不会要求每次都跑检查。</div>
          </div>
        ` : ""}
        ${renderProjectPreset("f-ignore-preset", "复制副本时跳过哪些文件？", IGNORE_PRESETS, ignorePreset, openId)}
        ${ignorePreset === "custom" ? `
          <div class="field full">
            <label for="f-ignore">自定义跳过规则</label>
            <input id="f-ignore" type="text" class="mono" value="${esc(editingProject.ignore_patterns_text)}" />
            <div class="field-help">用逗号隔开。比如 .env 跳过同名文件，*.log 跳过所有以 .log 结尾的文件。</div>
          </div>
        ` : ""}
        ${renderProjectPreset("f-prep-preset", "建副本前是否先准备依赖？", PREP_PRESETS, prepPreset, openId)}
        ${prepPreset === "custom" ? `
          <div class="field full">
            <label for="f-prep">自定义初始化命令（直接输入命令行或 JSON 数组）</label>
            <input id="f-prep" type="text" class="mono" value="${esc(editingProject.prep_commands_json)}" placeholder="例如 npm.cmd ci --offline" />
            <div class="field-help">可直接输入一行命令（如 npm.cmd ci --offline），多条命令可用 JSON 二维数组。</div>
          </div>
        ` : ""}

        <div class="field full section-divider">
          <div style="font-weight:650;font-size:12.5px">专属引擎策略与规范提示词（可选，留空继承全局）</div>
          <div class="field-help">可以为写文档与重度开发类项目分别设置模型、思考深度、与长期规范约束。</div>
        </div>
        <div class="field">
          <label for="p-model-select">专属模型</label>
          ${renderCustomSelect(
            "p-model-select",
            buildModelSelectOptions(models, {
              inheritLabel: "沿用全局默认模型",
              fallbackModel: resolvedProjModel,
              currentValue: editingProject.codex_model,
            }),
            editingProject.codex_model,
            { full: true, openId, disabled: busy }
          )}
        </div>
        <div class="field">
          <label for="p-effort-select">专属思考深度</label>
          ${renderCustomSelect(
            "p-effort-select",
            buildEffortSelectOptions(models, editingProject.codex_model, editingProject.reasoning_effort, {
              inheritLabel: "沿用全局默认思考深度",
              fallbackModel: resolvedProjModel,
              effortCap,
            }),
            editingProject.reasoning_effort,
            { full: true, openId, disabled: busy }
          )}
        </div>
        <div class="field full">
          <label for="f-instructions">项目规范与附加提示词（仅首轮派发自动注入）</label>
          <textarea id="f-instructions" rows="3" maxlength="4000" placeholder="例如：始终保留现有注释并使用中文描述；禁止修改对外导出函数签名。">${esc(editingProject.custom_instructions)}</textarea>
        </div>
      </div>
      <div class="actions-row">
        <button class="btn primary" data-action="save-proj" ${busy ? "disabled" : ""}>保存项目并立即生效</button>
        <button class="btn" data-action="close-proj-editor">取消</button>
      </div>
    </div>
  `;
}

function formatPlainCmd(argv: string[]): string {
  return argv.map((part) => (/[\s"]/.test(part) ? JSON.stringify(part) : part)).join(" ");
}

function inferCheckPreset(proj?: ProjectItem): string {
  if (!proj) return "none";
  const entries = Object.entries(proj.checks);
  if (entries.length === 0 && proj.required_checks.length === 0) return "none";
  if (entries.length === 1 && proj.required_checks.length === 1) {
    const [[id, check]] = entries;
    if (id === proj.required_checks[0]) {
      const argv = JSON.stringify(check.argv);
      return CHECK_PRESETS.find((option) => JSON.stringify(option.argv) === argv)?.value ?? "custom";
    }
  }
  return "custom";
}

export function createProjectDraft(proj?: ProjectItem): ProjectEditorDraft {
  const ignorePatterns = proj?.ignore_patterns ?? STANDARD_IGNORE_PATTERNS;
  const sortedPatterns = JSON.stringify([...ignorePatterns].sort());
  const prepCmds = proj?.prep_commands ?? [];
  const prepJson = JSON.stringify(prepCmds);
  const prepDisplay = prepCmds.length === 1 ? formatPlainCmd(prepCmds[0]) : prepJson;
  return {
    isNew: !proj,
    project_id: proj?.project_id ?? "",
    root_dir: proj?.root_dir ?? "",
    original: proj,
    checkPreset: inferCheckPreset(proj),
    ignorePreset: IGNORE_PRESETS.find((option) =>
      option.patterns && JSON.stringify([...option.patterns].sort()) === sortedPatterns
    )?.value ?? "custom",
    prepPreset: PREP_PRESETS.find((option) => JSON.stringify(option.commands) === prepJson)?.value ?? "custom",
    ignore_patterns_text: ignorePatterns.join(", "),
    prep_commands_json: prepDisplay,
    required_checks_text: proj?.required_checks.join(", ") ?? "",
    checks_rows: Object.entries(proj?.checks ?? {}).map(([id, c]) => ({
      id,
      cmd: formatPlainCmd(c.argv),
      timeout: c.timeout_seconds,
    })),
    detectedProfile: null,
    detectBusy: false,
    codex_model: proj?.codex_model ?? "",
    reasoning_effort: proj?.reasoning_effort ?? "",
    timeout_seconds: proj?.timeout_seconds != null ? String(proj.timeout_seconds) : "",
    custom_instructions: proj?.custom_instructions ?? "",
  };
}

export function getProjectChecks(project: ProjectEditorDraft): Pick<ProjectItem, "checks" | "required_checks"> {
  const { checkPreset, original } = project;
  if (checkPreset === "none") return { checks: {}, required_checks: [] };
  if (checkPreset !== "custom") {
    if (original && checkPreset === inferCheckPreset(original)) {
      return { checks: original.checks, required_checks: original.required_checks };
    }
    const argv = CHECK_PRESETS.find((option) => option.value === checkPreset)?.argv;
    if (!argv) throw new Error("请选择一个有效的检查预设。");
    const id = checkPreset === "py_unittest" ? "unit" : checkPreset;
    return { checks: { [id]: { argv, timeout_seconds: 60 } }, required_checks: [id] };
  }

  const checks: Record<string, CheckItem> = Object.create(null);
  for (const row of project.checks_rows) {
    const id = row.id.trim();
    const argv = splitCmdInput(row.cmd);
    if (!id && argv.length === 0) continue;
    if (!id || argv.length === 0) throw new Error("每条检查命令的名称和执行命令都不能留空。");
    checks[id] = { argv, timeout_seconds: Math.max(5, Number(row.timeout || 60)) };
  }
  return { checks, required_checks: readCommaList(project.required_checks_text, original?.required_checks) };
}

export function syncProjectInputs(editingProject: ProjectEditorDraft | null): void {
  if (!editingProject) return;
  const pidEl = document.getElementById("f-pid") as HTMLInputElement | null;
  const rootEl = document.getElementById("f-root") as HTMLInputElement | null;
  const ignoreEl = document.getElementById("f-ignore") as HTMLInputElement | null;
  const reqEl = document.getElementById("f-req-checks") as HTMLInputElement | null;
  const prepEl = document.getElementById("f-prep") as HTMLInputElement | null;
  const toEl = document.getElementById("f-timeout") as HTMLInputElement | null;
  const instrEl = document.getElementById("f-instructions") as HTMLTextAreaElement | null;
  if (pidEl) editingProject.project_id = pidEl.value;
  if (rootEl) editingProject.root_dir = rootEl.value;
  if (ignoreEl) editingProject.ignore_patterns_text = ignoreEl.value;
  if (reqEl) editingProject.required_checks_text = reqEl.value;
  if (prepEl) editingProject.prep_commands_json = prepEl.value;
  if (toEl) editingProject.timeout_seconds = toEl.value;
  if (instrEl) editingProject.custom_instructions = instrEl.value;

  editingProject.checks_rows = editingProject.checks_rows.map((row, idx) => {
    const idEl = document.querySelector(`[data-chk-id="${idx}"]`) as HTMLInputElement | null;
    const cmdEl = document.querySelector(`[data-chk-cmd="${idx}"]`) as HTMLInputElement | null;
    const timeoutEl = document.querySelector(`[data-chk-timeout="${idx}"]`) as HTMLInputElement | null;
    return {
      id: idEl ? idEl.value : row.id,
      cmd: cmdEl ? cmdEl.value : row.cmd,
      timeout: timeoutEl ? Number(timeoutEl.value || 60) : row.timeout,
    };
  });
}

export function renderQuickDispatchModal(
  draft: QuickDispatchDraft,
  projects: ProjectItem[],
  models: AvailableModel[],
  defaultModel: string,
  effortCap: string,
  openId: string | null,
  busy: boolean
): string {
  const projectOpts: CustomSelectOpt[] = projects.map((p) => ({
    value: p.project_id,
    label: p.project_id,
    sub: p.root_dir,
  }));
  const selectedProj = projects.find((p) => p.project_id === draft.project_id);
  const effectiveDefaultModel = selectedProj?.codex_model || defaultModel;

  return `
    <dialog id="quick-dispatch-modal" class="cb-dialog modal-backdrop" closedby="any" aria-labelledby="qd-title">
      <div class="modal-panel modal-wide">
        <div class="card-header">
          <div>
            <h2 id="qd-title" class="card-title">快速派发任务</h2>
            <div class="muted">支持「隔离副本开发」或「只读零复制排查」，<span class="kbd">Ctrl+Enter</span> 立即派发。</div>
          </div>
          <button type="button" class="btn" data-action="close-quick-dispatch" ${busy ? "disabled" : ""}>关闭</button>
        </div>
        ${
          projects.length === 0
            ? `<div class="banner warning"><span>暂无已登记项目。请先前往「设置」添加文件夹，或让当前 Antigravity 对话模型首次派发自动接入。</span><button type="button" class="btn" data-action="close-quick-dispatch-to-settings">前往设置</button></div>`
            : `<div class="form-grid" style="margin-top:8px">
                 <div class="field">
                   <label for="qd-project">目标项目</label>
                   ${renderCustomSelect("qd-project", projectOpts, draft.project_id, { full: true, openId })}
                 </div>
                 <div class="field">
                   <label>执行安全模式</label>
                   <div class="mini-pills" role="group" aria-label="执行安全模式" style="height:34px">
                     <button type="button" class="mini-pill ${draft.mode === "write" ? "active" : ""}" data-action="qd-set-mode" data-mode="write" ${busy ? "disabled" : ""}>写入修改（隔离副本）</button>
                     <button type="button" class="mini-pill ${draft.mode === "read_only" ? "active" : ""}" data-action="qd-set-mode" data-mode="read_only" ${busy ? "disabled" : ""}>只读分析（零复制）</button>
                   </div>
                 </div>
                 <div class="field full">
                   <label for="qd-goal">任务目标</label>
                   <textarea id="qd-goal" rows="4" placeholder="${draft.mode === "read_only" ? "描述需要 Codex 排查、审计或解答的代码问题（只读不改文件）…" : "描述需要 Codex 完成的修改或排查目标…"}">${esc(draft.goal)}</textarea>
                 </div>
                 <div class="field full">
                   <label for="qd-accept">验收标准（可选，留空自动沿用任务目标）</label>
                   <textarea id="qd-accept" rows="2" placeholder="例如：单元测试全部通过，且保持现有外部接口不变。">${esc(draft.acceptance_criteria)}</textarea>
                 </div>
                 <div class="field">
                   <label for="qd-model-select">本次使用模型</label>
                   ${renderCustomSelect(
                     "qd-model-select",
                     buildModelSelectOptions(models, {
                       inheritLabel: "沿用项目/全局默认模型",
                       fallbackModel: effectiveDefaultModel,
                       currentValue: draft.model,
                     }),
                     draft.model,
                     { full: true, openId, disabled: busy }
                   )}
                 </div>
                 <div class="field">
                   <label for="qd-effort-select">本次思考深度</label>
                   ${renderCustomSelect(
                     "qd-effort-select",
                     buildEffortSelectOptions(models, draft.model, draft.reasoning_effort, {
                       inheritLabel: "沿用默认思考深度",
                       fallbackModel: effectiveDefaultModel,
                       effortCap,
                     }),
                     draft.reasoning_effort,
                     { full: true, openId, disabled: busy }
                   )}
                 </div>
                 <div class="field">
                   <label for="qd-timeout">单轮超时上限（秒，可选）</label>
                   <input id="qd-timeout" type="number" min="10" step="1" value="${esc(draft.timeout_seconds)}" placeholder="留空继承项目/全局配置" />
                 </div>
               </div>`
        }
        ${draft.error ? `<div class="banner error" style="margin-top:12px" role="alert">${esc(draft.error)}</div>` : ""}
        <div class="actions-row">
          ${projects.length > 0
            ? `<button type="button" class="btn primary" data-action="submit-quick-dispatch" ${busy ? "disabled" : ""}>${busy ? "正在派发…" : draft.mode === "read_only" ? "启动只读分析" : "立即后台派发"}</button>`
            : ""}
          <button type="button" class="btn" data-action="close-quick-dispatch" ${busy ? "disabled" : ""}>取消</button>
        </div>
      </div>
    </dialog>
  `;
}

export function renderBackupHistoryModal(drawer: BackupDrawerState, busy: boolean): string {
  const listHtml =
    drawer.backups.length === 0
      ? '<div class="muted" style="padding:18px 0;text-align:center">该项目暂无安全回写恢复点记录。</div>'
      : drawer.backups
          .map((item) => {
            const availablePaths = item.remaining_paths?.length ? item.remaining_paths : item.applied_files;
            const selectedSet = new Set(drawer.selectedByHistory[item.history_id] ?? availablePaths);
            const selectedCount = availablePaths.filter((p) => selectedSet.has(p)).length;
            const statusBadge = item.rolled_back_at
              ? '<span class="badge">已全部回退</span>'
              : !item.available
              ? '<span class="badge err">备份目录已被清理</span>'
              : item.rolled_back_paths?.length
              ? '<span class="badge warn">已局部回退</span>'
              : '<span class="badge ok">可安全回退</span>';

            const filesHtml = item.applied_files
              .map((rel) => {
                const alreadyRolled = item.rolled_back_paths?.includes(rel);
                const checked = !alreadyRolled && selectedSet.has(rel);
                return `
                  <label class="backup-file-row${alreadyRolled ? " rolled" : ""}">
                    ${item.can_rollback && !alreadyRolled
                      ? `<input type="checkbox" data-backup-file-chk="${esc(item.history_id)}" data-path="${esc(rel)}" ${checked ? "checked" : ""} ${busy ? "disabled" : ""} />`
                      : '<span class="backup-file-dot"></span>'}
                    <span class="mono">${esc(rel)}</span>
                    ${alreadyRolled ? '<span class="badge">已回退</span>' : ""}
                  </label>
                `;
              })
              .join("");

            return `
              <div class="backup-item">
                <div class="card-header" style="margin-bottom:6px">
                  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                    <strong>${esc(fmtDateTime(item.applied_at))}</strong>
                    <span class="badge mono">${esc(item.task_id)}</span>
                    ${item.partial ? '<span class="badge info">局部回写</span>' : '<span class="badge">整包回写</span>'}
                    ${statusBadge}
                  </div>
                  ${
                    item.can_rollback
                      ? `<button type="button" class="btn danger" data-action="rollback-history-item" data-hid="${esc(item.history_id)}" ${busy || selectedCount === 0 ? "disabled" : ""}>
                           ${selectedCount > 0 && selectedCount < availablePaths.length
                             ? `回退已选 (${selectedCount}/${availablePaths.length})`
                             : "回退此恢复点"}
                         </button>`
                      : ""
                  }
                </div>
                ${item.summary ? `<div class="muted" style="margin-bottom:6px">${esc(item.summary)}</div>` : ""}
                <div class="backup-files">${filesHtml || '<span class="muted">无文件清单记录</span>'}</div>
              </div>
            `;
          })
          .join("");

  return `
    <dialog id="backup-history-modal" class="cb-dialog modal-backdrop" closedby="any" aria-labelledby="bh-title">
      <div class="modal-panel modal-wide">
        <div class="card-header">
          <div>
            <h2 id="bh-title" class="card-title">项目恢复点时间轴：<span class="mono">${esc(drawer.projectId)}</span></h2>
            <div class="muted">按时间倒序列出该项目历次「安全回写原目录」生成的本地保底快照，支持整包或单文件逐级还原。</div>
          </div>
          <button type="button" class="btn" data-action="close-backup-drawer" ${busy ? "disabled" : ""}>关闭</button>
        </div>
        <div class="backup-list">${listHtml}</div>
      </div>
    </dialog>
  `;
}

export function renderConfirmModal(draft: ConfirmModalDraft, busy: boolean): string {
  const conflicts = draft.conflictPaths ?? [];
  const conflictHtml = conflicts.length > 0
    ? `<div class="conflict-box">
         <div class="conflict-title">检测到以下文件在回写后又发生过改动（共 ${conflicts.length} 个）：</div>
         <ul>${conflicts.map((p) => `<li class="mono">${esc(p)}</li>`).join("")}</ul>
       </div>`
    : "";

  return `
    <dialog id="confirm-modal" class="cb-dialog modal-backdrop confirm-layer" closedby="any" aria-labelledby="confirm-title">
      <div class="modal-panel confirm-panel">
        <div class="card-header">
          <h2 id="confirm-title" class="card-title">${esc(draft.title)}</h2>
          <button type="button" class="btn" data-action="confirm-modal-cancel" ${busy ? "disabled" : ""}>关闭</button>
        </div>
        <p class="confirm-message">${esc(draft.message)}</p>
        ${conflictHtml}
        <div class="actions-row">
          <button type="button" class="btn ${draft.danger ? "danger" : "primary"}" data-action="confirm-modal-ok" ${busy ? "disabled" : ""}>
            ${busy ? "正在执行…" : esc(draft.confirmLabel)}
          </button>
          <button type="button" class="btn" data-action="confirm-modal-cancel" ${busy ? "disabled" : ""}>取消</button>
        </div>
      </div>
    </dialog>
  `;
}

export function renderCommandPaletteModal(
  query: string,
  items: CommandPaletteEntry[],
  activeIdx: number
): string {
  const q = query.trim().toLowerCase();
  const matched = q
    ? items.filter(
        (it) => it.title.toLowerCase().includes(q) || it.subtitle.toLowerCase().includes(q)
      )
    : items;
  const rows = matched.length
    ? matched
        .slice(0, 14)
        .map((it, idx) => {
          const act = idx === Math.min(activeIdx, matched.length - 1);
          return `
            <button type="button" class="cmd-item${act ? " active" : ""}" data-action="${esc(it.action)}" data-arg="${esc(it.arg ?? "")}">
              <span>
                <span class="cmd-title">${esc(it.title)}</span>
                <span class="cmd-sub">${esc(it.subtitle)}</span>
              </span>
              ${it.shortcut ? `<span class="kbd">${esc(it.shortcut)}</span>` : ""}
            </button>
          `;
        })
        .join("")
    : '<div class="muted" style="padding:18px;text-align:center">未找到匹配指令</div>';

  return `
    <dialog id="cmd-palette-modal" class="cb-dialog modal-backdrop" closedby="any" aria-label="快捷命令面板">
      <div class="modal-panel cmd-panel">
        <div class="cmd-head">
          <input id="cmd-palette-input" type="search" value="${esc(query)}" placeholder="搜索页面、项目、体检或快捷操作…" autocomplete="off" autofocus />
          <button type="button" class="btn" data-action="close-cmd-palette">Esc</button>
        </div>
        <div class="cmd-list">${rows}</div>
      </div>
    </dialog>
  `;
}

export function renderShortcutsModal(): string {
  const rows = [
    ["1 / 2 / 3 / 4", "在 概览 / 请求事件 / 额度 / 设置 之间极速切换"],
    ["Ctrl + K", "打开全局命令面板，直达任意项目或快捷操作"],
    ["/", "跳到「请求事件」并聚焦关键词搜索框"],
    ["R", "立即刷新全盘遥测与双引擎额度快照"],
    ["F", "在差异审核面板中切换代码对比全屏模式"],
    ["Ctrl + Enter", "在派发 / 续轮弹窗内直接提交执行"],
    ["?", "打开或关闭本快捷键速查卡"],
    ["Esc", "关闭弹窗、命令面板、下拉菜单或退出全屏对比"],
  ];
  return `
    <dialog id="shortcuts-modal" class="cb-dialog modal-backdrop" closedby="any" aria-labelledby="sc-title">
      <div class="modal-panel">
        <div class="card-header">
          <div>
            <h2 id="sc-title" class="card-title">键盘快捷键速查</h2>
            <div class="muted">全站单手高频操作支持，输入框内及中文输入法选词期间自动静默让路。</div>
          </div>
          <button type="button" class="btn" data-action="close-shortcuts">关闭</button>
        </div>
        <div class="shortcuts-table">
          ${rows
            .map(
              ([k, desc]) =>
                `<div class="shortcut-row"><span class="kbd">${esc(k)}</span><span>${esc(desc)}</span></div>`
            )
            .join("")}
        </div>
      </div>
    </dialog>
  `;
}

export function renderBurnCurveModal(
  info: BurnCurveModalState,
  currency: string,
  fxRate: number
): string {
  const pts = info.curve || [];
  let svgHtml = '<div class="muted" style="padding:24px;text-align:center">暂无足够时序采样点（连续运行或刷新后自动累积走势）</div>';
  if (pts.length >= 2) {
    const w = 520;
    const h = 150;
    const padX = 12;
    const padY = 14;
    const minT = pts[0][0];
    const spanT = Math.max(1, pts[pts.length - 1][0] - minT);
    const coords = pts.map(([t, rem]) => {
      const x = padX + ((t - minT) / spanT) * (w - padX * 2);
      const y = padY + (1 - Math.max(0, Math.min(100, rem)) / 100) * (h - padY * 2);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    const firstX = coords[0].split(",")[0];
    const lastX = coords[coords.length - 1].split(",")[0];
    const areaD = `M ${coords[0]} L ${coords.slice(1).join(" L ")} L ${lastX},${h - padY} L ${firstX},${h - padY} Z`;
    svgHtml = `
      <svg viewBox="0 0 ${w} ${h}" class="burn-detail-svg" role="img" aria-label="额度消耗曲线">
        <defs>
          <linearGradient id="burn-grad-modal" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="var(--cb-accent)" stop-opacity="0.28"/>
            <stop offset="100%" stop-color="var(--cb-accent)" stop-opacity="0.02"/>
          </linearGradient>
        </defs>
        <line x1="${padX}" y1="${padY}" x2="${w - padX}" y2="${padY}" stroke="var(--cb-border)" stroke-dasharray="3 3" />
        <line x1="${padX}" y1="${h / 2}" x2="${w - padX}" y2="${h / 2}" stroke="var(--cb-border)" stroke-dasharray="3 3" />
        <line x1="${padX}" y1="${h - padY}" x2="${w - padX}" y2="${h - padY}" stroke="var(--cb-border)" />
        <path d="${areaD}" fill="url(#burn-grad-modal)" />
        <polyline points="${coords.join(" ")}" fill="none" stroke="var(--cb-accent)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
    `;
  }

  const cal = info.calibration;
  const calHtml = cal
    ? `<div class="burn-cal-grid">
         <div class="stat-pill">
           <span class="muted">校准置信度</span>
           <strong>${cal.confidence === "high" ? "高" : cal.confidence === "medium" ? "中" : "低"}${cal.clean_drop_pct ? ` (${cal.clean_drop_pct}% 净样本)` : ""}</strong>
         </div>
         <div class="stat-pill">
           <span class="muted">推算 100% 池容量</span>
           <strong>${cal.estimate_tokens ? fmtTokens(cal.estimate_tokens) : "—"} / ${cal.estimate_usd ? fmtMoney(cal.estimate_usd, currency, fxRate) : "—"}</strong>
         </div>
         <div class="stat-pill">
           <span class="muted">当前折合剩余</span>
           <strong>${cal.remaining_tokens ? fmtTokens(cal.remaining_tokens) : "—"} / ${cal.remaining_usd ? fmtMoney(cal.remaining_usd, currency, fxRate) : "—"}</strong>
         </div>
       </div>`
    : '<div class="muted" style="margin-top:8px">当前周期净用量不足 4%，继续积累几次干净调用后将自动标定 100% 满额等效容量。</div>';

  return `
    <dialog id="burn-curve-modal" class="cb-dialog modal-backdrop" closedby="any" aria-labelledby="bc-title">
      <div class="modal-panel modal-wide">
        <div class="card-header">
          <div>
            <h2 id="bc-title" class="card-title">${esc(info.title)}</h2>
            <div class="muted">${esc(info.subtitle)}</div>
          </div>
          <button type="button" class="btn" data-action="close-burn-curve">关闭</button>
        </div>
        <div class="burn-kpis">
          <div class="stat-pill"><span class="muted">当前剩余 / 已用</span><strong>${info.remainingPercent.toFixed(1)}% / ${info.usedPercent.toFixed(1)}%</strong></div>
          <div class="stat-pill"><span class="muted">近期瞬时燃速</span><strong>${info.burnPctPerHour != null ? `${info.burnPctPerHour}% / 小时` : "静默或不足样本"}</strong></div>
          <div class="stat-pill"><span class="muted">预计触顶时间</span><strong>${info.etaSeconds != null ? fmtDurationShort(info.etaSeconds) : "当前无明显消耗"}</strong></div>
          <div class="stat-pill"><span class="muted">重置倒计时</span><strong>${info.isStale ? "待下轮同步刷新" : fmtCountdown(info.resetsAt) || "—"}</strong></div>
        </div>
        <div class="burn-svg-box">${svgHtml}</div>
        ${calHtml}
      </div>
    </dialog>
  `;
}

