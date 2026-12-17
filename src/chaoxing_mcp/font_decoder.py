"""Offline font-cxsecret deobfuscation using fontTools glyph fingerprints."""

import base64
import hashlib
import io
import json
import os
import re
import tempfile
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag
from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTCollection, TTFont

_FONT_DATA_URI_RE = re.compile(
    r"""data:(?:application/font-ttf|application/x-font-ttf|font/ttf|font/woff|application/font-woff|application/octet-stream)[^'")]*base64,([A-Za-z0-9+/=\s]+)""",
    re.I,
)
_CONTOUR_BBOX_MAX_AVG_ERR = 28.0


def _decode_css_font(css: str) -> bytes | None:
    m = _FONT_DATA_URI_RE.search(css)
    if not m:
        return None
    try:
        return base64.b64decode(re.sub(r"\s+", "", m.group(1)), validate=True)
    except ValueError:
        return None


def extract_cxsecret_font_bytes(soup: BeautifulSoup) -> bytes | None:
    """Extract base64-encoded TTF/WOFF bytes from embedded font-cxsecret @font-face rules."""
    fallback_css: list[str] = []
    for style in soup.select("style"):
        css = style.get_text()
        if "@font-face" not in css:
            continue
        if "font-cxsecret" in css:
            return _decode_css_font(css)
        fallback_css.append(css)
    for css in fallback_css:
        data = _decode_css_font(css)
        if data is not None:
            return data
    return None


def _raw_glyf_md5(font: TTFont, glyph_name: str, glyf_bytes: bytes, loca_table) -> str:
    if not glyf_bytes or loca_table is None:
        return ""
    try:
        gid = font.getGlyphID(glyph_name)
        start = int(loca_table[gid])
        end = int(loca_table[gid + 1])
        if end > start:
            return hashlib.md5(glyf_bytes[start:end]).hexdigest()
    except Exception:
        return ""
    return ""


def _glyf_contour_sha(glyf_table, glyph_name: str) -> str:
    if glyf_table is None:
        return ""
    try:
        glyph = glyf_table[glyph_name]
        if getattr(glyph, "numberOfContours", 0) == 0:
            return ""
        coords, end_pts, flags = glyph.getCoordinates(glyf_table)
        coord_list = [(int(x), int(y)) for x, y in coords]
        flag_list = [int(f) & 1 for f in flags]
        payload = f"{len(end_pts)}:{list(end_pts)}:{coord_list}:{flag_list}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
    except Exception:
        return ""


def _contour_points(glyph_set, glyph_name: str) -> list[list[tuple[float, float]]]:
    rp = RecordingPen()
    try:
        glyph_set[glyph_name].draw(rp)
    except Exception:
        return []
    contours: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []
    for op, pts in rp.value:
        if op == "addComponent":
            continue
        clean = [p for p in pts if isinstance(p, tuple) and len(p) == 2]
        if op == "moveTo":
            if cur:
                contours.append(cur)
            cur = clean[:1]
        elif clean:
            cur.extend(clean)
    if cur:
        contours.append(cur)
    return [c for c in contours if c]


def _extract_contour_bboxes(glyph_set, glyph_name: str, scale: float) -> list[int]:
    """Return sorted per-contour `[minx, miny, maxx, maxy, ...]` normalized to 1000 EM."""
    boxes = [
        (
            round(min(p[0] for p in c) * scale),
            round(min(p[1] for p in c) * scale),
            round(max(p[0] for p in c) * scale),
            round(max(p[1] for p in c) * scale),
        )
        for c in _contour_points(glyph_set, glyph_name)
    ]
    boxes.sort()
    return [coord for box in boxes for coord in box]


def _extract_glyph_fingerprints(font: TTFont) -> list[tuple[int, str, str, list[int]]]:
    """Return `(codepoint, raw_glyf_md5, contour_sha256, normalized_contour_bboxes)`."""
    cmap = font.getBestCmap() or {}
    if not cmap:
        return []
    glyf_table = font.get("glyf", None)
    loca_table = font.get("loca", None)
    has_raw = (
        glyf_table is not None
        and loca_table is not None
        and getattr(font, "reader", None) is not None
        and "glyf" in font.reader
    )
    raw_bytes = font.reader["glyf"] if has_raw else b""
    glyph_set = font.getGlyphSet()
    units_per_em = int(getattr(font["head"], "unitsPerEm", 1000) or 1000)
    scale = 1000.0 / units_per_em

    results: list[tuple[int, str, str, list[int]]] = []
    for cp, glyph_name in cmap.items():
        raw_md5 = _raw_glyf_md5(font, glyph_name, raw_bytes, loca_table)
        contour_sha = _glyf_contour_sha(glyf_table, glyph_name)
        bboxes = _extract_contour_bboxes(glyph_set, glyph_name, scale)
        if raw_md5 or contour_sha or bboxes:
            results.append((int(cp), raw_md5, contour_sha, bboxes))
    return results


def _pick_ttc_index(path: Path) -> int:
    try:
        ttc = TTCollection(path, lazy=True)
        for idx, f in enumerate(ttc.fonts):
            name = (f["name"].getDebugName(1) or "").lower()
            if "sc" in name or "cn" in name:
                return idx
    except Exception:
        return 0
    return 0


def _open_ttfont(path: Path) -> TTFont:
    if path.suffix.lower() == ".ttc":
        return TTFont(path, fontNumber=_pick_ttc_index(path), lazy=True)
    return TTFont(path, lazy=True)


def _is_cjk_or_punct(cp: int) -> bool:
    return (
        0x4E00 <= cp <= 0x9FFF
        or 0x3400 <= cp <= 0x4DBF
        or 0x3000 <= cp <= 0x303F
        or 0xFF00 <= cp <= 0xFFEF
    )


def _collect_font_maps(
    font: TTFont,
    raw_md5_map: dict[str, str],
    contour_map: dict[str, str],
    bbox_buckets: dict[str, list[tuple[str, list[int]]]],
) -> None:
    for cp, raw_md5, contour_sha, bboxes in _extract_glyph_fingerprints(font):
        ch = chr(cp)
        if raw_md5 and raw_md5 not in raw_md5_map:
            raw_md5_map[raw_md5] = ch
        if contour_sha and contour_sha not in contour_map:
            contour_map[contour_sha] = ch
        if bboxes and _is_cjk_or_punct(cp):
            key = str(len(bboxes) // 4)
            bbox_buckets.setdefault(key, []).append((ch, bboxes))


def build_font_table(font_path: Path | list[Path], output_path: Path) -> dict:
    """Build a JSON glyph-fingerprint lookup table from one or more TTF/TTC/OTF fonts."""
    paths = [font_path] if isinstance(font_path, Path) else list(font_path)
    raw_md5_map: dict[str, str] = {}
    contour_map: dict[str, str] = {}
    bbox_buckets: dict[str, list[tuple[str, list[int]]]] = {}
    for path in paths:
        with _open_ttfont(path) as font:
            _collect_font_maps(font, raw_md5_map, contour_map, bbox_buckets)

    payload = {
        "version": 2,
        "source_font": ", ".join(p.name for p in paths),
        "raw_md5": raw_md5_map,
        "contour_sha256": contour_map,
        "contour_bboxes": bbox_buckets,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output_path.parent,
            prefix=".font-table-",
            delete=False,
        ) as f:
            tmp_path = Path(f.name)
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp_path, output_path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    return {
        "output_path": str(output_path),
        "raw_md5_entries": len(raw_md5_map),
        "contour_entries": len(contour_map),
        "bbox_entries": sum(len(v) for v in bbox_buckets.values()),
    }


def _normalize_char_value(val: object) -> str:
    if isinstance(val, int):
        return chr(val)
    if isinstance(val, str):
        return val
    return ""


def _merge_char_section(target: dict[str, str], section: object) -> None:
    if not isinstance(section, dict):
        return
    for k, v in section.items():
        ch = _normalize_char_value(v)
        if ch:
            target[str(k)] = ch


def _merge_bbox_section(
    target: dict[str, list[tuple[str, list[int]]]], section: object
) -> None:
    if not isinstance(section, dict):
        return
    for k, entries in section.items():
        if not isinstance(entries, list):
            continue
        bucket = target.setdefault(str(k), [])
        for entry in entries:
            if isinstance(entry, list | tuple) and len(entry) == 2:
                bucket.append((str(entry[0]), [int(x) for x in entry[1]]))


def _directed_bbox_err(src: list[int], dst: list[int]) -> int:
    n = len(src)
    total = 0
    for i in range(0, n, 4):
        b0, b1, b2, b3 = src[i], src[i + 1], src[i + 2], src[i + 3]
        best = abs(b0 - dst[0]) + abs(b1 - dst[1]) + abs(b2 - dst[2]) + abs(b3 - dst[3])
        for j in range(4, n, 4):
            d = abs(b0 - dst[j]) + abs(b1 - dst[j + 1]) + abs(b2 - dst[j + 2]) + abs(b3 - dst[j + 3])
            if d < best:
                best = d
        total += best
    return total


def _match_bbox_with_metric(
    bboxes: list[int], candidates: list[tuple[str, list[int]]], metric
) -> str:
    best_ch = ""
    best_err = _CONTOUR_BBOX_MAX_AVG_ERR * len(bboxes)
    for ch, ref_boxes in candidates:
        err = metric(bboxes, ref_boxes)
        if err < best_err:
            best_err = err
            best_ch = ch
    return best_ch


def _match_bbox(
    bboxes: list[int], candidates: list[tuple[str, list[int]]]
) -> str:
    if not bboxes or not candidates:
        return ""
    matched = _match_bbox_with_metric(
        bboxes,
        candidates,
        lambda a, b: sum(abs(x - y) for x, y in zip(a, b, strict=False)),
    )
    if matched:
        return matched
    return _match_bbox_with_metric(
        bboxes,
        candidates,
        lambda a, b: (_directed_bbox_err(a, b) + _directed_bbox_err(b, a)) / 2,
    )


def _rewrite_obf_text(
    text: str, char_map: dict[str, str], obf_charset: set[str]
) -> tuple[str, int, int, bool]:
    changed = False
    decoded = 0
    unmapped = 0
    out: list[str] = []
    for ch in text:
        if ch in char_map:
            out.append(char_map[ch])
            decoded += 1
            changed = True
        elif ch in obf_charset:
            out.append(ch)
            unmapped += 1
        else:
            out.append(ch)
    return "".join(out), decoded, unmapped, changed


class FontDecoder:
    """Offline decoder for Chaoxing font-cxsecret dynamic font obfuscation."""

    def __init__(
        self,
        table_path: Path | None = None,
        ref_font_path: Path | None = None,
    ):
        self.table_path = table_path
        self.ref_font_path = ref_font_path
        self._loaded = False
        self._raw_md5_map: dict[str, str] = {}
        self._contour_map: dict[str, str] = {}
        self._bbox_buckets: dict[str, list[tuple[str, list[int]]]] = {}

    def _load_table_file(self) -> None:
        if not (self.table_path and self.table_path.is_file()):
            return
        try:
            data = json.loads(self.table_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        if "raw_md5" in data or "contour_sha256" in data or "contour_bboxes" in data:
            _merge_char_section(self._raw_md5_map, data.get("raw_md5"))
            _merge_char_section(self._contour_map, data.get("contour_sha256"))
            _merge_bbox_section(self._bbox_buckets, data.get("contour_bboxes"))
        else:
            _merge_char_section(self._raw_md5_map, data)

    def _load_ref_font(self) -> None:
        if not (self.ref_font_path and self.ref_font_path.is_file()):
            return
        try:
            with _open_ttfont(self.ref_font_path) as font:
                _collect_font_maps(
                    font, self._raw_md5_map, self._contour_map, self._bbox_buckets
                )
        except Exception:
            pass

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        self._load_table_file()
        self._load_ref_font()

    def is_ready(self) -> bool:
        self._ensure_loaded()
        return bool(self._raw_md5_map or self._contour_map or self._bbox_buckets)

    def build_char_map(self, font_bytes: bytes) -> tuple[dict[str, str], set[str]]:
        """Return `(obf_char -> real_char map, set of all codepoint chars in font)`."""
        self._ensure_loaded()
        char_map: dict[str, str] = {}
        with TTFont(io.BytesIO(font_bytes), lazy=True) as font:
            cmap = font.getBestCmap() or {}
            obf_charset = {chr(int(cp)) for cp in cmap}
            for cp, raw_md5, contour_sha, bboxes in _extract_glyph_fingerprints(font):
                obf_ch = chr(cp)
                real_ch = (
                    self._raw_md5_map.get(raw_md5, "")
                    or self._contour_map.get(contour_sha, "")
                )
                if not real_ch and bboxes:
                    real_ch = _match_bbox(
                        bboxes, self._bbox_buckets.get(str(len(bboxes) // 4), [])
                    )
                if real_ch:
                    char_map[obf_ch] = real_ch
        return char_map, obf_charset

    def _safe_char_map(self, font_bytes: bytes) -> tuple[dict[str, str], set[str]] | None:
        try:
            return self.build_char_map(font_bytes)
        except Exception:
            return None

    def _decode_root(
        self,
        root: Tag,
        char_map: dict[str, str],
        obf_charset: set[str],
        seen_strings: set[int],
    ) -> tuple[int, int]:
        decoded = 0
        unmapped = 0
        for node in list(root.descendants):
            if not isinstance(node, NavigableString) or id(node) in seen_strings:
                continue
            seen_strings.add(id(node))
            if (node.parent and node.parent.name in ("script", "style")) or not str(node):
                continue
            new_text, d_cnt, u_cnt, changed = _rewrite_obf_text(
                str(node), char_map, obf_charset
            )
            decoded += d_cnt
            unmapped += u_cnt
            if changed:
                node.replace_with(NavigableString(new_text))
        return decoded, unmapped

    def decode_soup(self, soup: BeautifulSoup) -> dict:
        """Decode `.font-cxsecret` text nodes in-place inside BeautifulSoup."""
        font_bytes = extract_cxsecret_font_bytes(soup)
        if font_bytes is None:
            return {
                "font_obfuscated": False,
                "font_decoded": False,
                "decoded_chars": 0,
                "unmapped_chars": 0,
            }
        fail_res = {
            "font_obfuscated": True,
            "font_decoded": False,
            "decoded_chars": 0,
            "unmapped_chars": -1,
        }
        mapped = self._safe_char_map(font_bytes) if self.is_ready() else None
        if not mapped or not mapped[1]:
            return fail_res
        char_map, obf_charset = mapped
        decoded_chars = 0
        unmapped_chars = 0
        seen_strings: set[int] = set()
        for root in soup.select('.font-cxsecret, [style*="font-cxsecret"]'):
            d_cnt, u_cnt = self._decode_root(root, char_map, obf_charset, seen_strings)
            decoded_chars += d_cnt
            unmapped_chars += u_cnt
        font_decoded = unmapped_chars == 0 and (decoded_chars > 0 or bool(char_map))
        return {
            "font_obfuscated": True,
            "font_decoded": font_decoded,
            "decoded_chars": decoded_chars,
            "unmapped_chars": unmapped_chars,
        }
