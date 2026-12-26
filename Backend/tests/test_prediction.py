"""Propositions d'écritures du brouillard de caisse — tests d'acceptation du Lot 1.

Chacune des 12 opérations de référence (100 000 CDF) doit produire EXACTEMENT
l'écriture attendue en SYSCOHADA révisé. L'ancien moteur proposait 530 / 512 / 60 /
61 / 64 / 70 et trouvait « ca » dans « location » : tous ces cas échouaient.

Lot 2 : la caisse est suivie par devise, 5711 (CDF) et 5712 (USD), au lieu du 571
unique du tableau de recette. Écart signalé à l'expert-comptable (QUESTIONS_EXPERT).
"""
import pytest

from engine.prediction import classify, predict_cash_book, predict_op

M = 100000.0


def _ecritures(description, direction):
    p = predict_op({"description": description, "amount": M, "direction": direction, "date": "2026-12-01"})
    assert p is not None and p["statut"] == "propose", p
    return [
        (e["journal_code"], {(ln["account_number"], "D" if ln["debit"] else "C", ln["debit"] or ln["credit"])
                             for ln in e["lines"]})
        for e in p["ecritures"]
    ]


def _D(compte):
    return (compte, "D", M)


def _C(compte):
    return (compte, "C", M)


@pytest.mark.parametrize("libelle,sens,debit,credit", [
    ("Vente comptoir", "in", "5711", "701"),
    ("Loyer du bureau", "out", "622", "5711"),
    ("Location véhicule", "out", "622", "5711"),
    ("Carburant groupe électrogène", "out", "605", "5711"),
    ("Paiement facture fournisseur", "out", "401", "5711"),
    ("Paiement TVA DGI", "out", "444", "5711"),
])
def test_operation_simple(libelle, sens, debit, credit):
    assert _ecritures(libelle, sens) == [("CA", {_D(debit), _C(credit)})]


def test_achat_fournitures_de_bureau_604_ou_605():
    [(journal, lignes)] = _ecritures("Achat fournitures de bureau", "out")
    assert journal == "CA" and _C("5711") in lignes
    [debit] = [ln for ln in lignes if ln[1] == "D"]
    assert debit[0] in ("604", "605")


def test_remboursement_pret_debite_un_compte_16():
    [(journal, lignes)] = _ecritures("Remboursement prêt", "out")
    assert journal == "CA" and _C("5711") in lignes
    [debit] = [ln for ln in lignes if ln[1] == "D"]
    assert debit[0].startswith("16")


def test_apport_du_gerant_credite_101_ou_46():
    [(journal, lignes)] = _ecritures("Apport du gérant", "in")
    assert journal == "CA" and _D("5711") in lignes
    [credit] = [ln for ln in lignes if ln[1] == "C"]
    assert credit[0] == "101" or credit[0].startswith("46")


@pytest.mark.parametrize("libelle", ["Versement espèces à la banque", "Dépôt de la recette en banque"])
def test_versement_en_banque_passe_par_585(libelle):
    p = predict_op({"description": libelle, "amount": M, "direction": "out"})
    assert [(e["journal_code"], {(ln["account_number"], "D" if ln["debit"] else "C") for ln in e["lines"]})
            for e in p["ecritures"]] == [
        ("CA", {("585", "D"), ("5711", "C")}),
        ("BQ", {("521", "D"), ("585", "C")}),
    ]
    refs = {e["transfer_ref"] for e in p["ecritures"]}
    assert len(refs) == 1 and None not in refs


def test_retrait_banque_pour_la_caisse_passe_par_585():
    assert _ecritures("Retrait banque pour alimenter la caisse", "in") == [
        ("BQ", {_D("585"), _C("521")}),
        ("CA", {_D("5711"), _C("585")}),
    ]


def test_mots_entiers_location_n_est_pas_une_vente():
    regle, _ = classify("Location véhicule", "out")
    assert regle.categorie == "loyer"
    # « ca » ne doit plus être trouvé à l'intérieur d'un mot
    assert classify("Facture location", "in")[0] is None


def test_operation_non_reconnue_a_classer_sans_compte_par_defaut():
    for sens in ("in", "out"):
        p = predict_op({"description": "Opération xyz", "amount": 5000, "direction": sens})
        assert p["statut"] == "a_classer"
        assert p["ecritures"] == []
        assert p["confiance"] == 0.0


def test_confiance_calculee_et_non_fixe():
    _, precise = classify("Loyer", "out")
    _, diluee = classify("Loyer du dépôt annexe quartier Gombe", "out")
    assert 0 < diluee < precise <= 0.95


def test_ecritures_equilibrees():
    for p in predict_cash_book([
        {"description": "Vente comptoir", "amount": 1234.56, "direction": "in"},
        {"description": "Versement espèces à la banque", "amount": 999.99, "direction": "out"},
    ]):
        for e in p["ecritures"]:
            assert sum(ln["debit"] for ln in e["lines"]) == sum(ln["credit"] for ln in e["lines"])


def test_montant_nul_negatif_ou_invalide_rejete():
    assert predict_op({"description": "Vente", "amount": 0, "direction": "in"}) is None
    assert predict_op({"description": "Vente", "amount": -5, "direction": "in"}) is None
    assert predict_op({"description": "Vente", "amount": "abc", "direction": "in"}) is None
    assert predict_op({"description": "Vente", "amount": 10, "direction": "autre"}) is None


def test_references_uniques():
    a = predict_op({"description": "Vente", "amount": 1, "direction": "in"})["ecritures"][0]["entry_ref"]
    b = predict_op({"description": "Vente", "amount": 1, "direction": "in"})["ecritures"][0]["entry_ref"]
    assert a != b and a.startswith("PRED-")


def test_devise_conservee():
    p = predict_op({"description": "Vente comptoir", "amount": 50, "direction": "in", "currency": "usd"})
    assert p["currency"] == "USD"


def test_caisse_suivie_par_devise():
    cdf = predict_op({"description": "Vente comptoir", "amount": 50, "direction": "in", "currency": "CDF"})
    usd = predict_op({"description": "Vente comptoir", "amount": 50, "direction": "in", "currency": "USD"})
    assert {ln["account_number"] for ln in cdf["ecritures"][0]["lines"]} == {"5711", "701"}
    assert {ln["account_number"] for ln in usd["ecritures"][0]["lines"]} == {"5712", "701"}
