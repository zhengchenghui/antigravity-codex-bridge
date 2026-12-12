import type { AvailableModel, CustomSelectOpt, EventItem, JobProgress } from "./types";

export function esc(str: unknown): string {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

export function parseArgsJson(result: any): any {
  if (result?.structuredContent && typeof result.structuredContent === "object") {
    return result.structuredContent;
  }
  const text = result?.content?.[0]?.text;
  if (typeof text === "string") {
    try {
      return JSON.parse(text);
    } catch {
      return { ok: false, error_message: text };
    }
  }
  return result ?? { ok: false, error_message: "未知响应格式" };
}

const EFFORT_OPTIONS: Array<{ value: string; label: string; desc: string }> = [
  { value: "default", label: "跟随模型默认", desc: "使用当前模型本身推荐的推理深度" },
  { value: "low", label: "快速简略 (low)", desc: "适合小改动或改文案，响应最快" },
  { value: "medium", label: "速度与质量均衡 (medium)", desc: "日常开发最推荐，稳且较快" },
  { value: "high", label: "深度思考 (high)", desc: "适合复杂重构或排查隐蔽 Bug" },
  { value: "xhigh", label: "加深推理 (xhigh)", desc: "更严谨但耗时与额度消耗增加" },
  { value: "max", label: "最高深度 (max)", desc: "硬核疑难问题适用，等待时间较长" },
  { value: "ultra", label: "极限推理 (ultra)", desc: "仅极端复杂架构场景使用" },
];

export const RETENTION_TASK_OPTIONS: CustomSelectOpt[] = [
  { value: "0", label: "不限" },
  { value: "10", label: "10 个" },
  { value: "15", label: "15 个" },
  { value: "30", label: "30 个" },
  { value: "50", label: "50 个" },
];

export const RETENTION_BACKUP_OPTIONS: CustomSelectOpt[] = [
  { value: "0", label: "不限" },
  { value: "10", label: "10 份" },
  { value: "20", label: "20 份" },
  { value: "30", label: "30 份" },
  { value: "60", label: "60 份" },
];

export function effortOptions(model?: AvailableModel, current?: string): CustomSelectOpt[] {
  const values = model?.efforts?.length ? ["default", ...model.efforts] : EFFORT_OPTIONS.map(({ value }) => value);
  if (current) values.push(current);
  return Array.from(new Set(values), (value) => {
    const option = EFFORT_OPTIONS.find((item) => item.value === value);
    return { value, label: option?.label ?? value, sub: option?.desc };
  });
}

export function isActiveJob(status: string): boolean {
  return !["completed", "failed", "timed_out", "cancelled"].includes(status);
}

export function fmtElapsed(job: JobProgress, now = Date.now()): string {
  const start = Date.parse(job.started_at ?? "");
  if (isActiveJob(job.status)) {
    const seconds = Number.isFinite(start) ? Math.max(0, Math.floor((now - start) / 1000)) : 0;
    return `${seconds}s`;
  }
  return job.elapsed_seconds == null ? "—" : `${job.elapsed_seconds}s`;
}

export function livePhaseText(job: JobProgress): string {
  return job.phase_detail || job.phase || (isActiveJob(job.status) ? "等待进度更新" : "—");
}

export function fmtBytes(bytes: number): string {
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const unit = Math.min(Math.floor(Math.log2(Math.max(1, bytes)) / 10), units.length - 1);
  return `${(bytes / 1024 ** unit).toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
}

export async function copyTextSafe(value: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch {
    // An embedded host may deny clipboard access.
  }
  const focused = document.activeElement;
  const field = document.createElement("textarea");
  field.value = value;
  field.readOnly = true;
  field.style.cssText = "position:fixed;left:-9999px;top:0";
  (focused?.closest("dialog[open]") ?? document.body).append(field);
  try {
    field.select();
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    field.remove();
    if (focused instanceof HTMLElement) focused.focus({ preventScroll: true });
  }
}

export function renderCustomSelectMenu(
  id: string,
  options: CustomSelectOpt[],
  selectedValue: string
): string {
  return `<div class="csel-menu" role="listbox">
         ${options
           .map((o) => {
             const sel = o.value === selectedValue;
             return `
               <button type="button" class="csel-option${sel ? " selected" : ""}" data-csel-pick="${esc(id)}" data-csel-val="${esc(o.value)}">
                 <span class="csel-opt-main">
                   <span>${esc(o.label)}</span>
                   ${o.sub ? `<span class="csel-opt-sub">${esc(o.sub)}</span>` : ""}
                 </span>
                 ${
                   sel
                     ? `<svg class="csel-check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>`
                     : ""
                 }
               </button>
             `;
           })
           .join("")}
       </div>`;
}

export function renderCustomSelect(
  id: string,
  options: CustomSelectOpt[],
  selectedValue: string,
  opts: { pill?: boolean; full?: boolean; openId?: string | null; disabled?: boolean } = {}
): string {
  const isOpen = !opts.disabled && opts.openId === id;
  const current = options.find((o) => o.value === selectedValue) || options[0] || { value: "", label: "" };
  const wrapCls = `csel${opts.full ? " full" : ""}`;
  const trigCls = `csel-trigger${opts.pill ? " pill" : ""}${isOpen ? " open" : ""}`;
  const disAttr = opts.disabled ? " disabled" : "";
  const menuHtml = isOpen ? renderCustomSelectMenu(id, options, selectedValue) : "";

  return `
    <div class="${wrapCls}">
      <button type="button" id="${esc(id)}" class="${trigCls}" data-csel-toggle="${esc(id)}" aria-expanded="${isOpen ? "true" : "false"}"${disAttr}>
        <span class="csel-trigger-label">${esc(current.label)}</span>
        <svg class="csel-chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
      </button>
      ${menuHtml}
    </div>
  `;
}

export function fmtTokens(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "0";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(Math.round(n));
}

export function fmtUsd(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "$0.00";
  if (n < 0.01) return `$${n.toFixed(4)}`;
  return `$${n.toFixed(2)}`;
}

export function fmtMoney(usd: number, currency = "USD", fxRate = 7.25): string {
  const cur = String(currency || "USD").toUpperCase();
  if (cur === "CNY") {
    const cny = (Number.isFinite(usd) ? usd : 0) * (Number.isFinite(fxRate) && fxRate > 0 ? fxRate : 7.25);
    if (!Number.isFinite(cny) || cny <= 0) return "¥0.00";
    if (cny < 0.01) return `¥${cny.toFixed(4)}`;
    return `¥${cny.toFixed(2)}`;
  }
  return fmtUsd(usd);
}

export function fmtDurationShort(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return "—";
  const s = Math.round(seconds);
  if (s < 60) return `${s}秒`;
  if (s < 3600) {
    const m = Math.floor(s / 60);
    const rem = s % 60;
    return rem > 0 ? `${m}分${rem}秒` : `${m}分钟`;
  }
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h >= 24) {
    const d = Math.floor(h / 24);
    const rh = h % 24;
    return rh > 0 ? `${d}天${rh}小时` : `${d}天`;
  }
  return m > 0 ? `${h}小时${m}分` : `${h}小时`;
}

export function highlightWordDiffPair(delLine: string, addLine: string): [string, string] {
  const tokenize = (s: string) => s.match(/([A-Za-z0-9_]+|\s+|[^\sA-Za-z0-9_]+)/g) ?? [];
  const a = tokenize(delLine || "");
  const b = tokenize(addLine || "");
  if (!a.length || !b.length || a.length > 90 || b.length > 90) {
    return [esc(delLine || " "), esc(addLine || " ")];
  }
  const n = a.length;
  const m = b.length;
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? 1 + dp[i + 1][j + 1] : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const outDel: string[] = [];
  const outAdd: string[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      outDel.push(esc(a[i]));
      outAdd.push(esc(b[j]));
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      outDel.push(`<mark class="diff-word-del">${esc(a[i])}</mark>`);
      i++;
    } else {
      outAdd.push(`<mark class="diff-word-add">${esc(b[j])}</mark>`);
      j++;
    }
  }
  while (i < n) outDel.push(`<mark class="diff-word-del">${esc(a[i++])}</mark>`);
  while (j < m) outAdd.push(`<mark class="diff-word-add">${esc(b[j++])}</mark>`);
  return [outDel.join("") || " ", outAdd.join("") || " "];
}

export function positionFloatingMenu(trigger: HTMLElement, menu: HTMLElement): void {
  menu.classList.remove("flip-up", "align-right");
  const trigRect = trigger.getBoundingClientRect();
  const menuW = menu.offsetWidth || 220;
  const menuH = Math.min(menu.scrollHeight || 240, 280);
  const vh = window.innerHeight || document.documentElement.clientHeight;
  const vw = window.innerWidth || document.documentElement.clientWidth;
  if (trigRect.bottom + menuH + 10 > vh && trigRect.top - menuH - 10 > 0) {
    menu.classList.add("flip-up");
  }
  if (trigRect.left + menuW + 10 > vw && trigRect.right - menuW > 8) {
    menu.classList.add("align-right");
  }
}

export function buildModelSelectOptions(
  models: AvailableModel[],
  opts: {
    inheritLabel?: string;
    fallbackModel?: string;
    includeCustom?: boolean;
    currentValue?: string;
  } = {}
): CustomSelectOpt[] {
  const out: CustomSelectOpt[] = [];
  if (opts.inheritLabel) {
    out.push({
      value: "",
      label: opts.inheritLabel,
      sub: opts.fallbackModel ? `当前指向 ${opts.fallbackModel}` : "自动沿用默认配置",
    });
  }
  for (const m of models) {
    const hasTitle = Boolean(m.display_name && m.display_name !== m.slug);
    out.push({
      value: m.slug,
      label: hasTitle ? `${m.display_name} (${m.slug})` : m.slug,
      sub: m.description || undefined,
    });
  }
  if (opts.includeCustom) {
    out.push({
      value: "__custom__",
      label: "手动输入其他模型…",
      sub: "填写未在列表中的自定义模型 ID",
    });
  }
  const cur = (opts.currentValue ?? "").trim();
  if (cur && cur !== "__custom__" && !out.some((o) => o.value === cur)) {
    out.push({
      value: cur,
      label: `${cur}（当前指定）`,
      sub: "当前已配置的模型标识",
    });
  }
  return out;
}

export function buildEffortSelectOptions(
  models: AvailableModel[],
  selectedModel: string,
  currentEffort: string,
  opts: {
    inheritLabel?: string;
    fallbackModel?: string;
    effortCap?: string;
  } = {}
): CustomSelectOpt[] {
  const resolvedSlug = selectedModel || opts.fallbackModel || models[0]?.slug || "";
  const activeModel = models.find((m) => m.slug === resolvedSlug);
  const capOrder: Record<string, number> = { low: 1, medium: 2, high: 3, xhigh: 4, max: 5, ultra: 6 };
  const capLv = opts.effortCap && capOrder[opts.effortCap] ? capOrder[opts.effortCap] : 99;
  const baseOpts = effortOptions(activeModel, currentEffort || undefined).map((o) => {
    const effRank = capOrder[o.value] ?? 0;
    const capped = Boolean(opts.effortCap && effRank > capLv);
    if (!capped) return o;
    const baseSub = o.sub ? `${o.sub} ` : "";
    return {
      ...o,
      sub: `${baseSub}（已受全局上限 ${opts.effortCap} 限制）`,
    };
  });
  return [
    ...(opts.inheritLabel ? [{ value: "", label: opts.inheritLabel, sub: "沿用上级默认思考深度" }] : []),
    ...baseOpts,
  ];
}

export function fmtDateShort(ms: number): string {
  const d = new Date(ms);
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${mm}/${dd}`;
}

export function fmtDateTime(isoOrEpoch: string | number | null | undefined): string {
  if (isoOrEpoch === null || isoOrEpoch === undefined || isoOrEpoch === "") return "-";
  const ms =
    typeof isoOrEpoch === "number" ? isoOrEpoch * 1000 : Date.parse(String(isoOrEpoch));
  if (!Number.isFinite(ms)) return String(isoOrEpoch);
  const d = new Date(ms);
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  return `${mm}/${dd} ${hh}:${mi}`;
}

export function fmtRelativeTime(isoOrEpoch: string | number | null | undefined): string {
  if (isoOrEpoch === null || isoOrEpoch === undefined || isoOrEpoch === "") return "-";
  const ms =
    typeof isoOrEpoch === "number" ? isoOrEpoch * 1000 : Date.parse(String(isoOrEpoch));
  if (!Number.isFinite(ms)) return String(isoOrEpoch);
  const diffSec = Math.floor((Date.now() - ms) / 1000);
  if (diffSec < 0) return fmtDateTime(isoOrEpoch);
  if (diffSec < 45) return "刚刚";
  if (diffSec < 3600) return `${Math.max(1, Math.floor(diffSec / 60))} 分钟前`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小时前`;
  const now = new Date();
  const target = new Date(ms);
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (
    target.getFullYear() === yesterday.getFullYear() &&
    target.getMonth() === yesterday.getMonth() &&
    target.getDate() === yesterday.getDate()
  ) {
    const hh = String(target.getHours()).padStart(2, "0");
    const mi = String(target.getMinutes()).padStart(2, "0");
    return `昨天 ${hh}:${mi}`;
  }
  return fmtDateTime(isoOrEpoch);
}

export function fmtCountdown(epochSec: number | null | undefined): string {
  if (!epochSec) return "";
  const diffSec = Math.round(epochSec - Date.now() / 1000);
  if (diffSec <= 0) return "已到重置点";
  const days = Math.floor(diffSec / 86400);
  const hours = Math.floor((diffSec % 86400) / 3600);
  const mins = Math.floor((diffSec % 3600) / 60);
  if (days > 0) return `${days}天${hours}小时后重置`;
  if (hours > 0) return `${hours}小时${mins}分钟后重置`;
  return `${Math.max(1, mins)}分钟后重置`;
}

export function evTotalTokens(ev: EventItem): number {
  const u = ev.usage;
  if (!u) return 0;
  return Number(u.input_tokens || 0) + Number(u.output_tokens || 0);
}

export function statusBadgeHtml(status: string): string {
  if (status === "completed") return '<span class="badge ok">已完成</span>';
  if (status === "failed") return '<span class="badge err">失败</span>';
  if (status === "timed_out") return '<span class="badge err">超时</span>';
  if (status === "cancelling") return '<span class="badge warn">取消中</span>';
  if (status === "cancelled") return '<span class="badge warn">已取消</span>';
  return `<span class="badge info">运行中 (${esc(status)})</span>`;
}

export function renderDiffHtml(diffText: string): string {
  if (!diffText) return '<span class="muted">（本轮暂无代码文本差异）</span>';
  return diffText
    .split("\n")
    .map((line) => {
      if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@")) {
        return `<div class="diff-hunk">${esc(line)}</div>`;
      }
      if (line.startsWith("+")) return `<div class="diff-add">${esc(line)}</div>`;
      if (line.startsWith("-")) return `<div class="diff-del">${esc(line)}</div>`;
      return `<div>${esc(line)}</div>`;
    })
    .join("");
}

export function splitCmdInput(raw: string): string[] {
  const trimmed = raw.trim();
  if (!trimmed) return [];
  if (trimmed.startsWith("[")) {
    const parsed = JSON.parse(trimmed);
    if (Array.isArray(parsed)) return parsed.map(String);
  }
  const out: string[] = [];
  let cur = "";
  let quote: string | null = null;
  for (let i = 0; i < trimmed.length; i++) {
    const ch = trimmed[i];
    if (quote) {
      if (ch === quote) quote = null;
      else cur += ch;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (/\s/.test(ch)) {
      if (cur) {
        out.push(cur);
        cur = "";
      }
    } else {
      cur += ch;
    }
  }
  if (cur) out.push(cur);
  return out;
}

export function readCommaList(text: string, original?: string[]): string[] {
  if (original && text === original.join(", ")) return original;
  return text.split(",").map((item) => item.trim()).filter(Boolean);
}

