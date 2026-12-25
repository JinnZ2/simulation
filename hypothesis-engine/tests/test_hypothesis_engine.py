"""Offline tests for scripts/hypothesis_engine.py (dry-run / sample data only)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import hypothesis_engine as he  # noqa: E402

SAMPLE = Path(__file__).resolve().parent.parent / "scripts" / "sample_findings.json"


@pytest.fixture()
def topics():
    return [
        {"name": "calibration and falsifiability of LLM agents",
         "queries": ["calibration"], "sources": []},
        {"name": "hidden variable detection / causal discovery from residuals",
         "queries": ["residual"], "sources": []},
    ]


@pytest.fixture()
def workspace(tmp_path):
    (tmp_path / "data").mkdir()
    return tmp_path


def run_explore(topics):
    return he.stage_explore(topics, max_per_topic=5, dry_run=True, sample_path=SAMPLE)


def test_explore_dry_run_uses_sample(topics):
    findings = run_explore(topics)
    assert len(findings) == 5
    assert {f.topic for f in findings} == {t["name"] for t in topics}


def test_dedup_idempotency(topics, workspace):
    log_path = workspace / "data" / "findings_log.jsonl"
    findings = run_explore(topics)
    new1, skipped1 = he.stage_log(findings, log_path)
    assert len(new1) == 5 and skipped1 == 0
    # second run with identical findings changes nothing
    new2, skipped2 = he.stage_log(run_explore(topics), log_path)
    assert new2 == [] and skipped2 == 5
    assert len(he.read_jsonl(log_path)) == 5


def test_claim_creation_and_falsifiability_routing(topics, workspace):
    log_path = workspace / "data" / "findings_log.jsonl"
    unknown = workspace / "data" / "unknown_journal.jsonl"
    new, _ = he.stage_log(run_explore(topics), log_path)
    tree = he.DependencyTree()
    made, unknown_count = he.stage_claim(new, tree, unknown)
    # the hedged "might/perhaps" sample entry routes to unknown journal
    assert unknown_count == 1
    assert len(made) == 4
    rows = he.read_jsonl(unknown)
    assert rows[0]["flag"] == "unfalsifiable"
    for c in made:
        assert c.falsification
        assert c.scope["topic"]


def test_reformulation_escape_hatch(workspace):
    unknown = workspace / "data" / "unknown_journal.jsonl"
    reform = workspace / "data" / "reformulations.jsonl"
    tree = he.DependencyTree()
    claim = he.Claim(text="test claim", falsification="replication contradicts",
                     scope={"topic": "t"})
    tree.add_claim(claim)
    for i in range(3):
        for _ in range(3):
            claim.evaluate(False)  # measured failures, not word-count votes
        stats = he.stage_modify(tree, unknown, reform)
    assert stats["escape_hatched"] == 1
    assert claim.reformulation_count == 3
    assert claim.id not in tree.claims
    rows = he.read_jsonl(unknown)
    assert rows[-1]["flag"] == "escape-hatch"


VOTE_TOPIC = "calibration and falsifiability of LLM agents"
VOTE_SUBJECT = "gated intent estimation lowers handover latency for robots"


def _voted_claim(tree, against=0, in_favour=0, title="A Paper"):
    """Stake one claim and let `stage_test` read abstracts that lean on it."""
    claim = tree.add_claim(he.Claim(
        text=f"On topic {VOTE_TOPIC}, {title} reports: {VOTE_SUBJECT}.",
        falsification="replication contradicts", scope={"topic": VOTE_TOPIC}))
    leaning = [("against", f"{VOTE_SUBJECT} fails", against),
               ("for", f"We confirm {VOTE_SUBJECT}", in_favour)]
    rows = [{"topic": VOTE_TOPIC, "hash": f"{lean}{i}", "title": "", "abstract": text}
            for lean, text, count in leaning for i in range(count)]
    he.stage_test(tree, rows)
    assert (claim.passed, claim.failed) == (in_favour, against)
    return claim, rows


def test_word_count_votes_cannot_drop_a_claim(workspace):
    """Two abstracts leaning against a claim used to reset it, and three resets
    removed it, with nothing measured."""
    unknown = workspace / "data" / "unknown_journal.jsonl"
    reform = workspace / "data" / "reformulations.jsonl"
    tree = he.DependencyTree()
    claim, rows = _voted_claim(tree, against=12)
    text = claim.text
    for _ in range(4):
        assert he.stage_modify(tree, unknown, reform) == {
            "reformulated": 0, "escape_hatched": 0}
        he.stage_test(tree, rows)
    assert claim.id in tree.claims
    assert claim.status == "untested"
    assert claim.text == text and claim.reformulation_count == 0
    assert claim.beta_confidence < 0.1  # the hint is kept
    assert not unknown.exists() and not reform.exists()


def test_word_count_votes_cannot_confirm_a_claim_either(workspace, topics):
    tree = he.DependencyTree()
    for n in range(3):
        claim, _ = _voted_claim(tree, in_favour=5, title=f"Paper {n}")
        assert claim.beta_confidence >= 0.7  # this alone used to read as surviving
        assert claim.status == "untested"
    result = he.stage_consolidate(tree, topics, workspace / "u.jsonl",
                                  workspace / "h.jsonl", workspace / "hypotheses")
    assert result["new_hypotheses"] == []
    body = (workspace / "hypotheses" / f"{he.slugify(VOTE_TOPIC)}.md").read_text()
    supporting = body.split("## Supporting claims", 1)[1].split("\n## ", 1)[0]
    untested = body.split("## Untested claims", 1)[1].split("\n## ", 1)[0]
    assert "Paper 0" not in supporting and "Paper 0" in untested
    assert "votes: 5 for / 0 against" in untested


def test_a_finding_votes_once_however_many_runs_read_it():
    tree = he.DependencyTree()
    claim, rows = _voted_claim(tree, against=1, in_favour=2)
    for _ in range(5):
        he.stage_test(tree, rows)
    assert (claim.passed, claim.failed) == (2, 1)


def test_a_measurement_decides_against_any_number_of_votes(workspace):
    tree = he.DependencyTree()
    claim, _ = _voted_claim(tree, in_favour=9)
    claim.evaluate(False)
    assert claim.status == "active"
    result = he.stage_consolidate(tree, [], workspace / "u.jsonl",
                                  workspace / "h.jsonl", workspace / "hypotheses")
    assert result["hypothesis_files"] == 1
    body = (workspace / "hypotheses" / f"{he.slugify(VOTE_TOPIC)}.md").read_text()
    assert "measured: 0 held / 1 failed" in body
    claim.evaluate(False)
    claim.evaluate(False)
    assert (claim.measured_passed, claim.measured_failed) == (0, 3)
    assert claim.passed == 9  # evaluate() casts no vote
    assert claim.status == "falsified"


def test_a_tree_saved_before_the_split_loads_its_tallies_as_votes(tmp_path):
    path = tmp_path / "claim_tree.json"
    path.write_text(json.dumps({"claims": [
        {"id": "old", "text": "a", "falsification": "f", "passed": 4, "failed": 1,
         "scope": {"topic": "t"}, "beta_confidence": 0.71, "status": "survived"}]}))
    tree = he.load_tree(path)
    claim = tree.claims["old"]
    assert (claim.passed, claim.failed) == (4, 1)
    assert claim.status == "untested"
    claim.evaluate(True)
    he.save_tree(tree, path)
    again = he.load_tree(path).claims["old"]
    assert (again.measured_passed, again.measured_failed) == (1, 0)
    assert again.status == "active"


def test_hidden_variable_scan_triggers(workspace):
    """Fires on a genuine correlation between residuals and an exogenous rate.

    The original fixture here alternated (5,0)/(0,5), which gives residuals that
    are equal in exact arithmetic and differ by one ULP in floating point
    (|6/7-0.5| vs |0.5-1/7| differ by 5.6e-17). The detector read that last bit
    as r = -0.71 and the test asserted the firing. It was enshrining round-off.
    This fixture varies the residuals for real.
    """
    hidden = workspace / "data" / "hidden_variables.jsonl"
    tree = he.DependencyTree()
    # ascending-ish residuals: beta = (1+p)/(2+p+f)
    for i, (p, f) in enumerate([(1, 0), (9, 0), (3, 0), (19, 0), (6, 0)]):
        tree.add_claim(he.Claim(text=f"claim {i}", falsification="x",
                                passed=p, failed=f, scope={"topic": "t"}))
    # one period per claim, with counts that track the residuals imperfectly
    counts = [1, 4, 2, 5, 3]
    findings = [{"date": f"2024-0{period + 1}-01", "topic": "t", "source": "arxiv"}
                for period, n in enumerate(counts) for _ in range(n)]
    suggestions = he.stage_hidden(tree, findings, hidden)
    assert suggestions, "expected hidden-variable suggestion on correlated series"
    assert all(s["type"] == "hidden_variable_suggestion" for s in suggestions)
    assert all(abs(abs(s["pearson_r"]) - 1.0) > 1e-9 for s in suggestions), \
        "a perfect correlation would be a restatement, not a discovery"
    assert he.read_jsonl(hidden)


def test_hidden_variable_scan_no_trigger_on_flat(workspace):
    hidden = workspace / "data" / "hidden_variables.jsonl"
    tree = he.DependencyTree()
    for i in range(5):
        tree.add_claim(he.Claim(text=f"c{i}", falsification="x",
                                passed=1, failed=1, scope={"topic": "t"}))
    suggestions = he.stage_hidden(tree, [{"date": "2024-01-01", "source": "arxiv"}],
                                  hidden)
    assert suggestions == []  # mean|residual| = |0.5-0.5| = 0 < 0.1


def test_consolidation_writes_hypothesis_md(topics, workspace):
    log_path = workspace / "data" / "findings_log.jsonl"
    unknown = workspace / "data" / "unknown_journal.jsonl"
    hidden = workspace / "data" / "hidden_variables.jsonl"
    new, _ = he.stage_log(run_explore(topics), log_path)
    tree = he.DependencyTree()
    he.stage_claim(new, tree, unknown)
    result = he.stage_consolidate(tree, topics, unknown, hidden,
                                  workspace / "hypotheses")
    files = list((workspace / "hypotheses").glob("*.md"))
    assert files and result["hypothesis_files"] == len(files)
    body = files[0].read_text()
    for section in ("## Supporting claims", "## Contradicted/refuted claims",
                    "## Untested claims", "## Hidden-variable suspects", "## Open unknowns"):
        assert section in body


def test_claim_tree_save_load_roundtrip(tmp_path):
    tree = he.DependencyTree()
    tree.add_claim(he.Claim(text="a", falsification="f", passed=2, failed=1,
                            scope={"topic": "t"}, source_url="http://x"))
    tree.add_claim(he.Claim(text="b", falsification="f2", reformulation_count=1,
                            scope={"topic": "u", "restrictions": ["narrow"]}))
    path = tmp_path / "claim_tree.json"
    he.save_tree(tree, path)
    loaded = he.load_tree(path)
    assert set(loaded.claims) == set(tree.claims)
    a = next(c for c in loaded.claims.values() if c.text == "a")
    assert (a.passed, a.failed, a.source_url) == (2, 1, "http://x")
    b = next(c for c in loaded.claims.values() if c.text == "b")
    assert b.reformulation_count == 1
    # missing file -> fresh tree
    assert len(he.load_tree(tmp_path / "nope.json").claims) == 0


def test_corroboration_heuristic():
    pos = "We demonstrate that calibration improves accuracy by 18% on agent benchmarks"
    cor = "We confirm and validate that calibration improves accuracy on agent benchmarks"
    con = "Calibration fails to improve accuracy and agents underperform benchmarks"
    unrel = "Quantum chromodynamics lattice results for meson spectra"
    assert he.corroboration(pos, cor) == 1
    assert he.corroboration(pos, con) == -1
    assert he.corroboration(pos, unrel) == 0


def test_an_abstract_that_takes_no_side_casts_no_vote():
    """Enough shared words used to count as a vote for the claim on their own."""
    claim = "We show that calibration improves accuracy on agent benchmarks"
    neutral = "Calibration accuracy on agent benchmarks"
    mixed = "Calibration on agent benchmarks: accuracy can improve, however slowly"
    doubtful_claim = "Calibration does not improve accuracy on agent benchmarks, unable to help"
    assert he.corroboration(claim, neutral) == 0
    assert he.corroboration(claim, mixed) == 0  # one cue each way
    assert he.corroboration(doubtful_claim, neutral) == 0  # used to be a vote against


def test_full_dry_run_main(topics, workspace, monkeypatch):
    cfg = workspace / "topics.json"
    cfg.write_text(json.dumps({"topics": topics}))
    rc = he.main(["--config", str(cfg), "--dry-run", "--max-per-topic", "3",
                  "--data-dir", str(workspace / "data"),
                  "--hypotheses-dir", str(workspace / "hypotheses"),
                  "--sample", str(SAMPLE)])
    assert rc == 0
    assert (workspace / "data" / "engine_report.md").exists()
    assert (workspace / "data" / "claim_tree.json").exists()
    # idempotent second run: no new findings
    rc = he.main(["--config", str(cfg), "--dry-run",
                  "--data-dir", str(workspace / "data"),
                  "--hypotheses-dir", str(workspace / "hypotheses"),
                  "--sample", str(SAMPLE)])
    assert rc == 0
    assert len(he.read_jsonl(workspace / "data" / "findings_log.jsonl")) == 5


# --------------------------------------------------------------------------
# stage_hidden: a candidate must be exogenous, not a restatement
# --------------------------------------------------------------------------

def _tree_from_passes(passes):
    """A claim tree with the given pass counts (0 failures).

    beta_confidence is a read-only property, (1+passed)/(2+passed+failed), so
    the confidences are driven through the counts rather than assigned.
    """
    tree = he.DependencyTree()
    for i, p in enumerate(passes):
        tree.add_claim(he.Claim(text=f"claim {i}", falsification="x",
                                passed=p, failed=0, scope={"topic": "t"}))
    return tree


def test_hidden_stage_rejects_a_candidate_that_restates_the_residual(tmp_path):
    """The 2026-08-17 live run emitted two suggestions at r = 1.0.

    Both were `confidence_trend`, which is the variable the residual is computed
    from: residual = |beta_confidence - 0.5|, so with every confidence on one
    side of 0.5 the two are affinely related and r is 1 by algebra. A detector
    that reports that is reporting its own arithmetic.
    """
    tree = _tree_from_passes([1, 3, 7, 15])          # all confidences > 0.5
    out = tmp_path / "hidden.jsonl"
    suggestions = he.stage_hidden(tree, [], out)
    assert not [s for s in suggestions if abs(abs(s["pearson_r"]) - 1.0) < 1e-9], \
        "a perfectly correlated candidate is a restatement, not a hidden variable"


def test_hidden_stage_no_longer_offers_confidence_trend_or_source_diversity(tmp_path):
    tree = _tree_from_passes([1, 3, 7, 15])
    suggestions = he.stage_hidden(tree, [], tmp_path / "h.jsonl")
    names = " ".join(s["suggested_variable"] for s in suggestions)
    assert "confidence_trend" not in names
    assert "source_diversity" not in names


def test_hidden_stage_still_reports_a_genuine_correlate(tmp_path):
    """The guard must not silence real findings — only perfect ones."""
    tree = _tree_from_passes([1, 9, 3, 19, 6])
    findings = [{"date": f"2026-0{i}-01", "source": "arxiv"} for i in range(1, 6)]
    suggestions = he.stage_hidden(tree, findings, tmp_path / "h.jsonl")
    # findings_rate is genuinely exogenous; it may or may not clear |r| > 0.5,
    # but nothing should be rejected as a restatement here
    assert all(abs(abs(s["pearson_r"]) - 1.0) > 1e-9 for s in suggestions)


# ---------------------------------------------------------------------------
# Network layer: retry/backoff and the Semantic Scholar key. No sockets are
# opened; urlopen is replaced with a scripted double.
# ---------------------------------------------------------------------------

import io
import urllib.error
from email.message import Message


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _http_error(url, code, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError(url, code, f"HTTP {code}", headers, io.BytesIO(b""))


def _script_urlopen(monkeypatch, outcomes):
    """Each call pops the next outcome: an Exception is raised, bytes are served.
    Returns the list of Request objects seen, for header assertions."""
    seen = []
    queue = list(outcomes)

    def fake_urlopen(request, timeout=None):
        seen.append(request)
        nxt = queue.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return _Response(nxt)

    monkeypatch.setattr(he.urllib.request, "urlopen", fake_urlopen)
    return seen


S2_URL = "https://api.semanticscholar.org/graph/v1/paper/search?query=x"
ARXIV_URL = "http://export.arxiv.org/api/query?search_query=all:x"


def test_fetch_retries_429_then_succeeds(monkeypatch):
    seen = _script_urlopen(monkeypatch, [_http_error(S2_URL, 429), b'{"data": []}'])
    slept = []
    out = he._fetch(S2_URL, backoff=(2.0, 4.0), sleep=slept.append)
    assert out == b'{"data": []}'
    assert len(seen) == 2
    assert slept == [2.0]


def test_fetch_gives_up_after_backoff_exhausted(monkeypatch):
    seen = _script_urlopen(monkeypatch, [_http_error(S2_URL, 429)] * 4)
    slept = []
    out = he._fetch(S2_URL, backoff=(1.0, 2.0, 3.0), sleep=slept.append)
    assert out is None
    assert len(seen) == 4            # 1 try + 3 retries
    assert slept == [1.0, 2.0, 3.0]  # the schedule, in order


def test_fetch_does_not_retry_permanent_errors(monkeypatch):
    seen = _script_urlopen(monkeypatch, [_http_error(S2_URL, 404)])
    slept = []
    assert he._fetch(S2_URL, sleep=slept.append) is None
    assert len(seen) == 1 and slept == []


def test_fetch_honours_retry_after_within_cap(monkeypatch):
    _script_urlopen(monkeypatch, [_http_error(S2_URL, 429, retry_after=5),
                                  _http_error(S2_URL, 429, retry_after=9999),
                                  b"ok"])
    slept = []
    assert he._fetch(S2_URL, backoff=(1.0, 1.0), sleep=slept.append) == b"ok"
    assert slept == [5.0, he.RETRY_AFTER_CAP]


def test_s2_api_key_sent_only_to_semantic_scholar(monkeypatch):
    monkeypatch.setenv(he.S2_API_KEY_ENV, "secret-key")
    seen = _script_urlopen(monkeypatch, [b"a", b"b"])
    he._fetch(S2_URL)
    he._fetch(ARXIV_URL)
    assert seen[0].get_header("X-api-key") == "secret-key"
    assert seen[1].get_header("X-api-key") is None
    assert seen[1].get_header("User-agent") == he.USER_AGENT


def test_no_api_key_header_without_env(monkeypatch):
    monkeypatch.delenv(he.S2_API_KEY_ENV, raising=False)
    seen = _script_urlopen(monkeypatch, [b"a"])
    he._fetch(S2_URL)
    assert seen[0].get_header("X-api-key") is None
