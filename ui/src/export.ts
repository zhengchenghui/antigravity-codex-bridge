import type { DashboardState, EventItem, RangeFilter } from "./types";
import { copyTextSafe, evTotalTokens, fmtDateTime, fmtDurationShort, fmtMoney, fmtTokens, fmtUsd } from "./utils";

function csvCell(value: unknown): string {
  const text = value === null || value === undefined ? "" : String(value);
  if (/[",\r\n]/.test(text)) {
    return `"${text.replace(/"/g, '""')}"`;
  }
  return text;
}

export function buildWeeklyMarkdownReport(
  s: DashboardState,
  rangeLabel: string,
  events: EventItem[],
  rangeFilter: RangeFilter = "7d"
): string {
  const cur = "USD";
  const fx = 7.25;
  const totalReq = events.length;
  const okReq = events.filter((e) => e.status === "completed").length;
  const failReq = events.filter((e) => e.status === "failed" || e.status === "timed_out").length;
  const cancelReq = events.filter((e) => e.status === "cancelled").length;

  let sumIn = 0;
  let sumCached = 0;
  let sumOut = 0;
  let sumCost = 0;
  let sumSaved = 0;

  const modelAgg = new Map<string, { reqs: number; ok: number; tokens: number; cached: number; inTok: number; cost: number }>();
  const projAgg = new Map<string, { reqs: number; tokens: number; cost: number }>();

  for (const ev of events) {
    const u = ev.usage;
    const inTok = Number(u?.input_tokens || 0);
    const cachedTok = Number(u?.cached_input_tokens || 0);
    const outTok = Number(u?.output_tokens || 0);
    const cost = Number(ev.cost_usd || 0);
    const saved = Number(ev.saved_usd || 0);

    sumIn += inTok;
    sumCached += cachedTok;
    sumOut += outTok;
    sumCost += cost;
    sumSaved += saved;

    const model = ev.model_used || "codex-default";
    const m = modelAgg.get(model) ?? { reqs: 0, ok: 0, tokens: 0, cached: 0, inTok: 0, cost: 0 };
    m.reqs += 1;
    if (ev.status === "completed") m.ok += 1;
    m.inTok += inTok;
    m.cached += cachedTok;
    m.tokens += inTok + outTok;
    m.cost += cost;
    modelAgg.set(model, m);

    const pid = ev.project_id || "unknown";
    const p = projAgg.get(pid) ?? { reqs: 0, tokens: 0, cost: 0 };
    p.reqs += 1;
    p.tokens += inTok + outTok;
    p.cost += cost;
    projAgg.set(pid, p);
  }

  const totalTokens = sumIn + sumOut;
  const cacheRate = sumIn > 0 ? `${((sumCached / sumIn) * 100).toFixed(1)}%` : "0.0%";
  const successRate = totalReq > 0 ? `${Math.round((okReq / totalReq) * 100)}%` : "-";
  const nowStr = new Date().toLocaleString("zh-CN", { hour12: false });

  const lines: string[] = [
    `# Codex Bridge 用量与协作周报（${rangeLabel}）`,
    "",
    `> 生成时间：${nowStr} · 已接入项目：${s.stats.project_count} 个 · 计价口径：${cur}`,
    "",
    "## 核心指标概览",
    `- 请求次数：${totalReq} 次（成功 ${okReq} / 失败或超时 ${failReq} / 取消 ${cancelReq}，成功率 ${successRate}）`,
    `- 累计 Token：${fmtTokens(totalTokens)}（输入 ${fmtTokens(sumIn)} / 输出 ${fmtTokens(sumOut)}）`,
    `- 缓存命中：${cacheRate}（命中 ${fmtTokens(sumCached)}，累计省额 ${fmtMoney(sumSaved, cur, fx)}）`,
    `- 等效 API 折算费用：${fmtMoney(sumCost, cur, fx)}`,
  ];

  const roi = s.analytics?.delivery_roi;
  if (roi) {
    lines.push(
      `- 交付 ROI：回写采纳率 ${roi.apply_rate_pct ?? "—"}% · 首轮自检通过率 ${roi.first_pass_verify_rate_pct ?? "—"}% · 回退率 ${roi.rollback_rate_pct}%`
    );
  }

  const snap = s.quota?.codex_snapshot;
  if (snap?.available) {
    const pEta = snap.primary?.eta_seconds != null ? `（预计触顶 ${fmtDurationShort(snap.primary.eta_seconds)}）` : "";
    lines.push(
      `- Codex 额度：5h 已用 ${snap.primary?.used_percent ?? 0}%${pEta} · 7d 已用 ${snap.secondary?.used_percent ?? 0}%`
    );
  }

  const agy = s.quota?.antigravity_snapshot;
  if (agy?.available && agy.groups.length) {
    const agyStr = agy.groups
      .map((g) => `${g.short_name}(7d 剩 ${g.secondary?.remaining_percent ?? g.primary?.remaining_percent ?? "—"}%)`)
      .join(" · ");
    lines.push(`- Antigravity 额度：${agyStr}`);
  }

  const meStats = s.analytics?.model_effort_stats ?? [];
  if (meStats.length > 0) {
    lines.push(
      "",
      "## 模型 × 思考深度性能矩阵（全量历史）",
      "| 模型 | 深度 | 次数 | 成功率 | P50 耗时 | 净吞吐 | 缓存命中 | 均价 |",
      "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"
    );
    for (const row of meStats.slice(0, 12)) {
      lines.push(
        `| ${row.model} | ${row.effort} | ${row.requests} | ${row.success_rate}% | ${row.p50_latency_s != null ? `${row.p50_latency_s}s` : "-"} | ${row.clean_tps != null ? `${row.clean_tps} tok/s` : "-"} | ${row.cache_hit_rate != null ? `${row.cache_hit_rate}%` : "-"} | ${fmtMoney(row.avg_cost_usd, cur, fx)} |`
      );
    }
  } else {
    lines.push("", "## 分模型明细", "| 模型 | 请求 | 成功率 | Token | 缓存命中 | 折算费用 |", "| --- | ---: | ---: | ---: | ---: | ---: |");
    if (modelAgg.size === 0) {
      lines.push("| - | 0 | - | 0 | - | $0.00 |");
    } else {
      for (const [model, m] of Array.from(modelAgg.entries()).sort((a, b) => b[1].tokens - a[1].tokens)) {
        const mRate = m.reqs > 0 ? `${Math.round((m.ok / m.reqs) * 100)}%` : "-";
        const mHit = m.inTok > 0 ? `${((m.cached / m.inTok) * 100).toFixed(1)}%` : "-";
        lines.push(`| ${model} | ${m.reqs} | ${mRate} | ${fmtTokens(m.tokens)} | ${mHit} | ${fmtMoney(m.cost, cur, fx)} |`);
      }
    }
  }

  if (projAgg.size > 0) {
    lines.push("", "## 分项目分布");
    for (const [pid, p] of Array.from(projAgg.entries()).sort((a, b) => b[1].tokens - a[1].tokens)) {
      lines.push(`- **${pid}**：${p.reqs} 次 · ${fmtTokens(p.tokens)} Token · ${fmtMoney(p.cost, cur, fx)}`);
    }
  }

  const agyUsage = s.analytics?.antigravity_usage;
  const agyRange = agyUsage?.available ? agyUsage.ranges?.[rangeFilter] : undefined;
  if (agyRange) {
    lines.push(
      "",
      `## Google Antigravity 本机模型用量（${rangeLabel}）`,
      `- 请求次数：${agyRange.requests} 次（成功 ${agyRange.completed} / 异常 ${agyRange.failed}）`,
      `- 累计 Token：${fmtTokens(agyRange.total_tokens)}（新输入 ${fmtTokens(agyRange.fresh_input_tokens)} / 缓存读 ${fmtTokens(agyRange.cached_input_tokens)} / 输出 ${fmtTokens(agyRange.output_tokens)}）`,
      `- 缓存命中：${agyRange.cache_hit_rate}%（已省 ${fmtMoney(agyRange.saved_usd, cur, fx)}）`,
      `- 等效 API 折算费用：${fmtMoney(agyRange.cost_usd, cur, fx)}`
    );
    if (agyRange.models.length > 0) {
      lines.push(
        "",
        "| Antigravity 模型 | 次数 | 累计 Token | 缓存命中 | 均速 | 折算费用 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |"
      );
      for (const m of agyRange.models.slice(0, 10)) {
        lines.push(
          `| ${m.display_name} | ${m.requests} | ${fmtTokens(m.total_tokens)} | ${m.cache_hit_rate}% | ${m.avg_tps != null ? `${m.avg_tps} tok/s` : "-"} | ${fmtMoney(m.cost_usd, cur, fx)} |`
        );
      }
    }
  }

  return lines.join("\n");
}

export function buildEventsCsv(events: EventItem[]): string {
  const headers = [
    "项目",
    "任务ID",
    "轮次ID",
    "第几轮",
    "运行模式",
    "状态",
    "自检状态",
    "回写状态",
    "模型",
    "思考深度",
    "耗时(秒)",
    "TTFT首字(秒)",
    "自检耗时(秒)",
    "步骤数",
    "输入Token",
    "缓存命中Token",
    "输出Token",
    "总Token",
    "缓存命中率(%)",
    "缓存异常",
    "折算费用(USD)",
    "缓存已省(USD)",
    "改动统计",
    "改动文件",
    "开始时间",
    "结束时间",
    "摘要",
    "错误码",
    "错误信息",
  ];
  const rows = [headers.map(csvCell).join(",")];
  for (const ev of events) {
    const applyState = ev.mode === "read_only"
      ? "只读分析"
      : ev.applied_at
      ? "已安全回写"
      : ev.rolled_back_at
      ? "已回退"
      : ev.workspace_exists
      ? "副本待处理"
      : "副本已清理";
    const changesStr = ev.changes_counts
      ? `+${ev.changes_counts.added} ~${ev.changes_counts.modified} -${ev.changes_counts.deleted}`
      : "";
    const timings = ev.telemetry?.phase_timings;
    rows.push(
      [
        ev.project_id,
        ev.task_id,
        ev.job_id,
        ev.round_index,
        ev.mode === "read_only" ? "read_only" : "write",
        ev.status,
        ev.verification_status ?? "",
        applyState,
        ev.model_used,
        ev.reasoning_effort,
        ev.elapsed_seconds ?? "",
        timings?.ttft_s ?? "",
        timings?.verify_s ?? "",
        ev.step_count ?? 0,
        ev.usage?.input_tokens ?? 0,
        ev.usage?.cached_input_tokens ?? 0,
        ev.usage?.output_tokens ?? 0,
        evTotalTokens(ev),
        ev.cache_hit_rate ?? "",
        ev.telemetry?.cache_miss_anomaly ? "是" : "否",
        ev.cost_usd,
        ev.saved_usd,
        changesStr,
        (ev.changed_files ?? []).join("; "),
        fmtDateTime(ev.started_at),
        fmtDateTime(ev.finished_at),
        ev.summary ?? "",
        ev.error_code ?? "",
        ev.error_message ?? "",
      ]
        .map(csvCell)
        .join(",")
    );
  }
  return `\uFEFF${rows.join("\r\n")}`;
}

export function buildTelemetryJsonBundle(s: DashboardState, events: EventItem[]): string {
  const scrubbedEvents = events.map((ev) => ({
    job_id: ev.job_id,
    task_id: ev.task_id,
    project_id: ev.project_id,
    round_index: ev.round_index,
    mode: ev.mode ?? "write",
    status: ev.status,
    verification_status: ev.verification_status,
    model_used: ev.model_used,
    reasoning_effort: ev.reasoning_effort,
    elapsed_seconds: ev.elapsed_seconds,
    step_count: ev.step_count,
    usage: ev.usage,
    cache_hit_rate: ev.cache_hit_rate,
    cost_usd: ev.cost_usd,
    saved_usd: ev.saved_usd,
    error_code: ev.error_code,
    phase_timings: ev.telemetry?.phase_timings ?? null,
    tool_mix: ev.telemetry?.tool_mix ?? null,
    cache_miss_anomaly: Boolean(ev.telemetry?.cache_miss_anomaly),
    started_at: ev.started_at,
    finished_at: ev.finished_at,
  }));
  return JSON.stringify(
    {
      schema: "ag-codex-bridge-telemetry/v2",
      exported_at: new Date().toISOString(),
      stats: s.stats,
      analytics: s.analytics
        ? {
            wow_deltas: s.analytics.wow_deltas,
            model_effort_stats: s.analytics.model_effort_stats,
            error_taxonomy: s.analytics.error_taxonomy,
            tool_mix: s.analytics.tool_mix,
            hourly_rhythm: s.analytics.hourly_rhythm,
            delivery_roi: s.analytics.delivery_roi,
            file_hotspots: s.analytics.file_hotspots,
          }
        : null,
      events: scrubbedEvents,
    },
    null,
    2
  );
}

export async function downloadTextFile(
  filename: string,
  text: string,
  mime = "text/plain;charset=utf-8"
): Promise<"download" | "clipboard" | "failed"> {
  try {
    if (typeof Blob !== "undefined" && typeof URL?.createObjectURL === "function") {
      const blob = new Blob([text], { type: mime });
      const href = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = href;
      anchor.download = filename;
      anchor.style.display = "none";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(href), 1500);
      return "download";
    }
  } catch {
    // Fall back to clipboard in constrained hosts.
  }
  const copied = await copyTextSafe(text);
  return copied ? "clipboard" : "failed";
}

export async function downloadCsvFile(
  filename: string,
  csvText: string
): Promise<"download" | "clipboard" | "failed"> {
  return downloadTextFile(filename, csvText, "text/csv;charset=utf-8");
}
