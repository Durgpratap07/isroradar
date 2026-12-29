"""Cross-site deduplication, superseding summary handling, and semantic diff event generation."""

from __future__ import annotations

from datetime import date
from typing import Any

from isro_radar.models import (
    DECISION_FLAG,
    DECISION_SEND,
    PHASE_CLOSED,
    PHASE_OPEN,
    PHASE_UPCOMING,
    AlertEvent,
    MonitorState,
    PostRecord,
)
from isro_radar.normalize import format_date_human, stable_hash, today_ist, utc_iso


def merge_cross_site_posts(records: list[PostRecord]) -> dict[str, PostRecord]:
    """Merge duplicate records across portals using canonical_id and handle ad-level summaries."""
    merged: dict[str, PostRecord] = {}
    for rec in records:
        cid = rec.canonical_id
        if cid not in merged:
            merged[cid] = _clone_post(rec)
            continue
        merged[cid] = _merge_two(merged[cid], rec)

    # Mark ad-level summary rows as superseded when post-code-level rows exist under same (body, ad)
    ad_with_post_codes: set[tuple[str, str]] = set()
    by_ad_summaries: dict[tuple[str, str], list[PostRecord]] = {}
    for rec in merged.values():
        if not rec.ad_number_norm:
            continue
        key = (rec.issuing_body, rec.ad_number_norm)
        if rec.post_code_norm:
            ad_with_post_codes.add(key)
        elif rec.is_ad_level_summary:
            by_ad_summaries.setdefault(key, []).append(rec)

    # Propagate shared dates/links from ad-level summary down to post-code rows, then suppress duplicate summary alerts
    for key, summaries in by_ad_summaries.items():
        if key not in ad_with_post_codes:
            continue
        for srec in summaries:
            srec.superseded_by_post_codes = True
            for rec in merged.values():
                if rec.issuing_body == key[0] and rec.ad_number_norm == key[1] and rec.post_code_norm:
                    if not rec.opening_date and srec.opening_date:
                        rec.opening_date = srec.opening_date
                    if not rec.closing_date and srec.closing_date:
                        rec.closing_date = srec.closing_date
                    if not rec.apply_url and srec.apply_url:
                        rec.apply_url = srec.apply_url
                    if not rec.detail_url and srec.detail_url:
                        rec.detail_url = srec.detail_url
                    for src in srec.sources:
                        if src not in rec.sources:
                            rec.sources.append(src)
                    for u in srec.pdf_urls:
                        if u not in rec.pdf_urls:
                            rec.pdf_urls.append(u)

    return merged


def _clone_post(rec: PostRecord) -> PostRecord:
    return PostRecord.from_dict(rec.to_dict())


def _merge_two(a: PostRecord, b: PostRecord) -> PostRecord:
    """Merge richer non-null official facts without losing links or provenance."""
    # Prefer SAC direct source / richer qualification info
    base = _clone_post(a)
    other = b

    def pick_str(cur: str | None, alt: str | None) -> str | None:
        if cur and alt:
            return alt if len(alt) > len(cur) else cur
        return cur or alt

    if not base.ad_number_raw and other.ad_number_raw:
        base.ad_number_raw = other.ad_number_raw
    if not base.post_code_raw and other.post_code_raw:
        base.post_code_raw = other.post_code_raw
    base.title = pick_str(base.title, other.title) or ""
    base.role_summary = pick_str(base.role_summary, other.role_summary)
    base.discipline = pick_str(base.discipline, other.discipline)
    base.ad_date = base.ad_date or other.ad_date
    base.opening_date = base.opening_date or other.opening_date

    # Closing date: prefer explicit extension/corrigendum notices (even if shortened), otherwise latest non-null date
    if other.closing_date:
        if not base.closing_date:
            base.closing_date = other.closing_date
        elif other.notice_type == "extension" and base.notice_type != "extension":
            base.closing_date = other.closing_date
        elif other.notice_type == "corrigendum" and base.notice_type == "announcement":
            base.closing_date = other.closing_date
        elif other.closing_date > base.closing_date and base.notice_type not in {"extension"}:
            base.closing_date = other.closing_date

    if base.vacancies is None and other.vacancies is not None:
        base.vacancies = other.vacancies
    elif other.vacancies is not None and other.notice_type == "corrigendum":
        base.vacancies = other.vacancies

    if other.is_cancelled:
        base.is_cancelled = True
        base.notice_type = "cancellation"

    # Prefer specific notice type over generic announcement
    if base.notice_type == "announcement" and other.notice_type != "announcement":
        base.notice_type = other.notice_type

    base.qualification_text = pick_str(base.qualification_text, other.qualification_text)
    base.experience_text = pick_str(base.experience_text, other.experience_text)
    base.gate_route = base.gate_route or other.gate_route
    base.gate_detail = pick_str(base.gate_detail, other.gate_detail)
    base.min_cgpa_or_pct = base.min_cgpa_or_pct or other.min_cgpa_or_pct
    base.cutoff_date_text = pick_str(base.cutoff_date_text, other.cutoff_date_text)
    base.raw_snippet = pick_str(base.raw_snippet, other.raw_snippet)

    # If one portal gave readable PDF text and another didn't, trust the readable one
    if base.pdf_unreadable and not other.pdf_unreadable and other.qualification_text:
        base.pdf_unreadable = False
        base.pdf_unreadable_reason = None
    elif other.pdf_unreadable and not base.qualification_text:
        base.pdf_unreadable = True
        base.pdf_unreadable_reason = base.pdf_unreadable_reason or other.pdf_unreadable_reason

    base.notice_url = base.notice_url or other.notice_url
    base.detail_url = base.detail_url or other.detail_url
    base.apply_url = base.apply_url or other.apply_url
    for u in other.pdf_urls:
        if u not in base.pdf_urls:
            base.pdf_urls.append(u)
    for s in other.sources:
        if s not in base.sources:
            base.sources.append(s)
    if base.first_seen_utc and other.first_seen_utc:
        base.first_seen_utc = min(base.first_seen_utc, other.first_seen_utc)
    else:
        base.first_seen_utc = base.first_seen_utc or other.first_seen_utc
    base.last_seen_utc = max(base.last_seen_utc or "", other.last_seen_utc or "") or None
    base.is_ad_level_summary = base.is_ad_level_summary and other.is_ad_level_summary
    return base


def _is_alertable(post: PostRecord) -> bool:
    if post.superseded_by_post_codes:
        return False
    return post.decision in {DECISION_SEND, DECISION_FLAG}


def _make_event_id(post_id: str, event_type: str, detail_key: str) -> str:
    return stable_hash(f"{post_id}|{event_type}|{detail_key}", 20)


def _role_line(post: PostRecord) -> str:
    parts = []
    if post.role_summary:
        parts.append(post.role_summary)
    elif post.title:
        parts.append(post.title[:90])
    if post.discipline and post.discipline.lower() not in (parts[0].lower() if parts else ""):
        parts.append(post.discipline)
    if post.post_code_raw:
        parts.append(f"Post {post.post_code_raw}")
    elif post.post_code_norm:
        parts.append(post.post_code_norm)
    return " • ".join(parts) if parts else "Official recruitment notice"


def _fit_lines(post: PostRecord) -> list[str]:
    lines: list[str] = []
    for r in post.fit_reasons[:3]:
        lines.append(r)
    for f in post.review_flags[:3]:
        lines.append(f"Review: {f}")
    for q in post.quoted_requirements[:2]:
        lines.append(f'Notice quote: "{q}"')
    return lines


def _build_event(
    *,
    post: PostRecord,
    event_type: str,
    headline: str,
    detail_key: str,
    change_lines: list[str],
    created_at_utc: str,
) -> AlertEvent:
    eid = _make_event_id(post.canonical_id, event_type, detail_key)
    notice_link = post.pdf_urls[0] if post.pdf_urls else (post.detail_url or post.notice_url)
    return AlertEvent(
        event_id=eid,
        post_id=post.canonical_id,
        event_type=event_type,
        headline=headline,
        issuing_body=post.issuing_body,
        centre_display=post.centre_display,
        ad_number=post.ad_number_raw or post.ad_number_norm,
        post_code=post.post_code_raw or post.post_code_norm,
        role_line=_role_line(post),
        change_lines=change_lines,
        fit_lines=_fit_lines(post),
        notice_url=notice_link,
        apply_url=post.apply_url,
        created_at_utc=created_at_utc,
        status="pending",
    )


def diff_posts_and_build_events(
    prev_state: MonitorState,
    current_posts: dict[str, PostRecord],
    *,
    failed_sources: set[str],
    ref_date_ist: date | None = None,
    now_utc_iso: str | None = None,
) -> tuple[dict[str, PostRecord], list[AlertEvent]]:
    """Compare current_posts against prev_state.posts, preserving last-known data on broken sources."""
    today = ref_date_ist or today_ist()
    ts = now_utc_iso or utc_iso()
    merged_next: dict[str, PostRecord] = {k: _clone_post(v) for k, v in current_posts.items()}
    events: list[AlertEvent] = []

    known_sent = set(prev_state.sent_events.keys())
    known_ambiguous = set(prev_state.ambiguous_events.keys())
    known_pending = set(prev_state.pending_events.keys())

    def enqueue(ev: AlertEvent) -> None:
        if ev.event_id in known_sent or ev.event_id in known_ambiguous or ev.event_id in known_pending:
            return
        known_pending.add(ev.event_id)
        events.append(ev)

    # Preserve last-known posts from any failed/unverified source so errors never cause false disappearance/re-alerts
    for pid, old in prev_state.posts.items():
        if pid not in merged_next:
            if old.sources and all(src in failed_sources for src in old.sources):
                merged_next[pid] = _clone_post(old)
            elif old.sources and any(src in failed_sources for src in old.sources):
                merged_next[pid] = _clone_post(old)
            else:
                # Keep historical closed/seen records so cosmetic disappearance doesn't re-alert later
                merged_next[pid] = _clone_post(old)

    # Compare every post in merged_next
    for pid, cur in sorted(merged_next.items()):
        old = prev_state.posts.get(pid)
        if not cur.first_seen_utc:
            cur.first_seen_utc = old.first_seen_utc if old else ts
        cur.last_seen_utc = cur.last_seen_utc or ts

        # Do not emit events for posts preserved unchanged solely from a failed source
        if old is not None and pid not in current_posts:
            continue

        if not _is_alertable(cur):
            continue

        # CASE 1: Brand new post
        if old is None:
            if cur.is_cancelled:
                enqueue(
                    _build_event(
                        post=cur,
                        event_type="CANCELLED",
                        headline="RECRUITMENT CANCELLED",
                        detail_key=f"cancelled|{cur.ad_number_norm}",
                        change_lines=["Official notice indicates this recruitment process is cancelled."],
                        created_at_utc=ts,
                    )
                )
            elif cur.category == "stage_update":
                enqueue(
                    _build_event(
                        post=cur,
                        event_type="APPLIED_POST_UPDATE",
                        headline=f"APPLIED POST • {cur.notice_type.replace('_', ' ').upper()}",
                        detail_key=f"stage|{cur.notice_type}|{cur.content_hash or cur.title[:40]}",
                        change_lines=[cur.title[:220] or f"New {cur.notice_type} update published."],
                        created_at_utc=ts,
                    )
                )
            elif cur.lifecycle_phase == PHASE_CLOSED:
                # Never present an expired post as open!
                continue
            else:
                etype = "FLAGGED_FOR_REVIEW" if cur.decision == DECISION_FLAG else "NEW_OPENING"
                headline = "REVIEW REQUIRED" if cur.decision == DECISION_FLAG else (
                    "UPCOMING OPENING" if cur.lifecycle_phase == PHASE_UPCOMING else "NEW OPENING"
                )
                changes: list[str] = []
                if cur.opening_date:
                    changes.append(f"Opening date: {format_date_human(cur.opening_date)}")
                if cur.closing_date:
                    changes.append(f"Closing date: {format_date_human(cur.closing_date)}")
                if cur.vacancies is not None:
                    changes.append(f"Vacancies: {cur.vacancies}")
                if not changes:
                    changes.append("Dates/vacancies: Not specified in parsed notice.")
                enqueue(
                    _build_event(
                        post=cur,
                        event_type=etype,
                        headline=headline,
                        detail_key=f"new|{cur.opening_date}|{cur.closing_date}|{cur.decision}",
                        change_lines=changes,
                        created_at_utc=ts,
                    )
                )
            continue

        # CASE 2: Existing post — compare normalized semantic facts only (ignores cosmetic edits!)
        if cur.is_cancelled and not old.is_cancelled:
            enqueue(
                _build_event(
                    post=cur,
                    event_type="CANCELLED",
                    headline="RECRUITMENT CANCELLED",
                    detail_key=f"cancelled|{cur.ad_number_norm}",
                    change_lines=["Status changed to cancelled."],
                    created_at_utc=ts,
                )
            )
            continue

        # Never emit deadline/opening alerts if deadline already passed as of IST date
        if cur.closing_date and cur.closing_date < today.isoformat() and not is_stage_update(cur):
            continue

        # Opening detected by IST date (including across missed runs!)
        if old.lifecycle_phase == PHASE_UPCOMING and cur.lifecycle_phase == PHASE_OPEN:
            enqueue(
                _build_event(
                    post=cur,
                    event_type="OPENS_TODAY",
                    headline="REGISTRATION OPEN NOW",
                    detail_key=f"open|{cur.opening_date}|{cur.closing_date}",
                    change_lines=[
                        f"Opened on {format_date_human(cur.opening_date)} (IST).",
                        f"Closing date: {format_date_human(cur.closing_date)}.",
                    ],
                    created_at_utc=ts,
                )
            )

        # Deadline change (extended vs shortened/changed)
        if old.closing_date != cur.closing_date and cur.closing_date is not None:
            if old.closing_date is None:
                enqueue(
                    _build_event(
                        post=cur,
                        event_type="DEADLINE_CHANGED",
                        headline="CLOSING DATE PUBLISHED",
                        detail_key=f"close|none->{cur.closing_date}",
                        change_lines=[f"Closing date: {format_date_human(cur.closing_date)}."],
                        created_at_utc=ts,
                    )
                )
            elif cur.closing_date > old.closing_date:
                enqueue(
                    _build_event(
                        post=cur,
                        event_type="DEADLINE_EXTENDED",
                        headline="DEADLINE EXTENDED",
                        detail_key=f"close|{old.closing_date}->{cur.closing_date}",
                        change_lines=[
                            f"Closing date changed from {format_date_human(old.closing_date)} to {format_date_human(cur.closing_date)}."
                        ],
                        created_at_utc=ts,
                    )
                )
            else:
                enqueue(
                    _build_event(
                        post=cur,
                        event_type="DEADLINE_CHANGED",
                        headline="DEADLINE SHORTENED",
                        detail_key=f"close|{old.closing_date}->{cur.closing_date}",
                        change_lines=[
                            f"Closing date changed from {format_date_human(old.closing_date)} to {format_date_human(cur.closing_date)}."
                        ],
                        created_at_utc=ts,
                    )
                )

        # Vacancy change
        if old.vacancies != cur.vacancies and cur.vacancies is not None:
            if old.vacancies is not None:
                enqueue(
                    _build_event(
                        post=cur,
                        event_type="VACANCY_UPDATED",
                        headline="VACANCY COUNT UPDATED",
                        detail_key=f"vac|{old.vacancies}->{cur.vacancies}",
                        change_lines=[f"Vacancies changed from {old.vacancies} to {cur.vacancies}."],
                        created_at_utc=ts,
                    )
                )
            else:
                enqueue(
                    _build_event(
                        post=cur,
                        event_type="VACANCY_UPDATED",
                        headline="VACANCY COUNT PUBLISHED",
                        detail_key=f"vac|none->{cur.vacancies}",
                        change_lines=[f"Vacancies: {cur.vacancies}."],
                        created_at_utc=ts,
                    )
                )

        # Eligibility / GATE requirement change (normalized lowercase text comparison ignores whitespace/casing)
        old_elig = (
            (old.qualification_text or "").strip().lower(),
            (old.experience_text or "").strip().lower(),
            old.gate_route,
            (old.gate_detail or "").strip().lower(),
        )
        cur_elig = (
            (cur.qualification_text or "").strip().lower(),
            (cur.experience_text or "").strip().lower(),
            cur.gate_route,
            (cur.gate_detail or "").strip().lower(),
        )
        if old_elig != cur_elig and any(cur_elig) and old_elig != ("", "", None, ""):
            detail = stable_hash(repr(cur_elig), 12)
            lines = ["Official eligibility or GATE requirement text changed."]
            if old.gate_route != cur.gate_route:
                lines.append(f"Selection route: {old.gate_route or 'Not specified'} -> {cur.gate_route or 'Not specified'}.")
            enqueue(
                _build_event(
                    post=cur,
                    event_type="ELIGIBILITY_UPDATED",
                    headline="ELIGIBILITY UPDATED",
                    detail_key=f"elig|{detail}",
                    change_lines=lines,
                    created_at_utc=ts,
                )
            )
        elif old.decision != cur.decision and cur.decision in {DECISION_SEND, DECISION_FLAG} and old.decision == "skip":
            # Previously skipped post became eligible (e.g., corrigendum widened branch to ECE!)
            enqueue(
                _build_event(
                    post=cur,
                    event_type="ELIGIBILITY_UPDATED",
                    headline="NOW MATCHES PROFILE",
                    detail_key=f"decision|{old.decision}->{cur.decision}|{stable_hash(repr(cur_elig), 8)}",
                    change_lines=["Post eligibility changed and now matches your profile."],
                    created_at_utc=ts,
                )
            )

    return merged_next, events


def is_stage_update(post: PostRecord) -> bool:
    return post.category == "stage_update"


def compute_preview_fingerprint(posts: dict[str, PostRecord], *, ref_date_ist: date) -> str:
    """Deterministic fingerprint of the reviewed preview snapshot (qualifying, flagged, and upcoming)."""
    items: list[dict[str, Any]] = []
    for pid, post in sorted(posts.items()):
        if post.superseded_by_post_codes:
            continue
        if post.decision in {DECISION_SEND, DECISION_FLAG}:
            if post.lifecycle_phase == PHASE_CLOSED and post.category != "stage_update":
                continue
            items.append(
                {
                    "id": pid,
                    "decision": post.decision,
                    "phase": post.lifecycle_phase,
                    "opening_date": post.opening_date,
                    "closing_date": post.closing_date,
                    "vacancies": post.vacancies,
                    "cancelled": post.is_cancelled,
                    "gate_route": post.gate_route,
                }
            )
    import json

    canonical = json.dumps({"date_ist": ref_date_ist.isoformat(), "items": items}, sort_keys=True, separators=(",", ":"))
    return stable_hash(canonical, 16)
