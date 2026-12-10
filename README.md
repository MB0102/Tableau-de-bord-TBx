# Tableau de bord TBx - France (Day-Ahead vs Intraday)

Dashboard statique qui suit les spreads top-bottom **TB1** et **TB2** sur la zone France (EPEX SPOT), en **day-ahead** et en **intraday**.

- Page publiee : https://mb0102.github.io/Tableau-de-bord-TBx/
- Version Tufte (data-ink maximal, SVG sans dépendance, zéro CDN) : https://mb0102.github.io/Tableau-de-bord-TBx/tufte.html
- v2 robuste : `tufte.html` lit d'abord `data/tb_fr.json` (même origine, aucun risque CORS / rate-limit), puis ajoute le day-ahead live energy-charts.info en appoint ; un panneau « Diagnostic des sources » dans la page indique quelle source a échoué si aucune donnée ne s'affiche. `scripts/fetch_tb.py` retente les 429/5xx et ne remplace jamais des données existantes par un fetch vide.
- Definitions (methodologie [Modo Energy](https://modoenergy.com/benchmarks/methodology/spread/tbs)) : TB1 = periode la plus chere - la moins chere du jour ; TB2 = somme des 2 periodes les plus cheres - somme des 2 moins cheres ; jour calendaire Europe/Paris ; si le pas de marche est plus fin que le benchmark, on moyenne d'abord (15 min -> horaire pour le benchmark horaire). Spread en EUR/MWh/jour (= EUR/MW/jour) ; valeur annualisee Modo = spread x 365.

## Fonctionnement

- `index.html` lit le **day-ahead en direct** depuis l'API publique energy-charts.info (`GET /price?bzn=FR`, pas 15 min, CORS ouvert, CC BY 4.0) avec un cache `localStorage` (1 h) pour respecter la limite de debit (~2 req/min).
- `.github/workflows/update-data.yml` (cron + push) execute `scripts/fetch_tb.py` qui ecrit `data/tb_fr.json` (DA historique + intraday via l'API RTE Wholesale Market si les secrets `RTE_CLIENT_ID` / `RTE_CLIENT_SECRET` sont renseignes dans Settings > Secrets > Actions) et le commit automatiquement.
- La page lit `data/tb_fr.json` pour l'**intraday** (et en secours pour le DA si l'API live est indisponible).

## Sources de donnees

| Donnee | Source | Cle requise | CORS navigateur |
|---|---|---|---|
| Day-ahead 15 min FR | https://api.energy-charts.info/price?bzn=FR (doc : https://api.energy-charts.info/llms-full.txt) | non | oui |
| Intraday / historique consolide FR | API RTE "Wholesale Market" : portail https://data.rte-france.com (catalogue https://data.rte-france.com/catalog/-/api/market/Wholesale-Market/v1.0), OAuth2 `POST https://digital.iservices.rte-france.com/token/oauth/` puis `GET https://digital.iservices.rte-france.com/open_api/...` ; ressource publiee aussi sur https://www.data.gouv.fr/datasets/wholesale-market | oui (gratuite, abonnement API) | non -> GitHub Actions |
| Backup DA | ENTSO-E Transparency `documentType=A44`, domaine `10YFR-RTE------C` (https://web-api.tp.entsoe.eu/api) | token gratuit | non -> serveur |
| Intraday officiel EPEX | API payante via https://webshop.eex-group.com/epex-spot-public-market-data | licence payante | non -> GitHub Actions |

Donnees EPEX SPOT re-publiees par RTE : propriete EPEX SPOT SE / Nord Pool AS, usage interne/personnel uniquement.
Prix day-ahead energy-charts : licence CC BY 4.0, attribution energy-charts.info / Bundesnetzagentur | SMARD.de.

## Test local

```
python3 -m http.server 8000
# puis ouvrir http://localhost:8000
```

## Publication (GitHub Pages)

Pages est active en source "Deploy from a branch", branche `main`, dossier `/ (root)`. Le deploiement se re fait automatiquement a chaque push sur `main`.
