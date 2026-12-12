"""
exporters.py - Save an answer as a document: PDF, Word (.docx), PowerPoint (.pptx) or Excel (.xlsx).

Thrift's own writers, standard library only (no third-party packages, no outside service). They
understand the simple Markdown answers usually have:

  # / ## / ### headings      - or * bullets      1. numbered lines
  | tables | like | this |   **bold** (kept as plain text in PDF)   ``` code blocks ```

  docx   headings, paragraphs, bullets, tables and code in a real Word document
  pptx   a title slide, then one slide per ## heading (bullets, wrapped text)
  xlsx   every Markdown table as its own sheet (numbers stay numbers); no table: one line per row
  pdf    A4 pages, headings, wrapped text, page numbers (Latin characters; others become '?')
"""

import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

FORMATS = ("pdf", "docx", "pptx", "xlsx")


# ---------------------------------------------------------------- shared Markdown reader

def blocks(md):
    """Markdown -> [(kind, data)]: heading (level, text), para text, bullet text, number text,
    table [rows], code text."""
    out, lines, i = [], md.replace("\r\n", "\n").split("\n"), 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith("```"):
            code, i = [], i + 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            out.append(("code", "\n".join(code)))
        elif re.match(r"^#{1,6}\s", s):
            level = len(s) - len(s.lstrip("#"))
            out.append(("heading", (min(level, 3), clean(s[level:].strip()))))
        elif s.startswith("|") and s.endswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [clean(c.strip()) for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells):
                    rows.append(cells)
                i += 1
            out.append(("table", rows))
            continue
        elif re.match(r"^[-*•]\s+", s):
            out.append(("bullet", clean(re.sub(r"^[-*•]\s+", "", s))))
        elif re.match(r"^\d+[.)]\s+", s):
            out.append(("number", clean(s)))
        elif s:
            para = [s]
            while i + 1 < len(lines) and lines[i + 1].strip() and not re.match(r"^(#|[-*•]\s|\d+[.)]\s|\||```)",
                                                                             lines[i + 1].strip()):
                i += 1
                para.append(lines[i].strip())
            out.append(("para", clean(" ".join(para))))
        i += 1
    return out


def clean(text):
    """Drop inline Markdown marks (bold, italics, code ticks, link targets)."""
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text)
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])[*_](?!\s)(.+?)(?<!\s)[*_](?![\w*])", r"\1", text)
    return text.replace("`", "")


def _x(s):
    """Text safe for XML (control characters removed)."""
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(s)))


def _zip(path, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _core(title):
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{_x(title)}</dc:title><dc:creator>Thrift</dc:creator>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{_now()}</dcterms:created></cp:coreProperties>')


def _rels(items):
    body = "".join(f'<Relationship Id="{i}" Type="{t}" Target="{tg}"/>' for i, t, tg in items)
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{body}</Relationships>')


R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_CORE = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"


# ---------------------------------------------------------------- docx

def to_docx(md, path, title="Thrift answer"):
    W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

    def run(text, bold=False, mono=False, size=None):
        props = ("<w:b/>" if bold else "") + ('<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>' if mono else "") \
            + (f'<w:sz w:val="{size}"/>' if size else "")
        parts = str(text).split("\n")
        inner = '<w:br/>'.join(f'<w:t xml:space="preserve">{_x(p)}</w:t>' for p in parts)
        return f"<w:r>{'<w:rPr>' + props + '</w:rPr>' if props else ''}{inner}</w:r>"

    def para(text, style=None, **k):
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f"<w:p>{ppr}{run(text, **k)}</w:p>"

    body = []
    for kind, data in blocks(md):
        if kind == "heading":
            body.append(para(data[1], f"Heading{data[0]}"))
        elif kind == "bullet":
            body.append(para("• " + data, "ListParagraph"))
        elif kind == "number":
            body.append(para(data, "ListParagraph"))
        elif kind == "code":
            body.append(para(data, "Code", mono=True))
        elif kind == "table":
            cols = max(len(r) for r in data)
            width = 9000 // max(cols, 1)
            rows = []
            for n, r in enumerate(data):
                cells = "".join(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/></w:tcPr>'
                                f"{para(c, bold=(n == 0))}</w:tc>" for c in r + [""] * (cols - len(r)))
                rows.append(f"<w:tr>{cells}</w:tr>")
            borders = "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="999999"/>'
                              for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
            grid = "".join(f'<w:gridCol w:w="{width}"/>' for _ in range(cols))
            body.append(f'<w:tbl><w:tblPr><w:tblW w:w="{width * cols}" w:type="dxa"/><w:tblBorders>{borders}'
                        f"</w:tblBorders></w:tblPr><w:tblGrid>{grid}</w:tblGrid>{''.join(rows)}</w:tbl>"
                        "<w:p/>")
        else:
            body.append(para(data))
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W}><w:body>'
                + "".join(body) +
                '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" '
                'w:left="1440" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>')

    def style(sid, name, size, bold=True, after=120, font=None):
        rpr = ("<w:b/>" if bold else "") + (f'<w:rFonts w:ascii="{font}" w:hAnsi="{font}"/>' if font else "") \
            + f'<w:sz w:val="{size}"/>'
        return (f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/><w:basedOn w:val="Normal"/>'
                f'<w:pPr><w:keepNext/><w:spacing w:before="{240 if bold else 0}" w:after="{after}"/></w:pPr>'
                f"<w:rPr>{rpr}</w:rPr></w:style>")
    styles = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles {W}>'
              '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/><w:sz w:val="22"/>'
              '</w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/>'
              '</w:pPr></w:pPrDefault></w:docDefaults>'
              '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
              + style("Heading1", "heading 1", 32) + style("Heading2", "heading 2", 28)
              + style("Heading3", "heading 3", 24) + style("ListParagraph", "List Paragraph", 22, False, 60)
              + style("Code", "Code", 20, False, 120, "Consolas") + "</w:styles>")
    _zip(path, {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '</Types>',
        "_rels/.rels": _rels([("rId1", R + "/officeDocument", "word/document.xml"),
                              ("rId2", PKG_CORE, "docProps/core.xml")]),
        "word/_rels/document.xml.rels": _rels([("rId1", R + "/styles", "styles.xml")]),
        "word/document.xml": document, "word/styles.xml": styles, "docProps/core.xml": _core(title)})
    return path


# ---------------------------------------------------------------- xlsx

def _col(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def to_xlsx(md, path, title="Thrift answer"):
    parsed = blocks(md)
    tables = [d for k, d in parsed if k == "table" and d]
    names = [f"Table {i}" for i in range(1, len(tables) + 1)]
    if not tables:  # no table: one line of the answer per row
        tables = [[["Answer"]] + [[ln] for ln in (clean(x) for x in md.splitlines()) if ln.strip()]]
        names = ["Answer"]
    else:  # the text around the tables goes on its own sheet, so nothing is left out
        text = []
        for k, d in parsed:
            if k == "table":
                continue
            value = d[1] if k == "heading" else d
            text += [[ln] for ln in str(value).splitlines() if ln.strip()]
        if text:
            tables.append([["Text"]] + text)
            names.append("Text")
    sheets = []
    for rows in tables:
        xml_rows = []
        for r_i, row in enumerate(rows, 1):
            cells = []
            for c_i, v in enumerate(row, 1):
                ref = f"{_col(c_i)}{r_i}"
                num = v.replace(",", "").replace("£", "").replace("$", "").strip()
                if r_i > 1 and re.fullmatch(r"-?\d+(\.\d+)?", num):
                    cells.append(f'<c r="{ref}"><v>{num}</v></c>')
                else:
                    style = ' s="1"' if r_i == 1 else ""
                    cells.append(f'<c r="{ref}" t="inlineStr"{style}><is><t xml:space="preserve">{_x(v)}</t></is></c>')
            xml_rows.append(f'<row r="{r_i}">{"".join(cells)}</row>')
        widths = [min(60, max(10, max((len(r[c]) if c < len(r) else 0) for r in rows) + 2))
                  for c in range(max(len(r) for r in rows))]
        cols = "".join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths, 1))
        sheets.append('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                      '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                      '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" state="frozen"/>'
                      f'</sheetView></sheetViews><cols>{cols}</cols><sheetData>{"".join(xml_rows)}</sheetData></worksheet>')
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                      for i in range(1, len(sheets) + 1)) +
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '</Types>',
        "_rels/.rels": _rels([("rId1", R + "/officeDocument", "xl/workbook.xml"),
                              ("rId2", PKG_CORE, "docProps/core.xml")]),
        "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="{R}"><sheets>'
            + "".join(f'<sheet name="{_x(names[i - 1])}" sheetId="{i}" r:id="rId{i}"/>' for i in range(1, len(sheets) + 1))
            + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": _rels([(f"rId{i}", R + "/worksheet", f"worksheets/sheet{i}.xml")
                                             for i in range(1, len(sheets) + 1)]
                                            + [(f"rId{len(sheets) + 1}", R + "/styles", "styles.xml")]),
        "xl/styles.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>',
        "docProps/core.xml": _core(title)}
    for i, sheet in enumerate(sheets, 1):
        files[f"xl/worksheets/sheet{i}.xml"] = sheet
    _zip(path, files)
    return path


# ---------------------------------------------------------------- pptx

P = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" ' \
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ' \
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
EMU_W, EMU_H = 12192000, 6858000  # 16:9


def _sp(sid, name, x, y, w, h, paras, size, bold=False, colour="1F2937"):
    ps = "".join(f'<a:p><a:pPr marL="{285750 if b else 0}" indent="{-285750 if b else 0}">'
                 + ('<a:buFont typeface="Arial"/><a:buChar char="•"/>' if b else "<a:buNone/>")
                 + f'</a:pPr><a:r><a:rPr lang="en-GB" sz="{size}" b="{1 if bold else 0}" dirty="0">'
                 f'<a:solidFill><a:srgbClr val="{colour}"/></a:solidFill></a:rPr><a:t>{_x(t)}</a:t></a:r></a:p>'
                 for t, b in paras) or "<a:p/>"
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="{name}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>'
            '<p:txBody><a:bodyPr wrap="square" lIns="0" rIns="0"><a:normAutofit/></a:bodyPr><a:lstStyle/>'
            f'{ps}</p:txBody></p:sp>')


def _slide(title, paras, first=False):
    bar = ('<p:sp><p:nvSpPr><p:cNvPr id="4" name="Accent"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr>'
           f'<a:xfrm><a:off x="609600" y="{2286000 if first else 1295400}"/><a:ext cx="1219200" cy="76200"/></a:xfrm>'
           '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="F59E0B"/></a:solidFill>'
           '<a:ln><a:noFill/></a:ln></p:spPr></p:sp>')
    if first:
        shapes = _sp(2, "Title", 609600, 2590800, 10972800, 1524000, [(title, False)], 4400, True) + \
            _sp(3, "Subtitle", 609600, 4114800, 10972800, 914400, paras, 2000, colour="4B5563")
    else:
        shapes = _sp(2, "Title", 609600, 457200, 10972800, 762000, [(title, False)], 3200, True) + \
            _sp(3, "Body", 609600, 1600200, 10972800, 4800600, paras, 2000)
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:sld {P}><p:cSld><p:spTree>'
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/>'
            f'</a:xfrm></p:grpSpPr>{shapes}{bar}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>')


SLIDE_ITEMS = 7        # most paragraphs on one slide
SLIDE_CHARS = 900      # most text on one slide; more goes on a continuation slide
PIECE_CHARS = 420      # a longer paragraph is split at a word boundary (nothing is dropped)
CODE_LINES = 14        # a longer code block continues on the next slide


def _pieces(text, size=PIECE_CHARS):
    """Split a long paragraph at word boundaries. Every character is kept."""
    if len(text) <= size:
        return [text]
    out, cur = [], ""
    for word in text.split(" "):
        while len(word) > size:  # one very long word (a URL): split it
            if cur:
                out.append(cur)
                cur = ""
            out.append(word[:size])
            word = word[size:]
        if cur and len(cur) + 1 + len(word) > size:
            out.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}" if cur else word
    if cur:
        out.append(cur)
    return out


def _code_pieces(code):
    lines = code.split("\n")
    out = []
    for i in range(0, max(len(lines), 1), CODE_LINES):
        part = "\n".join(lines[i:i + CODE_LINES])
        out += [p for p in _pieces(part, SLIDE_CHARS)] if len(part) > SLIDE_CHARS else [part]
    return out


def _pack(paras):
    """Group items into slides by count and amount of text, keeping their order."""
    slides, cur, used = [], [], 0
    for text, bullet in paras:
        if cur and (len(cur) >= SLIDE_ITEMS or used + len(text) > SLIDE_CHARS):
            slides.append(cur)
            cur, used = [], 0
        cur.append((text, bullet))
        used += len(text)
    slides.append(cur)
    return slides


def slides_from(md, title):
    """[(title, [(text, is_bullet)])]: a title slide, then one slide per heading. Long sections,
    paragraphs and code continue on further slides; no content is cut."""
    out, cur = [], None
    intro = []
    for kind, data in blocks(md):
        if kind == "heading" and data[0] <= 2:
            cur = (data[1], [])
            out.append(cur)
            continue
        items = []
        if kind == "heading":
            items = [(p, False) for p in _pieces(data[1])]
        elif kind == "table":
            for row in data:
                items += [(p, True) for p in _pieces(" · ".join(row))]
        elif kind == "code":
            items = [(p, False) for p in _code_pieces(data)]
        else:
            items = [(p, kind in ("bullet", "number")) for p in _pieces(data)]
        (cur[1] if cur else intro).extend(items)
    take = 0
    while take < min(2, len(intro)) and sum(len(t) for t, _ in intro[:take + 1]) <= 400:
        take += 1
    first = (title, [(t, False) for t, _ in intro[:take]])
    if not out and intro[take:]:
        out = [("Summary", intro[take:])]
    elif intro[take:]:
        out.insert(0, ("Summary", intro[take:]))
    split = []
    for t, paras in out:
        for n, group in enumerate(_pack(paras)):
            split.append((t + (" (continued)" if n else ""), group))
    return [first] + split


def to_pptx(md, path, title="Thrift answer"):
    slides = slides_from(md, title)
    n = len(slides)
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
            '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
            '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
            '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
            + "".join(f'<Override PartName="/ppt/slides/slide{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
                      for i in range(1, n + 1)) +
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '</Types>',
        "_rels/.rels": _rels([("rId1", R + "/officeDocument", "ppt/presentation.xml"),
                              ("rId2", PKG_CORE, "docProps/core.xml")]),
        "ppt/presentation.xml": f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:presentation {P}>'
            '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:sldIdLst>'
            + "".join(f'<p:sldId id="{255 + i}" r:id="rId{i + 1}"/>' for i in range(1, n + 1)) +
            f'</p:sldIdLst><p:sldSz cx="{EMU_W}" cy="{EMU_H}"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>',
        "ppt/_rels/presentation.xml.rels": _rels(
            [("rId1", R + "/slideMaster", "slideMasters/slideMaster1.xml")]
            + [(f"rId{i + 1}", R + "/slide", f"slides/slide{i}.xml") for i in range(1, n + 1)]
            + [(f"rId{n + 2}", R + "/theme", "theme/theme1.xml")]),
        "ppt/slideMasters/slideMaster1.xml": f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:sldMaster {P}>'
            '<p:cSld><p:bg><p:bgPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
            '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:spTree>'
            '</p:cSld><p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
            'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
            '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst></p:sldMaster>',
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": _rels([("rId1", R + "/slideLayout", "../slideLayouts/slideLayout1.xml"),
                                                              ("rId2", R + "/theme", "../theme/theme1.xml")]),
        "ppt/slideLayouts/slideLayout1.xml": f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<p:sldLayout {P} type="blank"><p:cSld name="Blank"><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/>'
            '<p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:spTree></p:cSld>'
            '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>',
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": _rels([("rId1", R + "/slideMaster", "../slideMasters/slideMaster1.xml")]),
        "ppt/theme/theme1.xml": _theme(),
        "docProps/core.xml": _core(title)}
    for i, (t, paras) in enumerate(slides, 1):
        files[f"ppt/slides/slide{i}.xml"] = _slide(t, paras, first=(i == 1))
        files[f"ppt/slides/_rels/slide{i}.xml.rels"] = _rels([("rId1", R + "/slideLayout", "../slideLayouts/slideLayout1.xml")])
    _zip(path, files)
    return path


def _theme():
    colours = {"dk1": "111827", "lt1": "FFFFFF", "dk2": "1F2937", "lt2": "F3F4F6", "accent1": "F59E0B",
               "accent2": "10B981", "accent3": "3B82F6", "accent4": "EF4444", "accent5": "8B5CF6",
               "accent6": "14B8A6", "hlink": "2563EB", "folHlink": "7C3AED"}
    clr = "".join(f'<a:{k}><a:srgbClr val="{v}"/></a:{k}>' for k, v in colours.items())
    fill = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    line = '<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Thrift">'
            f'<a:themeElements><a:clrScheme name="Thrift">{clr}</a:clrScheme>'
            '<a:fontScheme name="Thrift"><a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/>'
            '</a:majorFont><a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont>'
            f'</a:fontScheme><a:fmtScheme name="Thrift"><a:fillStyleLst>{fill * 3}</a:fillStyleLst>'
            f'<a:lnStyleLst>{line * 3}</a:lnStyleLst><a:effectStyleLst>'
            + '<a:effectStyle><a:effectLst/></a:effectStyle>' * 3 +
            f'</a:effectStyleLst><a:bgFillStyleLst>{fill * 3}</a:bgFillStyleLst></a:fmtScheme></a:themeElements>'
            '</a:theme>')


# ---------------------------------------------------------------- pdf

# Helvetica widths (per 1000 units) for ASCII 32..126, from the standard font metrics.
_HELV = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556,
         556, 556, 556, 556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667,
         556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556,
         556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722,
         500, 500, 500, 334, 260, 334, 584]


def _width(text, size, mono=False):
    if mono:
        return len(text) * 600 * size / 1000
    return sum(_HELV[ord(c) - 32] if 32 <= ord(c) <= 126 else 556 for c in text) * size / 1000


def _latin(text):
    text = (text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("–", "-")
            .replace("—", "-").replace("•", "-").replace("…", "...").replace("£", "GBP "))
    return "".join(c if 32 <= ord(c) <= 126 or c == "\n" else "?" for c in text)


def _wrap(text, size, width, mono=False):
    out = []
    for raw in text.split("\n"):
        words, line = raw.split(" "), ""
        for w in words:
            trial = (line + " " + w) if line else w
            if _width(trial, size, mono) <= width:
                line = trial
                continue
            if line:
                out.append(line)
            while _width(w, size, mono) > width:  # a very long word
                cut = max(1, int(len(w) * width / _width(w, size, mono)))
                out.append(w[:cut])
                w = w[cut:]
            line = w
        out.append(line)
    return out


def to_pdf(md, path, title="Thrift answer"):
    W, H, M = 595.28, 841.89, 56.0
    pages, ops, y = [], [], H - M

    def new_page():
        nonlocal ops, y
        if ops:
            pages.append(ops)
        ops, y = [], H - M

    def write(lines, size, font="F1", gap=4, indent=0.0, mono=False):
        nonlocal y
        for ln in lines:
            if y - size < M + 20:
                new_page()
            y -= size + 2
            esc = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"BT /{'F3' if mono else font} {size} Tf {M + indent:.2f} {y:.2f} Td ({esc}) Tj ET")
        y -= gap

    usable = W - 2 * M
    write(_wrap(_latin(title), 20, usable), 20, "F2", 10)
    for kind, data in blocks(md):
        if kind == "heading":
            size = {1: 16, 2: 14, 3: 12}[data[0]]
            y -= 6
            write(_wrap(_latin(data[1]), size, usable), size, "F2", 4)
        elif kind in ("bullet", "number"):
            text = ("- " + data) if kind == "bullet" else data
            write(_wrap(_latin(text), 11, usable - 14), 11, indent=14)
        elif kind == "code":
            write(_wrap(_latin(data), 9, usable - 10, mono=True), 9, mono=True, indent=10, gap=8)
        elif kind == "table":
            for n, row in enumerate(data):
                write(_wrap(_latin(" | ".join(row)), 10, usable), 10, "F2" if n == 0 else "F1", 1)
            y -= 6
        else:
            write(_wrap(_latin(data), 11, usable), 11, gap=8)
    new_page()
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>"]
    kids = []
    for n, page in enumerate(pages, 1):
        page = page + [f"BT /F1 9 Tf {W - M - 40:.2f} {M - 24:.2f} Td (Page {n} of {len(pages)}) Tj ET"]
        stream = "\n".join(page).encode("latin-1")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n".encode("latin-1") + stream + b"\nendstream")
        content = len(objs)
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {W} {H}] /Contents {content} 0 R "
                    "/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> >>")
        kids.append(len(objs))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    objs.append(f"<< /Title ({_latin(title)}) /Producer (Thrift) >>")
    out, offsets = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"), []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        body = o if isinstance(o, bytes) else o.encode("latin-1")
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{off:010d} 00000 n \n".encode() for off in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info {len(objs)} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    Path(path).write_bytes(bytes(out))
    return path


WRITERS = {"pdf": to_pdf, "docx": to_docx, "pptx": to_pptx, "xlsx": to_xlsx}


def export(md, path, title="Thrift answer"):
    """Write the answer to `path`; the format comes from its extension."""
    path = Path(path)
    fmt = path.suffix.lower().lstrip(".")
    if fmt not in WRITERS:
        raise ValueError(f"--output must end in .{', .'.join(FORMATS)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    return WRITERS[fmt](md, path, title)
