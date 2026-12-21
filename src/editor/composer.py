"""영상 합성 — 개선안 ①③④ 반영.

파이프라인:
  1) 비주얼 세그먼트 구성: [타이틀카드(≤4s)] → 이미지컷 → [기사캡처] → 이미지컷…
     · 타이틀카드는 도입 3~4초만(개선안 ①)
     · 이미지 1컷 ≤ 3초 + 켄번즈 모션(개선안 ③)
  2) 각 세그먼트를 ffmpeg zoompan 클립으로 렌더 후 concat
  3) 최종 패스에서 '교정된 자막'을 번인(개선안 ④) + TTS 오디오 mux
"""

from __future__ import annotations

import json
import math
import random
import re
import shutil
import subprocess
import tempfile
from itertools import cycle
from pathlib import Path

from config.settings import (
    SHORTS_WIDTH, SHORTS_HEIGHT, SHORTS_FPS, FINAL_DIR, VIDEO_DIR, FONT_DIR, BGM_DIR,
    TITLE_CARD_MAX_SEC, IMAGE_MAX_SEC, STAT_MAX_SEC, KENBURNS, BGM_VOLUME, TITLE_CARD_IN_VIDEO,
    MOTION_FX, NAME_TAGS, PAUSE_TRIM)
from src.editor import motion as mo
from src.editor.fonts import fix_glyphs
from src.utils.buildnotes import note
from src.utils.logger import setup_logger

log = setup_logger("composer")

W, H, FPS = SHORTS_WIDTH, SHORTS_HEIGHT, SHORTS_FPS


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _ffprobe_duration(path: Path) -> float:
    exe = shutil.which("ffprobe")
    if exe:
        out = subprocess.run(
            [exe, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True,
        )
        try:
            return float(out.stdout.strip())
        except ValueError:
            pass
    # 폴백: ffmpeg 로그 파싱
    out = subprocess.run([_ffmpeg(), "-i", str(path)], capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", out.stderr)
    if m:
        h, mm, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
        return h * 3600 + mm * 60 + s
    return 50.0


# 나레이션 앞 무음. TTS가 0.3~0.4초 쉬고 말을 시작한다(11-10 영상 실측 0.37초).
# 쇼츠는 첫 1초 안에 넘길지가 갈리는데 그 3분의 1이 소리 없는 화면이었다.
# 이만큼만 남기고 잘라 낸다. 측정에 실패하면 0을 돌려줘 아무것도 자르지 않는다.
LEAD_KEEP_SEC = 0.08
LEAD_TRIM_MIN_SEC = 0.1     # 이보다 짧으면 자를 것이 없다
LEAD_TRIM_MAX_SEC = 1.0     # 이보다 길면 무음이 아니라 측정이 틀린 것이다


def _leading_silence(path: Path) -> float:
    """오디오 맨 앞 무음 길이(초). 무음으로 시작하지 않거나 못 재면 0."""
    try:
        r = subprocess.run(
            [_ffmpeg(), "-hide_banner", "-t", "3", "-i", str(path),
             "-af", "silencedetect=noise=-40dB:d=0.05", "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return 0.0
    st = re.search(r"silence_start:\s*(-?[\d.]+)", r.stderr or "")
    en = re.search(r"silence_end:\s*([\d.]+)", r.stderr or "")
    if not st or not en or float(st.group(1)) > 0.02:
        return 0.0
    return float(en.group(1))


def _lead_trim(path: Path) -> float:
    """나레이션 앞에서 잘라 낼 길이(초)."""
    cut = _leading_silence(path) - LEAD_KEEP_SEC
    return round(cut, 3) if LEAD_TRIM_MIN_SEC <= cut <= LEAD_TRIM_MAX_SEC else 0.0


# 나레이션 사이 공백. TTS는 문장이 끝날 때마다 길게 쉰다. 11-25 검증 영상(Azure, 51.6초)을
# 재 보니 문장 사이 일곱 군데가 1.43~1.51초씩이고 끝에 1.1초가 더 붙어, 무음이 모두 12.5초
# (영상의 4분의 1)였다. 그 동안 화면도 자막 한 줄이 멈춘 채 떠 있다. 쇼츠는 말이 끊기는
# 자리가 넘기는 자리다. 숨 쉴 만큼만 남기고 가운데를 잘라 낸다.
PAUSE_KEEP_SEC = 0.25       # 문장 사이에 남기는 길이
PAUSE_MIN_SEC = 0.35        # 이보다 긴 무음만 줄인다(쉼표에서 쉬는 0.25~0.3초는 그대로 둔다)
TAIL_KEEP_SEC = 0.2         # 마지막 말 뒤에 남기는 길이. 끝나면 바로 처음으로 돌아간다
# 무음이 전체의 이만큼을 넘으면 말소리를 못 잡은 것이다(무음 미리보기, 측정 실패). 손대지 않는다.
PAUSE_MAX_SILENT_RATIO = 0.6


def _silences(path: Path) -> list[tuple[float, float]]:
    """오디오 전체에서 0.2초 넘는 무음 구간 (시작, 끝). 못 재면 빈 리스트."""
    try:
        r = subprocess.run(
            [_ffmpeg(), "-hide_banner", "-i", str(path),
             "-af", "silencedetect=noise=-40dB:d=0.2", "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError):
        return []
    out: list[tuple[float, float]] = []
    start = None
    for m in re.finditer(r"silence_(start|end):\s*(-?[\d.]+)", r.stderr or ""):
        t = max(0.0, float(m.group(2)))
        if m.group(1) == "start":
            start = t
        elif start is not None:
            out.append((start, t))
            start = None
    if start is not None:           # 끝까지 무음인데 끝 시각을 안 적어 주는 ffmpeg가 있다
        out.append((start, float("inf")))
    return out


def _pause_cuts(path: Path, total: float, lead: float = 0.0) -> list[tuple[float, float]]:
    """나레이션에서 잘라 낼 무음 구간 (시작, 끝). 앞 무음(lead)을 자른 뒤의 시각이다.

    문장 사이는 PAUSE_KEEP_SEC만 남기고 가운데를, 맨 끝은 TAIL_KEEP_SEC만 남기고 뒤를 자른다.
    맨 앞 무음은 _lead_trim이 따로 본다.
    """
    sil = [(s, min(e, total)) for s, e in _silences(path) if s < total]
    if not sil or sum(e - s for s, e in sil) > total * PAUSE_MAX_SILENT_RATIO:
        return []
    cuts: list[tuple[float, float]] = []
    for s, e in sil:
        if s <= lead + 0.05:                    # 맨 앞 무음
            continue
        if e >= total - 0.05:                   # 맨 끝 무음
            a, b = s + TAIL_KEEP_SEC, total
        elif e - s >= PAUSE_MIN_SEC:            # 문장 사이
            a, b = s + PAUSE_KEEP_SEC / 2, e - PAUSE_KEEP_SEC / 2
        else:
            continue
        if b - a >= 0.05:
            cuts.append((round(a - lead, 3), round(b - lead, 3)))
    return cuts


def _shift(t: float, cuts: list[tuple[float, float]]) -> float:
    """잘라 내기 전 시각 t가 잘라 낸 뒤 몇 초가 되는지."""
    return t - sum(min(t, b) - a for a, b in cuts if t > a)


def _keep_spans(lead: float, cuts: list[tuple[float, float]], total: float
                ) -> list[tuple[float, float]]:
    """원본 나레이션에서 남길 구간 (시작, 끝). 앞 무음(lead)과 cuts를 뺀 나머지다."""
    keeps: list[tuple[float, float]] = []
    t = lead
    for a, b in cuts:                   # cuts는 lead를 자른 뒤의 시각이다
        keeps.append((t, a + lead))
        t = b + lead
    keeps.append((t, total))
    return [(round(a, 3), round(b, 3)) for a, b in keeps if b - a > 0.01]


# 잘라 낸 나레이션의 길이가 예상과 이만큼 넘게 다르면 쓰지 않는다.
TIGHT_TOLERANCE_SEC = 0.15


def _tighten_audio(path: Path, lead: float, cuts: list[tuple[float, float]],
                   total: float) -> Path | None:
    """앞 무음과 문장 사이 공백을 잘라 낸 나레이션(WAV)을 만든다. 실패하면 None.

    합성 필터 안에서 자르지 않고 여기서 먼저 잘라 길이를 재 본다. 11-25 검증 렌더에서
    합성 필터(aselect + asetpts=N/SR/TB)로 자르던 첫 판은 로컬(ffmpeg 8.1)에서는 됐는데
    CI(우분투 ffmpeg 6.1)에서는 소리가 안 잘렸다. 그런데 영상과 자막은 줄어든 길이로 만들어져,
    자막이 소리보다 앞서 가고 나레이션 끝 13초가 잘려 나갔다. 에러도 없었다.
    소리와 화면이 따로 가는 것이 가장 나쁘다. 잰 길이가 예상과 다르면 줄이기를 통째로
    포기하고 원본 소리와 원래 시각으로 간다.
    """
    keeps = _keep_spans(lead, cuts, total)
    if not keeps:
        return None
    n = len(keeps)
    graph = (f"[0:a]asplit={n}" + "".join(f"[i{k}]" for k in range(n)) + ";"
             + ";".join(f"[i{k}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[s{k}]"
                        for k, (a, b) in enumerate(keeps))
             + ";" + "".join(f"[s{k}]" for k in range(n)) + f"concat=n={n}:v=0:a=1[out]")
    out = Path(path).with_name(Path(path).stem + "_tight.wav")
    try:
        r = subprocess.run(
            [_ffmpeg(), "-y", "-v", "error", "-i", str(path), "-filter_complex", graph,
             "-map", "[out]", "-c:a", "pcm_s16le", str(out)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    except (OSError, subprocess.SubprocessError) as e:
        note(f"나레이션 공백 줄이기 포기: 자르다 실패({type(e).__name__})")
        return None
    want = sum(b - a for a, b in keeps)
    got = _ffprobe_duration(out) if r.returncode == 0 and out.exists() else -1.0
    if abs(got - want) > TIGHT_TOLERANCE_SEC:
        note(f"나레이션 공백 줄이기 포기: 자른 소리가 {got:.2f}s로 예상 {want:.2f}s와 다르다")
        return None
    return out


# ── 자막(교정된 표기) ASS 생성 ──────────────────────────
# force_style은 일부 ffmpeg 빌드에서 렌더를 죽인다 → 스타일을 담은 ASS를 직접 생성.
def _ass_time(t: float) -> str:
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


# 자막 한 줄 글자 수 상한. 폭 1080에 좌우 여백 60씩이면 960px가 남고,
# NanumGothic 72px는 한글 14자에서 딱 찬다(실측). 예전 상한 20자는 58px
# 기준이었고 그때도 순한글 구절은 폭 경계였다.
#   58px 17자 / 64px 15자 / 72px 14자 / 80px 12자
# 쇼츠는 대부분 무음으로 보므로 자막이 사실상 주력 전달 수단인데, 58px는
# 화면에서 가장 작은 요소였다(프레임 높이의 4%).
CAPTION_MAX_CHARS = 14


# 자막 세로 위치(MarginV, 아래에서 px). 쇼츠 하단 약 400px은 제목·채널명
# 오버레이가 덮는다. 330이면 자막 박스가 1500~1590에 걸려 그 밑에 깔렸다.
ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,NanumGothic,72,&H00FFFFFF,&H000000FF,&H80101010,&H00000000,-1,0,0,0,100,100,0,0,3,12,0,2,60,60,480,1
Style: CapBox,NanumGothic,72,&HFF000000,&H000000FF,&H4D101010,&H00000000,-1,0,0,0,100,100,0,0,3,12,0,2,60,60,480,1
Style: CapText,NanumGothic,72,&H00FFFFFF,&H000000FF,&H00101010,&H00000000,-1,0,0,0,100,100,0,0,1,2,0,2,60,60,480,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

# 자막 인라인 강조색(ASS는 &HBBGGRR). 노랑=RGB(255,214,10)
_HL_ON = r"{\c&H0AD6FF&}"
_HL_OFF = r"{\c&HFFFFFF&}"
# 숫자+단위, 임팩트 키워드를 노랑 강조. 글자에 붙은 숫자("화곡6동", "제1호")는
# 이름이라 칠하지 않는다(10-11 지정 영상). 자릿수 단위 뒤의 숫자("2만6951가구"의
# 6951)는 같은 수의 뒷부분이라 칠한다(10-14 초안에서 "2만"만 노랗게 떴다).
# 숫자 뒤 단위까지 한 덩어리로 칠한다. 단위 목록이 짧았을 때는 "1분기"의 1, "67만
# 9886원"의 원 앞까지만 노랗게 떠서 숫자가 반쪽만 강조됐다(11-10 영상 0.8초·20초 자막).
# 긴 단위를 앞에 둔다(개월 > 개, 세대 > 세, %포인트 > %). "1주택자"의 주, "3건물"의
# 건처럼 다른 낱말의 첫 글자인 경우는 뺀다.
_NUM_UNIT = (r"(?:%\s?포인트|%p|%|퍼센트(?:\s?포인트)?|포인트|"
             r"(?:조|억|만|천)+(?:\s?(?:원(?![룸가])|가구|세대|명|채|건(?![물설축])))?|"
             r"원(?![룸가])|년|분기|개월|월|주(?!택)|일|배|채|가구|세대|평|㎡|위|건(?![물설축])|명|곳|호|층|세|개)")
_NUM_RE = re.compile(r"(?:(?<![가-힣A-Za-z\d,\.])|(?<=[조억만천]))\d[\d,\.]*\s?" + _NUM_UNIT + "?")
_KEYWORDS = ["폭등", "급등", "급락", "폭락", "역대급", "신고가", "최고치", "최고", "최저",
             "하락", "급증", "반등", "규제", "완화", "비상", "경고"]


def _highlight(text: str) -> str:
    """숫자·핵심 키워드를 노랑으로 감싸 시선을 끈다(ASS 인라인 태그)."""
    text = _NUM_RE.sub(lambda m: f"{_HL_ON}{m.group(0)}{_HL_OFF}", text)
    for kw in _KEYWORDS:
        text = text.replace(kw, f"{_HL_ON}{kw}{_HL_OFF}")
    return text


# 자막 줄을 끊으면 안 되는 자리. 숫자와 단위가 갈리면(2억 / 2천, 전국 / 1위)
# 읽는 쪽에서 한 덩어리로 안 보이고, 숫자에 거는 노랑 강조도 두 줄로 쪼개진다.
# 2026-09-14 검증 프레임에서 "…이광수 애널리스트가 정부" 처럼 조사 뒤에서
# 끊기는 것도 같이 나왔다.
_UNIT_TOK = re.compile(
    r"^(?:%|퍼센트|억|만원|만|천|원|년|배|채|가구|평|㎡|제곱미터|조|위|건|개월|명|주|일|개|층(?!간))")
# 앞 토큰이 숫자로 끝나면 다음 단위 토큰은 붙여 둔다.
_ENDS_NUM = re.compile(r"[\d]$")
# "2억 2천"처럼 금액이 두 토큰으로 이어지는 경우. 앞이 단위로 끝나고
# 뒤가 숫자로 시작하면 같은 수 하나다.
_ENDS_UNIT = re.compile(r"(?:%|억|만원|만|천|원|년|배|채|가구|세대|평|㎡|조|위|건|개월|명|주|일|개)$")
_STARTS_NUM = re.compile(r"^\d")


# 단지 이름이 줄 사이에서 갈렸다(10-08 "검단 푸르지오 더 / 베뉴는",
# "더샵' 도 / 대경선"). 이름에 자주 붙는 말은 앞 토큰과 묶는다.
_BRAND_TOK = re.compile(
    r"^[‘'\"“]?(?:푸르지오|자이|힐스테이트|아이파크|더샵|래미안|e편한세상|롯데캐슬|캐슬|위브|"
    r"센트레빌|베르힐|트리니뷰|베뉴|리센츠|헬리오시티|파크리오|엘스|아크로|디에이치|써밋|"
    r"포레나|하늘채|어울림|스위첸|데시앙|꿈에그린|센트럴|파크|시티|타워|팰리스|자이언트|"
    r"더휴|리버뷰|레이크|포레|에듀|프레스티지|퍼스트|그랑|SK뷰|화성파크드림|파크드림)")
# 뒤 말에 붙여 읽어야 하는 짧은 앞말("더 베뉴", "약 1.6배", "최대 92%", "사 주는").
_STICK_NEXT = {"더", "약", "총", "최대", "최소", "무려", "전용", "단", "안", "못", "잘",
               "꼭", "사", "또", "새", "옛", "각"}
# 앞 말에 붙여 읽어야 하는 말("생긴 뒤", "분양 때", "500가구 이상").
_STICK_PREV = {"뒤", "때", "후", "전", "중", "간", "수", "것", "등", "뿐",
               "이상", "이하", "미만", "초과", "이내", "가량", "정도"}
GLUE_MAX = CAPTION_MAX_CHARS + 4


def _glue_tokens(tokens: list[str]) -> list[list[str]]:
    """끊으면 안 되는 토큰끼리 미리 묶는다(숫자+단위, 관형사+의존명사, 단지 이름)."""
    groups: list[list[str]] = []
    stick = False
    quote_open = False
    for i, tok in enumerate(tokens):
        prev = groups[-1][-1] if groups else ""
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        # 앞이 숫자거나 이미 수 단위로 끝났으면, 뒤따르는 단위·조수사는
        # 같은 수의 일부다. "3천 건", "2억 2천", "3,481 가구" 모두 해당한다.
        num_like = bool(_ENDS_NUM.search(prev) or _ENDS_UNIT.search(prev))
        fits = groups and len(" ".join(groups[-1] + [tok])) <= GLUE_MAX
        if groups and (
            (num_like and _UNIT_TOK.match(tok))
            or (_ENDS_UNIT.search(prev) and _STARTS_NUM.match(tok))
            or prev in ("한", "두", "세", "네", "이", "그", "저")
            # 아래는 이름·수식을 지키려는 묶음이라 너무 길어지면 포기한다.
            or (fits and (stick or quote_open or _BRAND_TOK.match(tok)
                          or tok in _STICK_PREV
                          # "푸르지오 더 베뉴"의 '더'는 이름의 일부다.
                          or (tok == "더" and _BRAND_TOK.match(nxt))))
        ):
            groups[-1].append(tok)
        else:
            groups.append([tok])
        stick = tok in _STICK_NEXT
        # 따옴표로 연 이름은 닫힐 때까지 묶는다.
        n_q = len(re.findall(r"[‘’'“”\"]", tok))
        if n_q % 2 == 1:
            quote_open = not quote_open
    return groups


def _wrap_tokens(tokens: list[str], limit: int = CAPTION_MAX_CHARS) -> list[str]:
    """토큰을 limit자 이내 줄로 묶되, 붙여야 할 덩어리는 쪼개지 않는다."""
    lines: list[str] = []
    cur = ""
    for grp in _glue_tokens(tokens):
        piece = " ".join(grp)
        if not cur:
            cur = piece
        elif len(cur) + len(piece) + 1 <= limit:
            cur = f"{cur} {piece}"
        else:
            lines.append(cur)
            cur = piece
    if cur:
        lines.append(cur)
    return lines


def _split_phrases(text: str) -> list[str]:
    """문장을 짧은 구절(자막 한 줄)로 분할."""
    text = re.sub(r"\s+", " ", text).strip()
    # 문장부호 기준 1차 분할 후, 너무 길면 공백으로 2차 분할
    rough = re.split(r"(?<=[.!?])\s+|(?<=[다요])\s+", text)
    phrases: list[str] = []
    for r in rough:
        r = r.strip()
        if not r:
            continue
        if len(r) <= CAPTION_MAX_CHARS + 1:
            phrases.append(r)
        else:
            phrases.extend(_wrap_tokens(r.split(), limit=CAPTION_MAX_CHARS))
    return [p for p in phrases if p]


_SRT_TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{1,3})")


def parse_srt_cues(path) -> list[tuple[str, float, float]]:
    """SRT를 (텍스트, 시작초, 끝초) 리스트로. 실패하면 빈 리스트.

    edge-tts가 합성하면서 남긴 실제 발화 시각이다. 없거나 깨져도 파이프라인은
    글자수 비례 배분으로 돌아간다.
    """
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except (OSError, TypeError):
        return []
    cues, lines = [], raw.splitlines()
    for i, ln in enumerate(lines):
        m = _SRT_TIME_RE.search(ln)
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        st = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / (1000 if len(m.group(4)) == 3 else 100)
        en = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / (1000 if len(m.group(8)) == 3 else 100)
        text = []
        for nxt in lines[i + 1:]:
            if not nxt.strip() or _SRT_TIME_RE.search(nxt):
                break
            text.append(nxt.strip())
        if text:
            cues.append((" ".join(text), st, en))
    return cues


def _timings_from_cues(phrases: list[str], cues: list[tuple[str, float, float]],
                       total_sec: float) -> list[tuple[str, float, float]] | None:
    """발화 시각(cues)에 자막 구절을 맞춘다. 맞출 수 없으면 None.

    자막 원문(caption_script)과 발화 원문(speech_script)은 표기가 다르다
    ("84㎡" → "팔십사 제곱미터"). 그래서 글자를 직접 맞추지 않고, 각 구절의
    '발화 기준 길이'만큼 cue를 소비해 경계를 잡는다.
    """
    if not cues or not phrases:
        return None
    from src.script_gen.correct_terms import to_speech
    targets = [max(1, len(to_speech(p))) for p in phrases]
    total_target = sum(targets)
    total_cue = sum(len(c[0]) for c in cues) or 1
    scale = total_cue / total_target

    # edge-tts SubMaker는 문장 단위로 묶어 준다(실측: 대본 32구절 → 8구간).
    # 구절이 구간보다 많으므로 '구간 하나를 소비'하는 방식으로는 못 나눈다.
    # 대신 누적 발화 길이를 구간 시간축에 선형으로 투영해 경계를 잡는다.
    # 오차가 한 문장 안으로 묶여, 전체를 글자수로 배분하던 것보다 정확하다.
    spans, acc = [], 0.0
    for text, st, en in cues:
        n = max(1, len(text))
        spans.append((acc, acc + n, st, en))
        acc += n
    total_cue_chars = acc or 1

    def at(pos: float) -> float:
        """발화 누적 글자 위치 → 초."""
        pos = min(max(pos, 0.0), total_cue_chars)
        for lo, hi, st, en in spans:
            if pos <= hi:
                ratio = (pos - lo) / max(1e-6, hi - lo)
                return st + (en - st) * ratio
        return spans[-1][3]

    out, cursor = [], 0.0
    for ph, tgt in zip(phrases, targets):
        start = at(cursor)
        cursor += tgt * scale
        end = min(total_sec, max(at(cursor), start + 0.4))
        out.append((ph, start, end))
    if not out:
        return None
    # 첫 자막은 0초부터 띄운다. 발화가 0.2~0.4초에 시작해서 그때까지 자막이 없었고,
    # 피드에서 가장 먼저 보이는 첫 프레임이 글자 없는 스톡 사진이었다(11-10 영상
    # 0.0~0.1초). 쇼츠는 대부분 소리 없이 넘기므로 첫 프레임에 무슨 얘기인지 보여야 한다.
    ph, _, en = out[0]
    out[0] = (ph, 0.0, en)
    # 마지막은 오디오 끝까지 붙인다.
    ph, st, _ = out[-1]
    out[-1] = (ph, st, total_sec)
    return out


def _phrase_timings(caption_script: str, total_sec: float,
                    cues: list[tuple[str, float, float]] | None = None
                    ) -> list[tuple[str, float, float]]:
    """구절별 (구절, 시작, 끝). cues가 있으면 실제 발화 시각을 쓴다.

    없으면 예전처럼 오디오 길이에 글자수 비례로 배분한다. 비례 배분은
    숫자를 읽느라 길어지는 구간을 반영하지 못한다("4,278가구"는 글자수보다
    오래 걸린다).
    """
    phrases = _split_phrases(caption_script)
    if cues:
        fitted = _timings_from_cues(phrases, cues, total_sec)
        if fitted:
            return fitted
    total_chars = sum(len(p) for p in phrases) or 1
    t = 0.0
    out = []
    for ph in phrases:
        dur = max(0.9, total_sec * len(ph) / total_chars)
        start, end = t, min(total_sec, t + dur)
        out.append((ph, start, end))
        t = end
    return out


# ── 어절 강조(움직임 묶음) ──────────────────────────────
# 구절이 통째로 떴다 사라지기만 하면 자막 자리도 정지 화면이다. 지금 말하는 어절만
# 흰색으로 두고 나머지는 한 톤 낮춰, 읽는 자리가 말을 따라 움직이게 한다. 숫자와
# 핵심어의 노랑은 늘 그대로다(소리 없이 보는 사람에게는 그 숫자가 내용이다).
#
# 상자와 글자는 층을 나눠 그린다(CapBox 위에 CapText). 상자 스타일(BorderStyle 3)은
# 색이 바뀌는 자리마다 상자를 따로 그려서, 한 줄 안에서 색을 바꾸면 상자끼리 겹친
# 자리에 진한 세로 띠가 생긴다(11-25 검증 렌더: 어절 경계마다 띠가 섰다. 그 전에도
# 노란 숫자 양옆에 같은 띠가 있었다). 상자는 글자가 투명한 한 줄로 한 번만 그린다.
# 흐린 어절이 밝은 사진 위에서도 읽히게 이 상자는 조금 더 짙다(50% → 70%).
_DIM = r"{\c&HC3C3C3&}"
# 구절이 뜨는 순간 88%에서 100%로 키운다(0.11초).
_POP = r"{\fscx88\fscy88\t(0,110,\fscx100\fscy100)}"
# 어절 하나가 이보다 짧게 켜지면 깜빡임으로 보인다. 다음 어절과 묶는다.
MIN_WORD_SEC = 0.18


def _hl_mask(text: str) -> list[bool]:
    """글자마다 노랑으로 칠하는지. _highlight가 넣은 표시를 그대로 읽는다."""
    marked = _highlight(text)
    mask: list[bool] = []
    depth = i = 0
    while i < len(marked):
        if marked.startswith(_HL_ON, i):
            depth += 1
            i += len(_HL_ON)
        elif marked.startswith(_HL_OFF, i):
            depth = max(0, depth - 1)
            i += len(_HL_OFF)
        else:
            mask.append(depth > 0)
            i += 1
    return mask


def _word_steps(ph: str, start: float, end: float) -> list[tuple[int, int, float, float]]:
    """구절을 (글자 시작, 글자 끝, 시작초, 끝초) 어절 묶음으로 나눈다.

    시간은 읽는 길이(발화 표기 글자 수)에 비례해 나눈다. TTS가 주는 시각은 문장
    단위라 어절 시각은 어림이다. 정확한 가라오케가 아니라 '지금 이쯤을 읽는다'를
    보여 주는 용도다.
    """
    spans = [(m.start(), m.end()) for m in re.finditer(r"\S+", ph)]
    if len(spans) < 2 or end - start < 2 * MIN_WORD_SEC:
        return [(0, len(ph), start, end)]
    from src.script_gen.correct_terms import to_speech
    weights = [max(1, len(to_speech(ph[a:b]))) for a, b in spans]
    total = sum(weights)
    out: list[tuple[int, int, float, float]] = []
    t, head, acc = start, None, 0
    for (a, b), w in zip(spans, weights):
        head = a if head is None else head
        acc += w
        d = (end - start) * acc / total
        if d >= MIN_WORD_SEC:
            out.append((head, b, t, t + d))
            t, head, acc = t + d, None, 0
    if head is not None and out:        # 끝에 남은 짧은 어절은 앞 묶음에 붙인다
        a0, _, s0, _ = out.pop()
        out.append((a0, spans[-1][1], s0, end))
    elif head is not None:
        out.append((head, spans[-1][1], start, end))
    a0, b0, s0, _ = out[-1]
    out[-1] = (a0, b0, s0, end)         # 나눗셈 오차는 마지막 묶음이 받는다
    return out


def _step_text(ph: str, mask: list[bool], a: int, b: int, pop: bool = False) -> str:
    """ph의 a~b 글자(지금 말하는 어절)만 밝힌 자막 한 줄(ASS 인라인 태그)."""
    out = [_POP] if pop else []
    cur = None
    for i, ch in enumerate(ph):
        if ch != " ":
            col = _HL_ON if mask[i] else (_HL_OFF if a <= i < b else _DIM)
            if col != cur:
                out.append(col)
                cur = col
        out.append(ch)
    return "".join(out)


def build_caption_ass(caption_script: str, total_sec: float, out: Path,
                      cues: list[tuple[str, float, float]] | None = None,
                      motion: bool | None = None) -> Path:
    """교정된 자막을 ASS로 저장(스타일 내장). cues가 있으면 실제 발화 시각을 쓴다.

    motion이면 구절이 튕기며 뜨고 말하는 어절이 차례로 밝아진다(기본은 MOTION_FX).
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    motion = MOTION_FX if motion is None else motion
    body = []
    for ph, start, end in _phrase_timings(caption_script, total_sec, cues):
        ph = ph.replace("\n", " ").strip()
        if not motion:
            text = fix_glyphs(_highlight(ph))
            body.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Cap,,0,0,0,,{text}")
            continue
        mask = _hl_mask(ph)
        body.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},CapBox,,0,0,0,,"
                    f"{_POP}{fix_glyphs(ph)}")
        for k, (a, b, s, e) in enumerate(_word_steps(ph, start, end)):
            text = fix_glyphs(_step_text(ph, mask, a, b, pop=(k == 0)))
            body.append(f"Dialogue: 1,{_ass_time(s)},{_ass_time(e)},CapText,,0,0,0,,{text}")
    out.write_text(ASS_HEADER + "\n".join(body) + "\n", encoding="utf-8")
    return out


# 콜아웃이 이보다 짧으면 깜빡이는 것처럼 보인다.
MIN_CALLOUT_SEC = 0.8


def _clip_blocked(cs: float, ce: float, blocked: tuple[float, float] | None
                  ) -> tuple[float, float]:
    """금지 구간(기사 캡처)과 겹치는 부분을 잘라낸 (시작, 끝).

    양쪽에 다 걸치면(구절이 기사 구간을 통째로 감싸면) 더 긴 쪽을 남긴다.
    겹치지 않으면 그대로 돌려준다.
    """
    if not blocked:
        return cs, ce
    b0, b1 = blocked
    if ce <= b0 or cs >= b1:
        return cs, ce
    before, after = b0 - cs, ce - b1
    if after >= before:
        cs = max(cs, b1)
        return cs, max(ce, cs)      # 구절이 금지 구간에 통째로 들어가면 길이 0
    ce = min(ce, b0)
    return min(cs, ce), ce


# 콜아웃 하나당 목표 간격(초). 개수를 6으로 고정하면 길이에 따라 밀도가
# 달라진다 — 59초 영상은 듬성듬성해지고 37초 영상은 빽빽해진다. 길이 실험
# (SCRIPT_LEN_MODE)이 길이만 비교하려면 밀도가 두 조건에서 같아야 한다.
SEC_PER_CALLOUT = 8.0
MIN_CALLOUT_N = 4


# 첫 화면 숫자 카드. 쇼츠는 첫 1~2초에 넘길지가 정해진다(2026-10-01 레퍼런스
# 조사). 지금까지 첫 화면은 스톡 사진과 배너뿐이고, 숫자는 그 숫자를 읽는
# 순간에야 떴다. 앞 두 문장에서 가장 센 숫자를 0초부터 띄운다.
HOOK_MAX_SEC = 2.6
HOOK_SENTENCES = 2


def _plan_hook_overlay(caption_script: str, total_sec: float,
                       blocked: tuple[float, float] | None = None,
                       full: bool = False
                       ) -> tuple[Path, float, float, str] | None:
    """(경로, 0, 끝, 띄운 값). 앞 문장들에 숫자가 없으면 None."""
    from src.editor.stat_callout import pick_stat, render_stat_card, is_weak, is_bracket
    all_sents = [x.strip() for x in re.split(r"(?<=[다요죠?])[.!?]*\s+", caption_script or "")
                 if x.strip()]
    sents = all_sents[:HOOK_SENTENCES]
    from src.editor.compare_card import _values
    from src.editor.stat_callout import _UP_DONE, _DOWN_DONE, stat_context, approx_tail, with_tail
    best, best_sent = None, ""
    for sent in sents:
        # 바뀐 폭을 말하는 값을 먼저 쓴다("4424가구 감소", "1억 1000만 원 올랐").
        # pick_stat은 "A에서 B로"의 B를 고르는데, 첫 화면에 B만 뜨면 그게
        # 줄어든 양인지 남은 양인지 알 수 없다. 변화는 끝난 변화만 본다
        # ("6억 한도를 더 줄여야"는 줄어든 게 아니다, 10-08).
        for a, b, v in _values(sent):
            tail = sent[b:b + 8]
            up = bool(_UP_DONE.search(tail))
            down = bool(_DOWN_DONE.search(tail))
            if (up or down) and not is_weak(v) and not is_bracket(sent, v):
                best = (re.sub(r"\s*원$", "", v).replace("만 원", "만"), "up" if up else "down")
                best_sent = sent
                break
        if best:
            break
        # 문장 통째로 넣으면 pick_stat이 '센' 값을 고른다(% > 금액 > 기간).
        st = pick_stat(sent)
        if st and not is_weak(st[0]):
            best, best_sent = st, sent
            break
        if not best and st:
            best, best_sent = st, sent
    # 앞 두 문장에 '2년' 같은 기간만 있으면 첫 화면에 그것만 덩그러니 뜬다
    # (10-23 지정 영상: 이름표 없는 "2년"). 뒤 문장의 센 숫자를 대신 쓰고,
    # 그것도 없으면 첫 화면 카드를 띄우지 않는다.
    if not best or is_weak(best[0]):
        best = None
        for sent in all_sents[HOOK_SENTENCES:]:
            st = pick_stat(sent)
            if st and not is_weak(st[0]):
                best, best_sent = st, sent
                break
        if not best:
            note("첫 화면 숫자 카드: 앞 문장에 기간 같은 약한 숫자뿐이라 생략")
            return None
    label, direction = stat_context(best_sent, best[0])
    tail = approx_tail(best_sent, best[0])
    best = (with_tail(best[0], tail), direction)
    end = min(HOOK_MAX_SEC, total_sec)
    if blocked and blocked[0] > 0:
        end = min(end, blocked[0] - 0.1)
    if end < MIN_CALLOUT_SEC:
        return None
    path = VIDEO_DIR / "hook.png"
    render_stat_card(best[0], best[1], path, label=label, full=full)
    note(f"첫 화면 숫자 카드: {(label + ' ') if label else ''}{best[0]} (0~{end:.1f}s)")
    return path, 0.0, end, best[0]


# 전후 비교 막대 카드. 문장 하나가 읽히는 동안 띄운다.
COMPARE_MIN_SEC = 2.5
COMPARE_MAX_SEC = 4.5
COMPARE_MAX_N = 2


def _plan_compare_overlays(caption_script: str, total_sec: float, title_dur: float,
                           blocked: tuple[float, float] | None = None,
                           cues: list[tuple[str, float, float]] | None = None,
                           first_clear: bool = False, full: bool = False) -> list[tuple]:
    """대본의 'A에서 B로'를 막대 비교 카드로 띄울 (경로, 시작, 끝, 쌍) 계획.

    첫 값을 읽기 시작할 때 띄워 두 번째 값을 다 읽고 1초 뒤까지 둔다.
    값과 시점 이름은 대본 그대로다(compare_card 참고).
    first_clear면 첫 화면(0~HOOK_MAX_SEC)에 걸리는 카드는 만들지 않는다.
    """
    from src.editor.compare_card import find_pairs, render_compare_card
    norm = re.sub(r"\s+", " ", caption_script or "").strip()
    pairs = find_pairs(norm)
    if not pairs:
        return []
    spans, pos = [], 0
    for ph, s, e in _phrase_timings(caption_script, total_sec, cues):
        i = norm.find(ph, pos)
        if i < 0:
            i = pos
        spans.append((i, i + len(ph), s, e))
        pos = i + len(ph)

    def _at(char_pos: int) -> tuple[float, float]:
        for a, b, s, e in spans:
            if a <= char_pos < b:
                return s, e
        return spans[-1][2], spans[-1][3]

    m_end = re.search(r"(?<=[다요죠])[.!?]+(?!\d)", norm)
    first_end = m_end.end() if m_end else len(norm)
    out: list[tuple[Path, float, float]] = []
    for p in pairs:
        if len(out) >= COMPARE_MAX_N:
            break
        s0, _ = _at(p.start_pos)
        _, e1 = _at(max(0, p.end_pos - 1))
        cs = max(s0, title_dur)
        # 첫 문장의 비교면 0초부터 띄워 첫 화면으로 쓴다. 그러지 않으면 곧
        # 이어지는 기사 화면(약 3초부터)에 잘려 1초도 못 뜬다(10-03 지정 대본).
        if title_dur == 0 and not out and p.start_pos < first_end and not first_clear:
            cs = 0.0
        ce = min(total_sec, max(cs + COMPARE_MIN_SEC, min(e1 + 1.0, cs + COMPARE_MAX_SEC)))
        cs, ce = _clip_blocked(cs, ce, blocked)
        if ce - cs < COMPARE_MIN_SEC - 0.5:
            continue
        if first_clear and cs < HOOK_MAX_SEC:
            continue
        if out and cs < out[-1][2] + 0.5:
            continue
        path = VIDEO_DIR / f"compare_{len(out)}.png"
        render_compare_card(p, path, full=full)
        out.append((path, cs, ce, p))
        note(f"비교 카드 {cs:5.1f}~{ce:5.1f}s  {p.label1} {p.v1} / {p.label2} {p.v2}")
    return out


# 이름표가 이보다 짧게 뜨면 읽기 전에 사라진다. 긴 문장이라도 이보다 오래 두지 않는다.
TAG_MIN_SEC = 1.2
TAG_MAX_SEC = 7.0


def _plan_tag_overlays(caption_script: str, total_sec: float,
                       cues: list[tuple[str, float, float]] | None = None,
                       blocked: tuple[float, float] | None = None,
                       avoid: list[tuple[float, float]] | None = None,
                       clear_until: float = 0.0) -> list[tuple[Path, float, float]]:
    """말한 사람·출처·해설 이름표를 띄울 (경로, 시작, 끝) 계획.

    그 문장을 읽는 동안 띄운다. 기사 화면(blocked)과 비교 카드(avoid, 이름표 자리까지
    내려온다)가 떠 있는 동안은 피하고, 비워 두는 첫 화면(clear_until)에는 띄우지 않는다.
    """
    from src.editor.lower_third import find_tags, render_tag
    tags = find_tags(caption_script)
    if not tags:
        return []
    norm = re.sub(r"\s+", " ", caption_script or "").strip()
    spans, pos = [], 0
    for ph, s, e in _phrase_timings(caption_script, total_sec, cues):
        i = norm.find(ph, pos)
        if i < 0:
            i = pos
        spans.append((i, i + len(ph), s, e))
        pos = i + len(ph)

    def _at(char_pos: int) -> tuple[float, float]:
        for a, b, s, e in spans:
            if a <= char_pos < b:
                return s, e
        return spans[-1][2], spans[-1][3]

    out: list[tuple[Path, float, float]] = []
    for t in tags:
        s, _ = _at(t.start_pos)
        _, e = _at(max(0, t.end_pos - 1))
        s = max(s, clear_until, out[-1][2] + 0.15 if out else 0.0)
        # 끝 프레임은 첫 프레임과 이어지는 자리라 이름표를 남기지 않는다.
        e = min(e, s + TAG_MAX_SEC, total_sec - 0.25)
        for win in [blocked] + list(avoid or []):
            s, e = _clip_blocked(s, e, win)
        if e - s < TAG_MIN_SEC:
            continue
        path = VIDEO_DIR / f"tag_{len(out)}.png"
        render_tag(t, path)
        out.append((path, s, e))
        note(f"이름표 {s:6.1f}~{e:5.1f}s  {t.kind}: {t.text}")
    return out


def _plan_stat_overlays(caption_script: str, total_sec: float, title_dur: float,
                        max_n: int | None = None,
                        blocked: tuple[float, float] | None = None,
                        cues: list[tuple[str, float, float]] | None = None,
                        avoid: list[tuple[float, float]] | None = None,
                        skip_values: set[str] | None = None,
                        full: bool = False,
                        clear_until: float = 0.0
                        ) -> list[tuple[Path, float, float]]:
    """대본 구절에서 핵심 수치를 뽑아 (스탯카드경로, 시작, 끝) 오버레이 계획 생성.

    앞에서부터 max_n개를 집고 끊으면 콜아웃이 도입부에만 몰린다. 55초짜리
    실측에서 후보가 11개였는데 앞 3개가 전부 0~9초에 있었고, 나머지 46초에는
    하나도 뜨지 않았다(검증 프레임 8장 중 0장). 화면 중앙을 채우라고 만든
    기능인데 사실상 없는 기능이었다.

    그래서 영상 전체를 max_n 구간으로 나눠 구간마다 하나씩 고른다. 같은
    수치가 연달아 나오면 건너뛴다.

    blocked 구간(기사 캡처)에는 띄우지 않는다. 기사 카드 자체가 글자로 꽉 찬
    화면이라, 그 위에 210px 숫자 패널을 얹으면 둘 다 못 읽는다
    (2026-09-14 검증 프레임 12초 지점에서 실제로 그렇게 나왔다).
    """
    from src.editor.stat_callout import (pick_stat, pick_keyword, range_head, approx_tail, with_tail,
                                          render_stat_card, is_weak, stat_context, rank_continues_list,
                                          unreal_after)
    if max_n is None:
        max_n = max(MIN_CALLOUT_N, round(total_sec / SEC_PER_CALLOUT))
    cands, kw_cands = [], []
    n_phrase = n_stat = n_blocked = 0
    # 구절이 든 문장을 찾아 둔다. 카드 이름표와 화살표는 문장 단위로 정한다
    # (구절만 보면 "8.54%"와 "늘었습니다"가 다른 자막 줄로 갈린다).
    norm = re.sub(r"\s+", " ", caption_script or "").strip()
    sent_spans = [(m.start(), m.end()) for m in
                  re.finditer(r".+?(?:(?<=[다요죠])[.!?]+(?!\d)|$)", norm) if m.group(0).strip()]
    pos = 0

    def _sentence_at(i: int) -> tuple[str, int]:
        for a, b in sent_spans:
            if a <= i < b:
                return norm[a:b].strip(), i - a
        return "", 0

    for ph, s, e in _phrase_timings(caption_script, total_sec, cues):
        ph_at = norm.find(ph, pos)
        if ph_at >= 0:
            pos = ph_at + len(ph)
        if e <= title_dur:      # 타이틀카드 구간은 건너뜀
            continue
        n_phrase += 1
        cs, ce = max(s, title_dur), min(total_sec, e + 0.4)
        # 기사 캡처 구간과 겹치면 통째로 버리고 있었는데, 살짝 걸친 후보까지
        # 날아갔다. 2026-09-16 실측: 12.1~14.0s의 "0.34%"가 12.4s에 끝나는
        # 기사 구간에 0.3초 걸려 버려졌고, 그 탓에 12.4~20.8s 8초가 비었다.
        # 겹치지 않는 쪽으로 잘라 쓰고, 남는 길이가 모자랄 때만 버린다.
        cs, ce = _clip_blocked(cs, ce, blocked)
        in_article = ce - cs < MIN_CALLOUT_SEC
        # 비워 두는 첫 화면(0~clear_until)에 걸친 숫자는 버리지 않고 그 뒤로 미룬다.
        # 통째로 버리면 첫 문장의 핵심 숫자가 카드로 한 번도 안 나온다.
        # 미룰 만큼 남지 않으면(첫 화면 안에서 끝나는 구절) 예전처럼 띄우지 않는다.
        if cs < clear_until:
            if ce - clear_until < MIN_CALLOUT_SEC:
                continue
            cs = clear_until
        # 비교 카드가 떠 있는 동안에는 숫자 카드를 겹쳐 띄우지 않는다.
        if any(cs < b and ce > a for a, b in (avoid or [])):
            continue
        st = pick_stat(ph)
        # 자막 줄이 "1, 2위"의 쉼표에서 끊기면 이 구절에는 "2위"만 남는다(12-20 지정 영상).
        if st and ph_at > 0 and rank_continues_list(norm[max(0, ph_at - 8):ph_at], ph):
            st = None
        if st and skip_values and st[0] in skip_values:
            continue      # 첫 화면에 이미 띄운 숫자
        if st:
            sent, off = _sentence_at(ph_at if ph_at >= 0 else 0)
            label, direction = stat_context(sent, st[0], near=off) if sent else ("", "flat")
            head = "" if "~" in st[0] else range_head(sent, st[0], near=off)
            big = f"{head}~{st[0]}" if head else st[0]
            tail = approx_tail(sent, st[0], near=off)
            st = (with_tail(big, tail), direction, label)
            n_stat += 1
            if in_article:
                n_blocked += 1
                continue
            cands.append((st, cs, ce))
            continue
        # 수치가 없는 구절은 핵심어 후보로 남겨 둔다. 대본 후반은 해석이라
        # 숫자가 없고, 없는 숫자를 만들 수는 없다(규칙 17). 화면을 채우면서
        # 없는 사실을 만들지 않는 방법이 이것뿐이다.
        if not in_article:
            kw = pick_keyword(ph)
            # 자막 줄이 핵심어 바로 뒤에서 끊기면 '신호·우려'가 다음 구절로 넘어간다. 대본 전체로 다시 본다.
            if kw and ph_at >= 0:
                k_at = norm.find(kw, ph_at)
                if k_at >= 0 and unreal_after(norm, k_at + len(kw)):
                    kw = None
            if kw:
                kw_cands.append(((kw, "flat"), cs, ce))
    note(f"콜아웃 후보: 구절 {n_phrase}개 중 수치 {n_stat}개 "
         f"(기사구간 제외 {n_blocked}개) → 수치 {len(cands)}개 · 핵심어 {len(kw_cands)}개")
    if not cands and not kw_cands:
        return []

    span_start = title_dur
    span = max(0.1, total_sec - span_start)
    picked: list[tuple] = []
    used = set()
    for i in range(max_n):
        lo = span_start + span * i / max_n
        hi = span_start + span * (i + 1) / max_n
        bucket = [c for c in cands
                  if c[1] not in used and lo <= c[1] < hi
                  and not (picked and picked[-1][0][0] == c[0][0])]
        if not bucket:
            continue
        # 한 구간에 여러 후보가 있으면 강한 수치(%·억·가구 …)를 먼저 쓴다.
        bucket.sort(key=lambda c: (is_weak(c[0][0]), c[1]))
        st, s, e = bucket[0]
        picked.append((st, s, e))
        used.add(s)

    # 구간마다 하나씩만 고르면, 수치가 한쪽에 몰린 대본에서 전체가 한두 개로
    # 끝난다(실측 58초 영상에서 1개). 자리가 남으면 남은 후보로 채운다.
    # 다만 서로 최소 4초는 떨어뜨려 연달아 튀어나오지 않게 한다.
    if len(picked) < max_n:
        # 수치가 남아 있으면 먼저 쓰고, 그다음에 핵심어로 빈 구간을 채운다.
        for st, s, e in cands + kw_cands:
            if len(picked) >= max_n:
                break
            if s in used:
                continue
            if any(abs(s - ps) < 4.0 for _, ps, _ in picked):
                continue
            if any(st[0] == pst[0] for pst, _, _ in picked):
                continue      # 같은 수치 반복은 안 쓴다
            picked.append((st, s, e))
            used.add(s)

    # 겹침·과다 노출 정리. 구절이 길면 그 구절 길이만큼(10초까지) 큰 숫자가
    # 화면에 박혀 있게 되고, 앞뒤 구간에서 하나씩 고르다 보면 두 개가 동시에
    # 떠 있는 구간도 생긴다. 다음 콜아웃 직전까지로 자르고 상한을 둔다.
    picked.sort(key=lambda c: c[1])
    overlays = []
    for i, (st, s, e) in enumerate(picked):
        e = min(e, s + STAT_MAX_SEC)
        if i + 1 < len(picked):
            e = min(e, picked[i + 1][1] - 0.2)
        for a, _b in (avoid or []):
            if s < a:
                e = min(e, a - 0.2)
        if e - s < MIN_CALLOUT_SEC:   # 너무 짧으면 깜빡이는 것처럼 보인다
            continue
        path = VIDEO_DIR / f"stat_{len(overlays)}.png"
        render_stat_card(st[0], st[1], path, label=st[2] if len(st) > 2 else "", full=full)
        overlays.append((path, s, e))
    return overlays


def _seg_filter(idx: int, dur: float, zoom_in: bool,
                scroll: bool = False, fit: bool = False,
                punch: bool = False, is_video: bool = False,
                scroll_to: int | None = None,
                kind: str | None = None, cut_punch: bool = False,
                exact: bool = False, hold: float = 0.0) -> str:
    """한 세그먼트의 필터 체인([idx:v] → [vidx]).

    scroll=True(긴 기사): 폭 맞추고 위→아래로 천천히 세로 스크롤.
    fit=True(짧은 기사 카드): 폭 맞추고 어두운 배경 중앙에 정적 배치(잘림·백지 없음).
    punch=True(타이틀카드): 같은 12% 줌을 세그먼트 길이 안에 다 쓴다. 기본 줌
        속도는 프레임당 고정이라 1.5초짜리에서는 5%밖에 안 움직여 사실상 정지
        화면으로 보인다. 첫 화면이 움직이는지 아닌지가 이 변경의 핵심이다.
    그 외: zoompan 켄번즈(d=1, 출력프레임 on 으로 줌 구동).
    kind가 있으면(움직임 묶음) 가운데 줌 대신 그 움직임을 쓴다(motion.kenburns).
        cut_punch: 컷이 바뀌는 순간 짧게 당겼다 놓는다. exact: 줌을 이 컷 안에 다 쓴다.
    hold가 있으면 입력이 그림 여러 장(한 줄씩 나타나는 기사 화면)이다. 마지막 장을
        hold초까지 붙든다.
    """
    pre = (f"tpad=stop_mode=clone:stop_duration={hold:.3f},trim=duration={hold:.3f},"
           if hold else "")
    if scroll:
        # 폭 1080에 맞춘 세로 긴 기사 이미지를 위에서 아래로 스크롤한다.
        # scroll_to가 있으면(강조 문장 위치) 거기까지만 내려가 멈춘다.
        # 끝까지 내려가면 5초 안에 3400px을 지나가 아무것도 못 읽는다.
        scroll_sec = max(0.1, dur - (1.2 if scroll_to is not None else 0.4))
        dist = f"min(ih-{H},{scroll_to})" if scroll_to is not None else f"(ih-{H})"
        chain = (
            f"{pre}scale={W}:-2,"
            f"crop={W}:{H}:0:'{dist}*min(1,t/{scroll_sec:.3f})'"
        )
        return f"[{idx}:v]{chain},setsar=1[v{idx}]"
    if fit:
        # 짧은 카드: 폭 맞춘 뒤 어두운 캔버스 중앙에 배치(패딩)
        chain = (f"{pre}scale={W}:-2,"
                 f"pad={W}:{H}:0:(oh-ih)/2:color=0x101624")
        return f"[{idx}:v]{chain},setsar=1[v{idx}]"
    if is_video:
        # 실사 영상은 이미 움직인다. 켄번즈를 얹으면 화면이 두 번 흔들려
        # 오히려 산만하다. 프레임레이트만 맞추고 채워 넣는다.
        chain = (f"fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase,"
                 f"crop={W}:{H}")
        return f"[{idx}:v]{chain},setsar=1[v{idx}]"
    if KENBURNS and kind and not punch:
        chain = ("scale=1296:2304:force_original_aspect_ratio=increase,crop=1296:2304,"
                 + mo.kenburns(kind, dur, punch=cut_punch, exact=exact))
    elif KENBURNS:
        # 과도한 업스케일은 CI에서 느리다 → 1.2배(1296x2304)면 충분.
        rate = 0.0012
        if punch:
            # 12%를 이 세그먼트 안에서 다 쓴다(프레임 수로 나눈다).
            rate = 0.12 / max(1.0, dur * FPS)
        if zoom_in:
            z = f"min(1.0+{rate:.6f}*on,1.12)"
        else:
            z = f"max(1.12-{rate:.6f}*on,1.0)"
        chain = (
            f"scale=1296:2304:force_original_aspect_ratio=increase,crop=1296:2304,"
            f"zoompan=z='{z}':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"s={W}x{H}:fps={FPS}"
        )
    else:
        chain = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
    return f"[{idx}:v]{chain},setsar=1[v{idx}]"


ARTICLE_MAX_SEC = 5.0
# 실험 '기사 화면 위치' late 팔: 배경 컷의 이 비율을 지난 자리에 기사 화면을 넣는다.
ARTICLE_LATE_AT = 0.45
# 화면 구성 판. 토픽 기록에 남겨 분석 리포트가 바꾸기 전후를 가른다.
# 2026-10-10: 기사 화면을 '캡처 윗부분 + 원문 강조 문장 크게'로, 숫자 카드 이름표,
# 자막 묶음 규칙.
# 2026-11-10: 첫 자막을 0초부터, 나레이션 앞 무음 제거, 자막 숫자 강조 단위,
# 썸네일 화살표 방향. 첫 화면이 달라지므로 3초·8초 유지를 이 판부터 따로 모은다.
# 2026-11-25: 움직임 묶음(motion.py). 자막 어절 강조, 카드 등장 움직임, 컷 팬·펀치 줌,
# 기사 화면 밀어 넣기. 내용과 배치는 그대로고 움직임만 달라진다.
# 2026-11-26: 이름표(말한 사람·출처·임장왕 체크, lower_third.py)와 기사 화면의 강조 문장이
# 한 줄씩 나타나는 연출. 나레이션의 문장 사이 공백도 줄인다(_pause_cuts). 화면에 새 요소가
# 생기고 같은 대본의 영상 길이가 달라지므로 판을 따로 올린다.
LAYOUT_VERSION = "2026-11-26" if (MOTION_FX or PAUSE_TRIM) else "2026-11-10"
VIDEO_EXTS = (".mp4", ".mov", ".webm", ".m4v")


def _is_video(path) -> bool:
    return str(path).lower().endswith(VIDEO_EXTS)


def _plan_segments(title_card: Path, article_img: Path | None,
                   bg_paths: list[Path], dur: float,
                   motion: bool | None = None) -> list[tuple[Path, float]]:
    """도입 3~4초 룰 + 3초 컷 + 기사 중간 배치.

    TITLE_CARD_IN_VIDEO가 꺼져 있으면 타이틀카드 컷을 아예 넣지 않는다.
    카드는 썸네일로만 쓰고 영상은 첫 프레임부터 내용으로 시작한다.
    """
    t_title = min(TITLE_CARD_MAX_SEC, dur * 0.2) if TITLE_CARD_IN_VIDEO else 0.0
    # 기사 화면은 출처를 보여 주는 컷이다. 8초 동안 글자로 꽉 찬 페이지를
    # 스크롤하던 것을 5초 안쪽으로 줄이고, 강조 문장까지만 내려간다(10-02).
    t_article = min(ARTICLE_MAX_SEC, max(4.0, dur * 0.09)) if article_img else 0.0
    # 움직임 묶음에서는 3~3.5초로 더 줄인다(motion.ARTICLE_MAX_SEC의 설명 참고).
    if article_img and (MOTION_FX if motion is None else motion):
        t_article = min(mo.ARTICLE_MAX_SEC, max(mo.ARTICLE_MIN_SEC, dur * 0.07))
    rest = max(1.0, dur - t_title - t_article)
    # 실험: 컷 길이. 2초 팔이면 같은 길이에 컷이 1.5배 많아진다.
    from src.experiments import arm
    max_cut = 2.0 if arm("cut_pace") == "2s" else IMAGE_MAX_SEC
    n_img = max(1, math.ceil(rest / max_cut))
    per = rest / n_img

    imgs = cycle(bg_paths) if bg_paths else cycle([title_card])
    img_segs = [(next(imgs), per) for _ in range(n_img)]
    if not img_segs and not article_img:
        # 배경도 기사도 없는 극단적인 경우엔 카드라도 띄운다(빈 영상 방지).
        img_segs = [(title_card, rest)]

    segs: list[tuple[Path, float]] = [(title_card, t_title)] if t_title > 0 else []
    if article_img and img_segs:
        # 기본은 첫 이미지컷 뒤(약 3~8초)에 기사 화면을 넣는다.
        # 실험 '기사 화면 위치'의 late 팔은 영상 중간으로 옮긴다. 구간별 시청 유지에서
        # 3초에 남아 있던 시청자의 40%가 8초 전에 떠나는데(10-10판 9편 중앙값, 11-10
        # 리포트) 그 5초가 통째로 글자만 있는 정지 화면이다. 게다가 이 구간에는 숫자
        # 카드를 못 띄워서, 첫 문장의 핵심 숫자가 카드로 한 번도 안 나온다(11-10 영상:
        # 제목의 1만 8452건은 자막으로만 지나가고 첫 숫자 카드가 19초에 떴다).
        # 맨 끝 컷은 첫 컷과 이어 붙이는 자리라 기사 화면을 두지 않는다.
        k = 1
        if arm("article_pos") == "late" and len(img_segs) >= 4:
            k = min(len(img_segs) - 1, max(2, round(len(img_segs) * ARTICLE_LATE_AT)))
        segs.extend(img_segs[:k])
        segs.append((article_img, t_article))
        segs.extend(img_segs[k:])
    elif article_img:
        segs.append((article_img, t_article))
    else:
        segs.extend(img_segs)

    # 반올림 오차를 마지막 세그먼트에서 보정
    diff = dur - sum(d for _, d in segs)
    if segs:
        last_img, last_d = segs[-1]
        segs[-1] = (last_img, max(0.5, last_d + diff))
    # 끝 컷을 첫 컷과 같은 사진으로 맞춘다. 쇼츠는 끝나면 바로 처음부터 다시
    # 돌아서, 끝 화면이 첫 화면으로 이어지면 끊김 없이 한 번 더 보게 된다
    # (반복 재생은 배포 신호다, 2026-10-01 레퍼런스 조사). compose가 이 컷을
    # 줌아웃으로 돌려 첫 컷의 시작 배율(1.0)에서 끝나게 한다.
    first = next((p for p, _ in segs if str(p) != str(title_card)
                  and str(p) != str(article_img or "")), None)
    if first is not None and len(segs) >= 4 and not _is_video(first):
        segs[-1] = (first, segs[-1][1])
    return segs


def _sub_filter(ass_path: Path, fonts_dir: Path) -> str:
    """ASS 자막 번인 필터. 스타일은 ASS에 내장, fontsdir로 번들 폰트 지정."""
    p = ass_path.as_posix().replace(":", r"\:")
    fd = fonts_dir.as_posix().replace(":", r"\:")
    return f"subtitles='{p}':fontsdir='{fd}'"


def compose(caption_script: str, audio_path: Path, title_card: Path,
            article_img: Path | None, bg_paths: list[Path],
            out_name: str = "final", banner: Path | None = None,
            srt_path: Path | None = None, banner_plain: Path | None = None,
            motion: bool | None = None) -> Path:
    """단일 filter_complex 패스로 켄번즈+concat+(상단배너)+자막번인+오디오mux.

    motion(기본 MOTION_FX)이면 움직임 묶음을 켠다(src/editor/motion.py).
    banner_plain은 강조어를 칠하지 않은 배너다. 주면 첫 0.45초는 그것을 띄우고
    그 뒤 banner로 바꿔, 강조어가 노랗게 켜지는 것처럼 보이게 한다.

    per-세그먼트 클립을 만들어 concat 데뮤서로 잇는 방식은 zoompan 타임스탬프
    문제로 세그먼트가 유실될 수 있어, concat '필터'로 한 번에 합친다.
    banner가 주어지면 타이틀카드 이후 전 구간 상단에 헤드라인 배너를 오버레이해
    어떤 프레임이 Shorts 썸네일로 뽑혀도 헤드라인이 보이게 한다.
    """
    FINAL_DIR.mkdir(parents=True, exist_ok=True)
    out_path = FINAL_DIR / f"{out_name}.mp4"
    motion = MOTION_FX if motion is None else motion
    dur = _ffprobe_duration(audio_path)
    # 앞 무음을 잘라 내고, 그만큼 전체 길이와 발화 시각을 당긴다.
    lead = _lead_trim(audio_path)
    # 문장 사이와 끝의 무음도 줄인다. 잘라 낸 만큼 전체 길이와 발화 시각을 당긴다.
    cuts = _pause_cuts(audio_path, dur, lead) if PAUSE_TRIM else []
    # 소리를 먼저 잘라 보고, 제대로 잘렸을 때만 화면 시각을 당긴다(_tighten_audio 참고).
    tight = _tighten_audio(audio_path, lead, cuts, dur) if cuts else None
    if tight is None:
        cuts = []
    dur -= lead
    raw_dur = dur
    dur -= sum(b - a for a, b in cuts)
    log.info(f"  오디오 길이 {dur:.1f}s" + (f" (앞 무음 {lead:.2f}s 제거)" if lead else "")
             + (f" (사이 공백 {len(cuts)}곳 {raw_dur - dur:.1f}s 제거)" if cuts else ""))
    # TTS가 남긴 실제 발화 시각. 자막과 콜아웃이 같은 타임라인을 쓰도록
    # 한 번만 읽어 둘 다에 넘긴다.
    cues = parse_srt_cues(srt_path) if srt_path else []
    if lead:
        cues = [(t, max(0.0, a - lead), max(0.0, b - lead)) for t, a, b in cues]
        note(f"나레이션 앞 무음 {lead:.2f}s 제거")
    if cuts:
        cues = [(t, _shift(a, cuts), _shift(b, cuts)) for t, a, b in cues]
        note(f"나레이션 사이 공백 {len(cuts)}곳 {raw_dur - dur:.1f}s 제거 "
             f"({raw_dur:.1f}s → {dur:.1f}s, 문장 사이 {PAUSE_KEEP_SEC}s)")
    note(f"자막 타이밍: {'발화 시각 ' + str(len(cues)) + '구간' if cues else '글자수 비례(폴백)'}")

    # 자막 SRT·폰트는 비ASCII(한글) 경로에서 libass가 실패할 수 있어 임시 ASCII 폴더에 둔다.
    asset_dir = Path(tempfile.gettempdir()) / "imjang_subs"
    asset_dir.mkdir(exist_ok=True)
    for ttf in FONT_DIR.glob("*.ttf"):
        dst = asset_dir / ttf.name
        if not dst.exists():
            shutil.copyfile(ttf, dst)
    ass = build_caption_ass(caption_script, dur, asset_dir / "display.ass", cues=cues,
                            motion=motion)
    segs = _plan_segments(title_card, article_img, bg_paths, dur, motion=motion)
    # 배너 등장 시점과 콜아웃 시작 기준. 타이틀카드를 안 넣으면 0이고,
    # 그러면 배너가 0초부터 뜨고 콜아웃도 곧바로 시작할 수 있다.
    title_dur = (segs[0][1] if segs and str(segs[0][0]) == str(title_card) else 0.0)
    log.info(f"  세그먼트 {len(segs)}개 (타이틀 {title_dur:.1f}s 등)")
    # 구간 전환(움직임 묶음). 기사 화면만 밀어 넣고 밀어 낸다. 전환이 걸린 자리의 앞
    # 세그먼트는 그만큼 길게 렌더한다. 컷 시각과 전체 길이는 전환이 없을 때와 같다.
    trans: list[str | None] = [None] * max(0, len(segs) - 1)
    if motion and article_img:
        for i in range(len(trans)):
            if str(segs[i + 1][0]) == str(article_img):
                trans[i] = mo.XFADE_IN
            elif str(segs[i][0]) == str(article_img):
                trans[i] = mo.XFADE_OUT
    seg_len = [d + (mo.XFADE_SEC if i < len(trans) and trans[i] else 0.0)
               for i, (_, d) in enumerate(segs)]
    # 기사 캡처 세그먼트의 시간대를 구해 콜아웃 금지 구간으로 넘긴다.
    blocked = None
    if article_img:
        t = 0.0
        for i, (img, d) in enumerate(segs):
            if str(img) == str(article_img):
                # 밀려 나가는 동안에도 기사 화면이 보인다. 그만큼 더 막는다.
                out_tail = mo.XFADE_SEC if i < len(trans) and trans[i] else 0.0
                blocked = (t, t + d + out_tail)
                break
            t += d
    from src.experiments import arm
    hook_on = arm("hook_card") == "on"      # 실험: 첫 화면 숫자 카드
    # 실험: 숫자·비교 카드를 남색 정보 화면 전체로 띄우는지(graphic) 사진 위에 얹는지
    graphic = arm("bg_mode") == "graphic"
    note(f"실험 배정: 첫 화면 숫자 카드 {'켬' if hook_on else '끔'}, 배경음 "
         f"{arm('bgm')}, 컷 길이 {arm('cut_pace')}, 숫자 구간 배경 {arm('bg_mode')}, "
         f"기사 화면 위치 {arm('article_pos')}")
    # 끔 팔은 첫 화면(0~HOOK_MAX_SEC)을 비운다. 10-05 초안(끔 배정)에서 첫 문장의
    # "86주"가 숫자 카드로 0.1초에 떠, 켠 날과 첫 화면이 같았다. 첫 문장 비교
    # 카드도 같은 이유로 뺀다(바로 뒤가 기사 화면이라 미룰 자리가 없다).
    first_clear = title_dur == 0 and not hook_on
    compares = _plan_compare_overlays(caption_script, dur, title_dur, blocked=blocked, cues=cues,
                                      first_clear=first_clear, full=graphic)
    # 비교 카드가 첫 화면부터 뜨면 그게 첫 화면 카드다. 둘을 겹쳐 띄우지 않는다.
    opens_with_compare = any(c[1] < HOOK_MAX_SEC for c in compares)
    hook = (_plan_hook_overlay(caption_script, dur, blocked=blocked, full=graphic)
            if title_dur == 0 and not opens_with_compare and hook_on else None)
    avoid = [(c[1], c[2]) for c in compares] + ([(hook[1], hook[2])] if hook else [])
    # 첫 화면·비교 카드에 이미 나온 숫자는 숫자 카드로 다시 띄우지 않는다
    # (10-03 지정 영상: 비교 카드의 37.7%가 4초 뒤 숫자 카드로 또 떴다).
    shown = {hook[3]} if hook else set()
    if compares:
        from src.editor.compare_card import _short
        for c in compares:
            shown |= {_short(c[3].v1), _short(c[3].v2)}
    pair_of = {str(c[0]): c[3] for c in compares}
    compares = [c[:3] for c in compares]
    stats = _plan_stat_overlays(caption_script, dur, title_dur, blocked=blocked, cues=cues,
                                avoid=avoid, skip_values=shown or None, full=graphic,
                                clear_until=HOOK_MAX_SEC if first_clear else 0.0)
    # 숫자 카드·비교 카드·첫 화면 카드는 같은 방식(전체 화면 PNG, 시간 구간)으로 얹는다.
    stats = sorted(stats + compares + ([hook[:3]] if hook else []), key=lambda x: x[1])
    # 계획을 파일로 남긴다. 콜아웃이 떴는지 아닌지는 프레임 몇 장을 떠서
    # 눈으로 맞히기 어렵다(2~3.5초씩만 뜬다). 검증 아티팩트에 같이 실어
    # 몇 시에 무엇이 뜨는지 바로 보게 한다.
    note(f"영상 {dur:.1f}s · 컷 {len(segs)}개 · 타이틀카드 {title_dur:.1f}s"
         + (f" · 기사 {blocked[0]:.1f}~{blocked[1]:.1f}s(콜아웃 금지)" if blocked else ""))
    for pth, a, b in stats:
        note(f"콜아웃 {a:6.1f}~{b:5.1f}s  {pth.name}")
    if not stats:
        note("콜아웃 없음")
    log.info(f"  숫자 콜아웃 {len(stats)}개"
             + (f" (기사 구간 {blocked[0]:.1f}~{blocked[1]:.1f}s 제외)" if blocked else ""))
    # 카드가 나타나는 방식(움직임 묶음). 비교 카드는 막대가 자라고, 전체 화면 카드는
    # 옆에서 밀려 들어오고, 사진 위 카드는 튕기며 커진다.
    anim: dict[str, dict] = {}
    if motion:
        from src.editor.compare_card import render_compare_frames
        for pth, _s, _e in stats:
            key = str(pth)
            if key in pair_of:
                src, n = render_compare_frames(pair_of[key], Path(pth).with_suffix(""),
                                               full=graphic, n=mo.BARS_FRAMES)
                anim[key] = {"kind": "bars", "src": src, "frames": n}
            elif graphic:
                anim[key] = {"kind": "slide", "src": pth}
            else:
                crop = mo.crop_card(pth)
                if crop:
                    anim[key] = {"kind": "pop", "src": crop[0], "cx": crop[1], "cy": crop[2]}
    # 이름표(말한 사람·출처·임장왕 체크). 잘라 낸 그림과 그 중심을 같이 들고 간다.
    tags: list[tuple[Path, float, float, int, int]] = []
    if motion and NAME_TAGS:
        for pth, s, e in _plan_tag_overlays(
                caption_script, dur, cues=cues, blocked=blocked,
                avoid=[(a, b) for p, a, b in stats if str(p) in pair_of],
                clear_until=HOOK_MAX_SEC if first_clear else 0.0):
            crop = mo.crop_card(pth)
            if crop:
                tags.append((crop[0], s, e, crop[1], crop[2]))
    note(f"움직임 묶음: {'켬' if motion else '끔'}"
         + (f" (기사 전환 {sum(1 for x in trans if x)}곳, 카드 움직임 {len(anim)}개, "
            f"이름표 {len(tags)}개)" if motion else ""))

    # 입력 구성: 각 세그먼트 이미지 (+상단 배너 +스탯카드) + 오디오
    inputs: list[str] = []
    # 기사 화면에 '한 줄씩 나타나는 그림'이 딸려 있으면 그것을 쓴다(움직임 묶음).
    art_frames = 0
    if motion and article_img:
        from src.collector.article_capture import reveal_count, reveal_pattern
        art_frames = reveal_count(Path(article_img))
    for (img, _d), d in zip(segs, seg_len):
        if art_frames >= 2 and str(img) == str(article_img):
            inputs += ["-framerate", str(FPS), "-start_number", "0",
                       "-i", str(reveal_pattern(Path(article_img)))]
        elif _is_video(img):
            # 클립이 컷보다 짧으면 이어 붙여 채운다. -t 로 잘라 길이를 맞춘다.
            inputs += ["-stream_loop", "-1", "-t", f"{d:.3f}", "-i", str(img)]
        else:
            # -framerate FPS 로 입력 프레임수를 dur*FPS 로 고정 (zoompan d=1 과 정합)
            inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{d:.3f}",
                       "-i", str(img)]
    banner_idx = None
    if banner and Path(banner).exists():
        inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", str(banner)]
        banner_idx = len(segs)
    # 강조어를 칠하지 않은 배너. 첫 HOOK_HL_AT초만 쓴다.
    plain_idx = None
    if (motion and banner_idx is not None and title_dur == 0
            and banner_plain and Path(banner_plain).exists()):
        inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{mo.HOOK_HL_AT + 0.2:.3f}",
                   "-i", str(banner_plain)]
        plain_idx = banner_idx + 1
    stat_start_idx = (len(segs) + (1 if banner_idx is not None else 0)
                      + (1 if plain_idx is not None else 0))
    for path, s, e in stats:
        a = anim.get(str(path))
        if not a:
            inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", str(path)]
        elif a["kind"] == "bars":
            # 막대가 자라는 그림 여러 장. 마지막 장은 필터에서 붙든다.
            inputs += ["-framerate", str(FPS), "-start_number", "0", "-i", str(a["src"])]
        else:
            # 카드가 떠 있는 동안만 읽는다(움직임이 없을 때는 영상 길이 내내 읽는다).
            inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{e - s:.3f}",
                       "-i", str(a["src"])]
    tag_start_idx = stat_start_idx + len(stats)
    for path, s, e, _cx, _cy in tags:
        inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{e - s:.3f}", "-i", str(path)]
    inputs += ["-i", str(tight or audio_path)]
    audio_idx = tag_start_idx + len(tags)
    # 배경음(BGM): 나레이션 아래 저음량. 랜덤 트랙, 루프.
    bgm_idx = None
    bgm_on = arm("bgm") == "on"             # 실험: 배경음
    bgms = list(BGM_DIR.glob("*.mp3")) if BGM_VOLUME > 0 and bgm_on else []
    if bgms:
        inputs += ["-stream_loop", "-1", "-i", str(random.choice(bgms))]
        bgm_idx = audio_idx + 1

    # 기사 세그먼트는 높이에 따라 스크롤(긴 캡처) 또는 정적 맞춤(짧은 카드)
    art_p = str(article_img) if article_img else None
    art_h = 0
    if art_p:
        try:
            from PIL import Image as _Img
            with _Img.open(art_p) as _im:
                art_h = int(_im.height * W / _im.width)  # 폭 1080 기준 높이
        except Exception:
            art_h = 0
    # 강조 문장 위치(기사 캡처가 남긴 것). 화면 위에서 35% 지점에 오게 멈춘다.
    art_focus = None
    if art_p:
        try:
            fy = int(json.loads(Path(art_p).with_suffix(".focus.json").read_text())["y"])
            art_focus = max(0, fy - int(H * 0.35))
        except Exception:
            art_focus = None
        if art_focus is None and art_h >= H:
            art_focus = 900      # 강조 위치를 모르면 헤드라인 아래 첫 문단까지만
    parts = []
    for i, (img, d) in enumerate(segs):
        is_art = str(img) == art_p
        # 마지막 컷이 첫 컷과 같은 사진이면 줌아웃으로 끝내 첫 화면과 이어 붙인다.
        loop_end = (i == len(segs) - 1 and i > 0 and str(img) == str(segs[0][0]))
        kind = (mo.cut_kind(i, loop_end)
                if motion and not is_art and not _is_video(img) else None)
        parts.append(_seg_filter(
            i, seg_len[i], zoom_in=(i % 2 == 0) and not loop_end,
            scroll=(is_art and art_h >= H),
            fit=(is_art and art_h < H),
            # punch는 타이틀카드 전용 줌이다. 카드를 영상에서 뺀 뒤로는
            # 0번 세그먼트가 카드가 아니므로 경로가 같을 때만 건다.
            punch=(i == 0 and str(img) == str(title_card)),
            is_video=_is_video(img),
            scroll_to=(art_focus if is_art else None),
            kind=kind,
            hold=(seg_len[i] if is_art and art_frames >= 2 else 0.0),
            # 첫 컷은 튕기지 않는다(끝 컷과 이어지는 자리다). 밀려 들어온 컷도 뺀다.
            cut_punch=(i > 0 and not trans[i - 1]),
            exact=loop_end,
        ))
    if any(trans):
        graph = ";".join(parts) + ";" + mo.join_graph(seg_len, trans)
    else:
        concat_ins = "".join(f"[v{i}]" for i in range(len(segs)))
        graph = ";".join(parts) + f";{concat_ins}concat=n={len(segs)}:v=1:a=0[vc]"
    cur = "vc"
    for i, (path, s, e) in enumerate(stats):
        idx = stat_start_idx + i
        a = anim.get(str(path))
        if not a:
            graph += (
                f";[{idx}:v]scale={W}:{H}[sc{i}]"
                f";[{cur}][sc{i}]overlay=0:0:enable='between(t,{s:.2f},{e:.2f})'[vs{i}]"
            )
        elif a["kind"] == "pop":
            graph += (f";{mo.pop_filter(idx, f'sc{i}', s, e - s)}"
                      f";[{cur}][sc{i}]{mo.pop_overlay(a['cx'], a['cy'])}[vs{i}]")
        else:
            # 전체 화면 카드(정보 화면)는 옆에서 밀려 들어온다. 사진 위 비교 카드는
            # 제자리에서 막대만 자란다.
            ov = mo.slide_overlay(s) if graphic else "overlay=0:0:eof_action=pass"
            graph += (f";{mo.hold_filter(idx, f'sc{i}', s, e - s, frames=a.get('frames', 0))}"
                      f";[{cur}][sc{i}]{ov}[vs{i}]")
        cur = f"vs{i}"
    for i, (_path, s, e, cx, cy) in enumerate(tags):
        graph += (f";{mo.hold_filter(tag_start_idx + i, f'tg{i}', s, e - s)}"
                  f";[{cur}][tg{i}]{mo.tag_overlay(cx, cy, s)}[vt{i}]")
        cur = f"vt{i}"
    # 배너는 카드 위에 얹는다. 정보 화면(graphic 팔)은 화면 전체를 덮어서,
    # 배너를 먼저 깔면 그 구간 동안 제목이 사라진다.
    if banner_idx is not None and plain_idx is not None:
        # 제목은 첫 프레임부터 떠 있고, 강조어만 HOOK_HL_AT초에 노랗게 켜진다.
        graph += (
            f";[{plain_idx}:v]scale={W}:{H}[bp]"
            f";[{cur}][bp]overlay=0:0:enable='lt(t,{mo.HOOK_HL_AT})':eof_action=pass[vp]"
            f";[{banner_idx}:v]scale={W}:{H}[bn]"
            f";[vp][bn]overlay=0:0:enable='gte(t,{mo.HOOK_HL_AT})'[vb]"
        )
        cur = "vb"
    elif banner_idx is not None:
        graph += (
            f";[{banner_idx}:v]scale={W}:{H}[bn]"
            f";[{cur}][bn]overlay=0:0:enable='gte(t,{title_dur:.2f})'[vb]"
        )
        cur = "vb"
    graph += f";[{cur}]{_sub_filter(ass, asset_dir)}[vout]"

    # 오디오: 나레이션 + (BGM 저음량, 끝 페이드아웃) 믹스 → 음량 정규화
    #
    # 유튜브 기준 음량은 약 -14 LUFS다. 큰 소리는 줄여 주지만 작은 소리를
    # 키워 주지는 않는다. 정규화 전 09-25분은 -19.8 LUFS로, 다른 쇼츠를
    # 보다 넘어오면 6dB쯤 작게 들렸다. 나레이션(TTS 24kHz 모노)도 48kHz
    # 스테레오로 올려 BGM이 모노로 뭉개지지 않게 한다.
    fmt = "aformat=sample_rates=48000:channel_layouts=stereo"
    # 공백을 줄인 소리(tight)는 앞 무음까지 이미 잘려 있다.
    nar_fmt = (f"atrim=start={lead:.3f},asetpts=PTS-STARTPTS,{fmt}"
               if lead and tight is None else fmt)
    norm = "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000"
    if bgm_idx is not None:
        graph += (
            f";[{audio_idx}:a]{nar_fmt}[nar]"
            # 끝 페이드는 짧게 둔다. 다시 재생될 때 음악이 뚝 끊겼다 살아나지 않게.
            f";[{bgm_idx}:a]{fmt},volume={BGM_VOLUME},afade=t=out:st={max(0.0, dur - 0.8):.2f}:d=0.8[bgm]"
            f";[nar][bgm]amix=inputs=2:duration=first:normalize=0,{norm}[aout]"
        )
    else:
        graph += f";[{audio_idx}:a]{nar_fmt},{norm}[aout]"
    amap = "[aout]"

    cmd = [
        _ffmpeg(), "-y", *inputs,
        "-filter_complex", graph,
        "-map", "[vout]", "-map", amap,
        # crf 23은 1.3Mbps가 나왔다. 유튜브가 한 번 더 압축하므로 원본이
        # 깨끗해야 사진 결이 남는다(권장 업로드 비트레이트 1080p30 8Mbps).
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-profile:v", "high",
        "-pix_fmt", "yuv420p", "-r", str(FPS),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart", "-shortest", str(out_path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        log.error(f"합성 실패: {(r.stderr or '')[-800:]}")
        raise subprocess.CalledProcessError(r.returncode, "compose")

    log.info(f"  완성 → {out_path.name} ({out_path.stat().st_size // 1024}KB)")
    return out_path
