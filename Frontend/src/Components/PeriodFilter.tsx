import type { PeriodFilter as Periode } from "../Services/api";

const annee = new Date().getFullYear();

/** Filtre de période : dates libres ou raccourcis (exercice, mois en cours). */
export const PeriodFilter = ({ value, onChange, dateFromDisabled = false }: {
  value: Periode;
  onChange: (p: Periode) => void;
  dateFromDisabled?: boolean;
}) => {
  const mois = new Date().toISOString().slice(0, 7);
  const finMois = new Date(annee, new Date().getMonth() + 1, 0).getDate();
  return (
    <div className="flex flex-wrap items-end gap-3">
      {!dateFromDisabled && (
        <label className="text-xs text-gray-400">
          Du
          <input type="date" className="input block mt-1" value={value.date_from || ""}
            onChange={(e) => onChange({ ...value, date_from: e.target.value || undefined })} />
        </label>
      )}
      <label className="text-xs text-gray-400">
        Au
        <input type="date" className="input block mt-1" value={value.date_to || ""}
          onChange={(e) => onChange({ ...value, date_to: e.target.value || undefined })} />
      </label>
      <button type="button" className="btn btn-ghost text-xs"
        onClick={() => onChange({ date_from: dateFromDisabled ? undefined : `${annee}-01-01`, date_to: `${annee}-12-31` })}>
        Exercice {annee}
      </button>
      <button type="button" className="btn btn-ghost text-xs"
        onClick={() => onChange({ date_from: dateFromDisabled ? undefined : `${mois}-01`, date_to: `${mois}-${finMois}` })}>
        Mois en cours
      </button>
      <button type="button" className="btn btn-ghost text-xs" onClick={() => onChange({})}>Tout</button>
    </div>
  );
};
