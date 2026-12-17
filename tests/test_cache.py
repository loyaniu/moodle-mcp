"""Tests for the Moodle API TTL cache (moodle.py) and file byte LRU cache (files.py)."""

from unittest.mock import Mock

import pytest

from moodle_mcp import autologin, files, moodle
from moodle_mcp.moodle import APIFunction, MoodleAPIError


@pytest.fixture(autouse=True)
def file_cache_on(monkeypatch):
    """conftest.py turns the file byte cache off for other tests; these test it at its default."""
    monkeypatch.delenv(files.FILE_CACHE_MB_ENV, raising=False)


class FakeResponse:
    def __init__(self, body, status_code=200):
        self._body = body
        self.status_code = status_code
        self.text = str(body)
        self.content = self.text.encode("utf-8")
        self.headers = {"Content-Type": "application/json"}

    def json(self):
        return self._body


def make_file_response(body: bytes, content_type: str = "application/octet-stream", status: int = 200):
    rsp = Mock(status_code=status, headers={"Content-Type": content_type})
    rsp.iter_content.return_value = [body]
    rsp.__enter__ = Mock(return_value=rsp)
    rsp.__exit__ = Mock(return_value=False)
    return rsp


# --------------------------------------------------------------------------- Feature 1: API TTL cache


def test_second_identical_call_uses_cache(monkeypatch):
    calls = []

    def post(url, params=None, data=None, **kwargs):
        calls.append((params, data))
        return FakeResponse([{"id": 1, "name": "Week 1", "modules": []}])

    monkeypatch.setattr(moodle, "get_token", lambda: "token-1")
    monkeypatch.setattr(moodle.requests, "post", post)

    first = moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"courseid": 10, "extra": 2})
    second = moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"extra": 2, "courseid": 10})

    assert first == second
    assert len(calls) == 1


def test_different_params_miss(monkeypatch):
    calls = []

    def post(url, params=None, data=None, **kwargs):
        calls.append(data["courseid"])
        return FakeResponse([{"courseid": data["courseid"]}])

    monkeypatch.setattr(moodle, "get_token", lambda: "token-1")
    monkeypatch.setattr(moodle.requests, "post", post)

    r1 = moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"courseid": 1})
    r2 = moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"courseid": 2})

    assert r1 != r2
    assert calls == [1, 2]


def test_different_token_misses(monkeypatch):
    calls = []
    current_token = ["token-a"]

    def post(url, params=None, data=None, **kwargs):
        calls.append(data["wstoken"])
        return FakeResponse({"userid": 42, "token_seen": data["wstoken"]})

    monkeypatch.setattr(moodle, "get_token", lambda: current_token[0])
    monkeypatch.setattr(moodle.requests, "post", post)

    r1 = moodle.get_moodle_api_data(APIFunction.core_webservice_get_site_info)
    current_token[0] = "token-b"
    r2 = moodle.get_moodle_api_data(APIFunction.core_webservice_get_site_info)

    assert r1["token_seen"] == "token-a"
    assert r2["token_seen"] == "token-b"
    assert len(calls) == 2


def test_autologin_token_swap_caches_under_refreshed_token(monkeypatch):
    calls = []
    current_token = ["expired-token"]

    def post(url, params=None, data=None, **kwargs):
        calls.append(data["wstoken"])
        if data["wstoken"] == "expired-token":
            return FakeResponse({"errorcode": "invalidtoken", "message": "Invalid token"})
        return FakeResponse({"userid": 42})

    def refresh(stale):
        assert stale == "expired-token"
        current_token[0] = "fresh-token"
        return "fresh-token"

    monkeypatch.setattr(moodle, "get_token", lambda: current_token[0])
    monkeypatch.setattr(autologin, "enabled", lambda: True)
    monkeypatch.setattr(autologin, "refresh", refresh)
    monkeypatch.setattr(moodle.requests, "post", post)

    assert moodle.get_moodle_api_data(APIFunction.core_webservice_get_site_info) == {"userid": 42}
    assert moodle.get_moodle_api_data(APIFunction.core_webservice_get_site_info) == {"userid": 42}
    assert calls == ["expired-token", "fresh-token"]


def test_error_response_is_not_cached(monkeypatch):
    calls = []

    def post(url, params=None, data=None, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return FakeResponse({"errorcode": "accessexception", "message": "Temporary failure"})
        return FakeResponse([{"id": 1}])

    monkeypatch.setattr(moodle, "get_token", lambda: "token-1")
    monkeypatch.setattr(moodle.requests, "post", post)

    with pytest.raises(MoodleAPIError):
        moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"courseid": 1})

    result = moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"courseid": 1})
    assert result == [{"id": 1}]
    assert len(calls) == 2


def test_uncached_function_always_hits_http(monkeypatch):
    calls = []

    def post(url, params=None, data=None, **kwargs):
        calls.append(1)
        return FakeResponse({"instances": [], "warnings": []})

    monkeypatch.setattr(moodle, "get_token", lambda: "token-1")
    monkeypatch.setattr(moodle.requests, "post", post)

    moodle.get_moodle_api_data(APIFunction.core_course_get_updates_since, {"courseid": 1, "since": 0})
    moodle.get_moodle_api_data(APIFunction.core_course_get_updates_since, {"courseid": 1, "since": 0})

    assert len(calls) == 2


def test_mutating_returned_result_does_not_affect_cache(monkeypatch):
    calls = []

    def post(url, params=None, data=None, **kwargs):
        calls.append(1)
        return FakeResponse([{"modules": [{"id": 1, "modicon": "icon.svg", "name": "HW1"}]}])

    monkeypatch.setattr(moodle, "get_token", lambda: "token-1")
    monkeypatch.setattr(moodle.requests, "post", post)

    first = moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"courseid": 5})
    first[0]["modules"][0]["name"] = "MUTATED"
    first.append({"extra": True})

    # Also ensure DELETE_FIELDS with use_original_data=False does not mutate the cached copy.
    stripped = moodle.get_moodle_api_data(
        APIFunction.core_course_get_contents, {"courseid": 5}, use_original_data=False
    )
    assert "modicon" not in stripped[0]["modules"][0]

    third = moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"courseid": 5})
    assert third == [{"modules": [{"id": 1, "modicon": "icon.svg", "name": "HW1"}]}]
    assert len(calls) == 1


@pytest.mark.parametrize("flag", ["0", "false", "FALSE", "off", "OFF"])
def test_env_disables_api_cache(monkeypatch, flag):
    calls = []

    def post(url, params=None, data=None, **kwargs):
        calls.append(1)
        return FakeResponse([{"id": len(calls)}])

    monkeypatch.setenv("MOODLE_MCP_CACHE", flag)
    monkeypatch.setattr(moodle, "get_token", lambda: "token-1")
    monkeypatch.setattr(moodle.requests, "post", post)

    first = moodle.get_moodle_api_data(APIFunction.core_enrol_get_users_courses, {"userid": 1})
    second = moodle.get_moodle_api_data(APIFunction.core_enrol_get_users_courses, {"userid": 1})

    assert first == [{"id": 1}]
    assert second == [{"id": 2}]
    assert len(calls) == 2


def test_expired_entry_refetches(monkeypatch):
    clock = [1000.0]
    calls = []

    def post(url, params=None, data=None, **kwargs):
        calls.append(1)
        return FakeResponse({"attempt": len(calls)})

    monkeypatch.setattr(moodle.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(moodle, "get_token", lambda: "token-1")
    monkeypatch.setattr(moodle.requests, "post", post)

    first = moodle.get_moodle_api_data(APIFunction.mod_assign_get_submission_status, {"assignid": 7})
    ttl = moodle.CACHE_TTL[APIFunction.mod_assign_get_submission_status]
    clock[0] += ttl - 1.0
    second = moodle.get_moodle_api_data(APIFunction.mod_assign_get_submission_status, {"assignid": 7})
    clock[0] += 2.0  # past the TTL
    third = moodle.get_moodle_api_data(APIFunction.mod_assign_get_submission_status, {"assignid": 7})

    assert first == {"attempt": 1}
    assert second == {"attempt": 1}
    assert third == {"attempt": 2}
    assert len(calls) == 2


def test_bounded_cache_evicts_expired_then_oldest(monkeypatch):
    clock = [1000.0]
    calls = []

    def post(url, params=None, data=None, **kwargs):
        calls.append((params["wsfunction"], data.get("assignid") or data.get("courseid")))
        return FakeResponse({"n": len(calls)})

    monkeypatch.setattr(moodle.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(moodle, "get_token", lambda: "token-1")
    monkeypatch.setattr(moodle.requests, "post", post)

    # Fill 1 short-lived entry (120 s) + 511 long-lived entries (3600 s) = 512 total.
    moodle.get_moodle_api_data(APIFunction.mod_assign_get_submission_status, {"assignid": 1})
    for cid in range(1, moodle.CACHE_MAX_ENTRIES):
        moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"courseid": cid})

    assert len(moodle._api_cache) == moodle.CACHE_MAX_ENTRIES

    # Advance past 120 s so the short-lived entry expires, then insert a new long-lived entry.
    clock[0] += 150.0
    moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"courseid": 9999})
    assert len(moodle._api_cache) == moodle.CACHE_MAX_ENTRIES

    # courseid=1 was NOT evicted because the expired assignid=1 entry was evicted first.
    before = len(calls)
    moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"courseid": 1})
    assert len(calls) == before

    # Now all 512 entries are unexpired; adding one more evicts the oldest inserted (courseid=1).
    moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"courseid": 10000})
    assert len(moodle._api_cache) == moodle.CACHE_MAX_ENTRIES

    before = len(calls)
    moodle.get_moodle_api_data(APIFunction.core_course_get_contents, {"courseid": 1})
    assert len(calls) == before + 1


# --------------------------------------------------------------------------- Feature 2: file byte cache


def _setup_file_mocks(monkeypatch, content: bytes, *, filename: str = "notes.txt",
                      timemodified: int = 1700000000, fileurl: str | None = None,
                      token_ref: list[str] | None = None):
    url = fileurl or f"https://moodle.example/webservice/pluginfile.php/42/{filename}"
    token_box = token_ref if token_ref is not None else ["file-token"]
    state = {"timemodified": timemodified, "fileurl": url, "content": content}
    posts = []

    def fake_api(function, params=None, **kwargs):
        if function == APIFunction.core_course_get_contents:
            return [{
                "name": "Week 1",
                "modules": [{
                    "id": 7,
                    "name": "Lecture",
                    "contents": [{
                        "type": "file",
                        "filename": filename,
                        "filepath": "/",
                        "filesize": len(state["content"]),
                        "mimetype": "text/plain",
                        "timemodified": state["timemodified"],
                        "fileurl": state["fileurl"],
                    }],
                }],
            }]
        return {"courses": []}

    def fake_post(req_url, **kwargs):
        posts.append((req_url, kwargs.get("data")))
        return make_file_response(state["content"], "text/plain")

    monkeypatch.setattr(files, "MOODLE_URL", "https://moodle.example/webservice/rest/server.php")
    monkeypatch.setattr(files, "get_token", lambda: token_box[0])
    monkeypatch.setattr(files, "get_moodle_api_data", fake_api)
    monkeypatch.setattr(files.requests, "post", fake_post)
    return state, posts, token_box


def test_file_cache_two_reads_fetch_once(monkeypatch):
    data = ("line\n" * 500).encode("utf-8")
    _, posts, _ = _setup_file_mocks(monkeypatch, data)

    [first] = files.read_course_file(42, 7, max_chars=1000)
    [second] = files.read_course_file(42, 7, offset=1000, max_chars=1000)

    assert "Characters 0-1000" in first
    assert "Characters 1000-2000" in second
    assert len(posts) == 1


def test_file_cache_changed_timemodified_refetches(monkeypatch):
    state, posts, _ = _setup_file_mocks(monkeypatch, b"version one")

    [first] = files.read_course_file(42, 7)
    assert "version one" in first
    assert len(posts) == 1

    state["timemodified"] += 60
    state["content"] = b"version two"
    [second] = files.read_course_file(42, 7)
    assert "version two" in second
    assert len(posts) == 2


def test_file_cache_token_change_and_query_stripping(monkeypatch):
    state, posts, token_box = _setup_file_mocks(
        monkeypatch,
        b"hello world",
        fileurl="https://moodle.example/webservice/pluginfile.php/42/notes.txt?forcedownload=1",
    )

    files.read_course_file(42, 7)
    state["fileurl"] = "https://moodle.example/webservice/pluginfile.php/42/notes.txt?forcedownload=0"
    files.read_course_file(42, 7)
    assert len(posts) == 1  # query string ignored in cache key

    token_box[0] = "other-token"
    files.read_course_file(42, 7)
    assert len(posts) == 2  # different token misses


@pytest.mark.parametrize("env_name,env_val", [("MOODLE_MCP_CACHE", "0"), ("MOODLE_MCP_FILE_CACHE_MB", "0")])
def test_file_cache_disabled_by_env(monkeypatch, env_name, env_val):
    monkeypatch.setenv(env_name, env_val)
    _, posts, _ = _setup_file_mocks(monkeypatch, b"hello")

    files.read_course_file(42, 7)
    files.read_course_file(42, 7)
    assert len(posts) == 2


def test_file_cache_skips_files_larger_than_quarter_budget(monkeypatch):
    # Budget = 0.01 MiB (~10485 bytes); quarter ~2621 bytes.
    monkeypatch.setenv("MOODLE_MCP_FILE_CACHE_MB", "0.01")
    _, posts_big, _ = _setup_file_mocks(monkeypatch, b"a" * 3000, filename="big.txt")
    files.read_course_file(42, 7)
    files.read_course_file(42, 7)
    assert len(posts_big) == 2

    _, posts_small, _ = _setup_file_mocks(monkeypatch, b"b" * 1000, filename="small.txt")
    files.read_course_file(42, 7)
    files.read_course_file(42, 7)
    assert len(posts_small) == 1


def test_file_cache_expires_after_ttl(monkeypatch):
    clock = [2000.0]
    monkeypatch.setattr(files.time, "monotonic", lambda: clock[0])
    _, posts, _ = _setup_file_mocks(monkeypatch, b"cached bytes")

    files.read_course_file(42, 7)
    clock[0] += 599.0
    files.read_course_file(42, 7)
    assert len(posts) == 1

    clock[0] += 2.0  # past 600 s TTL
    files.read_course_file(42, 7)
    assert len(posts) == 2


def test_moodle_clear_cache_clears_file_cache(monkeypatch):
    _, posts, _ = _setup_file_mocks(monkeypatch, b"some text")

    files.read_course_file(42, 7)
    moodle.clear_cache()
    files.read_course_file(42, 7)
    assert len(posts) == 2


# --------------------------------------------------------------------------- stale file list


def test_replaced_file_is_read_although_the_file_list_was_cached(monkeypatch):
    """A teacher replaces a file while its course listing is cached: the read looks again once."""
    current = {"body": b"old version\n"}
    rest_calls, file_calls = [], []

    def contents():
        return [{"name": "Week 1", "modules": [{"id": 7, "name": "Lecture", "contents": [{
            "type": "file", "filename": "notes.txt", "filepath": "/", "mimetype": "text/plain",
            "filesize": len(current["body"]), "timemodified": 1700000000 + len(current["body"]),
            "fileurl": "https://moodle.example/webservice/pluginfile.php/42/notes.txt"}]}]}]

    def post(url, params=None, data=None, **kwargs):
        if url == REST_URL:
            rest_calls.append(params["wsfunction"])
            if params["wsfunction"] == APIFunction.core_course_get_contents.value:
                return FakeResponse(contents())
            return FakeResponse({"courses": []})
        file_calls.append(url)
        return make_file_response(current["body"], "text/plain")

    REST_URL = "https://moodle.example/webservice/rest/server.php"
    # The byte cache is keyed by the listed size and time, so it would serve the old file just as
    # consistently as the cached listing does; turn it off to reach the fetch that fails.
    monkeypatch.setenv(files.FILE_CACHE_MB_ENV, "0")
    monkeypatch.setattr(moodle, "MOODLE_URL", REST_URL)
    monkeypatch.setattr(files, "MOODLE_URL", REST_URL)
    monkeypatch.setattr(moodle, "get_token", lambda: "token-1")
    monkeypatch.setattr(files, "get_token", lambda: "token-1")
    monkeypatch.setattr(moodle.requests, "post", post)

    [first] = files.read_course_file(42, 7)
    assert "old version" in first
    current["body"] = b"the new, longer version\n"
    [second] = files.read_course_file(42, 7)
    assert "the new, longer version" in second
    assert rest_calls.count(APIFunction.core_course_get_contents.value) == 2
    assert len(file_calls) == 3  # old file, the stale attempt with the old size, the new file
