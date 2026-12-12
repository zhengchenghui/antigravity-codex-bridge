import type { DiffEntry } from "./types";
import { esc, highlightWordDiffPair, renderDiffHtml } from "./utils";

export type DiffViewMode = "unified" | "split";

interface DiffLine {
  kind: "ctx" | "add" | "del" | "meta";
  oldNo: number | null;
  newNo: number | null;
  text: string;
}

interface ParsedHunk {
  header: string;
  lines: DiffLine[];
}

export interface DiffViewerRenderOptions {
  entries: DiffEntry[];
  selectedPaths: Set<string>;
  reviewedPaths?: Set<string>;
  activePath: string | null;
  viewMode: DiffViewMode;
  filterText?: string;
  softWrap?: boolean;
  fullscreen?: boolean;
  canApply: boolean;
  canRollback: boolean;
  busy: boolean;
  copyFallbackPreview?: string;
}

const HUNK_RE = /^@@\s+-(\d+)(?:,\d+)?\s+\+(\d+)(?:,\d+)?\s+@@(.*)$/;

export function parseUnifiedDiff(diffText: string): ParsedHunk[] {
  if (!diffText.trim()) return [];
  const rawLines = diffText.split(/\r?\n/);
  const hunks: ParsedHunk[] = [];
  let current: ParsedHunk | null = null;
  let oldLn = 1;
  let newLn = 1;

  for (const raw of rawLines) {
    if (raw.startsWith("diff --git ") || raw.startsWith("--- ") || raw.startsWith("+++ ") || raw.startsWith("index ")) {
      continue;
    }
    const match = HUNK_RE.exec(raw);
    if (match) {
      oldLn = Number(match[1]);
      newLn = Number(match[2]);
      current = { header: raw, lines: [] };
      hunks.push(current);
      continue;
    }
    if (!current) {
      current = { header: "@@ -1 +1 @@", lines: [] };
      hunks.push(current);
    }
    if (raw.startsWith("+")) {
      current.lines.push({ kind: "add", oldNo: null, newNo: newLn++, text: raw.slice(1) });
    } else if (raw.startsWith("-")) {
      current.lines.push({ kind: "del", oldNo: oldLn++, newNo: null, text: raw.slice(1) });
    } else if (raw.startsWith("\\")) {
      current.lines.push({ kind: "meta", oldNo: null, newNo: null, text: raw });
    } else {
      const content = raw.startsWith(" ") ? raw.slice(1) : raw;
      current.lines.push({ kind: "ctx", oldNo: oldLn++, newNo: newLn++, text: content });
    }
  }
  return hunks.filter((h) => h.lines.length > 0 || h.header !== "@@ -1 +1 @@");
}

function renderUnifiedTable(hunks: ParsedHunk[], wrap: boolean): string {
  const rows: string[] = [];
  for (const hunk of hunks) {
    rows.push(
      `<tr class="diff-hunk-row"><td class="diff-ln"></td><td class="diff-ln"></td><td class="diff-sig"></td><td class="diff-code diff-hunk">${esc(hunk.header)}</td></tr>`
    );
    const lines = hunk.lines;
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (line.kind !== "del") {
        const cls = line.kind === "add" ? "diff-row-add" : line.kind === "meta" ? "diff-row-meta" : "";
        const sig = line.kind === "add" ? "+" : line.kind === "meta" ? "\\" : " ";
        rows.push(
          `<tr class="${cls}">
            <td class="diff-ln">${line.oldNo ?? ""}</td>
            <td class="diff-ln">${line.newNo ?? ""}</td>
            <td class="diff-sig">${sig}</td>
            <td class="diff-code">${esc(line.text || " ")}</td>
          </tr>`
        );
        i += 1;
        continue;
      }

      const dels: DiffLine[] = [];
      const adds: DiffLine[] = [];
      while (i < lines.length && lines[i].kind === "del") dels.push(lines[i++]);
      while (i < lines.length && lines[i].kind === "add") adds.push(lines[i++]);

      const pairs = Math.min(dels.length, adds.length);
      const delHtmls: string[] = [];
      const addHtmls: string[] = [];
      for (let k = 0; k < dels.length; k++) {
        if (k < pairs) {
          const [dh, ah] = highlightWordDiffPair(dels[k].text, adds[k].text);
          delHtmls.push(dh);
          addHtmls.push(ah);
        } else {
          delHtmls.push(esc(dels[k].text || " "));
        }
      }
      for (let k = pairs; k < adds.length; k++) {
        addHtmls.push(esc(adds[k].text || " "));
      }

      dels.forEach((d, idx) => {
        rows.push(
          `<tr class="diff-row-del">
            <td class="diff-ln">${d.oldNo ?? ""}</td>
            <td class="diff-ln"></td>
            <td class="diff-sig">-</td>
            <td class="diff-code">${delHtmls[idx]}</td>
          </tr>`
        );
      });
      adds.forEach((a, idx) => {
        rows.push(
          `<tr class="diff-row-add">
            <td class="diff-ln"></td>
            <td class="diff-ln">${a.newNo ?? ""}</td>
            <td class="diff-sig">+</td>
            <td class="diff-code">${addHtmls[idx]}</td>
          </tr>`
        );
      });
    }
  }
  return `<div class="diff-table-wrap${wrap ? " diff-wrap" : ""}"><table class="diff-table diff-unified"><tbody>${rows.join("")}</tbody></table></div>`;
}

function renderSplitTable(hunks: ParsedHunk[], wrap: boolean): string {
  const rows: string[] = [];
  for (const hunk of hunks) {
    rows.push(
      `<tr class="diff-hunk-row"><td class="diff-ln"></td><td class="diff-code diff-hunk" colspan="3">${esc(hunk.header)}</td></tr>`
    );
    const lines = hunk.lines;
    let i = 0;
    while (i < lines.length) {
      const cur = lines[i];
      if (cur.kind === "ctx" || cur.kind === "meta") {
        rows.push(
          `<tr class="${cur.kind === "meta" ? "diff-row-meta" : ""}">
            <td class="diff-ln">${cur.oldNo ?? ""}</td>
            <td class="diff-code">${esc(cur.text || " ")}</td>
            <td class="diff-ln">${cur.newNo ?? ""}</td>
            <td class="diff-code">${esc(cur.text || " ")}</td>
          </tr>`
        );
        i += 1;
        continue;
      }

      const dels: DiffLine[] = [];
      const adds: DiffLine[] = [];
      while (i < lines.length && lines[i].kind === "del") {
        dels.push(lines[i]);
        i += 1;
      }
      while (i < lines.length && lines[i].kind === "add") {
        adds.push(lines[i]);
        i += 1;
      }
      const pairCount = Math.max(dels.length, adds.length);
      for (let k = 0; k < pairCount; k++) {
        const d = dels[k];
        const a = adds[k];
        let delCode = d ? esc(d.text || " ") : "";
        let addCode = a ? esc(a.text || " ") : "";
        if (d && a) {
          [delCode, addCode] = highlightWordDiffPair(d.text, a.text);
        }
        rows.push(
          `<tr>
            <td class="diff-ln ${d ? "diff-cell-del" : "diff-cell-empty"}">${d?.oldNo ?? ""}</td>
            <td class="diff-code ${d ? "diff-cell-del" : "diff-cell-empty"}">${delCode}</td>
            <td class="diff-ln ${a ? "diff-cell-add" : "diff-cell-empty"}">${a?.newNo ?? ""}</td>
            <td class="diff-code ${a ? "diff-cell-add" : "diff-cell-empty"}">${addCode}</td>
          </tr>`
        );
      }
    }
  }
  return `<div class="diff-table-wrap${wrap ? " diff-wrap" : ""}"><table class="diff-table diff-split"><tbody>${rows.join("")}</tbody></table></div>`;
}

function changeBadge(entry: DiffEntry): string {
  if (entry.change_type === "added") return '<span class="diff-tag add" title="新增文件">A</span>';
  if (entry.change_type === "deleted") return '<span class="diff-tag del" title="删除文件">D</span>';
  return '<span class="diff-tag mod" title="修改文件">M</span>';
}

function splitRelPath(relPath: string): { base: string; dir: string } {
  const norm = relPath.replaceAll("\\", "/");
  const idx = norm.lastIndexOf("/");
  if (idx <= 0) return { base: norm, dir: "" };
  return { base: norm.slice(idx + 1), dir: norm.slice(0, idx) };
}

export function renderDiffViewer(opts: DiffViewerRenderOptions): string {
  const {
    entries,
    selectedPaths,
    reviewedPaths,
    activePath,
    viewMode,
    filterText = "",
    softWrap = false,
    fullscreen = false,
    canApply,
    canRollback,
    busy,
    copyFallbackPreview,
  } = opts;
  if (!entries.length) {
    return `<div class="diff-box">${renderDiffHtml(copyFallbackPreview || "")}</div>`;
  }

  const q = filterText.trim().toLowerCase();
  const visibleEntries = q
    ? entries.filter((e) => e.rel_path.toLowerCase().includes(q))
    : entries;
  const active =
    visibleEntries.find((e) => e.rel_path === activePath) ??
    entries.find((e) => e.rel_path === activePath) ??
    visibleEntries[0] ??
    entries[0];
  const selectedCount = entries.filter((e) => selectedPaths.has(e.rel_path)).length;
  const hasOutOfScope = entries.some((e) => !e.in_scope);
  const hunks = active.is_binary ? [] : parseUnifiedDiff(active.diff || "");

  const filesHtml = visibleEntries.length
    ? visibleEntries
        .map((entry) => {
          const checked = selectedPaths.has(entry.rel_path);
          const reviewed = Boolean(reviewedPaths?.has(entry.rel_path));
          const isAct = entry.rel_path === active.rel_path;
          const { base, dir } = splitRelPath(entry.rel_path);
          return `
            <div class="diff-file-item${isAct ? " active" : ""}">
              <label class="diff-file-chk" title="勾选后可单独回写或回退此文件">
                <input type="checkbox" data-diff-check="${esc(entry.rel_path)}" ${checked ? "checked" : ""} ${busy ? "disabled" : ""} />
              </label>
              <button type="button" class="diff-file-btn" data-action="diff-pick-file" data-path="${esc(entry.rel_path)}" title="${esc(entry.rel_path)}">
                ${changeBadge(entry)}
                <span class="diff-file-path">
                  <span class="diff-file-name mono">${esc(base)}</span>
                  ${dir ? `<span class="diff-file-dir mono">${esc(dir)}</span>` : ""}
                </span>
                <span class="diff-file-meta">
                  ${reviewed ? '<span class="diff-rev" title="已阅">✓</span>' : ""}
                  ${!entry.in_scope ? '<span class="badge warn">越界</span>' : ""}
                  ${entry.is_binary ? '<span class="badge">二进制</span>' : `<span class="diff-stat">+${entry.additions} -${entry.deletions}</span>`}
                </span>
              </button>
            </div>
          `;
        })
        .join("")
    : '<div class="muted" style="padding:14px;text-align:center">没有匹配筛选词的改动文件</div>';

  let codeBody = "";
  if (active.is_binary) {
    codeBody = '<div class="diff-empty-state">二进制文件暂不支持逐行文本对比（可直接在左侧勾选并执行局部回写或回退）。</div>';
  } else if (!active.diff || hunks.length === 0) {
    codeBody = active.diff
      ? `<div class="diff-box">${renderDiffHtml(active.diff)}</div>`
      : '<div class="diff-empty-state">该文件无可显示的文本差异（可能是新增空文件、删除空文件或仅权限变更）。</div>';
  } else {
    codeBody = viewMode === "split" ? renderSplitTable(hunks, softWrap) : renderUnifiedTable(hunks, softWrap);
  }

  const showBar = canApply || canRollback;
  const partialHint = selectedCount > 0 && selectedCount < entries.length;

  return `
    <div class="diff-viewer${fullscreen ? " diff-fullscreen" : ""}">
      <div class="diff-sidebar">
        <div class="diff-sidebar-head">
          <span>改动 (${selectedCount}/${entries.length})</span>
          <span class="diff-sidebar-actions">
            ${hasOutOfScope ? `<button type="button" class="link-btn" data-action="diff-select-inscope" ${busy ? "disabled" : ""}>仅选范围内</button>` : ""}
            <button type="button" class="link-btn" data-action="diff-select-all" ${busy ? "disabled" : ""}>全选</button>
            <button type="button" class="link-btn" data-action="diff-select-none" ${busy ? "disabled" : ""}>清空</button>
          </span>
        </div>
        <div class="diff-filter-box">
          <input id="diff-file-filter" type="search" value="${esc(filterText)}" placeholder="过滤文件名…" autocomplete="off" />
        </div>
        <div class="diff-file-list">${filesHtml}</div>
      </div>

      <div class="diff-pane">
        <div class="diff-pane-head">
          <div class="diff-pane-title">
            <span class="mono">${esc(active.rel_path)}</span>
            <span class="diff-stat">+${active.additions} / -${active.deletions}</span>
            ${!active.in_scope ? '<span class="badge warn">超出任务范围</span>' : ""}
          </div>
          <div class="diff-pane-tools">
            <div class="mini-pills" role="group" aria-label="差异显示模式">
              <button type="button" class="mini-pill ${viewMode === "unified" ? "active" : ""}" data-diff-mode="unified">统一</button>
              <button type="button" class="mini-pill ${viewMode === "split" ? "active" : ""}" data-diff-mode="split">并排</button>
            </div>
            <button type="button" class="mini-pill ${softWrap ? "active" : ""}" data-action="diff-toggle-wrap" data-tip="切换代码自动折行">${softWrap ? "已换行" : "自动换行"}</button>
            <button type="button" class="mini-pill ${fullscreen ? "active" : ""}" data-action="diff-toggle-fullscreen" data-tip="全屏对比 (快捷键 F)">${fullscreen ? "退出全屏" : "全屏"}</button>
            <button type="button" class="btn" data-action="diff-continue-file" data-path="${esc(active.rel_path)}" ${busy ? "disabled" : ""} data-tip="带此文件路径发起续轮修复">针对此文件续轮</button>
            <button type="button" class="btn" data-action="copy-entry-diff" data-path="${esc(active.rel_path)}" ${!active.diff ? "disabled" : ""}>复制 Diff</button>
            <button type="button" class="btn" data-action="open-in-editor" data-uri="${esc(active.source_uri || "")}" data-path="${esc(active.rel_path)}">在编辑器中打开</button>
          </div>
        </div>
        ${codeBody}
        ${active.truncated ? '<div class="muted" style="margin-top:6px">该文件 Diff 或汇总预览已达单次展示上限，部分尾部内容已省略。</div>' : ""}
      </div>
    </div>
    ${
      showBar
        ? `<div class="diff-action-bar">
             <div class="muted">
               ${
                 partialHint
                   ? `已勾选 ${selectedCount} 个文件，仅对勾选文件生效（局部操作）。`
                   : selectedCount === entries.length
                   ? `已全选 ${entries.length} 个改动文件。`
                   : "请先在左侧勾选至少 1 个文件。"
               }
             </div>
             <div class="actions-row" style="margin-top:0">
               ${
                 canApply
                   ? `<button type="button" class="btn primary" data-action="apply-selected" ${busy || selectedCount === 0 ? "disabled" : ""}>安全回写已选 (${selectedCount}/${entries.length})</button>`
                   : ""
               }
               ${
                 canRollback
                   ? `<button type="button" class="btn danger" data-action="rollback-selected" ${busy || selectedCount === 0 ? "disabled" : ""}>回退已选 (${selectedCount}/${entries.length})</button>`
                   : ""
               }
             </div>
           </div>`
        : ""
    }
  `;
}
