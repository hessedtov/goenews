"""그날 지면으로 두 진행자가 주고받는 짧은 오디오 뉴스(mp3)를 만든다.

1) 제미나이 글 모델이 그날 기사 제목·AI 브리핑으로 3~4분짜리 대화 대본을 쓴다.
2) 제미나이 음성 합성(TTS)이 두 목소리로 읽는다.
3) ffmpeg로 mp3를 만든다.

  python audio.py --date 2026-12-22 --out out/
환경변수 GEMINI_API_KEY 가 있어야 합니다 (깃헙 비밀값).
"""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import requests

BASE = 'https://generativelanguage.googleapis.com/v1beta'
TEXT_MODELS = ['gemini-flash-latest', 'gemini-flash-lite-latest']
HOSTS = {'지은': ('Host1', 'Kore'), '민호': ('Host2', 'Puck')}   # 대본 이름 → (TTS 화자 표시, 목소리)
SKIP = {'주요언론 헤드라인'}
PER_SECTION = 8

PROMPT = """너는 경기도교육청 소속 학교 행정실·교육지원청 지방공무원(교육행정직)을 위한 아침 오디오 뉴스 대본 작가다.
아래 오늘({day}) 지면의 AI 브리핑과 기사 제목 목록만 보고, 두 진행자 '지은'과 '민호'가 주고받는 대화 대본을 써라.

[분량과 흐름]
- 소리 내어 읽으면 3~4분 (전체 1,100~1,400자 안팎), 대사 20~28줄.
- 시작: 지은이 "{spoken} 경기교육 주요 뉴스입니다"로 짧게 연다.
- 본문: AI 브리핑의 핵심 사항을 먼저 짚고, 이어서 분야별로 눈에 띄는 기사 3~5건을 더 소개한다.
- 끝: 자세한 기사는 뉴스 페이지에서 확인하라는 말로 짧게 맺는다.

[지켜야 할 것]
- 목록에 있는 내용만 말한다. 제목에 없는 숫자·날짜·이름·평가를 지어내지 않는다. 모르는 내용은 추측하지 말고 "자세한 내용은 기사에서 확인해 보세요" 정도로 넘긴다.
- 언론사 이름은 꼭 필요할 때만 말한다.
- 정치적 평가나 의견을 보태지 않는다. 사설·칼럼은 "~라는 사설이 실렸습니다"처럼 소개만 한다.
- 귀로 듣기 좋게: 짧은 문장, 존댓말, 자연스러운 맞장구는 가끔만. 괄호·기호·영문 약어 남발 금지 (AI는 '에이아이'로 읽혀도 괜찮다).
- 숫자는 읽기 쉽게 한글 단위로 쓴다 (예: 1,633명 → 천육백삼십삼 명).

[출력 형식] 다른 말 없이 대사만, 한 줄에 한 대사:
지은: ...
민호: ...

[AI 브리핑]
{briefing}

[분야별 기사 제목]
{items}
"""

WEEK = '월화수목금토일'


def spoken_day(day: str) -> str:
    import datetime as dt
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


def post(url: str, body: dict, key: str, tries=4) -> dict:
    for attempt in range(tries):
        r = requests.post(url, json=body, timeout=300,
                          headers={'x-goog-api-key': key, 'Content-Type': 'application/json'})
        if r.status_code in (429, 500, 503) and attempt < tries - 1:
            if r.status_code == 429 and 'PerDay' in r.text:
                break
            wait = 65 if r.status_code == 429 else 20
            print(f'  {r.status_code}, {wait}초 쉬고 다시 시도', file=sys.stderr)
            time.sleep(wait)
            continue
        break
    if r.status_code != 200:
        raise RuntimeError(f'{r.status_code} {r.text[:300]}')
    return r.json()


def write_script(issue: dict, key: str) -> str:
    briefing, items = gather(issue)
    day = issue['issue']
    prompt = PROMPT.format(day=day, spoken=spoken_day(day), briefing=briefing, items=items)
    body = {'contents': [{'parts': [{'text': prompt}]}],
            'generationConfig': {'temperature': 0.5}}
    err = None
    for m in TEXT_MODELS:
        try:
            j = post(f'{BASE}/models/{m}:generateContent', body, key)
            text = j['candidates'][0]['content']['parts'][0]['text']
            lines = [ln.strip() for ln in text.splitlines()
                     if re.match(r'^(지은|민호)\s*:', ln.strip())]
            if len(lines) >= 8:
                print(f'· 대본: {m} {len(lines)}줄 {sum(len(x) for x in lines)}자')
                return '\n'.join(re.sub(r'^(지은|민호)\s*:\s*', r'\1: ', x) for x in lines)
            err = f'{m} 대본 형식이 이상함'
        except Exception as e:                       # 다음 모델로
            err = f'{m} {e}'
        print('  ' + err, file=sys.stderr)
    raise RuntimeError(err)


def tts_models(key: str) -> list[str]:
    r = requests.get(f'{BASE}/models', timeout=30, headers={'x-goog-api-key': key},
                     params={'pageSize': 1000})
    r.raise_for_status()
    names = [m['name'].split('/', 1)[1] for m in r.json().get('models', [])
             if 'tts' in m['name'] and 'generateContent' in m.get('supportedGenerationMethods', [])]
    def rank(n):                                  # 새 버전 flash 먼저, lite·pro는 뒤로
        v = re.search(r'(\d+)\.(\d+)', n)
        ver = (int(v[1]), int(v[2])) if v else (0, 0)
        return ('pro' in n, 'lite' in n, 'preview' in n, (-ver[0], -ver[1]))
    return sorted(names, key=rank)


def speak(lines: list[str], model: str, key: str) -> bytes:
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
    print(f'  음성 조각: {part.get("mimeType")}')
    return base64.b64decode(part['data'])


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', required=True)
    ap.add_argument('--out', default='out')
    a = ap.parse_args()
    key = os.environ.get('GEMINI_API_KEY', '').strip()
    if not key:
        sys.exit('GEMINI_API_KEY 없음')
    issue = json.loads(Path(f'docs/data/{a.date}.json').read_text(encoding='utf-8'))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    script = write_script(issue, key)
    (out / f'{a.date}.txt').write_text(script + '\n', encoding='utf-8')
    print(script)

    models = tts_models(key)
    print('· 음성 모델 후보:', models)
    pcm = b''
    for part in chunks(script.splitlines()):
        err = None
        for m in models:
            try:
                pcm += speak(part, m, key)
                print(f'· 음성: {m} {len(part)}줄')
                err = None
                break
            except Exception as e:
                err = f'{m} {e}'
                print('  ' + err, file=sys.stderr)
        if err:
            raise RuntimeError(err)
    raw = out / f'{a.date}.pcm'
    raw.write_bytes(pcm)
    mp3 = out / f'{a.date}.mp3'
    import shutil, wave
    if not shutil.which('ffmpeg'):                # 변환기가 없으면 wav로 남긴다
        with wave.open(str(out / f'{a.date}.wav'), 'wb') as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(pcm)
        raw.unlink()
        print('· ffmpeg 없음: wav로 저장')
        return
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 's16le', '-ar', '24000', '-ac', '1',
                    '-i', str(raw), '-b:a', '64k', str(mp3)], check=True)
    raw.unlink()
    print(f'· 완료: {mp3} {mp3.stat().st_size // 1024}KB, 약 {len(pcm) / 48000 / 60:.1f}분')


if __name__ == '__main__':
    main()
