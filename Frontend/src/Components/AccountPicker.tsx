import { useMemo, useState } from "react";
import type { AccountItem } from "../Services/api";

const normaliser = (s: string) => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();

/** Choix d'un compte du plan de l'organisation, avec recherche par numéro ou intitulé. */
export const AccountPicker = ({
  accounts, value, onChange, invalid = false, exclude = () => false,
}: {
  accounts: AccountItem[];
  value: string | null;
  onChange: (numero: string | null) => void;
  invalid?: boolean;
  exclude?: (numero: string) => boolean;
}) => {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const courant = accounts.find((a) => a.account_number === value);

  const resultats = useMemo(() => {
    const q = normaliser(query.trim());
    return accounts
      .filter((a) => !exclude(a.account_number))
      .filter((a) => !q || a.account_number.startsWith(q) || normaliser(a.account_name).includes(q))
      .slice(0, 40);
  }, [accounts, query, exclude]);

  return (
    <div className="relative min-w-[14rem]">
      <input
        className={`input w-full ${invalid ? "border-danger" : ""}`}
        value={open ? query : courant ? `${courant.account_number} · ${courant.account_name}` : ""}
        placeholder={invalid ? "À classer : choisir un compte" : "Rechercher un compte (n° ou intitulé)"}
        onFocus={() => { setQuery(""); setOpen(true); }}
        onBlur={() => setTimeout(() => setOpen(false), 150)}
        onChange={(e) => setQuery(e.target.value)}
        aria-invalid={invalid}
      />
      {open && (
        <ul className="absolute z-20 mt-1 w-full max-h-64 overflow-y-auto rounded-xl border border-white/10 bg-[#0d1424] shadow-xl">
          {resultats.length === 0 && <li className="px-3 py-2 text-xs text-gray-500">Aucun compte</li>}
          {resultats.map((a) => (
            <li key={a.account_number}>
              <button
                type="button"
                className="w-full text-left px-3 py-1.5 text-sm hover:bg-white/5"
                onMouseDown={(e) => { e.preventDefault(); onChange(a.account_number); setOpen(false); }}
              >
                <span className="font-mono text-cyan-400 mr-2">{a.account_number}</span>
                <span className="text-gray-300">{a.account_name}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
};
