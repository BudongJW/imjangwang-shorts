"""generate()의 재요청 흐름. Gemini 응답을 차례로 꽂아 넣어 본다."""

import json
from types import SimpleNamespace

import src.experiments as ex
import src.script_gen.generator as g

EUNMA = (  # 12-17 매일경제, 은마 이주기간 (본문 일부)
    "서울 강남 재건축 대장주인 대치동 은마아파트(사진)가 내년 5월부터 10개월에 걸쳐 이주에 나선다. "
    "강남구는 대규모 재건축 이주 수요가 한꺼번에 몰려 전월세 시장이 불안해지는 것을 막기 위해 통상 "
    "4~5개월인 이주 기간을 두 배가량으로 늘리기로 했다. 16일 강남구에 따르면 은마는 내년 5월부터 "
    "2028년 2월까지 이주를 진행한다. 강남구는 조합과 협의를 거쳐 주민들이 임대차계약 만료 시점과 "
    "자녀의 학사 일정 등에 맞춰 이주할 수 있도록 10개월의 기간을 확보했다. 조합은 지난 10일 "
    "관리처분계획 공람에 들어갔다. 내년 1월 관리처분계획인가를 신청하고 3월 말에 인가를 받는 게 "
    "목표다. 기존 4424가구가 최고 49층, 5850가구 규모의 대단지로 탈바꿈한다. 지난 10월 "
    "관리처분계획인가를 받은 개포주공6·7단지는 내년 1월 말 이주를 시작해 5월에 마무리할 예정이다. "
    "은마를 포함한 이주 물량은 6384가구에 달한다.")

PAIR_BAD = "기존 4424가구가 10개월에 걸쳐 집을 비웁니다."


def _plan(script):
    return json.dumps({"script": script, "youtube_title": "은마 이주 왜 10개월이나 걸릴까?",
                       "headline": ["은마 이주", "10개월"], "hashtags": ["#은마"]},
                      ensure_ascii=False)


def test_retry_with_one_bad_sentence_beats_a_short_cut(monkeypatch):
    first = ("은마 이주 왜 10개월이나 걸릴까? " + PAIR_BAD
             + " 개포주공6·7단지 1960가구도 5개월 동안 이주합니다.")
    good = ("은마 이주 왜 10개월이나 걸릴까? 은마아파트는 내년 5월부터 10개월에 걸쳐 이주에 나섭니다. "
            "강남구는 통상 4~5개월인 이주 기간을 두 배가량으로 늘리기로 했습니다. "
            "임대차계약 만료 시점과 자녀의 학사 일정에 맞춰 이주할 수 있도록 하려는 겁니다. "
            "조합은 내년 1월 관리처분계획인가를 신청하고 3월 말 인가를 받는 게 목표입니다. "
            "개포주공6·7단지는 내년 1월 말 이주를 시작해 5월에 마무리할 예정입니다. "
            "은마를 포함한 이주 물량은 6384가구에 달합니다. " + PAIR_BAD)
    replies = iter([_plan(first), _plan(first), _plan(first), _plan(good)])
    monkeypatch.setattr(g, "_gemini", lambda prompt: next(replies))
    monkeypatch.setattr(ex, "arm", lambda key, *a, **k: "on" if key == "title_q" else "off")
    art = SimpleNamespace(title="전월세난 우려에 은마 이주기간 두배로", source="매일경제",
                          summary=EUNMA, published="Wed, 16 Dec 2026 17:12:43 +09:00")
    plan = g.generate(art)
    script = plan.caption_script
    assert "4424가구" not in script
    assert "6384가구" in script
    assert script.startswith("은마 이주 왜 10개월이나 걸릴까?")


def test_drop_keeps_question_marks():
    s = "은마 이주 왜 길어질까요? 기존 4424가구가 10개월에 걸쳐 이주합니다. 조합은 3월 말 인가가 목표입니다!"
    assert g._drop_sentences_with(s, ["4424가구"]) == "은마 이주 왜 길어질까요? 조합은 3월 말 인가가 목표입니다!"


def test_question_form_gets_question_mark():
    s = "전셋집 보증금, 돌려받을 수 있을지 걱정이신가요. HUG가 1호 계약을 맺었습니다. 여러분은 어떨까. 이유, 아시나요."
    assert g._question_marks(s) == ("전셋집 보증금, 돌려받을 수 있을지 걱정이신가요? HUG가 1호 계약을 맺었습니다. "
                                    "여러분은 어떨까? 이유, 아시나요?")
    assert g._question_marks("가격은 3억까지 오릅니다. 9억 이하까지.") == "가격은 3억까지 오릅니다. 9억 이하까지."


def test_fact_retry_that_drops_the_title_question_is_not_used(monkeypatch):
    # 12-21 초안: 질문형 팔인데 사실 대조 재요청본이 평서문으로 시작했고, 그걸 그대로 썼다.
    good_q = "은마 이주 왜 10개월이나 걸릴까?"
    first = (good_q + " 은마아파트는 내년 5월부터 10개월에 걸쳐 이주에 나섭니다. "
             "강남구는 통상 4~5개월인 이주 기간을 두 배가량으로 늘리기로 했습니다. " + PAIR_BAD)
    statement = ("은마아파트는 내년 5월부터 10개월에 걸쳐 이주에 나섭니다. "
                 "강남구는 통상 4~5개월인 이주 기간을 두 배가량으로 늘리기로 했습니다. "
                 "은마를 포함한 이주 물량은 6384가구에 달합니다.")
    replies = iter([_plan(first), _plan(first), _plan(statement), _plan(statement)])
    monkeypatch.setattr(g, "_gemini", lambda prompt: next(replies, None))
    monkeypatch.setattr(ex, "arm", lambda key, *a, **k: "on" if key == "title_q" else "off")
    art = SimpleNamespace(title="전월세난 우려에 은마 이주기간 두배로", source="매일경제",
                          summary=EUNMA, published="Wed, 16 Dec 2026 17:12:43 +09:00")
    script = g.generate(art).caption_script
    assert script.startswith(good_q)
    assert "4424가구" not in script


def test_question_title_is_prepended_when_script_starts_with_a_statement(monkeypatch):
    # 12-22 초안: 제목은 질문인데 대본 첫 문장이 평서문이었고 모양 재요청도 실패했다.
    statement = ("은마아파트는 내년 5월부터 10개월에 걸쳐 이주에 나섭니다. "
                 "강남구는 통상 4~5개월인 이주 기간을 두 배가량으로 늘리기로 했습니다. "
                 "은마를 포함한 이주 물량은 6384가구에 달합니다.")
    monkeypatch.setattr(g, "_gemini", lambda prompt: _plan(statement))
    monkeypatch.setattr(ex, "arm", lambda key, *a, **k: "on" if key == "title_q" else "off")
    art = SimpleNamespace(title="전월세난 우려에 은마 이주기간 두배로", source="매일경제",
                          summary=EUNMA, published="Wed, 16 Dec 2026 17:12:43 +09:00")
    plan = g.generate(art)
    assert plan.caption_script.startswith("은마 이주 왜 10개월이나 걸릴까? 은마아파트는")
    assert plan.youtube_title == "은마 이주 왜 10개월이나 걸릴까?"


def test_long_headline_is_cut_at_the_ellipsis():
    # 12-24 초안: 낱말 경계에서 잘라 "…고금리에 꺾였다 전세난에"로 끝났다.
    t = g._headline_title("주산연, 내년 서울 집값 '상저하고' 전망…고금리에 꺾였다 전세난에 반등")
    assert t == "주산연, 내년 서울 집값 '상저하고' 전망"
    assert g._headline_title("서울 토허 신청 월간 최저…가격 0.18% 하락") == "서울 토허 신청 월간 최저…가격 0.18% 하락"


def test_question_shaped_title_gets_a_mark_and_leads_the_script(monkeypatch):
    # 12-25 초안: 제목 "… 세종시 전세 어쩌나"에 물음표가 없어 질문형 팔 처리가 안 됐다.
    statement = ("은마아파트는 내년 5월부터 10개월에 걸쳐 이주에 나섭니다. "
                 "강남구는 통상 4~5개월인 이주 기간을 두 배가량으로 늘리기로 했습니다. "
                 "은마를 포함한 이주 물량은 6384가구에 달합니다.")
    reply = json.dumps({"script": statement, "youtube_title": "은마 이주 10개월, 전세는 어쩌나",
                        "headline": ["은마 이주", "10개월"], "hashtags": ["#은마"]}, ensure_ascii=False)
    monkeypatch.setattr(g, "_gemini", lambda prompt: reply)
    monkeypatch.setattr(ex, "arm", lambda key, *a, **k: "on" if key == "title_q" else "off")
    art = SimpleNamespace(title="전월세난 우려에 은마 이주기간 두배로", source="매일경제",
                          summary=EUNMA, published="Wed, 16 Dec 2026 17:12:43 +09:00")
    plan = g.generate(art)
    assert plan.youtube_title == "은마 이주 10개월, 전세는 어쩌나?"
    assert plan.caption_script.startswith("은마 이주 10개월, 전세는 어쩌나? 은마아파트는")


def test_clean_length_retry_is_used_even_if_only_a_little_longer(monkeypatch):
    # 01-01 초안: 삭제 후 209자, 사실 대조 0건인 재요청본 243자가 40자 문턱에 걸려 버려졌다.
    first = ("은마 이주 왜 10개월이나 걸릴까? " + PAIR_BAD
             + " 은마아파트는 내년 5월부터 10개월에 걸쳐 이주에 나섭니다.")
    longer = ("은마 이주 왜 10개월이나 걸릴까? 은마아파트는 내년 5월부터 10개월에 걸쳐 이주에 나섭니다. "
              "강남구는 통상 4~5개월인 이주 기간을 두 배가량으로 늘리기로 했습니다.")
    replies = iter([_plan(first), _plan(first), _plan(first), _plan(longer)])
    monkeypatch.setattr(g, "_gemini", lambda prompt: next(replies, None))
    monkeypatch.setattr(ex, "arm", lambda key, *a, **k: "on" if key == "title_q" else "off")
    art = SimpleNamespace(title="전월세난 우려에 은마 이주기간 두배로", source="매일경제",
                          summary=EUNMA, published="Wed, 16 Dec 2026 17:12:43 +09:00")
    script = g.generate(art).caption_script
    assert "강남구는" in script and "4424가구" not in script


def test_fact_retry_gets_the_first_drafts_question(monkeypatch):
    # 01-02 초안: 재요청본(틀린 문장 없음)이 첫 질문만 잃어 버려졌고, 첫 판에서 지우니 239자였다.
    q = "은마 이주 왜 10개월이나 걸릴까?"
    first = q + " " + PAIR_BAD + " 은마아파트는 내년 5월부터 10개월에 걸쳐 이주에 나섭니다."
    retry = ("은마아파트는 내년 5월부터 10개월에 걸쳐 이주에 나섭니다. "
             "강남구는 통상 4~5개월인 이주 기간을 두 배가량으로 늘리기로 했습니다. "
             "주민들이 임대차계약 만료 시점과 자녀의 학사 일정 등에 맞춰 이주할 수 있도록 한 겁니다. "
             "은마를 포함한 이주 물량은 6384가구에 달합니다.")
    replies = iter([_plan(first), _plan(first), _plan(retry)])
    monkeypatch.setattr(g, "_gemini", lambda prompt: next(replies, None))
    monkeypatch.setattr(ex, "arm", lambda key, *a, **k: "on" if key == "title_q" else "off")
    art = SimpleNamespace(title="전월세난 우려에 은마 이주기간 두배로", source="매일경제",
                          summary=EUNMA, published="Wed, 16 Dec 2026 17:12:43 +09:00")
    script = g.generate(art).caption_script
    assert script.startswith(q) and "6384가구" in script and "4424가구" not in script
