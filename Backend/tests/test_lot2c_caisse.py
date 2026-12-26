"""Lot 2c : caisse jamais créditrice, caisse par devise, billetage et écart de caisse."""
from tests.test_lot2b_journaux import _role

API = "/api/v1/accounting"
CASH = "/api/v1/cash"


def _ecrire(client, u, lignes, *, date="2026-12-10", currency="CDF", valider=False):
    r = client.post(f"{API}/entries", headers=u["h"], json={
        "date": date, "label": "Caisse", "journal_code": "CA", "currency": currency,
        "lines": [{"account_number": c, "debit": d, "credit": k} for c, d, k in lignes]})
    if valider and r.status_code == 200:
        assert client.post(f"{API}/entries/{r.json()['id']}/validate", headers=u["h"]).status_code == 200
    return r


def _entree(client, u, montant, date="2026-12-01", compte="5711", currency="CDF", valider=False):
    r = _ecrire(client, u, [(compte, montant, 0), ("701", 0, montant)], date=date, currency=currency,
                valider=valider)
    assert r.status_code == 200, r.text
    return r.json()


def _sortie(client, u, montant, date="2026-12-10", compte="5711", currency="CDF"):
    return _ecrire(client, u, [("622", montant, 0), (compte, 0, montant)], date=date, currency=currency)


def _taux(client, u, date="2026-12-10", rate=2800):
    r = client.post(f"{API}/exchange-rates", headers=u["h"],
                    json={"rate_date": date, "currency": "USD", "rate": rate, "source": "BCC"})
    assert r.status_code == 201, r.text


def _compter(client, u, lignes, *, date="2026-12-10", currency="CDF"):
    return client.post(f"{CASH}/counts", headers=u["h"], json={
        "date": date, "currency": currency,
        "lines": [{"denomination": v, "quantity": q} for v, q in lignes]})


# ---------------------------------------------------------------- caisse jamais créditrice

def test_sortie_sur_caisse_vide_refusee_422(client, make_user):
    u = make_user("cvide")
    r = _sortie(client, u, 100)
    assert r.status_code == 422 and "créditrice" in r.json()["detail"]


def test_sortie_dans_la_limite_du_solde(client, make_user):
    u = make_user("climite")
    _entree(client, u, 1000)
    assert _sortie(client, u, 600).status_code == 200
    assert _sortie(client, u, 400).status_code == 200  # solde exactement nul : accepté
    assert _sortie(client, u, 1).status_code == 422


def test_sortie_anterieure_a_l_entree_refusee(client, make_user):
    u = make_user("cavant")
    _entree(client, u, 1000, date="2026-12-10")
    assert _sortie(client, u, 500, date="2026-12-05").status_code == 422


def test_sortie_antidatee_qui_rendrait_une_date_ulterieure_creditrice(client, make_user):
    u = make_user("capres")
    _entree(client, u, 1000, date="2026-12-01")
    assert _sortie(client, u, 800, date="2026-12-10").status_code == 200
    r = _sortie(client, u, 300, date="2026-12-05")  # 700 au 05/12, mais -100 au 10/12
    assert r.status_code == 422 and "2026-12-10" in r.json()["detail"]


def test_ecriture_rejetee_ne_compte_pas_dans_la_caisse(client, make_user):
    u = make_user("crejet")
    e = _entree(client, u, 1000)
    client.post(f"{API}/entries/{e['id']}/reject", headers=u["h"])
    assert _sortie(client, u, 500).status_code == 422


def test_contre_passer_une_entree_deja_depensee_refuse(client, make_user):
    u = make_user("ccp")
    e = _entree(client, u, 1000, valider=True)
    assert _sortie(client, u, 900).status_code == 200
    r = client.post(f"{API}/entries/{e['id']}/reverse", headers=u["h"], json={"motif": "Erreur", "date": "2026-12-20"})
    assert r.status_code == 422 and "créditrice" in r.json()["detail"]


# ---------------------------------------------------------------- caisse par devise

def test_caisse_de_la_mauvaise_devise_refusee(client, make_user):
    u = make_user("cdevise")
    _taux(client, u)
    assert _ecrire(client, u, [("5712", 10, 0), ("701", 0, 10)]).status_code == 422
    assert _ecrire(client, u, [("5711", 10, 0), ("701", 0, 10)], currency="USD").status_code == 422


def test_caisse_usd_suivie_en_dollars(client, make_user):
    u = make_user("cusd")
    _taux(client, u)
    _entree(client, u, 100, date="2026-12-10", compte="5712", currency="USD")
    assert _sortie(client, u, 150, compte="5712", currency="USD").status_code == 422
    assert _sortie(client, u, 60, compte="5712", currency="USD").status_code == 200
    soldes = {c["account_number"]: c["solde"] for c in
              client.get(f"{CASH}/balance", headers=u["h"], params={"date": "2026-12-10"}).json()["caisses"]}
    assert soldes == {"5711": 0.0, "5712": 40.0}


# ---------------------------------------------------------------- billetage

def test_coupures_du_referentiel(client, make_user):
    u = make_user("coupures")
    r = client.get(f"{CASH}/denominations", headers=u["h"], params={"currency": "CDF"}).json()
    assert r["denominations"][0] == 20000 and 50 in r["denominations"] and r["a_verifier"] is True


def test_billetage_sans_ecart(client, make_user):
    u = make_user("bsans")
    _entree(client, u, 45000)
    c = _compter(client, u, [(20000, 2), (5000, 1)]).json()
    assert (c["counted_total"], c["theoretical_total"], c["difference"], c["entry"]) == (45000, 45000, 0, None)


def test_manquant_de_caisse_ecriture_658_en_attente(client, make_user):
    u = make_user("bmanque")
    _entree(client, u, 50000)
    r = _compter(client, u, [(20000, 2), (5000, 1)])
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["difference"] == -5000 and c["entry"]["status"] == "pending"
    e = client.get(f"{API}/entries/{c['entry']['id']}", headers=u["h"]).json()
    assert [(ln["account_number"], ln["debit"], ln["credit"]) for ln in e["lines"]] == [
        ("658", 5000.0, 0.0), ("5711", 0.0, 5000.0)]
    # Un nouveau comptage le même jour tient compte de l'écart en attente : plus d'écart
    assert _compter(client, u, [(20000, 2), (5000, 1)]).json()["difference"] == 0


def test_excedent_de_caisse_ecriture_758(client, make_user):
    u = make_user("bexces")
    _entree(client, u, 1000)
    c = _compter(client, u, [(1000, 1), (500, 1)]).json()
    e = client.get(f"{API}/entries/{c['entry']['id']}", headers=u["h"]).json()
    assert [(ln["account_number"], ln["debit"], ln["credit"]) for ln in e["lines"]] == [
        ("5711", 500.0, 0.0), ("758", 0.0, 500.0)]


def test_ecart_valide_par_un_gestionnaire_seulement(client, make_user):
    u = make_user("bvalid")
    _entree(client, u, 1000)
    c = _compter(client, u, [(500, 1)]).json()
    _role(u, "auditor")  # un caissier compte, mais ne valide pas l'écart
    assert _compter(client, u, [(500, 1)], date="2026-12-11").status_code == 201
    assert client.post(f"{API}/entries/{c['entry']['id']}/validate", headers=u["h"]).status_code == 403
    _role(u, "manager")
    assert client.post(f"{API}/entries/{c['entry']['id']}/validate", headers=u["h"]).status_code == 200


def test_billetage_invalide_422(client, make_user):
    u = make_user("binval")
    assert _compter(client, u, [(300, 1)]).status_code == 422             # coupure inconnue
    assert _compter(client, u, [(500, 1), (500, 2)]).status_code == 422   # doublon
    assert _compter(client, u, [(500, -1)]).status_code == 422            # quantité négative
    assert _compter(client, u, [(500, 1)], currency="EUR").status_code == 422


def test_billetage_usd_avec_ecart_exige_le_taux(client, make_user):
    u = make_user("busd")
    assert _compter(client, u, [(20, 1)], currency="USD").status_code == 422  # excédent sans taux
    _taux(client, u)
    c = _compter(client, u, [(20, 1)], currency="USD").json()
    assert c["account_number"] == "5712" and c["difference"] == 20
    e = client.get(f"{API}/entries/{c['entry']['id']}", headers=u["h"]).json()
    assert e["lines"][0]["debit_devise"] == 20.0 and e["lines"][0]["debit"] == 56000.0


def test_billetages_isoles_par_organisation(client, make_user):
    a, b = make_user("bisoa"), make_user("bisob")
    _entree(client, a, 1000)
    _compter(client, a, [(1000, 1)])
    assert client.get(f"{CASH}/counts", headers=b["h"]).json() == []
    assert len(client.get(f"{CASH}/counts", headers=a["h"]).json()) == 1
