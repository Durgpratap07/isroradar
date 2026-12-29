"""Per-post eligibility, lifecycle (IST), optional toggles, and applied-ID rules."""

from __future__ import annotations

from datetime import date
import re
from typing import Any

from isro_radar.models import (
    DECISION_FLAG,
    DECISION_OPTIONAL,
    DECISION_SEND,
    DECISION_SKIP,
    PHASE_CANCELLED,
    PHASE_CLOSED,
    PHASE_OPEN,
    PHASE_STAGE_UPDATE,
    PHASE_UNKNOWN,
    PHASE_UPCOMING,
    PostRecord,
)
from isro_radar.normalize import (
    clean_whitespace,
    extract_post_codes,
    normalize_ad_number,
    normalize_post_code,
    today_ist,
)
from isro_radar.pdf_parser import extract_gate_info


_STAGE_NOTICE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\badmit\s+card\b|\bcall\s+letter\b|\bhall\s+ticket\b", re.I), "admit_card"),
    (re.compile(r"\banswer\s+key\b|\bobjection\s+management\b", re.I), "answer_key"),
    (re.compile(r"\bshort\s*list(?:ed|ing)?\b|\bscreened\s+in\b|\bempaneled\b|\bempanelled\b", re.I), "shortlist"),
    (re.compile(r"\binterview\b|\bpersonal\s+interview\b", re.I), "interview"),
    (re.compile(r"\bfinal\s+results?\b|\bselection\s+results?\b|\bselection\s+panel\b|\bresults?\s+for\b|\brevised\s+results?\b|\bupdated\s+results?\b|\bno\s+candidates\s+are\s+qualified\b", re.I), "result"),
    (re.compile(r"\bskill\s+test\b|\bcomputer\s+based\s+test\b|\bcbt\s+(?:is\s+)?scheduled\b|\bwritten\s+test\b|\bdemo\s+test\b|\bdocument\s+verification\b", re.I), "exam"),
]

_CANCELLATION_RE = re.compile(
    r"\b(?:cancellation|cancelled|canceled|withdrawn|corrigendum.*cancel|postponed\s+indefinitely)\b",
    re.I,
)
_EXTENSION_RE = re.compile(r"\b(?:extension|extended|last\s+date\s+revised|revised\s+last\s+date)\b", re.I)
_CORRIGENDUM_RE = re.compile(r"\b(?:corrigendum|addendum|amendment|revised\s+qualification|modified)\b", re.I)
_SYLLABUS_RE = re.compile(r"\bupdated\s+syllabus|\bsyllabus\b", re.I)

_APPRENTICE_RE = re.compile(r"\bapprentice(?:ship|s)?\b", re.I)
_TECH_ASSISTANT_RE = re.compile(r"\btechnical\s+assistant\b", re.I)
_DIPLOMA_ONLY_RE = re.compile(r"\bfirst\s+class\s+diploma\b|\bdiploma\s+in\s+(?:engineering|electronics)", re.I)

# Clearly unrelated roles/disciplines (never skip a mixed posting solely because one word appears alongside ECE!)
_NON_TECH_ROLE_RE = re.compile(
    r"\b(?:cook|fireman|light\s+vehicle\s+driver|heavy\s+vehicle\s+driver|lvd|hvd|scd-a|driver|"
    r"catering\s+(?:attendant|supervisor)|medical\s+officer|pharmacist|nurse|radiographer|"
    r"junior\s+translation\s+officer|\bjto\b|hindi\s+typist|assistant\s*\(rajbhasha\)|"
    r"upper\s+division\s+clerk|\budc\b|lower\s+division\s+clerk|\bldc\b|stenographer|"
    r"junior\s+personal\s+assistant|\bjpa\b|accounts\s+officer|library\s+assistant|"
    r"legal\s+consultant|director|controller|deputation\s+basis|teacher|pgt|tgt|prt|"
    r"sub\s+officer|technician\s*['‘\"]?b['’\"]?|draughtsman\s*['‘\"]?b['’\"]?)\b",
    re.I,
)

_UNRELATED_BRANCHES_RE = re.compile(
    r"\b(?:mechanical|civil|chemical|metallurg(?:y|ical)|aerospace|automobile|production|"
    r"computer\s+science|information\s+technology|agriculture|architecture|polymer|biotech|"
    r"atmospheric\s+science|oceanography|geology|chemistry|mathematics|microbiology|"
    r"refrigeration|air\s+conditioning|machinist|fitter|welder|carpenter|plumber|turner)\b",
    re.I,
)

# Expressly accepted ECE patterns (word-boundary safe so 'ec' never hits 'mechanical'/'technical'!)
_ECE_EXACT_RE = re.compile(
    r"\b(?:electronics\s*(?:&|and)\s*communication(?:s)?|"
    r"electronics\s*(?:&|and)\s*telecommunication(?:s)?|"
    r"electronics\s*(?:&|and)\s*comm\.?|"
    r"electronic\s*(?:&|and)\s*communication|"
    r"e\s*&\s*tc|e\.c\.e\.?|ece)\b",
    re.I,
)

# Uncertain / allied disciplines requiring manual equivalence review
_UNCERTAIN_ELEC_RE = re.compile(
    r"\b(?:electrical\s*(?:&|and)\s*electronics|\beee\b|"
    r"electronics\s*(?:&|and)\s*instrumentation|"
    r"applied\s+electronics|"
    r"electronics\s+engineering|"
    r"electronics\s+discipline|"
    r"electronics)\b",
    re.I,
)

_PG_COMPULSORY_RE = re.compile(
    r"\b(?:m\.?\s*e\.?|m\.?\s*tech\.?|m\.?\s*sc\.?|ph\.?\s*d\.?|post\s*graduate|master['’]?s\s+degree)\b",
    re.I,
)
_UG_ACCEPTED_RE = re.compile(
    r"\b(?:b\.?\s*e\.?|b\.?\s*tech\.?|bachelor['’]?s\s+degree\s+in\s+engineering|b\.?\s*sc\.?\s*\(?eng)\b",
    re.I,
)

_EXPERIENCE_REQUIRED_RE = re.compile(
    r"\b(?:minimum\s+(?:of\s+)?(\d+)\s*(?:\+\s*)?years?|(\d+)\s*(?:\+\s*)?years?['’]?\s*(?:of\s+)?(?:post[- ]?qualification|relevant|essential|hands[- ]on|industrial|research)?\s*experience|experience\s*(?:of|required)\s*[:\-]?\s*(\d+)\s*years?)\b",
    re.I,
)
_FRESHER_OK_RE = re.compile(r"\bno\s+(?:prior\s+)?experience\s+(?:is\s+)?required|\bfreshers?\s+(?:can|may|are\s+eligible)\b|\bnil\s+experience\b", re.I)

_SENIOR_ROLE_RE = re.compile(r"\bscientist\s*/\s*engineer\s*['‘\"]?s[defg]['’\"]?\b|\bprincipal\s+scientist\b|\bgroup\s+director\b", re.I)
_CUTOFF_UNCLEAR_RE = re.compile(
    r"\b(?:as\s+on\s+the\s+closing\s+date|on\s+or\s+before|must\s+possess|final\s+result|final\s+year|result\s+awaited|appearing\s+candidates|degree\s+completion|provisional\s+degree)\b",
    re.I,
)
_FINAL_YEAR_EXPLICIT_OK_RE = re.compile(
    r"\bfinal\s+year\s+(?:students?|candidates?)\s+(?:are\s+)?eligible|\bappearing\s+in\s+final\s+semester\s+(?:are\s+)?eligible\b",
    re.I,
)


def classify_notice_type(text: str, *, is_cancelled: bool = False) -> str:
    if is_cancelled or _CANCELLATION_RE.search(text):
        return "cancellation"
    if _EXTENSION_RE.search(text):
        return "extension"
    for pat, ntype in _STAGE_NOTICE_PATTERNS:
        if pat.search(text):
            return ntype
    if _CORRIGENDUM_RE.search(text):
        return "corrigendum"
    if _SYLLABUS_RE.search(text):
        return "syllabus"
    return "announcement"


def is_stage_notice(notice_type: str) -> bool:
    return notice_type in {"exam", "admit_card", "interview", "shortlist", "result", "answer_key", "syllabus"}


def matches_applied_posts(post: PostRecord, applied_ids: set[str]) -> bool:
    if not applied_ids:
        return False
    norm_applied = {a.strip().upper() for a in applied_ids if a and a.strip()}
    candidates = {post.canonical_id.upper()}
    if post.ad_number_norm:
        candidates.add(post.ad_number_norm.upper())
        candidates.add(f"{post.issuing_body.upper()}|{post.ad_number_norm.upper()}")
        if post.post_code_norm:
            candidates.add(f"{post.ad_number_norm.upper()}|{post.post_code_norm.upper()}")
    # Also normalize user-entered raw ad numbers or post codes conservatively (including range notices like "Post Codes 04-11")
    mentioned_pcs = set(extract_post_codes(post.title))
    if post.post_code_norm:
        mentioned_pcs.add(post.post_code_norm)
    for raw in list(norm_applied):
        if raw in candidates:
            return True
        parts = [p.strip() for p in raw.split("|")]
        if len(parts) == 3:
            body_a, ad_n, pc_n = parts[0], normalize_ad_number(parts[1]), normalize_post_code(parts[2])
            if post.issuing_body.upper() == body_a and ad_n and post.ad_number_norm == ad_n and pc_n in mentioned_pcs:
                return True
        elif len(parts) == 2:
            ad_n = normalize_ad_number(parts[0])
            pc_n = normalize_post_code(parts[1])
            if ad_n and pc_n and post.ad_number_norm == ad_n and pc_n in mentioned_pcs:
                return True
        else:
            ad_n = normalize_ad_number(raw)
            if ad_n and post.ad_number_norm and ad_n == post.ad_number_norm:
                return True
    return False


def compute_lifecycle_phase(post: PostRecord, *, ref_date_ist: date) -> str:
    if post.is_cancelled or post.notice_type == "cancellation":
        return PHASE_CANCELLED
    if is_stage_notice(post.notice_type):
        return PHASE_STAGE_UPDATE
    if post.closing_date:
        try:
            closing = date.fromisoformat(post.closing_date)
            if closing < ref_date_ist:
                # Strictly override stale "Open" labels on ISRO/SAC pages!
                return PHASE_CLOSED
        except ValueError:
            pass
    if post.opening_date:
        try:
            opening = date.fromisoformat(post.opening_date)
            if opening > ref_date_ist:
                return PHASE_UPCOMING
            return PHASE_OPEN
        except ValueError:
            pass
    if post.closing_date:
        return PHASE_OPEN
    return PHASE_UNKNOWN


def _matches_profile_branch(text: str, profile: dict[str, Any]) -> bool:
    if _ECE_EXACT_RE.search(text):
        return True
    for alias in profile.get("branch_aliases") or []:
        alias_clean = clean_whitespace(alias)
        if not alias_clean:
            continue
        pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(alias_clean)}(?![A-Za-z0-9])", re.I)
        if pat.search(text):
            return True
    return False


def _extract_min_experience_years(text: str) -> int | None:
    if not text or _FRESHER_OK_RE.search(text):
        return 0
    years: list[int] = []
    for m in _EXPERIENCE_REQUIRED_RE.finditer(text):
        for g in m.groups():
            if g and g.isdigit():
                years.append(int(g))
    return max(years) if years else None


def _check_min_cgpa(post: PostRecord, profile: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return (skip_reason, flag_reason) if an explicit CGPA/percentage threshold exceeds profile."""
    raw = post.min_cgpa_or_pct
    if not raw:
        return None, None
    user_cgpa = profile.get("cgpa")
    if user_cgpa is None:
        return None, None
    cgpa_m = re.search(r"(\d\.\d{1,2})\s*(?:/\s*10)?", raw)
    if "cgpa" in raw.lower() and cgpa_m:
        req = float(cgpa_m.group(1))
        if user_cgpa < req:
            return f"Requires minimum CGPA {req:.2f} (profile has {user_cgpa:.2f}/10)", None
        return None, None
    pct_m = re.search(r"(\d{2}(?:\.\d{1,2})?)\s*%", raw)
    if pct_m:
        req_pct = float(pct_m.group(1))
        # Do not assume exact CGPA-to-% conversion formula above ~70%; flag borderline!
        approx_pct = user_cgpa * 10.0
        if req_pct > approx_pct + 2.0:
            return f"Requires minimum {req_pct:g}% marks (profile CGPA {user_cgpa:.2f}/10)", None
        if req_pct > 72.0:
            return None, f"Check percentage equivalence: notice states '{raw}' (profile CGPA {user_cgpa:.2f}/10)"
    return None, None


def _quote_matching_line(text: str, pattern: re.Pattern[str]) -> str | None:
    if not text:
        return None
    m = pattern.search(text)
    if not m:
        return None
    start = max(0, m.start() - 40)
    end = min(len(text), m.end() + 140)
    snippet = clean_whitespace(text[start:end])
    return snippet[:240]


def evaluate_post(
    post: PostRecord,
    profile: dict[str, Any],
    applied_ids: set[str],
    *,
    ref_date_ist: date | None = None,
) -> PostRecord:
    """Classify a single post code independently according to profile & build-guide rules."""
    today = ref_date_ist or today_ist()
    post.fit_reasons = []
    post.review_flags = []
    post.quoted_requirements = []
    post.skip_reasons = []

    alerts_cfg = profile.get("alerts") or {}
    enable_ta = bool(alerts_cfg.get("enable_diploma_technical_assistant", False))
    enable_app = bool(alerts_cfg.get("enable_apprenticeships", False))

    combined_title = clean_whitespace(f"{post.title} {post.role_summary or ''} {post.discipline or ''}")
    combined_full = clean_whitespace(
        f"{combined_title} {post.qualification_text or ''} {post.experience_text or ''} "
        f"{post.gate_detail or ''} {post.cutoff_date_text or ''} {post.raw_snippet or ''}"
    )

    if post.notice_type == "announcement":
        post.notice_type = classify_notice_type(combined_title or combined_full, is_cancelled=post.is_cancelled)
    if post.notice_type == "cancellation":
        post.is_cancelled = True

    post.lifecycle_phase = compute_lifecycle_phase(post, ref_date_ist=today)

    # Extract GATE info if not already populated
    if post.gate_route is None and combined_full:
        post.gate_route, post.gate_detail = extract_gate_info(combined_full)

    # 1. Stage updates (exam, admit card, interview, shortlist, result, answer key, syllabus)
    #    STRICTLY require matching ID in applied_posts.json!
    if is_stage_notice(post.notice_type):
        post.category = "stage_update"
        if matches_applied_posts(post, applied_ids):
            post.decision = DECISION_SEND
            post.fit_reasons.append(f"Matched applied post ID for {post.notice_type.replace('_', ' ')} update")
        else:
            post.decision = DECISION_SKIP
            post.skip_reasons.append(
                f"{post.notice_type.replace('_', ' ').title()} alert requires post ID in applied_posts.json"
            )
        return post

    # 2. Cancellations: alert if applied OR if relevant ECE / Scientist-SC post
    if post.is_cancelled:
        if matches_applied_posts(post, applied_ids):
            post.decision = DECISION_SEND
            post.fit_reasons.append("Cancellation notice for applied post")
            return post
        if _NON_TECH_ROLE_RE.search(combined_title) and not _matches_profile_branch(combined_title, profile):
            post.decision = DECISION_SKIP
            post.skip_reasons.append("Cancelled unrelated/non-ECE role")
            return post
        if _matches_profile_branch(combined_full, profile) or re.search(r"scientist\s*/\s*engineer", combined_title, re.I):
            post.decision = DECISION_SEND
            post.fit_reasons.append("Official cancellation notice for potentially relevant recruitment")
            return post
        post.decision = DECISION_SKIP
        post.skip_reasons.append("Cancelled unrelated post")
        return post

    # 3. Closed / expired posts (strict IST date check!) and undated legacy archive rows
    if post.source_status_label == "legacy_archive" and not post.closing_date:
        post.lifecycle_phase = PHASE_CLOSED
        post.decision = DECISION_SKIP
        post.skip_reasons.append("Undated legacy archive entry from historical tab (>= 2 years old)")
        return post
    if post.lifecycle_phase == PHASE_CLOSED:
        post.decision = DECISION_SKIP
        post.skip_reasons.append(f"Expired/closed as of IST date {today.isoformat()} (closing_date={post.closing_date})")
        return post

    # 4. Optional categories (apprenticeships & diploma Technical Assistant) — OFF by default
    if _APPRENTICE_RE.search(combined_title) or post.category == "apprenticeship":
        post.category = "apprenticeship"
        post.optional_kind = "apprenticeship"
        if not enable_app:
            post.decision = DECISION_OPTIONAL
            post.skip_reasons.append("Apprenticeship alerts disabled by default")
            return post
        if _matches_profile_branch(combined_full, profile) or _UNCERTAIN_ELEC_RE.search(combined_full):
            post.decision = DECISION_SEND if _matches_profile_branch(combined_full, profile) else DECISION_FLAG
            post.fit_reasons.append("Apprenticeship alerts enabled; matches electronics/ECE")
            return post
        post.decision = DECISION_SKIP
        post.skip_reasons.append("Apprenticeship does not mention ECE/electronics")
        return post

    if (_TECH_ASSISTANT_RE.search(combined_title) and (_DIPLOMA_ONLY_RE.search(combined_full) or not re.search(r"scientist\s*/\s*engineer", combined_title, re.I))) or post.category == "diploma_technical_assistant":
        post.category = "diploma_technical_assistant"
        post.optional_kind = "diploma_technical_assistant"
        if not enable_ta:
            post.decision = DECISION_OPTIONAL
            post.skip_reasons.append("Diploma Technical Assistant alerts disabled by default")
            return post
        if _matches_profile_branch(combined_full, profile) or _UNCERTAIN_ELEC_RE.search(combined_full):
            post.decision = DECISION_SEND if _matches_profile_branch(combined_full, profile) else DECISION_FLAG
            post.fit_reasons.append("Diploma Technical Assistant alerts enabled; matches electronics/ECE")
            return post
        post.decision = DECISION_SKIP
        post.skip_reasons.append("Technical Assistant post does not mention ECE/electronics")
        return post

    # 5. Unreadable PDF on a recruitment notice not already excluded as unrelated by title
    if post.pdf_unreadable:
        if _NON_TECH_ROLE_RE.search(combined_title) and not re.search(r"scientist\s*/\s*engineer", combined_title, re.I):
            post.decision = DECISION_SKIP
            post.skip_reasons.append("Unreadable PDF appears to be non-engineering/unrelated role from title")
            return post
        post.decision = DECISION_FLAG
        post.review_flags.append(f"Unreadable PDF: {post.pdf_unreadable_reason or 'text could not be extracted'}")
        if post.title:
            post.quoted_requirements.append(post.title[:220])
        return post

    # 6. Exclude senior grades (Scientist SD/SE/SF/SG) when this specific post is senior-only
    if post.post_code_norm and _SENIOR_ROLE_RE.search(combined_title) and not re.search(r"scientist\s*/\s*engineer\s*['‘\"]?sc['’\"]?", combined_title, re.I):
        post.decision = DECISION_SKIP
        post.skip_reasons.append("Senior grade (SD/SE/SF/SG) outside entry-level fresher scope")
        return post

    # 7. Exclude unrelated non-tech roles (when post has no Scientist/Engineer SC indicator)
    if _NON_TECH_ROLE_RE.search(combined_title) and not re.search(r"scientist\s*/\s*engineer", combined_title, re.I) and not _matches_profile_branch(combined_title, profile):
        post.decision = DECISION_SKIP
        post.skip_reasons.append("Unrelated role/trade for BE ECE profile")
        return post

    # 8. Branch matching for this individual post
    branch_text = clean_whitespace(f"{post.discipline or ''} {post.qualification_text or ''} {post.title} {post.role_summary or ''}")
    ece_match = _matches_profile_branch(branch_text, profile)
    uncertain_elec = bool(_UNCERTAIN_ELEC_RE.search(branch_text))
    unrelated_branch = bool(_UNRELATED_BRANCHES_RE.search(branch_text))

    # Avoid false positive when a mixed ad-level summary lists "Mechanical / Civil / Electronics"
    if not ece_match and not uncertain_elec:
        if unrelated_branch:
            post.decision = DECISION_SKIP
            post.skip_reasons.append("Branch does not include ECE or related electronics discipline")
            return post
        # Broad advertisement-level announcement (e.g. "Scientist/Engineer 'SC' recruitment" without discipline yet)
        if re.search(r"scientist\s*/\s*engineer\s*['‘\"]?s[cd]['’\"]?", combined_title, re.I):
            post.decision = DECISION_FLAG
            post.review_flags.append("Scientist/Engineer announcement without confirmed discipline list — inspect official notice/PDF")
            post.quoted_requirements.append(combined_title[:220])
            return post
        post.decision = DECISION_SKIP
        post.skip_reasons.append("Does not expressly match BE ECE or entry-level Scientist/Engineer SC")
        return post

    # 9. Compulsory postgraduate check (M.E./M.Tech/M.Sc/Ph.D without B.E./B.Tech option)
    qual_for_check = clean_whitespace(f"{post.qualification_text or ''} {post.role_summary or ''} {post.title}")
    if _PG_COMPULSORY_RE.search(qual_for_check) and not _UG_ACCEPTED_RE.search(qual_for_check):
        # Also ignore "M.Tech desirable" when not marked essential
        if not re.search(r"\b(?:desirable|preferred|added\s+advantage)\b", qual_for_check, re.I):
            post.decision = DECISION_SKIP
            post.skip_reasons.append("Requires compulsory postgraduate degree (M.E./M.Tech/M.Sc/Ph.D)")
            return post

    # 10. Mandatory experience check (fresher profile = 0 yrs)
    exp_text = clean_whitespace(f"{post.experience_text or ''} {post.qualification_text or ''} {post.raw_snippet or ''}")
    min_years = _extract_min_experience_years(exp_text)
    if min_years is not None and min_years >= 1:
        post.decision = DECISION_SKIP
        post.skip_reasons.append(f"Requires {min_years}+ year(s) mandatory experience (profile is fresher)")
        return post

    # 11. Explicit CGPA / % check
    cgpa_skip, cgpa_flag = _check_min_cgpa(post, profile)
    if cgpa_skip:
        post.decision = DECISION_SKIP
        post.skip_reasons.append(cgpa_skip)
        return post
    if cgpa_flag:
        post.review_flags.append(cgpa_flag)

    # 12. Label GATE explicitly & flag missing/ambiguous GATE details
    if post.gate_route == "gate":
        post.fit_reasons.append("GATE route: Valid GATE score required (your GATE score is unconfirmed)")
        if post.gate_detail and not re.search(r"202[4-7]|score|cutoff|valid", post.gate_detail, re.I):
            post.review_flags.append("GATE requirement details (year/cutoff) are unclear")
            post.quoted_requirements.append(post.gate_detail[:220])
        elif profile.get("valid_gate_score") is None:
            post.review_flags.append("GATE required; valid GATE score in profile is unconfirmed")
            if post.gate_detail:
                post.quoted_requirements.append(post.gate_detail[:220])
    elif post.gate_route == "both":
        post.fit_reasons.append("Both written-test and GATE routes mentioned — verify your applicable route")
        if post.gate_detail:
            post.quoted_requirements.append(post.gate_detail[:220])
    elif post.gate_route == "written_test":
        post.fit_reasons.append("Written test / CBT route (no GATE requirement stated)")
    else:
        post.fit_reasons.append("Selection route (written test vs GATE): Not specified in parsed notice")

    # 13. Check graduation date / final-result cutoff for graduating 2027 profile
    cutoff_source = post.cutoff_date_text or post.qualification_text or post.raw_snippet or ""
    if profile.get("exact_graduation_date") is None and cutoff_source and _CUTOFF_UNCLEAR_RE.search(cutoff_source):
        if not _FINAL_YEAR_EXPLICIT_OK_RE.search(cutoff_source):
            quote_txt = post.cutoff_date_text or _quote_matching_line(cutoff_source, _CUTOFF_UNCLEAR_RE)
            post.review_flags.append("Check whether your final result must be available by the cutoff (graduation date unconfirmed)")
            if quote_txt and quote_txt not in post.quoted_requirements:
                post.quoted_requirements.append(quote_txt[:220])

    # 14. Branch equivalence confidence
    if ece_match:
        post.fit_reasons.insert(0, "Matches BE ECE (expressly accepted)")
    else:
        post.review_flags.append("Uncertain branch equivalence — does not expressly list ECE")
        quote_txt = post.qualification_text or _quote_matching_line(branch_text, _UNCERTAIN_ELEC_RE)
        if quote_txt and quote_txt not in post.quoted_requirements:
            post.quoted_requirements.append(quote_txt[:220])

    # 15. Final decision
    if post.issuing_body == "SAC":
        post.fit_reasons.append("Preferred centre: SAC Ahmedabad")

    if post.review_flags:
        post.decision = DECISION_FLAG
    else:
        post.decision = DECISION_SEND
    return post
