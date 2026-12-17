from collections.abc import Callable
import copy
from enum import Enum
import hashlib
import json
import re
from pathlib import Path
import threading
import time

import requests
from glom import delete
from mcp.server.mcpserver.exceptions import ToolError

from . import autologin
from .logger import logger
from .utils import getenv

MOODLE_URL = getenv("MOODLE_URL")
TOKEN_FILE_ENV = "MOODLE_TOKEN_FILE"
DEFAULT_TOKEN_FILE = Path.home() / ".config" / "moodle-mcp" / "token.json"
LOGIN_HINT = "Run moodle-mcp-login to get a new token."
INVALID_TOKEN_CODES = {"invalidtoken", "invalidtokenexpired"}

_token_cache: tuple[str, float, str] | None = None

CACHE_ENV = "MOODLE_MCP_CACHE"
CACHE_MAX_ENTRIES = 512
_CACHE_DISABLED_VALUES = {"0", "false", "off"}

_cache_lock = threading.Lock()
_api_cache: dict[tuple[str, str, str], tuple[float, object]] = {}
_clear_hooks: list[Callable[[], None]] = []


class MoodleAPIError(ToolError):
    """Raised when the Moodle API returns an error response.

    A ToolError, so its message reaches the model; other exceptions are masked by the SDK.
    """

    def __init__(self, error_code: str, message: str, function: str):
        self.error_code = error_code
        self.message = message
        self.function = function
        super().__init__(f"Moodle API error [{error_code}] in {function}: {message}")


def token_file() -> Path:
    return Path(getenv(TOKEN_FILE_ENV) or DEFAULT_TOKEN_FILE).expanduser()


def get_token() -> str:
    """The web service token: MOODLE_TOKEN, else the file moodle-mcp-login writes.

    The file is re-read when it changes, so a new login takes effect without a restart.
    With automatic sign-in on, only the file is used, since that is where new tokens go.
    """
    global _token_cache
    token = None if autologin.enabled() else getenv("MOODLE_TOKEN")
    if token:
        return token
    path = token_file()
    try:
        mtime = path.stat().st_mtime
        if _token_cache and _token_cache[0] == str(path) and _token_cache[1] == mtime:
            return _token_cache[2]
        token = json.loads(path.read_text(encoding="utf-8")).get("token", "")
    except FileNotFoundError:
        raise MoodleAPIError("no_token", f"No Moodle token: set MOODLE_TOKEN or {TOKEN_FILE_ENV}. "
                             + LOGIN_HINT, "") from None
    except (OSError, ValueError, AttributeError):
        raise MoodleAPIError("no_token", f"Cannot read the token file {path}. " + LOGIN_HINT, "") from None
    if not token:
        raise MoodleAPIError("no_token", f"The token file {path} has no token. " + LOGIN_HINT, "")
    _token_cache = (str(path), mtime, token)
    return token


class APIFunction(Enum):
    core_calendar_get_calendar_upcoming_view = (
        "core_calendar_get_calendar_upcoming_view"
    )
    core_webservice_get_site_info = "core_webservice_get_site_info"
    core_enrol_get_users_courses = "core_enrol_get_users_courses"
    core_course_get_contents = "core_course_get_contents"
    mod_assign_get_assignments = "mod_assign_get_assignments"
    mod_assign_get_submission_status = "mod_assign_get_submission_status"
    gradereport_overview_get_course_grades = (
        "gradereport_overview_get_course_grades"
    )
    gradereport_user_get_grade_items = "gradereport_user_get_grade_items"
    gradereport_user_get_grades_table = "gradereport_user_get_grades_table"
    core_course_get_updates_since = "core_course_get_updates_since"
    mod_forum_get_forums_by_courses = "mod_forum_get_forums_by_courses"
    mod_forum_get_forum_discussions = "mod_forum_get_forum_discussions"
    core_completion_get_course_completion_status = (
        "core_completion_get_course_completion_status"
    )
    core_calendar_get_calendar_events = "core_calendar_get_calendar_events"
    mod_quiz_get_quizzes_by_courses = "mod_quiz_get_quizzes_by_courses"
    mod_quiz_get_quiz_access_information = "mod_quiz_get_quiz_access_information"
    mod_quiz_get_user_attempts = "mod_quiz_get_user_attempts"
    mod_quiz_get_user_best_grade = "mod_quiz_get_user_best_grade"
    mod_page_get_pages_by_courses = "mod_page_get_pages_by_courses"
    mod_lesson_get_lessons_by_courses = "mod_lesson_get_lessons_by_courses"
    mod_choice_get_choices_by_courses = "mod_choice_get_choices_by_courses"
    mod_feedback_get_feedbacks_by_courses = "mod_feedback_get_feedbacks_by_courses"
    mod_url_get_urls_by_courses = "mod_url_get_urls_by_courses"
    mod_resource_get_resources_by_courses = "mod_resource_get_resources_by_courses"
    mod_label_get_labels_by_courses = "mod_label_get_labels_by_courses"
    mod_book_get_books_by_courses = "mod_book_get_books_by_courses"
    mod_folder_get_folders_by_courses = "mod_folder_get_folders_by_courses"
    mod_glossary_get_glossaries_by_courses = "mod_glossary_get_glossaries_by_courses"
    mod_workshop_get_workshops_by_courses = "mod_workshop_get_workshops_by_courses"
    mod_h5pactivity_get_h5pactivities_by_courses = "mod_h5pactivity_get_h5pactivities_by_courses"
    mod_scorm_get_scorms_by_courses = "mod_scorm_get_scorms_by_courses"
    mod_data_get_databases_by_courses = "mod_data_get_databases_by_courses"
    mod_wiki_get_wikis_by_courses = "mod_wiki_get_wikis_by_courses"
    mod_survey_get_surveys_by_courses = "mod_survey_get_surveys_by_courses"
    mod_lti_get_ltis_by_courses = "mod_lti_get_ltis_by_courses"
    mod_chat_get_chats_by_courses = "mod_chat_get_chats_by_courses"
    mod_imscp_get_imscps_by_courses = "mod_imscp_get_imscps_by_courses"
    mod_bigbluebuttonbn_get_bigbluebuttonbns_by_courses = "mod_bigbluebuttonbn_get_bigbluebuttonbns_by_courses"


# Per-function in-process cache lifetimes in seconds (read-only calls only). Nothing refreshes the
# cache in the background, so lifetimes stay short: a new file, grade or assignment shows up within
# minutes, and the cache still spares Moodle the bursts of identical calls one question makes.
CACHE_TTL: dict[APIFunction, int] = {
    APIFunction.core_webservice_get_site_info: 21600,
    APIFunction.core_enrol_get_users_courses: 1800,
    APIFunction.core_course_get_contents: 300,
    APIFunction.mod_assign_get_assignments: 300,
    APIFunction.mod_assign_get_submission_status: 60,
    APIFunction.gradereport_overview_get_course_grades: 300,
    APIFunction.gradereport_user_get_grade_items: 300,
    APIFunction.core_calendar_get_calendar_upcoming_view: 300,
    APIFunction.mod_forum_get_forums_by_courses: 600,
    APIFunction.mod_forum_get_forum_discussions: 120,
    APIFunction.core_completion_get_course_completion_status: 300,
    APIFunction.mod_quiz_get_quizzes_by_courses: 600,
}


def cache_enabled() -> bool:
    """Whether in-process caching is enabled (disabled by MOODLE_MCP_CACHE=0/false/off)."""
    raw = getenv(CACHE_ENV)
    if raw is None:
        return True
    return raw.strip().lower() not in _CACHE_DISABLED_VALUES


def register_cache_clear(callback: Callable[[], None]) -> None:
    """Register a callback invoked by clear_cache()."""
    _clear_hooks.append(callback)


def clear_cache() -> None:
    """Clear the in-process Moodle API cache and any registered sub-caches."""
    with _cache_lock:
        _api_cache.clear()
    for hook in list(_clear_hooks):
        hook()


def forget(function: APIFunction, params: dict | None = None) -> None:
    """Drop the cached answers of one call, for every token, when they turned out to be stale."""
    serialized = json.dumps(params or {}, sort_keys=True, separators=(",", ":"), default=str)
    with _cache_lock:
        for key in [k for k in _api_cache if k[1] == function.value and k[2] == serialized]:
            del _api_cache[key]


def _cache_key(token: str, function: APIFunction, params: dict | None) -> tuple[str, str, str]:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    serialized = json.dumps(params or {}, sort_keys=True, separators=(",", ":"), default=str)
    return (token_hash, function.value, serialized)


def _cached_call(function: APIFunction, params: dict | None, token: str, timeout: float = 30):
    ttl = CACHE_TTL.get(function)
    if not ttl or not cache_enabled():
        return _call(function, params, token, timeout)

    key = _cache_key(token, function, params)
    now = time.monotonic()
    with _cache_lock:
        entry = _api_cache.get(key)
        if entry is not None:
            expires_at, cached = entry
            if now < expires_at:
                return copy.deepcopy(cached)
            del _api_cache[key]

    data = _call(function, params, token, timeout)

    now = time.monotonic()
    with _cache_lock:
        if key in _api_cache:
            del _api_cache[key]
        elif len(_api_cache) >= CACHE_MAX_ENTRIES:
            expired = [k for k, (exp, _) in _api_cache.items() if now >= exp]
            for k in expired:
                del _api_cache[k]
            while len(_api_cache) >= CACHE_MAX_ENTRIES:
                del _api_cache[next(iter(_api_cache))]
        _api_cache[key] = (now + ttl, copy.deepcopy(data))

    return copy.deepcopy(data)


# Fields not needed for specific API functions
# Using `glom` to extract fields not needed
DELETE_FIELDS = {
    APIFunction.core_calendar_get_calendar_upcoming_view: [
        "events.*.course.courseimage"
    ],
    APIFunction.core_course_get_contents: [
        "*.modules.*.modicon",
        "*.modules.*.modplural",
        "*.modules.*.onclick",
        "*.modules.*.afterlink",
        "*.modules.*.customdata",
        "*.modules.*.contents.*.filepath",
        "*.modules.*.contents.*.timecreated",
        "*.modules.*.contents.*.timemodified",
        "*.modules.*.contents.*.sortorder",
        "*.modules.*.contents.*.isexternalfile",
        "*.modules.*.contents.*.repositorytype",
        "*.modules.*.contents.*.userid",
        "*.modules.*.contents.*.author",
        "*.modules.*.contents.*.license",
        "*.modules.*.contents.*.mimetype",
        "*.modules.*.completiondata",
        "*.modules.*.contentsinfo",
    ],
    APIFunction.mod_assign_get_submission_status: [
        "lastattempt.submission.plugins",
        "feedback.plugins",
        "feedback.grade.grader",
    ],
    APIFunction.mod_forum_get_forum_discussions: [
        "discussions.*.messageinlinefiles",
        "discussions.*.attachments",
    ],
}


def format_moodle_array_params(key: str, values: list) -> dict:
    """Format a list of values as Moodle-style array parameters.

    e.g. format_moodle_array_params('courseids', [5, 10])
         -> {'courseids[0]': 5, 'courseids[1]': 10}
    """
    return {f"{key}[{i}]": v for i, v in enumerate(values)}


def _current_token() -> str:
    try:
        return get_token()
    except MoodleAPIError as e:
        if e.error_code == "no_token" and autologin.enabled():
            return autologin.refresh(None)
        raise


def get_moodle_api_data(
    function: APIFunction, params: dict = None, use_original_data=True, timeout: float = 30
):
    token = _current_token()
    try:
        data = _cached_call(function, params, token, timeout)
    except MoodleAPIError as e:
        if e.error_code not in INVALID_TOKEN_CODES or not autologin.enabled():
            raise
        data = _cached_call(function, params, autologin.refresh(token), timeout)

    if use_original_data:
        return data

    for field_path in DELETE_FIELDS.get(function, []):
        delete(data, field_path, ignore_missing=True)

    return data


def _call(function: APIFunction, params: dict | None, token: str, timeout: float = 30):
    query = {"wsfunction": function.value, "moodlewsrestformat": "json"}
    form = {"wstoken": token}
    if params:
        form.update(params)

    logger.info(
        f"Getting moodle data for `{function.value}`"
        f" with params: {list(params.keys()) if params else 'none'}"
    )

    try:
        # The token goes in the POST body, so it stays out of URLs and access logs.
        # Redirects are not followed: they could resend the form, token included.
        rsp = requests.post(MOODLE_URL, params=query, data=form, timeout=(10, timeout),
                            allow_redirects=False)
    except requests.RequestException as e:
        # Requests exceptions can contain the URL and token: report only the exception type.
        kind = type(e).__name__
        logger.error(f"Network error calling {function.value}: {kind}")
        hint = f" Moodle took over {timeout:g} s to answer." if isinstance(e, requests.Timeout) else ""
        raise MoodleAPIError("network_error", f"Network request failed ({kind}).{hint}",
                             function.value) from None

    if rsp.status_code != 200:
        logger.error(f"Moodle API HTTP error: {rsp.status_code} for {function.value}")
        raise MoodleAPIError(
            "http_error",
            f"HTTP {rsp.status_code}: {rsp.text[:200]}",
            function.value,
        )

    try:
        data = rsp.json()
    except ValueError:
        # A PHP error page or an empty body instead of JSON.
        kind = rsp.headers.get("Content-Type", "unknown type").split(";")[0]
        snippet = " ".join(re.sub(r"<[^>]+>", " ", rsp.text[:2000]).split())[:200]
        logger.error(f"Moodle API returned non-JSON for {function.value}: {kind}, {len(rsp.content)} bytes")
        raise MoodleAPIError("invalid_response", f"Moodle did not return JSON ({kind}, "
                             f"{len(rsp.content)} bytes): {snippet or 'empty body'}", function.value) from None

    # Moodle returns errors as JSON with 'errorcode' and 'message' fields
    if isinstance(data, dict) and "errorcode" in data:
        error_msg = data.get("message", "Unknown Moodle API error")
        error_code = data.get("errorcode", "unknown")
        logger.error(f"Moodle API error: [{error_code}] {error_msg}")
        if error_code in INVALID_TOKEN_CODES:
            error_msg = f"The Moodle token is invalid or has expired. {LOGIN_HINT}"
        raise MoodleAPIError(error_code, error_msg, function.value)

    return data
