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
  divisible   rooms ["Salle A", "Salle B", "Salle C"] (2 to 8 in a row, or count), inputs [1, 2, 3] (program
              source of each room), speakers [4, 5, 6], wall_names, sensors [{"block", "control"}] per wall
  training    a meeting room with more mics and a camera that follows who speaks: mic_inputs [1, 2, 3, 4] (1 to 6,
              AEC in the Core), speakers [5, 6], camera {"driver": "visca", "host": ...} (any devices driver;
              preset N = mic N, preset 0 = the wide shot), teams
  paging      zones [{"name": "Hall", "speakers": [3]}, ...] (1 to 8), music 1, page_mic 2 (Flex inputs)
  auditorium  sources [{"label": "PC", "inputs": [1, 2]}, ...] (Flex inputs L, R; 1 to 6 sources),
              mics [5, 6] (Flex inputs of the speech mics, to the PA), zones [{"name": "Salle", "speakers": [1, 2]}]

The result is a plain spec (templates included by name, the logic and the panel as room_logic and
room_panel), so it reads in a minute and every part can be changed before deliver_design builds and proves it.
"""

from __future__ import annotations

import copy

from qsys_mcp import roomlogic

TYPES = ("meeting", "divisible", "auditorium", "paging", "training")
MERGED = ("components", "wires", "signals", "graphics", "snapshot_banks", "named_controls", "ucis", "inventory")
LABELS = {
    "fr": {"off": "Éteint", "meeting": "Réunion", "split": "Séparées", "joined": "Réunies", "talk": "Conférence",
           "film": "Projection", "mics": "Micros", "room": "Salle", "on": "Marche", "page": "Appel",
           "music": "Musique", "wall": "Mur", "camera": "Caméra", "follow": "Suivi caméra"},
    "en": {"off": "Off", "meeting": "Meeting", "split": "Separate", "joined": "Combined", "talk": "Presentation",
           "film": "Film", "mics": "Mics", "room": "Room", "on": "On", "page": "Page",
           "music": "Music", "wall": "Wall", "camera": "Camera", "follow": "Camera follow"},
}


def build(brief: dict) -> dict:
    """{"spec", "summary", "roles", "next"} for the brief."""
    kind = brief.get("type")
    if kind not in TYPES:
        raise ValueError(f"type must be one of {', '.join(TYPES)}")
    lang = brief.get("lang", "fr")
    words = LABELS.get(lang, LABELS["fr"])
    name = brief.get("name") or words["room"]
    spec, logic, summary, roles = {"meeting": _meeting, "divisible": _divisible, "auditorium": _auditorium, "paging": _paging, "training": _training}[kind](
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
    if roles:
        spec["roles"] = roles
    spec = {k: v for k, v in spec.items() if v not in ([], {})}
    return {"spec": spec, "summary": summary, "roles": roles,
            "next": "Read the spec, change what the room needs (any part; spec.roles tells the audit what is what), then deliver_design(spec=..., path=...) "
                    "builds it and proves it: checks, audit, panel lint, Designer's Check Design, emulation, "
                    "one scenario per mode."}


def _flex(ins: list[int], outs: list[int]) -> None:
    """A Flex channel is an input or an output, never both."""
    both = sorted(set(ins) & set(outs))
    if both:
        raise ValueError(f"Flex channel(s) {both} used as input and as output: give inputs and speakers different channels")
    if len(set(ins) | set(outs)) > 8:
        raise ValueError(f"{len(set(ins) | set(outs))} Flex channels needed: a Core 8 Flex / 110f has 8 "
                         "(use an I/O frame or Dante for the rest, through extra)")


def _modes_off_on(words: dict, on: list[dict]) -> dict:
    off = {"name": "Off", "label": words["off"], "mic_mute": True, "volumes_muted": True}
    return {"modes": [off, *on], "start_mode": "Off", "idle_mode": "Off"}


def _meeting(brief: dict, words: dict):
    dante = brief.get("mics", "core") == "dante"
    mics, spk = brief.get("mic_inputs", [1, 2]), brief.get("speakers", [1, 2] if dante else [3, 4])
    _flex([] if dante else mics, spk)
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
        mic_mute["wake_mode"] = "Meeting"           # a call started from the Teams console wakes the room
    logic = {"volumes": [{"name": words["room"], "block": "VOL", "min": -40, "max": 0, "default": -15, "step": 2}],
             "mic_mute": mic_mute,
             **_modes_off_on(words, [{"name": "Meeting", "label": words["meeting"], "mic_mute": False,
                                      "volumes_muted": False}])}
    summary = [f"meeting room: PC over the Core's USB speakerphone bridge, {what}, speakers on Flex outputs "
               f"{spk[0]}/{spk[1]}", "modes: Off (mics and speakers muted) and Meeting"
               + (", Teams/Zoom mute synced over USB HID, a call wakes the room" if "hid" in mic_mute else ""),
               "AEC reference: the limiter outputs that feed the speakers, summed to mono (traced by deliver_design)",
               "on site: phantom power and preamp gain per mic (speech around -20 dBFS average), an HPF at 80-100 Hz "
               "before the AEC if the room is boomy, AEC NLP and noise reduction"
               + (", the mic's own AEC set to use the REF Dante channel, at the lowest Dante latency" if dante else "")]
    return spec, logic, summary, ({"aec_reference": "REF.in.1", "mics": ["MIC"]} if dante else {})


LETTERS = "ABCDEFGH"


def _training(brief: dict, words: dict):
    """The meeting room's audio (AEC per mic in the Core, automix, reference after the limiter) with 1 to 6 mics,
    and a camera driven by the automixer: the mic that speaks gets its preset, silence brings the wide shot."""
    from qsys_mcp import templates
    mics = brief.get("mic_inputs", [1, 2, 3, 4])
    spk = brief.get("speakers", [len(mics) + 1, len(mics) + 2])
    if not 1 <= len(mics) <= 6:
        raise ValueError("training: 1 to 6 mics")
    _flex(mics, spk)
    base = templates.expand({"include": [{"template": "conference_core_aec",
                                          "params": {"MIC_1": mics[0], "MIC_2": mics[min(1, len(mics) - 1)],
                                                     "SPK_L": spk[0], "SPK_R": spk[1]}}]})
    n = len(mics)
    for c in base["components"]:
        if c["name"] == "AEC":
            c["properties"]["channel_count"], c["label"] = n, f"AEC {n} ch"
        if c["name"] == "AMX":
            c["properties"]["n_channels"] = n
            c["note"] = "Gain-sharing, after the AEC.\nchannel_N_open drives the camera."
    base["wires"] = [w for w in base["wires"] if not (w[1].startswith("AEC.in.") and w[1] != "AEC.in.Reference")
                     and not (w[0].startswith("AEC.out.") and w[1].startswith("AMX.in."))]
    for i, ch in enumerate(mics, 1):
        base["wires"] += [[f"FLEX_IN.out.{ch}", f"AEC.in.{i}", f"Mic {i}"], [f"AEC.out.{i}", f"AMX.in.{i}", f"Mic {i} AEC"]]
    cam = {"name": brief.get("camera_name", words["camera"]),
           **{"driver": "visca", "host": "192.168.1.60"}, **(brief.get("camera") or {})}
    spec, logic, summary, roles = _meeting({**brief, "mics": "core", "mic_inputs": (mics * 2)[:2], "speakers": spk},
                                                  words)     # its audio is replaced below
    spec.pop("include")
    spec["components"] = base["components"] + spec["components"]
    spec["wires"] = base["wires"]
    spec["signals"] = base.get("signals", [])
    spec["zones"] = base.get("zones", {})
    spec["core"] = {**base.get("core", {}), **spec.get("core", {})}       # the USB speakerphone bridge
    logic["devices"] = [{**cam, "on_in": ["Meeting"]}]
    logic["camera_follow"] = {"mics": [{"gate": {"block": "AMX", "control": f"channel_{i}_open"},
                                        "shot": {"device": cam["name"], "preset": i}} for i in range(1, n + 1)],
                              "home": {"device": cam["name"], "preset": 0}, "hold": 1.5, "release": 5}
    summary[0] = (f"training room: PC over the Core's USB speakerphone bridge, {n} mics on Flex inputs "
                  f"{', '.join(map(str, mics))} (one AEC channel each), speakers on Flex outputs {spk[0]}/{spk[1]}")
    summary.insert(2, f"camera {cam['name']!r} ({cam['driver']} at {cam['host']}): follows the automixer (mic N -> preset N "
                      "after 1.5 s), wide shot (preset 0) after 5 s of silence; a CameraFollow button turns it off; "
                      "store the presets on site")
    return spec, logic, summary, roles


def _divisible(brief: dict, words: dict):
    """2 to 8 rooms in a row with movable walls between them: each room plays its own source; rooms joined by
    open walls all play the source of the first room of the group (never two programs summed)."""
    n = len(brief.get("rooms") or []) or int(brief.get("count", 2))
    if not 2 <= n <= 8:
        raise ValueError("divisible: 2 to 8 rooms")
    rooms = brief.get("rooms") or [f"{words['room']} {LETTERS[i]}" for i in range(n)]
    ins = brief.get("inputs") or list(range(1, n + 1))
    spk = brief.get("speakers") or list(range(n + 1, 2 * n + 1))
    if len(ins) != n or len(spk) != n:
        raise ValueError(f"divisible: give one input and one speaker channel per room ({n})")
    _flex(ins, spk)
    sensors = brief.get("sensors") or []
    route_values = {}
    for o in range(1, n + 1):
        for i in range(1, n + 1):
            route_values[f"input_{i}_output_{o}_gain"] = 0
            route_values[f"input_{i}_output_{o}_mute"] = i != o
    route_values.update({**{f"input_{i}_label": f"Source {r}" for i, r in enumerate(rooms, 1)},
                         **{f"output_{o}_label": r for o, r in enumerate(rooms, 1)}})
    comps = [{"name": "FLEX_IN", "inventory": "Flex In", "zone": "SOURCES", "label": "Inputs",
              "note": "One program source per room,\nabout -20 dBFS."},
             {"name": "ROUTE", "class": "mixer", "zone": "ROUTING", "label": f"Room routing\n{n} x {n}",
              "properties": {"n_inputs": n, "n_stereo_inputs": 0, "n_outputs": n, "n_stereo_outputs": 0,
                             "input_bank_strategy": 0, "output_bank_strategy": 0, "crosspoint_mute": True,
                             "pan_strategy": 0, "label_controls": True},
              "values": route_values, "note": "Set by the room logic from the walls:\na group plays its first room's source."}]
    wires, volumes, flex_out = [], [], {}
    for k, (room, i, o) in enumerate(zip(rooms, ins, spk), 1):
        L = LETTERS[k - 1]
        comps += [{"name": f"VOL_{L}", "class": "gain", "zone": f"{words['room'].upper()} {L}", "label": f"Volume {room}",
                   "properties": {"multi_channel_type": 1, "multi_channel_count": 1, "max_gain": 0, "min_gain": -100},
                   "values": {"gain": -15}},
                  {"name": f"LIM_{L}", "class": "limiter_peak", "zone": f"{words['room'].upper()} {L}", "label": f"Limiter {room}",
                   "properties": {"multi_channel_type": 1, "multi_channel_count": 1, "b_has_sidechain": False},
                   "values": {"threshold_level": -3}}]
        wires += [[f"FLEX_IN.out.{i}", f"ROUTE.in.{k}", f"Src {L}"], [f"ROUTE.out.{k}", f"VOL_{L}.in.1", f"Room {L}"],
                  [f"VOL_{L}.out.1", f"LIM_{L}.in.1", f"Room {L} vol"], [f"LIM_{L}.out.1", f"SPK.in.{o}", f"Spk {L}"]]
        flex_out[f"channel_{o}_flex_output_enable"] = True
        volumes.append({"name": room, "block": f"VOL_{L}", "min": -40, "max": 0, "default": -15, "step": 2})
    comps.append({"name": "SPK", "inventory": "Flex Out", "zone": "OUTPUTS", "label": "Speakers", "values": flex_out,
                  "note": "Set Max Level to the amps."})
    walls = []
    for k in range(n - 1):
        w = {"name": brief.get("wall_names", [None] * n)[k] if brief.get("wall_names") else
             f"{words['wall']} {LETTERS[k]}-{LETTERS[k + 1]}"}
        if k < len(sensors) and sensors[k]:
            w["sensor"] = sensors[k]
        walls.append(w)
    closed, opened = [False] * (n - 1), [True] * (n - 1)
    logic = {"volumes": volumes, "partitions": {"block": "ROUTE", "rooms": rooms, "walls": walls, "link_volumes": True},
             **_modes_off_on(words, [{"name": "Separate", "label": words["split"], "volumes_muted": False, "walls": closed},
                                     {"name": "Combined", "label": words["joined"], "volumes_muted": False, "walls": opened}])}
    logic["modes"][0]["walls"] = closed
    del logic["modes"][0]["mic_mute"]               # no mics in this room
    zones = {"SOURCES": {"fill": "#40D32F2F"}, "ROUTING": {"fill": "#401E88E5"}, "OUTPUTS": {"fill": "#40FB8C00"},
             **{f"{words['room'].upper()} {LETTERS[k]}": {"fill": "#4043A047"} for k in range(n)}}
    summary = [f"divisible room: {n} rooms in a row (" + ", ".join(f"{r}: Flex in {i} -> out {o}" for r, i, o in zip(rooms, ins, spk))
               + f"), {n - 1} movable wall(s)",
               "modes: Off, Separate (each room its own source), Combined (all walls open, the first room's source "
               "everywhere); each wall also has its own button" + (" and its sensor" if sensors else "")
               + ", any mix of open walls works (rooms joined share one volume)",
               "a partition sensor per wall: sensors [{\"block\": ..., \"control\": ...}] (a GPIO input, in extra)"]
    return {"components": comps, "wires": wires, "zones": zones}, logic, summary, {}


def _paging(brief: dict, words: dict):
    """Background music in several zones, a paging mic that ducks the music and speaks in the zones picked."""
    zones = brief.get("zones") or [{"name": f"Zone {i}"} for i in (1, 2)]
    if not 1 <= len(zones) <= 8:
        raise ValueError("paging: 1 to 8 zones")
    music, mic = brief.get("music", 1), brief.get("page_mic", 2)
    for zi, z in enumerate(zones):
        z.setdefault("speakers", [zi + 3])
    _flex([music, mic], [ch for z in zones for ch in z["speakers"]])
    n = len(zones)
    zv = {}
    for o in range(1, n + 1):
        zv.update({f"input_1_output_{o}_gain": 0, f"input_1_output_{o}_mute": True,
                   f"input_2_output_{o}_gain": 0, f"input_2_output_{o}_mute": False})
    zv.update({"input_1_label": "Page", "input_2_label": "Music", **{f"output_{o}_label": z["name"] for o, z in enumerate(zones, 1)}})
    comps = [{"name": "FLEX_IN", "inventory": "Flex In", "zone": "SOURCES", "label": "Inputs", "note": "Music and paging mic."},
             {"name": "MUSIC_VOL", "class": "gain", "zone": "SOURCES", "label": "Music level",
              "properties": {"multi_channel_type": 1, "multi_channel_count": 1, "max_gain": 0, "min_gain": -100},
              "values": {"gain": -6}},
             {"name": "PAGE_MIC", "class": "gain", "zone": "PAGING", "label": "Page mic",
              "properties": {"multi_channel_type": 1, "multi_channel_count": 1, "max_gain": 0, "min_gain": -100},
              "values": {"gain": 0, "mute": True}, "note": "Closed until the Page button\nis held."},
             {"name": "DUCK", "class": "priority_ducker", "zone": "PAGING", "label": "Ducker", "properties": {"n_channels": 1},
              # a Priority Ducker also mixes its Priority input into its outputs: at -100 dB the page
              # reaches only the zones chosen on ZONES, never every zone through the music
              "values": {"threshold_level": -40, "depth": 20, "priority_gain": -100},
              "note": "Music down 20 dB\nwhile the page speaks.\nPriority Gain -100: the page\nonly goes through ZONES."},
             {"name": "ZONES", "class": "mixer", "zone": "PAGING", "label": f"Zones\n2 x {n}",
              "properties": {"n_inputs": 2, "n_stereo_inputs": 0, "n_outputs": n, "n_stereo_outputs": 0,
                             "input_bank_strategy": 0, "output_bank_strategy": 0, "crosspoint_mute": True,
                             "pan_strategy": 0, "label_controls": True},
              "values": zv, "note": "Page -> zone N: input_1_output_N_mute\n(set by the zone buttons)."}]
    wires = [[f"FLEX_IN.out.{music}", "MUSIC_VOL.in.1", "Music in"], ["MUSIC_VOL.out.1", "DUCK.in.1", "Music"],
             [f"FLEX_IN.out.{mic}", "PAGE_MIC.in.1", "Page mic"], ["PAGE_MIC.out.1", "DUCK.in.Priority", "Page"],
             ["PAGE_MIC.out.1", "ZONES.in.1", "Page"], ["DUCK.out.1", "ZONES.in.2", "Music ducked"]]
    volumes, switches, flex_out = [], [], {}
    page_word = words["page"]
    for k, z in enumerate(zones, 1):
        p = f"Z{k}_"
        comps += [{"name": p + "VOL", "class": "gain", "zone": "ZONES", "label": f"{z['name']} volume",
                   "properties": {"multi_channel_type": 1, "multi_channel_count": 1, "max_gain": 0, "min_gain": -100},
                   "values": {"gain": -10}},
                  {"name": p + "LIM", "class": "limiter_peak", "zone": "ZONES", "label": f"{z['name']} limiter",
                   "properties": {"multi_channel_type": 1, "multi_channel_count": 1, "b_has_sidechain": False},
                   "values": {"threshold_level": -3}}]
        wires += [[f"ZONES.out.{k}", f"{p}VOL.in.1", z["name"]], [f"{p}VOL.out.1", f"{p}LIM.in.1", f"{z['name']} vol"]]
        for j, ch in enumerate(z["speakers"]):
            wires.append([f"{p}LIM.out.1", f"SPK.in.{ch}", f"Spk {z['name']}" if j == 0 else None])
            flex_out[f"channel_{ch}_flex_output_enable"] = True
        volumes.append({"name": z["name"], "block": p + "VOL", "min": -40, "max": 0, "default": -10, "step": 2})
        switches.append({"name": f"{page_word} {z['name']}", "block": "ZONES", "control": f"input_1_output_{k}_mute",
                         "on": False, "off": True})
    wires = [w if w[2] else w[:2] for w in wires]
    switches.insert(0, {"name": page_word, "block": "PAGE_MIC", "control": "mute", "on": False, "off": True, "momentary": True})
    volumes.append({"name": words["music"], "block": "MUSIC_VOL", "min": -40, "max": 0,
                    "default": -6, "step": 2})
    comps.append({"name": "SPK", "inventory": "Flex Out", "zone": "ZONES", "label": "Speakers", "values": flex_out,
                  "note": "Set Max Level to the amps."})
    logic = {"volumes": volumes, "switches": switches,
             **_modes_off_on(words, [{"name": "On", "label": words["on"],
                                      "volumes_muted": False}])}
    del logic["modes"][0]["mic_mute"]
    logic["modes"][0]["set"] = [{"block": "PAGE_MIC", "control": "mute", "value": True}]
    summary = [f"paging and music: {n} zone(s) (" + ", ".join(f"{z['name']} on Flex out {z['speakers']}" for z in zones)
               + f"), music on Flex in {music}, paging mic on Flex in {mic}",
               f"hold {page_word!r} to speak in the zones whose {page_word} button is on; the music ducks 20 dB meanwhile",
               "modes: Off (everything muted), On; a volume per zone and for the music",
               "on site: page mic preamp and phantom, ducker threshold to the mic's level, a chime (extra) if wanted"]
    return {"components": comps, "wires": wires,
            "zones": {"SOURCES": {"fill": "#40D32F2F"}, "PAGING": {"fill": "#408E24AA"}, "ZONES": {"fill": "#40FB8C00"}}}, \
        logic, summary, {}


def _auditorium(brief: dict, words: dict):
    sources = brief.get("sources", [{"label": "PC", "inputs": [1, 2]}, {"label": "HDMI", "inputs": [3, 4]}])
    mics = brief.get("mics", [5, 6])
    zones = brief.get("zones", [{"name": words["room"], "speakers": [7, 8]}])
    if not 1 <= len(sources) <= 6:
        raise ValueError("auditorium: 1 to 6 sources")
    for zi, z in enumerate(zones):
        z.setdefault("speakers", [2 * zi + 7, 2 * zi + 8])
    _flex([ch for x in sources for ch in x["inputs"]] + list(mics), [ch for z in zones for ch in z["speakers"]])
    out_names = [f"{z['name']} {side}" for z in zones for side in ("L", "R")]
    comps = [
        {"name": "FLEX_IN", "inventory": "Flex In", "zone": "SOURCES", "label": "Inputs",
         "note": "Sources and speech mics.\nMics: phantom and preamp on site."},
        {"name": "SELECT", "class": "router_with_output", "zone": "SOURCES", "label": "Source",
         "properties": {"n_inputs": len(sources), "n_outputs": 1, "multi_channel_type": 2},
         "note": "Program source, chosen\nby the room logic."},
    ]
    wires = []
    for i, src in enumerate(sources):
        left, right = (src["inputs"] + src["inputs"])[:2]
        wires += [[f"FLEX_IN.out.{left}", f"SELECT.in.{2 * i + 1}", f"{src['label']} L"],
                  [f"FLEX_IN.out.{right}", f"SELECT.in.{2 * i + 2}", f"{src['label']} R"]]
    n_in = 3 if mics else 2                       # program L, program R, the mics' automix
    mix_values = {}
    for o, _ in enumerate(out_names, 1):
        side, main = (o - 1) % 2 + 1, o <= 2     # program L to L outputs, R to R; mics to the main zone only
        for i in (1, 2):
            mix_values[f"input_{i}_output_{o}_gain"] = 0
            mix_values[f"input_{i}_output_{o}_mute"] = i != side
        if mics:
            mix_values[f"input_3_output_{o}_gain"] = -6
            mix_values[f"input_3_output_{o}_mute"] = not main
    mix_values.update({"input_1_label": "Program L", "input_2_label": "Program R",
                       **({"input_3_label": "Speech mics"} if mics else {}),
                       **{f"output_{o}_label": n for o, n in enumerate(out_names, 1)}})
    if mics:
        comps += [
            {"name": "AMX", "class": "auto_mixer", "zone": "SOURCES", "label": "Speech automix",
             "properties": {"n_channels": len(mics), "output_choice": "Mix Only"},
             "note": "Gain sharing: one open mic\nat a time keeps feedback away."},
            {"name": "MIC_VOL", "class": "gain", "zone": "SOURCES", "label": "Speech mics",
             "properties": {"multi_channel_type": 1, "multi_channel_count": 1, "max_gain": 0, "min_gain": -100},
             "values": {"gain": 0, "mute": True},
             "note": "Mics level and mute (panel).\nRing out with the zone EQ on site."}]
        for i, m in enumerate(mics, 1):
            wires.append([f"FLEX_IN.out.{m}", f"AMX.in.{i}", f"Mic {m}"])
        wires += [["AMX.out.Mix Output", "MIC_VOL.in.1", "Speech mix"], ["MIC_VOL.out.1", "MIX.in.3", "Speech"]]
    comps.append({"name": "MIX", "class": "mixer", "zone": "SOURCES", "label": "PA mix",
                  "properties": {"n_inputs": n_in, "n_stereo_inputs": 0, "n_outputs": len(out_names),
                                 "n_stereo_outputs": 0, "crosspoint_mute": True, "label_controls": True},
                  "values": mix_values, "note": "Program to every zone, speech\nto the main zone only."})
    wires += [["SELECT.out.1", "MIX.in.1", "Program L"], ["SELECT.out.2", "MIX.in.2", "Program R"]]
    flex_out, volumes, zone_vols = {}, [], []
    for zi, z in enumerate(zones):
        p = f"Z{zi + 1}_"
        zone = z["name"].upper()
        comps += [
            {"name": p + "VOL", "class": "gain", "zone": zone, "label": f"{z['name']} volume",
             "properties": {"multi_channel_type": 2, "max_gain": 0, "min_gain": -100}, "values": {"gain": -15}},
            {"name": p + "EQ", "class": "equalizer_parametric", "zone": zone, "label": f"{z['name']} EQ",
             "properties": {"multi_channel_type": 2, "n_bands": 6, "bandwidth_q_factor": 1},
             "values": {f"bypass_{b}": True for b in range(1, 7)}, "note": "Flat: tune and ring out on site."},
            {"name": p + "LIM", "class": "limiter_peak", "zone": zone, "label": f"{z['name']} limiter",
             "properties": {"multi_channel_type": 2, "b_has_sidechain": False}, "values": {"threshold_level": -3}},
        ]
        left, right = z["speakers"]
        flex_out.update({f"channel_{left}_flex_output_enable": True, f"channel_{right}_flex_output_enable": True})
        for side, ch in ((1, left), (2, right)):
            o = 2 * zi + side
            wires += [[f"MIX.out.{o}", f"{p}VOL.in.{side}", out_names[o - 1]],
                      [f"{p}VOL.out.{side}", f"{p}EQ.in.{side}", f"{out_names[o - 1]} vol"],
                      [f"{p}EQ.out.{side}", f"{p}LIM.in.{side}", f"{out_names[o - 1]} EQ"],
                      [f"{p}LIM.out.{side}", f"SPK.in.{ch}", f"Spk {out_names[o - 1]}"]]
        volumes.append({"name": z["name"], "block": p + "VOL", "min": -40, "max": 0, "default": -15, "step": 2})
        zone_vols.append(p + "VOL")
    comps.append({"name": "SPK", "inventory": "Flex Out", "zone": "OUTPUTS", "label": "Speakers", "values": flex_out,
                  "note": "Set Max Level to the amps."})
    if mics:
        volumes.append({"name": words["mics"], "block": "MIC_VOL", "min": -30, "max": 0, "default": 0, "step": 2})
    on = [{"name": "Talk", "label": words["talk"], "volumes_muted": False, "source": 1}]
    if len(sources) > 1:                          # a film: the program plays, the mics stay closed
        on.append({"name": "Film", "label": words["film"], "source": 2,
                   "set": [{"block": b, "control": "mute", "value": False} for b in zone_vols]
                   + ([{"block": "MIC_VOL", "control": "mute", "value": True}] if mics else [])})
    logic = {"volumes": volumes,
             "sources": {"block": "SELECT", "control": "select.1",
                         "choices": [{"label": x["label"], "value": i} for i, x in enumerate(sources, 1)]},
             **_modes_off_on(words, on)}
    del logic["modes"][0]["mic_mute"]               # the mics' own volume and mute do it (muted when off)
    spec = {"zones": {"SOURCES": {"fill": "#401E88E5"}, "OUTPUTS": {"fill": "#40FB8C00"},
                      **{z["name"].upper(): {"fill": "#40FB8C00"} for z in zones}},
            "components": comps, "wires": wires}
    summary = [f"auditorium: {len(sources)} sources ({', '.join(x['label'] for x in sources)}), "
               f"{len(mics)} speech mics automixed to the main zone, {len(zones)} speaker zone(s): "
               + ", ".join(f"{z['name']} on Flex out {z['speakers']}" for z in zones),
               "modes: Off, " + ", ".join(m["label"] for m in on) + (" (mics closed)" if len(on) > 1 and mics else ""),
               "on site: ring out each zone with its EQ, add a feedback suppressor if the mics are far from the "
               "lectern; a delay zone needs an alignment delay (extra)"]
    roles = {"reinforced_mics": [f"FLEX_IN.out.{m}" for m in mics]} if mics else {}
    return spec, logic, summary, roles
