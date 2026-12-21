# Mise en production du module comptable (Lot 1)

À faire **dans cet ordre**, d'abord sur une copie de la base de production, puis en production.

## 1. Variables d'environnement

| Variable | Valeur |
|---|---|
| `GEMINI_MODEL` | Nom d'un modèle Gemini **stable** (pas d'alias `-latest`). Vérifier qu'il n'est pas retiré : https://ai.google.dev/gemini-api/docs/deprecations. Au 21/12/2026 : `gemini-3.8-flash`. Sans cette variable, l'IA est désactivée et, en production, le serveur refuse de démarrer si `LLM_ENABLED=true`. |
| `BANKING_WEBHOOK_SECRET` | Voir SECURITE.md § 7 bis. |

## 2. Plan de comptes des organisations existantes

Les organisations créées à partir de cette version reçoivent automatiquement le plan
SYSCOHADA révisé. Pour celles qui existent déjà :

```
cd Backend
python -m scripts.charger_plan_comptable              # simulation
python -m scripts.charger_plan_comptable --appliquer
```

## 3. Lignes d'écriture au format unique

```
cd Backend
python -m scripts.migrer_lignes_ecritures              # simulation : liste ce qui serait converti
python -m scripts.migrer_lignes_ecritures --appliquer  # sauvegarde puis conversion
python -m scripts.migrer_lignes_ecritures --annuler    # retour arrière si besoin
```

- Les écritures listées « à corriger à la main » (sans compte, déséquilibrées, ou sur un
  compte absent du plan comme 530 ou 512) restent **hors des états financiers** : elles
  apparaissent dans `ecritures_ignorees` de chaque état jusqu'à leur correction.
- Les numéros de compte ne sont jamais remplacés automatiquement : un comptable décide.

## 4. Contrôles après déploiement

- `GET /api/v1/accounting/balance` : `is_balanced` doit être `true`.
- `GET /api/v1/accounting/transfers/check` : `est_solde` doit être `true` à chaque arrêté.

## Référentiel

`Backend/referentiels/syscohada_revise.csv` est une référence de travail **à valider par un
expert-comptable** (colonne `a_verifier`). Ne pas le placer dans `Backend/data/`, qui est
réservé aux fichiers clients et exclu de Git.
