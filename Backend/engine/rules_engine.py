"""
Moteur d'audit déterministe de LucidAI (v2).

Entrée : DataFrame préparé par engine.preprocessing (colonnes canoniques
amount, date, vendor, tax_rate, reference, _row).

Trois moteurs :
1. Règles (doublons, montants ronds, TVA, liste de surveillance, avoirs,
   montants juste sous le seuil d'approbation) ;
2. Statistique robuste (médiane / MAD sur l'échelle logarithmique) ;
3. Fractionnement (plusieurs paiements proches du seuil au même fournisseur
   dans une fenêtre glissante de N jours).

Chaque anomalie indique les numéros de ligne concernés (tels qu'affichés dans
Excel) pour que l'auditeur puisse retrouver les pièces.
"""
from __future__ import annotations

import difflib
import logging
import math
import re
import unicodedata
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from config import config

logger = logging.getLogger(__name__)

ENGINE_VERSION = "2.1.0"
SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
SEVERITY_FLOOR = {"critical": 60, "high": 40, "medium": 20, "low": 5}

_LEGAL_FORMS = r"\b(SARL|SARLU|SA|SAS|SASU|SPRL|SUARL|SNC|ETS|ETABLISSEMENTS|LTD|LIMITED|INC|LLC|GMBH|CIE|CO)\b"


@dataclass
class AuditSettings:
    currency: str = field(default_factory=lambda: config.AUDIT_CURRENCY)
    round_threshold: float = field(default_factory=lambda: config.AUDIT_ROUND_AMOUNT_THRESHOLD)
    round_multiple: float = field(default_factory=lambda: config.AUDIT_ROUND_AMOUNT_MULTIPLE)
    approval_threshold: float = field(default_factory=lambda: config.AUDIT_APPROVAL_THRESHOLD)
    split_window_days: int = field(default_factory=lambda: config.AUDIT_SPLIT_WINDOW_DAYS)
    valid_vat_rates: list[float] = field(default_factory=lambda: list(config.AUDIT_VALID_VAT_RATES))
    blacklist: list[str] = field(default_factory=lambda: list(config.AUDIT_BLACKLIST))
    robust_z_threshold: float = 3.5
    min_rows_for_stats: int = 8

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def normalize_vendor(name) -> str:
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode("ascii").upper()
    s = re.sub(r"[^A-Z0-9 ]+", " ", s)
    s = re.sub(_LEGAL_FORMS, " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _fmt(v, currency: str) -> str:
    try:
        return f"{float(v):,.2f}".replace(",", " ").replace(".", ",") + f" {currency}"
    except (TypeError, ValueError):
        return "?"


def _rows(df: pd.DataFrame) -> list[int]:
    return [int(r) for r in df["_row"].tolist()] if "_row" in df.columns else []


def _ref(row: pd.Series) -> dict:
    out = {}
    for k in ("amount", "date", "vendor", "tax_rate", "reference"):
        if k in row.index:
            v = row[k]
            if isinstance(v, float) and math.isnan(v):
                v = None
            elif isinstance(v, pd.Timestamp):
                v = None if pd.isna(v) else v.strftime("%Y-%m-%d")
            elif v is pd.NaT:
                v = None
            out[k] = v
    return out


def _anomaly(type_, severity, confidence, description, rows, *, source="rules", reference=None,
             summary="", reason="", red_flags=None, suggested_action="") -> dict:
    return {
        "type": type_,
        "severity": severity,
        "confidence": round(float(confidence), 2),
        "description": description,
        "rows": rows,
        "reference": reference or {},
        "summary": summary,
        "reason": reason,
        "red_flags": red_flags or [],
        "suggested_action": suggested_action,
        "source": source,
    }


class RulesEngine:
    # ------------------------------------------------------------------
    # MOTEUR 1 : RÈGLES
    # ------------------------------------------------------------------
    @staticmethod
    def _rule_engine(df: pd.DataFrame, s: AuditSettings) -> list[dict]:
        out: list[dict] = []
        cur = s.currency
        has_amount = "amount" in df.columns
        amounts = df["amount"] if has_amount else pd.Series(dtype=float)

        # R1 : doublons exacts (montant + date + fournisseur), un signalement par groupe
        dup_cols = [c for c in ("amount", "date", "vendor") if c in df.columns]
        if len(dup_cols) >= 2 and has_amount:
            valid = df.dropna(subset=dup_cols)
            dupes = valid[valid.duplicated(subset=dup_cols, keep=False)]
            for _, g in dupes.groupby(dup_cols, dropna=False, sort=False):
                first = g.iloc[0]
                out.append(_anomaly(
                    "Transaction en double", "high", 0.85,
                    f"{len(g)} écritures identiques : {_fmt(first['amount'], cur)}"
                    + (f" à {first['vendor']}" if "vendor" in g.columns else ""),
                    _rows(g), reference=_ref(first),
                    summary="Plusieurs écritures ont le même montant, la même date et le même fournisseur.",
                    reason="Les champs montant, date et fournisseur sont strictement identiques.",
                    red_flags=["Duplicata exact", "Risque de double paiement"],
                    suggested_action="Vérifier si la facture a été payée plusieurs fois et annuler le doublon.",
                ))

        # R2 : montants ronds élevés
        if has_amount and s.round_multiple > 0:
            mask = (amounts.abs() >= s.round_threshold) & ((amounts % s.round_multiple) == 0)
            for _, row in df[mask].iterrows():
                out.append(_anomaly(
                    "Montant rond élevé", "medium", 0.5,
                    f"Montant rond de {_fmt(row['amount'], cur)}", [int(row["_row"])], reference=_ref(row),
                    summary="Un montant rond et élevé peut correspondre à une estimation ou à un paiement non justifié.",
                    reason=f"Multiple de {_fmt(s.round_multiple, cur)} et supérieur à {_fmt(s.round_threshold, cur)}.",
                    red_flags=["Montant rond", "Montant élevé"],
                    suggested_action="Contrôler la pièce justificative et la validation hiérarchique.",
                ))

        # R3 : taux de TVA non prévu par la réglementation
        if "tax_rate" in df.columns and s.valid_vat_rates:
            rates = df["tax_rate"]
            valid_rates = np.array(s.valid_vat_rates)
            invalid = rates.notna() & rates.map(
                lambda r: bool(np.min(np.abs(valid_rates - r)) > 0.05) if pd.notna(r) else False
            )
            for _, row in df[invalid].iterrows():
                out.append(_anomaly(
                    "TVA invalide", "high", 0.8,
                    f"Taux de TVA de {row['tax_rate']:g} % (taux attendus : "
                    + ", ".join(f"{r:g} %" for r in s.valid_vat_rates) + ")",
                    [int(row["_row"])], reference=_ref(row),
                    summary="Le taux de TVA appliqué ne correspond à aucun taux légal configuré.",
                    reason=f"Taux relevé : {row['tax_rate']:g} %.",
                    red_flags=["TVA hors barème", "Risque fiscal"],
                    suggested_action="Corriger le taux ou documenter le régime particulier appliqué.",
                ))

        # R4 : fournisseurs de la liste de surveillance (comparaison approchée)
        if "vendor" in df.columns and s.blacklist:
            watch = [(b, normalize_vendor(b)) for b in s.blacklist if normalize_vendor(b)]
            cache: dict[str, str | None] = {}

            def match(v) -> str | None:
                if pd.isna(v):
                    return None
                key = normalize_vendor(v)
                if key in cache:
                    return cache[key]
                hit = None
                for original, norm in watch:
                    if key == norm or re.search(rf"\b{re.escape(norm)}\b", key) or \
                            difflib.SequenceMatcher(None, key, norm).ratio() >= 0.88:
                        hit = original
                        break
                cache[key] = hit
                return hit

            hits = df["vendor"].map(match)
            for _, row in df[hits.notna()].iterrows():
                listed = hits[row.name]
                out.append(_anomaly(
                    "Fournisseur à risque", "critical", 0.9,
                    f"Paiement à « {row['vendor']} » (liste de surveillance : {listed})",
                    [int(row["_row"])], reference=_ref(row),
                    summary="Paiement vers un fournisseur figurant sur la liste de surveillance.",
                    reason=f"Le nom « {row['vendor']} » correspond à « {listed} ».",
                    red_flags=["Fournisseur sous surveillance"],
                    suggested_action="Suspendre le paiement et vérifier l'identité et l'agrément du fournisseur.",
                ))

        # R5 : écritures négatives
        if has_amount:
            for _, row in df[amounts < 0].iterrows():
                out.append(_anomaly(
                    "Transaction négative", "low", 0.4,
                    f"Écriture négative de {_fmt(row['amount'], cur)}", [int(row["_row"])], reference=_ref(row),
                    summary="Un avoir ou une annulation doit être justifié.",
                    reason="Le montant est négatif.",
                    red_flags=["Avoir à justifier"],
                    suggested_action="Rapprocher l'écriture de l'avoir ou de la pièce d'annulation.",
                ))

        # R6 : montant juste sous le seuil d'approbation (90 % – 100 %)
        if has_amount and s.approval_threshold > 0:
            mask = (amounts >= 0.9 * s.approval_threshold) & (amounts < s.approval_threshold)
            for _, row in df[mask].iterrows():
                out.append(_anomaly(
                    "Juste sous le seuil d'approbation", "medium", 0.45,
                    f"{_fmt(row['amount'], cur)}, juste sous le seuil de {_fmt(s.approval_threshold, cur)}",
                    [int(row["_row"])], reference=_ref(row),
                    summary="Un montant placé juste sous le seuil peut viser à éviter une validation.",
                    reason="Montant entre 90 % et 100 % du seuil d'approbation.",
                    red_flags=["Contournement possible du seuil"],
                    suggested_action="Vérifier l'existence d'autres paiements liés au même achat.",
                ))
        return out

    # ------------------------------------------------------------------
    # MOTEUR 2 : STATISTIQUE ROBUSTE
    # ------------------------------------------------------------------
    @staticmethod
    def _statistical_engine(df: pd.DataFrame, s: AuditSettings) -> list[dict]:
        """z-score robuste sur log10(montant) : la médiane et le MAD ne sont pas
        « tirés » par la valeur aberrante, contrairement à moyenne / écart-type."""
        if "amount" not in df.columns:
            return []
        pos = df[df["amount"] > 0]
        if len(pos) < s.min_rows_for_stats or pos["amount"].nunique() < 5:
            return []
        logs = np.log10(pos["amount"].astype(float))
        med = logs.median()
        mad = (logs - med).abs().median()
        if mad == 0 or np.isnan(mad):
            mad = (logs - med).abs().mean() or 0
        if mad == 0:
            return []
        z = 0.6745 * (logs - med) / mad
        out = []
        for idx in z[z >= s.robust_z_threshold].index:
            row = df.loc[idx]
            zi = float(z[idx])
            out.append(_anomaly(
                "Écart statistique", "critical" if zi >= 3 * s.robust_z_threshold else "high",
                min(0.95, 0.55 + 0.04 * zi),
                f"Montant hors norme : {_fmt(row['amount'], s.currency)} (indice d'écart {zi:.1f})",
                [int(row["_row"])], source="stats", reference=_ref(row),
                summary="Ce montant est très supérieur aux montants habituels du fichier.",
                reason=f"Écart robuste de {zi:.1f} (seuil {s.robust_z_threshold}), médiane "
                       f"{_fmt(10 ** med, s.currency)}.",
                red_flags=["Valeur aberrante"],
                suggested_action="Justifier le montant ou vérifier une erreur de saisie (zéros en trop).",
            ))
        return out

    # ------------------------------------------------------------------
    # MOTEUR 3 : FRACTIONNEMENT
    # ------------------------------------------------------------------
    @staticmethod
    def _splitting_engine(df: pd.DataFrame, s: AuditSettings) -> list[dict]:
        if not {"amount", "vendor"}.issubset(df.columns) or s.approval_threshold <= 0:
            return []
        t = s.approval_threshold
        near = df[(df["amount"] >= 0.6 * t) & (df["amount"] < t) & df["vendor"].notna()].copy()
        if near.empty:
            return []
        out = []
        near["_vkey"] = near["vendor"].map(normalize_vendor)
        has_dates = "date" in near.columns and near["date"].notna().any()
        for _, g in near.groupby("_vkey"):
            if len(g) < 3:
                continue
            if has_dates:
                g = g.dropna(subset=["date"]).sort_values("date")
                window = pd.Timedelta(days=s.split_window_days)
                best = None
                dates = g["date"].tolist()
                j = 0
                for i in range(len(g)):
                    while dates[i] - dates[j] > window:
                        j += 1
                    if i - j + 1 >= 3 and (best is None or i - j + 1 > best[1] - best[0]):
                        best = (j, i + 1)
                if not best:
                    continue
                cluster = g.iloc[best[0]:best[1]]
            else:
                cluster = g
            total = cluster["amount"].sum()
            if total < t:
                continue
            vendor = cluster.iloc[0]["vendor"]
            out.append(_anomaly(
                "Fractionnement de seuil", "high", 0.75,
                f"{len(cluster)} paiements à {vendor} totalisant {_fmt(total, s.currency)}"
                + (f" en {s.split_window_days} jours" if has_dates else ""),
                _rows(cluster),
                reference={"vendor": vendor, "count": int(len(cluster)), "total": float(total)},
                summary="Plusieurs paiements sous le seuil d'approbation dépassent ensemble ce seuil.",
                reason=f"Chaque paiement est entre 60 % et 100 % du seuil de {_fmt(t, s.currency)}.",
                red_flags=["Éclatement de facture", "Contournement de seuil"],
                suggested_action="Regrouper ces paiements et vérifier qu'ils ont reçu l'approbation requise.",
            ))
        return out

    # ------------------------------------------------------------------
    # MOTEUR 4 : PIC MENSUEL PAR FOURNISSEUR
    # Le total d'un mois est comparé à la médiane des mois précédents du même
    # fournisseur (au moins 2 mois d'historique). Un ratio >= 2,5 est signalé.
    # ------------------------------------------------------------------
    @staticmethod
    def _temporal_engine(df: pd.DataFrame, s: AuditSettings, spike_ratio: float = 2.5) -> list[dict]:
        if not {"amount", "vendor", "date"}.issubset(df.columns):
            return []
        data = df.dropna(subset=["amount", "vendor", "date"]).copy()
        data["date"] = pd.to_datetime(data["date"], errors="coerce")
        data = data.dropna(subset=["date"])
        if data.empty or data["date"].nunique() < 3:
            return []
        data["_vkey"] = data["vendor"].map(normalize_vendor)
        data["_month"] = data["date"].dt.to_period("M").astype(str)
        out = []
        for _, g in data.groupby("_vkey"):
            monthly = g.groupby("_month")["amount"].sum().sort_index()
            for i, (month, total) in enumerate(monthly.items()):
                if i < 2:
                    continue
                baseline = float(monthly.iloc[:i].median())
                if baseline <= 0:
                    continue
                ratio = float(total) / baseline
                if ratio < spike_ratio:
                    continue
                rows_in_month = g[g["_month"] == month]
                vendor = rows_in_month.iloc[0]["vendor"]
                out.append(_anomaly(
                    "Pic mensuel anormal", "medium", min(0.9, 0.5 + min(ratio, 8) * 0.05),
                    f"{vendor} : {_fmt(total, s.currency)} en {month} "
                    f"(médiane des mois précédents {_fmt(baseline, s.currency)})",
                    _rows(rows_in_month),
                    reference={"vendor": vendor, "month": month, "total": float(total), "baseline": baseline},
                    summary="La dépense mensuelle de ce fournisseur est anormalement élevée ce mois-ci.",
                    reason=f"Le total dépasse {ratio:.1f} fois la médiane des mois précédents.",
                    red_flags=["Pic de dépense", "Activation soudaine de fournisseur"],
                    suggested_action=f"Justifier la hausse des dépenses auprès de {vendor} et vérifier "
                                     "les pièces justificatives du mois concerné.",
                ))
        return out

    # ------------------------------------------------------------------
    @staticmethod
    def detect_anomalies(df: pd.DataFrame, settings: AuditSettings | None = None) -> list[dict]:
        s = settings or AuditSettings()
        if df is None or df.empty:
            return []
        if "_row" not in df.columns:
            df = df.copy()
            df["_row"] = np.arange(2, len(df) + 2)
        anomalies = (
            RulesEngine._rule_engine(df, s)
            + RulesEngine._statistical_engine(df, s)
            + RulesEngine._splitting_engine(df, s)
            + RulesEngine._temporal_engine(df, s)
        )
        anomalies.sort(key=lambda a: (SEVERITY_ORDER.get(a.get("severity"), 4), -a.get("confidence", 0)))
        return anomalies

    @staticmethod
    def calculate_risk_score(anomalies: list[dict], total_rows: int) -> float:
        """Score de 0 à 100.

        - le plancher dépend de l'anomalie la plus grave (une fraude critique ne peut
          pas être « diluée » par un gros fichier) ;
        - s'y ajoute jusqu'à 40 points selon la proportion de lignes concernées.
        Les problèmes de qualité des données ne comptent pas dans ce score.
        """
        if total_rows <= 0 or not anomalies:
            return 0.0
        floor = max(SEVERITY_FLOOR.get(a.get("severity"), 0) * float(a.get("confidence", 0.5)) for a in anomalies)
        rows = set()
        weight = 0.0
        for a in anomalies:
            rows.update(a.get("rows") or [])
            weight += {"critical": 1.0, "high": 0.6, "medium": 0.3, "low": 0.1}.get(a.get("severity"), 0.1) \
                * float(a.get("confidence", 0.5))
        ratio = len(rows) / total_rows if rows else min(1.0, weight / total_rows)
        density = 40 * (1 - math.exp(-6 * ratio)) * min(1.0, weight)
        return round(min(100.0, floor + density), 1)
