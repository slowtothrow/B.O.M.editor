# SPDX-License-Identifier: MIT
"""Document isolation tests using FreeCAD's bundled Python and Qt."""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

# FreeCAD's bundled python.exe does not locate Qt plugins on its own.
_QT_PLUGINS = os.path.join(os.path.dirname(sys.executable), "..", "lib", "qt6", "plugins")
if os.path.isdir(_QT_PLUGINS):
    os.environ.setdefault("QT_PLUGIN_PATH", os.path.normpath(_QT_PLUGINS))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import FreeCAD as App
except ImportError:
    App = None


@unittest.skipIf(App is None, "Run with FreeCAD's Python for native editor tests.")
class NativeEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide import QtWidgets

        cls.application = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_bound_adapter_ignores_bom_selected_in_another_document(self):
        from freecad.bom_data_editor.freecad_adapter import FreeCADAdapter

        first = App.newDocument("SelectionFirst")
        second = App.newDocument("SelectionSecond")
        names = (first.Name, second.Name)
        try:
            sheet = second.addObject("Spreadsheet::Sheet", "BOM")
            gui = SimpleNamespace(Selection=SimpleNamespace(getSelection=lambda: [sheet]))
            adapter = FreeCADAdapter(doc=first, gui_module=gui)
            self.assertIsNone(adapter.get_selected_bom_spreadsheet())
            adapter = FreeCADAdapter(doc=second, gui_module=gui)
            self.assertIs(adapter.get_selected_bom_spreadsheet(), sheet)
        finally:
            for name in names:
                App.closeDocument(name)

    def test_native_bom_edits_reach_parts_referenced_by_techdraw(self):
        import Part

        from freecad.bom_data_editor.engine import BOMEditorEngine
        from freecad.bom_data_editor.freecad_adapter import FreeCADAdapter

        document = App.newDocument("DrawingBOM")
        name = document.Name
        document.UndoMode = 1
        try:
            assembly = document.addObject("Assembly::AssemblyObject", "Assembly")
            body = document.addObject("PartDesign::Body", "Bracket")
            assembly.addObject(body)
            solid = document.addObject("PartDesign::Feature", "Solid")
            body.addObject(solid)
            solid.Shape = Part.makeBox(20, 10, 5)
            body.addProperty("App::PropertyString", "Description", "BOM")
            body.Description = "Original bracket"
            bom = document.addObject("Assembly::BomObject", "BOM")
            assembly.addObject(bom)
            bom.columnsNames = ["Index", "Name", ".Description"]
            view = document.addObject("TechDraw::DrawViewPart", "View")
            view.Source = [assembly]
            document.recompute()
            self.assertNotIn(assembly, document.RootObjects)

            engine = BOMEditorEngine(FreeCADAdapter(doc=document))
            rows = engine.load_from_bom_spreadsheet(bom.Name)
            self.assertEqual(len(rows), 1)
            self.assertTrue(rows[0].has_model_objects)
            self.assertEqual(rows[0].primary_ref.obj_name, body.Name)
            self.assertTrue(
                engine.set_cell_value(rows[0].row_id, "Description", "Edited bracket")
            )
            applied, _changes, errors = engine.commit_changes(dry_run=False)
            self.assertEqual(errors, [])
            self.assertEqual(applied, 1)
            self.assertEqual(body.Description, "Edited bracket")
            document.undo()
            self.assertEqual(body.Description, "Original bracket")
            document.redo()
            self.assertEqual(body.Description, "Edited bracket")
        finally:
            App.closeDocument(name)

    def test_editors_keep_pending_edits_in_their_source_document(self):
        from freecad.bom_data_editor.ui import editor_widget as ui

        first = App.newDocument("EditorFirst")
        first.addObject("Part::Feature", "Bracket")
        second = App.newDocument("EditorSecond")
        second.addObject("Part::Feature", "Spacer")
        document_names = (first.Name, second.Name)
        editors = []
        try:
            import FreeCADGui as Gui

            with patch.object(Gui, "getMainWindow", return_value=None, create=True):
                App.setActiveDocument(first.Name)
                first_editor = ui.open_or_focus_editor()
                editors.append(first_editor)
                row = first_editor.engine.rows[0]
                cell = row.cells["Description"]
                cell.current_value = "Uncommitted bracket"
                self.assertGreater(first_editor.engine.dirty_cell_count(), 0)

                App.setActiveDocument(second.Name)
                self.assertIsNone(ui.get_active_editor())
                second_editor = ui.open_or_focus_editor()
                editors.append(second_editor)
                self.assertIsNot(first_editor, second_editor)
                self.assertIs(first_editor.adapter.get_active_document(), first)
                self.assertIs(second_editor.adapter.get_active_document(), second)

                App.setActiveDocument(first.Name)
                self.assertIs(ui.get_active_editor(), first_editor)
                self.assertEqual(row.cells["Description"].current_value, "Uncommitted bracket")
                self.assertGreater(first_editor.engine.dirty_cell_count(), 0)
                App.closeDocument(second.Name)
                self.application.processEvents()
                self.assertFalse(second_editor.isEnabled())
                self.assertTrue(second_editor._document_is_closed)
        finally:
            for editor in editors:
                editor.engine.revert_all()
                editor.close()
            self.application.processEvents()
            for name in document_names:
                if name in App.listDocuments():
                    App.closeDocument(name)


if __name__ == "__main__":
    unittest.main()
