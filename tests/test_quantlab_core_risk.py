from datetime import date

from quantlab_core import DailyOHLCV, PendingOrder, PreTradeRiskContext, evaluate_pretrade_risk

SESSION = date(2024, 4, 1)


def bar(symbol, close=100, session=SESSION):
    return DailyOHLCV(symbol, session, close, close + 1, close - 1, close, 100_000)


def context(**overrides):
    values = {
        "mode": "alpaca_paper",
        "account_id": "account-1",
        "signal_session": SESSION,
        "cash_usd": 5_000,
        "equity_usd": 10_000,
        "positions": {"AAPL": 10},
        "pending_orders": (),
        "reference_bars": (bar("AAPL"), bar("MSFT", 50)),
    }
    values.update(overrides)
    return PreTradeRiskContext(**values)


def check(ctx, symbol="AAPL", side="buy", quantity=5, **identity):
    return evaluate_pretrade_risk(
        context=ctx,
        mode=identity.get("mode", "alpaca_paper"),
        account_id=identity.get("account_id", "account-1"),
        signal_session=identity.get("signal_session", SESSION),
        symbol=symbol,
        side=side,
        quantity=quantity,
    )


def test_buy_uses_raw_close_cash_and_concentration_limits():
    assert check(context()) is None
    assert check(context(cash_usd=499), quantity=5) == "insufficient_cash"
    assert check(context(), quantity=11) == "symbol_exposure_limit"
    pending = (PendingOrder("MSFT", "buy", 100),)
    assert check(context(pending_orders=pending), quantity=1) == "insufficient_cash"


def test_sell_checks_long_position_and_pending_sells_but_allows_risk_reduction():
    assert check(context(positions={"AAPL": 30}), side="sell", quantity=5) is None
    assert (
        check(context(positions={"AAPL": 30}, symbol_max_weight=0), side="sell", quantity=5)
        is None
    )
    pending = (PendingOrder("AAPL", "sell", 4),)
    assert check(context(pending_orders=pending), side="sell", quantity=7) == (
        "sell_exceeds_position"
    )


def test_context_identity_session_bars_and_account_values_fail_closed():
    assert check(context(), mode="local_simulated") == "risk_context_mismatch"
    assert check(context(), account_id="other") == "risk_context_mismatch"
    assert check(context(), signal_session=date(2024, 4, 2)) == "risk_context_mismatch"
    assert check(context(reference_bars=(bar("AAPL", session=date(2024, 4, 2)),))) == (
        "bar_session_mismatch"
    )
    assert check(context(reference_bars=(bar("MSFT"),))) == "missing_reference_bar"
    assert (
        check(
            context(
                pending_orders=(PendingOrder("MSFT", "buy", 1),),
                reference_bars=(bar("AAPL"),),
            )
        )
        == "missing_reference_bar"
    )
    assert check(context(equity_usd=0)) == "invalid_account_values"
    assert check(context(symbol_max_weight=0.21)) == "invalid_account_values"


def test_unrelated_positions_do_not_require_marks():
    ctx = context(positions={"AAPL": 10, "SPY": 20}, reference_bars=(bar("AAPL"),))
    assert check(ctx, quantity=5) is None
