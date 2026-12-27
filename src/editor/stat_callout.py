"""숫자 스탯 콜아웃 — 대본의 핵심 수치를 화면 중앙에 큼직하게 띄운다.

영상 중앙 빈 공간을 채우고, 부동산 뉴스의 '숫자 임팩트'를 시각화한다.
방향(상승/하락)에 따라 색·화살표를 달리해 직관적으로 보이게 한다.
"""

from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from config.settings import SHORTS_WIDTH, SHORTS_HEIGHT, VIDEO_DIR
from src.editor.fonts import font_bold, fix_glyphs

RED = (232, 50, 50)      # 상승
BLUE = (46, 130, 235)    # 하락
YELLOW = (255, 214, 10)  # 중립
DARK = (16, 16, 20)

# 강한 수치(단위 포함)만 콜아웃 대상. 단위를 넓힌다 — 예전 목록에는 천·명·
# 건·원·주·개월·제곱미터가 없어서 "200명", "3천 건", "84제곱미터"가 통째로
# 빠졌다.
_STAT_RE = re.compile(
    r"(\d[\d,\.]*)\s?"
    r"(%\s?포인트|%p|%|퍼센트\s?포인트|퍼센트|포인트|억원|억|만원|만|천|원|배|채|가구|세대(?!\s*\d?\s*주택)|"
    r"세(?![대금입율])|호|실|동|곳|명|건|위|조|평|제곱미터|㎡|개월|주(?!택)|년|일|개\s?층|층|개(?!년))")
# '5개년'은 기간이다. 11-01 지정 영상이 "최근 5개년 같은 달 평균"에서 "5개"를 숫자 카드로 띄웠다.
# 연도는 수치가 아니라 날짜다. "2024년"을 화면 한복판에 210px로 띄우면
# 숫자 임팩트가 아니라 잡음이 된다(2026-09-14 실측에서 2회 잡혔다).
_YEAR_RE = re.compile(r"^(1[89]\d{2}|20\d{2})년$")
_RANGE_HEAD_RE = re.compile(r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)\s?[~∼～]\s?$")
# 같은 구절에 여러 수치가 있으면 '센' 쪽을 띄운다. 기간(5년·2주·3개월)은
# 대개 기준일 뿐 임팩트가 아니다 — "지난 5년 평균 대비"의 5년을 화면
# 한복판에 띄워 봐야 시청자에게 남는 게 없다(2026-09-14 실측).
# 면적(84㎡·30평)도 같다. 기사의 주인공이 아니라 대상 설명이다. 같은
# 구절에 "12억"이 있으면 그쪽을 띄운다(09-25 검증: "60" 콜아웃).
# 나이(만 39세)도 대상 설명이다. 구절에 금액이 같이 있으면 금액을 띄우고,
# 나이만 있을 때 띄운다(09-30 청년 전세대출 보증 영상: 핵심 수치가 나이였다).
_WEAK_UNITS = ("년", "주", "개월", "일", "개", "제곱미터", "㎡", "m²", "평", "세")
_UP = ["오르", "올랐", "상승", "폭등", "급등", "최고", "신고가", "뛰", "올라", "증가", "늘"]
_DOWN = ["하락", "급락", "폭락", "내리", "줄", "감소", "떨어", "최저", "급감"]


# "2만 3천 가구"처럼 수가 여러 토막으로 이어지는 경우. 첫 조각만 집으면
# "2만"이 화면에 뜨는데, 실제 값은 2만 3천이라 숫자를 틀리게 보여주는 셈이다
# (2026-09-14 검증 프레임 16초 지점).
_CONT_RE = re.compile(
    r"\s?(\d[\d,\.]*\s?(?:%|억원|억|천만원|천만|만원|만|천|원|가구|세대|호|명|건|채|평|㎡))")


_TAIL_UNIT_RE = re.compile(r"\s?(?:가구|세대|명|건|채|호|원|평|㎡|개)")
# "3년 3개월"은 한 기간이다. 앞 토막만 띄우면 "3년"이 돼 사실과 달라진다
# (09-28 검증: 최장 3년 3개월 유예가 "3년"으로 떴다).
_MONTH_TAIL_RE = re.compile(r"\s?\d+\s?개월")
_MONTH_BEFORE_RE = re.compile(r"\d{1,2}\s?월\s?$")
_FROM_RE = re.compile(r"\s*(?:이하|이상|미만|초과)?\s*에서")
_BASIS_RE = re.compile(r"\s*(?:원|짜리)?\s*기준")
_DAY_SPAN_RE = re.compile(r"\s?(?:만|동안|간|이내|안에|째|치)")


def _extend(phrase: str, m: re.Match) -> str:
    """이어지는 수 조각을 흡수해 온전한 수치로 만든다."""
    out, pos = m.group(0), m.end()
    # 연도에서 시작하면 잇지 않는다. "2021년 3130만"이 한 덩어리로 떴다(09-27).
    if _YEAR_RE.match(out.replace(",", "").strip()):
        return out.strip()
    if out.rstrip().endswith("년"):
        mo = _MONTH_TAIL_RE.match(phrase, pos)
        return (out + mo.group(0)).strip() if mo else out.strip()
    while True:
        # 자릿수(조·억·만·천)로 끝날 때만 잇는다. "84㎡ 12억"은 면적과 값이지
        # 한 수가 아니다.
        if not out.rstrip().endswith(("조", "억", "만", "천")):
            break
        nxt = _CONT_RE.match(phrase, pos)
        if not nxt:
            break
        out += nxt.group(0)
        pos = nxt.end()
    # "2만 3천"처럼 자릿수 단위로 끝났으면 뒤따르는 조수사를 마저 붙인다.
    # 자릿수로 끝날 때만 본다 — 그러지 않으면 "5년 평균"의 '평'까지 붙는다.
    if out.rstrip().endswith(("만", "천", "억", "조")):
        tail = _TAIL_UNIT_RE.match(phrase, pos)
        if tail:
            out += tail.group(0)
    return out.strip()


def is_weak(big: str) -> bool:
    """기간처럼 임팩트가 약한 수치인지."""
    return big.endswith(_WEAK_UNITS)


# '하위 20%'·'상위 10%'는 잰 값이 아니라 무리를 가르는 이름이다. 10-27 초안의
# 첫 화면 카드가 "지난해 자산 하위 / 20%"였다(기사의 값은 239만원·290.1배).
_BRACKET_RE = re.compile(r"(?:상위|하위)\s?$")


def is_bracket(sentence: str, big: str) -> bool:
    """sentence에서 big이 늘 '상위·하위' 바로 뒤에 나오는지."""
    m0 = re.match(r"[\d,\.]+", big or "")
    if not m0 or not sentence:
        return False
    hits = [m.start() for m in re.finditer(r"(?<![\d.,])" + re.escape(m0.group(0)) + r"(?![\d])", sentence)]
    return bool(hits) and all(_BRACKET_RE.search(sentence[max(0, a - 4):a]) for a in hits)


# 대본 후반은 해석·결론이라 숫자가 없다. 기사의 숫자는 실거래가 문단에
# 몰려 있고, 없는 숫자를 지어내라고 할 수는 없다(규칙 17). 그래서 후반
# 구간은 숫자 대신 대본에 실제로 나온 핵심어를 띄운다. 화면을 채우면서
# 없는 사실을 만들지 않는 유일한 방법이다.
# (2026-09-15 실측: 52초 영상에서 수치 6개가 전부 14.2~25.8초에 있었다)
_KEY_TERMS = (
    "풍선효과", "공급 부족", "공급부족", "전세난", "역전세", "거래절벽", "미분양",
    "갭투자", "깡통전세", "전세사기", "신고가", "규제 완화", "규제완화",
    "대출 규제", "대출규제", "임대차 3법", "임대차3법", "재건축", "재개발",
    "분양가상한제", "토지거래허가", "보유세", "종부세", "양도세", "취득세",
    "특별공급", "청약통장", "실거주 의무", "입주 가뭄", "월세화",
    # 2026-09-16 추가. 오피스텔 월세 기사에서 구절 31개 중 핵심어가 단 1개만
    # 잡혀 후반 25초가 비었다. 실제 대본에 나오는 개념어를 채운다.
    "입주 물량", "입주물량", "공급 절벽", "공급절벽", "매물 잠김", "매물잠김",
    "전월세 전환율", "전월세전환율", "전세수급지수", "실수요자", "1인 가구",
    "시니어타운", "다운사이징", "기준금리", "금리 인상", "임대료", "보증금",
    "주거비", "분양가", "갱신청구권", "계약갱신",
    # 마지막 보루. 이 채널이 매번 다루는 개념이라 카드로 띄워도 말이 된다.
    # 긴 항목이 먼저 매칭되므로 "공급 부족"이 있으면 "공급"은 안 뜬다.
    "공급", "수요", "규제", "세금",
)


# 다른 낱말 속에 든 핵심어. "전세금으로"의 '세금'을 띄워 전세금 얘기가
# 세금 얘기처럼 보였다(10-01 청년 전세대출 영상 55초 지점).
_NOT_AFTER = {"세금": ("전", "월")}
_SUSPECT_AFTER_RE = re.compile(r"\s?(의심|혐의)")
_UNREAL_AFTER_RE = re.compile(
    r"\s?(?:신호|우려|기대|가능성|요구|목소리|주장|검토|논의|여부|에\s?신중|[은는이가]\s?(?:없|어렵|쉽지)|하지\s?않|되지\s?않)")


def pick_keyword(phrase: str) -> str | None:
    """구절에 실제로 나온 핵심어 1개. 없으면 None.

    긴 것부터 찾는다 — "공급 부족"이 있는데 "공급"만 띄우면 뜻이 달라진다.
    """
    unreal: list[tuple[int, int]] = []
    for term in sorted(_KEY_TERMS, key=len, reverse=True):
        for m in re.finditer(re.escape(term), phrase):
            if phrase[:m.start()].endswith(_NOT_AFTER.get(term, ())):
                continue
            # 건너뛴 긴 말의 일부("규제 완화"의 "규제")도 띄우지 않는다.
            if any(a <= m.start() < b for a, b in unreal):
                continue
            # 일어나지 않은 일을 가리키는 말이 뒤에 붙으면 띄우지 않는다. 12-21 지정 영상: 대본은
            # "목표치를 높이는 것만으로도 규제 완화 신호가 돼 … 우려"(당국은 완화에 신중)인데 카드에는
            # "규제 완화"만 크게 떠서 규제가 풀린 것처럼 보였다.
            if _UNREAL_AFTER_RE.match(phrase, m.end()):
                unreal.append((m.start(), m.end()))
                continue
            # 뒤에 붙은 '의심·혐의'는 같이 띄운다. 11-29 지정 영상: 자막은 "갭투기형 전세사기
            # 의심"인데 카드에는 "전세사기"만 떠서 확정된 사기처럼 보였다.
            sus = _SUSPECT_AFTER_RE.match(phrase, m.end())
            return f"{term} {sus.group(1)}" if sus else term
    return None


def unreal_after(text: str, end: int) -> bool:
    """text[end:]가 '신호·우려·검토'처럼 일어나지 않은 일을 가리키는 말로 이어지는가."""
    return bool(_UNREAL_AFTER_RE.match(text or "", end))


def rank_continues_list(prev_text: str, phrase: str) -> bool:
    """구절이 순위로 시작하고 앞 구절이 "1," "1·"로 끝나면 나열된 순위의 뒷부분이다."""
    return bool(re.match(r"\s*\d+\s?위", phrase or "")
                and re.search(r"\d\s?[,·]\s?$", prev_text or ""))


def pick_stat(phrase: str) -> tuple[str, str] | None:
    """구절에서 대표 수치 1개와 방향(up/down/flat)을 뽑는다. 없으면 None.

    연도는 제외하고, 강한 단위(%·억·가구·명 …)를 기간 단위보다 우선한다.
    """
    # 경쟁률("65.5대 1")은 그 자체가 뉴스다. 같은 구절의 면적("45㎡")보다 먼저 띄운다.
    # 11-23 지정 영상: "45㎡는 65.5대 / 1이었지만"에서 45㎡가 숫자 카드로 떴다. 자막 줄이
    # "대"에서 끊겨도 소수점이 있으면 경쟁률로 본다("30대"처럼 나이와 헷갈리지 않게).
    cr = re.search(r"(?<![\d.])(\d[\d,]*\.\d+)\s?대(?:\s?1(?!\d)|\s*$)|(?<![\d.])(\d[\d,]*)\s?대\s?1(?![\d.])", phrase)
    if cr:
        return f"{cr.group(1) or cr.group(2)}대 1", ("up" if any(k in phrase for k in _UP) else "flat")
    best, weak = None, None
    best_end = weak_end = 0
    for m in _STAT_RE.finditer(phrase):
        cand = _extend(phrase, m)
        if _YEAR_RE.match(cand.replace(",", "")):
            continue
        # 범위는 통째로 띄운다. 10-05 지정 영상: "9~15%", "3~4%대"가 "15%",
        # "4%"로 떠서 다른 숫자처럼 보였다.
        rng = _RANGE_HEAD_RE.search(phrase[:m.start()])
        if rng:
            cand = f"{rng.group(1)}~{cand}"
        # 앞 값에 단위가 붙은 범위("10억~15억원대")는 앞 값에서 통째로 잇는다. 11-22 지정
        # 영상이 "10억~15억원대 주택"에서 "10억"만 띄웠다.
        elif phrase[m.start():].startswith(cand):
            rm = re.match(r"\s?[~∼～]\s?", phrase[m.start() + len(cand):])
            nxt = rm and _STAT_RE.match(phrase, m.start() + len(cand) + rm.end())
            if nxt:
                cand = f"{cand}~{_extend(phrase, nxt)}"
        # "12월 31일"의 31일도 날짜다. 떼어 띄우면 뜻 없는 숫자가 된다(09-28 검증).
        if cand.endswith("일") and _MONTH_BEFORE_RE.search(phrase[:m.start()]):
            continue
        # "6개 구", "외곽 10개 구"는 다루는 범위의 개수지 뉴스 숫자가 아니다. 11-05·11-15
        # 영상이 "10개", "6개"를 숫자 카드로 크게 띄웠다.
        # 11-23 지정 영상: "서울 7개 단지"의 "7개"도 숫자 카드로 떴다(분석 대상 단지 수).
        if re.match(r"개\s?(?:구|자치구|시|군|동|도|지역|도시|권역|기관|부처|단지|사업장)(?![가-힣])"
                    r"|개\s?(?:구|시|군|단지)\s?(?:의|에서|에|는|가|를|을)",
                    phrase[m.end() - 1:]):
            continue
        # "1세대 1주택"은 세제 용어지 가구 수가 아니다. 자막 줄이 "1세대"에서
        # 끊겨도 띄우지 않는다.
        if cand.replace(" ", "") == "1세대":
            continue
        # '하위 20%'는 무리를 가르는 이름이지 잰 값이 아니다(is_bracket 참고).
        if _BRACKET_RE.search(phrase[max(0, m.start() - 4):m.start()]):
            continue
        # "화곡6동", "상봉13구역"처럼 글자에 붙은 숫자는 이름의 일부다. 10-11 지정
        # 영상에서 "화곡6동"의 "6동"이 숫자 카드로 떴다.
        if m.start() > 0 and re.match(r"[가-힣A-Za-z]", phrase[m.start() - 1]):
            continue
        # "모아타운 1호", "제1호", "2호선"은 순서·이름이지 수량이 아니다. 10-11 초안이
        # "1호"를 숫자 카드로 크게 띄웠다. 호는 10 이상이고 '제'·'선'이 안 붙을 때만 본다.
        if cand.endswith("호") and (
                int(re.sub(r"\D", "", cand) or 0) < 10
                or phrase[:m.start()].rstrip().endswith("제")
                or phrase[m.start() + len(cand):].startswith(("선", "기"))):
            continue
        # "29일 국무회의", "다음 달 1일부터"의 일은 날짜다. "30일 만에"처럼
        # 기간일 때만 수치로 본다(09-29 일시적 2주택 영상 제작 중 확인).
        if cand.endswith("일") and not _DAY_SPAN_RE.match(phrase[m.start() + len(cand):]):
            continue
        # "보증금 1000만원 기준"의 1000만은 조건이지 뉴스가 아니다. 크게 띄우면
        # 그게 월세처럼 보인다(09-29 대학가 원룸 영상).
        if _BASIS_RE.match(phrase[m.start() + len(cand):]):
            continue
        # "660㎡ 이하에서 1,000㎡ 미만으로"는 바뀐 뒤 값이 뉴스다. 앞 값을
        # 띄우면 옛 기준을 새 기준처럼 보여준다(09-28 제작 중 확인).
        # "최근 5년 평균", "1년 전보다"의 기간은 비교 기준이다. 혼자 띄우면 뜻 없는
        # "5년"이 된다(10-14 초안). "87주 연속", "30일 만에"는 그 자체가 뉴스라 둔다.
        if cand.endswith(_WEAK_UNITS) and re.match(
                r"\s?(?:평균|대비|전보다|전\s?대비|전에\s?비해|기준)", phrase[m.start() + len(cand):]):
            continue
        # "3.3㎡당 평균 분양가"의 3.3㎡는 값을 재는 단위(평당)지 뉴스 숫자가 아니다.
        # 11-21 지정 영상이 "3.3㎡"를 숫자 카드로 크게 띄웠다.
        if (cand.endswith(("㎡", "제곱미터", "m²", "평"))
                and re.match(r"\s?당", phrase[m.start() + len(cand):])):
            continue
        # "1, 2위"·"1·2위"의 뒤 순위만 띄우면 두 곳 중 한 곳만 2위인 것처럼 보인다.
        # 12-20 지정 영상: "지난주 상승률 1, 2위였던 노원구와 도봉구도"에서 "2위"가 떴다.
        if cand.endswith("위") and re.search(r"\d\s?[,·]\s?$", phrase[:m.start()]):
            continue
        # 자막 줄이 "서울 7개"에서 끊기면 무엇의 개수인지 화면에 없다. 11-23 지정 영상.
        if cand.endswith("개") and not phrase[m.start() + len(cand):].strip(" ,."):
            continue
        if cand.endswith(_WEAK_UNITS):
            if weak is None or "에서" in phrase[weak_end:m.start()]:
                weak, weak_end = cand, m.end()
            continue
        # %가 가장 날카롭다. 같은 구절에 %와 다른 단위가 같이 있으면 %를 쓴다.
        if (best is None or (cand.endswith("%") and not best.endswith("%"))
                or ("에서" in phrase[best_end:m.start()]
                    and cand.endswith("%") == best.endswith("%"))):
            best, best_end = cand, m.end()
    cand = best or weak
    if not cand:
        return None
    # 구절이 "3개 층에서"처럼 바뀌기 전 값에서 끝나면 새 값은 다음 줄에 있다.
    # 옛 값만 크게 띄우면 그게 새 기준처럼 보인다.
    if _FROM_RE.match(phrase[best_end if best else weak_end:]):
        return None
    big = cand.replace("퍼센트", "%").replace("제곱미터", "㎡")
    big = fix_glyphs(re.sub(r"만\s?원$", "만", big))
    direction = "flat"
    if any(k in phrase for k in _UP):
        direction = "up"
    elif any(k in phrase for k in _DOWN):
        direction = "down"
    return big, direction


# 자막 줄이 범위 가운데서 끊기면 구절에는 뒤 값만 남는다. 10-18 지정 영상:
# "연말까지 21만8천에서 / 23만5천호 이상 착공될"에서 숫자 카드에 23만5천호만 떠
# 그게 전망치 전부처럼 보였다. 문장에서 앞 값을 찾아 붙인다. "A에서 B로"는
# 바뀐 값이라 B만 둔다.
_RANGE_PREV_RE = re.compile(
    r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?(?:\s?(?:조|억|천만|만|천)\s?\d*)*"
    r"(?:%|퍼센트|호|가구|세대|건|명|채|원)?)\s?(?:에서|[~∼～])\s?$")


def range_head(sentence: str, big: str, near: int = 0) -> str:
    """big이 문장에서 'A에서 big'·'A~big' 범위의 뒤 값이면 A를, 아니면 ""."""
    m0 = re.match(r"[\d,\.]+", big or "")
    if not m0 or not sentence:
        return ""
    # 숫자 앞머리만으로 찾으면 "3억4000만에서 3억9000만"의 3이 앞 값에 걸린다.
    # 카드 글자(단위 포함)로 먼저 찾고, 단위를 바꿔 적은 경우만 숫자로 찾는다.
    alts = [big, big.replace("%", "퍼센트"), big.replace("㎡", "제곱미터")]
    m = None
    for pat in (re.compile(r"(?<![\d.,])(?:" + "|".join(re.escape(a) for a in dict.fromkeys(alts)) + ")"),
                re.compile(r"(?<![\d.,])" + re.escape(m0.group(0).rstrip(".,")) + r"(?![\d])")):
        m = pat.search(sentence, max(0, near)) or pat.search(sentence)
        if m:
            break
    if not m:
        return ""
    # 바뀐 값인지는 숫자 어절 끝의 '로'로 본다. "67억 원으로"처럼 단위가
    # 띄어 있으면 다음 어절까지 본다(10-14 지정 대본).
    word = re.match(r"\S*(?:\s(?:원|만\s?원|억\s?원)\S*)?", sentence[m.start():]).group(0)
    if re.search(r"로$", word.rstrip(",.")):
        return ""
    hm = _RANGE_PREV_RE.search(sentence[:m.start()])
    return hm.group(1).replace("퍼센트", "%").strip() if hm else ""


# "1억원 가까이"를 카드에 "1억원"으로만 띄우면 딱 1억 오른 것처럼 보인다
# (10-21 초안, 실제는 9430만원). 대본에서 숫자 바로 뒤 어림말을 함께 띄운다.
_APPROX_TAIL_RE = re.compile(r"\s?(가까이|육박|안팎|남짓|가량|이상|이하|미만|초과)")
# '23억원대'의 '대'도 같다. 10-26 재생성본: 대본 "최고 분양가 23억원대에서"가 카드에
# "23억원"으로 떴다. 숫자에 바로 붙은 '대'만 본다('대비'·'대출'·'26.9대 1'은 뺀다).
# '1만 5천여 명'의 '여'도 어림말이다. 12-01 지정 영상: 자막은 "1만 5천여 명"인데 카드는 "1만 5천"이었다.
_YEO_TAIL_RE = re.compile(r"(여)(?=\s?(?:명|가구|세대|건|곳|채|개|호|실|만|억|원|년|차례)|$)")
_BAND_TAIL_RE = re.compile(
    r"(대)(?!\s?\d)(?=$|[\s,.?!…·]|에|의|로|를|가|는|이|인|까지|부터|였|초|중반|후반)")


def approx_tail(sentence: str, big: str, near: int = 0) -> str:
    """big 뒤에 '가까이'·'안팎' 같은 어림말이 붙어 있으면 그 말을, 아니면 ""."""
    m0 = re.match(r"[\d,\.]+", big or "")
    if not m0 or not sentence:
        return ""
    alts = [big, big.replace("%", "퍼센트"), big.replace("㎡", "제곱미터"), big + "원", big + " 원"]
    pat = re.compile(r"(?<![\d.,])(?:" + "|".join(re.escape(a) for a in sorted(set(alts), key=len, reverse=True)) + ")")
    m = pat.search(sentence, max(0, near)) or pat.search(sentence)
    if not m:
        return ""
    t = (_BAND_TAIL_RE.match(sentence, m.end()) or _YEO_TAIL_RE.match(sentence, m.end())
         or _APPROX_TAIL_RE.match(sentence, m.end()))
    return t.group(1) if t else ""


def with_tail(big: str, tail: str) -> str:
    """카드에 띄울 숫자. '대'는 붙여 쓰고 '가까이' 같은 말은 띄어 쓴다."""
    if not tail:
        return big
    return f"{big}{tail}" if tail in ("대", "여") else f"{big} {tail}"


# 카드에 숫자만 크게 뜨면 무슨 숫자인지 모른다(10-08 "1%", "2%", "100%").
# 대본에서 숫자 바로 앞 말을 그대로 따서 위에 작게 단다. 말을 새로 지으면
# 틀릴 수 있어서 대본 글자만 쓴다.
LABEL_MAX_WORDS = 3
LABEL_MAX_CHARS = 14
_LEAD_DROP = {"그리고", "하지만", "특히", "다만", "또", "또한", "결국", "이어",
              "반면", "그러나", "즉",
              # 11-22 지정 영상: "10억" 카드 이름표가 "그래서"만 남았다.
              "그래서", "그런데", "따라서", "게다가", "그러면서", "아울러", "한편"}
_BOUND_LEAD = {"외에", "외엔", "외에도", "중에", "중엔", "중에서", "등의", "등은", "등이",
               "때문에", "이후", "이후엔", "이전", "대비", "뒤에", "후에", "전에", "만에",
               "가운데", "사이", "사이에", "정도의", "가량의", "이상의", "이하의",
               # 11-08 영상: "10월 누적 기준으로 한국부동산원은 1.38%"의 이름표가
               # "기준으로 한국부동산원은"이었다.
               "기준으로", "기준", "기준에서", "기준으론"}
# 화살표는 그 숫자가 실제로 오르거나 내렸다고 말할 때만 단다. 10-08 LH 영상의
# "6억 한도를 더 줄여야"는 앞으로 줄이자는 말인데 6억에 내림 화살표가 붙어
# 이미 줄어든 것처럼 보였다. 숫자 바로 뒤 두 어절의 '끝난 변화'만 본다.
_UP_DONE = re.compile(r"올랐|오른|올라|상승했|상승한|상승해|늘었|늘어난|늘어|증가했|증가한|증가해|"
                      r"뛰었|뛴|급등했|급등한|치솟")
_DOWN_DONE = re.compile(r"내렸|내린|하락했|하락한|하락해|줄었|줄어든|줄어|감소했|감소한|감소해|"
                        r"떨어졌|떨어진|급락했|급락한|빠졌|빠진")


_DATE_WORD_RE = re.compile(r"^(?:\d{4}(?:\s?[~∼～-]\s?\d{4})?년|\d{1,2}(?:\s?[~∼～-]\s?\d{1,2})?월)"
                           r"(?:부터|까지|에|엔|의|말|초)?$")


_DATE_TAIL_RE = re.compile(r"^(?:말|초|중순|상순|하순|기준|대비|이후|이전)(?:보다|에|에는|과|와|까지|부터|의|엔)?$")


def stat_context(sentence: str, big: str, near: int = 0) -> tuple[str, str]:
    """문장에서 big 숫자 앞의 이름표와 방향(up/down/flat)을 찾는다.

    near: 문장 안에서 이 위치 이후의 첫 출현을 쓴다(같은 숫자가 두 번 나올 때).
    """
    m0 = re.match(r"[\d,\.]+", big or "")
    if not m0 or not sentence:
        return "", "flat"
    num = m0.group(0).rstrip(".,")
    rest = big[len(num):].strip()
    # 단위까지 맞춰 찾는다. "85~92%"를 숫자만으로 찾으면 앞의 "85제곱미터"에
    # 걸린다. 범위면 뒤 숫자까지, 아니면 단위 첫 글자까지 본다.
    rng = re.match(r"[~∼～]\s?([\d,\.]+)", rest)
    if rng:
        tail_pat = r"\s?[~∼～]\s?" + re.escape(rng.group(1))
    elif rest:
        u0 = rest[0]
        tail_pat = r"\s?" + {"%": "[%퍼]", "㎡": "[㎡제]"}.get(u0, re.escape(u0))
    else:
        tail_pat = ""
    pat = re.compile(rf"(?<![\d.,]){re.escape(num)}(?![\d]){tail_pat}")
    m = pat.search(sentence, max(0, near)) or pat.search(sentence)
    if not m:
        return "", "flat"
    # 숫자가 든 어절의 시작과 끝
    ws = sentence.rfind(" ", 0, m.start()) + 1
    we = sentence.find(" ", m.end())
    we = len(sentence) if we < 0 else we
    # 이름표: 앞 어절을 거꾸로 모은다. 숫자가 든 어절을 만나면 그 수식이 잘려
    # 뜻이 바뀌므로 이름표를 버린다. "3.3제곱미터당"처럼 단위 기준만 예외.
    words = sentence[:ws].split()
    label: list[str] = []
    at_date = False
    for w in reversed(words):
        if len(label) >= LABEL_MAX_WORDS or len(" ".join([w] + label)) > LABEL_MAX_CHARS:
            break
        if w.endswith((",", "，")):
            break
        # 날짜("2026~2030년", "9월")는 앞말과 끊긴 곳이라 거기서 멈추고 모은 말은 쓴다.
        if _DATE_WORD_RE.match(w):
            at_date = True
            break
        if re.search(r"\d", w):
            if w.endswith("당") and not label:
                label.insert(0, w)
                break
            label = []
            break
        label.insert(0, w)
    # 앞 숫자에 붙는 말("85제곱미터 이하"의 '이하')로 시작하면 뗀다.
    # 앞말에 매인 말("분양가 외에"의 '외에')도 같다. 10-17 고덕강일 영상의
    # 이름표가 "외에 매달 토지임대료"로 시작했다.
    # 11-25 지정 영상: "1년 전과 비교하면 월세는"이 숫자 어절에서 끊겨 이름표가 "전과 비교하면
    # 월세는"으로 떴다. 앞 기간이 잘린 비교 말은 떼고 주어만 남긴다.
    if label and label[0] in ("전과", "전보다", "전에", "전"):
        while label and label[0] in ("전과", "전보다", "전에", "전", "비교하면", "비교해", "비교해서", "대비"):
            label.pop(0)
    while label and (label[0] in _LEAD_DROP or len(label[0]) == 1
                     or label[0] in ("이하", "이상", "미만", "초과", "이내", "동안", "정도", "가량")
                     or label[0] in _BOUND_LEAD):
        label.pop(0)
    # "A와 B는 각각 X와 Y"는 숫자마다 주어가 다르다. 이름표를 달면 앞 주어가 잘려 틀린 짝이 된다.
    # 12-27 초안: "군포시와 용인 기흥구는 각각 1.86퍼센트와 1.73퍼센트"에서 1.86%(군포) 카드의
    # 이름표가 "용인 기흥구는 각각"으로 떴다.
    if any(w.startswith("각각") for w in label) or re.search(r"각각\s*$", sentence[:ws]):
        label = []
    # 날짜에서 멈췄으면 그 날짜에 붙는 말("6월 말보다"의 '말보다')을 뗀다. 11-05 영상의
    # 31.8% 카드 이름표가 "말보다"만 남았다.
    if at_date:
        while label and _DATE_TAIL_RE.match(label[0]):
            label.pop(0)
    # 방향: 숫자 어절 뒤 두 어절. 숫자가 든 어절이 나오면 거기서 멈춘다.
    after = []
    for w in sentence[we:].split()[:2]:
        if re.search(r"\d", w):
            break
        after.append(w)
    tail = sentence[m.end():we] + " " + " ".join(after)
    direction = "up" if _UP_DONE.search(tail) else "down" if _DOWN_DONE.search(tail) else "flat"
    return " ".join(label), direction


def _rounded(draw, box, radius, fill):
    draw.rounded_rectangle(box, radius=radius, fill=fill)


def render_stat_card(big: str, direction: str, out: Path, label: str = "",
                     full: bool = False) -> Path:
    """화면 중앙에 수치 콜아웃을 렌더한 전체 PNG. label은 숫자 위 작은 글씨.

    full이면 사진 위에 얹는 투명 카드가 아니라 남색 정보 화면 전체를 그린다
    (실험 bg_mode의 graphic 팔).
    """
    color = {"up": RED, "down": BLUE}.get(direction, YELLOW)
    # "10.26%포인트"를 "10.26%"로 띄우면 비율 차이가 비율처럼 보인다(10-28 재생성본의
    # 첫 화면 카드). 단위째 잡아 카드에는 짧게 %p로 쓴다.
    big = re.sub(r"\s?(?:%\s?포인트|퍼센트\s?포인트)", "%p", big)
    if full:
        return _render_stat_slide(big, direction, color, out, label)
    img = Image.new("RGBA", (SHORTS_WIDTH, SHORTS_HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 숫자는 짧아 210px로 충분하지만 핵심어("공급 부족")는 넘친다.
    # 패널 좌우 여백까지 고려해 폭 안에 들어올 때까지 줄인다.
    max_w = SHORTS_WIDTH - 200
    size = 210
    while size > 70:
        font = ImageFont.truetype(font_bold(), size)
        bbox = draw.textbbox((0, 0), big, font=font, stroke_width=10)
        if bbox[2] - bbox[0] <= max_w:
            break
        size -= 10
    bbox = draw.textbbox((0, 0), big, font=font, stroke_width=10)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]

    cx, cy = SHORTS_WIDTH // 2, int(SHORTS_HEIGHT * 0.46)
    pad_x, pad_y = 90, 70
    lab_font, lab_h, lab_w = None, 0, 0
    if label:
        lab_font = ImageFont.truetype(font_bold(), 66)
        lb = draw.textbbox((0, 0), label, font=lab_font)
        lab_w, lab_h = lb[2] - lb[0], lb[3] - lb[1]
    half_w = max(tw, lab_w) // 2
    top_extra = lab_h + 34 if label else 0
    panel = [cx - half_w - pad_x, cy - th // 2 - pad_y - top_extra,
             cx + half_w + pad_x, cy + th // 2 + pad_y]
    _rounded(draw, panel, 48, (10, 10, 14, 205))
    # 상단 컬러 액센트 바
    _rounded(draw, [panel[0], panel[1], panel[2], panel[1] + 16], 8, color + (255,))

    # 화살표(상승/하락)
    if direction in ("up", "down"):
        ax = panel[2] - 40
        ay = panel[1] - 30
        if direction == "up":
            draw.polygon([(ax, ay - 70), (ax - 55, ay + 20), (ax + 55, ay + 20)], fill=color)
        else:
            draw.polygon([(ax, ay + 90), (ax - 55, ay), (ax + 55, ay)], fill=color)

    # 이름표
    if label:
        draw.text((cx, panel[1] + 16 + pad_y // 2 + lab_h // 2), label, font=lab_font,
                  fill=(235, 235, 240, 255), anchor="mm")
    # 큰 수치
    draw.text((cx, cy), big, font=font, fill=color + (255,),
              anchor="mm", stroke_width=10, stroke_fill=DARK + (255,))

    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return out


def _fit_font(draw, text: str, size: int, max_w: int, stroke: int = 0, floor: int = 60):
    while size > floor:
        font = ImageFont.truetype(font_bold(), size)
        bb = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
        if bb[2] - bb[0] <= max_w:
            return font
        size -= 8
    return ImageFont.truetype(font_bold(), floor)


def _render_stat_slide(big: str, direction: str, color: tuple, out: Path,
                       label: str = "") -> Path:
    """정보 화면판 숫자 카드. 상자 없이 남색 바탕에 이름표·숫자·밑줄만 둔다.

    사진 위 카드는 배경과 갈라 보이게 어두운 상자가 필요했지만, 바탕이 이미
    남색이면 상자는 답답하기만 하다. 숫자를 더 크게 키운다.
    """
    from src.editor.slide_bg import backdrop
    img = backdrop()
    draw = ImageDraw.Draw(img)
    W = SHORTS_WIDTH
    cx, cy = W // 2, int(SHORTS_HEIGHT * 0.46)
    font = _fit_font(draw, big, 280, W - 160, stroke=0, floor=90)
    bb = draw.textbbox((0, 0), big, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    if label:
        lf = _fit_font(draw, label, 84, W - 160, floor=48)
        draw.text((cx, cy - th // 2 - 70), label, font=lf, fill=(225, 230, 240, 255), anchor="mb")
    draw.text((cx, cy), big, font=font, fill=color + (255,), anchor="mm")
    # 숫자 밑 색 띠. 방향이 있으면 끝에 삼각형을 단다.
    uy = cy + th // 2 + 50
    draw.rounded_rectangle([cx - tw // 2, uy, cx + tw // 2, uy + 14], radius=7, fill=color + (255,))
    # 숫자가 길면 옆자리가 없어 화면 밖으로 잘린다. 밑줄 오른쪽 끝 아래에 둔다.
    if direction in ("up", "down"):
        ax = min(cx + tw // 2 - 45, W - 70)
        ay = uy + 70
        if direction == "up":
            draw.polygon([(ax, ay - 45), (ax - 45, ay + 30), (ax + 45, ay + 30)], fill=color)
        else:
            draw.polygon([(ax, ay + 45), (ax - 45, ay - 30), (ax + 45, ay - 30)], fill=color)
    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return out
