"""Lot 2b: journals, continuous numbering, closed periods, reversal entries."""
import uuid

import sqlalchemy as sa
from alembic import command

from database import AuditLog, Profile, SessionLocal
from services.periodes import prochain_numero
from tests.test_lot2_modele import ANCIEN, _base_lot1, _cfg

API = "/api/v1/accounting"
VENTE = [("5711", 1000, 0), ("701", 0, 1000)]


def _creer(client, u, lignes=VENTE, *, date="2026-12-10", journal="CA"):
    return client.post(f"{API}/entries", headers=u["h"], json={
        "date": date, "label": "Test", "journal_code": journal,
        "lines": [{"account_number": c, "debit": d, "credit": k} for c, d, k in lignes]})


def _valider(client, u, e):
    return client.post(f"{API}/entries/{e['id']}/validate", headers=u["h"])


def _ecriture_validee(client, u, **kw):
    r = _creer(client, u, **kw)
    assert r.status_code == 200, r.text
    v = _valider(client, u, r.json())
    assert v.status_code == 200, v.text
    return v.json()


def _periode(client, u, debut):
    annee = int(debut[:4])
    [p] = [p for p in client.get(f"{API}/periods", headers=u["h"], params={"year": annee}).json()
           if p["start_date"] == debut]
    return p


def _role(u, role):
    with SessionLocal() as db:
        db.get(Profile, uuid.UUID(u["user"]["id"])).role = role
        db.commit()


# ---------------------------------------------------------------- journals and numbering

def test_journaux_par_defaut_a_la_creation(client, make_user):
    u = make_user("journaux")
    codes = [j["code"] for j in client.get(f"{API}/journals", headers=u["h"]).json()]
    assert codes == ["AC", "BQ", "CA", "OD", "VE"]


def test_journal_inconnu_refuse_422(client, make_user):
    u = make_user("jinconnu")
    r = _creer(client, u, journal="XX")
    assert r.status_code == 422 and "Journal inconnu" in r.json()["detail"]


def test_numerotation_continue_par_journal_et_exercice(client, make_user):
    u, autre = make_user("numeros"), make_user("numeros2")
    en_attente = _creer(client, u).json()
    assert en_attente["numero"] is None  # number assigned at validation only
    rejetee = _creer(client, u).json()
    client.post(f"{API}/entries/{rejetee['id']}/reject", headers=u["h"])
    numeros = [_ecriture_validee(client, u)["numero"] for _ in range(3)]
    assert numeros == ["CA-2026-000001", "CA-2026-000002", "CA-2026-000003"]  # no gap
    assert _ecriture_validee(client, u, journal="OD")["numero"] == "OD-2026-000001"
    assert _ecriture_validee(client, u, date="2025-06-30")["numero"] == "CA-2025-000001"
    assert _ecriture_validee(client, autre)["numero"] == "CA-2026-000001"
    assert _valider(client, u, en_attente).json()["numero"] == "CA-2026-000004"


def test_numero_annule_avec_la_transaction_sans_trou(client, make_user):
    u = make_user("rollback")
    org = uuid.UUID(u["user"]["organization_id"])
    with SessionLocal() as db:
        assert prochain_numero(db, org, "BQ", 2026) == "BQ-2026-000001"
        db.commit()
        assert prochain_numero(db, org, "BQ", 2026) == "BQ-2026-000002"
        db.rollback()  # failed validation: the number is not consumed
        assert prochain_numero(db, org, "BQ", 2026) == "BQ-2026-000002"
        db.commit()


# ---------------------------------------------------------------- periods

def test_douze_periodes_mensuelles(client, make_user):
    u = make_user("periodes")
    periodes = client.get(f"{API}/periods", headers=u["h"], params={"year": 2026}).json()
    assert [p["start_date"] for p in periodes][:2] == ["2026-01-01", "2026-02-01"]
    assert len(periodes) == 12 and periodes[1]["end_date"] == "2026-02-28"
    assert {p["status"] for p in periodes} == {"open"}


def test_fermeture_refusee_s_il_reste_des_ecritures_en_attente(client, make_user):
    u = make_user("fermattente")
    e = _creer(client, u, date="2026-10-05").json()
    p = _periode(client, u, "2026-10-01")
    r = client.post(f"{API}/periods/{p['id']}/close", headers=u["h"])
    assert r.status_code == 409 and e["entry_ref"] in r.json()["detail"]


def test_periode_fermee_bloque_creation_validation_rejet_et_suppression(client, make_user):
    u = make_user("fermee")
    validee = _ecriture_validee(client, u, date="2026-09-10")
    rejetee = _creer(client, u, date="2026-09-11").json()
    client.post(f"{API}/entries/{rejetee['id']}/reject", headers=u["h"])
    p = _periode(client, u, "2026-09-01")
    assert client.post(f"{API}/periods/{p['id']}/close", headers=u["h"]).json()["status"] == "closed"

    assert _creer(client, u, date="2026-09-20").status_code == 409
    assert client.delete(f"{API}/entries/{rejetee['id']}", headers=u["h"]).status_code == 409
    assert client.post(f"{API}/entries/{validee['id']}/reject", headers=u["h"]).status_code == 409
    # The other periods stay open
    assert _creer(client, u, date="2026-08-31").status_code == 200


def test_reouverture_reservee_a_l_administrateur_avec_motif(client, make_user):
    u = make_user("rouvrir")
    p = _periode(client, u, "2026-07-01")
    client.post(f"{API}/periods/{p['id']}/close", headers=u["h"])
    _role(u, "manager")
    assert client.post(f"{API}/periods/{p['id']}/reopen", headers=u["h"], json={"motif": "Oubli"}).status_code == 403
    _role(u, "org_admin")
    assert client.post(f"{API}/periods/{p['id']}/reopen", headers=u["h"], json={}).status_code == 422
    r = client.post(f"{API}/periods/{p['id']}/reopen", headers=u["h"], json={"motif": "Facture oubliée"})
    assert r.status_code == 200 and r.json()["status"] == "open"
    with SessionLocal() as db:
        log = (db.query(AuditLog).filter(AuditLog.user_id == uuid.UUID(u["user"]["id"]),
                                         AuditLog.action == "accounting.period_reopen").one())
        assert log.details == {"period": "2026-07-01", "motif": "Facture oubliée"}


def test_periode_d_une_autre_organisation_404(client, make_user):
    a, b = make_user("pera"), make_user("perb")
    p = _periode(client, b, "2026-06-01")
    assert client.post(f"{API}/periods/{p['id']}/close", headers=a["h"]).status_code == 404


# ---------------------------------------------------------------- validated entry: never modified

def test_ecriture_validee_ni_rejetee_ni_supprimee(client, make_user):
    u = make_user("definitive")
    e = _ecriture_validee(client, u)
    assert client.post(f"{API}/entries/{e['id']}/reject", headers=u["h"]).status_code == 409
    assert client.delete(f"{API}/entries/{e['id']}", headers=u["h"]).status_code == 409


def test_suppression_d_un_brouillon(client, make_user):
    u = make_user("brouillon")
    e = _creer(client, u).json()
    assert client.delete(f"{API}/entries/{e['id']}", headers=u["h"]).status_code == 200
    assert client.get(f"{API}/entries/{e['id']}", headers=u["h"]).status_code == 404


def test_contre_passation(client, make_user):
    u = make_user("contrepasse")
    origine = _ecriture_validee(client, u, date="2026-11-15")
    # The original's period can be closed: the reversal is dated in an open period
    client.post(f"{API}/periods/{_periode(client, u, '2026-11-01')['id']}/close", headers=u["h"])
    r = client.post(f"{API}/entries/{origine['id']}/reverse", headers=u["h"],
                    json={"motif": "Montant erroné", "date": "2026-12-05"})
    assert r.status_code == 200, r.text
    cp = r.json()
    assert cp["status"] == "validated" and cp["numero"] == "CA-2026-000002"
    assert cp["reverses_id"] == origine["id"] and "CA-2026-000001" in cp["label"]
    assert [(ln["account_number"], ln["debit"], ln["credit"]) for ln in cp["lines"]] == [
        ("5711", 0.0, 1000.0), ("701", 1000.0, 0.0)]
    assert client.get(f"{API}/entries/{origine['id']}", headers=u["h"]).json()["reversed_by"] == "CA-2026-000002"
    bal = client.get(f"{API}/balance", headers=u["h"]).json()
    assert all(a["solde_debiteur"] == a["solde_crediteur"] == 0 for a in bal["accounts"])

    deja = client.post(f"{API}/entries/{origine['id']}/reverse", headers=u["h"], json={"motif": "Encore"})
    assert deja.status_code == 409
    assert client.post(f"{API}/entries/{cp['id']}/reverse", headers=u["h"],
                       json={"motif": "Annuler l'annulation"}).status_code == 409


def test_contre_passation_refusee(client, make_user):
    u = make_user("cprefus")
    brouillon = _creer(client, u).json()
    assert client.post(f"{API}/entries/{brouillon['id']}/reverse", headers=u["h"],
                       json={"motif": "Erreur"}).status_code == 409
    e = _ecriture_validee(client, u, date="2026-12-10")
    avant = client.post(f"{API}/entries/{e['id']}/reverse", headers=u["h"],
                        json={"motif": "Erreur", "date": "2026-12-01"})
    assert avant.status_code == 422
    assert client.post(f"{API}/entries/{e['id']}/reverse", headers=u["h"], json={}).status_code == 422
    _role(u, "auditor")
    assert client.post(f"{API}/entries/{e['id']}/reverse", headers=u["h"],
                       json={"motif": "Erreur"}).status_code == 403


def test_liste_des_ecritures_filtrable(client, make_user):
    u = make_user("liste")
    _ecriture_validee(client, u)
    _creer(client, u, journal="OD")
    tout = client.get(f"{API}/entries", headers=u["h"]).json()
    assert tout["total"] == 2
    validees = client.get(f"{API}/entries", headers=u["h"], params={"status": "validated"}).json()
    assert [e["numero"] for e in validees["entries"]] == ["CA-2026-000001"]
    assert client.get(f"{API}/entries", headers=u["h"], params={"status": "bidon"}).status_code == 422


# ---------------------------------------------------------------- migration 0004

def test_migration_0004_numerote_l_existant(tmp_path):
    url = f"sqlite:///{(tmp_path / 'n.db').as_posix()}"
    eng, ids = _base_lot1(url, [("B", "2026-03-02", ANCIEN, "validated"),
                                ("A", "2026-03-01", ANCIEN, "validated"),
                                ("SANS-DATE", None, ANCIEN, "validated"),
                                ("ATTENTE", "2026-03-03", ANCIEN, "pending")])
    command.upgrade(_cfg(url), "head")
    with eng.connect() as c:
        rows = {r.entry_ref: r for r in c.execute(sa.text("SELECT entry_ref, numero, status FROM journal_entries"))}
        assert rows["A"].numero == "OD-2026-000001" and rows["B"].numero == "OD-2026-000002"  # by date
        assert rows["SANS-DATE"].status == "a_corriger" and rows["SANS-DATE"].numero is None
        assert rows["ATTENTE"].numero is None
        assert c.execute(sa.text("SELECT last_number FROM journal_sequences")).scalar() == 2
        assert c.execute(sa.text("SELECT COUNT(*) FROM journals")).scalar() == 5
        assert c.execute(sa.text("SELECT COUNT(*) FROM accounting_periods")).scalar() == 12
    command.downgrade(_cfg(url), "0003")
    with eng.connect() as c:
        statuts = dict(c.execute(sa.text("SELECT entry_ref, status FROM journal_entries")).all())
        assert statuts["SANS-DATE"] == "validated"
        assert "numero" not in {col["name"] for col in sa.inspect(c).get_columns("journal_entries")}
    command.upgrade(_cfg(url), "head")
    eng.dispose()


# ---------------------------------------------------------------- PostgreSQL (CI)

from tests.test_lot2_modele import pg, pg_url  # noqa: E402,F401  (fixture)


@pg
def test_flux_complet_postgresql(pg_url):  # noqa: F811
    """Entry, validation, numbering and reversal with the triggers active."""
    from sqlalchemy.orm import sessionmaker

    from services.ecritures_service import contre_passer, creer_ecriture, valider_ecriture

    eng, _ = _base_lot1(pg_url, [])
    command.upgrade(_cfg(pg_url), "head")
    Session = sessionmaker(bind=eng)
    with Session() as db:
        user = db.query(Profile).one()
        e = creer_ecriture(db, user.organization_id, user, date="2026-12-01", journal_code="CA",
                           lines=[{"account_number": "571", "debit": 500}, {"account_number": "701", "credit": 500}])
        db.flush()
        valider_ecriture(db, e, user)
        db.commit()
        cp = contre_passer(db, e, user, date="2026-12-02", motif="Erreur")
        db.commit()
        assert (e.numero, cp.numero) == ("CA-2026-000001", "CA-2026-000002")
    eng.dispose()
