"""A whole room from a short brief: the audio (verified templates), its control logic and its touch panel.

    {"type": "meeting", "name": "Salle Léman"}

is enough for a Teams/Zoom meeting room; "divisible" and "auditorium" are the other types. Everything else
is optional and adapts the room:

  common      name, lang (fr / en), core ({"model": ...}, merged into spec.core),
              panel ({"theme", "format", "logo"}, or false for none),
              logic (keys merged over the generated room logic config: modes, volumes, idle_mode...),
              extra (a spec fragment added as is: components, wires, inventory, ucis, snapshot_banks...)
  meeting     mics: "core" (analog mics on Flex inputs, AEC in the Core) or "dante" (a ceiling mic with its
              own AEC), mic_inputs [1, 2], speakers [3, 4] (Flex channels L, R), teams (default true: the
              Teams/Zoom mute follows the room's mic mute over USB HID)
  divisible   rooms ["Salle A", "Salle B"], inputs [1, 2] (program source of each room), speakers [1, 2]
  auditorium  sources [{"label": "PC", "inputs": [1, 2]}, ...] (Flex inputs L, R; 1 to 6 sources),
              mics [5, 6] (Flex inputs of the speech mics, to the PA), zones [{"name": "Salle", "speakers": [1, 2]}]

The result is a plain spec (templates included by name, the logic and the panel as room_logic and
room_panel), so it reads in a minute and every part can be changed before deliver_design builds and proves it.
"""

from __future__ import annotations

import copy

from qsys_mcp import roomlogic

TYPES = ("meeting", "divisible", "auditorium")
MERGED = ("components", "wires", "signals", "graphics", "snapshot_banks", "named_controls", "ucis", "inventory")
LABELS = {
    "fr": {"off": "Éteint", "meeting": "Réunion", "split": "Séparées", "joined": "Réunies", "talk": "Conférence",
           "film": "Projection", "mics": "Micros", "room": "Salle"},
    "en": {"off": "Off", "meeting": "Meeting", "split": "Separate", "joined": "Combined", "talk": "Presentation",
           "film": "Film", "mics": "Mics", "room": "Room"},
}


def build(brief: dict) -> dict:
    """{"spec", "summary", "roles", "next"} for the brief."""
    kind = brief.get("type")
    if kind not in TYPES:
        raise ValueError(f"type must be one of {', '.join(TYPES)}")
    lang = brief.get("lang", "fr")
    words = LABELS.get(lang, LABELS["fr"])
    name = brief.get("name") or words["room"]
    spec, logic, summary, roles = {"meeting": _meeting, "divisible": _divisible, "auditorium": _auditorium}[kind](
        brief, words)
    logic = {"name": name, "lang": lang, **logic, **(brief.get("logic") or {})}
    problems = roomlogic.validate(logic)
    if problems:
        raise ValueError("room logic: " + "; ".join(problems))
    spec.setdefault("components", []).append({"name": "ROOM_CONTROL", "room_logic": logic, "zone": "CONTROL",
                                              "note": "Room logic: section 1 (RÉGLAGES)\nis the only room-specific part."})
    spec.setdefault("zones", {}).setdefault("CONTROL", {"fill": "#4043A047"})
    panel = brief.get("panel", {})
    if panel is not False:
        spec.setdefault("ucis", []).append({"name": name, "room_panel": {"logic": "ROOM_CONTROL", **(panel or {})}})
        summary.append(f"touch panel {name!r} ({(panel or {}).get('theme', 'sombre')}, "
                       f"{(panel or {}).get('format', '1280x800')}) bound to the room logic")
    if brief.get("core"):
        spec.setdefault("core", {}).update(brief["core"])
    extra = copy.deepcopy(brief.get("extra") or {})
    for key in MERGED:
        spec.setdefault(key, []).extend(extra.pop(key, []))
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(spec.get(k), dict):
            spec[k].update(v)
        else:
            spec[k] = v
    spec = {k: v for k, v in spec.items() if v not in ([], {})}
    return {"spec": spec, "summary": summary, "roles": roles,
            "next": "Read the spec, change what the room needs (any part), then deliver_design(spec=..., path=...) "
                    "builds it and proves it: checks, audit, panel lint, Designer's Check Design, emulation, "
                    "one scenario per mode."}


def _modes_off_on(words: dict, on: list[dict]) -> dict:
    off = {"name": "Off", "label": words["off"], "mic_mute": True, "volumes_muted": True}
    return {"modes": [off, *on], "start_mode": "Off", "idle_mode": "Off"}


def _meeting(brief: dict, words: dict):
    dante = brief.get("mics", "core") == "dante"
    mics, spk = brief.get("mic_inputs", [1, 2]), brief.get("speakers", [1, 2] if dante else [3, 4])
    if dante:
        inc = {"template": "conference_usb_dante_mic", "params": {"SPK_L": spk[0], "SPK_R": spk[1]}}
        what = "a Dante ceiling mic with its own AEC (its Dante subscription is yours to set on MIC)"
    else:
        inc = {"template": "conference_core_aec",
               "params": {"MIC_1": mics[0], "MIC_2": mics[1], "SPK_L": spk[0], "SPK_R": spk[1]}}
        what = f"two analog mics on Flex inputs {mics[0]} and {mics[1]}, AEC in the Core"
    spec = {"include": [inc], "components": []}
    mic_mute = {"blocks": ["MIC_MUTE"]}
    if brief.get("teams", True):
        spec["components"].append({"name": "USB_HID", "inventory": "HID Conferencing", "zone": "CONTROL",
                                   "note": "Teams / Zoom mute, kept in step\nwith the room's mic mute."})
        mic_mute["hid"] = "USB_HID"
    logic = {"volumes": [{"name": words["room"], "block": "VOL", "min": -40, "max": 0, "default": -15, "step": 2}],
             "mic_mute": mic_mute,
             **_modes_off_on(words, [{"name": "Meeting", "label": words["meeting"], "mic_mute": False,
                                      "volumes_muted": False}])}
    summary = [f"meeting room: PC over the Core's USB speakerphone bridge, {what}, speakers on Flex outputs "
               f"{spk[0]}/{spk[1]}", "modes: Off (mics and speakers muted) and Meeting"
               + (", Teams/Zoom mute synced over USB HID" if "hid" in mic_mute else "")]
    return spec, logic, summary, {}


def _divisible(brief: dict, words: dict):
    rooms = brief.get("rooms", [f"{words['room']} A", f"{words['room']} B"])
    ins, spk = brief.get("inputs", [1, 2]), brief.get("speakers", [1, 2])
    spec = {"include": [{"template": "divisible_room",
                         "params": {"PGM_A": ins[0], "PGM_B": ins[1], "SPK_A": spk[0], "SPK_B": spk[1]}}]}

    def wall(open_: bool) -> list[dict]:          # the routing itself, and the wall's own state for the panel
        return [{"block": "ROUTE", "control": "input_1_output_2_mute", "value": not open_},
                {"block": "ROUTE", "control": "input_2_output_1_mute", "value": not open_},
                {"block": "WALL", "control": "WallOpen", "value": open_}]
    vols = [{"name": r, "block": b, "min": -40, "max": 0, "default": -15, "step": 2}
            for r, b in zip(rooms, ("VOL_A", "VOL_B"))]
    logic = {"volumes": vols, **_modes_off_on(words, [
        {"name": "Separate", "label": words["split"], "volumes_muted": False, "set": wall(False)},
        {"name": "Combined", "label": words["joined"], "volumes_muted": False, "set": wall(True)}])}
    logic["modes"][0]["set"] = wall(False)
    summary = [f"divisible room: {rooms[0]} (Flex in {ins[0]} -> out {spk[0]}) and {rooms[1]} "
               f"(Flex in {ins[1]} -> out {spk[1]}), one movable wall",
               "modes: Off, Separate (each room its own source), Combined (both rooms hear both sources)"]
    return spec, logic, summary, {}


def _auditorium(brief: dict, words: dict):
    sources = brief.get("sources", [{"label": "PC", "inputs": [1, 2]}, {"label": "HDMI", "inputs": [3, 4]}])
    mics = brief.get("mics", [5, 6])
    zones = brief.get("zones", [{"name": words["room"], "speakers": [1, 2]}])
    if not 1 <= len(sources) <= 6:
        raise ValueError("auditorium: 1 to 6 sources")
    out_names = [f"{z['name']} {side}" for z in zones for side in ("L", "R")]
    comps = [
        {"name": "FLEX_IN", "inventory": "Flex In", "zone": "SOURCES", "label": "Inputs",
         "note": "Sources and speech mics.\nMic gain set on the Flex input."},
        {"name": "SELECT", "class": "router_with_output", "zone": "SOURCES", "label": "Source",
         "properties": {"n_inputs": len(sources), "n_outputs": 1, "multi_channel_type": 2},
         "note": "Program source, chosen\nby the room logic."},
    ]
    wires = []
    for i, s in enumerate(sources):
        left, right = (s["inputs"] + s["inputs"])[:2]
        wires += [[f"FLEX_IN.out.{left}", f"SELECT.in.{2 * i + 1}", f"{s['label']} L"],
                  [f"FLEX_IN.out.{right}", f"SELECT.in.{2 * i + 2}", f"{s['label']} R"]]
    n_in = 2 + len(mics)
    mix_values = {}
    for o, _ in enumerate(out_names, 1):
        side = (o - 1) % 2 + 1                     # program L to the L outputs, R to the R outputs
        for i in (1, 2):
            mix_values[f"input_{i}_output_{o}_mute"] = i != side
        for i in range(3, n_in + 1):               # mics to every output, -6 dB in each side
            mix_values[f"input_{i}_output_{o}_gain"] = -6
    mix_values.update({"input_1_label": "Program L", "input_2_label": "Program R",
                       **{f"input_{i + 3}_label": f"Mic {m}" for i, m in enumerate(mics)},
                       **{f"output_{o}_label": n for o, n in enumerate(out_names, 1)}})
    if mics:
        comps.append({"name": "MIC_VOL", "class": "gain", "zone": "SOURCES", "label": "Speech mics",
                      "properties": {"multi_channel_type": 1, "multi_channel_count": len(mics), "max_gain": 0,
                                     "min_gain": -100},
                      "values": {"gain": -10}, "note": "Speech mics to the PA:\nset below feedback on site."})
        for i, m in enumerate(mics, 1):
            wires += [[f"FLEX_IN.out.{m}", f"MIC_VOL.in.{i}", f"Mic {m}"],
                      [f"MIC_VOL.out.{i}", f"MIX.in.{i + 2}", f"Mic {m} vol"]]
    comps.append({"name": "MIX", "class": "mixer", "zone": "SOURCES", "label": "PA mix",
                  "properties": {"n_inputs": n_in, "n_stereo_inputs": 0, "n_outputs": len(out_names),
                                 "n_stereo_outputs": 0, "crosspoint_mute": True, "label_controls": True},
                  "values": mix_values, "note": "Program and mics\nto every zone."})
    wires += [["SELECT.out.1", "MIX.in.1", "Program L"], ["SELECT.out.2", "MIX.in.2", "Program R"]]
    flex_out = {}
    volumes = []
    for zi, z in enumerate(zones):
        p = f"Z{zi + 1}_"
        zone = z["name"].upper()
        comps += [
            {"name": p + "VOL", "class": "gain", "zone": zone, "label": f"{z['name']} volume",
             "properties": {"multi_channel_type": 2, "max_gain": 0, "min_gain": -100}},
            {"name": p + "EQ", "class": "equalizer_parametric", "zone": zone, "label": f"{z['name']} EQ",
             "properties": {"multi_channel_type": 2, "n_bands": 6, "bandwidth_q_factor": 1},
             "values": {f"bypass_{b}": True for b in range(1, 7)}, "note": "Flat, tuned on site."},
            {"name": p + "LIM", "class": "limiter_peak", "zone": zone, "label": f"{z['name']} limiter",
             "properties": {"multi_channel_type": 2, "b_has_sidechain": False}, "values": {"threshold_level": -3}},
        ]
        left, right = z.get("speakers", [2 * zi + 1, 2 * zi + 2])
        flex_out.update({f"channel_{left}_flex_output_enable": True, f"channel_{right}_flex_output_enable": True})
        for side, ch in ((1, left), (2, right)):
            o = 2 * zi + side
            wires += [[f"MIX.out.{o}", f"{p}VOL.in.{side}", out_names[o - 1]],
                      [f"{p}VOL.out.{side}", f"{p}EQ.in.{side}", f"{out_names[o - 1]} vol"],
                      [f"{p}EQ.out.{side}", f"{p}LIM.in.{side}", f"{out_names[o - 1]} EQ"],
                      [f"{p}LIM.out.{side}", f"SPK.in.{ch}", f"Spk {out_names[o - 1]}"]]
        volumes.append({"name": z["name"], "block": p + "VOL", "min": -40, "max": 0, "default": -15, "step": 2})
    comps.append({"name": "SPK", "inventory": "Flex Out", "zone": "OUTPUTS", "label": "Speakers", "values": flex_out,
                  "note": "Set Max Level to the amps."})
    if mics:
        volumes.append({"name": words["mics"], "block": "MIC_VOL", "min": -30, "max": 0, "default": -10, "step": 2})
    on = [{"name": "Talk", "label": words["talk"], "volumes_muted": False, "source": 1}]
    if len(sources) > 1:
        on.append({"name": "Film", "label": words["film"], "volumes_muted": False, "source": 2})
    logic = {"volumes": volumes,
             "sources": {"block": "SELECT", "control": "select.1",
                         "choices": [{"label": s["label"], "value": i} for i, s in enumerate(sources, 1)]},
             **_modes_off_on(words, on)}
    del logic["modes"][0]["mic_mute"]               # no mic mute button: the mics have their own volume and mute
    spec = {"zones": {"SOURCES": {"fill": "#401E88E5"}, "OUTPUTS": {"fill": "#40FB8C00"},
                      **{z["name"].upper(): {"fill": "#40FB8C00"} for z in zones}},
            "components": comps, "wires": wires}
    summary = [f"auditorium: {len(sources)} sources ({', '.join(s['label'] for s in sources)}), "
               f"{len(mics)} speech mics to the PA, {len(zones)} speaker zone(s): "
               + ", ".join(f"{z['name']} on Flex out {z.get('speakers', [2 * i + 1, 2 * i + 2])}" for i, z in enumerate(zones)),
               "modes: Off, " + ", ".join(m["label"] for m in on)]
    return spec, logic, summary, {}
