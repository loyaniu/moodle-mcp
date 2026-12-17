from mcp.server.mcpserver import Image, MCPServer
from mcp.types import ToolAnnotations

from . import activities
from . import api
from . import files
from .logger import logger

mcp = MCPServer("moodle-mcp", dependencies=["glom", "requests"])


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
def list_course_files(courseid: int) -> list[files.CourseFile]:
    """List a course's files with module IDs, names, paths, types, sizes and dates, without tokens:
    those of its resources and folders, and those attached to assignments (moduleid is the assignment's).

    readable is true when read_course_file can return the file's contents.
    """
    return files.list_course_files(courseid)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
def read_course_file(courseid: int, moduleid: int, filename: str | None = None,
                     filepath: str | None = None, pages: str | None = None,
                     offset: int = 0, max_chars: int = files.DEFAULT_MAX_CHARS,
                     as_images: bool = False) -> list[str | Image]:
    """Read a course file: text from PDF, .docx and .pptx (equations included), .xlsx, web pages,
    subtitles, plain text and source code; images as images.

    Use list_course_files to find moduleid and filename; pass filepath when a folder has
    duplicate names. For PDFs and slides, pages selects pages or slides ("3", "2-5", "1,4,7-",
    1-based). For other text, offset is the character to start from. max_chars caps the
    text returned (default 60000, at most 140000); the header says how to get the rest.

    as_images=true returns PDF pages as images (up to 5 per call) instead of text: use it for
    scanned PDFs, formulas, diagrams and slide layouts, with pages to pick which ones. Text is
    cheaper for plain prose. In text mode, up to 3 pages without a text layer come back as images
    too, and the header names the rest. Nothing is saved to disk. Limit 25 MiB per file.
    """
    return files.read_course_file(courseid, moduleid, filename, filepath, pages, offset, max_chars, as_images)


@mcp.tool()
def get_upcoming_events() -> list[api.UpcomingEvent]:
    """Upcoming calendar events (deadlines, exams, meetings): times in local time, descriptions as text"""
    return api.get_upcoming_events()


@mcp.tool()
def get_my_courses() -> list[api.Course]:
    """Get all courses the current user is enrolled in"""
    return api.get_my_courses()


@mcp.tool()
def get_course_content(courseid: int) -> list[api.CourseSection]:
    """Get a course's sections (with summaries) and activities (with dates, restrictions and files).

    An activity's description is only here when the teacher shows it on the course page, and
    is cut short; get_activity_details always has the full description.
    """
    return api.get_course_content(courseid)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
def get_activity_details(courseid: int, moduleid: int) -> activities.ActivityDetails:
    """Full description, dates, restrictions and attachment names of one activity (quiz,
    assignment, forum, page, lesson, choice, ...); pages also return their content.

    For quizzes it adds the time limit, attempts allowed, grading method, access rules,
    whether you can attempt it now (and why not), your attempts and your best grade.
    moduleid is the activity's id from get_course_content. Times are unix timestamps.
    """
    return activities.get_activity_details(courseid, moduleid)


@mcp.tool()
def get_assignments(courseids: list[int] | None = None) -> list[api.Assignment]:
    """Get assignments for courses (all enrolled courses if no course IDs are given). intro is plain text;
    grade_only marks grade items with nothing to hand in; attachments are files attached to the assignment,
    read with read_course_file(courseid, moduleid=cmid, filename)."""
    return api.get_assignments(courseids)


@mcp.tool()
def get_assignment_status(assignid: int) -> api.AssignmentStatus:
    """Get submission and grading status for a specific assignment by its ID"""
    return api.get_assignment_status(assignid, with_dates=True)


@mcp.tool()
def get_upcoming_deadlines() -> list[api.UpcomingDeadline]:
    """Get upcoming assignment deadlines across all courses, sorted by due date"""
    return api.get_upcoming_deadlines()


@mcp.tool()
def get_grades(courseid: int | None = None) -> list[api.CourseGrade] | list[api.GradeItem]:
    """Get grade overview for all courses, or detailed grades for a specific course if courseid is provided"""
    return api.get_grades(courseid)


@mcp.tool()
def search_course_materials(query: str) -> list[api.SearchResult]:
    """Search across all course materials by query string"""
    return api.search_course_materials(query)


@mcp.tool()
def semester_dashboard() -> api.SemesterDashboard:
    """Get an aggregated overview combining courses, upcoming deadlines, and grades"""
    return api.semester_dashboard()


@mcp.tool()
def get_actionable_tasks() -> list[api.ActionableTask]:
    """Assignments needing action, most urgent first: overdue, due within 3 days, upcoming, graded in the
    last 14 days, no due date. Grade-only items are left out."""
    return api.get_actionable_tasks()


@mcp.tool()
def get_overdue_assignments() -> list[api.OverdueAssignment]:
    """Returns assignments past due date that are unsubmitted, sorted by most overdue first"""
    return api.get_overdue_assignments()


@mcp.tool()
def get_recent_activity(since: int | None = None) -> list[api.RecentActivity]:
    """What changed in each course (files, grades, settings, posts), newest first, naming the activity.
    Optionally specify 'since' as Unix timestamp (defaults to 7 days ago)"""
    return api.get_recent_activity(since)


@mcp.tool()
def get_course_announcements(courseid: int | None = None) -> list[api.CourseAnnouncement]:
    """Gets announcements from course news forums. Optionally filter by course ID"""
    return api.get_course_announcements(courseid)


@mcp.tool()
def get_course_health(courseid: int) -> api.CourseHealth:
    """Overall health check for a course: progress, grades, unsubmitted/overdue counts"""
    return api.get_course_health(courseid)


@mcp.tool()
def get_course_progress(courseid: int | None = None) -> list[api.CourseProgress]:
    """Progress for one course or all: Moodle's activity completion where the course tracks it, otherwise the
    share of assignments submitted ("basis" says which)"""
    return api.get_course_progress(courseid)


@mcp.tool()
def get_study_load() -> api.StudyLoad:
    """Assignments still to come, from this week on, counted per week (Monday to Sunday), with the heaviest week"""
    return api.get_study_load()


@mcp.tool()
def daily_briefing() -> api.DailyBriefing:
    """Today in one call: overdue count, deadlines due today, assignments graded in the last 7 days, upcoming
    events and a count of actionable tasks"""
    return api.daily_briefing()


@mcp.tool()
def weekly_review() -> api.WeeklyReview:
    """This week (Monday to Sunday, local time): assignments handed in and graded this week, deadlines until the
    end of next week, overdue count, progress per course"""
    return api.weekly_review()


@mcp.tool()
def ask_moodle(question: str) -> api.MoodleAnswer:
    """Ask a question in English or Chinese about deadlines, grades, courses, assignments, announcements,
    the calendar, exams or course materials. A course named in the question and words like today, tomorrow,
    this week or next week (今天, 明天, 這週, 下週) narrow the results."""
    return api.ask_moodle(question)


@mcp.tool()
def analyze_assignment(assignid: int) -> api.AssignmentAnalysis:
    """Comprehensive analysis of an assignment: status, requirements, materials count, course progress, and deadline info"""
    return api.analyze_assignment(assignid)


@mcp.tool()
def extract_assignment_requirements(assignid: int) -> api.AssignmentRequirements:
    """Split an assignment description into requirements, deliverables, constraints, evaluation criteria and
    deadlines. Categories and priorities are keyword guesses (English and Chinese) and teachers write
    descriptions in many ways: intro has the full text, so check against it."""
    return api.extract_assignment_requirements(assignid)


@mcp.tool()
def find_relevant_materials(assignid: int) -> api.RelevantMaterials:
    """Course materials that may go with an assignment, each with the reason it was picked: files attached
    to the assignment, materials in its section or the few sections before it (not when it sits in a
    section of assignments), and materials sharing its words. These are guesses; an empty list means no
    match, not that the course has nothing relevant."""
    return api.find_relevant_materials(assignid)


@mcp.tool()
def decompose_task(assignid: int) -> api.TaskDecomposition:
    """A generic plan of subtasks for an assignment (understand, review materials, the graded parts or
    deliverables found in the description, review, submit), with effort guesses and a critical path"""
    return api.decompose_task(assignid)


@mcp.tool()
def create_implementation_plan(assignid: int) -> api.ImplementationPlan:
    """Create a step-by-step implementation plan for completing an assignment, with timeline, resources, milestones, and risk factors"""
    return api.create_implementation_plan(assignid)


def main():
    logger.info("Starting moodle-mcp server")
    mcp.run()
