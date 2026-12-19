"""
Paiement des abonnements via MaishaPay.

Principes de sécurité appliqués :
1. Chaque tentative est enregistrée en base (table payments) AVANT la redirection,
   avec une référence aléatoire non devinable.
2. Le retour de MaishaPay (callback) n'active JAMAIS un plan sur la seule foi des
   paramètres d'URL : il retrouve le paiement par sa référence exacte, puis le fait
   vérifier côté serveur (MAISHAPAY_VERIFY_URL). Sans vérification possible, le
   paiement passe en "to_verify" et un super_admin le valide manuellement.
3. La clé secrète MaishaPay n'est jamais envoyée au navigateur (sauf option
   explicite MAISHAPAY_FORM_SENDS_SECRET, déconseillée).
4. Toutes les valeurs insérées dans la page HTML sont échappées.
"""
import datetime
import html
import logging
import secrets
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.audit import log_action
from api.dependencies import client_ip, get_current_user, require_org_admin
from api.ratelimit import limiter
from config import config
from database import Organization, Payment, Profile, get_db, utcnow

logger = logging.getLogger(__name__)
router = APIRouter(tags=["billing"])

CURRENCY = "CDF"
PLANS = {
    "pro": {"label": "Pro", "amount": 55000, "tier": "pro"},
    "enterprise": {"label": "Enterprise", "amount": 142000, "tier": "enterprise"},
}
MAISHAPAY_CHECKOUT_URL = "https://marchand.maishapay.online/payment/vers1.0/merchant/checkout"
PAYMENT_LINK_TTL = datetime.timedelta(minutes=30)


class CheckoutRequest(BaseModel):
    plan: str


def activate_subscription(org: Organization, tier: str, days: int | None = None) -> None:
    """Active (ou prolonge) un abonnement. Un paiement prolonge à partir de la date
    d'expiration actuelle si l'abonnement est encore valide."""
    days = days or config.SUBSCRIPTION_DAYS
    now = utcnow()
    start = org.subscription_expires_at if (
        org.subscription_expires_at and org.subscription_expires_at > now and org.subscription_tier == tier
    ) else now
    org.subscription_tier = tier
    org.subscription_status = "active" if tier != "free" else "inactive"
    org.subscription_expires_at = start + datetime.timedelta(days=days) if tier != "free" else None


def mark_payment_paid(db: Session, payment: Payment, payload: dict) -> None:
    """Idempotent : un paiement déjà 'paid' n'active pas une seconde fois l'abonnement."""
    if payment.status == "paid":
        return
    org = db.get(Organization, payment.organization_id)
    if not org:
        raise HTTPException(404, "Organisation non trouvée")
    payment.status = "paid"
    payment.provider_payload = {**(payment.provider_payload or {}), "verification": payload}
    activate_subscription(org, PLANS[payment.plan]["tier"])
    db.commit()


def verify_with_maishapay(payment: Payment) -> bool | None:
    """Interroge MaishaPay côté serveur. Renvoie True (payé, bon montant),
    False (non payé) ou None (vérification impossible : pas d'URL configurée ou erreur).

    À ADAPTER au format exact de l'API de vérification fournie par MaishaPay.
    """
    if not config.MAISHAPAY_VERIFY_URL:
        return None
    try:
        resp = httpx.post(
            config.MAISHAPAY_VERIFY_URL,
            json={"transactionReference": payment.reference},
            headers={
                "publicApiKey": config.MAISHAPAY_PUBLIC_KEY,
                "secretApiKey": config.MAISHAPAY_SECRET_KEY,
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        logger.error("Vérification MaishaPay impossible pour %s : %s", payment.reference, type(e).__name__)
        return None
    status_ok = str(data.get("status", "")).upper() in ("202", "SUCCESS", "SUCCESSFUL", "ACCEPTED")
    amount_ok = int(float(data.get("amount", data.get("montant", -1)))) == payment.amount
    currency_ok = str(data.get("currency", data.get("devise", payment.currency))).upper() == payment.currency
    return status_ok and amount_ok and currency_ok


@router.post("/billing/checkout")
@limiter.limit("10/hour")
def create_checkout(
    req: CheckoutRequest, request: Request,
    db: Session = Depends(get_db), user: Profile = Depends(get_current_user),
):
    require_org_admin(user)
    if not config.MAISHAPAY_PUBLIC_KEY or not config.MAISHAPAY_SECRET_KEY:
        raise HTTPException(503, "Le paiement en ligne n'est pas encore disponible")

    plan = PLANS.get(req.plan)
    if not plan:
        raise HTTPException(400, f"Plan invalide. Choisissez parmi : {', '.join(PLANS)}")
    if not user.organization_id:
        raise HTTPException(400, "Vous n'avez pas d'organisation")

    payment = Payment(
        id=uuid.uuid4(),
        reference="LUCID" + secrets.token_hex(10).upper(),  # 80 bits aléatoires
        organization_id=user.organization_id,
        user_id=user.id,
        plan=req.plan,
        amount=plan["amount"],
        currency=CURRENCY,
        status="pending",
    )
    db.add(payment)
    db.commit()

    log_action(db, user.id, "billing.checkout_started",
               {"plan": req.plan, "reference": payment.reference, "amount": plan["amount"]},
               client_ip(request), user.organization_id)

    checkout_url = f"{config.BACKEND_URL}/api/v1/billing/pay/{payment.reference}"
    return {"checkout_url": checkout_url, "transaction_ref": payment.reference}


@router.get("/billing/pay/{reference}")
@limiter.limit("30/hour")
def payment_page(reference: str, request: Request, db: Session = Depends(get_db)):
    """Page intermédiaire qui soumet automatiquement le formulaire MaishaPay.
    Le montant vient de la base, jamais de l'URL."""
    payment = db.query(Payment).filter(Payment.reference == reference).first()
    if (
        not payment
        or payment.status != "pending"
        or (payment.created_at and payment.created_at + PAYMENT_LINK_TTL < utcnow())
    ):
        raise HTTPException(404, "Lien de paiement invalide ou expiré")
    if not config.MAISHAPAY_PUBLIC_KEY:
        raise HTTPException(503, "Le paiement en ligne n'est pas encore disponible")

    e = lambda v: html.escape(str(v), quote=True)  # noqa: E731
    callback_url = f"{config.BACKEND_URL}/api/v1/billing/callback"
    secret_field = (
        f'<input type="hidden" name="secretApiKey" value="{e(config.MAISHAPAY_SECRET_KEY)}">'
        if config.MAISHAPAY_FORM_SENDS_SECRET else ""
    )

    page = f"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8"><meta name="robots" content="noindex">
<title>Redirection vers le paiement sécurisé</title>
<style>body{{font-family:system-ui,sans-serif;background:#0a0f1a;color:#fff;display:flex;align-items:center;
justify-content:center;height:100vh;margin:0}}.box{{text-align:center}}</style></head>
<body><div class="box"><p>Redirection vers le paiement sécurisé…</p>
<noscript><p>JavaScript est désactivé : cliquez sur le bouton.</p></noscript></div>
<form action="{e(MAISHAPAY_CHECKOUT_URL)}" method="POST" id="payform">
<input type="hidden" name="gatewayMode" value="{e(config.MAISHAPAY_GATEWAY_MODE)}">
<input type="hidden" name="publicApiKey" value="{e(config.MAISHAPAY_PUBLIC_KEY)}">
{secret_field}
<input type="hidden" name="montant" value="{e(payment.amount)}">
<input type="hidden" name="devise" value="{e(payment.currency)}">
<input type="hidden" name="transactionReference" value="{e(payment.reference)}">
<input type="hidden" name="callbackUrl" value="{e(callback_url)}">
<button type="submit">Continuer vers MaishaPay</button>
</form>
<script>document.getElementById('payform').submit();</script>
</body></html>"""
    return Response(
        content=page,
        media_type="text/html",
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                                       "script-src 'unsafe-inline'; form-action https://marchand.maishapay.online",
        },
    )


@router.get("/billing/callback")
@limiter.limit("60/hour")
def billing_callback(request: Request, db: Session = Depends(get_db)):
    """Retour du client depuis MaishaPay. Les paramètres d'URL ne sont PAS dignes de
    confiance : ils servent uniquement à retrouver le paiement."""
    q = request.query_params
    reported_status = q.get("status", "")
    ref = (q.get("transactionRefId") or q.get("ref") or "")[:64]

    payment = db.query(Payment).filter(Payment.reference == ref).first() if ref else None
    result = "echec"

    if payment and payment.status in ("pending", "to_verify"):
        payment.provider_ref = (q.get("operatorRefId") or "")[:128] or payment.provider_ref
        if reported_status == "202":
            verified = verify_with_maishapay(payment)
            if verified is True:
                mark_payment_paid(db, payment, {"source": "maishapay_api"})
                log_action(db, None, "billing.payment_success",
                           {"reference": ref, "plan": payment.plan}, client_ip(request), payment.organization_id)
                result = "succes"
            elif verified is None:
                payment.status = "to_verify"
                db.commit()
                log_action(db, None, "billing.payment_to_verify",
                           {"reference": ref}, client_ip(request), payment.organization_id)
                result = "en_attente"
            else:
                payment.status = "failed"
                db.commit()
                log_action(db, None, "billing.payment_rejected",
                           {"reference": ref}, client_ip(request), payment.organization_id)
        else:
            payment.status = "failed"
            db.commit()
    elif payment and payment.status == "paid":
        result = "succes"
    else:
        log_action(db, None, "billing.callback_unknown_ref", {"reference": ref}, client_ip(request))

    return RedirectResponse(url=f"{config.FRONTEND_URL}/organisation?paiement={result}")


@router.get("/billing/status/{reference}")
def billing_status(reference: str, db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    payment = db.query(Payment).filter(Payment.reference == reference).first()
    if not payment or payment.organization_id != user.organization_id:
        raise HTTPException(404, "Paiement non trouvé")
    return {"reference": payment.reference, "status": payment.status, "plan": payment.plan}
