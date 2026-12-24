# Changelog

Tutte le modifiche rilevanti al progetto **PriceTracker** (`switch2-osm-monitor`) sono documentate in questo file.

## [Unreleased] - 2026-12-24

### Added
- Nuovo workflow CI `.github/workflows/tests.yml` (esclusi `data/**` e `docs/data.json`) per eseguire la suite di test su push.
- Aggiunto file `LICENSE` (MIT).
- Aggiunto il test di regressione `test_pinned_asin_survives_invalid_title_and_nan_threshold_rejected` in `tests/test_monitor.py`.

### Changed
- `data/products.json`: rimosse esclusioni generiche (`joy-con`, `joycon`, `super mario` su `switch`; `gioco`, `controller` su `ps5`) e aggiunta `dualsense wireless controller`.
- `src/monitor.py`: match a parola intera in `title_ok`, validazione `math.isfinite`, stato `skipped` su store senza letture, conteggio scarti multi-store (`rejected`) e deduplica `update_id` senza scarto per ordine.
- `worker.js` e `src/monitor.py`: supporto `pinned_asins` in `/segui` e `/ignora` e controllo limite ASIN in `/segui`.
- `.github/workflows/monitor.yml`: sostituito `git pull --rebase -X ours` con abort e exit esplicito su conflitto.
- `docs/index.html`: `try/catch` sugli accessi `localStorage` per tema e filtri.

### Fixed
- `src/amazon.py`: gestione `#usedOnlyBuybox` e pulizia sezioni usato prima dell'analisi del buybox.
- Protezione ASIN fissati da rimozioni improprie in `check()`, `_normalize_stale_item()` e `_merge_discovered_asins()`.

### Notes
- `node --check worker.js` non eseguito in locale; deploy Worker, separazione proprietari JSON e refactoring modulare ancora aperti.

## [2.1.0] - 2026-12-23

### Added
- **Fallback Keepa Chart OCR in RAM (`src/amazon.py`, `src/monitor.py`):** estrazione via Tesseract OCR in memoria dal grafico PNG Keepa quando il prezzo Amazon non è esposto, senza scrittura di immagini su disco.
- **Fallback "Tutte le opzioni di acquisto" (`src/amazon.py`):** lettura di riserva dai box `#buybox-see-all-buying-choices` / `#olpLinkWidget_feature_div` quando la buybox principale è nascosta.
- **Protezione ASIN fissati (`/segui`) e geo-blocco (`src/monitor.py`):** gli ASIN fissati manualmente non vengono mai rimossi automaticamente; le pagine con titolo ma buybox geo-bloccata non incrementano i contatori di eliminazione.
- **Ri-alert su calo prezzo (`src/monitor.py`):** nuova notifica Telegram se un'offerta già segnalata scende di almeno `5 €`.

### Changed
- **Filtri accessori e marker IVA multilingua (`src/amazon.py`):** aggiunti `plaque`, `coque`, `carcasa`, `funda`, `faceplate` e varianti `HT` / `hors taxes` / `exkl. mwst`.
- **Cloudflare Worker (`worker.js`):** isolamento completo dei comandi su Edge (`/start`, `/menu`, `/riepilogo on|off`, blocco comandi sconosciuti), compatibilità con reset pulito di `data/products.json` e normalizzazione timestamp ISO nel cron.

### Fixed
- **Dashboard web (`docs/index.html`):** corretto `ReferenceError` su `STORES` nella nota IVA (`storesMeta()`), aggiunti badge `Parziale` / `Non aggiornato` e nota dedicata alle stime `keepa_ocr`.

## [2.0.0] - 2026-12-22

### Added
- **Prodotti illimitati (`max_products: 0`):** rimosso il tetto al numero di prodotti monitorati, con budget pagine per singola esecuzione (`max_pages_per_run: 32`) e rotazione equa di store e prodotti ad ogni run.
- **Blacklist ASIN per prodotto (`/ignora ID ASIN`):** aggiunto campo `ignored_asins` e pulsante inline `🚫 Ignora ASIN` sotto ogni offerta Telegram per bloccare i falsi positivi con un tap.
- **Comando `/info ID` e `/syncmenu`:** scheda dettagliata on-demand con ASIN seguiti/ignorati e keyword, più sincronizzazione del menu `/` nativo su Telegram.
- **Deduplica e retry concorrenza Cloudflare ↔ GitHub:** cache `update_id` lato Cloudflare Worker, registro `processed_updates` contro i re-run di GitHub Actions, `cache: "no-store"` su GitHub API e retry automatico su `HTTP 409 Conflict`.
- **Recap post-scansione compatto:** riepilogo unico con durata in secondi, copertura pagine, elenco numerato delle offerte attive e salute per singolo store (`IT`, `FR`, `DE`, `ES`).
- **Dashboard web potenziata (`docs/index.html`):**
  - Refresh garantito senza cache (`Cache-Control: no-store` + query string timestamp).
  - 4 card KPI interattive (Offerte sotto soglia cliccabile, Miglior prezzo, Inserzioni/Pagine, Salute store).
  - Bandiere SVG nitide su desktop e mobile, banner di sblocco quando i filtri `localStorage` nascondono offerte attive, storico prezzi locale (`history`) ed esportazione CSV (`⬇ CSV`).

### Changed
- **Unica fonte di verità per le modifiche configurazione:** spostati anche `/aggiungi` e `/ignora` su Cloudflare Edge con merge sicuro degli ASIN scoperti in `src/monitor.py` e `git pull --rebase -X ours` nel workflow.
- **Messaggi Telegram snelliti:** `/lista` compatto con soglie leggibili per variante, aggiornamento in-place (`editMessageText`) sui pulsanti `Pausa`/`Riprendi`, suddivisione automatica sopra i 3800 caratteri e URL Amazon canonici (`/dp/ASIN`).

### Fixed
- **Hardening anti-bot (`src/amazon.py` & `.github/workflows/monitor.yml`):**
  - Distinzione tra `HTTP 404` (`NOT_FOUND`) e blocchi WAF/CAPTCHA (`awswaf`, `challenge.js`, `gokuprops`, `opfcaptcha`, `202`/`429`/`503`).
  - Contatore blocchi globale sull'IP del runner con pausa di cooldown, cookie `csm-hit` realistico, `Referer` contestuale e jitter casuale iniziale sui run schedulati.
  - Estrazione prezzo di riserva (`meta[itemprop="price"]` / JSON) quando il blocco principale non è presente.
- **Fix `/escludi` con virgola:** parsing multi-keyword separato da virgola allineato tra Worker JS e `src/monitor.py` (rimosso `"hdd,graugear"` da `ps5.exclude` e ignorato `B0BSLTXBPP`).
- **Validazione `/soglia` e pulizia metadati:** bloccate varianti create per errore su argomenti malformati e rimozione automatica delle etichette orfane su `/regola ... del`.

### Removed
- Menu a tendina duplicato per la selezione del prodotto nei filtri generali della dashboard web (mantenuta la barra a schede in alto).
- Ricaricamento infinito degli ASIN senza prezzo valido nella coda `previous`.
