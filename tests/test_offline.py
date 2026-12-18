#!/usr/bin/env python3
"""Offline deterministic unit tests for main.py pure functions.

No network: fetchers are monkeypatched with synthetic fixtures.
Run:  python -m unittest discover -s tests -v
  or: python tests/test_offline.py
"""

import datetime as dt
import json
import math
import statistics
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402

import main  # noqa: E402
import pilot_test  # noqa: E402


def make_df(closes, opens=None, adj=None, start="2024-01-02"):
    idx = pd.bdate_range(start, periods=len(closes))
    data = {"Close": [float(c) for c in closes]}
    if opens is not None:
        data["Open"] = [float(o) for o in opens]
    if adj is not None:
        data["Adj Close"] = [float(a) for a in adj]
    frame = pd.DataFrame(data, index=idx)
    frame.attrs["source"] = "synthetic"
    return frame


def run_backtest(frame, fast=2, slow=3, **kwargs):
    with mock.patch.object(main, "_yf_history", return_value=frame):
        return main.backtest_sma("TEST", fast, slow, **kwargs)


class BacktestTests(unittest.TestCase):
    def test_next_open_fill_excludes_overnight_gap(self):
        # Signal turns long on the first 110 close (bar 20). The fill
        # open (bar 21) gaps to 200; a next-open fill cannot earn the
        # 110 -> 200 gap, so the rule only pays entry + exit costs.
        closes = [100.0] * 20 + [110.0] * 20
        opens = [100.0] * 21 + [200.0] * 19
        res = run_backtest(make_df(closes, opens, adj=closes))
        self.assertNotIn("error", res)
        self.assertIn("next open", res["fill"])
        self.assertIn("Adj Close", res["price_series"])
        rule_total = float(res["equity_rule"].iloc[-1]) - 1.0
        self.assertAlmostEqual(rule_total, 0.998**2 - 1.0, places=9)
        # Buy & hold was invested from the evaluation start, so it
        # does earn the gap (minus its own entry/exit costs).
        bh_total = float(res["equity_bh"].iloc[-1]) - 1.0
        self.assertGreater(bh_total, 0.9)
        self.assertEqual(res["n_entries"], 1)
        self.assertGreaterEqual(res["n_trades"], res["n_entries"])
        self.assertIn("position changes", res["trades_definition"])

    def test_costs_charged_to_buy_and_hold_both_sides(self):
        # Flat price, rule never long: rule equity stays 1.0, B&H
        # pays 0.2%/side entry + forced final exit = 0.4% round trip.
        res = run_backtest(make_df([100.0] * 40, opens=[100.0] * 40))
        self.assertNotIn("error", res)
        self.assertEqual(res["n_trades"], 0)
        self.assertAlmostEqual(float(res["equity_rule"].iloc[-1]), 1.0, places=12)
        self.assertAlmostEqual(float(res["equity_bh"].iloc[-1]), 0.998**2, places=12)
        self.assertAlmostEqual(res["cost_per_side"], 0.002, places=12)
        self.assertIn("Close (price only", res["price_series"])

    def test_next_close_fallback_without_opens(self):
        closes = [100.0 + i for i in range(40)]
        res = run_backtest(make_df(closes))
        self.assertNotIn("error", res)
        self.assertIn("next close", res["fill"])

    def test_warmup_excluded_and_actual_span_reported(self):
        closes = [100.0 + i * 0.1 for i in range(60)]
        res = run_backtest(make_df(closes, opens=closes), fast=5, slow=20)
        self.assertNotIn("error", res)
        self.assertEqual(res["warmup_bars"], 20)
        self.assertEqual(res["total_bars"], 60)
        self.assertEqual(res["bars"], 60 - 21)  # evaluated returns only
        self.assertLess(res["actual_years"], 1.0)
        # OOS is rebased on the bar before the split, so the boundary
        # return/cost is counted, not dropped.
        self.assertLess(res["oos_base_date"], res["split_date"])
        eq = res["equity_rule"]
        split = int(len(eq) * 0.7)
        expected = float(eq.iloc[-1] / eq.iloc[split - 1]) - 1.0
        self.assertAlmostEqual(res["out_of_sample"]["rule"]["total_return"], expected, places=12)

    def test_validation_rejects_bad_inputs_without_fetching(self):
        def boom(*a, **k):  # validation must happen before any fetch
            raise AssertionError("fetch attempted for invalid input")

        bad = [
            (200, 200, {}),
            (200, 50, {}),
            (0, 200, {}),
            (50, -5, {}),
            (True, 200, {}),
            (50.0, 200, {}),
            (50, 200, {"fee": -0.1}),
            (50, 200, {"slippage": float("nan")}),
        ]
        with mock.patch.object(main, "_yf_history", side_effect=boom):
            for fast, slow, kwargs in bad:
                res = main.backtest_sma("TEST", fast, slow, **kwargs)
                self.assertIn("error", res, (fast, slow, kwargs))
            res = main.backtest_sma("../../tmp/evil", 50, 200)
            self.assertIn("error", res)

    def test_short_history_is_an_error_not_a_10y_label(self):
        res = run_backtest(make_df([100.0] * 100, opens=[100.0] * 100), fast=50, slow=200)
        self.assertIn("error", res)
        self.assertIn("need at least 230", res["error"])


class IndicatorTests(unittest.TestCase):
    def test_rsi_extremes_are_not_nan(self):
        up = main._rsi(pd.Series(range(1, 60), dtype=float)).iloc[-1]
        down = main._rsi(pd.Series(range(60, 1, -1), dtype=float)).iloc[-1]
        flat = main._rsi(pd.Series([5.0] * 60)).iloc[-1]
        self.assertEqual(float(up), 100.0)
        self.assertEqual(float(down), 0.0)
        self.assertEqual(float(flat), 50.0)

    def _tech_frame(self, closes, start="2023-01-02"):
        idx = pd.bdate_range(start, periods=len(closes))
        return pd.DataFrame(
            {
                "Open": closes,
                "High": [c + 1 for c in closes],
                "Low": [c - 1 for c in closes],
                "Close": closes,
                "Volume": [1000] * len(closes),
            },
            index=idx,
        )

    def test_bollinger_uses_population_std(self):
        closes = [100.0] * 240 + [200.0] * 10
        tech = main.compute_technicals(self._tech_frame(closes))
        last20 = closes[-20:]
        mid = sum(last20) / 20
        sd_pop = statistics.pstdev(last20)
        sd_sample = statistics.stdev(last20)
        pct_b_pop = (200.0 - (mid - 2 * sd_pop)) / (4 * sd_pop)
        pct_b_sample = (200.0 - (mid - 2 * sd_sample)) / (4 * sd_sample)
        self.assertAlmostEqual(tech["bollinger_pct_b"], pct_b_pop, places=9)
        self.assertNotAlmostEqual(tech["bollinger_pct_b"], pct_b_sample, places=3)

    def test_golden_cross_within_20_sessions(self):
        closes = [100.0] * 240 + [200.0] * 10
        tech = main.compute_technicals(self._tech_frame(closes))
        self.assertIsNotNone(tech["cross"])
        self.assertEqual(tech["cross"]["type"], "golden")
        self.assertEqual(tech["cross"]["sessions_ago"], 9)
        self.assertLess(tech["cross"]["sessions_ago"], 20)

    def test_old_cross_not_reported(self):
        closes = [100.0] * 200 + [200.0] * 60
        tech = main.compute_technicals(self._tech_frame(closes))
        self.assertTrue(tech["sma50_above_200"])
        self.assertIsNone(tech["cross"])

    def test_52w_high_is_intraday_high_with_bar_count(self):
        closes = [100.0] * 240 + [200.0] * 10
        frame = self._tech_frame(closes)
        frame.loc[frame.index[-5], "High"] = 999.0
        tech = main.compute_technicals(frame)
        self.assertEqual(tech["high52"], 999.0)
        self.assertEqual(tech["high52_bars"], 250)

    def test_weekly_macd_needs_real_history(self):
        closes = [100.0 + (i % 50) for i in range(1300)]
        tech = main.compute_technicals(self._tech_frame(closes, start="2020-01-02"))
        self.assertGreaterEqual(tech["macd_weekly_bars"], 104)
        self.assertIsNotNone(tech["macd_weekly"])
        short = main.compute_technicals(self._tech_frame([100.0] * 250))
        self.assertIsNone(short["macd_weekly"])  # ~50 weeks is not enough


XBRL_SNIPPET = """
<xbrli:context id="agg">
  <xbrli:period><xbrli:startDate>2026-01-01</xbrli:startDate>
  <xbrli:endDate>2026-03-31</xbrli:endDate></xbrli:period>
</xbrli:context>
<xbrli:context id='seg'>
  <xbrli:period><xbrli:startDate>2026-01-01</xbrli:startDate>
  <xbrli:endDate>2026-03-31</xbrli:endDate></xbrli:period>
  <xbrli:segment><xbrldi:explicitMember
    dimension="us-gaap:StatementBusinessSegmentsAxis">x:YouTubeMember
  </xbrldi:explicitMember></xbrli:segment>
</xbrli:context>
<xbrli:context id="typed">
  <xbrli:period><xbrli:instant>2026-03-31</xbrli:instant></xbrli:period>
  <xbrli:segment><xbrldi:typedMember dimension="x:RangeAxis">
    <x:range>0-1</x:range></xbrldi:typedMember></xbrli:segment>
</xbrli:context>
<xbrli:context id="bad-date">
  <xbrli:period><xbrli:instant>2026-02-31</xbrli:instant></xbrli:period>
</xbrli:context>
<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
<xbrli:unit id="shr"><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unit>
<xbrli:unit id="eps"><xbrli:divide>
  <xbrli:unitNumerator><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unitNumerator>
  <xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator>
</xbrli:divide></xbrli:unit>
<ix:nonFraction name="us-gaap:Revenues" contextRef="agg" unitRef="usd"
  scale="6" sign="-">1,234</ix:nonFraction>
<ix:nonFraction name="us-gaap:Revenues" contextRef="seg" unitRef="usd"
  scale="6">500</ix:nonFraction>
<ix:nonFraction name="us-gaap:Revenues" contextRef="typed" unitRef="usd"
  scale="6">999</ix:nonFraction>
<ix:nonFraction name="us-gaap:Revenues" contextRef="agg" unitRef="shr">777</ix:nonFraction>
<ix:nonFraction name="us-gaap:EarningsPerShareDiluted" contextRef="agg"
  unitRef="eps">2.50</ix:nonFraction>
<ix:nonFraction name="x:ZeroFact" contextRef="agg" unitRef="usd"
  format="ixt:zerodash">-</ix:nonFraction>
<ix:nonFraction name="x:ContFact" contextRef="agg" unitRef="usd"
  scale="3" continuedAt="c1">12</ix:nonFraction>
<ix:continuation id="c1">34</ix:continuation>
<ix:nonFraction name="x:NestedFact" contextRef="agg" unitRef="usd"
  scale="3"><span>56</span></ix:nonFraction>
<ix:nonFraction name="x:WordsFact" contextRef="agg" unitRef="usd"
  format="ixt:num-words">twelve</ix:nonFraction>
"""


class XbrlTests(unittest.TestCase):
    def setUp(self):
        self.contexts = main._xbrl_parse_contexts(XBRL_SNIPPET)
        self.facts = main._xbrl_parse_facts(XBRL_SNIPPET, self.contexts)
        self.by_name = {}
        for fact in self.facts:
            self.by_name.setdefault(fact["name"], []).append(fact)

    def test_scale_and_sign(self):
        agg = [f for f in self.by_name["us-gaap:Revenues"] if not f["members"]]
        usd = [f for f in agg if f["unit"] == "USD"]
        self.assertEqual(usd[0]["value"], -1234e6)

    def test_typed_member_does_not_vanish(self):
        typed = [f for f in self.by_name["us-gaap:Revenues"] if f["value"] == 999e6]
        self.assertEqual(len(typed), 1)
        self.assertTrue(typed[0]["members"])  # dimensional, not aggregate

    def test_units_resolved_including_divide(self):
        units = {f["unit"] for f in self.by_name["us-gaap:Revenues"]}
        self.assertEqual(units, {"USD", "shares"})
        eps = self.by_name["us-gaap:EarningsPerShareDiluted"][0]
        self.assertEqual(eps["unit"], "USD/shares")

    def test_zero_dash_continuation_nested_and_bad_format(self):
        self.assertEqual(self.by_name["x:ZeroFact"][0]["value"], 0.0)
        self.assertEqual(self.by_name["x:ContFact"][0]["value"], 1234e3)
        self.assertEqual(self.by_name["x:NestedFact"][0]["value"], 56e3)
        self.assertNotIn("x:WordsFact", self.by_name)

    def test_invalid_context_date_skipped_not_raised(self):
        self.assertNotIn("bad-date", self.contexts)

    def test_merge_rejects_wrong_unit_and_dimensional_subtotals(self):
        store = {}
        main._merge_filing_points(store, self.facts, ["us-gaap:Revenues"], None)
        values = set(store.values())
        self.assertEqual(values, {-1234e6})  # not 500/999/777 subtotals

    def test_merge_member_match_is_exact(self):
        store = {}
        main._merge_filing_points(store, self.facts, ["us-gaap:Revenues"], "YouTube")
        self.assertEqual(set(store.values()), {500e6})
        store = {}
        main._merge_filing_points(store, self.facts, ["us-gaap:Revenues"], "You")
        self.assertEqual(store, {})  # substring must not qualify

    def test_dur_class_14_week_quarter(self):
        start = dt.date(2026, 1, 1)
        self.assertEqual(main._dur_class(start, start + dt.timedelta(days=97)), "qtr")
        self.assertEqual(main._dur_class(None, start), "instant")


class SeriesTests(unittest.TestCase):
    def _points(self, q4_9m_start=dt.date(2025, 1, 1)):
        d = dt.date
        return {
            (d(2025, 1, 1), d(2025, 3, 31), "qtr"): 30.0,
            (d(2025, 4, 1), d(2025, 6, 30), "qtr"): 30.0,
            (d(2025, 7, 1), d(2025, 9, 30), "qtr"): 30.0,
            (q4_9m_start, d(2025, 9, 30), "ytd9"): 130.0,
            (d(2025, 1, 1), d(2025, 12, 31), "annual"): 100.0,
            (d(2026, 1, 1), d(2026, 3, 31), "qtr"): 35.0,
            (d(2026, 4, 1), d(2026, 6, 30), "qtr"): 35.0,
        }

    def test_q4_derivation_accepts_sign_flip_and_labels_derived(self):
        label, pts, derived = main._assemble_series(self._points())
        self.assertEqual(label, "quarterly")
        q4 = dict(pts)[dt.date(2025, 12, 31)]
        self.assertEqual(q4, -30.0)  # profitable year, loss Q4
        self.assertIn(dt.date(2025, 12, 31), derived)

    def test_q4_not_derived_from_mismatched_fiscal_start(self):
        label, pts, derived = main._assemble_series(self._points(q4_9m_start=dt.date(2025, 2, 1)))
        self.assertNotIn(dt.date(2025, 12, 31), dict(pts))
        self.assertEqual(derived, set())

    def test_yoy_negative_base_is_none(self):
        pts = [(dt.date(2025, 12, 31), -4.0), (dt.date(2026, 12, 31), -2.0)]
        self.assertIsNone(main._kpi_yoy(pts, "quarterly"))
        pts = [(dt.date(2025, 12, 31), 100.0), (dt.date(2026, 12, 31), 125.0)]
        self.assertAlmostEqual(main._kpi_yoy(pts, "quarterly"), 25.0)
        pts = [(dt.date(2025, 6, 30), 100.0), (dt.date(2026, 12, 31), 125.0)]
        self.assertIsNone(main._kpi_yoy(pts, "quarterly"))  # no ~12m-ago point


class FcTests(unittest.TestCase):
    def test_expected_unit_only(self):
        gaap = {
            "EarningsPerShareDiluted": {
                "units": {
                    "USD": [{"end": "2026-03-31", "val": 999, "filed": "2026-05-01"}],
                    "USD/shares": [
                        {
                            "start": "2026-01-01",
                            "end": "2026-03-31",
                            "val": 2.5,
                            "filed": "2026-05-01",
                        }
                    ],
                }
            },
            "Revenues": {
                "units": {"shares": [{"end": "2026-03-31", "val": 5, "filed": "2026-05-01"}]}
            },
        }
        rows = main._fc_rows(gaap, "EarningsPerShareDiluted")
        self.assertEqual([r["val"] for r in rows], [2.5])
        self.assertEqual(main._fc_rows(gaap, "Revenues"), [])

    def test_eps_not_derived_but_flow_is(self):
        d = dt.date
        rows = [
            {"start": d(2025, 1, 1), "end": d(2025, 9, 30), "val": 9.0, "filed": "2025-11-01"},
            {"start": d(2025, 1, 1), "end": d(2025, 12, 31), "val": 12.0, "filed": "2026-02-01"},
        ]
        self.assertEqual(main._fc_quarterly(rows, derive=False), [])
        derived = main._fc_quarterly(rows, derive=True)
        self.assertEqual(derived, [(d(2025, 12, 31), 3.0, d(2026, 2, 1))])

    def test_asof_by_filed_date_no_lookahead_and_staleness(self):
        d = dt.date
        pts = [(d(2025, 12, 31), 100.0, d(2026, 2, 15))]
        self.assertIsNone(main._fc_asof(pts, d(2026, 1, 31), by_filed=True))
        self.assertEqual(main._fc_asof(pts, d(2026, 3, 1), by_filed=True), 100.0)
        self.assertIsNone(main._fc_asof(pts, d(2027, 6, 1), by_filed=True))  # stale


class ParserTests(unittest.TestCase):
    def test_parse_int(self):
        self.assertEqual(main._parse_int("1,234"), 1234)
        self.assertEqual(main._parse_int("1,234.0"), 1234)
        self.assertEqual(main._parse_int(1234), 1234)
        self.assertIsNone(main._parse_int("N/A"))
        self.assertIsNone(main._parse_int(None))
        self.assertIsNone(main._parse_int(""))

    def test_valid_ticker_whitelist(self):
        for good in ("NVDA", "BRK.B", "BRK-B", "A1"):
            self.assertTrue(main._valid_ticker(good), good)
        for bad in ("../../tmp/evil", "/etc/passwd", "NVDA GP", "", "A" * 16, None):
            self.assertFalse(main._valid_ticker(bad), bad)

    def test_nasdaq_rows_sorted_and_coerced(self):
        payload = {
            "data": {
                "shortInterestTable": {
                    "rows": [
                        {
                            "settlementDate": "11/13/2026",
                            "interest": "300,000,000",
                            "avgDailyShareVolume": "100,000,000",
                            "daysToCover": "3.0",
                        },
                        {
                            "settlementDate": "11/30/2026",
                            "interest": "333,000,000.0",
                            "avgDailyShareVolume": "397,000,000",
                            "daysToCover": "1.0",
                        },
                    ]
                }
            }
        }
        with mock.patch.object(main, "_fetch_json", return_value=payload):
            res = main.fetch_short_interest("NVDA")
        self.assertEqual(res["latest"]["settlement_date"], "2026-11-30")
        self.assertEqual(res["latest"]["interest"], 333000000)
        self.assertEqual(res["latest"]["days_to_cover"], 1.0)
        self.assertEqual(res["prior"]["settlement_date"], "2026-11-13")

    def test_finra_parse_and_zero_volume(self):
        text = (
            "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n"
            "20261209|NVDA|25|1|100|Q\n"
            "20261209|OTHER|1|0|2|Q\n"
            "Trailer|3\n"
        )
        with mock.patch.object(main, "_fetch_bytes", return_value=text.encode()):
            res = main.fetch_short_volume("NVDA")
        self.assertEqual(res["short_pct"], 25.0)
        self.assertEqual(res["total_volume"], 100.0)
        zero = text.replace("|25|1|100|", "|0|0|0|")
        with mock.patch.object(main, "_fetch_bytes", return_value=zero.encode()):
            res = main.fetch_short_volume("NVDA")
        self.assertIsNone(res["short_pct"])  # n/a, never invented 0.0%

    def test_finra_malformed_row_walks_to_older_file(self):
        bad = "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume\n20261210|NVDA|x|1|y|Q\n"
        good = "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume\n20261209|NVDA|10|0|40|Q\n"
        with mock.patch.object(main, "_fetch_bytes", side_effect=[bad.encode(), good.encode()]):
            res = main.fetch_short_volume("NVDA")
        self.assertEqual(res["short_pct"], 25.0)


class MarketStatusTests(unittest.TestCase):
    def test_dst_spring_forward(self):
        # Mon 2026-03-09 (after spring forward): 14:00 UTC = 10:00 EDT.
        now = dt.datetime(2026, 3, 9, 14, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(main.market_status(now), "US MARKET OPEN")
        # Mon 2026-01-12 (EST): 14:00 UTC = 09:00 EST, before open.
        now = dt.datetime(2026, 1, 12, 14, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(main.market_status(now), "US MARKET CLOSED")

    def test_dst_fall_back_and_boundaries(self):
        # Mon 2026-11-02 (after fall back): 14:30 UTC = 09:30 EST.
        now = dt.datetime(2026, 11, 2, 14, 30, tzinfo=dt.timezone.utc)
        self.assertEqual(main.market_status(now), "US MARKET OPEN")
        et = ZoneInfo("America/New_York")
        self.assertEqual(
            main.market_status(dt.datetime(2026, 12, 11, 16, 0, tzinfo=et)),
            "US MARKET CLOSED",
        )
        # Saturday midday ET is closed; naive datetime reads as ET.
        self.assertEqual(main.market_status(dt.datetime(2026, 12, 12, 12, 0)), "US MARKET CLOSED")


class CacheTests(unittest.TestCase):
    def _write(self, path, **overrides):
        payload = {
            "schema": main._CACHE_SCHEMA,
            "ticker": "NVDA",
            "fetched_at": time.time(),
            "ttl_seconds": 24 * 3600,
            "complete": True,
            "data": {"series": []},
        }
        payload.update(overrides)
        path.write_text(json.dumps(payload))

    def test_roundtrip_and_atomic_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "NVDA.json"
            main._save_cache(path, "NVDA", {"series": []}, True, 24 * 3600)
            loaded = main._load_cache(path, "NVDA", 24 * 3600, lambda d: True)
            self.assertEqual(loaded, {"series": []})
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_partial_result_negative_ttl(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "NVDA.json"
            self._write(
                path,
                fetched_at=time.time() - main._NEGATIVE_TTL_SECONDS - 1,
                ttl_seconds=main._NEGATIVE_TTL_SECONDS,
                complete=False,
            )
            self.assertIsNone(main._load_cache(path, "NVDA", 24 * 3600, lambda d: True))

    def test_future_timestamp_schema_ticker_and_shape_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "NVDA.json"
            self._write(path, fetched_at=time.time() + 3600)
            self.assertIsNone(main._load_cache(path, "NVDA", 24 * 3600, lambda d: True))
            self._write(path, schema=1)
            self.assertIsNone(main._load_cache(path, "NVDA", 24 * 3600, lambda d: True))
            self._write(path, ticker="AAPL")
            self.assertIsNone(main._load_cache(path, "NVDA", 24 * 3600, lambda d: True))
            self._write(path)
            self.assertIsNone(main._load_cache(path, "NVDA", 24 * 3600, lambda d: False))
            path.write_text("{not json")
            self.assertIsNone(main._load_cache(path, "NVDA", 24 * 3600, lambda d: True))

    def test_validators_reject_malformed_payloads(self):
        self.assertFalse(main._valid_kpi_data({"series": [{"points": []}]}))
        self.assertFalse(main._valid_kpi_data({"series": [{"points": [["not-a-date", 1.0]]}]}))
        self.assertTrue(main._valid_kpi_data({"series": [{"points": [["2026-03-31", 1.0]]}]}))
        self.assertFalse(main._valid_fc_data({"series": {"rev": [["2026-03-31", 1.0]]}}))
        self.assertTrue(
            main._valid_fc_data({"series": {"rev": [["2026-03-31", 1.0, "2026-05-01"]]}})
        )


UBER_MDA_SNIPPET = """
<div>Financial and Operational Highlights</div>
<table>
<tr><td colspan="3">Three Months Ended September 30,</td></tr>
<tr><td colspan="3">(In millions, except percentages and per share amounts)</td>
<td colspan="3">2025</td><td colspan="3">2026</td>
<td colspan="3">% Change</td><td colspan="3">% Change (Constant Currency (1))</td></tr>
<tr><td colspan="3">Monthly Active Platform Consumers (2)</td>
<td colspan="3">189</td><td>215</td><td>14</td><td>%</td></tr>
<tr><td colspan="3">Trips (2)</td>
<td colspan="3">3,512</td><td>4,061</td><td>16</td><td>%</td></tr>
<tr><td colspan="3">Gross Bookings (2)</td>
<td colspan="3">$</td><td>49,740</td><td>$</td><td>59,819</td>
<td>20</td><td>%</td><td colspan="3">20</td><td>%</td></tr>
<tr><td colspan="3">Nine Months Ended September 30,</td></tr>
<tr><td colspan="3">Gross Bookings (2)</td>
<td colspan="3">$</td><td>100,000</td><td>$</td><td>170,000</td>
<td>70</td><td>%</td></tr>
</table>
"""


class UberMdaTests(unittest.TestCase):
    def test_ragged_colspan_rows_parse_with_unit(self):
        # Regression: expanded row widths are ragged (header wider
        # than MAPC row), so width matching rejected every row and
        # Gross bookings/Trips/MAPC were omitted in the live pilot.
        out = main._parse_uber_mda(UBER_MDA_SNIPPET)
        d = dt.date
        self.assertEqual(out["gross_bookings"][d(2026, 9, 30)], 59_819e6)
        self.assertEqual(out["gross_bookings"][d(2025, 9, 30)], 49_740e6)
        self.assertEqual(out["trips"][d(2026, 9, 30)], 4_061e6)
        self.assertEqual(out["mapc"][d(2026, 9, 30)], 215e6)
        # The nine-months section must not overwrite quarterly GB.
        self.assertNotIn(170_000e6, out["gross_bookings"].values())

    def test_pct_change_mismatch_rejects_row(self):
        bad = UBER_MDA_SNIPPET.replace(
            "<td>20</td><td>%</td><td colspan", "<td>55</td><td>%</td><td colspan"
        )
        out = main._parse_uber_mda(bad)
        self.assertEqual(out["gross_bookings"], {})
        self.assertTrue(out["trips"])  # other rows still parse

    def test_no_stated_unit_rejects_table(self):
        no_unit = UBER_MDA_SNIPPET.replace(
            "(In millions, except percentages and per share amounts)", "Amounts"
        )
        out = main._parse_uber_mda(no_unit)
        self.assertEqual(out["gross_bookings"], {})

    def test_unit_in_caption_before_table(self):
        caption = UBER_MDA_SNIPPET.replace(
            "(In millions, except percentages and per share amounts)", "Amounts"
        ).replace(
            "<div>Financial and Operational Highlights</div>",
            "<div>Financial and Operational Highlights (in millions)</div>",
        )
        out = main._parse_uber_mda(caption)
        self.assertEqual(out["gross_bookings"][dt.date(2026, 9, 30)], 59_819e6)


class MemberListTests(unittest.TestCase):
    def test_member_alternatives_match_exactly(self):
        facts = [
            {
                "name": "us-gaap:Revenues",
                "start": dt.date(2026, 7, 27),
                "end": dt.date(2026, 10, 25),
                "members": frozenset({("srt:ProductOrServiceAxis", "nvda:EdgeComputingMember")}),
                "value": 8_234e6,
                "unit": "USD",
            },
            {
                "name": "us-gaap:Revenues",
                "start": dt.date(2026, 7, 27),
                "end": dt.date(2026, 10, 25),
                "members": frozenset({("srt:ProductOrServiceAxis", "nvda:EdgeMember")}),
                "value": 1.0,
                "unit": "USD",
            },
        ]
        store = {}
        main._merge_filing_points(
            store, facts, ["us-gaap:Revenues"], ["EdgeComputingMember", "GamingMember"]
        )
        self.assertEqual(set(store.values()), {8_234e6})


class FcRegressionTests(unittest.TestCase):
    def test_fc_rows_keep_earliest_filed_not_comparative(self):
        gaap = {
            "Revenues": {
                "units": {
                    "USD": [
                        {
                            "start": "2025-07-28",
                            "end": "2025-10-26",
                            "val": 57_006e6,
                            "filed": "2025-11-19",
                        },
                        {  # same quarter as next year's comparative
                            "start": "2025-07-28",
                            "end": "2025-10-26",
                            "val": 57_006e6,
                            "filed": "2026-12-09",
                        },
                    ]
                }
            }
        }
        rows = main._fc_rows(gaap, "Revenues")
        self.assertEqual(rows[0]["filed"], "2025-11-19")

    def test_share_unit_normalization_and_change_note(self):
        d = dt.date
        pts = [(d(2009, 4, 26), 21.7e6, None)] + [
            (d(2010 + i, 4, 26), 22e9, None) for i in range(12)
        ]
        normalized, n = main._normalize_share_units(pts)
        self.assertEqual(n, 1)
        self.assertAlmostEqual(normalized[0][1], 21.7e9)
        # Cluster of thousands-tagged points around correct ones:
        # correct points must not be divided by 1000 just because
        # their local median is wrong-scale.
        cluster = [
            (d(2008, 7, 27), 22.2e9, None),
            (d(2008, 10, 26), 22.6e9, None),
            (d(2009, 4, 26), 21.7e6, None),
            (d(2009, 7, 26), 21.9e6, None),
            (d(2009, 10, 25), 23.0e6, None),
            (d(2010, 5, 2), 23.6e6, None),
        ] + [(d(2011 + i, 4, 26), 24e9, None) for i in range(10)]
        normalized, n = main._normalize_share_units(cluster)
        self.assertEqual(n, 4)
        self.assertTrue(all(v > 1e9 for _e, v, _f in normalized))
        # 10y base, sane percentage.
        note = main._shares_change_note(
            [(d(2016, 10, 25), 25e9, None), (d(2026, 10, 25), 24e9, None)]
        )
        self.assertIn("-4.0% vs 2016", note)
        # Absurd base (unit artefact) omits the percentage.
        self.assertEqual(
            main._shares_change_note(
                [(d(2016, 10, 25), 23.6e6, None), (d(2026, 10, 25), 24.18e9, None)]
            ),
            "",
        )

    def _synthetic_fc_data(self, bank=False):
        d = dt.date
        quarters = [d(2021, 3, 31) + dt.timedelta(days=91 * i) for i in range(20)]
        filed = [q + dt.timedelta(days=30) for q in quarters]

        def qtr(val):
            return [(q, val, f) for q, f in zip(quarters, filed)]

        series = {
            "revenue": qtr(100e9),
            "net_income": qtr(25e9),
            "operating_income": qtr(30e9),
            "da": qtr(1e9),
            "eps": qtr(1.0),
            "shares_diluted": qtr(24e9),
            "equity": qtr(200e9),
            "goodwill": qtr(20e9),
            "intangibles": qtr(3e9),
            "cash": qtr(30e9),
            "debt_noncurrent": qtr(30e9),
            "debt_current": qtr(1e9),
            "st_investments": qtr(35e9),
            "ocf": qtr(35e9),
            "capex": qtr(4e9),
            "gross_profit": qtr(70e9),
        }
        idx = pd.bdate_range("2021-01-04", "2026-12-10")
        price = pd.DataFrame({"Close": [100.0] * len(idx)}, index=idx)
        price.attrs["source"] = "synthetic"
        return {
            "series": series,
            "concepts": {"revenue": "Revenues"},
            "price": price,
            "price_source": "synthetic",
            "info": {"industry": "Banks" if bank else "Semiconductors"},
            "dividends": [],
            "sec_info": {"sic": "6021" if bank else "3674"},
            "partial": False,
            "shares_note": None,
        }

    def test_valuation_history_exists(self):
        val = main._fc_valuation_series(self._synthetic_fc_data())
        for key in ("pe", "ps", "pb", "ev_ebitda"):
            self.assertGreaterEqual(len(val[key]), 12, key)

    def test_bank_roe_render_unpacks_ttm_triples(self):
        # Regression: COF FC crashed with 'too many values to
        # unpack (expected 2)' on _fc_ttm triples in the ROE loop.
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "cof-fc.png"
            _path, lines = main.render_fiscal_chart(
                "COF", self._synthetic_fc_data(bank=True), out_path
            )
            self.assertTrue(out_path.exists())
        text = "\n".join(lines)
        self.assertIn("ROE (TTM)", text)
        self.assertIn("tangible $", text)


class PilotCheckTests(unittest.TestCase):
    _SEGMENT = (
        "BT NVDA SMA 50/200  source: yfinance\n"
        "IN-SAMPLE (first 70%):\n"
        "  Rule:     CAGR +45.32%  MDD -37.59%  Sharpe 1.14  TotRet +1260.79%\n"
        "  Buy&Hold: CAGR +54.43%  MDD -66.36%  Sharpe 1.12  TotRet +1980.41%\n"
        "OUT-OF-SAMPLE (last 30%):\n"
        "  Rule:     CAGR +33.14%  MDD -47.53%  Sharpe 0.83  TotRet +136.60%\n"
        "  Buy&Hold: CAGR +38.85%  MDD -47.53%  Sharpe 0.89  TotRet +168.45%\n"
    )

    def test_yfinance_does_not_false_fail_nan_check(self):
        # 'yfinance' contains the substring 'nan'; the old check
        # failed this exact segment in the live pilot.
        self.assertTrue(pilot_test.bt_metrics_ok(self._SEGMENT))

    def test_actual_nan_metric_fails(self):
        bad = self._SEGMENT.replace("Sharpe 1.14", "Sharpe nan")
        self.assertFalse(pilot_test.bt_metrics_ok(bad))

    def test_na_metrics_pass(self):
        seg = self._SEGMENT.replace("Sharpe 1.14", "Sharpe n/a")
        self.assertTrue(pilot_test.bt_metrics_ok(seg))


class MetricsTests(unittest.TestCase):
    def test_zero_variance_sharpe_is_nan_not_crash(self):
        idx = pd.bdate_range("2026-01-02", periods=10)
        metrics = main._metrics(pd.Series([1.0] * 10, index=idx))
        self.assertTrue(math.isnan(metrics["sharpe"]))
        self.assertEqual(metrics["total_return"], 0.0)


class AnomalyTests(unittest.TestCase):
    def test_vintage_change_note(self):
        rows = [
            {"start": "2024-01-01", "end": "2024-12-31", "val": 100, "filed": "2025-02-01"},
            {"start": "2024-01-01", "end": "2024-12-31", "val": 112, "filed": "2026-02-01"},
        ]
        note = main._vintage_change_note(rows, ocf_unchanged=True)
        self.assertIn("restated +12.0%", note)
        self.assertIn("no cash impact", note)
        self.assertEqual(main._vintage_change_note(rows[:1]), "")
        # Ancient restatement outside the 5y displayed window: noise.
        old_rows = rows + [
            {"start": "2012-07-01", "end": "2012-09-30", "val": 10, "filed": "2012-10-25"},
            {"start": "2012-07-01", "end": "2012-09-30", "val": -195, "filed": "2013-10-25"},
        ]
        self.assertIn("restated +12.0%", main._vintage_change_note(old_rows))

    def test_text_panel_titles_and_scale(self):
        pts = [(dt.date(2025, 3, 31), 1e9), (dt.date(2025, 6, 30), 2e9)]
        lines = main._text_panel("Revenue", pts, lambda v: f"${v / 1e9:.1f}B")
        self.assertIn("Revenue  $2.0B", lines[0])
        self.assertIn("max $2.0B", lines[0])
        self.assertIn("2025-03-31 to 2025-06-30", lines[-1])
        self.assertTrue(any("\u2588" in ln for ln in lines))

    def test_anomaly_lines_impairment_and_tax(self):
        ends = [
            dt.date(2025, 3, 31),
            dt.date(2025, 6, 30),
            dt.date(2025, 9, 30),
            dt.date(2025, 12, 31),
        ]
        s = {
            "revenue": [(e, 1000.0) for e in ends],
            "impairment": [(e, 100.0) for e in ends],
            "tax": [(e, 200.0) for e in ends],
            "pretax": [(e, 400.0) for e in ends],
        }
        lines = main._anomaly_lines("TEST", s)
        self.assertTrue(any("Impairment" in ln for ln in lines))
        self.assertTrue(any("tax" in ln for ln in lines))


class InsuranceBuildTests(unittest.TestCase):
    def _fact(self, start, end, value, members=(), unit="USD"):
        return {
            "name": main._UBER_INSURANCE_BUILD_CONCEPT,
            "start": start,
            "end": end,
            "members": frozenset(members),
            "value": value,
            "unit": unit,
        }

    def test_cumulative_rows_exclude_dimensioned_and_conflicts(self):
        d = dt.date
        facts = [
            self._fact(d(2026, 1, 1), d(2026, 9, 30), 1253e6),
            self._fact(d(2026, 1, 1), d(2026, 9, 30), 1253e6),  # duplicate table
            self._fact(
                d(2026, 1, 1),
                d(2026, 9, 30),
                999e6,
                members=(("x:Axis", "x:SubtotalMember"),),
            ),
            self._fact(d(2026, 1, 1), d(2026, 6, 30), 830e6, unit="shares"),
            self._fact(d(2025, 1, 1), d(2025, 12, 31), 2660e6),
            self._fact(d(2025, 1, 1), d(2025, 12, 31), 2600e6),  # conflict
        ]
        rows = main._cumulative_rows_from_facts(
            facts, main._UBER_INSURANCE_BUILD_CONCEPT, "2026-11-04"
        )
        self.assertEqual(rows, {(d(2026, 1, 1), d(2026, 9, 30)): (1253e6, "2026-11-04")})

    def test_ytd_chain_derives_quarters_and_ttm_benchmark(self):
        # Live UBER values verified Dec 18, 2026: FY2025 $2.660B,
        # 9M 2025 $2.079B, 9M 2026 $1.253B, TTM Q3 2026 $1.834B.
        d = dt.date
        raw = [
            (d(2025, 1, 1), d(2025, 3, 31), 675e6, "2025-05-07"),
            (d(2025, 1, 1), d(2025, 6, 30), 1487e6, "2025-08-06"),
            (d(2025, 1, 1), d(2025, 9, 30), 2079e6, "2025-11-04"),
            (d(2025, 1, 1), d(2025, 12, 31), 2660e6, "2026-02-13"),
            (d(2026, 1, 1), d(2026, 3, 31), 443e6, "2026-05-06"),
            (d(2026, 1, 1), d(2026, 6, 30), 830e6, "2026-08-05"),
            (d(2026, 1, 1), d(2026, 9, 30), 1253e6, "2026-11-04"),
        ]
        rows = [{"start": s, "end": e, "val": v, "filed": f} for s, e, v, f in raw]
        quarterly = main._fc_quarterly(rows)
        by_end = {e: v for e, v, _f in quarterly}
        self.assertEqual(by_end[d(2025, 12, 31)], 581e6)  # FY minus 9M
        self.assertEqual(by_end[d(2026, 6, 30)], 387e6)  # H1 minus Q1
        self.assertEqual(by_end[d(2026, 9, 30)], 423e6)  # 9M minus H1
        ttm = main._fc_ttm(quarterly)
        self.assertEqual(ttm[-1][0], d(2026, 9, 30))
        self.assertEqual(ttm[-1][1], 1834e6)
        self.assertEqual(ttm[-1][2], d(2026, 11, 4))  # knowable at Q3 filing

    def _fc_data(self, with_insurance=True, insurance_quarters=20):
        d = dt.date
        quarters = [d(2021, 3, 31) + dt.timedelta(days=91 * i) for i in range(20)]
        filed = [q + dt.timedelta(days=30) for q in quarters]

        def qtr(val, n=20):
            return [(q, val, f) for q, f in zip(quarters[:n], filed[:n])]

        series = {
            "revenue": qtr(100e9),
            "net_income": qtr(25e9),
            "operating_income": qtr(30e9),
            "da": qtr(1e9),
            "eps": qtr(1.0),
            "shares_diluted": qtr(10e9),
            "equity": qtr(200e9),
            "cash": qtr(30e9),
            "debt_noncurrent": qtr(30e9),
            "debt_current": qtr(1e9),
            "ocf": qtr(10e9),
            "capex": qtr(1e9),
            "sbc": qtr(2e9),
            "gross_profit": qtr(70e9),
        }
        if with_insurance:
            series["insurance_reserve_build"] = qtr(1e9, insurance_quarters)
        idx = pd.bdate_range("2021-01-04", "2026-12-10")
        price = pd.DataFrame({"Close": [100.0] * len(idx)}, index=idx)
        price.attrs["source"] = "synthetic"
        return {
            "ticker": "UBER",
            "series": series,
            "concepts": {"revenue": "Revenues"},
            "price": price,
            "price_source": "synthetic",
            "info": {"industry": "Application Software"},
            "dividends": [],
            "sec_info": {"sic": "7372"},
            "partial": False,
            "shares_note": None,
        }

    def test_adj_fcf_yield_deducts_insurance_build(self):
        # TTM adj FCF with insurance: 4 x (10 - 1 - 2 - 1) = $24B
        # on $1T market cap = 2.4%. Without the series: 2.8%.
        val = main._fc_valuation_series(self._fc_data(with_insurance=True))
        self.assertAlmostEqual(val["adj_fcf_yield"][-1][1], 2.4)
        val = main._fc_valuation_series(self._fc_data(with_insurance=False))
        self.assertAlmostEqual(val["adj_fcf_yield"][-1][1], 2.8)

    def test_adj_fcf_yield_omitted_when_insurance_ttm_missing(self):
        # Insurance series present but stale: later TTMs have no
        # matching insurance point and must not print unadjusted.
        val = main._fc_valuation_series(self._fc_data(insurance_quarters=8))
        self.assertTrue(val["adj_fcf_yield"])
        self.assertLess(val["adj_fcf_yield"][-1][0], dt.date(2024, 1, 1))

    def test_render_labels_deduction_and_drops_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            _path, lines = main.render_fiscal_chart(
                "UBER", self._fc_data(with_insurance=True), Path(tmp) / "uber.png"
            )
        text = "\n".join(lines)
        self.assertIn("OCF - capex - SBC - insurance reserve build", text)
        self.assertIn("deducts insurance reserve build", text)
        self.assertNotIn("overstated", text)
        with tempfile.TemporaryDirectory() as tmp:
            _path, lines = main.render_fiscal_chart(
                "UBER", self._fc_data(with_insurance=False), Path(tmp) / "uber.png"
            )
        text = "\n".join(lines)
        self.assertIn("treat yield as overstated", text)


class SbcPctRevenueTests(unittest.TestCase):
    def _fact(self, start, end, value, members=()):
        return {
            "name": "us-gaap:ShareBasedCompensation",
            "start": start,
            "end": end,
            "members": frozenset(members),
            "value": value,
            "unit": "USD",
        }

    def test_expense_sum_dimensioned_only(self):
        d = dt.date
        start, end = d(2026, 1, 1), d(2026, 3, 31)
        # NOW Q1 2026 expense by function, verified live Dec 18,
        # 2026: 84 + 12 + 150 + 236 + 76 = $558M. The
        # dimension-free cash-flow addback is $547M and excluded.
        members = [
            (("x:Axis", "x:CostMember"), 84e6),
            (("x:Axis", "x:TechMember"), 12e6),
            (("x:Axis", "x:SalesMember"), 150e6),
            (("x:Axis", "x:RdMember"), 236e6),
            (("x:Axis", "x:GaMember"), 76e6),
        ]
        facts = [self._fact(start, end, v, (m,)) for m, v in members]
        facts.append(self._fact(start, end, 84e6, (members[0][0],)))  # repeat table
        facts.append(self._fact(start, end, 547e6))  # cash-flow addback
        sums = main._sbc_expense_period_sums(facts)
        self.assertEqual(sums, {(start, end): 558e6})
        # A single component is not the total; a conflict omits.
        self.assertEqual(main._sbc_expense_period_sums(facts[:1]), {})
        conflict = facts + [self._fact(start, end, 90e6, (members[0][0],))]
        self.assertEqual(main._sbc_expense_period_sums(conflict), {})

    def test_pct_series_matches_known_now_quarters(self):
        # Verified live Dec 18, 2026: SBC expense $558M/$655M/$633M
        # on revenue $3,770M/$3,987M/$4,106M in Q1-Q3 2026.
        d = dt.date
        raw = [
            (d(2025, 1, 1), d(2025, 9, 30), 1461e6, "2025-10-30"),
            (d(2025, 1, 1), d(2025, 12, 31), 1955e6, "2026-01-29"),
            (d(2026, 1, 1), d(2026, 3, 31), 558e6, "2026-04-23"),
            (d(2026, 1, 1), d(2026, 6, 30), 1213e6, "2026-07-23"),
            (d(2026, 4, 1), d(2026, 6, 30), 655e6, "2026-07-23"),
            (d(2026, 1, 1), d(2026, 9, 30), 1846e6, "2026-10-28"),
            (d(2026, 7, 1), d(2026, 9, 30), 633e6, "2026-10-28"),
        ]
        rows = [{"start": s, "end": e, "val": v, "filed": f} for s, e, v, f in raw]
        revenue = [
            (d(2025, 12, 31), 3568e6, d(2026, 1, 29)),
            (d(2026, 3, 31), 3770e6, d(2026, 4, 23)),
            (d(2026, 6, 30), 3987e6, d(2026, 7, 23)),
            (d(2026, 9, 30), 4106e6, d(2026, 10, 28)),
        ]
        pts, derived = main._sbc_pct_revenue_series(rows, revenue)
        by_end = dict(pts)
        self.assertAlmostEqual(by_end[d(2026, 3, 31)], 14.8, places=1)
        self.assertAlmostEqual(by_end[d(2026, 6, 30)], 16.4, places=1)
        self.assertAlmostEqual(by_end[d(2026, 9, 30)], 15.4, places=1)
        self.assertIn(d(2025, 12, 31), derived)  # Q4 = FY minus 9M
        self.assertNotIn(d(2026, 9, 30), derived)

    def test_pct_series_omits_unmatched_and_impossible(self):
        d = dt.date
        rows = [
            {"start": d(2026, 1, 1), "end": d(2026, 3, 31), "val": 558e6, "filed": "2026-04-23"},
            {"start": d(2026, 4, 1), "end": d(2026, 6, 30), "val": 5000e6, "filed": "2026-07-23"},
        ]
        revenue = [(d(2026, 6, 30), 3987e6, d(2026, 7, 23))]  # Q1 unmatched, Q2 over 100%
        pts, _derived = main._sbc_pct_revenue_series(rows, revenue)
        self.assertEqual(pts, [])


if __name__ == "__main__":
    unittest.main()
