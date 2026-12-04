"""Экономическое ядро должно воспроизводить опубликованные цифры радара v2/v3
(v3_base_vs_v2.csv и v3_monte_carlo.csv из архива economic_radar_v3)."""
import pytest

from molradar.assumptions import builtin
from molradar.economics import EconInputs, compute, monte_carlo, scenario_values
from molradar.model import Molecule
from molradar.parsing import STAGE_BY_NAME
from molradar.pipeline import MoleculeResult, _econ_inputs
from molradar.screening import Screen

MOLS = ["zongertinib", "sunvozertinib", "taletrectinib"]
V2_BASE = {"zongertinib": -5.0619, "sunvozertinib": -2.7097, "taletrectinib": 6.8879}
V3_BASE = {"zongertinib": -8.1241, "sunvozertinib": -6.5779, "taletrectinib": -0.0498}
V3_PATH = {"zongertinib": "Лицензирование", "sunvozertinib": "Лицензирование", "taletrectinib": "Лицензирование"}
V3_MC = {  # mean, median, p10, p90, P(>0)
    "zongertinib": (-2.7569, -4.3392, -9.3285, 5.9162, 0.2572),
    "sunvozertinib": (-4.7013, -5.5945, -9.4869, 1.0792, 0.1364),
    "taletrectinib": (3.9119, 2.3037, -4.7773, 14.8357, 0.6304),
}


def _inputs(key, ramp):
    a = builtin("радар v3")  # исходные пути радара v3: ядро должно повторять его цифры
    mol = Molecule(key=key, name=key, stage="Зарегистрирован", rf_patent_found=False, population="НМРЛ")
    r = MoleculeResult(mol=mol, screen=Screen("В расчёт", ""), clinical=None)
    inp = _econ_inputs(r, a)
    assert not r.missing, r.missing
    inp.ramp = ramp
    return inp


@pytest.mark.parametrize("key", MOLS)
def test_v2_base_without_ramp(key):
    out = compute(scenario_values(_inputs(key, [1.0] * 5).params, "base"), _inputs(key, [1.0] * 5))
    assert out["best_rnpv"] == pytest.approx(V2_BASE[key], abs=1e-4)


@pytest.mark.parametrize("key", MOLS)
def test_v3_base_with_ramp(key):
    inp = _inputs(key, [0.25, 0.5, 0.75, 0.9, 1.0])
    out = compute(scenario_values(inp.params, "base"), inp)
    assert out["best_rnpv"] == pytest.approx(V3_BASE[key], abs=1e-4)
    assert out["best_path"] == V3_PATH[key]


@pytest.mark.parametrize("i,key", list(enumerate(MOLS)))
def test_v3_monte_carlo_exact(i, key):
    inp = _inputs(key, [0.25, 0.5, 0.75, 0.9, 1.0])
    mc = monte_carlo(inp, 5000, 20261128 + i)["per_simulation_best"]
    mean, median, p10, p90, prob = V3_MC[key]
    assert mc["mean"] == pytest.approx(mean, abs=1e-4)
    assert mc["median"] == pytest.approx(median, abs=1e-4)
    assert mc["p10"] == pytest.approx(p10, abs=1e-4)
    assert mc["p90"] == pytest.approx(p90, abs=1e-4)
    assert mc["prob_positive"] == pytest.approx(prob, abs=1e-4)
