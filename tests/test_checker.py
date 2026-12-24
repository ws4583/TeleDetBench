from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from teledet.checker import checker_tables, route, verified_routes
from teledet.data import json_line, read_jsonl, suite_dir
from teledet.metrics import both_correct


def row(item, pair, gold, verdict, transition):
    return {"item_id": item, "pair_id": pair, "gold": gold, "verdict": verdict, "transition": transition,
            "category": "T" if verdict is None else "C" if verdict == gold else "W"}


class CheckerTests(unittest.TestCase):
    def test_routes_and_matched_denominator(self):
        pairs = [
            (row("a", "1", "YES", "NO", "YES>YES"), row("b", "1", "YES", "YES", "YES>YES")),
            (row("c", "2", "U", "U", "U>NO"), row("d", "2", "NO", "NO", "U>NO")),
            (row("e", "3", "U", "YES", "U>U"), row("f", "3", "U", "NO", "U>U")),
            (row("g", "4", "YES", None, "YES>YES"), row("h", "4", "YES", "YES", "YES>YES")),
        ]
        routes = {weak["pair_id"]: route(weak["gold"], strong["gold"]) for weak, strong in pairs}
        self.assertEqual(list(routes.values()), ["weak_llm", "strong_llm", "auto_U", "weak_llm"])
        tables = defaultdict(list)
        checker_tables(tables, {}, pairs, routes)
        both_correct(tables, {}, pairs)
        scores = {(r["policy"], r["population"]): r for r in tables["checker"]}
        self.assertEqual(scores["strong", "all"]["estimate"], 3 / 4)
        self.assertEqual(scores["pipeline", "all"]["estimate"], 2 / 3)
        all_diff = next(r for r in tables["checker_differences"] if r["population"] == "all")
        self.assertEqual((all_diff["numerator"], all_diff["denominator"], all_diff["N"]), (0, 3, 4))
        self.assertEqual((tables["both_correct"][0]["numerator"], tables["both_correct"][0]["denominator"]),
                         (1, 4))

    def test_verification_failure_stops_even_on_an_unused_strong_view(self):
        suite = "cesnet"
        folder = suite_dir(suite)
        requests = {r["request_id"]: r for r in read_jsonl(folder / "requests.jsonl")}
        records = {r["item_id"]: r for r in read_jsonl(folder / "certificates.jsonl")}
        one = next(r for r in requests.values() if
                   r["view"] == "weak" and records[r["item_id"]]["certificate"]["verdict"] == "YES")
        selection = {key: r for key, r in requests.items() if r["pair_id"] == one["pair_id"]}
        weak, strong = [next(r for r in selection.values() if r["view"] == view) for view in ("weak", "strong")]
        pair = weak | {"gold": "U"}, strong | {"gold": "U"}
        self.assertEqual(verified_routes(suite, [pair], selection), {weak["pair_id"]: "weak_llm"})
        record = records[strong["item_id"]]
        record["certificate"]["verdict"] = "NO"
        with TemporaryDirectory() as temp:
            path = Path(temp)
            (path / "certificates.jsonl").write_text(json_line(records[weak["item_id"]]) + json_line(record),
                                                     encoding="utf-8")
            with patch("teledet.checker.suite_dir", return_value=path):
                with self.assertRaisesRegex(ValueError, "expected VERIFIED"):
                    verified_routes(suite, [pair], selection)
