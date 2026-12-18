#!/usr/bin/env python3
"""지난 발행본을 지금 규칙으로 다시 만든다.

    python rebuild.py                       전체 (헤드라인 + 재분류)
    python rebuild.py --from 2026-11-01     그 날짜부터
    python rebuild.py --only-classify       헤드라인은 두고 재분류만

지난 기사는 RSS에 남아 있지 않아서 새로 수집하지는 않는다.
  · 주요언론 헤드라인: 구글뉴스 날짜 검색(after:/before:)으로 다시 고른다.
    한 신문도 못 받은 날은 기존 헤드라인을 그대로 둔다.
  · 나머지 섹션: 그날 실렸던 기사를 지금 분류 규칙으로 다시 나눈다.
    (예: '경기교육 AX·AI'가 생기기 전 지면의 AI 기사를 그 섹션으로 옮김)
    재분류로 기사가 빠지는 일은 없게, 다른 섹션 판정이 나와도 AX·AI만 옮긴다.
  · PDF는 여기서 만들지 않는다. 다 돌린 뒤 올리고 깃헙 Actions에서
    '경기교육 뉴스 수집'을 all_pdf 켜고 실행하면 모든 날짜 PDF가 새로 만들어진다.
"""
from __future__ import annotations

import argparse, json, sys, time
from datetime import datetime

sys.path.insert(0, __import__('os').path.dirname(__file__))
from collect import (DATA, HEADLINE, KST, ORDER, S_AX, S_OPINION, Classifier,  # noqa: E402
                     cfg, cluster, headlines, save_index)

MOVABLE = set(ORDER) - {HEADLINE, S_OPINION, S_AX}             # 기획·사설 지면은 손대지 않음


def reclassify(issue: dict, clf: Classifier, rules: dict) -> int:
    secs = {s['name']: s for s in issue['sections']}
    moved = []
    for s in issue['sections']:
        if s['name'] not in MOVABLE:
            continue
        keep = []
        for it in s['items']:
            (moved if clf.section(dict(it, from_opinion=False)) == S_AX else keep).append(it)
        s['items'] = keep
    if not moved:
        return 0

    old = secs.get(S_AX, {'items': []})['items']
    th = (rules.get('섹션별_묶음_유사도') or {}).get(S_AX, rules['묶음_유사도'])
    pool = old + moved
    leads = cluster(pool, th, rules['대표우선순위'])
    # 이미 묶여 있던 언론사 목록(related)을 잃지 않게 합친다
    by_title = {it['title']: it for it in pool}
    for lead in leads:
        rel = list(dict.fromkeys(by_title[lead['title']].get('related', []) + lead['related']))
        lead['related'] = [p for p in rel if p != lead['press']]
    leads.sort(key=lambda x: (-len(x['related']), x['date']))

    sections = [s for s in issue['sections'] if s['items'] and s['name'] != S_AX]
    sections.append({'name': S_AX, 'note': None, 'items': leads})
    rank = {n: i for i, n in enumerate(ORDER)}
    sections.sort(key=lambda s: rank.get(s['name'], 50))      # 기획지면은 맨 뒤 그대로
    issue['sections'] = sections
    return len(moved)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--from', dest='start', default='0000')
    ap.add_argument('--only-classify', action='store_true')
    a = ap.parse_args()

    conf = cfg()
    rules = conf['분류']
    clf = Classifier(rules, set(conf['지역지']),
                     {b: n for n, v in conf['지역지'].items() for b in v.get('기획지면', [])})
    today = datetime.now(KST).strftime('%Y-%m-%d')

    files = [f for f in sorted(DATA.glob('20*.json')) if f.stem >= a.start]
    kept_hl = []
    for f in files:
        issue = json.loads(f.read_text(encoding='utf-8'))
        day = datetime.strptime(issue['issue'], '%Y-%m-%d').replace(tzinfo=KST)
        msg = []

        if not a.only_classify:
            hl = headlines(day, conf, past=issue['issue'] != today)
            if hl:
                sec = next((s for s in issue['sections'] if s['name'] == HEADLINE), None)
                if sec is None:
                    issue['sections'].insert(0, {'name': HEADLINE, 'note': None, 'items': hl})
                else:
                    sec['items'] = hl
                msg.append(f'헤드라인 {len(hl)}')
            else:
                kept_hl.append(issue['issue'])
                msg.append('헤드라인 못 받음(기존 유지)')
            time.sleep(1)                                     # 구글뉴스에 몰아서 묻지 않게

        n = reclassify(issue, clf, rules)
        msg.append(f'AX·AI {n}건 이동')

        f.write_text(json.dumps(issue, ensure_ascii=False, indent=1), encoding='utf-8')
        print(f'· {f.stem}  ' + ', '.join(msg), flush=True)

    index, flat = save_index()
    print(f'· {len(files)}일 다시 만듦 (누적 {len(index)}일 / {len(flat)}건)')
    if kept_hl:
        print('! 헤드라인을 못 받아 기존 것을 둔 날: ' + ', '.join(kept_hl))


if __name__ == '__main__':
    main()
