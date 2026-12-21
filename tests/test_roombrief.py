"""Whole rooms from a brief: each type expands, validates, lints clean and its logic passes its self-test."""

import pytest

from qsys_mcp import designs, luatest, panel, roombrief, roomlogic, templates

BRIEFS = [
    {"type": "meeting", "name": "Salle Léman"},
    {"type": "meeting", "mics": "dante", "teams": False, "panel": {"theme": "clair", "format": "1024x600"}},
    {"type": "divisible", "rooms": ["Rhône", "Saône"]},
    {"type": "auditorium", "name": "Amphi", "zones": [{"name": "Salle", "speakers": [1, 2]},
                                                       {"name": "Retour", "speakers": [3, 4]}]},
    {"type": "auditorium", "lang": "en", "sources": [{"label": "PC", "inputs": [1]}], "mics": [],
     "panel": {"theme": "marine", "format": "800x1280"}},
]


def _prepared(brief):
    out = roombrief.build(brief)
    prepared, problems = designs.validate(templates.expand(out["spec"]))
    return out, prepared, problems


@pytest.mark.parametrize("brief", BRIEFS, ids=lambda b: b["type"] + "-" + str(b.get("name", b.get("lang", ""))))
def test_every_brief_gives_a_valid_room(brief):
    out, prepared, problems = _prepared(brief)
    assert problems == []
    assert out["summary"] and "deliver_design" in out["next"]
    assert [f for u in prepared["ucis"] for f in panel.lint(u)] == []
    names = {c["name"] for c in prepared["components"]}
    logic = next(c for c in out["spec"]["components"] if "room_logic" in c)["room_logic"]
    assert set(roomlogic.blocks_used(logic)) <= names


@pytest.mark.parametrize("brief", BRIEFS[:4], ids=lambda b: b["type"])
def test_the_logic_of_every_brief_passes_its_self_test(brief):
    logic = next(c for c in roombrief.build(brief)["spec"]["components"] if "room_logic" in c)["room_logic"]
    tc = roomlogic.component(logic)["text_controller"]
    try:
        r = luatest.run(tc["lua"], tc["controls"], roomlogic.self_test(logic))
    except FileNotFoundError:
        pytest.skip("no Lua interpreter")
    assert r["ok"], r.get("failures") or r.get("error")


def test_meeting_room_syncs_teams_mute():
    _, prepared, _ = _prepared({"type": "meeting"})
    comps = {c["name"]: c for c in prepared["components"]}
    assert comps["USB_HID"]["inventory"] == "HID Conferencing"
    assert comps["MIC_MUTE"]["script_access"] == "All"


def test_divisible_modes_drive_the_routing():
    logic = next(c for c in roombrief.build({"type": "divisible"})["spec"]["components"] if "room_logic" in c)["room_logic"]
    combined = next(m for m in logic["modes"] if m["name"] == "Combined")
    assert {"block": "ROUTE", "control": "input_1_output_2_mute", "value": False} in combined["set"]


def test_auditorium_wires_sources_mics_and_zones():
    _, prepared, _ = _prepared({"type": "auditorium", "mics": [7], "zones": [{"name": "Salle", "speakers": [5, 6]}]})
    wires = {(w[0], w[1]) if isinstance(w, list) else (w["from"], w["to"]) for w in prepared["wires"]}
    assert ("FLEX_IN.out.7", "MIC_VOL.in.1") in wires and ("Z1_LIM.out.2", "SPK.in.6") in wires
    mix = next(c for c in prepared["components"] if c["name"] == "MIX")
    assert mix["properties"]["n_inputs"] == 3 and mix["values"]["input_3_output_1_gain"] == -6


def test_brief_adapts_and_rejects():
    out = roombrief.build({"type": "meeting", "panel": False, "logic": {"idle_mode": None},
                           "extra": {"components": [{"name": "X", "class": "gain"}], "core": {"model": "Core110f"}}})
    assert "ucis" not in out["spec"] and out["spec"]["core"]["model"] == "Core110f"
    assert any(c["name"] == "X" for c in out["spec"]["components"])
    with pytest.raises(ValueError):
        roombrief.build({"type": "boat"})
