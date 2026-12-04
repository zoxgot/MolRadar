"""Регрессии перед демонстрацией: парсеры, единая карточка, реальный Excel и native save."""
import base64
import io
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest
from molradar.app.server import Store
from molradar.app.desktop import DownloadAPI
from molradar.model import Molecule
from molradar.parsing import _registration_and_stage, application_filed
from molradar.screening import parse_orr, clinical_score
from molradar.pipeline import run_radar
from molradar.serialize import result_to_dict
from molradar.summary import primary_result, candidate_summary

EX = Path(__file__).parent.parent / 'examples' / '2' / 'клиника_НМРЛ_10_молекул.xlsx'

@pytest.mark.parametrize('text,value', [
    ('ORR 85%', [85]), ('ORR: 85%', [85]), ('ORR = 85%', [85]),
    ('ORR (overall response rate) 85%', [85]), ('ORR (objective response rate): 85%', [85]),
    ('ORR (95% CI): 85%', [85]), ('ORR (пояснение) составил 85%', [85]),
    ('ORR 85,5%', [85.5]), ('orr (n=30): 85.5%', [85.5]),
    ('ORR 0%', [0]), ('ORR (95% CI 60–80%)', []), ('ORR 95% CI 60–90%', []),
    ('ORR 60–80%', []), ('ORR: n=200; DCR 90%', []), ('ORR (n=85); PFS 90%', []),
    ('ORR 101%', []), ('ORR (n=30) 85% (95% CI 70–90%); ORR 50%', [85, 50]),
    ('xORR 85%', []), ('ORR неизвестен', []),
])
def test_orr_values(text,value):
    assert parse_orr(text) == value


def test_effect_regression_missing_and_zero():
    m = Molecule('demo','Регрессионный пример',raw={'efficacy':'ORR (objective response rate): 85%'},trials=[{'n':'120','design':'однорукавное'}])
    assert clinical_score(m).scores['effect'] == .67
    m.raw['efficacy'] = 'ORR (95% CI 60–80%); N=85'
    assert clinical_score(m).scores['effect'] is None
    m.raw['efficacy'] = 'ORR 0%'
    assert clinical_score(m).scores['effect'] == 0


@pytest.mark.parametrize('text', [
    'NDA submitted', 'BLA submitted', 'NDA filed', 'BLA filing completed',
    'New Drug Application submitted', 'Biologics License Application submitted',
    'NDA was submitted to FDA in 2026', 'FDA: NDA filed 2026', 'filed an NDA',
    'заявка принята FDA, дата решения 27.02.2027', 'заявка на 1 линию подана в ноябре 2026',
])
def test_application_filing_positive(text):
    assert application_filed(text)
    m=Molecule('x','x',raw={'world_status':text})
    _registration_and_stage(m)
    assert m.stage == 'Подана заявка'


@pytest.mark.parametrize('text', [
    'standard', 'standard treatment', 'standard of care', 'bladder cancer', 'randomized',
    'NDA not submitted', 'NDA was not submitted', 'planned NDA submission', 'preparing a BLA',
    'NDA', 'BLA', 'NDA will be submitted in 2027', 'not yet filed NDA',
    'FDA decision expected 2027', 'NDA planned for 2027 FDA', 'заявка не подана',
    'планируется подать заявку', 'не подана заявка', 'FDA approval expected 2027',
])
def test_application_filing_negative(text):
    assert not application_filed(text)
    m=Molecule('x','x',raw={'world_status':text, 'indication':'III фаза'})
    _registration_and_stage(m)
    assert m.stage == 'III фаза'


def test_application_approval_not_filing():
    m=Molecule('x','x',raw={'world_status':'FDA approved NDA in 2026'})
    _registration_and_stage(m)
    assert m.stage == 'Зарегистрирован'


@pytest.fixture(scope='module')
def result():
    return run_radar([str(EX)], simulations=100)


def test_summary_values_and_safe_selection(result):
    p=primary_result(result)
    card=candidate_summary(p)
    b=p.econ.base['paths'][p.econ.path]
    assert card['name']==p.mol.name
    assert card['kpis'][0]['value']==pytest.approx(sum(p.econ.base['rev_year'])*b['price_ratio'],abs=1e-6)
    assert card['kpis'][1]['value']==pytest.approx(p.econ.base['treated_per_year'],abs=1e-6)
    assert sum(y['revenue_mln'] for y in card['projection'])==pytest.approx(card['kpis'][0]['value'],abs=3e-6)
    assert card['finalist']==p.finalist
    d=result_to_dict(result)
    assert d['primary_candidate_key']==p.mol.key
    assert next(m for m in d['molecules'] if m['key']==p.mol.key)['summary']==card
    assert primary_result(SimpleNamespace(finalists=[],results=[SimpleNamespace(econ=None)])) is None


def test_unknown_substance_not_zero(result):
    r=primary_result(result)
    old=r.econ_inputs.dose_mg_per_day
    try:
        r.econ_inputs.dose_mg_per_day=None
        card=candidate_summary(r)
        assert card['kpis'][2]['value'] is None
        assert all(y['api_kg'] is None for y in card['projection'])
    finally:
        r.econ_inputs.dose_mg_per_day=old


def test_excel_selection_and_native_save(tmp_path):
    store=Store(tmp_path/'reports')
    meta=store.analyze({'files':[{'name':EX.name,'data':base64.b64encode(EX.read_bytes()).decode()}]})
    rid=meta['id']; data=store.get(rid)
    key=data['primary_candidate_key']
    other=next(m for m in data['molecules'] if m['key']!=key)
    original=(store.root/rid/'радар.xlsx').read_bytes()
    body=store.export_excel(rid,'radar',other['key'])
    wb=openpyxl.load_workbook(io.BytesIO(body),data_only=True)
    assert wb.sheetnames[:2]==['Карточка препарата','Выбранный кандидат']
    assert wb.worksheets[1]['A2'].value==other['name']
    primary=next(m for m in data['molecules'] if m['key']==key)
    assert wb.worksheets[0]['A2'].value==primary['name']
    assert {'Рейтинг','Экономика','Клинический балл','Допущения'} <= set(wb.sheetnames)
    assert any(isinstance(c.value,(float,int)) for c in wb.worksheets[0]['C'])
    assert original==(store.root/rid/'радар.xlsx').read_bytes()
    with pytest.raises(ValueError):
        store.export_excel(rid,'radar','не существует')
    with pytest.raises(FileNotFoundError):
        store.export_excel('../invalid','radar')
    api=DownloadAPI(store, SimpleNamespace(FileDialog=SimpleNamespace(SAVE=30)))
    target=tmp_path/'карточка'
    api._window=SimpleNamespace(create_file_dialog=lambda *a,**k: (str(target),))
    ans=api.save_excel(rid,'radar',other['key'])
    assert ans['ok'] and Path(ans['path']).read_bytes()[:2]==b'PK'
    assert openpyxl.load_workbook(ans['path']).sheetnames[1]=='Выбранный кандидат'
    api._window=SimpleNamespace(create_file_dialog=lambda *a,**k: None)
    assert api.save_excel(rid)['cancelled']
