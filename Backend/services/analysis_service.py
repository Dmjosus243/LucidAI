"""Exécution des analyses en arrière-plan, avec un état persisté en base.

Remplace l'ancien storage.py (dictionnaires en mémoire) : l'état d'une analyse
survit à un redémarrage et est partagé entre plusieurs processus/instances.
Étape suivante recommandée à fort trafic : une vraie file de tâches (Redis + RQ/arq).
"""
import datetime
import logging
import uuid
from pathlib import Path

from config import config
from database import Analysis, SessionLocal, Upload, utcnow
from engine.preprocessing import prepare_dataframe, read_tabular
from engine.rules_engine import ENGINE_VERSION, AuditSettings

logger = logging.getLogger(__name__)


def report_path_for(analysis_id) -> Path:
    return config.REPORTS_DIR / f"{uuid.UUID(str(analysis_id))}.pdf"


def _safe_unlink(path: str | Path | None) -> None:
    if not path:
        return
    try:
        p = Path(path).resolve()
        if config.DATA_DIR in p.parents:
            p.unlink(missing_ok=True)
    except OSError:
        logger.warning("Suppression impossible : %s", path)


def run_analysis(analysis_id: str) -> None:
    """Appelée en tâche de fond. Ouvre sa propre session (celle de la requête est fermée)."""
    from agents.orchestrator import orchestrator  # import tardif : charge LangGraph

    db = SessionLocal()
    try:
        analysis = db.get(Analysis, uuid.UUID(analysis_id))
        if not analysis:
            return
        upload = db.get(Upload, uuid.UUID(analysis.file_id))
        if not upload:
            raise RuntimeError("Fichier source introuvable")

        content = Path(upload.storage_path).read_bytes()
        prepared = prepare_dataframe(read_tabular(content, upload.filename))

        result = orchestrator.run(
            prepared.df, upload.filename,
            analysis_id=str(analysis.id),
            report_path=str(report_path_for(analysis.id)),
            data_quality=prepared.data_quality,
            settings=AuditSettings(),
            file_sha256=upload.sha256 or "",
        )

        analysis.status = "done"
        analysis.risk_score = float(result.get("risk_score", 0.0))
        analysis.anomalies = _jsonable(result.get("anomalies", []))
        analysis.data_quality = _jsonable(prepared.data_quality)
        analysis.llm_status = result.get("llm_status", "")
        analysis.engine_version = ENGINE_VERSION
        analysis.report_path = result.get("report_path", "")
        analysis.completed_at = utcnow()
        db.commit()
    except Exception as e:
        db.rollback()
        logger.exception("Analyse %s en échec", analysis_id)
        analysis = db.get(Analysis, uuid.UUID(analysis_id))
        if analysis:
            analysis.status = "error"
            # message générique pour l'utilisateur, détail dans les logs serveur
            analysis.error_message = "Le fichier n'a pas pu être analysé." if not isinstance(e, ValueError) else str(e)[:200]
            analysis.completed_at = utcnow()
            db.commit()
    finally:
        # Minimisation des données : le fichier brut du client est supprimé après analyse
        try:
            analysis = db.get(Analysis, uuid.UUID(analysis_id))
            upload = db.get(Upload, uuid.UUID(analysis.file_id)) if analysis else None
            if upload:
                _safe_unlink(upload.storage_path)
                upload.consumed = True
                db.commit()
        except Exception:
            db.rollback()
        db.close()


def _jsonable(obj):
    """Convertit les types numpy/pandas pour le stockage JSON."""
    import math

    import numpy as np
    import pandas as pd

    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        return None if math.isnan(float(obj)) else float(obj)
    if isinstance(obj, (pd.Timestamp, datetime.datetime, datetime.date)):
        return None if pd.isna(obj) else obj.isoformat()
    if obj is pd.NaT:
        return None
    return obj


def cleanup_expired_uploads() -> int:
    """Supprime les fichiers importés mais jamais analysés après UPLOAD_TTL_HOURS."""
    db = SessionLocal()
    try:
        limit = utcnow() - datetime.timedelta(hours=config.UPLOAD_TTL_HOURS)
        stale = db.query(Upload).filter(Upload.consumed.is_(False), Upload.created_at < limit).all()
        for u in stale:
            _safe_unlink(u.storage_path)
            u.consumed = True
        db.commit()
        return len(stale)
    except Exception:
        db.rollback()
        logger.exception("Nettoyage des fichiers expirés impossible")
        return 0
    finally:
        db.close()
