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
   "start_mode": "Off", "idle_mode": "Off"}     # idle_mode: mics and volumes stay muted while in it
"""

from __future__ import annotations

import re

IDENT = re.compile(r"[^A-Za-z0-9_]")
TEXTS = {
    "fr": {"ready": "Salle prête.", "idle_mic": "Les micros restent coupés salle éteinte.",
           "idle_vol": "Allumez la salle pour régler le volume.", "mode": "Mode : "},
    "en": {"ready": "Room ready.", "idle_mic": "Mics stay muted while the room is off.",
           "idle_vol": "Turn the room on to change the volume.", "mode": "Mode: "},
}


def ident(name: str) -> str:
    s = IDENT.sub("_", str(name)).strip("_") or "X"
    return s if s[0].isalpha() else "X" + s


def _lua(v, indent: str = "") -> str:
    """A Python value as a readable Lua literal (tables over several lines when they hold tables)."""
    if v is None:
        return "nil"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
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
    for m in modes:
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
    return out


def settings(cfg: dict) -> dict:
    """Section 1 as data: what the Lua reads."""
    modes = []
    for m in cfg["modes"]:
        e = {"name": m["name"], "button": f"Mode_{ident(m['name'])}", "label": m.get("label", m["name"])}
        for k in ("mic_mute", "volumes_muted", "source"):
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

local function setMode(name)
  local m = modesByName[name]
  if not m then error("unknown mode " .. tostring(name)) end
  local entering = current ~= name
  current = name
  if m.snapshot then block(m.snapshot.controller)["load_" .. m.snapshot.number]:Trigger() end
  for _, s in ipairs(m.set or {}) do setControl(s.block, s.control, s.value) end
  if m.mic_mute ~= nil then setMicMute(m.mic_mute) end
  for _, v in ipairs(REGLAGES.volumes) do
    if m.volumes_muted ~= nil then block(v.block)[v.mute].Boolean = m.volumes_muted end
    if entering and idle() then setVolume(v, v.default) end      -- the next session starts at a safe level
  end
  if m.source then setSource(m.source) end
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
    if current == m.name then refresh() else setMode(m.name) end
  end
end

for _, v in ipairs(REGLAGES.volumes) do
  local function change(db)
    if idle() then message(REGLAGES.texts.idle_vol) else setVolume(v, db) end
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
    if s.get("sources"):
        steps.append({"set": {"control": live[0]["button"] if live else s["modes"][0]["button"], "value": 1}})
        for i, c in enumerate(s["sources"]["choices"], 1):
            steps.append({"set": {"control": f"Source_{i}", "value": 1}, "label": f"source {c['label']}"})
            steps.append({"expect": {"control": "Source", "string": c["label"]}})
    return steps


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
        key = f"mode {m['name']}"
        out[key] = state
        if is_idle:
            idle.append(key)
    return out, idle
