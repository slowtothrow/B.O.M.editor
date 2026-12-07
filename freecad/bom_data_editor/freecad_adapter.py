# SPDX-License-Identifier: MIT
"""FreeCAD model adapter and BillOfMaterials workbench integration.

Isolates all FreeCAD App/Gui API calls behind a clean adapter interface so the
core BOM editing engine remains decoupled and unit-testable outside FreeCAD.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from ._log import log_ignored
from .models import (
    BOM_PROPERTY_GROUP,
    QUANTITY_OVERRIDE_PROP,
    ColumnSpec,
    ObjectRef,
    PendingChange,
)


_CELL_ADDR_RE = re.compile(r"^([A-Za-z]+)(\d+)$")


def col_index_to_letter(idx: int) -> str:
    """Convert 0-based column index to Excel/FreeCAD column letters (0->A, 26->AA)."""
    result = ""
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


def parse_cell_address(addr: str) -> Optional[Tuple[int, int]]:
    """Parse 'C2' -> (2, 2) where col is 0-based and row is 1-based."""
    m = _CELL_ADDR_RE.match(addr.strip())
    if not m:
        return None
    letters, row_str = m.group(1).upper(), m.group(2)
    col = 0
    for ch in letters:
        col = col * 26 + (ord(ch) - ord("A") + 1)
    return col - 1, int(row_str)


def is_bom_spreadsheet(obj: Any) -> bool:
    """Return True if obj is a FreeCAD Assembly BOM or Spreadsheet::Sheet."""
    if obj is None:
        return False
    type_id = getattr(obj, "TypeId", "")
    return type_id in ("Assembly::BomObject", "Spreadsheet::Sheet")


def is_assembly_bom_object(obj: Any) -> bool:
    """Return True if obj is specifically a core Assembly::BomObject."""
    return obj is not None and getattr(obj, "TypeId", "") == "Assembly::BomObject"


# Types that represent BOM-relevant structural/part entities.
BOM_INCLUDED_TYPES: Tuple[str, ...] = (
    "Assembly::AssemblyObject",
    "Assembly::AssemblyLink",
    "App::Part",
    "App::Link",
    "App::LinkElement",
    "App::LinkGroup",
    "PartDesign::Body",
    "Part::Feature",
    "Part::FeaturePython",
    "Part::Box",
    "Part::Cylinder",
    "Part::Sphere",
    "Part::Cone",
    "Part::Torus",
    "Part::Compound",
    "Part::Fuse",
    "Part::Cut",
    "Part::Common",
    "Part::MultiFuse",
    "Part::MultiCommon",
    "Part::Fillet",
    "Part::Chamfer",
    "Part::Mirroring",
    "Part::Offset",
    "Part::Thickness",
    "Part::Extrusion",
    "Part::Revolution",
    "Part::Loft",
    "Part::Sweep",
    "Draft::",
    "Arch::",
    "BIM::",
)

# Types that should always be excluded even if they inherit from Part::Feature.
BOM_EXCLUDED_TYPES: Tuple[str, ...] = (
    "App::Origin",
    "App::Plane",
    "App::Line",
    "App::Placement",
    "App::Annotation",
    "App::DocumentObjectGroup",
    "App::VarSet",
    "Assembly::BomObject",
    "Assembly::BomGroup",
    "Assembly::JointGroup",
    "Assembly::JointObject",
    "Assembly::ViewGroup",
    "Assembly::SimulationGroup",
    "Sketcher::SketchObject",
    "PartDesign::CoordinateSystem",
    "PartDesign::Plane",
    "PartDesign::Line",
    "PartDesign::Point",
    "PartDesign::ShapeBinder",
    "PartDesign::SubShapeBinder",
    "PartDesign::Pad",
    "PartDesign::Pocket",
    "PartDesign::Revolution",
    "PartDesign::Groove",
    "PartDesign::Fillet",
    "PartDesign::Chamfer",
    "PartDesign::Hole",
    "PartDesign::Draft",
    "PartDesign::Thickness",
    "PartDesign::Mirrored",
    "PartDesign::LinearPattern",
    "PartDesign::PolarPattern",
    "PartDesign::MultiTransform",
    "PartDesign::Additive",
    "PartDesign::Subtractive",
    "PartDesign::Boolean",
    "Spreadsheet::Sheet",
    "TechDraw::",
    "Drawing::",
    "Fem::",
    "Cam::",
    "Path::",
    "Material::",
)

CONTAINER_TYPES: Set[str] = {
    "Assembly::AssemblyObject",
    "Assembly::AssemblyLink",
    "App::Part",
    "App::DocumentObjectGroup",
    "App::LinkGroup",
}

READ_ONLY_STATUSES: Set[str] = {"ReadOnly", "Immutable"}


@dataclass
class PropertySnapshot:
    """Result of reading one property from a model object."""

    value: Any = ""
    prop_name: str = ""
    prop_type: str = "App::PropertyString"
    exists_on_target: bool = False
    is_read_only: bool = False
    read_only_reason: str = ""
    is_expression_driven: bool = False
    is_link_local: bool = False


def is_bom_object_type(type_id: str) -> bool:
    """Return True if a FreeCAD TypeId represents a BOM-relevant part or assembly."""
    if not type_id:
        return False
    for excluded in BOM_EXCLUDED_TYPES:
        if type_id == excluded or type_id.startswith(excluded):
            return False
    for included in BOM_INCLUDED_TYPES:
        if type_id == included or type_id.startswith(included):
            return True
    return False


def is_container_type(type_id: str) -> bool:
    return type_id in CONTAINER_TYPES


def _get_property_list(obj: Any) -> List[str]:
    props = getattr(obj, "PropertiesList", None)
    if props is None:
        return []
    return list(props)


def _get_expression_map(obj: Any) -> Dict[str, str]:
    exprs = getattr(obj, "ExpressionEngine", None)
    if not exprs:
        return {}
    result: Dict[str, str] = {}
    for item in exprs:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            result[str(item[0])] = str(item[1])
    return result


def _get_property_status(obj: Any, prop_name: str) -> Set[str]:
    fn = getattr(obj, "getPropertyStatus", None)
    if callable(fn):
        try:
            statuses = fn(prop_name)
            return {str(s) for s in statuses}
        except Exception:
            return set()
    return set()


def _get_property_type(obj: Any, prop_name: str) -> str:
    fn = getattr(obj, "getTypeIdOfProperty", None)
    if callable(fn):
        try:
            t = fn(prop_name)
            if t:
                return str(t)
        except Exception as exc:
            log_ignored(f"property type of {prop_name}", exc)
    return "App::PropertyString"


def _resolve_existing_prop_name(obj: Any, col: ColumnSpec) -> Optional[str]:
    """Find an existing property on obj matching col.prop_name or col.aliases."""
    prop_list = _get_property_list(obj)
    if not prop_list:
        return None
    prop_set = set(prop_list)
    lower_map = {p.lower(): p for p in prop_list}

    candidates = [col.prop_name] + list(col.aliases)
    for cand in candidates:
        if not cand:
            continue
        if cand in prop_set:
            return cand
        match = lower_map.get(cand.lower())
        if match is not None:
            return match
    return None


def _stringify_value(val: Any) -> str:
    if val is None:
        return ""
    # FreeCAD Quantity objects have UserString.
    user_str = getattr(val, "UserString", None)
    if isinstance(user_str, str):
        return user_str
    # FreeCAD Material objects (App::Material / Materials::Material) may expose Name.
    if hasattr(val, "Name") and not isinstance(val, (str, int, float, bool)):
        name = getattr(val, "Name", "")
        if isinstance(name, str) and name:
            return name
    return str(val)


def coerce_value_for_property(
    raw_value: Any,
    prop_type: str,
    existing_value: Any = None,
    obj: Any = None,
    prop_name: str = "",
) -> Any:
    """Convert a string/scalar from the BOM table to the target FreeCAD property type."""
    text = "" if raw_value is None else str(raw_value).strip()

    if prop_type in ("App::PropertyString", "App::PropertyFile", "App::PropertyFont"):
        return "" if raw_value is None else str(raw_value)

    if prop_type in ("App::PropertyInteger", "App::PropertyIntegerConstraint"):
        if text == "":
            return 0
        return int(round(float(text)))

    if prop_type in (
        "App::PropertyFloat",
        "App::PropertyFloatConstraint",
        "App::PropertyPercent",
    ):
        if text == "":
            return 0.0
        return float(text)

    if prop_type == "App::PropertyBool":
        return text.lower() in ("true", "1", "yes", "y", "on")

    if prop_type == "App::PropertyEnumeration":
        if obj is not None and prop_name:
            get_enums = getattr(obj, "getEnumerationsOfProperty", None)
            if callable(get_enums):
                allowed = list(get_enums(prop_name) or [])
                if allowed and text not in allowed:
                    raise ValueError(
                        f"Value '{text}' is not a valid enumeration option for {prop_name}. "
                        f"Allowed: {', '.join(allowed)}"
                    )
        return text

    if "Quantity" in prop_type or prop_type in (
        "App::PropertyLength",
        "App::PropertyDistance",
        "App::PropertyAngle",
        "App::PropertyMass",
        "App::PropertyArea",
        "App::PropertyVolume",
    ):
        # FreeCAD accepts unit strings (e.g. "12.5 mm") or floats directly.
        if text == "":
            return 0.0
        try:
            return float(text)
        except ValueError:
            return text

    return "" if raw_value is None else str(raw_value)


class FreeCADAdapter:
    """Concrete adapter bridging BOMEditorEngine and a FreeCAD document.

    Accepts an optional ``doc`` for testing with mock documents; when omitted,
    uses ``FreeCAD.ActiveDocument``.
    """

    def __init__(self, doc: Any = None, app_module: Any = None, gui_module: Any = None):
        self._explicit_doc = doc
        self._app = app_module
        self._gui = gui_module

    @property
    def app(self) -> Any:
        if self._app is None:
            import FreeCAD as App  # type: ignore

            self._app = App
        return self._app

    @property
    def gui(self) -> Any:
        if self._gui is None:
            try:
                import FreeCADGui as Gui  # type: ignore

                self._gui = Gui
            except Exception:
                self._gui = None
        return self._gui

    def get_active_document(self) -> Any:
        if self._explicit_doc is not None:
            return self._explicit_doc
        return getattr(self.app, "ActiveDocument", None)

    def get_document_by_name(self, doc_name: str) -> Any:
        if self._explicit_doc is not None:
            if getattr(self._explicit_doc, "Name", "") == doc_name:
                return self._explicit_doc
            return None
        get_doc = getattr(self.app, "getDocument", None)
        if callable(get_doc):
            try:
                return get_doc(doc_name)
            except Exception:
                return None
        return None

    def get_object(self, ref: ObjectRef) -> Any:
        doc = self.get_document_by_name(ref.target_doc_name)
        if doc is None:
            return None
        return doc.getObject(ref.target_obj_name)

    def get_selected_ref_ids(self) -> Set[str]:
        """Return ref_ids currently selected in FreeCAD's 3D view or tree."""
        if self.gui is None:
            return set()
        sel_api = getattr(self.gui, "Selection", None)
        if sel_api is None:
            return set()
        try:
            selected = sel_api.getSelection()
        except Exception:
            return set()
        result: Set[str] = set()
        for obj in selected:
            doc = getattr(obj, "Document", None)
            doc_name = getattr(doc, "Name", "") if doc is not None else ""
            obj_name = getattr(obj, "Name", "")
            if doc_name and obj_name:
                result.add(f"{doc_name}#{obj_name}")
        return result

    def list_bom_spreadsheets(self) -> List[Any]:
        """Return all BOM/Spreadsheet objects in the active document (Assembly BOMs first)."""
        doc = self.get_active_document()
        if doc is None:
            return []
        objs = [obj for obj in getattr(doc, "Objects", []) if is_bom_spreadsheet(obj)]

        def _sort_key(obj: Any) -> Tuple[int, str]:
            tid = getattr(obj, "TypeId", "")
            lbl = (getattr(obj, "Label", "") or getattr(obj, "Name", "")).lower()
            if tid == "Assembly::BomObject":
                rank = 0
            elif "bom" in lbl or "bill" in lbl:
                rank = 1
            else:
                rank = 2
            return (rank, lbl)

        objs.sort(key=_sort_key)
        return objs

    def get_selected_bom_spreadsheet(self) -> Optional[Any]:
        """Return the currently selected BOM/Spreadsheet object from FreeCAD's tree, if any."""
        if self.gui is None:
            return None
        sel_api = getattr(self.gui, "Selection", None)
        if sel_api is None:
            return None
        try:
            selected = list(sel_api.getSelection() or [])
        except Exception:
            return None
        document = self.get_active_document()
        for obj in selected:
            if getattr(obj, "Document", None) is not document:
                continue
            if is_bom_spreadsheet(obj):
                return obj
            tid = getattr(obj, "TypeId", "")
            if tid == "Assembly::BomGroup":
                for child in getattr(obj, "Group", []) or []:
                    if is_bom_spreadsheet(child):
                        return child
            if tid == "Assembly::AssemblyObject":
                for child in getattr(obj, "Group", []) or []:
                    if is_bom_spreadsheet(child):
                        return child
                    if getattr(child, "TypeId", "") == "Assembly::BomGroup":
                        for sub in getattr(child, "Group", []) or []:
                            if is_bom_spreadsheet(sub):
                                return sub
        return None

    def get_bom_spreadsheet(self, sheet_name: str) -> Optional[Any]:
        doc = self.get_active_document()
        if doc is None or not sheet_name:
            return None
        obj = doc.getObject(sheet_name)
        return obj if is_bom_spreadsheet(obj) else None

    def get_bom_owning_assembly_name(self, sheet: Any) -> str:
        """Return the owning Assembly::AssemblyObject Name for a BOM spreadsheet, if any."""
        owner = self._get_bom_owning_assembly(sheet)
        return getattr(owner, "Name", "") if owner is not None else ""

    def get_bom_owning_assembly_label(self, sheet: Any) -> str:
        """Return the owning Assembly::AssemblyObject Label for a BOM spreadsheet, if any."""
        owner = self._get_bom_owning_assembly(sheet)
        if owner is None:
            return ""
        return str(getattr(owner, "Label", "") or getattr(owner, "Name", ""))

    @staticmethod
    def _get_bom_owning_assembly(sheet: Any) -> Optional[Any]:
        visited: Set[str] = set()
        queue = list(getattr(sheet, "InList", []) or [])
        while queue:
            parent = queue.pop(0)
            pname = getattr(parent, "Name", "")
            if not pname or pname in visited:
                continue
            visited.add(pname)
            ptype = getattr(parent, "TypeId", "")
            if ptype in ("Assembly::AssemblyObject", "App::Part"):
                return parent
            queue.extend(getattr(parent, "InList", []) or [])
        return None

    @staticmethod
    def _read_sheet_cell_text(sheet: Any, addr: str) -> str:
        get_fn = getattr(sheet, "get", None)
        if callable(get_fn):
            try:
                val = get_fn(addr)
                if val is not None:
                    if isinstance(val, float) and val.is_integer():
                        return str(int(val))
                    return _stringify_value(val)
            except Exception as exc:
                log_ignored(f"computed value of cell {addr}", exc)
        get_contents = getattr(sheet, "getContents", None)
        if callable(get_contents):
            try:
                raw = str(get_contents(addr) or "")
                if raw.startswith("'"):
                    return raw[1:]
                return raw
            except Exception as exc:
                log_ignored(f"contents of cell {addr}", exc)
        cells_dict = getattr(sheet, "cells", None)
        if isinstance(cells_dict, dict):
            raw = str(cells_dict.get(addr, "") or "")
            return raw[1:] if raw.startswith("'") else raw
        return ""

    @staticmethod
    def _write_sheet_cell(sheet: Any, addr: str, value: Any) -> None:
        text = "" if value is None else str(value)
        if text == "":
            clear_fn = getattr(sheet, "clear", None)
            if callable(clear_fn):
                try:
                    clear_fn(addr)
                    return
                except Exception as exc:
                    log_ignored(f"clearing cell {addr}", exc)
        if text.startswith("="):
            text = f"'{text}"
        sheet.set(addr, text)

    def read_bom_spreadsheet(self, sheet: Any) -> Tuple[List[str], List[Dict[str, Any]]]:
        """Read column headers and row dictionaries from an Assembly::BomObject or Spreadsheet::Sheet."""
        if sheet is None:
            return [], []

        used_addrs: List[str] = []
        get_used = getattr(sheet, "getUsedCells", None)
        if callable(get_used):
            try:
                used_addrs = list(get_used() or [])
            except Exception:
                used_addrs = []
        elif isinstance(getattr(sheet, "cells", None), dict):
            used_addrs = list(sheet.cells.keys())

        max_col = -1
        max_row = 1
        for addr in used_addrs:
            parsed = parse_cell_address(addr)
            if parsed is None:
                continue
            c_idx, r_idx = parsed
            if c_idx > max_col:
                max_col = c_idx
            if r_idx > max_row:
                max_row = r_idx

        # Prefer Assembly::BomObject.columnsNames when present; supplement from row 1 cells.
        col_names_prop = list(getattr(sheet, "columnsNames", []) or [])
        num_cols = max(len(col_names_prop), max_col + 1)
        headers: List[str] = []
        for c_idx in range(num_cols):
            cell_hdr = self._read_sheet_cell_text(sheet, f"{col_index_to_letter(c_idx)}1").strip()
            if c_idx < len(col_names_prop) and str(col_names_prop[c_idx]).strip():
                headers.append(str(col_names_prop[c_idx]).strip())
            elif cell_hdr:
                headers.append(cell_hdr)
            else:
                headers.append(f"Column_{col_index_to_letter(c_idx)}")

        # Trim trailing completely empty columns.
        while headers and headers[-1].startswith("Column_") and len(headers) > max_col + 1:
            headers.pop()

        rows: List[Dict[str, Any]] = []
        for r_idx in range(2, max_row + 1):
            values: Dict[int, str] = {}
            addrs: Dict[int, str] = {}
            has_any = False
            for c_idx in range(len(headers)):
                addr = f"{col_index_to_letter(c_idx)}{r_idx}"
                val = self._read_sheet_cell_text(sheet, addr)
                values[c_idx] = val
                addrs[c_idx] = addr
                if val.strip() != "":
                    has_any = True
            if has_any:
                rows.append({"sheet_row": r_idx, "values": values, "addrs": addrs})

        return headers, rows

    def add_bom_column(
        self,
        sheet_name: str,
        column_header: str,
    ) -> Tuple[int, str]:
        """Append a new column to an Assembly::BomObject or Spreadsheet::Sheet.

        Returns (new_col_index, error_message). On failure returns (-1, reason).
        """
        header = column_header.strip()
        if not header:
            return -1, "Column name cannot be empty."
        doc = self.get_active_document()
        if doc is None:
            return -1, "No active FreeCAD document."
        sheet = self.get_bom_spreadsheet(sheet_name)
        if sheet is None:
            return -1, f"BOM spreadsheet '{sheet_name}' not found."

        headers, _rows = self.read_bom_spreadsheet(sheet)
        for idx, existing in enumerate(headers):
            if existing.strip().lower() == header.lower():
                return idx, ""

        has_tx = callable(getattr(doc, "openTransaction", None))
        if has_tx:
            doc.openTransaction(f"BOM Data Editor: Add Column '{header}'")
        try:
            if is_assembly_bom_object(sheet) and hasattr(sheet, "columnsNames"):
                col_names = list(getattr(sheet, "columnsNames", []) or [])
                col_names.append(header)
                sheet.columnsNames = col_names
                new_idx = len(col_names) - 1
            else:
                new_idx = len(headers)
                self._write_sheet_cell(sheet, f"{col_index_to_letter(new_idx)}1", header)

            if has_tx:
                doc.commitTransaction()
            recompute = getattr(doc, "recompute", None)
            if callable(recompute):
                recompute()
            return new_idx, ""
        except Exception as exc:
            if has_tx and callable(getattr(doc, "abortTransaction", None)):
                doc.abortTransaction()
            return -1, f"Failed adding column '{header}': {exc}"

    def write_bom_spreadsheet_cells(
        self,
        sheet_name: str,
        cell_updates: List[Tuple[str, str]],
        transaction_name: str = "BOM Data Editor: Update Spreadsheet from Manual Edits",
    ) -> Tuple[int, List[str]]:
        """Update specific cells on a BOM spreadsheet inside a single Undo transaction."""
        if not cell_updates:
            return 0, []
        doc = self.get_active_document()
        if doc is None:
            return 0, ["No active FreeCAD document."]
        sheet = self.get_bom_spreadsheet(sheet_name)
        if sheet is None:
            return 0, [f"BOM spreadsheet '{sheet_name}' not found."]

        has_tx = callable(getattr(doc, "openTransaction", None))
        if has_tx:
            doc.openTransaction(transaction_name)
        try:
            written = 0
            for addr, val in cell_updates:
                self._write_sheet_cell(sheet, addr, val)
                written += 1
            if has_tx:
                doc.commitTransaction()
            recompute = getattr(doc, "recompute", None)
            if callable(recompute) and written > 0:
                recompute()
            return written, []
        except Exception as exc:
            if has_tx and callable(getattr(doc, "abortTransaction", None)):
                doc.abortTransaction()
            return 0, [f"Failed updating spreadsheet '{sheet_name}': {exc}"]

    def select_objects(self, refs: Iterable[ObjectRef], fit_view: bool = False) -> None:
        """Highlight the given ObjectRefs in FreeCAD's selection and optionally zoom."""
        if self.gui is None:
            return
        sel_api = getattr(self.gui, "Selection", None)
        if sel_api is None:
            return
        try:
            sel_api.clearSelection()
            for ref in refs:
                obj = self.get_object(ref)
                if obj is not None:
                    sel_api.addSelection(obj)
            if fit_view:
                doc_gui = getattr(self.gui, "ActiveDocument", None)
                active_view = getattr(doc_gui, "ActiveView", None) if doc_gui else None
                if active_view is not None and hasattr(active_view, "fitSelection"):
                    active_view.fitSelection()
        except Exception as exc:
            log_ignored("selecting objects in the 3D view", exc)

    def collect_bom_objects(self) -> List[Tuple[str, ObjectRef]]:
        """Traverse the active document and return (item_number, ObjectRef) pairs."""
        doc = self.get_active_document()
        if doc is None:
            return []

        doc_name = getattr(doc, "Name", "Unnamed")
        doc_file_name = str(getattr(doc, "FileName", "") or "")
        objects = list(getattr(doc, "Objects", None) or getattr(doc, "RootObjects", []))
        # RootObjects excludes geometry referenced by TechDraw; use group ownership instead.
        owned_names: Set[str] = set()
        for owner in objects:
            for attribute in ("Group", "ElementList"):
                children = getattr(owner, attribute, None)
                if isinstance(children, (list, tuple)):
                    owned_names.update(
                        child.Name
                        for child in children
                        if getattr(child, "Document", doc) is doc
                    )
        root_objects = [obj for obj in objects if obj.Name not in owned_names]
        results: List[Tuple[str, ObjectRef]] = []
        visited: Set[str] = set()

        def _children_of(obj: Any) -> List[Any]:
            type_id = getattr(obj, "TypeId", "")
            if type_id == "PartDesign::Body":
                # Do not descend into internal Pad/Pocket/Sketch features of a Body.
                return []
            if type_id in ("App::Link", "Assembly::AssemblyLink"):
                # Under link_override_only we represent the Link itself as a BOM line.
                return []
            group = getattr(obj, "Group", None)
            if isinstance(group, (list, tuple)):
                return list(group)
            if type_id == "App::LinkGroup":
                el = getattr(obj, "ElementList", None)
                if isinstance(el, (list, tuple)):
                    return list(el)
            return []

        def _walk(
            objs: List[Any],
            parent_name: str,
            parent_label: str,
            ancestor_names: Tuple[str, ...],
            path_prefix: str,
            number_prefix: str,
            depth: int,
        ) -> None:
            idx = 0
            for obj in objs:
                obj_name = getattr(obj, "Name", "")
                if not obj_name or obj_name in visited:
                    continue
                type_id = getattr(obj, "TypeId", "")
                obj_label = getattr(obj, "Label", obj_name)

                # Groups are transparent organizational folders: walk their children.
                if type_id == "App::DocumentObjectGroup":
                    visited.add(obj_name)
                    group_path = f"{path_prefix}/{obj_label}" if path_prefix else obj_label
                    _walk(
                        _children_of(obj),
                        parent_name=obj_name,
                        parent_label=obj_label,
                        ancestor_names=ancestor_names + (obj_name,),
                        path_prefix=group_path,
                        number_prefix=number_prefix,
                        depth=depth,
                    )
                    continue

                if not is_bom_object_type(type_id):
                    continue

                visited.add(obj_name)
                idx += 1
                item_no = f"{number_prefix}.{idx}" if number_prefix else str(idx)
                current_path = f"{path_prefix}/{obj_label}" if path_prefix else obj_label

                is_link = type_id in ("App::Link", "Assembly::AssemblyLink")
                is_external_link = False
                linked_doc_name = ""
                linked_obj_name = ""
                linked_obj_label = ""
                linked_doc_file_name = ""
                if is_link:
                    linked = getattr(obj, "LinkedObject", None)
                    if linked is not None:
                        linked_obj_name = str(getattr(linked, "Name", "") or "")
                        linked_obj_label = str(getattr(linked, "Label", "") or "")
                        linked_doc = getattr(linked, "Document", None)
                        if linked_doc is not None:
                            linked_doc_name = str(getattr(linked_doc, "Name", "") or "")
                            linked_doc_file_name = str(getattr(linked_doc, "FileName", "") or "")
                        is_external_link = bool(
                            linked_doc_name and linked_doc_name != doc_name
                        )

                ref = ObjectRef(
                    doc_name=doc_name,
                    obj_name=obj_name,
                    type_id=type_id,
                    is_link=is_link,
                    is_external_link=is_external_link,
                    linked_doc_name=linked_doc_name,
                    linked_obj_name=linked_obj_name,
                    linked_obj_label=linked_obj_label,
                    doc_file_name=doc_file_name,
                    linked_doc_file_name=linked_doc_file_name,
                    parent_name=parent_name,
                    parent_label=parent_label,
                    ancestor_names=ancestor_names,
                    assembly_path=current_path,
                    depth=depth,
                )
                results.append((item_no, ref))

                if is_container_type(type_id):
                    children = _children_of(obj)
                    if children:
                        _walk(
                            children,
                            parent_name=obj_name,
                            parent_label=obj_label,
                            ancestor_names=ancestor_names + (obj_name,),
                            path_prefix=current_path,
                            number_prefix=item_no,
                            depth=depth + 1,
                        )

        _walk(
            root_objects,
            parent_name="",
            parent_label="",
            ancestor_names=(),
            path_prefix="",
            number_prefix="",
            depth=0,
        )
        return results

    def read_property(self, ref: ObjectRef, col: ColumnSpec) -> PropertySnapshot:
        """Read a property value and metadata from a model object."""
        obj = self.get_object(ref)
        if obj is None:
            return PropertySnapshot(
                value="",
                prop_name=col.prop_name,
                is_read_only=True,
                read_only_reason="Object no longer exists in document",
            )

        # Handle derived Quantity column with optional QuantityOverride property.
        if col.key == "Quantity":
            prop_list = set(_get_property_list(obj))
            if QUANTITY_OVERRIDE_PROP in prop_list:
                val = getattr(obj, QUANTITY_OVERRIDE_PROP, "")
                if val not in ("", None, 0):
                    return PropertySnapshot(
                        value=str(val),
                        prop_name=QUANTITY_OVERRIDE_PROP,
                        prop_type=_get_property_type(obj, QUANTITY_OVERRIDE_PROP),
                        exists_on_target=True,
                        is_link_local=ref.is_external_link,
                    )
            return PropertySnapshot(
                value="",
                prop_name=QUANTITY_OVERRIDE_PROP,
                prop_type="App::PropertyInteger",
                exists_on_target=QUANTITY_OVERRIDE_PROP in prop_list,
                is_link_local=ref.is_external_link,
            )

        existing_prop = _resolve_existing_prop_name(obj, col)
        expressions = _get_expression_map(obj)

        if existing_prop is not None:
            raw_val = getattr(obj, existing_prop, "")
            prop_type = _get_property_type(obj, existing_prop)
            statuses = _get_property_status(obj, existing_prop)
            is_expr = existing_prop in expressions
            is_ro = bool(statuses & READ_ONLY_STATUSES) or is_expr
            reason = ""
            if is_expr:
                reason = f"Driven by expression: {expressions[existing_prop]}"
            elif statuses & READ_ONLY_STATUSES:
                reason = f"Property is {', '.join(sorted(statuses & READ_ONLY_STATUSES))}"

            # Material property on PartDesign/App objects can be a complex object.
            if prop_type in ("App::PropertyMaterial", "App::PropertyLink"):
                is_ro = True
                reason = f"Complex property type ({prop_type}) is read-only in BOM table"

            return PropertySnapshot(
                value=_stringify_value(raw_val),
                prop_name=existing_prop,
                prop_type=prop_type,
                exists_on_target=True,
                is_read_only=is_ro,
                read_only_reason=reason,
                is_expression_driven=is_expr,
                is_link_local=ref.is_external_link,
            )

        # Property does not exist on local object yet.
        # Guard against expressions targeting the property name.
        is_expr = col.prop_name in expressions
        # For App::Link, display the linked object's value as the initial value,
        # while marking exists_on_target=False so any edit creates a local Link override
        # in the "BOM" group without modifying the external file!
        fallback_val = ""
        if ref.is_link:
            linked = getattr(obj, "LinkedObject", None)
            if linked is not None:
                linked_prop = _resolve_existing_prop_name(linked, col)
                if linked_prop is not None:
                    fallback_val = _stringify_value(getattr(linked, linked_prop, ""))

        is_ro = (not col.editable) or is_expr
        ro_reason = (
            f"Driven by expression: {expressions[col.prop_name]}"
            if is_expr
            else ("" if col.editable else "Derived column")
        )
        return PropertySnapshot(
            value=fallback_val,
            prop_name=col.prop_name,
            prop_type=col.default_prop_type,
            exists_on_target=False,
            is_read_only=is_ro,
            read_only_reason=ro_reason,
            is_expression_driven=is_expr,
            is_link_local=ref.is_external_link,
        )

    def apply_changes(
        self,
        changes: List[PendingChange],
        transaction_name: str = "BOM Data Editor: Apply Changes",
    ) -> Tuple[int, List[str]]:
        """Write pending changes inside a FreeCAD undo transaction.

        Returns (applied_count, error_messages).
        """
        if not changes:
            return 0, []

        # Group changes by document (under link_override_only this is the active doc).
        by_doc: Dict[str, List[PendingChange]] = {}
        for ch in changes:
            by_doc.setdefault(ch.ref.target_doc_name, []).append(ch)

        applied = 0
        errors: List[str] = []

        for doc_name, doc_changes in by_doc.items():
            doc = self.get_document_by_name(doc_name)
            if doc is None:
                errors.append(f"Document '{doc_name}' is not open.")
                continue

            has_tx = callable(getattr(doc, "openTransaction", None))
            if has_tx:
                doc.openTransaction(transaction_name)

            try:
                for ch in doc_changes:
                    if not ch.spreadsheet_only:
                        obj = doc.getObject(ch.ref.target_obj_name)
                        if obj is None:
                            errors.append(
                                f"Object '{ch.ref.target_obj_name}' not found in '{doc_name}'."
                            )
                            continue

                        prop_name = ch.prop_name
                        prop_list = set(_get_property_list(obj))

                        # Respect expression-driven properties.
                        expressions = _get_expression_map(obj)
                        if prop_name in expressions:
                            errors.append(
                                f"Skipped {ch.obj_label}.{prop_name}: driven by expression."
                            )
                            continue

                        if prop_name not in prop_list:
                            # Auto-add missing dynamic property in the BOM group.
                            add_prop = getattr(obj, "addProperty", None)
                            if not callable(add_prop):
                                errors.append(
                                    f"Cannot add property '{prop_name}' to '{ch.obj_label}'."
                                )
                                continue
                            tooltip = f"BOM metadata property ({ch.column_label})"
                            add_prop(ch.prop_type, prop_name, ch.prop_group, tooltip)
                        else:
                            statuses = _get_property_status(obj, prop_name)
                            if statuses & READ_ONLY_STATUSES:
                                errors.append(
                                    f"Skipped {ch.obj_label}.{prop_name}: property is read-only."
                                )
                                continue

                        actual_type = _get_property_type(obj, prop_name) or ch.prop_type
                        coerced = coerce_value_for_property(
                            ch.new_value,
                            actual_type,
                            existing_value=getattr(obj, prop_name, None),
                            obj=obj,
                            prop_name=prop_name,
                        )
                        setattr(obj, prop_name, coerced)
                        applied += 1

                    # Propagate the edit to the bound BOM spreadsheet cell in the same transaction.
                    if ch.sheet_name and ch.sheet_cell_addr:
                        sheet = doc.getObject(ch.sheet_name)
                        if sheet is not None and is_bom_spreadsheet(sheet):
                            self._write_sheet_cell(sheet, ch.sheet_cell_addr, ch.new_value)
                            if ch.spreadsheet_only:
                                applied += 1

                if has_tx:
                    doc.commitTransaction()

                recompute = getattr(doc, "recompute", None)
                if callable(recompute) and applied > 0:
                    recompute()
            except Exception as exc:
                if has_tx and callable(getattr(doc, "abortTransaction", None)):
                    doc.abortTransaction()
                errors.append(f"Transaction aborted for '{doc_name}': {exc}")

        return applied, errors

    def get_bom_workbench_headers(self) -> List[str]:
        """Read CustomHeader configured in Paul Ebbers' BillOfMaterials workbench."""
        try:
            params = self.app.ParamGet(
                "User parameter:BaseApp/Preferences/Mod/BoM Workbench"
            )
            raw = params.GetString("CustomHeader", "")
            if not raw:
                return []
            return [h.strip() for h in raw.split(";") if h.strip()]
        except Exception:
            return []

    def sync_to_spreadsheet(
        self,
        headers: List[str],
        rows_data: List[List[str]],
        sheet_name: str = "BOM_Edited",
    ) -> Tuple[bool, str]:
        """Export current BOM table into a FreeCAD Spreadsheet::Sheet object."""
        doc = self.get_active_document()
        if doc is None:
            return False, "No active FreeCAD document."

        has_tx = callable(getattr(doc, "openTransaction", None))
        if has_tx:
            doc.openTransaction(f"BOM Data Editor: Sync to Spreadsheet '{sheet_name}'")

        try:
            sheet = doc.getObject(sheet_name)
            if sheet is None:
                sheet = doc.addObject("Spreadsheet::Sheet", sheet_name)
            else:
                clear_all = getattr(sheet, "clearAll", None)
                if callable(clear_all):
                    clear_all()

            def _col_letter(idx: int) -> str:
                result = ""
                n = idx + 1
                while n > 0:
                    n, rem = divmod(n - 1, 26)
                    result = chr(65 + rem) + result
                return result

            for c_idx, header in enumerate(headers):
                sheet.set(f"{_col_letter(c_idx)}1", str(header))

            for r_idx, row_vals in enumerate(rows_data, start=2):
                for c_idx, val in enumerate(row_vals):
                    cell_addr = f"{_col_letter(c_idx)}{r_idx}"
                    text = "" if val is None else str(val)
                    # Escape leading '=' so plain text isn't parsed as a formula.
                    if text.startswith("="):
                        text = f"'{text}"
                    sheet.set(cell_addr, text)

            if has_tx:
                doc.commitTransaction()
            recompute = getattr(doc, "recompute", None)
            if callable(recompute):
                recompute()
            return True, f"Exported {len(rows_data)} rows to Spreadsheet '{sheet.Label}'."
        except Exception as exc:
            if has_tx and callable(getattr(doc, "abortTransaction", None)):
                doc.abortTransaction()
            return False, f"Failed to write spreadsheet: {exc}"

    def get_preference(self, key: str, default: str = "") -> str:
        try:
            params = self.app.ParamGet(
                "User parameter:BaseApp/Preferences/Mod/BOMDataEditor"
            )
            val = params.GetString(key, default)
            return val if val != "" else default
        except Exception:
            return default

    def set_preference(self, key: str, value: str) -> None:
        try:
            params = self.app.ParamGet(
                "User parameter:BaseApp/Preferences/Mod/BOMDataEditor"
            )
            params.SetString(key, value)
        except Exception as exc:
            log_ignored(f"saving preference {key}", exc)


class BOMDocumentObserver:
    """FreeCAD DocumentObserver for optional live two-way sync notifications."""

    def __init__(self, on_model_changed: Callable[[str], None]):
        self._on_model_changed = on_model_changed
        self._suppressed = False

    def set_suppressed(self, suppressed: bool) -> None:
        self._suppressed = suppressed

    def _notify(self, reason: str) -> None:
        if not self._suppressed:
            try:
                self._on_model_changed(reason)
            except Exception as exc:
                log_ignored(f"live sync after {reason}", exc)

    def slotChangedObject(self, obj: Any, prop: str) -> None:
        # Ignore pure visual/placement chatter to keep large assemblies snappy.
        if prop in ("Placement", "Shape", "Proxy", "ExpressionEngine"):
            return
        self._notify(f"changed:{getattr(obj, 'Name', '')}.{prop}")

    def slotCreatedObject(self, obj: Any) -> None:
        self._notify(f"created:{getattr(obj, 'Name', '')}")

    def slotDeletedObject(self, obj: Any) -> None:
        self._notify(f"deleted:{getattr(obj, 'Name', '')}")

    def slotUndoDocument(self, doc: Any) -> None:
        self._notify("undo")

    def slotRedoDocument(self, doc: Any) -> None:
        self._notify("redo")
