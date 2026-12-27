"""PDF and Excel exports of the financial statements, generated server-side (fpdf2, openpyxl).

Each statement is first turned into a table (title, columns, rows), then rendered.
Excel: user text (account names, labels) is ALWAYS written as text, never as a formula
(injection via a label starting with "=").
"""
import io
from dataclasses import dataclass, field

from fpdf import FPDF
from openpyxl import Workbook
from openpyxl.styles import Font

from agents.evidence_officer import _setup_fonts

ETATS = {"ledger": "Grand livre", "balance": "Balance générale",
         "income-statement": "Compte de résultat", "balance-sheet": "Bilan"}


@dataclass
class Tableau:
    titre: str
    sous_titre: str
    colonnes: list[str]
    largeurs: list[int]          # relative widths (PDF)
    numeriques: set[int]         # indices of amount columns
    lignes: list[tuple[list, bool]] = field(default_factory=list)  # (cells, bold)

    def ajouter(self, cellules: list, gras: bool = False) -> None:
        self.lignes.append((cellules, gras))


def _periode(data: dict) -> str:
    p = data.get("period") or {}
    if p.get("from") or p.get("to"):
        return f"Période : {p.get('from') or 'origine'} au {p.get('to') or 'ce jour'}"
    if data.get("date_to"):
        return f"Au {data['date_to']}"
    return "Toutes périodes"


def tableau_de(etat: str, data: dict, organisation: str) -> Tableau:
    sous_titre = f"{organisation} · {_periode(data)} · montants en CDF"
    if etat == "balance":
        if data.get("provisoire"):
            sous_titre += " · PROVISOIRE (écritures en attente incluses)"
        t = Tableau("Balance générale", sous_titre,
                    ["Compte", "Intitulé", "Total débit", "Total crédit", "Solde débiteur", "Solde créditeur"],
                    [14, 40, 18, 18, 18, 18], {2, 3, 4, 5})
        for a in data["accounts"]:
            t.ajouter([a["account_number"], a["account_name"], a["total_debit"], a["total_credit"],
                       a["solde_debiteur"], a["solde_crediteur"]])
        tot = data["totals"]
        t.ajouter(["", "TOTAUX", tot["total_debit"], tot["total_credit"], tot["total_solde_debiteur"],
                   tot["total_solde_crediteur"]], True)
        return t
    if etat == "ledger":
        t = Tableau("Grand livre", sous_titre,
                    ["Date", "Numéro", "Journal", "Libellé", "Débit", "Crédit", "Solde"],
                    [14, 22, 10, 44, 18, 18, 18], {4, 5, 6})
        for a in data["accounts"]:
            t.ajouter([a["account_number"], "", "", a["account_name"], None, None, None], True)
            for e in a["entries"]:
                t.ajouter([e["date"] or "", e.get("numero") or e["entry_ref"], e["journal_code"] or "",
                           e["label"], e["debit"], e["credit"], e["solde_cumule"]])
            t.ajouter(["", "", "", f"Total {a['account_number']}", a["total_debit"], a["total_credit"],
                       a["balance"]], True)
        return t
    if etat == "income-statement":
        t = Tableau("Compte de résultat", sous_titre, ["Compte", "Intitulé", "Montant"], [16, 64, 20], {2})
        t.ajouter(["", "CHARGES", None], True)
        for c in data["charges"]:
            t.ajouter([c["account_number"], c["account_name"], c["montant"]])
        t.ajouter(["", "Total des charges", data["total_charges"]], True)
        t.ajouter(["", "PRODUITS", None], True)
        for p in data["produits"]:
            t.ajouter([p["account_number"], p["account_name"], p["montant"]])
        t.ajouter(["", "Total des produits", data["total_produits"]], True)
        for libelle, cle in [("Résultat des activités ordinaires", "resultat_activites_ordinaires"),
                             ("Résultat hors activités ordinaires", "resultat_hors_activites_ordinaires"),
                             ("Participation des travailleurs", "participation_des_travailleurs"),
                             ("Impôts sur le résultat", "impots_sur_le_resultat"),
                             ("RÉSULTAT NET", "resultat_net")]:
            t.ajouter(["", libelle, data[cle]], True)
        return t
    if etat == "balance-sheet":
        t = Tableau("Bilan", sous_titre, ["Compte", "Intitulé", "Montant"], [16, 64, 20], {2})
        rubriques = {"actif_immobilise": "Actif immobilisé", "actif_circulant": "Actif circulant",
                     "tresorerie_actif": "Trésorerie-actif", "capitaux_propres": "Capitaux propres",
                     "dettes_financieres": "Dettes financières", "passif_circulant": "Passif circulant",
                     "tresorerie_passif": "Trésorerie-passif"}
        for cote, total in (("actif", "total_actif"), ("passif", "total_passif")):
            t.ajouter(["", cote.upper(), None], True)
            for cle, items in data[cote].items():
                t.ajouter(["", rubriques.get(cle, cle), None], True)
                for i in items:
                    t.ajouter([i["account_number"], i["account_name"], i["montant"]])
            t.ajouter(["", f"TOTAL {cote.upper()}", data[total]], True)
        return t
    raise ValueError(f"État inconnu : {etat}")


def _nombre(v) -> str:
    if v is None or v == "":
        return ""
    return f"{v:,.2f}".replace(",", " ").replace(".", ",")


def en_pdf(t: Tableau) -> bytes:
    paysage = len(t.colonnes) > 4
    pdf = FPDF(orientation="L" if paysage else "P")
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()
    famille, unicode_ok = _setup_fonts(pdf)

    def txt(s) -> str:
        s = str(s if s is not None else "")
        return s if unicode_ok else s.encode("latin-1", "replace").decode("latin-1")

    largeur = pdf.w - pdf.l_margin - pdf.r_margin
    cols = [largeur * w / sum(t.largeurs) for w in t.largeurs]
    pdf.set_font(famille, "B", 14)
    pdf.cell(0, 8, txt(t.titre), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(famille, "", 9)
    pdf.cell(0, 6, txt(t.sous_titre), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)

    def entete():
        pdf.set_font(famille, "B", 8)
        for i, c in enumerate(t.colonnes):
            pdf.cell(cols[i], 6, txt(c), border=1, align="R" if i in t.numeriques else "L")
        pdf.ln()

    entete()
    for cellules, gras in t.lignes:
        if pdf.get_y() > pdf.h - 20:
            pdf.add_page()
            entete()
        pdf.set_font(famille, "B" if gras else "", 8)
        for i, v in enumerate(cellules):
            texte = _nombre(v) if i in t.numeriques else txt(v)
            # Truncate rather than overflow into the next column
            while texte and pdf.get_string_width(texte) > cols[i] - 2:
                texte = texte[:-1]
            pdf.cell(cols[i], 5, texte, border="B", align="R" if i in t.numeriques else "L")
        pdf.ln()
    return bytes(pdf.output())


def en_excel(t: Tableau) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = t.titre[:31]
    ws.append([t.titre])
    ws.append([t.sous_titre])
    ws.append([])
    ws.append(t.colonnes)
    for c in ws[4]:
        c.font = Font(bold=True)
    ws["A1"].font = Font(bold=True, size=14)
    for cellules, gras in t.lignes:
        ws.append([None] * len(cellules))
        row = ws.max_row
        for i, v in enumerate(cellules):
            cell = ws.cell(row=row, column=i + 1)
            if i in t.numeriques and v is not None and v != "":
                cell.value = float(v)
                cell.number_format = "#,##0.00"
            else:
                cell.value = "" if v is None else str(v)
                cell.data_type = "s"  # text, never a formula
            if gras:
                cell.font = Font(bold=True)
    for i, w in enumerate(t.largeurs):
        ws.column_dimensions[chr(ord("A") + i)].width = max(10, w * 0.9)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
