"""Hand-verified tests for SPEC.md Sec.34: EBITDA includes intangible
amortization (``normalizer.da_annual_series``, ``concepts.DA_COMBINED_TAGS``)
and its consumers (``compute_metrics``, ``multiples_history``, the engine's
EV/EBITDA fy-mismatch fallback).
"""


import pandas as pd
import pytest

from sec_analyzer.normalize.concepts import CONCEPTS, DA_COMBINED_TAGS
from sec_analyzer.normalize.metrics import compute_metrics
from sec_analyzer.normalize.normalizer import da_annual_series, normalize_facts
from sec_analyzer.valuation.engine import _derive_current_multiples
from sec_analyzer.valuation.multiples import multiples_history

AVGO_DEP = 574e6
AVGO_AMORT = 8_062e6
AVGO_OI = 25_484e6


def _rec(fy, value, tag=None, end=None):
    return {
        "concept": None, "tag": tag, "period_end": end or f"{fy}-12-31",
        "fy": fy, "fp": "FY", "form": "10-K", "value": value,
        "filed": None, "start": None, "unit": "USD",
    }


def _norm(**annual):
    return {"cik": 1, "entity_name": "Test Co", "currency": "USD",
            "annual": annual, "quarterly": {}, "missing": [], "matched_tags": {}}


def test_concepts_registered():
    assert "AmortizationOfIntangibles" in CONCEPTS
    assert DA_COMBINED_TAGS == {
        "DepreciationDepletionAndAmortization",
        "DepreciationAmortizationAndAccretionNet",
        "DepreciationAndAmortization",
    }


# ---------------------------------------------------------------- 1-6

def test_bare_depreciation_plus_amortization_is_summed():
    # AVGO FY2025: 574e6 + 8_062e6 = 8_636e6.
    n = _norm(Depreciation=[_rec(2025, AVGO_DEP, "Depreciation")],
              AmortizationOfIntangibles=[_rec(2025, AVGO_AMORT)])
    assert da_annual_series(n) == {2025: pytest.approx(8_636e6)}


@pytest.mark.parametrize("tag", sorted(DA_COMBINED_TAGS))
def test_combined_tag_not_double_counted(tag):
    n = _norm(Depreciation=[_rec(2025, 600.0, tag)],
              AmortizationOfIntangibles=[_rec(2025, 400.0)])
    assert da_annual_series(n) == {2025: 600.0}


def test_mixed_tags_across_years_add_only_in_bare_year():
    # FY2023 combined: 100 (unchanged). FY2024 bare: 40 + 25 = 65.
    n = _norm(
        Depreciation=[_rec(2023, 100.0, "DepreciationDepletionAndAmortization"),
                      _rec(2024, 40.0, "Depreciation")],
        AmortizationOfIntangibles=[_rec(2023, 30.0), _rec(2024, 25.0)],
    )
    assert da_annual_series(n) == {2023: 100.0, 2024: 65.0}


@pytest.mark.parametrize("amort", [None, 0.0, -5.0, float("nan"), float("inf")])
def test_unusable_amortization_leaves_depreciation_unchanged(amort):
    amort_records = None if amort is None else [_rec(2025, amort)]
    n = _norm(Depreciation=[_rec(2025, 50.0, "Depreciation")],
              AmortizationOfIntangibles=amort_records)
    assert da_annual_series(n) == {2025: 50.0}


def test_amortization_without_depreciation_year_creates_nothing():
    n = _norm(Depreciation=[_rec(2024, 50.0, "Depreciation")],
              AmortizationOfIntangibles=[_rec(2023, 10.0), _rec(2024, 7.0)])
    assert da_annual_series(n) == {2024: 57.0}  # FY2023 absent
    assert da_annual_series(_norm(AmortizationOfIntangibles=[_rec(2024, 7.0)])) == {}


def test_record_without_tag_key_is_unchanged():
    r = _rec(2025, 50.0)
    del r["tag"]
    n = _norm(Depreciation=[r], AmortizationOfIntangibles=[_rec(2025, 9.0)])
    assert da_annual_series(n) == {2025: 50.0}


@pytest.mark.parametrize("bad", [
    None, {}, {"annual": None}, {"annual": []}, {"annual": "x"},
    {"annual": {"Depreciation": [None]}}, {"annual": {"Depreciation": "abc"}},
])
def test_malformed_input_returns_empty_without_raising(bad):
    assert da_annual_series(bad) == {}


# ---------------------------------------------------------------- 7

def _row(val, end="2024-12-31", start="2024-01-01"):
    return {"start": start, "end": end, "val": val, "fy": 2024, "fp": "FY",
            "form": "10-K", "filed": "2025-02-01"}


def _facts(usgaap):
    return {"entityName": "T", "cik": 1,
            "facts": {"us-gaap": {k: {"units": {"USD": rows}} for k, rows in usgaap.items()}}}


def test_normalize_facts_bare_depreciation_plus_amortization():
    n = normalize_facts(_facts({
        "Depreciation": [_row(574.0)],
        "AmortizationOfIntangibleAssets": [_row(8062.0)],
    }))
    assert n["annual"]["Depreciation"][0]["tag"] == "Depreciation"
    assert da_annual_series(n) == {2024: pytest.approx(8636.0)}


def test_normalize_facts_combined_tag_ignores_amortization():
    n = normalize_facts(_facts({
        "DepreciationDepletionAndAmortization": [_row(100.0)],
        "AmortizationOfIntangibleAssets": [_row(20.0)],
    }))
    assert da_annual_series(n) == {2024: 100.0}


# ---------------------------------------------------------------- 8

def test_compute_metrics_ebitda_includes_amortization():
    # EBITDA = 25_484e6 + (574e6 + 8_062e6) = 34_120e6 (not 26_058e6).
    # shares 1_000e6 * price 120.6 = market cap 120_600e6.
    # total debt = 60_000e6 (LTD) + 0 (missing current); cash 10_000e6
    # -> net debt 50_000e6; EV = 170_600e6.
    # ev_ebitda = 170_600e6 / 34_120e6 = 5.0 exactly (naive: 6.5469).
    # ev_ebit = 170_600 / 25_484 = 6.6942...
    n = _norm(
        SharesOutstanding=[_rec(2025, 1_000e6)],
        LongTermDebt=[_rec(2025, 60_000e6)],
        Cash=[_rec(2025, 10_000e6)],
        OperatingIncome=[_rec(2025, AVGO_OI)],
        Depreciation=[_rec(2025, AVGO_DEP, "Depreciation")],
        AmortizationOfIntangibles=[_rec(2025, AVGO_AMORT)],
    )
    m = compute_metrics(n, [], price=120.6)
    assert m["ebitda"] == pytest.approx(34_120e6)
    assert m["ev"] == pytest.approx(170_600e6)
    assert m["ev_ebitda"] == pytest.approx(5.0)
    assert m["ev_ebit"] == pytest.approx(170_600e6 / AVGO_OI)


# ---------------------------------------------------------------- 9

def test_multiples_history_ebitda_uses_da_but_pffo_uses_plain_depreciation():
    # FY2021 (bare Depreciation, amortization separate): price 10, shares 100
    # -> EV = 1000 (no debt/cash). OI 80, Dep 15, Amort 5.
    #   ebitda = 80 + (15 + 5) = 100 -> ev_ebitda = 1000/100 = 10.0
    #   ffo = NI 40 + Dep 15 = 55 (NO amortization) -> pffo = 1000/55 = 18.1818
    # FY2022 (combined tag Dep=20 already includes amortization 5): price 12
    # -> EV = 1200. OI 90 -> ebitda = 90 + 20 = 110 -> 1200/110 = 10.90909.
    #   ffo = NI 50 + 20 = 70 -> pffo = 1200/70 = 17.142857
    n = _norm(
        SharesOutstanding=[_rec(2021, 100.0), _rec(2022, 100.0)],
        OperatingIncome=[_rec(2021, 80.0), _rec(2022, 90.0)],
        NetIncome=[_rec(2021, 40.0), _rec(2022, 50.0)],
        Depreciation=[_rec(2021, 15.0, "Depreciation"),
                      _rec(2022, 20.0, "DepreciationAndAmortization")],
        AmortizationOfIntangibles=[_rec(2021, 5.0), _rec(2022, 5.0)],
    )
    df = pd.DataFrame(
        {"Close": [10.0, 12.0]},
        index=pd.to_datetime(["2021-12-31", "2022-12-31"]),
    )
    hist = {h["fy"]: h for h in multiples_history(n, df)}
    assert hist[2021]["ev_ebitda"] == pytest.approx(10.0)
    assert hist[2021]["pffo"] == pytest.approx(1000.0 / 55.0)
    assert hist[2022]["ev_ebitda"] == pytest.approx(1200.0 / 110.0)
    assert hist[2022]["pffo"] == pytest.approx(1200.0 / 70.0)


# ---------------------------------------------------------------- 10

def test_engine_ev_ebitda_fallback_uses_da_with_amortization():
    # FY2025: OI -100 + (20+30) = -50 -> not positive, skipped.
    # FY2024: OI 60 + (20+30) = 110 > 0 -> ev_ebitda = 1100/110 = 10.0
    # (without amortization: 1100/80 = 13.75).
    n = _norm(
        OperatingIncome=[_rec(2025, -100.0), _rec(2024, 60.0)],
        Depreciation=[_rec(2025, 20.0, "Depreciation"), _rec(2024, 20.0, "Depreciation")],
        AmortizationOfIntangibles=[_rec(2025, 30.0), _rec(2024, 30.0)],
    )
    metrics = {"ev": 1100.0, "ev_ebitda": None, "ev_ebit": 99.0, "shares": None}
    current, notes = _derive_current_multiples(n, [], metrics, price=10.0)
    assert current["ev_ebitda"] == pytest.approx(10.0)
    assert any("2024" in s for s in notes)
