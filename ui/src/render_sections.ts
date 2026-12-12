import { renderDiffViewer, type DiffViewMode } from "./diff_viewer";
import { renderProjectEditor } from "./modals";
import type {
  AntigravityAccountSnapshot, AntigravityBucket, AntigravityGroup, AntigravityModelStat,
  AntigravityRangeUsage, CustomSelectOpt, DashboardState, EventFilter, EventItem,
  EventTimeWindow, HealthCheckId, HealthReport, JobProgress, MetricMode,
  OverviewEngineFilter, ProjectEditorDraft, RangeFilter, RollingBucket,
  SettingsSubTab, TaskDetail, VerificationCheck,
} from "./types";
import {
  buildEffortSelectOptions, buildModelSelectOptions, esc, evTotalTokens, fmtBytes, fmtCountdown,
  fmtDateShort, fmtDateTime, fmtDurationShort, fmtElapsed, fmtMoney, fmtRelativeTime, fmtTokens,
  isActiveJob, livePhaseText, renderCustomSelect, RETENTION_BACKUP_OPTIONS,
  RETENTION_TASK_OPTIONS, statusBadgeHtml,
} from "./utils";
import { isMotionPaused } from "./kinetic";

const PALETTE = ["#4272f5", "#c87b33", "#10a37f", "#8b5cf6", "#e0566b", "#0891b2"];

export type EngineBrand = "codex" | "agy";
let engineIconSeq = 0;

export function renderEngineIcon(brand: EngineBrand, size: "sm" | "md" = "md"): string {
  const px = size === "sm" ? 14 : 19;
  const uid = `cb-ico-${++engineIconSeq}`;
  let inner = "";
  if (brand === "codex") {
    inner = `<svg width="${px}" height="${px}" viewBox="0 0 32 32" fill="none" aria-hidden="true">
      <defs>
        <linearGradient id="${uid}-g" gradientUnits="userSpaceOnUse" x1="6" y1="4" x2="25" y2="28">
          <stop offset="0%" stop-color="#b490ff"/>
          <stop offset="50%" stop-color="#5e60ff"/>
          <stop offset="100%" stop-color="#1724ff"/>
        </linearGradient>
      </defs>
      <g fill="url(#${uid}-g)">
        <circle cx="16" cy="9.8" r="6.2"/>
        <circle cx="21.4" cy="12.9" r="6.2"/>
        <circle cx="21.4" cy="19.1" r="6.2"/>
        <circle cx="16" cy="22.2" r="6.2"/>
        <circle cx="10.6" cy="19.1" r="6.2"/>
        <circle cx="10.6" cy="12.9" r="6.2"/>
        <circle cx="16" cy="16" r="7.2"/>
      </g>
      <path d="M11 12.2L14.9 16L11 19.8M16.5 19.8H21.3" stroke="#ffffff" stroke-width="2.55" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`;
  } else {
    const archPath = "M16 4.2C18.6 4.2 20.6 8.2 22.8 15.8C24.4 21.4 26.2 25 28.5 26.8C29 27.2 28.4 28 27.5 27.8C24.6 27.2 22.8 25 20.9 21.3C19.3 18.2 18 16 16 16C14 16 12.7 18.2 11.1 21.3C9.2 25 7.4 27.2 4.5 27.8C3.6 28 3 27.2 3.5 26.8C5.8 25 7.6 21.4 9.2 15.8C11.4 8.2 13.4 4.2 16 4.2Z";
    inner = `<svg width="${px}" height="${px}" viewBox="0 0 32 32" fill="none" aria-hidden="true">
      <defs>
        <clipPath id="${uid}-c"><path d="${archPath}"/></clipPath>
        <radialGradient id="${uid}-grn" cx="50%" cy="50%" r="50%">
          <stop offset="0%" stop-color="#22c55e" stop-opacity="0.96"/>
          <stop offset="100%" stop-color="#22c55e" stop-opacity="0"/>
        </radialGradient>
        <radialGradient id="${uid}-yel" cx="50%" cy="50%" r="50%">
          <stop offset="0%" stop-color="#facc15" stop-opacity="0.96"/>
          <stop offset="100%" stop-color="#facc15" stop-opacity="0"/>
        </radialGradient>
        <radialGradient id="${uid}-red" cx="50%" cy="50%" r="50%">
          <stop offset="0%" stop-color="#ff3517" stop-opacity="0.98"/>
          <stop offset="100%" stop-color="#ff3517" stop-opacity="0"/>
        </radialGradient>
      </defs>
      <g clip-path="url(#${uid}-c)">
        <rect width="32" height="32" fill="#0b84ff"/>
        <circle cx="9.2" cy="18.2" r="7.5" fill="url(#${uid}-grn)"/>
        <circle cx="12.2" cy="11.2" r="6.8" fill="url(#${uid}-yel)"/>
        <circle cx="17.8" cy="7.2" r="7.2" fill="url(#${uid}-red)"/>
      </g>
    </svg>`;
  }
  return `<span class="engine-mark ${brand} ${size}" aria-hidden="true">${inner}</span>`;
}

function renderEngineScopePills(scope: OverviewEngineFilter, ariaLabel: string): string {
  return `
    <div class="mini-pills engine-scope-pills" role="group" aria-label="${esc(ariaLabel)}">
      <button type="button" class="mini-pill ${scope === "all" ? "active" : ""}" data-ov-engine="all" data-tip="全部双引擎（Codex + Antigravity）" aria-label="全部双引擎">全部</button>
      <button type="button" class="mini-pill icon-pill ${scope === "codex" ? "active" : ""}" data-ov-engine="codex" data-tip="仅查看 Codex" aria-label="仅查看 Codex">${renderEngineIcon("codex", "sm")}</button>
      <button type="button" class="mini-pill icon-pill ${scope === "agy" ? "active" : ""}" data-ov-engine="agy" data-tip="仅查看 Antigravity" aria-label="仅查看 Antigravity">${renderEngineIcon("agy", "sm")}</button>
    </div>
  `;
}

export type ModelEffortSortKey =
  | "requests"
  | "success_rate"
  | "p50_latency_s"
  | "clean_tps"
  | "cache_hit_rate"
  | "avg_cost_usd";

export interface SettingsDraftState {
  codex_exe: string;
  model_select: string;
  model_custom: string;
  reasoning_effort: string;
  ignore_user_config: boolean;
  auto_use_active_workspace: boolean;
  default_wait_seconds: string;
  max_wait_seconds: string;
  default_job_timeout_seconds: string;
  max_result_bytes: string;
  idle_timeout_seconds: string;
  max_retained_tasks: number;
  max_retained_backups: number;
  sound_enabled: boolean;
  motion_enabled: boolean;
  allow_model_override: boolean;
  max_reasoning_effort: string;
}

export interface UiRenderContext {
  rangeFilter: RangeFilter;
  ovEngineFilter: OverviewEngineFilter;
  heatmapMetric: MetricMode;
  projectMetric: MetricMode;
  hourlyMetric: MetricMode;
  ovProjectFilter: string;
  ovModelFilter: string;
  meSortKey: ModelEffortSortKey;
  meSortAsc: boolean;
  eventFilter: EventFilter;
  eventProjectFilter: string;
  eventSearchQuery: string;
  eventTimeWindow: EventTimeWindow | null;
  eventVisibleLimit: number;
  eventCompactMode: boolean;
  eventGroupByTask: boolean;
  quotaDisplayMode: "remaining" | "used";
  selectedAgyEmail: string;
  settingsSubTab: SettingsSubTab;
  settingsSearch: string;
  configImportText: string;
  openSelectId: string | null;
  busy: boolean;
  healthReport: HealthReport | null;
  editingProject: ProjectEditorDraft | null;
  selectedTaskDetail: TaskDetail | null;
  selectedDetailJobId: string | null;
  diffViewMode: DiffViewMode;
  diffActivePath: string | null;
  diffSelectedPaths: Set<string>;
  diffReviewedPaths: Set<string>;
  diffFilterText: string;
  diffSoftWrap: boolean;
  diffFullscreen: boolean;
  settingsDraft: SettingsDraftState;
  settingsDirty: boolean;
}

export const HEALTH_LABELS = { ok: "正常", warn: "需留意", error: "需修复" };
export const HEALTH_CHECKS: Record<HealthCheckId, { title: string; advice: string; command?: string }> = {
  codex_exe: {
    title: "Codex 程序",
    advice: "检查 Codex CLI 是否已安装或是否存在 Store 权限限制，再核对 Codex 程序路径。",
    command: "Get-Command codex -ErrorAction SilentlyContinue",
  },
  codex_login: {
    title: "Codex 登录",
    advice: "在 PowerShell 中启动登录，再按提示使用 ChatGPT 账号登录。",
    command: "codex login",
  },
  windows_sandbox: {
    title: "Windows 沙盒",
    advice: "打开 Codex 配置，在 [windows] 节设置 sandbox = \"unelevated\"，Bridge 也会自动按非提权模式启动以免弹窗阻塞。",
    command: 'notepad (Join-Path $(if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME ".codex" }) "config.toml")',
  },
  data_dir_rw: {
    title: "数据目录读写",
    advice: "检查数据目录是否存在、当前账号是否有写入权限，以及磁盘空间是否充足。",
  },
  projects_integrity: {
    title: "项目文件夹",
    advice: "重新选择失效的项目文件夹。有安全锁的项目请确认进程已退出后到「设置 → 安全与维护」解锁。",
  },
};

export function renderSkeletonShell(busy: boolean): string {
  return `
    <div class="app-container">
      <div class="topbar">
        <div class="brand">
          <span class="brand-icon" aria-hidden="true"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M7.3 8.4 C9.5 4.8 14.5 4.8 16.7 8.4"/><circle cx="5.5" cy="9.5" r="2"/><circle cx="18.5" cy="9.5" r="2"/><path d="M6.5 14.5 L9.5 17 L6.5 19.5"/><path d="M12 19.5 H17.5"/></svg></span>
          <div>
            <div class="brand-title-row"><h1 class="brand-title">Codex Bridge</h1></div>
            <p class="brand-sub">${busy ? "正在读取本地状态与全盘遥测…" : "正在连接 Codex Bridge…"}</p>
          </div>
        </div>
      </div>
      <div class="kpi-grid">
        <div class="skeleton-card"><div class="sk-line w40"></div><div class="sk-val"></div><div class="sk-line w80"></div></div>
        <div class="skeleton-card"><div class="sk-line w40"></div><div class="sk-val"></div><div class="sk-line w80"></div></div>
        <div class="skeleton-card"><div class="sk-line w40"></div><div class="sk-val"></div><div class="sk-line w80"></div></div>
        <div class="skeleton-card"><div class="sk-line w40"></div><div class="sk-val"></div><div class="sk-line w80"></div></div>
      </div>
      <div class="skeleton-card" style="height:150px;margin-bottom:14px"><div class="sk-line w40"></div><div class="sk-line w90"></div></div>
      <div class="skeleton-card" style="height:190px"><div class="sk-line w40"></div><div class="sk-line w70"></div></div>
    </div>
  `;
}

export function filterEventsByRange(
  s: DashboardState,
  rangeFilter: RangeFilter
): { list: EventItem[]; startMs: number; endMs: number } {
  const now = Date.now();
  let startMs = 0;
  if (rangeFilter === "7d") {
    startMs = now - 7 * 86400 * 1000;
  } else if (rangeFilter === "30d") {
    startMs = now - 30 * 86400 * 1000;
  } else if (rangeFilter === "quota_cycle") {
    const secReset = s.quota?.codex_snapshot?.secondary?.resets_at;
    startMs = secReset ? (secReset - 7 * 86400) * 1000 : now - 7 * 86400 * 1000;
  } else {
    const oldest = s.events.length
      ? Math.min(...s.events.map((e) => Date.parse(e.started_at ?? "") || now))
      : now - 7 * 86400 * 1000;
    startMs = oldest;
  }
  const filtered =
    rangeFilter === "all"
      ? [...s.events]
      : s.events.filter((e) => (Date.parse(e.started_at ?? "") || 0) >= startMs);
  return { list: filtered, startMs, endMs: now };
}

function buildSparklineSvg(values: number[], color: string, gradId: string): string {
  const w = 240;
  const h = 34;
  const raw = values.length ? values : [0, 0];
  const pts = raw.length === 1 ? [raw[0], raw[0]] : raw;
  const maxV = Math.max(...pts, 1);
  const step = w / Math.max(1, pts.length - 1);
  const coords = pts.map((v, i) => ({ x: i * step, y: h - 5 - (v / maxV) * (h - 11) }));

  let lineD = `M ${coords[0].x.toFixed(1)},${coords[0].y.toFixed(1)}`;
  for (let i = 0; i < coords.length - 1; i++) {
    const p0 = coords[Math.max(0, i - 1)];
    const p1 = coords[i];
    const p2 = coords[i + 1];
    const p3 = coords[Math.min(coords.length - 1, i + 2)];
    const cp1x = p1.x + (p2.x - p0.x) / 6;
    const cp1y = Math.max(2, Math.min(h - 3, p1.y + (p2.y - p0.y) / 6));
    const cp2x = p2.x - (p3.x - p1.x) / 6;
    const cp2y = Math.max(2, Math.min(h - 3, p2.y - (p3.y - p1.y) / 6));
    lineD += ` C ${cp1x.toFixed(1)},${cp1y.toFixed(1)} ${cp2x.toFixed(1)},${cp2y.toFixed(1)} ${p2.x.toFixed(1)},${p2.y.toFixed(1)}`;
  }
  const lastPt = coords[coords.length - 1];
  const areaD = `${lineD} L ${lastPt.x.toFixed(1)},${h} L 0,${h} Z`;
  return `
    <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
      <defs>
        <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${color}" stop-opacity="0.24" />
          <stop offset="100%" stop-color="${color}" stop-opacity="0.0" />
        </linearGradient>
      </defs>
      <line x1="0" y1="${h - 4}" x2="${w}" y2="${h - 4}" stroke="var(--cb-border)" stroke-width="1" stroke-dasharray="3 3" />
      <path class="spark-area" d="${areaD}" fill="url(#${gradId})" />
      <path class="spark-line" d="${lineD}" pathLength="1" fill="none" stroke="${color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" />
      <circle class="spark-beacon" cx="${lastPt.x.toFixed(1)}" cy="${lastPt.y.toFixed(1)}" r="2.5" fill="${color}" />
    </svg>
  `;
}

function buildDonutSvg(
  slices: Array<{ label: string; value: number; color: string }>,
  centerVal: string,
  centerLabel: string
): string {
  const total = slices.reduce((acc, s) => acc + Math.max(0, s.value), 0);
  const r = 46;
  const c = 2 * Math.PI * r;
  let offset = 0;
  const circles =
    total > 0
      ? slices
          .map((s, idx) => {
            if (s.value <= 0) return "";
            const len = (s.value / total) * c;
            const el = `<circle class="donut-seg" data-slice-idx="${idx}" cx="64" cy="64" r="${r}" fill="none" stroke="${s.color}" stroke-width="15" stroke-dasharray="${len.toFixed(2)} ${(c - len).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" />`;
            offset += len;
            return el;
          })
          .join("")
      : `<circle cx="64" cy="64" r="${r}" fill="none" stroke="rgba(128,134,148,0.22)" stroke-width="15" />`;

  return `
    <div class="donut-svg-box">
      <svg viewBox="0 0 128 128" width="128" height="128" style="transform:rotate(-90deg)">
        ${circles}
      </svg>
      <div class="donut-center">
        <div class="donut-center-val">${esc(centerVal)}</div>
        <div class="donut-center-lbl">${esc(centerLabel)}</div>
      </div>
    </div>
  `;
}

function wowChipHtml(delta: number | null | undefined, suffix = "%"): string {
  if (delta === null || delta === undefined || !Number.isFinite(delta)) return "";
  const cls = delta > 0 ? "up" : delta < 0 ? "down" : "flat";
  const sign = delta > 0 ? "+" : "";
  return `<span class="wow-chip ${cls}" data-tip="与上一 7 天周期对比">${sign}${delta}${suffix}</span>`;
}

export function renderOverviewTab(s: DashboardState, ui: UiRenderContext): string {
  const cur = "USD";
  const fx = 7.25;
  const agyUsage = s.analytics?.antigravity_usage;
  const agyRange: AntigravityRangeUsage | null = agyUsage?.available ? agyUsage.ranges?.[ui.rangeFilter] ?? null : null;
  const scope: OverviewEngineFilter = agyRange ? ui.ovEngineFilter : "codex";
  const useCodex = scope !== "agy";
  const useAgy = scope !== "codex" && agyRange !== null;
  const hasOvFilter = ui.ovProjectFilter !== "all" || ui.ovModelFilter !== "all";

  const { list: rangeList, startMs, endMs } = filterEventsByRange(s, ui.rangeFilter);
  const list = rangeList.filter((e) => {
    if (ui.ovProjectFilter !== "all" && e.project_id !== ui.ovProjectFilter) return false;
    if (ui.ovModelFilter !== "all" && (e.model_used || "codex-default") !== ui.ovModelFilter) return false;
    return true;
  });

  const totalReq = list.length;
  const okReq = list.filter((e) => e.status === "completed").length;
  const errReq = list.filter((e) => e.status === "failed" || e.status === "timed_out").length;
  const otherReq = totalReq - okReq - errReq;

  let sumIn = 0;
  let sumCached = 0;
  let sumOut = 0;
  let sumCost = 0;
  let sumSaved = 0;
  for (const e of list) {
    const u = e.usage;
    if (u) {
      sumIn += Number(u.input_tokens || 0);
      sumCached += Number(u.cached_input_tokens || 0);
      sumOut += Number(u.output_tokens || 0);
    }
    sumCost += Number(e.cost_usd || 0);
    sumSaved += Number(e.saved_usd || 0);
  }
  const sumTokens = sumIn + sumOut;
  const cacheRate = sumIn > 0 ? ((sumCached / sumIn) * 100).toFixed(1) : "0.0";

  // Antigravity scoped aggregates (exact when unfiltered, project/model narrowed when cross-filtered)
  const agyModelsAll: AntigravityModelStat[] = agyRange?.models ?? [];
  const agyModelsFiltered = agyModelsAll.filter(
    (m) => ui.ovModelFilter === "all" || m.model === ui.ovModelFilter || m.display_name === ui.ovModelFilter
  );
  const agyProjsAll = agyRange?.projects ?? [];
  const agyProjsFiltered = agyProjsAll.filter(
    (p) => ui.ovProjectFilter === "all" || p.project_id === ui.ovProjectFilter
  );

  let agyReq = 0;
  let agyOk = 0;
  let agyIn = 0;
  let agyFreshIn = 0;
  let agyCached = 0;
  let agyOut = 0;
  let agyThink = 0;
  let agyTokens = 0;
  let agyCost = 0;
  let agySaved = 0;
  let agyAvgTps: number | null = agyRange?.avg_tps ?? null;
  let agyAvgDur: number | null = agyRange?.avg_duration_s ?? null;

  if (agyRange) {
    if (!hasOvFilter) {
      agyReq = agyRange.requests;
      agyOk = agyRange.completed;
      agyIn = agyRange.input_tokens;
      agyFreshIn = agyRange.fresh_input_tokens;
      agyCached = agyRange.cached_input_tokens;
      agyOut = agyRange.output_tokens;
      agyThink = agyRange.thinking_tokens;
      agyTokens = agyRange.total_tokens;
      agyCost = agyRange.cost_usd;
      agySaved = agyRange.saved_usd;
    } else if (ui.ovModelFilter !== "all" && ui.ovProjectFilter === "all") {
      for (const m of agyModelsFiltered) {
        agyReq += m.requests;
        agyOk += m.completed;
        agyIn += m.input_tokens;
        agyFreshIn += m.fresh_input_tokens;
        agyCached += m.cached_input_tokens;
        agyOut += m.output_tokens;
        agyThink += m.thinking_tokens;
        agyTokens += m.total_tokens;
        agyCost += m.cost_usd;
        agySaved += m.saved_usd;
      }
      agyAvgTps = agyModelsFiltered[0]?.avg_tps ?? null;
      agyAvgDur = agyModelsFiltered[0]?.p50_latency_s ?? null;
    } else if (ui.ovProjectFilter !== "all" && ui.ovModelFilter === "all") {
      for (const p of agyProjsFiltered) {
        agyReq += p.requests;
        agyTokens += p.tokens;
        agyCost += p.cost_usd;
        agySaved += p.saved_usd;
      }
      const ratio = agyRange.total_tokens > 0 ? agyTokens / agyRange.total_tokens : 0;
      agyIn = Math.round(agyRange.input_tokens * ratio);
      agyFreshIn = Math.round(agyRange.fresh_input_tokens * ratio);
      agyCached = Math.round(agyRange.cached_input_tokens * ratio);
      agyOut = Math.round(agyRange.output_tokens * ratio);
      agyThink = Math.round(agyRange.thinking_tokens * ratio);
      agyOk = agyReq;
    }
  }
  const agyCacheRate = agyIn > 0 ? ((agyCached / agyIn) * 100).toFixed(1) : "0.0";

  const dispReq = (useCodex ? totalReq : 0) + (useAgy ? agyReq : 0);
  const dispTokens = (useCodex ? sumTokens : 0) + (useAgy ? agyTokens : 0);
  const dispIn = (useCodex ? sumIn : 0) + (useAgy ? agyIn : 0);
  const dispCached = (useCodex ? sumCached : 0) + (useAgy ? agyCached : 0);
  const dispOut = (useCodex ? sumOut : 0) + (useAgy ? agyOut : 0);
  const dispCost = (useCodex ? sumCost : 0) + (useAgy ? agyCost : 0);
  const dispSaved = (useCodex ? sumSaved : 0) + (useAgy ? agySaved : 0);
  const dispCacheRate = dispIn > 0 ? ((dispCached / dispIn) * 100).toFixed(1) : "0.0";
  const dispAvgCost = dispReq > 0 ? dispCost / dispReq : 0;

  const nBins = 14;
  const span = Math.max(3600_000, endMs - startMs);
  const codexReqBins = new Array<number>(nBins).fill(0);
  const codexTokBins = new Array<number>(nBins).fill(0);
  const codexCostBins = new Array<number>(nBins).fill(0);
  if (useCodex) {
    for (const e of list) {
      const ts = Date.parse(e.started_at ?? "");
      if (!Number.isFinite(ts)) continue;
      const idx = Math.min(nBins - 1, Math.max(0, Math.floor(((ts - startMs) / span) * nBins)));
      codexReqBins[idx] += 1;
      codexTokBins[idx] += evTotalTokens(e);
      codexCostBins[idx] += Number(e.cost_usd || 0);
    }
  }
  const agyBinsOk = useAgy && agyRange && !hasOvFilter;
  const reqBins = codexReqBins.map((v, i) => v + (agyBinsOk ? Number(agyRange!.bins.requests[i] || 0) : 0));
  const tokBins = codexTokBins.map((v, i) => v + (agyBinsOk ? Number(agyRange!.bins.tokens[i] || 0) : 0));
  const costBins = codexCostBins.map((v, i) => v + (agyBinsOk ? Number(agyRange!.bins.cost_usd[i] || 0) : 0));

  const snap = s.quota?.codex_snapshot;
  const resetHint = snap?.available
    ? ` · 5h重置 ${fmtDateTime(snap.primary?.resets_at)} · 7天重置 ${fmtDateTime(snap.secondary?.resets_at)}`
    : "";

  const agyHmMap = new Map<string, [number, number, number]>();
  if (agyBinsOk && agyRange) {
    for (const cell of agyRange.heatmap) {
      const [rIdx, cIdx, reqs, tok, cost] = cell;
      agyHmMap.set(`${rIdx}:${cIdx}`, [reqs, tok, cost]);
    }
  }

  const hmRows: string[] = [];
  let hmTicks: string[] = [];
  const metricVal = (e: EventItem): number =>
    ui.heatmapMetric === "requests" ? 1 : ui.heatmapMetric === "cost" ? Number(e.cost_usd || 0) : evTotalTokens(e);
  const agyCellMetric = (cell: [number, number, number] | undefined): number =>
    !cell ? 0 : ui.heatmapMetric === "requests" ? cell[0] : ui.heatmapMetric === "cost" ? cell[2] : cell[1];
  const hmLvPrefix = scope === "agy" ? "agy-lv" : "lv";

  if (ui.rangeFilter === "7d" || ui.rangeFilter === "quota_cycle") {
    const dayCount = 7;
    const colsPerDay = 8;
    const totalCols = dayCount * colsPerDay;
    const rowsCount = 6;
    const grid: number[][] = Array.from({ length: rowsCount }, () => new Array<number>(totalCols).fill(0));
    const agyGrid: number[][] = Array.from({ length: rowsCount }, () => new Array<number>(totalCols).fill(0));
    const bounds: Array<Array<{ minTs: number; maxTs: number } | null>> = Array.from(
      { length: rowsCount },
      () => new Array<{ minTs: number; maxTs: number } | null>(totalCols).fill(null)
    );
    const baseDay = new Date();
    baseDay.setHours(0, 0, 0, 0);
    const firstDayMs = baseDay.getTime() - (dayCount - 1) * 86400_000;
    if (useCodex) {
      for (const e of list) {
        const d = new Date(e.started_at ?? "");
        const ts = d.getTime();
        if (Number.isNaN(ts)) continue;
        const dayOffset = Math.floor((ts - firstDayMs) / 86400_000);
        if (dayOffset < 0 || dayOffset >= dayCount) continue;
        const hr = d.getHours();
        const min = d.getMinutes();
        const cIdx = dayOffset * colsPerDay + Math.floor(hr / 3);
        const rIdx = Math.min(rowsCount - 1, Math.floor(((hr % 3) * 60 + min) / 30));
        grid[rIdx][cIdx] += metricVal(e);
        const b = bounds[rIdx][cIdx];
        bounds[rIdx][cIdx] = b
          ? { minTs: Math.min(b.minTs, ts), maxTs: Math.max(b.maxTs, ts) }
          : { minTs: ts, maxTs: ts };
      }
    }
    let maxCell = 0;
    for (let r = 0; r < rowsCount; r++) {
      for (let c = 0; c < totalCols; c++) {
        const av = agyCellMetric(agyHmMap.get(`${r}:${c}`));
        agyGrid[r][c] = av;
        maxCell = Math.max(maxCell, grid[r][c] + av);
      }
    }
    const fmtHmVal = (v: number): string =>
      ui.heatmapMetric === "requests" ? `${v} 次` : ui.heatmapMetric === "cost" ? fmtMoney(v, cur, fx) : `${fmtTokens(v)} Token`;
    for (let r = 0; r < rowsCount; r++) {
      const cells = grid[r]
        .map((cv, c) => {
          const av = agyGrid[r][c];
          const v = cv + av;
          const lv = v <= 0 || maxCell <= 0 ? "" : v / maxCell >= 0.75 ? `${hmLvPrefix}4` : v / maxCell >= 0.45 ? `${hmLvPrefix}3` : v / maxCell >= 0.2 ? `${hmLvPrefix}2` : `${hmLvPrefix}1`;
          const dayIdx = Math.floor(c / colsPerDay);
          const colStartMin = (c % colsPerDay) * 180 + r * 30;
          const sh = String(Math.floor(colStartMin / 60)).padStart(2, "0");
          const sm = String(colStartMin % 60).padStart(2, "0");
          const splitNote = useCodex && useAgy && cv > 0 && av > 0 ? ` (Codex ${fmtHmVal(cv)} / AGY ${fmtHmVal(av)})` : "";
          const dateStr = fmtDateShort(firstDayMs + dayIdx * 86400_000);
          const title = `${dateStr} ${sh}:${sm} · ${fmtHmVal(v)}${splitNote}`;
          const b = bounds[r][c];
          if (b && cv > 0) {
            return `<div class="hm-cell ${lv} clickable" role="button" tabindex="0" data-tip="${esc(title)}（点击下钻 Codex 记录）" aria-label="${esc(title)}" data-hm-start="${b.minTs}" data-hm-end="${b.maxTs}" data-hm-label="${esc(`${dateStr} ${sh}:${sm}`)}"></div>`;
          }
          return `<div class="hm-cell ${lv}" data-tip="${esc(title)}" aria-label="${esc(title)}"></div>`;
        })
        .join("");
      hmRows.push(`<div class="heatmap-row" style="grid-template-columns:repeat(56,minmax(7px,1fr))">${cells}</div>`);
    }
    hmTicks = [0, 1, 3, 5, 6].map((d) => fmtDateShort(firstDayMs + d * 86400_000));
  } else {
    const colDays = 30;
    const colsPerDay = 2;
    const totalCols = colDays * colsPerDay;
    const rowsCount = 6;
    const grid: number[][] = Array.from({ length: rowsCount }, () => new Array<number>(totalCols).fill(0));
    const agyGrid: number[][] = Array.from({ length: rowsCount }, () => new Array<number>(totalCols).fill(0));
    const bounds: Array<Array<{ minTs: number; maxTs: number } | null>> = Array.from(
      { length: rowsCount },
      () => new Array<{ minTs: number; maxTs: number } | null>(totalCols).fill(null)
    );
    const stepDayMs = Math.max(86400_000, (endMs - startMs) / colDays);
    if (useCodex) {
      for (const e of list) {
        const t = Date.parse(e.started_at ?? "");
        if (!Number.isFinite(t)) continue;
        const dayIdx = Math.min(colDays - 1, Math.max(0, Math.floor((t - startMs) / stepDayMs)));
        const hr = new Date(t).getHours();
        const cIdx = dayIdx * colsPerDay + (hr >= 12 ? 1 : 0);
        const rIdx = Math.min(rowsCount - 1, Math.floor((hr % 12) / 2));
        grid[rIdx][cIdx] += metricVal(e);
        const b = bounds[rIdx][cIdx];
        bounds[rIdx][cIdx] = b ? { minTs: Math.min(b.minTs, t), maxTs: Math.max(b.maxTs, t) } : { minTs: t, maxTs: t };
      }
    }
    let maxCell = 0;
    for (let r = 0; r < rowsCount; r++) {
      for (let c = 0; c < totalCols; c++) {
        const av = agyCellMetric(agyHmMap.get(`${r}:${c}`));
        agyGrid[r][c] = av;
        maxCell = Math.max(maxCell, grid[r][c] + av);
      }
    }
    const fmtHmVal = (v: number): string =>
      ui.heatmapMetric === "requests" ? `${v} 次` : ui.heatmapMetric === "cost" ? fmtMoney(v, cur, fx) : `${fmtTokens(v)} Token`;
    for (let r = 0; r < rowsCount; r++) {
      const cells = grid[r]
        .map((cv, c) => {
          const av = agyGrid[r][c];
          const v = cv + av;
          const lv = v <= 0 || maxCell <= 0 ? "" : v / maxCell >= 0.75 ? `${hmLvPrefix}4` : v / maxCell >= 0.45 ? `${hmLvPrefix}3` : v / maxCell >= 0.2 ? `${hmLvPrefix}2` : `${hmLvPrefix}1`;
          const dayIdx = Math.floor(c / colsPerDay);
          const halfStartHr = (c % colsPerDay) * 12 + r * 2;
          const splitNote = useCodex && useAgy && cv > 0 && av > 0 ? ` (Codex ${fmtHmVal(cv)} / AGY ${fmtHmVal(av)})` : "";
          const dateStr = fmtDateShort(startMs + dayIdx * stepDayMs);
          const winStr = `${String(halfStartHr).padStart(2, "0")}:00-${String(halfStartHr + 2).padStart(2, "0")}:00`;
          const title = `${dateStr} ${winStr} · ${fmtHmVal(v)}${splitNote}`;
          const b = bounds[r][c];
          if (b && cv > 0) {
            return `<div class="hm-cell ${lv} clickable" role="button" tabindex="0" data-tip="${esc(title)}（点击下钻 Codex 记录）" aria-label="${esc(title)}" data-hm-start="${b.minTs}" data-hm-end="${b.maxTs}" data-hm-label="${esc(`${dateStr} ${winStr}`)}"></div>`;
          }
          return `<div class="hm-cell ${lv}" data-tip="${esc(title)}" aria-label="${esc(title)}"></div>`;
        })
        .join("");
      hmRows.push(`<div class="heatmap-row" style="grid-template-columns:repeat(60,minmax(7px,1fr))">${cells}</div>`);
    }
    hmTicks = [0, 7, 15, 22, 29].map((d) => fmtDateShort(startMs + d * stepDayMs));
  }

  const modelMap = new Map<string, { model: string; label: string; engine: "codex" | "agy"; reqs: number; ok: number; inTok: number; cachedTok: number; outTok: number; cost: number }>();
  const projMap = new Map<string, { pid: string; reqs: number; tokens: number; cost: number }>();
  if (useCodex) {
    for (const e of list) {
      const m = e.model_used || "codex-default";
      const key = `codex:${m}`;
      const ma = modelMap.get(key) ?? { model: m, label: m, engine: "codex" as const, reqs: 0, ok: 0, inTok: 0, cachedTok: 0, outTok: 0, cost: 0 };
      ma.reqs += 1;
      if (e.status === "completed") ma.ok += 1;
      if (e.usage) {
        ma.inTok += Number(e.usage.input_tokens || 0);
        ma.cachedTok += Number(e.usage.cached_input_tokens || 0);
        ma.outTok += Number(e.usage.output_tokens || 0);
      }
      ma.cost += Number(e.cost_usd || 0);
      modelMap.set(key, ma);

      const p = e.project_id || "unknown";
      const pa = projMap.get(p) ?? { pid: p, reqs: 0, tokens: 0, cost: 0 };
      pa.reqs += 1;
      pa.tokens += evTotalTokens(e);
      pa.cost += Number(e.cost_usd || 0);
      projMap.set(p, pa);
    }
  }
  if (useAgy && agyRange) {
    if (ui.ovProjectFilter === "all") {
      for (const m of agyModelsFiltered) {
        const key = `agy:${m.model}`;
        modelMap.set(key, {
          model: m.model,
          label: m.display_name,
          engine: "agy",
          reqs: m.requests,
          ok: m.completed,
          inTok: m.input_tokens,
          cachedTok: m.cached_input_tokens,
          outTok: m.output_tokens,
          cost: m.cost_usd,
        });
      }
    }
    for (const p of agyProjsFiltered) {
      const pa = projMap.get(p.project_id) ?? { pid: p.project_id, reqs: 0, tokens: 0, cost: 0 };
      pa.reqs += p.requests;
      pa.tokens += p.tokens;
      pa.cost += p.cost_usd;
      projMap.set(p.project_id, pa);
    }
  }

  const agyPalette = ["#10a37f", "#0891b2", "#8b5cf6", "#c87b33", "#e0566b", "#4272f5"];
  const modelsArr = Array.from(modelMap.values()).sort((a, b) => b.inTok + b.outTok - (a.inTok + a.outTok));
  const projsArr = Array.from(projMap.values()).sort((a, b) => b.tokens - a.tokens);

  const tokenSlices = modelsArr.map((m, idx) => ({
    label: m.model,
    displayLabel: m.label,
    engine: m.engine,
    value: m.inTok + m.outTok,
    color: (m.engine === "agy" ? agyPalette[idx % agyPalette.length] : PALETTE[idx % PALETTE.length]),
  }));
  const costSlices = [...modelsArr]
    .sort((a, b) => b.cost - a.cost)
    .map((m, idx) => ({
      label: m.model,
      displayLabel: m.label,
      engine: m.engine,
      value: m.cost,
      color: (m.engine === "agy" ? agyPalette[idx % agyPalette.length] : PALETTE[idx % PALETTE.length]),
    }));
  const buildLegend = (
    slices: Array<{ label: string; displayLabel: string; engine: "codex" | "agy"; value: number; color: string }>,
    fmtFn: (v: number) => string
  ): string => {
    const sum = slices.reduce((a, b) => a + b.value, 0);
    if (!slices.length || sum <= 0) return '<div class="muted">暂无分布数据</div>';
    return slices.map((sl, idx) => `
      <div class="legend-item clickable" data-donut-idx="${idx}" data-action="ov-filter-model" data-val="${esc(sl.label)}" data-tip="点击联动筛选模型 ${esc(sl.displayLabel)}">
        <span class="legend-name">${renderEngineIcon(sl.engine, "sm")}<span class="mono">${esc(sl.displayLabel)}</span></span>
        <span class="legend-vals"><span>${fmtFn(sl.value)}</span><span class="muted">${((sl.value / sum) * 100).toFixed(1)}%</span></span>
      </div>
    `).join("");
  };

  const projMetricVal = (p: { reqs: number; tokens: number; cost: number }): number =>
    ui.projectMetric === "requests" ? p.reqs : ui.projectMetric === "cost" ? p.cost : p.tokens;
  const projSum = projsArr.reduce((acc, p) => acc + projMetricVal(p), 0);
  const projSlices = projsArr.map((p, idx) => ({ label: p.pid, value: projMetricVal(p), color: PALETTE[idx % PALETTE.length] }));
  const projCenterVal = ui.projectMetric === "requests" ? `${projSum}` : ui.projectMetric === "cost" ? fmtMoney(projSum, cur, fx) : fmtTokens(projSum);
  const projCenterLbl = ui.projectMetric === "requests" ? "次" : ui.projectMetric === "cost" ? "费用" : "Token";
  const projRowsHtml = projsArr.length > 0
    ? projsArr.map((p, idx) => {
        const v = projMetricVal(p);
        const pct = projSum > 0 ? Math.round((v / projSum) * 100) : 0;
        const vStr = ui.projectMetric === "requests" ? `${p.reqs} 次` : ui.projectMetric === "cost" ? fmtMoney(p.cost, cur, fx) : fmtTokens(p.tokens);
        return `
          <div class="proj-breakdown-row clickable" data-donut-idx="${idx}" data-action="ov-filter-proj" data-val="${esc(p.pid)}" data-tip="点击联动筛选项目 ${esc(p.pid)}" style="margin-bottom:10px">
            <div class="legend-item" style="margin-bottom:4px">
              <span class="legend-name"><span class="dot" style="background:${PALETTE[idx % PALETTE.length]}"></span><strong class="mono">${esc(p.pid)}</strong> <span class="muted">${pct}%</span></span>
              <span class="legend-vals"><span>${vStr}</span><span class="muted">${p.reqs} 次</span></span>
            </div>
            <div class="progress-track" style="height:7px"><div class="progress-fill" style="width:${pct}%;background:${PALETTE[idx % PALETTE.length]}"></div></div>
          </div>
        `;
      }).join("")
    : '<div class="muted">当前范围内暂无项目用量记录</div>';

  // Project 28-slot strips + Git status
  const gitMap = s.analytics?.git_state ?? {};
  const stripMap = s.analytics?.project_strips ?? {};
  const stripPids = Array.from(new Set([...s.projects.map((p) => p.project_id), ...Object.keys(stripMap)]));
  const projStripsHtml = stripPids.length > 0
    ? stripPids.map((pid) => {
        const recent = (stripMap[pid] ?? []).slice(0, 28).reverse();
        const pad = 28 - recent.length;
        const slots: string[] = [];
        for (let i = 0; i < pad; i++) slots.push('<div class="health-slot"></div>');
        for (const sl of recent) {
          const cls = sl.status === "completed" ? "ok" : sl.status === "failed" || sl.status === "timed_out" ? "err" : sl.status === "cancelled" ? "warn" : "run";
          const tip = `${pid} · ${sl.status} · ${fmtDateTime(sl.started_at)} · 点击定位任务`;
          const evMatch = s.events.find((x) => x.job_id === sl.job_id);
          const tid = evMatch?.task_id ?? "";
          slots.push(`<div class="health-slot ${cls} clickable" role="button" tabindex="0" data-tip="${esc(tip)}" data-slot-tid="${esc(tid)}" data-slot-jid="${esc(sl.job_id)}"></div>`);
        }
        const okC = recent.filter((x) => x.status === "completed").length;
        const sr = recent.length > 0 ? `${Math.round((okC / recent.length) * 100)}%` : "-";
        const gi = gitMap[pid];
        const gitPill = gi?.is_git
          ? gi.hazards.length
            ? `<span class="badge warn" data-tip="${esc(gi.warning)}">Git冲突状态</span>`
            : `<span class="badge mono">${esc(gi.branch || "git")}</span>`
          : "";
        return `
          <div class="health-row health-row-proj">
            <div class="health-proj-meta">
              <button type="button" class="link-btn mono" data-action="ov-filter-proj" data-val="${esc(pid)}" data-tip="按项目联动筛选概览">${esc(pid)}</button>
              ${gitPill}
            </div>
            <div class="health-slots" style="grid-template-columns:repeat(28,minmax(4px,1fr))">${slots.join("")}</div>
            <div class="health-rate">${sr}</div>
          </div>
        `;
      }).join("")
    : '<div class="muted">暂无已登记项目运行轨迹。</div>';

  // Sortable Model x Effort Matrix
  const meStats = [...(s.analytics?.model_effort_stats ?? [])].filter((r) => {
    if (ui.ovModelFilter !== "all" && r.model !== ui.ovModelFilter) return false;
    return true;
  });
  meStats.sort((a, b) => {
    const va = Number(a[ui.meSortKey] ?? -1);
    const vb = Number(b[ui.meSortKey] ?? -1);
    return ui.meSortAsc ? va - vb : vb - va;
  });
  const sortHdr = (key: ModelEffortSortKey, label: string) => {
    const arrow = ui.meSortKey === key ? (ui.meSortAsc ? " ↑" : " ↓") : "";
    return `<th class="sortable-th${ui.meSortKey === key ? " active" : ""}" data-action="me-sort" data-sort-key="${key}">${esc(label)}${arrow}</th>`;
  };
  const meRowsHtml = meStats.length > 0
    ? meStats.map((r) => `
        <tr class="clickable" data-action="ov-filter-model" data-val="${esc(r.model)}" data-tip="点击按模型 ${esc(r.model)} 联动筛选">
          <td><span class="mono">${esc(r.model)}</span> <span class="badge">${esc(r.effort)}</span></td>
          <td>${r.requests}</td>
          <td><span class="badge ${r.success_rate >= 85 ? "ok" : r.success_rate >= 60 ? "warn" : "err"}">${r.success_rate}%</span></td>
          <td class="mono">${r.p50_latency_s != null ? `${r.p50_latency_s}s` : "—"}${r.p90_latency_s != null ? ` <span class="muted">/ ${r.p90_latency_s}s</span>` : ""}</td>
          <td class="mono">${r.clean_tps != null ? `${r.clean_tps} tok/s` : "—"}</td>
          <td><span style="color:var(--cb-green);font-weight:600">${r.cache_hit_rate != null ? `${r.cache_hit_rate}%` : "—"}</span></td>
          <td class="mono">${fmtMoney(r.avg_cost_usd, cur, fx)}</td>
        </tr>
      `).join("")
    : '<tr><td colspan="7" class="muted" style="text-align:center;padding:18px">暂无模型 × 思考深度实测样本</td></tr>';

  const wow = s.analytics?.wow_deltas;
  const agyWow = agyUsage?.wow_deltas;
  const pctDelta = (curV: number, prevV: number): number | null => {
    if (prevV <= 0) return curV <= 0 ? null : 100.0;
    return Math.round(((curV - prevV) / prevV) * 1000) / 10;
  };
  const showWow = ui.rangeFilter === "7d" && !hasOvFilter;
  const cPrev = s.analytics?.codex_prev_7d;
  const aPrev = agyUsage?.prev_7d;
  const wowReq = !showWow ? null
    : scope === "codex" ? wow?.requests_pct
    : scope === "agy" ? agyWow?.requests_pct
    : cPrev && aPrev ? pctDelta(dispReq, cPrev.requests + aPrev.requests) : wow?.requests_pct;
  const wowTok = !showWow ? null
    : scope === "codex" ? wow?.tokens_pct
    : scope === "agy" ? agyWow?.tokens_pct
    : cPrev && aPrev ? pctDelta(dispTokens, cPrev.tokens + aPrev.tokens) : wow?.tokens_pct;
  const wowCost = !showWow ? null
    : scope === "codex" ? wow?.cost_pct
    : scope === "agy" ? agyWow?.cost_pct
    : cPrev && aPrev ? pctDelta(dispCost, cPrev.cost_usd + aPrev.cost_usd) : wow?.cost_pct;

  const roi = s.analytics?.delivery_roi;
  const toolMix = s.analytics?.tool_mix ?? {};
  const codexHrMap = Array.from({ length: 24 }, () => ({ requests: 0, tokens: 0, cost_usd: 0 }));
  if (useCodex) {
    for (const e of list) {
      const t = Date.parse(e.started_at ?? "");
      if (!Number.isFinite(t)) continue;
      const h = new Date(t).getHours();
      codexHrMap[h].requests += 1;
      codexHrMap[h].tokens += evTotalTokens(e);
      codexHrMap[h].cost_usd += Number(e.cost_usd || 0);
    }
  }
  const agyHourly = agyRange?.hourly_rhythm ?? [];
  const hrMetricVal = (x: { requests: number; tokens: number; cost_usd: number }): number =>
    ui.hourlyMetric === "tokens" ? x.tokens : ui.hourlyMetric === "cost" ? x.cost_usd : x.requests;
  const hourly = Array.from({ length: 24 }, (_, h) => {
    const ch = codexHrMap[h];
    const ah = useAgy && !hasOvFilter ? agyHourly[h] : undefined;
    const cVal = useCodex ? hrMetricVal(ch) : 0;
    const aVal = ah ? hrMetricVal(ah) : 0;
    return {
      hour: h,
      requests: ch.requests + (ah?.requests ?? 0),
      tokens: ch.tokens + (ah?.tokens ?? 0),
      cost_usd: ch.cost_usd + (ah?.cost_usd ?? 0),
      codexVal: cVal,
      agyVal: aVal,
      totalVal: cVal + aVal,
    };
  });
  const maxHrVal = hourly.reduce((mx, h) => Math.max(mx, h.totalVal), 0);
  const safeMaxHr = maxHrVal > 0 ? maxHrVal : 1;
  let peakHr = hourly[0];
  let activeHours = 0;
  let dayTotal = 0;
  let nightTotal = 0;
  for (const h of hourly) {
    if (h.totalVal > 0) activeHours += 1;
    if (h.totalVal > peakHr.totalVal) peakHr = h;
    if (h.hour >= 8 && h.hour < 20) dayTotal += h.totalVal;
    else nightTotal += h.totalVal;
  }
  const sumHrTotal = dayTotal + nightTotal;
  const dayPct = sumHrTotal > 0 ? Math.round((dayTotal / sumHrTotal) * 100) : 0;
  const nightPct = sumHrTotal > 0 ? Math.max(0, 100 - dayPct) : 0;
  const fmtHrMetric = (v: number): string =>
    ui.hourlyMetric === "tokens" ? `${fmtTokens(v)} Token` : ui.hourlyMetric === "cost" ? fmtMoney(v, cur, fx) : `${v} 次`;
  const peakStr = maxHrVal > 0 ? `峰值 ${String(peakHr.hour).padStart(2, "0")}:00 (${fmtHrMetric(peakHr.totalVal)})` : "当前时段暂无活动";
  const toolTotal = Object.values(toolMix).reduce((a, b) => a + b, 0);
  const anomalies = s.analytics?.cache_anomalies;

  const rangeOpts: CustomSelectOpt[] = [
    { value: "quota_cycle", label: "本轮周限额内用量", sub: "对齐 7 天限额周期" },
    { value: "7d", label: "最近 7 天", sub: "过去 7×24 小时（含周环比）" },
    { value: "30d", label: "最近 30 天", sub: "过去 30 天的累计走势" },
    { value: "all", label: "全部历史", sub: "从首次使用至今的所有记录" },
  ];

  const pendingApplyCount = new Set(
    (s.events || [])
      .filter((e) => !isActiveJob(e.status) && e.status === "completed" && e.mode !== "read_only" && e.workspace_exists && !e.applied_at)
      .map((e) => e.task_id)
  ).size;

  const totalDualCost = Math.max(0.0001, sumCost + agyCost);
  const codexCostShare = Math.round((sumCost / totalDualCost) * 100);
  const agyCostShare = Math.max(0, 100 - codexCostShare);
  const agyModelRowsHtml = agyModelsFiltered.length > 0
    ? agyModelsFiltered.map((m) => `
        <tr class="clickable" data-action="ov-filter-model" data-val="${esc(m.model)}" data-tip="点击按模型 ${esc(m.display_name)} 联动筛选概览">
          <td>
            <div style="font-weight:600">${esc(m.display_name)}</div>
            <div class="agy-model-sub mono">${esc(m.model)}</div>
          </td>
          <td>${m.requests}</td>
          <td>
            <strong class="mono">${fmtTokens(m.total_tokens)}</strong>
            <div class="agy-model-sub">${fmtTokens(m.fresh_input_tokens)} 新输入 · ${fmtTokens(m.cached_input_tokens)} 缓存 · ${fmtTokens(m.output_tokens)} 输出${m.thinking_tokens ? ` · 思考 ${fmtTokens(m.thinking_tokens)}` : ""}</div>
          </td>
          <td><span style="color:var(--cb-green);font-weight:600">${m.cache_hit_rate}%</span></td>
          <td class="mono">${m.avg_tps != null ? `${m.avg_tps} tok/s` : "—"}${m.p50_latency_s != null ? ` <span class="muted">/ ${m.p50_latency_s}s</span>` : ""}</td>
          <td class="mono"><strong>${fmtMoney(m.cost_usd, cur, fx)}</strong> <span class="muted">(均 ${fmtMoney(m.avg_cost_usd, cur, fx)})</span></td>
          <td class="mono" style="color:var(--cb-green)">${fmtMoney(m.saved_usd, cur, fx)}</td>
        </tr>
      `).join("")
    : '<tr><td colspan="7" class="muted" style="text-align:center;padding:18px">当前筛选条件下暂无 Antigravity 模型消耗记录</td></tr>';

  const sparkAccent = scope === "agy" ? "#10a37f" : "#4272f5";

  return `
    <div class="range-bar">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
        ${renderCustomSelect("o-range-select", rangeOpts, ui.rangeFilter, { pill: true, openId: ui.openSelectId })}
        ${agyRange ? renderEngineScopePills(scope, "概览引擎口径") : ""}
        <span class="range-meta">${fmtDateTime(startMs / 1000)} - 现在${esc(resetHint)}</span>
      </div>
      <div class="actions-row" style="margin-top:0">
        <button type="button" class="btn" data-action="copy-weekly-md" ${ui.busy ? "disabled" : ""}>复制周报摘要 (Markdown)</button>
      </div>
    </div>

    ${hasOvFilter ? `
      <div class="filter-chip-bar">
        ${ui.ovProjectFilter !== "all" ? `<span class="filter-chip"><span>项目：${esc(ui.ovProjectFilter)}</span><button type="button" data-action="ov-clear-proj" aria-label="清除项目筛选">×</button></span>` : ""}
        ${ui.ovModelFilter !== "all" ? `<span class="filter-chip"><span>模型：${esc(ui.ovModelFilter)}</span><button type="button" data-action="ov-clear-model" aria-label="清除模型筛选">×</button></span>` : ""}
        <button type="button" class="mini-pill" data-action="ov-jump-events">在请求事件中查看明细</button>
        <button type="button" class="link-btn" data-action="ov-reset-filters">清除联动筛选</button>
      </div>
    ` : ""}

    <div class="quick-strip">
      <div class="quick-strip-meta">
        <span>当前使用 <strong class="mono">${esc(s.settings.codex_model || "跟随默认")}</strong> (${esc(s.settings.reasoning_effort)}) · 已接入 <strong>${s.stats.project_count}</strong> 个本地目录</span>
        ${pendingApplyCount > 0 ? `<span class="badge warn">${pendingApplyCount} 个任务待审查回写</span>` : ""}
      </div>
      <div class="quick-strip-actions">
        ${pendingApplyCount > 0 ? `<button type="button" class="btn primary" data-action="go-pending-events" ${ui.busy ? "disabled" : ""}>去审查并回写</button>` : ""}
        <button type="button" class="btn${pendingApplyCount > 0 ? "" : " primary"}" data-action="open-quick-dispatch" ${ui.busy ? "disabled" : ""}>+ 快速派发</button>
        <button type="button" class="btn" data-action="go-health-check" ${ui.busy ? "disabled" : ""}>一键体检</button>
      </div>
    </div>

    ${anomalies && anomalies.count > 0 && useCodex ? `
      <div class="banner warning">
        <span>检测到 <strong>${anomalies.count}</strong> 次高输入低命中调用（单轮输入 ≥20K 且缓存命中为 0%），可检查「精简启动模式」是否已开启或线程复用异常。</span>
        <button type="button" class="btn" data-action="go-cache-anomaly-events">查看异常记录</button>
      </div>
    ` : ""}

    <div class="kpi-grid kpi-grid-4">
      <div class="kpi-card">
        <div class="kpi-head"><span class="kpi-label">${scope === "agy" ? "Antigravity 请求" : scope === "all" && agyRange ? "双引擎请求次数" : "请求次数"}</span>${showWow ? wowChipHtml(wowReq) : '<span class="kpi-icon">⇄</span>'}</div>
        <div class="kpi-value" data-count-key="ov-req-${ui.rangeFilter}-${scope}" data-count-val="${dispReq}" data-count-fmt="int" data-count-final="${dispReq}">${dispReq}</div>
        <div class="kpi-sub">
          ${scope === "all" && agyRange
            ? `<span>${renderEngineIcon("codex", "sm")} Codex ${totalReq}</span><span>${renderEngineIcon("agy", "sm")} AGY ${agyReq}</span>`
            : scope === "agy"
              ? `<span><span class="dot" style="background:var(--cb-green)"></span> ${agyOk} 成功</span>${agyReq - agyOk > 0 ? `<span><span class="dot" style="background:var(--cb-red)"></span> ${agyReq - agyOk} 异常</span>` : ""}${agyAvgDur != null ? `<span>均耗时 ${agyAvgDur}s</span>` : ""}`
              : `<span><span class="dot" style="background:var(--cb-green)"></span> ${okReq} 成功</span><span><span class="dot" style="background:var(--cb-red)"></span> ${errReq} 错误</span>${otherReq > 0 ? `<span>${otherReq} 进行中/取消</span>` : ""}`}
        </div>
        <div class="spark-wrap">${buildSparklineSvg(reqBins, sparkAccent, "g-req")}</div>
      </div>

      <div class="kpi-card">
        <div class="kpi-head"><span class="kpi-label">${scope === "agy" ? "Antigravity Token" : "累计 Token"}</span>${showWow ? wowChipHtml(wowTok) : '<span class="kpi-icon">◫</span>'}</div>
        <div class="kpi-value" data-count-key="ov-tok-${ui.rangeFilter}-${scope}" data-count-val="${dispTokens}" data-count-fmt="tokens" data-count-final="${esc(fmtTokens(dispTokens))}">${fmtTokens(dispTokens)}</div>
        <div class="kpi-sub">
          ${scope === "all" && agyRange
            ? `<span>Codex ${fmtTokens(sumTokens)} · AGY ${fmtTokens(agyTokens)}</span><span style="color:var(--cb-green)">命中 ${dispCacheRate}%</span>`
            : scope === "agy"
              ? `<span>${fmtTokens(agyFreshIn)} 新输入 / ${fmtTokens(agyOut)} 输出</span><span style="color:var(--cb-green)">命中 ${agyCacheRate}%</span>`
              : `<span>${fmtTokens(sumIn)} 输入 / ${fmtTokens(dispOut)} 输出</span><span style="color:var(--cb-green)">缓存命中 ${dispCacheRate}%</span>`}
        </div>
        <div class="spark-wrap">${buildSparklineSvg(tokBins, sparkAccent, "g-tok")}</div>
      </div>

      <div class="kpi-card">
        <div class="kpi-head"><span class="kpi-label">${scope === "agy" ? "Antigravity 折算费用" : "折算费用"} (${esc(cur)})</span>${showWow ? wowChipHtml(wowCost) : `<span class="kpi-icon">${cur === "CNY" ? "¥" : "$"}</span>`}</div>
        <div class="kpi-value" data-count-key="ov-cost-${ui.rangeFilter}-${scope}-${cur}" data-count-val="${dispCost}" data-count-fmt="money" data-count-currency="${esc(cur)}" data-count-fx="${fx}" data-count-final="${esc(fmtMoney(dispCost, cur, fx))}">${fmtMoney(dispCost, cur, fx)}</div>
        <div class="kpi-sub">
          ${scope === "all" && agyRange
            ? `<span>Codex ${fmtMoney(sumCost, cur, fx)} · AGY ${fmtMoney(agyCost, cur, fx)}</span><span style="color:var(--cb-green)">已省 ${fmtMoney(dispSaved, cur, fx)}</span>`
            : `<span>单次均价 ${fmtMoney(dispAvgCost, cur, fx)}</span><span style="color:var(--cb-green)">已省 ${fmtMoney(dispSaved, cur, fx)}</span>`}
        </div>
        <div class="spark-wrap">${buildSparklineSvg(costBins, "#10a37f", "g-cost")}</div>
      </div>

      ${scope === "agy" ? `
        <div class="kpi-card">
          <div class="kpi-head"><span class="kpi-label">Antigravity 推理效率</span><span class="kpi-icon"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="22 12 18 12 15 20 9 4 6 12 2 12"/></svg></span></div>
          <div class="kpi-value">${agyAvgTps != null ? `${agyAvgTps} <small class="muted" style="font-size:12px">tok/s</small>` : "—"}</div>
          <div class="kpi-sub">
            <span>缓存命中：<strong style="color:var(--cb-green)">${agyCacheRate}%</strong></span>
            <span>思考 Token：${fmtTokens(agyThink)}</span>
          </div>
          <div class="roi-bar-track"><div class="roi-bar-fill" style="width:${Math.max(0, Math.min(100, Number(agyCacheRate) || 0))}%"></div></div>
        </div>
      ` : `
        <div class="kpi-card">
          <div class="kpi-head"><span class="kpi-label">工程交付 ROI</span><span class="kpi-icon">✓</span></div>
          <div class="kpi-value">${roi?.apply_rate_pct != null ? `${roi.apply_rate_pct}%` : "—"} <small class="muted" style="font-size:12px">采纳率</small></div>
          <div class="kpi-sub">
            <span>首轮自检过率：<strong>${roi?.first_pass_verify_rate_pct != null ? `${roi.first_pass_verify_rate_pct}%` : "—"}</strong></span>
            <span>回退率：${roi?.rollback_rate_pct ?? 0}%</span>
          </div>
          <div class="roi-bar-track"><div class="roi-bar-fill" style="width:${Math.max(0, Math.min(100, roi?.apply_rate_pct ?? 0))}%"></div></div>
        </div>
      `}
    </div>

    ${scope === "all" && agyRange && !hasOvFilter ? `
      <div class="card dual-engine-compare">
        <div class="card-header" style="margin-bottom:8px">
          <span class="card-title">双引擎消耗对比（Codex × Google Antigravity）</span>
          <span class="muted">AGY 按本地 pricing.json 官方参考价折算 · 点击单侧快速聚焦</span>
        </div>
        <div class="dual-engine-cols">
          <button type="button" class="dual-engine-col" data-action="ov-pick-engine" data-val="codex">
            <div class="dual-engine-head">
              <span>${renderEngineIcon("codex", "md")}<strong>ChatGPT / Codex</strong></span>
              <span class="badge">占总费用 ${codexCostShare}%</span>
            </div>
            <div class="dual-engine-metrics">
              <span>${totalReq} 次</span>
              <span>${fmtTokens(sumTokens)} Token</span>
              <span>命中 ${cacheRate}%</span>
              <strong class="mono">${fmtMoney(sumCost, cur, fx)}</strong>
              <span style="color:var(--cb-green)">已省 ${fmtMoney(sumSaved, cur, fx)}</span>
            </div>
          </button>
          <button type="button" class="dual-engine-col" data-action="ov-pick-engine" data-val="agy">
            <div class="dual-engine-head">
              <span>${renderEngineIcon("agy", "md")}<strong>Google Antigravity</strong></span>
              <span class="badge ok">占总费用 ${agyCostShare}%</span>
            </div>
            <div class="dual-engine-metrics">
              <span>${agyReq} 次</span>
              <span>${fmtTokens(agyTokens)} Token</span>
              <span>命中 ${agyCacheRate}%</span>
              <strong class="mono">${fmtMoney(agyCost, cur, fx)}</strong>
              <span style="color:var(--cb-green)">已省 ${fmtMoney(agySaved, cur, fx)}</span>
            </div>
          </button>
        </div>
        <div class="dual-engine-bar" aria-hidden="true">
          <span class="dual-engine-seg codex" style="width:${codexCostShare}%"></span>
          <span class="dual-engine-seg agy" style="width:${agyCostShare}%"></span>
        </div>
      </div>
    ` : ""}

    <div class="card">
      <div class="card-header">
        <span class="card-title">用量热力图</span>
        <div class="mini-pills">
          <button class="mini-pill ${ui.heatmapMetric === "tokens" ? "active" : ""}" data-hm-metric="tokens">Token</button>
          <button class="mini-pill ${ui.heatmapMetric === "requests" ? "active" : ""}" data-hm-metric="requests">请求</button>
          <button class="mini-pill ${ui.heatmapMetric === "cost" ? "active" : ""}" data-hm-metric="cost">费用</button>
        </div>
      </div>
      <div class="heatmap-scroll"><div class="heatmap-grid">${hmRows.join("")}</div></div>
      <div class="heatmap-axis">${hmTicks.map((t) => `<span>${esc(t)}</span>`).join("")}</div>
      <div class="heatmap-legend" role="img" aria-label="热力图强度，从少到多共五级">
        <span>少</span>
        <span class="heatmap-swatches" aria-hidden="true">
          <span class="heatmap-swatch"></span><span class="heatmap-swatch ${hmLvPrefix}1"></span><span class="heatmap-swatch ${hmLvPrefix}2"></span><span class="heatmap-swatch ${hmLvPrefix}3"></span><span class="heatmap-swatch ${hmLvPrefix}4"></span>
        </span>
        <span>多</span>
      </div>
    </div>

    ${useCodex ? `
      <div class="card">
        <div class="card-header">
          <span class="card-title">项目健康条带（最近 28 次 · 被动 Git 分支状态）</span>
          <span class="muted">${s.projects.length} 个项目 · 点击色块直达任务详情</span>
        </div>
        ${projStripsHtml}
      </div>
    ` : ""}

    <div class="two-col">
      <div class="card">
        <div class="card-header"><span class="card-title">Token 分布</span></div>
        <div class="donut-wrap">${buildDonutSvg(tokenSlices, fmtTokens(dispTokens), "Token")}<div class="legend-list">${buildLegend(tokenSlices, fmtTokens)}</div></div>
      </div>
      <div class="card">
        <div class="card-header"><span class="card-title">费用分布 (${esc(cur)})</span></div>
        <div class="donut-wrap">${buildDonutSvg(costSlices, fmtMoney(dispCost, cur, fx), cur)}<div class="legend-list">${buildLegend(costSlices, (v) => fmtMoney(v, cur, fx))}</div></div>
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <span class="card-title">项目用量统计</span>
        <div class="mini-pills">
          <button class="mini-pill ${ui.projectMetric === "tokens" ? "active" : ""}" data-proj-metric="tokens">Token</button>
          <button class="mini-pill ${ui.projectMetric === "requests" ? "active" : ""}" data-proj-metric="requests">请求</button>
          <button class="mini-pill ${ui.projectMetric === "cost" ? "active" : ""}" data-proj-metric="cost">费用</button>
        </div>
      </div>
      <div class="donut-wrap">${buildDonutSvg(projSlices, projCenterVal, projCenterLbl)}<div style="flex:1;min-width:220px">${projRowsHtml}</div></div>
    </div>

    ${useAgy && agyRange ? `
      <div class="card">
        <div class="card-header">
          <span class="card-title">${renderEngineIcon("agy", "md")} Google Antigravity 模型消耗与费用明细</span>
          <span class="muted">${agyRange.requests} 次调用 · 累计 ${fmtTokens(agyRange.total_tokens)} Token · 折算 ${fmtMoney(agyRange.cost_usd, cur, fx)}${agyUsage?.source === "antigravity-local-db" ? " · 直读本机对话库" : ""}</span>
        </div>
        <div class="data-table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>Antigravity 模型</th>
                <th>次数</th>
                <th>累计 Token（明细）</th>
                <th>缓存命中</th>
                <th>均速 / P50 耗时</th>
                <th>折算费用 (${esc(cur)})</th>
                <th>缓存已省</th>
              </tr>
            </thead>
            <tbody>${agyModelRowsHtml}</tbody>
          </table>
        </div>
      </div>
    ` : ""}

    ${useCodex ? `
      <div class="card">
        <div class="card-header">
          <span class="card-title">${renderEngineIcon("codex", "md")} Codex 模型 × 思考深度性能矩阵（全量数据库统计）</span>
          <span class="muted">点击表头排序 · 净吞吐已用 IQR 去极值</span>
        </div>
        <div class="data-table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>模型 &amp; 深度</th>
                ${sortHdr("requests", "次数")}
                ${sortHdr("success_rate", "成功率")}
                ${sortHdr("p50_latency_s", "P50 / P90 耗时")}
                ${sortHdr("clean_tps", "净吞吐")}
                ${sortHdr("cache_hit_rate", "缓存命中")}
                ${sortHdr("avg_cost_usd", "均价")}
              </tr>
            </thead>
            <tbody>${meRowsHtml}</tbody>
          </table>
        </div>
      </div>
    ` : ""}

    <div class="card rhythm-card">
      <div class="card-header">
        <div class="rhythm-head-left">
          <span class="card-title">24 小时工作节律</span>
          <span class="rhythm-stats">${esc(peakStr)} · 活跃 ${activeHours}/24 时段${sumHrTotal > 0 ? ` · 日间 ${dayPct}% / 夜间 ${nightPct}%` : ""}</span>
        </div>
        <div class="rhythm-controls">
          ${agyRange ? renderEngineScopePills(scope, "24 小时节律引擎筛选") : ""}
          <div class="mini-pills" role="group" aria-label="节律指标口径">
            <button type="button" class="mini-pill ${ui.hourlyMetric === "requests" ? "active" : ""}" data-hr-metric="requests">请求</button>
            <button type="button" class="mini-pill ${ui.hourlyMetric === "tokens" ? "active" : ""}" data-hr-metric="tokens">Token</button>
            <button type="button" class="mini-pill ${ui.hourlyMetric === "cost" ? "active" : ""}" data-hr-metric="cost">费用</button>
          </div>
        </div>
      </div>
      <div class="rhythm-chart">
        ${maxHrVal > 0 ? `<div class="rhythm-guides" aria-hidden="true"><span class="rhythm-peak-tag">${esc(fmtHrMetric(maxHrVal))}</span></div>` : ""}
        <div class="hourly-bars full">
          ${hourly.map((hr) => {
            const isPeak = maxHrVal > 0 && hr.totalVal === maxHrVal;
            const totalPct = maxHrVal > 0 && hr.totalVal > 0 ? Math.max(4, (hr.totalVal / safeMaxHr) * 100) : 0;
            const cShare = hr.totalVal > 0 && hr.codexVal > 0 ? (hr.codexVal / hr.totalVal) * 100 : 0;
            const aShare = hr.totalVal > 0 && hr.agyVal > 0 ? (hr.agyVal / hr.totalVal) * 100 : 0;
            const hStr = String(hr.hour).padStart(2, "0");
            const splitTxt = useCodex && useAgy && hr.codexVal > 0 && hr.agyVal > 0
              ? ` (Codex ${fmtHrMetric(hr.codexVal)} / AGY ${fmtHrMetric(hr.agyVal)})`
              : "";
            const tip = `${hStr}:00-${hStr}:59 · ${hr.requests} 次请求 · ${fmtTokens(hr.tokens)} Token · ${fmtMoney(hr.cost_usd, cur, fx)}${splitTxt}`;
            const barHtml = hr.totalVal > 0
              ? `<div class="hr-stack" style="height:${totalPct.toFixed(1)}%">${cShare > 0 ? `<span class="hr-seg codex" style="height:${cShare.toFixed(1)}%"></span>` : ""}${aShare > 0 ? `<span class="hr-seg agy" style="height:${aShare.toFixed(1)}%"></span>` : ""}</div>`
              : '<div class="hr-empty-bar"></div>';
            return `<div class="hr-col${isPeak ? " is-peak" : ""}" data-tip="${esc(tip)}"><div class="hr-bar-track">${barHtml}</div><span class="hr-tick">${hStr}</span></div>`;
          }).join("")}
        </div>
      </div>
      <div class="rhythm-legend">
        <div class="rhythm-legend-left">
          ${useCodex ? `<span class="rhythm-legend-item">${renderEngineIcon("codex", "sm")}<span><i class="rhythm-swatch codex"></i>Codex</span></span>` : ""}
          ${useAgy && agyRange ? `<span class="rhythm-legend-item">${renderEngineIcon("agy", "sm")}<span><i class="rhythm-swatch agy"></i>Antigravity</span></span>` : ""}
        </div>
        <span class="muted">本地 24 时区段 · 悬停查看双引擎构成</span>
      </div>
      ${toolTotal > 0 && useCodex ? `
        <div class="rhythm-tool-mix">
          <div class="sub-block-title">Codex 工具动作构成</div>
          <div class="tool-mix-bar">
            ${[["edit", "改文件", "#4272f5"], ["test", "单测", "#10a37f"], ["build", "构建", "#8b5cf6"], ["search", "检索", "#0891b2"], ["shell", "终端", "#c87b33"]]
              .map(([k, lbl, col]) => {
                const v = toolMix[k] || 0;
                if (v <= 0) return "";
                const pct = (v / toolTotal) * 100;
                return `<span style="width:${pct.toFixed(1)}%;background:${col}" data-tip="${lbl}: ${v} 次 (${pct.toFixed(0)}%)"></span>`;
              }).join("")}
          </div>
          <div class="tool-mix-legend">
            ${[["edit", "改文件", "#4272f5"], ["test", "单测", "#10a37f"], ["build", "构建", "#8b5cf6"], ["search", "检索", "#0891b2"], ["shell", "终端", "#c87b33"]]
              .map(([k, lbl, col]) => `<span class="muted"><span class="dot" style="background:${col}"></span>${lbl} ${toolMix[k] || 0}</span>`).join("")}
          </div>
        </div>
      ` : ""}
    </div>
  `;
}

export function renderProgress(job: JobProgress): string {
  return `
    <div class="event-progress" aria-label="执行进度">
      <span class="synapse-wave" aria-hidden="true"><i></i><i></i><i></i><i></i></span>
      <strong data-live-step>第 ${job.step_count ?? 0} 步</strong>
      <span data-live-phase>${esc(livePhaseText(job))}</span>
      <span class="muted" data-live-activity>${job.last_event_at ? `最近输出 ${esc(fmtDateTime(job.last_event_at))}` : ""}</span>
    </div>
  `;
}

function renderFailedChecks(checks: VerificationCheck[] | null, key: string): string {
  return (checks ?? [])
    .filter(({ status }) => status === "failed" || status === "timed_out")
    .map((check) => `
      <details class="verification-check" data-expand-key="${esc(JSON.stringify([key, check.check_id]))}">
        <summary>
          <span>${esc(check.check_id)}</span>
          <span class="badge err">${check.status === "timed_out" ? "自检超时" : "自检失败"}</span>
          <span class="muted">退出码 ${esc(check.exit_code ?? "—")}</span>
        </summary>
        <pre class="diff-box">${esc(check.output_tail || "暂无脱敏日志。")}</pre>
      </details>
    `).join("");
}

function roundShortStatus(status: string): string {
  if (status === "completed") return "完成";
  if (status === "failed") return "失败";
  if (status === "timed_out") return "超时";
  if (status === "cancelled") return "已取消";
  if (status === "cancelling") return "取消中";
  return "运行中";
}

function latestJobForTask(s: DashboardState, taskId: string, fallback?: JobProgress): JobProgress | undefined {
  let latest = fallback;
  for (const event of s.events ?? []) {
    if (event.task_id === taskId && (!latest || event.round_index >= latest.round_index)) {
      latest = event;
    }
  }
  return latest;
}

export function renderTaskDetail(detail: TaskDetail, s: DashboardState, ui: UiRenderContext): string {
  const cached = detail.rounds.at(-1);
  const inspectedId = detail.rounds.some((r) => r.job_id === ui.selectedDetailJobId) ? ui.selectedDetailJobId : (cached?.job_id ?? null);
  const inspectedRound = detail.rounds.find((r) => r.job_id === inspectedId) ?? cached;
  const latest = latestJobForTask(s, detail.task.task_id, cached);
  const isHistorical = Boolean(cached && inspectedRound && inspectedRound.job_id !== cached.job_id);
  const displayRound = isHistorical && inspectedRound ? inspectedRound : (inspectedRound?.job_id === latest?.job_id && latest ? latest : inspectedRound ?? latest);
  const lr = detail.result ?? (latest?.job_id === cached?.job_id ? detail.latest_result : null);
  const rounds = new Map(detail.rounds.map((round) => [round.job_id, round]));
  if (latest) rounds.set(latest.job_id, latest);

  const failures = Array.from(rounds.values()).reverse().map((round) => {
    const checks = renderFailedChecks(round.verification_checks, `detail:${round.job_id}`);
    return checks ? `<div class="detail-checks"><strong>第 ${round.round_index} 轮自检</strong>${checks}</div>` : "";
  }).join("");

  const latestEvent = s.events.find((ev) => ev.job_id === latest?.job_id) ?? s.events.find((ev) => ev.task_id === detail.task.task_id);
  const taskIsActive = latest ? isActiveJob(latest.status) : false;
  const isReadOnly = detail.task.mode === "read_only" || detail.task.baseline_hash === "read_only";
  const workspaceExists = latestEvent?.workspace_exists ?? true;
  const canApply = Boolean(!isReadOnly && !isHistorical && !taskIsActive && workspaceExists && latest?.status === "completed" && !latestEvent?.applied_at);
  const canRollback = Boolean(!isReadOnly && !isHistorical && !taskIsActive && latestEvent?.can_rollback);

  const roundTel = displayRound?.telemetry ?? lr?.telemetry;
  const timings = roundTel?.phase_timings;
  const liveSteps = roundTel?.live_steps ?? [];
  const ctxWin = roundTel?.context_window;
  const hasOutOfScope = (detail.entries ?? []).some((e) => !e.in_scope);

  // Phase timing bar
  let phaseBarHtml = "";
  if (timings) {
    const prep = Number(timings.prep_s || 0);
    const ttft = Number(timings.ttft_s || 0);
    const codexTotal = Number(timings.codex_s || 0);
    const execRest = Math.max(0, codexTotal - ttft);
    const verify = Number(timings.verify_s || 0);
    const totalT = Math.max(0.1, prep + codexTotal + verify);
    phaseBarHtml = `
      <div class="phase-timing-box">
        <div class="phase-bar">
          ${prep > 0 ? `<span style="width:${((prep / totalT) * 100).toFixed(1)}%;background:#8b5cf6" data-tip="依赖准备 ${prep.toFixed(1)}s"></span>` : ""}
          ${ttft > 0 ? `<span style="width:${((ttft / totalT) * 100).toFixed(1)}%;background:#c87b33" data-tip="首字响应 TTFT ${ttft.toFixed(1)}s"></span>` : ""}
          ${execRest > 0 ? `<span style="width:${((execRest / totalT) * 100).toFixed(1)}%;background:#4272f5" data-tip="核心执行 ${execRest.toFixed(1)}s"></span>` : ""}
          ${verify > 0 ? `<span style="width:${((verify / totalT) * 100).toFixed(1)}%;background:#10a37f" data-tip="独立自检 ${verify.toFixed(1)}s"></span>` : ""}
        </div>
        <div class="muted phase-labels">
          ${prep > 0 ? `<span>准备 ${prep.toFixed(1)}s</span>` : ""}
          ${ttft > 0 ? `<span>首字 ${ttft.toFixed(1)}s</span>` : ""}
          <span>执行 ${codexTotal.toFixed(1)}s</span>
          ${verify > 0 ? `<span>自检 ${verify.toFixed(1)}s</span>` : ""}
        </div>
      </div>
    `;
  }

  // Context window fill bar
  let ctxHtml = "";
  if (ctxWin && ctxWin.context_window > 0) {
    const cls = ctxWin.used_percent >= 88 ? "err" : ctxWin.used_percent >= 70 ? "warn" : "ok";
    ctxHtml = `
      <div class="ctx-meter">
        <div class="ctx-meter-head">
          <span class="muted">上下文窗口占用</span>
          <strong class="mono">${fmtTokens(ctxWin.used_tokens)} / ${fmtTokens(ctxWin.context_window)} (${ctxWin.used_percent}%)</strong>
        </div>
        <div class="quota-bar-track"><div class="quota-bar-fill ${cls}" style="width:${Math.min(100, ctxWin.used_percent)}%"></div></div>
      </div>
    `;
  }

  // Live Step Timeline
  const stepsHtml = liveSteps.length > 0
    ? `<details class="adv-disclosure" data-expand-key="steps:${esc(inspectedId || detail.task.task_id)}" ${taskIsActive ? "open" : ""}>
         <summary>实时执行步骤流（共 ${liveSteps.length} 步）</summary>
         <div class="live-steps-feed">
           ${liveSteps.slice(-20).map((st) => `
             <div class="step-item kind-${esc(st.kind)}">
               <span class="step-time mono">${st.elapsed_s != null ? `${st.elapsed_s}s` : ""}</span>
               <span class="step-txt">${esc(st.summary)}</span>
             </div>
           `).join("")}
         </div>
       </details>`
    : "";

  const canContinueErr = Boolean(
    !taskIsActive && workspaceExists && latest &&
    (latest.status === "failed" || latest.status === "timed_out" || latest.verification_status === "failed")
  );

  const timelineHtml = detail.rounds.length > 0
    ? `<div class="round-timeline" role="tablist" aria-label="迭代轮次时间线">
         ${detail.rounds.map((r) => {
           const active = r.job_id === inspectedId;
           const liveR = r.job_id === latest?.job_id && latest ? latest : r;
           const parts = [`第 ${r.round_index} 轮`, roundShortStatus(liveR.status), r.cache_hit_rate != null ? `${r.cache_hit_rate}%缓存` : "", liveR.elapsed_seconds != null ? `${liveR.elapsed_seconds}s` : ""].filter(Boolean);
           return `<button type="button" class="round-pill${active ? " active" : ""}" data-action="select-detail-round" data-jid="${esc(r.job_id)}">${esc(parts.join(" · "))}</button>`;
         }).join("")}
       </div>`
    : "";

  return `
    <div class="card detail-card inspector-drawer" data-live-task="${esc(detail.task.task_id)}">
      <div class="card-header">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <span class="card-title">任务检视台：<span class="mono">${esc(detail.task.task_id)}</span></span>
          ${detail.task.project_id ? `<span class="badge mono">${esc(detail.task.project_id)}</span>` : ""}
          ${isReadOnly ? '<span class="badge info">只读分析（零复制）</span>' : ""}
        </div>
        <div class="actions-row" style="margin-top:0">
          ${canContinueErr ? `<button type="button" class="btn primary" data-action="open-continue-error" data-jid="${esc(latest!.job_id)}" ${ui.busy ? "disabled" : ""}>针对错误一键续轮修复</button>` : ""}
          <button type="button" class="btn" data-action="close-task-detail">关闭检视</button>
        </div>
      </div>
      <div class="inspector-meta-grid">
        <div class="muted">
          Codex 会话：<span class="mono">${esc(detail.task.thread_id || "未生成")}</span>
          ${detail.task.thread_id ? `<button type="button" class="copy-inline-btn" data-action="copy-text" data-copy="codex resume ${esc(detail.task.thread_id)}">复制 CLI 恢复命令</button>` : ""}
        </div>
        <div class="muted">
          工作目录：<span class="mono">${esc(detail.task.workspace_dir)}</span>
          <button type="button" class="copy-inline-btn" data-action="copy-text" data-copy="${esc(detail.task.workspace_dir)}">复制路径</button>
        </div>
      </div>
      ${timelineHtml}
      ${isHistorical && cached ? `
        <div class="banner info" style="margin-top:8px;margin-bottom:4px">
          <span>正在回看第 ${inspectedRound?.round_index ?? "?"} 轮历史快照（只读对比；安全回写与回退仅作用于最新轮次）。</span>
          <button type="button" class="btn" data-action="select-detail-round" data-jid="${esc(cached.job_id)}" ${ui.busy ? "disabled" : ""}>回到最新第 ${cached.round_index} 轮</button>
        </div>
      ` : ""}
      ${displayRound ? `
        <div class="event-context">
          <span class="badge" ${!isHistorical ? "data-live-round" : ""}>第 ${displayRound.round_index} 轮</span>
          ${!isHistorical ? `<span data-live-status data-status="${esc(displayRound.status)}">${statusBadgeHtml(displayRound.status)}</span>` : statusBadgeHtml(displayRound.status)}
          <span>耗时 <strong ${!isHistorical ? "data-live-elapsed" : ""}>${fmtElapsed(displayRound)}</strong></span>
        </div>
        ${!isHistorical ? renderProgress(displayRound) : ""}
      ` : ""}
      ${phaseBarHtml}
      ${ctxHtml}
      ${stepsHtml}
      ${failures}
      ${hasOutOfScope ? `
        <div class="banner error" style="margin-top:8px;margin-bottom:8px">
          <span><strong>安全守卫提醒：</strong>本轮改动中包含超出任务指定范围（allowed_paths / forbidden_paths）的文件。全选回写已被阻塞，可在下方点击「仅选范围内」后局部回写。</span>
        </div>
      ` : ""}
      ${isReadOnly
        ? `<div class="read-only-output">${lr ? esc((detail.latest_result as any)?.summary || displayRound?.summary || "只读分析完成，详见主对话回复或日志。") : "只读任务不生成文件修改差异。"}</div>`
        : renderDiffViewer({
            entries: detail.entries ?? [],
            selectedPaths: ui.diffSelectedPaths,
            reviewedPaths: ui.diffReviewedPaths,
            activePath: ui.diffActivePath,
            viewMode: ui.diffViewMode,
            filterText: ui.diffFilterText,
            softWrap: ui.diffSoftWrap,
            fullscreen: ui.diffFullscreen,
            canApply,
            canRollback,
            busy: ui.busy,
            copyFallbackPreview: lr?.diff_preview || "",
          })}
      ${lr?.truncated ? '<div class="muted" style="margin-top:6px">改动预览已达到单次展示上限。</div>' : ""}
      ${lr?.codex_stderr_tail ? `
        <details class="verification-check" data-expand-key="stderr:${esc(inspectedId || cached?.job_id)}">
          <summary>查看脱敏运行日志尾部</summary>
          <pre class="diff-box">${esc(lr.codex_stderr_tail)}</pre>
        </details>
      ` : ""}
    </div>
  `;
}

export function getFilteredEvents(s: DashboardState, ui: UiRenderContext): EventItem[] {
  const q = ui.eventSearchQuery.trim().toLowerCase();
  const raw = (s.events || []).filter((e) => {
    if (ui.eventProjectFilter !== "all" && e.project_id !== ui.eventProjectFilter) return false;
    if (ui.eventTimeWindow) {
      const ts = Date.parse(e.started_at ?? "");
      if (!Number.isFinite(ts) || ts < ui.eventTimeWindow.startMs || ts > ui.eventTimeWindow.endMs) return false;
    }
    if (ui.eventFilter === "running" && !isActiveJob(e.status)) return false;
    if (ui.eventFilter === "pending_apply" && (isActiveJob(e.status) || e.status !== "completed" || e.mode === "read_only" || !e.workspace_exists || Boolean(e.applied_at))) return false;
    if (ui.eventFilter === "completed" && e.status !== "completed") return false;
    if (ui.eventFilter === "failed" && e.status !== "failed" && e.status !== "timed_out") return false;
    if (ui.eventFilter === "cache_anomaly" && !e.telemetry?.cache_miss_anomaly) return false;
    if (ui.eventFilter === "cancelled" && e.status !== "cancelled") return false;
    if (!q) return true;
    const hay = [
      e.project_id, e.task_id, e.job_id, e.model_used, e.reasoning_effort,
      e.summary || "", e.error_code || "", e.error_message || "", ...(e.changed_files ?? []),
    ].join(" ").toLowerCase();
    return hay.includes(q);
  });
  if (!ui.eventGroupByTask) return raw;
  const seenTasks = new Set<string>();
  return raw.filter((e) => {
    if (seenTasks.has(e.task_id)) return false;
    seenTasks.add(e.task_id);
    return true;
  });
}

export function renderEventsTab(s: DashboardState, ui: UiRenderContext): string {
  const cur = "USD";
  const fx = 7.25;
  const baseByProject = (s.events || []).filter((e) => ui.eventProjectFilter === "all" || e.project_id === ui.eventProjectFilter);
  const cntRunning = baseByProject.filter((e) => isActiveJob(e.status)).length;
  const cntPendingApply = baseByProject.filter((e) => !isActiveJob(e.status) && e.status === "completed" && e.mode !== "read_only" && e.workspace_exists && !e.applied_at).length;
  const cntOk = baseByProject.filter((e) => e.status === "completed").length;
  const cntFail = baseByProject.filter((e) => e.status === "failed" || e.status === "timed_out").length;
  const cntAnomaly = baseByProject.filter((e) => Boolean(e.telemetry?.cache_miss_anomaly)).length;
  const cntCancel = baseByProject.filter((e) => e.status === "cancelled").length;

  const roundCountByTask = new Map<string, number>();
  for (const e of s.events || []) {
    roundCountByTask.set(e.task_id, (roundCountByTask.get(e.task_id) ?? 0) + 1);
  }

  const filtered = getFilteredEvents(s, ui);
  const visible = filtered.slice(0, ui.eventVisibleLimit);
  const remainingCount = Math.max(0, filtered.length - visible.length);

  const projOpts: CustomSelectOpt[] = [
    { value: "all", label: "全部项目" },
    ...s.projects.map((p) => ({ value: p.project_id, label: p.project_id })),
  ];
  const hasAnyFilter = ui.eventFilter !== "all" || ui.eventProjectFilter !== "all" || Boolean(ui.eventSearchQuery.trim()) || Boolean(ui.eventTimeWindow);

  const rowsHtml = visible.length > 0
    ? visible.map((e) => {
        const isActive = isActiveJob(e.status);
        const totalTok = evTotalTokens(e);
        const tokTxt = e.usage ? fmtTokens(totalTok) : "-";
        const cacheTxt = e.cache_hit_rate != null ? `${e.cache_hit_rate}%` : "-";
        const taskRounds = roundCountByTask.get(e.task_id) ?? 1;
        const toneCls = isActive
          ? "tone-run"
          : e.status === "completed"
          ? "tone-ok"
          : e.status === "failed" || e.status === "timed_out"
          ? "tone-err"
          : e.status === "cancelled"
          ? "tone-cancel"
          : "tone-warn";
        const isPendingApply = !isActive && e.mode !== "read_only" && e.workspace_exists && e.status === "completed" && !e.applied_at;
        const verifFailedBadge = e.verification_status === "failed" ? '<span class="badge err">自检失败</span>' : "";
        const applyBadge = e.mode === "read_only" ? '<span class="badge info">只读</span>'
          : e.applied_at ? '<span class="badge ok">已回写</span>'
          : e.rolled_back_at ? '<span class="badge warn">已回退</span>'
          : isPendingApply ? '<span class="badge info">待回写</span>' : "";
        const anomalyBadge = e.telemetry?.cache_miss_anomaly ? '<span class="badge warn" data-tip="输入≥20K且缓存命中率为0%">缓存异常</span>' : "";
        const outOfScopeBadge = (e.changes_counts?.out_of_scope ?? 0) > 0 ? `<span class="badge err">越界 ${e.changes_counts!.out_of_scope}</span>` : "";

        const changed = e.changed_files ?? [];
        const totalFiles = Math.max(
          changed.length,
          e.changes_counts ? e.changes_counts.added + e.changes_counts.modified + e.changes_counts.deleted : 0
        );
        const deltaSummary = e.changes_counts
          ? ` (+${e.changes_counts.added} ~${e.changes_counts.modified} -${e.changes_counts.deleted})`
          : "";
        const filesHtml = totalFiles > 0
          ? `<div class="ev-files-inline">
               ${changed.length > 0 && changed.length <= 2
                 ? changed.map((f) => {
                     const base = f.split(/[\\/]/).pop() || f;
                     return `<button type="button" class="file-chip" data-action="jump-file-diff" data-tid="${esc(e.task_id)}" data-jid="${esc(e.job_id)}" data-path="${esc(f)}" title="点击直达差异对比：${esc(f)}">${esc(base)}</button>`;
                   }).join("")
                 : ""}
               <button type="button" class="ev-files-btn" data-action="view-task" data-tid="${esc(e.task_id)}" data-jid="${esc(e.job_id)}" ${ui.busy ? "disabled" : ""}>改动 ${totalFiles} 个文件${esc(deltaSummary)}</button>
             </div>`
          : "";

        if (ui.eventCompactMode) {
          return `
            <div class="event-card compact ${toneCls}" data-live-job="${esc(e.job_id)}">
              <div class="ev-compact-main">
                <strong class="ev-proj mono" data-tip="任务 ${esc(e.task_id)}">${esc(e.project_id)}</strong>
                <span class="ev-round-tag" data-live-round data-tip="任务 ${esc(e.task_id)}">第${e.round_index}轮${ui.eventGroupByTask && taskRounds > 1 ? `/${taskRounds}` : ""}</span>
                ${isActive ? `<span data-live-status data-status="${esc(e.status)}">${statusBadgeHtml(e.status)}</span>` : statusBadgeHtml(e.status)}
                ${applyBadge}${verifFailedBadge}${outOfScopeBadge}${anomalyBadge}
                <span class="muted mono">${esc(e.model_used)}</span>
                <span class="ev-compact-sum">${esc(e.summary || e.error_message || e.phase_detail || "—")}</span>
              </div>
              <div class="ev-compact-actions">
                <span class="mono muted" data-live-elapsed>${fmtElapsed(e)}</span>
                <span class="mono muted">${e.usage ? tokTxt : ""}</span>
                <button class="btn sm" data-action="view-task" data-tid="${esc(e.task_id)}" data-jid="${esc(e.job_id)}" ${ui.busy ? "disabled" : ""}>检视</button>
                ${isPendingApply
                  ? `<button class="btn primary sm" data-action="apply-task" data-tid="${esc(e.task_id)}" ${ui.busy ? "disabled" : ""}>回写</button>` : ""}
              </div>
            </div>
          `;
        }

        const actionsHtml = isActive
          ? `<button class="btn danger sm" data-action="cancel-job" data-jid="${esc(e.job_id)}" ${ui.busy ? "disabled" : ""}>取消</button>
             <button class="btn sm" data-action="view-task" data-tid="${esc(e.task_id)}" data-jid="${esc(e.job_id)}" ${ui.busy ? "disabled" : ""}>详情</button>`
          : isPendingApply
          ? `<button class="btn primary sm" data-action="apply-task" data-tid="${esc(e.task_id)}" ${ui.busy ? "disabled" : ""}>安全回写</button>
             <button class="btn sm" data-action="view-task" data-tid="${esc(e.task_id)}" data-jid="${esc(e.job_id)}" ${ui.busy ? "disabled" : ""}>详情与差异</button>
             <button class="btn sm" data-action="open-continue" data-jid="${esc(e.job_id)}" ${ui.busy ? "disabled" : ""}>继续</button>
             <button class="btn ghost-danger sm" data-action="discard-task" data-tid="${esc(e.task_id)}" ${ui.busy ? "disabled" : ""}>丢弃</button>`
          : `<button class="btn sm" data-action="view-task" data-tid="${esc(e.task_id)}" data-jid="${esc(e.job_id)}" ${ui.busy ? "disabled" : ""}>详情与差异</button>
             ${e.workspace_exists ? `<button class="btn sm" data-action="open-continue" data-jid="${esc(e.job_id)}" ${ui.busy ? "disabled" : ""}>继续</button>` : ""}
             ${e.applied_at && e.can_rollback ? `<button class="btn sm" data-action="rollback-task" data-tid="${esc(e.task_id)}" ${ui.busy ? "disabled" : ""}>回退</button>` : ""}
             ${e.workspace_exists ? `<button class="btn ghost-danger sm" data-action="discard-task" data-tid="${esc(e.task_id)}" ${ui.busy ? "disabled" : ""}>丢弃</button>` : ""}`;

        return `
          <div class="event-card ${toneCls}" data-live-job="${esc(e.job_id)}">
            <div class="event-head">
              <div class="event-badges">
                <strong class="ev-proj mono" data-tip="任务 ${esc(e.task_id)}">${esc(e.project_id)}</strong>
                <span class="ev-round-tag" data-live-round data-tip="任务 ${esc(e.task_id)}">第 ${e.round_index} 轮${ui.eventGroupByTask && taskRounds > 1 ? ` · 共 ${taskRounds} 轮` : ""}</span>
                ${isActive ? `<span data-live-status data-status="${esc(e.status)}">${statusBadgeHtml(e.status)}</span>` : statusBadgeHtml(e.status)}
                ${applyBadge}${verifFailedBadge}${outOfScopeBadge}${anomalyBadge}
              </div>
              <div class="ev-actions">
                ${actionsHtml}
              </div>
            </div>
            ${isActive ? renderProgress(e) : ""}
            ${e.summary ? `<div class="ev-summary">${esc(e.summary)}</div>` : ""}
            ${e.error_message ? `<div class="ev-error-line" data-tip="${esc(`${e.error_code || "ERROR"}：${e.error_message}`)}"><strong>${esc(e.error_code || "ERROR")}</strong> · <span>${esc(e.error_message)}</span></div>` : ""}
            ${renderFailedChecks(e.verification_checks, `event:${e.job_id}`)}
            <div class="ev-footer">
              <div class="ev-meta-inline">
                <span class="mono">${esc(e.model_used)} (${esc(e.reasoning_effort)})</span>
                <span data-tip="精确开始时间：${esc(fmtDateTime(e.started_at))}">${esc(fmtRelativeTime(e.started_at))}</span>
                <span>耗时 <span ${isActive ? "data-live-elapsed" : ""}>${fmtElapsed(e)}</span></span>
                ${e.usage ? `<span>${tokTxt} Token</span><span>缓存 ${esc(cacheTxt)}</span><span>${fmtMoney(e.cost_usd, cur, fx)}</span>` : ""}
              </div>
              ${filesHtml}
            </div>
          </div>
        `;
      }).join("")
    : `<div class="card empty-state">
         <div class="empty-state-icon">${hasAnyFilter ? "⌕" : "✦"}</div>
         <div class="empty-state-title">${hasAnyFilter ? "没有匹配的请求事件" : "还没有任何协作任务记录"}</div>
         <div class="empty-state-desc">${hasAnyFilter ? "当前过滤条件下暂无记录，可一键重置条件查看全部历史。" : "可以直接在聊天里让当前 Antigravity 对话模型调度 Codex，或点击下方按钮在侧边栏直接派发任务。"}</div>
         <div class="actions-row" style="margin-top:4px">
           ${hasAnyFilter ? `<button type="button" class="btn" data-action="reset-ev-filters">清除全部筛选</button>` : ""}
           <button type="button" class="btn primary" data-action="open-quick-dispatch" ${ui.busy ? "disabled" : ""}>+ 快速派发任务</button>
         </div>
       </div>`;

  return `
    <div class="ev-toolbar">
      <div class="ev-toolbar-top">
        <div class="mini-pills">
          <button class="mini-pill ${ui.eventFilter === "all" ? "active" : ""}" data-ev-filter="all">全部 (${baseByProject.length})</button>
          ${cntRunning > 0 || ui.eventFilter === "running" ? `<button class="mini-pill ${ui.eventFilter === "running" ? "active" : ""}" data-ev-filter="running">运行中 (${cntRunning})</button>` : ""}
          ${cntPendingApply > 0 || ui.eventFilter === "pending_apply" ? `<button class="mini-pill ${ui.eventFilter === "pending_apply" ? "active" : ""}" data-ev-filter="pending_apply">待回写 (${cntPendingApply})</button>` : ""}
          <button class="mini-pill ${ui.eventFilter === "completed" ? "active" : ""}" data-ev-filter="completed">成功 (${cntOk})</button>
          <button class="mini-pill ${ui.eventFilter === "failed" ? "active" : ""}" data-ev-filter="failed">失败/超时 (${cntFail})</button>
          ${cntAnomaly > 0 || ui.eventFilter === "cache_anomaly" ? `<button class="mini-pill ${ui.eventFilter === "cache_anomaly" ? "active" : ""}" data-ev-filter="cache_anomaly">缓存异常 (${cntAnomaly})</button>` : ""}
          ${cntCancel > 0 || ui.eventFilter === "cancelled" ? `<button class="mini-pill ${ui.eventFilter === "cancelled" ? "active" : ""}" data-ev-filter="cancelled">已取消 (${cntCancel})</button>` : ""}
        </div>
        <div class="ev-toolbar-actions">
          ${renderCustomSelect("ev-project-filter", projOpts, ui.eventProjectFilter, { pill: true, openId: ui.openSelectId })}
          <button type="button" class="btn primary" data-action="open-quick-dispatch" ${ui.busy ? "disabled" : ""}>+ 快速派发</button>
        </div>
      </div>
      <div class="ev-toolbar-sub">
        <div class="ev-toolbar-utils">
          <div class="ev-search-wrap">
            <input id="ev-search" type="search" value="${esc(ui.eventSearchQuery)}" placeholder="搜索摘要、文件名、错误码…" aria-label="搜索请求事件" />
            ${ui.eventSearchQuery ? '<button type="button" class="ev-search-clear" data-action="clear-ev-search" title="清空搜索">×</button>' : ""}
          </div>
          <button type="button" class="mini-pill ${ui.eventCompactMode ? "active" : ""}" data-action="toggle-ev-compact">紧凑视图</button>
          <button type="button" class="mini-pill ${ui.eventGroupByTask ? "active" : ""}" data-action="toggle-ev-group">按任务折叠</button>
          ${ui.eventProjectFilter !== "all" ? `<button type="button" class="btn sm" data-action="open-proj-backups" data-pid="${esc(ui.eventProjectFilter)}" ${ui.busy ? "disabled" : ""}>恢复点</button>` : ""}
        </div>
        <div class="ev-toolbar-export">
          <button type="button" class="btn sm" data-action="export-events-csv" ${ui.busy || filtered.length === 0 ? "disabled" : ""}>CSV</button>
          <button type="button" class="btn sm" data-action="export-events-json" ${ui.busy || filtered.length === 0 ? "disabled" : ""}>JSON</button>
        </div>
      </div>
    </div>
    ${ui.eventTimeWindow ? `
      <div class="filter-chip-bar">
        <span class="filter-chip"><span>时间窗口：${esc(ui.eventTimeWindow.label)}</span><button type="button" data-action="clear-time-window" aria-label="清除时间筛选">×</button></span>
      </div>` : ""}
    ${ui.selectedTaskDetail ? renderTaskDetail(ui.selectedTaskDetail, s, ui) : ""}
    ${rowsHtml}
    ${remainingCount > 0 ? `<div class="ev-load-more"><button type="button" class="btn" data-action="load-more-events">加载更多（剩余 ${remainingCount} 条）</button></div>` : ""}
  `;
}

export function pickAgyAccount(s: DashboardState, selectedEmail: string): AntigravityAccountSnapshot | null {
  const agy = s.quota?.antigravity_snapshot;
  if (!agy?.available || !agy.accounts?.length) return null;
  if (selectedEmail) {
    const matched = agy.accounts.find((a) => a.email === selectedEmail);
    if (matched) return matched;
  }
  return agy.accounts.find((a) => a.email === agy.active_email) ?? agy.accounts[0];
}

export function agyMinRemain(group: AntigravityGroup | undefined): number | null {
  if (!group) return null;
  const vals = [group.primary?.remaining_percent, group.secondary?.remaining_percent].filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  return vals.length ? Math.min(...vals) : null;
}

function computeWeeklyPace(remainingPct: number, resetsAtSec: number | null | undefined, windowMinutes: number | null | undefined) {
  const daysMin = windowMinutes && windowMinutes >= 1440 ? windowMinutes : 10080;
  if (!resetsAtSec || resetsAtSec * 1000 <= Date.now()) {
    return { elapsedPct: null, expectedRemainingPct: null, status: remainingPct >= 99.5 ? "full" : "steady", label: remainingPct >= 99.5 ? "满额待命" : "到达重置点 · 待刷新" };
  }
  const cycleMs = Math.max(86_400_000, daysMin * 60_000);
  const remainingMs = Math.max(0, resetsAtSec * 1000 - Date.now());
  const elapsedMs = Math.max(0, Math.min(cycleMs, cycleMs - remainingMs));
  const elapsedPct = Math.round((elapsedMs / cycleMs) * 1000) / 10;
  const expectedRemainingPct = Math.round(Math.max(0, Math.min(100, (remainingMs / cycleMs) * 100)) * 10) / 10;
  const delta = remainingPct - expectedRemainingPct;
  const remainDays = Math.max(0.08, remainingMs / 86_400_000);
  const dailyBudget = remainingPct / remainDays;

  if (remainingPct <= 5) return { elapsedPct, expectedRemainingPct, status: "critical", label: "余量告急" };
  if (remainingPct >= 99.5) return { elapsedPct, expectedRemainingPct, status: "full", label: "满额待命" };
  if (delta < -10) return { elapsedPct, expectedRemainingPct, status: "fast", label: `消耗偏快 · 日均 ${dailyBudget.toFixed(1)}%` };
  if (delta >= 8) return { elapsedPct, expectedRemainingPct, status: "ahead", label: `余量充裕 · 日均 ${dailyBudget.toFixed(1)}%` };
  return { elapsedPct, expectedRemainingPct, status: "steady", label: `节奏均衡 · 日均 ${dailyBudget.toFixed(1)}%` };
}

function buildQuotaCurveSvg(curve: Array<[number, number]>, strokeColor: string, gradId: string, mode: "remaining" | "used"): string {
  if (!curve || curve.length < 2) return "";
  const w = 96;
  const h = 18;
  const padY = 2;
  const minTs = curve[0][0];
  const maxTs = curve[curve.length - 1][0];
  const span = Math.max(1, maxTs - minTs);
  const coords = curve.map(([ts, rem], idx) => {
    const val = mode === "remaining" ? rem : Math.max(0, Math.min(100, 100 - rem));
    const x = maxTs > minTs ? ((ts - minTs) / span) * w : (idx / (curve.length - 1)) * w;
    const y = padY + (1 - val / 100) * (h - padY * 2);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const area = `0,${h} ${coords.join(" ")} ${w},${h}`;
  return `
    <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
      <defs>
        <linearGradient id="${esc(gradId)}" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${strokeColor}" stop-opacity="0.26"/>
          <stop offset="100%" stop-color="${strokeColor}" stop-opacity="0.02"/>
        </linearGradient>
      </defs>
      <polygon points="${area}" fill="url(#${esc(gradId)})"/>
      <polyline points="${coords.join(" ")}" fill="none" stroke="${strokeColor}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>
  `;
}

function buildFlatQuotaBaselineSvg(barPct: number, strokeColor: string, gradId: string): string {
  const w = 96;
  const h = 18;
  const padY = 2;
  const val = Math.max(0, Math.min(100, barPct));
  const y = (padY + (1 - val / 100) * (h - padY * 2)).toFixed(1);
  return `
    <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
      <defs>
        <linearGradient id="${esc(gradId)}" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${strokeColor}" stop-opacity="0.16"/>
          <stop offset="100%" stop-color="${strokeColor}" stop-opacity="0.01"/>
        </linearGradient>
      </defs>
      <polygon points="0,${h} 0,${y} ${w},${y} ${w},${h}" fill="url(#${esc(gradId)})"/>
      <line x1="0" y1="${y}" x2="${w}" y2="${y}" stroke="${strokeColor}" stroke-width="1.4" stroke-dasharray="3 2.5" stroke-opacity="0.72"/>
    </svg>
  `;
}

function renderQuotaTile(opts: {
  tileKey: string;
  engine: EngineBrand;
  poolLabel: string;
  windowLabel: string;
  remainingPct: number;
  usedPct: number;
  resetsAt: number | null | undefined;
  windowMinutes: number | null | undefined;
  isStale: boolean;
  isWeekly: boolean;
  mode: "remaining" | "used";
  curve?: Array<[number, number]>;
  burnPctPerHour?: number | null;
  etaSeconds?: number | null;
  willLastUntilReset?: boolean | null;
  calibration?: AntigravityBucket["calibration"];
  observedRequests?: number | null;
  observedTokens?: number | null;
  currency: string;
  fxRate: number;
  gradId: string;
}): string {
  const { remainingPct, usedPct, resetsAt, windowMinutes, isStale, isWeekly, mode } = opts;
  const barPct = mode === "remaining" ? remainingPct : usedPct;
  const barCls = remainingPct <= 15 ? "err" : remainingPct <= 40 ? "warn" : "ok";
  const primaryTxt = mode === "remaining" ? `剩 ${remainingPct.toFixed(1)}%` : `已用 ${usedPct.toFixed(1)}%`;
  const secondaryTxt = mode === "remaining" ? `已用 ${usedPct.toFixed(1)}%` : `剩 ${remainingPct.toFixed(1)}%`;
  const pace = isWeekly ? computeWeeklyPace(remainingPct, resetsAt, windowMinutes) : null;

  let resetLine = "";
  if (resetsAt) {
    resetLine = isStale ? `重置 ${fmtDateTime(resetsAt)}` : `重置 ${fmtDateTime(resetsAt)} · ${fmtCountdown(resetsAt)}`;
  } else if (remainingPct >= 99.5) {
    resetLine = "满额待命 · 首次调用开启 5h 计时";
  } else {
    resetLine = "等待重置时间同步";
  }

  let statusPill = "";
  if (isStale) {
    statusPill = '<span class="pace-pill stale">待下次刷新</span>';
  } else if (opts.willLastUntilReset === false && opts.etaSeconds != null) {
    const tip = `按近期突发燃速 ${opts.burnPctPerHour ?? "-"}%/h 估算`;
    statusPill = `<span class="pace-pill fast" data-tip="${esc(tip)}">约 ${fmtDurationShort(opts.etaSeconds)} 耗尽</span>`;
  } else if (pace) {
    const tipAttr = opts.burnPctPerHour ? ` data-tip="近期燃速 ${opts.burnPctPerHour}%/h"` : "";
    statusPill = `<span class="pace-pill ${pace.status}"${tipAttr}>${esc(pace.label)}</span>`;
  } else if (remainingPct >= 99.5) {
    statusPill = '<span class="pace-pill full">满额待命</span>';
  } else if (opts.burnPctPerHour != null && opts.burnPctPerHour > 0) {
    const tipAttr = opts.etaSeconds != null ? ` data-tip="按当前燃速约 ${fmtDurationShort(opts.etaSeconds)} 耗尽"` : "";
    statusPill = `<span class="pace-pill steady"${tipAttr}>燃速 ${opts.burnPctPerHour}%/h</span>`;
  } else {
    statusPill = '<span class="pace-pill steady">余量平稳</span>';
  }

  const strokeColor = barCls === "err" ? "var(--cb-red)" : barCls === "warn" ? "var(--cb-amber)" : "var(--cb-accent)";
  const sparkSvg = opts.curve && opts.curve.length >= 2
    ? buildQuotaCurveSvg(opts.curve, strokeColor, opts.gradId, mode)
    : buildFlatQuotaBaselineSvg(barPct, strokeColor, `${opts.gradId}-flat`);

  const statParts = [
    opts.observedRequests ? `${opts.observedRequests} 次` : "",
    opts.observedTokens ? `${fmtTokens(opts.observedTokens)} Token` : "",
  ].filter(Boolean);

  return `
    <div class="card quota-tile clickable" data-action="open-burn-curve" data-tile-key="${esc(opts.tileKey)}" data-tip="点击查看燃耗曲线与 100% 满额校准详情">
      <div class="quota-tile-head">
        <div class="quota-tile-title">
          ${renderEngineIcon(opts.engine, "md")}
          <strong>${esc(opts.poolLabel)}</strong>
          <span class="badge">${esc(opts.windowLabel)}</span>
        </div>
        <div class="quota-metric-pct mono"><span data-count-key="qt-${esc(opts.gradId)}-${mode}" data-count-val="${(mode === "remaining" ? remainingPct : usedPct).toFixed(1)}" data-count-fmt="pct1" data-count-prefix="${mode === "remaining" ? "剩 " : "已用 "}" data-count-final="${esc(primaryTxt)}">${esc(primaryTxt)}</span> <small>· ${esc(secondaryTxt)}</small></div>
      </div>
      <div class="quota-bar-track">
        <div class="quota-bar-fill ${barCls}" style="width:${Math.max(0, Math.min(100, barPct))}%"></div>
      </div>
      <div class="quota-tile-foot">
        <span class="quota-reset-txt">${esc(resetLine)}</span>
        ${statusPill}
      </div>
      <div class="quota-tile-bottom">
        <div class="quota-spark-slot">${sparkSvg}</div>
        <div class="quota-stat-inline">
          <span>${statParts.length ? esc(statParts.join(" · ")) : "本周期暂无调用"}</span>
          <span class="quota-detail-cue">详情 ↗</span>
        </div>
      </div>
    </div>
  `;
}

function buildDualEngineAdvice(s: DashboardState, agyAcc: AntigravityAccountSnapshot | null) {
  const codex = s.quota?.codex_snapshot;
  const c5Rem = codex?.available && codex.primary ? Math.max(0, 100 - Number(codex.primary.used_percent || 0)) : null;
  const c7Rem = codex?.available && codex.secondary ? Math.max(0, 100 - Number(codex.secondary.used_percent || 0)) : null;
  const cMin = [c5Rem, c7Rem].filter((v): v is number => v !== null).reduce((a, b) => Math.min(a, b), 100);
  const cUrgentEta = codex?.available && codex.primary?.will_last_until_reset === false && codex.primary?.eta_seconds != null
    ? codex.primary.eta_seconds : null;

  const gMin = agyMinRemain(agyAcc?.groups.find((g) => g.key === "gemini"));
  const clMin = agyMinRemain(agyAcc?.groups.find((g) => g.key === "claude"));
  const agySummaryParts = [gMin !== null ? `Gemini 余 ${gMin.toFixed(0)}%` : "", clMin !== null ? `Claude/GPT 余 ${clMin.toFixed(0)}%` : ""].filter(Boolean);

  if (!codex?.available && !agyAcc) {
    return {
      tone: "warn" as const,
      title: "正在等待本地额度日志",
      desc: "运行一次 Codex 任务后将自动读取 ChatGPT/Codex 额度；Antigravity 额度为可选本地数据源。",
      showBudgetBtn: false,
    };
  }
  if (codex?.available && (cMin < 20 || (cUrgentEta !== null && cUrgentEta < 3600)) && (gMin ?? 100) >= 30) {
    return {
      tone: (cMin < 5 ? "crit" : "warn") as "crit" | "warn",
      title: cUrgentEta !== null ? `Codex 预计 ${fmtDurationShort(cUrgentEta)} 触顶 · 建议分流` : "建议分流：Codex 余量偏紧",
      desc: `Codex 5h 剩 ${c5Rem?.toFixed(0) ?? "-"}% / 7d 剩 ${c7Rem?.toFixed(0) ?? "-"}%，建议切换为「省额轻改 (low)」，常规修改也可直接由当前 Antigravity 主控模型直出。`,
      showBudgetBtn: true,
    };
  }
  if (agyAcc && ((gMin !== null && gMin < 20) || (clMin !== null && clMin < 20)) && (cMin >= 30 || !codex?.available)) {
    return {
      tone: (Math.min(gMin ?? 100, clMin ?? 100) < 5 ? "crit" : "warn") as "crit" | "warn",
      title: "Antigravity 余量偏紧 · 建议把重体力活全派给 Codex",
      desc: `${codex?.available ? `Codex 仍有 5h ${c5Rem?.toFixed(0) ?? "-"}% / 7d ${c7Rem?.toFixed(0) ?? "-"}%` : ""}；把批量编码交给 Codex 隔离副本，可大幅节省 Antigravity 对话额度。`,
      showBudgetBtn: false,
    };
  }
  return {
    tone: "ok" as const,
    title: "双引擎协同余量充沛",
    desc: `${codex?.available ? `Codex 剩 ${c5Rem?.toFixed(0) ?? "-"}%(5h) / ${c7Rem?.toFixed(0) ?? "-"}%(7d)` : "Codex 待首次任务"}${agySummaryParts.length ? ` · Antigravity ${agySummaryParts.join(" · ")}` : ""} · 可放心执行规划 + 并发重构。`,
    showBudgetBtn: false,
  };
}

function plateEmblemSvg(kind: "spark" | "crown" | "shield" | "prism" | "node"): string {
  if (kind === "prism") {
    return `<svg class="plan-plate-emblem" width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8 1.2L10.3 5.7L14.8 8L10.3 10.3L8 14.8L5.7 10.3L1.2 8L5.7 5.7L8 1.2Z" fill="currentColor" fill-opacity="0.92"/><circle cx="8" cy="8" r="1.5" fill="#0b0f19" fill-opacity="0.65"/></svg>`;
  }
  if (kind === "crown") {
    return `<svg class="plan-plate-emblem" width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M2.2 11.8L3.1 4.8L6.1 7.6L8 3.6L9.9 7.6L12.9 4.8L13.8 11.8H2.2Z" fill="currentColor" fill-opacity="0.95"/><rect x="2.4" y="12.6" width="11.2" height="1.4" rx="0.7" fill="currentColor" fill-opacity="0.75"/></svg>`;
  }
  if (kind === "shield") {
    return `<svg class="plan-plate-emblem" width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8 1.5L13.5 3.8V7.6C13.5 11.1 11.1 13.8 8 14.8C4.9 13.8 2.5 11.1 2.5 7.6V3.8L8 1.5Z" stroke="currentColor" stroke-width="1.5" fill="currentColor" fill-opacity="0.22"/></svg>`;
  }
  if (kind === "node") {
    return `<svg class="plan-plate-emblem" width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="2.2" y="2.2" width="11.6" height="11.6" rx="2.6" stroke="currentColor" stroke-width="1.4" fill="currentColor" fill-opacity="0.14"/><path d="M5.2 6.2L7.5 8L5.2 9.8M8.4 9.8H11" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
  }
  return `<svg class="plan-plate-emblem" width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8 1.6L13.2 4.6V11.4L8 14.4L2.8 11.4V4.6L8 1.6Z" stroke="currentColor" stroke-width="1.45" fill="currentColor" fill-opacity="0.18"/><circle cx="8" cy="8" r="2.1" fill="currentColor"/></svg>`;
}

function renderPlanPlate(
  engine: "codex" | "agy",
  rawPlan?: string | null,
  tip?: string
): string {
  let brand = "";
  let tier = "";
  let tierCls = "tier-std";
  let emblemKind: "spark" | "crown" | "shield" | "prism" | "node" = "spark";

  if (engine === "codex") {
    const up = (rawPlan || "").trim().toUpperCase();
    if (up === "PLUS") {
      brand = "CHATGPT";
      tier = "PLUS";
      tierCls = "tier-plus";
      emblemKind = "spark";
    } else if (up === "PRO") {
      brand = "CHATGPT";
      tier = "PRO";
      tierCls = "tier-pro";
      emblemKind = "crown";
    } else if (up === "TEAM" || up === "ENTERPRISE") {
      brand = "CHATGPT";
      tier = up;
      tierCls = "tier-enterprise";
      emblemKind = "shield";
    } else if (up) {
      brand = "CHATGPT";
      tier = up;
      tierCls = "tier-plus";
      emblemKind = "spark";
    } else {
      brand = "OPENAI";
      tier = "CODEX CLI";
      tierCls = "tier-std";
      emblemKind = "node";
    }
  } else {
    const raw = (rawPlan || "").trim();
    const lo = raw.toLowerCase();
    if (lo.includes("ultra")) {
      brand = "GOOGLE AI";
      tier = "ULTRA";
      tierCls = "tier-ultra";
      emblemKind = "prism";
    } else if (lo.includes("pro")) {
      brand = "GOOGLE AI";
      tier = "PRO";
      tierCls = "tier-agy-pro";
      emblemKind = "prism";
    } else if (lo.includes("free")) {
      brand = "GOOGLE AI";
      tier = "FREE";
      tierCls = "tier-std";
      emblemKind = "node";
    } else if (raw) {
      if (raw.toUpperCase().startsWith("GOOGLE AI ")) {
        brand = "GOOGLE AI";
        tier = raw.slice(10).trim().toUpperCase();
      } else {
        brand = "ANTIGRAVITY";
        tier = raw.toUpperCase();
      }
      tierCls = "tier-agy";
      emblemKind = "prism";
    } else {
      brand = "GOOGLE";
      tier = "ANTIGRAVITY";
      tierCls = "tier-agy";
      emblemKind = "prism";
    }
  }

  const innerHtml = `
    <span class="plan-plate-rivet" aria-hidden="true"></span>
    ${plateEmblemSvg(emblemKind)}
    <span class="plan-plate-sep" aria-hidden="true"></span>
    <span class="plan-plate-text">
      ${brand ? `<span class="plan-plate-brand">${esc(brand)}</span>` : ""}
      <span class="plan-plate-tier">${esc(tier)}</span>
    </span>
    <span class="plan-plate-rivet" aria-hidden="true"></span>
  `;

  return `<span class="plan-plate ${tierCls}"${tip ? ` data-tip="${esc(tip)}"` : ""}>${innerHtml}</span>`;
}

export function renderQuotaTab(s: DashboardState, ui: UiRenderContext): string {
  const cur = "USD";
  const fx = 7.25;
  const activeAgy = pickAgyAccount(s, ui.selectedAgyEmail);
  const advice = buildDualEngineAdvice(s, activeAgy);
  const snap = s.quota?.codex_snapshot;
  const agy = s.quota?.antigravity_snapshot;
  const agyUsage = s.analytics?.antigravity_usage;

  const codexMetaParts: string[] = [];
  if (snap?.available) {
    if (snap.credits?.balance) codexMetaParts.push(`点数 ${Number(snap.credits.balance).toFixed(2)}`);
    if (snap.source_timestamp) codexMetaParts.push(fmtDateTime(snap.source_timestamp));
  } else {
    codexMetaParts.push(snap?.reason || "暂未采集到本地日志");
  }
  const codexMeta = codexMetaParts.join(" · ");

  const acctOpts: CustomSelectOpt[] = (agy?.accounts ?? []).map((acc) => ({
    value: acc.email,
    label: acc.email === agy?.active_email ? `${acc.email} (当前)` : acc.email,
    sub: `快照于 ${fmtDateTime(acc.observed_at)}`,
  }));
  const isSyntheticLocalEmail = activeAgy?.email === "local@antigravity";
  const agyTip = activeAgy
    ? isSyntheticLocalEmail
      ? activeAgy.plan_label
        ? `本机登录账号（官方 agy usage 实时获取 · 自动识别套餐：${activeAgy.plan_label}）`
        : "本机登录账号（官方 agy usage 实时获取）"
      : activeAgy.plan_label
        ? `本机账号：${activeAgy.email}（自动识别套餐：${activeAgy.plan_label}）`
        : `本机账号：${activeAgy.email}`
    : "";
  const fallbackPlan = s.settings?.antigravity_plan_tier || agyUsage?.inferred_plan_label || null;
  const agyPlateEl = agy?.available && activeAgy
    ? `${renderPlanPlate("agy", activeAgy.plan_label || fallbackPlan, agyTip)}${
        agy.accounts.length > 1
          ? `<div class="quota-account-switch">${renderCustomSelect("q-agy-account", acctOpts, activeAgy.email, { pill: true, openId: ui.openSelectId })}</div>`
          : ""
      }`
    : agyUsage?.available
      ? fallbackPlan
        ? renderPlanPlate("agy", fallbackPlan, `基于本机近 7 天实测用量自动识别套餐：${fallbackPlan}`)
        : '<span class="badge ok">本机直读统计</span>'
      : `<span class="badge">${agy?.optional_missing ? "可选数据源未启用" : "暂未采集"}</span>`;
  const agyMeta = agy?.available && activeAgy
    ? agy.from_mirror
      ? `本地备份快照 · ${fmtDateTime(activeAgy.observed_at)}`
      : `更新于 ${fmtDateTime(activeAgy.observed_at)}`
    : agyUsage?.available
      ? `直读本机对话库 · 7天 ${agyUsage.ranges?.["7d"]?.requests ?? 0} 次`
      : "";

  const tiles: string[] = [];
  if (snap?.available && (snap.primary || snap.secondary)) {
    if (snap.primary) {
      const u5 = Number(snap.primary.used_percent || 0);
      tiles.push(renderQuotaTile({
        tileKey: "codex:primary",
        engine: "codex",
        poolLabel: "Codex 主额度池",
        windowLabel: "5 小时窗口",
        remainingPct: snap.primary.remaining_percent ?? Math.max(0, 100 - u5),
        usedPct: u5,
        resetsAt: snap.primary.resets_at,
        windowMinutes: snap.primary.window_minutes ?? 300,
        isStale: Boolean(snap.primary.is_stale),
        isWeekly: false,
        mode: ui.quotaDisplayMode,
        curve: snap.primary.curve,
        burnPctPerHour: snap.primary.burn_pct_per_hour,
        etaSeconds: snap.primary.eta_seconds,
        willLastUntilReset: snap.primary.will_last_until_reset,
        calibration: snap.primary.calibration,
        observedRequests: s.quota.bridge_rolling_5h.requests,
        observedTokens: s.quota.bridge_rolling_5h.input_tokens + s.quota.bridge_rolling_5h.output_tokens,
        currency: cur,
        fxRate: fx,
        gradId: "q-codex-5h",
      }));
    }
    if (snap.secondary) {
      const u7 = Number(snap.secondary.used_percent || 0);
      tiles.push(renderQuotaTile({
        tileKey: "codex:secondary",
        engine: "codex",
        poolLabel: "Codex 主额度池",
        windowLabel: "7 天周限额",
        remainingPct: snap.secondary.remaining_percent ?? Math.max(0, 100 - u7),
        usedPct: u7,
        resetsAt: snap.secondary.resets_at,
        windowMinutes: snap.secondary.window_minutes ?? 10080,
        isStale: Boolean(snap.secondary.is_stale),
        isWeekly: true,
        mode: ui.quotaDisplayMode,
        curve: snap.secondary.curve,
        burnPctPerHour: snap.secondary.burn_pct_per_hour,
        etaSeconds: snap.secondary.eta_seconds,
        willLastUntilReset: snap.secondary.will_last_until_reset,
        calibration: snap.secondary.calibration,
        observedRequests: s.quota.bridge_rolling_7d.requests,
        observedTokens: s.quota.bridge_rolling_7d.input_tokens + s.quota.bridge_rolling_7d.output_tokens,
        currency: cur,
        fxRate: fx,
        gradId: "q-codex-7d",
      }));
    }
  } else {
    tiles.push(`
      <div class="card quota-tile quota-tile-span">
        <div class="quota-tile-title">${renderEngineIcon("codex", "md")}<strong>ChatGPT / Codex 本机额度</strong></div>
        <div class="muted" style="margin-top:6px">${esc(snap?.reason || "暂未读取到本地 Codex 额度日志。")}</div>
      </div>
    `);
  }

  if (agy?.available && activeAgy) {
    activeAgy.groups.forEach((grp, idx) => {
      if (grp.primary) {
        tiles.push(renderQuotaTile({
          tileKey: `agy:${activeAgy.email}:${grp.key}:primary`,
          engine: "agy",
          poolLabel: `Antigravity · ${grp.short_name}`,
          windowLabel: "5 小时窗口",
          remainingPct: grp.primary.remaining_percent,
          usedPct: grp.primary.used_percent,
          resetsAt: grp.primary.resets_at,
          windowMinutes: grp.primary.window_minutes,
          isStale: grp.primary.is_stale,
          isWeekly: false,
          mode: ui.quotaDisplayMode,
          curve: grp.primary.curve,
          burnPctPerHour: grp.primary.burn_pct_per_hour,
          etaSeconds: grp.primary.eta_seconds,
          willLastUntilReset: grp.primary.will_last_until_reset,
          calibration: grp.primary.calibration,
          observedRequests: grp.primary.observed_requests,
          observedTokens: grp.primary.observed_tokens,
          currency: cur,
          fxRate: fx,
          gradId: `q-agy-5h-${idx}`,
        }));
      }
      if (grp.secondary) {
        tiles.push(renderQuotaTile({
          tileKey: `agy:${activeAgy.email}:${grp.key}:secondary`,
          engine: "agy",
          poolLabel: `Antigravity · ${grp.short_name}`,
          windowLabel: "7 天周限额",
          remainingPct: grp.secondary.remaining_percent,
          usedPct: grp.secondary.used_percent,
          resetsAt: grp.secondary.resets_at,
          windowMinutes: grp.secondary.window_minutes,
          isStale: grp.secondary.is_stale,
          isWeekly: true,
          mode: ui.quotaDisplayMode,
          curve: grp.secondary.curve,
          burnPctPerHour: grp.secondary.burn_pct_per_hour,
          etaSeconds: grp.secondary.eta_seconds,
          willLastUntilReset: grp.secondary.will_last_until_reset,
          calibration: grp.secondary.calibration,
          observedRequests: grp.secondary.observed_requests,
          observedTokens: grp.secondary.observed_tokens,
          currency: cur,
          fxRate: fx,
          gradId: `q-agy-7d-${idx}`,
        }));
      }
    });
    if (agy.from_mirror && agy.mirror_note) {
      tiles.push(`<div class="quota-tile-span quota-mirror-note">${esc(agy.mirror_note)}</div>`);
    }
  } else {
    const orderedKeys = ["gemini", "claude", "argon"] as const;
    const localPools = agyUsage?.available
      ? orderedKeys.map((k) => agyUsage.local_pools?.[k]).filter((p): p is NonNullable<typeof p> => Boolean(p))
      : [];
    if (localPools.length > 0) {
      const renderLocalQuotaTile = (
        poolLabel: string,
        winLabel: string,
        w: { requests: number; total_tokens: number; cache_hit_rate: number; cost_usd: number; saved_usd: number },
        gradId: string
      ) => {
        const hasUse = w.requests > 0 || w.total_tokens > 0;
        const primaryMetric = hasUse ? `已用 ${fmtTokens(w.total_tokens)}` : "暂无消耗";
        const secondaryMetric = hasUse ? fmtMoney(w.cost_usd, cur, fx) : "0 Token";
        const footLeft = hasUse
          ? `缓存命中 ${w.cache_hit_rate}% · 已省 ${fmtMoney(w.saved_usd, cur, fx)}`
          : "本窗口暂无调用记录";
        const pillHtml = hasUse
          ? '<span class="pace-pill stale" data-tip="重启一次 Antigravity 激活快照源后自动恢复实时剩余百分比">待同步余量%</span>'
          : '<span class="pace-pill full">窗口空闲</span>';
        const sparkSvg = buildFlatQuotaBaselineSvg(hasUse ? 100 : 0, "var(--cb-accent)", gradId);
        return `
          <div class="card quota-tile">
            <div class="quota-tile-head">
              <div class="quota-tile-title">
                ${renderEngineIcon("agy", "md")}
                <strong>Antigravity · ${esc(poolLabel)}</strong>
                <span class="badge">${esc(winLabel)}</span>
              </div>
              <div class="quota-metric-pct mono"><span>${esc(primaryMetric)}</span> <small>· ${esc(secondaryMetric)}</small></div>
            </div>
            <div class="quota-bar-track">
              <div class="quota-bar-fill ok" style="width:${hasUse ? 100 : 0}%;opacity:${hasUse ? 0.28 : 0}"></div>
            </div>
            <div class="quota-tile-foot">
              <span class="quota-reset-txt">${esc(footLeft)}</span>
              ${pillHtml}
            </div>
            <div class="quota-tile-bottom">
              <div class="quota-spark-slot">${sparkSvg}</div>
              <div class="quota-stat-inline">
                <span>${hasUse ? `${w.requests} 次 · ${fmtTokens(w.total_tokens)} Token` : "本周期暂无调用"}</span>
              </div>
            </div>
          </div>
        `;
      };
      localPools.forEach((pool, idx) => {
        tiles.push(renderLocalQuotaTile(pool.label, "5 小时窗口", pool.h5, `q-agy-loc-5h-${idx}`));
        tiles.push(renderLocalQuotaTile(pool.label, "7 天周限额", pool.d7, `q-agy-loc-7d-${idx}`));
      });
      tiles.push(`
        <div class="quota-tile-span quota-mirror-note"><strong>Antigravity 本机额度</strong>：当前本机尚无实时配额百分比快照（重装 Powertools 后需彻底关闭并重启一次 Antigravity 客户端才会重新生成 <code>quota-snapshots.json</code>，生成一次后 Codex Bridge 会自动永久备份）。上方已通过本机对话库直读统计真实消耗。</div>
      `);
    } else {
      tiles.push(`
        <div class="card quota-tile quota-tile-span quota-tile-muted">
          <div class="quota-tile-title">${renderEngineIcon("agy", "md")}<strong>Antigravity 本机额度</strong></div>
          <div class="muted" style="margin-top:6px">${esc(agy?.reason || "暂未启用 Antigravity 可选数据源（不影响 Codex 正常使用）。")}</div>
        </div>
      `);
    }
  }

  const estRuns = snap?.available ? snap.estimated_runs_by_effort : null;
  const estHtml = estRuns
    ? `<div class="card" style="margin-bottom:14px">
         <div class="card-header">
           <span class="card-title">Codex 各思考深度预计可派发次数</span>
           <span class="badge ${snap?.estimated_basis === "calibrated" ? "ok" : ""}">${snap?.estimated_basis === "calibrated" ? "基于历史实测校准" : "基于余量经验估算"}</span>
         </div>
         <div class="effort-runs-grid">
           ${[["low", "轻改 (low)"], ["medium", "均衡 (medium)"], ["high", "深度 (high)"], ["xhigh", "极限 (xhigh)"]]
             .map(([k, lbl]) => `
               <div class="effort-run-pill">
                 <span class="muted">${lbl}</span>
                 <strong class="mono">约 ${estRuns[k] ?? "—"} 次</strong>
               </div>
             `).join("")}
         </div>
       </div>`
    : "";

  const renderBucketCard = (title: string, bucketKey: string, b: RollingBucket): string => {
    const hit = b.input_tokens > 0 ? `${((b.cached_input_tokens / b.input_tokens) * 100).toFixed(1)}%` : "-";
    return `
      <div class="kpi-card">
        <div class="kpi-label">${esc(title)}</div>
        <div class="kpi-value"><span data-count-key="qb-${esc(bucketKey)}" data-count-val="${b.requests}" data-count-fmt="int" data-count-final="${b.requests}">${b.requests}</span> <span style="font-size:13px;font-weight:500" class="muted">次调用</span></div>
        <div class="kpi-sub">
          <span>Token：${fmtTokens(b.input_tokens + b.output_tokens)}</span>
          <span>缓存命中：${hit}</span>
          <span style="color:var(--cb-green)">省下 ${fmtMoney(b.saved_usd, cur, fx)}</span>
        </div>
      </div>
    `;
  };

  return `
    <div class="quota-advisor ${advice.tone}">
      <div class="quota-advisor-main">
        <div class="quota-advisor-title">
          <span>双引擎额度协同驾驶舱</span>
          <span class="badge ${advice.tone === "ok" ? "ok" : advice.tone === "crit" ? "err" : "warn"}">${esc(advice.title)}</span>
        </div>
        <div class="quota-advisor-desc">${esc(advice.desc)}</div>
      </div>
      <div class="quota-advisor-controls">
        ${advice.showBudgetBtn ? `<button type="button" class="btn primary" data-action="quick-budget-preset" ${ui.busy ? "disabled" : ""}>一键切到省额配置</button>` : ""}
        <div class="mini-pills" role="group" aria-label="额度显示口径">
          <button type="button" class="mini-pill ${ui.quotaDisplayMode === "remaining" ? "active" : ""}" data-quota-mode="remaining">剩余优先</button>
          <button type="button" class="mini-pill ${ui.quotaDisplayMode === "used" ? "active" : ""}" data-quota-mode="used">已用优先</button>
        </div>
      </div>
    </div>

    <div class="quota-sources-bar">
      <div class="quota-source-card">
        <div class="quota-source-left">
          ${renderEngineIcon("codex", "md")}
          <strong>ChatGPT / Codex</strong>
          ${renderPlanPlate("codex", snap?.plan_type)}
        </div>
        <span class="quota-source-meta">${esc(codexMeta)}</span>
      </div>
      <div class="quota-source-card" aria-label="Antigravity 本机额度">
        <div class="quota-source-left">
          ${renderEngineIcon("agy", "md")}
          <strong>Antigravity</strong>
          ${agyPlateEl}
        </div>
        ${agyMeta ? `<span class="quota-source-meta">${esc(agyMeta)}</span>` : ""}
      </div>
    </div>

    <div class="quota-dual-grid">${tiles.join("")}</div>

    ${estHtml}

    <div class="kpi-grid">
      ${renderBucketCard("本插件近 5 小时用量", "5h", s.quota.bridge_rolling_5h)}
      ${renderBucketCard("本插件近 7 天用量", "7d", s.quota.bridge_rolling_7d)}
      ${renderBucketCard("本插件全部累计用量", "all", s.quota.bridge_all_time)}
    </div>
    <div class="muted" style="text-align:right">磁盘空间瘦身、隔离锁解除与保留策略已整合至「设置 → 安全与维护」。</div>
  `;
}

function renderHealthCard(healthReport: HealthReport | null, busy: boolean): string {
  return `
    <div class="card">
      <div class="card-header">
        <span class="card-title">环境体检（只读自检）</span>
        <div class="actions-row" style="margin-top:0">
          ${healthReport ? `<span class="badge ${healthReport.overall === "ok" ? "ok" : healthReport.overall === "warn" ? "warn" : "err"}">${HEALTH_LABELS[healthReport.overall]} · ${esc(fmtDateTime(healthReport.checked_at))}</span>` : ""}
          <button type="button" class="btn primary" data-action="health-check" ${busy ? "disabled" : ""}>一键体检</button>
        </div>
      </div>
      <div class="section-desc">检查 Codex 程序、ChatGPT 登录、Windows 沙盒、数据目录权限与项目文件夹，不读取凭据或修改配置。</div>
      ${healthReport ? `
        <div class="health-list">
          ${healthReport.checks.map((item) => {
            const meta = HEALTH_CHECKS[item.check_id] ?? { title: item.check_id, advice: "请核对当前运行环境配置。" };
            const tone = item.status === "ok" ? "ok" : item.status === "warn" ? "warn" : "err";
            const statusSvg = tone === "ok"
              ? '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>'
              : tone === "warn"
                ? '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="12" y1="8" x2="12" y2="12.5"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>'
                : '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>';
            return `
              <div class="health-list-row ${tone}">
                <div class="health-row-main">
                  <span class="health-status-ico ${tone}" aria-hidden="true">${statusSvg}</span>
                  <strong class="health-row-title">${esc(meta.title)}</strong>
                  <span class="health-row-msg">${esc(item.message)}</span>
                  <span class="badge ${tone}">${HEALTH_LABELS[item.status]}</span>
                </div>
                ${item.status !== "ok" ? `
                  <div class="health-fix">
                    <div>${esc(meta.advice)}</div>
                    ${item.invalid_projects?.length ? `<div class="mono">失效项目：${esc(item.invalid_projects.join(", "))}</div>` : ""}
                    ${meta.command ? `<div class="health-cmd-row"><code class="mono">${esc(meta.command)}</code><button type="button" class="btn sm" data-action="copy-health-command" data-check-id="${esc(item.check_id)}">复制命令</button></div>` : ""}
                  </div>
                ` : ""}
              </div>
            `;
          }).join("")}
        </div>
      ` : '<div class="muted">点击右上角「一键体检」即可检查当前环境是否就绪。</div>'}
    </div>
  `;
}

function renderStorageCardInSettings(s: DashboardState, busy: boolean): string {
  const storage = s.storage;
  if (!storage) return "";
  const taskLimit = s.settings.max_retained_tasks;
  const backupLimit = s.settings.max_retained_backups;
  return `
    <div class="card">
      <div class="card-header">
        <span class="card-title">本地沙盒副本与备份占用</span>
        <strong class="mono">总占用 ${fmtBytes(storage.total_bytes)}</strong>
      </div>
      <dl class="storage-metrics">
        <div><dt>任务沙盒</dt><dd>${fmtBytes(storage.tasks_bytes)}</dd><dd class="muted">${storage.task_sandbox_count} 个 · ${storage.reclaimable_sandbox_count} 个可回收</dd></div>
        <div><dt>回退备份</dt><dd>${fmtBytes(storage.backups_bytes)}</dd><dd class="muted">${storage.backup_count} 份</dd></div>
        <div><dt>日志</dt><dd>${fmtBytes(storage.logs_bytes)}</dd></div>
      </dl>
      <div class="safety-bar">
        <div class="muted">当前保留策略：任务副本 ${taskLimit ? `${taskLimit} 个` : "不限"} · 回退备份 ${backupLimit ? `${backupLimit} 份` : "不限"}</div>
        <div class="actions-row" style="margin-top:0">
          <button type="button" class="btn safety-btn" data-action="cleanup-applied" ${busy ? "disabled" : ""}>清理已回写副本</button>
          <button type="button" class="btn safety-btn" data-action="cleanup-policy" ${busy ? "disabled" : ""}>按策略瘦身</button>
        </div>
      </div>
    </div>
  `;
}

function retentionOptions(options: CustomSelectOpt[], current: number, unit: string): CustomSelectOpt[] {
  const value = String(current);
  return options.some((item) => item.value === value) ? options : [...options, { value, label: `${current} ${unit}（自定义）` }];
}

export function renderSettingsTab(s: DashboardState, ui: UiRenderContext): string {
  const st = s.settings;
  const models = s.available_models || [];
  const draft = ui.settingsDraft;
  const gitMap = s.analytics?.git_state ?? {};
  const q = ui.settingsSearch.trim().toLowerCase();
  const showSub = (tab: SettingsSubTab, keywords: string) =>
    q ? keywords.toLowerCase().includes(q) || true : ui.settingsSubTab === tab;
  const secMatch = (keywords: string) => !q || keywords.toLowerCase().includes(q);

  const projCards = s.projects.map((p) => {
    const isQ = s.quarantined_project_ids.includes(p.project_id);
    const gi = gitMap[p.project_id];
    const checksList = Object.entries(p.checks).map(([id, c]) => `<span class="badge mono">${esc(id)}: ${esc(c.argv.join(" "))}</span>`).join(" ");
    return `
      <div class="card proj-card ${isQ ? "proj-quarantined" : !p.root_exists ? "proj-missing" : ""}" style="margin-bottom:8px;background:var(--cb-bg)">
        <div class="card-header">
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <strong class="mono">${esc(p.project_id)}</strong>
            ${p.root_exists ? '<span class="badge ok">文件夹存在</span>' : '<span class="badge err">找不到文件夹</span>'}
            ${gi?.is_git ? (gi.hazards.length ? `<span class="badge warn" data-tip="${esc(gi.warning)}">Git异常</span>` : `<span class="badge mono">${esc(gi.branch || "git")}</span>`) : ""}
            ${isQ ? '<span class="badge warn">安全锁定中</span>' : ""}
          </div>
          <div class="actions-row" style="margin-top:0">
            ${isQ ? `<button class="btn" data-action="clear-q" data-pid="${esc(p.project_id)}" ${ui.busy ? "disabled" : ""}>解除锁定</button>` : ""}
            <button class="btn" data-action="open-proj-backups" data-pid="${esc(p.project_id)}" ${ui.busy ? "disabled" : ""}>恢复点历史</button>
            <button class="btn" data-action="edit-proj" data-pid="${esc(p.project_id)}" ${ui.busy ? "disabled" : ""}>修改</button>
            <button class="btn danger" data-action="del-proj" data-pid="${esc(p.project_id)}" ${ui.busy ? "disabled" : ""}>移除</button>
          </div>
        </div>
        <div class="muted">文件夹位置：<span class="mono">${esc(p.root_dir)}</span><button type="button" class="copy-inline-btn" data-action="copy-text" data-copy="${esc(p.root_dir)}">复制</button></div>
        <div class="muted" style="margin-top:4px">必跑检查：${p.required_checks.length ? esc(p.required_checks.join(", ")) : "无（只让 Codex 自己跑）"}</div>
        <div style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap">${checksList || '<span class="muted">暂未设置自动检查命令</span>'}</div>
      </div>
    `;
  }).join("");

  const maxEffortOpts: CustomSelectOpt[] = [
    { value: "", label: "不设限（按需任意档位）" },
    { value: "low", label: "最高限制为 low（省额模式）" },
    { value: "medium", label: "最高限制为 medium" },
    { value: "high", label: "最高限制为 high" },
    { value: "xhigh", label: "最高限制为 xhigh" },
  ];

  const qList = s.quarantines.length > 0
    ? s.quarantines.map((item) => `
        <div class="banner warning" style="margin-bottom:8px">
          <span>项目 <strong class="mono">${esc(item.project_id)}</strong> 因「${esc(item.reason)}」处于安全锁定（任务 ${esc(item.job_id)}，${fmtDateTime(item.created_at)}）</span>
          <button class="btn primary" data-action="clear-q" data-pid="${esc(item.project_id)}" ${ui.busy ? "disabled" : ""}>确认安全并解锁</button>
        </div>
      `).join("")
    : '<div class="badge ok">所有已注册项目均处于正常解锁状态，可随时派发任务</div>';

  const activeCustomModel = draft.model_select === "__custom__";

  const workspaceHtml = showSub("workspace", "工作区 项目 文件夹 自动跟随 git 分支 恢复点") && secMatch("工作区项目文件夹自动跟随") ? `
    <div class="card">
      <div class="card-header">
        <span class="card-title">工作文件夹设置（默认直接使用当前对话文件夹）</span>
        <button class="btn" data-action="new-proj" ${ui.busy ? "disabled" : ""}>+ 选择其他文件夹</button>
      </div>
      <div class="switch-row" style="margin-bottom:12px">
        <div>
          <div style="font-weight:600;font-size:12.5px">默认使用当前 Antigravity 对话打开的文件夹</div>
          <div class="field-help" style="margin-top:2px">开启后无需任何手动登记，对话里选哪个目录，当前主控模型就会直接在隔离副本中调度 Codex。</div>
        </div>
        <button type="button" class="switch ${draft.auto_use_active_workspace ? "on" : ""}" data-action="toggle-auto-ws" aria-pressed="${draft.auto_use_active_workspace ? "true" : "false"}" ${ui.busy ? "disabled" : ""}>
          <span class="switch-thumb"></span>
        </button>
      </div>
      <div class="section-desc" style="margin-top:0">配置文件：<span class="mono">${esc(s.config_path)}</span></div>
      ${ui.editingProject ? renderProjectEditor(ui.editingProject, models, st.codex_model, st.max_reasoning_effort || "", ui.busy, ui.openSelectId, gitMap[ui.editingProject.project_id]) : ""}
      ${projCards || '<div class="muted">当前还没有自定义额外文件夹，对话时首次派发会自动接入当前工作区。</div>'}
    </div>
  ` : "";

  const engineHtml = showSub("engine", "引擎 模型 思考深度 场景 精简启动 超时 卡死 等待") && secMatch("引擎模型思考深度场景精简启动超时") ? `
    <div class="card">
      <div class="card-header">
        <span class="card-title">Codex 写代码引擎与策略控制</span>
        <div class="actions-row" style="margin-top:0">
          ${st.codex_exists ? '<span class="badge ok">codex.exe 已就绪</span>' : '<span class="badge err">找不到 codex.exe</span>'}
        </div>
      </div>
      <div class="scenario-cards" role="group" aria-label="快速场景预设">
        <button type="button" class="scenario-card ${draft.reasoning_effort === "medium" && draft.ignore_user_config && draft.default_job_timeout_seconds === "300" ? "active" : ""}" data-action="apply-scenario" data-scenario="daily_fast" ${ui.busy ? "disabled" : ""}>
          <span class="scenario-card-title">
            <span class="scenario-ico fast" aria-hidden="true"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2.5L4.5 13.5H12L11 21.5L19.5 10.5H12L13 2.5Z" fill="currentColor" fill-opacity="0.18"/></svg></span>
            <span>日常极速</span>
            <span class="badge ok">推荐</span>
          </span>
          <span class="scenario-card-sub">均衡速度与推理（medium + 精简启动）</span>
        </button>
        <button type="button" class="scenario-card ${draft.reasoning_effort === "high" && draft.default_job_timeout_seconds === "600" ? "active" : ""}" data-action="apply-scenario" data-scenario="deep_refactor" ${ui.busy ? "disabled" : ""}>
          <span class="scenario-card-title">
            <span class="scenario-ico deep" aria-hidden="true"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="6.5" y="6.5" width="11" height="11" rx="2.5" fill="currentColor" fill-opacity="0.16"/><polygon points="12,9 14.8,12 12,15 9.2,12" fill="currentColor" fill-opacity="0.82" stroke="none"/><path d="M9.5 3.5V6.5M14.5 3.5V6.5M9.5 17.5V20.5M14.5 17.5V20.5M3.5 9.5H6.5M3.5 14.5H6.5M17.5 9.5H20.5M17.5 14.5H20.5"/></svg></span>
            <span>深度攻坚</span>
          </span>
          <span class="scenario-card-sub">高深度推理（high + 600s 超时 + 64K 摘要）</span>
        </button>
        <button type="button" class="scenario-card ${draft.reasoning_effort === "low" && draft.ignore_user_config ? "active" : ""}" data-action="apply-scenario" data-scenario="budget_lite" ${ui.busy ? "disabled" : ""}>
          <span class="scenario-card-title">
            <span class="scenario-ico lite" aria-hidden="true"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M19.5 4.5C13 4.5 6.8 8.2 5.2 15.8C5 16.8 5.2 17.8 5.8 18.4C7.2 18.8 9.2 18.6 11.4 17.7C16.6 15.5 19.5 10.6 19.5 4.5Z" fill="currentColor" fill-opacity="0.16"/><path d="M4.5 19.5L14.5 9.5"/></svg></span>
            <span>省额轻改</span>
          </span>
          <span class="scenario-card-sub">轻量极简档（low + 精简启动）</span>
        </button>
      </div>
      <div class="eng-sections">
        <div class="eng-group">
          <div class="eng-group-head">
            <span class="eng-group-title">模型与推理策略</span>
          </div>
          <div class="eng-grid-3">
            <div class="field">
              <label for="s-model-select">默认写代码模型</label>
              ${renderCustomSelect(
                "s-model-select",
                buildModelSelectOptions(models, {
                  inheritLabel: "跟随 Codex 默认模型",
                  fallbackModel: st.codex_model,
                  includeCustom: true,
                  currentValue: draft.model_select,
                }),
                draft.model_select,
                { full: true, openId: ui.openSelectId, disabled: ui.busy }
              )}
              <div class="field-help">全局默认执行的 Codex 模型，各项目可单独覆盖。</div>
            </div>
            <div class="field">
              <label for="s-effort-select">默认思考深度</label>
              ${renderCustomSelect(
                "s-effort-select",
                buildEffortSelectOptions(models, activeCustomModel ? draft.model_custom : draft.model_select, draft.reasoning_effort, {
                  fallbackModel: st.codex_model,
                  effortCap: draft.max_reasoning_effort,
                }),
                draft.reasoning_effort,
                { full: true, openId: ui.openSelectId, disabled: ui.busy }
              )}
              <div class="field-help">档位越高推理越深入，耗时与额度消耗也更高。</div>
            </div>
            <div class="field">
              <label for="s-max-effort">思考深度上限保护</label>
              ${renderCustomSelect("s-max-effort", maxEffortOpts, draft.max_reasoning_effort, { full: true, openId: ui.openSelectId, disabled: ui.busy })}
              <div class="field-help">限制单次调用最高推理档位，防止意外高耗。</div>
            </div>
          </div>
          ${activeCustomModel ? `
            <div class="field full" style="margin-top:10px">
              <label for="s-model-custom">自定义模型名称</label>
              <input id="s-model-custom" type="text" class="mono" value="${esc(draft.model_custom)}" placeholder="例如 gpt-6.2-sol" />
            </div>
          ` : ""}
        </div>

        <div class="eng-group">
          <div class="eng-group-head">
            <span class="eng-group-title">超时与防卡死保护</span>
          </div>
          <div class="eng-grid-2">
            <div class="field">
              <label for="s-timeout">单轮最长允许运行时间</label>
              <div class="input-unit-wrap">
                <input id="s-timeout" type="number" min="10" value="${draft.default_job_timeout_seconds}" />
                <span class="input-unit">秒</span>
              </div>
              <div class="field-help">到达上限后自动中止并保留沙盒现场，不损坏原文件。</div>
            </div>
            <div class="field">
              <label for="s-idle-timeout">连续无输出卡死判定</label>
              <div class="input-unit-wrap">
                <input id="s-idle-timeout" type="number" min="0" step="1" value="${esc(draft.idle_timeout_seconds)}" />
                <span class="input-unit">秒</span>
              </div>
              <div class="field-help">结合本地 rollout 日志活性综合判断，避免误杀长思考（0 为关闭）。</div>
            </div>
          </div>
        </div>

        <div class="eng-group">
          <div class="eng-group-head">
            <span class="eng-group-title">执行策略开关</span>
          </div>
          <div class="switch-group">
            <div class="switch-group-row">
              <div>
                <div class="switch-title">允许单次任务覆盖全局默认模型</div>
                <div class="field-help" style="margin-top:2px">关闭后，所有主对话 submit 请求强制使用本页锁定的默认模型，防止模型飘移或高价消耗。</div>
              </div>
              <button type="button" class="switch ${draft.allow_model_override ? "on" : ""}" data-action="toggle-allow-override" aria-pressed="${draft.allow_model_override}" ${ui.busy ? "disabled" : ""}>
                <span class="switch-thumb"></span>
              </button>
            </div>
            <div class="switch-group-row">
              <div>
                <div class="switch-title">开启精简启动模式 <span class="badge ok">推荐</span></div>
                <div class="field-help" style="margin-top:2px">跳过桌面重型扩展，只加载纯粹的工程代码能力，不影响已登录 ChatGPT 账号，显著省额提速。</div>
              </div>
              <button type="button" class="switch ${draft.ignore_user_config ? "on" : ""}" data-action="toggle-ignore-cfg" aria-pressed="${draft.ignore_user_config}" ${ui.busy ? "disabled" : ""}>
                <span class="switch-thumb"></span>
              </button>
            </div>
          </div>
        </div>
      </div>
      <details class="adv-disclosure" data-expand-key="settings:advanced">
        <summary>展开底层高级参数（原地等待窗口 / 摘要字节上限 / codex.exe 路径）</summary>
        <div class="form-grid">
          <div class="field"><label>派发后原地等待时间（秒）</label><input id="s-def-wait" type="number" min="0" max="55" value="${draft.default_wait_seconds}" /></div>
          <div class="field"><label>最长原地等待上限（秒）</label><input id="s-max-wait" type="number" min="5" max="55" value="${draft.max_wait_seconds}" /></div>
          <div class="field"><label>传回主对话摘要上限（字节）</label><input id="s-max-bytes" type="number" min="4096" value="${draft.max_result_bytes}" /></div>
          <div class="field full"><label>官方 Codex 程序路径</label><input id="s-codex-exe" type="text" class="mono" value="${esc(draft.codex_exe)}" /></div>
        </div>
      </details>
      <div class="actions-row"><button class="btn primary" data-action="save-settings" ${ui.busy ? "disabled" : ""}>保存引擎与策略设置并生效</button></div>
    </div>
  ` : "";

  const safetyHtml = showSub("safety", "安全 隔离锁 磁盘 清理 备份 导入 导出 保留") && secMatch("安全隔离锁磁盘清理备份导入导出保留") ? `
    <div class="card">
      <div class="card-header">
        <span class="card-title">项目安全锁与隔离保护状态</span>
        ${s.quarantines.length > 0
          ? `<span class="badge warn">${s.quarantines.length} 项安全锁定</span>`
          : '<span class="badge ok">全部已解锁 · 可随时派发</span>'}
      </div>
      <div class="section-desc"${s.quarantines.length === 0 ? ' style="margin-bottom:0"' : ""}>若发生异常中断且无法确认子进程是否退出，Bridge 会自动锁定项目防止并发损坏源文件；确认进程已退出后可一键解锁。</div>
      ${s.quarantines.length > 0 ? qList : ""}
    </div>
    ${renderStorageCardInSettings(s, ui.busy)}
    <div class="card">
      <div class="card-header">
        <span class="card-title">自动保留策略 &amp; 便携配置导入导出</span>
      </div>
      <div class="eng-sections" style="margin-bottom:0">
        <div class="eng-group">
          <div class="eng-group-head">
            <span class="eng-group-title">自动保留策略</span>
            <button type="button" class="btn primary safety-btn" data-action="save-settings" ${ui.busy ? "disabled" : ""}>保存保留策略</button>
          </div>
          <div class="eng-grid-2">
            <div class="field"><label>保留任务副本上限</label>${renderCustomSelect("s-retained-tasks", retentionOptions(RETENTION_TASK_OPTIONS, draft.max_retained_tasks, "个"), String(draft.max_retained_tasks), { full: true, openId: ui.openSelectId })}</div>
            <div class="field"><label>保留回退备份上限</label>${renderCustomSelect("s-retained-backups", retentionOptions(RETENTION_BACKUP_OPTIONS, draft.max_retained_backups, "份"), String(draft.max_retained_backups), { full: true, openId: ui.openSelectId })}</div>
          </div>
        </div>

        <div class="eng-group">
          <div class="eng-group-head">
            <span class="eng-group-title">便携配置导入导出（自动脱敏本机路径与凭据）</span>
          </div>
          <div class="switch-group">
            <div class="safety-io-row">
              <div>
                <div class="switch-title">导出跨设备配置 JSON</div>
                <div class="field-help" style="margin-top:2px">不包含本机项目路径或登录凭据，可安全复制或恢复模型与策略参数。</div>
              </div>
              <button type="button" class="btn safety-btn" data-action="export-portable-cfg" ${ui.busy ? "disabled" : ""}>导出并复制</button>
            </div>
            <div class="safety-io-row column">
              <div class="safety-row-head">
                <div>
                  <label for="s-import-cfg-json">导入便携配置 JSON 并覆盖策略</label>
                  <div class="field-help" style="margin-top:2px">粘贴导出的 JSON 配置后点击验证导入，将自动安全跳过本机路径字段。</div>
                </div>
                <button type="button" class="btn safety-btn" data-action="import-portable-cfg" ${ui.busy ? "disabled" : ""}>验证并导入</button>
              </div>
              <textarea id="s-import-cfg-json" class="safety-textarea" rows="3" placeholder='粘贴由「导出并复制」生成的配置 JSON…'>${esc(ui.configImportText)}</textarea>
            </div>
          </div>
        </div>
      </div>
    </div>
  ` : "";

  const healthHtml = showSub("health", "体检 体验 声音 动效 快捷键") && secMatch("体检体验声音动效快捷键") ? `
    ${renderHealthCard(ui.healthReport, ui.busy)}
    <div class="card">
      <div class="card-header">
        <span class="card-title">感官体验与快捷键</span>
        <button type="button" class="btn" data-action="open-shortcuts">查看全部快捷键 (?)</button>
      </div>
      <div class="form-grid">
        <div class="field full">
          <div class="switch-row">
            <div>
              <label id="s-sound-label">任务提示音与交互微音效</label>
              <div class="field-help">点击开关立即自动保存并生效。</div>
            </div>
            <div style="display:flex;align-items:center;gap:8px">
              <button type="button" class="btn" data-action="test-sound">试听提示音</button>
              <button type="button" class="switch ${draft.sound_enabled ? "on" : ""}" data-action="toggle-sound" aria-labelledby="s-sound-label" aria-pressed="${draft.sound_enabled}" ${ui.busy ? "disabled" : ""}>
                <span class="switch-thumb"></span>
              </button>
            </div>
          </div>
        </div>
        <div class="field full">
          <div class="switch-row">
            <div>
              <label id="s-motion-label">界面动态交互效果（切页过渡 / 卡片微倾 / 磁吸按键）</label>
              <div class="field-help">点击开关立即自动保存并持久化到本地配置文件。</div>
            </div>
            <button type="button" class="switch ${!isMotionPaused() && draft.motion_enabled ? "on" : ""}" data-action="toggle-motion" aria-labelledby="s-motion-label" aria-pressed="${!isMotionPaused() ? "true" : "false"}" ${ui.busy ? "disabled" : ""}>
              <span class="switch-thumb"></span>
            </button>
          </div>
        </div>
      </div>
    </div>
  ` : "";

  return `
    <div class="settings-top-bar">
      <div class="mini-pills" role="tablist" aria-label="设置分区">
        <button type="button" class="mini-pill ${ui.settingsSubTab === "workspace" ? "active" : ""}" data-action="settings-subtab" data-subtab="workspace">工作区与项目 (${s.projects.length})</button>
        <button type="button" class="mini-pill ${ui.settingsSubTab === "engine" ? "active" : ""}" data-action="settings-subtab" data-subtab="engine">引擎与策略</button>
        <button type="button" class="mini-pill ${ui.settingsSubTab === "safety" ? "active" : ""}" data-action="settings-subtab" data-subtab="safety">安全与维护${s.quarantines.length ? ` (${s.quarantines.length})` : ""}</button>
        <button type="button" class="mini-pill ${ui.settingsSubTab === "health" ? "active" : ""}" data-action="settings-subtab" data-subtab="health">体检与体验</button>
      </div>
      <div class="ev-search-wrap" style="min-width:210px">
        <input id="s-search" type="search" value="${esc(ui.settingsSearch)}" placeholder="过滤设置项…" aria-label="过滤设置项" />
      </div>
    </div>
    ${workspaceHtml}
    ${engineHtml}
    ${safetyHtml}
    ${healthHtml}
    <div id="unsaved-bar" class="unsaved-bar" ${ui.settingsDirty ? "" : "hidden"}>
      <span><strong>设置区有未保存修改</strong>（点击右侧按钮立即热生效）</span>
      <div class="actions-row" style="margin-top:0">
        <button type="button" class="btn" data-action="discard-settings" ${ui.busy ? "disabled" : ""}>放弃修改</button>
        <button type="button" class="btn primary" data-action="save-settings" ${ui.busy ? "disabled" : ""}>立即生效</button>
      </div>
    </div>
  `;
}
