import { useEffect, useState } from "react";
import { Layout } from "../Components/Layout";
import {
  apiError, createCashCount, fmt, getCashBalance, getCashCounts, getDenominations, today,
} from "../Services/api";
import type { CashCountItem, Currency } from "../Services/api";

export const Billetage = () => {
  const [devise, setDevise] = useState<Currency>("CDF");
  const [date, setDate] = useState(today());
  const [coupures, setCoupures] = useState<number[]>([]);
  const [quantites, setQuantites] = useState<Record<number, number>>({});
  const [theorique, setTheorique] = useState<number | null>(null);
  const [historique, setHistorique] = useState<CashCountItem[]>([]);
  const [resultat, setResultat] = useState<CashCountItem | null>(null);
  const [error, setError] = useState("");

  const chargerHistorique = () => getCashCounts().then((r) => setHistorique(r.data)).catch(() => {});

  useEffect(() => {
    getDenominations(devise).then((r) => setCoupures(r.data.denominations)).catch((e) => setError(apiError(e)));
    setQuantites({});
    setResultat(null);
  }, [devise]);

  useEffect(() => {
    getCashBalance(date)
      .then((r) => setTheorique(r.data.caisses.find((c) => c.currency === devise)?.solde ?? null))
      .catch(() => setTheorique(null));
  }, [date, devise, resultat]);

  useEffect(() => { chargerHistorique(); }, []);

  const compte = coupures.reduce((s, c) => s + c * (quantites[c] || 0), 0);

  const enregistrer = () => {
    setError("");
    createCashCount({
      date, currency: devise,
      lines: coupures.filter((c) => quantites[c] > 0).map((c) => ({ denomination: c, quantity: quantites[c] })),
    })
      .then((r) => { setResultat(r.data); chargerHistorique(); })
      .catch((e) => setError(apiError(e)));
  };

  return (
    <Layout>
      <div className="mb-6">
        <h1 className="page-title">Billetage de caisse</h1>
        <p className="text-gray-500 text-sm mt-1">
          Comptez la caisse par coupure. Un écart avec le solde théorique crée une écriture en attente
          (manquant 658, excédent 758), validée ensuite par un gestionnaire.
        </p>
      </div>

      {error && <p className="text-danger text-sm mb-4 bg-danger/10 border border-danger/25 p-3 rounded-xl">{error}</p>}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div className="card p-6">
          <div className="flex flex-wrap gap-3 mb-4">
            <label className="text-xs text-gray-400">Date
              <input type="date" className="input block mt-1" value={date} onChange={(e) => setDate(e.target.value)} />
            </label>
            <label className="text-xs text-gray-400">Caisse
              <select className="input block mt-1" value={devise} onChange={(e) => setDevise(e.target.value as Currency)}>
                <option value="CDF">CDF (5711)</option>
                <option value="USD">USD (5712)</option>
              </select>
            </label>
          </div>
          <table className="data-table w-full text-sm">
            <thead><tr><th>Coupure</th><th>Quantité</th><th className="text-right">Total</th></tr></thead>
            <tbody>
              {coupures.map((c) => (
                <tr key={c}>
                  <td>{fmt(c)} {devise}</td>
                  <td>
                    <input type="number" min="0" step="1" className="input w-28" value={quantites[c] || ""}
                      onChange={(e) => setQuantites({ ...quantites, [c]: Math.max(0, Math.floor(Number(e.target.value) || 0)) })} />
                  </td>
                  <td className="text-right">{fmt(c * (quantites[c] || 0))}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="mt-4 space-y-1 text-sm">
            <p>Compté : <strong>{fmt(compte)} {devise}</strong></p>
            <p>Solde théorique en fin de journée : <strong>{theorique === null ? "…" : `${fmt(theorique)} ${devise}`}</strong></p>
            {theorique !== null && (
              <p className={compte - theorique === 0 ? "text-success" : "text-warning"}>
                Écart : {fmt(compte - theorique)} {devise}
              </p>
            )}
          </div>
          <p className="text-[11px] text-gray-600 mt-2">Liste des coupures à vérifier par l'organisation (référentiel).</p>
          <button type="button" className="btn-primary mt-4" onClick={enregistrer}>Enregistrer le billetage</button>

          {resultat && (
            <div className="mt-4 p-3 rounded-xl bg-white/[0.03] border border-white/10 text-sm">
              {resultat.difference === 0
                ? "Billetage enregistré : aucun écart."
                : `Écart de ${fmt(resultat.difference)} ${resultat.currency} : écriture ${resultat.entry?.entry_ref} créée en attente de validation.`}
            </div>
          )}
        </div>

        <div className="card p-6">
          <h3 className="section-title mb-4">Derniers billetages</h3>
          {historique.length === 0 ? <p className="text-gray-500 text-sm">Aucun billetage.</p> : (
            <table className="data-table w-full text-sm">
              <thead><tr><th>Date</th><th>Caisse</th><th className="text-right">Compté</th><th className="text-right">Théorique</th><th className="text-right">Écart</th><th>Écriture</th></tr></thead>
              <tbody>
                {historique.map((h) => (
                  <tr key={h.id}>
                    <td>{h.date}</td><td>{h.currency}</td>
                    <td className="text-right">{fmt(h.counted_total)}</td><td className="text-right">{fmt(h.theoretical_total)}</td>
                    <td className={`text-right ${h.difference ? "text-warning" : ""}`}>{fmt(h.difference)}</td>
                    <td className="text-xs">{h.entry ? `${h.entry.numero || h.entry.entry_ref} (${h.entry.status === "validated" ? "validée" : h.entry.status === "pending" ? "en attente" : h.entry.status})` : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </Layout>
  );
};
