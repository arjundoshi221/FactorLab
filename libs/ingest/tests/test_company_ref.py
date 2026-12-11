"""CompanyRef identity schemes: SEC CIK (default) and ISIN (India fundamentals)."""

from __future__ import annotations

import pytest

from factorlab.ingest.datasets.fundamentals import CompanyRef, isin_check_digit_ok


def test_cik_is_the_default_scheme_and_pads_to_ten_digits():
    ref = CompanyRef("320193", "AAPL")
    assert ref.scheme == "cik"
    assert ref.id == ref.cik == "320193"
    assert ref.padded == "0000320193"


@pytest.mark.parametrize("bad", ["", "12a", "12345678901"])
def test_cik_must_be_up_to_ten_digits(bad):
    with pytest.raises(ValueError, match="CIK"):
        CompanyRef(bad)


@pytest.mark.parametrize("isin", ["INE467B01029", "INE002A01018", "US0378331005", "INE009A01021"])
def test_valid_isins(isin):
    assert isin_check_digit_ok(isin)
    ref = CompanyRef(isin, "X", country_code="IN", scheme="isin")
    assert ref.padded == isin


def test_isin_padded_is_upper_cased():
    assert CompanyRef("ine467b01029", scheme="isin").padded == "INE467B01029"


@pytest.mark.parametrize(
    "bad",
    [
        "INE467B01028",  # wrong check digit
        "INE467B0102",  # 11 chars
        "INE467B010290",  # 13 chars
        "1NE467B01029",  # country code must be letters
        "INE467B0102X",  # check digit must be a digit
        "INE467B-1029",
        "",
    ],
)
def test_invalid_isins_are_refused(bad):
    with pytest.raises(ValueError, match="ISIN"):
        CompanyRef(bad, scheme="isin")


def test_an_isin_ref_has_no_cik():
    ref = CompanyRef("INE467B01029", scheme="isin")
    with pytest.raises(AttributeError):
        _ = ref.cik


def test_unknown_scheme_is_refused():
    with pytest.raises(ValueError, match="scheme"):
        CompanyRef("1", scheme="lei")  # pyright: ignore[reportArgumentType]
