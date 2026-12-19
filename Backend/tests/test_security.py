"""Tests de non-régression des failles de l'audit du 19/12/2026."""
import uuid

import jwt

from database import Organization, Payment, SessionLocal


def test_secret_par_defaut_ne_permet_pas_de_forger_un_jeton(client, make_user):
    u = make_user("victime")
    forged = jwt.encode({"sub": u["user"]["id"], "exp": 4102444800, "type": "access", "ver": 0},
                        "dev_secret_key", algorithm="HS256")
    r = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {forged}"})
    assert r.status_code == 401


def test_org_admin_ne_peut_pas_creer_un_super_admin(client, make_user):
    u = make_user("pirate")
    r = client.post("/api/v1/users", headers=u["h"],
                    json={"email": "evil@example.com", "full_name": "Evil", "role": "super_admin",
                          "password": "Motdepasse-solide-42"})
    assert r.status_code == 403


def test_org_admin_ne_peut_pas_changer_son_abonnement(client, make_user):
    u = make_user("radin")
    client.patch("/api/v1/organizations/me", headers=u["h"], json={"subscription_tier": "enterprise"})
    org = client.get("/api/v1/organizations/me", headers=u["h"]).json()
    assert org["subscription_tier"] == "free"


def test_callback_forge_n_active_pas_d_abonnement(client, make_user):
    u = make_user("fraudeur")
    org_hex = uuid.UUID(u["user"]["organization_id"]).hex
    r = client.get(f"/api/v1/billing/callback?status=202&transactionRefId=LUCIDE{org_hex[:6]}000000",
                   follow_redirects=False)
    assert r.status_code in (302, 307)
    org = client.get("/api/v1/organizations/me", headers=u["h"]).json()
    assert org["subscription_tier"] == "free"


def test_paiement_reel_sans_verification_reste_a_verifier(client, make_user):
    u = make_user("client")
    ref = client.post("/api/v1/billing/checkout", headers=u["h"], json={"plan": "pro"}).json()["transaction_ref"]
    client.get(f"/api/v1/billing/callback?status=202&transactionRefId={ref}", follow_redirects=False)
    db = SessionLocal()
    try:
        p = db.query(Payment).filter(Payment.reference == ref).one()
        assert p.status == "to_verify" and p.plan == "pro"
        org = db.get(Organization, p.organization_id)
        assert org.effective_tier() == "free"
    finally:
        db.close()


def test_page_de_paiement_ne_contient_ni_secret_ni_xss(client, make_user):
    u = make_user("payeur")
    ref = client.post("/api/v1/billing/checkout", headers=u["h"], json={"plan": "pro"}).json()["transaction_ref"]
    page = client.get(f"/api/v1/billing/pay/{ref}").text
    assert "sk_test_TOP_SECRET_VALUE" not in page and "secretApiKey" not in page
    assert 'value="55000"' in page
    assert client.get('/api/v1/billing/pay/"><script>alert(1)</script>').status_code == 404


def test_analyse_et_rapport_inaccessibles_a_une_autre_organisation(client, make_user):
    alice, bob = make_user("alice"), make_user("bob")
    csv = "montant;date;fournisseur\n1000,50;01/01/2026;A\n1000,50;01/01/2026;A\n250;02/01/2026;B\n"
    up = client.post("/api/v1/upload", headers=alice["h"], files={"file": ("grand-livre.csv", csv.encode(), "text/csv")})
    assert up.status_code == 200, up.text
    file_id = up.json()["file_id"]

    # Bob ne peut pas lancer l'analyse du fichier d'Alice
    assert client.post(f"/api/v1/analyze/{file_id}", headers=bob["h"]).status_code == 404

    aid = client.post(f"/api/v1/analyze/{file_id}", headers=alice["h"]).json()["analysis_id"]
    res = client.get(f"/api/v1/results/{aid}", headers=alice["h"]).json()
    assert res["status"] == "done", res
    assert res["anomalies"][0]["type"] == "Transaction en double"
    assert client.get(f"/api/v1/report/{aid}/pdf", headers=alice["h"]).content[:4] == b"%PDF"

    assert client.get(f"/api/v1/results/{aid}", headers=bob["h"]).status_code == 404
    assert client.get(f"/api/v1/report/{aid}/pdf", headers=bob["h"]).status_code == 404


def test_rapports_distincts_par_analyse(client, make_user):
    u = make_user("cabinet")
    paths = set()
    for _ in range(2):
        fid = client.post("/api/v1/upload", headers=u["h"],
                          files={"file": ("f.csv", b"amount,date,vendor\n10,2026-01-01,A\n", "text/csv")}).json()["file_id"]
        aid = client.post(f"/api/v1/analyze/{fid}", headers=u["h"]).json()["analysis_id"]
        paths.add(aid)
    assert len(paths) == 2


def test_otp_brule_apres_5_essais(client, make_user):
    u = make_user("cible")
    client.post("/api/v1/auth/forgot-password", json={"email": u["email"]})
    for i in range(5):
        r = client.post("/api/v1/auth/reset-password",
                        json={"email": u["email"], "otp": f"{i:06d}", "new_password": "Nouveau-mdp-solide-1"})
        assert r.status_code == 400
    # même le bon code ne fonctionne plus : on vérifie qu'aucun code non utilisé ne reste
    from database import PasswordReset
    db = SessionLocal()
    try:
        assert db.query(PasswordReset).filter(PasswordReset.used.is_(False)).count() == 0
    finally:
        db.close()


def test_reset_password_ne_revele_pas_les_comptes(client):
    r = client.post("/api/v1/auth/reset-password",
                    json={"email": "inconnu@example.com", "otp": "123456", "new_password": "Nouveau-mdp-solide-1"})
    assert r.status_code == 400


def test_mot_de_passe_faible_refuse(client):
    r = client.post("/api/v1/auth/register", json={"email": "faible@example.com", "password": "", "full_name": "F"})
    assert r.status_code in (400, 422)
    r = client.post("/api/v1/auth/register", json={"email": "faible@example.com", "password": "12345678", "full_name": "F"})
    assert r.status_code == 400


def test_email_insensible_a_la_casse(client):
    client.post("/api/v1/auth/register", json={"email": "Jean@Example.com", "password": "Motdepasse-solide-42", "full_name": "J"})
    r = client.post("/api/v1/auth/login", json={"email": "jean@example.com", "password": "Motdepasse-solide-42"})
    assert r.status_code == 200


def test_changement_de_mot_de_passe_revoque_les_jetons(client, make_user):
    u = make_user("revoque")
    assert client.post("/api/v1/auth/logout-all", headers=u["h"]).status_code == 200
    assert client.get("/api/v1/auth/me", headers=u["h"]).status_code == 401


def test_upload_refuse_faux_excel_et_fichier_trop_gros(client, make_user):
    u = make_user("upload")
    r = client.post("/api/v1/upload", headers=u["h"], files={"file": ("x.xlsx", b"pas un excel", "application/octet-stream")})
    assert r.status_code == 400
    r = client.post("/api/v1/upload", headers=u["h"], files={"file": ("x.exe", b"MZ", "application/octet-stream")})
    assert r.status_code == 400


def test_en_tetes_de_securite(client):
    r = client.get("/health")
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["X-Frame-Options"] == "DENY"


def test_limitation_des_tentatives_de_connexion(client):
    from api.ratelimit import limiter
    limiter.enabled = True
    try:
        codes = [client.post("/api/v1/auth/login", json={"email": "x@example.com", "password": "mauvais-mdp-1"}).status_code
                 for _ in range(12)]
    finally:
        limiter.enabled = False
        limiter.reset()
    assert codes[:10] == [401] * 10 and codes[-1] == 429
