"""Subcircuit sheets in the window: the sheet symbol dialog, and going into and out of child sheets."""

from __future__ import annotations

from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox,
                               QPlainTextEdit, QSpinBox, QVBoxLayout)

from ..engine.foreign_code import program_code
from ..model import CircuitGraph, ComponentKind as K, hierarchy, parameters
from ..model.hierarchy import ports_as_text, ports_from_text
from ..model.sheets import flatten, sheet_view
from .buses import BUS, SHEET, next_label

class SheetSymbolDialog(QDialog):
    def __init__(self, parent, name: str, circuit: str, ports: str, width: int, height: int,
                 declared: dict | None = None, values: dict | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Sheet Symbol")
        self.setMinimumWidth(420)
        self.name, self.circuit = QLineEdit(name), QLineEdit(circuit)
        self.width_box, self.height_box = QSpinBox(), QSpinBox()
        for box, value in ((self.width_box, width), (self.height_box, height)):
            box.setRange(4, hierarchy.MAX_SIZE)
            box.setValue(value)
        self.ports = QPlainTextEdit(ports)
        self.ports.setPlaceholderText("IN in\nOUT out\nD[0..7] bidir right 4")
        self.ports.setAccessibleName("Ports")
        form = QFormLayout()
        form.addRow("Sheet name", self.name)
        form.addRow("Circuit name", self.circuit)
        form.addRow("Width", self.width_box)
        form.addRow("Height", self.height_box)
        hint = QLabel("Sheet symbols with the same circuit name share one child sheet.\n"
                      "Ports, one per line: name, in / out / bidir, left / right / top / bottom, position.")
        hint.setObjectName("Hint")
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(hint)
        lay.addWidget(self.ports)
        self.values: dict[str, QLineEdit] = {}
        self._kept = {k: v for k, v in (values or {}).items() if k not in (declared or {})}
        if declared:
            own = QFormLayout()
            title = QLabel("Values of this instance; an empty field takes the default of the child sheet.")
            title.setObjectName("Hint")
            title.setWordWrap(True)
            for key, default in declared.items():
                box = QLineEdit((values or {}).get(key, ""))
                box.setPlaceholderText(default)
                box.setObjectName(f"value_{key}")
                self.values[key] = box
                own.addRow(key, box)
            lay.addWidget(title)
            lay.addLayout(own)
        lay.addWidget(buttons)

    def value_text(self) -> str:
        own = {key: box.text().strip() for key, box in self.values.items() if box.text().strip()}
        return parameters.format_values({**self._kept, **own})


class HierarchyMixin:
    """Part of `MainWindow`: buses, numbered labels and child sheets."""

    _path: tuple = ()           # sheet symbols that lead to the child sheet shown
    _wanted_path: tuple | None = None

    # ----------------------------------------------------------------- actions
    def _build_sheet_actions(self) -> None:
        act = self._act
        self.act_bus = act("Bus", lambda: self._on_tool(BUS), "B", True, "bus", "Bus mode: draw a thick bus line")
        self.act_subsheet = act("Subcircuit", lambda: self._on_tool(SHEET), "S", True, "sheet",
                                "Subcircuit mode: draw a sheet symbol; click its edge to add a port")
        self.act_child = act("Go to Child Sheet", self.go_to_child, "Ctrl+PgDown")
        self.act_parent = act("Exit to Parent Sheet", self.exit_to_parent, "Ctrl+PgUp")
        self.act_numbered = act("Place Numbered Labels...", self.place_numbered_labels, "A",
                                tip="Label bus members one after the other: D0, D1, D2 ...")

    def _connect_sheet_signals(self) -> None:
        scene = self.scene
        scene.child_requested.connect(self.go_to_child)
        scene.symbol_requested.connect(lambda rect: self.add_sheet_symbol(rect))
        scene.port_requested.connect(self.add_port)
        scene.bus_label_requested.connect(self._ask_bus_label)

    def _on_tool(self, tool: str) -> None:
        self.palette.clear_selection()
        self.palette.set_mode("device")
        self._check_mode(self.act_bus if tool == BUS else self.act_subsheet)
        self.scene.begin_placement(tool)
        self.view.setFocus()
        self._set_hint("Bus: click where it starts, then each bend; right-click ends it" if tool == BUS else
                       "Sheet symbol: click two corners; click the edge of one to add a port")

    # ----------------------------------------------------------------- labels
    def place_numbered_labels(self, first: str | None = None) -> None:
        if first is None:
            first, ok = QInputDialog.getText(self, "Numbered labels", "First label (each click takes the next number):", text="D0")
            if not ok:
                return
        first = first.strip()
        if next_label(first) is None:
            self._set_hint("A numbered label ends in a number, for example D0")
            return
        self._on_palette(K.NET_LABEL, {"label": first})
        self.scene.counting = True
        self._set_hint(f"Click for label {first} - Esc ends")

    def repeat_placement(self) -> None:
        """After a label that ends in a number, "place again" places the next one."""
        last = self.scene.last_placed
        if last and last[0] == K.NET_LABEL:
            comp = self.circuit.components.get(self.scene.last_label_ref)
            following = next_label(str(comp.params["label"])) if comp else None
            if following is not None:
                self.place_numbered_labels(following)
                return
        super().repeat_placement()

    def _ask_bus_label(self, ref: str) -> None:
        if self.suppress_dialogs:
            return
        text, ok = QInputDialog.getText(self, "Bus label", "Members of the bus, for example D[0..7] or CS,CLK:", text="D[0..7]")
        if ok and text.strip():
            self.circuit.set_param(ref, "label", text)

    def show_bus_menu(self, position, point, bus_id: str) -> None:
        menu = QMenu(self)
        label = menu.addAction("Label This Bus...")
        delete = menu.addAction("Delete Bus Segment")
        chosen = menu.exec(position)
        if chosen is label:
            text, ok = QInputDialog.getText(self, "Bus label", "Members of the bus, for example D[0..7] or CS,CLK:", text="D[0..7]")
            if ok and text.strip():
                self.circuit.add_component(K.NET_LABEL, point, params={"label": text})
        elif chosen is delete:
            self.circuit.remove_wire(bus_id)

    # ----------------------------------------------------------- the project
    def _child_index(self, circuit: str) -> int | None:
        return next((i for i, (name, data) in enumerate(self._project_sheets()) if name == circuit and data.get("child")), None)

    def _has_symbols(self) -> bool:
        return self.circuit.child or any(c.kind == K.SHEET_SYMBOL for c in self.circuit.components.values())

    def _code_of_project(self) -> set[str]:
        """All program code of the file, also of child sheets that no sheet symbol uses yet."""
        code = set(program_code(self.project_circuit()))
        for _name, data in self._project_sheets():
            if data.get("child"):
                circuit = CircuitGraph()
                circuit.load_dict(data)
                code |= set(program_code(circuit))
        return code

    def _label_tabs(self) -> None:
        for index, (name, data) in enumerate(self._sheets):
            self.sheet_tabs.setTabText(index, f"\u21b3 {name}" if data.get("child") else name)

    def _default_path(self, index: int) -> tuple:
        """The instance of a child sheet that is shown when its tab is clicked: the one seen last, or the first."""
        if not self._sheets[index][1].get("child"):
            return ()
        places = flatten(self._project_sheets()).places
        paths = [path for i, path in places if i == index]
        return self._path if self._path in paths else paths[0] if paths else ()

    def _switch_to(self, index: int, path: tuple) -> None:
        self._wanted_path = path
        if index == self.sheet_tabs.currentIndex():
            self._wanted_path = None
            self._path = path
            self._update_title()
        else:
            self.sheet_tabs.setCurrentIndex(index)

    def _sheet_of(self, path: tuple) -> int | None:
        """Index of the sheet that a chain of sheet symbols leads to."""
        sheets = self._project_sheets()
        index = None
        for depth, ref in enumerate(path):
            found = None
            for i, (_name, data) in enumerate(sheets):
                if (not data.get("child")) if depth == 0 else i == index:
                    found = next((c for c in data["components"] if c["ref"] == ref), found)
            if found is None:
                return None
            index = self._child_index(hierarchy.circuit_of(found.get("params", {})))
        if not path:
            return None
        return index

    def _parent_of_path(self, path: tuple) -> int | None:
        if len(path) > 1:
            return self._sheet_of(path[:-1])
        return next((i for i, (_n, data) in enumerate(self._project_sheets())
                     if not data.get("child") and any(c["ref"] == path[0] for c in data["components"])), None)

    def go_to_child(self, ref: str | None = None) -> None:
        if not ref:
            ref = next((r for r in self.scene.selected_refs() if r in self.circuit.components
                        and self.circuit.components[r].kind == K.SHEET_SYMBOL), None)
        comp = self.circuit.components.get(ref)
        if comp is None or comp.kind != K.SHEET_SYMBOL:
            self._set_hint("Select a sheet symbol first")
            return
        name = hierarchy.circuit_of(comp.params)
        index = self._child_index(name)
        if index is None:
            if any(n == name for n, _d in self._sheets):
                self._set_hint(f"{name} is the name of a sheet that is no child sheet; give the circuit another name")
                return
            index = self._new_child(name)
        path = (*self._path, ref)
        self.scene.begin_placement(None)
        self._switch_to(index, path)
        if not self.circuit.components and not self.circuit.wires and not self.circuit.buses:
            self._place_terminals(hierarchy.parse_ports(comp.params["ports"]))
        self._set_hint(f"Child sheet of {'/'.join(path)}. Exit to the parent with Ctrl+PgUp.")

    def exit_to_parent(self) -> None:
        if not self._path:
            self._set_hint("This sheet was not entered from a sheet symbol")
            return
        ref, path = self._path[-1], self._path[:-1]
        index = self._parent_of_path(self._path)
        if index is None:
            index = next((i for i, (_n, data) in enumerate(self._sheets) if not data.get("child")), 0)
            path = ()
        self.scene.begin_placement(None)
        self._switch_to(index, path)
        self.scene.select_refs([ref])

    def _place_terminals(self, ports) -> None:
        """A new child sheet starts with a terminal for every port."""
        if not ports:
            return
        rows = {"in": 0, "out": 0}
        with self.circuit.edit("terminals"):
            for port in ports:
                side = "out" if port.direction == "out" else "in"
                self.circuit.add_component(K.NET_LABEL, (24 if side == "out" else 0, rows[side] * 4), params={"label": port.name})
                rows[side] += 1
        self.view.fit_all()

    def _new_child(self, name: str) -> int:
        circuit = CircuitGraph()
        circuit.child = True
        self._sheets.append((name, circuit.to_dict()))
        index = self.sheet_tabs.addTab(name)
        self._label_tabs()
        return index

    # --------------------------------------------------------- sheet symbols
    def _check_symbol(self, ref: str, circuit: str, old: str | None = None) -> None:
        if not hierarchy.valid_name(ref):
            raise ValueError("a sheet name starts with a letter and has only letters, digits and underscores")
        if ref != old and (ref in self.circuit.components or ref in self.circuit.reserved_refs):
            raise ValueError(f"the name {ref} is in use")
        if not circuit or "\n" in circuit:
            raise ValueError("give a circuit name")
        sheets = self._project_sheets()
        if any(name == circuit and not data.get("child") for name, data in sheets):
            raise ValueError(f"{circuit} is the name of a sheet that is no child sheet")
        here, data = sheets[self._active_sheet_idx]
        if data.get("child") and hierarchy.reaches(sheets, circuit, here):
            raise ValueError(f"{circuit} contains this sheet; a circuit cannot contain itself")

    def _refuse(self, exc) -> None:
        self._set_hint(f"Sheet symbol: {exc}")
        if not self.suppress_dialogs:
            QMessageBox.warning(self, "Sheet symbol", str(exc))

    def add_sheet_symbol(self, rect, name: str | None = None, circuit: str | None = None, ports: str = "") -> str | None:
        """A sheet symbol at `rect` (x, y, width, height); asks for what is not given."""
        x, y, width, height = rect
        ref = name or self.circuit.next_ref(K.SHEET_SYMBOL)
        if name is None:
            dialog = SheetSymbolDialog(self, ref, circuit or ref, ports, width, height)
            if self.suppress_dialogs or dialog.exec() != QDialog.Accepted:
                return None
            ref, circuit, ports = dialog.name.text().strip(), dialog.circuit.text().strip(), dialog.ports.toPlainText()
            width, height = dialog.width_box.value(), dialog.height_box.value()
        circuit = circuit or ref
        try:
            self._check_symbol(ref, circuit)
            text = hierarchy.format_ports(ports_from_text(ports, width, height))
        except ValueError as exc:
            self._refuse(exc)
            return None
        if self._child_index(circuit) is None:
            self._new_child(circuit)
        return self.circuit.add_component(K.SHEET_SYMBOL, (x, y), ref=ref, params={
            "circuit": circuit, "ports": text, "width": str(width), "height": str(height)})

    def add_port(self, ref: str, side: str, offset: int, name: str | None = None, direction: str | None = None) -> None:
        comp = self.circuit.components[ref]
        if name is None:
            if self.suppress_dialogs:
                return
            name, ok = QInputDialog.getText(self, "New port", f"Port name on {ref} (D[0..7] makes a bus port):")
            if not ok or not name.strip():
                return
            choice, ok = QInputDialog.getItem(self, "New port", "Direction:", ["input", "output", "bidirectional"], 0, False)
            if not ok:
                return
            direction = {"input": "in", "output": "out"}.get(choice, "bidir")
        try:
            ports = hierarchy.parse_ports(comp.params["ports"])
            name = hierarchy.check_port_name(name)
            if any(p.name == name for p in ports):
                raise ValueError(f"{ref} has a port {name} already")
            if any(p.side == side and p.offset == offset for p in ports):
                raise ValueError("there is a port at this place already")
        except ValueError as exc:
            self._refuse(exc)
            return
        ports.append(hierarchy.Port(name, direction or "bidir", side, offset))
        self.circuit.set_param(ref, "ports", hierarchy.format_ports(ports))

    def edit_sheet_symbol(self, ref: str) -> None:
        comp = self.circuit.components[ref]
        dialog = self.sheet_symbol_dialog(ref)
        if not self.suppress_dialogs and dialog.exec() == QDialog.Accepted:
            self.change_sheet_symbol(ref, dialog.name.text().strip(), dialog.circuit.text().strip(),
                                     dialog.ports.toPlainText(), dialog.width_box.value(), dialog.height_box.value(),
                                     dialog.value_text())

    def sheet_symbol_dialog(self, ref: str) -> SheetSymbolDialog:
        comp = self.circuit.components[ref]
        width, height = hierarchy.size(comp.params)
        index = self._child_index(hierarchy.circuit_of(comp.params))
        declared = self._project_sheets()[index][1].get("parameters", {}) if index is not None else {}
        try:
            values = parameters.parse_values(comp.params.get("values"))
        except ValueError:
            values = {}
        return SheetSymbolDialog(self, ref, hierarchy.circuit_of(comp.params),
                                 ports_as_text(hierarchy.parse_ports(comp.params["ports"])), width, height, declared, values)

    def change_sheet_symbol(self, ref: str, name: str, circuit: str, ports: str, width: int, height: int,
                            values: str | None = None) -> bool:
        comp = self.circuit.components[ref]
        try:
            self._check_symbol(name, circuit, ref)
            text = hierarchy.format_ports(ports_from_text(ports, width, height))
        except ValueError as exc:
            self._refuse(exc)
            return False
        if self._child_index(circuit) is None:
            self._new_child(circuit)
        c = self.circuit
        old = comp.world_pins()
        params = {"circuit": circuit, "ports": text, "width": str(width), "height": str(height)}
        values = comp.params.get("values", "none") if values is None else values
        if values != "none":
            params["values"] = values
        with c.edit(f"sheet {ref}"):
            c.remove_component(ref)
            c.add_component(K.SHEET_SYMBOL, comp.grid_pos, params=params, ref=name)
            moved = {old[pin]: at for pin, at in c.components[name].world_pins().items() if pin in old}
            for line in (*c.wires.values(), *c.buses.values()):     # what hangs on a port goes with it
                line.start, line.end = moved.get(line.start, line.start), moved.get(line.end, line.end)
        return True

    def edit_part(self, ref: str) -> None:
        from .palette_dock import edit_component
        if self.circuit.components[ref].kind == K.SHEET_SYMBOL:
            self.edit_sheet_symbol(ref)
        else:
            edit_component(self.circuit, ref, self)

    # ------------------------------------------------------- sheet book-keeping
    def _name_taken(self, index: int, name: str) -> bool:
        return any(i != index and n == name for i, (n, _d) in enumerate(self._sheets))

    def _renamed_circuit(self, old: str, new: str) -> None:
        """Sheet symbols follow the new name of their circuit, on every sheet."""
        for index, (title, data) in enumerate(self._project_sheets()):
            parts = [c for c in data["components"]
                     if c["kind"] == K.SHEET_SYMBOL.value and hierarchy.circuit_of(c["params"]) == old]
            if parts and index != self._active_sheet_idx:
                for c in parts:
                    c["params"] = {**c["params"], "circuit": new}
                self._sheets[index] = (title, data)
        self.circuit.rename_circuit(old, new, [steps for index, pair in self._histories.items() if index != self._active_sheet_idx
                                               for steps in pair])
        self._flat = (None, None)

    def _removal_refused(self, index: int) -> bool:
        sheets = self._project_sheets()
        name, data = sheets[index]
        if not data.get("child") and sum(not d.get("child") for _n, d in sheets) < 2:
            self._set_hint("A project keeps at least one sheet that is no child sheet")
            return True
        if data.get("child") and not self.suppress_dialogs and any(name in hierarchy.used_circuits(d) for _n, d in sheets):
            return QMessageBox.question(self, "Remove child sheet",
                                        f"Sheet symbols use circuit {name}. Remove it all the same?") != QMessageBox.Yes
        return False

    def _go_to_ref(self, ref: str) -> str:
        """Show the child sheet of a part of the flat circuit; returns its reference there."""
        if ref in self.circuit.components and not self._path:
            return ref
        places = self.project_circuit().places
        found = hierarchy.locate(places, ref) if places else None
        if found is None:
            return ref
        index, path, local = found
        self._switch_to(index, path)
        return local

    def _sheet_header_name(self) -> str:
        name = self._sheets[self._active_sheet_idx][0]
        return f"{name}  (in {'/'.join(self._path)})" if self._path else name

    def _view_of(self, extracted):
        """The part of the connectivity of the flat circuit that belongs to the sheet shown."""
        count = len(self._sheets)
        places = self.project_circuit().places
        if not places:
            return sheet_view(extracted, self._active_sheet_idx, count)
        found = places.get((self._active_sheet_idx, self._path))
        if found is None:                   # a child sheet that nothing uses
            return sheet_view(extracted, len(places), len(places) + 2)
        return sheet_view(extracted, found[0], max(len(places), 2), found[1])


__all__ = ["HierarchyMixin", "SheetSymbolDialog"]
