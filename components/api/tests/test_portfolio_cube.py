from datetime import UTC, datetime, timedelta

from factorlab.components.api.portfolio_cube import holding_bucket, keep, order_side, parse_filter

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def test_parse_filter_reads_the_web_pivot_format():
    assert parse_filter("side:long,short;sector:45,~;bad;:x") == {
        "side": {"long", "short"},
        "sector": {"45", None},
    }
    assert parse_filter("") == {}


def test_keep_ignores_fields_the_row_does_not_have():
    row = {"side": "long", "sector": None}
    assert keep(row, {"sector": {None}, "market_cap": {"mega"}})
    assert not keep(row, {"side": {"short"}})


def test_holding_buckets_match_the_web_thresholds():
    opened = NOW - timedelta(days=200)
    assert holding_bucket(opened, opened + timedelta(days=6), NOW) == "lt1w"
    assert holding_bucket(opened, opened + timedelta(days=7), NOW) == "1w-1m"
    assert holding_bucket(opened, opened + timedelta(days=100), NOW) == "1m-6m"
    assert holding_bucket(opened, None, NOW) == "gt6m"


def test_order_side_is_buy_sell_or_mixed():
    assert order_side("BUY") == "buy"
    assert order_side("SELL") == "sell" and order_side("SSHORT") == "sell"
    assert order_side("BUY,SELL") is None


def test_order_cells_count_tag_statuses_per_field_combination():
    from types import SimpleNamespace

    from factorlab.components.api.portfolio_cube import order_cells

    def order(side, status, theme=None):
        return SimpleNamespace(
            side=side,
            tag_status=status,
            account_id="U1",
            broker_code="ibkr",
            product_type="STK",
            currency="USD",
            account_mode="live",
            simulated=False,
            theme_id=theme,
            strategy_id=None,
            trade_name_id=None,
            attributes={"sector": {"id": "45", "label": "IT"}},
        )

    cells = order_cells(
        [
            order("BUY", "tagged", "t"),
            order("BUY", "untagged"),
            order("BUY", "untagged"),
            order("BUY,SELL", "untagged"),
        ],
        ["sector"],
    )
    by = {(cell.side, cell.theme_id): cell for cell in cells}
    assert (by["buy", "t"].orders, by["buy", "t"].tagged) == (1, 1)
    assert (by["buy", None].orders, by["buy", None].untagged) == (2, 2)
    assert by["mixed", None].orders == 1 and by["buy", None].attributes["sector"]["id"] == "45"
