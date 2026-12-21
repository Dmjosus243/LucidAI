import csv
import io
import secrets
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from api.audit import log_action
from api.dependencies import (
    ALL_ROLES, ASSIGNABLE_BY_ORG_ADMIN, MANAGER_ROLES, Role, client_ip, get_current_user,
    hash_password, is_super_admin, normalize_email, require_org_admin, require_super_admin,
    validate_password_strength,
)
from database import Analysis, AuditLog, Organization, Payment, Profile, get_db, utcnow

router = APIRouter(tags=["admin"])


class InviteRequest(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=120)
    role: str = Role.AUDITOR.value
    password: str | None = Field(default=None, max_length=200)


class UpdateUserRequest(BaseModel):
    role: str | None = None
    is_active: bool | None = None
    full_name: str | None = Field(default=None, max_length=120)


class UpdateOrgRequest(BaseModel):
    # L'abonnement n'est PLUS modifiable ici : seul un paiement vérifié
    # (ou un super_admin via /admin/organizations/{id}/subscription) le change.
    name: str | None = Field(default=None, min_length=1, max_length=120)


class SetSubscriptionRequest(BaseModel):
    tier: str
    days: int = Field(default=30, ge=1, le=3660)


ALLOWED_TIERS = ("free", "pro", "enterprise")


def serialize_user(u: Profile) -> dict:
    return {
        "id": str(u.id),
        "email": u.email,
        "full_name": u.full_name,
        "role": u.role,
        "is_active": u.is_active is not False,
        "organization_id": str(u.organization_id) if u.organization_id else None,
        "created_at": u.created_at.isoformat() if u.created_at else None,
    }


def serialize_org(org: Organization, member_count: int | None = None) -> dict:
    return {
        "id": str(org.id),
        "name": org.name,
        "subscription_tier": org.effective_tier(),
        "subscription_status": org.subscription_status,
        "subscription_expires_at": org.subscription_expires_at.isoformat() if org.subscription_expires_at else None,
        "created_at": org.created_at.isoformat() if org.created_at else None,
        "member_count": member_count,
    }


def _check_role_assignable(actor: Profile, role: str) -> None:
    if role not in ALL_ROLES:
        raise HTTPException(400, "Rôle invalide")
    if not is_super_admin(actor) and role not in ASSIGNABLE_BY_ORG_ADMIN:
        raise HTTPException(403, "Vous ne pouvez pas attribuer ce rôle")


def _get_target(db: Session, user_id: str) -> Profile:
    try:
        target = db.get(Profile, uuid.UUID(user_id))
    except ValueError:
        target = None
    if not target:
        raise HTTPException(404, "Utilisateur non trouvé")
    return target


def _check_same_org(actor: Profile, target: Profile) -> None:
    if is_super_admin(actor):
        return
    require_org_admin(actor)
    if actor.organization_id is None or target.organization_id != actor.organization_id:
        raise HTTPException(404, "Utilisateur non trouvé")
    if is_super_admin(target):
        raise HTTPException(403, "Action interdite sur ce compte")


@router.get("/users")
def list_users(db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    if is_super_admin(user):
        users = db.query(Profile).order_by(Profile.created_at.desc()).all()
    else:
        require_org_admin(user)
        if not user.organization_id:
            return []
        users = db.query(Profile).filter(Profile.organization_id == user.organization_id).all()
    return [serialize_user(u) for u in users]


@router.post("/users")
def invite_user(
    req: InviteRequest, request: Request,
    db: Session = Depends(get_db), user: Profile = Depends(get_current_user),
):
    require_org_admin(user)
    if not user.organization_id:
        raise HTTPException(400, "Vous n'avez pas d'organisation")
    _check_role_assignable(user, req.role)

    email = normalize_email(req.email)
    if db.query(Profile).filter(Profile.email == email).first():
        raise HTTPException(400, "Cet email est déjà utilisé")

    if req.password:
        validate_password_strength(req.password)
        temp_password = req.password
    else:
        temp_password = secrets.token_urlsafe(12)

    member = Profile(
        id=uuid.uuid4(),
        organization_id=user.organization_id,
        email=email,
        hashed_password=hash_password(temp_password),
        full_name=req.full_name.strip(),
        role=req.role,
        is_active=True,
        token_version=0,
        invited_by=user.id,
    )
    db.add(member)
    db.commit()

    log_action(db, user.id, "user.invite", {"email": email, "role": req.role},
               client_ip(request), user.organization_id)

    result = serialize_user(member)
    # Affiché une seule fois à l'administrateur ; jamais journalisé.
    result["temporary_password"] = temp_password
    return result


@router.patch("/users/{user_id}")
def update_user(
    user_id: str, req: UpdateUserRequest, request: Request,
    db: Session = Depends(get_db), user: Profile = Depends(get_current_user),
):
    target = _get_target(db, user_id)
    _check_same_org(user, target)

    changes = []
    if req.role is not None and req.role != target.role:
        if target.id == user.id:
            raise HTTPException(400, "Vous ne pouvez pas modifier votre propre rôle")
        _check_role_assignable(user, req.role)
        target.role = req.role
        target.token_version = int(target.token_version or 0) + 1
        changes.append(f"role -> {req.role}")

    if req.is_active is not None and req.is_active != target.is_active:
        if target.id == user.id:
            raise HTTPException(400, "Vous ne pouvez pas modifier votre propre statut")
        target.is_active = req.is_active
        target.token_version = int(target.token_version or 0) + 1
        changes.append("activé" if req.is_active else "désactivé")

    if req.full_name is not None:
        target.full_name = req.full_name.strip()
        changes.append("nom modifié")

    db.commit()
    log_action(db, user.id, "user.update", {"target": target.email, "changes": changes},
               client_ip(request), user.organization_id)
    return serialize_user(target)


@router.delete("/users/{user_id}")
def deactivate_user(
    user_id: str, request: Request,
    db: Session = Depends(get_db), user: Profile = Depends(get_current_user),
):
    target = _get_target(db, user_id)
    if target.id == user.id:
        raise HTTPException(400, "Vous ne pouvez pas désactiver votre propre compte")
    _check_same_org(user, target)
    if is_super_admin(target):
        raise HTTPException(400, "Impossible de désactiver un super_admin")

    target.is_active = False
    target.token_version = int(target.token_version or 0) + 1
    db.commit()
    log_action(db, user.id, "user.deactivate", {"target": target.email},
               client_ip(request), user.organization_id)
    return {"ok": True}


@router.get("/organizations/me")
def get_my_organization(db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    if not user.organization_id:
        return None
    org = db.get(Organization, user.organization_id)
    if not org:
        raise HTTPException(404, "Organisation non trouvée")
    count = db.query(Profile).filter(Profile.organization_id == org.id).count()
    return serialize_org(org, count)


@router.patch("/organizations/me")
def update_my_organization(
    req: UpdateOrgRequest, request: Request,
    db: Session = Depends(get_db), user: Profile = Depends(get_current_user),
):
    require_org_admin(user)
    if not user.organization_id:
        raise HTTPException(400, "Vous n'avez pas d'organisation")
    org = db.get(Organization, user.organization_id)
    if not org:
        raise HTTPException(404, "Organisation non trouvée")

    if req.name is not None:
        org.name = req.name.strip()
    db.commit()
    log_action(db, user.id, "org.update", {"name": org.name}, client_ip(request), org.id)
    count = db.query(Profile).filter(Profile.organization_id == org.id).count()
    return serialize_org(org, count)


@router.get("/analyses/org")
def get_org_analyses(db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    if user.role not in MANAGER_ROLES:
        raise HTTPException(403, "Réservé au manager ou à l'administrateur")
    if not user.organization_id:
        return []
    analyses = (
        db.query(Analysis)
        .filter(Analysis.organization_id == user.organization_id)
        .order_by(Analysis.created_at.desc())
        .limit(100)
        .all()
    )
    return [
        {
            "id": str(a.id),
            "filename": a.filename,
            "status": a.status,
            "risk_score": a.risk_score,
            "user_id": str(a.user_id) if a.user_id else None,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a in analyses
    ]


def _scoped_audit_query(db: Session, user: Profile):
    """Journal d'audit visible par l'utilisateur : tout pour le super_admin, sinon
    uniquement son organisation (réservé à l'administrateur de l'organisation)."""
    query = db.query(AuditLog)
    if is_super_admin(user):
        return query
    require_org_admin(user)
    if not user.organization_id:
        return query.filter(False)
    member_ids = db.query(Profile.id).filter(Profile.organization_id == user.organization_id)
    return query.filter(
        (AuditLog.organization_id == user.organization_id) | (AuditLog.user_id.in_(member_ids))
    )


def _serialize_log(log_entry: AuditLog) -> dict:
    return {
        "id": str(log_entry.id),
        "user_id": str(log_entry.user_id) if log_entry.user_id else None,
        "action": log_entry.action,
        "details": log_entry.details,
        "ip_address": log_entry.ip_address,
        "created_at": log_entry.created_at.isoformat() if log_entry.created_at else None,
    }


def _csv_cell(value) -> str:
    """Neutralise l'injection de formules (=, +, -, @) à l'ouverture dans un tableur."""
    text = "" if value is None else str(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


@router.get("/audit-logs")
def get_audit_logs(
    db: Session = Depends(get_db),
    user: Profile = Depends(get_current_user),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    action: str | None = Query(None, max_length=100),
):
    query = _scoped_audit_query(db, user)
    if action:
        query = query.filter(AuditLog.action == action)
    total = query.count()
    logs = query.order_by(AuditLog.created_at.desc()).offset(skip).limit(limit).all()
    return {"total": total, "items": [_serialize_log(log_entry) for log_entry in logs]}


@router.get("/audit-logs/export")
def export_audit_logs(
    request: Request,
    db: Session = Depends(get_db),
    user: Profile = Depends(get_current_user),
    action: str | None = Query(None, max_length=100),
    limit: int = Query(2000, ge=1, le=10000),
):
    query = _scoped_audit_query(db, user)
    if action:
        query = query.filter(AuditLog.action == action)
    logs = query.order_by(AuditLog.created_at.desc()).limit(limit).all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "user_id", "action", "details", "ip_address", "created_at"])
    for log_entry in logs:
        row = _serialize_log(log_entry)
        writer.writerow([_csv_cell(row[k]) for k in ("id", "user_id", "action", "details", "ip_address", "created_at")])
    log_action(db, user.id, "audit.export", {"count": len(logs)}, client_ip(request), user.organization_id)
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit_logs.csv"'},
    )


# ---------- Super administrateur de la plateforme ----------

@router.get("/admin/stats")
def get_admin_stats(db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    require_super_admin(user)
    avg_risk = db.query(func.avg(Analysis.risk_score)).scalar() or 0
    by_tier = db.query(Organization.subscription_tier, func.count()).group_by(Organization.subscription_tier).all()
    by_role = db.query(Profile.role, func.count()).group_by(Profile.role).all()
    return {
        "total_users": db.query(Profile).count(),
        "total_organizations": db.query(Organization).count(),
        "total_analyses": db.query(Analysis).count(),
        "avg_risk_score": round(float(avg_risk), 2),
        "organizations_by_tier": {t or "free": c for t, c in by_tier},
        "users_by_role": {r or "auditor": c for r, c in by_role},
    }


@router.get("/admin/organizations")
def list_all_organizations(db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    require_super_admin(user)
    orgs = db.query(Organization).order_by(Organization.created_at.desc()).all()
    members_by_org: dict = {}
    for m in db.query(Profile).order_by(Profile.created_at).all():
        members_by_org.setdefault(m.organization_id, []).append(m)
    counts = dict(
        db.query(Analysis.organization_id, func.count()).group_by(Analysis.organization_id).all()
    )
    result = []
    for org in orgs:
        members = members_by_org.get(org.id, [])
        data = serialize_org(org, len(members))
        data["analyses_count"] = counts.get(org.id, 0)
        data["members"] = [serialize_user(m) for m in members]
        result.append(data)
    return result


@router.post("/admin/organizations/{org_id}/subscription")
def set_subscription(
    org_id: str, req: SetSubscriptionRequest, request: Request,
    db: Session = Depends(get_db), user: Profile = Depends(get_current_user),
):
    """Attribution manuelle d'un abonnement (ex: paiement reçu hors ligne)."""
    require_super_admin(user)
    if req.tier not in ALLOWED_TIERS:
        raise HTTPException(400, "Niveau invalide")
    try:
        org = db.get(Organization, uuid.UUID(org_id))
    except ValueError:
        org = None
    if not org:
        raise HTTPException(404, "Organisation non trouvée")
    from api.routes.billing import activate_subscription
    activate_subscription(org, req.tier, req.days)
    db.commit()
    log_action(db, user.id, "admin.set_subscription",
               {"organization_id": str(org.id), "tier": req.tier, "days": req.days},
               client_ip(request), org.id)
    return serialize_org(org)


@router.get("/admin/payments")
def list_payments(
    status: str | None = None,
    db: Session = Depends(get_db), user: Profile = Depends(get_current_user),
):
    require_super_admin(user)
    q = db.query(Payment)
    if status:
        q = q.filter(Payment.status == status)
    return [
        {
            "reference": p.reference, "organization_id": str(p.organization_id), "plan": p.plan,
            "amount": p.amount, "currency": p.currency, "status": p.status,
            "provider_ref": p.provider_ref,
            "created_at": p.created_at.isoformat() if p.created_at else None,
        }
        for p in q.order_by(Payment.created_at.desc()).limit(200).all()
    ]


@router.post("/admin/payments/{reference}/approve")
def approve_payment(
    reference: str, request: Request,
    db: Session = Depends(get_db), user: Profile = Depends(get_current_user),
):
    """Valide manuellement un paiement 'to_verify' après contrôle sur le tableau de bord MaishaPay."""
    require_super_admin(user)
    payment = db.query(Payment).filter(Payment.reference == reference).first()
    if not payment:
        raise HTTPException(404, "Paiement non trouvé")
    if payment.status == "paid":
        return {"ok": True, "status": "paid"}
    if payment.status not in ("to_verify", "pending"):
        raise HTTPException(400, f"Paiement au statut {payment.status}")
    from api.routes.billing import mark_payment_paid
    mark_payment_paid(db, payment, {"approved_by": str(user.id), "at": utcnow().isoformat()})
    log_action(db, user.id, "billing.payment_approved", {"reference": reference},
               client_ip(request), payment.organization_id)
    return {"ok": True, "status": "paid"}
