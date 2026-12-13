"""Run python -m tools.retina_vision_probe ARCHIVE.zip [--ocr] for aggregate coverage."""
import argparse
import json
from collections import Counter, defaultdict
from zipfile import ZipFile

from vghks_bot.retina_download.archive import verify_zip
from vghks_bot.retina_vision import analyze


def _group(name):
    # Never print arbitrary order names or other strings provided by an archive.
    for label in ("Microsonography", "Fundus", "FAG"):
        if name.casefold().startswith(label.casefold()):
            return label
    return "Other"


def coverage(path, *, ocr=False):
    manifest = verify_zip(path)
    totals = defaultdict(Counter)
    seen = set()
    with ZipFile(path) as archive:
        for summary in manifest["patients"]:
            data = json.loads(archive.read(summary["path"]))
            for order in data.get("orders", ()):
                for asset in order.get("attachments", ()):
                    mime, key = asset.get("media_type", ""), asset.get("path")
                    if not key or key in seen or not mime.startswith("image/"):
                        continue
                    seen.add(key)
                    prediction = analyze(archive.read(key), mime, ocr=ocr)
                    for label in ("Total", _group(order["name"])):
                        counts = totals[label]
                        counts["images"] += 1
                        counts[prediction["eye"] or prediction["status"]] += 1
                        if ocr:
                            counts["metrics_" + prediction["metrics_status"]] += 1
    return dict(totals)


def main():
    parser = argparse.ArgumentParser(description="Summarize label coverage without exporting records.")
    parser.add_argument("archive")
    parser.add_argument("--ocr", action="store_true", help="Check the local thickness reader too.")
    args = parser.parse_args()
    try:
        counts = coverage(args.archive, ocr=args.ocr)
    except Exception:
        parser.exit(1, "Unable to verify or read this retina archive.\n")
    print(json.dumps(counts, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
