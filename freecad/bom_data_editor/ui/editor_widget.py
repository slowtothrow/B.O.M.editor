# SPDX-License-Identifier: MIT
"""Main BOM Data Editor floating window widget and window manager."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Dict, List, Optional, Set

from PySide import QtCore, QtGui, QtWidgets

from .._log import log_ignored
from ..engine import BOMEditorEngine
from ..freecad_adapter import BOMDocumentObserver, FreeCADAdapter
from ..models import BOMRow, ColumnSpec
from ..validation import deserialize_rules, serialize_rules
from .dialogs import (
    BulkFillDialog,
    ChangeLogDialog,
    ChangePreviewDialog,
    ColumnManagerDialog,
    ConflictResolutionDialog,
    CSVImportDialog,
    FindReplaceDialog,
    ValidationRulesDialog,
)
from .table_model import BOMFilterProxyModel, BOMQtTableModel


PREF_VALIDATION_RULES = "ValidationRulesJson"
PREF_WINDOW_GEOMETRY = "WindowGeometry"

_MOD_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
_WINDOW_ICON_PATH = os.path.join(_MOD_ROOT, "Resources", "Icons", "BOMDataEditor.svg")


class _EditorDocumentObserver:
    def __init__(self, editor):
        self.editor = editor

    def slotDeletedDocument(self, document) -> None:
        if document is self.editor.adapter.get_active_document():
            self.editor.document_closed()


class BOMTableView(QtWidgets.QTableView):
    """QTableView with spreadsheet-style Copy/Paste (Ctrl+C / Ctrl+V) support."""

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.matches(QtGui.QKeySequence.Copy):
            self.copy_selection_to_clipboard()
            return
        if event.matches(QtGui.QKeySequence.Paste):
            self.paste_from_clipboard()
            return
        super().keyPressEvent(event)

    def copy_selection_to_clipboard(self) -> None:
        indexes = self.selectedIndexes()
        if not indexes:
            return
        rows: Dict[int, Dict[int, str]] = {}
        for idx in indexes:
            val = self.model().data(idx, QtCore.Qt.DisplayRole)
            rows.setdefault(idx.row(), {})[idx.column()] = "" if val is None else str(val)
        lines: List[str] = []
        for r in sorted(rows.keys()):
            cols = rows[r]
            min_c, max_c = min(cols.keys()), max(cols.keys())
            lines.append("\t".join(cols.get(c, "") for c in range(min_c, max_c + 1)))
        QtWidgets.QApplication.clipboard().setText("\n".join(lines))

    def paste_from_clipboard(self) -> None:
        text = QtWidgets.QApplication.clipboard().text()
        if not text:
            return
        selected = self.selectedIndexes()
        if not selected:
            return
        # Top-left selected cell is the anchor for multi-cell paste.
        start_row = min(idx.row() for idx in selected)
        start_col = min(idx.column() for idx in selected)
        model = self.model()
        lines = text.splitlines()

        # If clipboard is a single value and multiple cells are selected, fill all selected cells.
        if len(lines) == 1 and "\t" not in lines[0] and len(selected) > 1:
            val = lines[0]
            for idx in selected:
                if model.flags(idx) & QtCore.Qt.ItemIsEditable:
                    model.setData(idx, val, QtCore.Qt.EditRole)
            return

        for r_off, line in enumerate(lines):
            cells = line.split("\t")
            for c_off, val in enumerate(cells):
                idx = model.index(start_row + r_off, start_col + c_off)
                if idx.isValid() and (model.flags(idx) & QtCore.Qt.ItemIsEditable):
                    model.setData(idx, val, QtCore.Qt.EditRole)


class BOMEditorWidget(QtWidgets.QWidget):
    """Spreadsheet-style BOM Data Editor hosted as a floating, resizable window."""

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None):
        super().__init__(
            parent,
            QtCore.Qt.Window
            | QtCore.Qt.WindowTitleHint
            | QtCore.Qt.WindowSystemMenuHint
            | QtCore.Qt.WindowMinimizeButtonHint
            | QtCore.Qt.WindowMaximizeButtonHint
            | QtCore.Qt.WindowCloseButtonHint,
        )
        self.setObjectName("BOMDataEditorWidget")
        self.setWindowTitle("BOM Data Editor")
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)
        self.setMinimumSize(760, 440)
        if os.path.isfile(_WINDOW_ICON_PATH):
            self.setWindowIcon(QtGui.QIcon(_WINDOW_ICON_PATH))

        import FreeCAD as App

        document = App.ActiveDocument
        if document is None:
            raise RuntimeError("Open a document before opening BOM Data Editor.")
        self.adapter = FreeCADAdapter(doc=document)
        self._document_name = document.Name
        self._document_is_closed = False
        saved_rules = deserialize_rules(
            self.adapter.get_preference(PREF_VALIDATION_RULES, "")
        )
        self.engine = BOMEditorEngine(self.adapter, rules=saved_rules)

        self.table_model = BOMQtTableModel(self.engine, self)
        self.proxy_model = BOMFilterProxyModel(self)
        self.proxy_model.setSourceModel(self.table_model)

        # Two-way live sync observer & debounce timer.
        self._observer: Optional[BOMDocumentObserver] = None
        self._sync_timer = QtCore.QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(250)
        self._sync_timer.timeout.connect(self._on_debounced_model_change)

        self._last_sync_text = "Never"
        self._loaded_doc_name: str = ""
        self._build_ui()
        self._restore_window_geometry()
        self.table_model.dataEdited.connect(self._update_status_bar)

        # Initial load: prefer the BOM selected in the tree, else first BOM in the document.
        self._refresh_bom_selector(prefer_tree_selection=True)
        self.reload_from_model(force_reset=True)
        self._lifecycle_observer = _EditorDocumentObserver(self)
        App.addDocumentObserver(self._lifecycle_observer)

    def _restore_window_geometry(self) -> None:
        encoded = self.adapter.get_preference(PREF_WINDOW_GEOMETRY, "")
        if encoded:
            try:
                raw = QtCore.QByteArray.fromBase64(encoded.encode("ascii"))
                if not raw.isEmpty() and self.restoreGeometry(raw):
                    return
            except Exception as exc:
                log_ignored("restoring window size", exc)
        # Sensible floating window default wide enough for all toolbar controls, clamped to screen.
        default_w, default_h = 1380, 780
        screen = QtGui.QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            default_w = min(default_w, int(avail.width() * 0.92))
            default_h = min(default_h, int(avail.height() * 0.88))
        self.resize(default_w, default_h)

    def _save_window_geometry(self) -> None:
        try:
            encoded = bytes(self.saveGeometry().toBase64()).decode("ascii")
            self.adapter.set_preference(PREF_WINDOW_GEOMETRY, encoded)
        except Exception as exc:
            log_ignored("saving window size", exc)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # Top toolbar row 1: BOM selection & two-way propagation with project file
        bar1 = QtWidgets.QHBoxLayout()
        bar1.setSpacing(4)

        bar1.addWidget(QtWidgets.QLabel("BOM:"))
        self.bom_combo = QtWidgets.QComboBox()
        self.bom_combo.setMinimumWidth(190)
        self.bom_combo.setToolTip(
            "Select a Bill of Materials spreadsheet in the project file to edit in place"
        )
        self.bom_combo.currentIndexChanged.connect(self._on_bom_source_changed)

        self.use_selected_bom_btn = QtWidgets.QPushButton("Use Selected BOM")
        self.use_selected_bom_btn.setToolTip(
            "Load the BOM spreadsheet currently highlighted in FreeCAD's Tree View"
        )
        self.use_selected_bom_btn.clicked.connect(self.load_selected_tree_bom)

        self.update_sheet_btn = QtWidgets.QPushButton("Update Spreadsheet from Manual Edits")
        self.update_sheet_btn.setStyleSheet("font-weight: bold;")
        self.update_sheet_btn.setToolTip(
            "Propagate manual edits made on FreeCAD project elements back into the selected BOM spreadsheet"
        )
        self.update_sheet_btn.clicked.connect(self.update_spreadsheet_from_manual_edits)

        self.refresh_btn = QtWidgets.QPushButton("Refresh")
        self.refresh_btn.setToolTip("Sync changes from FreeCAD model (preserves pending BOM edits)")
        self.refresh_btn.clicked.connect(self.refresh_two_way)

        self.view_mode_combo = QtWidgets.QComboBox()
        self.view_mode_combo.addItem("View: Instances", "instances")
        self.view_mode_combo.addItem("View: Grouped", "grouped")
        self.view_mode_combo.setToolTip("Switch between individual instances and grouped BOM rows (model-only mode)")
        self.view_mode_combo.currentIndexChanged.connect(self._on_view_mode_changed)

        self.columns_btn = QtWidgets.QPushButton("Columns...")
        self.columns_btn.clicked.connect(self.open_column_manager)

        self.find_replace_btn = QtWidgets.QPushButton("Find & Replace...")
        self.find_replace_btn.clicked.connect(self.open_find_replace)

        self.bulk_fill_btn = QtWidgets.QPushButton("Bulk Fill...")
        self.bulk_fill_btn.clicked.connect(lambda: self.open_bulk_fill())

        self.validate_btn = QtWidgets.QPushButton("Validate...")
        self.validate_btn.clicked.connect(self.open_validation_dialog)

        self.csv_menu_btn = QtWidgets.QPushButton("CSV / Export")
        csv_menu = QtWidgets.QMenu(self.csv_menu_btn)
        csv_menu.addAction("Import CSV...", self.import_csv)
        csv_menu.addAction("Export CSV...", self.export_csv)
        csv_menu.addSeparator()
        csv_menu.addAction("Export to New Spreadsheet", self.export_to_spreadsheet)
        self.csv_menu_btn.setMenu(csv_menu)

        self.live_sync_cb = QtWidgets.QCheckBox("Live Sync")
        self.live_sync_cb.setToolTip("Automatically refresh table when FreeCAD model properties change")
        self.live_sync_cb.toggled.connect(self._toggle_live_sync)

        for w in (
            self.bom_combo,
            self.use_selected_bom_btn,
            self.update_sheet_btn,
            self.refresh_btn,
            self.view_mode_combo,
            self.columns_btn,
            self.find_replace_btn,
            self.bulk_fill_btn,
            self.validate_btn,
            self.csv_menu_btn,
            self.live_sync_cb,
        ):
            bar1.addWidget(w)
        bar1.addStretch()
        root.addLayout(bar1)

        # Toolbar row 2: filters + commit / revert / log
        bar2 = QtWidgets.QHBoxLayout()
        bar2.setSpacing(6)

        bar2.addWidget(QtWidgets.QLabel("Search:"))
        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText("Filter rows by any column...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_filters)
        bar2.addWidget(self.search_edit, 2)

        bar2.addWidget(QtWidgets.QLabel("Scope:"))
        self.scope_combo = QtWidgets.QComboBox()
        self.scope_combo.addItem("All Rows", "all")
        self.scope_combo.addItem("Selected in 3D", "selected")
        self.scope_combo.addItem("Pending Edits Only", "dirty")
        self.scope_combo.addItem("Validation Errors", "errors")
        self.scope_combo.addItem("Conflicts Only", "conflicts")
        self.scope_combo.currentIndexChanged.connect(self._apply_filters)
        bar2.addWidget(self.scope_combo)

        bar2.addWidget(QtWidgets.QLabel("Type:"))
        self.type_combo = QtWidgets.QComboBox()
        self.type_combo.addItem("All")
        self.type_combo.currentIndexChanged.connect(self._apply_filters)
        bar2.addWidget(self.type_combo)

        bar2.addWidget(QtWidgets.QLabel("Parent:"))
        self.parent_combo = QtWidgets.QComboBox()
        self.parent_combo.addItem("All")
        self.parent_combo.currentIndexChanged.connect(self._apply_filters)
        bar2.addWidget(self.parent_combo)

        bar2.addStretch()

        self.dry_run_btn = QtWidgets.QPushButton("Dry Run")
        self.dry_run_btn.setToolTip("Inspect all pending writes without modifying the model")
        self.dry_run_btn.clicked.connect(lambda: self.preview_and_commit(dry_run_only=True))

        self.commit_btn = QtWidgets.QPushButton("Preview & Commit (0)")
        self.commit_btn.setStyleSheet("font-weight: bold;")
        self.commit_btn.clicked.connect(lambda: self.preview_and_commit(dry_run_only=False))

        self.revert_btn = QtWidgets.QPushButton("Revert All")
        self.revert_btn.clicked.connect(self.revert_all)

        self.log_btn = QtWidgets.QPushButton("Change Log")
        self.log_btn.clicked.connect(self.open_change_log)

        for w in (self.dry_run_btn, self.commit_btn, self.revert_btn, self.log_btn):
            bar2.addWidget(w)
        root.addLayout(bar2)

        # Main table
        self.table = BOMTableView()
        self.table.setModel(self.proxy_model)
        self.table.setSortingEnabled(True)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectItems)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._open_context_menu)
        self.table.doubleClicked.connect(self._on_double_click)
        self.table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.table, 1)

        # Status bar
        status_layout = QtWidgets.QHBoxLayout()
        self.status_label = QtWidgets.QLabel("Ready")
        self.legend_label = QtWidgets.QLabel(
            "Colors: Amber=Pending | Blue=Manual Model Edit | Purple=Link Override | Orange=Qty Override | Red=Error/Conflict"
        )
        self.legend_label.setStyleSheet("color: gray; font-size: 11px;")
        self.legend_label.setWordWrap(True)
        status_layout.addWidget(self.status_label, 1)
        status_layout.addWidget(self.legend_label)
        root.addLayout(status_layout)

    # ------------------------------------------------------------------
    # BOM spreadsheet selection & data loading
    # ------------------------------------------------------------------
    def _refresh_bom_selector(
        self,
        prefer_tree_selection: bool = False,
        target_sheet_name: Optional[str] = None,
    ) -> None:
        sheets = self.adapter.list_bom_spreadsheets()
        prev_choice = (
            target_sheet_name
            if target_sheet_name is not None
            else str(self.bom_combo.currentData() or "")
        )
        selected_sheet = self.adapter.get_selected_bom_spreadsheet() if prefer_tree_selection else None
        selected_name = getattr(selected_sheet, "Name", "") if selected_sheet is not None else ""

        self.bom_combo.blockSignals(True)
        self.bom_combo.clear()
        for sh in sheets:
            sh_name = getattr(sh, "Name", "")
            sh_label = getattr(sh, "Label", sh_name)
            kind = "Assembly BOM" if getattr(sh, "TypeId", "") == "Assembly::BomObject" else "Spreadsheet"
            owner_lbl = self.adapter.get_bom_owning_assembly_label(sh)
            display = f"{owner_lbl} / {sh_label} ({kind})" if owner_lbl else f"{sh_label} ({kind})"
            self.bom_combo.addItem(display, sh_name)
        self.bom_combo.addItem("All Document Objects (No BOM Sheet)", "")

        chosen_idx = -1
        if selected_name:
            chosen_idx = self.bom_combo.findData(selected_name)
        if chosen_idx < 0 and prev_choice:
            chosen_idx = self.bom_combo.findData(prev_choice)
        if chosen_idx < 0:
            chosen_idx = 0  # First BOM spreadsheet if any exist, else All Document Objects
        self.bom_combo.setCurrentIndex(chosen_idx)
        self.bom_combo.blockSignals(False)

    def _on_bom_source_changed(self) -> None:
        self.reload_from_model(force_reset=False)

    def load_selected_tree_bom(self, silent_if_none: bool = False) -> bool:
        """Switch the editor to the BOM spreadsheet currently selected in FreeCAD's Tree View."""
        selected = self.adapter.get_selected_bom_spreadsheet()
        if selected is None:
            if not silent_if_none:
                QtWidgets.QMessageBox.information(
                    self,
                    "BOM Data Editor",
                    "Select a Bill of Materials or Spreadsheet object in the Tree View first, "
                    "or choose one from the BOM dropdown.",
                )
            return False

        sheet_name = getattr(selected, "Name", "")
        self._refresh_bom_selector(target_sheet_name=sheet_name)
        self.reload_from_model(force_reset=True)
        return True

    def reload_from_model(self, force_reset: bool = True) -> None:
        if not force_reset and self.engine.dirty_cell_count() > 0:
            reply = QtWidgets.QMessageBox.question(
                self,
                "Discard Pending Edits?",
                f"You have {self.engine.dirty_cell_count()} uncommitted edit(s). "
                "Reloading will discard them. Continue?",
            )
            if reply != QtWidgets.QMessageBox.Yes:
                # Restore combo to match currently active engine source.
                self.bom_combo.blockSignals(True)
                idx = self.bom_combo.findData(self.engine.active_bom_sheet_name or "")
                if idx >= 0:
                    self.bom_combo.setCurrentIndex(idx)
                self.bom_combo.blockSignals(False)
                return

        doc = self.adapter.get_active_document()
        self._loaded_doc_name = getattr(doc, "Name", "") if doc is not None else ""
        sheet_name = str(self.bom_combo.currentData() or "")

        if sheet_name:
            self.engine.load_from_bom_spreadsheet(sheet_name)
        else:
            mode = str(self.view_mode_combo.currentData() or "instances")
            self.engine.load(view_mode=mode)

        is_bom_mode = bool(self.engine.active_bom_sheet_name)
        self.view_mode_combo.setEnabled(not is_bom_mode)
        self.update_sheet_btn.setEnabled(is_bom_mode)

        self.table_model.reset_model()
        self._apply_column_widths()
        self._populate_filter_dropdowns()
        self._last_sync_text = datetime.now().strftime("%H:%M:%S")
        self._update_status_bar()

    def update_spreadsheet_from_manual_edits(self) -> None:
        """Propagate manual edits on FreeCAD project elements back into the active BOM spreadsheet."""
        if not self.engine.active_bom_sheet_name:
            QtWidgets.QMessageBox.information(
                self,
                "Update Spreadsheet from Manual Edits",
                "Select a BOM spreadsheet first (from the Tree View or the BOM dropdown) "
                "to propagate manual model edits into it.",
            )
            return

        if self._observer is not None:
            self._observer.set_suppressed(True)
        try:
            updated, errors, conflicts, details = self.engine.update_spreadsheet_from_manual_edits()
        finally:
            if self._observer is not None:
                self._observer.set_suppressed(False)

        if conflicts:
            dlg = ConflictResolutionDialog(conflicts, self)
            if dlg.exec():
                self.engine.resolve_conflicts(conflicts)
                # Re-run to push any resolutions where user chose 'keep_model'.
                if self._observer is not None:
                    self._observer.set_suppressed(True)
                try:
                    more_updated, more_errors, _, more_details = (
                        self.engine.update_spreadsheet_from_manual_edits()
                    )
                finally:
                    if self._observer is not None:
                        self._observer.set_suppressed(False)
                updated += more_updated
                errors.extend(more_errors)
                details.extend(more_details)

        self.table_model.notify_all_changed()
        self._last_sync_text = datetime.now().strftime("%H:%M:%S")
        self._update_status_bar()

        sheet = self.adapter.get_bom_spreadsheet(self.engine.active_bom_sheet_name)
        sheet_label = getattr(sheet, "Label", self.engine.active_bom_sheet_name) if sheet else self.engine.active_bom_sheet_name

        if errors:
            QtWidgets.QMessageBox.warning(
                self,
                "Update Spreadsheet from Manual Edits",
                f"Updated {updated} cell(s) in '{sheet_label}', with {len(errors)} error(s):\n\n"
                + "\n".join(errors[:15]),
            )
        elif updated > 0:
            preview_lines = [
                f"  • {addr} ({lbl}): '{old}' → '{new}'"
                for addr, lbl, old, new in details[:12]
            ]
            if len(details) > 12:
                preview_lines.append(f"  ... and {len(details) - 12} more")
            self.status_label.setText(
                f"Updated {updated} cell(s) in '{sheet_label}' from manual model edits (Ctrl+Z to undo)."
            )
            QtWidgets.QMessageBox.information(
                self,
                "Spreadsheet Updated",
                f"Updated {updated} cell(s) in '{sheet_label}' from manual edits:\n\n"
                + "\n".join(preview_lines),
            )
        else:
            self.status_label.setText(
                f"'{sheet_label}' is already up to date with manual model edits."
            )

    def refresh_two_way(self) -> None:
        """Pull latest values from FreeCAD model; prompt if any conflicts arise."""
        doc = self.adapter.get_active_document()
        current_doc_name = getattr(doc, "Name", "") if doc is not None else ""
        if current_doc_name != self._loaded_doc_name or not self.engine.rows:
            self._refresh_bom_selector(prefer_tree_selection=True)
            self.reload_from_model(force_reset=True)
            return

        conflicts = self.engine.refresh_from_model()
        self.table_model.notify_all_changed()
        self._last_sync_text = datetime.now().strftime("%H:%M:%S")
        self._update_status_bar()

        if conflicts:
            dlg = ConflictResolutionDialog(conflicts, self)
            if dlg.exec():
                self.engine.resolve_conflicts(conflicts)
                self.table_model.notify_all_changed()
                self._update_status_bar()

    def _on_view_mode_changed(self) -> None:
        if self.engine.dirty_cell_count() > 0:
            reply = QtWidgets.QMessageBox.question(
                self,
                "Switch View Mode?",
                "Switching between Instances and Grouped mode reloads the table "
                "and discards uncommitted edits. Continue?",
            )
            if reply != QtWidgets.QMessageBox.Yes:
                self.view_mode_combo.blockSignals(True)
                prev_idx = 0 if self.engine.view_mode == "instances" else 1
                self.view_mode_combo.setCurrentIndex(prev_idx)
                self.view_mode_combo.blockSignals(False)
                return
        self.reload_from_model(force_reset=True)

    def _apply_column_widths(self) -> None:
        for i, col in enumerate(self.engine.visible_columns()):
            self.table.setColumnWidth(i, col.width)

    def _populate_filter_dropdowns(self) -> None:
        types = sorted({r.primary_ref.short_type for r in self.engine.rows})
        parents = sorted(
            {
                ref.parent_label or "(Root)"
                for r in self.engine.rows
                for ref in r.object_refs
            }
        )

        self.type_combo.blockSignals(True)
        prev_type = self.type_combo.currentText()
        self.type_combo.clear()
        self.type_combo.addItem("All")
        for t in types:
            self.type_combo.addItem(t)
        idx = self.type_combo.findText(prev_type)
        if idx >= 0:
            self.type_combo.setCurrentIndex(idx)
        self.type_combo.blockSignals(False)

        self.parent_combo.blockSignals(True)
        prev_parent = self.parent_combo.currentText()
        self.parent_combo.clear()
        self.parent_combo.addItem("All")
        for p in parents:
            self.parent_combo.addItem(p)
        idx = self.parent_combo.findText(prev_parent)
        if idx >= 0:
            self.parent_combo.setCurrentIndex(idx)
        self.parent_combo.blockSignals(False)

    def _apply_filters(self) -> None:
        scope = str(self.scope_combo.currentData() or "all")
        selected_refs = (
            self.adapter.get_selected_ref_ids() if scope == "selected" else set()
        )
        self.proxy_model.set_filters(
            search_text=self.search_edit.text(),
            scope_mode=scope,
            type_filter=self.type_combo.currentText(),
            parent_filter=self.parent_combo.currentText(),
            selected_ref_ids=selected_refs,
        )
        self._update_status_bar()

    def _update_status_bar(self) -> None:
        visible_rows = self.proxy_model.rowCount()
        total_rows = len(self.engine.rows)
        total_objs = sum(len(r.object_refs) for r in self.engine.rows)
        dirty = self.engine.dirty_cell_count()
        issues = len(self.engine.last_validation_issues)
        conflicts = sum(1 for r in self.engine.rows if r.has_conflict)

        doc = self.adapter.get_active_document()
        doc_name = getattr(doc, "Label", None) or getattr(doc, "Name", "No Document")
        bom_tag = ""
        if self.engine.active_bom_sheet_name:
            sh = self.adapter.get_bom_spreadsheet(self.engine.active_bom_sheet_name)
            sh_label = getattr(sh, "Label", self.engine.active_bom_sheet_name) if sh else self.engine.active_bom_sheet_name
            bom_tag = f" | BOM: {sh_label}"

        self.commit_btn.setText(f"Preview & Commit ({dirty})")
        self.commit_btn.setEnabled(dirty > 0)
        self.dry_run_btn.setEnabled(dirty > 0)
        self.revert_btn.setEnabled(dirty > 0)
        self.update_sheet_btn.setEnabled(bool(self.engine.active_bom_sheet_name))

        title_parts = ["BOM Data Editor"]
        if doc_name and doc_name != "No Document":
            title_parts.append(str(doc_name))
        if self.engine.active_bom_sheet_name:
            title_parts.append(str(sh_label))
        title = " - ".join(title_parts)
        if dirty > 0:
            title += " *"
        self.setWindowTitle(title)

        self.status_label.setText(
            f"Doc: {doc_name}{bom_tag} | Showing {visible_rows}/{total_rows} rows ({total_objs} objects) "
            f"| Pending: {dirty} | Issues: {issues} | Conflicts: {conflicts} "
            f"| Last sync: {self._last_sync_text}"
        )

    # ------------------------------------------------------------------
    # Row/column selection helpers
    # ------------------------------------------------------------------
    def _visible_row_ids(self) -> Set[str]:
        ids: Set[str] = set()
        for r in range(self.proxy_model.rowCount()):
            src = self.proxy_model.mapToSource(self.proxy_model.index(r, 0))
            row = self.table_model.row_at(src.row())
            if row is not None:
                ids.add(row.row_id)
        return ids

    def _selected_row_ids(self) -> Set[str]:
        ids: Set[str] = set()
        for idx in self.table.selectedIndexes():
            src = self.proxy_model.mapToSource(idx)
            row = self.table_model.row_at(src.row())
            if row is not None:
                ids.add(row.row_id)
        return ids

    # ------------------------------------------------------------------
    # Interactive operations
    # ------------------------------------------------------------------
    def open_find_replace(self) -> None:
        dlg = FindReplaceDialog(
            self.engine,
            visible_row_ids=self._visible_row_ids(),
            selected_row_ids=self._selected_row_ids(),
            parent=self,
        )
        if dlg.exec():
            self.table_model.notify_all_changed()

    def open_bulk_fill(self, initial_column_key: Optional[str] = None) -> None:
        dlg = BulkFillDialog(
            self.engine,
            visible_row_ids=self._visible_row_ids(),
            selected_row_ids=self._selected_row_ids(),
            initial_column_key=initial_column_key,
            parent=self,
        )
        if dlg.exec():
            self.table_model.notify_all_changed()

    def open_validation_dialog(self) -> None:
        dlg = ValidationRulesDialog(self.engine, self)
        if dlg.exec():
            self.adapter.set_preference(
                PREF_VALIDATION_RULES, serialize_rules(self.engine.rules)
            )
            self.table_model.notify_all_changed()

    def open_column_manager(self) -> None:
        dlg = ColumnManagerDialog(self.engine, self)
        if dlg.exec():
            self.table_model.reset_model()
            self._apply_column_widths()
            self._update_status_bar()

    def open_change_log(self) -> None:
        dlg = ChangeLogDialog(self.engine.change_log, self)
        dlg.exec()

    def preview_and_commit(self, dry_run_only: bool = False) -> None:
        changes, conflicts = self.engine.build_pending_changes()
        if not changes:
            QtWidgets.QMessageBox.information(
                self, "BOM Data Editor", "There are no pending changes to apply."
            )
            return

        if conflicts and not dry_run_only:
            cdlg = ConflictResolutionDialog(conflicts, self)
            if not cdlg.exec():
                return
            self.engine.resolve_conflicts(conflicts)
            changes, _ = self.engine.build_pending_changes()
            if not changes:
                self.table_model.notify_all_changed()
                return

        dlg = ChangePreviewDialog(changes, dry_run_only=dry_run_only, parent=self)
        if not dlg.exec() or dry_run_only:
            return

        # Suppress live-sync observer while we write our own transaction.
        if self._observer is not None:
            self._observer.set_suppressed(True)
        try:
            applied, _applied_changes, errors = self.engine.commit_changes(
                dry_run=False,
                transaction_name=f"BOM Data Editor: {len(changes)} edit(s)",
            )
        finally:
            if self._observer is not None:
                self._observer.set_suppressed(False)

        self.table_model.notify_all_changed()
        self._last_sync_text = datetime.now().strftime("%H:%M:%S")
        self._update_status_bar()

        if errors:
            QtWidgets.QMessageBox.warning(
                self,
                "BOM Commit Completed with Warnings",
                f"Applied {applied} change(s), with {len(errors)} warning(s):\n\n"
                + "\n".join(errors[:15]),
            )
        else:
            self.status_label.setText(
                f"Committed {applied} change(s) to FreeCAD model (Ctrl+Z to undo)."
            )

    def revert_all(self) -> None:
        count = self.engine.dirty_cell_count()
        if count == 0:
            return
        reply = QtWidgets.QMessageBox.question(
            self,
            "Revert Pending Edits",
            f"Discard all {count} uncommitted edit(s)?",
        )
        if reply == QtWidgets.QMessageBox.Yes:
            self.engine.revert_all()
            self.table_model.notify_all_changed()

    def export_csv(self) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export BOM to CSV", "bom_data.csv", "CSV Files (*.csv)"
        )
        if not path:
            return
        count = self.engine.export_csv_file(path, row_ids=self._visible_row_ids())
        QtWidgets.QMessageBox.information(
            self,
            "CSV Export",
            f"Exported {count} row(s) to:\n{path}\n\n"
            "Keep the '_RefId' column intact to round-trip edits back into FreeCAD.",
        )

    def import_csv(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Import BOM from CSV", "", "CSV Files (*.csv)"
        )
        if not path:
            return
        result = self.engine.preview_csv_import_file(path)
        dlg = CSVImportDialog(result, self)
        if dlg.exec():
            staged = self.engine.apply_csv_import(result.changes)
            self.table_model.notify_all_changed()
            self.status_label.setText(
                f"Staged {staged} change(s) from CSV. Click 'Preview & Commit' to write to model."
            )

    def export_to_spreadsheet(self) -> None:
        ok, msg = self.engine.sync_to_spreadsheet("BOM_Edited")
        if ok:
            QtWidgets.QMessageBox.information(self, "Spreadsheet Sync", msg)
        else:
            QtWidgets.QMessageBox.warning(self, "Spreadsheet Sync", msg)

    # ------------------------------------------------------------------
    # 3D view selection & context menu
    # ------------------------------------------------------------------
    def _on_double_click(self, proxy_index: QtCore.QModelIndex) -> None:
        src = self.proxy_model.mapToSource(proxy_index)
        col = self.table_model.column_at(src.column())
        row = self.table_model.row_at(src.row())
        if row is None or col is None:
            return
        # Double-clicking a read-only/derived cell selects and zooms to the object in 3D view.
        cell = row.cells.get(col.key)
        if cell is not None and cell.is_read_only:
            self.adapter.select_objects(row.object_refs, fit_view=True)

    def _open_context_menu(self, pos: QtCore.QPoint) -> None:
        proxy_idx = self.table.indexAt(pos)
        if not proxy_idx.isValid():
            return
        src = self.proxy_model.mapToSource(proxy_idx)
        row = self.table_model.row_at(src.row())
        col = self.table_model.column_at(src.column())
        if row is None or col is None:
            return
        cell = row.cells.get(col.key)

        menu = QtWidgets.QMenu(self)
        act_select = menu.addAction("Select Object(s) in 3D View")
        act_zoom = menu.addAction("Select & Zoom to Object(s)")
        menu.addSeparator()

        act_override_qty = None
        act_clear_qty = None
        if col.key == "Quantity":
            act_override_qty = menu.addAction("Override Derived Quantity...")
            if cell is not None and cell.is_override:
                act_clear_qty = menu.addAction("Clear Quantity Override")
            menu.addSeparator()

        act_revert = None
        if cell is not None and cell.is_dirty:
            act_revert = menu.addAction("Revert Cell")

        act_bulk = None
        if col.editable:
            act_bulk = menu.addAction(f"Bulk Fill Column '{col.label}'...")

        act_copy = menu.addAction("Copy Selection (Ctrl+C)")

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == act_select:
            self.adapter.select_objects(row.object_refs, fit_view=False)
        elif chosen == act_zoom:
            self.adapter.select_objects(row.object_refs, fit_view=True)
        elif chosen == act_override_qty:
            try:
                current_qty = int(str(cell.current_value))
            except (TypeError, ValueError):
                current_qty = int(row.derived_quantity)
            val, ok = QtWidgets.QInputDialog.getInt(
                self,
                "Override Quantity",
                f"Derived quantity is {row.derived_quantity}.\n"
                "Enter explicit override (saved as QuantityOverride in BOM group):",
                current_qty,
                0,
                999999,
            )
            if ok:
                self.engine.override_quantity(row.row_id, val)
                self.table_model.notify_all_changed()
        elif chosen == act_clear_qty:
            self.engine.clear_quantity_override(row.row_id)
            self.table_model.notify_all_changed()
        elif chosen == act_revert:
            self.engine.revert_cell(row.row_id, col.key)
            self.table_model.notify_all_changed()
        elif chosen == act_bulk:
            self.open_bulk_fill(initial_column_key=col.key)
        elif chosen == act_copy:
            self.table.copy_selection_to_clipboard()

    # ------------------------------------------------------------------
    # Two-way live sync lifecycle
    # ------------------------------------------------------------------
    def _toggle_live_sync(self, enabled: bool) -> None:
        try:
            import FreeCAD as App  # type: ignore
        except Exception:
            return

        if enabled:
            if self._observer is None:
                self._observer = BOMDocumentObserver(self._schedule_live_sync)
                App.addDocumentObserver(self._observer)
        else:
            if self._observer is not None:
                try:
                    App.removeDocumentObserver(self._observer)
                except Exception as exc:
                    log_ignored("stopping live sync", exc)
                self._observer = None

    def _schedule_live_sync(self, _reason: str) -> None:
        self._sync_timer.start()

    def _on_debounced_model_change(self) -> None:
        if not self._document_is_closed:
            self.refresh_two_way()

    def document_closed(self) -> None:
        self._document_is_closed = True
        self._sync_timer.stop()
        self._toggle_live_sync(False)
        self.setEnabled(False)
        self.setWindowTitle(f"BOM Data Editor - {self._document_name} (closed)")
        self.status_label.setText(
            "The source document was closed. This editor cannot write to another document."
        )
        if _EDITORS.get(self._document_name) is self:
            del _EDITORS[self._document_name]

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        import FreeCAD as App

        dirty = self.engine.dirty_cell_count()
        if dirty > 0 and not self._document_is_closed:
            choice = QtWidgets.QMessageBox.question(
                self,
                "Uncommitted BOM Changes",
                f"You have {dirty} uncommitted edit(s).\n"
                "Do you want to preview & commit them before closing?",
                QtWidgets.QMessageBox.Save
                | QtWidgets.QMessageBox.Discard
                | QtWidgets.QMessageBox.Cancel,
            )
            if choice == QtWidgets.QMessageBox.Cancel:
                event.ignore()
                return
            if choice == QtWidgets.QMessageBox.Save:
                self.preview_and_commit(dry_run_only=False)
                if self.engine.dirty_cell_count() > 0:
                    event.ignore()
                    return

        self._save_window_geometry()
        self._toggle_live_sync(False)
        App.removeDocumentObserver(self._lifecycle_observer)
        if _EDITORS.get(self._document_name) is self:
            del _EDITORS[self._document_name]
        super().closeEvent(event)


_EDITORS: Dict[str, BOMEditorWidget] = {}


def get_active_editor() -> Optional[BOMEditorWidget]:
    import FreeCAD as App

    document = App.ActiveDocument
    if document is None:
        return None
    editor = _EDITORS.get(document.Name)
    if editor is not None:
        try:
            editor.objectName()
            return editor
        except RuntimeError:
            del _EDITORS[document.Name]
    return None


def open_or_focus_editor(load_selected_bom: bool = False) -> BOMEditorWidget:
    """Open or focus the editor belonging to the active document."""

    existing = get_active_editor()
    if existing is not None:
        existing.setWindowState(
            (existing.windowState() & ~QtCore.Qt.WindowMinimized)
            | QtCore.Qt.WindowActive
        )
        existing.show()
        existing.raise_()
        existing.activateWindow()
        if load_selected_bom:
            selected_bom = existing.adapter.get_selected_bom_spreadsheet()
            if selected_bom is not None:
                sel_name = getattr(selected_bom, "Name", "")
                if sel_name != existing.engine.active_bom_sheet_name:
                    existing.load_selected_tree_bom(silent_if_none=True)
            elif not existing.engine.rows:
                existing._refresh_bom_selector(prefer_tree_selection=True)
                existing.reload_from_model(force_reset=True)
        return existing

    import FreeCADGui as Gui

    mw = Gui.getMainWindow()

    editor = BOMEditorWidget(mw)
    editor.show()
    editor.raise_()
    editor.activateWindow()

    _EDITORS[editor._document_name] = editor
    return editor
