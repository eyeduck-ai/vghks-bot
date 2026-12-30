"""Single catalog for focus, ownership and interleaving. Unknown jobs stay exclusive."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .settings import TAIPEI, timestamp

# Earlier eye-only coverage did not include the patient's full order history.
ORDER_SCOPE = "patient_history"


def covers_period(marker, period):
    """An empty bound on an explicit history request means no limit."""
    return (marker.get("order_scope") == ORDER_SCOPE and marker["requested_start"] <= period["start"]
            and (marker["requested_end"] or period["end"]) >= period["end"])


def checked_today(saved, *, now=None):
    """Daily batch admission, independent of the freshness of individual SDK reads."""
    def local(value):
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, TAIPEI)
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(TAIPEI)

    try:
        checked = local(saved)
        current = local(timestamp() if now is None else now)
        return checked.date() == current.date() and checked <= current
    except (ValueError, TypeError, OverflowError, OSError):
        return False


@dataclass(frozen=True)
class Tool:
    name: str
    # Interactive jobs receive focus but never bypass write barriers on that basis.
    jobs: tuple[str, ...] = ()
    family: str = ""
    concurrent_reads: tuple[str, ...] = ()


CATALOG = (
    Tool("patients", ("resolve",), "charts", ("list", "fetch", "scan")),
    Tool("review", ("history", "numeric", "registrations", "profile"), "charts", ("review",)),
    Tool("eyeExport", (), "charts", ("eye_export", "eye_resolve")),
    Tool("cataract", ("cataract", "cataract_biometry"), "charts", ("analysis",)),
    Tool("glaucoma", (), "charts", ("glaucoma",)),
    Tool("retina", ("retina",)),
    Tool("sheetSync", ("sheet_sync",)),
    Tool("surgery", (), "surgery", ("surgery_schedule",)),
    Tool("approvals", ("approval_case", "approval_search", "approval_options"),
         "approvals", ("approval_refresh", "approval_sync")),
    Tool("earnings", ("earnings_options",), "earnings", ("earnings_capture",)),
    Tool("library"), Tool("tags"), Tool("tasks"), Tool("operatingRoom"), Tool("sheetManagement"),
)
TOOLS = {tool.name: set(tool.jobs + tool.concurrent_reads) for tool in CATALOG}
OWNER = {job: name for name, jobs in TOOLS.items() for job in jobs}
FAMILIES = {job: tool.family for tool in CATALOG for job in tool.concurrent_reads}
IDLE_JOBS = frozenset({"retina_review_idle", "clinical_repair"})

if (len(TOOLS) != len(CATALOG) or len(OWNER) != sum(len(t.jobs + t.concurrent_reads) for t in CATALOG)
        or not all(FAMILIES.values()) or IDLE_JOBS.intersection(OWNER)):
    raise ValueError("Each tool and job must have one owner. Independent reads require a family.")


@dataclass(frozen=True)
class CachePolicy:
    # These are admission windows, never evidence of completeness or patient identity.
    today_seconds: int = 60
    visit_list_seconds: int = 300
    profile_seconds: int = 300
    approval_search_seconds: int = 60
    order_history_days: int = 7
    foreground_join_seconds: float = .2
    background_join_seconds: float = 1.5


CACHE = CachePolicy()
