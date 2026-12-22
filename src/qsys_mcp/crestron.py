"""The Crestron side of a room, for the QscQsys modules (MatKlucznyk, SIMPL Windows): which module to drop
for each thing the panel drives, with its parameters, its signals and a join plan.

Everything goes through the room logic's Text Controller (its Mode_, Source_, MicMute, Wall_, Switch_,
Dev_ buttons), so the Crestron program never duplicates the room's rules: it presses the same buttons as
the Q-SYS panel. Volumes use the Qsys Fader module on the gain blocks themselves (the logic follows them).
QRC reaches a block only when its Script Access is External or All: `script_access` lists what to set.
"""

from __future__ import annotations

from qsys_mcp import roomlogic

BOOLEAN = "Qsys Generic Boolean Component Control"
FADER = "Qsys Fader"
CORE = "Qsys Core"


def plan(cfg: dict, component: str = "ROOM_CONTROL", core_ip: str = "", core_id: str = "1",
         first_digital: int = 1, first_analog: int = 1) -> dict:
    """Modules, joins and the Script Access the blocks need, for one room logic configuration."""
    problems = roomlogic.validate(cfg)
    if problems:
        raise ValueError("room logic: " + "; ".join(problems))
    s = roomlogic.settings(cfg)
    modules = [{"module": CORE, "name": "Core", "parameters": {"CoreID": core_id, "Default_PrimaryIpAddress": core_ip or "(IP of the Core)",
                                                                "Default_Port": 1710}}]
    joins, d, a = [], first_digital, first_analog

    def boolean(control: str, label: str, kind: str, momentary: bool = False):
        nonlocal d
        modules.append({"module": BOOLEAN, "name": label, "kind": kind,
                        "parameters": {"CoreID": core_id, "ComponentName": component, "ComponentControlName": control},
                        "inputs": ({"SetBooleanStateOn": f"{ident(label)}_Press", "SetBooleanStateOff": f"{ident(label)}_Release"}
                                   if momentary else
                                   {"SetBooleanStateOn": f"{ident(label)}_Press"} if kind in ("mode", "source") else
                                   {"ToggleBooleanState": f"{ident(label)}_Press"}),
                        "outputs": {"BooleanState": f"{ident(label)}_Fb"}})
        joins.append({"join": d, "type": "digital", "label": label, "press": f"{ident(label)}_Press",
                      "feedback": f"{ident(label)}_Fb", **({"momentary": True} if momentary else {})})
        d += 1

    for m in s["modes"]:
        boolean(m["button"], f"Mode {m['label']}", "mode")
    if s.get("mic_mute"):
        boolean(s["mic_mute"]["button"], "Mic mute", "mic")
    for i, c in enumerate((s.get("sources") or {}).get("choices", []), 1):
        boolean(f"Source_{i}", f"Source {c['label']}", "source")
    for w in (s.get("partitions") or {}).get("walls", []):
        boolean(w["button"], w["name"], "wall")
    momentary = {x["name"] for x in cfg.get("switches", []) if x.get("momentary")}
    for sw in s.get("switches", []):
        boolean(sw["button"], sw["name"], "switch", sw["name"] in momentary)
    for dv in s.get("devices", []):
        boolean(dv["power"], f"{dv['name']} power", "device")
    access = {component: "External"}
    for v in s["volumes"]:
        if v["gain"] != "gain" or v["mute"] != "mute":
            raise ValueError(f"volume {v['name']}: Qsys Fader needs a gain block with 'gain' and 'mute' controls")
        n = ident(v["name"])
        modules.append({"module": FADER, "name": f"Volume {v['name']}", "kind": "volume",
                        "parameters": {"CoreID": core_id, "ComponentName": v["block"], "VolumeStep": 1000,
                                       "VolumeRepeatTime": "0.1s", "VolumeHoldTillRepeatTime": "0.5s"},
                        "inputs": {"VolumeUp": f"Vol_{n}_Up", "VolumeDown": f"Vol_{n}_Down", "MuteToggle": f"Vol_{n}_Mute",
                                   "Volume": f"Vol_{n}_Level"},
                        "outputs": {"VolumePrecentage": f"Vol_{n}_Level_Fb", "MuteIsOn": f"Vol_{n}_Mute_Fb"},
                        "note": f"0-65535 covers the block's whole range; the room logic keeps it within {v['min']} to {v['max']} dB"})
        joins.append({"join": d, "type": "digital", "label": f"{v['name']} up", "press": f"Vol_{n}_Up"})
        joins.append({"join": d + 1, "type": "digital", "label": f"{v['name']} down", "press": f"Vol_{n}_Down"})
        joins.append({"join": d + 2, "type": "digital", "label": f"{v['name']} mute", "press": f"Vol_{n}_Mute",
                      "feedback": f"Vol_{n}_Mute_Fb"})
        joins.append({"join": a, "type": "analog", "label": f"{v['name']} level", "press": f"Vol_{n}_Level",
                      "feedback": f"Vol_{n}_Level_Fb"})
        d, a = d + 3, a + 1
        access[v["block"]] = "All"
    return {"modules": modules, "joins": joins, "script_access": access,
            "notes": ["Every module shares the Core's CoreID; the Core module needs the Core's IP (and a user if the "
                      "Core's access control is on).",
                      "Mode, source and wall buttons are the room logic's own: the Crestron panel and the Q-SYS panel "
                      "always agree, and the room's rules (idle mode, Teams mute, walls) stay in one place.",
                      "Set the Script Access listed in script_access (deliver_design builds it so when the spec asks "
                      "for crestron: room_logic 'crestron': true)."]}


def ident(label: str) -> str:
    return roomlogic.ident(label)


def markdown(p: dict, room: str = "") -> str:
    """The plan as a page to read beside SIMPL Windows."""
    out = [f"# Crestron : {room}".rstrip(" :"), "", "## Modules QscQsys", "",
           "| Module | Nom | Paramètres | Entrées | Sorties |", "|---|---|---|---|---|"]
    for m in p["modules"]:
        par = ", ".join(f"{k}={v}" for k, v in m["parameters"].items())
        out.append(f"| {m['module']} | {m['name']} | {par} | {', '.join(f'{k}: {v}' for k, v in m.get('inputs', {}).items())} "
                   f"| {', '.join(f'{k}: {v}' for k, v in m.get('outputs', {}).items())} |")
    out += ["", "## Joins du panneau", "", "| Join | Type | Fonction | Appui / niveau | Retour |", "|---|---|---|---|---|"]
    for j in p["joins"]:
        out.append(f"| {j['join']} | {j['type']} | {j['label']}{' (maintenu)' if j.get('momentary') else ''} "
                   f"| {j['press']} | {j.get('feedback', '')} |")
    out += ["", "## Script Access à régler dans Designer", ""]
    out += [f"- {b} : {v}" for b, v in p["script_access"].items()]
    out += ["", "## Notes", ""] + [f"- {n}" for n in p["notes"]]
    return "\n".join(out) + "\n"
