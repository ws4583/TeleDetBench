"""Enclose byte-weighted TCP share and replay the compact IP partition."""

from fractions import Fraction
from functools import lru_cache
from math import ceil, floor

FIELDS = ("bytes", "active_ips", "stored_mean_ratio")
EXACT_SMALL_BYTES = 12


def _conserve(rows):
    groups = rows[1:]
    for key in FIELDS[:2]:
        missing = [row for row in groups if key not in row]
        subtotal = sum(row.get(key, 0) for row in groups)
        if not missing:
            rows[0].setdefault(key, subtotal)
        elif len(missing) == 1 and key in rows[0]:
            missing[0][key] = rows[0][key] - subtotal


def _mean_ok(row, count, stored):
    if "stored_mean_ratio" not in row:
        return True
    midpoint = 100 * Fraction(row["stored_mean_ratio"])
    return abs(stored - count * midpoint) <= count


def _merge_extrema(target, key, low, high):
    previous = target.get(key)
    if previous is not None:
        low, high = min(previous[0], low), max(previous[1], high)
    target[key] = low, high


@lru_cache(maxsize=16)
def _ip_totals(total):
    """Exact extrema indexed by (number of IPs, sum of stored percentages)."""
    groups = [{(0, 0): (0, 0)}]
    for size in range(1, total + 1):
        result = {}
        for allocated in range(1, size + 1):
            for stored in range(101):
                lo = max(0, ceil(Fraction((stored - 1) * allocated, 100)))
                hi = min(allocated, floor(Fraction((stored + 1) * allocated, 100)))
                if lo <= hi:
                    for (count, cents), (a, b) in groups[size - allocated].items():
                        _merge_extrema(result, (count + 1, cents + stored), a + lo, b + hi)
        groups.append(result)
    return tuple(groups)


def _small_range(rows, total):
    tables = _ip_totals(total)
    states = {(0, 0, 0): (0, 0)}
    for row in rows[1:] or rows:
        local = []
        for size in range(1, total + 1):
            if size != row.get("bytes", size):
                continue
            for (count, stored), (lo, hi) in tables[size].items():
                if count == row.get("active_ips", count) and _mean_ok(row, count, stored):
                    local.append((size, count, stored, lo, hi))
        next_states = {}
        for (size, count, stored), (low, high) in states.items():
            for local_size, n, cents, lo, hi in local:
                if size + local_size <= total:
                    _merge_extrema(next_states, (size + local_size, count + n, stored + cents),
                                   low + lo, high + hi)
        states = next_states
    parent = rows[0]
    ranges = [(lo, hi) for (size, count, stored), (lo, hi) in states.items()
              if size == total and count == parent.get("active_ips", count) and _mean_ok(parent, count, stored)]
    if not ranges:
        raise ValueError("Citations have no feasible TCP world")
    return (Fraction(min(lo for lo, _ in ranges), total),
            Fraction(max(hi for _, hi in ranges), total))


def _ip_bytes_bounds(size, stored):
    lo, hi = max(0, stored - 1), min(100, stored + 1)
    return ((size * lo + 99) // 100, size * hi // 100)


def _two_ip_ranges(total, first, second, fixed_size):
    """Two-IP byte extremes across all compatible splits of the byte total."""
    if fixed_size is not None:
        a, b = _ip_bytes_bounds(fixed_size, first), _ip_bytes_bounds(total - fixed_size, second)
        if a[0] <= a[1] and b[0] <= b[1]:
            yield a[0] + b[0], a[1] + b[1]
        return

    growth_first = min(100, first + 1) - max(0, first - 1)
    growth_second = min(100, second + 1) - max(0, second - 1)
    # On each residue class, t bounds are affine in the number of 100-byte steps.
    for initial in range(1, min(100, total - 1) + 1):
        a = _ip_bytes_bounds(initial, first)
        b = _ip_bytes_bounds(total - initial, second)
        need = -((a[1] - a[0]) // growth_first)
        allow = (b[1] - b[0]) // growth_second
        low, high = max(0, need), min((total - initial - 1) // 100, allow)
        if low <= high:
            lower_slope = max(0, first - 1) - max(0, second - 1)
            upper_slope = min(100, first + 1) - min(100, second + 1)
            yield (a[0] + b[0] + min(low * lower_slope, high * lower_slope),
                   a[1] + b[1] + max(low * upper_slope, high * upper_slope))


def two_ip_tcp_range(citations):
    """Resolve tighter bounds exactly for projected requests with two active IPs."""
    rows = [dict(row) for row in citations]
    if len(rows) > 1:
        _conserve(rows)
    parent = rows[0]
    total = parent.get("bytes")
    if parent.get("active_ips") != 2 or total is None:
        return None

    combined = rows if len(rows) < 3 else [parent]
    split = rows[1:] if len(rows) == 3 else [{}, {}]
    first_stored, second_stored = ([k for k in range(101) if _mean_ok(row, 1, k)] for row in split)
    low, high = total + 1, -1
    for first in first_stored:
        for second in second_stored:
            if all(_mean_ok(row, 2, first + second) for row in combined):
                for a, b in _two_ip_ranges(total, first, second, split[0].get("bytes")):
                    low, high = min(low, a), max(high, b)
    if low > high:
        raise ValueError("Citations have no feasible TCP world")
    return Fraction(low, total), Fraction(high, total)


def _share_enclosure(row, *, integer=True):
    if "stored_mean_ratio" not in row:
        return Fraction(0), Fraction(1)
    count = row.get("active_ips")
    total = row.get("bytes")
    if count is None and total is None:
        return Fraction(0), Fraction(1)
    midpoint = Fraction(row["stored_mean_ratio"])
    slack = Fraction(1, 50)
    if count is None:
        # At most total IPs, with no constraint on how bytes are distributed.
        return max(0, 1 - total * (1 - midpoint + slack)), min(1, total * (midpoint + slack))
    sum_low = count * max(0, midpoint - slack)
    sum_high = count * min(1, midpoint + slack)
    if total is None:
        return max(0, sum_low - count + 1), min(1, sum_high)
    lo = sum_low + (total - count) * max(0, sum_low - count + 1)
    hi = sum_high + (total - count) * min(1, sum_high)
    if integer:
        return Fraction(ceil(lo), total), Fraction(floor(hi), total)
    return Fraction(lo, total), Fraction(hi, total)


def tcp_range(citations):
    """Return the sound enclosure and whether its endpoints are exact."""
    rows = [dict(row) for row in citations]
    if len(rows) > 1:
        _conserve(rows)
    total = rows[0].get("bytes")
    if total is not None and total <= EXACT_SMALL_BYTES:
        return (*_small_range(rows, total), True)

    if all(row.keys() >= set(FIELDS) for row in rows):
        lo, hi = _share_enclosure(rows[0])
        if len(rows) > 1:
            bounds = [(row["bytes"], *_share_enclosure(row, integer=False)) for row in rows[1:]]
            lo = max(lo, Fraction(ceil(sum(size * low for size, low, _ in bounds)), total))
            hi = min(hi, Fraction(floor(sum(size * high for size, _, high in bounds)), total))
        if lo > hi:
            raise ValueError("Empty TCP bounds")
        # With one IP, each integer endpoint in the interval is attainable.
        return lo, hi, rows[0]["active_ips"] == 1

    lower, upper = _share_enclosure(rows[0])
    groups = rows[1:]
    if groups:
        ranges = [(row.get("bytes"), *_share_enclosure(row)) for row in groups]
        if total is None:
            lower = max(lower, min(lo for _, lo, _ in ranges))
            upper = min(upper, max(hi for _, _, hi in ranges))
        else:
            known = [(size, lo, hi) for size, lo, hi in ranges if size is not None]
            unknown = [(lo, hi) for size, lo, hi in ranges if size is None]
            unallocated = total - sum(size for size, _, _ in known)
            lo = sum(size * lo for size, lo, _ in known)
            hi = sum(size * hi for size, _, hi in known)
            if unknown:
                lo += unallocated * min(a for a, _ in unknown)
                hi += unallocated * max(b for _, b in unknown)
            lower = max(lower, Fraction(ceil(lo), total))
            upper = min(upper, Fraction(floor(hi), total))
    return lower, upper, lower == upper


def group_totals(group):
    """Expand multiplicities algebraically and verify each IP profile."""
    keys = ("b1", "T1", "k1", "s", "full", "rem", "small")
    if not isinstance(group, dict) or set(group) != set(keys):
        raise ValueError("Expected a compact TCP group")
    if any(type(v) is not int for v in group.values()):
        raise ValueError("TCP groups require integer values")
    b, tcp, stored, s, full, rem, small = (group[key] for key in keys)
    if not (s >= 1 and 0 <= rem < 100 and 0 <= full <= full + bool(rem) <= small):
        raise ValueError("Invalid replicated IP groups")
    if rem * s % 100:
        raise ValueError("Residual TCP count is not integral")
    if not (b >= 1 and 0 <= tcp <= b and 0 <= stored <= 100 and abs(100 * tcp - stored * b) <= b):
        raise ValueError("IP violates bytes or stored share tolerance")
    return b + s * small, tcp + s * full + rem * s // 100, stored + 100 * full + rem, 1 + small


def tcp_quantity(question, world):
    """Verify partition coverage, both rounded means and byte/IP conservation."""
    rows = question["rows"]
    if not isinstance(world, list) or len(world) != max(1, len(rows) - 1):
        raise ValueError("Expected one TCP group per partition row")

    def check(row, counts):
        size, _, stored, count = counts
        fields = row["fields"]
        if size != fields["bytes"] or count != fields["active_ips"] or not _mean_ok(fields, count, stored):
            raise ValueError(f"{row['row_id']} completion violates bytes, active IPs or stored mean")

    totals = [group_totals(group) for group in world]
    for row, counts in zip(rows[1:] or rows, totals, strict=True):
        check(row, counts)
    combined = tuple(map(sum, zip(*totals, strict=True)))
    check(rows[0], combined)
    return Fraction(combined[1], combined[0])
