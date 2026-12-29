"""Sheet size with its frame, and printing with a preview."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QMarginsF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QPageLayout, QPageSize, QPainter, QPen
from PySide6.QtPrintSupport import QPrinter, QPrintPreviewDialog
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QGraphicsRectItem, QGraphicsSimpleTextItem, QLineEdit)

from ..model import CircuitGraph
from ..model.drawing import MM_PER_GRID, SHEET_SIZES, sheet_frame, sheet_size_mm
from .canvas_scene import CircuitScene
from .themes import THEMES, active_theme, apply_canvas_palette

GRID = 20
PAPERS = {"A4": QPageSize.A4, "A3": QPageSize.A3, "A2": QPageSize.A2, "Letter": QPageSize.Letter,
          "Legal": QPageSize.Legal, "Tabloid": QPageSize.Tabloid}
SCALES = (("Fit to the page", 0.0), ("50 %", 0.5), ("75 %", 0.75), ("100 % (1 grid = 2.54 mm)", 1.0),
          ("150 %", 1.5), ("200 %", 2.0))


class SheetSetupDialog(QDialog):
    """Texts of the title block, and the size of the sheet with its frame."""

    def __init__(self, info: dict[str, str], content: QRectF, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Sheet Size and Title Block")
        self.info, self.content = dict(info), content
        self.setMinimumWidth(380)
        form = QFormLayout(self)
        self.fields: dict[str, QLineEdit] = {}
        for key, label in (("title", "Design title"), ("author", "Author"), ("revision", "Revision"), ("date", "Date")):
            self.fields[key] = QLineEdit(str(info.get(key, "")))
            self.fields[key].setObjectName(f"sheet_{key}")
            form.addRow(label, self.fields[key])
        self.size_box = QComboBox()
        self.size_box.setObjectName("sheet_size")
        self.size_box.setEditable(True)
        self.size_box.addItems(list(SHEET_SIZES))
        self.size_box.setCurrentText(str(info.get("size", "A4")))
        self.size_box.setToolTip("A4 to A0 (landscape), or width x height in millimetres, such as 210x297")
        form.addRow("Sheet size", self.size_box)
        self.framed = QCheckBox("Frame of this size on the sheet")
        self.framed.setChecked(sheet_frame(info) is not None)
        form.addRow(self.framed)
        self.centred = QCheckBox("Centre the frame on the drawing")
        self.centred.setEnabled(self.framed.isChecked())
        self.framed.toggled.connect(self.centred.setEnabled)
        form.addRow(self.centred)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _accept(self) -> None:
        if self.framed.isChecked() and sheet_size_mm(self.size_box.currentText()) is None:
            self.size_box.setStyleSheet("border:1px solid #d0453d;")
            return
        self.accept()

    def values(self) -> dict[str, str]:
        out = {key: edit.text().strip() for key, edit in self.fields.items()}
        out["size"] = self.size_box.currentText().strip() or "A4"
        size = sheet_size_mm(out["size"])
        if not self.framed.isChecked() or size is None:
            if self.info.get("frame"):
                out["frame"] = ""
        elif self.centred.isChecked() or not self.info.get("frame"):
            centre = self.content.center() if not self.content.isEmpty() else QRectF(0, 0, 800, 500).center()
            x = round(centre.x() / GRID - size[0] / MM_PER_GRID / 2)
            y = round(centre.y() / GRID - size[1] / MM_PER_GRID / 2)
            out["frame"] = f"{x},{y}"
        return out


# ------------------------------------------------------------------ printing
def print_theme(mono: bool):
    light = THEMES["Modern Light"]
    if not mono:
        return replace(light, canvas_bg="#ffffff")
    black = "#000000"
    return replace(light, name="Print", canvas_bg="#ffffff", ink=black, body="#ffffff", accent=black, label=black,
                   wire_idle=black, probe=black, pin=black, supply=black, text=black)


def _blacken(scene) -> None:
    for item in scene.items():
        if isinstance(item, QGraphicsSimpleTextItem):
            item.setBrush(QBrush(QColor("#000000")))
        elif isinstance(item, QGraphicsRectItem):
            item.setPen(QPen(QColor("#000000"), item.pen().widthF()))
            if item.brush().style() != Qt.NoBrush:
                item.setBrush(QBrush(QColor("#ffffff")))


def print_sheets(printer: QPrinter, sheets: list[dict], scale: float = 0.0, mono: bool = True,
                 title_block: bool = False) -> None:
    """One page per sheet. The sheets are drawn anew, without grid, selection and results of a run."""
    theme = active_theme()
    apply_canvas_palette(print_theme(mono))
    painter = None
    try:
        for data in sheets:
            circuit = CircuitGraph()
            circuit.load_dict(data)
            scene = CircuitScene(circuit)
            scene.show_grid, scene.mono, scene.exporting = False, mono, True
            framed = sheet_frame(circuit.sheet_info) is not None
            scene.set_show_title_block(title_block or framed)
            if mono:
                _blacken(scene)
            source = scene.itemsBoundingRect()
            if not framed:
                source = source.adjusted(-20, -20, 20, 20)
            if source.isEmpty():
                source = QRectF(0, 0, 400, 300)
            printer.setPageOrientation(QPageLayout.Landscape if source.width() > source.height() else QPageLayout.Portrait)
            if painter is None:
                painter = QPainter()
                if not painter.begin(printer):
                    raise ValueError("The printer or the file cannot be opened.")
            else:
                printer.newPage()
            painter.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
            page = QRectF(printer.pageLayout().paintRectPixels(printer.resolution()))
            page.moveTo(0, 0)
            if scale:
                factor = scale * printer.resolution() / 25.4 * MM_PER_GRID / GRID
                target = QRectF(0, 0, source.width() * factor, source.height() * factor)
            else:
                factor = min(page.width() / source.width(), page.height() / source.height())
                target = QRectF(0, 0, source.width() * factor, source.height() * factor)
            target.moveCenter(page.center())
            scene.render(painter, target, source)
    finally:
        if painter is not None and painter.isActive():
            painter.end()
        apply_canvas_palette(theme)


def text_dpi() -> int:
    """Fonts of the sheet are given in points: at another resolution than the screen's they would grow out of their symbols."""
    screen = QGuiApplication.primaryScreen()
    return round(screen.logicalDotsPerInchY()) if screen else 96


def make_printer(paper: str = "A4", mono: bool = True, pdf: str = "") -> QPrinter:
    printer = QPrinter(QPrinter.HighResolution)
    printer.setResolution(text_dpi())
    if pdf:
        printer.setOutputFormat(QPrinter.PdfFormat)
        printer.setOutputFileName(pdf)
    printer.setPageSize(QPageSize(PAPERS[paper]))
    printer.setPageMargins(QMarginsF(8, 8, 8, 8), QPageLayout.Millimeter)
    printer.setColorMode(QPrinter.GrayScale if mono else QPrinter.Color)
    return printer


class PrintDialog(QDialog):
    def __init__(self, window) -> None:
        super().__init__(window)
        self.window_ = window
        self.setWindowTitle("Print")
        form = QFormLayout(self)
        self.paper = QComboBox()
        self.paper.addItems(list(PAPERS))
        size = str(window.circuit.sheet_info.get("size", "A4")).upper()
        self.paper.setCurrentText(size if size in PAPERS else "A4")
        self.scale = QComboBox()
        for text, factor in SCALES:
            self.scale.addItem(text, factor)
        self.mono = QCheckBox("Black and white")
        self.mono.setChecked(True)
        self.all_sheets = QCheckBox("All sheets of the project")
        self.all_sheets.setChecked(True)
        form.addRow("Paper", self.paper)
        form.addRow("Scale", self.scale)
        form.addRow(self.mono)
        form.addRow(self.all_sheets)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        preview = buttons.addButton("Preview and Print...", QDialogButtonBox.AcceptRole)
        pdf = buttons.addButton("Save as PDF...", QDialogButtonBox.ActionRole)
        preview.clicked.connect(self.preview)
        pdf.clicked.connect(self.save_pdf)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _print(self, printer) -> None:
        window = self.window_
        sheets = [data for _name, data in window._project_sheets()] if self.all_sheets.isChecked() \
            else [window.circuit.to_dict()]
        try:
            print_sheets(printer, sheets, self.scale.currentData(), self.mono.isChecked(), window.scene.show_title_block)
        except ValueError as exc:
            window._set_hint(f"Cannot print: {exc}")

    def preview_dialog(self) -> QPrintPreviewDialog:
        printer = make_printer(self.paper.currentText(), self.mono.isChecked())
        dialog = QPrintPreviewDialog(printer, self)
        dialog.paintRequested.connect(self._print)
        dialog.printer_kept = printer       # the dialog does not own it
        dialog.resize(900, 700)
        return dialog

    def preview(self) -> None:
        self.preview_dialog().exec()
        self.accept()

    def save_pdf(self, name: str = "") -> None:
        if not name:
            name, _ = QFileDialog.getSaveFileName(self, "Print to PDF", "schematic.pdf", "PDF (*.pdf)")
        if name:
            self._print(make_printer(self.paper.currentText(), self.mono.isChecked(), str(name)))
            self.window_._set_hint(f"Printed to {name}")
            self.accept()
