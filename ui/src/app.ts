import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import { z } from "zod";

import {
  CONTINUE_PRESETS, createProjectDraft, getProjectChecks, IGNORE_PRESETS, PREP_PRESETS,
  renderBackupHistoryModal, renderBurnCurveModal, renderCommandPaletteModal, renderConfirmModal,
  renderContinueModal, renderQuickDispatchModal, renderShortcutsModal,
  syncProjectInputs, type CommandPaletteEntry,
} from "./modals";
import {
  agyMinRemain, filterEventsByRange, getFilteredEvents, HEALTH_CHECKS, pickAgyAccount,
  renderEngineIcon, renderEventsTab, renderOverviewTab, renderQuotaTab, renderSettingsTab, renderSkeletonShell,
  type ModelEffortSortKey, type SettingsDraftState, type UiRenderContext,
} from "./render_sections";
import type {
  BackupDrawerState, BackupHistoryItem, BurnCurveModalState, CleanupMode, ConfirmModalDraft,
  ContinueDraft, DashboardState, DetectedProfile, EventFilter, EventItem, EventTimeWindow,
  HealthCheckId, HealthReport, JobProgress, MetricMode, OverviewEngineFilter, ProjectEditorDraft,
  ProjectItem, QuickDispatchDraft, RangeFilter, SettingsSubTab, TabName, TaskDetail,
} from "./types";
import {
  copyTextSafe, esc, fmtDateTime, fmtElapsed, isActiveJob, livePhaseText,
  parseArgsJson, positionFloatingMenu, readCommaList, splitCmdInput, statusBadgeHtml,
} from "./utils";
import { type DiffViewMode } from "./diff_viewer";
import {
  animateTelemetryCounters, initKineticEngine, isMotionPaused, runDirectionalTabTransition,
  setBridgeActivity, setMotionPaused, syncNavIndicator, toggleMotionPaused, triggerSynapticPulse,
} from "./kinetic";
import {
  playDispatchPulse, playErrorChime, playHoverTick, playSuccessChime, playTabGlide,
  setSoundEnabled, unlockAudio,
} from "./sound";
import {
  buildEventsCsv, buildTelemetryJsonBundle, buildWeeklyMarkdownReport, downloadCsvFile, downloadTextFile,
} from "./export";

const TAB_ORDER: TabName[] = ["overview", "events", "quota", "settings"];
const EVENTS_PAGE_SIZE = 20;
const RANGE_LABELS: Record<RangeFilter, string> = {
  quota_cycle: "本轮周限额内用量",
  "7d": "最近 7 天",
  "30d": "最近 30 天",
  all: "全部历史",
};

const AuxPaneResultSchema = z.object({ isError: z.boolean().optional() }).passthrough();
const app = new App({ name: "Codex Bridge", version: "2.0.0" }, {});

let state: DashboardState | null = null;
let activeTab: TabName = "overview";
let rangeFilter: RangeFilter = "7d";
let ovEngineFilter: OverviewEngineFilter = "all";
let heatmapMetric: MetricMode = "tokens";
let projectMetric: MetricMode = "tokens";
let hourlyMetric: MetricMode = "requests";
let ovProjectFilter = "all";
let ovModelFilter = "all";
let meSortKey: ModelEffortSortKey = "requests";
let meSortAsc = false;

let eventFilter: EventFilter = "all";
let eventProjectFilter = "all";
let eventSearchQuery = "";
let eventTimeWindow: EventTimeWindow | null = null;
let eventVisibleLimit = EVENTS_PAGE_SIZE;
let eventCompactMode = false;
let eventGroupByTask = false;

let quotaDisplayMode: "remaining" | "used" = "remaining";
let selectedAgyEmail = "";
let settingsSubTab: SettingsSubTab = "workspace";
let settingsSearch = "";
let configImportText = "";

let openSelectId: string | null = null;
let busy = false;
let healthReport: HealthReport | null = null;
let stateRevision = 0;
let stageShouldEnter = true;
let pollTimer: number | undefined;
let liveTimer: number | undefined;
let searchDebounceTimer: number | undefined;
let polling = false;
let refreshingDetail = false;
let pendingRender = false;
const lastKnownJobStatuses = new Map<string, string>();

interface ToastItem {
  id: number;
  kind: "success" | "error";
  text: string;
  durationMs: number;
  remainingMs: number;
  startedAt: number;
  paused: boolean;
  timerId?: number;
  undoLabel?: string;
  onUndo?: () => Promise<void>;
}
const toastItems: ToastItem[] = [];
let nextToastId = 1;

let settingsDraft: SettingsDraftState | null = null;

let editingProject: ProjectEditorDraft | null = null;
let continueDraft: ContinueDraft | null = null;
let continueTriggerJobId: string | null = null;
let quickDispatchDraft: QuickDispatchDraft | null = null;
let backupDrawer: BackupDrawerState | null = null;
let confirmModalDraft: ConfirmModalDraft | null = null;
let burnCurveModal: BurnCurveModalState | null = null;
let cmdPaletteOpen = false;
let cmdPaletteQuery = "";
let cmdPaletteIdx = 0;
let shortcutsModalOpen = false;

let selectedTaskDetail: TaskDetail | null = null;
let selectedDetailJobId: string | null = null;
let diffViewMode: DiffViewMode = "unified";
let diffActivePath: string | null = null;
let diffSelectedPaths = new Set<string>();
let diffReviewedPaths = new Set<string>();
let diffFilterText = "";
let diffSoftWrap = false;
let diffFullscreen = false;

// =========================================================================
// Warm-Delay Top-Layer Tooltip Engine
// =========================================================================
let tipHoverTimer: number | undefined;
let tipLastClosedAt = 0;

function hideTooltip(): void {
  if (tipHoverTimer !== undefined) {
    window.clearTimeout(tipHoverTimer);
    tipHoverTimer = undefined;
  }
  const tip = document.getElementById("cb-tooltip");
  if (!tip) return;
  if (!tip.hidden) tipLastClosedAt = Date.now();
  tip.hidden = true;
  if (typeof (tip as any).hidePopover === "function") {
    try {
      (tip as any).hidePopover();
    } catch {
      // Ignore if not open as popover
    }
  }
}

function showTooltipNow(targetEl: HTMLElement, clientX?: number, clientY?: number): void {
  const tip = document.getElementById("cb-tooltip");
  const text = targetEl.getAttribute("data-tip")?.trim();
  if (!tip || !text) {
    hideTooltip();
    return;
  }
  tip.textContent = text;
  if (typeof (tip as any).showPopover === "function" && targetEl.closest("dialog[open]")) {
    try {
      tip.setAttribute("popover", "manual");
      (tip as any).showPopover();
    } catch {
      // Ignore if unsupported
    }
  }
  tip.hidden = false;
  const pad = 8;
  const tipRect = tip.getBoundingClientRect();
  const anchorRect = targetEl.getBoundingClientRect();
  const vw = window.innerWidth || document.documentElement.clientWidth;
  const vh = window.innerHeight || document.documentElement.clientHeight;
  let x = clientX !== undefined ? clientX + 12 : anchorRect.left + anchorRect.width / 2 - tipRect.width / 2;
  let y = clientY !== undefined ? clientY - tipRect.height - 12 : anchorRect.top - tipRect.height - 8;
  if (y < pad) y = (clientY !== undefined ? clientY + 18 : anchorRect.bottom + 8);
  x = Math.max(pad, Math.min(vw - tipRect.width - pad, x));
  y = Math.max(pad, Math.min(vh - tipRect.height - pad, y));
  tip.style.left = `${Math.round(x)}px`;
  tip.style.top = `${Math.round(y)}px`;
}

function scheduleTooltip(targetEl: HTMLElement, clientX?: number, clientY?: number): void {
  if (tipHoverTimer !== undefined) {
    window.clearTimeout(tipHoverTimer);
    tipHoverTimer = undefined;
  }
  const isWarm = Date.now() - tipLastClosedAt < 450;
  if (isWarm) {
    showTooltipNow(targetEl, clientX, clientY);
    return;
  }
  tipHoverTimer = window.setTimeout(() => {
    tipHoverTimer = undefined;
    if (targetEl.isConnected) showTooltipNow(targetEl, clientX, clientY);
  }, 180);
}

// =========================================================================
// State Sync & Settings Helpers
// =========================================================================
function buildSettingsPayload(
  s: DashboardState["settings"],
  overrides: Partial<Record<string, unknown>> = {}
): Record<string, unknown> {
  return {
    codex_exe: s.codex_exe,
    codex_model: s.codex_model,
    reasoning_effort: s.reasoning_effort,
    ignore_user_config: s.ignore_user_config,
    default_wait_seconds: s.default_wait_seconds,
    max_wait_seconds: s.max_wait_seconds,
    default_job_timeout_seconds: s.default_job_timeout_seconds,
    max_result_bytes: s.max_result_bytes,
    auto_use_active_workspace: s.auto_use_active_workspace,
    idle_timeout_seconds: s.idle_timeout_seconds,
    max_retained_tasks: s.max_retained_tasks,
    max_retained_backups: s.max_retained_backups,
    sound_enabled: s.sound_enabled,
    motion_enabled: s.motion_enabled ?? true,
    currency: "USD",
    fx_rate_cny: s.fx_rate_cny ?? 7.25,
    allow_model_override: s.allow_model_override ?? true,
    max_reasoning_effort: s.max_reasoning_effort ?? "",
    antigravity_plan_tier: s.antigravity_plan_tier ?? "",
    ...overrides,
  };
}

function initSettingsDraftFromState(s: DashboardState): void {
  const models = s.available_models || [];
  const currentModel = s.settings.codex_model || "";
  const matched = models.find((m) => m.slug === currentModel);
  const isCustom = Boolean(currentModel && !matched);
  settingsDraft = {
    codex_exe: s.settings.codex_exe,
    model_select: isCustom ? "__custom__" : currentModel,
    model_custom: isCustom ? currentModel : "",
    reasoning_effort: s.settings.reasoning_effort || "medium",
    ignore_user_config: Boolean(s.settings.ignore_user_config),
    auto_use_active_workspace: Boolean(s.settings.auto_use_active_workspace ?? true),
    default_wait_seconds: String(s.settings.default_wait_seconds),
    max_wait_seconds: String(s.settings.max_wait_seconds),
    default_job_timeout_seconds: String(s.settings.default_job_timeout_seconds),
    max_result_bytes: String(s.settings.max_result_bytes),
    idle_timeout_seconds: String(s.settings.idle_timeout_seconds ?? 120),
    max_retained_tasks: s.settings.max_retained_tasks ?? 15,
    max_retained_backups: s.settings.max_retained_backups ?? 30,
    sound_enabled: s.settings.sound_enabled ?? true,
    motion_enabled: s.settings.motion_enabled ?? true,
    allow_model_override: s.settings.allow_model_override ?? true,
    max_reasoning_effort: s.settings.max_reasoning_effort || "",
  };
}

function getSettingsDraft(s: DashboardState): SettingsDraftState {
  if (!settingsDraft) initSettingsDraftFromState(s);
  return settingsDraft!;
}

function syncSettingsDraftFromDom(): void {
  if (!settingsDraft) return;
  const valOf = (id: string) => (document.getElementById(id) as HTMLInputElement | null)?.value;
  const exe = valOf("s-codex-exe");
  const cust = valOf("s-model-custom");
  const defW = valOf("s-def-wait");
  const maxW = valOf("s-max-wait");
  const to = valOf("s-timeout");
  const bytes = valOf("s-max-bytes");
  const idle = valOf("s-idle-timeout");
  if (exe !== undefined) settingsDraft.codex_exe = exe;
  if (cust !== undefined) settingsDraft.model_custom = cust;
  if (defW !== undefined) settingsDraft.default_wait_seconds = defW;
  if (maxW !== undefined) settingsDraft.max_wait_seconds = maxW;
  if (to !== undefined) settingsDraft.default_job_timeout_seconds = to;
  if (bytes !== undefined) settingsDraft.max_result_bytes = bytes;
  if (idle !== undefined) settingsDraft.idle_timeout_seconds = idle;
}

function isSettingsDirty(s: DashboardState): boolean {
  if (!settingsDraft) return false;
  const st = s.settings;
  const resolvedModel = settingsDraft.model_select === "__custom__" ? settingsDraft.model_custom.trim() : settingsDraft.model_select;
  return (
    settingsDraft.codex_exe !== (st.codex_exe || "") ||
    resolvedModel !== (st.codex_model || "") ||
    settingsDraft.reasoning_effort !== (st.reasoning_effort || "medium") ||
    settingsDraft.ignore_user_config !== Boolean(st.ignore_user_config) ||
    settingsDraft.default_wait_seconds !== String(st.default_wait_seconds) ||
    settingsDraft.max_wait_seconds !== String(st.max_wait_seconds) ||
    settingsDraft.default_job_timeout_seconds !== String(st.default_job_timeout_seconds) ||
    settingsDraft.max_result_bytes !== String(st.max_result_bytes) ||
    settingsDraft.idle_timeout_seconds !== String(st.idle_timeout_seconds ?? 120) ||
    settingsDraft.max_retained_tasks !== (st.max_retained_tasks ?? 15) ||
    settingsDraft.max_retained_backups !== (st.max_retained_backups ?? 30) ||
    settingsDraft.allow_model_override !== Boolean(st.allow_model_override ?? true) ||
    settingsDraft.max_reasoning_effort !== (st.max_reasoning_effort || "")
  );
}

function updateUnsavedBarDom(): void {
  const bar = document.getElementById("unsaved-bar");
  if (!bar || !state) return;
  bar.hidden = activeTab !== "settings" || !isSettingsDirty(state);
}

function applyIncomingState(nextState: DashboardState, notifySound: boolean): void {
  const soundOn = Boolean(nextState.settings?.sound_enabled ?? true);
  const motionOn = Boolean(nextState.settings?.motion_enabled ?? true);
  setSoundEnabled(soundOn);
  setMotionPaused(!motionOn);
  setBridgeActivity(nextState.stats?.active_count ?? 0);
  const shouldPlay = notifySound && soundOn;
  let chime: "ok" | "err" | null = null;
  for (const ev of nextState.events ?? []) {
    const prev = lastKnownJobStatuses.get(ev.job_id);
    if (prev && isActiveJob(prev) && !isActiveJob(ev.status)) {
      chime = ev.status === "completed" ? (chime ?? "ok") : "err";
    }
    lastKnownJobStatuses.set(ev.job_id, ev.status);
  }
  state = nextState;
  if (!settingsDraft || !isSettingsDirty(nextState)) {
    initSettingsDraftFromState(nextState);
  }
  if (chime === "ok") {
    triggerSynapticPulse("ok");
    if (shouldPlay) playSuccessChime();
  } else if (chime === "err") {
    triggerSynapticPulse("err");
    if (shouldPlay) playErrorChime();
  }
}

function switchTab(nextTab: TabName, customFocus?: () => void): void {
  if (nextTab === activeTab) {
    render();
    customFocus?.();
    return;
  }
  const prevIdx = TAB_ORDER.indexOf(activeTab);
  const nextIdx = TAB_ORDER.indexOf(nextTab);
  const dir: "forward" | "backward" = nextIdx >= prevIdx ? "forward" : "backward";
  playTabGlide(nextIdx);
  runDirectionalTabTransition(
    dir,
    () => {
      activeTab = nextTab;
      stageShouldEnter = true;
      render();
    },
    () => {
      if (customFocus) customFocus();
      else (document.querySelector<HTMLElement>(`.nav-pill[data-tab="${nextTab}"]`) ?? document.getElementById("cb-tab-stage"))?.focus({ preventScroll: true });
    }
  );
}

function syncDiffSelection(detail: TaskDetail | null, resetSelection: boolean): void {
  if (!detail) {
    diffSelectedPaths.clear();
    diffActivePath = null;
    diffReviewedPaths.clear();
    diffFilterText = "";
    diffFullscreen = false;
    return;
  }
  const paths = (detail.entries ?? []).map((e) => e.rel_path);
  const valid = new Set(paths);
  if (resetSelection) {
    diffSelectedPaths = new Set(paths);
    diffReviewedPaths.clear();
    if (paths[0]) diffReviewedPaths.add(paths[0]);
  } else {
    diffSelectedPaths = new Set(Array.from(diffSelectedPaths).filter((p) => valid.has(p)));
  }
  if (!diffActivePath || !valid.has(diffActivePath)) diffActivePath = paths[0] ?? null;
}

function syncQuickDispatchInputs(): void {
  if (!quickDispatchDraft) return;
  const gEl = document.getElementById("qd-goal") as HTMLTextAreaElement | null;
  const aEl = document.getElementById("qd-accept") as HTMLTextAreaElement | null;
  const tEl = document.getElementById("qd-timeout") as HTMLInputElement | null;
  if (gEl) quickDispatchDraft.goal = gEl.value;
  if (aEl) quickDispatchDraft.acceptance_criteria = aEl.value;
  if (tEl) quickDispatchDraft.timeout_seconds = tEl.value;
}

function syncContinueInputs(): void {
  if (!continueDraft) return;
  const fEl = document.getElementById("continue-feedback") as HTMLTextAreaElement | null;
  if (fEl) continueDraft.feedback = fEl.value;
}

// =========================================================================
// Toast Stack with Undo Action
// =========================================================================
function startToastTimer(item: ToastItem): void {
  if (item.timerId !== undefined) window.clearTimeout(item.timerId);
  item.paused = false;
  item.startedAt = Date.now();
  item.timerId = window.setTimeout(() => dismissToast(item.id), item.remainingMs);
}

function pauseToastTimer(id: number): void {
  const item = toastItems.find((t) => t.id === id);
  if (!item || item.paused) return;
  if (item.timerId !== undefined) {
    window.clearTimeout(item.timerId);
    item.timerId = undefined;
  }
  item.remainingMs = Math.max(400, item.remainingMs - (Date.now() - item.startedAt));
  item.paused = true;
}

function resumeToastTimer(id: number): void {
  const item = toastItems.find((t) => t.id === id);
  if (!item || !item.paused) return;
  startToastTimer(item);
}

function dismissToast(id: number): void {
  const idx = toastItems.findIndex((t) => t.id === id);
  if (idx < 0) return;
  const [item] = toastItems.splice(idx, 1);
  if (item.timerId !== undefined) window.clearTimeout(item.timerId);
  renderToastStackDom();
}

function renderToastStackDom(): void {
  const stack = document.getElementById("toast-stack");
  if (!stack) return;
  stack.innerHTML = toastItems
    .map((item) => `
      <div class="toast-item ${item.kind}" data-toast-id="${item.id}" role="${item.kind === "error" ? "alert" : "status"}">
        <span class="toast-badge">${item.kind === "error" ? "!" : "✓"}</span>
        <span class="toast-msg">${esc(item.text)}</span>
        <span class="toast-actions">
          ${item.onUndo ? `<button type="button" class="toast-btn" data-toast-undo="${item.id}">${esc(item.undoLabel || "撤销")}</button>` : ""}
          ${item.kind === "error" ? `<button type="button" class="toast-btn" data-toast-copy="${item.id}">复制</button>` : ""}
          <button type="button" class="toast-close" data-toast-close="${item.id}" aria-label="关闭通知">×</button>
        </span>
      </div>
    `).join("");
}

function showToast(
  kind: "success" | "error",
  text: string,
  undo?: { label: string; onUndo: () => Promise<void> }
): void {
  const durationMs = kind === "error" ? 9000 : undo ? 6500 : 3800;
  const item: ToastItem = {
    id: nextToastId++,
    kind,
    text,
    durationMs,
    remainingMs: durationMs,
    startedAt: Date.now(),
    paused: false,
    undoLabel: undo?.label,
    onUndo: undo?.onUndo,
  };
  toastItems.push(item);
  while (toastItems.length > 4) {
    const oldest = toastItems.shift();
    if (oldest?.timerId !== undefined) window.clearTimeout(oldest.timerId);
  }
  renderToastStackDom();
  startToastTimer(item);
}

// =========================================================================
// Backend Communication & Polling
// =========================================================================
async function requestAppTool(name: string, args: Record<string, unknown> = {}): Promise<any> {
  try {
    const res = await app.callServerTool({ name, arguments: args });
    return parseArgsJson(res);
  } catch (err) {
    return { ok: false, error_message: err instanceof Error ? err.message : String(err) };
  }
}

async function callAppTool(name: string, args: Record<string, unknown> = {}): Promise<any> {
  stateRevision++;
  busy = true;
  render();
  try {
    return await requestAppTool(name, args);
  } finally {
    busy = false;
    render();
  }
}

async function refreshState(manual = false): Promise<void> {
  if (manual && busy) return;
  const res = manual
    ? await callAppTool("app_get_state", { force_refresh: true })
    : await requestAppTool("app_get_state");
  if (res?.ok) {
    stateRevision++;
    applyIncomingState(res as DashboardState, false);
    render();
    void refreshLatestTaskResult();
    if (manual) {
      showToast("success", `已刷新最新数据（${new Date().toTimeString().slice(0, 8)}）`);
    }
  } else {
    showToast("error", res?.error_message || "刷新数据失败");
  }
}

function latestJob(taskId: string, fallback?: JobProgress): JobProgress | undefined {
  let latest = fallback;
  for (const event of state?.events ?? []) {
    if (event.task_id === taskId && (!latest || event.round_index >= latest.round_index)) {
      latest = event;
    }
  }
  return latest;
}

function isEditing(): boolean {
  const focus = document.activeElement;
  if (editingProject || continueDraft || quickDispatchDraft || backupDrawer || confirmModalDraft || cmdPaletteOpen) {
    return true;
  }
  if (focus instanceof HTMLInputElement || focus instanceof HTMLTextAreaElement) return true;
  if (focus?.closest(".csel, .nav-pills")) return true;
  return Boolean(openSelectId || (state && isSettingsDirty(state)));
}

function updateLiveDom(progress = false): void {
  if (!state) return;
  const pill = document.getElementById("live-running-pill");
  if (pill) {
    pill.hidden = state.stats.active_count <= 0;
    const count = pill.querySelector("[data-live-count]");
    const label = `运行中 (${state.stats.active_count})`;
    if (count && count.textContent !== label) count.textContent = label;
  }
  const jobs = new Map(state.events.map((event) => [event.job_id, event]));
  for (const region of document.querySelectorAll<HTMLElement>("[data-live-job], [data-live-task]")) {
    const taskId = region.dataset.liveTask;
    const job = taskId ? latestJob(taskId, selectedTaskDetail?.rounds.at(-1)) : jobs.get(region.dataset.liveJob ?? "");
    if (!job) continue;
    const elapsed = region.querySelector("[data-live-elapsed]");
    const duration = fmtElapsed(job);
    if (elapsed && elapsed.textContent !== duration) elapsed.textContent = duration;
    if (!progress) continue;
    const status = region.querySelector<HTMLElement>("[data-live-status]");
    if (status && status.dataset.status !== job.status) {
      status.dataset.status = job.status;
      status.innerHTML = statusBadgeHtml(job.status);
    }
    const phase = region.querySelector("[data-live-phase]");
    const step = region.querySelector("[data-live-step]");
    const activity = region.querySelector("[data-live-activity]");
    const round = region.querySelector("[data-live-round]");
    if (phase) phase.textContent = livePhaseText(job);
    if (step) step.textContent = `第 ${job.step_count ?? 0} 步`;
    if (activity) activity.textContent = job.last_event_at ? `最近输出 ${fmtDateTime(job.last_event_at)}` : "";
    if (round) round.textContent = `第 ${job.round_index} 轮`;
  }
}

function renderBackground(): void {
  pendingRender = true;
  updateLiveDom(true);
  if (!busy && !isEditing()) render();
  else syncLiveTimers();
}

async function refreshLatestTaskResult(): Promise<void> {
  const detail = selectedTaskDetail;
  if (!detail || refreshingDetail) return;
  const cached = detail.rounds.at(-1);
  if (selectedDetailJobId && cached && selectedDetailJobId !== cached.job_id) return;
  const latest = latestJob(detail.task.task_id, cached);
  if (!latest) return;
  const shouldRefresh = latest.job_id !== cached?.job_id || latest.status !== cached?.status || isActiveJob(latest.status);
  if (!shouldRefresh) return;
  refreshingDetail = true;
  try {
    const res = await requestAppTool("app_get_task_detail", { task_id: detail.task.task_id });
    if (res?.ok && selectedTaskDetail === detail) {
      selectedTaskDetail = res as TaskDetail;
      selectedDetailJobId = selectedTaskDetail.rounds.at(-1)?.job_id ?? null;
      syncDiffSelection(selectedTaskDetail, false);
      renderBackground();
    }
  } finally {
    refreshingDetail = false;
  }
}

async function pollState(): Promise<void> {
  if (busy || polling) return;
  polling = true;
  const revision = stateRevision;
  try {
    const res = await requestAppTool("app_get_state");
    if (!res?.ok || busy || revision !== stateRevision) return;
    applyIncomingState(res as DashboardState, true);
    renderBackground();
    void refreshLatestTaskResult();
  } finally {
    polling = false;
  }
}

function syncLiveTimers(): void {
  const active = (state?.stats.active_count ?? 0) > 0;
  if (active && pollTimer === undefined) pollTimer = window.setInterval(() => void pollState(), 3000);
  if (!active && pollTimer !== undefined) {
    window.clearInterval(pollTimer);
    pollTimer = undefined;
  }
  if ((active || pendingRender) && liveTimer === undefined) {
    liveTimer = window.setInterval(() => {
      if (pendingRender && !busy && !isEditing()) render();
      else updateLiveDom();
    }, 1000);
  }
  if (!active && !pendingRender && liveTimer !== undefined) {
    window.clearInterval(liveTimer);
    liveTimer = undefined;
  }
}

// =========================================================================
// Command Palette Items
// =========================================================================
function buildCommandPaletteItems(s: DashboardState): CommandPaletteEntry[] {
  const items: CommandPaletteEntry[] = [
    { id: "tab-ov", title: "切换到 概览 仪表盘", subtitle: "全盘遥测、项目健康条带与 ROI 分析", shortcut: "1", action: "cmd-go-tab", arg: "overview" },
    { id: "tab-ev", title: "切换到 请求事件 审查台", subtitle: "实时步骤流、任务检视台与安全回写", shortcut: "2", action: "cmd-go-tab", arg: "events" },
    { id: "tab-qt", title: "切换到 双引擎额度中心", subtitle: "Codex + Antigravity 燃速 ETA 与余量估算", shortcut: "3", action: "cmd-go-tab", arg: "quota" },
    { id: "tab-st", title: "切换到 设置中心", subtitle: "工作区项目、模型策略、安全清理与体检", shortcut: "4", action: "cmd-go-tab", arg: "settings" },
    { id: "qd", title: "快速派发开发 / 只读分析任务", subtitle: "立即在后台沙盒调度 Codex CLI", action: "open-quick-dispatch" },
    { id: "hc", title: "运行一键环境体检", subtitle: "检查 Codex 登录、Windows 沙盒与目录权限", action: "go-health-check" },
    { id: "md", title: "复制周报摘要 (Markdown)", subtitle: "基于当前概览筛选口径生成完整汇总", action: "copy-weekly-md" },
    { id: "sc", title: "查看全部键盘快捷键", subtitle: "列出单手高频快捷导航", shortcut: "?", action: "open-shortcuts" },
    { id: "rf", title: "立即刷新全部遥测与额度", subtitle: "重新采集本地 SQLite 与 rollout 快照", shortcut: "R", action: "refresh" },
  ];
  for (const p of s.projects) {
    items.push({
      id: `proj-${p.project_id}`,
      title: `项目：${p.project_id}`,
      subtitle: `点击跳转到「请求事件」筛选此项目 (${p.root_dir})`,
      action: "cmd-filter-proj",
      arg: p.project_id,
    });
  }
  return items;
}

// =========================================================================
// Main Render
// =========================================================================
function render(): void {
  hideTooltip();
  const root = document.getElementById("root");
  if (!root) return;
  pendingRender = false;
  syncLiveTimers();

  if (!state) {
    root.innerHTML = renderSkeletonShell(busy);
    return;
  }

  const s = state;
  const activeEl = document.activeElement as HTMLElement | null;
  const focusedId = activeEl?.id || "";
  const selStart = activeEl instanceof HTMLInputElement || activeEl instanceof HTMLTextAreaElement ? activeEl.selectionStart : null;
  const selEnd = activeEl instanceof HTMLInputElement || activeEl instanceof HTMLTextAreaElement ? activeEl.selectionEnd : null;
  const prevScrollY = window.scrollY;

  const ui: UiRenderContext = {
    rangeFilter,
    ovEngineFilter,
    heatmapMetric,
    projectMetric,
    hourlyMetric,
    ovProjectFilter,
    ovModelFilter,
    meSortKey,
    meSortAsc,
    eventFilter,
    eventProjectFilter,
    eventSearchQuery,
    eventTimeWindow,
    eventVisibleLimit,
    eventCompactMode,
    eventGroupByTask,
    quotaDisplayMode,
    selectedAgyEmail,
    settingsSubTab,
    settingsSearch,
    configImportText,
    openSelectId,
    busy,
    healthReport,
    editingProject,
    selectedTaskDetail,
    selectedDetailJobId,
    diffViewMode,
    diffActivePath,
    diffSelectedPaths,
    diffReviewedPaths,
    diffFilterText,
    diffSoftWrap,
    diffFullscreen,
    settingsDraft: getSettingsDraft(s),
    settingsDirty: isSettingsDirty(s),
  };

  const qBanner = s.quarantines.length > 0
    ? `<div class="banner warning">
         <span>检测到 ${s.quarantines.length} 个项目因异常保护处于锁定状态（${esc(s.quarantined_project_ids.join(", "))}），请前往「设置 → 安全与维护」确认安全后解锁。</span>
         <button class="btn" data-action="go-safety-settings">去解锁</button>
       </div>`
    : "";

  const snap = s.quota?.codex_snapshot;
  const agyAcc = pickAgyAccount(s, selectedAgyEmail);
  const topPills: string[] = [];
  if (snap?.available) {
    const p5Used = Math.round(Number(snap.primary?.used_percent ?? 0));
    const p7Used = Math.round(Number(snap.secondary?.used_percent ?? 0));
    const p5Rem = Math.max(0, 100 - p5Used);
    const p7Rem = Math.max(0, 100 - p7Used);
    const minRem = Math.min(p5Rem, p7Rem);
    const tone = minRem <= 5 ? "crit" : minRem <= 20 ? "warn" : "";
    const txt = quotaDisplayMode === "remaining" ? `Codex 余${p5Rem}%·${p7Rem}%` : `Codex 5h ${p5Used}%·7d ${p7Used}%`;
    const tip = `ChatGPT / Codex 剩余：5h ${p5Rem}% · 7d ${p7Rem}%｜点击查看额度分析`;
    topPills.push(`<button type="button" class="mini-quota-pill ${tone}" data-tab="quota" data-tip="${esc(tip)}" aria-label="${esc(tip)}">${renderEngineIcon("codex", "sm")}<span>${esc(txt)}</span></button>`);
  }
  if (agyAcc) {
    const gMin = agyMinRemain(agyAcc.groups.find((g) => g.key === "gemini"));
    const cMin = agyMinRemain(agyAcc.groups.find((g) => g.key === "claude"));
    const vals = [gMin, cMin].filter((v): v is number => v !== null);
    const worstRem = vals.length ? Math.min(...vals) : 100;
    const tone = worstRem <= 5 ? "crit" : worstRem <= 20 ? "warn" : "";
    const shortParts = [
      gMin !== null ? `G${quotaDisplayMode === "remaining" ? Math.round(gMin) : Math.round(100 - gMin)}%` : "",
      cMin !== null ? `C${quotaDisplayMode === "remaining" ? Math.round(cMin) : Math.round(100 - cMin)}%` : "",
    ].filter(Boolean);
    if (shortParts.length > 0) {
      topPills.push(`<button type="button" class="mini-quota-pill ${tone}" data-tab="quota" data-tip="Antigravity（${esc(agyAcc.email)}）｜点击进入双引擎额度对比">${renderEngineIcon("agy", "sm")}<span>AGY ${esc(shortParts.join("·"))}</span></button>`);
    }
  }
  const miniQuotaHtml = topPills.length > 0 ? `<div class="topbar-quota-group">${topPills.join("")}</div>` : "";

  const bodyHtml =
    activeTab === "overview" ? renderOverviewTab(s, ui)
    : activeTab === "events" ? renderEventsTab(s, ui)
    : activeTab === "quota" ? renderQuotaTab(s, ui)
    : renderSettingsTab(s, ui);

  const pendingApplyCnt = new Set(
    (s.events || [])
      .filter((e) => !isActiveJob(e.status) && e.status === "completed" && e.mode !== "read_only" && e.workspace_exists && !e.applied_at)
      .map((e) => e.task_id)
  ).size;
  const eventsNavBadge = s.stats.active_count > 0
    ? `<span class="nav-badge live">${s.stats.active_count}</span>`
    : pendingApplyCnt > 0 ? `<span class="nav-badge">${pendingApplyCnt}</span>` : "";

  const codexWorstRem = snap?.available
    ? Math.min(snap.primary ? Math.max(0, 100 - Number(snap.primary.used_percent || 0)) : 100, snap.secondary ? Math.max(0, 100 - Number(snap.secondary.used_percent || 0)) : 100)
    : 100;
  const agyWorstRem = agyAcc
    ? Math.min(agyMinRemain(agyAcc.groups.find((g) => g.key === "gemini")) ?? 100, agyMinRemain(agyAcc.groups.find((g) => g.key === "claude")) ?? 100)
    : 100;
  const worstAnyRem = Math.min(codexWorstRem, agyWorstRem);
  const quotaNavDot = worstAnyRem <= 20 ? `<span class="nav-dot${worstAnyRem <= 5 ? " crit" : ""}" aria-hidden="true"></span>` : "";

  const isLiveRunning = s.stats.active_count > 0;
  const tabPillBg = '<span class="nav-pill-bg cb-nav-pill" aria-hidden="true"></span>';
  const expanded = new Map(Array.from(root.querySelectorAll<HTMLDetailsElement>("details[open][data-expand-key]"), (item) => [item.dataset.expandKey, item.querySelector("pre")?.scrollTop ?? 0]));

  root.innerHTML = `
    <div class="app-container">
      <div class="topbar">
        <div class="brand">
          <span class="brand-icon${isLiveRunning ? " is-active" : ""}" aria-hidden="true">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">
              <path d="M7.3 8.4 C9.5 4.8 14.5 4.8 16.7 8.4"/>
              <circle cx="5.5" cy="9.5" r="2"/>
              <circle cx="18.5" cy="9.5" r="2"/>
              <path d="M6.5 14.5 L9.5 17 L6.5 19.5"/>
              <path d="M12 19.5 H17.5"/>
            </svg>
          </span>
          <div>
            <div class="brand-title-row">
              <h1 class="brand-title">Codex Bridge</h1>
            </div>
            <p class="brand-sub">当前模型：${esc(s.settings.codex_model || "默认")} · 已接入 ${s.stats.project_count} 个项目</p>
          </div>
        </div>

        <div class="nav-cluster">
          ${miniQuotaHtml}
          <button type="button" id="live-running-pill" class="live-pill" data-action="show-running" title="查看运行中的请求" ${isLiveRunning ? "" : "hidden"}>
            <span class="pulse-dot" aria-hidden="true"></span>
            <span class="synapse-wave" aria-hidden="true"><i></i><i></i><i></i><i></i></span>
            <span data-live-count>运行中 (${s.stats.active_count})</span>
          </button>
          <div class="nav-pills" role="tablist">
            <button class="nav-pill ${activeTab === "overview" ? "active" : ""}" data-tab="overview">${activeTab === "overview" ? tabPillBg : ""}概览</button>
            <button class="nav-pill ${activeTab === "events" ? "active" : ""}" data-tab="events">${activeTab === "events" ? tabPillBg : ""}请求事件${eventsNavBadge}</button>
            <button class="nav-pill ${activeTab === "quota" ? "active" : ""}" data-tab="quota">${activeTab === "quota" ? tabPillBg : ""}额度${quotaNavDot}</button>
            <button class="nav-pill ${activeTab === "settings" ? "active" : ""}" data-tab="settings">${activeTab === "settings" ? tabPillBg : ""}设置</button>
          </div>
          <button type="button" class="cmd-trigger-btn" title="快捷命令面板 (Ctrl+K)" data-action="open-cmd-palette">
            <span>⌘K</span>
          </button>
          <button type="button" class="icon-btn" title="刷新最新数据 (R)" aria-label="刷新最新数据" data-action="refresh" ${busy ? "disabled" : ""}>
            <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/>
            </svg>
          </button>
        </div>
      </div>

      <main id="cb-tab-stage" class="tab-stage${stageShouldEnter ? " is-entering" : ""}" tabindex="-1">
        ${qBanner}
        ${bodyHtml}
      </main>
      <footer class="shortcut-footer">
        <span class="footer-shortcuts">快捷键：<kbd>Ctrl+K</kbd> 命令面板 · <kbd>1</kbd>-<kbd>4</kbd> 切换页 · <kbd>R</kbd> 刷新 · <kbd>/</kbd> 搜索事件 · <kbd>?</kbd> 全部快捷键 · <kbd>Esc</kbd> 关闭浮窗</span>
        <span class="footer-version">Codex Bridge v2.0.0</span>
      </footer>
      ${continueDraft ? renderContinueModal(continueDraft, s.available_models ?? [], s.settings.codex_model, s.settings.max_reasoning_effort || "", openSelectId, busy) : ""}
      ${quickDispatchDraft ? renderQuickDispatchModal(quickDispatchDraft, s.projects, s.available_models ?? [], s.settings.codex_model, s.settings.max_reasoning_effort || "", openSelectId, busy) : ""}
      ${backupDrawer ? renderBackupHistoryModal(backupDrawer, busy) : ""}
      ${burnCurveModal ? renderBurnCurveModal(burnCurveModal, "USD", 7.25) : ""}
      ${cmdPaletteOpen ? renderCommandPaletteModal(cmdPaletteQuery, buildCommandPaletteItems(s), cmdPaletteIdx) : ""}
      ${shortcutsModalOpen ? renderShortcutsModal() : ""}
      ${confirmModalDraft ? renderConfirmModal(confirmModalDraft, busy) : ""}
    </div>
  `;

  stageShouldEnter = false;
  for (const item of root.querySelectorAll<HTMLDetailsElement>("details[data-expand-key]")) {
    const scrollTop = expanded.get(item.dataset.expandKey);
    if (scrollTop === undefined) continue;
    item.open = true;
    const log = item.querySelector("pre");
    if (log) log.scrollTop = scrollTop;
  }

  // Open active native <dialog> elements cleanly in top layer (stacked in priority order)
  const dialogIds = [
    "#backup-history-modal",
    "#burn-curve-modal",
    "#quick-dispatch-modal",
    "#continue-modal",
    "#shortcuts-modal",
    "#cmd-palette-modal",
    "#confirm-modal",
  ];
  for (const sel of dialogIds) {
    const dlg = root.querySelector<HTMLDialogElement>(sel);
    if (dlg && !dlg.open) {
      try {
        dlg.showModal();
      } catch {
        // Already open or detached
      }
    }
  }

  // Viewport-aware floating custom dropdown positioning
  if (openSelectId) {
    const trig = document.getElementById(openSelectId);
    const menu = trig?.parentElement?.querySelector<HTMLElement>(".csel-menu");
    if (trig && menu) positionFloatingMenu(trig, menu);
  }

  syncNavIndicator(root.querySelector<HTMLElement>(".nav-pills"));
  animateTelemetryCounters(root);

  if (focusedId) {
    const target = document.getElementById(focusedId);
    if (target && (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement)) {
      target.focus({ preventScroll: true });
      if (selStart !== null && selEnd !== null && typeof target.setSelectionRange === "function") {
        try {
          target.setSelectionRange(selStart, selEnd);
        } catch {
          // Non-text inputs (number/search) may skip setSelectionRange
        }
      }
    }
  }
  if (prevScrollY > 0 && Math.abs(window.scrollY - prevScrollY) > 4) {
    window.scrollTo({ top: prevScrollY });
  }
}

// =========================================================================
// Helper Actions & Operations
// =========================================================================
function openProjectEditor(project?: ProjectItem): void {
  editingProject = createProjectDraft(project);
  render();
}

function closeCustomSelect(): HTMLElement | null {
  if (!openSelectId) return null;
  const trigger = document.getElementById(openSelectId);
  openSelectId = null;
  trigger?.classList.remove("open");
  trigger?.setAttribute("aria-expanded", "false");
  trigger?.parentElement?.querySelector(".csel-menu")?.remove();
  return trigger;
}

function closeContinueModal(): void {
  const jobId = continueTriggerJobId;
  continueTriggerJobId = null;
  continueDraft = null;
  closeCustomSelect();
  render();
  Array.from(document.querySelectorAll<HTMLButtonElement>('[data-action="open-continue"]')).find((b) => b.dataset.jid === jobId)?.focus();
}

function openContinueForEvent(event: EventItem, initialFeedback = ""): void {
  if (!event.workspace_exists || isActiveJob(event.status)) return;
  const latest = latestJob(event.task_id);
  if (latest && isActiveJob(latest.status)) return;
  continueTriggerJobId = event.job_id;
  continueDraft = {
    taskId: event.task_id,
    projectId: event.project_id,
    feedback: initialFeedback,
    model: "",
    effort: "",
    error: "",
  };
  render();
}

async function runCleanupStorage(mode: CleanupMode): Promise<void> {
  const res = await callAppTool("app_cleanup_storage", { mode });
  if (res?.state) applyIncomingState(res.state as DashboardState, false);
  else if (state && res?.storage) state = { ...state, storage: res.storage };
  const counts = `清理了 ${res?.removed_tasks ?? 0} 个任务副本、${res?.removed_backups ?? 0} 份备份，释放 ${res?.freed_bytes ?? 0} B。`;
  if (res?.ok) showToast("success", counts);
  else if (res?.errors?.length) showToast("error", `${counts} 部分失败：${res.errors.join("；")}`);
  else showToast("error", res?.error_message || "清理失败");
}

async function openTaskDetail(taskId: string, jobId?: string, focusPath?: string): Promise<void> {
  const res = jobId
    ? await callAppTool("app_get_job_detail", { job_id: jobId })
    : await callAppTool("app_get_task_detail", { task_id: taskId });
  if (res?.ok) {
    selectedTaskDetail = res as TaskDetail;
    selectedDetailJobId = jobId || selectedTaskDetail.rounds.at(-1)?.job_id || null;
    syncDiffSelection(selectedTaskDetail, true);
    if (focusPath && (selectedTaskDetail.entries ?? []).some((e) => e.rel_path === focusPath)) {
      diffActivePath = focusPath;
      diffReviewedPaths.add(focusPath);
    }
    render();
  } else {
    showToast("error", res?.error_message || "读取详情失败");
  }
}

function parseRollbackConflictPaths(errorMessage?: string | null): string[] {
  const paths: string[] = [];
  for (const raw of (errorMessage || "").split(/\r?\n/)) {
    const match = /^\s*[-•]\s+(.+?)\s*$/.exec(raw);
    if (match) paths.push(match[1]);
  }
  return paths;
}

async function executeRollbackTask(taskId: string, selectedPaths: string[] | undefined, force: boolean): Promise<void> {
  const res = await callAppTool("app_rollback_task", {
    task_id: taskId,
    ...(force ? { force: true } : {}),
    ...(selectedPaths ? { selected_paths: selectedPaths } : {}),
  });
  if (res?.ok) {
    applyIncomingState(res.state as DashboardState, false);
    if (selectedTaskDetail?.task?.task_id === taskId) {
      const detailRes = await requestAppTool("app_get_task_detail", { task_id: taskId });
      if (detailRes?.ok) {
        selectedTaskDetail = detailRes as TaskDetail;
        selectedDetailJobId = selectedTaskDetail.rounds.at(-1)?.job_id ?? null;
        syncDiffSelection(selectedTaskDetail, true);
      }
    }
    showToast("success", `已回退 ${res.rollback_result?.rolled_back_count ?? 0} 个文件`);
    return;
  }
  const errMsg = res?.error_message || "回退失败";
  const conflictPaths = force ? [] : parseRollbackConflictPaths(errMsg);
  if (conflictPaths.length > 0) {
    confirmModalDraft = {
      title: "回退冲突：检测到后续本地改动",
      message: "原目录文件在回写后又被编辑过。继续强制回退将覆盖当前内容，请确认是否继续：",
      confirmLabel: "强制覆盖回退",
      danger: true,
      conflictPaths,
      onConfirm: async () => executeRollbackTask(taskId, selectedPaths, true),
    };
    render();
    return;
  }
  showToast("error", errMsg);
}

async function executeRollbackHistory(historyId: string, selectedPaths: string[] | undefined, force: boolean): Promise<void> {
  const res = await callAppTool("app_rollback_backup", {
    history_id: historyId,
    ...(force ? { force: true } : {}),
    ...(selectedPaths ? { selected_paths: selectedPaths } : {}),
  });
  if (res?.ok) {
    if (res.state) applyIncomingState(res.state as DashboardState, false);
    if (backupDrawer) {
      const refreshRes = await requestAppTool("app_list_project_backups", { project_id: backupDrawer.projectId, limit: 50 });
      if (refreshRes?.ok && backupDrawer) {
        const nextBackups = (refreshRes.backups || []) as BackupHistoryItem[];
        backupDrawer.backups = nextBackups;
        for (const b of nextBackups) {
          backupDrawer.selectedByHistory[b.history_id] = [...(b.remaining_paths?.length ? b.remaining_paths : b.applied_files)];
        }
      }
    }
    showToast("success", `已还原 ${res.rollback_result?.rolled_back_count ?? 0} 个文件`);
    return;
  }
  const errMsg = res?.error_message || "还原失败";
  const conflictPaths = force ? [] : parseRollbackConflictPaths(errMsg);
  if (conflictPaths.length > 0) {
    confirmModalDraft = {
      title: "恢复点还原冲突：原目录有新改动",
      message: "以下文件自上次安全回写后发生过更改。强制还原将用该历史恢复点覆盖当前文件：",
      confirmLabel: "强制覆盖回退",
      danger: true,
      conflictPaths,
      onConfirm: async () => executeRollbackHistory(historyId, selectedPaths, true),
    };
    render();
    return;
  }
  showToast("error", errMsg);
}

function openBurnCurveForKey(key: string): void {
  if (!state) return;
  const parts = key.split(":");
  if (parts[0] === "codex") {
    const snap = state.quota?.codex_snapshot;
    const isSec = parts[1] === "secondary";
    const win = isSec ? snap?.secondary : snap?.primary;
    if (!win) return;
    const used = Number(win.used_percent || 0);
    const rem = win.remaining_percent ?? Math.max(0, 100 - used);
    burnCurveModal = {
      title: `ChatGPT / Codex · ${isSec ? "7 天周限额" : "5 小时短周期"}`,
      subtitle: `${snap?.plan_type ? `${String(snap.plan_type).toUpperCase()} 订阅` : "本地 Rollout 日志采样"} · ${snap?.source_file || ""}`,
      usedPercent: used,
      remainingPercent: rem,
      resetsAt: win.resets_at ?? null,
      isStale: Boolean(win.is_stale),
      burnPctPerHour: win.burn_pct_per_hour ?? null,
      etaSeconds: win.eta_seconds ?? null,
      willLastUntilReset: win.will_last_until_reset ?? null,
      curve: win.curve ?? [],
      calibration: win.calibration ?? null,
    };
    render();
    return;
  }
  if (parts[0] === "agy") {
    const [, email, grpKey, winKey] = parts;
    const acc = state.quota?.antigravity_snapshot?.accounts?.find((a) => a.email === email) ?? pickAgyAccount(state, selectedAgyEmail);
    const grp = acc?.groups.find((g) => g.key === grpKey);
    const b = winKey === "secondary" ? grp?.secondary : grp?.primary;
    if (!acc || !grp || !b) return;
    const acctLabel = acc.email === "local@antigravity" ? "本机登录账号" : acc.email;
    const srcLabel = state.quota?.antigravity_snapshot?.source === "agy-cli"
      ? "官方 agy usage 实时获取 + 本机对话库校准"
      : "数据点来自本地被动快照";
    burnCurveModal = {
      title: `Antigravity · ${grp.short_name} · ${winKey === "secondary" ? "7 天周限额" : "5 小时窗口"}`,
      subtitle: `${acctLabel} · ${srcLabel}`,
      usedPercent: b.used_percent,
      remainingPercent: b.remaining_percent,
      resetsAt: b.resets_at,
      isStale: b.is_stale,
      burnPctPerHour: b.burn_pct_per_hour ?? null,
      etaSeconds: b.eta_seconds ?? null,
      willLastUntilReset: b.will_last_until_reset ?? null,
      curve: b.curve ?? [],
      calibration: b.calibration ?? null,
    };
    render();
  }
}

async function persistToggleAndUndo(
  field: "sound_enabled" | "motion_enabled",
  nextVal: boolean,
  onLabel: string,
  offLabel: string
): Promise<void> {
  if (!state) return;
  const prevVal = !nextVal;
  const applyLocal = (val: boolean) => {
    if (field === "sound_enabled") setSoundEnabled(val);
    else setMotionPaused(!val);
    if (settingsDraft) settingsDraft[field] = val;
  };
  applyLocal(nextVal);
  const res = await requestAppTool("app_save_settings", buildSettingsPayload(state.settings, { [field]: nextVal }));
  if (res?.ok) {
    applyIncomingState(res.state as DashboardState, false);
    render();
    showToast("success", nextVal ? onLabel : offLabel, {
      label: "撤销",
      onUndo: async () => {
        await persistToggleAndUndo(field, prevVal, onLabel, offLabel);
      },
    });
  } else {
    applyLocal(prevVal);
    render();
    showToast("error", res?.error_message || "保存开关设置失败");
  }
}

// =========================================================================
// Global Event Listeners (Tooltip, Toast, Keyboard, Input, Change, Click)
// =========================================================================
document.addEventListener("pointerdown", () => unlockAudio(), { once: true });

document.addEventListener("pointerover", (ev) => {
  const hoverTarget = (ev.target as HTMLElement | null)?.closest(".nav-pill, .btn.primary, .scenario-card, .mini-quota-pill");
  if (hoverTarget && !hoverTarget.contains(ev.relatedTarget as Node | null)) playHoverTick();
  const target = (ev.target as HTMLElement | null)?.closest("[data-tip]") as HTMLElement | null;
  if (target) scheduleTooltip(target, ev.clientX, ev.clientY);
});

document.addEventListener("pointermove", (ev) => {
  const tip = document.getElementById("cb-tooltip");
  if (!tip || tip.hidden) return;
  const target = (ev.target as HTMLElement | null)?.closest("[data-tip]") as HTMLElement | null;
  if (target) showTooltipNow(target, ev.clientX, ev.clientY);
  else hideTooltip();
});

document.addEventListener("pointerout", (ev) => {
  const from = (ev.target as HTMLElement | null)?.closest("[data-tip]");
  if (!from) return;
  const to = (ev.relatedTarget as HTMLElement | null)?.closest("[data-tip]");
  if (from !== to) hideTooltip();
});

document.addEventListener("focusin", (ev) => {
  const target = (ev.target as HTMLElement | null)?.closest("[data-tip]") as HTMLElement | null;
  if (target) scheduleTooltip(target);
});

document.addEventListener("focusout", (ev) => {
  if ((ev.target as HTMLElement | null)?.closest("[data-tip]")) hideTooltip();
});

const toastEl = document.getElementById("toast-stack");
if (toastEl) {
  toastEl.addEventListener("pointerover", (ev) => {
    const itemEl = (ev.target as HTMLElement | null)?.closest<HTMLElement>("[data-toast-id]");
    if (itemEl) pauseToastTimer(Number(itemEl.dataset.toastId));
  });
  toastEl.addEventListener("pointerout", (ev) => {
    const itemEl = (ev.target as HTMLElement | null)?.closest<HTMLElement>("[data-toast-id]");
    const toItem = (ev.relatedTarget as HTMLElement | null)?.closest<HTMLElement>("[data-toast-id]");
    if (itemEl && itemEl !== toItem) resumeToastTimer(Number(itemEl.dataset.toastId));
  });
  toastEl.addEventListener("click", async (ev) => {
    const raw = ev.target as HTMLElement | null;
    const undoBtn = raw?.closest<HTMLElement>("[data-toast-undo]");
    if (undoBtn) {
      const id = Number(undoBtn.dataset.toastUndo);
      const item = toastItems.find((t) => t.id === id);
      dismissToast(id);
      if (item?.onUndo) await item.onUndo();
      return;
    }
    const closeBtn = raw?.closest<HTMLElement>("[data-toast-close]");
    if (closeBtn) {
      dismissToast(Number(closeBtn.dataset.toastClose));
      return;
    }
    const copyBtn = raw?.closest<HTMLElement>("[data-toast-copy]");
    if (copyBtn) {
      const item = toastItems.find((t) => t.id === Number(copyBtn.dataset.toastCopy));
      if (item && (await copyTextSafe(item.text))) copyBtn.textContent = "已复制";
    }
  });
}

document.addEventListener("cancel", (ev) => {
  const dlg = ev.target;
  if (!(dlg instanceof HTMLDialogElement)) return;
  ev.preventDefault();
  if (busy) return;
  if (dlg.id === "continue-modal") closeContinueModal();
  else if (dlg.id === "quick-dispatch-modal") { quickDispatchDraft = null; closeCustomSelect(); render(); }
  else if (dlg.id === "backup-history-modal") { backupDrawer = null; render(); }
  else if (dlg.id === "confirm-modal") { confirmModalDraft = null; render(); }
  else if (dlg.id === "cmd-palette-modal") { cmdPaletteOpen = false; render(); }
  else if (dlg.id === "shortcuts-modal") { shortcutsModalOpen = false; render(); }
  else if (dlg.id === "burn-curve-modal") { burnCurveModal = null; render(); }
}, true);

document.addEventListener("keydown", (ev) => {
  // Never hijack keys while Chinese/CJK IME is composing
  if (ev.isComposing || ev.keyCode === 229) return;
  unlockAudio();
  const activeEl = document.activeElement as HTMLElement | null;

  // Ctrl+K / Cmd+K global Command Palette toggle
  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k" && state) {
    ev.preventDefault();
    cmdPaletteOpen = !cmdPaletteOpen;
    if (cmdPaletteOpen) {
      cmdPaletteQuery = "";
      cmdPaletteIdx = 0;
    }
    render();
    if (cmdPaletteOpen) document.getElementById("cmd-palette-input")?.focus();
    return;
  }

  // Ctrl+Enter submits open Continue or QuickDispatch forms
  if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter" && !busy) {
    if (continueDraft) {
      ev.preventDefault();
      document.querySelector<HTMLButtonElement>('[data-action="submit-continue"]')?.click();
      return;
    }
    if (quickDispatchDraft) {
      ev.preventDefault();
      document.querySelector<HTMLButtonElement>('[data-action="submit-quick-dispatch"]')?.click();
      return;
    }
  }

  // Command palette arrow/Enter navigation
  if (cmdPaletteOpen && state) {
    const items = buildCommandPaletteItems(state).filter((it) => {
      const q = cmdPaletteQuery.trim().toLowerCase();
      return !q || it.title.toLowerCase().includes(q) || it.subtitle.toLowerCase().includes(q);
    });
    const maxLen = Math.min(14, items.length);
    if (ev.key === "ArrowDown" && maxLen > 0) {
      ev.preventDefault();
      cmdPaletteIdx = (cmdPaletteIdx + 1) % maxLen;
      render();
      return;
    }
    if (ev.key === "ArrowUp" && maxLen > 0) {
      ev.preventDefault();
      cmdPaletteIdx = (cmdPaletteIdx - 1 + maxLen) % maxLen;
      render();
      return;
    }
    if (ev.key === "Enter" && maxLen > 0) {
      ev.preventDefault();
      document.querySelector<HTMLElement>(".cmd-item.active")?.click();
      return;
    }
  }

  // Custom select keyboard nav
  if (activeEl?.classList.contains("csel-trigger") || activeEl?.classList.contains("csel-option")) {
    const cselRoot = activeEl.closest(".csel");
    const trigger = cselRoot?.querySelector<HTMLButtonElement>(".csel-trigger");
    if (trigger && (ev.key === "ArrowDown" || ev.key === "ArrowUp" || ev.key === "Home" || ev.key === "End")) {
      ev.preventDefault();
      if (openSelectId !== trigger.id) {
        syncSettingsDraftFromDom();
        syncProjectInputs(editingProject);
        syncQuickDispatchInputs();
        syncContinueInputs();
        openSelectId = trigger.id;
        render();
        const freshMenu = document.getElementById(trigger.id)?.parentElement?.querySelector(".csel-menu");
        freshMenu?.querySelector<HTMLButtonElement>(
          ev.key === "ArrowUp" || ev.key === "End" ? ".csel-option:last-child" : ".csel-option.selected, .csel-option"
        )?.focus();
      } else {
        const opts = Array.from(cselRoot?.querySelectorAll<HTMLButtonElement>(".csel-option") ?? []);
        if (opts.length > 0) {
          const curIdx = opts.indexOf(activeEl as HTMLButtonElement);
          const nextIdx = ev.key === "Home" ? 0 : ev.key === "End" ? opts.length - 1
            : ev.key === "ArrowDown" ? (curIdx < 0 ? 0 : (curIdx + 1) % opts.length)
            : (curIdx <= 0 ? opts.length - 1 : curIdx - 1);
          opts[nextIdx]?.focus();
        }
      }
      return;
    }
  }

  if ((ev.key === "Enter" || ev.key === " ") && activeEl?.matches("[data-hm-start], [data-slot-tid], .legend-item.clickable, .proj-breakdown-row.clickable, .quota-tile.clickable")) {
    ev.preventDefault();
    activeEl.click();
    return;
  }

  if (ev.key === "Escape") {
    const trigger = closeCustomSelect();
    if (trigger) { ev.preventDefault(); trigger.focus(); }
    else if (confirmModalDraft && !busy) { ev.preventDefault(); confirmModalDraft = null; render(); }
    else if (cmdPaletteOpen) { ev.preventDefault(); cmdPaletteOpen = false; render(); }
    else if (shortcutsModalOpen) { ev.preventDefault(); shortcutsModalOpen = false; render(); }
    else if (burnCurveModal) { ev.preventDefault(); burnCurveModal = null; render(); }
    else if (continueDraft && !busy) { ev.preventDefault(); closeContinueModal(); }
    else if (quickDispatchDraft && !busy) { ev.preventDefault(); quickDispatchDraft = null; render(); }
    else if (backupDrawer && !busy) { ev.preventDefault(); backupDrawer = null; render(); }
    else if (diffFullscreen) { ev.preventDefault(); diffFullscreen = false; render(); }
    else if (selectedTaskDetail) { ev.preventDefault(); selectedTaskDetail = null; selectedDetailJobId = null; syncDiffSelection(null, true); render(); }
    else if (editingProject) { ev.preventDefault(); editingProject = null; render(); }
    return;
  }

  if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
  if (activeEl?.matches("input, textarea, [contenteditable]")) return;
  if (openSelectId || confirmModalDraft || continueDraft || quickDispatchDraft || backupDrawer || cmdPaletteOpen || burnCurveModal) return;

  if (ev.key === "?") {
    ev.preventDefault();
    shortcutsModalOpen = !shortcutsModalOpen;
    render();
    return;
  }
  if ((ev.key === "f" || ev.key === "F") && selectedTaskDetail) {
    ev.preventDefault();
    diffFullscreen = !diffFullscreen;
    render();
    return;
  }
  if (ev.key === "1" || ev.key === "2" || ev.key === "3" || ev.key === "4") {
    const map: Record<string, TabName> = { "1": "overview", "2": "events", "3": "quota", "4": "settings" };
    switchTab(map[ev.key]);
    return;
  }
  if ((ev.key === "r" || ev.key === "R") && !busy && state) {
    ev.preventDefault();
    void refreshState(true);
    return;
  }
  if (ev.key === "/" && state) {
    ev.preventDefault();
    switchTab("events", () => document.getElementById("ev-search")?.focus());
  }
});

document.addEventListener("change", (ev) => {
  const target = ev.target;
  if (!(target instanceof HTMLInputElement)) return;
  const diffRel = target.getAttribute("data-diff-check");
  if (diffRel) {
    if (target.checked) diffSelectedPaths.add(diffRel);
    else diffSelectedPaths.delete(diffRel);
    render();
    return;
  }
  const backupHid = target.getAttribute("data-backup-file-chk");
  if (backupHid && backupDrawer) {
    const item = backupDrawer.backups.find((b) => b.history_id === backupHid);
    const availablePaths = item?.remaining_paths?.length ? item.remaining_paths : item?.applied_files ?? [];
    const cur = new Set(backupDrawer.selectedByHistory[backupHid] ?? availablePaths);
    if (target.checked) cur.add(target.getAttribute("data-path") || "");
    else cur.delete(target.getAttribute("data-path") || "");
    backupDrawer.selectedByHistory[backupHid] = availablePaths.filter((p) => cur.has(p));
    render();
  }
});

document.addEventListener("input", (ev) => {
  const target = ev.target as HTMLElement | null;
  if (!target) return;

  if (target.id === "cmd-palette-input" && target instanceof HTMLInputElement) {
    cmdPaletteQuery = target.value;
    cmdPaletteIdx = 0;
    render();
    return;
  }
  if (target.id === "diff-file-filter" && target instanceof HTMLInputElement) {
    diffFilterText = target.value;
    render();
    return;
  }
  if (target.id === "s-search" && target instanceof HTMLInputElement) {
    settingsSearch = target.value;
    render();
    return;
  }
  if (target.id === "s-import-cfg-json" && target instanceof HTMLTextAreaElement) {
    configImportText = target.value;
    return;
  }
  if (target.id === "ev-search" && target instanceof HTMLInputElement) {
    eventSearchQuery = target.value;
    eventVisibleLimit = EVENTS_PAGE_SIZE;
    if (searchDebounceTimer !== undefined) window.clearTimeout(searchDebounceTimer);
    searchDebounceTimer = window.setTimeout(() => { searchDebounceTimer = undefined; render(); }, 180);
    return;
  }
  if (target.id === "continue-feedback" && target instanceof HTMLTextAreaElement && continueDraft) {
    continueDraft.feedback = target.value;
    continueDraft.error = "";
    return;
  }
  if (quickDispatchDraft && (target.id === "qd-goal" || target.id === "qd-accept" || target.id === "qd-timeout")) {
    syncQuickDispatchInputs();
    quickDispatchDraft.error = "";
    return;
  }
  if (settingsDraft && (target.id === "s-codex-exe" || target.id === "s-model-custom" || target.id === "s-def-wait" || target.id === "s-max-wait" || target.id === "s-timeout" || target.id === "s-max-bytes" || target.id === "s-idle-timeout")) {
    syncSettingsDraftFromDom();
    updateUnsavedBarDom();
  }
});

document.addEventListener("click", async (ev) => {
  unlockAudio();
  const rawEl = ev.target as HTMLElement | null;

  // Dialog backdrop click dismiss (outside .modal-panel)
  if (rawEl instanceof HTMLDialogElement && !busy) {
    if (rawEl.id === "confirm-modal") { confirmModalDraft = null; render(); return; }
    if (rawEl.id === "quick-dispatch-modal") { quickDispatchDraft = null; closeCustomSelect(); render(); return; }
    if (rawEl.id === "backup-history-modal") { backupDrawer = null; render(); return; }
    if (rawEl.id === "cmd-palette-modal") { cmdPaletteOpen = false; render(); return; }
    if (rawEl.id === "shortcuts-modal") { shortcutsModalOpen = false; render(); return; }
    if (rawEl.id === "burn-curve-modal") { burnCurveModal = null; render(); return; }
    if (rawEl.id === "continue-modal") { closeContinueModal(); return; }
  }

  // Heatmap drill-down
  const hmCell = rawEl?.closest<HTMLElement>("[data-hm-start]");
  if (hmCell) {
    const startMs = Number(hmCell.dataset.hmStart);
    const endMs = Number(hmCell.dataset.hmEnd);
    const label = hmCell.dataset.hmLabel || "选定时间段";
    if (Number.isFinite(startMs) && Number.isFinite(endMs)) {
      hideTooltip();
      eventTimeWindow = { label, startMs, endMs };
      eventFilter = "all";
      eventProjectFilter = "all";
      eventSearchQuery = "";
      eventVisibleLimit = EVENTS_PAGE_SIZE;
      switchTab("events");
      return;
    }
  }

  // Health strip slot drill-down
  const healthSlot = rawEl?.closest<HTMLElement>("[data-slot-tid]");
  if (healthSlot) {
    const tid = healthSlot.dataset.slotTid;
    const jid = healthSlot.dataset.slotJid;
    if (tid) {
      hideTooltip();
      eventTimeWindow = null;
      eventFilter = "all";
      eventProjectFilter = "all";
      eventSearchQuery = "";
      switchTab("events");
      await openTaskDetail(tid, jid || undefined);
      return;
    }
  }

  // Custom select toggle / option pick
  const toggleBtn = rawEl?.closest("[data-csel-toggle]") as HTMLElement | null;
  if (toggleBtn) {
    syncSettingsDraftFromDom();
    syncProjectInputs(editingProject);
    syncQuickDispatchInputs();
    syncContinueInputs();
    const id = toggleBtn.getAttribute("data-csel-toggle")!;
    openSelectId = openSelectId === id ? null : id;
    render();
    document.getElementById(id)?.focus();
    return;
  }

  const pickBtn = rawEl?.closest("[data-csel-pick]") as HTMLElement | null;
  if (pickBtn) {
    syncSettingsDraftFromDom();
    syncProjectInputs(editingProject);
    syncQuickDispatchInputs();
    syncContinueInputs();
    const id = pickBtn.getAttribute("data-csel-pick")!;
    const val = pickBtn.getAttribute("data-csel-val")!;
    closeCustomSelect();
    const models = state?.available_models ?? [];
    if (continueDraft && (id === "c-model-select" || id === "c-effort-select")) {
      if (id === "c-model-select") {
        continueDraft.model = val;
        const found = models.find((m) => m.slug === (val || state?.settings.codex_model));
        if (found?.efforts?.length && continueDraft.effort && !["default", ...found.efforts].includes(continueDraft.effort)) {
          continueDraft.effort = "";
        }
      } else {
        continueDraft.effort = val;
      }
      render();
      return;
    }
    if (quickDispatchDraft && (id === "qd-project" || id === "qd-model-select" || id === "qd-effort-select")) {
      if (id === "qd-project") {
        quickDispatchDraft.project_id = val;
      } else if (id === "qd-model-select") {
        quickDispatchDraft.model = val;
        const proj = state?.projects.find((p) => p.project_id === quickDispatchDraft?.project_id);
        const found = models.find((m) => m.slug === (val || proj?.codex_model || state?.settings.codex_model));
        if (found?.efforts?.length && quickDispatchDraft.reasoning_effort && !["default", ...found.efforts].includes(quickDispatchDraft.reasoning_effort)) {
          quickDispatchDraft.reasoning_effort = "";
        }
      } else {
        quickDispatchDraft.reasoning_effort = val;
      }
      render();
      return;
    }
    if (editingProject && (id === "p-model-select" || id === "p-effort-select")) {
      if (id === "p-model-select") {
        editingProject.codex_model = val;
        const found = models.find((m) => m.slug === (val || state?.settings.codex_model));
        if (found?.efforts?.length && editingProject.reasoning_effort && !["default", ...found.efforts].includes(editingProject.reasoning_effort)) {
          editingProject.reasoning_effort = "";
        }
      } else {
        editingProject.reasoning_effort = val;
      }
      render();
      return;
    }
    if (editingProject && ["f-check-preset", "f-ignore-preset", "f-prep-preset"].includes(id)) {
      if (id === "f-check-preset") editingProject.checkPreset = val;
      else if (id === "f-ignore-preset") editingProject.ignorePreset = val;
      else editingProject.prepPreset = val;
      render();
      document.getElementById(id)?.focus();
      return;
    }
    if (id === "ev-project-filter") { eventProjectFilter = val; eventVisibleLimit = EVENTS_PAGE_SIZE; render(); return; }
    if (id === "q-agy-account") { selectedAgyEmail = val; render(); return; }
    if (id === "o-range-select") { rangeFilter = val as RangeFilter; render(); return; }
    if (state) {
      const draft = getSettingsDraft(state);
      if (id === "s-model-select") {
        draft.model_select = val;
        if (val !== "__custom__") draft.model_custom = "";
        const found = models.find((m) => m.slug === (val || state.settings.codex_model));
        if (found?.efforts?.length && !["default", ...found.efforts].includes(draft.reasoning_effort)) {
          draft.reasoning_effort = found.default_reasoning_level || "medium";
        }
        render();
        return;
      }
      if (id === "s-effort-select") { draft.reasoning_effort = val; render(); return; }
      if (id === "s-retained-tasks") { draft.max_retained_tasks = Number(val); render(); return; }
      if (id === "s-retained-backups") { draft.max_retained_backups = Number(val); render(); return; }
      if (id === "s-max-effort") { draft.max_reasoning_effort = val; render(); return; }
    }
  }

  if (!rawEl?.closest(".csel")) closeCustomSelect();

  const target = rawEl?.closest(
    "[data-tab], [data-action], [data-ov-engine], [data-hm-metric], [data-proj-metric], [data-hr-metric], [data-ev-filter], [data-diff-mode], [data-quota-mode]"
  ) as HTMLElement | null;
  if (!target) return;

  const ovEng = target.getAttribute("data-ov-engine") as OverviewEngineFilter | null;
  if (ovEng) { ovEngineFilter = ovEng; render(); return; }

  const qm = target.getAttribute("data-quota-mode") as "remaining" | "used" | null;
  if (qm) { quotaDisplayMode = qm; render(); return; }
  const dm = target.getAttribute("data-diff-mode") as DiffViewMode | null;
  if (dm) { diffViewMode = dm; render(); return; }
  const hmM = target.getAttribute("data-hm-metric") as MetricMode | null;
  if (hmM) { heatmapMetric = hmM; render(); return; }
  const pm = target.getAttribute("data-proj-metric") as MetricMode | null;
  if (pm) { projectMetric = pm; render(); return; }
  const hrM = target.getAttribute("data-hr-metric") as MetricMode | null;
  if (hrM) { hourlyMetric = hrM; render(); return; }
  const ef = target.getAttribute("data-ev-filter") as EventFilter | null;
  if (ef) { eventFilter = ef; eventVisibleLimit = EVENTS_PAGE_SIZE; render(); return; }
  const tab = target.getAttribute("data-tab") as TabName | null;
  if (tab) { switchTab(tab); return; }

  const action = target.getAttribute("data-action");
  if (!action) return;

  // Command Palette actions
  if (action === "open-cmd-palette") { cmdPaletteOpen = true; cmdPaletteQuery = ""; cmdPaletteIdx = 0; render(); document.getElementById("cmd-palette-input")?.focus(); return; }
  if (action === "close-cmd-palette") { cmdPaletteOpen = false; render(); return; }
  if (action === "cmd-go-tab") { cmdPaletteOpen = false; switchTab((target.dataset.arg as TabName) || "overview"); return; }
  if (action === "cmd-filter-proj") { cmdPaletteOpen = false; eventProjectFilter = target.dataset.arg || "all"; eventFilter = "all"; switchTab("events"); return; }

  // Shortcuts & Burn Curve Modals
  if (action === "open-shortcuts") { cmdPaletteOpen = false; shortcutsModalOpen = true; render(); return; }
  if (action === "close-shortcuts") { shortcutsModalOpen = false; render(); return; }
  if (action === "open-burn-curve") { openBurnCurveForKey(target.dataset.tileKey || ""); return; }
  if (action === "close-burn-curve") { burnCurveModal = null; render(); return; }

  // Overview cross-filtering & drilldowns
  if (action === "ov-pick-engine") {
    const v = (target.dataset.val as OverviewEngineFilter) || "all";
    ovEngineFilter = ovEngineFilter === v ? "all" : v;
    render();
    return;
  }
  if (action === "ov-filter-proj") { const v = target.dataset.val || "all"; ovProjectFilter = ovProjectFilter === v ? "all" : v; render(); return; }
  if (action === "ov-filter-model") { const v = target.dataset.val || "all"; ovModelFilter = ovModelFilter === v ? "all" : v; render(); return; }
  if (action === "ov-clear-proj") { ovProjectFilter = "all"; render(); return; }
  if (action === "ov-clear-model") { ovModelFilter = "all"; render(); return; }
  if (action === "ov-reset-filters") { ovProjectFilter = "all"; ovModelFilter = "all"; render(); return; }
  if (action === "ov-jump-events") {
    eventProjectFilter = ovProjectFilter;
    eventSearchQuery = ovModelFilter !== "all" ? ovModelFilter : "";
    eventFilter = "all";
    switchTab("events");
    return;
  }
  if (action === "me-sort") {
    const key = target.dataset.sortKey as ModelEffortSortKey;
    if (meSortKey === key) meSortAsc = !meSortAsc;
    else { meSortKey = key; meSortAsc = false; }
    render();
    return;
  }
  if (action === "ov-filter-error") {
    eventFilter = "failed";
    eventProjectFilter = "all";
    eventSearchQuery = target.dataset.code || "";
    switchTab("events");
    return;
  }
  if (action === "ov-search-file") {
    eventFilter = "all";
    eventProjectFilter = "all";
    eventSearchQuery = target.dataset.file || "";
    switchTab("events");
    return;
  }
  if (action === "go-cache-anomaly-events") { eventFilter = "cache_anomaly"; eventProjectFilter = "all"; switchTab("events"); return; }
  if (action === "go-pending-events") { eventFilter = "pending_apply"; eventProjectFilter = "all"; eventTimeWindow = null; switchTab("events"); return; }
  if (action === "go-safety-settings") { settingsSubTab = "safety"; switchTab("settings"); return; }
  if (action === "show-running") { eventFilter = "running"; switchTab("events", () => document.querySelector<HTMLElement>('[data-ev-filter="running"]')?.focus()); return; }

  // Settings sub-tabs & instant toggles with Undo
  if (action === "settings-subtab") {
    settingsSubTab = (target.dataset.subtab as SettingsSubTab) || "workspace";
    settingsSearch = "";
    render();
    return;
  }
  if (action === "toggle-sound" && state) {
    const next = !(settingsDraft?.sound_enabled ?? state.settings.sound_enabled ?? true);
    await persistToggleAndUndo("sound_enabled", next, "已开启任务提示音与微音效", "已关闭任务提示音与微音效");
    return;
  }
  if (action === "toggle-motion" && state) {
    const next = isMotionPaused();
    if (!state.ok) { toggleMotionPaused(); render(); return; }
    await persistToggleAndUndo("motion_enabled", next, "已开启界面动态交互效果", "已关闭界面动态交互效果");
    return;
  }
  if (action === "toggle-allow-override" && state) {
    syncSettingsDraftFromDom();
    const d = getSettingsDraft(state);
    d.allow_model_override = !d.allow_model_override;
    render();
    return;
  }
  if (action === "toggle-ignore-cfg" && state) {
    syncSettingsDraftFromDom();
    const d = getSettingsDraft(state);
    d.ignore_user_config = !d.ignore_user_config;
    render();
    return;
  }
  if (action === "export-portable-cfg") {
    const res = await callAppTool("app_export_config");
    if (res?.ok && res.config) {
      const txt = JSON.stringify(res.config, null, 2);
      const copied = await copyTextSafe(txt);
      if (!copied) configImportText = txt;
      render();
      showToast("success", copied ? "已脱敏导出便携配置 JSON 并复制到剪贴板！" : "已生成导出配置（剪贴板受限，请直接复制文本框）");
    } else {
      showToast("error", res?.error_message || "导出配置失败");
    }
    return;
  }
  if (action === "import-portable-cfg") {
    const rawTxt = ((document.getElementById("s-import-cfg-json") as HTMLTextAreaElement | null)?.value ?? configImportText).trim();
    if (!rawTxt) { showToast("error", "请先粘贴便携配置 JSON 内容。"); return; }
    let parsed: any;
    try { parsed = JSON.parse(rawTxt); } catch { showToast("error", "JSON 格式无效，请检查是否完整粘贴。"); return; }
    const res = await callAppTool("app_import_config", { payload: parsed });
    if (res?.ok) {
      applyIncomingState(res.state as DashboardState, false);
      configImportText = "";
      showToast("success", `导入成功！已生效 ${(res.applied || []).length} 项配置${(res.skipped || []).length ? `，安全跳过 ${(res.skipped || []).length} 项本机字段` : ""}`);
    } else {
      showToast("error", res?.error_message || "导入配置失败");
    }
    return;
  }

  // Health & Utilities
  if (action === "go-health-check") {
    cmdPaletteOpen = false;
    settingsSubTab = "health";
    switchTab("settings");
    const res = await callAppTool("app_health_check");
    if (res?.ok && Array.isArray(res.checks)) { healthReport = res as HealthReport; render(); }
    else showToast("error", res?.error_message || "无法读取环境体检报告");
    return;
  }
  if (action === "health-check") {
    const res = await callAppTool("app_health_check");
    if (res?.ok && Array.isArray(res.checks)) { healthReport = res as HealthReport; render(); }
    else showToast("error", res?.error_message || "无法读取环境体检报告");
    return;
  }
  if (action === "copy-health-command") {
    const command = HEALTH_CHECKS[target.dataset.checkId as HealthCheckId]?.command;
    if (command) {
      const copied = await copyTextSafe(command);
      showToast(copied ? "success" : "error", copied ? "命令已复制到剪贴板" : "复制失败");
    }
    return;
  }
  if (action === "copy-text") {
    const val = target.getAttribute("data-copy") || "";
    if (val) { const ok = await copyTextSafe(val); showToast(ok ? "success" : "error", ok ? "已复制到剪贴板" : "复制失败"); }
    return;
  }
  if (action === "test-sound") { unlockAudio(); playSuccessChime(true); showToast("success", "已播放轻提示音预览"); return; }
  if (action === "refresh") { cmdPaletteOpen = false; await refreshState(true); return; }

  // Events Controls & Export
  if (action === "toggle-ev-compact") { eventCompactMode = !eventCompactMode; render(); return; }
  if (action === "toggle-ev-group") { eventGroupByTask = !eventGroupByTask; render(); return; }
  if (action === "reset-ev-filters") { eventFilter = "all"; eventProjectFilter = "all"; eventSearchQuery = ""; eventTimeWindow = null; eventVisibleLimit = EVENTS_PAGE_SIZE; render(); return; }
  if (action === "clear-ev-search") { eventSearchQuery = ""; eventVisibleLimit = EVENTS_PAGE_SIZE; render(); document.getElementById("ev-search")?.focus(); return; }
  if (action === "clear-time-window") { eventTimeWindow = null; eventVisibleLimit = EVENTS_PAGE_SIZE; render(); return; }
  if (action === "load-more-events") { eventVisibleLimit += EVENTS_PAGE_SIZE; render(); return; }
  if (action === "jump-file-diff") {
    const tid = target.dataset.tid;
    if (tid) await openTaskDetail(tid, target.dataset.jid || undefined, target.dataset.path || undefined);
    return;
  }
  if (action === "copy-weekly-md" && state) {
    cmdPaletteOpen = false;
    const { list } = filterEventsByRange(state, rangeFilter);
    const copied = await copyTextSafe(buildWeeklyMarkdownReport(state, RANGE_LABELS[rangeFilter], list, rangeFilter));
    showToast(copied ? "success" : "error", copied ? "已复制 Markdown 周报到剪贴板" : "复制失败");
    return;
  }
  if (action === "export-events-csv" && state) {
    const filtered = getFilteredEvents(state, {
      rangeFilter, ovEngineFilter, heatmapMetric, projectMetric, hourlyMetric, ovProjectFilter, ovModelFilter, meSortKey, meSortAsc,
      eventFilter, eventProjectFilter, eventSearchQuery, eventTimeWindow, eventVisibleLimit,
      eventCompactMode, eventGroupByTask, quotaDisplayMode, selectedAgyEmail, settingsSubTab, settingsSearch,
      configImportText, openSelectId, busy, healthReport, editingProject, selectedTaskDetail, selectedDetailJobId,
      diffViewMode, diffActivePath, diffSelectedPaths, diffReviewedPaths, diffFilterText, diffSoftWrap,
      diffFullscreen, settingsDraft: getSettingsDraft(state), settingsDirty: false,
    });
    const mode = await downloadCsvFile(`codex-bridge-events-${new Date().toISOString().slice(0, 10)}.csv`, buildEventsCsv(filtered));
    showToast(mode !== "failed" ? "success" : "error", mode === "download" ? `已导出 ${filtered.length} 条记录到 CSV` : mode === "clipboard" ? "宿主限制下载，已复制 CSV 到剪贴板" : "导出 CSV 失败");
    return;
  }
  if (action === "export-events-json" && state) {
    const filtered = getFilteredEvents(state, {
      rangeFilter, ovEngineFilter, heatmapMetric, projectMetric, hourlyMetric, ovProjectFilter, ovModelFilter, meSortKey, meSortAsc,
      eventFilter, eventProjectFilter, eventSearchQuery, eventTimeWindow, eventVisibleLimit,
      eventCompactMode, eventGroupByTask, quotaDisplayMode, selectedAgyEmail, settingsSubTab, settingsSearch,
      configImportText, openSelectId, busy, healthReport, editingProject, selectedTaskDetail, selectedDetailJobId,
      diffViewMode, diffActivePath, diffSelectedPaths, diffReviewedPaths, diffFilterText, diffSoftWrap,
      diffFullscreen, settingsDraft: getSettingsDraft(state), settingsDirty: false,
    });
    const mode = await downloadTextFile(`codex-bridge-telemetry-${new Date().toISOString().slice(0, 10)}.json`, buildTelemetryJsonBundle(state, filtered), "application/json;charset=utf-8");
    showToast(mode !== "failed" ? "success" : "error", mode === "download" ? "已导出脱敏 JSON 遥测归档" : mode === "clipboard" ? "已复制 JSON 遥测归档到剪贴板" : "导出失败");
    return;
  }

  // Storage & Quarantine
  if (action === "cleanup-applied") { await runCleanupStorage("applied"); return; }
  if (action === "cleanup-policy") {
    confirmModalDraft = {
      title: "确认按保留策略清理",
      message: "将清理超出设置上限的旧任务沙盒与历史备份（每个项目最新的有效恢复点与保护期内数据会自动保留）。确定执行吗？",
      confirmLabel: "立即按策略瘦身",
      danger: true,
      onConfirm: async () => runCleanupStorage("prune_policy"),
    };
    render();
    return;
  }
  if (action === "confirm-modal-cancel" && !busy) { confirmModalDraft = null; render(); return; }
  if (action === "confirm-modal-ok" && confirmModalDraft && !busy) { const d = confirmModalDraft; confirmModalDraft = null; await d.onConfirm(); return; }
  if (action === "clear-q") {
    const pid = target.getAttribute("data-pid")!;
    const res = await callAppTool("app_clear_quarantine", { project_id: pid });
    if (res?.ok) { applyIncomingState(res.state as DashboardState, false); showToast("success", `已解除项目 ${pid} 的安全锁定`); }
    else showToast("error", res?.error_message || "解锁失败");
    return;
  }

  // Quick Dispatch & Continue
  if (action === "open-quick-dispatch" && state) {
    cmdPaletteOpen = false;
    const defaultPid = eventProjectFilter !== "all" ? eventProjectFilter : state.projects[0]?.project_id ?? "";
    quickDispatchDraft = { project_id: defaultPid, mode: "write", goal: "", acceptance_criteria: "", model: "", reasoning_effort: "", timeout_seconds: "", error: "" };
    render();
    document.getElementById("qd-goal")?.focus();
    return;
  }
  if (action === "qd-set-mode" && quickDispatchDraft && !busy) {
    syncQuickDispatchInputs();
    quickDispatchDraft.mode = target.dataset.mode === "read_only" ? "read_only" : "write";
    render();
    return;
  }
  if (action === "close-quick-dispatch" && !busy) { quickDispatchDraft = null; render(); return; }
  if (action === "close-quick-dispatch-to-settings" && !busy) { quickDispatchDraft = null; settingsSubTab = "workspace"; editingProject = createProjectDraft(); switchTab("settings"); return; }
  if (action === "submit-quick-dispatch" && quickDispatchDraft && !busy) {
    syncQuickDispatchInputs();
    const draft = quickDispatchDraft;
    const goal = draft.goal.trim();
    if (!draft.project_id) { draft.error = "请先选择目标项目。"; render(); return; }
    if (!goal) { draft.error = "请先填写任务目标。"; render(); document.getElementById("qd-goal")?.focus(); return; }
    let timeoutVal: number | undefined;
    if (draft.timeout_seconds.trim()) {
      const n = Number(draft.timeout_seconds.trim());
      if (!Number.isSafeInteger(n) || n < 10) { draft.error = "单轮超时上限需为不小于 10 的整数秒数。"; render(); return; }
      timeoutVal = n;
    }
    draft.error = "";
    const res = await callAppTool("app_submit_task", {
      project_id: draft.project_id,
      goal,
      mode: draft.mode,
      ...(draft.acceptance_criteria.trim() ? { acceptance_criteria: draft.acceptance_criteria.trim() } : {}),
      ...(draft.model ? { model: draft.model } : {}),
      ...(draft.reasoning_effort ? { reasoning_effort: draft.reasoning_effort } : {}),
      ...(timeoutVal !== undefined ? { timeout_seconds: timeoutVal } : {}),
    });
    if (res?.ok) {
      applyIncomingState(res.state as DashboardState, false);
      quickDispatchDraft = null;
      eventFilter = "running";
      eventProjectFilter = draft.project_id;
      playDispatchPulse();
      triggerSynapticPulse("dispatch");
      switchTab("events");
      showToast("success", draft.mode === "read_only" ? "已启动只读分析任务。" : "已派发新任务并进入后台执行。");
    } else {
      draft.error = res?.error_message || "派发任务失败";
      render();
    }
    return;
  }

  if (action === "open-continue") {
    const event = state?.events.find(({ job_id }) => job_id === target.dataset.jid);
    if (event) openContinueForEvent(event);
    return;
  }
  if (action === "open-continue-error" && selectedTaskDetail) {
    const jid = target.dataset.jid;
    const evMatch = state?.events.find((e) => e.job_id === jid);
    if (!evMatch) return;
    const failedChk = (evMatch.verification_checks ?? []).find((c) => c.status === "failed" || c.status === "timed_out");
    const prefill = failedChk
      ? `请修复「${failedChk.check_id}」自检失败的问题：\n${(failedChk.output_tail || evMatch.error_message || "").slice(-600)}`
      : `请修复上一轮错误（${evMatch.error_code || "FAILED"}）：\n${(evMatch.error_message || "").slice(-600)}`;
    openContinueForEvent(evMatch, prefill);
    return;
  }
  if (action === "diff-continue-file" && selectedTaskDetail) {
    const latestEv = state?.events.find((e) => e.task_id === selectedTaskDetail?.task.task_id);
    if (latestEv) openContinueForEvent(latestEv, `请针对文件 \`${target.dataset.path || ""}\` 继续修改并验证：\n`);
    return;
  }
  if (action === "close-continue" && continueDraft && !busy) { closeContinueModal(); return; }
  if (action === "continue-preset" && continueDraft && !busy) {
    const preset = CONTINUE_PRESETS[Number(target.dataset.index)];
    if (!preset) return;
    const existing = continueDraft.feedback.trimEnd();
    continueDraft.feedback = existing ? `${existing}\n${preset.feedback}` : preset.feedback;
    continueDraft.error = "";
    render();
    return;
  }
  if (action === "submit-continue" && continueDraft && !busy) {
    const draft = continueDraft;
    const feedback = draft.feedback.trim();
    if (!feedback) { draft.error = "请先填写修复意见或选择快捷指令。"; render(); return; }
    draft.error = "";
    const res = await callAppTool("app_continue_task", {
      task_id: draft.taskId,
      feedback,
      ...(draft.model ? { model: draft.model } : {}),
      ...(draft.effort ? { reasoning_effort: draft.effort } : {}),
    });
    if (res?.ok) {
      applyIncomingState(res.state as DashboardState, false);
      continueTriggerJobId = null;
      continueDraft = null;
      closeCustomSelect();
      eventFilter = "running";
      playDispatchPulse();
      triggerSynapticPulse("dispatch");
      switchTab("events");
      void refreshLatestTaskResult();
      showToast("success", "已提交新一轮，进度将在「请求事件」中更新。");
    } else {
      draft.error = res?.error_message || "续轮提交失败";
      render();
    }
    return;
  }

  // Task Inspector & Diff Viewer actions
  if (action === "view-task") { const tid = target.dataset.tid; if (tid) await openTaskDetail(tid, target.dataset.jid || undefined); return; }
  if (action === "select-detail-round" && selectedTaskDetail) { const jid = target.dataset.jid; if (jid) await openTaskDetail(selectedTaskDetail.task.task_id, jid); return; }
  if (action === "close-task-detail") { selectedTaskDetail = null; selectedDetailJobId = null; syncDiffSelection(null, true); render(); return; }
  if (action === "diff-pick-file") {
    const p = target.getAttribute("data-path");
    diffActivePath = p;
    if (p) diffReviewedPaths.add(p);
    render();
    return;
  }
  if (action === "diff-select-all" && selectedTaskDetail) { diffSelectedPaths = new Set((selectedTaskDetail.entries ?? []).map((e) => e.rel_path)); render(); return; }
  if (action === "diff-select-inscope" && selectedTaskDetail) { diffSelectedPaths = new Set((selectedTaskDetail.entries ?? []).filter((e) => e.in_scope).map((e) => e.rel_path)); render(); return; }
  if (action === "diff-select-none") { diffSelectedPaths.clear(); render(); return; }
  if (action === "diff-toggle-wrap") { diffSoftWrap = !diffSoftWrap; render(); return; }
  if (action === "diff-toggle-fullscreen") { diffFullscreen = !diffFullscreen; render(); return; }
  if (action === "copy-entry-diff" && selectedTaskDetail) {
    const entry = (selectedTaskDetail.entries ?? []).find((e) => e.rel_path === target.dataset.path);
    if (entry?.diff) { const copied = await copyTextSafe(entry.diff); showToast(copied ? "success" : "error", copied ? `已复制 ${entry.rel_path} 的差异内容` : "复制失败"); }
    return;
  }
  if (action === "open-in-editor") {
    const uri = target.dataset.uri || "";
    const rel = target.dataset.path || "";
    const localPath = uri.startsWith("file:///") ? decodeURIComponent(uri.slice(8)).replace(/\//g, "\\") : rel;
    let opened = false;
    if (uri) {
      try {
        const res = await app.request({ method: "com.google.antigravity/toggle-aux-pane", params: { tabType: "fileView", uri } }, AuxPaneResultSchema);
        opened = !res?.isError;
      } catch { opened = false; }
    }
    if (!opened) {
      const copied = await copyTextSafe(localPath);
      showToast(copied ? "success" : "error", copied ? `已复制本地路径：${localPath}` : "打开失败且复制路径失败");
    }
    return;
  }

  // Apply / Rollback / Discard / Cancel
  if (action === "apply-selected" && selectedTaskDetail) {
    const entries = selectedTaskDetail.entries ?? [];
    const selected = entries.map((e) => e.rel_path).filter((p) => diffSelectedPaths.has(p));
    if (!selected.length) { showToast("error", "请先勾选至少一个文件。"); return; }
    const partialPaths = selected.length < entries.length ? selected : undefined;
    const tid = selectedTaskDetail.task.task_id;
    const res = await callAppTool("app_apply_task", { task_id: tid, ...(partialPaths ? { selected_paths: partialPaths } : {}) });
    if (res?.ok) {
      applyIncomingState(res.state as DashboardState, false);
      const detailRes = await requestAppTool("app_get_task_detail", { task_id: tid });
      if (detailRes?.ok) { selectedTaskDetail = detailRes as TaskDetail; syncDiffSelection(selectedTaskDetail, true); }
      showToast("success", partialPaths ? `已局部回写 ${selected.length} 个文件（已生成保底备份）` : `安全回写成功（已生成保底备份）`);
    } else showToast("error", res?.error_message || "局部回写失败");
    return;
  }
  if (action === "rollback-selected" && selectedTaskDetail) {
    const entries = selectedTaskDetail.entries ?? [];
    const selected = entries.map((e) => e.rel_path).filter((p) => diffSelectedPaths.has(p));
    if (!selected.length) { showToast("error", "请先勾选至少一个要回退的文件。"); return; }
    const partialPaths = selected.length < entries.length ? selected : undefined;
    const tid = selectedTaskDetail.task.task_id;
    confirmModalDraft = {
      title: partialPaths ? `确认局部回退已选 ${selected.length} 个文件` : "确认回退全部改动文件",
      message: "将从本次安全回写时生成的备份恢复这些文件到回写前的状态。",
      confirmLabel: "确认回退",
      danger: true,
      onConfirm: async () => executeRollbackTask(tid, partialPaths, false),
    };
    render();
    return;
  }
  if (action === "apply-task") {
    const tid = target.dataset.tid!;
    const res = await callAppTool("app_apply_task", { task_id: tid });
    if (res?.ok) { applyIncomingState(res.state as DashboardState, false); showToast("success", `安全回写成功！备份已保存`); }
    else showToast("error", res?.error_message || "回写失败");
    return;
  }
  if (action === "rollback-task") {
    const tid = target.dataset.tid!;
    confirmModalDraft = {
      title: "确认回退到上一步",
      message: `将把任务 ${tid} 上次覆盖的文件全部恢复到回写前状态。确认回退吗？`,
      confirmLabel: "确认回退",
      danger: true,
      onConfirm: async () => executeRollbackTask(tid, undefined, false),
    };
    render();
    return;
  }
  if (action === "discard-task") {
    const tid = target.dataset.tid!;
    confirmModalDraft = {
      title: "确认丢弃任务沙盒副本",
      message: `丢弃后将永久删除任务 ${tid} 的隔离副本及未回写改动。确认丢弃吗？`,
      confirmLabel: "确认丢弃副本",
      danger: true,
      onConfirm: async () => {
        const res = await callAppTool("app_discard_task", { task_id: tid });
        if (res?.ok) {
          applyIncomingState(res.state as DashboardState, false);
          if (selectedTaskDetail?.task?.task_id === tid) { selectedTaskDetail = null; selectedDetailJobId = null; syncDiffSelection(null, true); }
          showToast("success", `已清理任务 ${tid} 的临时副本`);
        } else showToast("error", res?.error_message || "清理失败");
      },
    };
    render();
    return;
  }
  if (action === "cancel-job") {
    const jid = target.dataset.jid!;
    const res = await callAppTool("app_cancel_job", { job_id: jid });
    if (res?.state) applyIncomingState(res.state as DashboardState, false);
    showToast(res?.ok ? "success" : "error", res?.ok ? `已发送取消指令 (${jid})` : res?.error_message || "取消失败");
    return;
  }

  // Project Editor & Backup Drawer
  if (action === "new-proj") { openProjectEditor(); return; }
  if (action === "edit-proj" && state) { const f = state.projects.find((p) => p.project_id === target.dataset.pid); if (f) openProjectEditor(f); return; }
  if (action === "close-proj-editor") { editingProject = null; render(); return; }
  if (action === "add-check" && editingProject) { syncProjectInputs(editingProject); editingProject.checks_rows.push({ id: "", cmd: "", timeout: 60 }); render(); return; }
  if (action === "rm-check" && editingProject) { syncProjectInputs(editingProject); editingProject.checks_rows.splice(Number(target.dataset.idx), 1); render(); return; }
  if (action === "pick-folder" && editingProject) {
    syncProjectInputs(editingProject);
    const res = await callAppTool("app_pick_folder", { initial_dir: editingProject.root_dir || undefined });
    if (res?.ok && !res.cancelled && res.path) {
      editingProject.root_dir = res.path;
      if (editingProject.isNew && !editingProject.project_id.trim() && res.suggested_id) editingProject.project_id = res.suggested_id;
      if (res.detected_profile) editingProject.detectedProfile = res.detected_profile as DetectedProfile;
      render();
    } else if (res?.error_message) showToast("error", res.error_message);
    return;
  }
  if (action === "detect-project" && editingProject) {
    syncProjectInputs(editingProject);
    if (!editingProject.root_dir.trim()) { showToast("error", "请先选择或填写文件夹路径。"); return; }
    editingProject.detectBusy = true;
    render();
    try {
      const res = await requestAppTool("app_detect_project", { root_dir: editingProject.root_dir.trim() });
      if (res?.ok && editingProject) { editingProject.detectedProfile = res as DetectedProfile; showToast("success", `探测完成：发现 ${res.recommended_checks?.length ?? 0} 项推荐自检`); }
      else showToast("error", res?.error_message || "探测项目命令失败");
    } finally { if (editingProject) editingProject.detectBusy = false; render(); }
    return;
  }
  if (action === "apply-detected-profile" && editingProject?.detectedProfile) {
    syncProjectInputs(editingProject);
    const profile = editingProject.detectedProfile;
    if (profile.recommended_checks.length > 0) {
      editingProject.checkPreset = "custom";
      editingProject.checks_rows = profile.recommended_checks.map((c) => ({
        id: c.check_id,
        cmd: c.argv.map((a) => (/[\s"]/.test(a) ? JSON.stringify(a) : a)).join(" "),
        timeout: c.timeout_seconds,
      }));
      editingProject.required_checks_text = profile.recommended_checks.map((c) => c.check_id).join(", ");
    }
    if (profile.recommended_ignore_preset) editingProject.ignorePreset = profile.recommended_ignore_preset;
    showToast("success", "已一键填入推荐的自动检查与跳过规则");
    render();
    return;
  }
  if (action === "save-proj" && editingProject) {
    syncProjectInputs(editingProject);
    try {
      const { ignorePreset, prepPreset, original } = editingProject;
      const ignore_patterns = IGNORE_PRESETS.find((o) => o.value === ignorePreset)?.patterns ?? readCommaList(editingProject.ignore_patterns_text, original?.ignore_patterns);
      const prepPresetCmds = PREP_PRESETS.find((o) => o.value === prepPreset)?.commands;
      let prep_commands: string[][] = [];
      if (prepPresetCmds) {
        prep_commands = prepPresetCmds;
      } else {
        const rawPrep = editingProject.prep_commands_json.trim();
        if (!rawPrep) prep_commands = [];
        else if (rawPrep.startsWith("[")) {
          const parsedPrep = JSON.parse(rawPrep);
          if (Array.isArray(parsedPrep) && parsedPrep.every((c) => typeof c === "string")) prep_commands = parsedPrep.length ? [parsedPrep] : [];
          else prep_commands = parsedPrep;
        } else {
          const argv = splitCmdInput(rawPrep);
          if (argv.length) prep_commands = [argv];
        }
      }
      if (!Array.isArray(prep_commands) || !prep_commands.every((cmd) => Array.isArray(cmd) && cmd.length > 0 && cmd.every((arg) => typeof arg === "string" && arg.length > 0))) {
        throw new Error("初始化命令格式无效：请直接输入命令行，或提供 JSON 二维数组。");
      }
      const toStr = editingProject.timeout_seconds.trim();
      let timeoutSeconds: number | null = null;
      if (toStr) {
        const parsed = Number(toStr);
        if (!Number.isSafeInteger(parsed) || parsed < 10) throw new Error("项目单轮超时上限需为不小于 10 的整数秒数。");
        timeoutSeconds = parsed;
      }
      const res = await callAppTool("app_upsert_project", {
        project_id: editingProject.project_id.trim(),
        root_dir: editingProject.root_dir.trim(),
        ignore_patterns,
        prep_commands,
        ...getProjectChecks(editingProject),
        codex_model: editingProject.codex_model,
        reasoning_effort: editingProject.reasoning_effort,
        timeout_seconds: timeoutSeconds,
        custom_instructions: editingProject.custom_instructions.trim(),
      });
      if (res?.ok) { applyIncomingState(res.state as DashboardState, false); editingProject = null; showToast("success", "项目配置已保存并热生效！"); }
      else showToast("error", res?.error_message || "保存项目失败");
    } catch (err: any) { showToast("error", err?.message || String(err)); }
    return;
  }
  if (action === "open-proj-backups") {
    const pid = target.dataset.pid;
    if (!pid) return;
    const res = await callAppTool("app_list_project_backups", { project_id: pid, limit: 50 });
    if (res?.ok) {
      const backups = (res.backups || []) as BackupHistoryItem[];
      const selectedByHistory: Record<string, string[]> = {};
      for (const b of backups) selectedByHistory[b.history_id] = [...(b.remaining_paths?.length ? b.remaining_paths : b.applied_files)];
      backupDrawer = { projectId: pid, backups, selectedByHistory };
      render();
    } else showToast("error", res?.error_message || "加载恢复点历史失败");
    return;
  }
  if (action === "close-backup-drawer" && !busy) { backupDrawer = null; render(); return; }
  if (action === "rollback-history-item" && backupDrawer) {
    const hid = target.dataset.hid;
    if (!hid) return;
    const item = backupDrawer.backups.find((b) => b.history_id === hid);
    const avail = item?.remaining_paths?.length ? item.remaining_paths : item?.applied_files ?? [];
    const picked = (backupDrawer.selectedByHistory[hid] ?? avail).filter((p) => avail.includes(p));
    const selected_paths = picked.length > 0 && picked.length < avail.length ? picked : undefined;
    confirmModalDraft = {
      title: "确认还原恢复点",
      message: `将还原该项目的 ${selected_paths ? `${selected_paths.length} 个已选文件` : `全部 ${avail.length} 个文件`}（如有新改动会弹出冲突确认）。`,
      confirmLabel: "确认还原",
      danger: true,
      onConfirm: async () => executeRollbackHistory(hid, selected_paths, false),
    };
    render();
    return;
  }
  if (action === "del-proj") {
    const pid = target.dataset.pid!;
    confirmModalDraft = {
      title: `确认移除项目 ${pid}`,
      message: "仅从 Codex Bridge 中解除登记，不会删除电脑上的原项目文件夹。确认移除吗？",
      confirmLabel: "确认移除",
      danger: true,
      onConfirm: async () => {
        const res = await callAppTool("app_delete_project", { project_id: pid });
        if (res?.ok) { applyIncomingState(res.state as DashboardState, false); showToast("success", `已移除项目 ${pid}`); }
        else showToast("error", res?.error_message || "删除失败");
      },
    };
    render();
    return;
  }

  // Settings Toggles & Save
  if (action === "toggle-auto-ws" && state) {
    syncSettingsDraftFromDom();
    const d = getSettingsDraft(state);
    const nextVal = !d.auto_use_active_workspace;
    const res = await callAppTool("app_save_settings", buildSettingsPayload(state.settings, { auto_use_active_workspace: nextVal }));
    if (res?.ok) { applyIncomingState(res.state as DashboardState, false); showToast("success", nextVal ? "已开启：默认直接使用当前对话文件夹" : "已关闭自动跟随"); }
    else showToast("error", res?.error_message || "切换开关失败");
    return;
  }
  if (action === "apply-scenario" && state) {
    syncSettingsDraftFromDom();
    const draft = getSettingsDraft(state);
    const sc = target.dataset.scenario;
    const models = state.available_models || [];
    const pickSlug = (cands: string[], fb: string) => cands.find((slug) => models.some((m) => m.slug === slug)) ?? fb;
    if (sc === "daily_fast") {
      draft.model_select = ""; draft.model_custom = ""; draft.reasoning_effort = "medium"; draft.ignore_user_config = true;
      draft.default_wait_seconds = "45"; draft.max_wait_seconds = "55"; draft.default_job_timeout_seconds = "300"; draft.idle_timeout_seconds = "120"; draft.max_result_bytes = "32768";
      showToast("success", "已填入「日常极速」预设，点击下方或悬浮条保存生效");
    } else if (sc === "deep_refactor") {
      const mSlug = pickSlug(["gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol"], draft.model_select);
      draft.model_select = mSlug; if (mSlug !== "__custom__") draft.model_custom = "";
      const found = models.find((m) => m.slug === mSlug);
      draft.reasoning_effort = found?.efforts?.includes("high") ? "high" : (found?.default_reasoning_level || "high");
      draft.ignore_user_config = true; draft.default_wait_seconds = "55"; draft.max_wait_seconds = "55"; draft.default_job_timeout_seconds = "600"; draft.idle_timeout_seconds = "180"; draft.max_result_bytes = "65536";
      showToast("success", "已填入「深度攻坚」预设，点击保存生效");
    } else if (sc === "budget_lite") {
      const mSlug = pickSlug(["gpt-6-luna", "gpt-5.6-luna"], draft.model_select);
      draft.model_select = mSlug; if (mSlug !== "__custom__") draft.model_custom = "";
      const found = models.find((m) => m.slug === mSlug);
      draft.reasoning_effort = found?.efforts?.includes("low") ? "low" : (found?.default_reasoning_level || "low");
      draft.ignore_user_config = true; draft.default_wait_seconds = "35"; draft.max_wait_seconds = "45"; draft.default_job_timeout_seconds = "180"; draft.idle_timeout_seconds = "90"; draft.max_result_bytes = "24576";
      showToast("success", "已填入「省额轻改」预设，点击保存生效");
    }
    render();
    return;
  }
  if (action === "quick-budget-preset" && state) {
    const models = state.available_models || [];
    const budgetModel = ["gpt-6-luna", "gpt-5.6-luna"].find((slug) => models.some((m) => m.slug === slug)) ?? state.settings.codex_model;
    const found = models.find((m) => m.slug === budgetModel);
    const lowEffort = found?.efforts?.includes("low") ? "low" : (found?.default_reasoning_level || "low");
    const res = await callAppTool("app_save_settings", buildSettingsPayload(state.settings, { codex_model: budgetModel, reasoning_effort: lowEffort, ignore_user_config: true }));
    if (res?.ok) { applyIncomingState(res.state as DashboardState, false); showToast("success", `已切换到省额策略：${budgetModel || "默认"} (${lowEffort})`); }
    else showToast("error", res?.error_message || "切换省额配置失败");
    return;
  }
  if (action === "discard-settings" && state) { initSettingsDraftFromState(state); render(); showToast("success", "已放弃未保存修改"); return; }
  if (action === "save-settings" && state) {
    syncSettingsDraftFromDom();
    const draft = getSettingsDraft(state);
    const codexModel = draft.model_select === "__custom__" ? draft.model_custom.trim() : draft.model_select;
    if (draft.model_select === "__custom__" && !codexModel) { showToast("error", "请输入自定义模型名称。"); return; }
    const idleTimeout = Number(draft.idle_timeout_seconds);
    if (draft.idle_timeout_seconds === "" || !Number.isSafeInteger(idleTimeout) || idleTimeout < 0) { showToast("error", "连续无输出卡死判定需填写非负整数。"); return; }

    const res = await callAppTool("app_save_settings", {
      codex_exe: draft.codex_exe,
      codex_model: codexModel,
      reasoning_effort: draft.reasoning_effort,
      ignore_user_config: draft.ignore_user_config,
      default_wait_seconds: Number(draft.default_wait_seconds || 45),
      max_wait_seconds: Number(draft.max_wait_seconds || 55),
      default_job_timeout_seconds: Number(draft.default_job_timeout_seconds || 300),
      max_result_bytes: Number(draft.max_result_bytes || 32768),
      auto_use_active_workspace: draft.auto_use_active_workspace,
      idle_timeout_seconds: idleTimeout,
      max_retained_tasks: draft.max_retained_tasks,
      max_retained_backups: draft.max_retained_backups,
      sound_enabled: draft.sound_enabled,
      motion_enabled: draft.motion_enabled,
      currency: "USD",
      fx_rate_cny: state.settings.fx_rate_cny ?? 7.25,
      allow_model_override: draft.allow_model_override,
      max_reasoning_effort: draft.max_reasoning_effort,
      antigravity_plan_tier: state.settings.antigravity_plan_tier ?? "",
    });
    if (res?.ok) { applyIncomingState(res.state as DashboardState, false); showToast("success", "配置已保存并热生效！"); }
    else showToast("error", res?.error_message || "保存设置失败");
  }
});

// Register all host handlers strictly BEFORE app.connect()
app.ontoolinput = () => { if (!state) render(); };
app.ontoolresult = (result) => {
  const parsed = parseArgsJson(result);
  if (parsed?.ok && parsed?.settings && parsed?.projects) {
    stateRevision++;
    applyIncomingState(parsed as DashboardState, true);
    renderBackground();
    void refreshLatestTaskResult();
  }
};
app.onhostcontextchanged = (ctx) => {
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};

async function bootstrap(): Promise<void> {
  await app.connect();
  const ctx = app.getHostContext();
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  await refreshState(false);
}

initKineticEngine();

bootstrap().catch((err) => {
  const root = document.getElementById("root");
  if (root) root.innerHTML = `<div class="shell-loading">初始化失败：${esc(err?.message || String(err))}</div>`;
});
