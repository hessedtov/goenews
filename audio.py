"""그날 지면으로 두 진행자가 주고받는 짧은 오디오 뉴스(mp3)를 만든다 (v2.3).

1) 제미나이 글 모델이 그날 AI 브리핑·기사 제목으로 2~3분짜리 대화 대본을 쓴다.
2) 기사 제목에 없는 숫자·날짜가 든 대사는 뺀다 (지어낸 사실 막기).
3) 제미나이 음성 합성(TTS)이 두 목소리로 읽고, lameenc로 mp3를 만든다.

  python audio.py --date 2026-12-22 --publish   사이트에 붙이기: docs/audio/날짜.mp3, 지면 JSON에 audio 기록,
                                                 30일 지난 오디오는 지움
  python audio.py --date 2026-12-22 --out out   시험: out/ 에 mp3와 대본만 만듦
  python audio.py --prune                         30일 지난 오디오 정리만

환경변수 GEMINI_API_KEY 가 있어야 합니다 (깃헙 비밀값). 실패해도 지면 발행에는 영향이 없게
워크플로에서 이 단계는 실패를 무시합니다.
"""
import argparse
import base64
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import requests

BASE = 'https://generativelanguage.googleapis.com/v1beta'
DATA = Path('docs/data')
AUDIO = Path('docs/audio')
KEEP_DAYS = 30                                   # 오디오 보관 기간 (지면 글은 계속 남음)
TEXT_MODELS = ['gemini-flash-latest', 'gemini-flash-lite-latest']
PREFERRED_TTS = ['gemini-3.1-flash-tts-preview']   # 두 목소리 대화가 되는 것으로 확인한 모델을 먼저 (3.8은 형식이 달라 400)
HOSTS = {'지은': ('Host1', 'Kore'), '민호': ('Host2', 'Puck')}   # 대본 이름 → (TTS 화자 표시, 목소리)
SKIP = {'주요언론 헤드라인'}
PER_SECTION = 8
KST = dt.timezone(dt.timedelta(hours=9))
WEEK = '월화수목금토일'

PROMPT = """너는 경기도교육청 소속 학교 행정실·교육지원청 지방공무원(교육행정직)을 위한 아침 오디오 뉴스 대본 작가다.
아래 오늘({day}) 지면의 AI 브리핑과 기사 제목 목록만 보고, 두 진행자 '지은'과 '민호'가 주고받는 대화 대본을 써라.

[분량과 흐름]
- 소리 내어 읽으면 2분 30초~3분 (전체 1,000~1,300자 안팎), 대사 16~24줄.
- 시작: 지은이 "{spoken} 경기교육 주요 뉴스입니다"로 짧게 연다.
- 본문: AI 브리핑의 핵심 사항을 먼저 짚고, 이어서 분야별로 눈에 띄는 기사 3~5건을 더 소개한다.
- 끝: 자세한 기사는 뉴스 페이지에서 확인하라는 말로 짧게 맺는다.

[지켜야 할 것]
- 목록에 있는 내용만 말한다. 제목에 없는 숫자·날짜(몇 월 며칠, 몇 년)·이름·평가를 지어내거나 덧붙이지 않는다.
  제목에 날짜가 없으면 날짜를 말하지 않는다. 모르는 내용은 "자세한 내용은 기사에서 확인해 보세요" 정도로 넘긴다.
- 숫자는 제목에 적힌 그대로 아라비아 숫자로 쓴다 (예: 1,633명, 3월).
- 언론사 이름은 꼭 필요할 때만 말한다.
- 정치적 평가나 의견을 보태지 않는다. 사설·칼럼은 "~라는 사설이 실렸습니다"처럼 소개만 한다.
- 귀로 듣기 좋게: 짧은 문장, 존댓말, 맞장구는 가끔만. 괄호·기호·영문 약어 남발 금지 (AI는 '에이아이'로 쓴다).

[출력 형식] 다른 말 없이 대사만, 한 줄에 한 대사:
지은: ...
민호: ...

[AI 브리핑]
{briefing}

[분야별 기사 제목]
{items}
"""


def spoken_day(day: str) -> str:
    d = dt.date.fromisoformat(day)
    return f'{d.month}월 {d.day}일 {WEEK[d.weekday()]}요일'


def gather(issue: dict) -> tuple[str, str]:
    b = issue.get('briefing') or {}
    blines = []
    if b.get('summary'):
        blines.append('요약: ' + b['summary'])
    for p in b.get('points', []):
        blines.append('- ' + p['text'])
    lines = []
    for s in issue['sections']:
        if s['name'] in SKIP or not s['items']:
            continue
        lines.append(f"[{s['name']}]")
        for x in s['items'][:PER_SECTION]:
            lines.append(f"- {x['title']} ({x.get('press', '')})")
    return '\n'.join(blines) or '(없음)', '\n'.join(lines)


def grounded(lines: list[str], source: str, day: str) -> list[str]:
    """기사 제목·브리핑에 없는 숫자(두 자리 이상)나 'N월 N일'이 든 대사는 뺀다."""
    src = source.replace(',', '')
    d = dt.date.fromisoformat(day)
    ok_dates = {f'{d.month}월 {d.day}일', f'{d.month}월{d.day}일'}
    keep = []
    for ln in lines:
        said = ln.split(':', 1)[1].replace(',', '')
        bad = [n for n in re.findall(r'\d{2,}', said) if n not in src and n not in (str(d.month), str(d.day))]
        bad += [m for m in re.findall(r'\d{1,2}월\s?\d{1,2}일', said)
                if m not in ok_dates and m.replace(' ', '') not in src.replace(' ', '')]
        if bad:
            print(f'  ! 근거 없는 숫자 {bad} → 대사 뺌: {ln}', file=sys.stderr)
            continue
        keep.append(ln)
    return keep


def post(url: str, body: dict, key: str, tries=4) -> dict:
    for attempt in range(tries):
        r = requests.post(url, json=body, timeout=300,
                          headers={'x-goog-api-key': key, 'Content-Type': 'application/json'})
        if r.status_code in (429, 500, 503) and attempt < tries - 1:
            if r.status_code == 429 and 'PerDay' in r.text:          # 하루 한도를 다 씀
                break
            wait = 65 if r.status_code == 429 else 20
            print(f'  {r.status_code}, {wait}초 쉬고 다시 시도', file=sys.stderr)
            time.sleep(wait)
            continue
        break
    if r.status_code != 200:
        raise RuntimeError(f'{r.status_code} {r.text[:300]}')
    return r.json()


def write_script(issue: dict, key: str) -> tuple[list[str], str]:
    briefing, items = gather(issue)
    day = issue['issue']
    prompt = PROMPT.format(day=day, spoken=spoken_day(day), briefing=briefing, items=items)
    body = {'contents': [{'parts': [{'text': prompt}]}], 'generationConfig': {'temperature': 0.4}}
    err = None
    for m in text_models(key):
        try:
            j = post(f'{BASE}/models/{m}:generateContent', body, key)
            text = j['candidates'][0]['content']['parts'][0]['text']
            lines = []
            for ln in text.splitlines():                       # **지은:** / - 지은 : 같은 꾸밈도 받아 줌
                mm = re.match(r'^[\s*\-#>]*(지은|민호)[\s*]*:[\s*]*(.+)$', ln.strip())
                if mm and mm[2].strip():
                    lines.append(f'{mm[1]}: {mm[2].strip()}')
            n0 = len(lines)
            lines = grounded(lines, briefing + '\n' + items, day)
            if len(lines) >= 8:
                print(f'· 대본: {m} {len(lines)}줄 {sum(len(x) for x in lines)}자 (근거 없어 뺀 줄 {n0 - len(lines)})')
                return lines, m
            err = f'{m} 대본이 너무 짧음 ({len(lines)}줄, 받은 글 앞부분: {text[:120]!r})'
        except Exception as e:                       # 다음 모델로
            err = f'{m} {e}'
        print('  ' + err, file=sys.stderr)
    raise RuntimeError(err)


def text_models(key: str) -> list[str]:
    """정해 둔 모델 뒤에, 이 키로 쓸 수 있는 다른 flash 모델을 예비로 붙인다 (붐비거나 이름이 바뀔 때)."""
    out = list(TEXT_MODELS)
    try:
        r = requests.get(f'{BASE}/models', timeout=30, headers={'x-goog-api-key': key}, params={'pageSize': 1000})
        names = [m['name'].split('/', 1)[1] for m in r.json().get('models', [])
                 if 'generateContent' in m.get('supportedGenerationMethods', [])]
        extra = [n for n in names if 'flash' in n and 'lite' not in n
                 and not re.search(r'tts|image|live|audio|embed|exp|thinking|computer|robotics', n)]
        extra.sort(key=lambda n: [-int(x) for x in re.findall(r'\d+', n)[:2]])
        out += [n for n in extra if n not in out][:3]
    except Exception as e:
        print(f'  모델 목록을 못 가져옴: {e}', file=sys.stderr)
    return out


def tts_models(key: str) -> list[str]:
    r = requests.get(f'{BASE}/models', timeout=30, headers={'x-goog-api-key': key},
                     params={'pageSize': 1000})
    r.raise_for_status()
    names = [m['name'].split('/', 1)[1] for m in r.json().get('models', [])
             if 'tts' in m['name'] and 'generateContent' in m.get('supportedGenerationMethods', [])]

    def rank(n):                                  # 새 버전 flash 먼저, lite·pro는 뒤로
        v = re.search(r'(\d+)\.(\d+)', n)
        ver = (int(v[1]), int(v[2])) if v else (0, 0)
        return ('pro' in n, 'lite' in n, (-ver[0], -ver[1]))
    names = sorted(names, key=rank)
    return [n for n in PREFERRED_TTS if n in names] + [n for n in names if n not in PREFERRED_TTS]


def speak(lines: list[str], model: str, key: str) -> tuple[bytes, int]:
    convo = []
    for ln in lines:
        who, said = ln.split(':', 1)
        convo.append(f'{HOSTS[who.strip()][0]}: {said.strip()}')
    text = ('다음은 한국어 아침 뉴스 대화입니다. 차분하고 또렷한 아나운서 말투로, 밝고 친근하게 읽어 주세요.\n'
            + '\n'.join(convo))
    body = {'contents': [{'parts': [{'text': text}]}],
            'generationConfig': {
                'responseModalities': ['AUDIO'],
                'speechConfig': {'multiSpeakerVoiceConfig': {'speakerVoiceConfigs': [
                    {'speaker': tag, 'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': voice}}}
                    for tag, voice in HOSTS.values()]}}}}
    j = post(f'{BASE}/models/{model}:generateContent', body, key)
    part = j['candidates'][0]['content']['parts'][0]['inlineData']
    rate = re.search(r'rate=(\d+)', part.get('mimeType', ''))
    return base64.b64decode(part['data']), int(rate[1]) if rate else 24000


def chunks(lines: list[str], limit=700) -> list[list[str]]:
    out, cur, n = [], [], 0
    for ln in lines:
        if cur and n + len(ln) > limit:
            out.append(cur)
            cur, n = [], 0
        cur.append(ln)
        n += len(ln)
    if cur:
        out.append(cur)
    return out


def synth(lines: list[str], key: str) -> tuple[bytes, int, str]:
    models = tts_models(key)
    print('· 음성 모델 후보:', models)
    pcm, rate, used = b'', 24000, None
    for part in chunks(lines):
        order = ([used] if used else []) + [m for m in models if m != used]
        err = None
        for m in order:
            try:
                data, rate = speak(part, m, key)
                pcm += data
                used = m
                print(f'· 음성: {m} {len(part)}줄')
                err = None
                break
            except Exception as e:
                err = f'{m} {e}'
                print('  ' + err[:300], file=sys.stderr)
        if err:
            raise RuntimeError(err)
    return pcm, rate, used


def to_mp3(pcm: bytes, rate: int, mp3: Path):
    """PCM → mp3. lameenc(작은 파이썬 패키지)로 바로 만든다. ffmpeg 설치(10분 걸림)가 필요 없다."""
    mp3.parent.mkdir(parents=True, exist_ok=True)
    try:
        import lameenc
    except ImportError:
        if not shutil.which('ffmpeg'):
            raise RuntimeError('mp3 변환기 없음 (pip install lameenc)')
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 's16le', '-ar', str(rate), '-ac', '1',
                        '-i', 'pipe:0', '-b:a', '48k', str(mp3)], input=pcm, check=True)
        return
    enc = lameenc.Encoder()
    enc.set_bit_rate(48)
    enc.set_in_sample_rate(rate)
    enc.set_channels(1)
    enc.set_quality(2)                            # 2 = 좋은 음질 (0 최고 ~ 7 빠름)
    mp3.write_bytes(enc.encode(pcm) + enc.flush())


def prune(today: dt.date):
    """KEEP_DAYS 지난 오디오 파일을 지우고, 그 날 지면 JSON의 audio 기록도 뺀다."""
    cut = today - dt.timedelta(days=KEEP_DAYS)
    gone = []
    for f in sorted(AUDIO.glob('20*.mp3')):
        try:
            d = dt.date.fromisoformat(f.stem)
        except ValueError:
            continue
        if d < cut:
            f.unlink()
            gone.append(f.stem)
    for p in DATA.glob('20*.json'):
        try:
            d = dt.date.fromisoformat(p.stem)
        except ValueError:
            continue
        issue = json.loads(p.read_text(encoding='utf-8'))
        if 'audio' in issue and not (AUDIO / f'{p.stem}.mp3').exists():
            del issue['audio']
            p.write_text(json.dumps(issue, ensure_ascii=False, indent=1), encoding='utf-8')
            if p.stem not in gone:
                gone.append(p.stem)
    print(f'· 오디오 정리: {KEEP_DAYS}일 지난 {len(gone)}개 지움' + (f' {gone}' if gone else ''))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', help='YYYY-MM-DD (비우면 오늘)')
    ap.add_argument('--out', default='out', help='시험용 출력 폴더')
    ap.add_argument('--publish', action='store_true', help='docs/audio에 붙이고 지면 JSON에 기록')
    ap.add_argument('--prune', action='store_true', help='오래된 오디오 정리만')
    a = ap.parse_args()
    today = dt.datetime.now(KST).date()
    if a.prune:
        prune(today)
        return
    day = a.date or today.isoformat()
    path = DATA / f'{day}.json'
    issue = json.loads(path.read_text(encoding='utf-8'))
    key = os.environ.get('GEMINI_API_KEY', '').strip()
    if not key:
        sys.exit('GEMINI_API_KEY 없음: 오디오를 건너뜁니다')

    lines, text_model = write_script(issue, key)
    print('\n'.join(lines))
    pcm, rate, tts_model = synth(lines, key)
    sec = round(len(pcm) / 2 / rate)

    if not a.publish:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / f'{day}.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        to_mp3(pcm, rate, out / f'{day}.mp3')
        print(f'· 시험 완료: {out / (day + ".mp3")} 약 {sec // 60}분 {sec % 60}초')
        return

    mp3 = AUDIO / f'{day}.mp3'
    to_mp3(pcm, rate, mp3)
    issue = json.loads(path.read_text(encoding='utf-8'))     # 그새 바뀌었을 수 있어 다시 읽음
    # ?v= : 같은 날 다시 만들면 브라우저가 새 파일을 받게
    issue['audio'] = {'file': f'audio/{day}.mp3?v={int(time.time())}', 'sec': sec, 'script': lines,
                      'model': {'script': text_model, 'voice': tts_model}}
    path.write_text(json.dumps(issue, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'· 오디오 붙임: {mp3} {mp3.stat().st_size // 1024}KB, 약 {sec // 60}분 {sec % 60}초')
    prune(today)


if __name__ == '__main__':
    main()
