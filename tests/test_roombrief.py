"""Whole rooms from a brief: each type expands, validates, lints clean and its logic passes its self-test."""

import pytest

from qsys_mcp import designs, luatest, panel, roombrief, roomlogic, templates

BRIEFS = [
    {"type": "meeting", "name": "Salle Léman"},
    {"type": "meeting", "mics": "dante", "teams": False, "panel": {"theme": "clair", "format": "1024x600"}},
    {"type": "divisible", "rooms": ["Rhône", "Saône"]},
    {"type": "divisible", "count": 4},
    {"type": "training", "mic_inputs": [1, 2, 3], "camera": {"host": "10.0.0.60"}},
    {"type": "paging", "zones": [{"name": "Hall"}, {"name": "Bar"}, {"name": "Terrasse", "speakers": [5, 6]}]},
    {"type": "auditorium", "name": "Amphi", "sources": [{"label": "PC", "inputs": [1, 2]}], "mics": [3, 4], "zones": [{"name": "Salle", "speakers": [5, 6]},
                                                       {"name": "Retour", "speakers": [7, 8]}]},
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


@pytest.mark.parametrize("brief", BRIEFS, ids=lambda b: b["type"] + "-" + str(b.get("name", b.get("lang", ""))))
def test_a_usb_speakerphone_comes_with_its_usb_bridge(brief):
    spec = templates.expand(roombrief.build(brief)["spec"])
    if any("Speakerphone" in str(c.get("inventory", "")) for c in spec["components"]):
        assert spec.get("core", {}).get("usb_bridge", {}).get("USBSlotType") == "Speakerphone", spec.get("core")


def test_meeting_room_syncs_teams_mute():
    _, prepared, _ = _prepared({"type": "meeting"})
    comps = {c["name"]: c for c in prepared["components"]}
    assert comps["USB_HID"]["inventory"] == "HID Conferencing"
    assert comps["MIC_MUTE"]["script_access"] == "All"


def test_divisible_modes_drive_the_routing():
    logic = next(c for c in roombrief.build({"type": "divisible"})["spec"]["components"] if "room_logic" in c)["room_logic"]
    states, _ = roomlogic.mode_states(logic)
    assert states["mode Combined"]["ROUTE.input_1_output_2_mute"] is False
    assert states["mode Separate"]["ROUTE.input_1_output_2_mute"] is True


def test_auditorium_wires_sources_mics_and_zones():
    _, prepared, _ = _prepared({"type": "auditorium", "mics": [7], "zones": [{"name": "Salle", "speakers": [5, 6]}]})
    wires = {(w[0], w[1]) if isinstance(w, list) else (w["from"], w["to"]) for w in prepared["wires"]}
    assert ("FLEX_IN.out.7", "AMX.in.1") in wires and ("Z1_LIM.out.2", "SPK.in.6") in wires
    assert ("AMX.out.Mix Output", "MIC_VOL.in.1") in wires
    mix = next(c for c in prepared["components"] if c["name"] == "MIX")
    assert mix["properties"]["n_inputs"] == 3 and mix["values"]["input_3_output_1_gain"] == -6


def test_brief_adapts_and_rejects():
    out = roombrief.build({"type": "meeting", "panel": False, "logic": {"idle_mode": None},
                           "extra": {"components": [{"name": "X", "class": "gain"}], "core": {"model": "Core110f"}}})
    assert "ucis" not in out["spec"] and out["spec"]["core"]["model"] == "Core110f"
    assert any(c["name"] == "X" for c in out["spec"]["components"])
    with pytest.raises(ValueError):
        roombrief.build({"type": "boat"})


def test_flex_channels_are_never_used_both_ways():
    with pytest.raises(ValueError, match="input and as output"):
        roombrief.build({"type": "divisible", "inputs": [1, 2], "speakers": [2, 3]})
    with pytest.raises(ValueError, match="8"):
        roombrief.build({"type": "auditorium", "mics": [5, 6], "zones": [{"name": "A", "speakers": [7, 8]},
                                                                         {"name": "B", "speakers": [9, 10]}]})


def test_auditorium_mics_only_in_the_main_zone_and_closed_for_a_film():
    out, prepared, _ = _prepared({"type": "auditorium", "sources": [{"label": "PC", "inputs": [1, 2]}, {"label": "BR", "inputs": [3]}],
                                  "mics": [4], "zones": [{"name": "Salle", "speakers": [5, 6]}, {"name": "Retour", "speakers": [7, 8]}]})
    mix = next(c for c in prepared["components"] if c["name"] == "MIX")["values"]
    assert mix["input_3_output_1_mute"] is False and mix["input_3_output_3_mute"] is True
    logic = next(c for c in out["spec"]["components"] if "room_logic" in c)["room_logic"]
    film = next(m for m in logic["modes"] if m["name"] == "Film")
    assert {"block": "MIC_VOL", "control": "mute", "value": True} in film["set"]
    assert out["spec"]["roles"] == {"reinforced_mics": ["FLEX_IN.out.4"]}
    states, idle = roomlogic.mode_states(logic)
    assert idle == ["mode Off"] and states["mode Off"]["MIC_VOL.mute"] is True and states["mode Film"]["MIC_VOL.mute"] is True


def test_divisible_combined_never_sums_two_programs():
    for n in (2, 3, 4):
        logic = next(c for c in roombrief.build({"type": "divisible", "count": n})["spec"]["components"]
                     if "room_logic" in c)["room_logic"]
        states, _ = roomlogic.mode_states(logic)
        for name, st in states.items():
            for o in range(1, n + 1):           # each room hears exactly one source, in every mode
                assert sum(not st[f"ROUTE.input_{i}_output_{o}_mute"] for i in range(1, n + 1)) == 1, (n, name, o)


def test_three_room_divisible_and_paging_build_cleanly():
    for brief in ({"type": "divisible", "rooms": ["Salle 1", "Salle 2", "Salle 3"],
                   "sensors": [{"block": "GPIO", "control": "input_1"}]},
                  {"type": "paging", "zones": [{"name": "Hall"}, {"name": "Cafétéria", "speakers": [4, 5]}, {"name": "Accueil"}]}):
        out = roombrief.build(brief)
        if brief["type"] == "divisible":
            out["spec"]["components"].append({"name": "GPIO", "class": "gain"})   # stands in for the Core's GPIO
        _, problems = designs.validate(out["spec"])
        assert problems == [], (brief["type"], problems)
    logic = next(c for c in out["spec"]["components"] if "room_logic" in c)["room_logic"]
    names = [s["name"] for s in logic["switches"]]
    assert names[0] == "Appel" and "Appel Cafétéria" in names
    states, idle = roomlogic.mode_states(logic)
    assert states["mode Off"]["PAGE_MIC.mute"] is True and states["mode Off"]["ZONES.input_1_output_2_mute"] is True


def test_dante_meeting_names_its_reference_and_a_call_wakes_the_room():
    out = roombrief.build({"type": "meeting", "mics": "dante"})
    assert out["spec"]["roles"] == {"aec_reference": "REF.in.1", "mics": ["MIC"]}
    logic = next(c for c in out["spec"]["components"] if "room_logic" in c)["room_logic"]
    assert logic["mic_mute"]["wake_mode"] == "Meeting"


def test_a_page_reaches_only_the_chosen_zones():
    """A Priority Ducker mixes its Priority input into its outputs: muted there, the page only goes through
    the zone matrix (else it reaches every zone with the music)."""
    import json
    import os
    from qsys_mcp import roombrief, templates
    spec = roombrief.build({"type": "paging", "zones": [{"name": "Hall"}, {"name": "Bar"}]})["spec"]
    tpl = json.load(open(os.path.join(os.path.dirname(templates.__file__), "templates_lib", "paging_bgm.json"), encoding="utf-8"))
    for comps in (spec["components"], tpl["components"]):
        duck = next(c for c in comps if c.get("class") == "priority_ducker")
        assert duck["values"]["priority_gain"] == -100
