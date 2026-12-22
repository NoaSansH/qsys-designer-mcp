"""The room's touch panel as one HTML5 page that talks to the Core over QRWC (Q-SYS Remote WebSocket Control).

It drives only the room logic's Text Controller (make_room_logic / room_logic): mode buttons, sources, the mic
mute, volumes (fader, + / -, mute), the current mode and the status line, all read back from the Core, so the
page can never disagree with the room. One file, no build step and nothing loaded from the internet: open it
on a tablet, a touch screen or a phone, or serve it from any web server.

QRWC (Designer 10.0 or later): a WebSocket to wss://<core>/qrc-public-api/v0 carrying QRC JSON-RPC (the same
methods as TCP 1710, with the access token as "apiKey" in each message). The Core needs its WebSocket service
on (Core Manager > Network > Services), the logic's Script Access set to External or All (room_logic does), a
design running (not emulation), and an access token when Access Control is on.

Page address options: ?core=<ip or name>&key=<access token>&tls=0 (ws:// instead of wss://, for a Core whose
certificate the browser doesn't trust) and ?demo=1 (no Core: the page simulates the room, to look at it).
"""

from __future__ import annotations

import html
import json

from qsys_mcp import roomlogic

THEMES = {
    "nuit": {"bg": "#0B0F14", "card": "#141A22", "raised": "#1E2631", "line": "#232B36", "text": "#E8EDF3",
             "dim": "#9AA6B5", "accent": "#4C8DFF", "ok": "#2BC4A9", "danger": "#FF6B6E", "on_accent": "#0B0F14"},
    "clair": {"bg": "#F3F5F8", "card": "#FFFFFF", "raised": "#EEF1F5", "line": "#D9DEE5", "text": "#16191E",
              "dim": "#5B6573", "accent": "#1F62D6", "ok": "#0E7C6B", "danger": "#C62828", "on_accent": "#FFFFFF"},
    "marine": {"bg": "#081726", "card": "#0F2338", "raised": "#163150", "line": "#1E4064", "text": "#EAF2FB",
               "dim": "#9FB7CF", "accent": "#3AA0FF", "ok": "#2BC4A9", "danger": "#FF6B6E", "on_accent": "#081726"},
}
WORDS = {
    "fr": {"modes": "Mode de la salle", "sources": "Source", "volume": "Volume", "mute": "Couper", "muted": "Muet",
           "mic_muted": "Micros coupés · toucher pour ouvrir", "mic_live": "Micros ouverts · toucher pour couper",
           "mic_idle": "Micros coupés, salle éteinte", "up": "Monter", "down": "Baisser",
           "connecting": "Connexion au Core…", "offline": "Core injoignable, nouvel essai…", "demo": "Démo (sans Core)",
           "auth": "Accès refusé : vérifiez le jeton (key=…)",
           "walls": "Cloisons", "switches": "Commandes", "devices": "Équipements", "follow": "Suivi caméra"},
    "en": {"modes": "Room mode", "sources": "Source", "volume": "Volume", "mute": "Mute", "muted": "Muted",
           "mic_muted": "Mics muted · tap to open", "mic_live": "Mics live · tap to mute",
           "mic_idle": "Mics muted, room off", "up": "Raise", "down": "Lower",
           "connecting": "Connecting to the Core…", "offline": "Core unreachable, retrying…", "demo": "Demo (no Core)",
           "auth": "Access denied: check the token (key=…)",
           "walls": "Walls", "switches": "Controls", "devices": "Equipment", "follow": "Camera follow"},
}


def _icon(text: str) -> str:
    t = text.lower()
    if t in ("off", "eteint", "éteint", "veille", "standby") or "off" in t.split():
        return "power"
    if any(w in t for w in ("meet", "réun", "reun", "visio", "teams", "zoom", "call", "conf")):
        return "people"
    if any(w in t for w in ("pres", "prés", "film", "proj", "screen", "écran", "video", "vidéo")):
        return "screen"
    if any(w in t for w in ("pc", "laptop", "ordi", "usb", "mac")):
        return "laptop"
    if "hdmi" in t or "câble" in t or "cable" in t:
        return "hdmi"
    if any(w in t for w in ("music", "musique", "bgm", "radio")):
        return "music"
    if any(w in t for w in ("sépar", "separ", "split", "réuni", "combined", "joined", "mur", "wall")):
        return "wall"
    return "dot"


def page_config(cfg: dict, component: str = "ROOM_CONTROL", lang: str | None = None, core: str | None = None,
                subtitle: str = "") -> dict:
    """What the page needs from the room logic: control names and labels only."""
    problems = roomlogic.validate(cfg)
    if problems:
        raise ValueError("; ".join(problems))
    s = roomlogic.settings(cfg)
    lang = lang or cfg.get("lang", "fr")
    out = {"name": s["name"], "subtitle": subtitle, "component": component, "core": core or "", "lang": lang,
           "words": WORDS.get(lang, WORDS["fr"]), "idle": s.get("idle_mode") or "",
           "modes": [{"name": m["name"], "label": m["label"], "control": m["button"], "icon": _icon(m["name"] + " " + m["label"]),
                      "idle": m["name"] == s.get("idle_mode"), "mic_mute": m.get("mic_mute")} for m in s["modes"]],
           "volumes": [{"name": v["name"], "control": f"Volume_{v['suffix']}", "up": f"VolumeUp_{v['suffix']}",
                        "down": f"VolumeDown_{v['suffix']}", "mute": f"Mute_{v['suffix']}", "min": v["min"], "max": v["max"],
                        "default": v["default"], "step": v["step"]} for v in s["volumes"]],
           "sources": [{"label": c["label"], "control": f"Source_{i}", "icon": _icon(c["label"])}
                       for i, c in enumerate((s.get("sources") or {}).get("choices", []), 1)],
           "mic": bool(s.get("mic_mute")), "ready": s["texts"]["ready"], "idle_mic": s["texts"]["idle_mic"]}
    words = out["words"]
    momentary = {sw["name"] for sw in cfg.get("switches", []) if sw.get("momentary")}
    extras = [(words["walls"], [{"label": w["name"], "control": w["button"], "icon": "wall"}
                                for w in (s.get("partitions") or {}).get("walls", [])]),
              (words["switches"], [{"label": x["name"], "control": x["button"], "icon": _icon(x["name"]),
                                    "momentary": x["name"] in momentary} for x in s.get("switches", [])]
               + ([{"label": words["follow"], "control": "CameraFollow", "icon": "dot"}] if s.get("camera_follow") else [])),
              (words["devices"], [{"label": d["name"], "control": d["power"], "status": d["status"], "icon": "power"}
                                  for d in s.get("devices", [])])]
    out["extras"] = [{"title": t, "items": items} for t, items in extras if items]
    return out


def controls(cfg: dict) -> list[str]:
    """Every control the page reads or writes on the logic."""
    p = page_config(cfg)
    names = ["Mode", "Status"] + [m["control"] for m in p["modes"]] + [s["control"] for s in p["sources"]]
    for sec in p["extras"]:
        names += [x["control"] for x in sec["items"]] + [x["status"] for x in sec["items"] if x.get("status")]
    for v in p["volumes"]:
        names += [v["control"], v["up"], v["down"], v["mute"]]
    return names + (["MicMute"] if p["mic"] else [])


def build(cfg: dict, component: str = "ROOM_CONTROL", theme: str = "nuit", lang: str | None = None,
          core: str | None = None, subtitle: str = "", accent: str | None = None, help_text: str = "") -> str:
    if theme not in THEMES:
        raise ValueError(f"theme must be one of {', '.join(THEMES)}")
    p = page_config(cfg, component, lang, core, subtitle)
    p["help"] = help_text
    t = dict(THEMES[theme])
    if accent:
        t["accent"] = accent
    css_vars = ";".join(f"--{k.replace('_', '-')}:{v}" for k, v in t.items())
    data = json.dumps(p, ensure_ascii=False).replace("</", "<\\/")
    return (PAGE.replace("%LANG%", html.escape(p["lang"])).replace("%TITLE%", html.escape(p["name"]))
            .replace("%VARS%", css_vars).replace("%CONFIG%", data))


PAGE = r"""<!doctype html>
<html lang="%LANG%">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<title>%TITLE%</title>
<!-- Generated by qsys-designer-mcp (make_room_web). Room settings: the JSON block "room" at the end. -->
<style>
:root{%VARS%;--r:22px;font-family:Inter,"Segoe UI",system-ui,-apple-system,Roboto,sans-serif;color:var(--text);background:var(--bg)}
*{box-sizing:border-box}
[hidden]{display:none!important}
html,body{margin:0;height:100%;background:var(--bg);-webkit-tap-highlight-color:transparent;user-select:none}
button{font:inherit;color:inherit;cursor:pointer;touch-action:manipulation}
button:focus-visible,input:focus-visible{outline:3px solid var(--accent);outline-offset:3px}
button:disabled,input:disabled{cursor:not-allowed}
.app{min-height:100%;display:flex;flex-direction:column;gap:clamp(14px,2.4vw,24px);padding:clamp(16px,3vw,32px) clamp(16px,3vw,36px)}
header{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}
h1{margin:0;font-size:clamp(24px,3.2vw,34px);font-weight:650;letter-spacing:-.4px}
.sub{margin:4px 0 0;font-size:15px;color:var(--dim)}
.right{display:flex;align-items:center;gap:16px}
.pill{display:flex;align-items:center;gap:10px;padding:10px 18px;border-radius:999px;border:1px solid var(--line);background:var(--card);font-weight:600}
.pill.on{border-color:color-mix(in srgb,var(--accent) 45%,transparent);background:color-mix(in srgb,var(--accent) 14%,var(--card))}
.dot{width:10px;height:10px;border-radius:50%;background:var(--dim)}
.pill.on .dot{background:var(--ok)}
.clock{font-size:clamp(22px,2.6vw,28px);font-weight:500;color:var(--dim);font-variant-numeric:tabular-nums}
main{flex:1;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:clamp(14px,2.4vw,24px);min-height:0}
.col{display:flex;flex-direction:column;gap:clamp(14px,2.4vw,24px);min-width:0}
h2{margin:0 0 12px;font-size:13px;font-weight:650;letter-spacing:1.4px;text-transform:uppercase;color:var(--dim)}
.src small.dev{display:block;font-size:12px;color:var(--dim);font-weight:500}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:16px}
.mode{min-height:clamp(120px,19vh,170px);padding:20px;border-radius:var(--r);border:2px solid var(--line);background:var(--card);display:flex;flex-direction:column;justify-content:space-between;align-items:flex-start;gap:14px;text-align:left;transition:all .18s ease}
.mode .ic{width:52px;height:52px;border-radius:16px;background:var(--raised);display:grid;place-items:center;color:var(--dim)}
.mode b{font-size:clamp(19px,2vw,24px);font-weight:650}
.mode[aria-pressed=true]{border-color:var(--accent);background:color-mix(in srgb,var(--accent) 14%,var(--card));box-shadow:0 10px 30px color-mix(in srgb,var(--accent) 22%,transparent)}
.mode[aria-pressed=true] .ic{background:var(--accent);color:var(--on-accent)}
.mode.idle[aria-pressed=true]{border-color:var(--danger);background:color-mix(in srgb,var(--danger) 12%,var(--card));box-shadow:none}
.mode.idle[aria-pressed=true] .ic{background:var(--danger);color:var(--on-accent)}
.src{min-height:80px;padding:0 20px;border-radius:18px;border:2px solid var(--line);background:var(--card);display:flex;align-items:center;gap:14px;font-size:clamp(17px,1.8vw,20px);font-weight:600;transition:all .18s ease}
.src .ic{width:44px;height:44px;border-radius:12px;background:var(--raised);display:grid;place-items:center;color:var(--dim)}
.src[aria-pressed=true]{border-color:var(--ok);background:color-mix(in srgb,var(--ok) 13%,var(--card))}
.src[aria-pressed=true] .ic{color:var(--ok)}
.mic{flex:1;min-height:96px;border-radius:var(--r);border:2px solid var(--ok);background:color-mix(in srgb,var(--ok) 11%,var(--card));color:var(--ok);display:flex;align-items:center;justify-content:center;gap:16px;font-size:clamp(18px,2vw,24px);font-weight:700;padding:16px;transition:all .18s ease}
.mic[aria-pressed=true]{border-color:var(--danger);background:color-mix(in srgb,var(--danger) 12%,var(--card));color:var(--danger)}
aside{padding:22px;border-radius:24px;background:var(--card);border:1px solid var(--line);display:flex;flex-direction:column}
.vols{flex:1;display:flex;gap:16px}
.vol{flex:1 1 110px;max-width:170px;min-width:96px;display:flex;flex-direction:column;align-items:center;gap:12px}
.vol label{font-size:17px;font-weight:650;text-align:center}
.val{font-size:22px;font-weight:650;font-variant-numeric:tabular-nums}
.val.m{color:var(--danger)}
.step,.mute{width:100%;min-height:52px;border-radius:14px;border:1px solid var(--line);background:var(--raised);font-size:26px;font-weight:600}
.mute{font-size:15px;font-weight:700;letter-spacing:.6px;text-transform:uppercase;border-width:2px}
.mute[aria-pressed=true]{border-color:var(--danger);color:var(--danger);background:color-mix(in srgb,var(--danger) 14%,var(--raised))}
input[type=range]{writing-mode:vertical-lr;direction:rtl;width:56px;flex:1;min-height:140px;margin:0;accent-color:var(--accent);cursor:pointer}
footer{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;font-size:15px;color:var(--dim);min-height:20px}
.off .need-on{opacity:.45}
.banner{position:fixed;left:50%;bottom:20px;transform:translateX(-50%);padding:12px 20px;border-radius:999px;background:var(--raised);border:1px solid var(--line);font-weight:600;display:none}
.banner.show{display:block}
.offline main{opacity:.4;pointer-events:none}
@media (max-width:900px),(orientation:portrait){
  main{grid-template-columns:minmax(0,1fr)}
  .vols{justify-content:space-around}
  input[type=range]{min-height:180px}
}
@media (max-width:600px){
  .grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
  .mode{min-height:104px;padding:14px;gap:10px}
  .mode .ic{width:40px;height:40px;border-radius:12px}
  .src{min-height:64px;padding:0 12px}
  .mic{min-height:76px}
  aside{padding:16px}
}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
</style>
</head>
<body>
<div class="app off" id="app">
  <header>
    <div><h1 id="name"></h1><p class="sub" id="sub"></p></div>
    <div class="right"><div class="pill" id="pill"><span class="dot"></span><span id="mode"></span></div><div class="clock" id="clock"></div></div>
  </header>
  <main>
    <div class="col">
      <section><h2 id="t-modes"></h2><div class="grid" id="modes"></div></section>
      <section id="sec-src" class="need-on" hidden><h2 id="t-src"></h2><div class="grid" id="sources"></div></section>
      <button type="button" class="mic" id="mic" hidden></button>
      <div id="extras" class="col"></div>
    </div>
    <aside id="sec-vol" class="need-on" hidden><h2 id="t-vol"></h2><div class="vols" id="vols"></div></aside>
  </main>
  <footer><span id="status" role="status" aria-live="polite"></span><span id="help"></span></footer>
</div>
<div class="banner" id="banner" role="status"></div>
<script type="application/json" id="room">%CONFIG%</script>
<script>
"use strict";
const R = JSON.parse(document.getElementById("room").textContent), W = R.words;
const Q = new URLSearchParams(location.search);
const ICONS = {
  power: '<path d="M12 3v9"/><path d="M6.3 6.8a8 8 0 1 0 11.4 0"/>',
  people: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.8-3.6 3.4-5.5 6.5-5.5s5.7 1.9 6.5 5.5"/><circle cx="17" cy="9" r="2.5"/><path d="M17 14.5c2.3 0 4 1.5 4.6 4"/>',
  screen: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M12 16v4M8 20h8"/>',
  laptop: '<rect x="4" y="5" width="16" height="10" rx="1.5"/><path d="M2 19h20"/>',
  hdmi: '<path d="M4 8h16v5l-3 3H7l-3-3z"/><path d="M8 11h8"/>',
  music: '<path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/>',
  wall: '<path d="M4 4v16M20 4v16M12 4v6M12 14v6"/>',
  dot: '<circle cx="12" cy="12" r="4"/>',
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
  micoff: '<path d="M3 3l18 18"/><path d="M9 9v3a3 3 0 0 0 5.1 2.1M15 10V6a3 3 0 0 0-5.7-1.3"/><path d="M19 12a7 7 0 0 1-1.1 3.7M5 12a7 7 0 0 0 11.2 5.6M12 19v3"/>'
};
const svg = (n, s) => '<svg aria-hidden="true" width="' + (s || 26) + '" height="' + (s || 26) + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' + ICONS[n] + "</svg>";
const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

// ---- state: every control the page shows, as the Core reports it -------------------------------
const S = {};                     // control name -> {Value, String, Bool}
let send = () => {};               // set by the connection: send(control, value)

// ---- build the page from the room settings ------------------------------------------------------
$("name").textContent = R.name; $("sub").textContent = R.subtitle || ""; $("help").textContent = R.help || "";
$("t-modes").textContent = W.modes; $("t-src").textContent = W.sources; $("t-vol").textContent = W.volume;
const modeBtns = R.modes.map((m) => {
  const b = el("button", "mode" + (m.idle ? " idle" : "")); b.type = "button";
  b.innerHTML = '<span class="ic">' + svg(m.icon, 28) + "</span>"; b.append(el("b", null, m.label));
  b.addEventListener("click", () => send(m.control, 1)); $("modes").append(b); return b;
});
const srcBtns = R.sources.map((s) => {
  const b = el("button", "src"); b.type = "button";
  b.innerHTML = '<span class="ic">' + svg(s.icon, 24) + "</span>"; b.append(el("span", null, s.label));
  b.addEventListener("click", () => send(s.control, 1)); $("sources").append(b); return b;
});
const extraUi = [];
R.extras.forEach((sec) => {
  const box = el("section", "need-on"), grid = el("div", "grid");
  box.append(el("h2", null, sec.title), grid); $("extras").append(box);
  sec.items.forEach((x) => {
    const b = el("button", "src"); b.type = "button";
    b.innerHTML = '<span class="ic">' + svg(x.icon, 24) + "</span>"; b.append(el("span", null, x.label));
    const st = x.status ? el("small", "dev") : null; if (st) b.append(st);
    if (x.momentary) {          // held down: the call is open while the finger stays on it
      let held = false;         // our own press: released even if the Core's answer hasn't come back yet
      const release = () => { if (held) { held = false; send(x.control, 0); } };
      b.addEventListener("pointerdown", (e) => { held = true; try { b.setPointerCapture(e.pointerId); } catch (_) {} send(x.control, 1); });
      ["pointerup", "pointercancel", "lostpointercapture"].forEach((e) => b.addEventListener(e, release));
      b.addEventListener("contextmenu", (e) => e.preventDefault());       // a long press doesn't open a menu
      window.addEventListener("blur", release); document.addEventListener("visibilitychange", release);
    } else b.addEventListener("click", () => send(x.control, (S[x.control] && S[x.control].Bool) ? 0 : 1));
    grid.append(b); extraUi.push({ x, b, st });
  });
});
$("sec-src").hidden = !R.sources.length; $("sec-vol").hidden = !R.volumes.length; $("mic").hidden = !R.mic;
$("mic").addEventListener("click", () => send("MicMute", (S.MicMute && S.MicMute.Bool) ? 0 : 1));
const volUi = R.volumes.map((v, i) => {
  const box = el("div", "vol"), id = "vol" + i;
  const lab = el("label", null, v.name); lab.htmlFor = id;
  const val = el("div", "val");
  const up = el("button", "step", "+"); up.type = "button"; up.setAttribute("aria-label", W.up + " " + v.name);
  const range = el("input"); range.type = "range"; range.id = id; range.min = v.min; range.max = v.max; range.step = 1;
  const down = el("button", "step", "−"); down.type = "button"; down.setAttribute("aria-label", W.down + " " + v.name);
  const mute = el("button", "mute", W.mute); mute.type = "button";
  up.addEventListener("click", () => send(v.up, 1)); down.addEventListener("click", () => send(v.down, 1));
  range.addEventListener("input", () => { val.textContent = range.value + " dB"; });
  range.addEventListener("change", () => send(v.control, Number(range.value)));
  mute.addEventListener("click", () => send(v.mute, (S[v.mute] && S[v.mute].Bool) ? 0 : 1));
  box.append(lab, val, up, range, down, mute); $("vols").append(box);
  return { v, val, range, mute, up, down };
});

function render() {
  const get = (n) => S[n] || {};
  const idle = R.modes.some((m) => m.idle && get(m.control).Bool);
  const anyMode = R.modes.some((m) => get(m.control).Bool);
  $("app").classList.toggle("off", idle || !anyMode);
  $("mode").textContent = get("Mode").String || "…";
  $("pill").classList.toggle("on", anyMode && !idle);
  R.modes.forEach((m, i) => modeBtns[i].setAttribute("aria-pressed", get(m.control).Bool ? "true" : "false"));
  R.sources.forEach((s, i) => { srcBtns[i].setAttribute("aria-pressed", get(s.control).Bool && !idle ? "true" : "false"); srcBtns[i].disabled = idle; });
  if (R.mic) {
    const muted = !!get("MicMute").Bool;
    $("mic").setAttribute("aria-pressed", muted ? "true" : "false");
    $("mic").innerHTML = svg(muted ? "micoff" : "mic", 32) + "<span></span>";
    $("mic").lastChild.textContent = idle ? W.mic_idle : muted ? W.mic_muted : W.mic_live;
  }
  volUi.forEach((u) => {
    const muted = !!get(u.v.mute).Bool, value = get(u.v.control).Value;
    if (document.activeElement !== u.range && value != null) u.range.value = value;
    u.val.textContent = muted ? W.muted : Math.round(Number(u.range.value)) + " dB";
    u.val.classList.toggle("m", muted);
    u.mute.setAttribute("aria-pressed", muted ? "true" : "false"); u.mute.textContent = muted ? W.muted : W.mute;
    [u.range, u.up, u.down, u.mute].forEach((x) => { x.disabled = idle; });
  });
  extraUi.forEach((u) => {
    u.b.setAttribute("aria-pressed", get(u.x.control).Bool ? "true" : "false");
    if (u.st) u.st.textContent = get(u.x.status).String || "";
  });
  $("status").textContent = get("Status").String || "";
}
function changed(name, c) { S[name] = { Value: c.Value, String: c.String, Bool: c.Value != null ? Number(c.Value) !== 0 : !!c.Bool }; }
function banner(text) { $("banner").textContent = text || ""; $("banner").classList.toggle("show", !!text); }
function tick() { const d = new Date(); $("clock").textContent = d.toLocaleTimeString(R.lang, { hour: "2-digit", minute: "2-digit" }); }
tick(); setInterval(tick, 10000);

// ---- demo: no Core, the page plays the room logic itself ------------------------------------------
function demo() {
  banner(W.demo); setTimeout(() => banner(""), 2500);
  const set = (n, v, s) => changed(n, { Value: v, String: s != null ? s : String(v) });
  let mode = R.idle || R.modes[0].name;
  const apply = (name) => {
    mode = name; const m = R.modes.find((x) => x.name === name);
    R.modes.forEach((x) => set(x.control, x.name === name ? 1 : 0));
    set("Mode", 0, m.label);
    if (R.mic && (m.idle || m.mic_mute != null)) set("MicMute", m.idle || m.mic_mute ? 1 : 0);
    R.volumes.forEach((v) => set(v.mute, m.idle ? 1 : 0));
    set("Status", 0, m.idle ? "" : R.ready);
  };
  R.volumes.forEach((v) => set(v.control, v.default));
  R.sources.forEach((s, i) => set(s.control, i === 0 ? 1 : 0));
  apply(mode);
  const idle = () => R.modes.find((x) => x.name === mode).idle;
  send = (n, v) => {
    const m = R.modes.find((x) => x.control === n);
    if (m) apply(m.name);
    else if (n === "MicMute") { if (idle()) set("Status", 0, R.idle_mic); else set("MicMute", v); }
    else if (R.extras.some((sec) => sec.items.some((x) => x.control === n))) set(n, v);
    else if (!idle()) {
      R.sources.forEach((s) => { if (s.control === n) R.sources.forEach((o) => set(o.control, o === s ? 1 : 0)); });
      R.volumes.forEach((x) => {
        const now = Number(S[x.control].Value), clamp = (y) => Math.max(x.min, Math.min(x.max, y));
        if (n === x.up) set(x.control, clamp(now + x.step)); if (n === x.down) set(x.control, clamp(now - x.step));
        if (n === x.control) set(x.control, clamp(v)); if (n === x.mute) set(x.mute, v);
      });
    }
    render();
  };
  render();
}

// ---- the Core, over QRWC (QRC JSON-RPC on a WebSocket) -------------------------------------------
function connect() {
  const host = Q.get("core") || R.core, key = Q.get("key") || undefined;
  const scheme = Q.get("tls") === "0" ? "ws" : "wss";
  const url = /^wss?:\/\//.test(host) ? host + "/qrc-public-api/v0" : scheme + "://" + host + "/qrc-public-api/v0";
  const names = ["Mode", "Status"].concat(R.modes.map((m) => m.control), R.sources.map((s) => s.control),
    R.mic ? ["MicMute"] : [], ...R.volumes.map((v) => [v.control, v.mute]),
    ...R.extras.map((sec) => sec.items.flatMap((x) => x.status ? [x.control, x.status] : [x.control])));
  let ws, id = 0, pending = {}, timers = [], delay = 1000;
  const rpc = (method, params) => new Promise((ok, ko) => {
    if (!ws || ws.readyState !== 1) return ko(new Error("closed"));
    const n = ++id; pending[n] = { ok, ko };
    ws.send(JSON.stringify({ jsonrpc: "2.0", id: n, method, params, apiKey: key }));
    setTimeout(() => { if (pending[n]) { delete pending[n]; ko(new Error("timeout " + method)); } }, 5000);
  });
  const stop = () => { timers.forEach(clearInterval); timers = []; };
  const fail = (text) => { stop(); $("app").classList.add("offline"); banner(text); setTimeout(open, delay); delay = Math.min(delay * 2, 15000); };
  send = (n, v) => { rpc("Component.Set", { Name: R.component, Controls: [{ Name: n, Value: v }] }).catch(() => {}); };
  function open() {
    banner(W.connecting);
    try { ws = new WebSocket(url); } catch (e) { return fail(W.offline); }
    let started = false;
    ws.onmessage = (ev) => {
      let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.id != null && pending[msg.id]) {
        const p = pending[msg.id]; delete pending[msg.id];
        if (msg.error) p.ko(msg.error); else p.ok(msg.result);
      } else if (msg.method === "EngineStatus" && !started) { started = true; start(); }
    };
    ws.onopen = () => { setTimeout(() => { if (!started) { started = true; start(); } }, 1500); };
    ws.onclose = () => fail(W.offline);
    ws.onerror = () => {};
  }
  async function start() {
    try {
      const group = "web-" + Math.random().toString(36).slice(2, 8);
      await rpc("ChangeGroup.AddComponentControl", { Id: group, Component: { Name: R.component, Controls: names.map((n) => ({ Name: n })) } });
      const first = await rpc("Component.Get", { Name: R.component, Controls: names.map((n) => ({ Name: n })) });
      (first.Controls || []).forEach((c) => changed(c.Name, c));
      render(); delay = 1000; banner(""); $("app").classList.remove("offline");
      timers.push(setInterval(() => rpc("ChangeGroup.Poll", { Id: group }).then((r) => {
        if (r && r.Changes && r.Changes.length) { r.Changes.forEach((c) => changed(c.Name, c)); render(); }
      }).catch(() => {}), 350));
      timers.push(setInterval(() => rpc("NoOp", {}).catch(() => {}), 5000));
    } catch (e) {
      const auth = e && /logon|auth|token|key/i.test(JSON.stringify(e));
      banner(auth ? W.auth : W.offline); try { ws.close(); } catch (x) {}
    }
  }
  open();
}
render();
if (Q.get("demo") === "1" || !(Q.get("core") || R.core)) demo(); else connect();
</script>
</body>
</html>
"""
