"""Assisted EQ: measure a zone at several positions, average, fit parametric EQ bands, apply them over QRC.

The analysis needs numpy only (pip install qsys-designer-mcp[measure]); playing and recording on the PC
also needs sounddevice. Everything a measurement session knows is kept in a JSON file, so a session can stop
and resume, and the EQ's values before the change are always there for eq_revert.

  1. sweep()            an exponential sine sweep and its inverse filter (Farina)
  2. response()         the room's impulse response by deconvolution, then a smoothed curve in dB
  3. average()          power average of the positions, outliers flagged rather than hidden
  4. fit()              peaking filters, one at a time where the error is largest, within the guard rails
  5. eq_values()        those filters as the Q-SYS parametric EQ's controls (frequency_N, gain_N,
                        bandwidth_N or q_factor_N, bypass_N)
"""

from __future__ import annotations

import json
import math
import os
import threading
import time

try:
    import numpy as np
except ImportError:          # the rest of the MCP works without it
    np = None

FS = 48000
F_LO, F_HI = 20.0, 20000.0
MAX_BOOST = 3.0             # dB: boosting fills holes that move with the listener; cut instead
MAX_CUT = -12.0
NARROW_BELOW = 300.0        # Hz: narrow filters only down there (room modes), wide ones above
HIGHEST = 12000.0           # Hz: nothing corrected above (the mic's position matters more than the speaker there)


def _need_numpy():
    if np is None:
        raise RuntimeError("assisted EQ needs numpy: pip install qsys-designer-mcp[measure]")


# ---- 1. the test signal --------------------------------------------------------------------------

def sweep(seconds: float = 6.0, f1: float = F_LO, f2: float = F_HI, fs: int = FS, level_db: float = -20.0):
    """(signal, inverse filter): exponential sweep at level_db dBFS peak and the filter that turns its
    recording into an impulse response."""
    _need_numpy()
    n = int(seconds * fs)
    t = np.arange(n) / fs
    k = math.log(f2 / f1)
    x = np.sin(2 * math.pi * f1 * seconds / k * (np.exp(t * k / seconds) - 1))
    fade = int(0.01 * fs)
    x[:fade] *= np.linspace(0, 1, fade)
    x[-fade:] *= np.linspace(1, 0, fade)
    inv = x[::-1] * np.exp(-t * k / seconds)            # -6 dB/octave: flattens the sweep's pink spectrum
    inv /= np.abs(np.fft.rfft(inv * 1.0, 2 * n))[int(1000 / fs * 2 * n)] * np.abs(np.fft.rfft(x, 2 * n))[int(1000 / fs * 2 * n)]
    return x * 10 ** (level_db / 20), inv * 10 ** (-level_db / 20)


# ---- 2. one position -----------------------------------------------------------------------------

def pre_window(seconds: float, f1: float = F_LO, f2: float = F_HI) -> float:
    """Seconds kept before the impulse's peak: 50 ms (an earlier direct sound when a later arrival is louder,
    and the deconvolution's own pre-ringing at the band edges), never reaching the 2nd harmonic's response,
    which sits seconds * ln 2 / ln(f2/f1) earlier."""
    return min(0.05, 0.4 * seconds * math.log(2) / math.log(f2 / f1))


def _window(ir, peak: int, pre: int, post: int):
    return ir[max(0, peak - pre):peak + post]


def impulse(recorded, inverse, pre_s: float = 0.05):
    """Impulse response from a recorded sweep (linear part, the distortion lands before it)."""
    _need_numpy()
    n = len(recorded) + len(inverse)
    nfft = 1 << (n - 1).bit_length()
    ir = np.fft.irfft(np.fft.rfft(recorded, nfft) * np.fft.rfft(inverse, nfft), nfft)
    peak = int(np.argmax(np.abs(ir)))
    return _window(ir, peak, int(pre_s * FS), int(0.5 * FS))


def bands(per_octave: int = 12, f1: float = F_LO, f2: float = F_HI) -> list[float]:
    """Log-spaced frequencies the curves are given at."""
    n = int(round(math.log2(f2 / f1) * per_octave))
    return [f1 * 2 ** (i / per_octave) for i in range(n + 1)]


def response(ir, fs: int = FS, smoothing: int = 6, freqs: list[float] | None = None, low_smoothing: int = 24) -> dict:
    """The magnitude in dB at `freqs` (default 1/24 octave), smoothed in power over 1/`smoothing` octave, and
    over 1/`low_smoothing` octave below 300 Hz so room modes keep their real width."""
    _need_numpy()
    freqs = freqs or bands(24)
    spec = np.abs(np.fft.rfft(ir, max(len(ir), fs))) ** 2
    f = np.fft.rfftfreq(max(len(ir), fs), 1 / fs)
    out = []
    for fc in freqs:
        half = 2 ** (1 / (2 * (low_smoothing if fc < NARROW_BELOW else smoothing)))
        sel = (f >= fc / half) & (f <= fc * half)
        p = spec[sel].mean() if sel.any() else spec[np.argmin(abs(f - fc))]
        out.append(10 * math.log10(max(p, 1e-20)))
    return {"freqs": [round(x, 2) for x in freqs], "db": [round(x, 2) for x in out]}


def quality(recorded, noise=None) -> dict:
    """Clipping and signal-to-noise of a recording (noise: a recording of the room in silence)."""
    _need_numpy()
    peak = float(np.max(np.abs(recorded))) if len(recorded) else 0.0
    out = {"peak_dbfs": round(20 * math.log10(max(peak, 1e-9)), 1), "clipped": peak >= 0.99}
    if noise is not None and len(noise):
        rms = lambda a: float(np.sqrt(np.mean(np.square(a))))   # noqa: E731
        out["snr_db"] = round(20 * math.log10(max(rms(recorded), 1e-12) / max(rms(noise), 1e-12)), 1)
    return out


# ---- 3. several positions -------------------------------------------------------------------------

def average(curves: list[dict], outlier_db: float = 6.0) -> dict:
    """Power average of the positions' curves (each normalized over 500 Hz-2 kHz), and the positions far from
    the others (each compared with the average of the others)."""
    _need_numpy()
    if not curves:
        raise ValueError("no measurement yet")
    freqs = curves[0]["freqs"]
    fa = np.array(freqs)
    ref_band = (fa >= 500) & (fa <= 2000)
    for c in curves:
        if len(c["db"]) != len(freqs) or not np.all(np.isfinite(c["db"])):
            raise ValueError(f"position {c.get('name')}: curve not on the common grid or not finite")
    norm = [np.array(c["db"]) - np.mean(np.array(c["db"])[ref_band]) for c in curves]
    mean = 10 * np.log10(np.mean([10 ** (x / 10) for x in norm], axis=0))
    mid = (fa >= 250) & (fa <= 8000)
    outliers = []
    for k, x in enumerate(norm):
        others = [y for j, y in enumerate(norm) if j != k]
        if not others:
            break
        rest = 10 * np.log10(np.mean([10 ** (y / 10) for y in others], axis=0))
        dev = float(np.sqrt(np.mean(np.square((x - rest)[mid]))))
        if dev > outlier_db:
            outliers.append({"position": curves[k].get("name", k + 1), "rms_deviation_db": round(dev, 1)})
    spread = np.std(norm, axis=0) if len(norm) > 1 else np.zeros(len(freqs))
    return {"freqs": freqs, "db": [round(float(x), 2) for x in mean], "spread_db": [round(float(x), 2) for x in spread],
            "positions": len(curves), "outliers": outliers}


# ---- 4. the correction -----------------------------------------------------------------------------

def target(freqs: list[float], slope_db_per_octave: float = 0.0, ref: float = 1000.0) -> list[float]:
    return [slope_db_per_octave * math.log2(f / ref) for f in freqs]


def peaking_db(freqs, f0: float, gain: float, q: float, fs: int = FS):
    """Magnitude (dB) of an RBJ peaking filter at freqs."""
    _need_numpy()
    A = 10 ** (gain / 40)
    w0 = 2 * math.pi * f0 / fs
    alpha = math.sin(w0) / (2 * q)
    b = np.array([1 + alpha * A, -2 * math.cos(w0), 1 - alpha * A])
    a = np.array([1 + alpha / A, -2 * math.cos(w0), 1 - alpha / A])
    z = np.exp(-1j * 2 * math.pi * np.asarray(freqs) / fs)
    h = (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)
    return 20 * np.log10(np.abs(h))


def q_to_octaves(q: float) -> float:
    return 2 / math.log(2) * math.asinh(1 / (2 * q))


def fit(curve: dict, n_bands: int = 6, low: float = 60.0, high: float = HIGHEST, slope: float = 0.0,
        spread: list[float] | None = None, max_boost: float = MAX_BOOST, max_cut: float = MAX_CUT) -> dict:
    """Peaking filters that bring the curve towards the target between low and high: the largest error first,
    each filter's gain and width then refined. The whole EQ boosts at most max_boost and cuts at most
    max_cut anywhere (not only inside the range); narrow filters only below 300 Hz; where positions disagree
    (spread), the error counts less: 3 dB of spread halves its weight."""
    _need_numpy()
    f = np.array(curve["freqs"], dtype=float)
    meas = np.array(curve["db"], dtype=float)
    if not np.all(np.isfinite(meas)):
        raise ValueError("the measured curve has values that aren't numbers")
    if not (0 < low < high):
        raise ValueError(f"empty frequency range {low:g}-{high:g} Hz")
    sel = (f >= low) & (f <= high)
    if sel.sum() < 8:
        raise ValueError(f"too few points between {low:g} and {high:g} Hz")
    ref = float(np.median(meas[sel]))                          # one deep hole doesn't pull everything down
    err = meas - ref - np.array(target(list(f), slope))       # + : too loud
    weight = sel.astype(float)
    if spread is not None:
        sp = np.nan_to_num(np.array(spread, dtype=float), nan=99.0)
        weight /= 1 + (sp / 3.0) ** 2
    filters, eq = [], np.zeros_like(f)

    def cost(e):
        return float(np.sum(weight * e * e))

    for _ in range(n_bands):
        resid = (err + eq) * weight
        k = int(np.argmax(np.abs(resid)))
        if abs(resid[k]) < 1.0:
            break
        f0 = float(f[k])
        best = None
        for q in ([0.7, 1.4, 2.8, 4.3, 6.0, 8.0] if f0 < NARROW_BELOW else [0.5, 0.7, 1.0, 1.4]):
            g0 = float(np.clip(-resid[k], max_cut, max_boost))
            for g in (g0 * s for s in (1.15, 1.0, 0.85, 0.7, 0.5)):
                g = float(np.clip(g, max_cut, max_boost))
                shape = peaking_db(f, f0, g, q)
                total = eq + shape                                  # the whole EQ, at every frequency
                if np.max(total) > max_boost + 0.05 or np.min(total) < max_cut - 0.05:
                    continue
                c = cost(err + eq + shape)
                if best is None or c < best[0]:
                    best = (c, g, q)
        if best is None or best[0] >= cost(err + eq) - 1e-6:
            weight[max(0, k - 2):k + 3] = 0                     # nothing helps there: look elsewhere
            continue
        _, g, q = best
        filters.append({"frequency": round(f0, 1), "gain": round(g, 1), "q": q, "bandwidth": round(q_to_octaves(q), 3)})
        eq += peaking_db(f, f0, g, q)
    w = sel.astype(float)
    before = float(np.sqrt(np.sum(w * err ** 2) / w.sum()))
    after = float(np.sqrt(np.sum(w * (err + eq) ** 2) / w.sum()))
    trusted = float(np.mean((weight[sel] if spread is not None else w[sel]) >= 0.5))
    return {"filters": filters, "rms_error_before_db": round(before, 2), "rms_error_after_db": round(after, 2),
            "trusted_fraction": round(trusted, 2),
            "predicted": {"freqs": curve["freqs"], "db": [round(float(x), 2) for x in meas + eq]},
            "range_hz": [low, high], "target_slope_db_per_octave": slope}


def eq_values(filters: list[dict], n_bands: int, use_q: bool = False, free: list[int] | None = None) -> dict:
    """The parametric EQ's controls for these filters, written only into the `free` bands (default: all);
    free bands left over are bypassed and flat; the others aren't touched."""
    free = list(free) if free is not None else list(range(1, n_bands + 1))
    if len(filters) > len(free):
        raise ValueError(f"{len(filters)} filters for {len(free)} free bands of the EQ")
    for x in filters:
        if not all(math.isfinite(float(x[k])) for k in ("frequency", "gain", "q", "bandwidth")):
            raise ValueError(f"filter with a value that isn't a number: {x}")
    out = {}
    for j, i in enumerate(free):
        x = filters[j] if j < len(filters) else None
        if x:
            out.update({f"frequency_{i}": x["frequency"], f"gain_{i}": x["gain"], f"bypass_{i}": False})
            out[f"q_factor_{i}" if use_q else f"bandwidth_{i}"] = x["q"] if use_q else x["bandwidth"]
        else:
            out.update({f"gain_{i}": 0.0, f"bypass_{i}": True})
    return out


# ---- sessions on disk -------------------------------------------------------------------------------

def session_path(folder: str, zone: str) -> str:
    return os.path.join(folder, f"eq-session-{''.join(ch if ch.isalnum() else '_' for ch in zone)}.json")


def load(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def save(path: str, session: dict) -> None:
    session["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(session, fh, ensure_ascii=False, indent=1)
    for attempt in range(20):                          # Windows: a reader (antivirus, indexer) may hold it
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    os.replace(tmp, path)


def grid(width_m: float, depth_m: float, count: int = 6, margin_m: float = 1.0,
         speakers: list[dict] | None = None, keep_away_m: float = 1.5) -> list[dict]:
    """Measurement positions spread over a zone (metres from its front-left corner, the front being the
    screen's wall), off the walls, staggered so no two share a row and a column, and at least keep_away_m
    from each speaker ({"x_m", "y_m"}): right next to one, the mic hears the speaker, not the room."""
    cols = max(1, round(math.sqrt(count * width_m / max(depth_m, 0.1))))
    rows = max(1, math.ceil(count / cols))
    out = []
    for r in range(rows):
        for c in range(cols):
            if len(out) >= count:
                break
            x = margin_m + (width_m - 2 * margin_m) * (c + 0.5 + (0.25 if r % 2 else -0.25) / cols) / cols
            y = margin_m + (depth_m - 2 * margin_m) * (r + 0.5) / rows
            for sp in speakers or []:
                dx, dy = x - sp["x_m"], y - sp["y_m"]
                d = math.hypot(dx, dy)
                if d < keep_away_m:
                    if d < 0.01:
                        dx, dy, d = 0.0, 1.0, 1.0
                    x, y = sp["x_m"] + dx / d * keep_away_m, sp["y_m"] + dy / d * keep_away_m
            x = min(max(x, margin_m * 0.6), width_m - margin_m * 0.6)
            y = min(max(y, margin_m * 0.6), depth_m - margin_m * 0.6)
            out.append({"name": f"P{len(out) + 1}", "x_m": round(x, 2), "y_m": round(y, 2)})
    return out


# ---- playing and recording on the PC (sounddevice) ---------------------------------------------------

def devices() -> list[dict]:
    import sounddevice as sd
    return [{"index": i, "name": d["name"], "inputs": d["max_input_channels"], "outputs": d["max_output_channels"],
             "default_rate": d["default_samplerate"]} for i, d in enumerate(sd.query_devices())]


def play_record(signal, output: int | str | None = None, input_: int | str | None = None, fs: int = FS,
                tail_s: float = 1.0):
    """Play `signal` and record the mic meanwhile, plus a tail for the room's decay."""
    import sounddevice as sd
    _need_numpy()
    x = np.concatenate([signal, np.zeros(int(tail_s * fs))]).astype("float32")
    rec = sd.playrec(x, samplerate=fs, channels=1, device=(input_, output), dtype="float32")
    sd.wait()
    return rec[:, 0]


def check_output(output: int | str | None = None, fs: int = FS) -> None:
    """Refuse now, not after the user has walked to a position, an output that can't play the sweeps."""
    try:
        import sounddevice as sd
    except ImportError:
        raise ValueError("sounddevice isn't installed: pip install qsys-designer-mcp[measure]") from None
    try:
        sd.check_output_settings(device=output, samplerate=fs, channels=1, dtype="float32")
    except Exception as e:
        raise ValueError(f"this PC can't play on output {output!r} at {fs} Hz: {e}. See eq_audio_devices") from None


def auto_count(width_m: float, depth_m: float) -> int:
    """Positions for a room: enough to see what all seats share, few enough to be quick."""
    a = width_m * depth_m
    return 3 if a < 30 else 4 if a < 80 else 6 if a < 200 else 8


def play(signal, output: int | str | None = None, fs: int = FS) -> None:
    """Play only (the mic is a phone recording on its own)."""
    import sounddevice as sd
    sd.play(np.asarray(signal, dtype="float32"), samplerate=fs, device=output)
    sd.wait()


def train(sweep_signal, repeats: int = 3, gap_s: float = 2.0, lead_s: float = 3.0, fs: int = FS):
    """`lead_s` of silence (the room's noise, for the signal-to-noise check), then the sweep `repeats` times
    with gaps for the room's decay: what the phone records."""
    _need_numpy()
    gap = np.zeros(int(gap_s * fs))
    parts = [np.zeros(int(lead_s * fs))]
    for _ in range(repeats):
        parts += [sweep_signal, gap]
    return np.concatenate(parts)


# ---- a recording made by a phone (or any recorder): read, resample, find the sweeps ----------------------

PHONE_BAND = (100.0, 8000.0)       # Hz: where a phone's mic, uncalibrated, is trusted for an EQ


def read_audio(path: str) -> tuple:
    """(samples of the first channel as float, sample rate) from a WAV file (16, 24 or 32-bit integer), or
    from anything else PyAV reads (float WAV, m4a / caf / mp3 / aac from iPhone Voice Memos...). Only one
    channel: two mics of a phone summed make a comb filter."""
    _need_numpy()
    if path.lower().endswith(".wav"):
        import wave
        try:
            with wave.open(path, "rb") as w:
                ch, width, fs, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
                raw = w.readframes(n)
            if width == 2:
                x = np.frombuffer(raw, "<i2").astype(float) / 32768
            elif width == 3:
                b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
                x = ((b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)) << 8 >> 8).astype(float) / 8388608
            elif width == 4:
                x = np.frombuffer(raw, "<i4").astype(float) / 2147483648
            else:
                raise wave.Error(f"{8 * width}-bit")
            return x.reshape(-1, ch)[:, 0], fs
        except (wave.Error, EOFError, ValueError):
            pass                                   # float WAV or odd header: PyAV below
    try:
        import av
    except ImportError:
        raise ValueError(f"{path}: can't read it without PyAV (pip install qsys-designer-mcp[measure]); "
                         "share the recording as 16-bit WAV") from None
    with av.open(path) as f:
        stream = f.streams.audio[0]
        fs = stream.rate
        chunks = []
        for frame in f.decode(stream):
            a = frame.to_ndarray()
            if a.ndim == 2 and frame.format.is_planar:
                a = a[0]
            elif a.ndim == 2:
                a = a.reshape(-1, len(frame.layout.channels))[:, 0]
            a = a.astype(float)
            if frame.format.name.startswith("s16"):
                a = a / 32768
            elif frame.format.name.startswith("s32"):
                a = a / 2147483648
            chunks.append(a.ravel())
    if not chunks:
        raise ValueError(f"{path}: no sound in the file")
    return np.concatenate(chunks), fs


def resample(x, fs_in: int, fs_out: int = FS):
    """Band-limited resampling (FFT), enough for a measurement up to fs/2 of the lower rate."""
    _need_numpy()
    if fs_in == fs_out:
        return np.asarray(x, dtype=float)
    n_out = int(round(len(x) * fs_out / fs_in))
    spec = np.fft.rfft(x)
    out = np.zeros(n_out // 2 + 1, dtype=complex)
    k = min(len(spec), len(out)) - 1                      # Nyquist bin of the shorter side left out
    out[:k] = spec[:k]
    return np.fft.irfft(out, n_out) * (n_out / len(x))


def _rms(a) -> float:
    return float(np.sqrt(np.mean(np.square(a)))) if len(a) else 0.0


def from_recording(path: str, level_db: float, seconds: float, repeats: int, lead_s: float = 3.0,
                   gap_s: float = 2.0, f1: float = F_LO) -> dict:
    """analyze() of an audio file."""
    x, fs = read_audio(path)
    return analyze(x, fs, level_db, seconds, repeats, gap_s, f1)


def analyze(x, fs: int, level_db: float, seconds: float, repeats: int, gap_s: float = 2.0, f1: float = F_LO) -> dict:
    """A position's curve from a recording of train(): the takes are found where the schedule puts them
    (each seconds + gap_s after the previous), each deconvolved, then combined (median of 3 or more).
    Returns {"problem": None or why the recording can't be used, "curve", "quality"}. Refused: a sample
    rate under 44.1 kHz (a Bluetooth mic), a recording too short, a take missing or out of place (no sweep
    heard: wrong output, muted Q-SYS), the lead silence missing (recording started too late), clipping
    inside the sweeps, less than 20 dB above the room's noise, takes that differ by more than 3 dB or 1.5 dB
    in level (the phone's automatic gain, a dropout, someone talking)."""
    q = {"sample_rate": fs, "takes": 0}

    def bad(why):
        return {"problem": why, "quality": q}
    if fs < 44100:
        return bad(f"the mic records at {fs} Hz (a Bluetooth headset?): use the phone's own mic")
    x = resample(x, fs)
    sw, inverse = sweep(seconds, f1=f1, level_db=level_db)
    n, step = len(sw), int(round((seconds + gap_s) * FS))
    if len(x) < (repeats - 1) * step + n + FS:
        return bad("recording too short: keep recording until the end")
    m = len(x) + len(inverse)
    nfft = 1 << (m - 1).bit_length()
    full = np.fft.irfft(np.fft.rfft(x, nfft) * np.fft.rfft(inverse, nfft), nfft)[:m]
    env = np.abs(full)
    tol = int(0.05 * FS)
    best = None                                          # the schedule that fits the strongest peaks
    k0 = int(np.argmax(env))
    for j in range(repeats):
        first = k0 - j * step
        if first < n - 1 - tol:
            continue
        peaks = []
        for i in range(repeats):
            c = first + i * step
            lo, hi = max(0, c - tol), min(len(env), c + tol)
            peaks.append(lo + int(np.argmax(env[lo:hi])) if hi > lo else -1)
        score = sum(env[p] for p in peaks if p >= 0)
        if best is None or score > best[0]:
            best = (score, peaks)
    peaks = best[1] if best else []
    top = env[k0]
    found = [p for p in peaks if p >= 0 and env[p] >= 0.5 * top]
    q["takes"] = len(found)
    if len(found) < repeats:
        return bad("sweeps not heard where expected: is the sound coming out in the room (PC output, Q-SYS "
                   "gains and mutes)? Was the phone recording the whole time?")
    starts = [p - (n - 1) for p in found]                 # where each sweep begins in the recording
    noise = x[int(0.3 * FS):starts[0] - int(0.2 * FS)]
    if len(noise) < int(0.5 * FS):
        return bad("no silence before the first sweep: start recording before the sound")
    inside = np.concatenate([x[s:s + n] for s in starts])
    peak = float(np.max(np.abs(inside)))
    q.update({"peak_dbfs": round(20 * math.log10(max(peak, 1e-9)), 1), "clipped": peak >= 0.99,
              "snr_db": round(20 * math.log10(max(_rms(inside), 1e-12) / max(_rms(noise), 1e-12)), 1)})
    if q["clipped"]:
        return bad("clipped")
    if q["snr_db"] < 20:
        return bad("too quiet against the room's noise")
    pre = int(pre_window(seconds, f1) * FS)
    curves = [response(_window(full, p, pre, int(0.5 * FS))) for p in found]
    db = np.array([c["db"] for c in curves])
    fr = np.array(curves[0]["freqs"])
    band = (fr >= PHONE_BAND[0]) & (fr <= PHONE_BAND[1])
    mid = (fr >= 500) & (fr <= 2000)
    levels = db[:, mid].mean(axis=1)
    shape = db - levels[:, None]
    q["takes_differ_db"] = round(float(np.max(np.std(shape[:, band], axis=0))), 1) if len(db) > 1 else 0.0
    q["level_differ_db"] = round(float(np.ptp(levels)), 1)
    if q["takes_differ_db"] > 3 or q["level_differ_db"] > 1.5:
        return bad("the takes differ: someone talked or moved, a dropout, or the phone changed its gain; "
                   "measure again in silence")
    comb = np.median(db, axis=0) if len(db) >= 3 else 10 * np.log10(np.mean(10 ** (db / 10), axis=0))
    return {"problem": None, "quality": q,
            "curve": {"freqs": curves[0]["freqs"], "db": [round(float(v), 2) for v in comb]}}


def load_calibration(path: str) -> dict:
    """A measurement mic's calibration file (UMIK style: 'freq dB' lines, an optional "Sens Factor" header)."""
    freqs, dbs = [], []
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            parts = line.replace(",", " ").split()
            try:
                f, d = float(parts[0]), float(parts[1])
            except (ValueError, IndexError):
                continue
            freqs.append(f)
            dbs.append(d)
    if not freqs:
        raise ValueError(f"no 'frequency dB' lines in {path}")
    return {"freqs": freqs, "db": dbs}


def calibrate(curve: dict, cal: dict | None) -> dict:
    if not cal:
        return curve
    _need_numpy()
    corr = np.interp(np.log(curve["freqs"]), np.log(cal["freqs"]), cal["db"])
    return {**curve, "db": [round(float(a - b), 2) for a, b in zip(curve["db"], corr)]}


# ---- the EQ on the Core (QRC) -------------------------------------------------------------------------

def _rows(r) -> dict:
    return {c["Name"]: c for c in (r or {}).get("Controls", [])}


def _bool(v) -> bool:
    return bool(v) and str(v).lower() not in ("0", "false", "0.0")


async def eq_layout(qrc, component: str) -> dict:
    """Bands of a parametric EQ on the Core and whether it takes widths in octaves or Q."""
    rows = _rows(await qrc.controls(component))
    n = 0
    while f"frequency_{n + 1}" in rows:
        n += 1
    if not n or "gain_1" not in rows:
        raise ValueError(f"{component} has no frequency_1 / gain_1: not a parametric EQ ({', '.join(sorted(rows)[:8])}…)")
    use_q = "bandwidth_1" not in rows and "q_factor_1" in rows
    if "bandwidth_1" not in rows and "q_factor_1" not in rows:
        raise ValueError(f"{component}: no bandwidth_1 nor q_factor_1")
    return {"bands": n, "use_q": use_q, "rows": rows}


def free_bands(before: dict, n: int) -> list[int]:
    """Bands the correction may use: bypassed or flat when the EQ was first changed. The others (a
    manufacturer preset, earlier tuning) stay as they are: they were on during the measurement."""
    return [i for i in range(1, n + 1)
            if _bool(before.get(f"bypass_{i}")) or abs(float(before.get(f"gain_{i}") or 0)) < 0.05]


async def eq_apply(qrc, component: str, filters: list[dict], session: dict, save=None) -> dict:
    """Write the filters into the EQ's free bands. What the EQ held is kept in session['before'][component]
    the first time, and saved (save(session)) BEFORE anything is written, so eq_revert can always go back.
    A later apply reuses the same free bands: it replaces the previous correction, never the preset."""
    lay = await eq_layout(qrc, component)
    rows = lay["rows"]
    keep = session.setdefault("before", {})
    if component not in keep:
        names = [k for k in rows if k.rsplit("_", 1)[0] in ("frequency", "gain", "bandwidth", "q_factor", "bypass")]
        keep[component] = {k: rows[k].get("Value") for k in names}
        if save:
            save(session)
    free = free_bands(keep[component], lay["bands"])
    notes = []
    if len(filters) > len(free):
        notes.append(f"only {len(free)} free bands: the {len(filters) - len(free)} smallest corrections left out")
        filters = sorted(filters, key=lambda x: -abs(x["gain"]))[:len(free)]
    if "bypass" in rows and _bool(rows["bypass"].get("Value")):
        notes.append(f"{component} is bypassed: the correction is written but not heard until bypass is off")
    values = eq_values(filters, lay["bands"], lay["use_q"], free)
    missing = [k for k in values if k not in rows]
    if missing:
        raise ValueError(f"{component} has no {', '.join(missing[:4])}: nothing written")
    await qrc.set_many(component, [{"Name": k, "Value": v} for k, v in values.items()])
    session.setdefault("applied", {})[component] = {"filters": filters, "bands": free,
                                                     "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    back = _rows(await qrc.get(component, list(values)))
    off = [k for k, v in values.items() if isinstance(v, (int, float)) and not isinstance(v, bool)
           and (k not in back or abs(float(back[k].get("Value", 0)) - v) > max(0.05, abs(v) * 0.02))]
    return {"component": component, "host": getattr(qrc, "host", "?"), "bands": free, "written": values,
            "read_back_differs": off, "notes": notes}


async def eq_revert(qrc, component: str, session: dict) -> dict:
    before = (session.get("before") or {}).get(component)
    if not before:
        raise ValueError(f"nothing kept for {component}: it was never changed from this session")
    await qrc.set_many(component, [{"Name": k, "Value": v} for k, v in before.items() if v is not None])
    session.get("applied", {}).pop(component, None)
    session["before"].pop(component, None)            # the next apply keeps the EQ as it is then
    return {"component": component, "host": getattr(qrc, "host", "?"), "restored": before}


# ---- a page to follow the session on a phone or a laptop -------------------------------------------

def _esc(x) -> str:
    return str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def page(session: dict) -> str:
    """A self-contained HTML page: the zone's plan with the positions (done, to do, set aside) and the curves
    (each position, the average, the predicted result after the proposal)."""
    w, d = session.get("size_m", [10, 8])
    done = {c["name"] for c in session.get("curves", [])}
    prop = session.get("proposal") or {}
    odd = {o["position"] for o in (prop.get("average") or {}).get("outliers", [])}
    ignored = set(prop.get("ignored", []))
    scale = 300 / max(w, d)
    dots = []
    for p in session.get("positions", []):
        n = p["name"]
        cls = "ignored" if n in ignored else "odd" if n in odd else "done" if n in done else "todo"
        x, y = p["x_m"] * scale, p["y_m"] * scale
        dots.append(f'<g class="{cls}"><circle cx="{x:.0f}" cy="{y:.0f}" r="13"/>'
                    f'<text x="{x:.0f}" y="{y + 4:.0f}">{_esc(n)}</text></g>')
    plan = (f'<svg viewBox="-10 -26 {w * scale + 20:.0f} {d * scale + 36:.0f}" class="plan">'
            f'<rect x="0" y="0" width="{w * scale:.0f}" height="{d * scale:.0f}"/>'
            f'<text class="front" x="{w * scale / 2:.0f}" y="-10">AVANT (écran, intervenant)</text>{"".join(dots)}</svg>')

    def path(c, cls):
        if not c:
            return ""
        f, db = c["freqs"], c["db"]
        i1k = min(range(len(f)), key=lambda i: abs(f[i] - 1000))
        pts = [(60 * math.log2(x / 20), 150 - 10 * (y - db[i1k])) for x, y in zip(f, db) if 20 <= x <= 20000]
        return f'<polyline class="{cls}" points="{" ".join(f"{a:.1f},{b:.1f}" for a, b in pts)}"/>'

    grid_lines = "".join(f'<line x1="{60 * math.log2(f / 20):.0f}" y1="0" x2="{60 * math.log2(f / 20):.0f}" y2="300"/>'
                         f'<text x="{60 * math.log2(f / 20) + 2:.0f}" y="296">{lab}</text>'
                         for f, lab in ((50, "50"), (100, "100"), (500, "500"), (1000, "1k"), (5000, "5k"), (10000, "10k")))
    curves = "".join(path(c, "pos") for c in session.get("curves", []))
    curves += path(prop.get("average"), "avg") + path(prop.get("predicted"), "pred")
    chart = (f'<svg viewBox="0 0 600 300" class="chart">{grid_lines}<line class="zero" x1="0" y1="150" x2="600" y2="150"/>'
             f'{curves}</svg>')
    rows = "".join(f'<tr><td>{i}</td><td>{x["frequency"]:g} Hz</td><td>{x["gain"]:+.1f} dB</td><td>Q {x["q"]:g}</td></tr>'
                   for i, x in enumerate(prop.get("filters", []), 1))
    todo = [p["name"] for p in session.get("positions", []) if p["name"] not in done]
    return f"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="5">
<title>EQ {_esc(session.get('zone', ''))}</title><style>
body{{font:15px system-ui,sans-serif;margin:0;padding:16px;background:#111418;color:#e8eaed;max-width:760px}}
h1{{font-size:20px;margin:0 0 4px}} .sub{{color:#9aa0a6;margin-bottom:14px}}
svg{{width:100%;background:#1a1e24;border-radius:10px;margin-bottom:14px}}
.plan rect{{fill:none;stroke:#5f6368;stroke-width:2}} .plan text{{fill:#fff;font-size:11px;text-anchor:middle}}
.plan .front{{fill:#9aa0a6}} .todo circle{{fill:#3c4043}} .done circle{{fill:#1e8e3e}}
.odd circle{{fill:#e37400}} .ignored circle{{fill:#5f6368;opacity:.5}}
.chart line{{stroke:#2a2f36}} .chart .zero{{stroke:#5f6368}} .chart text{{fill:#9aa0a6;font-size:10px}}
polyline{{fill:none;stroke-width:1.5}} .pos{{stroke:#8ab4f8;opacity:.35}} .avg{{stroke:#fff;stroke-width:2.5}}
.pred{{stroke:#81c995;stroke-width:2.5;stroke-dasharray:6 4}}
table{{border-collapse:collapse;width:100%}} td{{padding:6px 8px;border-bottom:1px solid #2a2f36}}
.key span{{margin-right:14px}}</style></head><body>
<h1>Égalisation : {_esc(session.get('zone', ''))}</h1>
<div class="sub">{len(done)} position(s) mesurée(s){' · reste ' + _esc(', '.join(todo)) if todo else ' · toutes faites'}
 · micro à hauteur d'oreille (1,2 m assis), jamais contre un mur ni devant un haut-parleur</div>
{plan}
<div class="key sub"><span style="color:#1e8e3e">●</span> mesurée &nbsp;<span style="color:#e37400">●</span> loin des autres, à vérifier &nbsp;<span style="color:#9aa0a6">●</span> à faire</div>
{chart}
<div class="key sub"><span style="color:#8ab4f8">━</span> chaque position &nbsp;<span style="color:#fff">━</span> moyenne &nbsp;<span style="color:#81c995">┅</span> après correction</div>
{('<table>' + rows + '</table>') if rows else ''}
</body></html>"""
