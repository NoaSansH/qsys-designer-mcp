from qsys_mcp import audit


def pin(d, i, n):
    return {"dir": d, "index": i, "name": n}


def comp(name, cls, pins, values=None, **kw):
    return {"name": name, "class": cls, "pins": pins, "values": values or {}, "properties": kw.get("properties", {}),
            "script_access": kw.get("access", "None")}


def room(mix_values):
    """mic -> MIX in1, usb in -> MIX in2; MIX out1 -> VOL -> speakers, out2 -> usb out; VOL -> REF."""
    return {"components": [
        comp("MIC", "io_card_mic_line_in_x", [pin("out", 1, "Channel 1")]),
        comp("USB_IN", "usb_receiver", [pin("out", 1, "Channel 1")], properties={"bridge_name": "PC"}),
        comp("USB_OUT", "usb_transmitter", [pin("in", 1, "Channel 1")], properties={"bridge_name": "PC"}),
        comp("MIX", "mixer", [pin("in", 1, "Input 1"), pin("in", 2, "Input 2"), pin("out", 1, "Output 1"), pin("out", 2, "Output 2")],
             mix_values),
        comp("VOL", "gain", [pin("in", 1, "Input"), pin("out", 1, "Output")], {"gain": {"value": 0}, "mute": {"value": 0}}),
        comp("SPK", "io_card_flex_out_core", [pin("in", 1, "Channel 1")]),
        comp("REF", "soft_dante_output", [pin("in", 1, "Input 1")]),
        comp("LIM", "limiter_peak", [pin("in", 1, "Input"), pin("out", 1, "Output")], {"threshold_level": {"value": 3}})],
        "wires": [["MIC.out.1", "MIX.in.1"], ["USB_IN.out.1", "MIX.in.2"], ["MIX.out.1", "VOL.in.1"], ["VOL.out.1", "SPK.in.1"],
                  ["VOL.out.1", "REF.in.1"], ["MIX.out.2", "USB_OUT.in.1"], ["LIM.out.1", "LIM.in.1"]]}


def closed():
    return {f"input_{i}_output_{o}_mute": {"value": 1} for i in (1, 2) for o in (1, 2)}


def test_roles_are_inferred():
    r = audit.infer_roles(room(closed()))
    assert r == {"mics": ["MIC"], "speakers": ["SPK"], "pc_links": [["USB_IN", "USB_OUT"]]}


def test_clean_room_then_faults_in_snapshots():
    d = room(closed())
    states = {"Modes": {"1": {"MIX.input_2_output_1_mute": "unmuted", "MIX.input_1_output_2_mute": "unmuted"},   # fine
                        "2": {"MIX.input_1_output_1_mute": "unmuted"},                                            # mic -> speakers
                        "3": {"MIX.input_2_output_2_mute": "unmuted"},                                            # PC loop
                        "4": {"MIX.input_1_output_1_mute": "unmuted", "MIX.input_1_output_1_gain": "-100dB"}}}     # open but -100 dB
    r = audit.audit(d, {"aec_reference": "REF.in.1", "volume": "VOL"}, states)
    errors = {(f["rule"].split(" ")[0], f["state"]) for f in r["findings"] if f["severity"] == "error"}
    assert errors == {("microphone", "Modes 2"), ("a", "Modes 3")}
    assert any(f["rule"].startswith("limiter threshold") for f in r["findings"])


def test_reference_before_the_volume_is_flagged():
    d = room(closed())
    d["wires"] = [w for w in d["wires"] if w != ["VOL.out.1", "REF.in.1"]] + [["MIX.out.1", "REF.in.1"]]
    r = audit.audit(d, {"aec_reference": "REF.in.1", "volume": "VOL"})
    assert any(f["rule"].startswith("AEC reference") for f in r["findings"])


def chain(gain_db, threshold=None, second_source=False):
    """SRC (-20 dBFS) [+ SRC2] -> MIX -> G (gain) [-> LIM] -> OUT"""
    comps = [comp("SRC", "usb_receiver", [pin("out", 1, "Channel 1")]),
             comp("SRC2", "soft_dante_input", [pin("out", 1, "Channel 1")]),
             comp("MIX", "mixer", [pin("in", 1, "Input 1"), pin("in", 2, "Input 2"), pin("out", 1, "Output 1")],
                  {"input_1_output_1_mute": {"value": 0}, "input_2_output_1_mute": {"value": 0 if second_source else 1}}),
             comp("G", "gain", [pin("in", 1, "Input"), pin("out", 1, "Output")], {"gain": {"value": gain_db}, "mute": {"value": 0}}),
             comp("OUT", "io_card_flex_out_core", [pin("in", 1, "Channel 1")]),
             comp("M", "meter2", [pin("in", 1, "Input 1")])]
    wires = [["SRC.out.1", "MIX.in.1"], ["SRC2.out.1", "MIX.in.2"], ["MIX.out.1", "G.in.1"], ["G.out.1", "M.in.1"]]
    if threshold is not None:
        comps.append(comp("LIM", "limiter_peak", [pin("in", 1, "Input"), pin("out", 1, "Output")], {"threshold_level": {"value": threshold}}))
        wires += [["G.out.1", "LIM.in.1"], ["LIM.out.1", "OUT.in.1"]]
    else:
        wires.append(["G.out.1", "OUT.in.1"])
    return {"components": comps, "wires": wires}


def test_gain_structure_levels():
    assert audit.gain_structure(chain(0))["outputs"] == {"OUT.in.1": -20.0}          # a meter is not an output
    assert audit.gain_structure(chain(0, second_source=True))["outputs"] == {"OUT.in.1": -17.0}   # two sources add up
    assert audit.gain_structure(chain(30, threshold=-3))["outputs"] == {"OUT.in.1": -3.0}         # the limiter caps it
    assert audit.gain_structure(chain(0), levels={"SRC": -10})["outputs"] == {"OUT.in.1": -10.0}


def test_gain_structure_findings():
    rules = lambda d: {f["rule"] for f in audit.audit(d)["findings"] if f["severity"] != "info"}
    assert "clipping at nominal level" in rules(chain(25))
    assert "little headroom at an output" in rules(chain(16))
    assert "very low level at an output" in rules(chain(-30))
    assert not rules(chain(0)) - {"block with no connection", "no limiter as the last block before the amp"}
    assert "no limiter as the last block before the amp" not in rules(chain(0, threshold=-3))


# ---- echo cancelling, traced -------------------------------------------------------------------

def conf_room(good=True):
    """Two Flex mics, an AEC, an automixer, the PC over USB; speakers after VOL -> EQ -> LIM.
    good: one AEC channel per mic, reference tapped on the limiter outputs that feed the speakers.
    bad (the mistake seen in a real project): mics automixed into one 'Voix mix' before the AEC, and the
    reference taken from the mix, before the volume, EQ and limiter."""
    io = lambda name, n: [pin("in", i, f"Input {i}") for i in range(1, n + 1)] + [pin("out", i, f"Output {i}") for i in range(1, n + 1)]
    comps = [
        comp("FLEX_IN", "io_card_flex_in_core", [pin("out", 1, "Channel 1"), pin("out", 2, "Channel 2")]),
        comp("AEC", "acoustic_echo_canceler_simd", [pin("in", 1, "Input 1"), pin("in", 2, "Input 2"), pin("in", 3, "Reference"),
                                                    pin("out", 1, "Output 1"), pin("out", 2, "Output 2")]),
        comp("AMX", "auto_mixer", [pin("in", 1, "Input 1"), pin("in", 2, "Input 2"), pin("out", 1, "Mix Output")]),
        comp("USB_IN", "usb_receiver", [pin("out", 1, "Channel 1")], properties={"bridge_name": "PC"}),
        comp("USB_OUT", "usb_transmitter", [pin("in", 1, "Channel 1")], properties={"bridge_name": "PC"}),
        comp("MIX", "mixer", [pin("in", 1, "Input 1"), pin("out", 1, "Output 1")], {"input_1_output_1_mute": {"value": 0}}),
        comp("VOL", "gain", io("", 1), {"gain": {"value": -10}, "mute": {"value": 0}}),
        comp("EQ", "equalizer_parametric", io("", 1)),
        comp("LIM", "limiter_peak", io("", 1), {"threshold_level": {"value": -3}}),
        comp("SPK", "io_card_flex_out_core", [pin("in", 3, "Channel 3")]),
        comp("REF_SUM", "mixer", [pin("in", 1, "Input 1"), pin("out", 1, "Output 1")], {"input_1_output_1_mute": {"value": 0}}),
    ]
    wires = [["USB_IN.out.1", "MIX.in.1"], ["MIX.out.1", "VOL.in.1"], ["VOL.out.1", "EQ.in.1"], ["EQ.out.1", "LIM.in.1"],
             ["LIM.out.1", "SPK.in.3"]]
    if good:
        wires += [["FLEX_IN.out.1", "AEC.in.1"], ["FLEX_IN.out.2", "AEC.in.2"], ["AEC.out.1", "AMX.in.1"], ["AEC.out.2", "AMX.in.2"],
                  ["AMX.out.1", "USB_OUT.in.1"], ["LIM.out.1", "REF_SUM.in.1"], ["REF_SUM.out.1", "AEC.in.3"]]
    else:
        wires += [["FLEX_IN.out.1", "AMX.in.1"], ["FLEX_IN.out.2", "AMX.in.2"], ["AMX.out.1", "AEC.in.1"],
                  ["AEC.out.1", "USB_OUT.in.1"], ["MIX.out.1", "AEC.in.3"]]
    return {"components": comps, "wires": wires}


def rules(r, severity="error"):
    return {f["rule"] for f in r["findings"] if f["severity"] == severity}


def test_good_conference_room_passes_with_a_traced_reference():
    r = audit.audit(conf_room(True))
    assert not rules(r), r["findings"]
    assert "FLEX_IN.out.1" in r["roles"]["mics"] and "FLEX_IN.out.2" in r["roles"]["mics"]
    [t] = r["aec_reference_trace"]
    assert t["tap"] == "LIM.out.1" and t["tap_feeds_speakers"] == ["SPK.in.3"]
    assert t["path"] == "LIM.out.1 -> REF_SUM.in.1 -> REF_SUM.out.1 -> AEC.in.3"


def test_reference_from_the_mix_and_mics_mixed_before_the_aec_are_blocking():
    r = audit.audit(conf_room(False))
    errs = rules(r)
    assert "AEC reference is not the signal sent to the amp" in errs
    assert "microphones are mixed or processed before the AEC" in errs
    detail = next(f["detail"] for f in r["findings"] if f["rule"] == "AEC reference is not the signal sent to the amp")
    assert "MIX.out.1" in detail and "VOL.in.1" in detail


def test_reference_not_connected_and_mic_bypassing_the_aec():
    d = conf_room(True)
    d["wires"] = [w for w in d["wires"] if w != ["REF_SUM.out.1", "AEC.in.3"]] + [["FLEX_IN.out.1", "USB_OUT.in.1"]]
    errs = rules(audit.audit(d))
    assert "AEC reference not connected" in errs
    assert "a microphone reaches the far end without echo cancelling" in errs


def test_wires_stored_either_way_round_are_followed():
    d = conf_room(False)
    d["wires"] = [[b, a] for a, b in d["wires"]]
    assert "AEC reference is not the signal sent to the amp" in rules(audit.audit(d))


def test_flex_channel_both_ways_and_idle_room():
    d = conf_room(True)
    d["components"][0]["pins"].append(pin("out", 3, "Channel 3"))
    d["wires"].append(["FLEX_IN.out.3", "MIX.in.1"])
    r = audit.audit(d, mode_states={"Mode Off": {"VOL.mute": True}, "Mode Meeting": {}}, idle_states=["Mode Off", "Mode Meeting"])
    errs = {(f["rule"], f.get("state")) for f in r["findings"] if f["severity"] == "error"}
    assert ("a Flex channel is used as an input and as an output", None) in errs
    assert ("the room is not silent in its idle mode", "Mode Meeting") in errs
    assert any(rule == "the far end hears the room in its idle mode" for rule, _ in errs)
    assert not any(s == "Mode Off" and rule == "the room is not silent in its idle mode" for rule, s in errs)


def test_reinforced_mics_are_checked_for_feedback_control_not_refused():
    d = conf_room(True)
    d["wires"].append(["FLEX_IN.out.2", "MIX.in.1"])
    assert "microphone reaches the loudspeakers (feedback)" in rules(audit.audit(d))
    r = audit.audit(d, {"reinforced_mics": ["FLEX_IN.out.2"]})
    assert "microphone reaches the loudspeakers (feedback)" not in rules(r)
