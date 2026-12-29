"""Tests for missing state, baseline fingerprint guards, missed runs, and IST opening detection."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from isro_radar.dedup import diff_posts_and_build_events
from isro_radar.models import MonitorState, PHASE_CLOSED, PHASE_OPEN, PHASE_UPCOMING, PostRecord
from isro_radar.rules import evaluate_post
from isro_radar.runner import run_baseline, run_preview, run_scan
from tests.conftest import FIXTURES_DIR, FakeFetcher, make_pdf_bytes


def _standard_fetcher() -> FakeFetcher:
    pdf = make_pdf_bytes(
        [
            "ADVT NO. SAC:01:2027\n"
            "Opening Date: 20.05.2027\n"
            "Last Date: 12.06.2027\n"
            "Post Code 02 - Scientist/Engineer 'SC' (Electronics & Communication)\n"
            "Essential Qualification: B.E./B.Tech in Electronics & Communication Engineering.\n"
        ]
    )
    return FakeFetcher(
        {
            "https://www.isro.gov.in/CurrentOpportunities.html": (FIXTURES_DIR / "isro_current_sample.html").read_text(encoding="utf-8"),
            "https://www.isro.gov.in/Careers.html": (FIXTURES_DIR / "isro_careers_sample.html").read_text(encoding="utf-8"),
            "https://www.isro.gov.in/SACRecruitment2027_1.html": (FIXTURES_DIR / "isro_detail_ece.html").read_text(encoding="utf-8"),
            "https://www.isro.gov.in/media_isro/pdf/SAC_01_2027_Detailed.pdf": pdf,
            "https://www.sac.gov.in/careers": (FIXTURES_DIR / "sac_careers_sample.html").read_text(encoding="utf-8"),
            "https://www.sac.gov.in/file/career/Detailed Advt SAC 01 2027.pdf": pdf,
            "https://careers.sac.gov.in/": (FIXTURES_DIR / "sac_portal_sample.html").read_text(encoding="utf-8"),
        }
    )


def test_scan_refuses_when_state_file_missing(tmp_path: Path, base_sources, base_profile, ref_date, ref_dt):
    missing = tmp_path / "state.json"
    res = run_scan(base_sources, base_profile, set(), state_path=missing, fetcher=_standard_fetcher(), ref_date_ist=ref_date, now_dt=ref_dt)
    assert res.exit_code == 2
    assert res.state_changed is False
    assert "Refusing to run scan" in res.report_markdown
    assert not missing.exists()


def test_baseline_requires_matching_fingerprint_and_refuses_overwrite(tmp_path: Path, base_sources, base_profile, ref_date, ref_dt):
    state_path = tmp_path / "state.json"
    fetcher = _standard_fetcher()

    # Preview
    prev = run_preview(base_sources, base_profile, set(), fetcher=fetcher, ref_date_ist=ref_date, now_dt=ref_dt)
    assert prev.exit_code == 0
    assert prev.state_changed is False
    assert prev.preview_fingerprint

    # Missing fingerprint -> refused
    bad1 = run_baseline(base_sources, base_profile, set(), state_path=state_path, preview_fingerprint=None, fetcher=fetcher, ref_date_ist=ref_date, now_dt=ref_dt)
    assert bad1.exit_code == 2
    assert not state_path.exists()

    # Wrong fingerprint -> refused
    bad2 = run_baseline(base_sources, base_profile, set(), state_path=state_path, preview_fingerprint="deadbeef00000000", fetcher=fetcher, ref_date_ist=ref_date, now_dt=ref_dt)
    assert bad2.exit_code == 3
    assert not state_path.exists()

    # Matching fingerprint -> saved silently
    ok = run_baseline(base_sources, base_profile, set(), state_path=state_path, preview_fingerprint=prev.preview_fingerprint, fetcher=fetcher, ref_date_ist=ref_date, now_dt=ref_dt)
    assert ok.exit_code == 0
    assert ok.state_changed is True
    assert state_path.exists()

    # Unchanged rerun produces zero alerts
    scan = run_scan(base_sources, base_profile, set(), state_path=state_path, fetcher=fetcher, ref_date_ist=ref_date, now_dt=ref_dt)
    assert scan.exit_code == 0
    assert scan.events_queued == 0
    assert scan.events_sent == 0

    # Refuses overwriting existing baseline automatically
    overwrite = run_baseline(base_sources, base_profile, set(), state_path=state_path, preview_fingerprint=prev.preview_fingerprint, fetcher=fetcher, ref_date_ist=ref_date, now_dt=ref_dt)
    assert overwrite.exit_code == 2


def test_ist_opening_detection_and_missed_run_expiration(base_profile):
    post = PostRecord(
        canonical_id="SAC|SAC:09:2027|PC-02",
        issuing_body="SAC",
        centre_display="SAC Ahmedabad",
        ad_number_raw="SAC:09:2027",
        ad_number_norm="SAC:09:2027",
        post_code_raw="02",
        post_code_norm="PC-02",
        title="Scientist/Engineer 'SC' (Electronics & Communication)",
        opening_date="2027-06-10",
        closing_date="2027-06-25",
        sources=["sac_careers"],
    )
    # June 9 IST -> upcoming
    p_before = PostRecord.from_dict(post.to_dict())
    evaluate_post(p_before, base_profile, set(), ref_date_ist=date(2027, 6, 9))
    assert p_before.lifecycle_phase == PHASE_UPCOMING
    state = MonitorState(schema_version=1, posts={p_before.canonical_id: p_before})

    # June 10 IST -> opens today!
    p_open = PostRecord.from_dict(post.to_dict())
    evaluate_post(p_open, base_profile, set(), ref_date_ist=date(2027, 6, 10))
    assert p_open.lifecycle_phase == PHASE_OPEN
    _, ev_open = diff_posts_and_build_events(state, {p_open.canonical_id: p_open}, failed_sources=set(), ref_date_ist=date(2027, 6, 10))
    assert [e.event_type for e in ev_open] == ["OPENS_TODAY"]

    # Missed runs until June 27 IST -> deadline passed, NEVER presented as open!
    p_expired = PostRecord.from_dict(post.to_dict())
    evaluate_post(p_expired, base_profile, set(), ref_date_ist=date(2027, 6, 27))
    assert p_expired.lifecycle_phase == PHASE_CLOSED
    assert p_expired.decision == "skip"
    _, ev_exp = diff_posts_and_build_events(state, {p_expired.canonical_id: p_expired}, failed_sources=set(), ref_date_ist=date(2027, 6, 27))
    assert ev_exp == []
