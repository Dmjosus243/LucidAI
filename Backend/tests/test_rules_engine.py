"""Cas de l'audit du 19/12/2026 : chacun échouait avec le moteur v1."""
import numpy as np
import pandas as pd

from engine.preprocessing import prepare_dataframe
from engine.rules_engine import AuditSettings, RulesEngine

S = AuditSettings(round_threshold=10000, round_multiple=1000, approval_threshold=5000,
                  split_window_days=7, valid_vat_rates=[0, 8, 16],
                  blacklist=["OFFSHORE CORP", "SOCIETE FANTOME"])


def run(raw: pd.DataFrame):
    p = prepare_dataframe(raw)
    a = RulesEngine.detect_anomalies(p.df, S)
    return p, a, RulesEngine.calculate_risk_score(a, len(p.df))


def types(anoms):
    return {a["type"] for a in anoms}


def test_tva_16_en_pourcentage_est_valide():
    _, a, score = run(pd.DataFrame({"amount": [1200, 3400, 560], "date": ["2026-01-01", "2026-01-02", "2026-01-03"],
                                    "vendor": list("ABC"), "tax_rate": [16, 16, 16]}))
    assert "TVA invalide" not in types(a) and score == 0


def test_tva_en_fraction_et_en_texte():
    _, a, _ = run(pd.DataFrame({"amount": [100, 200], "date": ["2026-01-01", "2026-01-02"],
                                "vendor": ["A", "B"], "tva": ["16 %", "18%"]}))
    bad = [x for x in a if x["type"] == "TVA invalide"]
    assert len(bad) == 1 and bad[0]["rows"] == [3]


def test_valeur_aberrante_detectee_dans_un_petit_fichier():
    _, a, score = run(pd.DataFrame({"amount": [100, 110, 95, 105, 98, 102, 99, 101, 97, 1_000_000],
                                    "date": [f"2026-01-{i + 1:02d}" for i in range(10)],
                                    "vendor": [f"V{i}" for i in range(10)]}))
    stat = [x for x in a if x["type"] == "Écart statistique"]
    assert len(stat) == 1 and stat[0]["rows"] == [11] and stat[0]["severity"] == "critical"
    assert score >= 50


def test_montants_au_format_francais_ne_plantent_pas():
    p, _, _ = run(pd.DataFrame({"amount": ["1 000,50", "2.300,00", "(500)", "1,234,567", "12 FC"],
                                "date": ["01/02/2026"] * 5, "vendor": list("ABCDE")}))
    assert p.df["amount"].tolist() == [1000.5, 2300.0, -500.0, 1234567.0, 12.0]
    assert p.df["date"].iloc[0] == pd.Timestamp("2026-02-01")  # jour/mois/année


def test_colonnes_en_francais_reconnues():
    p, _, _ = run(pd.DataFrame({"Montant TTC": [1, 2, 3], "Date opération": ["2026-01-01"] * 3,
                                "Fournisseur": list("abc"), "N° pièce": ["F1", "F2", "F3"]}))
    assert not p.missing_required
    assert p.column_mapping["amount"] == "Montant TTC" and p.column_mapping["reference"] == "N° pièce"


def test_colonnes_manquantes_ne_gonflent_pas_le_score():
    p, a, score = run(pd.DataFrame({"x": [1, 2, 3], "y": [4, 5, 6]}))
    assert p.missing_required and score == 0


def test_fractionnement_sur_plusieurs_jours():
    _, a, _ = run(pd.DataFrame({"amount": [4900, 4800, 4950, 4700],
                                "date": ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"],
                                "vendor": ["X"] * 4}))
    split = [x for x in a if x["type"] == "Fractionnement de seuil"]
    assert len(split) == 1 and split[0]["rows"] == [2, 3, 4, 5]


def test_fractionnement_hors_fenetre_ignore():
    _, a, _ = run(pd.DataFrame({"amount": [4900, 4800, 4950],
                                "date": ["2026-01-01", "2026-02-01", "2026-03-01"], "vendor": ["X"] * 3}))
    assert "Fractionnement de seuil" not in types(a)


def test_liste_de_surveillance_approchee():
    _, a, _ = run(pd.DataFrame({"amount": [1234, 99], "date": ["2026-01-01"] * 2,
                                "vendor": ["Offshore Corp SARL", "Société Fantôme"]}))
    hits = [x for x in a if x["type"] == "Fournisseur à risque"]
    assert len(hits) == 2


def test_fraude_grave_non_diluee_dans_un_gros_fichier():
    rng = np.random.default_rng(0)
    df = pd.DataFrame({"amount": rng.integers(1000, 4000, 5000) + 0.5,
                       "date": pd.date_range("2026-01-01", periods=5000, freq="h").strftime("%Y-%m-%d"),
                       "vendor": [f"V{i}" for i in range(5000)]})
    df.loc[0:1, ["amount", "vendor"]] = [[50000, "OFFSHORE CORP"], [50000, "OFFSHORE CORP"]]
    _, a, score = run(df)
    assert score >= 50


def test_petit_fichier_avec_un_doublon_pas_automatiquement_100():
    _, a, score = run(pd.DataFrame({"amount": [500.5, 500.5, 300.2, 120.1, 80.3, 99.9],
                                    "date": ["2026-01-01"] * 6, "vendor": ["A", "A", "B", "C", "D", "E"]}))
    assert [x["type"] for x in a] == ["Transaction en double"]
    assert 30 < score < 100


def test_fichier_sain_score_zero():
    _, a, score = run(pd.DataFrame({"amount": [1200.5, 3400.25, 560.75, 980.1, 1500.3],
                                    "date": [f"2026-01-0{i}" for i in range(1, 6)], "vendor": list("ABCDE")}))
    assert a == [] and score == 0


# --- Moteur 4 : pic mensuel par fournisseur (repris de feature/audit-ai-2026) ---

def test_pic_mensuel_detecte():
    mois = [f"2024-{m:02d}-15" for m in range(1, 13)]
    _, a, _ = run(pd.DataFrame({
        "vendor": ["A"] * 15,
        "date": mois + ["2024-03-20", "2024-03-21", "2024-03-22"],
        "amount": [1000.0] * 12 + [9000.0] * 3,
    }))
    pics = [x for x in a if x["type"] == "Pic mensuel anormal"]
    assert len(pics) == 1
    assert pics[0]["reference"]["month"] == "2024-03"


def test_depenses_mensuelles_regulieres_sans_pic():
    _, a, _ = run(pd.DataFrame({
        "vendor": ["A"] * 12,
        "date": [f"2024-{m:02d}-15" for m in range(1, 13)],
        "amount": [1000.0 + 50 * m for m in range(12)],
    }))
    assert "Pic mensuel anormal" not in types(a)
