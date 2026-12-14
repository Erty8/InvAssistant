"""Canonical financial concepts and their us-gaap XBRL tag fallbacks.

SEC filers do not all report the same XBRL tag for the same underlying line
item -- companies change tags across fiscal years (e.g. when adopting ASC
606 revenue recognition), and different filers pick different tags for
economically-equivalent figures. To get a consistent time series per
concept, each canonical concept below maps to an *ordered* list of us-gaap
tags to try, from most to least preferred. The extraction logic in
``normalizer.py`` walks this list in order and uses the first tag that is
actually present (with at least one ``USD`` fact) in a given filer's
companyfacts document -- it does not merge values across tags, since mixing
tags for the same concept within a single time series can silently combine
incompatible definitions.

Concepts are also classified as either "flow" (income-statement /
cash-flow items that describe an activity over a period, with both a
``start`` and an ``end`` date) or "stock" (balance-sheet items that are a
snapshot at a single point in time, with only an ``end`` date). This
distinction drives period-selection heuristics in the normalizer, e.g.
verifying that an annual "flow" figure actually spans ~12 months rather
than being a stray quarter reported inside a 10-K.

Most concepts are reported in plain USD in SEC's companyfacts documents,
but per-share and share-count concepts (e.g. ``EPS``, ``SharesOutstanding``)
are reported under different XBRL unit keys (``USD/shares``, ``shares``
respectively) rather than ``USD``. ``CONCEPT_UNITS`` records, per concept,
which unit keys the normalizer should look for -- see its docstring below.
"""

from typing import Dict, List

#: Canonical concept name -> ordered list of us-gaap tags to try, most
#: preferred first. The first tag with usable data wins; later tags in the
#: list are only used as a fallback when earlier ones are absent.
CONCEPTS: Dict[str, List[str]] = {
    "Revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
    ],
    "NetIncome": [
        "NetIncomeLoss",
        # Filers that stopped tagging NetIncomeLoss (Caterpillar after 2010,
        # Exelon after 2012, Freeport never; Broadcom from FY2025). Rows merge
        # per period with NetIncomeLoss winning, so these only fill gaps.
        # Common-holder income comes first: the consolidated ProfitLoss
        # includes noncontrolling interests (Freeport FY2025: $4.15B vs $2.20B).
        "NetIncomeLossAvailableToCommonStockholdersBasic",
        "ProfitLoss",
    ],
    "TotalAssets": [
        "Assets",
    ],
    "TotalLiabilities": [
        "Liabilities",
    ],
    "StockholdersEquity": [
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    ],
    "OperatingCashFlow": [
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ],
    "Cash": [
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    ],
    "CurrentAssets": [
        "AssetsCurrent",
    ],
    "CurrentLiabilities": [
        "LiabilitiesCurrent",
    ],
    "GrossProfit": [
        "GrossProfit",
    ],
    "OperatingIncome": [
        "OperatingIncomeLoss",
    ],
    "LongTermDebt": [
        "LongTermDebtNoncurrent",
        # Noncurrent debt under the tags filers actually use when they skip
        # LongTermDebtNoncurrent: Broadcom's 10-Ks since FY2022 (incl.
        # finance leases), Oracle's notes, Hims & Hers' convertibles.
        "LongTermDebtAndCapitalLeaseObligations",
        "LongTermNotesPayable",
        "LongTermNotesAndLoans",
        "ConvertibleDebtNoncurrent",
        "LongTermDebt",
    ],
    "CapEx": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        # Some filers (e.g. NVIDIA after ~2013) report capex combined with
        # intangible purchases under this broader tag instead.
        "PaymentsToAcquireProductiveAssets",
    ],
    "DividendsPaid": [
        "PaymentsOfDividendsCommonStock",
        "PaymentsOfDividends",
    ],
    "EPS": [
        "EarningsPerShareDiluted",
        "EarningsPerShareBasic",
    ],
    "SharesOutstanding": [
        # The dei-taxonomy cover-page tag is preferred: it's an actual
        # point-in-time share count (as of the filing's cover page), which
        # is what a market-cap calculation wants, whereas the us-gaap
        # fallbacks below are period-weighted averages. See TAG_TAXONOMY.
        "EntityCommonStockSharesOutstanding",
        "WeightedAverageNumberOfDilutedSharesOutstanding",
        "WeightedAverageNumberOfSharesOutstandingBasic",
        "CommonStockSharesOutstanding",
    ],
    "LongTermDebtCurrent": [
        "LongTermDebtCurrent",
        "LongTermDebtAndCapitalLeaseObligationsCurrent",
        "DebtCurrent",
        "NotesPayableCurrent",
    ],
    "Buyback": [
        "PaymentsForRepurchaseOfCommonStock",
    ],
    "RnD": [
        "ResearchAndDevelopmentExpense",
    ],
    "SBC": [
        "ShareBasedCompensation",
    ],
    "Receivables": [
        "AccountsReceivableNetCurrent",
    ],
    "Depreciation": [
        "DepreciationDepletionAndAmortization",
        "DepreciationAmortizationAndAccretionNet",
        "DepreciationAndAmortization",
        "Depreciation",
    ],
    # Intangible-asset amortization reported on its own line. Only used to
    # complete EBITDA when the filer's D&A is the bare PP&E-only
    # ``Depreciation`` tag (see ``normalizer.da_annual_series``, SPEC.md
    # Sec.34); never added on top of a combined D&A tag.
    "AmortizationOfIntangibles": [
        "AmortizationOfIntangibleAssets",
        "AmortizationOfAcquiredIntangibleAssets",
    ],
    "GainOnSaleRealEstate": [
        "GainLossOnSaleOfProperties",
        "GainsLossesOnSalesOfInvestmentRealEstate",
        "GainLossOnDispositionOfRealEstateInvestments",
    ],
    "RealEstateImpairment": [
        "ImpairmentOfRealEstate",
        "RealEstateImpairment",
    ],
    "RetainedEarningsAccumulatedDeficit": [
        "RetainedEarningsAccumulatedDeficit",
    ],
    "PropertyPlantAndEquipmentGross": [
        "PropertyPlantAndEquipmentGross",
    ],
    "SellingGeneralAndAdministrativeExpense": [
        "SellingGeneralAndAdministrativeExpense",
        "SellingGeneralAndAdministrativeExpenses",
    ],
    # Financial-filer income-statement top line: total revenue NET of interest
    # expense. Banks and lenders tag their ASC-606 contract-fee slice under
    # "Revenue"'s preferred tag, which for them is only a fraction of the real
    # top line, so ``normalizer._apply_net_revenue_basis`` prefers this series
    # when the two disagree materially (SPEC.md Sec.19).
    "NetRevenue": [
        "RevenuesNetOfInterestExpense",
    ],
    "InterestIncome": [
        "InterestIncomeOperating",
        "InterestAndDividendIncomeOperating",
    ],
    "NoninterestIncome": [
        "NoninterestIncome",
    ],
    # Deposit funding, used as a materiality trigger for classifying a filer
    # as a bank in economic substance regardless of its SIC code (SPEC.md
    # Sec.20a). The fallback tag is a strictly narrower measure
    # (interest-bearing deposits only); because that can only UNDER-state the
    # deposits/liabilities share, a mixed series can suppress the trigger but
    # never produce a false positive.
    "Deposits": [
        "Deposits",
        "InterestBearingDepositLiabilities",
    ],
    # Deducted from StockholdersEquity to get tangible equity, the base for
    # ROTCE and P/TBV (SPEC.md Sec.23). A filer with no goodwill simply does
    # not tag it, so a missing series is treated as zero downstream.
    "Goodwill": [
        "Goodwill",
    ],
    "IntangibleAssets": [
        "IntangibleAssetsNetExcludingGoodwill",
        "FiniteLivedIntangibleAssetsNet",
    ],
}

#: Concepts that describe an activity over a period (both ``start`` and
#: ``end`` dates are meaningful). Income-statement and cash-flow-statement
#: line items fall in this bucket.
FLOW_CONCEPTS = {
    "Revenue", "NetIncome", "OperatingCashFlow",
    "GrossProfit", "OperatingIncome", "CapEx", "DividendsPaid",
    "EPS", "SharesOutstanding", "Buyback", "RnD", "SBC", "Depreciation",
    "AmortizationOfIntangibles",
    "GainOnSaleRealEstate", "RealEstateImpairment",
    "SellingGeneralAndAdministrativeExpense",
    "NetRevenue", "InterestIncome", "NoninterestIncome",
}

#: ``Depreciation`` fallback tags that already INCLUDE amortization. A
#: ``Depreciation`` record whose winning tag is NOT in this set (i.e. the bare
#: ``Depreciation`` tag, PP&E only) needs the separately reported intangible
#: amortization added to form EBITDA D&A (SPEC.md Sec.34).
DA_COMBINED_TAGS = frozenset({
    "DepreciationDepletionAndAmortization",
    "DepreciationAmortizationAndAccretionNet",
    "DepreciationAndAmortization",
})

#: Concepts that are a point-in-time snapshot (only ``end`` is meaningful).
#: Balance-sheet line items fall in this bucket. Defined as "everything in
#: CONCEPTS that isn't a flow concept" so new concepts default to "stock"
#: unless explicitly added to FLOW_CONCEPTS.
STOCK_CONCEPTS = set(CONCEPTS) - FLOW_CONCEPTS

#: Canonical concept name -> ordered list of acceptable XBRL unit keys, most
#: preferred first. Concepts absent from this dict default to ``["USD"]``
#: (the common case for monetary income-statement/balance-sheet/cash-flow
#: items). Per-share figures and share counts are reported under different
#: unit keys in companyfacts, so they need an explicit entry here.
CONCEPT_UNITS: Dict[str, List[str]] = {
    "EPS": ["USD/shares"],
    "SharesOutstanding": ["shares"],
}

#: Tag name -> XBRL taxonomy it's reported under, for tags that live outside
#: ``us-gaap``. Every tag not listed here defaults to ``"us-gaap"`` (the
#: common case for essentially all financial-statement line items).
#: ``EntityCommonStockSharesOutstanding`` is a "dei" (Document and Entity
#: Information) taxonomy tag -- it's the point-in-time share count SEC
#: filers report on their cover page, not a financial-statement fact, so
#: SEC's companyfacts document files it under ``facts["dei"]`` rather than
#: ``facts["us-gaap"]``. The normalizer consults this map to look each tag
#: up in the right taxonomy sub-dict (see ``normalizer._extract_concept``).
TAG_TAXONOMY: Dict[str, str] = {
    "EntityCommonStockSharesOutstanding": "dei",
}
