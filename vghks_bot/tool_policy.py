"""Single catalog for focus, ownership and interleaving. Unknown jobs stay exclusive."""
from __future__ import annotations

from dataclasses import dataclass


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
