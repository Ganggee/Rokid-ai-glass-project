"""Test helper: read or edit the linked inventory workbook the way a person in Excel would.

    python excel_tool.py read <path> <product_id>
    python excel_tool.py add  <path> <product_id> <delta>     # keeps the _sync sheet (normal Excel save)
"""
import sys

from openpyxl import load_workbook


def main() -> int:
    cmd, path, pid = sys.argv[1], sys.argv[2], sys.argv[3]
    wb = load_workbook(path)
    ws = wb["inventory"]
    header = [c.value for c in ws[1]]
    col_id, col_qty = header.index("product_id") + 1, header.index("stock_qty") + 1
    for row in range(2, ws.max_row + 1):
        if ws.cell(row, col_id).value == pid:
            if cmd == "read":
                print(ws.cell(row, col_qty).value)
                return 0
            ws.cell(row, col_qty).value = int(ws.cell(row, col_qty).value) + int(sys.argv[4])
            wb.save(path)
            print(ws.cell(row, col_qty).value)
            return 0
    print("NOT_FOUND")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
