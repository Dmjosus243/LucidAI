"""Sécurité des routes reprises de feature/audit-ai-2026 (Lot 0).

Chaque test vise une faille du code d'origine : webhook public, compte bancaire
d'une autre organisation, documents/sessions/écritures accessibles d'une
organisation à l'autre, routes comptables non authentifiées.
"""
import io
import secrets
import json
import uuid

import pytest

from api.routes.banking import SIGNATURE_HEADER, webhook_signature
from config import config
from database import BankAccount, JournalEntry, SessionLocal, WebhookEvent

SECRET = secrets.token_urlsafe(32)  # généré à chaque exécution des tests


@pytest.fixture
def webhook_secret(monkeypatch):
    monkeypatch.setattr(config, "BANKING_WEBHOOK_SECRET", SECRET)
    return SECRET


def _post_webhook(client, body: dict, secret: str | None = SECRET, signature: str | None = None):
    raw = json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    if signature is not None:
        headers[SIGNATURE_HEADER] = signature
    elif secret:
        headers[SIGNATURE_HEADER] = webhook_signature(secret, raw)
    return client.post("/api/v1/banking/webhook", content=raw, headers=headers)


# --- Webhook bancaire -----------------------------------------------------------

def test_webhook_desactive_sans_secret(client, monkeypatch):
    monkeypatch.setattr(config, "BANKING_WEBHOOK_SECRET", "")
    r = _post_webhook(client, {"event_id": "e-1"}, secret="nimporte")
    assert r.status_code == 503


def test_webhook_refuse_sans_signature(client, webhook_secret):
    r = _post_webhook(client, {"event_id": "e-2"}, secret=None)
    assert r.status_code == 401


def test_webhook_refuse_signature_fausse(client, webhook_secret):
    r = _post_webhook(client, {"event_id": "e-3"}, secret="mauvais-secret")
    assert r.status_code == 401


def test_webhook_refuse_corps_modifie_apres_signature(client, webhook_secret):
    sig = webhook_signature(SECRET, json.dumps({"event_id": "e-4", "amount": 10}).encode())
    r = _post_webhook(client, {"event_id": "e-4", "amount": 999999}, signature=sig)
    assert r.status_code == 401


def test_webhook_signe_accepte_et_idempotent(client, webhook_secret):
    body = {"event_id": f"evt-{uuid.uuid4().hex}", "event_type": "transaction", "amount": 1500}
    r1 = _post_webhook(client, body)
    assert r1.status_code == 200 and r1.json()["status"] == "processed"
    r2 = _post_webhook(client, body)
    assert r2.status_code == 200 and r2.json()["status"] == "duplicate"


def test_webhook_rattache_par_identifiant_de_compte_et_non_par_libelle(client, make_user, webhook_secret):
    a, b = make_user("banqueA"), make_user("banqueB")
    acc_a = client.post("/api/v1/banking/accounts", headers=a["h"], json={"label": "Rawbank"}).json()
    client.post("/api/v1/banking/accounts", headers=b["h"], json={"label": "Rawbank"})
    body = {"event_id": f"evt-{uuid.uuid4().hex}", "account_id": acc_a["id"], "amount": 10}
    r = _post_webhook(client, body)
    assert r.status_code == 200
    with SessionLocal() as db:
        ev = db.get(WebhookEvent, uuid.UUID(r.json()["event_id"]))
        assert str(ev.organization_id) == a["user"]["organization_id"]
    # L'ancien champ "account" (libellé, ambigu entre organisations) n'est plus utilisé
    body2 = {"event_id": f"evt-{uuid.uuid4().hex}", "account": "Rawbank"}
    r2 = _post_webhook(client, body2)
    with SessionLocal() as db:
        assert db.get(WebhookEvent, uuid.UUID(r2.json()["event_id"])).organization_id is None


# --- Isolation entre organisations --------------------------------------------------

def test_releve_ne_peut_pas_viser_le_compte_d_une_autre_organisation(client, make_user):
    a, b = make_user("reconA"), make_user("reconB")
    acc_b = client.post("/api/v1/banking/accounts", headers=b["h"], json={"label": "Compte B"}).json()
    csv = b"date,libelle,montant\n2026-01-05,Vente,1000\n"
    r = client.post("/api/v1/recon/import", headers=a["h"], params={"account_id": acc_b["id"]},
                    files={"file": ("releve.csv", io.BytesIO(csv), "text/csv")})
    assert r.status_code == 200, r.text
    assert r.json()["account_id"] != acc_b["id"]
    with SessionLocal() as db:
        acc = db.get(BankAccount, uuid.UUID(r.json()["account_id"]))
        assert str(acc.organization_id) == a["user"]["organization_id"]


def test_document_ocr_d_une_autre_organisation_renvoie_404(client, make_user):
    a, b = make_user("ocrA"), make_user("ocrB")
    csv = b"fournisseur,date,montant\nSNEL,2026-01-05,150000\n"
    doc = client.post("/api/v1/ocr/upload", headers=a["h"],
                      files={"file": ("f.csv", io.BytesIO(csv), "text/csv")})
    assert doc.status_code == 200, doc.text
    r = client.post(f"/api/v1/ocr/documents/{doc.json()['id']}/reject", headers=b["h"])
    assert r.status_code == 404


def test_identifiant_mal_forme_renvoie_422_et_non_500(client, make_user):
    a = make_user("malforme")
    r = client.post("/api/v1/ocr/documents/pas-un-uuid/reject", headers=a["h"])
    assert r.status_code == 422


def test_session_de_chat_d_une_autre_organisation_renvoie_404(client, make_user):
    a, b = make_user("chatA"), make_user("chatB")
    s = client.post("/api/v1/chat/sessions", headers=a["h"], json={"title": "Privé"}).json()
    r = client.get(f"/api/v1/chat/sessions/{s['id']}/messages", headers=b["h"])
    assert r.status_code == 404


def test_ecriture_predite_d_une_autre_organisation_renvoie_404(client, make_user):
    a, b = make_user("predA"), make_user("predB")
    r = client.post("/api/v1/predict/from-cash", headers=a["h"],
                    json={"operations": [{"description": "Vente comptoir", "amount": 1000, "direction": "in"}]})
    assert r.status_code == 200, r.text
    entry_id = r.json()["created"][0]["id"]
    assert client.post(f"/api/v1/predict/{entry_id}/validate", headers=b["h"]).status_code == 404
    with SessionLocal() as db:
        assert db.get(JournalEntry, uuid.UUID(entry_id)).status == "pending"


# --- OCR : plus d'échec silencieux --------------------------------------------------

def test_ocr_image_sans_moteur_renvoie_erreur_explicite(client, make_user):
    a = make_user("ocrimg")
    r = client.post("/api/v1/ocr/upload", headers=a["h"],
                    files={"file": ("ticket.png", io.BytesIO(b"\x89PNG fausse image"), "image/png")})
    assert r.status_code == 422
    assert "Saisissez la pièce manuellement" in r.json()["detail"]


def test_ocr_refuse_fichier_trop_volumineux(client, make_user, monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 1)
    a = make_user("ocrgros")
    gros = b"a" * (1024 * 1024 + 10)
    r = client.post("/api/v1/ocr/upload", headers=a["h"],
                    files={"file": ("gros.txt", io.BytesIO(gros), "text/plain")})
    assert r.status_code == 413


# --- Routes comptables : non exposées tant qu'elles ne sont pas protégées (Lot 1) ---

def test_routes_comptables_non_exposees(client):
    org = uuid.uuid4()
    for path in ("ledger", "balance", "journal", "income-statement", "balance-sheet"):
        assert client.get(f"/api/v1/accounting/{path}/{org}").status_code == 404


# --- Journal d'audit -------------------------------------------------------------------

def test_cellule_csv_neutralise_les_formules():
    from api.routes.admin import _csv_cell
    for dangereux in ("=HYPERLINK(1)", "+1", "-1+2", "@SUM(A1)"):
        assert _csv_cell(dangereux).startswith("'")
    assert _csv_cell("upload.file") == "upload.file"
    assert _csv_cell(None) == ""


def test_export_csv_audit(client, make_user):
    from api.audit import log_action
    a = make_user("exportcsv")
    with SessionLocal() as db:
        log_action(db, a["user"]["id"], "=CMD()", {}, None, a["user"]["organization_id"])
    r = client.get("/api/v1/audit-logs/export", headers=a["h"])
    assert r.status_code == 200
    assert "'=CMD()" in r.text
    assert ",=CMD()" not in r.text


def test_journal_audit_pagine(client, make_user):
    a = make_user("auditpage")
    r = client.get("/api/v1/audit-logs", headers=a["h"], params={"limit": 1})
    assert r.status_code == 200
    data = r.json()
    assert set(data) == {"total", "items"} and len(data["items"]) <= 1
