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
        self.v = {}
        for i in range(1, bands + 1):
            self.v.update({f"frequency_{i}": 1000.0 * i, f"gain_{i}": 1.5, f"bandwidth_{i}": 1.0, f"bypass_{i}": False})
        self.v.update({"bypass": False, "master_gain": 0.0})

    async def controls(self, comp):
        return {"Controls": [{"Name": k, "Value": v} for k, v in self.v.items()]}

    async def get(self, comp, names):
        return {"Controls": [{"Name": k, "Value": self.v[k]} for k in names]}

    async def set_many(self, comp, rows):
        for r in rows:
            self.v[r["Name"]] = r["Value"]


def test_apply_writes_the_bands_and_revert_puts_them_back():
    import asyncio
    core, session = EqCore(), {}
    filters = [{"frequency": 125.0, "gain": -6.0, "q": 4.3, "bandwidth": 0.33}]
    out = asyncio.run(measure.eq_apply(core, "EQ_ZONE", filters, session))
    assert out["bands"] == 4 and not out["read_back_differs"]
    assert core.v["frequency_1"] == 125.0 and core.v["bandwidth_1"] == 0.33 and core.v["bypass_1"] is False
    assert core.v["bypass_2"] is True and core.v["gain_2"] == 0.0
    asyncio.run(measure.eq_apply(core, "EQ_ZONE", filters, session))          # a second try keeps the first 'before'
    asyncio.run(measure.eq_revert(core, "EQ_ZONE", session))
    assert core.v["frequency_1"] == 1000.0 and core.v["gain_2"] == 1.5 and core.v["bypass_2"] is False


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
