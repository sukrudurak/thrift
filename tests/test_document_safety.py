"""Documents and dashboard stabilisation (ChatGPT review H06, M16-M21). No paid calls."""

import base64
import http.client
import io
import json
import os
import re
import zipfile

import pytest

from thrift_router import exporters, files, web

sys_path = os.path.dirname(__file__)
import sys  # noqa: E402
sys.path.insert(0, sys_path)
from test_dashboard import call, server  # noqa: E402,F401


def reader(name):
    import importlib
    if os.environ.get("THRIFT_REQUIRE_READERS"):
        return importlib.import_module(name)
    return pytest.importorskip(name)


# ---------------------------------------------------------------- H06 nothing is cut from slides

def long_markdown():
    para = "PARA-START " + " ".join(f"word{i}" for i in range(400)) + " PARA-MIDDLE " + \
        " ".join(f"more{i}" for i in range(400)) + " PARA-END"
    code = "CODE-START\n" + "\n".join(f"line_{i} = {i}  # comment" for i in range(60)) + "\nCODE-MIDDLE\n" + \
        "\n".join(f"other_{i} = {i}" for i in range(60)) + "\nCODE-END"
    bullets = "\n".join(f"- bullet {i} BULLET-{i}" for i in range(20))
    return f"# Report\n\nIntro line.\n\n## Long part\n\n{para}\n\n```python\n{code}\n```\n\n{bullets}\n\n## Last\n\nFINAL-MARKER"


def slide_texts(path):
    with zipfile.ZipFile(path) as z:
        names = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                       key=lambda n: int(re.findall(r"\d+", n)[0]))
        return [" ".join(re.findall(r"<a:t>(.*?)</a:t>", z.read(n).decode(), re.S)) for n in names]


def test_every_marker_survives_in_the_slides_in_order(tmp_path):
    out = exporters.export(long_markdown(), tmp_path / "long.pptx")
    text = "\n".join(slide_texts(out))
    markers = ["PARA-START", "PARA-MIDDLE", "PARA-END", "CODE-START", "CODE-MIDDLE", "CODE-END", "BULLET-0",
               "BULLET-19", "FINAL-MARKER"]
    positions = [text.index(m) for m in markers]
    assert positions == sorted(positions)                                  # original order kept
    assert all(f"word{i}" in text for i in range(400)) and all(f"line_{i} = {i}" in text for i in range(60))


def test_continuation_slides_stay_readable(tmp_path):
    slides = exporters.slides_from(long_markdown(), "Report")
    for title, paras in slides[1:]:
        assert len(paras) <= exporters.SLIDE_ITEMS
        assert sum(len(t) for t, _ in paras) <= exporters.SLIDE_CHARS + exporters.PIECE_CHARS
    assert any(t.endswith("(continued)") for t, _ in slides)


def test_the_long_pptx_opens_in_a_real_reader(tmp_path):
    pptx = reader("pptx")
    out = exporters.export(long_markdown(), tmp_path / "long.pptx")
    deck = pptx.Presentation(str(out))
    text = " ".join(sh.text_frame.text for s in deck.slides for sh in s.shapes if sh.has_text_frame)
    assert "PARA-END" in text and "CODE-END" in text and "FINAL-MARKER" in text


# ---------------------------------------------------------------- M17 safe Word reading

def make_docx(path, xml, compress=zipfile.ZIP_DEFLATED):
    with zipfile.ZipFile(path, "w", compress) as z:
        z.writestr("word/document.xml", xml)
    return path


def test_a_normal_word_file_is_read(tmp_path):
    f = make_docx(tmp_path / "ok.docx", '<w:document><w:body><w:p><w:r><w:t>Hello</w:t></w:r></w:p></w:body></w:document>')
    assert files.docx_to_text(f) == "Hello"


def test_a_zip_bomb_is_refused_before_it_is_unpacked(tmp_path):
    f = make_docx(tmp_path / "bomb.docx", "<w:document>" + " " * (30 * 1024 * 1024) + "</w:document>")
    with pytest.raises(files.FileError, match="limit|suspicious"):
        files.docx_to_text(f)


def test_a_tightly_compressed_file_is_refused(tmp_path):
    f = make_docx(tmp_path / "ratio.docx", "<w:document>" + "a" * (5 * 1024 * 1024) + "</w:document>")
    with pytest.raises(files.FileError, match="suspicious"):
        files.docx_to_text(f)


@pytest.mark.parametrize("content", [b"not a zip at all", b"PK\x03\x04broken"])
def test_a_broken_word_file_gives_a_clear_error(tmp_path, content):
    f = tmp_path / "bad.docx"
    f.write_bytes(content)
    with pytest.raises(files.FileError):
        files.docx_to_text(f)


def test_a_zip_without_a_document_or_with_bad_xml_gives_a_clear_error(tmp_path):
    with zipfile.ZipFile(tmp_path / "empty.docx", "w") as z:
        z.writestr("other.txt", "x")
    with pytest.raises(files.FileError, match="not a Word document"):
        files.docx_to_text(tmp_path / "empty.docx")
    with pytest.raises(files.FileError, match="not a valid Word"):
        files.docx_to_text(make_docx(tmp_path / "x.docx", "\x00\x01 garbage"))


# ---------------------------------------------------------------- M16 request limits

def raw_post(base, path, body, length=None, extra=None):
    host, port = base.replace("http://", "").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=30)
    headers = {"Content-Type": "application/json", "X-Thrift": "1", "Host": f"127.0.0.1:{port}", **(extra or {})}
    headers["Content-Length"] = str(len(body)) if length is None else length
    conn.putrequest("POST", path, skip_host=True, skip_accept_encoding=True)
    for k, v in headers.items():
        conn.putheader(k, v)
    conn.endheaders()
    if body:
        try:
            conn.send(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
    r = conn.getresponse()
    return r.status, json.loads(r.read() or b"{}")


def test_a_huge_request_is_refused_before_it_is_read(server):
    base, _ = server
    status, data = raw_post(base, "/api/ask", b"", length=str(web.MAX_BODY + 1))
    assert status == 413


@pytest.mark.parametrize("length", ["abc", "-5"])
def test_a_bad_content_length_is_refused(server, length):
    base, _ = server
    status, _ = raw_post(base, "/api/ask", b"", length=length)
    assert status == 400


def test_bad_base64_and_oversized_files_are_refused(server):
    base, _ = server
    status, data = call(base, "/api/ask", {"prompt": "hi", "files": [{"name": "a.txt", "data": "%%%not base64"}]})
    assert status == 400 and "base64" in data["error"]
    big = "A" * (web.MAX_FILE * 4 // 3 + 100)
    status, data = call(base, "/api/ask", {"prompt": "hi", "files": [{"name": "a.txt", "data": big}]})
    assert status == 413
    status, _ = call(base, "/api/ask", {"prompt": "hi", "files": [{"name": "x", "data": "eA=="}] * 11})
    assert status == 400
    status, _ = call(base, "/api/ask", [1, 2, 3])
    assert status == 400


# ---------------------------------------------------------------- M19 every format downloads

SIGNATURES = {"md": b"# ", "txt": b"#", "html": b"<!DOCTYPE html>", "docx": b"PK", "pdf": b"%PDF",
              "pptx": b"PK", "xlsx": b"PK"}


@pytest.mark.parametrize("fmt", list(SIGNATURES))
def test_the_dashboard_exports_every_format(server, fmt):
    base, _ = server
    host, port = base.replace("http://", "").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=30)
    body = json.dumps({"text": "# Title\n\nHello EXPORT-MARKER\n\n| a | b |\n|---|---|\n| 1 | 2 |", "format": fmt})
    conn.request("POST", "/api/export", body, {"Content-Type": "application/json", "X-Thrift": "1"})
    r = conn.getresponse()
    data = r.read()
    assert r.status == 200 and data.startswith(SIGNATURES[fmt])
    assert r.getheader("Content-Type") == web.CONTENT_TYPES[f".{fmt}"]
    assert f'filename="thrift-answer.{fmt}"' in r.getheader("Content-Disposition")
    if fmt in ("docx", "pptx", "xlsx"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            assert "EXPORT-MARKER" in "".join(z.read(n).decode("utf-8", "ignore") for n in z.namelist())
    elif fmt != "pdf":
        assert b"EXPORT-MARKER" in data


def test_the_page_offers_every_format():
    page = (exporters.Path(web.__file__).parent / "web" / "index.html").read_text(encoding="utf-8")
    for fmt in SIGNATURES:
        assert f'data-act="{fmt}"' in page


# ---------------------------------------------------------------- M20 scan boundaries

def test_scanning_outside_the_project_needs_confirmation(server, tmp_path_factory):
    base, _ = server
    outside = tmp_path_factory.mktemp("elsewhere")
    (outside / "a.py").write_text("print(1)\n")
    status, data = call(base, "/api/audit", {"project": str(outside)})
    assert status == 409 and data["confirm"]
    status, _ = call(base, "/api/audit", {"project": str(outside), "confirm_outside": True})
    assert status == 200


def test_private_and_system_folders_are_never_scanned(server):
    base, _ = server
    for folder in (os.path.expanduser("~"), os.path.expanduser("~/.ssh"), os.path.abspath(os.sep)):
        status, data = call(base, "/api/audit", {"project": folder, "confirm_outside": True})
        assert status == 400, folder


# ---------------------------------------------------------------- M21 MCP docs

def test_mcp_docs_list_every_format():
    src = (exporters.Path(web.__file__).parent / "mcp_server.py").read_text(encoding="utf-8")
    assert ".pdf, .pptx or .xlsx" in src


def test_excel_keeps_the_text_around_tables(tmp_path):
    md = "# Prices\n\nBEFORE-TABLE note\n\n| item | cost |\n|---|---|\n| tea | 2 |\n\nAFTER-TABLE note"
    out = exporters.export(md, tmp_path / "t.xlsx")
    with zipfile.ZipFile(out) as z:
        allxml = "".join(z.read(n).decode() for n in z.namelist())
    assert "BEFORE-TABLE" in allxml and "AFTER-TABLE" in allxml and 'name="Text"' in allxml
    openpyxl = reader("openpyxl")
    wb = openpyxl.load_workbook(out)
    assert wb.sheetnames == ["Table 1", "Text"] and wb["Table 1"]["B2"].value == 2


def test_the_pdf_opens_in_a_real_reader_and_keeps_its_text(tmp_path):
    pypdf = reader("pypdf")
    out = exporters.export(long_markdown(), tmp_path / "long.pdf")
    text = " ".join(page.extract_text() for page in pypdf.PdfReader(str(out)).pages)
    for marker in ("PARA-START", "PARA-END", "CODE-START", "CODE-END", "FINAL-MARKER"):
        assert marker in text


def test_the_word_file_opens_in_a_real_reader_and_keeps_its_text(tmp_path):
    docx = reader("docx")
    out = exporters.export(long_markdown(), tmp_path / "long.docx")
    text = "\n".join(p.text for p in docx.Document(str(out)).paragraphs)
    assert "PARA-END" in text and "CODE-END" in text and "FINAL-MARKER" in text


# ---------------------------------------------------------------- follow-up review: private names first

def test_a_private_folder_inside_a_temporary_folder_is_still_refused(tmp_path):
    for i, name in enumerate((".ssh", ".SSH", "AppData", ".aws")):
        target = tmp_path / f"deep{i}" / name  # its own folder: .ssh and .SSH are one folder on Windows and macOS
        target.mkdir(parents=True)
        assert web._sensitive(target.resolve()), name


def test_an_ordinary_temporary_project_is_allowed(tmp_path):
    (tmp_path / "proj").mkdir()
    assert not web._sensitive((tmp_path / "proj").resolve())


def test_a_confirmed_audit_of_a_private_temporary_folder_is_refused(server, tmp_path_factory):
    base, _ = server
    private = tmp_path_factory.mktemp("box") / ".ssh"
    private.mkdir()
    (private / "a.py").write_text("print(1)\n")
    status, _ = call(base, "/api/audit", {"project": str(private), "confirm_outside": True})
    assert status == 400


def test_a_temporary_folder_under_appdata_is_judged_by_its_own_part(monkeypatch, tmp_path):
    temp = tmp_path / "Users" / "me" / "AppData" / "Local" / "Temp"     # how Windows lays it out
    (temp / "proj").mkdir(parents=True)
    (temp / "x" / ".ssh").mkdir(parents=True)
    monkeypatch.setattr(web.tempfile, "gettempdir", lambda: str(temp))
    assert not web._sensitive((temp / "proj").resolve())
    assert web._sensitive((temp / "x" / ".ssh").resolve())
    assert web._sensitive((tmp_path / "Users" / "me" / "AppData" / "Roaming").resolve())


# ---------------------------------------------------------------- third review: private folders inside the project

def test_a_private_folder_inside_the_project_is_refused(server, tmp_path):
    base, _ = server
    for name in (".ssh", ".AWS"):
        private = tmp_path / "sub" / name                    # tmp_path is the dashboard's project
        private.mkdir(parents=True)
        (private / "a.py").write_text("print(1)\n")
        status, data = call(base, "/api/audit", {"project": str(private)})
        assert status == 400, name
    status, _ = call(base, "/api/audit", {"project": str(tmp_path / "sub")})
    assert status == 200                                     # an ordinary folder in the project still works


def test_the_scan_never_reads_private_folders_inside_a_project(tmp_path):
    from thrift_router.audit import scan
    (tmp_path / "app.py").write_text("import anthropic\n")
    for name in (".ssh", ".Aws", "AppData"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "secret.py").write_text("import anthropic\nKEY = 'PRIVATE-MARKER'\n")
    found = [str(p) for p in scan.list_files(tmp_path)]
    assert any(f.endswith("app.py") for f in found) and not any("secret" in f for f in found)


# ---------------------------------------------------------------- fourth review: links can't escape

def _link(target, link, is_dir=False):
    try:
        link.symlink_to(target, target_is_directory=is_dir)
    except (OSError, NotImplementedError):
        pytest.skip("this system doesn't allow symbolic links for this user (Windows without developer mode)")


def test_links_to_files_outside_the_project_or_in_private_folders_are_never_read(tmp_path):
    from thrift_router.audit import scan
    project, outside = tmp_path / "project", tmp_path / "outside"
    project.mkdir()
    (outside / ".ssh").mkdir(parents=True)
    (outside / "secret.py").write_text("KEY = 'OUTSIDE-MARKER'\n")
    (outside / ".ssh" / "id.py").write_text("KEY = 'PRIVATE-MARKER'\n")
    (project / ".aws").mkdir()
    (project / ".aws" / "creds.py").write_text("KEY = 'INSIDE-PRIVATE'\n")
    (project / "app.py").write_text("import anthropic\n")
    _link(outside / "secret.py", project / "looks_fine.py")
    _link(outside / ".ssh" / "id.py", project / "also_fine.py")
    _link(project / ".aws" / "creds.py", project / "creds_link.py")
    _link(outside, project / "linked_folder", is_dir=True)
    (project / "usage.jsonl").write_text('{"step": "x", "usage": {"input_tokens": 5}}\n')
    (outside / "usage.jsonl").write_text('{"step": "secret", "usage": {"input_tokens": 99}}\n')
    _link(outside / "usage.jsonl", project / "other.jsonl")
    names = sorted(p.name for p in scan.list_files(project))
    assert names == ["app.py"]
    logs = scan.spend_from_logs(project)
    assert logs["files"] == ["usage.jsonl"]                 # the linked log from outside is not read


def test_a_link_inside_the_project_to_an_ordinary_project_file_still_works(tmp_path):
    from thrift_router.audit import scan
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "real.py").write_text("import anthropic\n")
    _link(tmp_path / "src" / "real.py", tmp_path / "alias.py")
    names = sorted(p.name for p in scan.list_files(tmp_path))
    assert names == ["alias.py", "real.py"]


def test_a_broken_link_is_ignored(tmp_path):
    from thrift_router.audit import scan
    _link(tmp_path / "missing.py", tmp_path / "broken.py")
    assert scan.list_files(tmp_path) == []
