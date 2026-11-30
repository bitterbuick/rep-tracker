#!/usr/bin/env python3
"""Score every roll call in data/salinas_votes.json against a progressive
benchmark and place her breaks from it on a 5x5 risk matrix.

Reading each roll call
  domain, stakes    what the measure is really about and how much it matters
                    under the progressive lens (1-5). Curated readings in
                    config/bill_stances.json win; otherwise the keyword rubric
                    in config/risk_rubric.json (whole-word matching, with known
                    false-positive phrases stripped first). Rules ("providing
                    for consideration of ...") inherit the reading of the bills
                    they bring to the floor.
  polarity          whether a Yea on this question advances (+1) or obstructs
                    (-1) the underlying measure: Yea on passage advances it,
                    Yea on a motion to recommit, table, or refer obstructs it.
                    Amendment votes are 0: the Clerk feed says who offered an
                    amendment, not what it does.
  progressive       the Yea/Nay a progressive casts on this roll call, from (in
  position          order) a per-vote override, a curated measure stance
                    translated through polarity, the liberal benchmark member's
                    recorded vote, or the
                    majority of the progressive bloc (config/benchmarks.json).
  alignment         Aligned / Misaligned / Abstained / Unbenchmarked / No stance

The re-aligned risk matrix scores only her breaks from the benchmark:
  impact (1-5)      stakes of the measure (above)
  likelihood (1-5)  consequence of her vote: the legislative stage of the
                    question if her side prevailed (procedural 2, House
                    passage 3, veto-proof 4, sends to the president or
                    self-executes 5), 1 if her side lost; +1 when she crossed
                    party lines and the crossing Democrats were numerous
                    enough to decide the outcome
  risk_score        impact x likelihood for a Misaligned vote, else 0
  risk_band         Low (<=4) / Moderate (5-9) / High (10-16) / Critical (>=17)
                    for breaks; "Aligned" or "Not scored" otherwise

Reads  data/salinas_votes.json  (produced by fetch_votes.py)
Writes data/salinas_votes_scored.json and data/salinas_votes_scored.csv
"""

import csv
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CONFIG_DIR = ROOT / "config"
IN_JSON = DATA_DIR / "salinas_votes.json"
OUT_JSON = DATA_DIR / "salinas_votes_scored.json"
OUT_CSV = DATA_DIR / "salinas_votes_scored.csv"

BASE_COLUMNS = [
    "year", "roll", "date", "time", "congress", "session", "bill", "question",
    "subject", "amendment_author", "vote_type", "salinas_vote", "benchmark_vote",
    "bloc_yea", "bloc_nay",
    "dem_yea", "dem_nay", "dem_present", "dem_nv",
    "rep_yea", "rep_nay", "rep_present", "rep_nv",
    "ind_yea", "ind_nay", "ind_present", "ind_nv",
    "total_yea", "total_nay", "total_present", "total_nv",
    "party_breakdown", "result", "passed",
]
RISK_COLUMNS = [
    "risk_domain", "risk_impact", "risk_likelihood", "risk_score", "risk_band",
    "progressive_position", "position_source", "alignment", "left_split",
    "benchmark_conflict", "misleading_title", "title_flag", "measure_summary",
    "explain_what", "explain_intent", "vote_meaning", "risk_keywords", "bill_url",
]

YEA = ("Yea", "Aye")
NAY = ("Nay", "No")

RULE_MARKERS = (
    "providing for consideration", "providing for further consideration",
    "relating to consideration", "providing for the disposition",
    "waiving a requirement of clause",
)
NO_MEASURE_QUESTIONS = (
    "election of the speaker", "call of the house", "call by states",
    "motion to adjourn", "quorum",
)
ENACTMENT_PROXIMATE = (
    "objections of the president",   # veto override
    "concur in the senate",          # last House action before the president
    "concurring in the senate",
    "conference report",
)
FINAL_PASSAGE = ("on passage", "suspend the rules and pass")
# Simple/concurrent resolutions that only state an opinion: adopting one has
# no legal force, so it scores as a stance signal (stage 2), not an enactment.
MESSAGING_OPENERS = (
    "expressing", "condemning", "strongly condemning", "encouraging",
    "standing with", "reaffirming", "denouncing", "supporting", "recognizing",
    "urging", "calling", "affirming", "honoring", "commending", "celebrating",
    "congratulating", "emphasizing", "declaring it is the policy",
    "a resolution regarding", "resolution regarding",
)
SELF_EXECUTING = (
    "on agreeing to the resolution", "suspend the rules and agree",
    "on adopting",
)

BILL_REF = re.compile(
    r"(?<![A-Za-z.])(H\.\s?R\.|H\.\s?Res\.|H\.\s?J\.\s?Res\.|H\.\s?Con\.\s?Res\.|"
    r"S\.\s?J\.\s?Res\.|S\.\s?Con\.\s?Res\.|S\.\s?Res\.|S\.)\s?(\d+)"
)
URL_TYPES = {
    "H.R.": "house-bill", "H.Res.": "house-resolution",
    "H.J.Res.": "house-joint-resolution", "H.Con.Res.": "house-concurrent-resolution",
    "S.": "senate-bill", "S.Res.": "senate-resolution",
    "S.J.Res.": "senate-joint-resolution", "S.Con.Res.": "senate-concurrent-resolution",
}


# ---------------------------------------------------------------- helpers

def yn(raw):
    return "Yea" if raw in YEA else "Nay" if raw in NAY else ""


def band(score):
    if score <= 4:
        return "Low"
    if score <= 9:
        return "Moderate"
    if score <= 16:
        return "High"
    return "Critical"


def ordinal(n):
    n = int(n)
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def bill_url(congress, bill):
    m = re.match(r"^([A-Za-z.]+)\s+(\d+)$", bill or "")
    if not m or not congress or m.group(1) not in URL_TYPES:
        return ""
    return (f"https://www.congress.gov/bill/{ordinal(congress)}-congress/"
            f"{URL_TYPES[m.group(1)]}/{m.group(2)}")


def referenced_bills(text):
    """Bill numbers named in a rule's description, normalized like the feed."""
    out = []
    for prefix, num in BILL_REF.findall(text or ""):
        key = f"{prefix.replace(' ', '')} {num}"
        if key not in out:
            out.append(key)
    return out


def compile_rubric(rubric):
    def pattern(kw):
        kw = kw.lower()
        if kw.endswith("*"):
            return r"(?<![a-z0-9])" + re.escape(kw[:-1])
        return r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])"

    domains = []
    for d in rubric["domains"]:
        pats = [(kw, re.compile(pattern(kw))) for kw in d["keywords"]]
        domains.append((d["name"], d["impact"], pats))
    strip = sorted((p.lower() for p in rubric.get("strip_phrases", [])), key=len, reverse=True)
    branding = [re.compile(pattern(w)) for w in rubric.get("branding_words", [])]
    return domains, strip, branding


def classify(text, compiled, rubric):
    domains, strip, _ = compiled
    hay = text.lower().replace("’", "'")
    for phrase in strip:
        hay = hay.replace(phrase, " ")
    best = (rubric.get("default_impact", 1), rubric.get("default_domain", "Routine / unclassified"))
    matched = []
    for name, impact, pats in domains:
        hits = [kw for kw, rx in pats if rx.search(hay)]
        if hits:
            matched.extend(hits)
            if impact > best[0] or (best[1] == rubric.get("default_domain") and impact >= best[0]):
                best = (impact, name)
    return best[0], best[1], sorted(set(matched))


def is_rule(v):
    s = (v.get("subject") or "").lower()
    return v.get("bill", "").startswith("H.Res.") and any(m in s for m in RULE_MARKERS)


def is_messaging(v):
    bill = v.get("bill") or ""
    s = (v.get("subject") or "").strip().lower()
    return bill.startswith(("H.Res.", "H.Con.Res.", "S.Res.", "S.Con.Res.")) and s.startswith(MESSAGING_OPENERS)


AGENCY_NAMES = (
    "environmental protection agency", "consumer financial protection",
    "customs and border protection", "fish and wildlife service",
)


def has_branding(v, compiled):
    """Short title uses feel-good branding words (agency names excluded).
    Congressional Review Act disapprovals and messaging resolutions carry
    descriptive, not branded, titles and are skipped."""
    s = (v.get("subject") or "").lower()
    if not s or "disapproval" in s or s.startswith(("disapproving", "disappoving")) or is_messaging(v):
        return False
    for name in AGENCY_NAMES:
        s = s.replace(name, " ")
    return any(rx.search(s) for rx in compiled[2])


def is_amendment_vote(q):
    q = q.lower()
    return "amendment" in q and "senate amendment" not in q


def polarity(question):
    """+1 if Yea advances the underlying measure, -1 if Yea obstructs it, 0 unknown."""
    q = (question or "").lower()
    if any(m in q for m in NO_MEASURE_QUESTIONS):
        return 0
    if "table the motion to discharge" in q:
        return -1
    if "reconsider" in q or "instruct conferees" in q or "go to conference" in q \
            or "closing portions" in q or "retaining division" in q:
        return 0
    if is_amendment_vote(q):
        return 0
    if "motion to recommit" in q or "motion to commit" in q \
            or "motion to table" in q or "motion to refer" in q:
        return -1
    return 1  # passage, agreeing, concurring, override, discharge, consideration, previous question


def stage(v):
    """How far a prevailing outcome on this question carries the measure (1-5)."""
    q = (v.get("question") or "").lower()
    bill = v.get("bill") or ""
    if not bill or bill == "QUORUM" or any(m in q for m in NO_MEASURE_QUESTIONS):
        return 1
    if is_rule(v):
        return 2  # a rule only tees the measure up
    if is_messaging(v):
        return 2  # sense-of-the-House/Congress resolution: no legal force
    if any(p in q for p in ENACTMENT_PROXIMATE):
        return 4 if "with an amendment" in q else 5
    if bill.startswith("H.Res.") and any(p in q for p in SELF_EXECUTING):
        return 5  # simple House resolution: adoption IS the outcome
    if bill.startswith("H.Res.") and ("motion to table" in q or "motion to refer" in q):
        return 4  # tabling/referring a House resolution normally disposes of it
    if any(p in q for p in FINAL_PASSAGE) or any(p in q for p in SELF_EXECUTING):
        if bill.startswith(("S. ", "S.J.Res.", "S.Con.Res.")) and "as amended" not in q:
            return 5  # Senate measure passed unamended: clears Congress
        yn_total = v.get("total_yea", 0) + v.get("total_nay", 0)
        veto_proof = yn_total > 0 and v.get("total_yea", 0) * 3 >= yn_total * 2
        return 4 if veto_proof else 3
    return 2  # amendment, recommit, previous question, discharge, other procedural


def consequence(v, her):
    """Likelihood axis: did her side prevail, and how much did that outcome carry?"""
    winning = "Yea" if v.get("passed") == "Pass" else "Nay"
    if her != winning:
        return 1
    c = stage(v)
    # pivotal crossover: she voted against the Democratic majority and the
    # Democrats on her side could have flipped the result by switching
    dem_dir = "Yea" if v.get("dem_yea", 0) > v.get("dem_nay", 0) else "Nay"
    if her != dem_dir:
        crossers = v.get("dem_yea", 0) if her == "Yea" else v.get("dem_nay", 0)
        w = v.get("total_yea", 0) if winning == "Yea" else v.get("total_nay", 0)
        l = v.get("total_nay", 0) if winning == "Yea" else v.get("total_yea", 0)
        if crossers and w - crossers <= l + crossers:
            c = min(5, c + 1)
    return c


def benchmark_position(v, primary_id):
    """The liberal benchmark's Yea/Nay, else a clear bloc majority.
    Returns (position, source, left_split)."""
    bv = v.get("benchmark_votes") or {}
    primary = yn(bv.get(primary_id, v.get("benchmark_vote", "")))
    bloc = [yn(x) for mid, x in bv.items() if mid != primary_id]
    bloc = [x for x in bloc if x]
    yea, nay = bloc.count("Yea"), bloc.count("Nay")
    if primary:
        dissent = nay if primary == "Yea" else yea
        return primary, "benchmark", dissent >= 2
    if len(bloc) >= 3 and max(yea, nay) * 3 >= len(bloc) * 2:
        return ("Yea" if yea > nay else "Nay"), "bloc", min(yea, nay) >= 2
    return "", "", yea > 0 and nay > 0


# ---------------------------------------------------------------- scoring

def vote_meaning(v):
    """Plain-language note on what a Yea means for this kind of question."""
    q = (v.get("question") or "").lower()
    if any(m in q for m in NO_MEASURE_QUESTIONS):
        return ""
    if "table the motion to discharge" in q:
        return "Yea blocks the effort to force the measure to the floor; Nay lets it proceed."
    if "motion to table" in q and "reconsider" not in q:
        return "Motion to table: Yea kills the measure without an up-or-down vote on it; Nay keeps it alive."
    if "motion to recommit" in q or "motion to commit" in q:
        return ("Motion to recommit: the minority party's last attempt to send the bill back to committee. "
                "Yea opposes the bill as written.")
    if "motion to refer" in q:
        return "Motion to refer: Yea sends the measure to committee, where it usually dies; Nay keeps it on the floor for a vote."
    if "motion to discharge" in q:
        return "Motion to discharge: Yea forces the measure out of committee and onto the floor."
    if "previous question" in q:
        return ("Procedural vote on a rule: Yea ends debate and blocks the minority's alternative proposal; "
                "Nay would let the minority offer one.")
    if is_rule(v):
        return "Vote on the rule (the terms of debate) for the bills named; it does not pass them."
    if is_amendment_vote(q):
        return "Vote on an amendment to the bill, not on the bill itself."
    if "objections of the president" in q:
        return "Veto override: Yea overrides the president's veto (needs two-thirds)."
    if "concur" in q or "conference report" in q:
        return "Yea accepts the final House-Senate version; if adopted, it goes to the president."
    if is_messaging(v):
        return "Non-binding resolution: adopting it states the House's opinion and has no legal force."
    if "suspend the rules" in q:
        return "Fast-track vote under suspension of the rules: needs two-thirds and allows no amendments. Yea passes it."
    if (v.get("bill") or "").startswith("H.Res."):
        return "House resolution: it takes effect when the House adopts it. Yea adopts it."
    if "on passage" in q:
        return "Final House vote on the bill. Yea passes it."
    return ""


def parent_titles(votes):
    """(congress, bill) -> the measure's own description, taken from any
    non-amendment, non-rule roll call on it. Amendment votes carry none."""
    out = {}
    for v in votes:
        if v.get("subject") and not is_amendment_vote(v.get("question", "")) and not is_rule(v):
            out.setdefault((v.get("congress"), v.get("bill")), v["subject"])
    return out


def score_vote(v, ctx):
    rubric, compiled, stances, overrides, primary_id, parents, explainers = ctx
    congress, bill, q = v.get("congress", ""), v.get("bill", ""), v.get("question", "")
    pol = polarity(q)
    amendment = is_amendment_vote(q)
    rule = is_rule(v)

    text = " ".join([bill, q, v.get("subject", "")])
    kw_impact, kw_domain, keywords = classify(text, compiled, rubric)
    if amendment and not v.get("subject") and (congress, bill) in parents:
        # An amendment modifies its parent measure: inherit the parent's
        # domain, with stakes discounted one level (we cannot see its text).
        p_impact, p_domain, keywords = classify(parents[(congress, bill)], compiled, rubric)
        if p_domain != rubric.get("default_domain"):
            kw_impact, kw_domain = max(1, p_impact - 1), p_domain
    impact, domain = kw_impact, kw_domain

    # curated reading: the measure itself, or the bills a rule brings up
    measure = None
    refs = referenced_bills(v.get("subject")) if rule else []
    if not amendment:
        if rule:
            cands = [stances[f"{congress}:{b}"] for b in refs if f"{congress}:{b}" in stances]
            if cands:
                measure = dict(max(cands, key=lambda m: m.get("impact", 0)))
                # A rule bundling several measures inherits a curated direction
                # only when every measure it brings up is curated the same way,
                # and curated stakes only when they are not below what the
                # rest of the bundle already scores.
                positions = {m.get("position") for m in cands}
                if len(cands) < len(refs) or len(positions) != 1:
                    measure.pop("position", None)
                if len(cands) < len(refs) and measure.get("impact", 0) < kw_impact:
                    measure.pop("impact", None)
                    measure.pop("domain", None)
        else:
            measure = stances.get(f"{congress}:{bill}")
    elif f"{congress}:{bill}" in stances:
        # amendment to a curated bill: inherit the domain and discounted
        # stakes, never the direction
        m = stances[f"{congress}:{bill}"]
        impact, domain = max(1, m.get("impact", impact + 1) - 1), m.get("domain", domain)

    if measure:
        impact, domain = measure.get("impact", impact), measure.get("domain", domain)

    # direction
    bench_pos, bench_src, left_split = benchmark_position(v, primary_id)
    position, source = bench_pos, bench_src
    if measure and measure.get("position") in ("support", "oppose") and pol != 0:
        position = "Yea" if (measure["position"] == "support") == (pol > 0) else "Nay"
        source = "curated"
    no_stance = (not bill or bill == "QUORUM"
                 or any(m in q.lower() for m in NO_MEASURE_QUESTIONS))
    if no_stance:
        position, source = "", ""

    ov = overrides.get(f"{v['year']}-{v['roll']}", {})
    if ov.get("position") in ("Yea", "Nay"):
        position, source = ov["position"], "override"
    impact = int(ov.get("impact", impact))
    domain = ov.get("domain", domain)

    her = yn(v.get("salinas_vote", ""))
    if no_stance:
        alignment = "No stance"
    elif not position:
        alignment = "Unbenchmarked"
    elif not her:
        alignment = "Abstained"
    else:
        alignment = "Aligned" if her == position else "Misaligned"

    likelihood = int(ov.get("likelihood", consequence(v, her) if her else 1))
    score = impact * likelihood if alignment == "Misaligned" else 0
    risk_band = band(score) if alignment == "Misaligned" else ("Aligned" if alignment == "Aligned" else "Not scored")

    # title vs substance
    flag = ""
    misleading = bool(measure and measure.get("misleading_title"))
    single = not rule or len(refs) == 1
    if (measure and single and measure.get("domain") and kw_domain != measure.get("domain")
            and kw_domain != rubric.get("default_domain")):
        flag = f"Title reads as {kw_domain}; substance is {measure.get('domain')}"
    elif misleading and single:
        flag = "Title misstates the substance"
    elif (not measure and not rule and not amendment and pol > 0 and position == "Nay"
          and source in ("benchmark", "bloc") and has_branding(v, compiled)):
        flag = "Pro-sounding title the liberal benchmark opposed: check the text"

    v.update({
        "risk_domain": domain,
        "risk_impact": impact,
        "risk_likelihood": likelihood,
        "risk_score": score,
        "risk_band": risk_band,
        "risk_keywords": "; ".join(keywords),
        "progressive_position": position,
        "position_source": source,
        "alignment": alignment,
        "left_split": bool(left_split),
        "benchmark_conflict": bool(source == "curated" and bench_pos and bench_pos != position),
        "misleading_title": misleading,
        "messaging_resolution": is_messaging(v),
        "title_flag": flag,
        "measure_summary": (measure or {}).get("summary", ""),
        "measure_sources": (measure or {}).get("sources", []),
        **explanation(v, measure, explainers),
        "vote_meaning": vote_meaning(v),
        "bill_url": bill_url(congress, bill),
    })
    if ov.get("note"):
        v["risk_note"] = ov["note"]
    elif "risk_note" in v:
        del v["risk_note"]


def explanation(v, measure, explainers):
    """Plain-language 'what it does' and 'why it was brought' for this roll
    call, from config/explainers.json: a per-vote entry (amendments, motions)
    wins over the measure entry. Rules explain the bills they bring up."""
    congress, bill = v.get("congress", ""), v.get("bill", "")
    by_vote = explainers.get("votes", {}).get(f"{v['year']}-{v['roll']}")
    by_measure = None
    if not is_amendment_vote(v.get("question", "")):
        if is_rule(v):
            refs = referenced_bills(v.get("subject"))
            found = [explainers["measures"][f"{congress}:{b}"] for b in refs
                     if f"{congress}:{b}" in explainers.get("measures", {})]
            by_measure = found[0] if len(found) == 1 and len(refs) == 1 else None
        else:
            by_measure = explainers.get("measures", {}).get(f"{congress}:{bill}")
    e = by_vote or by_measure or {}
    sources = list(e.get("sources", []))
    if by_vote and by_measure:
        sources += [s for s in by_measure.get("sources", []) if s not in sources]
    return {
        "explain_what": e.get("what", ""),
        "explain_intent": e.get("intent", "") or (by_measure or {}).get("intent", ""),
        "explain_sources": sources,
    }


def summarize(votes):
    scored = [v for v in votes if v["alignment"] in ("Aligned", "Misaligned")]
    aligned = [v for v in scored if v["alignment"] == "Aligned"]
    w_all = sum(v["risk_impact"] for v in scored)
    w_al = sum(v["risk_impact"] for v in aligned)
    both = [v for v in votes if yn(v.get("salinas_vote")) and yn(v.get("benchmark_vote"))]
    agree = sum(yn(v["salinas_vote"]) == yn(v["benchmark_vote"]) for v in both)
    by_domain = {}
    for v in scored:
        d = by_domain.setdefault(v["risk_domain"], {"aligned": 0, "misaligned": 0})
        d["aligned" if v["alignment"] == "Aligned" else "misaligned"] += 1
    return {
        "benchmarked_votes": len(scored),
        "aligned": len(aligned),
        "misaligned": len(scored) - len(aligned),
        "alignment_rate": round(len(aligned) / len(scored), 4) if scored else None,
        "stakes_weighted_alignment": round(w_al / w_all, 4) if w_all else None,
        "benchmark_shared_votes": len(both),
        "benchmark_agreement": round(agree / len(both), 4) if both else None,
        "bands": dict(Counter(v["risk_band"] for v in votes)),
        "by_domain": by_domain,
    }


def main():
    with open(IN_JSON) as f:
        payload = json.load(f)
    with open(CONFIG_DIR / "risk_rubric.json") as f:
        rubric = json.load(f)
    with open(CONFIG_DIR / "bill_stances.json") as f:
        stances = json.load(f).get("measures", {})
    with open(CONFIG_DIR / "risk_overrides.json") as f:
        overrides = json.load(f).get("votes", {})
    explainers_path = CONFIG_DIR / "explainers.json"
    explainers = {}
    if explainers_path.exists():
        with open(explainers_path) as f:
            explainers = json.load(f)
    with open(CONFIG_DIR / "benchmarks.json") as f:
        bench = json.load(f)
    primary_id = bench["primary"]["id"]
    ctx = (rubric, compile_rubric(rubric), stances, overrides, primary_id,
           parent_titles(payload["votes"]), explainers)

    for v in payload["votes"]:
        score_vote(v, ctx)

    # Published data names no benchmark member: the dashboard shows the
    # reference only as "the liberal benchmark".
    payload["benchmark"] = {
        "label": bench["primary"].get("label", "Liberal benchmark"),
        "bloc_size": len(bench.get("bloc", [])),
        "platform_reference": "Zohran Mamdani (NYC mayor) - platform informs domains and stakes; casts no House votes",
    }
    payload["risk_method"] = (
        "Progressive-alignment matrix. Direction: per-vote override > curated measure stance "
        "(config/bill_stances.json, translated through question polarity) > the liberal benchmark's recorded vote > "
        "progressive-bloc majority. Impact = stakes of the measure (curated, else keyword rubric "
        "config/risk_rubric.json). Likelihood = consequence of her vote (legislative stage if her "
        "side prevailed, 1 if it lost, +1 if crossover Democrats were decisive). Score = impact x "
        "likelihood on votes where she broke from the benchmark. Heuristic - see README."
    )
    payload["alignment_summary"] = summarize(payload["votes"])
    with open(OUT_JSON, "w") as f:
        json.dump(payload, f, separators=(",", ":"), ensure_ascii=False)

    cols = BASE_COLUMNS + RISK_COLUMNS
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for v in payload["votes"]:
            w.writerow({k: v.get(k, "") for k in cols})

    s = payload["alignment_summary"]
    pct = lambda x: "n/a" if x is None else f"{x * 100:.1f}%"
    print(f"Scored {len(payload['votes'])} votes -> {OUT_CSV.name}, {OUT_JSON.name}")
    print(f"  benchmarked {s['benchmarked_votes']}: aligned {s['aligned']}, misaligned {s['misaligned']} "
          f"({pct(s['alignment_rate'])}; stakes-weighted {pct(s['stakes_weighted_alignment'])})")
    print(f"  benchmark agreement {pct(s['benchmark_agreement'])} over {s['benchmark_shared_votes']} shared Yea/Nay votes")
    order = ["Critical", "High", "Moderate", "Low", "Aligned", "Not scored"]
    print("  bands:", {b: s["bands"].get(b, 0) for b in order})
    conflicts = [v for v in payload["votes"] if v["benchmark_conflict"]]
    if conflicts:
        print(f"  review: {len(conflicts)} curated stance(s) disagree with the benchmark vote:",
              ", ".join(f"{v['year']}-{v['roll']}" for v in conflicts[:12]))


if __name__ == "__main__":
    main()
