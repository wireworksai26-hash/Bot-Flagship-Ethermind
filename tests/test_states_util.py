import pytest

from app.errors import InvalidTransition
from app.states import OrderStatus, ensure_transition
from app.util import clean_text, format_idr, format_money, is_strict_int, new_public_id


@pytest.mark.parametrize(
    "old,new",
    [
        ("pending", "paid"), ("pending", "expired"), ("paid", "fulfilled"), ("expired", "paid"),
        ("needs_review", "refunded"), ("fulfilled", "refunded"),
    ],
)
def test_valid_transitions(old, new):
    assert ensure_transition(old, new) == OrderStatus(new)


@pytest.mark.parametrize(
    "old,new",
    [("fulfilled", "pending"), ("refunded", "paid"), ("pending", "fulfilled"), ("cancelled", "paid"), ("expired", "fulfilled")],
)
def test_invalid_transitions(old, new):
    with pytest.raises(InvalidTransition):
        ensure_transition(old, new)


def test_unknown_status_raises_value_error():
    with pytest.raises(ValueError):
        ensure_transition("pending", "weird")


def test_money_formatting():
    assert format_idr(1_500_000) == "Rp1.500.000"
    assert format_idr(0) == "Rp0"
    assert format_money(1200, "XTR") == "1.200 Stars"


def test_strict_int_rejects_bool_and_float():
    assert is_strict_int(3)
    assert not is_strict_int(True)
    assert not is_strict_int(3.0)
    assert not is_strict_int("3")


def test_clean_text_strips_control_and_zero_width():
    assert clean_text("a​b\x00c  d\n e") == "abc d e"
    assert clean_text("baris1\r\n\r\n\r\n\r\nbaris2", multiline=True) == "baris1\n\nbaris2"


def test_public_id_format_and_uniqueness():
    ids = {new_public_id("ETH") for _ in range(500)}
    assert len(ids) == 500
    assert all(i.startswith("ETH-") and len(i) == 12 for i in ids)
    assert not any(ch in i[4:] for i in ids for ch in "01OIL")
