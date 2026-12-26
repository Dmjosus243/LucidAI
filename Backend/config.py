"""
Configuration centralisée de LucidAI.

Toutes les valeurs viennent des variables d'environnement (fichier .env en local,
variables de l'hébergeur en production). Voir Backend/.env.example.

En production (ENVIRONMENT=production), l'application REFUSE de démarrer si un
secret obligatoire est absent ou trop faible : mieux vaut un serveur arrêté qu'un
serveur dont les jetons de connexion peuvent être falsifiés.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent

_WEAK_SECRETS = {"", "dev_secret_key", "changeme", "secret", "change-me"}


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _list(name: str, default: str = "") -> list[str]:
    return [v.strip() for v in os.getenv(name, default).split(",") if v.strip()]


class Config:
    ENVIRONMENT = os.getenv("ENVIRONMENT", "development").strip().lower()
    IS_DEV = ENVIRONMENT in ("development", "dev", "test")

    # --- Secrets / jetons -------------------------------------------------
    SECRET_KEY = os.getenv("SECRET_KEY", "")
    # Durée de vie du jeton d'accès (minutes). 12 h par défaut au lieu de 7 jours.
    ACCESS_TOKEN_MINUTES = int(os.getenv("ACCESS_TOKEN_MINUTES", "720"))

    # --- URLs ---------------------------------------------------------------
    FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:5173")
    BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8000")
    # Origines CORS autorisées, séparées par des virgules. En production, mettre
    # uniquement le domaine du site (ex: https://app.lucidai.cd).
    CORS_ORIGINS = _list("CORS_ORIGINS", "") or (
        [FRONTEND_URL, "http://localhost:5173", "http://localhost:3000"]
        if ENVIRONMENT in ("development", "dev", "test")
        else [FRONTEND_URL]
    )

    # --- Base de données ------------------------------------------------------
    DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR / 'lucidai.db'}")
    # Connexion DIRECTE pour les migrations (le pooler Supabase en mode transaction gère mal
    # le DDL). Vide = DATABASE_URL.
    DATABASE_MIGRATIONS_URL = os.getenv("DATABASE_MIGRATIONS_URL", "")

    # --- Stockage des fichiers (hors du dépôt Git) ------------------------------
    DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data"))).resolve()
    UPLOADS_DIR = DATA_DIR / "uploads"
    REPORTS_DIR = DATA_DIR / "reports"
    MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "15"))
    MAX_ROWS = int(os.getenv("MAX_ROWS", "200000"))
    # Fichiers importés mais jamais analysés : supprimés après ce délai.
    UPLOAD_TTL_HOURS = int(os.getenv("UPLOAD_TTL_HOURS", "24"))

    # --- IA (Google Gemini) -------------------------------------------------------
    LLM_ENABLED = _bool("LLM_ENABLED", True)
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
    # Aucun modèle par défaut : un nom en dur finit toujours par être retiré par Google.
    # Choisir un modèle STABLE (pas un alias « -latest ») sur
    # https://ai.google.dev/gemini-api/docs/deprecations
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "").strip()
    # Les noms de fournisseurs sont remplacés par des codes avant l'envoi au LLM.
    LLM_PSEUDONYMIZE = _bool("LLM_PSEUDONYMIZE", True)

    # --- Paramètres du moteur d'audit (modifiables sans toucher au code) -------------
    AUDIT_CURRENCY = os.getenv("AUDIT_CURRENCY", "CDF")
    AUDIT_ROUND_AMOUNT_THRESHOLD = float(os.getenv("AUDIT_ROUND_AMOUNT_THRESHOLD", "1000000"))
    AUDIT_ROUND_AMOUNT_MULTIPLE = float(os.getenv("AUDIT_ROUND_AMOUNT_MULTIPLE", "100000"))
    AUDIT_APPROVAL_THRESHOLD = float(os.getenv("AUDIT_APPROVAL_THRESHOLD", "5000000"))
    AUDIT_SPLIT_WINDOW_DAYS = int(os.getenv("AUDIT_SPLIT_WINDOW_DAYS", "7"))
    # Taux de TVA légaux, en pourcentage (RDC : 16 % standard, 8 % réduit, 0 % exonéré)
    AUDIT_VALID_VAT_RATES = [float(x) for x in _list("AUDIT_VALID_VAT_RATES", "0,8,16")]
    AUDIT_BLACKLIST = _list(
        "AUDIT_BLACKLIST",
        "UNKNOWN VENDOR,OFFSHORE CORP,CASH PAYMENT,SHELL HOLDINGS,SOCIETE FANTOME,DOSSIER CASH",
    )

    # --- SMTP ----------------------------------------------------------------------
    SMTP_HOST = os.getenv("SMTP_HOST", "")
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM = os.getenv("SMTP_FROM", "")

    # --- Limitation du nombre de requêtes -----------------------------------------------
    # "memory://" suffit avec un seul processus ; avec plusieurs instances,
    # utiliser Redis : redis://hote:6379/0
    RATE_LIMIT_STORAGE_URI = os.getenv("RATE_LIMIT_STORAGE_URI", "memory://")
    RATE_LIMIT_ENABLED = _bool("RATE_LIMIT_ENABLED", True)

    # --- MaishaPay -------------------------------------------------------------------------
    MAISHAPAY_PUBLIC_KEY = os.getenv("MAISHAPAY_PUBLIC_KEY", "")
    MAISHAPAY_SECRET_KEY = os.getenv("MAISHAPAY_SECRET_KEY", "")
    MAISHAPAY_GATEWAY_MODE = int(os.getenv("MAISHAPAY_GATEWAY_MODE", "0"))  # 0 sandbox, 1 live
    # NE PAS activer sauf si MaishaPay exige la clé secrète dans le formulaire navigateur.
    # Dans ce cas, la clé est visible par tout client qui paie : utilisez une clé dédiée
    # aux paiements entrants, sans droit de retrait/transfert.
    MAISHAPAY_FORM_SENDS_SECRET = _bool("MAISHAPAY_FORM_SENDS_SECRET", False)
    # URL de vérification serveur-à-serveur d'une transaction (fournie par MaishaPay).
    # Sans elle, un paiement signalé "réussi" reste "à vérifier" jusqu'à validation
    # manuelle par un super_admin.
    MAISHAPAY_VERIFY_URL = os.getenv("MAISHAPAY_VERIFY_URL", "")
    SUBSCRIPTION_DAYS = int(os.getenv("SUBSCRIPTION_DAYS", "30"))

    # --- Webhook bancaire -----------------------------------------------------------------
    # Secret partagé avec le fournisseur : chaque appel est signé en HMAC-SHA256.
    # Vide = webhook désactivé (réponse 503).
    BANKING_WEBHOOK_SECRET = os.getenv("BANKING_WEBHOOK_SECRET", "")

    # --- Documentation de l'API (/docs) ------------------------------------------------------
    ENABLE_API_DOCS = _bool("ENABLE_API_DOCS", ENVIRONMENT in ("development", "dev", "test"))

    def validate(self) -> list[str]:
        """Renvoie la liste des problèmes de configuration bloquants."""
        problems = []
        if self.SECRET_KEY in _WEAK_SECRETS or len(self.SECRET_KEY) < 32:
            problems.append(
                "SECRET_KEY absent ou trop faible (32 caractères aléatoires minimum). "
                "Générez-en un avec : python -c \"import secrets; print(secrets.token_urlsafe(48))\""
            )
        if not self.IS_DEV:
            if self.DATABASE_URL.startswith("sqlite"):
                problems.append("DATABASE_URL pointe vers SQLite : utilisez PostgreSQL en production.")
            if not self.FRONTEND_URL.startswith("https://"):
                problems.append("FRONTEND_URL doit être en https:// en production.")
            if self.LLM_ENABLED and not self.GEMINI_API_KEY:
                problems.append("LLM_ENABLED=true mais GEMINI_API_KEY est vide.")
            if self.LLM_ENABLED and not self.GEMINI_MODEL:
                problems.append("LLM_ENABLED=true mais GEMINI_MODEL est vide (nom d'un modèle Gemini stable).")
            if self.GEMINI_MODEL.endswith("-latest"):
                problems.append("GEMINI_MODEL est un alias « -latest » : choisissez un modèle stable versionné.")
            if not self.SMTP_HOST:
                problems.append("SMTP_HOST est vide : les codes de réinitialisation ne peuvent pas être envoyés.")
        return problems


config = Config()

# En développement, une clé faible est tolérée mais une clé aléatoire est générée
# à chaque démarrage (les sessions sont perdues au redémarrage, c'est voulu).
if config.IS_DEV and (config.SECRET_KEY in _WEAK_SECRETS or len(config.SECRET_KEY) < 32):
    import secrets as _secrets

    config.SECRET_KEY = _secrets.token_urlsafe(48)
