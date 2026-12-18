#!/usr/bin/env python3
"""오늘의 행정 브리핑 — 학교 행정실·교육지원청 근무자가 꼭 알아야 할 그날의 주요 사항.

규칙으로 행정 관련 후보 기사를 먼저 고르고, Gemini(무료 사용분)가 그 안에서만
골라 몇 줄로 씁니다. 키가 없거나 호출이 실패하면 AI 없이 후보 상위 기사로 대신합니다.
어떤 경우에도 발행을 멈추지 않습니다.

    python briefing.py --date 2026-12-18        저장된 그날 지면에 브리핑을 붙여 다시 저장
    python briefing.py --from 2026-12-01        그날부터 오늘까지 (무료 한도 때문에 사이사이 쉼)
    python briefing.py --date 2026-12-18 --dry  저장하지 않고 결과만 출력

환경변수 GEMINI_API_KEY 가 있어야 AI 브리핑이 만들어집니다 (깃헙 비밀값).
"""
from __future__ import annotations

import argparse, json, os, re, sys, time
from datetime import datetime, timedelta
from pathlib import Path

import requests, yaml

ROOT = Path(__file__).parent
DATA = ROOT / 'docs' / 'data'
DAILY_LIMIT = False   # 쓸 수 있는 모델이 모두 하루 무료 한도에 걸리면 True (지난 지면 채우기를 멈춤)
EXHAUSTED: set[str] = set()   # 오늘 한도를 다 쓴 모델 (한도는 모델마다 따로)
API = 'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'

# 후보를 찾는 섹션과 순서 (앞쪽일수록 우선)
SOURCE_SECTIONS = ['교육행정', '경기교육 인사', '경기도교육청', '교육지원청 및 학교', '경기교육 AX·AI', '교육계']
# 키워드 없이도 후보로 넣는 개수 (None = 전부). 나머지 섹션은 행정어가 있어야 후보
ALWAYS = {'교육행정': None, '경기교육 인사': None, '경기도교육청': 4}


def tidy(title: str, press: str) -> str:
    t = title or ''
    for _ in range(2):
        m = re.search(r'\s+-\s+([^-]{1,25})$', t)
        if not m:
            break
        tail = m.group(1)
        if press and (press in tail or tail in press) or '|' in tail or len(tail) <= 12:
            t = t[:m.start()]
    return t.strip()


def conf() -> dict:
    return yaml.safe_load((ROOT / 'sources.yml').read_text(encoding='utf-8'))


def candidates(issue: dict, c: dict) -> list[dict]:
    rules = c['분류']
    pats = rules.get('교육행정어', []) + rules.get('인사표현', []) + c.get('브리핑', {}).get('추가_행정어', [])
    admin = re.compile('|'.join(f'(?:{p})' for p in pats)) if pats else None
    limit = c.get('브리핑', {}).get('후보_최대', 14)
    by_name = {s['name']: s for s in issue['sections']}
    out, seen = [], set()
    for name in SOURCE_SECTIONS:
        items = by_name.get(name, {}).get('items', [])
        free = ALWAYS.get(name, 0)
        free = len(items) if free is None else free
        for k, it in enumerate(items):
            t = tidy(it['title'], it.get('press', ''))
            if t in seen:
                continue
            if k < free or (admin and admin.search(t)):
                seen.add(t)
                out.append({'section': name, 'title': t, 'press': it.get('press', ''),
                            'url': it.get('url', ''), 'n_press': 1 + len(it.get('related') or [])})
    # 여러 언론이 함께 다룬 기사를 조금 앞으로 (섹션 순서는 유지하면서)
    rank = {n: i for i, n in enumerate(SOURCE_SECTIONS)}
    out.sort(key=lambda x: (rank[x['section']] - min(x['n_press'], 4) * 0.4))
    return out[:limit]


PROMPT = """너는 경기도교육청 소속 학교 행정실과 교육지원청에서 일하는 지방공무원(교육행정직)을 위한 아침 뉴스 브리핑 담당자다.
아래는 오늘 수집된 경기교육 기사 후보다. 이 목록 안에서만 판단해 브리핑을 써라.

[기준]
- 행정실·교육지원청 실무에 영향이 있는 것을 우선한다: 예산·학교회계·계약, 인사·정원·조직 개편, 업무 경감·행정 절차 변화, 감사·청렴, 학교시설·공유재산, 교육공무직·노무, 새 정책의 시행 일정.
- 단순 행사·수상·홍보성 기사는 실무 영향이 분명할 때만 넣는다.
- 2~4개를 고른다. 해당하는 기사가 없으면 points를 빈 배열로 둔다.

[쓰기 규칙]
- 제목에 있는 사실만 쓴다. 제목에 없는 숫자·날짜·기관명·원인·결과를 지어내지 않는다.
- text: 한 문장, 60자 이내, '~함/~됨' 같은 개조식 말투.
- 의원·단체·노조·교육감 등의 주장, 요구, 비판, 전망은 사실처럼 쓰지 않는다. 누가 한 말인지 주어로 밝히고 '~촉구함/~요구함/~주장함/~지적함'으로 끝낸다.
  나쁜 예: "사서직 전문인력 확보에 만전을 기해야 함" / 좋은 예: "심상록 의원, 사서직 공무원 전문인력 확보를 촉구함"
- 제목에 누가 한 말인지 없으면 "~라는 지적이 나옴"처럼 쓰고, 주체를 지어내지 않는다.
- 추진·검토·예정 단계인 일을 이미 확정되거나 시행된 것처럼 쓰지 않는다.
- why: 실무자가 왜 챙겨야 하는지 20자 이내 (예: "조직 개편 일정 확인", "인사 일정 참고"). 확신이 없으면 "동향 참고".
- ids: 근거가 된 기사 번호(여러 개 가능).
- summary: 오늘 행정 쪽 흐름을 40자 이내 한 줄로. 고른 기사가 없으면 빈 문자열.

[후보 기사]
{items}

JSON으로만 답하라: {{"summary": "...", "points": [{{"ids": [번호], "text": "...", "why": "..."}}]}}"""


def ask_gemini(cands: list[dict], model: str, key: str) -> dict:
    lines = []
    for i, x in enumerate(cands, 1):
        more = f" 외 {x['n_press'] - 1}곳" if x['n_press'] > 1 else ''
        lines.append(f"{i}. [{x['section']}] {x['title']} ({x['press']}{more})")
    items = '\n'.join(lines)
    body = {'contents': [{'parts': [{'text': PROMPT.format(items=items)}]}],
            'generationConfig': {'temperature': 0.2, 'responseMimeType': 'application/json'}}
    for attempt in range(4):
        r = requests.post(API.format(model=model), json=body, timeout=180,
                          headers={'x-goog-api-key': key, 'Content-Type': 'application/json'})
        if r.status_code in (429, 500, 503) and attempt < 3:
            if r.status_code == 429 and 'PerDay' in r.text:          # 하루 한도를 다 씀 → 다음 모델로
                EXHAUSTED.add(model)
                break
            wait = 65 if r.status_code == 429 else 20               # 분당 한도 → 1분 쉬고 다시
            print(f'  {model} {r.status_code}, {wait}초 쉬고 다시 시도', file=sys.stderr)
            time.sleep(wait)
            continue
        break
    if r.status_code != 200:
        raise RuntimeError(f'{model} {r.status_code} {r.text[:200]}')
    text = r.json()['candidates'][0]['content']['parts'][0]['text']
    return json.loads(text)


def flash_models(key: str) -> list[str]:
    """지금 이 키로 쓸 수 있는 flash 계열 모델 이름 (모델 이름이 바뀌어도 따라가도록)."""
    try:
        r = requests.get('https://generativelanguage.googleapis.com/v1beta/models', timeout=30,
                         headers={'x-goog-api-key': key}, params={'pageSize': 200})
        names = [m['name'].split('/', 1)[1] for m in r.json().get('models', [])
                 if 'generateContent' in m.get('supportedGenerationMethods', [])]
    except Exception:
        return []
    flash = [n for n in names if 'flash' in n and not any(x in n for x in ('image', 'tts', 'audio', 'live', 'exp'))]
    # 미리보기가 아닌 것, 이름에 latest 가 든 것을 앞으로
    flash.sort(key=lambda n: ('preview' in n, 'latest' not in n, 'lite' in n, n))
    return flash


def clean_ai(raw: dict, cands: list[dict]) -> dict | None:
    pts = []
    for p in (raw.get('points') or [])[:4]:
        ids = [i for i in (p.get('ids') or []) if isinstance(i, int) and 1 <= i <= len(cands)]
        text = str(p.get('text') or '').strip()
        if not ids or not text:
            continue
        pts.append({'text': text[:80], 'why': str(p.get('why') or '').strip()[:24],
                    'refs': [{k: cands[i - 1][k] for k in ('title', 'press', 'url')} for i in dict.fromkeys(ids)]})
    summary = str(raw.get('summary') or '').strip()[:50]
    return {'summary': summary, 'points': pts}


def by_rule(cands: list[dict]) -> dict:
    top = cands[:3]
    return {'summary': '',
            'points': [{'text': x['title'], 'why': x['section'],
                        'refs': [{k: x[k] for k in ('title', 'press', 'url')}]} for x in top]}


def make(issue: dict, c: dict | None = None, verbose=True) -> dict | None:
    c = c or conf()
    bc = c.get('브리핑', {})
    if bc.get('사용') is False:
        return None
    cands = candidates(issue, c)
    if not cands:
        return None
    key = os.environ.get('GEMINI_API_KEY', '').strip()
    models = bc.get('모델', ['gemini-flash-latest', 'gemini-flash-lite-latest'])
    if key:
        tried, discovered = [], False
        queue = list(models)
        while queue or not discovered:
            if not queue:                                  # 정해 둔 모델이 다 안 되면 쓸 수 있는 모델을 찾아 이어서
                discovered = True
                found = [m for m in flash_models(key) if m not in tried and m not in EXHAUSTED][:3]
                print(f'  쓸 수 있는 flash 모델: {found}', file=sys.stderr)
                queue += found
                continue
            model = queue.pop(0)
            if model in tried or model in EXHAUSTED:
                continue
            tried.append(model)
            try:
                out = clean_ai(ask_gemini(cands, model, key), cands)
                if out is not None:
                    out.update({'by': 'ai', 'model': model})
                    if verbose:
                        print(f'· 브리핑: AI({model}) {len(out["points"])}줄')
                    return out
            except Exception as e:                       # 다음 모델 → 그래도 안 되면 규칙
                print(f'! 브리핑 AI 실패: {str(e)[:160]}', file=sys.stderr)
        global DAILY_LIMIT
        DAILY_LIMIT = bool(EXHAUSTED)      # 남은 모델도 다 안 됐고, 그중 한도에 걸린 것이 있음
    out = by_rule(cands)
    out.update({'by': 'rule'})
    if verbose:
        print(f'· 브리핑: 규칙 {len(out["points"])}줄' + ('' if key else ' (GEMINI_API_KEY 없음)'))
    return out


def attach(path: Path, c: dict, dry=False, keep_ai=False) -> bool:
    """keep_ai: 이미 AI 브리핑이 있으면 건너뛰고, 새로 만든 게 AI가 아니면 기존 것을 지키지 않음(없을 때만 규칙으로).
    돌려주는 값: AI 호출을 실제로 했는지."""
    issue = json.loads(path.read_text(encoding='utf-8'))
    old = issue.get('briefing') or {}
    if keep_ai and old.get('by') == 'ai':
        print('· 이미 AI 브리핑 있음, 건너뜀')
        return False
    b = make(issue, c)
    if dry:
        print(json.dumps(b, ensure_ascii=False, indent=1))
        return
    if b is None:
        issue.pop('briefing', None)
    else:
        issue['briefing'] = b
    path.write_text(json.dumps(issue, ensure_ascii=False, indent=1), encoding='utf-8')
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date')
    ap.add_argument('--from', dest='frm')
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--pause', type=float, default=15.0, help='여러 날을 돌 때 사이 쉬는 초 (무료 한도)')
    ap.add_argument('--force', action='store_true', help='이미 AI 브리핑이 있는 날도 다시 만들기')
    a = ap.parse_args()
    c = conf()
    if a.frm:
        days = sorted((p for p in DATA.glob('20*.json') if p.stem >= a.frm), reverse=True)   # 최신 날짜부터
        for i, p in enumerate(days):
            print(p.stem, end=' ')
            called = attach(p, c, a.dry, keep_ai=not a.force)
            if DAILY_LIMIT:
                print('! 오늘 무료 한도를 다 썼습니다. 내일 같은 명령으로 이어서 채우면 됩니다.')
                break
            if called and i < len(days) - 1:
                time.sleep(a.pause)
        left = [p.stem for p in days if (json.loads(p.read_text(encoding='utf-8')).get('briefing') or {}).get('by') != 'ai']
        print(f'· AI 브리핑이 없는 날: {len(left)}일 {left[:10]}')
    else:
        day = a.date or datetime.now().strftime('%Y-%m-%d')
        attach(DATA / f'{day}.json', c, a.dry)


if __name__ == '__main__':
    main()
