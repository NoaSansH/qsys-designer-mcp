"""Wires must connect in Designer, not only be drawn. The expected links come from the spec; the real ones
from Designer's own extraction. Headless: no Designer window is opened."""
import pytest

from qsys_mcp import designs, headless

INSTALLS = headless.installs()
needs_designer = pytest.mark.skipif(not INSTALLS, reason="Q-SYS Designer is not installed")
each_version = pytest.mark.parametrize("inst", INSTALLS, ids=[i.version for i in INSTALLS])

SPEC = {
    "core": {"model": "Core 8 Flex"}, "pages": ["One", "Two"],
    "components": [{"name": n, "class": "gain", "page": p} for n, p in (("A", "One"), ("B", "One"), ("C", "One"), ("D", "Two"))],
    "wires": [["A.out.1", "B.in.1"], ["A.out.1", "C.in.1", "FEED"]],
    "signals": [["B.out.1", "D.in.1", "TO D"]],
}
LINKS = {("A.out.1", "B.in.1"), ("A.out.1", "C.in.1"), ("B.out.1", "D.in.1")}


def compiled(path):
    return {tuple(x) for x in designs.read(str(path))["compiled_links"]}


@needs_designer
@each_version
def test_built_wires_and_signal_names_connect(inst, tmp_path):
    out = tmp_path / "t.qsys"
    built = designs.build(SPEC, str(out), designer_version=inst.version)
    assert built["connections"] == {"drawn": 3, "connected": 3, "not_connected": []}
    assert compiled(out) == LINKS


@needs_designer
@each_version
def test_edited_wires_connect_and_removed_ones_do_not(inst, tmp_path):
    out = tmp_path / "t.qsys"
    designs.build(SPEC, str(out), designer_version=inst.version)
    res = designs.edit(str(out), [{"op": "remove_wire", "from": "A.out.1", "to": "B.in.1"},
                                  {"op": "add_wire", "from": "C.out.1", "to": "B.in.1"}])
    assert res["wires_repaired"] == 0 and not res["connections"]["not_connected"]
    assert compiled(out) == {("A.out.1", "C.in.1"), ("C.out.1", "B.in.1"), ("B.out.1", "D.in.1")}
    designs.edit(str(out), [{"op": "remove_component", "component": "C"}])
    assert compiled(out) == {("B.out.1", "D.in.1")}


def test_check_reports_a_wire_that_is_only_drawn():
    pins = [{"dir": d, "index": 1, "name": d} for d in ("in", "out")]
    design = {"components": [{"name": n, "class": "gain", "pins": pins} for n in "AB"],
              "wires": [["B.in.1", "A.out.1"]], "compiled_links": []}
    assert designs.connections(design)["not_connected"] == ["A.out.1 -> B.in.1"]
    check = designs.check(design, allow_unconnected=["A", "B"])["results"]
    assert [r["pass"] for r in check if r["check"].startswith("every wire")] == [False]
    design["compiled_links"] = [["A.out.1", "B.in.1"]]
    assert designs.connections(design)["not_connected"] == []


@needs_designer
@each_version
def test_remove_inventory_and_snapshot_bank(inst, tmp_path):
    out = tmp_path / "t.qsys"
    spec = {"core": {"model": "Core 8 Flex"},
            "inventory": [{"type": "OnVifCamera", "model": "NC12x80", "name": "Cam"}],
            "components": [{"name": "G", "class": "gain", "script_access": "All"}],
            "snapshot_banks": [{"name": "Modes", "count": 2, "controls": [{"component": "G", "controls": ["gain"]}]}]}
    designs.build(spec, str(out), designer_version=inst.version)
    names = [i["name"] for i in designs.read(str(out)).get("inventory", [])]
    assert "Cam" in names
    designs.edit(str(out), [{"op": "remove_inventory", "item": "Cam"}, {"op": "remove_snapshot_bank", "name": "Modes"}])
    back = designs.read(str(out))
    assert "Cam" not in [i["name"] for i in back.get("inventory", [])]
    assert "Modes" not in [b["name"] for b in back.get("snapshot_banks", [])]


@needs_designer
@each_version
def test_deliver_static_stages_on_a_built_design(inst, tmp_path):
    import asyncio
    from qsys_mcp import delivery
    out = tmp_path / "t.qsys"
    res = asyncio.run(delivery.deliver(None, None, str(out), SPEC, designer_version=inst.version,
                                       allow_unconnected=["A", "B", "C", "D"], in_designer=False))
    assert res["verdict"] == "ok", res["findings"]
    assert res["stages"]["check_design"]["failed"] == 0 and res["stages"]["bindings"] == {"uci_problems": 0, "script_problems": 0}
