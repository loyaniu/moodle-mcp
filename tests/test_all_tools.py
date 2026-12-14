"""Every tool, called through the MCP server against a fake Moodle shaped like moodle2.

The first test only checks that each tool runs and its output validates; the others pin
down the problems found when each tool was run against the real site.
"""

import asyncio
import json
import re

import pytest

import fake_moodle as fake
from moodle_mcp import activities, api, files
from moodle_mcp.server import mcp

CALLS = {
    "get_upcoming_events": {}, "get_my_courses": {}, "get_course_content": {"courseid": fake.CALC},
    "get_activity_details": {"courseid": fake.CALC, "moduleid": 376621},
    "get_assignments": {}, "get_assignment_status": {"assignid": 58253}, "get_upcoming_deadlines": {},
    "get_grades": {}, "search_course_materials": {"query": "Chapter 6"}, "semester_dashboard": {},
    "get_actionable_tasks": {}, "get_overdue_assignments": {}, "get_recent_activity": {},
    "get_course_announcements": {}, "get_course_health": {"courseid": fake.CALC},
    "get_course_progress": {}, "get_study_load": {}, "daily_briefing": {}, "weekly_review": {},
    "ask_moodle": {"question": "微積分期末考是什麼時候？"}, "analyze_assignment": {"assignid": 58753},
    "extract_assignment_requirements": {"assignid": 58753}, "find_relevant_materials": {"assignid": 58253},
    "decompose_task": {"assignid": 58753}, "create_implementation_plan": {"assignid": 58253},
    "list_course_files": {"courseid": fake.CALC},
    "read_course_file": {"courseid": fake.CALC, "moduleid": 380217},
}


class Response:
    status_code = 200
    headers = {"Content-Type": "application/pdf"}

    def __init__(self, body):
        self.body = body

    def iter_content(self, chunk_size=65536):
        yield self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture(autouse=True)
def moodle(monkeypatch):
    def call(function, params=None, use_original_data=True, timeout=30):
        return fake.respond(function, params)

    for module in (api, activities, files):
        monkeypatch.setattr(module, "get_moodle_api_data", call)
    monkeypatch.setattr(api, "to_json_file", lambda *a, **k: None)
    monkeypatch.setattr(api, "_user_id_cache", None, raising=False)
    monkeypatch.setattr(files, "get_token", lambda: "t")
    monkeypatch.setattr(files, "MOODLE_URL", "https://m/webservice/rest/server.php")
    from test_files import make_pdf
    body = make_pdf(["Slides for 2026-12-07"])
    monkeypatch.setattr(files.requests, "post", lambda *a, **k: Response(body))
    for section in fake.CONTENTS[fake.CALC]:
        for item in section["modules"]:
            for content in item.get("contents") or []:
                content["filesize"] = len(body)
    for assign in fake.ASSIGNMENTS[fake.CALC]:
        for attachment in assign.get("introattachments") or []:
            attachment["filesize"] = len(body)


def run(name, arguments=None):
    result = asyncio.run(mcp.call_tool(name, CALLS[name] if arguments is None else arguments))
    texts = [c.text for c in result.content if getattr(c, "type", "") == "text"]
    data = result.structured_content
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]
    return data, "\n".join(texts)


def test_the_harness_covers_every_tool():
    tools = {t.name for t in asyncio.run(mcp.list_tools())}
    assert tools == set(CALLS)


@pytest.mark.parametrize("name", sorted(CALLS))
def test_every_tool_runs_and_validates(name):
    run(name)


def iso_times(text):
    return re.findall(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}([+-]\d{2}:\d{2}|Z)", text)


def test_times_are_in_the_local_time_zone():
    _, text = run("get_upcoming_deadlines")
    offsets = set(iso_times(text))
    assert offsets == {"+08:00"}


def test_recent_activity_names_the_activity_and_when_it_changed():
    data, _ = run("get_recent_activity")
    assert [a["description"] for a in data] == [
        "HW4 (assign): grades changed",
        "Slides for 20261207 (resource): file updated, settings changed",
        "公告 (forum): new or changed discussions (time not given by Moodle)",
    ]
    assert data[-1]["timestamp"] == 0 and data[-1]["timestamp_formatted"] is None
    assert data[0]["timestamp"] == fake.NOW - 2 * fake.DAY
    assert data[0]["url"] == "https://m/mod/assign/view.php?id=376616"


def test_course_health_has_progress_grade_and_last_activity():
    data, _ = run("get_course_health")
    assert data["progress"] == 66.7  # 2 of 3 tracked activities complete
    assert data["grade"] == "38.25"
    assert data["last_activity"] is not None
    assert data["unsubmitted_count"] == 3 and data["overdue_count"] == 1


def test_dashboard_has_progress_and_course_grades():
    data, _ = run("semester_dashboard")
    calc = next(c for c in data["courses"] if c["id"] == fake.CALC)
    assert calc["progress"] == 66.7 and calc["grade"] == "38.25"


def test_grade_only_assignments_are_not_tasks():
    data, _ = run("get_actionable_tasks")
    names = {t["name"]: t["urgency"] for t in data}
    assert "小考1個人成績" not in names
    assert names["HW4"] == "recently_graded" and "HW1" not in names  # graded 75 days ago
    assert names["Lab11"] == "overdue" and names["HW5"] == "due_soon"
    overdue, _ = run("get_overdue_assignments")
    assert [o["name"] for o in overdue] == ["Lab11"]


def test_progress_skips_grade_only_assignments():
    data, _ = run("get_course_progress")
    discrete = next(p for p in data if p["courseid"] == fake.DISCRETE)
    assert discrete["total_activities"] == 0 and discrete["progress_percentage"] is None


def test_weekly_review_counts_this_weeks_grading_only():
    data, _ = run("weekly_review")
    assert data["graded_count"] in (0, 1)  # only HW4 was graded in the last 7 days


def test_study_load_starts_this_week():
    data, _ = run("get_study_load")
    starts = [w["week_start"] for w in data["weeks"]]
    assert starts == sorted(starts) and len(starts) >= 1
    assert all(w["assignment_count"] for w in data["weeks"])
    from moodle_mcp.timeutil import week_bounds
    this_monday = week_bounds()[0].date().isoformat()
    assert starts[0] >= this_monday


def test_text_fields_are_text_not_html():
    for name, field in [("get_assignments", "intro"), ("get_upcoming_events", "description"),
                        ("get_upcoming_events", "formattedtime"), ("get_course_announcements", "message")]:
        data, _ = run(name)
        for item in data:
            assert "<" not in (item[field] or "").replace("<作業編號>", ""), (name, field, item[field])
            assert "&amp;" not in (item[field] or "") and "&lt;" not in (item[field] or "")
    announcements, _ = run("get_course_announcements")
    assert "學號_HW<作業編號>.pdf" in announcements[0]["message"]
    assignments, _ = run("get_assignments")
    hw4 = next(a for a in assignments if a["name"] == "HW4")
    assert hw4["intro"] == "Due date: Dec. 4　繳交期限：\n\nTotal: 4 pts　總分：4 分"


def test_chinese_requirements_are_split_and_classified():
    data, _ = run("extract_assignment_requirements")
    texts = [r["requirement"] for r in data["requirements"]]
    assert len(texts) >= 8
    assert any("僅接受 PDF" in t for t in data["constraints"] + data["deliverables"]
               + [r["requirement"] for r in data["requirements"] if r["category"] == "format"])
    assert any("嚴禁抄襲" in r["requirement"] and r["priority"] == "must" for r in data["requirements"])
    assert any("佔分" in t for t in data["evaluation_criteria"])
    assert "Complete the assignment as described" not in data["deliverables"]


def test_materials_come_from_around_the_assignment():
    data, _ = run("find_relevant_materials")
    titles = [m["title"] for m in data["course_content_items"]]
    assert titles[:2] == ["Slides for 20261207", "Bilingual Terminology (Chapter 6 Integrals)"]
    assert "HW5" not in titles and "公告" not in titles


def test_plan_deadline_wording_matches_the_days_left():
    data, _ = run("create_implementation_plan")
    assert data["days_remaining"] in (1, 2)
    assert not any("less than 1 day" in r for r in data["risk_factors"])
    assert "Slides for 20261207" in data["steps"][1]["resources"]


def test_ask_moodle_finds_the_exam_in_chinese():
    data, _ = run("ask_moodle")
    blob = json.dumps(data, ensure_ascii=False)
    assert "Final Exam." in blob and "2026/12/21" in blob
    assert "exams" in data["data_sources"]


def test_a_dead_connection_is_reported_not_hidden(monkeypatch):
    from moodle_mcp.moodle import MoodleAPIError

    def call(function, params=None, use_original_data=True, timeout=30):
        if getattr(function, "value", function) == "mod_assign_get_submission_status":
            raise MoodleAPIError("network_error", "Network request failed (ConnectTimeout).", "x")
        return fake.respond(function, params)

    monkeypatch.setattr(api, "get_moodle_api_data", call)
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="Network request failed"):
        asyncio.run(mcp.call_tool("get_actionable_tasks", {}))


def test_one_off_limits_assignment_does_not_break_the_rest(monkeypatch):
    from moodle_mcp.moodle import MoodleAPIError

    def call(function, params=None, use_original_data=True, timeout=30):
        if getattr(function, "value", function) == "mod_assign_get_submission_status" and params["assignid"] == "58306":
            raise MoodleAPIError("nopermissions", "Sorry, but you do not currently have permissions", "x")
        return fake.respond(function, params)

    monkeypatch.setattr(api, "get_moodle_api_data", call)
    data, _ = run("get_actionable_tasks")
    assert {t["name"] for t in data} == {"HW4", "HW5", "期末報告"}


def test_names_are_unescaped():
    sections, _ = run("get_course_content")
    names = [m["name"] for section in sections for m in section["modules"]]
    assert "Quiz & Solution" in names
    files_listed, _ = run("list_course_files")
    assert "Quiz & Solution" in [f["module"] for f in files_listed]


def test_requirement_labels_decide_the_category():
    data, _ = run("extract_assignment_requirements")
    by_text = {r["requirement"]: r["category"] for r in data["requirements"]}
    deadline = next(t for t in by_text if t.startswith("繳交期限"))
    assert by_text[deadline] == "deadline" and deadline in data["deadlines"]
    assert by_text[next(t for t in by_text if t.startswith("檔案格式"))] == "format"
    assert by_text[next(t for t in by_text if t.startswith("第一部分"))] == "evaluation"
    assert any(t.startswith("生成式 AI 使用原則：") for t in by_text)


def test_assignment_attachments_are_files_and_materials():
    listed, _ = run("list_course_files")
    attachment = next(f for f in listed if f["filename"] == "Lab11.pdf")
    assert attachment["moduleid"] == 377001 and attachment["module"] == "Lab11"
    assert attachment["section"] == "11月 30日 - 12月 6日" and attachment["readable"]
    _, text = run("read_course_file", {"courseid": fake.CALC, "moduleid": 377001, "filename": "Lab11.pdf"})
    assert "Slides for 2026-12-07" in text  # the fake serves the same PDF for every file
    assignments, _ = run("get_assignments")
    lab = next(a for a in assignments if a["name"] == "Lab11")
    assert lab["cmid"] == 377001 and lab["attachments"] == ["Lab11.pdf"]
    materials, _ = run("find_relevant_materials", {"assignid": 58306})
    first = materials["course_content_items"][0]
    assert first["type"] == "attachment" and first["title"] == "Lab11.pdf"
    assert "moduleid=377001" in first["description"]


def test_far_away_weeks_are_not_near():
    data, _ = run("find_relevant_materials", {"assignid": 58306})
    titles = [m["title"] for m in data["course_content_items"]]
    assert "syllabusMath202609" not in titles  # other course
    assert all(m["section"] != "一般" for m in data["course_content_items"])


def test_chapter_in_a_file_name_is_found():
    data, _ = run("ask_moodle", {"question": "幫我找離散數學第七章的講義"})
    assert [i["data"]["title"] for i in data["relevant_items"]] == ["7ppt"]


def test_search_treats_a_chapter_as_one_term():
    data, _ = run("search_course_materials", {"query": "Chapter 6"})
    # The second is in the programming course's section "第六章 指標".
    assert [r["title"] for r in data] == ["Bilingual Terminology (Chapter 6 Integrals)", "Pointers slides"]
    data, _ = run("search_course_materials", {"query": "第七章"})
    assert [r["title"] for r in data] == ["7ppt"]


def test_a_report_in_parts_is_written_part_by_part():
    data, _ = run("decompose_task")
    titles = [s["title"] for s in data["subtasks"]]
    assert "Work on: 第一部分、前沿技術背景與核心描述（25%）" in titles
    assert "Work on: 第二部分、相關學術論文研究（25%）" in titles
    assert not any(t.startswith("Complete:") for t in titles)


# The programming course is organised another way: by topic, with all assignments in one
# "作業繳交區" section and lecture files in the general section. Where an assignment sits says
# nothing there, so only shared words may pick materials, and no match must mean no list.

def test_an_assignments_section_says_nothing_about_materials():
    data, _ = run("find_relevant_materials", {"assignid": 60003})
    items = data["course_content_items"]
    assert [m["title"] for m in items] == ["第五章 遞迴"]
    assert items[0]["reason"] == "shares: 遞迴"


def test_no_shared_words_and_no_place_means_no_materials():
    data, _ = run("find_relevant_materials", {"assignid": 60001})
    assert data["course_content_items"] == []


def test_materials_say_why_they_were_picked():
    data, _ = run("find_relevant_materials")
    reasons = {m["title"]: m["reason"] for m in data["course_content_items"]}
    assert reasons["Slides for 20261207"] == "in the same section as the assignment"
    assert reasons["Slides for 20261130"] == "1 section(s) before the assignment"


def test_an_english_rubric_is_read_as_criteria():
    data, _ = run("extract_assignment_requirements", {"assignid": 60003})
    assert data["evaluation_criteria"][:3] == ["Correctness (60%)", "Coding style (20%)", "Report (20%)"]
    steps, _ = run("decompose_task", {"assignid": 60003})
    assert [s["title"] for s in steps["subtasks"] if s["category"] == "writing"] == [
        "Work on: Correctness (60%)", "Work on: Coding style (20%)", "Work on: Report (20%)"]


def test_the_other_course_changes_no_summary():
    progress, _ = run("get_course_progress", {"courseid": fake.PROG})
    assert progress[0]["progress_percentage"] == 100.0 and progress[0]["basis"] == "assignments submitted"
    tasks, _ = run("get_actionable_tasks")
    assert not any(t["course"].startswith("115.1【資工系】CS1003399") for t in tasks)
