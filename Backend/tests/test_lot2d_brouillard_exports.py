"""Lot 2d : brouillard de caisse (proposition, compte modifiable, à classer) et exports."""
import io

from openpyxl import load_workbook

CASH = "/api/v1/cash"
API = "/api/v1/accounting"


def _op(label, direction, amount=1000, **kw):
    return {"date": "2026-12-10", "label": label, "direction": direction, "amount": amount, **kw}


def test_proposition_sans_enregistrement(client, make_user):
    u = make_user("bpreview")
    r = client.post(f"{CASH}/book/preview", headers=u["h"], json={"operations": [
        _op("Vente comptoir", "in"), _op("Loyer du bureau", "out"), _op("Opération mystère", "out")]})
    assert r.status_code == 200, r.text
    vente, loyer, mystere = r.json()
    assert (vente["compte_propose"], loyer["compte_propose"]) == ("701", "622")
    assert mystere["statut"] == "a_classer" and mystere["compte_propose"] is None
    assert client.get(f"{API}/entries", headers=u["h"]).json()["total"] == 0


def test_saisie_avec_compte_modifie_par_l_utilisateur(client, make_user):
    u = make_user("bsaisie")
    r = client.post(f"{CASH}/book", headers=u["h"], json={"operations": [
        _op("Vente comptoir", "in", 5000, piece="BC-001", account_number="706", compte_propose="701")]})
    assert r.status_code == 201, r.text
    [e] = r.json()["created"]
    assert e["entry_ref"] == "BC-001" and e["journal_code"] == "CA" and e["status"] == "pending"
    assert [(ln["account_number"], ln["debit"], ln["credit"]) for ln in e["lines"]] == [
        ("5711", 5000.0, 0.0), ("706", 0.0, 5000.0)]


def test_operation_a_classer_sans_compte_refusee_et_rien_enregistre(client, make_user):
    u = make_user("bclasser")
    r = client.post(f"{CASH}/book", headers=u["h"], json={"operations": [
        _op("Vente comptoir", "in", account_number="701"), _op("Opération mystère", "out")]})
    assert r.status_code == 422 and r.json()["detail"].startswith("Ligne 2 :")
    assert client.get(f"{API}/entries", headers=u["h"]).json()["total"] == 0  # tout ou rien


def test_caisse_insuffisante_indique_la_ligne(client, make_user):
    u = make_user("binsuf")
    r = client.post(f"{CASH}/book", headers=u["h"], json={"operations": [
        _op("Vente", "in", 1000, account_number="701"), _op("Loyer", "out", 5000, account_number="622")]})
    assert r.status_code == 422 and r.json()["detail"].startswith("Ligne 2 :") and "créditrice" in r.json()["detail"]


def test_contrepartie_caisse_refusee(client, make_user):
    u = make_user("bcaisse")
    r = client.post(f"{CASH}/book", headers=u["h"], json={"operations": [_op("X", "in", account_number="5712")]})
    assert r.status_code == 422


def test_versement_en_banque_cree_les_deux_ecritures_585(client, make_user):
    u = make_user("bvir")
    r = client.post(f"{CASH}/book", headers=u["h"], json={"operations": [
        _op("Vente", "in", 3000, account_number="701"),
        _op("Versement à la banque", "out", 2000, account_number="585")]})
    assert r.status_code == 201, r.text
    _, ca, bq = r.json()["created"]
    assert (ca["journal_code"], bq["journal_code"]) == ("CA", "BQ") and ca["transfer_ref"] == bq["transfer_ref"]
    assert {(ln["account_number"], ln["debit"] > 0) for ln in bq["lines"]} == {("521", True), ("585", False)}


# ---------------------------------------------------------------- exports

def _donnees(client, u):
    r = client.post(f"{API}/entries", headers=u["h"], json={
        "date": "2026-12-10", "label": "=HYPERLINK(\"http://exemple.invalid\")", "journal_code": "CA",
        "lines": [{"account_number": "5711", "debit": 1234.5, "label": "=1+1"},
                  {"account_number": "701", "credit": 1234.5}]})
    client.post(f"{API}/entries/{r.json()['id']}/validate", headers=u["h"])


def test_exports_pdf_de_chaque_etat(client, make_user):
    u = make_user("expdf")
    _donnees(client, u)
    for etat in ("ledger", "balance", "income-statement", "balance-sheet"):
        r = client.get(f"{API}/export/{etat}", headers=u["h"], params={"format": "pdf"})
        assert r.status_code == 200, (etat, r.text)
        assert r.content.startswith(b"%PDF") and r.headers["content-type"] == "application/pdf"


def test_export_excel_balance_et_texte_jamais_formule(client, make_user):
    u = make_user("exxlsx")
    _donnees(client, u)
    r = client.get(f"{API}/export/balance", headers=u["h"], params={"format": "xlsx"})
    ws = load_workbook(io.BytesIO(r.content)).active
    lignes = list(ws.iter_rows(values_only=True))
    assert lignes[3][:3] == ("Compte", "Intitulé", "Total débit")
    assert ("5711", "Caisse siège social en monnaie nationale", 1234.5, 0, 1234.5, 0) in lignes
    gl = load_workbook(io.BytesIO(client.get(f"{API}/export/ledger", headers=u["h"],
                                             params={"format": "xlsx"}).content)).active
    cellules = [c for row in gl.iter_rows() for c in row if isinstance(c.value, str) and c.value.startswith("=")]
    assert cellules and all(c.data_type == "s" for c in cellules)  # écrit comme texte, jamais évalué


def test_export_etat_inconnu_et_nom_de_fichier_assaini(client, make_user):
    u = make_user("exnom")
    assert client.get(f"{API}/export/inconnu", headers=u["h"]).status_code == 404
    r = client.get(f"{API}/export/balance-sheet", headers=u["h"], params={"date_to": '2026-12-31"x'})
    assert 'filename="balance-sheet_2026-12-31.pdf"' in r.headers["content-disposition"]


def test_export_sans_jeton_401(client):
    assert client.get(f"{API}/export/balance").status_code == 401
