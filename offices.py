"""교육지원청별 기사 모음 (별도 페이지 docs/offices.html 용, PDF 없음).

    python offices.py                 오늘 수집해 지원청별 목록에 더하기
    python offices.py --date 2026-12-22
    python offices.py --backfill      지난 지면(docs/data/20*.json)에서 지원청 기사를 골라 채우기
    python offices.py --days 60       구글뉴스를 60일 거슬러 찾아 채우기 (처음 한 번)

메인 지면은 섹션마다 실을 수 있는 건수가 정해져 있어 지원청 기사가 대부분 빠진다.
그래서 지원청 이름으로 구글뉴스를 따로 찾아, 건수 제한 없이 지원청마다 쌓는다.
AI는 쓰지 않는다. 제목에 '○○교육지원청' 또는 '○○교육장'이 있는 기사만 남긴다
(구글은 본문까지 보고 찾아 주므로 제목으로 한 번 더 거른다).

저장: docs/data/offices/<지원청>.json  [{title, url, date, press, related[]}] 최신순
      docs/data/offices/index.json      {지원청: 건수, ...} 와 권역 구분
"""
import argparse, json, re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import collect as c

ROOT = Path(__file__).parent
OUT = ROOT / 'docs' / 'data' / 'offices'
KEEP = 600                      # 지원청마다 최근 몇 건까지 보관할지 (한 해치를 넉넉히)


def names(conf) -> dict[str, list[str]]:
    return conf['교육지원청']['권역']


def matcher(name: str):
    """제목 판정: '수원교육지원청', '수원교육장'. 다른 시도 같은 이름(예: 전남 광주)은 지원청 이름이 달라 걸리지 않는다."""
    return re.compile(rf'{re.escape(name)}\s?교육(지원청|장)')


def key(t: str) -> str:
    return re.sub(r'[^가-힣A-Za-z0-9]', '', c.Classifier.bare(t))[:40]


def gather(day: datetime, conf: dict, days: int | None = None) -> dict[str, list[dict]]:
    """지원청마다 구글뉴스를 찾아 제목이 맞는 기사만 돌려준다."""
    oc = conf['교육지원청']
    tmpl = conf['구글뉴스']['틀']
    back = days or (conf['발행']['주말_소급일수'] if day.weekday() == 0 else conf['발행']['평일_소급일수'])
    lo = (day - timedelta(days=back)).replace(hour=0, minute=0, second=0, microsecond=0)
    hi = day.replace(hour=23, minute=59)
    domains = {v['도메인']: k for k, v in conf['지역지'].items()}
    domains |= {v['도메인']: k for k, v in conf['종합지'].items()}
    every = [n for g in names(conf).values() for n in g]

    def one(n):
        q = oc['검색어'].format(name=n, days=back + 1)
        out, seen, m = [], set(), matcher(n)
        for e in c.fetch(tmpl.format(q=quote(q))):
            t, w, link = c.clean(getattr(e, 'title', '')), c.parse_when(e), getattr(e, 'link', '')
            if not t or not w or not link or not (lo <= w <= hi) or not m.search(c.Classifier.bare(t)):
                continue
            k = key(t)
            if k in seen:
                continue
            seen.add(k)
            out.append({'title': t, 'url': link, 'date': w.strftime('%Y-%m-%d'),
                        'press': c.press_of(e, link, None, domains), 'related': []})
        return n, out

    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(pool.map(one, every))


def from_issue(issue: dict, conf: dict) -> dict[str, list[dict]]:
    """지면에 실린 기사 중 지원청 기사 (함께 보도 포함)."""
    every = [n for g in names(conf).values() for n in g]
    got = {n: [] for n in every}
    for s in issue['sections']:
        if s['name'] == c.HEADLINE:
            continue
        for it in s['items']:
            t = c.Classifier.bare(it['title'])
            for n in every:
                if matcher(n).search(t):
                    got[n].append({k: it.get(k) for k in ('title', 'url', 'date', 'press')} |
                                  {'related': list(it.get('related') or [])})
    return got


def merge(old: list[dict], new: list[dict], conf: dict) -> list[dict]:
    """새 기사를 더한다. 같은 기사(제목)는 건너뛰고, 같은 사안(비슷한 제목, 이틀 안)은 '함께 보도'로 접는다."""
    th = conf['분류']['묶음_유사도']
    have = {key(x['title']) for x in old}
    items = list(old)
    for it in sorted(new, key=lambda x: x['date']):
        k = key(it['title'])
        if k in have:
            continue
        d = datetime.strptime(it['date'], '%Y-%m-%d')
        for o in items:
            if abs((datetime.strptime(o['date'], '%Y-%m-%d') - d).days) <= 2 and \
                    c.similar(c.Classifier.bare(o['title']), c.Classifier.bare(it['title'])) >= th:
                if it['press'] != o['press'] and it['press'] not in o['related']:
                    o['related'].append(it['press'])
                have.add(k)
                break
        else:
            items.append(dict(it, related=list(it.get('related') or [])))
            have.add(k)
    items.sort(key=lambda x: (x['date'], x['title']), reverse=True)
    return items[:KEEP]


def save(found: dict[str, list[dict]], conf: dict):
    OUT.mkdir(parents=True, exist_ok=True)
    counts, added = {}, 0
    for n in [n for g in names(conf).values() for n in g]:
        p = OUT / f'{n}.json'
        old = json.loads(p.read_text(encoding='utf-8')) if p.exists() else []
        cur = merge(old, found.get(n, []), conf)
        added += len(cur) - len(old)
        p.write_text(json.dumps(cur, ensure_ascii=False, indent=0), encoding='utf-8')
        counts[n] = {'n': len(cur), 'last': cur[0]['date'] if cur else None}
    (OUT / 'index.json').write_text(json.dumps(
        {'권역': names(conf), '건수': counts}, ensure_ascii=False, indent=1), encoding='utf-8')
    return added


def update(day: datetime, conf: dict, issue: dict | None = None, days: int | None = None) -> int:
    found = gather(day, conf, days)
    if issue:
        for n, extra in from_issue(issue, conf).items():
            found[n] = found.get(n, []) + extra
    added = save(found, conf)
    print(f'· 지원청별: 새 기사 {added}건 (검색 {sum(len(v) for v in found.values())}건)')
    return added


def backfill(conf: dict) -> int:
    found: dict[str, list[dict]] = {}
    for p in sorted((ROOT / 'docs' / 'data').glob('20*.json')):
        for n, v in from_issue(json.loads(p.read_text(encoding='utf-8')), conf).items():
            found.setdefault(n, []).extend(v)
    added = save(found, conf)
    print(f'· 지원청별: 지난 지면에서 {added}건 채움')
    return added


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date')
    ap.add_argument('--backfill', action='store_true')
    ap.add_argument('--days', type=int, help='구글뉴스를 며칠 거슬러 찾을지 (처음 채울 때)')
    a = ap.parse_args()
    conf = c.cfg()
    if a.backfill:
        backfill(conf)
        return
    day = (datetime.strptime(a.date, '%Y-%m-%d').replace(tzinfo=c.KST)
           if a.date else datetime.now(c.KST))
    issue_p = ROOT / 'docs' / 'data' / f'{day:%Y-%m-%d}.json'
    issue = json.loads(issue_p.read_text(encoding='utf-8')) if issue_p.exists() else None
    update(day, conf, issue, a.days)


if __name__ == '__main__':
    main()
