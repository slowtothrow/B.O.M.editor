# SPDX-License-Identifier: MIT
"""Unit tests for the BOM Data Editor core engine and FreeCAD adapter."""

from __future__ import annotations

import unittest
from typing import Any, Dict, List, Optional, Tuple

from freecad.bom_data_editor.engine import BOMEditorEngine
from freecad.bom_data_editor.freecad_adapter import FreeCADAdapter
from freecad.bom_data_editor.models import (
    BOM_PROPERTY_GROUP,
    QUANTITY_OVERRIDE_PROP,
    ValidationRule,
    sanitize_property_name,
)


class MockObject:
    """Minimal mock mimicking a FreeCAD DocumentObject."""

    def __init__(
        self,
        name: str,
        label: str,
        type_id: str,
        doc: "MockDocument",
        props: Optional[Dict[str, Any]] = None,
        prop_types: Optional[Dict[str, str]] = None,
        prop_statuses: Optional[Dict[str, List[str]]] = None,
        expressions: Optional[List[Tuple[str, str]]] = None,
        group: Optional[List["MockObject"]] = None,
        linked_object: Optional["MockObject"] = None,
    ):
        self.Name = name
        self.Label = label
        self.TypeId = type_id
        self.Document = doc
        self.Group = group if group is not None else []
        self.LinkedObject = linked_object
        self.ExpressionEngine = expressions if expressions is not None else []
        self._prop_types: Dict[str, str] = {"Label": "App::PropertyString"}
        self._prop_groups: Dict[str, str] = {"Label": "Base"}
        self._prop_statuses: Dict[str, List[str]] = prop_statuses or {}
        if prop_types:
            self._prop_types.update(prop_types)
        self._props: List[str] = ["Label"]
        if props:
            for k, v in props.items():
                setattr(self, k, v)
                if k not in self._props:
                    self._props.append(k)
                self._prop_types.setdefault(k, "App::PropertyString")

    @property
    def PropertiesList(self) -> List[str]:
        return list(self._props)

    def getTypeIdOfProperty(self, prop_name: str) -> str:
        return self._prop_types.get(prop_name, "App::PropertyString")

    def getPropertyStatus(self, prop_name: str) -> List[str]:
        return list(self._prop_statuses.get(prop_name, []))

    def addProperty(
        self, prop_type: str, prop_name: str, group: str = "", tooltip: str = ""
    ) -> None:
        if prop_name not in self._props:
            self._props.append(prop_name)
        self._prop_types[prop_name] = prop_type
        self._prop_groups[prop_name] = group
        default_val: Any = ""
        if "Integer" in prop_type:
            default_val = 0
        elif "Float" in prop_type:
            default_val = 0.0
        elif "Bool" in prop_type:
            default_val = False
        setattr(self, prop_name, default_val)


class MockSpreadsheet(MockObject):
    def __init__(self, name: str, doc: "MockDocument"):
        super().__init__(name=name, label=name, type_id="Spreadsheet::Sheet", doc=doc)
        self.cells: Dict[str, str] = {}

    def clearAll(self) -> None:
        self.cells.clear()

    def set(self, addr: str, val: str) -> None:
        self.cells[addr] = val


class MockDocument:
    """Minimal mock mimicking a FreeCAD Document with transaction tracking."""

    def __init__(self, name: str):
        self.Name = name
        self.Label = name
        self.Objects: List[MockObject] = []
        self.RootObjects: List[MockObject] = []
        self.transactions: List[Tuple[str, str]] = []
        self.recompute_count = 0

    def add_existing(self, obj: MockObject, is_root: bool = True) -> MockObject:
        self.Objects.append(obj)
        if is_root:
            self.RootObjects.append(obj)
        return obj

    def addObject(self, type_id: str, name: str) -> MockObject:
        if type_id == "Spreadsheet::Sheet":
            sheet = MockSpreadsheet(name, self)
            self.Objects.append(sheet)
            self.RootObjects.append(sheet)
            return sheet
        obj = MockObject(name=name, label=name, type_id=type_id, doc=self)
        self.Objects.append(obj)
        self.RootObjects.append(obj)
        return obj

    def getObject(self, name: str) -> Optional[MockObject]:
        for obj in self.Objects:
            if obj.Name == name:
                return obj
        return None

    def openTransaction(self, name: str) -> None:
        self.transactions.append(("open", name))

    def commitTransaction(self) -> None:
        self.transactions.append(("commit", ""))

    def abortTransaction(self) -> None:
        self.transactions.append(("abort", ""))

    def recompute(self) -> None:
        self.recompute_count += 1


class TestBOMEditorEngine(unittest.TestCase):
    def _build_fixture(self):
        ext_doc = MockDocument("ExternalHardware")
        ext_bolt = ext_doc.add_existing(
            MockObject(
                name="Body_Bolt",
                label="M8 Hex Bolt",
                type_id="PartDesign::Body",
                doc=ext_doc,
                props={"PartNumber": "HW-M8-20", "Material": "304 Stainless"},
            )
        )

        doc = MockDocument("MainAssembly")
        sketch = doc.add_existing(
            MockObject(name="Sketch001", label="Sketch", type_id="Sketcher::SketchObject", doc=doc),
            is_root=False,
        )
        body1 = doc.add_existing(
            MockObject(
                name="Body",
                label="Base Plate",
                type_id="PartDesign::Body",
                doc=doc,
                props={"Description": "Laser cut plate", "PartNumber": "PN-100", "Material": "A36 Steel"},
                group=[sketch],
            ),
            is_root=False,
        )
        body2 = doc.add_existing(
            MockObject(
                name="Body001",
                label="Side Bracket",
                type_id="PartDesign::Body",
                doc=doc,
                props={
                    "Description": "",
                    "PartNumber": "PN-200",
                    "Material": "A36 Steel",
                    "Remarks": "Auto",
                },
                expressions=[("Remarks", "Spreadsheet.B2")],
            ),
            is_root=False,
        )
        link1 = doc.add_existing(
            MockObject(
                name="Link",
                label="Bolt_1",
                type_id="App::Link",
                doc=doc,
                linked_object=ext_bolt,
            ),
            is_root=False,
        )
        link2 = doc.add_existing(
            MockObject(
                name="Link001",
                label="Bolt_2",
                type_id="App::Link",
                doc=doc,
                linked_object=ext_bolt,
            ),
            is_root=False,
        )
        assy = doc.add_existing(
            MockObject(
                name="Assembly",
                label="Main Frame",
                type_id="Assembly::AssemblyObject",
                doc=doc,
                group=[body1, body2, link1, link2],
            ),
            is_root=True,
        )
        return doc, ext_doc, ext_bolt, assy, body1, body2, link1, link2

    def test_property_name_sanitization(self):
        self.assertEqual(sanitize_property_name("Sheet Number"), "SheetNumber")
        self.assertEqual(sanitize_property_name("Sheet Name"), "SheetName")
        self.assertEqual(sanitize_property_name("PartNumber"), "PartNumber")
        self.assertEqual(sanitize_property_name("123 Code"), "Prop_123Code")

    def test_collect_hierarchy_and_skip_internal_features(self):
        doc, *_ = self._build_fixture()
        engine = BOMEditorEngine(FreeCADAdapter(doc=doc))
        rows = engine.load("instances")

        # Assembly + Body + Body001 + Link + Link001 = 5 (Sketch is excluded!)
        self.assertEqual(len(rows), 5)
        self.assertEqual([r.item_number for r in rows], ["1", "1.1", "1.2", "1.3", "1.4"])

        # Expression-driven Remarks on Body001 must be read-only.
        body2_row = engine.get_row("MainAssembly#Body001")
        self.assertIsNotNone(body2_row)
        self.assertTrue(body2_row.cells["Remarks"].is_expression_driven)
        self.assertTrue(body2_row.cells["Remarks"].is_read_only)

    def test_auto_add_bom_properties_and_link_override_only(self):
        doc, _ext_doc, ext_bolt, _assy, body1, _body2, link1, _link2 = self._build_fixture()
        engine = BOMEditorEngine(FreeCADAdapter(doc=doc))
        engine.load("instances")

        # Edit SheetNumber (missing property) on Body and Material on external Link.
        self.assertTrue(engine.set_cell_value("MainAssembly#Body", "SheetNumber", "S-01"))
        self.assertTrue(engine.set_cell_value("MainAssembly#Body", "SheetName", "Frame Weldment"))
        self.assertTrue(engine.set_cell_value("MainAssembly#Link", "Material", "316 Stainless"))

        # Dry run must not modify document.
        applied_dry, preview, errors_dry = engine.commit_changes(dry_run=True)
        self.assertEqual(applied_dry, 0)
        self.assertEqual(len(preview), 3)
        self.assertEqual(errors_dry, [])
        self.assertNotIn("SheetNumber", body1.PropertiesList)

        # Real commit wraps in undo transaction and writes properties.
        applied, _changes, errors = engine.commit_changes(dry_run=False)
        self.assertEqual(applied, 3)
        self.assertEqual(errors, [])
        self.assertEqual(getattr(body1, "SheetNumber"), "S-01")
        self.assertEqual(getattr(body1, "SheetName"), "Frame Weldment")
        self.assertEqual(body1._prop_groups["SheetNumber"], BOM_PROPERTY_GROUP)

        # External link policy: local Link got override; external bolt untouched!
        self.assertEqual(getattr(link1, "Material"), "316 Stainless")
        self.assertEqual(getattr(ext_bolt, "Material"), "304 Stainless")
        self.assertEqual(doc.transactions[0][0], "open")
        self.assertEqual(doc.transactions[-1][0], "commit")
        self.assertEqual(len(engine.change_log), 3)

    def test_find_and_replace_and_bulk_fill_only_blank(self):
        doc, *_ = self._build_fixture()
        engine = BOMEditorEngine(FreeCADAdapter(doc=doc))
        engine.load("instances")

        # Find & Replace A36 Steel -> A572 Steel
        matches = engine.preview_find_replace(
            find_text="A36",
            replace_text="A572",
            column_keys=["Material"],
            case_sensitive=True,
        )
        self.assertEqual(len(matches), 2)
        self.assertEqual(engine.apply_find_replace(matches), 2)
        self.assertEqual(
            engine.get_row("MainAssembly#Body").cells["Material"].current_value,
            "A572 Steel",
        )

        # Bulk fill Description with only_blank=True should NOT overwrite Base Plate's description.
        items = engine.preview_bulk_fill(
            column_key="Description",
            value_template="Part: {Label} (#{Index})",
            only_blank=True,
        )
        filled = engine.apply_bulk_fill(items)
        self.assertGreater(filled, 0)
        self.assertEqual(
            engine.get_row("MainAssembly#Body").cells["Description"].current_value,
            "Laser cut plate",
        )
        self.assertIn(
            "Side Bracket",
            engine.get_row("MainAssembly#Body001").cells["Description"].current_value,
        )

    def test_two_way_sync_conflict_detection_and_resolution(self):
        doc, _ext_doc, _ext_bolt, _assy, body1, _body2, _link1, _link2 = self._build_fixture()
        engine = BOMEditorEngine(FreeCADAdapter(doc=doc))
        engine.load("instances")

        # User edits BOM buffer
        engine.set_cell_value("MainAssembly#Body", "Description", "BOM Edit")
        # Simultaneously model changes externally
        body1.Description = "Model Edit"

        conflicts = engine.refresh_from_model()
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].bom_value, "BOM Edit")
        self.assertEqual(conflicts[0].model_value, "Model Edit")

        # Resolve keeping BOM value
        conflicts[0].resolution = "keep_bom"
        engine.resolve_conflicts(conflicts)
        applied, _ch, errors = engine.commit_changes(dry_run=False)
        self.assertEqual(applied, 1)
        self.assertEqual(errors, [])
        self.assertEqual(body1.Description, "BOM Edit")

    def test_quantity_override_and_grouped_mode(self):
        doc, _ext_doc, _ext_bolt, _assy, _b1, _b2, link1, link2 = self._build_fixture()
        engine = BOMEditorEngine(FreeCADAdapter(doc=doc))
        rows = engine.load("grouped")

        # Both external bolt links share PN HW-M8-20 so they group into 1 row with Qty 2.
        bolt_row = next(r for r in rows if r.derived_quantity == 2)
        self.assertEqual(bolt_row.cells["Quantity"].current_value, "2")

        # Explicit quantity override writes QuantityOverride on member links.
        engine.override_quantity(bolt_row.row_id, 4)
        applied, _ch, errors = engine.commit_changes(dry_run=False)
        self.assertEqual(applied, 2)
        self.assertEqual(errors, [])
        self.assertEqual(getattr(link1, QUANTITY_OVERRIDE_PROP), 4)
        self.assertEqual(getattr(link2, QUANTITY_OVERRIDE_PROP), 4)

    def test_validation_rules(self):
        doc, *_ = self._build_fixture()
        rules = [
            ValidationRule("r1", "PartNumber", "regex", r"^PN-\d+$", "Bad PN", True),
            ValidationRule("r2", "Description", "required", "", "Desc required", True),
        ]
        engine = BOMEditorEngine(FreeCADAdapter(doc=doc), rules=rules)
        engine.load("instances")

        issues = engine.last_validation_issues
        # HW-M8-20 fails regex, and missing descriptions fail required.
        self.assertTrue(any(i.rule_id == "r1" for i in issues))
        self.assertTrue(any(i.rule_id == "r2" for i in issues))

    def test_csv_round_trip_survives_label_rename(self):
        doc, *_ = self._build_fixture()
        engine = BOMEditorEngine(FreeCADAdapter(doc=doc))
        engine.load("instances")

        exported = engine.export_csv_text()
        # Simulate external Excel edit: rename Label AND set Sheet Number on Body.
        modified = exported.replace("Base Plate,Laser cut plate", "Base Plate Rev B,Updated Plate")
        result = engine.preview_csv_import_text(modified)

        self.assertEqual(result.matched_rows, 5)
        self.assertEqual(len(result.changes), 2)
        staged = engine.apply_csv_import(result.changes)
        self.assertEqual(staged, 2)
        self.assertEqual(
            engine.get_row("MainAssembly#Body").cells["Label"].current_value,
            "Base Plate Rev B",
        )
        self.assertEqual(
            engine.get_row("MainAssembly#Body").cells["Description"].current_value,
            "Updated Plate",
        )

    def test_spreadsheet_sync(self):
        doc, *_ = self._build_fixture()
        engine = BOMEditorEngine(FreeCADAdapter(doc=doc))
        engine.load("instances")

        ok, msg = engine.sync_to_spreadsheet("BOM_Edited")
        self.assertTrue(ok, msg)
        sheet = doc.getObject("BOM_Edited")
        self.assertIsNotNone(sheet)
        self.assertEqual(sheet.cells["B1"], "Label")
        self.assertEqual(sheet.cells["B2"], "Main Frame")

    def test_bom_spreadsheet_two_way_propagation_and_manual_edit_sync(self):
        doc, _ext_doc, _ext_bolt, assy, body1, body2, _link1, _link2 = self._build_fixture()
        assy.addProperty("App::PropertyString", "Label2", "Base", "")
        assy.Label2 = ""
        body1.addProperty("App::PropertyString", "Label2", "Base", "")
        body1.Label2 = ""

        bom = MockSpreadsheet("Bill_of_Materials", doc)
        bom.TypeId = "Assembly::BomObject"
        bom.columnsNames = ["Index", "Name", "Description", "File Name", "Quantity", ".PartNumber"]
        bom.cells = {
            "A1": "'Index", "B1": "'Name", "C1": "'Description", "D1": "'File Name", "E1": "'Quantity", "F1": "'.PartNumber",
            "A2": "'1", "B2": "'Main Frame", "C2": "", "D2": "", "E2": "1", "F2": "'PN-100",
            "A3": "'1.1", "B3": "'Base Plate", "C3": "'Laser cut plate", "D3": "", "E3": "1", "F3": "'PN-101",
            "A4": "'2", "B4": "'Weld Wire", "C4": "'Consumable", "D4": "", "E4": "1", "F4": "",
        }
        doc.add_existing(bom, is_root=False)

        engine = BOMEditorEngine(FreeCADAdapter(doc=doc))
        rows = engine.load_from_bom_spreadsheet("Bill_of_Materials")
        self.assertEqual(len(rows), 3)
        self.assertTrue(rows[0].has_model_objects)
        self.assertEqual(rows[0].primary_ref.obj_name, "Assembly")
        self.assertTrue(rows[1].has_model_objects)
        self.assertEqual(rows[1].primary_ref.obj_name, "Body")
        self.assertFalse(rows[2].has_model_objects)  # Consumable row is spreadsheet-only

        # Direction 1: Edit BOM Data Editor -> propagates to BOTH project element AND BOM spreadsheet.
        self.assertTrue(engine.set_cell_value(rows[0].row_id, "Description", "Welded steel frame"))
        self.assertTrue(engine.set_cell_value(rows[0].row_id, "PartNumber", "PN-100-REV2"))
        self.assertTrue(engine.set_cell_value(rows[2].row_id, "Description", "ER70S-6 Wire"))

        applied, _changes, errors = engine.commit_changes(dry_run=False)
        self.assertEqual(errors, [])
        self.assertEqual(applied, 3)
        # Propagated to project file element (Label2 for Description, PartNumber property)
        self.assertEqual(assy.Label2, "Welded steel frame")
        self.assertEqual(assy.PartNumber, "PN-100-REV2")
        # Propagated to BOM spreadsheet cells
        self.assertEqual(bom.cells["C2"], "Welded steel frame")
        self.assertEqual(bom.cells["F2"], "PN-100-REV2")
        self.assertEqual(bom.cells["C4"], "ER70S-6 Wire")

        # Direction 2: User manually edits FreeCAD elements -> Update Spreadsheet from Manual Edits.
        assy.Label = "Main Frame Rev B"
        assy.Label2 = "Heavy welded frame"
        body1.PartNumber = "PN-101-A"

        updated, upd_errors, conflicts, details = engine.update_spreadsheet_from_manual_edits()
        self.assertEqual(upd_errors, [])
        self.assertEqual(conflicts, [])
        self.assertEqual(updated, 3)
        self.assertEqual(bom.cells["B2"], "Main Frame Rev B")
        self.assertEqual(bom.cells["C2"], "Heavy welded frame")
        self.assertEqual(bom.cells["F3"], "PN-101-A")
        # Untouched manual spreadsheet-only cell remains intact
        self.assertEqual(bom.cells["C4"], "ER70S-6 Wire")
        self.assertEqual(len(details), 3)

    def test_core_assembly_bom_group_external_links_and_column_add(self):
        doc, ext_doc, ext_bolt, assy, body1, _body2, link1, link2 = self._build_fixture()
        doc.FileName = r"C:\Projects\MainAssembly.FCStd"
        ext_doc.FileName = r"C:\Projects\ExternalHardware.FCStd"

        # Nested App::Part -> PartDesign::Body inside Assembly (depth 2, Assembly.Label != Assembly.Name).
        sub_body = doc.add_existing(
            MockObject(
                name="Body_Sub",
                label="Gusset",
                type_id="PartDesign::Body",
                doc=doc,
                props={"Label2": ""},
            ),
            is_root=False,
        )
        sub_part = doc.add_existing(
            MockObject(
                name="Part_Sub",
                label="Bracket SubPart",
                type_id="App::Part",
                doc=doc,
                props={"Label2": ""},
                group=[sub_body],
            ),
            is_root=False,
        )
        assy.Group.append(sub_part)

        # Core Assembly workbench structure: Assembly -> Bills_of_Materials (BomGroup) -> Bill_of_Materials (BomObject).
        bom = MockSpreadsheet("Bill_of_Materials", doc)
        bom.TypeId = "Assembly::BomObject"
        bom.Label = "Bill of Materials"
        bom.columnsNames = ["Index", "Name", "Description", "File Name", "Quantity", ".PartNumber"]
        bom.cells = {
            "A1": "'Index", "B1": "'Name", "C1": "'Description", "D1": "'File Name", "E1": "'Quantity", "F1": "'.PartNumber",
            "A2": "'1", "B2": "'Bracket SubPart", "C2": "", "D2": r"'C:\Projects\MainAssembly.FCStd", "E2": "1", "F2": "'N/A",
            "A3": "'1.1", "B3": "'Gusset", "C3": "", "D3": r"'C:\Projects\MainAssembly.FCStd", "E3": "1", "F3": "'N/A",
            "A4": "'2", "B4": "'M8 Hex Bolt", "C4": "", "D4": r"'C:\Projects\ExternalHardware.FCStd", "E4": "2", "F4": "'HW-M8-20",
        }
        bom_group = doc.add_existing(
            MockObject(
                name="Bills_of_Materials",
                label="Bills of Materials",
                type_id="Assembly::BomGroup",
                doc=doc,
                group=[bom],
            ),
            is_root=False,
        )
        bom.InList = [bom_group, assy]
        bom_group.InList = [assy]
        assy.Group.append(bom_group)
        doc.add_existing(bom, is_root=False)

        adapter = FreeCADAdapter(doc=doc)
        self.assertEqual(adapter.get_bom_owning_assembly_name(bom), "Assembly")
        self.assertEqual(adapter.get_bom_owning_assembly_label(bom), "Main Frame")

        engine = BOMEditorEngine(adapter)
        rows = engine.load_from_bom_spreadsheet("Bill_of_Materials")
        self.assertEqual(len(rows), 3)

        # Row 2 (Gusset, depth 2 inside Assembly) matched via ancestor_names.
        self.assertTrue(rows[1].has_model_objects)
        self.assertEqual(rows[1].primary_ref.obj_name, "Body_Sub")

        # Row 3 (M8 Hex Bolt) matched BOTH external links via linked_obj_label + full OS path File Name!
        bolt_row = rows[2]
        self.assertTrue(bolt_row.has_model_objects)
        self.assertEqual(sorted(r.obj_name for r in bolt_row.object_refs), ["Link", "Link001"])

        # External link Name and .PartNumber must be read-only in Assembly::BomObject mode,
        # while custom Description column remains editable!
        self.assertTrue(bolt_row.cells["Label"].is_read_only)
        self.assertTrue(bolt_row.cells["PartNumber"].is_read_only)
        self.assertFalse(bolt_row.cells["Description"].is_read_only)

        # Editing Description on external link writes local Link override + BOM cell without touching ext_bolt.
        self.assertTrue(engine.set_cell_value(bolt_row.row_id, "Description", "Stainless fastener"))
        # Editing .PartNumber on local Gusset (initially 'N/A') creates PartNumber property and updates F3.
        self.assertTrue(engine.set_cell_value(rows[1].row_id, "PartNumber", "PN-GUSSET"))

        applied, _ch, errors = engine.commit_changes(dry_run=False)
        self.assertEqual(errors, [])
        self.assertEqual(applied, 3)  # 2 links + 1 local body
        self.assertEqual(getattr(link1, "Description"), "Stainless fastener")
        self.assertEqual(getattr(link2, "Description"), "Stainless fastener")
        self.assertFalse(hasattr(ext_bolt, "Description"))
        self.assertEqual(bom.cells["C4"], "Stainless fastener")
        self.assertEqual(getattr(sub_body, "PartNumber"), "PN-GUSSET")
        self.assertEqual(bom.cells["F3"], "PN-GUSSET")

        # Adding a new '.SheetNumber' column updates Assembly::BomObject.columnsNames and binds cell addresses.
        new_col = engine.add_column(".SheetNumber")
        self.assertIn(".SheetNumber", bom.columnsNames)
        self.assertEqual(new_col.sheet_col_index, 6)
        self.assertEqual(rows[1].sheet_cell_map["SheetNumber"], "G3")
        self.assertTrue(bolt_row.cells["SheetNumber"].is_read_only)


if __name__ == "__main__":
    unittest.main()
