import { fmtMoney, fmtTokens, fmtUsd } from "./utils";

let motionPaused = false;
const reducedMotionMedia =
  typeof window !== "undefined" && typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-reduced-motion: reduce)")
    : null;
const coarsePointerMedia =
  typeof window !== "undefined" && typeof window.matchMedia === "function"
    ? window.matchMedia("(pointer: coarse)")
    : null;

export function isMotionPaused(): boolean {
  return motionPaused;
}

export function isMotionEffectivelyDisabled(): boolean {
  return motionPaused || Boolean(reducedMotionMedia?.matches);
}

function syncMotionDataset(): void {
  if (typeof document === "undefined") return;
  document.documentElement.dataset.motion = isMotionEffectivelyDisabled() ? "paused" : "active";
  document.documentElement.dataset.pageHidden = document.hidden ? "true" : "false";
}

export function setMotionPaused(paused: boolean): boolean {
  motionPaused = Boolean(paused);
  syncMotionDataset();
  return motionPaused;
}

function clampNum(v: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, v));
}

export function setBridgeActivity(activeCount: number): void {
  if (typeof document === "undefined") return;
  document.documentElement.dataset.bridgeLive = activeCount > 0 ? "true" : "false";
}

export function triggerSynapticPulse(_kind: "dispatch" | "ok" | "err"): void {
  // Intentionally no-op: keep native transparent background free of flashes.
}

export function toggleMotionPaused(): boolean {
  return setMotionPaused(!motionPaused);
}

let navResizeObserver: ResizeObserver | null = null;

export function syncNavIndicator(navEl?: HTMLElement | null): void {
  const nav = navEl ?? document.querySelector<HTMLElement>(".nav");
  if (!nav) return;
  const active = nav.querySelector<HTMLElement>(".nav-tab.active");
  const pill = nav.querySelector<HTMLElement>(".cb-nav-pill");
  if (!active || !pill) return;
  pill.style.width = `${active.offsetWidth}px`;
  pill.style.transform = `translate3d(${active.offsetLeft}px, 0, 0)`;
  pill.style.opacity = "1";

  if (typeof ResizeObserver === "function" && !navResizeObserver) {
    navResizeObserver = new ResizeObserver(() => {
      const liveNav = document.querySelector<HTMLElement>(".nav");
      const liveAct = liveNav?.querySelector<HTMLElement>(".nav-tab.active");
      const livePill = liveNav?.querySelector<HTMLElement>(".cb-nav-pill");
      if (liveAct && livePill) {
        livePill.style.width = `${liveAct.offsetWidth}px`;
        livePill.style.transform = `translate3d(${liveAct.offsetLeft}px, 0, 0)`;
      }
    });
    navResizeObserver.observe(nav);
  } else if (navResizeObserver && !nav.dataset.roAttached) {
    nav.dataset.roAttached = "1";
    navResizeObserver.observe(nav);
  }
}

// =========================================================================
// 1. RAF-Coalesced Spotlight, 3D Micro-Tilt & Magnetic Spring LERP
// =========================================================================
const CARD_SELECTOR = ".kpi-card, .quota-tile, .scenario-card, .card, .quick-strip, .quota-advisor";
const TILT_SELECTOR = ".kpi-card, .quota-tile, .scenario-card";
const MAG_SELECTOR = ".btn.primary:not(:disabled), .live-pill:not(:disabled)";

interface MagSpring {
  x: number;
  y: number;
  tx: number;
  ty: number;
  hovered: boolean;
}

function clearCardStyles(el: HTMLElement): void {
  el.style.setProperty("--spot-alpha", "0");
  el.style.removeProperty("--rx");
  el.style.removeProperty("--ry");
}

function initTactilePhysics(): void {
  let hoveredCard: HTMLElement | null = null;
  let hoveredCardRect: DOMRect | null = null;
  let lastPtrX = 0;
  let lastPtrY = 0;
  let cardRafId = 0;

  let hoveredMag: HTMLElement | null = null;
  let hoveredMagRect: DOMRect | null = null;
  const magStates = new Map<HTMLElement, MagSpring>();
  let magRafId = 0;

  const invalidateRects = () => {
    hoveredCardRect = null;
    hoveredMagRect = null;
  };
  window.addEventListener("scroll", invalidateRects, { passive: true });
  window.addEventListener("resize", invalidateRects, { passive: true });

  const flushCardFrame = () => {
    cardRafId = 0;
    if (!hoveredCard || !hoveredCard.isConnected || isMotionEffectivelyDisabled() || coarsePointerMedia?.matches) {
      if (hoveredCard) {
        clearCardStyles(hoveredCard);
        hoveredCard = null;
        hoveredCardRect = null;
      }
      return;
    }
    if (!hoveredCardRect) hoveredCardRect = hoveredCard.getBoundingClientRect();
    const r = hoveredCardRect;
    if (r.width <= 0 || r.height <= 0) return;

    const x = lastPtrX - r.left;
    const y = lastPtrY - r.top;
    hoveredCard.style.setProperty("--mx", `${x.toFixed(1)}px`);
    hoveredCard.style.setProperty("--my", `${y.toFixed(1)}px`);
    hoveredCard.style.setProperty("--spot-alpha", "1");

    if (hoveredCard.matches(TILT_SELECTOR)) {
      const nx = clampNum(x / r.width - 0.5, -0.5, 0.5);
      const ny = clampNum(y / r.height - 0.5, -0.5, 0.5);
      hoveredCard.style.setProperty("--rx", `${(-ny * 2.4).toFixed(2)}deg`);
      hoveredCard.style.setProperty("--ry", `${(nx * 2.4).toFixed(2)}deg`);
    }
  };

  const tickMagnetic = () => {
    magRafId = 0;
    const disabled = isMotionEffectivelyDisabled() || Boolean(coarsePointerMedia?.matches);
    for (const [el, st] of magStates) {
      if (!el.isConnected || disabled) {
        if (el.isConnected) {
          el.style.removeProperty("--mag-x");
          el.style.removeProperty("--mag-y");
        }
        magStates.delete(el);
        continue;
      }
      const factor = st.hovered ? 0.22 : 0.12;
      st.x += (st.tx - st.x) * factor;
      st.y += (st.ty - st.y) * factor;
      if (!st.hovered && Math.abs(st.x) < 0.05 && Math.abs(st.y) < 0.05) {
        el.style.setProperty("--mag-x", "0px");
        el.style.setProperty("--mag-y", "0px");
        magStates.delete(el);
        continue;
      }
      el.style.setProperty("--mag-x", `${st.x.toFixed(2)}px`);
      el.style.setProperty("--mag-y", `${st.y.toFixed(2)}px`);
    }
    if (magStates.size > 0) {
      magRafId = requestAnimationFrame(tickMagnetic);
    }
  };

  const wakeMagnetic = () => {
    if (!magRafId && magStates.size > 0) {
      magRafId = requestAnimationFrame(tickMagnetic);
    }
  };

  document.addEventListener("pointerover", (ev) => {
    if (coarsePointerMedia?.matches || isMotionEffectivelyDisabled()) return;
    const raw = ev.target as HTMLElement | null;

    const card = raw?.closest<HTMLElement>(CARD_SELECTOR) ?? null;
    if (card !== hoveredCard) {
      if (hoveredCard) clearCardStyles(hoveredCard);
      hoveredCard = card;
      hoveredCardRect = card ? card.getBoundingClientRect() : null;
      if (card) {
        lastPtrX = ev.clientX;
        lastPtrY = ev.clientY;
        if (!cardRafId) cardRafId = requestAnimationFrame(flushCardFrame);
      }
    }

    const mag = raw?.closest<HTMLElement>(MAG_SELECTOR) ?? null;
    if (mag !== hoveredMag) {
      if (hoveredMag) {
        const prev = magStates.get(hoveredMag);
        if (prev) {
          prev.hovered = false;
          prev.tx = 0;
          prev.ty = 0;
        }
      }
      hoveredMag = mag;
      hoveredMagRect = mag ? mag.getBoundingClientRect() : null;
      if (mag) {
        const st = magStates.get(mag) ?? { x: 0, y: 0, tx: 0, ty: 0, hovered: true };
        st.hovered = true;
        magStates.set(mag, st);
        wakeMagnetic();
      }
    }
  }, { passive: true });

  document.addEventListener("pointermove", (ev) => {
    if (coarsePointerMedia?.matches || isMotionEffectivelyDisabled()) return;
    lastPtrX = ev.clientX;
    lastPtrY = ev.clientY;
    if (hoveredCard && !cardRafId) {
      cardRafId = requestAnimationFrame(flushCardFrame);
    }
    if (hoveredMag) {
      if (!hoveredMag.isConnected) {
        hoveredMag = null;
        hoveredMagRect = null;
        return;
      }
      if (!hoveredMagRect) hoveredMagRect = hoveredMag.getBoundingClientRect();
      const r = hoveredMagRect;
      const st = magStates.get(hoveredMag);
      if (st && r.width > 0 && r.height > 0) {
        st.tx = clampNum((ev.clientX - (r.left + r.width / 2)) * 0.22, -4.5, 4.5);
        st.ty = clampNum((ev.clientY - (r.top + r.height / 2)) * 0.22, -4.5, 4.5);
        wakeMagnetic();
      }
    }
  }, { passive: true });

  document.addEventListener("pointerout", (ev) => {
    const raw = ev.target as HTMLElement | null;
    const rel = ev.relatedTarget as HTMLElement | null;

    const fromCard = raw?.closest<HTMLElement>(CARD_SELECTOR) ?? null;
    if (fromCard && fromCard === hoveredCard && rel?.closest<HTMLElement>(CARD_SELECTOR) !== fromCard) {
      clearCardStyles(fromCard);
      hoveredCard = null;
      hoveredCardRect = null;
    }

    const fromMag = raw?.closest<HTMLElement>(MAG_SELECTOR) ?? null;
    if (fromMag && fromMag === hoveredMag && rel?.closest<HTMLElement>(MAG_SELECTOR) !== fromMag) {
      const st = magStates.get(fromMag);
      if (st) {
        st.hovered = false;
        st.tx = 0;
        st.ty = 0;
      }
      hoveredMag = null;
      hoveredMagRect = null;
      wakeMagnetic();
    }
  }, { passive: true });

  // Delegated interactive donut + legend synchronization
  document.addEventListener("pointerover", (ev) => {
    const raw = ev.target as HTMLElement | null;
    const legend = raw?.closest<HTMLElement>("[data-donut-idx]");
    if (legend) {
      const wrap = legend.closest<HTMLElement>(".donut-wrap");
      if (wrap) wrap.dataset.activeSlice = legend.dataset.donutIdx ?? "";
      return;
    }
    const seg = raw?.closest<HTMLElement>("[data-slice-idx]");
    if (seg) {
      const wrap = seg.closest<HTMLElement>(".donut-wrap");
      if (wrap) wrap.dataset.activeSlice = seg.dataset.sliceIdx ?? "";
    }
  }, { passive: true });

  document.addEventListener("pointerout", (ev) => {
    const raw = ev.target as HTMLElement | null;
    const active = raw?.closest<HTMLElement>("[data-donut-idx], [data-slice-idx]");
    if (!active) return;
    const rel = ev.relatedTarget as HTMLElement | null;
    if (rel?.closest<HTMLElement>("[data-donut-idx], [data-slice-idx]") === active) return;
    const wrap = active.closest<HTMLElement>(".donut-wrap");
    if (wrap && !rel?.closest<HTMLElement>("[data-donut-idx], [data-slice-idx]")) {
      delete wrap.dataset.activeSlice;
    }
  }, { passive: true });
}

// =========================================================================
// 2. Directional View Transitions API Orchestrator
// =========================================================================
export function runDirectionalTabTransition(
  direction: "forward" | "backward",
  updateDom: () => void,
  afterFocus?: () => void
): void {
  const doc = document as Document & {
    startViewTransition?: (
      cbOrOpts: (() => void) | { update: () => void; types?: string[] }
    ) => { finished: Promise<void> };
  };
  const hasOverlay = Boolean(document.querySelector(".modal-backdrop, dialog[open]"));
  if (isMotionEffectivelyDisabled() || typeof doc.startViewTransition !== "function" || hasOverlay) {
    updateDom();
    afterFocus?.();
    return;
  }

  document.documentElement.dataset.vtDir = direction;
  let transition: { finished: Promise<void> } | null = null;
  try {
    transition = doc.startViewTransition({ update: updateDom, types: [direction] });
  } catch {
    try {
      transition = doc.startViewTransition(updateDom);
    } catch {
      delete document.documentElement.dataset.vtDir;
      updateDom();
      afterFocus?.();
      return;
    }
  }

  transition.finished.finally(() => {
    delete document.documentElement.dataset.vtDir;
    afterFocus?.();
  });
}

// =========================================================================
// 3. Kinetic Telemetry Numeral Interpolator
// =========================================================================
interface CounterTween {
  el: HTMLElement;
  from: number;
  to: number;
  fmt: string;
  prefix: string;
  finalText: string;
}

const counterMemory = new Map<string, number>();
let counterRafId = 0;

function formatCounterValue(val: number, fmt: string, prefix: string, currency = "USD", fxRate = 7.25): string {
  if (fmt === "tokens") return fmtTokens(Math.round(Math.max(0, val)));
  if (fmt === "usd" || fmt === "money") return fmtMoney(Math.max(0, val), currency, fxRate);
  if (fmt === "pct1") return `${prefix}${clampNum(val, 0, 100).toFixed(1)}%`;
  return String(Math.round(Math.max(0, val)));
}

export function animateTelemetryCounters(root: HTMLElement): void {
  if (counterRafId) {
    cancelAnimationFrame(counterRafId);
    counterRafId = 0;
  }

  const jobs: Array<CounterTween & { currency: string; fxRate: number }> = [];
  for (const el of root.querySelectorAll<HTMLElement>("[data-count-key]")) {
    const key = el.dataset.countKey;
    const target = Number(el.dataset.countVal ?? NaN);
    if (!key || !Number.isFinite(target)) continue;

    const prev = counterMemory.get(key);
    counterMemory.set(key, target);

    if (isMotionEffectivelyDisabled()) continue;
    if (prev !== undefined && Math.abs(prev - target) <= 0.001) continue;

    const from = prev === undefined ? 0 : prev;
    if (Math.abs(from - target) <= 0.001) continue;

    const fmt = el.dataset.countFmt ?? "int";
    const prefix = el.dataset.countPrefix ?? "";
    const currency = el.dataset.countCurrency ?? "USD";
    const fxRate = Number(el.dataset.countFx ?? 7.25) || 7.25;
    const finalText = el.dataset.countFinal || formatCounterValue(target, fmt, prefix, currency, fxRate);
    el.textContent = formatCounterValue(from, fmt, prefix, currency, fxRate);
    jobs.push({ el, from, to: target, fmt, prefix, finalText, currency, fxRate });
  }

  if (jobs.length === 0) return;

  const durationMs = 480;
  const start = performance.now();

  const step = (now: number) => {
    counterRafId = 0;
    const progress = clampNum((now - start) / durationMs, 0, 1);
    const eased = progress >= 1 ? 1 : 1 - Math.pow(2, -10 * progress);

    for (const job of jobs) {
      if (!job.el.isConnected) continue;
      if (progress >= 1) {
        job.el.textContent = job.finalText;
      } else {
        const cur = job.from + (job.to - job.from) * eased;
        job.el.textContent = formatCounterValue(cur, job.fmt, job.prefix, job.currency, job.fxRate);
      }
    }

    if (progress < 1) {
      counterRafId = requestAnimationFrame(step);
    }
  };

  counterRafId = requestAnimationFrame(step);
}

// =========================================================================
// 4. Public Boot Entrypoint
// =========================================================================
let initialized = false;

export function initKineticEngine(): void {
  if (initialized) return;
  initialized = true;
  syncMotionDataset();
  if (reducedMotionMedia?.addEventListener) {
    reducedMotionMedia.addEventListener("change", syncMotionDataset);
  }
  document.addEventListener("visibilitychange", syncMotionDataset);
  const updateScrolled = () => {
    const bar = document.querySelector<HTMLElement>(".topbar");
    if (bar) {
      bar.dataset.scrolled = (window.scrollY || document.documentElement.scrollTop || 0) > 6 ? "true" : "false";
    }
  };
  window.addEventListener("scroll", updateScrolled, { passive: true });
  initTactilePhysics();
}
