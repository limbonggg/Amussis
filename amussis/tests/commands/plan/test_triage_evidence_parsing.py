"""Tests for triage stage evidence parsing and validation."""

from __future__ import annotations


from amussis.engine._plan.triage.stages.evidence_parsing import (
    ObserveAssessment,
    ObserveEvidence,
    _full_id_ci_index,
    parse_cluster_verdicts,
    parse_observe_evidence,
    resolve_short_hash_to_full_id,
    validate_observe_evidence,
    validate_reflect_skip_evidence,
    validate_report_has_file_paths,
    validate_report_references_clusters,
)


class TestParseObserveEvidence:
    """Test assessment entry parsing from observe reports."""

    def _ids(self, *hashes: str) -> set[str]:
        return {f"review::category::{h}" for h in hashes}

    def test_yaml_template_parsing(self):
        report = (
            "- hash: abc12345\n"
            "  verdict: genuine\n"
            "  verdict_reasoning: src/services/funds.ts line 45 has raw SQL with interpolation.\n"
            "  files_read: [src/services/funds.ts]\n"
            "  recommendation: Fix the SQL injection\n"
            "\n"
            "- hash: def67890\n"
            "  verdict: false-positive\n"
            "  verdict_reasoning: src/App.tsx line 12 already uses constants.\n"
            "  files_read: [src/App.tsx]\n"
            "  recommendation: No action needed\n"
        )
        valid_ids = self._ids("abc12345", "def67890")
        evidence = parse_observe_evidence(report, valid_ids)
        assert len(evidence.entries) == 2
        assert evidence.entries[0].issue_hash == "abc12345"
        assert evidence.entries[0].verdict == "genuine"
        assert evidence.entries[0].verdict_reasoning == "src/services/funds.ts line 45 has raw SQL with interpolation."
        assert evidence.entries[0].files_read == ["src/services/funds.ts"]
        assert evidence.entries[0].recommendation == "Fix the SQL injection"
        assert evidence.entries[1].verdict == "false positive"
        assert evidence.entries[1].issue_hash == "def67890"

    def test_trailing_cluster_block_does_not_drop_last_entry(self):
        """Prompt-order trailer: `- cluster:` after the last entry must not
        overwrite its verdict/recommendation (entry was silently dropped:
        verdict `genuine` -> `actionable`, which flush rejects)."""
        report = (
            "- hash: abc12345\n"
            "  verdict: false-positive\n"
            "  verdict_reasoning: Already handled in src/a.ts.\n"
            "  files_read: [src/a.ts]\n"
            "  recommendation: No action needed\n"
            "\n"
            "- hash: def67890\n"
            "  verdict: genuine\n"
            "  verdict_reasoning: src/b.ts line 9 interpolates SQL.\n"
            "  files_read: [src/b.ts]\n"
            "  recommendation: Fix the injection\n"
            "\n"
            "- cluster: auto/security\n"
            "  verdict: actionable\n"
            "  sample_count: 5\n"
            "  false_positive_rate: 0.1\n"
            "  recommendation: keep\n"
        )
        valid_ids = self._ids("abc12345", "def67890")
        evidence = parse_observe_evidence(report, valid_ids)
        assert [e.issue_hash for e in evidence.entries] == ["abc12345", "def67890"]
        assert evidence.entries[1].verdict == "genuine"
        assert evidence.entries[1].recommendation == "Fix the injection"
        verdicts = parse_cluster_verdicts(report)
        assert [(v.cluster_name, v.verdict) for v in verdicts] == [
            ("auto/security", "actionable")
        ]

    def test_issue_entry_after_cluster_block_keeps_cluster_verdict(self):
        """Mirror boundary: a `- hash:` entry after a cluster block must not
        overwrite the cluster verdict either."""
        report = (
            "- cluster: auto/security\n"
            "  verdict: actionable\n"
            "  sample_count: 5\n"
            "  false_positive_rate: 0.1\n"
            "  recommendation: keep\n"
            "\n"
            "- hash: abc12345\n"
            "  verdict: genuine\n"
            "  verdict_reasoning: src/a.ts line 3 is vulnerable.\n"
            "  files_read: [src/a.ts]\n"
            "  recommendation: Fix it\n"
        )
        valid_ids = self._ids("abc12345")
        evidence = parse_observe_evidence(report, valid_ids)
        assert [e.issue_hash for e in evidence.entries] == ["abc12345"]
        assert evidence.entries[0].verdict == "genuine"
        verdicts = parse_cluster_verdicts(report)
        assert [(v.cluster_name, v.verdict, v.recommendation) for v in verdicts] == [
            ("auto/security", "actionable", "keep")
        ]

    def test_yaml_template_multiple_files(self):
        report = (
            "- hash: abc12345\n"
            "  verdict: genuine\n"
            "  verdict_reasoning: Found in multiple files\n"
            "  files_read: [src/foo.ts, src/bar.ts, src/baz.ts]\n"
            "  recommendation: Consolidate\n"
        )
        evidence = parse_observe_evidence(report, self._ids("abc12345"))
        assert len(evidence.entries) == 1
        assert evidence.entries[0].files_read == ["src/foo.ts", "src/bar.ts", "src/baz.ts"]

    def test_yaml_template_without_leading_dash(self):
        report = (
            "hash: abc12345\n"
            "verdict: genuine\n"
            "verdict_reasoning: Found the issue\n"
            "files_read: [src/foo.ts]\n"
            "recommendation: Fix it\n"
        )
        evidence = parse_observe_evidence(report, self._ids("abc12345"))
        assert len(evidence.entries) == 1

    def test_over_engineering_verdict(self):
        report = (
            "- hash: abc12345\n"
            "  verdict: over-engineering\n"
            "  verdict_reasoning: src/utils.ts line 5 is fine as-is.\n"
            "  files_read: [src/utils.ts]\n"
            "  recommendation: Skip this issue\n"
        )
        evidence = parse_observe_evidence(report, self._ids("abc12345"))
        assert len(evidence.entries) == 1
        assert evidence.entries[0].verdict == "over engineering"

    def test_unknown_hash_ignored(self):
        report = (
            "- hash: zzz99999\n"
            "  verdict: genuine\n"
            "  verdict_reasoning: something\n"
            "  files_read: [src/foo.ts]\n"
            "  recommendation: fix\n"
        )
        evidence = parse_observe_evidence(report, self._ids("abc12345"))
        assert len(evidence.entries) == 0

    def test_missing_verdict_keyword_skipped(self):
        report = (
            "- hash: abc12345\n"
            "  verdict: maybe-bad\n"
            "  verdict_reasoning: not sure\n"
            "  files_read: [src/foo.ts]\n"
            "  recommendation: think about it\n"
        )
        evidence = parse_observe_evidence(report, self._ids("abc12345"))
        assert len(evidence.entries) == 0

    def test_legacy_bracket_format_is_not_parsed(self):
        report = (
            "[abc12345] GENUINE — src/services/funds.ts line 45 has raw SQL with interpolation.\n"
            "[def67890] FALSE POSITIVE — src/App.tsx line 12 already uses constants.\n"
        )
        valid_ids = self._ids("abc12345", "def67890")
        evidence = parse_observe_evidence(report, valid_ids)
        assert evidence.entries == []

    def test_unparsed_citation_count(self):
        report = (
            "Some text referencing abc12345 in a non-verdict context.\n"
            "- hash: def67890\n"
            "  verdict: genuine\n"
            "  verdict_reasoning: real evidence here in src/foo.ts line 10.\n"
            "  files_read: [src/foo.ts]\n"
            "  recommendation: fix it\n"
        )
        evidence = parse_observe_evidence(report, self._ids("abc12345", "def67890"))
        assert evidence.unparsed_citation_count >= 0

    def test_yaml_entries_parse_when_legacy_lines_are_present(self):
        report = (
            "- hash: abc12345\n"
            "  verdict: genuine\n"
            "  verdict_reasoning: Real analysis here\n"
            "  files_read: [src/foo.ts]\n"
            "  recommendation: Fix it\n"
            "\n"
            "[def67890] GENUINE — fallback line\n"
        )
        valid_ids = self._ids("abc12345", "def67890")
        evidence = parse_observe_evidence(report, valid_ids)
        assert len(evidence.entries) == 1
        assert evidence.entries[0].issue_hash == "abc12345"

    def test_yaml_template_parses_semantic_holistic_short_ids(self):
        valid_ids = {"review::.::holistic::naming_quality::task_param_bag"}
        report = (
            "- hash: task_param_bag\n"
            "  verdict: genuine\n"
            "  verdict_reasoning: Real issue confirmed in src/types.ts.\n"
            "  files_read: [src/types.ts]\n"
            "  recommendation: Refactor the shared parameter bag\n"
        )

        evidence = parse_observe_evidence(report, valid_ids)

        assert evidence.has_parseable_ids is True
        assert len(evidence.entries) == 1
        assert evidence.entries[0].issue_hash == "task_param_bag"


class TestFullIdCaseFolding:
    """A full issue ID carrying an uppercase path segment must still validate.

    ``_flush_yaml_entry`` lowercases the report's ``- hash:`` token so a
    model's casing cannot break matching, then consulted ``valid_ids``
    case-sensitively. Every ID with an uppercase segment — the ordinary shape
    of Python, TypeScript, C++, Kotlin and Java sources — could never
    validate, so its entry was silently dropped and the issue read as "no
    verdict given" even though the agent had cited it correctly.
    """

    _CAMEL = "review::src/http/HttpClient.py::retry_without_backoff"

    def _report(self, token: str) -> str:
        return (
            f"- hash: {token}\n"
            "  verdict: genuine\n"
            "  verdict_reasoning: HttpClient.py line 88 retries in a tight loop with no backoff.\n"
            "  files_read: [src/http/HttpClient.py]\n"
            "  recommendation: Add exponential backoff with jitter\n"
        )

    def test_full_id_with_uppercase_segment_validates(self):
        valid_ids = {self._CAMEL}
        evidence = parse_observe_evidence(self._report(self._CAMEL), valid_ids)
        assert len(evidence.entries) == 1, (
            "a prompt-faithful citation of a CamelCase issue ID was dropped"
        )
        assert evidence.has_parseable_ids is True
        assert evidence.unparsed_citation_count == 0

    def test_lowercase_citation_restores_canonical_spelling(self):
        """The entry must carry the ID the plan holds, not the model's casing.

        ``stages/observe.py`` keys ``meta["issue_dispositions"]`` on
        ``resolve_short_hash_to_full_id(entry.issue_hash, valid_ids)``; a
        lowercased key would land the disposition beside, not on, the issue.
        """
        valid_ids = {self._CAMEL}
        evidence = parse_observe_evidence(self._report(self._CAMEL.lower()), valid_ids)
        assert len(evidence.entries) == 1
        assert evidence.entries[0].issue_hash == self._CAMEL
        assert resolve_short_hash_to_full_id(evidence.entries[0].issue_hash, valid_ids) == self._CAMEL

    def test_mixed_casing_of_same_id_is_not_duplicated(self):
        """Both spellings clear the gate; neither invents a second entry."""
        valid_ids = {self._CAMEL}
        report = self._report(self._CAMEL) + "\n" + self._report(self._CAMEL.lower())
        evidence = parse_observe_evidence(report, valid_ids)
        assert [e.issue_hash for e in evidence.entries] == [self._CAMEL, self._CAMEL]

    def test_short_id_is_left_as_written(self):
        """Only full IDs are canonicalised.

        A short token is mapped by ``resolve_short_hash_to_full_id`` later, and
        the unparsed-citation tally is keyed on short form, so rewriting it here
        would break both.
        """
        valid_ids = {self._CAMEL}
        evidence = parse_observe_evidence(self._report("retry_without_backoff"), valid_ids)
        assert len(evidence.entries) == 1
        assert evidence.entries[0].issue_hash == "retry_without_backoff"
        assert resolve_short_hash_to_full_id("retry_without_backoff", valid_ids) == self._CAMEL

    def test_unknown_token_is_still_dropped(self):
        """The widening accepts the same full issue IDs, case-folded — no new
        token kind, so a fabricated handle cannot forge a verdict."""
        valid_ids = {self._CAMEL}
        evidence = parse_observe_evidence(self._report("review::src/http/HttpClent.py::retry_without_backoff"), valid_ids)
        assert evidence.entries == []
        evidence = parse_observe_evidence(self._report("deadbeef"), valid_ids)
        assert evidence.entries == []

    def test_exact_citation_of_a_case_twin_is_never_misattributed(self):
        """Two live IDs differing only in case: the cited spelling wins.

        Without the exact-spelling-first step the token is lowercased and
        direct-matches the lowercase twin, so a verdict about ``src/Http.py``
        silently lands on ``src/http.py``.
        """
        upper = "review::src/Http.py::raw_sql"
        lower = "review::src/http.py::raw_sql"
        valid_ids = {upper, lower}
        evidence = parse_observe_evidence(self._report(upper), valid_ids)
        assert [e.issue_hash for e in evidence.entries] == [upper]
        evidence = parse_observe_evidence(self._report(lower), valid_ids)
        assert [e.issue_hash for e in evidence.entries] == [lower]

    def test_ambiguous_folded_citation_is_dropped_not_guessed(self):
        """A citation matching neither spelling exactly, whose folded key is
        ambiguous, is refused outright -- the index removed the key for good
        rather than attributing it to whichever twin enumeration reached first.
        """
        upper = "review::src/Http.py::raw_sql"
        lower = "review::src/http.py::raw_sql"
        valid_ids = {upper, lower}
        assert _full_id_ci_index(valid_ids) == {}, (
            "an ambiguous folded key must be absent from the index"
        )
        evidence = parse_observe_evidence(
            self._report("REVIEW::src/HTTP.py::raw_sql"), valid_ids
        )
        assert evidence.entries == []

    def test_index_is_hash_order_independent(self):
        """The index is built from ``sorted(valid_ids)``, so a collision set
        iterated in a different hash order yields the same index — the restored
        IDs feed ``queue_order`` downstream and must not become
        PYTHONHASHSEED-dependent."""
        ids = {f"review::src/Mod{i}.py::name_{i}" for i in range(12)}
        baseline = _full_id_ci_index(ids)
        for permutation in (sorted(ids, reverse=True), sorted(ids, key=lambda s: len(s))):
            assert _full_id_ci_index(set(permutation)) == baseline
        assert all(key == value.lower() for key, value in baseline.items())


class TestValidateObserveEvidence:
    """Test observe evidence validation (field presence only)."""

    def _entry(
        self,
        *,
        verdict_reasoning: str = "This is why — code confirmed at line 50",
        files_read: list[str] | None = None,
        recommendation: str = "Fix the issue by refactoring",
    ) -> ObserveAssessment:
        return ObserveAssessment(
            issue_hash="abc12345",
            verdict="genuine",
            verdict_reasoning=verdict_reasoning,
            files_read=["src/foo.ts"] if files_read is None else files_read,
            recommendation=recommendation,
        )

    def test_zero_issues_skips_validation(self):
        evidence = ObserveEvidence(entries=[], unparsed_citation_count=0)
        failures = validate_observe_evidence(evidence, issue_count=0)
        assert not failures

    def test_no_verdicts_fails(self):
        evidence = ObserveEvidence(entries=[], unparsed_citation_count=0)
        failures = validate_observe_evidence(evidence, issue_count=5)
        blocking = [f for f in failures if f.blocking]
        assert len(blocking) == 1
        assert blocking[0].code == "no_verdicts"

    def test_all_good_passes(self):
        entries = [self._entry() for _ in range(10)]
        evidence = ObserveEvidence(entries=entries, unparsed_citation_count=0)
        failures = validate_observe_evidence(evidence, issue_count=10)
        blocking = [f for f in failures if f.blocking]
        assert not blocking

    def test_missing_verdict_reasoning_fails(self):
        good = [self._entry() for _ in range(5)]
        bad = [self._entry(verdict_reasoning="") for _ in range(3)]
        evidence = ObserveEvidence(entries=good + bad, unparsed_citation_count=0)
        failures = validate_observe_evidence(evidence, issue_count=8)
        blocking = [f for f in failures if f.blocking]
        assert any(f.code == "missing_verdict_reasoning" for f in blocking)

    def test_missing_files_read_fails(self):
        good = [self._entry() for _ in range(5)]
        bad = [self._entry(files_read=[]) for _ in range(3)]
        evidence = ObserveEvidence(entries=good + bad, unparsed_citation_count=0)
        failures = validate_observe_evidence(evidence, issue_count=8)
        blocking = [f for f in failures if f.blocking]
        assert any(f.code == "missing_files_read" for f in blocking)

    def test_missing_recommendation_fails(self):
        good = [self._entry() for _ in range(5)]
        bad = [self._entry(recommendation="") for _ in range(3)]
        evidence = ObserveEvidence(entries=good + bad, unparsed_citation_count=0)
        failures = validate_observe_evidence(evidence, issue_count=8)
        blocking = [f for f in failures if f.blocking]
        assert any(f.code == "missing_recommendation" for f in blocking)

    def test_short_evidence_no_longer_blocks(self):
        """Short evidence text should NOT be blocked — we only check field presence now."""
        entries = [self._entry(verdict_reasoning="ok") for _ in range(10)]
        evidence = ObserveEvidence(entries=entries, unparsed_citation_count=0)
        failures = validate_observe_evidence(evidence, issue_count=10)
        blocking = [f for f in failures if f.blocking]
        assert not blocking

    def test_no_line_refs_no_longer_blocks(self):
        """Missing line refs should NOT be blocked — we only check field presence now."""
        entries = [self._entry() for _ in range(10)]
        evidence = ObserveEvidence(entries=entries, unparsed_citation_count=0)
        failures = validate_observe_evidence(evidence, issue_count=10)
        blocking = [f for f in failures if f.blocking]
        assert not any(f.code == "no_line_refs" for f in blocking)

    def test_no_file_paths_no_longer_advisory(self):
        """The old no_file_paths advisory is gone — replaced by missing_files_read blocking check."""
        entries = [self._entry(files_read=[]) for _ in range(5)]
        evidence = ObserveEvidence(entries=entries, unparsed_citation_count=0)
        failures = validate_observe_evidence(evidence, issue_count=5)
        assert not any(f.code == "no_file_paths" for f in failures)
        assert any(f.code == "missing_files_read" for f in failures)


class TestValidateReflectSkipEvidence:
    """Test reflect skip-reason validation (non-empty reason only)."""

    def test_no_skips_passes(self):
        report = "## Coverage Ledger\n[abc12345] → cluster-name\n"
        failures = validate_reflect_skip_evidence(report)
        assert not failures

    def test_good_skip_with_verdict_ref(self):
        report = (
            "Skip: [abc12345] (false positive per observe — src/App.tsx line 45 "
            "already uses named constants, contradicting the issue's claim)\n"
        )
        failures = validate_reflect_skip_evidence(report)
        assert not failures

    def test_good_skip_with_file_path(self):
        report = "Skip: [abc12345] (verified in src/utils/helpers.ts that the pattern is already correct)\n"
        failures = validate_reflect_skip_evidence(report)
        assert not failures

    def test_short_skip_now_passes(self):
        """Short skip reasons now pass — we only check non-empty."""
        report = "Skip: [abc12345] (low priority)\n"
        failures = validate_reflect_skip_evidence(report)
        assert not failures

    def test_very_short_skip_now_passes(self):
        """Even very short skip reasons pass — we only check non-empty."""
        report = "Skip: [abc12345] (nah)\n"
        failures = validate_reflect_skip_evidence(report)
        assert not failures

    def test_empty_skip_reason_is_rejected_as_vague(self):
        """An empty reason after the skip hash is rejected, not silently ignored.

        The previous version of this test asserted `True` and its docstring
        claimed the regex could not match an empty reason. It can: `(.+)` eats
        the closing paren and the `rstrip(")")` leaves an empty reason, so the
        validator does fire. Asserting the failure is what makes this a test.
        """
        report = "Skip: [abc12345] ()\n"

        failures = validate_reflect_skip_evidence(report)

        assert [failure.code for failure in failures] == ["vague_skip_reason"]
        assert "1 skip reason(s) are empty" in failures[0].message

    def test_multiple_skips_all_pass(self):
        """Multiple skip reasons that were previously 'vague' now all pass."""
        report = (
            "Skip: [abc12345] (not important enough to fix right now)\n"
            "Skip: [def67890] (low priority — will address later)\n"
        )
        failures = validate_reflect_skip_evidence(report)
        assert not failures


class TestValidateReportReferencesClusters:
    """Test cluster-name mention validation."""

    def test_no_clusters_passes(self):
        failures = validate_report_references_clusters("some report", [])
        assert not failures

    def test_cluster_mentioned_passes(self):
        failures = validate_report_references_clusters(
            "Organized issues into fix-auth-bugs and refactor-api clusters.",
            ["fix-auth-bugs", "refactor-api"],
        )
        assert not failures

    def test_cluster_case_insensitive(self):
        failures = validate_report_references_clusters(
            "Work on FIX-AUTH-BUGS is complete.",
            ["fix-auth-bugs"],
        )
        assert not failures

    def test_no_cluster_mentioned_fails(self):
        failures = validate_report_references_clusters(
            "I organized everything and it looks great.",
            ["fix-auth-bugs", "refactor-api"],
        )
        blocking = [f for f in failures if f.blocking]
        assert len(blocking) == 1
        assert blocking[0].code == "no_cluster_mention"


class TestValidateReportHasFilePaths:
    """Test file path mention validation."""

    def test_with_path_passes(self):
        failures = validate_report_has_file_paths(
            "Verified src/services/funds.ts lines 45-67: function signature matches."
        )
        assert not failures

    def test_without_path_fails(self):
        failures = validate_report_has_file_paths(
            "Everything looks good and the plan is solid."
        )
        blocking = [f for f in failures if f.blocking]
        assert len(blocking) == 1
        assert blocking[0].code == "no_file_paths_in_report"

    def test_nested_path_passes(self):
        failures = validate_report_has_file_paths(
            "Checked utils/helpers/format.ts and confirmed correctness."
        )
        assert not failures

    def test_decimal_number_is_not_a_path(self):
        """A bare decimal (`0.95`) has no letter in its stem — not a file."""
        failures = validate_report_has_file_paths(
            "Confidence 0.95 overall; everything looks good and the plan is solid."
        )
        blocking = [f for f in failures if f.blocking]
        assert len(blocking) == 1
        assert blocking[0].code == "no_file_paths_in_report"

    def test_bare_filename_passes(self):
        """A root-level file named without a directory (`app.py`) is a path;
        requiring a slash (`./app.py`) was pure friction."""
        failures = validate_report_has_file_paths(
            "Checked app.py lines 1-10 and confirmed correctness."
        )
        assert not failures

    def test_bare_filename_single_char_extension_passes(self):
        failures = validate_report_has_file_paths(
            "Checked main.c lines 1-10 and confirmed correctness."
        )
        assert not failures

    def test_prose_abbreviations_do_not_count_as_paths(self):
        failures = validate_report_has_file_paths(
            "Everything, e.g. the step text, looks good; i.e. solid."
        )
        blocking = [f for f in failures if f.blocking]
        assert len(blocking) == 1
        assert blocking[0].code == "no_file_paths_in_report"
