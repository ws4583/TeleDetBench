"""Map scorer tables to the published leaderboard column schema."""

RATE = ("estimate", "numerator", "denominator", "N")
ARM_CONTRAST_FIELDS = ("estimate", "N", "V_both", "C_J0", "C_J1", "received_delta_pp")
TABLES = ("rq12", "confusion", "terminal_shares", "rq3", "rq4", "rq4_all_families",
          "pair_coherence", "s5", "a_equal_family", "position_adjusted",
          "both_correct", "rule_comparison", "checker", "checker_differences")


def leaderboard_columns(name, row):
    scope = row.get("scope", "all")
    if scope not in {"all", "core", "common"} or row.get("level", "all") != "all":
        return {}
    if name in {"s5", "rule_comparison"} and row.get("arm") == "J0":
        return {}
    columns = {}
    if name == "rq12":
        columns = {f"{scope}_{row['metric']}_{field}": row.get(field) for field in RATE}
    elif name == "confusion":
        columns = {f"{scope}_confusion_{row['gold']}_{row['prediction']}": row["count"]}
    elif name == "terminal_shares" and row["gold"] == "all":
        columns = {f"{scope}_terminal_{row['category']}": row["count"]}
    elif name.startswith("rq4"):
        columns = {f"{scope}_J1_minus_J0_{field}": row[field] for field in ARM_CONTRAST_FIELDS}
    elif name == "pair_coherence" and row["same_order"] == row["transition"] == "all" and row["metric"] in {
            "both_valid", "contradictory_flips", "retreats", "violations"}:
        columns = {f"{scope}_pair_{row['metric']}_{field}": row[field] for field in RATE}
    elif name == "rq3" and row["metric"] in {"D", "assertion_increase", "retention"}:
        columns = {f"{scope}_evidence_{row['metric']}": row["estimate"]}
    elif name == "a_equal_family":
        columns = {"core_evidence_assertion_increase_equal_family": row["estimate"]}
    elif name == "s5" and row["gold"] == "macro":
        columns = {"core_rule_difference": row["estimate"], "core_rule_rate": row["rule_rate"]}
    elif name == "rq3" and row["metric"] in {"weak_assertion", "strong_assertion"}:
        columns = {f"{scope}_{row['metric']}_{field}": row[field] for field in RATE}
    elif name == "both_correct" and row["kind"] == "all":
        columns = {f"{scope}_both_correct_{field}": row[field] for field in RATE}
    elif name == "rule_comparison" and row["gold"] == "macro" and row["rule"] == "range_rule":
        columns = {"core_range_rule_difference": row["estimate"], "core_range_rule_rate": row["rule_rate"]}
    elif name == "rule_comparison" and row["gold"] == "macro":
        columns = {"core_rule_difference": row["estimate"], "core_rule_rate": row["rule_rate"]}
    elif name in {"checker", "checker_differences"} and row["population"] == "all":
        prefix = ("checker_difference" if name == "checker_differences" else
                  "checker_assisted_accuracy" if row["policy"] == "pipeline" else "model_alone_accuracy")
        columns = {f"{prefix}_{field}": row[field] for field in RATE}
    elif name == "position_adjusted" and row["metric"] in {
            "position_adjusted_accuracy", "best_minus_worst_position"}:
        columns = {row["metric"]: row["estimate"]}
    return columns
