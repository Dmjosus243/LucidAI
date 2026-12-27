import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Layout } from "../Components/Layout";
import { AccountPicker } from "../Components/AccountPicker";
import {
  apiError, fmt, getAccounts, previewCashBook, saveCashBook, today,
} from "../Services/api";
import type { AccountItem, CashBookOperation, Currency } from "../Services/api";

interface Ligne extends CashBookOperation {
  key: number;
  account_number: string | null;
  compte_propose: string | null;
  statut?: "propose" | "a_classer";
  confiance?: number;
}

let compteur = 0;
const nouvelleLigne = (currency: Currency = "CDF"): Ligne => ({
  key: ++compteur, date: today(), label: "", piece: "", direction: "out", amount: 0, currency,
  account_number: null, compte_propose: null,
});

const estCaisse = (n: string) => n.startsWith("571");

export const BrouillardCaisse = () => {
  const [comptes, setComptes] = useState<AccountItem[]>([]);
  const [lignes, setLignes] = useState<Ligne[]>([nouvelleLigne()]);
  const [proposees, setProposees] = useState(false);
  const [error, setError] = useState("");
  const [succes, setSucces] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => { getAccounts().then((r) => setComptes(r.data)).catch(() => {}); }, []);

  const maj = (key: number, patch: Partial<Ligne>) =>
    setLignes((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)));

  const saisieValide = (l: Ligne) => l.label.trim() !== "" && l.amount > 0 && !!l.date;
  const aClasser = lignes.filter((l) => !l.account_number).length;

  const proposer = () => {
    setError(""); setSucces("");
    if (!lignes.every(saisieValide)) { setError("Chaque ligne doit avoir une date, un libellé et un montant positif."); return; }
    setBusy(true);
    previewCashBook(lignes.map(({ date, label, piece, direction, amount, currency }) =>
      ({ date, label, piece: piece || undefined, direction, amount, currency })))
      .then((r) => {
        setLignes((ls) => ls.map((l, i) => ({
          ...l, statut: r.data[i].statut, confiance: r.data[i].confiance,
          compte_propose: r.data[i].compte_propose,
          // Une proposition ne remplace jamais un compte déjà choisi par l'utilisateur
          account_number: l.account_number ?? r.data[i].compte_propose,
        })));
        setProposees(true);
      })
      .catch((e) => setError(apiError(e)))
      .finally(() => setBusy(false));
  };

  const enregistrer = () => {
    setError(""); setSucces("");
    if (aClasser > 0) { setError(`${aClasser} opération(s) à classer : choisissez un compte avant d'enregistrer.`); return; }
    setBusy(true);
    saveCashBook(lignes.map(({ date, label, piece, direction, amount, currency, account_number, compte_propose }) =>
      ({ date, label, piece: piece || undefined, direction, amount, currency, account_number, compte_propose })))
      .then((r) => {
        setSucces(`${r.data.count} écriture(s) enregistrée(s), en attente de validation.`);
        setLignes([nouvelleLigne()]);
        setProposees(false);
      })
      .catch((e) => setError(apiError(e)))
      .finally(() => setBusy(false));
  };

  return (
    <Layout>
      <div className="mb-6">
        <h1 className="page-title">Brouillard de caisse</h1>
        <p className="text-gray-500 text-sm mt-1">
          Saisissez les opérations du jour. LucidAI propose un compte pour chacune ; vous pouvez le modifier.
          Les écritures sont créées <strong>en attente</strong> : un gestionnaire les valide.
        </p>
      </div>

      {error && <p className="text-danger text-sm mb-4 bg-danger/10 border border-danger/25 p-3 rounded-xl">{error}</p>}
      {succes && (
        <p className="text-success text-sm mb-4 bg-success/10 border border-success/25 p-3 rounded-xl">
          {succes} <Link to="/ecritures" className="underline">Voir les écritures</Link>
        </p>
      )}

      <div className="card p-4 overflow-x-auto">
        <table className="data-table w-full text-sm">
          <thead>
            <tr>
              <th>Date</th><th>Libellé</th><th>Pièce</th><th>Sens</th><th className="text-right">Montant</th>
              <th>Devise</th>{proposees && <th>Compte de contrepartie</th>}<th />
            </tr>
          </thead>
          <tbody>
            {lignes.map((l) => (
              <tr key={l.key}>
                <td><input type="date" className="input" value={l.date} onChange={(e) => maj(l.key, { date: e.target.value })} /></td>
                <td>
                  <input className="input min-w-[14rem]" value={l.label} placeholder="Ex. Loyer du bureau"
                    onChange={(e) => maj(l.key, { label: e.target.value })} />
                </td>
                <td><input className="input w-28" value={l.piece} placeholder="N° pièce" maxLength={40}
                  onChange={(e) => maj(l.key, { piece: e.target.value })} /></td>
                <td>
                  <select className="input" value={l.direction}
                    onChange={(e) => maj(l.key, { direction: e.target.value as "in" | "out" })}>
                    <option value="in">Entrée</option>
                    <option value="out">Sortie</option>
                  </select>
                </td>
                <td>
                  <input type="number" min="0" step="0.01" className="input w-32 text-right" value={l.amount || ""}
                    onChange={(e) => maj(l.key, { amount: Number(e.target.value) })} />
                </td>
                <td>
                  <select className="input" value={l.currency} onChange={(e) => maj(l.key, { currency: e.target.value as Currency })}>
                    <option value="CDF">CDF</option>
                    <option value="USD">USD</option>
                  </select>
                </td>
                {proposees && (
                  <td>
                    <AccountPicker accounts={comptes} value={l.account_number} exclude={estCaisse}
                      invalid={!l.account_number} onChange={(n) => maj(l.key, { account_number: n })} />
                    <p className="text-[11px] mt-1 text-gray-500">
                      {l.statut === "a_classer" || !l.compte_propose
                        ? <span className="badge badge-warning">À classer</span>
                        : l.account_number === l.compte_propose
                          ? `Proposé (confiance ${Math.round((l.confiance || 0) * 100)} %)`
                          : `Modifié (proposé : ${l.compte_propose})`}
                    </p>
                  </td>
                )}
                <td>
                  <button type="button" className="text-danger text-xs" disabled={lignes.length === 1}
                    onClick={() => setLignes((ls) => ls.filter((x) => x.key !== l.key))}>Retirer</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>

        <div className="flex flex-wrap items-center gap-3 mt-4">
          <button type="button" className="btn btn-ghost"
            onClick={() => setLignes((ls) => [...ls, nouvelleLigne(ls[ls.length - 1]?.currency)])}>
            + Ajouter une ligne
          </button>
          <button type="button" className="btn btn-ghost" disabled={busy} onClick={proposer}>
            {proposees ? "Reproposer les comptes" : "Proposer les comptes"}
          </button>
          <button type="button" className="btn-primary" disabled={busy || !proposees || aClasser > 0} onClick={enregistrer}
            title={aClasser > 0 ? "Des opérations sont à classer" : undefined}>
            Enregistrer {lignes.length} opération(s)
          </button>
          <span className="text-xs text-gray-500 ml-auto">
            Total entrées {fmt(lignes.filter((l) => l.direction === "in").reduce((s, l) => s + l.amount, 0))} ·
            sorties {fmt(lignes.filter((l) => l.direction === "out").reduce((s, l) => s + l.amount, 0))}
          </span>
        </div>
        {proposees && aClasser > 0 && (
          <p className="text-warning text-xs mt-3">
            {aClasser} opération(s) à classer : aucun compte n'est proposé par défaut, choisissez-le dans le plan de comptes.
          </p>
        )}
      </div>
    </Layout>
  );
};
