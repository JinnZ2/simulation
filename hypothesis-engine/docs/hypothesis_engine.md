# Hypothesis Engine — Design Doc

An autonomous, **stdlib-only, deterministic** research pipeline for
`curly-octo-happiness`. It explores free scholarly APIs, stakes claims in the
repo's epistemic machinery, tests them by cross-source verification,
reformulates failures (with escape hatches), scans for hidden variables, and
consolidates surviving claims into hypothesis drafts. No LLM in the loop, so it
runs free on GitHub runners.

## Pipeline

```
                 config/topics.json
                        |
                        v
   +--------------------------------------------+
   | 1. EXPLORE   arXiv | Semantic Scholar | Crossref
   |     (urllib, timeouts, log-and-continue)   |
   +--------------------------------------------+
                        v
   | 2. LOG     data/findings_log.jsonl (dedup by hash)
   |          + EpisodicMemory append
                        v
   | 3. CLAIM   distill -> Claim(text, falsification, scope, reference_class)
   |            classify_falsifiability:
   |              unfalsifiable -----> data/unknown_journal.jsonl
   |              else ------------> DependencyTree (stake)
                        v
   | 4. TEST    cross-source corroboration/contradiction heuristics
   |            word-count votes for/against, recounted from the log each run
   |            a hint only; the claim's status stays "untested"
   |            persist data/claim_tree.json (reload next run)
                        v
   | 5. MODIFY  claims a measurement falsified -> reformulate() (narrowed scope)
   |            reformulation_count >= 3 -> ESCAPE HATCH -> unknown journal
                        v
   | 6. HIDDEN  residual = |beta_confidence - 0.5| per topic
   |            trigger: mean|residual| >= 0.1 AND |pearson r| > 0.5
   |            -> data/hidden_variables.jsonl (hidden_variable_suggestion)
                        v
   | 7. CONSOLIDATE  hypotheses/<topic-slug>.md (regenerated each run)
   |                 + data/engine_report.md (stdout too)
   +--------------------------------------------+
```

## Stage mapping to repo philosophy

| Stage | Repo concept |
|---|---|
| 3. claim | **Claim staking** — every finding becomes a `Claim` with an explicit falsification condition, scope, and reference class before entering the tree. |
| 4. test | **Word-count votes** — with no world available, the engine reads other abstracts: wording that leans for a claim raises its `beta_confidence`, wording that leans against lowers it. A vote is a hint (`Claim.vote`), not a test, and never changes `Claim.status`. |
| 5. modify | **Escape hatches** — claims that measurements falsified are `reformulate()`d with narrower scope; at 3 reformulations the claim exits the tree into the unknown journal rather than being infinitely patched. |
| 3/5 | **Unknown journal** — unfalsifiable or escape-hatched content is preserved, flagged, never silently deleted. |
| 6. hidden | **Hidden-node detection** (mirrors `modules/hnd.py`) — residual series are correlated against exogenous candidate series; triggers on mean|residual| ≥ 0.1 and |r| > 0.5. |
| 2. log | **Episodic memory** — findings are appended to a persistent memory index (`data/episodic_memory.json`; repo `EpisodicMemory` used when importable). |

## Config reference (`config/topics.json`)

```json
{
  "topics": [
    {
      "name": "<human-readable topic name>",
      "queries": ["<query string 1>", "..."],
      "sources": ["arxiv", "semantic_scholar", "crossref"]
    }
  ]
}
```

- `name` — used for scoping claims, hypothesis file slugs, and hidden-variable grouping.
- `queries` — each is sent to every listed source.
- `sources` — subset of `arxiv`, `semantic_scholar`, `crossref`.

**Adding a topic:** append an entry and commit; the next scheduled run picks it up.

## CLI

```
python scripts/hypothesis_engine.py [--config config/topics.json] [--dry-run] [--max-per-topic N]
```

- `--dry-run` — skips all network access and uses `scripts/sample_findings.json` (5 entries, 2 topics). Used by CI smoke tests.
- `--max-per-topic N` — caps results per query per source.

## Operational notes

- **Idempotency:** findings are deduplicated by a SHA-256 hash of
  `source|title|url`; re-running with the same findings changes nothing. The
  claim tree is persisted in `data/claim_tree.json` and reloaded each run.
- **Rate limits:** the engine sleeps 1s between API calls and caps results;
  Semantic Scholar is unauthenticated (100 req / 5 min shared). Failures are
  logged and the run continues.
- **Timeouts:** every network call goes through `_fetch()` with a 20s timeout.
- **Artifacts & commits:** the workflow uploads `data/` + `hypotheses/` as
  artifacts and commits them back with message
  `chore(engine): weekly research digest <date>`.
- **Issue on new hypotheses:** if `data/engine_report.md` contains the marker
  `NEW HYPOTHESIS` (≥3 surviving claims on a topic), the workflow opens an
  issue with the report body. "Surviving" means measured, so this stays silent
  until something records measurements.

## Limitations

- **Heuristic claim extraction** — claims are template-distilled
  ("On topic {topic}, {title} reports: {first sentence of abstract}"), not
  semantically parsed. False positives are expected and handled by staking +
  testing rather than by better parsing.
- **No LLM in the loop** — fully deterministic; quality is bounded by keyword
  overlap, negation heuristics, and shallow numeric extraction.
- **Cross-source "testing" is weak evidence** — corroboration is not
  replication, and it is recorded as votes rather than tests (below);
  hypothesis drafts are starting points for human review.
- Crossref/abstract availability varies; findings without abstracts produce
  thin claims that tend to route to the unknown journal.
- **An abstract that takes no side casts no vote.** Enough shared words with no
  supporting or contradicting cue, or as many of one as of the other, used to
  count as a vote for the claim.
- **Word-count votes are a hint; only a measurement drops a claim.** Stage 4
  counts marker words in other abstracts. That tally used to feed the pass/fail
  rule: two votes against reset a claim, three resets removed it, and three votes
  for (or `beta_confidence >= 0.7`) called it surviving, with nothing measured.
  `Claim.passed` / `failed` now hold votes only, `measured_passed` /
  `measured_failed` hold outcomes of the claim's own falsification condition
  (`Claim.evaluate`), and `status` reads the second pair alone. No stage measures
  anything yet, so every claim reads as untested. Votes are recounted from the
  whole findings log on each run, so a finding counts once per claim; tallies
  saved by earlier versions counted it again on every run, and the first recount
  replaces them. The gaps this answers are written up in
  `experiments/engine-validity.md` (E3, E4).
