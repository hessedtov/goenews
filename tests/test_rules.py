"""되돌림 시험 (v2.4): tests/cases.yml 의 기사들이 늘 같은 결과를 내는지 본다.

실행: python -m pytest -q tests
"""
import json, sys
from pathlib import Path

import pytest, yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import collect, qa  # noqa: E402

CASES = yaml.safe_load((ROOT / 'tests' / 'cases.yml').read_text(encoding='utf-8'))
CONF = collect.cfg()
RULES = CONF['분류']
CLF = collect.Classifier(RULES, set(CONF['지역지']), {})
GATE = qa.Gate(RULES, CLF)
# 드문 낱말 사전은 시험 기사들이 나온 날(2026-12-28) 전까지의 지면으로 고정
PAST = [r[2] for r in json.loads((ROOT / 'docs/data/search.json').read_text(encoding='utf-8'))
        if r[0] < '2026-12-28']
RARE = collect.RareWords(PAST)


def placed(title):
    """지면에 실리는 섹션 (분류 + 발행 전 자동 빼기). 실리지 않으면 None."""
    it = {'title': title, 'press': title.rsplit(' - ', 1)[-1]}
    sec = CLF.section(it)
    if sec and sec != collect.S_OPINION and GATE.drop(title):
        return None
    return sec


def grouped(sec, a, b):
    th = (RULES.get('섹션별_묶음_유사도') or {}).get(sec, RULES['묶음_유사도'])
    if sec == collect.S_HR:
        same = lambda x, y: collect.same_story_hr(x, y) or RARE.same(x, y)
    elif sec == collect.S_OPINION:
        same = None
    else:
        same = RARE.same
    out = collect.cluster([{'title': a, 'press': 'A', 'date': ''},
                           {'title': b, 'press': 'B', 'date': ''}], th, [], same)
    return len(out) == 1


@pytest.mark.parametrize('title', CASES['빠져야'])
def test_out(title):
    assert placed(title) is None


@pytest.mark.parametrize('case', CASES['실려야'], ids=lambda c: c['제목'][:20])
def test_in(case):
    got = placed(case['제목'])
    assert got is not None
    if case.get('섹션'):
        assert got == case['섹션']


@pytest.mark.parametrize('sec,a,b', CASES['묶여야'])
def test_grouped(sec, a, b):
    assert grouped(sec, a, b)


@pytest.mark.parametrize('sec,a,b', CASES['따로'])
def test_apart(sec, a, b):
    assert not grouped(sec, a, b)
