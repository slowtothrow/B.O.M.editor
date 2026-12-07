# SPDX-License-Identifier: MIT
"""FreeCAD GUI workbench registration for BOM Data Editor."""

import os
import FreeCADGui as Gui


_MOD_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_ICONS_DIR = os.path.join(_MOD_ROOT, "Resources", "Icons")

Gui.addIconPath(_ICONS_DIR)


class BOMDataEditorWorkbench(Gui.Workbench):
    """Spreadsheet-style Bill of Materials property editor workbench."""

    MenuText = "BOM Data Editor"
    ToolTip = "Edit Bill of Materials metadata in a spreadsheet view and sync back to model properties"
    Icon = ""

    def GetClassName(self):
        return "Gui::PythonWorkbench"

    def Initialize(self):
        from .ui.commands import COMMAND_NAMES, register_commands

        register_commands()

        toolbar_cmds = [
            "BOMDataEditor_Open",
            "BOMDataEditor_UpdateSheetFromModel",
            "BOMDataEditor_Refresh",
            "BOMDataEditor_FindReplace",
            "BOMDataEditor_BulkFill",
            "BOMDataEditor_ApplyChanges",
            "BOMDataEditor_Validate",
            "BOMDataEditor_ChangeLog",
        ]
        self.appendToolbar("BOM Data Editor", toolbar_cmds)
        self.appendMenu("BOM Data Editor", COMMAND_NAMES)

    def Activated(self):
        return

    def Deactivated(self):
        return

    def ContextMenu(self, recipient):
        self.appendContextMenu(
            "BOM Data Editor",
            [
                "BOMDataEditor_Open",
                "BOMDataEditor_UpdateSheetFromModel",
                "BOMDataEditor_Refresh",
                "BOMDataEditor_ApplyChanges",
            ],
        )


BOMDataEditorWorkbench.Icon = os.path.join(_ICONS_DIR, "BOMDataEditor.svg")
Gui.addWorkbench(BOMDataEditorWorkbench())
