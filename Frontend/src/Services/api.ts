import axios from "axios";

export const API_URL = import.meta.env.VITE_API_URL || "http://localhost:8000/api/v1";

export const api = axios.create({ baseURL: API_URL });

api.interceptors.response.use(
  (res) => res,
  (err) => {
    if (err.response?.status === 401) {
      localStorage.removeItem("token");
      delete api.defaults.headers.common["Authorization"];
      const path = window.location.pathname;
      if (!["/login", "/register", "/forgot-password", "/"].includes(path)) {
        window.location.href = "/login";
      }
    }
    return Promise.reject(err);
  }
);

export interface UploadResponse {
  file_id: string;
  preview: Record<string, unknown>[];
  filename: string;
}

export interface AnalysisResultResponse {
  status: "done" | "pending" | "error";
  risk_score?: number;
  anomalies?: {
    type: string;
    severity: "critical" | "high" | "medium" | "low";
    description: string;
    confidence?: number;
    summary?: string;
    reason?: string;
    red_flags?: string[];
    suggested_action?: string;
    rows?: number[];
    source?: string;
  }[];
  data_quality?: { type: string; severity: string; description: string; rows?: number[] }[];
  llm_status?: string;
  engine_version?: string;
  filename?: string;
  error?: string;
}

export interface HistoryItem {
  id: string;
  filename: string;
  status: string;
  risk_score: number;
  created_at: string;
}

export interface User {
  id: string;
  email: string;
  full_name: string;
  role: string;
  is_active: boolean;
  organization_id: string | null;
  created_at?: string;
  temporary_password?: string;
}

export interface OrganizationInfo {
  id: string;
  name: string;
  subscription_tier: string;
  created_at?: string;
  member_count?: number;
}

export interface AuditLogItem {
  id: string;
  user_id: string | null;
  action: string;
  details: Record<string, unknown>;
  ip_address?: string;
  created_at?: string;
}

export interface AdminStats {
  total_users: number;
  total_organizations: number;
  total_analyses: number;
  avg_risk_score: number;
  organizations_by_tier: Record<string, number>;
  users_by_role: Record<string, number>;
}

export interface OrgAnalysis {
  id: string;
  filename: string;
  status: string;
  risk_score: number;
  user_id: string;
  created_at: string;
}

export const uploadFile = async (file: File) => {
  const formData = new FormData();
  formData.append("file", file);
  return api.post<UploadResponse>("/upload", formData, {
    headers: { "Content-Type": "multipart/form-data" },
  });
};

export const startAnalysis = async (fileId: string) => {
  return api.post<{ analysis_id: string; status: string }>(`/analyze/${fileId}`, null, { timeout: 300000 });
};

export const getResults = async (analysisId: string) => {
  return api.get<AnalysisResultResponse>(`/results/${analysisId}`);
};

export const downloadReport = async (analysisId: string) => {
  return api.get(`/report/${analysisId}/pdf`, { responseType: "blob" });
};

export const getHistory = async (skip = 0, limit = 20) => {
  return api.get<HistoryItem[]>("/history", { params: { skip, limit } });
};

export const getUsers = async () => {
  return api.get<User[]>("/users");
};

export const inviteUser = async (data: { email: string; full_name: string; role: string; password?: string }) => {
  return api.post<User>("/users", data);
};

export const updateUser = async (userId: string, data: { role?: string; is_active?: boolean; full_name?: string }) => {
  return api.patch<User>(`/users/${userId}`, data);
};

export const deleteUser = async (userId: string) => {
  return api.delete(`/users/${userId}`);
};

export const getOrganization = async () => {
  return api.get<OrganizationInfo | null>("/organizations/me");
};

// L'abonnement ne se modifie que par un paiement vérifié (voir createCheckoutSession).
export const updateOrganization = async (data: { name?: string }) => {
  return api.patch<OrganizationInfo>("/organizations/me", data);
};

export const getOrgAnalyses = async () => {
  return api.get<OrgAnalysis[]>("/analyses/org");
};

export interface AuditLogPage {
  total: number;
  items: AuditLogItem[];
}

export const getAuditLogs = async (limit = 100, skip = 0, action?: string) => {
  return api.get<AuditLogPage>("/audit-logs", { params: { limit, skip, action } });
};

export const exportAuditLogs = async () => {
  return api.get("/audit-logs/export", { responseType: "blob" });
};

export const getAdminStats = async () => {
  return api.get<AdminStats>("/admin/stats");
};

export interface OrgWithMembers {
  id: string;
  name: string;
  subscription_tier: string;
  created_at: string | null;
  analyses_count: number;
  members: User[];
}

export const getAdminOrganizations = async () => {
  return api.get<OrgWithMembers[]>("/admin/organizations");
};

export const createCheckoutSession = async (plan: string) => {
  return api.post<{ checkout_url: string; transaction_ref: string }>("/billing/checkout", { plan });
};

export const forgotPassword = async (email: string) => {
  return api.post<{ ok: boolean }>("/auth/forgot-password", { email });
};

export const resetPassword = async (email: string, otp: string, new_password: string) => {
  return api.post<{ ok: boolean; message: string }>("/auth/reset-password", { email, otp, new_password });
};

// ----------------------------------------------------------------------
// Feature 1 — OCR + validation humaine
// ----------------------------------------------------------------------
export interface OcrLine {
  label: string;
  date?: string | null;
  amount?: number | null;
  tax_rate?: number | null;
  confidence: number;
}

export interface OCRDocument {
  id: string;
  filename: string;
  status: "pending" | "validated" | "rejected";
  engine: string;
  confidence: number;
  lines: OcrLine[];
  created_at?: string;
}

/** Format unique d'une ligne d'écriture (identique côté API). */
export interface JournalLine {
  account_number: string;
  /** Montants en CDF (devise des états financiers). */
  debit: number;
  credit: number;
  label: string;
  /** Montants dans la devise de l'écriture, si elle n'est pas en CDF. */
  debit_devise?: number;
  credit_devise?: number;
}

export interface JournalEntry {
  id: string;
  entry_ref: string;
  date?: string | null;
  label?: string | null;
  journal_code?: string;
  currency?: string;
  /** CDF pour 1 unité de devise (1 pour une écriture en CDF). */
  exchange_rate?: number;
  source: string;
  confidence: number;
  /** pending | validated | rejected | a_corriger */
  status: string;
  transfer_ref?: string | null;
  /** Numéro définitif attribué à la validation (ex. CA-2026-000123). */
  numero?: string | null;
  /** Contre-passation : id de l'écriture annulée. */
  reverses_id?: string | null;
  /** Numéro de la contre-passation qui annule cette écriture. */
  reversed_by?: string | null;
  lines: JournalLine[];
  created_at?: string;
}

/** Montant d'une écriture : total de ses débits. */
export const entryAmount = (e: { lines?: JournalLine[] }) =>
  (e.lines ?? []).reduce((total, l) => total + (Number(l.debit) || 0), 0);

export const uploadOcrDocument = async (file: File) => {
  const formData = new FormData();
  formData.append("file", file);
  return api.post<OCRDocument>("/ocr/upload", formData, {
    headers: { "Content-Type": "multipart/form-data" },
  });
};

export const getOcrDocuments = async () => {
  return api.get<OCRDocument[]>("/ocr/documents");
};

export const validateOcrDocument = async (docId: string, lines: OcrLine[]) => {
  return api.post<{ ok: boolean; doc_id: string; entries: string[]; message?: string }>(
    `/ocr/documents/${docId}/validate`,
    { lines },
  );
};

export const rejectOcrDocument = async (docId: string) => {
  return api.post<{ ok: boolean; doc_id: string }>(`/ocr/documents/${docId}/reject`);
};

export const getJournalEntries = async (limit = 200) => {
  return api.get<JournalEntry[]>("/ocr/entries", { params: { limit } });
};

// ----------------------------------------------------------------------
// Feature 2 — Rapprochement bancaire automatisé
// ----------------------------------------------------------------------
export interface ReconResult {
  status: "auto" | "matched" | "unmatched";
  confidence: number;
  entry_index: number | null;
  statement_index: number | null;
  statement_line?: { date?: string; description?: string; amount?: number } | null;
}

export interface ReconImportResponse {
  statement_id: string;
  account_id: string;
  lines_count: number;
  automation_rate: number;
  results: ReconResult[];
}

export interface BankStatementItem {
  id: string;
  account_id: string | null;
  date_range: string | null;
  source: string;
  lines_count: number;
  created_at?: string;
}

export const importStatement = async (file: File, accountId?: string) => {
  const formData = new FormData();
  formData.append("file", file);
  // account_id est un paramètre d'URL côté API (et non un champ du formulaire)
  return api.post<ReconImportResponse>("/recon/import", formData, {
    headers: { "Content-Type": "multipart/form-data" },
    params: accountId ? { account_id: accountId } : undefined,
  });
};

export const getStatements = async () => {
  return api.get<BankStatementItem[]>("/recon/statements");
};

// ----------------------------------------------------------------------
// Feature 5 — Assistant conversationnel
// ----------------------------------------------------------------------
export interface ChatSessionItem {
  id: string;
  title: string;
  created_at?: string;
}

export interface ChatMessageItem {
  id: string;
  role: "user" | "assistant";
  content: string;
  mode?: string;
  created_at?: string;
}

export const createChatSession = async (title?: string) => {
  return api.post<ChatSessionItem>("/chat/sessions", { title });
};

export const getChatSessions = async () => {
  return api.get<ChatSessionItem[]>("/chat/sessions");
};

export const getChatMessages = async (sessionId: string) => {
  return api.get<ChatMessageItem[]>(`/chat/sessions/${sessionId}/messages`);
};

export const sendChatMessage = async (
  sessionId: string,
  content: string
) => {
  return api.post<{
    user_message: ChatMessageItem;
    assistant_message: ChatMessageItem;
  }>(`/chat/sessions/${sessionId}/messages`, { content });
};

// ----------------------------------------------------------------------
// Feature 7 — APIs bancaires & webhooks
// ----------------------------------------------------------------------
export interface BankAccountItem {
  id: string;
  label: string;
  bank_code: string | null;
  currency: string;
  provider: string;
  last_sync_at?: string | null;
}

export interface WebhookEventItem {
  id: string;
  provider: string;
  event_type: string | null;
  status: string;
  payload: Record<string, unknown>;
  received_at?: string | null;
}

export const createBankAccount = async (data: {
  label: string;
  bank_code?: string;
  currency?: string;
  provider?: string;
}) => {
  return api.post<BankAccountItem>("/banking/accounts", data);
};

export const getBankAccounts = async () => {
  return api.get<BankAccountItem[]>("/banking/accounts");
};

export const deleteBankAccount = async (accountId: string) => {
  return api.delete<{ ok: boolean }>(`/banking/accounts/${accountId}`);
};

export const getWebhookEvents = async (limit = 100) => {
  return api.get<WebhookEventItem[]>("/banking/webhook/events", { params: { limit } });
};

// ----------------------------------------------------------------------
// Feature 3 — Écritures prédictives (journal de caisse)
// ----------------------------------------------------------------------
export interface PredictedEntryItem extends JournalEntry {
  category?: string;
  description?: string;
  status: "pending" | "validated" | "rejected";
}

export interface CashOperationInput {
  date?: string;
  description: string;
  amount: number;
  direction: "in" | "out";
  currency?: "CDF" | "USD";
}

export interface CashOperationToClassify {
  date?: string;
  description: string;
  amount: number;
  direction: "in" | "out";
  currency: string;
}

export const predictFromCash = async (operations: CashOperationInput[]) => {
  return api.post<{
    created: PredictedEntryItem[];
    count: number;
    a_classer: CashOperationToClassify[];
    questions_expert: string[];
  }>("/predict/from-cash", { operations });
};

export const getPredictions = async () => {
  return api.get<PredictedEntryItem[]>("/predict/pending");
};

export const validatePrediction = async (entryId: string) => {
  return api.post<{ ok: boolean; status: string }>(`/predict/${entryId}/validate`);
};

export const rejectPrediction = async (entryId: string) => {
  return api.post<{ ok: boolean; status: string }>(`/predict/${entryId}/reject`);
};

// ============================================================
// Comptabilité (Lot 2d) : écritures, états, exports, caisse
// ============================================================

/** Message d'erreur lisible renvoyé par l'API (detail FastAPI, texte ou liste). */
export const apiError = (err: unknown, fallback = "Échec de la requête"): string => {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => (d as { msg?: string }).msg || "").join(" ; ") || fallback;
  return fallback;
};

export interface AccountItem {
  account_number: string;
  account_name: string;
  nature?: string | null;
  is_active: boolean;
}

export interface PeriodFilter {
  date_from?: string;
  date_to?: string;
}

export const getAccounts = async () => api.get<AccountItem[]>("/accounting/accounts");

export const listEntries = async (params: PeriodFilter & { status?: string; journal_code?: string; limit?: number; offset?: number }) =>
  api.get<{ total: number; entries: JournalEntry[] }>("/accounting/entries", { params });

export const validateEntry = async (id: string) => api.post<JournalEntry>(`/accounting/entries/${id}/validate`);
export const rejectEntry = async (id: string) => api.post<JournalEntry>(`/accounting/entries/${id}/reject`);
export const deleteEntry = async (id: string) => api.delete(`/accounting/entries/${id}`);
export const reverseEntry = async (id: string, motif: string, date?: string) =>
  api.post<JournalEntry>(`/accounting/entries/${id}/reverse`, { motif, date: date || undefined });

export interface LedgerAccount {
  account_number: string;
  account_name: string;
  entries: { date: string | null; entry_ref: string; numero: string | null; journal_code: string; label: string;
    debit: number; credit: number; solde_cumule: number }[];
  total_debit: number;
  total_credit: number;
  balance: number;
}

export interface IgnoredEntry { entry_ref: string; raison: string }

export interface LedgerResponse { accounts: LedgerAccount[]; ecritures_ignorees: IgnoredEntry[] }

export interface TrialBalanceResponse {
  provisoire: boolean;
  accounts: { account_number: string; account_name: string; total_debit: number; total_credit: number;
    solde_debiteur: number; solde_crediteur: number }[];
  totals: { total_debit: number; total_credit: number; total_solde_debiteur: number; total_solde_crediteur: number };
  is_balanced: boolean;
  ecritures_ignorees: IgnoredEntry[];
}

export interface AmountLine { account_number: string; account_name: string; montant: number }

export interface IncomeStatementResponse {
  charges: AmountLine[];
  produits: AmountLine[];
  total_charges: number;
  total_produits: number;
  resultat_activites_ordinaires: number;
  resultat_hors_activites_ordinaires: number;
  participation_des_travailleurs: number;
  impots_sur_le_resultat: number;
  resultat_net: number;
  ecritures_ignorees: IgnoredEntry[];
}

export interface BalanceSheetResponse {
  actif: Record<string, AmountLine[]>;
  passif: Record<string, AmountLine[]>;
  total_actif: number;
  total_passif: number;
  is_balanced: boolean;
  ecritures_ignorees: IgnoredEntry[];
}

export const getLedger = async (params: PeriodFilter & { account_number?: string }) =>
  api.get<LedgerResponse>("/accounting/ledger", { params });
export const getTrialBalance = async (params: PeriodFilter & { provisoire?: boolean }) =>
  api.get<TrialBalanceResponse>("/accounting/balance", { params });
export const getIncomeStatement = async (params: PeriodFilter) =>
  api.get<IncomeStatementResponse>("/accounting/income-statement", { params });
export const getBalanceSheet = async (params: { date_to?: string }) =>
  api.get<BalanceSheetResponse>("/accounting/balance-sheet", { params });

export type StatementKind = "ledger" | "balance" | "income-statement" | "balance-sheet";

/** Télécharge un état en PDF ou Excel (généré par le serveur). */
export const downloadStatement = async (
  etat: StatementKind, format: "pdf" | "xlsx", params: PeriodFilter & { provisoire?: boolean; account_number?: string },
) => {
  const res = await api.get(`/accounting/export/${etat}`, { params: { ...params, format }, responseType: "blob" });
  const url = URL.createObjectURL(res.data as Blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${etat}_${params.date_to || "a-ce-jour"}.${format}`;
  a.click();
  URL.revokeObjectURL(url);
};

// ---------- Caisse ----------

export type Currency = "CDF" | "USD";

export interface CashBookOperation {
  date: string;
  label: string;
  piece?: string;
  direction: "in" | "out";
  amount: number;
  currency: Currency;
}

export interface CashBookProposal extends CashBookOperation {
  statut: "propose" | "a_classer";
  categorie: string;
  compte_propose: string | null;
  confiance: number;
}

export const previewCashBook = async (operations: CashBookOperation[]) =>
  api.post<CashBookProposal[]>("/cash/book/preview", { operations });

export const saveCashBook = async (
  operations: (CashBookOperation & { account_number: string | null; compte_propose: string | null })[],
) => api.post<{ created: JournalEntry[]; count: number }>("/cash/book", { operations });

export interface CashCountItem {
  id: string;
  date: string;
  currency: Currency;
  account_number: string;
  counted_total: number;
  theoretical_total: number;
  difference: number;
  lines: { denomination: number; quantity: number; total: number }[];
  entry: { id: string; entry_ref: string; status: string; numero: string | null } | null;
  created_at: string | null;
}

export const getDenominations = async (currency: Currency) =>
  api.get<{ currency: Currency; denominations: number[]; a_verifier: boolean }>("/cash/denominations", { params: { currency } });
export const getCashBalance = async (date?: string) =>
  api.get<{ date: string; caisses: { account_number: string; currency: Currency; solde: number }[] }>("/cash/balance", { params: { date } });
export const createCashCount = async (data: { date: string; currency: Currency; lines: { denomination: number; quantity: number }[] }) =>
  api.post<CashCountItem>("/cash/counts", data);
export const getCashCounts = async () => api.get<CashCountItem[]>("/cash/counts");

/** Montant au format français : 1 234 567,89 */
export const fmt = (n: number | null | undefined) =>
  n === null || n === undefined ? "" : n.toLocaleString("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export const today = () => new Date().toISOString().slice(0, 10);
