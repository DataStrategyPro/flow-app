"""Accounting integrity checks for financial data. Build these by default whenever the data is a ledger, trial balance,
journal listing, statement, subledger, intercompany or FX schedule. Each check is a function returning a `Result`
(see check_common.py); each one is meant to be run every period as a permanent `check_` script and recorded to Flow as
a check node with a run per period.

Rows are lists of dicts with lowercase snake_case column names (check_common.load_rows does that). Amount columns may be
numbers or text such as "1,234.50" or "(1,234.50)". Every check takes `tolerance` (default 0.005; for rounding-aware
comparison see `rounding_within_tolerance`). Sign convention words used below:
  - "debit_positive": debits are positive, credits negative (a ledger / trial balance with one signed amount column).
  - "natural": every account class is shown as a positive number in its natural direction (assets, expenses as
    debit balances; liabilities, equity, income as credit balances).

Implemented checks (name: what it proves):
  debits_equal_credits               total debits = total credits per journal / entity / period (or a signed trial balance nets to zero)
  balance_sheet_balances             assets = liabilities + equity per entity and period
  month_on_month_movement            account movement vs the prior period within configurable % and absolute thresholds
  opening_consistent_across_periods  opening / prior-year / comparative figures do not change between reporting periods
  roll_forward                       closing balance of one period = opening balance of the next (and opening + movement = closing)
  subledger_to_gl                    subledger totals = the GL control account
  detail_sums_to_totals              detail rows add up to their reported subtotals and totals
  intercompany_eliminates            intercompany balances between each entity pair net to zero
  pnl_ties_to_retained_earnings      net income for the period = movement in retained earnings (less other movements)
  completeness                       no missing periods or accounts; row counts plausible against prior period / minimum
  duplicate_journals                 repeated journal numbers and identical lines posted under different journals
  sign_conventions                   balances have the sign the account class expects (abnormal balances are listed)
  fx_translation_consistency         reporting amount = local amount x rate; one rate per currency and period
  rounding_within_tolerance          two sets of figures differ only by rounding; cumulative rounding drift is bounded
"""
from collections import defaultdict

from check_common import Result, norm_period, norm_key, num, period_add, fmt

DEFAULT_TOL = 0.005


def _key(r, cols):
    cols = [cols] if isinstance(cols, str) else cols
    return "|".join(str(r.get(c, "")).strip() for c in cols) if cols else "all"


def _sum_by(rows, group, col):
    out = defaultdict(float)
    for r in rows:
        v = num(r.get(col))
        out[_key(r, group)] += v or 0.0
    return out


def _bad_numbers(res, rows, cols, label):
    "Rows with a non-numeric value in an amount column cannot be checked silently: report how many."
    n = sum(1 for r in rows for c in cols if r.get(c) not in (None, "") and num(r.get(c)) is None)
    if n:
        res.warn("%d non-numeric value(s) in %s treated as 0" % (n, label))


def debits_equal_credits(rows, debit_col=None, credit_col=None, amount_col=None, group_by=("journal_id",), tolerance=DEFAULT_TOL,
                         also_overall=True):
    """Debits = credits. Either two columns (debit_col, credit_col) or one signed amount column (debit positive) that must net
    to zero. Grouped by `group_by` (journal id, entity, period...). Add an overall row too when `also_overall`."""
    res = Result("check_debits_equal_credits", "Total debits equal total credits (signed trial balance nets to zero)",
                 key_label=" + ".join(group_by) if group_by else "all", value_label="debits vs credits", left_label="Debits",
                 right_label="Credits", tolerance=tolerance)
    if amount_col:
        _bad_numbers(res, rows, [amount_col], amount_col)
        d, c = defaultdict(float), defaultdict(float)
        for r in rows:
            v = num(r.get(amount_col)) or 0.0
            (d if v >= 0 else c)[_key(r, group_by)] += abs(v)
    else:
        _bad_numbers(res, rows, [debit_col, credit_col], "debit / credit columns")
        d, c = _sum_by(rows, group_by, debit_col), _sum_by(rows, group_by, credit_col)
    for k in sorted(set(d) | set(c)):
        res.add(k, round(d.get(k, 0.0), 6), round(c.get(k, 0.0), 6),
                reason="debits and credits differ by %s" % fmt(round(d.get(k, 0.0) - c.get(k, 0.0), 6)))
    if also_overall and group_by:
        res.add("ALL", round(sum(d.values()), 6), round(sum(c.values()), 6), reason="overall debits and credits differ")
    return res


def balance_sheet_balances(rows, class_col, amount_col, group_by=("entity", "period"), assets=("asset", "assets"),
                           liabilities=("liability", "liabilities"), equity=("equity",), convention="natural", tolerance=DEFAULT_TOL):
    """Assets = liabilities + equity per group. convention "natural": all three positive in their natural direction.
    "debit_positive": credits are negative, so assets + liabilities + equity must net to zero (left = assets, right = -(L + E))."""
    res = Result("check_balance_sheet_balances", "Assets equal liabilities plus equity", key_label=" + ".join(group_by),
                 value_label="assets vs liabilities + equity", left_label="Assets", right_label="Liabilities + equity",
                 tolerance=tolerance)
    _bad_numbers(res, rows, [amount_col], amount_col)
    A, L, E = ({norm_key(x) for x in s} for s in (assets, liabilities, equity))
    a, le, seen = defaultdict(float), defaultdict(float), set()
    unk = 0
    for r in rows:
        cls, k, v = norm_key(r.get(class_col)), _key(r, group_by), num(r.get(amount_col)) or 0.0
        seen.add(k)
        if cls in A:
            a[k] += v
        elif cls in L or cls in E:
            le[k] += v if convention == "natural" else -v
        else:
            unk += 1
    if unk:
        res.warn("%d row(s) with an account class outside assets / liabilities / equity ignored (income and expense belong in equity via retained earnings)" % unk)
    for k in sorted(seen):
        res.add(k, round(a[k], 6), round(le[k], 6), reason="assets differ from liabilities + equity by %s" % fmt(round(a[k] - le[k], 6)))
    return res


def month_on_month_movement(rows, key_col, period_col, value_col, pct_threshold=0.25, abs_threshold=0.0, min_abs=0.0,
                            overrides=None, current_period=None, flag_new=True, tolerance=DEFAULT_TOL):
    """Flag accounts whose value moved more than `pct_threshold` (0.25 = 25%) AND more than `abs_threshold` against the prior
    period (a breach needs both; set abs_threshold 0 for percentage-only). Movements smaller than `min_abs` are ignored.
    `overrides` = {key: {"pct": 0.5, "abs": 10000}} for noisy or sensitive accounts. Checks `current_period` (YYYYMM; default the
    latest period in the data) against the previous month. Accounts new or gone vs the prior month are reported (missing_left =
    new this period, missing_right = absent this period)."""
    overrides = overrides or {}
    res = Result("check_month_on_month_movement", "Month-on-month movement within thresholds (pct %.0f%%, abs %s)" % (
        pct_threshold * 100, fmt(float(abs_threshold))), key_label=key_col, value_label=value_col, left_label="Prior period",
        right_label="Current period", tolerance=tolerance)
    _bad_numbers(res, rows, [value_col], value_col)
    by = defaultdict(lambda: defaultdict(float))
    for r in rows:
        p = norm_period(r.get(period_col))
        if p:
            by[p][_key(r, key_col)] += num(r.get(value_col)) or 0.0
    if not by:
        res.warn("no rows with a valid period")
        return res
    cur = current_period or max(by)
    prev = period_add(cur, -1)
    if prev not in by:
        res.warn("prior period %s has no data: nothing to compare" % prev)
        return res
    res.notes.append("Compared %s with %s." % (cur, prev))
    for k in sorted(set(by[cur]) | set(by[prev])):
        o = overrides.get(k, {})
        pct, ab = o.get("pct", pct_threshold), o.get("abs", abs_threshold)
        if k not in by[prev]:
            res.add(k, None, round(by[cur][k], 6), status="missing_left" if flag_new else "match", reason="new account this period")
            continue
        if k not in by[cur]:
            res.add(k, round(by[prev][k], 6), None, status="missing_right" if flag_new else "match", reason="account has no value this period")
            continue
        p0, c0 = by[prev][k], by[cur][k]
        delta = c0 - p0
        rel = (abs(delta) / abs(p0)) if p0 else (float("inf") if delta else 0.0)
        breach = abs(delta) > min_abs and rel > pct and abs(delta) > ab
        res.add(k, round(p0, 6), round(c0, 6), status="mismatch" if breach else "match",
                reason=("moved %s (%s) vs limits %.0f%% and %s" % (fmt(round(delta, 6)), "n/a" if rel == float("inf") else "%.0f%%" % (rel * 100),
                                                                  pct * 100, fmt(float(ab)))) if breach else None)
    return res


def opening_consistent_across_periods(rows, key_col, period_col, opening_col, fy_start_month=1, tolerance=DEFAULT_TOL):
    """The opening balance (start of financial year) or prior-year comparative for a key must be identical in every reporting
    period of the same financial year. Left = first period's figure, right = a later period's figure. Use for balance-sheet
    opening columns, 'prior year' comparatives, and YTD bases."""
    from check_common import fy_of
    res = Result("check_opening_consistent_across_periods", "Opening / prior-year figures are the same in every reporting period",
                 key_label="%s + period" % key_col, value_label=opening_col, left_label="First period of the year",
                 right_label="Later period", tolerance=tolerance)
    _bad_numbers(res, rows, [opening_col], opening_col)
    fig = defaultdict(lambda: defaultdict(float))
    for r in rows:
        p = norm_period(r.get(period_col))
        if p:
            fig[(fy_of(p, fy_start_month), _key(r, key_col))][p] += num(r.get(opening_col)) or 0.0
    for (fy, k), per in sorted(fig.items()):
        ps = sorted(per)
        for p in ps[1:]:
            res.add("%s|FY%s|%s" % (k, fy, p), round(per[ps[0]], 6), round(per[p], 6),
                    reason="opening figure changed between %s and %s" % (ps[0], p))
    if not res.rows and rows:
        res.warn("fewer than two periods per key and financial year: nothing to compare yet")
        res.matched_override = True      # e.g. the first month of a financial year
    return res


def roll_forward(rows, key_col, period_col, opening_col, closing_col, movement_col=None, tolerance=DEFAULT_TOL):
    """Closing balance of period N = opening balance of period N+1, for every key. When `movement_col` is given also
    opening + movement = closing inside each period. Gaps in the period sequence are reported (missing_right)."""
    res = Result("check_roll_forward", "Closing balance equals next period's opening balance", key_label="%s + period" % key_col,
                 value_label="closing vs next opening", left_label="Closing (period N)", right_label="Opening (period N+1)",
                 tolerance=tolerance)
    _bad_numbers(res, rows, [opening_col, closing_col] + ([movement_col] if movement_col else []), "opening / closing / movement")
    data = defaultdict(dict)   # key -> period -> [opening, closing, movement]
    for r in rows:
        p = norm_period(r.get(period_col))
        if p:
            t = data[_key(r, key_col)].setdefault(p, [0.0, 0.0, 0.0])
            t[0] += num(r.get(opening_col)) or 0.0
            t[1] += num(r.get(closing_col)) or 0.0
            t[2] += (num(r.get(movement_col)) or 0.0) if movement_col else 0.0
    for k in sorted(data):
        ps = sorted(data[k])
        for p in ps:
            nxt = period_add(p, 1)
            if nxt in data[k]:
                res.add("%s|%s->%s" % (k, p, nxt), round(data[k][p][1], 6), round(data[k][nxt][0], 6),
                        reason="closing %s does not carry into opening %s" % (p, nxt))
            elif p != ps[-1]:
                res.add("%s|%s->%s" % (k, p, nxt), round(data[k][p][1], 6), None, status="missing_right",
                        reason="no row for %s (gap in the period sequence)" % nxt)
            if movement_col:
                o, c, m = data[k][p]
                res.add("%s|%s|opening+movement" % (k, p), round(o + m, 6), round(c, 6), reason="opening + movement differs from closing")
    return res


def subledger_to_gl(sub_rows, gl_rows, sub_key_col, sub_amount_col, gl_key_col, gl_amount_col, key_map=None, tolerance=DEFAULT_TOL):
    """Subledger totals (AR, AP, fixed assets, inventory, payroll) equal the GL control account. Keys: the control-account id
    on both sides (or `key_map` {subledger key: GL account}). Left = subledger total, right = GL balance."""
    res = Result("check_subledger_to_gl", "Subledger total agrees to the GL control account", key_label="control account",
                 value_label="balance", left_label="Subledger", right_label="General ledger", tolerance=tolerance)
    _bad_numbers(res, sub_rows, [sub_amount_col], sub_amount_col)
    _bad_numbers(res, gl_rows, [gl_amount_col], gl_amount_col)
    key_map = key_map or {}
    s = defaultdict(float)
    for r in sub_rows:
        k = _key(r, sub_key_col)
        s[key_map.get(k, k)] += num(r.get(sub_amount_col)) or 0.0
    g = _sum_by(gl_rows, gl_key_col, gl_amount_col)
    for k in sorted(set(s) | set(g)):
        res.add(k, round(s[k], 6) if k in s else None, round(g[k], 6) if k in g else None,
                reason="subledger and GL differ by %s" % fmt(round(s.get(k, 0.0) - g.get(k, 0.0), 6)))
    return res


def detail_sums_to_totals(rows, id_col, parent_col, amount_col, tolerance=DEFAULT_TOL):
    """Hierarchical statements: every row names its parent (`parent_col`, blank for the grand total / roots). A parent's
    reported amount must equal the sum of its children, so details add to subtotals and subtotals to totals at every level.
    Left = reported total, right = sum of its details. Rows whose parent id does not exist are reported as missing_left."""
    res = Result("check_detail_sums_to_totals", "Detail rows add up to reported subtotals and totals", key_label=id_col,
                 value_label=amount_col, left_label="Reported total", right_label="Sum of details", tolerance=tolerance)
    _bad_numbers(res, rows, [amount_col], amount_col)
    ids = {_key(r, id_col): num(r.get(amount_col)) or 0.0 for r in rows}
    kids = defaultdict(float)
    has_kid = set()
    for r in rows:
        p = str(r.get(parent_col, "") or "").strip()
        if p:
            if p not in ids:
                res.add("%s|parent=%s" % (_key(r, id_col), p), None, num(r.get(amount_col)), status="missing_left",
                        reason="parent row %s is not in the data" % p, safe_reason="parent row is not in the data")
                continue
            kids[p] += num(r.get(amount_col)) or 0.0
            has_kid.add(p)
    for p in sorted(has_kid):
        res.add(p, round(ids[p], 6), round(kids[p], 6), reason="reported total differs from the sum of its details")
    return res


def intercompany_eliminates(rows, entity_col, counterparty_col, amount_col, tolerance=DEFAULT_TOL):
    """Signed intercompany balances (receivable +, payable -; or income +, expense -) between each entity pair net to zero
    when consolidated. Left = what A reports against B; right = minus what B reports against A. Also the grand total."""
    res = Result("check_intercompany_eliminates", "Intercompany balances eliminate to zero", key_label="entity pair",
                 value_label=amount_col, left_label="Entity reports", right_label="Counterparty reports (sign reversed)",
                 tolerance=tolerance)
    _bad_numbers(res, rows, [amount_col], amount_col)
    bal = defaultdict(float)
    for r in rows:
        bal[(str(r.get(entity_col, "")).strip(), str(r.get(counterparty_col, "")).strip())] += num(r.get(amount_col)) or 0.0
    done = set()
    for (a, b) in sorted(bal):
        if (b, a) in done or a == b:
            continue
        done.add((a, b))
        left = bal[(a, b)]
        right = -bal[(b, a)] if (b, a) in bal else None
        res.add("%s<->%s" % (a, b), round(left, 6), None if right is None else round(right, 6),
                reason="%s and %s disagree by %s" % (a, b, fmt(round(left - (right or 0.0), 6))),
                safe_reason="the two sides of an entity pair disagree")
    res.add("ALL", round(sum(bal.values()), 6), 0.0, reason="intercompany does not net to zero in total")
    return res


def pnl_ties_to_retained_earnings(pnl_rows, re_rows, pnl_group=("entity", "period"), class_col="class", amount_col="amount",
                                  income=("income", "revenue"), expense=("expense", "expenses", "cost"), re_group=("entity", "period"),
                                  opening_col="opening", closing_col="closing", other_movement_col=None, convention="natural",
                                  tolerance=DEFAULT_TOL):
    """Net income for the period (income less expenses) equals the movement in retained earnings (closing - opening) less other
    movements such as dividends or prior-period adjustments (`other_movement_col`, signed as they move equity).
    convention "natural": income and expenses are positive; "debit_positive": expenses +, income -. Left = P&L net income,
    right = retained-earnings movement."""
    res = Result("check_pnl_ties_to_retained_earnings", "P&L result agrees to the movement in retained earnings",
                 key_label=" + ".join(pnl_group), value_label="net income", left_label="P&L net income",
                 right_label="Retained earnings movement", tolerance=tolerance)
    I, X = {norm_key(x) for x in income}, {norm_key(x) for x in expense}
    ni, seen = defaultdict(float), set()
    for r in pnl_rows:
        c, k, v = norm_key(r.get(class_col)), _key(r, pnl_group), num(r.get(amount_col)) or 0.0
        if c in I:
            ni[k] += v if convention == "natural" else -v
        elif c in X:
            ni[k] -= v
        else:
            continue
        seen.add(k)
    mv = {}
    for r in re_rows:
        k = _key(r, re_group)
        o, c = num(r.get(opening_col)), num(r.get(closing_col))
        if o is None or c is None:
            continue
        mv[k] = mv.get(k, 0.0) + c - o - ((num(r.get(other_movement_col)) or 0.0) if other_movement_col else 0.0)
    for k in sorted(seen | set(mv)):
        res.add(k, round(ni[k], 6) if k in seen else None, round(mv[k], 6) if k in mv else None,
                reason="net income and retained earnings movement differ by %s" % fmt(round(ni.get(k, 0.0) - mv.get(k, 0.0), 6)))
    return res


def completeness(rows, period_col=None, key_col=None, expected_periods=None, expected_keys=None, min_rows=None,
                 prior_rows=None, max_row_count_change=0.5, current_period=None, tolerance=DEFAULT_TOL):
    """Nothing is missing: (1) periods form an unbroken monthly sequence (or equal `expected_periods`); (2) every expected key
    (account) is present, or every key in `prior_rows`/the prior period of `rows` is still present; (3) the row count is at
    least `min_rows` and within `max_row_count_change` (0.5 = 50%) of the prior period's. Left = expected, right = found."""
    res = Result("check_completeness", "No missing periods or accounts; row counts as expected", key_label="item",
                 value_label="present", left_label="Expected", right_label="Found", tolerance=tolerance)
    pers = sorted({norm_period(r.get(period_col)) for r in rows if norm_period(r.get(period_col))}) if period_col else []
    if period_col:
        exp = list(expected_periods) if expected_periods else ([] if not pers else
              [p for p in (period_add(pers[0], i) for i in range(0, 600)) if p <= pers[-1]])
        for p in exp:
            res.add("period %s" % p, 1, 1 if p in pers else None, status="match" if p in pers else "missing_right",
                    reason=None if p in pers else "no rows for period %s" % p)
    cur = current_period or (pers[-1] if pers else None)
    if key_col:
        now = {_key(r, key_col) for r in rows if not period_col or norm_period(r.get(period_col)) == cur}
        want = set(expected_keys or [])
        if not want and prior_rows is not None:
            want = {_key(r, key_col) for r in prior_rows}
        elif not want and period_col and cur:
            pp = period_add(cur, -1)
            want = {_key(r, key_col) for r in rows if norm_period(r.get(period_col)) == pp}
        for k in sorted(want | now):
            if k in want:
                res.add("%s %s" % (key_col if isinstance(key_col, str) else "key", k), 1, 1 if k in now else None,
                        status="match" if k in now else "missing_right", reason=None if k in now else "expected %s is missing" % k,
                        safe_reason=None if k in now else "an expected key is missing")
    n_cur = sum(1 for r in rows if not period_col or norm_period(r.get(period_col)) == cur)
    if min_rows is not None:
        res.add("row count >= %d" % min_rows, min_rows, n_cur, status="match" if n_cur >= min_rows else "mismatch",
                reason=None if n_cur >= min_rows else "only %d row(s), expected at least %d" % (n_cur, min_rows))
    n_prior = None
    if prior_rows is not None:
        n_prior = len(prior_rows)
    elif period_col and cur:
        n_prior = sum(1 for r in rows if norm_period(r.get(period_col)) == period_add(cur, -1)) or None
    if n_prior and max_row_count_change is not None:
        ch = abs(n_cur - n_prior) / float(n_prior)
        res.add("row count vs prior", n_prior, n_cur, status="match" if ch <= max_row_count_change else "mismatch",
                reason=None if ch <= max_row_count_change else "row count changed %.0f%% (limit %.0f%%)" % (ch * 100, max_row_count_change * 100))
    return res


def duplicate_journals(rows, journal_col="journal_id", line_cols=("account", "date", "amount", "description"), tolerance=DEFAULT_TOL,
                       line_id_col=None):
    """Duplicate postings. (1) The same journal id + line id (or the same journal id on repeated identical lines) appears more
    than once; (2) identical content (`line_cols`) posted under different journal ids, a likely double posting. Each
    duplicate set is one row: left = expected count (1), right = actual count."""
    res = Result("check_duplicate_journals", "No duplicate journals or double-posted lines", key_label="duplicate set",
                 value_label="occurrences", left_label="Expected", right_label="Found", tolerance=tolerance)
    by_content = defaultdict(set)
    counted = defaultdict(int)
    for i, r in enumerate(rows):
        j = str(r.get(journal_col, "")).strip()
        content = "|".join(str(r.get(c, "")).strip() for c in line_cols)
        lid = str(r.get(line_id_col, "")).strip() if line_id_col else content
        counted[(j, lid)] += 1
        by_content[content].add(j)
    for (j, lid), n in sorted(counted.items()):
        if n > 1:
            res.add("journal %s line %s" % (j, lid[:60]), 1, n, status="mismatch", reason="same journal line appears %d times" % n)
    for content, js in sorted(by_content.items()):
        if len(js) > 1:
            res.add("content %s" % content[:80], 1, len(js), status="mismatch",
                    reason="identical line posted under %d journals (%s)" % (len(js), ", ".join(sorted(js)[:5])),
                    safe_reason="identical line posted under %d journals" % len(js))
    if not res.rows:
        res.add("all journals", 1, 1, status="match")
    return res


def sign_conventions(rows, class_col, amount_col, key_col=None, convention="debit_positive", exceptions=(), tolerance=DEFAULT_TOL):
    """Balances carry the sign their class expects. "debit_positive": assets and expenses >= 0, liabilities, equity and income
    <= 0. "natural": no class should be negative (negative = abnormal balance). Keys in `exceptions` (contra accounts such
    as accumulated depreciation) are skipped. Left = the balance, right = the expected sign (+1 / -1 as text), listed
    only when abnormal; a pass row summarises the rest."""
    res = Result("check_sign_conventions", "Balances have the sign their account class expects", key_label=key_col or "row",
                 value_label=amount_col, left_label="Balance", right_label="Expected sign", tolerance=tolerance)
    _bad_numbers(res, rows, [amount_col], amount_col)
    exp = {"asset": 1, "assets": 1, "expense": 1, "expenses": 1, "cost": 1, "liability": -1, "liabilities": -1, "equity": -1,
           "income": -1, "revenue": -1}
    if convention == "natural":
        exp = {k: 1 for k in exp}
    skip = {str(x).strip() for x in exceptions}
    ok = 0
    for i, r in enumerate(rows):
        c = norm_key(r.get(class_col))
        v = num(r.get(amount_col))
        k = _key(r, key_col) if key_col else "row %d" % (i + 2)
        if c not in exp or v is None or k in skip or v == 0:
            continue
        if (v > 0) == (exp[c] > 0):
            ok += 1
        else:
            res.add(k, v, "positive" if exp[c] > 0 else "negative", status="mismatch",
                    reason="abnormal %s balance: %s is %s (%s convention)" % (c, fmt(v), "negative" if v < 0 else "positive", convention))
    if ok:
        res.add("%d balances with the expected sign" % ok, ok, ok)
    return res


def fx_translation_consistency(rows, ccy_col, local_col, reporting_col, rate_col=None, period_col=None, rates=None,
                               reporting_ccy=None, rate_mode="multiply", rate_tolerance=1e-6, tolerance=DEFAULT_TOL):
    """Reporting amount = local amount x rate (or / rate when rate_mode "divide"). The rate comes from `rate_col` or from
    `rates` {(currency, period) or currency: rate}. Also every currency has a single rate per period (inconsistent rates in
    one period are reported). Rows already in the reporting currency must have local = reporting."""
    res = Result("check_fx_translation_consistency", "FX translation uses one rate per currency and period and recomputes",
                 key_label="row / currency", value_label=reporting_col, left_label="Reported", right_label="Recomputed",
                 tolerance=tolerance)
    _bad_numbers(res, rows, [local_col, reporting_col] + ([rate_col] if rate_col else []), "amount / rate columns")
    seen = defaultdict(set)
    for i, r in enumerate(rows):
        ccy = str(r.get(ccy_col, "")).strip()
        per = norm_period(r.get(period_col)) if period_col else ""
        loc, rep = num(r.get(local_col)), num(r.get(reporting_col))
        rate = num(r.get(rate_col)) if rate_col else None
        if rate is None and rates:
            rate = num(rates.get((ccy, per), rates.get(ccy)))
        if reporting_ccy and ccy == reporting_ccy:
            rate = 1.0
        if rate:
            seen[(ccy, per)].add(round(rate, 8))
        if loc is None or rep is None or not rate:
            res.add("row %d %s" % (i + 2, ccy), rep, None, status="missing_right", reason="no usable rate / amount to recompute")
            continue
        calc = loc * rate if rate_mode == "multiply" else loc / rate
        res.add("row %d %s %s" % (i + 2, ccy, per), rep, round(calc, 6), reason="reported amount differs from local x rate")
    for (ccy, per), s in sorted(seen.items()):
        if len(s) > 1 and (max(s) - min(s)) > rate_tolerance:
            res.add("rate %s %s" % (ccy, per), min(s), max(s), status="mismatch", reason="%d different rates used (%s) in one period" % (
                len(s), ", ".join(str(x) for x in sorted(s)[:4])))
    return res


def rounding_within_tolerance(left_rows, right_rows, key_col, left_col, right_col=None, decimals=2, per_row_units=1.0, max_total=None,
                              tolerance=None):
    """Two sets of figures (e.g. thousands-rounded report vs ledger) differ only by rounding. A row passes when the absolute
    difference is within `per_row_units` x one unit of the last decimal (0.01 at 2 decimals) / 2 per rounding step; a row beyond that is a
    real difference. The cumulative signed difference must stay within `max_total` (default: 2 units x sqrt(rows), i.e. random
    rounding noise; systematic drift fails). Left = left figure, right = right figure."""
    unit = 10.0 ** (-decimals)
    row_tol = per_row_units * unit
    res = Result("check_rounding_within_tolerance", "Figures agree to within rounding (%d dp, per row %g)" % (decimals, row_tol),
                 key_label=key_col if isinstance(key_col, str) else " + ".join(key_col), value_label=left_col, left_label="Left",
                 right_label="Right", tolerance=row_tol if tolerance is None else tolerance)
    right_col = right_col or left_col
    L, R = _sum_by(left_rows, key_col, left_col), _sum_by(right_rows, key_col, right_col)
    drift, n = 0.0, 0
    for k in sorted(set(L) | set(R)):
        res.add(k, round(L[k], 6) if k in L else None, round(R[k], 6) if k in R else None,
                reason="difference exceeds rounding tolerance %g" % res.tolerance)
        if k in L and k in R:
            drift += L[k] - R[k]
            n += 1
    lim = max_total if max_total is not None else 2 * unit * (max(n, 1) ** 0.5) * per_row_units
    res.add("cumulative rounding drift", round(drift, 6), 0.0, tol=lim,
            reason="signed rounding differences add up to %s (limit %s): systematic, not random" % (fmt(round(drift, 6)), fmt(lim)))
    return res


REGISTRY = {f.__name__: f for f in (
    debits_equal_credits, balance_sheet_balances, month_on_month_movement, opening_consistent_across_periods, roll_forward,
    subledger_to_gl, detail_sums_to_totals, intercompany_eliminates, pnl_ties_to_retained_earnings, completeness,
    duplicate_journals, sign_conventions, fx_translation_consistency, rounding_within_tolerance)}
