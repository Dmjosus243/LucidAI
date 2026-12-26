import datetime
import secrets
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from api.audit import log_action
from api.dependencies import (
    Role, client_ip, create_access_token, get_current_user, hash_otp, hash_password,
    normalize_email, validate_password_strength, verify_password,
)
from api.mailer import send_email
from api.ratelimit import limiter
from database import Organization, PasswordReset, Profile, get_db, utcnow
from services.periodes import creer_journaux
from services.plan_comptable import charger_plan_organisation

router = APIRouter(prefix="/auth", tags=["auth"])

OTP_TTL_MINUTES = 15
OTP_MAX_ATTEMPTS = 5


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)
    full_name: str = Field(min_length=1, max_length=120)


class LoginRequest(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


class ForgotPasswordRequest(BaseModel):
    email: str = Field(max_length=254)


class ResetPasswordRequest(BaseModel):
    email: str = Field(max_length=254)
    otp: str = Field(max_length=12)
    new_password: str = Field(max_length=200)


def user_payload(user: Profile) -> dict:
    return {
        "id": str(user.id),
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
        "organization_id": str(user.organization_id) if user.organization_id else None,
    }


@router.post("/register")
@limiter.limit("5/hour")
def register(req: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    email = normalize_email(req.email)
    validate_password_strength(req.password)
    full_name = req.full_name.strip()

    if db.query(Profile).filter(Profile.email == email).first():
        raise HTTPException(400, "Impossible de créer ce compte avec cet email")

    org = Organization(id=uuid.uuid4(), name=f"Organisation de {full_name}"[:120])
    db.add(org)
    user = Profile(
        id=uuid.uuid4(),
        email=email,
        hashed_password=hash_password(req.password),
        full_name=full_name,
        organization_id=org.id,
        role=Role.ORG_ADMIN.value,
        is_active=True,
        token_version=0,
    )
    db.add(user)
    # Chaque nouvelle organisation reçoit le plan de comptes SYSCOHADA révisé
    charger_plan_organisation(db, org.id)
    creer_journaux(db, org.id)
    db.commit()

    log_action(db, user.id, "register", {"email": email}, client_ip(request), org.id)
    return {"token": create_access_token(user), "user": user_payload(user)}


@router.post("/login")
@limiter.limit("10/minute")
def login(req: LoginRequest, request: Request, db: Session = Depends(get_db)):
    email = normalize_email(req.email)
    user = db.query(Profile).filter(Profile.email == email).first()
    # verify_password est toujours appelé (hash factice si l'email n'existe pas)
    password_ok = verify_password(req.password, user.hashed_password if user else None)
    if not user or not password_ok:
        log_action(db, user.id if user else None, "login.failed", {"email": email}, client_ip(request))
        raise HTTPException(401, "Email ou mot de passe incorrect")
    if user.is_active is False:
        raise HTTPException(403, "Compte désactivé")

    log_action(db, user.id, "login", {}, client_ip(request), user.organization_id)
    return {"token": create_access_token(user), "user": user_payload(user)}


@router.get("/me")
def get_me(user: Profile = Depends(get_current_user)):
    return user_payload(user)


@router.post("/logout-all")
def logout_all(request: Request, db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    """Invalide toutes les sessions ouvertes de l'utilisateur (tous appareils)."""
    user.token_version = int(user.token_version or 0) + 1
    db.commit()
    log_action(db, user.id, "auth.logout_all", {}, client_ip(request), user.organization_id)
    return {"ok": True}


@router.post("/forgot-password")
@limiter.limit("5/hour")
def forgot_password(req: ForgotPasswordRequest, request: Request, db: Session = Depends(get_db)):
    email = normalize_email(req.email)
    user = db.query(Profile).filter(Profile.email == email).first()
    # Même réponse que l'email existe ou non
    if not user or user.is_active is False:
        return {"ok": True}

    db.query(PasswordReset).filter(
        PasswordReset.user_id == user.id, PasswordReset.used.is_(False)
    ).update({"used": True})

    otp = f"{secrets.randbelow(1_000_000):06d}"
    db.add(PasswordReset(
        id=uuid.uuid4(),
        user_id=user.id,
        otp=hash_otp(otp),
        attempts=0,
        expires_at=utcnow() + datetime.timedelta(minutes=OTP_TTL_MINUTES),
        used=False,
    ))
    db.commit()

    log_action(db, user.id, "auth.forgot_password", {}, client_ip(request), user.organization_id)

    send_email(
        to=user.email,
        subject="Réinitialisation de votre mot de passe LucidAI",
        text_body=(
            f"Bonjour,\n\nVotre code de réinitialisation est : {otp}\n\n"
            f"Ce code est valable {OTP_TTL_MINUTES} minutes. Si vous n'êtes pas à l'origine "
            f"de cette demande, ignorez cet email.\n\nL'équipe LucidAI"
        ),
        html_body=(
            "<p>Bonjour,</p><p>Votre code de réinitialisation est :</p>"
            f"<p style='font-size:28px;font-weight:bold;letter-spacing:6px'>{otp}</p>"
            f"<p>Ce code est <strong>valable {OTP_TTL_MINUTES} minutes</strong>. Si vous n'êtes pas "
            "à l'origine de cette demande, ignorez cet email.</p><p>L'équipe LucidAI</p>"
        ),
    )
    return {"ok": True}


INVALID_OTP = "Code invalide ou expiré. Demandez un nouveau code."


@router.post("/reset-password")
@limiter.limit("10/hour")
def reset_password(req: ResetPasswordRequest, request: Request, db: Session = Depends(get_db)):
    email = normalize_email(req.email)
    user = db.query(Profile).filter(Profile.email == email).first()
    if not user:
        raise HTTPException(400, INVALID_OTP)  # même message : pas d'énumération des comptes

    reset = (
        db.query(PasswordReset)
        .filter(PasswordReset.user_id == user.id, PasswordReset.used.is_(False))
        .order_by(PasswordReset.created_at.desc())
        .first()
    )
    if not reset or reset.expires_at < utcnow() or reset.attempts >= OTP_MAX_ATTEMPTS:
        raise HTTPException(400, INVALID_OTP)

    if not secrets.compare_digest(reset.otp, hash_otp(req.otp)):
        reset.attempts += 1
        if reset.attempts >= OTP_MAX_ATTEMPTS:
            reset.used = True  # code brûlé après 5 erreurs
        db.commit()
        log_action(db, user.id, "auth.reset_password_failed", {"attempts": reset.attempts}, client_ip(request))
        raise HTTPException(400, INVALID_OTP)

    validate_password_strength(req.new_password)

    user.hashed_password = hash_password(req.new_password)
    user.token_version = int(user.token_version or 0) + 1  # déconnecte toutes les sessions
    reset.used = True
    db.commit()

    log_action(db, user.id, "auth.reset_password", {}, client_ip(request), user.organization_id)
    return {"ok": True, "message": "Mot de passe réinitialisé avec succès"}
