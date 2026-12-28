#!/usr/bin/env python3
"""경기교육 주요 뉴스 — 하루치 수집·분류.

    python collect.py                 오늘자 발행본 생성
    python collect.py --date 2026-07-28
    python collect.py --dry            저장하지 않고 결과만 출력
"""
from __future__ import annotations

import argparse, html, json, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

import feedparser, requests, yaml

ROOT = Path(__file__).parent
DATA = ROOT / 'docs' / 'data'
KST = timezone(timedelta(hours=9))
UA = {'User-Agent': 'Mozilla/5.0 (compatible; GyeonggiEduNews/1.0)'}

HEADLINE = '주요언론 헤드라인'
S_DOE = '경기도교육청'
S_AX = '경기교육 AX·AI'
S_HR = '경기교육 인사'
S_ADMIN = '교육행정'
S_LOCAL = '교육지원청 및 학교'
S_ODD = '경기교육 이런일이'
S_FIELD = '교육계'
S_OPINION = '사설 및 칼럼'
ORDER = [HEADLINE, S_DOE, S_HR, S_ADMIN, S_AX, S_LOCAL, S_ODD, S_FIELD, S_OPINION]


# ── 유틸 ────────────────────────────────────────────────────
def cfg():
    return yaml.safe_load((ROOT / 'sources.yml').read_text(encoding='utf-8'))


def clean(t: str) -> str:
    t = html.unescape(re.sub(r'<[^>]+>', '', t or ''))
    return re.sub(r'\s+', ' ', t).strip()


GOE_ROW = re.compile(r'data-id="(\d+)" title="([^"]+)".*?등록일: </strong>\s*([\d.]+)', re.S)


def goe_board(url: str, timeout=20, pages=2):
    """경기도교육청 누리집 게시판(보도자료 등)은 RSS가 없어 목록 화면을 읽는다.
    한 쪽에 10건이라 두 쪽(주말을 넘겨도 넉넉히)을 본다. 등록일만 있어 낮 12시로 둔다."""
    from types import SimpleNamespace
    bbs = re.search(r'bbsId=(\d+)', url).group(1)
    mi = re.search(r'mi=(\d+)', url).group(1)
    out = []
    for page in range(1, pages + 1):
        r = requests.get(f'{url}&pageIndex={page}', headers=UA, timeout=timeout)
        r.raise_for_status()
        rows = GOE_ROW.findall(r.text)
        if not rows:
            raise ValueError('게시판 목록을 읽지 못함 (화면 구조가 바뀌었는지 확인)')
        for sn, title, day in rows:
            y, m, d = map(int, day.split('.'))
            noon = datetime(y, m, d, 12, tzinfo=KST).astimezone(timezone.utc)
            out.append(SimpleNamespace(
                title=html.unescape(title),
                link=f'https://www.goe.go.kr/goe/na/ntt/selectNttInfo.do?mi={mi}&bbsId={bbs}&nttSn={sn}',
                published_parsed=noon.timetuple()))
    return out


def fetch(url: str, timeout=20):
    """RSS 한 개를 읽어 항목 목록으로. 실패해도 전체가 멈추지 않게 빈 목록 반환."""
    try:
        if 'goe.go.kr' in url and 'selectNttList.do' in url:
            return goe_board(url, timeout)
        r = requests.get(url, headers=UA, timeout=timeout)
        r.raise_for_status()
        return feedparser.parse(r.content).entries
    except Exception as e:                                   # noqa: BLE001
        print(f'  ! 실패 {url} — {e}', file=sys.stderr)
        return []


def parse_when(entry) -> datetime | None:
    for key in ('published_parsed', 'updated_parsed'):
        if getattr(entry, key, None):
            return datetime(*getattr(entry, key)[:6], tzinfo=timezone.utc).astimezone(KST)
    return None


def press_of(entry, url: str, fallback: str | None, domains: dict) -> str:
    src = getattr(entry, 'source', None)
    if src is not None and getattr(src, 'title', None):
        name = clean(src.title)
        if name:
            return re.sub(r'\s*\(.*\)$', '', name)
    host = urlparse(url).netloc.replace('www.', '')
    for dom, name in domains.items():
        if host.endswith(dom):
            return name
    return fallback or host


# ── 제목 유사도로 같은 사안 묶기 ─────────────────────────────
def shingles(title: str) -> set[str]:
    title = re.sub(r'\s+-\s+[^-]+$', '', title)          # 구글뉴스 제목 끝 ' - 언론사'는 비교에서 뺀다
    s = re.sub(r'[^가-힣A-Za-z0-9]', '', title)
    return {s[i:i + 2] for i in range(len(s) - 1)} or {s}


def similar(a: str, b: str) -> float:
    x, y = shingles(a), shingles(b)
    return len(x & y) / len(x | y) if x | y else 0.0


JOSA = re.compile(r'(에게서|에서는|으로는|에게|에서|으로|부터|까지|처럼|보다|라는|이라는|과의|와의|하는|한다|했다|된다|됐다|에는|에도|의|에|을|를|이|가|은|는|과|와|로|도|만)$')


def words(title: str) -> set[str]:
    """제목의 한글 낱말 (조사를 떼고 두 글자 이상)."""
    t = re.sub(r'\s+-\s+[^-]+$', '', title)
    out = set()
    for w in re.findall(r'[가-힣]{2,}', t):
        w2 = JOSA.sub('', w)
        out.add(w2 if len(w2) >= 2 else w)
    return out


class RareWords:
    """지난 지면 전체(search.json)에 거의 나온 적 없는 낱말 = 그날 사안의 이름표 (예: '호산', '해봄길').
    두 기사가 이런 낱말을 함께 담고 제목도 어느 정도(0.25) 비슷하면 같은 사안으로 묶는다 (v2.3.3)."""
    def __init__(self, titles: list[str], max_df: int = 3):
        self.df: dict[str, int] = {}
        for t in titles:
            for w in words(t):
                self.df[w] = self.df.get(w, 0) + 1
        self.max_df = max_df

    def rare(self, title: str) -> set[str]:
        return {w for w in words(title) if self.df.get(w, 0) <= self.max_df}

    def same(self, a: str, b: str) -> bool:
        if similar(a, b) < 0.25:
            return False
        bb = re.sub(r'[^가-힣]', '', b)
        aa = re.sub(r'[^가-힣]', '', a)
        return any(w in bb for w in self.rare(a)) or any(w in aa for w in self.rare(b))


def cluster(items: list[dict], threshold: float, priority: list[str], same=None) -> list[dict]:
    """같은 사안을 묶어 대표 1건 + related[]로 접는다. same(a, b)를 주면 그 기준으로도 묶는다."""
    groups: list[list[dict]] = []
    for it in items:
        for g in groups:
            if similar(it['title'], g[0]['title']) >= threshold or \
                    (same and any(same(it['title'], o['title']) for o in g)):
                g.append(it)
                break
        else:
            groups.append([it])

    rank = {p: i for i, p in enumerate(priority)}
    out = []
    for g in groups:
        g.sort(key=lambda x: (rank.get(x['press'], 99), x['title']))
        lead = dict(g[0])
        others, seen = [], {lead['press']}
        for o in g[1:]:
            if o['press'] not in seen:
                others.append(o['press'])
                seen.add(o['press'])
        lead['related'] = others
        out.append(lead)
    return out


# ── 분류 ────────────────────────────────────────────────────
class Classifier:
    def __init__(self, rules: dict, local_presses: set[str], planned: dict):
        self.r = rules
        self.local = local_presses
        self.planned = planned                       # 기획지면 이름 → 언론사
        self.tag_re = re.compile(r'^\[([^\]]{1,16})\]')
        # AX·AI 판정어. 영문 약어(AI·AX…)는 앞뒤가 영문자가 아닐 때만 인정
        words = rules.get('AX어') or []
        latin = [w for w in words if re.fullmatch(r'[A-Za-z]+', w)]
        hangul = [w for w in words if w not in latin]
        pats = [rf'(?<![A-Za-z]){re.escape(w)}(?![A-Za-z])' for w in latin]
        pats += [re.escape(w) for w in hangul]
        self.ax_re = re.compile('|'.join(pats)) if pats else None
        # 교육행정·인사: 낱말 하나가 아니라 표현(정규식)으로 판정한다
        self.admin_re = self._any(rules.get('교육행정어'))
        self.hr_re = self._any(rules.get('인사표현'))
        self.council_re = self._any(rules.get('의회어'))
        self.other_re = self._any(rules.get('타지역'))

    @staticmethod
    def _any(pats):
        return re.compile('|'.join(f'(?:{p})' for p in pats)) if pats else None

    @staticmethod
    def bare(t: str) -> str:
        """판정용 제목: 구글뉴스 제목 끝 ' - 언론사'를 뗀다 ('월드장애인사랑뉴스'가 '인사'로 걸리지 않게)."""
        return re.sub(r'\s+-\s+[^-]+$', '', t)

    # 'OO초·OO중·OO고' 줄임말도 학교로 본다. 다만 '앞두고·숨지고·업무보고·단독사고·검토중·최초' 같은
    # 동사·낱말 끝은 학교가 아니다 (v2.3.3: '안성재…앞두고 복귀', '터널서 단독사고'가 학교 소식으로 들어오던 것)
    SCHOOL = re.compile(r'[가-힣]{2,6}(?:초등학교|중학교|고등학교|유치원|초교|여고|여중'
                        r'|(?<![최연월애기])초(?![등가-힣])'
                        r'|(?<![토행의비사상작존집])중(?![가-힣])'
                        r'|(?<![지두하되받보있없라다않넣놓쓰오가타알살열맡찾히이기우내사면해했됐왔갔렸웠졌봤냈켰섰났겠쳤셨였먹창])고(?![등가-힣]))')

    def is_edu(self, t: str) -> bool:
        return any(w in t for w in self.r['교육어']) or bool(self.SCHOOL.search(t))

    LONE_DOE = re.compile(r'(?<![가-힣])도교육청')       # '충남도교육청'이 아닌 그냥 '도교육청'

    def is_gyeonggi(self, t: str) -> bool:
        # 다른 시도 표시(전남광주·부산·함평…)가 있고 '경기'가 없으면 경기 기사가 아니다
        if self.other_re and self.other_re.search(t) and '경기' not in t:
            return False
        for w in self.r.get('경기지역_예외', []):          # '안성재'(사람 이름)의 '안성' 같은 것
            t = t.replace(w, ' ')
        return (any(w in t for w in self.r['경기지역'])
                or bool(self.LONE_DOE.search(t)))

    def section(self, it: dict) -> str | None:
        t = self.bare(it['title'])

        # 1) 기획 지면 — 지면 브랜드명이 제목 앞에 붙는 신문이 있다
        for brand, press in self.planned.items():
            if t.startswith(f'[{brand}]') and it['press'] == press:
                return f'[기획기사] {brand}'

        # 2) 사설·칼럼 — 오피니언 피드 출신이거나 대괄호 태그가 붙은 글
        m = self.tag_re.match(t)
        if it.get('from_opinion') or (m and any(
                tag in m.group(1) for tag in self.r['칼럼태그'])):
            return S_OPINION if self.is_edu(t) else None

        if not self.is_edu(t):
            return None

        doe = (any(w in t for w in
                   ('경기도교육청', '경기교육청', '경기교육감', '경기도교육감',
                    '안민석', '경기교육 대전환', '경기교육'))
               or bool(self.LONE_DOE.search(t)))
        gy = self.is_gyeonggi(t) or doe
        critical = gy and any(w in t for w in self.r['문제제기'])
        council = bool(self.council_re and self.council_re.search(t))

        # 3) 인사·교육행정 — 경기 사안이면서 비판 기사도, 도의회·의원 기사도 아닐 때
        if gy and not critical and not council:
            if self.hr_re and self.hr_re.search(t):
                return S_HR
            if self.admin_re and self.admin_re.search(t):
                return S_ADMIN

        # 4) 경기교육 AX·AI — 경기 교육 사안 중 AI·디지털 전환 기사
        if gy and self.ax_re and self.ax_re.search(t):
            return S_AX

        # 5) 비판·문제제기 (경기 사안일 때만)
        if critical:
            return S_ODD

        if not gy:
            return S_FIELD

        # 6) 지원청 소식은 본청보다 먼저 걸러낸다
        if '교육지원청' in t:
            return S_LOCAL

        # 7) 본청 정책 — 도교육청·교육감이 주어인 기사
        if doe:
            return S_DOE

        # 8) 지역지가 쓴 경기 지역 학교 소식
        if gy and (it['press'] in self.local or self.SCHOOL.search(t)):
            return S_LOCAL

        # 9) 그 밖의 경기 교육 사안
        if gy:
            return S_DOE

        # 10) 전국 단위 교육 이슈
        return S_FIELD

# ── 주요언론 헤드라인 (9개 종합지 1면 머릿기사) ─────────────────
FRONT_URL = 'https://media.naver.com/press/{oid}/newspaper?date={ymd}'
FRONT_PAGE = re.compile(
    r'<em>(?:A)?1</em>면</span></h3>\s*<ul class="newspaper_article_lst">(.*?)</ul>', re.S)
FRONT_ITEM = re.compile(r'<a[^>]*href="([^"]+)".*?<strong>(.*?)</strong>', re.S)


def front_page(oid: str, day) -> list[tuple[str, str]]:
    """네이버 '신문보기'에서 그날 지면 1면 기사 목록 (제목, 주소)을 지면 순서대로."""
    try:
        r = requests.get(FRONT_URL.format(oid=oid, ymd=f'{day:%Y%m%d}'), headers=UA, timeout=20)
        r.raise_for_status()
    except Exception as e:                                   # noqa: BLE001
        print(f'  ! 실패 1면 {oid} — {e}', file=sys.stderr)
        return []
    m = FRONT_PAGE.search(r.text)
    if not m:
        return []
    return [(clean(t), u) for u, t in FRONT_ITEM.findall(m.group(1)) if clean(t)]


def headlines(day, conf) -> list[dict]:
    """9개 종합지의 그날 1면 머릿기사(각 사의 간판 기사)를 모은다.

    네이버 '신문보기'가 신문 지면을 면별로 공개하고, 1면의 첫 기사가 머릿기사다.
    지면 날짜로 묻기 때문에 지난 날짜도 같은 방법으로 다시 만들 수 있다.
    [알립니다]·[사고] 같은 공지는 건너뛴다.
    overrides/<날짜>.json 에 손으로 적어두면 그쪽이 우선한다.
    """
    skip = re.compile(conf['헤드라인']['건너뛸_제목'])

    def pick(name_v):
        name, v = name_v
        if not v.get('네이버'):
            return None
        for title, url in front_page(v['네이버'], day):
            if not skip.search(title):
                return {'press': f'{name}(서울)', 'title': title, 'url': url, 'approx': False}
        return None

    with ThreadPoolExecutor(max_workers=9) as pool:
        got = list(pool.map(pick, conf['종합지'].items()))
    items = [g for g in got if g]

    ov = ROOT / 'overrides' / f"{day:%Y-%m-%d}.json"
    if ov.exists():
        manual = json.loads(ov.read_text(encoding='utf-8'))
        by_press = {i['press']: i for i in items}
        for m in manual:
            m.setdefault('press', '')
            m['approx'] = False
            by_press[m['press']] = m
        items = list(by_press.values())

    order = list(conf['종합지'])
    items.sort(key=lambda i: order.index(i['press'].replace('(서울)', ''))
               if i['press'].replace('(서울)', '') in order else 99)
    return items


def recent_titles(day, section: str, n: int) -> list[str]:
    """발행일 직전 n개 지면에서 그 섹션에 실렸던 제목 (' - 언론사' 뗀 것)."""
    prev = [f for f in sorted(DATA.glob('20*.json')) if f.stem < f'{day:%Y-%m-%d}'][-n:]
    out = []
    for f in prev:
        for sec in json.loads(f.read_text(encoding='utf-8'))['sections']:
            if sec['name'] == section:
                out += [Classifier.bare(i['title']) for i in sec['items']]
    return out


HR_NOUNS = ('교육장', '합격자', '승진', '교장', '교감', '전보', '임용', '정기인사', '인사')


def kor_num(title: str) -> str:
    """'1,633명'·'1천633명'·'1천 명'·'2만3천' 같은 표기를 아라비아 숫자로 맞춘다."""
    t = title.replace(',', '')
    t = re.sub(r'(\d+)\s?만\s?(\d+)\s?천\s?(\d{1,3})?',
               lambda m: str(int(m[1]) * 10000 + int(m[2]) * 1000 + int(m[3] or 0)), t)
    t = re.sub(r'(\d+)\s?만\s?(\d{1,4})?', lambda m: str(int(m[1]) * 10000 + int(m[2] or 0)), t)
    t = re.sub(r'(\d+)\s?천\s?(\d{1,3})?', lambda m: str(int(m[1]) * 1000 + int(m[2] or 0)), t)
    return t


def hr_numbers(title: str, small=False) -> set[str]:
    """인사 기사 제목의 인원·숫자. 연도(19xx·20xx)와 날짜(N년·N월·N일)는 뺀다.
    small=False면 세 자리 이상만 (그것만으로 같은 사안이라 볼 만한 숫자)."""
    t = re.sub(r'\d+\s?(년|월|일)', ' ', kor_num(title))
    nums = re.findall(r'\d+', t)
    return {n for n in nums if not re.fullmatch(r'(19|20)\d\d', n) and (small or len(n) >= 3)}


def hr_keys(title: str) -> set[tuple[str, str]]:
    """(인사 낱말, 숫자) 짝. 예: '교육장 7명' → ('교육장','7'). 작은 숫자는 낱말과 함께일 때만 사안 표시로 쓴다."""
    nums = hr_numbers(title, small=True)
    return {(w, n) for w in HR_NOUNS if w in title for n in nums}


def same_story_hr(a: str, b: str) -> bool:
    """두 인사 기사가 같은 사안인가: 제목이 비슷하거나(0.6), 세 자리 이상 같은 숫자(1,633명·564명)를 담았거나,
    같은 인사 낱말+숫자(교육장 7명·합격자 14명)를 함께 담았거나 (v2.3.1, v2.3.2)."""
    if similar(a, b) >= 0.6:
        return True
    big = hr_numbers(a)
    return bool((big and big & hr_numbers(b)) or (hr_keys(a) & hr_keys(b)))


def same_hr(title: str, shown: list[str]) -> bool:
    """직전 지면 인사 기사와 같은 사안이면 다시 싣지 않는다."""
    return any(same_story_hr(title, t) for t in shown)


# ── 수집 ────────────────────────────────────────────────────
def collect(day: datetime, conf: dict) -> dict:
    pub = conf['발행']
    rules = conf['분류']
    local_cfg, nat_cfg = conf['지역지'], conf['종합지']

    back = pub['주말_소급일수'] if day.weekday() == 0 else pub['평일_소급일수']
    lo = (day - timedelta(days=back)).replace(hour=0, minute=0, second=0, microsecond=0)
    hi = day.replace(hour=23, minute=59)
    # 인사 섹션만 더 길게 본다 (인사 기사는 매일 있지 않다)
    lo_hr = (day - timedelta(days=pub.get('인사_소급일수', back))).replace(
        hour=0, minute=0, second=0, microsecond=0)
    lo_any = min(lo, lo_hr)

    domains = {v['도메인']: k for k, v in local_cfg.items()}
    domains |= {v['도메인']: k for k, v in nat_cfg.items()}
    local_presses = set(local_cfg)
    planned = {b: name for name, v in local_cfg.items() for b in v.get('기획지면', [])}

    jobs = []                                    # (url, 언론사, 오피니언여부)
    tmpl = conf['구글뉴스']['틀']
    for name, v in local_cfg.items():
        for kind, url in v.get('피드', {}).items():
            # RSS를 없앤 신문은 '구글뉴스:검색어'로 구글뉴스에서 그 신문 기사만 받는다
            urls = ([tmpl.format(q=quote(q.strip())) for q in url.split(':', 1)[1].split('|')]
                    if url.startswith('구글뉴스:') else [url])
            # 구글뉴스로 받은 '오피니언'은 일반 기사가 섞여 오므로 제목의 [사설]·[칼럼] 표시로만 가른다
            jobs += [(u, name, kind == '오피니언' and not url.startswith('구글뉴스:')) for u in urls]
    for name, v in nat_cfg.items():
        if v.get('오피니언'):
            url = v['오피니언']
            if url.startswith('구글뉴스:'):         # RSS 없는 신문: 제목 표시로만 사설 분류
                jobs += [(tmpl.format(q=quote(q.strip())), name, False)
                         for q in url.split(':', 1)[1].split('|')]
            else:
                jobs.append((url, name, True))
    for queries in conf['구글뉴스']['질의'].values():
        for q in queries:
            jobs.append((tmpl.format(q=quote(q)), None, False))
    for name, url in (conf.get('보도자료') or {}).items():
        jobs.append((url, name, False))

    print(f'· 피드 {len(jobs)}개 수집 ({lo:%m/%d} ~ {hi:%m/%d})')
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda j: (j, fetch(j[0])), jobs))

    seen, pool_items = set(), []
    for (url, press_hint, is_op), entries in results:
        for e in entries:
            title = clean(getattr(e, 'title', ''))
            link = getattr(e, 'link', '')
            when = parse_when(e)
            if not title or not link or not when:
                continue
            if not (lo_any <= when <= hi):
                continue
            key = re.sub(r'[^가-힣A-Za-z0-9]', '', title)[:40]
            if key in seen:
                continue
            seen.add(key)
            pool_items.append({
                'title': title,
                'url': link,
                'date': when.strftime('%Y-%m-%d'),
                'press': press_of(e, link, press_hint, domains),
                'from_opinion': is_op,
                'related': [],
                'old': when < lo,                # 인사 섹션에만 쓸 수 있는 기사
            })
    print(f'· 원본 {len(pool_items)}건 확보')

    clf = Classifier(rules, local_presses, planned)
    import qa                                        # 발행 전 점검 (v2.4)
    gate, dropped = qa.Gate(rules, clf), []
    shown_hr = recent_titles(day, S_HR, pub.get('인사_소급일수', back))
    buckets: dict[str, list[dict]] = {}
    for it in pool_items:
        sec = clf.section(it)
        if not sec:
            continue
        if sec != S_OPINION and (why := gate.drop(it['title'])):
            if not it['old']:
                dropped.append({'section': sec, 'title': it['title'], 'why': why})
            continue                                 # 오분류가 거의 확실한 기사 (사고·연예 기사 등)
        if it.pop('old') and sec != S_HR:
            continue
        if sec == S_HR and same_hr(clf.bare(it['title']), shown_hr):
            continue                                 # 직전 지면에 이미 실린 인사 기사 (같은 사안 포함)
        buckets.setdefault(sec, []).append(it)

    # 같은 사안 묶기에 쓸 '드문 낱말' 사전: 지난 지면 제목 전체 (오늘 날짜는 빼고)
    try:
        past = [r[2] for r in json.loads((DATA / 'search.json').read_text(encoding='utf-8'))
                if r[0] != f'{day:%Y-%m-%d}']
    except Exception:
        past = []
    rare = RareWords(past)

    sections = []
    caps = rules['최대건수']
    hl = headlines(day, conf)
    if hl:
        sections.append({'name': HEADLINE, 'note': None, 'items': hl})
    for name in ORDER[1:] + sorted(k for k in buckets if k.startswith('[기획')):
        items = buckets.get(name)
        if not items:
            continue
        th = (rules.get('섹션별_묶음_유사도') or {}).get(name, rules['묶음_유사도'])
        if name == S_HR:                             # 인사는 같은 숫자 사안도 한 건으로
            same = lambda x, y: same_story_hr(x, y) or rare.same(x, y)
        elif name == S_OPINION:                      # 사설·칼럼은 신문마다 다른 글이라 낱말로 묶지 않음
            same = None
        else:
            same = rare.same
        items = cluster(items, th, rules['대표우선순위'], same)
        items.sort(key=lambda x: (-len(x['related']), x['date']), reverse=False)
        cap = caps.get(name)
        if cap:
            items = items[:cap]
        for it in items:
            it.pop('from_opinion', None)
            it.pop('plan_brand', None)
        note = None
        if name.startswith('[기획'):
            brand = name.replace('[기획기사] ', '')
            press = planned.get(brand, '')
            note = f'{press} {"월화수목금"[day.weekday()] if day.weekday() < 5 else ""}요판 교육전문 섹션'
        sections.append({'name': name, 'note': note, 'items': items})

    issue = {'issue': day.strftime('%Y-%m-%d'),
             'built_at': datetime.now(KST).isoformat(timespec='seconds'),
             'sections': sections}
    try:                                             # 점검이 실패해도 발행은 계속
        rep = qa.review(issue, rules, clf, rare, dropped)
        print(f"· 발행 전 점검: 자동으로 뺀 기사 {len(dropped)}건, 기록 {len(rep['findings'])}건")
        issue['_qa'] = rep
    except Exception as e:                           # noqa: BLE001
        print(f'! 발행 전 점검 생략: {e}', file=sys.stderr)
    return issue


def save_index():
    """발행본 전체로 index.json(날짜 목록)·search.json(검색용)을 다시 쓴다."""
    index, flat = [], []
    for f in sorted(DATA.glob('20*.json'), reverse=True):
        one = json.loads(f.read_text(encoding='utf-8'))
        index.append({'issue': one['issue'],
                      'n': sum(len(s['items']) for s in one['sections'])})
        for sec in one['sections']:
            for it in sec['items']:
                flat.append([one['issue'], sec['name'], it['title'],
                             it.get('press', ''), it.get('date', ''), it.get('url', '')])
    (DATA / 'index.json').write_text(json.dumps(index, ensure_ascii=False), encoding='utf-8')
    (DATA / 'search.json').write_text(json.dumps(flat, ensure_ascii=False), encoding='utf-8')
    return index, flat


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date')
    ap.add_argument('--dry', action='store_true')
    a = ap.parse_args()

    day = (datetime.strptime(a.date, '%Y-%m-%d').replace(tzinfo=KST)
           if a.date else datetime.now(KST))
    conf = cfg()
    issue = collect(day, conf)
    try:                                   # 브리핑이 실패해도 발행은 계속
        import briefing
        b = briefing.make(issue, conf)
        if b:
            issue['briefing'] = b
    except Exception as e:
        print(f'! 브리핑 생략: {e}', file=sys.stderr)

    total = sum(len(s['items']) for s in issue['sections'])
    for s in issue['sections']:
        print(f"  {s['name']:22s} {len(s['items']):3d}건")
    print(f'· 합계 {total}건')

    if total < 10:
        print('! 수집량이 비정상적으로 적습니다. python discover.py 로 피드를 점검하세요.',
              file=sys.stderr)

    if a.dry:
        print(json.dumps(issue, ensure_ascii=False, indent=1)[:3000])
        return

    DATA.mkdir(parents=True, exist_ok=True)
    rep = issue.pop('_qa', None)
    if rep:
        import qa
        qa.save(rep)
    (DATA / f"{issue['issue']}.json").write_text(
        json.dumps(issue, ensure_ascii=False, indent=1), encoding='utf-8')

    index, flat = save_index()
    print(f"· 저장 docs/data/{issue['issue']}.json  (누적 {len(index)}일 / {len(flat)}건)")

    try:                                   # 지원청별 모음이 실패해도 발행은 계속
        import offices
        offices.update(day, conf, issue)
    except Exception as e:
        print(f'! 지원청별 모음 생략: {e}', file=sys.stderr)


if __name__ == '__main__':
    main()
