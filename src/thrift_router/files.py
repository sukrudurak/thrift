"""
files.py - reading files into a request and saving answers as files.

Input:  PDF and images are sent to Claude as they are (Claude can read them).
        Word (.docx) files are turned into text. Code and text files are
        sent as text with their file name.
Output: .md, .txt, .html, .docx, .pdf, .pptx and .xlsx, all written by Thrift's own code
        (see exporters.py): no extra packages and no outside service.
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

DOCX_MAX_XML = 25 * 1024 * 1024   # the document text may unpack to at most this
DOCX_MAX_RATIO = 200               # a ZIP member that grows more than this when unpacked is refused


def docx_to_text(path):
    """Read the text of a Word file without any extra package, within safe size limits."""
    try:
        with zipfile.ZipFile(path) as z:
            try:
                info = z.getinfo("word/document.xml")
            except KeyError:
                raise FileError(f"{Path(path).name} is not a Word document (no word/document.xml)")
            if info.file_size > DOCX_MAX_XML:
                raise FileError(f"{Path(path).name} unpacks to {info.file_size // 1048576} MB of text, more than "
                                f"the {DOCX_MAX_XML // 1048576} MB limit")
            if info.compress_size and info.file_size / info.compress_size > DOCX_MAX_RATIO:
                raise FileError(f"{Path(path).name} is compressed suspiciously tightly (a possible ZIP bomb)")
            with z.open(info) as fh:  # read no more than the limit, whatever the header says
                raw = fh.read(DOCX_MAX_XML + 1)
            if len(raw) > DOCX_MAX_XML:
                raise FileError(f"{Path(path).name} unpacks to more than {DOCX_MAX_XML // 1048576} MB of text")
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, OSError, ValueError, NotImplementedError) as err:
        raise FileError(f"{Path(path).name} could not be read as a Word document ({type(err).__name__})") from err
    xml = raw.decode("utf-8", errors="ignore")
    if "<w:document" not in xml and "<w:body" not in xml:
        raise FileError(f"{Path(path).name} is not a valid Word document")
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
    """A standalone HTML page from the answer's Markdown, with Thrift's own reader (no extra package)."""
    from .exporters import blocks
    e = html.escape
    out, in_list = [], None
    for kind, data in blocks(text):
        want = "ul" if kind == "bullet" else "ol" if kind == "number" else None
        if in_list and want != in_list:
            out.append(f"</{in_list}>")
            in_list = None
        if want and not in_list:
            out.append(f"<{want}>")
            in_list = want
        if kind == "heading":
            out.append(f"<h{data[0]}>{e(data[1])}</h{data[0]}>")
        elif kind == "bullet":
            out.append(f"<li>{e(data)}</li>")
        elif kind == "number":
            item = re.sub(r"^\d+[.)]\s+", "", data)
            out.append(f"<li>{e(item)}</li>")
        elif kind == "code":
            out.append(f"<pre><code>{e(data)}</code></pre>")
        elif kind == "table":
            rows = "".join("<tr>" + "".join(f"<{'th' if n == 0 else 'td'}>{e(c)}</{'th' if n == 0 else 'td'}>"
                                            for c in r) + "</tr>" for n, r in enumerate(data))
            out.append(f"<table>{rows}</table>")
        else:
            out.append(f"<p>{e(data)}</p>")
    if in_list:
        out.append(f"</{in_list}>")
    body = "\n".join(out)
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


def save_answer(text, path):
    """Save an answer. The file type comes from the file name."""
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    suffix = path.suffix.lower()
    if suffix in (".md", ".txt", ""):
        path.write_text(text, encoding="utf-8")
    elif suffix in (".html", ".htm"):
        path.write_text(markdown_to_html(text, path.stem), encoding="utf-8")
    elif suffix in (".docx", ".pdf", ".pptx", ".xlsx"):
        from .exporters import export
        export(text, path, path.stem.replace("-", " ").replace("_", " "))
    else:
        raise FileError(f"Can't save as {suffix}. Use .md, .txt, .html, .docx, .pdf, .pptx or .xlsx")
    return str(path)
