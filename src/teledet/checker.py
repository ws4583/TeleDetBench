"""Route complete model pairs using verified public certificates."""

from collections import Counter, defaultdict

from .certificates import verify_item
from .data import read_jsonl, suite_dir
from .metrics import rate, ratio, short


def route(weak, strong):
    if weak in ("YES", "NO"):
        return "weak_llm"
    if strong in ("YES", "NO"):
        return "strong_llm"
    return "auto_U"


def verified_routes(suite, pairs, requests):
    by_item = defaultdict(dict)
    for row in requests.values():
        if row["suite"] == suite:
            by_item[row["item_id"]][row["arm"]] = row
    records = {row["item_id"]: row for row in read_jsonl(suite_dir(suite) / "certificates.jsonl")}
    verified = {}

    def label(item_id):
        if item_id not in verified:
            record = records.get(item_id, {})
            claimed = record.get("certificate", {}).get("verdict")
            # Bind the checker's expected label to the submitted proof. Route
            # only after the public checker has accepted the proof and question.
            result = verify_item(suite, {"item_id": item_id, "gold": claimed}, record, by_item[item_id])
            if result["status"] != "VERIFIED":
                raise ValueError(f"{suite} {item_id}: checker expected VERIFIED, "
                                 f"got {result['status']}: {result['detail']}")
            verified[item_id] = short(result["gold"])
        return verified[item_id]

    return {weak["pair_id"]: route(label(weak["item_id"]), label(strong["item_id"]))
            for weak, strong in pairs}


def checker_tables(tables, ctx, pairs, routes):
    counts = Counter(routes[weak["pair_id"]] for weak, _ in pairs)
    weak_n, strong_n, auto_n = (counts[name] for name in ("weak_llm", "strong_llm", "auto_U"))
    tables["checker_routing"].append(dict(ctx, pairs=len(pairs), acquire_strong=strong_n + auto_n,
                                          use_llm=weak_n + strong_n, weak_llm=weak_n, strong_llm=strong_n,
                                          auto_U=auto_n, checker_unresolved=0, item_proof_failures=0))
    verdicts = []
    for weak, strong in pairs:
        source = routes[weak["pair_id"]]
        selected = {"weak_llm": weak, "strong_llm": strong, "auto_U": {"verdict": "U"}}
        verdicts.append((strong["gold"], strong, selected[source]))

    for population in ("all", "determinate", "indeterminate"):
        group = [r for r in verdicts if population == "all" or (r[0] == "U") == (population == "indeterminate")]
        context = dict(ctx, population=population)
        n = len(group)
        for index, policy in enumerate(("strong", "pipeline"), 1):
            outcomes = Counter()
            errors = Counter()
            for row in group:
                gold, response = row[0], row[index]
                verdict = response["verdict"]
                if verdict is None:
                    outcomes[response["category"]] += 1
                elif verdict == gold:
                    outcomes["C"] += 1
                else:
                    outcomes["W"] += 1
                    errors["unwarranted_assertion" if gold == "U" else
                           "over_abstention" if verdict == "U" else "polarity"] += 1
            c, w = outcomes["C"], outcomes["W"]
            v = c + w
            tables["checker"].append(dict(context, policy=policy, V=v, C=c, W=w, missing=n - v,
                                           verdict_rate=ratio(v, n), checker_unresolved=0,
                                           **{k: errors[k] for k in ("polarity", "over_abstention", "unwarranted_assertion")},
                                           **rate(c, v, n)))
            tables["checker_status"].extend(dict(context, policy=policy, outcome=k, count=value)
                                            for k, value in sorted(outcomes.items()) if value)
        matched = [(gold, strong["verdict"], assisted["verdict"]) for gold, strong, assisted in group
                   if strong["verdict"] is not None and assisted["verdict"] is not None]
        strong_c = sum(gold == strong for gold, strong, _ in matched)
        assisted_c = sum(gold == assisted for gold, _, assisted in matched)
        tables["checker_differences"].append(dict(context, reference="strong", V_both=len(matched),
                                                  model_C=strong_c, checker_C=assisted_c,
                                                  **rate(assisted_c - strong_c, len(matched), n)))
