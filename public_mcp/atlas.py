"""Signal Atlas correlation rules, ported from the board (spec 005 R4, R5.3).

A line-for-line port of spec 075 ``atlas-core.mjs`` ``viewValues``,
``overlap``, ``correlate``, ``lagCorrelation``, ``describe``, ``readoutModel``,
``partialInView``, the ``lagStrip`` per-shift partial count, ``partialLine``,
``shiftLabel``, ``referenceDate`` and ``staleness``. This module is the only
correlation code in ``public_mcp`` (spec 005 R4.2). The port above the "Tool
layer" marker is pure: no file, clock, network or environment access.

The tool layer below it (backlog ATLASMCP-5) reads the pinned bundle and its
receipt once per process, checks them before serving anything, and answers the
three Atlas tools. The tools are implemented but unreleased: their names sit in
``registry.IMPLEMENTED_UNRELEASED``, never in ``REGISTRY``, so ``tools/list``
and ``call_tool`` do not reach them until the release item (ATLASMCP-10).
``HANDLERS`` exposes each tool as a plain callable, independent of
``REGISTRY``, for the packaged measurement harness (spec 005 AC12a).

Parity rules that keep the arithmetic bit-identical to the board's doubles:

- every weekly value is converted to ``float`` before any arithmetic, so an
  integer in the bundle behaves as a JavaScript number;
- sums run left to right in a plain loop (never ``sum`` on floats, which
  uses compensated summation from Python 3.12, nor ``math.fsum``);
- ``r`` is printed with :func:`to_fixed`, which reproduces JavaScript
  ``Number.prototype.toFixed`` (the exact binary value rounded half up).
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import math
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from .models import (
    AtlasBundle,
    AtlasCompareInput,
    AtlasCompareResult,
    AtlasListInput,
    AtlasListResult,
    AtlasReceipt,
    AtlasSeriesInput,
    AtlasSeriesResult,
    result_contract,
)
from .registry import VERSION

MIN_OVERLAP_WEEKS = 104
MAX_SHIFT = 12
VIEWS = ("levels", "changes")
NOT_ENOUGH_DATA = "not enough data"
NOT_ENOUGH_VARIATION = "not enough variation"
SHIFT_CAUTION = (
    "A peak at a shift describes past co-movement in this sample. "
    "It does not mean one series predicts the other."
)
CALENDAR_FAMILY = "Calendar"

_RESULT_NAMES = {
    "ok": "ok",
    "not-enough-data": "not_enough_data",
    "not-enough-variation": "not_enough_variation",
}
_NATIVE_INTERVAL_DAYS = {"daily": 1, "weekly": 7, "monthly": 31, "event": 7}


def _is_num(value) -> bool:
    """JavaScript ``typeof v === 'number' && Number.isFinite(v)``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def _day(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


def shift_week(week: str, n: int) -> str:
    """Week label ``n`` weeks after ``week`` (negative for earlier weeks)."""
    return (_day(week) + dt.timedelta(days=7 * n)).isoformat()


def weeks_of(series: dict) -> list[tuple[str, float | None]]:
    """Expand a schema 2 series' ``start`` and ``values`` into weekly rows."""
    start = series.get("start")
    values = series.get("values")
    if not isinstance(start, str) or not isinstance(values, list):
        raise ValueError("series is not schema 2 (needs start and values)")
    first = _day(start)
    return [
        (
            (first + dt.timedelta(days=7 * i)).isoformat(),
            float(v) if _is_num(v) else None,
        )
        for i, v in enumerate(values)
    ]


def _change_at(rule: str, value, prev):
    if not _is_num(value) or not _is_num(prev):
        return None
    if rule == "pct":
        return (value / prev - 1) * 100 if prev > 0 else None
    if rule == "diff":
        return value - prev
    raise ValueError(f"unknown change_rule {rule}")


def view_values(series: dict, view: str) -> list[tuple[str, float | None]]:
    """Weekly values in a view: ``levels`` as exported, ``changes`` week over week.

    A change for week W exists only when W and W-1 both hold a number; a
    ``pct`` change whose previous value is at or below zero is a gap.
    """
    weeks = weeks_of(series)
    if view == "levels":
        return weeks
    if view != "changes":
        raise ValueError(f"unknown view {view}")
    by_week = dict(weeks)
    rule = series.get("change_rule")
    return [(w, _change_at(rule, v, by_week.get(shift_week(w, -1)))) for w, v in weeks]


def overlap(a, b) -> dict:
    """Weeks where both value lists hold a number, in week order."""
    bm = dict(b)
    rows = [(w, x, bm[w]) for w, x in a if _is_num(x) and _is_num(bm.get(w))]
    rows.sort(key=lambda row: row[0])
    return {
        "weeks": [row[0] for row in rows],
        "xs": [row[1] for row in rows],
        "ys": [row[2] for row in rows],
    }


def _two_distinct(xs) -> bool:
    return any(x != xs[0] for x in xs[1:])


def _mean(xs) -> float:
    total = 0
    for x in xs:
        total += x
    return total / len(xs)


def correlate(ov: dict, min_overlap: int = MIN_OVERLAP_WEEKS) -> dict:
    """Spec 075 R3.5a, in order: minimum overlap, two distinct values, Pearson r."""
    count = len(ov["weeks"])
    if count < min_overlap:
        return {"status": "not-enough-data", "count": count}
    if not _two_distinct(ov["xs"]) or not _two_distinct(ov["ys"]):
        return {"status": "not-enough-variation", "count": count}
    mx = _mean(ov["xs"])
    my = _mean(ov["ys"])
    sxy = 0.0
    sxx = 0.0
    syy = 0.0
    for x, y in zip(ov["xs"], ov["ys"]):
        dx = x - mx
        dy = y - my
        sxy += dx * dy
        sxx += dx * dx
        syy += dy * dy
    if not (sxx > 0) or not (syy > 0):
        return {"status": "not-enough-variation", "count": count}
    r = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
    return {
        "status": "ok",
        "r": r,
        "count": count,
        "first": ov["weeks"][0],
        "last": ov["weeks"][count - 1],
    }


def to_fixed(x: float, digits: int) -> str:
    """JavaScript ``Number.prototype.toFixed`` for finite ``x`` under 1e21.

    The exact binary value is rounded half up, and the sign is kept when
    ``x`` is negative, so -0.0001 prints "-0.000" and -0.0 prints "0.000".
    """
    text = str(Decimal(abs(x)).quantize(Decimal(1).scaleb(-digits), ROUND_HALF_UP))
    return f"-{text}" if x < 0 else text


def describe(r: float) -> str:
    """Descriptive verb for a correlation, chosen on the unrounded r."""
    if r >= 0.2:
        return "Moved together"
    if r <= -0.2:
        return "Moved apart"
    return "Little shared linear movement"


def readout_text(result: dict) -> str:
    """The board's readout sentence (``readoutModel(...).text``)."""
    if result["status"] == "not-enough-variation":
        return NOT_ENOUGH_VARIATION
    if result["status"] != "ok":
        return NOT_ENOUGH_DATA
    return (
        f"{describe(result['r'])}: Pearson r = {to_fixed(result['r'], 3)} over "
        f"{result['count']} overlapping weeks, weeks ending {result['first']} to "
        f"{result['last']}."
    )


def partial_weeks(series: dict) -> dict[str, int]:
    """The bundle ``partial`` map, in week order."""
    return dict(sorted((series.get("partial") or {}).items()))


def partial_in_view(series: dict, view: str) -> set[str]:
    """Weeks whose value in a view is partial (changes: W or W-1 partial)."""
    pw = partial_weeks(series)
    out: set[str] = set()
    if not pw:
        return out
    for w, v in view_values(series, view):
        if not _is_num(v):
            continue
        if w in pw or (view == "changes" and shift_week(w, -1) in pw):
            out.add(w)
    return out


def partial_line(k: int, n: int) -> str:
    """The board's readout line for partial weeks (``partialLine``)."""
    if k == 0:
        return f"None of the {n} overlapping weeks is partial."
    verb = "is" if k == 1 else "are"
    return (
        f"{k} of the {n} overlapping weeks {verb} partial "
        "(fewer daily observations than scheduled)."
    )


def shift_label(k: int) -> str:
    """The board's ``shiftLabel``: positive shifts read B earlier."""
    if k == 0:
        return "same week"
    n = abs(k)
    unit = "week" if n == 1 else "weeks"
    return f"{n} {unit} {'earlier' if k > 0 else 'later'}"


def lag_correlation(a: dict, b: dict, view: str, shift: int) -> tuple[dict, dict]:
    """``lagCorrelation``: A's week W pairs with B's week W - shift.

    Every week label of B moves by ``shift`` weeks before the overlap is
    taken; in the change view each series' change is computed in its own
    weeks first. Returns the board result and the overlap it used.
    """
    va = view_values(a, view)
    vb = view_values(b, view)
    ov = overlap(va, [(shift_week(w, shift), v) for w, v in vb])
    return correlate(ov), ov


def correlate_pair(a: dict, b: dict, view: str = "levels", shift: int = 0) -> dict:
    """Spec 005 R4.2 to R4.6: one pair, one view, one shift, as the board computes it.

    Returns the R4.3 correlation fields. The R2.3 series rows and the answer
    envelope are added by the tool layer, not here.
    """
    if view not in VIEWS:
        raise ValueError("view must be levels or changes")
    if isinstance(shift, bool) or not isinstance(shift, int):
        raise ValueError("shift must be an integer")
    if not -MAX_SHIFT <= shift <= MAX_SHIFT:
        raise ValueError("shift must be between -12 and 12")
    result, ov = lag_correlation(a, b, view, shift)
    ok = result["status"] == "ok"
    partial = None
    if ok:
        pa = partial_in_view(a, view)
        pb = partial_in_view(b, view)
        k = sum(1 for w in ov["weeks"] if w in pa or shift_week(w, -shift) in pb)
        n = len(ov["weeks"])
        partial = {"k": k, "n": n, "text": partial_line(k, n)}
    calendar = a.get("family") == CALENDAR_FAMILY or b.get("family") == CALENDAR_FAMILY
    return {
        "result": _RESULT_NAMES[result["status"]],
        "r": result["r"] if ok else None,
        "text": readout_text(result),
        "overlap_count": result["count"],
        "min_overlap_weeks": MIN_OVERLAP_WEEKS,
        "first_week": result["first"] if ok else None,
        "last_week": result["last"] if ok else None,
        "partial_weeks": partial,
        "view": view,
        "shift": shift,
        "shift_label": shift_label(shift),
        "low_information": calendar,
        "shift_caution": SHIFT_CAUTION if shift != 0 else None,
        "mode": "modeled",
    }


def reference_date(as_of: str) -> str:
    """The Sunday before the week holding ``as_of`` (spec 075 A1.3)."""
    day = _day(as_of)
    monday = day - dt.timedelta(days=day.weekday())
    return (monday - dt.timedelta(days=1)).isoformat()


def _obs_dates(series: dict) -> list[str]:
    dates = [row[0] for rows in (series.get("obs") or {}).values() for row in rows]
    return sorted(dates)


def staleness(series: dict, as_of: str) -> dict:
    """The board's ``staleness`` (spec 075 R2.3 with A1.3 and A1.4d).

    Not updated when the last observation is more than three native
    intervals before the reference date; with no observation in the obs
    window, the last week with a value stands in, labelled as a week.
    """
    dates = _obs_dates(series)
    last_obs = dates[-1] if dates else None
    reference = reference_date(as_of)
    interval = _NATIVE_INTERVAL_DAYS.get(series.get("native_frequency"))
    if not interval:
        raise ValueError(f"unknown native_frequency {series.get('native_frequency')}")
    event = series.get("native_frequency") == "event"
    if last_obs is None:
        valued = [w for w, v in weeks_of(series) if _is_num(v)]
        last_week = valued[-1] if valued else None
        if not last_week:
            text = "no observation"
        elif event:
            text = f"Last observed event: week ending {last_week}"
        else:
            text = f"not updated since week ending {last_week}"
        return {
            "stale": True,
            "last_obs": None,
            "last_week": last_week,
            "reference": reference,
            "text": text,
        }
    stale = (_day(reference) - _day(last_obs)).days > 3 * interval
    if not stale:
        text = None
    elif event:
        text = f"Last observed event: {last_obs}"
    else:
        text = f"not updated since {last_obs}"
    return {
        "stale": stale,
        "last_obs": last_obs,
        "last_week": None,
        "reference": reference,
        "text": text,
    }


# ===========================================================================
# Tool layer (spec 005 R1 to R6, backlog ATLASMCP-5). Everything above this
# marker is the pure port; nothing below changes its arithmetic.
# ===========================================================================

DATA_DIR = Path(__file__).parent / "data"
BUNDLE_FILE = "signal-atlas.json"
RECEIPT_FILE = "atlas_receipt.json"
DATASET_ID = "signal-atlas"
FAILURE_TEXT = "Invalid request or content unavailable"

FIXED_LINE = "Correlation is not causation and is not a forecast."
RESAMPLE_READING = "Weeks run Monday to Sunday and are labelled by the Sunday."
GAP_LINE = (
    "Null marks a week with no value under the resample rule. "
    "Gaps are never filled, carried forward or interpolated."
)
CALENDAR_LINE = "Calendar markers carry little information in a correlation."
STALE_LINE = "This snapshot is older than its refresh schedule."
SNAPSHOT_DATE_LINE = (
    "Dates are the bundle snapshot date; per-provider retrieval dates are not carried."
)
METHODOLOGY_REASON = "The board's data notes page is not public yet."
NO_OBSERVATION_REASON = "No observation in the bundle's 104-week observation window."
MIXED_UNITS = "per row; see view_unit"
CORRELATION_UNITS = "Pearson r (unitless)"

# Spec 005 R5.4: days after the bundle's reference date (UTC call date).
OK_THROUGH_DAY = 14
STALE_THROUGH_DAY = 28


class InvalidAtlasRequest(Exception):
    """Any Atlas failure: bad input, held or unknown id, failed load, expired window."""


def _now() -> dt.datetime:
    """Call time in UTC; tests replace this to fix the clock."""
    return dt.datetime.now(dt.UTC)


def _reject_constant(_):
    raise ValueError("non-finite JSON constant")


def view_unit(series: dict, view: str) -> str:
    """Spec 005 R5.1a: the unit of a row's values in a view."""
    if view == "levels":
        return series["unit"]
    if series["change_rule"] == "pct":
        return "percent change"
    return f"change in {series['unit']}"


def _freshness(series: dict, as_of: str) -> dict:
    """Spec 005 R5.3 from the board's ``staleness``.

    An event series reads ``event_series`` (the board never says an event
    series stopped updating); any other series reads ``not_updated`` when the
    board marks it stale, else ``current``. ``text`` is the board's own text,
    null when the board shows none.
    """
    board = staleness(series, as_of)
    if series["native_frequency"] == "event":
        state = "event_series"
    else:
        state = "not_updated" if board["stale"] else "current"
    return {
        "state": state,
        "last_date": board["last_obs"] or board["last_week"],
        "reference_date": board["reference"],
        "text": board["text"],
    }


def _static_row(series: dict, as_of: str) -> dict:
    """The view-independent part of a spec 005 R2.3 row.

    ``gap_count`` counts null weeks from ``first_week`` (the bundle start)
    through ``last_value_week``; trailing nulls after the last value are not
    gaps but a series not yet updated, which ``freshness`` reports.
    """
    weeks = weeks_of(series)
    valued = [w for w, v in weeks if v is not None]
    span = 1 + max((i for i, (_, v) in enumerate(weeks) if v is not None), default=-1)
    obs = _obs_dates(series)
    freshness = _freshness(series, as_of)
    return {
        "id": series["id"],
        "name": series["name"],
        "family": series["family"],
        "measures": series["measures"],
        "unit": series["unit"],
        "native_frequency": series["native_frequency"],
        "aggregation": series["aggregation"],
        "change_rule": series["change_rule"],
        "expected_obs_per_week": series["expected_obs_per_week"],
        "first_week": series["start"],
        "last_value_week": valued[-1] if valued else None,
        "week_count": len(valued),
        "gap_count": span - len(valued),
        "partial_count": len(series["partial"]),
        "last_observation": obs[-1] if obs else None,
        "last_observation_reason": None if obs else NO_OBSERVATION_REASON,
        "freshness": freshness,
        "stale": freshness["state"] == "not_updated",
        "calendar_marker": series["family"] == CALENDAR_FAMILY,
        "seams": [{"date": s["date"], "label": s["label"]} for s in series["seams"]],
        "provider": series["provider"],
        "attribution": series["attribution"],
        "terms": series["terms"],
        "terms_url": series["terms_url"],
    }


class AtlasData:
    """The pinned bundle after every R6.2 load check, in the R6.2 order."""

    def __init__(self, raw: bytes, receipt_document):
        receipt = AtlasReceipt.model_validate(receipt_document)
        if hashlib.sha256(raw).hexdigest() != receipt.bundle_sha256:
            raise ValueError("bundle SHA-256 differs from the receipt")
        if len(raw) != receipt.bundle_bytes:
            raise ValueError("bundle size differs from the receipt")
        document = json.loads(raw, parse_constant=_reject_constant)
        if not isinstance(document, dict):
            raise ValueError("bundle is not an object")
        if document.get("schema") != receipt.bundle_schema:
            raise ValueError("bundle schema differs from the receipt")
        series_list = document.get("series")
        if not isinstance(series_list, list):
            raise ValueError("bundle has no series list")
        ids = [s.get("id") if isinstance(s, dict) else None for s in series_list]
        if ids != receipt.series_ids:
            raise ValueError("bundle series ids differ from the receipt")
        # Closed schema at every depth, finite numbers, R5.2 fields present.
        bundle = AtlasBundle.model_validate_json(raw)
        if bundle.as_of != receipt.as_of:
            raise ValueError("bundle as_of differs from the receipt")
        held = list(receipt.held_series)
        if len(set(held)) != len(held):
            raise ValueError("held series must be distinct")
        pair = receipt.readback_pair
        if len(set(pair)) != 2 or not set(pair) <= set(ids) or set(pair) & set(held):
            raise ValueError("readback pair must be two served series")
        self.raw_sha256 = receipt.bundle_sha256
        self.bytes = receipt.bundle_bytes
        self.schema = receipt.bundle_schema
        self.as_of = receipt.as_of
        self.as_of_timestamp = f"{receipt.as_of}T00:00:00+00:00"
        self.reference = reference_date(receipt.as_of)
        self.resample_rule = document["resample_rule"]
        self.held = frozenset(held)
        self.readback_pair = tuple(pair)
        self.series = {s["id"]: s for s in series_list}
        self.order = [i for i in ids if i not in self.held]
        self.rows = {i: _static_row(self.series[i], self.as_of) for i in self.order}
        firsts = [self.rows[i]["first_week"] for i in self.order]
        lasts = [
            self.rows[i]["last_value_week"]
            for i in self.order
            if self.rows[i]["last_value_week"]
        ]
        self.first_week = min(firsts)
        self.last_week = max(lasts) if lasts else min(firsts)

    def lookup(self, series_id: str) -> dict:
        """A served series; unknown and held ids are invalid requests (R1.3, R6.1)."""
        if series_id in self.held or series_id not in self.series:
            raise InvalidAtlasRequest()
        return self.series[series_id]

    def row(self, series_id: str, view: str) -> dict:
        series = self.series[series_id]
        return {**self.rows[series_id], "view_unit": view_unit(series, view)}


_CACHE: dict = {}
BUNDLE_READS = {"count": 0}


def _read_bundle() -> bytes:
    BUNDLE_READS["count"] += 1
    return (DATA_DIR / BUNDLE_FILE).read_bytes()


def load() -> AtlasData:
    """The pinned bundle, read and checked once per process (R6.2).

    A failed check is remembered too: every Atlas call then takes the failure
    path, and the five live tools, which never call this, keep working.
    """
    if "data" not in _CACHE:
        try:
            receipt = json.loads(
                (DATA_DIR / RECEIPT_FILE).read_text(encoding="utf-8"),
                parse_constant=_reject_constant,
            )
            _CACHE["data"] = AtlasData(_read_bundle(), receipt)
        except Exception:  # noqa: BLE001 - fail closed, never echo the cause
            _CACHE["data"] = None
    data = _CACHE["data"]
    if data is None:
        raise InvalidAtlasRequest()
    return data


def reset() -> None:
    """Forget the loaded bundle (tests and the corpus writer only)."""
    _CACHE.clear()


def serving_status(data: AtlasData, today: dt.date) -> str:
    """Spec 005 R5.4: ``ok`` to day 14, ``stale`` to day 28, then failure."""
    day = (today - _day(data.reference)).days
    if day < 0 or day > STALE_THROUGH_DAY:
        raise InvalidAtlasRequest()
    return "ok" if day <= OK_THROUGH_DAY else "stale"


def _page(name: str, args, records: list, data: AtlasData):
    """Cursor bound to tool, registry version, bundle SHA-256 and filters (R1.7)."""
    filters = args.model_dump(exclude={"cursor", "limit"})

    def signature(offset):
        return hashlib.sha256(
            json.dumps(
                [name, VERSION, data.raw_sha256, filters, offset], sort_keys=True
            ).encode()
        ).hexdigest()

    start = 0
    if args.cursor:
        try:
            position = json.loads(base64.urlsafe_b64decode(args.cursor.encode()))
            if set(position) != {"offset", "filter"}:
                raise ValueError()
            start = position["offset"]
            if type(start) is not int or start < 0 or start >= len(records):
                raise ValueError()
            if position["filter"] != signature(start):
                raise ValueError()
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise InvalidAtlasRequest() from None
    end = min(start + args.limit, len(records))
    cursor = None
    if end < len(records):
        cursor = base64.urlsafe_b64encode(
            json.dumps({"offset": end, "filter": signature(end)}).encode()
        ).decode()
    return records[start:end], {
        "next_cursor": cursor,
        "truncated": cursor is not None,
        "count": end - start,
    }


def _envelope(data, status, rows, units, extra, pagination, answer, payload):
    limitations = [
        f"Resample rule: {data.resample_rule}. {RESAMPLE_READING}",
        FIXED_LINE,
        SNAPSHOT_DATE_LINE,
        *extra,
        *([STALE_LINE] if status == "stale" else []),
    ]
    first, last, count = answer
    return {
        "schema_version": "1.0.0",
        "tool_version": VERSION,
        "dataset_id": DATASET_ID,
        "as_of": data.as_of_timestamp,
        "as_of_reason": None,
        "retrieved_at": _now().isoformat(),
        "snapshot_at": data.as_of_timestamp,
        "provenance": {
            "bundle_sha256": data.raw_sha256,
            "bundle_bytes": data.bytes,
            "bundle_schema": data.schema,
            "snapshot_date": data.as_of,
        },
        "coverage": {
            "basis": "pinned Signal Atlas bundle, served series only",
            "series_count": len(data.order),
            "bundle_first_week": data.first_week,
            "bundle_last_week": data.last_week,
            "answer_first_week": first,
            "answer_last_week": last,
            "answer_week_count": count,
        },
        "status": status,
        "sources": [
            {
                "provider": row["provider"],
                "citation": row["terms_url"],
                "retrieved_at": data.as_of_timestamp,
            }
            for row in rows
        ],
        "units": units,
        "methodology_url": None,
        "methodology_url_reason": METHODOLOGY_REASON,
        "limitations": limitations,
        "pagination": pagination,
        "data": payload,
    }


def _list(args: AtlasListInput, data: AtlasData, status: str) -> dict:
    records = [
        data.row(i, "levels")
        for i in data.order
        if args.family is None or data.series[i]["family"] == args.family
    ]
    rows, pagination = _page("list_atlas_series", args, records, data)
    units = {row["view_unit"] for row in rows}
    return _envelope(
        data,
        status,
        rows,
        units.pop() if len(units) == 1 else MIXED_UNITS,
        [],
        pagination,
        (None, None, None),
        rows,
    )


def _points(series: dict, view: str, start, end) -> list[dict]:
    partial = series["partial"]
    points = []
    for week, value in view_values(series, view):
        if (start and week < start) or (end and week > end):
            continue
        now_obs = prev_obs = None
        if value is not None:
            now_obs = partial.get(week)
            if view == "changes":
                prev_obs = partial.get(shift_week(week, -1))
        points.append(
            {
                "week": week,
                "value": value,
                "partial_obs": now_obs,
                "prev_partial_obs": prev_obs,
                "partial": now_obs is not None or prev_obs is not None,
                "gap": value is None,
                "mode": "observed",
            }
        )
    return points


def _seams_in(series: dict, page: list[dict]) -> list[dict]:
    if not page:
        return []
    first_day = shift_week(page[0]["week"], -1)  # the Sunday before the first week
    last_day = page[-1]["week"]
    return [
        {"date": s["date"], "label": s["label"]}
        for s in series["seams"]
        if first_day < s["date"] <= last_day
    ]


def _series(args: AtlasSeriesInput, data: AtlasData, status: str) -> dict:
    series = data.lookup(args.series_id)
    points, pagination = _page(
        "get_atlas_series",
        args,
        _points(series, args.view, args.start, args.end),
        data,
    )
    row = data.row(args.series_id, args.view)
    return _envelope(
        data,
        status,
        [row],
        row["view_unit"],
        [GAP_LINE],
        pagination,
        (
            points[0]["week"] if points else None,
            points[-1]["week"] if points else None,
            len(points),
        ),
        {
            "series": row,
            "view": args.view,
            "start": args.start,
            "end": args.end,
            "points": points,
            "seams_in_page": _seams_in(series, points),
        },
    )


def _compare(args: AtlasCompareInput, data: AtlasData, status: str) -> dict:
    a = data.lookup(args.series_a)
    b = data.lookup(args.series_b)
    result = correlate_pair(a, b, args.view, args.shift)
    rows = [data.row(args.series_a, args.view), data.row(args.series_b, args.view)]
    result["series"] = rows
    extra = []
    if result["shift_caution"]:
        extra.append(SHIFT_CAUTION)
    if result["low_information"]:
        extra.append(CALENDAR_LINE)
    return _envelope(
        data,
        status,
        rows,
        CORRELATION_UNITS,
        extra,
        {"next_cursor": None, "truncated": False, "count": 1},
        (result["first_week"], result["last_week"], result["overlap_count"]),
        result,
    )


_EXECUTORS = {
    "list_atlas_series": _list,
    "get_atlas_series": _series,
    "compare_atlas_series": _compare,
}


def execute(name: str, args) -> dict:
    """One Atlas answer for validated ``args``; raises on every failure."""
    data = load()
    status = serving_status(data, _now().date())
    return _EXECUTORS[name](args, data, status)


DESCRIPTIONS = {
    "list_atlas_series": (
        "List the public data series on the Signal Atlas board, in the board's "
        "fixed order. Each row gives the series id, name, family, what it "
        "measures, its unit, native frequency, weekly aggregation and change "
        "rule, its first and last weeks, week, gap and partial-week counts, "
        "freshness, seams, and the provider, attribution and reuse terms. "
        "Optional family filter (Travel, Energy prices, Rates, Labor, Weather, "
        "Storm events, Public attention, Federal documents, Calendar); limit 1 "
        "to 50, default 10; follow pagination.next_cursor for more. "
        'Example: {"family": "Energy prices"} returns us-regular-gasoline-price.'
    ),
    "get_atlas_series": (
        "Read one series' weekly values from the pinned Signal Atlas bundle. "
        "view levels (default) gives the weekly value; view changes gives the "
        "week-over-week change (percent change or difference, by the series' "
        "change rule). Weeks run Monday to Sunday and are labelled by the "
        "Sunday. Optional start and end (YYYY-MM-DD) keep the weeks whose "
        "week-ending date falls in the closed range; limit 1 to 500, default "
        "200; follow pagination.next_cursor for more. A null value marks a gap "
        "that is never filled, and partial weeks carry their observation counts. "
        'Example: {"series_id": "us-regular-gasoline-price", "view": "changes", '
        '"start": "2026-08-01", "end": "2026-08-31"}.'
    ),
    "compare_atlas_series": (
        "Compare two series with the Signal Atlas board's own correlation rules: "
        "Pearson r over the weeks where both series hold a value, in levels or "
        "week-over-week changes, at one shift from -12 to +12 weeks (shift k "
        "pairs series_a's week W with series_b's week W minus k). Fewer than "
        "104 overlapping weeks returns not_enough_data and a series with no "
        "variation returns not_enough_variation; neither is an error. Gaps are "
        "never filled. Returns r, the board's readout sentence, the overlap "
        "count and range, partial-week counts and both series' rows. "
        f"{FIXED_LINE} "
        'Example: {"series_a": "us-regular-gasoline-price", "series_b": '
        '"wikipedia-views-apple"} compares energy prices with public attention.'
    ),
}

EXAMPLES = {
    "list_atlas_series": {"family": "Energy prices"},
    "get_atlas_series": {
        "series_id": "us-regular-gasoline-price",
        "view": "changes",
        "start": "2026-08-01",
        "end": "2026-08-31",
    },
    # Spec 005 R8.1: the R4.7 pair while both its series are served, else the
    # receipt's readback pair. Current holds require the readback pair.
    "compare_atlas_series": {
        "series_a": "us-regular-gasoline-price",
        "series_b": "wikipedia-views-apple",
    },
}

# name -> (input model, description, example, success result model), the
# shape of a REGISTRY entry before ``result_contract`` is applied.
TOOLS = {
    "list_atlas_series": (
        AtlasListInput,
        DESCRIPTIONS["list_atlas_series"],
        EXAMPLES["list_atlas_series"],
        AtlasListResult,
    ),
    "get_atlas_series": (
        AtlasSeriesInput,
        DESCRIPTIONS["get_atlas_series"],
        EXAMPLES["get_atlas_series"],
        AtlasSeriesResult,
    ),
    "compare_atlas_series": (
        AtlasCompareInput,
        DESCRIPTIONS["compare_atlas_series"],
        EXAMPLES["compare_atlas_series"],
        AtlasCompareResult,
    ),
}
CONTRACTS = {name: result_contract(entry[3]) for name, entry in TOOLS.items()}


def _handler(name: str):
    def run(arguments: dict) -> dict:
        """Validate, answer and check one call against the strict result contract.

        Raises on any failure; the server turns that into the fixed failure.
        """
        args = TOOLS[name][0].model_validate(arguments)
        return (
            CONTRACTS[name]
            .validate_python(execute(name, args), strict=True)
            .model_dump()
        )

    run.__name__ = name
    return run


HANDLERS = {name: _handler(name) for name in TOOLS}
