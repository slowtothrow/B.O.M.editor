# SPDX-License-Identifier: MIT
"""Dialogs for Find & Replace, Bulk Fill, Change Preview, Conflicts, Validation, Columns, CSV, and Change Log."""

from __future__ import annotations

import csv
from typing import List, Optional, Sequence, Set

from PySide import QtCore, QtGui, QtWidgets

from ..engine import BOMEditorEngine, CSVImportResult
from ..models import (
    BulkFillPreviewItem,
    ChangeLogEntry,
    FindMatch,
    PendingChange,
    SyncConflict,
    ValidationRule,
)


def _make_readonly_item(text: str) -> QtWidgets.QTableWidgetItem:
    item = QtWidgets.QTableWidgetItem(str(text))
    item.setFlags(item.flags() & ~QtCore.Qt.ItemIsEditable)
    return item


class FindReplaceDialog(QtWidgets.QDialog):
    """Scoped Find & Replace with live match preview (dry-run before applying)."""

    def __init__(
        self,
        engine: BOMEditorEngine,
        visible_row_ids: Set[str],
        selected_row_ids: Set[str],
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        super().__init__(parent)
        self.engine = engine
        self.visible_row_ids = visible_row_ids
        self.selected_row_ids = selected_row_ids
        self.matches: List[FindMatch] = []

        self.setWindowTitle("BOM Find & Replace")
        self.resize(760, 500)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)

        form = QtWidgets.QGridLayout()
        form.addWidget(QtWidgets.QLabel("Find:"), 0, 0)
        self.find_edit = QtWidgets.QLineEdit()
        self.find_edit.setPlaceholderText("Text or regex to search for...")
        form.addWidget(self.find_edit, 0, 1, 1, 3)

        form.addWidget(QtWidgets.QLabel("Replace with:"), 1, 0)
        self.replace_edit = QtWidgets.QLineEdit()
        self.replace_edit.setPlaceholderText("Replacement text...")
        form.addWidget(self.replace_edit, 1, 1, 1, 3)

        form.addWidget(QtWidgets.QLabel("Column:"), 2, 0)
        self.column_combo = QtWidgets.QComboBox()
        self.column_combo.addItem("All Visible Editable Columns", None)
        for col in self.engine.visible_columns():
            if col.editable:
                self.column_combo.addItem(col.label, col.key)
        form.addWidget(self.column_combo, 2, 1)

        form.addWidget(QtWidgets.QLabel("Scope:"), 2, 2)
        self.scope_combo = QtWidgets.QComboBox()
        self.scope_combo.addItem(
            f"All Visible Rows ({len(self.visible_row_ids)})", "visible"
        )
        self.scope_combo.addItem(
            f"Selected Rows ({len(self.selected_row_ids)})", "selected"
        )
        if self.selected_row_ids:
            self.scope_combo.setCurrentIndex(1)
        form.addWidget(self.scope_combo, 2, 3)

        opts_layout = QtWidgets.QHBoxLayout()
        self.case_cb = QtWidgets.QCheckBox("Case sensitive")
        self.whole_cb = QtWidgets.QCheckBox("Whole field match")
        self.regex_cb = QtWidgets.QCheckBox("Use regex")
        opts_layout.addWidget(self.case_cb)
        opts_layout.addWidget(self.whole_cb)
        opts_layout.addWidget(self.regex_cb)
        opts_layout.addStretch()

        self.preview_btn = QtWidgets.QPushButton("Preview Matches (Dry Run)")
        self.preview_btn.clicked.connect(self._run_preview)
        opts_layout.addWidget(self.preview_btn)

        layout.addLayout(form)
        layout.addLayout(opts_layout)

        self.status_label = QtWidgets.QLabel("Enter search text and click Preview Matches.")
        layout.addWidget(self.status_label)

        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Object", "Column", "Current Value", "New Value"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch()
        self.apply_btn = QtWidgets.QPushButton("Apply to Edit Buffer")
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._apply)
        cancel_btn = QtWidgets.QPushButton("Close")
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(self.apply_btn)
        buttons.addWidget(cancel_btn)
        layout.addLayout(buttons)

        self.find_edit.returnPressed.connect(self._run_preview)
        self.replace_edit.returnPressed.connect(self._run_preview)

    def _run_preview(self) -> None:
        find_text = self.find_edit.text()
        if not find_text:
            self.status_label.setText("Please enter search text.")
            return

        col_key = self.column_combo.currentData()
        col_keys = [col_key] if col_key else None
        scope = self.scope_combo.currentData()
        row_ids = self.selected_row_ids if scope == "selected" else self.visible_row_ids

        try:
            self.matches = self.engine.preview_find_replace(
                find_text=find_text,
                replace_text=self.replace_edit.text(),
                column_keys=col_keys,
                row_ids=row_ids,
                case_sensitive=self.case_cb.isChecked(),
                whole_field=self.whole_cb.isChecked(),
                use_regex=self.regex_cb.isChecked(),
            )
        except Exception as exc:
            self.status_label.setText(f"Invalid pattern: {exc}")
            self.matches = []
            self.apply_btn.setEnabled(False)
            return

        self.table.setRowCount(len(self.matches))
        for i, m in enumerate(self.matches):
            self.table.setItem(i, 0, _make_readonly_item(m.obj_label))
            self.table.setItem(i, 1, _make_readonly_item(m.column_label))
            self.table.setItem(i, 2, _make_readonly_item(m.old_value))
            self.table.setItem(i, 3, _make_readonly_item(m.new_value))

        self.table.resizeColumnsToContents()
        self.status_label.setText(
            f"Dry run found {len(self.matches)} replacement(s)."
        )
        self.apply_btn.setEnabled(len(self.matches) > 0)

    def _apply(self) -> None:
        if not self.matches:
            return
        self.engine.apply_find_replace(self.matches)
        self.accept()


class BulkFillDialog(QtWidgets.QDialog):
    """Bulk fill a column across selected or visible rows with dry-run preview."""

    def __init__(
        self,
        engine: BOMEditorEngine,
        visible_row_ids: Set[str],
        selected_row_ids: Set[str],
        initial_column_key: Optional[str] = None,
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        super().__init__(parent)
        self.engine = engine
        self.visible_row_ids = visible_row_ids
        self.selected_row_ids = selected_row_ids
        self.preview_items: List[BulkFillPreviewItem] = []

        self.setWindowTitle("BOM Bulk Fill")
        self.resize(740, 480)
        self._build_ui(initial_column_key)

    def _build_ui(self, initial_column_key: Optional[str]) -> None:
        layout = QtWidgets.QVBoxLayout(self)

        form = QtWidgets.QGridLayout()
        form.addWidget(QtWidgets.QLabel("Target Column:"), 0, 0)
        self.column_combo = QtWidgets.QComboBox()
        init_idx = 0
        for idx, col in enumerate(c for c in self.engine.visible_columns() if c.editable):
            self.column_combo.addItem(col.label, col.key)
            if initial_column_key and col.key == initial_column_key:
                init_idx = idx
        self.column_combo.setCurrentIndex(init_idx)
        form.addWidget(self.column_combo, 0, 1)

        form.addWidget(QtWidgets.QLabel("Scope:"), 0, 2)
        self.scope_combo = QtWidgets.QComboBox()
        self.scope_combo.addItem(
            f"All Visible Rows ({len(self.visible_row_ids)})", "visible"
        )
        self.scope_combo.addItem(
            f"Selected Rows ({len(self.selected_row_ids)})", "selected"
        )
        if self.selected_row_ids:
            self.scope_combo.setCurrentIndex(1)
        form.addWidget(self.scope_combo, 0, 3)

        form.addWidget(QtWidgets.QLabel("Value / Template:"), 1, 0)
        self.value_edit = QtWidgets.QLineEdit()
        self.value_edit.setPlaceholderText(
            "Literal value or tokens: {Index}, {Label}, {Parent}, {Type}"
        )
        form.addWidget(self.value_edit, 1, 1, 1, 3)

        opts = QtWidgets.QHBoxLayout()
        self.only_blank_cb = QtWidgets.QCheckBox("Only fill blank cells (preserve existing values)")
        self.only_blank_cb.setChecked(True)
        opts.addWidget(self.only_blank_cb)
        opts.addStretch()

        preview_btn = QtWidgets.QPushButton("Preview Fill (Dry Run)")
        preview_btn.clicked.connect(self._run_preview)
        opts.addWidget(preview_btn)

        layout.addLayout(form)
        layout.addLayout(opts)

        self.status_label = QtWidgets.QLabel(
            "Supports tokens: {Index}, {Label}, {Parent}, {Type}. Click Preview Fill to inspect."
        )
        layout.addWidget(self.status_label)

        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Object", "Current Value", "New Value", "Status"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch()
        self.apply_btn = QtWidgets.QPushButton("Apply to Edit Buffer")
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._apply)
        cancel_btn = QtWidgets.QPushButton("Close")
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(self.apply_btn)
        buttons.addWidget(cancel_btn)
        layout.addLayout(buttons)

        self.value_edit.returnPressed.connect(self._run_preview)

    def _run_preview(self) -> None:
        col_key = self.column_combo.currentData()
        if not col_key:
            return
        scope = self.scope_combo.currentData()
        row_ids = self.selected_row_ids if scope == "selected" else self.visible_row_ids

        self.preview_items = self.engine.preview_bulk_fill(
            column_key=col_key,
            value_template=self.value_edit.text(),
            row_ids=row_ids,
            only_blank=self.only_blank_cb.isChecked(),
        )

        self.table.setRowCount(len(self.preview_items))
        will_fill = 0
        for i, item in enumerate(self.preview_items):
            self.table.setItem(i, 0, _make_readonly_item(item.obj_label))
            self.table.setItem(i, 1, _make_readonly_item(item.old_value))
            self.table.setItem(i, 2, _make_readonly_item(item.new_value))
            status = item.skipped_reason if item.skipped_reason else "Will Fill"
            if not item.skipped_reason:
                will_fill += 1
            self.table.setItem(i, 3, _make_readonly_item(status))

        self.table.resizeColumnsToContents()
        skipped = len(self.preview_items) - will_fill
        self.status_label.setText(
            f"Dry run: {will_fill} cell(s) will be filled, {skipped} skipped."
        )
        self.apply_btn.setEnabled(will_fill > 0)

    def _apply(self) -> None:
        self.engine.apply_bulk_fill(self.preview_items)
        self.accept()


class ChangePreviewDialog(QtWidgets.QDialog):
    """Shows every pending write to FreeCAD objects before committing."""

    def __init__(
        self,
        changes: Sequence[PendingChange],
        dry_run_only: bool = False,
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(
            "BOM Dry-Run Preview" if dry_run_only else "Preview & Commit BOM Changes"
        )
        self.resize(860, 520)

        layout = QtWidgets.QVBoxLayout(self)

        new_props = sum(1 for c in changes if c.will_create_property)
        link_overrides = sum(1 for c in changes if c.is_link_local)
        qty_overrides = sum(1 for c in changes if c.is_override)
        conflicts = sum(1 for c in changes if c.conflict_model_value is not None)

        summary = (
            f"<b>{len(changes)}</b> property write(s) queued "
            f"| New BOM properties: <b>{new_props}</b> "
            f"| Link-local overrides: <b>{link_overrides}</b> "
            f"| Qty overrides: <b>{qty_overrides}</b>"
        )
        if conflicts:
            summary += f" | <span style='color:#c62828'><b>Conflicts: {conflicts}</b></span>"
        layout.addWidget(QtWidgets.QLabel(summary))

        table = QtWidgets.QTableWidget(len(changes), 6)
        table.setHorizontalHeaderLabels(
            ["Object", "Internal Ref", "Property", "Old Value", "New Value", "Action"]
        )
        table.setAlternatingRowColors(True)

        for i, ch in enumerate(changes):
            table.setItem(i, 0, _make_readonly_item(ch.obj_label))
            table.setItem(i, 1, _make_readonly_item(ch.ref.ref_id))
            table.setItem(i, 2, _make_readonly_item(ch.prop_name))
            table.setItem(i, 3, _make_readonly_item(ch.old_value))
            table.setItem(i, 4, _make_readonly_item(ch.new_value))
            action_item = _make_readonly_item(ch.action_summary)
            if ch.conflict_model_value is not None:
                action_item.setBackground(QtGui.QColor(255, 138, 128, 160))
            elif ch.will_create_property:
                action_item.setBackground(QtGui.QColor(187, 222, 251, 140))
            table.setItem(i, 5, action_item)

        table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(table)

        note = QtWidgets.QLabel(
            "All edits are wrapped in a single FreeCAD Undo transaction (Ctrl+Z reverts the entire batch). "
            "External linked files are never modified."
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch()
        if not dry_run_only:
            commit_btn = QtWidgets.QPushButton(f"Commit {len(changes)} Change(s) to Model")
            commit_btn.setDefault(True)
            commit_btn.clicked.connect(self.accept)
            buttons.addWidget(commit_btn)
        cancel_btn = QtWidgets.QPushButton("Close" if dry_run_only else "Cancel")
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        layout.addLayout(buttons)


class ConflictResolutionDialog(QtWidgets.QDialog):
    """Resolve two-way sync conflicts when both BOM buffer and FreeCAD model changed."""

    def __init__(
        self,
        conflicts: List[SyncConflict],
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        super().__init__(parent)
        self.conflicts = conflicts
        self._combos: List[QtWidgets.QComboBox] = []

        self.setWindowTitle("Resolve Two-Way Sync Conflicts")
        self.resize(840, 440)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(
            QtWidgets.QLabel(
                f"{len(self.conflicts)} cell(s) changed in both the FreeCAD model and the BOM Editor "
                "since the last sync. Choose which value to keep:"
            )
        )

        bulk_bar = QtWidgets.QHBoxLayout()
        keep_all_bom = QtWidgets.QPushButton("Keep All BOM Values")
        keep_all_bom.clicked.connect(lambda: self._set_all("keep_bom"))
        keep_all_model = QtWidgets.QPushButton("Keep All Model Values")
        keep_all_model.clicked.connect(lambda: self._set_all("keep_model"))
        bulk_bar.addWidget(keep_all_bom)
        bulk_bar.addWidget(keep_all_model)
        bulk_bar.addStretch()
        layout.addLayout(bulk_bar)

        table = QtWidgets.QTableWidget(len(self.conflicts), 6)
        table.setHorizontalHeaderLabels(
            ["Object", "Column", "Original", "BOM Value", "Model Value", "Resolution"]
        )
        for i, c in enumerate(self.conflicts):
            table.setItem(i, 0, _make_readonly_item(c.obj_label))
            table.setItem(i, 1, _make_readonly_item(c.column_label))
            table.setItem(i, 2, _make_readonly_item(c.baseline_value))
            table.setItem(i, 3, _make_readonly_item(c.bom_value))
            table.setItem(i, 4, _make_readonly_item(c.model_value))

            combo = QtWidgets.QComboBox()
            combo.addItem("Keep BOM Value", "keep_bom")
            combo.addItem("Keep Model Value", "keep_model")
            combo.addItem("Skip (Revert to Model)", "skip")
            self._combos.append(combo)
            table.setCellWidget(i, 5, combo)

        table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(table)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch()
        ok_btn = QtWidgets.QPushButton("Apply Resolutions")
        ok_btn.clicked.connect(self._on_accept)
        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(ok_btn)
        buttons.addWidget(cancel_btn)
        layout.addLayout(buttons)

    def _set_all(self, resolution_code: str) -> None:
        for combo in self._combos:
            idx = combo.findData(resolution_code)
            if idx >= 0:
                combo.setCurrentIndex(idx)

    def _on_accept(self) -> None:
        for conflict, combo in zip(self.conflicts, self._combos):
            conflict.resolution = str(combo.currentData())
        self.accept()


class ValidationRulesDialog(QtWidgets.QDialog):
    """Configure validation rules and inspect current validation issues."""

    def __init__(
        self,
        engine: BOMEditorEngine,
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        super().__init__(parent)
        self.engine = engine
        self.working_rules: List[ValidationRule] = [
            ValidationRule.from_dict(r.to_dict()) for r in engine.rules
        ]

        self.setWindowTitle("BOM Validation Rules & Report")
        self.resize(820, 560)
        self._build_ui()
        self._populate_rules()
        self._populate_issues()

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)

        # Top: Rules table
        layout.addWidget(QtWidgets.QLabel("<b>Validation Rules</b>"))
        self.rules_table = QtWidgets.QTableWidget(0, 5)
        self.rules_table.setHorizontalHeaderLabels(
            ["Enabled", "Column", "Rule Type", "Pattern / Allowed Values", "Message"]
        )
        self.rules_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.rules_table)

        # Add rule row
        add_bar = QtWidgets.QHBoxLayout()
        self.col_combo = QtWidgets.QComboBox()
        for col in self.engine.columns:
            if col.editable:
                self.col_combo.addItem(col.label, col.key)
        self.type_combo = QtWidgets.QComboBox()
        self.type_combo.addItem("Required (non-empty)", "required")
        self.type_combo.addItem("Regex Pattern", "regex")
        self.type_combo.addItem("Allowed Values (comma-sep)", "allowed_values")
        self.type_combo.addItem("Unique across BOM", "unique")
        self.param_edit = QtWidgets.QLineEdit()
        self.param_edit.setPlaceholderText("Regex or comma-separated allowed values...")
        add_btn = QtWidgets.QPushButton("Add Rule")
        add_btn.clicked.connect(self._add_rule)
        del_btn = QtWidgets.QPushButton("Remove Selected")
        del_btn.clicked.connect(self._remove_selected_rule)

        add_bar.addWidget(self.col_combo)
        add_bar.addWidget(self.type_combo)
        add_bar.addWidget(self.param_edit, 1)
        add_bar.addWidget(add_btn)
        add_bar.addWidget(del_btn)
        layout.addLayout(add_bar)

        # Bottom: Current issues
        self.issues_label = QtWidgets.QLabel("<b>Current Validation Issues</b>")
        layout.addWidget(self.issues_label)
        self.issues_table = QtWidgets.QTableWidget(0, 3)
        self.issues_table.setHorizontalHeaderLabels(["Object", "Column", "Issue"])
        self.issues_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.issues_table)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch()
        save_btn = QtWidgets.QPushButton("Save & Re-validate")
        save_btn.clicked.connect(self._save)
        close_btn = QtWidgets.QPushButton("Cancel")
        close_btn.clicked.connect(self.reject)
        buttons.addWidget(save_btn)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

    def _populate_rules(self) -> None:
        self.rules_table.setRowCount(len(self.working_rules))
        for i, r in enumerate(self.working_rules):
            cb = QtWidgets.QCheckBox()
            cb.setChecked(r.enabled)
            cb.stateChanged.connect(lambda state, idx=i: self._toggle_rule(idx, bool(state)))
            self.rules_table.setCellWidget(i, 0, cb)
            self.rules_table.setItem(i, 1, _make_readonly_item(r.column_key))
            self.rules_table.setItem(i, 2, _make_readonly_item(r.rule_type))
            self.rules_table.setItem(i, 3, _make_readonly_item(r.parameter))
            self.rules_table.setItem(i, 4, _make_readonly_item(r.message))
        self.rules_table.resizeColumnsToContents()

    def _toggle_rule(self, idx: int, enabled: bool) -> None:
        if 0 <= idx < len(self.working_rules):
            self.working_rules[idx].enabled = enabled

    def _add_rule(self) -> None:
        col_key = str(self.col_combo.currentData())
        rule_type = str(self.type_combo.currentData())
        param = self.param_edit.text().strip()
        rule_id = f"{rule_type}_{col_key}_{len(self.working_rules) + 1}"
        self.working_rules.append(
            ValidationRule(
                rule_id=rule_id,
                column_key=col_key,
                rule_type=rule_type,
                parameter=param,
                message="",
                enabled=True,
            )
        )
        self.param_edit.clear()
        self._populate_rules()

    def _remove_selected_rule(self) -> None:
        row = self.rules_table.currentRow()
        if 0 <= row < len(self.working_rules):
            self.working_rules.pop(row)
            self._populate_rules()

    def _populate_issues(self) -> None:
        issues = self.engine.last_validation_issues
        self.issues_label.setText(f"<b>Current Validation Issues ({len(issues)})</b>")
        self.issues_table.setRowCount(len(issues))
        for i, iss in enumerate(issues):
            self.issues_table.setItem(i, 0, _make_readonly_item(iss.obj_label))
            self.issues_table.setItem(i, 1, _make_readonly_item(iss.column_key))
            self.issues_table.setItem(i, 2, _make_readonly_item(iss.message))
        self.issues_table.resizeColumnsToContents()

    def _save(self) -> None:
        self.engine.rules = self.working_rules
        self.engine.run_validation()
        self.accept()


class ColumnManagerDialog(QtWidgets.QDialog):
    """Show/hide columns, add custom BOM properties, or import from BillOfMaterials WB."""

    def __init__(
        self,
        engine: BOMEditorEngine,
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        super().__init__(parent)
        self.engine = engine
        self.setWindowTitle("Manage BOM Columns")
        self.resize(520, 440)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)

        self.list_widget = QtWidgets.QListWidget()
        self._reload_list()
        layout.addWidget(self.list_widget)

        add_bar = QtWidgets.QHBoxLayout()
        self.new_col_edit = QtWidgets.QLineEdit()
        self.new_col_edit.setPlaceholderText("New property / column name (e.g. Vendor, Finish)...")
        add_btn = QtWidgets.QPushButton("Add Column")
        add_btn.clicked.connect(self._add_column)
        add_bar.addWidget(self.new_col_edit, 1)
        add_bar.addWidget(add_btn)
        layout.addLayout(add_bar)

        bom_wb_btn = QtWidgets.QPushButton("Import Columns from BillOfMaterials Workbench")
        bom_wb_btn.clicked.connect(self._import_from_bom_wb)
        layout.addWidget(bom_wb_btn)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch()
        ok_btn = QtWidgets.QPushButton("Apply")
        ok_btn.clicked.connect(self._apply)
        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(ok_btn)
        buttons.addWidget(cancel_btn)
        layout.addLayout(buttons)

    def _reload_list(self) -> None:
        self.list_widget.clear()
        for col in self.engine.columns:
            suffix = " [Derived]" if col.is_derived else f" (prop: {col.prop_name})"
            item = QtWidgets.QListWidgetItem(f"{col.label}{suffix}")
            item.setData(QtCore.Qt.UserRole, col.key)
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(
                QtCore.Qt.Checked if col.visible else QtCore.Qt.Unchecked
            )
            self.list_widget.addItem(item)

    def _add_column(self) -> None:
        name = self.new_col_edit.text().strip()
        if not name:
            return
        self.engine.add_column(name)
        self.new_col_edit.clear()
        self._reload_list()

    def _import_from_bom_wb(self) -> None:
        added = self.engine.import_columns_from_bom_workbench()
        self._reload_list()
        msg = (
            f"Imported columns: {', '.join(added)}"
            if added
            else "No new columns found in BillOfMaterials workbench settings."
        )
        QtWidgets.QMessageBox.information(self, "BillOfMaterials Integration", msg)

    def _apply(self) -> None:
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            key = item.data(QtCore.Qt.UserRole)
            col = self.engine.get_column(key)
            if col is not None:
                col.visible = item.checkState() == QtCore.Qt.Checked
        self.accept()


class ChangeLogDialog(QtWidgets.QDialog):
    """Session audit log of all committed BOM changes with CSV export."""

    def __init__(
        self,
        entries: Sequence[ChangeLogEntry],
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        super().__init__(parent)
        self.entries = list(entries)
        self.setWindowTitle(f"BOM Change Log ({len(self.entries)} entries)")
        self.resize(840, 440)

        layout = QtWidgets.QVBoxLayout(self)
        table = QtWidgets.QTableWidget(len(self.entries), 7)
        table.setHorizontalHeaderLabels(
            ["Timestamp", "Document", "Object", "Property", "Old Value", "New Value", "Flags"]
        )
        for i, e in enumerate(self.entries):
            flags = []
            if e.created_property:
                flags.append("New Prop")
            if e.is_link_local:
                flags.append("Link Override")
            if e.is_override:
                flags.append("Qty Override")
            table.setItem(i, 0, _make_readonly_item(e.timestamp))
            table.setItem(i, 1, _make_readonly_item(e.doc_name))
            table.setItem(i, 2, _make_readonly_item(f"{e.obj_label} ({e.obj_name})"))
            table.setItem(i, 3, _make_readonly_item(e.prop_name))
            table.setItem(i, 4, _make_readonly_item(e.old_value))
            table.setItem(i, 5, _make_readonly_item(e.new_value))
            table.setItem(i, 6, _make_readonly_item(", ".join(flags)))
        table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(table)

        buttons = QtWidgets.QHBoxLayout()
        export_btn = QtWidgets.QPushButton("Export Log to CSV...")
        export_btn.clicked.connect(self._export_csv)
        buttons.addWidget(export_btn)
        buttons.addStretch()
        close_btn = QtWidgets.QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

    def _export_csv(self) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export Change Log", "bom_change_log.csv", "CSV Files (*.csv)"
        )
        if not path:
            return
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(
                ["Timestamp", "Document", "ObjName", "ObjLabel", "Property", "OldValue", "NewValue", "CreatedProp", "LinkLocal", "QtyOverride"]
            )
            for e in self.entries:
                w.writerow(
                    [
                        e.timestamp,
                        e.doc_name,
                        e.obj_name,
                        e.obj_label,
                        e.prop_name,
                        e.old_value,
                        e.new_value,
                        e.created_property,
                        e.is_link_local,
                        e.is_override,
                    ]
                )


class CSVImportDialog(QtWidgets.QDialog):
    """Preview CSV round-trip import diffs before staging them into the edit buffer."""

    def __init__(
        self,
        result: CSVImportResult,
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        super().__init__(parent)
        self.result = result
        self.setWindowTitle("Preview CSV Import")
        self.resize(800, 480)

        layout = QtWidgets.QVBoxLayout(self)
        summary = (
            f"Matched rows: <b>{result.matched_rows}</b> "
            f"| Changes to stage: <b>{len(result.changes)}</b> "
            f"| Unmatched refs: <b>{len(result.unmatched_ref_ids)}</b> "
            f"| Read-only skipped: <b>{result.skipped_read_only}</b>"
        )
        layout.addWidget(QtWidgets.QLabel(summary))

        table = QtWidgets.QTableWidget(len(result.changes), 4)
        table.setHorizontalHeaderLabels(["Object", "Column", "Current Value", "Imported Value"])
        for i, ch in enumerate(result.changes):
            table.setItem(i, 0, _make_readonly_item(ch.obj_label))
            table.setItem(i, 1, _make_readonly_item(ch.column_label))
            table.setItem(i, 2, _make_readonly_item(ch.old_value))
            table.setItem(i, 3, _make_readonly_item(ch.new_value))
        table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(table)

        if result.unmatched_ref_ids:
            warn = QtWidgets.QLabel(
                "Unmatched _RefIds (ignored): " + ", ".join(result.unmatched_ref_ids[:10])
            )
            warn.setWordWrap(True)
            layout.addWidget(warn)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch()
        stage_btn = QtWidgets.QPushButton(f"Stage {len(result.changes)} Change(s)")
        stage_btn.setEnabled(len(result.changes) > 0)
        stage_btn.clicked.connect(self.accept)
        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(stage_btn)
        buttons.addWidget(cancel_btn)
        layout.addLayout(buttons)
