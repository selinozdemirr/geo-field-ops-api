from pydantic import BaseModel, Field


class OperationsStats(BaseModel):
    """Counts over the work orders the caller may see (the same scope as GET /work-orders)."""

    open: int = Field(description="Work orders in OPEN, ASSIGNED or IN_PROGRESS")
    sla_at_risk: int = Field(description="Open work orders that are CRITICAL, past their SLA, or due within 4 hours")
    sla_breached: int = Field(description="Open work orders past their SLA deadline")
    resolved: int = Field(description="Work orders in RESOLVED or VERIFIED")
    resolved_on_time: int = Field(description="Resolved work orders whose resolved_at is not after the SLA deadline")
    sla_compliance_pct: float | None = Field(
        description="resolved_on_time / (resolved + sla_breached) * 100, to one decimal; "
        "null while there is nothing to measure. Open breaches count against compliance."
    )
