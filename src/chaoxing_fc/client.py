"""Slim async read-only Chaoxing client composing the four domain fetcher modules."""

from __future__ import annotations

from pathlib import Path

from .config import Settings
from .downloader import download_resource
from .fetchers import chapters as ch_mod
from .fetchers import courses as co_mod
from .fetchers import extras as ex_mod
from .fetchers import works as wk_mod
from .font_decoder import FontDecoder
from .session import ChaoxingSession


class ChaoxingClient:
    """Async read-only Chaoxing client; direct session access via `self.session`."""

    def __init__(self, settings: Settings, transport=None):
        self.session = ChaoxingSession(settings, transport=transport)
        self.font_decoder = FontDecoder(settings.font_table_file, settings.font_ref_file)

    async def aclose(self) -> None:
        await self.session.aclose()

    async def list_courses(self, keyword: str = "", include_ended: bool = False) -> list[dict]:
        return await co_mod.list_courses(self.session, keyword=keyword, include_ended=include_ended)

    async def resolve_course(self, course_ref: str, class_id: str = "") -> dict:
        return await co_mod.resolve_course(self.session, course_ref, class_id)

    async def inspect_page(self, url: str) -> dict:
        return await co_mod.inspect_page(self.session, url)

    async def list_course_materials(
        self, course_id: str, class_id: str = "", folder_id: str = "0", folder_enc: str = "", page: int = 1
    ) -> dict:
        return await co_mod.list_course_materials(self.session, course_id, class_id, folder_id, folder_enc, page)

    async def find_course_materials(
        self, course_id: str, class_id: str = "", keyword: str = "", max_depth: int = 8,
        max_pages: int = 100, include_urls: bool = False,
    ) -> dict:
        return await co_mod.find_course_materials(self.session, course_id, class_id, keyword, max_depth, max_pages, include_urls)

    async def resolve_object(self, object_id: str, filename: str = "") -> dict:
        return await co_mod.resolve_object(self.session, object_id, filename)

    async def preview_object(self, object_id: str) -> dict:
        return await co_mod.preview_object(self.session, object_id)

    async def download(
        self, resource_id: str, filename: str = "", subdir: str = "",
        preserve_structure: bool = False, on_conflict: str = "skip", out_dir: Path | None = None,
    ) -> dict:
        target_id = resource_id
        if resource_id.startswith("object:"):
            target_id = (await self.resolve_object(resource_id.removeprefix("object:"), filename=filename))["resource_id"]
        return await download_resource(
            self.session, target_id, filename=filename, subdir=subdir,
            preserve_structure=preserve_structure, on_conflict=on_conflict, out_dir=out_dir,
        )

    async def list_course_chapters(self, course_id: str, class_id: str = "") -> dict:
        return await ch_mod.list_course_chapters(self.session, course_id, class_id)

    async def get_chapter_content(self, course_id: str, chapter_id: str, class_id: str = "") -> dict:
        return await ch_mod.get_chapter_content(self.session, course_id, chapter_id, class_id)

    async def find_course_chapter_files(
        self, course_id: str, class_id: str = "", keyword: str = "",
        chapter_ids: list[str] | None = None, max_chapters: int = 100,
    ) -> dict:
        return await ch_mod.find_course_chapter_files(self.session, course_id, class_id, keyword, chapter_ids, max_chapters)

    async def get_chapter_quizzes(
        self, course_id: str, chapter_id: str, class_id: str = "", only_wrong: bool = False, export_format: str = "inline"
    ) -> dict:
        return await ch_mod.get_chapter_quizzes(self.session, self.font_decoder, course_id, chapter_id, class_id, only_wrong, export_format)

    async def get_course_quizzes(
        self, course_id: str, class_id: str = "", keyword: str = "", chapter_ids: list[str] | None = None,
        max_chapters: int = 100, only_wrong: bool = False, export_format: str = "inline",
        offset: int = 0, limit: int | None = None,
    ) -> dict:
        return await ch_mod.get_course_quizzes(
            self.session, self.font_decoder, course_id, class_id, keyword, chapter_ids,
            max_chapters, only_wrong, export_format, offset, limit,
        )

    async def list_course_assignments(
        self, course_id: str, class_id: str = "", status: str = "all", keyword: str = ""
    ) -> dict:
        return await wk_mod.list_course_assignments(self.session, course_id, class_id, status, keyword)

    async def get_assignment_detail(
        self, course_id: str, work_id: str, class_id: str = "", only_wrong: bool = False, export_format: str = "inline"
    ) -> dict:
        return await wk_mod.get_assignment_detail(self.session, self.font_decoder, course_id, work_id, class_id, only_wrong, export_format)

    async def list_course_exams(self, course_id: str, class_id: str = "", status: str = "all") -> dict:
        return await wk_mod.list_course_exams(self.session, course_id, class_id, status)

    async def get_exam_detail(
        self, course_id: str, exam_id: str, class_id: str = "", only_wrong: bool = False, export_format: str = "inline"
    ) -> dict:
        return await wk_mod.get_exam_detail(self.session, self.font_decoder, course_id, exam_id, class_id, only_wrong, export_format)

    async def list_all_homeworks(self, course_filter: str = "", status: str = "") -> dict:
        return await wk_mod.list_all_homeworks(self.session, course_filter, status)

    async def list_all_exams_done(self) -> dict:
        return await wk_mod.list_all_exams_done(self.session)

    async def list_upcoming_deadlines(
        self, days: int = 14, include_exams: bool = True, max_courses: int = 30
    ) -> dict:
        return await wk_mod.list_upcoming_deadlines(self.session, days, include_exams, max_courses)

    async def list_course_notices(
        self, course_id: str = "", class_id: str = "", keyword: str = "", limit: int = 50
    ) -> dict:
        return await ex_mod.list_course_notices(self.session, course_id, class_id, keyword, limit)

    async def list_course_activities(
        self, course_id: str, class_id: str = "", active_type: str | None = None
    ) -> dict:
        return await ex_mod.list_course_activities(self.session, course_id, class_id, active_type)

    async def get_activity_detail(self, course_id: str, active_id: str, class_id: str = "") -> dict:
        return await ex_mod.get_activity_detail(self.session, self.font_decoder, course_id, active_id, class_id)

    async def get_schedule(self, week: int = 0, full: bool = False, export_ics: bool = False) -> dict:
        return await ex_mod.get_schedule(self.session, week, full, export_ics)

    async def get_course_stats(self, course_id: str, class_id: str = "") -> dict:
        return await ex_mod.get_course_stats(self.session, course_id, class_id)

    async def get_course_wrong_questions(
        self, course_id: str, class_id: str = "", keyword: str = "", question_type: int = -1
    ) -> dict:
        return await ex_mod.get_course_wrong_questions(self.session, self.font_decoder, course_id, class_id, keyword, question_type)

    async def list_course_topics(
        self, course_id: str, class_id: str = "", keyword: str = "", page: int = 1, page_size: int = 20
    ) -> dict:
        return await ex_mod.list_course_topics(self.session, course_id, class_id, keyword, page, page_size)

    async def get_topic_replies(self, course_id: str, topic_uuid: str, class_id: str = "") -> dict:
        return await ex_mod.get_topic_replies(self.session, course_id, topic_uuid, class_id)

    async def list_pan_files(self, folder_id: str = "", page: int = 1, size: int = 10) -> dict:
        return await ex_mod.list_pan_files(self.session, folder_id, page=page, size=size)
