from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from api.dependencies import get_analysis_for_user, get_current_user
from config import config
from database import Profile, get_db

router = APIRouter()


@router.get("/report/{analysis_id}/pdf")
def download_report(analysis_id: str, db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    a = get_analysis_for_user(db, analysis_id, user)
    if a.status != "done":
        raise HTTPException(400, "Analyse pas encore terminée")
    path = Path(a.report_path or "").resolve()
    # Le rapport doit se trouver dans le dossier des rapports (pas de chemin arbitraire)
    if not a.report_path or config.REPORTS_DIR.resolve() not in path.parents or not path.exists():
        raise HTTPException(404, "Rapport PDF non trouvé")
    return FileResponse(
        path, media_type="application/pdf", filename=f"lucidai_audit_{a.id}.pdf",
        headers={"Cache-Control": "no-store"},
    )
