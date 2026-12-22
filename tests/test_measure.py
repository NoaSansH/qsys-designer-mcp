"""Assisted EQ on a simulated room: the sweep finds the room's response and the fit corrects it within the
guard rails (cuts first, boosts limited, nothing outside the range)."""
import pytest

np = pytest.importorskip("numpy")
from qsys_mcp import measure  # noqa: E402


def biquad(f, f0, gain, q, fs=measure.FS):
    """The causal peaking filter's complex response (like a real room mode: it rings after, not before)."""
    A, w0 = 10 ** (gain / 40), 2 * np.pi * f0 / fs
    alpha = np.sin(w0) / (2 * q)
    z = np.exp(-1j * 2 * np.pi * f / fs)
    return ((1 + alpha * A) - 2 * np.cos(w0) * z + (1 - alpha * A) * z * z) / \
        ((1 + alpha / A) - 2 * np.cos(w0) * z + (1 - alpha / A) * z * z)


def room(signal, peaks):
    """The signal as heard through a 'room' made of peaking filters, plus a little noise."""
    n = 1 << (len(signal) + measure.FS).bit_length()
    f = np.fft.rfftfreq(n, 1 / measure.FS)
    h = np.ones_like(f, dtype=complex)
    for f0, g, q in peaks:
        h *= biquad(f, f0, g, q)
    out = np.fft.irfft(np.fft.rfft(signal, n) * h, n)[:len(signal) + measure.FS]
    return out + np.random.default_rng(1).normal(0, 1e-5, len(out))


def curve_at(peaks, seconds=3.0):
    x, inv = measure.sweep(seconds)
    rec = room(x, peaks)
    return measure.response(measure.impulse(rec, inv)), measure.quality(rec)


def test_flat_room_measures_flat():
    c, q = curve_at([])
    db = np.array(c["db"])
    mid = [(100 <= f <= 10000) for f in c["freqs"]]
    assert np.ptp(db[mid]) < 1.0 and not q["clipped"]


def test_a_room_mode_is_cut_and_a_dip_barely_boosted():
    room_peaks = [(125, 9, 4), (2500, -6, 1.0)]
    c, _ = curve_at(room_peaks)
    fit = measure.fit(c, n_bands=6)
    f = fit["filters"]
    mode = min(f, key=lambda x: abs(x["frequency"] - 125))
    assert abs(mode["frequency"] - 125) < 15 and mode["gain"] <= -4.5 and mode["q"] >= 2.8
    assert all(x["gain"] <= measure.MAX_BOOST for x in f)
    assert fit["rms_error_after_db"] < fit["rms_error_before_db"] / 2
    values = measure.eq_values(f, 6)
    assert values["bypass_6"] is True or len(f) == 6
    assert values["frequency_1"] == f[0]["frequency"] and "bandwidth_1" in values


def test_average_flags_a_position_far_from_the_others():
    good = [curve_at([(125, 6, 4)])[0] for _ in range(3)]
    odd = curve_at([(125, 6, 4), (800, 14, 0.7)])[0]
    avg = measure.average([*good, {**odd, "name": "P4"}])
    assert avg["positions"] == 4 and [o["position"] for o in avg["outliers"]] == ["P4"]


def test_grid_spreads_positions_inside_the_zone():
    pts = measure.grid(12, 8, 6)
    assert len(pts) == 6 and all(1 <= p["x_m"] <= 11 and 1 <= p["y_m"] <= 7 for p in pts)
    assert len({p["x_m"] for p in pts}) == 6


class EqCore:
    host = "10.0.0.2"

    def __init__(self, bands=4):
        self.v, self.writes = {}, []
        for i in range(1, bands + 1):                 # bands 1-2: a preset that is on; 3-4: free
            self.v.update({f"frequency_{i}": 1000.0 * i, f"gain_{i}": 1.5 if i <= 2 else 0.0,
                           f"bandwidth_{i}": 1.0, f"bypass_{i}": i > 2})
        self.v.update({"bypass": False, "master_gain": 0.0})

    async def controls(self, comp):
        return {"Controls": [{"Name": k, "Value": v} for k, v in self.v.items()]}

    async def get(self, comp, names):
        return {"Controls": [{"Name": k, "Value": self.v[k]} for k in names]}

    async def set_many(self, comp, rows):
        self.writes.append([r["Name"] for r in rows])
        for r in rows:
            self.v[r["Name"]] = r["Value"]


def test_apply_uses_the_free_bands_keeps_the_preset_and_revert_puts_it_back():
    import asyncio
    core, session, saved = EqCore(), {}, []
    filters = [{"frequency": 125.0, "gain": -6.0, "q": 4.3, "bandwidth": 0.33},
               {"frequency": 2500.0, "gain": -2.0, "q": 1.0, "bandwidth": 1.39},
               {"frequency": 800.0, "gain": -1.0, "q": 1.0, "bandwidth": 1.39}]
    out = asyncio.run(measure.eq_apply(core, "EQ_ZONE", filters, session,
                                       save=lambda s: saved.append((dict(s["before"]), len(core.writes)))))
    assert saved and saved[0][1] == 0 and "EQ_ZONE" in saved[0][0]        # kept on disk before any write
    assert out["bands"] == [3, 4] and not out["read_back_differs"] and "only 2 free bands" in out["notes"][0]
    assert core.v["gain_1"] == 1.5 and core.v["frequency_2"] == 2000.0         # the preset untouched
    assert core.v["frequency_3"] == 125.0 and core.v["bandwidth_3"] == 0.33 and core.v["bypass_3"] is False
    assert core.v["frequency_4"] == 2500.0                                     # the smallest (800 Hz) left out
    asyncio.run(measure.eq_apply(core, "EQ_ZONE", filters[:1], session))      # again: same bands, old one cleared
    assert core.v["bypass_4"] is True and core.v["gain_1"] == 1.5
    asyncio.run(measure.eq_revert(core, "EQ_ZONE", session))
    assert core.v["frequency_3"] == 3000.0 and core.v["bypass_3"] is True and core.v["gain_1"] == 1.5


def test_eq_values_refuses_more_filters_than_bands():
    with pytest.raises(ValueError):
        measure.eq_values([{"frequency": 100, "gain": -3, "q": 1, "bandwidth": 1.4}] * 3, 2)


def test_page_shows_positions_and_curves():
    c = curve_at([(125, 6, 4)])[0]
    s = {"zone": "Salle <A>", "size_m": [12, 8], "positions": measure.grid(12, 8, 4), "curves": [{"name": "P1", **c}, {"name": "P2", **c}]}
    avg = measure.average(s["curves"])
    s["proposal"] = {**measure.fit(avg), "average": avg}
    html = measure.page(s)
    assert "Salle &lt;A&gt;" in html and html.count('class="done"') == 2 and html.count('class="todo"') == 2
    assert 'class="avg"' in html and 'class="pred"' in html and "<table>" in html


def test_a_phone_recording_gives_the_rooms_curve(tmp_path):
    """The PC plays silence then three sweeps; a phone records them at 44.1 kHz, starting a little before,
    with noise: the import finds the three takes and the room's mode."""
    import wave
    sw, _ = measure.sweep(4.0, level_db=-30)
    played = measure.train(sw, repeats=3)
    heard = room(played, [(125, 8, 4), (2500, -5, 1.0)])
    heard = np.concatenate([np.random.default_rng(2).normal(0, 1e-4, 30000), heard])   # recording started early
    phone = measure.resample(heard, measure.FS, 44100)
    f = tmp_path / "P1.wav"
    with wave.open(str(f), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(44100)
        w.writeframes((np.clip(phone * 6, -1, 1) * 32767).astype("<i2").tobytes())   # the phone's own gain
    out = measure.from_recording(str(f), -30, 4.0, 3)
    q, c = out["quality"], out["curve"]
    assert q["takes"] == 3 and not q["clipped"] and q["snr_db"] > 30 and q["takes_differ_db"] < 1
    freqs, db = np.array(c["freqs"]), np.array(c["db"])
    ref = db[np.argmin(abs(freqs - 1000))]
    assert 6 < db[np.argmin(abs(freqs - 125))] - ref < 10
    assert -7 < db[np.argmin(abs(freqs - 2500))] - ref < -3


def test_phone_limits_keep_corrections_gentle():
    c, _ = curve_at([(125, 12, 4)])
    fit = measure.fit(c, low=100, high=8000, max_boost=2, max_cut=-8)
    assert all(-8 <= x["gain"] <= 2 for x in fit["filters"])
    assert all(100 <= x["frequency"] <= 8000 for x in fit["filters"])


def test_grid_keeps_away_from_the_speakers():
    import math
    spk = [{"x_m": 3.0, "y_m": 2.0}, {"x_m": 7.0, "y_m": 2.0}]
    pts = measure.grid(10, 8, 6, speakers=spk)
    assert all(math.hypot(p["x_m"] - s["x_m"], p["y_m"] - s["y_m"]) >= 1.49 for p in pts for s in spk)
    assert all(0 < p["x_m"] < 10 and 0 < p["y_m"] < 8 for p in pts)


def _wav(tmp_path, x, fs=48000, name="r.wav"):
    import wave
    f = tmp_path / name
    with wave.open(str(f), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(fs)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    return str(f)


def _phone_take(level=-30, seconds=4.0, peaks=((125, 8, 4),), gain=6.0, noise=1e-4, early=30000):
    sw, _ = measure.sweep(seconds, level_db=level)
    heard = room(measure.train(sw, 3), list(peaks)) * gain
    rng = np.random.default_rng(3)
    x = np.concatenate([np.zeros(early), heard])
    return x + rng.normal(0, noise, len(x))


def test_a_recording_without_the_sweeps_is_refused(tmp_path):
    rng = np.random.default_rng(4)
    for x in (rng.normal(0, 0.01, 48000 * 30), np.zeros(48000 * 30),
              np.sin(2 * np.pi * 50 * np.arange(48000 * 30) / 48000) * 0.05 + rng.normal(0, 0.01, 48000 * 30)):
        out = measure.from_recording(_wav(tmp_path, x), -30, 4.0, 3)
        assert out["problem"] and "curve" not in out, out["quality"]


def test_takes_must_be_where_they_were_played(tmp_path):
    x = _phone_take()
    cut = x[:len(x) - int(48000 * 9)]                       # stopped before the last sweep
    assert measure.from_recording(_wav(tmp_path, cut), -30, 4.0, 3)["problem"]
    late = x[int(48000 * 3.4):]                             # recording started with the first sweep
    assert "silence" in measure.from_recording(_wav(tmp_path, late), -30, 4.0, 3)["problem"]


def test_a_click_at_the_start_neither_clips_nor_hides_the_noise(tmp_path):
    x = _phone_take()
    x[4800:4990] = 1.0                                      # the tap that starts the recording
    out = measure.from_recording(_wav(tmp_path, x), -30, 4.0, 3)
    assert out["problem"] is None and not out["quality"]["clipped"] and out["quality"]["snr_db"] > 30


def test_a_phone_changing_its_gain_between_takes_is_refused(tmp_path):
    x = _phone_take()
    start = 30000 + int(48000 * (3 + 4 + 1.0))             # from the gap before the second sweep
    x[start:] *= 10 ** (-3 / 20)                            # the phone's automatic gain: -3 dB
    assert "differ" in measure.from_recording(_wav(tmp_path, x), -30, 4.0, 3)["problem"]
    y = _phone_take()                                       # a second of noise during a sweep: the sweep copes
    s2 = 30000 + int(48000 * 10)
    y[s2:s2 + 48000] += np.random.default_rng(5).normal(0, 0.05, 48000)
    assert measure.from_recording(_wav(tmp_path, y, name="y.wav"), -30, 4.0, 3)["problem"] is None


def test_fit_rejects_bad_input_and_never_stacks_cuts_past_the_limit():
    c, _ = curve_at([(150, 20, 6)])
    fit = measure.fit(c, n_bands=6, max_cut=-12)
    total = sum(measure.peaking_db(np.array(c["freqs"]), x["frequency"], x["gain"], x["q"]) for x in fit["filters"])
    assert total.min() >= -12.1 and total.max() <= 3.05
    with pytest.raises(ValueError):
        measure.fit({**c, "db": [float("nan")] * len(c["db"])})
    with pytest.raises(ValueError):
        measure.fit(c, low=9000, high=8000)
