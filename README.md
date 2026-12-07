# BOM Data Editor

A spreadsheet-style BOM property editor for **FreeCAD 26.3+**. Version 0.2.0
is a local release candidate, not an indexed community release.

![BOM property editor](Resources/Media/bom-editor.png)

See the [user overview and command descriptions](Resources/Documents/Overview.md).

## Features

- Floating, resizable metadata table with copy/paste, sorting, filtering, and
  model-only Instances/Grouped views.
- Label, description, part number, material, remarks, sheet metadata, and
  quantity fields, with configurable columns and property creation on commit.
- Native Assembly BOM / ordinary spreadsheet editing, plus optional header
  import from the separate BillOfMaterials addon; no external addon is required.
- Find/replace, blank-only bulk filling, validation, CSV round-trip using stable
  `_RefId` values, spreadsheet export, and a session change log.
- Buffered changes, preview/dry-run, expression/read-only guards, local overrides
  for external links, and document transactions for committed edits.
- Optional debounced live sync with explicit conflict resolution.

**26.3 document isolation:** each document has its own editor and pending buffer.
Switching documents does not repurpose an existing window or discard its edits.
A window remains attached to its source document, even while another document is
active. Closing that document disables its editor; it cannot write into another
document. Commit or export pending work before closing the source document.
Model lookup follows group ownership rather than general dependency roots, so
parts referenced by TechDraw views remain connected to their native BOM rows.

XLSX, automatic expression editing, and persistent project column presets are
not implemented. CSV is the supported external spreadsheet exchange format.

## Quick start

1. Open a model and optionally select its native BOM or spreadsheet.
2. Activate BOM Data Editor and choose **Open BOM Data Editor**.
3. Select the BOM or model-only source and edit/filter rows.
4. Use **Preview & Commit Changes** and review the diff before committing.
5. Save your FreeCAD document. FreeCAD Undo reverts a committed transaction.

External linked source files are not edited: property overrides stay on local
links. Review the preview and any validation/conflict messages before committing.

## Architecture and installation

`freecad/bom_data_editor/` is the namespace package: `models.py` and
`validation.py` provide the data layer, `engine.py` implements buffered editing,
`freecad_adapter.py` isolates native API access, and `ui/` uses FreeCAD's `PySide`
wrapper. `init_gui.py` defers command/UI imports until activation.
There are no required external Python packages. Do not add a
`freecad/__init__.py` or manipulate runtime `sys.path`.

Install this entire repository folder under the directory printed in FreeCAD:

```python
import os, FreeCAD
print(os.path.join(FreeCAD.getUserAppDataDir(), "Mod"))
```

Restart FreeCAD. Replace old copies instead of keeping both legacy and modern
installations. FreeCAD 26.3 on Windows uses `%APPDATA%\FreeCAD\v26-3\Mod`.
A development junction can point to the checkout; moving the checkout breaks it.

## Tests

From this repository root: `python -m unittest discover -s tests -v`.
Native editor tests skip when FreeCAD is unavailable.

On this Windows distribution:

```powershell
$homeDir = 'C:\Program Files\FreeCAD 26.3'
$env:QT_PLUGIN_PATH = Join-Path $homeDir 'lib\qt6\plugins'
$env:QT_QPA_PLATFORM = 'offscreen'
& (Join-Path $homeDir 'bin\python.exe') -B -m unittest discover -s tests -v
```

The plugin setting is for standalone bundled Python, not a global Qt change.
Core tests exercise buffering, overrides, conflicts, validation, CSV, and BOM
sync. Native Qt tests verify per-document buffers, document-closure safety,
foreign-document selection, and TechDraw-referenced BOM edits with Undo/Redo.
Interactive editing, commit/Undo, and independent user trials remain release gates.

## Licensing

Code, tests, icons, documentation, and screenshots are released under the
[MIT License](LICENSE). Anyone may download, install, use, modify, and
redistribute them; keep the copyright and license notice with copies.

## Before community publication

Published at [slowtothrow/B.O.M.editor](https://github.com/slowtothrow/B.O.M.editor),
branch `main`.

Check clean Addon Manager installation, overview/image rendering, Undo and
save/reopen, and independent user feedback. Current Index rules require the
repository and codebase to be at least 30 days old. Update manifest version/date
for every published release; keep the indexed branch stable.
Request **Addon - Addition** in [FreeCAD/Addons](https://github.com/FreeCAD/Addons/issues/new/choose).

Official references: [layout](https://www.freecad.org/dev/academy/topics/layout/),
[manifest](https://www.freecad.org/dev/academy/topics/manifest/),
[overview/media](https://www.freecad.org/dev/academy/guides/metadata/),
[index requirements](https://www.freecad.org/dev/academy/topics/addons-index/).
