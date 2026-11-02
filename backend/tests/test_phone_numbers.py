import pytest

from app.phone.numbers import OldNumber, PhoneError, mask, normalize, parse_for_comparison
from app.phone.store import PhoneConfig, PhoneStore, public_view


@pytest.mark.parametrize(
    "raw",
    ["0176 12345678", "+49176 12345678", "0049176 12345678", "+49 176 12345678", "0176/123 456-78", " (0176) 12345678 "],
)
def test_german_formats_normalise_to_the_same_e164(raw):
    assert normalize(raw) == "+4917612345678"


def test_other_country_and_region_selection():
    assert normalize("+44 7911 123456") == "+447911123456"
    assert normalize("07911 123456", "GB") == "+447911123456"


@pytest.mark.parametrize("raw", ["", "abc", "123", "0176", "+49 176", "99999999999999999", "0176 1234 5678 9999 9999 9999 9999 9999 9999", "+999 12345678"])
def test_invalid_numbers_are_rejected_without_echoing_input(raw):
    with pytest.raises(PhoneError) as e:
        normalize(raw)
    assert e.value.code == "invalid_number" and raw.strip() not in str(e.value) or raw.strip() == ""


def test_unsupported_region_rejected():
    with pytest.raises(PhoneError):
        normalize("0176 12345678", "ZZ")


def test_mask_reveals_only_country_code_and_last_two_digits():
    m = mask("+4917612345678")
    assert m.startswith("+49 ") and m.endswith("78") and "176" not in m and "1234" not in m


def test_old_number_representations():
    old = OldNumber("+4917612345678")
    assert old.digits == "4917612345678" and old.nsn == "17612345678" and old.national == "017612345678"
    assert set(old.representations) == {"4917612345678", "004917612345678", "017612345678", "17612345678"}
    assert old.region == "DE" and old.country_code == 49


def test_parse_for_comparison_requires_a_valid_number():
    assert parse_for_comparison("0176 12345678") == "+4917612345678"
    assert parse_for_comparison("123456") is None
    assert parse_for_comparison("garbage") is None


def test_store_roundtrip_is_encrypted_and_public_view_is_masked(tmp_path):
    store = PhoneStore(tmp_path / "phone.bin")
    assert not store.load().old_e164
    store.save(PhoneConfig("+4917612345678", "+4915112345699", "DE"))
    assert store.load().old_e164 == "+4917612345678"
    raw = (tmp_path / "phone.bin").read_bytes()
    from app.gmail.tokens import default_protector

    if default_protector().name == "windows-dpapi":
        assert b"17612345678" not in raw
    view = public_view(store.load())
    assert view["configured"] and "17612345678" not in str(view) and view["old_masked"].endswith("78")
    assert store.delete() and not store.load().old_e164


def test_corrupt_store_means_not_configured(tmp_path):
    p = tmp_path / "phone.bin"
    p.write_bytes(b"\x00garbage")
    assert PhoneStore(p).load().old_e164 is None
