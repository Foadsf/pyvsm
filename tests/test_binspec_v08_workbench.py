"""End-to-end tests for Wave 6 engineering workbench features informed by binspec v0.8.0:
grouped BOM (CSV/HTML/Markdown), semantic schematic diff, 2D CAD DXF R12 export, ERC report export,
.ptn pattern script round-trip, real ngspice Transfer Function (.tf: Gain/Rin/Rout),
Conformance Pass/Fail tolerance envelopes, Debugger conditional watchpoints & HEX/BIN/TXT memory export,
Virtual Terminal Local Echo & Pause, and persistent Project Engineering Notes."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from pyvsm.engine import best_engine, check_conformance, run_transfer_function
from pyvsm.model import ComponentKind as K
from pyvsm.model.demos import voltage_divider
from pyvsm.model.engineering_tools import (
    diff_circuits,
    export_bom_csv,
    export_bom_html,
    export_bom_markdown,
    export_circuit_dxf,
    format_circuit_diff,
    format_erc_report,
    format_pattern_script,
    generate_bom,
    parse_pattern_script,
)
from pyvsm.netlist import NetlistCompiler
from pyvsm.ui.debugger_dock import DebuggerDock, parse_intel_hex
from pyvsm.ui.dialogs import BomExplorerDialog, CircuitDiffDialog, ProjectNotesDialog
from pyvsm.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_bom_diff_dxf_erc_and_pattern_script(tmp_path):
    c1 = voltage_divider()
    rows = generate_bom(c1)
    res_row = next(r for r in rows if r.kind == "RESISTOR")
    assert res_row.qty == 2 and res_row.refs == ("R1", "R2")

    csv_p = export_bom_csv(c1, tmp_path / "bom.csv")
    html_p = export_bom_html(c1, tmp_path / "bom.html", "Divider")
    md_txt = export_bom_markdown(c1, "Divider")
    assert "R1, R2" in csv_p.read_text(encoding="utf-8")
    assert "<table>" in html_p.read_text(encoding="utf-8") and "R1, R2" in html_p.read_text(encoding="utf-8")
    assert "| 2 | R1, R2 |" in md_txt

    # Semantic schematic diff
    c2 = voltage_divider()
    assert diff_circuits(c1, c2).identical is True
    c2.set_param("R2", "value", "2k")
    c2.add_component(K.CAPACITOR, (20, 8), params={"value": "100n"})
    d = diff_circuits(c1, c2)
    assert d.identical is False
    assert "C1" in d.added_components
    assert d.modified_components["R2"]["value"] == ("1k", "2k")
    summary = format_circuit_diff(d)
    assert "Added components" in summary and "R2" in summary

    # 2D CAD DXF R12 export
    dxf_p = export_circuit_dxf(c1, tmp_path / "divider.dxf")
    dxf_txt = dxf_p.read_text(encoding="ascii")
    assert "AC1009" in dxf_txt and "ENTITIES" in dxf_txt and "WIRES" in dxf_txt and "COMPONENTS" in dxf_txt and "EOF" in dxf_txt

    # ERC report export
    ext = NetlistCompiler().extract(c1)
    erc_txt = format_erc_report(c1, ext, "Divider")
    assert "PASS: No ERC errors or warnings detected." in erc_txt

    # .ptn pattern script round-trip
    vecs = [(0.0, 0x00), (10.0, 0x55), (20.0, 0xAA), (30.0, 0xFF)]
    ptn = format_pattern_script(vecs)
    assert parse_pattern_script(ptn) == vecs


def test_real_ngspice_transfer_function_and_conformance_envelope():
    eng = best_engine()
    assert eng is not None
    c = voltage_divider()  # V1=5V, R1=1k, R2=1k -> Gain=0.5, Rin=2000 ohm, Rout=500 ohm
    tf = run_transfer_function(eng, c)
    assert tf.dc_gain == pytest.approx(0.5, rel=1e-3)
    assert tf.input_resistance_ohm == pytest.approx(2000.0, rel=1e-2)
    assert tf.output_resistance_ohm == pytest.approx(500.0, rel=1e-2)
    assert tf.operating_vout == pytest.approx(2.5, abs=1e-3)

    t = [0.0, 0.1, 0.2, 0.3]
    ok_res = check_conformance(t, [2.49, 2.50, 2.51, 2.50], 2.4, 2.6)
    assert ok_res.passed is True and ok_res.violation_count == 0
    bad_res = check_conformance(t, [2.50, 2.50, 2.85, 2.50], 2.4, 2.6)
    assert bad_res.passed is False and bad_res.violation_count == 1
    assert bad_res.max_deviation == pytest.approx(0.25, abs=1e-6)
    assert bad_res.worst_x == pytest.approx(0.2)


def test_debugger_watchpoints_memory_export_and_terminal_echo_pause(qapp, tmp_path):
    dbg = DebuggerDock()
    dbg.load_raw_memory(bytes([0x12, 0x34, 0x56, 0x78]), base_addr=0x0010)
    hex_p = dbg.export_memory(tmp_path / "dump.hex")
    bin_p = dbg.export_memory(tmp_path / "dump.bin")
    txt_p = dbg.export_memory(tmp_path / "dump.txt")
    assert parse_intel_hex(hex_p) == {0x10: 0x12, 0x11: 0x34, 0x12: 0x56, 0x13: 0x78}
    assert bin_p.read_bytes() == bytes([0x12, 0x34, 0x56, 0x78])
    assert "0x0010:" in txt_p.read_text(encoding="utf-8")

    dbg.add_watchpoint("PC == 0x20")
    dbg.add_watchpoint("ACC >= 0x55")
    assert dbg.evaluate_watchpoints({"PC": 0x10, "ACC": 0x20}) == []
    hits = dbg.evaluate_watchpoints({"PC": 0x20, "ACC": 0x55})
    assert hits == ["PC == 0x20", "ACC >= 0x55"]
    assert dbg.wp_table.item(0, 1).text() == "TRIGGERED"


def test_mainwindow_wave6_tf_conformance_dxf_erc_diff_notes_and_terminal(qapp, tmp_path):
    win = MainWindow()
    win.suppress_dialogs = True
    try:
        win.load_demo("Voltage Divider")

        # 1. Real ngspice Transfer Function (.tf) directly from MainWindow
        tf = win.run_transfer_function()
        assert tf.dc_gain == pytest.approx(0.5, rel=1e-3)
        assert "Rin=" in win.graph.capture_status.text()

        # 2. Conformance tolerance envelope overlay on GraphDock
        win.graph.set_data([0.0, 0.01, 0.02], {"MID": [2.5, 2.5, 2.5]})
        c_ok = win.graph.apply_conformance(2.4, 2.6, "MID")
        assert c_ok.passed is True and "PASS" in win.graph.capture_status.text()

        # 3. DXF & ERC export + Project Notes persistence + Project Diff
        dxf_p = win.export_dxf(tmp_path / "out.dxf")
        erc_p = win.export_erc_report(tmp_path / "out.erc")
        assert dxf_p.is_file() and "AC1009" in dxf_p.read_text(encoding="ascii")
        assert erc_p.is_file() and "ERC" in erc_p.read_text(encoding="utf-8")

        win.project_notes = "Rev 2.0: verified 500 ohm Thevenin output resistance."
        p1 = tmp_path / "base.json"
        win.save_project(p1)
        win.new_project()
        assert win.project_notes == ""
        win.open_project(p1)
        assert "500 ohm" in win.project_notes

        win.circuit.set_param("R2", "value", "4.7k")
        diff = win.compare_with_project(p1)
        assert diff.identical is False and diff.modified_components["R2"]["value"] == ("1k", "4.7k")
        assert CircuitDiffDialog(diff, win) is not None
        assert ProjectNotesDialog(win.project_notes, win).notes_text() == win.project_notes
        assert BomExplorerDialog(win.circuit, win.compiler.extract(win.circuit), win) is not None

        # 4. Virtual Terminal Local Echo & Pause
        win.terminal.echo_check.setChecked(True)
        win.terminal.input_edit.setText("AT+VER")
        win.terminal._send_tx()
        assert "AT+VER" in win.terminal.output.toPlainText()
        win.terminal.pause_btn.setChecked(True)
        win.terminal.append_rx(b"BUFFERED_LINE\n")
        assert "BUFFERED_LINE" not in win.terminal.output.toPlainText()
        win.terminal.pause_btn.setChecked(False)
        assert "BUFFERED_LINE" in win.terminal.output.toPlainText()
    finally:
        win.close()
