"""Tests for auto-attaching rendered images for textless PDF pages in text mode."""

import io
from unittest.mock import Mock, patch

from mcp.server.mcpserver import Image
from PIL import Image as PILImage

from moodle_mcp import files

MOODLE_URL = "https://moodle.example/webservice/rest/server.php"
TOKEN = "private-token"


def make_pdf(page_texts: list[str]) -> bytes:
    """Build a minimal valid PDF with optional Helvetica text on each page."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>"]
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(page_texts)))
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(page_texts)} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, text in enumerate(page_texts):
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return out


def _read_pdf(pdf_bytes: bytes, filename: str = "doc.pdf", **kwargs):
    sections = [{
        "name": "Week 1",
        "modules": [{
            "id": 7,
            "name": "Lecture",
            "contents": [{
                "type": "file",
                "filename": filename,
                "filepath": "/",
                "filesize": len(pdf_bytes),
                "mimetype": "application/pdf",
                "timemodified": 1700000000,
                "fileurl": f"https://moodle.example/webservice/pluginfile.php/42/{filename}",
            }],
        }],
    }]
    rsp = Mock(status_code=200, headers={"Content-Type": "application/pdf"})
    rsp.iter_content.return_value = [pdf_bytes]
    rsp.__enter__ = Mock(return_value=rsp)
    rsp.__exit__ = Mock(return_value=False)

    with (
        patch.object(files, "MOODLE_URL", MOODLE_URL),
        patch.object(files, "get_token", lambda: TOKEN),
        patch.object(files, "get_moodle_api_data", return_value=sections),
        patch.object(files.requests, "post", return_value=rsp),
    ):
        return files.read_course_file(42, 7, **kwargs)


def _split_result(result):
    images = [item for item in result if isinstance(item, Image)]
    labels = [item for item in result[1:] if isinstance(item, str)]
    return result[0], labels, images


def test_scanned_pdf_auto_attaches_images_and_names_pages():
    header_and_text, labels, images = _split_result(_read_pdf(make_pdf(["", ""]), filename="scan2.pdf"))
    assert len(images) == 2
    assert labels == ["--- Page 1 ---", "--- Page 2 ---"]
    assert "No text layer" in header_and_text
    assert "1-2" in header_and_text
    assert "as_images=true" in header_and_text
    for img in images:
        assert img.to_image_content().mime_type == "image/jpeg"
        picture = PILImage.open(io.BytesIO(img.data))
        assert max(picture.size) <= files.IMAGE_MAX_EDGE
        assert len(img.data) <= files.PAGE_IMAGE_MAX_BYTES


def test_mixed_pdf_attaches_only_textless_pages():
    pdf = make_pdf(["Hello page 1", "", "Hello page 3", "   "])
    text, labels, images = _split_result(_read_pdf(pdf, filename="mixed.pdf"))
    assert "Hello page 1" in text
    assert "Hello page 3" in text
    assert labels == ["--- Page 2 ---", "--- Page 4 ---"]
    assert len(images) == 2
    assert "2, 4" in text


def test_text_pdf_attaches_no_images():
    result = _read_pdf(make_pdf(["Page one", "Page two"]), filename="prose.pdf")
    assert len(result) == 1
    assert isinstance(result[0], str)
    assert "No text layer" not in result[0]


def test_200_page_scanned_pdf_returns_at_most_3_images():
    pdf = make_pdf([""] * 200)
    text, labels, images = _split_result(_read_pdf(pdf, filename="bigscan.pdf"))
    assert len(images) == 3
    assert labels == ["--- Page 1 ---", "--- Page 2 ---", "--- Page 3 ---"]
    assert "1-3" in text
    assert 'pages="4-200"' in text
    assert "as_images=true" in text
    assert sum(len(img.data) for img in images) <= files.PAGE_IMAGES_TOTAL_BYTES


def test_offset_positive_skips_auto_images():
    result = _read_pdf(make_pdf(["", ""]), filename="scan_offset.pdf", offset=10)
    assert len(result) == 1
    assert isinstance(result[0], str)
    assert "No text layer" in result[0]
    assert "as_images=true" in result[0]


def test_render_failure_falls_back_to_note_without_error():
    pdf = make_pdf(["", ""])
    with patch.object(files, "_pdf_page_images", side_effect=RuntimeError("render failed")):
        result = _read_pdf(pdf, filename="failrender.pdf")
    assert len(result) == 1
    assert isinstance(result[0], str)
    assert "No text layer" in result[0]
    assert "as_images=true" in result[0]
