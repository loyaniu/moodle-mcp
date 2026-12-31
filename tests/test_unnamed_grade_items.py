import asyncio
from types import SimpleNamespace

import pytest

from moodle_mcp import api, moodle
from moodle_mcp.server import mcp


def item(itemtype, itemname):
    return {"itemtype": itemtype, "itemname": itemname, "gradeformatted": "85.00",
            "percentageformatted": "85.00 %", "feedback": ""}


@pytest.fixture
def report(monkeypatch):
    items = [item("mod", "Lab 1"), item("category", None), item("course", None), item("manual", None)]

    def get(url, params, **kw):
        result = {
            "core_webservice_get_site_info": {"userid": 3},
            "gradereport_user_get_grade_items": {"usergrades": [{"userid": 3, "courseid": 7, "gradeitems": items}]},
        }[params["wsfunction"]]
        return SimpleNamespace(status_code=200, json=lambda: result)

    monkeypatch.setattr(moodle.requests, "get", get)
    monkeypatch.setattr(api, "_user_id_cache", None)


def test_unnamed_totals_do_not_fail_the_course_report(report):
    result = asyncio.run(mcp.call_tool("get_grades", {"courseid": 7}))
    rows = result.structured_content["result"]
    assert [row["itemname"] for row in rows] == ["Lab 1", "Category total", "Course total", ""]
    assert {row["grade"] for row in rows} == {"85.00"}
