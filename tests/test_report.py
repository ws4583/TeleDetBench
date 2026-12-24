from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from teledet.cli import main
from teledet.client import options_for
from teledet.data import ARMS, CORE, json_line, read_jsonl, suite_dir, validate
from teledet.report import comparability


class ReportTests(unittest.TestCase):
    def test_comparability_requires_paper_settings_and_full_available_coverage(self):
        profile, model = "qwen35-2b-n", "qwen3.5:2b-q4_K_M"
        options, wall = options_for("ollama", model, profile)
        metadata = {"paper_config": profile, "api": "ollama", "options": options, "wall_time_seconds": wall}
        requests = {f"cesnet-{arm}": {"suite": "cesnet", "arm": arm} for arm in ARMS}
        scored = [{"request_id": rid} for rid in requests]

        def check(meta, rows, full, partial):
            result = comparability(meta, [model], rows, requests)
            self.assertIs(result["comparable"], full)
            self.assertIs(result["comparable_partial"], partial)
            self.assertEqual(bool(result["comparability_reasons"]), not full)

        with patch("teledet.report.available_suites", return_value=("cesnet",)):
            check(metadata, scored, True, False)
            check(metadata, scored[:-1], False, True)
            check(metadata | {"api": "openai"}, scored[:-1], False, False)
            check(metadata | {"wall_time_seconds": wall - 1}, scored, False, False)
            check(metadata | {"options": {}}, scored, False, False)
            check(metadata | {"archived_replay": True}, scored, False, False)
        with patch("teledet.report.available_suites", return_value=("cesnet", "geant")):
            check(metadata, scored, False, True)
            for arm in ARMS:
                requests[f"invented-{arm}"] = {"suite": "geant", "arm": arm}
            check(metadata, [{"request_id": rid} for rid in requests], True, False)

    def test_partial_report_without_working_instruction(self):
        suite = "cesnet"
        request = next(r for r in read_jsonl(suite_dir(suite) / "requests.jsonl") if r["arm"] == "J0")
        response = {"suite": suite, "model": "single", "request_id": request["request_id"],
                    "text": "Answer: YES", "finish_reason": "stop"}
        with TemporaryDirectory() as temporary, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            path = Path(temporary)
            (path / "responses.jsonl").write_text(json_line(response), encoding="utf-8")
            self.assertEqual(main(["score", "--run", temporary]), 0)
            self.assertEqual(main(["report", "--run", temporary]), 0)
            self.assertFalse((path / "checker.csv").exists())
            report = (path / "report.md").read_text(encoding="utf-8")
            self.assertIn("Main scores", report)
            self.assertNotIn("Checker-assisted verdicts", report)
            data = json.loads((path / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(data["checker"], [])
            self.assertIsNone(data["results"][0]["core_both_correct_estimate"])

    def test_main_scores_show_partial_counts_and_leave_one_line_rules_empty(self):
        suite = "cesnet"
        assets = suite_dir(suite)
        requests = [r for r in read_jsonl(assets / "requests.jsonl")
                    if r["arm"] == "J0" and r["family"] in CORE[suite]]
        gold = {r["item_id"]: r["gold"] for r in read_jsonl(assets / "gold.jsonl")}
        by_pair = {}
        for request in requests:
            by_pair.setdefault(request["pair_id"], {})[request["view"]] = request
        open_pair = next(p for p in by_pair.values() if all(gold[r["item_id"]] == "UNDETERMINED" for r in p.values()))
        settled = [next(r for r in requests if r["view"] == "strong" and gold[r["item_id"]] == label)
                   for label in ("YES", "NO")]
        unpaired = {r["pair_id"] for r in settled}
        failed = next(r for r in requests if r["view"] == "weak"
                      and r["pair_id"] not in unpaired | {open_pair["weak"]["pair_id"]})
        responses = [
            (open_pair["weak"], "Answer: UNDETERMINED"),
            (open_pair["strong"], "Answer: YES"),
            (settled[0], "Answer: YES"),
            (settled[1], "Answer: NO"),
            (failed, ""),
        ]
        with TemporaryDirectory() as temporary, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            path = Path(temporary)
            (path / "responses.jsonl").write_text("".join(json_line({
                "suite": suite, "model": "partial", "request_id": r["request_id"],
                "text": answer, "finish_reason": "stop",
            }) for r, answer in responses), encoding="utf-8")
            self.assertEqual(main(["score", "--run", temporary]), 0)
            self.assertEqual(main(["report", "--run", temporary]), 0)
            report = (path / "report.md").read_text(encoding="utf-8")
            self.assertIn(
                "| partial | Run | 83.33% (YES 1/1, NO 1/1, U 1/2) | 80.00% (4/5) | 0.00% (0/1) | "
                "0.00% (0/1) | 100.00% (1/1) | — | — |", report,
            )
            self.assertIn(f"The both-correct denominator excludes {len(by_pair) - 1} of {len(by_pair)} "
                          "scheduled core pairs because one or both response records were missing.", report)
            row, = json.loads((path / "report.json").read_text(encoding="utf-8"))["results"]
            for key in ("core_rule_rate", "core_rule_difference", "core_range_rule_rate", "core_range_rule_difference"):
                self.assertIsNone(row[key])

    def test_report_uses_reference_schema_and_detects_stale_scores(self):
        suite = "cesnet"
        requests = list(read_jsonl(suite_dir(suite) / "requests.jsonl"))
        gold = {row["item_id"]: row["gold"] for row in read_jsonl(suite_dir(suite) / "gold.jsonl")}
        pair_id = requests[0]["pair_id"]
        selection = [r for r in requests if r["pair_id"] == pair_id]
        with TemporaryDirectory() as temporary, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            directory = Path(temporary)
            response_path = directory / "responses.jsonl"
            response_path.write_text("".join(json_line({
                "suite": suite, "model": "local-model", "request_id": r["request_id"],
                "text": f"Answer: {gold[r['item_id']]}", "finish_reason": "stop",
            }) for r in selection), encoding="utf-8")
            (directory / "run.json").write_text(json_line({
                "api": "openai", "api_paths": ["/v1/chat/completions"], "paper_config": None,
                "data_sha256sums": {suite: validate(suite)}, "options": {"temperature": 0},
            }), encoding="utf-8")
            report_args = ["report", "--run", temporary, "--out", str(directory / "summary.md")]
            self.assertEqual(main(report_args), 1)
            self.assertEqual(main(["score", "--run", temporary]), 0)
            self.assertEqual(main(report_args), 0)
            results = json.loads((directory / "report.json").read_text(encoding="utf-8"))
            j0, j1 = results["results"]
            self.assertEqual([r["arm"] for r in (j0, j1)], ["J0", "J1"])
            self.assertEqual(j0["all_accuracy_N"], 2)
            self.assertEqual(j0["all_accuracy_estimate"], 1.0)
            self.assertEqual(j1["all_J1_minus_J0_estimate"], 0.0)
            self.assertEqual(j1["all_pair_both_valid_denominator"], 1)
            self.assertEqual(len({r["model"] for r in results["paper_reference"]}), 11)
            self.assertEqual(j0.keys(), results["paper_reference"][0].keys())
            self.assertEqual(results["comparison_status"], "Custom or unrecorded settings")
            self.assertIs(results["comparable"], False)
            self.assertIs(results["comparable_partial"], False)
            report = (directory / "summary.md").read_text(encoding="utf-8")
            self.assertEqual(len(results["checker_routing"]), 1)
            self.assertTrue(results["checker"])
            self.assertLess(report.index("Main scores"), report.index("Checker-assisted verdicts"))
            for text in ("/v1/chat/completions", validate(suite), "Weak → strong", "100.00%", "gpt-oss-20b-low",
                         "comparable=false, comparable_partial=false"):
                self.assertIn(text, report)
            response = json.loads(response_path.read_text(encoding="utf-8").splitlines()[0])
            response["finish_reason"] = "length"
            with response_path.open("a", encoding="utf-8") as stream:
                stream.write(json_line(response))
            self.assertEqual(main(report_args), 1)
