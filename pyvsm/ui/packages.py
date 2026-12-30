"""Commands of the main window for packages with several units, for groups, and for the parameters of child sheets."""

from __future__ import annotations

from PySide6.QtWidgets import QInputDialog, QMessageBox

from ..model import parameters
from ..model.sheets import annotate, shared_values


class PackagesMixin:
    """Part of `MainWindow`."""

    def _build_package_actions(self) -> None:
        act = self._act
        self.act_group = act("Group", self.group_selection, "Ctrl+G",
                             tip="Keep the selected objects together: they are selected, moved, turned, copied and deleted as one")
        self.act_ungroup = act("Ungroup", self.ungroup_selection, "Ctrl+Shift+G")
        self.act_annotate = act("Annotate References...", self.annotate_dialog,
                                tip="Number all parts anew, sheet by sheet from the top left, and pack the units")
        self.act_sheet_parameters = act("Sheet Parameters...", self.sheet_parameters_dialog,
                                        tip="Parameters of a child sheet that each of its instances can set")

    def group_selection(self) -> None:
        self._grouping(self.circuit.group, "Grouped")

    def ungroup_selection(self) -> None:
        self._grouping(self.circuit.ungroup, "Ungrouped")

    def _grouping(self, command, done: str) -> None:
        if self.scene.interactive:
            return
        try:
            command(self.scene.selected_refs())
        except ValueError as exc:
            self._set_hint(str(exc).capitalize())
            return
        self.scene.viewport_update()
        self._set_hint(done)

    def _share_package(self, base: str, values: dict) -> None:
        """A change of one unit reaches the units of its package on the other sheets."""
        for index, data in shared_values(self._project_sheets(), self._active_sheet_idx, base, values).items():
            self._sheets[index] = (self._sheets[index][0], data)

    def annotate_dialog(self) -> None:
        if self.suppress_dialogs or QMessageBox.question(
                self, "Annotate references",
                "Number all parts anew, sheet by sheet from the top left, and pack the units of multi-unit parts?\n"
                "Undo takes it back on each sheet.") == QMessageBox.Yes:
            self.annotate_project()

    def annotate_project(self) -> int:
        """Returns how many references changed."""
        self.stop()
        self.scene.clearSelection()
        changed = 0
        active = self._active_sheet_idx
        for index, (sheet, names) in enumerate(annotate(self._project_sheets())):
            if not names:
                continue
            changed += len(names)
            if index == active:
                with self.circuit.edit("annotate"):
                    self.circuit.rename_parts(names)
            else:
                undo, _redo = self._histories.get(index, ([], []))
                self._histories[index] = ([*undo, ("annotate", self._sheets[index][1])], [])
                self._sheets[index] = sheet
        self._reserve_refs()
        self._update_title()
        self._set_hint(f"{changed} reference(s) changed" if changed else "The references are in order already")
        return changed

    def sheet_parameters_dialog(self) -> None:
        if not self.circuit.child:
            self._set_hint("Parameters belong to a child sheet: double-click a sheet symbol to go into one")
            return
        if self.suppress_dialogs:
            return
        text, ok = QInputDialog.getMultiLineText(
            self, "Sheet parameters", "One per line: name = default. A value on this sheet names one as {name}.\n"
            "Each sheet symbol of the circuit can set its own values.", parameters.to_lines(self.circuit.parameters))
        if ok:
            self.set_sheet_parameters(text)

    def set_sheet_parameters(self, text: str) -> bool:
        try:
            values = parameters.from_lines(text)
        except ValueError as exc:
            self._set_hint(f"Sheet parameters: {exc}")
            if not self.suppress_dialogs:
                QMessageBox.warning(self, "Sheet parameters", str(exc))
            return False
        self.circuit.set_parameters(values)
        return True


__all__ = ["PackagesMixin"]
