"""비교 카드 이름표(대본의 'A에서 B로' 앞 시점 이름)."""

from src.editor.compare_card import find_pairs


def _labels(script):
    return [(p.label1, p.v1, p.label2, p.v2) for p in find_pairs(script)]


def test_year_start_label():
    # 12-22 지정 영상: "연초 1716건에서 561건으로"의 이름표가 '초'로 떴다.
    assert _labels("광명시는 전세 매물이 연초 1716건에서 561건으로 67.3% 줄었습니다.") == [
        ("연초", "1716건", "후", "561건")]


def test_dates_and_relative_months_still_read():
    assert _labels("1월 1일 5만 4천503건이던 매물은 9월 말 3만 4천584건으로 줄었습니다.")[0][0::2] == (
        "1월 1일", "9월 말")
    assert _labels("올해 초 3억에서 지난달 5억으로 올랐습니다.")[0][0::2] == ("올해 초", "지난달")
