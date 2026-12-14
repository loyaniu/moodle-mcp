"""get_grades for one course: Moodle's real field shapes, the fallback report, and readable errors."""

import asyncio

import pytest
import requests

from moodle_mcp import api, moodle
from moodle_mcp.moodle import APIFunction, MoodleAPIError

COURSE = 20878

# Shaped like gradereport_user_get_grade_items: the course total has a null itemname,
# an ungraded manual item has no gradeformatted, feedback is HTML.
GRADE_ITEMS = {"usergrades": [{"courseid": COURSE, "userid": 42, "gradeitems": [
    {"id": 1, "itemname": "期中報告", "itemtype": "mod", "itemmodule": "assign",
     "gradeformatted": "85.00", "graderaw": 85.0, "rangeformatted": "0&ndash;100",
     "percentageformatted": "85.00 %", "weightformatted": "40.00 %", "feedback": "<p>做得<b>很好</b></p>"},
    {"id": 2, "itemname": "出席", "itemtype": "manual", "gradeformatted": "", "graderaw": 12.5,
     "rangeformatted": "0–20", "percentageformatted": "", "weightformatted": "20.00 %", "feedback": ""},
    {"id": 3, "itemname": None, "itemtype": "course", "gradeformatted": "180.00", "graderaw": 180.0,
     "rangeformatted": "0–300", "percentageformatted": "60.00 %", "weightformatted": None, "feedback": None},
]}], "warnings": []}

# Shaped like gradereport_user_get_grades_table: cells are {"class", "content" (HTML), ...}.
GRADES_TABLE = {"tables": [{"courseid": COURSE, "userid": 42, "maxdepth": 2, "tabledata": [
    {"itemname": {"class": "level1 column-itemname", "colspan": 7, "content": "性別與法律", "celltype": "th"},
     "leader": {"class": "level1", "rowspan": 3}},
    {"itemname": {"class": "level2 item column-itemname", "content":
                  '<a class="gradeitemheader" href="https://m/mod/assign/view.php?id=9">期中報告</a>'},
     "weight": {"content": "40.00 %"}, "grade": {"content": "85.00"}, "range": {"content": "0&ndash;100"},
     "percentage": {"content": "85.00 %"}, "feedback": {"content": "<p>做得很好</p>"}},
    {"itemname": {"class": "level1 baggt column-itemname", "content": "課程總分"},
     "weight": {"content": "-"}, "grade": {"content": "180.00"}, "range": {"content": "0&ndash;300"},
     "percentage": {"content": "60.00 %"}, "feedback": {"content": ""}},
    {"spacer": {"class": "spacer", "colspan": 7, "content": ""}},
]}], "warnings": []}


@pytest.fixture
def fake(monkeypatch):
    responses, calls = {}, []

    def call(function, params=None, use_original_data=True, timeout=30):
        calls.append((function, timeout))
        response = responses[function]
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(api, "get_moodle_api_data", call)
    monkeypatch.setattr(api, "_get_user_id", lambda: 42)
    monkeypatch.setattr(api, "to_json_file", lambda *a, **k: None)
    return responses, calls


def test_grade_items_with_null_names_and_raw_numbers(fake):
    responses, calls = fake
    responses[APIFunction.gradereport_user_get_grade_items] = GRADE_ITEMS
    items = api.get_grades(COURSE)
    assert items[0] == {"itemname": "期中報告", "itemtype": "mod", "grade": "85.00", "range": "0–100",
                        "percentage": "85.00 %", "weight": "40.00 %", "feedback": "做得很好"}
    assert items[1]["grade"] == "12.50" and items[1]["percentage"] is None and items[1]["feedback"] is None
    assert items[2]["itemname"] == "Course total" and items[2]["grade"] == "180.00"
    assert calls == [(APIFunction.gradereport_user_get_grade_items, api.GRADE_TIMEOUT)]


def test_the_tool_output_validates(fake, monkeypatch):
    from moodle_mcp.server import mcp
    responses, _ = fake
    responses[APIFunction.gradereport_user_get_grade_items] = GRADE_ITEMS
    result = asyncio.run(mcp.call_tool("get_grades", {"courseid": COURSE}))
    assert not result.is_error and "Course total" in result.content[2].text


@pytest.mark.parametrize("code", ["network_error", "http_error", "invalid_response"])
def test_falls_back_to_the_grades_table(fake, code):
    responses, calls = fake
    responses[APIFunction.gradereport_user_get_grade_items] = MoodleAPIError(code, "x", "f")
    responses[APIFunction.gradereport_user_get_grades_table] = GRADES_TABLE
    items = api.get_grades(COURSE)
    assert [i["itemname"] for i in items] == ["期中報告", "課程總分"]
    assert items[0] == {"itemname": "期中報告", "itemtype": "mod", "grade": "85.00", "range": "0–100",
                        "percentage": "85.00 %", "weight": "40.00 %", "feedback": "做得很好"}
    assert items[1]["feedback"] is None and items[1]["itemtype"] is None
    assert [f for f, _ in calls] == [APIFunction.gradereport_user_get_grade_items,
                                     APIFunction.gradereport_user_get_grades_table]


def test_permission_errors_are_not_hidden_by_the_fallback(fake):
    responses, calls = fake
    responses[APIFunction.gradereport_user_get_grade_items] = MoodleAPIError(
        "nopermissions", "Sorry, but you do not currently have permissions", "f")
    with pytest.raises(MoodleAPIError, match="permissions"):
        api.get_grades(COURSE)
    assert len(calls) == 1


class Response:
    def __init__(self, text, status=200, ctype="text/html"):
        self.text, self.content, self.status_code = text, text.encode(), status
        self.headers = {"Content-Type": ctype}

    def json(self):
        import json
        return json.loads(self.text)


def test_timeouts_name_the_cause_without_leaking_the_token(monkeypatch):
    def post(url, **kwargs):
        raise requests.ReadTimeout(f"read timed out for {url}?wstoken={kwargs['data']['wstoken']}")
    monkeypatch.setattr(moodle.requests, "post", post)
    with pytest.raises(MoodleAPIError) as caught:
        moodle._call(APIFunction.gradereport_user_get_grade_items, {}, "secret-token", timeout=60)
    assert "ReadTimeout" in str(caught.value) and "60 s" in str(caught.value)
    assert "secret-token" not in str(caught.value)


def test_non_json_answers_become_readable_errors(monkeypatch):
    page = "<html><body><h1>Error</h1><p>Allowed memory size exhausted</p></body></html>"
    monkeypatch.setattr(moodle.requests, "post", lambda url, **kwargs: Response(page))
    with pytest.raises(MoodleAPIError) as caught:
        moodle._call(APIFunction.gradereport_user_get_grade_items, {}, "secret-token")
    assert caught.value.error_code == "invalid_response"
    assert "text/html" in str(caught.value) and "Allowed memory size exhausted" in str(caught.value)
