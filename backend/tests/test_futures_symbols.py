"""Tests for China futures symbol normalization and vendor bidirectional mapping."""

from __future__ import annotations

import pytest

from app.futures.symbols import (
    FUTURES_EXCHANGES,
    expand_czce_yymm,
    from_akshare_symbol,
    from_tqsdk_symbol,
    is_futures_symbol,
    normalize_futures_symbol,
    parse_futures_symbol,
    to_akshare_symbol,
    to_tqsdk_symbol,
)


class TestCzceExpansion:
    def test_expand_within_current_decade(self):
        assert expand_czce_yymm("609", ref_year=2026) == "2609"
        assert expand_czce_yymm("701", ref_year=2026) == "2701"
        assert expand_czce_yymm("509", ref_year=2026) == "2509"
        assert expand_czce_yymm("305", ref_year=2026) == "2305"

    def test_expand_cross_decade_forward_and_backward(self):
        # 2026 window is [2023, 2032]: '005' -> 2030, '201' -> 2032
        assert expand_czce_yymm("005", ref_year=2026) == "3005"
        assert expand_czce_yymm("201", ref_year=2026) == "3201"
        # Historical CSV from 2019: window [2016, 2025] -> '905' = 2019, '001' = 2020
        assert expand_czce_yymm("905", ref_year=2019) == "1905"
        assert expand_czce_yymm("001", ref_year=2019) == "2001"
        # Decade rollover in 2021: window [2018, 2027] -> '905' = 2019, '105' = 2021
        assert expand_czce_yymm("905", ref_year=2021) == "1905"
        assert expand_czce_yymm("105", ref_year=2021) == "2105"

    @pytest.mark.parametrize("bad", ["", "60", "2609", "600", "613", "abc"])
    def test_invalid_czce_yymm_fails_closed(self, bad: str):
        with pytest.raises(ValueError):
            expand_czce_yymm(bad, ref_year=2026)


class TestNormalizeAndParse:
    @pytest.mark.parametrize(
        ("raw", "exchange", "expected"),
        [
            ("rb2610.shfe", None, "RB2610.SHFE"),
            ("m2609.DCE", None, "M2609.DCE"),
            ("MA609.CZCE", None, "MA2609.CZCE"),
            ("sc2608.ine", None, "SC2608.INE"),
            ("si2609.gfex", None, "SI2609.GFEX"),
            ("if2606.cffex", None, "IF2606.CFFEX"),
            ("rb2610", "shfe", "RB2610.SHFE"),
            ("MA609", "CZCE", "MA2609.CZCE"),
            ("rb888.shfe", None, "RB888.SHFE"),
            ("if999.cffex", None, "IF999.CFFEX"),
        ],
    )
    def test_all_six_exchanges_and_continuous(
        self, raw: str, exchange: str | None, expected: str
    ):
        assert normalize_futures_symbol(raw, exchange=exchange, ref_year=2026) == expected

    def test_parse_contract_types(self):
        c = parse_futures_symbol("rb2610.shfe")
        assert c.symbol == "RB2610.SHFE"
        assert c.product_id == "RB"
        assert c.contract_code == "2610"
        assert c.exchange == "SHFE"
        assert c.contract_type == "contract"

        m = parse_futures_symbol("IF888.CFFEX")
        assert m.contract_type == "main"
        assert m.contract_code == "888"

        idx = parse_futures_symbol("AU999.SHFE")
        assert idx.contract_type == "index"
        assert idx.contract_code == "999"

    def test_non_czce_3_digit_rejected(self):
        with pytest.raises(ValueError, match="CZCE"):
            normalize_futures_symbol("RB610.SHFE", ref_year=2026)

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "RB2610",
            "000001.SZ",
            "RB2613.SHFE",
            "RB2600.SHFE",
            "RB2610.UNKNOWN",
            "1234.SHFE",
        ],
    )
    def test_invalid_symbols_fail_closed(self, bad: str):
        with pytest.raises(ValueError):
            normalize_futures_symbol(bad, ref_year=2026)
        assert not is_futures_symbol(bad)

    def test_exchange_mismatch_fails_closed(self):
        with pytest.raises(ValueError, match="mismatch"):
            normalize_futures_symbol("RB2610.SHFE", exchange="DCE")

    def test_exchanges_set_complete(self):
        expected = {"SHFE", "DCE", "CZCE", "INE", "GFEX", "CFFEX"}
        assert expected == FUTURES_EXCHANGES


class TestVendorMapping:
    @pytest.mark.parametrize(
        ("tq", "canonical"),
        [
            ("SHFE.rb2610", "RB2610.SHFE"),
            ("DCE.m2609", "M2609.DCE"),
            ("CZCE.MA609", "MA2609.CZCE"),
            ("INE.sc2608", "SC2608.INE"),
            ("GFEX.si2609", "SI2609.GFEX"),
            ("CFFEX.IF2606", "IF2606.CFFEX"),
            ("KQ.m@SHFE.rb", "RB888.SHFE"),
            ("KQ.i@SHFE.rb", "RB999.SHFE"),
            ("KQ.m@CZCE.MA", "MA888.CZCE"),
            ("KQ.i@CFFEX.IF", "IF999.CFFEX"),
        ],
    )
    def test_tqsdk_roundtrip(self, tq: str, canonical: str):
        assert from_tqsdk_symbol(tq, ref_year=2026) == canonical
        assert to_tqsdk_symbol(canonical) == tq

    def test_invalid_tqsdk_fails_closed(self):
        with pytest.raises(ValueError):
            from_tqsdk_symbol("SSE.600519")
        with pytest.raises(ValueError):
            from_tqsdk_symbol("")
        with pytest.raises(ValueError, match=r"KQ\.m@/KQ\.i@"):
            from_tqsdk_symbol("SHFE.rb888")
        with pytest.raises(ValueError, match=r"KQ\.m@/KQ\.i@"):
            from_tqsdk_symbol("CZCE.MA999")

    @pytest.mark.parametrize(
        ("ak", "exchange", "canonical", "back"),
        [
            ("RB0", "SHFE", "RB888.SHFE", "RB0"),
            ("v0", "DCE", "V888.DCE", "V0"),
            ("rb2610", "SHFE", "RB2610.SHFE", "RB2610"),
            ("MA609", "CZCE", "MA2609.CZCE", "MA2609"),
            ("IF2606", "CFFEX", "IF2606.CFFEX", "IF2606"),
        ],
    )
    def test_akshare_bidirectional(
        self, ak: str, exchange: str, canonical: str, back: str
    ):
        assert from_akshare_symbol(ak, exchange=exchange, ref_year=2026) == canonical
        assert to_akshare_symbol(canonical) == back

    def test_akshare_index_fails_closed(self):
        with pytest.raises(ValueError, match="index"):
            to_akshare_symbol("RB999.SHFE")
