from tests.conftest import ohlc
from tia.analytics.patterns import confirmation, detect_patterns

DOWN = [(110 - i, 110.5 - i, 108.5 - i, 109 - i) for i in range(8)]  # steady decline, small bodies
UP = [(100 + i, 101.5 + i, 99.5 + i, 101 + i) for i in range(8)]


def names_at(df, pos):
    return set(df[df.pos == pos].pattern_name)


def test_bullish_engulfing_after_decline():
    rows = DOWN + [(102, 102.2, 100.5, 101), (100.8, 103.5, 100.6, 103.2)]
    d = detect_patterns(ohlc(rows))
    assert "Bullish Engulfing" in names_at(d, len(rows) - 1)


def test_bearish_engulfing_after_rise():
    rows = UP + [(108, 109.5, 107.8, 109.2), (109.4, 109.6, 107.0, 107.5)]
    assert "Bearish Engulfing" in names_at(detect_patterns(ohlc(rows)), len(rows) - 1)


def test_hammer_needs_prior_downtrend():
    hammer = (100.8, 101.4, 97.0, 101.3)  # body 0.5, long lower wick, tiny upper wick
    after_down = detect_patterns(ohlc(DOWN + [hammer]))
    assert "Hammer" in names_at(after_down, len(DOWN))
    after_up = detect_patterns(ohlc(UP + [(108.0, 108.6, 104.0, 108.5)]))
    assert "Hammer" not in names_at(after_up, len(UP))
    assert "Hanging Man" in names_at(after_up, len(UP))


def test_doji():
    rows = UP + [(108.0, 109.0, 107.0, 108.02)]
    d = detect_patterns(ohlc(rows))
    assert "Doji" in names_at(d, len(UP))
    assert (d[d.pattern_name == "Doji"].direction == "NEUTRAL").all()


def test_morning_star():
    rows = DOWN + [(103, 103.2, 98.8, 99), (98.7, 99.1, 98.2, 98.8), (99.0, 102.5, 98.9, 102.3)]
    assert "Morning Star" in names_at(detect_patterns(ohlc(rows)), len(rows) - 1)


def test_strength_in_range_and_no_lookahead():
    rows = DOWN + [(102, 102.2, 100.5, 101), (100.8, 103.5, 100.6, 103.2)]
    full = detect_patterns(ohlc(rows + [(103, 104, 102, 103.5)] * 5))
    part = detect_patterns(ohlc(rows))
    assert full.strength_score.between(0, 100).all()
    a = full[full.pos < len(rows)].sort_values(["pos", "pattern_name"]).reset_index(drop=True)
    b = part.sort_values(["pos", "pattern_name"]).reset_index(drop=True)
    assert a.equals(b)


def test_confirmation_rules():
    assert confirmation("BULLISH", 105, 100, 105.5) is True
    assert confirmation("BULLISH", 105, 100, 104) is False
    assert confirmation("BEARISH", 105, 100, 99) is True
    assert confirmation("NEUTRAL", 105, 100, 99) is None
