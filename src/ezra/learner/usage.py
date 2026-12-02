"""Which models use your tokens and money: a report from the Gateway's per-call log.

Every model call Ezra makes is one row in model_invocations, so this is exact for Ezra's own
calls. It can't see your claude.ai or Claude Code usage (those aren't readable from here).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ezra.contracts import utcnow
from ezra.store import Store, _ts

FAMILIES = ("opus", "sonnet", "haiku")


def family(model_id: str) -> str:
    m = model_id.lower()
    return next((f.capitalize() for f in FAMILIES if f in m), model_id)


@dataclass
class UsageRow:
    name: str
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return (self.input_tokens + self.output_tokens + self.cache_read_tokens
                + self.cache_write_tokens)


@dataclass
class UsageReport:
    since: datetime
    by_family: list[UsageRow] = field(default_factory=list)
    by_operation: list[UsageRow] = field(default_factory=list)

    @property
    def total(self) -> UsageRow:
        t = UsageRow("total")
        for r in self.by_family:
            t.calls += r.calls
            t.input_tokens += r.input_tokens
            t.output_tokens += r.output_tokens
            t.cache_read_tokens += r.cache_read_tokens
            t.cache_write_tokens += r.cache_write_tokens
            t.cost_usd += r.cost_usd
        return t

    def share(self, row: UsageRow) -> float:
        total = self.total.total_tokens
        return row.total_tokens / total if total else 0.0


def usage_report(store: Store, days: int = 7, now: datetime | None = None) -> UsageReport:
    since = (now or utcnow()) - timedelta(days=days)
    with store._lock:
        rows = store.conn.execute(
            "SELECT model_id, operation_id, input_tokens, output_tokens, cache_read_tokens, "
            "cache_creation_tokens, COALESCE(actual_cost_usd, estimated_cost_usd, 0) AS cost "
            "FROM model_invocations WHERE created_at >= ?", (_ts(since),)).fetchall()
    fam: dict[str, UsageRow] = {}
    ops: dict[str, UsageRow] = {}
    for r in rows:
        for key, bucket in ((family(r["model_id"]), fam), (r["operation_id"], ops)):
            row = bucket.setdefault(key, UsageRow(key))
            row.calls += 1
            row.input_tokens += r["input_tokens"]
            row.output_tokens += r["output_tokens"]
            row.cache_read_tokens += r["cache_read_tokens"]
            row.cache_write_tokens += r["cache_creation_tokens"]
            row.cost_usd += float(r["cost"] or 0)
    order = lambda d: sorted(d.values(), key=lambda x: x.total_tokens, reverse=True)  # noqa: E731
    return UsageReport(since, order(fam), order(ops))
