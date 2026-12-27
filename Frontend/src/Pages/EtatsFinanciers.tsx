import { useEffect, useState } from "react";
import { Layout } from "../Components/Layout";
import { PeriodFilter } from "../Components/PeriodFilter";
import {
  apiError, downloadStatement, fmt, getBalanceSheet, getIncomeStatement, getLedger, getTrialBalance,
} from "../Services/api";
import type {
  AmountLine, BalanceSheetResponse, IgnoredEntry, IncomeStatementResponse, LedgerResponse,
  PeriodFilter as Periode, StatementKind, TrialBalanceResponse,
} from "../Services/api";

const ONGLETS: { id: StatementKind; label: string }[] = [
  { id: "ledger", label: "Grand livre" },
  { id: "balance", label: "Balance" },
  { id: "income-statement", label: "Compte de résultat" },
  { id: "balance-sheet", label: "Bilan" },
];

const RUBRIQUES: Record<string, string> = {
  actif_immobilise: "Actif immobilisé", actif_circulant: "Actif circulant", tresorerie_actif: "Trésorerie-actif",
  capitaux_propres: "Capitaux propres", dettes_financieres: "Dettes financières",
  passif_circulant: "Passif circulant", tresorerie_passif: "Trésorerie-passif",
};

const Ignorees = ({ items }: { items: IgnoredEntry[] }) =>
  items.length === 0 ? null : (
    <div className="mt-4 p-3 rounded-xl bg-warning/10 border border-warning/25 text-xs text-warning">
      {items.length} écriture(s) hors de l'état : {items.slice(0, 10).map((i) => `${i.entry_ref} (${i.raison})`).join(", ")}
      {items.length > 10 ? "…" : ""}
    </div>
  );

const Montants = ({ titre, lignes, total }: { titre: string; lignes: AmountLine[]; total?: number }) => (
  <>
    <tr><td colSpan={3} className="font-semibold text-white pt-4">{titre}</td></tr>
    {lignes.map((l) => (
      <tr key={titre + l.account_number}>
        <td className="font-mono text-cyan-400">{l.account_number}</td><td>{l.account_name}</td>
        <td className="text-right">{fmt(l.montant)}</td>
      </tr>
    ))}
    {total !== undefined && (
      <tr className="font-semibold"><td /><td>Total {titre.toLowerCase()}</td><td className="text-right">{fmt(total)}</td></tr>
    )}
  </>
);

export const EtatsFinanciers = () => {
  const [onglet, setOnglet] = useState<StatementKind>("balance");
  const [periode, setPeriode] = useState<Periode>({});
  const [provisoire, setProvisoire] = useState(false);
  const [ledger, setLedger] = useState<LedgerResponse | null>(null);
  const [balance, setBalance] = useState<TrialBalanceResponse | null>(null);
  const [resultat, setResultat] = useState<IncomeStatementResponse | null>(null);
  const [bilan, setBilan] = useState<BalanceSheetResponse | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    setError("");
    const echec = (e: unknown) => setError(apiError(e));
    if (onglet === "ledger") getLedger(periode).then((r) => setLedger(r.data)).catch(echec);
    if (onglet === "balance") getTrialBalance({ ...periode, provisoire }).then((r) => setBalance(r.data)).catch(echec);
    if (onglet === "income-statement") getIncomeStatement(periode).then((r) => setResultat(r.data)).catch(echec);
    if (onglet === "balance-sheet") getBalanceSheet({ date_to: periode.date_to }).then((r) => setBilan(r.data)).catch(echec);
  }, [onglet, periode, provisoire]);

  const exporter = (format: "pdf" | "xlsx") =>
    downloadStatement(onglet, format, onglet === "balance-sheet" ? { date_to: periode.date_to } : { ...periode, provisoire })
      .catch((e) => setError(apiError(e, "Export impossible")));

  return (
    <Layout>
      <div className="mb-6">
        <h1 className="page-title">États financiers</h1>
        <p className="text-gray-500 text-sm mt-1">
          SYSCOHADA révisé, montants en CDF. Seules les écritures validées sont prises en compte
          (sauf balance provisoire).
        </p>
      </div>

      <div className="flex flex-wrap gap-2 mb-4">
        {ONGLETS.map((o) => (
          <button key={o.id} type="button" onClick={() => setOnglet(o.id)}
            className={onglet === o.id ? "btn-primary" : "btn btn-ghost"}>{o.label}</button>
        ))}
      </div>

      <div className="card p-4 mb-4 flex flex-wrap items-end gap-4">
        <PeriodFilter value={periode} onChange={setPeriode} dateFromDisabled={onglet === "balance-sheet"} />
        {onglet === "balance" && (
          <label className="text-xs text-gray-300 flex items-center gap-2">
            <input type="checkbox" checked={provisoire} onChange={(e) => setProvisoire(e.target.checked)} />
            Provisoire (inclut les écritures en attente)
          </label>
        )}
        <div className="ml-auto flex gap-2">
          <button type="button" className="btn btn-ghost text-xs" onClick={() => exporter("pdf")}>Export PDF</button>
          <button type="button" className="btn btn-ghost text-xs" onClick={() => exporter("xlsx")}>Export Excel</button>
        </div>
      </div>

      {error && <p className="text-danger text-sm mb-4 bg-danger/10 border border-danger/25 p-3 rounded-xl">{error}</p>}

      <div className="card p-4 overflow-x-auto">
        {onglet === "ledger" && ledger && (
          <>
            {ledger.accounts.length === 0 && <p className="text-gray-500 text-sm">Aucun mouvement sur la période.</p>}
            {ledger.accounts.map((a) => (
              <div key={a.account_number} className="mb-6">
                <h3 className="section-title mb-2"><span className="font-mono text-cyan-400">{a.account_number}</span> {a.account_name}</h3>
                <table className="data-table w-full text-sm">
                  <thead><tr><th>Date</th><th>N°</th><th>Jnl</th><th>Libellé</th><th className="text-right">Débit</th><th className="text-right">Crédit</th><th className="text-right">Solde</th></tr></thead>
                  <tbody>
                    {a.entries.map((e, i) => (
                      <tr key={i}>
                        <td>{e.date}</td><td className="font-mono text-xs">{e.numero || e.entry_ref}</td><td>{e.journal_code}</td>
                        <td>{e.label}</td><td className="text-right">{e.debit ? fmt(e.debit) : ""}</td>
                        <td className="text-right">{e.credit ? fmt(e.credit) : ""}</td><td className="text-right">{fmt(e.solde_cumule)}</td>
                      </tr>
                    ))}
                    <tr className="font-semibold"><td colSpan={4}>Total</td><td className="text-right">{fmt(a.total_debit)}</td>
                      <td className="text-right">{fmt(a.total_credit)}</td><td className="text-right">{fmt(a.balance)}</td></tr>
                  </tbody>
                </table>
              </div>
            ))}
            <Ignorees items={ledger.ecritures_ignorees} />
          </>
        )}

        {onglet === "balance" && balance && (
          <>
            {balance.provisoire && <p className="badge badge-warning mb-3">Balance provisoire</p>}
            <table className="data-table w-full text-sm">
              <thead><tr><th>Compte</th><th>Intitulé</th><th className="text-right">Débit</th><th className="text-right">Crédit</th>
                <th className="text-right">Solde débiteur</th><th className="text-right">Solde créditeur</th></tr></thead>
              <tbody>
                {balance.accounts.map((a) => (
                  <tr key={a.account_number}>
                    <td className="font-mono text-cyan-400">{a.account_number}</td><td>{a.account_name}</td>
                    <td className="text-right">{fmt(a.total_debit)}</td><td className="text-right">{fmt(a.total_credit)}</td>
                    <td className="text-right">{a.solde_debiteur ? fmt(a.solde_debiteur) : ""}</td>
                    <td className="text-right">{a.solde_crediteur ? fmt(a.solde_crediteur) : ""}</td>
                  </tr>
                ))}
                <tr className="font-semibold"><td colSpan={2}>Totaux</td>
                  <td className="text-right">{fmt(balance.totals.total_debit)}</td><td className="text-right">{fmt(balance.totals.total_credit)}</td>
                  <td className="text-right">{fmt(balance.totals.total_solde_debiteur)}</td><td className="text-right">{fmt(balance.totals.total_solde_crediteur)}</td></tr>
              </tbody>
            </table>
            {!balance.is_balanced && <p className="text-danger text-sm mt-3">Balance déséquilibrée : à signaler.</p>}
            <Ignorees items={balance.ecritures_ignorees} />
          </>
        )}

        {onglet === "income-statement" && resultat && (
          <>
            <table className="data-table w-full text-sm">
              <tbody>
                <Montants titre="Charges" lignes={resultat.charges} total={resultat.total_charges} />
                <Montants titre="Produits" lignes={resultat.produits} total={resultat.total_produits} />
                {([
                  ["Résultat des activités ordinaires", resultat.resultat_activites_ordinaires],
                  ["Résultat hors activités ordinaires", resultat.resultat_hors_activites_ordinaires],
                  ["Participation des travailleurs", resultat.participation_des_travailleurs],
                  ["Impôts sur le résultat", resultat.impots_sur_le_resultat],
                ] as [string, number][]).map(([l, v]) => (
                  <tr key={l}><td /><td>{l}</td><td className="text-right">{fmt(v)}</td></tr>
                ))}
                <tr className="font-semibold text-white"><td /><td>Résultat net</td><td className="text-right">{fmt(resultat.resultat_net)}</td></tr>
              </tbody>
            </table>
            <Ignorees items={resultat.ecritures_ignorees} />
          </>
        )}

        {onglet === "balance-sheet" && bilan && (
          <>
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              {(["actif", "passif"] as const).map((cote) => (
                <table key={cote} className="data-table w-full text-sm">
                  <thead><tr><th colSpan={3}>{cote === "actif" ? "Actif" : "Passif"}</th></tr></thead>
                  <tbody>
                    {Object.entries(bilan[cote]).map(([rubrique, lignes]) => (
                      <Montants key={rubrique} titre={RUBRIQUES[rubrique] || rubrique} lignes={lignes} />
                    ))}
                    <tr className="font-semibold text-white"><td /><td>Total {cote}</td>
                      <td className="text-right">{fmt(cote === "actif" ? bilan.total_actif : bilan.total_passif)}</td></tr>
                  </tbody>
                </table>
              ))}
            </div>
            {!bilan.is_balanced && <p className="text-danger text-sm mt-3">Bilan déséquilibré : à signaler.</p>}
            <Ignorees items={bilan.ecritures_ignorees} />
          </>
        )}
      </div>
    </Layout>
  );
};
