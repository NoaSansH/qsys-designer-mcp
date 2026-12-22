"""Automatic design review: the mistakes that make a room unusable, found from the saved design.

Signal paths are followed over wires and signal names, through each block, in a given state: a mixer
crosspoint that is muted or at -100 dB, or a muted gain block, stops the signal. The state is the
design's stored values, then each snapshot's contents when given (from snapshot_contents), so "the mic
never reaches the speakers" is checked in every room mode, not only as wired.

Gain structure: a nominal level (-20 dBFS unless roles["levels"] says otherwise for a block) leaves every
source and is carried through the blocks' gains: gain blocks, mixer input, crosspoint and output gains,
limiter thresholds; sources meeting in a mixer add up. A level above 0 dBFS anywhere is clipping, above
-6 dBFS at an output leaves little headroom, below -45 dBFS at an output is lost in the noise.

Roles say what is what. Without them they're inferred: speakers = Flex/Line outputs and amplifiers,
microphones = Mic/Line inputs, PC links = each USB bridge's In/Out pair.
  roles = {"mics": ["MIC_RX.out.1"], "speakers": ["SPK_OUT"], "pc_links": [["USB_IN", "USB_OUT"]],
           "aec_reference": "REF_TX.in.1", "volume": "ROOM_VOL"}
"""

from __future__ import annotations

import re
import math
from collections import defaultdict, deque

from qsys_mcp.designs import ENDPOINT_RE, NON_PASSING

SPEAKER_CLASSES = re.compile(r"^(io_card_(flex|line)_out|amplifier|io_card_.*_out_)")
MIC_CLASSES = re.compile(r"^io_card_mic_line_in")
AEC_CLASSES = re.compile(r"^acoustic_echo_canceler")
BEFORE_AEC_OK = re.compile(r"^(equalizer|filter|high_pass|gain$|delay)")   # an HPF, a preamp trim: fine before an AEC
# feedback_canceler_notch is Q-SYS's feedback controller; feedback_breaker is only a wiring-loop breaker
FEEDBACK_CONTROL = re.compile(r"^(?!feedback_breaker)(feedback|.*(fbs|notch|equalizer|filter))")
OFF_DB = -99.5
NOMINAL = -20.0          # dBFS a source is assumed to deliver
CLIP, HEADROOM, NOISE = 0.0, -6.0, -45.0
NOT_AN_OUTPUT = re.compile(r"meter|level|snapshot|controller", re.I)


def _muted(v) -> bool:
    if v is None:
        return False
    if isinstance(v, dict):
        v = v.get("string", v.get("value"))
    s = str(v).strip().lower()
    return s in ("1", "1.0", "true", "muted", "on")


def _db(v):
    if isinstance(v, dict):
        v = v.get("value", v.get("string"))
    try:
        return float(str(v).lower().replace("db", "").strip())
    except (TypeError, ValueError):
        return None


def _num(name: str):
    m = re.search(r"(\d+)\s*(left|right)?$", name.strip(), re.I)
    return (int(m.group(1)), (m.group(2) or "").lower()) if m else (None, "")


def links(design: dict) -> list[tuple[str, str]]:
    """(output pin, input pin) for every wire and signal name, as Designer really connects them when the
    design says so (compiled_links), else as drawn (a wire may be stored either way round)."""
    out = []
    for a, b in design.get("compiled_links") or design["wires"]:
        if ".in." in a and ".out." in b:
            a, b = b, a
        out.append((a, b))
    return out


def _block(pin: str) -> str:
    return pin.split(".", 1)[0]


class Graph:
    def __init__(self, design: dict, state: dict | None = None):
        """state: {"BLOCK.control": value} over the stored values (a snapshot's contents)."""
        self.design = design
        self.by_name = {c["name"]: c for c in design["components"]}
        self.state = state or {}
        self.edges = defaultdict(list)
        self.gain = {}                     # (from pin, to pin) -> dB through a block
        self.ceiling = {}                  # output pin -> the most it can carry (a limiter's threshold)
        self.back = defaultdict(list)       # input pin -> output pins wired to it
        for a, b in links(design):
            self.edges[a].append(b)
            self.back[b].append(a)
        for c in design["components"]:
            ins = [p for p in c["pins"] if p["dir"] == "in" and not p.get("control")]
            outs = [p for p in c["pins"] if p["dir"] == "out" and not p.get("control")]
            for i in ins:
                if (c["class"], i["name"]) in NON_PASSING:
                    continue
                for o in outs:
                    if self._passes(c, i, o):
                        a, b = f"{c['name']}.in.{i['index']}", f"{c['name']}.out.{o['index']}"
                        self.edges[a].append(b)
                        self.gain[(a, b)] = self._gain(c, i, o)
                        if c["class"].startswith("limiter"):
                            t = _db(self.value(c, "threshold_level"))
                            self.ceiling[b] = t if t is not None else 0.0

    def _gain(self, c: dict, i: dict, o: dict) -> float:
        cls = c["class"]

        def db(control):
            v = _db(self.value(c, control))
            return v if v is not None else 0.0
        if cls == "gain":
            return db("gain")
        if cls == "mixer":
            ni, _ = _num(i["name"])
            no, _ = _num(o["name"])
            if ni is None or no is None:
                return 0.0
            return db(f"input_{ni}_gain") + db(f"input_{ni}_output_{no}_gain") + db(f"output_{no}_gain")
        return 0.0

    def value(self, c: dict, control: str):
        key = f"{c['name']}.{control}"
        if key in self.state:
            return self.state[key]
        return c.get("values", {}).get(control)

    def _passes(self, c: dict, i: dict, o: dict) -> bool:
        cls = c["class"]
        if cls == "mixer":
            ni, _ = _num(i["name"])
            no, _ = _num(o["name"])
            if ni is None or no is None:
                return True
            if _muted(self.value(c, f"input_{ni}_mute")) or _muted(self.value(c, f"output_{no}_mute")):
                return False
            if _muted(self.value(c, f"input_{ni}_output_{no}_mute")):
                return False
            g = _db(self.value(c, f"input_{ni}_output_{no}_gain"))
            return g is None or g > OFF_DB
        if cls == "gain":
            if _muted(self.value(c, "mute")):
                return False
            g = _db(self.value(c, "gain"))
            ni, si = _num(i["name"])
            no, so = _num(o["name"])
            if si and so and si != so:          # stereo: left to left, right to right
                return False
            if ni is not None and no is not None and not si and ni != no:   # multi-channel: channel to channel
                return False
            return g is None or g > OFF_DB
        if cls.startswith(("equalizer", "limiter", "compressor", "filter", "delay")):
            ni, si = _num(i["name"])
            no, so = _num(o["name"])
            return (si == so if si or so else ni is None or no is None or ni == no)
        return True

    def levels(self, sources: dict[str, float]) -> dict[str, float]:
        """Nominal level at every pin reached, from each source pin's level: summed in power where
        sources meet, each source following its loudest path; limiters cap what they pass."""
        total = defaultdict(float)
        for start, level in sources.items():
            best = {start: level}
            todo = [start]
            for _ in range(20000):
                if not todo:
                    break
                p = todo.pop()
                for q in self.edges.get(p, []):
                    lv = best[p] + self.gain.get((p, q), 0.0)
                    if q in self.ceiling:
                        lv = min(lv, self.ceiling[q])
                    if q not in best or lv > best[q] + 0.01:
                        best[q] = lv
                        todo.append(q)
            for p, lv in best.items():
                total[p] += 10 ** (lv / 10)
        return {p: 10 * math.log10(v) for p, v in total.items() if v > 0}

    def reach(self, starts: list[str]) -> set[str]:
        seen, q = set(), deque(starts)
        while q:
            p = q.popleft()
            if p in seen:
                continue
            seen.add(p)
            q.extend(self.edges.get(p, []))
        return seen

    def pins(self, ref: str, direction: str | None = None) -> list[str]:
        m = ENDPOINT_RE.match(ref)
        name = m["name"] if m else ref
        c = self.by_name.get(name)
        if c is None:
            return []
        if m:
            return [f"{name}.{p['dir']}.{p['index']}" for p in c["pins"]
                    if p["dir"] == m["dir"] and (str(p["index"]) == m["pin"] or p["name"].lower() == m["pin"].lower())]
        return [f"{name}.{p['dir']}.{p['index']}" for p in c["pins"]
                if (direction is None or p["dir"] == direction) and not p.get("control")]


def _text(c: dict, control: str) -> str:
    v = c.get("values", {}).get(control)
    if isinstance(v, dict):
        v = v.get("string", v.get("value"))
    return "" if v is None else str(v)


def network_audio(design: dict, wired: set) -> list[tuple[str, str]]:
    """Software Dante channels in use with no subscription, AES67 receivers with no stream."""
    kinds = {i["name"]: i["type"] for i in design.get("inventory", [])}
    out = []
    for c in design["components"]:
        origin = (c.get("inventory") or {}).get("item")
        kind = kinds.get(origin, "")
        if kind == "SoftDanteInput" and str(c.get("properties", {}).get("external_config", "False")) != "True":
            for p in c["pins"]:
                key = f"{c['name']}.out.{p['index']}"
                n, _ = _num(p["name"])
                if p["dir"] == "out" and not p.get("control") and key in wired and n is not None \
                        and not _text(c, f"channel_{n}_subscription_device"):
                    out.append(("Dante channel in use with no subscription",
                                f"{c['name']} channel {n}: give it its transmitter (dante_subscriptions {{\"{n}\": \"Device@Channel\"}})"))
        elif kind == "Aes67Receiver" and any(f"{c['name']}.out.{p['index']}" in wired for p in c["pins"]):
            if not _text(c, "stream_name") and not _text(c, "user_address"):
                out.append(("AES67 receiver with no stream", f"{c['name']}: give it the stream's name (aes67_stream)"))
    return out


def _merge_states(findings: list[dict]) -> list[dict]:
    """The same finding in several states, once, with the states it shows in."""
    out, seen = [], {}
    for f in findings:
        key = (f["severity"], f["rule"], f["detail"])
        if key in seen and "state" in f:
            first = seen[key]
            first["states"] = first.get("states", [first.pop("state")] if "state" in first else []) + [f["state"]]
            continue
        seen[key] = f
        out.append(f)
    return out


def infer_roles(design: dict) -> dict:
    comps = design["components"]
    speakers = [c["name"] for c in comps if SPEAKER_CLASSES.match(c["class"])]
    mics = [c["name"] for c in comps if MIC_CLASSES.match(c["class"])]
    for p in _mic_pins(design):                       # Flex / Dante channels feeding an AEC or an automixer
        if p not in mics and _block(p) not in mics:
            mics.append(p)
    pairs = []
    rx = {c["properties"].get("bridge_name"): c["name"] for c in comps if c["class"] == "usb_receiver"}
    for c in comps:
        if c["class"] == "usb_transmitter" and c["properties"].get("bridge_name") in rx:
            pairs.append([rx[c["properties"]["bridge_name"]], c["name"]])
    return {"mics": mics, "speakers": speakers, "pc_links": pairs}


# ---- echo cancelling: traced, never assumed -------------------------------------------------------

def _comp(design: dict, name: str) -> dict | None:
    return next((c for c in design["components"] if c["name"] == name), None)


def _signal_ins(c: dict) -> list[dict]:
    return [p for p in c["pins"] if p["dir"] == "in" and _audio(p)]


def _aec_pins(design: dict) -> list[tuple[str, list[str], list[str]]]:
    """(AEC block, its mic input pins, its Reference input pins)."""
    out = []
    for c in design["components"]:
        if AEC_CLASSES.match(c["class"]):
            ins = _signal_ins(c)
            ref = [f"{c['name']}.in.{p['index']}" for p in ins if p["name"].lower().startswith("reference")]
            mic = [f"{c['name']}.in.{p['index']}" for p in ins if not p["name"].lower().startswith("reference")]
            out.append((c["name"], mic, ref))
    return out


def _upstream(design: dict, g: Graph, pin: str, through) -> tuple[list[list[str]], list[str]]:
    """Walk back from an input pin: over wires, and through the blocks `through(c)` accepts (from any of
    their outputs to all their signal inputs). Returns the paths that end on an output pin of a block
    `through` refuses (each path: that pin first, `pin` last) and the blocks crossed."""
    paths, crossed, todo, seen = [], [], [[pin]], set()
    while todo:
        path = todo.pop()
        for src in g.back.get(path[0], []):
            if src in seen:
                continue
            seen.add(src)
            c = _comp(design, _block(src))
            if c is not None and through(c) and _signal_ins(c):
                crossed.append(c["name"])
                for p in _signal_ins(c):
                    todo.append([f"{c['name']}.in.{p['index']}", src] + path)
            else:
                paths.append([src] + path)
    return paths, crossed


def _mic_pins(design: dict) -> list[str]:
    """Source channels (a block with no signal input) that reach an AEC's mic input, or an automixer
    straight, through nothing but filters and trims."""
    g = Graph(design, {})
    found = []
    targets = [p for _, mic, _ in _aec_pins(design) for p in mic]
    for c in design["components"]:
        if c["class"].startswith("auto_mixer"):
            targets += [f"{c['name']}.in.{p['index']}" for p in _signal_ins(c)]
    for t in targets:
        for path in _upstream(design, g, t, lambda c: bool(BEFORE_AEC_OK.match(c["class"])))[0]:
            c = _comp(design, _block(path[0]))
            if c is not None and not _signal_ins(c) and path[0] not in found:
                found.append(path[0])
    return found


def _speaker_pins(g: Graph, roles: dict) -> set[str]:
    return {p for s in roles["speakers"] for p in g.pins(s, "in")}


def echo_cancelling(design: dict, roles: dict) -> tuple[list[tuple[str, str, str]], list[dict]]:
    """The AEC rules, on the real links. Returns findings (severity, rule, detail) and, for every AEC
    reference, the traced proof: each tap pin, what it feeds, and the path down to the reference."""
    g = Graph(design, {})
    found, traces = [], []
    spk = _speaker_pins(g, roles)
    refs = [(aec, r) for aec, _, rs in _aec_pins(design) for r in rs]
    for extra in ([roles["aec_reference"]] if isinstance(roles.get("aec_reference"), str) else roles.get("aec_reference") or []):
        refs += [(_block(extra), p) for p in g.pins(extra, "in")]

    ref_pins = {r for _, r in refs}

    def ref_leg(c: dict, depth: int = 0) -> bool:
        """A mixer or gain whose outputs go only to references (or to other such blocks): it sums the
        speaker feed into the reference, so the tap is further up."""
        if c["class"] not in ("mixer", "gain") or depth > 3:
            return False
        outs = [f"{c['name']}.out.{p['index']}" for p in c["pins"] if p["dir"] == "out" and _audio(p)]
        targets = [q for o in outs for q in g.edges.get(o, [])]
        if not targets:
            return False
        for q in targets:
            if q in ref_pins:
                continue
            nxt = _comp(design, _block(q))
            if nxt is None or not ref_leg(nxt, depth + 1):
                return False
        return True

    for aec, ref in refs:
        if not g.back.get(ref):
            found.append(("error", "AEC reference not connected", f"{ref}: nothing feeds it, the AEC can't cancel any echo"))
            continue
        paths, _ = _upstream(design, g, ref, ref_leg)
        for path in paths:
            tap = path[0]
            feeds = [q for q in g.edges.get(tap, []) if q in spk]
            c = _comp(design, _block(tap))
            trace = {"reference": ref, "tap": tap, "tap_block": f"{_block(tap)} ({c['class'] if c else '?'})",
                     "tap_feeds_speakers": feeds, "path": " -> ".join(path)}
            traces.append(trace)
            if not feeds:
                found.append(("error", "AEC reference is not the signal sent to the amp",
                              f"{ref} is fed from {tap} ({trace['tap_block']}), which goes to "
                              f"{', '.join(g.edges.get(tap, [])) or 'nothing else'}, not to a speaker output: tap the "
                              "reference on the pins that feed the speakers, after the volume, EQ and limiter"))
            elif c is not None and not c["class"].startswith(("limiter", "compressor")):
                found.append(("warning", "AEC reference tapped after a block other than a limiter",
                              f"{tap} ({trace['tap_block']}) feeds the speakers and the reference: fine only if nothing "
                              "after the volume and EQ is missing (normally the limiter is the last block)"))
    # what reaches the speakers from the far end must be in the reference
    if refs:
        tapped = {q for t in traces for q in t["tap_feeds_speakers"]}
        far = [p for rx, _ in roles["pc_links"] for p in g.pins(rx, "out")]
        heard = g.reach(far) & spk
        missing = sorted(heard - tapped)
        if missing:
            found.append(("warning", "a loudspeaker channel carrying the far end is missing from the AEC reference",
                          ", ".join(missing[:6])))
    # mics go into the AEC alone, before any mixing or automixing
    for aec, mics, _ in _aec_pins(design):
        for m in mics:
            paths, _ = _upstream(design, g, m, lambda c: bool(BEFORE_AEC_OK.match(c["class"])))
            for path in paths:
                c = _comp(design, _block(path[0]))
                if c is not None and _signal_ins(c):
                    found.append(("error", "microphones are mixed or processed before the AEC",
                                  f"{m} is fed from {path[0]} ({c['class']}): each mic needs its own AEC channel, "
                                  "straight from the mic (an HPF is fine), and the automixer after the AEC"))
    return found, traces


def flex_conflicts(design: dict) -> list[str]:
    """Flex channels used as an input and as an output at once."""
    ins, outs = set(), set()
    for a, b in links(design):
        ca, cb = _comp(design, _block(a)), _comp(design, _block(b))
        if ca is not None and "flex_in" in ca["class"]:
            ins.add(int(a.rsplit(".", 1)[1]) if a.rsplit(".", 1)[1].isdigit() else -1)
        if cb is not None and "flex_out" in cb["class"]:
            outs.add(int(b.rsplit(".", 1)[1]) if b.rsplit(".", 1)[1].isdigit() else -1)
    for c in design["components"]:
        if "flex_out" in c["class"]:
            for k, v in c.get("values", {}).items():
                m = re.match(r"channel_(\d+)_flex_output_enable$", k)
                if m and _muted(v):
                    outs.add(int(m.group(1)))
    return sorted(str(x) for x in (ins & outs) if x > 0)


def _audio(p: dict) -> bool:
    return not p.get("control") and not p.get("domain")


def _sources(design: dict, levels: dict) -> dict[str, float]:
    """Output pins of the blocks that bring signal in (no audio input), at their nominal level."""
    out = {}
    for c in design["components"]:
        ins = [p for p in c["pins"] if p["dir"] == "in" and _audio(p)]
        outs = [p for p in c["pins"] if p["dir"] == "out" and _audio(p)]
        if outs and not ins:
            for p in outs:
                key = f"{c['name']}.out.{p['index']}"
                out[key] = float(levels.get(key, levels.get(c["name"], NOMINAL)))
    return out


def _outputs(design: dict) -> list[str]:
    """Input pins of the blocks that take signal out (no audio output): speakers, PC sends, network TX."""
    out = []
    for c in design["components"]:
        if NOT_AN_OUTPUT.search(c["class"]):
            continue
        ins = [p for p in c["pins"] if p["dir"] == "in" and _audio(p)]
        outs = [p for p in c["pins"] if p["dir"] == "out" and _audio(p)]
        if ins and not outs:
            out += [f"{c['name']}.in.{p['index']}" for p in ins]
    return out


def gain_structure(design: dict, state: dict | None = None, levels: dict | None = None) -> dict:
    """{"outputs": {pin: dBFS}, "clipping": {pin: dBFS}} at nominal source levels."""
    g = Graph(design, state)
    lv = g.levels(_sources(design, levels or {}))
    outputs = {p: round(lv[p], 1) for p in _outputs(design) if p in lv}
    clipping = {p: round(v, 1) for p, v in lv.items() if v > CLIP + 0.05}
    return {"outputs": outputs, "clipping": clipping}


def _reach_without(g: Graph, starts: list[str], skip_blocks: set[str]) -> set[str]:
    """Like reach, but never through the blocks named (their inputs don't lead to their outputs)."""
    seen, q = set(), deque(starts)
    while q:
        p = q.popleft()
        if p in seen:
            continue
        seen.add(p)
        for n in g.edges.get(p, []):
            if ".in." in p and _block(p) in skip_blocks and _block(n) == _block(p):
                continue
            q.append(n)
    return seen


def audit(design: dict, roles: dict | None = None, snapshot_values: dict | None = None,
          mode_states: dict | None = None, idle_states: list[str] | None = None) -> dict:
    """mode_states: {"Mode Off": {"BLOCK.control": value}} what each room-logic mode sets, checked like a
    snapshot; idle_states: the states in which the room must be silent (nothing to the speakers, no mic to
    the far end)."""
    roles = {**infer_roles(design), **(roles or {})}
    states = {"stored values": {}}
    for bank, snaps in (snapshot_values or {}).items():
        for n, vals in snaps.items():
            states[f"{bank} {n}"] = vals
    states.update(mode_states or {})
    reinforced = set(roles.get("reinforced_mics") or [])
    aecs = {c["name"] for c in design["components"] if AEC_CLASSES.match(c["class"])}
    findings = []
    output_levels = {}

    def add(severity, rule, detail, state=None):
        findings.append({"severity": severity, "rule": rule, "detail": detail, **({"state": state} if state else {})})

    for state_name, state in states.items():
        g = Graph(design, state)
        spk_in = [p for s in roles["speakers"] for p in g.pins(s, "in")]
        for mic in roles["mics"]:
            reached = g.reach(g.pins(mic, "out"))
            hit = sorted(p for p in spk_in if p in reached)
            if hit and (mic in reinforced or _block(mic) in reinforced):
                if state_name == "stored values":
                    blocks = {_block(p) for p in reached}
                    classes = [c["class"] for c in design["components"] if c["name"] in blocks]
                    if not any(c.startswith("auto_mixer") for c in classes):
                        add("warning", "speech reinforcement without an automixer or gate",
                            f"{mic}: every open mic lowers the gain before feedback")
                    if not any(FEEDBACK_CONTROL.search(c) for c in classes):
                        add("warning", "speech reinforcement without feedback control (HPF, notch EQ, feedback suppressor)", mic)
            elif hit:
                add("error", "microphone reaches the loudspeakers (feedback)", f"{mic} -> {', '.join(hit[:4])}", state_name)
            far_tx = [p for _, tx in roles["pc_links"] for p in g.pins(tx, "in")]
            if aecs and far_tx:
                leak = sorted(p for p in _reach_without(g, g.pins(mic, "out"), aecs) if p in far_tx)
                if leak:
                    add("error", "a microphone reaches the far end without echo cancelling",
                        f"{mic} -> {', '.join(leak[:3])}", state_name)
        if state_name in (idle_states or []):
            loud = sorted(p for p in g.reach(list(_sources(design, {}))) if p in spk_in)
            if loud:
                add("error", "the room is not silent in its idle mode", ", ".join(loud[:4]), state_name)
            far_tx = [p for _, tx in roles["pc_links"] for p in g.pins(tx, "in")]
            heard = sorted(p for m in roles["mics"] for p in g.reach(g.pins(m, "out")) if p in far_tx)
            if heard:
                add("error", "the far end hears the room in its idle mode", ", ".join(heard[:3]), state_name)
            hot = sorted({m for m in roles["mics"] if any(p in spk_in for p in g.reach(g.pins(m, "out")))})
            if hot:
                add("error", "microphones open in the idle mode", ", ".join(hot[:4]), state_name)
        for rx, tx in roles["pc_links"]:
            reached = g.reach(g.pins(rx, "out"))
            hit = [p for p in g.pins(tx, "in") if p in reached]
            if hit:
                add("error", "a PC gets its own audio back (echo or loop)", f"{rx} -> {tx}", state_name)
        gs = gain_structure(design, state, roles.get("levels"))
        for p, v in gs["clipping"].items():
            add("error", "clipping at nominal level", f"{p}: {v:+.1f} dBFS", state_name)
        for p, v in gs["outputs"].items():
            if p in gs["clipping"]:
                continue
            if v > HEADROOM:
                add("warning", "little headroom at an output", f"{p}: {v:+.1f} dBFS at nominal level", state_name)
            elif v < NOISE:
                add("warning", "very low level at an output", f"{p}: {v:+.1f} dBFS at nominal level", state_name)
        if gs["outputs"]:
            output_levels[state_name] = gs["outputs"]
        if roles.get("aec_reference") and roles.get("volume") and state_name == "stored values":
            vol_out = g.pins(roles["volume"], "out")
            ref = g.pins(roles["aec_reference"], "in")
            reached = Graph(design, {}).reach(vol_out)   # wiring only: is the reference after the volume?
            if not any(p in reached for p in ref):
                add("warning", "AEC reference is not taken after the room volume",
                    f"{roles['aec_reference']} isn't fed from {roles['volume']}: far-end level changes won't follow")

    # echo cancelling, traced on the real links
    ec, traces = echo_cancelling(design, roles)
    for sev, rule, detail in ec:
        add(sev, rule, detail)
    for ch in flex_conflicts(design):
        add("error", "a Flex channel is used as an input and as an output", f"channel {ch}")
    g0 = Graph(design, {})
    for p in sorted(_speaker_pins(g0, roles)):
        for src in g0.back.get(p, []):
            c = _comp(design, _block(src))
            if c is not None and _signal_ins(c) and not c["class"].startswith(("limiter", "compressor", "amplifier")):
                add("warning", "no limiter as the last block before the amp", f"{p} is fed from {src} ({c['class']})")

    # static hygiene, once
    wired = {p for w in design["wires"] for p in w}
    for f in network_audio(design, wired):
        add("warning", *f)
    for c in design["components"]:
        sig = [p for p in c["pins"] if not p.get("control")]
        if sig and not any(f"{c['name']}.{p['dir']}.{p['index']}" in wired for p in sig):
            add("warning", "block with no connection", c["name"])
        v = c.get("values", {})
        if c["class"] == "limiter_peak" and (_db(v.get("threshold_level")) or 0) > 0:
            add("warning", "limiter threshold above 0 dBFS", f"{c['name']}: {_db(v.get('threshold_level'))} dB")
        for k, val in v.items():
            d = _db(val) if isinstance(val, dict) and "value" in val else None
            if d is not None and k.endswith("gain") and d > 12 and c["class"] in ("gain", "mixer"):
                add("info", "high stored gain", f"{c['name']}.{k} = {d:+g} dB")
    exposed = [c["name"] for c in design["components"] if c.get("script_access") in ("External", "All")]
    if exposed:
        add("info", "blocks open to QRC (check each is needed)", ", ".join(exposed))
    order = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: order[f["severity"]])
    findings = _merge_states(findings)
    return {"roles": roles, "states_checked": list(states), "output_levels": output_levels, "aec_reference_trace": traces,
            "errors": sum(f["severity"] == "error" for f in findings),
            "warnings": sum(f["severity"] == "warning" for f in findings), "findings": findings}
