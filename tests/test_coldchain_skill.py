"""Tests de ColdChainThermalDriftSkill (J5, membre B). Lancer : python -m pytest tests -v"""
from datetime import datetime, timedelta, timezone

from skills.coldchain_thermal_drift import ColdChainThermalDriftSkill

START = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
skill = ColdChainThermalDriftSkill()


def series(values, step_min=5):
    """Lectures espacées de step_min minutes, la première à START."""
    return [{"timestamp": (START + timedelta(minutes=step_min * i)).isoformat(), "value": v}
            for i, v in enumerate(values)]


def test_frigo_normal_est_ok():
    r = skill.run({"readings": series([4.8, 5.0, 5.1, 4.9, 5.0, 5.2, 5.1, 5.0]), "node_code": "TUN-HOP-01"})
    assert r["ok"] is True and r["status"] == "OK"
    assert r["excursion_minutes"] == 0.0 and r["reasons"] == []
    assert r["node_code"] == "TUN-HOP-01"


def test_plus_de_30_min_au_dessus_de_la_limite_est_critical():
    values = [5.0] * 4 + [9.5] * 10 + [5.0] * 2        # 10 lectures de 5 min : 45 min
    lectures = series(values)
    lectures.reverse()                                   # l'ordre d'arrivée ne doit pas compter
    r = skill.run({"readings": lectures})
    assert r["status"] == "CRITICAL" and r["reasons"] == ["EXCURSION_OVER_30_MIN"]
    assert r["excursion_minutes"] == 45.0 and r["max_temp"] == 9.5
    assert r["ongoing"] is False                         # la température est revenue à 5 °C


def test_exactement_30_min_n_est_pas_critical():
    r = skill.run({"readings": series([5.0] * 4 + [9.5] * 7 + [5.0] * 2)})   # 7 lectures = 30 min
    assert r["excursion_minutes"] == 30.0
    assert r["status"] == "WARNING"                      # règle : « plus de 30 minutes »


def test_derive_lente_sous_la_limite_donne_warning():
    values = [5.0] * 12 + [5.0 + 0.4 * k for k in range(1, 8)]   # monte jusqu'à 7.8 °C, reste < 8.5
    r = skill.run({"readings": series(values)})
    assert r["status"] == "WARNING" and r["reasons"] == ["RISING_NEAR_LIMIT"]
    assert r["excursion_minutes"] == 0.0 and r["max_temp"] < 8.5
    assert r["slope_30m"] >= 0.5


def test_refroidissement_apres_pic_chaud_est_ok():
    values = [5.0] * 6 + [8.0, 7.6, 7.0, 6.4, 5.8, 5.2, 5.0, 5.0]   # redescend, jamais > 8.5
    r = skill.run({"readings": series(values)})
    assert r["status"] == "OK" and r["slope_30m"] < 0


def test_entree_inutilisable_renvoie_une_erreur_sans_planter():
    assert skill.run({}) == {"ok": False, "reasons": ["MISSING_READINGS"]}
    assert skill.run({"readings": series([5.0])}) == {"ok": False, "reasons": ["NOT_ENOUGH_READINGS"]}
    mauvaise = series([5.0, 5.1]) + [{"timestamp": "pas une date", "value": 5.0}]
    assert skill.run({"readings": mauvaise}) == {"ok": False, "reasons": ["INVALID_READING"]}
    assert skill.run({"readings": series([5.0, "abc"])})["reasons"] == ["INVALID_READING"]
