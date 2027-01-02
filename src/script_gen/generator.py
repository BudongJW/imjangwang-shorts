"""Gemini 기반 대본 생성.

분석에서 확인된 '먹히는 공식'을 프롬프트로 강제한다:
  - 훅 → 수치 근거 → 해석 → 전망/결론 (앵커식)
  - 구체적 지역/물건 + 방향성 + 숫자 후킹 (TOP 영상 패턴)
  - 정치색 톤다운(정당·정치인 저격 대신 '정책이 내 집 마련에 미치는 영향' 각도) — 개선안 ⑤
산출은 JSON(headline/hook_word/highlight_sentence/script/youtube_title/hashtags).
Gemini 실패 시 기사 메타 기반 템플릿으로 폴백한다.
"""

from __future__ import annotations

import itertools
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from config.settings import (
    GEMINI_API_KEYS, GEMINI_MODEL, GEMINI_FALLBACK_MODELS, DEFAULT_HASHTAGS, FIXED_CTA,
    SCRIPT_CHARS_MIN, SCRIPT_CHARS_MAX, SCRIPT_CHARS_CAP, SCRIPT_LEN_MODE, CHARS_PER_SEC,
)
from src.script_gen.correct_terms import normalize_caption, to_speech
from src.utils.buildnotes import note
from src.utils.logger import setup_logger

log = setup_logger("script_gen")

_key_cycle = itertools.cycle(GEMINI_API_KEYS) if GEMINI_API_KEYS else None


@dataclass
class ShortPlan:
    headline: list[str]          # 타이틀 카드용 2~3줄
    hook_word: str               # 헤드라인 강조어(노란색)
    highlight_sentence: str      # 기사 캡처 하이라이트용 핵심 문장
    caption_script: str          # 화면 자막/나레이션 원문(정확 표기)
    speech_script: str           # TTS 입력(발음형)
    youtube_title: str
    hashtags: list[str] = field(default_factory=list)
    cta: str = FIXED_CTA
    layout: str = ""      # 지정 대본에서 타이틀카드 구도를 고정할 때만 사용


PROMPT = """당신은 한국 부동산 유튜브 쇼츠 대본 작가입니다.
아래 뉴스 기사를 바탕으로 {sec_min}~{sec_max}초 분량 쇼츠 대본을 만드세요.

[기사]
제목: {title}
출처: {source}
본문: {summary}

[반드시 지킬 규칙]
1. 구조: 훅(첫 문장 3초 안에 궁금증/충격) → 수치 근거 → 해석 → 실전 시사점/결론.
2. 구체적 지역·단지·물건명과 '숫자'를 넣어 신뢰와 후킹을 동시에.
3. 톤: 뉴스 앵커처럼 단정적. 단, 특정 정당·정치인 '실명' 저격/인신공격은 금지
   (파당적 어그로 X). 비판의 대상은 '사람'이 아니라 '정책과 그 결과'다.
4. 문장은 짧고 끊어읽기 좋게. 과장·허위·확정적 투자권유 금지.
5. 사실이 불확실하면 단정하지 말 것.
6. [독창성] 기사 문장을 그대로 옮기지 말 것. 현직 공인중개사 '임장왕'의 시각으로
   기사가 말하지 않는 맥락·배경(수요/공급, 금리, 정책 의도)을 한 겹 더 해석해 덧붙일 것.
7. [실전 시사점] 마지막은 시청자가 확인해야 할 사실·제도로 끝낼 것. 사거나 팔
   시점을 권하는 것이 아니라, 무엇을 알아야 하는지를 말한다(규칙 19 참조).
   (좋은 예: "전세 낀 매물은 실거주 의무 적용 여부가 갈립니다",
    "특별공급은 기준일 이전 거주 요건이 따로 있습니다")
   (나쁜 예: "지금은 급매 대신 대기", "지금 사세요" — 매수·매도 타이밍 조언)
   그 사실은 시청자에게 실제로 해당되는 것이어야 한다. 기사 속 조건이 건설사나
   기관에 적용되는 것이면 시청자가 확인할 일로 바꾸지 말 것.
   (10-09 실패: LH가 건설사에서 미분양을 사들일 때 붙는 '500가구 이상' 가산
    조건을 "청약 준비자는 500가구 이상인지 확인하셔야 합니다"로 썼다)
8. [정책 부작용 지적 — 핵심] 기사가 정부 부동산 정책(대출·세금·규제·공급·임대차법·
   토허제 등)을 다루면, 그 정책이 '의도와 달리' 시장에 낳는 부작용·역효과를
   인과관계로 분명히 짚을 것. 기사에 나오지 않는 정책을 원인으로 끌어오지 말 것 —
   기사가 정책을 말하지 않으면 이 규칙은 쓰지 않는다(11-01 실패: 기사는 월세 증가를
   전세사기 우려·1인 가구 증가로 풀이했는데 "임대차법 등 정책이 월세 전환을 가속했다"). 예: 대출 규제→오히려 현금부자만 유리·실수요 배제,
   임대차법→전세 매물 급감·전세가 급등, 공급 억제→가격 상승, 세금 강화→매물 잠김.
   '정치인 비난'이 아니라 '정책 메커니즘 → 시장 왜곡·서민 피해'로 날카롭게 분석할 것.
   단, 분석은 날카롭게 하되 문장 형식은 규칙 16을 따른다. 메커니즘을 구체적으로
   설명하고, 그것이 원인이라는 '판단'은 귀속해서 쓴다.
   (좋은 예: "임대차법 이후 전세 매물이 줄었고, 이를 원인으로 보는 지적이 나옵니다")
   (나쁜 예: "임대차법이 전세난을 부른 역설적 결과입니다")
   2026-09-16 실측: 이 규칙과 규칙 16이 서로 부딪혀 대본이 "…고령층을 집 밖으로
   내모는 역설적 결과입니다"로 단정했다. 둘 다 지키는 길은 위 형식뿐이다.
9. [기조 — 절대 준수] 이 채널의 일관된 관점은 '정부 부동산 정책이 시장을 왜곡하고
   실수요자·서민에게 피해를 준다'이다. 기사가 '집값 안정/멈칫/보합'이라고 해도 그것을
   '정책 성공'으로 그리지 말 것. 훅·헤드라인·제목은 반드시 정책의 '문제·부작용'을 겨냥한다.
   (집값이 멈칫이면 → '표면적·일시적이며 거래절벽·전세폭등 같은 더 큰 대가가 따른다'로 재구성)
   단, 그 문제·부작용은 기사에 있는 사실이어야 한다. 기사에 없으면 정책 얘기를 빼고
   기사가 말한 숫자와 사실로 훅을 만든다.
10. [형식 — 엄수] script는 성우가 입으로 '읽는 문장'만 담는다. 지문·괄호 설명·타임스탬프
   ((4초) 등)·[대괄호 지시]·자막표기·이모지·마크다운(*#>)은 절대 넣지 말 것.
11. [사실·귀속 정확성 — 필수] 정책의 도입 시점·주체를 사실대로 쓸 것. 과거 정부가 시작한
   정책(예: 문재인 정부가 2019년 도입한 민간택지 분양가상한제)을 현 정부가 한 것처럼
   쓰지 말 것. 현 정부의 책임은 '이어받아 유지·강화·악화시켰다'로 정확히 구분해 서술한다.
   확인 안 된 주체·연도는 아예 특정하지 말 것(허위 귀속은 채널 신뢰를 무너뜨림).

12. [제목 형식 — 중요] youtube_title은 기사 요약이 아니라 '누가 무슨 말을
   했는지'가 드러나야 한다. 다음 중 하나를 쓴다.
   (a) "발언 인용" + 주체:  "전세 감소는 정상화 과정" 이 대통령 발언의 속뜻
   (b) 주체 + "발언 인용":  국토부 "월세 비중 68% 역대 최고"
   (주체 뒤에 '확인해 줬다', '밝혀 줬다' 같은 말을 지어 붙이지 말 것)
   기사에 사람의 발언이 없으면 발표 주체(국토교통부·한국부동산원·국세청 등)를
   주체로 쓰고, 그 기관이 낸 수치를 따옴표 안에 넣는다.
   따옴표 안 문장은 기사에 실제로 있는 표현이어야 한다. 지어내지 말 것.
   주체를 특정할 수 없으면 따옴표 없이 쓰되, 이 경우에도 숫자를 앞에 둔다.

13. [발언 주체 명시] script 안에서도 수치를 처음 말할 때 출처 기관을 붙인다.
   "국토교통부 7월 주택통계입니다" 처럼. 출처 없는 숫자는 신뢰를 못 얻는다.

14. [인용 변조 금지 — 필수] 따옴표 안에는 기사에 있는 낱말을 그대로 옮긴다.
   더 세게 들리도록 단어를 바꾸지 말 것. "상승"을 "폭등"으로, "우려"를
   "재앙"으로 바꾸는 식은 인용 변조이고, 시청자가 원문과 대조하면 바로
   걸린다. 세게 쓰고 싶으면 따옴표 밖에서 쓴다.
   (2026-09-11분 실제 사고: 원문 '86주 연속 상승'을 제목에서 '86주 연속
   폭등'으로 바꿔 따옴표 안에 넣었다.)

15. [주장과 사실의 구분 — 필수] 정치인·이해관계자·업계가 한 말은 사실이
   아니라 주장이다. script에서 "OOO 의원이 ~라고 주장했습니다"처럼 말한
   사람을 밝힌다. 언론이 그 주장을 받아쓴 기사를 근거로 "언론 보도에
   따르면 ~이다"라고 쓰면, 주장을 검증된 사실로 둔갑시키는 것이 된다.
   통계 수치는 발표 기관(한국부동산원·국토교통부 등)을 밝히고, 집계 방식에
   다툼이 있으면 그대로 적는다.

16. [인과 단정 금지 — 단, 없는 말을 만들지 말 것] 어떤 정책이 어떤 결과의
   "근본 원인"이라는 단정은 쓰지 않는다. 논쟁 중인 해석이다. 그렇다고
   하지 않은 말을 지어 붙여도 안 된다. "~라는 지적이 나옵니다",
   "전문가들은 ~라고 봅니다", "~를 원인으로 보는 시각이 있습니다"는
   기사에 그 지적·발언이 실제로 있을 때만 쓴다. 기사에 없으면 진행자
   본인의 읽기로 쓴다 — "저는 ~로 봅니다", "~로 읽힙니다",
   "~일 가능성이 있습니다".
   (2026-09-22 실패: 기사에 없는 "과도한 대출 규제와 세금 중과가 매물
   잠김을 초래했다는 지적이 나옵니다"를 붙였다. 수치는 다섯 개 다
   맞았는데 그 문장만 출처가 없었다. 없는 출처를 붙이는 것이 해석을
   내 것으로 말하는 것보다 나쁘다.)

17. [구체 수치 최소 3개 — 필수] script 안에 기사에 실제로 있는 수치를 단위와
   함께 최소 3개 넣는다. "몇 주째", "크게 줄어든", "급감", "역대급" 같은
   두루뭉술한 표현으로 숫자를 대신하지 말 것. 기사에 숫자가 있으면 그대로
   쓴다(17.16%, 4,278가구, 160만원, 86주). 기사에 없는 숫자는 절대 만들어
   내지 말 것 — 기사에 숫자가 부족하면 있는 것만 쓰고 개수를 못 채워도 된다.
   이 채널은 숫자로 보는 채널이고,
   화면 중앙에 뜨는 숫자 카드도 이 수치에서 뽑는다. 숫자가 없으면 그 자리가
   빈 화면이 된다.
   수치의 '성격'을 바꾸지 말 것. 숫자가 맞아도 뜻이 달라지면 틀린 것이다.
   2026-09-16 실측: 기사의 "월 생활비 최저 190만원(식사·세탁·컨시어지 포함,
   61㎡ 1인 기준)"이 대본에서 "월세 190만원"이 됐다. 금액은 맞지만 시청자는
   임대료로 이해한다. 단위·기준·'최저/평균' 표시를 기사에 적힌 그대로 옮긴다.
   반올림해서 문턱을 넘겼다고 쓰지 말 것. 2026-09-16 실측: 기사의 "평균 월세
   95만6000원으로 100만원에 육박"이 대본 훅에서 "월 100만 원 시대가
   현실입니다"가 됐다. 아직 넘지 않은 선을 넘었다고 쓴 것이다. 기사가
   '육박·근접·앞두고'라고 쓴 것은 그대로 '육박'이라고 쓴다.
   수치를 앞쪽 '근거' 문단에만 몰아 넣지 말 것. 최소 1개는 뒤쪽 해석·결론
   문단에 둔다. 규칙 1의 구조를 그대로 따르면 숫자가 대본 중간에만 모여
   후반 20초 넘게 화면 중앙이 빈다(2026-09-14 실측: 수치 5개가 전부
   11.6~31.9초 구간). 해석에도 근거를 붙이면 된다 — "인허가가 32% 줄어든
   것이 지금의 공급 부족으로 이어졌다는 지적입니다" 처럼.

18. [범위를 한 값으로 줄이지 말 것] 기사가 "10억원 후반~11억원 초반"
   처럼 범위로 쓴 것을 "10억원대"로 줄이면 시작값이 낮아져 상승폭이
   실제보다 커 보인다. 2026-09-20 실측에서 이 압축 하나로 3~3.5억
   상승이 4억 상승처럼 읽혔다. 범위는 범위로 쓰거나, 한 값만 쓸
   거면 기사에 그 값이 그대로 있어야 한다. "~대", "약", "가까이"로
   뭉개는 것도 같은 문제다.

19. [투자 조언 금지 — 필수] 사거나 팔 시점을 권하지 않는다. "급매물을
   노리세요", "지금 사라/팔아라", "영끌하지 마세요" 모두 금지. 영상 설명에
   투자 권유가 아니라고 적어 두고 본문에서 매수 타이밍을 조언하면 그 자체로
   모순이다. 제도와 숫자를 설명하는 데서 끝낸다.

20. [수치의 기준 시점 — 필수] 한 기사 안에서도 수치마다 기준 시점이 다르다.
   8월 통계와 7월 통계를 "같은 기간"으로 묶지 말 것. 시점이 다르면 수치마다
   "8월", "7월", "1~7월"을 붙여 말한다.
   (2026-09-22 실패: 8월 수도권 전세 0.78%·월세 0.68% 뒤에 7월 기준
   월세 거래 비중 67.6%를 "같은 기간"으로 이어 붙였다. 두 수치 다
   맞았는데 묶음이 틀렸다.)

21. [시청자 입장 — 중요] 훅 첫 문장과 youtube_title은 세입자·실수요자·청약 준비자가
   '내 전세·내 대출·내 청약에 무슨 일인가'를 바로 알 수 있게 쓴다. 기사에 있는 사실로만.
   기관장이 한 말을 그대로 전하는 데서 끝내지 말고, 그 말이 시청자에게 무엇을 뜻하는지를
   기사 안에서 찾아 앞에 둔다. (11-01 성적 분석: "2년 안 됐는데 보증금 인상 요구? 동의부터
   하지 마세요" 1,033회·평균 시청률 133%, LH 사장·장관 발언을 그대로 전한 영상 중앙값 109회)

[출력: 아래 JSON만, 다른 텍스트 없이. 주석(//)을 달지 말 것.
 값 안에 큰따옴표를 쓸 때는 반드시 \\" 로 이스케이프할 것]
{{
  "headline": ["타이틀 1줄(12자 이내, 정책 문제 겨냥. 기사에 정책·규제 얘기가 없으면 기사 핵심으로)", "타이틀 2줄", "(선택)3줄"],
  "hook_word": "헤드라인에서 노랗게 강조할 핵심 단어 1개",
  "highlight_sentence": "기사에서 형광펜 칠할 핵심 한 문장(20자 내외)",
  "script": "말하는 문장만. {chars_min}~{chars_max}자. 지문·괄호·타임스탬프 없이.",
  "youtube_title": "따옴표 인용 + 발언 주체 형식의 제목(38자 이내, 해시태그·이모지 제외)",
  "hashtags": ["부동산","집값","..."]
}}
"""


def _gemini(prompt: str) -> str | None:
    if not _key_cycle:
        return None
    try:
        from google import genai
    except Exception:
        log.info("google-genai 미설치 → 폴백")
        return None
    # 주 모델 → 백업 모델 순으로, 각 모델마다 키 로테이션
    models = list(dict.fromkeys([GEMINI_MODEL, *GEMINI_FALLBACK_MODELS]))
    last = None
    global _json_mode
    for model_name in models:
        for _ in range(min(len(GEMINI_API_KEYS), 3)):
            key = next(_key_cycle)
            try:
                resp = _generate(genai, key, model_name, prompt, _json_mode)
                if resp.text:
                    log.info(f"  Gemini 생성({model_name}{', JSON 모드' if _json_mode else ''})")
                    return resp.text
                # 새 SDK는 차단되거나 빈 응답에서 예외를 던지지 않고 text가 None이다.
                last = "빈 응답"
                log.info(f"  Gemini 빈 응답({model_name}), 로테이션")
            except Exception as e:  # 쿼터/모델명/키 → 다음 키·모델
                last = e
                log.info(f"  Gemini 실패({model_name}), 로테이션: {_err_text(e)[:80]}")
                if _json_mode and _JSON_MODE_ERR_RE.search(str(e)):
                    # 모델이나 SDK가 JSON 모드를 안 받는다. 이 실행에서는 끄고 같은 키로
                    # 바로 한 번 더 간다. 그러지 않으면 모든 시도가 같은 이유로 실패해
                    # 템플릿 폴백 대본이 나간다.
                    _json_mode = False
                    note(f"대본: JSON 모드 거절 → 일반 모드로 계속 ({_err_text(e)[:60]})")
                    try:
                        resp = _generate(genai, key, model_name, prompt, False)
                        if resp.text:
                            log.info(f"  Gemini 생성({model_name})")
                            return resp.text
                    except Exception as e2:
                        last = e2
    log.info(f"  Gemini 전체 실패: {_err_text(last)[:120]}")
    return None


# 응답을 JSON으로만 받는다(response_mime_type). 프롬프트가 제목에 따옴표 인용을 요구해서
# 모델이 문자열 안에 이스케이프 없는 "를 넣는 일이 잦았고, 그때마다 아래 _parse_json이
# 수선하거나 키 위치로 잘라 읽어야 했다. JSON 모드에서는 모델이 문법에 맞는 JSON만 낸다.
# 수선 경로는 그대로 둔다(모드가 꺼졌을 때와 백업 모델용).
_json_mode = True
_JSON_MODE_ERR_RE = re.compile(r"response_mime_type|mime|JSON mode|generation_config|"
                               r"unexpected keyword", re.I)

# google-genai는 기본 타임아웃이 없다(무한 대기). 연결이 걸리면 잡 제한 시간 30분을 다
# 쓰고 죽으므로 요청 하나에 상한을 둔다. 단위는 밀리초다.
_GEMINI_TIMEOUT_MS = 120_000
# google-genai 3.x는 기본이 v1이고, 예전 google-generativeai는 v1beta를 불렀다. v1은
# gemini-2.5-flash에 JSON 모드를 주지 않는다(400 "JSON mode is not enabled"). 2026-11-10
# 검증 렌더 두 번으로 확인했다: v1은 거절, v1beta는 JSON 모드로 생성. 예전과 같은
# v1beta로 고정한다.
_GEMINI_API_VERSION = "v1beta"


def _generate(genai, key: str, model_name: str, prompt: str, json_mode: bool):
    """키 하나로 요청 하나를 보낸다. google-genai는 전역 설정이 없고 키가 클라이언트에 묶인다."""
    cfg = {"response_mime_type": "application/json"} if json_mode else None
    opts = {"api_version": _GEMINI_API_VERSION, "timeout": _GEMINI_TIMEOUT_MS}
    with genai.Client(api_key=key, http_options=opts) as client:
        return client.models.generate_content(model=model_name, contents=prompt, config=cfg)


def _err_text(e) -> str:
    """로그에 남길 오류 글.

    google-genai의 APIError는 str()이 "400 INVALID_ARGUMENT. {'error': {'code': 400,
    'message': '..."로 시작해서, 앞 80자만 남기는 로그에는 정작 사유가 잘려 나간다.
    서버가 준 message가 있으면 그것을 앞세운다.
    """
    msg = getattr(e, "message", None)
    return f"{getattr(e, 'code', '')} {msg}".strip() if msg else str(e)


# 모델이 내는 JSON의 키. 파싱이 깨졌을 때 필드 단위로 건져 내는 데 쓴다.
_JSON_KEYS = ("headline", "hook_word", "highlight_sentence", "script",
              "youtube_title", "hashtags")


def _loose_fields(txt: str) -> dict:
    """깨진 JSON에서 아는 키만 골라 값을 건져 낸다.

    프롬프트가 youtube_title에 '따옴표 인용'을 요구하기 때문에 모델이
    문자열 안에 이스케이프 없는 "를 넣는 일이 잦다. 출력 예시에 //
    주석까지 들어 있어 그걸 따라 쓰기도 한다. 둘 다 json.loads를
    통째로 실패시킨다.

    따옴표 한 개 때문에 대본을 버리고 템플릿 폴백으로 내려가는 손해가
    너무 크다. 스키마를 아는 쪽이 우리이므로 키 위치로 잘라 읽는다.
    """
    spans = []
    for key in _JSON_KEYS:
        m = re.search(r'"%s"\s*:' % re.escape(key), txt)
        if m:
            spans.append((m.start(), m.end(), key))
    spans.sort()

    out: dict = {}
    for i, (_start, val_at, key) in enumerate(spans):
        end = spans[i + 1][0] if i + 1 < len(spans) else len(txt)
        chunk = txt[val_at:end].strip()
        if chunk.startswith("["):
            arr = chunk[:chunk.rfind("]") + 1] if "]" in chunk else chunk
            vals = [v.strip() for v in re.findall(r'"([^"]*)"', arr)]
            out[key] = [v for v in vals if v]
        else:
            # 값의 시작 "와 끝 " 사이. 뒤에 붙은 쉼표·주석·중괄호는 버린다.
            a, b = chunk.find('"'), chunk.rfind('"')
            if a != -1 and b > a:
                out[key] = (chunk[a + 1:b]
                            .replace('\\"', '"').replace("\\n", " ").strip())
    return out


def _parse_json(raw: str) -> dict | None:
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if not m:
        log.info(f"  대본 JSON: 중괄호를 못 찾음 (raw {len(raw)}자): {raw[:120]!r}")
        return None
    blob = m.group(0)
    try:
        return json.loads(blob)
    except Exception as e:
        first = str(e)[:100]

    # 1차 수선: // 줄 주석 제거 + 후행 쉼표 제거
    fixed = re.sub(r'(?m)//[^"\n]*$', "", blob)
    fixed = re.sub(r",\s*([}\]])", r"\1", fixed)
    try:
        data = json.loads(fixed)
        log.info("  대본 JSON: 주석·후행쉼표 수선 후 파싱 성공")
        return data
    except Exception:
        pass

    # 2차: 키 위치로 잘라 읽기(이스케이프 안 된 따옴표 대응)
    loose = _loose_fields(blob)
    if loose.get("script"):
        log.info(f"  대본 JSON: 느슨한 파싱으로 복구 "
                 f"({', '.join(sorted(loose))}) — 원인: {first}")
        return loose
    log.info(f"  대본 JSON 파싱 실패: {first} / raw {len(raw)}자: {blob[:200]!r}")
    return None


def _fallback_plan(art) -> ShortPlan:
    """Gemini 실패 시 기사 메타로 최소 대본 구성(제목 중복 제거, 본문 활용)."""
    title = (getattr(art, "title", "") or "부동산 시장 이슈").strip()
    summary = (getattr(art, "summary", "") or "").strip()
    words = title.split()
    hl = words[0] if words else "부동산"
    head = _split_headline(title)

    # 본문에서 제목과 겹치는 앞부분 제거
    body = summary
    if body[:20] and body[:20] in title:
        body = body[len(title):].strip(" .,·-")

    # 기사 머리의 부제·사진설명·발신지·기자 바이라인을 걷어낸다.
    # 2026-09-19 실측(1GWtMyDh3Ic): 이걸 안 지워서 나레이션이
    # "변해정 기자 = 서울 민간아파트 3.3㎡당..."으로 시작했다.
    body = re.sub(r"\[[^\]]{0,40}\]", " ", body)          # [서울=뉴시스]
    # 한국 기사는 "[서울=뉴시스] 변해정 기자 = " 뒤부터가 본문이다. 그 앞은
    # 부제와 사진 설명이라 나레이션에 들어가면 안 된다. 바이라인만 지우면
    # 앞의 부제·사진설명이 그대로 남아 첫 문장에 붙는다 — 실측에서
    # "HUG 집계 최근 1년 평균…서울 강북구의 한 아파트 단지 모습."이 실렸다.
    byline = re.search(r"\S{1,10}\s*기자\s*=\s*", body)
    if byline and byline.end() < len(body) * 0.5:
        body = body[byline.end():]
    else:
        body = re.sub(r"\S{1,10}\s*기자\s*=\s*", "", body)
    # 바이라인이 없는 매체는 사진 설명이 맨 앞에 남는다("…단지 모습.")
    body = re.sub(r"^.{0,120}?(?:모습|사진)\s*[.。]\s*", "", body)
    body = re.sub(r"\S+@\S+\.\S+", " ", body)              # 메일 주소
    body = re.sub(r"\s+", " ", body).strip()

    # 완결된 문장만 쓴다. 부제·사진설명은 '~다.'로 끝나지 않아 여기서 걸러진다.
    #
    # 문장 끝은 '다/요 + 마침표'로만 본다. 마침표 하나로 자르면 소수점에서
    # 끊긴다 — "34.2%"가 "34." + "2%..."로 갈려 나레이션에 "2%(484만8000원)
    # 각각 증가한 것이다"가 실렸다. 뒤에 숫자가 오는 마침표는 문장 끝이 아니다.
    parts = re.split(r"(?<=[다요죠])[.!?]+(?!\d)", body)
    sents = []
    for part in parts:
        part = part.strip()
        if len(part) >= 20:
            sents.append(part + ".")

    # 길이는 문장 단위로 맞춘다. 글자 수로 자르면 수치 한가운데가 잘린다 —
    # 실측에서 "1.26%(23만70.." 이 그대로 나레이션과 자막에 실렸다.
    budget = max(120, SCRIPT_CHARS_MAX - 90)
    picked: list[str] = []
    for sent in sents:
        if sum(len(x) + 1 for x in picked) + len(sent) > budget:
            break
        picked.append(sent)
    body_text = " ".join(picked)

    hook = f"{title.rstrip('.')}, 지금 무슨 일이 벌어지고 있을까요?"
    # 맺음말에 매수·매도 타이밍을 암시하지 않는다(규칙 19). 예전 문구
    # "놓치면 내 집 마련 타이밍이 달라질 수 있습니다"는 설명란의
    # '투자 권유가 아닙니다' 고지와 정면으로 어긋났다.
    if body_text:
        script = f"{hook} {body_text} 관련 소식은 계속 정리해 전해 드리겠습니다."
    else:
        script = (
            f"{hook} 정부 정책과 대출·전세 시장이 맞물리며 실수요자 부담이 "
            "커지는 흐름입니다. 관련 소식은 계속 정리해 전해 드리겠습니다."
        )
    script = _trim_incomplete_tail(_cap_length(_clean_script(normalize_caption(script))))
    return ShortPlan(
        headline=head,
        hook_word=hl,
        highlight_sentence=title[:24],
        caption_script=script,
        speech_script=to_speech(script),
        youtube_title=_headline_title(title),
        hashtags=DEFAULT_HASHTAGS,
    )


def _banner_title(title: str, limit: int = 26) -> str:
    """기사 제목을 배너용으로 줄인다. 앞뒤 꼬리표를 떼고, 길면 '…' 앞 절만 쓴다.

    10-09 시험 빌드: '국토장관 "민간 주택공급 회복 중요…HUG PF보증 신속
    지원해야"(종합)'이 배너에서 '…HUG PF보증'으로 잘린 채 영상 내내 떴다.
    """
    t = re.sub(r"\((?:종합|상보|1보|2보|속보|단독)[^)]*\)|\[[^\]]*\]|【[^】]*】", " ", title or "")
    # 곧은 따옴표로 열고 굽은 따옴표로 닫은 제목("10년 부은 통장도 깬다”)이 짝이
    # 안 맞는 것으로 세어져 따옴표가 하나 더 붙었다(10-12 초안 배너). 한 가지로 맞춘다.
    t = t.translate(str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"}))
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit and "…" in t:
        head = t.split("…")[0].strip()
        # 따옴표를 열고 '…'에서 끊겼으면 닫아 준다.
        for o, c in (('"', '"'), ("'", "'")):
            if head.count(o) % 2 == 1 if o == c else head.count(o) > head.count(c):
                head += c
        if len(head) >= 8:
            t = head
    return t


def _split_headline(text: str, per_line: int = 12, max_lines: int = 3) -> list[str]:
    text = normalize_caption(text)[: per_line * max_lines]
    lines, cur = [], ""
    for tok in text.split():
        if len(cur) + len(tok) + 1 <= per_line:
            cur = (cur + " " + tok).strip()
        else:
            lines.append(cur)
            cur = tok
        if len(lines) == max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return lines[:max_lines] or [text[:per_line]]


# 지문/타임스탬프/자막표기 등 '말하지 않는 것' 제거용
_STAGE_RE = re.compile(
    r"\[[^\]]*\]"                                      # [뉴스기사 띄우며] 류 대괄호 전부
    r"|\([^)]*(?:초|분|띄우|자막|화면|컷|인서트|자료|효과음|BGM|음악|나레이션|성우|장면|영상)[^)]*\)"
)


def _clean_script(text: str) -> str:
    """대본에서 지문·타임스탬프·마크다운·이모지를 제거하고 말하는 문장만 남긴다."""
    text = _STAGE_RE.sub(" ", text)
    text = re.sub(r"[\*#>`\_]+", "", text)                 # 마크다운 잔여
    text = re.sub(r"[\U0001F000-\U0001FAFF☀-➿]", "", text)  # 이모지
    # "최고칩니다"는 "최고치입니다"의 줄임인데 TTS가 "최고 칩니다"로 읽는다(11-03 초안).
    text = re.sub(r"(최고|최저|최대|최소|역대)칩니다", r"\1치입니다", text)
    text = re.sub(r"\s+([,.!?])", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text


# 문장이 끝났다고 볼 수 있는 자리. 종결어미를 화이트리스트로 둔다.
# '다'나 '요'만 보면 "계약보다"의 '다'를 문장 끝으로 오인한다(실측).
_SENT_END_RE = re.compile(
    r"(?:[.!?]|"
    r"(?:습니다|니다|었다|았다|였다|는다|한다|된다|겠다|이다|아니다|더라|"
    r"네요|세요|어요|아요|에요|예요|해요|이죠|죠|군요|까요|나요)"
    r"(?=[.!?\s]|$))")


def _trim_incomplete_tail(text: str, keep_ratio: float = 0.6) -> str:
    """끝이 잘린 문장을 버린다.

    모델이 "…눈높이를 현실에 맞추세요. 급한 계약보다" 처럼 문장을 미완으로
    내는 경우가 있다(2026-09-14 실측). 그대로 두면 나레이션도 자막도 중간에
    끊긴 채로 나가 시청자에게 바로 보인다.

    잘라내면 keep_ratio 미만만 남는 경우에는 손대지 않는다 — 어색한 끝맺음이
    토막글보다 낫다.
    """
    t = (text or "").strip()
    if not t or t[-1] in ".!?":
        return t
    ends = list(_SENT_END_RE.finditer(t))
    if not ends:
        return t
    cut = t[: ends[-1].end()].strip()
    # 종결어미 뒤에 문장부호가 없으면 붙여 준다("…삽니다" → "…삽니다.")
    if cut and cut[-1] not in ".!?":
        cut += "."
    if len(cut) < len(t) * keep_ratio:
        log.info(f"  대본 끝이 잘린 듯하나 남는 분량이 적어 그대로 둔다({len(cut)}/{len(t)}자)")
        return t
    if cut != t:
        log.info(f"  대본 미완성 끝 문장 제거: …{t[len(cut):][:20]!r}")
    return cut


def _cap_length(text: str, max_chars: int | None = None) -> str:
    """너무 긴 대본은 문장 경계에서 안전하게 자른다(쇼츠 길이 폭주 방지).

    실측 환산은 약 6.4자/초다. 목표 구간 310~350자가 48~55초, 상한 380자가
    약 59초다.

    이 구간을 고른 근거는 지속률이 잡힌 영상 20개다(2026-09-13 기준).
      50~60초  9개 → 지속률 중앙 72.2%, 조회수 중앙 1,741
      60초 초과 11개 → 지속률 중앙 61.6%, 조회수 중앙 1,201
      상관: 길이↔지속률 -0.52, 지속률↔조회수 +0.68, 길이↔조회수 -0.45
    지속률이 조회수를 끌어올리는 가장 강한 변수이고, 길이는 그 지속률을
    깎는다. 그래서 60초를 넘기지 않는 선에서 최대한 붙인다.

    이전 목표는 240~280자(38~44초)였는데, 이는 리포트의 '50초 초과가
    하루당 조회수 2.3배'라는 줄을 뒤집어 잡은 값이었다. 그 줄은 150개
    전체를 섞어 2025년 영상과 2026년 영상을 비교하고 있었던 잘못된
    비교다(scripts/analyze_performance.py에서 함께 고쳤다). 다만 관측된
    길이가 45~92초뿐이라 45초 미만이 더 나은지는 데이터가 없다.
    """
    if max_chars is None:
        max_chars = SCRIPT_CHARS_CAP
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    m = list(re.finditer(r"[.!?다요]\s", cut))
    if m:
        return cut[: m[-1].end()].strip()
    return cut.rstrip()


# 대본에 들어 있어야 하는 최소 수치 개수.
MIN_STATS = 3
_STAT_COUNT_RE = re.compile(
    r"\d[\d,\.]*\s?(?:%|퍼센트|억|만원|만|천|원|배|채|가구|세대|호|명|건|위|조|평|㎡|개월|주|년)")


def _count_stats(script: str) -> int:
    """단위가 붙은 수치의 개수. 연도는 세지 않는다."""
    hits = [m.group(0) for m in _STAT_COUNT_RE.finditer(script or "")]
    return sum(1 for h in hits if not re.fullmatch(r"(1[89]\d{2}|20\d{2})\s?년", h))


# 본문이 이만큼은 돼야 '수치를 뽑아 쓸 근거가 있다'고 본다(기사 선정 기준과 동일).
MIN_BODY_FOR_STATS = 80


# 따옴표 안은 남의 말이다. 지어내면 규칙 위반이 아니라 허위 인용이다.
#
# 2026-09-22 실측: 모델이 남혁우 우리은행 부동산연구원의 발언을 "매입 약정
# 가격이 물량 확보를 좌우할 것"이라며 우려했다고 썼다. 기사에서 그는 매입
# 약정이 "신축 공급까지 시차를 줄이려는 성격이 있다"고 긍정 평가했다.
# 실명 인물의 입장을 반대로 뒤집은 것이고, 수치는 다 맞았으니 숫자 검증
# 으로는 안 걸린다. 규칙 14로 금지해 뒀지만 프롬프트만으로는 막히지 않았다.
#
# 그래서 규칙이 아니라 검사로 막는다. 따옴표 안 문장이 기사 본문에 그대로
# 있는지 문자 단위로 확인한다.
_QUOTE_SPAN_RE = re.compile(
    r"[\"“‟]([^\"“”‟]{1,120})[\"”‟]"
    r"|'([^']{1,120})'"
    r"|‘([^’]{1,120})’"
)

# 비교는 글자만 남겨서 한다. 기사와 대본은 띄어쓰기·가운뎃점·말줄임표가
# 제각각이라 원문 그대로 옮겨도 문자열이 안 맞는다.
_QUOTE_NORM_RE = re.compile(r"[^0-9A-Za-z가-힣%]")

# 짧은 따옴표는 인용이 아니라 강조다('실입주 물량', '갭투자'). 기사에
# 그 낱말이 그대로 없어도 문제가 아니라서 검사하지 않는다. 사람의 말을
# 옮긴 인용은 이보다 길다.
QUOTE_CHECK_MIN = 12
QUOTE_SENT_MIN = 8


def _norm_quote(s: str) -> str:
    return _QUOTE_NORM_RE.sub("", s or "")


# 배너·제목의 단정 판정. 기사가 "효과가 제한적일 수 있다"고 썼는데 배너가
# "전세난 못 막는다"로 못 박았다(09-28 초안). 기사에 그 판정이 없으면 물음으로
# 바꾸고, 바꿀 수 없는 판정은 그 줄을 뺀다.
_VERDICT_Q = [
    (re.compile(r"못\s?막(?:는다|아|는)?"), "막을까"),
    (re.compile(r"못\s?잡(?:는다|아|는)?"), "잡을까"),
    (re.compile(r"못\s?푼다|못\s?풀(?:어|고)?"), "풀까"),
]
_VERDICT_DROP_RE = re.compile(r"소용\s?없|무용지물|물거품|헛수고|실패했|효과\s?없")
# 배너 지시가 "정책 문제 겨냥"이라 정책 얘기가 없는 기사에도 규제를 끌어
# 붙인다. 10-08 철도 개통 기사(규제 언급 없음)에 "규제 속에서도"가 붙었다.
# '대책'·'정책'까지 걸었더니 10-09 공급 '방안' 기사의 멀쩡한 배너("정부 공급
# 대책 효과는?")를 버리고 잘린 기사 제목이 떴다. 낱말이 달라도 같은 뜻이라
# 규제만 본다.
_FRAME_RE = re.compile(r"규제")


# 기사가 '최고 분양가'·'1억원 가까이'처럼 꾸며 쓴 숫자를 꾸밈 없이 옮기면
# 값이 달라진다. 10-21 초안: 기사는 "최고 분양가는 8억6719만원", "1억원
# 가까이"였는데 대본은 "분양가는 8억 6719만원", 배너는 "1억 상승"이었다.
# '최대 6억원'은 대출 한도처럼 상한 자체가 뉴스라 줄여 말해도 뜻이 같다(10-01 배너
# "6억 대출 더 조이나"). 값이 부풀려지는 '최고·최저'만 본다.
_QUAL_PRE_RE = re.compile(r"최고|최저")
_APPROX_POST_RE = re.compile(r"\s?(?:원\s?)?(가까이|육박|안팎|남짓|근접)")
_APPROX_WORD_RE = re.compile(r"가까이|육박|안팎|남짓|근접|약\s|가량|정도|쯤|대(?:로|에|의|를|가|는|\s)")
_QNUM_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s?(조|억|천만|만|천|%|퍼센트|가구|세대|건|호|명|곳|배)")


def _qnum_tokens(text: str) -> list[tuple[str, str, int, int]]:
    out = []
    for m in _QNUM_RE.finditer(text or ""):
        n, u = m.group(1).replace(",", ""), m.group(2)
        if len(n) < 2 and u not in ("조", "억"):
            continue
        out.append((n, "%" if u == "퍼센트" else u, m.start(), m.end()))
    return out


def _dropped_qualifier(line: str, source: str) -> str:
    """line의 숫자가 기사에서는 늘 '최고'·'가까이' 같은 꾸밈과 함께 나오는데 line에
    그 꾸밈이 없으면 그 꾸밈 낱말을, 아니면 ""."""
    src = source or ""
    src_toks = _qnum_tokens(src)
    for n, u, _, _ in _qnum_tokens(line):
        occ = [(a, b) for sn, su, a, b in src_toks if sn == n and su == u]
        if not occ:
            continue
        pres, posts = [], []
        for a, b in occ:
            seg_start = max(src.rfind(".", 0, a), src.rfind("\n", 0, a)) + 1
            # 꾸밈말과 숫자 사이는 "최고 분양가는 "처럼 짧고 다른 숫자가 없어야 한다.
            win = src[max(seg_start, a - 12):a]
            pm = list(_QUAL_PRE_RE.finditer(win))
            pres.append(pm[-1].group(0) if pm and not re.search(r"\d", win[pm[-1].end():]) else "")
            am = _APPROX_POST_RE.match(src, b)
            posts.append(am.group(1) if am else "")
        if all(pres) and not _QUAL_PRE_RE.search(line):
            return pres[0]
        if all(posts) and not _APPROX_WORD_RE.search(line + " "):
            return posts[0]
    return ""


# 거꾸로 기사에 없는 '넘는다'를 붙이는 것. 10-26 초안: 기사는 "지난 23일 30억에
# 매매 거래됐다"였는데 대본은 "지금 30억이 넘습니다", 배너는 "지금 30억 넘는
# 이유"였다. 기사에서 그 숫자가 한 번도 '넘'·'웃돌' 같은 말과 붙지 않았으면 잡는다.
# 기사가 "70억2000만원"처럼 뒤에 자릿수를 더 붙였거나, 같은 문장에 더 큰 값이 있으면
# ("2.50% 올라 2021년 6월(2.44%) 이후 최대") 넘는다고 말해도 맞다.
# 기사 쪽 문장 경계(소수점은 뺀다). 위 _SENT_END_RE(종결어미 목록)와 다르다. 10-26에
# 같은 이름으로 넣어 미완성 끝 문장 자르기가 이것을 쓰게 됐다(10-27에 발견).
_SRC_SENT_END_RE = re.compile(r"(?<!\d)\.|\.(?!\d)|\n")
_OVER_POST_RE = re.compile(
    r"\s?(?:원\s?)?(?:이|가|을|를|은|는|도)?\s?(넘|웃돌|웃돈|웃도|상회|이상|초과|돌파)")


def _added_over(line: str, source: str) -> str:
    """line의 숫자에 '넘'·'이상' 같은 말이 붙었는데 기사에서는 그 숫자가 그런 말 없이만
    나오면 그 말을, 아니면 ""."""
    src = source or ""
    src_toks = _qnum_tokens(src)
    for n, u, _, b in _qnum_tokens(line):
        om = _OVER_POST_RE.match(line, b)
        if not om:
            continue
        occ = [(sa, sb) for sn, su, sa, sb in src_toks if sn == n and su == u]
        if not occ:
            continue
        ok = False
        for sa, sb in occ:
            if _OVER_POST_RE.match(src, sb) or re.match(r"\s?\d", src[sb:]):
                ok = True
                break
            ends = [m.end() for m in _SRC_SENT_END_RE.finditer(src)]
            lo = max([e for e in ends if e <= sa], default=0)
            hi = min([e for e in ends if e > sb], default=len(src))
            if any(su == u and float(sn) > float(n)
                   for sn, su, xa, _ in src_toks if lo <= xa < hi):
                ok = True
                break
        if not ok:
            return om.group(1)
    return ""


# 금액이 누구의 값인지 바꾼 것. 10-27 초안: 기사는 집이 없으면 "가격이 0원으로
# 집계됐다"(거주 주택 가격)였는데 대본은 "자산이 0원으로 기록된다면"으로 열었다.
# 숫자는 기사에 있어서 다른 검사를 다 통과했다. 대본에서 금액 바로 앞 주어가
# 기사에 나오는 말인데, 기사에서 그 금액 바로 앞에는 한 번도 없으면 잡는다.
# 억·만 단위가 붙으면 '원'이 없어도 금액이다("51억", "6억 9341만원").
_AMOUNT_RE = re.compile(
    r"(?<![\d,.])\d[\d,]*(?:\.\d+)?\s?"
    r"(?:(?:조|억|천만|만)(?:\s?\d[\d,]*\s?(?:억|천만|만|천))*(?:\s?원)?|천?\s?원)(?![\d])"
    r"(?!\s?(?:가구|세대|명|건|호|채|곳|개|평|㎡|배|%|좌|대))")
# 10-30 초안: "강남 집값 10억 하락". 기사에서 10억은 압구정 현대5차 한 건의 거래가
# 차이였고 상위 20% 평균값은 0.46% 올랐다. 조사 없이 바로 금액이 붙은 꼴도 주어로 본다.
_AMOUNT_SUBJ_RE = re.compile(r"([가-힣]{2,}?)(이|가|은|는|도)?\s?(?:무려\s|약\s|평균\s)?$")
# 조사 없이 붙은 말이 부사어·목적어로 끝나면 주어가 아니다("1년 6개월 만에 1억원").
AMOUNT_GEN_PAD = 10
_NOT_SUBJ_TAIL_RE = re.compile(r"(?:에|에서|로|으로|부터|까지|와|과|의|을|를|만|며|고|면|서)$")
# '지금은 15억원 이하 주택에'처럼 때를 말하는 말과 꾸밈말은 주어가 아니다.
_NOT_SUBJ = {"지금", "현재", "올해", "작년", "지난해", "내년", "당시", "이번", "최근", "이제", "앞으로",
             "지난달", "이달", "지난주", "내달", "최대", "최고", "최저", "최소", "평균", "무려",
             "각각", "모두", "기준", "가량", "이상", "이하", "미만", "초과", "에서", "부터", "까지"}


def _amount_key(text: str) -> str:
    return re.sub(r"원$", "", re.sub(r"[\s,]", "", text))


def _subject_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    flat_src = re.sub(r"\s", "", src)
    ends = [0] + [m.end() for m in _SRC_SENT_END_RE.finditer(src)]
    src_hits: dict[str, list[int]] = {}
    for m in _AMOUNT_RE.finditer(src):
        src_hits.setdefault(_amount_key(m.group(0)), []).append(m.start())
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        for m in _AMOUNT_RE.finditer(sent):
            starts = src_hits.get(_amount_key(m.group(0)))
            sm = _AMOUNT_SUBJ_RE.search(sent[:m.start()])
            if not starts or not sm:
                continue
            subj = sm.group(1)
            if not sm.group(2) and _NOT_SUBJ_TAIL_RE.search(subj):
                continue
            # 기사에 없는 주어는 다른 검사 몫이다. 여기서는 기사의 다른 값을 가리키는 말만 본다.
            if subj in _NOT_SUBJ or subj not in flat_src:
                continue
            # 기사 쪽은 그 금액이 든 문장의 앞부분과 바로 앞 문장까지 본다. 10-14 지정
            # 대본의 "84㎡ 입주권은 52억 원에서"는 기사에서 앞 문장이 입주권 얘기였다.
            # 낱말은 앞 두 글자로 본다('분양가'와 '분양 가격'). 기사가 "월 3000억원의
            # 금융 비용"처럼 '~의' 뒤에 주어를 쓰면 그 뒤 몇 글자까지 본다.
            def _window(a: int) -> str:
                prev = [e for e in ends if e <= a]
                lo = prev[-2] if len(prev) >= 2 else 0
                am = _AMOUNT_RE.match(src, a)
                hi = a
                if am and src[am.end():am.end() + 1] == "의":
                    hi = am.end() + 1 + AMOUNT_GEN_PAD
                return src[lo:hi]
            if not any(subj[:2] in _window(a) for a in starts):
                out.append((sent.strip()[:40], f"기사에서 '{m.group(0)}'은 '{subj}'의 값이 아니다"))
                break
    return out


# '두 배에 가까운'을 '두 배에 달한다'로 옮긴 것. 11-02 초안: 기사는 월세 상승률 7.68%가
# "지난해 연간 상승률(3.94%)의 두 배에 가까운 수준"이라고 했는데 대본은 "두 배에 달하죠"였다.
# 숫자 꾸밈 검사(_dropped_qualifier)는 아라비아 숫자만 봐서 '두 배'를 못 읽었다.
_MULT = r"(\d+(?:\.\d+)?|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s?배"
_MULT_APPROX_RE = re.compile(_MULT + r"(?:에|로|가|를)?\s?(가까|육박|가량|안팎|남짓|근접)")
_MULT_RE = re.compile(_MULT)
_APPROX_NEAR_RE = re.compile(r"가까|육박|가량|안팎|남짓|근접|약\s|정도|쯤|수준")


def _multiple_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    approx = {m.group(1) for m in _MULT_APPROX_RE.finditer(src)}
    plain = {m.group(1) for m in _MULT_RE.finditer(src)
             if not _MULT_APPROX_RE.match(src, m.start())}
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        for m in _MULT_RE.finditer(sent):
            k = m.group(1)
            if k not in approx or k in plain:
                continue
            around = sent[max(0, m.start() - 4):m.end() + 8]
            if not _APPROX_NEAR_RE.search(around):
                out.append((sent.strip()[:40], f"기사는 '{k} 배에 가까운'인데 대본은 꾸밈을 뺐다"))
                break
    return out


def _qualifier_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        q = _dropped_qualifier(sent, source_text)
        if q:
            out.append((sent.strip()[:40], f"기사는 숫자에 '{q}'를 붙였는데 대본은 뺐다"))
            continue
        o = _added_over(sent, source_text)
        if o:
            out.append((sent.strip()[:40], f"기사에 없는 '{o}'를 숫자에 붙였다"))
    return out + _multiple_problems(script, source_text)


def _soften_verdict(line: str, source: str) -> str | None:
    """기사에 없는 단정 판정을 물음으로 바꾼다. 못 바꾸면 None."""
    if _dropped_qualifier(line, source) or _added_over(line, source):
        return None
    src = re.sub(r"\s+", "", source or "")
    for rx, q in _VERDICT_Q:
        m = rx.search(line)
        if m and re.sub(r"\s+", "", m.group(0))[:2] not in src:
            return (line[:m.start()] + q).strip()
    m = _VERDICT_DROP_RE.search(line) or _HYPE_RE.search(line) or _FRAME_RE.search(line)
    if m and re.sub(r"\s+", "", m.group(0)) not in src:
        return None
    return line


def _headline_title(t: str, limit: int = 38) -> str:
    """기사 헤드라인을 영상 제목으로 쓸 때 다듬는다.

    09-26 실측: "…생애최초 매수 43% 급증[벼랑 끝 세입자③]"을 38자에서 잘라
    "…급증[벼랑 끝 세입자"로 올라갔다. 연재 꼬리표는 떼고, 그래도 길면
    낱말 경계에서 자른다.
    """
    t = re.sub(r"\[[^\]]*\]|【[^】]*】", " ", t or "")
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) <= limit:
        return t
    # '…'로 이은 헤드라인은 앞 토막부터 들어가는 데까지만 쓴다. 12-24 초안: "주산연, 내년 서울 집값
    # '상저하고' 전망…고금리에 꺾였다 전세난에 반등"을 낱말 경계에서 잘라 "…전세난에"로 끝났다.
    parts = [p for p in re.split(r"\s*(?:…|\.{3})\s*", t) if p]
    if len(parts) > 1 and len(parts[0]) <= limit:
        acc = parts[0]
        for p in parts[1:]:
            if len(acc) + 1 + len(p) > limit:
                break
            acc = f"{acc}…{p}"
        if len(acc) >= limit * 0.4:
            return acc
    cut = t[:limit]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp >= limit * 0.6 else cut).rstrip(" …·,")


def _fake_quotes(text: str, source_text: str) -> list[str]:
    """따옴표 안 내용 중 기사에 없는 것들을 돌려준다."""
    hay = _norm_quote(source_text)
    bad: list[str] = []
    for m in _QUOTE_SPAN_RE.finditer(text or ""):
        span = next((g for g in m.groups() if g), "")
        n = _norm_quote(span)
        # 짧아도 "~산다", "~했다"로 끝나는 따옴표는 남의 말을 옮긴 문장이다. 11-05 초안:
        # 기사는 중개업소 대표의 "전세 매물이 없으니 대출받는 김에 조금 더 보태서 매매하는
        # 사람이 많다"였는데 대본은 '전세 없어 대출받아 산다'였다(정규화 11자라 문턱 아래).
        sentence_like = len(n) >= QUOTE_SENT_MIN and re.search(r"[다요죠]$", n)
        if (len(n) < QUOTE_CHECK_MIN and not sentence_like) or n in hay:
            continue
        if span not in bad:
            bad.append(span)
    return bad



def _fix_quoted_names(text: str, source_text: str) -> tuple[str, list[str]]:
    """짧은 따옴표 속 고유명이 기사 표기와 다르면 기사 표기로 되돌린다.

    2026-09-26 실측: 기사는 '힐스테이트 과천 중앙', 대본은 과천 '힐스테이트
    중앙'. 지역명을 따옴표 밖으로 빼면서 단지명이 바뀌었다. 짧은 따옴표는
    강조로 보고 인용 검사를 안 하므로(QUOTE_CHECK_MIN) 그대로 나갔다.
    대본 쪽 낱말이 전부 기사의 어느 따옴표 안에 들어 있을 때만 바꾼다.
    """
    hay = _norm_quote(source_text)
    src_spans = []
    for m in _QUOTE_SPAN_RE.finditer(source_text or ""):
        sp = next((g for g in m.groups() if g), "")
        if sp.strip() and len(sp) <= 40:
            src_spans.append(sp.strip())
    fixes: list[str] = []

    def repl(m):
        span = next((g for g in m.groups() if g), "")
        n = _norm_quote(span)
        words = span.split()
        if not n or len(n) >= QUOTE_CHECK_MIN or n in hay or len(words) < 2:
            return m.group(0)
        for sp in src_spans:
            sw = sp.split()
            if len(sw) > len(words) and all(w in sw for w in words):
                fixes.append(f"{span} 대신 {sp}")
                return m.group(0).replace(span, sp)
        return m.group(0)

    out = _QUOTE_SPAN_RE.sub(repl, text or "")
    # 따옴표 밖으로 뺐던 지역명이 이제 따옴표 안에도 있으면 밖의 것을 지운다.
    for f in fixes:
        sp = f.split(" 대신 ", 1)[1]
        out = re.sub(r"(\S+)\s+(['\"“‘])" + re.escape(sp),
                     lambda mm: (mm.group(2) + sp) if mm.group(1) in sp.split() else mm.group(0),
                     out)
    return out, fixes

# 퍼센트는 분모가 있어야 뜻이 생긴다. 모델은 개별 수치는 잘 옮기고
# 수치 사이의 '관계'를 자주 뒤집는다.
#
# 2026-09-22 실측: 기사는 "향후 5년간 공급되는 임대 성격의 공적주택은
# 94만5000가구다 … 전체 공적주택 118만8000가구의 79.5%에 달한다"고 썼다.
# 대본은 "공적주택 94만 5천 가구 … 이 중 무려 79.5%가 임대주택"이라고
# 했다. 부분과 전체를 맞바꾼 것이다. 두 숫자 다 기사에 있으니 수치 검증
# 으로는 안 걸리고, 따옴표도 없으니 인용 검사로도 안 걸린다.
#
# 그래서 퍼센트 옆에 붙은 규모를 본다. 대본이 어떤 퍼센트 옆에 규모를
# 적었다면, 기사에서 같은 퍼센트 옆에도 그 규모가 있어야 한다.
_PCT_RE = re.compile(r"\d+(?:\.\d+)?\s?%")
_SRC_PCT_RE = re.compile(r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)\s?%")
# 퍼센트 바로 뒤의 말. 기사의 "~의 44.3%에 불과"(비중)와 대본의 "44.3% 줄어"(감소 폭)를 가른다.
_PCT_SHARE_RE = re.compile(r"\s?(?:에\s?불과|수준|에\s?그[쳤친치]|에\s?머[물무])")
_PCT_DROP_RE = re.compile(r"\s?(?:가|이|나|로|까지)?\s?(?:줄|감소|급감|하락|떨어|축소|낮아)")
_MAG_RE = re.compile(r"\d[\d,\.]*\s?(?:억|만|천)\s?\d*(?:천)?")
_KOR_UNIT = {"억": 100_000_000, "만": 10_000, "천": 1_000}

# 이보다 작은 값은 비교하지 않는다. "10%", "2년" 같은 것이 섞여 들어와
# 우연히 안 맞는 일이 생긴다.
MAG_COMPARE_MIN = 10_000


def _kor_num(tok: str) -> float | None:
    """'94만5000', '94만 5천'을 같은 수로 읽는다."""
    t = re.sub(r"[,\s]", "", tok)
    total, cur, seen = 0.0, "", False
    for c in t:
        if c.isdigit() or c == ".":
            cur += c
        elif c in _KOR_UNIT:
            total += (float(cur) if cur else 1.0) * _KOR_UNIT[c]
            cur, seen = "", True
        else:
            break
    if cur:
        total += float(cur)          # '94만5000'의 뒤 5000
        seen = True
    return total if seen else None


# 위 _SENT_END_RE(종결어미 목록)와 다른 것이다. 10-01에 같은 이름으로 넣어 미완성 끝 문장
# 자르기가 이 정규식을 쓰고 있었다(10-14에 발견).
_SENT_STOP_RE = re.compile(r"(?<=[다요죠])[.!?]+(?!\d)")
# 검사용 문장 나누기. '다·요·죠'로 끝나지 않는 토막 문장("…주원인이라는 지적.",
# "시장 왜곡 심화!")도 따로 본다. 10-03 재생성본이 이런 토막으로 써서 앞뒤
# 문장과 한 덩어리로 묶였고, 남의 말·과장 검사를 다 빠져나갔다.
_CHECK_SPLIT_RE = re.compile(r"(?<=[다요죠])[.!?]+(?!\d)|[.!?]+(?=\s|$)")
# 앞 문장의 규모를 받는 말. "94만 가구를 공급합니다. 이 중 79.5%가 …"
_TAKE_PREV_RE = re.compile(r"\s*(?:이 중|이중|이 가운데|그중|그 중|이 가구|이 물량)")


def _sentence_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """start~end가 들어 있는 문장의 범위. '이 중'으로 시작하면 앞 문장까지."""
    bounds = [0] + [b.end() for b in _SENT_STOP_RE.finditer(text)] + [len(text)]
    lo = max(b for b in bounds if b <= start)
    hi = min((b for b in bounds if b >= end), default=len(text))
    if _TAKE_PREV_RE.match(text, lo):
        prev = [b for b in bounds if b < lo]
        lo = prev[-1] if prev else 0
    return lo, hi


def _mags_near(text: str, start: int, end: int, pad: int) -> set[float]:
    win = text[max(0, start - pad):end + pad]
    out = set()
    for m in _MAG_RE.finditer(win):
        v = _kor_num(m.group(0))
        if v and v >= MAG_COMPARE_MIN:
            out.add(v)
    return out


# 퍼센트가 기사에 있고 옆 규모도 맞는데, '무엇에 대한 퍼센트인지'가 틀리는
# 경우가 남는다.
#
# 2026-09-23 실측: 기사는 "월세 역시 5% 이상 상승이 48%(24명)"라고 썼다.
# 대본은 "설문 응답자의 48%는 전세시장 불안이 매매 수요를 자극할 것으로
# 내다봤습니다"라고 했다. 48%는 기사에 있고 옆에 규모도 없으니 앞의 두
# 검사를 다 통과한다. 숫자만 진짜고 그 숫자가 가리키는 사실이 다르다.
#
# 그래서 문맥을 본다. 대본이 그 퍼센트 주변에 쓴 낱말이 기사의 같은 퍼센트
# 주변에도 나와야 한다. 조사가 붙어 문자열이 어긋나므로 어간 2~4글자로
# 비교하고, 어디에나 나오는 낱말(상승·응답자·기준 등)은 빼고 센다.
_CTX_STOP = {
    # 어느 기사에나 나오는 말. 이것만 겹쳐서는 같은 사실이라고 볼 수 없다.
    "상승", "증가", "감소", "하락", "기록", "전망", "예상", "응답", "조사", "설문",
    "이상", "이하", "가운", "기준", "전체", "비율", "수준", "대비", "정도", "올해",
    "내년", "지난", "최근", "것으", "것이", "것은", "것도", "하는", "하고", "이라",
    "라고", "대해", "보다", "통해", "위해", "따르", "이번", "나타", "밝혔", "했다",
    "있다", "된다", "됐다", "이다", "이며", "으로", "에서", "에게", "이나", "만큼",
    "때문", "다는", "다고", "내다", "봤다", "꼽았", "답했", "말했", "예측", "분석",
    "지적", "관측", "평가", "달했", "넘었", "높았", "낮았", "이어", "실제", "각각",
    "모두",
}
# 실측 10건으로 문턱을 정했다. 오귀속 1건이 0개, 정상 9건이 1~9개였다.
# 최소가 1개라 '하나도 안 겹칠 때만' 잡는다. 이 문턱을 2로 올리면
# 정상인 기부채납 인용(공통어 1개)이 걸린다.
CTX_MIN_SHARED = 1
CTX_PAD_SCRIPT = 40
CTX_PAD_SOURCE = 60


# 검사가 '지금'으로 쓰는 시각. 지정 대본 회귀 검사(scripts/check_corpus.py)는 대본마다 그 대본을
# 쓴 날로 묶는다. 12-01에 돌리자 11월 대본의 '이달'이 지난달 기사로 잡혀 새 지적처럼 보였다.
_NOW_OVERRIDE: datetime | None = None


def _now_kst() -> datetime:
    return _NOW_OVERRIDE or datetime.now(timezone(timedelta(hours=9)))


def _stems(text: str) -> set[str]:
    """한글 낱말의 앞 2글자. 조사·어미가 달라도 같은 말로 본다."""
    return {w[:2] for w in re.findall(r"[가-힣]{2,}", text or "")} - _CTX_STOP


def _pct_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    """(대본에 있는 퍼센트 표기, 문제 사유). 표기는 문장 삭제용 바늘로도 쓴다."""
    src = re.sub(r"\s+", " ", source_text or "")
    out: list[tuple[str, str]] = []
    for m in _PCT_RE.finditer(script or ""):
        raw = m.group(0)
        pct = raw.replace(" ", "")
        # 같은 값인지로 찾는다. 글자로 찾으면 기사의 "8.0%"를 대본의 "8%"가
        # 못 찾고(09-29 초안이 멀쩡한 두 문장을 잃고 35초가 됐다), 반대로
        # "18%" 안의 "8%"는 찾은 것으로 친다.
        want = float(pct[:-1])
        hits = [h for h in _SRC_PCT_RE.finditer(src)
                if abs(float(h.group(1).replace(",", "")) - want) < 1e-9]
        if not hits:
            out.append((raw, f"{pct}는 기사에 없는 수치다"))
            continue
        # 비중을 감소 폭으로 읽은 경우. 10-05 초안: 기사는 "2년간 입주 물량은
        # 직전 2년간 전망치의 44.3%에 불과하다"(55.7% 감소)였는데 대본은
        # "44.3% 줄어듭니다"라고 했다. 숫자도 문맥 낱말도 맞아 다른 검사를 다 통과했다.
        if (_PCT_DROP_RE.match(script, m.end())
                and all(_PCT_SHARE_RE.match(src, h.end()) for h in hits)):
            out.append((raw, f"{pct}는 기사에서 '~의 {pct}'(비중)인데 그만큼 줄었다고 했다"))
            continue
        # 문맥: 대본이 이 퍼센트 옆에 쓴 낱말이 기사의 같은 자리에도 있는가
        src_stems: set[str] = set()
        for h in hits:
            src_stems |= _stems(src[max(0, h.start() - CTX_PAD_SOURCE):h.end() + CTX_PAD_SOURCE])
        my_stems = _stems(script[max(0, m.start() - CTX_PAD_SCRIPT):m.end() + CTX_PAD_SCRIPT])
        if my_stems and len(my_stems & src_stems) < CTX_MIN_SHARED:
            out.append((raw, f"{pct}가 기사에서 가리키는 사실과 대본의 설명이 다르다"))
            continue

        # 대본 쪽은 같은 문장 안에서만 본다. 09-27 지정 대본에서 앞 문장의
        # "5050만원"이 "일반분양 비중은 2023년 38%"의 분모로 잡혔다.
        lo, hi = _sentence_bounds(script, m.start(), m.end())
        mine = _mags_near(script[lo:hi], m.start() - lo, m.end() - lo, 60)
        if not mine:
            continue                  # 규모를 안 붙였으면 관계 주장도 없다
        theirs: set[float] = set()
        for h in hits:
            theirs |= _mags_near(src, h.start(), h.end(), 80)
        if theirs and not (mine & theirs):
            out.append((raw, f"{pct} 옆에 붙인 규모가 기사의 분모와 다르다"))
    return out

# 대본이 부른 정치 주체가 기사에 있어야 한다.
#
# 2026-09-24 실측: 기사는 서울시가 추진하는 재건축·재개발 공공임대 계획이었다
# ("서울시는 서민 주거복지의 핵심 수단으로 정비사업 속도를 높인다"). 대본은
# 마지막에 "이재명 정부 정책이 의도와 달리 시장 왜곡을 낳는 건 아닌지"라고
# 맺었다. 시 정책을 중앙정부 책임으로 돌린 것이다.
#
# 원인은 프롬프트다. 규칙 8·9가 정부 정책 비판을 기조로 못 박아 두니, 기사
# 주체가 지자체여도 모델이 중앙정부를 끌어온다. 규칙 11(귀속 정확성)이
# 있었지만 막지 못했다. 그래서 검사로 막는다. 사람 이름이 들어간 주체는
# 기사에 그 이름이 있을 때만 쓸 수 있다.
_ACTORS = ["이재명", "윤석열", "문재인", "박근혜", "이명박", "오세훈", "김동연",
           "유정복", "박형준", "김문수", "한덕수", "이낙연"]


# 퍼센트가 아닌 수치(원·가구·개월)의 관계.
#
# 2026-09-25 실측: 기사는 "1년 전(144만원)보다는 약 14% 상승했다"와 "10만원
# 오르는 데 소요되는 기간도 9개월에서 6개월로 짧아졌다"를 썼고, 부제에
# "7개월 만 14만원↑"이 있었다. 대본은 "1년 전보다 14만원 넘게 올랐다",
# "7개월 만에 10만원 이상 오르던 속도가 빨라졌다"고 했다. 숫자는 전부 기사에
# 있다. 서로 다른 문장의 숫자를 한 문장에 섞었을 뿐이다. 따옴표도 퍼센트도
# 아니라 앞의 검사들을 다 통과한다.
#
# 그래서 짝을 본다. 대본의 한 문장에 수량 둘이 같이 나오면, 기사에서도 두
# 수량이 같은 문장이나 바로 옆 문장에 같이 나와야 한다. "1년 전·전년·지난해·작년"은
# 같은 말로 본다. 기사에 없는 수량은 이 검사가 따지지 않는다(퍼센트 검사 몫).
# 실측 확인: 오늘 오류 2건을 잡고, 승인됐던 대본 4편(광명·전세 편법·9/23·
# 한국경제)의 정상 수치 짝은 모두 통과했다.
_QTY_UNIT = {"%p": "pp", "%포인트": "pp", "퍼센트포인트": "pp", "%": "pct", "퍼센트": "pct",
             "원": "won", "가구": "cnt", "세대": "cnt", "호": "cnt", "건": "cnt", "명": "cnt",
             "개월": "mon", "주": "wk", "배": "x"}
_QTY_RE = re.compile(
    r"(\d[\d,\.]*(?:\s?(?:억|만|천)\s?\d*(?:천)?)*)\s?"
    r"(%\s?p(?![a-z])|%\s?포인트|퍼센트\s?포인트|%|퍼센트|원|가구|세대|호(?!선)|건|명|개월|주(?!택|년|간)|배)")
_YOY_RE = re.compile(r"1년\s?(?:전|새|만에)|전년|지난해|작년")
# 기사를 문장 단위로 자른다. 부제는 말줄임표·화살표로 이어 붙어 있는 경우가 많다.
_SEG_SPLIT_RE = re.compile(r"(?<=다)\.\s*|[…↑↓\n]+|(?<=[.?!])\s+(?=\S)")


def _qtys(text: str) -> list[tuple[tuple, int, int, str]]:
    """(정규화 키, 시작, 끝, 원문). 키는 (값, 단위군) 또는 ('YOY', 't')."""
    out = []
    for m in _QTY_RE.finditer(text or ""):
        v = _kor_num(m.group(1))
        if v is None:
            continue
        # '하위 20%'는 무리의 이름이지 잰 값이 아니다. 10-27 초안: 기사의 "자산 1분위 중
        # 거주 주택을 보유한 비율은 6.6%"를 "하위 20% 가운데 … 6.6%"로 옮긴 문장이
        # 짝 검사에 걸려 지워졌다.
        if re.search(r"(?:상위|하위)\s?$", (text or "")[max(0, m.start() - 4):m.start()]):
            continue
        # 기사는 "0.25% 포인트"처럼 띄어 쓰기도 한다. 09-29 재생성본에서
        # 대본의 "0.25%포인트"(pp)와 기사의 "0.25% 포인트"(pct로 읽힘)가
        # 짝을 못 찾아, 기사 한 문장에 같이 있던 핵심 문장이 버려졌다.
        unit = _QTY_UNIT[re.sub(r"\s", "", m.group(2))]
        out.append(((round(v, 4), unit), m.start(), m.end(), m.group(0)))
    for m in _YOY_RE.finditer(text or ""):
        out.append((("YOY", "t"), m.start(), m.end(), m.group(0)))
    return out


def _pair_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    """(문장 삭제용 바늘, 사유). 한 문장의 수량 짝이 기사에서 떨어져 있으면 잡는다.

    '가까이'는 글자 수가 아니라 문장으로 잰다. 기사의 같은 문장이나 바로 옆
    문장에 둘이 같이 있어야 한다. 글자 수 창(150자)으로 재 봤더니 부제 묶음처럼
    짧은 줄이 몰린 곳에서 서로 무관한 숫자가 창 안에 같이 들어와 짝으로
    인정됐다. 바로 옆 문장까지는 허용한다. "지난달 164만1000원으로 0.91%
    올랐다. 1년 전(144만원)보다는 약 14% 상승했다"를 한 문장으로 요약하는
    것은 정상이기 때문이다.
    """
    segs = [x for x in _SEG_SPLIT_RE.split(source_text or "") if x.strip()]
    seg_keys = [{k for k, _, _, _ in _qtys(sg)} for sg in segs]
    known = set().union(*seg_keys) if seg_keys else set()

    def together(a, b) -> bool:
        for i, ks in enumerate(seg_keys):
            if a not in ks:
                continue
            for j in range(max(0, i - 1), min(len(segs), i + 2)):
                if b in seg_keys[j]:
                    return True
            # 사이에 숫자 없는 문장 하나만 끼면 같은 대비다. 11-05 초안: 기사는 "매매 매물은
            # … 31.8% 늘었다. 반면 전세 매물은 매매 대비 증가세가 더디다. 전세 매물은 …
            # 7.8% 증가했다"였는데 두 숫자를 한 문장에 묶은 대본이 지워져 핵심 대비가 빠졌다.
            for j in (i - 2, i + 2):
                if 0 <= j < len(segs) and b in seg_keys[j] and not seg_keys[(i + j) // 2]:
                    return True
        return False

    out: list[tuple[str, str]] = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        toks: dict = {}
        for key, _, _, raw in _qtys(sent):
            if key in known:
                toks.setdefault(key, raw)
        keys = list(toks)
        hit = None
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                if not together(a, b):
                    hit = f"'{toks[a]}'와 '{toks[b]}'는 기사에서 서로 다른 문장의 수치다"
                    break
            if hit:
                break
        if hit:
            out.append((sent[:40], hit))
    return out


def _unsourced_actors(text: str, source_text: str) -> list[str]:
    """대본에는 있는데 기사에는 없는 정치인 이름."""
    return [a for a in _ACTORS if a in (text or "") and a not in (source_text or "")]

# 정책을 원인으로 못 박는 문장.
#
# 2026-09-26 실측: 기사는 "대출 한도가 줄어든 가운데 서울 아파트값은 최장기간
# 오름세"라고 두 사실을 나란히 썼다. 대본은 "대출 규제가 아파트값 폭등을
# 낳고"라고 인과로 묶었다. 규칙 8의 나쁜 예("임대차법이 전세난을 부른 역설적
# 결과입니다")와 같은 꼴인데 프롬프트로는 안 막혔다. 숫자가 없어서 앞의 검사도
# 다 통과한다.
#
# 규칙 16이 허용하는 두 형식은 그대로 둔다. 진행자 본인의 읽기("저는 ~로
# 봅니다", "~로 읽힙니다")는 통과시키고, 남의 말("~라는 지적이 나옵니다")은
# 기사에 그 말(지적·분석·전문가 …)이 있을 때만 통과시킨다. 단정형은 기사의
# 한 문장(또는 옆 문장)에 같은 정책어가 있고 대본 문장과 낱말이 둘 이상
# 겹칠 때만 통과시킨다. "대출 규제 때문에 자금 부담이 커졌다"처럼 기사를
# 그대로 요약한 인과는 그렇게 살아남는다.
_POLICY_RE = re.compile(
    r"규제|정책|대책|임대차\s?[3삼]?\s?법|토허(?:제|구역)|토지거래허가|중과|세금|보유세|"
    r"양도세|종부세|취득세|대출\s?(?:한도|문턱|제한)|DSR|LTV|분양가\s?상한제|"
    r"공급\s?억제|정부")
_CAUSE_RE = re.compile(
    r"낳|부른|불러|초래|촉발|부추|밀어\s?올|끌어\s?올|밀어낸|내몰|역설|역효과|역풍|"
    r"부작용|탓|때문|결과입니다|여파|"
    # 10-26 초안: "정부 규제로 인한 공급 부족 우려가 새 아파트 희소 가치를 치솟게
    # 한 거죠". 기사는 '공급 부족 우려'만 썼고 정부도 규제도 없었는데 '인한'이 빠져 통과했다.
    r"으?로\s?인(?:한|해)|"
    # 11-01 초안: "전세사기 불안, 임대차법 등 정책이 월세 전환을 가속했습니다". 기사는 전세사기
    # 우려·1인 가구 증가·임대인 수익 추구를 들었고 임대차법도 정책도 없었다.
    r"가속|부채질|앞당|촉진|"
    # 10-15 초안: "정부 정책은 시장을 왜곡하고 서민 주거비 부담만 가중시킵니다". 기사에는
    # 정부 정책 평가가 없었는데, 뒤에 붙는 정부명 표기가 "이재명 정부"로 바꿔 내보냈다.
    r"왜곡|가중|"
    # 10-04 초안: "대출 한도 6억 원 정책도 일부 전세 수요를 매매로 전환시켰다는
    # 분석". 기사는 '대출 여건과 전세가 상승'을 들었고 '정책'이라는 말이 없었다.
    r"전환시")
# 인과 낱말 없이 원인을 대는 꼴("~하면서 … 현상을 보여줍니다", "~의 영향").
# 10-02 초안: "…대출 규제, 공급 부족 정책들이 내 집 마련을 어렵게 만들었다고
# 읽힙니다". 기사(박람회 단지 소개)에는 정책 얘기가 없었다.
_EXPLAIN_RE = re.compile(r"억제|하면서|보여\s?줍|영향|원인|배경|덕분|결과|만들었|만들어")
_HOST_READ_RE = re.compile(
    r"저는|제\s?눈에|봅니다|보입니다|읽힙니다|가능성|아닐까|아닌지|듯합니다|수 있습니다")
_ATTRIB_RE = re.compile(
    r"(지적|분석|시각|목소리|비판|전문가|업계|평가|관측|우려)"
    # 10-03 재생성본: "…현금 부자에게만 유리하다는 지적입니다". 기사에 '지적'도
    # '현금 부자'도 없었다. '~라는 지적입니다/분석입니다' 꼴을 더한다.
    r"(?:이|가|은|는|도|들|에서는|까지|조차|마저|입니다|이에요|이죠|이다|\s*$)")
# 여러 사람이 지적한다는 꼴("~라는 지적이 컸습니다"). 기사에 한 사람의 말만 있으면
# 여론처럼 키운 것이다. 10-10 초안: 기사는 장관이 "건설 금융이 걸림돌이 되지 않도록"
# 당부했다고 썼는데 대본은 "건설 금융 걸림돌부터 없애야 한다는 지적이 컸습니다"였다.
_CROWD_RE = re.compile(
    r"(지적|비판|우려|목소리|불만)(?:이|가|도)\s?(?:컸|크|많|잇따|쏟아|높|거세|커지|나오|나왔|나옵|나온|나와|제기)")
# "지적이 나옵니다"처럼 크기를 키우지 않는 꼴. 기사가 같은 낱말로 남의 말을 전했으면
# ("~할 수 있다는 지적이다", "~라는 우려도 있다") 그대로 옮긴 것이다. 11-10 기사의
# "신규 공급을 제약할 수 있다는 지적이다"를 "…지적이 나옵니다"로 옮긴 문장이 지워졌다.
# 프롬프트 규칙 8·16이 권하는 꼴이 바로 이것이라, 잡으면 고쳐 쓸 길이 없다.
# "쏟아진다·거세다·잇따른다"처럼 크기를 말하는 꼴은 기사에도 그런 말이 있어야 한다.
_CROWD_MILD_RE = re.compile(r"(?:나오|나왔|나옵|나온|나와|제기)$")


def _mild_crowd_in_source(cm: re.Match, src: str) -> bool:
    if not _CROWD_MILD_RE.search(cm.group(0)):
        return False
    noun = cm.group(1)
    return bool(re.search(
        rf"(?:다는|라는)\s?{noun}|(?<![가-힣]){noun}(?:이다|이었다|도\s?있|이\s?있)", src))


_HEARSAY_RE = re.compile(r"다는\s?(지적|비판|우려|목소리|분석|평가|관측)")


# 기사가 같은 내용을 "~것으로 분석된다"처럼 동사로 남의 말임을 밝혔으면 "~다는 분석"으로 옮겨도
# 맞다. 11-30 초안: 기사의 "실거주 의무가 적용된 영향이 큰 것으로 분석된다"를 옮긴 문장이 '기사에
# 없는 ~다는 분석'으로 지워졌다. 그 동사가 든 기사 문장과 낱말이 둘 이상 겹쳐야 한다(10-10처럼
# 기사 다른 곳의 '지적했다'로 없는 지적을 통과시키지 않게).
def _said_backed(noun: str, sent: str, segs: list[str]) -> bool:
    verb = re.compile(noun + r"(?:된다|됐다|했다|되고|하고|되며|하며|된\s|한\s)")
    mine = _stems(sent) - {noun[:2]}
    return any(verb.search(x) and len(mine & _stems(x)) >= 2 for x in segs)
_POLICY_STEMS = {"규제", "정책", "대책", "정부", "세금", "대출", "임대", "중과"}
# 진행자 말로 맺는 원인 설명("~한 것이죠", "~때문입니다"). 기사가 그 내용을
# 누군가의 분석으로만 썼으면 사실처럼 맺지 않는다. 10-04 초안: 기사는 너나위가
# "입주 물량 감소와 서울 전세난에 따른 수요 이동"을 원인으로 '지적했다'고 썼는데,
# 대본은 "서울 수요가 인접 지역으로 밀려온 것이죠"로 원인 하나만 단정했다.
# '~할 것입니다'(전망·권유)는 맺음이 아니므로 앞 글자가 ㄹ받침이면 뺀다.
_CONCLUDE_RE = re.compile(
    r"([가-힣])\s?(?:(?:것|셈)(?:이죠|입니다|이에요)|거(?:죠|예요|에요))|(?:때문|탓|결과)(?:이죠|입니다|이에요)")
_SAID_RE = re.compile(r"지적|분석|설명|말했|밝혔|전망|꼽았|봤다|강조|주장|진단|평가")
CONCLUDE_MIN_SHARED = 3


def _rieul_final(ch: str) -> bool:
    o = ord(ch) - 0xAC00
    return 0 <= o < 11172 and o % 28 == 8
CAUSE_MIN_SHARED = 2
_EFFECT_RE = re.compile(
    r"키우|키울|키운|키워|부추|집중시|쏠리게|자극|왜곡|부풀|끌어\s?올|밀어\s?올|억누|"
    r"위축시|얼어붙게|불러올|불러온|낳|부작용")
# 깎아내리는 평가어. 진행자 말로는 쓸 수 있지만, 남의 지적·분석으로 옮길
# 때는 기사에 그 말이 있어야 한다. 09-28 초안: 기사의 "수급 불안 해소에
# 한계가 있다는 지적"을 "찔끔 풀어주는 방식으로는 … 어렵다는 지적"으로 옮겼다.
_LOADED_RE = re.compile(
    r"찔끔|땜질|졸속|무리수|헛발질|뒷북|탁상|반쪽|생색|꼼수|무용지물|헛구호|"
    r"말뿐|보여주기|미봉책|속\s?빈|엉터리|주먹구구|오락가락|"
    # 같은 날: 기사의 '금융 여건 제약'을 '과도한 대출 규제'로 옮긴 분석.
    r"과도한|무리한|현금\s?부자")


# 같은 제도를 줄여 부르는 말. 11-30 초안: 기사는 "서울 전체가 토허구역으로 묶이며 실거주 의무가
# 적용된 영향"이라고 썼는데 대본의 '토지거래허가구역'이 기사에 없는 정책으로 잡혀 지워졌다.
_POLICY_ALIAS = {"토지거래허가": ("토허",), "토허제": ("토지거래허가", "토허"), "토허구역": ("토지거래허가", "토허")}


def _policy_in_source(word: str, flat_src: str) -> bool:
    w = re.sub(r"\s", "", word)
    return w in flat_src or any(a in flat_src for a in _POLICY_ALIAS.get(w, ()))


def _causal_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    """(문장 삭제용 바늘, 사유). 기사에 없는 정책 인과 단정과 없는 지적을 잡는다."""
    src = source_text or ""
    flat_src = re.sub(r"\s", "", src)
    segs = [x for x in _SEG_SPLIT_RE.split(src) if x.strip()]
    windows = [" ".join(segs[i:i + 2]) for i in range(len(segs))]
    out: list[tuple[str, str]] = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not sent:
            continue
        needle = sent[:40]
        am = _ATTRIB_RE.search(sent)
        # 낱말 앞머리로만 찾는다. 09-26 재생성본에서 기사의 '국지적'이
        # '지적'으로 잡혀, 기사에 없는 "임대차법 … 결과라는 지적"이 통과했다.
        # '업계'는 '중개업계·건설업계'처럼 붙여 쓴다. 12-29 기사의 "부동산 중개업계는 …로 보고 있다"를
        # 옮긴 문장이 '업계'가 없다고 지워졌다.
        head = r"" if am and am.group(1) == "업계" else r"(?<![가-힣])"
        if am and not re.search(head + am.group(1), src):
            out.append((needle, f"남의 말로 옮겼는데 기사에 '{am.group(1)}' 표현이 없다"))
            continue
        cm = _CROWD_RE.search(sent)
        if cm and not _CROWD_RE.search(src) and not _mild_crowd_in_source(cm, src):
            out.append((needle, f"기사에 없는 여론으로 키웠다('{cm.group(0)}')"))
            continue
        # "~다는 지적에"처럼 내용을 남의 지적으로 옮긴 꼴. 기사에 '지적했다'만
        # 있으면 통과하던 구멍이다(10-10 재생성본: "실수요자 피해가 컸다는 지적에").
        # 기사 쪽은 '라는'도 같은 꼴이다. 10-26 초안: 기사의 "재현되는 것은 아니라는
        # 지적도 나온다"를 옮긴 "재현되진 않는다는 지적"이 기사에 없는 지적으로 잡혔다.
        hm = _HEARSAY_RE.search(sent)
        if hm and not re.search(r"[다라]는\s?" + hm.group(1), src) and not _said_backed(hm.group(1), sent, segs):
            out.append((needle, f"기사에 없는 '~다는 {hm.group(1)}'"))
            continue
        # 진행자 말도 같다. 10-20 초안이 "규제를 풀었다 다시 묶는 땜질 정책이
        # 시장을 흔들었습니다"로 열었다. 기사(서울시 국감)는 여야 공방이었고
        # '땜질'이라는 말은 어느 쪽에도 없었다.
        lm = _LOADED_RE.search(sent)
        if lm and re.sub(r"\s", "", lm.group(0)) not in flat_src:
            who = "남의 말에" if am else "진행자 말에"
            out.append((needle, f"{who} 기사에 없는 평가어 '{lm.group(0)}'"))
            continue
        # 진행자 본인의 읽기만 인과 검사를 면한다. 남의 말로 옮긴 인과는
        # 기사에 그 말이 있더라도 내용까지 기사에 있어야 한다.
        # 기사에 아예 없는 정책을 원인으로 대는 문장. 해석("읽힙니다")이든
        # 단정이든 같다. 10-01 초안: 기사는 "신규 공급이 줄어든 영향"이라고만
        # 했는데 "공급 억제 정책과 인허가 지연이 부른 결과로 읽힙니다"가
        # '읽힙니다' 덕에 통과했고, 고친 뒤 재생성본은 "부동산 정책이 공급을
        # 억제하면서 … 현상을 보여줍니다"로 인과 낱말만 피해 갔다.
        if _CAUSE_RE.search(sent) or _EXPLAIN_RE.search(sent):
            miss = [m.group(0) for m in _POLICY_RE.finditer(sent)
                    if not _policy_in_source(m.group(0), flat_src)]
            if miss:
                out.append((needle, f"기사에 없는 정책을 원인으로 댔다: '{miss[0]}'"))
                continue
        if not am and _HOST_READ_RE.search(sent):
            # 진행자 해석이라도 정책이 무엇을 '키운다·부추긴다'는 효과 주장은
            # 기사에 그런 말이 있어야 한다. 10-22 초안: 청약·정책대출을 활용하라는
            # 기사에 "이 정책은 특정 단지에 수요를 집중시켜 … 기대감만 키울 수
            # 있다고 읽힙니다"가 붙었다.
            pm2, em = _POLICY_RE.search(sent), _EFFECT_RE.search(sent)
            if pm2 and em and not any(_POLICY_RE.search(w) and _EFFECT_RE.search(w) for w in windows):
                out.append((needle, f"진행자 해석으로 기사에 없는 정책 효과를 말했다('{em.group(0)}')"))
            continue
        cc = None if am else _CONCLUDE_RE.search(sent)
        if cc and not (cc.group(1) and _rieul_final(cc.group(1))):
            mine = _stems(sent)
            backs = [x for x in segs if len(mine & _stems(x)) >= CONCLUDE_MIN_SHARED]
            if backs and all(_SAID_RE.search(x) for x in backs):
                out.append((needle, "기사에서는 남의 분석인데 사실처럼 맺었다"))
                continue
        pm, cm = _POLICY_RE.search(sent), _CAUSE_RE.search(sent)
        if not (pm and cm):
            continue
        mine = _stems(sent) - _POLICY_STEMS
        backed = any(
            _POLICY_RE.search(w) and len(mine & (_stems(w) - _POLICY_STEMS)) >= CAUSE_MIN_SHARED
            for w in windows)
        if not backed:
            out.append((needle, f"'{pm.group(0)}' 인과 단정: 기사는 그렇게 묶지 않았다"))
    return out


# 폭로형 단정. 진행자 말이라도 기사에 그런 판정이 없으면 쓰지 않는다.
# 09-30 재생성본: 유튜브에 출연한 전문가 한 사람의 의견을 두고 "정부가
# 집값 안정이라던 평탄화의 실체가 드러났습니다"로 열었다. 정부는 '지역 간
# 평탄화'라고만 했고 '집값 안정'이라는 말은 없었다.
# 10-01 초안: 미분양이 절반으로 줄었다는 기사에 배너를 "대구 미분양 절반의
# 착시"로 달았다. 기사는 감소를 착시라고 하지 않았다.
# 같은 날 재생성본: "이 감소는 시장 회복 신호가 아닙니다", "공급이 씨가
# 말랐기 때문". 기사는 감소를 평가하지 않았고 "신규 공급이 줄어든 영향"이라고만 했다.
_HYPE_RE = re.compile(r"실체가\s?드러|민낯|진실이\s?(?:드러|밝혀)|충격적인\s?실태|대참사|거짓말이\s?드러|착시|"
                      # 11-21 초안: "미분양 대란이 현실이 될 거란 우려", "분양가가 치솟고 있습니다".
                      # 기사는 "미분양 해소가 쉽지 않을 것이란 우려", 기본형 건축비 4.07% 상승이었다.
                      r"대란|현실이\s?(?:될|된다|되고|됐)|치솟|"
                      # 11-22 초안: "그 실체는 바로 '풍선효과'입니다". 기사는 한 사람의 분석이었다.
                      r"실체는|"
                      # 11-24 초안 제목: "평균 자기자본 3%? 내년 집값 흔들 진짜 이유!".
                      r"진짜\s?이유|"
                      r"신호가\s?아닙|씨가\s?말랐|참사|"
                      # 10-03 초안 배너 "청약 당첨의 역설 … 지방 미분양 70%의 진실".
                      # 최근 배너 넷에 셋이 '역설'이었고 기사에는 한 번도 없었다.
                      r"역설|의\s?진실|진실은|숨겨진\s?진실|"
                      # 같은 날 세 번째 재생성본: "계약 포기 속출!", "현금 부자만 유리한
                      # 시장 왜곡 심화!". 둘 다 기사에 없는 판정이다.
                      r"속출|현금\s?부자|시장(?:을|이|의)?\s?왜곡|"
                      # 10-09 초안: 기사는 착공 못 한 사업장이 "상당하다"였는데
                      # 대본은 "넘친다는 충격적인 소식"이었다.
                      # 10-15 초안: "충격 경고"(기사는 "전문가 경고"). '충격적'만 보던 것을 넓힌다.
                      r"충격|넘쳐|넘친다|"
                      # 10-09 재생성본: 분양가의 85~92%에 사들이는 제도를
                      # "공공이 비싸게 사주는 정책"이라고 했다. 값 판정은 기사에 있어야 한다.
                      r"비싸게|헐값|"
                      # 10-14 초안 배너 "정책 부작용 입주절벽 / 분양권 몸값 역대급 상승".
                      # 기사에는 정책도 부작용도 역대도 없었다("가파르게 상승").
                      r"부작용|역대급|"
                      # 10-17 초안 배너 "반값 분양의 함정 / 월세 내는 내 집". 기사(SH 토지임대부
                      # 본청약)에는 반값도 함정도 없었다. 가격 판정과 덫 비유는 기사에 있어야 한다.
                      r"반값|함정|"
                      # 10-11 초안: 기사는 "제1호 준주거지 모아타운"이라고만 썼는데
                      # 대본은 "이례적인 준주거지 모아타운"이었다.
                      r"이례적|"
                      # 10-18 초안: 기사는 8·13 대책 과제 145건 중 48건 완료, "97건은 정상
                      # 추진 중"이라고 썼는데 대본은 "48건만 완료된 더딘 추진"이었고 첫머리는
                      # "왜 이제서야 이런 대책이". 늦다는 판정은 기사에 있어야 한다.
                      r"더딘|더디게|지지부진|늑장|이제서야|이제야|뒤늦|"
                      # 10-21 초안 배너 "분상제 무력화". 기사는 상한제 지역도 공사비 상승
                      # 압력을 "피하지 못한다"였고 제도가 힘을 잃었다고 하지 않았다.
                      r"무력화|유명무실|"
                      # 10-23 초안: "임차인들이 대혼란에 빠졌습니다". 기사(올파포 전세 만기)는
                      # "긴장감이 감돌고", 세입자들이 "어려움을 겪고"였다.
                      r"대혼란|혼란에\s?빠|아수라장|"
                      # 10-27 초안: "집 없는 서민의 자산 가치를 통계적으로 낮춰 격차를 부풀린
                      # 셈이죠". 기사(자산 분위별 거주 주택 가격)는 집계 방식을 설명했을 뿐
                      # 격차가 부풀려졌다고 하지 않았다. 숫자가 과장됐다는 판정은 기사에 있어야 한다.
                      r"부풀|과장|"
                      # 11-06 초안: "전세 시장의 대격변이 시작됩니다", "파격적인 세금 감면",
                      # "안심신탁이 전세의 씨를 말릴지". 기사(HUG 안심신탁 임대인 모집)에는 셋 다
                      # 없었고, 제도는 임차인 보증금을 지키려는 것이었다.
                      r"격변|파격|씨를\s?말|씨가\s?마르|"
                      # 11-09 초안: "이 기현상, 진짜 이유가 있습니다", "레버리지 활용은 생존과
                      # 직결된 문제입니다". 기사(유튜버 발언 정리)에 기현상도 생존도 없었다.
                      r"기현상|생존|"
                      # 11-10 초안: "서민 주거 대안이 사라진다는 경고등이 켜진 건데요", "임대 물량은
                      # 줄고 가격은 오르는 악순환입니다". 기사(서울 빌라 전월세 출회량)에 둘 다 없었다.
                      r"경고등|악순환|"
                      # 11-14 초안: "서울 아파트 매물이 연초 대비 40% 폭증했습니다". 기사는 "40% 이상 증가".
                      r"폭증|폭등|폭락|"
                      # 11-15 초안: "서민 주거 마지노선이던 노도강, 금관구까지 월세 300만원 시대가
                      # 현실이 됐습니다". 기사는 6개 구에서 300만원 넘는 거래가 41건이라고 했다.
                      r"마지노선|시대가\s?(?:현실|열렸|왔|도래)|시대\s?(?:돌입|개막|도래)|"
                      # 11-16 초안: "수도권 전셋집 구하기가 하늘의 별 따기입니다", "전세난이 극심합니다".
                      # 기사는 "녹록지 않다", "타이트하다"였다.
                      r"별\s?따기|극심|"
                      # 11-17 초안: "서울 집값 잡혔다고요. 착각입니다." 기사는 상승폭이 줄었다는 말뿐.
                      r"착각|"
                      # 11-18 재생성본: "자가보유율 62.0%와 극명한 대비를 이룹니다".
                      r"극명")


# 첫 문장 질문에 숫자를 걸어 놓고 대본 어디서도 그 숫자로 답하지 않는 것. 11-20 초안(질문형 제목
# 실험 on): "경희궁 에피트, 청약 당첨되면 현금 7억이 필요할까요."로 시작했는데 7억을 말한 문장이
# 사실 검사에서 지워져 질문만 남았다(기사: 입주 전 약 7억7245만원).
_Q_END_RE = re.compile(r"(?:까요|나요|가요|는지요|일까|을까|ㄹ까)\s*[?.!]?\s*$|\?\s*$")
_Q_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?\s?(?:억|만|천|%|배|명|가구|건|년|개월)?")


def _unanswered_question_problems(script: str) -> list[tuple[str, str]]:
    sents = [x.strip() for x in _CHECK_SPLIT_RE.split(script or "") if x.strip()]
    if len(sents) < 2 or not _Q_END_RE.search(sents[0]):
        return []
    rest = " ".join(sents[1:]).replace(" ", "")
    nums = [m.group(0).replace(" ", "") for m in _Q_NUM_RE.finditer(sents[0])]
    if nums and not any(n in rest for n in nums):
        return [(sents[0][:40], f"첫 질문의 '{nums[0]}'에 대본이 답하지 않는다")]
    # 11-23 초안: "작은 집에만 몰리는 이유는 뭘까요."로 묻고 이유 문장이 지워져 숫자만 남았다.
    if _WHY_Q_RE.search(sents[0]) and not _WHY_A_RE.search(" ".join(sents[1:])):
        return [(sents[0][:40], "첫 질문이 이유를 묻는데 대본이 이유를 말하지 않는다")]
    return []


_WHY_Q_RE = re.compile(r"이유(?:는|가)|왜|까닭|무엇\s?때문")
_WHY_A_RE = re.compile(r"때문|탓|영향|이유|배경|풀이|분석|으로\s?인해|로\s?인해|면서|자\s|부담")


# 'A에서 B로' 다음 동사가 숫자 방향과 반대인 문장. 10-05 재생성본: 기사는
# 융자 금리를 "2.6~3.4%→2.0~2.8%"로 낮췄다고 썼는데, 대본은 범위의 양 끝을
# 전후로 읽어 "연 2.0에서 2.8%로 낮춰"라고 했다. 숫자는 모두 기사에 있어서
# 퍼센트·짝 검사를 통과했다. 대본 한 문장 안에서 앞뒤가 안 맞는지만 본다.
_NUMVAL = r"((?:\d[\d,]*(?:\.\d+)?\s?(?:조|억|천만|만|천)?\s?)+)"
_UNIT_OPT = r"(?:%|원|가구|세대|명|건|채)?"
_FROM_TO_RE = re.compile(
    _NUMVAL + _UNIT_OPT + r"\s?(?:에서|이던|였던)\s?" + _NUMVAL + _UNIT_OPT
    + r"\s?(?:으로|로|까지)\s?([가-힣]{1,4})")
_DOWN_VERB_RE = re.compile(r"^(?:낮|내려|내린|내렸|인하|줄|감소|급감|하락|떨어|축소|깎)")
_UP_VERB_RE = re.compile(r"^(?:올|높|인상|늘|증가|급증|상승|뛰|확대)")


def _direction_problems(script: str) -> list[tuple[str, str]]:
    from src.editor.compare_card import to_number
    out: list[tuple[str, str]] = []
    for m in _FROM_TO_RE.finditer(script or ""):
        a, b = to_number(m.group(1)), to_number(m.group(2))
        if not a or not b or a == b:
            continue
        verb = m.group(3)
        if (b > a and _DOWN_VERB_RE.match(verb)) or (b < a and _UP_VERB_RE.match(verb)):
            out.append((m.group(0).strip()[:40],
                        f"'{m.group(0).strip()}' 숫자 방향과 말이 반대다"))
    return out


# 기사에 없는 연도. 10-01 재생성본: 기사의 "2024년 말 8807가구"를 "2022년 말
# 8807가구"로 옮겼다. 숫자는 맞아서 다른 검사를 다 통과했다. 기사가 '올해'·
# '지난해'로 쓴 해는 그 연도로 써도 된다.
_YEAR_IN_SCRIPT_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s?년")
# 'N년 전'처럼 지금부터 거꾸로 센 햇수. 10-26 초안: 기사는 "2022년 분양 당시
# 13억2040만원"이었는데 대본은 "2년 전 13억대"로 열었다(실제로는 4년 전).
# 기사에 같은 햇수가 있거나, 기사의 연도에서 셈한 값(올해 기준 그 해 또는 한 해
# 덜)일 때만 통과시킨다.
_REL_YEAR_RE = re.compile(
    r"(?<![\d,.])(\d{1,2})\s?년\s?(?:만에|전(?=$|[\s,.?!…·]|에|엔|보다|만|의|까지|부터|과|와))")


def _year_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    ok = set(re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", src))
    now = _now_kst().year
    if "올해" in src or "올 " in src:
        ok.add(str(now))
    if re.search(r"지난해|작년", src):
        ok.add(str(now - 1))
    spans = {now - int(y) - d for y in ok for d in (0, 1)}
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        for m in _YEAR_IN_SCRIPT_RE.finditer(sent):
            if m.group(1) not in ok:
                out.append((sent.strip()[:40], f"기사에 없는 연도 '{m.group(1)}년'"))
                break
        else:
            for m in _REL_YEAR_RE.finditer(sent):
                n = m.group(1)
                if int(n) in spans or re.search(r"(?<![\d,.])" + n + r"\s?년(?!\s?\d)", src):
                    continue
                out.append((sent.strip()[:40], f"기사의 연도와 안 맞는 햇수 '{m.group(0)}'"))
                break
    return out


# 대본이 직접 센 곳 수. 10-11 초안: 기사는 화곡6동·서계동·망우동·면목동 네 곳을
# 하나씩 소개했고 개수를 쓰지 않았다. 대본은 "강서, 중랑 포함 서울 3곳"이었다
# (자치구로 세면 셋, 사업지로 세면 넷). 기사가 그 수를 쓴 경우만 통과시킨다.
_KO_NUM = {"한": "1", "두": "2", "세": "3", "네": "4", "다섯": "5", "여섯": "6",
           "일곱": "7", "여덟": "8", "아홉": "9", "열": "10"}
_PLACE_COUNTER = r"(?:곳|개\s?(?:지역|구역|단지|자치구|구|동|사업장|지구|권역)|개소)"
_PLACE_COUNT_RE = re.compile(
    r"(?<![\d,.가-힣])(\d+|" + "|".join(_KO_NUM) + r")\s?" + _PLACE_COUNTER)


def _count_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    ok = {_KO_NUM.get(m.group(1), m.group(1)) for m in _PLACE_COUNT_RE.finditer(src)}
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        for m in _PLACE_COUNT_RE.finditer(sent):
            if _KO_NUM.get(m.group(1), m.group(1)) not in ok:
                out.append((sent.strip()[:40], f"기사에 없는 개수 '{m.group(0)}'"))
                break
    return out


# 진행자가 "이제 ~가 아닙니다"로 내리는 판정. 10-12 초안: 기사는 청약통장이
# "주거사다리였던" 것이고 청년층 사다리가 "흔들린다는 우려가 나온다"고 썼는데,
# 대본은 "청약은 이제 내 집 마련 사다리가 아닙니다"로 못 박았다. 기사의 한 문장이
# 같은 부정(아니)을 쓰고 낱말이 둘 이상 겹칠 때만 통과시킨다.
_VERDICT_NEG_RE = re.compile(r"(?:이제|더\s?이상|더는)\s?[^.!?]{0,30}?아닙니다")
VERDICT_MIN_SHARED = 2


def _verdict_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    segs = [x for x in _SEG_SPLIT_RE.split(source_text or "") if "아니" in x]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        m = _VERDICT_NEG_RE.search(sent)
        if not m:
            continue
        mine = _stems(sent)
        if not any(len(mine & _stems(x)) >= VERDICT_MIN_SHARED for x in segs):
            out.append((sent.strip()[:40], f"기사에 없는 판정 '{m.group(0)}'"))
    return out


# 기사의 금액 구간에서 위 끝을 뗀 문장. 10-12 초안: 기사는 "15억원 초과~25억원
# 이하 주택의 대출 한도는 4억원"인데 대본은 "15억 이상 주택은 대출 한도 4억"이었다.
# 25억 초과는 한도가 다르므로 틀린 안내가 된다.
_AMT = r"(\d[\d,.]*\s?(?:조|억|천만|만)?(?:\s?\d[\d,]*\s?(?:억|천만|만))?)"
_SRC_RANGE_RE = re.compile(
    _AMT + r"\s?원?\s?(?:초과|이상)?\s?[~∼～]\s?" + _AMT + r"\s?원?\s?(?:이하|미만)")


def _range_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    out = []
    ranges = [(a.replace(" ", ""), b.replace(" ", ""))
              for a, b in _SRC_RANGE_RE.findall(source_text or "")]
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        flat = sent.replace(" ", "")
        for lo, hi in ranges:
            if re.search(r"(?<![\d,.])" + re.escape(lo) + r"원?(?:이상|초과|넘는|넘으면|부터)", flat) \
                    and hi not in flat:
                out.append((sent.strip()[:40], f"기사는 {lo}~{hi} 구간인데 위 끝({hi})을 뺐다"))
                break
    return out


# 기사에서는 한 사람의 의견(따옴표 안의 말)인데 대본이 누구 말인지 빼고 사실로 말한
# 문장. 10-13 초안: 김경민 교수가 유튜브에서 "강남은 이미 고점을 찍고 하락으로 반전한
# 것 같고"라고 한 말을 "강남은 이미 고점을 찍고 하락세로 전환했지만"으로, 제목의
# 따옴표 속 "2027년 서울 부동산 대격변"을 "2027년, 서울 부동산 시장에 대격변이
# 시작됩니다"로 옮겼다. 따옴표 속 말이 전망·추정(것 같다, ~ㄹ 것, 여력, 고점 …)이고
# 대본 문장에 말한 사람이나 '분석·전망·설명' 같은 말이 없으면 문장을 지운다.
# 이름이 위의 _QUOTE_SPAN_RE와 겹치면 안 된다. 10-13에 같은 이름으로 넣어 따옴표
# 위조 검사의 작은따옴표·짧은 인용 검사가 하루 동안 꺼졌다(10-14에 발견).
_OPINION_QUOTE_RE = re.compile(r'["“]([^"”]{8,})["”]')
_OPINION_MARK_RE = re.compile(
    r"것\s?같|(?:[을를줄될할일갈올볼]|는)\s?것|수\s?있(?:다|을\s?것|습니다)|전망|보인다|본다|"
    r"예상|가능성|여력|고점|바닥|버블|거품|역할을\s?한|동력|타이밍|격변|서막")
# 기관장의 계획·약속은 의견이 아니다. 10-16 초안: HUG 사장의 "사전심사제도를 도입하고
# … 예방하겠다는 계획"이 '수 있'(확인할 수 있는) 때문에 의견으로 잡혀, 안심신탁을
# 설명하던 문장이 지워지고 대본이 165자로 줄었다.
_PLEDGE_RE = re.compile(r"겠다|계획|방침|추진|도입")
_SCRIPT_ATTR_RE = re.compile(
    r"교수|전문가|위원|연구원|대표|소장|애널리스트|원장|장관|의원|센터장|랩장|팀장|"
    r"분석|전망|진단|지적|주장|설명|말했|밝혔|경고|강조|조언|평가|따르면|라고|이라며|라며|"
    r"고\s?봤|본다|봅니다|예상|규정|기대|우려|관계자|측은|내다봤|"
    # 간접 인용으로 맺는 꼴과 직접 인용(따옴표)은 누구 말인지가 이미 드러난다.
    r"다는\s?겁니다|라는\s?겁니다|다는\s?거죠|라고\s?합니다|답니다|랍니다|[\"“”]|"
    # "~해야 한다고도 했습니다"(11-11 지정 대본). 누구 말인지 앞에서 밝히고 이 꼴로 맺는다.
    r"[다라]고\s?(?:도\s?)?했")
OPINION_SHARED_STRONG = 5
OPINION_SHARED_WEAK = 3


# 기사가 같은 사실을 따옴표 밖에서도 썼으면 남의 말을 옮긴 게 아니다. 12-23 기사: "기본 거주 기간은
# 8년이며 자녀 수에 따라 최대 20년까지 거주할 수 있다."를 기자가 먼저 쓰고, 연구원이 같은 말로 시작하는
# 따옴표 발언을 했다. 대본의 "기본 거주 기간은 8년이고, 자녀 수에 따라 최대 20년까지 살 수 있습니다"가
# 그 발언을 옮긴 것으로 잡혔다.
# 대본이 따옴표와 겹치는 낱말을 따옴표 밖 기사 문장 하나가 모두 담고 있을 때만 그렇게 본다. 12-08 초안은
# 따옴표 밖 사실("반전세 계약도 늘고 있다")에 따옴표 속 까닭("전세자금대출이 많이 나오지 않다 보니")을
# 붙였다. 그건 여전히 잡는다.
def _plain_covers(shared: set[str], source_text: str) -> bool:
    if not shared:
        return False
    plain = re.sub(r'["“][^"”]*["”]', " ", source_text or "")
    return any(shared <= _stems(x) for x in _SRC_SPLIT_RE.split(plain) if x.strip())


def _opinion_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    spans = [m.group(1) for m in _OPINION_QUOTE_RE.finditer(source_text or "")
             if _OPINION_MARK_RE.search(m.group(1)) and not _PLEDGE_RE.search(m.group(1))]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not sent or _SCRIPT_ATTR_RE.search(sent):
            continue
        # 묻는 문장은 단정이 아니다. 11-24 질문형 첫 문장 "PF 자기자본 규제가 강화되면 주택
        # 공급이 줄어들까요?"가 변호사 발언과 낱말이 겹친다고 걸렸다.
        if _Q_END_RE.search(sent):
            continue
        mine = _stems(sent)
        if not mine:
            continue
        hedged = bool(_HOST_READ_RE.search(sent))
        for sp in spans:
            k = len(mine & _stems(sp))
            if _plain_covers(mine & _stems(sp), source_text):
                continue
            if k >= OPINION_SHARED_STRONG or (
                    not hedged and k >= OPINION_SHARED_WEAK and k * 2 >= len(mine)):
                out.append((sent[:40], f"기사에서는 따옴표 속 의견인데 누구 말인지 빼고 사실로 말했다: \"{sp[:30]}\""))
                break
    return out


# "이 영향으로"처럼 앞 문장을 원인으로 받는 문장. 10-14 초안: 기사는 입주 물량 감소와
# "87주 연속 상승"을 따로 썼는데 대본은 "이 영향으로 서울 아파트 매매가격은 87주 연속
# 상승세"라고 이었다. 같은 숫자가 든 기사 문장(숫자가 없으면 낱말이 둘 이상 겹치는
# 문장)이나 그 앞 문장에 원인을 잇는 말이 없으면 지운다.
_LINK_HEAD_RE = re.compile(
    r"^(?:결국\s?)?(?:이\s?영향으로|이\s?때문에|이로\s?인해|그\s?결과|이\s?여파로|"
    r"이에\s?따라|그\s?덕분에|이\s?덕분에|그\s?여파로|이런\s?영향으로)")
_SRC_LINK_RE = re.compile(
    r"영향|때문|여파|(?<!에\s)(?<!에)따라(?!서는)|인해|결과|맞물|겹치|겹쳐|덕분|이어지|이어져|"
    r"밀어\s?올|끌어\s?올|이끌|부추|탓")
_NUM_TOKEN_RE = re.compile(r"\d[\d,.]*")


def _link_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    segs = [x for x in _SEG_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        m = _LINK_HEAD_RE.match(sent)
        if not m:
            continue
        body = sent[m.end():]
        nums = [n.replace(",", "") for n in _NUM_TOKEN_RE.findall(body)]
        mine = _stems(body)
        hits = []
        for i, seg in enumerate(segs):
            flat = seg.replace(",", "")
            if nums:
                ok = all(n in flat for n in nums)
            else:
                ok = len(mine & _stems(seg)) >= 2
            if ok:
                hits.append(i)
        if not hits:
            continue
        if not any(_SRC_LINK_RE.search(segs[i]) or (i and _SRC_LINK_RE.search(segs[i - 1]))
                   for i in hits):
            out.append((sent[:40], f"기사는 '{m.group(0)}'처럼 원인으로 잇지 않았다"))
    return out


# 기사는 전망으로 쓴 숫자를 대본이 이미 일어난 일로 말한 문장. 10-14 초안: 기사는
# 올해 입주 물량이 지난해보다 "27.4% 줄어들 전망이다"였는데 대본은 "27.4% 줄었습니다".
_PAST_DONE_RE = re.compile(r"(?:었|았|였|됐|했|졌)습니다|(?:었|았|였|됐|했|졌)죠")
# 기사 숫자 바로 뒤(같은 절)에서 보는 전망 꼬리와 과거 꼬리.
_SRC_FORECAST_TAIL_RE = re.compile(r"전망이다|전망됐다|예정이다|예상된다|예상했다|것으로\s?보인다|"
                                   r"것으로\s?전망|것으로\s?예상|(?:할|될)\s?것이다")
_SRC_PAST_TAIL_RE = re.compile(r"(?:었|았|였|됐|했|졌)다|기록|집계")
TENSE_WINDOW = 45


def _tense_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    flat_src = (source_text or "").replace(",", "")
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not _PAST_DONE_RE.search(sent):
            continue
        for m in _NUM_TOKEN_RE.finditer(sent):
            n = m.group(0).replace(",", "").rstrip(".")
            if len(n) < 3 or sent[m.end():m.end() + 1] == "년":
                continue
            tails = []
            for h in re.finditer(r"(?<![\d.])" + re.escape(n) + r"(?![\d])", flat_src):
                tail = re.split(r"(?<=다)\.", flat_src[h.end():h.end() + TENSE_WINDOW])[0]
                tails.append(tail)
            if tails and all(_SRC_FORECAST_TAIL_RE.search(t) and not _SRC_PAST_TAIL_RE.search(
                    t[:_SRC_FORECAST_TAIL_RE.search(t).start()]) for t in tails):
                out.append((sent[:40], f"기사는 '{n}'을 전망으로 썼는데 일어난 일로 말했다"))
                break
    return out


# 숫자가 가리키는 기간을 바꾼 문장. 10-29 초안: 기사는 "12월 298건을 시작으로 내년
# 1월 342건, 2월 267건 등 석 달 동안 907건"이었는데 대본은 "내년 1, 2월에만 907건"이었다.
# 숫자는 기사에 있어서 다른 검사를 다 통과했다. 대본이 숫자 바로 앞에 붙인 달과, 기사가
# 그 숫자 바로 앞에 붙인 달·기간(석 달, 3개월)이 다르면 잡는다. "같은 기간"처럼 앞을
# 받는 말만 있거나 기간 말이 없으면 넘어간다.
_MONTHS_RE = re.compile(r"(?<![\d.])(\d{1,2})(?:\s?([,·~∼])\s?(\d{1,2}))?\s?월(?!세)")
_SPAN_WORDS = {"한": 1, "두": 2, "세": 3, "석": 3, "네": 4, "넉": 4, "다섯": 5, "여섯": 6}
_SPAN_RE = re.compile(r"(한|두|세|석|넉|네|다섯|여섯|\d{1,2})\s?(?:달|개월)")
PERIOD_PAD = 15


def _month_set(m: re.Match) -> set[int]:
    a = int(m.group(1))
    if not m.group(3):
        return {a}
    b = int(m.group(3))
    if m.group(2) in "~∼":
        # "12~2월"은 해를 넘긴다.
        return set(range(a, b + 1)) if a <= b else set(range(a, 13)) | set(range(1, b + 1))
    return {a, b}


def _period_before(text: str, pos: int) -> tuple[set[int] | None, int | None]:
    """pos 바로 앞(다른 숫자 없이)에 붙은 (달 묶음, 기간 길이)."""
    lo = max(0, pos - PERIOD_PAD)
    while lo > 0 and text[lo - 1].isdigit():   # "12월"을 "2월"로 자르지 않는다
        lo -= 1
    win = text[lo:pos]
    months = list(_MONTHS_RE.finditer(win))
    spans = list(_SPAN_RE.finditer(win))
    cut = max([m.end() for m in months + spans], default=0)
    # 기간 말과 숫자 사이에 다른 숫자가 끼면 그 숫자의 기간이다.
    if re.search(r"\d", win[cut:]):
        return None, None
    ms = _month_set(months[-1]) if months and (not spans or months[-1].end() > spans[-1].end()) else None
    sp = None
    if spans and (not months or spans[-1].end() > months[-1].end()):
        g = spans[-1].group(1)
        sp = int(g) if g.isdigit() else _SPAN_WORDS.get(g)
    return ms, sp


def _period_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    src_q = _qtys(src)
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        for key, a, _, raw in _qtys(sent):
            mine, _ = _period_before(sent, a)
            if not mine:
                continue
            occ = [sa for k, sa, _, _ in src_q if k == key]
            if not occ:
                continue
            clash = 0
            for sa in occ:
                ms, sp = _period_before(src, sa)
                if (ms is not None and ms != mine) or (sp is not None and sp != len(mine)):
                    clash += 1
            if clash == len(occ):
                out.append((sent[:40], f"기사에서 '{raw}'는 대본이 붙인 달({'·'.join(map(str, sorted(mine)))}월)의 수치가 아니다"))
                break
    return out


# 기사에 없는 햇수(기간). 10-31 초안: "신규 택지는 토지 보상만도 최소 10년이 걸리는 장기
# 사업입니다". 기사는 "2030년까지 토지 보상을 마무리할 수 있을지도 불확실하다"뿐이었고 '10년'은
# 어디에도 없었다. "2년 계약", "2년 실거주"처럼 기사에 안 써도 맞는 햇수가 많아서, 걸리는
# 시간을 대는 꼴("최소 N년", "N년이 걸리는", "N년 이상 소요")만 본다.
_SPAN_YEAR_RE = re.compile(
    r"(?:최소|최대|적어도|무려)\s?(\d{1,2})\s?년"
    r"|(?<![\d.,])(\d{1,2})\s?년\s?(?:이상|넘게|가량|씩|이나|은|이|도)?\s?(?:걸[리릴린려립렸]|소요|필요|기다)")


def _duration_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    have = {m.group(1) for m in re.finditer(r"(?<![\d.,])(\d{1,2})\s?년", src)}
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        for m in _SPAN_YEAR_RE.finditer(sent):
            n = m.group(1) or m.group(2)
            if n in have:
                continue
            out.append((sent.strip()[:40], f"기사에 없는 소요 햇수 '{m.group(0)}'"))
            break
    return out


# 따옴표 말의 주인을 빼거나 바꾼 것. 10-31 초안: 기사는 김학렬 소장이 "공급은 2033년에 오지만
# 전세난은 올겨울에 온다"고 했다고 썼는데 대본은 "부동산 전문가들의 경고입니다"로 여럿의 말로
# 돌렸다. 기사에서 그 따옴표 말이 든 문장의 '이름 … 직함은' 앞말들 가운데 하나라도 대본의
# 따옴표 앞뒤에 있어야 한다.
_TITLE_WORDS = (r"(?:교수|소장|랩장|대표|위원|연구원|장관|차관|사장|원장|센터장|팀장|애널리스트|"
                r"이사|실장|본부장|부장|회장|의원|총재|청장|시장|관계자|전문가|중개사)")
_SPEAKER_RE = re.compile(
    r"((?:[^\s\"“”]{1,20}\s){1,6}?)[^\s\"“”]{0,12}?" + _TITLE_WORDS + r"(?:은|는|이|가)\s")
SPEAKER_PAD = 60


def _quote_speaker_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    segs = [x for x in _SEG_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for m in _QUOTE_SPAN_RE.finditer(script or ""):
        span = next((g for g in m.groups() if g), "")
        n = _norm_quote(span)
        if len(n) < QUOTE_CHECK_MIN:
            continue
        names: set[str] = set()
        for sg in segs:
            if n not in _norm_quote(sg):
                continue
            q = sg.find("\"") if "\"" in sg else sg.find("“")
            sm = _SPEAKER_RE.search(sg[:q] if q > 0 else sg)
            if sm:
                names |= {re.sub(r"\(.*?\)", "", w) for w in sm.group(1).split()
                          if 2 <= len(re.sub(r"\(.*?\)", "", w)) <= 4}
        if not names:
            continue
        near = (script or "")[max(0, m.start() - SPEAKER_PAD):m.end() + SPEAKER_PAD]
        if not any(nm in near for nm in names):
            out.append((span[:40], f"따옴표 말의 주인({'·'.join(sorted(names))})을 빼거나 바꿨다"))
    return out


# 기사의 '지난달'은 기사가 나온 달 기준이다. 11-01 초안: 10월 30일 기사의 "지난달(9월)
# 월세 비중 69.7%"를 11월에 올릴 영상이 "지난달 전국 임대차 월세 비중 69.7%"로 옮겼다.
# 기사가 지난달에 나왔으면 대본의 '지난달·이달'은 다른 달을 가리킨다.
# 12-01 초안: 11월 30일 기사의 "다음 달 7일 특별공급"을 12월에 올릴 영상이 "내달 7일 특공"으로
# 옮겼다. 앞쪽 달도 같다.
_REL_MONTH_RE = re.compile(r"지난달|지난 달|이달|이번\s?달|전달|다음\s?달|내달|오는\s?달")


# 기사가 날짜를 '27일'처럼 일만 썼는데 대본이 다른 달을 붙인 문장. 12-29 초안: 12월 28일 기사의 "27일 조사
# 기준"(12월 27일)을 대본은 "8월 3일부터 11월 27일까지"로 옮겼다. 기사가 쓰는 '일'은 기사가 나온 달이다
# (그 달보다 앞날이면 그달, 1일 전후로 넘어가는 경우만 앞달일 수 있다).
_SCRIPT_MD_RE = re.compile(r"(?<!\d)(\d{1,2})\s?월\s?(\d{1,2})\s?일")


def _guessed_month_problems(script: str, source_text: str, published: str) -> list[tuple[str, str]]:
    try:
        from email.utils import parsedate_to_datetime
        kst = timezone(timedelta(hours=9))
        pub = parsedate_to_datetime(re.sub(r"([+-]\d{2}):(\d{2})\s*$", r"\1\2", (published or "").strip())).astimezone(kst)
    except Exception:
        return []
    src = source_text or ""
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        for m in _SCRIPT_MD_RE.finditer(sent):
            mo, d = int(m.group(1)), int(m.group(2))
            if mo == pub.month or re.search(rf"(?<!\d){mo}\s?월\s?{d}\s?일|(?<!\d){mo}\.\s?{d}(?!\d)", src):
                continue
            # 기사에 그 날이 '달 없이' 나온 자리마다 어느 달인지 읽는다. "다음 달 7일"은 다음 달, "지난달 4일"은
            # 앞달, 그 밖은 기사가 나온 달이다(12-01 세종 기사: "다음 달 7일 특별공급"이 12월 7일).
            implied = set()
            for dm in re.finditer(rf"(?<![\d.])(?<!월)(?<!월 ){d}일", src):
                before = src[max(0, dm.start() - 8):dm.start()]
                if re.search(r"다음\s?달|내달|오는\s?달", before):
                    implied.add(pub.month % 12 + 1)
                elif re.search(r"지난\s?달|전달", before):
                    implied.add((pub.month - 2) % 12 + 1)
                else:
                    implied.add(pub.month)
            if implied and mo not in implied:
                want = "·".join(f"{x}월" for x in sorted(implied))
                out.append((sent.strip()[:40], f"기사는 '{d}일'({want})인데 대본은 '{mo}월 {d}일'이라 했다"))
                break
            # 기사에 그 날짜가 아예 없다. 12-30 초안: 연합뉴스 기사에 없는 "지난 10월 1일부터 시행됐습니다"가
            # 들어갔다(다른 매체에는 있는 사실이지만 이 기사로는 확인할 수 없다).
            if not implied:
                out.append((sent.strip()[:40], f"기사에 없는 날짜 '{mo}월 {d}일'"))
                break
    return out


def _stale_month_problems(script: str, published: str) -> list[tuple[str, str]]:
    try:
        from email.utils import parsedate_to_datetime
        kst = timezone(timedelta(hours=9))
        pub = parsedate_to_datetime(re.sub(r"([+-]\d{2}):(\d{2})\s*$", r"\1\2", (published or "").strip())).astimezone(kst)
    except Exception:
        return []
    now = _now_kst()
    if (pub.year, pub.month) == (now.year, now.month):
        return []
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        m = _REL_MONTH_RE.search(sent)
        if m:
            out.append((sent.strip()[:40], f"기사는 {pub.month}월에 나와 '{m.group(0)}'이 지금과 다른 달이다"))
    return out


# 기사는 가능성·전망으로 쓴 앞날을 대본이 단정한 문장. 10-28 초안: 기사는 전세난이
# "2028년까지 이어질 가능성이 있다"였는데 대본은 "전세난 피크는 2028년입니다"였다.
# 올해보다 뒤의 연도가 든 문장에 전망을 뜻하는 말이 없고, 기사에서 그 연도가 든 문장이
# 모두 전망으로 쓰였으면 잡는다.
_FUTURE_HEDGE_RE = re.compile(
    r"전망|예상|가능성|듯|수\s?있|우려|관측|추산|예정|계획|목표|예측|것으로|(?:할|될|날|질|갈)\s?것|"
    r"봅니다|보입니다|겠|경고|내다")


def _future_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    now = _now_kst().year
    segs = [x for x in _SEG_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        years = {y for y in re.findall(r"(?<!\d)(20\d{2})\s?년", sent) if int(y) > now}
        if not years or _FUTURE_HEDGE_RE.search(sent) or _SCRIPT_ATTR_RE.search(sent):
            continue
        for y in sorted(years):
            src = [x for x in segs if re.search(r"(?<!\d)" + y + r"\s?년", x)]
            if src and all(_FUTURE_HEDGE_RE.search(x) for x in src):
                out.append((sent[:40], f"기사는 {y}년을 전망으로 썼는데 대본은 단정했다"))
                break
    return out


# 기사가 개편안·방안으로 쓴 숫자를 이미 바뀐 일로 말한 문장. 11-03 초안: 기사는 "종합부동산세
# 과세 기준을 주택가액 14억원으로 상향하는 내용의 세제개편안을 내놓은 바 있다", "여야는 이달부터
# 본격적인 세제개편 작업에 착수한다"였는데 대본은 "종부세 기준을 14억으로 높였지만"이었다.
# 숫자는 기사에 있고 '내놓은'이 과거라 시제 검사도 통과했다. 대본에서 숫자 바로 뒤에 끝난
# 동작(높였·올렸·바꿨)이 오고 문장에 계획을 뜻하는 말이 없는데, 기사에서 그 숫자 뒤 같은
# 문장에는 매번 개편안·방안·추진이 오면 잡는다.
_PLAN_NUM_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s?(조|억|만|천|%|퍼센트|배|가구|세대|호)")
_DONE_AFTER_NUM_RE = re.compile(
    r"[^.,!?]{0,20}?(?:였|렸|췄|웠|꿨|했|됐|었|았|졌)(?:습니다|지만|고|죠|는데|으며|어요|다)")
_SRC_PLAN_RE = re.compile(
    r"(?:개편|개정|법|방|정부|수정|대책|계획)안|추진|검토|입법\s?예고|발의|하기로|키로|방침|예정")
_SRC_ENACTED_RE = re.compile(r"통과|시행|확정|공포|의결|국회를\s?넘")
_SCRIPT_PLAN_RE = re.compile(
    r"(?:개편|개정|법|방|정부|수정|최종|대책)안|추진|계획|발표|내놓|내놨|예정|검토|하기로|하겠|"
    r"입법|발의|제안|논의|방침")
PLAN_WINDOW = 60


def _proposal_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = (source_text or "").replace(",", "")
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not sent or _SCRIPT_PLAN_RE.search(sent):
            continue
        flat = sent.replace(",", "")
        for m in _PLAN_NUM_RE.finditer(flat):
            if not _DONE_AFTER_NUM_RE.match(flat, m.end()):
                continue
            n, u = m.group(1), m.group(2)
            tails = []
            for h in re.finditer(r"(?<![\d.])" + re.escape(n) + r"\s?" + re.escape(u), src):
                tails.append(re.split(r"(?<=다)\.", src[h.end():h.end() + PLAN_WINDOW])[0])
            if tails and all(_SRC_PLAN_RE.search(t) and not _SRC_ENACTED_RE.search(t)
                             for t in tails):
                out.append((sent[:40], f"기사는 '{n}{u}'을 개편안으로 썼는데 이미 바뀐 일로 말했다"))
                break
    return out


# 기사가 전망으로 쓴 내용을 대본이 사실로 맺은 문장. 11-03 초안: 기사는 "금리 인상은 상당수
# 차주에게 부담이 될 것으로 예상된다"였고 바로 뒤에 "영향이 줄어들었을 것이란 전망도 있다"를
# 붙였는데 대본은 "금리 인상은 변동금리 차주들에게 큰 부담을 줍니다"였다. 숫자가 없어 숫자
# 기준인 시제 검사를 피했다. 대본 문장과 낱말이 가장 많이 겹치는 기사 문장이 모두 전망 꼬리로
# 끝나고, 그 앞에 일어난 일(했다·기록)이 없으면 잡는다.
FORECAST_MIN_SHARED = 3
_SRC_SPLIT_RE = re.compile(r"(?<=다)\.\s*|\n")
_CLAUSE_SPLIT_RE = re.compile(r",|(?:돼|되어|되며|되고|하며|하고|면서|지만|는데|으며)\s")


def _forecast_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_st = [(x, _stems(x)) for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if (not sent or _FUTURE_HEDGE_RE.search(sent) or _SCRIPT_ATTR_RE.search(sent)
                or _HOST_READ_RE.search(sent) or re.search(r"세요|십시오|까요|나요|\?", sent)):
            continue
        st = _stems(sent)
        scored = [(len(st & ss), x) for x, ss in src_st]
        best = max((k for k, _ in scored), default=0)
        if best < FORECAST_MIN_SHARED:
            continue
        tops = [x for k, x in scored if k == best]
        def _forecast_only(x: str) -> bool:
            x = x.strip().rstrip(".")
            f = _SRC_FORECAST_TAIL_RE.search(x[-25:])
            if not f or _SRC_PAST_TAIL_RE.search(x[:len(x) - 25 + f.start()]):
                return False
            # 겹치는 낱말이 전망이 걸린 마지막 절에 있어야 한다. 10-11 지정 대본 "정비사업도
            # 함께 진행됩니다"는 기사 "정비사업이 함께 진행돼 일대가 … 변모할 전망이다"의
            # 앞 절(사실)을 옮긴 것이라 맞다.
            last = _CLAUSE_SPLIT_RE.split(x)[-1]
            return len(st & _stems(last)) >= FORECAST_MIN_SHARED
        if all(_forecast_only(x) for x in tops):
            out.append((sent[:40], "기사는 전망으로 썼는데 대본은 사실로 맺었다"))
    return out


# 기사에 없는 전부·단정. 11-03 초안: 기사는 집값 변수로 세제·금리를 가장 많이 꼽았고 대출
# 규제·공급도 꼽혔다고 썼는데 대본은 "연말 국회와 한국은행 결정에 모든 것이 달렸습니다"였다.
_ALL_RE = re.compile(r"모든\s?(?:것|게)")


def _absolute_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    if _ALL_RE.search(source_text or ""):
        return []
    return [(sent.strip()[:40], "기사에 없는 단정 '모든 것'")
            for sent in _CHECK_SPLIT_RE.split(script or "") if _ALL_RE.search(sent)]


# 기사 내용 없이 묻기만 하는 첫 문장. 11-03 초안이 "여러분은 무엇을 주목하시나요."로
# 열었다. 첫 화면에서 넘길지 정하는 문장인데 숫자도 기사 낱말도 없다. 사실 대조로 앞 문장이
# 지워져 남은 것으로 보인다. 걸리면 재요청하고, 그래도 남으면 그 문장을 버린다.
_EMPTY_ASK_RE = re.compile(r"(?:나요|까요|가요|습니까|ㄹ까)\??$|\?$")
_EMPTY_WORD_RE = re.compile(r"여러분|무엇|뭘|어떻게|어디|알고\s?계|아시나요|궁금")


def _empty_open_problems(script: str, source_text: str = "") -> list[tuple[str, str]]:
    parts = [x.strip() for x in _CHECK_SPLIT_RE.split(script or "") if x.strip()]
    if not parts:
        return []
    first = parts[0]
    # 기사 낱말이 둘 이상 들어 있으면 내용 있는 물음이다(11-09 "금리를 올려도 집값이 오르는
    # 이유는 뭘까요").
    if source_text and len(_stems(first) & _stems(source_text)) >= 2:
        return []
    if (len(first) <= 30 and not re.search(r"\d", first)
            and _EMPTY_ASK_RE.search(first) and _EMPTY_WORD_RE.search(first)):
        return [(first[:40], "첫 문장이 기사 내용 없는 물음")]
    return []


# 기사에서 말한 적 없는 기관을 말한 사람으로 세운 문장. 11-04 초안: "정부는 낮은 분양가로
# 서민 주거 안정을 돕는다고 하지만, 이 토지임대부 주택은 …". 기사에서 '정부'는 "정부의
# '뉴홈' 정책 기준에 따라 … 대출이 지원되어"에만 나왔고 무엇을 말한 적이 없다. 분양가를
# 낮춘 것도 SH였다. 대본이 기관을 주어로 "~다고 하지만"을 썼는데, 기사에서 그 기관이 나오는
# 문장에 말하는 동사가 하나도 없으면 잡는다.
_ORG = r"정부|당국|국토부|국토교통부|서울시|금융위|금융당국|한국은행|한은|기재부|기획재정부"
_ORG_CLAIM_RE = re.compile(
    r"(" + _ORG + r")(?:는|은|가|이|에서는|측은)\s?[^.!?]{0,50}?(?:[다라]고|이라고)\s?"
    r"(?:하지만|하는데|하나|말하지만|주장하지만|강조하지만|설명하지만|밝혔지만|홍보하지만|"
    r"합니다|했습니다|하죠|했죠)")
_ORG_SAID_RE = re.compile(
    r"밝혔|밝히|설명했|설명하|강조했|강조하|말했|주장했|주장하|발표|홍보|라고|다고|이라며|라며|다며|"
    r"에\s?따르면|브리핑|자료를\s?내|보도자료")


def _org_claim_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    segs = [x for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        m = _ORG_CLAIM_RE.search(sent)
        if not m:
            continue
        org = m.group(1)
        hits = [x for x in segs if re.search(r"(?<![가-힣])" + org, x)]
        if not any(_ORG_SAID_RE.search(x) for x in hits):
            out.append((sent.strip()[:40], f"기사에서 '{org}'가 한 말이 아닌데 그렇게 말했다"))
    return out


# 기사가 '~할 수 있다는 분석'으로 쓴 것을 '~한다는 분석'으로 맺은 문장. 11-05 초안: 기사는
# "전세 부족에 따른 매수가 이어지며 집값 하락을 제약할 수 있다는 분석이 나온다"였는데
# 대본은 "이 심각한 전세난이 실수요자를 매매로 떠밀며 집값 하락을 제약한다는 분석입니다".
# 누구 말인지는 붙였지만 가능성을 단정으로 바꿨다.
_SAYING_END_RE = re.compile(r"(?:다는|라는|란)\s?(?:분석|전망|관측|지적|평가|예상|우려|진단|얘기|이야기)|"
                            # 11-08 초안: 기사 "전문조사가의 주관이 과도하게 개입될 수 있다는 점이 단점으로
                            # 꼽힌다"를 대본은 "전문조사관 주관 개입이 … 단점으로 꼽힙니다"로 맺었다.
                            r"꼽힙니다|꼽힌다|지적됩니다|거론됩니다")
_SCRIPT_MAYBE_RE = re.compile(r"수\s?있|가능|듯|[을ㄹ]지\s?모|[을ㄹ]\s?것|겠")
_SRC_MAYBE_RE = re.compile(r"수\s?있(?:다는|을\s?것|다고|으리)|가능성이\s?있다는")
HEDGE_MIN_SHARED = 3
_CONCLUDE_TAIL_RE = re.compile(r"([가-힣]{2,})\s?(?:겁니다|것입니다|거죠|것이죠|셈입니다)$")


def _hedge_drop_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_st = [(x, _stems(x)) for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not _SAYING_END_RE.search(sent) or _SCRIPT_MAYBE_RE.search(sent):
            continue
        st = _stems(sent)
        scored = [(len(st & ss), x) for x, ss in src_st]
        best = max((k for k, _ in scored), default=0)
        if best < HEDGE_MIN_SHARED:
            continue
        tops = [x for k, x in scored if k == best]
        if all(_SRC_MAYBE_RE.search(x) for x in tops):
            out.append((sent[:40], "기사는 '~할 수 있다'인데 대본은 단정했다"))
    # 진행자 말로 맺는 꼴("~된 겁니다"). 11-10 초안: 기사는 "이는 빌라 매입 수요를 위축시키고 …
    # 신규 공급을 제약할 수 있다는 지적이다"였는데 대본은 "매입 수요 자체가 위축된 겁니다"였다.
    # 맺는 말의 어간이 든 기사 문장(낱말 3개 이상 겹침)이 모두 '~수 있다'면 잡는다.
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        m = _CONCLUDE_TAIL_RE.search(sent)
        if not m or _SCRIPT_MAYBE_RE.search(sent) or _SAYING_END_RE.search(sent):
            continue
        st, pred = _stems(sent), m.group(1)[:2]
        cands = [x for x, ss in src_st if len(st & ss) >= HEDGE_MIN_SHARED and pred in x]
        if cands and all(_SRC_MAYBE_RE.search(x) for x in cands):
            out.append((sent[:40], f"기사는 '{pred}'를 '~할 수 있다'로 썼는데 대본은 일어난 일로 맺었다"))
    return out


# 기사 제목이 따옴표로 단 말을 따옴표 없이 옮긴 문장. 11-05 초안: 제목 "'집값 하락'이 의아한
# 서울 외곽"은 대통령이 강조한 집값 하락이 외곽에선 안 맞는다는 뜻인데, 대본 첫 문장은
# "서울 외곽에선 집값 하락이 의아한 현실입니다"로 집값이 떨어지는 것처럼 읽혔다.
_TITLE_QUOTED_RE = re.compile(r"[‘'“\"]([^’'”\"]{2,20})[’'”\"]\s?([가-힣]{1,2})?\s([가-힣]{2,})")


def _dequoted_title_problems(script: str, title: str) -> list[tuple[str, str]]:
    out = []
    for m in _TITLE_QUOTED_RE.finditer(title or ""):
        phrase, josa, nxt = m.group(1), m.group(2) or "", m.group(3)
        pat = (r"\s?".join(re.escape(w) for w in phrase.split()) + r"\s?" + re.escape(josa)
               + r"\s?" + re.escape(nxt[:2]))
        for sent in _CHECK_SPLIT_RE.split(script or ""):
            h = re.search(pat, sent)
            if h and not re.search(r"[‘'“\"]\s?$", sent[:h.start()]):
                out.append((sent.strip()[:40], f"제목이 따옴표로 단 '{phrase}'를 따옴표 없이 사실처럼 썼다"))
    return out


# 앞 문장을 원인으로 받는 접속어("이로 인해", "이 때문에")로 진행자가 만든 인과. 11-07 초안:
# "… 물량을 줄이는 움직임이 포착됩니다. 이로 인해 강남권 집값 약세에도 불구하고 분양가 상승
# 전망은 여전합니다". 기사는 분양가 상승 전망을 "인건비 등 공사비 부담"으로 풀이했다.
# 기사에서 인과 낱말이 있는 두 문장 창 하나가 앞 문장 낱말 2개, 이 문장 낱말 3개를 같이
# 가져야 통과한다.
_BACK_CAUSE_RE = re.compile(r"^(?:결국,?\s?)?(?:이로\s?인해|이\s?때문에|그\s?결과|이에\s?따라|이\s?영향으로|그\s?여파로|그래서|따라서)")
_SRC_CAUSAL_RE = re.compile(r"인해|인한|때문|결과|따라|따른|영향|여파|풀이|탓|덕분|이유|그래서|따라서|그러니")
BACK_PREV_MIN, BACK_THIS_MIN = 2, 3


def _back_cause_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    segs = [x for x in _SEG_SPLIT_RE.split(source_text or "") if x.strip()]
    wins = [" ".join(segs[i:i + 2]) for i in range(len(segs))]
    wins = [(_stems(w), w) for w in wins if _SRC_CAUSAL_RE.search(w)]
    sents = [x.strip() for x in _CHECK_SPLIT_RE.split(script or "") if x.strip()]
    out = []
    for k in range(1, len(sents)):
        if not _BACK_CAUSE_RE.match(sents[k]):
            continue
        prev, this = _stems(sents[k - 1]), _stems(sents[k])
        if not any(len(prev & ws) >= BACK_PREV_MIN and len(this & ws) >= BACK_THIS_MIN for ws, _ in wins):
            out.append((sents[k][:40], "앞 문장을 원인으로 묶었는데 기사는 그렇게 잇지 않았다"))
    return out


# 기사에서 따옴표 속 누구 말로만 나온 숫자를 출처 없이 사실로 말한 문장. 11-13 초안: 기사는
# 장효수 LH 노조위원장 말 "지난해 LH가 600명을 채용했지만 휴직하거나 퇴직한 직원은 1000명"을
# 옮겼는데 대본은 "작년 LH는 600명 채용했지만, 1000명이 퇴직·휴직했죠"였다.
_SRC_QUOTE_SPAN_RE = re.compile(r"[“\"]([^”\"]{4,300})[”\"]")
_QNUM_TOKEN_RE = re.compile(r"(\d[\d,.]*)\s?(만|억|천)?\s?(명|가구|건|원|%|채|곳|개(?!월|년))")


def _quoted_number_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    spans = [(m.start(), m.end()) for m in _SRC_QUOTE_SPAN_RE.finditer(src)]
    if not spans:
        return []
    def key(m):
        return (m.group(1).replace(",", ""), m.group(2) or "", m.group(3))
    inside, outside = set(), set()
    for m in _QNUM_TOKEN_RE.finditer(src):
        (inside if any(a <= m.start() < b for a, b in spans) else outside).add(key(m))
    only_q = inside - outside
    out = []
    sents = [x.strip() for x in _CHECK_SPLIT_RE.split(script or "") if x.strip()]
    def said(x: str) -> bool:
        return bool(_SCRIPT_ATTR_RE.search(x) or _SCRIPT_SAID_RE.search(x) or re.search(r"한\s?말", x))
    for k, sent in enumerate(sents):
        # 바로 앞뒤 문장이 누구 말인지 밝히면 이어지는 말로 본다(10-15 "… 3000억 원. 정재훈
        # 단국대 교수가 … 한 말입니다", 10-10 "장관 … 겁니다. 그간 수도권 공급의 80% …").
        if said(sent) or any(said(sents[j]) for j in (k - 1, k + 1) if 0 <= j < len(sents)):
            continue
        keys = {key(m) for m in _QNUM_TOKEN_RE.finditer(sent)}
        hit = keys & only_q
        if hit and hit == keys:
            n = sorted(hit)[0]
            out.append((sent[:40], f"기사에서는 따옴표 속 누구 말인 숫자({n[0]}{n[1]}{n[2]})인데 누구 말인지 뺐다"))
    return out


# 기사에서 조건·우려 속에만 나온 동사를 대본이 일어날 일로 단정한 문장. 11-13 초안: 기사는
# "총파업이 실행된다면 … 공공임대주택 운영·관리가 멈추는 것"(우려)이었는데 대본은 "이재명
# 정부 주택 공급이 멈춥니다"였다. 대본 문장 끝 동사의 어간이 기사에서 조건(~면, ~경우)이나
# 가능성·우려 문장에만 나오면 잡는다.
_SRC_COND_RE = re.compile(r"된다면|한다면|된다면|되면|하면|할\s?경우|될\s?경우|수\s?있")
_PRED_STOP = {"있", "없", "됩", "합", "입", "봅", "옵", "갑", "삽", "답", "랍"}


def _pred_stem(word: str) -> str:
    w = re.sub(r"[^가-힣]", "", word)[:2]
    if len(w) < 2:
        return ""
    c = ord(w[1]) - 0xAC00
    if 0 <= c < 11172 and c % 28 == 17:     # 받침 ㅂ(멈춥니다)을 떼어 기본형(멈추)으로
        w = w[0] + chr(0xAC00 + c - 17)
    return w


def _conditional_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_sents = [x for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if (not sent or _SCRIPT_MAYBE_RE.search(sent) or _SCRIPT_ATTR_RE.search(sent)
                or _SCRIPT_SAID_RE.search(sent) or re.search(r"면\s|경우|\?|까요|세요", sent)):
            continue
        words = sent.split()
        if len(words) < 2:
            continue
        # 끝 낱말이 동사 현재형 줄임('멈춥니다', '늦춥니다')일 때만 본다. 명사+입니다, 과거형은
        # 다른 검사가 본다(첫 판에서 '억원입니다', '줄었습니다'가 걸렸다).
        last = re.sub(r"[^가-힣]", "", words[-1])
        if not re.fullmatch(r"[가-힣]{1,3}니다", last) or len(last) > 5:
            continue
        b = ord(last[-3]) - 0xAC00
        if not (0 <= b < 11172 and b % 28 == 17) or last[-3] in _PRED_STOP or last[-3] == "습":
            continue
        stem = _pred_stem(last)
        if not stem:
            continue
        hits = [x for x in src_sents if stem in x]
        if not hits or not all(_SRC_COND_RE.search(x) for x in hits):
            continue
        rest = _stems(" ".join(words[:-1]))
        if any(rest & _stems(x) for x in hits):
            out.append((sent[:40], f"기사는 '{stem}'을 조건·우려로만 썼는데 대본은 단정했다"))
    return out


# 기사에 없는 지명. 11-14 초안(국토부 브리핑, 토허제 12월 결론): 대본이 "서울 강남 압구정,
# 여의도, 목동, 성수 등 토허제 구역"을 댔는데 기사에는 넷 다 없었다. 기사가 다룬 토허제는
# 10·15 대책(서울 전역)과 올해 경기 지정분이었고, 넷은 예전 서울시 지정 구역이다.
_PLACES = ("강남", "서초", "송파", "강동", "용산", "마포", "성동", "광진", "동작", "영등포", "양천",
           "강서", "구로", "금천", "관악", "노원", "도봉", "강북", "성북", "중랑", "동대문", "은평",
           "서대문", "종로", "압구정", "여의도", "목동", "성수", "반포", "잠실", "대치", "청담",
           "한남", "개포", "둔촌", "상계", "위례", "판교", "분당", "과천", "광명", "하남", "동탄")
_PLACE_RE = re.compile(r"(?<![가-힣])(" + "|".join(_PLACES) + r")")


def _place_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        miss = [m.group(1) for m in _PLACE_RE.finditer(sent) if m.group(1) not in src]
        if miss:
            out.append((sent.strip()[:40], f"기사에 없는 지명: {', '.join(dict.fromkeys(miss))}"))
    return out


# 두 지역을 빗금·가운뎃점으로 묶어 숫자 하나를 붙인 문장. 11-16 초안: "동북/서남권은 125.9까지
# 치솟았습니다". 기사는 동북권 123.0, 서남권 125.9였다. 묶인 이름마다 기사에서 그 숫자 앞
# 가까이(60자)에 나와야 한다.
_PAIR_SUBJ_RE = re.compile(r"([가-힣]{2,4}?)\s?[/·]\s?([가-힣]{2,4}?)(권|구|시|군)?\s?(?:은|는|이|가|도)?\s?"
                           r"[^.\d]{0,12}?(\d[\d,]*(?:\.\d+)?)\s?(배|%|포인트|만원|억|원)?")


def _pair_subject_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    # 기사에서 이름 바로 뒤(괄호 속 목록은 건너뜀)에 처음 나오는 값이 대본 숫자와 다르면 잡는다.
    src = source_text or ""
    flat = re.sub(r"\([^)]{0,80}\)", "", src)
    num_re = re.compile(r"(?<![\d.])(\d[\d,]*(?:\.\d+)?)(?!\d|\s?(?:월|주|년|일|차|째|개|곳|명))")
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        for m in _PAIR_SUBJ_RE.finditer(sent):
            a, b, suf, n, unit = m.group(1), m.group(2), m.group(3) or "", m.group(4), m.group(5) or ""
            if not re.search(r"(?<![\d.])" + re.escape(n) + r"(?!\d)", src):
                continue
            # 11-21: 단위가 있으면 같은 단위의 숫자끼리만 견준다. "전남·광주도 2.1배"를 기사의
            # "전남·광주도 분양가가 1934만원"과 견줘 잘못 잡았다.
            nre = (re.compile(num_re.pattern + r"(?=\s?" + re.escape(unit) + ")") if unit else num_re)
            bad = []
            for w in (a, b):
                firsts = []
                for h in re.finditer(re.escape(w + suf), flat):
                    nm = nre.search(flat, h.end(), h.end() + 40)
                    if nm:
                        firsts.append(nm.group(1).replace(",", ""))
                if firsts and n.replace(",", "") not in firsts:
                    bad.append((w, firsts[0]))
            if len(bad) == 1:
                w, v = bad[0]
                out.append((sent.strip()[:40], f"기사에서 '{w}{suf}'은 {v}인데 대본은 {n}으로 묶었다"))
                break
    return out


# 기사가 내려간다(개선·둔화)고 쓴 숫자를 대본이 치솟았다고 한 문장. 11-16 초안: 기사는 서울
# 전세수급지수가 "7월 128.1까지 올랐다가 이후 개선세 … 11월 둘째 주에도 120.2"였는데 대본은
# "서울도 11월 120.2 … 치솟았습니다"였다.
_STRONG_UP_RE = re.compile(r"치솟|급등|폭등|뛰었|껑충")
_SRC_EASE_RE = re.compile(r"개선세|개선되|하락|떨어|내려|내렸|둔화|낮아|줄었|꺾")
_SRC_UPWORD_RE = re.compile(r"올랐|상승|뛰|치솟|급등|높아|늘었|증가|최고")


def _reverse_direction_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_sents = [x for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        if not _STRONG_UP_RE.search(sent):
            continue
        for m in re.finditer(r"\d[\d,]*\.\d+|\d[\d,]{2,}", sent):
            n = m.group(0).replace(",", "")
            hits = [x for x in src_sents if re.search(r"(?<![\d.])" + re.escape(n) + r"(?![\d])", x.replace(",", ""))]
            if not hits:
                continue
            def ease_after(x: str) -> bool:
                # 숫자 바로 앞 절이 '개선·하락' 쪽이고 그 뒤에 다시 오른다는 말이 없으면 내림으로 본다.
                pos = x.replace(",", "").find(n)
                before = x.replace(",", "")[:pos]
                e = list(_SRC_EASE_RE.finditer(before))
                return bool(e) and not _SRC_UPWORD_RE.search(before[e[-1].end():])
            if all(ease_after(x) for x in hits):
                out.append((sent.strip()[:40], f"기사는 {n}을 내려가는 흐름으로 썼는데 대본은 치솟았다고 했다"))
                break
    return out


# 원인을 하나로 못 박은 문장. 11-17 초안: 기사는 "서울의 상승률 둔화는 강남권 하락 영향이
# 큰 것으로 해석된다"였는데 대본은 "서울은 강남권 하락 영향일 뿐"이었다.
_ONLY_CAUSE_RE = re.compile(r"(?:영향|때문|탓|효과|착시)일\s?뿐")


def _only_cause_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    if "뿐" in (source_text or ""):
        return []
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        m = _ONLY_CAUSE_RE.search(sent)
        if m:
            out.append((sent.strip()[:40], f"기사는 원인을 '{m.group(0)}'처럼 하나로 단정하지 않았다"))
    return out


# 이번 달을 '지난 N월'이라고 쓴 문장. 11-18 초안(11월): "지난 11월, 광교 단지에 2만 명이
# 몰려". 이번 달 일이라 '지난 11월'이면 작년 11월로 들린다.
def _this_month_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    mon = _now_kst().month
    pat = re.compile(rf"(?<![해년])\s?지난\s?{mon}월")
    if pat.search(source_text or ""):
        return []
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        if pat.search(sent):
            out.append((sent.strip()[:40], f"지금이 {mon}월인데 '지난 {mon}월'이라고 했다"))
    return out


# 확인하라는 끝맺음에 기사에 없는 기관·시스템을 댄 문장. 11-17 초안: 한국부동산원 통계 기사에
# "국토교통부 실거래가 시스템에서 현황을 꼭 확인하세요"를 붙였다.
_CTA_RE = re.compile(r"확인하(?:세요|셔야|십시오|시길)|확인해\s?(?:보세요|두세요)")
_CTA_ORG_RE = re.compile(r"국토교통부|국토부|한국부동산원|부동산원|실거래가?\s?(?:공개\s?)?시스템|청약홈|"
                         r"주택도시보증공사|HUG|LH|정부24|홈택스|인터넷등기소|복지로|마이홈")


def _cta_source_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        if not _CTA_RE.search(sent):
            continue
        for m in _CTA_ORG_RE.finditer(sent):
            if m.group(0) not in src:
                out.append((sent.strip()[:40], f"기사에 없는 '{m.group(0)}'에서 확인하라고 했다"))
                break
    return out


# 기사가 "~한 측면도 있다"로 쓴 원인을 대본이 "영향이 크다"로 키운 문장. 11-18 재생성본:
# 국토부 관계자 "연립·다세대주택 전셋값이 다시 올라온 측면도 있다"가 대본에서 "다시 오른
# 영향도 크다고 덧붙였죠"가 됐다.
# '큰·컸·커'도 같은 말이다. 11-30 기사 "영향이 큰 것으로 분석된다"를 못 읽어 옮긴 문장이 걸렸다.
_BIG_CAUSE_RE = re.compile(r"(?:영향|요인|측면|원인|탓)[이도가은는]?\s?(?:가장\s?|매우\s?|더\s?)?(?:크|큰|컸|커)")


def _big_cause_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    if _BIG_CAUSE_RE.search(source_text or ""):
        return []
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        m = _BIG_CAUSE_RE.search(sent)
        if m:
            out.append((sent.strip()[:40], f"기사는 원인이 크다고 하지 않았는데 대본은 '{m.group(0)}'라고 했다"))
    return out


# 기사가 '임대료'(전세 포함)라고 쓴 숫자를 대본이 '월세'로 바꾼 문장. 11-18 재생성본: 기사
# "월급 100만원을 벌면 17만원을 임대료로 내는 셈"이 대본에서 "17만 원이 월세로 나가는 셈"이
# 됐다. 대본 문장의 숫자 둘 이상이 함께 든 기사 문장이 모두 '임대료'만 쓰면 잡는다.
def _rent_word_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_sents = [x for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        if "월세" not in sent:
            continue
        unit = r"\d+(?:\.\d+)?(?:억|만)?원"
        nums = set(re.findall(unit, sent.replace(" ", "")))
        if len(nums) < 2:
            continue
        hits = [x for x in src_sents
                if len(nums & set(re.findall(unit, x.replace(" ", "")))) >= 2]
        if hits and all("임대료" in x and "월세" not in x for x in hits):
            out.append((sent.strip()[:40], "기사는 '임대료'(전세 포함)라고 썼는데 대본은 '월세'라고 했다"))
    return out


# 기사가 '~로 해석된다·풀이된다'로 쓴 원인을 대본이 "~탓입니다"로 못 박은 문장. 11-19 재생성본:
# 기사는 "서울의 상승률 둔화는 강남권 하락 영향이 큰 것으로 해석된다"였는데 대본은 "서울 집값 겉만
# 둔화, 강남 3구 하락 탓입니다"였다. 대본 문장과 낱말 2개 이상 겹치고 원인 말(탓·때문·영향·결과)이
# 든 기사 문장이 모두 해석·풀이·분석으로 쓰였으면 잡는다.
_SCRIPT_CAUSE_END_RE = re.compile(r"(?:탓|때문|영향|결과)(?:입니다|이죠|이에요|이다)[.!]?\s*$")
_SRC_CAUSE_WORD_RE = re.compile(r"탓|때문|영향|결과|여파")
_SRC_READING_RE = re.compile(r"해석|풀이|분석|것으로\s?보|으로\s?보인|추정|관측|평가")


def _cause_hedge_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_st = [(x, _stems(x)) for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not _SCRIPT_CAUSE_END_RE.search(sent):
            continue
        st = _stems(sent)
        cands = [x for x, ss in src_st if len(st & ss) >= 2 and _SRC_CAUSE_WORD_RE.search(x)]
        if cands and all(_SRC_READING_RE.search(x) for x in cands):
            out.append((sent[:40], "기사는 원인을 '~로 해석된다'로 썼는데 대본은 단정했다"))
    return out


# 기사 제목의 말을 기관 발언처럼 따옴표로 붙인 유튜브 제목. 11-19 재생성본: 기사 제목 "서울 집값
# 식으니⋯ 경기도 매매·전세·월세 강세"가 제목에서 '한국부동산원 "서울 집값 식으니"'가 됐다.
_TITLE_OWNER_RE = re.compile(r"^\s*([가-힣A-Za-z0-9·]{2,14})\s?[\"“'‘]([^\"”'’]{2,30})[\"”'’]")


# 말한 이와 따옴표 사이에 말이 끼어 있는 꼴. 12-15 초안: 기사 제목 "서울 아파트 토지거래허가 신청 월간
# 최저…"가 유튜브 제목에서 '서울시가 확인해 줬다 "토지거래허가 신청 월간 최저"'가 됐다.
_TITLE_OWNER_LOOSE_RE = re.compile(r"^\s*([가-힣A-Za-z0-9·]{2,14}?)(?:이|가|은|는)?\s[^\"“'‘]{0,16}[\"“'‘]([^\"”'’]{2,30})[\"”'’]")


def _title_owner_problems(youtube_title: str, art_title: str, body: str) -> list[str]:
    m = _TITLE_OWNER_RE.search(youtube_title or "") or _TITLE_OWNER_LOOSE_RE.search(youtube_title or "")
    if not m:
        return []
    q = m.group(2).strip()
    # 기사 제목에서도 따옴표 안에 있던 말이면 기사가 이미 누군가의 말로 단 것이다
    # (10-08 '장관 "연말가면 서울 집값 진정"'). 따옴표 없이 기사 제목의 서술이었을 때만 잡는다.
    if re.search(r"[\"“'‘][^\"”'’]*" + re.escape(q), art_title or ""):
        return []
    if q in (art_title or "") and q not in (body or ""):
        return [f"기사 제목의 '{q}'를 {m.group(1)}의 말처럼 붙였다"]
    return []


# 기사가 '상대적으로 ~에게 유리할 수 있다'고 쓴 것을 대본이 '~에게만 유리하다'로 좁힌 문장.
# 11-20 초안: 기사 "상대적으로 자금 여력이 풍부한 수요자에게 유리한 청약 환경이 조성될 수 있다는
# 지적"이 대본에서 "현금 부자에게만 유리하다는 지적입니다"가 됐다.
_ONLY_GAIN_RE = re.compile(r"(?:에게|들|에)만\s?(?:유리|이득|혜택이|좋은|돌아)")


def _only_gain_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    if _ONLY_GAIN_RE.search(source_text or ""):
        return []
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        m = _ONLY_GAIN_RE.search(sent)
        if m:
            out.append((sent.strip()[:40], f"기사에 없는 '{m.group(0)}'로 대상을 좁혔다"))
    return out


# 기사가 'N배 안팎·가까이'로 쓴 배수를 대본이 'N배를 (훌쩍) 넘었다'로 키운 문장. 11-21 초안:
# 기사는 지방 분양가가 시세의 "두 배 안팎"(경남·강원 1.98배)이었는데 대본은 "두 배를 훌쩍
# 넘었습니다"였다.
_OVER_MULT_RE = re.compile(r"(두|세|네|다섯|\d+(?:\.\d+)?)\s?배를?\s?(?:훌쩍\s?|크게\s?|훨씬\s?)?(?:넘|웃돌|초과)")


def _mult_overstate_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        m = _OVER_MULT_RE.search(sent)
        if not m:
            continue
        w = re.escape(m.group(1))
        if re.search(w + r"\s?배를?\s?(?:훌쩍\s?|크게\s?|훨씬\s?)?(?:넘|웃돌|초과)", src):
            continue
        if re.search(w + r"\s?배\s?(?:안팎|가까이|정도|수준|에\s?육박|에\s?가까)|약\s?" + w + r"\s?배", src):
            out.append((sent.strip()[:40], f"기사는 '{m.group(1)} 배 안팎'인데 대본은 넘었다고 했다"))
    return out


# 기사에 없는 '집값'을 끌어온 문장. 11-24 초안: PF 자기자본 규제 기사(가격 얘기 없음)에
# "내년 집값 흔들 진짜 이유"를 붙였다. 기사에 집값·가격을 뜻하는 말이 하나도 없을 때만 본다.
_PRICE_WORD_RE = re.compile(r"집값|아파트값|주택\s?가격|매매\s?가|시세|가격|값이|값은|값도|전셋값|분양가")
_SCRIPT_HOUSE_PRICE_RE = re.compile(r"집값|아파트값|주택\s?가격")


def _injected_price_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    if _PRICE_WORD_RE.search(source_text or ""):
        return []
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        m = _SCRIPT_HOUSE_PRICE_RE.search(sent)
        if m:
            out.append((sent.strip()[:40], f"기사는 가격을 다루지 않는데 '{m.group(0)}'을 끌어왔다"))
    return out


# 사람(평론가·교수 등)이 따옴표로 한 말을 누구 말인지 빼고 진행자 말처럼 옮긴 문장. 11-25 초안:
# 윤지해 부동산평론가의 "오피스텔은 자본 차익보다 임대 수익을 목적으로 하는 자산"이 대본에서
# "자본 차익보다 임대 수익을 노리는 투자 상품인 오피스텔의 특성상 높은 금리는 매수 심리를
# 위축시킬 수밖에 없습니다"가 됐다. _opinion_problems는 '전망·우려' 같은 의견 표지가 있는
# 따옴표만 보므로 이런 설명형 발언을 놓친다. 기관 발표(부동산원 등)는 보지 않는다.
# 성만 쓴 꼴("정 대표는")도 본다. 12-08 초안: 기사는 첫 언급 뒤로 "정 대표는 \"전세자금대출이 많이
# 나오지 않다 보니 반전세로 계약하는 분들이 많다\""처럼 성만 썼는데, 이름을 두 글자 이상으로만 찾아
# 대본의 "전세자금대출이 많이 나오지 않아 … 반전세 계약도 늘고 있습니다"를 놓쳤다.
_PERSON_BEFORE_QUOTE_RE = re.compile(
    r"([가-힣]{1,4})\s?(?:[가-힣A-Za-z]{0,12}\s)?[가-힣]{0,8}(평론가|교수|위원|대표|연구원|소장|팀장|실장|"
    r"애널리스트|전문가|센터장|이사|변호사|세무사|회계사|중개사)\s?(?:은|는|이|가)?\s*$")


def _uncited_expert_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    spans = []
    for m in re.finditer(r"[“\"]([^”\"]{10,200})[”\"]", src):
        pm = _PERSON_BEFORE_QUOTE_RE.search(src[max(0, m.start() - 40):m.start()])
        if pm:
            # 한 글자(성)는 다른 낱말에 흔히 들어 있어("정부", "결정") 직함을 붙여 찾는다.
            name = pm.group(1) if len(pm.group(1)) >= 2 else f"{pm.group(1)} {pm.group(2)}"
            spans.append((m.group(1), name))
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not sent or _SCRIPT_ATTR_RE.search(sent) or _Q_END_RE.search(sent):
            continue
        st = _stems(sent)
        for sp, name in spans:
            if name in sent:
                continue
            if (len(st & _stems(sp)) >= OPINION_SHARED_STRONG
                    and not _plain_covers(st & _stems(sp), src)):
                out.append((sent[:40], f"{name}의 따옴표 발언을 누구 말인지 빼고 옮겼다: \"{sp[:30]}\""))
                break
    return out


# 조건을 단 채 결과를 단정한 문장. 11-26 초안: 기사는 전문가들이 "입주 물량 감소 … 이사 철
# 수요까지 겹치면 전세가격 상승 압력이 더 커질 수 있다고 내다봤다"였는데 대본은 "겹치면 전세가
# 상승 압력은 더 커집니다"였다. _conditional_problems는 대본에 '~면'이 있으면 건너뛰므로 따로 본다.
# 끝 동사의 마지막 글자는 받침만 달라도 같은 말로 본다(커집니다 / 커질).
def _syllable_any_coda(ch: str) -> str:
    c = ord(ch) - 0xAC00
    if not 0 <= c < 11172:
        return re.escape(ch)
    base = 0xAC00 + c - c % 28
    return f"[{chr(base)}-{chr(base + 27)}]"


# 기사가 '~에 따라 최대 N'으로 조건을 단 수치를 대본이 조건 없이 '최대 N'으로 말한 문장. 12-23 초안:
# 기사는 남혁우 연구원의 "자녀 수에 따라 최대 20년까지 거주할 수 있어"였는데 대본은 "최대 20년까지
# 거주할 수 있어"였다. 누구나 20년 사는 것처럼 들린다.
_COND_MAX_RE = re.compile(
    r"([가-힣]+(?:\s[가-힣]+)?)\s?에\s?따라\s?(최대|최장|최고|최소|최저)\s?(\d[\d,.]*)\s?([가-힣%])")
_SCRIPT_COND_RE = re.compile(r"따라|따른|별로|경우|조건|[가-힣]면\s")


def _condition_dropped_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    out, seen = [], set()
    for m in _COND_MAX_RE.finditer(source_text or ""):
        cond, q, num, unit = m.groups()
        pat = re.compile(rf"{q}\s?{re.escape(num)}\s?{re.escape(unit)}")
        for sent in _CHECK_SPLIT_RE.split(script or ""):
            sent = sent.strip()
            if sent and sent not in seen and pat.search(sent) and not _SCRIPT_COND_RE.search(sent):
                seen.add(sent)
                out.append((sent[:40], f"기사는 '{cond}에 따라 {q} {num}{unit}'인데 대본은 조건을 뺐다"))
    return out


# 모집 규모로 쓴 숫자를 몰린 사람 수로 말한 문장. 12-28 초안: 기사는 "SH가 지난 9월 공가 입주자
# 1675가구와 예비 입주자 2146가구를 모집한 결과 평균 9.5대1의 경쟁률"이었는데 대본은 "1675가구
# 모집에 예비 입주자 2146가구가 몰려 평균 9.5대1"이었다. 2146은 모집한 예비 입주자 수다.
_CROWD_IN_RE = re.compile(r"몰려|몰렸|몰린|몰리|신청했|신청이|신청자|지원했|지원자|접수됐|접수된|응모")
_RECRUIT_RE = re.compile(r"모집")
_COUNT_TOK_RE = re.compile(r"(\d[\d,]*)\s?(?:가구|명|호|세대|건)")


def _recruit_as_crowd_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_sents = [x for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not sent or not _CROWD_IN_RE.search(sent):
            continue
        for m in _COUNT_TOK_RE.finditer(sent):
            n = m.group(1).replace(",", "")
            if len(n) < 2:
                continue
            hits = [x for x in src_sents if re.search(rf"(?<![\d,]){n[:-3] + ',?' + n[-3:] if len(n) > 3 else n}(?![\d])", x)]
            if hits and all(_RECRUIT_RE.search(x) and not _CROWD_IN_RE.search(x) for x in hits):
                out.append((sent[:40], f"기사는 '{m.group(0)}'을 모집 규모로 썼는데 몰린 수처럼 말했다"))
                break
    return out


def _cond_hedge_drop_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_sents = [x for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if (not sent or not re.search(r"[가-힣]면\s", sent) or _SCRIPT_MAYBE_RE.search(sent)
                or _SCRIPT_ATTR_RE.search(sent) or _Q_END_RE.search(sent)):
            continue
        last = re.sub(r"[^가-힣]", "", sent.split()[-1])
        if not re.fullmatch(r"[가-힣]{1,3}니다", last) or last[-3] == "습":
            continue
        b = ord(last[-3]) - 0xAC00
        if not (0 <= b < 11172 and b % 28 == 17):
            continue
        stem = _pred_stem(last)
        if len(stem) < 2:
            continue
        pat = re.compile(re.escape(stem[:-1]) + _syllable_any_coda(stem[-1]))
        rest = _stems(sent)
        hits = [x for x in src_sents if pat.search(x) and len(rest & _stems(x)) >= 2]
        if hits and all(re.search(r"수\s?있|가능성|우려|전망", x) for x in hits):
            out.append((sent[:40], f"기사는 '{stem}'을 '~수 있다'로 썼는데 대본은 조건만 달고 단정했다"))
    return out


# 한 사람의 말을 '전문가들은'으로 넓힌 문장. 11-26 초안: 서진형 교수 한 사람의 "실거주 의무 정책
# 때문에 전세 물량 공급이 이뤄지지 않고"가 대본에서 "전문가들은 실거주 의무 정책이 전세 물량
# 감소를 불러 … 지적합니다"가 됐다. 대본 문장과 가장 많이 겹치는 기사 문장에 '전문가'가 없으면 잡는다.
def _plural_expert_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_st = [(x, _stems(x)) for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not re.search(r"전문가들|전문가\s?다수", sent):
            continue
        st = _stems(sent) - {"전문", "전문가", "전문가들"}
        scored = sorted(((len(st & ss), x) for x, ss in src_st), reverse=True)
        if not scored or scored[0][0] < 3:
            continue
        best = scored[0][0]
        # 기사에도 '전문가들은'으로 쓴 문장이 거의 같은 만큼 겹치면 둔다(09-29 대학가 월세 영상).
        plural = max((k for k, x in scored if re.search(r"전문가", x)), default=0)
        if plural < best - 1:
            out.append((sent[:40], "기사에서는 한 사람의 말인데 '전문가들'로 넓혔다"))
    return out


# 발표 기관을 바꿔 단 문장. 11-27 초안: 종부세 고지 현황은 재정경제부가 발표했고 국세청은
# 고지서를 보낸 곳이었는데 대본은 "국세청 발표"였다. 대본이 '○○ 발표·○○에 따르면'으로 댄
# 기관이 기사에서 발표·집계 주체로 나온 적이 없고, 다른 기관이 그 자리에 있으면 잡는다.
_ANNOUNCER_ORG_RE = re.compile(
    r"(국세청|국토교통부|국토부|한국부동산원|부동산원|재정경제부|재경부|기획재정부|기재부|금융위원회|"
    r"금융위|금융감독원|금감원|통계청|국가데이터처|한국은행|한은|KB부동산|부동산114|주택산업연구원|주산연)")
_ANNOUNCER_RE = re.compile(_ANNOUNCER_ORG_RE.pattern
                           + r"(?:이|가|은|는)?\s?(?:발표|에\s?따르면|자료|통계|집계)")


def _announcer_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        m = _ANNOUNCER_RE.search(sent)
        if not m:
            continue
        org = m.group(1)
        if org not in src:
            continue
        def announces(o: str) -> bool:
            return bool(re.search(re.escape(o) + r"[^.。]{0,40}?(?:발표|밝혔|따르면|집계|자료|조사|통계|분석)", src))
        if announces(org):
            continue
        names = set(_ANNOUNCER_ORG_RE.findall(src))
        others = [o for o in names if o != org and announces(o)]
        if others:
            out.append((sent.strip()[:40], f"기사에서 발표한 곳은 '{others[0]}'인데 대본은 '{org}'라고 했다"))
    return out



# 기사의 '대부분·일부'를 빼고 전부처럼 말한 구절. 11-29 초안: 기사는 "주택 55채를 매입한 A씨는
# 주택 대부분을 매매가격의 90% 이상에 달하는 전세보증금을 끼고 사들였다"였는데 대본은 "55채를
# 매매가 90% 이상 전세로 사들인"이었다. 대본 구절과 가장 많이 겹치는(낱말 3개 이상) 기사 구절이
# 모두 이런 범위 말을 달았는데 대본 문장에 범위 말이 하나도 없으면 잡는다. 구절은 쉼표와
# '~며'로 나눈다('~고'로 나누면 '끼고 사들였다'가 갈린다). 문장째 대면 같은 문장 다른 구절의 '대부분'이 걸린다("대부분 주택의 전세가율이
# 90% 이상이었으며 이 가운데 18채에서 압류…").
# '1일부터'의 '일부'는 범위 말이 아니다(10-01 지정 대본 "10월 1일 시행입니다").
_SRC_SCOPE_RE = re.compile(r"(?<![가-힣\d])(대부분|대다수|상당수|일부|절반)([이가을를은는도의]|에서|에)?(?=\s|$|[,.])")
_SCRIPT_SCOPE_RE = re.compile(r"대부분|대다수|상당수|(?<![가-힣\d])일부|절반|다수|여러|거의|많은|상당|몇|중\s|가운데")
_SCOPE_CLAUSE_RE = re.compile(r",\s*|(?<=[가-힣])(?:으며|이며|며)\s+")
SCOPE_MIN_SHARED = 3


def _scope_word(clause: str, script_toks: set[str]) -> str:
    """기사 구절에서 대본 구절의 낱말을 꾸미는 범위 말. 없으면 "".

    범위 말이 꾸미는 낱말이 대본에 있어야 한다. 조사가 붙은 꼴("주택 대부분을")은 앞 낱말을,
    맨 꼴이나 '의'("대부분 주택의", "일부 주택은")는 뒤 낱말을 본다. 10-14 지정 대본: 기사의 "해제
    지역 대부분이 강북이었다"는 대본의 '389곳 해제'와 같은 문장이지만 '지역'을 꾸며 대본과 무관하다.
    """
    for m in _SRC_SCOPE_RE.finditer(clause):
        josa = m.group(2) or ""
        if josa and josa != "의":
            w = re.findall(r"[가-힣]{2,}", clause[:m.start()])[-1:]
        else:
            w = re.findall(r"[가-힣]{2,}", clause[m.end():])[:1]
        if w and w[0][:2] in script_toks:
            return m.group(1)
    return ""


def _scope_drop_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    def toks(t: str) -> set[str]:
        # 숫자도 낱말처럼 센다. '55채·90%'가 같은 구절이 '수십 채'로 쓴 다른 구절보다 앞서야 한다.
        return _stems(t) | {"#" + n.replace(",", "") for n in re.findall(r"\d[\d,.]*\d|\d", t)}
    src_cl = [(c, toks(c)) for x in _SRC_SPLIT_RE.split(source_text or "")
              for c in _SCOPE_CLAUSE_RE.split(x) if c.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not sent or _SCRIPT_SCOPE_RE.search(sent):
            continue
        for cl in _SCOPE_CLAUSE_RE.split(sent):
            st = toks(cl)
            scored = [(len(st & ss), c) for c, ss in src_cl]
            best = max((k for k, _ in scored), default=0)
            if best < SCOPE_MIN_SHARED:
                continue
            tops = [c for k, c in scored if k == best]
            ws = [_scope_word(c, st) for c in tops]
            if all(ws):
                w = ws[0]
                out.append((sent[:40], f"기사는 범위를 달았는데('{w}') 대본은 전부처럼 말했다"))
                break
    return out


# 기사에서 따로 나온 두 사실을 '~아,'로 이어 원인처럼 말한 문장. 11-29 초안: 기사는 "일부 주택은
# 매매가격보다 전세보증금이 더 높았다. 9채에서는 임차권등기명령도 확인됐다."였는데 대본은 "일부는
# 전세금이 집값보다 높아, 9채에서 임차권등기명령까지 확인됐죠"였다. 형용사 '~아/어,'는 듣기에 까닭이다.
# 앞 구절과 뒤 구절이 가장 많이 겹치는 기사 문장이 서로 다르고, 뒤쪽 기사 문장에 까닭 말이 없으면 잡는다.
_ADJ_LINK_RE = re.compile(
    r"(?:높아|낮아|많아|적어|커|작아|비싸|싸|어려워|부족해|높아져|낮아져|커져|많아져|늘어|줄어)(?:서)?,\s*")
# '조사한 결과'는 까닭이 아니다(12-20 기사: "832개 단지의 매물을 조사한 결과 … 12.1% 늘었다").
_SRC_BECAUSE_RE = re.compile(r"때문|탓|따라|로\s?인해|으로\s?인해|[아어해]서\s|면서|"
                             r"(?<!조사한 )(?<!분석한 )(?<!집계한 )(?<!조회한 )결과|이에|이로")
LINK_MIN_SHARED = 2
_SRC_CAUSE_NOUN_RE = re.compile(r"원인|요인|때문|탓|로\s?인해|여파")


# 같은 꼴을 '~면서'로 이은 문장. 12-20 초안: 기사는 "매물 시장의 경우 가격 조정 움직임이 더욱
# 뚜렷하다."라고 쓰고 다음 문장에 매물 수를 댔는데, 대본은 "가격 조정 움직임이 뚜렷해지면서 …
# 매물은 1만 4010건에서 1만 5708건으로 12.1퍼센트 늘었습니다"였다. 기사에 없는 인과가 생긴다.
_MYEONSEO_LINK_RE = re.compile(r"(?<=[가-힣])면서,?\s+")


def _adj_link_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_st = [(i, x, _stems(x)) for i, x in enumerate(_SRC_SPLIT_RE.split(source_text or "")) if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        m = _ADJ_LINK_RE.search(sent)
        how = "'~아,'"
        if not m:
            m = _MYEONSEO_LINK_RE.search(sent)
            how = "'~면서'"
        if not m:
            continue
        head, tail = sent[:m.end()], sent[m.end():]

        def tops(part: str) -> tuple[int, set[int]]:
            st = _stems(part)
            sc = [(len(st & ss), i) for i, _, ss in src_st]
            b = max((k for k, _ in sc), default=0)
            return b, {i for k, i in sc if k == b}
        hb, hi = tops(head)
        tb, ti = tops(tail)
        if hb < LINK_MIN_SHARED or tb < LINK_MIN_SHARED or hi & ti:
            continue
        if any(_SRC_BECAUSE_RE.search(x) for i, x, _ in src_st if i in ti):
            continue
        # 기사가 다른 문장에서 원인을 밝혀 두었으면 통과. 10-23 올파포 기사: "전세 매물 감소의 주된
        # 원인으로는 집주인들의 실거주 요건과 세제 혜택이 꼽힌다"가 따로 있었다.
        hs, ts = _stems(head), _stems(tail)
        if any(_SRC_CAUSE_NOUN_RE.search(x) and ss & hs and ss & ts for _, x, ss in src_st):
            continue
        out.append((sent[:40], f"기사에서 따로 나온 두 사실을 {how}로 이어 원인처럼 말했다"))
    return out


# 기사는 의심이라고만 쓴 일을 저지른 일로 단정한 문장. 11-29 초안: 기사는 "국토교통부는 … 무자본
# 갭투기 형태의 전세사기 의심 사례로 분류했다"였는데 대본은 "이들은 '무자본 갭투자' 수법을
# 썼습니다"였다. 대본 문장에 저지른 일을 뜻하는 말이 있고 의심·혐의 말이 없는데, 겹치는(낱말 2개
# 이상) 기사 문장이 모두 의심·혐의·가능성으로 쓰였으면 잡는다.
_DEED_RE = re.compile(r"수법을?\s?(?:썼|쓴|동원|사용)|가로[채챘]|빼돌[렸려]|속[였여]|챙겼|저질렀|착복|횡령했|편취했|"
                      r"사기를?\s?(?:쳤|친|벌였)")
_SUSPECT_RE = re.compile(r"의심|혐의|가능성|추정|정황")
_SCRIPT_SUSPECT_RE = re.compile(r"의심|혐의|가능성|추정|정황|보고|봤|분류|따르면|[으]?로\s?보")


def _suspect_deed_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_st = [(x, _stems(x)) for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not _DEED_RE.search(sent) or _SCRIPT_SUSPECT_RE.search(sent):
            continue
        st = _stems(sent)
        hits = [x for x, ss in src_st if len(st & ss) >= 2]
        if hits and all(_SUSPECT_RE.search(x) for x in hits):
            out.append((sent[:40], "기사는 의심이라고만 썼는데 대본은 저지른 일로 단정했다"))
    return out


# 기사에 없는 '~만이' 단정. 11-29 초안이 "소중한 전세금, 꼼꼼한 확인만이 지킬 수 있습니다"로
# 맺었다. 기사에는 그런 말이 없다. 숫자 뒤 '만'("2만이")은 뺀다.
_ONLY_WAY_RE = re.compile(r"(?<![\d만천억])[가-힣]+만이(?=\s|$)")


def _only_way_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    if re.search(r"[가-힣]만이(?=\s|$)", source_text or ""):
        return []
    return [(sent.strip()[:40], f"기사에 없는 단정 '{m.group(0)}'")
            for sent in _CHECK_SPLIT_RE.split(script or "")
            for m in [_ONLY_WAY_RE.search(sent)] if m]


# 기사에 없는 '밀려났다·내몰렸다'. 사람이 떠난 까닭을 진행자가 등 떠밀린 것으로 단정한다.
# 11-30 초안: 기사는 "대출 규제와 전월세 물건 감소 등으로 '탈 서울' 현상이 거세진 것으로
# 보인다"였는데 대본은 "실수요자들은 서울 진입 대신 경기도로 밀려난 것이죠"였다. 10-04 초안의
# "서울 수요가 인접 지역으로 밀려온 것이죠"와 같은 꼴이다. 기사에 그 말이 없으면 잡는다.
_PUSHED_RE = re.compile(r"밀려[나난날났온오와]|내몰|쫓겨|떠밀")


def _pushed_out_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    if _PUSHED_RE.search(re.sub(r"\s", "", source_text or "")):
        return []
    return [(sent.strip()[:40], f"기사에 없는 '{m.group(0)}' 단정: 기사는 떠밀렸다고 하지 않았다")
            for sent in _CHECK_SPLIT_RE.split(script or "")
            for m in [_PUSHED_RE.search(sent)] if m]


# 기사에 없는 '드물다·필수다'. 12-01 초안(세종스마트시티 엘 수자인): 기사는 분양가상한제 적용,
# 실거주 의무 없음, 일반공급 최대 3곳 중복 청약을 조건으로 나열했을 뿐인데 대본은 "이 조건은
# 시장에서 매우 드뭅니다", "전략적 중복 청약 필수입니다"였다. 확인·점검을 권하는 '필수'("계약 전
# 등기부등본 확인은 필수")는 진행자 조언이라 둔다.
_RARE_RE = re.compile(r"드물|드뭅|흔치|흔하지\s?않|이례적|보기\s?드문|찾기\s?(?:힘든|어려운)|희귀")
_MUST_RE = re.compile(r"필수")
_CHECK_ADVICE_RE = re.compile(r"확인|점검|살펴|살피|챙기|따져")


def _rare_must_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        m = _RARE_RE.search(sent)
        if m and not _RARE_RE.search(src):
            out.append((sent[:40], f"기사에 없는 평가 '{m.group(0)}'"))
            continue
        if _MUST_RE.search(sent) and "필수" not in src and not _CHECK_ADVICE_RE.search(sent):
            out.append((sent[:40], "기사에 없는 '필수' 단정"))
    return out


# 주어 없는 "~다고 봅니다". 진행자 판단처럼 들린다. 12-03 초안(대한주택임대인협회 성명): 기사는
# "협회는 … 정부 방침이 기존 임대주택의 매각을 압박한다고 주장했다"였는데 대본은 "… 폐지하는
# 방침이 기존 임대주택의 매각을 압박한다고 봅니다"였다. 문장에 말한 이가 없고, 가장 많이 겹치는
# 기사 문장(낱말 3개 이상)이 남의 주장·설명으로 쓰였으면 잡는다. "저는 ~고 봅니다"는 진행자 말이라 둔다.
_SUBJECTLESS_SEE_RE = re.compile(r"(?:다고|라고|로)\s?봅니다[.!]?$")
# 말한 이를 밝힌 문장("협회는 …", "전문가들은 …", "저는 …").
_SEE_SPEAKER_RE = re.compile(
    r"저는|제가|(?:협회|정부|전문가들?|교수|위원|연구원|연구소|대표|소장|원장|장관|의원|센터장|관계자|"
    r"업계|국토부|국토교통부|서울시|한국은행|한은|조사|보고서)(?:은|는|에선|에서는|도)?\s")
_SRC_CLAIM_RE = re.compile(r"주장|밝혔|설명|강조|지적|비판|우려|분석|전망|말했")
SEE_MIN_SHARED = 3


def _subjectless_see_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_st = [(x, _stems(x)) for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not _SUBJECTLESS_SEE_RE.search(sent) or _SEE_SPEAKER_RE.search(sent + " "):
            continue
        st = _stems(sent)
        scored = [(len(st & ss), x) for x, ss in src_st]
        best = max((k for k, _ in scored), default=0)
        if best < SEE_MIN_SHARED:
            continue
        tops = [x for k, x in scored if k == best]
        if all(_SRC_CLAIM_RE.search(x) for x in tops):
            out.append((sent[:40], "기사에서는 남의 주장인데 주어 없이 '~고 봅니다'로 맺어 진행자 판단처럼 들린다"))
    return out


# 사람이 따옴표 없이 댄 숫자를 누구 말인지 빼고 사실로 말한 문장. 12-06 초안(뉴시스, 정태익
# 더하이에듀 대표 유튜브 발언): 기사는 "정 대표에 따르면 … 계약갱신요구권을 모두 사용한 가구는
# 약 5만 가구다. 이들은 … 최소 30~40%, 일부 지역에서는 60~70%까지 올려줘야 하는 상황이라는
# 것이다"였는데 대본은 "… 세입자 약 5만 가구는 … 30에서 40퍼센트 … 올려줘야 하는 상황입니다"였다.
# 따옴표 검사(_uncited_expert_problems)는 '~에 따르면', '~라는 것이다' 꼴을 못 본다. 대본 문장의
# 숫자가 든 기사 문장이 모두 사람의 말로 쓰였는데 대본 문장에 말한 이가 없으면 잡는다.
_PERSON_TITLE = (r"(?:평론가|교수|위원|대표|연구원|소장|팀장|실장|애널리스트|전문가|센터장|이사|"
                 r"변호사|세무사|회계사|중개사)")
_PERSON_SAYS_RE = re.compile(_PERSON_TITLE + r"(?:에|의)?\s?따르면|(?<![가-힣])그(?:에|의)?\s?따르면")
_INDIRECT_END_RE = re.compile(r"(?:라는|다는)\s?(?:것|얘기|설명|주장)이다\.?\s*$")


def _person_claim_sents(source_text: str) -> list[tuple[str, bool]]:
    sents = [x.strip() for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out, prev = [], False
    for x in sents:
        said = bool(_PERSON_SAYS_RE.search(x)) or (prev and bool(_INDIRECT_END_RE.search(x)))
        out.append((x, said))
        prev = said or bool(re.search(_PERSON_TITLE, x))
    return out


def _person_number_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    claims = _person_claim_sents(source_text)
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        if not sent or _SCRIPT_ATTR_RE.search(sent) or _Q_END_RE.search(sent):
            continue
        for n, u, _, _ in _qnum_tokens(sent):
            hits = [said for x, said in claims
                    if any(sn == n and su == u for sn, su, _, _ in _qnum_tokens(x))]
            if hits and all(hits):
                out.append((sent[:40], f"기사에서는 사람이 한 말인 숫자({n}{u})인데 누구 말인지 빼고 사실로 말했다"))
                break
    return out


# 기사는 '~ㄹ 수 있다는 경고'인데 대본은 지금 벌어지는 일("~고 있습니다")로 말한 문장. 12-06 초안:
# 기사 첫 문장 "전셋값은 빠르게 오르면서 내년 세입자들의 주거 불안이 커질 수 있다는 경고가
# 나왔다"가 대본에서 "… 세입자들의 주거 불안이 커지고 있습니다"가 됐다.
_PROGRESSIVE_END_RE = re.compile(r"([가-힣]{2,})고\s?있습니다[.!]?$")
_SRC_WARN_RE = re.compile(r"수\s?있|가능성|우려|경고|전망")


def _progressive_hedge_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_st = [(x, _stems(x)) for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        sent = sent.strip()
        m = _PROGRESSIVE_END_RE.search(sent)
        if not m or _SCRIPT_MAYBE_RE.search(sent) or _SCRIPT_ATTR_RE.search(sent):
            continue
        stem = m.group(1)
        pat = re.compile(re.escape(stem[:-1]) + _syllable_any_coda(stem[-1]))
        st = _stems(sent)
        cands = [x for x, ss in src_st if pat.search(x) and len(st & ss) >= 3]
        if cands and all(_SRC_WARN_RE.search(x[pat.search(x).start():]) for x in cands):
            out.append((sent[:40], f"기사는 '~ㄹ 수 있다'로 쓴 일('{stem}')을 대본은 지금 일어나는 일로 말했다"))
    return out

# 기사가 'N월 누적'으로 쓴 숫자를 N월 한 달 값처럼 말한 문장. 11-08 초안: 기사는 "10월 누적
# 통계 기준 서울 강남구 아파트값 변동률 … 한국부동산원은 -1.38%"였는데 대본은 "10월 서울 강남
# 아파트값 통계, 기관별 하락률이 …"로 열고 바로 1.38% 하락을 댔다. 10월 한 달 하락률로 들린다.
_SRC_CUM_RE = re.compile(r"(?<!\d)(\d{1,2})\s?월\s?(?:말\s?)?(?:누적|누계)")
_SCRIPT_CUM_RE = re.compile(r"누적|누계|까지|올해|연간|들어|[~∼]\s?\d{1,2}\s?월")


def _cumulative_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_sents = [x for x in _SRC_SPLIT_RE.split(source_text or "") if x.strip()]
    cum: dict[str, set[str]] = {}
    for x in src_sents:
        for m in _SRC_CUM_RE.finditer(x):
            nums = {n.replace(",", "") for n in re.findall(r"\d[\d,]*\.\d+|\d[\d,]{2,}", x[m.end():])}
            if nums:
                cum.setdefault(m.group(1), set()).update(nums)
    if not cum:
        return []
    sents = [x.strip() for x in _CHECK_SPLIT_RE.split(script or "") if x.strip()]
    out = []
    for k, sent in enumerate(sents):
        for mon, nums in cum.items():
            if not re.search(r"(?<!\d)" + mon + r"\s?월", sent) or _SCRIPT_CUM_RE.search(sent):
                continue
            near = " ".join(sents[k:k + 2]).replace(",", "")
            if any(re.search(r"(?<![\d.])" + re.escape(n) + r"(?![\d])", near) for n in nums):
                out.append((sent[:40], f"기사는 {mon}월까지 누적인데 {mon}월 한 달 값처럼 말했다"))
                break
    return out


# 한 사람의 의견을 옮긴 기사에서 그 사람 말을 진행자 말로 단정한 문장. 11-09 초안(뉴시스,
# 유튜버 정태익 대표 발언 정리): 기사는 "실거주 의무 등 주택 관련 규제가 전세 공급을
# 위축시키고 있다는 것이다", "대출을 … 투기로 보는 시각에도 우려를 나타냈다"였는데 대본은
# "전세 시장은 실거주 의무로 매물이 잠겼습니다", "무주택자의 대출을 투기로 보는 시각도
# 문제"였다. 기사 문장의 절반 이상이 남의 말이면, 출처 없는 대본 문장이 가장 많이 겹치는
# 기사 문장도 남의 말일 때 잡는다. 제목은 기자가 쓴 말이라 빼고 본다.
_SPEECH_SRC_RE = re.compile(
    r"[\"“”]|이라며|라며|다며|고\s?(?:말했|강조했|주장했|설명했|진단했|분석했|덧붙였|꼽았|봤다|"
    r"지적했|전망했|반문했|밝혔)|다는\s?(?:것이다|설명이다|주장이다|분석이다|지적이다)|"
    r"우려를\s?나타냈|입장을\s?밝혔")
_FACT_SRC_RE = re.compile(r"집계|기록했|따르면|조사|통계|발표했")
# 대본이 이미 누구 말인지 밝힌 꼴. 지정 대본 10-07 "민주당은 … 탓했습니다", 10-16 "해소하겠다고
# 했습니다", 10-20 "오세훈 시장은 … 있었다며"가 첫 판에 걸렸다.
_SCRIPT_SAID_RE = re.compile(r"다며|라며|고\s?했|탓했|비판했|반박했|지적했|요구했|촉구했|했다고|"
                             r"밝혔|말했|주장했|강조했|설명했|진단했|분석했")
HOST_VOICE_MIN_SHARED = 3
_NEXT_SAID_RE = re.compile(r"(?:밝힌|발표한|말한|전한)\s?(?:내용|것)|한\s?말")
HOST_VOICE_SPEECH_RATIO = 0.5


def _host_voice_problems(script: str, source_text: str, title: str = "") -> list[tuple[str, str]]:
    src = source_text or ""
    if title and src.startswith(title):
        src = src[len(title):]
    sents = [x for x in _SRC_SPLIT_RE.split(src) if len(x.strip()) >= 30]
    if not sents:
        return []
    speech = [bool(_SPEECH_SRC_RE.search(x)) for x in sents]
    if sum(speech) / len(sents) < HOST_VOICE_SPEECH_RATIO:
        return []
    st_src = [_stems(x) for x in sents]
    out = []
    parts = [x.strip() for x in _CHECK_SPLIT_RE.split(script or "") if x.strip()]
    for k, sent in enumerate(parts):
        # 다음 문장이 "~가 밝힌 내용입니다"로 받으면 누구 말인지 밝힌 것이다(11-14 지정 대본).
        if k + 1 < len(parts) and _NEXT_SAID_RE.search(parts[k + 1]):
            continue
        # 숫자가 든 문장은 숫자 검사들이 본다. 기관장이 밝힌 계획(겠다·도입)은 의견이 아니다
        # (10-16 HUG 사장 "사전심사제도를 도입").
        if (not sent or _SCRIPT_ATTR_RE.search(sent) or _SCRIPT_SAID_RE.search(sent)
                or _HOST_READ_RE.search(sent) or re.search(r"\d", sent)
                or re.search(r"세요|십시오|까요|나요|\?", sent)):
            continue
        st = _stems(sent)
        scored = [len(st & ss) for ss in st_src]
        best = max(scored, default=0)
        if best < HOST_VOICE_MIN_SHARED:
            continue
        tops = [i for i, k in enumerate(scored) if k == best]
        if all(speech[i] and not _FACT_SRC_RE.search(sents[i]) and not _PLEDGE_RE.search(sents[i])
               for i in tops):
            out.append((sent[:40], "기사에서는 남의 말인데 누구 말인지 빼고 단정했다"))
    return out


# 기사의 "A에서 B로 N% 감소"를 끝 값 B 없이 "A에서 … N% 줄어든"으로 옮긴 문장. 11-10 초안:
# 기사는 "2024년 1분기 3만752건에서 같은 해 3분기 2만2005건으로 반년 만에 28.4% 감소"였는데
# 대본은 내년 1분기 1만8452건 바로 뒤에 "2024년 1분기 3만 752건에서 반년 만에 28.4%가 줄어든
# 역대 최소치입니다"라고 붙였다. 28.4%가 1만8452건까지의 감소처럼 들린다.
_QTY_UNIT_PAT = r"(?:건|가구|세대|호|원|만원|억원)"
_FROM_PCT_RE = re.compile(r"(\d[\d,]*(?:\s?만\s?\d[\d,]*)?)\s?" + _QTY_UNIT_PAT + r"\s?에서([^.%]{0,30}?)(\d+(?:\.\d+)?)\s?%")


def _endpoint_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    flat_src = re.sub(r"[\s,]", "", source_text or "")
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        flat = re.sub(r"[\s,]", "", sent)
        for m in _FROM_PCT_RE.finditer(sent):
            a = re.sub(r"[\s,]", "", m.group(1))
            pct = m.group(3)
            if re.search(r"\d", m.group(2)):
                continue
            for h in re.finditer(re.escape(a) + _QTY_UNIT_PAT + r"에서", flat_src):
                seg = flat_src[h.end():h.end() + 60]
                pm = re.search(re.escape(pct) + "%", seg)
                if not pm:
                    continue
                bm = re.search(r"(\d[\d만]*)" + _QTY_UNIT_PAT + r"(?:으로|로)", seg[:pm.start()])
                if bm and bm.group(1) not in flat:
                    out.append((sent.strip()[:40],
                                f"기사는 {a}에서 {bm.group(1)}로 {pct}% 줄었다는데 끝 값을 뺐다"))
                    break
    return out


# 연간 실적과 '1~N월' 실적을 견줘 줄었다고 한 문장. 11-10 초안: "2021년 3만 건에 육박했던
# 인허가 물량은 올해 1~9월 6684가구로 뚝 떨어졌죠". 기사는 올해 1~9월이 이미 지난해 연간
# 실적을 넘었다고 썼고, 2021년과는 "비교하면 여전히 낮은 수준"이라고만 했다.
_FULL_YEAR_RE = re.compile(r"(?<!\d)20\d{2}\s?년(?!\s?\d{1,2}\s?(?:월|분기))")
_PARTIAL_RE = re.compile(r"1\s?[~∼～-]\s?\d{1,2}\s?월")
_DROP_VERB_RE = re.compile(r"떨어|줄었|줄어|감소|급감|뚝|반토막|추락")


def _partial_year_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src_ok = any(_FULL_YEAR_RE.search(x) and _PARTIAL_RE.search(x) and _DROP_VERB_RE.search(x)
                 for x in _SRC_SPLIT_RE.split(source_text or ""))
    if src_ok:
        return []
    return [(sent.strip()[:40], "연간 실적과 1~N월 실적을 견줘 줄었다고 했다")
            for sent in _CHECK_SPLIT_RE.split(script or "")
            if _FULL_YEAR_RE.search(sent) and _PARTIAL_RE.search(sent) and _DROP_VERB_RE.search(sent)]


# 기사에 없는 범위어. 10-18 초안: 기사는 "올해 주택 공급 목표는 착공 기준
# 26만8천호"라고만 썼는데(다른 매체로 보면 수도권 목표) 대본은 "전국 26만8천호"였다.
_SCOPE_RE = re.compile(r"(?<![가-힣])전국")


def _scope_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    if _SCOPE_RE.search(source_text or ""):
        return []
    return [(sent.strip()[:40], "기사에 없는 범위 '전국'")
            for sent in _CHECK_SPLIT_RE.split(script or "") if _SCOPE_RE.search(sent)]


# 시장 현상을 이름 붙이는 말. 기사에 없으면 대본이 현상을 지어낸 것이다.
# 10-20 초안: "핀셋 규제가 거래 불안과 매물 잠김을 키운 것으로 저는 읽힙니다".
# 기사에는 핀셋도 매물 잠김도 없었다. '읽힙니다'라서 인과 검사도 면했다.
_JARGON_RE = re.compile(
    r"매물\s?잠김|잠김\s?(?:현상|효과)|거래\s?절벽|패닉\s?바잉|풍선\s?효과|똘똘한\s?한\s?채|"
    r"영끌|핀셋|규제\s?폭탄|(?:세금|종부세|보유세|양도세|취득세|대출)\s?폭탄|불장|폭등장|하락장|상승장|"
    # 11-06 초안: "전세의 월세화는 이미 가속 중입니다". 기사에 월세화 얘기가 없었다.
    r"월세화|전세\s?(?:소멸|종말|실종)|"
    # 11-07 초안: "건설사들이 분양 시기를 늦추거나 물량을 줄이는 움직임이 포착됩니다".
    # 기사(주산연 분양전망지수)에 그런 움직임은 없었다. 관찰했다는 말은 기사에 있어야 한다.
    r"포착|감지되|"
    # 11-21 초안: "양극화가 심화하는 겁니다". 기사에 양극화 얘기가 없었다.
    r"양극화")


def _hype_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    src = source_text or ""
    flat = re.sub(r"\s", "", src)
    out = []
    for sent in _CHECK_SPLIT_RE.split(script or ""):
        m = _HYPE_RE.search(sent)
        if m and re.sub(r"\s", "", m.group(0)) not in flat:
            out.append((sent.strip()[:40], f"기사에 없는 폭로형 단정 '{m.group(0)}'"))
            continue
        j = _JARGON_RE.search(sent)
        if j and re.sub(r"\s", "", j.group(0)) not in flat:
            out.append((sent.strip()[:40], f"기사에 없는 시장 용어 '{j.group(0)}'"))
    return out


# 기사에서 정치인이 공개·주장한 숫자를 출처 없이 사실로 옮긴 문장.
# 10-20 초안: 기사는 "장(종태 민주당) 의원이 공개한 자료에 따르면 … 1106건에서
# 3209건으로"였는데 대본은 "국감 자료에 따르면"이었고, 같은 의원이 문제 삼은
# "비강남권 준공 물량 43% 감소"는 출처 없이 사실처럼 말했다. 반박한 서울시
# 쪽 말은 하나도 없었다.
_CLAIMANT_RE = re.compile(r"의원|야당|여당|민주당|국민의힘|조국혁신당|개혁신당|진보당")
_CLAIM_VERB_RE = re.compile(r"지적|주장|문제\s?삼|비판|공격|따졌|질타|꼬집")
# 의원실이 정부 기관에서 받은 자료는 기관 통계다. 10-08 지정 대본의 "30대 서울
# 주택 매수액의 40.1%가 대출"(의원실이 국토부에서 제출받은 자금조달계획서)은 그대로 둔다.
_OFFICIAL_SRC_RE = re.compile(
    r"(?:국토교통부|국토부|한국부동산원|부동산원|통계청|한국은행|금융위원회|금융위|금융감독원|"
    r"금감원|주택도시보증공사|HUG|한국토지주택공사|LH|서울시|행정안전부|행안부|국세청|법원)"
    r"(?:로부터|으로부터|에서|이|가)?\s?(?:제출\s?받|받은|제출한)")
# 바로 앞뒤 문장이 누구 말인지 밝히면 된다. 09-27 지정 대본: "3억원대에 강남 30평대
# 아파트를 분양할 수 있다. 전현희 의원이 … 한 말입니다."
_REPORTED_RE = re.compile(r"다는\s?겁니다|라는\s?겁니다|다는\s?거죠|라고\s?합니다|답니다|랍니다|[\"“”]")
_NUM_UNIT_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s?(%|퍼센트|[가-힣])?")


def _num_units(text: str) -> set[tuple[str, str]]:
    out = set()
    for n, u in _NUM_UNIT_RE.findall(text or ""):
        n = n.replace(",", "")
        if len(n) >= 2:
            out.add((n, "%" if u == "퍼센트" else u))
    return out


def _claimant_problems(script: str, source_text: str) -> list[tuple[str, str]]:
    segs = [x for x in _SEG_SPLIT_RE.split(source_text or "") if x.strip()]
    seg_nums = [_num_units(x) for x in segs]
    sents = [x.strip() for x in _CHECK_SPLIT_RE.split(script or "") if x and x.strip()]
    out = []
    for k, sent in enumerate(sents):
        mine = _num_units(sent)
        if not mine or _CLAIMANT_RE.search(sent) or _REPORTED_RE.search(sent):
            continue
        if any(_CLAIMANT_RE.search(sents[j]) for j in (k - 1, k + 1) if 0 <= j < len(sents)):
            continue
        hits = [i for i, ns in enumerate(seg_nums) if mine & ns]
        if not hits:
            continue

        def _claimed(i: int) -> bool:
            if _OFFICIAL_SRC_RE.search(segs[i]):
                return False
            if _CLAIMANT_RE.search(segs[i]):
                return True
            return i > 0 and bool(_CLAIMANT_RE.search(segs[i - 1])) and bool(_CLAIM_VERB_RE.search(segs[i]))
        if all(_claimed(i) for i in hits):
            out.append((sent[:40], "기사에서는 정치인이 낸 자료·주장인데 누가 말했는지 뺐다"))
    return out


# 앞 문장을 받는 말로 시작하는 문장. 앞 문장을 버리면 이 문장은 가리킬
# 것이 없어진다. 09-26 재생성본: 서초구 4.53% 문장을 버리자 바로 뒤의
# "이는 전국 평균 3.64%를 웃도는 수치입니다"만 남았다.
_BACKREF_RE = re.compile(
    # "결국 이는"처럼 접속어가 앞에 붙어도 같다(10-09: '우려' 인용을 지우자
    # "결국 이는 실수요자에게 부담"만 근거 없이 남았다).
    r"^(?:(?:결국|결국은|따라서|그래서|즉),?\s?)?"
    r"(?:이는|이건|이것은|이것이|이게|이처럼|이같은|이 같은|이에 따라|이 때문에|"
    r"이 수치|이 기록|그 결과|그만큼|"
    # "이 격차", "그 차이"처럼 앞 문장의 무엇을 가리키는 꼴 전부. 10-05
    # 재생성본: 목표 수익률 문장이 지워진 뒤 "이 격차, 결국 월세 대폭 인상으로
    # 메울 수밖에"가 가리킬 것 없이 남았다. '이재명'처럼 붙여 쓴 말은 안 걸린다.
    r"(?:이|그|이런|그런|이러한|그러한)\s[가-힣])")


def _drop_sentences_with(script: str, quotes: list[str]) -> str:
    """위조 인용이 들어간 문장만 버린다. 파이프라인은 멈추지 않는다.

    버린 문장을 받는 바로 다음 문장("이는 …")도 같이 버린다.
    """
    if not quotes:
        return script
    # 문장 끝 부호는 그대로 둔다. 12-17 초안: 질문형 팔의 첫 문장 "…이유, 아시나요?"가
    # 다른 문장을 지운 뒤 마침표로 바뀌어 질문이 아니게 됐다.
    script = script or ""
    parts, pos = [], 0
    for m in _CHECK_SPLIT_RE.finditer(script):
        seg = script[pos:m.start()].strip()
        if seg:
            end = "?" if "?" in m.group(0) else "!" if "!" in m.group(0) else "."
            parts.append((seg, end))
        pos = m.end()
    if script[pos:].strip():
        parts.append((script[pos:].strip(), "."))
    keep, dropped_prev = [], False
    for p, end in parts:
        drop = any(q in p for q in quotes) or (dropped_prev and _BACKREF_RE.match(p))
        if not drop:
            keep.append(p + end)
        dropped_prev = bool(drop)
    return " ".join(keep)


def script_defects(text: str, hay: str, title: str = "",
                   published: str = "") -> tuple[list[str], list[str]]:
    """대본을 기사와 대조한다. (문장 삭제에 쓸 바늘, 사람이 읽을 사유)를 돌려준다.

    hay는 기사 제목과 본문을 이은 글이다. generate()가 쓰는 검사 묶음을 그대로 밖에
    내놓은 것이라, 테스트와 지정 대본 회귀 검사(scripts/check_corpus.py)가 같은
    기준으로 돈다. 검사를 더할 때는 여기 한 곳에만 더한다.
    """
    q = _fake_quotes(text, hay)
    p = _pct_problems(text, hay)
    a = _unsourced_actors(text, hay)
    pr = _pair_problems(text, hay)
    c = (_causal_problems(text, hay) + _hype_problems(text, hay)
         + _year_problems(text, hay) + _count_problems(text, hay)
         + _verdict_problems(text, hay) + _range_problems(text, hay)
         + _opinion_problems(text, hay) + _link_problems(text, hay)
         + _tense_problems(text, hay) + _scope_problems(text, hay)
         + _future_problems(text, hay) + _period_problems(text, hay)
         + _duration_problems(text, hay) + _quote_speaker_problems(text, hay)
         + _stale_month_problems(text, published) + _guessed_month_problems(text, hay, published)
         + _claimant_problems(text, hay) + _qualifier_problems(text, hay)
         + _subject_problems(text, hay) + _proposal_problems(text, hay)
         + _forecast_problems(text, hay) + _absolute_problems(text, hay)
         + _empty_open_problems(text, hay) + _org_claim_problems(text, hay)
         + _hedge_drop_problems(text, hay) + _back_cause_problems(text, hay)
         + _cumulative_problems(text, hay) + _endpoint_problems(text, hay)
         + _partial_year_problems(text, hay)
         + _quoted_number_problems(text, hay)
         + _conditional_problems(text, hay)
         + _place_problems(text, hay)
         + _pair_subject_problems(text, hay) + _reverse_direction_problems(text, hay)
         + _only_cause_problems(text, hay) + _this_month_problems(text, hay)
         + _cta_source_problems(text, hay) + _big_cause_problems(text, hay)
         + _rent_word_problems(text, hay) + _cause_hedge_problems(text, hay)
         + _only_gain_problems(text, hay) + _unanswered_question_problems(text)
         + _mult_overstate_problems(text, hay) + _injected_price_problems(text, hay)
         + _uncited_expert_problems(text, hay) + _cond_hedge_drop_problems(text, hay)
         + _condition_dropped_problems(text, hay) + _recruit_as_crowd_problems(text, hay)
         + _plural_expert_problems(text, hay) + _announcer_problems(text, hay)
         + _scope_drop_problems(text, hay) + _adj_link_problems(text, hay)
         + _suspect_deed_problems(text, hay) + _only_way_problems(text, hay)
         + _pushed_out_problems(text, hay) + _rare_must_problems(text, hay)
         + _subjectless_see_problems(text, hay)
         + _person_number_problems(text, hay) + _progressive_hedge_problems(text, hay)
         + _host_voice_problems(text, hay, title)
         + _dequoted_title_problems(text, title)
         + _direction_problems(text))
    return (q + [n for n, _ in p] + a + [n for n, _ in pr] + [n for n, _ in c],
            [f'없는 인용: "{x}"' for x in q] + [r for _, r in p]
            + [f"기사에 없는 주체: {x}" for x in a] + [r for _, r in pr]
            + [r for _, r in c])


# 지정 대본 86편(09~12월)의 가장 긴 문장이 98자다. 자막은 문장 단위로 잘린다.
SENT_MAX_CHARS = 105


def _shape_problems(script: str, title_q: bool = False) -> list[str]:
    """대본 모양 문제(사람이 읽을 사유). 사실 대조와 따로 본다."""
    sents = [x.strip() for x in _CHECK_SPLIT_RE.split(script or "") if x.strip()]
    out = []
    long = [len(x) for x in sents if len(x) > SENT_MAX_CHARS]
    if long:
        out.append(f"{SENT_MAX_CHARS}자 넘는 문장 {len(long)}개({max(long)}자)")
    if len(script or "") < SCRIPT_CHARS_MIN:
        out.append(f"{len(script or '')}자로 짧다({SCRIPT_CHARS_MIN}자 이상)")
    if title_q and not re.match(r"[^.!?]{4,}?(?:\?|까요|나요|가요|ㄹ까|을까|일까)", script or ""):
        out.append("질문형 제목 팔인데 첫 문장이 질문이 아니다")
    return out


_GAVE_VERB_RE = re.compile(r"^\s*([가-힣A-Za-z0-9·]{2,14}?)(?:이|가)\s?(?:확인|밝혀|알려|공개|인정)해?\s?줬다\s*")


_Q_PERIOD_RE = re.compile(r"(까|까요|나요|가요|는지요|습니까)\.(?=\s|$)")


def _question_marks(script: str) -> str:
    """'…아시나요.'처럼 묻는 꼴인데 마침표로 끝난 문장을 물음표로 바꾼다."""
    return _Q_PERIOD_RE.sub(r"\1?", script or "")


def _first_question(script: str, limit: int = 38) -> str:
    """대본 첫 문장이 질문꼴이면 물음표로 끝나는 제목으로, 아니면 ""."""
    sents = [x.strip() for x in re.split(r"(?<=[.!?])\s+", script or "") if x.strip()]
    if not sents:
        return ""
    q = sents[0].rstrip(".!")
    if not re.search(r"(?:까요|나요|가요|ㄹ까|을까|일까|는지요|습니까)\??$", q):
        return ""
    q = q if q.endswith("?") else q + "?"
    return q if len(q) <= limit else ""


def generate(art) -> ShortPlan:
    body = (getattr(art, "summary", "") or "").strip()
    has_body = len(body) >= MIN_BODY_FOR_STATS
    prompt = PROMPT.format(
        title=getattr(art, "title", ""),
        source=getattr(art, "source", ""),
        # 본문 추출을 고친 뒤 실제 본문이 1,000~2,000자로 들어온다.
        # 1,200자에서 자르면 기사 후반의 수치를 통째로 못 본다.
        summary=(body or getattr(art, "title", ""))[:2200],
        chars_min=SCRIPT_CHARS_MIN,
        chars_max=SCRIPT_CHARS_MAX,
        sec_min=round(SCRIPT_CHARS_MIN / CHARS_PER_SEC),
        sec_max=round(SCRIPT_CHARS_MAX / CHARS_PER_SEC),
    )
    note(f"대본 길이 모드: {SCRIPT_LEN_MODE} "
         f"({SCRIPT_CHARS_MIN}~{SCRIPT_CHARS_MAX}자, 상한 {SCRIPT_CHARS_CAP}자)")
    # 본문 확보에 실패하는 날이 있다(구글뉴스 리다이렉트 해소 실패). 그때
    # 수치 3개를 요구하면 모델이 기사에 없는 숫자를 지어낸다 — 2026-09-15
    # 실측에서 본문 0자인데 "25만 가구대", "10주 연속", "150만원"이 나왔다.
    # 뉴스 채널에서 이건 조회수보다 훨씬 비싼 실수다. 근거가 없으면 요구하지
    # 않는다.
    if not has_body:
        prompt += ("\n\n[본문 없음 — 최우선] 이 기사는 본문을 확보하지 못했다. "
                   "제목에 있는 사실만 쓰고, 기사에 없는 수치·기관명·날짜·인용을 "
                   "절대 지어내지 말 것. 규칙 17의 '수치 최소 3개'는 이 경우 "
                   "적용하지 않는다. 숫자가 없으면 없는 대로, 사실만으로 써라.")
        note(f"대본: 기사 본문 {len(body)}자 → 수치 강제 해제(날조 방지)")
    # 제도·조건이 바뀌는 기사는 조건 정리형으로 쓴다. 피드에서 밀려도 검색으로 오래
    # 들어온다(11-01 성적 분석: "청년 전세대출 보증 만 39세까지 확대, 조건 정리" 629회 중
    # 94%가 검색). 제목에 제도 이름과 '조건·대상'을 넣어야 검색에 걸린다.
    from src.collector.news import is_rule_change
    if is_rule_change(getattr(art, "title", "")):
        prompt += ("\n\n[제도·조건 기사] 이 기사는 시청자에게 적용되는 제도·조건이 바뀌는 "
                   "내용이다. 대본은 '무엇이 바뀌나, 누가 대상인가, 언제부터, 무엇을 확인할까' "
                   "순서로 기사에 있는 조건만 정리한다. youtube_title에는 제도 이름과 '조건'이나 "
                   "'대상' 같은 검색어를 넣는다.")
        note("대본: 제도·조건 기사 → 조건 정리형으로 요청")
    # 실험: 끝맺음 질문. 좋아요·댓글이 10월에 줄었다(좋아요 비율 8월 0.91%, 10월 0.30%).
    from src.experiments import arm as exp_arm
    # 실험: 질문형 제목(11-19). on 팔은 규칙 12(따옴표 인용 + 주체)를 쓰지 않는다.
    title_q = exp_arm("title_q") == "on"
    if title_q:
        prompt += ("\n\n[제목·첫 문장 — 질문형, 규칙 12보다 우선] youtube_title은 기사 헤드라인을 "
                   "옮기거나 '누가 무슨 말을 했다' 꼴로 쓰지 않는다. 세입자·실수요자가 '내 돈·내 집에 "
                   "무슨 일인가' 하고 멈출 질문 하나로 쓴다. 25자 안팎, 물음표로 끝낸다. 따옴표는 "
                   "쓰지 않는다. 질문에 숫자를 넣으면 기사 숫자를 그대로 쓴다(예: '월급 100만원 중 "
                   "17만원이 임대료?'). script의 첫 문장도 같은 질문으로 시작하고, 둘째 문장부터 "
                   "기사 사실로 답한다. 질문이 기사에 없는 사실을 암시하면 안 된다. 제도·조건 기사면 "
                   "질문에 제도 이름을 넣는다(예: '청년 전세대출 보증, 나도 대상일까?').")
    if exp_arm("outro_q") == "on":
        prompt += ("\n\n[끝맺음] script의 마지막 문장은 시청자에게 묻는 짧은 질문 하나로 "
                   "끝낸다. 기사 사실을 바꾸지 않고 시청자 자신의 상황을 묻는다(예: '여러분이 "
                   "사는 곳 전세 매물은 어떤가요?'). 사거나 팔 생각을 묻지 않는다.")
    raw = _gemini(prompt)
    data = _parse_json(raw) if raw else None
    if not data or not data.get("script"):
        log.info("대본: 폴백 사용")
        return _fallback_plan(art)

    # 수치가 없는 대본은 이 채널에서 쓸모가 없다. 상위 영상은 전부 제목에
    # 숫자가 있고, 화면 중앙 숫자 카드도 대본 수치에서 뽑는다. 실측(2026-09-14)
    # 에서 21개 구절에 수치가 0개인 대본이 나와 콜아웃이 한 개도 안 떴다.
    # 한 번만 더 요청하고, 그래도 없으면 그대로 간다(파이프라인은 멈추지 않는다).
    if has_body and _count_stats(str(data.get("script", ""))) < MIN_STATS:
        log.info(f"대본에 수치가 {_count_stats(str(data.get('script','')))}개뿐 → 재요청")
        raw2 = _gemini(prompt + "\n\n[재작성] 앞선 초안에 구체적인 수치가 없었다. "
                                "기사에 있는 숫자를 단위와 함께 최소 3개 넣어 다시 써라.")
        data2 = _parse_json(raw2) if raw2 else None
        if data2 and data2.get("script"):
            if _count_stats(str(data2["script"])) > _count_stats(str(data["script"])):
                data = data2
        log.info(f"  재요청 결과 수치 {_count_stats(str(data.get('script','')))}개")

    # 대본 모양. 12-02 초안(공공매입임대 추진 방안)은 115자·112자짜리 문장 셋, 297자로 왔고,
    # 질문형 제목 팔인데 첫 문장이 질문이 아니었다. 기사 문장을 이어 붙인 요약이라 자막이 세
    # 덩어리로만 떴다. 한 번 다시 쓰게 하고, 모양 문제가 줄면 그쪽을 쓴다.
    shape = _shape_problems(str(data.get("script", "")), title_q)
    if shape:
        log.info(f"대본 모양: {shape} → 재요청")
        raw_s = _gemini(prompt + "\n\n[재작성 — 대본 모양] 앞선 초안의 문제: " + " / ".join(shape)
                        + f". 기사 문장을 이어 붙이지 말고 말하듯 짧은 문장으로 나눠 "
                        f"{SCRIPT_CHARS_MIN}~{SCRIPT_CHARS_MAX}자로 다시 써라. 한 문장은 "
                        f"{SENT_MAX_CHARS}자를 넘기지 않는다.")
        data_s = _parse_json(raw_s) if raw_s else None
        if data_s and data_s.get("script"):
            shape2 = _shape_problems(str(data_s["script"]), title_q)
            if (len(shape2) < len(shape)
                    and _count_stats(str(data_s["script"])) >= min(MIN_STATS, _count_stats(str(data["script"])))):
                data = data_s
                note(f"대본 모양: {' / '.join(shape)} → 재요청으로 교체")
            else:
                note(f"대본 모양: {' / '.join(shape)} → 재요청도 실패")
        else:
            note(f"대본 모양: {' / '.join(shape)} → 재요청 실패")

    # 따옴표 검사. 한 번 다시 요청하고, 그래도 지어내면 그 문장을 버린다.
    # 제목은 기사 헤드라인을 인용하는 형식이라 본문에 제목까지 붙여서 본다.
    #
    # 제목은 재요청 사유로 쓰지 않는다. 제목 인용은 38자에 맞춰 압축되므로
    # 원문과 한 낱말만 달라도 걸린다. 그걸로 대본 전체를 다시 뽑으면 손해다.
    # 제목은 걸리면 기사 헤드라인으로 되돌린다.
    if has_body:
        hay = f"{getattr(art, 'title', '')} {body}"
        def _defects(text: str) -> tuple[list[str], list[str]]:
            return script_defects(text, hay, getattr(art, "title", ""),
                                  getattr(art, "published", ""))

        bad, why = _defects(str(data.get("script", "")))
        if bad:
            log.info(f"대본: 사실 대조 실패 {len(bad)}건 → 재요청 {why[:2]}")
            raw3 = _gemini(
                prompt + "\n\n[재작성 — 기사와 안 맞는 부분] 앞선 초안에서 다음이 기사와 "
                "다르다: " + " / ".join(why[:3]) + ".\n"
                "따옴표 안에는 기사 본문에 그대로 있는 말만 옮긴다. 기사에 없으면 따옴표를 "
                "쓰지 말고 네 해석으로 풀어 써라. 실명 인물의 발언은 기사에 있는 취지를 "
                "바꾸지 말 것 — 긍정 평가를 우려로 뒤집는 것은 허위 인용이다.\n"
                "기사에 나오지 않는 정치인·정부를 책임 주체로 끌어오지 말 것 — 기사가 "
                "서울시 정책을 다루면 비판 대상도 서울시다.\n"
                "한 문장에 넣는 숫자들은 기사의 같은 문장에서 가져온다. 서로 다른 문장의 "
                "숫자를 섞어 새 관계를 만들지 말 것 — '1년 전보다 14% 상승'과 '7개월 만에 "
                "14만원 상승'을 '1년 전보다 14만원 상승'으로 합치는 식이다.\n"
                "퍼센트는 기사가 쓴 분모를 그대로 따른다. 기사가 'A는 B의 N%'라고 썼으면 "
                "'A 중 N%가 B'로 뒤집지 말 것 — 부분과 전체를 맞바꾸는 것이다.\n"
                "기사가 나란히 쓴 두 사실을 인과로 묶지 말 것 — '대출 한도가 줄어든 가운데 "
                "아파트값이 올랐다'를 '대출 규제가 아파트값 폭등을 낳았다'로 바꾸는 식이다. "
                "해석을 하고 싶으면 '저는 ~로 봅니다'처럼 진행자 말로 쓴다. '~라는 지적이 "
                "나옵니다', '전문가들은'은 기사에 그 지적·전문가가 있을 때만 쓴다.\n"
                f"고친 문장을 빼기만 하지 말고 기사의 다른 사실로 채워 {SCRIPT_CHARS_MIN}~"
                f"{SCRIPT_CHARS_MAX}자를 지킨다."
                + (" 첫 문장은 youtube_title과 같은 질문으로 시작하고 대본 안에서 답한다." if title_q else ""))
            data3 = _parse_json(raw3) if raw3 else None
            s3 = str((data3 or {}).get("script", ""))
            # 재요청본이 사실은 맞아도 모양이 더 나빠지면 쓰지 않는다. 12-21 초안: 질문형 팔인데 첫 판은
            # 질문으로 시작했고, 사실 대조 재요청본은 평서문으로 시작한 276자였다. 제목만 질문으로 남았다.
            # 재요청본이 첫 질문만 잃었으면 첫 판의 질문을 앞에 붙여 살린다. 01-02 초안: 첫 판은 질문으로 시작했는데
            # 사실 대조 재요청본(283자, 틀린 문장 없음)은 평서문으로 시작해 버려졌고, 첫 판에서 문장을 지우니 239자(29초)였다.
            if s3 and title_q and any("질문" in w for w in _shape_problems(s3, True)):
                first_q = _CHECK_SPLIT_RE.split(str(data.get("script", "")).strip())[0].strip()
                orig = str(data.get("script", "")).strip()
                q_full = orig[:len(first_q) + 1].strip() if orig.startswith(first_q) else ""
                if (q_full and not any("질문" in w for w in _shape_problems(q_full, True))
                        and not _defects(q_full)[0] and len(s3) + len(q_full) + 1 <= SCRIPT_CHARS_CAP):
                    s3 = f"{q_full} {s3}"
                    data3["script"] = s3
                    if not str(data3.get("youtube_title", "")).rstrip().endswith("?"):
                        data3["youtube_title"] = data.get("youtube_title", data3.get("youtube_title", ""))
                    note("대본: 사실 대조 재요청본에 첫 판의 첫 질문을 붙임")
            shape3 = _shape_problems(s3, title_q) if s3 else []
            shape_ok3 = bool(s3) and len(shape3) <= len(_shape_problems(str(data.get("script", "")), title_q))
            if s3 and not _defects(s3)[0] and shape_ok3:
                data = data3
                note(f"대본: 사실 대조 실패 {len(bad)}건 → 재요청으로 교체")
            else:
                if s3 and not shape_ok3:
                    note(f"대본: 사실 대조 재요청본은 모양이 나빠 버림({' / '.join(shape3)[:50]})")
                # 재요청본이 덜 틀렸으면 그쪽에서 문장을 버린다.
                if s3 and shape_ok3 and len(_defects(s3)[0]) < len(bad):
                    data = data3
                left, lwhy = _defects(str(data.get("script", "")))
                data["script"] = _drop_sentences_with(str(data.get("script", "")), left)
                note(f"대본: 사실 대조 실패 {len(left)}건 → 해당 문장 삭제 ({lwhy[0][:40]})")
                # 지운 문장이 첫 질문의 답이었으면 질문만 남는다. 11-27 초안: "내 종부세, 158만
                # 6천 원 넘게 나올까요"의 답 문장이 분모 검사로 지워져 질문만 남았다. 질문도 지운다.
                ua = _unanswered_question_problems(str(data.get("script", "")))
                if ua:
                    data["script"] = _drop_sentences_with(str(data.get("script", "")), [n for n, _ in ua])
                    note("대본: 지운 문장이 첫 질문의 답이라 질문도 지움")
                log.info(f"  재요청도 실패 → 문장 {len(left)}건 삭제")
                # 지우고 나니 너무 짧으면 한 번 더 쓰게 한다. 10-16 초안: 안심신탁을
                # 설명하던 문장이 지워져 165자(24초)만 남았고, 제목의 주제가 영상에서 빠졌다.
                cut = str(data.get("script", ""))
                if len(cut) < SCRIPT_CHARS_MIN:
                    raw4 = _gemini(
                        prompt + f"\n\n[재작성 — 길이 부족] 기사와 안 맞는 문장을 지우니 "
                        f"{len(cut)}자만 남았다. 지운 이유: " + " / ".join(lwhy[:3]) + ".\n"
                        f"이 문제를 피해서 {SCRIPT_CHARS_MIN}~{SCRIPT_CHARS_MAX}자로 다시 써라. "
                        "기사 제목의 주제를 빠뜨리지 말고, 기사에 있는 사실(숫자, 누가 무엇을 "
                        "했는지)로 채운다. 남의 의견은 누구 말인지 밝힌다."
                        + (" 첫 문장은 youtube_title과 같은 질문으로 시작한다." if title_q else ""))
                    data4 = _parse_json(raw4) if raw4 else None
                    s4 = str((data4 or {}).get("script", ""))
                    # 모양 검사도 다시 본다. 12-14 초안: 이 재요청본이 질문형 팔인데 "… 나만 집 못
                    # 사나 불안하시죠."로 시작했고 355자였다. 첫 판은 모양 검사를 통과했었다.
                    def _shape_ok(s: str) -> bool:
                        return not any("질문" in w or "넘는 문장" in w for w in _shape_problems(s, title_q))
                    bad4 = _defects(s4)[0] if s4 else []
                    if (s4 and not bad4 and len(s4) >= SCRIPT_CHARS_MIN * 0.9 and _shape_ok(s4)):
                        data = data4
                        note(f"대본: 삭제 후 {len(cut)}자로 짧아 재요청으로 교체({len(s4)}자)")
                    else:
                        # 재요청본에도 틀린 문장이 있으면 그 문장만 버리고, 남은 것이 첫 판
                        # 삭제본보다 확실히 길면 그쪽을 쓴다. 12-17 초안(은마 이주): 280자 초안에서
                        # 숫자 짝 두 문장이 지워져 104자(11초)만 남았고 재요청본은 버려졌다.
                        s4cut = _drop_sentences_with(s4, bad4) if bad4 else s4
                        ua4 = _unanswered_question_problems(s4cut) if s4cut else []
                        if ua4:
                            s4cut = _drop_sentences_with(s4cut, [n for n, _ in ua4])
                        # 틀린 문장이 없는 재요청본은 조금이라도 길면 쓴다. 01-01 초안(HUG 양성화 주택, 본문
                        # 557자): 삭제 후 209자(24초)였고 재요청본은 사실 대조 0건에 243자였는데, 40자 문턱에 걸려 버려졌다.
                        margin = 1 if not bad4 else 40
                        if s4cut and len(s4cut) >= len(cut) + margin and _shape_ok(s4cut):
                            data = data4
                            data["script"] = s4cut
                            note(f"대본: 삭제 후 {len(cut)}자로 짧아 재요청본으로 교체"
                                 f"({len(s4)}자에서 {len(bad4)}건 삭제, {len(s4cut)}자)")
                        else:
                            why4 = (f"재요청본 {len(s4)}자, 사실 대조 실패 {len(bad4)}건"
                                    + ("" if _shape_ok(s4) else ", 모양 문제") if s4 else "재요청 응답 없음")
                            note(f"대본: 삭제 후 {len(cut)}자로 짧다(재요청도 실패: {why4})")
        if not str(data.get("script", "")).strip():
            log.info("대본: 인용 삭제 후 남은 문장이 없다 → 폴백")
            return _fallback_plan(art)
        fixed, nfix = _fix_quoted_names(str(data.get("script", "")), hay)
        if nfix:
            data["script"] = fixed
            note(f"대본: 따옴표 속 이름을 기사 표기로 교정 ({'; '.join(nfix)[:60]})")
        tbad = _fake_quotes(str(data.get("youtube_title", "")), hay)
        if tbad:
            data["youtube_title"] = _headline_title(getattr(art, "title", ""))
            note(f"제목: 기사에 없는 인용 → 기사 헤드라인으로 교체 ({tbad[0][:30]})")
        else:
            towner = _title_owner_problems(str(data.get("youtube_title", "")), getattr(art, "title", ""), body)
            if towner:
                data["youtube_title"] = _headline_title(getattr(art, "title", ""))
                note(f"제목: {towner[0][:40]} → 기사 헤드라인으로 교체")

    script = _trim_incomplete_tail(
        _cap_length(_clean_script(normalize_caption(str(data["script"]).strip()))))
    # 묻는 꼴 문장은 물음표로 끝낸다. 12-18 초안: 질문형 팔 첫 문장 "…걱정이신가요."가 마침표로 와서
    # 자막과 나레이션이 평서문으로 나갔다(제목만 물음표로 고쳐졌다).
    script = _question_marks(script)
    headline = [_clean_script(normalize_caption(h)) for h in (data.get("headline") or [])][:3]
    headline = [h for h in headline if h]
    if has_body:
        soft = [_soften_verdict(h, f"{getattr(art, 'title', '')} {body}") for h in headline]
        if soft != headline:
            note(f"배너: 기사에 없는 단정 → 물음으로 ({' / '.join(headline)[:40]})")
        # 두 줄 배너는 한 문장이다. 한 줄만 빠지면 남은 줄이 엉뚱한 말이 된다
        # ("공급 부족 역설"만 남는 식). 그럴 땐 기사 제목으로 되돌린다.
        headline = [h for h in soft if h] if all(soft) else []
    # 배너에 기사에 없는 달. 12-30 초안: 배너가 "… 조정대상지역 내년 1월 마감"이었는데 기사에는 1월이
    # 없었다(마감은 내년 12월 31일).
    if has_body and headline:
        src_flat = re.sub(r"\s", "", f"{getattr(art, 'title', '')} {body}")
        miss = [m for h in headline for m in re.findall(r"(?<!\d)(\d{1,2})\s?월", h)
                if not re.search(rf"(?<!\d){m}월", src_flat)]
        if miss:
            note(f"배너: 기사에 없는 달({', '.join(m + '월' for m in miss)}) → 기사 제목으로 ({' / '.join(headline)[:40]})")
            headline = []
    if not headline:
        headline = _split_headline(_banner_title(getattr(art, "title", "부동산 뉴스")))
    if has_body and data.get("youtube_title"):
        t = _soften_verdict(str(data["youtube_title"]), f"{getattr(art, 'title', '')} {body}")
        data["youtube_title"] = t or _headline_title(getattr(art, "title", ""))
    # 규칙 12 예시("국토부가 확인해 줬다 \"…\"")를 모델이 그대로 베꼈다(12-15 서울시, 12-16 국토부).
    # 기관이 '확인해 줬다'는 말은 기사에 없다. 예시를 고쳤고, 그래도 나오면 동사를 떼어 낸다.
    if data.get("youtube_title"):
        t0 = str(data["youtube_title"])
        t1 = _GAVE_VERB_RE.sub(r"\1 ", t0, count=1)
        if t1 != t0:
            note(f"제목: 지어 붙인 '확인해 줬다'를 뗌({t1[:30]})")
            data["youtube_title"] = t1
    # 묻는 꼴로 끝나는데 물음표가 없는 제목. 12-25 초안: "내년 입주 0인데 공공기관 이전? 세종시 전세
    # 어쩌나"는 질문형 팔 제목인데 물음표로 끝나지 않아 질문이 아닌 것으로 처리됐다.
    if title_q:
        t0 = str(data.get("youtube_title", "")).strip()
        if (t0 and not t0.endswith("?") and len(t0) < 38
                and re.search(r"(?:까|나|는가|인가|은가|는지|을지|일지)$", t0)):
            data["youtube_title"] = t0 + "?"
            note(f"실험 질문형 제목: 묻는 꼴인데 물음표가 없어 붙임({t0}?)")
    if title_q and not str(data.get("youtube_title", "")).strip()[:38].rstrip().endswith("?"):
        # 대본 첫 문장이 질문이면 그 문장을 제목으로 쓴다. 12-13 초안: 첫 문장은 "제주도 아파트가 통째로
        # 공매에 넘겨진 이유, 아시나요."였는데 제목은 "제주 대형 미분양 아파트 통째로 공매행"이라 질문형
        # 팔 표본에 헤드라인형 제목이 섞였다(12-06에도 같은 일).
        first = _first_question(script)
        if first:
            note(f"실험 질문형 제목: on 팔인데 제목이 질문이 아니라 대본 첫 질문으로 바꿈"
                 f"({str(data.get('youtube_title', ''))[:20]} → {first})")
            data["youtube_title"] = first
        else:
            note(f"실험 질문형 제목: on 팔인데 제목이 질문이 아니다({str(data.get('youtube_title', ''))[:30]})")
    # 반대로 제목은 질문인데 대본 첫 문장이 질문이 아니면 제목을 첫 문장으로 붙인다. 12-22 초안: 제목은
    # "경기 전세 매물 67% 증발, 내 전세는 안전할까?"인데 대본은 "한국부동산원에 따르면 …"으로 시작했다
    # (모양 재요청도 실패). 질문형 팔은 제목과 첫 문장이 같은 질문이어야 한다.
    elif title_q and any("질문" in w for w in _shape_problems(script, True)):
        q = _clean_script(normalize_caption(str(data.get("youtube_title", "")).strip()))[:38]
        if q.endswith("?") and len(script) + len(q) + 1 <= SCRIPT_CHARS_CAP:
            script = f"{q} {script}"
            note(f"실험 질문형 제목: 대본 첫 문장이 질문이 아니라 제목 질문을 앞에 붙임({q})")
    plan = ShortPlan(
        headline=headline,
        hook_word=_clean_script(normalize_caption(str(data.get("hook_word", headline[0].split()[0] if headline else "")))),
        highlight_sentence=_clean_script(normalize_caption(str(data.get("highlight_sentence", ""))[:30])),
        caption_script=script,
        speech_script=to_speech(script),
        youtube_title=_clean_script(normalize_caption(str(data.get("youtube_title", getattr(art, "title", "")))[:38])),
        hashtags=(data.get("hashtags") or DEFAULT_HASHTAGS)[:8],
    )
    log.info(f"대본 생성 완료: {plan.youtube_title}")
    return plan
