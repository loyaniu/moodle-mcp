import pytest

from moodle_mcp import activities, api
from moodle_mcp.moodle import APIFunction, MoodleAPIError

COURSE = 20074
QUIZ_CM, PAGE_CM, FORUM_CM, ASSIGN_CM, OTHER_CM = 400, 401, 402, 403, 404

# Shaped like core_course_get_contents: the quiz has no description because
# "Display description on course page" is off, which is the usual case.
CONTENTS = [
    {"name": "一般", "section": 0, "summary": "<p>課程資訊與<strong>評分方式</strong></p>", "modules": [
        {"id": FORUM_CM, "name": "公告", "modname": "forum", "url": "https://m/mod/forum/view.php?id=402"},
    ]},
    {"name": "12月 14日 - 12月 20日", "section": 15, "summary": "", "modules": [
        {"id": QUIZ_CM, "name": "第一次線上測驗", "modname": "quiz", "instance": 55, "uservisible": True,
         "url": "https://m/mod/quiz/view.php?id=400",
         "dates": [{"label": "開放時間:", "timestamp": 1797300000, "dataid": "timeopen"},
                   {"label": "關閉時間:", "timestamp": 1797386400, "dataid": "timeclose"}],
         "availabilityinfo": "<div>需先完成 <strong>第五章講義</strong></div>"},
        {"id": PAGE_CM, "name": "考試說明", "modname": "page", "description": "<p>短說明</p>"},
        {"id": ASSIGN_CM, "name": "HW5", "modname": "assign", "description": "<p>" + "很長的作業說明。" * 80 + "</p>"},
        {"id": OTHER_CM, "name": "點名", "modname": "attendance", "description": "<p>每週點名</p>"},
    ]},
]

QUIZZES = {"quizzes": [{
    "id": 55, "coursemodule": QUIZ_CM, "course": COURSE, "name": "第一次線上測驗",
    "intro": "<p>範圍：1.1&ndash;1.5</p><ul><li>限時 30 分鐘</li><li>只能作答一次</li></ul>"
             '<p>公式表見 <a href="https://m/pluginfile.php/1/formula.pdf">formula.pdf</a></p>',
    "introfiles": [{"filename": "formula.pdf"}],
    "timeopen": 1797300000, "timeclose": 1797386400, "timelimit": 1800, "attempts": 1,
    "grademethod": 1, "grade": 10, "sumgrades": 20, "hasquestions": 1}], "warnings": []}
ACCESS = {"canattempt": False, "accessrules": ["此測驗只允許作答 1 次", "此測驗有時間限制：30 分鐘"],
          "preventaccessreasons": ["<p>此測驗將在 2026年12月15日 開放</p>"], "activerulenames": []}
ATTEMPTS = {"attempts": [{"id": 9, "attempt": 1, "state": "finished", "timestart": 1797300100,
                          "timefinish": 1797301500, "sumgrades": 18.0, "quiz": 55}]}
BEST = {"hasgrade": True, "grade": 9.0}
PAGES = {"pages": [{"coursemodule": PAGE_CM, "intro": "<p>短說明</p>",
                    "content": "<h2>考試規則</h2><p>可攜帶<b>一張</b> A4 小抄</p><script>x()</script>"}]}
FORUMS = [{"id": 1, "cmid": FORUM_CM, "intro": "<p>老師的公告會發在這裡</p>"}]
ASSIGNMENTS = {"courses": [{"id": COURSE, "assignments": [
    {"cmid": ASSIGN_CM, "intro": "<p>" + "很長的作業說明。" * 80 + "</p>", "duedate": 1797436800,
     "introattachments": [{"filename": "hw5.pdf"}]}]}]}


def fake_api(overrides=None):
    responses = {
        APIFunction.core_course_get_contents: CONTENTS,
        APIFunction.mod_quiz_get_quizzes_by_courses: QUIZZES,
        APIFunction.mod_quiz_get_quiz_access_information: ACCESS,
        APIFunction.mod_quiz_get_user_attempts: ATTEMPTS,
        APIFunction.mod_quiz_get_user_best_grade: BEST,
        APIFunction.mod_page_get_pages_by_courses: PAGES,
        APIFunction.mod_forum_get_forums_by_courses: FORUMS,
        APIFunction.mod_assign_get_assignments: ASSIGNMENTS,
        **(overrides or {}),
    }
    calls = []

    def call(function, params=None, use_original_data=True):
        calls.append((function, params))
        response = responses[function]
        if isinstance(response, Exception):
            raise response
        return response
    call.calls = calls
    return call


def test_html_to_text_keeps_structure():
    html = ('<p>第一段&nbsp;文字</p><ul><li>項目一</li><li>項目二</li></ul><script>alert(1)</script>'
            '<table><tr><td>題號</td><td>配分</td></tr></table><p><a href="https://x.edu/a">連結</a> &amp; 結尾</p>')
    assert activities.html_to_text(html) == ("第一段 文字\n\n- 項目一\n- 項目二\n\n題號 | 配分\n\n"
                                             "連結 (https://x.edu/a) & 結尾")


def test_html_tables_with_paragraphs_in_cells_become_one_line_per_row():
    # The structure of the Calculus "Final Exam." description on moodle2.
    html = ('<table><tbody>'
            '<tr><td><p><strong>Exam time</strong></p></td><td><p>2026/12/21 1:20 – 3:10 PM (110 minutes)</p></td></tr>'
            '<tr><td><p>Points</p></td><td><p>110 points</p></td></tr>'
            '<tr><td><p>Questions format</p></td><td><p>10% Multiple-choice questions</p>'
            '<p>20% Proofs</p><p>80% Calculation problems</p></td></tr>'
            '</tbody></table>')
    assert activities.html_to_text(html) == (
        "Exam time | 2026/12/21 1:20 – 3:10 PM (110 minutes)\n"
        "Points | 110 points\n"
        "Questions format | 10% Multiple-choice questions / 20% Proofs / 80% Calculation problems")
    assert activities.html_to_text("") is None and activities.html_to_text("<p> </p>") is None


def test_quiz_details_include_hidden_description_rules_and_attempts(monkeypatch):
    monkeypatch.setattr(activities, "get_moodle_api_data", fake_api())
    details = activities.get_activity_details(COURSE, QUIZ_CM)
    assert details["description"] == ("範圍：1.1–1.5\n\n- 限時 30 分鐘\n- 只能作答一次\n\n"
                                      "公式表見 formula.pdf (https://m/pluginfile.php/1/formula.pdf)")
    assert details["attachments"] == ["formula.pdf"]
    assert details["dates"] == [{"label": "開放時間:", "timestamp": 1797300000},
                                {"label": "關閉時間:", "timestamp": 1797386400}]
    assert details["times"] == {"timeopen": 1797300000, "timeclose": 1797386400}
    assert details["restrictions"] == "需先完成 第五章講義"
    quiz = details["quiz"]
    assert quiz["timelimit_minutes"] == 30 and quiz["attempts_allowed"] == 1
    assert quiz["grade_method"] == "highest grade" and quiz["max_grade"] == 10
    assert quiz["access_rules"] == ["此測驗只允許作答 1 次", "此測驗有時間限制：30 分鐘"]
    assert quiz["can_attempt"] is False and quiz["cannot_attempt_because"] == ["此測驗將在 2026年12月15日 開放"]
    assert quiz["attempts"] == [{"attempt": 1, "state": "finished", "timestart": 1797300100,
                                 "timefinish": 1797301500, "sumgrades": 18.0}]
    assert quiz["best_grade"] == 9.0
    assert "notes" not in details


def test_quiz_extras_failing_still_returns_the_description(monkeypatch):
    error = MoodleAPIError("accessexception", "Access control exception", "mod_quiz_get_quiz_access_information")
    monkeypatch.setattr(activities, "get_moodle_api_data",
                        fake_api({APIFunction.mod_quiz_get_quiz_access_information: error}))
    details = activities.get_activity_details(COURSE, QUIZ_CM)
    assert details["description"].startswith("範圍：1.1–1.5")
    assert "access_rules" not in details["quiz"] and details["quiz"]["best_grade"] == 9.0
    assert details["notes"] == ["Quiz rules unavailable: Access control exception"]


def test_quiz_not_returned_is_explained(monkeypatch):
    monkeypatch.setattr(activities, "get_moodle_api_data",
                        fake_api({APIFunction.mod_quiz_get_quizzes_by_courses: {"quizzes": []}}))
    details = activities.get_activity_details(COURSE, QUIZ_CM)
    assert "hidden or restricted" in details["notes"][0]


def test_page_returns_its_content_without_scripts(monkeypatch):
    monkeypatch.setattr(activities, "get_moodle_api_data", fake_api())
    details = activities.get_activity_details(COURSE, PAGE_CM)
    assert details["content"] == "考試規則\n\n可攜帶一張 A4 小抄"


def test_forum_list_and_assignment_nested_responses(monkeypatch):
    fake = fake_api()
    monkeypatch.setattr(activities, "get_moodle_api_data", fake)
    assert activities.get_activity_details(COURSE, FORUM_CM)["description"] == "老師的公告會發在這裡"
    assign = activities.get_activity_details(COURSE, ASSIGN_CM)
    assert assign["description"] == "很長的作業說明。" * 80
    assert assign["times"] == {"duedate": 1797436800} and assign["attachments"] == ["hw5.pdf"]
    assert (APIFunction.mod_assign_get_assignments, {"courseids[0]": COURSE}) in fake.calls


def test_unknown_activity_type_uses_the_course_page(monkeypatch):
    monkeypatch.setattr(activities, "get_moodle_api_data", fake_api())
    details = activities.get_activity_details(COURSE, OTHER_CM)
    assert details["description"] == "每週點名" and "No details function" in details["notes"][0]


def test_missing_module_is_a_tool_error(monkeypatch):
    monkeypatch.setattr(activities, "get_moodle_api_data", fake_api())
    with pytest.raises(MoodleAPIError, match="get_course_content"):
        activities.get_activity_details(COURSE, 999)


def course_content(monkeypatch, overrides=None, contents=None):
    fake = fake_api({**({APIFunction.core_course_get_contents: contents} if contents else {}), **(overrides or {})})
    monkeypatch.setattr(api, "get_moodle_api_data", fake)
    monkeypatch.setattr(activities, "get_moodle_api_data", fake)
    monkeypatch.setattr(api, "to_json_file", lambda *a, **k: None)
    return api.get_course_content(COURSE), fake.calls


def test_course_content_fills_in_descriptions_the_course_page_leaves_out(monkeypatch):
    sections, calls = course_content(monkeypatch)
    assert sections[0]["summary"] == "課程資訊與評分方式"
    forum = sections[0]["modules"][0]
    quiz, page, assign, other = sections[1]["modules"]
    assert quiz["description"].startswith("範圍：1.1–1.5\n\n- 限時 30 分鐘")  # from mod_quiz_get_quizzes_by_courses
    assert forum["description"] == "老師的公告會發在這裡"  # from mod_forum_get_forums_by_courses
    assert page["description"] == "短說明" and other["description"] == "每週點名"
    assert quiz["restrictions"] == "需先完成 第五章講義"
    assert quiz["dates"][0] == {"label": "開放時間:", "timestamp": 1797300000}  # Moodle's own dates kept
    called = {function for function, _ in calls}
    assert APIFunction.mod_quiz_get_quizzes_by_courses in called
    assert APIFunction.mod_page_get_pages_by_courses not in called  # had a description; pages have no dates
    assert called <= {APIFunction.core_course_get_contents, *(f for f, _ in activities.BY_COURSES.values())}


def test_course_content_adds_dates_moodle_did_not_send(monkeypatch):
    contents = [{"name": "Week", "section": 1, "modules": [
        {"id": QUIZ_CM, "name": "Final Exam.", "modname": "quiz"},
        {"id": ASSIGN_CM, "name": "HW5", "modname": "assign"}]}]
    sections, _ = course_content(monkeypatch, contents=contents)
    quiz, assign = sections[0]["modules"]
    assert quiz["dates"] == [{"label": "Opens", "timestamp": 1797300000}, {"label": "Closes", "timestamp": 1797386400}]
    assert assign["dates"] == [{"label": "Due", "timestamp": 1797436800}]


def test_long_descriptions_are_cut_in_the_listing(monkeypatch):
    long = {"courses": [{"id": COURSE, "assignments": [{"cmid": ASSIGN_CM, "intro": "<p>" + "說明" * 1000 + "</p>"}]}]}
    contents = [{"name": "Week", "section": 1, "modules": [{"id": ASSIGN_CM, "name": "HW5", "modname": "assign"}]}]
    sections, _ = course_content(monkeypatch, {APIFunction.mod_assign_get_assignments: long}, contents)
    description = sections[0]["modules"][0]["description"]
    assert len(description) < activities.LIST_DESCRIPTION_CHARS + 100
    assert description.endswith("get_activity_details has the full text)")


def test_a_failing_activity_type_does_not_break_the_listing(monkeypatch):
    error = MoodleAPIError("accessexception", "Access control exception", "mod_quiz_get_quizzes_by_courses")
    sections, _ = course_content(monkeypatch, {APIFunction.mod_quiz_get_quizzes_by_courses: error})
    quiz = sections[1]["modules"][0]
    assert quiz["description"] is None and sections[0]["modules"][0]["description"] == "老師的公告會發在這裡"
