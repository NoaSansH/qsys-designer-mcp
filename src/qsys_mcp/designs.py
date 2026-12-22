"""Design specs: validation, building, reading back and signal-path checks.

A spec is JSON (see qsys://spec-format). Building and reading go through the headless helper;
the checks here work on the read-back file, never on the spec, so they test what was saved.
"""

from __future__ import annotations

import copy
import os
import re
from collections import deque
from pathlib import Path

from qsys_mcp import headless

ACCESS = {"None", "External", "Script", "All"}
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]*$")
ENDPOINT_RE = re.compile(r"^(?P<name>.+)\.(?P<dir>in|out)\.(?P<pin>.+)$")
# inputs that never pass signal to the block's outputs (the AEC subtracts its reference)
COLOR_RE = re.compile(r"^#(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$")
UCI_PIXELS = range(100, 8193)
FRAME_ONLY = ("fill", "stroke", "stroke_width", "corner_radius")   # group_box keys a header doesn't have
NON_PASSING = {("acoustic_echo_canceler_simd", "Reference"), ("acoustic_echo_canceler", "Reference")}


class SpecError(ValueError):
    pass


SCRIPT_OPEN = {"None": "Script", "External": "All"}


def expand_room_logic(spec: dict) -> list[str]:
    """A component {"name", "room_logic": {...}} becomes the room's Text Controller (see roomlogic), and the
    blocks its logic drives get the Script Access scripts need (None -> Script, External -> All). A UCI
    {"name", "room_panel": {"logic": <that component>, "theme", "format", "logo"}} becomes its touch panel."""
    from qsys_mcp import panel, roomlogic
    problems = []
    logics = {}
    comps = spec.get("components", [])
    by_name = {c.get("name"): c for c in comps}
    for b in spec.get("snapshot_banks", []):      # a Snapshot Controller is opened like a block
        ctl = b.get("controller")
        if isinstance(ctl, dict):
            by_name.setdefault(ctl.get("name", b.get("name")), ctl)
    for i, c in enumerate(comps):
        cfg = c.get("room_logic")
        if cfg is None:
            continue
        logics[c.get("name") or "ROOM_CONTROL"] = cfg
        try:
            tc = roomlogic.component(cfg, c.get("name") or "ROOM_CONTROL")
        except ValueError as e:
            problems.append(f"{c.get('name')}: {e}")
            continue
        new = {**tc, **{k: v for k, v in c.items() if k not in ("room_logic", "text_controller", "class")}}
        new["text_controller"] = tc["text_controller"]
        comps[i] = new
        for block in roomlogic.blocks_used(cfg):
            target = by_name.get(block)
            if target is None:
                problems.append(f"{c.get('name')}: room_logic uses {block}, which is not a component of the spec")
            else:
                access = target.get("script_access", "None")
                target["script_access"] = SCRIPT_OPEN.get(access, access)
        if cfg.get("crestron"):                    # the Crestron program reaches these over QRC (crestron_plan)
            from qsys_mcp import crestron
            for block, access in crestron.plan(cfg, c.get("name") or "ROOM_CONTROL")["script_access"].items():
                if block in by_name and block != (c.get("name") or "ROOM_CONTROL"):
                    by_name[block]["script_access"] = access
    ucis = spec.get("ucis", [])
    for i, u in enumerate(ucis):
        want = u.get("room_panel")
        if want is None:
            continue
        logic = want.get("logic") or (next(iter(logics)) if len(logics) == 1 else None)
        if logic not in logics:
            problems.append(f"UCI {u.get('name')}: room_panel.logic must name a room_logic component"
                            f" ({', '.join(logics) or 'none in the spec'})")
            continue
        try:
            ucis[i] = panel.build(logics[logic], logic, u.get("name"), want.get("theme", "sombre"),
                                  want.get("format", "1280x800"), logo=want.get("logo"))
        except ValueError as e:
            problems.append(f"UCI {u.get('name')}: {e}")
    return problems


def validate(spec: dict, base_dir: str | Path | None = None) -> tuple[dict, list[str]]:
    """Check a spec and return (prepared spec, problems). Inlines text_controller.lua_file."""
    spec = copy.deepcopy(spec)
    problems: list[str] = []
    if not isinstance(spec, dict):
        raise SpecError("spec must be a JSON object")
    pages = spec.get("pages") or ["Main"]
    spec["pages"] = pages
    problems += expand_room_logic(spec)
    names: set[str] = set()
    placed: dict[str, str] = {}
    for i, c in enumerate(spec.get("components", [])):
        where = f"components[{i}]"
        name = c.get("name")
        problems += _network_audio(c, where)
        if not name or not NAME_RE.match(name):
            problems.append(f"{where}: name {name!r} must start with a letter and use letters, digits, _ or -")
        elif name in names:
            problems.append(f"{where}: duplicate name {name}")
        names.add(name)
        kinds = [k for k in ("class", "inventory", "plugin", "plugin_file") if c.get(k)]
        if len(kinds) != 1 and set(kinds) != {"plugin", "plugin_file"}:
            problems.append(f"{name}: give exactly one of 'class', 'inventory' or 'plugin'")
        inv = c.get("inventory")
        if inv:
            key = f"{inv.get('item', '')}/{inv.get('placeable', '')}" if isinstance(inv, dict) else str(inv)
            if key in placed:
                problems.append(f"{name}: {key} is already placed as {placed[key]}; a Core or device block goes "
                                f"on the schematic once (wire both to it, or mark it \"shared\" in a template)")
            placed[key] = name
        if not isinstance(c.get("control_pins", []), list):
            problems.append(f"{name}: control_pins must be a list of control ids")
        if c.get("page", pages[0]) not in pages:
            problems.append(f"{name}: page {c.get('page')!r} is not in spec.pages")
        if c.get("script_access", "None") not in ACCESS:
            problems.append(f"{name}: script_access must be one of {sorted(ACCESS)}")
        tc = c.get("text_controller")
        if tc:
            if c.get("class") != "device_controller_script":
                problems.append(f"{name}: text_controller needs class device_controller_script")
            if "lua_file" in tc:
                p = Path(tc["lua_file"])
                if not p.is_absolute() and base_dir:
                    p = Path(base_dir) / p
                try:
                    tc["lua"] = p.read_text(encoding="utf-8")
                except OSError as e:
                    problems.append(f"{name}: cannot read lua_file {p}: {e}")
                del tc["lua_file"]
            if "lua" in tc:
                from qsys_mcp import lua
                chk = lua.check_syntax(tc["lua"])
                if not chk["ok"]:
                    problems.append(f"{name}: Lua syntax error: {chk.get('error')}")
    for i, w in enumerate(spec.get("wires", [])):
        ends = w[:2] if isinstance(w, list) and len(w) == 3 else w if isinstance(w, list) else [w.get("from"), w.get("to")]
        if len(ends) != 2:
            problems.append(f"wires[{i}]: expected [from, to] or [from, to, signal name]")
            continue
        for end, d in zip(ends, ("out", "in")):
            m = ENDPOINT_RE.match(end or "")
            if not m or m["dir"] != d:
                problems.append(f"wires[{i}]: {end!r} should look like NAME.{d}.N or NAME.{d}.PinName")
            elif m["name"] not in names:
                problems.append(f"wires[{i}]: no component {m['name']}")
    for i, s in enumerate(spec.get("signals", [])):
        ends = s[:2] if isinstance(s, list) else [s.get("from"), s.get("to")]
        name = (s[2] if len(s) > 2 else None) if isinstance(s, list) else s.get("signal")
        if not name:
            problems.append(f"signals[{i}]: needs a signal name, e.g. [from, to, name]")
        for end, d in zip(ends, ("out", "in")):
            m = ENDPOINT_RE.match(end or "")
            if not m or m["dir"] != d:
                problems.append(f"signals[{i}]: {end!r} should look like NAME.{d}.N or NAME.{d}.PinName")
            elif m["name"] not in names:
                problems.append(f"signals[{i}]: no component {m['name']}")
    for g in spec.get("graphics", []):
        if g.get("type", "text") not in ("text", "group"):
            problems.append(f"graphics: type must be text or group, not {g.get('type')!r}")
        if g.get("page", pages[0]) not in pages:
            problems.append(f"graphics: page {g.get('page')!r} is not in spec.pages")
    for b in spec.get("snapshot_banks", []):
        if not b.get("name"):
            problems.append("snapshot_banks: every bank needs a name")
        for e in b.get("controls", []):
            if e.get("component") not in names:
                problems.append(f"snapshot bank {b.get('name')}: no component {e.get('component')}")
        ctl = b.get("controller")
        if ctl:
            code = ctl.get("name", b.get("name"))
            if not code or not NAME_RE.match(code) or code in names:
                problems.append(f"snapshot bank {b.get('name')}: controller name {code!r} must be a new, valid name")
            names.add(code)
    for u in spec.get("ucis", []):
        problems += _uci_size_problems(u)
        if u.get("navigation", "None") not in UCI_NAVIGATION:
            problems.append(f"UCI {u.get('name')}: navigation must be one of {', '.join(UCI_NAVIGATION)}")
        titles = [p.get("name") for p in u.get("pages", [])]
        for p in u.get("pages", []):
            for j, e in enumerate(p.get("elements", [])):
                where = f"UCI {u.get('name')}/{p.get('name')} element {j}"
                kind = e.get("type", "control")
                if kind == "control":
                    if e.get("component") not in names:
                        problems.append(f"{where}: no component {e.get('component')}")
                    for k in [k for k in e if k.startswith("image_")]:
                        problems += _load_image(e, k, where, base_dir)
                elif kind in ("group_box", "header"):
                    problems += _graphic_problems(where, kind, e)
                elif kind == "image":
                    problems += _load_image(e, None, where, base_dir)
                elif kind == "page_link":
                    if e.get("page") not in titles:
                        problems.append(f"{where}: page_link to {e.get('page')!r}, which is not a page of this UCI ({titles})")
                elif kind != "text":
                    problems.append(f"{where}: type must be control, text, group_box, header, image or page_link, not {kind!r}")
    return spec, problems


def _uci_media(u: dict, base_dir) -> list[str]:
    """A UCI's image files read into the spec (images and buttons drawn with images)."""
    problems = []
    for p in u.get("pages", []):
        for j, e in enumerate(p.get("elements", [])):
            where = f"UCI {u.get('name')}/{p.get('name')} element {j}"
            if e.get("type") == "image":
                problems += _load_image(e, None, where, base_dir)
            for k in [k for k in e if k.startswith("image_")]:
                problems += _load_image(e, k, where, base_dir)
    return problems


IMAGE_TYPES = {".png": "png", ".jpg": "jpg", ".jpeg": "jpg", ".gif": "gif", ".bmp": "bmp", ".svg": "svg"}
UCI_NAVIGATION = ("None", "Left", "Right", "Top", "Bottom")


def _load_image(e: dict, key: str | None, where: str, base_dir) -> list[str]:
    """An image given as "file" (or a button's image_on: "file.png") becomes {"data": base64, "format"}."""
    import base64
    src = e.get("file") if key is None else e[key]
    if key is not None and isinstance(src, dict) and "data" in src:
        return []
    if key is None and "data" in e and not src:
        return []
    if not isinstance(src, str):
        return [f"{where}: give the image as a file path"]
    f = Path(src)
    if not f.is_absolute() and base_dir:
        f = Path(base_dir) / f
    fmt = IMAGE_TYPES.get(f.suffix.lower())
    if fmt is None:
        return [f"{where}: {f.name}: images can be {', '.join(sorted(IMAGE_TYPES))}"]
    try:
        data = base64.b64encode(f.read_bytes()).decode()
    except OSError as err:
        return [f"{where}: cannot read {f}: {err}"]
    if key is None:
        e.pop("file", None)
        e.update({"data": data, "format": fmt})
    else:
        e[key] = {"data": data, "format": fmt}
    return []


def _network_audio(c: dict, where: str) -> list[str]:
    """dante_subscriptions {"1": "Device@Channel"} and aes67_stream "name" become the block's stored values."""
    problems = []
    subs = c.pop("dante_subscriptions", None)
    if subs is not None:
        if not isinstance(subs, dict):
            return [f"{where}: dante_subscriptions must be {{\"channel\": \"Device@Channel\"}}"]
        values = c.setdefault("values", {})
        for ch, target in subs.items():
            if not str(ch).isdigit() or not isinstance(target, str) or target.count("@") != 1 or target.startswith("@"):
                problems.append(f"{where}: dante_subscriptions {ch!r}: {target!r} should be \"Device@Channel\" for a channel number")
                continue
            device, channel = target.split("@")
            values[f"channel_{int(ch)}_subscription_device"] = device
            values[f"channel_{int(ch)}_subscription_channel"] = channel
    stream = c.pop("aes67_stream", None)
    if stream is not None:
        if not isinstance(stream, str) or not stream:
            problems.append(f"{where}: aes67_stream must be the stream's name as announced (SAP)")
        else:
            c.setdefault("values", {})["stream_name"] = stream
    return problems


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _uci_size_problems(u: dict) -> list[str]:
    where, size = f"UCI {u.get('name')}", {k: u[k] for k in ("width", "height") if k in u}
    if len(size) == 1:
        return [f"{where}: give both width and height, or neither"]
    return [f"{where}: {k} must be a whole number of pixels from 100 to 8192, not {v!r}"
            for k, v in size.items() if not _is_int(v) or v not in UCI_PIXELS]


def _graphic_problems(where: str, kind: str, e: dict) -> list[str]:
    """group_box and header keys: x, y, w, h, text, font_size, bold, color, align (+ the FRAME_ONLY ones)."""
    problems = []
    extra = [k for k in FRAME_ONLY if k in e] if kind == "header" else []
    if extra:
        problems.append(f"{where}: a header has no {', '.join(extra)} (a group_box does)")
    for k in ("color", "fill", "stroke"):
        if k in e and k not in extra and not (isinstance(e[k], str) and COLOR_RE.match(e[k])):
            problems.append(f"{where}: {k} must be a colour like #AARRGGBB, not {e[k]!r}")
    for k in ("x", "y", "w", "h", "font_size", "corner_radius"):
        if k in e and k not in extra:
            v = e[k]
            if not _is_number(v) or (k in ("w", "h", "font_size") and v <= 0) or (k == "corner_radius" and v < 0):
                rule = "a number" if k in ("x", "y") else "zero or more" if k == "corner_radius" else "more than zero"
                problems.append(f"{where}: {k} must be {rule}, not {v!r}")
    if "stroke_width" in e and "stroke_width" not in extra and not (_is_int(e["stroke_width"]) and e["stroke_width"] >= 0):
        problems.append(f"{where}: stroke_width must be a whole number of pixels, not {e['stroke_width']!r}")
    if "bold" in e and not isinstance(e["bold"], bool):
        problems.append(f"{where}: bold must be true or false, not {e['bold']!r}")
    if "align" in e and str(e["align"]).lower() not in ("left", "center", "right"):
        problems.append(f"{where}: align must be Left, Center or Right, not {e['align']!r}")
    if "text" in e and not isinstance(e["text"], str):
        problems.append(f"{where}: text must be a string, not {e['text']!r}")
    return problems


def build(spec: dict, path: str, overwrite: bool = False, designer_version: str | None = None,
          base_dir: str | None = None) -> dict:
    path = os.path.abspath(path)
    if not path.lower().endswith(".qsys"):
        raise SpecError("path must end in .qsys")
    if os.path.exists(path) and not overwrite:
        raise FileExistsError(f"{path} exists. Pick a new file name, or pass overwrite=True if replacing it is intended.")
    inst = headless.pick(designer_version)
    from qsys_mcp import layout, templates
    spec = templates.expand(spec, base_dir)                     # included templates merged in
    spec = layout.auto_layout(spec, layout.load_sizes(inst))   # x/y for unplaced blocks, notes, zones
    prepared, problems = validate(spec, base_dir)
    if problems:
        raise SpecError("spec problems:\n- " + "\n- ".join(problems))
    res = headless.run({"command": "build", "path": path, "overwrite": overwrite, "spec": prepared,
                        "positions": headless.load_positions(inst)}, inst)
    sources: dict[str, int] = {}
    for v in res.get("values", []):
        sources[v["source"]] = sources.get(v["source"], 0) + 1
    res["value_sources"] = sources
    unconfirmed = [f"{v['component']}.{v['control']}={v['value']}" for v in res.get("values", [])
                   if v["source"].startswith("assumed")]
    res["unconfirmed_values"] = unconfirmed
    if unconfirmed:
        res["next_step"] = ("Some stored values use an assumed taper. Run calibrate_values on this file to measure "
                            "them on the engine (needs Designer's emulator), or check them at runtime over QRC.")
    res.pop("values", None) if len(res.get("values", [])) > 200 else None
    return _with_connections(res, path, designer_version)


EDIT_OPS = {"set_value", "set_values", "set_property", "move", "set_label", "set_access", "rename", "set_lua", "add_control_pins",
            "add_inventory", "set_usb_bridge", "set_design_properties", "add_component", "remove_component", "add_wire",
            "remove_wire", "add_signal", "rename_signal", "remove_signal", "add_graphic", "set_graphic", "remove_graphic",
            "add_snapshot_bank", "add_uci", "remove_uci", "set_uci_element", "rename_inventory", "add_named_control", "remove_named_control",
            "set_global_snapshot_count", "remove_inventory", "remove_snapshot_bank"}


def edit(path: str, ops: list[dict], out_path: str | None = None, base_dir: str | None = None) -> dict:
    """Apply edit operations to a saved design (see qsys://spec-format, "Editing a design"). Whatever the
    operations don't touch is kept, snapshot contents included. Writes `path` unless out_path is given."""
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    if out_path and os.path.exists(out_path):
        raise FileExistsError(f"{out_path} exists; pick a new file name or edit in place")
    problems = []
    if not isinstance(ops, list) or not ops:
        problems.append("ops must be a non-empty list")
    for i, op in enumerate(ops if isinstance(ops, list) else []):
        kind = op.get("op") if isinstance(op, dict) else None
        if kind not in EDIT_OPS:
            problems.append(f"ops[{i}]: op must be one of {sorted(EDIT_OPS)}, not {kind!r}")
        elif kind == "add_component":
            name = (op.get("component") or {}).get("name")
            if not name or not NAME_RE.match(name):
                problems.append(f"ops[{i}]: the new component needs a valid name, not {name!r}")
        elif kind == "remove_inventory" and not op.get("item"):
            problems.append(f"ops[{i}]: remove_inventory needs `item`, the device's name in the inventory")
        elif kind == "remove_snapshot_bank" and not op.get("name"):
            problems.append(f"ops[{i}]: remove_snapshot_bank needs `name`, the bank's name")
        elif kind == "add_uci" and isinstance(op.get("uci"), dict):
            problems += _uci_media(op["uci"], base_dir)
        elif kind == "set_lua" and "lua" in op:
            from qsys_mcp import lua
            chk = lua.check_syntax(op["lua"])
            if not chk["ok"]:
                problems.append(f"ops[{i}]: Lua syntax error: {chk.get('error')}")
    for i, op in enumerate(ops if isinstance(ops, list) else []):
        tc = isinstance(op, dict) and isinstance(op.get("component"), dict) and op["component"].get("text_controller")
        if tc and "lua_file" in tc:
            p = Path(tc["lua_file"]) if Path(tc["lua_file"]).is_absolute() or not base_dir else Path(base_dir) / tc["lua_file"]
            tc["lua"] = p.read_text(encoding="utf-8")
            del tc["lua_file"]
    if problems:
        raise SpecError("edit problems:\n- " + "\n- ".join(problems))
    inst = headless.pick(for_file=path)
    req = {"command": "edit", "path": path, "ops": ops, "positions": headless.load_positions(inst)}
    if out_path:
        req["out_path"] = os.path.abspath(out_path)
    return _with_connections(headless.run(req, inst), out_path or path)


def read(path: str, designer_version: str | None = None) -> dict:
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    inst = headless.pick(designer_version, for_file=path)
    out = headless.run({"command": "read", "path": path}, inst)
    out["saved_by"] = headless.file_designer_version(path)
    return out


def connections(design: dict) -> dict:
    """The inputs fed by a wire or a signal name in the drawing, against what Designer really connects
    when it compiles the design (compiled_links). A wire can be drawn and connect nothing."""
    compiled = {tuple(x) for x in design["compiled_links"]}
    drawn = set()
    for a, b in design["wires"]:
        if ".in." in a and ".out." in b:     # a wire may be stored either way round
            a, b = b, a
        if ".out." in a and ".in." in b:     # ends on something other than a block's pin aren't judged here
            drawn.add((a, b))
    dead = sorted(drawn - compiled)
    return {"drawn": len(drawn), "connected": len(drawn) - len(dead), "not_connected": [f"{a} -> {b}" for a, b in dead]}


def _with_connections(res: dict, path: str, designer_version: str | None = None) -> dict:
    """Read the file just written and report its real connections in the result."""
    res["connections"] = connections(read(path, designer_version))
    dead = res["connections"]["not_connected"]
    if dead:
        res.setdefault("warnings", []).append(f"{len(dead)} connections are drawn but Designer does not connect them: " + ", ".join(dead[:10]))
    return res


def summarise(design: dict, components: list[str] | None = None, include: set[str] | None = None) -> dict:
    """Trim a read-back for display: optional component filter and sections."""
    include = include or {"properties", "values", "pins", "wires", "ucis", "graphics"}
    d = {k: design[k] for k in ("path", "bytes", "designer", "saved_by", "core", "usb_slots", "inventory", "pages") if k in design}
    comps = design["components"]
    if components:
        comps = [c for c in comps if c["name"] in components]
    d["component_count"] = len(design["components"])
    d["components"] = [{k: v for k, v in c.items() if k not in {"properties", "values", "pins"} or k in include} for c in comps]
    if "wires" in include:
        d["wires"] = design["wires"] if not components else [w for w in design["wires"]
                                                             if any(w[0].startswith(n + ".") or w[1].startswith(n + ".") for n in components)]
    d["wire_count"] = len(design["wires"])
    ucis = design.get("ucis", [])
    d["ucis"] = ucis if "ucis" in include else [_uci_outline(u) for u in ucis]
    if "graphics" in include:
        d["graphics"] = design.get("graphics", [])
    d["snapshot_banks"] = design.get("snapshot_banks", [])
    return d


def _uci_outline(u: dict) -> dict:
    """A UCI without its elements: name, size, page names and how many elements there are."""
    out = {k: u[k] for k in ("name", "width", "height") if k in u}
    out["pages"] = [p.get("name") for p in u.get("pages", [])]
    out["elements"] = sum(len(p.get("elements", [])) for p in u.get("pages", []))
    return out


# ---- signal checks ------------------------------------------------------------------------

def _graph(design: dict):
    by_name = {c["name"]: c for c in design["components"]}
    edges: dict[str, list[str]] = {}
    for a, b in design["wires"]:
        edges.setdefault(a, []).append(b)
    for c in design["components"]:
        ins = [p for p in c["pins"] if p["dir"] == "in"]
        outs = [p for p in c["pins"] if p["dir"] == "out"]
        for i in ins:
            if (c["class"], i["name"]) in NON_PASSING:
                continue
            edges.setdefault(f"{c['name']}.in.{i['index']}", []).extend(f"{c['name']}.out.{o['index']}" for o in outs)
    return by_name, edges


def _pins(by_name: dict, ref: str) -> list[str]:
    """'NAME' -> all its pins; 'NAME.in.N' / 'NAME.out.Name' -> that pin (by index or name)."""
    m = ENDPOINT_RE.match(ref)
    name = m["name"] if m else ref
    if name not in by_name:
        raise SpecError(f"no component {name}")
    pins = by_name[name]["pins"]
    if not m:
        return [f"{name}.{p['dir']}.{p['index']}" for p in pins]
    hit = [p for p in pins if p["dir"] == m["dir"] and (str(p["index"]) == m["pin"] or p["name"].lower() == m["pin"].lower())]
    if not hit:
        raise SpecError(f"{name} has no {m['dir']} pin {m['pin']!r}")
    return [f"{name}.{p['dir']}.{p['index']}" for p in hit]


def _reach(edges: dict, start: list[str]) -> set[str]:
    seen, q = set(), deque(start)
    while q:
        p = q.popleft()
        if p in seen:
            continue
        seen.add(p)
        q.extend(edges.get(p, []))
    return seen


def check(design: dict, paths: list[dict] | None = None, allow_unconnected: list[str] | None = None) -> dict:
    """Static checks on a read-back design.

    paths: [{"from": "FLEX_IN.out.3", "to": "USB_TX_CONF", "expect": false, "via": ["MIC_MUTE"]}]
      'to' may be a component (any of its inputs) or a pin; expect defaults to true.
      AEC Reference inputs don't pass signal (the AEC subtracts them), so a far-end feed reaching
      a reference doesn't count as reaching the AEC's output.
    allow_unconnected: pins or components whose unconnected pins are intended (spare I/O etc.)."""
    by_name, edges = _graph(design)
    results = []

    names = [c["name"] for c in design["components"]]
    dupes = sorted({n for n in names if names.count(n) > 1})
    results.append({"check": "component names unique", "pass": not dupes, "detail": dupes or f"{len(names)} names"})

    if "compiled_links" in design:
        conn = connections(design)
        results.append({"check": "every wire and signal name is connected in Designer", "pass": not conn["not_connected"],
                        "detail": conn["not_connected"][:60] or f"{conn['connected']} of {conn['drawn']} connections"})

    connected = {p for w in design["wires"] for p in w}
    allowed = set()
    for a in allow_unconnected or []:
        allowed.update(_pins(by_name, a))
    loose = [f"{c['name']}.{p['dir']}.{p['index']} ({p['name']})" for c in design["components"] for p in c["pins"]
             if f"{c['name']}.{p['dir']}.{p['index']}" not in connected and f"{c['name']}.{p['dir']}.{p['index']}" not in allowed]
    results.append({"check": "no unexpected unconnected pins", "pass": not loose, "detail": loose[:60] or "none"})

    nan = [f"{c['name']}.{k}" for c in design["components"] for k, v in c.get("values", {}).items()
           if "value" in v and v.get("position") is None]
    results.append({"check": "every stored value has a position", "pass": not nan, "detail": nan or "ok"})

    for rule in paths or []:
        expect = rule.get("expect", True)
        start = _pins(by_name, rule["from"])
        reached = _reach(edges, start)
        targets = _pins(by_name, rule["to"])
        if ENDPOINT_RE.match(rule["to"]) is None:
            targets = [t for t in targets if ".in." in t]
        hit = any(t in reached for t in targets)
        via_missing = [v for v in rule.get("via", []) if not any(p in reached for p in _pins(by_name, v))]
        ok = (hit == expect) and (not expect or not via_missing)
        label = rule.get("name") or f"{rule['from']} {'reaches' if expect else 'does NOT reach'} {rule['to']}"
        detail = {"reached": hit}
        if via_missing:
            detail["missing_via"] = via_missing
        results.append({"check": label, "pass": ok, "detail": detail})
    return {"passed": sum(r["pass"] for r in results), "failed": sum(not r["pass"] for r in results), "results": results}
