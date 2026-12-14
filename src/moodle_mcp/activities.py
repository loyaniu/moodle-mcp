"""Activity descriptions, dates and quiz details.

core_course_get_contents only includes an activity's description when the teacher ticks
"Display description on course page", so a quiz's instructions are usually missing there.
Each activity type has its own <mod>_get_<mods>_by_courses function that returns the
description (intro) for every activity the user can see; quizzes also have functions for
their access rules, the user's attempts and best grade. All are in the Moodle mobile service.
"""

from html.parser import HTMLParser
import re

from typing_extensions import TypedDict

from .logger import logger
from .moodle import APIFunction, MoodleAPIError, format_moodle_array_params, get_moodle_api_data

LIST_DESCRIPTION_CHARS = 1500

# modname -> (function, key of the list in the response; None when the response is the list)
BY_COURSES = {
    "quiz": (APIFunction.mod_quiz_get_quizzes_by_courses, "quizzes"),
    "assign": (APIFunction.mod_assign_get_assignments, "courses"),
    "forum": (APIFunction.mod_forum_get_forums_by_courses, None),
    "page": (APIFunction.mod_page_get_pages_by_courses, "pages"),
    "lesson": (APIFunction.mod_lesson_get_lessons_by_courses, "lessons"),
    "choice": (APIFunction.mod_choice_get_choices_by_courses, "choices"),
    "feedback": (APIFunction.mod_feedback_get_feedbacks_by_courses, "feedbacks"),
    "url": (APIFunction.mod_url_get_urls_by_courses, "urls"),
    "resource": (APIFunction.mod_resource_get_resources_by_courses, "resources"),
    "label": (APIFunction.mod_label_get_labels_by_courses, "labels"),
    "book": (APIFunction.mod_book_get_books_by_courses, "books"),
    "folder": (APIFunction.mod_folder_get_folders_by_courses, "folders"),
    "glossary": (APIFunction.mod_glossary_get_glossaries_by_courses, "glossaries"),
    "workshop": (APIFunction.mod_workshop_get_workshops_by_courses, "workshops"),
    "h5pactivity": (APIFunction.mod_h5pactivity_get_h5pactivities_by_courses, "h5pactivities"),
    "scorm": (APIFunction.mod_scorm_get_scorms_by_courses, "scorms"),
    "data": (APIFunction.mod_data_get_databases_by_courses, "databases"),
    "wiki": (APIFunction.mod_wiki_get_wikis_by_courses, "wikis"),
    "survey": (APIFunction.mod_survey_get_surveys_by_courses, "surveys"),
    "lti": (APIFunction.mod_lti_get_ltis_by_courses, "ltis"),
    "chat": (APIFunction.mod_chat_get_chats_by_courses, "chats"),
    "imscp": (APIFunction.mod_imscp_get_imscps_by_courses, "imscps"),
    "bigbluebuttonbn": (APIFunction.mod_bigbluebuttonbn_get_bigbluebuttonbns_by_courses, "bigbluebuttonbns"),
}

# Opening, closing and limit fields that activity types use; unix timestamps unless noted.
TIME_FIELDS = (
    "timeopen", "timeclose", "available", "deadline", "allowsubmissionsfromdate", "duedate", "cutoffdate",
    "gradingduedate", "submissionstart", "submissionend", "assessmentstart", "assessmentend",
    "timeavailablefrom", "timeavailableto", "openingtime", "closingtime",
)
GRADE_METHODS = {1: "highest grade", 2: "average grade", 3: "first attempt", 4: "last attempt"}
# Activity types that can have opening, closing or due times.
DATED_TYPES = {"quiz", "assign", "forum", "lesson", "choice", "feedback", "workshop", "data", "scorm",
               "chat", "h5pactivity", "bigbluebuttonbn"}
TIME_LABELS = {
    "allowsubmissionsfromdate": "Opens", "timeopen": "Opens", "available": "Opens",
    "openingtime": "Opens", "timeavailablefrom": "Opens", "submissionstart": "Submissions open",
    "duedate": "Due", "timeclose": "Closes", "deadline": "Closes", "closingtime": "Closes",
    "timeavailableto": "Closes", "submissionend": "Submissions close", "cutoffdate": "Cut-off",
    "assessmentstart": "Assessment opens", "assessmentend": "Assessment closes",
}


class ActivityDate(TypedDict):
    label: str
    timestamp: int


class QuizAttempt(TypedDict):
    attempt: int
    state: str
    timestart: int
    timefinish: int
    sumgrades: float | None


class QuizDetails(TypedDict, total=False):
    timelimit_minutes: float | None
    attempts_allowed: int | None
    grade_method: str | None
    max_grade: float | None
    has_questions: bool | None
    access_rules: list[str]
    cannot_attempt_because: list[str]
    can_attempt: bool | None
    attempts: list[QuizAttempt]
    best_grade: float | None


class ActivityDetails(TypedDict, total=False):
    moduleid: int
    courseid: int
    name: str
    modname: str
    section: str
    url: str | None
    visible: bool
    description: str | None
    content: str | None
    dates: list[ActivityDate]
    times: dict[str, int]
    restrictions: str | None
    attachments: list[str]
    quiz: QuizDetails
    notes: list[str]


# --------------------------------------------------------------------------- HTML to text


class _Text(HTMLParser):
    # Paragraph-like blocks get a blank line around them, line-like ones start a new line.
    PARAGRAPHS = {"p", "div", "ul", "ol", "table", "section", "article", "blockquote", "pre", "hr",
                  "h1", "h2", "h3", "h4", "h5", "h6", "figure"}
    LINES = {"br", "li", "tr", "dt", "dd", "figcaption"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.links: list[tuple[str | None, int]] = []
        self.cells: list[int] = []  # where each open table cell starts in parts
        self.rows: list[int] = []  # cells seen so far in each open table row

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"script", "style", "noscript", "template"}:
            self.skip += 1
        elif tag in self.PARAGRAPHS:
            self.parts.append("\n\n")
        elif tag in self.LINES:
            self.parts.append("\n- " if tag == "li" else "\n")
            if tag == "tr":
                self.rows.append(0)
        elif tag in {"td", "th"}:
            self.cells.append(len(self.parts))
        elif tag == "a":
            self.links.append((attrs.get("href"), len(self.parts)))
        elif tag == "img" and attrs.get("alt"):
            self.parts.append(f"[image: {attrs['alt']}]")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript", "template"}:
            self.skip = max(0, self.skip - 1)
        elif tag == "a" and self.links:
            href, start = self.links.pop()
            text = "".join(self.parts[start:]).strip()
            if href and href.startswith(("http://", "https://")) and href != text:
                self.parts.append(f" ({href})")
        elif tag in self.PARAGRAPHS:
            self.parts.append("\n\n")
        elif tag in {"td", "th"} and self.cells:
            # A cell becomes one piece of its row's line: "Exam time | 2026/12/21 ...".
            start = self.cells.pop()
            lines = [" ".join(line.split()) for line in "".join(self.parts[start:]).split("\n")]
            text = " / ".join(line for line in lines if line)
            first = not self.rows or self.rows[-1] == 0
            del self.parts[start:]
            self.parts.append(text if first else " | " + text)
            if self.rows:
                self.rows[-1] += 1
        elif tag == "tr" and self.rows:
            self.rows.pop()

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(html: str | None) -> str | None:
    """Moodle HTML to readable plain text: paragraphs, list items, tables and link targets kept."""
    if not html or not html.strip():
        return None
    parser = _Text()
    parser.feed(html)
    parser.close()
    lines = [re.sub(r"[ \t\r\f\v ]+", " ", line).strip() for line in "".join(parser.parts).split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text or None


def short_description(html: str | None) -> str | None:
    text = html_to_text(html)
    if text and len(text) > LIST_DESCRIPTION_CHARS:
        text = text[:LIST_DESCRIPTION_CHARS].rstrip() + " ... (get_activity_details has the full text)"
    return text


def module_dates(module: dict) -> list[ActivityDate]:
    return [{"label": d.get("label", ""), "timestamp": d.get("timestamp", 0)}
            for d in module.get("dates") or [] if d.get("timestamp")]


# --------------------------------------------------------------------------- details


def _find_module(courseid: int, moduleid: int) -> tuple[dict, str]:
    sections = get_moodle_api_data(APIFunction.core_course_get_contents, params={"courseid": str(courseid)})
    for section in sections:
        for module in section.get("modules", []):
            if module.get("id") == moduleid:
                return module, section.get("name", "")
    raise MoodleAPIError("not_found", f"Course {courseid} has no activity with module id {moduleid} "
                         "that you can see; use get_course_content to find it.", "get_activity_details")


def _instances(modname: str, courseid: int) -> list[dict]:
    function, key = BY_COURSES[modname]
    data = get_moodle_api_data(function, params=format_moodle_array_params("courseids", [courseid]))
    if key == "courses":  # mod_assign_get_assignments: courses[].assignments[]
        return [a for course in data.get("courses", []) for a in course.get("assignments", [])]
    return data if key is None else data.get(key, [])


def _cmid(item: dict) -> int | None:
    return item.get("coursemodule", item.get("cmid"))


def _instance(modname: str, courseid: int, moduleid: int) -> dict | None:
    return next((i for i in _instances(modname, courseid) if _cmid(i) == moduleid), None)


def course_instances(courseid: int, modnames: set[str]) -> dict[int, dict]:
    """Activity records by course module id, one call per activity type; failures are skipped."""
    found: dict[int, dict] = {}
    for modname in sorted((modnames & BY_COURSES.keys()) - {"label"}):
        try:
            for item in _instances(modname, courseid):
                if _cmid(item) is not None:
                    found[_cmid(item)] = item
        except MoodleAPIError as e:
            logger.info(f"No {modname} descriptions for course {courseid}: {e}")
    return found


def instance_dates(instance: dict) -> list[ActivityDate]:
    return [{"label": TIME_LABELS[k], "timestamp": instance[k]} for k in TIME_LABELS
            if isinstance(instance.get(k), int) and instance[k] > 0]


def _quiz_details(quiz: dict, notes: list[str]) -> QuizDetails:
    limit = quiz.get("timelimit")
    details: QuizDetails = {
        "timelimit_minutes": round(limit / 60, 1) if limit else None,
        "attempts_allowed": (quiz.get("attempts") or None),  # 0 means unlimited
        "grade_method": GRADE_METHODS.get(quiz.get("grademethod")),
        "max_grade": quiz.get("grade"),
        "has_questions": bool(quiz["hasquestions"]) if "hasquestions" in quiz else None,
    }
    quizid = {"quizid": str(quiz["id"])}
    try:
        access = get_moodle_api_data(APIFunction.mod_quiz_get_quiz_access_information, params=quizid)
        details["access_rules"] = [html_to_text(r) or r for r in access.get("accessrules", [])]
        details["cannot_attempt_because"] = [html_to_text(r) or r for r in access.get("preventaccessreasons", [])]
        details["can_attempt"] = access.get("canattempt")
    except MoodleAPIError as e:
        notes.append(f"Quiz rules unavailable: {_reason(e)}")
    try:
        attempts = get_moodle_api_data(APIFunction.mod_quiz_get_user_attempts,
                                       params={**quizid, "status": "all", "includepreviews": "0"})
        details["attempts"] = [{"attempt": a.get("attempt"), "state": a.get("state"),
                                "timestart": a.get("timestart"), "timefinish": a.get("timefinish"),
                                "sumgrades": a.get("sumgrades")} for a in attempts.get("attempts", [])]
    except MoodleAPIError as e:
        notes.append(f"Your attempts are unavailable: {_reason(e)}")
    try:
        best = get_moodle_api_data(APIFunction.mod_quiz_get_user_best_grade, params=quizid)
        details["best_grade"] = best.get("grade") if best.get("hasgrade") else None
    except MoodleAPIError as e:
        notes.append(f"Your best grade is unavailable: {_reason(e)}")
    return details


def _reason(error: MoodleAPIError) -> str:
    return getattr(error, "message", None) or str(error)


def get_activity_details(courseid: int, moduleid: int) -> ActivityDetails:
    module, section = _find_module(courseid, moduleid)
    modname = module.get("modname", "")
    notes: list[str] = []
    result: ActivityDetails = {
        "moduleid": moduleid, "courseid": courseid, "name": module.get("name", ""), "modname": modname,
        "section": section, "url": module.get("url"), "visible": bool(module.get("uservisible", True)),
        "description": html_to_text(module.get("description")), "dates": module_dates(module),
        "restrictions": html_to_text(module.get("availabilityinfo")),
    }

    instance = None
    if modname in BY_COURSES:
        try:
            instance = _instance(modname, courseid, moduleid)
        except MoodleAPIError as e:
            notes.append(f"Details from {BY_COURSES[modname][0].value} unavailable: {_reason(e)}")
        if instance is None and not notes:
            notes.append("Moodle returned no details for this activity; it may be hidden or restricted for you.")
    elif modname:
        notes.append(f"No details function for '{modname}' activities; showing what the course page has.")

    if instance:
        intro = html_to_text(instance.get("intro"))
        if intro:
            result["description"] = intro
        if instance.get("content"):  # pages keep their body in content
            result["content"] = html_to_text(instance["content"])
        times = {k: instance[k] for k in TIME_FIELDS if isinstance(instance.get(k), int) and instance[k] > 0}
        if times:
            result["times"] = times
        files = instance.get("introfiles") or instance.get("introattachments") or []
        if files:
            result["attachments"] = [f.get("filename", "") for f in files]
        if modname == "quiz":
            result["quiz"] = _quiz_details(instance, notes)

    if not result["description"] and not result.get("content"):
        notes.append("This activity has no description.")
    if notes:
        result["notes"] = notes
    return result
