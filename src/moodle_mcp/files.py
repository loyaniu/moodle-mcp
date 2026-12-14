"""List course files and read their contents, without writing anything to disk.

Remote MCP clients such as Claude connectors cannot receive files, so instead of
downloading, ``read_course_file`` fetches a file into memory and returns its text
(PDF, Word, PowerPoint, Excel, web pages, subtitles, plain text and source code)
or the image itself.
"""

import html
import io
from pathlib import PurePosixPath
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError
import requests
from typing_extensions import TypedDict

from .activities import html_to_text
from .moodle import APIFunction, MOODLE_URL, MoodleAPIError, get_moodle_api_data, get_token

MAX_FILE_BYTES = 25 * 1024 * 1024
# Cloudflare and other proxies cut requests off at about 100 seconds; leave room to parse.
FETCH_DEADLINE_SECONDS = 60
DEFAULT_MAX_CHARS = 60_000
# Claude.ai rejects tool results over about 150,000 characters.
MAX_CHARS_LIMIT = 140_000
IMAGE_MAX_EDGE = 1568
IMAGE_MAX_BYTES = 1024 * 1024
IMAGE_MAX_PIXELS = 50_000_000
# PDF pages rendered as images: Claude reads images up to 1568 px on the long edge best.
PAGE_IMAGE_MAX_PAGES = 5
PAGE_IMAGE_MAX_BYTES = 400 * 1024
PAGE_IMAGES_TOTAL_BYTES = 1_500_000

PDF_EXTENSIONS = {".pdf"}
WORD_EXTENSIONS = {".docx"}
SLIDE_EXTENSIONS = {".pptx"}
SHEET_EXTENSIONS = {".xlsx", ".xlsm"}
HTML_EXTENSIONS = {".html", ".htm", ".xhtml"}
SUBTITLE_EXTENSIONS = {".srt", ".vtt", ".sbv", ".ass", ".ssa", ".lrc"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".xml", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".conf", ".log", ".tex", ".bib", ".ipynb",
    ".py", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".java", ".kt", ".js", ".ts", ".jsx",
    ".tsx", ".go", ".rs", ".rb", ".php", ".cs", ".swift", ".m", ".r", ".lua", ".hs", ".ml",
    ".scala", ".sql", ".sh", ".bash", ".ps1", ".bat", ".asm", ".s", ".v", ".sv", ".vhd",
    ".vhdl", ".mk", ".cmake", ".gradle", ".dart", ".pl", ".jl", ".erl", ".ex", ".exs",
}
TEXT_NAMES = {"makefile", "dockerfile", "readme", "license"}
TEXT_ENCODINGS = ("utf-8-sig", "cp950", "big5hkscs", "gb18030")


class FileReadError(ToolError):
    """An expected failure; as a ToolError its message reaches the model."""


class CourseFile(TypedDict):
    moduleid: int
    module: str
    section: str
    filename: str
    filepath: str
    filesize: int
    mimetype: str
    timemodified: int
    readable: bool


def _metadata(moduleid: int, module: str, section: str, item: dict) -> dict:
    metadata = {"moduleid": moduleid, "module": html.unescape(module or ""),
                "section": html.unescape(section or ""), "filename": item["filename"],
                "filepath": item.get("filepath", "/"),
                "filesize": item.get("filesize", 0),
                "mimetype": item.get("mimetype", ""),
                "timemodified": item.get("timemodified", 0)}
    metadata["readable"] = _kind(metadata) is not None
    return metadata


def _files(courseid: int):
    """Every file of a course: those of its resources and folders, then those attached to assignments."""
    if courseid <= 0:
        raise FileReadError("courseid must be positive")
    sections = get_moodle_api_data(APIFunction.core_course_get_contents,
                                  params={"courseid": courseid})
    section_of: dict[int, str] = {}
    for section in sections:
        for module in section.get("modules", []):
            section_of[module.get("id")] = section.get("name", "")
            for item in module.get("contents") or []:
                if item.get("type") == "file" and item.get("fileurl"):
                    yield _metadata(module["id"], module["name"], section.get("name", ""), item), item["fileurl"]

    # An assignment's handout is often attached to the assignment rather than posted as a file.
    try:
        data = get_moodle_api_data(APIFunction.mod_assign_get_assignments, params={"courseids[0]": courseid})
    except MoodleAPIError:
        return
    if not isinstance(data, dict):
        return
    for course in data.get("courses") or []:
        for assign in course.get("assignments") or []:
            cmid = assign.get("cmid")
            for item in assign.get("introattachments") or []:
                if item.get("fileurl") and item.get("filename") and cmid in section_of:
                    yield _metadata(cmid, assign.get("name", ""), section_of[cmid], item), item["fileurl"]


def list_course_files(courseid: int) -> list[CourseFile]:
    return [metadata for metadata, _ in _files(courseid)]


def _kind(metadata: dict) -> str | None:
    """Which reader handles a file, or None when it cannot be read."""
    path = PurePosixPath(metadata["filename"].lower())
    suffix, mimetype = path.suffix, (metadata.get("mimetype") or "").lower()
    if suffix in PDF_EXTENSIONS or mimetype == "application/pdf":
        return "pdf"
    if suffix in WORD_EXTENSIONS:
        return "docx"
    if suffix in SLIDE_EXTENSIONS:
        return "pptx"
    if suffix in SHEET_EXTENSIONS:
        return "xlsx"
    if suffix in HTML_EXTENSIONS or mimetype in {"text/html", "application/xhtml+xml"}:
        return "html"
    if suffix in SUBTITLE_EXTENSIONS:
        return "text"
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    if suffix in TEXT_EXTENSIONS or path.stem in TEXT_NAMES or mimetype.startswith("text/"):
        return "text"
    return None


def _file_url(fileurl: str) -> str:
    """Check that a file URL is on this Moodle site, and drop any token from it."""
    base, target = urlsplit(MOODLE_URL), urlsplit(fileurl)
    prefix = base.path.split("/webservice/", 1)[0]
    endpoint = prefix + "/webservice/pluginfile.php"
    if (target.scheme, target.netloc) != (base.scheme, base.netloc) or not (
        target.path == endpoint or target.path.startswith(endpoint + "/")
    ):
        raise FileReadError("Only this Moodle site's webservice/pluginfile.php files are supported")
    query = [(k, v) for k, v in parse_qsl(target.query, keep_blank_values=True)
             if k.lower() not in {"token", "wstoken"}]
    return urlunsplit((target.scheme, target.netloc, target.path, urlencode(query), ""))


def _fetch(metadata: dict, fileurl: str) -> bytes:
    """Fetch a course file into memory with size, time and content checks."""
    if metadata["filesize"] and metadata["filesize"] > MAX_FILE_BYTES:
        raise FileReadError(f"File is larger than the {MAX_FILE_BYTES // (1024 * 1024)} MiB read limit")
    url = _file_url(fileurl)
    token = get_token()
    started = time.monotonic()
    try:
        # The token goes in the POST body, which Moodle reads like the query string, so it
        # stays out of URLs and logs. Redirects are not followed: they could resend it.
        with requests.post(url, data={"token": token}, stream=True, timeout=(15, 30),
                           allow_redirects=False) as response:
            if response.status_code != 200:
                raise FileReadError(f"Moodle file request returned HTTP {response.status_code}")
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
            if content_type == "text/html" and not metadata["filename"].lower().endswith((".html", ".htm")):
                raise FileReadError("Moodle returned an HTML page instead of the requested file")
            chunks, size = [], 0
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                size += len(chunk)
                if size > MAX_FILE_BYTES:
                    raise FileReadError(f"File is larger than the {MAX_FILE_BYTES // (1024 * 1024)} MiB read limit")
                if time.monotonic() - started > FETCH_DEADLINE_SECONDS:
                    raise FileReadError("Fetching the file from Moodle took too long")
                chunks.append(chunk)
    except requests.RequestException:
        # Request exceptions may contain token-bearing URLs.
        raise FileReadError("Fetching the file from Moodle failed due to a network error") from None
    data = b"".join(chunks)
    if content_type in {"application/json", "text/json"} and data.lstrip().startswith(b"{") \
            and (b'"errorcode"' in data[:2000] or b'"exception"' in data[:2000]):
        raise FileReadError("Moodle rejected the file request; check file access and service download permission")
    if not data:
        raise FileReadError("Moodle returned an empty file")
    if metadata["filesize"] and len(data) != metadata["filesize"]:
        raise FileReadError("Fetched size does not match Moodle file metadata")
    return data


def _parse_pages(pages: str | None, total: int) -> list[int]:
    """Turn "3", "2-5" or "1,4,7-9" into zero-based indexes within 1..total."""
    if not pages or not pages.strip():
        return list(range(total))
    selected: list[int] = []
    for part in pages.split(","):
        part = part.strip()
        match = re.fullmatch(r"(\d+)\s*(?:-\s*(\d+)?)?", part)
        if not match:
            raise FileReadError(f"Invalid page range {part!r}; use forms like 3, 2-5 or 1,4,7-9")
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else (total if "-" in part else start)
        if start < 1 or end < start:
            raise FileReadError(f"Invalid page range {part!r}")
        selected.extend(i - 1 for i in range(start, min(end, total) + 1) if i - 1 not in selected)
    if not selected:
        raise FileReadError(f"No pages in range {pages!r}; the file has {total} page(s)")
    return selected


def _collect_pages(label: str, texts, indexes: list[int], max_chars: int):
    """Join pages until max_chars is reached; return text, pages shown and the next page."""
    parts, used, shown = [], 0, []
    for position, index in enumerate(indexes):
        block = f"--- {label} {index + 1} ---\n{texts(index).strip()}\n"
        if used + len(block) > max_chars:
            if not shown:  # a single page longer than the limit: cut it
                parts.append(block[:max_chars])
                shown.append(index)
                position += 1
            next_page = indexes[position] + 1 if position < len(indexes) else None
            return "\n".join(parts), shown, next_page
        parts.append(block)
        used += len(block) + 1
        shown.append(index)
    return "\n".join(parts), shown, None


def _read_pdf(data: bytes, pages: str | None, max_chars: int):
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise FileReadError("The PDF is password protected")
    total = len(reader.pages)
    indexes = _parse_pages(pages, total)
    text, shown, next_page = _collect_pages(
        "Page", lambda i: reader.pages[i].extract_text() or "", indexes, max_chars)
    notes = []
    if not re.sub(r"--- Page \d+ ---|\s", "", text):
        notes.append("No text layer on these pages; the PDF is probably scanned images. "
                     "Call again with as_images=true to see the pages.")
    return text, total, shown, next_page, notes


def _shape_text(shape) -> list[str]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    lines = []
    if getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.GROUP:
        for child in shape.shapes:
            lines.extend(_shape_text(child))
        return lines
    if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
        lines.append(shape.text_frame.text.strip())
    if getattr(shape, "has_table", False):
        for row in shape.table.rows:
            lines.append(" | ".join(cell.text.strip() for cell in row.cells))
    return lines


def _read_pptx(data: bytes, pages: str | None, max_chars: int):
    from pptx import Presentation

    slides = list(Presentation(io.BytesIO(data)).slides)

    def slide_text(index: int) -> str:
        slide = slides[index]
        lines = [line for shape in slide.shapes for line in _shape_text(shape)]
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                lines.append(f"[Speaker notes]\n{notes}")
        return "\n".join(lines)

    indexes = _parse_pages(pages, len(slides))
    text, shown, next_page = _collect_pages("Slide", slide_text, indexes, max_chars)
    return text, len(slides), shown, next_page, []


W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"


def _local(node) -> tuple[str, str]:
    """(namespace, tag) of an XML element."""
    tag = node.tag if isinstance(node.tag, str) else ""
    if tag.startswith("{"):
        namespace, _, name = tag[1:].partition("}")
        return namespace, name
    return "", tag


def _math_text(node) -> str:
    """An Office Math (OMML) equation as linear text: ∫_0^1 x^2 dx = 1/3."""
    _, tag = _local(node)

    def part(name: str) -> str:
        child = node.find(f"{{{M_NS}}}{name}")
        return _math_text(child) if child is not None else ""

    def group(text: str) -> str:
        return text if len(text) <= 1 or re.fullmatch(r"[\w.]+", text) else f"({text})"

    def prop(holder: str, name: str, default: str) -> str:
        element = node.find(f"{{{M_NS}}}{holder}/{{{M_NS}}}{name}")
        return element.get(f"{{{M_NS}}}val", default) if element is not None else default

    if tag == "t":
        return node.text or ""
    if tag.endswith("Pr"):
        return ""
    if tag == "f":
        return f"{group(part('num'))}/{group(part('den'))}"
    if tag == "sSup":
        return f"{group(part('e'))}^{group(part('sup'))}"
    if tag == "sSub":
        return f"{group(part('e'))}_{group(part('sub'))}"
    if tag == "sSubSup":
        return f"{group(part('e'))}_{group(part('sub'))}^{group(part('sup'))}"
    if tag == "sPre":
        return f"_{group(part('sub'))}^{group(part('sup'))}{group(part('e'))}"
    if tag == "rad":
        degree = part("deg")
        return f"√({part('e')})" if not degree else f"{group(degree)}√({part('e')})"
    if tag == "nary":
        text = prop("naryPr", "chr", "∫")
        if part("sub"):
            text += "_" + group(part("sub"))
        if part("sup"):
            text += "^" + group(part("sup"))
        return f"{text} {part('e')}"
    if tag == "d":
        items = [_math_text(e) for e in node.findall(f"{{{M_NS}}}e")]
        return prop("dPr", "begChr", "(") + prop("dPr", "sepChr", "|").join(items) + prop("dPr", "endChr", ")")
    if tag == "func":
        return f"{part('fName')} {part('e')}"
    if tag == "limLow":
        return f"{part('e')}_{group(part('lim'))}"
    if tag == "limUpp":
        return f"{part('e')}^{group(part('lim'))}"
    if tag == "bar":
        return f"overline({part('e')})"
    if tag == "acc":
        return part("e") + prop("accPr", "chr", "\u0302")
    if tag == "eqArr":
        return "; ".join(_math_text(e) for e in node.findall(f"{{{M_NS}}}e"))
    if tag == "m":
        rows = [", ".join(_math_text(e) for e in row.findall(f"{{{M_NS}}}e"))
                for row in node.findall(f"{{{M_NS}}}mr")]
        return "[" + "; ".join(rows) + "]"
    return "".join(_math_text(child) for child in node)


def _word_text(node) -> str:
    """The text of a Word paragraph, equations included (python-docx's .text leaves them out)."""
    parts: list[str] = []

    def walk(element):
        namespace, tag = _local(element)
        if namespace == W_NS and tag == "t":
            parts.append(element.text or "")
        elif namespace == W_NS and tag == "tab":
            parts.append("\t")
        elif namespace == W_NS and tag in {"br", "cr"}:
            parts.append("\n")
        elif namespace == W_NS and tag in {"delText", "instrText", "rPr", "pPr"}:
            return
        elif namespace == M_NS and tag == "oMath":
            parts.append(f" {_math_text(element).strip()} ")
        else:
            for child in element:
                walk(child)

    walk(node)
    return re.sub(r"[ \t]{2,}", " ", "".join(parts)).strip()


def _docx_text(data: bytes) -> str:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(io.BytesIO(data))
    lines = []
    for element in document.element.body.iterchildren():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(element, document)
            text = _word_text(element)
            if not text:
                continue
            style = (paragraph.style.name if paragraph.style is not None else "") or ""
            level = re.fullmatch(r"Heading (\d)", style)
            lines.append(("#" * int(level.group(1)) + " " + text) if level else text)
        elif tag == "tbl":
            for row in Table(element, document).rows:
                lines.append(" | ".join(" / ".join(t for t in (_word_text(p._p) for p in cell.paragraphs) if t)
                                        for cell in row.cells))
    return "\n".join(lines)


def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if hasattr(value, "isoformat"):
        return value.isoformat(sep=" ") if hasattr(value, "hour") and (value.hour or value.minute) else \
            (value.date() if hasattr(value, "date") else value).isoformat()
    return " ".join(str(value).split())


def _xlsx_text(data: bytes) -> str:
    """Every sheet of a workbook, one row per line with cells joined by " | " (values, not formulas)."""
    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    lines = []
    try:
        for sheet in workbook.worksheets:
            lines.append(f"## Sheet: {sheet.title}")
            for row in sheet.iter_rows(values_only=True):
                cells = [_cell_text(v) for v in row]
                while cells and not cells[-1]:
                    cells.pop()
                if cells:
                    lines.append(" | ".join(cells))
            lines.append("")
    finally:
        workbook.close()
    return "\n".join(lines).strip()


def _decode_text(data: bytes) -> str:
    for encoding in TEXT_ENCODINGS:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _image(data: bytes) -> Image:
    from PIL import Image as PILImage

    PILImage.MAX_IMAGE_PIXELS = IMAGE_MAX_PIXELS
    try:
        picture = PILImage.open(io.BytesIO(data))
        picture.load()
    except (PILImage.DecompressionBombError, OSError) as e:
        raise FileReadError(f"Cannot read the image: {type(e).__name__}") from None
    source_format = (picture.format or "").upper()
    if (len(data) <= IMAGE_MAX_BYTES and max(picture.size) <= IMAGE_MAX_EDGE
            and source_format in {"PNG", "JPEG", "GIF", "WEBP"}):
        return Image(data=data, format="jpeg" if source_format == "JPEG" else source_format.lower())
    picture.thumbnail((IMAGE_MAX_EDGE, IMAGE_MAX_EDGE))
    output = io.BytesIO()
    # Keep diagrams and screenshots lossless when they still fit; photos become JPEG.
    if source_format != "JPEG" or picture.mode in {"RGBA", "LA", "P"}:
        mode = "RGBA" if picture.mode in {"RGBA", "LA", "P"} else "RGB"
        picture.convert(mode).save(output, format="PNG")
        if output.tell() <= IMAGE_MAX_BYTES:
            return Image(data=output.getvalue(), format="png")
    photo = picture.convert("RGB")
    while True:
        for quality in (85, 70, 55):
            output = io.BytesIO()
            photo.save(output, format="JPEG", quality=quality)
            if output.tell() <= IMAGE_MAX_BYTES or max(photo.size) <= 256:
                return Image(data=output.getvalue(), format="jpeg")
        photo = photo.resize((max(1, photo.width * 3 // 4), max(1, photo.height * 3 // 4)))


def _encode_page(picture) -> tuple[bytes, str]:
    """JPEG small enough for a tool result: lower the quality, then the size, until it fits."""
    picture = picture.convert("RGB")
    while True:
        for quality in (80, 65, 50):
            output = io.BytesIO()
            picture.save(output, format="JPEG", quality=quality)
            if output.tell() <= PAGE_IMAGE_MAX_BYTES or max(picture.size) <= 512:
                return output.getvalue(), "jpeg"
        picture = picture.resize((max(1, picture.width * 4 // 5), max(1, picture.height * 4 // 5)))


def _pdf_page_images(data: bytes, pages: str | None):
    """Render PDF pages to images; return (images, total pages, pages shown, next page or None)."""
    import pypdfium2 as pdfium

    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError:
        raise FileReadError("Cannot open the PDF (it may be password protected or damaged)") from None
    try:
        total = len(document)
        indexes = _parse_pages(pages, total)
        images, shown, used = [], [], 0
        for position, index in enumerate(indexes):
            if len(shown) >= PAGE_IMAGE_MAX_PAGES:
                return images, total, shown, index + 1
            page = document[index]
            try:
                width, height = page.get_size()
                scale = min(4.0, IMAGE_MAX_EDGE / max(width, height, 1))
                bitmap = page.render(scale=scale)
                encoded, kind = _encode_page(bitmap.to_pil())
                bitmap.close()
            finally:
                page.close()
            if shown and used + len(encoded) > PAGE_IMAGES_TOTAL_BYTES:
                return images, total, shown, index + 1
            images.append((index, Image(data=encoded, format=kind)))
            shown.append(index)
            used += len(encoded)
        return images, total, shown, None
    finally:
        document.close()


def _header(courseid: int, metadata: dict, extra: str = "") -> str:
    size = metadata["filesize"]
    shown_size = f"{size / (1024 * 1024):.1f} MiB" if size >= 1024 * 1024 else f"{size / 1024:.0f} KiB"
    line = (f"File: {metadata['filename']} ({metadata['mimetype'] or 'unknown type'}, {shown_size}) "
            f"- course {courseid}, module {metadata['moduleid']} \"{metadata['module']}\", "
            f"section \"{metadata['section']}\"")
    return line + (f"\n{extra}" if extra else "")


def read_course_file(courseid: int, moduleid: int, filename: str | None = None,
                     filepath: str | None = None, pages: str | None = None,
                     offset: int = 0, max_chars: int = DEFAULT_MAX_CHARS,
                     as_images: bool = False) -> list[str | Image]:
    """Fetch a course file into memory and return its text, or the image itself.

    With as_images, PDF pages come back as images instead of text.
    """
    matches = [(meta, url) for meta, url in _files(courseid)
               if meta["moduleid"] == moduleid
               and (filename is None or meta["filename"] == filename)
               and (filepath is None or meta["filepath"] == filepath)]
    if len(matches) != 1:
        raise FileReadError("File not found or ambiguous; use list_course_files and specify filename/filepath")
    metadata, fileurl = matches[0]
    kind = _kind(metadata)
    if kind is None:
        raise FileReadError(f"Cannot read {metadata['filename']!r}: supported types are PDF, .docx, .pptx, "
                            ".xlsx, images, web pages, subtitles and plain text or source code "
                            "(not .doc, .ppt, .xls, audio, video or archives)")
    if as_images and kind not in {"pdf", "image"}:
        raise FileReadError(f"as_images works for PDFs and image files, not {metadata['filename']!r}; "
                            "read it as text instead")
    max_chars = max(1000, min(int(max_chars), MAX_CHARS_LIMIT))
    data = _fetch(metadata, fileurl)

    try:
        if as_images and kind == "pdf":
            return _render_page_images(courseid, metadata, data, pages)
        return _render(courseid, metadata, kind, data, pages, offset, max_chars)
    except FileReadError:
        raise
    except Exception as e:  # a malformed or unusual file the parser cannot handle
        raise FileReadError(f"Could not read {metadata['filename']!r} as {kind}: {type(e).__name__}") from None


def _render_page_images(courseid: int, metadata: dict, data: bytes, pages: str | None) -> list[str | Image]:
    images, total, shown, next_page = _pdf_page_images(data, pages)
    extra = f"Showing {_label('page', shown)} {_ranges(shown)} of {total} as images."
    if next_page:
        extra += f" Call again with pages=\"{next_page}-\" (and as_images=true) for more."
    result: list[str | Image] = [_header(courseid, metadata, extra)]
    for index, image in images:
        result.extend([f"--- Page {index + 1} ---", image])
    return result


def _render(courseid: int, metadata: dict, kind: str, data: bytes, pages: str | None,
            offset: int, max_chars: int) -> list[str | Image]:
    if kind == "image":
        return [_header(courseid, metadata), _image(data)]

    if kind in {"pdf", "pptx"}:
        reader = _read_pdf if kind == "pdf" else _read_pptx
        text, total, shown, next_page, notes = reader(data, pages, max_chars)
        extra = f"Showing {_label('page' if kind == 'pdf' else 'slide', shown)} {_ranges(shown)} of {total}."
        if next_page:
            extra += f" Truncated at {max_chars} characters; call again with pages=\"{next_page}-\" for the rest."
        return ["\n".join([_header(courseid, metadata, extra), *notes, "", text])]

    if kind == "docx":
        full = _docx_text(data)
    elif kind == "xlsx":
        full = _xlsx_text(data)
    elif kind == "html":
        full = html_to_text(_decode_text(data)) or ""
    else:
        full = _decode_text(data)
    offset = max(0, int(offset))
    if offset and offset >= len(full):
        raise FileReadError(f"offset {offset} is past the end of the text ({len(full)} characters)")
    text = full[offset:offset + max_chars]
    end = offset + len(text)
    extra = f"Characters {offset}-{end} of {len(full)}."
    if end < len(full):
        extra += f" Truncated; call again with offset={end} for the rest."
    return [_header(courseid, metadata, extra) + "\n\n" + text]


def _label(word: str, indexes: list[int]) -> str:
    return word if len(indexes) == 1 else word + "s"


def _ranges(indexes: list[int]) -> str:
    """[0, 1, 2, 5] -> "1-3, 6"."""
    numbers = sorted(i + 1 for i in indexes)
    if not numbers:
        return "none"
    spans, start, previous = [], numbers[0], numbers[0]
    for number in numbers[1:]:
        if number != previous + 1:
            spans.append(f"{start}-{previous}" if start != previous else str(start))
            start = number
        previous = number
    spans.append(f"{start}-{previous}" if start != previous else str(start))
    return ", ".join(spans)
