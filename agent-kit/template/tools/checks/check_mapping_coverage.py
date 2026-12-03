"""Stale-mapping check: do the values in the data still have an entry in the mapping / lookup table?

Typical failure: a new product code, account, cost centre or entity appears in the source, the lookup table is not updated,
the lookup returns nothing and the amount silently drops out of (or lands in "Other" in) the report. This check runs every
period against every reusable mapping and reports:
  - unmapped keys: values in the data with no entry in the mapping, with the row count and amount affected (missing_right),
  - new keys since the last period (their first appearance, whether or not they are mapped),
  - mapping entries no longer used (in the mapping, absent from this period and every period kept in history),
  - ambiguous entries (the same key mapped twice to different values) and entries that map to a blank value.
Pass = no unmapped keys, no ambiguous or blank entries. New keys and unused entries are shown for information (set
`fail_on_unused=True` to fail on unused entries too).

Key history is a small JSON file of the keys seen per period, stored in the period's validation folder (local, gitignored),
so "new since last period" and "no longer used" work without any data leaving the machine.

The result is recorded on a check node (record_run). Attach the reusable mapping to that node in Flow with
`attach_mapping(mapping_id, node_id, role="coverage_check")`: the mapping then shows this check's latest result and pass rate
in the Flow mappings library and in `list_mappings` / `get_mapping`.
"""
import json
from collections import defaultdict
from pathlib import Path

from check_common import Result, norm_key, num, period_add, fmt


def _norm(v, strip_zeros, fold_case):
    return norm_key(v, strip_zeros=strip_zeros, fold_case=fold_case)


def load_history(path):
    p = Path(path)
    return json.loads(p.read_text(encoding="utf8")) if p.is_file() else {}


def save_history(path, hist, period, keys, keep=24):
    hist = dict(hist)
    hist[period] = sorted(keys)
    for p in sorted(hist)[:-keep]:
        hist.pop(p)
    Path(path).write_text(json.dumps(hist, indent=1), encoding="utf8")


def mapping_coverage(data_rows, mapping_rows, data_key_col, mapping_key_col, amount_col=None, mapping_value_col=None,
                     period=None, history=None, unused_after_periods=3, strip_zeros=False, fold_case=True, fail_on_unused=False,
                     name="check_mapping_coverage", title=None, tolerance=0.005):
    """Compare the keys in `data_rows[data_key_col]` with `mapping_rows[mapping_key_col]`.
    `amount_col` (optional) totals the amount affected by each unmapped key. `history` is {period: [keys]} from load_history
    (the current period excluded). `period` is YYYYMM. Result rows: left = amount (or row count) in the data, right = the
    mapped value (None when missing)."""
    res = Result(name, title or "Mapping covers every value in the data (no stale or missing entries)", key_label=data_key_col,
                 value_label=amount_col or "rows", left_label="Data (amount or rows)", right_label="Mapping entry", tolerance=tolerance)
    nk = lambda v: _norm(v, strip_zeros, fold_case)   # noqa: E731
    history = history or {}
    # -- mapping side: ambiguous / blank entries
    entries = defaultdict(set)
    for r in mapping_rows:
        k = nk(r.get(mapping_key_col))
        if k:
            entries[k].add(str(r.get(mapping_value_col, "")).strip() if mapping_value_col else "")
    # -- data side
    cnt, amt, shown = defaultdict(int), defaultdict(float), {}
    for r in data_rows:
        raw = str(r.get(data_key_col, "")).strip()
        k = nk(raw)
        cnt[k] += 1
        amt[k] += (num(r.get(amount_col)) or 0.0) if amount_col else 0.0
        shown.setdefault(k, raw if raw else "(blank)")
    prior = None
    if history:
        pk = [p for p in sorted(history) if not period or p < period]
        prior = pk[-1] if pk else None
    prior_keys = {nk(x) for x in history.get(prior, [])} if prior else None
    unmapped = [k for k in cnt if k not in entries]
    for k in sorted(cnt, key=lambda x: (x in entries, -abs(amt[x]), x)):
        label = shown[k]
        left = round(amt[k], 6) if amount_col else cnt[k]
        new = prior_keys is not None and k not in prior_keys
        if k not in entries:
            why = "no mapping entry for %s (%d row%s%s)" % (label, cnt[k], "" if cnt[k] == 1 else "s",
                                                           ", amount %s" % fmt(round(amt[k], 6)) if amount_col else "")
            safe = "no mapping entry (%d row%s)" % (cnt[k], "" if cnt[k] == 1 else "s")
            res.add(label, left, None, status="missing_right", reason=why + ("; new since %s" % prior if new else ""),
                    safe_reason=safe + ("; new since %s" % prior if new else ""))
        elif len(entries[k]) > 1:
            res.add(label, left, " / ".join(sorted(entries[k]))[:80], status="mismatch",
                    reason="ambiguous: mapped to %d different values" % len(entries[k]))
        elif mapping_value_col and not next(iter(entries[k])):
            res.add(label, left, "", status="mismatch", reason="mapping entry has a blank value")
        else:
            res.add(label, left, next(iter(entries[k])) if mapping_value_col else "mapped", status="match",
                    reason="new since %s (mapped)" % prior if new else None)
    # -- mapping entries not used now or in recent history
    seen_recent = set(cnt)
    if history:
        for p in sorted(history)[-unused_after_periods:]:
            if not period or p != period:
                seen_recent |= {nk(x) for x in history[p]}
    unused = sorted(k for k in entries if k not in seen_recent)
    for k in unused:
        res.add(k, None, " / ".join(sorted(entries[k]))[:80] or "mapped", status="missing_left" if fail_on_unused else "match",
                reason="mapping entry not used in this period or the last %d kept" % unused_after_periods)
    # -- stats and summary
    new_keys = [shown[k] for k in cnt if prior_keys is not None and k not in prior_keys]
    res.stats = {"unmapped_keys": len(unmapped), "rows_affected": sum(cnt[k] for k in unmapped),
                 "amount_affected": round(sum(amt[k] for k in unmapped), 6), "new_keys": len(new_keys),
                 "unused_entries": len(unused), "data_keys": len(cnt), "mapping_entries": len(entries)}
    bad = len(unmapped) + sum(1 for k in cnt if k in entries and (len(entries[k]) > 1 or (mapping_value_col and not next(iter(entries[k])))))
    res.matched_override = bad == 0 and (not fail_on_unused or not unused) and bool(cnt)
    res.notes.append("Unmapped keys %d (rows %d%s); new keys since %s: %s; mapping entries no longer used: %d of %d." % (
        len(unmapped), res.stats["rows_affected"], ", amount %s" % fmt(res.stats["amount_affected"]) if amount_col else "",
        prior or "(no history)", len(new_keys) if prior_keys is not None else "n/a", len(unused), len(entries)))
    res.warnings.append("%d unmapped, %d new, %d unused" % (len(unmapped), len(new_keys), len(unused)))
    return res


def prior_period(period):
    return period_add(period, -1)
