"""Lot 1 — corrections bloquantes du module comptable.

Chaque test échouait avec le code de feature/audit-ai-2026 : routes sans
authentification, organisation dans l'URL, comptes 530/512 inexistants acceptés,
écritures « pending » dans la balance, résultat absent du bilan, HAO ignorés,
découvert bancaire compté à l'actif, OCR silencieux.
"""
import re
import uuid
from pathlib import Path

import pytest

from config import config
from database import ChartOfAccount, JournalEntry, Profile, SessionLocal

ROUTES = ["ledger", "balance", "journal", "income-statement", "balance-sheet", "transfers/check", "accounts"]


def _ecrire(client, u, lignes, date="2026-12-01", label="", journal="OD", valider=True):
    r = client.post("/api/v1/accounting/entries", headers=u["h"], json={
        "date": date, "label": label, "journal_code": journal,
        "lines": [{"account_number": c, "debit": d, "credit": cr, "label": label} for c, d, cr in lignes],
    })
    assert r.status_code == 200, r.text
    if valider:
        v = client.post(f"/api/v1/accounting/entries/{r.json()['id']}/validate", headers=u["h"])
        assert v.status_code == 200, v.text
        return v.json()
    return r.json()


def _get(client, u, route, **params):
    r = client.get(f"/api/v1/accounting/{route}", headers=u["h"], params=params)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- 1. Sécurité

@pytest.mark.parametrize("route", ROUTES)
def test_route_comptable_sans_jeton_401(client, route):
    assert client.get(f"/api/v1/accounting/{route}").status_code == 401


def test_ecriture_sans_jeton_401(client):
    r = client.post("/api/v1/accounting/entries", json={"date": "2026-12-01", "lines": []})
    assert r.status_code == 401


def test_organisation_a_recoit_404_sur_les_donnees_de_b(client, make_user):
    a, b = make_user("orgA"), make_user("orgB")
    e = _ecrire(client, b, [("571", 1000, 0), ("701", 0, 1000)])
    assert client.get(f"/api/v1/accounting/entries/{e['id']}", headers=a["h"]).status_code == 404
    assert client.post(f"/api/v1/accounting/entries/{e['id']}/validate", headers=a["h"]).status_code == 404
    org_b = b["user"]["organization_id"]
    for route in ROUTES:
        r = client.get(f"/api/v1/accounting/{route}", headers=a["h"], params={"organization_id": org_b})
        assert r.status_code == 404, route
    # Les données de B n'apparaissent pas dans la balance de A
    assert _get(client, a, "balance")["accounts"] == []


def test_super_admin_peut_preciser_l_organisation(client, make_user):
    admin, b = make_user("superadmin"), make_user("orgCible")
    with SessionLocal() as db:
        db.get(Profile, uuid.UUID(admin["user"]["id"])).role = "super_admin"
        db.commit()
    _ecrire(client, b, [("571", 700, 0), ("701", 0, 700)])
    bal = _get(client, admin, "balance", organization_id=b["user"]["organization_id"])
    assert {a["account_number"] for a in bal["accounts"]} == {"571", "701"}


# ---------------------------------------------------------------- 2. Plan de comptes

def test_plan_syscohada_charge_a_la_creation_de_l_organisation(client, make_user):
    u = make_user("plan")
    comptes = {a["account_number"]: a for a in _get(client, u, "accounts")}
    for numero, intitule in [("571", "Caisse"), ("521", "Banques"), ("585", "Virements"), ("622", "Locations"),
                             ("661", "Rémunérations"), ("641", "Impôts"), ("611", "Transports"),
                             ("443", "TVA facturée"), ("445", "TVA récupérable"), ("444", "TVA due")]:
        assert numero in comptes and intitule.lower() in comptes[numero]["account_name"].lower(), numero
    assert "530" not in comptes  # l'ancienne « caisse » n'existe pas en SYSCOHADA révisé
    assert comptes["512"]["account_name"].startswith("Effets")  # 512 n'est pas la banque
    classes = {n[0] for n in comptes}
    assert classes == set("123456789")


def test_ecriture_sur_compte_inexistant_refusee_422(client, make_user):
    u = make_user("inconnu")
    r = client.post("/api/v1/accounting/entries", headers=u["h"], json={
        "date": "2026-12-01",
        "lines": [{"account_number": "530", "debit": 100}, {"account_number": "701", "credit": 100}],
    })
    assert r.status_code == 422 and "530" in r.json()["detail"]


def test_ecriture_sur_compte_inactif_refusee_422(client, make_user):
    u = make_user("inactif")
    with SessionLocal() as db:
        compte = db.query(ChartOfAccount).filter_by(
            organization_id=uuid.UUID(u["user"]["organization_id"]), account_number="622").one()
        compte.is_active = False
        db.commit()
    r = client.post("/api/v1/accounting/entries", headers=u["h"], json={
        "date": "2026-12-01",
        "lines": [{"account_number": "622", "debit": 100}, {"account_number": "571", "credit": 100}],
    })
    assert r.status_code == 422


def test_compte_desactive_apres_saisie_bloque_la_validation(client, make_user):
    u = make_user("desactive")
    e = _ecrire(client, u, [("624", 100, 0), ("571", 0, 100)], valider=False)
    with SessionLocal() as db:
        db.query(ChartOfAccount).filter_by(organization_id=uuid.UUID(u["user"]["organization_id"]),
                                           account_number="624").one().is_active = False
        db.commit()
    assert client.post(f"/api/v1/accounting/entries/{e['id']}/validate", headers=u["h"]).status_code == 422


@pytest.mark.parametrize("lignes", [
    [("571", 100, 0), ("701", 0, 90)],          # déséquilibrée
    [("571", 100, 100), ("701", 0, 0)],         # débit et crédit sur la même ligne
    [("571", -100, 0), ("701", 0, -100)],       # négatif
    [("571", 100, 0)],                          # une seule ligne
])
def test_ecriture_invalide_refusee(client, make_user, lignes):
    u = make_user("invalide")
    r = client.post("/api/v1/accounting/entries", headers=u["h"], json={
        "date": "2026-12-01",
        "lines": [{"account_number": c, "debit": d, "credit": cr} for c, d, cr in lignes],
    })
    assert r.status_code == 422


def test_commande_de_chargement_du_plan_est_idempotente(client, make_user):
    from scripts.charger_plan_comptable import main
    u = make_user("sansplan")
    org_id = uuid.UUID(u["user"]["organization_id"])
    with SessionLocal() as db:  # organisation créée avant le Lot 1 : aucun compte
        db.query(ChartOfAccount).filter_by(organization_id=org_id).delete()
        db.commit()
    assert main([]) == 0  # simulation : rien n'est écrit
    with SessionLocal() as db:
        assert db.query(ChartOfAccount).filter_by(organization_id=org_id).count() == 0
    main(["--appliquer"])
    with SessionLocal() as db:
        n = db.query(ChartOfAccount).filter_by(organization_id=org_id).count()
    assert n > 400
    main(["--appliquer"])
    with SessionLocal() as db:
        assert db.query(ChartOfAccount).filter_by(organization_id=org_id).count() == n


# ---------------------------------------------------------------- 3 et 4. Caisse, virements

def test_ecriture_de_caisse_validee_apparait_au_grand_livre(client, make_user):
    u = make_user("caisse")
    r = client.post("/api/v1/predict/from-cash", headers=u["h"], json={"operations": [
        {"date": "2026-12-02", "description": "Vente comptoir", "amount": 100000, "direction": "in"}]})
    assert r.status_code == 200, r.text
    [entry] = r.json()["created"]
    assert _get(client, u, "ledger")["accounts"] == []  # pas encore validée
    assert client.post(f"/api/v1/predict/{entry['id']}/validate", headers=u["h"]).status_code == 200
    gl = {a["account_number"]: a for a in _get(client, u, "ledger")["accounts"]}
    assert gl["571"]["total_debit"] == 100000 and gl["701"]["total_credit"] == 100000


def test_operation_a_classer_non_enregistree(client, make_user):
    u = make_user("aclasser")
    r = client.post("/api/v1/predict/from-cash", headers=u["h"], json={"operations": [
        {"description": "Opération mystère", "amount": 5000, "direction": "out"}]}).json()
    assert r["created"] == [] and len(r["a_classer"]) == 1


def test_virement_caisse_banque_par_585_et_controle(client, make_user):
    u = make_user("virement")
    r = client.post("/api/v1/predict/from-cash", headers=u["h"], json={"operations": [
        {"date": "2026-12-03", "description": "Versement espèces à la banque", "amount": 250000,
         "direction": "out"}]}).json()
    ca, bq = sorted(r["created"], key=lambda e: e["journal_code"] != "CA")
    assert (ca["journal_code"], bq["journal_code"]) == ("CA", "BQ")
    assert ca["transfer_ref"] == bq["transfer_ref"]
    client.post(f"/api/v1/predict/{ca['id']}/validate", headers=u["h"])
    ctrl = _get(client, u, "transfers/check")
    assert ctrl["est_solde"] is False and ctrl["solde"] == 250000
    [non_apparie] = ctrl["virements_non_apparies"]
    assert non_apparie["transfer_ref"] == ca["transfer_ref"]
    assert "585" in ctrl["alerte"]
    client.post(f"/api/v1/predict/{bq['id']}/validate", headers=u["h"])
    ctrl = _get(client, u, "transfers/check")
    assert ctrl["est_solde"] is True and ctrl["virements_non_apparies"] == [] and ctrl["alerte"] is None


# ---------------------------------------------------------------- 5. Statuts

def test_ecriture_pending_seule_balance_vide(client, make_user):
    u = make_user("pending")
    _ecrire(client, u, [("571", 5000, 0), ("701", 0, 5000)], valider=False)
    assert _get(client, u, "balance")["accounts"] == []
    assert _get(client, u, "ledger")["accounts"] == []
    assert _get(client, u, "income-statement")["resultat_net"] == 0
    provisoire = _get(client, u, "balance", provisoire=True)
    assert provisoire["provisoire"] is True
    assert {a["account_number"] for a in provisoire["accounts"]} == {"571", "701"}


def test_ecriture_rejetee_jamais_dans_la_balance_provisoire(client, make_user):
    u = make_user("rejet")
    e = _ecrire(client, u, [("571", 5000, 0), ("701", 0, 5000)], valider=False)
    assert client.post(f"/api/v1/accounting/entries/{e['id']}/reject", headers=u["h"]).status_code == 200
    assert _get(client, u, "balance", provisoire=True)["accounts"] == []


# ---------------------------------------------------------------- 6. États financiers

def test_capital_vente_charge_resultat_et_bilan_equilibre(client, make_user):
    u = make_user("bilan")
    _ecrire(client, u, [("521", 1_000_000, 0), ("101", 0, 1_000_000)], label="Capital")
    _ecrire(client, u, [("571", 300_000, 0), ("701", 0, 300_000)], label="Vente")
    _ecrire(client, u, [("622", 100_000, 0), ("571", 0, 100_000)], label="Loyer")
    assert _get(client, u, "income-statement")["resultat_net"] == 200_000
    bilan = _get(client, u, "balance-sheet")
    assert bilan["total_actif"] == bilan["total_passif"] == 1_200_000
    assert bilan["is_balanced"] is True
    resultat = [x for x in bilan["passif"]["capitaux_propres"] if x["account_number"] == "13"]
    assert resultat and resultat[0]["montant"] == 200_000


def test_produit_hao_entre_dans_le_resultat(client, make_user):
    u = make_user("hao")
    _ecrire(client, u, [("571", 500_000, 0), ("841", 0, 500_000)], label="Produit HAO")
    cr = _get(client, u, "income-statement")
    assert cr["resultat_net"] == 500_000
    assert cr["resultat_hors_activites_ordinaires"] == 500_000
    assert _get(client, u, "balance-sheet")["is_balanced"] is True


def test_charges_hao_participation_et_impots(client, make_user):
    u = make_user("hao2")
    _ecrire(client, u, [("571", 1_000_000, 0), ("701", 0, 1_000_000)])
    _ecrire(client, u, [("812", 100_000, 0), ("571", 0, 100_000)])   # VNC des cessions (HAO)
    _ecrire(client, u, [("891", 270_000, 0), ("441", 0, 270_000)])   # impôt sur les bénéfices
    cr = _get(client, u, "income-statement")
    assert cr["resultat_net"] == 630_000 and cr["impots_sur_le_resultat"] == 270_000
    assert _get(client, u, "balance-sheet")["is_balanced"] is True


def test_banque_creditrice_en_tresorerie_passif(client, make_user):
    u = make_user("decouvert")
    _ecrire(client, u, [("601", 200_000, 0), ("521", 0, 200_000)], label="Achat payé à découvert")
    bilan = _get(client, u, "balance-sheet")
    assert {"account_number": "521", "account_name": "Banques locales", "montant": 200_000} \
        in bilan["passif"]["tresorerie_passif"]
    assert bilan["actif"]["tresorerie_actif"] == []
    assert bilan["is_balanced"] is True


# ---------------------------------------------------------------- 3. Format unique et migration

def test_migration_des_lignes_reversible(client, make_user):
    from scripts.migrer_lignes_ecritures import main
    u = make_user("migration")
    org_id = uuid.UUID(u["user"]["organization_id"])
    ancien = [{"label": "Vente", "account": "571", "debit": 1500.0, "credit": None, "amount": 1500.0},
              {"label": "Vente", "account": "701", "debit": None, "credit": 1500.0, "amount": 1500.0}]
    ocr = [{"label": "Facture SNEL", "amount": 9000.0, "tax_rate": 16}]
    with SessionLocal() as db:
        ids = []
        for ref, lines in (("ANCIEN-1", ancien), ("OCR-1", ocr)):
            e = JournalEntry(id=uuid.uuid4(), organization_id=org_id, user_id=uuid.UUID(u["user"]["id"]),
                             entry_ref=ref, date="2026-11-30", lines=lines, status="validated")
            db.add(e)
            ids.append(e.id)
        db.commit()

    # Avant migration : les deux écritures sont exclues des états et signalées
    gl = _get(client, u, "ledger")
    assert gl["accounts"] == [] and {i["entry_ref"] for i in gl["ecritures_ignorees"]} == {"ANCIEN-1", "OCR-1"}

    main([])  # simulation
    with SessionLocal() as db:
        assert db.get(JournalEntry, ids[0]).lines == ancien

    main(["--appliquer"])
    with SessionLocal() as db:
        assert db.get(JournalEntry, ids[0]).lines == [
            {"account_number": "571", "debit": 1500.0, "credit": 0.0, "label": "Vente"},
            {"account_number": "701", "debit": 0.0, "credit": 1500.0, "label": "Vente"}]
        assert db.get(JournalEntry, ids[1]).lines == ocr  # inconvertible : inchangée
    gl = _get(client, u, "ledger")
    assert {a["account_number"] for a in gl["accounts"]} == {"571", "701"}
    assert [i["entry_ref"] for i in gl["ecritures_ignorees"]] == ["OCR-1"]

    main(["--annuler"])
    with SessionLocal() as db:
        assert db.get(JournalEntry, ids[0]).lines == ancien


def test_validation_ocr_ne_cree_plus_d_ecriture_validee_sans_compte(client, make_user):
    import io
    u = make_user("ocrvalid")
    doc = client.post("/api/v1/ocr/upload", headers=u["h"], files={
        "file": ("f.csv", io.BytesIO(b"fournisseur,date,montant\nSNEL,2026-12-01,9000\n"), "text/csv")}).json()
    r = client.post(f"/api/v1/ocr/documents/{doc['id']}/validate", headers=u["h"],
                    json={"lines": [{"label": "SNEL", "date": "2026-12-01", "amount": 9000}]})
    assert r.status_code == 200 and r.json()["entries"] == []
    with SessionLocal() as db:
        assert db.query(JournalEntry).filter_by(organization_id=uuid.UUID(u["user"]["organization_id"])).count() == 0


# ---------------------------------------------------------------- 7. IA

def test_aucun_nom_de_modele_gemini_en_dur():
    racine = Path(__file__).resolve().parents[1]
    motif = re.compile(r"""["']gemini-[\w.\-]+["']""")
    fautifs = [str(p.relative_to(racine)) for p in racine.rglob("*.py")
               if ".venv" not in p.parts and "tests" not in p.parts and motif.search(p.read_text(encoding="utf-8"))]
    assert fautifs == []


def test_sans_gemini_model_l_ia_est_indisponible(monkeypatch):
    from agents import llm
    monkeypatch.setattr(config, "LLM_ENABLED", True)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "cle-factice")
    monkeypatch.setattr(config, "GEMINI_MODEL", "")
    assert llm.llm_available() is False
    with pytest.raises(llm.LLMUnavailable, match="GEMINI_MODEL"):
        llm.invoke_text("bonjour")


def _faux_client(exc):
    class _Models:
        def generate_content(self, **kwargs):
            raise exc

    class _Client:
        models = _Models()
    return lambda: _Client()


def test_ocr_modele_retire_renvoie_une_erreur_explicite(client, make_user, monkeypatch):
    import io

    from google.genai import errors

    from agents import llm
    monkeypatch.setattr(config, "LLM_ENABLED", True)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "cle-factice")
    monkeypatch.setattr(config, "GEMINI_MODEL", "modele-retire")
    monkeypatch.setattr(llm, "_client", _faux_client(
        errors.ClientError(404, {"error": {"code": 404, "message": "not found", "status": "NOT_FOUND"}})))
    u = make_user("ocrmodele")
    r = client.post("/api/v1/ocr/upload", headers=u["h"],
                    files={"file": ("ticket.png", io.BytesIO(b"\x89PNG image"), "image/png")})
    assert r.status_code == 422
    assert "modele-retire" in r.json()["detail"] and "GEMINI_MODEL" in r.json()["detail"]


def test_ocr_ia_reponse_validee_par_schema(monkeypatch):
    from agents import llm
    from engine import ocr_pipeline

    class _Rep:
        text = '{"lines": [{"label": "SNEL", "date": "2026-12-01", "amount": 9000, "tax_rate": 16, ' \
               '"confidence": 0.8}], "raw_text": "SNEL 9000"}'

    class _Client:
        class models:  # noqa: N801
            @staticmethod
            def generate_content(**kwargs):
                assert kwargs["model"] == "modele-de-test"
                assert kwargs["config"].response_json_schema is not None
                return _Rep()

    monkeypatch.setattr(config, "LLM_ENABLED", True)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "cle-factice")
    monkeypatch.setattr(config, "GEMINI_MODEL", "modele-de-test")
    monkeypatch.setattr(llm, "_client", lambda: _Client())
    monkeypatch.setattr(ocr_pipeline, "_HAS_PADDLE", False)
    monkeypatch.setattr(ocr_pipeline, "_HAS_TESSERACT", False)
    res = ocr_pipeline.extract_document("facture.pdf", b"%PDF-1.4")
    assert res["engine"] == "gemini" and res["lines"][0]["amount"] == 9000 and res["confidence"] == 0.8
