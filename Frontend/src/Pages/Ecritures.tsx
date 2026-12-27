import { useCallback, useEffect, useState } from "react";
import { Layout } from "../Components/Layout";
import { PeriodFilter } from "../Components/PeriodFilter";
import { useAuth } from "../Services/Context/AuthContext";
import {
  apiError, deleteEntry, entryAmount, fmt, listEntries, rejectEntry, reverseEntry, validateEntry,
} from "../Services/api";
import type { JournalEntry, PeriodFilter as Periode } from "../Services/api";

const STATUTS: Record<string, { label: string; badge: string }> = {
  pending: { label: "En attente", badge: "badge-warning" },
  validated: { label: "Validée", badge: "badge-success" },
  rejected: { label: "Rejetée", badge: "badge-critical" },
  a_corriger: { label: "À corriger", badge: "badge-high" },
};

export const Ecritures = () => {
  const { isManager } = useAuth();
  const [entries, setEntries] = useState<JournalEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [status, setStatus] = useState("");
  const [journal, setJournal] = useState("");
  const [periode, setPeriode] = useState<Periode>({});
  const [ouverte, setOuverte] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  const load = useCallback(() => {
    listEntries({ ...periode, status: status || undefined, journal_code: journal || undefined, limit: 300 })
      .then((r) => { setEntries(r.data.entries); setTotal(r.data.total); })
      .catch((e) => setError(apiError(e)));
  }, [periode, status, journal]);

  useEffect(() => { load(); }, [load]);

  const action = (p: Promise<unknown>, message: string) => {
    setError(""); setInfo("");
    p.then(() => { setInfo(message); load(); }).catch((e) => setError(apiError(e)));
  };

  const contrePasser = (e: JournalEntry) => {
    const motif = window.prompt(`Contre-passer ${e.numero} ?\nMotif (obligatoire) :`);
    if (!motif || motif.trim().length < 3) return;
    const date = window.prompt("Date de la contre-passation (AAAA-MM-JJ, vide = aujourd'hui) :") || undefined;
    action(reverseEntry(e.id, motif.trim(), date), `Écriture ${e.numero} contre-passée. Saisissez ensuite l'écriture correcte.`);
  };

  return (
    <Layout>
      <div className="mb-6">
        <h1 className="page-title">Écritures</h1>
        <p className="text-gray-500 text-sm mt-1">
          Une écriture validée reçoit un numéro définitif et ne se modifie plus : pour la corriger, contre-passez-la puis saisissez la bonne.
        </p>
      </div>

      {error && <p className="text-danger text-sm mb-4 bg-danger/10 border border-danger/25 p-3 rounded-xl">{error}</p>}
      {info && <p className="text-success text-sm mb-4 bg-success/10 border border-success/25 p-3 rounded-xl">{info}</p>}

      <div className="card p-4 mb-4 flex flex-wrap items-end gap-4">
        <PeriodFilter value={periode} onChange={setPeriode} />
        <label className="text-xs text-gray-400">
          Statut
          <select className="input block mt-1" value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">Tous</option>
            {Object.entries(STATUTS).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
          </select>
        </label>
        <label className="text-xs text-gray-400">
          Journal
          <select className="input block mt-1" value={journal} onChange={(e) => setJournal(e.target.value)}>
            <option value="">Tous</option>
            {["CA", "BQ", "AC", "VE", "OD"].map((j) => <option key={j} value={j}>{j}</option>)}
          </select>
        </label>
        <span className="text-xs text-gray-500 ml-auto">{total} écriture(s)</span>
      </div>

      <div className="card p-4 overflow-x-auto">
        <table className="data-table w-full text-sm">
          <thead>
            <tr><th>Date</th><th>N° / réf.</th><th>Jnl</th><th>Libellé</th><th className="text-right">Montant</th><th>Statut</th><th /></tr>
          </thead>
          <tbody>
            {entries.length === 0 && <tr><td colSpan={7} className="text-gray-500">Aucune écriture.</td></tr>}
            {entries.map((e) => {
              const s = STATUTS[e.status] || { label: e.status, badge: "badge-info" };
              return [
                <tr key={e.id} className="cursor-pointer" onClick={() => setOuverte(ouverte === e.id ? null : e.id)}>
                  <td className="whitespace-nowrap">{e.date}</td>
                  <td className="font-mono text-xs">
                    {e.numero || <span className="text-gray-500">{e.entry_ref}</span>}
                    {e.reversed_by && <span className="block text-[10px] text-warning">contre-passée par {e.reversed_by}</span>}
                  </td>
                  <td>{e.journal_code}</td>
                  <td>{e.label}</td>
                  <td className="text-right whitespace-nowrap">{fmt(entryAmount(e))} CDF</td>
                  <td><span className={`badge ${s.badge}`}>{s.label}</span></td>
                  <td className="whitespace-nowrap text-right" onClick={(ev) => ev.stopPropagation()}>
                    {isManager && e.status === "pending" && (
                      <>
                        <button className="btn-primary text-xs mr-2" onClick={() => action(validateEntry(e.id), "Écriture validée et numérotée.")}>Valider</button>
                        <button className="btn btn-ghost text-xs mr-2" onClick={() => action(rejectEntry(e.id), "Écriture rejetée.")}>Rejeter</button>
                      </>
                    )}
                    {isManager && e.status !== "validated" && (
                      <button className="btn btn-danger text-xs"
                        onClick={() => window.confirm("Supprimer cette écriture non validée ?") && action(deleteEntry(e.id), "Écriture supprimée.")}>
                        Supprimer
                      </button>
                    )}
                    {isManager && e.status === "validated" && !e.reversed_by && !e.reverses_id && (
                      <button className="btn btn-ghost text-xs" onClick={() => contrePasser(e)}>Contre-passer</button>
                    )}
                  </td>
                </tr>,
                ouverte === e.id && (
                  <tr key={`${e.id}-lignes`}>
                    <td colSpan={7} className="bg-white/[0.02]">
                      <table className="w-full text-xs">
                        <tbody>
                          {e.lines.map((ln, i) => (
                            <tr key={i}>
                              <td className="font-mono text-cyan-400 w-24">{ln.account_number}</td>
                              <td>{ln.label}</td>
                              <td className="text-right w-32">{ln.debit ? fmt(ln.debit) : ""}</td>
                              <td className="text-right w-32">{ln.credit ? fmt(ln.credit) : ""}</td>
                              {e.currency !== "CDF" && (
                                <td className="text-right w-32 text-gray-500">
                                  {fmt(ln.debit_devise || ln.credit_devise)} {e.currency}
                                </td>
                              )}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      {e.currency !== "CDF" && <p className="text-[11px] text-gray-500 mt-1">Taux : 1 {e.currency} = {e.exchange_rate} CDF</p>}
                    </td>
                  </tr>
                ),
              ];
            })}
          </tbody>
        </table>
      </div>
    </Layout>
  );
};
