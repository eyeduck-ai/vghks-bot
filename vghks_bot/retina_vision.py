"""Local, conservative readers for labelled ophthalmic image exports.

Only printed OD/OS glyphs and explicit table cells are interpreted. No
laterality inference from anatomy, file ordering, or neighbouring images.
Scores describe glyph similarity or uncalibrated OCR confidence.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from io import BytesIO
from itertools import groupby
from math import sqrt
from numbers import Real
from threading import Lock
from typing import Protocol

EYE_VERSION = "printed-1"
CST_VERSION = "fovea-2"


class LocalReader(Protocol):
    """Read four cropped PIL images, returning text/score pairs in input order."""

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


def _metric(eye, readings):
    if len(readings) != 4 or not all(.95 <= float(score) <= 1 for _, score in readings):
        return None
    label, unit, value, centre = [
        re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).casefold() for s, _ in readings]
    if label != "fovea" or unit not in ("thick(μm)", "thick(um)"):
        return None
    if not re.fullmatch(r"[1-9][0-9]{2}", value) or value != centre:
        return None
    return {"name": "CST", "value": int(value), "unit": "µm", "eye": eye,
            "evidence": "Fovea 列的 Thick (µm) 與中心格相符，待核對",
            "score": round(min(float(score) for _, score in readings), 4)}


def _measure(image, eye, reader):
    from PIL.ImageStat import Stat

    if eye not in ("OD", "OS") or image.size not in _TABLES:
        return [], "not_applicable"
    crops = tuple(image.crop(box) for box in _TABLES[image.size])
    # Many pages are scans without the table at this location.
    header = Stat(crops[0].convert("L"))
    if header.mean[0] < 150 or header.extrema[0][0] > 120:
        return [], "not_applicable"
    try:
        metric = _metric(eye, reader(crops))
    except Exception:
        # Optional native OCR providers can fail during import, model loading,
        # or inference. Never expose their raw errors or discard the eye.
        return [], "unavailable"
    if not metric:
        return [], "unconfirmed"
    left, top, right, bottom = _TABLES[image.size][2]
    metric["bbox"] = {"x0": left / image.width, "y0": top / image.height,
                      "x1": right / image.width, "y1": bottom / image.height}
    return [metric], "ok"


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
