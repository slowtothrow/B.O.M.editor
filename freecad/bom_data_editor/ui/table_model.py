# SPDX-License-Identifier: MIT
"""Qt QAbstractTableModel and QSortFilterProxyModel for the BOM Data Editor."""

from __future__ import annotations

from typing import Any, List, Optional, Set

from PySide import QtCore, QtGui

from ..engine import BOMEditorEngine
from ..models import BOMRow, ColumnSpec


# Visual status colors (soft tints that work on both light and dark FreeCAD themes).
COLOR_DIRTY_BG = QtGui.QColor(255, 238, 173, 140)
COLOR_CONFLICT_BG = QtGui.QColor(255, 138, 128, 160)
COLOR_ERROR_BG = QtGui.QColor(255, 183, 178, 135)
COLOR_OVERRIDE_BG = QtGui.QColor(255, 204, 153, 135)
COLOR_LINK_LOCAL_BG = QtGui.QColor(215, 196, 245, 110)
COLOR_MODEL_DIFF_BG = QtGui.QColor(179, 229, 252, 115)
COLOR_READONLY_FG = QtGui.QColor(135, 135, 135)


class BOMQtTableModel(QtCore.QAbstractTableModel):
    """Virtualized Qt table model backed directly by BOMEditorEngine."""

    dataEdited = QtCore.Signal()

    def __init__(self, engine: BOMEditorEngine, parent: Optional[QtCore.QObject] = None):
        super().__init__(parent)
        self.engine = engine

    def _columns(self) -> List[ColumnSpec]:
        return self.engine.visible_columns()

    def rowCount(self, parent: QtCore.QModelIndex = QtCore.QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self.engine.rows)

    def columnCount(self, parent: QtCore.QModelIndex = QtCore.QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._columns())

    def headerData(
        self,
        section: int,
        orientation: QtCore.Qt.Orientation,
        role: int = QtCore.Qt.DisplayRole,
    ) -> Any:
        if orientation == QtCore.Qt.Horizontal:
            cols = self._columns()
            if 0 <= section < len(cols):
                col = cols[section]
                if role == QtCore.Qt.DisplayRole:
                    return col.label
                if role == QtCore.Qt.ToolTipRole:
                    if col.is_derived:
                        extra = " (overridable via context menu)" if col.allow_override else ""
                        return f"Derived column: {col.label}{extra}"
                    return f"FreeCAD Property: {col.prop_name} ({col.default_prop_type})"
        elif orientation == QtCore.Qt.Vertical and role == QtCore.Qt.DisplayRole:
            return str(section + 1)
        return None

    def flags(self, index: QtCore.QModelIndex) -> QtCore.Qt.ItemFlags:
        if not index.isValid():
            return QtCore.Qt.NoItemFlags
        cols = self._columns()
        if index.row() >= len(self.engine.rows) or index.column() >= len(cols):
            return QtCore.Qt.NoItemFlags

        row = self.engine.rows[index.row()]
        col = cols[index.column()]
        cell = row.cells.get(col.key)

        base = QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable
        if cell is not None and not cell.is_read_only and col.editable:
            base |= QtCore.Qt.ItemIsEditable
        return base

    def data(self, index: QtCore.QModelIndex, role: int = QtCore.Qt.DisplayRole) -> Any:
        if not index.isValid():
            return None
        cols = self._columns()
        if index.row() >= len(self.engine.rows) or index.column() >= len(cols):
            return None

        row = self.engine.rows[index.row()]
        col = cols[index.column()]
        cell = row.cells.get(col.key)
        if cell is None:
            return None

        if role == QtCore.Qt.DisplayRole:
            text = "" if cell.current_value is None else str(cell.current_value)
            if col.key == "Quantity" and cell.is_override:
                return f"{text} *"
            return text

        if role == QtCore.Qt.EditRole:
            if cell.is_mixed:
                return ""
            return "" if cell.current_value is None else str(cell.current_value)

        if role == QtCore.Qt.FontRole:
            if cell.is_dirty or cell.has_conflict or cell.is_override:
                font = QtGui.QFont()
                font.setBold(True)
                return font
            if cell.is_expression_driven or cell.is_mixed:
                font = QtGui.QFont()
                font.setItalic(True)
                return font
            return None

        if role == QtCore.Qt.BackgroundRole:
            if cell.has_conflict:
                return COLOR_CONFLICT_BG
            if cell.validation_errors:
                return COLOR_ERROR_BG
            if cell.is_dirty:
                return COLOR_DIRTY_BG
            if (
                self.engine.active_bom_sheet_name
                and row.has_model_objects
                and not col.is_derived
                and str(cell.model_value) not in ("", "<Multiple>", str(cell.baseline_value))
            ):
                return COLOR_MODEL_DIFF_BG
            if cell.is_override:
                return COLOR_OVERRIDE_BG
            if cell.is_link_local and col.editable:
                return COLOR_LINK_LOCAL_BG
            return None

        if role == QtCore.Qt.ForegroundRole:
            if cell.is_read_only and not cell.is_override:
                return COLOR_READONLY_FG
            return None

        if role == QtCore.Qt.ToolTipRole:
            lines: List[str] = []
            if row.has_model_objects:
                lines.append(f"Object: {row.primary_ref.ref_id} ({row.primary_ref.type_id})")
            else:
                lines.append("BOM Spreadsheet row (no linked 3D object; edits update spreadsheet only)")
            if self.engine.active_bom_sheet_name:
                addr = row.sheet_cell_map.get(col.key, "")
                if addr:
                    lines.append(f"BOM Cell: {self.engine.active_bom_sheet_name}!{addr}")
            if row.is_grouped:
                lines.append(f"Grouped row: edits apply to {len(row.object_refs)} instances")
            if cell.prop_name:
                lines.append(f"Property: {cell.prop_name} ({cell.prop_type})")
            if cell.is_dirty:
                lines.append(f"Pending change: '{cell.baseline_value}' -> '{cell.current_value}'")
            elif (
                self.engine.active_bom_sheet_name
                and row.has_model_objects
                and not col.is_derived
                and str(cell.model_value) not in ("", "<Multiple>", str(cell.baseline_value))
            ):
                lines.append(
                    f"Manual edit in model: '{cell.model_value}' "
                    "(click 'Update Spreadsheet from Manual Edits' to sync to BOM)"
                )
            if cell.is_missing_property and col.editable:
                lines.append("Property does not exist yet: will be created in group 'BOM' on commit")
            if cell.is_link_local and col.editable:
                lines.append("External Link: edits are saved as local Link overrides (external file untouched)")
            if cell.is_override:
                lines.append(
                    f"Quantity Override active (derived quantity is {row.derived_quantity})"
                )
            if cell.has_conflict:
                lines.append(
                    f"CONFLICT: Model changed to '{cell.model_value}' while BOM has '{cell.current_value}'"
                )
            if cell.read_only_reason:
                lines.append(f"Read-only: {cell.read_only_reason}")
            if cell.validation_errors:
                lines.append("Validation errors:")
                for err in cell.validation_errors:
                    lines.append(f"  - {err}")
            return "\n".join(lines)

        if role == QtCore.Qt.TextAlignmentRole:
            if col.key in ("ItemNumber", "Quantity"):
                return int(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            return int(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)

        return None

    def setData(
        self,
        index: QtCore.QModelIndex,
        value: Any,
        role: int = QtCore.Qt.EditRole,
    ) -> bool:
        if role != QtCore.Qt.EditRole or not index.isValid():
            return False
        cols = self._columns()
        if index.row() >= len(self.engine.rows) or index.column() >= len(cols):
            return False

        row = self.engine.rows[index.row()]
        col = cols[index.column()]
        ok = self.engine.set_cell_value(row.row_id, col.key, value)
        if ok:
            # Validation (e.g. uniqueness) can affect other rows, so emit across column.
            top_left = self.index(0, index.column())
            bottom_right = self.index(max(0, self.rowCount() - 1), index.column())
            self.dataChanged.emit(top_left, bottom_right)
            self.dataEdited.emit()
        return ok

    def reset_model(self) -> None:
        self.beginResetModel()
        self.endResetModel()

    def notify_all_changed(self) -> None:
        if self.rowCount() > 0 and self.columnCount() > 0:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(self.rowCount() - 1, self.columnCount() - 1),
            )
        self.dataEdited.emit()

    def row_at(self, source_row: int) -> Optional[BOMRow]:
        if 0 <= source_row < len(self.engine.rows):
            return self.engine.rows[source_row]
        return None

    def column_at(self, col_idx: int) -> Optional[ColumnSpec]:
        cols = self._columns()
        if 0 <= col_idx < len(cols):
            return cols[col_idx]
        return None


class BOMFilterProxyModel(QtCore.QSortFilterProxyModel):
    """Multi-criteria filter proxy (text search, scope, object type, parent assembly)."""

    def __init__(self, parent: Optional[QtCore.QObject] = None):
        super().__init__(parent)
        self.search_text: str = ""
        self.scope_mode: str = "all"  # all, dirty, errors, conflicts, selected
        self.type_filter: str = "All"
        self.parent_filter: str = "All"
        self.selected_ref_ids: Set[str] = set()
        self.setDynamicSortFilter(True)

    def set_filters(
        self,
        search_text: Optional[str] = None,
        scope_mode: Optional[str] = None,
        type_filter: Optional[str] = None,
        parent_filter: Optional[str] = None,
        selected_ref_ids: Optional[Set[str]] = None,
    ) -> None:
        if search_text is not None:
            self.search_text = search_text.strip().lower()
        if scope_mode is not None:
            self.scope_mode = scope_mode
        if type_filter is not None:
            self.type_filter = type_filter
        if parent_filter is not None:
            self.parent_filter = parent_filter
        if selected_ref_ids is not None:
            self.selected_ref_ids = set(selected_ref_ids)
        self.invalidateFilter()

    def filterAcceptsRow(
        self, source_row: int, source_parent: QtCore.QModelIndex
    ) -> bool:
        model = self.sourceModel()
        if not isinstance(model, BOMQtTableModel):
            return True
        row = model.row_at(source_row)
        if row is None:
            return False

        # Scope filter.
        if self.scope_mode == "dirty" and not row.is_dirty:
            return False
        if self.scope_mode == "errors" and not row.has_validation_errors:
            return False
        if self.scope_mode == "conflicts" and not row.has_conflict:
            return False
        if self.scope_mode == "selected":
            if not any(r.ref_id in self.selected_ref_ids for r in row.object_refs):
                return False

        # Type filter.
        if self.type_filter and self.type_filter != "All":
            if row.primary_ref.short_type != self.type_filter:
                return False

        # Parent / assembly filter.
        if self.parent_filter and self.parent_filter != "All":
            parents = {r.parent_label or "(Root)" for r in row.object_refs}
            if self.parent_filter not in parents:
                return False

        # Full-row substring search.
        if self.search_text:
            matched = False
            for cell in row.cells.values():
                val = "" if cell.current_value is None else str(cell.current_value)
                if self.search_text in val.lower():
                    matched = True
                    break
            if not matched:
                return False

        return True
