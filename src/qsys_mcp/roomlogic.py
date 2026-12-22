"""A room's control logic as one readable Text Controller, generated from a short configuration.

Every room gets the same script shape, so anyone can read and change it:

  1. RÉGLAGES   what changes from one project to the next: modes, volumes, mic mute, sources (a Lua table)
  2. OUTILS     small helpers
  3. ACTIONS    what a mode, a volume, the mic mute or a source does
  4. RETOURS    what the panel shows, always read back from the DSP (it can never disagree with it)
  5. ÉVÉNEMENTS buttons, and changes made elsewhere (another panel, QRC, the meeting app)

Only section 1 is generated; sections 2 to 5 are the same tested code in every room. Changing a room means
changing its RÉGLAGES table, in the design or with edit_design set_lua.

Configuration (Python dict / JSON):
  {"name": "Salle 1", "lang": "fr",
   "volumes": [{"name": "Salle", "block": "ROOM_VOL", "min": -40, "max": 0, "default": -20, "step": 2}],
   "mic_mute": {"blocks": ["MIC_MUTE"], "hid": "USB_HID"},          # hid: Teams/Zoom mute sync, optional
   "sources": {"block": "SRC", "control": "select", "choices": [{"label": "PC", "value": 1}, ...]},  # optional
   "modes": [{"name": "Off", "label": "Éteint", "mic_mute": true, "volumes_muted": true,
              "set": [{"block": "LAPTOP_IN", "control": "mute", "value": true}],
              "snapshot": {"controller": "MODES", "number": 1}, "source": 1}, ...],
   "start_mode": "Off", "idle_mode": "Off",     # idle_mode: mics and volumes stay muted while in it
   # optional, any room:
   "switches": [{"name": "Appel zone 1", "block": "PAGE_ROUTE", "control": "input_1_output_1_mute",
                 "on": false, "off": true, "momentary": false}],     # a button that sets a block's control
   "partitions": {"block": "ROUTE", "rooms": ["A", "B", "C"], "walls": [{"name": "Mur A-B",
                  "sensor": {"block": "GPIO", "control": "input_1"}}, ...], "link_volumes": true},
                  # movable walls: rooms joined by open walls hear the first room's source (an N x N mixer)
   "devices": [{"name": "Projecteur", "driver": "pjlink", "host": "192.168.1.50", "on_in": ["Talk"],
                "inputs": {"Talk": "31"}}]}   # displays, projectors, cameras, switchers driven by the modes
   "camera_follow": {"mics": [{"gate": {"block": "AMX", "control": "channel_1_open"},
                               "shot": {"device": "Caméra", "preset": 1}}, ...],     # or {"snapshot": {"controller", "number"}}
                     "home": {"device": "Caméra", "preset": 0}, "hold": 1.5, "release": 5}
                  # the camera goes to the mic that speaks (after hold s), back home after release s of silence
  A mode may also give "walls": [true, false] (open / closed, in order). Drivers: pjlink (projectors),
  samsung_mdc, sony_bravia (displays), extron_sis (switchers: input = tie "N!"), visca (cameras over TCP:
  input = preset recall), raw ({"commands": {"on": "...", "off": "...", "inputs": {"HDMI1": "..."}}}).
"""

from __future__ import annotations

import re

IDENT = re.compile(r"[^A-Za-z0-9_]")
TEXTS = {
    "fr": {"ready": "Salle prête.", "idle_mic": "Les micros restent coupés salle éteinte.",
           "idle_vol": "Allumez la salle pour régler le volume.", "mode": "Mode : ",
           "online": "connecté", "offline": "hors ligne", "bad_password": "mot de passe refusé",
           "bad_command": "commande impossible : ", "sensor": "Le capteur de la cloison décide de son état."},
    "en": {"ready": "Room ready.", "idle_mic": "Mics stay muted while the room is off.",
           "idle_vol": "Turn the room on to change the volume.", "mode": "Mode: ",
           "online": "online", "offline": "offline", "bad_password": "password refused",
           "bad_command": "can't send: ", "sensor": "The partition sensor decides this wall."},
}
DRIVER_PORTS = {"pjlink": 4352, "samsung_mdc": 1515, "sony_bravia": 20060, "extron_sis": 23, "visca": 5678, "raw": None}


def ident(name: str) -> str:
    import unicodedata
    plain = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode()   # Écran -> Ecran
    s = IDENT.sub("_", plain).strip("_") or "X"
    return s if s[0].isalpha() else "X" + s


_LUA_ESC = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _lua(v, indent: str = "") -> str:
    """A Python value as a readable Lua literal (tables over several lines when they hold tables)."""
    if v is None:
        return "nil"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError(f"{v} is not a number Lua can hold")
        return repr(v)
    if isinstance(v, str):
        return '"' + "".join(_LUA_ESC.get(c) or (f"\\{ord(c):03d}" if ord(c) < 32 or ord(c) == 127 else c)
                             for c in v) + '"'
    inner = indent + "  "
    if isinstance(v, list):
        if not v:
            return "{}"
        if all(not isinstance(x, (dict, list)) for x in v):
            return "{ " + ", ".join(_lua(x) for x in v) + " }"
        return "{\n" + "".join(f"{inner}{_lua(x, inner)},\n" for x in v) + indent + "}"
    if isinstance(v, dict):
        if not v:
            return "{}"
        items = [f"{k} = {_lua(x, inner)}" if re.match(r"^[A-Za-z_]\w*$", k) else f"[{_lua(k)}] = {_lua(x, inner)}"
                 for k, x in v.items()]
        if all(not isinstance(x, (dict, list)) or (isinstance(x, list) and all(not isinstance(y, (dict, list)) for y in x))
               for x in v.values()) and sum(len(i) for i in items) < 100:
            return "{ " + ", ".join(items) + " }"
        return "{\n" + "".join(f"{inner}{i},\n" for i in items) + indent + "}"
    raise TypeError(f"can't write {type(v).__name__} as Lua")


def validate(cfg: dict) -> list[str]:
    problems = []
    modes = cfg.get("modes") or []
    if not modes:
        problems.append("modes: give at least one mode")
    names = [m.get("name") for m in modes]
    if len(set(names)) != len(names) or not all(names):
        problems.append("modes: every mode needs a unique name")
    for k in ("start_mode", "idle_mode"):
        if cfg.get(k) and cfg[k] not in names:
            problems.append(f"{k}: {cfg[k]!r} is not one of the modes {names}")
    vnames = [v.get("name") for v in cfg.get("volumes", [])]
    for v in cfg.get("volumes", []):
        if not v.get("name") or not v.get("block"):
            problems.append("volumes: each needs a name and a block (a gain block)")
        if v.get("min", -40) >= v.get("max", 0):
            problems.append(f"volume {v.get('name')}: min must be below max")
    if len(set(vnames)) != len(vnames):
        problems.append("volumes: names must be unique")
    mm = cfg.get("mic_mute")
    if mm is not None and not (mm.get("blocks") or []):
        problems.append("mic_mute: give the blocks whose mute is the room's mic mute")
    if mm and mm.get("wake_mode") and mm["wake_mode"] not in names:
        problems.append(f"mic_mute.wake_mode: {mm['wake_mode']!r} is not one of the modes {names}")
    src = cfg.get("sources")
    if src is not None and (not src.get("block") or not src.get("choices")):
        problems.append("sources: give block, control and choices")
    for sw in cfg.get("switches", []):
        if not {"name", "block", "control"} <= set(sw):
            problems.append("switches: each needs name, block and control (and on / off values)")
    part = cfg.get("partitions")
    if part is not None:
        n = len(part.get("rooms") or [])
        if not part.get("block") or not 2 <= n <= 8:
            problems.append("partitions: give the routing mixer's block and 2 to 8 rooms")
        elif len(part.get("walls") or []) != n - 1:
            problems.append(f"partitions: {n} rooms in a row have {n - 1} walls")
        if part.get("link_volumes") and len(cfg.get("volumes", [])) < n:
            problems.append("partitions.link_volumes: give one volume per room, in the rooms' order")
    for d in cfg.get("devices", []):
        drv = d.get("driver")
        if drv not in DRIVER_PORTS:
            problems.append(f"device {d.get('name')}: driver must be one of {', '.join(DRIVER_PORTS)}")
        if not d.get("name") or not d.get("host"):
            problems.append("devices: each needs a name and a host (IP address)")
        if drv == "raw" and not (d.get("commands") and d.get("port")):
            problems.append(f"device {d.get('name')}: a raw device needs its port and commands")
        if drv in ("samsung_mdc", "sony_bravia", "visca"):
            for mn, x in (d.get("inputs") or {}).items():
                if isinstance(x, bool) or not isinstance(x, (int, float)) and not str(x).strip().isdigit():
                    problems.append(f"device {d.get('name')}: input for {mn!r} must be a number ({x!r})")
        for mn in list(d.get("on_in") or []) + list((d.get("inputs") or {}).keys()):
            if mn not in names:
                problems.append(f"device {d.get('name')}: {mn!r} is not one of the modes {names}")
    cf = cfg.get("camera_follow")
    if cf is not None:
        devs = {d.get("name") for d in cfg.get("devices", [])}
        for x in [m.get("shot") for m in cf.get("mics") or []] + [cf.get("home")]:
            if x and x.get("device") is not None and x["device"] not in devs:
                problems.append(f"camera_follow: {x['device']!r} is not one of the devices")
        if not cf.get("mics") or not all((m.get("gate") or {}).get("block") for m in cf["mics"]):
            problems.append("camera_follow: give each mic its gate {block, control} (an automixer's channel_N_open)")
    for m in modes:
        if m.get("walls") is not None and (not part or len(m["walls"]) != len(part.get("walls") or [])):
            problems.append(f"mode {m.get('name')}: walls needs one true/false per wall of partitions")
        for s in m.get("set", []):
            if not {"block", "control", "value"} <= set(s):
                problems.append(f"mode {m.get('name')}: each set needs block, control and value")
        if m.get("source") is not None and src and not 1 <= int(m["source"]) <= len(src["choices"]):
            problems.append(f"mode {m.get('name')}: source {m['source']} is not one of the {len(src['choices'])} choices")
    return problems


def controls(cfg: dict) -> list[dict]:
    """The Text Controller's controls (spec text_controller.controls)."""
    out = [{"name": "Mode", "type": "status_text"}, {"name": "Status", "type": "status_text"}]
    for m in cfg["modes"]:
        out.append({"name": f"Mode_{ident(m['name'])}", "type": "button", "button_type": "toggle"})
    for v in cfg.get("volumes", []):
        n = ident(v["name"])
        out += [{"name": f"Volume_{n}", "type": "knob", "unit": "dB", "min": v.get("min", -40), "max": v.get("max", 0)},
                {"name": f"VolumeUp_{n}", "type": "button", "button_type": "trigger"},
                {"name": f"VolumeDown_{n}", "type": "button", "button_type": "trigger"},
                {"name": f"Mute_{n}", "type": "button", "button_type": "toggle"}]
    if cfg.get("mic_mute"):
        out.append({"name": "MicMute", "type": "button", "button_type": "toggle"})
    src = cfg.get("sources")
    if src:
        out.append({"name": "Source", "type": "status_text"})
        out += [{"name": f"Source_{i}", "type": "button", "button_type": "toggle"} for i in range(1, len(src["choices"]) + 1)]
    for sw in cfg.get("switches", []):
        out.append({"name": f"Switch_{ident(sw['name'])}", "type": "button",
                    "button_type": "momentary" if sw.get("momentary") else "toggle"})
    for w in (cfg.get("partitions") or {}).get("walls", []):
        out.append({"name": f"Wall_{ident(w['name'])}", "type": "button", "button_type": "toggle"})
    if cfg.get("camera_follow"):
        out.append({"name": "CameraFollow", "type": "button", "button_type": "toggle"})
    for d in cfg.get("devices", []):
        n = ident(d["name"])
        out += [{"name": f"Dev_{n}_Power", "type": "button", "button_type": "toggle"},
                {"name": f"Dev_{n}_Status", "type": "status_text"}]
    return out


def settings(cfg: dict) -> dict:
    """Section 1 as data: what the Lua reads."""
    modes = []
    for m in cfg["modes"]:
        e = {"name": m["name"], "button": f"Mode_{ident(m['name'])}", "label": m.get("label", m["name"])}
        for k in ("mic_mute", "volumes_muted", "source", "walls"):
            if m.get(k) is not None:
                e[k] = m[k]
        if m.get("set"):
            e["set"] = [{"block": s["block"], "control": s["control"], "value": s["value"]} for s in m["set"]]
        if m.get("snapshot"):
            e["snapshot"] = {"controller": m["snapshot"]["controller"], "number": int(m["snapshot"]["number"])}
        modes.append(e)
    out = {"name": cfg.get("name", "Salle"), "start_mode": cfg.get("start_mode", modes[0]["name"]),
           "idle_mode": cfg.get("idle_mode"), "modes": modes,
           "volumes": [{"name": v["name"], "suffix": ident(v["name"]), "block": v["block"],
                        "gain": v.get("gain_control", "gain"), "mute": v.get("mute_control", "mute"),
                        "min": v.get("min", -40), "max": v.get("max", 0), "default": v.get("default", -20),
                        "step": v.get("step", 2)} for v in cfg.get("volumes", [])]}
    if cfg.get("mic_mute"):
        mm = cfg["mic_mute"]
        out["mic_mute"] = {"button": "MicMute", "blocks": list(mm["blocks"]), "control": mm.get("control", "mute")}
        if mm.get("hid"):
            out["mic_mute"]["hid"] = mm["hid"]
            if mm.get("wake_mode"):
                out["mic_mute"]["wake_mode"] = mm["wake_mode"]
    if cfg.get("sources"):
        s = cfg["sources"]
        out["sources"] = {"status": "Source", "block": s["block"], "control": s.get("control", "select"),
                          "choices": [{"label": c["label"], "value": c["value"]} for c in s["choices"]]}
    if cfg.get("switches"):
        out["switches"] = [{"name": sw["name"], "button": f"Switch_{ident(sw['name'])}", "block": sw["block"],
                            "control": sw["control"], "on": sw.get("on", True), "off": sw.get("off", False),
                            "idle_off": sw.get("idle_off", True)} for sw in cfg["switches"]]
    if cfg.get("partitions"):
        pt = cfg["partitions"]
        out["partitions"] = {"block": pt["block"], "rooms": len(pt["rooms"]), "link_volumes": bool(pt.get("link_volumes")),
                             "walls": [{"name": w["name"], "button": f"Wall_{ident(w['name'])}",
                                        **({"sensor": {"block": w["sensor"]["block"], "control": w["sensor"]["control"],
                                                       "invert": bool(w["sensor"].get("invert"))}}
                                           if w.get("sensor") else {})}
                                       for w in pt["walls"]]}
    if cfg.get("devices"):
        live = [m["name"] for m in cfg["modes"] if m["name"] != cfg.get("idle_mode")]
        out["devices"] = []
        for d in cfg["devices"]:
            n = ident(d["name"])
            e = {"name": d["name"], "driver": d["driver"], "host": d["host"],
                 "port": int(d.get("port") or DRIVER_PORTS[d["driver"]]),
                 "power": f"Dev_{n}_Power", "status": f"Dev_{n}_Status",
                 "on_in": list(d.get("on_in") or live), "inputs": dict(d.get("inputs") or {})}
            e["warmup"] = float(d.get("warmup", 8 if d["driver"] in ("pjlink", "samsung_mdc", "sony_bravia") else 0))
            for k in ("id", "password", "commands"):
                if d.get(k) is not None:
                    e[k] = d[k]
            out["devices"].append(e)
    if cfg.get("camera_follow"):
        cf = cfg["camera_follow"]
        out["camera_follow"] = {"button": "CameraFollow", "hold": float(cf.get("hold", 1.5)), "release": float(cf.get("release", 5)),
                                "mics": [{"gate": dict(m["gate"]), "shot": m.get("shot")} for m in cf["mics"]],
                                "home": cf.get("home")}
    if out["idle_mode"] is None:
        out.pop("idle_mode")
    out["texts"] = TEXTS.get(cfg.get("lang", "fr"), TEXTS["fr"])
    return out


HEADER = '''--[[ CONTRÔLE DE SALLE : {name}
  Généré par qsys-designer-mcp (roomlogic). Un seul endroit à modifier : la section 1, RÉGLAGES.
    1. RÉGLAGES   les modes, les volumes, le mute micro, les sources de cette salle
    2. OUTILS     petites fonctions
    3. ACTIONS    ce que fait un mode, un volume, le mute micro, une source
    4. RETOURS    ce que l'écran affiche, toujours relu sur le DSP
    5. ÉVÉNEMENTS boutons, et changements faits ailleurs (autre écran, QRC, Teams/Zoom)
  Les blocs nommés dans RÉGLAGES doivent avoir Script Access = Script ou All.
]]

-----------------------------------------------------------------------------------------------
-- 1. RÉGLAGES
-----------------------------------------------------------------------------------------------
local REGLAGES = {settings}
'''

ENGINE = r'''
-----------------------------------------------------------------------------------------------
-- 2. OUTILS
-----------------------------------------------------------------------------------------------
local blocks = {}
local function block(name)                    -- each block is opened once
  if not blocks[name] then blocks[name] = Component.New(name) end
  return blocks[name]
end
local function clamp(v, lo, hi) return math.max(lo, math.min(hi, v)) end
local function message(text) Controls.Status.String = text end
local function setControl(name, control, value)
  local c = block(name)[control]
  if type(value) == "boolean" then c.Boolean = value
  elseif type(value) == "number" then c.Value = value
  else c.String = tostring(value) end
end

local modesByName = {}
for _, m in ipairs(REGLAGES.modes) do modesByName[m.name] = m end
local current = nil                            -- the active mode's name
local function idle() return REGLAGES.idle_mode ~= nil and current == REGLAGES.idle_mode end

-----------------------------------------------------------------------------------------------
-- 3. ACTIONS
-----------------------------------------------------------------------------------------------
local refresh                                  -- defined in section 4

local hidPending = false
local hidTries = 0                             -- presses sent without the app following (stops at 2)
local function micMuted()
  local mm = REGLAGES.mic_mute
  return mm ~= nil and block(mm.blocks[1])[mm.control].Boolean
end

-- Teams/Zoom: one press of the HID mute button when the app and the room disagree
local function syncHostMute()
  local mm = REGLAGES.mic_mute
  if not mm or not mm.hid or hidPending then return end
  local hid = block(mm.hid)
  if not hid["spk_led_off_hook"].Boolean then return end
  if hid["spk_led_mute"].Boolean == micMuted() then hidTries = 0; return end
  if hidTries >= 2 then return end            -- the app doesn't follow: never toggle its mute again and again
  hidTries = hidTries + 1
  hidPending = true
  hid["spk_phone_mute"].Boolean = true
  Timer.CallAfter(function() hid["spk_phone_mute"].Boolean = false end, 0.2)
  Timer.CallAfter(function() hidPending = false; syncHostMute() end, 1.5)
end

local function setMicMute(muted)
  local mm = REGLAGES.mic_mute
  if not mm then return end
  for _, b in ipairs(mm.blocks) do block(b)[mm.control].Boolean = muted end
  syncHostMute()
end

local function setVolume(v, db)
  block(v.block)[v.gain].Value = clamp(db, v.min, v.max)
end

local function setSource(n)
  local s = REGLAGES.sources
  if not s or not s.choices[n] then return end
  setControl(s.block, s.control, s.choices[n].value)
end

-- boutons libres (switches) : un bouton pose une valeur sur un bloc
local function setSwitch(sw, on)
  if on then setControl(sw.block, sw.control, sw.on) else setControl(sw.block, sw.control, sw.off) end
end
local function switchIsOn(sw)
  local c, v = block(sw.block)[sw.control], sw.on
  if type(v) == "boolean" then return c.Boolean == v
  elseif type(v) == "number" then return c.Value == v end
  return c.String == tostring(v)
end

-- cloisons mobiles : les salles réunies par des murs ouverts entendent la source de la première
local walls = {}
local function leaders()
  local p, lead = REGLAGES.partitions, {}
  for r = 1, p.rooms do
    if r > 1 and walls[r - 1] then lead[r] = lead[r - 1] else lead[r] = r end
  end
  return lead
end
local function sensorOpen(w)                  -- a partition sensor: true when the wall is open
  local v = block(w.sensor.block)[w.sensor.control].Boolean
  if w.sensor.invert then return not v end
  return v
end
local function applyWalls()
  local p = REGLAGES.partitions
  if not p then return end
  for i, w in ipairs(p.walls) do                 -- the sensor wins over buttons and modes
    if w.sensor then walls[i] = sensorOpen(w) end
  end
  local lead, route = leaders(), block(p.block)
  for o = 1, p.rooms do
    for i = 1, p.rooms do route["input_" .. i .. "_output_" .. o .. "_mute"].Boolean = (i ~= lead[o]) end
  end
  if p.link_volumes then                         -- joined rooms take the volume and mute of the first one
    for r = 1, p.rooms do
      local v, l = REGLAGES.volumes[r], REGLAGES.volumes[lead[r]]
      if v and l and r ~= lead[r] then
        block(v.block)[v.gain].Value = block(l.block)[l.gain].Value
        block(v.block)[v.mute].Boolean = block(l.block)[l.mute].Boolean
      end
    end
  end
end

-- équipements (écrans, projecteurs, caméras, sélecteurs) : une connexion TCP chacun
local function mdc(id, cmd, data)
  local body = string.char(cmd, id, #data) .. data
  local sum = 0
  for i = 1, #body do sum = sum + body:byte(i) end
  return string.char(0xAA) .. body .. string.char(sum % 256)
end
local DRIVERS = {
  pjlink = { greeting = true,
    power = function(d, on) return "%1POWR " .. (on and "1" or "0") .. "\r" end,
    input = function(d, x) return "%1INPT " .. tostring(x) .. "\r" end,
    parse = function(d, data) local v = data:match("%%1POWR=(%d)"); if v then return v == "1" or v == "3" end end },
  samsung_mdc = {
    power = function(d, on) return mdc(d.id or 1, 0x11, string.char(on and 1 or 0)) end,
    input = function(d, x) return mdc(d.id or 1, 0x14, string.char(tonumber(x))) end,
    parse = function(d, data)
      if data:byte(2) == 0xFF and data:byte(5) == 0x41 and data:byte(6) == 0x11 then return data:byte(7) == 1 end end },
  sony_bravia = {
    power = function(d, on) return "*SCPOWR" .. string.rep("0", 15) .. (on and "1" or "0") .. "\n" end,
    input = function(d, x) return "*SCINPT00000001" .. string.format("%08d", tonumber(x)) .. "\n" end,   -- HDMI x
    -- only notifications: an answer (*SA) to a command is an acknowledgement, not the power state
    parse = function(d, data) local v = data:match("%*SNPOWR%d%d%d%d%d%d%d%d%d%d%d%d%d%d%d(%d)"); if v then return v == "1" end end },
  extron_sis = {
    input = function(d, x) return tostring(x) .. "!" end },
  visca = {
    power = function(d, on) return string.char(0x81, 0x01, 0x04, 0x00, on and 0x02 or 0x03, 0xFF) end,
    input = function(d, x) return string.char(0x81, 0x01, 0x04, 0x3F, 0x02, tonumber(x), 0xFF) end },   -- preset recall
  raw = {
    power = function(d, on) return d.commands[on and "on" or "off"] end,
    input = function(d, x) return (d.commands.inputs or {})[tostring(x)] or tostring(x) end },
}
local function hex(s) return (s:gsub(".", function(c) return string.format("%02x", c:byte()) end)) end

local function devState(d, text) Controls[d.status].String = d.name .. " : " .. text end
local GAP = 0.3                                 -- seconds between two commands to the same device
local function devFlush(d)
  if not d.ready or d.flushing or #d.queue == 0 then return end
  local item = table.remove(d.queue, 1)
  d.sock:Write(d.prefix .. item.data)
  d.prefix = ""                                -- PJLink: the password digest goes with the first command only
  d.flushing = true
  Timer.CallAfter(function() d.flushing = false; devFlush(d) end, GAP)
end
local function devConnect(d)
  if d.ready or d.connecting or d.failed then return end
  d.connecting = true
  d.sock:Connect(d.host, d.port)
end
local function devSend(d, kind, data)
  if not data or data == "" then return end
  for i = #d.queue, 1, -1 do                   -- a newer power or input replaces the one still waiting
    if d.queue[i].kind == kind then table.remove(d.queue, i) end
  end
  table.insert(d.queue, { kind = kind, data = data })
  if d.ready then devFlush(d) else devConnect(d) end
end
local function devCommand(d, what, x)
  local f = DRIVERS[d.driver][what]
  if not f then return end
  local ok, data = pcall(f, d, x)
  if ok then devSend(d, what, data)
  else devState(d, REGLAGES.texts.bad_command .. tostring(x)); print(d.name .. ": " .. tostring(data)) end
end
local function devPower(d, on)
  devCommand(d, "power", on)
  d.on = on
end
local function devInput(d, x, wasOn)
  if x == nil then return end
  devCommand(d, "input", x)
  if not wasOn and (d.warmup or 0) > 0 then      -- many screens ignore the input while they start: say it again
    local gen = (d.inputGen or 0) + 1
    d.inputGen = gen
    Timer.CallAfter(function() if d.on and d.inputGen == gen then devCommand(d, "input", x) end end, d.warmup)
  end
end

local devices = {}
for _, d in ipairs(REGLAGES.devices or {}) do
  d.queue, d.prefix, d.ready, d.connecting, d.on = {}, "", false, false, false
  d.sock = TcpSocket.New()
  d.sock.ReadTimeout, d.sock.WriteTimeout, d.sock.ReconnectTimeout = 0, 0, 0   -- reconnects below, one path only
  local function waitsForLogin()
    return DRIVERS[d.driver].greeting or (d.driver == "extron_sis" and d.password ~= nil)
  end
  d.sock.EventHandler = function(sock, evt, err)
    if evt == TcpSocket.Events.Connected then
      d.connecting = false
      d.passwordSent = false
      devState(d, REGLAGES.texts.online)
      if not waitsForLogin() then d.ready = true; devFlush(d) end
    elseif evt == TcpSocket.Events.Data then
      local data = sock:Read(sock.BufferLength)
      if d.driver == "pjlink" and data:find("PJLINK ERRA", 1, true) then
        d.failed = true; d.queue = {}
        devState(d, REGLAGES.texts.bad_password); sock:Disconnect()
      elseif d.driver == "pjlink" and data:find("PJLINK 1 ", 1, true) then      -- password: md5(seed .. password)
        local seed = data:match("PJLINK 1 (%w+)")
        local ok, digest = pcall(function() return Crypto.Digest("md5", seed .. (d.password or "")) end)
        if not ok or type(digest) ~= "string" then digest = "" end
        d.prefix = ((#digest == 16) and hex(digest) or digest):lower()
        d.ready = true; devFlush(d)
      elseif d.driver == "pjlink" and data:find("PJLINK 0", 1, true) then
        d.ready = true; devFlush(d)
      elseif d.driver == "extron_sis" and data:find("Password:", 1, true) then
        if d.passwordSent then                                        -- asked again: the password is wrong
          d.failed = true; d.queue = {}
          devState(d, REGLAGES.texts.bad_password); sock:Disconnect()
        else
          d.passwordSent = true
          sock:Write((d.password or "") .. "\r")
        end
      elseif d.driver == "extron_sis" and not d.ready and data:find("Login", 1, true) then
        d.ready = true; devFlush(d)
      else
        local parse = DRIVERS[d.driver].parse
        local ok, on = pcall(function() return parse and parse(d, data) end)
        if ok and on ~= nil then d.on = on; refresh() end
      end
    else                                                    -- closed, error, timeout: reconnect if needed
      d.ready, d.connecting, d.prefix, d.flushing = false, false, "", false
      if evt ~= TcpSocket.Events.Closed and not d.failed then devState(d, REGLAGES.texts.offline) end
      if #d.queue > 0 and not d.failed then Timer.CallAfter(function() devConnect(d) end, 5) end
    end
  end
  devState(d, REGLAGES.texts.offline)                  -- until it answers
  devices[#devices + 1] = d
end

-- la caméra suit le micro qui parle : vérifié 10 fois par seconde
local follow = REGLAGES.camera_follow
local followOn, followAt, followClock, openSince, lastOpen = true, nil, 0, {}, nil
local TICK = 0.1
local function shoot(x)
  if not x then return end
  if x.snapshot then block(x.snapshot.controller)["load_" .. x.snapshot.number]:Trigger()
  elseif x.device then
    for _, d in ipairs(devices) do if d.name == x.device then devInput(d, x.preset, true) end end
  end
end
local function gateOpen(m) return block(m.gate.block)[m.gate.control].Boolean end
local function goHome() followAt = nil; shoot(follow.home) end
local function followReset() openSince, lastOpen = {}, nil; goHome() end
local function followTick()
  followClock = followClock + TICK
  if idle() or not followOn then return end
  local any, best = false, nil
  for i, m in ipairs(follow.mics) do
    if gateOpen(m) then
      any = true
      openSince[i] = openSince[i] or followClock
      if followClock - openSince[i] >= follow.hold - 1e-6 and (not best or openSince[i] > openSince[best]) then best = i end
    else
      openSince[i] = nil
    end
  end
  if any then lastOpen = followClock end
  if followAt and openSince[followAt] then return end          -- the person on screen still talks: stay
  if best then
    if best ~= followAt then followAt = best; shoot(follow.mics[best].shot) end
  elseif followAt and not any and lastOpen and followClock - lastOpen >= follow.release - 1e-6 then
    goHome()                                                    -- silence long enough: wide shot
  end
end

local function setMode(name)
  local m = modesByName[name]
  if not m then error("unknown mode " .. tostring(name)) end
  local entering = current ~= name
  current = name
  if m.snapshot then block(m.snapshot.controller)["load_" .. m.snapshot.number]:Trigger() end
  for _, s in ipairs(m.set or {}) do setControl(s.block, s.control, s.value) end
  if idle() then setMicMute(true)                -- off: mics and sound always muted, whatever the mode says
  elseif m.mic_mute ~= nil then setMicMute(m.mic_mute) end
  for _, v in ipairs(REGLAGES.volumes) do
    if idle() then block(v.block)[v.mute].Boolean = true
    elseif m.volumes_muted ~= nil then block(v.block)[v.mute].Boolean = m.volumes_muted end
    if entering and idle() then setVolume(v, v.default) end      -- the next session starts at a safe level
  end
  if m.source then setSource(m.source) end
  if m.walls then
    for i, open in ipairs(m.walls) do walls[i] = open end
    applyWalls()
  end
  for _, sw in ipairs(REGLAGES.switches or {}) do
    if entering and idle() and sw.idle_off then setSwitch(sw, false) end
  end
  for _, d in ipairs(devices) do
    local on = false
    for _, n in ipairs(d.on_in) do if n == name then on = true end end
    local wasOn = d.on
    if entering or d.on ~= on then devPower(d, on) end
    if on and d.inputs[name] ~= nil then devInput(d, d.inputs[name], wasOn) end
  end
  if follow and entering then followReset() end      -- after the camera is powered
  message(REGLAGES.texts.mode .. m.label)
  print("MODE -> " .. name)
  refresh()
end

-----------------------------------------------------------------------------------------------
-- 4. RETOURS
-----------------------------------------------------------------------------------------------
refresh = function()
  local m = modesByName[current]
  Controls.Mode.String = m and m.label or ""
  for _, mode in ipairs(REGLAGES.modes) do Controls[mode.button].Boolean = (mode.name == current) end
  for _, v in ipairs(REGLAGES.volumes) do
    Controls["Volume_" .. v.suffix].Value = clamp(block(v.block)[v.gain].Value, v.min, v.max)
    Controls["Mute_" .. v.suffix].Boolean = block(v.block)[v.mute].Boolean
  end
  if REGLAGES.mic_mute then Controls[REGLAGES.mic_mute.button].Boolean = micMuted() end
  for _, sw in ipairs(REGLAGES.switches or {}) do Controls[sw.button].Boolean = switchIsOn(sw) end
  if REGLAGES.partitions then
    for i, w in ipairs(REGLAGES.partitions.walls) do Controls[w.button].Boolean = walls[i] == true end
  end
  for _, d in ipairs(devices) do Controls[d.power].Boolean = d.on end
  if follow then Controls[follow.button].Boolean = followOn end
  local s = REGLAGES.sources
  if s then
    local now = block(s.block)[s.control]
    for i, c in ipairs(s.choices) do
      local on = (type(c.value) == "number" and now.Value == c.value) or now.String == tostring(c.value)
      Controls["Source_" .. i].Boolean = on
      if on then Controls[s.status].String = c.label end
    end
  end
end

-----------------------------------------------------------------------------------------------
-- 5. ÉVÉNEMENTS
-----------------------------------------------------------------------------------------------
for _, m in ipairs(REGLAGES.modes) do
  Controls[m.button].EventHandler = function()
    if current ~= m.name then setMode(m.name) return end
    if m.walls then                                   -- pressed again: back to the mode's walls
      for i, open in ipairs(m.walls) do walls[i] = open end
      applyWalls()
    end
    refresh()
  end
end

for k, v in ipairs(REGLAGES.volumes) do
  local function change(db)
    if idle() then message(REGLAGES.texts.idle_vol) refresh() return end
    local p = REGLAGES.partitions
    if p and p.link_volumes and k <= p.rooms then              -- joined rooms share one volume
      local lead = leaders()
      for r = 1, p.rooms do if lead[r] == lead[k] then setVolume(REGLAGES.volumes[r], db) end end
    else
      setVolume(v, db)
    end
    refresh()
  end
  Controls["Volume_" .. v.suffix].EventHandler = function(c) change(c.Value) end
  Controls["VolumeUp_" .. v.suffix].EventHandler = function() change(block(v.block)[v.gain].Value + v.step) end
  Controls["VolumeDown_" .. v.suffix].EventHandler = function() change(block(v.block)[v.gain].Value - v.step) end
  Controls["Mute_" .. v.suffix].EventHandler = function(c)
    if not idle() then block(v.block)[v.mute].Boolean = c.Boolean end
    refresh()
  end
  block(v.block)[v.gain].EventHandler = function() refresh() end
  block(v.block)[v.mute].EventHandler = function(c)
    if idle() and not c.Boolean then c.Boolean = true end           -- the room stays silent while off
    refresh()
  end
end

if REGLAGES.mic_mute then
  local mm = REGLAGES.mic_mute
  Controls[mm.button].EventHandler = function(c)
    if idle() and not c.Boolean then message(REGLAGES.texts.idle_mic) else setMicMute(c.Boolean) end
    refresh()
  end
  for _, b in ipairs(mm.blocks) do
    block(b)[mm.control].EventHandler = function(c)
      if idle() and not c.Boolean then c.Boolean = true end
      for _, other in ipairs(mm.blocks) do block(other)[mm.control].Boolean = c.Boolean end
      syncHostMute()
      refresh()
    end
  end
  if mm.hid then
    local hid = block(mm.hid)
    hid["spk_led_mute"].EventHandler = function(c)         -- muted or unmuted in Teams/Zoom
      hidTries = 0
      if hid["spk_led_off_hook"].Boolean and not hidPending then
        if idle() then syncHostMute() else
          for _, b in ipairs(mm.blocks) do block(b)[mm.control].Boolean = c.Boolean end
        end
      end
      refresh()
    end
    hid["spk_led_off_hook"].EventHandler = function(c)     -- a call starts or ends
      hidTries = 0
      if c.Boolean and idle() and mm.wake_mode then setMode(mm.wake_mode) end   -- a call wakes the room up
      syncHostMute(); refresh()
    end
  end
end

if REGLAGES.sources then
  for i in ipairs(REGLAGES.sources.choices) do
    Controls["Source_" .. i].EventHandler = function() setSource(i); refresh() end
  end
  block(REGLAGES.sources.block)[REGLAGES.sources.control].EventHandler = function() refresh() end
end

for _, sw in ipairs(REGLAGES.switches or {}) do
  Controls[sw.button].EventHandler = function(c)
    if idle() and c.Boolean then message(REGLAGES.texts.idle_vol) else setSwitch(sw, c.Boolean) end
    refresh()
  end
end

if REGLAGES.partitions then
  for i, w in ipairs(REGLAGES.partitions.walls) do
    walls[i] = false
    Controls[w.button].EventHandler = function(c)
      walls[i] = c.Boolean
      if w.sensor and sensorOpen(w) ~= c.Boolean then message(REGLAGES.texts.sensor) end
      applyWalls(); refresh()
    end
    if w.sensor then                                         -- the partition sensor wins
      block(w.sensor.block)[w.sensor.control].EventHandler = function() applyWalls(); refresh() end
    end
  end
  applyWalls()
end

for _, d in ipairs(devices) do
  Controls[d.power].EventHandler = function(c)
    d.failed = false                                -- pressed by hand: try again even after a refused password
    devPower(d, c.Boolean); refresh()
  end
end

if follow then
  Controls[follow.button].EventHandler = function(c)
    followOn = c.Boolean
    if not followOn then followReset() end
    refresh()
  end
  for i, m in ipairs(follow.mics) do                 -- note when a mic opens, between two checks
    block(m.gate.block)[m.gate.control].EventHandler = function(c)
      if c.Boolean then openSince[i] = openSince[i] or followClock else openSince[i] = nil end
    end
  end
  local t = Timer.New()
  t.EventHandler = followTick
  t:Start(TICK)
end

setMode(REGLAGES.start_mode)
message(REGLAGES.texts.ready)
'''


def lua(cfg: dict) -> str:
    return HEADER.format(name=cfg.get("name", "Salle"), settings=_lua(settings(cfg))) + ENGINE


def component(cfg: dict, name: str = "ROOM_CONTROL", x: int | None = None, y: int | None = None,
              page: str | None = None) -> dict:
    """A spec component: the Text Controller with its controls and Lua."""
    problems = validate(cfg)
    if problems:
        raise ValueError("room logic problems:\n- " + "\n- ".join(problems))
    c = {"name": name, "class": "device_controller_script", "script_access": "External",
         "label": f"Contrôle {cfg.get('name', 'salle')}",
         "text_controller": {"controls": controls(cfg), "lua": lua(cfg)}}
    for k, v in (("x", x), ("y", y), ("page", page)):
        if v is not None:
            c[k] = v
    return c


def blocks_used(cfg: dict) -> dict[str, set[str]]:
    """Each block the logic touches, with the controls it uses (they need Script Access Script or All)."""
    out: dict[str, set[str]] = {}
    for v in cfg.get("volumes", []):
        out.setdefault(v["block"], set()).update({v.get("gain_control", "gain"), v.get("mute_control", "mute")})
    mm = cfg.get("mic_mute")
    if mm:
        for b in mm["blocks"]:
            out.setdefault(b, set()).add(mm.get("control", "mute"))
        if mm.get("hid"):
            out.setdefault(mm["hid"], set()).update({"spk_led_mute", "spk_led_off_hook", "spk_phone_mute"})
    if cfg.get("sources"):
        out.setdefault(cfg["sources"]["block"], set()).add(cfg["sources"].get("control", "select"))
    for sw in cfg.get("switches", []):
        out.setdefault(sw["block"], set()).add(sw["control"])
    part = cfg.get("partitions")
    if part:
        n = len(part["rooms"])
        out.setdefault(part["block"], set()).update(f"input_{i}_output_{o}_mute" for i in range(1, n + 1) for o in range(1, n + 1))
        for w in part["walls"]:
            if w.get("sensor"):
                out.setdefault(w["sensor"]["block"], set()).add(w["sensor"]["control"])
    cf = cfg.get("camera_follow")
    if cf:
        for m in cf["mics"]:
            out.setdefault(m["gate"]["block"], set()).add(m["gate"].get("control", "channel_1_open"))
        for x in [m.get("shot") for m in cf["mics"]] + [cf.get("home")]:
            if x and x.get("snapshot"):
                out.setdefault(x["snapshot"]["controller"], set()).add(f"load_{x['snapshot']['number']}")
    for m in cfg["modes"]:
        for s in m.get("set", []):
            out.setdefault(s["block"], set()).add(s["control"])
        if m.get("snapshot"):
            out.setdefault(m["snapshot"]["controller"], set()).add(f"load_{m['snapshot']['number']}")
    return out


def self_test(cfg: dict) -> list[dict]:
    """lua_test steps that check the logic does what its settings say: each mode's button lights alone and
    sets what it sets; volumes stay in range; the idle mode keeps mics and volumes muted."""
    s = settings(cfg)
    steps: list[dict] = []
    for m in s["modes"]:
        steps.append({"set": {"control": m["button"], "value": 1}, "label": f"mode {m['name']}"})
        steps.append({"expect": {"control": "Mode", "string": m["label"]}})
        for other in s["modes"]:
            steps.append({"expect": {"control": other["button"], "value": other is m}})
        for st in m.get("set", []):
            steps.append({"expect": {"component": st["block"], "control": st["control"], "value": st["value"]}})
        if m.get("mic_mute") is not None and s.get("mic_mute"):
            for b in s["mic_mute"]["blocks"]:
                steps.append({"expect": {"component": b, "control": s["mic_mute"]["control"], "value": m["mic_mute"]}})
    live = [m for m in s["modes"] if m["name"] != s.get("idle_mode")]
    if live and s["volumes"]:
        steps.append({"set": {"control": live[0]["button"], "value": 1}, "label": "volume"})
        for v in s["volumes"]:
            steps.append({"set": {"control": f"Volume_{v['suffix']}", "value": v["max"] + 20}})
            steps.append({"expect": {"component": v["block"], "control": v["gain"], "value": v["max"]}})
            steps.append({"set": {"control": f"Volume_{v['suffix']}", "value": v["min"] + v["step"]}})
            steps.append({"set": {"control": f"VolumeDown_{v['suffix']}", "value": 1}})
            steps.append({"set": {"control": f"VolumeDown_{v['suffix']}", "value": 1}})
            steps.append({"expect": {"component": v["block"], "control": v["gain"], "value": v["min"]}})
    if s.get("idle_mode") and s.get("mic_mute"):
        idle = next(m for m in s["modes"] if m["name"] == s["idle_mode"])
        steps.append({"set": {"control": idle["button"], "value": 1}, "label": "idle keeps mics muted"})
        steps.append({"set": {"component": s["mic_mute"]["blocks"][0], "control": s["mic_mute"]["control"], "value": False}})
        steps.append({"expect": {"component": s["mic_mute"]["blocks"][0], "control": s["mic_mute"]["control"], "value": True}})
    on_mode = live[0]["button"] if live else s["modes"][0]["button"]
    for sw in s.get("switches", []):
        steps.append({"set": {"control": on_mode, "value": 1}, "label": f"switch {sw['name']}"})
        steps.append({"set": {"control": sw["button"], "value": 1}})
        steps.append({"expect": {"component": sw["block"], "control": sw["control"], "value": sw["on"]}})
        steps.append({"set": {"control": sw["button"], "value": 0}})
        steps.append({"expect": {"component": sw["block"], "control": sw["control"], "value": sw["off"]}})
    part = s.get("partitions")
    if part:
        n = len(part["walls"])

        def wall(w, is_open, label=None):         # a wall with a sensor is moved by its sensor
            if w.get("sensor"):
                x = {"set": {"component": w["sensor"]["block"], "control": w["sensor"]["control"],
                             "value": bool(is_open) != w["sensor"]["invert"]}}
            else:
                x = {"set": {"control": w["button"], "value": int(is_open)}}
            return {**x, "label": label} if label else x
        steps += [wall(w, False) for w in part["walls"]]                       # from all closed
        for k in range(n + 1):                    # walls opened one by one, then all closed again
            walls = [i < k for i in range(n)]
            if k:
                steps.append(wall(part["walls"][k - 1], True, f"{k} wall(s) open"))
            for key, mute in wall_routing(part, walls).items():
                b, c = key.split(".", 1)
                steps.append({"expect": {"component": b, "control": c, "value": mute}})
        steps += [wall(w, False) for w in part["walls"]]
    for d in s.get("devices", []):
        if d["driver"] in ("pjlink", "extron_sis") or (d["driver"] == "raw" and "on" not in d.get("commands", {})):
            continue                              # these answer a greeting first, or have no power command
        on = next((m for m in s["modes"] if m["name"] in d["on_in"]), None)
        if on:
            steps.append({"set": {"control": on["button"], "value": 1}, "label": f"device {d['name']}"})
            steps.append({"expect": {"control": d["power"], "value": True}})
    if s.get("sources"):
        steps.append({"set": {"control": on_mode, "value": 1}})
        for i, c in enumerate(s["sources"]["choices"], 1):
            steps.append({"set": {"control": f"Source_{i}", "value": 1}, "label": f"source {c['label']}"})
            steps.append({"expect": {"control": "Source", "string": c["label"]}})
    return steps


def wall_routing(part: dict, walls: list[bool]) -> dict:
    """The routing mixer's crosspoint mutes for walls open (True) or closed: each room hears the source of
    the first room of its group (as the Lua does)."""
    lead = []
    for r in range(part["rooms"]):
        lead.append(lead[r - 1] if r and walls[r - 1] else r)
    return {f"{part['block']}.input_{i + 1}_output_{o + 1}_mute": i != lead[o]
            for o in range(part["rooms"]) for i in range(part["rooms"])}


def mode_states(cfg: dict) -> tuple[dict, list[str]]:
    """What each mode leaves the DSP in, as {"BLOCK.control": value} (for the audit), and the idle modes."""
    st = settings(cfg)
    out, idle = {}, []
    mm = st.get("mic_mute")
    for m in st["modes"]:
        is_idle = m["name"] == st.get("idle_mode")
        state = {f"{x['block']}.{x['control']}": x["value"] for x in m.get("set", [])}
        if m.get("volumes_muted") is not None or is_idle:
            for v in st["volumes"]:
                state[f"{v['block']}.{v['mute']}"] = bool(m.get("volumes_muted") or is_idle)
        if mm and (m.get("mic_mute") is not None or is_idle):
            for b in mm["blocks"]:
                state[f"{b}.{mm['control']}"] = bool(m.get("mic_mute") or is_idle)
        if m.get("walls") is not None:
            state.update(wall_routing(st["partitions"], m["walls"]))
        if is_idle:
            for sw in st.get("switches", []):
                if sw["idle_off"]:
                    state[f"{sw['block']}.{sw['control']}"] = sw["off"]
        key = f"mode {m['name']}"
        out[key] = state
        if is_idle:
            idle.append(key)
    return out, idle
