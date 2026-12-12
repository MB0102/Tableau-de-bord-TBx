
Dashboard statique qui suit les spreads top-bottom **TB1** et **TB2** sur la zone France (EPEX SPOT), en **day-ahead** et en **intraday**.

- Page publiee : https://mb0102.github.io/Tableau-de-bord-TBx/
- Version Tufte (data-ink maximal, SVG sans dépendance, zéro CDN) : https://mb0102.github.io/Tableau-de-bord-TBx/tufte.html
- v3 robuste : les deux pages lisent d'abord `data/tb_fr.json` (même origine, aucun risque CORS / rate-limit) et **rendent immédiatement** ; le day-ahead live energy-charts.info est ajouté en arrière-plan avec un timeout de 10 s, il ne bloque donc jamais l'affichage. Si tout échoue, la page affiche un message explicite dans les graphiques + un bandeau + un panneau « Diagnostic des sources » qui dit quelle source a échoué et pourquoi (file://, blocage navigateur, 429...). La version Tufte ajoute : annotation du jour max sur les courbes, trait vertical sur le jour sélectionné, export CSV de l'historique, feuille de style d'impression. `scripts/fetch_tb.py` retente les 429/5xx et ne remplace jamais des données existantes par un fetch vide.
- Definitions (methodologie [Modo Energy](https://modoenergy.com/benchmarks/methodology/spread/tbs)) : TB1 = periode la plus chere - la moins chere du jour ; TB2 = somme des 2 periodes les plus cheres - somme des 2 moins cheres ; jour calendaire Europe/Paris ; si le pas de marche est plus fin que le benchmark, on moyenne d'abord (15 min -> horaire pour le benchmark horaire). Spread en EUR/MWh/jour (= EUR/MW/jour) ; valeur annualisee Modo = spread x 365.

## Fonctionnement

- 2026-12-11 : suppression du plafond de 400 jours sur le bloc DA de `data/tb_fr.json` (fusion sans troncature + backfill progressif d'environ 1 an/run vers 2015 via energy-charts, curseur `da_backfill_to`) ; option « tout » ajoutée au sélecteur de période des deux pages ; tableau plafonné à 500 lignes (le CSV exporte toute la période). Références RTE retirées du README (secrets supprimés, source non utilisée).

- 2026-12-10, source intraday retenue : scraping des pages publiques [Market Results d'EPEX SPOT](https://www.epexspot.com/en/market-results) (Continuous Intraday M7 + IDA, zone FR, usage interne) par le workflow, avec accumulation dans le bloc `id` de `data/tb_fr.json` (`ID_SCRAPE_DAYS`, backfill via l'input `backfill_days` du workflow_dispatch). L'intraday trade-level officiel reste payant ([EEX webshop](https://webshop.eex-group.com/epex-spot-public-market-data)). Diagnostic du scraping dans `data/source_status.json`.

- `index.html` et `tufte.html` lisent d'abord `data/tb_fr.json`, puis ajoutent le **day-ahead en direct** depuis l'API publique energy-charts.info (`GET /price?bzn=FR`, pas 15 min, CORS ouvert, CC BY 4.0) en arrière-plan avec timeout, avec un cache `localStorage` (1 h) pour respecter la limite de debit (~2 req/min).
- `.github/workflows/update-data.yml` (cron + push) execute `scripts/fetch_tb.py` qui ecrit `data/tb_fr.json` (DA historique 15 min via energy-charts, rétention sans plafond + backfill progressif ; bloc `id` rempli par scraping des Market Results EPEX SPOT, 3 jours glissants par defaut, backfill via `backfill_days`) et le commit automatiquement.
- La page lit `data/tb_fr.json` pour l'historique DA (et en secours pour le DA live si l'API energy-charts est indisponible).

## Sources de donnees

| Donnee | Source | Cle requise | CORS navigateur |
|---|---|---|---|
| Day-ahead 15 min FR | https://api.energy-charts.info/price?bzn=FR (doc : https://api.energy-charts.info/llms-full.txt) | non | oui |
| Intraday continu M7 FR (source retenue) | Scraping des pages publiques Market Results EPEX SPOT (`modality=Continuous&product=15&market_area=FR&delivery_date=...` (colonne retenue : « Weight Avg. (€/MWh) » du continu M7 ; « Price (€/MWh) » des IDA en secours), fallback IDA1/2/3) | gratuit, usage interne uniquement | non -> GitHub Actions |
| Intraday trade-level officiel (payant) | API/SFTP via https://webshop.eex-group.com/epex-spot-public-market-data | contrat payant | non -> GitHub Actions |
| PRE (prix de règlement des écarts) 15 min FR | ENTSO-E Transparency Platform, API REST `https://web-api.tp.entsoe.eu/api` : `documentType=A85` (Imbalance Prices, item 17.1.G), `processType=A16`, `controlArea_Domain=10YFR-RTE------C` (pour la France, ce code EIC sert de BZ/CA/MBA et couvre la requête A85 ; secours `biddingZone_Domain=10YFR-RTE------C`), périodes UTC `yyyyMMddHHmm`, fenetre maxi 1 an | `ENTSOE_TOKEN` (secret GitHub ; a demander a transparency@entsoe.eu) | non -> GitHub Actions |

Donnees EPEX SPOT re-publiees par RTE : propriete EPEX SPOT SE / Nord Pool AS, usage interne/personnel uniquement.
Prix day-ahead energy-charts : licence CC BY 4.0, attribution energy-charts.info / Bundesnetzagentur | SMARD.de.
PRE ENTSO-E Transparency Platform : licence CC BY 4.0, attribution ENTSO-E.

## Tableau de bord PRE (prix de règlement des écarts, France)

- Page publiee : https://mb0102.github.io/Tableau-de-bord-TBx/pre.html (statique, zéro CDN, SVG inline, mêmes conventions que `tufte.html` : lecture d'abord de `data/pre_fr.json`, rendu immédiat, panneau « Diagnostic des sources », export CSV de tout l'historique, sélecteur de période 30 j / 90 j / 1 an / tout).
- `data/pre_fr.json` : historique PRE France, même format que `tb_fr.json` (points `[epoch_utc_secondes, prix_eur_mwh]`, triés, timezone d'affichage Europe/Paris) :
  - `pre` : courbe principale (prix de règlement des écarts, ISP 15 min depuis le 01/01/2025, 30 min avant) ;
  - `pre_up` / `pre_down` : composantes hausse/baisse quand la source les distingue (vide sinon) ;
  - `cae` : séries mensuelles `{"k": [["2025-01", …]], "solde": [["2025-01", …]]}` (coefficient k et solde du CAE ; non peuplées tant que la source RTE data.rte-france.com n'est pas configurée) ;
  - `pre_backfill_to` : curseur de backfill progressif (borne `PRE_BACKFILL_START`, 2025-01-01 par défaut) ;
  - rétention sans plafond, fusion sans perte, jamais d'écrasement par un fetch vide.
- `scripts/fetch_pre.py` : collecte ENTSO-E A85 (retry 429/5xx, re-fetch de la fenêtre récente pour les valeurs provisoires puis finales, backfill par chunks, no-empty-overwrite), écrit `data/pre_fr.json` et fusionne son diagnostic sous la clé `pre` de `data/source_status.json` (sans écraser le statut TB). Lancé par `.github/workflows/update-data.yml` (mêmes cron) avec `ENTSOE_TOKEN: ${{ secrets.ENTSOE_TOKEN }}`, en `continue-on-error` pour ne jamais bloquer la maj TB. Sans token, le run est ignoré (exit 0) et le statut l'indique. Premier run avec le token : backfill progressif depuis 2025-01-01.
- `scripts/test_fetch_pre.py` : tests unitaires (stdlib) — parsing XML A85 sur échantillon (schémas 451-6 et GL, PT15M/PT30M, réponse zippee, acquittement « No matching data found »), merge/backfill sans perte avec curseur, no-empty-overwrite. Lancer : `python3 scripts/test_fetch_pre.py`.
- Push auto des `data/*.json` sur `main` (ruleset « require PR ») : le workflow minte un token via une **GitHub App dédiée** (`actions/create-github-app-token`) installée sur le dépôt et listée dans la *bypass list* de la ruleset ; secrets requis `APP_ID` + `APP_PRIVATE_KEY` (clé privée `.pem`, permission Contents: read/write). Sans ces secrets, repli sur le `GITHUB_TOKEN` (push alors refusé par la ruleset).
- Réutilisation TBx : `pre.html` lit le bloc `da` de `data/tb_fr.json` pour afficher PRE vs prix spot day-ahead et le spread PRE − spot (aucun re-téléchargement du spot). Les blocs `da`/`id` et les pages `index.html`/`tufte.html` ne sont pas modifiés.

## Test local

```
python3 -m http.server 8000
# puis ouvrir http://localhost:8000
```

## Publication (GitHub Pages)

Pages est active en source "Deploy from a branch", branche `main`, dossier `/ (root)`. Le deploiement se re fait automatiquement a chaque push sur `main`.

- 2026-12-10 : prix intraday retenu = colonne « Weight Avg. (€/MWh) » des pages Continuous M7 (fallback « Price (€/MWh) » des IDA1/2/3) ; le statut `data/source_status.json` indique la source par jour (ex `cont15:96`).
