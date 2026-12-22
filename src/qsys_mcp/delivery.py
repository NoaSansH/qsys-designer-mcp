"""Deliver a design that works the first time: build it, then prove it, in one go.

Each stage gives findings with a severity: "blocking" (the room won't work as designed), "warning" (it works,
but look at it) or "info". The verdict is "ok" only when nothing blocks.

Static stages (no Designer window): build, read back, wiring really connected, signal paths, audit (feedback,
echo loops, gain structure, in every snapshot), UCI bindings (every UCI control exists on its block) and
script bindings (every block and control a Text Controller's Lua names exists and lets scripts in).
Designer stages: Designer's own Check Design, then emulation of a test copy: stored values come up as stored,
each saved snapshot recalls what it holds, and the scenario steps given (or generated) pass.
"""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

from qsys_mcp import designs, headless

SCRIPT_ACCESS = {"Script", "All"}
COMPONENT_NEW = re.compile(r"""(?:local\s+)?([A-Za-z_]\w*)\s*=\s*Component\.New\(\s*["']([^"']+)["']\s*\)""")
INDEXED = r"""\b{var}\s*(?:\[\s*["']([^"']+)["']\s*\]|\.([A-Za-z_]\w*))"""
OWN_CONTROL = re.compile(r"""\bControls\s*(?:\[\s*["']([^"']+)["']\s*\]|\.([A-Za-z_]\w*))""")
COMPONENT_METHODS = {"EventHandler", "Value", "Values", "String", "Boolean", "Position", "Legend"}
MAX_SNAPSHOT_CHECKS = 12


def finding(severity: str, stage: str, what: str, detail=None) -> dict:
    f = {"severity": severity, "stage": stage, "what": what}
    if detail not in (None, "", [], {}):
        f["detail"] = detail
    return f


# ---- static stages --------------------------------------------------------------------------

def uci_bindings(design: dict, controls: dict) -> list[dict]:
    """Every control a UCI shows exists on its block."""
    out = []
    for u in design.get("ucis", []):
        for p in u.get("pages", []):
            for e in p.get("elements", []):
                comp, ctl = e.get("component"), e.get("control")
                if not comp or not ctl:
                    continue
                where = f"UCI {u.get('name')}/{p.get('name')}"
                block = controls.get(comp)
                if block is None:
                    out.append(finding("blocking", "uci", f"{where}: no block {comp}"))
                elif ctl not in {c["id"] for c in block.get("controls", [])}:
                    out.append(finding("blocking", "uci", f"{where}: {comp} has no control {ctl}"))
    return out


def lua_references(code: str) -> tuple[dict[str, set[str]], set[str]]:
    """({block code name: controls used}, own Controls used) found in a script, best effort."""
    blocks: dict[str, set[str]] = {}
    for var, name in COMPONENT_NEW.findall(code):
        used = blocks.setdefault(name, set())
        for a, b in re.findall(INDEXED.format(var=re.escape(var)), code):
            ctl = a or b
            if ctl and ctl not in COMPONENT_METHODS:
                used.add(ctl)
    own = {a or b for a, b in OWN_CONTROL.findall(code)}
    return blocks, own


def script_bindings(design: dict, controls: dict) -> list[dict]:
    """Every block a Text Controller's Lua opens exists and lets scripts in, with the controls it names;
    every Controls.X it uses is one of its own controls."""
    out = []
    for c in design["components"]:
        code = (c.get("values", {}).get("code") or {})
        code = code.get("string") if isinstance(code, dict) else code
        if not code or not isinstance(code, str):
            continue
        blocks, own = lua_references(code)
        for name, used in sorted(blocks.items()):
            block = controls.get(name)
            if block is None:
                out.append(finding("blocking", "script", f"{c['name']}: Component.New(\"{name}\"), no such block"))
                continue
            if block.get("script_access") not in SCRIPT_ACCESS:
                out.append(finding("blocking", "script",
                                   f"{c['name']} uses {name}, whose Script Access is {block.get('script_access')} "
                                   "(needs Script or All)"))
            ids = {x["id"] for x in block.get("controls", [])}
            missing = sorted(u for u in used if u not in ids)
            if missing:
                out.append(finding("blocking", "script", f"{c['name']}: {name} has no control {', '.join(missing)}"))
        mine = controls.get(c["name"])
        if mine:
            ids = {x["id"] for x in mine.get("controls", [])}
            missing = sorted(o for o in own if o not in ids)
            if missing:
                out.append(finding("blocking", "script", f"{c['name']}: Controls.{', Controls.'.join(missing)} "
                                                         "not defined on the Text Controller"))
    return out


def auto_steps(design: dict, snapshots: dict) -> list[dict]:
    """Scenario steps from the design itself: each saved snapshot of a bank with a controller is recalled
    and what it holds is expected back (up to MAX_SNAPSHOT_CHECKS controls each)."""
    steps = []
    ctl = {b["name"]: b.get("controller") for b in design.get("snapshot_banks", [])}
    for bank, snaps in (snapshots or {}).items():
        controller = ctl.get(bank)
        if not controller:
            continue
        for n, values in snaps.items():
            steps.append({"load": {"controller": controller, "snapshot": int(n)}, "label": f"{bank} {n}"})
            for key, v in list(values.items())[:MAX_SNAPSHOT_CHECKS]:
                comp, _, control = key.partition(".")
                if comp.startswith("?"):
                    continue
                exp = {"component": comp, "control": control}
                if isinstance(v, str):
                    exp["string"] = v
                else:
                    exp.update(value=v, tolerance=0.05)
                steps.append({"expect": exp, "label": f"{bank} {n}: {key}"})
    return steps


IO_CLASSES = re.compile(r"^(io_card|usb_|soft_dante|aes67|hid|device_.*bridge|.*_io_)", re.I)


def logic_steps(logics: list[tuple[str, dict]]) -> list[dict]:
    """Scenario steps from each room logic: press every mode, then expect what the mode sets on the DSP
    (its set list, the volumes' and the mics' mutes) and the mode's own button lit."""
    from qsys_mcp import roomlogic
    steps = []
    for name, cfg in logics:
        st = roomlogic.settings(cfg)
        states, _ = roomlogic.mode_states(cfg)
        order = [m for m in st["modes"] if m["name"] != st.get("start_mode")] + \
                [m for m in st["modes"] if m["name"] == st.get("start_mode")]
        for m in order:
            label = f"{name} mode {m['name']}"
            steps += [{"set": {"component": name, "control": m["button"], "value": 1}, "label": label},
                      {"wait": 0.5},
                      {"expect": {"component": name, "control": m["button"], "value": True}, "label": f"{label}: button lit"}]
            for key, v in list(states[f"mode {m['name']}"].items())[:MAX_SNAPSHOT_CHECKS]:
                comp, _, control = key.partition(".")
                exp = {"component": comp, "control": control}
                exp.update(string=v) if isinstance(v, str) else exp.update(value=v, tolerance=0.05)
                steps.append({"expect": exp, "label": f"{label}: {key}"})
    return steps


def verdict(findings: list[dict]) -> dict:
    blocking = [f for f in findings if f["severity"] == "blocking"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    return {"verdict": "ok" if not blocking else "to fix", "blocking": len(blocking), "warnings": len(warnings)}


def static_stages(path: str, paths: list[dict] | None = None, allow_unconnected: list[str] | None = None,
                  roles: dict | None = None, mode_states: dict | None = None,
                  idle_states: list[str] | None = None) -> tuple[dict, dict, list[dict], dict]:
    """(design, snapshot contents, findings, stage summaries) without Designer's window."""
    from qsys_mcp import audit, snapshotdata
    design = designs.read(path)
    findings, stages = [], {}

    chk = designs.check(design, paths, allow_unconnected)
    stages["check_design"] = {"passed": chk["passed"], "failed": chk["failed"]}
    for r in chk["results"]:
        if not r["pass"]:
            findings.append(finding("blocking", "check_design", r["check"], r.get("detail")))

    try:
        snaps = snapshotdata.contents(path, design)
    except Exception as e:      # an unreadable snapshot never hides the rest
        snaps = {}
        findings.append(finding("warning", "snapshots", f"snapshot contents not readable: {e}"))
    au = audit.audit(design, roles, snaps, mode_states, idle_states)
    stages["audit"] = {"errors": au["errors"], "warnings": au["warnings"], "states_checked": au["states_checked"],
                       "mics": au["roles"]["mics"], "aec_reference_trace": au["aec_reference_trace"]}
    for f in au["findings"]:
        sev = {"error": "blocking", "warning": "warning"}.get(f["severity"], "info")
        findings.append(finding(sev, "audit", f["rule"], f["detail"] + (f" [{f['state']}]" if f.get("state") else "")))

    controls = headless.run({"command": "controls", "path": path}, headless.pick(for_file=path))["components"]
    ui, sc = uci_bindings(design, controls), script_bindings(design, controls)
    stages["bindings"] = {"uci_problems": len(ui), "script_problems": len(sc)}
    findings += ui + sc
    from qsys_mcp import panel
    looks = [f for u in design.get("ucis", []) for f in panel.lint(u)]
    stages["uci_lint"] = {"warnings": len(looks)}
    findings += [finding("warning", "uci_lint", f"{f['where']}: {f['what']}") for f in looks]
    return design, snaps, findings, stages


# ---- the whole delivery ------------------------------------------------------------------------

async def deliver(designer, emulator, path: str, spec: dict | None = None, overwrite: bool = False,
                  designer_version: str | None = None, spec_dir: str | None = None,
                  paths: list[dict] | None = None, allow_unconnected: list[str] | None = None,
                  roles: dict | None = None, steps: list[dict] | None = None, auto_scenarios: bool = True,
                  in_designer: bool = True, discard_changes: bool = False) -> dict:
    from qsys_mcp import live, runtime
    path = os.path.abspath(path)
    findings, stages = [], {}
    modes, idle, logics, driven = {}, [], [], {}
    if spec is not None:
        from qsys_mcp import roomlogic
        roles = {**(spec.get("roles") or {}), **(roles or {})} or None
        spec = {k: v for k, v in spec.items() if k != "roles"}
        for c in spec.get("components", []):
            if "room_logic" in c:
                m, i = roomlogic.mode_states(c["room_logic"])
                modes.update(m)
                idle += i
                logics.append((c.get("name") or "ROOM_CONTROL", c["room_logic"]))
                for b, ctls in roomlogic.blocks_used(c["room_logic"]).items():
                    driven.setdefault(b, set()).update(ctls)

        built = designs.build(spec, path, overwrite, designer_version, spec_dir)
        stages["build"] = {"connections": built.get("connections"), "value_sources": built.get("value_sources")}
        for w in built.get("warnings", []):
            findings.append(finding("warning", "build", str(w)))
        if built.get("unconfirmed_values"):
            findings.append(finding("info", "build", "stored values with an assumed taper: run calibrate_values",
                                    built["unconfirmed_values"][:10]))
    elif not os.path.isfile(path):
        raise FileNotFoundError(path)

    io_blocks = [c["name"] for c in designs.read(path)["components"] if IO_CLASSES.match(c["class"])]
    spare = list(allow_unconnected or []) + io_blocks          # a Core's spare I/O channels are not a fault
    design, snaps, more, st = static_stages(path, paths, spare, roles, modes, idle)
    findings += more
    stages.update(st)

    if in_designer:
        try:
            opened = await asyncio.to_thread(designer.open_design, path, discard_changes)
            chk = await asyncio.to_thread(designer.check_design)
            stages["designer_check"] = {"passed": chk.get("passed"), "errors": len(chk.get("errors", [])),
                                        "warnings": len(chk.get("warnings", []))}
            for e in chk.get("errors", []):
                findings.append(finding("blocking", "designer_check", e))
            for w in chk.get("warnings", []):
                findings.append(finding("warning", "designer_check", w))
            # only the window opened for this check: nothing was edited in it, so nothing is lost
            await asyncio.to_thread(designer.close_designs, True, False, [opened["pid"]] if opened.get("pid") else None)
        except Exception as e:
            findings.append(finding("blocking", "designer_check", f"Designer's Check Design could not run: {e}"))

        todo = (auto_steps(design, snaps) + logic_steps(logics) if auto_scenarios else []) + list(steps or [])
        try:
            run = await runtime.emulate(designer, emulator, path, test_copy=True, discard_changes=discard_changes)
            if not run.get("emulating"):
                findings.append(finding("blocking", "emulation", "the design did not start in emulation",
                                        {k: v for k, v in run.items() if k != "emulating"}))
            else:
                try:
                    await asyncio.sleep(2)          # scripts start
                    cmp = await live.compare(emulator, design)
                    stages["stored_values"] = {"checked": cmp["checked"], "differences": len(cmp["differences"])}
                    for d in cmp["differences"]:
                        what = f"{d['component']}.{d['control']} comes up as {d['core']}, stored {d['file']}"
                        if d["control"] in driven.get(d["component"], set()):
                            continue                  # the room logic sets it at start (its start mode)
                        if re.search(r"flex_output_enable|phantom|preamp", d["control"]):
                            findings.append(finding("warning", "stored_values", what + " (I/O hardware setting: the "
                                                    "emulator may not report it; check it on the Core)"))
                        else:
                            findings.append(finding("blocking", "stored_values", what))
                    if todo:
                        res = await runtime.run_steps(emulator, todo)
                        stages["scenario"] = {"checks": res["checks"], "passed": res["passed"], "failed": res["failed"]}
                        for f in res["failures"]:
                            findings.append(finding("blocking", "scenario",
                                                    f"{f.get('label') or f['expect']}: expected {f['want']}, got "
                                                    f"{f.get('string') if f.get('string') not in (None, '') else f['got']}"))
                finally:
                    await asyncio.to_thread(designer.stop)
                    pid = run.get("pid")                           # the test copy's window only
                    await asyncio.to_thread(designer.close_designs, True, False, [pid] if pid else None)
        except Exception as e:
            findings.append(finding("blocking", "emulation", f"emulation failed: {e}"))
    else:
        stages["designer"] = "skipped (in_designer=False): no Check Design, no emulation"

    order = {"blocking": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: order[f["severity"]])
    return {"path": path, **verdict(findings), "stages": stages, "findings": findings,
            "next": _next_steps(findings, in_designer)}


def _next_steps(findings: list[dict], in_designer: bool) -> list[str]:
    out = []
    if any(f["severity"] == "blocking" for f in findings):
        out.append("Fix the blocking findings (edit_design or the spec), then run deliver_design again.")
    if any(f["stage"] == "build" and "calibrate" in f["what"] for f in findings):
        out.append("calibrate_values on the file so stored values come up exactly as stored.")
    if not in_designer:
        out.append("Run again with in_designer=True to add Check Design and emulation.")
    return out
