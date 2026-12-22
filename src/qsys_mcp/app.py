"""Running designs in the Q-SYS Designer app: open, emulate, stop, answer dialogs, screenshot.

Nothing here edits a design (that's all headless). Menus and dialog buttons are driven through
UI Automation patterns (expand / invoke), so no mouse or keyboard input is injected, and screenshots
are taken from Designer's own window (PrintWindow): both work with Designer behind other windows.
Only opening a page or a UCI from the Design Elements panel needs a click, and so Designer in front.
Designer opens each file in its own process. The tools only ever close the Designers they started
themselves (their process ids are kept in a small file, so a restarted server still knows them): a
Designer the user opened stays as it is, unsaved work included.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import io
import json
import os
import re
import subprocess
import tempfile
import time

from pywinauto import Desktop

from qsys_mcp import headless

TITLE_RE = re.compile(r"^(?P<design>.*?) - Q-SYS Designer \[(?P<version>[^\]]+)\](?P<rest>.*)$")
MAX_SHOT_WIDTH = 1600
DESIGN_MODE = "design (not emulating or connected)"


LAUNCHED_FILE = os.path.join(tempfile.gettempdir(), "qsys-mcp-launched.json")


class AppError(RuntimeError):
    pass


def _start_time(pid: int) -> int | None:
    """When the process started (Windows FILETIME), to tell it from a later process given the same pid."""
    try:
        k32 = ctypes.windll.kernel32
    except AttributeError:
        return None
    h = k32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if not k32.GetProcessTimes(h, *(ctypes.byref(t) for t in times)):
            return None
        return times[0].value
    finally:
        k32.CloseHandle(h)


def _load_launched() -> dict[int, int]:
    """{Designer pid: pid of the MCP server that launched it}. Several servers (one per Claude session) share
    the file; a list from an earlier version has no owner. An entry whose pid now belongs to another process
    (Windows reuses pids) is dropped; an owner whose pid was reused counts as stopped (0)."""
    try:
        with open(LAUNCHED_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, list):
            return {int(p): 0 for p in raw}
        out = {}
        for p, o in raw.items():
            p = int(p)
            if isinstance(o, dict):
                owner = int(o.get("owner", 0))
                now = _start_time(p)
                if o.get("start") and now is not None and now != o["start"]:
                    continue                           # not the Designer that was launched
                owner_now = _start_time(owner) if owner else None
                if owner and o.get("owner_start") and owner_now is not None and owner_now != o["owner_start"]:
                    owner = 0
                out[p] = owner
            else:
                out[p] = int(o)
        return out
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _save_launched(owners: dict[int, int]) -> None:
    try:
        with open(LAUNCHED_FILE, "w", encoding="utf-8") as f:
            json.dump({str(p): {"owner": o, "start": _start_time(p), "owner_start": _start_time(o) if o else None}
                       for p, o in sorted(owners.items())}, f)
    except OSError:
        pass


def _owner_gone(owner: int) -> bool:
    """The server that launched a Designer has stopped: its windows can be taken over (after a restart)."""
    if owner == os.getpid():
        return False
    if owner == 0:
        return True
    try:
        return not _process_alive(owner)
    except Exception:          # can't tell: leave it to its owner
        return False


# ---- windows / processes -------------------------------------------------------------

def _designer_windows() -> list:
    """Top-level Designer main windows (one per running Designer process)."""
    return [w for w in Desktop(backend="uia").windows() if TITLE_RE.match(w.window_text() or "")]


def _title_unsaved(title: str) -> bool:
    m = TITLE_RE.match(title)
    return bool(m) and m["design"].endswith("*")


def _process_alive(pid: int) -> bool:
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not h:
        return k32.GetLastError() == 5           # access denied: it exists, it belongs to someone else
    try:
        return k32.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT: still running
    finally:
        k32.CloseHandle(h)


def _norm(name: str) -> str:
    """'&No', '_Don't Save', 'Don’t save' -> comparable lower-case text."""
    return name.replace("&", "").replace("_", "").replace("’", "'").strip().lower()


def _invoke(el) -> None:
    """Press a button / menu item through UI Automation; fall back to a click only if the
    element (or its parent, for task-dialog command links) has no Invoke pattern."""
    for target in (el, el.parent()):
        try:
            target.iface_invoke.Invoke()
            return
        except Exception:
            continue
    el.click_input()


class Designer:
    def __init__(self) -> None:
        self._win = None
        self._mine_pid: int | None = None     # set while self._win is a window the tools opened
        # the Designers this server launched, or whose launcher has stopped; never another live session's
        self._launched: set[int] = {p for p, o in _load_launched().items() if _owner_gone(o) or o == os.getpid()}

    # ---- whose windows ---------------------------------------------------------------
    def _mine(self, w) -> bool:
        return w.process_id() in self._launched

    def _remember(self, pid: int) -> None:
        live = {w.process_id() for w in _designer_windows()}
        owners = {p: o for p, o in _load_launched().items() if p in live}       # other sessions' entries kept
        owners.update({p: os.getpid() for p in self._launched if p in live})
        owners[pid] = os.getpid()
        self._launched = {p for p in self._launched if p in live} | {pid}
        _save_launched(owners)

    def _forget(self, pids) -> None:
        self._launched -= set(pids)
        owners = _load_launched()
        for p in pids:
            owners.pop(p, None)
        _save_launched(owners)

    # ---- state ---------------------------------------------------------------------
    def instances(self) -> list[dict]:
        out = []
        for w in _designer_windows():
            m = TITLE_RE.match(w.window_text())
            design = m["design"] if m else w.window_text()
            out.append({"pid": w.process_id(), "title": w.window_text(), "design": design.rstrip("*"),
                        "unsaved_changes": design.endswith("*"), "opened_by_tools": self._mine(w)})
        return out

    def window(self):
        w = self._win
        if w is not None:
            try:
                if ctypes.windll.user32.IsWindow(w.handle) and TITLE_RE.match(w.window_text() or ""):
                    return w
            except Exception:
                pass
            if self._mine_pid is not None:
                # the design the tools opened went away under them: never carry on in someone else's window
                self._win = self._mine_pid = None
                raise AppError("The Designer window these tools opened was closed by someone else; "
                               "nothing was done in any other Designer. Open the design again.")
        wins = _designer_windows()
        if not wins:
            raise AppError("Q-SYS Designer is not running. Use open_design to open a file.")
        mine = [w for w in wins if self._mine(w)]
        self._win = (mine or wins)[0]
        self._mine_pid = self._win.process_id() if mine else None
        return self._win

    def status(self) -> dict:
        try:
            win = self.window()
        except AppError as e:
            return {"running": False, "detail": str(e)}
        title = win.window_text()
        m = TITLE_RE.match(title)
        info = {"running": True, "title": title, "design": m["design"].rstrip("*"), "version": m["version"],
                "unsaved_changes": m["design"].endswith("*"), "mode": self._mode(win)}
        others = [i["title"] for i in self.instances() if i["pid"] != win.process_id()]
        if others:
            info["other_designer_instances"] = others
        return info

    @staticmethod
    def _mode(win) -> str:
        texts = [t.window_text() for t in win.descendants(control_type="Text") if t.window_text().startswith("System is")]
        return texts[0] if texts else DESIGN_MODE

    # ---- open / close ----------------------------------------------------------------
    def close_designs(self, discard_changes: bool = False, include_others: bool = False,
                      pids: list[int] | None = None) -> list[str]:
        """Close the Designers these tools started (all of them with include_others; only these pids with
        pids). Refuses, closing nothing, if one has unsaved changes, unless discard_changes. Stops emulation
        first. Returns the windows closed."""
        wins = [w for w in _designer_windows() if (include_others or self._mine(w))
                and (pids is None or w.process_id() in pids)]
        dirty = [w.window_text() for w in wins if _title_unsaved(w.window_text())]
        if dirty and not discard_changes:
            raise AppError("Not closing Designer: unsaved changes in " + "; ".join(dirty) +
                           ". Save them in Designer first, or pass discard_changes=True if they don't matter.")
        closed = [self._close_instance(w, discard_changes) for w in wins]
        self._forget(w.process_id() for w in wins)
        self._win = self._mine_pid = None
        return closed

    def _close_instance(self, w, discard_changes: bool) -> str:
        title, pid = w.window_text(), w.process_id()
        self._win = w
        try:
            if self._mode(w) == "System is emulating":
                self.menu("File->Disconnect")
                time.sleep(2)
        except Exception:
            pass
        w.close()
        deadline = time.time() + 30
        while time.time() < deadline:
            if not _process_alive(pid):
                return title
            # once its main window is gone the process is just shutting down
            if not ctypes.windll.user32.IsWindow(w.handle):
                time.sleep(0.5)
                continue
            self._win = w
            try:
                open_dialogs = self.dialogs()
            except Exception:   # the window went away mid-scan: it's closing
                time.sleep(0.5)
                continue
            for dlg in open_dialogs:
                if self.is_license_notice(dlg):
                    self.press("OK")
                    w.close()       # the close request was swallowed while the notice was up
                    continue
                choices = {_norm(b): b for b in dlg["buttons"]}
                no = choices.get("don't save") or choices.get("no")
                if no and discard_changes:
                    self.press(no)
                elif no and "cancel" in choices:
                    self.press(choices["cancel"])
                    raise AppError(f"Designer asked to save {title!r}; cancelled the close. Dialog: {dlg}")
                else:
                    raise AppError(f"Unexpected dialog while closing {title!r} (left open): {dlg}")
            time.sleep(0.5)
        raise AppError(f"Designer ({title!r}, pid {pid}) did not close within 30 s")

    def open_design(self, path: str, discard_changes: bool = False, timeout: float = 180) -> dict:
        """Close the Designers these tools started, then start the matching Designer version on `path`.
        A Designer the user opened is left alone; if it is emulating (the emulator port is taken), this stops."""
        p = os.path.abspath(path)
        if not os.path.isfile(p) or not p.lower().endswith(".qsys"):
            raise AppError(f"No .qsys file at {p}")
        inst = headless.pick(for_file=p)
        busy = [w.window_text() for w in _designer_windows() if not self._mine(w) and self._mode(w) != DESIGN_MODE]
        if busy:
            raise AppError("A Designer the user opened is emulating or connected: " + "; ".join(busy) +
                           ". Ask them to stop it (or close it) first; it is not closed for them.")
        closed = self.close_designs(discard_changes)
        before = {w.process_id() for w in _designer_windows()}
        subprocess.Popen([str(inst.exe), p], close_fds=True)
        want = os.path.splitext(os.path.basename(p))[0]
        deadline = time.time() + timeout
        while time.time() < deadline:
            for w in _designer_windows():
                m = TITLE_RE.match(w.window_text())
                if m and m["design"].rstrip("*") == want and w.process_id() not in before:
                    self._remember(w.process_id())
                    self._win, self._mine_pid = w, w.process_id()
                    time.sleep(2)  # let the schematic finish loading
                    return {"opened": p, "designer": inst.version, "closed": closed, "dialogs": self.dialogs(),
                            "title": w.window_text(), "pid": w.process_id()}
            time.sleep(1)
        raise AppError(f"Designer did not show {want!r} within {timeout:.0f} s")

    # ---- menus and dialogs -------------------------------------------------------------
    def _popups(self) -> list:
        main = self.window()
        return [main] + [w for w in Desktop(backend="uia").windows(process=main.process_id()) if w.handle != main.handle]

    def menu(self, path: str) -> None:
        """Run a main-menu command such as 'File->Emulate' (expand/invoke, no clicks)."""
        parts = [p.strip() for p in path.split("->")]
        win = self.window()
        bar = next((e for e in win.descendants(control_type="Menu") if e.element_info.automation_id == "mainMenu"), win)
        item = None
        for i, part in enumerate(parts):
            scopes = [bar] if i == 0 else self._popups()
            item = next((mi for s in scopes for mi in s.descendants(control_type="MenuItem")
                         if _norm(mi.window_text()) == _norm(part)), None)
            if item is None:
                raise AppError(f"Menu item {part!r} not found in {path!r}")
            if i < len(parts) - 1:
                item.iface_expand_collapse.Expand()
                time.sleep(0.4)
        _invoke(item)
        time.sleep(0.5)

    def _modal_windows(self):
        main = self.window()
        for w in self._popups():
            scope = [d for d in w.children() if d.element_info.control_type == "Window"] if w.handle == main.handle else [w]
            for dlg in scope:
                try:
                    if dlg.iface_window.CurrentIsModal:
                        yield dlg
                except Exception:
                    pass

    @staticmethod
    def _choices(dlg) -> list[tuple[str, object]]:
        # task dialogs (e.g. the save prompt) show their choices as command links: Text elements
        # labelled with an access-key underscore ("_Don't Save"), not named Buttons
        out = [(b.window_text().strip(), b) for b in dlg.descendants(control_type="Button") if b.window_text().strip()]
        out += [(t.window_text()[1:].strip(), t) for t in dlg.descendants(control_type="Text")
                if t.window_text().startswith("_") and len(t.window_text()) > 1]
        return out

    def dialogs(self) -> list[dict]:
        out = []
        for dlg in self._modal_windows():
            texts = [t.window_text() for t in dlg.descendants(control_type="Text")
                     if t.window_text() and not t.window_text().startswith("_")]
            out.append({"title": dlg.window_text(), "text": texts, "buttons": [n for n, _ in self._choices(dlg)]})
        return out

    @staticmethod
    def is_license_notice(dlg: dict) -> bool:
        """'Design License Requirements Have Changed': an OK-only notice that's always safe to acknowledge."""
        return dlg["buttons"] == ["OK"] and any("License Requirements" in t for t in dlg["text"])

    def ack_license_notices(self) -> list[str]:
        notices = []
        for dlg in self.dialogs():
            if self.is_license_notice(dlg):
                notices.append(" ".join(t.strip() for t in dlg["text"] if t.strip() and t.strip() != "OK"))
                self.press("OK")
        return notices

    def press(self, button: str) -> None:
        want = _norm(button)
        for dlg in self._modal_windows():
            for name, el in self._choices(dlg):
                if _norm(name) == want:
                    _invoke(el)
                    time.sleep(0.5)
                    return
        raise AppError(f"No open dialog has a {button!r} button; dialogs: {self.dialogs()}")

    # ---- emulation ----------------------------------------------------------------------
    def menu_when_ready(self, path: str, tries: int = 5) -> None:
        """menu(), retried: right after a design opens, its File menu isn't populated yet."""
        for attempt in range(tries):
            try:
                return self.menu(path)
            except AppError as e:
                if attempt == tries - 1 or "not found" not in str(e):
                    raise
                time.sleep(2)

    def emulate(self) -> dict:
        self.menu_when_ready("File->Emulate")
        time.sleep(2)
        return {"mode": self._mode(self.window()), "dialogs": self.dialogs()}

    def send_to_core(self, seconds: float = 30) -> dict:
        """File > Save to Core & Run on the open design. Designer may then ask which Core, for a login (the
        user's to type) or to confirm replacing the running design: those dialogs are returned, not answered."""
        self.menu_when_ready("File->Save to Core & Run")
        return self._watch_connection(seconds)

    def load_from_core(self, seconds: float = 30) -> dict:
        """File > Load from Core & Connect: the design running on a Core, with its snapshots, opened live."""
        self.menu("File->Load from Core & Connect")
        return self._watch_connection(seconds)

    def _watch_connection(self, seconds: float) -> dict:
        """Wait while Designer only shows its progress ("Core Status": discovering, compiling, sending);
        stop at any other dialog or once connected. A Core still not found at the end is given up on
        (this Cancel only stops the request made here)."""
        deadline = time.time() + seconds
        mode, dialogs = "", []
        while time.time() < deadline:
            time.sleep(1)
            dialogs = self.dialogs()
            mode = self._mode(self.window())
            if mode.startswith("System is") and "mulat" not in mode:
                break
            if dialogs and not all(d.get("title") == "Core Status" for d in dialogs):
                break
        out = {"mode": mode, "dialogs": dialogs, "title": self.window().window_text()}
        progress = " ".join(t for d in dialogs if d.get("title") == "Core Status" for t in d.get("text", []))
        if "Discovering Core" in progress:
            self.press("Cancel")
            out["dialogs"] = self.dialogs()
            out["gave_up"] = (f"No Core answered within {seconds:.0f} s ({progress.strip()}). Designer looks for the "
                              "Core by the name in the design: it must be the real Core's name, on a network this PC reaches.")
        return out

    def stop(self) -> dict:
        self.menu("File->Disconnect")
        time.sleep(1.5)
        return {"mode": self._mode(self.window()), "dialogs": self.dialogs()}

    # ---- Check Design ---------------------------------------------------------------------
    def check_design(self) -> dict:
        """File > Check Design... and what its dialogs say. Problems are the lines that mention an
        error or a warning; the resources report (DSP, network streams, licences) comes back as is."""
        self.menu_when_ready("File->Check Design...")
        dialogs, deadline = [], time.time() + 60
        while time.time() < deadline:
            time.sleep(1)
            dialogs = self.dialogs()
            if dialogs and not any(d["title"] == "Core Status" for d in dialogs):
                break
        out = {"dialogs": dialogs, "errors": [], "warnings": [], "licenses": []}
        for d in dialogs:
            # drop the dialog's icon glyph (a lone non-ASCII character)
            texts = [t.strip() for t in d["text"] if t.strip() and (t.strip().isascii() or len(t.strip()) > 1)]
            # an error or warning heading is followed by its explanation, up to the resources report
            kind = None
            for t in texts:
                low = t.lower()
                if t.startswith("Signal Processing and Network Usage"):
                    kind = None
                elif "error" in low and "0 error" not in low and len(t) < 60:
                    kind = "errors"
                    out[kind].append(t)
                elif "warning" in low and "0 warning" not in low and len(t) < 60:
                    kind = "warnings"
                    out[kind].append(t)
                elif kind:
                    out[kind][-1] += ": " + t if not out[kind][-1].endswith(t) else ""
            if "Quantity or Type" in texts:   # rows of (licence, required by design, quantity or type)
                rows = []
                for t in texts[texts.index("Quantity or Type") + 1:]:
                    if t.startswith("Q-SYS Reflect") or t.startswith("If monitored") or t == "OK":
                        break
                    if t.startswith("*"):   # "* Multiple licenses fulfill requirement."
                        out.setdefault("license_notes", []).append(t)
                        continue
                    rows.append(t)
                out["licenses"] = [{"license": rows[i], "required": rows[i + 1], "quantity": rows[i + 2]}
                                   for i in range(0, len(rows) - 2, 3)]
        for d in dialogs:
            for b in ("OK", "Close"):
                if b in d["buttons"]:
                    self.press(b)
                    break
        out["passed"] = not out["errors"]
        return out

    # ---- views -----------------------------------------------------------------------------
    def _ensure_front(self) -> None:
        """Clicks and screenshots act on whatever is on screen: refuse unless Designer is the window
        in front, so nothing lands in (or captures) another application the user is working in."""
        win = self.window()
        if win.is_minimized():
            win.restore()
        try:
            win.set_focus()
        except Exception:
            pass
        time.sleep(0.3)
        front = ctypes.windll.user32.GetForegroundWindow()
        if front != win.handle:
            buf = ctypes.create_unicode_buffer(256)
            ctypes.windll.user32.GetWindowTextW(front, buf, 256)
            raise AppError(f"Designer is not the window in front ({buf.value or 'another window'} is); "
                           "nothing was clicked or captured. Bring Designer to the front, then try again.")

    def _click_text(self, text: str, double: bool = False, within=None) -> None:
        """Designer's Design Elements panels have no UI Automation patterns, so these few views are
        opened with a mouse click on their label (the only place this module clicks), and only while
        Designer is the window in front."""
        scope = within or self.window()
        hits = [e for e in scope.descendants() if e.window_text() == text and e.is_visible()]
        if not hits:
            raise AppError(f"Nothing labelled {text!r} is visible in Designer")
        self._ensure_front()
        el = hits[-1]
        el.double_click_input() if double else el.click_input()
        time.sleep(1.2)

    def _open_from_panel(self, header: str, item: str) -> None:
        """Expand a Design Elements section, then open one of its items. A click on the header can be
        lost while Designer redraws, so it's retried until the item shows."""
        win = self.window()

        def tab_open() -> bool:
            # the opened page gets a tab (a UCI's reads "UCI name: page"); the tabs have no selection pattern
            return any((t.window_text() or "").startswith(item) for t in win.descendants(control_type="TabItem"))

        for _ in range(3):
            self._click_text(header)
            deadline = time.time() + 5
            while time.time() < deadline:
                if any(e.window_text() == item and e.is_visible() for e in win.descendants(control_type="Text")):
                    self._click_text(item, double=True)
                    opened = time.time() + 10   # a UCI's editor takes a few seconds to open
                    while time.time() < opened:
                        if tab_open():
                            time.sleep(1)
                            return
                        time.sleep(0.5)
                    break
                time.sleep(0.5)
        raise AppError(f"Could not open {item!r} from {header!r}")

    PANELS = ("Design Elements", "Properties", "Schematic Elements", "Inventory", "Inspector")

    def _open_tabs(self) -> list[str]:
        """Titles of the open schematic pages and UCIs (the docked panels' tabs left out)."""
        return [t.window_text() for t in self.window().descendants(control_type="TabItem")
                if t.window_text() not in self.PANELS]

    def show_view(self, kind: str, name: str, page: str | None = None, fit: bool = True) -> dict:
        """Show a schematic page (kind 'schematic', name = page title) or a UCI (kind 'uci', name =
        UCI name, optional page), fitted to the window. A page that is the only one open is shown as it
        is; any other view is opened from the Design Elements panel, which takes a click (Designer in front)."""
        tabs = self._open_tabs()
        if kind == "schematic" and tabs == [name]:
            pass
        elif kind == "schematic":
            self.window().set_focus()
            self._open_from_panel("Schematic Pages", name)
        elif kind == "uci":
            self.window().set_focus()
            self._open_from_panel("User Control Interfaces", name)
            if page:
                self._click_text(page)
        else:
            raise AppError("kind must be 'schematic' or 'uci'")
        if fit:
            try:
                self.menu("View->Fit To Screen")
            except AppError:
                pass
            time.sleep(1)
        return {"shown": kind, "name": name, "page": page, "title": self.window().window_text()}

    # ---- screenshot ------------------------------------------------------------------------
    @staticmethod
    def _print_window(hwnd: int, width: int, height: int):
        """The window's own content, drawn by Windows into a bitmap, whatever covers it on screen."""
        from PIL import Image
        u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
        hdc = u32.GetWindowDC(hwnd)
        mdc = g32.CreateCompatibleDC(hdc)
        bmp = g32.CreateCompatibleBitmap(hdc, width, height)
        g32.SelectObject(mdc, bmp)
        try:
            if not u32.PrintWindow(hwnd, mdc, 2):          # PW_RENDERFULLCONTENT
                return None

            class BIH(ctypes.Structure):
                _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                            ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                            ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                            ("biClrImportant", wt.DWORD)]

            bi = BIH(ctypes.sizeof(BIH), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
            buf = ctypes.create_string_buffer(width * height * 4)
            if not g32.GetDIBits(mdc, bmp, 0, height, buf, ctypes.byref(bi), 0):
                return None
            img = Image.frombytes("RGB", (width, height), buf.raw, "raw", "BGRX", 0, 1)   # a copy: buf is freed on return
            return img if img.getbbox() else None            # all black: nothing was drawn
        finally:
            g32.DeleteObject(bmp)
            g32.DeleteDC(mdc)
            u32.ReleaseDC(hwnd, hdc)

    def screenshot(self) -> bytes:
        """PNG of the Designer window. It's drawn from the window itself, so Designer can stay behind
        other windows; a minimized Designer is restored behind them. If Windows can't draw it that way,
        the screen is grabbed instead, and only with Designer in front."""
        from PIL import Image
        win = self.window()
        u32 = ctypes.windll.user32
        if win.is_minimized():
            u32.ShowWindow(win.handle, 4)                      # SW_SHOWNOACTIVATE
            u32.SetWindowPos(win.handle, 1, 0, 0, 0, 0, 0x13)  # HWND_BOTTOM, NOSIZE | NOMOVE | NOACTIVATE
            time.sleep(1)
        r = win.rectangle()
        img = self._print_window(win.handle, r.width(), r.height())
        if img is None:
            import mss
            self._ensure_front()   # the grab is of the screen: never capture another application
            with mss.mss() as sct:
                raw = sct.grab({"left": r.left, "top": r.top, "width": r.width(), "height": r.height()})
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        if img.width > MAX_SHOT_WIDTH:
            img = img.resize((MAX_SHOT_WIDTH, round(img.height * MAX_SHOT_WIDTH / img.width)), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
