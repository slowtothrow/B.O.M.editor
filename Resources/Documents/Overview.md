# BOM Data Editor

Edit your parts' bill-of-materials information, such as names, descriptions,
part numbers, materials, and quantities, in one spreadsheet-style window.
Review every change before it's written to your model. Requires FreeCAD 26.3 or newer.

![The BOM Data Editor window showing part information in a table](https://raw.githubusercontent.com/slowtothrow/B.O.M.editor/main/Resources/Media/bom-editor.png)

## Tools

- **Open BOM Data Editor**: opens the editor for the current document.
- **Update Spreadsheet from Manual Edits**: copies changes made directly to parts
  into the BOM spreadsheet.
- **Refresh from Model**: reloads the latest values and helps resolve conflicts.
- **Find & Replace**: searches selected columns, with a preview of every match.
- **Bulk Fill**: fills a column with a value, or only its empty cells.
- **Preview & Commit Changes**: shows all changes, then writes them in one Undo step.
- **Validation Rules**: checks for required, unique, allowed, or patterned values.
- **Import CSV / Export CSV**: exchanges data with spreadsheet programs.
- **Change Log**: lists and exports committed changes.

## How to use it

1. Open your model. If you have an Assembly BOM, select it.
2. Switch to BOM Data Editor and click **Open BOM Data Editor**.
3. Edit, filter, and fill values in the table.
4. Click **Preview & Commit Changes**, review, and commit.
5. Save your document. **Edit → Undo** reverts a commit.

## Good to know

- Nothing is written to your model until you commit.
- Each document has its own editor. Commit or export before closing a document.
- Parts linked from other files are not modified. Changes stay in your document.
- Expression-driven and read-only values are protected.
- Use CSV to exchange data with Excel. .xlsx files are not read directly.
- No other add-ons are required.
