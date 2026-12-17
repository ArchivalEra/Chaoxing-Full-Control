"""Chromium TLS/HTTP2 impersonation transports backed by curl_cffi."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import httpx
from curl_cffi.requests import AsyncSession, RequestsError, Session

CHROMIUM_IMPERSONATE = "chrome154"

CHROMIUM_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/154.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "sec-ch-ua": '"Chromium";v="154", "Not_A Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Linux"',
}

_STRIP_REQUEST_HEADERS = frozenset(
    {"host", "content-length", "accept-encoding", "connection"}
)
_STRIP_RESPONSE_HEADERS = frozenset(
    {"content-encoding", "transfer-encoding", "content-length"}
)


def _encode_response_headers(resp) -> list[tuple[bytes, bytes]]:
    return [
        (
            k.encode("latin-1", errors="ignore"),
            v.encode("utf-8", errors="surrogateescape"),
        )
        for k, v in resp.headers.multi_items()
        if k.lower() not in _STRIP_RESPONSE_HEADERS
    ]


def _forward_headers(request: httpx.Request) -> dict[str, str]:
    out = {k.lower(): v for k, v in CHROMIUM_HEADERS.items()}
    for k, v in request.headers.items():
        lk = k.lower()
        if lk in _STRIP_REQUEST_HEADERS:
            continue
        if lk == "user-agent" and v.startswith("python-httpx/"):
            continue
        out[lk] = v
    return out


class _CurlAsyncByteStream(httpx.AsyncByteStream):
    def __init__(self, stream_ctx, resp) -> None:
        self._stream_ctx = stream_ctx
        self._resp = resp

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self._resp.aiter_content():
                if chunk:
                    yield chunk
        except RequestsError as exc:
            raise httpx.TransportError(str(exc)) from exc

    async def aclose(self) -> None:
        await self._stream_ctx.__aexit__(None, None, None)


class ChromiumAsyncTransport(httpx.AsyncBaseTransport):
    """Async httpx transport impersonating local Linux Chromium via curl_cffi."""

    def __init__(self, impersonate: str = CHROMIUM_IMPERSONATE) -> None:
        self._session = AsyncSession(
            impersonate=impersonate,
            allow_redirects=False,
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raw_body = await request.aread()
        body = raw_body if raw_body else None
        headers = _forward_headers(request)
        timeout = request.extensions.get("timeout", {})
        read_timeout = timeout.get("read") or timeout.get("pool") or 60.0
        # Bypass curl_cffi's internal jar; httpx.AsyncClient manages cookies per request.
        self._session.cookies.clear()
        stream_ctx = self._session.stream(
            request.method,
            str(request.url),
            headers=headers,
            data=body,
            timeout=float(read_timeout),
        )
        try:
            resp = await stream_ctx.__aenter__()
        except RequestsError as exc:
            raise httpx.TransportError(str(exc)) from exc

        raw_headers = _encode_response_headers(resp)
        return httpx.Response(
            status_code=resp.status_code,
            headers=raw_headers,
            stream=_CurlAsyncByteStream(stream_ctx, resp),
            extensions={"http_version": b"HTTP/2" if resp.http_version == 2 else b"HTTP/1.1"},
        )

    async def aclose(self) -> None:
        await self._session.close()


class _CurlSyncByteStream(httpx.SyncByteStream):
    def __init__(self, data: bytes) -> None:
        self._data = data

    def __iter__(self) -> Iterator[bytes]:
        if self._data:
            yield self._data


class ChromiumSyncTransport(httpx.BaseTransport):
    """Sync httpx transport impersonating local Linux Chromium via curl_cffi."""

    def __init__(self, impersonate: str = CHROMIUM_IMPERSONATE) -> None:
        self._session = Session(
            impersonate=impersonate,
            allow_redirects=False,
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        raw_body = request.read()
        body = raw_body if raw_body else None
        headers = _forward_headers(request)
        timeout = request.extensions.get("timeout", {})
        read_timeout = timeout.get("read") or 30.0
        self._session.cookies.clear()
        try:
            resp = self._session.request(
                request.method,
                str(request.url),
                headers=headers,
                data=body,
                timeout=float(read_timeout),
            )
        except RequestsError as exc:
            raise httpx.TransportError(str(exc)) from exc

        raw_headers = _encode_response_headers(resp)
        return httpx.Response(
            status_code=resp.status_code,
            headers=raw_headers,
            stream=_CurlSyncByteStream(resp.content),
        )

    def close(self) -> None:
        self._session.close()
