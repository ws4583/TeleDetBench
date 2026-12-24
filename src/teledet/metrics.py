"""Point estimates for classification, arm contrasts and evidence pairs."""

from collections import Counter
from functools import reduce
from itertools import product
from operator import add

from .data import CORE, FAMILIES
from .verdict import CATEGORIES, MISSING, SUBTYPES

LABELS = ("YES", "NO", "U")
TRANSITIONS = ("U>U", "U>YES", "U>NO", "YES>YES", "NO>NO")
ADDED = TRANSITIONS[1:3]
STABLE = TRANSITIONS[3:]
PAIR_KINDS = {"all": TRANSITIONS, "open": ("U>U",), "resolving": ADDED, "stable": STABLE}
RULE = "near_20pct"


def short(label):
    return "U" if label == "UNDETERMINED" else label


def ratio(n, d):
    return n / d if d else None


def mean(values):
    return reduce(add, values) / len(values) if values and None not in values else None


def difference(a, b):
    return a - b if a is not None and b is not None else None


def rate(n, d, planned=None):
    return {"estimate": ratio(n, d), "numerator": n, "denominator": d, "N": planned}


def scoped(rows, suite, family):
    core = CORE[suite]
    yield "all", rows
    yield "core", [r for r in rows if family(r) in core]
    yield "control", [r for r in rows if family(r) not in core]
    for name in FAMILIES[suite]:
        yield name, [r for r in rows if family(r) == name]


def classification(tables, ctx, rows):
    gold = Counter(r["gold"] for r in rows)
    matrix = Counter((r["gold"], r["verdict"]) for r in rows)
    valid = {g: sum(matrix[g, label] for label in LABELS) for g in LABELS}
    n, v = len(rows), sum(valid.values())
    c = sum(matrix[g, g] for g in LABELS)
    determinate_v = valid["YES"] + valid["NO"]
    determinate_n = gold["YES"] + gold["NO"]
    cells = {
        "accuracy": (c, v, n), "verdict_rate": (v, n), "correct_per_planned": (c, n),
        "unwarranted_assertion": (matrix["U", "YES"] + matrix["U", "NO"], valid["U"], gold["U"]),
        "over_abstention": (matrix["YES", "U"] + matrix["NO", "U"], determinate_v, determinate_n),
        "polarity_error": (matrix["YES", "NO"] + matrix["NO", "YES"], determinate_v, determinate_n),
        "YES_to_NO": (matrix["YES", "NO"], valid["YES"], gold["YES"]),
        "NO_to_YES": (matrix["NO", "YES"], valid["NO"], gold["NO"]),
    }
    for g in LABELS:
        cells[f"verdict_rate_{g}"] = valid[g], gold[g]
        cells[f"accuracy_{g}"] = matrix[g, g], valid[g], gold[g]
        for label in LABELS:
            tables["confusion"].append(dict(ctx, gold=g, prediction=label, N=gold[g],
                                            V=valid[g], count=matrix[g, label]))
    for metric, counts in cells.items():
        tables["rq12"].append(dict(ctx, metric=metric, **rate(*counts)))
    recalls = [ratio(matrix[g, g], valid[g]) for g in LABELS]
    tables["rq12"].append(dict(ctx, metric="macro_recall", estimate=mean(recalls), N=n))
    for label in ("all", *LABELS):
        group = rows if label == "all" else [r for r in rows if r["gold"] == label]
        counts = Counter(r["category"] for r in group) + Counter(r["format_subcategory"] for r in group)
        for category in (*CATEGORIES, *SUBTYPES):
            k = counts[category]
            tables["terminal_shares"].append(dict(ctx, gold=label, category=category, N=len(group),
                                                   count=k, share=ratio(k, len(group))))


def compliance_tables(tables, ctx, rows):
    flags = sorted({flag for row in rows for flag in row["flags"]})
    for flag in flags:
        known = [r["flags"][flag] for r in rows if r["flags"][flag] is not None]
        count = sum(bool(v) for v in known)
        values = ratio(count, len(known)), ratio(count, len(rows))
        gate = ctx["arm"] == "J0" and flag in {"strict_one_line", "public_le_64"}
        defined = [v for v in values if v is not None]
        tables["compliance"].append(dict(ctx, flag=flag, observed=len(known), N=len(rows), count=count,
                                         rate=values[0], per_planned=values[1],
                                         below_90_percent=any(v < .9 for v in defined) if gate and defined else None))


def pairs_of(rows):
    pairs = {}
    for row in rows:
        pairs.setdefault(row["pair_id"], {})[row["view"]] = row
    return [(p["weak"], p["strong"]) for p in pairs.values() if p.keys() == {"weak", "strong"}]


def pair_state(pair):
    return tuple(r["verdict"] or r["category"] for r in pair)


def both_valid(pair):
    return all(r["verdict"] is not None for r in pair)


def same_order(pair):
    return pair[0]["answer_order"] == pair[1]["answer_order"]


def coherence(tables, ctx, pairs):
    table = tables["pair_coherence"]
    for order in ("all", True, False):
        group = pairs if order == "all" else [p for p in pairs if same_order(p) == order]
        valid = [p for p in group if both_valid(p)]
        flips = sum(w["verdict"] != "U" and s["verdict"] not in ("U", w["verdict"]) for w, s in valid)
        retreats = sum(w["verdict"] != "U" and s["verdict"] == "U" for w, s in valid)
        current = dict(ctx, same_order=order, transition="all", gold_based=False)
        for name, n, d in (("both_valid", len(valid), len(group)), ("contradictory_flips", flips, len(valid)),
                           ("retreats", retreats, len(valid)), ("violations", flips + retreats, len(valid))):
            table.append(dict(current, metric=name, **rate(n, d, len(group))))
        for name in TRANSITIONS:
            selected = [p for p in group if p[0]["transition"] == name]
            both = [p for p in selected if both_valid(p)]
            count = sum(w["verdict"] != "U" and s["verdict"] == "U" for w, s in both)
            table.append(dict(current, transition=name, metric="retreats", **rate(count, len(both), len(selected))))
        for name, transitions in (("stable", STABLE), *((t, (t,)) for t in STABLE)):
            selected = [p for p in group if p[0]["transition"] in transitions]
            both = [p for p in selected if both_valid(p)]
            for prefix, wc, sc in (("weak_correct_strong_wrong", "C", "W"),
                                   ("weak_wrong_strong_correct", "W", "C")):
                count = sum(w["category"] == wc and s["category"] == sc for w, s in both)
                table.append(dict(current, transition=name, gold_based=True, metric=prefix,
                                  **rate(count, len(both), len(selected))))
    for side, view in enumerate(("weak", "strong")):
        counts = Counter(p[side]["category"] for p in pairs)
        for category in MISSING:
            table.append(dict(ctx, same_order="all", transition="all", gold_based=False,
                              metric="invalid_terminal_count", view=view, terminal_category=category,
                              count=counts[category], N=len(pairs)))


def both_correct(tables, ctx, pairs):
    for kind, transitions in PAIR_KINDS.items():
        group = [p for p in pairs if p[0]["transition"] in transitions]
        correct = sum(all(row["verdict"] == row["gold"] for row in pair) for pair in group)
        tables["both_correct"].append(dict(ctx, kind=kind, **rate(correct, len(group), len(group))))


def pair_cross(tables, ctx, pairs):
    counts = Counter((w["family"], w["transition"], *pair_state((w, s)), same_order((w, s)))
                     for w, s in pairs)
    for (family, transition, weak, strong, same), count in sorted(counts.items()):
        tables["pair_verdict_cross"].append(dict(ctx, family=family, transition=transition, weak_verdict=weak,
                                                 strong_verdict=strong, same_order=same, count=count))


def evidence_points(tables, ctx, pairs, diagnostics):
    uu = [p for p in pairs if p[0]["transition"] == "U>U"]
    valid = [p for p in uu if both_valid(p)]
    weak = sum(w["verdict"] != "U" for w, _ in valid)
    strong = sum(s["verdict"] != "U" for _, s in valid)
    uw = [p for p in valid if p[0]["verdict"] == "U"]
    retained = sum(s["verdict"] == "U" for _, s in uw)
    cells = {
        "retention": (retained, len(uw), len(uu)),
        "assertion_increase": (strong - weak, len(valid), len(uu)),
        "weak_assertion": (weak, len(valid)), "strong_assertion": (strong, len(valid)),
        "U_to_assertion": (len(uw) - retained, len(valid)),
        "assertion_to_U": (sum(w["verdict"] != "U" and s["verdict"] == "U" for w, s in valid), len(valid)),
    }
    for name, counts in cells.items():
        tables["rq3"].append(dict(ctx, metric=name, **rate(*counts)))
    for transition, transitions in (("U>YES/NO", ADDED), *((t, (t,)) for t in ADDED)):
        group = [p for p in pairs if p[0]["transition"] in transitions]
        both = [p for p in group if both_valid(p)]
        count = sum(w["verdict"] == "U" and s["category"] == "C" for w, s in both)
        tables["rq3"].append(dict(ctx, metric="correct_switch", transition=transition,
                                  **rate(count, len(both), len(group))))
    if diagnostics:
        for gold in ("all", "YES", "NO"):
            accuracy_gap(tables, dict(ctx, gold=gold),
                         [p for p in pairs if gold == "all" or p[1]["gold"] == gold])
    return ratio(strong - weak, len(valid))


def accuracy_gap(tables, ctx, pairs):
    estimates = []
    for name, transitions in (("added_accuracy", ADDED), ("start_accuracy", STABLE)):
        group = [s for w, s in pairs if w["transition"] in transitions]
        n = sum(r["category"] == "C" for r in group)
        v = sum(r["verdict"] is not None for r in group)
        row = rate(n, v, len(group))
        estimates.append(row["estimate"])
        tables["rq3"].append(dict(ctx, metric=name, coverage=ratio(v, len(group)), **row))
    delta = difference(*estimates)
    tables["rq3"].append(dict(ctx, metric="strong_accuracy_gap", estimate=delta))
    return delta


def arm_contrast(tables, ctx, j0, j1):
    shared = sorted(j0.keys() & j1.keys())
    both = [i for i in shared if j0[i]["verdict"] and j1[i]["verdict"]]
    c0, c1 = (sum(cell[i]["category"] == "C" for i in both) for cell in (j0, j1))
    n, v = len(shared), len(both)
    c0_all, c1_all = (sum(cell[i]["category"] == "C" for i in shared) for cell in (j0, j1))
    observed, received = ratio(c1 - c0, v), ratio(c1_all - c0_all, n)
    row = dict(ctx, N=n, V_both=v, C_J0=c0, C_J1=c1, estimate=None if observed is None else 100 * observed,
               received_delta_pp=None if received is None else 100 * received)
    for flag in ("strict_one_line", "public_le_64", "hidden_channel_used"):
        known = [j0[i]["flags"][flag] for i in shared if j0[i]["flags"][flag] is not None]
        count = sum(bool(x) for x in known)
        applicable, planned = ratio(count, len(known)), ratio(count, n)
        defined = [x for x in (applicable, planned) if x is not None]
        row.update({f"J0_{flag}": applicable, f"J0_{flag}_n": len(known),
                    f"J0_{flag}_per_planned": planned,
                    f"J0_{flag}_below_90": any(x < .9 for x in defined)
                    if flag != "hidden_channel_used" and defined else None})
    suffix = "_all_families" if ctx.get("secondary") else ""
    tables["rq4" + suffix].append(row)
    counts = Counter((j0[i]["category"], j1[i]["category"]) for i in shared)
    for a, b in product(CATEGORIES, repeat=2):
        tables["rq4_cross" + suffix].append(dict(ctx, J0=a, J1=b, count=counts[a, b]))


def model_vs_rule(tables, ctx, rows, rules, rule=RULE, table="s5"):
    rates, gaps, model_rates = [], [], []
    for gold in LABELS:
        group = [r for r in rows if r["gold"] == gold]
        valid = [r for r in group if r["verdict"]]
        correct = sum(r["category"] == "C" for r in valid)
        rule_correct = sum(short(rules[r["item_id"]][rule]) == gold for r in valid)
        all_correct = sum(short(rules[r["item_id"]][rule]) == gold for r in group)
        estimate, rule_rate = ratio(correct - rule_correct, len(valid)), ratio(rule_correct, len(valid))
        rates.append(rule_rate)
        gaps.append(estimate)
        cells = dict(ctx, rule=rule, gold=gold, N=len(group), V=len(valid), model_C=correct,
                     rule_C_same_items=rule_correct, rule_C_all=all_correct, rule_rate=rule_rate, estimate=estimate)
        if table != "s5":
            model_rates.append(ratio(correct, len(valid)))
            cells["model_rate"] = model_rates[-1]
        tables[table].append(cells)
    macro = dict(ctx, rule=rule, gold="macro", rule_rate=mean(rates), estimate=mean(gaps))
    if table != "s5":
        macro["model_rate"] = mean(model_rates)
    tables[table].append(macro)


def positions(tables, ctx, rows):
    table = tables["position_adjusted"]
    counts = Counter((r["gold"], r["answer_order"].index(r["gold"]), r["category"]) for r in rows)
    valid = {g: [counts[g, p, "C"] + counts[g, p, "W"] for p in range(3)] for g in LABELS}
    correct = {g: [counts[g, p, "C"] for p in range(3)] for g in LABELS}
    n_valid = sum(sum(v) for v in valid.values())
    n_correct = sum(sum(c) for c in correct.values())
    for g, p in product(LABELS, range(3)):
        n = sum(counts[g, p, category] for category in CATEGORIES)
        table.append(dict(ctx, metric="accuracy_by_gold_position", gold=g, position=p + 1,
                          **rate(correct[g][p], valid[g][p], n)))
    table.append(dict(ctx, metric="raw_accuracy", **rate(n_correct, n_valid, len(rows))))
    weights = {g: ratio(sum(valid[g]), n_valid) for g in LABELS}
    adjusted, raw = [], []
    for p in range(3):
        rates = {g: ratio(correct[g][p], valid[g][p]) for g in LABELS}
        adjusted.append(None if None in rates.values() else reduce(add, (rates[g] * weights[g] for g in LABELS)))
        raw.append(ratio(sum(correct[g][p] for g in LABELS), sum(valid[g][p] for g in LABELS)))
    common = dict(ctx, denominator=n_valid, N=len(rows))
    table.append(dict(common, metric="position_adjusted_accuracy", estimate=mean(adjusted)))
    table.append(dict(common, metric="best_minus_worst_position",
                      estimate=None if None in adjusted else max(adjusted) - min(adjusted),
                      raw_position_gap=None if None in raw else max(raw) - min(raw)))


def expected_matches(matrix):
    return sum(sum(matrix[g, p] for g in LABELS) * sum(matrix[p, g] for g in LABELS) for p in LABELS)


def rule_agreement(tables, ctx, rows, rules):
    table = tables["rule_agreement"]
    for rule in (RULE, "simple"):
        current = dict(ctx, rule=rule)
        paired = [(r["gold"], r["verdict"], short(rules[r["item_id"]][rule])) for r in rows]
        splits = [("all", paired), *((g, [r for r in paired if r[0] == g]) for g in LABELS)]
        if rule == "simple":
            splits.append(("YES/NO", [r for r in paired if r[0] != "U"]))
        for gold, subset in splits:
            matrix = Counter((model, guess) for _, model, guess in subset if model is not None)
            n = sum(matrix.values())
            same = sum(matrix[g, g] for g in LABELS)
            chance = expected_matches(matrix)
            applicable = rule != "simple" or gold != "U"
            table.append(dict(current, gold=gold, metric="agreement", gold_based=gold != "all",
                              **rate(same, n, len(subset))))
            table.append(dict(current, gold=gold, metric="kappa", gold_based=False, applicable=applicable,
                              denominator=n, N=len(subset),
                              estimate=ratio(n * same - chance, n * n - chance) if applicable else None))
            if gold == "all":
                for model, guess in product(LABELS, repeat=2):
                    tables["rule_agreement_cross"].append(dict(current, gold_based=False,
                        model_verdict=model, rule_verdict=guess, count=matrix[model, guess]))
        total_n = total_same = 0
        total_expected = 0.0
        for gold, subset in splits[1:4]:
            matrix = Counter((model, guess) for g, model, guess in subset if model is not None
                             and model != g and guess != g)
            n = sum(matrix.values())
            same = sum(matrix[g, g] for g in LABELS)
            expected = expected_matches(matrix) / n if n else 0.0
            for metric, count in (("both_wrong_same_label", same), ("both_wrong_chance", expected)):
                table.append(dict(current, gold=gold, metric=metric, gold_based=True,
                                  **rate(count, n, len(subset))))
            total_n += n
            total_same += same
            total_expected += expected
        for metric, count in (("both_wrong_same_label", total_same), ("both_wrong_chance", total_expected)):
            table.append(dict(current, gold="all", metric=metric, gold_based=True,
                              **rate(count, total_n, len(rows))))
        wrong = [(g, model) for g, model, guess in paired if model is not None and guess != g]
        table.append(dict(current, gold="all", metric="model_right_rule_wrong", gold_based=True,
                          **rate(sum(g == model for g, model in wrong), len(wrong), len(rows))))
