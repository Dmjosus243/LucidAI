"""
Préparation des données avant l'audit :
- reconnaissance des colonnes en français ou en anglais ;
- conversion des montants au format français (1 000,50 / 1.000,50 / (500) / 1 200 FC) ;
- conversion des dates (jour/mois/année) et des taux de TVA (16, 16 %, 0,16).

Tout ce qui ne peut pas être converti est signalé dans `data_quality`
au lieu de faire planter l'analyse.
"""
from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

CANONICAL_COLUMNS = ("amount", "date", "vendor", "tax_rate", "reference")
REQUIRED_COLUMNS = ("amount", "date", "vendor")

# Noms de colonnes reconnus (après normalisation : minuscules, sans accents)
COLUMN_SYNONYMS: dict[str, list[str]] = {
    "amount": [
        "amount", "montant", "montant ttc", "montant ht", "montant total", "valeur", "total",
        "somme", "montant paye", "montant facture", "amount ttc", "net a payer",
    ],
    "date": [
        "date", "date operation", "date ecriture", "date piece", "date facture", "date paiement",
        "date transaction", "jour", "transaction date",
    ],
    "vendor": [
        "vendor", "fournisseur", "tiers", "beneficiaire", "supplier", "nom fournisseur",
        "payee", "nom du tiers", "raison sociale", "prestataire",
    ],
    "tax_rate": ["tax rate", "tax_rate", "tva", "taux tva", "taux de tva", "vat", "vat rate", "taux"],
    "reference": [
        "reference", "ref", "piece", "n piece", "numero piece", "no piece", "num piece",
        "facture", "n facture", "numero facture", "invoice", "invoice number", "ecriture",
    ],
}
DEBIT_NAMES = {"debit", "montant debit"}
CREDIT_NAMES = {"credit", "montant credit"}


def normalize_header(name: str) -> str:
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    return s


@dataclass
class PreparedData:
    df: pd.DataFrame
    column_mapping: dict[str, str] = field(default_factory=dict)  # canonique -> colonne d'origine
    data_quality: list[dict] = field(default_factory=list)
    missing_required: list[str] = field(default_factory=list)


# --- Lecture du fichier -------------------------------------------------------------

def read_tabular(content: bytes, filename: str) -> pd.DataFrame:
    name = filename.lower()
    if name.endswith(".csv"):
        text = None
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                text = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("Encodage du fichier CSV non reconnu")
        # sep=None : détection automatique ; (les CSV français utilisent souvent ';')
        return pd.read_csv(io.StringIO(text), sep=None, engine="python", dtype=str, keep_default_na=True)
    if name.endswith(".xlsx"):
        return pd.read_excel(io.BytesIO(content), engine="openpyxl")
    if name.endswith(".xls"):
        return pd.read_excel(io.BytesIO(content), engine="xlrd")
    raise ValueError("Format non supporté")


# --- Conversions -----------------------------------------------------------------------

_NUM_CLEAN = re.compile(r"[^\d,.\-()]")


def _parse_one_amount(value) -> float:
    if value is None:
        return np.nan
    if isinstance(value, (int, float, np.integer, np.floating)):
        return float(value)
    s = str(value).strip()
    if not s or s.lower() in ("nan", "none", "null", "-"):
        return np.nan
    negative = s.startswith("(") and s.endswith(")") or s.endswith("-")
    s = s.replace("\u00a0", "").replace("\u202f", "").replace(" ", "").replace("'", "")
    s = _NUM_CLEAN.sub("", s).replace("(", "").replace(")", "")
    if s.endswith("-"):
        s = s[:-1]
    if s.startswith("-"):
        negative, s = True, s[1:]
    if not s:
        return np.nan
    if "," in s and "." in s:
        # le dernier séparateur rencontré est le séparateur décimal
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        if re.fullmatch(r"\d{1,3}(,\d{3})+", s):
            s = s.replace(",", "")          # 1,000,000 (milliers)
        else:
            s = s.replace(",", ".")         # 1000,50 (décimale)
    elif s.count(".") > 1 or re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")              # 1.000.000 (milliers)
    try:
        v = float(s)
    except ValueError:
        return np.nan
    return -v if negative else v


def parse_amounts(series: pd.Series) -> pd.Series:
    if pd.api.types.is_numeric_dtype(series):
        return series.astype(float)
    return series.map(_parse_one_amount).astype(float)


def parse_dates(series: pd.Series) -> pd.Series:
    if pd.api.types.is_datetime64_any_dtype(series):
        return series
    as_str = series.astype(str).str.strip()
    iso = as_str.str.match(r"^\d{4}-\d{2}-\d{2}")
    out = pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns]")
    if iso.any():
        out[iso] = pd.to_datetime(as_str[iso], errors="coerce", format="mixed")
    if (~iso).any():
        out[~iso] = pd.to_datetime(as_str[~iso], errors="coerce", dayfirst=True, format="mixed")
    return out


def parse_tax_rates(series: pd.Series) -> pd.Series:
    """Renvoie des taux en POURCENTAGE (16.0 pour 16 %)."""
    raw = series.astype(str).str.replace("%", "", regex=False) if not pd.api.types.is_numeric_dtype(series) else series
    values = parse_amounts(raw) if not pd.api.types.is_numeric_dtype(raw) else raw.astype(float)
    non_null = values.dropna()
    if len(non_null) and (non_null.abs() <= 1).all() and (non_null > 0).any():
        values = values * 100  # saisis en fraction (0,16)
    return values.round(4)


# --- Préparation complète ----------------------------------------------------------------

def prepare_dataframe(raw: pd.DataFrame) -> PreparedData:
    raw = raw.dropna(how="all")
    raw = raw.loc[:, [c for c in raw.columns if not str(c).lower().startswith("unnamed") or raw[c].notna().any()]]
    normalized = {normalize_header(c): c for c in raw.columns}

    mapping: dict[str, str] = {}
    for canonical, synonyms in COLUMN_SYNONYMS.items():
        for syn in synonyms:
            key = normalize_header(syn)
            if key in normalized and normalized[key] not in mapping.values():
                mapping[canonical] = normalized[key]
                break

    df = pd.DataFrame(index=raw.index)
    quality: list[dict] = []

    # Montant : colonne directe, ou débit - crédit (grand livre)
    if "amount" in mapping:
        df["amount"] = parse_amounts(raw[mapping["amount"]])
    else:
        debit = next((normalized[k] for k in normalized if k in DEBIT_NAMES), None)
        credit = next((normalized[k] for k in normalized if k in CREDIT_NAMES), None)
        if debit is not None:
            d = parse_amounts(raw[debit]).fillna(0)
            c = parse_amounts(raw[credit]).fillna(0) if credit is not None else 0
            df["amount"] = d - c
            mapping["amount"] = f"{debit} - {credit}" if credit is not None else debit

    if "date" in mapping:
        df["date"] = parse_dates(raw[mapping["date"]])
    if "vendor" in mapping:
        df["vendor"] = raw[mapping["vendor"]].astype(str).str.strip().replace({"nan": np.nan, "": np.nan})
    if "tax_rate" in mapping:
        df["tax_rate"] = parse_tax_rates(raw[mapping["tax_rate"]])
    if "reference" in mapping:
        df["reference"] = raw[mapping["reference"]].astype(str).str.strip()

    # Numéro de ligne tel que vu dans Excel (ligne 1 = en-têtes)
    df["_row"] = np.arange(2, len(df) + 2)
    df = df.reset_index(drop=True)

    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        quality.append({
            "type": "Colonnes manquantes",
            "severity": "critical",
            "description": (
                "Colonnes introuvables : " + ", ".join(missing)
                + ". Colonnes reconnues : montant/amount, date, fournisseur/tiers/vendor."
            ),
            "columns_found": [str(c) for c in raw.columns][:30],
        })

    for col, label in (("amount", "montants"), ("date", "dates")):
        if col in df.columns and col in mapping:
            src = raw[mapping[col].split(" - ")[0]].reset_index(drop=True)
            bad = df[col].isna() & src.notna() & (src.astype(str).str.strip() != "")
            if bad.any():
                rows = df.loc[bad, "_row"].tolist()
                quality.append({
                    "type": f"{label.capitalize()} illisibles",
                    "severity": "medium",
                    "description": f"{int(bad.sum())} {label} n'ont pas pu être lus et sont ignorés.",
                    "rows": rows[:50],
                })

    if "vendor" in df.columns and df["vendor"].isna().any():
        rows = df.loc[df["vendor"].isna(), "_row"].tolist()
        quality.append({
            "type": "Fournisseur absent",
            "severity": "low",
            "description": f"{len(rows)} lignes sans fournisseur.",
            "rows": rows[:50],
        })

    return PreparedData(df=df, column_mapping=mapping, data_quality=quality, missing_required=missing)
