"""Tests for PPTX MathType MTEF 5 parsing, OLE fallbacks, and picture alt text."""

import io
import struct
from unittest.mock import Mock, patch
import zipfile

from PIL import Image as PILImage
from pptx import Presentation
from pptx.util import Inches
import pytest

from moodle_mcp import files

MOODLE_URL = "https://moodle.example/webservice/rest/server.php"
TOKEN = "private-token"

FREESECT = 0xFFFFFFFF
ENDOFCHAIN = 0xFFFFFFFE
FATSECT = 0xFFFFFFFD
NOSTREAM = 0xFFFFFFFF

# Spec test vector: parses to \frac{x}{y}
FRAC_XY_BODY = bytes([
    5, 1, 0, 6, 0, 68, 0, 0,
    10,
    1, 0,
    3, 0, 11, 0, 0,
    1, 0, 2, 0, 131, 120, 0, 0,
    1, 0, 2, 0, 131, 121, 0, 0,
    0, 0, 0,
])


def _dir_entry(name: str, obj_type: int, start_sector: int, size: int, child: int = NOSTREAM) -> bytes:
    if obj_type == 0:
        entry = bytearray(128)
        struct.pack_into("<III", entry, 68, NOSTREAM, NOSTREAM, NOSTREAM)
        return bytes(entry)
    encoded = (name + "\x00").encode("utf-16-le")
    entry = bytearray(128)
    entry[:len(encoded)] = encoded
    struct.pack_into("<HBBIII", entry, 64, len(encoded), obj_type, 1, NOSTREAM, NOSTREAM, child)
    struct.pack_into("<IQ", entry, 116, start_sector, size)
    return bytes(entry)


def make_cfb(stream_name: str, payload: bytes) -> bytes:
    """Build a minimal valid MS-CFB v3 compound file containing a single root-level stream."""
    use_mini = len(payload) < 4096
    fat = [FREESECT] * 128
    fat[0] = FATSECT
    fat[1] = ENDOFCHAIN

    if use_mini:
        fat[2] = ENDOFCHAIN
        num_mini = (len(payload) + 63) // 64
        mini_bytes = payload + b"\x00" * (num_mini * 64 - len(payload))
        num_container = (len(mini_bytes) + 511) // 512
        for i in range(num_container):
            fat[3 + i] = (3 + i + 1) if i + 1 < num_container else ENDOFCHAIN
        minifat = [FREESECT] * 128
        for i in range(num_mini):
            minifat[i] = (i + 1) if i + 1 < num_mini else ENDOFCHAIN

        root_start = 3 if num_container > 0 else ENDOFCHAIN
        stream_start = 0 if len(payload) > 0 else ENDOFCHAIN
        first_minifat, num_minifat = 2, 1
        data_sectors = struct.pack("<128I", *minifat) + mini_bytes.ljust(num_container * 512, b"\x00")
    else:
        num_sectors = (len(payload) + 511) // 512
        for i in range(num_sectors):
            fat[2 + i] = (2 + i + 1) if i + 1 < num_sectors else ENDOFCHAIN
        root_start, mini_bytes = ENDOFCHAIN, b""
        stream_start = 2
        first_minifat, num_minifat = ENDOFCHAIN, 0
        data_sectors = payload.ljust(num_sectors * 512, b"\x00")

    header = bytearray(512)
    header[0:8] = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
    struct.pack_into("<HHHHH", header, 24, 0x003E, 0x0003, 0xFFFE, 9, 6)
    struct.pack_into(
        "<IIIIIIII",
        header,
        40,
        0,              # num directory sectors (0 for v3)
        1,              # num FAT sectors
        1,              # first directory sector
        0,              # transaction signature
        4096,           # mini stream cutoff
        first_minifat,
        num_minifat,
        ENDOFCHAIN,     # first DIFAT sector
    )
    struct.pack_into("<I", header, 72, 0)  # num DIFAT sectors
    difat = [0] + [FREESECT] * 108
    struct.pack_into("<109I", header, 76, *difat)

    fat_sector = struct.pack("<128I", *fat)
    dir_sector = (
        _dir_entry("Root Entry", 5, root_start, len(mini_bytes), child=1)
        + _dir_entry(stream_name, 2, stream_start, len(payload))
        + _dir_entry("", 0, 0, 0)
        + _dir_entry("", 0, 0, 0)
    )
    return bytes(header) + fat_sector + dir_sector + data_sectors


def make_equation_native(body: bytes, header_len: int = 28, declared_size: int | None = None) -> bytes:
    header = bytearray(28)
    header[0] = header_len
    struct.pack_into("<I", header, 8, len(body) if declared_size is None else declared_size)
    return bytes(header) + body


def _char_slot(ch: str) -> list[int]:
    code = ord(ch)
    return [1, 0, 2, 0, 131, code & 0xFF, (code >> 8) & 0xFF, 0]


def _template_mtef(selector: int, slots: list[str]) -> bytes:
    body = [5, 1, 0, 6, 0, 68, 0, 0, 1, 0, 3, 0, selector, 0, 0]
    for s in slots:
        body.extend(_char_slot(s))
    body.extend([0, 0, 0])
    return bytes(body)


def _make_png() -> bytes:
    buf = io.BytesIO()
    PILImage.new("RGB", (16, 16), (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _inject_slide_xml(pptx_bytes: bytes, shape_xml: str, embeddings: dict[str, bytes] | None = None) -> bytes:
    """Add XML fragments into slide1's spTree and attach optional embedded OLE binaries."""
    embeddings = embeddings or {}
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(pptx_bytes), "r") as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            raw = src.read(item.filename)
            if item.filename == "[Content_Types].xml" and embeddings:
                text = raw.decode("utf-8")
                if 'Extension="bin"' not in text:
                    text = text.replace(
                        "</Types>",
                        '<Default Extension="bin" ContentType="application/vnd.openxmlformats-officedocument.oleObject"/></Types>',
                    )
                raw = text.encode("utf-8")
            elif item.filename == "ppt/slides/_rels/slide1.xml.rels" and embeddings:
                text = raw.decode("utf-8")
                rels = "".join(
                    f'<Relationship Id="{rid}" '
                    f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject" '
                    f'Target="../embeddings/{rid}.bin"/>'
                    for rid in embeddings
                )
                text = text.replace("</Relationships>", rels + "</Relationships>")
                raw = text.encode("utf-8")
            elif item.filename == "ppt/slides/slide1.xml":
                text = raw.decode("utf-8")
                text = text.replace("</p:spTree>", shape_xml + "</p:spTree>")
                raw = text.encode("utf-8")
            dst.writestr(item, raw)
        for rid, blob in embeddings.items():
            dst.writestr(f"ppt/embeddings/{rid}.bin", blob)
    return out.getvalue()


def _read_pptx_via_tool(pptx_bytes: bytes) -> str:
    sections = [{
        "name": "Week 1",
        "modules": [{
            "id": 7,
            "name": "Slides",
            "contents": [{
                "type": "file",
                "filename": "math.pptx",
                "filepath": "/",
                "filesize": len(pptx_bytes),
                "mimetype": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                "timemodified": 1700000000,
                "fileurl": "https://moodle.example/webservice/pluginfile.php/42/math.pptx",
            }],
        }],
    }]
    rsp = Mock(status_code=200, headers={"Content-Type": "application/octet-stream"})
    rsp.iter_content.return_value = [pptx_bytes]
    rsp.__enter__ = Mock(return_value=rsp)
    rsp.__exit__ = Mock(return_value=False)

    with (
        patch.object(files, "MOODLE_URL", MOODLE_URL),
        patch.object(files, "get_token", lambda: TOKEN),
        patch.object(files, "get_moodle_api_data", return_value=sections),
        patch.object(files.requests, "post", return_value=rsp),
    ):
        [text] = files.read_course_file(42, 7)
        return text


# --------------------------------------------------------------------------- MTEF 5 parser tests


def test_parse_mathtype_spec_vector():
    ole = make_cfb("Equation Native", make_equation_native(FRAC_XY_BODY))
    assert files._parse_mathtype(ole) == r"\frac{x}{y}"


@pytest.mark.parametrize(
    "selector,slots,expected",
    [
        (10, ["x"], r"\sqrt{x}"),
        (10, ["x", "3"], r"\sqrt[3]{x}"),
        (27, ["i"], "_{i}"),
        (28, ["2"], "^{2}"),
        (29, ["a", "b"], "_{a}^{b}"),
    ],
)
def test_parse_mathtype_templates(selector, slots, expected):
    ole = make_cfb("Equation Native", make_equation_native(_template_mtef(selector, slots)))
    assert files._parse_mathtype(ole) == expected


def test_parse_mathtype_garbage_returns_none():
    assert files._parse_mathtype(None) is None
    assert files._parse_mathtype(b"") is None
    assert files._parse_mathtype(b"not an ole file") is None
    assert files._parse_mathtype(b"\xD0\xCF" + b"\x00" * 100) is None
    assert files._parse_mathtype(b"\xD0\xCF" + b"\x00" * (1024 * 1024)) is None  # > 1 MiB
    assert files._parse_mathtype(make_cfb("Other Stream", b"hello")) is None


def test_parse_mathtype_truncated_and_bad_headers_return_none():
    # Truncated MTEF body
    trunc = make_cfb("Equation Native", make_equation_native(FRAC_XY_BODY[:15]))
    assert files._parse_mathtype(trunc) is None

    # Declared size exceeds stream length
    oversized = make_cfb("Equation Native", make_equation_native(FRAC_XY_BODY, declared_size=len(FRAC_XY_BODY) + 10))
    assert files._parse_mathtype(oversized) is None

    # Wrong header length byte
    bad_hdr = make_cfb("Equation Native", make_equation_native(FRAC_XY_BODY, header_len=20))
    assert files._parse_mathtype(bad_hdr) is None

    # Wrong MTEF version (3 instead of 5)
    bad_ver = make_cfb("Equation Native", make_equation_native(bytes([3]) + FRAC_XY_BODY[1:]))
    assert files._parse_mathtype(bad_ver) is None

    # Stream shorter than 29 bytes
    short = make_cfb("Equation Native", b"\x1c" + b"\x00" * 20)
    assert files._parse_mathtype(short) is None


def test_parse_mathtype_depth_bomb_returns_none():
    # Nest 45 LINE records (exceeds depth limit 40)
    body = bytes([5, 1, 0, 6, 0, 68, 0, 0] + [1, 0] * 45 + [0] * 46)
    ole = make_cfb("Equation Native", make_equation_native(body))
    assert files._parse_mathtype(ole) is None


def test_parse_mathtype_unknown_record_and_symbol_return_none():
    unknown_rec = bytes([5, 1, 0, 6, 0, 68, 0, 0, 99, 0, 0])
    assert files._parse_mathtype(make_cfb("Equation Native", make_equation_native(unknown_rec))) is None

    # Control char (code 10 < 32)
    bad_sym = bytes([5, 1, 0, 6, 0, 68, 0, 0, 1, 0, 2, 0, 131, 10, 0, 0, 0])
    assert files._parse_mathtype(make_cfb("Equation Native", make_equation_native(bad_sym))) is None


# --------------------------------------------------------------------------- PPTX slide integration tests


def test_pptx_mathtype_ole_and_alternate_content_no_duplicates():
    pres = Presentation()
    slide = pres.slides.add_slide(pres.slide_layouts[5])
    slide.shapes.title.text = "Calculus"
    buf = io.BytesIO()
    pres.save(buf)

    ole = make_cfb("Equation Native", make_equation_native(FRAC_XY_BODY))
    gf_xml = """
    <p:graphicFrame xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                    xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
                    xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
                    xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">
      <p:nvGraphicFramePr>
        <p:cNvPr id="10" name="Object 1" descr="x over y"/>
        <p:cNvGraphicFramePr/>
        <p:nvPr/>
      </p:nvGraphicFramePr>
      <p:xfrm/>
      <a:graphic>
        <a:graphicData uri="http://schemas.openxmlformats.org/presentationml/2006/ole">
          <mc:AlternateContent>
            <mc:Choice Requires="v">
              <p:oleObj name="MathType 6.0 Equation" r:id="rId90" progId="Equation.DSMT4"><p:embed/></p:oleObj>
            </mc:Choice>
            <mc:Fallback>
              <p:oleObj name="MathType 6.0 Equation" r:id="rId90" progId="Equation.DSMT4"><p:embed/></p:oleObj>
            </mc:Fallback>
          </mc:AlternateContent>
        </a:graphicData>
      </a:graphic>
    </p:graphicFrame>
    """
    pptx_bytes = _inject_slide_xml(buf.getvalue(), gf_xml, {"rId90": ole})
    text = _read_pptx_via_tool(pptx_bytes)

    assert "Calculus" in text
    assert text.count(r"$\frac{x}{y}$") == 1


def test_pptx_broken_equation_ole_falls_back_to_descr_and_unavailable():
    pres = Presentation()
    slide = pres.slides.add_slide(pres.slide_layouts[5])
    slide.shapes.title.text = "Equations"
    buf = io.BytesIO()
    pres.save(buf)

    broken_ole = b"\xD0\xCF" + b"\x00" * 64
    xml = """
    <p:graphicFrame xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                    xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
                    xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
      <p:nvGraphicFramePr>
        <p:cNvPr id="11" name="Object 1" descr="E = mc^2"/>
        <p:cNvGraphicFramePr/>
        <p:nvPr/>
      </p:nvGraphicFramePr>
      <p:xfrm/>
      <a:graphic>
        <a:graphicData uri="http://schemas.openxmlformats.org/presentationml/2006/ole">
          <p:oleObj name="MathType" r:id="rId91" progId="Equation.DSMT4"><p:embed/></p:oleObj>
        </a:graphicData>
      </a:graphic>
    </p:graphicFrame>
    <p:graphicFrame xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                    xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
                    xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
      <p:nvGraphicFramePr>
        <p:cNvPr id="12" name="Object 2" descr="MathType Equation 2"/>
        <p:cNvGraphicFramePr/>
        <p:nvPr/>
      </p:nvGraphicFramePr>
      <p:xfrm/>
      <a:graphic>
        <a:graphicData uri="http://schemas.openxmlformats.org/presentationml/2006/ole">
          <p:oleObj name="Equation" r:id="rId92" progId="Equation.3"><p:embed/></p:oleObj>
        </a:graphicData>
      </a:graphic>
    </p:graphicFrame>
    <p:graphicFrame xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                    xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
                    xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
      <p:nvGraphicFramePr>
        <p:cNvPr id="13" name="Worksheet" descr="Budget sheet"/>
        <p:cNvGraphicFramePr/>
        <p:nvPr/>
      </p:nvGraphicFramePr>
      <p:xfrm/>
      <a:graphic>
        <a:graphicData uri="http://schemas.openxmlformats.org/presentationml/2006/ole">
          <p:oleObj name="Worksheet" r:id="rId93" progId="Excel.Sheet.12"><p:embed/></p:oleObj>
        </a:graphicData>
      </a:graphic>
    </p:graphicFrame>
    """
    pptx_bytes = _inject_slide_xml(buf.getvalue(), xml, {"rId91": broken_ole, "rId92": broken_ole, "rId93": broken_ole})
    text = _read_pptx_via_tool(pptx_bytes)

    assert "E = mc^2" in text
    assert "[MathType equation unavailable on slide 1]" in text
    assert "Budget sheet" not in text


def test_pptx_picture_alt_text_appears():
    pres = Presentation()
    slide = pres.slides.add_slide(pres.slide_layouts[5])
    slide.shapes.title.text = "Diagrams"
    pic_with_alt = slide.shapes.add_picture(io.BytesIO(_make_png()), Inches(1), Inches(2))
    pic_with_alt._element.xpath('.//*[local-name()="cNvPr"]')[0].set("descr", "Binary search tree")
    slide.shapes.add_picture(io.BytesIO(_make_png()), Inches(3), Inches(2))  # no descr
    buf = io.BytesIO()
    pres.save(buf)

    text = _read_pptx_via_tool(buf.getvalue())
    assert "[Image] Binary search tree" in text
    assert text.count("[Image]") == 1


def test_pptx_sp_tree_alternate_content_prefers_choice_over_fallback():
    pres = Presentation()
    slide = pres.slides.add_slide(pres.slide_layouts[5])
    slide.shapes.title.text = "AltContent"
    buf = io.BytesIO()
    pres.save(buf)

    ole = make_cfb("Equation Native", make_equation_native(FRAC_XY_BODY))
    xml = """
    <mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
                         xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                         xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
                         xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
      <mc:Choice Requires="p14">
        <p:graphicFrame>
          <p:nvGraphicFramePr><p:cNvPr id="20" name="Obj"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>
          <p:xfrm/>
          <a:graphic>
            <a:graphicData uri="http://schemas.openxmlformats.org/presentationml/2006/ole">
              <p:oleObj r:id="rId95" progId="Equation.DSMT4"><p:embed/></p:oleObj>
            </a:graphicData>
          </a:graphic>
        </p:graphicFrame>
      </mc:Choice>
      <mc:Fallback>
        <p:pic>
          <p:nvPicPr><p:cNvPr id="21" name="Pic" descr="Should not appear"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr>
        </p:pic>
      </mc:Fallback>
    </mc:AlternateContent>
    <mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
                         xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
      <mc:Choice Requires="p14"/>
      <mc:Fallback>
        <p:pic>
          <p:nvPicPr><p:cNvPr id="22" name="Pic" descr="Fallback diagram"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr>
        </p:pic>
      </mc:Fallback>
    </mc:AlternateContent>
    """
    pptx_bytes = _inject_slide_xml(buf.getvalue(), xml, {"rId95": ole})
    text = _read_pptx_via_tool(pptx_bytes)

    assert r"$\frac{x}{y}$" in text
    assert "Should not appear" not in text
    assert "[Image] Fallback diagram" in text
