"""Core dataclasses for isro-radar."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


DECISION_SEND = "send"
DECISION_FLAG = "flag_for_review"
DECISION_OPTIONAL = "optional"
DECISION_SKIP = "skip"

PHASE_UPCOMING = "upcoming"
PHASE_OPEN = "open"
PHASE_CLOSED = "closed"
PHASE_CANCELLED = "cancelled"
PHASE_STAGE_UPDATE = "stage_update"
PHASE_UNKNOWN = "unknown"

SOURCE_OK = "ok"
SOURCE_DEGRADED = "degraded"
SOURCE_ERROR = "error"
SOURCE_UNVERIFIED = "unverified"
SOURCE_EMPTY = "empty"


@dataclass
class SourceHealth:
    source_id: str
    url: str
    status: str  # ok | degraded | error | unverified | empty
    checked_at_utc: str
    item_count: int = 0
    error: str | None = None
    last_success_utc: str | None = None
    consecutive_failures: int = 0
    first_failure_utc: str | None = None
    robots_note: str | None = None
    preserved_previous: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SourceHealth:
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class PostRecord:
    """Normalized recruitment entry representing a single post code (or ad-level notice)."""

    canonical_id: str
    issuing_body: str
    centre_display: str
    ad_number_raw: str | None = None
    ad_number_norm: str | None = None
    post_code_raw: str | None = None
    post_code_norm: str | None = None
    title: str = ""
    role_summary: str | None = None
    discipline: str | None = None
    category: str = "regular"  # regular | apprenticeship | diploma_technical_assistant | research | stage_update
    notice_type: str = "announcement"  # announcement | corrigendum | extension | cancellation | exam | admit_card | interview | result | answer_key | shortlist | syllabus
    opening_date: str | None = None  # YYYY-MM-DD (IST calendar date)
    closing_date: str | None = None  # YYYY-MM-DD (IST calendar date)
    ad_date: str | None = None  # YYYY-MM-DD
    vacancies: int | None = None
    source_status_label: str | None = None  # raw badge from site (never trusted over IST date!)
    lifecycle_phase: str = PHASE_UNKNOWN
    is_cancelled: bool = False
    is_ad_level_summary: bool = False

    # Eligibility / requirements extracted strictly from official text
    qualification_text: str | None = None
    experience_text: str | None = None
    gate_route: str | None = None  # written_test | gate | both | unknown | null
    gate_detail: str | None = None
    min_cgpa_or_pct: str | None = None
    cutoff_date_text: str | None = None
    pdf_unreadable: bool = False
    pdf_unreadable_reason: str | None = None

    # Decision fields (computed by rules.py)
    decision: str = DECISION_SKIP
    optional_kind: str | None = None  # diploma_technical_assistant | apprenticeship
    fit_reasons: list[str] = field(default_factory=list)
    review_flags: list[str] = field(default_factory=list)
    quoted_requirements: list[str] = field(default_factory=list)
    skip_reasons: list[str] = field(default_factory=list)

    # Provenance & official links
    notice_url: str | None = None
    detail_url: str | None = None
    pdf_urls: list[str] = field(default_factory=list)
    apply_url: str | None = None
    sources: list[str] = field(default_factory=list)
    content_hash: str | None = None
    last_seen_utc: str | None = None
    first_seen_utc: str | None = None
    raw_snippet: str | None = None
    superseded_by_post_codes: bool = False

    def semantic_facts(self) -> dict[str, Any]:
        """Normalized facts used for change detection (excludes cosmetic fields)."""
        return {
            "issuing_body": self.issuing_body,
            "ad_number_norm": self.ad_number_norm,
            "post_code_norm": self.post_code_norm,
            "role_summary": (self.role_summary or self.title or "").strip().lower(),
            "discipline": (self.discipline or "").strip().lower() or None,
            "category": self.category,
            "notice_type": self.notice_type,
            "opening_date": self.opening_date,
            "closing_date": self.closing_date,
            "vacancies": self.vacancies,
            "is_cancelled": self.is_cancelled,
            "gate_route": self.gate_route,
            "gate_detail": (self.gate_detail or "").strip().lower() or None,
            "qualification_text": (self.qualification_text or "").strip().lower() or None,
            "experience_text": (self.experience_text or "").strip().lower() or None,
            "decision": self.decision,
            "pdf_unreadable": self.pdf_unreadable,
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PostRecord:
        allowed = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**allowed)


@dataclass
class AlertEvent:
    event_id: str
    post_id: str
    event_type: str  # NEW_OPENING | OPENS_TODAY | DEADLINE_EXTENDED | DEADLINE_CHANGED | ELIGIBILITY_UPDATED | VACANCY_UPDATED | CANCELLED | FLAGGED_FOR_REVIEW | APPLIED_POST_UPDATE | TEST
    headline: str
    issuing_body: str
    centre_display: str
    ad_number: str | None
    post_code: str | None
    role_line: str
    change_lines: list[str] = field(default_factory=list)
    fit_lines: list[str] = field(default_factory=list)
    notice_url: str | None = None
    apply_url: str | None = None
    created_at_utc: str = ""
    attempts: int = 0
    last_attempt_utc: str | None = None
    last_error: str | None = None
    status: str = "pending"  # pending | sent | ambiguous
    message_id: int | None = None
    next_retry_after_utc: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AlertEvent:
        allowed = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**allowed)


@dataclass
class MonitorState:
    schema_version: int = 1
    created_at_utc: str = ""
    updated_at_utc: str = ""
    last_scan_ist_date: str | None = None
    baseline_fingerprint: str | None = None
    posts: dict[str, PostRecord] = field(default_factory=dict)
    sources: dict[str, SourceHealth] = field(default_factory=dict)
    pending_events: dict[str, AlertEvent] = field(default_factory=dict)
    sent_events: dict[str, dict[str, Any]] = field(default_factory=dict)
    ambiguous_events: dict[str, AlertEvent] = field(default_factory=dict)
    pdf_cache_hashes: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "created_at_utc": self.created_at_utc,
            "updated_at_utc": self.updated_at_utc,
            "last_scan_ist_date": self.last_scan_ist_date,
            "baseline_fingerprint": self.baseline_fingerprint,
            "posts": {k: v.to_dict() for k, v in sorted(self.posts.items())},
            "sources": {k: v.to_dict() for k, v in sorted(self.sources.items())},
            "pending_events": {k: v.to_dict() for k, v in sorted(self.pending_events.items())},
            "sent_events": dict(sorted(self.sent_events.items())),
            "ambiguous_events": {k: v.to_dict() for k, v in sorted(self.ambiguous_events.items())},
            "pdf_cache_hashes": dict(sorted(self.pdf_cache_hashes.items())),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MonitorState:
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise ValueError(f"Unsupported or invalid state schema_version: {data.get('schema_version') if isinstance(data, dict) else type(data)}")
        posts = {k: PostRecord.from_dict(v) for k, v in (data.get("posts") or {}).items()}
        sources = {k: SourceHealth.from_dict(v) for k, v in (data.get("sources") or {}).items()}
        pending = {k: AlertEvent.from_dict(v) for k, v in (data.get("pending_events") or {}).items()}
        ambiguous = {k: AlertEvent.from_dict(v) for k, v in (data.get("ambiguous_events") or {}).items()}
        return cls(
            schema_version=1,
            created_at_utc=data.get("created_at_utc") or "",
            updated_at_utc=data.get("updated_at_utc") or "",
            last_scan_ist_date=data.get("last_scan_ist_date"),
            baseline_fingerprint=data.get("baseline_fingerprint"),
            posts=posts,
            sources=sources,
            pending_events=pending,
            sent_events=dict(data.get("sent_events") or {}),
            ambiguous_events=ambiguous,
            pdf_cache_hashes=dict(data.get("pdf_cache_hashes") or {}),
        )
