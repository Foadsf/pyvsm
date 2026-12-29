"""Commands of the main window for 2D graphics, drawn devices, block editing, snap, printing and shortcuts."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QDialog, QFileDialog, QInputDialog, QMenu, QMessageBox, QToolBar

from ..model import CircuitGraph, create_component, user_devices
from ..model.block import transform
from ..model.drawing import sheet_frame
from . import shortcuts
from .device_maker import DeviceMakerDialog, MyDevicesDialog, PinDialog, TextDialog
from .drawing import (BlockTool, DEFAULT_STYLE, HINTS, TOOLS, GraphicsPanel, StampTool, Tool, image_shape)
from .printing import PrintDialog, SheetSetupDialog

SNAPS = ((0.1, "Ctrl+F1"), (0.5, "Ctrl+F2"), (1.0, "Ctrl+F3"), (5.0, "Ctrl+F4"))


def retarget(circuit: CircuitGraph, name: str, key: str) -> int:
    """Give the placed parts of the device `name` its definition `key`. Wires follow the pins."""
    refs = [r for r, c in circuit.components.items()
            if c.device and c.device != key and user_devices.definition(c.device)["name"].lower() == name.lower()]
    if not refs:
        return 0
    kind = user_devices.kind_of(user_devices.definition(key))
    with circuit.edit("update device"):
        remap = {}
        for ref in refs:
            old = circuit.components[ref]
            keep = {k: v for k, v in old.params.items() if old.kind == kind and old.device and
                    user_devices.definition(old.device)["model"]["type"] == "kind"}
            new = create_component(kind, ref, old.grid_pos, old.rotation_deg, keep, old.mirror_x, old.mirror_y, key)
            after = new.world_pins()
            for pin, point in old.world_pins().items():
                if pin in after:
                    remap[point] = after[pin]
            circuit.components[ref] = new
            if old.kind != kind:
                circuit.current_probes = {k: p for k, p in circuit.current_probes.items() if p.component_ref != ref}
        for wire in circuit.wires.values():
            wire.start, wire.end = remap.get(wire.start, wire.start), remap.get(wire.end, wire.end)
    return len(refs)


class DrawingMixin:
    """Part of `MainWindow`."""

    def _build_drawing(self) -> None:
        act, scene = self._act, self.scene
        scene.ask_text = self._ask_text
        self.origin = (0, 0)
        self.draw_actions = {}
        for name, title in TOOLS:
            icon = "text2d" if name == "text" else name
            self.draw_actions[name] = act(title, lambda n=name: self.draw(n), None, True, icon,
                                          f"2D graphics: {title.lower()}")
            # `act` passes the check state on; the tool is chosen by its button, whatever that state was.
            self.draw_actions[name].triggered.disconnect()
            self.draw_actions[name].triggered.connect(lambda _on=False, n=name: self.draw(n))
        self.mode_actions = (*self.mode_actions, *self.draw_actions.values())
        bar = self.findChild(QToolBar, "ModesToolbar")
        bar.addSeparator()
        for name, action in self.draw_actions.items():
            if name != "image":
                bar.addAction(action)

        self.act_print = act("Print...", self.print_dialog, "Ctrl+Shift+P", icon="print")
        self.act_block_copy = act("Block Copy", lambda: self.block_tool(True), "Ctrl+Shift+C",
                                  tip="Copy the selection as one block and set it down with a click")
        self.act_block_move = act("Block Move", lambda: self.block_tool(False), "M",
                                  tip="Move the selection with its wires as one block")
        self.act_block_rotate = act("Block Rotate", lambda: self.block_transform("rotate"), "Shift+R")
        self.act_block_mirror = act("Block Mirror", lambda: self.block_transform("mirror_x"), "Shift+X")
        self.act_front = act("Bring to Front", lambda: self.order_selection(True), "Ctrl+Shift+Up")
        self.act_back = act("Send to Back", lambda: self.order_selection(False), "Ctrl+Shift+Down")
        self.act_tidy = act("Tidy", self.tidy, None,
                            tip="Remove the parts from the object selector that the design does not use")
        self.act_redraw = act("Redraw", self.redraw, "Ctrl+Shift+R")
        self.act_origin = act("Set False Origin at Cursor", self.set_false_origin, "O",
                              tip="Count the coordinates from the cursor; again at the same place to reset")
        self.act_crosshair = act("Crosshair Cursor", self.view.set_crosshair, "Shift+C", True)
        self.act_snaps = []
        for step, key in SNAPS:
            action = act(f"Snap {step:g} grid", lambda _=False, s=step: self.set_snap(s), key, True)
            action.triggered.disconnect()
            action.triggered.connect(lambda _on=False, s=step: self.set_snap(s))
            action.setChecked(step == 1.0)
            self.act_snaps.append(action)
        self.act_make_device = act("Make Device...", self.make_device_dialog, None,
                                   tip="Turn the selected drawing and pins into a device")
        self.act_make_symbol = act("Make Symbol...", self.make_symbol_dialog)
        self.act_decompose = act("Decompose", self.decompose_selection, None,
                                 tip="Turn the selected drawn devices back into graphics and pins")
        self.act_my_devices = act("My Devices and Symbols...", self.show_my_devices)
        self.act_spice_device = act("Make Device from SPICE File...", self.spice_device_dialog)
        self.act_import_device = act("Import Device File...", self.import_device_dialog)
        self.act_keep_devices = act("Keep Devices of This Project in My Library", self.keep_project_devices)
        self._build_drawing_menus()

        self.graphics_panel = GraphicsPanel(self)
        self.palette.set_drawing_panel(self.graphics_panel)
        scene.selection_refs_changed.connect(self._show_graphics_panel)
        self._default_keys = {name: shortcuts.text_of(a) for name, a in shortcuts.commands(self).items()}
        self.refresh_library()

    def _build_drawing_menus(self) -> None:
        menus = {m.title(): m for m in self.menuBar().findChildren(QMenu)}   # `QAction.menu` would delete them
        file, edit, view, library = (menus[name] for name in ("&File", "&Edit", "&View", "&Library"))
        file.insertAction(self.act_export, self.act_print)
        edit.addSeparator()
        for action in (self.act_block_copy, self.act_block_move, self.act_block_rotate, self.act_block_mirror, None,
                       self.act_front, self.act_back, None, self.act_tidy):
            edit.addSeparator() if action is None else edit.addAction(action)
        view.addSeparator()
        view.addAction(self.act_redraw)
        view.addAction(self.act_crosshair)
        view.addAction(self.act_origin)
        view.addMenu("Snap").addActions(self.act_snaps)
        menus["&Design"].addSeparator()
        menus["&Design"].addMenu("2D Graphics").addActions(list(self.draw_actions.values()))
        library.addSeparator()
        for action in (self.act_make_device, self.act_make_symbol, self.act_decompose, None, self.act_my_devices,
                       self.act_spice_device, self.act_import_device, self.act_keep_devices):
            library.addSeparator() if action is None else library.addAction(action)

    # ------------------------------------------------------------- drawing
    def draw(self, name: str) -> None:
        """Choose a tool of the 2D graphics."""
        image = None
        if name == "image":
            path, _ = QFileDialog.getOpenFileName(self, "Picture", "", "Pictures (*.png *.jpg *.jpeg *.bmp *.gif)")
            try:
                image = image_shape(path) if path else None
            except (ValueError, OSError) as exc:
                self._warn("Picture", str(exc))
            if image is None:
                self.select_mode()
                return
        self.start_tool(Tool(self.scene, name), self.draw_actions[name])
        self.scene.tool.image = image
        self.graphics_panel.show_tool(name)
        self._set_hint(HINTS[name] + ". Esc or right-click ends.")

    def start_tool(self, tool, action=None) -> None:
        self.scene.begin_placement(None)
        self.palette.clear_selection()
        self.scene.clearSelection()
        self.scene.tool = tool
        self.palette.show()
        self.palette.show_drawing_panel()
        self._check_mode(action)
        self.graphics_panel.show_tool(None)
        self.view.setFocus()

    def _show_graphics_panel(self, ids: list[str]) -> None:
        """The styles stand beside selected graphics too."""
        if self.scene.tool is not None or self.scene.placing is not None:
            return
        if any(i in self.circuit.drawings for i in ids):
            self.palette.show_drawing_panel()
            self.graphics_panel.show_tool(None)
        elif self.palette.drawing_panel_shown():
            self.palette.set_mode("device")

    def set_draw_style(self, **style) -> None:
        self.scene.draw_style = {**DEFAULT_STYLE, **self.scene.draw_style, **style}
        changed = {}
        for key in self.scene.selected_refs():
            shape = self.circuit.drawings.get(key)
            if shape and shape["type"] not in ("pin", "image"):
                wanted = style if shape["type"] != "text" else {k: v for k, v in style.items() if k == "color"}
                changed[key] = {**shape, **wanted}
        self.circuit.update_drawings(changed)

    def order_selection(self, front: bool) -> None:
        self.circuit.reorder_drawings([i for i in self.scene.selected_refs() if i in self.circuit.drawings], front)

    def _ask_text(self, shape: dict | None) -> dict | None:
        dialog = TextDialog(shape, self)
        return dialog.values() if dialog.exec() == QDialog.Accepted else None

    def edit_drawing(self, key: str) -> None:
        shape = self.circuit.drawings.get(key)
        if not shape or self.scene.interactive:
            return
        if shape["type"] == "text":
            values = self.scene.ask_text(shape)
        elif shape["type"] == "pin" and not self.suppress_dialogs:
            dialog = PinDialog(shape, self)
            values = dialog.values() if dialog.exec() == QDialog.Accepted else None
        else:
            return
        if values:
            self.circuit.update_drawings({key: {**shape, **values}})

    # ------------------------------------------------------------- devices
    def _selected_shapes(self) -> list[dict]:
        chosen = set(self.scene.selected_refs())                # in the order of the sheet, not of the selection
        return [shape for key, shape in self.circuit.drawings.items() if key in chosen]

    def _warn(self, title: str, text: str) -> None:
        self._set_hint(f"{title}: {text}")
        if not self.suppress_dialogs:
            QMessageBox.warning(self, title, text)

    def _confirm(self, title: str, text: str, unattended: bool) -> bool:
        if self.suppress_dialogs:
            return unattended
        return QMessageBox.question(self, title, text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def _code_accepted(self, made: dict, source: str) -> bool:
        """A device from somebody else may carry SPICE commands, which ngspice runs; nothing without a yes."""
        lines = user_devices.unsafe_lines(made)
        if not lines:
            return True
        shown = "\n".join(line[:200] for line in lines[:8])
        return self._confirm(
            "Program code in this device",
            f"{source} has SPICE commands. They can do anything that you can do on this computer. Take it only if you "
            f"trust where it comes from.\n\n{shown}\n\nTake the device?", False)

    def make_device_dialog(self) -> None:
        shapes = self._selected_shapes()
        if not any(s["type"] == "pin" for s in shapes):
            self._warn("Make Device", "Select the drawing and at least one device pin first.")
            return
        origin = next((s["device"] for s in shapes if s.get("device")), "")
        try:
            existing = user_devices.definition(origin) if origin else None
        except ValueError:
            existing = None
        dialog = DeviceMakerDialog(shapes, existing, self)
        if not self.suppress_dialogs and dialog.exec() == QDialog.Accepted:
            self.store_device(dialog.definition)

    def store_device(self, made: dict, ask: bool = True) -> str | None:
        """Put a device or symbol into the library; placed parts of that name can take over the new version."""
        name = made["name"]
        old = user_devices.library().get(name)
        new_code = set(user_devices.unsafe_lines(made)) - set(user_devices.unsafe_lines(old) if old else ())
        if new_code and not self._code_accepted(made, name):   # also text that was pasted or loaded in the maker
            return None
        if ask and old and not self._confirm(
                "Replace device", f"Your library has a device called {name}. Replace it?", True):
            return None
        try:
            key = user_devices.save_to_library(made)
        except (OSError, ValueError) as exc:
            self._warn("Cannot save the device", str(exc))
            return None
        self.update_placed(name, key)
        self.refresh_library()
        if made["model"]["type"] == "symbol":
            self._set_hint(f"Symbol {name} is in your library.")
        else:
            self._set_hint(f"{name} is in your library: choose it under MY DEVICES or with P, then click the sheet.")
        return key

    def update_placed(self, name: str, key: str) -> None:
        sheets = self._project_sheets()
        used = any(c.get("device") and c["device"] != key and
                   user_devices.definition(c["device"])["name"].lower() == name.lower()
                   for _title, data in sheets for c in data.get("components", []))
        if not used or not self._confirm("Update parts",
                                         f"Change the parts {name} of this project to the new version too?", True):
            return
        retarget(self.circuit, name, key)
        for index, (title, data) in enumerate(self._sheets):
            if index != self._active_sheet_idx:
                other = CircuitGraph()
                other.load_dict(data)
                if retarget(other, name, key):
                    self._sheets[index] = (title, other.to_dict())
                    self._histories.pop(index, None)
        self._update_title()

    def make_symbol_dialog(self, name: str = "") -> None:
        shapes = [s for s in self._selected_shapes() if s["type"] != "pin"]
        if not shapes:
            self._warn("Make Symbol", "Select the graphics first. (With pins, use Make Device.)")
            return
        if not name:
            name, ok = QInputDialog.getText(self, "Make Symbol", "Name of the symbol:")
            if not ok or not name.strip():
                return
        try:
            made = user_devices.make_definition(name, shapes, {"type": "symbol"})
        except ValueError as exc:
            self._warn("Make Symbol", str(exc))
            return
        self.store_device(made)

    def spice_device_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "SPICE file with a .subckt", "",
                                              "SPICE files (*.lib *.cir *.sub *.sp *.mod *.spice *.txt);;All files (*)")
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")[:user_devices.MAX_SPICE + 1]
            names = [n for n, _ports in user_devices.subcircuits(text)]
            if len(names) > 1:
                name, ok = QInputDialog.getItem(self, "Subcircuit", "Make a device of:", names, 0, False)
                if not ok:
                    return
            else:
                name = ""
            made = user_devices.from_subcircuit(text, name)
        except (OSError, ValueError) as exc:
            self._warn("Make Device from SPICE File", str(exc))
            return
        dialog = DeviceMakerDialog(user_devices.shapes_of(made), made, self)
        if dialog.exec() == QDialog.Accepted:
            self.store_device(dialog.definition)

    def import_device_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import device", "", f"PyVSM devices (*{user_devices.SUFFIX})")
        if path:
            self.import_device(path)

    def import_device(self, path: str | Path) -> str | None:
        try:
            made = user_devices.read_file(path)
        except (OSError, ValueError) as exc:
            self._warn("Cannot import the device", str(exc))
            return None
        return self.store_device(made)

    def export_user_device(self, name: str, path: str | Path = "") -> None:
        made = user_devices.library().get(name)
        if made and not path:
            path, _ = QFileDialog.getSaveFileName(self, "Export device", user_devices.file_name(name),
                                                  f"PyVSM devices (*{user_devices.SUFFIX})")
        if made and path:
            try:
                user_devices.write_file(made, path)
            except OSError as exc:
                self._warn("Cannot export the device", str(exc))

    def delete_user_device(self, name: str) -> None:
        if self._confirm("Delete device", f"Delete {name} from your library? Parts that are placed stay.", True):
            user_devices.remove_from_library(name)
            self.refresh_library()

    def edit_user_device(self, name: str) -> None:
        made = user_devices.library().get(name)
        if not made:
            return
        if made["model"]["type"] == "symbol":
            self.draw_user_entry(name)
            return
        dialog = DeviceMakerDialog(user_devices.shapes_of(made), made, self)
        if not self.suppress_dialogs and dialog.exec() == QDialog.Accepted:
            if self.store_device(dialog.definition, ask=dialog.definition["name"] != name) \
                    and dialog.definition["name"].lower() != name.lower():
                user_devices.remove_from_library(name)
                self.refresh_library()

    def place_user_entry(self, name: str) -> None:
        made = user_devices.library().get(name)
        if not made:
            return
        if made["model"]["type"] == "symbol":
            self.place_symbol(name)
        else:
            self._on_palette(user_devices.kind_of(made), {"@device": user_devices.register(made)})

    def place_symbol(self, name: str) -> None:
        made = user_devices.library().get(name)
        if made:
            self.start_tool(StampTool(self.scene, user_devices.shapes_of(made)))
            self._set_hint(f"Click to set down {name}. Esc or right-click ends.")

    def draw_user_entry(self, name: str) -> None:
        """Put drawing and pins of a library entry on the sheet, to change them."""
        made = user_devices.library().get(name)
        if not made:
            return
        from ..model.drawing import moved
        key = user_devices.register(made) if made["pins"] else ""
        x, y = getattr(self, "_cursor_pos", (10, 10))
        self.select_mode()
        self._select(self.circuit.add_drawings([moved(s, x, y) for s in user_devices.shapes_of(made, key)]))

    def decompose_selection(self) -> None:
        refs = [r for r in self.scene.selected_refs()
                if r in self.circuit.components and self.circuit.components[r].device]
        if not refs:
            self._warn("Decompose", "Select a device that was drawn (from My Devices) first.")
            return
        added = []
        with self.circuit.edit("decompose"):
            for ref in refs:
                shapes = user_devices.decomposed(self.circuit.components[ref])
                self.circuit.remove_component(ref)
                added += self.circuit.add_drawings(shapes)
        self._select(added)

    def _select(self, ids: list[str]) -> None:
        self.scene.clearSelection()
        for key in ids:
            if key in self.scene._drawings:
                self.scene._drawings[key].setSelected(True)

    def keep_project_devices(self) -> None:
        known = user_devices.library()
        kept = 0
        for _title, data in self._project_sheets():
            for made in data.get("devices", {}).values():
                if made["name"] not in known and self._code_accepted(made, made["name"]):
                    user_devices.save_to_library(made)
                    known[made["name"]] = made
                    kept += 1
        self.refresh_library()
        self._set_hint(f"{kept} device(s) of this project added to your library.")

    def show_my_devices(self) -> None:
        dialog = MyDevicesDialog(self)
        if not self.suppress_dialogs:
            dialog.exec()

    def refresh_library(self) -> None:
        entries, symbols = [], []
        for name, made in user_devices.library().items():
            if made["model"]["type"] == "symbol":
                symbols.append(name)
            else:
                entries.append((name, user_devices.kind_of(made), user_devices.register(made)))
        self.palette.set_user_devices(entries)
        self.graphics_panel.symbols.clear()
        self.graphics_panel.symbols.addItems(symbols)
        self.graphics_panel.symbols.setVisible(bool(symbols))

    def used_entries(self) -> list:
        """What the object selector lists as parts of the design."""
        return [("preset", c.kind, {"@device": c.device}) if c.device else c.kind
                for c in self.circuit.components.values()]

    # ------------------------------------------------------------- block editing
    def block_transform(self, operation: str) -> None:
        ids = self.scene.selected_refs()
        if not ids:
            self._set_hint("Select a block first: drag a box around it.")
            return
        try:
            transform(self.circuit, ids, operation)
        except ValueError as exc:
            self._set_hint(str(exc))
            return
        self._reselect(ids)

    def _reselect(self, ids) -> None:
        for group in (self.scene._items, self.scene._wires, self.scene._buses, self.scene._probes, self.scene._drawings):
            for key in ids:
                if key in group:
                    group[key].setSelected(True)

    def block_tool(self, copy: bool) -> None:
        ids = self.scene.selected_refs()
        if not ids or self.scene.interactive:
            self._set_hint("Select a block first: drag a box around it.")
            return
        self.scene.begin_placement(None)
        self.scene.tool = BlockTool(self.scene, ids, copy)
        self._set_hint("Click where the block goes; Esc or right-click cancels.")
        self.view.setFocus()

    def tidy(self) -> None:
        removed = self.palette.tidy(self.used_entries())
        self._set_hint(f"Tidy: {removed} unused part(s) removed from the object selector.")

    # ------------------------------------------------------------- view
    def set_snap(self, step: float) -> None:
        self.scene.snap_step = step
        for action, (value, _key) in zip(self.act_snaps, SNAPS):
            action.setChecked(value == step)
        self._set_hint(f"Snap: {step:g} grid ({step * 2.54:.3g} mm) for graphics; parts and wires keep whole grid points.")

    def set_false_origin(self) -> None:
        here = getattr(self, "_cursor_pos", (0, 0))
        self.origin = (0, 0) if self.origin == here else here
        self.view.set_origin(None if self.origin == (0, 0) else self.origin)
        self._cursor_metrics()

    def redraw(self) -> None:
        scene = self.scene
        for group in (scene._items, scene._wires, scene._probes, scene._drawings):
            for item in group.values():
                scene.removeItem(item)
            group.clear()
        scene.refresh()
        scene.invalidate(scene.sceneRect())
        self.view.viewport().update()

    # ------------------------------------------------------------- printing and keys
    def print_dialog(self) -> PrintDialog:
        dialog = PrintDialog(self)
        if not self.suppress_dialogs:
            dialog.exec()
        return dialog

    def edit_sheet_info_dialog(self) -> None:
        dialog = SheetSetupDialog(self.circuit.sheet_info, self.scene.content_rect(), self)
        if not self.suppress_dialogs and dialog.exec() == QDialog.Accepted:
            self.apply_sheet_info(dialog.values())

    def apply_sheet_info(self, values: dict[str, str]) -> None:
        self.circuit.set_sheet_info(**values)
        self.act_title_block.setChecked(True)
        self.scene.set_show_title_block(True)
        if sheet_frame(self.circuit.sheet_info):
            self.view.fit_all()

    def show_shortcuts_dialog(self) -> None:
        dialog = shortcuts.ShortcutDialog(self)
        if not self.suppress_dialogs:
            dialog.exec()

    def restore_shortcuts(self) -> None:
        shortcuts.apply(self, shortcuts.load())


__all__ = ["DrawingMixin", "retarget"]
