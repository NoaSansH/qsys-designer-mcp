"""MCP server for Q-SYS Designer (unofficial).

Designs are built and read headlessly through Designer's own libraries: a JSON spec in, a .qsys
file out, no Designer window involved. The Designer app is only used to run designs: open,
emulate, stop, answer dialogs and take screenshots. The qrc_* tools then test the running design.
"""

from __future__ import annotations

import functools
import os
from pathlib import Path
from importlib import resources
from typing import Any

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from qsys_mcp import designs, headless, lua, runtime
from qsys_mcp.app import AppError, Designer
from qsys_mcp.qrc.client import QrcClient, QrcError

mcp = MCPServer(
    "qsys-designer",
    instructions=(
        "Unofficial tools for building and testing Q-SYS designs. For a whole room (meeting room, divisible "
        "room, auditorium, or one close to them), start from room_from_brief. Workflow: read qsys://spec-format, "
        "use probe_components to learn the classes you need (properties, pins, controls), write a spec, "
        "deliver_design to a NEW file (it builds, checks, audits, runs Check Design, emulates and tests, and "
        "says what blocks); fix every blocking finding and deliver again until the verdict is ok. "
        "emulate_design and the qrc_* tools (qrc_get, qrc_set, qrc_mixer, qrc_snapshot, qrc_watch) explore a "
        "running design by hand. calibrate_values measures stored values on the engine. Never overwrite an existing design unless the user asked for that. "
        "Emulation has no audio: report signal paths as statically verified, not as heard. "
        "Never tell the user a signal path is checked or verified (an AEC reference above all) without quoting the "
        "traced path the tools returned (deliver_design / audit_design: aec_reference_trace); a picture or a label "
        "proves nothing. "
        "Read qsys://lua-api before writing Lua and qsys://design-guide before reviewing a design."
    ),
)

designer = Designer()
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
# Designer's emulator: emulation tools (emulate, calibrate, snapshots, scenarios) always talk to this one
emulator = QrcClient(host="127.0.0.1", port=1710)
# target of the qrc_* tools: the emulator, or a Core chosen with qrc_connect / QSYS_QRC_HOST
def _qrc_client(host: str, port: int, user: str | None = None, password: str | None = None) -> QrcClient:
    """The emulator gets a connection per call (it restarts under us); a Core gets a kept-open session."""
    return QrcClient(host=host, port=port, user=user if user is not None else os.environ.get("QSYS_QRC_USER"),
                     password=password if password is not None else os.environ.get("QSYS_QRC_PASSWORD"),
                     persistent=host not in LOCAL_HOSTS)


qrc = _qrc_client(os.environ.get("QSYS_QRC_HOST", "127.0.0.1"), int(os.environ.get("QSYS_QRC_PORT", "1710")))
live_changes_allowed = False   # writes to a real Core need qrc_connect(..., allow_changes=True)


def _check_write() -> None:
    if qrc.host not in LOCAL_HOSTS and not live_changes_allowed:
        raise QrcError(f"{qrc.host} is a real Core: changing it was not allowed. Ask the user, then call "
                       "qrc_connect with allow_changes=True.")

# Tool sets: QSYS_MCP_TOOLSETS="design,live" exposes only those (default: all). Fewer tools, better choices
# by the model. design: learn, build, edit, read, check, document. designer: the Designer app, emulation,
# calibration, snapshots, scenarios. lua: Lua checks and tests. live: qrc_* on the emulator or a Core.
# core: a real Core (discovery, send/load, compare, pull snapshots). measure: assisted EQ (needs numpy).
TOOLSETS = ("design", "designer", "lua", "live", "core", "measure")


def _enabled_toolsets() -> set[str]:
    raw = os.environ.get("QSYS_MCP_TOOLSETS", "").strip()
    if not raw or raw.lower() == "all":
        return set(TOOLSETS)
    wanted = {t.strip().lower() for t in raw.split(",") if t.strip()}
    unknown = wanted - set(TOOLSETS)
    if unknown:
        raise SystemExit(f"QSYS_MCP_TOOLSETS: unknown {sorted(unknown)}; choose among {', '.join(TOOLSETS)} or all")
    return wanted


ENABLED = _enabled_toolsets()
REGISTERED: dict[str, str] = {}     # tool name -> its tool set (only the enabled ones)
_section = "design"


def toolset(name: str) -> None:
    """Tools registered after this call belong to tool set `name`."""
    global _section
    assert name in TOOLSETS
    _section = name


EXPECTED = (AppError, QrcError, headless.HelperError, designs.SpecError, ValueError, FileExistsError, FileNotFoundError)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITES_FILE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
APP = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
APP_SAFE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
LIVE_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
LIVE_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)


def tool(annotations: ToolAnnotations, *, image: bool = False, group: str | None = None):
    """Register a tool in the current tool set (or `group`), if that set is enabled; expected errors become
    ToolErrors so their message reaches the client."""

    def deco(fn):
        where = group or _section
        if where not in ENABLED:
            return fn
        if fn.__code__.co_flags & 0x80:  # async
            @functools.wraps(fn)
            async def wrapper(*a, **kw):
                try:
                    return await fn(*a, **kw)
                except EXPECTED as e:
                    raise ToolError(str(e)) from e
        else:
            @functools.wraps(fn)
            def wrapper(*a, **kw):
                try:
                    return fn(*a, **kw)
                except EXPECTED as e:
                    raise ToolError(str(e)) from e
        REGISTERED[fn.__name__] = where
        return mcp.tool(annotations=annotations, structured_output=False if image else None)(wrapper)

    return deco


# ---- Designer installs and component classes ---------------------------------------------

@tool(READ_ONLY)
def designer_versions(version: str | None = None) -> dict:
    """Installed Q-SYS Designer versions (newest first), and for the chosen one (default: newest):
    the core models and inventory item types it knows."""
    found = headless.installs()
    if not found:
        raise headless.HelperError("No Q-SYS Designer installation found (set QSYS_DESIGNER_DIR if it's somewhere unusual).")
    info = headless.run({"command": "info"}, headless.pick(version))
    return {"installed": [{"version": i.version, "folder": str(i.folder), "runtime": ".NET" if headless.is_dotnet_core(i) else ".NET Framework"}
                          for i in found], **info}


@tool(READ_ONLY)
def probe_components(classes: list[dict] | None = None, core_model: str | None = None, usb_sound_cards: int | None = None,
                     inventory: list[dict] | None = None, include_placeables: bool = False, include_controls: bool = True,
                     designer_version: str | None = None) -> dict:
    """Learn component classes before using them. classes: [{"class": "mixer", "properties": {"n_inputs": 4}}]
    returns each class's resolved properties, pins (number + name) and controls (id, type, min/max).
    Unknown class names come back with an error, which is a safe way to test a name.
    include_placeables lists the Core's (and any inventory items') I/O blocks, e.g. 'Flex In',
    'USB Sound Card 1 In', with their pins. Nothing is written."""
    req: dict[str, Any] = {"command": "probe", "classes": classes or [], "placeables": include_placeables,
                           "controls": include_controls}
    if core_model:
        req["core_model"] = core_model
    if usb_sound_cards is not None:
        req["usb_sound_cards"] = usb_sound_cards
    if inventory:
        req["inventory"] = inventory
    out = headless.run(req, headless.pick(designer_version))
    if not include_controls:
        for c in out.get("classes", []):
            c.pop("controls", None)
    return out


# ---- Building and reading designs ----------------------------------------------------------

@tool(WRITES_FILE)
def build_design(spec: dict, path: str, overwrite: bool = False, designer_version: str | None = None,
                 spec_dir: str | None = None) -> dict:
    """Build a .qsys file from a spec (see qsys://spec-format), headlessly. Refuses to replace an
    existing file unless overwrite=True; only do that when the user asked for it. spec_dir is where
    relative lua_file paths are found. designer_version picks an install (e.g. '10.3'); default is
    the newest. Returns counts, warnings and any stored values whose taper is assumed."""
    return designs.build(spec, path, overwrite, designer_version, spec_dir)


@tool(WRITES_FILE)
def edit_design(path: str, ops: list[dict], out_path: str | None = None, spec_dir: str | None = None) -> dict:
    """Change a saved design without rebuilding it: everything the operations don't touch is kept,
    snapshot contents, UCIs and positions included. ops run in order, e.g.
    [{"op": "set_value", "component": "MIC", "control": "IPAddress", "value": "10.0.0.20"},
     {"op": "move", "component": "MIX", "x": 400, "y": 60},
     {"op": "add_wire", "from": "A.out.1", "to": "B.in.1", "signal": "Program L"},
     {"op": "remove_component", "component": "OLD_GAIN"}].
    All ops: see qsys://spec-format, "Editing a design". Writes `path` in place unless out_path (a new
    file) is given; edit in place only when the user asked for that file to change."""
    return designs.edit(path, ops, out_path, spec_dir)


@tool(READ_ONLY)
def room_from_brief(brief: dict) -> dict:
    """A whole room from a short brief: the audio (verified templates), its control logic and its touch panel,
    as a spec ready for deliver_design. {"type": "meeting" | "divisible" | "auditorium", "name": ...} is
    enough; every other key adapts the room: meeting (mics "core" or "dante", mic_inputs, speakers, teams),
    divisible (rooms, inputs, speakers), auditorium (sources [{label, inputs}], mics, zones [{name,
    speakers}]), and for all: lang, core, panel ({theme, format, logo} or false), logic (keys over the room
    logic: modes, volumes...), extra (spec fragment added as is: anything the room has beyond the type).
    Details: qsys://spec-format, "Room from a brief". Returns the spec, what it builds, and the next step.
    Show the summary to the user, adapt the spec to the room, then deliver_design."""
    from qsys_mcp import roombrief
    return roombrief.build(brief)


@tool(WRITES_FILE)
def make_room_logic(config: dict, name: str = "ROOM_CONTROL", path: str | None = None, out_path: str | None = None,
                    test: bool = True) -> dict:
    """A room's control logic as one readable Text Controller, from a short config: modes (what each sets,
    a snapshot to recall, mic mute, volumes muted, a source), volumes (gain blocks, range, default, step),
    the mic mute (blocks, optional Teams/Zoom HID sync), sources (a router control and its choices), the
    idle mode. The Lua has 5 commented sections; only section 1 (RÉGLAGES) is generated, the rest is the
    same tested engine in every room. Config format: qsys://spec-format, "Room logic". Returns the spec
    component (or put {"name", "room_logic": config} straight in a spec), the blocks it drives, and a
    self-test run in the Lua bench (each mode, volume limits, idle keeps mics muted, sources).
    With path: the logic is added to that design (replacing a block of that name, same place), and the
    blocks it drives get Script Access for scripts; written to out_path, or in place if none is given
    (only when the user asked for that file to change)."""
    from qsys_mcp import luatest, roomlogic
    comp = roomlogic.component(config, name)
    out = {"component": comp, "blocks_used": {b: sorted(c) for b, c in roomlogic.blocks_used(config).items()}}
    if test:
        try:
            r = luatest.run(comp["text_controller"]["lua"], comp["text_controller"]["controls"], roomlogic.self_test(config))
            out["self_test"] = {k: r[k] for k in ("ok", "checks", "passed", "failures", "error") if k in r}
        except FileNotFoundError as e:
            out["self_test"] = {"skipped": str(e)}
    if path:
        design = designs.read(path)
        have = {c["name"]: c for c in design["components"]}
        ops, placed = [], dict(comp)
        if name in have:
            old = have[name]
            placed.update({k: old[k] for k in ("x", "y", "page") if old.get(k) is not None})
            ops.append({"op": "remove_component", "component": name})
        ops.append({"op": "add_component", "component": placed})
        for b in out["blocks_used"]:
            access = (have.get(b) or {}).get("script_access")
            if access in designs.SCRIPT_OPEN:
                ops.append({"op": "set_access", "component": b, "script_access": designs.SCRIPT_OPEN[access]})
        out["edit"] = designs.edit(path, ops, out_path)
    return out


@tool(WRITES_FILE)
def make_room_panel(config: dict, component: str = "ROOM_CONTROL", theme: str = "sombre", format: str = "1280x800",
                    name: str | None = None, logo: str | None = None, path: str | None = None,
                    out_path: str | None = None) -> dict:
    """The users' touch panel for a room logic (the config of make_room_logic, whose Text Controller is
    `component`): title bar with the room and its mode, big mode buttons, sources, the mic mute, volumes
    with fader, + / - and mute, and an Audio page when volumes don't fit. It binds only to the logic's
    controls. theme: sombre, clair or marine. format: 1280x800 (TSC-70 / TSC-101 class), 1920x1200,
    1920x1080, 1280x720, 1024x600, 800x480, 800x1280 (portrait) or WIDTHxHEIGHT. Returns the UCI spec (for
    spec.ucis) and its lint. With path: added to that design (replacing a UCI of that name), written to
    out_path or in place (only when the user asked for that file to change)."""
    from qsys_mcp import panel
    uci = panel.build(config, component, name, theme, format, logo=logo)
    out = {"uci": uci, "lint": panel.lint(uci)}
    if path:
        design = designs.read(path)
        ops = ([{"op": "remove_uci", "name": uci["name"]}] if any(u["name"] == uci["name"] for u in design.get("ucis", [])) else [])
        out["edit"] = designs.edit(path, ops + [{"op": "add_uci", "uci": uci}], out_path)
    return out


@tool(WRITES_FILE)
def make_room_web(out_path: str, config: dict | None = None, spec: dict | None = None, component: str = "ROOM_CONTROL",
                  theme: str = "nuit", core: str | None = None, subtitle: str = "", help_text: str = "",
                  accent: str | None = None, lang: str | None = None) -> dict:
    """The room's touch panel as one HTML5 page (no build, works offline) that drives the room logic over QRWC,
    the Core's WebSocket API (Designer 10.0+): modes, sources, mic mute, volumes, current mode and status, all
    read back from the Core. Give the room logic `config` (make_room_logic's), or a `spec` holding a room_logic
    component (room_from_brief's). theme: nuit, clair or marine; accent: a #RRGGBB colour; core: the Core's
    address baked in (else ?core=<ip> in the page address; ?key=<token> when Access Control is on; ?tls=0 for
    ws:// when the browser doesn't trust the Core's certificate; ?demo=1 to look at it without a Core).
    Writes out_path (a new .html). The Core needs its WebSocket service on (Core Manager > Network >
    Services) and a running design; emulation isn't reachable by QRWC."""
    from qsys_mcp import webpanel
    if os.path.exists(out_path):
        raise FileExistsError(f"{out_path} exists: pick a new file name")
    if config is None:
        logics = [c for c in (spec or {}).get("components", []) if "room_logic" in c and
                  (c.get("name") == component or component == "ROOM_CONTROL")]
        if not logics:
            raise ValueError("give config, or a spec with a room_logic component")
        config, component = logics[0]["room_logic"], logics[0].get("name", component)
    page = webpanel.build(config, component, theme, lang, core, subtitle, accent, help_text)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(page)
    url = "file:///" + os.path.abspath(out_path).replace(os.sep, "/").lstrip("/")
    return {"path": os.path.abspath(out_path), "component": component, "controls": webpanel.controls(config),
            "open": url + ("" if core else "?demo=1"),
            "core_needs": ["Designer 10.0 or later on the Core", "Core Manager > Network > Services: WebSocket on",
                           f"{component}: Script Access External or All (room_logic sets External)",
                           "an access token (?key=...) when Access Control is on"]}


@tool(READ_ONLY)
def lint_uci(path: str, uci: str | None = None) -> dict:
    """Check a design's UCIs for what makes a panel hard to use: controls overlapping, elements off the
    screen, buttons too small for a finger, text or labels with too little contrast."""
    from qsys_mcp import panel
    design = designs.read(path)
    ucis = [u for u in design.get("ucis", []) if not uci or u["name"] == uci]
    return {"ucis": [u["name"] for u in ucis], "findings": [f for u in ucis for f in panel.lint(u)]}


@tool(READ_ONLY)
def list_templates() -> list[dict]:
    """The ready-made spec fragments that come with the server (conference room with a USB PC and a Dante
    mic, conference room with the AEC in the Core, speaker zone...): name, what it builds, its params with
    defaults and meaning, its zones and blocks. Use one in a spec with
    "include": [{"template": "speaker_zone", "prefix": "Z1_", "params": {"SPK_L": 3}}]."""
    from qsys_mcp import templates
    return templates.library()


@tool(READ_ONLY)
def check_contract(path: str, contract: dict) -> dict:
    """Check that a design offers what a control system or script expects: each block by code name,
    with the Script Access it needs, and the controls it reads or writes, e.g.
    {"via": "qrc", "components": {"Room_Volume": {"controls": ["gain", {"id": "mute", "write": true}]},
                                  "Mic_LED_Logic": {"via": "script"}}}.
    via is qrc (External or All), script (Script or All) or both (All). Also lists blocks open to QRC
    that the contract doesn't mention."""
    from qsys_mcp import contract as contract_mod
    return contract_mod.check(path, contract)


@tool(READ_ONLY)
def check_simpl(design_path: str, smw_path: str, usp_dirs: list[str] | None = None, modules: dict | None = None) -> dict:
    """Check a design against what a Crestron SIMPL program (.smw) expects of it: the program's Q-SYS
    modules (QscQsys library: Fader, Meter, Camera, Snapshot Controller, Generic Boolean/Integer/String
    Component Control) give the blocks it addresses by code name and the controls it uses (for a camera,
    only the inputs and outputs wired in the program). The modules' .usp files are looked for next to the
    .smw and in usp_dirs. modules describes other modules: {"my module": {"controls": [...],
    "control_param": "...", "inputs": {"Pin": "control"}, "outputs": {...}, "writes": [...]}}."""
    from qsys_mcp import contract as contract_mod, simpl
    c = simpl.contract(smw_path, usp_dirs, modules)
    r = contract_mod.check(design_path, c)
    r["program_modules"] = c["modules"]
    r["not_checked"] = c["not_checked"]
    return r


@tool(READ_ONLY)
def audit_design(path: str, roles: dict | None = None, with_snapshots: bool = True) -> dict:
    """Review a design for the mistakes that make a room unusable: a microphone reaching the loudspeakers
    (feedback), a PC getting its own audio back (echo, loop), an AEC reference not taken after the room
    volume, blocks with no connection, limiter thresholds above 0 dBFS, high stored gains, blocks open to
    QRC. Paths follow the wiring through each block in its state: muted or -100 dB crosspoints and muted
    gains stop them. Gain structure: a nominal level (-20 dBFS) leaves every source and follows the gains,
    mixer gains and limiters; clipping, little headroom (above -6 dBFS) or a level lost in the noise (below
    -45 dBFS) at an output are reported, and output_levels gives each output's level in each state.
    with_snapshots also checks every saved snapshot (read from the file). roles, when the inferred ones
    aren't right: {"mics": [...], "speakers": [...], "pc_links": [[in, out]], "aec_reference": "BLOCK.in.N",
    "volume": "BLOCK", "levels": {"BLOCK" or "BLOCK.out.N": dBFS}} (blocks or pins)."""
    from qsys_mcp import audit, snapshotdata
    design = designs.read(path)
    values = snapshotdata.contents(path, design) if with_snapshots else None
    return audit.audit(design, roles, values)


@tool(READ_ONLY)
def list_controls(path: str, components: list[str] | None = None) -> dict:
    """Every control of the blocks of a saved design (id, name, type, range, read-only, pin style),
    with each block's class and Script Access. Filter with components=[code names]."""
    return headless.run({"command": "controls", "path": os.path.abspath(path), "components": components},
                        headless.pick(for_file=path))


@tool(WRITES_FILE)
def document_design(path: str, out_html: str, title: str | None = None, lang: str = "fr",
                          with_snapshot_values: bool = False, overwrite: bool = False) -> dict:
    """Write a self-contained HTML document of a saved design: inventory, blocks with properties and
    stored values, wires and signal names, snapshot banks, UCIs and notes. lang is fr or en.
    with_snapshot_values also lists what every saved snapshot sets (read from the file)."""
    from qsys_mcp import report, snapshotdata
    if os.path.exists(out_html) and not overwrite:
        raise FileExistsError(f"{out_html} exists; pass overwrite=True to replace it")
    design = designs.read(path)
    values = snapshotdata.contents(path, design) if with_snapshot_values else None
    page = report.document(design, title, lang, values)
    with open(out_html, "w", encoding="utf-8") as fh:
        fh.write(page)
    return {"path": os.path.abspath(out_html), "bytes": len(page.encode("utf-8")), "snapshot_values": bool(values)}


@tool(READ_ONLY)
def compare_designs(path_a: str, path_b: str, positions: bool = False, snapshot_values: bool = True) -> dict:
    """What changed from design A to design B: blocks added, removed or changed (class, label, Script
    Access, properties, stored values, signal names, and positions if asked), connections, snapshot
    banks, what each snapshot sets (snapshot_values, read from the files) and UCIs. Identifiers Designer
    makes up for each block are left out."""
    from qsys_mcp import report, snapshotdata
    a, b = designs.read(path_a), designs.read(path_b)
    sa = snapshotdata.contents(path_a, a) if snapshot_values else None
    sb = snapshotdata.contents(path_b, b) if snapshot_values else None
    return report.diff(a, b, positions, sa, sb)


@tool(WRITES_FILE)
def export_design(path: str, out_json: str | None = None, overwrite: bool = False) -> dict:
    """Write a saved design back as a spec, so it can be changed and built again: build_design on the
    spec gives the same design (blocks, properties that differ from the defaults, stored values with their
    positions, wires and signal names, notes and zones, snapshot banks, named controls, UCIs element by
    element), and record_snapshots with the exported "snapshots" puts its snapshot contents back. Works on
    designs made by hand in Designer. Plugin blocks carry their plugin's code, Text Controllers their
    configuration and Lua. With out_json the result is also written there (JSON)."""
    import json as _json
    from qsys_mcp import export
    out = export.export(path)
    if out_json:
        if os.path.exists(out_json) and not overwrite:
            raise FileExistsError(f"{out_json} exists; pass overwrite=True to replace it")
        with open(out_json, "w", encoding="utf-8") as fh:
            _json.dump(out, fh, ensure_ascii=False, indent=1)
        out = {"path": os.path.abspath(out_json), "components": len(out["spec"]["components"]),
               "wires": len(out["spec"].get("wires", [])), "snapshot_banks": {b: len(s["snapshots"]) for b, s in out["snapshots"].items()},
               "notes": out["notes"]}
    return out


@tool(READ_ONLY)
def read_snapshots(path: str, banks: list[str] | None = None) -> dict:
    """What every saved snapshot of a design sets, read straight from the file (no Designer window, no
    emulation): {bank: {"1": {"BLOCK.control": value}}}, numbers as numbers (gains in dB, mutes 0/1,
    selections), text as text. Works on any design, including snapshots saved on site and pulled back."""
    from qsys_mcp import snapshotdata
    out = snapshotdata.contents(path)
    return {b: v for b, v in out.items() if not banks or b in banks}


@tool(WRITES_FILE)
def make_test_uci(path: str, name: str = "Test", out_path: str | None = None, width: int = 1280, height: int = 800) -> dict:
    """Add a test UCI generated from the design: snapshot Load buttons, a meter for every level, a fader
    and mute for every gain, and the controls of Text Controllers, one page per section. Writes `path`
    in place unless out_path (a new file) is given; an existing UCI of that name is replaced."""
    from qsys_mcp import testpanel
    design = designs.read(path)
    controls = headless.run({"command": "controls", "path": os.path.abspath(path)}, headless.pick(for_file=path))["components"]
    uci = testpanel.build(design, controls, name, width, height)
    ops = ([{"op": "remove_uci", "name": name}] if any(u["name"] == name for u in design.get("ucis", [])) else []) +           [{"op": "add_uci", "uci": uci}]
    res = designs.edit(path, ops, out_path)
    return {"path": res["path"], "uci": name, "pages": [p["name"] for p in uci["pages"]],
            "elements": sum(len(p["elements"]) for p in uci["pages"])}


@tool(WRITES_FILE)
def make_room_uci(path: str, name: str = "Salle", out_path: str | None = None, roles: dict | None = None,
                  logo: str | None = None, lang: str = "fr", width: int = 1280, height: int = 800) -> dict:
    """Add the UCI a room's users touch, generated from the design: Home with the room modes (a snapshot
    bank's Load buttons), the mic mute and the room volume; Audio with each volume when there are several;
    Camera with the camera presets (a second bank) and privacy; page tabs when there are several pages; an
    optional logo (image file). What is what is found in the design, or given in roles:
    {"modes": {"controller": "...", "labels": [...]}, "volumes": [...], "mic_mute": "...",
     "camera": {"controller": "...", "labels": [...]}, "privacy": {"component": "...", "control": "..."}}.
    lang fr or en. Writes `path` in place unless out_path (a new file); a UCI of that name is replaced."""
    from qsys_mcp import roompanel
    design = designs.read(path)
    uci = roompanel.build(design, name, width, height, roles, os.path.abspath(logo) if logo else None, lang)
    ops = ([{"op": "remove_uci", "name": name}] if any(u["name"] == name for u in design.get("ucis", [])) else []) +           [{"op": "add_uci", "uci": uci}]
    res = designs.edit(path, ops, out_path)
    return {"path": res["path"], "uci": name, "pages": [p["name"] for p in uci["pages"]],
            "elements": sum(len(p["elements"]) for p in uci["pages"]), "roles": roompanel.roles(design, roles)}


@tool(READ_ONLY)
def read_design(path: str, components: list[str] | None = None, sections: list[str] | None = None) -> dict:
    """Read a saved .qsys back: core, USB, inventory, pages, every component (class, name, Script Access,
    properties, stored values with positions, pins and their signal names), wires, UCIs, schematic
    notes and group boxes, and snapshot banks (contents, controller, which snapshots hold data). Uses
    the Designer version that saved the file. Filter with components=[names] and sections (any of
    properties, values, pins, wires, ucis, graphics) for big designs. Works on any design, not only
    ones built here."""
    d = designs.read(path)
    return designs.summarise(d, components, set(sections) if sections else None)


@tool(READ_ONLY)
def check_design(path: str, paths: list[dict] | None = None, allow_unconnected: list[str] | None = None) -> dict:
    """Static checks on a saved design: every wire and signal name really connected in Designer (not only
    drawn), unique names, unconnected pins, stored values have positions,
    and signal-path rules over the actual wiring, e.g.
    {"from": "FLEX_IN.out.3", "to": "USB_TX_CONF", "expect": false, "via": [...], "name": "..."}.
    'to' can be a component or a pin. An AEC's Reference input counts as subtracted, not passed on.
    allow_unconnected lists pins or components whose spare pins are intended."""
    return designs.check(designs.read(path), paths, allow_unconnected)


@tool(WRITES_FILE)
async def deliver_design(path: str, spec: dict | None = None, overwrite: bool = False, in_designer: bool = True,
                         steps: list[dict] | None = None, auto_scenarios: bool = True, paths: list[dict] | None = None,
                         allow_unconnected: list[str] | None = None, roles: dict | None = None,
                         designer_version: str | None = None, spec_dir: str | None = None,
                         discard_changes: bool = False) -> dict:
    """Build a design (when spec is given) and prove it works, in one call; use this instead of chaining
    build_design, read_design, check_design, audit_design, designer_check and run_scenario. Stages:
    wires really connected and path rules (`paths`, as in check_design); audit (feedback, echo loops, AEC
    reference, gain structure, in every saved snapshot; `roles` as in audit_design); every UCI control and
    every block and control a Text Controller's Lua uses exists, with Script Access for scripts. With
    in_designer: Designer's Check Design, then emulation of a test copy where every stored value must come
    up as stored, every saved snapshot must recall what it holds (auto_scenarios) and `steps` (as in
    run_scenario) must pass. Returns verdict "ok" or "to fix", findings sorted blocking > warning > info,
    and what to do next. Writes `path` only when building (overwrite as in build_design)."""
    from qsys_mcp import delivery
    return await delivery.deliver(designer, emulator, path, spec, overwrite, designer_version, spec_dir, paths,
                                  allow_unconnected, roles, steps, auto_scenarios, in_designer, discard_changes)


# ---- Running designs in Designer ----------------------------------------------------------

toolset("designer")

@tool(READ_ONLY)
def designer_status() -> dict:
    """Is Designer running, which design is open (and with which version), unsaved changes, and
    whether it's emulating. Lists any other Designer windows."""
    return designer.status()


@tool(APP)
def open_design(path: str, discard_changes: bool = False) -> dict:
    """Open a .qsys file in the Designer version that saved it. A Designer these tools opened before is closed
    first (emulation is stopped); a Designer the user opened is never touched. If the tools' own design has
    unsaved changes, nothing is closed and this fails, unless discard_changes=True: only pass that when the
    user said the changes don't matter. Stopping emulation counts as a change (Designer records the run's
    values). Fails if a Designer the user opened is emulating (the emulator can only run once)."""
    return designer.open_design(path, discard_changes)


@tool(APP)
def close_design(discard_changes: bool = False, include_others: bool = False) -> dict:
    """Close the Designers these tools opened (stopping emulation first). include_others=True also closes
    the ones the user opened: only when they asked for it. Fails without closing anything if a design has
    unsaved changes, unless discard_changes=True (only when the user agreed)."""
    return {"closed": designer.close_designs(discard_changes, include_others)}


@tool(APP)
async def emulate_design(path: str, test_copy: bool = True, discard_changes: bool = False) -> dict:
    """Open a design and start Designer's emulator, ready for the qrc_* tools. By default this emulates a
    test copy (in the cache folder) with every block's Script Access set to All, so QRC can see everything;
    the original file is not touched. test_copy=False emulates the file itself, with its real access
    settings. Closes the Designer these tools opened before, never the user's (see open_design)."""
    return await runtime.emulate(designer, emulator, path, test_copy, discard_changes)


@tool(APP_SAFE)
def stop_emulation() -> dict:
    """Stop emulating (File > Disconnect)."""
    return designer.stop()


@tool(WRITES_FILE)
async def calibrate_values(path: str, discard_changes: bool = False) -> dict:
    """Measure every stored numeric value on the engine and fix its stored position in the file
    (positions are what the engine applies at startup). Emulates a test copy, sets each value over QRC,
    reads the engine's position, patches the original file, then restarts on the patched file and
    confirms each value comes up as stored, reporting any linked controls. Measured positions are cached
    for future builds. Changes the file's stored positions only; closes the Designer these tools opened before, never the user's."""
    return await runtime.calibrate(designer, emulator, path, discard_changes)


@tool(WRITES_FILE)
async def record_snapshots(path: str, snapshots: dict, discard_changes: bool = False) -> dict:
    """Fill the snapshot banks of a design (built with spec.snapshot_banks). Snapshot contents are written
    by the engine, so this emulates a test copy, sets the controls of each snapshot over QRC, presses the
    bank's Save button, saves the copy and copies the banks' saved data into `path`. snapshots:
    {"BANK": {"controller": "CODE_NAME", "snapshots": {"1": [{"component", "control", "value"}], ...}}}.
    Only the listed banks change in `path`; closes the Designer these tools opened before, never the user's."""
    return await runtime.record_snapshots(designer, emulator, path, snapshots, discard_changes)


@tool(APP)
async def run_scenario(path: str, steps: list[dict], discard_changes: bool = False, keep_running: bool = False) -> dict:
    """Test a design's logic in emulation with a scripted scenario, on a test copy (the file isn't
    changed). Steps run in order, each with one action:
    {"set": {"component", "control", "value"}}, {"load": {"controller", "snapshot": 3}}, {"wait": 1.5},
    {"expect": {"component", "control", "value" or "string", "tolerance"?}}, plus an optional "label".
    Returns every expectation with what the engine had, and stops emulating unless keep_running.
    Emulation has no audio: it tests control state, not sound."""
    return await runtime.run_scenario(designer, emulator, path, steps, discard_changes, keep_running)


@tool(APP_SAFE)
async def learn_block_sizes(path: str, discard_changes: bool = False) -> dict:
    """Let Designer draw a design once (on a test copy) and remember the real size of each kind of
    block, so automatic layout (spec "layout") spaces blocks exactly. Closes the Designer these tools opened before, never the user's."""
    return await runtime.learn_block_sizes(designer, emulator, path, discard_changes)


@tool(READ_ONLY)
def list_dialogs() -> list[dict]:
    """Dialogs Designer has open (title, text, buttons), e.g. after emulate_design."""
    return designer.dialogs()


@tool(APP)
def dialog_button(button: str) -> str:
    """Press a button in Designer's open dialog ('OK', 'Yes', 'Cancel', "Don't Save" ...)."""
    designer.press(button)
    return f"Pressed {button!r}"


@tool(READ_ONLY, image=True)
def screenshot(view: str | None = None, name: str | None = None, page: str | None = None,
               save_to: str | None = None) -> Image:
    """Picture of the Designer window, drawn from the window itself: Designer can stay behind other
    windows. The image is sent to the model. view='schematic' (name = page title) or view='uci' (name =
    UCI, optional page) first shows that page fitted to the window; opening a page other than the one
    shown, or a UCI, clicks Designer's Design Elements panel (no UI Automation there), so Designer is
    brought to the front for that click. preview_design draws a page without Designer at all.
    In Designer 10.5 the View zoom commands don't reach the UCI editor, so a UCI shows at 100 %.
    save_to also writes the PNG to that path."""
    if view:
        designer.show_view(view, name or "", page)
    data = designer.screenshot()
    if save_to:
        with open(save_to, "wb") as fh:
            fh.write(data)
    return Image(data=data, format="png")


@tool(READ_ONLY, image=True, group="design")
def preview_design(path: str, view: str = "schematic", name: str | None = None, page: str | None = None,
                   save_to: str | None = None) -> Image:
    """Picture of a schematic page (view='schematic', name = page title, default the first) or a UCI page
    (view='uci', name = UCI, page) drawn from the saved file, without Designer: blocks with their labels,
    pins and signal names, wires (links made by signal name only are shown as their names), group boxes
    and notes; UCI buttons, faders, meters, knobs, LEDs, texts and group boxes. Close to Designer's
    drawing, not identical (pins are spread evenly): for checking a layout. save_to also writes the PNG."""
    from qsys_mcp import layout, preview
    design = designs.read(path)
    if view == "schematic":
        data = preview.schematic(design, name, layout.load_sizes(headless.pick(for_file=path)))
    elif view == "uci":
        data = preview.uci(design, name, page)
    else:
        raise ValueError("view must be 'schematic' or 'uci'")
    if save_to:
        with open(save_to, "wb") as fh:
            fh.write(data)
    return Image(data=data, format="png")


@tool(READ_ONLY, image=True, group="design")
def preview_panel(uci: dict, page: str | None = None) -> Image:
    """Picture of a UCI written as in a spec (make_room_panel's `uci`, or one of spec.ucis), before it is
    built: look at it, fix what looks wrong, then build. Same drawing as preview_design."""
    from qsys_mcp import preview
    return Image(data=preview.uci({"ucis": [uci]}, None, page), format="png")


@tool(APP_SAFE)
def designer_check(path: str | None = None, discard_changes: bool = False) -> dict:
    """Run Designer's own File > Check Design on the open design (or open `path` first) and report
    errors, warnings and the licences the design needs; passed is true when no error was reported.
    Complements check_design, which checks the saved file statically."""
    if path:
        designer.open_design(path, discard_changes)
    return designer.check_design()


# ---- Lua -----------------------------------------------------------------------------------

toolset("lua")

@tool(READ_ONLY)
def lua_test(steps: list[dict], code: str | None = None, controls: list[dict] | None = None,
             path: str | None = None, component: str | None = None, plugin_file: str | None = None,
             properties: dict | None = None, http: list[dict] | None = None, system: dict | None = None,
             auto_connect: bool = True) -> dict:
    """Run a Text Controller script, or a plugin's code, outside Designer in a real Lua interpreter,
    against simulated Controls, Component.New, Timer (simulated clock), NamedControl, TcpSocket,
    UdpSocket, HttpClient, require("rapidjson") / require("json"), System, Design, Notifications, Uci,
    Crypto (Base64) and print. Give `code` and its `controls` (as in a spec's text_controller), or `path` +
    `component` to take both from a design, or `plugin_file` (.qplug) with optional `properties`: the
    plugin's design-time functions run first (properties, controls, layout: layout entries without a
    control are reported), then its runtime code. Steps: {"set": {"control" | "component"+"control",
    "value"}}, {"advance": seconds}, {"socket": {"to": "host:port", "data": "..." | "event": "Closed"}},
    {"udp": {"data", "address", "port"}}, {"notify": {"name", "data"}}, {"expect": {..., "value" | "string"}}
    or {"expect": {"sent": "PWR ON\r", "to": "host:port"}}, {"expect": {"connected": true}},
    {"expect": {"request": "GET http://..."}}, {"expect": {"uci": "Panel", "page": "Home"}}, each with an
    optional "label". http: simulated replies [{"url", "method"?, "code"?, "data" (text or object)}].
    system: System fields, e.g. {"IsEmulating": false}. Needs Lua 5.3/5.4 (QSYS_LUA or lua on PATH)."""
    import json as _json
    from qsys_mcp import luatest
    plugin = False
    if plugin_file:
        code = Path(plugin_file).read_text(encoding="utf-8")
        plugin, controls = True, []
    elif path:
        if not component:
            raise ValueError("give component with path")
        c = next((c for c in designs.read(path)["components"] if c["name"] == component), None)
        if c is None:
            raise ValueError(f"no component {component} in {path}")
        code = code or c["values"].get("code", {}).get("string", "")
        if controls is None:
            specs = _json.loads(c["properties"].get("config") or "{}").get("ControlSpecs", [])
            controls = [{"name": x["Name"], "count": int(x.get("Count", 1)), "min": x.get("Min", 0),
                         "max": x.get("Max", 1), "type": str(x.get("ControlType", "")).lower()} for x in specs]
    if not code:
        raise ValueError("no Lua code to test")
    return luatest.run(code, controls or [], steps, http=http, system=system, plugin=plugin, properties=properties,
                       auto_connect=auto_connect)


@tool(READ_ONLY)
def lua_check(code: str) -> dict:
    """Syntax-check Lua (Q-SYS uses Lua 5.3) and flag common Q-SYS scripting mistakes."""
    return lua.check_syntax(code)


@tool(ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
def new_plugin(name: str, category: str = "Custom", author: str = "", description: str = "") -> str:
    """Scaffold a .qplug (TCP device driver template) in Documents/QSC/Q-Sys Designer/Plugins.
    Never overwrites an existing plugin."""
    return str(lua.scaffold_plugin(name, category, author, description))


# ---- QRC (runtime) -------------------------------------------------------------------------

toolset("live")

@tool(APP_SAFE)
async def qrc_connect(host: str = "127.0.0.1", port: int = 1710, allow_changes: bool = False,
                      user: str | None = None, password: str | None = None) -> dict:
    """Point the qrc_* tools at a Core (default: Designer's emulator on this PC). A Core gets one session,
    logged on once and kept open (NoOp keep-alive, reconnects by itself). Credentials for a Core with access
    control: QSYS_QRC_USER / QSYS_QRC_PASSWORD, or user/password here only if the user typed them for this.
    On a real Core the qrc_* tools only read unless allow_changes=True, which the user must have asked for:
    it changes a live system. Emulation tools keep using the local emulator whatever this is set to."""
    global qrc, live_changes_allowed
    await qrc.close()
    qrc = _qrc_client(host, port, user, password)
    live_changes_allowed = bool(allow_changes) and host not in LOCAL_HOSTS
    status = await qrc.status()
    return {"host": host, "port": port, "real_core": host not in LOCAL_HOSTS,
            "changes_allowed": live_changes_allowed or host in LOCAL_HOSTS, "session": qrc.info(), "status": status}


@tool(APP_SAFE)
async def qrc_disconnect() -> dict:
    """Close the session with the Core and point the qrc_* tools back at Designer's emulator on this PC,
    read and write (changes to a real Core need qrc_connect with allow_changes again)."""
    global qrc, live_changes_allowed
    was = qrc.host
    await qrc.close()
    qrc = _qrc_client("127.0.0.1", 1710)
    live_changes_allowed = False
    return {"disconnected_from": was, "now": "127.0.0.1:1710 (emulator)"}


@tool(LIVE_READ)
async def qrc_status() -> Any:
    """Engine status of the emulating or running design: design name and code, state (Active, Standby,
    Idle), platform, whether it's redundant or an emulator, its status code and text, and the session
    (connected, reconnects, last EngineStatus the Core pushed)."""
    st = await qrc.status()
    out = dict(st) if isinstance(st, dict) else {"status": st}
    if isinstance(st, dict):
        out["summary"] = {"design": st.get("DesignName"), "state": st.get("State"), "redundant": st.get("IsRedundant"),
                          "emulator": st.get("IsEmulator"), "ok": (st.get("Status") or {}).get("Code") == 0,
                          "status": (st.get("Status") or {}).get("String")}
    out["session"] = qrc.info()
    return out


@tool(LIVE_READ)
async def qrc_list_components() -> Any:
    """Components visible over QRC (Script Access External or All)."""
    return await qrc.components()


def _is_meter(c: dict) -> bool:
    return c.get("Direction") == "Read" and c.get("Type") in ("Float", "Integer") or \
        any(w in c.get("Name", "").lower() for w in ("meter", "peak", "rms", "level"))


@tool(LIVE_READ)
async def qrc_get(component: str | None = None, controls: list[str] | None = None, named: list[str] | None = None,
                  meters_only: bool = False) -> Any:
    """Read controls on the running design. A component's controls (all, or only `controls`), with value,
    string, position and range; or Named Controls by name (`named`). meters_only keeps a component's
    read-only numeric controls and meters (levels in dB), e.g. to check a signal is there."""
    if named:
        return await qrc.named_get(named)
    if not component:
        raise ValueError("give a component, or named controls")
    if controls and not meters_only:
        return await qrc.get(component, controls)
    res = await qrc.controls(component)
    if meters_only:
        res = {**res, "Controls": [c for c in res.get("Controls", []) if _is_meter(c)
                                   and (not controls or c["Name"] in controls)]}
    return res


@tool(LIVE_WRITE)
async def qrc_set(component: str | None = None, controls: list[dict] | None = None, named: str | None = None,
                  value: Any = None, position: float | None = None, ramp: float | None = None) -> Any:
    """Set controls on the running design. Component controls in one call: component + controls, each
    {"name", "value" or "position" (0..1), "ramp"? (seconds)}. Or one Named Control: named + value (or
    position) and an optional ramp. On a real Core this changes a live system (needs allow_changes)."""
    _check_write()
    if named:
        return await qrc.named_set(named, value, ramp, position)
    if not component or not controls:
        raise ValueError("give component and controls, or named and value")
    return await qrc.set_many(component, controls)


@tool(LIVE_WRITE)
async def qrc_snapshot(bank: str, number: int, action: str = "load", ramp: float | None = None) -> Any:
    """Recall (action "load", optional ramp in seconds) or save (action "save") snapshot `number` of a
    snapshot bank, by the bank's name, without a Snapshot Controller. Saving overwrites that snapshot on
    the engine. On a real Core both change a live system (needs allow_changes)."""
    _check_write()
    if action == "load":
        return await qrc.snapshot_load(bank, number, ramp)
    if action == "save":
        return await qrc.snapshot_save(bank, number)
    raise ValueError("action must be load or save")


@tool(LIVE_WRITE)
async def qrc_mixer(mixer: str, what: str, value: Any, inputs: str | None = None, outputs: str | None = None,
                    ramp: float | None = None) -> Any:
    """Set many mixer controls in one call. what: crosspoint_gain, crosspoint_mute, crosspoint_delay,
    crosspoint_solo, input_gain, input_mute, input_solo, output_gain, output_mute. inputs / outputs are
    QRC selectors: "1", "1 3 5", "1-4", "*" (all), "!2" (all but 2). Gains in dB, mutes true/false,
    ramp in seconds for gains and delays. On a real Core this changes a live system (needs allow_changes)."""
    _check_write()
    return await qrc.mixer_set(mixer, what, value, inputs, outputs, ramp)


@tool(LIVE_READ)
async def qrc_watch(controls: list[str], component: str | None = None, seconds: float = 3.0,
                    interval: float = 0.25) -> Any:
    """Watch controls over time, e.g. to confirm a script ramps a gain or a meter moves. On a Core this
    uses a change group (the engine sends only what changed: initial values, then each change with its
    time); on the emulator it samples Component.Get. Without component, `controls` are Named Controls."""
    return await qrc.watch_changes(component, controls, min(seconds, 30), max(interval, 0.05))


# ---- A real Core -----------------------------------------------------------------------------

toolset("core")

@tool(LIVE_WRITE)
async def save_snapshot_live(controller: str, number: int, values: list[dict] | None = None) -> dict:
    """On the Core the qrc_* tools point at: optionally set controls ({"component", "control", "value"}),
    then press the Snapshot Controller's Save for that number, so the snapshot holds the current state
    (e.g. camera positions on site). The snapshot is saved on that Core; to bring it into the design file,
    load the design from the Core in Designer and save it. Needs allow_changes on a real Core."""
    _check_write()
    for v in values or []:
        await qrc.set(v["component"], v["control"], v["value"])
    await qrc.set(controller, f"save_{number}", 1)
    return {"host": qrc.host, "controller": controller, "saved": number, "values_set": len(values or [])}


@tool(LIVE_READ)
async def compare_with_core(path: str, components: list[str] | None = None) -> dict:
    """Compare the Core the qrc_* tools point at (qrc_connect; the emulator by default) with a design file:
    which design it runs (name and code), and every stored value of the file against the control on the
    Core. Read only. Blocks whose Script Access keeps QRC out are listed, not compared."""
    from qsys_mcp import live
    return await live.compare(qrc, designs.read(path), components)


@tool(WRITES_FILE)
def crestron_plan(out_path: str | None = None, config: dict | None = None, spec: dict | None = None,
                  component: str = "ROOM_CONTROL", core_ip: str = "", core_id: str = "1",
                  first_digital: int = 1, first_analog: int = 1) -> dict:
    """The Crestron side of a room for the QscQsys modules (SIMPL Windows): one Qsys Generic Boolean Component
    Control per room-logic button (modes, sources, mic mute, walls, switches, devices), one Qsys Fader per
    volume, the Qsys Core module, a join plan for the panel, and the Script Access the blocks need. Give the
    room logic config, or a spec holding one (component names it). The Crestron panel presses the same
    buttons as the Q-SYS panel, so the room's rules stay in Q-SYS. out_path: also writes the plan as a
    Markdown page (refuses an existing file). Put "crestron": true in the room_logic so deliver_design opens
    the volume blocks to QRC."""
    from qsys_mcp import crestron
    if config is None and spec:
        found = [c for c in spec.get("components", []) if "room_logic" in c and (c.get("name") or "ROOM_CONTROL") == component]
        if not found:
            raise ValueError(f"no room_logic component named {component!r} in the spec")
        config = found[0]["room_logic"]
    if config is None:
        raise ValueError("give config (a room logic) or spec")
    p = crestron.plan(config, component, core_ip, core_id, first_digital, first_analog)
    if out_path:
        out_path = os.path.abspath(out_path)
        if os.path.exists(out_path):
            raise FileExistsError(f"{out_path} exists")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(crestron.markdown(p, config.get("name", "")))
        p["written"] = out_path
    return p


@tool(LIVE_WRITE)
async def site_check(path: str, spec: dict | None = None, listen_seconds: float = 0, run_modes: bool = False) -> dict:
    """On site, against the real Core the qrc_* tools point at (qrc_connect first): what the emulator can't
    show. The Core runs this design and is Active; the I/O hardware settings (Flex outputs enabled, phantom,
    preamp gains) are the file's; with listen_seconds, every meter of the I/O blocks is watched that long
    (have someone speak in each mic and play each source meanwhile) and reported silent / ok / hot /
    clipping; with run_modes, every room-logic mode is pressed and what it sets is read back on the Core
    (this changes the live room, so it needs qrc_connect(..., allow_changes=True), which the user must have
    asked for). spec: the spec the design was built from, for the room logic's expected states; without it
    only the mode buttons are checked. Returns findings and a verdict."""
    from qsys_mcp import live
    design = designs.read(path)
    logics = []
    if run_modes:
        _check_write()
        if spec:
            logics = [(c.get("name") or "ROOM_CONTROL", c["room_logic"]) for c in spec.get("components", []) if "room_logic" in c]
        else:
            for c in design["components"]:
                tc = c.get("text_controller") or {}
                modes = [x["name"] for x in tc.get("controls", []) if str(x.get("name", "")).startswith("Mode_")]
                if modes:
                    logics.append((c["name"], {"modes": [{"name": m[5:]} for m in modes]}))
    return await live.site_check(qrc, design, listen_seconds, run_modes, logics)


@tool(LIVE_WRITE)
async def pull_core_snapshots(path: str, banks: list[str] | None = None, numbers: list[int] | None = None,
                              out_path: str | None = None, discard_changes: bool = False) -> dict:
    """Bring snapshots made on site (camera positions, levels) back from the Core the qrc_* tools point
    at: each snapshot of the design's banks is recalled in turn and its controls read, then the controls
    are put back as they were. This recalls snapshots on a live system, so on a real Core it needs
    qrc_connect(..., allow_changes=True), which the user must have asked for. Only blocks QRC can reach
    (Script Access External or All) are read. With out_path, a copy of the design is written there with
    those snapshots recorded into it (in emulation) and read back. Snapshots never saved are listed as empty."""
    from qsys_mcp import live, snapshotdata
    _check_write()
    design = designs.read(path)
    pulled = await live.pull_snapshots(qrc, design, banks, numbers)
    out = {"core": qrc.host, "banks": pulled}
    if out_path:
        out_path = os.path.abspath(out_path)
        if out_path == os.path.abspath(path):
            raise ValueError("give out_path a new file: the design itself is kept as it is")
        import shutil
        shutil.copyfile(path, out_path)
        todo = {b: {"controller": r["controller"], "snapshots": r["snapshots"]} for b, r in pulled.items() if r["snapshots"]}
        rec = await runtime.record_snapshots(designer, emulator, out_path, todo, discard_changes) if todo else {}
        out["written"] = {"path": out_path, "recorded": rec.get("copied_into_design"), "problems": rec.get("problems"),
                          "read_back": snapshotdata.contents(out_path)}
    return out


@tool(LIVE_READ)
def find_cores(seconds: float = 5.0) -> dict:
    """The Q-SYS Cores (and other Q-SYS devices) announcing themselves on this PC's networks during
    `seconds`: name, model, addresses, primary or not. Only listens. A design reaches the Core whose name
    is the design's Core name, so this is the check before send_to_core. Windows may ask once whether
    Python may receive on the network."""
    from qsys_mcp import discovery
    devices = discovery.listen(seconds)
    return {"cores": discovery.cores(devices), "other_devices": [d for d in devices if d not in discovery.cores(devices)],
            "listened_s": seconds}


@tool(APP_SAFE)
def send_to_core(path: str, confirm: bool = False, discard_changes: bool = False, wait: float = 60,
                 check_network: bool = True) -> dict:
    """Open a design in Designer and run File > Save to Core & Run: the Core named in the design gets
    it and runs it, replacing what it runs. Only with confirm=True, which the user must have asked for.
    Designer finds the Core by the design's Core name; a login, a choice of Core or a confirmation it
    asks for is returned (list_dialogs / dialog_button), never answered here, and credentials are the
    user's to type. If no Core answers within `wait` seconds the request is cancelled and that is said.
    check_network first listens for Cores (find_cores) and stops if none has the design's Core name."""
    if not confirm:
        raise ValueError("Sending a design replaces what the Core runs: ask the user, then call again with confirm=True.")
    core_name = designs.read(path).get("core", {}).get("name")
    heard = None
    if check_network:              # a Core named otherwise would keep Designer searching: say it now
        from qsys_mcp import discovery
        heard = discovery.cores(discovery.listen(4.0))
        if heard and core_name not in [d["name"] for d in heard]:
            raise ValueError(f"The design's Core is named {core_name!r}, but the Cores on the network are "
                             f"{[d['name'] for d in heard]}. Rename the design's Core (edit_design op rename_inventory) "
                             "to the one it should run on, then send again.")
    opened = designer.open_design(path, discard_changes)
    return {"opened": opened, "core_name": core_name, "cores_heard": heard, **designer.send_to_core(wait)}


@tool(APP_SAFE)
def load_from_core(confirm: bool = False, wait: float = 60) -> dict:
    """File > Load from Core & Connect in Designer: the design running on a Core opens connected, with the
    snapshots saved on site. Save it from Designer (File > Save As) under a new name, then read_snapshots
    or compare_designs work on that file. Only with confirm=True (it connects Designer to a live system);
    the choice of Core and any login are shown as dialogs for the user."""
    if not confirm:
        raise ValueError("Connecting Designer to a Core goes live: ask the user, then call again with confirm=True.")
    return designer.load_from_core(wait)


# ---- Assisted EQ -----------------------------------------------------------------------------

toolset("measure")

EQ_DIR = os.path.join(os.path.expanduser("~"), "Documents", "Q-SYS EQ")
PLAYS_SOUND = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
_eq_locks: dict = {}
_eq_busy: set = set()


def _eq_lock(path: str):
    """One lock per session file: the phone page's requests and the tools change it from several threads."""
    import threading
    return _eq_locks.setdefault(os.path.abspath(path), threading.RLock())


def _session(path: str) -> dict:
    from qsys_mcp import measure
    return measure.load(path)


def _take_settings(s: dict, level_dbfs: float | None = None, seconds: float | None = None,
                   repeats: int | None = None) -> dict:
    """The sweep train's settings, kept in the session (the analysis must use the same), checked every time:
    the level stays between -80 and -10 dBFS whatever the file says."""
    import math as _m
    p = s.setdefault("phone", {})
    p.setdefault("level_dbfs", -40.0)
    p.setdefault("seconds", 6.0)
    p.setdefault("repeats", 3)
    p.setdefault("lead_s", 3.0)
    p.setdefault("gap_s", 2.0)
    p.setdefault("f1", max(20.0, float(s.get("speaker_low_hz", 60.0)) / 2))
    if level_dbfs is not None:
        p["level_dbfs"] = level_dbfs
    if seconds is not None:
        p["seconds"] = seconds
    if repeats is not None:
        p["repeats"] = repeats
    lvl = float(p["level_dbfs"])
    if not _m.isfinite(lvl) or lvl > -10 or lvl < -80:
        raise ValueError("level_dbfs must be between -80 and -10 dBFS: raise the amp or the Q-SYS gain instead")
    if not (2 <= float(p["seconds"]) <= 15 and 1 <= int(p["repeats"]) <= 5 and 20 <= float(p["f1"]) <= 200):
        raise ValueError("seconds 2-15, repeats 1-5")
    return p


def _train(p: dict):
    from qsys_mcp import measure
    sw, _ = measure.sweep(float(p["seconds"]), f1=float(p["f1"]), level_db=float(p["level_dbfs"]))
    return measure.train(sw, int(p["repeats"]), gap_s=float(p["gap_s"]), lead_s=float(p["lead_s"]))


def _analyze(p: dict, x=None, fs=None, path=None) -> dict:
    from qsys_mcp import measure
    args = (float(p["level_dbfs"]), float(p["seconds"]), int(p["repeats"]))
    kw = {"gap_s": float(p["gap_s"]), "f1": float(p["f1"])}
    if path:
        return measure.from_recording(path, *args, lead_s=float(p["lead_s"]), **kw)
    return measure.analyze(x, fs, *args, **kw)


def _keep_take(s: dict, position: str, out: dict, mic: str, french: bool = False) -> dict:
    """Store a take, or say why not and move the level for the next try. A take made while this session's
    correction is applied is a check (kept apart): mixing it with the others would fit the EQ on itself."""
    p, q, why = s["phone"], out["quality"], out.get("problem")
    if position not in {x["name"] for x in s.get("positions", [])} and s.get("positions"):
        raise ValueError(f"unknown position {position}")
    if why:
        if why == "clipped":
            p["level_dbfs"] = max(-80.0, p["level_dbfs"] - 6)
            why = (f"saturé : je baisse de 6 dB ({p['level_dbfs']:g} dBFS), refais la mesure" if french else
                   f"clipped: the level goes down 6 dB ({p['level_dbfs']:g} dBFS), measure again")
        elif why.startswith("too quiet"):
            if p["level_dbfs"] <= -16:
                p["level_dbfs"] += 6
                why = (f"trop faible : je monte de 6 dB ({p['level_dbfs']:g} dBFS), refais la mesure" if french else
                       f"too quiet: the level goes up 6 dB ({p['level_dbfs']:g} dBFS), measure again")
            else:
                why = ("trop faible même au niveau maximum prévu : monte le volume de la salle, puis refais" if french
                       else "too quiet at the highest level allowed: raise the room's volume, then measure again")
        elif french:
            why = FRENCH_PROBLEMS.get(why.split(":")[0], why)
        return {"kept": False, "advice": why, **q}
    entry = {"name": position, **out["curve"], **q, "mic": mic}
    if (s.get("applied") or {}).get(s.get("eq_component")):
        s["checks"] = [c for c in s.get("checks", []) if c["name"] != position] + [entry]
        return {"kept": True, "check": True, **q,
                "note": ("mesure de contrôle, faite avec l'égalisation appliquée" if french
                         else "check measurement, made with the correction applied: kept apart from the fit")}
    s["curves"] = [c for c in s["curves"] if c.get("name") != position] + [entry]
    s["proposal"] = None                                   # computed without this take: compute again
    return {"kept": True, **q}


FRENCH_PROBLEMS = {
    "the mic records at": "le micro enregistre en basse qualité (casque Bluetooth ?) : utilise le micro du téléphone",
    "recording too short": "enregistrement trop court",
    "sweeps not heard where expected": "balayage pas entendu : le son sort-il bien dans la salle (sortie du PC, gains et mutes du Q-SYS) ?",
    "no silence before the first sweep": "l'enregistrement a commencé trop tard",
    "the takes differ": "les passages diffèrent (bruit, mouvement, coupure) : refais la mesure dans le silence",
}


@tool(WRITES_FILE)
def eq_session(zone: str, eq_component: str, width_m: float, depth_m: float, positions: int = 6,
               speakers: list[dict] | None = None, speaker_low_hz: float = 60.0, folder: str | None = None) -> dict:
    """Start an assisted EQ of one zone: the parametric EQ block that feeds its speakers (eq_component), the
    zone's size and how many listening positions to measure (3 for a small room, 6-8 for a big one), its
    speakers ({"x_m", "y_m"} from the front-left corner, the front being the screen's wall: points keep
    1.5 m away). The EQ's bands that are on (a preset) stay as they are; the correction uses the free ones.
    Returns the session file and the positions. Measure each with eq_measure (a mic on this PC), eq_play +
    eq_import (a recorder) or eq_add_curve, then eq_fit. Simplest with a phone: eq_phone."""
    from qsys_mcp import measure
    folder = folder or EQ_DIR
    os.makedirs(folder, exist_ok=True)
    path = measure.session_path(folder, zone)
    if os.path.exists(path):
        raise FileExistsError(f"{path} exists: carry on with it, or delete it to start over")
    s = {"zone": zone, "eq_component": eq_component, "size_m": [width_m, depth_m], "speaker_low_hz": speaker_low_hz,
         "speakers": speakers or [], "count": positions,
         "positions": measure.grid(width_m, depth_m, positions, speakers=speakers), "curves": []}
    _take_settings(s)
    measure.save(path, s)
    return {"session": path, "positions": s["positions"],
            "next": "put the mic at ear height (1.2 m seated) on each position in turn and measure it"}


@tool(READ_ONLY)
def eq_audio_devices() -> list:
    """This PC's sound devices (needs sounddevice): the output that feeds Q-SYS (USB audio bridge, Dante Via,
    a sound card into a Flex input) and the measurement mic's input."""
    from qsys_mcp import measure
    return measure.devices()


@tool(PLAYS_SOUND)
def eq_measure(session: str, position: str, output_device: str | int | None = None,
               input_device: str | int | None = None, level_dbfs: float | None = None,
               calibration_file: str | None = None) -> dict:
    """Play the sweeps from this PC into Q-SYS and record a mic plugged into this PC at one position (about
    30 s). PLAYS SOUND IN THE ROOM: warn the people there. The level starts at -40 dBFS and moves by 6 dB by
    itself when a take is too quiet or clipped (never above -10); a take without the sweeps, noisy or
    uneven is refused and not kept. calibration_file: the mic's (UMIK-style) calibration."""
    from qsys_mcp import measure
    with _eq_lock(session):
        s = _session(session)
        p = _take_settings(s, level_dbfs)
        measure.save(session, s)
    rec = measure.play_record(_train(p), output_device, input_device)
    out = _analyze(p, rec, measure.FS)
    if not out.get("problem") and calibration_file:
        out["curve"] = measure.calibrate(out["curve"], measure.load_calibration(calibration_file))
    with _eq_lock(session):
        s = _session(session)
        _take_settings(s)
        r = _keep_take(s, position, out, "pc")
        measure.save(session, s)
    left = [x["name"] for x in s["positions"] if x["name"] not in {c["name"] for c in s["curves"]}]
    return {**r, "measured": len(s["curves"]), "left": left}


@tool(PLAYS_SOUND)
def eq_play(session: str, output_device: str | int | None = None, level_dbfs: float | None = None) -> dict:
    """For a recorder (a phone's Voice Memos, any app recording WAV) used as the mic: play 3 s of silence then
    the sweep 3 times from this PC into Q-SYS (about 27 s). PLAYS SOUND IN THE ROOM. Tell the user to start
    recording at the position BEFORE this call and to stop after it returns; then eq_import reads the file.
    Simpler with a phone: eq_phone (everything on one page)."""
    from qsys_mcp import measure
    with _eq_lock(session):
        s = _session(session)
        p = _take_settings(s, level_dbfs)
        measure.save(session, s)
    sig = _train(p)
    measure.play(sig, output_device)
    return {"played_s": round(len(sig) / measure.FS, 1), "next": "stop the recording, send the file to this PC, eq_import"}


@tool(WRITES_FILE)
def eq_import(session: str, position: str, file: str) -> dict:
    """Read a recording of eq_play made at one position (WAV; m4a / caf / mp3 too with PyAV, in the
    [measure] extra). file can be a folder (Downloads, iCloud Drive): its newest recording is read. The
    sweeps are found where they were played, deconvolved and combined; a recording without them, clipped,
    noisy or uneven is refused (with what to do: the level for the next eq_play moves by 6 dB by itself).
    The curve is marked as a phone measurement, which eq_fit treats with care."""
    from qsys_mcp import measure
    if os.path.isdir(file):
        audio = [os.path.join(file, n) for n in os.listdir(file)
                 if n.lower().rsplit(".", 1)[-1] in ("wav", "m4a", "caf", "mp3", "aac", "mp4")]
        if not audio:
            raise FileNotFoundError(f"no recording (wav, m4a, caf, mp3, aac) in {file}")
        file = max(audio, key=os.path.getmtime)
    with _eq_lock(session):
        s = _session(session)
        p = _take_settings(s)
    out = _analyze(p, path=file)
    with _eq_lock(session):
        s = _session(session)
        _take_settings(s)
        r = _keep_take(s, position, out, "phone")
        measure.save(session, s)
    left = [x["name"] for x in s["positions"] if x["name"] not in {c["name"] for c in s["curves"]}]
    return {"file": file, **r, "measured": len(s["curves"]), "left": left}


@tool(WRITES_FILE)
def eq_add_curve(session: str, position: str, freqs: list[float], db: list[float]) -> dict:
    """Add a position's response measured with something else (Smaart, REW: frequencies in Hz and levels in
    dB, any resolution), instead of eq_measure."""
    import math as _m
    from qsys_mcp import measure
    if len(freqs) != len(db) or len(freqs) < 10:
        raise ValueError("freqs and db: the same length, at least 10 points")
    if not all(_m.isfinite(float(v)) for v in list(freqs) + list(db)) or min(freqs) <= 0:
        raise ValueError("freqs and db must be numbers, freqs above 0")
    grid = measure.bands(24)
    pts = sorted(zip(freqs, db))
    lf = [_m.log(f) for f, _ in pts]
    out = []
    for g in grid:
        x = _m.log(g)
        if x <= lf[0]:
            out.append(pts[0][1])
        elif x >= lf[-1]:
            out.append(pts[-1][1])
        else:
            i = next(k for k in range(1, len(lf)) if lf[k] >= x)
            t = (x - lf[i - 1]) / (lf[i] - lf[i - 1])
            out.append(pts[i - 1][1] + t * (pts[i][1] - pts[i - 1][1]))
    with _eq_lock(session):
        s = _session(session)
        _take_settings(s)
        r = _keep_take(s, position, {"quality": {}, "curve": {"freqs": [round(g, 2) for g in grid],
                                                              "db": [round(v, 2) for v in out]}}, "other")
        measure.save(session, s)
    return {**r, "measured": len(s["curves"])}


@tool(WRITES_FILE)
def eq_fit(session: str, bands: int = 6, low_hz: float | None = None, high_hz: float = 12000.0,
           slope_db_per_octave: float = -0.5, max_boost_db: float = 3.0, ignore_positions: list[str] | None = None) -> dict:
    """Average the measured positions and compute the correction: peaking filters, cuts first, the whole EQ
    boosting at most max_boost_db and cutting at most 12 dB anywhere, narrow filters only below 300 Hz,
    nothing above high_hz or below the speakers' low limit, less weight where the positions disagree.
    slope: the target's tilt (-0.5 dB/octave, the usual gentle slope of a room; 0 flat; -1 warmer).
    bands: at most the EQ's free bands (eq_apply leaves bands already in use alone). Positions far from the
    others are reported: check them (mic against a wall or a speaker) and leave them out with
    ignore_positions. Saves the proposal in the session; eq_apply writes it to the Core."""
    with _eq_lock(session):
        return _fit_session(session, bands, low_hz, high_hz, slope_db_per_octave, max_boost_db, ignore_positions)


def _fit_session(session: str, bands: int = 6, low_hz: float | None = None, high_hz: float = 12000.0,
                 slope_db_per_octave: float = -0.5, max_boost_db: float = 3.0, ignore_positions=None) -> dict:
    from qsys_mcp import measure
    s = _session(session)
    curves = [c for c in s["curves"] if c["name"] not in set(ignore_positions or [])]
    if len(curves) < 2:
        raise ValueError(f"{len(curves)} position(s) measured: at least 2, ideally 3 or more")
    avg = measure.average(curves)
    low = low_hz or float(s.get("speaker_low_hz", 60.0))
    phone = any(c.get("mic") == "phone" for c in curves)
    max_cut = measure.MAX_CUT
    if phone:          # an uncalibrated phone mic: only its trusted band, gentler corrections
        low, high_hz = max(low, measure.PHONE_BAND[0]), min(high_hz, measure.PHONE_BAND[1])
        max_boost_db, max_cut = min(max_boost_db, 2.0), -8.0
    fit = measure.fit(avg, n_bands=max(1, min(int(bands), 16)), low=low, high=high_hz, slope=slope_db_per_octave,
                      spread=avg["spread_db"], max_boost=max_boost_db, max_cut=max_cut)
    s["proposal"] = {**fit, "average": avg, "ignored": ignore_positions or [],
                     "positions": [c["name"] for c in curves]}
    measure.save(session, s)
    return {"filters": fit["filters"], "rms_error_db": [fit["rms_error_before_db"], fit["rms_error_after_db"]],
            "trusted_fraction": fit["trusted_fraction"],
            "positions": avg["positions"], "outliers": avg["outliers"], "eq_component": s["eq_component"],
            "range_hz": [low, high_hz], "average": {"freqs": avg["freqs"], "db": avg["db"]},
            "predicted": fit["predicted"], **({"phone_mic": "measured with a phone: corrections kept to "
                                               f"{low:g}-{high_hz:g} Hz, cuts to -8 dB, boosts to +2 dB; "
                                               "listen before keeping them"} if phone else {})}


async def _on_core(session: str, fn) -> dict:
    """Run an EQ change on the Core with the session locked, saving it even when the change fails half-way."""
    import asyncio
    from qsys_mcp import measure
    _check_write()
    lock = _eq_lock(session)
    key = os.path.abspath(session)
    if key in _eq_busy:
        raise ValueError("a change of this EQ is already running")
    _eq_busy.add(key)
    while not lock.acquire(blocking=False):            # taken and released on this (the event loop's) thread
        await asyncio.sleep(0.05)
    try:
        s = _session(session)
        try:
            return await asyncio.wait_for(fn(s, lambda x: measure.save(session, x)), 30)
        finally:
            measure.save(session, s)
    finally:
        lock.release()
        _eq_busy.discard(key)


@tool(LIVE_WRITE)
async def eq_apply(session: str, component: str | None = None) -> dict:
    """Write the eq_fit proposal into the zone's parametric EQ on the Core the qrc_* tools point at (a real
    Core needs qrc_connect(..., allow_changes=True), which the user must have asked for; check that host is
    the room's Core, not the emulator). Only the EQ's free bands are used (bypassed or flat when first
    changed); what it held is saved in the session before anything is written, for eq_revert. Measurements
    made afterwards are checks, kept apart from the fit."""
    from qsys_mcp import measure

    async def go(s, save):
        if not s.get("proposal"):
            raise ValueError("no proposal yet (or new measurements since): call eq_fit first")
        return await measure.eq_apply(qrc, component or s["eq_component"], s["proposal"]["filters"], s, save)
    return await _on_core(session, go)


@tool(LIVE_WRITE)
async def eq_revert(session: str, component: str | None = None) -> dict:
    """Put the zone's EQ back as it was before eq_apply (values kept in the session)."""
    from qsys_mcp import measure

    async def go(s, save):
        return await measure.eq_revert(qrc, component or s["eq_component"], s)
    return await _on_core(session, go)


_phone = None          # the phone page's server, while one runs


@tool(PLAYS_SOUND)
async def eq_phone(zone: str, eq_component: str, width_m: float | None = None, depth_m: float | None = None,
                   positions: int | None = None, speakers: list[dict] | None = None,
                   output_device: str | int | None = None, speaker_low_hz: float = 60.0, port: int = 8443,
                   open_qr: bool = True) -> dict:
    """The whole assisted EQ from the user's phone (an iPhone is enough, no measurement mic): opens on this
    PC a page with a QR code; the user scans it and does everything on the phone: the room's size and its
    speakers (or give them here), tap a position, Mesurer (the phone records while this PC plays the sweeps
    into Q-SYS through output_device: see eq_audio_devices), the next positions, Calculer, Appliquer or
    Annuler. The phone and this PC must be on the same network (simplest: the PC joins the iPhone's personal
    hotspot, its cable stays on the Core). Levels move by 6 dB by themselves (from -40, never above -10
    dBFS). Corrections stay within the phone mic's trusted band (100 Hz-8 kHz, -8/+2 dB). Applying needs
    the qrc_* tools on the zone's Core (qrc_connect(..., allow_changes=True) on a real Core, which the user
    must have asked for). The page stops after 3 hours without use; eq_phone_stop ends it."""
    import asyncio
    from qsys_mcp import eqphone, measure
    global _phone
    if _phone:
        await asyncio.to_thread(_phone.stop)
        _phone = None
    measure.check_output(output_device)
    os.makedirs(EQ_DIR, exist_ok=True)
    path = measure.session_path(EQ_DIR, zone)
    lock = _eq_lock(path)
    with lock:
        s = measure.load(path) if os.path.exists(path) else {
            "zone": zone, "eq_component": eq_component, "size_m": None, "speakers": [], "speaker_low_hz": speaker_low_hz,
            "count": 3, "positions": [], "curves": []}
        s["eq_component"] = eq_component
        if width_m and depth_m and not s["curves"]:
            n = positions or measure.auto_count(width_m, depth_m)
            spk = speakers if speakers is not None else s.get("speakers", [])
            s.update({"size_m": [width_m, depth_m], "count": n, "speakers": spk,
                      "positions": measure.grid(width_m, depth_m, n, speakers=spk)})
        _take_settings(s)
        measure.save(path, s)
    loop = asyncio.get_running_loop()
    playing = {"error": None, "lock": __import__("threading").Lock()}

    def state():
        with lock:
            x = measure.load(path)
        prop = x.get("proposal") or {}
        return {"zone": x["zone"], "size": x.get("size_m"), "positions": x["positions"],
                "speakers": x.get("speakers", []), "count": x.get("count", 3),
                "done": [c["name"] for c in x["curves"]], "checks": [c["name"] for c in x.get("checks", [])],
                "level": x["phone"]["level_dbfs"], "proposal": bool(prop),
                "outliers": [o["position"] for o in (prop.get("average") or {}).get("outliers", [])],
                "applied": bool((x.get("applied") or {}).get(x["eq_component"])), "core": getattr(qrc, "host", "")}

    def setup(body):
        try:
            w, d = float(body["width"]), float(body["depth"])
            n = int(body.get("count") or measure.auto_count(w, d))
            spk = [{"x_m": round(float(p["x_m"]), 2), "y_m": round(float(p["y_m"]), 2)} for p in body.get("speakers", [])][:16]
        except (TypeError, ValueError, KeyError):
            raise ValueError("largeur et profondeur en mètres, par exemple 8,5") from None
        if not (2 <= w <= 200 and 2 <= d <= 200 and 2 <= n <= 12):
            raise ValueError("salle de 2 à 200 m, 2 à 12 points")
        with lock:
            x = measure.load(path)
            changed = x.get("size_m") != [w, d] or x.get("speakers", []) != spk or x.get("count") != n
            if changed and (x["curves"] or x.get("checks")) and not body.get("reset"):
                raise ValueError("des points sont déjà mesurés : confirme pour tout recommencer")
            if changed:
                x.update({"size_m": [w, d], "count": n, "speakers": spk, "positions": measure.grid(w, d, n, speakers=spk),
                          "curves": [], "checks": [], "proposal": None})
                measure.save(path, x)
        return state()

    def play(pos):
        with lock:
            x = measure.load(path)
            if pos not in {p["name"] for p in x["positions"]}:
                raise ValueError(f"point inconnu : {pos}")
            p = _take_settings(x)
        if not playing["lock"].acquire(blocking=False):
            raise ValueError("une mesure est déjà en cours")
        sig = _train(p)
        playing["error"] = None

        def run():
            try:
                measure.play(sig, output_device)
            except Exception as e:                       # shown on the phone with the upload's answer
                playing["error"] = str(e) or type(e).__name__
            finally:
                playing["lock"].release()
        __import__("threading").Thread(target=run, daemon=True).start()
        return round(len(sig) / measure.FS, 1)

    def upload(pos, wav):
        with playing["lock"]:                            # the PC has finished playing
            pass
        if playing["error"]:
            return {"kept": False, "advice": "le PC n'a pas pu jouer le son : " + playing["error"]}
        with lock:
            x = measure.load(path)
            p = _take_settings(x)
        out = _analyze(p, path=wav)
        with lock:
            x = measure.load(path)
            _take_settings(x)
            r = _keep_take(x, pos, out, "phone", french=True)
            measure.save(path, x)
        return r

    def fit():
        bands = 6
        try:                    # as many filters as the zone's EQ has free bands, when the Core answers
            async def layout():
                lay = await measure.eq_layout(qrc, measure.load(path)["eq_component"])
                before = (measure.load(path).get("before") or {}).get(measure.load(path)["eq_component"])
                vals = before or {k: v.get("Value") for k, v in lay["rows"].items()}
                return len(measure.free_bands(vals, lay["bands"]))
            bands = asyncio.run_coroutine_threadsafe(layout(), loop).result(10) or bands
        except Exception:
            pass
        with lock:
            r = _fit_session(path, bands=min(bands, 8))
        r["outliers"] = [o["position"] for o in r["outliers"]]
        return r

    def on_core(name):
        fut = asyncio.run_coroutine_threadsafe((eq_apply if name == "apply" else eq_revert)(path), loop)
        try:
            return fut.result(45)
        except TimeoutError:
            fut.cancel()
            raise ValueError("le Q-SYS ne répond pas (QRC) : vérifie la connexion au Core") from None

    _phone = await asyncio.to_thread(
        eqphone.PhoneServer, {"state": state, "setup": setup, "play": play, "upload": upload, "fit": fit,
                              "apply": lambda: on_core("apply"), "revert": lambda: on_core("revert")},
        port=port, folder=EQ_DIR)
    qr = os.path.join(EQ_DIR, "eq-phone.html")
    with open(qr, "w", encoding="utf-8") as fh:
        fh.write(eqphone.qr_page(_phone.url, zone, [_phone.url_for(a) for a in _phone.ips[1:]]))
    if open_qr:
        import pathlib
        import webbrowser
        webbrowser.open(pathlib.Path(qr).resolve().as_uri())
    return {"url": _phone.url, "other_addresses": _phone.ips[1:], "qr_page": qr, "session": path,
            "positions": measure.load(path)["positions"], "qrc_host": getattr(qrc, "host", ""),
            "tell_the_user": "scan the QR code on the PC with the iPhone's camera (same network as the PC); "
                             "the first time, Safari warns the connection isn't private: Show details, "
                             "visit this website. Then everything is on the phone."}


@tool(APP_SAFE)
async def eq_phone_stop() -> dict:
    """Close the phone page started by eq_phone (the session file stays)."""
    import asyncio
    global _phone
    if not _phone:
        return {"stopped": False}
    await asyncio.to_thread(_phone.stop)
    _phone = None
    return {"stopped": True}


@tool(WRITES_FILE)
def eq_page(session: str, out_path: str | None = None) -> dict:
    """Write the session's page (HTML, refreshes every 5 s): the zone's plan with the positions done, to do
    and to check, the curves and the proposed filters. Default: next to the session file."""
    from qsys_mcp import measure
    out = out_path or session.rsplit(".", 1)[0] + ".html"
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(measure.page(_session(session)))
    return {"page": out}


# ---- Knowledge ------------------------------------------------------------------------------

def _doc(name: str) -> str:
    return resources.files("qsys_mcp.knowledge").joinpath(name).read_text(encoding="utf-8")


@mcp.resource("qsys://spec-format")
def spec_format() -> str:
    """The JSON design spec that build_design takes."""
    return _doc("spec_format.md")


@mcp.resource("qsys://lua-api")
def lua_api() -> str:
    """Q-SYS Lua API cheat sheet."""
    return _doc("lua_api.md")


@mcp.resource("qsys://design-guide")
def design_guide() -> str:
    """Q-SYS design conventions and review checklist."""
    return _doc("design_guide.md")


@mcp.prompt()
def review_design(path: str) -> str:
    """Review a saved design against the checklist."""
    return (
        f"Review the Q-SYS design at {path}.\n"
        "1. read_design (use sections/components filters if it's large) and check_design with sensible path rules.\n"
        "2. If useful, emulate_design and inspect it with the qrc_* tools.\n"
        "3. Evaluate it against this checklist and give concrete, prioritised findings, each naming the component:\n\n"
        + _doc("design_guide.md")
    )


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
