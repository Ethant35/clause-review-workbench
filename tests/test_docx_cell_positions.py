"""Table, row and cell numbers in DOCX locations, including nested tables."""
from io import BytesIO

from docx import Document

from backend.workbench.parsing import extract


def test_nested_and_later_tables_keep_their_own_numbers():
    document = Document()
    document.add_heading("Fees", 1)
    outer = document.add_table(2, 2)
    outer.cell(0, 1).text = "outer first row"
    inner = outer.cell(1, 0).add_table(1, 2)
    inner.cell(0, 1).text = "inner"
    outer.cell(1, 1).text = "outer after inner"
    document.add_paragraph("Between tables.")
    document.add_table(3, 1).cell(2, 0).text = "last table"
    data = BytesIO()
    document.save(data)

    blocks = {b["text"]: b for b in extract(data.getvalue())["blocks"]}
    found = {text: (b["table"], b["row"], b["cell"]) for text, b in blocks.items() if "table" in b}
    assert found == {"outer first row": (1, 1, 2), "inner": (2, 1, 2), "outer after inner": (1, 2, 2), "last table": (3, 3, 1)}
    assert blocks["Fees"]["kind"] == "heading"
    assert blocks["Between tables."]["kind"] == "paragraph"
