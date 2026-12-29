"""Tests for eligibility rules, GATE labeling, optional toggles, and applied-ID gating."""

from __future__ import annotations

from copy import deepcopy
from datetime import date

from isro_radar.models import DECISION_FLAG, DECISION_OPTIONAL, DECISION_SEND, DECISION_SKIP, PostRecord
from isro_radar.rules import evaluate_post


def _make_post(**kwargs) -> PostRecord:
    defaults = dict(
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
    )
    defaults.update(kwargs)
    return PostRecord(**defaults)


def test_gate_required_is_labeled_explicitly_and_flagged_when_score_unconfirmed(base_profile, ref_date):
    post = _make_post(
        qualification_text="B.E./B.Tech in Electronics & Communication Engineering with minimum 65% marks.",
        gate_route="gate",
        gate_detail="Valid GATE 2027 score in EC is mandatory for shortlisting.",
    )
    evaluate_post(post, base_profile, set(), ref_date_ist=ref_date)
    assert post.decision == DECISION_FLAG
    assert any("GATE" in r for r in post.fit_reasons)
    assert any("GATE" in f for f in post.review_flags)
    assert any("GATE 2027" in q for q in post.quoted_requirements)


def test_uncertain_branch_equivalence_flags_with_exact_quote(base_profile, ref_date):
    post = _make_post(
        title="Scientist/Engineer 'SC' (Electrical & Electronics)",
        qualification_text="B.E./B.Tech in Electrical & Electronics Engineering or equivalent.",
    )
    evaluate_post(post, base_profile, set(), ref_date_ist=ref_date)
    assert post.decision == DECISION_FLAG
    assert any("equivalence" in f.lower() for f in post.review_flags)
    assert any("Electrical & Electronics" in q for q in post.quoted_requirements)


def test_final_year_cutoff_flags_and_quotes_requirement(base_profile, ref_date):
    post = _make_post(
        qualification_text="B.E./B.Tech in Electronics & Communication Engineering.",
        cutoff_date_text="Candidates must possess the prescribed qualification as on the closing date.",
    )
    evaluate_post(post, base_profile, set(), ref_date_ist=ref_date)
    assert post.decision == DECISION_FLAG
    assert any("cutoff" in f.lower() for f in post.review_flags)
    assert any("closing date" in q.lower() for q in post.quoted_requirements)


def test_cgpa_requirement_enforced(base_profile, ref_date):
    post = _make_post(
        qualification_text="B.E./B.Tech in Electronics & Communication Engineering.",
        min_cgpa_or_pct="8.50 CGPA",
    )
    evaluate_post(post, base_profile, set(), ref_date_ist=ref_date)
    assert post.decision == DECISION_SKIP


def test_word_boundary_prevents_ec_matching_mechanical(base_profile, ref_date):
    post = _make_post(
        title="Scientist/Engineer 'SC' (Mechanical)",
        qualification_text="B.E./B.Tech in Mechanical Engineering.",
    )
    evaluate_post(post, base_profile, set(), ref_date_ist=ref_date)
    assert post.decision == DECISION_SKIP


def test_optional_apprenticeship_and_diploma_ta_off_by_default(base_profile, ref_date):
    app = _make_post(canonical_id="SAC|SAC:03:2027|ADVT", title="Graduate Apprentice (Electronics & Communication)", category="apprenticeship")
    ta = _make_post(canonical_id="SAC|SAC:04:2027|ADVT", title="Technical Assistant (Electronics & Communication)", qualification_text="First class Diploma in Electronics & Communication.")
    evaluate_post(app, base_profile, set(), ref_date_ist=ref_date)
    evaluate_post(ta, base_profile, set(), ref_date_ist=ref_date)
    assert app.decision == DECISION_OPTIONAL
    assert ta.decision == DECISION_OPTIONAL

    enabled = deepcopy(base_profile)
    enabled["alerts"]["enable_apprenticeships"] = True
    enabled["alerts"]["enable_diploma_technical_assistant"] = True
    evaluate_post(app, enabled, set(), ref_date_ist=ref_date)
    evaluate_post(ta, enabled, set(), ref_date_ist=ref_date)
    assert app.decision == DECISION_SEND
    assert ta.decision == DECISION_SEND


def test_stage_alerts_require_applied_id_including_post_code_range(base_profile, ref_date):
    interview = _make_post(
        canonical_id="SAC|SAC:01:2026|ADVT|INTERVIEW-abc123",
        ad_number_raw="SAC:01:2026",
        ad_number_norm="SAC:01:2026",
        post_code_raw=None,
        post_code_norm=None,
        title="Schedule for Personal Interview for Scientist/Engineer 'SC', Post Codes 04-11 against Advt No. SAC:01:2026",
        notice_type="interview",
    )
    evaluate_post(interview, base_profile, set(), ref_date_ist=ref_date)
    assert interview.decision == DECISION_SKIP

    # Applied to PC-05 which falls inside "Post Codes 04-11"
    evaluate_post(interview, base_profile, {"SAC|SAC:01:2026|PC-05"}, ref_date_ist=ref_date)
    assert interview.decision == DECISION_SEND

    # Applied to PC-02 which is outside 04-11
    evaluate_post(interview, base_profile, {"SAC|SAC:01:2026|PC-02"}, ref_date_ist=ref_date)
    assert interview.decision == DECISION_SKIP
