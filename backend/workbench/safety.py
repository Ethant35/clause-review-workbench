"""Conservative scope checks, not a general legal-language parser.

A lexical match is not an affirmative proposition when negation, an unresolved
reference, or mixed scope changes its meaning. Such cases require human review.
"""
import regex

EXTRACTION_REVISION = 6
REVIEW_REVISION = 6
LEGACY_WARNING = "Historical review: not verified by current extraction or analysis checks. Use the retained original to create a new review; existing results and decisions are preserved."


def search(pattern, text):
    return bool(regex.search(pattern, text, regex.I | regex.S, timeout=0.025))


def assignment_prohibition(text):
    """Recognize complete consent prohibitions, not a substring in a permission."""
    sentences = [s.strip() for s in regex.split(r"[.;]\s*", text) if s.strip()]
    core = r"neither party may assign this (?:agreement|contract) without (?:the )?other party(?:'s)? (?:prior )?written consent"
    repeat = r"assignment is prohibited without (?:prior )?(?:written )?consent"
    return bool(sentences and regex.fullmatch(core, sentences[0], regex.I) and
                all(regex.fullmatch(repeat, s, regex.I) for s in sentences[1:]))


def context_reason(rule_id, text, *, adverse_match=False):
    """Return a reason to abstain; never infer the opposite legal conclusion."""
    if rule_id == "termination-convenience" and search(
        r"\b(?:neither party|no party|may not|shall not|must not|cannot|no right to)\b.{0,80}\bterminat"
        r"|\bterminat\w*.{0,100}\bonly (?:for|if|upon)\b", text
    ):
        return "A negated or conditional termination right does not establish an unrestricted right to terminate."
    obligation_text = text
    if rule_id == "indemnification" and adverse_match and search(r"\bobligations (?:are|shall be) uncapped\b", text):
        # An affirmative uncapped obligation remains an adverse finding when a
        # second phrase confirms that the liability cap does not apply.
        obligation_text = regex.sub(r"\bnot subject to\b", "", text, flags=regex.I)
    if search(r"\b(?:not (?:required|obliged|obligated|subject to|limited to)|need not|does not require|do not require)\b", obligation_text):
        return "A negated obligation or limit changes the scope of the matched words."
    if search(r"\b(?:subject to|except (?:as|under|for)|notwithstanding|as (?:provided|defined) in)\s+(?:the\s+)?(?:section|schedule|exhibit|appendix|clause)\b", text):
        return "A cross-reference or qualification needs resolution against the complete agreement."
    if search(r"\b(?:except as otherwise|unless otherwise|subject to separate|including but not limited to|any other breach)\b", text):
        return "An open-ended qualification prevents a narrow conclusion."
    if rule_id == "liability-cap" and search(r"\bindemn", text):
        return "The same block combines a liability cap with indemnity scope; review the allocation together."
    # A prohibition of unfavorable conduct is not permission for that conduct.
    if adverse_match and search(r"\b(?:neither party|no party|shall not|must not|is prohibited|may not)\b", text):
        if rule_id == "assignment" and assignment_prohibition(text):
            return None
        if rule_id == "automatic-renewal" and search(r"customer may not (?:cancel|opt out)", text):
            return None  # directly prohibits the customer's opt-out, a configured adverse condition
        return "The matched adverse words occur with a prohibition; permission and scope are unresolved."
    if rule_id == "automatic-renewal" and search(r"\b(?:may not|shall not|must not|neither party)\b", text):
        return "Negation prevents confirming a renewal opt-out."
    return None


def renewal_supported(text):
    """Tie notice to nonrenewal, not an unrelated deadline in the same block."""
    if search(r"(?:does not renew automatically|(?:no|without) automatic renewal)", text):
        # Do not let one acceptable sentence mask a contradictory second sentence.
        rest = regex.sub(r"(?:does not renew automatically|(?:no|without) automatic renewal)", "", text, flags=regex.I)
        return not search(r"renew(?:s|ed)? automatically|automatic(?:ally)? renew", rest)
    return search(r"(?:either|each) party (?:may (?:give|deliver|provide)|gives?|delivers?|provides?) (?:written )?notice of non.?renewal (?:at least )?(?:30|60) days before (?:the )?(?:term|agreement) (?:ends|expires)", text)


def review_view(review):
    """Derive status at read/export time; preserve historical stored decisions."""
    current = (review.get("review_revision") == REVIEW_REVISION and
               review.get("extraction_revision") == EXTRACTION_REVISION)
    rules = {r["id"]: r for r in review.get("playbook_snapshot", {}).get("rules", [])}
    issues = []
    for issue in review["issues"]:
        rule = rules.get(issue["rule_id"], {})
        issues.append({**issue, "playbook_guidance": {
            "acceptable_alternatives": rule.get("acceptable_alternatives", []),
            "fallback_language": rule.get("fallback_language"),
        }})
    warnings = list(review.get("source_warnings") or [])
    if review.get("source_visual_check", {}).get("status") == "CONFIRMED":
        warnings.append("The reviewer confirmed a visual source comparison. OCR was not performed; this confirmation is not an automated completeness check.")
    return {**review, "issues": issues, "source_warnings": warnings,
            "verification_status": "CURRENT_CHECKS" if current else "HISTORICAL_UNVERIFIED",
            "verification_warning": None if current else (LEGACY_WARNING if review.get("extraction_revision") != EXTRACTION_REVISION else "Historical review: not verified by current recognition and clause-interaction checks. Run a new review to apply current checks; saved results and decisions remain unchanged.")}


def visual_check_current(document):
    check = document.get("visual_check") or {}
    if check.get("status") == "NOT_REQUIRED":
        return True
    return (check.get("status") == "CONFIRMED" and
            check.get("original_sha256") == document.get("sha256") and
            check.get("extraction_revision") == EXTRACTION_REVISION and
            check.get("manifest_sha256") == check.get("confirmed_manifest_sha256"))


# Termination-for-convenience recognition. A right qualifies only when the same
# sentence (or list item) grants it without a trigger such as breach,
# insolvency, change of control, expiry or mutual consent, and either says it
# needs no cause or ties it to a stated notice period. This locates language;
# it does not judge whether the right is acceptable.
_TC_RIGHT = (r"\b(?:may|can|(?:shall |will )?be entitled|is entitled|"
             r"(?:has|have|shall have|will have|reserves|retains)(?: the)?(?: absolute| unilateral| sole)? (?:right|option|ability))"
             r"\b[^.;]{0,80}?\b(?:terminate|cancel)\b"
             r"|\b(?:may (?:also )?be|shall be|is|will be|can be) (?:terminated|terminable|cancell?ed)\b"
             r"|\bterminat(?:ed|ion) by (?:either|each|any|a) party\b")
_TC_DESIRE = r"\b(?:desires?|wish(?:es)?|elects?|chooses?|decides?) to terminate\b|\b(?:either|each) party informs?\b[^.;]{0,80}\bnotice of termination\b"
_TC_PRIOR_CONDITION = r"\b(?:if|in the event|upon the occurrence|should|in case|where)\b"
_TC_TRIGGER = (r"\b(?:if|in the event|upon the occurrence|breach\w*|default\w*|insolv\w*|bankrupt\w*|fails?|failure|"
               r"violat\w*|change (?:of|in) control|force majeure|non.?renewal|ceases?|cessation|dissol\w*|liquidat\w*|receiver\w*|"
               r"mutual(?:ly)?|consent|agreement of (?:the|both) parties|written agreement)\b"
               r"|\b(?:upon|at|on) (?:the )?(?:expiration|expiry|end) of\b")
_TC_NO_CAUSE = (r"\b(?:without cause|with or without cause|for (?:any|no) reason|for any reason or no reason|"
                r"for (?:its |their )?convenience|at will|non.?cause|in (?:its|their) (?:sole|absolute) discretion|"
                r"without (?:the payment of )?(?:any )?penalty|at any time|at all times)\b")
_TC_NOTICE_PERIOD = r"\b(?:days?|months?|weeks?)\b[^.;]{0,40}?\bnotice\b|\bnotice\b[^.;]{0,20}?\b(?:days?|months?|weeks?)\b"
_TC_LIST_ITEM = r"\(\s*(?:[a-z]|[ivx]+|\d+)\s*\)"
TC_EXPLICIT = r"terminat\w*.{0,80}\bconvenience\b|\bconvenience\b.{0,40}terminat"


def _tc_qualifies(segment, lead):
    if search(_TC_TRIGGER, segment):
        return False
    return bool(search(TC_EXPLICIT, segment) or search(_TC_NO_CAUSE, segment) or
                search(_TC_NO_CAUSE, lead[-60:]) or search(_TC_NOTICE_PERIOD, segment))


def convenience_right(text):
    """Return True when a sentence or list item grants a no-cause termination right."""
    for sentence in regex.split(r"(?<!\b\d)[.;](?!\d)\s*", text):
        if search(_TC_DESIRE, sentence) and search(_TC_NOTICE_PERIOD, sentence) and not search(_TC_TRIGGER, sentence):
            return True
        for right in regex.finditer(_TC_RIGHT, sentence, regex.I, timeout=0.025):
            before, after = sentence[:right.start()], sentence[right.end():]
            lead = regex.split(_TC_LIST_ITEM, before)[-1]
            if search(_TC_PRIOR_CONDITION, lead):
                continue
            items = regex.split(_TC_LIST_ITEM, after)
            # The text right after the grant, then each listed alternative.
            if any(_tc_qualifies(item, lead) for item in items if item.strip()):
                return True
    return False


# A clause that only excludes kinds of damages is liability-limitation language
# but is not a monetary cap; keep it located without testing it as a cap.
DAMAGES_EXCLUSION = (r"\bliable\b.{0,250}\b(?:indirect|incidental|consequential|special|punitive|exemplary|lost profits)\b"
                     r"|\b(?:indirect|incidental|consequential|special|punitive|exemplary)\b.{0,120}\bdamages\b.{0,200}\b(?:excluded|waive)")
MONETARY_CAP = r"\b(?:exceed\w*|capped|cap|limited to|maximum|aggregate|in no event shall .{0,80}liability)\b"


def damages_exclusion_only(text):
    return search(DAMAGES_EXCLUSION, text) and not search(MONETARY_CAP, text)
