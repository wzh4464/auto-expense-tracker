"""Check that merchant rules can be moved and corrected without data loss."""

import json
from pathlib import Path

import pytest

from src import config

LUNCH = {"category": "Dining", "subcategory": "Lunch"}
COFFEE = {"category": "Dining", "subcategory": "Coffee"}
RIDE = {"category": "Transit", "subcategory": "Taxi"}
ORIGINAL = {
    "accounts": {"Daily": {"type": "cash", "currency": "HKD"}},
    "categories": {"Dining": ["Lunch", "Coffee"], "Transit": ["Taxi"]},
    "merchant_mapping": {"Morning Cafe Ltd": LUNCH},
    "keyword_rules": {"latte|coffee": COFFEE, "taxi|的士": RIDE},
}


def test_unversioned_config_is_migrated_without_mutating_it(tmp_path):
    settings = config.Settings.model_validate(ORIGINAL)
    assert settings.version == 1
    assert settings.accounts["Daily"].currency == "HKD"
    assert "version" not in ORIGINAL
    dest = tmp_path / "preferences.json"
    settings.save(dest)
    assert config.Settings.load(dest) == settings
    assert json.loads(dest.read_text())["version"] == 1
    with pytest.raises(FileExistsError):
        settings.save(dest)


@pytest.mark.parametrize(
    "broken",
    [
        {"version": 2},
        {"accounts": {}},
        {"accounts": {"Daily": {"type": "cash", "currency": "HK"}}},
        {"accounts": {" ": {"type": "cash", "currency": "USD"}}},
        {"merchant_mapping": {"": COFFEE}},
        {"merchant_mapping": {"X": {"category": "Dining", "subcategory": "Taxi"}}},
        {"categories": {"Dining": ["Lunch", "Coffee", "Lunch"]}},
        {"keyword_rules": {"a||b": RIDE}},
        {"keyword_rules": {"coffee": COFFEE, "taxi|Coffee": RIDE}},
        {"merchant_mapping": {"Store": COFFEE, "STORE": LUNCH}},
        {"extra_field": 7},
    ],
)
def test_ambiguous_and_dangling_rules_are_rejected(broken):
    with pytest.raises(ValueError):
        config.Settings.model_validate(dict(ORIGINAL, **broken))


def test_match_priority_and_uncertainty():
    settings = config.Settings.model_validate(ORIGINAL)
    for store in ["Morning Café Ltd", "MORNING CAFE LTD.", "Morning Cafe Ltd #102"]:
        assert settings.suggest(store).subcategory == "Lunch"
    assert settings.suggest("Flagship COFFEE Shop").subcategory == "Coffee"
    assert settings.suggest("城市的士服務").subcategory == "Taxi"
    assert settings.suggest("coffee taxi") is None
    assert settings.suggest("Taxidermist") is None
    assert settings.suggest("Unlisted Market") is None
    assert settings.suggest("Morning Cafe Ldt").subcategory == "Lunch"


def test_fuzzy_matching_does_not_resolve_a_tie():
    settings = config.Settings.model_validate(
        dict(
            ORIGINAL, merchant_mapping={"Market Place A": RIDE, "Market Place B": LUNCH}
        )
    )
    assert settings.suggest("Market Place C") is None


def test_correction_survives_export_and_overrides_keyword(tmp_path):
    settings = config.Settings.model_validate(ORIGINAL)
    updated = settings.corrected("Coffee Hut", "Dining", "Lunch")
    assert settings.suggest("Coffee Hut").subcategory == "Coffee"
    dest = tmp_path / "v2.json"
    updated.save(dest)
    assert config.Settings.load(dest).suggest("coffee hut").subcategory == "Lunch"
    with pytest.raises(ValueError):
        settings.corrected("Coffee Hut", "Unknown", "Lunch")
    with pytest.raises(ValueError):
        settings.corrected("  ", "Dining", "Lunch")


@pytest.mark.parametrize("name,code", [("hk", "HKD"), ("us", "USD")])
def test_local_templates_have_valid_moze_targets(name, code):
    settings = config.Settings.load(Path("examples") / f"{name}.json")
    assert settings.accounts["Wallet"].currency == code
    assert settings.suggest("Coffee Store").category in settings.categories
