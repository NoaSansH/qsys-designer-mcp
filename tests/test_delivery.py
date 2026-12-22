"""deliver_design's own checks, on read-back designs (no Designer): UCI and script bindings, generated
scenarios, the verdict."""
from qsys_mcp import delivery

CONTROLS = {
    "VOL": {"script_access": "All", "controls": [{"id": "gain"}, {"id": "mute"}]},
    "HIDDEN": {"script_access": "None", "controls": [{"id": "gain"}]},
    "LOGIC": {"script_access": "None", "controls": [{"id": "Mode"}, {"id": "Status"}]},
}

LUA = '''
local Vol = Component.New("VOL")
local h = Component.New('HIDDEN')
local Ghost = Component.New("GHOST")
Vol["gain"].Value = -20
Vol.mute.Boolean = true
Vol["loudness"].EventHandler = function() end
h.gain.Value = 0
Controls.Mode.EventHandler = function(c) Controls.Status.String = c.String end
Controls["Missing"].Boolean = true
'''


def design(**kw):
    d = {"components": [{"name": "VOL", "class": "gain"}, {"name": "HIDDEN", "class": "gain"},
                        {"name": "LOGIC", "class": "device_controller_script", "values": {"code": {"string": LUA}}}]}
    d.update(kw)
    return d


def test_lua_references():
    blocks, own = delivery.lua_references(LUA)
    assert blocks == {"VOL": {"gain", "mute", "loudness"}, "HIDDEN": {"gain"}, "GHOST": set()}
    assert own == {"Mode", "Status", "Missing"}


def test_script_bindings_report_what_breaks():
    found = {f["what"] for f in delivery.script_bindings(design(), CONTROLS)}
    assert found == {
        'LOGIC: Component.New("GHOST"), no such block',
        "LOGIC uses HIDDEN, whose Script Access is None (needs Script or All)",
        "LOGIC: VOL has no control loudness",
        "LOGIC: Controls.Missing not defined on the Text Controller",
    }


def test_uci_bindings():
    ucis = [{"name": "Panel", "pages": [{"name": "Home", "elements": [
        {"type": "ControlStyle", "component": "VOL", "control": "gain"},
        {"type": "ControlStyle", "component": "VOL", "control": "volume"},
        {"type": "ControlStyle", "component": "NOPE", "control": "mute"},
        {"type": "TextBlock", "label": "Hello"}]}]}]
    found = [f["what"] for f in delivery.uci_bindings(design(ucis=ucis), CONTROLS)]
    assert found == ["UCI Panel/Home: VOL has no control volume", "UCI Panel/Home: no block NOPE"]


def test_auto_steps_recall_each_saved_snapshot():
    d = design(snapshot_banks=[{"name": "Modes", "controller": "MODES"}, {"name": "NoCtl"}])
    snaps = {"Modes": {"1": {"VOL.gain": -10.0, "LOGIC.Status": "Meeting", "?abc.gain": 1}},
             "NoCtl": {"1": {"VOL.gain": 0}}}
    steps = delivery.auto_steps(d, snaps)
    assert steps == [
        {"load": {"controller": "MODES", "snapshot": 1}, "label": "Modes 1"},
        {"expect": {"component": "VOL", "control": "gain", "value": -10.0, "tolerance": 0.05}, "label": "Modes 1: VOL.gain"},
        {"expect": {"component": "LOGIC", "control": "Status", "string": "Meeting"}, "label": "Modes 1: LOGIC.Status"},
    ]


def test_verdict():
    f = [delivery.finding("warning", "audit", "x"), delivery.finding("info", "audit", "y")]
    assert delivery.verdict(f) == {"verdict": "ok", "blocking": 0, "warnings": 1}
    f.append(delivery.finding("blocking", "uci", "z"))
    assert delivery.verdict(f)["verdict"] == "to fix"


def test_every_room_mode_becomes_a_scenario():
    from qsys_mcp import roombrief
    spec = roombrief.build({"type": "meeting"})["spec"]
    logic = [(c["name"], c["room_logic"]) for c in spec["components"] if "room_logic" in c]
    steps = delivery.logic_steps(logic)
    pressed = [s["set"]["control"] for s in steps if "set" in s]
    assert pressed == ["Mode_Meeting", "Mode_Off"]                       # the start mode last
    assert {"component": "MIC_MUTE", "control": "mute", "value": True, "tolerance": 0.05} in [s.get("expect") for s in steps]
    assert delivery.IO_CLASSES.match("io_card_flex_in_core_8flex") and not delivery.IO_CLASSES.match("mixer")



def test_every_brief_room_logic_binds_to_its_own_controls():
    """Seen in Designer: rooms with no sources or no mic mute were flagged for Controls.Source / MicMute."""
    from qsys_mcp import roombrief, roomlogic
    for kind in ("meeting", "divisible", "auditorium"):
        for c in roombrief.build({"type": kind})["spec"]["components"]:
            if "room_logic" in c:
                _, own = delivery.lua_references(roomlogic.lua(c["room_logic"]))
                assert own <= {x["name"] for x in roomlogic.controls(c["room_logic"])}, kind
