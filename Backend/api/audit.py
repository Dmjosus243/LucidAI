import logging
import uuid

from sqlalchemy.orm import Session

from database import AuditLog

logger = logging.getLogger("lucidai.audit")


def log_action(
    db: Session,
    user_id,
    action: str,
    details: dict | None = None,
    ip_address: str | None = None,
    organization_id=None,
) -> None:
    """Ajoute une entrée au journal d'audit. Le journal est en ajout seul :
    l'application n'expose aucune route de modification ou de suppression."""
    try:
        entry = AuditLog(
            id=uuid.uuid4(),
            user_id=uuid.UUID(str(user_id)) if user_id else None,
            organization_id=uuid.UUID(str(organization_id)) if organization_id else None,
            action=action,
            details=details or {},
            ip_address=ip_address,
        )
        db.add(entry)
        db.commit()
    except Exception:
        db.rollback()
        # Un échec d'écriture du journal ne doit jamais passer inaperçu
        logger.exception("Impossible d'écrire le journal d'audit (action=%s)", action)
