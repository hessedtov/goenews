#!/usr/bin/env python3
"""저장된 하루치 JSON을 인쇄용 PDF로 만든다 (docs/issue/<날짜>.pdf).

    python render.py                    오늘자
    python render.py --date 2026-07-28
    python render.py --all              저장된 모든 날짜 (빠진 것·옛 것 일괄 재생성)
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
WEEK = '월화수목금토일'

CSS = """
/* 글꼴: 제호·섹션 조선굵은명조(조선일보), 기사 제목 KoPub바탕(한국출판인회의).
   두 글꼴 모두 상업용 무료·임베딩 허용. 파일은 저장소에 넣지 않고 눈누 웹폰트 주소에서 받는다. */
@font-face { font-family:'ChosunKm';
             src:url('https://cdn.jsdelivr.net/gh/projectnoonnu/noonfonts_20-04@1.0/ChosunKm.woff') format('woff'); }
@font-face { font-family:'KoPub Batang';
             src:url('https://cdn.jsdelivr.net/gh/Project-Noonnu/2611021659@webfont-32/webfont-32/KoPubBatang-Regular.woff2') format('woff2'); }
@page { size: A4; margin: 15mm 15mm 16mm;
        @bottom-center { content: counter(page) ' / ' counter(pages);
                         font-family: 'NanumGothic','Nanum Gothic',sans-serif; font-size: 7.5pt; color: #888; } }
@page :not(:first) {
        @top-right { content: string(issue-date) '  경기교육 주요 뉴스';
                     font-family: 'NanumGothic','Nanum Gothic',sans-serif; font-size: 7.5pt; color: #999; } }
* { box-sizing: border-box; }
body { margin:0; font-family:'NanumGothic','Nanum Gothic','Noto Sans CJK KR','Malgun Gothic','Apple SD Gothic Neo',sans-serif;
       font-size:10.5pt; line-height:1.5; color:#111; }
.masthead { border-bottom:2.5pt solid #0e4da4; padding-bottom:5px; margin-bottom:4px; white-space:nowrap; }
.masthead .day { display:inline-block; vertical-align:baseline; margin-right:10px;
                 font-size:10pt; font-weight:700; string-set: issue-date content(); }
.masthead h1 { display:inline-block; vertical-align:baseline; white-space:nowrap; margin:0;
               font-family:'ChosunKm',serif; font-size:21pt; font-weight:normal; letter-spacing:-.5pt; color:#0e4da4; }
.masthead .hint { float:right; margin-top:9pt; font-size:8pt; color:#777; }
.banner { margin:8px 0 14px; padding:9px 12px; background:#0e4da4; color:#fff;
          border-radius:2px; font-size:13.5pt; font-weight:normal; letter-spacing:-.4pt; font-family:'ChosunKm',serif; }
.banner span { font-weight:400; font-size:9.5pt; opacity:.85; margin-left:8px; }

h2.sec { margin:15px 0 3px; font-size:12.5pt; font-weight:normal; text-align:center; font-family:'ChosunKm',serif;
          break-after:avoid; page-break-after:avoid; }
.note, .rule { break-after:avoid; page-break-after:avoid; }
h2.sec::before, h2.sec::after { content:'■'; color:#0e4da4; font-size:8pt; vertical-align:2pt; margin:0 5px; }
.note { text-align:center; font-size:8.5pt; color:#777; margin:0 0 3px; }
.rule { border-top:1pt dotted #b9cfe9; margin:3px 0 1px; }

.row { display:flex; gap:9px; align-items:baseline; padding:2.6px 0;
       border-bottom:.4pt solid #e8e6e0; page-break-inside:avoid; }
.row .t { flex:1; font-size:10pt; font-family:'KoPub Batang',serif; }
.row .t a { color:#111; text-decoration:none; border-bottom:.4pt solid #c9d6e8; }
.row .src { flex:none; font-size:8.5pt; color:#666; white-space:nowrap; }
.rel { font-size:8pt; color:#888; padding:0 0 3px 10px; page-break-inside:avoid; }
.hl { display:flex; gap:9px; padding:2.6px 0; border-bottom:.4pt solid #e8e6e0; page-break-inside:avoid; }
.hl .t a { color:#333; text-decoration:none; }
.hl .p { flex:none; width:52pt; white-space:nowrap; font-size:9.5pt; font-weight:700; color:#0e4da4; }
.hl .t { flex:1; font-size:9.8pt; color:#222; font-family:'KoPub Batang',serif; }
footer { margin-top:16px; padding-top:6px; border-top:1pt solid #ccc;
         font-size:7.5pt; color:#888; display:flex; }
footer span:last-child { margin-left:auto; }
footer a { color:#888; text-decoration:none; }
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
             '<h1>경기교육 주요 뉴스</h1>'
             '<span class="hint">☞ 제목을 누르면 해당기사로 연결됩니다.</span></div>',
             '<div class="banner">경기교육 대전환<span>크게 제대로!</span></div>']

    for s in issue['sections']:
        parts.append(f'<h2 class="sec">{esc(s["name"])}</h2>')
        if s.get('note'):
            parts.append(f'<p class="note">({esc(s["note"])})</p>')
        parts.append('<div class="rule"></div>')

        for it in s['items']:
            name = esc(tidy(it['title'], it.get('press', '')))
            title = f'<a href="{esc(it["url"])}">{name}</a>' if it.get('url') else name
            if s['name'] == '주요언론 헤드라인':
                press = esc(it['press'].replace('(서울)', ''))
                parts.append(f'<div class="hl"><span class="p">{press}</span>'
                             f'<span class="t">{title}</span></div>')
            else:
                src = f'{esc(it.get("date","").replace("-","."))}. {esc(it.get("press",""))}'
                parts.append(f'<div class="row"><span class="t">{title}</span>'
                             f'<span class="src">{src}</span></div>')
                if it.get('related'):
                    parts.append('<div class="rel">＊ 관련기사를 다룬 언론사 : '
                                 f'{esc(", ".join(it["related"]))}</div>')

    total = sum(len(s['items']) for s in issue['sections'])
    parts.append(f'<footer><span>기사 {total}건 · 자동 수집 · 만든 사람 <a href="https://gaihub.net/members/easygoe">묻는 사람</a> · '
                 f'<a href="https://gaihub.net/">GAI허브</a> · '
                 f'건의 <a href="mailto:bigeye88@naver.com">bigeye88@naver.com</a></span>'
                 f'<span>생성 {esc(issue.get("built_at", ""))[:16].replace("T", " ")}</span></footer>')
    return '\n'.join(parts)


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

    failed = []
    for day in days:
        try:
            out = pdf(day)
            print(f'· PDF   docs/issue/{day}.pdf  ({out.stat().st_size // 1024} KB)')
        except Exception as e:                               # noqa: BLE001
            failed.append(day)
            print(f'! PDF 생성 실패 {day} — {type(e).__name__}: {e}', file=sys.stderr)
    if failed:
        # 예전에는 실패해도 조용히 넘어가서 PDF가 몇 달 동안 안 만들어진 걸 몰랐다
        raise SystemExit(f'PDF {len(failed)}건 실패: {", ".join(failed[:5])}')


if __name__ == '__main__':
    main()
