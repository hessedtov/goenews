"""발행이 끝나면 구독자에게 웹 푸시 알림을 보낸다 (OneSignal 무료 요금제).

    python notify.py                오늘 지면 알림
    python notify.py --date 2026-12-22
    python notify.py --dry          보내지 않고 내용만 출력

필요한 값: 환경변수 ONESIGNAL_REST_API_KEY (깃헙 비밀값), sources.yml 의 알림.앱_ID
같은 날 두 번 보내지 않도록 날짜로 만든 idempotency_key 를 쓴다 (OneSignal이 30일간 중복을 막는다).
"""
import argparse, json, os, sys, uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests, yaml

ROOT = Path(__file__).parent
KST = timezone(timedelta(hours=9))
SITE = 'https://hessedtov.github.io/goenews/'
WEEK = '월화수목금토일'


def message(day: str) -> dict:
    iss = json.loads((ROOT / 'docs' / 'data' / f'{day}.json').read_text(encoding='utf-8'))
    d = datetime.strptime(day, '%Y-%m-%d')
    n = sum(len(s['items']) for s in iss['sections'])
    title = f'{d.month}월 {d.day}일({WEEK[d.weekday()]}) 경기교육 주요 뉴스'
    b = iss.get('briefing') or {}
    if b.get('summary'):
        body = f"행정 브리핑: {b['summary']}"
    else:
        lead = next((s['items'][0]['title'] for s in iss['sections']
                     if s['name'] == '경기도교육청' and s['items']), '')
        body = f'기사 {n}건' + (f' · {lead}' if lead else '')
    return {'title': title, 'body': body[:150], 'url': f'{SITE}#{day}'}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=datetime.now(KST).strftime('%Y-%m-%d'))
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--test', action='store_true', help='[시험] 표시를 붙이고 중복 방지 없이 보낸다')
    a = ap.parse_args()

    conf = (yaml.safe_load((ROOT / 'sources.yml').read_text(encoding='utf-8')).get('알림') or {})
    app_id, key = conf.get('앱_ID'), os.environ.get('ONESIGNAL_REST_API_KEY')
    if not (ROOT / 'docs' / 'data' / f'{a.date}.json').exists():
        print(f'· 알림: {a.date} 지면이 없어 보내지 않음'); return
    now = datetime.now(KST)
    lo, hi = conf.get('보내는_시각', [7, 9])            # 알림은 이 시각 사이에만 (기본 7시~9시)
    if not a.test and not a.dry and not (lo <= now.hour < hi and now.strftime('%Y-%m-%d') == a.date):
        print(f'· 알림: 지금({now:%m-%d %H:%M})은 보내는 시각({lo}시~{hi}시, 그날 아침)이 아니어서 보내지 않음')
        return
    m = message(a.date)
    if a.test:
        m['title'] = '[시험] ' + m['title']
    print(f"· 알림: {m['title']} / {m['body']}")
    if a.dry or not conf.get('사용', True):
        return
    if not app_id or not key:
        print('· 알림: 앱_ID 또는 ONESIGNAL_REST_API_KEY 가 없어 건너뜀'); return
    if a.test:   # 점검용: 이 앱의 세그먼트 이름 확인
        g = requests.get(f'https://api.onesignal.com/apps/{app_id}/segments?limit=50', timeout=30,
                         headers={'Authorization': f'Key {key}'})
        print(f'· 세그먼트 {g.status_code}: {g.text[:600]}')
    r = requests.post('https://api.onesignal.com/notifications?c=push', timeout=30,
        headers={'Authorization': f'Key {key}', 'Content-Type': 'application/json'},
        json={'app_id': app_id, 'target_channel': 'push',
              'included_segments': ['Total Users'],
              'headings': {'en': m['title'], 'ko': m['title']},
              'contents': {'en': m['body'], 'ko': m['body']},
              'url': m['url'], 'chrome_web_icon': SITE + 'icon-512.png',
              'idempotency_key': str(uuid.uuid4() if a.test else uuid.uuid5(uuid.NAMESPACE_URL, f'goenews-{a.date}'))})
    print(f'· 알림 응답 {r.status_code}: {r.text[:200]}')
    if r.status_code >= 400 or (r.ok and not r.json().get('id')):
        sys.exit(1 if a.test else 0)   # 실제 발행에서는 알림 실패로 작업을 실패 처리하지 않는다        # 알림 실패로 발행 작업을 실패 처리하지 않는다


if __name__ == '__main__':
    main()
