"""Tests for single-use course file download links (downloads.py and serve_http.py)."""

import logging
from pathlib import Path
import sys
from unittest.mock import Mock
from urllib.parse import unquote, urlsplit

import anyio
import pytest
import requests
from starlette.testclient import TestClient

from moodle_mcp import api, downloads, files, moodle, server
from moodle_mcp.files import FileReadError
from moodle_mcp.moodle import APIFunction

ROOT = str(Path(__file__).resolve().parent.parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import serve_http  # noqa: E402


def make_file_response(body: bytes, content_type: str = "application/octet-stream", status: int = 200):
    rsp = Mock(status_code=status, headers={"Content-Type": content_type})
    rsp.iter_content.return_value = [body]
    rsp.__enter__ = Mock(return_value=rsp)
    rsp.__exit__ = Mock(return_value=False)
    return rsp


def _setup_mocks(
    monkeypatch,
    content: bytes = b"hello world",
    *,
    filename: str = "notes.txt",
    mimetype: str = "text/plain",
    timemodified: int = 1700000000,
    userid: int = 101,
    filesize: int | None = None,
):
    state = {
        "filename": filename,
        "mimetype": mimetype,
        "timemodified": timemodified,
        "userid": userid,
        "content": content,
        "filesize": filesize,
    }
    posts = []

    def fake_api(function, params=None, **kwargs):
        if function == APIFunction.core_course_get_contents:
            size = len(state["content"]) if state["filesize"] is None else state["filesize"]
            return [{
                "name": "Week 1",
                "modules": [{
                    "id": 7,
                    "name": "Handout",
                    "contents": [{
                        "type": "file",
                        "filename": state["filename"],
                        "filepath": "/",
                        "filesize": size,
                        "mimetype": state["mimetype"],
                        "timemodified": state["timemodified"],
                        "fileurl": f"https://moodle.example/webservice/pluginfile.php/42/{state['filename']}",
                    }],
                }],
            }]
        return {"courses": []}

    def fake_post(req_url, **kwargs):
        posts.append((req_url, kwargs.get("data")))
        return make_file_response(state["content"], state["mimetype"])

    monkeypatch.setattr(files, "MOODLE_URL", "https://moodle.example/webservice/rest/server.php")
    monkeypatch.setattr(files, "get_token", lambda: "moodle-secret-token")
    monkeypatch.setattr(files, "get_moodle_api_data", fake_api)
    monkeypatch.setattr(files.requests, "post", fake_post)
    monkeypatch.setattr(api, "_get_user_id", lambda: state["userid"])
    return state, posts


def _token_from_url(url: str) -> str:
    path = urlsplit(url).path
    assert path.startswith("/download/")
    return path[len("/download/"):]


@pytest.fixture
def restore_mcp_tools():
    had_tool = server.mcp._tool_manager.get_tool("download_course_file") is not None
    yield
    if not had_tool and server.mcp._tool_manager.get_tool("download_course_file") is not None:
        server.mcp.remove_tool("download_course_file")


def test_issue_and_get_returns_bytes_headers_and_chinese_filename(monkeypatch):
    payload = b"PK\x03\x04\x00\x01binary-docx-content"
    mimetype = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    filename = "期末報告.docx"
    _setup_mocks(monkeypatch, payload, filename=filename, mimetype=mimetype)

    link = downloads.issue(42, 7, filename=filename, base_url="https://moodle-mcp.example.com")
    assert link["filename"] == filename
    assert link["mime_type"] == mimetype
    assert link["size_bytes"] == len(payload)
    assert link["expires_in"] == downloads.DOWNLOAD_LIFETIME
    assert link["single_use"] is True
    assert link["download_url"].startswith("https://moodle-mcp.example.com/download/")
    assert "curl" in link["how_to"]
    assert link["download_url"] in link["how_to"]

    token = _token_from_url(link["download_url"])
    client = TestClient(downloads.download_app)

    resp = client.get(f"/download/{token}")
    assert resp.status_code == 200
    assert resp.content == payload
    assert resp.headers["content-type"] == mimetype
    assert resp.headers["content-length"] == str(len(payload))
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "no-referrer"

    cd = resp.headers["content-disposition"]
    cd.encode("ascii")
    assert cd.startswith('attachment; filename="')
    assert "filename*=UTF-8''" in cd
    encoded_name = cd.split("filename*=UTF-8''", 1)[1].split(";", 1)[0]
    assert unquote(encoded_name) == filename

    # Second GET must fail with 410 and never echo the token.
    second = client.get(f"/download/{token}")
    assert second.status_code == 410
    assert second.json() == {
        "error": "This download link has expired or was already used; ask for a new one"
    }
    assert token not in second.text


def test_head_before_get_does_not_consume_or_fetch(monkeypatch):
    payload = b"exact file bytes"
    _, posts = _setup_mocks(monkeypatch, payload, filename="作業1.pdf", mimetype="application/pdf")

    link = downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")
    token = _token_from_url(link["download_url"])
    client = TestClient(downloads.download_app)

    head = client.head(f"/download/{token}")
    assert head.status_code == 200
    assert head.content == b""
    assert head.headers["content-type"] == "application/pdf"
    assert head.headers["content-length"] == str(len(payload))
    assert head.headers["cache-control"] == "no-store"
    assert head.headers["x-content-type-options"] == "nosniff"
    assert head.headers["referrer-policy"] == "no-referrer"
    assert "filename*=UTF-8''" in head.headers["content-disposition"]
    assert len(posts) == 0

    get_resp = client.get(f"/download/{token}")
    assert get_resp.status_code == 200
    assert get_resp.content == payload
    assert get_resp.headers["content-disposition"] == head.headers["content-disposition"]
    assert len(posts) == 1


def test_expired_link_returns_410(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(downloads.time, "monotonic", lambda: clock[0])
    _setup_mocks(monkeypatch, b"content")

    client = TestClient(downloads.download_app)

    link1 = downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")
    token1 = _token_from_url(link1["download_url"])
    link2 = downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")
    token2 = _token_from_url(link2["download_url"])

    clock[0] += downloads.DOWNLOAD_LIFETIME + 1.0

    head = client.head(f"/download/{token1}")
    assert head.status_code == 410
    assert token1 not in head.text

    get_resp = client.get(f"/download/{token2}")
    assert get_resp.status_code == 410
    assert token2 not in get_resp.text


def test_file_size_changed_returns_409(monkeypatch):
    state, posts = _setup_mocks(monkeypatch, b"version 1")
    link = downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")
    token = _token_from_url(link["download_url"])

    state["content"] = b"version 2 is longer"
    client = TestClient(downloads.download_app)

    resp = client.get(f"/download/{token}")
    assert resp.status_code == 409
    assert resp.json() == {"error": "The file changed since the link was issued; ask for a new link"}
    assert token not in resp.text
    assert len(posts) == 0

    # Token was consumed on the failed attempt.
    assert client.get(f"/download/{token}").status_code == 410


def test_file_timemodified_changed_returns_409(monkeypatch):
    state, posts = _setup_mocks(monkeypatch, b"same size")
    link = downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")
    token = _token_from_url(link["download_url"])

    state["timemodified"] += 120
    client = TestClient(downloads.download_app)

    resp = client.get(f"/download/{token}")
    assert resp.status_code == 409
    assert resp.json() == {"error": "The file changed since the link was issued; ask for a new link"}
    assert token not in resp.text
    assert len(posts) == 0


def test_user_id_changed_returns_409(monkeypatch):
    state, posts = _setup_mocks(monkeypatch, b"private", userid=101)
    link = downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")
    token = _token_from_url(link["download_url"])

    state["userid"] = 202
    client = TestClient(downloads.download_app)

    resp = client.get(f"/download/{token}")
    assert resp.status_code == 409
    assert resp.json() == {"error": "The file changed since the link was issued; ask for a new link"}
    assert token not in resp.text
    assert len(posts) == 0
    assert client.get(f"/download/{token}").status_code == 410


def test_moodle_fetch_failure_returns_502_and_consumes_token(monkeypatch):
    _setup_mocks(monkeypatch, b"hello")
    link = downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")
    token = _token_from_url(link["download_url"])

    monkeypatch.setattr(
        files.requests,
        "post",
        Mock(side_effect=requests.ConnectionError("upstream down")),
    )
    client = TestClient(downloads.download_app)

    resp = client.get(f"/download/{token}")
    assert resp.status_code == 502
    assert "error" in resp.json()
    assert token not in resp.text

    # Consumed even though fetching failed.
    assert client.get(f"/download/{token}").status_code == 410


def test_unexpected_exception_returns_500_without_leaking_token(monkeypatch, caplog):
    _setup_mocks(monkeypatch, b"hello")
    link = downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")
    token = _token_from_url(link["download_url"])

    def boom(_tok):
        raise RuntimeError(f"internal failure with {token}")

    monkeypatch.setattr(downloads, "redeem", boom)
    client = TestClient(downloads.download_app)

    with caplog.at_level(logging.ERROR, logger="moodle-mcp"):
        resp = client.get(f"/download/{token}")

    assert resp.status_code == 500
    assert resp.json() == {"error": "Download failed"}
    assert token not in resp.text
    assert token not in caplog.text
    assert any("Download failed" in rec.message for rec in caplog.records)


def test_methods_and_paths_enforced(monkeypatch):
    _setup_mocks(monkeypatch, b"hello")
    link = downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")
    token = _token_from_url(link["download_url"])
    client = TestClient(downloads.download_app)

    post_resp = client.post(f"/download/{token}")
    assert post_resp.status_code == 405
    assert token not in post_resp.text

    put_resp = client.put(f"/download/{token}")
    assert put_resp.status_code == 405
    assert token not in put_resp.text

    assert client.get("/download/").status_code == 404
    extra = client.get(f"/download/{token}/extra")
    assert extra.status_code == 404
    assert token not in extra.text
    assert client.get("/other").status_code == 404


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://moodle-mcp.example.com",
        "http://localhost.evil.com",
        "http://127.0.0.1.evil.com",
        "ftp://moodle-mcp.example.com",
        "",
        "https://",
    ],
)
def test_non_https_base_url_refused(monkeypatch, bad_url):
    _setup_mocks(monkeypatch, b"hello")
    with pytest.raises(FileReadError, match="Downloads require HTTPS"):
        downloads.issue(42, 7, base_url=bad_url)


@pytest.mark.parametrize(
    "good_url",
    [
        "https://moodle-mcp.example.com",
        "https://moodle-mcp.example.com/",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
    ],
)
def test_valid_base_urls_allowed(monkeypatch, good_url):
    _setup_mocks(monkeypatch, b"hello")
    link = downloads.issue(42, 7, base_url=good_url)
    assert link["download_url"].startswith(good_url.rstrip("/") + "/download/")


def test_oversized_file_refused(monkeypatch):
    _setup_mocks(monkeypatch, b"x", filesize=files.MAX_FILE_BYTES + 1)
    with pytest.raises(FileReadError, match="25 MiB"):
        downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")


def test_max_outstanding_enforced_and_pruned_on_expiry(monkeypatch):
    clock = [5000.0]
    monkeypatch.setattr(downloads.time, "monotonic", lambda: clock[0])
    _setup_mocks(monkeypatch, b"hello")

    for _ in range(downloads.MAX_OUTSTANDING):
        downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")

    with pytest.raises(
        FileReadError,
        match="Too many outstanding download links; use or let some expire",
    ):
        downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")

    # Once grants expire, new links can be issued again.
    clock[0] += downloads.DOWNLOAD_LIFETIME + 1.0
    fresh = downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")
    assert fresh["download_url"].startswith("https://moodle-mcp.example.com/download/")


def test_clear_hook_empties_grants(monkeypatch):
    _setup_mocks(monkeypatch, b"hello")
    link = downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")
    token = _token_from_url(link["download_url"])

    moodle.clear_cache()

    client = TestClient(downloads.download_app)
    assert client.get(f"/download/{token}").status_code == 410


def test_issue_retries_once_when_find_fails_with_cache_enabled(monkeypatch):
    _setup_mocks(monkeypatch, b"hello")
    calls = []
    forgotten = []
    real_find = files._find

    def flaky_find(courseid, moduleid, filename, filepath):
        calls.append(1)
        if len(calls) == 1:
            raise FileReadError("stale cache")
        return real_find(courseid, moduleid, filename, filepath)

    monkeypatch.setattr(files, "_find", flaky_find)
    monkeypatch.setattr(files, "_forget_files", lambda cid: forgotten.append(cid))
    monkeypatch.setattr(files, "cache_enabled", lambda: True)

    link = downloads.issue(42, 7, base_url="https://moodle-mcp.example.com")
    assert link["filename"] == "notes.txt"
    assert len(calls) == 2
    assert forgotten == [42]


def test_serve_http_build_app_auth_bypass_and_tool_registration(monkeypatch, restore_mcp_tools):
    _setup_mocks(monkeypatch, b"downloaded via http", filename="report.docx")

    # Stdio server does not have download_course_file before build_app is called.
    before_names = [t.name for t in anyio.run(server.mcp.list_tools)]
    assert "download_course_file" not in before_names

    bearer = "b" * 32
    app = serve_http.build_app(bearer, "moodle-mcp.example.com", 8000)
    # Building a second time must not error or duplicate the tool.
    app2 = serve_http.build_app(bearer, "moodle-mcp.example.com", 8000)

    tools = anyio.run(server.mcp.list_tools)
    matching = [t for t in tools if t.name == "download_course_file"]
    assert len(matching) == 1
    assert matching[0].annotations is not None
    assert matching[0].annotations.read_only_hint is True
    assert matching[0].annotations.open_world_hint is True
    assert matching[0].annotations.idempotent_hint is False

    with TestClient(app) as client:
        # /mcp requires bearer auth.
        assert client.get("/mcp").status_code == 401
        assert client.post("/mcp").status_code == 401

        # /download/<bad> bypasses bearer auth and reaches download_app (410).
        bad = client.get("/download/not-a-real-token")
        assert bad.status_code == 410
        assert "not-a-real-token" not in bad.text

        # Similar or traversal-like paths still require bearer auth (401).
        assert client.get("/downloadx").status_code == 401
        assert client.get("/download").status_code == 401
        assert client.get("/mcp/../download").status_code == 401
        assert client.get("/mcp/..%2Fdownload/bad").status_code == 401

        # End-to-end: call the registered tool and download without bearer token.
        tool_fn = server.mcp._tool_manager.get_tool("download_course_file").fn
        link = tool_fn(42, 7)
        assert link["download_url"].startswith("https://moodle-mcp.example.com/download/")
        token = _token_from_url(link["download_url"])
        ok = client.get(f"/download/{token}")
        assert ok.status_code == 200
        assert ok.content == b"downloaded via http"

    with TestClient(app2) as client2:
        assert client2.get("/mcp").status_code == 401
        assert client2.get("/download/still-bad").status_code == 410
