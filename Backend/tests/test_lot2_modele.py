"""Lot 2a : lignes en table, Numeric, dates DATE, devises, contraintes et migrations Alembic.

Les tests PostgreSQL (déclencheurs débit = crédit, immuabilité) ne tournent que si
TEST_POSTGRES_URL désigne une base de test JETABLE (son nom doit contenir « test ») :
c'est le cas en CI (service postgres).
"""
import os
import uuid
from decimal import Decimal

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import DBAPIError, IntegrityError

from database import ALEMBIC_INI, JournalEntry, JournalEntryLine, SessionLocal
from engine.ecritures import convertir_en_cdf, normaliser_lignes

API = "/api/v1/accounting"


def _ecrire(client, u, lignes, *, date="2026-12-10", currency="CDF", valider=True):
    r = client.post(f"{API}/entries", headers=u["h"], json={
        "date": date, "label": "Test", "journal_code": "OD", "currency": currency,
        "lines": [{"account_number": c, "debit": d, "credit": k} for c, d, k in lignes]})
    if r.status_code != 200 or not valider:
        return r
    assert client.post(f"{API}/entries/{r.json()['id']}/validate", headers=u["h"]).status_code == 200
    return r


# ---------------------------------------------------------------- modèle

def test_montants_exacts_en_numeric(client, make_user):
    u = make_user("numeric")
    # 0,1 + 0,2 en float vaut 0,30000000000000004 : le stockage Numeric reste exact
    _ecrire(client, u, [("5711", 0.1, 0), ("5711", 0.2, 0), ("701", 0, 0.3)])
    bal = client.get(f"{API}/balance", headers=u["h"]).json()
    assert bal["is_balanced"] is True and bal["totals"]["total_debit"] == 0.3
    with SessionLocal() as db:
        ln = db.query(JournalEntryLine).join(JournalEntry).filter(
            JournalEntry.organization_id == uuid.UUID(u["user"]["organization_id"])).all()
        assert sorted(x.debit + x.credit for x in ln) == [Decimal("0.10"), Decimal("0.20"), Decimal("0.30")]


def test_date_illisible_refusee_422(client, make_user):
    u = make_user("datebad")
    r = _ecrire(client, u, [("5711", 100, 0), ("701", 0, 100)], date="31/31/2026", valider=False)
    assert r.status_code == 422 and "Date illisible" in r.json()["detail"]


def test_filtre_de_periode_sur_la_date(client, make_user):
    u = make_user("periode")
    _ecrire(client, u, [("5711", 100, 0), ("701", 0, 100)], date="2026-11-30")
    _ecrire(client, u, [("5711", 200, 0), ("701", 0, 200)], date="2026-12-01")
    bal = client.get(f"{API}/balance", headers=u["h"],
                     params={"date_from": "2026-12-01", "date_to": "2026-12-31"}).json()
    assert bal["totals"]["total_debit"] == 200


def test_proposition_de_caisse_renvoie_ses_lignes(client, make_user):
    """Régression : la réponse était construite avant le flush, avec des lignes vides."""
    u = make_user("predlines")
    r = client.post("/api/v1/predict/from-cash", headers=u["h"], json={"operations": [
        {"date": "2026-12-02", "description": "Vente comptoir", "amount": 1000, "direction": "in"}]})
    [e] = r.json()["created"]
    assert {ln["account_number"] for ln in e["lines"]} == {"5711", "701"}


def test_contrainte_ligne_debit_et_credit_refusee_par_la_base(client, make_user):
    u = make_user("check")
    e = _ecrire(client, u, [("5711", 100, 0), ("701", 0, 100)], valider=False).json()
    with SessionLocal() as db:
        ligne = db.query(JournalEntryLine).filter(JournalEntryLine.entry_id == uuid.UUID(e["id"])).first()
        ligne.credit = Decimal("100")  # débit ET crédit sur la même ligne
        with pytest.raises(IntegrityError):
            db.commit()


def test_ecriture_validee_immuable_en_base(client, make_user):
    u = make_user("immuable")
    e = _ecrire(client, u, [("5711", 100, 0), ("701", 0, 100)]).json()
    with SessionLocal() as db:
        with pytest.raises(DBAPIError, match="interdit"):
            db.execute(sa.text("UPDATE journal_entries SET label = 'modifié' WHERE id = :i"),
                       {"i": uuid.UUID(e["id"]).hex})
        db.rollback()
        with pytest.raises(DBAPIError, match="interdit"):
            db.execute(sa.text("DELETE FROM journal_entry_lines WHERE entry_id = :i"), {"i": uuid.UUID(e["id"]).hex})
        db.rollback()


# ---------------------------------------------------------------- devises

def test_conversion_cdf_reste_equilibree_au_centime():
    lignes = normaliser_lignes([{"account_number": "5712", "debit": "100.00"},
                                {"account_number": "701", "credit": "33.33"},
                                {"account_number": "701", "credit": "33.33"},
                                {"account_number": "701", "credit": "33.34"}])
    cdf = convertir_en_cdf(lignes, Decimal("2850.123456"))
    assert sum(ln["debit"] for ln in cdf) == sum(ln["credit"] for ln in cdf) == Decimal("285012.35")
    assert [ln["credit_devise"] for ln in cdf[1:]] == [Decimal("33.33"), Decimal("33.33"), Decimal("33.34")]


def test_ecriture_usd_sans_taux_refusee_422(client, make_user):
    u = make_user("sanstaux")
    r = _ecrire(client, u, [("5712", 10, 0), ("701", 0, 10)], currency="USD", valider=False)
    assert r.status_code == 422 and "taux" in r.json()["detail"]


def test_ecriture_usd_convertie_au_taux_du_jour(client, make_user):
    u = make_user("usd")
    r = client.post(f"{API}/exchange-rates", headers=u["h"], json={
        "rate_date": "2026-12-10", "currency": "USD", "rate": "2850.5", "source": "Taux indicatif BCC"})
    assert r.status_code == 201, r.text
    e = _ecrire(client, u, [("5712", 10, 0), ("701", 0, 10)], currency="USD").json()
    assert e["exchange_rate"] == 2850.5
    assert e["lines"][0] == {"account_number": "5712", "debit": 28505.0, "credit": 0.0, "label": "",
                             "debit_devise": 10.0, "credit_devise": 0.0}
    gl = {a["account_number"]: a for a in client.get(f"{API}/ledger", headers=u["h"]).json()["accounts"]}
    assert gl["5712"]["balance"] == 28505.0  # les états sont en CDF


def test_taux_unique_par_jour_et_isole_par_organisation(client, make_user):
    a, b = make_user("tauxa"), make_user("tauxb")
    corps = {"rate_date": "2026-12-11", "currency": "USD", "rate": 2840, "source": "BCC"}
    assert client.post(f"{API}/exchange-rates", headers=a["h"], json=corps).status_code == 201
    assert client.post(f"{API}/exchange-rates", headers=a["h"], json=corps).status_code == 409
    assert client.post(f"{API}/exchange-rates", headers=b["h"], json=corps).status_code == 201
    assert len(client.get(f"{API}/exchange-rates", headers=a["h"]).json()) == 1
    for mauvais in ({**corps, "rate": 0}, {**corps, "rate": -1}, {**corps, "currency": "CDF"},
                    {**corps, "currency": "EUR"}):
        assert client.post(f"{API}/exchange-rates", headers=a["h"], json=mauvais).status_code == 422


# ---------------------------------------------------------------- démarrage

def test_base_de_test_a_jour_apres_init_db():
    from database import version_base
    actuelle, head = version_base()
    assert actuelle == head == "0005"


def test_production_refuse_de_demarrer_si_la_base_n_est_pas_a_jour(monkeypatch):
    import database
    monkeypatch.setattr(database.config, "IS_DEV", False)
    monkeypatch.setattr(database, "version_base", lambda: ("0002", "0003"))
    monkeypatch.setattr(database, "migrer_base", lambda: pytest.fail("aucune migration en production"))
    with pytest.raises(RuntimeError, match="alembic upgrade head"):
        database.init_db()


# ---------------------------------------------------------------- migrations

def _cfg(url):
    cfg = Config(str(ALEMBIC_INI))
    cfg.attributes["url"] = url
    return cfg


_t = {
    "organizations": sa.table("organizations", sa.column("id", sa.Uuid), sa.column("name", sa.String)),
    "profiles": sa.table("profiles", sa.column("id", sa.Uuid), sa.column("organization_id", sa.Uuid),
                         sa.column("email", sa.String), sa.column("hashed_password", sa.String)),
    "chart": sa.table("chart_of_accounts", sa.column("id", sa.Uuid), sa.column("organization_id", sa.Uuid),
                      sa.column("account_number", sa.String), sa.column("account_name", sa.String)),
    "je": sa.table("journal_entries", sa.column("id", sa.Uuid), sa.column("organization_id", sa.Uuid),
                   sa.column("user_id", sa.Uuid), sa.column("entry_ref", sa.String), sa.column("date", sa.String),
                   sa.column("lines", sa.JSON), sa.column("status", sa.String)),
}

ANCIEN = [{"label": "Vente", "account": "571", "debit": 1500.0, "credit": None, "amount": 1500.0},
          {"label": "Vente", "account": "701", "debit": None, "credit": 1500.0, "amount": 1500.0}]
OCR = [{"label": "Facture SNEL", "amount": 9000.0, "tax_rate": 16}]


def _base_lot1(url, ecritures):
    """Base au schéma des Lots 0/1 (révision 0002) contenant des écritures JSON."""
    command.upgrade(_cfg(url), "0002")
    eng = sa.create_engine(url)
    org, user = uuid.uuid4(), uuid.uuid4()
    with eng.begin() as c:
        c.execute(_t["organizations"].insert().values(id=org, name="Org migration"))
        c.execute(_t["profiles"].insert().values(id=user, organization_id=org, email=f"{org.hex}@example.com",
                                                 hashed_password="x"))
        for num in ("571", "701"):
            c.execute(_t["chart"].insert().values(id=uuid.uuid4(), organization_id=org, account_number=num,
                                                  account_name=num))
        ids = {}
        for ref, date, lines, status in ecritures:
            ids[ref] = uuid.uuid4()
            c.execute(_t["je"].insert().values(id=ids[ref], organization_id=org, user_id=user, entry_ref=ref,
                                               date=date, lines=lines, status=status))
    return eng, ids


def _verifier_aller_retour(url):
    eng, ids = _base_lot1(url, [("ANCIEN-1", "30/11/2026", ANCIEN, "validated"),
                                ("OCR-1", "2026-11-30", OCR, "pending"),
                                ("SANS-DATE", None, ANCIEN, "pending")])
    command.upgrade(_cfg(url), "head")
    with eng.connect() as c:
        rows = {r.entry_ref: r for r in c.execute(sa.text("SELECT id, entry_ref, date, status FROM journal_entries"))}
        assert str(rows["ANCIEN-1"].date) == "2026-11-30" and rows["ANCIEN-1"].status == "validated"
        assert rows["OCR-1"].status == "a_corriger" and rows["SANS-DATE"].date is None
        lignes = c.execute(sa.text(
            "SELECT a.account_number, l.debit, l.credit, l.label FROM journal_entry_lines l "
            "JOIN chart_of_accounts a ON a.id = l.account_id JOIN journal_entries e ON e.id = l.entry_id "
            "WHERE e.entry_ref = 'ANCIEN-1' ORDER BY l.line_no")).all()
        assert [(n, Decimal(d), Decimal(k), lb) for n, d, k, lb in lignes] == [
            ("571", Decimal("1500"), Decimal("0"), "Vente"), ("701", Decimal("0"), Decimal("1500"), "Vente")]
        assert c.execute(sa.text("SELECT COUNT(*) FROM journal_entry_lines l JOIN journal_entries e "
                                 "ON e.id = l.entry_id WHERE e.entry_ref = 'OCR-1'")).scalar() == 0

    command.downgrade(_cfg(url), "0002")
    with eng.connect() as c:
        rows = {r.entry_ref: r for r in c.execute(_t["je"].select())}
    assert rows["ANCIEN-1"].lines == ANCIEN and rows["ANCIEN-1"].date == "30/11/2026"
    assert rows["OCR-1"].lines == OCR and rows["OCR-1"].status == "pending"
    assert rows["SANS-DATE"].date is None
    command.upgrade(_cfg(url), "head")  # et de nouveau vers la dernière version
    eng.dispose()


def test_migration_sqlite_aller_retour(tmp_path):
    _verifier_aller_retour(f"sqlite:///{(tmp_path / 'm.db').as_posix()}")


def test_migration_bloquee_par_une_date_illisible(tmp_path):
    url = f"sqlite:///{(tmp_path / 'd.db').as_posix()}"
    eng, _ = _base_lot1(url, [("BIZARRE", "fin novembre", ANCIEN, "pending")])
    with pytest.raises(RuntimeError, match="BIZARRE : date illisible"):
        command.upgrade(_cfg(url), "head")
    with eng.connect() as c:  # rien n'a été modifié : la base reste en 0002, lignes JSON intactes
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == "0002"
        assert c.execute(_t["je"].select()).one().lines == ANCIEN
    eng.dispose()


def test_retour_avant_0001_interdit(tmp_path):
    url = f"sqlite:///{(tmp_path / 'b.db').as_posix()}"
    command.upgrade(_cfg(url), "0001")
    with pytest.raises(RuntimeError, match="interdit"):
        command.downgrade(_cfg(url), "base")


# ---------------------------------------------------------------- PostgreSQL

PG_URL = os.getenv("TEST_POSTGRES_URL", "")
pg = pytest.mark.skipif(not PG_URL, reason="TEST_POSTGRES_URL non défini (tests PostgreSQL en CI)")


@pytest.fixture
def pg_url():
    if "test" not in sa.engine.make_url(PG_URL).database:
        pytest.fail("TEST_POSTGRES_URL doit désigner une base de test jetable (nom contenant « test »)")
    eng = sa.create_engine(PG_URL)
    with eng.begin() as c:
        c.execute(sa.text("DROP SCHEMA public CASCADE"))
        c.execute(sa.text("CREATE SCHEMA public"))
    eng.dispose()
    return PG_URL


@pg
def test_migration_postgresql_aller_retour(pg_url):
    _verifier_aller_retour(pg_url)


@pg
def test_declencheurs_postgresql(pg_url):
    eng, ids = _base_lot1(pg_url, [("E1", "2026-12-01", ANCIEN, "pending")])
    command.upgrade(_cfg(pg_url), "head")
    e1 = ids["E1"]
    with eng.connect() as c:
        # Déséquilibre introduit puis validation : refusé en fin de transaction
        with pytest.raises(DBAPIError, match="déséquilibrée"):
            with c.begin():
                c.execute(sa.text("UPDATE journal_entry_lines SET credit = 1000 WHERE entry_id = :i AND credit > 0"),
                          {"i": e1})
                c.execute(sa.text("UPDATE journal_entries SET status = 'validated', numero = 'OD-2026-000001' WHERE id = :i"), {"i": e1})
        with c.begin():
            c.execute(sa.text("UPDATE journal_entries SET status = 'validated', numero = 'OD-2026-000001' WHERE id = :i"), {"i": e1})
        for sql in ("UPDATE journal_entries SET label = 'x' WHERE id = :i",
                    "DELETE FROM journal_entries WHERE id = :i",
                    "UPDATE journal_entry_lines SET label = 'x' WHERE entry_id = :i",
                    "DELETE FROM journal_entry_lines WHERE entry_id = :i"):
            with pytest.raises(DBAPIError, match="interdit"):
                with c.begin():
                    c.execute(sa.text(sql), {"i": e1})
    eng.dispose()
