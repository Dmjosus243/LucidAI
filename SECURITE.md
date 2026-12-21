# Sécurité de LucidAI — ce qu'il faut configurer

Ce document accompagne la branche `develop`. Il liste ce qui doit être en place
**avant** de fusionner `develop` dans `main` et de mettre le site en ligne.

---

## 1. Organisation des branches

| Branche   | Rôle                                                                     |
|-----------|--------------------------------------------------------------------------|
| `main`    | Code **en production**. On n'y pousse jamais directement.                |
| `develop` | Intégration des améliorations. Testée automatiquement (CI).              |
| `feature/…`, `fix/…` | Une branche par amélioration, créée depuis `develop`.          |

Cycle : `feature/x` → Pull Request vers `develop` → tests verts → Pull Request
`develop` → `main` → déploiement.

### Protections GitHub (Settings → Branches → Add branch ruleset)

Pour `main` **et** `develop` :

- [ ] *Require a pull request before merging* (au moins 1 relecture pour `main`)
- [ ] *Require status checks to pass* : cocher `backend`, `frontend`, `secrets` (workflow CI)
- [ ] *Block force pushes* et *Restrict deletions*
- [ ] *Require linear history* (facultatif, historique plus lisible)

### Paramètres du dépôt (Settings → Code security)

- [ ] **Dependabot alerts** et **Dependabot security updates** : activés
  (le fichier `.github/dependabot.yml` propose les mises à jour chaque semaine sur `develop`)
- [ ] **Secret scanning** et **Push protection** : activés (bloque un `git push` contenant une clé)
- [ ] **Passer le dépôt en privé** : il contient la logique métier et les règles de détection
  de fraude ; un fraudeur qui les lit sait comment les contourner.
- [ ] Compte GitHub protégé par la **double authentification (2FA)**.

---

## 2. Secrets : où les mettre

**Règle unique : aucun secret dans le code, ni dans Git, ni dans le frontend.**

| Secret                         | Où le mettre                                       | Notes |
|--------------------------------|----------------------------------------------------|-------|
| `SECRET_KEY`                   | Variables d'environnement de l'hébergeur          | 48+ caractères aléatoires, différent en dev et en prod. L'application **refuse de démarrer** en production s'il manque. |
| `DATABASE_URL`                 | Hébergeur                                          | Utilisateur PostgreSQL dédié, pas le compte `postgres` admin. |
| `GEMINI_API_KEY`               | Hébergeur                                          | Clé restreinte à l'API Gemini, avec quota journalier. |
| `MAISHAPAY_SECRET_KEY`         | Hébergeur                                          | **À régénérer** : l'ancienne version l'exposait dans la page de paiement. |
| `SMTP_PASSWORD`                | Hébergeur                                          | Mot de passe d'application, pas celui de la boîte. |
| `VITE_API_URL`                 | `Frontend/.env.local` ou hébergeur du frontend    | Public par nature (tout `VITE_*` est visible dans le navigateur). |

Modèles : `Backend/.env.example` et `Frontend/.env.example`. Copier en `.env` /
`.env.local` en local ; ces fichiers sont ignorés par Git.

Générer une clé :

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

---

## 3. Actions immédiates (une seule fois)

1. **Régénérer la clé secrète MaishaPay** dans l'espace marchand. L'ancienne page
   `/billing/pay/...` l'affichait dans son code source.
2. **Demander à MaishaPay** leur API de vérification de transaction serveur-à-serveur
   et renseigner `MAISHAPAY_VERIFY_URL` (puis adapter `verify_with_maishapay()` dans
   `Backend/api/routes/billing.py` au format exact de leur réponse). En attendant,
   chaque paiement passe en « à vérifier » et un `super_admin` le valide via
   `POST /api/v1/admin/payments/{reference}/approve` après contrôle dans l'espace marchand.
3. **Vérifier les abonnements existants** : toute organisation passée en `pro` ou
   `enterprise` sans paiement correspondant dans MaishaPay a pu exploiter l'ancienne faille.
   ```sql
   SELECT id, name, subscription_tier, subscription_status FROM organizations
   WHERE subscription_tier <> 'free';
   ```
4. **Vérifier les comptes `super_admin`** : l'ancienne version permettait à n'importe quel
   inscrit d'en créer un.
   ```sql
   SELECT email, created_at, invited_by FROM profiles WHERE role = 'super_admin';
   ```
   Désactivez tout compte inconnu.
5. **Purger l'historique Git** des rapports PDF et de `lucidai.db` s'ils ont contenu
   de vraies données clients (ils sont retirés du suivi dans `develop`, mais restent
   dans les anciens commits) :
   ```bash
   pip install git-filter-repo
   git filter-repo --invert-paths --path-glob 'Backend/reports/*.pdf' --path lucidai.db
   git push --force --all
   ```
   (À faire en accord avec toute personne ayant cloné le dépôt.)

---

## 4. Ce que la branche `develop` corrige

| Faille de l'audit                                   | Correctif |
|-----------------------------------------------------|-----------|
| Callback de paiement non vérifié                    | Table `payments`, référence aléatoire de 80 bits, vérification serveur ou validation manuelle, idempotence |
| Clé secrète MaishaPay dans la page HTML             | Retirée (option explicite `MAISHAPAY_FORM_SENDS_SECRET`, désactivée) |
| Auto-modification de l'abonnement                   | `subscription_tier` retiré de `PATCH /organizations/me` |
| Plan Pro facturé, Enterprise activé                 | Plan lu dans la table `payments` |
| Un inscrit pouvait créer un `super_admin`           | Rôles attribuables limités ; tests |
| `SECRET_KEY` par défaut                             | Démarrage refusé en production ; clé aléatoire en dev |
| Rapports PDF partagés entre clients                 | Un PDF par analyse (UUID), dossier hors dépôt, accès contrôlé |
| IDOR sur résultats / rapports / analyse             | Règle d'accès unique `get_analysis_for_user` |
| Brute-force de l'OTP                                | 5 essais max, code haché, 15 min, limitation par IP |
| Pas de limitation de débit                          | `slowapi` sur connexion, inscription, OTP, upload, paiement |
| Jetons non révocables                               | `token_version` : changement de mot de passe/rôle/désactivation = déconnexion |
| Énumération des comptes                             | Messages identiques, temps de réponse constant |
| Mots de passe faibles                               | 10 caractères minimum, mélange, liste noire |
| Upload sans limite                                  | 15 Mo, contrôle du contenu réel, 200 000 lignes max, suppression après analyse |
| Données envoyées à Gemini                           | Pseudonymisation des fournisseurs, désactivable (`LLM_ENABLED=false`) |
| Injection de prompt                                 | Données délimitées, sortie validée, sévérité plafonnée |
| Dépendances vulnérables (python-jose…)              | PyJWT, toutes les dépendances à jour, `pip-audit` + `npm audit` en CI |
| `/docs` exposé, pas d'en-têtes de sécurité          | `/docs` désactivé en production ; CSP, HSTS, X-Frame-Options… |
| État en mémoire (`storage.py`)                      | Tout est en base : fonctionne avec plusieurs instances et après redémarrage |

---

## 5. Mise en production : liste de contrôle

**Hébergement du backend**
- [ ] `ENVIRONMENT=production` et toutes les variables de `Backend/.env.example` renseignées
- [ ] HTTPS obligatoire (certificat géré par l'hébergeur ou Let's Encrypt)
- [ ] Lancement : `uvicorn main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips="<IP du proxy>"`
- [ ] Taille maximale des requêtes au niveau du proxy (Nginx : `client_max_body_size 16m;`)
- [ ] `DATA_DIR` sur un disque persistant, **chiffré**, sauvegardé, non accessible depuis le web
- [ ] Plusieurs instances ? `RATE_LIMIT_STORAGE_URI=redis://…` et `DATA_DIR` partagé (ou stockage objet)

**Base de données (Supabase / PostgreSQL)**
- [ ] Utilisateur applicatif dédié avec droits limités aux tables de LucidAI
- [ ] Sauvegardes automatiques activées et **restauration testée**
- [ ] Accès réseau limité (pas d'exposition publique du port 5432 si possible)
- [ ] Si les tables sont exposées via l'API Supabase : activer le **Row Level Security**

**Frontend**
- [ ] `VITE_API_URL` en `https://`
- [ ] En-têtes de sécurité côté hébergeur du frontend (Netlify/Vercel : fichier `_headers` / `vercel.json`) :
      `Content-Security-Policy`, `X-Frame-Options: DENY`, `Referrer-Policy`

**Comptes**
- [ ] Créer le premier `super_admin` directement en base (aucune route publique ne le permet)
- [ ] Un seul `super_admin` nominatif par personne, mot de passe long, jamais partagé

**Juridique / conformité**
- [ ] Conditions d'utilisation et politique de confidentialité mentionnant l'usage de
      Google Gemini (sous-traitant), la durée de conservation des rapports et la
      suppression des fichiers sources après analyse
- [ ] Contrat de traitement des données avec les cabinets clients

---

## 6. Surveillance continue

- CI GitHub Actions (`.github/workflows/ci.yml`) à chaque push/PR : tests, `ruff` (règles
  de sécurité Bandit incluses), `pip-audit`, `npm audit`, recherche de secrets (gitleaks).
- Journal d'audit (`/api/v1/audit-logs`) : surveiller `login.failed`,
  `auth.reset_password_failed`, `billing.callback_unknown_ref`, `billing.payment_to_verify`.
- Paiements à valider : `GET /api/v1/admin/payments?status=to_verify`.
- Revue des dépendances : accepter les Pull Requests Dependabot après passage de la CI.

## 7. En cas d'incident

1. Changer `SECRET_KEY` (déconnecte tout le monde) et les clés exposées (MaishaPay, Gemini, SMTP, base).
2. Désactiver les comptes suspects (`PATCH /api/v1/users/{id}` avec `is_active=false`).
3. Exporter le journal d'audit avant toute autre action.
4. Prévenir les clients concernés si des données ont pu fuiter.

## 7 bis. Webhook bancaire (`POST /api/v1/banking/webhook`)

- Désactivé (503) tant que `BANKING_WEBHOOK_SECRET` est vide.
- Chaque appel doit porter l'en-tête `X-LucidAI-Signature: sha256=<HMAC-SHA256(secret, corps brut)>` ;
  sinon 401. Le secret se met dans les variables de l'hébergeur, jamais dans le dépôt.
- L'organisation est retrouvée par l'identifiant LucidAI du compte bancaire (`account_id`),
  jamais par son libellé.
- Le secret est commun à la plateforme : le communiquer uniquement au fournisseur bancaire,
  et le changer en cas de doute.

## 8. Reste à faire (prochaines étapes)

- File de tâches dédiée (Redis + RQ/arq) pour les analyses, au lieu des tâches de fond FastAPI.
- Jeton de session en cookie `HttpOnly` + jeton de rafraîchissement (au lieu de `localStorage`).
- Double authentification (TOTP) pour `org_admin` et `super_admin`.
- Lien d'invitation par email au lieu du mot de passe temporaire affiché.
- Migrations Alembic au lieu du SQL de `init_db()`.
- Paramètres du moteur d'audit par organisation (seuils, devise USD/CDF, liste de surveillance).
