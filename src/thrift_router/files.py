"""
files.py - reading files into a request and saving answers as files.

Input:  PDF and images are sent to Claude as they are (Claude can read them).
        Word (.docx) files are turned into text. Code and text files are
        sent as text with their file name.
Output: .md, .txt, .html and .docx. HTML and Word need the optional extras:
        pip install "thrift-router[files]"
"""

import base64
import html
import mimetypes
import re
import zipfile
from pathlib import Path

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp"}


class FileError(Exception):
    pass


# ------------------------------------------------------------------ input

def docx_to_text(path):
    """Read the text of a Word file without any extra package."""
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", errors="ignore")
    paragraphs = []
    for para in re.findall(r"<w:p[ >].*?</w:p>", xml, re.DOTALL):
        text = "".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", para, re.DOTALL))
        paragraphs.append(html.unescape(text))
    return "\n".join(paragraphs).strip()


def file_to_blocks(path, max_mb=20):
    """Turn one file into message content blocks for the Claude API."""
    path = Path(path).expanduser()
    if not path.is_file():
        raise FileError(f"File not found: {path}")
    if path.stat().st_size > max_mb * 1024 * 1024:
        raise FileError(f"{path.name} is bigger than {max_mb} MB")
    suffix = path.suffix.lower()
    data = path.read_bytes()

    if suffix == ".pdf":
        return [{"type": "text", "text": f"Attached file: {path.name}"},
                {"type": "document", "title": path.name,
                 "source": {"type": "base64", "media_type": "application/pdf",
                            "data": base64.standard_b64encode(data).decode()}}]
    if suffix in IMAGE_TYPES:
        return [{"type": "text", "text": f"Attached image: {path.name}"},
                {"type": "image", "source": {"type": "base64", "media_type": IMAGE_TYPES[suffix],
                                             "data": base64.standard_b64encode(data).decode()}}]
    if suffix == ".docx":
        text = docx_to_text(path)
    else:
        guess = mimetypes.guess_type(path.name)[0] or ""
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise FileError(f"{path.name} is not a text, PDF, Word or image file ({guess or suffix})")
    lang = suffix.lstrip(".") or "text"
    return [{"type": "text", "text": f"Attached file: {path.name}\n```{lang}\n{text}\n```"}]


# ------------------------------------------------------------------ output

def markdown_to_html(text, title="Thrift answer"):
    try:
        import markdown
        body = markdown.markdown(text, extensions=["fenced_code", "tables"])
    except ImportError:
        body = f"<pre>{html.escape(text)}</pre>"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;line-height:1.6;color:#1f2328}}
pre{{background:#1e1e1e;color:#d4d4d4;padding:1rem;border-radius:8px;overflow:auto}}
code{{font-family:ui-monospace,Consolas,monospace}}
table{{border-collapse:collapse}}td,th{{border:1px solid #d0d7de;padding:.4rem .7rem}}
</style></head><body>
{body}
</body></html>"""


def markdown_to_docx(text, path):
    try:
        from docx import Document
        from docx.shared import Pt
    except ImportError:
        raise FileError('Saving Word files needs an extra package: pip install "thrift-router[files]"')
    doc = Document()
    in_code, code_lines = False, []
    for line in text.splitlines():
        if line.startswith("```"):
            if in_code:
                para = doc.add_paragraph()
                run = para.add_run("\n".join(code_lines))
                run.font.name, run.font.size = "Consolas", Pt(9.5)
                code_lines = []
            in_code = not in_code
            continue
        if in_code:
            code_lines.append(line)
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)", line)
        if heading:
            doc.add_heading(heading.group(2), level=min(len(heading.group(1)), 4))
        elif re.match(r"^\s*[-*]\s+", line):
            _add_rich(doc.add_paragraph(style="List Bullet"), re.sub(r"^\s*[-*]\s+", "", line))
        elif re.match(r"^\s*\d+[.)]\s+", line):
            _add_rich(doc.add_paragraph(style="List Number"), re.sub(r"^\s*\d+[.)]\s+", "", line))
        elif line.strip():
            _add_rich(doc.add_paragraph(), line)
    doc.save(path)


def _add_rich(paragraph, text):
    """Add text and turn **bold** parts into bold runs."""
    for i, part in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
        if part:
            paragraph.add_run(part).bold = (i % 2 == 1)


def save_answer(text, path):
    """Save an answer. The file type comes from the file name."""
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    suffix = path.suffix.lower()
    if suffix in (".md", ".txt", ""):
        path.write_text(text, encoding="utf-8")
    elif suffix in (".html", ".htm"):
        path.write_text(markdown_to_html(text, path.stem), encoding="utf-8")
    elif suffix == ".docx":
        markdown_to_docx(text, path)
    else:
        raise FileError(f"Can't save as {suffix}. Use .md, .txt, .html or .docx")
    return str(path)
