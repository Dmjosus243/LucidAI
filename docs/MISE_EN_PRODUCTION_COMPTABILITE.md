# Mise en production du module comptable (Lots 1 et 2)

À faire **dans cet ordre**, d'abord sur une copie de la base de production, puis en production.

## 1. Variables d'environnement

| Variable | Valeur |
|---|---|
| `GEMINI_MODEL` | Nom d'un modèle Gemini **stable** (pas d'alias `-latest`). Vérifier qu'il n'est pas retiré : https://ai.google.dev/gemini-api/docs/deprecations. Au 21/12/2026 : `gemini-3.8-flash`. Sans cette variable, l'IA est désactivée et, en production, le serveur refuse de démarrer si `LLM_ENABLED=true`. |
| `BANKING_WEBHOOK_SECRET` | Voir SECURITE.md § 7 bis. |
| `DATABASE_MIGRATIONS_URL` | Connexion **directe** à PostgreSQL (Supabase : port 5432, hôte `db.xxxxx.supabase.co`), utilisée par Alembic uniquement. Le pooler en mode transaction (port 6543) gère mal le DDL. Vide = `DATABASE_URL`. |

## 1 bis. Schéma de la base : Alembic

Le schéma est géré par Alembic (`Backend/migrations/versions`). **En production, le
serveur n'applique jamais de migration au démarrage** : il refuse de démarrer tant que
la base n'est pas à la dernière version. Les migrations se lancent à la main, dans
l'ordre des sections 2 et 3 ci-dessous, **après une sauvegarde complète de la base**
(Supabase : sauvegarde à la demande, ou `pg_dump`), et d'abord sur une copie.

- `0001` reprend la base actuelle (créée par l'ancien `init_db`) sans rien perdre : une
  table présente reçoit seulement ses colonnes manquantes.
- `0002` crée ou complète les tables du module comptable (Lots 0 et 1).
- `0003` convertit les lignes d'écriture JSON vers la table `journal_entry_lines`
  (montants Numeric(18,2)), les dates texte vers DATE, et pose les déclencheurs
  « écriture validée immuable » et « débit = crédit à la validation ».

```
cd Backend
alembic current      # vide sur une base jamais migrée
alembic upgrade 0002
```

## 2. Plan de comptes des organisations existantes

Les organisations créées à partir de cette version reçoivent automatiquement le plan
SYSCOHADA révisé. Pour celles qui existent déjà :

```
cd Backend
python -m scripts.charger_plan_comptable              # simulation
python -m scripts.charger_plan_comptable --appliquer
```

## 3. Lignes d'écriture en table (migration 0003)

Une fois le plan de comptes chargé (section 2 : la conversion relie chaque ligne à un
compte du plan de l'organisation) :

```
cd Backend
alembic upgrade head      # conversion, après sauvegarde
alembic downgrade 0002    # retour arrière si besoin : lignes JSON et dates restaurées à l'identique
```

- Avant toute modification, 0003 vérifie les dates : une date illisible **arrête la
  migration sans rien changer** et liste les écritures concernées. Les corriger à la
  main (aucune date n'est devinée), puis relancer.
- Chaque écriture est copiée telle quelle dans `journal_entries_archive_lot1` avant
  conversion ; le retour arrière la restaure depuis cette copie.
- Une écriture inconvertible (sans compte, déséquilibrée, ou sur un compte absent du plan
  comme 530 ou 512) passe au statut `a_corriger` : elle reste **hors des états
  financiers** et apparaît dans `ecritures_ignorees`. Un comptable la ressaisit ; les
  numéros de compte ne sont jamais remplacés automatiquement.
- `0004` crée les journaux CA, BQ, AC, VE, OD de chaque organisation, les exercices et
  périodes mensuelles, et **numérote les écritures déjà validées** (par journal et par
  exercice, dans l'ordre des dates). Une écriture validée sans date ne peut pas être
  numérotée : elle passe en `a_corriger` (statut d'origine archivé, restauré par
  `alembic downgrade 0003`). L'utilisateur des migrations doit être propriétaire des
  tables (la migration suspend un instant le déclencheur d'immuabilité).
- Les écritures en USD exigent le taux du jour de l'organisation
  (`POST /api/v1/accounting/exchange-rates`, source citée, par exemple le taux BCC).

## 4. Règles de saisie à partir du Lot 2b

- Numéro définitif (`CA-2026-000123`) attribué **à la validation**, continu par journal
  et par exercice (année civile).
- Une écriture validée n'est jamais modifiée ni supprimée : on la **contre-passe**
  (`POST /accounting/entries/{id}/reverse`, motif obligatoire), puis on saisit la bonne.
- Un gestionnaire ferme une période mensuelle (`POST /accounting/periods/{id}/close`),
  refusé s'il y reste des écritures en attente. Période fermée : saisie, validation,
  rejet et suppression renvoient 409. Seul un administrateur rouvre, avec un motif
  inscrit au journal d'audit.

## 4 bis. Caisse (Lot 2c)

- Caisse par devise : 5711 uniquement dans des écritures en CDF, 5712 uniquement en USD.
- Une sortie qui rendrait la caisse créditrice, à sa date ou à une date ultérieure, est
  refusée (422). Les écritures en attente comptent : l'argent est déjà sorti.
- Billetage (`POST /api/v1/cash/counts`) : comptage par coupure, comparé au solde
  théorique de fin de journée. Un écart crée une écriture **en attente** (manquant
  658 / 571x, excédent 571x / 758), qu'un gestionnaire valide.
- Les coupures acceptées sont dans `Backend/referentiels/coupures.csv` : **à vérifier**
  par l'organisation (coupures en circulation et acceptées).
- Après la migration 0005 : `GET /api/v1/cash/balance` ne doit afficher aucun solde
  négatif. Une caisse déjà créditrice dans les données existantes bloquera toute
  nouvelle sortie : la régulariser d'abord.

## 5. Contrôles après déploiement

- `GET /api/v1/accounting/balance` : `is_balanced` doit être `true`.
- `GET /api/v1/accounting/transfers/check` : `est_solde` doit être `true` à chaque arrêté.

## Référentiel

`Backend/referentiels/syscohada_revise.csv` est une référence de travail **à valider par un
expert-comptable** (colonne `a_verifier`). Ne pas le placer dans `Backend/data/`, qui est
réservé aux fichiers clients et exclu de Git.
