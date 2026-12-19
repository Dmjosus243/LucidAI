"""Génération du rapport PDF (un fichier par analyse, nommé par son identifiant)."""
import datetime
import os
from pathlib import Path

from fpdf import FPDF

from engine.rules_engine import ENGINE_VERSION

MAX_ANOMALIES_IN_PDF = 500

_FONT_CANDIDATES = [
    ("Body", "", [r"C:\Windows\Fonts\arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]),
    ("Body", "B", [r"C:\Windows\Fonts\arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]),
    ("Body", "I", [r"C:\Windows\Fonts\ariali.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf"]),
]


def _setup_fonts(pdf: FPDF) -> tuple[str, bool]:
    loaded = set()
    for family, style, paths in _FONT_CANDIDATES:
        for path in paths:
            if os.path.exists(path):
                try:
                    pdf.add_font(family, style, path)
                    loaded.add(style)
                    break
                except Exception:  # noqa: S112 - police illisible : on essaie la suivante
                    continue
    if {"", "B", "I"} <= loaded:
        return "Body", True
    return "helvetica", False


def officer_node(state: dict) -> dict:
    anomalies = state.get("anomalies", [])
    quality = state.get("data_quality", [])
    report_path = Path(state["report_path"])
    report_path.parent.mkdir(parents=True, exist_ok=True)

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()
    family, unicode_ok = _setup_fonts(pdf)

    def clean(text) -> str:
        text = str(text if text is not None else "")
        if unicode_ok:
            return text
        return text.replace("€", "EUR").replace("—", "-").replace("’", "'") \
            .encode("cp1252", "replace").decode("cp1252")

    def line(text, size=10, style="", h=6):
        pdf.set_font(family, style, size)
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(0, h, clean(text), new_x="LMARGIN", new_y="NEXT")

    line("LucidAI - Rapport d'audit", 16, "B", 10)
    line(f"Généré le {datetime.datetime.now().strftime('%d/%m/%Y %H:%M')}", 9, "I")
    line(f"Fichier source : {state.get('filename', '')}", 9)
    if state.get("file_sha256"):
        line(f"Empreinte SHA-256 du fichier : {state['file_sha256']}", 7)
    line(f"Identifiant d'analyse : {state.get('analysis_id', '')}", 7)
    line(f"Version du moteur : {ENGINE_VERSION} - Revue IA : {state.get('llm_status') or 'n/a'}", 7)
    pdf.ln(4)

    line(f"Score de risque : {state.get('risk_score', 0)} / 100", 14, "B", 8)
    line(f"Lignes analysées : {len(state['df'])} - Anomalies : {len(anomalies)}", 11)
    pdf.ln(3)

    if quality:
        line("Qualité des données", 12, "B", 8)
        for q in quality:
            rows = q.get("rows") or []
            suffix = f" (lignes {', '.join(map(str, rows[:15]))}{'...' if len(rows) > 15 else ''})" if rows else ""
            line(f"- [{str(q.get('severity', '')).upper()}] {q.get('description', '')}{suffix}", 9)
        pdf.ln(3)

    line("Anomalies détectées", 12, "B", 8)
    if not anomalies:
        line("Aucune anomalie détectée par les contrôles configurés.", 10)
    for idx, a in enumerate(anomalies[:MAX_ANOMALIES_IN_PDF], start=1):
        rows = a.get("rows") or []
        rows_txt = f" - lignes {', '.join(map(str, rows[:20]))}{'...' if len(rows) > 20 else ''}" if rows else ""
        line(f"{idx}. [{str(a.get('severity', '')).upper()}] {a.get('type', '')}{rows_txt}", 9, "B")
        line(a.get("description", ""), 9)
        if a.get("suggested_action"):
            line(f"Action : {a['suggested_action']}", 8, "I")
        pdf.ln(1)
    if len(anomalies) > MAX_ANOMALIES_IN_PDF:
        line(f"... {len(anomalies) - MAX_ANOMALIES_IN_PDF} autres anomalies (voir l'application).", 9, "I")

    pdf.ln(4)
    line("Ce rapport est une aide à l'audit : chaque anomalie doit être confirmée par "
         "l'auditeur à partir des pièces justificatives.", 8, "I")

    pdf.output(str(report_path))
    state["report_path"] = str(report_path)
    return state
