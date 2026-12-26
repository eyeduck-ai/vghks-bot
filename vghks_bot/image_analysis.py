"""Local image processors. Versioned results are distinct from human annotations."""
from __future__ import annotations

import json
from dataclasses import dataclass

from .analysis_store import digest
from .performance import measure
from .settings import timestamp


@dataclass(frozen=True)
class Processor:
    name: str
    version: str

    def identity(self, sha, *scope):
        if not all(isinstance(s, str) and 0 < len(s.strip()) <= 100 for s in (self.name, self.version)):
            raise ValueError("辨識器名稱或版本不正確。")
        return digest([self.name, self.version, sha, *scope])


def biometry_key(sha, pages, category, version="2"):
    from .biometry import biometry_variant

    return Processor("biometry", version + "-" + biometry_variant()).identity(sha, pages, category)


def same_biometry_capture(previous, current, category):
    """Only the v1 → v2 location upgrade can carry edits across processor keys."""
    if previous.get("processor_key") == current["processor_key"]:
        return True
    scope = current["digest"], current["pages"], category
    return (previous.get("processor_key") == biometry_key(*scope, version="1")
            and current["processor_key"] == biometry_key(*scope, version="2")
            and previous.get("data") == current["data"])


class ImageAnalysis:
    """Injected at the workspace boundary. Only validated local bytes reach a processor."""

    def __init__(self, meter=None):
        self.meter = meter

    def hit(self, tool):
        if self.meter:
            self.meter.count("inference_hits", tool=tool)

    def biometry(self, path, sha, pages, category, saved):
        from . import biometry

        signature = biometry_key(sha, pages, category)
        if saved and saved.get("processor_key") == signature:
            self.hit("cataract")
            return (saved["data"], saved.get("review", {})), signature
        with measure(self.meter, "biometry"):
            return biometry.extract_for_review(path, pages, category), signature

    def retina(self, load, image, prior, *, ocr, model):
        from . import retina_vision as vision

        sha = image["asset"]
        oct_page = image["exam"] == "Microsonography"
        model = model if oct_page else None
        eye_key = Processor("laterality", vision.EYE_VERSION).identity(sha, image["mime"])
        cst_key = Processor("cst", vision.CST_VERSION).identity(sha, eye_key)
        feature_key = Processor(model.model, model.version).identity(sha, eye_key) if model else None
        keys = prior.get("processors", {})
        eye_changed = keys.get("laterality") != eye_key
        need_ocr = ocr and (eye_changed or keys.get("cst") != cst_key)
        need_features = model is not None and (eye_changed or keys.get("features") != feature_key)
        if not (eye_changed or need_ocr or need_features):
            self.hit("retina")
            return None
        content, mime = load()
        options = {"ocr": need_ocr}
        if not eye_changed:
            options["prior"] = prior
        if need_features:
            options["feature_model"] = model
        with measure(self.meter, "retina_features" if need_features and not need_ocr else "retina_ocr"):
            result = vision.analyze(content, mime, **options)
        if result["status"] == "unavailable":
            return result
        # A failed candidate does not displace a previous verified reading.
        updated = {"laterality": eye_key}
        read = need_ocr and result.get("metrics_status") != "unavailable"
        if read:
            updated["cst"] = cst_key
        elif prior.get("eye") == result.get("eye"):
            for field in ("metrics", "metrics_status"):
                if field in prior:
                    result[field] = prior[field]
            if "cst" in keys:
                updated["cst"] = keys["cst"]
        if need_features and result.get("features_status") != "unavailable":
            updated["features"] = feature_key
        elif not eye_changed and "features" in keys and not need_features:
            updated["features"] = keys["features"]
            result.update(features=prior.get("features", []), features_status=prior.get("features_status"))
        result.update(processors=updated, recipe=2, ocr="cst" in updated, analyzed_at=timestamp(),
                      model_key=[model.model, model.version] if model else prior.get("model_key"),
                      versions={"laterality": vision.EYE_VERSION,
                                "cst": vision.CST_VERSION if read else prior.get("versions", {}).get("cst")})
        result["retry_ocr"] = need_ocr and not read
        return result

    def analyze_chart(self, library, mrn, *, ocr, progress, cancel, feature_model):
        from .retina_case import all_images
        from .retina_download.archive import encoded

        data = library.read(mrn, lazy_evidence=True)
        images = {}
        for image in all_images(data):
            if image["mime"].startswith("image/"):
                if image["asset"] not in images or image["exam"] == "Microsonography":
                    images[image["asset"]] = image
        if not images:
            return 0
        with library.db() as db:
            prior = {sha: json.loads(value) for sha, value in db.execute(
                "SELECT sha,prediction FROM blobs WHERE mrn=? AND prediction IS NOT NULL", (mrn,))}
        unavailable = 0
        for index, (sha, image) in enumerate(images.items(), 1):
            if cancel.is_set():
                break
            progress(index, len(images))
            result = self.retina(lambda sha=sha: library.blob(mrn, sha), image, prior.get(sha, {}),
                                 ocr=ocr and data["supports_cst"], model=feature_model)
            if result is None:
                continue
            if (result["status"] == "unavailable" or result.get("retry_ocr")
                    or result.get("features_status") == "unavailable"):
                unavailable += 1
            if result["status"] == "unavailable" or cancel.is_set():
                continue
            with library.db(write=True) as db:
                db.execute("UPDATE blobs SET prediction=? WHERE mrn=? AND sha=?", (encoded(result), mrn, sha))
        return unavailable
