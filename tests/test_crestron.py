"""The Crestron plan: QscQsys modules on the room logic's own buttons, faders on the gain blocks, joins."""
from qsys_mcp import crestron, designs, roombrief


def logic(brief):
    return next(c for c in roombrief.build(brief)["spec"]["components"] if "room_logic" in c)["room_logic"]


def test_meeting_room_plan():
    p = crestron.plan(logic({"type": "meeting"}), core_ip="10.0.0.5")
    kinds = [m.get("kind") for m in p["modules"]]
    assert p["modules"][0]["module"] == "Qsys Core" and p["modules"][0]["parameters"]["Default_PrimaryIpAddress"] == "10.0.0.5"
    assert kinds.count("mode") == 2 and "mic" in kinds and kinds.count("volume") == 1
    off = next(m for m in p["modules"] if m.get("kind") == "mode")
    assert off["parameters"] == {"CoreID": "1", "ComponentName": "ROOM_CONTROL", "ComponentControlName": "Mode_Off"}
    assert [j["join"] for j in p["joins"] if j["type"] == "digital"] == list(range(1, 7))
    assert p["script_access"] == {"ROOM_CONTROL": "External", "VOL": "All"}
    md = crestron.markdown(p, "Salle")
    assert "| Qsys Fader | Volume Salle | CoreID=1, ComponentName=VOL" in md


def test_paging_call_is_held_and_crestron_flag_opens_blocks():
    p = crestron.plan(logic({"type": "paging"}))
    call = next(j for j in p["joins"] if j["label"] == "Appel")
    assert call.get("momentary") and next(m for m in p["modules"] if m["name"] == "Appel")["inputs"] == \
        {"SetBooleanStateOn": "Appel_Press", "SetBooleanStateOff": "Appel_Release"}
    spec = roombrief.build({"type": "meeting", "logic": {"crestron": True}})["spec"]
    from qsys_mcp import templates
    prepared, problems = designs.validate(templates.expand(spec))
    assert problems == []
    assert next(c for c in prepared["components"] if c["name"] == "VOL")["script_access"] == "All"
