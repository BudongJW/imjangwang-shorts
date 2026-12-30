"""영상용 배경 이미지 수집.

개선안 ②·③에 맞춰 '실제 뉴스 캡처 중심'을 보조할 b-roll 이미지를 모은다.
소스 우선순위: Pexels(키 있을 때) → 그라디언트 생성. 기사 대표이미지는 쓰지 않는다.
반환 이미지는 모두 세로(1080x1920)로 크롭·리사이즈된 PNG.
"""

from __future__ import annotations

import io
import random
from pathlib import Path

import re
import requests
from PIL import Image, ImageDraw, ImageFilter

from config.settings import (
    SHORTS_WIDTH,
    SHORTS_HEIGHT,
    VIDEO_DIR,
    PEXELS_API_KEY,
)
from src.utils.buildnotes import note
from src.utils.logger import setup_logger

log = setup_logger("images")

UA = {"User-Agent": "Mozilla/5.0"}
# 부동산 톤 그라디언트 팔레트(어두운 남색~차분한 톤)
GRADIENTS = [
    ((16, 24, 48), (40, 58, 96)),
    ((28, 20, 20), (70, 42, 42)),
    ((18, 34, 40), (34, 70, 78)),
    ((30, 28, 44), (66, 58, 96)),
]


def _to_portrait(im: Image.Image) -> Image.Image:
    """이미지를 1080x1920로 커버 크롭."""
    im = im.convert("RGB")
    tw, th = SHORTS_WIDTH, SHORTS_HEIGHT
    ratio = max(tw / im.width, th / im.height)
    nw, nh = int(im.width * ratio), int(im.height * ratio)
    im = im.resize((nw, nh), Image.LANCZOS)
    left, top = (nw - tw) // 2, (nh - th) // 2
    return im.crop((left, top, left + tw, top + th))


def _download(url: str) -> Image.Image | None:
    try:
        r = requests.get(url, headers=UA, timeout=12)
        r.raise_for_status()
        return Image.open(io.BytesIO(r.content))
    except Exception as e:
        log.info(f"  이미지 다운로드 실패: {e}")
        return None


def _draw_skyline(base: Image.Image, idx: int) -> None:
    """하단에 야경 도시 스카이라인(실루엣 건물 + 창문 불빛)을 그린다."""
    rnd = random.Random(idx * 7 + 13)
    draw = ImageDraw.Draw(base, "RGBA")
    W, H = base.size
    x = -20
    while x < W + 20:
        bw = rnd.randint(70, 150)
        bh = rnd.randint(int(H * 0.14), int(H * 0.38))
        top = H - bh
        shade = rnd.randint(6, 20)
        draw.rectangle([x, top, x + bw, H], fill=(shade, shade, shade + 10, 240))
        # 창문 불빛
        for wy in range(top + 20, H - 24, 36):
            for wx in range(x + 14, x + bw - 12, 28):
                if rnd.random() < 0.26:
                    c = rnd.choice([(255, 214, 120), (255, 236, 180), (170, 195, 255)])
                    a = rnd.randint(120, 210)
                    draw.rectangle([wx, wy, wx + 9, wy + 13], fill=c + (a,))
        x += bw + rnd.randint(-6, 12)


def _gradient(idx: int) -> Image.Image:
    c1, c2 = GRADIENTS[idx % len(GRADIENTS)]
    base = Image.new("RGB", (SHORTS_WIDTH, SHORTS_HEIGHT))
    top = Image.new("RGB", (1, SHORTS_HEIGHT))
    for y in range(SHORTS_HEIGHT):
        t = y / SHORTS_HEIGHT
        top.putpixel((0, y), tuple(int(a + (b - a) * t) for a, b in zip(c1, c2)))
    base = top.resize((SHORTS_WIDTH, SHORTS_HEIGHT))
    _draw_skyline(base, idx)   # 도시 스카이라인 실루엣 + 창문 불빛
    # 은은한 비네트
    v = Image.new("L", (SHORTS_WIDTH, SHORTS_HEIGHT), 0)
    dv = ImageDraw.Draw(v)
    dv.ellipse([-200, -300, SHORTS_WIDTH + 200, SHORTS_HEIGHT + 300], fill=60)
    v = v.filter(ImageFilter.GaussianBlur(180))
    base = Image.composite(base, Image.new("RGB", base.size, (0, 0, 0)), v.point(lambda x: 255 - x))
    return base


# 부동산 화면에 어울리지 않는 스톡 결과. 검색어가 도시·아파트여도
# Pexels는 가끔 엉뚱한 것을 섞는다(09-29 대학가 원룸 영상에 금불상이
# 3초 떴다). 사진은 alt, 영상은 페이지 주소 슬러그에 설명이 있다.
# 검색을 locale=ko-KR로 해서 alt가 한국어로 온다. 영어 단어만 보던 첫
# 버전은 같은 날 금불상 컷을 또 통과시켰다.
_OFFTOPIC_RE = re.compile(
    r"buddha|statue|sculpture|temple|shrine|church|cathedral|mosque|religio|"
    r"monk|pray|candle|portrait|selfie|food|dish|meal|cat\b|dog\b|pet\b|"
    r"flower|bouquet|wedding|bikini|model\b|"
    # 11-27 지정 영상: 'paperwork desk calculator'로 미국 개인소득세 신고서(1040) 사진이 떴다.
    r"tax[\s_-]?form|tax[\s_-]?return|\b1040\b|\bIRS\b|\bW-?2\b|세금\s?양식|세금\s?신고서|"
    # 12-02 지정 영상: 'tax documents calculator' b-roll "deductible-items-for-computing-tax-amount"로
    # 영어 "DEDUCTIONS" 글자 블록과 미국식 공제 서식이 임대료 자막 밑에 떴다.
    r"deduct|tax[\s_-]?amount|소득\s?공제\s?서식|"
    # 12-30 예약 초안: "세금 문서와 함께 나무 표면에 흩어져 있는 동전"이 미국 소득세 신고서(2021)였고, "세금과
    # 재정을 나타내는 흩어져 있는 동전"은 영어 'TAXES' 글자 조각이었다.
    r"세금\s?(?:문서|서류)|세금(?:과\s?재정)?을?\s?(?:나타내|상징)|tax(?:es)?[\s_-]?(?:document|paper|letters?)|"
    # 12-03 지정 영상: 'house model coins'로 비트코인 동전 병이 떴다(설명 "암호화폐 동전").
    r"bitcoin|crypto|ethereum|비트코인|암호\s?화폐|가상\s?화폐|코인\s?투자|"
    # 12-16 지정 영상: 'house model coins'로 "롤된 유로 지폐와 쌓인 동전으로 가득 찬 도자기 집"이 첫 화면에
    # 떴다(12-02·12-15 b-roll에도 유로 지폐). 원화가 아닌 지폐는 뺀다.
    r"유로\s?(?:지폐|화|동전)|euro|달러\s?(?:지폐|화)|dollar|파운드\s?지폐|엔화\s?지폐|"
    # 12-29 지정 영상: 'house model coins'로 "다양한 국제 동전"(태국 바트 등)과 "복고풍 동전으로 가득 찬
    # 앤티크 저울"이 세 컷 떴다. 원화가 아닌 동전·옛날 동전은 뺀다.
    r"국제\s?동전|외국\s?동전|각국\s?동전|다양한\s?화폐|international\s?coins?|foreign\s?coins?|"
    r"복고풍\s?동전|앤티크|antique|vintage\s?coins?|baht|바트|peso|페소|rupee|루피|위안|yuan|"
    # '기도'는 '경기도'에 걸려 경기도 사진이 다 빠졌다(10-17 파주 사진, 10-19 확인).
    r"불상|부처|불교|사찰|사원|성당|교회|성전|동상|조각상|(?<!경)기도|승려|스님|양초|촛불|"
    r"음식|요리|고양이|강아지|반려|꽃다발|웨딩|결혼|셀카|초상|"
    # 10-08 LH 영상: "bank loan documents"로 너구리, 서양인 남성, 연체 독촉장이
    # 왔다. 서양인 얼굴은 "이성훈 LH 사장이" 자막 밑에 떠서 본인처럼 보였다.
    # 실명이 나오는 영상이 많아 한 사람이 찍힌 사진은 아예 뺀다.
    r"raccoon|wildlife|animal|squirrel|bird\b|너구리|동물|야생|다람쥐|조류|"
    r"\bman\b|\bwoman\b|businessman|businesswoman|남성|여성|남자|여자|"
    r"past\s?due|overdue|bankrupt|foreclos|연체|파산|독촉|"
    # 10-15 지정 영상: "korean construction site" b-roll로 경복궁·전통 대문이, 열쇠
    # 검색어로 미국식 "SOLD" 매물 팻말이 왔다. 재건축 얘기에 궁궐이 뜨면 엉뚱하다.
    r"palace|gyeongbokgung|changdeokgung|hanok|traditional|heritage|pagoda|\bsold\b|"
    r"궁궐|경복궁|창덕궁|덕수궁|한옥|전통|문화재|유적|판매\s?완료|"
    # 같은 날 재제작본: "판매 표지판"(미국식 HOME SOLD 팻말)과 정장 차림 남성이 남았다.
    r"for\s?sale|판매\s?표지|매물\s?표지|비즈니스맨|정장\s?차림|"
    # 10-19 초안: 수도권 빌라 기사에 부산 감천문화마을 골목이 사진 6장 중 4장이었다.
    # 벽화 관광 마을은 사는 동네 사진이 아니다.
    r"gamcheon|mural\s?village|감천|문화마을|벽화마을|이화마을|"
    # 10-21 초안: 'model house interior'로 카페 실내(유리 테이블, 접이식 의자)가 세 컷 떴다.
    r"\bcaf[eé]\b|coffee|restaurant|카페|커피|레스토랑|식당|"
    # 10-31 초안: 'apartment keys hand'로 "미소를 띤 수염 난 부동산 중개인이 정장을 입고"가
    # "한문도 명지대 겸임교수는" 자막 밑에 떴고, "판매된 표지판"(미국식 SOLD 팻말)도 남았다.
    r"중개인|중개사|에이전트|\bagent\b|realtor|미소|기뻐|기쁜|기쁨|즐거워|수염|판매된|팔린|"
    # 같은 날 재제작본: 그걸 빼자 "포즈를 취하는 네 명의 웃는 가족", "새 집 구매를 축하하는
    # 행복한 커플"이 같은 자리에 떴다. 얼굴이 보이는 사람 사진은 몇 명이든 뺀다.
    # 11-01 지정 영상: "기뻐하는 새 집주인들이 집 열쇠를 보여주며 미소 짓"가 '미소를 띤'만 보던 줄을 빠져나갔다.
    r"가족|커플|부부|연인|웃는|웃고|포즈|행복한|축하하|집주인들|family|couple|smiling|posing|happy|joyful|"
    # 11-07 지정 영상: 'korean city skyline night' b-roll로 "vibrant-seoul-night-market-street-scene"
    # (해산물 식당 간판, 야시장 골목)이 "11월 서울 분양전망지수는" 자막 밑에 떴다.
    r"night[\s-]?market|street[\s-]?(?:market|food)|market[\s-]?street|seafood|eatery|"
    r"야시장|재래시장|전통시장|시장\s?골목|먹자골목|해산물|횟집|포장마차|음식점|"
    # 12-17 지정 영상: 'apartment keys hand'로 "자동차 키를 교환하는 손"(리모컨 달린 차 키)이 첫 화면과
    # 끝 화면에, 'old korean apartment'로 "좁고 어지러운 골목"(고물 쌓인 창고)이 은마 재건축 자막 밑에 떴다.
    r"자동차\s?(?:키|열쇠)|차\s?(?:키|열쇠)|car[\s_-]?keys?|key[\s_-]?fob|스마트\s?키|"
    r"어지러운|어수선|혼란스러운|지저분|쓰레기|폐허|고물|cluttered|messy|junk|rubbish|garbage", re.I)


# 한국 부동산 영상에 외국 도시가 뜨면 안 된다. 검색어에 seoul·korean을
# 붙여도 Pexels는 비슷한 아시아 도시를 섞는다(10-08 "korean apartment
# complex"가 베이징 아파트를 가져왔다). alt에 나라·도시가 적혀 오니 거른다.
_FOREIGN_RE = re.compile(
    r"\b(?:china|chinese|beijing|shanghai|shenzhen|guangzhou|hong\s?kong|japan|tokyo|"
    r"osaka|vietnam|hanoi|saigon|bangkok|thailand|singapore|taipei|taiwan|dubai|"
    r"new\s?york|manhattan|london|paris|malaysia|kuala|manila|jakarta|"
    # 10-13 지정 영상: 실내 검색어("apartment door hallway")는 한국 지명 검사를 면하는데,
    # 러시아 소치·상파울루 복도 사진이 영상 전체 배경이 됐다. 설명에 나라가 적힌
    # 외국 컷은 실내라도 뺀다.
    r"russia|moscow|sochi|brazil|s[ãa]o\s?paulo|mexico|india|mumbai|turkey|istanbul|"
    r"italy|rome|milan|spain|madrid|barcelona|germany|berlin|france|portugal|lisbon|"
    r"poland|ukraine|kyiv|canada|toronto|australia|sydney|argentina|colombia|chile|"
    r"peru|egypt|cairo|europe|european|greece|netherlands|amsterdam|prague|budapest|"
    r"vienna|georgia|tbilisi|baku|kazakhstan|uzbekistan|mongolia|nepal|iran|israel)|"
    r"중국|베이징|상하이|광저우|홍콩|일본|도쿄|오사카|베트남|하노이|호찌민|호치민|"
    r"태국|방콕|싱가포르|대만|타이베이|두바이|뉴욕|맨해튼|런던|말레이시아|"
    r"쿠알라|필리핀|마닐라|인도네시아|자카르타|"
    r"러시아|모스크바|소치|브라질|상파울루|멕시코|뭄바이|튀르키예|터키|이스탄불|"
    r"이탈리아|(?<![가-힣])로마|밀라노|스페인|마드리드|바르셀로나|독일|베를린|프랑스|"
    r"(?<![가-힣])파리(?!바게)|포르투갈|리스본|폴란드|우크라이나|키이우|캐나다|토론토|호주|시드니|"
    r"아르헨티나|콜롬비아|칠레|페루|이집트|카이로|유럽|미국|영국|그리스|네덜란드|"
    r"암스테르담|체코|프라하|헝가리|부다페스트|오스트리아|비엔나|조지아|트빌리시|바쿠|"
    r"카자흐|우즈벡|몽골|네팔|이란|이스라엘", re.I)
# 눈 덮인 겨울 사진은 겨울에만 쓴다(10-08 영상에 눈 쌓인 단지가 떴다).
_WINTER_RE = re.compile(r"눈\s?(?:으로\s?)?덮인|눈이\s?(?:내리|쌓인|덮)|설경|겨울|snow|winter", re.I)


# 서울·한국을 찾는 검색어로도 Pexels는 중국·동남아·유럽 단지를 섞어 준다.
# 10-09 "korean apartment complex"가 유럽식 노란 건물, 중국 캠퍼스 단지,
# 호찌민풍 고층을 가져왔다. 나라를 적지 않은 외국 사진은 이름으로 못 거른다.
# 그래서 건물·거리가 찍힐 수 있는 검색어면 설명에 한국 지명이 있는 것만 쓴다.
# 처음엔 seoul·korean이 든 검색어만 걸었는데, 같은 날 다시 만든 영상에서
# "apartment sales office"가 유럽식 노란 건물을, "high rise apartment window"가
# 외국 고층을 가져왔다. 나라가 안 드러나는 실내·물건 검색어만 뺀다.
_INDOOR_QUERY_RE = re.compile(
    r"interior|room|desk|calculator|documents|paperwork|keys|boxes|hallway|contract|coins", re.I)
_KOREA_RE = re.compile(
    r"korea|seoul|busan|incheon|gyeong|jeju|daegu|daejeon|gwangju|ulsan|suwon|"
    r"seongnam|bundang|gangnam|han\s?river|hangang|namsan|seongsu|jamsil|lotte|"
    r"한국|서울|부산|인천|경기|제주|대구|대전|광주|울산|수원|성남|분당|강남|"
    r"한강|남산|성수|잠실|롯데|경복궁|북촌|가평|해운대|광안", re.I)


def _not_korea(query: str, meta: dict) -> bool:
    if _INDOOR_QUERY_RE.search(query or ""):
        return False
    text = f"{meta.get('alt') or ''} {meta.get('url') or ''}".replace("-", " ")
    return not _KOREA_RE.search(text)


# 지방 도시 사진은 기사가 그 도시를 말할 때만 쓴다. 10-17·10-18 서울 기사에
# 안개 낀 부산 사진이 떴고, 10-19 수도권 빌라 기사에는 부산 골목이 넷이었다.
# 서울 사진은 전국 기사에도 어울려 거르지 않는다. 기사 글은 main이 넣는다.
ARTICLE_TEXT = ""
_REGION_PHOTO = [
    ("부산", re.compile(r"busan|haeundae|gwangan|부산|해운대|광안", re.I)),
    ("대구", re.compile(r"daegu|대구", re.I)),
    ("대전", re.compile(r"daejeon|대전", re.I)),
    ("광주", re.compile(r"gwangju|광주", re.I)),
    ("울산", re.compile(r"ulsan|울산", re.I)),
    ("제주", re.compile(r"jeju|제주", re.I)),
    ("강원", re.compile(r"gangwon|gangneung|sokcho|chuncheon|강원|강릉|속초|춘천", re.I)),
    ("경북", re.compile(r"gyeongju|pohang|경주|포항", re.I)),
    ("경남", re.compile(r"changwon|창원", re.I)),
    ("전북", re.compile(r"jeonju|전주", re.I)),
    ("전남", re.compile(r"yeosu|여수", re.I)),
]
# '지방 이전'(공공기관을 옮기는 일)은 전국 기사라는 뜻이 아니다(12-25 세종 기사).
_REGION_ANY_RE = re.compile(r"지방(?!\s?이전)|비수도권|전국")


def _other_region(text: str) -> str:
    art = ARTICLE_TEXT or ""
    if not art:
        return ""
    # '지방'이 한 번 나왔다고 지역 거르기를 통째로 끄면 안 된다. 11-09 지정 영상(서울 집값
    # 기사, "지방의 전월세난" 한 줄)에 부산 광안대교 항공 영상이 "부읽남TV의 정태익 대표는"
    # 밑에 떴다. 서울·수도권 얘기가 더 많으면 서울 기사로 보고 계속 거른다. 기사에 이름이
    # 나온 지역은 아래에서 그대로 허용된다.
    wide = len(_REGION_ANY_RE.findall(art))
    # 한 지역을 다루는 기사면(세종이 '지방'보다 많이 나오면) 계속 거른다. 12-25 지정 영상(세종 입주 0)에
    # "부산의 마천루", "벚꽃이 만개한 봄날 부산의 고층 건물들"이 세 컷 떴다.
    if (wide and art.count("서울") + art.count("수도권") <= wide
            and len(_REGIONAL_ART_RE.findall(art)) <= wide):
        return ""
    seoulish = art.count("서울") + art.count("수도권")
    for name, rx in _REGION_PHOTO:
        if not rx.search(text):
            continue
        if not rx.search(art) and name not in art:
            return name
        # 기사에 이름만 한두 번 나온 지역은 서울·수도권 얘기가 더 많으면 그 지역 사진도 뺀다. 12-26 지정
        # 영상(금리 인상과 수도권 집값): "부산·대구 … 5대 광역시" 한 줄 때문에 부산 사진 세 컷이
        # "수도권 집값은 … 0.6% 떨어지는 것으로 분석됐습니다" 밑에 떴다.
        n = len(rx.findall(art))
        if n <= 2 and seoulish > n:
            return name
    return ""


# 기사에 없는 주제를 글자로 박은 사진. 12-03 지정 영상(임대인협회 성명, 대출 얘기 없음): '양도세'
# 카드 밑에 "MORTGAGE"라고 쓴 집 모형(설명 "'주택담보대출' 텍스트가 포함된 현대 주택 개념")이 떴다.
_TOPIC_WORD_PHOTO = [
    (re.compile(r"mortgage|loan|대출", re.I), re.compile(r"대출|LTV|DSR|금리|담보")),
]


# 지방 기사에 서울 명소. 12-13 지정 영상(제주 미분양 공매)에 "서울의 도심 풍경, 남산타워 …" 사진이
# '효성해링턴 플레이스도 425가구' 카드 밑에 떴다(12-01 세종 영상에도 남산타워 야경). 이름 없는 서울
# 거리 사진은 그대로 두고, 한눈에 서울로 보이는 명소만 기사에 서울·수도권이 없을 때 뺀다.
_SEOUL_LANDMARK_RE = re.compile(
    r"남산|N\s?서울\s?타워|namsan|seoul\s?tower|롯데\s?월드\s?타워|lotte\s?world\s?tower|한강|han\s?river|"
    r"63\s?빌딩|광화문|경복궁", re.I)
_REGIONAL_ART_RE = re.compile(r"제주|부산|대구|대전|광주|울산|세종|강원|충북|충남|전북|전남|경북|경남|창원|전주|포항")


def _seoul_landmark_mismatch(text: str) -> bool:
    art = ARTICLE_TEXT or ""
    # 서울·수도권이 한 번 나와도 지역 이름이 더 많이 나오면 지역 기사다. 12-25 세종 기사는 "수도권 소재
    # 중앙행정기관"을 한 번 말해, "63빌딩과 한강이 있는 서울의 평화로운 스카이라인"이 남았다.
    if not art or len(_REGIONAL_ART_RE.findall(art)) <= len(re.findall(r"서울|수도권", art)):
        return False
    return bool(_SEOUL_LANDMARK_RE.search(text))


def _topic_mismatch(text: str) -> bool:
    art = ARTICLE_TEXT or ""
    return bool(art) and any(p.search(text) and not a.search(art) for p, a in _TOPIC_WORD_PHOTO)


def _offtopic(meta: dict) -> bool:
    text = f"{meta.get('alt') or ''} {meta.get('url') or ''}".replace("-", " ")
    if (_OFFTOPIC_RE.search(text) or _FOREIGN_RE.search(text) or _other_region(text)
            or _topic_mismatch(text) or _seoul_landmark_mismatch(text)):
        return True
    from datetime import datetime, timezone, timedelta
    month = datetime.now(timezone(timedelta(hours=9))).month
    return month not in (12, 1, 2) and bool(_WINTER_RE.search(text))


# 이 영상에서 쓴 스톡 사진·영상 ID. 토픽 기록에 남겨 다음 영상들이 피한다.
USED_MEDIA: list[str] = []
# 설명에 나라가 안 적혀 위 필터를 지나간 외국 컷. 보이는 대로 여기 더한다.
# v34435020: 이스탄불 고속도로(터키어 표지판), 10-08 두 초안에 연달아 떴다.
# p30764160: 지붕 위 판잣집 항공 사진, 10-08 초안.
# p20111013: 눈 덮인 가평 리조트(설명에 눈이 없다), 10-08 초안.
# v19327271: 일본 주택가 골목, 10-08 LH 영상.
# v40806775: 서울 야시장 거리(해산물 식당 간판), 11-07 지정 영상.
BANNED_MEDIA = {"v34435020", "p30764160", "p20111013", "v19327271", "v40806775"}
# 최근 몇 편과 겹치지 않게 할지. 하루 3편 안팎이라 닷새치다.
MEDIA_AVOID_RECENT = 15


def _recent_media() -> set[str]:
    """최근 영상들이 쓴 스톡 ID. 10-01 하루 세 편이 같은 사진을 그대로 썼다."""
    try:
        from src.collector.history import load_history
        ids: set[str] = set()
        for e in load_history()[-MEDIA_AVOID_RECENT:]:
            ids.update(str(x) for x in (e.get("media") or []))
        return ids
    except Exception:
        return set()


def _pexels(query: str, n: int, page: int = 1, allow_recent: bool = False) -> list[Image.Image]:
    if not PEXELS_API_KEY:
        return []
    try:
        r = requests.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": PEXELS_API_KEY},
            params={"query": query, "per_page": min(40, n * 4), "page": page,
                    "orientation": "portrait", "locale": "ko-KR"},
            timeout=12,
        )
        r.raise_for_status()
        imgs, kept = [], []
        skipped_nk = 0
        avoid = (set() if allow_recent else _recent_media()) | set(USED_MEDIA) | BANNED_MEDIA
        for photo in r.json().get("photos", []):
            pid = f"p{photo.get('id')}"
            if pid in avoid:
                continue
            if _offtopic(photo):
                note(f"배경 사진 제외(주제 밖): {(photo.get('alt') or '')[:40]}")
                continue
            if _not_korea(query, photo):
                skipped_nk += 1
                continue
            im = _download(photo["src"]["large2x"])
            if im:
                imgs.append(im)
                USED_MEDIA.append(pid)
                kept.append((photo.get("alt") or str(photo.get("id", "")))[:30])
            if len(imgs) >= n:
                break
        # 어떤 사진이 들어갔는지 남긴다. 엉뚱한 컷이 떴을 때 alt로 원인을 본다.
        note(f"배경 사진({query}): " + " | ".join(kept)
             + (f" (한국 표시 없는 {skipped_nk}장 제외)" if skipped_nk else ""))
        return imgs
    except Exception as e:
        log.info(f"  Pexels 실패: {e}")
        return []


# 검색어를 고정하면 Pexels가 매번 같은 사진군을 준다. 날짜별로 돌려
# 배경이 겹치지 않게 한다(썸네일 구도·얼굴 크롭 회전과 같은 방식).
# 주제와 상관없는 날에도 쓰이는 목록이라 건물·도시만 둔다. 10-10 공급 기사
# 초안에 'moving boxes empty room'이 걸려 서양인 이삿짐 사진이 들어갔다
# (실내 검색어는 한국 지명 필터를 안 거친다). 이삿짐은 전월세 주제 목록에만 둔다.
# 주제·날짜 검색어로 한국 사진을 못 채웠을 때 더 훑는 검색어. 10-23 정기 제작:
# 크레인·공사장 검색어가 외국 사진만 돌려줬고, 한국 사진은 최근 15편이 이미
# 써서 빠졌다. 영상 전체가 그림 배경으로 나왔다. 설명에 서울이 잘 붙어 오는
# 말들이다. 이것으로도 모자라면 최근에 쓴 사진이라도 쓴다(그림보다 낫다).
KOREA_FALLBACK_QUERIES = (
    "seoul apartment",
    "seoul skyline",
    "seoul cityscape",
    "korea apartment complex",
    "seoul residential area",
    "han river seoul",
)


PEXELS_QUERIES = (
    "seoul apartment building",
    "korean city skyline night",
    "apartment construction site",
    "seoul street rain",
    "high rise apartment window",
    "seoul apartment complex aerial",
    "seoul night apartment lights",
    "han river apartment aerial",
)


# 기사 낱말로 고르는 검색어. 날짜로만 돌리면 같은 날 영상이 모두 같은
# 사진을 쓴다(10-01 청년 전세대출·LH 대출규제·오피스텔 세 편이 비 오는
# 거리와 경찰버스 사진을 똑같이 썼다). 말하는 내용과도 상관이 없었다.
# 위에 있을수록 구체적이다. 영어로 찾는 게 Pexels 결과가 훨씬 많다.
# 건물 바깥을 찾는 말에는 seoul·korean을 붙인다. 10-05 지정 영상에서
# "officetel building"이 베트남 하노이 거리(현지어 간판)를 가져왔다.
# 열쇠·서류·상자처럼 실내·물건 사진은 나라가 드러나지 않아 그대로 둔다.
_TOPICS: list[tuple[re.Pattern, tuple[str, ...]]] = [
    (re.compile(r"오피스텔|아파텔"), ("seoul residential tower", "studio apartment interior",
                                  "seoul high rise apartments")),
    (re.compile(r"미분양"), ("empty new apartment", "korean apartment complex")),
    (re.compile(r"청약|(?<!미)분양|견본주택|모델하우스"), ("model house interior", "korean apartment complex",
                                          "apartment sales office")),
    (re.compile(r"재건축|재개발|정비사업"), ("old korean apartment", "demolition site",
                                     "apartment construction crane")),
    (re.compile(r"원룸|대학가|기숙사"), ("small studio room", "seoul university street")),
    (re.compile(r"빌라|다가구|다세대|비아파트"), ("seoul residential alley",
                                         "korean residential alley")),
    (re.compile(r"전세|월세|임대차|세입자|임차|보증금|집주인"), ("apartment keys hand", "moving boxes empty room",
                                                  "seoul apartment complex aerial")),
    (re.compile(r"대출|LTV|DSR|금리|보금자리론|디딤돌|은행"), ("calculator house model", "signing contract desk",
                                                  "seoul apartment buildings")),
    # 세금 검색어는 서류를 찾지 않는다. 'tax documents·paperwork'는 미국 소득세 신고서(1040)와 공제
    # 서식, 유로 지폐를 가져왔고(11-27·12-02·12-03 지정 영상) 설명에는 그 낱말이 없어 거를 수 없었다.
    (re.compile(r"세금|보유세|종부세|양도세|취득세|과세"), ("house model coins", "calculator house model")),
    (re.compile(r"공급|착공|입주|건설|공사비|인허가"), ("apartment construction crane", "korean construction site")),
    (re.compile(r"한강|강남|서초|송파|용산|마포|성동"), ("han river apartment aerial", "seoul apartment buildings")),
    (re.compile(r"대구|부산|울산|광주|대전|경북|경남|충남|충북|전북|전남|강원|지방"),
     ("korean city apartment complex", "korean apartment blocks")),
    (re.compile(r"서울|수도권|경기|인천"), ("seoul apartment buildings", "seoul city skyline")),
]


_REGION_FROM = 10   # _TOPICS에서 이 번호부터는 지역


def topic_queries(text: str, seed: int = 0, k: int = 3) -> list[str]:
    """기사·대본에 많이 나온 주제 순서로 검색어 k개. 모자라면 날짜 회전으로 채운다.

    같은 주제라도 seed(기사마다 다름)로 검색어를 돌려 영상끼리 겹치지 않게 한다.
    """
    text = text or ""
    scored = []
    for i, (rx, qs) in enumerate(_TOPICS):
        hits = len(rx.findall(text))
        # 지역은 주제보다 덜 친다. '서울 오피스텔'이면 오피스텔 사진이 먼저다.
        if i >= _REGION_FROM:
            hits *= 0.5
        if hits:
            scored.append((-hits, i, qs))
    scored.sort()
    out: list[str] = []
    for _, _, qs in scored:
        q = qs[seed % len(qs)]
        if q not in out:
            out.append(q)
        if len(out) >= k:
            break
    j = 0
    while len(out) < k:
        q = _today_query(seed + j)
        if q not in out:
            out.append(q)
        j += 1
    return out


def _today_ordinal() -> int:
    from datetime import datetime, timezone, timedelta
    return datetime.now(timezone(timedelta(hours=9))).date().toordinal()


def _today_query(offset: int = 0) -> str:
    return PEXELS_QUERIES[(_today_ordinal() + offset) % len(PEXELS_QUERIES)]


def _today_page() -> int:
    """검색어가 한 바퀴(8일) 돌 때마다 결과 페이지를 넘긴다.

    페이지를 고정하면 8일마다 똑같은 사진이 똑같은 순서로 다시 나온다.
    """
    return (_today_ordinal() // len(PEXELS_QUERIES)) % 5 + 1


def _luma(im: Image.Image) -> float:
    return sum(im.convert("L").resize((64, 114)).getdata()) / (64 * 114)


# 첫 컷이 이보다 어두우면 가장 밝은 사진과 바꾼다. 첫 프레임은 넘길지
# 말지를 정하는 화면인데, 09-25분은 화면 절반이 검은 창틀로 시작했다.
DARK_OPEN_LUMA = 80


def collect_backgrounds(article_image_url: str = "", need: int = 3,
                        query: str = "", queries: list[str] | None = None,
                        seed: int = 0) -> list[Path]:
    """b-roll 배경 이미지 need개를 확보해 파일로 저장하고 경로 리스트 반환.

    queries를 주면(기사 주제 검색어) 앞의 두 개에서 반씩 받는다.
    """
    query = query or (queries[0] if queries else _today_query())
    second = queries[1] if queries and len(queries) > 1 else _today_query(1)
    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    pool: list[Image.Image] = []

    # 기사 대표이미지(og:image)는 배경으로 쓰지 않는다. 대부분 언론사
    # 보도사진이라 기사 캡처에서 저작권 때문에 걷어내는 바로 그 사진이다
    # (article_capture._STRIP_PHOTO_JS). 배경의 첫 장은 첫 화면이자 끝 화면
    # (반복 재생 이음새)이라 캡처보다 더 오래, 화면 가득 뜬다.
    # 10-04 초안: 뉴시스 대표사진이 다른 유튜브 채널(월급쟁이부자들TV) 출연
    # 화면 캡처였고, 출연자 얼굴이 첫 화면과 끝 화면에 그대로 떴다.
    # article_image_url 인자는 호출부 호환을 위해 남겨 둔다.

    # 한 검색어에서 다 받으면 같은 촬영자의 비슷한 사진이 연달아 나온다.
    # 오늘 검색어와 다음 검색어에서 반씩 받는다.
    if len(pool) < need:
        page = (_today_page() + seed) % 3 + 1
        first = (need - len(pool) + 1) // 2
        pool += _pexels(query, first, page)
        if len(pool) < need:
            pool += _pexels(second, need - len(pool), page)
        if len(pool) < need:
            # 주제 검색어가 결과를 덜 줬으면 날짜 회전 검색어로 채운다.
            pool += _pexels(_today_query(seed), need - len(pool), 1)
        for q in KOREA_FALLBACK_QUERIES:
            for pg in (1, 2, 3):
                if len(pool) >= need:
                    break
                pool += _pexels(q, need - len(pool), pg)
        if len(pool) < need:
            pool += _pexels(KOREA_FALLBACK_QUERIES[0], need - len(pool), 1, allow_recent=True)

    # 폴백 그라디언트도 날짜를 시작점으로 — 소스가 전부 실패한 날에도
    # 최소한 어제와 같은 색은 피한다.
    from datetime import datetime, timezone, timedelta
    idx = datetime.now(timezone(timedelta(hours=9))).date().toordinal()
    while len(pool) < need:
        pool.append(_gradient(idx))
        idx += 1

    frames = [_to_portrait(im) for im in pool[:need]]
    if len(frames) > 1 and _luma(frames[0]) < DARK_OPEN_LUMA:
        j = max(range(len(frames)), key=lambda k: _luma(frames[k]))
        frames[0], frames[j] = frames[j], frames[0]
    paths = []
    for i, im in enumerate(frames):
        p = VIDEO_DIR / f"bg_{i:02d}.png"
        im.save(p)
        paths.append(p)
    log.info(f"  배경 이미지 {len(paths)}개 확보")
    return paths


# ── 동영상 b-roll ──────────────────────────────────────────────
#
# "정적 이미지 루프"는 유튜브가 AI 양산 채널을 가려내는 지표로 직접 지목한
# 형태다(2026년 정리된 채널들의 공통 지문: 합성 나레이션 · 템플릿 썸네일 ·
# 정적 이미지 루프 · 비인간적 업로드 속도). 지금 배경은 사진에 켄번즈만
# 걸어 둔 것이라 정확히 그 모양이다.
#
# Pexels 영상은 사진과 같은 라이선스라 상업적 이용이 되고 출처 표기 의무도
# 없다. 키도 이미 등록돼 있다(PEXELS_API_KEY).
def _pexels_videos(query: str, n: int) -> list[str]:
    """세로 영상 링크 n개. 실패하면 빈 리스트."""
    if not PEXELS_API_KEY:
        return []
    try:
        r = requests.get(
            "https://api.pexels.com/videos/search",
            headers={"Authorization": PEXELS_API_KEY},
            params={"query": query, "per_page": max(n * 4, 12),
                    "orientation": "portrait", "size": "medium"},
            timeout=15,
        )
        r.raise_for_status()
    except Exception as e:
        log.info(f"  Pexels 영상 실패: {e}")
        return []

    links: list[str] = []
    slugs: list[str] = []
    avoid = _recent_media() | set(USED_MEDIA) | BANNED_MEDIA
    for vid in r.json().get("videos", []):
        vkey = f"v{vid.get('id')}"
        if vkey in avoid:
            continue
        # 너무 짧으면 컷 하나도 못 채우고, 너무 길면 내려받는 시간이 아깝다.
        if not (3 <= (vid.get("duration") or 0) <= 60):
            continue
        if _offtopic(vid):
            note(f"b-roll 제외(주제 밖): {(vid.get('url') or '')[-50:]}")
            continue
        if _not_korea(query, vid):
            continue
        best, best_h = None, 0
        for f in vid.get("video_files", []):
            w, h = f.get("width") or 0, f.get("height") or 0
            if f.get("file_type") != "video/mp4" or not w or not h:
                continue
            if w >= h:                      # 가로 영상은 크롭하면 다 잘린다
                continue
            if h > best_h and h <= 1920:    # 1080x1920 넘게 받을 이유가 없다
                best, best_h = f.get("link"), h
        if best:
            links.append(best)
            USED_MEDIA.append(vkey)
            slugs.append((vid.get("url") or "").rstrip("/").rsplit("/", 1)[-1][:40])
        if len(links) >= n:
            break
    note(f"b-roll({query}): " + " | ".join(slugs))
    return links


def collect_video_broll(query: str = "", need: int = 2) -> list[Path]:
    """세로 b-roll 영상 need개를 내려받아 경로 리스트 반환. 실패 시 []."""
    # 사진(오늘·다음 검색어)과 겹치지 않게 그다음 검색어를 쓴다.
    query = query or _today_query(2)
    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    links = _pexels_videos(query, need)
    if len(links) < need and query != _today_query(2):
        # 주제 검색어로 세로 영상이 모자라면 날짜 회전 검색어로 채운다.
        links += _pexels_videos(_today_query(2), need - len(links))
    for i, link in enumerate(links):
        dst = VIDEO_DIR / f"broll_{i}.mp4"
        try:
            with requests.get(link, headers=UA, timeout=30, stream=True) as resp:
                resp.raise_for_status()
                with open(dst, "wb") as f:
                    for chunk in resp.iter_content(1 << 16):
                        f.write(chunk)
        except Exception as e:
            log.info(f"  b-roll 내려받기 실패: {e}")
            continue
        if dst.exists() and dst.stat().st_size > 50_000:
            out.append(dst)
    log.info(f"  b-roll 영상 {len(out)}개 ('{query}')")
    return out
