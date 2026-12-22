"""A users' touch panel (UCI) for a room logic (roomlogic), with themes, screen formats and a layout grid,
and `lint`, which checks any UCI for what makes a panel hard to use.

The panel binds only to the room logic's controls (Mode_*, Volume_*, MicMute, Source_*...), so the logic is
the one place where behaviour lives and the panel is only its face.
"""

from __future__ import annotations

from qsys_mcp import roomlogic

THEMES = {
    "sombre": {"bg": "#FF15171B", "card": "#FF1F2228", "stroke": "#FF2C3038", "text": "#FFFFFFFF", "dim": "#FFA2A8B0",
               "accent": "#FF1E6FD9", "off": "#FF3A3F47", "danger": "#FFD32F2F", "ok": "#FF2E7D32", "fader": "#FFD6D9DE",
               "on_text": "#FFFFFFFF"},
    "clair": {"bg": "#FFF3F4F6", "card": "#FFFFFFFF", "stroke": "#FFDADDE2", "text": "#FF1B1D21", "dim": "#FF5F6670",
              "accent": "#FF1565C0", "off": "#FF6B7280", "danger": "#FFC62828", "ok": "#FF2E7D32", "fader": "#FF5F6670",
              "on_text": "#FFFFFFFF"},
    "marine": {"bg": "#FF0B1E33", "card": "#FF12304F", "stroke": "#FF1D4670", "text": "#FFFFFFFF", "dim": "#FF9FB7CF",
               "accent": "#FF0072B5", "off": "#FF1B3B5C", "danger": "#FFD32F2F", "ok": "#FF00796B", "fader": "#FFCFE3F5",
               "on_text": "#FFFFFFFF"},
}
FORMATS = {"1280x800": (1280, 800), "1920x1200": (1920, 1200), "1920x1080": (1920, 1080), "1280x720": (1280, 720),
           "1024x600": (1024, 600), "800x480": (800, 480), "800x1280": (800, 1280)}
WORDS = {"fr": {"modes": "MODES", "volume": "VOLUME", "mic": "MICROS COUPÉS", "mic_on": "Micros", "sources": "SOURCES",
                "mute": "MUET", "home": "Accueil", "audio": "Audio",
                "walls": "CLOISONS", "switches": "COMMANDES", "devices": "ÉQUIPEMENTS", "more": "Commandes",
                "follow": "Suivi caméra"},
         "en": {"modes": "MODES", "volume": "VOLUME", "mic": "MICS MUTED", "mic_on": "Mics", "sources": "SOURCES",
                "mute": "MUTE", "home": "Home", "audio": "Audio",
                "walls": "WALLS", "switches": "CONTROLS", "devices": "EQUIPMENT", "more": "Controls",
                "follow": "Camera follow"}}
MIN_TOUCH = 56            # px at 800 px of height: smaller buttons are hard to hit


def _size(fmt) -> tuple[int, int]:
    if isinstance(fmt, (list, tuple)):
        return int(fmt[0]), int(fmt[1])
    if fmt in FORMATS:
        return FORMATS[fmt]
    try:
        w, h = str(fmt).lower().split("x")
        return int(w), int(h)
    except ValueError:
        raise ValueError(f"format must be one of {', '.join(FORMATS)} or WIDTHxHEIGHT, not {fmt!r}") from None


def build(cfg: dict, component: str = "ROOM_CONTROL", name: str | None = None, theme: str = "sombre",
          fmt="1280x800", lang: str | None = None, logo: str | None = None) -> dict:
    """UCI spec for spec.ucis: Home with the modes, the mic mute, the first volumes and the sources; an
    Audio page when there are more volumes than fit."""
    if theme not in THEMES:
        raise ValueError(f"theme must be one of {', '.join(THEMES)}")
    t, w = THEMES[theme], WORDS.get(lang or cfg.get("lang", "fr"), WORDS["fr"])
    W, H = _size(fmt)
    k = min(W, H) / 800                        # sizes scale with the short side of the screen
    m, gap = round(32 * k), round(20 * k)
    s = roomlogic.settings(cfg)
    els: list[dict] = []

    def card(x, y, cw, ch, title):
        els.append({"type": "group_box", "x": x, "y": y, "w": cw, "h": ch, "fill": t["card"], "stroke": t["stroke"],
                    "stroke_width": 1, "corner_radius": round(14 * k)})
        els.append({"type": "text", "text": title, "x": x + gap, "y": y + round(12 * k), "w": cw - 2 * gap, "h": round(26 * k),
                    "color": t["dim"], "font_size": round(15 * k), "align": "Left"})

    def button(control, x, y, bw, bh, label=None, color=None, size=22):
        e = {"type": "control", "component": component, "control": control, "x": x, "y": y, "w": bw, "h": bh,
             "style": "Button", "color": color or t["accent"], "off_color": t["off"], "text_color": t["on_text"],
             "font_size": round(size * k), "corner_radius": round(12 * k)}
        if label:
            e["label"] = label
        els.append(e)

    # title bar: room name, current mode (under the name on a portrait screen), link to the other page
    portrait = W < H
    on_home = s["volumes"][:2] if not portrait else []              # portrait: volumes get their own page
    n_links = (len(s["volumes"]) > len(on_home)) + bool(s.get("switches") or s.get("partitions") or s.get("devices") or s.get("camera_follow"))
    links_w = (round(150 * k) * n_links + gap) if n_links else 0
    row = round(44 * k)
    name_w = (W - 2 * m - links_w) if portrait else W // 2 - m
    els.append({"type": "text", "text": s["name"], "x": m, "y": m, "w": name_w, "h": row, "color": t["text"],
                "font_size": round(30 * k), "align": "Left"})
    mx, my = (m, m + row + round(8 * k)) if portrait else (W // 2, m)
    els.append({"type": "control", "component": component, "control": "Mode", "x": mx, "y": my,
                "w": (W - 2 * m) if portrait else W - m - links_w - W // 2, "h": row, "style": "Text", "color": t["card"],
                "text_color": t["accent"], "font_size": round(22 * k)})
    top = my + row + round(16 * k)
    bottom = H - m - round(40 * k)
    els.append({"type": "control", "component": component, "control": "Status", "x": m, "y": bottom + round(8 * k),
                "w": W - 2 * m, "h": round(32 * k), "style": "Text", "color": t["bg"], "text_color": t["dim"],
                "font_size": round(16 * k)})

    vols = s["volumes"]
    right_w = (round(170 * k) * len(on_home) + gap * (len(on_home) + 1)) if on_home else 0
    left_w = W - 2 * m - (right_w + gap if right_w else 0)

    # modes
    n = len(s["modes"])
    # room left on the screen (a portrait screen has lots) goes to the cards: modes, sources, mic (55/30/15)
    need = round(190 * k) + (round(150 * k) + gap if s.get("sources") else 0) + (round(110 * k) + gap if s.get("mic_mute") else 0)
    extra = max(0, bottom - gap - top - need)
    weights = {"modes": 0.55, "sources": 0.3 if s.get("sources") else 0, "mic": 0.15 if s.get("mic_mute") else 0}
    share = {k: v / sum(weights.values()) for k, v in weights.items()}
    mh = round(190 * k + extra * share['modes']) if s.get("sources") or s.get("mic_mute") else bottom - top
    card(m, top, left_w, mh, w["modes"])
    inner = left_w - 2 * gap
    bw = (inner - gap * (n - 1)) // n
    for i, mode in enumerate(s["modes"]):
        idle = mode["name"] == s.get("idle_mode")
        button(mode["button"], m + gap + i * (bw + gap), top + round(48 * k), bw, mh - round(68 * k), mode["label"],
               t["danger"] if idle else t["accent"], 24)
    y = top + mh + gap

    # sources, then the mic mute
    if s.get("sources"):
        ch = s["sources"]["choices"]
        sh = round(150 * k + extra * share['sources'])
        card(m, y, left_w, sh, w["sources"])
        bw = (inner - gap * (len(ch) - 1)) // len(ch)
        for i, c in enumerate(ch, 1):
            button(f"Source_{i}", m + gap + (i - 1) * (bw + gap), y + round(46 * k), bw, sh - round(62 * k), c["label"], t["ok"], 20)
        y += sh + gap
    if s.get("mic_mute"):
        button("MicMute", m, y, left_w, max(round(90 * k), min(bottom - gap - y, round(110 * k + extra * share['mic']))), w["mic"], t["danger"], 24)

    # volumes on the right
    x = m + left_w + gap
    if on_home:
        card(x, top, right_w, bottom - gap - top, w["volume"])
        _volumes(els, on_home, x + gap, top + round(48 * k), bottom - gap - round(16 * k), k, gap, t, component, w)

    pages = [{"name": w["home"], "color": t["bg"], "elements": els}]
    if len(vols) > len(on_home):
        audio: list[dict] = []
        per = max(1, (W - 2 * m) // (round(170 * k) + gap))
        for row in range(0, len(vols), per):
            chunk = vols[row:row + per]
            audio.append({"type": "group_box", "x": m, "y": top, "w": W - 2 * m, "h": bottom - gap - top, "fill": t["card"],
                          "stroke": t["stroke"], "stroke_width": 1, "corner_radius": round(14 * k)})
            _volumes(audio, chunk, m + gap, top + round(24 * k), bottom - gap - round(16 * k), k, gap, t, component, w)
            break                                  # one row: more volumes than that belong on a mixer page
        pages.append({"name": w["audio"], "color": t["bg"], "elements": audio})
    sections = [(w["walls"], [(x["button"], x["name"]) for x in (s.get("partitions") or {}).get("walls", [])], None),
                (w["switches"], [(x["button"], x["name"]) for x in s.get("switches", [])]
                 + ([(s["camera_follow"]["button"], w["follow"])] if s.get("camera_follow") else []), None),
                (w["devices"], [(x["power"], x["name"]) for x in s.get("devices", [])], [x["status"] for x in s.get("devices", [])])]
    sections = [x for x in sections if x[1]]
    if sections:
        more: list[dict] = []
        y, ch = top, (bottom - gap - top - gap * (len(sections) - 1)) // len(sections)
        for title, buttons, statuses in sections:
            more.append({"type": "group_box", "x": m, "y": y, "w": W - 2 * m, "h": ch, "fill": t["card"], "stroke": t["stroke"],
                         "stroke_width": 1, "corner_radius": round(14 * k)})
            more.append({"type": "text", "text": title, "x": m + gap, "y": y + round(12 * k), "w": W - 2 * m - 2 * gap,
                         "h": round(26 * k), "color": t["dim"], "font_size": round(15 * k), "align": "Left"})
            per = min(len(buttons), 4)
            bw = (W - 2 * m - 2 * gap - gap * (per - 1)) // per
            rows = -(-len(buttons) // per)
            st_h = round(28 * k) if statuses else 0
            bh = max(round(MIN_TOUCH * k), (ch - round(60 * k) - (rows - 1) * gap) // rows - st_h)
            for i, (control, label) in enumerate(buttons):
                bx, by = m + gap + (i % per) * (bw + gap), y + round(46 * k) + (i // per) * (bh + st_h + gap)
                more.append({"type": "control", "component": component, "control": control, "x": bx, "y": by, "w": bw,
                             "h": bh, "style": "Button", "color": t["ok"], "off_color": t["off"], "text_color": t["on_text"],
                             "font_size": round(20 * k), "corner_radius": round(12 * k), "label": label})
                if statuses:
                    more.append({"type": "control", "component": component, "control": statuses[i], "x": bx, "y": by + bh + 2,
                                 "w": bw, "h": st_h - 2, "style": "Text", "color": t["card"], "text_color": t["dim"],
                                 "font_size": round(13 * k)})
            y += ch + gap
        pages.append({"name": w["more"], "color": t["bg"], "elements": more})
    if logo:
        pages[0]["elements"].append({"type": "image", "file": logo, "x": W - m - round(160 * k), "y": bottom + round(4 * k),
                                     "w": round(160 * k), "h": round(36 * k)})
    uci = {"name": name or s["name"], "width": W, "height": H, "pages": pages}
    if len(pages) > 1:          # a link to the other page, top right
        for p in pages:
            others = [q for q in pages if q is not p]
            for j, q in enumerate(others):
                p["elements"].append({"type": "page_link", "page": q["name"], "text": q["name"],
                                      "x": W - m - (j + 1) * round(150 * k), "y": m, "w": round(140 * k), "h": round(44 * k),
                                      "font_size": round(18 * k), "color": t["accent"]})
    return uci


def _volumes(els, vols, x, y, bottom, k, gap, t, component, w):
    col = round(170 * k)
    for i, v in enumerate(vols):
        cx = x + i * (col + gap)
        els.append({"type": "text", "text": v["name"], "x": cx, "y": y, "w": col, "h": round(28 * k), "color": t["text"],
                    "font_size": round(18 * k), "align": "Center"})
        bh = round(64 * k)
        els.append({"type": "control", "component": component, "control": f"VolumeUp_{v['suffix']}", "x": cx, "y": y + round(36 * k),
                    "w": col, "h": bh, "style": "Button", "label": "+", "color": t["accent"], "off_color": t["off"],
                    "text_color": t["on_text"], "font_size": round(30 * k), "corner_radius": round(12 * k)})
        fy = y + round(36 * k) + bh + gap
        mute_h = round(64 * k)
        down_y = bottom - mute_h - gap - bh
        els.append({"type": "control", "component": component, "control": f"Volume_{v['suffix']}", "x": cx + col // 2 - round(40 * k),
                    "y": fy, "w": round(80 * k), "h": max(round(80 * k), down_y - gap - fy), "style": "Fader", "color": t["fader"]})
        els.append({"type": "control", "component": component, "control": f"VolumeDown_{v['suffix']}", "x": cx, "y": down_y,
                    "w": col, "h": bh, "style": "Button", "label": "−", "color": t["accent"], "off_color": t["off"],
                    "text_color": t["on_text"], "font_size": round(30 * k), "corner_radius": round(12 * k)})
        els.append({"type": "control", "component": component, "control": f"Mute_{v['suffix']}", "x": cx, "y": bottom - mute_h,
                    "w": col, "h": mute_h, "style": "Button", "label": w["mute"], "color": t["danger"], "off_color": t["off"],
                    "text_color": t["on_text"], "font_size": round(18 * k), "corner_radius": round(12 * k)})


# ---- lint ---------------------------------------------------------------------------------------

def _rgb(color: str | None):
    if not color or not color.startswith("#") or len(color) not in (7, 9):
        return None
    h = color[-6:]
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def contrast(a: str, b: str) -> float | None:
    """WCAG contrast ratio of two #AARRGGBB colours (alpha ignored)."""
    ra, rb = _rgb(a), _rgb(b)
    if not ra or not rb:
        return None

    def lum(c):
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    la, lb = sorted((lum(ra), lum(rb)), reverse=True)
    return round((la + 0.05) / (lb + 0.05), 2)


def _norm(e: dict) -> dict:
    """A read-back element in spec form (type names differ)."""
    t = e.get("type", "control")
    t = {"ControlStyle": "control", "TextBlock": "text", "GroupBox": "group_box", "Header": "header",
         "Image": "image"}.get(t, t)
    out = {**e, "type": t}
    if t == "text" and "text" not in out and "label" in out:
        out["text"] = out["label"]
    return out


def lint(uci: dict) -> list[dict]:
    """What makes a panel hard to use: controls overlapping, elements off the screen, buttons too small to
    touch, text hard to read against the page, buttons without a label. Works on a spec UCI or a read-back one."""
    out = []
    W, H = uci.get("width") or 1280, uci.get("height") or 800
    min_touch = round(MIN_TOUCH * min(W, H) / 800 * 0.8)
    for p in uci.get("pages", []):
        bg = p.get("color", "#FF000000")
        where = f"UCI {uci.get('name')}/{p.get('name')}"
        els = [_norm(e) for e in p.get("elements", [])]
        ctl = [e for e in els if e["type"] == "control" and all(k in e for k in ("x", "y", "w", "h"))]
        for e in els:
            if not all(k in e for k in ("x", "y", "w", "h")):
                continue
            ident = e.get("control") or e.get("text") or e["type"]
            if e["x"] < 0 or e["y"] < 0 or e["x"] + e["w"] > W or e["y"] + e["h"] > H:
                out.append({"severity": "warning", "where": where, "what": f"{ident} goes off the screen ({W}x{H})"})
            if e["type"] == "control" and e.get("style", "Button") == "Button" and min(e["w"], e["h"]) < min_touch:
                out.append({"severity": "warning", "where": where,
                            "what": f"{ident}: {e['w']}x{e['h']} px, small for a finger (at least {min_touch} px)"})
            text = e.get("label") or (e.get("text") if e["type"] in ("text", "page_link") else None)
            if text and e.get("font_size") and len(text) * e["font_size"] * 0.62 > e["w"] - 8:
                out.append({"severity": "warning", "where": where,
                            "what": f"{ident}: {text!r} may not fit in {e['w']} px at font size {e['font_size']}"})
            if e["type"] == "text" and e.get("color"):
                c = contrast(e["color"], bg)
                if c is not None and c < 4.5:
                    out.append({"severity": "warning", "where": where, "what": f"text {ident!r} hard to read (contrast {c}, aim for 4.5)"})
            if e["type"] == "control" and e.get("style") == "Button" and e.get("text_color"):
                for state, key in (("on", "color"), ("off", "off_color")):
                    c = contrast(e["text_color"], e.get(key))
                    if c is not None and c < 3:
                        out.append({"severity": "warning", "where": where,
                                    "what": f"{ident}: label hard to read on the button {state} (contrast {c})"})
        for i, a in enumerate(ctl):
            for b in ctl[i + 1:]:
                if a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]:
                    out.append({"severity": "warning", "where": where,
                                "what": f"{a.get('control')} and {b.get('control')} overlap"})
    return out
