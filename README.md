# Tableau de bord TBx - France (Day-Ahead vs Intraday)

Dashboard statique qui suit les spreads top-bottom **TB1** et **TB2** sur la zone France (EPEX SPOT), en **day-ahead** et en **intraday**.

- Page publiee : https://mb0102.github.io/Tableau-de-bord-TBx/
- Version Tufte (data-ink maximal, SVG sans dépendance, zéro CDN) : https://mb0102.github.io/Tableau-de-bord-TBx/tufte.html
- v3 robuste : les deux pages lisent d'abord `data/tb_fr.json` (même origine, aucun risque CORS / rate-limit) et **rendent immédiatement** ; le day-ahead live energy-charts.info est ajouté en arrière-plan avec un timeout de 10 s, il ne bloque donc jamais l'affichage. Si tout échoue, la page affiche un message explicite dans les graphiques + un bandeau + un panneau « Diagnostic des sources » qui dit quelle source a échoué et pourquoi (file://, blocage navigateur, 429...). La version Tufte ajoute : annotation du jour max sur les courbes, trait vertical sur le jour sélectionné, export CSV de l'historique, feuille de style d'impression. `scripts/fetch_tb.py` retente les 429/5xx et ne remplace jamais des données existantes par un fetch vide.
- Definitions (methodologie [Modo Energy](https://modoenergy.com/benchmarks/methodology/spread/tbs)) : TB1 = periode la plus chere - la moins chere du jour ; TB2 = somme des 2 periodes les plus cheres - somme des 2 moins cheres ; jour calendaire Europe/Paris ; si le pas de marche est plus fin que le benchmark, on moyenne d'abord (15 min -> horaire pour le benchmark horaire). Spread en EUR/MWh/jour (= EUR/MW/jour) ; valeur annualisee Modo = spread x 365.

## Fonctionnement

- 2026-12-10 ~08:55 : re-saisie des secrets RTE (recopie depuis la fiche app).

- 2026-12-10, source intraday retenue : scraping des pages publiques [Market Results d'EPEX SPOT](https://www.epexspot.com/en/market-results) (Continuous Intraday M7 + IDA, zone FR, usage interne) par le workflow, avec accumulation dans le bloc `id` de `data/tb_fr.json` (`ID_SCRAPE_DAYS`, backfill via l'input `backfill_days` du workflow_dispatch). L'API RTE v3 ne couvre que le day-ahead J/J+1 ([guide v3.0](https://data.rte-france.com/documents/20182/224298/FR_GU_API_Wholesale_Market_v03.00.pdf)) et l'intraday trade-level officiel reste payant ([EEX webshop](https://webshop.eex-group.com/epex-spot-public-market-data)). Diagnostic du scraping dans `data/source_status.json`.

- `index.html` et `tufte.html` lisent d'abord `data/tb_fr.json`, puis ajoutent le **day-ahead en direct** depuis l'API publique energy-charts.info (`GET /price?bzn=FR`, pas 15 min, CORS ouvert, CC BY 4.0) en arrière-plan avec timeout, avec un cache `localStorage` (1 h) pour respecter la limite de debit (~2 req/min).
- `.github/workflows/update-data.yml` (cron + push) execute `scripts/fetch_tb.py` qui ecrit `data/tb_fr.json` (DA historique 15 min via energy-charts ; bloc `id` rempli par scraping des Market Results EPEX SPOT, 3 jours glissants par defaut, backfill via `backfill_days`) et le commit automatiquement.
- Déclenchement manuel du 2026-12-10 après ajout des secrets RTE (vérification intraday).
- La page lit `data/tb_fr.json` pour l'historique DA (et en secours pour le DA live si l'API energy-charts est indisponible).

## Sources de donnees

| Donnee | Source | Cle requise | CORS navigateur |
|---|---|---|---|
| Day-ahead 15 min FR | https://api.energy-charts.info/price?bzn=FR (doc : https://api.energy-charts.info/llms-full.txt) | non | oui |
| Day-ahead J/J+1 FR (cross-check) | API RTE "Wholesale Market" v3, unique ressource `france_power_exchanges` : OAuth2 `POST https://digital.iservices.rte-france.com/token/oauth/` puis `GET https://digital.iservices.rte-france.com/open_api/wholesale_market/v3/france_power_exchanges` — AUCUN parametre : retourne J ou J+1 selon l'heure, resolution 15 min ([guide v3.0](https://data.rte-france.com/documents/20182/224298/FR_GU_API_Wholesale_Market_v03.00.pdf)) ; publiee aussi sur https://www.data.gouv.fr/datasets/wholesale-market | oui (gratuite, abonnement API) | non -> GitHub Actions |
| Backup DA | ENTSO-E Transparency `documentType=A44`, domaine `10YFR-RTE------C` (https://web-api.tp.entsoe.eu/api) | token gratuit | non -> serveur |
| Intraday continu M7 FR (source retenue) | Scraping des pages publiques Market Results EPEX SPOT (`modality=Continuous&product=15&market_area=FR&delivery_date=...` (colonne retenue : « Weight Avg. (€/MWh) » du continu M7 ; « Price (€/MWh) » des IDA en secours), fallback IDA1/2/3) | gratuit, usage interne uniquement | non -> GitHub Actions |
| Intraday trade-level officiel (payant) | API/SFTP via https://webshop.eex-group.com/epex-spot-public-market-data | contrat payant | non -> GitHub Actions |

Donnees EPEX SPOT re-publiees par RTE : propriete EPEX SPOT SE / Nord Pool AS, usage interne/personnel uniquement.
Prix day-ahead energy-charts : licence CC BY 4.0, attribution energy-charts.info / Bundesnetzagentur | SMARD.de.

## Test local

```
python3 -m http.server 8000
# puis ouvrir http://localhost:8000
```

## Publication (GitHub Pages)

Pages est active en source "Deploy from a branch", branche `main`, dossier `/ (root)`. Le deploiement se re fait automatiquement a chaque push sur `main`.

- 2026-12-10 : prix intraday retenu = colonne « Weight Avg. (€/MWh) » des pages Continuous M7 (fallback « Price (€/MWh) » des IDA1/2/3) ; le statut `data/source_status.json` indique la source par jour (ex `cont15:96`).
