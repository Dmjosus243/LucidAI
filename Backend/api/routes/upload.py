import hashlib
import math
import re
import uuid

import pandas as pd
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session

from api.audit import log_action
from api.dependencies import client_ip, get_current_user
from api.ratelimit import limiter
from config import config
from database import Profile, Upload, get_db
from engine.preprocessing import prepare_dataframe, read_tabular
from services.analysis_service import cleanup_expired_uploads

router = APIRouter()

ALLOWED_EXTENSIONS = (".csv", ".xlsx", ".xls")
_XLSX_MAGIC = b"PK\x03\x04"
_XLS_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _safe_filename(name: str) -> str:
    name = (name or "fichier").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[^\w.\- ()À-ÿ]", "_", name).strip() or "fichier"
    return name[:150]


def _check_content(ext: str, content: bytes) -> None:
    if ext == ".xlsx" and not content.startswith(_XLSX_MAGIC):
        raise HTTPException(400, "Le fichier n'est pas un classeur Excel .xlsx valide")
    if ext == ".xls" and not content.startswith(_XLS_MAGIC):
        raise HTTPException(400, "Le fichier n'est pas un classeur Excel .xls valide")
    if ext == ".csv" and (b"\x00" in content[:4096] or content.startswith((_XLSX_MAGIC, _XLS_MAGIC))):
        raise HTTPException(400, "Le fichier n'est pas un CSV texte valide")


def _json_safe(v):
    if isinstance(v, float) and math.isnan(v):
        return None
    if isinstance(v, pd.Timestamp):
        return None if pd.isna(v) else v.strftime("%Y-%m-%d")
    if v is pd.NaT:
        return None
    if hasattr(v, "item"):
        return v.item()
    return v


@router.post("/upload")
@limiter.limit("30/hour")
def upload_file(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: Profile = Depends(get_current_user),
):
    filename = _safe_filename(file.filename)
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, "Format non supporté. Utilisez CSV, XLSX ou XLS.")

    # Lecture bornée : on ne charge jamais plus que la taille maximale en mémoire.
    # (Limitez aussi la taille des requêtes au niveau du proxy : client_max_body_size.)
    max_bytes = config.MAX_UPLOAD_MB * 1024 * 1024
    content = file.file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise HTTPException(413, f"Fichier trop volumineux (maximum {config.MAX_UPLOAD_MB} Mo)")
    if not content:
        raise HTTPException(400, "Fichier vide")
    _check_content(ext, content)

    try:
        prepared = prepare_dataframe(read_tabular(content, filename))
    except Exception:
        raise HTTPException(400, "Le fichier n'a pas pu être lu. Vérifiez son format.")
    if len(prepared.df) > config.MAX_ROWS:
        raise HTTPException(413, f"Trop de lignes (maximum {config.MAX_ROWS})")

    cleanup_expired_uploads()

    file_id = uuid.uuid4()
    path = config.UPLOADS_DIR / f"{file_id}{ext}"
    config.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)

    db.add(Upload(
        id=file_id, user_id=user.id, organization_id=user.organization_id,
        filename=filename, storage_path=str(path), size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(), rows=len(prepared.df),
    ))
    db.commit()

    log_action(db, user.id, "file.upload", {"filename": filename, "rows": len(prepared.df)},
               client_ip(request), user.organization_id)

    preview_cols = [c for c in ("date", "vendor", "amount", "tax_rate", "reference") if c in prepared.df.columns]
    preview = [
        {k: _json_safe(v) for k, v in row.items()}
        for row in prepared.df[preview_cols].head(5).to_dict(orient="records")
    ]
    return {
        "file_id": str(file_id),
        "filename": filename,
        "rows": len(prepared.df),
        "columns": preview_cols,
        "column_mapping": prepared.column_mapping,
        "data_quality": prepared.data_quality,
        "preview": preview,
    }
