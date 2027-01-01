"""Plans are billed monthly only: the annual option was dropped (owner, 2027-01-01).

The subscribe page renders the plan list from ``backend.routers.account``; it must
offer no annual price, so nothing in the app suggests a yearly plan exists. Terms
section 6 says the billing cycle is monthly.
"""

from backend.routers import account


def test_no_plan_carries_an_annual_price() -> None:
    for plan in account._PLANS:
        dumped = plan.model_dump()
        assert "annual_price_usd" not in dumped
        assert not any("annual" in key or "year" in key for key in dumped)


def test_the_plan_schema_has_no_annual_field() -> None:
    assert "annual_price_usd" not in account.PlanOption.model_fields


def test_the_monthly_prices_are_unchanged() -> None:
    assert [(p.id, p.price_usd_month, p.monthly_credits) for p in account._PLANS] == [
        ("starter", 500, 1_000),
        ("freelancer", 1_500, 3_000),
        ("agency", 3_000, 6_000),
    ]
