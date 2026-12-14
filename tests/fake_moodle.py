"""A fake Moodle whose answers have the shapes moodle2.ntust.edu.tw returned (Dec 2026).

Times are relative to the moment the module is imported, so "overdue", "due soon" and
"this week" stay true whenever the tests run.
"""

import time

NOW = int(time.time())
DAY = 86400
USER = 42
CALC, DISCRETE = 20074, 20081
# A course organised differently: by topic, with every assignment in one section.
PROG = 20090

WORD_HTML = ('<p class="MsoNormal" style="margin-top: 3.0pt;"><span lang="EN-US" style="font-size: 12.0pt;">'
             'Due date: Dec. 4</span><span style="font-family: 標楷體;">　繳交期限：</span></p>\r\n'
             '<p class="MsoNormal"><span lang="EN-US">Total: 4 pts</span><span>　總分：4 分</span></p>')
REPORT_HTML = ("<p>各位同學好，本學期期末報告以「電腦資訊相關前沿發展的研究」為主題。</p>"
               "<p>一、 繳交資訊 繳交期限： 2026 年 12 月 27 日 23:59 前（逾期一律以 0 分計算）。 "
               "檔案格式： 僅接受 PDF 檔（上傳 Word 檔斟酌扣分）。</p>"
               "<p>二、 版面與格式規範（佔分 15%） 頁數限制： 正文 10 頁。 字體與大小： 內文一律 12 pt。</p>"
               "<p>三、 報告內容架構（佔分 85%） 請務必依照以下五個章節順序撰寫。</p>"
               "<p>第一部分、前沿技術背景與核心描述（25%） 問題痛點： 該技術旨在解決什麼問題？</p>"
               "<p>第二部分、相關學術論文研究（25%） 文獻回顧： 至少選讀 2 篇相關論文。</p>"
               "<p>四、 學術倫理 嚴禁抄襲：相似度過高者以 0 分計算。 生成式 AI 使用原則： 嚴禁由 AI 直接生成整段內文。</p>")
EXAM_HTML = ('<table><tbody><tr><td><p><strong>Exam time</strong></p></td><td><p>2026/12/21 1:20 – 3:10 PM'
             '</p></td></tr><tr><td><p>Points</p></td><td><p>110 points</p></td></tr></tbody></table>')

COURSES = [
    {"id": CALC, "fullname": "115.1【資工系】CS161A001 微積分(上) Calculus (I)",
     "shortname": "[TaiwanTech] 微積分(上) Calculus (I) (1151CS161A001)", "progress": None,
     "startdate": NOW - 100 * DAY, "enddate": NOW + 30 * DAY},
    {"id": DISCRETE, "fullname": "115.1【資工系】CS3003302 離散數學",
     "shortname": "[TaiwanTech] 離散數學 Discrete Mathematics (1151CS3003302)", "progress": None,
     "startdate": NOW - 100 * DAY, "enddate": NOW + 30 * DAY},
    {"id": PROG, "fullname": "115.1【資工系】CS1003399 程式設計 Programming",
     "shortname": "[TaiwanTech] 程式設計 Programming (1151CS1003399)", "progress": None,
     "startdate": NOW - 100 * DAY, "enddate": NOW + 30 * DAY},
]


def module(cmid, name, modname, instance, done=None, **extra):
    if done is not None:  # activity completion tracked, done or not
        extra.update(completion=2, completiondata={"state": int(done), "timecompleted": 0, "hascompletion": True,
                                                   "istrackeduser": True, "uservisible": True})
    return {"id": cmid, "name": name, "modname": modname, "instance": instance, "uservisible": True,
            "url": f"https://m/mod/{modname}/view.php?id={cmid}", **extra}


def pdf(name, modified):
    return [{"type": "file", "filename": name, "filesize": 1000, "mimetype": "application/pdf",
             "timemodified": modified, "timecreated": modified,
             "fileurl": f"https://m/webservice/pluginfile.php/1/mod_resource/content/1/{name}"}]


CONTENTS = {
    CALC: [
        {"id": 1, "name": "一般", "section": 0, "summary": "", "modules": [
            module(345784, "公告", "forum", 9001)]},
        {"id": 2, "name": "09月 14日 - 09月 20日", "section": 2, "summary": "", "modules": [
            module(359194, "HW1", "assign", 55098, done=True, dates=[{"label": "開始：", "timestamp": NOW - 90 * DAY},
                                                          {"label": "到期：", "timestamp": NOW - 80 * DAY}]),
            module(357844, "Textbook slides", "resource", 7001, done=True, contents=pdf("class1-3.pdf", NOW - 90 * DAY))]},
        {"id": 7, "name": "11月 30日 - 12月 6日", "section": 13, "summary": "", "modules": [
            module(380001, "Slides for 20261130", "resource", 7004, contents=pdf("20261130.pdf", NOW - 13 * DAY)),
            module(376616, "HW4", "assign", 58252),
            module(380002, "Quiz &amp; Solution", "resource", 7005, contents=pdf("quiz.pdf", NOW - 12 * DAY)),
            module(377001, "Lab11", "assign", 58306)]},
        {"id": 3, "name": "12月 7日 - 12月 13日", "section": 14, "summary": "<p>第六章 積分應用</p>", "modules": [
            module(380217, "Slides for 20261207", "resource", 7002,
                   contents=pdf("20261207.pdf", NOW - 6 * DAY)),
            module(380219, "Bilingual Terminology (Chapter 6 Integrals)", "resource", 7003,
                   contents=pdf("Chapter_6_Applications_of_Definite_Integrals.pdf", NOW - 6 * DAY)),
            module(376620, "HW5", "assign", 58253, done=False, dates=[{"label": "開始：", "timestamp": NOW - 10 * DAY},
                                                          {"label": "到期：", "timestamp": NOW + 2 * DAY}])]},
        {"id": 4, "name": "12月 21日 - 12月 27日", "section": 16, "summary": "", "modules": [
            module(376621, "Final Exam.", "quiz", 3001)]},
    ],
    DISCRETE: [
        {"id": 5, "name": "一般", "section": 0, "summary": "", "modules": [
            module(345791, "公告", "forum", 9002),
            module(362945, "syllabusMath202609", "resource", 7101, contents=pdf("syllabus.pdf", NOW - 99 * DAY))]},
        {"id": 8, "name": "11月 23日 - 11月 29日", "section": 12, "summary": "", "modules": [
            module(377284, "7ppt", "resource", 7102, contents=pdf("Chapter7_m.pdf", NOW - 20 * DAY))]},
        {"id": 6, "name": "09月 28日 - 10月 4日", "section": 4, "summary": "", "modules": [
            module(366020, "小考1個人成績", "assign", 56261)]},
    ],
}

CONTENTS[PROG] = [
    {"id": 9, "name": "一般", "section": 0, "summary": "", "modules": [
        module(390100, "課程講義 Chapter 1-3", "resource", 7201, contents=pdf("slides_ch1-3.pdf", NOW - 90 * DAY)),
        module(390101, "第五章 遞迴", "resource", 7202, contents=pdf("recursion.pdf", NOW - 60 * DAY))]},
    {"id": 10, "name": "作業繳交區", "section": 1, "summary": "", "modules": [
        module(390001, "HW1", "assign", 60001), module(390002, "HW2", "assign", 60002),
        module(390003, "HW3 遞迴", "assign", 60003)]},
    {"id": 11, "name": "第六章 指標", "section": 2, "summary": "", "modules": [
        module(390102, "Pointers slides", "resource", 7203, contents=pdf("pointers.pdf", NOW - 30 * DAY))]},
]
RUBRIC_HTML = ("<p>Implement merge sort recursively.</p><ul><li>Correctness (60%)</li><li>Coding style (20%)</li>"
               "<li>Report (20%)</li></ul><p>Late submissions lose 10% per day.</p>")

# mod_assign_get_assignments; "nosubmissions": 1 marks a grade-only container.
ASSIGNMENTS = {
    PROG: [
        {"id": 60001, "cmid": 390001, "name": "HW1", "duedate": NOW - 70 * DAY, "cutoffdate": 0, "intro": "",
         "nosubmissions": 0},
        {"id": 60002, "cmid": 390002, "name": "HW2", "duedate": NOW - 50 * DAY, "cutoffdate": 0, "intro": "",
         "nosubmissions": 0},
        {"id": 60003, "cmid": 390003, "name": "HW3 遞迴", "duedate": NOW - 40 * DAY, "cutoffdate": 0,
         "intro": RUBRIC_HTML, "nosubmissions": 0},
    ],
    CALC: [
        {"id": 55098, "cmid": 359194, "name": "HW1", "duedate": NOW - 80 * DAY, "cutoffdate": 0,
         "intro": "<p>Topic: Function</p>", "nosubmissions": 0},
        {"id": 58252, "cmid": 376616, "name": "HW4", "duedate": NOW - 11 * DAY, "cutoffdate": 0,
         "intro": WORD_HTML, "nosubmissions": 0},
        {"id": 58253, "cmid": 376620, "name": "HW5", "duedate": NOW + 2 * DAY, "cutoffdate": 0,
         "intro": "", "nosubmissions": 0},
        {"id": 58753, "cmid": 378728, "name": "期末報告", "duedate": NOW + 13 * DAY, "cutoffdate": 0,
         "intro": REPORT_HTML, "nosubmissions": 0},
        {"id": 58306, "cmid": 377001, "name": "Lab11", "duedate": NOW - 12 * DAY, "cutoffdate": 0,
         "intro": "", "nosubmissions": 0, "introattachments": [
             {"filename": "Lab11.pdf", "filepath": "/", "filesize": 1000, "mimetype": "application/pdf",
              "timemodified": NOW - 20 * DAY,
              "fileurl": "https://m/webservice/pluginfile.php/9/mod_assign/introattachment/0/Lab11.pdf"}]},
    ],
    DISCRETE: [
        {"id": 56261, "cmid": 366020, "name": "小考1個人成績", "duedate": 0, "cutoffdate": 0,
         "intro": "", "nosubmissions": 1},
    ],
}


def submission(status, graded=False, graded_at=0):
    data = {"lastattempt": {"submission": {"status": status}, "gradingstatus": "graded" if graded else "notgraded",
                            "graded": graded, "late": False, "extensionduedate": None}}
    if graded:
        data["feedback"] = {"grade": {"grade": "3.00000", "timemodified": graded_at},
                            "gradefordisplay": "3.00 / 4.00"}
    return data


SUBMISSIONS = {
    55098: submission("submitted", graded=True, graded_at=NOW - 75 * DAY),   # graded long ago
    58252: submission("submitted", graded=True, graded_at=NOW - 2 * DAY),    # graded recently
    58253: submission("new"),                                                # due soon
    58753: submission("new"),                                                # upcoming
    58306: submission("new"),                                                # overdue
    56261: submission("new", graded=True, graded_at=NOW - 60 * DAY),         # grade container
    60001: submission("submitted", graded=True, graded_at=NOW - 60 * DAY),
    60002: submission("submitted", graded=True, graded_at=NOW - 45 * DAY),
    60003: submission("submitted", graded=True, graded_at=NOW - 35 * DAY),
}

QUIZZES = {"quizzes": [{"id": 3001, "coursemodule": 376621, "course": CALC, "name": "Final Exam.",
                        "intro": EXAM_HTML, "timeopen": 0, "timeclose": 0, "timelimit": 0, "attempts": 0,
                        "grademethod": 1, "grade": 0, "hasquestions": 0}]}

GRADE_ITEMS = {"usergrades": [{"courseid": CALC, "userid": USER, "gradeitems": [
    {"itemname": "HW4", "itemtype": "mod", "gradeformatted": "3.00", "rangeformatted": "0–4",
     "percentageformatted": "75.00 %", "weightformatted": "10.00 %", "feedback": ""},
    {"itemname": None, "itemtype": "course", "gradeformatted": "38.25", "graderaw": 38.25,
     "rangeformatted": "0–100", "percentageformatted": "38.25 %", "weightformatted": None, "feedback": None},
]}]}


def contents_for(courseid):
    return CONTENTS[int(courseid)]


def instances(key, courseids, items):
    wanted = {int(c) for c in courseids}
    return {key: [i for i in items if i.get("course") in wanted]}


def by_courses(params):
    return [int(v) for k, v in (params or {}).items() if k.startswith("courseids")]


def respond(function, params=None):
    name = function.value if hasattr(function, "value") else function
    params = params or {}
    ids = by_courses(params)
    if name == "core_webservice_get_site_info":
        return {"userid": USER, "username": "b11300000", "fullname": "Test Student", "sitename": "Fake"}
    if name == "core_enrol_get_users_courses":
        return COURSES
    if name == "core_course_get_contents":
        return contents_for(params["courseid"])
    if name == "mod_assign_get_assignments":
        chosen = ids or [c["id"] for c in COURSES]
        return {"courses": [{"id": c, "fullname": next(x["fullname"] for x in COURSES if x["id"] == c),
                             "assignments": ASSIGNMENTS[c]} for c in chosen]}
    if name == "mod_assign_get_submission_status":
        return SUBMISSIONS[int(params["assignid"])]
    if name == "core_calendar_get_calendar_upcoming_view":
        return {"events": [{"id": 1, "name": "HW5作業繳交截止", "url": "https://m/mod/assign/view.php?id=376620",
                            "formattedtime": '<a href="https://m/calendar/view.php?view=day&amp;time=1">明天</a>, PM 11:59',
                            "description": "<p>Upload <b>one</b> PDF &amp; name it StudentID_HW5</p>",
                            "popupname": "微積分: HW5作業繳交截止", "timestart": NOW + 2 * DAY,
                            "course": {"id": CALC, "courseimage": "data:..."}}]}
    if name == "gradereport_overview_get_course_grades":
        return {"grades": [{"courseid": CALC, "grade": "38.25", "rawgrade": "38.25", "rank": None},
                           {"courseid": DISCRETE, "grade": "-", "rawgrade": None, "rank": None}]}
    if name == "gradereport_user_get_grade_items":
        return GRADE_ITEMS
    if name == "mod_forum_get_forums_by_courses":
        forums = [{"id": 9001, "cmid": 345784, "course": CALC, "type": "news", "intro": "<p>一般消息與公告</p>"},
                  {"id": 9002, "cmid": 345791, "course": DISCRETE, "type": "news", "intro": ""}]
        return [f for f in forums if not ids or f["course"] in ids]
    if name == "mod_forum_get_forum_discussions":
        if params.get("forumid") != "9001":
            return {"discussions": []}
        return {"discussions": [{"id": 1, "subject": "作業繳交與檔名格式", "userfullname": "TA",
                                 "message": "<p>檔名格式為 學號_HW&lt;作業編號&gt;.pdf</p>", "created": NOW - 20 * DAY}]}
    if name == "core_course_get_updates_since":
        if int(params["courseid"]) != CALC:
            return {"instances": [], "warnings": []}
        return {"instances": [
            {"contextlevel": "module", "id": 380217, "updates": [
                {"name": "configuration", "timeupdated": NOW - 6 * DAY, "itemids": []},
                {"name": "fileupdated", "timeupdated": NOW - 6 * DAY + 60, "itemids": [1]}]},
            {"contextlevel": "module", "id": 376616, "updates": [
                {"name": "gradeitems", "timeupdated": NOW - 2 * DAY, "itemids": [5]},
                {"name": "grades", "itemids": [5]}]},
            # Moodle gives no time for new posts.
            {"contextlevel": "module", "id": 345784, "updates": [{"name": "discussions", "itemids": [2]}]}],
            "warnings": []}
    if name == "core_completion_get_course_completion_status":
        from moodle_mcp.moodle import MoodleAPIError
        raise MoodleAPIError("nocriteriaset", "No completion criteria set for this course", name)
    if name == "mod_quiz_get_quizzes_by_courses":
        return instances("quizzes", ids, QUIZZES["quizzes"])
    if name == "mod_quiz_get_quiz_access_information":
        return {"canattempt": False, "accessrules": [], "preventaccessreasons": ["This quiz has no questions"]}
    if name == "mod_quiz_get_user_attempts":
        return {"attempts": []}
    if name == "mod_quiz_get_user_best_grade":
        return {"hasgrade": False}
    if name.endswith("_by_courses"):  # resources, urls, folders, pages...: nothing extra
        key = name.split("_get_")[1].replace("_by_courses", "")
        return {key: []}
    raise AssertionError(f"fake Moodle has no answer for {name}")
