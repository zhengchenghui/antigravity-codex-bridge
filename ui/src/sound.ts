type AudioCtxCtor = typeof AudioContext;

let audioCtx: AudioContext | null = null;
let soundEnabled = true;
let audioUnlocked = false;
let lastHoverTickAt = 0;
let lastClickAt = 0;

function getAudioContext(): AudioContext | null {
  try {
    const win = window as Window & { webkitAudioContext?: AudioCtxCtor };
    const Ctor = win.AudioContext || win.webkitAudioContext;
    if (!Ctor) return null;
    if (!audioCtx || audioCtx.state === "closed") {
      audioCtx = new Ctor();
    }
    if (audioCtx.state === "suspended") {
      void audioCtx.resume().catch(() => undefined);
    }
    if (audioCtx.state === "running") {
      audioUnlocked = true;
    }
    return audioCtx;
  } catch {
    return null;
  }
}

export function setSoundEnabled(enabled: boolean): void {
  soundEnabled = Boolean(enabled);
}

export function isSoundEnabled(): boolean {
  return soundEnabled;
}

export function unlockAudio(): void {
  audioUnlocked = true;
  void getAudioContext();
}

function playSequence(
  notes: Array<{
    freq: number;
    endFreq?: number;
    delay: number;
    duration: number;
    type?: OscillatorType;
    peakGain?: number;
  }>,
  force = false
): void {
  if (!soundEnabled && !force) return;
  const ctx = getAudioContext();
  if (!ctx) return;
  try {
    const startBase = ctx.currentTime + 0.01;
    for (const note of notes) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      const t0 = startBase + note.delay;
      const t1 = t0 + note.duration;
      const peak = note.peakGain ?? 0.052;
      osc.type = note.type ?? "sine";
      osc.frequency.setValueAtTime(note.freq, t0);
      if (note.endFreq && note.endFreq > 0) {
        osc.frequency.exponentialRampToValueAtTime(note.endFreq, t1);
      }
      gain.gain.setValueAtTime(0.0001, t0);
      gain.gain.exponentialRampToValueAtTime(peak, t0 + Math.min(0.016, note.duration * 0.25));
      gain.gain.exponentialRampToValueAtTime(0.0001, t1);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(t0);
      osc.stop(t1 + 0.02);
    }
  } catch {
    // Ignore audio errors in sandboxed iframes without Web Audio support.
  }
}

export function playHoverTick(): void {
  if (!soundEnabled || !audioUnlocked) return;
  const now = performance.now();
  if (now - lastHoverTickAt < 60) return;
  lastHoverTickAt = now;
  const ctx = getAudioContext();
  if (!ctx || ctx.state !== "running") return;
  try {
    const t0 = ctx.currentTime + 0.004;
    const t1 = t0 + 0.034;
    const osc = ctx.createOscillator();
    const filter = ctx.createBiquadFilter();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(2300, t0);
    osc.frequency.exponentialRampToValueAtTime(880, t1);
    filter.type = "highpass";
    filter.frequency.setValueAtTime(1100, t0);
    gain.gain.setValueAtTime(0.0001, t0);
    gain.gain.exponentialRampToValueAtTime(0.012, t0 + 0.006);
    gain.gain.exponentialRampToValueAtTime(0.0001, t1);
    osc.connect(filter);
    filter.connect(gain);
    gain.connect(ctx.destination);
    osc.start(t0);
    osc.stop(t1 + 0.01);
  } catch {
    // Ignore audio errors.
  }
}

export function playTactileClick(accent = false): void {
  if (!soundEnabled) return;
  const now = performance.now();
  if (now - lastClickAt < 35) return;
  lastClickAt = now;
  audioUnlocked = true;
  const ctx = getAudioContext();
  if (!ctx) return;
  try {
    const t0 = ctx.currentTime + 0.003;
    const t1 = t0 + 0.05;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "triangle";
    osc.frequency.setValueAtTime(155, t0);
    osc.frequency.exponentialRampToValueAtTime(38, t1);
    gain.gain.setValueAtTime(0.0001, t0);
    gain.gain.exponentialRampToValueAtTime(accent ? 0.048 : 0.032, t0 + 0.006);
    gain.gain.exponentialRampToValueAtTime(0.0001, t1);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(t0);
    osc.stop(t1 + 0.012);
  } catch {
    // Ignore audio errors.
  }
}

export function playTabGlide(tabIndex: number): void {
  if (!soundEnabled) return;
  audioUnlocked = true;
  const ctx = getAudioContext();
  if (!ctx) return;
  try {
    const notes = [440, 493.88, 554.37, 659.25];
    const safeIdx = ((Math.trunc(tabIndex) % notes.length) + notes.length) % notes.length;
    const freq = notes[safeIdx];
    const t0 = ctx.currentTime + 0.004;
    const t1 = t0 + 0.075;
    const osc = ctx.createOscillator();
    const filter = ctx.createBiquadFilter();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(freq, t0);
    osc.frequency.exponentialRampToValueAtTime(freq * 1.06, t1);
    filter.type = "lowpass";
    filter.frequency.setValueAtTime(1650, t0);
    gain.gain.setValueAtTime(0.0001, t0);
    gain.gain.exponentialRampToValueAtTime(0.024, t0 + 0.012);
    gain.gain.exponentialRampToValueAtTime(0.0001, t1);
    osc.connect(filter);
    filter.connect(gain);
    gain.connect(ctx.destination);
    osc.start(t0);
    osc.stop(t1 + 0.015);
  } catch {
    // Ignore audio errors.
  }
}

export function playDispatchPulse(): void {
  playSequence([
    { freq: 261.63, endFreq: 523.25, delay: 0.0, duration: 0.14, type: "sine", peakGain: 0.038 },
    { freq: 392.0, endFreq: 783.99, delay: 0.045, duration: 0.125, type: "triangle", peakGain: 0.032 },
  ]);
}

export function playSuccessChime(force = false): void {
  playSequence(
    [
      { freq: 523.25, delay: 0.0, duration: 0.14, type: "triangle" },
      { freq: 659.25, delay: 0.09, duration: 0.16, type: "triangle" },
      { freq: 783.99, delay: 0.19, duration: 0.24, type: "sine" },
    ],
    force
  );
}

export function playErrorChime(force = false): void {
  playSequence(
    [
      { freq: 349.23, delay: 0.0, duration: 0.16, type: "triangle" },
      { freq: 261.63, delay: 0.14, duration: 0.24, type: "sine" },
    ],
    force
  );
}
