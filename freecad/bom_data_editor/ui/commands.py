# SPDX-License-Identifier: MIT
"""FreeCAD Gui.Command definitions for the BOM Data Editor workbench."""

from __future__ import annotations

import os

import FreeCAD as App
import FreeCADGui as Gui

from .editor_widget import get_active_editor, open_or_focus_editor


_MOD_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
_ICONS_DIR = os.path.join(_MOD_ROOT, "Resources", "Icons")


def _icon(filename: str) -> str:
    return os.path.join(_ICONS_DIR, filename)


def _has_active_doc() -> bool:
    return App.ActiveDocument is not None


class _OpenEditorCommand:
    def GetResources(self):
        return {
            "Pixmap": _icon("BOMDataEditor.svg"),
            "MenuText": "Open BOM Data Editor",
            "ToolTip": "Open the selected BOM spreadsheet (or project BOM) for two-way editing",
            "Accel": "B, E",
        }

    def IsActive(self):
        return _has_active_doc()

    def Activated(self):
        open_or_focus_editor(load_selected_bom=True)


class _UpdateSheetFromModelCommand:
    def GetResources(self):
        return {
            "Pixmap": _icon("Refresh.svg"),
            "MenuText": "Update Spreadsheet from Manual Edits",
            "ToolTip": "Propagate manual edits on FreeCAD project elements back into the active BOM spreadsheet",
        }

    def IsActive(self):
        return _has_active_doc()

    def Activated(self):
        editor = open_or_focus_editor(load_selected_bom=True)
        editor.update_spreadsheet_from_manual_edits()


class _RefreshCommand:
    def GetResources(self):
        return {
            "Pixmap": _icon("Refresh.svg"),
            "MenuText": "Refresh from Model",
            "ToolTip": "Pull latest property values from the active FreeCAD document",
        }

    def IsActive(self):
        return _has_active_doc()

    def Activated(self):
        editor = open_or_focus_editor()
        editor.refresh_two_way()


class _FindReplaceCommand:
    def GetResources(self):
        return {
            "Pixmap": _icon("FindReplace.svg"),
            "MenuText": "Find & Replace",
            "ToolTip": "Search and replace values across BOM columns with dry-run preview",
        }

    def IsActive(self):
        return _has_active_doc()

    def Activated(self):
        editor = open_or_focus_editor()
        editor.open_find_replace()


class _BulkFillCommand:
    def GetResources(self):
        return {
            "Pixmap": _icon("BulkFill.svg"),
            "MenuText": "Bulk Fill",
            "ToolTip": "Populate blank or selected cells in a BOM column at once",
        }

    def IsActive(self):
        return _has_active_doc()

    def Activated(self):
        editor = open_or_focus_editor()
        editor.open_bulk_fill()


class _ApplyChangesCommand:
    def GetResources(self):
        return {
            "Pixmap": _icon("Commit.svg"),
            "MenuText": "Preview & Commit Changes",
            "ToolTip": "Preview pending BOM edits and write them to FreeCAD objects (Undo-safe)",
        }

    def IsActive(self):
        ed = get_active_editor()
        return _has_active_doc() and (ed is None or ed.engine.dirty_cell_count() > 0)

    def Activated(self):
        editor = open_or_focus_editor()
        editor.preview_and_commit(dry_run_only=False)


class _ValidateCommand:
    def GetResources(self):
        return {
            "Pixmap": _icon("Validate.svg"),
            "MenuText": "Validation Rules",
            "ToolTip": "Configure and run BOM validation rules (required, regex, allowed values, unique)",
        }

    def IsActive(self):
        return _has_active_doc()

    def Activated(self):
        editor = open_or_focus_editor()
        editor.open_validation_dialog()


class _ImportCSVCommand:
    def GetResources(self):
        return {
            "Pixmap": _icon("ImportCSV.svg"),
            "MenuText": "Import CSV",
            "ToolTip": "Import round-trip BOM edits from a CSV file (matched by stable _RefId)",
        }

    def IsActive(self):
        return _has_active_doc()

    def Activated(self):
        editor = open_or_focus_editor()
        editor.import_csv()


class _ExportCSVCommand:
    def GetResources(self):
        return {
            "Pixmap": _icon("ExportCSV.svg"),
            "MenuText": "Export CSV",
            "ToolTip": "Export BOM data to CSV with stable _RefId column for round-trip editing",
        }

    def IsActive(self):
        return _has_active_doc()

    def Activated(self):
        editor = open_or_focus_editor()
        editor.export_csv()


class _ChangeLogCommand:
    def GetResources(self):
        return {
            "Pixmap": _icon("ChangeLog.svg"),
            "MenuText": "Change Log",
            "ToolTip": "View and export the audit log of committed BOM changes",
        }

    def IsActive(self):
        return _has_active_doc()

    def Activated(self):
        editor = open_or_focus_editor()
        editor.open_change_log()


COMMAND_NAMES = [
    "BOMDataEditor_Open",
    "BOMDataEditor_UpdateSheetFromModel",
    "BOMDataEditor_Refresh",
    "BOMDataEditor_FindReplace",
    "BOMDataEditor_BulkFill",
    "BOMDataEditor_ApplyChanges",
    "BOMDataEditor_Validate",
    "BOMDataEditor_ImportCSV",
    "BOMDataEditor_ExportCSV",
    "BOMDataEditor_ChangeLog",
]


def register_commands() -> None:
    """Register all BOM Data Editor FreeCAD GUI commands."""
    mapping = {
        "BOMDataEditor_Open": _OpenEditorCommand(),
        "BOMDataEditor_UpdateSheetFromModel": _UpdateSheetFromModelCommand(),
        "BOMDataEditor_Refresh": _RefreshCommand(),
        "BOMDataEditor_FindReplace": _FindReplaceCommand(),
        "BOMDataEditor_BulkFill": _BulkFillCommand(),
        "BOMDataEditor_ApplyChanges": _ApplyChangesCommand(),
        "BOMDataEditor_Validate": _ValidateCommand(),
        "BOMDataEditor_ImportCSV": _ImportCSVCommand(),
        "BOMDataEditor_ExportCSV": _ExportCSVCommand(),
        "BOMDataEditor_ChangeLog": _ChangeLogCommand(),
    }
    for name, cmd in mapping.items():
        Gui.addCommand(name, cmd)
