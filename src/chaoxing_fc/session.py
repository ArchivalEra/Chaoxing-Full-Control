"""Async HTTP session, cookie lifecycle, URL safety validation, and caches."""

import asyncio
import hashlib
import http.cookiejar
import json
import random
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from .browser_transport import CHROMIUM_HEADERS, ChromiumAsyncTransport
from .config import Settings, atomic_write_bytes, is_chaoxing_domain
from .errors import (
    AUTH_EXPIRED,
    COOKIE_INVALID,
    COOKIE_MISSING,
    DOMAIN_NOT_ALLOWED,
    INVALID_INPUT,
    PARSE_FAILED,
    RATE_LIMITED,
    UNSAFE_OPERATION,
    ChaoxingAuthError,
    ChaoxingError,
)
from .parsers.parsing import FILE_EXTENSIONS

RESOURCE_CACHE_FILENAME = "resources_cache.json"
RESOURCE_CACHE_TTL_SEC = 7 * 86400
RESOURCE_CACHE_MAX_ENTRIES = 2000

STORAGE_HOSTS = (
    "d0.cldisk.com",
    "pan-yz.cldisk.com",
    "s3.ananas.chaoxing.com",
    "d0.ananas.chaoxing.com",
    "cs-ans.chaoxing.com",
    "p.ananas.chaoxing.com",
)

READONLY_POST_WHITELIST = frozenset(
    {
        "https://notice.chaoxing.com/pc/notice/getNoticeList",
        "https://kb.chaoxing.com/pc/curriculum/getMyLessons",
        "https://mooc2-ans.chaoxing.com/mooc2-ans/wrongque/data",
    }
)
_READONLY_TOPIC_POST_RE = re.compile(
    r"^https://groupweb\.chaoxing\.com/course/topic/[A-Za-z0-9_-]+/get(?:Top)?TopicList(?:\?|$)"
)

_UNSAFE_EXAM_PATH_RE = re.compile(
    r"(?:startExam|enterExam|reVersionTestStartNew|testPaperNew|doExam|takeExam|gotoExam)",
    re.I,
)
_UNSAFE_MUTATION_RE = re.compile(
    r"(?:submit|delete|remove|signIn|signOut|logout)", re.I
)
_RATE_MSG = "登录已失效、无访问权限或触发频控/人工验证码，请稍后重试或在浏览器完成后更新 Cookie。"


def is_readonly_post_allowed(url: str) -> bool:
    """Return True iff URL matches a strict read-only POST endpoint."""
    return url in READONLY_POST_WHITELIST or bool(_READONLY_TOPIC_POST_RE.match(url))


def _is_chaoxing_domain(host: str) -> bool:
    return is_chaoxing_domain(host)


def _cookie_from_dict(c: dict) -> http.cookiejar.Cookie | None:
    domain = str(c["domain"]).lower()
    if not _is_chaoxing_domain(domain.lstrip(".")):
        return None
    raw_exp = c.get("expirationDate", c.get("expires"))
    expires = int(raw_exp) if raw_exp and float(raw_exp) > 0 else None
    if expires and expires <= time.time():
        return None
    return http.cookiejar.Cookie(
        0,
        str(c["name"]),
        str(c["value"]),
        None,
        False,
        domain,
        domain.startswith("."),
        domain.startswith("."),
        str(c.get("path", "/")),
        True,
        True,
        expires,
        expires is None,
        None,
        None,
        {},
        False,
    )


def _build_cookie_jar(raw_text: str) -> tuple[http.cookiejar.CookieJar, str]:
    data = json.loads(raw_text)
    cookies = data.get("cookies", []) if isinstance(data, dict) else data
    if not isinstance(cookies, list) or not cookies:
        raise ValueError
    jar = http.cookiejar.CookieJar()
    new_uid = ""
    for item in cookies:
        ck = _cookie_from_dict(item)
        if ck is None:
            continue
        if ck.name in ("_uid", "UID") and ck.value and not new_uid:
            new_uid = ck.value
        jar.set_cookie(ck)
    if not list(jar):
        raise ValueError
    return jar, new_uid


def _raise_cookie_invalid() -> None:
    raise ChaoxingError(
        "Cookie JSON 格式错误、已过期或不包含超星域名。",
        code=COOKIE_INVALID,
        hint="请重新运行 chaoxing-fc login 或通过 chaoxing-fc auth import 重新导入。",
    )


class ChaoxingSession:
    """Async session managing Chaoxing cookies, security boundaries, and caches."""

    def __init__(self, settings: Settings, transport=None):
        self.settings = settings
        effective_transport = (
            transport if transport is not None else ChromiumAsyncTransport()
        )
        self.http = httpx.AsyncClient(
            transport=effective_transport,
            timeout=httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=30.0),
            follow_redirects=False,
            headers=dict(CHROMIUM_HEADERS),
        )
        self._cookie_lock = asyncio.Lock()
        self.resources: dict[str, dict] = {}
        self._resource_meta: dict[str, tuple[float, bool]] = {}
        self._resources_dirty = False
        self._cookie_stamp: tuple[int, int] | None = None
        self._cookie_uid: str | None = None
        self.courses_cache: tuple[float, list[dict]] | None = None
        self.material_base_cache: dict[tuple[str, str], dict] = {}
        self.course_menu_cache: dict[tuple[str, str], dict] = {}
        self.assignment_urls: dict[tuple[str, str, str], str] = {}
        self.exam_records: dict[tuple[str, str, str], dict] = {}

    def _resource_cache_path(self) -> Path:
        return self.settings.cookie_file.parent / RESOURCE_CACHE_FILENAME

    def _parse_resource_cache_entry(
        self, rid: object, rec: object, cutoff: float
    ) -> tuple[str, dict, float, bool] | None:
        if not isinstance(rid, str) or not isinstance(rec, dict):
            return None
        ts, item = rec.get("ts"), rec.get("item")
        if not isinstance(ts, (int, float)) or not isinstance(item, dict):
            return None
        if ts < cutoff or not isinstance(item.get("url"), str):
            return None
        return rid, item, float(ts), bool(rec.get("download", True))

    def _load_resource_cache(self, uid: str) -> None:
        cache_path = self._resource_cache_path()
        if not uid or not cache_path.is_file():
            return
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        entries = payload.get("entries") if isinstance(payload, dict) else None
        if (
            not isinstance(entries, dict)
            or payload.get("version") != 1
            or str(payload.get("uid") or "") != uid
        ):
            return
        cutoff = time.time() - RESOURCE_CACHE_TTL_SEC
        for rid, rec in entries.items():
            parsed = self._parse_resource_cache_entry(rid, rec, cutoff)
            if parsed and parsed[0] not in self.resources:
                key, item, ts, dl_flag = parsed
                self.resources[key] = dict(item)
                self._resource_meta[key] = (ts, dl_flag)

    def _write_cache_atomic(self, cache_path: Path, payload: dict) -> None:
        try:
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            atomic_write_bytes(cache_path, raw, prefix=".resources_cache_", mode=0o600, replace=True)
            self._resources_dirty = False
        except OSError:
            pass

    def save_resource_cache(self) -> None:
        if not self._resources_dirty or not self._cookie_uid:
            return
        now = time.time()
        cutoff = now - RESOURCE_CACHE_TTL_SEC
        valid = [
            (ts, rid, item, dl_flag)
            for rid, item in self.resources.items()
            for ts, dl_flag in (self._resource_meta.get(rid, (now, True)),)
            if ts >= cutoff and isinstance(item.get("url"), str)
        ]
        valid.sort(key=lambda t: t[0], reverse=True)
        payload = {
            "version": 1,
            "uid": self._cookie_uid,
            "entries": {
                rid: {"ts": ts, "download": dl_flag, "item": item}
                for ts, rid, item, dl_flag in valid[:RESOURCE_CACHE_MAX_ENTRIES]
            },
        }
        self._write_cache_atomic(self._resource_cache_path(), payload)

    def get_resource(self, resource_id: str) -> dict | None:
        item = self.resources.get(resource_id)
        if item is None:
            return None
        _, dl_flag = self._resource_meta.get(resource_id, (time.time(), True))
        self.validate_url(item["url"], download=dl_flag)
        return item

    async def aclose(self) -> None:
        self.save_resource_cache()
        await self.http.aclose()

    def _is_storage_host(self, host: str) -> bool:
        if any(host == d or host.endswith("." + d) for d in STORAGE_HOSTS):
            return True
        return not _is_chaoxing_domain(host)

    def validate_url(self, url: str, download: bool = False) -> None:
        p = urlsplit(url)
        host = (p.hostname or "").lower()
        if p.scheme != "https" or p.username or p.password or p.port not in (None, 443):
            raise ChaoxingError(
                "只允许 HTTPS 超星资源地址（默认 443 端口）。",
                code=INVALID_INPUT,
            )
        if not any(host == d or host.endswith("." + d) for d in self.settings.allowed_domains):
            raise ChaoxingError(
                f"资源域名 {host!r} 不在允许列表中；可在本地配置 CHAOXING_EXTRA_DOMAINS。",
                code=DOMAIN_NOT_ALLOWED,
                hint="确认该域名为可信文件域名后，将其加入环境变量 CHAOXING_EXTRA_DOMAINS 并重启服务。",
                details={"host": host},
            )
        if _UNSAFE_EXAM_PATH_RE.search(p.path):
            raise ChaoxingError(
                "只读服务严禁访问开考或作答入口。",
                code=UNSAFE_OPERATION,
            )
        if not self._is_storage_host(host):
            ext = PurePosixPath(p.path).suffix.lower().lstrip(".")
            if not (download and ext in FILE_EXTENSIONS) and _UNSAFE_MUTATION_RE.search(
                p.path
            ):
                raise ChaoxingError(
                    "只读服务不访问提交、删除、签到或退出接口。",
                    code=UNSAFE_OPERATION,
                )

    def _reset_caches(self, new_uid: str) -> None:
        self.courses_cache = None
        self.material_base_cache.clear()
        self.course_menu_cache.clear()
        self.assignment_urls.clear()
        self.exam_records.clear()
        if not new_uid or new_uid != self._cookie_uid:
            self.resources.clear()
            self._resource_meta.clear()
            self._resources_dirty = False
            self._load_resource_cache(new_uid)

    async def load_cookies(self) -> None:
        async with self._cookie_lock:
            path = self.settings.cookie_file
            if not path.is_file():
                raise ChaoxingError(
                    "缺少本地 Cookie 文件，请运行 chaoxing-fc login 或按 README 导出已登录的超星 Cookie。",
                    code=COOKIE_MISSING,
                    hint="在终端执行 chaoxing-fc login 扫码登录。",
                )
            stamp = (path.stat().st_mtime_ns, path.stat().st_size)
            if stamp == self._cookie_stamp:
                return
            try:
                jar, new_uid = _build_cookie_jar(path.read_text(encoding="utf-8-sig"))
            except (ValueError, KeyError, TypeError):
                _raise_cookie_invalid()
            self.http.cookies = httpx.Cookies(jar)
            self._reset_caches(new_uid)
            self._cookie_uid = new_uid
            self._cookie_stamp = stamp

    def _check_auth_url(self, url_str: str, status_code: int = 200) -> None:
        lower = url_str.lower()
        if status_code == 202 or any(
            s in lower for s in ("antispider", "verifycode/studychapter")
        ):
            raise ChaoxingAuthError(_RATE_MSG, code=RATE_LIMITED, retryable=True)
        if status_code in (401, 403) or "passport2.chaoxing.com/login" in lower:
            raise ChaoxingAuthError(_RATE_MSG, code=AUTH_EXPIRED, retryable=True)

    def _request_headers(
        self, url: str, download: bool, extra_headers: dict[str, str] | None
    ) -> dict[str, str]:
        host = (urlsplit(url).hostname or "").lower()
        headers = (
            {"Referer": "https://mooc1.chaoxing.com/"}
            if download or _is_chaoxing_domain(host)
            else {}
        )
        if extra_headers:
            headers.update(extra_headers)
        return headers

    async def _sleep_retry(self, attempt: int) -> bool:
        if attempt >= 2:
            return False
        if self.settings.request_delay_ms > 0:
            await asyncio.sleep((0.5, 1.5)[attempt])
        return True

    @asynccontextmanager
    async def response(
        self,
        url: str,
        download: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> AsyncIterator[httpx.Response]:
        await self.load_cookies()
        for _ in range(8):
            self.validate_url(url, download=download)
            self._check_auth_url(url)
            headers = self._request_headers(url, download, extra_headers)
            redirect_target = await self._stream_once(url, headers)
            if isinstance(redirect_target, str):
                url = redirect_target
                continue
            resp, ctx = redirect_target
            try:
                yield resp
            finally:
                await ctx.__aexit__(None, None, None)
            return
        raise ChaoxingError("重定向次数过多。", code=PARSE_FAILED)

    async def _stream_once(self, url: str, headers: dict[str, str]):
        for attempt in range(3):
            ctx = self.http.stream("GET", url, headers=headers)
            try:
                resp = await ctx.__aenter__()
            except httpx.TransportError:
                await ctx.__aexit__(None, None, None)
                if await self._sleep_retry(attempt):
                    continue
                raise
            if resp.is_redirect:
                loc = resp.headers.get("location")
                await ctx.__aexit__(None, None, None)
                if not loc:
                    raise ChaoxingError("重定向缺少目标地址。", code=PARSE_FAILED)
                return urljoin(url, loc)
            try:
                self._check_auth_url(str(resp.url), resp.status_code)
                if resp.status_code in (502, 503, 504) and await self._sleep_retry(attempt):
                    await ctx.__aexit__(None, None, None)
                    continue
                resp.raise_for_status()
            except Exception:
                await ctx.__aexit__(None, None, None)
                raise
            return (resp, ctx)
        raise ChaoxingError("请求失败。", code=PARSE_FAILED)

    async def _post_with_retry(
        self, url: str, data: dict, headers: dict[str, str]
    ) -> httpx.Response:
        for attempt in range(3):
            try:
                resp = await self.http.post(url, data=data, headers=headers)
            except httpx.TransportError:
                if await self._sleep_retry(attempt):
                    continue
                raise
            if resp.is_redirect:
                self._check_auth_url(resp.headers.get("location", ""), 302)
                raise ChaoxingAuthError("需要重新登录或人工验证，请更新 Cookie。")
            self._check_auth_url(str(resp.url), resp.status_code)
            if resp.status_code in (502, 503, 504) and await self._sleep_retry(attempt):
                continue
            resp.raise_for_status()
            return resp
        raise ChaoxingError("请求失败。", code=PARSE_FAILED)

    async def _post_readonly(
        self,
        url: str,
        data: dict,
        referer: str,
        extra_headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        if not is_readonly_post_allowed(url):
            raise ChaoxingError(
                "只读服务拒绝向非白名单接口发起 POST 请求。",
                code=UNSAFE_OPERATION,
            )
        await self.load_cookies()
        self.validate_url(url)
        headers = {"Referer": referer, **(extra_headers or {})}
        return await self._post_with_retry(url, data, headers)

    async def post_readonly_json(
        self,
        url: str,
        data: dict,
        referer: str,
        extra_headers: dict[str, str] | None = None,
    ) -> dict:
        resp = await self._post_readonly(url, data, referer, extra_headers)
        try:
            parsed = resp.json()
        except ValueError as exc:
            raise ChaoxingError(
                "只读接口未返回 JSON，请检查登录状态。", code=PARSE_FAILED
            ) from exc
        if not isinstance(parsed, dict):
            raise ChaoxingError("只读接口返回格式异常。", code=PARSE_FAILED)
        return parsed

    async def post_readonly_text(
        self,
        url: str,
        data: dict,
        referer: str,
        extra_headers: dict[str, str] | None = None,
    ) -> str:
        resp = await self._post_readonly(url, data, referer, extra_headers)
        return resp.text

    async def throttle(self) -> None:
        if self.settings.request_delay_ms > 0:
            jitter = random.uniform(0.75, 1.25)
            await asyncio.sleep((self.settings.request_delay_ms / 1000.0) * jitter)

    async def get_page(
        self,
        url: str,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        async with self.response(url, extra_headers=extra_headers) as r:
            buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf.extend(chunk)
                if len(buf) > 8 * 1024 * 1024:
                    raise ChaoxingError(
                        "页面超过 8 MiB；请使用下载工具获取文件。",
                        code=INVALID_INPUT,
                    )
            text = buf.decode(r.encoding or "utf-8", errors="replace")
            soup = BeautifulSoup(text, "html.parser")
            if (
                soup.select_one('input[type="password"]')
                or "antispiderShowVerify" in text
                or "verifycode/studychapter" in text.lower()
            ):
                code = (
                    RATE_LIMITED
                    if (
                        "antispiderShowVerify" in text
                        or "verifycode/studychapter" in text.lower()
                    )
                    else AUTH_EXPIRED
                )
                raise ChaoxingAuthError("需要重新登录或人工验证，请更新 Cookie。", code=code)
            return text, str(r.url)

    def register(self, item: dict, download: bool = True) -> dict:
        self.validate_url(item["url"], download=download)
        resource_id = hashlib.sha256(item["url"].encode()).hexdigest()[:24]
        self.resources[resource_id] = dict(item)
        self._resource_meta[resource_id] = (time.time(), download)
        self._resources_dirty = True
        return {"resource_id": resource_id, **item}
