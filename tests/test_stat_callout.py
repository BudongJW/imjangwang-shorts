"""숫자 카드에 띄울 수치 고르기(src/editor/stat_callout.pick_stat)."""

from src.editor.stat_callout import pick_stat


def test_per_area_basis_is_not_a_stat():
    # 11-21 지정 영상: "3.3㎡당 평균 분양가"의 3.3㎡가 숫자 카드로 떴다.
    assert pick_stat("경북의 3.3㎡당 평균") is None
    assert pick_stat("경북의 3.3제곱미터당 평균 분양가는 1642만원")[0] == "1642만"


def test_area_without_dang_still_counts_as_weak_stat():
    assert pick_stat("30평 아파트") is not None


def test_range_with_unit_on_head_is_shown_whole():
    # 11-22 지정 영상: "10억~15억원대 주택"에서 "10억"만 숫자 카드로 떴다.
    assert pick_stat("그래서 10억~15억원대 주택은")[0] == "10억~15억원"
    assert pick_stat("9~15%")[0] == "9~15%"


def test_competition_ratio_beats_area_and_scope_count_is_skipped():
    # 11-23 지정 영상: "45㎡는 65.5대"에서 45㎡가, "서울 7개 단지"에서 7개가 카드로 떴다.
    assert pick_stat("45㎡는 65.5대")[0] == "65.5대 1"
    assert pick_stat("평균 경쟁률 12대 1을")[0] == "12대 1"
    assert pick_stat("올해 하반기 서울 7개 단지를") is None
    assert pick_stat("올해 하반기 서울 7개") is None
    assert pick_stat("30대가 가장 많이") is None or pick_stat("30대가 가장 많이")[0] != "30대 1"


def test_label_drops_cut_comparison_head():
    # 11-25 지정 영상: 이름표가 "전과 비교하면 월세는"으로 떴다.
    from src.editor.stat_callout import stat_context
    assert stat_context("전과 비교하면 월세는 3.53% 상승했고", "3.53%")[0] == "월세는"


def test_keyword_keeps_suspect_word():
    # 11-29: "갭투기형 전세사기 의심"이 카드에 "전세사기"로만 떴다.
    from src.editor.stat_callout import pick_keyword
    assert pick_keyword("갭투기형 전세사기 의심") == "전세사기 의심"
    assert pick_keyword("전세사기 피해가 늘었다") == "전세사기"


def test_card_keeps_yeo():
    # 12-01: 자막 "1만 5천여 명"이 카드에 "1만 5천"으로 떴다.
    from src.editor.stat_callout import approx_tail, with_tail
    p = "사흘간 1만 5천여 명이 다녀갔습니다"
    assert with_tail("1만 5천", approx_tail(p, "1만 5천")) == "1만 5천여"
    assert approx_tail("총 2316가구입니다", "2316가구") == ""


def test_listed_ranks_are_not_split():
    # 12-20 지정 영상: "1, 2위였던 노원구와 도봉구도"에서 "2위"만 숫자 카드로 떴다.
    from src.editor.stat_callout import pick_stat
    assert pick_stat("지난주 상승률 1, 2위였던 노원구와 도봉구도") is None
    assert pick_stat("상승률 1·2위를 기록했던") is None
    assert pick_stat("상승률 2위를 기록했던")[0] == "2위"


def test_rank_split_across_subtitle_lines():
    from src.editor.stat_callout import rank_continues_list
    assert rank_continues_list("지난주 상승률 1, ", "2위였던 노원구와 도봉구도")
    assert rank_continues_list("상승률 1·", "2위를 기록했던")
    assert not rank_continues_list("지난주 상승률 ", "2위였던 노원구")
    assert not rank_continues_list("1, ", "도봉구도 2위였다")


def test_keyword_for_something_that_did_not_happen_is_skipped():
    # 12-21 지정 영상: "규제 완화 신호가 돼 … 우려" 자막 위에 "규제 완화" 카드가 떴다.
    from src.editor.stat_callout import pick_keyword
    assert pick_keyword("목표치를 높이는 것만으로도 규제 완화 신호가 돼") is None
    assert pick_keyword("금융당국은 규제 완화에 신중한 입장") is None
    assert pick_keyword("정부가 규제 완화를 발표했다") == "규제 완화"


def test_unreal_after_across_lines():
    from src.editor.stat_callout import unreal_after
    t = "목표치를 높이는 것만으로도 규제 완화 신호가 돼"
    assert unreal_after(t, t.find("규제 완화") + len("규제 완화"))
    t2 = "정부가 규제 완화를 발표했다"
    assert not unreal_after(t2, t2.find("규제 완화") + len("규제 완화"))


def test_no_label_for_respectively_lists():
    # 12-27 초안: 1.86%(군포) 카드 이름표가 "용인 기흥구는 각각"으로 떴다.
    from src.editor.stat_callout import stat_context
    sent = "반면 군포시와 용인 기흥구는 각각 1.86퍼센트와 1.73퍼센트 상승했습니다"
    assert stat_context(sent, "1.86%")[0] == ""
    assert stat_context(sent, "1.73%")[0] == ""
    assert stat_context("서울 아파트값은 전주보다 0.10% 내렸습니다", "0.10%")[0] != ""


def test_source_tag_does_not_swallow_the_opening_question():
    # 01-02 지정 영상: 출처 이름표가 "올해 서울 전세 구하기 더 힘들어질까? 직방"으로 떴다.
    from src.editor.lower_third import find_tags
    tags = find_tags("올해 서울 전세 구하기 더 힘들어질까? 직방에 따르면 올해 서울 입주 물량은 31.5% 줄어듭니다.")
    assert [t.text for t in tags if t.kind == "source"] == ["직방"]
