"""A running design (a real Core, or the emulator) against its file, over QRC.

compare: does the Core run this design, and do its controls hold the file's stored values?
pull_snapshots: what each snapshot of a bank holds on the Core (camera positions saved on site...),
read by recalling each one in turn and putting the controls back as they were afterwards. Only blocks
whose Script Access lets QRC in (External or All) can be read this way.
"""

from __future__ import annotations

import asyncio
import os
import re

from qsys_mcp.qrc.client import QrcClient, QrcError

TOLERANCE = 0.01


def _stored(v):
    """A stored value from read_design: its number, or its text."""
    if isinstance(v, dict):
        return v.get("value", v.get("string"))
    return v


def _same(stored, live: dict) -> bool:
    if isinstance(stored, str):
        return stored == live.get("String") or (live.get("Value") is not None and _num_eq(stored, live.get("Value")))
    return _num_eq(stored, live.get("Value"))


def _num_eq(a, b) -> bool:
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)
    return abs(a - b) <= TOLERANCE * max(1.0, abs(a))


def _live_value(c: dict, kind: str | None = None):
    if (kind or c.get("Type")) == "Text" or "Value" not in c:
        return c.get("String")
    v = c.get("Value")
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return int(v) if float(v).is_integer() else round(float(v), 6)
    return c.get("String")


async def _controls(qrc: QrcClient, component: str) -> dict | None:
    try:
        r = await qrc.controls(component)
    except QrcError:
        return None
    return {c["Name"].replace(".", "_"): c for c in r.get("Controls", [])} | {c["Name"]: c for c in r.get("Controls", [])}


async def compare(qrc: QrcClient, design: dict, components: list[str] | None = None) -> dict:
    status = await qrc.status()
    stem = os.path.splitext(re.split(r"[\\/]", design["path"])[-1])[0]   # a Windows path, wherever this runs
    differences, hidden, checked = [], [], 0
    for c in design["components"]:
        if components and c["name"] not in components:
            continue
        stored = {k: _stored(v) for k, v in c.get("values", {}).items() if k != "code" and _stored(v) is not None}
        if not stored:
            continue
        live = await _controls(qrc, c["name"])
        if live is None:
            hidden.append(c["name"])
            continue
        for k, v in stored.items():
            checked += 1
            got = live.get(k)
            if got is None:
                differences.append({"component": c["name"], "control": k, "file": v, "core": "(no such control)"})
            elif not _same(v, got):
                differences.append({"component": c["name"], "control": k, "file": v, "core": _live_value(got),
                                    "core_string": got.get("String")})
    running = status.get("DesignName", "")
    return {"core": qrc.host, "running_design": running, "design_code": status.get("DesignCode"),
            "same_design_name": running in (stem, stem + "__test"), "platform": status.get("Platform"),
            "checked": checked, "differences": differences, "not_visible_over_qrc": hidden,
            "same": not differences and not hidden}


async def pull_snapshots(qrc: QrcClient, design: dict, banks: list[str] | None = None,
                         numbers: list[int] | None = None, settle: float = 1.0) -> dict:
    """{"BANK": {"snapshots": {"1": [{"component", "control", "value"}]}, "controller": ..., "empty": [...],
    "not_visible": [...]}} from the Core; the state of the bank's controls is put back afterwards."""
    out = {}
    for b in design.get("snapshot_banks", []):
        if banks and b["name"] not in banks:
            continue
        if not b.get("controller"):
            raise ValueError(f"bank {b['name']} has no Snapshot Controller on the schematic: it can't be recalled over QRC")
        members, hidden, kinds = [], [], {}
        for m in b["controls"]:
            live = await _controls(qrc, m["component"])
            if live is None:
                hidden.append(m["component"])
                continue
            names = [n for n in live if "." not in n] if m.get("all") else m["controls"]
            members += [(m["component"], n) for n in names]
            kinds.update({(m["component"], n): (live.get(n) or {}).get("Type") for n in names})
        before = {}
        for comp in sorted({c for c, _ in members}):
            for r in (await qrc.get(comp, [n for c, n in members if c == comp]))["Controls"]:
                before[(comp, r["Name"])] = r
        result = {"controller": b["controller"], "snapshots": {}, "empty": [], "not_visible": hidden}
        try:
            for n in numbers or range(1, b["count"] + 1):
                await qrc.set(b["controller"], f"load_{n}", 1)
                await asyncio.sleep(settle)
                match = (await qrc.get(b["controller"], [f"match_{n}"]))["Controls"][0].get("Value")
                if not match:
                    result["empty"].append(n)
                    continue
                values = []
                for comp in sorted({c for c, _ in members}):
                    for r in (await qrc.get(comp, [x for c, x in members if c == comp]))["Controls"]:
                        values.append({"component": comp, "control": r["Name"], "value": _live_value(r, kinds.get((comp, r["Name"])))})
                result["snapshots"][str(n)] = values
        finally:
            for (comp, name), r in before.items():      # the room as it was
                await qrc.set(comp, name, _live_value(r, kinds.get((comp, name))))
        out[b["name"]] = result
    return out


# ---- on site: the real Core against its design -------------------------------------------------------

IO_HARDWARE = re.compile(r"(flex_output_enable|phantom|preamp|mic_gain|input_gain|_pad\b|max_level|sensitivity)", re.I)
METER = re.compile(r"(meter|level|peak|rms)", re.I)
SILENT, HOT, CLIP = -60.0, -6.0, -1.0


def _io_names(design: dict) -> list[str]:
    from qsys_mcp import delivery
    return [c["name"] for c in design["components"]
            if c.get("inventory") or delivery.IO_CLASSES.match(c.get("class") or "")]


async def _meters(qrc: QrcClient, component: str) -> list[str]:
    try:
        rows = (await qrc.controls(component)).get("Controls", [])
    except QrcError:
        return []
    return [c["Name"] for c in rows if METER.search(c["Name"]) and isinstance(c.get("Value"), (int, float))
            and c.get("Direction", "Read") == "Read"]           # meters only: never a fader or a knob


async def listen(qrc: QrcClient, components: list[str], seconds: float, interval: float = 0.2) -> list[dict]:
    """The highest value each meter of these blocks reaches during `seconds` (speak in each mic, play each
    source meanwhile), with a verdict: silent, ok, hot or clipping."""
    out = []
    names = {c: await _meters(qrc, c) for c in components}
    peaks: dict[tuple[str, str], float] = {}
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while loop.time() < end:
        for comp, ctl in names.items():
            if not ctl:
                continue
            for row in (await qrc.get(comp, ctl)).get("Controls", []):
                v = row.get("Value")
                if isinstance(v, (int, float)):
                    k = (comp, row["Name"])
                    peaks[k] = max(peaks.get(k, -200.0), float(v))
        await asyncio.sleep(interval)
    for (comp, ctl), v in sorted(peaks.items()):
        state = "clipping" if v >= CLIP else "hot" if v >= HOT else "silent" if v <= SILENT else "ok"
        out.append({"component": comp, "meter": ctl, "max_db": round(v, 1), "state": state})
    return out


async def run_steps(qrc: QrcClient, steps: list[dict]) -> list[dict]:
    """Room-logic scenario steps (delivery.logic_steps) played on the Core over QRC."""
    results = []
    for s in steps:
        if "wait" in s:
            await asyncio.sleep(float(s["wait"]))
        elif "set" in s:
            x = s["set"]
            await qrc.set(x["component"], x["control"], x["value"])
        elif "expect" in s:
            x = s["expect"]
            rows = (await qrc.get(x["component"], [x["control"]])).get("Controls", [])
            got = rows[0] if rows else {}
            if "string" in x:
                ok = got.get("String") == x["string"]
            else:
                want, v = x["value"], got.get("Value")
                want = float(want) if not isinstance(want, bool) else (1.0 if want else 0.0)
                ok = v is not None and abs(float(v) - want) <= x.get("tolerance", 0.05) * max(1.0, abs(want))
            results.append({"label": s.get("label", ""), "component": x["component"], "control": x["control"],
                            "want": x.get("string", x.get("value")), "got": got.get("String", got.get("Value")), "ok": ok})
    return results


async def site_check(qrc: QrcClient, design: dict, listen_seconds: float = 0, run_modes: bool = False,
                     logics: list | None = None) -> dict:
    """What only the real system shows: the Core runs this design and is active, the I/O hardware settings
    (Flex outputs enabled, phantom, preamps) are the file's, each input and output carries signal, and
    (run_modes) every room-logic mode does on the Core what the design says."""
    status = await qrc.status()
    cmp = await compare(qrc, design)
    io = set(_io_names(design))
    hardware = [d for d in cmp["differences"] if d["component"] in io or IO_HARDWARE.search(d["control"])]
    other = [d for d in cmp["differences"] if d not in hardware]
    findings = []
    if not cmp["same_design_name"]:
        findings.append({"severity": "blocking", "what": f"the Core runs {cmp['running_design']!r}, not this design"})
    state = status.get("State")
    if state and state != "Active":
        findings.append({"severity": "blocking", "what": f"the Core is {state}, not Active (redundant pair in standby?)"})
    if status.get("IsEmulator"):
        findings.append({"severity": "warning", "what": "this is the emulator: hardware settings and levels mean nothing here"})
    for d in hardware:
        findings.append({"severity": "blocking", "what": f"{d['component']}.{d['control']} is {d['core']} on the Core, "
                                                         f"{d['file']} in the file (I/O hardware setting)"})
    if cmp["not_visible_over_qrc"]:
        findings.append({"severity": "warning", "what": "not readable over QRC (Script Access): "
                                                        + ", ".join(cmp["not_visible_over_qrc"])})
    out = {"core": qrc.host, "status": {k: status.get(k) for k in ("DesignName", "DesignCode", "Platform", "State",
                                                                     "IsRedundant", "IsEmulator") if k in status},
           "hardware_differences": hardware, "other_differences": other, "checked": cmp["checked"]}
    if listen_seconds:
        levels = await listen(qrc, sorted(io), listen_seconds)
        out["levels"] = levels
        for x in levels:
            if x["state"] in ("clipping", "hot"):
                findings.append({"severity": "blocking" if x["state"] == "clipping" else "warning",
                                 "what": f"{x['component']}.{x['meter']} reaches {x['max_db']} dB ({x['state']})"})
        silent = [f"{x['component']}.{x['meter']}" for x in levels if x["state"] == "silent"]
        if silent:
            findings.append({"severity": "warning", "what": "no signal during the listen (speak / play on each): "
                                                            + ", ".join(silent[:20]) + (" …" if len(silent) > 20 else "")})
    if run_modes and logics:
        from qsys_mcp import delivery, roomlogic
        before = []                                          # the mode each room is in now, put back afterwards
        for name, cfg in logics:
            buttons = [m["button"] for m in roomlogic.settings(cfg)["modes"]]
            try:
                rows = (await qrc.get(name, buttons)).get("Controls", [])
            except QrcError:
                rows = []
            lit = [r["Name"] for r in rows if r.get("Value") in (1, 1.0, True)]
            if lit:
                before.append((name, lit[0]))
        try:
            res = await run_steps(qrc, delivery.logic_steps(logics))
        finally:
            for name, button in before:
                try:
                    await qrc.set(name, button, 1)
                except QrcError:
                    pass
        out["modes_restored"] = [f"{n}.{b}" for n, b in before]
        out["modes"] = {"checked": len(res), "failed": [r for r in res if not r["ok"]]}
        for r in out["modes"]["failed"]:
            findings.append({"severity": "blocking", "what": f"{r['label']}: {r['component']}.{r['control']} is {r['got']}, "
                                                             f"expected {r['want']}"})
    out["findings"] = findings
    out["verdict"] = "ok" if not any(f["severity"] == "blocking" for f in findings) else "to fix"
    return out
