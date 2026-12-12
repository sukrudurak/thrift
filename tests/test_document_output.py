"""Document output (roadmap item 13): Thrift's own PDF, Word, PowerPoint and Excel writers.

The files are checked with the standard library (zip + XML) everywhere, and also opened with the
real readers (python-docx, openpyxl, python-pptx) when they happen to be installed. Thrift itself
needs none of them."""

import re
import zipfile
from xml.dom import minidom

import pytest

from thrift_router import exporters
from thrift_router.files import FileError, markdown_to_html, save_answer

MD = """# Release plan

This plan covers the **next three weeks**.

## Goals

- Ship the importer with answers like "1,3"
- Cut costs with Haiku

## Costs

| Workload | Model | Cost |
|---|---|---|
| Bingo CSV | local | 0 |
| Questions | Haiku | 0.0021 |

## Steps

1. Run the benchmark
2. Review the sheet

```python
print("hello")
```

Prices — in £ — are estimates…
"""


def reader(name):
    """A real document reader. Skipped locally when missing; required in the CI documents job."""
    import importlib
    import os
    if os.environ.get("THRIFT_REQUIRE_READERS"):
        return importlib.import_module(name)  # fails loudly instead of skipping
    return pytest.importorskip(name)


def test_markdown_reader():
    kinds = [k for k, _ in exporters.blocks(MD)]
    assert kinds[:3] == ["heading", "para", "heading"] and "table" in kinds and "code" in kinds
    table = next(d for k, d in exporters.blocks(MD) if k == "table")
    assert table == [["Workload", "Model", "Cost"], ["Bingo CSV", "local", "0"], ["Questions", "Haiku", "0.0021"]]
    assert exporters.clean("**bold** and `code` and [link](https://x.org)") == "bold and code and link (https://x.org)"


def well_formed(path):
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        for name in z.namelist():
            if name.endswith((".xml", ".rels")):
                minidom.parseString(z.read(name))      # every part is well-formed XML
        return z.namelist()


def test_docx(tmp_path):
    f = exporters.export(MD, tmp_path / "a.docx")
    names = well_formed(f)
    assert "word/document.xml" in names and "word/styles.xml" in names
    xml = zipfile.ZipFile(f).read("word/document.xml").decode()
    assert 'w:val="Heading1"' in xml and "<w:tbl>" in xml and "Consolas" in xml
    docx = reader("docx")
    d = docx.Document(str(f))
    assert d.paragraphs[0].text == "Release plan" and d.paragraphs[0].style.name == "Heading 1"
    assert d.tables[0].cell(2, 2).text == "0.0021"


def test_xlsx_keeps_numbers_as_numbers(tmp_path):
    f = exporters.export(MD, tmp_path / "a.xlsx")
    well_formed(f)
    sheet = zipfile.ZipFile(f).read("xl/worksheets/sheet1.xml").decode()
    assert '<c r="C3"><v>0.0021</v></c>' in sheet and "Workload" in sheet
    openpyxl = reader("openpyxl")
    ws = openpyxl.load_workbook(str(f)).active
    assert ws["C3"].value == 0.0021 and ws["A1"].font.b


def test_xlsx_without_a_table_lists_the_lines(tmp_path):
    f = exporters.export("Just a short answer.\nSecond line.", tmp_path / "b.xlsx")
    sheet = zipfile.ZipFile(f).read("xl/worksheets/sheet1.xml").decode()
    assert "Just a short answer." in sheet and "Second line." in sheet


def test_pptx_has_a_title_slide_and_one_slide_per_heading(tmp_path):
    f = exporters.export(MD, tmp_path / "a.pptx", "ClassRoar plan")
    names = well_formed(f)
    slides = sorted(n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
    assert len(slides) == 5
    pptx = reader("pptx")
    p = pptx.Presentation(str(f))
    titles = [s.shapes[0].text_frame.text for s in p.slides]
    assert titles == ["ClassRoar plan", "Release plan", "Goals", "Costs", "Steps"]


def test_long_slides_are_split():
    md = "## Many points\n" + "\n".join(f"- point {i}" for i in range(16))
    titles = [t for t, _ in exporters.slides_from(md, "Deck")]
    assert titles == ["Deck", "Many points", "Many points (continued)", "Many points (continued)"]


def test_pdf_is_valid_and_readable(tmp_path):
    f = exporters.export(MD * 6, tmp_path / "a.pdf", "ClassRoar plan")
    data = f.read_bytes()
    assert data.startswith(b"%PDF-1.4") and data.rstrip().endswith(b"%%EOF")
    xref = int(re.search(rb"startxref\n(\d+)", data).group(1))
    assert data[xref:xref + 4] == b"xref"                               # the cross-reference table is where it says
    pages = int(re.search(rb"/Count (\d+)", data).group(1))
    assert pages >= 2 and b"(Page 2 of" in data
    assert b"GBP" in data and b"(Prices - in GBP" in data            # characters PDF fonts lack are replaced


def test_pdf_wraps_long_words_and_lines(tmp_path):
    lines = exporters._wrap("x" * 500 + " end", 11, 200)
    assert all(exporters._width(ln, 11) <= 200 for ln in lines) and lines[-1].endswith("end")


def test_unknown_format_is_refused(tmp_path):
    with pytest.raises(ValueError):
        exporters.export(MD, tmp_path / "a.odt")
    with pytest.raises(FileError):
        save_answer(MD, tmp_path / "a.odt")


def test_save_answer_writes_every_format(tmp_path):
    for ext in (".md", ".txt", ".html", ".docx", ".pdf", ".pptx", ".xlsx"):
        out = save_answer(MD, tmp_path / f"answer{ext}")
        assert (tmp_path / f"answer{ext}").stat().st_size > 50 and out.endswith(ext)


def test_html_is_built_without_extra_packages():
    page = markdown_to_html(MD, "Plan")
    assert "<h1>Release plan</h1>" in page and "<table>" in page and "<li>Run the benchmark</li>" in page
    assert "<pre><code>print(&quot;hello&quot;)</code></pre>" in page


def test_cli_output_flag(tmp_path, capsys):
    from thrift_router import cli
    out = tmp_path / "answer.pdf"
    cli.main(["--demo", "--output", str(out), "Write a short plan for a quiz night."])
    assert out.read_bytes().startswith(b"%PDF") and "saved to" in capsys.readouterr().out
