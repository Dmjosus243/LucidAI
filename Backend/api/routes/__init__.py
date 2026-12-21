# Le routeur "accounting" n'est pas exporté ni monté tant qu'il n'exige pas
# d'authentification (Lot 1, point 1).
from . import admin, analysis, auth, banking, billing, chat, ocr, predict, recon, reports, upload  # noqa: F401
