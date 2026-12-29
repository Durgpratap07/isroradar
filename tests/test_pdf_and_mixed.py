"""Tests for mixed recruitment PDFs, unreadable/scanned PDFs, and extension date parsing."""

from __future__ import annotations

from datetime import date

from isro_radar.adapters.base import RunContext, expand_pdf_into_records
from isro_radar.models import DECISION_FLAG, DECISION_SEND, DECISION_SKIP, PostRecord
from isro_radar.pdf_parser import parse_pdf_bytes
from isro_radar.rules import evaluate_post
from tests.conftest import FakeFetcher, make_blank_scanned_pdf_bytes, make_pdf_bytes


def test_mixed_pdf_keeps_ece_post_and_skips_unrelated_pg_and_experienced(base_profile, ref_date):
    pdf_bytes = make_pdf_bytes(
        [
            "ADVT NO. SAC:02:2027\n"
            "Opening Date: 25.05.2027\n"
            "Last Date: 20.06.2027\n\n"
            "Post Code 01 - Scientist/Engineer 'SC' (Mechanical)\n"
            "Essential Qualification: B.E./B.Tech in Mechanical Engineering with minimum 65% marks.\n"
            "Vacancies: 3\n"
            "Selection: Written test.\n\n"
            "Post Code 02 - Scientist/Engineer 'SC' (Electronics & Communication)\n"
            "Essential Qualification: B.E./B.Tech in Electronics & Communication Engineering with minimum 65% marks.\n"
            "Experience: No prior experience required.\n"
            "Vacancies: 5\n"
            "Selection: Computer Based Test.\n\n"
            "Post Code 03 - Scientist/Engineer 'SC' (RF Systems - Electronics & Communication)\n"
            "Essential Qualification: M.E./M.Tech in RF and Microwave Engineering.\n"
            "Vacancies: 2\n\n"
            "Post Code 04 - Scientist/Engineer 'SD' (Electronics & Communication)\n"
            "Essential Qualification: B.E./B.Tech in Electronics & Communication Engineering.\n"
            "Experience: Minimum 4 years post-qualification experience required.\n"
            "Vacancies: 1\n"
        ]
    )
    parsed = parse_pdf_bytes(pdf_bytes)
    assert parsed.ok is True
    assert parsed.unreadable is False
    assert len(parsed.sections) == 4

    base_rec = PostRecord(
        canonical_id="SAC|SAC:02:2027|ADVT",
        issuing_body="SAC",
        centre_display="SAC Ahmedabad",
        ad_number_raw="SAC:02:2027",
        ad_number_norm="SAC:02:2027",
        title="SAC:02:2027 Mixed Scientist Recruitment",
        notice_url="https://www.sac.gov.in/careers",
        sources=["sac_careers"],
    )
    ctx = RunContext(fetcher=FakeFetcher({}), ref_date_ist=ref_date, now_utc_iso="2027-06-01T02:47:00Z", http_cfg={}, applied_ids=set())
    records = expand_pdf_into_records(parsed_pdf=parsed, pdf_url="https://www.sac.gov.in/file/career/mixed.pdf", base_record=base_rec, source_id="sac_careers", ctx=ctx)

    by_pc = {}
    for rec in records:
        if rec.post_code_norm:
            evaluate_post(rec, base_profile, set(), ref_date_ist=ref_date)
            by_pc[rec.post_code_norm] = rec

    assert by_pc["PC-01"].decision == DECISION_SKIP  # Mechanical
    assert by_pc["PC-02"].decision == DECISION_SEND  # ECE fresher UG!
    assert by_pc["PC-02"].gate_route == "written_test"
    assert by_pc["PC-02"].vacancies == 5
    assert by_pc["PC-03"].decision == DECISION_SKIP  # M.Tech compulsory
    assert by_pc["PC-04"].decision == DECISION_SKIP  # Senior SD / 4 yrs exp


def test_unreadable_scanned_and_corrupt_pdfs_flag_for_review(base_profile, ref_date):
    scanned = parse_pdf_bytes(make_blank_scanned_pdf_bytes())
    assert scanned.unreadable is True
    assert "scanned" in (scanned.unreadable_reason or "").lower()

    corrupt = parse_pdf_bytes(b"%PDF-1.4\nnot-a-real-pdf")
    assert corrupt.unreadable is True

    rec = PostRecord(
        canonical_id="SAC|SAC:05:2027|ADVT",
        issuing_body="SAC",
        centre_display="SAC Ahmedabad",
        ad_number_raw="SAC:05:2027",
        ad_number_norm="SAC:05:2027",
        title="Recruitment to Scientist/Engineer 'SC' (Electronics)",
        closing_date="2027-06-25",
        pdf_unreadable=True,
        pdf_unreadable_reason=scanned.unreadable_reason,
    )
    evaluate_post(rec, base_profile, set(), ref_date_ist=ref_date)
    assert rec.decision == DECISION_FLAG
    assert any("unreadable" in f.lower() for f in rec.review_flags)


def test_extension_pdf_extracts_new_closing_date():
    pdf = make_pdf_bytes(
        [
            "CORRIGENDUM / EXTENSION NOTICE\n"
            "With reference to Advt. No. SAC:01:2027 dated 20.05.2027, the last date for submission "
            "of online applications is extended up to 19 June 2027.\n"
            "All other terms remain unchanged.\n"
        ]
    )
    parsed = parse_pdf_bytes(pdf)
    assert parsed.extended_closing_date == "2027-06-19"
    assert parsed.closing_date == "2027-06-19"
