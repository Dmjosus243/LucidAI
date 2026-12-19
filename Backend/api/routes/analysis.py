import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from api.audit import log_action
from api.dependencies import client_ip, get_analysis_for_user, get_current_user
from api.ratelimit import limiter
from database import Analysis, Profile, Upload, get_db
from services.analysis_service import run_analysis

router = APIRouter()

MAX_CONCURRENT_ANALYSES_PER_USER = 2


@router.post("/analyze/{file_id}")
@limiter.limit("30/hour")
def start_analysis(
    file_id: str, request: Request, background: BackgroundTasks,
    db: Session = Depends(get_db), user: Profile = Depends(get_current_user),
):
    try:
        upload = db.get(Upload, uuid.UUID(file_id))
    except ValueError:
        upload = None
    # Le fichier doit appartenir à l'utilisateur (sinon : 404, on ne révèle rien)
    if not upload or upload.user_id != user.id or upload.consumed:
        raise HTTPException(404, "Fichier non trouvé ou expiré")

    running = db.query(Analysis).filter(
        Analysis.user_id == user.id, Analysis.status.in_(("pending", "processing"))
    ).count()
    if running >= MAX_CONCURRENT_ANALYSES_PER_USER:
        raise HTTPException(429, "Des analyses sont déjà en cours. Patientez avant d'en lancer une autre.")

    analysis = Analysis(
        id=uuid.uuid4(), user_id=user.id, organization_id=user.organization_id,
        file_id=str(upload.id), filename=upload.filename, file_sha256=upload.sha256,
        status="processing",
    )
    upload.consumed = True  # un fichier = une analyse
    db.add(analysis)
    db.commit()

    log_action(db, user.id, "analysis.start",
               {"filename": upload.filename, "analysis_id": str(analysis.id)},
               client_ip(request), user.organization_id)

    background.add_task(run_analysis, str(analysis.id))
    return {"analysis_id": str(analysis.id), "status": "processing"}


@router.get("/results/{analysis_id}")
def get_results(analysis_id: str, db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    a = get_analysis_for_user(db, analysis_id, user)
    if a.status == "done":
        return {
            "status": "done",
            "risk_score": a.risk_score,
            "anomalies": a.anomalies or [],
            "data_quality": a.data_quality or [],
            "llm_status": a.llm_status,
            "engine_version": a.engine_version,
            "filename": a.filename,
        }
    if a.status == "error":
        return {"status": "error", "error": a.error_message or "Une erreur est survenue"}
    return {"status": "pending"}


@router.get("/history")
def get_history(
    db: Session = Depends(get_db), user: Profile = Depends(get_current_user),
    skip: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
):
    analyses = (
        db.query(Analysis).filter(Analysis.user_id == user.id)
        .order_by(Analysis.created_at.desc()).offset(skip).limit(limit).all()
    )
    return [
        {
            "id": str(a.id), "filename": a.filename, "status": a.status, "risk_score": a.risk_score,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a in analyses
    ]
