"""Environment-driven settings, shared domain helpers, and atomic writes for chaoxing_fc."""

import errno
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

CHAOXING_BASE_DOMAINS: tuple[str, ...] = ("chaoxing.com", "chaoxing.com.cn")


def is_chaoxing_domain(host: str) -> bool:
    """Return True if host is chaoxing.com / chaoxing.com.cn or a subdomain."""
    norm = host.lstrip(".").lower().rstrip(".")
    return any(norm == d or norm.endswith("." + d) for d in CHAOXING_BASE_DOMAINS)


def atomic_write_bytes(
    target: Path,
    data: bytes,
    *,
    prefix: str = ".tmp-",
    mode: int | None = None,
    replace: bool = True,
) -> None:
    """Atomically write bytes to target; optionally refuse to overwrite when replace=False."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        fd, raw_tmp = tempfile.mkstemp(prefix=prefix, dir=str(target.parent))
        tmp_path = Path(raw_tmp)
        if mode is not None and os.name != "nt":
            os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if replace or os.name == "nt":
            os.replace(tmp_path, target)
        else:
            try:
                os.link(tmp_path, target)
            except OSError as exc:
                if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV, errno.EINVAL):
                    raise
                if target.exists() or target.is_symlink():
                    raise FileExistsError(str(target)) from exc
                os.replace(tmp_path, target)
        if mode is not None and os.name != "nt":
            os.chmod(target, mode)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _default_cookie_file() -> Path:
    raw = os.environ.get("CHAOXING_COOKIE_FILE", "").strip()
    if raw:
        return Path(raw)
    local_candidate = ROOT / ".chaoxing" / "cookies.json"
    if local_candidate.is_file():
        return local_candidate
    xdg_candidate = Path.home() / ".config" / "chaoxing-full-control" / "cookies.json"
    if xdg_candidate.is_file():
        return xdg_candidate
    return local_candidate


def _default_font_table() -> Path | None:
    raw = os.environ.get("CHAOXING_FONT_TABLE", "").strip()
    if raw:
        return Path(raw)
    for candidate in (
        ROOT / ".chaoxing" / "font_table.json",
        Path.home() / ".config" / "chaoxing-full-control" / "font_table.json",
    ):
        if candidate.is_file():
            return candidate
    return None


def _default_font_ref() -> Path | None:
    raw = os.environ.get("CHAOXING_FONT_FILE", "").strip()
    return Path(raw) if raw else None


@dataclass
class Settings:
    cookie_file: Path = field(default_factory=_default_cookie_file)
    download_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("CHAOXING_DOWNLOAD_DIR", str(ROOT / "downloads"))
        )
    )
    max_bytes: int = field(
        default_factory=lambda: (
            int(os.environ.get("CHAOXING_MAX_FILE_MB", "512")) * 1024 * 1024
        )
    )
    request_delay_ms: int = field(
        default_factory=lambda: int(os.environ.get("CHAOXING_REQUEST_DELAY_MS", "250"))
    )
    allowed_domains: tuple[str, ...] = field(
        default_factory=lambda: (
            *CHAOXING_BASE_DOMAINS,
            "d0.cldisk.com",
            "pan-yz.cldisk.com",
            *filter(
                None,
                (
                    s.strip().lower()
                    for s in os.environ.get("CHAOXING_EXTRA_DOMAINS", "").split(",")
                ),
            ),
        )
    )
    font_table_file: Path | None = field(default_factory=_default_font_table)
    font_ref_file: Path | None = field(default_factory=_default_font_ref)

    def __post_init__(self):
        if self.max_bytes <= 0:
            raise ValueError("CHAOXING_MAX_FILE_MB must be positive")
        if self.request_delay_ms < 0:
            raise ValueError("CHAOXING_REQUEST_DELAY_MS must be non-negative")
