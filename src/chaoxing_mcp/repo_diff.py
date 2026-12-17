"""Match Chaoxing stu-work homework entries against local course markdown repositories."""

from __future__ import annotations

import html
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

DEFAULT_REPO_CANDIDATES = (
    Path("/mnt/hdd/zcode-projects/GONGCHENGSHUXUE20260917"),
)


@dataclass(frozen=True)
class RepoHomework:
    course: str
    rel_path: str
    filename: str
    stem: str
    name: str
    h1: str
    date: str
    sources: tuple[str, ...]
    issues: tuple[int, ...]
    in_walkthrough: bool
    raw_text: str


@dataclass(frozen=True)
class ChaoxingItem:
    name: str
    status: str
    course_raw: str
    course: str
    remaining: str
    taskref_id: str
    course_id: str
    clazz_id: str
    enc_task: str
    data_url: str
    raw_text: str


@dataclass(frozen=True)
class MatchResult:
    item: ChaoxingItem
    state: str  # MISSING | PENDING_ISSUE | COVERED
    matched: RepoHomework | None
    score: int
    reason: str


def _git_repo_root() -> Path | None:
    try:
        top = subprocess.check_output(
            ["git", "rev-parse", "--show-toplevel"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        cand = Path(top) if top else None
        return cand if (cand and (cand / "课程总览").is_dir()) else None
    except Exception:
        return None


def detect_repo(explicit: str | None = None) -> Path:
    """Resolve the target course repository root containing `课程总览/`."""
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if not (p / "课程总览").is_dir():
            raise FileNotFoundError(f"指定的仓库缺少 课程总览/ 目录：{p}")
        return p

    cwd = Path.cwd().resolve()
    for base in (cwd, *cwd.parents):
        if (base / "课程总览").is_dir():
            return base
    git_top = _git_repo_root()
    if git_top is not None:
        return git_top
    for cand in DEFAULT_REPO_CANDIDATES:
        if (cand / "课程总览").is_dir():
            return cand
    raise FileNotFoundError("未找到含 课程总览/ 的课程仓库，请用 --repo 指定路径。")


def _extract_fm_sources(fm: str) -> tuple[str, ...]:
    sources: list[str] = []
    in_sources = False
    for line in fm.splitlines():
        if re.match(r"^sources:\s*(?:\[.*\]|\s*$)", line):
            in_sources = line.rstrip().endswith(":")
            continue
        if in_sources:
            m = re.match(r"^\s*-\s+(.+)$", line)
            if m:
                sources.append(m.group(1).strip().strip("\"'"))
            elif line.strip() and not line.startswith(" "):
                in_sources = False
    return tuple(sources)


def _parse_frontmatter(text: str) -> tuple[str, str, tuple[str, ...]]:
    if not text.startswith("---"):
        return "", "", ()
    parts = text.split("---", 2)
    if len(parts) < 3:
        return "", "", ()
    fm = parts[1]
    name_m = re.search(r"^name:\s*(.+)$", fm, re.M)
    date_m = re.search(r"^date:\s*(.+)$", fm, re.M)
    name = name_m.group(1).strip().strip("\"'") if name_m else ""
    date = date_m.group(1).strip().strip("\"'") if date_m else ""
    return name, date, _extract_fm_sources(fm)


def scan_repo_homeworks(repo: Path) -> list[RepoHomework]:
    """Read all `课程总览/*/作业/*.md` files (excluding `index.md`)."""
    courses_root = repo / "课程总览"
    walkthrough_cache: dict[str, str] = {}
    records: list[RepoHomework] = []

    for course_dir in sorted(courses_root.iterdir()):
        if not course_dir.is_dir():
            continue
        hw_dir = course_dir / "作业"
        if not hw_dir.is_dir():
            continue
        course = course_dir.name
        wt_path = course_dir / "Walkthrough.md"
        if course not in walkthrough_cache:
            walkthrough_cache[course] = (
                wt_path.read_text(encoding="utf-8") if wt_path.is_file() else ""
            )
        wt_text = walkthrough_cache[course]

        for md in sorted(hw_dir.glob("*.md")):
            if md.name == "index.md":
                continue
            text = md.read_text(encoding="utf-8")
            name, date, sources = _parse_frontmatter(text)
            h1_m = re.search(r"^#\s+(.+)$", text, re.M)
            h1 = h1_m.group(1).strip() if h1_m else md.stem
            boundary_m = re.search(r"^##\s+完成边界\b([\s\S]*)$", text, re.M)
            boundary_text = boundary_m.group(1) if boundary_m else ""
            issues = tuple(
                sorted({int(n) for n in re.findall(r"issue\s*#(\d+)", boundary_text, re.I)})
            )
            in_wt = (f"作业/{md.name}" in wt_text) or (md.name in wt_text)
            records.append(
                RepoHomework(
                    course=course,
                    rel_path=md.relative_to(repo).as_posix(),
                    filename=md.name,
                    stem=md.stem,
                    name=name or md.stem,
                    h1=h1,
                    date=date,
                    sources=sources,
                    issues=issues,
                    in_walkthrough=in_wt,
                    raw_text=text,
                )
            )
    return records


def normalize_course(course_raw: str) -> str:
    """Map Chaoxing course display names to canonical `课程总览/<course>` directory names."""
    s = course_raw.strip()
    if not s:
        return "未分类"
    if "工程数学" in s or "线性代数" in s or "概率" in s:
        return "工程数学"
    if "电子技术" in s or "模电" in s or "数电" in s:
        return "电子技术"
    if "电机学" in s or "电机" in s:
        return "电机学"
    if "电路原理" in s or "电路" in s:
        return "电路原理"
    if "电力大数据" in s or "人工智能" in s:
        return "电力大数据与人工智能"
    if "电气前沿" in s:
        return "电气前沿"
    return s


def _extract_status_from_text(text: str) -> str:
    for cand in ("未提交", "待批阅", "已完成", "已过期", "已退回"):
        if cand in text:
            return cand
    return ""


def parse_chaoxing_item(raw: dict) -> ChaoxingItem:
    """Parse one raw entry from `stu-work?vx=0` or `list_all_homeworks`."""
    lbl = html.unescape(str(raw.get("lbl") or ""))
    text = html.unescape(str(raw.get("raw_text") or raw.get("text") or ""))
    name = html.unescape(str(raw.get("name") or "")).strip()
    data_url = str(raw.get("data_url") or raw.get("data") or "").strip()

    if not name and text:
        name = text.split()[0]

    st_m = re.search(r"作业状态(.+?)所属课程", lbl)
    status = (
        st_m.group(1).strip()
        if st_m
        else str(raw.get("raw_status") or _extract_status_from_text(text))
    )

    crs_m = re.search(r"所属课程(.+?)(?:剩余|$)", lbl)
    course_raw = (
        crs_m.group(1).strip()
        if crs_m
        else str(raw.get("course_raw") or raw.get("course") or "").strip()
    )

    rem_m = re.search(r"剩余(?:时间)?(?:剩余)?(.+)$", lbl)
    remaining = rem_m.group(1).strip() if rem_m else str(raw.get("remaining") or "")

    q = parse_qs(urlsplit(data_url).query)
    taskref_id = str(raw.get("taskref_id") or raw.get("taskrefId") or (q.get("taskrefId") or [""])[0])
    course_id = str(raw.get("course_id") or raw.get("courseId") or (q.get("courseId") or [""])[0])
    clazz_id = str(raw.get("clazz_id") or raw.get("clazzId") or (q.get("clazzId") or [""])[0])
    enc_task = str(raw.get("enc_task") or raw.get("enc") or (q.get("enc_task") or [""])[0])

    return ChaoxingItem(
        name=name,
        status=status,
        course_raw=course_raw,
        course=normalize_course(course_raw),
        remaining=remaining,
        taskref_id=taskref_id,
        course_id=course_id,
        clazz_id=clazz_id,
        enc_task=enc_task,
        data_url=data_url,
        raw_text=text,
    )


def _norm_key(s: str) -> str:
    s = s.lower()
    s = re.sub(r"^(?:学习通任务|学习通作业|学习通)\s*", "", s)
    return re.sub(r"[\s\-_—–·.,:：()（）\[\]【】《》§]+", "", s)


def _core_key(s: str) -> str:
    s = re.sub(r"[（(][^（）()]*[)）]", "", s)
    s = re.sub(r"(?:-?副本)+$", "", s.strip())
    return _norm_key(s)


def _extract_dates(s: str) -> set[tuple[int | None, int, int]]:
    dates: set[tuple[int | None, int, int]] = set()
    for m in re.finditer(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})", s):
        dates.add((int(m.group(1)), int(m.group(2)), int(m.group(3))))
    for m in re.finditer(r"(?<!\d)(\d{1,2})[-月](\d{1,2})日?(?!\d)", s):
        dates.add((None, int(m.group(1)), int(m.group(2))))
    return dates


def _extract_section_tokens(s: str) -> set[str]:
    tokens: set[str] = set()
    for m in re.finditer(r"(?<!\d)(\d+(?:\.\d+)+(?:-\d+)?)(?!\d)", s):
        tokens.add(m.group(1))
    for m in re.finditer(
        r"(作业\s*\d+|第\s*[一二三四五六七八九十\d]+\s*[章讲次]|实验\s*[一二三四五六七八九十\d]+|期中)",
        s,
    ):
        tokens.add(re.sub(r"\s+", "", m.group(1)))
    return tokens


def _type_incompatible(item: ChaoxingItem, hw: RepoHomework) -> bool:
    if item.course != "未分类" and hw.course != item.course:
        return True
    hw_meta_text = " ".join([hw.stem, hw.name, hw.h1, *hw.sources])
    if "主观题" in item.name and "主观题" not in hw_meta_text:
        return True
    if "客观题" in item.name and "主观题" in hw_meta_text and "客观题" not in hw_meta_text:
        return True
    return "课前预习" in item.name and "课前预习" not in hw_meta_text


def _match_by_norm(n_item: str, norm_cands: list[str]) -> tuple[int, str]:
    if not n_item:
        return 0, ""
    if n_item in norm_cands[:3]:
        return 100, "标题精确匹配"
    if len(n_item) < 3:
        return 0, ""
    for idx, nc in enumerate(norm_cands):
        if len(nc) < 3:
            continue
        if n_item == nc:
            return 95, "sources 精确匹配"
        if n_item in nc or nc in n_item:
            return 85, ("标题包含匹配" if idx < 3 else "sources 包含匹配")
    return 0, ""


def _match_by_name(item_name: str, candidates: list[str]) -> tuple[int, str]:
    norm_cands = [_norm_key(c) for c in candidates if c]
    score, reason = _match_by_norm(_norm_key(item_name), norm_cands)
    if score:
        return score, reason
    c_item = _core_key(item_name)
    if len(c_item) < 5:
        return 0, ""
    for idx, raw_cand in enumerate(candidates):
        if _core_key(raw_cand) == c_item:
            return 90, ("标题去括号匹配" if idx < 3 else "sources 去括号匹配")
    return 0, ""


def _match_by_date(item: ChaoxingItem, hw: RepoHomework) -> tuple[int, str]:
    item_dates = _extract_dates(item.name + " " + item.raw_text)
    hw_dates = _extract_dates(" ".join([hw.stem, hw.name]))
    for iy, im, iday in item_dates:
        for hy, hm, hday in hw_dates:
            if im == hm and iday == hday and (iy is None or hy is None or iy == hy):
                return 80, f"日期匹配 {im:02d}-{iday:02d}"
    return 0, ""


def _score_pair(item: ChaoxingItem, hw: RepoHomework) -> tuple[int, str]:
    if _type_incompatible(item, hw):
        return 0, ""
    if len(item.taskref_id) >= 6 and re.search(
        rf"(?<!\d){re.escape(item.taskref_id)}(?!\d)", hw.raw_text
    ):
        return 120, f"taskrefId={item.taskref_id}"
    candidates = [hw.stem, hw.name, hw.h1, *hw.sources]
    name_score, name_reason = _match_by_name(item.name, candidates)
    if name_score:
        return name_score, name_reason
    date_score, date_reason = _match_by_date(item, hw)
    if date_score:
        return date_score, date_reason
    overlap = _extract_section_tokens(item.name) & _extract_section_tokens(
        " ".join([hw.stem, hw.name, *hw.sources])
    )
    if overlap:
        return 75, f"编号匹配 {','.join(sorted(overlap))}"
    return 0, ""


def diff_homeworks(
    items: list[ChaoxingItem],
    repo_hws: list[RepoHomework],
) -> tuple[list[MatchResult], list[RepoHomework]]:
    """Compare Chaoxing items against local repo homeworks."""
    results: list[MatchResult] = []
    matched_paths: set[str] = set()

    for item in items:
        best_hw: RepoHomework | None = None
        best_score = 0
        best_reason = ""
        for hw in repo_hws:
            sc, reason = _score_pair(item, hw)
            if sc > best_score:
                best_score, best_hw, best_reason = sc, hw, reason

        if best_hw is None or best_score < 70:
            results.append(
                MatchResult(
                    item=item,
                    state="MISSING",
                    matched=None,
                    score=0,
                    reason="仓内无对应作业页",
                )
            )
            continue

        matched_paths.add(best_hw.rel_path)
        state = "PENDING_ISSUE" if best_hw.issues else "COVERED"
        results.append(
            MatchResult(
                item=item,
                state=state,
                matched=best_hw,
                score=best_score,
                reason=best_reason,
            )
        )

    repo_only = [hw for hw in repo_hws if hw.rel_path not in matched_paths]
    return results, repo_only
