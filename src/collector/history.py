"""토픽 중복 방지: 이전에 사용한 토픽을 추적한다."""

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

HISTORY_FILE = Path(__file__).parent.parent.parent / "output" / "topic_history.json"


def load_history() -> list[dict]:
    """사용 이력을 로드한다."""
    if HISTORY_FILE.exists():
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    return []


def save_history(history: list[dict]) -> None:
    """사용 이력을 저장한다."""
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(
        json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def is_duplicate(
    title: str, threshold: float = 0.6, history: list[dict] | None = None
) -> bool:
    """제목이 이전에 사용된 토픽과 유사한지 확인한다.
    단순 키워드 겹침 비율로 판단 (외부 라이브러리 불필요).

    history를 넘기면 파일을 다시 읽지 않는다 — 후보 수백 건을 훑는
    collect()에서 호출마다 JSON을 재파싱하지 않게 하기 위한 것.
    """
    if history is None:
        history = load_history()
    title_words = set(title.lower().split())

    for entry in history:
        prev_words = set(entry["title"].lower().split())
        if not title_words or not prev_words:
            continue
        overlap = len(title_words & prev_words) / max(len(title_words), len(prev_words))
        if overlap >= threshold:
            return True
    return False


# 같은 사건을 다른 매체가 다른 제목으로 쓴 경우. 낱말 겹침 비율(위)로는
# 안 잡힌다. 10-02 초안이 전날 지정 대본으로 올린 LH 사장 대출규제 발언을
# 아시아경제 제목으로 다시 골랐다('LH사장 발언에 국토부 술렁' 대 '이성훈 LH
# 사장 "집값 안정 위해 대출규제 필요"'). 흔한 부동산 낱말을 빼고 남은 고유한
# 낱말이 최근 며칠 안 기록과 STORY_MIN_SHARED개 이상 겹치면 같은 사건으로 본다.
STORY_DAYS = 3
STORY_MIN_SHARED = 3
_STOP = set("""서울 수도권 경기 인천 지방 전국 아파트 주택 집값 전세 월세 매매 분양 청약
상승 하락 급등 급락 증가 감소 정부 부동산 시장 가격 거래 필요 대책 정책 규제 확대 축소
올해 내년 지난해 이번 최대 최고 최저 역대 기자 단독 종합 속보 뉴스 발표 전망 분석
있어 없어 위해 대해 통해 이후 이전 만에 가구 억원 만원 경우 관련 논란 우려 지적""".split())
_JOSA_RE = re.compile(r"(?:은|는|이|가|을|를|에|의|도|로|으로|에서|까지|부터|와|과|만|서)$")


def _story_tokens(title: str) -> set[str]:
    t = re.sub(r"[^0-9A-Za-z가-힣]+", " ", title or "")
    # 'LH사장'처럼 붙은 영문·한글을 가른다.
    t = re.sub(r"([A-Za-z]+)([가-힣])", r"\1 \2", t)
    t = re.sub(r"([가-힣])([A-Za-z]+)", r"\1 \2", t)
    out = set()
    for w in t.lower().split():
        w = _JOSA_RE.sub("", w) if len(w) > 2 else w
        if len(w) < 2 or w in _STOP or w.isdigit():
            continue
        out.add(w)
        # 붙여 쓴 네 글자 말은 두 낱말로도 센다. 11-26 초안: 11-23에 올린 "서울 청약신청 80%
        # '소형평수'"와 같은 소재("청약 신청 80% 쏠린 '소형의 반전'")를 '청약신청'과 '신청',
        # '소형평수'와 '소형'이 달라 못 걸렀다.
        if len(w) == 4 and re.fullmatch(r"[가-힣]{4}", w):
            for half in (w[:2], w[2:]):
                if half not in _STOP and not _VERBISH_RE.search(half):
                    out.add(half)
    return out


# 같은 단지·같은 소재를 며칠 간격으로 되풀이한 경우. 위 규칙(3일·낱말 셋)으로는 안
# 잡힌다. 10-23 "전세 만기 앞둔 올파포, 인근 전세난 우려"(48시간 210회) 뒤에 10-29
# "올파포 세입자 만기 보증금만 1조원"(56회)을 또 골랐다. 겹친 낱말은 '올파포·만기' 둘뿐이었다.
# 그래서 기록 전체에서 드물게 나온 낱말(SUBJECT_MAX_FREQ번 이하)만 세어, 최근 7일 안
# 기록과 둘 이상 겹치면 같은 소재로 본다. 지난 134편에 돌려 9편이 걸렸고 모두 실제 반복이었다.
SUBJECT_DAYS = 7
SUBJECT_MIN_SHARED = 2
SUBJECT_MAX_FREQ = 3
_VERBISH_RE = re.compile(r"(?:다|요|죠|까|나|고|며|서|면|게|던|한|된|할|될|운|린|른|진|친|킨|힌|낸|온|간|인)$")
_SUBJECT_STOP = set("가장 지금 이유 절반 본격화 완화 올라 이후 결과 사설 주춤 전망 만에".split())
_freq_cache: dict = {}


def _token_freq(history: list[dict]) -> dict:
    key = (id(history), len(history))
    if _freq_cache.get("key") != key:
        freq: dict = {}
        for e in history:
            for w in _story_tokens(e.get("title", "")):
                freq[w] = freq.get(w, 0) + 1
        _freq_cache.update(key=key, freq=freq)
    return _freq_cache["freq"]


def _recent_entries(history: list[dict], days: int):
    cutoff = datetime.now() - timedelta(days=days)
    for entry in history:
        if not entry.get("video_id"):
            continue      # 검증 렌더·업로드 실패 기록은 소비한 주제가 아니다
        try:
            when = datetime.fromisoformat(str(entry.get("date", ""))[:26])
        except ValueError:
            continue
        if when >= cutoff:
            yield entry


def _shared_count(a: set[str], b: set[str]) -> int:
    """겹친 낱말 수. 네 글자 붙임말과 그 반쪽은 한 낱말로 센다('공공임대'가 양쪽에 있으면
    '공공'·'임대'까지 세 번이 아니라 한 번, 한쪽 붙임말의 두 반쪽이 겹쳐도 한 번)."""
    sh = a & b
    n = len(sh)
    for c in {w for w in (a | b) if len(w) == 4 and re.fullmatch(r"[가-힣]{4}", w)}:
        parts = [p for p in (c[:2], c[2:]) if p in sh]
        if c in sh:
            n -= len(parts)
        elif len(parts) == 2:
            n -= 1
    return n


# 기사 속 숫자로 같은 자료를 다룬 기사를 가른다. 11-29 초안: 연합뉴스 "종부세 급등에 당혹스런
# 집주인들…"이 이틀 전(11-27) 영상과 같은 재경부 고지 자료(1주택자 23만1천명, 53.0%, 8만명,
# 118.0%)였는데 제목 낱말이 '종부세'만 겹쳐 못 걸렀다. 숫자는 '23만1천명'과 '23만1000명'이
# 같게 읽히도록 값으로 바꿔 센다.
NUMS_DAYS = 7
NUMS_MIN_SHARED = 3
_NUMSPAN_RE = re.compile(
    r"(?<![\d.])(\d[\d,]*(?:\.\d+)?(?:\s?[조억천만]\s?(?:\d[\d,]*(?:\.\d+)?)?)*)\s?"
    r"(%|퍼센트|명|원|가구|세대|건|배|호|채)")
_UNIT_CLASS = {"퍼센트": "%", "세대": "가구"}


def _parse_kr_number(s: str) -> float:
    total = section = 0.0
    for num, unit in re.findall(r"(\d[\d,]*(?:\.\d+)?)?\s?([조억천만]?)", s):
        if not num and not unit:
            continue
        v = float(num.replace(",", "")) if num else 1.0
        if unit == "천":
            section += v * 1000
        elif unit in ("만", "억", "조"):
            total += (section + v) * {"만": 1e4, "억": 1e8, "조": 1e12}[unit]
            section = 0.0
        else:
            section += v
    return total + section


def article_nums(text: str) -> set[str]:
    """기사 본문의 '값+단위' 묶음. 10 미만의 개수(2건, 3배 등)는 흔해서 뺀다."""
    out = set()
    for m in _NUMSPAN_RE.finditer(text or ""):
        unit = _UNIT_CLASS.get(m.group(2), m.group(2))
        try:
            v = _parse_kr_number(m.group(1))
        except ValueError:
            continue
        if v < 10 and unit != "%":
            continue
        out.add(f"{v:g}{unit}")
    return out


def is_recent_same_numbers(text: str, history: list[dict] | None = None,
                           days: int = NUMS_DAYS) -> str | None:
    """최근 영상의 기사와 숫자가 셋 이상 겹치면 그 제목."""
    if history is None:
        history = load_history()
    mine = article_nums(text)
    if len(mine) < NUMS_MIN_SHARED:
        return None
    for entry in _recent_entries(history, days):
        shared = mine & set(entry.get("nums") or [])
        # 대출 한도(15억·25억원), LTV 40% 같은 정책 기준값은 여러 기사에 되풀이된다(10-08·10-12
        # 서로 다른 기사가 이 넷을 함께 썼다). 소수점이 있거나 유효 숫자가 셋 이상인 값이 둘은
        # 겹쳐야 같은 자료로 본다.
        if len(shared) >= NUMS_MIN_SHARED and sum(_distinctive(x) for x in shared) >= 2:
            return entry.get("title", "")
    return None


def _distinctive(token: str) -> bool:
    m = re.match(r"([\d.e+]+)(.*)", token)
    if not m:
        return False
    v = float(m.group(1))
    if m.group(2) == "%" and v != int(v):
        return True
    return len(str(int(round(v))).rstrip("0")) >= 3


def is_recent_same_story(title: str, history: list[dict] | None = None,
                         days: int = STORY_DAYS) -> str | None:
    """최근 같은 사건(days일)이나 같은 소재(SUBJECT_DAYS일)를 다룬 기록이 있으면 그 제목."""
    if history is None:
        history = load_history()
    mine = _story_tokens(title)
    if len(mine) >= STORY_MIN_SHARED:
        for entry in _recent_entries(history, days):
            if _shared_count(mine, _story_tokens(entry.get("title", ""))) >= STORY_MIN_SHARED:
                return entry.get("title", "")
    freq = _token_freq(history)
    rare = {w for w in mine if not w[0].isdigit() and not _VERBISH_RE.search(w)
            and w not in _SUBJECT_STOP and freq.get(w, 0) <= SUBJECT_MAX_FREQ}
    if len(rare) >= SUBJECT_MIN_SHARED:
        for entry in _recent_entries(history, SUBJECT_DAYS):
            if entry.get("title") == title:
                continue
            if _shared_count(rare, _story_tokens(entry.get("title", ""))) >= SUBJECT_MIN_SHARED:
                return entry.get("title", "")
    return None


def record_topic(title: str, video_id: str = "", **meta) -> None:
    """사용한 토픽을 기록한다.

    meta로 넘긴 값(len_mode, script_chars 등)을 함께 남긴다. 길이 실험처럼
    코호트를 나눠 비교해야 하는 변경은 날짜로 추정하면 크론 실패·수동 재업로드
    한 번에 경계가 무너진다. 영상마다 어떤 설정으로 만들어졌는지 박아 둔다.
    """
    history = load_history()
    history.append({
        "title": title,
        "video_id": video_id,
        "date": datetime.now().isoformat(),
        **{k: v for k, v in meta.items() if v is not None},
    })
    # 최근 200개만 유지
    if len(history) > 200:
        history = history[-200:]
    save_history(history)


def filter_new_topics(titles: list[str]) -> list[str]:
    """중복되지 않는 토픽만 필터링한다."""
    return [t for t in titles if not is_duplicate(t)]
