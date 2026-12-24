"""Compute time-family intervals and replay complete nonnegative byte assignments."""

from functools import lru_cache
from itertools import combinations, groupby, product
from math import inf


def group_interval(size, low, high, attained):
    free = size - len(attained)
    if free < 0 or any(not low <= value <= high for value in attained):
        return None
    fixed = sum(attained)
    if not free:
        return fixed, fixed
    if low > high:
        return None
    return fixed + free * low, fixed + free * high


def block_interval(fields, size, inside, cutoff=None):
    floor, ceiling = fields.get("min_bytes", 0), fields.get("max_bytes", inf)
    total = fields.get("total_bytes")
    anchors = {fields[key] for key in ("min_bytes", "max_bytes") if key in fields}
    if cutoff is None:
        # The selected slots can contain any subset of the attained endpoints.
        subsets = (set(values) for n in range(len(anchors) + 1) for values in combinations(anchors, n))
        partitions = ((subset, anchors - subset) for subset in subsets)
        top, bottom = ceiling, floor
    else:
        # To test a low-bin population, put each endpoint on its required side.
        low = {v for v in anchors if v <= cutoff}
        partitions = [(low, anchors - low)]
        top, bottom = min(ceiling, cutoff), max(floor, cutoff + 1)

    intervals = []
    for within, outside in partitions:
        a = group_interval(inside, floor, top, within)
        b = group_interval(size - inside, bottom, ceiling, outside)
        if a is not None and b is not None:
            lo, hi = a if total is None else (max(a[0], total - b[1]), min(a[1], total - b[0]))
            if lo <= hi:
                intervals.append((lo, hi))
    return intervals


@lru_cache(maxsize=2)
def run_profiles(size):
    profiles = [set() for _ in range(size + 1)]
    for mask in product("01", repeat=size):
        runs = "".join(mask).split("0")
        profiles[mask.count("1")].add((len(runs[0]), len(runs[-1]), max(map(len, runs))))
    return profiles


def persistence_bounds(rows, size, limit):
    """Exact longest-run extrema over feasible per-block low/high populations."""
    states = {0: (0, 0)}
    profiles = run_profiles(size)
    for fields in rows:
        following = {}
        for count, patterns in enumerate(profiles):
            if not block_interval(fields, size, count, limit):
                continue
            for head, tail, peak in patterns:
                for suffix, (lower, upper) in states.items():
                    end = suffix + size if tail == size else tail
                    new_peak = max(peak, suffix + head)
                    lo, hi = following.get(end, (inf, 0))
                    following[end] = min(lo, max(lower, new_peak)), max(hi, upper, new_peak)
        states = following
    if not states:
        raise ValueError("No feasible persistence assignment")
    return min(lo for lo, _ in states.values()), max(hi for _, hi in states.values())


def percentile_bounds(fields, size, rank, limit):
    """Bound the qualifying population of a block by its order statistic and count bucket."""
    lower, upper = fields.get("count_lower", 0), fields.get("count_upper", size)
    if "p90_bytes" in fields:
        if fields["p90_bytes"] <= limit:
            lower = max(lower, rank)
        else:
            upper = min(upper, rank - 1)
    if not 0 <= lower <= upper <= size:
        raise ValueError("Count bounds contradict the displayed percentile")
    return lower, upper


def time_bounds(question, projected, minutes):
    """Bound persistence, partial sums, maxima, percentile counts or sampled-window totals."""
    family = question["family"]
    size = 60 // minutes
    if family == "persistence":
        return persistence_bounds(projected, size, question["limit"])
    if family == "sampling":
        samples = sum(row.get("bytes", 0) for row in projected)
        total = next((row["total_bytes"] for row in projected if "total_bytes" in row), None)
        if total is None:
            return samples, inf
        if total < samples:
            raise ValueError("Total is smaller than the sum of displayed samples")
        return total, total
    if family == "maximum":
        lows, highs = [], []
        for row in projected:
            total = row.get("total_bytes")
            if "max_bytes" in row:
                peak = row["max_bytes"]
                if total is not None and not peak <= total <= size * peak:
                    raise ValueError("Maximum and total are incompatible")
                lows.append(peak)
                highs.append(peak)
            else:
                lows.append(0 if total is None else (total + size - 1) // size)
                highs.append(inf if total is None else total)
        return max(lows), max(highs)
    if family == "percentile":
        rank = 11 if minutes == 10 else 8
        bounds = [percentile_bounds(fields, 2 * size, rank, question["limit"]) for fields in projected]
    else:
        start, stop = question["claim"]["window"]
        bounds = []
        for row, fields in zip(question["rows"], projected, strict=True):
            a, b = row["window"]
            width = max(0, min(b, stop) - max(a, start)) // minutes
            intervals = block_interval(fields, size, width)
            if not intervals:
                raise ValueError(f"{row['row_id']} has no feasible sum")
            bounds.append((min(lo for lo, _ in intervals), max(hi for _, hi in intervals)))
    return sum(lo for lo, _ in bounds), sum(hi for _, hi in bounds)


def time_quantity(question, world, minutes):
    """Replay all displayed time aggregates and return the quantity in the claim."""
    family = question["family"]
    length = (120 if family == "sampling" else 360) // minutes
    if (not isinstance(world, list) or len(world) != length
            or any(type(value) is not int or value < 0 for value in world)):
        raise ValueError(f"Expected {length} nonnegative integer byte counts")
    limit = question.get("limit")
    rank = 11 if minutes == 10 else 8
    for row in question["rows"]:
        start, stop = (minute // minutes for minute in row["window"])
        block = world[start:stop]
        for field, expected in row["fields"].items():
            if field == "count_lower":
                matches = expected <= sum(value <= limit for value in block)
            elif field == "count_upper":
                matches = sum(value <= limit for value in block) <= expected
            else:
                if field == "p90_bytes" and minutes == 10 and block != sorted(block):
                    raise ValueError("CESNET percentile completion bins must be sorted within each block")
                actual = {
                    "total_bytes": sum, "min_bytes": min, "max_bytes": max,
                    "p90_bytes": lambda b: sorted(b)[rank - 1], "bytes": lambda b: b[0],
                }[field](block)
                matches = actual == expected
            if not matches:
                raise ValueError(f"{row['row_id']} completion violates {field}")
    if family == "persistence":
        return max((sum(1 for _ in group) for low, group in groupby(v <= limit for v in world) if low), default=0)
    if family == "percentile":
        return sum(value <= limit for value in world)
    if family == "maximum":
        return max(world)
    start, stop = (minute // minutes for minute in question["claim"]["window"])
    return sum(world[start:stop])
