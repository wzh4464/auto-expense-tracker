"""Verify the visible MOZE URL contract without opening an app."""

from importlib import import_module
from urllib.parse import parse_qs, urlsplit

import pytest


@pytest.fixture
def moze():
    return import_module("src.core.moze_integrator").MOZEIntegrator()


ORDER = {"account": "現金 + 卡", "subcategory": "午餐", "amount": "19.90"}
TRANSFER = {
    "sourceAccount": "Bank A",
    "targetAccount": "Wallet",
    "subcategory": "Top up",
    "sourceAmount": 100,
}


def test_expense_preserves_each_value(moze):
    data = dict(
        ORDER,
        store="A&B / 50%",
        currency="HKD",
        date="2026.12.18",
        time="08:05",
        note="a=b #?+",
        tags=["food", "工作"],
        reward=["Cash (5%)", "Points"],
        fee="0.50",
        feeName="服務",
        bonus=2,
        bonusName="Discount",
        project="Work",
        category="餐飲",
        name="Noodles",
    )
    url = moze.build_expense_url(data)
    assert url.startswith("moze://expense?")
    assert "%20" in url and "+" not in url and " " not in url
    assert parse_qs(urlsplit(url).query) == {
        key: [",".join(value) if isinstance(value, list) else str(value)]
        for key, value in data.items()
    }
    assert moze.validate_url(url)


def test_prefill_is_separate_from_immediate_write(moze):
    assert moze.build_preview_url({}) == "moze://new"
    assert moze.build_preview_url({"amount": "0.01"}) == "moze://new?amount=0.01"
    assert moze.build_income_url(ORDER).startswith("moze://income?")
    assert moze.build_transfer_url(TRANSFER).startswith("moze://transfer?")
    assert moze.build_preview_url(TRANSFER).startswith("moze://new?")
    assert moze.validate_url("moze://new?sourceAccount=Bank&subcategory=Top%20up")


def test_legacy_scheme_requires_deliberate_opt_in(moze):
    legacy = type(moze)(scheme="moze3")
    url = legacy.build_expense_url(ORDER)
    assert url.startswith("moze3://expense?")
    assert legacy.validate_url(url)
    assert not moze.validate_url(url)
    with pytest.raises(ValueError):
        type(moze)(scheme="http")


def test_transfer_amounts_and_currency(moze):
    fields = dict(
        TRANSFER,
        sourceCurrency="HKD",
        targetCurrency="USD",
        targetAmount="12.90",
        sourceFee="0.10",
        targetBonus=1,
    )
    url = moze.build_transfer_url(fields)
    assert parse_qs(urlsplit(url).query)["targetAmount"] == ["12.90"]
    assert moze.validate_url(url)
    assert moze.validate_url(moze.build_transfer_url(dict(TRANSFER, targetAmount=100)))
    for bad in [
        dict(fields, targetCurrency="HKD"),
        dict(fields, targetAmount=None),
        dict(TRANSFER, targetAccount="Bank A"),
        dict(TRANSFER, fee="1"),
        dict(TRANSFER, sourceAccount=""),
    ]:
        with pytest.raises(ValueError):
            moze.build_transfer_url(bad)


@pytest.mark.parametrize(
    "changes",
    [
        {"account": " "},
        {"subcategory": None},
        {"amount": 0},
        {"amount": True},
        {"amount": "NaN"},
        {"amount": "1e6"},
        {"amount": "-0.02"},
        {"amount": "1,23"},
        {"amount": "12.5.4"},
        {"currency": "dollar"},
        {"fee": -1},
        {"date": "2026.02.29"},
        {"date": "2026-12-28"},
        {"time": "24:01"},
        {"tags": ["a,b", "two"]},
        {"x-success": "other://unsafe"},
        {"note": "x" * 4000},
        {"store": "zero\nbreak"},
    ],
)
def test_invalid_input_cannot_create_a_direct_url(moze, changes):
    with pytest.raises(ValueError):
        moze.build_expense_url(dict(ORDER, **changes))


def test_optional_parameters_are_never_silently_truncated(moze):
    with pytest.raises(ValueError):
        moze.build_income_url(dict(ORDER, reward="Gold"))
    with pytest.raises(ValueError):
        type(moze)(max_length=40).build_expense_url(ORDER)
    assert "note=" not in moze.build_expense_url(dict(ORDER, note=None))


@pytest.mark.parametrize(
    "url",
    [
        "moze://expense",
        "moze://new?amount=-5",
        "moze://new?name=%ZZ",
        "moze://new?note=%FF",
        "moze://new?amount=3&amount=8",
        "moze://new?note=%0A",
        "moze://new?amount=4#anchor",
        "moze://user@new",
        "moze://external",
        "moze://new/another",
        "file:///new",
        "moze://new?x-error=other",
        "moze://new?note=  ",
        "moze://new?" + "a" * 2200,
    ],
)
def test_launcher_never_dispatches_unvalidated_data(moze, url):
    assert not moze.validate_url(url)
    with pytest.raises(ValueError):
        moze.launch_moze(url, opener=lambda _: pytest.fail("unexpected dispatch"))


def test_explicit_launch_requires_confirmation_for_direct_writes(moze):
    target = []
    direct = moze.build_income_url(ORDER)
    with pytest.raises(ValueError):
        moze.launch_moze(direct, opener=target.append)
    assert target == []
    preview = moze.build_preview_url(ORDER)

    def installed(url):
        target.append(url)
        return True

    def unavailable(_):
        raise OSError("no app")

    assert moze.launch_moze(preview, opener=installed)
    assert moze.launch_moze(direct, confirm=True, opener=installed)
    assert target == [preview, direct]
    assert not moze.launch_moze(preview, opener=unavailable)
    assert not moze.launch_moze(preview, opener=lambda _: False)
