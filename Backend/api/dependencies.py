"""Authentification, rôles et contrôle d'accès multi-organisation."""
import hashlib
import hmac
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum

import bcrypt as _bcrypt
import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from config import config
from database import Analysis, Profile, get_db

security = HTTPBearer(auto_error=False)
ALGORITHM = "HS256"


class Role(str, Enum):
    SUPER_ADMIN = "super_admin"   # administrateur de la plateforme LucidAI
    ORG_ADMIN = "org_admin"       # administrateur d'une organisation cliente
    ADMIN = "admin"               # ancien nom de org_admin (conservé pour compatibilité)
    MANAGER = "manager"
    AUDITOR = "auditor"


ORG_ADMIN_ROLES = {Role.SUPER_ADMIN.value, Role.ORG_ADMIN.value, Role.ADMIN.value}
MANAGER_ROLES = ORG_ADMIN_ROLES | {Role.MANAGER.value}
# Rôles qu'un administrateur d'organisation peut attribuer. super_admin n'en fait JAMAIS partie.
ASSIGNABLE_BY_ORG_ADMIN = {Role.ORG_ADMIN.value, Role.ADMIN.value, Role.MANAGER.value, Role.AUDITOR.value}
ALL_ROLES = {r.value for r in Role}

# --- Mots de passe -------------------------------------------------------------

PASSWORD_MIN_LENGTH = 10
_COMMON_PASSWORDS = {
    "1234567890", "12345678910", "motdepasse", "motdepasse1", "password12", "password123",
    "azertyuiop", "qwertyuiop", "0123456789", "lucidai2026", "administrateur",
}


def validate_password_strength(password: str) -> None:
    if len(password) < PASSWORD_MIN_LENGTH:
        raise HTTPException(400, f"Le mot de passe doit contenir au moins {PASSWORD_MIN_LENGTH} caractères")
    if len(password.encode("utf-8")) > 72:
        raise HTTPException(400, "Le mot de passe ne doit pas dépasser 72 octets")
    if password.lower() in _COMMON_PASSWORDS or len(set(password)) < 4:
        raise HTTPException(400, "Mot de passe trop courant, choisissez-en un autre")
    if password.isdigit() or password.isalpha():
        raise HTTPException(400, "Le mot de passe doit mélanger lettres et chiffres ou symboles")


def hash_password(password: str) -> str:
    return _bcrypt.hashpw(password.encode("utf-8")[:72], _bcrypt.gensalt()).decode("utf-8")


# Hash factice : vérifié quand l'email n'existe pas, pour que le temps de réponse
# ne révèle pas si un compte existe.
_DUMMY_HASH = hash_password(uuid.uuid4().hex)


def verify_password(password: str, hashed: str | None) -> bool:
    try:
        return _bcrypt.checkpw(password.encode("utf-8")[:72], (hashed or _DUMMY_HASH).encode("utf-8"))
    except ValueError:
        return False


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def hash_otp(otp: str) -> str:
    return hmac.new(config.SECRET_KEY.encode(), otp.strip().encode(), hashlib.sha256).hexdigest()


# --- Jetons ----------------------------------------------------------------------

def create_access_token(user: Profile) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "ver": int(user.token_version or 0),
        "iat": now,
        "exp": now + timedelta(minutes=config.ACCESS_TOKEN_MINUTES),
        "type": "access",
    }
    return jwt.encode(payload, config.SECRET_KEY, algorithm=ALGORITHM)


def _unauthorized(detail: str = "Session invalide ou expirée") -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    db: Session = Depends(get_db),
) -> Profile:
    if credentials is None or not credentials.credentials:
        raise _unauthorized("Authentification requise")
    try:
        payload = jwt.decode(
            credentials.credentials, config.SECRET_KEY, algorithms=[ALGORITHM],
            options={"require": ["exp", "sub"]},
        )
        user_id = uuid.UUID(payload["sub"])
    except (jwt.PyJWTError, ValueError, KeyError):
        raise _unauthorized()
    if payload.get("type") != "access":
        raise _unauthorized()

    user = db.get(Profile, user_id)
    if not user:
        raise _unauthorized()
    if user.is_active is False:
        raise HTTPException(status_code=403, detail="Compte désactivé")
    # Révocation : mot de passe changé, rôle modifié ou compte réactivé depuis l'émission
    if int(payload.get("ver", -1)) != int(user.token_version or 0):
        raise _unauthorized()
    return user


# --- Rôles -------------------------------------------------------------------------

def is_super_admin(user: Profile) -> bool:
    return user.role == Role.SUPER_ADMIN.value


def is_org_admin(user: Profile) -> bool:
    return user.role in ORG_ADMIN_ROLES


def is_manager_or_above(user: Profile) -> bool:
    return user.role in MANAGER_ROLES


def require_org_admin(user: Profile) -> None:
    if not is_org_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur de l'organisation")


def require_manager_or_above(user: Profile) -> None:
    if not is_manager_or_above(user):
        raise HTTPException(status_code=403, detail="Réservé au manager ou au-dessus")


def require_super_admin(user: Profile) -> None:
    if not is_super_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur de la plateforme")


# --- Accès aux analyses (une seule règle, utilisée partout) ------------------------------

def get_analysis_for_user(db: Session, analysis_id: str, user: Profile) -> Analysis:
    """Renvoie l'analyse si l'utilisateur y a droit, sinon 404 (on ne révèle pas son existence).

    - l'auteur de l'analyse y a toujours accès ;
    - un manager / administrateur y a accès si elle appartient à SON organisation ;
    - le super_admin a accès à tout.
    """
    try:
        aid = uuid.UUID(str(analysis_id))
    except ValueError:
        raise HTTPException(404, "Analyse non trouvée")
    analysis = db.get(Analysis, aid)
    if not analysis:
        raise HTTPException(404, "Analyse non trouvée")
    if is_super_admin(user) or analysis.user_id == user.id:
        return analysis
    if (
        is_manager_or_above(user)
        and user.organization_id is not None
        and analysis.organization_id == user.organization_id
    ):
        return analysis
    raise HTTPException(404, "Analyse non trouvée")


def client_ip(request: Request | None) -> str | None:
    if request is None or request.client is None:
        return None
    return request.client.host
