"""Local, conservative readers for labelled ophthalmic image exports.

Only printed OD/OS glyphs and explicit table cells are interpreted. No
laterality inference from anatomy, file ordering, or neighbouring images.
Scores describe glyph similarity or uncalibrated OCR confidence.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from itertools import groupby
from math import sqrt
from numbers import Real
from threading import Lock
from typing import Protocol

EYE_VERSION = "printed-1"
CST_VERSION = "macula-3"


class LocalReader(Protocol):
    """Read only the cropped labels and values, in input order."""

    def __call__(self, crops: tuple) -> list[tuple[str, float]]: ...


class FeatureModel(Protocol):
    """Trusted offline model. Return an empty list for unsupported images.

    Each prediction has a name (IRF or SRF) and a numeric score in [0, 1].
    Implementations receive the original bytes, which may contain identifying
    text. They must run locally, without uploading or logging the input.
    """

    model: str
    version: str

    def __call__(self, data: bytes, mime: str, eye: str) -> list[dict]: ...


# Fixed device layouts. Each box contains only the two letters after the
# laterality legend. Some exports shift their headers on angiography pages.
_EYE_BOXES = {
    (1596, 990): ((1540, 5, 1588, 36), (1538, 30, 1586, 57)),
    (2104, 1628): ((2035, 148, 2096, 191), (2030, 177, 2093, 214)),
    (2704, 1628): ((2572, 15, 2652, 57), (2564, 50, 2652, 90)),
    (768, 868): ((84, 810, 120, 825),),
    (1536, 868): ((84, 810, 120, 825),),
    (3348, 2348): ((6, 1940, 157, 2066),),
}
_BOTH_BOXES = ((124, 180, 191, 225), (100, 790, 164, 835))
# Fovea row name, thickness column (µm), their intersection, central map cell.
_TABLES = {
    (1596, 990): ((1264, 80, 1314, 100), (1375, 59, 1457, 80),
                  (1377, 80, 1415, 100), (1355, 708, 1395, 734)),
    (2104, 1628): ((1668, 250, 1738, 279), (1818, 220, 1923, 249),
                   (1818, 249, 1869, 279), (1791, 1119, 1841, 1153)),
    (2704, 1628): ((2115, 132, 2204, 166), (2305, 97, 2440, 129),
                   (2308, 132, 2368, 165), (2268, 1163, 2335, 1205)),
}


@dataclass(frozen=True)
class _Macula:
    # Table rows follow the device's printed order, independent of the eye.
    rows: tuple
    column: int
    cell: tuple
    label: tuple
    rings: tuple
    centre: tuple
    step: tuple


_MACULA = {
    (1596, 990): _Macula((170, 190, 210, 230, 310, 330, 350, 370), 1396, (38, 20), (1271, 1343),
                         ((1254, 101, 1354, 120), (1254, 241, 1354, 260)), (1375, 720), (50, 50)),
    (2104, 1628): _Macula((376, 403, 430, 458, 569, 596, 621, 648), 1844, (51, 27), (1675, 1774),
                          ((1654, 278, 1781, 305), (1654, 472, 1781, 500)), (1816, 1136), (66, 69)),
    (2704, 1628): _Macula((280, 313, 347, 379, 511, 543, 577, 605), 2338, (60, 33), (2128, 2243),
                          ((2096, 166, 2274, 198), (2096, 396, 2274, 429)), (2302, 1184), (82, 83)),
}
_RINGS = ("Para", "Peri")
_DIRECTIONS = ("Temporal", "Superior", "Nasal", "Inferior")
SECTORS = tuple(ring + side for ring in _RINGS for side in _DIRECTIONS)

# Hand-drawn 5x5 stroke-density prototypes for O, D, and S. The first
# character must look like O and the second must have a clear winner.
_LETTERS = (
    "14641" "60006" "70007" "60006" "14641",
    "84461" "80006" "80007" "80006" "84461",
    "16562" "62003" "03662" "30007" "26563",
)


def _similarity(letter, shape):
    from PIL.Image import Resampling

    values = letter.resize((5, 5), Resampling.BOX).tobytes()
    target = tuple(map(int, shape))
    dot = sum(x * y for x, y in zip(values, target, strict=True))
    norm = sqrt(sum(x*x for x in values) * sum(y*y for y in target))
    return dot / norm if norm else 0


def _read_label(image, box):
    white = image.height in (868, 2348)
    tile = image.crop(box).convert("L").point(
        [255 * int(v > 115 if white else v < 125) for v in range(256)])
    letters = []
    for occupied, run in groupby(enumerate(tile.getprojection()[0]), key=lambda p: p[1]):
        if not occupied:
            continue
        xs = [x for x, _ in run]
        if len(xs) <= 3:
            continue
        glyph = tile.crop((xs[0], 0, xs[-1]+1, tile.height))
        glyph = glyph.crop(glyph.getbbox())
        if glyph.height > tile.height * .51 and .55 < glyph.width / glyph.height < 1.2:
            letters.append(glyph)
    if len(letters) != 2:
        return "", 0
    o = _similarity(letters[0], _LETTERS[0])
    d, s = (_similarity(letters[1], template) for template in _LETTERS[1:])
    score = min(o, max(d, s))
    if score < .94 or abs(d - s) < .18:
        return "", 0
    return ("OD" if d > s else "OS"), round(score, 4)


def _laterality(image):
    labels = [_read_label(image, box) for box in _EYE_BOXES[image.size]]
    present = [(eye, score) for eye, score in labels if eye]
    if len(present) == 1:
        return present[0]
    if not present and image.size == (2104, 1628):
        right, left = (_read_label(image, box) for box in _BOTH_BOXES)
        if right[0] == "OD" and left[0] == "OS":
            return "OU", min(right[1], left[1])
    return "", 0


_OCR_LOCK = Lock()


def supports_cst() -> bool:
    """Build capability only. A failed local model still reports unavailable."""
    from .biometry import biometry_variant

    return biometry_variant() in ("full", "source")


@lru_cache(maxsize=1)
def _engine():
    from biometry_parser.providers.local import RapidOCRProvider

    from .biometry import OCR_MODEL_NAME, _bundled_model_cache, biometry_variant

    variant = biometry_variant()
    options = {"threads": 2, "rec_batch_num": 4}
    if variant == "full":
        options["cache_dir"] = str(_bundled_model_cache(variant))
    elif variant == "source":
        # Use the very same pinned wheel files as tools/build_exe.py. The
        # provider verifies both hashes before constructing a local engine.
        from importlib.resources import files

        from biometry_parser.model_store import load_manifest

        directory = files("rapidocr").joinpath("models")
        for role, artifact in load_manifest()["models"][OCR_MODEL_NAME]["artifacts"].items():
            options[role + "_model_path"] = str(directory.joinpath(artifact["filename"]))
            options[role + "_sha256"] = artifact["sha256"]
    else:
        raise RuntimeError("Local OCR models are not bundled")
    return RapidOCRProvider({"model": OCR_MODEL_NAME, "options": options}).engine


def _local_read(crops):
    import numpy as np

    with _OCR_LOCK:
        result = _engine().recognize_txt(
            [np.asarray(tile.convert("RGB"))[:, :, ::-1].copy() for tile in crops])
    return list(zip(result.txts, result.scores, strict=True))


def _read_boxes(image, boxes, reader):
    readings = reader(tuple(image.crop(box) for box in boxes))
    if len(readings) != len(boxes):
        raise ValueError("辨識欄數不符")
    return [(re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).casefold(), float(score))
            for s, score in readings]


def _candidate(image, eye, name, value, score, box):
    left, top, right, bottom = box
    return {"name": name, "value": int(value), "unit": "µm", "eye": eye, "score": round(score, 4),
            "evidence": ("Fovea 列的 Thick (µm) 與中心格相符，待核對" if name == "CST" else
                         "分區厚度與圓圖相符，待核對"),
            "bbox": {"x0": left / image.width, "y0": top / image.height,
                     "x1": right / image.width, "y1": bottom / image.height}}


def _box(x, y, w, h):
    return (round(x - w / 2), round(y - h / 2), round(x + w / 2), round(y + h / 2))


def _sector_boxes(layout, eye):
    x, y = layout.centre
    dx, dy = layout.step
    # Nasal is on the right for OD and on the left for OS. The lateral
    # numbers are staggered slightly above/below the horizontal grid line.
    nasal = 1 if eye == "OD" else -1
    for i, row in enumerate(layout.rows):
        distance = 1 + i // 4
        horiz, vert = dx * distance, dy * distance
        offset = round(horiz * .085) * (-1 if distance == 1 else 1)
        xoff, yoff = ((-nasal * horiz, nasal * offset), (0, -vert),
                      (nasal * horiz, -nasal * offset), (0, vert))[i % 4]
        label = (layout.label[0], row - layout.cell[1] // 2, layout.label[1], row + layout.cell[1] // 2)
        table = _box(layout.column, row, *layout.cell)
        grid = _box(x + xoff, y + yoff, round(dx * .76), round(dy * .49))
        yield label, table, grid


def _paired(image, boxes, reader, *, label=False):
    # Two margins must read the same string. At least one high-confidence
    # reading per location is required, including the independent map cell.
    dx, dy = (1, 1) if label else (2, 0)
    alternate = tuple((x0 - dx, y0 + dy, x1 + dx, y1 - dy) for x0, y0, x1, y1 in boxes)
    values = _read_boxes(image, boxes + alternate, reader)
    for (a, s), (b, t) in zip(values[:len(boxes)], values[len(boxes):], strict=True):
        yield (a, max(s, t)) if a == b and 0 <= s <= 1 and 0 <= t <= 1 and max(s, t) >= .95 else ("", 0)


def _sectors(image, eye, reader, header_score):
    layout = _MACULA[image.size]
    if not any(_has_print(image.crop(box)) for box in layout.rings):
        return []
    rings = _read_boxes(image, layout.rings, reader)
    labels, table, grid = zip(*_sector_boxes(layout, eye), strict=True)
    directions = list(_paired(image, labels, reader, label=True))
    values = list(_paired(image, table + grid, reader))
    metrics = []
    for i, name in enumerate(SECTORS):
        ring, score = rings[i // 4]
        direction, quality = directions[i]
        if ring != _RINGS[i // 4].lower() + "fovea" or not .95 <= score <= 1:
            continue
        if direction != ("tempo", "superior", "nasal", "inferior")[i % 4]:
            continue
        (text, a), (other, b) = values[i], values[i + len(SECTORS)]
        if text == other and re.fullmatch(r"[1-9][0-9]{2}", text):
            metrics.append(_candidate(image, eye, name, text, min(header_score, score, quality, a, b), table[i]))
    return metrics


def _has_print(crop):
    from PIL.ImageStat import Stat

    stat = Stat(crop.convert("L"))
    return stat.mean[0] >= 150 and stat.extrema[0][0] <= 120


def _measure(image, eye, reader):
    if eye not in ("OD", "OS") or image.size not in _TABLES:
        return [], "not_applicable"
    boxes = _TABLES[image.size]
    # Many pages are scans without the table at this location.
    if not _has_print(image.crop(boxes[0])):
        return [], "not_applicable"
    metrics = []
    try:
        (label, lscore), (unit, uscore), (value, vscore), (centre, cscore) = _read_boxes(image, boxes, reader)
        if (label != "fovea" or unit not in ("thick(μm)", "thick(um)") or
                not (.95 <= lscore <= 1 and .95 <= uscore <= 1)):
            return [], "unconfirmed"
        header = min(lscore, uscore)
        if (value == centre and re.fullmatch(r"[1-9][0-9]{2}", value)
                and .95 <= vscore <= 1 and .95 <= cscore <= 1):
            metrics.append(_candidate(image, eye, "CST", value, min(header, vscore, cscore), boxes[2]))
        metrics.extend(_sectors(image, eye, reader, header))
    except Exception:
        # Optional native OCR providers can fail during import, model loading,
        # or inference. Never expose their raw errors or discard the eye.
        return metrics, "unavailable"
    return metrics, "ok" if metrics else "unconfirmed"


def _read_image(data, mime, ocr, reader):
    """Read one image in memory. Unknown layouts are intentionally left unassigned."""
    result = {"eye": "", "evidence": "", "score": 0, "method": "", "metrics": [],
              "status": "unsupported", "metrics_status": "not_applicable" if ocr else "not_requested"}
    formats = {"image/jpeg": "JPEG", "image/jpg": "JPEG", "image/png": "PNG"}
    if mime not in formats:
        return result
    try:
        from PIL import Image
    except (ImportError, OSError):
        return dict(result, status="unavailable")
    try:
        with Image.open(BytesIO(data), formats=[formats[mime]]) as image:
            if image.size not in _EYE_BOXES:
                return dict(result, status="unknown", evidence="未辨識此影像版型")
            eye, score = _laterality(image)
            if not eye:
                return dict(result, status="unknown", evidence="眼別標記不明，待核對")
            result.update(eye=eye, status="ok", score=score, method="printed_label",
                          evidence="分區標示 OD 與 OS" if eye == "OU" else "影像標記 " + eye)
            if ocr:
                result["metrics"], result["metrics_status"] = _measure(image, eye, reader or _local_read)
            return result
    except (OSError, ValueError, Image.DecompressionBombError):
        return dict(result, status="invalid")


def _features(model: FeatureModel, data: bytes, mime: str, eye: str) -> list[dict]:
    if not all(isinstance(v, str) and 0 < len(v.strip()) <= 100 for v in (model.model, model.version)):
        raise ValueError("Invalid local model identity")
    output = []
    seen = set()
    for prediction in model(data, mime, eye):
        name, score = prediction["name"], prediction["score"]
        if (name not in ("IRF", "SRF") or name in seen or prediction.get("eye", eye) != eye
                or isinstance(score, bool) or not isinstance(score, Real)
                or not 0 <= score <= 1):
            raise ValueError("Invalid feature score")
        seen.add(name)
        output.append({"name": name, "score": float(score), "model": model.model,
                       "version": model.version, "eye": eye})
    return output


def analyze(data: bytes, mime: str, *, ocr=False, reader: LocalReader | None = None,
            feature_model: FeatureModel | None = None, prior: dict | None = None) -> dict:
    """Return proposals only. Missing scores do not imply absent findings."""
    if prior is None:
        result = _read_image(data, mime, ocr and supports_cst(), reader)
    else:
        result = dict(prior)
        if ocr and supports_cst():
            result.update(metrics=[], metrics_status="not_applicable")
            if result["status"] == "ok":
                try:
                    from PIL import Image
                    with Image.open(BytesIO(data)) as image:
                        result["metrics"], result["metrics_status"] = _measure(image, result["eye"], reader or _local_read)
                except (ImportError, OSError, ValueError):
                    result["metrics_status"] = "unavailable"
    result.update(features=[], features_status="not_configured")
    if feature_model is not None:
        result["features_status"] = "not_applicable"
        if result["status"] in {"ok", "unknown"}:
            try:
                result["features"] = _features(feature_model, data, mime, result["eye"])
            except Exception:
                # Reject the batch atomically. Never include exception text or
                # arbitrary model payloads in a patient report.
                result["features_status"] = "unavailable"
            else:
                if result["features"]:
                    result["features_status"] = "ok"
    return result
