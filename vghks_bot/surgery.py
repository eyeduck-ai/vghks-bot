"""Extract template fields, leaving absent or ambiguous values unfilled."""
from __future__ import annotations

import re
import unicodedata
from datetime import date, time

_OP_HEADER = re.compile(r"^[ \t]*(?:P[ \t]*:[ \t]*)?#[ \t]*OP(?=[ \t:]|$)", re.I)
_OP_DATE_LABEL = re.compile(r"[ \t]*(?:[-•][ \t]*)?(?:OP[ \t]+date|手術日期)[ \t]*:[ \t]*(.*)", re.I)
_OP_TIME_LABEL = re.compile(r"[ \t]*(?:[-•][ \t]*)?(?:OP[ \t]+time|手術時間)[ \t]*:", re.I)
_DATE = r"(?:[0-9]{3,4}[-/.][0-9]{1,2}[-/.][0-9]{1,2}|[0-9]{7,8})"
_TIMING = re.compile(rf"(?<![0-9])(?:{_DATE}|[0-9]{{1,2}}:[0-9]{{2}})(?![0-9])")
_OP_SLOT = re.compile(
    rf"(?P<day>{_DATE})(?:(?:[ \t]+(?:at[ \t]+)?|[ \t]*@[ \t]*)"
    r"(?P<hour>[0-9]{2}):?(?P<minute>[0-9]{2}))?$", re.I
)
_UNCONFIRMED = re.compile(
    r"[?{}]|取消|待定|未定|暫定|待確認|未確定|改期|延期|延後|暫緩|改至|改到|改為|改排|待排"
    r"|\b(?:cancel(?:l?ed|lation)?|reschedul\w*|postpon\w*|defer\w*|pending|tentative|TBD|TBA)\b",
    re.I,
)
_OTHER_CONTEXT = re.compile(
    r"\b(?:F/?U|follow[- ]?up|post[- ]?op|OPD|DOB|TEL|phone|arrival|admission|next visit)\b"
    r"|回診|報到|住院|電話|生日|術後|\b(?:IOL|Target|T)\s*[:=]?\s*$", re.I,
)


def is_op_header(header: str) -> bool:
    return bool(_OP_HEADER.match(unicodedata.normalize("NFKC", header)))


def _op_timing(text: str) -> tuple[str, str, str]:
    """Read a single explicit slot in an OP heading or a labelled continuation."""
    missing = ("", "", "")
    header, *lines = text.splitlines()
    # A separate time cannot be attached to the heading's date reliably.
    if _UNCONFIRMED.search(text) or any(_OP_TIME_LABEL.match(line) for line in lines):
        return missing
    header = re.split(r"[ \t]+(?:[-•][ \t]*)?TEL[ \t]*:", header, maxsplit=1, flags=re.I)[0]
    labels = [m[1] for line in lines if (m := _OP_DATE_LABEL.fullmatch(line))]
    if labels:
        if len(labels) != 1:
            return missing
        slot = _OP_SLOT.fullmatch(labels[0].strip(" \t.;,"))
        prefix = header
    else:
        slot = _OP_SLOT.search(header.rstrip(" \t.;,"))
        if not slot:
            return missing
        prefix = header[:slot.start()]
        if not prefix.endswith((" ", "\t", "@")) or _OTHER_CONTEXT.search(prefix):
            return missing
    if not slot or _TIMING.search(prefix) or re.search(r"(?<!\S)[0-9]{4}(?!\S)", prefix):
        return missing
    raw = slot["day"]
    if raw.isdigit():
        year, month, day = raw[:-4], raw[-4:-2], raw[-2:]
    else:
        year, month, day = re.split(r"[-/.]", raw)
        if len(set(re.findall(r"[-/.]", raw))) != 1:
            return missing
    try:
        scheduled = date(int(year) + (1911 if len(year) == 3 else 0), int(month), int(day))
        clock = time(int(slot["hour"]), int(slot["minute"])) if slot["hour"] else None
    except ValueError:
        return missing
    if scheduled.year < 1912:
        return missing
    return raw, scheduled.isoformat(), clock.isoformat(timespec="minutes") if clock else ""


def parse_surgery(excerpt: str) -> dict:
    text = unicodedata.normalize("NFKC", excerpt).replace("−", "-")
    header = text.splitlines()[0] if text else ""
    result = dict.fromkeys(("procedure", "laterality", "iol", "target", "scheduled_date", "date_iso", "tel"), "")
    op = _OP_HEADER.match(header)
    if op:
        # Keep phone extensions (#123) but never borrow a date or TEL from the next tag.
        tail = re.split(r"#[ \t]*[^\s0-9]|\n[ \t]*(?=\n|(?:[SOAP]|A\+P|Plan)[ \t]*:)",
                        text[op.end():].replace("\r\n", "\n"), maxsplit=1, flags=re.I)[0]
        text = text[:op.end()] + tail
        header = text.partition("\n")[0]
        result["scheduled_date"], result["date_iso"], result["scheduled_time"] = _op_timing(text)
    procedures = re.search(r"\b(LENSX\s*\+\s*CATA|VT\s*\+\s*MP|CATA|LMR|VT)\b", header, re.I)
    if procedures:
        result["procedure"] = re.sub(r"\s+", "", procedures.group()).upper()
    side = re.search(r"\b(OD|OS|OU)\b(?!\s*[/、?])", header, re.I)
    if side and not re.search(r"[/、]\s*$", header[:side.start()]):
        result["laterality"] = side.group().upper()
    target = re.search(r"\b(?:Target|T)\s*[:=]?\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))(?![\d.?])", header, re.I)
    if target:
        result["target"] = target.group(1)
    parenthesis = re.search(r"\(([^()]*)\)", header)
    if parenthesis:
        lens = re.split(r"\b(?:Target|T)\s*[:=?+-]?\s*(?=[\d.?+-]|$)", parenthesis.group(1), maxsplit=1, flags=re.I)[0].strip(" ,;/")
        lens = re.sub(r"^IOL\s*[:=]?\s*", "", lens, flags=re.I).strip()
        if lens and "?" not in lens and lens.lower() not in {"iol", "sharkskin+twin", "sharkskin + twin"}:
            if result["procedure"] in {"CATA", "LENSX+CATA"} or re.search(r"\bIOL\b", parenthesis.group(1), re.I):
                result["iol"] = lens
    if not result["iol"]:
        labelled = re.search(r"\bIOL\s*[:=]\s*([^\n()]+?)(?=\s+\b(?:T|Target|on|TEL)\b|$)", header, re.I)
        if labelled and "?" not in labelled.group(1):
            result["iol"] = labelled.group(1).strip()
    if _TIMING.search(result["iol"]) or re.fullmatch(r"[0-9]{4}", result["iol"]):
        result["iol"] = ""
    scheduled = None if op else re.search(r"\bon\s+([^\n()]+?)(?=\s+TEL\b|$)", header, re.I)
    if scheduled:
        raw = scheduled.group(1).strip(" .;,")
        if raw and "?" not in raw and "{" not in raw:
            result["scheduled_date"] = raw
            parts = re.fullmatch(r"(\d{3,4})[-/.](\d{1,2})[-/.](\d{1,2})", raw)
            compact = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", raw)
            if parts or compact:
                year, month, day = map(int, (parts or compact).groups())
                if year < 1911:
                    year += 1911
                try:
                    result["date_iso"] = date(year, month, day).isoformat()
                except ValueError:
                    pass
    phone = re.search(r"(?im)(?:^\s*[-•]?\s*|\s+)TEL\s*[:：][ \t]*([^\n]*)", text)
    if phone:
        raw = phone.group(1).strip()
        if raw and "?" not in raw:
            result["tel"] = raw
    return result
