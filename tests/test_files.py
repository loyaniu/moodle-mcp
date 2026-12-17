import io
import unittest
from unittest.mock import Mock, patch

from docx import Document
from mcp.server.mcpserver import Image
from PIL import Image as PILImage
from pptx import Presentation
from pptx.util import Inches
import requests

from moodle_mcp import files

MOODLE_URL = "https://moodle.example/webservice/rest/server.php"
TOKEN = "private-token"


def make_pdf(page_texts: list[str]) -> bytes:
    """A minimal valid PDF with one line of Helvetica text per page."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>"]
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(page_texts)))
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(page_texts)} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, text in enumerate(page_texts):
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>".encode())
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


def make_docx() -> bytes:
    document = Document()
    document.add_heading("Homework 3", level=1)
    document.add_paragraph("Implement a red-black tree.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Item", "Points"
    table.cell(1, 0).text, table.cell(1, 1).text = "Insert", "40"
    document.add_heading("Submission", level=2)
    document.add_paragraph("Upload a zip file.")
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def make_pptx() -> bytes:
    presentation = Presentation()
    first = presentation.slides.add_slide(presentation.slide_layouts[1])
    first.shapes.title.text = "Week 1: Sorting"
    first.placeholders[1].text = "Merge sort is O(n log n)"
    first.notes_slide.notes_text_frame.text = "Mention stability"
    second = presentation.slides.add_slide(presentation.slide_layouts[5])
    second.shapes.title.text = "Comparison"
    table = second.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(4), Inches(1)).table
    table.cell(0, 0).text, table.cell(0, 1).text = "Algorithm", "Worst case"
    table.cell(1, 0).text, table.cell(1, 1).text = "Quick sort", "O(n^2)"
    group = second.shapes.add_group_shape()
    group.shapes.add_textbox(Inches(1), Inches(4), Inches(3), Inches(1)).text_frame.text = "Grouped note"
    output = io.BytesIO()
    presentation.save(output)
    return output.getvalue()


def make_png(size=(40, 30)) -> bytes:
    output = io.BytesIO()
    PILImage.new("RGB", size, (200, 30, 30)).save(output, format="PNG")
    return output.getvalue()


def response(body: bytes, content_type="application/octet-stream", status=200):
    rsp = Mock(status_code=status, headers={"Content-Type": content_type})
    rsp.iter_content.return_value = [body[:5], body[5:]]
    rsp.__enter__ = Mock(return_value=rsp)
    rsp.__exit__ = Mock(return_value=False)
    return rsp


class FileToolTests(unittest.TestCase):
    def setUp(self):
        for name, value in [("MOODLE_URL", MOODLE_URL), ("get_token", lambda: TOKEN)]:
            patcher = patch.object(files, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def contents(self, filename, data=b"x", mimetype="", fileurl=None, filesize=None):
        return [{"name": "Week 1", "modules": [{
            "id": 7, "name": "Lecture", "contents": [{
                "type": "file", "filename": filename, "filepath": "/",
                "filesize": len(data) if filesize is None else filesize,
                "mimetype": mimetype, "timemodified": 1700000000,
                "fileurl": fileurl or f"https://moodle.example/webservice/pluginfile.php/42/{filename}",
            }]}]}]

    def read(self, filename, data, mimetype="", rsp=None, **kwargs):
        with patch.object(files, "get_moodle_api_data", return_value=self.contents(filename, data, mimetype)):
            with patch.object(files.requests, "post", return_value=rsp or response(data)) as post:
                result = files.read_course_file(42, 7, **kwargs)
                self.assertFalse(post.call_args.kwargs["allow_redirects"])
                self.assertEqual(post.call_args.kwargs["data"], {"token": TOKEN})
                self.assertNotIn(TOKEN, post.call_args.args[0])
                return result

    def test_list_marks_readable_files_and_hides_urls(self):
        sections = self.contents("slides.pdf", mimetype="application/pdf")
        sections[0]["modules"].append({"id": 8, "name": "Archive", "contents": [
            {"type": "file", "filename": "code.zip", "fileurl": "https://moodle.example/webservice/pluginfile.php/1/code.zip"}]})
        sections[0]["modules"].append({"id": 9, "name": "Link", "contents": [{"type": "url", "fileurl": "https://x"}]})
        with patch.object(files, "get_moodle_api_data", return_value=sections):
            listed = files.list_course_files(42)
        self.assertEqual([(f["filename"], f["readable"]) for f in listed],
                         [("slides.pdf", True), ("code.zip", False)])
        self.assertNotIn("pluginfile", str(listed))

    def test_pdf_page_selection_and_truncation(self):
        data = make_pdf(["Alpha " * 100, "Beta " * 100, "Gamma " * 100])
        [text] = self.read("notes.pdf", data, "application/pdf", pages="2-3")
        self.assertIn("Showing pages 2-3 of 3.", text)
        self.assertIn("Beta", text)
        self.assertNotIn("Alpha", text)

        [text] = self.read("notes.pdf", data, "application/pdf", max_chars=1000)
        self.assertIn("Showing page 1 of 3.", text)
        self.assertIn('call again with pages="2-"', text)
        self.assertNotIn("Beta", text)
        self.assertNotIn(TOKEN, text)

    def test_scanned_pdf_says_there_is_no_text(self):
        text, *pages = self.read("scan.pdf", make_pdf(["", ""]), "application/pdf")
        self.assertIn("No text layer", text)
        # Pages without text come back as images too, so no second call is needed.
        self.assertEqual(sum(isinstance(part, Image) for part in pages), 2)

    def test_docx_keeps_headings_and_tables_in_order(self):
        [text] = self.read("hw3.docx", make_docx())
        body = text.split("\n\n", 1)[1]
        self.assertEqual(body.splitlines(), ["# Homework 3", "Implement a red-black tree.",
                                             "Item | Points", "Insert | 40", "## Submission",
                                             "Upload a zip file."])

    def test_pptx_reads_slides_tables_groups_and_notes(self):
        [text] = self.read("week1.pptx", make_pptx())
        for expected in ["--- Slide 1 ---", "Merge sort is O(n log n)", "[Speaker notes]\nMention stability",
                         "--- Slide 2 ---", "Quick sort | O(n^2)", "Grouped note", "Showing slides 1-2 of 2."]:
            self.assertIn(expected, text)
        [text] = self.read("week1.pptx", make_pptx(), pages="2")
        self.assertNotIn("Merge sort", text)

    def test_big5_text_and_offset_paging(self):
        data = ("作業說明：請實作紅黑樹。\n" * 200).encode("cp950")
        [text] = self.read("readme.txt", data, "text/plain", max_chars=1000)
        self.assertIn("作業說明", text)
        self.assertIn("Truncated; call again with offset=1000", text)
        [text] = self.read("readme.txt", data, "text/plain", offset=1000, max_chars=1000)
        self.assertIn("Characters 1000-2000 of 2600.", text)

    def test_images_are_returned_as_images(self):
        small = make_png()
        header, image = self.read("diagram.png", small, "image/png")
        self.assertIsInstance(image, Image)
        self.assertEqual(image.to_image_content().mime_type, "image/png")
        self.assertIn("diagram.png", header)

        _, image = self.read("photo.png", make_png((4000, 3000)), "image/png")
        shrunk = PILImage.open(io.BytesIO(image.data))
        self.assertLessEqual(max(shrunk.size), files.IMAGE_MAX_EDGE)
        self.assertLessEqual(len(image.data), files.IMAGE_MAX_BYTES)
        self.assertEqual(image.to_image_content().mime_type, "image/png")

        noisy = PILImage.effect_noise((3000, 3000), 120).convert("RGB")
        output = io.BytesIO()
        noisy.save(output, format="PNG")
        _, image = self.read("noise.png", output.getvalue(), "image/png")
        self.assertEqual(image.to_image_content().mime_type, "image/jpeg")
        self.assertLessEqual(len(image.data), files.IMAGE_MAX_BYTES)

    def test_rejects_bad_responses(self):
        data = make_pdf(["Alpha"])
        cases = [response(data, status=302), response(b"<html>login</html>" + b" " * (len(data) - 18), "text/html"),
                 response(b'{"errorcode":"nopermission"}'.ljust(len(data)), "application/json"),
                 response(data[:-10])]
        for rsp in cases:
            with self.subTest(rsp=rsp):
                with self.assertRaises(files.FileReadError):
                    self.read("notes.pdf", data, "application/pdf", rsp=rsp)

    def test_network_errors_do_not_leak_the_token(self):
        error = requests.ConnectionError(f"failed https://moodle.example/...?token={TOKEN}")
        with patch.object(files, "get_moodle_api_data", return_value=self.contents("a.pdf")):
            with patch.object(files.requests, "post", side_effect=error):
                with self.assertRaises(files.FileReadError) as caught:
                    files.read_course_file(42, 7)
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)

    def test_refuses_files_on_other_hosts_oversized_and_unsupported(self):
        foreign = self.contents("a.pdf", fileurl="https://evil.example/webservice/pluginfile.php/1/a.pdf")
        huge = self.contents("big.pdf", filesize=files.MAX_FILE_BYTES + 1)
        for sections in [foreign, huge, self.contents("code.zip")]:
            with self.subTest(sections=sections):
                with patch.object(files, "get_moodle_api_data", return_value=sections):
                    with patch.object(files.requests, "post") as post:
                        with self.assertRaises(files.FileReadError):
                            files.read_course_file(42, 7)
                        post.assert_not_called()

    def test_page_ranges(self):
        self.assertEqual(files._parse_pages("1,4,7-", 8), [0, 3, 6, 7])
        self.assertEqual(files._parse_pages(" 2 - 3 ", 5), [1, 2])
        self.assertEqual(files._parse_pages(None, 3), [0, 1, 2])
        for bad in ["a", "0", "3-1", "9"]:
            with self.subTest(bad=bad):
                with self.assertRaises(files.FileReadError):
                    files._parse_pages(bad, 3)
        self.assertEqual(files._ranges([0, 1, 2, 5]), "1-3, 6")

    def page_images(self, result):
        images = [part for part in result if isinstance(part, Image)]
        labels = [part for part in result[1:] if isinstance(part, str)]
        return result[0], labels, images

    def test_pdf_pages_as_images(self):
        data = make_pdf([f"Page {n} " * 20 for n in range(1, 4)])
        header, labels, images = self.page_images(
            self.read("notes.pdf", data, "application/pdf", as_images=True))
        self.assertIn("Showing pages 1-3 of 3 as images.", header)
        self.assertEqual(labels, ["--- Page 1 ---", "--- Page 2 ---", "--- Page 3 ---"])
        for image in images:
            self.assertEqual(image.to_image_content().mime_type, "image/jpeg")
            picture = PILImage.open(io.BytesIO(image.data))
            self.assertEqual(max(picture.size), files.IMAGE_MAX_EDGE)
            self.assertLess(picture.convert("L").getextrema()[0], 128)  # the text was drawn

    def test_page_images_stop_after_five_and_say_how_to_continue(self):
        data = make_pdf([f"P{n}" for n in range(1, 9)])
        header, labels, images = self.page_images(
            self.read("notes.pdf", data, "application/pdf", as_images=True, pages="2-"))
        self.assertEqual(len(images), 5)
        self.assertIn("Showing pages 2-6 of 8 as images.", header)
        self.assertIn('pages="7-"', header)

    def test_heavy_pages_are_compressed_and_capped(self):
        frames = [PILImage.effect_noise((1600, 1200), 100).convert("RGB") for _ in range(6)]
        output = io.BytesIO()
        frames[0].save(output, format="PDF", save_all=True, append_images=frames[1:])
        header, _, images = self.page_images(
            self.read("scan.pdf", output.getvalue(), "application/pdf", as_images=True))
        sizes = [len(image.data) for image in images]
        self.assertTrue(all(size <= files.PAGE_IMAGE_MAX_BYTES for size in sizes))
        self.assertLessEqual(sum(sizes), files.PAGE_IMAGES_TOTAL_BYTES)
        self.assertIn("as images.", header)
        if len(images) < 5:
            self.assertIn(f'pages="{len(images) + 1}-"', header)

    def test_as_images_needs_a_pdf_or_an_image(self):
        with self.assertRaises(files.FileReadError):
            self.read_without_fetch("hw3.docx", as_images=True)
        header, image = self.read("diagram.png", make_png(), "image/png", as_images=True)
        self.assertIsInstance(image, Image)

    def test_scanned_pdf_note_points_to_images(self):
        text, *_ = self.read("scan.pdf", make_pdf(["", ""]), "application/pdf")
        self.assertIn("as_images=true", text)

    def test_broken_pdf_as_images_is_a_readable_error(self):
        with self.assertRaises(files.FileReadError):
            self.read("broken.pdf", b"%PDF-1.4 nope", "application/pdf", as_images=True)

    def read_without_fetch(self, filename, **kwargs):
        with patch.object(files, "get_moodle_api_data", return_value=self.contents(filename)):
            with patch.object(files.requests, "post") as post:
                try:
                    return files.read_course_file(42, 7, **kwargs)
                finally:
                    post.assert_not_called()

    def test_malformed_files_give_a_readable_error(self):
        with self.assertRaises(files.FileReadError) as caught:
            self.read("broken.pdf", b"%PDF-1.4 not really a pdf", "application/pdf")
        self.assertIn("broken.pdf", str(caught.exception))


if __name__ == "__main__":
    unittest.main()


# A Word equation, ∫_0^1 x^2 dx = 1/3, as Word stores it (Office Math XML).
EQUATION = """<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
  <m:nary><m:naryPr><m:chr m:val="∫"/></m:naryPr>
    <m:sub><m:r><m:t>0</m:t></m:r></m:sub><m:sup><m:r><m:t>1</m:t></m:r></m:sup>
    <m:e><m:sSup><m:e><m:r><m:t>x</m:t></m:r></m:e><m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup>
      <m:r><m:t>dx</m:t></m:r></m:e></m:nary>
  <m:r><m:t>=</m:t></m:r>
  <m:f><m:num><m:r><m:t>1</m:t></m:r></m:num><m:den><m:r><m:t>3</m:t></m:r></m:den></m:f>
</m:oMath>"""


def make_docx_with_equation() -> bytes:
    from docx.oxml import parse_xml

    document = Document()
    paragraph = document.add_paragraph("Show that ")
    paragraph._p.append(parse_xml(EQUATION))
    paragraph.add_run(" holds.")
    table = document.add_table(rows=1, cols=1)
    table.cell(0, 0).paragraphs[0]._p.append(parse_xml(EQUATION.replace("<m:t>3</m:t>", "<m:t>4</m:t>")))
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def make_xlsx() -> bytes:
    from datetime import datetime
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "成績"
    sheet.append(["學號", "HW1", "HW2", "總分"])
    sheet.append(["B11300001", 3.0, 3.5, "=B2+C2"])
    sheet.append(["B11300002", 4, None, None])
    other = workbook.create_sheet("Schedule")
    other.append(["Exam", datetime(2026, 12, 21, 13, 20)])
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


class MoreFileTypeTests(unittest.TestCase):
    setUp, contents, read = FileToolTests.setUp, FileToolTests.contents, FileToolTests.read

    def test_word_equations_are_kept(self):
        text = self.read("hw.docx", make_docx_with_equation())[0]
        self.assertIn("Show that ∫_0^1 x^2dx=1/3 holds.", text)
        self.assertIn("∫_0^1 x^2dx=1/4", text)

    def test_spreadsheets_are_read_sheet_by_sheet(self):
        text = self.read("grades.xlsx", make_xlsx())[0]
        self.assertIn("## Sheet: 成績\n學號 | HW1 | HW2 | 總分\nB11300001 | 3 | 3.5\n", text)
        self.assertIn("B11300002 | 4\n", text)
        self.assertIn("## Sheet: Schedule\nExam | 2026-12-21 13:20:00", text)

    def test_web_pages_are_read_as_text(self):
        page = (b"<html><head><title>Lab 3</title><style>p{color:red}</style><script>var x=1;</script></head>"
                b"<body><h1>Lab 3</h1><p>Use <b>&lt;stdio.h&gt;</b> only.</p></body></html>")
        text = self.read("lab3.html", page, mimetype="text/html")[0]
        self.assertIn("Use <stdio.h> only.", text)
        self.assertNotIn("color:red", text)
        self.assertNotIn("var x", text)
        self.assertNotIn("<b>", text)

    def test_subtitles_are_read_as_text(self):
        subtitles = "1\n00:00:01,000 --> 00:00:03,000\n今天我們講積分\n".encode("utf-8")
        text = self.read("lecture.srt", subtitles, mimetype="application/x-subrip")[0]
        self.assertIn("今天我們講積分", text)

    def test_one_page_is_called_a_page(self):
        text = self.read("one.pdf", make_pdf(["Only page"]), mimetype="application/pdf")[0]
        self.assertIn("Showing page 1 of 1.", text)
