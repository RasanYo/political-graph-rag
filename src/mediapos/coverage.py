"""Per-outlet Swissdox coverage verdict, as fixed in docs/continuous_pull_spec.md § 8.

The test looks for HOLES IN THE ARCHIVE, not for outlets that publish little.
The thresholds were confirmed with the user on 2026-12-04, before the
continuous counts were read, and do not move once the pull has run.

An outlet's series is its code or, spliced ("TLM>NNTLM"), the print code up to
the last month of the test period in which it has at least one article, then
the online code. Months run from TEST_FROM to TEST_TO; Oct-Nov 2026 are left
out because of Swissdox's ingestion lag.
"""

from __future__ import annotations

from statistics import median
from typing import Any

from .pull import months

TEST_FROM, TEST_TO = "2017-01", "2026-09"  # 117 months

MIN_MEDIAN = 100  # rule 1: M >= 100 articles per month
HALF_WINDOW = 6  # local median over t-6 .. t+6, cut at the ends
MIN_WINDOW = 7  # a cut window is never shorter than this
THIN_RATIO = 0.25  # a month is thin if count < 0.25 * m(t)
MAX_RUN = 3  # rule 3: fails on a run of 3 or more consecutive thin months
MAX_THIN = 6  # rule 4: at most 6 thin months in total


def series(
    counts: dict[str, dict[str, int]], codes: list[str], test_months: list[str]
) -> tuple[list[int], list[str], str | None]:
    """Monthly counts of one outlet, the code used each month, the splice month.

    `counts[code][month]`; a missing month is zero. For a spliced outlet the
    splice month is the first month taken from the online code (None if the
    print code covers the whole period, or never appears).
    """
    if len(codes) == 1:
        c = codes[0]
        return (
            [counts.get(c, {}).get(m, 0) for m in test_months],
            [c] * len(test_months),
            None,
        )
    if len(codes) != 2:
        raise ValueError(f"a series splices at most two codes: {codes}")
    print_code, online_code = codes
    present = [m for m in test_months if counts.get(print_code, {}).get(m, 0) > 0]
    last_print = present[-1] if present else None
    used = [
        print_code if last_print is not None and m <= last_print else online_code
        for m in test_months
    ]
    values = [
        counts.get(c, {}).get(m, 0) for c, m in zip(used, test_months, strict=True)
    ]
    # A splice exists only if both codes contribute: the print code appears,
    # and stops before the end of the period.
    spliced = last_print is not None and last_print < test_months[-1]
    splice = test_months[test_months.index(last_print) + 1] if spliced else None
    return values, used, splice


def local_medians(values: list[int]) -> list[float]:
    """m(t): the median over the 13 months centred on t, cut at the ends."""
    out = []
    for t in range(len(values)):
        window = values[max(0, t - HALF_WINDOW) : t + HALF_WINDOW + 1]
        if len(window) < MIN_WINDOW:
            raise ValueError(f"window of {len(window)} months at t={t}")
        out.append(float(median(window)))
    return out


def longest_run(flags: list[bool]) -> int:
    best = run = 0
    for flag in flags:
        run = run + 1 if flag else 0
        best = max(best, run)
    return best


def verdict(
    counts: dict[str, dict[str, int]],
    codes: list[str],
    test_from: str = TEST_FROM,
    test_to: str = TEST_TO,
) -> dict[str, Any]:
    """Apply the four rules to one outlet; return every number behind the verdict."""
    test_months = months(test_from, test_to)
    values, used, splice = series(counts, codes, test_months)
    m_t = local_medians(values)
    thin = [v < THIN_RATIO * m for v, m in zip(values, m_t, strict=True)]
    big_m = float(median(values))
    zeros = [m for m, v in zip(test_months, values, strict=True) if v == 0]
    run = longest_run(thin)

    near_splice: set[str] = set()
    if splice is not None:
        i = test_months.index(splice)
        near_splice = set(test_months[max(0, i - 1) : i + 1])

    thin_months = []
    for i, month in enumerate(test_months):
        if not thin[i]:
            continue
        entry = {
            "month": month,
            "count": values[i],
            "local_median": m_t[i],
            "code": used[i],
            "at_splice": month in near_splice,
        }
        if month in near_splice:
            entry["both_codes"] = {c: counts.get(c, {}).get(month, 0) for c in codes}
        thin_months.append(entry)

    rules = {
        "1_median_at_least_100": big_m >= MIN_MEDIAN,
        "2_no_zero_month": not zeros,
        "3_no_run_of_3_thin": run < MAX_RUN,
        "4_at_most_6_thin": sum(thin) <= MAX_THIN,
    }
    return {
        "codes": codes,
        "splice_month": splice,
        "n_months": len(test_months),
        "M": big_m,
        "zero_months": zeros,
        "n_thin": sum(thin),
        "longest_thin_run": run,
        "thin_months": thin_months,
        "rules": rules,
        "failed_rules": [name for name, ok in rules.items() if not ok],
        "verdict": "pass" if all(rules.values()) else "fail",
    }
