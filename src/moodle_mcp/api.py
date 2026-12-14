import html
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing_extensions import TypedDict

from glom import Coalesce, glom

from .activities import (
    DATED_TYPES,
    ActivityDate,
    course_instances,
    html_to_text,
    instance_dates,
    module_dates,
    short_description,
)
from .logger import logger
from .timeutil import DAY, day_bounds, iso, now_ts, week_bounds, week_start
from .moodle import (
    INVALID_TOKEN_CODES,
    MOODLE_URL,
    APIFunction,
    MoodleAPIError,
    format_moodle_array_params,
    get_moodle_api_data,
)
from .utils import to_json_file


# ---------------------------------------------------------------------------
# TypedDict definitions
# ---------------------------------------------------------------------------


class UpcomingEvent(TypedDict):
    id: int
    name: str
    formattedtime: str
    url: str
    description: str
    popupname: str


class Course(TypedDict):
    id: int
    fullname: str
    shortname: str
    category: int
    progress: float | None
    format: str
    startdate: int
    enddate: int


class CourseModule(TypedDict):
    id: int
    name: str
    modname: str
    url: str | None
    description: str | None
    dates: list[ActivityDate]
    restrictions: str | None
    contents: list[dict] | None


class CourseSection(TypedDict):
    name: str
    section: int
    summary: str | None
    visible: int
    uservisible: bool
    modules: list[CourseModule]


class Assignment(TypedDict):
    id: int
    # The course module id: what read_course_file and get_course_content call moduleid.
    cmid: int
    name: str
    duedate: int
    cutoffdate: int
    intro: str | None
    courseid: int
    coursename: str
    # A grade item with nothing to hand in (a quiz score, an offline mark).
    grade_only: bool
    # Files attached to the assignment (often the handout): read with read_course_file(courseid, cmid, filename).
    attachments: list[str]


class AssignmentStatus(TypedDict):
    submission_status: str | None
    grading_status: str | None
    duedate: int
    cutoffdate: int
    extensionduedate: int
    late: bool
    submitted: bool
    submitted_at: int
    graded: bool
    grade: str | None
    graded_at: int


class UpcomingDeadline(TypedDict):
    assignment_id: int
    assignment_name: str
    course_name: str
    duedate: int
    duedate_formatted: str
    submitted: bool
    submission_status: str | None


class CourseGrade(TypedDict):
    courseid: int
    course_name: str
    grade: str
    rank: str | None


class GradeItem(TypedDict):
    itemname: str
    itemtype: str | None
    grade: str | None
    range: str | None
    percentage: str | None
    weight: str | None
    feedback: str | None


class SearchResult(TypedDict):
    title: str
    url: str
    content: str
    course_name: str | None


class RecentGrade(TypedDict):
    assignment_id: int
    name: str
    course: str
    grade: str | None
    graded_at: int
    graded_at_formatted: str | None


class SemesterDashboardCourse(TypedDict):
    id: int
    fullname: str
    shortname: str
    progress: float | None
    grade: str | None


class SemesterDashboard(TypedDict):
    courses: list[SemesterDashboardCourse]
    upcoming_deadlines: list[UpcomingDeadline]
    recent_grades: list[RecentGrade]


class ActionableTask(TypedDict):
    id: int
    name: str
    course: str
    duedate: int
    duedate_formatted: str | None
    status: str
    urgency: str
    type: str


class OverdueAssignment(TypedDict):
    id: int
    name: str
    course: str
    duedate: int
    duedate_formatted: str
    days_overdue: int
    submission_status: str | None


class RecentActivity(TypedDict):
    course: str
    type: str
    description: str
    # 0 / None when Moodle does not say when (it often does not for grades, submissions and posts).
    timestamp: int
    timestamp_formatted: str | None
    url: str | None


class CourseAnnouncement(TypedDict):
    id: int
    subject: str
    message: str
    course: str
    author: str
    date: int
    date_formatted: str


class CourseHealth(TypedDict):
    courseid: int
    coursename: str
    progress: float | None
    grade: str | None
    unsubmitted_count: int
    overdue_count: int
    total_assignments: int
    last_activity: str | None


class CourseProgress(TypedDict):
    courseid: int
    coursename: str
    progress_percentage: float | None
    completed_activities: int
    total_activities: int
    # "activity completion" (Moodle's completion tracking), "assignments submitted", or None.
    basis: str | None


class WeekLoad(TypedDict):
    week_start: str
    week_end: str
    assignment_count: int
    courses: list[str]
    load_level: str


class StudyLoad(TypedDict):
    weeks: list[WeekLoad]
    total_assignments: int
    heaviest_week: str | None
    average_per_week: float


class DailyBriefing(TypedDict):
    date: str
    overdue_count: int
    today_deadlines: list[UpcomingDeadline]
    recent_grades: list[RecentGrade]
    upcoming_events: list[UpcomingEvent]
    actionable_tasks_summary: list[dict]


class WeeklyReview(TypedDict):
    week_start: str
    week_end: str
    submitted_count: int
    graded_count: int
    upcoming_deadlines: list[UpcomingDeadline]
    overdue_count: int
    progress_summary: list[CourseProgress]


class MoodleAnswer(TypedDict):
    question: str
    answer: str
    data_sources: list[str]
    relevant_items: list[dict]


class RequirementItem(TypedDict):
    requirement: str
    category: str  # "deliverable", "format", "constraint", "evaluation", "deadline"
    priority: str  # "must", "should", "optional"
    source: str  # which part of the assignment text this came from


class AssignmentAnalysis(TypedDict):
    assignment_id: int
    assignment_name: str
    course_name: str
    status: str | None
    submitted: bool
    graded: bool
    duedate: int
    duedate_formatted: str | None
    days_remaining: int | None
    is_overdue: bool
    intro_length: int
    has_intro: bool
    requirements_count: int
    requirements: list[RequirementItem]
    relevant_materials_count: int
    course_progress: float | None
    course_grade: str | None


class AssignmentRequirements(TypedDict):
    assignment_id: int
    assignment_name: str
    course_name: str
    intro: str | None
    requirements: list[RequirementItem]
    deliverables: list[str]
    constraints: list[str]
    evaluation_criteria: list[str]
    deadlines: list[str]
    summary: str


class MaterialItem(TypedDict):
    title: str
    type: str  # "file", "url", "page", "forum", "assignment", "search_result"
    course_name: str
    relevance_score: float  # 0.0-1.0 how relevant to the assignment
    url: str | None
    description: str | None
    section: str | None  # which course section it's in
    reason: str  # why it was picked: where it sits relative to the assignment, words it shares


class RelevantMaterials(TypedDict):
    assignment_id: int
    assignment_name: str
    course_name: str
    course_content_items: list[MaterialItem]
    search_results: list[MaterialItem]
    total_count: int


class SubTask(TypedDict):
    id: str  # e.g. "1.1", "2.3"
    title: str
    description: str
    estimated_effort: str  # "low", "medium", "high"
    dependencies: list[str]  # ids of subtasks this depends on
    category: str  # "research", "writing", "coding", "review", "submission"


class TaskDecomposition(TypedDict):
    assignment_id: int
    assignment_name: str
    course_name: str
    total_subtasks: int
    subtasks: list[SubTask]
    critical_path: list[str]  # ordered list of subtask ids on the critical path
    estimated_total_effort: str  # "low", "medium", "high"


class PlanStep(TypedDict):
    step_number: int
    title: str
    description: str
    subtask_ids: list[str]  # references to SubTask ids from decomposition
    estimated_duration: str  # e.g. "2-3 hours", "1 day"
    resources: list[str]  # material titles or descriptions


class ImplementationPlan(TypedDict):
    assignment_id: int
    assignment_name: str
    course_name: str
    duedate: int
    duedate_formatted: str | None
    days_remaining: int | None
    total_steps: int
    steps: list[PlanStep]
    milestones: list[str]  # key checkpoints
    risk_factors: list[str]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_user_id_cache: int | None = None


def _get_user_id() -> int:
    """Get the current Moodle user ID, caching the result."""
    global _user_id_cache
    if _user_id_cache is not None:
        return _user_id_cache

    data = get_moodle_api_data(APIFunction.core_webservice_get_site_info)
    _user_id_cache = glom(data, "userid")
    logger.info(f"Retrieved and cached Moodle user ID: {_user_id_cache}")
    return _user_id_cache


# ---------------------------------------------------------------------------
# Tool: get_upcoming_events (existing)
# ---------------------------------------------------------------------------


def get_upcoming_events() -> list[UpcomingEvent]:
    data = get_moodle_api_data(APIFunction.core_calendar_get_calendar_upcoming_view)

    to_json_file(data, "calendar_upcoming_view.json")

    events = [
        {
            "id": event.get("id", 0),
            "name": _text(event.get("name"), plain=True) or "",
            # formattedtime is HTML ("<a href=...>明天</a>, PM 11:59"); timestart is exact.
            "formattedtime": iso(event.get("timestart")) or _text(event.get("formattedtime"), plain=True) or "",
            "url": event.get("url") or "",
            "description": _text(event.get("description")) or "",
            "popupname": _text(event.get("popupname"), plain=True) or "",
        }
        for event in data.get("events") or []
    ]

    logger.info(f"Extracted {len(events)} upcoming events")
    return events


# ---------------------------------------------------------------------------
# Tool: get_my_courses
# ---------------------------------------------------------------------------


def _name(value) -> str:
    """Moodle sends names HTML-escaped ("Quiz &amp; Solution"); give them as they are meant to read."""
    return html.unescape(value).strip() if isinstance(value, str) else (value or "")


def get_my_courses() -> list[Course]:
    user_id = _get_user_id()
    data = get_moodle_api_data(
        APIFunction.core_enrol_get_users_courses,
        params={"userid": str(user_id)},
    )

    to_json_file(data, "user_courses.json")

    spec = [
        {
            "id": "id",
            "fullname": ("fullname", _name),
            "shortname": ("shortname", _name),
            "category": Coalesce("category", default=0),
            "progress": Coalesce("progress", default=None),
            "format": Coalesce("format", default=""),
            "startdate": Coalesce("startdate", default=0),
            "enddate": Coalesce("enddate", default=0),
        }
    ]

    courses = glom(data, spec)
    logger.info(f"Extracted {len(courses)} courses")
    return courses


# ---------------------------------------------------------------------------
# Tool: get_course_content
# ---------------------------------------------------------------------------


def get_course_content(courseid: int) -> list[CourseSection]:
    data = get_moodle_api_data(
        APIFunction.core_course_get_contents,
        params={"courseid": str(courseid)},
        use_original_data=False,
    )

    to_json_file(data, f"course_content_{courseid}.json")

    module_spec = {
        "id": "id",
        "name": ("name", _name),
        "modname": "modname",
        "url": Coalesce("url", default=None),
        # Only sent when the teacher shows it on the course page; filled in below otherwise.
        "description": (Coalesce("description", default=None), short_description),
        "dates": module_dates,
        "restrictions": (Coalesce("availabilityinfo", default=None), html_to_text),
        "contents": Coalesce("contents", default=None),
    }

    section_spec = {
        "name": (Coalesce("name", default=""), _name),
        "section": "section",
        "summary": (Coalesce("summary", default=None), html_to_text),
        "visible": Coalesce("visible", default=1),
        "uservisible": Coalesce("uservisible", default=True),
        "modules": (Coalesce("modules", default=[]), [module_spec]),
    }

    sections = glom(data, [section_spec])

    # core_course_get_contents leaves out descriptions that are not shown on the course page,
    # which is most quizzes and assignments: get them from each activity type's own function.
    modules = [m for section in sections for m in section["modules"]]
    missing = {m["modname"] for m in modules
               if not m["description"] or (not m["dates"] and m["modname"] in DATED_TYPES)}
    instances = course_instances(courseid, missing) if missing else {}
    for module in modules:
        instance = instances.get(module["id"])
        if not instance:
            continue
        if not module["description"]:
            module["description"] = short_description(instance.get("intro"))
        if not module["dates"]:
            module["dates"] = instance_dates(instance)

    logger.info(f"Extracted {len(sections)} sections for course {courseid}")
    return sections


# ---------------------------------------------------------------------------
# Tool: get_assignments
# ---------------------------------------------------------------------------


def get_assignments(courseids: list[int] | None = None) -> list[Assignment]:
    params = None
    if courseids:
        params = format_moodle_array_params("courseids", courseids)

    data = get_moodle_api_data(
        APIFunction.mod_assign_get_assignments,
        params=params,
    )

    to_json_file(data, "assignments.json")

    # The response is {"courses": [{"id": ..., "fullname": ..., "assignments": [...]}]}
    courses_data = data.get("courses", [])

    result: list[Assignment] = []
    for course in courses_data:
        course_id = course.get("id", 0)
        course_name = _name(course.get("fullname", ""))
        for assign in course.get("assignments", []):
            result.append(
                {
                    "id": assign.get("id", 0),
                    "cmid": assign.get("cmid", 0),
                    "name": _name(assign.get("name", "")),
                    "duedate": assign.get("duedate") or 0,
                    "cutoffdate": assign.get("cutoffdate") or 0,
                    "intro": html_to_text(assign.get("intro")),
                    "courseid": course_id,
                    "coursename": course_name,
                    "grade_only": bool(assign.get("nosubmissions")),
                    "attachments": [f.get("filename", "") for f in assign.get("introattachments") or []],
                }
            )

    logger.info(f"Extracted {len(result)} assignments across {len(courses_data)} courses")
    return result


# ---------------------------------------------------------------------------
# Tool: get_assignment_status
# ---------------------------------------------------------------------------


def _get_assignment_dates(assignid: int) -> tuple[int, int]:
    """Due date and cut-off date of an assignment, (0, 0) if not found."""
    for assign in get_assignments():
        if assign["id"] == assignid:
            return assign["duedate"] or 0, assign["cutoffdate"] or 0
    logger.warning(f"Assignment {assignid} not found in enrolled courses")
    return 0, 0


def get_assignment_status(assignid: int, with_dates: bool = False) -> AssignmentStatus:
    """Submission and grading status of one assignment.

    mod_assign_get_submission_status does not return the assignment's due
    or cut-off date. With ``with_dates=True`` they are looked up through
    mod_assign_get_assignments (one extra request); otherwise they are 0.
    Internal callers that already have the dates leave it off.
    """
    data = get_moodle_api_data(
        APIFunction.mod_assign_get_submission_status,
        params={"assignid": str(assignid)},
        use_original_data=False,
    )

    to_json_file(data, f"assignment_status_{assignid}.json")

    # Moodle sends JSON null for fields that are not set (e.g. extensionduedate
    # when no extension was granted), so `.get(key, default)` is not enough:
    # coerce None to the default as well, otherwise the AssignmentStatus
    # output schema rejects the result.
    lastattempt = data.get("lastattempt") or {}
    # Group assignments report the submission under "teamsubmission".
    submission = lastattempt.get("teamsubmission") or lastattempt.get("submission") or {}
    submission_status = submission.get("status")
    submitted = submission_status == "submitted"
    # "feedback" is only there once a grade has been released to the student.
    feedback = data.get("feedback") or {}
    grade = feedback.get("grade") or {}
    duedate, cutoffdate = _get_assignment_dates(assignid) if with_dates else (0, 0)

    return {
        "submission_status": submission_status,
        "grading_status": lastattempt.get("gradingstatus"),
        "duedate": duedate,
        "cutoffdate": cutoffdate,
        "extensionduedate": lastattempt.get("extensionduedate") or 0,
        "late": bool(lastattempt.get("late")),
        "submitted": submitted,
        "submitted_at": (submission.get("timemodified") or 0) if submitted else 0,
        "graded": bool(lastattempt.get("graded")) or bool(feedback.get("gradefordisplay")),
        "grade": _text(feedback.get("gradefordisplay"), plain=True),
        "graded_at": grade.get("timemodified") or 0,
    }


# ---------------------------------------------------------------------------
# Tool: get_upcoming_deadlines
# ---------------------------------------------------------------------------


def get_upcoming_deadlines() -> list[UpcomingDeadline]:
    now = now_ts()
    upcoming = [a for a in get_assignments() if not a["grade_only"] and a["duedate"] > now]
    result = _upcoming(upcoming, _statuses(upcoming))
    logger.info(f"Found {len(result)} upcoming deadlines")
    return result


# ---------------------------------------------------------------------------
# Tool: get_grades
# ---------------------------------------------------------------------------


def get_grades(courseid: int | None = None) -> list[CourseGrade] | list[GradeItem]:
    if courseid:
        return _get_course_grades_detail(courseid)
    return _get_course_grades_overview()


def _get_course_grades_overview() -> list[CourseGrade]:
    user_id = _get_user_id()
    data = get_moodle_api_data(
        APIFunction.gradereport_overview_get_course_grades,
        params={"userid": str(user_id)},
    )

    to_json_file(data, "grades_overview.json")

    # Merge course names from get_my_courses
    courses = get_my_courses()
    course_map = {c["id"]: c["fullname"] for c in courses}

    grades = data.get("grades", [])
    result: list[CourseGrade] = []
    for g in grades:
        course_id = g.get("courseid", 0)
        result.append(
            {
                "courseid": course_id,
                "course_name": course_map.get(course_id, "Unknown"),
                "grade": g.get("grade", ""),
                "rank": g.get("rank"),
            }
        )

    logger.info(f"Extracted {len(result)} course grade overviews")
    return result


GRADE_TIMEOUT = 60

STATUS_WORKERS = 6
# Errors that mean no request can succeed, as opposed to one assignment being off limits.
CONNECTION_ERRORS = INVALID_TOKEN_CODES | {"no_token", "invalidlogin", "servicerequireslogin", "network_error",
                                         "http_error", "invalid_response"}
RECENTLY_GRADED_DAYS = 14
DUE_SOON_DAYS = 3

# core_course_get_updates_since names what changed in an activity.
UPDATE_NAMES = {
    "configuration": "settings changed",
    "fileupdated": "file updated",
    "contentfiles": "files changed",
    "grades": "grades changed",
    "introfiles": "description files changed",
    "gradeitems": "grades changed",
    "outcomes": "outcomes changed",
    "comments": "new comments",
    "ratings": "new ratings",
    "completion": "completion changed",
    "submissions": "submission changed",
    "usersubmissions": "submissions changed",
    "discussions": "new or changed discussions",
    "posts": "new posts",
    "entries": "new entries",
    "attempts": "attempts changed",
    "questions": "questions changed",
    "answers": "answers changed",
}


def _text(value, plain: bool = False) -> str | None:
    """Moodle grade values are strings, numbers, HTML or null; give readable text or None.

    plain drops markup and link targets (for names); otherwise HTML becomes text with links.
    """
    if value is None or value == "":
        return None
    if isinstance(value, float):
        value = f"{value:.2f}"
    value = str(value)
    if plain:
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", value)).split())
    elif "<" in value or "&" in value:
        text = html_to_text(value) or ""
    else:
        text = value.strip()
    return text or None


def _get_course_grades_detail(courseid: int) -> list[GradeItem]:
    user_id = _get_user_id()
    params = {"courseid": str(courseid), "userid": str(user_id)}
    try:
        data = get_moodle_api_data(APIFunction.gradereport_user_get_grade_items, params=params,
                                   timeout=GRADE_TIMEOUT)
        to_json_file(data, f"grades_detail_{courseid}.json")
        result = _grade_items(data)
    except MoodleAPIError as e:
        if e.error_code not in {"network_error", "http_error", "invalid_response"}:
            raise
        # Some gradebooks make this call fail; the Moodle app's other grade report still works.
        logger.warning(f"gradereport_user_get_grade_items failed for course {courseid} "
                       f"({e.error_code}); trying gradereport_user_get_grades_table")
        data = get_moodle_api_data(APIFunction.gradereport_user_get_grades_table, params=params,
                                   timeout=GRADE_TIMEOUT)
        to_json_file(data, f"grades_table_{courseid}.json")
        result = _grade_table_items(data)

    logger.info(f"Extracted {len(result)} grade items for course {courseid}")
    return result


def _grade_items(data: dict) -> list[GradeItem]:
    user_grades = data.get("usergrades", [])
    if not user_grades:
        return []
    result: list[GradeItem] = []
    for item in user_grades[0].get("gradeitems", []):
        itemname = item.get("itemname")
        if isinstance(itemname, dict):  # some versions wrap it
            itemname = itemname.get("value")
        itemtype = item.get("itemtype")
        if not itemname:
            itemname = {"course": "Course total", "category": "Category total"}.get(itemtype, "(unnamed)")
        result.append({
            "itemname": _text(itemname, plain=True) or "(unnamed)",
            "itemtype": itemtype,
            "grade": _text(item.get("gradeformatted")) or _text(item.get("graderaw")),
            "range": _text(item.get("rangeformatted")),
            "percentage": _text(item.get("percentageformatted")),
            "weight": _text(item.get("weightformatted")),
            "feedback": _text(item.get("feedback")),
        })
    return result


def _grade_table_items(data: dict) -> list[GradeItem]:
    """Rows of gradereport_user_get_grades_table: every cell is {"content": html, ...}."""
    tables = data.get("tables", [])
    if not tables:
        return []
    result: list[GradeItem] = []
    for row in tables[0].get("tabledata", []):
        if not isinstance(row, dict) or "grade" not in row:
            continue  # category headings and spacer rows
        def cell(key, plain=False):
            value = row.get(key)
            return _text(value.get("content"), plain) if isinstance(value, dict) else None

        name_cell = row.get("itemname") or {}
        name_html = name_cell.get("content", "") if isinstance(name_cell, dict) else ""
        itemtype = "mod" if "/mod/" in name_html else None  # the table does not say more
        result.append({
            "itemname": cell("itemname", plain=True) or "(unnamed)",
            "itemtype": itemtype,
            "grade": cell("grade"),
            "range": cell("range"),
            "percentage": cell("percentage"),
            "weight": cell("weight"),
            "feedback": cell("feedback"),
        })
    return result


# ---------------------------------------------------------------------------
# Tool: search_course_materials
# ---------------------------------------------------------------------------


def search_course_materials(query: str) -> list[SearchResult]:
    """Search the user's course materials for a query string.

    Moodle global search (core_search_*) is an optional subsystem that is
    disabled by default and needs a configured search engine, so it cannot be
    relied on. Instead we search client-side over the contents of the enrolled
    courses, matching section names, activity names, file names and activity
    descriptions. A result has the whole query in it, or every word of it.
    """
    needle = " ".join(_normalize(query).split())
    # "Chapter 6" / "第六章" / "ch6" is one term, so "6" alone does not match every date.
    terms = re.findall(r"chapter \d+|\S+", needle)
    results: list[SearchResult] = []
    if not needle:
        return results

    for course in get_my_courses():
        try:
            sections = get_course_content(course["id"])
        except MoodleAPIError as e:
            logger.warning(f"Skipping course {course['id']} in search: {e}")
            continue

        for section in sections:
            section_name = section.get("name") or ""
            for module in section.get("modules", []):
                name = module.get("name") or ""
                filenames = [
                    c.get("filename", "")
                    for c in (module.get("contents") or [])
                    if isinstance(c, dict)
                ]
                haystack = " ".join(_normalize(" ".join([name, section_name, *filenames,
                                                          module.get("description") or ""])).split())
                if needle in haystack or all(term in haystack for term in terms):
                    results.append(
                        {
                            "title": name,
                            "url": module.get("url") or "",
                            "content": section_name,
                            "course_name": course.get("fullname"),
                        }
                    )

    logger.info(f"Search for '{query}' matched {len(results)} materials")
    return results


# ---------------------------------------------------------------------------
# Tool: semester_dashboard
# ---------------------------------------------------------------------------


def semester_dashboard() -> SemesterDashboard:
    courses: list[Course] = []
    try:
        courses = get_my_courses()
    except Exception as e:
        logger.warning(f"Failed to fetch courses for dashboard: {e}")

    # The summary is built on these: if they cannot be read, say so instead of reporting zeros.
    assignments = get_assignments()
    statuses = _statuses(assignments)

    grade_overview: list[CourseGrade] = []
    try:
        grade_overview = _get_course_grades_overview()
    except Exception as e:
        logger.warning(f"Failed to fetch grades for dashboard: {e}")

    dashboard_courses: list[SemesterDashboardCourse] = []
    for c in courses:
        progress = c["progress"]
        try:
            progress = _progress(c, assignments, statuses)["progress_percentage"]
        except Exception as e:
            logger.warning(f"Could not work out progress for course {c['id']}: {e}")
        dashboard_courses.append(
            {
                "id": c["id"],
                "fullname": c["fullname"],
                "shortname": c["shortname"],
                "progress": progress,
                "grade": _course_grade(grade_overview, c["id"]),
            }
        )

    return {
        "courses": dashboard_courses,
        "upcoming_deadlines": _upcoming(assignments, statuses),
        "recent_grades": _recent_grades(assignments, statuses, now_ts() - RECENTLY_GRADED_DAYS * DAY),
    }


# ---------------------------------------------------------------------------
# Tool: get_actionable_tasks
# ---------------------------------------------------------------------------


def get_actionable_tasks() -> list[ActionableTask]:
    """Returns prioritized list of tasks needing action, sorted by urgency."""
    assignments = get_assignments()
    tasks = _tasks(assignments, _statuses(assignments))
    logger.info(f"Found {len(tasks)} actionable tasks")
    return tasks


# ---------------------------------------------------------------------------
# Tool: get_overdue_assignments
# ---------------------------------------------------------------------------


def get_overdue_assignments() -> list[OverdueAssignment]:
    """Returns assignments past due date that are unsubmitted, sorted by most overdue first."""
    now = now_ts()
    past = [a for a in get_assignments() if not a["grade_only"] and 0 < a["duedate"] < now]
    overdue = _overdue(past, _statuses(past))
    logger.info(f"Found {len(overdue)} overdue assignments")
    return overdue


# ---------------------------------------------------------------------------
# Tool: get_recent_activity
# ---------------------------------------------------------------------------


def get_recent_activity(since: int | None = None) -> list[RecentActivity]:
    """Returns recent activity/updates across courses."""
    if since is None:
        since = now_ts() - 7 * DAY

    activities: list[RecentActivity] = []
    errors: list[MoodleAPIError] = []
    courses = get_my_courses()
    for course in courses:
        try:
            data = get_moodle_api_data(
                APIFunction.core_course_get_updates_since,
                params={"courseid": str(course["id"]), "since": str(since)},
            )
        except MoodleAPIError as e:
            logger.warning(f"Course updates API unavailable for course {course['id']}: {e}")
            errors.append(e)
            continue
        to_json_file(data, f"course_updates_{course['id']}.json")

        # {"instances": [{"contextlevel": "module", "id": <cmid>, "updates": [{"name", "timeupdated"}]}]}
        instances = [i for i in (data.get("instances") or []) if i.get("updates")]
        if not instances:
            continue
        try:
            modules = _modules(_raw_contents(course["id"]))
        except MoodleAPIError as e:
            logger.warning(f"Could not name the updated activities in course {course['id']}: {e}")
            modules = {}

        for inst in instances:
            updates = sorted(inst["updates"], key=lambda u: u.get("timeupdated") or 0, reverse=True)
            when = max(u.get("timeupdated") or 0 for u in updates)
            changes = ", ".join(dict.fromkeys(UPDATE_NAMES.get(u.get("name"), u.get("name") or "changed")
                                              for u in updates))
            module = modules.get(inst.get("id")) or {}
            if inst.get("contextlevel") == "module":
                what = f"{_name(module.get('name')) or 'Activity ' + str(inst.get('id'))} ({module.get('modname', 'activity')})"
            else:
                what = inst.get("contextlevel") or "course"
            activities.append(
                {
                    "course": course["fullname"],
                    "type": module.get("modname") or inst.get("contextlevel") or "update",
                    "description": f"{what}: {changes}" + ("" if when else " (time not given by Moodle)"),
                    "timestamp": when,
                    "timestamp_formatted": iso(when),
                    "url": module.get("url"),
                }
            )

    if errors and len(errors) == len(courses):
        raise errors[0]

    # Newest first; changes without a time go last.
    activities.sort(key=lambda x: x["timestamp"], reverse=True)
    logger.info(f"Found {len(activities)} recent activities since {since}")
    return activities


# ---------------------------------------------------------------------------
# Tool: get_course_announcements
# ---------------------------------------------------------------------------


def get_course_announcements(courseid: int | None = None) -> list[CourseAnnouncement]:
    """Gets announcements from course news forums."""
    announcements: list[CourseAnnouncement] = []

    courses = get_my_courses()
    if courseid:
        course_ids = [courseid]
        course_map = {c["id"]: c["fullname"] for c in courses if c["id"] == courseid}
    else:
        course_ids = [c["id"] for c in courses]
        course_map = {c["id"]: c["fullname"] for c in courses}

    params = format_moodle_array_params("courseids", course_ids)
    try:
        forums_data = get_moodle_api_data(
            APIFunction.mod_forum_get_forums_by_courses,
            params=params,
        )
    except MoodleAPIError as e:
        logger.warning(f"Forum API unavailable: {e}")
        return announcements

    to_json_file(forums_data, "forums.json")

    forums_list = forums_data if isinstance(forums_data, list) else forums_data.get("forums", [])

    # News forums ("公告") hold the announcements.
    for forum in forums_list:
        if forum.get("type", "") != "news":
            continue

        forum_id = forum.get("id", 0)
        course_name = course_map.get(forum.get("course", 0), "")

        try:
            discussions_data = get_moodle_api_data(
                APIFunction.mod_forum_get_forum_discussions,
                # page defaults to -1; Moodle computes the offset as page * perpage
                params={"forumid": str(forum_id), "page": "0", "perpage": "20"},
            )
        except MoodleAPIError as e:
            logger.warning(f"Could not get discussions for forum {forum_id}: {e}")
            continue

        to_json_file(discussions_data, f"forum_discussions_{forum_id}.json")

        discussion_list = discussions_data.get("discussions", []) if isinstance(discussions_data, dict) else discussions_data
        for disc in discussion_list:
            created = disc.get("created", 0) or disc.get("timemodified", 0)
            announcements.append(
                {
                    "id": disc.get("id", 0),
                    "subject": _text(disc.get("subject"), plain=True) or "",
                    "message": html_to_text(disc.get("message")) or "",
                    "course": course_name,
                    "author": disc.get("userfullname", ""),
                    "date": created,
                    "date_formatted": iso(created) or "",
                }
            )

    announcements.sort(key=lambda x: x["date"], reverse=True)
    logger.info(f"Found {len(announcements)} announcements")
    return announcements


# ---------------------------------------------------------------------------
# Tool: get_course_health
# ---------------------------------------------------------------------------


def get_course_health(courseid: int) -> CourseHealth:
    """Overall health check for a course: progress, grades, unsubmitted/overdue counts."""
    now = now_ts()
    courses = get_my_courses()
    course = next((c for c in courses if c["id"] == courseid), None)
    course_name = course["fullname"] if course else ""

    sections: list[dict] = []
    try:
        sections = _raw_contents(courseid)
    except MoodleAPIError as e:
        logger.warning(f"Could not fetch course content for course {courseid}: {e}")

    assignments = [a for a in get_assignments(courseids=[courseid]) if not a["grade_only"]]
    statuses = _statuses(assignments)

    progress = None
    if course:
        try:
            progress = _progress(course, assignments, statuses, sections)["progress_percentage"]
        except Exception as e:
            logger.warning(f"Could not work out progress for course {courseid}: {e}")

    grade = None
    try:
        grade = _course_grade(_get_course_grades_overview(), courseid)
    except Exception as e:
        logger.warning(f"Could not fetch the grade overview: {e}")
    if grade is None:
        try:
            grade = next((item["grade"] for item in _get_course_grades_detail(courseid)
                          if item["itemtype"] == "course" and item["grade"]), None)
        except Exception as e:
            logger.warning(f"Could not fetch grades for course {courseid}: {e}")

    unsubmitted = [a for a in assignments if a["id"] in statuses and not statuses[a["id"]]["submitted"]]
    overdue = [a for a in unsubmitted if 0 < a["duedate"] < now]

    # The newest file in the course: when a teacher last uploaded or replaced something.
    last = max((c.get("timemodified") or c.get("timecreated") or 0
                for m in _modules(sections).values() for c in m.get("contents") or []), default=0)

    return {
        "courseid": courseid,
        "coursename": course_name,
        "progress": progress,
        "grade": grade,
        "unsubmitted_count": len(unsubmitted),
        "overdue_count": len(overdue),
        "total_assignments": len(assignments),
        "last_activity": iso(last),
    }


# ---------------------------------------------------------------------------
# Tool: get_course_progress
# ---------------------------------------------------------------------------


def get_course_progress(courseid: int | None = None) -> list[CourseProgress]:
    """Progress/completion for courses. Optionally specify a course ID, or get all courses."""
    courses = get_my_courses()
    if courseid:
        courses = [c for c in courses if c["id"] == courseid]

    assignments = get_assignments(courseids=[c["id"] for c in courses]) if courses else []
    statuses: dict[int, AssignmentStatus] = {}
    results: list[CourseProgress] = []
    for course in courses:
        try:
            sections = _raw_contents(course["id"])
        except MoodleAPIError as e:
            logger.warning(f"Could not fetch course content for course {course['id']}: {e}")
            sections = []
        if not _tracked_completion(sections)[1]:
            own = [a for a in assignments if a["courseid"] == course["id"]]
            statuses.update(_statuses(own))
        results.append(_progress(course, assignments, statuses, sections))

    logger.info(f"Calculated progress for {len(results)} courses")
    return results


# ---------------------------------------------------------------------------
# Tool: get_study_load
# ---------------------------------------------------------------------------


def get_study_load() -> StudyLoad:
    """Assignments still to come (from this week on), counted per week."""
    this_monday, _ = week_bounds()
    start = int(this_monday.timestamp())
    relevant = [a for a in get_assignments() if not a["grade_only"] and a["duedate"] >= start]

    if not relevant:
        return {"weeks": [], "total_assignments": 0, "heaviest_week": None, "average_per_week": 0.0}

    week_map: dict[str, list[Assignment]] = defaultdict(list)
    for a in relevant:
        week_map[week_start(a["duedate"]).date().isoformat()].append(a)

    weeks: list[WeekLoad] = []
    for monday, week_assignments in sorted(week_map.items()):
        count = len(week_assignments)
        weeks.append(
            {
                "week_start": monday,
                "week_end": (datetime.fromisoformat(monday) + timedelta(days=6)).date().isoformat(),
                "assignment_count": count,
                "courses": sorted(set(a["coursename"] for a in week_assignments)),
                "load_level": "light" if count <= 2 else "medium" if count <= 4 else "heavy",
            }
        )

    heaviest = max(weeks, key=lambda w: w["assignment_count"])
    total = sum(w["assignment_count"] for w in weeks)
    return {
        "weeks": weeks,
        "total_assignments": total,
        "heaviest_week": heaviest["week_start"],
        "average_per_week": round(total / len(weeks), 1),
    }


# ---------------------------------------------------------------------------
# Tool: daily_briefing
# ---------------------------------------------------------------------------


def daily_briefing() -> DailyBriefing:
    """Aggregated daily summary: overdue count, today's deadlines, recent grades, upcoming events, actionable tasks."""
    today_start, today_end = day_bounds()

    # The summary is built on these: if they cannot be read, say so instead of reporting zeros.
    assignments = get_assignments()
    statuses = _statuses(assignments)

    start, end = int(today_start.timestamp()), int(today_end.timestamp())
    today_deadlines = [d for d in _upcoming(assignments, statuses) if start <= d["duedate"] < end]

    upcoming_events: list[UpcomingEvent] = []
    try:
        upcoming_events = get_upcoming_events()
    except Exception as e:
        logger.warning(f"Failed to fetch events for briefing: {e}")

    urgency_counts: dict[str, int] = {}
    for t in _tasks(assignments, statuses):
        urgency_counts[t["urgency"]] = urgency_counts.get(t["urgency"], 0) + 1

    return {
        "date": today_start.date().isoformat(),
        "overdue_count": len(_overdue(assignments, statuses)),
        "today_deadlines": today_deadlines,
        "recent_grades": _recent_grades(assignments, statuses, now_ts() - 7 * DAY),
        "upcoming_events": upcoming_events,
        "actionable_tasks_summary": [{"urgency": k, "count": v} for k, v in urgency_counts.items()],
    }


# ---------------------------------------------------------------------------
# Tool: weekly_review
# ---------------------------------------------------------------------------


def weekly_review() -> WeeklyReview:
    """This week (Monday to Sunday, local time): what was handed in and graded, and what is coming."""
    monday, next_monday = week_bounds()
    start, end = int(monday.timestamp()), int(next_monday.timestamp())

    # The summary is built on these: if they cannot be read, say so instead of reporting zeros.
    assignments = get_assignments()
    statuses = _statuses(assignments)

    submitted_count = sum(1 for s in statuses.values() if start <= s["submitted_at"] < end)
    graded_count = sum(1 for s in statuses.values() if s["graded"] and start <= s["graded_at"] < end)
    # Due from now until the end of next week.
    upcoming = [d for d in _upcoming(assignments, statuses) if d["duedate"] < end + 7 * DAY]

    progress_summary: list[CourseProgress] = []
    try:
        progress_summary = get_course_progress()
    except Exception as e:
        logger.warning(f"Failed to fetch progress for weekly review: {e}")

    return {
        "week_start": monday.date().isoformat(),
        "week_end": (next_monday - timedelta(days=1)).date().isoformat(),
        "submitted_count": submitted_count,
        "graded_count": graded_count,
        "upcoming_deadlines": upcoming,
        "overdue_count": len(_overdue(assignments, statuses)),
        "progress_summary": progress_summary,
    }


# ---------------------------------------------------------------------------
# Tool: ask_moodle
# ---------------------------------------------------------------------------


def ask_moodle(question: str) -> MoodleAnswer:
    """Answer a question in plain words (English or Chinese) by looking in the right places.

    Recognises deadlines, grades, courses, assignments, announcements, schedule, exams and
    material searches, a course named in the question, and today / tomorrow / this week / next week.
    """
    q = question.lower()
    sources_used: list[str] = []
    items: list[dict] = []
    answer: list[str] = []

    sources = {source for source, words in _QUESTION_KEYWORDS.items() if _mentions(q, words)}
    window = _question_window(question)

    all_courses = get_my_courses()
    named = [c for c in all_courses if any(n.lower() in q for n in _course_names(c["fullname"]))]
    courses = named or all_courses
    course_ids = {c["id"] for c in courses}
    if named:
        answer.append("About " + ", ".join(c["fullname"] for c in named) + ".")
    if not sources:
        sources = {"deadlines", "assignments", "exams", "announcements"} if named else {"deadlines", "courses"}
    if window and not sources & {"deadlines", "schedule", "assignments", "exams"}:
        sources.add("deadlines")

    def in_window(timestamp: int | None) -> bool:
        return window is None or bool(timestamp and window[0] <= timestamp < window[1])

    def attempt(source: str, fetch):
        try:
            fetch()
            sources_used.append(source)
        except Exception as e:
            answer.append(f"Could not read {source}: {e}")

    def deadlines():
        found = [d for d in get_upcoming_deadlines()
                 if (not named or d["course_name"] in {c["fullname"] for c in named}) and in_window(d["duedate"])]
        items.extend({"type": "deadline", "data": d} for d in found[:10])
        answer.append(f"{len(found)} upcoming deadline(s)." if found else "No upcoming deadlines.")

    def assignments():
        tasks = [t for t in get_actionable_tasks()
                 if (not named or t["course"] in {c["fullname"] for c in named}) and in_window(t["duedate"] or None)]
        open_tasks = [t for t in tasks if t["urgency"] != "recently_graded"]
        items.extend({"type": "task", "data": t} for t in open_tasks[:10])
        answer.append(f"{len(open_tasks)} assignment(s) to do, "
                      f"{sum(1 for t in open_tasks if t['urgency'] == 'overdue')} overdue.")

    def grades():
        overview = [g for g in _get_course_grades_overview() if g["courseid"] in course_ids]
        graded = [g for g in overview if _course_grade(overview, g["courseid"])]
        items.extend({"type": "grade", "data": g} for g in graded)
        answer.append(f"Course totals for {len(graded)} course(s)." if graded else "No course grades yet.")
        if named:
            for course in named:
                items.extend({"type": "grade_item", "data": {"course": course["fullname"], **g}}
                             for g in _get_course_grades_detail(course["id"]))

    def course_list():
        items.extend({"type": "course", "data": {"id": c["id"], "name": c["fullname"]}} for c in courses)
        answer.append(f"Enrolled in {len(all_courses)} course(s).")

    def announcements():
        found = [a for c in named for a in get_course_announcements(c["id"])] if named else get_course_announcements()
        items.extend({"type": "announcement", "data": a} for a in found[:5])
        answer.append(f"{len(found)} announcement(s)." if found else "No announcements.")

    def schedule():
        events = get_upcoming_events()
        if named:
            events = [e for e in events if any(n.lower() in (e["popupname"] + e["name"]).lower()
                                               for c in named for n in _course_names(c["fullname"]))] or events
        items.extend({"type": "event", "data": e} for e in events[:10])
        answer.append(f"{len(events)} upcoming calendar event(s).")

    def exams():
        found = _exams(courses)
        words = [w for w in ("期中", "期末", "小考", "midterm", "final", "quiz") if w in q]
        if words:
            found = [e for e in found if any(w in f"{e['name']} {e['description'] or ''}".lower() for w in words)] or found
        items.extend({"type": "exam", "data": e} for e in found[:10])
        answer.append(f"{len(found)} exam(s)/quiz(zes); times and rules are in each description."
                      if found else "No quizzes on Moodle for this; exam details may be in announcements or files.")

    def search():
        query = re.sub(_QUESTION_FILLER, " ", question)
        for word in _QUESTION_KEYWORDS["search"] + [n for c in named for n in _course_names(c["fullname"])]:
            query = re.sub(re.escape(word), " ", query, flags=re.I)
        keywords = _keywords(query)
        found = []
        for course in courses:
            for section in get_course_content(course["id"]):
                for module in section.get("modules") or []:
                    text = " ".join([section.get("name") or "", module.get("name") or "", module.get("description") or "",
                                     *[c.get("filename", "") for c in module.get("contents") or []]])
                    score = _keyword_score(text, keywords) if keywords else 0
                    if score >= 0.4:
                        found.append((score, {"title": module.get("name"), "url": module.get("url"),
                                              "section": section.get("name"), "course": course["fullname"],
                                              "type": module.get("modname")}))
        found.sort(key=lambda f: -f[0])
        items.extend({"type": "search_result", "data": f} for _, f in found[:8])
        answer.append(f"{len(found)} matching item(s) in the course materials." if found
                      else "Nothing in the course materials matched.")

    fetchers = {"deadlines": deadlines, "assignments": assignments, "grades": grades, "courses": course_list,
                "announcements": announcements, "schedule": schedule, "exams": exams, "search": search}
    for source, fetch in fetchers.items():
        if source in sources:
            attempt(source, fetch)

    return {
        "question": question,
        "answer": " ".join(answer) if answer else "No relevant information found.",
        "data_sources": sources_used,
        "relevant_items": items,
    }


# ---------------------------------------------------------------------------
# Tool: analyze_assignment
# ---------------------------------------------------------------------------


def _extract_requirements_from_intro(intro: str | None) -> list[RequirementItem]:
    """Requirements in an assignment description (plain text from get_assignments), English or Chinese."""
    if not intro:
        return []
    text = html_to_text(intro) if "<" in intro else intro

    requirements: list[RequirementItem] = []
    for piece in _requirement_pieces(text):
        lowered = piece.lower()
        category = _category(lowered)
        if _mentions(lowered, _NOT_NEEDED):
            priority = "optional"
        elif _mentions(lowered, _MUST):
            priority = "must"
        elif _mentions(lowered, _SHOULD):
            priority = "should"
        else:
            priority = "optional"
        requirements.append({"requirement": piece, "category": category, "priority": priority, "source": "intro"})
    return requirements


def analyze_assignment(assignid: int) -> AssignmentAnalysis:
    """Comprehensive analysis of an assignment: status, requirements, materials, progress."""
    now = now_ts()
    assignment = _find_assignment(assignid, "analyze_assignment")

    status = None
    try:
        status = get_assignment_status(assignid)
    except Exception as e:
        logger.warning(f"Could not get status for assignment {assignid}: {e}")
    submitted = bool(status and status["submitted"])

    duedate = assignment["duedate"]
    days_remaining = (duedate - now) // DAY if duedate > 0 else None

    intro = assignment.get("intro")
    requirements = _extract_requirements_from_intro(intro)

    course_progress = None
    try:
        course = next((c for c in get_my_courses() if c["id"] == assignment["courseid"]), None)
        if course:
            course_progress = _progress(course)["progress_percentage"]
    except Exception as e:
        logger.warning(f"Could not work out progress for course {assignment['courseid']}: {e}")

    materials_count = 0
    try:
        materials_count = len(_materials_for(assignment))
    except Exception as e:
        logger.warning(f"Could not fetch course content for course {assignment['courseid']}: {e}")

    return {
        "assignment_id": assignid,
        "assignment_name": assignment["name"],
        "course_name": assignment["coursename"],
        "status": status["submission_status"] if status else None,
        "submitted": submitted,
        "graded": bool(status and status["graded"]),
        "duedate": duedate,
        "duedate_formatted": iso(duedate),
        "days_remaining": days_remaining,
        "is_overdue": 0 < duedate < now and not submitted and not assignment["grade_only"],
        "intro_length": len(intro) if intro else 0,
        "has_intro": bool(intro and intro.strip()),
        "requirements_count": len(requirements),
        "requirements": requirements[:10],
        "relevant_materials_count": materials_count,
        "course_progress": course_progress,
        # The grade of this assignment, once released.
        "course_grade": status["grade"] if status else None,
    }


# ---------------------------------------------------------------------------
# Tool: extract_assignment_requirements
# ---------------------------------------------------------------------------


def extract_assignment_requirements(assignid: int) -> AssignmentRequirements:
    """Extract and structure requirements, deliverables, constraints, and evaluation criteria from an assignment."""
    return _requirements_for(_find_assignment(assignid, "extract_assignment_requirements"))


# ---------------------------------------------------------------------------
# Tool: find_relevant_materials
# ---------------------------------------------------------------------------


def find_relevant_materials(assignid: int) -> RelevantMaterials:
    """Course materials for an assignment, nearest first, plus matches for its name in all courses."""
    assignment = _find_assignment(assignid, "find_relevant_materials")

    content_items: list[MaterialItem] = []
    try:
        content_items = _materials_for(assignment)
    except MoodleAPIError as e:
        logger.warning(f"Could not fetch course content for course {assignment['courseid']}: {e}")

    # Matches for the assignment's name in every course, for names such as "Chapter 6 project". Only
    # English words are searched: a search needs all of them, which Chinese character pairs rarely meet.
    search_results: list[MaterialItem] = []
    keywords = [k for k in _keywords(assignment["name"]) if k.isascii() and not re.fullmatch(r"[a-z]+\d+", k)]
    if keywords:
        seen = {item["url"] for item in content_items}
        try:
            for r in search_course_materials(" ".join(keywords[:3]))[:10]:
                if r.get("url") in seen:
                    continue
                search_results.append(
                    {
                        "title": r.get("title", ""),
                        "type": "search_result",
                        "course_name": r.get("course_name") or assignment["coursename"],
                        "relevance_score": round(_keyword_score(r.get("title", ""), keywords), 2),
                        "url": r.get("url"),
                        "description": r.get("content"),
                        "section": None,
                        "reason": "its name matches the assignment's name",
                    }
                )
        except Exception as e:
            logger.warning(f"Could not search course materials: {e}")

    return {
        "assignment_id": assignid,
        "assignment_name": assignment["name"],
        "course_name": assignment["coursename"],
        "course_content_items": content_items,
        "search_results": search_results,
        "total_count": len(content_items) + len(search_results),
    }


# ---------------------------------------------------------------------------
# Tool: decompose_task
# ---------------------------------------------------------------------------


def decompose_task(assignid: int) -> TaskDecomposition:
    """Break down an assignment into subtasks with estimated effort and dependencies."""
    assignment = _find_assignment(assignid, "decompose_task")
    return _decompose(assignment, _requirements_for(assignment), _safe_materials(assignment))


# ---------------------------------------------------------------------------
# Tool: create_implementation_plan
# ---------------------------------------------------------------------------


def create_implementation_plan(assignid: int) -> ImplementationPlan:
    """Create a step-by-step implementation plan for completing an assignment."""
    now = now_ts()
    assignment = _find_assignment(assignid, "create_implementation_plan")
    duedate = assignment["duedate"]
    remaining = duedate - now if duedate > 0 else None
    days_remaining = remaining // DAY if remaining is not None else None

    materials = _safe_materials(assignment)
    requirements = _requirements_for(assignment)
    decomposition = _decompose(assignment, requirements, materials)

    if remaining is None or remaining <= 0:
        duration_map = {"high": "5-10 hours", "medium": "2-4 hours", "low": "1-2 hours"}
    elif remaining < 2 * DAY:
        duration_map = {"high": "1-2 hours", "medium": "30-60 minutes", "low": "15-30 minutes"}
    elif remaining < 4 * DAY:
        duration_map = {"high": "3-5 hours", "medium": "1-3 hours", "low": "30-60 minutes"}
    elif remaining < 8 * DAY:
        duration_map = {"high": "5-10 hours", "medium": "2-4 hours", "low": "1-2 hours"}
    else:
        duration_map = {"high": "1-3 days", "medium": "4-8 hours", "low": "1-2 hours"}

    titles = [m["title"] for m in materials]
    steps: list[PlanStep] = []
    for number, subtask in enumerate(decomposition["subtasks"], start=1):
        if subtask["title"] == "Review course materials":
            resources = titles[:5]
        elif subtask["category"] == "writing":
            resources = titles[:2]
        else:
            resources = []
        steps.append(
            {
                "step_number": number,
                "title": subtask["title"],
                "description": subtask["description"],
                "subtask_ids": [subtask["id"]],
                "estimated_duration": duration_map.get(subtask["estimated_effort"], "1-2 hours"),
                "resources": resources,
            }
        )

    milestones: list[str] = []
    path = decomposition["critical_path"]
    for i, step_id in enumerate(path):
        task = next((s for s in decomposition["subtasks"] if s["id"] == step_id), None)
        if task:
            label = "Start" if i == 0 else "Final" if i == len(path) - 1 else "Checkpoint"
            milestones.append(f"{label}: {task['title']}")

    risk_factors: list[str] = []
    if remaining is not None:
        if remaining < 0:
            risk_factors.append(f"The assignment is {_time_left(remaining)}")
        elif remaining < DAY:
            risk_factors.append(f"Very tight deadline: {_time_left(remaining)}")
        elif remaining < 3 * DAY:
            risk_factors.append(f"Short deadline ({_time_left(remaining)}): do the critical path first")
    if not assignment.get("intro") or len(assignment.get("intro") or "") < 50:
        risk_factors.append("The description on Moodle is short: check the course materials and announcements, "
                            "or ask the teacher")
    if decomposition["estimated_total_effort"] == "high":
        risk_factors.append("A lot of work: start early")
    if not materials:
        risk_factors.append("No course materials found near this assignment")

    return {
        "assignment_id": assignid,
        "assignment_name": assignment["name"],
        "course_name": assignment["coursename"],
        "duedate": duedate,
        "duedate_formatted": iso(duedate),
        "days_remaining": days_remaining,
        "total_steps": len(steps),
        "steps": steps,
        "milestones": milestones,
        "risk_factors": risk_factors,
    }


# ---------------------------------------------------------------------------
# Helpers: assignment status
# ---------------------------------------------------------------------------


def _statuses(assignments: list[Assignment]) -> dict[int, AssignmentStatus]:
    """Submission status of each assignment that takes submissions, a few requests at a time.

    An assignment whose status cannot be read is left out. If none can be read because the
    connection or the token is bad, that error is raised, so it is not mistaken for "nothing to do".
    """
    wanted = [a for a in assignments if not a["grade_only"]]
    if not wanted:
        return {}

    def one(assign):
        try:
            return assign["id"], get_assignment_status(assign["id"]), None
        except MoodleAPIError as e:
            logger.warning(f"Could not get status for assignment {assign['id']}: {e}")
            return assign["id"], None, e

    with ThreadPoolExecutor(max_workers=min(STATUS_WORKERS, len(wanted))) as pool:
        results = list(pool.map(one, wanted))
    statuses = {assignid: status for assignid, status, _ in results if status is not None}
    errors = [error for _, _, error in results if error is not None]
    if errors and not statuses and errors[0].error_code in CONNECTION_ERRORS:
        raise errors[0]
    return statuses


def _deadline(assign: Assignment, status: AssignmentStatus | None) -> UpcomingDeadline:
    return {
        "assignment_id": assign["id"],
        "assignment_name": assign["name"],
        "course_name": assign["coursename"],
        "duedate": assign["duedate"],
        "duedate_formatted": iso(assign["duedate"]),
        "submitted": bool(status and status["submitted"]),
        "submission_status": status["submission_status"] if status else None,
    }


def _upcoming(assignments: list[Assignment], statuses: dict[int, AssignmentStatus]) -> list[UpcomingDeadline]:
    now = now_ts()
    result = [_deadline(a, statuses.get(a["id"])) for a in assignments
              if not a["grade_only"] and a["duedate"] > now]
    result.sort(key=lambda d: d["duedate"])
    return result


def _overdue(assignments: list[Assignment], statuses: dict[int, AssignmentStatus]) -> list[OverdueAssignment]:
    now = now_ts()
    overdue: list[OverdueAssignment] = []
    for assign in assignments:
        status = statuses.get(assign["id"])
        if assign["grade_only"] or not 0 < assign["duedate"] < now or not status or status["submitted"]:
            continue
        overdue.append(
            {
                "id": assign["id"],
                "name": assign["name"],
                "course": assign["coursename"],
                "duedate": assign["duedate"],
                "duedate_formatted": iso(assign["duedate"]),
                "days_overdue": (now - assign["duedate"]) // DAY,
                "submission_status": status["submission_status"],
            }
        )
    overdue.sort(key=lambda x: x["duedate"])
    return overdue


def _recent_grades(assignments: list[Assignment], statuses: dict[int, AssignmentStatus], since: int) -> list[RecentGrade]:
    grades: list[RecentGrade] = []
    for assign in assignments:
        status = statuses.get(assign["id"])
        if status and status["graded"] and status["graded_at"] >= since:
            grades.append(
                {
                    "assignment_id": assign["id"],
                    "name": assign["name"],
                    "course": assign["coursename"],
                    "grade": status["grade"],
                    "graded_at": status["graded_at"],
                    "graded_at_formatted": iso(status["graded_at"]),
                }
            )
    grades.sort(key=lambda g: g["graded_at"], reverse=True)
    return grades


def _course_grade(overview: list[CourseGrade], courseid: int) -> str | None:
    for g in overview:
        if g["courseid"] == courseid and g["grade"] and g["grade"].strip() not in ("-", ""):
            return g["grade"]
    return None


def _tasks(assignments: list[Assignment], statuses: dict[int, AssignmentStatus]) -> list[ActionableTask]:
    now = now_ts()
    recent = now - RECENTLY_GRADED_DAYS * DAY
    tasks: list[ActionableTask] = []

    for assign in assignments:
        status = statuses.get(assign["id"])
        if assign["grade_only"] or not status:
            continue
        duedate = assign["duedate"]

        if not status["submitted"]:
            if duedate > 0 and duedate < now:
                urgency = "overdue"
            elif duedate > 0 and duedate - now < DUE_SOON_DAYS * DAY:
                urgency = "due_soon"
            elif duedate > 0:
                urgency = "upcoming"
            else:
                urgency = "no_due_date"
            task_status = status["submission_status"] or "not_started"
        elif status["graded"] and status["graded_at"] >= recent:
            urgency = "recently_graded"
            task_status = "graded"
        else:
            continue  # submitted, and either waiting for a grade or graded a while ago

        tasks.append(
            {
                "id": assign["id"],
                "name": assign["name"],
                "course": assign["coursename"],
                "duedate": duedate,
                "duedate_formatted": iso(duedate),
                "status": task_status,
                "urgency": urgency,
                "type": "assignment",
            }
        )

    urgency_order = {"overdue": 0, "due_soon": 1, "upcoming": 2, "recently_graded": 3, "no_due_date": 4}
    tasks.sort(key=lambda t: (urgency_order.get(t["urgency"], 99),
                              t["duedate"] if t["duedate"] > 0 else float("inf")))
    return tasks


# ---------------------------------------------------------------------------
# Helpers: course contents and progress
# ---------------------------------------------------------------------------


def _raw_contents(courseid: int) -> list[dict]:
    """core_course_get_contents with every field (file times, completion state)."""
    return get_moodle_api_data(APIFunction.core_course_get_contents, params={"courseid": str(courseid)}) or []


def _modules(sections: list[dict]) -> dict[int, dict]:
    return {m["id"]: m for section in sections for m in section.get("modules") or [] if "id" in m}


def _tracked_completion(sections: list[dict]) -> tuple[int, int]:
    """(completed, tracked) activities from Moodle's activity completion, as on the course page."""
    completed = tracked = 0
    for section in sections:
        for module in section.get("modules") or []:
            data = module.get("completiondata") or {}
            enabled = module.get("completion", data.get("hascompletion"))
            if not enabled or not data or data.get("istrackeduser") is False or not module.get("uservisible", True):
                continue
            tracked += 1
            if data.get("state") in (1, 2):  # COMPLETION_COMPLETE, COMPLETION_COMPLETE_PASS
                completed += 1
    return completed, tracked


def _progress(course: Course, assignments: list[Assignment] | None = None,
              statuses: dict[int, AssignmentStatus] | None = None,
              sections: list[dict] | None = None) -> CourseProgress:
    """Progress from activity completion if the course tracks it, else the share of assignments handed in."""
    cid = course["id"]
    if sections is None:
        sections = _raw_contents(cid)
    completed, total = _tracked_completion(sections)
    basis = "activity completion" if total else None

    if not total:
        if assignments is None:
            assignments = get_assignments(courseids=[cid])
        own = [a for a in assignments if a["courseid"] == cid and not a["grade_only"]]
        if statuses is None or any(a["id"] not in statuses for a in own):
            statuses = {**(statuses or {}), **_statuses(own)}
        counted = [a for a in own if a["id"] in statuses]
        total = len(counted)
        completed = sum(1 for a in counted if statuses[a["id"]]["submitted"])
        basis = "assignments submitted" if total else None

    return {
        "courseid": cid,
        "coursename": course["fullname"],
        "progress_percentage": round(completed / total * 100, 1) if total else course.get("progress"),
        "completed_activities": completed,
        "total_activities": total,
        "basis": basis,
    }


# ---------------------------------------------------------------------------
# Helpers: assignments, keywords and materials
# ---------------------------------------------------------------------------


_CJK = "㐀-䶿一-鿿豈-﫿"

_STOP_WORDS = {
    "the", "and", "but", "for", "with", "from", "are", "was", "were", "been", "being",
    "have", "has", "had", "does", "did", "will", "would", "could", "should", "may", "might",
    "shall", "can", "this", "that", "these", "those", "its", "not", "lab", "homework",
    "task", "assignment", "project", "work", "exercise", "lesson", "please", "your", "you",
    "due", "date", "total", "pts", "points", "submit", "upload", "file", "files",
}

_STOP_BIGRAMS = {
    "作業", "繳交", "同學", "各位", "請於", "上傳", "檔案", "期限", "以下", "本次", "老師", "助教",
    "一下", "什麼", "時候", "哪些", "可以", "我的", "幫我", "請問", "是否", "有沒", "沒有", "知道",
    "學期", "本學", "時間", "日期", "繳交", "前繳", "交期", "截止", "總分",
}

NEARBY_SECTIONS = 3


def _site() -> str:
    """https://moodle.example from the REST endpoint https://moodle.example/webservice/rest/server.php."""
    return (MOODLE_URL or "").split("/webservice/")[0]


# Activity types that hold something to read or watch.
MATERIAL_TYPES = {"resource", "url", "page", "folder", "book", "imscp", "label"}

# A numbered item: "一、", "（二）", "(3)"; at the start of a line also "1." and "2、".
_INLINE_ENUMERATOR = r"(?:[一二三四五六七八九十]+、|[（(](?:[一二三四五六七八九十]{1,3}|\d{1,2})[）)])"

_ENUMERATOR = r"(?:[一二三四五六七八九十]+[、.．]|[（(](?:[一二三四五六七八九十]{1,3}|\d{1,2})[）)]|\d{1,2}[.、．)](?!\d))"

_CATEGORY_KEYWORDS = [
    # Checked in this order; the first list with a match decides.
    ("constraint", ["must not", "do not", "don't", "cannot", "not allowed", "prohibited", "plagiar",
                    "嚴禁", "禁止", "不得", "不可", "不能", "抄襲", "заборон"]),
    ("evaluation", ["grade", "score", "rubric", "criteria", "evaluat", "assess", "weight", "percent",
                    "point", "pts", "bonus", "penalty",
                    "評分", "配分", "佔分", "占分", "計分", "分計算", "扣分", "加分", "分數", "成績", "總分",
                    "比重", "評量", "оцінк", "бал", "критер", "штра"]),
    ("format", ["format", "length", "words", "pages", "font", "spacing", "margin", "apa", "mla",
                "docx", "pdf", "pptx", "zip", "filename",
                "格式", "檔名", "命名", "頁數", "字數", "字體", "字型", "行距", "邊界", "版面", "封面",
                "排版", "引用", "參考文獻", "標楷體", "明體", "正黑體", "times new roman", "формат", "обсяг", "сторінк", "шрифт"]),
    ("deadline", ["deadline", "due", "no later than", "late",
                  "期限", "截止", "到期", "逾期", "遲交", "補交", "дедлайн", "не пізніш"]),
    ("constraint", ["must", "required", "mandatory", "limit", "maximum", "minimum", "at least", "no more than",
                    "必須", "務必", "一律", "僅", "只接受", "限制", "至少", "最多", "不超過",
                    "обов'язк", "необхід", "ліміт", "максимум", "мінімум"]),
    ("deliverable", ["submit", "write", "create", "develop", "design", "implement", "build", "prepare",
                     "present", "report", "essay", "paper", "project", "portfolio", "upload",
                     "繳交", "上傳", "撰寫", "完成", "製作", "實作", "報告", "程式", "簡報", "提交", "設計",
                     "зда", "напиш", "створ", "розроб", "підготув", "звіт"]),
]

_MUST = ["must", "required", "mandatory", "必須", "務必", "一律", "不得", "禁止", "嚴禁", "不可", "不能",
         "僅接受", "只接受", "僅限", "obov'язк", "обов'язк"]

_NOT_NEEDED = ["無須", "無需", "不需", "不必", "optional", "可選"]

_SHOULD = ["should", "recommend", "建議", "盡量", "儘量", "最好", "鼓勵", "бажано"]


def _find_assignment(assignid: int, tool: str) -> Assignment:
    assignment = next((a for a in get_assignments() if a["id"] == assignid), None)
    if not assignment:
        raise MoodleAPIError("not_found", f"Assignment {assignid} not found", tool)
    return assignment


_CJK_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")}


def _cjk_number(numeral: str) -> int | None:
    """一 to 九十九 (and plain digits) as an int."""
    if numeral.isdigit():
        return int(numeral)
    if "十" in numeral:
        tens, _, ones = numeral.partition("十")
        value = (_CJK_DIGITS.get(tens, 0) if tens else 1) * 10 + (_CJK_DIGITS.get(ones, 0) if ones else 0)
        return value if all(c in _CJK_DIGITS for c in tens + ones) else None
    return _CJK_DIGITS.get(numeral) if len(numeral) == 1 else None


def _normalize(text: str) -> str:
    """Lower case, with chapter numbers written one way: 第六章 / Ch. 6 / CH6 -> "chapter 6"."""
    def chapter(match):
        number = _cjk_number(match.group(1))
        return f" chapter {number} " if number is not None else match.group(0)

    lowered = re.sub(r"第\s*([零一二三四五六七八九十\d]{1,3})\s*章", chapter, text.lower())
    return re.sub(r"(?<![a-z])ch(?:apter|ap)?[\s_.\-]*(\d{1,2})(?!\d)", chapter, lowered)


def _keywords(text: str | None, limit: int = 30) -> list[str]:
    """Search terms in a name or text: English words (3+ letters) and Chinese character pairs."""
    if not text:
        return []
    lowered = _normalize(text)
    # "第六章", "Ch. 6" and "chapter 6" are one search term.
    found: list[str] = re.findall(r"chapter \d+", lowered)
    lowered = re.sub(r"chapter \d+", " ", lowered)
    for word in re.findall(r"[a-z][a-z0-9]{2,}", lowered):
        if word not in _STOP_WORDS:
            found.append(word)
    for run in re.findall(f"[{_CJK}]+", lowered):
        pairs = [run] if len(run) <= 2 else [run[i:i + 2] for i in range(len(run) - 1)]
        found.extend(p for p in pairs if len(p) == 2 and p not in _STOP_BIGRAMS)
    return list(dict.fromkeys(found))[:limit]


def _keyword_score(text: str, keywords: list[str]) -> float:
    """0..1: how many of the keywords appear in the text (five hits count as a full match)."""
    if not text or not keywords:
        return 0.0
    lowered = _normalize(text)
    hits = sum(1 for kw in keywords if kw in lowered)
    return min(hits / min(len(keywords), 5), 1.0)


def _materials_for(assignment: Assignment, limit: int = 10) -> list[MaterialItem]:
    """Course materials for an assignment, each with the reason it was picked.

    Two signals, both guesses: where the assignment sits in the course (in many courses the
    slides of the same section, or of the sections just before it, go with it) and words it
    shares with a material. Where the assignment sits says nothing when it is in a section
    of assignments (a "作業區"), so then only shared words count. Files attached to the
    assignment come first. Nothing is listed on neither signal: an empty list means no match,
    not that the course has no materials.
    """
    sections = _raw_contents(assignment["courseid"])
    name_keywords = _keywords(assignment["name"])
    intro_keywords = [k for k in _keywords(assignment.get("intro"), 20) if k not in name_keywords]

    home = next((i for i, section in enumerate(sections) for m in section.get("modules") or []
                 if m.get("modname") == "assign" and m.get("instance") == assignment["id"]), None)
    if home is not None:
        modules = sections[home].get("modules") or []
        assignments_here = sum(1 for m in modules if m.get("modname") == "assign")
        materials_here = sum(1 for m in modules if m.get("modname") in MATERIAL_TYPES - {"label"})
        if home == 0 or (assignments_here >= 3 and materials_here == 0):
            home = None

    items: list[tuple[float, int, MaterialItem]] = []
    order = 0
    for index, section in enumerate(sections):
        section_name = section.get("name") or ""
        for module in section.get("modules") or []:
            if module.get("modname") not in MATERIAL_TYPES or module.get("uservisible") is False:
                continue
            order += 1
            name = _text(module.get("name"), plain=True) or ""
            filenames = " ".join(c.get("filename", "") for c in module.get("contents") or [] if isinstance(c, dict))
            text = f"{section_name} {name} {filenames} {html_to_text(module.get('description')) or ''}"
            shared = [k for k in name_keywords + intro_keywords if k in _normalize(text)]
            words = 0.7 * _keyword_score(text, name_keywords) + 0.3 * _keyword_score(text, intro_keywords)

            nearness, reasons = 0.0, []
            if home is not None and index != 0:
                distance = home - index
                if 0 <= distance <= NEARBY_SECTIONS:
                    nearness = 1 / (1 + distance)
                    reasons.append("in the same section as the assignment" if distance == 0
                                   else f"{distance} section(s) before the assignment")
                elif distance == -1:
                    nearness = 0.125
                    reasons.append("in the section after the assignment")
            if shared:
                reasons.append("shares: " + ", ".join(shared[:5]))
            score = 0.6 * nearness + 0.4 * words if home is not None else words
            if score <= 0 or (module.get("modname") == "label" and not shared):
                continue
            items.append((score, order, {
                "title": name or section_name,
                "type": module.get("modname", "unknown"),
                "course_name": assignment["coursename"],
                "relevance_score": round(score, 2),
                "url": module.get("url"),
                "description": short_description(module.get("description")),
                "section": section_name,
                "reason": "; ".join(reasons),
            }))

    items.sort(key=lambda item: (-item[0], item[1]))
    found = [item for _, _, item in items[:limit]]

    section = next((section.get("name") or "" for section in sections for m in section.get("modules") or []
                    if m.get("modname") == "assign" and m.get("instance") == assignment["id"]), None)
    attached = [{
        "title": filename,
        "type": "attachment",
        "course_name": assignment["coursename"],
        "relevance_score": 1.0,
        "url": f"{_site()}/mod/assign/view.php?id={assignment['cmid']}" if assignment["cmid"] and _site() else None,
        "description": f"read_course_file(courseid={assignment['courseid']}, moduleid={assignment['cmid']}, "
                       f"filename={filename!r})",
        "section": section,
        "reason": "attached to the assignment",
    } for filename in assignment.get("attachments") or []]
    return (attached + found)[:limit]


_LABEL_KEYWORDS = [
    # A "標籤：" at the start of a piece says what it is about better than the words after it.
    ("deadline", ["期限", "截止", "日期", "deadline", "due"]),
    ("format", ["格式", "檔名", "命名", "頁數", "字體", "字型", "邊界", "行距", "段落", "版面", "圖表", "排版", "封面",
                "引用", "參考文獻", "format", "font", "file name", "filename"]),
    ("evaluation", ["評分", "配分", "佔分", "占分", "計分", "成績", "評量", "grading", "rubric"]),
    ("constraint", ["抄襲", "倫理", "禁止", "限制", "原則", "plagiarism", "rules"]),
    ("information", ["平台", "地點", "教室", "platform", "location"]),
    ("deliverable", ["繳交", "上傳", "需包含", "內容", "submission", "deliverable"]),
]
_WEIGHT = re.compile(r"[（(]\s*(?:佔分|占分|配分)?\s*\d{1,3}\s*%\s*[）)]")


def _category(lowered: str) -> str:
    label, colon, _ = lowered.partition("：")
    if colon and len(label) <= 12:
        found = next((name for name, words in _LABEL_KEYWORDS if _mentions(label, words)), None)
        if found:
            return found
    if _WEIGHT.search(lowered):
        return "evaluation"
    return next((name for name, words in _CATEGORY_KEYWORDS if _mentions(lowered, words)), "information")


def _mentions(lowered: str, words: list[str]) -> bool:
    """Whether lower-cased text has one of the words; English words must start at a word boundary."""
    return any(re.search(r"\b" + re.escape(w), lowered) if w.isascii() else w in lowered for w in words)


def _requirement_pieces(text: str) -> list[str]:
    """Split a description into requirement-sized pieces: lines, sentences, numbered items, "標籤：" items."""
    pieces: list[str] = []
    for line in text.splitlines():
        # A numbered item or a "label：" in the middle of a line starts a new piece.
        line = re.sub(rf"\s+(?={_INLINE_ENUMERATOR})", "\n", line)
        # (Not after an English word: "生成式 AI 使用原則：" is one label.)
        line = re.sub(r"(?<=[^\x00-\x7f])[ \t\u3000]+(?=[^\s：:，。、；]{2,8}：)", "\n", line)
        for part in line.split("\n"):
            for sentence in re.split(r"(?<=[。！？；])\s*|(?<=[.!?;])\s+(?=[A-Z" + _CJK + "])", part):
                sentence = re.sub(rf"^\s*(?:[-•*·▪●○]\s*|{_ENUMERATOR}\s*)", "", sentence).strip()
                # A short piece with no digits or punctuation is a heading ("繳交資訊"), not a requirement.
                if (len(sentence) < 4 or re.fullmatch(r".{0,10}[：:]", sentence)
                        or (len(sentence) <= 8 and not re.search(r"[\d：:，。,.%]", sentence))):
                    continue
                pieces.append(sentence)
    return pieces


def _requirements_for(assignment: Assignment) -> AssignmentRequirements:
    intro = assignment.get("intro") or None
    all_requirements = _extract_requirements_from_intro(intro)

    lists: dict[str, list[str]] = {"deliverable": [], "constraint": [], "evaluation": [], "deadline": []}
    for req in all_requirements:
        lists.get(req["category"], []).append(req["requirement"])
    # A format rule ("僅接受 PDF 檔") is something the submission must meet.
    lists["constraint"].extend(r["requirement"] for r in all_requirements
                               if r["category"] == "format" and r["priority"] == "must")

    if assignment["duedate"] > 0:
        lists["deadline"].append(f"Official due date: {iso(assignment['duedate'])}")
    if not lists["deliverable"]:
        lists["deliverable"].append(assignment["name"] if not assignment["grade_only"] else
                                    f"{assignment['name']} is graded on Moodle; there is nothing to upload")

    counts = [f"{label}: {len(lists[key])}" for key, label in
              (("deliverable", "Deliverables"), ("constraint", "Constraints"),
               ("evaluation", "Evaluation criteria"), ("deadline", "Deadlines")) if lists[key]]
    summary = f"Assignment '{assignment['name']}' in {assignment['coursename']}"
    if counts:
        summary += " — " + ", ".join(counts)
    if not intro:
        summary += " (no description on Moodle; the requirements may be in the course materials or announcements)"

    return {
        "assignment_id": assignment["id"],
        "assignment_name": assignment["name"],
        "course_name": assignment["coursename"],
        "intro": intro,
        "requirements": all_requirements,
        "deliverables": lists["deliverable"],
        "constraints": lists["constraint"],
        "evaluation_criteria": lists["evaluation"],
        "deadlines": lists["deadline"],
        "summary": summary,
    }


def _safe_materials(assignment: Assignment) -> list[MaterialItem]:
    try:
        return _materials_for(assignment)
    except Exception as e:
        logger.warning(f"Could not fetch course content for course {assignment['courseid']}: {e}")
        return []


def _decompose(assignment: Assignment, requirements: AssignmentRequirements,
               materials: list[MaterialItem]) -> TaskDecomposition:
    subtasks: list[SubTask] = []

    def add(title, description, effort, category, dependencies):
        subtasks.append({"id": str(len(subtasks) + 1), "title": title, "description": description,
                         "estimated_effort": effort, "dependencies": dependencies, "category": category})
        return subtasks[-1]["id"]

    understand = add(
        "Understand the assignment",
        f"Read the description of '{assignment['name']}' and list what must be handed in, in which format, by when.",
        "low", "research", [])

    after_research = [understand]
    if materials:
        names = ", ".join(m["title"] for m in materials[:5])
        sections = ", ".join(dict.fromkeys(m["section"] for m in materials[:5] if m["section"]))
        review = add(
            "Review course materials",
            f"Go through the materials closest to this assignment: {names}"
            + (f" (sections: {sections})" if sections else "") + ".",
            "medium", "research", [understand])
        after_research = [review]

    plan = add("Create a work plan", "Outline the approach and split the time until the deadline.",
               "low", "review", [understand])

    previous = [plan, *[d for d in after_research if d != understand]]
    # Short weighted items ("第一部分、...（25%）", "Correctness (60%)") are the parts the work is
    # graded on, whether parts of a report or criteria of a rubric: work through them one by one.
    parts = [r["requirement"] for r in requirements["requirements"]
             if r["category"] == "evaluation" and _WEIGHT.search(r["requirement"]) and len(r["requirement"]) <= 40]
    if len(parts) >= 2:
        for part in parts[:6]:
            previous = [add(f"Work on: {part}", f"Work on '{part}', as the description asks.",
                            "high", "writing", previous)]
    else:
        for deliverable in requirements["deliverables"][:5]:
            short = deliverable if len(deliverable) <= 60 else deliverable[:60] + "..."
            previous = [add(f"Complete: {short}",
                            f"Work on: {deliverable}. Keep to the format and rules in the description.",
                            "high", "writing", previous)]

    checks = requirements["constraints"][:3]
    review_all = add("Review and refine",
                     "Check the work against the requirements"
                     + (": " + "; ".join(checks) if checks else "") + ".",
                     "medium", "review", previous)
    add("Submit the assignment",
        f"Upload the final version to Moodle before the deadline (assignment {assignment['id']}).",
        "low", "submission", [review_all])

    # Critical path: from the first step, always follow the heaviest step that depends on the current one.
    effort_order = {"high": 0, "medium": 1, "low": 2}
    critical_path = [understand]
    while True:
        following = [s for s in subtasks if critical_path[-1] in s["dependencies"]]
        if not following:
            break
        critical_path.append(min(following, key=lambda s: (effort_order.get(s["estimated_effort"], 1),
                                                         -len(s["dependencies"])))["id"])

    efforts = [s["estimated_effort"] for s in subtasks]
    if efforts.count("high") >= 3:
        total = "high"
    elif efforts.count("high") >= 1 or efforts.count("medium") >= 2:
        total = "medium"
    else:
        total = "low"

    return {
        "assignment_id": assignment["id"],
        "assignment_name": assignment["name"],
        "course_name": assignment["coursename"],
        "total_subtasks": len(subtasks),
        "subtasks": subtasks,
        "critical_path": critical_path,
        "estimated_total_effort": total,
    }


def _time_left(seconds: int) -> str:
    if seconds < 0:
        return f"overdue by {(-seconds) // DAY} day(s) and {(-seconds) % DAY // 3600} hour(s)"
    return f"{seconds // DAY} day(s) and {seconds % DAY // 3600} hour(s) left"


# ---------------------------------------------------------------------------
# Helpers: ask_moodle
# ---------------------------------------------------------------------------


_QUESTION_KEYWORDS: dict[str, list[str]] = {
    "deadlines": ["deadline", "due", "overdue", "late", "submit",
                  "截止", "期限", "到期", "繳交", "交作業", "什麼時候交", "遲交", "逾期", "дедлайн"],
    "grades": ["grade", "score", "mark", "result", "gpa", "成績", "分數", "幾分", "總分", "排名", "оцінк", "бал"],
    "courses": ["course", "class", "enrol", "progress", "課程", "哪些課", "修了", "進度", "курс", "предмет"],
    "assignments": ["assignment", "homework", "task", "project", "作業", "報告", "實驗", "專題", "待辦",
                    "要做", "завдання", "робот", "практ"],
    "announcements": ["announcement", "news", "notice", "forum", "公告", "通知", "消息", "討論區", "оголошення"],
    "schedule": ["schedule", "calendar", "event", "upcoming", "timetable", "today", "tomorrow", "this week",
                 "next week", "行事曆", "行程", "活動", "今天", "明天", "本週", "這週", "這周", "下週", "下周",
                 "розклад"],
    "exams": ["exam", "quiz", "midterm", "final", "test", "考試", "考", "期中", "期末", "小考", "測驗"],
    "search": ["search", "find", "look for", "material", "slides", "resource", "找", "搜尋", "講義", "投影片",
               "教材", "檔案", "資料", "знайти", "пошук"],
}

_QUESTION_FILLER = r"請問|幫我|可以|一下|我的|我們|什麼|甚麼|哪些|哪裡|嗎|呢|的|了|有|是|在|？|\?|。|，|,|！|!"


def _course_names(fullname: str) -> list[str]:
    """Ways a student might name a course: "115.1【資工系】CS161A001 微積分(上) Calculus (I)" -> 微積分, calculus."""
    name = re.sub(r"【[^】]*】|\[[^\]]*\]|\b[A-Z]{2,}\d[\dA-Z]{3,}\b|^\s*[\d.]+", " ", fullname)
    names = [run for run in re.findall(f"[{_CJK}]{{2,}}", name)]
    english = re.sub(r"\([^)]*\)|（[^）]*）", " ", re.sub(f"[{_CJK}]+", " ", name))
    english = " ".join(re.findall(r"[A-Za-z][A-Za-z&]+", english)).lower()
    if len(english) >= 4:
        names.append(english)
    return names


def _question_window(question: str) -> tuple[int, int] | None:
    """The time span a question asks about (今天/明天/本週/下週), as unix timestamps."""
    q = question.lower()
    if "今天" in q or "today" in q:
        start, end = day_bounds()
    elif "明天" in q or "tomorrow" in q:
        start, end = day_bounds(1)
    elif any(w in q for w in ("下週", "下周", "next week")):
        monday, _ = week_bounds()
        start, end = monday + timedelta(days=7), monday + timedelta(days=14)
    elif any(w in q for w in ("本週", "這週", "這周", "this week")):
        start, end = week_bounds()
    else:
        return None
    return int(start.timestamp()), int(end.timestamp())


def _exams(courses: list[Course]) -> list[dict]:
    """Quizzes and exams in the given courses, with their descriptions and times."""
    if not courses:
        return []
    names = {c["id"]: c["fullname"] for c in courses}
    data = get_moodle_api_data(APIFunction.mod_quiz_get_quizzes_by_courses,
                               params=format_moodle_array_params("courseids", list(names)))
    exams = []
    for quiz in data.get("quizzes") or []:
        exams.append({
            "name": _text(quiz.get("name"), plain=True) or "",
            "course": names.get(quiz.get("course"), ""),
            "description": short_description(quiz.get("intro")),
            "opens": iso(quiz.get("timeopen")),
            "closes": iso(quiz.get("timeclose")),
            "time_limit_minutes": (quiz.get("timelimit") or 0) // 60 or None,
            "courseid": quiz.get("course"),
            "moduleid": quiz.get("coursemodule"),
        })
    return exams
