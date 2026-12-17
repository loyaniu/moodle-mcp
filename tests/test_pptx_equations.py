"""PPTX equations end to end: slides built with python-pptx, the equation in a real OLE file."""
import io
import struct

import olefile
from pptx import Presentation
from pptx.util import Inches

from moodle_mcp import files

END, FREE, FATSECT = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD


def cfb(stream_name: str, payload: bytes) -> bytes:
    """Minimal CFB v3 file with one stream (padded to 4096 bytes so no mini stream is needed)."""
    payload = payload.ljust(4096, b"\0")
    nsec = len(payload) // 512
    header = bytearray(512)
    header[0:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    struct.pack_into("<HHHHH", header, 24, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into("<IIIIIIIII", header, 40, 0, 1, 1, 0, 4096, END, 0, END, 0)
    struct.pack_into("<I", header, 76, 0)
    for i in range(1, 109):
        struct.pack_into("<I", header, 76 + 4 * i, FREE)
    fat = [FATSECT, END] + [3 + i for i in range(nsec - 1)] + [END]
    fat += [FREE] * (128 - len(fat))
    fat_bytes = struct.pack("<128I", *fat)

    def entry(name, kind, child, start, size):
        e = bytearray(128)
        if name:
            raw = (name + "\0").encode("utf-16-le")
            e[0:len(raw)] = raw
            struct.pack_into("<H", e, 64, len(raw))
        e[66] = kind
        e[67] = 1
        struct.pack_into("<III", e, 68, FREE, FREE, child)
        struct.pack_into("<II", e, 116, start, size)
        return bytes(e)

    directory = (entry("Root Entry", 5, 1, END, 0) + entry(stream_name, 2, FREE, 2, 4096)
                 + entry("", 0, FREE, FREE, 0) + entry("", 0, FREE, FREE, 0))
    return bytes(header) + fat_bytes + directory + payload


def mtef_native(body: list[int]) -> bytes:
    native = bytearray(28 + len(body))
    native[0] = 28
    struct.pack_into("<I", native, 8, len(body))
    native[28:] = bytes(body)
    return bytes(native)


FRAC_XY = [5, 1, 0, 6, 0, 68, 0, 0, 10, 1, 0, 3, 0, 11, 0, 0,
           1, 0, 2, 0, 131, 120, 0, 0, 1, 0, 2, 0, 131, 121, 0, 0, 0, 0, 0]


def pptx_with(ole: bytes, prog_id="Equation.DSMT4") -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1))
    box.text_frame.text = "Before"
    slide.shapes.add_ole_object(io.BytesIO(ole), prog_id, Inches(1), Inches(2), Inches(2), Inches(1))
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def test_cfb_helper_is_valid():
    ole = olefile.OleFileIO(io.BytesIO(cfb("Equation Native", mtef_native(FRAC_XY))))
    assert ole.exists("Equation Native")


def test_mathtype_fraction_end_to_end():
    data = pptx_with(cfb("Equation Native", mtef_native(FRAC_XY)))
    text = files._read_pptx(data, None, 60000)[0]
    assert "Before" in text
    assert "$\\frac{x}{y}$" in text, text
    assert text.index("Before") < text.index("\\frac")


def test_bad_equation_never_raises():
    for bad in [mtef_native([5, 1, 0, 6, 0, 68, 0, 0, 10, 1, 0, 99, 0, 0]),  # unknown record
                mtef_native(FRAC_XY[:20]),                                  # truncated
                mtef_native([5, 1, 0, 6, 0, 68, 0, 0, 10] + [1, 0] * 60 + [0] * 60),  # depth bomb
                b"\0" * 64]:
        payload = cfb("Equation Native", bad) if bad[:1] == b"\x1c" else bad
        text = files._read_pptx(pptx_with(payload), None, 60000)[0]
        assert "Before" in text
        assert "unavailable" in text or "$" not in text, text


def test_non_equation_ole_is_silent():
    data = pptx_with(cfb("Other", b"hello"), prog_id="Excel.Sheet.12")
    text = files._read_pptx(data, None, 60000)[0]
    assert "unavailable" not in text and "Before" in text


def test_reference_slide_math_alternate_content_and_fallback_in_order():
    """One slide with Office Math inside mc:Choice (its mc:Fallback picture is not repeated),
    a MathType object, and a MathType object whose file is missing but has alt text."""
    from lxml import etree

    prs = Presentation(io.BytesIO(pptx_with(cfb("Equation Native", mtef_native(FRAC_XY)))))
    slide = prs.slides[0]
    tree = slide.shapes._spTree
    tree.remove(slide.shapes[0]._element)  # the "Before" text box
    ns = ('xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
          'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
          'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
          'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
    alternate = etree.fromstring(f"""<mc:AlternateContent {ns}>
      <mc:Choice Requires="a14"><p:sp><p:nvSpPr><p:cNvPr id="90" name="T"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>
        <p:spPr/><p:txBody><a:bodyPr/><a:p><a:r><a:t>IF </a:t></a:r><m:oMath><m:r><m:t>x</m:t></m:r></m:oMath></a:p></p:txBody></p:sp></mc:Choice>
      <mc:Fallback><p:pic><p:nvPicPr><p:cNvPr id="91" name="P" descr="duplicate"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr>
        <p:blipFill/><p:spPr/></p:pic></mc:Fallback></mc:AlternateContent>""")
    missing = etree.fromstring(f"""<p:graphicFrame {ns}><p:nvGraphicFramePr><p:cNvPr id="92" name="E" descr="y=2"/>
      <p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm/><a:graphic><a:graphicData uri="x">
      <p:oleObj progId="MathType" r:id="rIdMissing"/></a:graphicData></a:graphic></p:graphicFrame>""")
    frame = slide.shapes[0]._element  # the OLE frame python-pptx made
    frame.addprevious(alternate)
    tree.append(missing)
    out = io.BytesIO()
    prs.save(out)

    text = files._read_pptx(out.getvalue(), None, 60000)[0]
    assert text == "--- Slide 1 ---\nIF x\n$\\frac{x}{y}$\ny=2\n", text


def test_office_math_in_a_text_box():
    from lxml import etree

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1))
    box.text_frame.text = "Area: "
    m = "http://schemas.openxmlformats.org/officeDocument/2006/math"
    paragraph = box.text_frame.paragraphs[0]._p
    paragraph.append(etree.fromstring(
        f'<m:oMath xmlns:m="{m}"><m:f><m:num><m:r><m:t>1</m:t></m:r></m:num>'
        f'<m:den><m:r><m:t>2</m:t></m:r></m:den></m:f></m:oMath>'))
    out = io.BytesIO()
    prs.save(out)
    text = files._read_pptx(out.getvalue(), None, 60000)[0]
    assert "Area: 1/2" in text, text
