"""Read-only HTML and JSON parsers for Chaoxing endpoints."""

from .activities import (
    parse_activities_json,
    parse_group_task_html,
    parse_inclass_quiz_json,
    parse_pan_files_json,
    parse_schedule_json,
    render_schedule_ics,
)
from .assignments import (
    parse_assignments_list,
    parse_deadline_iso,
    parse_stu_work_list,
)
from .chapters import (
    extract_marg,
    parse_card_count,
    parse_chapter_cards,
    parse_chapters,
    parse_course_menu,
)
from .course_extras import (
    parse_course_stats,
    parse_topic_replies,
    parse_topics_json,
    parse_wrong_questions_html,
)
from .exams import is_safe_exam_review_url, parse_exams_list
from .materials import is_materials_url, parse_materials, to_open_args, update_query
from .notices import parse_notices_html, parse_notices_json
from .parsing import FILE_EXTENSIONS, object_url, parse_page
from .quizzes import ANSWER_TYPE_NAMES, parse_quiz_page

__all__ = [
    "ANSWER_TYPE_NAMES",
    "FILE_EXTENSIONS",
    "extract_marg",
    "is_materials_url",
    "is_safe_exam_review_url",
    "object_url",
    "parse_activities_json",
    "parse_assignments_list",
    "parse_card_count",
    "parse_chapter_cards",
    "parse_chapters",
    "parse_course_menu",
    "parse_course_stats",
    "parse_deadline_iso",
    "parse_exams_list",
    "parse_group_task_html",
    "parse_inclass_quiz_json",
    "parse_materials",
    "parse_notices_html",
    "parse_notices_json",
    "parse_page",
    "parse_pan_files_json",
    "parse_quiz_page",
    "parse_schedule_json",
    "parse_stu_work_list",
    "parse_topic_replies",
    "parse_topics_json",
    "parse_wrong_questions_html",
    "render_schedule_ics",
    "to_open_args",
    "update_query",
]
