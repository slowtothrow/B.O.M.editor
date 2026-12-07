# BOM Data Editor

**Edit your parts' bill-of-materials information in one spreadsheet-style window.**

BOM Data Editor is a FreeCAD workbench for cleaning up part information such as
names, descriptions, part numbers, materials, and quantities. Instead of clicking
through parts one at a time, you see everything in a single table. Edit, search,
fill, and check it, then review exactly what will change before anything is
written to your model.

![The BOM Data Editor window showing part information in a table](Resources/Media/bom-editor.png)

## What you can do

- **Edit everything in one table.** Sort, filter, copy, and paste like a spreadsheet.
  View every part individually, or group identical parts together.
- **Work with your Assembly BOM.** Open FreeCAD's built-in Assembly BOM or any
  ordinary spreadsheet, or work directly from the parts in your model.
- **Make big changes quickly.** Find and replace across columns, or fill a whole
  column at once (optionally only the empty cells).
- **Catch mistakes before they spread.** Set rules such as "part number is required"
  or "material must be one of these" and see every row that breaks them.
- **Review before you commit.** Your edits wait until you choose **Preview & Commit
  Changes**, which shows every change side by side. One FreeCAD Undo reverts the batch.
- **Round-trip with Excel or other tools.** Export to CSV, edit there, and import it
  back. Each row is matched to the right part, even if rows were reordered.
- **Keep a record.** The change log lists everything you've committed and can be exported.

## Tools

| Tool | What it does |
|---|---|
| **Open BOM Data Editor** | Opens the editor for the current document, using the selected BOM if there is one. |
| **Update Spreadsheet from Manual Edits** | Copies changes you made directly to parts into the BOM spreadsheet. |
| **Refresh from Model** | Reloads the latest values from your model and asks you to resolve any conflicts. |
| **Find & Replace** | Searches selected columns, with a preview of every match. |
| **Bulk Fill** | Fills a column with a value, or only its empty cells. |
| **Preview & Commit Changes** | Shows all pending changes, then writes them to your model in one Undo step. |
| **Validation Rules** | Sets up and runs checks for required, unique, allowed, or patterned values. |
| **Import CSV / Export CSV** | Exchanges BOM data with spreadsheet programs. |
| **Change Log** | Shows and exports the changes committed in this session. |

## Getting started

1. Open your model or assembly. If you have an Assembly BOM, select it in the tree.
2. Switch to the **BOM Data Editor** workbench and click **Open BOM Data Editor**.
3. Edit, filter, find and replace, or bulk-fill values in the table.
4. Click **Preview & Commit Changes**, review the list, and commit.
5. Save your FreeCAD document. Use **Edit → Undo** if you want to revert a commit.

## Good to know

- **Nothing changes until you commit.** Your edits stay in the editor until you
  commit them, and you can review them first.
- **Each document has its own editor.** Switching documents never mixes up edits.
  Commit or export your work before closing a document, because closing it
  discards that document's uncommitted edits.
- **Linked parts are protected.** For parts linked from other files, changes are
  stored in your current document. The original linked file is not modified.
- **Formulas are protected.** Values driven by expressions or set as read-only
  are not overwritten.
- **CSV is the exchange format.** Excel (.xlsx) files are not read directly.
  Save them as CSV first.
- **No other add-ons are required.** If the separate *BillOfMaterials* add-on is
  installed, the editor can also import its column headers.

## Installation

**Requires FreeCAD 26.3 or newer.**

**Add-on Manager (recommended):** once listed, open **Tools → Add-on Manager**,
search for *BOM Data Editor*, click **Install**, and restart FreeCAD.

**Manual install:** download this repository (**Code → Download ZIP**), extract it,
and place the folder in your FreeCAD `Mod` folder. To find it, run this in FreeCAD's
Python console:

```python
import os, FreeCAD; print(os.path.join(FreeCAD.getUserAppDataDir(), "Mod"))
```

Restart FreeCAD and choose **BOM Data Editor** from the workbench list.

## Feedback and help

Found a problem or have an idea? Please
[open an issue](https://github.com/slowtothrow/B.O.M.editor/issues).
Attaching a small example file makes it much easier to help.

## License

Free to download, use, modify, and share under the [MIT License](LICENSE).
