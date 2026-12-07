# SPDX-License-Identifier: MIT
"""Headless BOM editing engine (buffering, bulk operations, sync, CSV, conflicts)."""

from __future__ import annotations

import csv
from datetime import datetime
import io
import os
import re
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .freecad_adapter import (
    FreeCADAdapter,
    col_index_to_letter,
    is_assembly_bom_object,
)
from .models import (
    BOM_PROPERTY_GROUP,
    QUANTITY_OVERRIDE_PROP,
    BOMRow,
    BulkFillPreviewItem,
    CellState,
    ChangeLogEntry,
    ColumnSpec,
    FindMatch,
    ObjectRef,
    PendingChange,
    SyncConflict,
    ValidationIssue,
    ValidationRule,
    default_columns,
)
from .validation import default_validation_rules, validate_rows


CSV_REF_ID_HEADER = "_RefId"
CSV_OBJ_TYPE_HEADER = "_Type"


@dataclass
class CSVImportPreviewItem:
    """One staged cell change discovered during CSV import."""

    ref_id: str
    row_id: str
    obj_label: str
    column_key: str
    column_label: str
    old_value: str
    new_value: str


@dataclass
class CSVImportResult:
    """Summary of previewing a CSV import."""

    changes: List[CSVImportPreviewItem]
    unmatched_ref_ids: List[str]
    skipped_read_only: int
    matched_rows: int


class BOMEditorEngine:
    """Stateful controller for BOM editing, buffering, validation, and sync."""

    def __init__(
        self,
        adapter: FreeCADAdapter,
        columns: Optional[List[ColumnSpec]] = None,
        rules: Optional[List[ValidationRule]] = None,
    ):
        self.adapter = adapter
        self.columns: List[ColumnSpec] = columns if columns is not None else default_columns()
        self.rules: List[ValidationRule] = (
            rules if rules is not None else default_validation_rules()
        )
        self.view_mode: str = "instances"  # "instances" or "grouped"
        self.active_bom_sheet_name: Optional[str] = None
        self.active_bom_is_assembly_bom: bool = False
        self.rows: List[BOMRow] = []
        self.change_log: List[ChangeLogEntry] = []
        self.last_validation_issues: List[ValidationIssue] = []

    # ------------------------------------------------------------------
    # Column helpers
    # ------------------------------------------------------------------
    def get_column(self, key: str) -> Optional[ColumnSpec]:
        for col in self.columns:
            if col.key == key:
                return col
        return None

    def visible_columns(self) -> List[ColumnSpec]:
        return [c for c in self.columns if c.visible]

    def add_column(self, display_name: str) -> ColumnSpec:
        spec = ColumnSpec.from_custom_name(display_name)
        existing = self.get_column(spec.key)
        if existing is not None:
            existing.visible = True
            return existing

        sheet = None
        if self.active_bom_sheet_name:
            new_col_idx, _err = self.adapter.add_bom_column(
                self.active_bom_sheet_name, spec.label
            )
            if new_col_idx >= 0:
                spec.sheet_col_index = new_col_idx
                sheet = self.adapter.get_bom_spreadsheet(self.active_bom_sheet_name)

        self.columns.append(spec)
        # Populate the new column on existing rows without discarding pending edits.
        for row in self.rows:
            if spec.sheet_col_index >= 0 and row.sheet_row_index > 0:
                addr = f"{col_index_to_letter(spec.sheet_col_index)}{row.sheet_row_index}"
                row.sheet_cell_map[spec.key] = addr
                sheet_val = (
                    self.adapter._read_sheet_cell_text(sheet, addr)
                    if sheet is not None
                    else ""
                )
            else:
                sheet_val = None

            if row.has_model_objects:
                cell = self._build_cell_for_row(row.object_refs, spec, row.derived_quantity)
                if sheet_val is not None:
                    cell.baseline_value = sheet_val
                    cell.current_value = sheet_val
                if (
                    self.active_bom_is_assembly_bom
                    and spec.label.startswith(".")
                    and all(r.is_external_link for r in row.object_refs)
                ):
                    cell.is_read_only = True
                    cell.read_only_reason = (
                        "External linked object: Assembly BOM '.Property' columns read from the "
                        "external file (use a custom column without '.' for local overrides)"
                    )
                row.cells[spec.key] = cell
            else:
                val = sheet_val if sheet_val is not None else ""
                row.cells[spec.key] = CellState(
                    baseline_value=val,
                    current_value=val,
                    model_value=val,
                    prop_name=spec.prop_name,
                    prop_type=spec.default_prop_type,
                    is_read_only=not spec.editable,
                    read_only_reason="" if spec.editable else "Derived column",
                )
        self.run_validation()
        return spec

    def import_columns_from_bom_workbench(self) -> List[str]:
        """Merge columns from Paul Ebbers' BillOfMaterials workbench settings."""
        headers = self.adapter.get_bom_workbench_headers()
        added: List[str] = []
        for h in headers:
            spec = ColumnSpec.from_custom_name(h)
            if self.get_column(spec.key) is None:
                self.add_column(h)
                added.append(spec.label)
        return added

    # ------------------------------------------------------------------
    # Loading & two-way refresh
    # ------------------------------------------------------------------
    def load(self, view_mode: Optional[str] = None) -> List[BOMRow]:
        """Load fresh BOM rows from the FreeCAD document (resets pending buffer)."""
        if view_mode is not None:
            self.view_mode = view_mode
        self.active_bom_sheet_name = None
        self.active_bom_is_assembly_bom = False

        collected = self.adapter.collect_bom_objects()
        if self.view_mode == "grouped":
            self.rows = self._build_grouped_rows(collected)
        else:
            self.rows = self._build_instance_rows(collected)

        self.run_validation()
        return self.rows

    def load_from_bom_spreadsheet(self, sheet_name: str) -> List[BOMRow]:
        """Load columns and rows from an existing FreeCAD BOM spreadsheet and link them to model objects."""
        sheet = self.adapter.get_bom_spreadsheet(sheet_name)
        if sheet is None:
            self.active_bom_sheet_name = None
            self.active_bom_is_assembly_bom = False
            self.rows = []
            self.run_validation()
            return self.rows

        self.active_bom_sheet_name = getattr(sheet, "Name", sheet_name)
        self.active_bom_is_assembly_bom = is_assembly_bom_object(sheet)
        headers, sheet_rows = self.adapter.read_bom_spreadsheet(sheet)

        cols: List[ColumnSpec] = []
        used_keys: Set[str] = set()
        for col_idx, header in enumerate(headers):
            spec = ColumnSpec.from_bom_sheet_header(header, col_idx)
            if spec.key in used_keys:
                spec.key = f"{spec.key}_{col_idx}"
            used_keys.add(spec.key)
            cols.append(spec)
        self.columns = cols

        doc = self.adapter.get_active_document()
        doc_name = getattr(doc, "Name", "Unnamed") if doc is not None else "Unnamed"
        owning_asm = self.adapter.get_bom_owning_assembly_name(sheet)
        collected = self.adapter.collect_bom_objects()
        all_refs = [ref for _no, ref in collected]
        ref_by_id = {ref.ref_id: ref for ref in all_refs}

        # Index model objects for reliable row -> element matching.
        # Assembly::BomObject unwraps App::Link / Assembly::AssemblyLink to its LinkedObject
        # and writes LinkedObject.Label into the 'Name' column, so index both local and linked labels.
        by_label: Dict[str, List[ObjectRef]] = {}
        by_label_lower: Dict[str, List[ObjectRef]] = {}
        by_name: Dict[str, List[ObjectRef]] = {}

        def _append_unique(mapping: Dict[str, List[ObjectRef]], key: str, item: ObjectRef) -> None:
            if not key:
                return
            bucket = mapping.setdefault(key, [])
            if item not in bucket:
                bucket.append(item)

        for ref in all_refs:
            obj = self.adapter.get_object(ref)
            lbl = str(getattr(obj, "Label", "") or "") if obj is not None else ""
            if lbl:
                _append_unique(by_label, lbl, ref)
                _append_unique(by_label_lower, lbl.lower(), ref)
            _append_unique(by_name, ref.obj_name, ref)
            if ref.is_link:
                if ref.linked_obj_label:
                    _append_unique(by_label, ref.linked_obj_label, ref)
                    _append_unique(by_label_lower, ref.linked_obj_label.lower(), ref)
                if ref.linked_obj_name:
                    _append_unique(by_name, ref.linked_obj_name, ref)

        # Find column indices for Name/Label, Index, File Name, Quantity, and optional _RefId.
        label_col = next((c for c in self.columns if c.key == "Label"), None)
        index_col = next((c for c in self.columns if c.key == "ItemNumber"), None)
        file_col = next((c for c in self.columns if c.key == "FileName"), None)
        qty_col = next((c for c in self.columns if c.key == "Quantity"), None)
        ref_col = next(
            (c for c in self.columns if c.label.strip().lower() in ("_refid", "refid")),
            None,
        )

        def _file_matches_ref(file_val: str, ref: ObjectRef) -> bool:
            norm = file_val.replace("\\", "/").strip().lower()
            base = os.path.basename(norm)
            stem = base.rsplit(".", 1)[0] if "." in base else base
            targets = {norm, base, stem}
            ref_files = (
                ref.linked_doc_file_name,
                ref.linked_doc_name,
                ref.doc_file_name,
                ref.doc_name,
            )
            for candidate in ref_files:
                if not candidate:
                    continue
                c_norm = candidate.replace("\\", "/").strip().lower()
                c_base = os.path.basename(c_norm)
                c_stem = c_base.rsplit(".", 1)[0] if "." in c_base else c_base
                if c_norm in targets or c_base in targets or c_stem in targets:
                    return True
            return False

        def _match_refs(srow: Dict[str, Any]) -> List[ObjectRef]:
            vals = srow["values"]
            # 1. Explicit _RefId match if present.
            if ref_col is not None and ref_col.sheet_col_index >= 0:
                raw_ref = vals.get(ref_col.sheet_col_index, "").strip()
                if raw_ref:
                    found = [ref_by_id[p.strip()] for p in raw_ref.split(";") if p.strip() in ref_by_id]
                    if found:
                        return found

            # 2. Match by Name / Label column.
            name_val = ""
            if label_col is not None and label_col.sheet_col_index >= 0:
                name_val = vals.get(label_col.sheet_col_index, "").strip()
            if not name_val:
                return []

            candidates = (
                list(by_label.get(name_val, []))
                or list(by_label_lower.get(name_val.lower(), []))
                or list(by_name.get(name_val, []))
            )
            if not candidates:
                return []

            # Prefer objects inside the BOM's owning assembly when available.
            if owning_asm:
                in_asm = [
                    r for r in candidates
                    if r.parent_name == owning_asm or owning_asm in r.ancestor_names
                ]
                if in_asm:
                    candidates = in_asm

            # Narrow by File Name column when present and non-empty.
            # Assembly::BomObject stores full OS paths (doc.FileName) in 'File Name'.
            if file_col is not None and file_col.sheet_col_index >= 0:
                file_val = vals.get(file_col.sheet_col_index, "").strip()
                if file_val:
                    by_file = [r for r in candidates if _file_matches_ref(file_val, r)]
                    if by_file:
                        candidates = by_file

            # Collapse same-document App::Links onto their real local target object to avoid duplicate edits.
            deduped: List[ObjectRef] = []
            seen_ids: Set[str] = set()
            for ref in candidates:
                resolved = ref
                if ref.is_link and not ref.is_external_link and ref.linked_obj_name:
                    target_id = f"{ref.linked_doc_name or ref.doc_name}#{ref.linked_obj_name}"
                    if target_id in ref_by_id:
                        resolved = ref_by_id[target_id]
                if resolved.ref_id not in seen_ids:
                    seen_ids.add(resolved.ref_id)
                    deduped.append(resolved)
            return deduped

        rows: List[BOMRow] = []
        for idx, srow in enumerate(sheet_rows, start=1):
            r_num = int(srow["sheet_row"])
            vals = srow["values"]
            addrs = srow["addrs"]

            item_no = (
                vals.get(index_col.sheet_col_index, "").strip()
                if index_col is not None and index_col.sheet_col_index >= 0
                else str(idx)
            ) or str(idx)

            derived_qty = 1
            if qty_col is not None and qty_col.sheet_col_index >= 0:
                try:
                    derived_qty = int(round(float(vals.get(qty_col.sheet_col_index, "1") or "1")))
                except ValueError:
                    derived_qty = 1

            matched_refs = _match_refs(srow)
            if not matched_refs:
                matched_refs = [
                    ObjectRef(
                        doc_name=doc_name,
                        obj_name=f"__sheet_row_{r_num}__",
                        type_id="Spreadsheet::Row",
                    )
                ]

            has_model = any(r.type_id != "Spreadsheet::Row" for r in matched_refs)
            cell_map: Dict[str, str] = {}
            cells: Dict[str, CellState] = {}

            for col in self.columns:
                sheet_val = vals.get(col.sheet_col_index, "") if col.sheet_col_index >= 0 else ""
                if col.sheet_col_index >= 0 and col.sheet_col_index in addrs:
                    cell_map[col.key] = addrs[col.sheet_col_index]

                if col.is_derived and col.key != "Quantity":
                    cells[col.key] = CellState(
                        baseline_value=sheet_val,
                        current_value=sheet_val,
                        model_value=sheet_val,
                        is_read_only=True,
                        read_only_reason=f"Auto BOM column ({col.label})",
                        is_derived=True,
                    )
                elif col.key == "Quantity":
                    model_qty = sheet_val
                    has_override = False
                    if has_model:
                        snap = self.adapter.read_property(matched_refs[0], col)
                        if snap.exists_on_target and str(snap.value).strip() != "":
                            has_override = True
                            model_qty = str(snap.value)
                    cells[col.key] = CellState(
                        baseline_value=sheet_val or str(derived_qty),
                        current_value=sheet_val or str(derived_qty),
                        model_value=model_qty or str(derived_qty),
                        prop_name=QUANTITY_OVERRIDE_PROP,
                        prop_type="App::PropertyInteger",
                        is_read_only=True,
                        read_only_reason="Derived quantity (use 'Override Quantity' to override)",
                        is_derived=True,
                        is_override=has_override,
                        is_link_local=matched_refs[0].is_external_link,
                    )
                elif has_model:
                    snaps = [self.adapter.read_property(r, col) for r in matched_refs]
                    first = snaps[0]
                    distinct_vals = {str(s.value) for s in snaps}
                    model_val = "<Multiple>" if len(distinct_vals) > 1 else str(first.value)
                    any_ro = any(s.is_read_only for s in snaps)
                    ro_reason = next((s.read_only_reason for s in snaps if s.is_read_only), "")
                    all_external = all(r.is_external_link for r in matched_refs)
                    if self.active_bom_is_assembly_bom and all_external:
                        if col.key == "Label":
                            any_ro = True
                            ro_reason = (
                                "External linked object: 'Name' is auto-populated by Assembly BOM "
                                "from the external document's object Label"
                            )
                        elif col.label.startswith("."):
                            any_ro = True
                            ro_reason = (
                                "External linked object: Assembly BOM '.Property' columns read "
                                "directly from the external document (use a custom column without '.' "
                                "for local overrides)"
                            )
                    cells[col.key] = CellState(
                        baseline_value=sheet_val,
                        current_value=sheet_val,
                        model_value=model_val,
                        prop_name=first.prop_name or col.prop_name,
                        prop_type=first.prop_type or col.default_prop_type,
                        is_read_only=any_ro,
                        read_only_reason=ro_reason,
                        is_expression_driven=any(s.is_expression_driven for s in snaps),
                        is_missing_property=any(not s.exists_on_target for s in snaps),
                        is_link_local=any(s.is_link_local for s in snaps),
                    )
                else:
                    # Row exists only in the spreadsheet (no matching 3D object): still editable in spreadsheet.
                    cells[col.key] = CellState(
                        baseline_value=sheet_val,
                        current_value=sheet_val,
                        model_value=sheet_val,
                        prop_name=col.prop_name,
                        prop_type=col.default_prop_type,
                        is_read_only=not col.editable,
                        read_only_reason="" if col.editable else "Derived column",
                    )

            rows.append(
                BOMRow(
                    row_id=f"SHEET:{self.active_bom_sheet_name}:R{r_num}",
                    item_number=item_no,
                    object_refs=matched_refs,
                    cells=cells,
                    is_grouped=len(matched_refs) > 1,
                    derived_quantity=derived_qty,
                    sheet_row_index=r_num,
                    sheet_cell_map=cell_map,
                )
            )

        self.rows = rows
        self.run_validation()
        return self.rows

    def _build_instance_rows(
        self, collected: List[Tuple[str, ObjectRef]]
    ) -> List[BOMRow]:
        rows: List[BOMRow] = []
        for item_no, ref in collected:
            cells: Dict[str, CellState] = {}
            for col in self.columns:
                cells[col.key] = self._build_cell_for_row([ref], col, derived_qty=1, item_no=item_no)
            rows.append(
                BOMRow(
                    row_id=ref.ref_id,
                    item_number=item_no,
                    object_refs=[ref],
                    cells=cells,
                    is_grouped=False,
                    derived_quantity=1,
                )
            )
        return rows

    def _build_grouped_rows(
        self, collected: List[Tuple[str, ObjectRef]]
    ) -> List[BOMRow]:
        """Group identical parts by PartNumber (if set), LinkedObject, or Label+Type."""
        pn_col = self.get_column("PartNumber") or ColumnSpec.from_custom_name("PartNumber")
        lbl_col = self.get_column("Label") or ColumnSpec.from_custom_name("Label")

        groups: "OrderedDict[str, List[ObjectRef]]" = OrderedDict()
        for _item_no, ref in collected:
            pn = str(self.adapter.read_property(ref, pn_col).value or "").strip()
            lbl = str(self.adapter.read_property(ref, lbl_col).value or "").strip()
            if pn:
                gkey = f"PN:{pn}|{ref.type_id}"
            elif ref.is_link and ref.linked_obj_name:
                gkey = f"LINK:{ref.linked_doc_name}#{ref.linked_obj_name}"
            else:
                gkey = f"LBL:{lbl}|{ref.type_id}"
            groups.setdefault(gkey, []).append(ref)

        rows: List[BOMRow] = []
        for idx, (gkey, refs) in enumerate(groups.items(), start=1):
            item_no = str(idx)
            qty = len(refs)
            cells: Dict[str, CellState] = {}
            for col in self.columns:
                cells[col.key] = self._build_cell_for_row(
                    refs, col, derived_qty=qty, item_no=item_no
                )
            rows.append(
                BOMRow(
                    row_id=f"GRP:{gkey}",
                    item_number=item_no,
                    object_refs=refs,
                    cells=cells,
                    is_grouped=True,
                    derived_quantity=qty,
                )
            )
        return rows

    def _build_cell_for_row(
        self,
        refs: List[ObjectRef],
        col: ColumnSpec,
        derived_qty: int = 1,
        item_no: str = "",
    ) -> CellState:
        primary = refs[0]

        if col.key == "ItemNumber":
            return CellState(
                baseline_value=item_no,
                current_value=item_no,
                model_value=item_no,
                is_read_only=True,
                read_only_reason="Derived item number",
                is_derived=True,
            )

        if col.key == "Parent":
            parents = sorted({r.parent_label or "(Root)" for r in refs})
            val = parents[0] if len(parents) == 1 else f"Multiple ({len(parents)})"
            return CellState(
                baseline_value=val,
                current_value=val,
                model_value=val,
                is_read_only=True,
                read_only_reason="Derived from model hierarchy",
                is_derived=True,
            )

        if col.key == "Type":
            val = primary.short_type
            if primary.is_external_link:
                val = f"{val} (Ext)"
            return CellState(
                baseline_value=val,
                current_value=val,
                model_value=val,
                is_read_only=True,
                read_only_reason="Derived from FreeCAD object TypeId",
                is_derived=True,
            )

        if col.key == "Quantity":
            # Check if primary object has an explicit QuantityOverride property.
            snap = self.adapter.read_property(primary, col)
            has_override = bool(snap.exists_on_target and str(snap.value).strip() != "")
            display_val = str(snap.value) if has_override else str(derived_qty)
            return CellState(
                baseline_value=display_val,
                current_value=display_val,
                model_value=display_val,
                prop_name=QUANTITY_OVERRIDE_PROP,
                prop_type="App::PropertyInteger",
                is_read_only=True,  # Read-only unless explicitly overridden via action
                read_only_reason="Derived quantity (use 'Override Quantity' to override)",
                is_derived=True,
                is_override=has_override,
                is_missing_property=not snap.exists_on_target,
                is_link_local=primary.is_external_link,
            )

        # Standard or custom editable property.
        snaps = [self.adapter.read_property(r, col) for r in refs]
        first = snaps[0]
        distinct_vals = {str(s.value) for s in snaps}
        is_mixed = len(distinct_vals) > 1
        val = "<Multiple>" if is_mixed else str(first.value)

        any_ro = any(s.is_read_only for s in snaps)
        ro_reason = next((s.read_only_reason for s in snaps if s.is_read_only), "")
        any_expr = any(s.is_expression_driven for s in snaps)
        any_missing = any(not s.exists_on_target for s in snaps)
        any_link_local = any(s.is_link_local for s in snaps)

        return CellState(
            baseline_value=val,
            current_value=val,
            model_value=val,
            prop_name=first.prop_name or col.prop_name,
            prop_type=first.prop_type or col.default_prop_type,
            is_read_only=any_ro,
            read_only_reason=ro_reason,
            is_expression_driven=any_expr,
            is_derived=False,
            is_override=False,
            is_missing_property=any_missing,
            is_link_local=any_link_local,
            is_mixed=is_mixed,
        )

    def refresh_from_model(self) -> List[SyncConflict]:
        """Two-way refresh: pull latest model values while preserving dirty BOM edits.

        Clean cells update seamlessly to the latest model value.
        Dirty cells where the model also changed are flagged as SyncConflicts.
        """
        conflicts: List[SyncConflict] = []
        for row in self.rows:
            if self.active_bom_sheet_name and not row.has_model_objects:
                continue
            for col in self.columns:
                if col.is_derived and col.key != "Quantity":
                    continue
                cell = row.cells.get(col.key)
                if cell is None:
                    continue

                fresh = self._build_cell_for_row(
                    row.object_refs, col, derived_qty=row.derived_quantity, item_no=row.item_number
                )
                prev_model_val = cell.model_value
                cell.model_value = fresh.model_value

                if self.active_bom_sheet_name:
                    # In BOM spreadsheet mode, keep spreadsheet baseline intact unless user explicitly
                    # runs 'Update Spreadsheet from Manual Edits', while still flagging conflicts.
                    if cell.is_dirty and str(cell.model_value) != str(prev_model_val) and str(cell.model_value) != str(cell.current_value):
                        lbl_cell = row.cells.get("Label")
                        obj_label = (
                            str(lbl_cell.current_value)
                            if lbl_cell is not None
                            else row.primary_ref.obj_name
                        )
                        conflicts.append(
                            SyncConflict(
                                row_id=row.row_id,
                                ref_id=row.primary_ref.ref_id,
                                obj_label=obj_label,
                                column_key=col.key,
                                column_label=col.label,
                                baseline_value=cell.baseline_value,
                                bom_value=cell.current_value,
                                model_value=cell.model_value,
                            )
                        )
                    continue

                if not cell.is_dirty:
                    cell.baseline_value = fresh.baseline_value
                    cell.current_value = fresh.current_value
                    cell.is_read_only = fresh.is_read_only
                    cell.read_only_reason = fresh.read_only_reason
                    cell.is_expression_driven = fresh.is_expression_driven
                    cell.is_missing_property = fresh.is_missing_property
                    cell.is_override = fresh.is_override
                elif cell.has_conflict:
                    lbl_cell = row.cells.get("Label")
                    obj_label = (
                        str(lbl_cell.current_value)
                        if lbl_cell is not None
                        else row.primary_ref.obj_name
                    )
                    conflicts.append(
                        SyncConflict(
                            row_id=row.row_id,
                            ref_id=row.primary_ref.ref_id,
                            obj_label=obj_label,
                            column_key=col.key,
                            column_label=col.label,
                            baseline_value=cell.baseline_value,
                            bom_value=cell.current_value,
                            model_value=cell.model_value,
                        )
                    )

        self.run_validation()
        return conflicts

    def update_spreadsheet_from_manual_edits(
        self,
    ) -> Tuple[int, List[str], List[SyncConflict], List[Tuple[str, str, str, str]]]:
        """Propagate manual property edits on FreeCAD model objects back into the bound BOM spreadsheet.

        Returns (updated_cells_count, errors, conflicts, details) where details are
        (cell_addr, obj_label, old_sheet_val, new_model_val).
        """
        if not self.active_bom_sheet_name:
            return 0, ["No BOM spreadsheet is currently selected."], [], []

        sheet = self.adapter.get_bom_spreadsheet(self.active_bom_sheet_name)
        if sheet is None:
            return 0, [f"BOM spreadsheet '{self.active_bom_sheet_name}' not found."], [], []

        cell_updates: List[Tuple[str, str]] = []
        pending_cells: List[Tuple[BOMRow, ColumnSpec, CellState, str, str, str]] = []
        conflicts: List[SyncConflict] = []

        for row in self.rows:
            if not row.has_model_objects:
                continue
            lbl_cell = row.cells.get("Label")
            obj_label = (
                str(lbl_cell.current_value)
                if lbl_cell is not None
                else row.primary_ref.obj_name
            )

            for col in self.columns:
                addr = row.sheet_cell_map.get(col.key, "")
                if not addr:
                    continue
                if col.is_derived and col.key != "Quantity":
                    continue
                cell = row.cells.get(col.key)
                if cell is None:
                    continue
                if cell.is_read_only and not cell.is_override:
                    continue

                snaps = [self.adapter.read_property(r, col) for r in row.object_refs]
                first = snaps[0]
                distinct_vals = {str(s.value) for s in snaps}
                if len(distinct_vals) > 1:
                    continue
                live_val = str(first.value)
                sheet_val = "" if cell.baseline_value is None else str(cell.baseline_value)

                if col.key == "Quantity":
                    if not (first.exists_on_target and live_val.strip() != ""):
                        continue

                if live_val == sheet_val:
                    cell.model_value = live_val
                    continue

                # Never erase an existing BOM spreadsheet cell when the model property does not exist
                # or was already blank before any manual edit.
                if live_val == "":
                    if not first.exists_on_target:
                        continue
                    prev_model = "" if cell.model_value is None else str(cell.model_value)
                    if prev_model == "":
                        continue

                # If the user also edited this cell inside BOM Data Editor, flag a conflict instead of overwriting.
                if cell.is_dirty and str(cell.current_value) != live_val:
                    cell.model_value = live_val
                    conflicts.append(
                        SyncConflict(
                            row_id=row.row_id,
                            ref_id=row.primary_ref.ref_id,
                            obj_label=obj_label,
                            column_key=col.key,
                            column_label=col.label,
                            baseline_value=sheet_val,
                            bom_value=cell.current_value,
                            model_value=live_val,
                        )
                    )
                    continue

                cell_updates.append((addr, live_val))
                pending_cells.append((row, col, cell, addr, obj_label, live_val))

        if not cell_updates:
            self.run_validation()
            return 0, [], conflicts, []

        written, errors = self.adapter.write_bom_spreadsheet_cells(
            self.active_bom_sheet_name,
            cell_updates,
            transaction_name="BOM Data Editor: Update Spreadsheet from Manual Edits",
        )
        details: List[Tuple[str, str, str, str]] = []
        if written > 0 and not errors:
            for row, col, cell, addr, obj_label, live_val in pending_cells:
                old_val = "" if cell.baseline_value is None else str(cell.baseline_value)
                details.append((addr, obj_label, old_val, live_val))
                cell.baseline_value = live_val
                cell.current_value = live_val
                cell.model_value = live_val
                self.change_log.append(
                    ChangeLogEntry(
                        timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        doc_name=row.primary_ref.target_doc_name,
                        obj_name=self.active_bom_sheet_name,
                        obj_label=f"{self.active_bom_sheet_name}!{addr} ({obj_label})",
                        prop_name=col.label,
                        old_value=old_val,
                        new_value=live_val,
                    )
                )
        self.run_validation()
        return written, errors, conflicts, details

    def resolve_conflicts(self, resolutions: Sequence[SyncConflict]) -> None:
        """Apply user conflict resolution decisions ('keep_bom', 'keep_model', 'skip')."""
        row_map = {r.row_id: r for r in self.rows}
        for item in resolutions:
            row = row_map.get(item.row_id)
            if row is None:
                continue
            cell = row.cells.get(item.column_key)
            if cell is None:
                continue
            if item.resolution == "keep_model":
                cell.baseline_value = cell.model_value
                cell.current_value = cell.model_value
            elif item.resolution == "keep_bom":
                # Accept model_value as the new baseline so BOM value will overwrite it cleanly.
                cell.baseline_value = cell.model_value
            elif item.resolution == "skip":
                cell.current_value = cell.model_value
                cell.baseline_value = cell.model_value
        self.run_validation()

    # ------------------------------------------------------------------
    # Direct cell editing & overrides
    # ------------------------------------------------------------------
    def set_cell_value(self, row_id: str, column_key: str, new_value: Any) -> bool:
        row = self.get_row(row_id)
        if row is None:
            return False
        cell = row.cells.get(column_key)
        if cell is None or cell.is_read_only:
            return False
        cell.current_value = "" if new_value is None else str(new_value)
        cell.is_mixed = False
        self.run_validation()
        return True

    def override_quantity(self, row_id: str, new_qty: int) -> bool:
        """Explicitly override the derived Quantity for a row (flags it as overridden)."""
        row = self.get_row(row_id)
        if row is None:
            return False
        cell = row.cells.get("Quantity")
        if cell is None:
            return False
        cell.current_value = str(int(new_qty))
        cell.is_override = True
        self.run_validation()
        return True

    def clear_quantity_override(self, row_id: str) -> bool:
        """Restore derived Quantity on a row."""
        row = self.get_row(row_id)
        if row is None:
            return False
        cell = row.cells.get("Quantity")
        if cell is None:
            return False
        cell.current_value = str(row.derived_quantity)
        cell.is_override = False
        self.run_validation()
        return True

    def revert_cell(self, row_id: str, column_key: str) -> bool:
        row = self.get_row(row_id)
        if row is None:
            return False
        cell = row.cells.get(column_key)
        if cell is None:
            return False
        cell.revert()
        self.run_validation()
        return True

    def revert_all(self) -> int:
        reverted = 0
        for row in self.rows:
            for cell in row.cells.values():
                if cell.is_dirty:
                    cell.revert()
                    reverted += 1
        self.run_validation()
        return reverted

    def get_row(self, row_id: str) -> Optional[BOMRow]:
        for row in self.rows:
            if row.row_id == row_id:
                return row
        return None

    def dirty_cell_count(self) -> int:
        return sum(
            1
            for row in self.rows
            for cell in row.cells.values()
            if cell.is_dirty
        )

    # ------------------------------------------------------------------
    # Find & Replace
    # ------------------------------------------------------------------
    def preview_find_replace(
        self,
        find_text: str,
        replace_text: str,
        column_keys: Optional[Sequence[str]] = None,
        row_ids: Optional[Set[str]] = None,
        case_sensitive: bool = False,
        whole_field: bool = False,
        use_regex: bool = False,
    ) -> List[FindMatch]:
        """Compute all matches for a Find & Replace without modifying data."""
        if not find_text:
            return []

        target_cols = (
            [c for c in self.columns if c.key in column_keys and c.editable]
            if column_keys
            else [c for c in self.columns if c.editable and c.visible]
        )

        flags = 0 if case_sensitive else re.IGNORECASE
        if use_regex:
            pattern = re.compile(find_text, flags)
        else:
            escaped = re.escape(find_text)
            if whole_field:
                escaped = f"^{escaped}$"
            pattern = re.compile(escaped, flags)

        matches: List[FindMatch] = []
        for row in self.rows:
            if row_ids is not None and row.row_id not in row_ids:
                continue
            lbl_cell = row.cells.get("Label")
            obj_label = (
                str(lbl_cell.current_value)
                if lbl_cell is not None
                else row.primary_ref.obj_name
            )
            for col in target_cols:
                cell = row.cells.get(col.key)
                if cell is None or cell.is_read_only:
                    continue
                old_val = "" if cell.current_value is None else str(cell.current_value)
                if whole_field and use_regex:
                    if not pattern.fullmatch(old_val):
                        continue
                    new_val = pattern.sub(replace_text, old_val)
                else:
                    if not pattern.search(old_val):
                        continue
                    new_val = pattern.sub(replace_text, old_val)

                if new_val != old_val:
                    matches.append(
                        FindMatch(
                            row_id=row.row_id,
                            obj_label=obj_label,
                            column_key=col.key,
                            column_label=col.label,
                            old_value=old_val,
                            new_value=new_val,
                        )
                    )
        return matches

    def apply_find_replace(self, matches: Sequence[FindMatch]) -> int:
        """Stage previewed Find & Replace matches into the pending edit buffer."""
        applied = 0
        for m in matches:
            if self.set_cell_value(m.row_id, m.column_key, m.new_value):
                applied += 1
        return applied

    # ------------------------------------------------------------------
    # Bulk Fill
    # ------------------------------------------------------------------
    def preview_bulk_fill(
        self,
        column_key: str,
        value_template: str,
        row_ids: Optional[Set[str]] = None,
        only_blank: bool = True,
    ) -> List[BulkFillPreviewItem]:
        """Preview a bulk fill operation.

        Supports optional template placeholders: {Index}, {Label}, {Parent}, {Type}.
        """
        col = self.get_column(column_key)
        if col is None or not col.editable:
            return []

        items: List[BulkFillPreviewItem] = []
        seq_index = 0
        for row in self.rows:
            if row_ids is not None and row.row_id not in row_ids:
                continue
            cell = row.cells.get(column_key)
            if cell is None:
                continue

            lbl_cell = row.cells.get("Label")
            obj_label = (
                str(lbl_cell.current_value)
                if lbl_cell is not None
                else row.primary_ref.obj_name
            )
            old_val = "" if cell.current_value is None else str(cell.current_value)

            if cell.is_read_only:
                items.append(
                    BulkFillPreviewItem(
                        row_id=row.row_id,
                        obj_label=obj_label,
                        column_key=col.key,
                        column_label=col.label,
                        old_value=old_val,
                        new_value=old_val,
                        skipped_reason=cell.read_only_reason or "Read-only",
                    )
                )
                continue

            if only_blank and old_val.strip() != "":
                items.append(
                    BulkFillPreviewItem(
                        row_id=row.row_id,
                        obj_label=obj_label,
                        column_key=col.key,
                        column_label=col.label,
                        old_value=old_val,
                        new_value=old_val,
                        skipped_reason="Non-blank (preserved)",
                    )
                )
                continue

            seq_index += 1
            parent_cell = row.cells.get("Parent")
            type_cell = row.cells.get("Type")
            new_val = (
                value_template.replace("{Index}", str(seq_index))
                .replace("{Label}", obj_label)
                .replace(
                    "{Parent}",
                    str(parent_cell.current_value) if parent_cell else "",
                )
                .replace(
                    "{Type}",
                    str(type_cell.current_value) if type_cell else "",
                )
            )
            items.append(
                BulkFillPreviewItem(
                    row_id=row.row_id,
                    obj_label=obj_label,
                    column_key=col.key,
                    column_label=col.label,
                    old_value=old_val,
                    new_value=new_val,
                )
            )
        return items

    def apply_bulk_fill(self, items: Sequence[BulkFillPreviewItem]) -> int:
        applied = 0
        for item in items:
            if item.skipped_reason:
                continue
            if self.set_cell_value(item.row_id, item.column_key, item.new_value):
                applied += 1
        return applied

    # ------------------------------------------------------------------
    # Change preview & commit
    # ------------------------------------------------------------------
    def build_pending_changes(self) -> Tuple[List[PendingChange], List[SyncConflict]]:
        """Build concrete property writes and detect any live model conflicts."""
        conflicts = self.refresh_from_model()
        conflict_lookup = {
            (c.row_id, c.column_key): c.model_value for c in conflicts
        }

        changes: List[PendingChange] = []
        for row in self.rows:
            lbl_cell = row.cells.get("Label")
            obj_label = (
                str(lbl_cell.current_value)
                if lbl_cell is not None
                else row.primary_ref.obj_name
            )
            for col in self.columns:
                cell = row.cells.get(col.key)
                if cell is None or not cell.is_dirty:
                    continue
                if cell.is_read_only and not cell.is_override:
                    continue

                sheet_name = self.active_bom_sheet_name or ""
                sheet_addr = row.sheet_cell_map.get(col.key, "") if sheet_name else ""

                if not row.has_model_objects:
                    if sheet_name and sheet_addr:
                        changes.append(
                            PendingChange(
                                row_id=row.row_id,
                                ref=row.primary_ref,
                                obj_label=obj_label,
                                column_key=col.key,
                                column_label=col.label,
                                prop_name=col.label,
                                old_value=cell.baseline_value,
                                new_value=cell.current_value,
                                prop_type=col.default_prop_type,
                                prop_group=BOM_PROPERTY_GROUP,
                                will_create_property=False,
                                is_override=cell.is_override,
                                is_link_local=False,
                                sheet_name=sheet_name,
                                sheet_cell_addr=sheet_addr,
                                spreadsheet_only=True,
                            )
                        )
                    continue

                for ref_idx, ref in enumerate(row.object_refs):
                    snap = self.adapter.read_property(ref, col)
                    prop_name = snap.prop_name or cell.prop_name or col.prop_name
                    if col.key == "Quantity":
                        prop_name = QUANTITY_OVERRIDE_PROP
                    changes.append(
                        PendingChange(
                            row_id=row.row_id,
                            ref=ref,
                            obj_label=obj_label,
                            column_key=col.key,
                            column_label=col.label,
                            prop_name=prop_name,
                            old_value=snap.value,
                            new_value=cell.current_value,
                            prop_type=snap.prop_type or col.default_prop_type,
                            prop_group=BOM_PROPERTY_GROUP,
                            will_create_property=not snap.exists_on_target,
                            is_override=cell.is_override,
                            is_link_local=ref.is_external_link,
                            conflict_model_value=conflict_lookup.get(
                                (row.row_id, col.key)
                            ),
                            sheet_name=sheet_name if ref_idx == 0 else "",
                            sheet_cell_addr=sheet_addr if ref_idx == 0 else "",
                        )
                    )
        return changes, conflicts

    def commit_changes(
        self,
        dry_run: bool = False,
        transaction_name: str = "BOM Data Editor: Apply Changes",
    ) -> Tuple[int, List[PendingChange], List[str]]:
        """Apply pending changes to the FreeCAD document (or dry-run preview)."""
        changes, _conflicts = self.build_pending_changes()
        if dry_run or not changes:
            return 0, changes, []

        applied, errors = self.adapter.apply_changes(
            changes, transaction_name=transaction_name
        )
        if applied > 0 and not errors:
            for ch in changes:
                self.change_log.append(ChangeLogEntry.now(ch))
            # Update baselines for all committed cells.
            for row in self.rows:
                for cell in row.cells.values():
                    if cell.is_dirty:
                        cell.baseline_value = cell.current_value
                        cell.model_value = cell.current_value
                        cell.is_missing_property = False
            self.run_validation()
        return applied, changes, errors

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------
    def run_validation(self) -> List[ValidationIssue]:
        self.last_validation_issues = validate_rows(self.rows, self.rules)
        return self.last_validation_issues

    # ------------------------------------------------------------------
    # CSV Round-Trip Import / Export
    # ------------------------------------------------------------------
    def export_csv_text(self, row_ids: Optional[Set[str]] = None) -> str:
        """Serialize visible columns + stable _RefId to CSV string."""
        cols = self.visible_columns()
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow([CSV_REF_ID_HEADER, CSV_OBJ_TYPE_HEADER] + [c.label for c in cols])

        for row in self.rows:
            if row_ids is not None and row.row_id not in row_ids:
                continue
            ref_ids = ";".join(r.ref_id for r in row.object_refs)
            vals = [
                "" if row.cells.get(c.key) is None else str(row.cells[c.key].current_value)
                for c in cols
            ]
            writer.writerow([ref_ids, row.primary_ref.type_id] + vals)
        return buf.getvalue()

    def export_csv_file(self, path: str, row_ids: Optional[Set[str]] = None) -> int:
        text = self.export_csv_text(row_ids=row_ids)
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(text)
        return sum(1 for r in self.rows if row_ids is None or r.row_id in row_ids)

    def preview_csv_import_text(self, csv_text: str) -> CSVImportResult:
        """Parse CSV text and compute staged cell diffs matched by stable _RefId."""
        reader = csv.DictReader(io.StringIO(csv_text))
        if not reader.fieldnames:
            return CSVImportResult([], [], 0, 0)

        # Build lookup from ref_id -> BOMRow.
        ref_to_row: Dict[str, BOMRow] = {}
        for row in self.rows:
            ref_to_row[row.row_id] = row
            joined_refs = ";".join(r.ref_id for r in row.object_refs)
            ref_to_row[joined_refs] = row
            for ref in row.object_refs:
                ref_to_row[ref.ref_id] = row

        # Map CSV column headers to ColumnSpec (case-insensitive label or key).
        header_to_col: Dict[str, ColumnSpec] = {}
        for field_name in reader.fieldnames:
            clean = field_name.strip().lstrip("\ufeff")
            if clean in (CSV_REF_ID_HEADER, CSV_OBJ_TYPE_HEADER):
                continue
            for col in self.columns:
                if clean.lower() in (col.label.lower(), col.key.lower(), col.prop_name.lower()):
                    header_to_col[field_name] = col
                    break

        changes: List[CSVImportPreviewItem] = []
        unmatched: List[str] = []
        skipped_ro = 0
        matched_rows = 0

        for csv_row in reader:
            raw_ref = (
                csv_row.get(CSV_REF_ID_HEADER)
                or csv_row.get(f"\ufeff{CSV_REF_ID_HEADER}")
                or ""
            ).strip()
            if not raw_ref:
                continue

            target_row = ref_to_row.get(raw_ref)
            if target_row is None and ";" in raw_ref:
                first_ref = raw_ref.split(";")[0].strip()
                target_row = ref_to_row.get(first_ref)

            if target_row is None:
                unmatched.append(raw_ref)
                continue

            matched_rows += 1
            lbl_cell = target_row.cells.get("Label")
            obj_label = (
                str(lbl_cell.current_value)
                if lbl_cell is not None
                else target_row.primary_ref.obj_name
            )

            for field_name, col in header_to_col.items():
                new_val = csv_row.get(field_name)
                if new_val is None:
                    continue
                cell = target_row.cells.get(col.key)
                if cell is None:
                    continue
                if cell.is_read_only:
                    if str(new_val) != str(cell.current_value):
                        skipped_ro += 1
                    continue
                old_val = "" if cell.current_value is None else str(cell.current_value)
                if str(new_val) != old_val:
                    changes.append(
                        CSVImportPreviewItem(
                            ref_id=raw_ref,
                            row_id=target_row.row_id,
                            obj_label=obj_label,
                            column_key=col.key,
                            column_label=col.label,
                            old_value=old_val,
                            new_value=str(new_val),
                        )
                    )

        return CSVImportResult(
            changes=changes,
            unmatched_ref_ids=unmatched,
            skipped_read_only=skipped_ro,
            matched_rows=matched_rows,
        )

    def preview_csv_import_file(self, path: str) -> CSVImportResult:
        with open(path, "r", encoding="utf-8-sig", newline="") as fh:
            return self.preview_csv_import_text(fh.read())

    def apply_csv_import(self, items: Sequence[CSVImportPreviewItem]) -> int:
        applied = 0
        for item in items:
            if self.set_cell_value(item.row_id, item.column_key, item.new_value):
                applied += 1
        return applied

    # ------------------------------------------------------------------
    # Spreadsheet export helper
    # ------------------------------------------------------------------
    def sync_to_spreadsheet(
        self, sheet_name: str = "BOM_Edited"
    ) -> Tuple[bool, str]:
        cols = self.visible_columns()
        headers = [c.label for c in cols]
        rows_data = [
            [
                "" if r.cells.get(c.key) is None else str(r.cells[c.key].current_value)
                for c in cols
            ]
            for r in self.rows
        ]
        return self.adapter.sync_to_spreadsheet(headers, rows_data, sheet_name=sheet_name)
