"""발행 전 점검 (v2.4).

collect.py 가 지면을 만들 때 함께 돈다. 글자만 보는 검사라 몇 초면 끝난다.

1) 자동 빼기 (gate)  — 오분류가 거의 확실한 기사만 섹션에 넣기 전에 뺀다.
   교육 낱말이 하나도 없고(학교 이름 규칙으로만 들어온 기사) 사고·연예 같은
   '교육 밖 낱말'이 있는 기사. 빠진 자리는 다음 기사가 채운다.
2) 점검 기록 (review) — 애매한 것은 빼지 않고 qa/<날짜>.json 에 남긴다.
   - 같은 사안 의심: 한 섹션에 제목이 꽤 비슷하거나 드문 낱말을 함께 가진 줄이 따로 남음
   - 교육 낱말 없음: 학교 이름 규칙으로만 들어온 기사 (학교 이름을 잘못 읽었을 수 있음)
   - 지명 의심: '안성재'처럼 지역명이 더 긴 낱말 속에 들어 있어서 경기 기사로 판정된 기사
   - 교육 밖 낱말: 교육 낱말도 있지만 사고·연예 낱말이 함께 있는 기사
3) python qa.py --issue-body <날짜> : 걸린 것이 있으면 GitHub 이슈 본문(마크다운)을 찍는다.
"""
from __future__ import annotations

import argparse, json, re, sys
from pathlib import Path

ROOT = Path(__file__).parent
QA_DIR = ROOT / 'qa'

SKIP_SECTIONS = {'주요언론 헤드라인'}
NO_DUP_SECTIONS = {'사설 및 칼럼'}          # 신문마다 다른 글이라 같은 사안 검사를 하지 않음

# 지역명 바로 뒤에 와도 되는 글자 (수원시·안성교육지원청·경기도·고양에서·의정부의 …)
PLACE_OK_NEXT = set('시군구교지도의에서은는이가을를과와로만권역내외청북남부민형발경소')   # 경찰서·소방서도

KIND_LABEL = {
    'dropped': '자동으로 뺀 기사',
    'dup': '같은 사안 의심 (따로 남은 줄)',
    'weak_edu': '교육 낱말 없이 학교 이름 규칙으로만 들어온 기사',
    'place': '지명이 다른 낱말 속에 들어 있어 경기 기사로 판정된 기사',
    'off_topic': '교육 밖 낱말이 함께 있는 기사',
}


class Gate:
    def __init__(self, rules: dict, clf):
        self.edu = rules['교육어']
        self.off = (rules.get('점검') or {}).get('교육밖어') or []
        self.clf = clf

    def has_edu(self, t: str) -> bool:
        return any(w in t for w in self.edu)

    def off_words(self, t: str) -> list[str]:
        t = self.clf.SCHOOL.sub(' ', t)              # '오산 가수중'의 '가수'는 학교 이름
        return [w for w in self.off if w in t]

    def drop(self, title: str) -> str | None:
        """빼야 하면 그 까닭을, 아니면 None."""
        t = self.clf.bare(title)
        if self.has_edu(t):
            return None
        off = self.off_words(t)
        if off:
            m = self.clf.SCHOOL.search(t)
            school = f"'{m.group(0)}'을 학교로 읽음, " if m else ''
            return f"{school}교육 낱말 없음, 교육 밖 낱말 {', '.join(off)}"
        return None


def embedded_places(t: str, rules: dict, school=None) -> list[str]:
    """경기 지역명이 더 긴 낱말 속에 들어 있는 경우 (예: 안성재, 경기장).
    '용인한빛초'처럼 학교 이름 앞에 붙은 지역명은 제대로 된 지명이라 뺀다."""
    if school is not None:
        t = school.sub(' ', t)
    for w in rules.get('경기지역_예외', []):
        t = t.replace(w, ' ')
    hits, plain = [], False
    for w in rules['경기지역']:
        for m in re.finditer(re.escape(w), t):
            if any(w != o and w in o and o in t[max(0, m.start() - 3):m.end() + 3] for o in rules['경기지역']):
                continue                              # '경기'는 '경기도'의 일부로 이미 셈
            nxt = t[m.end():m.end() + 1]
            if nxt and re.match(r'[가-힣]', nxt) and nxt not in PLACE_OK_NEXT:
                hits.append(t[max(0, m.start() - 1):m.end() + 2].strip())
            else:
                plain = True
    return [] if plain else hits


def review(issue: dict, rules: dict, clf, rare, dropped: list[dict]) -> dict:
    from collect import similar                     # 늦게 불러야 순환 import 가 안 생김
    gate = Gate(rules, clf)
    found = [{'kind': 'dropped', 'section': d['section'], 'title': d['title'], 'why': d['why'],
              'alert': True} for d in dropped]
    th_sec = rules.get('섹션별_묶음_유사도') or {}
    for sec in issue['sections']:
        name = sec['name']
        if name in SKIP_SECTIONS:
            continue
        items = sec['items']
        for it in items:
            t = clf.bare(it['title'])
            weak = not gate.has_edu(t)
            emb = embedded_places(t, rules, clf.SCHOOL)
            if emb and any(w in t for w in ('경기도교육청', '경기교육', '도교육청', '교육지원청')):
                emb = []
            # 알림(이슈)은 신호가 둘 겹친 것만: 교육 낱말 없음 + 지명 의심 (안성재 기사가 이 경우)
            if weak:
                m = clf.SCHOOL.search(t)
                found.append({'kind': 'weak_edu', 'section': name, 'title': it['title'], 'alert': bool(emb),
                              'why': f"학교로 읽은 말: '{m.group(0)}'" if m else '교육 낱말 없음'})
            elif gate.off_words(t):
                found.append({'kind': 'off_topic', 'section': name, 'title': it['title'], 'alert': False,
                              'why': ', '.join(gate.off_words(t))})
            if emb:
                found.append({'kind': 'place', 'section': name, 'title': it['title'], 'alert': weak,
                              'why': f"지역명이 낱말 속에: {', '.join(emb)}"})
        if name in NO_DUP_SECTIONS:
            continue
        th = th_sec.get(name, rules['묶음_유사도'])
        for i in range(len(items)):
            for j in range(i):
                a, b = clf.bare(items[j]['title']), clf.bare(items[i]['title'])
                s = similar(a, b)
                shared = sorted(rare.rare(a) & rare.rare(b))
                if s >= max(0.3, th - 0.15) or (shared and s >= 0.2):
                    why = f'제목 유사도 {s:.2f}' + (f", 드문 낱말 {', '.join(shared)}" if shared else '')
                    found.append({'kind': 'dup', 'section': name, 'alert': True,
                                  'title': items[j]['title'], 'title2': items[i]['title'], 'why': why})
    return {'issue': issue['issue'], 'built_at': issue.get('built_at'), 'findings': found}


def save(report: dict) -> Path:
    QA_DIR.mkdir(exist_ok=True)
    p = QA_DIR / f"{report['issue']}.json"
    p.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    return p


def issue_body(day: str) -> str:
    p = QA_DIR / f'{day}.json'
    if not p.exists():
        return ''
    rep = json.loads(p.read_text(encoding='utf-8'))
    allf = rep.get('findings') or []
    found = [f for f in allf if f.get('alert')]
    if not found:
        return ''
    out = [f'{day} 지면 발행 전 점검에서 {len(found)}건이 걸렸습니다. '
           f'자동으로 뺀 기사 말고는 지면에 그대로 실려 있습니다.\n',
           f'지면: https://news.askers.kr/#{day}\n']
    for kind, label in KIND_LABEL.items():
        rows = [f for f in found if f['kind'] == kind]
        if not rows:
            continue
        out.append(f'### {label} ({len(rows)})')
        for f in rows:
            line = f"- [{f['section']}] {f['title']}"
            if f.get('title2'):
                line += f"\n  ↔ {f['title2']}"
            out.append(f"{line}\n  — {f['why']}")
        out.append('')
    rest = len(allf) - len(found)
    if rest:
        out.append(f'알림까지는 아닌 기록 {rest}건은 `qa/{day}.json`에 있습니다.\n')
    out.append('규칙을 고칠지 판단한 뒤 이 이슈를 닫아 주세요. (qa.py가 자동으로 만든 이슈)')
    return '\n'.join(out)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--issue-body', metavar='DATE')
    a = ap.parse_args()
    if a.issue_body:
        sys.stdout.reconfigure(encoding='utf-8')
        print(issue_body(a.issue_body), end='')
