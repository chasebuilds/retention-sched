"""Plain data classes shared by the loaders, engine and reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .expr import Rule

DISPOSITIONS = ("destroy", "transfer", "review")


@dataclass(frozen=True)
class Issue:
    level: str  # error | warning | info
    code: str
    subject: str
    message: str

    def as_row(self) -> dict[str, str]:
        return {"level": self.level, "code": self.code, "subject": self.subject, "message": self.message}


@dataclass
class Series:
    series_id: str
    title: str
    retention_text: str
    rule: Rule | None
    rule_error: str | None
    trigger_events: tuple[str, ...]
    disposition: str
    citation: str
    cutoff: str | None = None


@dataclass
class Schedule:
    name: str
    series: dict[str, Series]
    events: tuple[str, ...] | None  # declared event types; None = take them from the series
    cutoff: str = "exact"
    fiscal_year_end: tuple[int, int] = (12, 31)
    day_overflow: str = "clamp"
    issues: list[Issue] = field(default_factory=list)

    def known_events(self) -> set[str]:
        if self.events is not None:
            return set(self.events)
        return {e for s in self.series.values() for e in s.trigger_events}

    def cutoff_for(self, series: Series | None) -> str:
        return (series.cutoff if series and series.cutoff else None) or self.cutoff


@dataclass
class Record:
    record_id: str
    series_ids: tuple[str, ...]
    system: str
    owner: str
    created: date | None
    events: dict[str, date]


@dataclass
class Hold:
    hold_id: str
    title: str
    series: tuple[str, ...]
    record_ids: frozenset[str]
    custodians: frozenset[str]
    date_from: date | None
    date_to: date | None
    start: date | None
    release: date | None

    @property
    def scoped(self) -> bool:
        return bool(self.series or self.custodians or self.date_from or self.date_to)


@dataclass
class RetentionException:
    exception_id: str
    record_id: str
    override_text: str
    override: Rule | None
    retain_until: date | None
    reason: str
