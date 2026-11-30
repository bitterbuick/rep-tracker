# rep-tracker — Andrea Salinas voting-record audit

Full House roll-call history for **Rep. Andrea Salinas (D-OR-6, bioguide `S001226`)**,
pulled straight from the Clerk of the House's official EVS XML feed and served as a
mobile-first interactive dashboard on GitHub Pages.

> **Why not the ProPublica Congress API?** It was retired (no new keys, endpoints shut
> down), so this project scripts directly against
> `https://clerk.house.gov/evs/{year}/roll{NNN}.xml` — the primary source ProPublica
> itself ingested. No API key required.

## What's here

| Path | What it is |
|---|---|
| `scripts/fetch_votes.py` | Incremental fetcher/parser (stdlib only, no deps) |
| `scripts/score_risk.py` | Progressive-alignment scorer (5×5 risk matrix, see below) |
| `config/benchmarks.json` | Benchmark members whose votes are recorded on every roll call (the liberal benchmark + progressive bloc) |
| `config/bill_stances.json` | Curated reading of measures whose titles hide their substance (domain, stakes, position, plain-language summary, sources) |
| `config/risk_rubric.json` | Editable keyword rubric → policy domain and stakes |
| `config/explainers.json` | Plain-language explanations (what a measure or amendment does, why it came up, how the vote split), each with sources |
| `config/risk_overrides.json` | Hand-curated per-vote overrides |
| `data/salinas_votes.csv` | Flat export — roll, date, bill, subject, her vote, party breakdown, pass/fail |
| `data/salinas_votes.json` | Same data plus metadata |
| `data/salinas_votes_scored.csv/.json` | Above + risk columns, consumed by the dashboard |
| `docs/index.html` | Self-contained dashboard (no build step, no external libs) |
| `.github/workflows/update-and-deploy.yml` | Twice-daily refresh + Pages deploy |

## CSV columns

`year, roll, date, time, congress, session, bill, question, subject, amendment_author,
vote_type, salinas_vote, benchmark_vote, bloc_yea, bloc_nay, dem_yea, dem_nay, dem_present,
dem_nv, rep_yea, rep_nay, rep_present, rep_nv, ind_yea, ind_nay, ind_present, ind_nv,
total_yea, total_nay, total_present, total_nv, party_breakdown, result, passed`

Notes on the raw values:

- The House records votes as **Yea/Nay** on yea-and-nay votes and **Aye/No** on
  recorded votes; `salinas_vote` keeps the Clerk's original wording (the dashboard
  normalizes them).
- Speaker elections record the candidate's surname (e.g. `Jeffries`) as the vote.
- `party_breakdown` is a compact `D yea-nay; R yea-nay; I yea-nay` summary; the
  per-party integer columns carry the full detail.
- `benchmark_vote` is the liberal benchmark's recorded vote; `bloc_yea`/`bloc_nay` count the
  other benchmark members' votes. The JSON carries every benchmark member's vote under
  `benchmark_votes`. Editing `config/benchmarks.json` triggers an automatic backfill
  on the next fetch.
- Amendment votes have no `subject` in the Clerk feed; `amendment_author` (e.g.
  `Boebert of Colorado Part A Amendment No. 1`) is the only clue to what was voted on.

## The dashboard

Interactive, mobile-optimized, Tableau-style: every chart, stat, and list re-renders
against the same filter slice (year, her vote, party alignment, free-text search).

- KPI tiles: roll calls, participation, party unity, breaks with party; benchmark agreement,
  stakes-weighted progressive alignment, breaks from the benchmark
- Progressive-alignment risk matrix and a by-domain divergence chart (tap to filter)
- Highest-risk breaks, ranked by stakes × consequence
- "Titles that hide their substance": curated misleading titles plus auto-detected
  pro-sounding titles the benchmark opposed
- Roll calls per month · her vote split · party-unity trend · outcome win-rate
- A dedicated list of every vote where she broke with the Democratic majority
- Full searchable record with party breakdowns, plus CSV/JSON download
- Light/dark theme aware; every chart has a screen-reader-friendly data-table twin

## Running locally

```bash
python3 scripts/fetch_votes.py          # incremental — only fetches new roll calls
python3 scripts/fetch_votes.py --full   # refetch everything (picks up corrections)

# preview the dashboard
python3 -m http.server -d . 8000
# then open http://localhost:8000/docs/ … the page loads ../data via the workflow
# layout; for a faithful preview: cd into a scratch dir mirroring the deploy layout,
# or just run:  (cd docs && ln -sfn ../data data) && python3 -m http.server 8000
```

## Hosting

The dashboard is served by GitHub Pages from the **`gh-pages` branch**, which the
workflow rebuilds and force-pushes on every deploy (branch publishing works with
the default workflow token; the Pages “GitHub Actions” source does not, because
`GITHUB_TOKEN` may not create the Pages site). If Pages ever needs re-enabling:
**Settings → Pages → Source: “Deploy from a branch” → `gh-pages` / (root)**.
Data refreshes twice a day (06:17 & 18:17 UTC); the workflow can also be run
manually from the Actions tab.

## Progressive-alignment risk matrix

The matrix asks one question: **when Salinas breaks from the progressive position,
how much does it matter?** It is openly normative. The benchmark is the
**liberal benchmark's recorded vote** on the same roll call (a reference House member
set in `config/benchmarks.json`; the dashboard and published data do not name the
member), with a seven-member progressive bloc as fallback when the benchmark did not
vote. **Zohran Mamdani** casts no House votes, so his platform (rent
freeze, fare-free buses, $30 minimum wage, universal child care, taxing millionaires
and corporations, refusing ICE cooperation, criticism of the Gaza war) shapes the policy
domains and their stakes instead.

### Reading each roll call

1. **Domain and stakes (impact 1-5).** A curated reading in
   `config/bill_stances.json` wins. Otherwise the keyword rubric in
   `config/risk_rubric.json` applies, with whole-word matching after known
   false-positive phrases are stripped. Rules ("providing for consideration of …")
   inherit the reading of the bills they bring to the floor. Amendment votes inherit
   their parent bill's domain one stakes level lower, because the feed does not say
   what an amendment does.
2. **Polarity.** Yea on passage advances a measure. Yea on a motion to recommit,
   commit, table, or refer obstructs it. A curated `support`/`oppose` stance is
   translated per question.
3. **Progressive position.** Taken from, in order:
   - a per-vote override;
   - the curated stance (a bundled rule inherits it only when every bill it brings
     up is curated the same way);
   - the liberal benchmark's vote;
   - a two-thirds bloc majority.
4. **Alignment:** Aligned, Misaligned, Abstained (Present / Not Voting), or No stance
   (Speaker elections, quorum calls, adjournment).

### Scoring

- **Impact**: stakes, as above.
- **Likelihood**: the *consequence of her vote*.
  - If her side lost, the vote was a signal only and scores 1.
  - If her side prevailed, it scores the stage of the question: procedural,
    amendment, or opinion-only resolution 2; House passage 3; veto-proof 4; sends the
    measure to the president or self-executes 5.
  - Add 1 when she crossed party lines and the crossing Democrats were numerous enough
    to decide the outcome.
- **Score** = impact × likelihood, **on breaks only**. Bands: **Low ≤ 4 ·
  Moderate 5–9 · High 10–16 · Critical ≥ 17**. Aligned votes are counted, not
  plotted.
- **Stakes-weighted alignment** = Σ impact of aligned votes ÷ Σ impact of all
  benchmarked votes.

### Reading titles

Republican and bipartisan bills often carry titles that misstate their substance. The
Protecting Privacy in Purchases Act (H.R. 1181, 119th) is not a consumer-privacy law.
It bars card networks from using the firearm-retailer merchant category code that could
flag suspicious bulk gun purchases. The scorer surfaces these cases in two ways:

- `misleading_title` / `title_flag` come from the curated reading. A flag such as
  "Title reads as Civil liberties…; substance is Gun violence prevention" is shown
  wherever the keyword reading of the title disagrees with the curated substance.
- An automatic hint, "Pro-sounding title the liberal benchmark opposed", fires on
  passage votes whose short title uses branding words (*freedom, protect, save,
  reliable, affordable…*) and which the benchmark voted against. It is a prompt to read
  the text, not a finding.

### Plain-language explanations

Each vote on the dashboard can carry three plain-language lines:

- **What it does**: from `config/explainers.json`, or the curated summary in
  `bill_stances.json`.
- **Why it came up**: who brought it and why, and how the vote split. Motives are
  stated only when a cited source supports them; vote splits come from the recorded
  tally.
- **This vote**: generated automatically from the question type. For example, "Motion
  to table: Yea kills the measure without an up-or-down vote" or "Motion to recommit:
  Yea opposes the bill as written".

Explanations are keyed by measure (`<congress>:<bill>`) or, for amendments and
motions, by roll call (`<year>-<roll>`). Every vote where she broke from the benchmark
has both a "what it does" and a "why it came up" line. Amendment purposes come from congress.gov's official
amendment descriptions.

### Caveats

1. The liberal benchmark is a reference, not an oracle. Its votes are sometimes
   criticized from the left, and occasionally cast for procedural or coalition reasons. The `left_split` field
   marks votes where the bloc itself divided.
2. Amendment votes (about a third of the record) carry no description in the Clerk
   feed, so their direction rests entirely on the benchmark votes.
3. Curated readings are judgments with sources attached. Add or correct them in
   `config/bill_stances.json`. The scorer prints any curated stance that contradicts
   the benchmark vote, for review.

Re-score after editing any config file (no network needed):

```bash
python3 scripts/score_risk.py
```

## Definitions

- **Party unity** — share of her Yea/Nay votes matching the majority position of
  voting House Democrats on that roll call. Quorum calls, Present, Not Voting, and
  Speaker elections are excluded.
- **Pass/fail** — the Clerk's `vote-result`, bucketed: anything starting with
  “Passed/Agreed to” counts as Pass.

Data is unofficial and provided for research; verify against
[clerk.house.gov/Votes](https://clerk.house.gov/Votes) before citing.
