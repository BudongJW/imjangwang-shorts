"""기사 선정: 부동산 기사 판별, 소재 점수, 거르는 기사 종류."""

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from src.collector import news


class Art:
    def __init__(self, title="", summary=""):
        self.title, self.summary = title, summary


@pytest.mark.parametrize("title,want", [
    ("서울 아파트 전세 매물 1년 새 14.3% 줄었다", True),
    ("집 안 사는 게 더 이상하죠", True),                              # 홀로 선 '집'
    ("[특징주] 포스코퓨처엠, 대규모 수주에 급등했다 하락 마감(종합)", False),  # 09-24
    ("[특징주] 현대건설, 재건축 수주에 급등", False),                  # 부동산 낱말이 있어도 증시 기사
    ("반도체 수출 급등, 편집 방향 집중", False),                      # 집중·편집의 '집'
])
def test_is_real_estate(title, want):
    assert news.is_real_estate(title) is want


def test_unit_trade_briefs_and_official_remarks_rank_below_real_news():
    story = news.topic_score("강남 주춤한 사이 외곽 급등…하위 20% 아파트 11.87% 올라")
    brief = news.topic_score("[MAI부동산] 마포구 성사1차 풍림아파트 59.85㎡ 8억 3,000만 원 거래")
    remark = news.topic_score("LH 사장 \"집값 상승은 공급부족 탓\" 국감 발언")
    assert story > brief and story > remark


def test_rule_change_articles_get_a_bonus():
    title = "청년 전세대출 보증 만 39세까지 확대"
    assert news.is_rule_change(title)
    assert not news.is_rule_change("서울 아파트값 86주 연속 상승")
    assert news.topic_score(title) >= news.relatability_score(title) + news.RULE_CHANGE_BONUS


def _rfc822(days_ago):
    return format_datetime(datetime.now(timezone.utc) - timedelta(days=days_ago))


def test_recency_score_prefers_fresh_news():
    scores = [news.recency_score(_rfc822(d)) for d in (0.5, 5, 20, 60, 200)]
    assert scores == sorted(scores, reverse=True) and scores[0] > 0 > scores[-1]
    assert news.recency_score("") == -2 and news.recency_score("날짜 아님") == -2


def test_age_days_reads_rss_and_iso_dates():
    assert news._age_days(_rfc822(2)) == pytest.approx(2, abs=0.01)
    iso = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    assert news._age_days(iso) == pytest.approx(3, abs=0.01)
    assert news._age_days("") is None and news._age_days("어제") is None


def test_opinion_autogen_event_and_promo_articles_are_skipped():
    assert news._is_opinion(Art("[기고] 전세 시장의 미래"))
    assert news._is_opinion(Art("전세 대책 평가", "다음은 박합수 교수의 글이다. 전세 시장은"))
    assert news._is_autogen(Art("[MAI부동산] 신현대9차 75억 거래"))
    assert news._is_event_notice(Art("불안한 전월세…서울시 해법 모색",
                                     "서울시는 7일 서울주거포럼이 개최된다고 밝혔다."))
    assert not news._is_event_notice(Art("서울주거포럼", "서울시는 7일 서울주거포럼을 개최했다."))
    assert news._is_promo(Art("두산건설, 부산 북구서 '두산위브 트리니뷰 구명역' 공급"))
    assert news._is_promo(Art("대학 몰린 곳, 집값도 올랐다",
                              "천안 아이파크 시티가 분양 중이다. 분양 관계자는 수요가 풍부하다고 했다."))
    plain = Art("서울 아파트 전세 매물 1년 새 14.3% 줄었다", "한국부동산원에 따르면 매물이 줄었다.")
    assert not any(f(plain) for f in (news._is_opinion, news._is_autogen,
                                      news._is_event_notice, news._is_promo))


def test_blocked_domains():
    assert news._blocked("https://blog.naver.com/x/1")
    assert not news._blocked("https://www.mk.co.kr/article/12201950")


def test_newsis_body_skips_photo_caption_box():
    # 11-22 초안: 뉴시스 '#textBody'가 사진 설명 칸이라 그것만 본문으로 잡혔다.
    from bs4 import BeautifulSoup
    from src.collector.news import _extract_body
    caption = "[서울=뉴시스] 사진 기자 = " + "사진 설명 문장이다. " * 30
    body = "[서울=뉴시스]기자 = " + "기사 본문 문장이다. " * 40
    html = (f'<div class="viewer"><article><div class="thumCont"><div id="textBody">{caption}</div></div>'
            f'{body}</article></div>')
    text = _extract_body(BeautifulSoup(html, "lxml"))
    assert "기사 본문" in text and "사진 설명" not in text


def test_same_subject_with_compound_words_is_caught():
    # 11-26 초안: 11-23 영상과 같은 소재인데 '청약신청'·'소형평수'가 붙여 쓰여 못 걸렀다.
    from datetime import datetime
    from src.collector.history import is_recent_same_story
    hist = [{"title": "“더 작은집 없나요?”…분양가 치솟자 서울 청약신청 80% ‘소형평수’",
             "video_id": "x", "date": datetime.now().isoformat()}]
    assert is_recent_same_story("\"작아도 서울 새 아파트\"…청약 신청 80% 쏠린 '소형의 반전'", hist)
    # 같은 붙임말 하나('공공임대')만 겹치면 같은 소재로 보지 않는다.
    hist2 = [{"title": "분담금 폭탄 우려에 들끓더니…광명 재건축 공공임대 1%로 대폭 축소",
              "video_id": "y", "date": datetime.now().isoformat()}]
    assert not is_recent_same_story("\"공공임대 체질개선은 긍정적 … 당장 전월세난 잡기엔 한계\"", hist2)


def test_same_numbers_across_outlets_is_caught_but_policy_constants_are_not():
    # 11-29 초안: 이틀 전 영상과 같은 재경부 종부세 자료를 다른 매체가 다른 제목으로 썼다.
    from datetime import datetime
    from src.collector.history import article_nums, is_recent_same_numbers
    old = "1세대 1주택자 고지 인원은 23만1000명으로, 작년보다 8만명(53.0%) 증가했다. 총 고지세액은 3660억원으로 1981억원(118.0%) 급증했다."
    new = "1세대 1주택자는 23만1천명으로 53.0%(8만명) 늘었다. 고지세액 총액은 118.0%(1천981억원) 급증한 3천660억원이다."
    hist = [{"title": "종부세 대상·세액 4년 만에 최대", "video_id": "x",
             "date": datetime.now().isoformat(), "nums": sorted(article_nums(old))}]
    assert is_recent_same_numbers(new, hist)
    # 대출 한도·LTV 같은 정책 기준값만 겹치면 다른 기사다.
    a = "15억원 초과 주택은 4억원, 25억원 초과는 2억원까지 대출되고 LTV는 40%다. 청약통장 해지는 11.9% 늘었다."
    b = "15억원 초과 4억원, 25억원 초과 2억원으로 대출이 묶였고 LTV 40%가 적용된다."
    hist2 = [{"title": "청약 무용론", "video_id": "y", "date": datetime.now().isoformat(),
              "nums": sorted(article_nums(a))}]
    assert not is_recent_same_numbers(b, hist2)


def test_meta_description_not_prepended_when_in_body():
    # 12-03: 뉴시스 메타 설명이 '… 이..'에서 잘려 따옴표 하나가 남은 채 본문 앞에 붙었다.
    from src.collector.news import _desc_in_body
    body = ('[서울=뉴시스]이종성 기자 = 대한주택임대인협회가 정부의 공공매입임대 확대 방안이 세입자의 '
            '주거비 부담을 키울 수 있다며 실효성을 비판했다. 협회는 2일 "공공이 매입하여 시세의 95% '
            '수준으로 임대하겠다지만 등록임대주택은 이미 시세의 절반 수준"이라며 이같이 밝혔다.')
    desc = '[서울=뉴시스]이종성 기자 = 대한주택임대인협회가 정부의 공공매입임대 확대 방안이 세입자의 주거비 부담을 키울 수 있다며 실효성을 비판했다. 협회는 2일 "공공이 매입하여 이..'
    assert _desc_in_body(desc, body)
    assert not _desc_in_body("서울 아파트값이 3주 연속 올랐다는 집계가 나왔다.", body)


def test_loan_photo_dropped_when_article_has_no_loan():
    # 12-03: 대출 얘기 없는 기사에 "MORTGAGE" 집 모형 사진이 '양도세' 카드 밑에 떴다.
    from src.collector import images as im
    meta = {"alt": "'주택담보대출' 텍스트가 포함된 현대 주택 개념", "url": "x"}
    old = im.ARTICLE_TEXT
    try:
        im.ARTICLE_TEXT = "등록임대아파트의 양도소득세 중과배제 특례를 폐지한다"
        assert im._offtopic(meta)
        im.ARTICLE_TEXT = "주택담보대출 금리가 올랐다"
        assert not im._offtopic(meta)
    finally:
        im.ARTICLE_TEXT = old


def test_column_with_trailing_expert_byline_is_opinion():
    # 12-07: '박합수의 부동산 끝판' 연재 칼럼이 본문 끝 필자 표시만 있어 뉴스로 골라졌다.
    from types import SimpleNamespace
    from src.collector.news import _is_opinion
    col = SimpleNamespace(title="강남·용산 '로또청약' 큰 장 … 자금조달 전략부터 짜라",
                          summary="청약 전략을 세울 때는 다음을 챙겨야 한다. … [박합수 건국대 부동산대학원 겸임교수]")
    news = SimpleNamespace(title="서울 아파트값 하락", summary="서울 아파트값이 내렸다. [박재영 기자 / 김중황 기자]")
    assert _is_opinion(col)
    assert not _is_opinion(news)


def test_listing_ad_title_is_promo():
    # 12-09: 매경부동산 추천매물 목록 기사를 뉴스로 골랐다.
    from types import SimpleNamespace
    from src.collector.news import _is_promo
    assert _is_promo(SimpleNamespace(title="[12/9, 매경부동산 추천매물] 송파구 대단지 투자용 재건축 상가 12억 등",
                                     summary=""))
    assert not _is_promo(SimpleNamespace(title="서울 매매 매물 연초보다 40% 이상 늘어", summary=""))


def test_seoul_landmark_dropped_for_regional_article():
    # 12-13: 제주 미분양 기사에 남산타워 사진이 떴다.
    from src.collector import images as im
    meta = {"alt": "서울의 도심 풍경, 남산타워, 분주한 교통 및 높은 마천루", "url": "x"}
    plain = {"alt": "서울의 현대적인 건물과 녹지", "url": "y"}
    old = im.ARTICLE_TEXT
    try:
        im.ARTICLE_TEXT = "제주에서 미분양된 대형 아파트 단지들이 통째로 공매에 넘겨지고 있다"
        assert im._offtopic(meta)
        assert not im._offtopic(plain)
        im.ARTICLE_TEXT = "서울 아파트값이 올랐다"
        assert not im._offtopic(meta)
    finally:
        im.ARTICLE_TEXT = old


def test_column_that_says_so_in_lead_is_opinion():
    # 12-14: 한경 로앤비즈 'Law Street' 칼럼이 뉴스로 골라졌다.
    from types import SimpleNamespace
    from src.collector.news import _is_opinion
    col = SimpleNamespace(title="정부 말만 믿고 임대주택 했는데…양도세 폭탄이라고요? [김용우의 각개전투]",
                          summary="한경 로앤비즈의 'Law Street' 칼럼은 기업과 개인에게 실용적인 법률 지식을 제공합니다.")
    assert _is_opinion(col)


def test_foreign_banknote_photo_dropped():
    # 12-16: 유로 지폐가 꽂힌 집 모형 사진이 첫 화면에 떴다.
    from src.collector import images as im
    assert im._offtopic({"alt": "롤된 유로 지폐와 쌓인 동전으로 가득 찬 도자기 집", "url": "x"})
    assert not im._offtopic({"alt": "금과 은 동전 더미", "url": "x"})


def test_car_keys_and_messy_alleys_are_offtopic():
    # 12-17 지정 영상: 열쇠 검색어로 차 키가, 재건축 검색어로 고물 쌓인 골목이 떴다.
    from src.collector import images as im
    for alt in ("자동차 키를 교환하는 손의 클로즈업, 비즈니스 거래를 상징",
                "close up of hand holding car key with remote",
                "한국 서울에 위치한 좁고 어지러운 골목으로, 혼란스러운 분위기"):
        assert im._offtopic({"alt": alt, "url": ""})
    for alt in ("보안 키를 쥔 손을 자세히 클로즈업한 사진", "서울의 고층 아파트 단지 항공 사진",
                "자동차가 지나가는 서울 도로와 아파트"):
        assert not im._offtopic({"alt": alt, "url": ""})


def test_regional_article_mentioning_relocation_still_filters_other_regions(monkeypatch):
    # 12-25 지정 영상(세종 입주 0): '공공기관 지방이전' 두 번과 '수도권' 한 번 때문에 지역 거르기와
    # 서울 명소 거르기가 꺼져 부산 사진 세 컷, 63빌딩 사진이 떴다.
    from src.collector import images as im
    art = ("세종 내년 입주 예정 물량 0, 공공기관 이전에 전세난 우려. 정부의 2차 공공기관 지방이전 계획 "
           "발표가 임박하면서 세종에서 전세난이 재연될 수 있다. 수도권 소재 중앙행정기관을 세종으로 "
           "이전한다. 23일 2차 공공기관 지방이전안까지 발표되면 세종의 주거 수요도 드러난다. 세종 전셋값.")
    monkeypatch.setattr(im, "ARTICLE_TEXT", art)
    assert im._offtopic({"alt": "벚꽃이 만개한 봄날 부산의 고층 건물들.", "url": ""})
    assert im._offtopic({"alt": "63빌딩과 한강이 있는 서울의 평화로운 스카이라인.", "url": ""})
    assert not im._offtopic({"alt": "세종시의 아파트 단지와 호수공원", "url": ""})
    # 전국을 고루 다루는 기사는 예전처럼 둔다.
    monkeypatch.setattr(im, "ARTICLE_TEXT", "지방 집값 하락, 전국 미분양, 비수도권 청약 미달, 지방 대출")
    assert not im._offtopic({"alt": "부산의 마천루 항공 사진", "url": ""})


def test_region_named_once_in_a_capital_area_article_is_still_filtered(monkeypatch):
    # 12-26 지정 영상: 수도권 기사에 '부산·대구 … 5대 광역시'가 한 번 나와 부산 사진이 세 컷 떴다.
    from src.collector import images as im
    art = ("금리 0.25%포인트 올리면 수도권 집값 0.6% 하락. 수도권이 가장 민감했다. 서울과 경기·인천 등 "
           "수도권 주택가격은 6개월 뒤 하락폭이 가장 컸다. 부산·대구·광주 등 5대 광역시는 0.4%였다. "
           "수도권 아파트 실거래가. 수도권 집값 안정.")
    monkeypatch.setattr(im, "ARTICLE_TEXT", art)
    assert im._offtopic({"alt": "벚꽃이 만개한 봄날 부산의 고층 건물들.", "url": ""})
    # 그 지역을 다루는 기사면 둔다.
    monkeypatch.setattr(im, "ARTICLE_TEXT", "부산 집값 반등. 부산 해운대 신고가. 부산 수영구 거래 증가. 서울은 보합.")
    assert not im._offtopic({"alt": "부산의 마천루 항공 사진", "url": ""})


def test_foreign_and_antique_coins_are_offtopic():
    # 12-29 지정 영상: "다양한 국제 동전", "복고풍 동전으로 가득 찬 앤티크 저울"이 떴다.
    from src.collector import images as im
    for alt in ("다양한 화폐와 디자인을 보여주는 다양한 국제 동전의 클로즈업",
                "복고풍 동전으로 가득 찬 앤티크 저울의 모습"):
        assert im._offtopic({"alt": alt, "url": ""})
    assert not im._offtopic({"alt": "금융 주제에 적합한 노란색 줄무늬 종이에 쌓인 동전", "url": ""})


def test_us_tax_documents_and_english_tax_letters_are_offtopic():
    # 12-30 예약 초안: 미국 소득세 신고서와 영어 'TAXES' 글자 사진이 떴다.
    from src.collector import images as im
    for alt in ("세금 문서와 함께 나무 표면에 흩어져 있는 동전, 재정",
                "흰색 배경에 세금과 재정을 나타내는 흩어져 있는 동전의 배열"):
        assert im._offtopic({"alt": alt, "url": ""})
