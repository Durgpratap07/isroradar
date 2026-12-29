"""Tests for cross-site dedup, new post code discovery, deadline edits, and cosmetic edit suppression."""

from __future__ import annotations

from datetime import date, datetime, timezone

from isro_radar.dedup import diff_posts_and_build_events, merge_cross_site_posts
from isro_radar.models import MonitorState, PostRecord
from isro_radar.normalize import normalize_ad_number
from isro_radar.runner import collect_snapshot
from isro_radar.rules import evaluate_post
from tests.conftest import FIXTURES_DIR, FakeFetcher, make_pdf_bytes


def test_ad_number_normalization_equivalences():
    from isro_radar.normalize import normalize_issuing_body

    assert normalize_ad_number("Advt. No. SAC:01:2026 dated 23.01.2026") == "SAC:01:2026"
    assert normalize_ad_number("SAC/01/2026") == "SAC:01:2026"
    assert normalize_ad_number("SAC: 01 :2026") == "SAC:01:2026"
    assert normalize_ad_number("SDSC SHAR/RMT/02/2026") == "SDSC-SHAR:RMT:02:2026"
    # Regression: NE-SAC must NOT match SAC!
    assert normalize_issuing_body("NE-SAC:RMT:01:2018", fallback_body="NESAC")[0] == "NESAC"
    assert normalize_issuing_body("SAC:01:2027", fallback_body="SAC")[0] == "SAC"


def test_cross_site_duplicate_gives_one_alert_and_new_post_code_remains_discoverable(base_profile, ref_date):
    sac_pc2 = PostRecord(
        canonical_id="SAC|SAC:01:2027|PC-02",
        issuing_body="SAC",
        centre_display="SAC Ahmedabad",
        ad_number_raw="SAC:01:2027",
        ad_number_norm="SAC:01:2027",
        post_code_raw="02",
        post_code_norm="PC-02",
        title="Scientist/Engineer 'SC' (Electronics & Communication)",
        opening_date="2027-05-20",
        closing_date="2027-06-12",
        sources=["sac_careers"],
    )
    isro_pc2 = PostRecord(
        canonical_id="SAC|SAC:01:2027|PC-02",
        issuing_body="SAC",
        centre_display="SAC Ahmedabad",
        ad_number_raw="SAC:01:2027",
        ad_number_norm="SAC:01:2027",
        post_code_raw="02",
        post_code_norm="PC-02",
        title="Scientist/Engineer 'SC' (Electronics & Communication)",
        opening_date="2027-05-20",
        closing_date="2027-06-12",
        detail_url="https://www.isro.gov.in/SACRecruitment2027_1.html",
        sources=["isro_current"],
    )
    isro_summary = PostRecord(
        canonical_id="SAC|SAC:01:2027|ADVT",
        issuing_body="SAC",
        centre_display="SAC Ahmedabad",
        ad_number_raw="SAC:01:2027",
        ad_number_norm="SAC:01:2027",
        title="Scientist/Engineer 'SC'",
        opening_date="2027-05-20",
        closing_date="2027-06-12",
        is_ad_level_summary=True,
        sources=["isro_careers"],
    )

    merged = merge_cross_site_posts([sac_pc2, isro_pc2, isro_summary])
    for p in merged.values():
        evaluate_post(p, base_profile, set(), ref_date_ist=ref_date)

    assert merged["SAC|SAC:01:2027|ADVT"].superseded_by_post_codes is True
    assert set(merged["SAC|SAC:01:2027|PC-02"].sources) == {"sac_careers", "isro_current", "isro_careers"}

    empty_state = MonitorState(schema_version=1)
    saved_posts, events1 = diff_posts_and_build_events(empty_state, merged, failed_sources=set(), ref_date_ist=ref_date)
    assert len(events1) == 1
    assert events1[0].post_id == "SAC|SAC:01:2027|PC-02"

    # Now a new post code (PC-07) appears under the SAME advertisement SAC:01:2027
    pc7 = PostRecord(
        canonical_id="SAC|SAC:01:2027|PC-07",
        issuing_body="SAC",
        centre_display="SAC Ahmedabad",
        ad_number_raw="SAC:01:2027",
        ad_number_norm="SAC:01:2027",
        post_code_raw="07",
        post_code_norm="PC-07",
        title="Scientist/Engineer 'SC' (Electronics & Telecommunication)",
        opening_date="2027-05-20",
        closing_date="2027-06-12",
        sources=["sac_careers"],
    )
    merged2 = merge_cross_site_posts([sac_pc2, isro_pc2, isro_summary, pc7])
    for p in merged2.values():
        evaluate_post(p, base_profile, set(), ref_date_ist=ref_date)
    state_after_1 = MonitorState(schema_version=1, posts=saved_posts)
    _, events2 = diff_posts_and_build_events(state_after_1, merged2, failed_sources=set(), ref_date_ist=ref_date)
    assert [e.post_id for e in events2] == ["SAC|SAC:01:2027|PC-07"]


def test_deadline_extension_emits_old_and_new_dates(base_profile, ref_date):
    old_p = PostRecord(
        canonical_id="SAC|SAC:01:2027|PC-02",
        issuing_body="SAC",
        centre_display="SAC Ahmedabad",
        ad_number_raw="SAC:01:2027",
        ad_number_norm="SAC:01:2027",
        post_code_raw="02",
        post_code_norm="PC-02",
        title="Scientist/Engineer 'SC' (Electronics & Communication)",
        opening_date="2027-05-20",
        closing_date="2027-06-12",
        sources=["sac_careers"],
    )
    evaluate_post(old_p, base_profile, set(), ref_date_ist=ref_date)
    prev = MonitorState(schema_version=1, posts={old_p.canonical_id: old_p})

    new_p = PostRecord.from_dict(old_p.to_dict())
    new_p.closing_date = "2027-06-19"
    evaluate_post(new_p, base_profile, set(), ref_date_ist=ref_date)

    _, events = diff_posts_and_build_events(prev, {new_p.canonical_id: new_p}, failed_sources=set(), ref_date_ist=ref_date)
    assert len(events) == 1
    assert events[0].event_type == "DEADLINE_EXTENDED"
    assert "12 June 2027" in events[0].change_lines[0]
    assert "19 June 2027" in events[0].change_lines[0]


def test_cosmetic_edits_reordering_banner_renamed_pdf_produce_zero_alerts(base_sources, base_profile, ref_date):
    pdf = make_pdf_bytes(
        [
            "ADVT NO. SAC:01:2027\n"
            "Opening Date: 20.05.2027\n"
            "Last Date: 12.06.2027\n"
            "Post Code 02 - Scientist/Engineer 'SC' (Electronics & Communication)\n"
            "Essential Qualification: B.E./B.Tech in Electronics & Communication Engineering.\n"
        ]
    )
    common = {
        "https://www.isro.gov.in/CurrentOpportunities.html": (FIXTURES_DIR / "isro_current_sample.html").read_text(encoding="utf-8"),
        "https://www.isro.gov.in/Careers.html": (FIXTURES_DIR / "isro_careers_sample.html").read_text(encoding="utf-8"),
        "https://www.isro.gov.in/SACRecruitment2027_1.html": (FIXTURES_DIR / "isro_detail_ece.html").read_text(encoding="utf-8"),
        "https://www.isro.gov.in/media_isro/pdf/SAC_01_2027_Detailed.pdf": pdf,
        "https://careers.sac.gov.in/": (FIXTURES_DIR / "sac_portal_sample.html").read_text(encoding="utf-8"),
    }
    f1 = FakeFetcher(
        {
            **common,
            "https://www.sac.gov.in/careers": (FIXTURES_DIR / "sac_careers_sample.html").read_text(encoding="utf-8"),
            "https://www.sac.gov.in/file/career/Detailed Advt SAC 01 2027.pdf": pdf,
        }
    )
    posts1, _, failed1 = collect_snapshot(base_sources, base_profile, set(), fetcher=f1, ref_date_ist=ref_date, now_iso="2027-06-01T02:47:00Z")
    baseline_state = MonitorState(schema_version=1, posts=posts1)

    # Second run: reordered SAC list, fresh banner, renamed PDF URL with identical content!
    f2 = FakeFetcher(
        {
            **common,
            "https://www.sac.gov.in/careers": (FIXTURES_DIR / "sac_careers_reordered.html").read_text(encoding="utf-8"),
            "https://www.sac.gov.in/file/career/Detailed_Advt_SAC_01_2027_rev2.pdf": pdf,
        }
    )
    posts2, _, failed2 = collect_snapshot(base_sources, base_profile, set(), fetcher=f2, ref_date_ist=ref_date, now_iso="2027-06-02T02:47:00Z")
    _, events = diff_posts_and_build_events(baseline_state, posts2, failed_sources=failed2, ref_date_ist=ref_date)
    assert events == []
