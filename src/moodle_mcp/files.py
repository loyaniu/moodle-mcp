"""List course files and read their contents, without writing anything to disk.

Remote MCP clients such as Claude connectors cannot receive files, so instead of
downloading, ``read_course_file`` fetches a file into memory and returns its text
(PDF, Word, PowerPoint, Excel, web pages, subtitles, plain text and source code)
or the image itself.
"""

from collections import OrderedDict
import hashlib
import html
import io
from pathlib import PurePosixPath
import re
import struct
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError
import requests
from typing_extensions import TypedDict

from .activities import html_to_text
from .moodle import (
    APIFunction,
    MOODLE_URL,
    MoodleAPIError,
    cache_enabled,
    forget,
    get_moodle_api_data,
    get_token,
    register_cache_clear,
)
from .utils import getenv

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
AUTO_IMAGE_MAX_PAGES = 3
PAGE_IMAGE_MAX_BYTES = 400 * 1024
PAGE_IMAGES_TOTAL_BYTES = 1_500_000

FILE_CACHE_MB_ENV = "MOODLE_MCP_FILE_CACHE_MB"
DEFAULT_FILE_CACHE_MB = 64
FILE_CACHE_TTL = 600

MATHTYPE_MAX_BYTES = 1024 * 1024
MATHTYPE_MAX_STREAM = 65536
MATHTYPE_MAX_DEPTH = 40

_file_cache_lock = threading.Lock()
_file_cache: OrderedDict[tuple[str, str, int, int], tuple[float, bytes]] = OrderedDict()
_file_cache_bytes = 0


def clear_cache() -> None:
    """Clear the in-process fetched file byte cache."""
    global _file_cache_bytes
    with _file_cache_lock:
        _file_cache.clear()
        _file_cache_bytes = 0


register_cache_clear(clear_cache)


def _file_cache_budget() -> int:
    """Return the file byte cache budget in bytes, or 0 when caching is disabled."""
    if not cache_enabled():
        return 0
    raw = getenv(FILE_CACHE_MB_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_FILE_CACHE_MB * 1024 * 1024
    try:
        mb = float(raw.strip())
    except ValueError:
        return DEFAULT_FILE_CACHE_MB * 1024 * 1024
    if mb <= 0:
        return 0
    return int(mb * 1024 * 1024)


def _file_cache_key(token: str, url: str, metadata: dict) -> tuple[str, str, int, int]:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    parts = urlsplit(url)
    url_no_query = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    return (
        token_hash,
        url_no_query,
        int(metadata.get("filesize") or 0),
        int(metadata.get("timemodified") or 0),
    )


def _file_cache_get(key: tuple[str, str, int, int]) -> bytes | None:
    global _file_cache_bytes
    now = time.monotonic()
    with _file_cache_lock:
        entry = _file_cache.get(key)
        if entry is None:
            return None
        expires_at, data = entry
        if now >= expires_at:
            _file_cache.pop(key)
            _file_cache_bytes -= len(data)
            return None
        _file_cache.move_to_end(key)
        return data


def _file_cache_put(key: tuple[str, str, int, int], data: bytes, budget: int) -> None:
    global _file_cache_bytes
    if budget <= 0 or len(data) > budget // 4:
        return
    now = time.monotonic()
    with _file_cache_lock:
        expired = [k for k, (exp, _) in _file_cache.items() if now >= exp]
        for k in expired:
            _, old = _file_cache.pop(k)
            _file_cache_bytes -= len(old)
        if key in _file_cache:
            _, old = _file_cache.pop(key)
            _file_cache_bytes -= len(old)
        while _file_cache and _file_cache_bytes + len(data) > budget:
            _, old = _file_cache.popitem(last=False)
            _file_cache_bytes -= len(old)
        if _file_cache_bytes + len(data) <= budget:
            _file_cache[key] = (now + FILE_CACHE_TTL, data)
            _file_cache_bytes += len(data)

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
    budget = _file_cache_budget()
    cache_key = _file_cache_key(token, url, metadata) if budget > 0 else None
    if cache_key is not None:
        cached = _file_cache_get(cache_key)
        if cached is not None:
            return cached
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
    if cache_key is not None:
        _file_cache_put(cache_key, data, _file_cache_budget())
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
    extracted: dict[int, str] = {}

    def page_text(index: int) -> str:
        if index not in extracted:
            extracted[index] = reader.pages[index].extract_text() or ""
        return extracted[index]

    text, shown, next_page = _collect_pages("Page", page_text, indexes, max_chars)
    blank_pages = [index for index in shown if not extracted.get(index, "").strip()]
    return text, total, shown, next_page, blank_pages


R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_EQUATION_OLE_RE = re.compile(r"equation|mathtype|dsmt", re.IGNORECASE)
_IMAGE_FILENAME_RE = re.compile(r"^[^\\/:*?\"<>|\n]+\.(png|jpe?g|gif|bmp|tiff?|emf|wmf|svg|webp)$", re.IGNORECASE)
_GENERIC_EQUATION_ALT_RE = re.compile(r"^(mathtype|equation|object)( equation)?[ 0-9]*$", re.IGNORECASE)


def _parse_mtef(data: bytes) -> str:
    """Parse an MTEF 5 equation stream into a LaTeX-ish formula string."""
    pos = 5

    def byte() -> int:
        nonlocal pos
        if pos >= len(data):
            raise ValueError("Incomplete equation")
        value = data[pos]
        pos += 1
        return value

    def word() -> int:
        lo = byte()
        hi = byte()
        return lo + 256 * hi

    def integer() -> int:
        n = byte()
        return word() if n == 255 else n

    def string() -> None:
        while byte():
            pass

    def preferences() -> None:
        byte()
        for _ in range(2):
            count = byte()
            while count > 0:
                n = byte()
                if (n & 15) == 15:
                    count -= 1
                if n >= 240:
                    count -= 1
        for _ in range(byte()):
            if integer():
                byte()

    def read_list(depth: int) -> list[str]:
        nonlocal pos
        if depth > MATHTYPE_MAX_DEPTH:
            raise ValueError("Equation nesting limit")
        parts: list[str] = []
        while True:
            tag = byte()
            if tag == 0:
                break
            if 10 <= tag <= 14:
                continue
            if tag == 17:
                integer()
                string()
                continue
            if tag == 18:
                preferences()
                continue
            if tag == 19:
                string()
                continue
            if tag == 8:
                integer()
                byte()
                continue
            if tag == 15:
                integer()
                continue
            flags = byte()
            if flags & 8:
                x, y = byte(), byte()
                if x == 128 and y == 128:
                    if pos + 4 > len(data):
                        raise ValueError("Incomplete equation")
                    pos += 4
            if tag == 1 and not (flags & 6):
                parts.append("" if flags & 1 else "".join(read_list(depth + 1)))
            elif tag == 2 and not (flags & 33):
                integer()
                code = word()
                if flags & 4:
                    byte()
                if flags & 16:
                    word()
                if code < 32 or (0xD800 <= code < 0xF900):
                    raise ValueError("Unknown symbol")
                parts.append(chr(code))
            elif tag == 3:
                selector = byte()
                variation = byte()
                if variation & 128:
                    byte()
                byte()
                slots = read_list(depth + 1)
                a = slots[0] if len(slots) > 0 else ""
                b = slots[1] if len(slots) > 1 else ""
                if selector == 11 and a and b:
                    parts.append(f"\\frac{{{a}}}{{{b}}}")
                elif selector == 10 and a:
                    parts.append(f"\\sqrt[{b}]{{{a}}}" if b else f"\\sqrt{{{a}}}")
                elif selector == 27 and a:
                    parts.append(f"_{{{a}}}")
                elif selector == 28 and (b or a):
                    parts.append(f"^{{{b or a}}}")
                elif selector == 29 and a and b:
                    parts.append(f"_{{{a}}}^{{{b}}}")
                else:
                    raise ValueError("Unsupported template")
            else:
                raise ValueError("Unsupported record")
        return parts

    string()
    byte()
    return "".join(read_list(0))


def _parse_mathtype(data: bytes | None) -> str | None:
    """Extract and parse an MTEF 5 Equation Native stream from an OLE compound file."""
    if not data or len(data) < 2 or len(data) > MATHTYPE_MAX_BYTES or data[0] != 0xD0 or data[1] != 0xCF:
        return None
    try:
        import olefile

        with olefile.OleFileIO(io.BytesIO(data)) as ole:
            stream_path = None
            if ole.exists("Equation Native"):
                stream_path = "Equation Native"
            else:
                for entry in ole.listdir():
                    if entry and entry[-1] == "Equation Native":
                        stream_path = entry
                        break
            if stream_path is None:
                return None
            stream = ole.openstream(stream_path).read()
        if len(stream) <= 28 or stream[0] != 28 or stream[28] != 5:
            return None
        size = struct.unpack_from("<I", stream, 8)[0]
        if size == 0 or size > MATHTYPE_MAX_STREAM or size + 28 > len(stream):
            return None
        formula = _parse_mtef(stream[28 : 28 + size])
        return formula or None
    except Exception:
        return None


def _equation_alt_text(shape_el) -> str | None:
    for node in shape_el.xpath('.//*[local-name()="cNvPr"]'):
        for attr in ("descr", "title"):
            value = (node.get(attr) or "").strip()
            if value and not _GENERIC_EQUATION_ALT_RE.match(value):
                return value
    return None


def _pic_alt_text(pic_el) -> str | None:
    nodes = pic_el.xpath('.//*[local-name()="cNvPr"]')
    if not nodes:
        return None
    descr = (nodes[0].get("descr") or "").strip()
    # Inserting a picture often leaves its file name as the description: that says nothing.
    if _IMAGE_FILENAME_RE.match(descr):
        return None
    return descr or None


def _handle_ole_object(ole_el, shape_el, slide_part, slide_number: int, lines: list[str]) -> None:
    formula = None
    rid = ole_el.get(f"{{{R_NS}}}id")
    if not rid:
        for key, value in ole_el.attrib.items():
            if key.rsplit("}", 1)[-1] == "id":
                rid = value
                break
    if rid and slide_part is not None:
        try:
            rel = slide_part.rels.get(rid)
            if rel is not None and not rel.is_external:
                formula = _parse_mathtype(rel.target_part.blob)
        except Exception:
            formula = None
    if formula:
        lines.append(f"${formula}$")
        return
    ident = " ".join(filter(None, [ole_el.get("progId"), ole_el.get("name")]))
    if not _EQUATION_OLE_RE.search(ident):
        return
    alt = _equation_alt_text(shape_el)
    lines.append(alt or f"[MathType equation unavailable on slide {slide_number}]")


def _walk_ole_objects(node, shape_el, slide_part, slide_number: int, lines: list[str]) -> None:
    """Walk XML inside a shape for p:oleObj nodes, taking mc:Choice before mc:Fallback."""
    _, tag = _local(node)
    if tag == "AlternateContent":
        before = len(lines)
        choices = [child for child in node if _local(child)[1] == "Choice"]
        fallbacks = [child for child in node if _local(child)[1] == "Fallback"]
        for branch in choices + fallbacks:
            _walk_ole_objects(branch, shape_el, slide_part, slide_number, lines)
            if len(lines) > before:
                return
        return
    if tag == "oleObj":
        _handle_ole_object(node, shape_el, slide_part, slide_number, lines)
        return
    for child in node:
        _walk_ole_objects(child, shape_el, slide_part, slide_number, lines)


def _drawing_text(node) -> str:
    """Text of part of a slide paragraph: runs, fields, line breaks and Office Math equations."""
    namespace, tag = _local(node)
    if namespace == M_NS:
        return _math_text(node)
    if tag == "AlternateContent":
        # PowerPoint keeps an equation in mc:Choice and a picture of it in mc:Fallback.
        for name in ("Choice", "Fallback"):
            for branch in node:
                if _local(branch)[1] == name:
                    text = "".join(_drawing_text(child) for child in branch)
                    if text.strip():
                        return text
        return ""
    if tag == "t":
        return node.text or ""
    if tag == "br":
        return "\n"
    if tag.endswith("Pr"):
        return ""
    return "".join(_drawing_text(child) for child in node)


def _xml_txbody_text(txbody) -> str:
    paragraphs = [_drawing_text(p) for p in txbody.xpath('./*[local-name()="p"]')]
    return "\n".join(paragraphs).strip()


def _xml_shape_text(el) -> list[str]:
    lines: list[str] = []
    for txbody in el.xpath('./*[local-name()="txBody"]'):
        text = _xml_txbody_text(txbody)
        if text:
            lines.append(text)
    for tbl in el.xpath('.//*[local-name()="tbl"]'):
        for tr in tbl.xpath('./*[local-name()="tr"]'):
            cells = []
            for tc in tr.xpath('./*[local-name()="tc"]'):
                txbodies = tc.xpath('./*[local-name()="txBody"]')
                cells.append(_xml_txbody_text(txbodies[0]) if txbodies else "")
            lines.append(" | ".join(cells))
    return lines


def _walk_sp_tree(parent_el, shape_map: dict, slide_part, slide_number: int, lines: list[str]) -> None:
    """Walk slide or group shape XML in document order, handling AlternateContent, OLE and pictures."""
    for el in parent_el:
        _, tag = _local(el)
        if tag in {"nvGrpSpPr", "grpSpPr", "extLst"}:
            continue
        if tag == "AlternateContent":
            before = len(lines)
            choices = [child for child in el if _local(child)[1] == "Choice"]
            fallbacks = [child for child in el if _local(child)[1] == "Fallback"]
            for branch in choices + fallbacks:
                _walk_sp_tree(branch, shape_map, slide_part, slide_number, lines)
                if len(lines) > before:
                    break
            continue
        shape = shape_map.get(el)
        if shape is not None:
            lines.extend(_shape_text(shape, slide_part, slide_number))
            continue
        if tag == "grpSp":
            _walk_sp_tree(el, {}, slide_part, slide_number, lines)
        elif tag == "pic":
            descr = _pic_alt_text(el)
            if descr:
                lines.append(f"[Image] {descr}")
        elif tag == "oleObj":
            _handle_ole_object(el, el, slide_part, slide_number, lines)
        else:
            _walk_ole_objects(el, el, slide_part, slide_number, lines)
            lines.extend(_xml_shape_text(el))


def _shape_text(shape, slide_part=None, slide_number: int = 1) -> list[str]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    lines: list[str] = []
    el = getattr(shape, "_element", None)
    if slide_part is None:
        slide_part = getattr(shape, "part", None)
    try:
        is_group = getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.GROUP
    except NotImplementedError:
        is_group = False
    if is_group:
        if el is not None:
            child_map = {child._element: child for child in shape.shapes}
            _walk_sp_tree(el, child_map, slide_part, slide_number, lines)
        else:
            for child in shape.shapes:
                lines.extend(_shape_text(child, slide_part, slide_number))
        return lines
    if el is not None:
        _, tag = _local(el)
        if tag == "pic":
            descr = _pic_alt_text(el)
            if descr:
                lines.append(f"[Image] {descr}")
            return lines
        _walk_ole_objects(el, el, slide_part, slide_number, lines)
    if getattr(shape, "has_text_frame", False):
        text = _xml_txbody_text(shape.text_frame._txBody)
        if text:
            lines.append(text)
    if getattr(shape, "has_table", False):
        for row in shape.table.rows:
            lines.append(" | ".join(cell.text.strip() for cell in row.cells))
    return lines


def _read_pptx(data: bytes, pages: str | None, max_chars: int):
    from pptx import Presentation

    slides = list(Presentation(io.BytesIO(data)).slides)

    def slide_text(index: int) -> str:
        slide = slides[index]
        lines: list[str] = []
        shape_map = {shape._element: shape for shape in slide.shapes}
        _walk_sp_tree(slide.shapes._spTree, shape_map, slide.part, index + 1, lines)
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


def _find(courseid: int, moduleid: int, filename: str | None, filepath: str | None):
    """The one file of a course that matches: (metadata, fileurl)."""
    matches = [(meta, url) for meta, url in _files(courseid)
               if meta["moduleid"] == moduleid
               and (filename is None or meta["filename"] == filename)
               and (filepath is None or meta["filepath"] == filepath)]
    if len(matches) != 1:
        raise FileReadError("File not found or ambiguous; use list_course_files and specify filename/filepath")
    return matches[0]


def _forget_files(courseid: int) -> None:
    """Drop the cached file list of a course."""
    forget(APIFunction.core_course_get_contents, {"courseid": courseid})
    forget(APIFunction.mod_assign_get_assignments, {"courseids[0]": courseid})


def read_course_file(courseid: int, moduleid: int, filename: str | None = None,
                     filepath: str | None = None, pages: str | None = None,
                     offset: int = 0, max_chars: int = DEFAULT_MAX_CHARS,
                     as_images: bool = False) -> list[str | Image]:
    """Fetch a course file into memory and return its text, or the image itself.

    With as_images, PDF pages come back as images instead of text.
    """
    for attempt in range(2):
        # The file list may come from the cache and be out of date (a file was replaced or added):
        # when the file is not found or does not match what Moodle sends, look again once.
        retry = attempt == 0 and cache_enabled()
        try:
            metadata, fileurl = _find(courseid, moduleid, filename, filepath)
        except FileReadError:
            if not retry:
                raise
            _forget_files(courseid)
            continue
        kind = _kind(metadata)
        if kind is None:
            raise FileReadError(f"Cannot read {metadata['filename']!r}: supported types are PDF, .docx, .pptx, "
                                ".xlsx, images, web pages, subtitles and plain text or source code "
                                "(not .doc, .ppt, .xls, audio, video or archives)")
        if as_images and kind not in {"pdf", "image"}:
            raise FileReadError(f"as_images works for PDFs and image files, not {metadata['filename']!r}; "
                                "read it as text instead")
        max_chars = max(1000, min(int(max_chars), MAX_CHARS_LIMIT))
        try:
            data = _fetch(metadata, fileurl)
        except FileReadError:
            if not retry:
                raise
            _forget_files(courseid)
            continue
        break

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

    if kind == "pdf":
        text, total, shown, next_page, blank_pages = _read_pdf(data, pages, max_chars)
        extra = f"Showing {_label('page', shown)} {_ranges(shown)} of {total}."
        if next_page:
            extra += f" Truncated at {max_chars} characters; call again with pages=\"{next_page}-\" for the rest."
        notes: list[str] = []
        attached_images: list[tuple[int, Image]] = []
        attached_indexes: list[int] = []
        if blank_pages:
            if int(offset) <= 0:
                target_pages = blank_pages[:AUTO_IMAGE_MAX_PAGES]
                pages_spec = ",".join(str(i + 1) for i in target_pages)
                try:
                    attached_images, _, attached_indexes, _ = _pdf_page_images(data, pages_spec)
                except Exception:
                    attached_images, attached_indexes = [], []

            if attached_images:
                attached_set = set(attached_indexes)
                remaining = [i for i in blank_pages if i not in attached_set]
                if remaining:
                    notes.append(
                        f"No text layer on {_label('page', blank_pages)} {_ranges(blank_pages)}; "
                        f"attached images of {_label('page', attached_indexes)} {_ranges(attached_indexes)}. "
                        f"Call again with pages=\"{_ranges(remaining)}\" and as_images=true to see the rest."
                    )
                else:
                    notes.append(
                        f"No text layer on {_label('page', blank_pages)} {_ranges(blank_pages)}; "
                        f"attached images of {_label('page', attached_indexes)} {_ranges(attached_indexes)} "
                        f"(use pages=... as_images=true for other pages)."
                    )
            elif len(blank_pages) == len(shown):
                notes.append("No text layer on these pages; the PDF is probably scanned images. "
                             "Call again with as_images=true to see the pages.")
            else:
                notes.append(
                    f"No text layer on {_label('page', blank_pages)} {_ranges(blank_pages)}; "
                    f"call again with pages=\"{_ranges(blank_pages)}\" and as_images=true to see them."
                )
        result: list[str | Image] = ["\n".join([_header(courseid, metadata, extra), *notes, "", text])]
        for index, image in attached_images:
            result.extend([f"--- Page {index + 1} ---", image])
        return result

    if kind == "pptx":
        text, total, shown, next_page, notes = _read_pptx(data, pages, max_chars)
        extra = f"Showing {_label('slide', shown)} {_ranges(shown)} of {total}."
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
