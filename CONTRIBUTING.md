# Contributing

Bug reports, ideas, and pull requests are welcome. For anything larger than a
small fix, please [open an issue](https://github.com/slowtothrow/B.O.M.editor/issues)
first so we can talk about it.

## Project layout

- `freecad/bom_data_editor/`: the workbench code. `init_gui.py` registers the
  workbench and loads everything else only when the workbench is first used.
- `Resources/`: icons, screenshots, and the Add-on Manager description
  (`Resources/Documents/Overview.md`).
- `tests/`: automated tests.
- `package.xml`: the Add-on Manager manifest. Update `<version>` and `<date>`
  for every release.

## Running the tests

From the repository root, using the Python that ships with FreeCAD 26.3
(Windows example):

```powershell
& 'C:\Program Files\FreeCAD 26.3\bin\python.exe' -B -m unittest discover -s tests -v
```

Tests that need FreeCAD are skipped automatically when FreeCAD isn't available.

## Guidelines

- Use FreeCAD's `PySide` wrapper for UI code. Don't add external Python packages.
- Don't add `freecad/__init__.py` or change `sys.path`.
- Keep workbench startup light: no heavy imports or document changes at load time.
- New source files should start with `# SPDX-License-Identifier: MIT`.
