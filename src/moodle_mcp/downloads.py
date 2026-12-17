"""Single-use, short-lived download links for course files (HTTP server only).

Remote MCP clients such as Claude's code sandbox cannot send the MCP bearer token
when fetching a URL with curl. Instead, ``download_course_file`` issues an opaque,
single-use HTTPS URL valid for 5 minutes; the URL itself is the credential.
"""

from pathlib import PurePosixPath
import re
import secrets
import threading
import time
from urllib.parse import quote, urlsplit

from mcp.types import ToolAnnotations
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response
from typing_extensions import TypedDict

from . import api, files, moodle
from .files import FileReadError
from .logger import logger

DOWNLOAD_LIFETIME = 300
MAX_OUTSTANDING = 64

_LINK_GONE_MSG = "This download link has expired or was already used; ask for a new one"
_LINK_STALE_MSG = "The file changed since the link was issued; ask for a new link"
_ERROR_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
}


class LinkGone(Exception):
    """Raised when a download token is unknown, already used, or expired."""


class LinkStale(Exception):
    """Raised when the file or Moodle user changed after the link was issued."""


class DownloadLink(TypedDict):
    filename: str
    mime_type: str
    size_bytes: int
    download_url: str
    expires_in: int
    single_use: bool
    how_to: str


_lock = threading.Lock()
_grants: dict[str, dict] = {}


def clear() -> None:
    """Empty the in-memory download grant store."""
    with _lock:
        _grants.clear()


moodle.register_cache_clear(clear)


def _validate_base_url(base_url: str) -> str:
    parsed = urlsplit(base_url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme == "https" and host:
        return base_url.rstrip("/")
    if scheme == "http" and host in {"127.0.0.1", "localhost", "::1"}:
        return base_url.rstrip("/")
    raise FileReadError("Downloads require HTTPS")


def _public_metadata(grant: dict) -> dict:
    return {
        "filename": grant["filename"],
        "mimetype": grant["mimetype"],
        "filesize": grant["filesize"],
        "timemodified": grant["timemodified"],
    }


def _ascii_fallback(filename: str) -> str:
    path = PurePosixPath(filename)
    raw_stem = path.stem if path.suffix else filename
    raw_suffix = path.suffix if path.suffix else ""
    stem = re.sub(r"[^A-Za-z0-9._ -]+", "_", raw_stem).strip(" ._")
    suffix = re.sub(r"[^A-Za-z0-9.]+", "", raw_suffix)
    if suffix and not suffix.startswith("."):
        suffix = "." + suffix
    return (stem or "download") + suffix


def _content_disposition(filename: str) -> str:
    clean = filename.replace("\r", "").replace("\n", "").replace("\x00", "")
    fallback = _ascii_fallback(clean)
    encoded = quote(clean, safe="!#$&+-.^_`|~", encoding="utf-8")
    return f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{encoded}'


def _download_headers(meta: dict, content_length: int) -> dict[str, str]:
    mime_type = (meta.get("mimetype") or "application/octet-stream").replace("\r", "").replace("\n", "")
    try:
        mime_type.encode("latin-1")
    except UnicodeEncodeError:
        mime_type = "application/octet-stream"
    return {
        "Content-Type": mime_type,
        "Content-Length": str(content_length),
        "Content-Disposition": _content_disposition(meta["filename"]),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }


def issue(
    courseid: int,
    moduleid: int,
    filename: str | None = None,
    filepath: str | None = None,
    *,
    base_url: str,
) -> DownloadLink:
    """Issue a single-use, 5-minute download link for a course file."""
    base = _validate_base_url(base_url)

    for attempt in range(2):
        retry = attempt == 0 and files.cache_enabled()
        try:
            metadata, _ = files._find(courseid, moduleid, filename, filepath)
            break
        except FileReadError:
            if not retry:
                raise
            files._forget_files(courseid)

    filesize = int(metadata.get("filesize") or 0)
    if filesize > files.MAX_FILE_BYTES:
        raise FileReadError(
            f"File is larger than the {files.MAX_FILE_BYTES // (1024 * 1024)} MiB download limit"
        )

    userid = api._get_user_id()
    mime_type = metadata.get("mimetype") or "application/octet-stream"
    resolved_name = metadata["filename"]
    timemodified = int(metadata.get("timemodified") or 0)

    now = time.monotonic()
    with _lock:
        expired = [k for k, g in _grants.items() if now >= g["expires_at"]]
        for k in expired:
            del _grants[k]
        if len(_grants) >= MAX_OUTSTANDING:
            raise FileReadError("Too many outstanding download links; use or let some expire")
        token = secrets.token_urlsafe(32)
        while token in _grants:
            token = secrets.token_urlsafe(32)
        _grants[token] = {
            "courseid": courseid,
            "moduleid": metadata["moduleid"],
            "filename": resolved_name,
            "filepath": metadata["filepath"],
            "filesize": filesize,
            "timemodified": timemodified,
            "mimetype": mime_type,
            "userid": userid,
            "expires_at": now + DOWNLOAD_LIFETIME,
        }

    download_url = f"{base}/download/{token}"
    safe_name = resolved_name.replace('"', "").replace("\r", "").replace("\n", "")
    return {
        "filename": resolved_name,
        "mime_type": mime_type,
        "size_bytes": filesize,
        "download_url": download_url,
        "expires_in": DOWNLOAD_LIFETIME,
        "single_use": True,
        "how_to": (
            f'Fetch it once with `curl -fsSL -o "{safe_name}" "{download_url}"` '
            "from the code sandbox within 5 minutes; a failed or repeated GET needs a new link; "
            "do not share the link."
        ),
    }


def peek(token: str) -> dict:
    """Return a grant's public metadata without consuming it."""
    now = time.monotonic()
    with _lock:
        grant = _grants.get(token)
        if grant is None:
            raise LinkGone(_LINK_GONE_MSG)
        if now >= grant["expires_at"]:
            _grants.pop(token, None)
            raise LinkGone(_LINK_GONE_MSG)
        return _public_metadata(grant)


def redeem(token: str) -> tuple[dict, bytes]:
    """Consume a download grant, re-verify access and freshness with Moodle, and fetch bytes."""
    now = time.monotonic()
    with _lock:
        grant = _grants.pop(token, None)
    if grant is None or now >= grant["expires_at"]:
        raise LinkGone(_LINK_GONE_MSG)

    if api._get_user_id() != grant["userid"]:
        raise LinkStale(_LINK_STALE_MSG)

    files._forget_files(grant["courseid"])
    metadata, fileurl = files._find(
        grant["courseid"],
        grant["moduleid"],
        grant["filename"],
        grant["filepath"],
    )
    if (
        int(metadata.get("filesize") or 0) != grant["filesize"]
        or int(metadata.get("timemodified") or 0) != grant["timemodified"]
    ):
        raise LinkStale(_LINK_STALE_MSG)

    data = files._fetch(metadata, fileurl)
    meta = _public_metadata(grant)
    meta["filesize"] = len(data)
    return meta, data


async def download_app(scope, receive, send) -> None:
    """ASGI app serving GET and HEAD requests on /download/{token}."""
    scope_type = scope["type"]
    if scope_type == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    if scope_type != "http":
        return

    path = scope.get("path", "")
    prefix = "/download/"
    token = path[len(prefix):] if path.startswith(prefix) else ""
    if not token or "/" in token:
        response: Response = JSONResponse({"error": "Not found"}, status_code=404, headers=_ERROR_HEADERS)
        if scope.get("method", "").upper() == "HEAD":
            response.body = b""
        await response(scope, receive, send)
        return

    method = scope.get("method", "").upper()
    if method not in {"GET", "HEAD"}:
        response = JSONResponse(
            {"error": "Method not allowed"},
            status_code=405,
            headers={**_ERROR_HEADERS, "Allow": "GET, HEAD"},
        )
        await response(scope, receive, send)
        return

    try:
        if method == "HEAD":
            meta = peek(token)
            response = Response(
                b"",
                status_code=200,
                headers=_download_headers(meta, meta["filesize"]),
            )
        else:
            meta, data = await run_in_threadpool(redeem, token)
            response = Response(
                data,
                status_code=200,
                headers=_download_headers(meta, len(data)),
            )
    except LinkGone:
        response = JSONResponse({"error": _LINK_GONE_MSG}, status_code=410, headers=_ERROR_HEADERS)
    except LinkStale as exc:
        response = JSONResponse({"error": str(exc)}, status_code=409, headers=_ERROR_HEADERS)
    except FileReadError as exc:
        response = JSONResponse({"error": str(exc)}, status_code=502, headers=_ERROR_HEADERS)
    except Exception as exc:
        logger.error("Download failed: %s", type(exc).__name__)
        response = JSONResponse({"error": "Download failed"}, status_code=500, headers=_ERROR_HEADERS)

    if method == "HEAD":
        response.body = b""
    await response(scope, receive, send)


def register(mcp, base_url: str) -> None:
    """Register the download_course_file tool on an MCPServer instance (idempotent)."""
    tool_manager = getattr(mcp, "_tool_manager", None)
    existing = tool_manager.get_tool("download_course_file") if tool_manager is not None else None
    if existing is not None:
        base_ref = getattr(existing.fn, "_download_base_url_ref", None)
        if base_ref is not None:
            base_ref[0] = base_url
        return

    base_ref = [base_url]

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            open_world_hint=True,
            idempotent_hint=False,
        )
    )
    def download_course_file(
        courseid: int,
        moduleid: int,
        filename: str | None = None,
        filepath: str | None = None,
    ) -> DownloadLink:
        """Get a single-use link to a course file's original bytes, for editing, filling in, converting or \
saving it. For reading, summaries and questions use read_course_file instead. Use \
list_course_files to find moduleid and filename. Fetch download_url once with GET (for example \
curl in your code sandbox) within 5 minutes; a failed GET needs a new link. Keep the link \
private. Limit 25 MiB."""
        return issue(courseid, moduleid, filename, filepath, base_url=base_ref[0])

    download_course_file._download_base_url_ref = base_ref
