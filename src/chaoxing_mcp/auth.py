"""Local authentication helpers: cookie inspection, multi-format import, and QR login."""

import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

import httpx
from bs4 import BeautifulSoup

from .browser_transport import CHROMIUM_HEADERS, ChromiumSyncTransport

CHAOXING_COOKIE_DOMAINS = ("chaoxing.com", "chaoxing.com.cn")
RECOMMENDED_COOKIE_NAMES = ("_uid", "uf", "_d", "vc3")

_DESKTOP_HEADERS = dict(CHROMIUM_HEADERS)


def is_chaoxing_cookie_domain(domain: str) -> bool:
    bare = domain.strip().lower().lstrip(".")
    return any(
        bare == d or bare.endswith("." + d) for d in CHAOXING_COOKIE_DOMAINS
    )


def _extract_expiry(cookie: dict) -> int | None:
    raw = cookie.get("expirationDate", cookie.get("expires"))
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    return int(val)


def _load_cookie_list(path: Path) -> list | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return None
    cookies = data.get("cookies", []) if isinstance(data, dict) else data
    return cookies if isinstance(cookies, list) and cookies else None


def _missing_recommended(unexpired_names: set[str]) -> list[str]:
    missing: list[str] = []
    if "_uid" not in unexpired_names and "UID" not in unexpired_names:
        missing.append("_uid")
    for req in ("uf", "_d", "vc3"):
        if req not in unexpired_names:
            missing.append(req)
    return missing


def inspect_cookie_file(path: Path) -> dict:
    """Inspect local cookie file without network calls and without exposing secret values."""
    base_err = {
        "exists": path.is_file(),
        "status": "invalid" if path.is_file() else "missing",
        "cookie_count": 0,
        "expired_count": 0,
        "earliest_expiry": "",
        "missing_recommended": list(RECOMMENDED_COOKIE_NAMES),
        "uid": "",
    }
    cookies = _load_cookie_list(path) if path.is_file() else None
    if cookies is None:
        return base_err

    now = time.time()
    unexpired_names: set[str] = set()
    unexpired_count = expired_count = 0
    expiries: list[int] = []
    uid = ""
    for item in cookies:
        if not isinstance(item, dict):
            continue
        domain, name = str(item.get("domain", "")), str(item.get("name", ""))
        if not domain or not name or not is_chaoxing_cookie_domain(domain):
            continue
        exp = _extract_expiry(item)
        if exp is not None and exp <= now:
            expired_count += 1
            continue
        unexpired_count += 1
        unexpired_names.add(name)
        if exp is not None:
            expiries.append(exp)
        if name in ("_uid", "UID") and not uid:
            uid = str(item.get("value", ""))

    status = "ok" if unexpired_count > 0 else ("expired" if expired_count > 0 else "invalid")
    earliest_expiry = (
        datetime.fromtimestamp(min(expiries), tz=UTC).isoformat().replace("+00:00", "Z")
        if expiries
        else ""
    )
    return {
        "exists": True,
        "status": status,
        "cookie_count": unexpired_count,
        "expired_count": expired_count,
        "earliest_expiry": earliest_expiry,
        "missing_recommended": _missing_recommended(unexpired_names),
        "uid": uid,
    }


def _filter_cookies(raw_cookies: list[dict]) -> list[dict]:
    now = time.time()
    filtered: list[dict] = []
    for c in raw_cookies:
        if not isinstance(c, dict):
            continue
        domain = str(c.get("domain", "")).strip().lower()
        name = str(c.get("name", "")).strip()
        if not domain or not name or "value" not in c:
            continue
        if not is_chaoxing_cookie_domain(domain):
            continue
        exp = _extract_expiry(c)
        if exp is not None and exp <= now:
            continue
        entry: dict = {
            "name": name,
            "value": str(c["value"]),
            "domain": domain,
            "path": str(c.get("path") or "/"),
            "secure": bool(c.get("secure", True)),
        }
        if "httpOnly" in c:
            entry["httpOnly"] = bool(c["httpOnly"])
        if exp is not None:
            entry["expirationDate"] = exp
        filtered.append(entry)
    return filtered


def _parse_json_cookies(text: str) -> list[dict]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError("Cookie JSON 解析失败。") from exc
    cookies = data.get("cookies") if isinstance(data, dict) else (data if isinstance(data, list) else None)
    if not cookies:
        raise ValueError("Cookie JSON 格式无效，需要 Cookie 数组或 Playwright storage state。")
    parsed = _filter_cookies(cookies)
    if not parsed:
        raise ValueError("未找到未过期的超星域名（chaoxing.com / chaoxing.com.cn）Cookie。")
    return parsed


def _parse_netscape_cookies(text: str) -> list[dict]:
    rows: list[dict] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or (stripped.startswith("#") and not stripped.startswith("#HttpOnly_")):
            continue
        http_only = stripped.startswith("#HttpOnly_")
        if http_only:
            stripped = stripped[len("#HttpOnly_") :]
        parts = stripped.split("\t")
        if len(parts) != 7:
            continue
        domain, _flag, path, secure, expires, name, value = parts
        row: dict = {
            "name": name,
            "value": value,
            "domain": domain,
            "path": path or "/",
            "secure": secure.upper() == "TRUE",
            "httpOnly": http_only,
        }
        if expires.isdigit() and int(expires) > 0:
            row["expirationDate"] = int(expires)
        rows.append(row)
    return rows


def _parse_cookie_header(header_val: str) -> list[dict]:
    rows: list[dict] = []
    for segment in header_val.split(";"):
        part = segment.strip()
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        if name.strip():
            rows.append(
                {
                    "name": name.strip(),
                    "value": value.strip(),
                    "domain": ".chaoxing.com",
                    "path": "/",
                    "secure": True,
                }
            )
    return _filter_cookies(rows)


def parse_cookie_text_with_warnings(raw: str) -> tuple[list[dict], list[str]]:
    """Parse JSON array, Playwright storage state, Netscape cookies.txt, or Cookie header."""
    text = raw.lstrip("\ufeff").strip()
    if not text:
        raise ValueError("Cookie 内容为空。")
    if text.startswith(("{", "[")):
        return _parse_json_cookies(text), []
    netscape_rows = _parse_netscape_cookies(text)
    if netscape_rows:
        parsed_list = _filter_cookies(netscape_rows)
        if not parsed_list:
            raise ValueError("cookies.txt 中没有未过期的超星域名 Cookie。")
        return parsed_list, []
    header_val = re.sub(r"^cookie\s*:\s*", "", text, flags=re.I)
    if "=" in header_val:
        parsed_list = _parse_cookie_header(header_val)
        if parsed_list:
            return parsed_list, [
                "从 Cookie 请求头导入可能缺少 HttpOnly 或特定子域记录，如登录失败建议使用扫码登录或完整 JSON 导出。"
            ]
    raise ValueError("无法识别的 Cookie 格式；支持 JSON 数组、Playwright storage state、cookies.txt 或 Cookie 请求头。")


def parse_cookie_text(raw: str) -> list[dict]:
    cookies, _ = parse_cookie_text_with_warnings(raw)
    return cookies


def save_cookies(cookies: list[dict], path: Path) -> None:
    """Atomically write normalized Chaoxing cookies to JSON with owner-only permissions on POSIX."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".cookies-",
            delete=False,
        ) as f:
            tmp_path = Path(f.name)
            json.dump(cookies, f, ensure_ascii=False, indent=2)
        if os.name != "nt":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _parse_ihdr(chunk: bytes) -> tuple[int, int, int] | None:
    if len(chunk) != 13:
        return None
    w, h, bdepth, ctype_i, _comp, _filt, inter = struct.unpack(">IIBBBBB", chunk)
    if bdepth != 8 or inter != 0 or ctype_i not in (0, 2, 3, 4, 6) or not (0 < w <= 2048 and 0 < h <= 2048):
        return None
    return w, h, ctype_i


def _iter_png_chunks(png_bytes: bytes):
    pos = 8
    while pos + 8 <= len(png_bytes):
        length, ctype = struct.unpack(">I4s", png_bytes[pos : pos + 8])
        end = pos + 8 + length
        if end + 4 > len(png_bytes):
            yield b"__TRUNC__", b""
            return
        yield ctype, png_bytes[pos + 8 : end]
        pos = end + 4
        if ctype == b"IEND":
            return


def _parse_png_chunks(png_bytes: bytes) -> tuple[int, int, int, list[tuple[int, int, int]], bytes] | None:
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    hdr, idat, palette = None, bytearray(), []
    for ctype, chunk in _iter_png_chunks(png_bytes):
        if ctype == b"__TRUNC__" or (ctype == b"IHDR" and (hdr := _parse_ihdr(chunk)) is None):
            return None
        if ctype == b"PLTE":
            palette = [(chunk[i], chunk[i + 1], chunk[i + 2]) for i in range(0, len(chunk) - (len(chunk) % 3), 3)]
        elif ctype == b"IDAT":
            idat.extend(chunk)
    return (*hdr, palette, bytes(idat)) if hdr and idat else None


def _unfilter_sub(row: bytearray, _prev: bytearray, bpp: int) -> None:
    for i in range(bpp, len(row)):
        row[i] = (row[i] + row[i - bpp]) & 0xFF


def _unfilter_up(row: bytearray, prev: bytearray, _bpp: int) -> None:
    for i in range(len(row)):
        row[i] = (row[i] + prev[i]) & 0xFF


def _unfilter_avg(row: bytearray, prev: bytearray, bpp: int) -> None:
    for i in range(len(row)):
        a = row[i - bpp] if i >= bpp else 0
        row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF


def _unfilter_paeth(row: bytearray, prev_row: bytearray, bpp: int) -> None:
    for i in range(len(row)):
        a = row[i - bpp] if i >= bpp else 0
        c = prev_row[i - bpp] if i >= bpp else 0
        row[i] = (row[i] + _paeth(a, prev_row[i], c)) & 0xFF


_PNG_UNFILTERS = {
    1: _unfilter_sub,
    2: _unfilter_up,
    3: _unfilter_avg,
    4: _unfilter_paeth,
}


def _unfilter_scanline(filt: int, row: bytearray, prev_row: bytearray, bpp: int) -> bool:
    if filt == 0:
        return True
    fn = _PNG_UNFILTERS.get(filt)
    if fn is None:
        return False
    fn(row, prev_row, bpp)
    return True


def _scanline_to_luminance(
    row: bytearray, color_type: int, bpp: int, palette: list[tuple[int, int, int]]
) -> list[int]:
    if color_type == 0:
        return list(row)
    if color_type == 4:
        return [row[i] for i in range(0, len(row), 2)]
    if color_type == 3:
        return [
            ((77 * palette[p][0] + 150 * palette[p][1] + 29 * palette[p][2]) >> 8)
            if p < len(palette)
            else 255
            for p in row
        ]
    return [
        (77 * row[i] + 150 * row[i + 1] + 29 * row[i + 2]) >> 8
        for i in range(0, len(row), bpp)
    ]


def _decode_png_luminance(png_bytes: bytes) -> list[list[int]] | None:
    """Decode non-interlaced 8-bit PNG bytes into an 8-bit grayscale matrix."""
    parsed = _parse_png_chunks(png_bytes)
    if parsed is None:
        return None
    _width, height, color_type, palette, idat = parsed
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    stride = _width * bpp
    try:
        raw = zlib.decompress(idat)
    except zlib.error:
        return None
    if len(raw) < height * (1 + stride):
        return None
    prev_row = bytearray(stride)
    matrix: list[list[int]] = []
    idx = 0
    for _y in range(height):
        filt = raw[idx]
        row = bytearray(raw[idx + 1 : idx + 1 + stride])
        idx += 1 + stride
        if not _unfilter_scanline(filt, row, prev_row, bpp):
            return None
        prev_row = row
        matrix.append(_scanline_to_luminance(row, color_type, bpp, palette))
    return matrix


def _estimate_qr_module(row_bits: list[bool]) -> int:
    runs: list[int] = []
    cur, run_len = row_bits[0], 0
    for val in row_bits:
        if val == cur:
            run_len += 1
        else:
            runs.append(run_len)
            cur, run_len = val, 1
    runs.append(run_len)
    if runs[0] >= 7 and len(runs) >= 3:
        cand = max(1, round(runs[0] / 7))
        if cand > 1:
            return cand
    g = 0
    for r in runs:
        g = math.gcd(g, r)
    return g if g > 1 else max(1, min(runs))


def _half_block_char(top: bool, bot: bool) -> str:
    if not top and not bot:
        return "█"
    if not top and bot:
        return "▀"
    return "▄" if top and not bot else " "


def render_png_qr_ascii(png_bytes: bytes) -> str | None:
    """Render a PNG QR image as compact terminal Unicode half-blocks."""
    lum = _decode_png_luminance(png_bytes)
    if lum is None:
        return None
    dark = [[cell < 128 for cell in row] for row in lum]
    ys = [y for y in range(len(dark)) if any(dark[y])]
    xs = [x for x in range(len(dark[0])) if any(dark[y][x] for y in range(len(dark)))]
    if not ys or not xs:
        return None
    y0, y1, x0, x1 = ys[0], ys[-1], xs[0], xs[-1]
    crop_w, crop_h = x1 - x0 + 1, y1 - y0 + 1
    mod = _estimate_qr_module(dark[y0][x0 : x1 + 1])
    cols, rows = max(1, round(crop_w / mod)), max(1, round(crop_h / mod))
    if cols > 64 or rows > 64:
        scale = max(cols / 45, rows / 45)
        cols, rows = max(1, int(cols / scale)), max(1, int(rows / scale))

    grid: list[list[bool]] = [[False] * (cols + 2)]
    for ry in range(rows):
        sy = min(y1, y0 + int((ry + 0.5) * crop_h / rows))
        grid.append(
            [False, *(dark[sy][min(x1, x0 + int((rx + 0.5) * crop_w / cols))] for rx in range(cols)), False]
        )
    grid.append([False] * (cols + 2))
    return "\n".join(
        "".join(
            _half_block_char(t, b)
            for t, b in zip(grid[y], grid[y + 1] if y + 1 < len(grid) else [False] * len(grid[y]), strict=False)
        )
        for y in range(0, len(grid), 2)
    )


_TK_QR_SCRIPT = """
import sys, tkinter as tk
path, title = sys.argv[1], sys.argv[2]
root = tk.Tk()
root.title(title)
root.configure(bg="white")
root.resizable(False, False)
img = tk.PhotoImage(file=path)
w = img.width()
if 0 < w < 260:
    img = img.zoom(max(2, (260 + w - 1) // w))
lbl = tk.Label(root, image=img, bg="white", padx=16, pady=12)
lbl.pack()
msg = tk.Label(
    root,
    text="请使用手机学习通 App 扫码并确认登录\\n登录成功后此窗口将自动关闭",
    bg="white",
    fg="#222222",
    font=("Sans", 10),
    pady=8,
)
msg.pack()
root.update_idletasks()
sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
ww, wh = root.winfo_width(), root.winfo_height()
root.geometry(f"+{max(0, (sw - ww) // 2)}+{max(0, (sh - wh) // 2)}")
root.lift()
root.mainloop()
""".strip()


def cleanup_expired_qr_files(
    directory: Path,
    extra_paths: Iterable[Path] = (),
    exclude: Iterable[Path] = (),
) -> int:
    """Remove stale/expired QR images in directory and extra_paths; never touch cookies."""
    excluded = {p.resolve() for p in exclude}
    candidates: list[Path] = []
    if directory.is_dir():
        for pattern in ("login_qr.png", "login_qr_*.png"):
            candidates.extend(directory.glob(pattern))
    candidates.extend(extra_paths)

    seen: set[Path] = set()
    removed = 0
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved in excluded or resolved in seen:
            continue
        seen.add(resolved)
        if path.is_file() or path.is_symlink():
            try:
                path.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


def _has_gui_display() -> bool:
    if sys.platform.startswith("win") or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


@dataclass
class _QRWindowHandle:
    method: str
    process: subprocess.Popen | None = None

    def close(self) -> None:
        if self.method == "tk" and self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.process.kill()


def _try_tk_qr_window(qr_path: Path, qr_bytes: bytes) -> _QRWindowHandle | None:
    if not qr_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", _TK_QR_SCRIPT, str(qr_path), "超星学习通扫码登录"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.15)
        if proc.poll() is None:
            return _QRWindowHandle(method="tk", process=proc)
    except OSError:
        pass
    return None


def _open_qr_window(qr_path: Path, qr_bytes: bytes) -> _QRWindowHandle | None:
    """Open a lightweight GUI window displaying the QR image; return handle or None."""
    if not _has_gui_display():
        return None
    tk_handle = _try_tk_qr_window(qr_path, qr_bytes)
    if tk_handle is not None:
        return tk_handle
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(qr_path))  # type: ignore[attr-defined]
            return _QRWindowHandle(method="system")
        cmd = ["open", str(qr_path)] if sys.platform == "darwin" else ([shutil.which("xdg-open") or "", str(qr_path)])
        if cmd[0]:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=(sys.platform != "darwin"))
            return _QRWindowHandle(method="system")
    except OSError:
        pass
    return None


def _poll_qr_auth(
    client: httpx.Client,
    enc: str,
    uuid: str,
    timeout_sec: int,
    poll_interval: float,
    out: TextIO,
) -> None:
    deadline = time.monotonic() + timeout_sec
    scanned_notified = False
    while time.monotonic() < deadline:
        status_resp = client.post("https://passport2.chaoxing.com/getauthstatus", data={"enc": enc, "uuid": uuid})
        status_resp.raise_for_status()
        payload = status_resp.json()
        if payload.get("status") is True:
            return
        stype = str(payload.get("type", ""))
        if stype == "4" and not scanned_notified:
            print("已扫码，请在手机学习通 App 上点击确认登录...", file=out)
            scanned_notified = True
        elif stype == "2":
            raise TimeoutError("二维码已失效，请重新运行登录命令。")
        elif stype == "6":
            raise ValueError("用户已在手机端取消登录。")
        if poll_interval > 0:
            time.sleep(poll_interval)
    raise TimeoutError(f"等待扫码超时（{timeout_sec} 秒），请重试。")


def _collect_jar_cookies(client: httpx.Client) -> list[dict]:
    cookies: list[dict] = []
    for c in client.cookies.jar:
        if not is_chaoxing_cookie_domain(c.domain):
            continue
        item: dict = {"name": c.name, "value": c.value or "", "domain": c.domain, "path": c.path or "/", "secure": bool(c.secure)}
        if c.expires:
            item["expirationDate"] = int(c.expires)
        cookies.append(item)
    if not cookies:
        raise ValueError("扫码验证通过，但未获取到有效的超星 Cookie。")
    return cookies


def qr_login(
    cookie_file: Path,
    timeout_sec: int = 180,
    qr_output: Path | None = None,
    transport=None,
    poll_interval: float = 2.5,
    out: TextIO = sys.stderr,
    open_window: bool = True,
    keep_qr: bool = False,
) -> dict:
    """Perform Chaoxing QR code login and save resulting cookies locally."""
    cleanup_expired_qr_files(cookie_file.parent)
    with httpx.Client(
        transport=transport if transport is not None else ChromiumSyncTransport(),
        timeout=httpx.Timeout(connect=15.0, read=30.0, write=30.0, pool=30.0),
        follow_redirects=True,
        headers=_DESKTOP_HEADERS,
    ) as client:
        login_resp = client.get(
            "https://passport2.chaoxing.com/login",
            params={"fid": "", "newversion": "true", "refer": "https://i.chaoxing.com"},
        )
        login_resp.raise_for_status()
        soup = BeautifulSoup(login_resp.text, "html.parser")
        uuid = str((soup.select_one("input#uuid") or {}).get("value", "")).strip()
        enc = str((soup.select_one("input#enc") or {}).get("value", "")).strip()
        if not uuid or not enc:
            raise ValueError("未能从登录页提取 uuid/enc，超星登录页结构可能已变化。")

        qr_resp = client.get("https://passport2.chaoxing.com/createqr", params={"uuid": uuid, "fid": "-1"})
        qr_resp.raise_for_status()
        qr_path = qr_output or (cookie_file.parent / f"login_qr_{uuid[:8]}.png")
        qr_path.parent.mkdir(parents=True, exist_ok=True)
        qr_path.write_bytes(qr_resp.content)

        window = _open_qr_window(qr_path, qr_resp.content) if open_window else None
        try:
            ascii_qr = render_png_qr_ascii(qr_resp.content)
            if ascii_qr:
                print(ascii_qr, file=out)
            msg = "已自动弹出二维码窗口，请使用手机学习通 App 扫码并确认登录..." if window else "请使用手机学习通 App 扫码并确认登录..."
            print(msg, file=out)
            print(f"二维码图片位置: {qr_path}", file=out)
            _poll_qr_auth(client, enc, uuid, timeout_sec, poll_interval, out)
            try:
                client.get("https://i.chaoxing.com/base")
            except httpx.HTTPError:
                pass
            cookies = _collect_jar_cookies(client)
            save_cookies(cookies, cookie_file)
            return {"cookie_file": str(cookie_file), "cookie_count": len(cookies)}
        finally:
            if window is not None:
                window.close()
            removed = cleanup_expired_qr_files(
                cookie_file.parent,
                exclude=[qr_path] if keep_qr else (),
                extra_paths=() if keep_qr else [qr_path],
            )
            if removed > 0:
                print("已自动清理过期二维码图片。", file=out)
