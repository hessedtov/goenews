#!/usr/bin/env python3
"""저장된 하루치 JSON을 인쇄용 PDF로 만든다 (docs/issue/<날짜>.pdf).

    python render.py                    오늘자
    python render.py --date 2026-07-28
    python render.py --all              저장된 모든 날짜 중 내용·양식이 바뀐 날만 다시 만듦
    python render.py --all --force      바뀌지 않은 날도 전부 다시 만듦
    python render.py --all --seed       지금 있는 PDF를 최신으로 보고 지문만 기록 (다시 만들지 않음)
    python render.py --html 미리보기.html  PDF 대신 원본 HTML만 저장 (점검용)

PDF 엔진(WeasyPrint)은 Pango가 있어야 돌아서 보통 깃헙 Actions(우분투)에서 만든다.
"""
from __future__ import annotations

import argparse, html, json, re, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parent
DATA = ROOT / 'docs' / 'data'
OUT = ROOT / 'docs' / 'issue'
KST = timezone(timedelta(hours=9))
SECTION_COLOR = {'주요언론 헤드라인': '#c8372d', '경기도교육청': '#0e4da4', '경기교육 인사': '#6d3fc9',
                 '교육행정': '#0f766e', '경기교육 AX·AI': '#d9480f', '교육지원청 및 학교': '#3f8a2e',
                 '경기교육 이런일이': '#b7791f', '교육계': '#475569', '사설 및 칼럼': '#8a3b5c'}
WEEK = '월화수목금토일'

CSS = """
/* 글꼴: 제목류 나눔명조, 나머지 나눔고딕 (fonts-nanum). 한글 전용이라 작아서 PDF가 빨리 만들어진다. */
@page { size: A4; margin: 14mm 14mm 16mm;
        @bottom-center { content: counter(page) ' / ' counter(pages);
                         font-family: 'NanumGothic','Nanum Gothic',sans-serif; font-size: 7.5pt; color: #8a93a3; } }
@page :not(:first) {
        @top-right { content: string(issue-date) '  경기교육 주요 뉴스';
                     font-family: 'NanumGothic','Nanum Gothic',sans-serif; font-size: 7.5pt; color: #8a93a3; } }
* { box-sizing: border-box; }
body { margin:0; font-family:'NanumGothic','Nanum Gothic','Noto Sans CJK KR','Malgun Gothic',sans-serif;
       font-size:10.5pt; line-height:1.5; color:#141a22; }
.serif { font-family:'NanumMyeongjo','Nanum Myeongjo',serif; }
.masthead { padding:11pt 14pt 10pt; border-radius:9pt; color:#fff; white-space:nowrap;
            background:linear-gradient(120deg,#0b2a5b 0%,#1f4fbf 58%,#6d3fc9 100%); }
.masthead .day { display:inline-block; vertical-align:baseline; margin-right:10px; padding:1pt 7pt;
                 border-radius:8pt; background:#f4b72b; color:#0b2a5b;
                 font-size:9pt; font-weight:700; string-set: issue-date content(); }
.masthead h1 { display:inline-block; vertical-align:baseline; white-space:nowrap; margin:0;
               font-family:'NanumMyeongjo','Nanum Myeongjo',serif; font-size:22pt; font-weight:800; letter-spacing:-.4pt; }
.masthead h1 em { font-style:normal; color:#f4b72b; }
.masthead .hint { float:right; margin-top:10pt; font-size:8pt; color:#dfe6ff; }
.banner { margin:6pt 0 4pt; font-size:9pt; color:#566170; }
.banner b { color:#1f4fbf; }

.sec { margin-top:12pt; }
h2.sec-h { margin:0 0 3pt; break-after:avoid; page-break-after:avoid; font-weight:normal; }
h2.sec-h span.n { display:inline-block; padding:1.5pt 9pt 2pt; border-radius:9pt; color:#fff;
                  font-family:'NanumMyeongjo','Nanum Myeongjo',serif; font-size:11.5pt; font-weight:700; }
h2.sec-h span.c { display:inline-block; margin-left:5pt; padding:0 5pt; border-radius:6pt;
                  font-size:8pt; font-weight:700; vertical-align:1pt; }
.note { font-size:8.5pt; color:#566170; margin:0 0 2pt 2pt; break-after:avoid; page-break-after:avoid; }

.row { display:flex; gap:9px; align-items:baseline; padding:3pt 0 3pt 7pt;
       border-bottom:.4pt dashed #dfe3ea; page-break-inside:avoid; border-left:2pt solid transparent; }
.row .t { flex:1; font-size:10pt; font-family:'NanumMyeongjo','Nanum Myeongjo',serif; font-weight:500; }
.row .t a { color:#141a22; text-decoration:none; }
.row .src { flex:none; font-size:8.3pt; color:#7a8493; white-space:nowrap; }
.row .src b { color:#566170; font-weight:700; margin-right:4pt; }
.rel { font-size:7.8pt; color:#8a93a3; padding:1pt 0 0; }
.rel b { font-weight:700; margin-right:3pt; }
.brief { margin:8pt 0 2pt; padding:7pt 10pt 6pt 12pt; border-radius:8pt; background:#fffaf0;
         border:.6pt solid #f1dca6; border-left:3.5pt solid #e9a215; page-break-inside:avoid; }
.brief .bh { font-family:'NanumMyeongjo','Nanum Myeongjo',serif; font-weight:700; font-size:11pt; color:#0b2a5b; }
.brief .bh span { font-family:'NanumGothic',sans-serif; font-size:7.5pt; color:#9a6a00; margin-left:5pt; font-weight:700; }
.brief .sum { font-family:'NanumMyeongjo','Nanum Myeongjo',serif; font-weight:700; font-size:10pt; margin:2pt 0 1pt; }
.brief ol { margin:2pt 0 0; padding-left:14pt; }
.brief li { font-size:9.3pt; margin:1.5pt 0; }
.brief li .why { color:#9a3412; font-size:8pt; font-weight:700; margin-left:4pt; }
.brief li .rf { color:#7a8493; font-size:7.8pt; margin-left:4pt; }
.brief li .rf a { color:#1f4fbf; text-decoration:none; }
.brief .nt { font-size:7.3pt; color:#8a93a3; margin-top:2pt; }
footer { margin-top:16px; padding:7pt 10pt; border-radius:7pt; background:#eef1f7;
         font-size:7.5pt; color:#566170; display:flex; }
footer span:last-child { margin-left:auto; }
footer a { color:#1f4fbf; text-decoration:none; }
"""


def esc(s):
    return html.escape(s or '')


def tidy(title: str, press: str) -> str:
    """구글뉴스 제목 끝의 ' - 언론사', ' - 보도자료 | 기사 - 더팩트' 같은 꼬리를 뗀다."""
    t = title or ''
    for _ in range(2):
        m = re.search(r'\s+-\s+([^-]{1,25})$', t)
        if not m:
            break
        tail = m.group(1)
        if press and (press in tail or tail in press) or '|' in tail or len(tail) <= 12:
            t = t[:m.start()]
    return t.strip()


def build(issue: dict) -> str:
    d = datetime.strptime(issue['issue'], '%Y-%m-%d')
    parts = [f'<!doctype html><meta charset="utf-8">'
             f'<title>경기교육 주요 뉴스 {issue["issue"]}</title><style>{CSS}</style>',
             '<div class="masthead">'
             f'<span class="day">{d:%Y-%m-%d}({WEEK[d.weekday()]})</span>'
             '<h1>경기교육 <em>주요 뉴스</em></h1>'
             '<span class="hint">☞ 제목을 누르면 기사로 연결됩니다</span></div>']
    n_all = sum(len(s['items']) for s in issue['sections'])
    parts.append(f'<div class="banner">오늘 <b>{n_all}건</b> · '
                 + ' · '.join(f'{esc(s["name"])} {len(s["items"])}' for s in issue['sections']) + '</div>')

    b = issue.get('briefing') or {}
    if b.get('points'):
        ai = b.get('by') == 'ai'
        lis = ''.join(
            f'<li>{esc(p["text"])}'
            + (f'<span class="why">· {esc(p["why"])}</span>' if ai and p.get('why') else '')
            + '<span class="rf">' + ' · '.join(
                (f'<a href="{esc(r["url"])}">{esc(r.get("press","").replace("(서울)",""))}</a>' if r.get('url')
                 else esc(r.get('press', ''))) for r in p['refs']) + '</span></li>'
            for p in b['points'])
        parts.append('<div class="brief"><div class="bh">오늘의 행정 브리핑'
                     f'<span>{"AI 요약" if ai else "자동 선별"}</span></div>'
                     + (f'<div class="sum">{esc(b["summary"])}</div>' if b.get('summary') else '')
                     + f'<ol>{lis}</ol>'
                     + ('<div class="nt">AI가 기사 제목만 보고 정리한 내용입니다. 원문을 꼭 확인하세요.</div>' if ai else '')
                     + '</div>')

    for s in issue['sections']:
        c = SECTION_COLOR.get(s['name'], '#0891b2')
        parts.append(f'<div class="sec"><h2 class="sec-h"><span class="n" style="background:{c}">{esc(s["name"])}</span>'
                     f'<span class="c" style="color:{c};background:{c}22">{len(s["items"])}</span></h2>')
        if s.get('note'):
            parts.append(f'<p class="note">{esc(s["note"])}</p>')
        for it in s['items']:
            name = esc(tidy(it['title'], it.get('press', '')))
            title = f'<a href="{esc(it["url"])}">{name}</a>' if it.get('url') else name
            press = esc(it.get('press', '').replace('(서울)', ''))
            date = esc(it.get('date', '')[5:].replace('-', '.'))
            rel = (f'<div class="rel"><b style="color:{c}">함께 보도</b>{esc(", ".join(it["related"]))}</div>'
                   if it.get('related') else '')
            parts.append(f'<div class="row"><span class="t">{title}{rel}</span>'
                         f'<span class="src"><b>{press}</b>{date}</span></div>')
        parts.append('</div>')

    total = sum(len(s['items']) for s in issue['sections'])
    parts.append(f'<footer><span>기사 {total}건 · 자동 수집 · 만든 사람 <a href="https://gaihub.net/members/easygoe">묻는 사람</a> · '
                 f'<a href="https://gaihub.net/">GAI허브</a> · '
                 f'건의 <a href="mailto:bigeye88@naver.com">bigeye88@naver.com</a></span>'
                 f'<span>생성 {esc(issue.get("built_at", ""))[:16].replace("T", " ")}</span></footer>')
    return '\n'.join(parts)


FINGER = OUT / 'fingerprints.json'     # 날짜별 '그 PDF를 만든 원본 HTML'의 지문


def fingerprint(issue: dict) -> str:
    """PDF를 만드는 원본 HTML의 지문. 기사·브리핑·양식(CSS) 중 하나라도 바뀌면 달라진다."""
    import hashlib
    return hashlib.sha256(build(issue).encode('utf-8')).hexdigest()[:16]


def load_fingers() -> dict:
    try:
        return json.loads(FINGER.read_text(encoding='utf-8'))
    except Exception:                                         # noqa: BLE001
        return {}


def pdf(day: str) -> Path:
    from weasyprint import HTML
    issue = json.loads((DATA / f'{day}.json').read_text(encoding='utf-8'))
    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / f'{day}.pdf'
    HTML(string=build(issue)).write_pdf(out)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date')
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--html', metavar='파일')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--seed', action='store_true')
    a = ap.parse_args()

    if a.all:
        days = sorted(f.stem for f in DATA.glob('20*.json'))
    else:
        days = [a.date or datetime.now(KST).strftime('%Y-%m-%d')]
    for day in days:
        if not (DATA / f'{day}.json').exists():
            raise SystemExit(f'docs/data/{day}.json 가 없습니다. 먼저 python collect.py 를 돌리세요.')

    if a.html:
        issue = json.loads((DATA / f'{days[-1]}.json').read_text(encoding='utf-8'))
        Path(a.html).write_text(build(issue), encoding='utf-8')
        print(f'· HTML  {a.html}')
        return

    fingers = load_fingers()
    issues = {d: json.loads((DATA / f'{d}.json').read_text(encoding='utf-8')) for d in days}

    if a.seed:
        for d in days:
            if (OUT / f'{d}.pdf').exists():
                fingers[d] = fingerprint(issues[d])
        FINGER.write_text(json.dumps(fingers, ensure_ascii=False, indent=0, sort_keys=True), encoding='utf-8')
        print(f'· 지문 기록 {len(days)}일')
        return

    # 원본(JSON)이 없어진 날의 PDF·지문은 지운다
    if a.all:
        keep = set(days)
        for f in OUT.glob('20*.pdf'):
            if f.stem not in keep:
                f.unlink()
                fingers.pop(f.stem, None)
                print(f'· 지움  docs/issue/{f.name} (원본 없음)')

    failed, skipped = [], 0
    for day in days:
        fp = fingerprint(issues[day])
        if not a.force and fingers.get(day) == fp and (OUT / f'{day}.pdf').exists():
            skipped += 1
            continue
        try:
            out = pdf(day)
            fingers[day] = fp
            print(f'· PDF   docs/issue/{day}.pdf  ({out.stat().st_size // 1024} KB)')
        except Exception as e:                               # noqa: BLE001
            failed.append(day)
            print(f'! PDF 생성 실패 {day} — {type(e).__name__}: {e}', file=sys.stderr)
    FINGER.write_text(json.dumps(fingers, ensure_ascii=False, indent=0, sort_keys=True), encoding='utf-8')
    if skipped:
        print(f'· 바뀌지 않아 건너뜀 {skipped}일')
    if failed:
        # 예전에는 실패해도 조용히 넘어가서 PDF가 몇 달 동안 안 만들어진 걸 몰랐다
        raise SystemExit(f'PDF {len(failed)}건 실패: {", ".join(failed[:5])}')


if __name__ == '__main__':
    main()
