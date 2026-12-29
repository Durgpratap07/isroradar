"""Orchestrator for preview, test-alert, baseline, and scan modes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

from isro_radar.adapters import ADAPTER_REGISTRY
from isro_radar.adapters.base import RunContext
from isro_radar.dedup import (
    compute_preview_fingerprint,
    diff_posts_and_build_events,
    merge_cross_site_posts,
)
from isro_radar.http_client import Fetcher, PoliteHttpFetcher, redact_secrets
from isro_radar.models import (
    DECISION_FLAG,
    DECISION_OPTIONAL,
    DECISION_SEND,
    PHASE_CLOSED,
    PHASE_OPEN,
    PHASE_UPCOMING,
    SOURCE_OK,
    AlertEvent,
    MonitorState,
    PostRecord,
    SourceHealth,
)
from isro_radar.normalize import format_date_human, now_utc, today_ist, utc_iso
from isro_radar.rules import evaluate_post
from isro_radar.state import CorruptStateError, MissingStateError, load_state, save_state_atomic
from isro_radar.telegram import (
    DELIVERY_AMBIGUOUS,
    DELIVERY_CONFIRMED_FAILED,
    DELIVERY_CONFIRMED_SENT,
    TelegramClient,
)


class BaselineError(RuntimeError):
    """Raised when baseline fingerprint is missing, mismatched, or baseline already exists."""


@dataclass
class RunResult:
    exit_code: int
    mode: str
    report_markdown: str
    preview_fingerprint: str | None = None
    state_changed: bool = False
    events_queued: int = 0
    events_sent: int = 0
    events_pending: int = 0
    events_ambiguous: int = 0
    source_health: dict[str, SourceHealth] | None = None


def load_json_config(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def collect_snapshot(
    sources_cfg: dict[str, Any],
    profile_cfg: dict[str, Any],
    applied_ids: set[str],
    *,
    fetcher: Fetcher,
    ref_date_ist: date,
    now_iso: str,
    prev_sources: dict[str, SourceHealth] | None = None,
) -> tuple[dict[str, PostRecord], dict[str, SourceHealth], set[str]]:
    http_cfg = sources_cfg.get("http") or {}
    ctx = RunContext(
        fetcher=fetcher,
        ref_date_ist=ref_date_ist,
        now_utc_iso=now_iso,
        http_cfg=http_cfg,
        applied_ids=applied_ids,
    )

    all_records: list[PostRecord] = []
    health_map: dict[str, SourceHealth] = {}
    failed_sources: set[str] = set()

    for src in sources_cfg.get("sources") or []:
        if not src.get("enabled", True):
            continue
        sid = src["id"]
        adapter_name = src.get("adapter") or sid
        runner = ADAPTER_REGISTRY.get(adapter_name)
        prev_h = (prev_sources or {}).get(sid)
        if runner is None:
            h = SourceHealth(
                source_id=sid,
                url=src.get("url", ""),
                status="error",
                checked_at_utc=now_iso,
                error=f"Unknown adapter: {adapter_name}",
                last_success_utc=prev_h.last_success_utc if prev_h else None,
                consecutive_failures=(prev_h.consecutive_failures + 1) if prev_h else 1,
                first_failure_utc=(prev_h.first_failure_utc if prev_h and prev_h.first_failure_utc else now_iso),
                preserved_previous=True,
            )
            health_map[sid] = h
            failed_sources.add(sid)
            continue

        try:
            out = runner(src, ctx)
            h = out.health
            if h.status == SOURCE_OK:
                h.last_success_utc = now_iso
                h.consecutive_failures = 0
                h.first_failure_utc = None
                h.preserved_previous = False
                all_records.extend(out.posts)
            else:
                h.last_success_utc = prev_h.last_success_utc if prev_h else None
                h.consecutive_failures = (prev_h.consecutive_failures + 1) if prev_h else 1
                h.first_failure_utc = (prev_h.first_failure_utc if prev_h and prev_h.first_failure_utc else now_iso)
                h.preserved_previous = True
                failed_sources.add(sid)
            health_map[sid] = h
        except Exception as exc:
            h = SourceHealth(
                source_id=sid,
                url=src.get("url", ""),
                status="error",
                checked_at_utc=now_iso,
                error=f"Adapter exception ({type(exc).__name__}): {redact_secrets(str(exc))}",
                last_success_utc=prev_h.last_success_utc if prev_h else None,
                consecutive_failures=(prev_h.consecutive_failures + 1) if prev_h else 1,
                first_failure_utc=(prev_h.first_failure_utc if prev_h and prev_h.first_failure_utc else now_iso),
                preserved_previous=True,
            )
            health_map[sid] = h
            failed_sources.add(sid)

    merged = merge_cross_site_posts(all_records)
    for post in merged.values():
        evaluate_post(post, profile_cfg, applied_ids, ref_date_ist=ref_date_ist)

    return merged, health_map, failed_sources


def render_preview_report(
    posts: dict[str, PostRecord],
    health: dict[str, SourceHealth],
    *,
    ref_date_ist: date,
    fingerprint: str,
    title: str = "isro-radar Preview Report",
) -> str:
    send_open = []
    send_upcoming = []
    flagged = []
    optional_disabled = []
    closed_count = 0
    skipped_count = 0
    superseded_count = 0

    for p in sorted(posts.values(), key=lambda r: (0 if r.issuing_body == "SAC" else 1, r.closing_date or "9999-12-31", r.canonical_id)):
        if p.superseded_by_post_codes:
            superseded_count += 1
            continue
        if p.decision == DECISION_SEND:
            if p.lifecycle_phase == PHASE_UPCOMING:
                send_upcoming.append(p)
            else:
                send_open.append(p)
        elif p.decision == DECISION_FLAG:
            flagged.append(p)
        elif p.decision == DECISION_OPTIONAL:
            optional_disabled.append(p)
        elif p.lifecycle_phase == PHASE_CLOSED:
            closed_count += 1
        else:
            skipped_count += 1

    lines = [
        f"# {title}",
        "",
        f"- **IST Date**: `{ref_date_ist.isoformat()}`",
        f"- **Preview Fingerprint**: `{fingerprint}`",
        f"- **Counts**: {len(send_open)} open/active match(es), {len(send_upcoming)} upcoming match(es), "
        f"{len(flagged)} flagged for review, {len(optional_disabled)} optional (disabled), "
        f"{closed_count} closed/expired, {skipped_count} skipped, {superseded_count} superseded summary row(s)",
        "",
        "## Source Health",
        "| Source | Status | Items | Last Success (UTC) | Note / Error |",
        "| :--- | :--- | ---: | :--- | :--- |",
    ]
    for sid, h in sorted(health.items()):
        note = (h.error or h.robots_note or "OK").replace("|", "\\|")
        lines.append(f"| `{sid}` | `{h.status}` | {h.item_count} | `{h.last_success_utc or 'never'}` | {note} |")

    def append_posts(heading: str, items: list[PostRecord]) -> None:
        lines.extend(["", f"## {heading} ({len(items)})"])
        if not items:
            lines.append("_None._")
            return
        for p in items:
            lines.append(f"- **`{p.canonical_id}`** — {p.centre_display} — {p.title[:140]}")
            lines.append(
                f"  - Phase: `{p.lifecycle_phase}` | Open: `{format_date_human(p.opening_date)}` | "
                f"Close: `{format_date_human(p.closing_date)}` | Vacancies: `{p.vacancies if p.vacancies is not None else 'Not specified'}` | "
                f"GATE: `{p.gate_route or 'Not specified'}`"
            )
            if p.fit_reasons:
                lines.append(f"  - Fit: {'; '.join(p.fit_reasons)}")
            if p.review_flags:
                lines.append(f"  - Review flags: {'; '.join(p.review_flags)}")
            if p.quoted_requirements:
                lines.append(f'  - Exact quote: "{p.quoted_requirements[0]}"')
            link = p.pdf_urls[0] if p.pdf_urls else (p.detail_url or p.notice_url)
            if link:
                lines.append(f"  - Official link: {link}")
            if p.apply_url:
                lines.append(f"  - Apply link: {p.apply_url}")

    append_posts("Open / Active Qualifying Matches", send_open)
    append_posts("Upcoming Qualifying Matches", send_upcoming)
    append_posts("Flagged for Manual Review", flagged)
    append_posts("Optional Categories (Disabled)", optional_disabled)
    lines.extend(["", f"PREVIEW_FINGERPRINT={fingerprint}", ""])
    return "\n".join(lines)


def make_default_fetcher(sources_cfg: dict[str, Any]) -> PoliteHttpFetcher:
    http = sources_cfg.get("http") or {}
    return PoliteHttpFetcher(
        user_agent=http.get("user_agent", "isro-radar/0.1 (personal recruitment monitor)"),
        connect_timeout_s=float(http.get("connect_timeout_s", 10.0)),
        read_timeout_s=float(http.get("read_timeout_s", 25.0)),
        max_retries=int(http.get("max_retries", 2)),
        rate_limit_delay_s=float(http.get("rate_limit_delay_s", 1.2)),
        max_pdf_bytes=int(http.get("max_pdf_bytes", 15 * 1024 * 1024)),
        respect_robots_txt=bool(http.get("respect_robots_txt", True)),
    )


def run_preview(
    sources_cfg: dict[str, Any],
    profile_cfg: dict[str, Any],
    applied_ids: set[str],
    *,
    fetcher: Fetcher | None = None,
    ref_date_ist: date | None = None,
    now_dt: datetime | None = None,
) -> RunResult:
    dt = now_dt or now_utc()
    today = ref_date_ist or today_ist(dt)
    now_iso = utc_iso(dt)
    active_fetcher = fetcher or make_default_fetcher(sources_cfg)
    posts, health, _ = collect_snapshot(
        sources_cfg, profile_cfg, applied_ids, fetcher=active_fetcher, ref_date_ist=today, now_iso=now_iso
    )
    fp = compute_preview_fingerprint(posts, ref_date_ist=today)
    report = render_preview_report(posts, health, ref_date_ist=today, fingerprint=fp)
    return RunResult(
        exit_code=0,
        mode="preview",
        report_markdown=report,
        preview_fingerprint=fp,
        state_changed=False,
        source_health=health,
    )


def run_test_alert(
    telegram_client: TelegramClient | None,
    *,
    now_dt: datetime | None = None,
) -> RunResult:
    """Send ONE fictional TEST message without touching recruitment state."""
    dt = now_dt or now_utc()
    ts = utc_iso(dt)
    if telegram_client is None:
        return RunResult(
            exit_code=2,
            mode="test-alert",
            report_markdown="# test-alert Failed\n\nMissing `TELEGRAM_BOT_TOKEN` or `TELEGRAM_CHAT_ID` environment variables.\n",
            state_changed=False,
        )
    test_event = AlertEvent(
        event_id=f"test-{ts}",
        post_id="SAC|TEST-01|PC-02",
        event_type="TEST",
        headline="TEST • DEADLINE EXTENDED",
        issuing_body="SAC",
        centre_display="SAC Ahmedabad",
        ad_number="TEST-01",
        post_code="02",
        role_line="Scientist/Engineer SC • Electronics • Post 02 (fictional test data)",
        change_lines=["Closing date changed from 12 June to 19 June 2027."],
        fit_lines=["Check whether your final result must be available by the cutoff."],
        notice_url="https://www.sac.gov.in/careers",
        apply_url="https://careers.sac.gov.in/",
        created_at_utc=ts,
    )
    res = telegram_client.send_event(test_event, is_test=True)
    if res.status == DELIVERY_CONFIRMED_SENT:
        return RunResult(
            exit_code=0,
            mode="test-alert",
            report_markdown=(
                f"# test-alert Succeeded\n\n- Message delivered (message_id=`{res.message_id}`).\n"
                "- Recruitment history/state was **not** modified.\n"
            ),
            state_changed=False,
            events_sent=1,
        )
    return RunResult(
        exit_code=1,
        mode="test-alert",
        report_markdown=(
            f"# test-alert {res.status}\n\n- Error: {redact_secrets(res.error or 'unknown')}\n"
            "- Recruitment history/state was **not** modified.\n"
        ),
        state_changed=False,
        events_ambiguous=1 if res.status == DELIVERY_AMBIGUOUS else 0,
        events_pending=1 if res.status == DELIVERY_CONFIRMED_FAILED else 0,
    )


def run_baseline(
    sources_cfg: dict[str, Any],
    profile_cfg: dict[str, Any],
    applied_ids: set[str],
    *,
    state_path: Path,
    next_state_path: Path | None = None,
    preview_fingerprint: str | None,
    allow_rebaseline: bool = False,
    fetcher: Fetcher | None = None,
    ref_date_ist: date | None = None,
    now_dt: datetime | None = None,
) -> RunResult:
    if not preview_fingerprint or not preview_fingerprint.strip():
        return RunResult(
            exit_code=2,
            mode="baseline",
            report_markdown=(
                "# baseline Refused\n\n"
                "A reviewed `--preview-fingerprint` is required before accepting a baseline snapshot. "
                "Run `preview` first, inspect all matches against your browser, and pass the printed fingerprint.\n"
            ),
            state_changed=False,
        )
    if state_path.exists() and not allow_rebaseline:
        return RunResult(
            exit_code=2,
            mode="baseline",
            report_markdown=(
                f"# baseline Refused\n\nExisting baseline found at `{state_path}`. "
                "Refusing to overwrite automatically. Review carefully before passing `--allow-rebaseline`.\n"
            ),
            state_changed=False,
        )

    dt = now_dt or now_utc()
    today = ref_date_ist or today_ist(dt)
    now_iso = utc_iso(dt)
    active_fetcher = fetcher or make_default_fetcher(sources_cfg)
    posts, health, _ = collect_snapshot(
        sources_cfg, profile_cfg, applied_ids, fetcher=active_fetcher, ref_date_ist=today, now_iso=now_iso
    )
    current_fp = compute_preview_fingerprint(posts, ref_date_ist=today)
    expected_fp = preview_fingerprint.strip().lower()
    if current_fp.lower() != expected_fp:
        report = render_preview_report(
            posts,
            health,
            ref_date_ist=today,
            fingerprint=current_fp,
            title="baseline Refused — Snapshot Changed Since Preview",
        )
        report += (
            f"\n**Expected fingerprint**: `{expected_fp}`  \n"
            f"**Current fingerprint**: `{current_fp}`  \n"
            "Review the updated matches above before re-running baseline with the new fingerprint.\n"
        )
        return RunResult(
            exit_code=3,
            mode="baseline",
            report_markdown=report,
            preview_fingerprint=current_fp,
            state_changed=False,
            source_health=health,
        )

    for p in posts.values():
        p.first_seen_utc = now_iso
        p.last_seen_utc = now_iso

    state = MonitorState(
        schema_version=1,
        created_at_utc=now_iso,
        updated_at_utc=now_iso,
        last_scan_ist_date=today.isoformat(),
        baseline_fingerprint=current_fp,
        posts=posts,
        sources=health,
    )
    out_path = next_state_path or state_path
    save_state_atomic(out_path, state)
    report = (
        f"# baseline Saved Silently\n\n"
        f"- **IST Date**: `{today.isoformat()}`\n"
        f"- **Fingerprint**: `{current_fp}`\n"
        f"- **Stored posts**: {len(posts)}\n"
        f"- **State written to**: `{out_path}`\n"
        "- Zero Telegram messages were sent.\n"
    )
    return RunResult(
        exit_code=0,
        mode="baseline",
        report_markdown=report,
        preview_fingerprint=current_fp,
        state_changed=True,
        source_health=health,
    )


def run_scan(
    sources_cfg: dict[str, Any],
    profile_cfg: dict[str, Any],
    applied_ids: set[str],
    *,
    state_path: Path,
    next_state_path: Path | None = None,
    fetcher: Fetcher | None = None,
    telegram_client: TelegramClient | None = None,
    ref_date_ist: date | None = None,
    now_dt: datetime | None = None,
    max_delivery_retries: int = 5,
    dry_run: bool = False,
) -> RunResult:
    try:
        prev_state = load_state(state_path)
    except (MissingStateError, CorruptStateError) as exc:
        return RunResult(
            exit_code=2,
            mode="scan",
            report_markdown=f"# scan Refused\n\n{exc}\n",
            state_changed=False,
        )

    dt = now_dt or now_utc()
    today = ref_date_ist or today_ist(dt)
    now_iso = utc_iso(dt)
    active_fetcher = fetcher or make_default_fetcher(sources_cfg)

    current_posts, health, failed_sources = collect_snapshot(
        sources_cfg,
        profile_cfg,
        applied_ids,
        fetcher=active_fetcher,
        ref_date_ist=today,
        now_iso=now_iso,
        prev_sources=prev_state.sources,
    )

    merged_posts, new_events = diff_posts_and_build_events(
        prev_state,
        current_posts,
        failed_sources=failed_sources,
        ref_date_ist=today,
        now_utc_iso=now_iso,
    )

    pending: dict[str, AlertEvent] = {k: AlertEvent.from_dict(v.to_dict()) for k, v in prev_state.pending_events.items()}
    sent: dict[str, dict[str, Any]] = dict(prev_state.sent_events)
    ambiguous: dict[str, AlertEvent] = {k: AlertEvent.from_dict(v.to_dict()) for k, v in prev_state.ambiguous_events.items()}

    for ev in new_events:
        pending[ev.event_id] = ev

    sent_now = 0
    ambiguous_now = 0
    failed_now = 0
    delivery_notes: list[str] = []

    if pending and not dry_run:
        for eid in sorted(list(pending.keys())):
            ev = pending[eid]
            if ev.attempts >= max_delivery_retries:
                delivery_notes.append(f"`{eid}` ({ev.headline}) paused after {ev.attempts} confirmed failure(s)")
                continue
            if ev.next_retry_after_utc and ev.next_retry_after_utc > now_iso:
                delivery_notes.append(f"`{eid}` ({ev.headline}) waiting until `{ev.next_retry_after_utc}` (rate limit)")
                continue
            if telegram_client is None:
                ev.attempts += 1
                ev.last_attempt_utc = now_iso
                ev.last_error = "Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID"
                failed_now += 1
                delivery_notes.append(f"`{eid}` ({ev.headline}) pending: missing Telegram credentials")
                continue

            ev.attempts += 1
            ev.last_attempt_utc = now_iso
            dres = telegram_client.send_event(ev)
            if dres.status == DELIVERY_CONFIRMED_SENT:
                ev.status = "sent"
                ev.message_id = dres.message_id
                sent[eid] = {
                    "post_id": ev.post_id,
                    "event_type": ev.event_type,
                    "sent_at_utc": now_iso,
                    "message_id": dres.message_id,
                }
                del pending[eid]
                sent_now += 1
            elif dres.status == DELIVERY_AMBIGUOUS:
                ev.status = "ambiguous"
                ev.last_error = redact_secrets(dres.error or "ambiguous delivery")
                ambiguous[eid] = ev
                del pending[eid]
                ambiguous_now += 1
                delivery_notes.append(
                    f"`{eid}` ({ev.headline}) flagged **AMBIGUOUS** — check Telegram before clearing: {ev.last_error}"
                )
            else:
                ev.status = "pending"
                ev.last_error = redact_secrets(dres.error or "confirmed failure")
                if dres.retry_after_s:
                    ev.next_retry_after_utc = utc_iso(dt + timedelta(seconds=dres.retry_after_s))
                failed_now += 1
                delivery_notes.append(f"`{eid}` ({ev.headline}) retry queued: {ev.last_error}")

    next_state = MonitorState(
        schema_version=1,
        created_at_utc=prev_state.created_at_utc or now_iso,
        updated_at_utc=now_iso,
        last_scan_ist_date=today.isoformat(),
        baseline_fingerprint=prev_state.baseline_fingerprint,
        posts=merged_posts,
        sources=health,
        pending_events=pending,
        sent_events=sent,
        ambiguous_events=ambiguous,
        pdf_cache_hashes=dict(prev_state.pdf_cache_hashes),
    )

    out_path = next_state_path or state_path
    if not dry_run:
        save_state_atomic(out_path, next_state)

    # Private run summary (never sent to Telegram!)
    lines = [
        "# isro-radar Scan Summary (Private)",
        "",
        f"- **IST Date**: `{today.isoformat()}`",
        f"- **New events queued**: {len(new_events)}",
        f"- **Sent this run**: {sent_now}",
        f"- **Pending retry**: {len(pending)}",
        f"- **Ambiguous (needs manual check)**: {len(ambiguous)}",
        f"- **Failed/unverified sources**: {len(failed_sources)}",
        "",
        "## Source Health",
        "| Source | Status | Items | Last Success (UTC) | Preserved Previous | Note / Error |",
        "| :--- | :--- | ---: | :--- | :---: | :--- |",
    ]
    for sid, h in sorted(health.items()):
        note = (h.error or h.robots_note or "OK").replace("|", "\\|")
        lines.append(
            f"| `{sid}` | `{h.status}` | {h.item_count} | `{h.last_success_utc or 'never'}` | "
            f"{'yes' if h.preserved_previous else 'no'} | {note} |"
        )
    if delivery_notes:
        lines.extend(["", "## Delivery Notes"])
        for n in delivery_notes:
            lines.append(f"- {n}")

    # Optional note if any source exceeded configured failure warning hours (summary only unless user enables)
    warn_hrs = (profile_cfg.get("alerts") or {}).get("enable_failure_warning_after_hours")
    if warn_hrs:
        for sid, h in sorted(health.items()):
            if h.first_failure_utc:
                try:
                    first = datetime.fromisoformat(h.first_failure_utc.replace("Z", "+00:00"))
                    elapsed_h = (dt - first.astimezone(timezone.utc)).total_seconds() / 3600.0
                    if elapsed_h >= float(warn_hrs):
                        lines.append(
                            f"\n> Warning: Source `{sid}` has been failing/unverified for {elapsed_h:.1f} hours."
                        )
                except ValueError:
                    pass

    return RunResult(
        exit_code=0,
        mode="scan",
        report_markdown="\n".join(lines) + "\n",
        state_changed=(not dry_run),
        events_queued=len(new_events),
        events_sent=sent_now,
        events_pending=len(pending),
        events_ambiguous=len(ambiguous),
        source_health=health,
    )
