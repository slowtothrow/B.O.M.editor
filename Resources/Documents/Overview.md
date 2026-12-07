# BOM Data Editor

Clean up part metadata in a spreadsheet-style window, then preview and commit
changes back to model properties. Requires FreeCAD 26.3 or newer.

![BOM Data Editor with synthetic assembly metadata](https://raw.githubusercontent.com/slowtothrow/B.O.M.editor/main/Resources/Media/bom-editor.png)

## Tools

- **Open BOM Data Editor** opens a resizable editor for the active document.
  Each document has its own window and pending edits.
- **Update Spreadsheet from Manual Edits** propagates model property changes
  into the selected BOM spreadsheet.
- **Refresh from Model** synchronizes values and presents editing conflicts.
- **Find & Replace** supports column/scope selection, regex, and match preview.
- **Bulk Fill** fills literal values or templates, with blank-only filling.
- **Preview & Commit Changes** shows a diff before writing an Undoable batch.
- **Validation Rules** checks required values, patterns, allowed values,
  and uniqueness.
- **Import CSV / Export CSV** round-trips edits using stable object references.
- **Change Log** displays and exports the session's committed changes.

## Quick start

1. Open a model or assembly. Optionally select its native BOM or spreadsheet.
2. Activate BOM Data Editor and choose **Open BOM Data Editor**.
3. Choose the BOM or model-only mode, filter rows, and edit metadata.
4. Review validation and use **Preview & Commit Changes**.
5. Review the diff before committing; use FreeCAD Undo to revert a batch.

## Safety and scope

Edits remain buffered until committed. External links use local overrides;
the linked source file is not edited. Expression-driven and protected
properties are guarded. Closing a source document disables its editor.

This is a local release candidate, not an indexed community release.
Native Assembly BOMs and ordinary spreadsheets are supported. Importing
headers from the separate BillOfMaterials addon is optional, not a dependency.
XLSX and opt-in expression editing are not implemented.
