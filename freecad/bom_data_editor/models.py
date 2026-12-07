# SPDX-License-Identifier: MIT
"""Pure data models for the BOM Data Editor workbench.

This module intentionally has zero FreeCAD or Qt dependencies so it can be
tested and reasoned about independently of the FreeCAD GUI runtime.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple


# Default property group when auto-creating missing dynamic properties on objects.
BOM_PROPERTY_GROUP = "BOM"

# Property name used to store an explicit user override for derived Quantity.
QUANTITY_OVERRIDE_PROP = "QuantityOverride"


def sanitize_property_name(display_name: str) -> str:
    """Convert a human-readable column label into a valid FreeCAD property identifier.

    Examples:
        "Sheet Number" -> "SheetNumber"
        "Sheet Name" -> "SheetName"
        "Part Number" -> "PartNumber"
        "123 Cost" -> "Prop_123Cost"
    """
    raw = display_name.strip()
    if not raw:
        return "CustomProperty"

    # If already a valid identifier, preserve it as-is.
    if raw.isidentifier():
        return raw

    # Split on non-alphanumeric separators and PascalCase join.
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", raw) if p]
    if not parts:
        return "CustomProperty"

    joined = "".join(p[0].upper() + p[1:] if p else "" for p in parts)
    if joined[0].isdigit():
        joined = f"Prop_{joined}"
    return joined


@dataclass(frozen=True)
class ObjectRef:
    """Stable internal reference to a FreeCAD document object.

    Uses internal Document.Name and Object.Name rather than Label so renamed
    or duplicated parts remain reliably linked.
    """

    doc_name: str
    obj_name: str
    type_id: str
    is_link: bool = False
    is_external_link: bool = False
    linked_doc_name: str = ""
    linked_obj_name: str = ""
    linked_obj_label: str = ""
    doc_file_name: str = ""
    linked_doc_file_name: str = ""
    parent_name: str = ""
    parent_label: str = ""
    ancestor_names: Tuple[str, ...] = ()
    assembly_path: str = ""
    depth: int = 0

    @property
    def ref_id(self) -> str:
        """Stable unique string key for round-trip export/import and maps."""
        return f"{self.doc_name}#{self.obj_name}"

    @property
    def target_doc_name(self) -> str:
        """Document where edits are applied.

        Under link_override_only policy, edits always target the local document
        object (never modifying external linked .FCStd documents).
        """
        return self.doc_name

    @property
    def target_obj_name(self) -> str:
        """Object name where edits are applied (always the local object)."""
        return self.obj_name

    @property
    def short_type(self) -> str:
        """Compact human-readable object type."""
        mapping = {
            "Assembly::AssemblyObject": "Assembly",
            "Assembly::AssemblyLink": "SubAssembly",
            "App::Part": "Part",
            "App::Link": "Link",
            "App::LinkElement": "LinkElement",
            "App::LinkGroup": "LinkGroup",
            "PartDesign::Body": "Body",
            "Part::Feature": "Solid",
            "Part::FeaturePython": "Feature",
            "App::DocumentObjectGroup": "Group",
            "Spreadsheet::Row": "Sheet Row",
        }
        return mapping.get(self.type_id, self.type_id.split("::")[-1])


@dataclass
class ColumnSpec:
    """Definition of a column displayed in the BOM Data Editor table."""

    key: str
    label: str
    prop_name: str
    is_derived: bool = False
    allow_override: bool = False
    override_prop_name: str = ""
    default_prop_type: str = "App::PropertyString"
    editable: bool = True
    visible: bool = True
    width: int = 130
    aliases: Tuple[str, ...] = ()
    sheet_col_index: int = -1

    @classmethod
    def from_bom_sheet_header(cls, header: str, col_index: int) -> "ColumnSpec":
        """Build a ColumnSpec mapped to a FreeCAD BOM spreadsheet column header."""
        clean = header.strip()
        lower = clean.lower()

        if lower in ("index", "item", "item #", "number", "item number", "#"):
            return cls(
                key="ItemNumber",
                label=clean or "Index",
                prop_name="",
                is_derived=True,
                editable=False,
                width=70,
                sheet_col_index=col_index,
            )
        if lower in ("name", "label", "part", "part name"):
            return cls(
                key="Label",
                label=clean or "Name",
                prop_name="Label",
                default_prop_type="App::PropertyString",
                editable=True,
                width=175,
                aliases=("Label",),
                sheet_col_index=col_index,
            )
        if lower in ("description", "desc", "label2"):
            return cls(
                key="Description",
                label=clean or "Description",
                prop_name="Description",
                default_prop_type="App::PropertyString",
                editable=True,
                width=220,
                aliases=("Description", "Label2"),
                sheet_col_index=col_index,
            )
        if lower in ("file name", "filename", "file", "document"):
            return cls(
                key="FileName",
                label=clean or "File Name",
                prop_name="",
                is_derived=True,
                editable=False,
                width=145,
                sheet_col_index=col_index,
            )
        if lower in ("qty", "quantity"):
            return cls(
                key="Quantity",
                label=clean or "Quantity",
                prop_name="",
                is_derived=True,
                allow_override=True,
                override_prop_name=QUANTITY_OVERRIDE_PROP,
                default_prop_type="App::PropertyInteger",
                editable=False,
                width=85,
                aliases=("QuantityOverride", "Qty", "Quantity"),
                sheet_col_index=col_index,
            )
        # Assembly::BomObject supports '.PropName' columns referencing object properties directly.
        if clean.startswith(".") and len(clean) > 1:
            raw_prop = clean[1:].strip()
            prop_name = sanitize_property_name(raw_prop)
            aliases = (raw_prop, prop_name) if raw_prop != prop_name else (prop_name,)
            return cls(
                key=prop_name,
                label=clean,
                prop_name=prop_name,
                default_prop_type="App::PropertyString",
                editable=True,
                width=140,
                aliases=aliases,
                sheet_col_index=col_index,
            )

        spec = cls.from_custom_name(clean)
        spec.sheet_col_index = col_index
        return spec

    @classmethod
    def from_custom_name(cls, display_name: str) -> "ColumnSpec":
        """Create a ColumnSpec for an arbitrary user-requested column."""
        clean = display_name.strip()
        lower = clean.lower()

        if lower in ("item", "number", "item number", "#"):
            return cls(
                key="ItemNumber",
                label="Item #",
                prop_name="",
                is_derived=True,
                editable=False,
                width=70,
            )
        if lower in ("qty", "quantity"):
            return cls(
                key="Quantity",
                label="Quantity",
                prop_name="",
                is_derived=True,
                allow_override=True,
                override_prop_name=QUANTITY_OVERRIDE_PROP,
                default_prop_type="App::PropertyInteger",
                editable=False,
                width=85,
                aliases=("Qty", "Quantity", "QuantityOverride"),
            )
        if lower == "parent":
            return cls(
                key="Parent",
                label="Parent",
                prop_name="",
                is_derived=True,
                editable=False,
                width=130,
            )
        if lower == "type":
            return cls(
                key="Type",
                label="Type",
                prop_name="",
                is_derived=True,
                editable=False,
                width=90,
            )
        if lower == "label":
            return cls(
                key="Label",
                label="Label",
                prop_name="Label",
                default_prop_type="App::PropertyString",
                editable=True,
                width=170,
            )
        if clean.startswith(".") and len(clean) > 1:
            raw_prop = clean[1:].strip()
            prop_name = sanitize_property_name(raw_prop)
            aliases = (raw_prop, prop_name) if raw_prop != prop_name else (prop_name,)
            return cls(
                key=prop_name,
                label=clean,
                prop_name=prop_name,
                default_prop_type="App::PropertyString",
                editable=True,
                width=140,
                aliases=aliases,
            )

        prop_name = sanitize_property_name(clean)
        aliases = (prop_name, clean) if clean != prop_name else (prop_name,)
        return cls(
            key=prop_name,
            label=clean,
            prop_name=prop_name,
            default_prop_type="App::PropertyString",
            editable=True,
            width=140,
            aliases=aliases,
        )


def default_columns() -> List[ColumnSpec]:
    """Return the default column layout tailored to mechanical/assembly BOMs."""
    return [
        ColumnSpec(
            key="ItemNumber",
            label="Item #",
            prop_name="",
            is_derived=True,
            editable=False,
            width=68,
        ),
        ColumnSpec(
            key="Label",
            label="Label",
            prop_name="Label",
            default_prop_type="App::PropertyString",
            editable=True,
            width=175,
        ),
        ColumnSpec(
            key="Description",
            label="Description",
            prop_name="Description",
            default_prop_type="App::PropertyString",
            editable=True,
            width=210,
            aliases=("Description", "Label2"),
        ),
        ColumnSpec(
            key="PartNumber",
            label="PartNumber",
            prop_name="PartNumber",
            default_prop_type="App::PropertyString",
            editable=True,
            width=135,
            aliases=("PartNumber", "Part_Number", "PartNo", "PN"),
        ),
        ColumnSpec(
            key="Material",
            label="Material",
            prop_name="Material",
            default_prop_type="App::PropertyString",
            editable=True,
            width=130,
            aliases=("Material", "MaterialName"),
        ),
        ColumnSpec(
            key="Remarks",
            label="Remarks",
            prop_name="Remarks",
            default_prop_type="App::PropertyString",
            editable=True,
            width=170,
            aliases=("Remarks", "Notes", "Comment"),
        ),
        ColumnSpec(
            key="SheetNumber",
            label="Sheet Number",
            prop_name="SheetNumber",
            default_prop_type="App::PropertyString",
            editable=True,
            width=110,
            aliases=("SheetNumber", "Sheet_Number", "SheetNo"),
        ),
        ColumnSpec(
            key="SheetName",
            label="Sheet Name",
            prop_name="SheetName",
            default_prop_type="App::PropertyString",
            editable=True,
            width=140,
            aliases=("SheetName", "Sheet_Name"),
        ),
        ColumnSpec(
            key="Quantity",
            label="Quantity",
            prop_name="",
            is_derived=True,
            allow_override=True,
            override_prop_name=QUANTITY_OVERRIDE_PROP,
            default_prop_type="App::PropertyInteger",
            editable=False,
            width=85,
            aliases=("QuantityOverride", "Qty", "Quantity"),
        ),
        ColumnSpec(
            key="Parent",
            label="Parent",
            prop_name="",
            is_derived=True,
            editable=False,
            width=135,
        ),
        ColumnSpec(
            key="Type",
            label="Type",
            prop_name="",
            is_derived=True,
            editable=False,
            width=85,
        ),
    ]


@dataclass
class CellState:
    """Tracks baseline, edited, and live model state for one cell."""

    baseline_value: Any = ""
    current_value: Any = ""
    model_value: Any = ""
    prop_name: str = ""
    prop_type: str = "App::PropertyString"
    is_read_only: bool = False
    read_only_reason: str = ""
    is_expression_driven: bool = False
    is_derived: bool = False
    is_override: bool = False
    is_missing_property: bool = False
    is_link_local: bool = False
    is_mixed: bool = False
    validation_errors: List[str] = field(default_factory=list)

    @property
    def is_dirty(self) -> bool:
        return _normalize_compare(self.current_value) != _normalize_compare(
            self.baseline_value
        )

    @property
    def has_conflict(self) -> bool:
        """True when both the model and the BOM buffer diverged from baseline."""
        if not self.is_dirty:
            return False
        model_changed = _normalize_compare(self.model_value) != _normalize_compare(
            self.baseline_value
        )
        values_differ = _normalize_compare(self.model_value) != _normalize_compare(
            self.current_value
        )
        return model_changed and values_differ

    def revert(self) -> None:
        self.current_value = self.baseline_value


def _normalize_compare(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


@dataclass
class BOMRow:
    """Represents a single row in the BOM table (instance or grouped summary)."""

    row_id: str
    item_number: str
    object_refs: List[ObjectRef]
    cells: Dict[str, CellState] = field(default_factory=dict)
    is_grouped: bool = False
    derived_quantity: int = 1
    sheet_row_index: int = 0
    sheet_cell_map: Dict[str, str] = field(default_factory=dict)

    @property
    def primary_ref(self) -> ObjectRef:
        return self.object_refs[0]

    @property
    def has_model_objects(self) -> bool:
        return any(r.type_id != "Spreadsheet::Row" for r in self.object_refs)

    @property
    def is_dirty(self) -> bool:
        return any(cell.is_dirty for cell in self.cells.values())

    @property
    def has_conflict(self) -> bool:
        return any(cell.has_conflict for cell in self.cells.values())

    @property
    def has_validation_errors(self) -> bool:
        return any(bool(cell.validation_errors) for cell in self.cells.values())


@dataclass
class PendingChange:
    """A single concrete property write queued to be applied to a FreeCAD object."""

    row_id: str
    ref: ObjectRef
    obj_label: str
    column_key: str
    column_label: str
    prop_name: str
    old_value: Any
    new_value: Any
    prop_type: str = "App::PropertyString"
    prop_group: str = BOM_PROPERTY_GROUP
    will_create_property: bool = False
    is_override: bool = False
    is_link_local: bool = False
    conflict_model_value: Optional[Any] = None
    sheet_name: str = ""
    sheet_cell_addr: str = ""
    spreadsheet_only: bool = False

    @property
    def action_summary(self) -> str:
        tags = []
        if self.spreadsheet_only:
            tags.append(f"BOM Cell ({self.sheet_cell_addr})" if self.sheet_cell_addr else "BOM Only")
        elif self.will_create_property:
            tags.append(f"New Prop ({self.prop_group})")
        else:
            tags.append("Update Model")
        if self.sheet_cell_addr and not self.spreadsheet_only:
            tags.append(f"BOM {self.sheet_cell_addr}")
        if self.is_link_local:
            tags.append("Link Override")
        if self.is_override:
            tags.append("Qty Override")
        if self.conflict_model_value is not None:
            tags.append("CONFLICT")
        return " | ".join(tags)


@dataclass
class SyncConflict:
    """Represents a two-way sync conflict on a specific row/column."""

    row_id: str
    ref_id: str
    obj_label: str
    column_key: str
    column_label: str
    baseline_value: Any
    bom_value: Any
    model_value: Any
    resolution: str = "keep_bom"  # "keep_bom", "keep_model", "skip"


@dataclass
class FindMatch:
    """Preview item for a Find & Replace operation."""

    row_id: str
    obj_label: str
    column_key: str
    column_label: str
    old_value: str
    new_value: str


@dataclass
class BulkFillPreviewItem:
    """Preview item for a Bulk Fill operation."""

    row_id: str
    obj_label: str
    column_key: str
    column_label: str
    old_value: str
    new_value: str
    skipped_reason: str = ""


@dataclass
class ChangeLogEntry:
    """Audit record for an applied property edit."""

    timestamp: str
    doc_name: str
    obj_name: str
    obj_label: str
    prop_name: str
    old_value: str
    new_value: str
    created_property: bool = False
    is_link_local: bool = False
    is_override: bool = False

    @classmethod
    def now(
        cls,
        change: PendingChange,
    ) -> "ChangeLogEntry":
        return cls(
            timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            doc_name=change.ref.target_doc_name,
            obj_name=change.ref.target_obj_name,
            obj_label=change.obj_label,
            prop_name=change.prop_name,
            old_value="" if change.old_value is None else str(change.old_value),
            new_value="" if change.new_value is None else str(change.new_value),
            created_property=change.will_create_property,
            is_link_local=change.is_link_local,
            is_override=change.is_override,
        )


@dataclass
class ValidationRule:
    """Configurable validation rule applied to a BOM column."""

    rule_id: str
    column_key: str
    rule_type: str  # "required", "regex", "allowed_values", "unique"
    parameter: str = ""  # regex pattern or comma-separated allowed values
    message: str = ""
    enabled: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "column_key": self.column_key,
            "rule_type": self.rule_type,
            "parameter": self.parameter,
            "message": self.message,
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ValidationRule":
        return cls(
            rule_id=str(data.get("rule_id", "")),
            column_key=str(data.get("column_key", "")),
            rule_type=str(data.get("rule_type", "required")),
            parameter=str(data.get("parameter", "")),
            message=str(data.get("message", "")),
            enabled=bool(data.get("enabled", True)),
        )


@dataclass
class ValidationIssue:
    """A single validation failure on a row/column."""

    row_id: str
    obj_label: str
    column_key: str
    rule_id: str
    message: str
