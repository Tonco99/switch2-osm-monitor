# Changelog

Tutte le modifiche rilevanti al progetto **PriceTracker** (`switch2-osm-monitor`) sono documentate in questo file.

## [2.8.0] - 2027-01-02

### Added
- **Raggruppamento dinamico notifiche e offerte (`worker.js`):** inviati fino a 3 elementi come schede singole con pulsanti inline e raggruppati automaticamente in un elenco compatto con link diretti oltre i 3 elementi (`formatGroupedOffersHtml()`, `formatGroupedDiscoveriesHtml()`), eliminando il taglio a 6 elementi su `/offerte`, `freshAlerts` e `discovered_asins`.
- **Test di regressione dashboard e CSV (`tests/test_monitor.py`):** estesa la suite a 34 test con verifica della protezione contro CSV formula injection (`csvCell`) e dell'assenza delle vecchie etichette IVA in `docs/index.html`.

### Changed
- **Deduplica `scan_id` subordinata al recapito Telegram (`worker.js`):** separati `hasDuplicateKey()` e `markDuplicateKey()` affinché lo `scan_id` venga marcato come elaborato solo dopo la conferma di invio (`sendReply` / `broadcastToAllChats`), evitando la perdita di notifiche in caso di errori temporanei delle API Telegram.
- **Pulizia etichette prezzo e deduplica UI (`docs/index.html`, `worker.js`, `README.md`):** rimossi i riferimenti obsoleti al calcolo IVA (`vat`, `vat_rate`, `vat_excluded`) dalla dashboard sostituendoli con `Prezzo stimato` e `Prezzo da verificare`, estratti gli helper `getConfirmedDeals()` e `csvCell()`, deduplicato `enforceAsinCap()` su `/ignora` e `/sfissa` e allineata la documentazione dei comandi.

### Fixed
- **Protezione da CSV Formula Injection (`docs/index.html`):** sanitizzate le celle testuali esportate in CSV anteponendo `'` ai valori che iniziano con `=`, `+`, `-`, `@`, `\t` o `\r`.
- **Messaggio coda `/scansiona` (`worker.js`):** allineata la stima di avvio al polling ogni 60 secondi del runner locale (`avvio entro ~1 min`).

## [2.7.0] - 2027-01-01

### Added
- **Estrazione varianti Twister a costo zero (`src/raccolta.py`):** aggiunta `extract_twister_asins()` per raccogliere automaticamente gli ASIN delle varianti dal JSON interno (`dimensionValuesDisplayData`, `asinToDimensionIndexMap`) e dai nodi `#twister` delle schede `/dp/`.
- **Budget mensile proxy e routing ibrido IT (`src/pianificatore.py`, `src/raccolta.py`, `src/monitor.py`):** tracciamento mensile delle richieste proxy con primo tentativo diretto gratuito su `amazon.it` e fallback via proxy in assenza di buybox, supportato dalle dataclass tipizzate `FetchResult`, `EsitoCheck` ed `EsitoSearch`.
- **Pre-processing immagini Keepa OCR (`src/raccolta.py`):** aggiunta `preprocess_keepa_image()` (scala di grigi, `autocontrast`, upscale 3x e binarizzazione) con lettura mirata dei ritagli prezzo in `fetch_keepa_ocr_price()`.
- **Suite di test estesa a 33 test (`tests/test_monitor.py`):** aggiunta copertura per estrazione `seller_name` (`amazon`, `fba`, `third`), priority variante `pro` e bundle, cooldown ASIN a 6 ore, anti-flap buybox a 2 letture, budget mensile proxy, routing ibrido IT, varianti twister e integrità DOM/JS di `docs/index.html`.

### Changed
- **Cooldown ASIN a 6 ore e anti-flap buybox (`src/pianificatore.py`, `src/monitor.py`):** portata la pausa degli ASIN senza offerta a 6 ore (`COOLDOWN_NO_PRICE_SEC`) dopo 2 letture vuote consecutive (con immunità per `pinned_asins`), evitando falsi reset su singola lettura vuota e saltando l'OCR su ASIN in pausa.
- **Estrazione dedicata del nome venditore (`src/raccolta.py`):** introdotta `_extract_dedicated_seller_name()` con precedenza ai selettori dedicati (`#sellerProfileTriggerId`, `#tabular-buybox`, `#merchant-info`) prima del fallback testuale.

### Fixed
- **Calcolo IVA basato esclusivamente sulla consegna (`src/raccolta.py`):** riordinata `_evaluate_vat()` dando priorità alle diciture esplicite IVA esclusa/inclusa e alla destinazione di consegna (Italia vs estero/USA) ed eliminando euristiche legate al tipo di venditore.
- **Telemetria `waf_blocks` in `fetch_page()` (`src/raccolta.py`):** ripulito l'aggiornamento del contatore `waf_blocks` in caso di blocco WAF o HTML corto.

## [2.6.2] - 2026-12-27

### Added
- **Test di regressione IVA venditore e stato store parziale (`tests/test_monitor.py`):** estesa la suite a 29 test con verifica della differenza di calcolo IVA tra listini venduti da Amazon e venditori terzi su IP USA con consegna IT, oltre alla classificazione `partial` degli store con letture riuscite seguite da blocchi.

### Changed
- **Esclusioni edizioni gioco Switch 2 e pulizia catalogo (`data/products.json`, `data/bot_state.json`):** aggiunte keyword di esclusione multilingua (`switch 2 edition`, `edizione switch 2`, `édition switch 2`, `edición switch 2`) sul prodotto `switch`, rimossi due ASIN di giochi standalone su DE (`B0FBMHQ8LS`, `B0HLPHR2PF`) e ripuliti i falsi alert da prezzi netti nello stato.

### Fixed
- **Calcolo IVA su listini Amazon con IP USA (`src/raccolta.py`, `src/monitor.py`):** applicata l'IVA dello store ai prezzi netti venduti direttamente da Amazon privi di dicitura IVA inclusa anche quando la consegna IT è attiva da IP estero, lasciando invariati i prezzi dei venditori terzi.
- **Classificazione stato store `partial` (`src/monitor.py`):** marcato lo store come `partial` anziché `blocked` quando almeno una scheda viene letta correttamente prima dei blocchi anti-bot.

## [2.6.1] - 2026-12-27

### Added
- **Test di regressione isolamento store e hook (`tests/test_monitor.py`):** estesa la suite a 22 test con copertura su isolamento per store dei `pinned_asins`, discovery senza propagazione cross-store con sostituzione slot morti (`no_price >= 2`), pulizia chiavi orfane in `_gc_state()`, prevenzione falsi picchi netto→ivato nello storico e integrità del wrapper `amazon.py`.
- **Compatibilità Excel su export CSV (`docs/index.html`):** aggiunta BOM UTF-8 (`\uFEFF`) al file CSV esportato per preservare correttamente simbolo `€` e caratteri accentati su Windows.

### Changed
- **Contrasto soglie in dark mode (`docs/index.html`):** migliorata la leggibilità dei valori `.threshold-pill strong` nella barra delle soglie attive con tema scuro.

### Fixed
- **Isolamento ASIN per store e pulizia stato (`src/monitor.py`, `src/amazon.py`):** bloccata la propagazione cross-store degli ASIN scoperti e dei `pinned_asins` già assegnati, abilitata la sostituzione degli slot occupati da ASIN senza buybox (`no_price >= 2`) a store pieno, completata la rimozione delle chiavi orfane in `_gc_state()`, evitati falsi rincari nello storico nella transizione prezzo netto → prezzo ivato e preservati `proxy_calls` ed `ESITO_NET_ERROR` sincronizzando gli hook in `amazon.py`.

## [2.6.0] - 2026-12-27

### Added
- **Catalogo ASIN separato per store (`data/products.json`, `src/pianificatore.py`, `src/monitor.py`, `worker.js`):** migrazione da `asins` globale a `asins_by_store` (`IT`, `FR`, `DE`, `ES`) con tetti dedicati `max_asins_it: 8` e `max_asins_other: 4`.
- **Interruttore proxy configurabile (`data/products.json`, `src/raccolta.py`):** aggiunto flag `settings.proxy_enabled` per attivare o disattivare il routing proxy su `amazon.it`.
- **Trigger cron di backup su GitHub Actions (`.github/workflows/monitor.yml`):** aggiunto `schedule` alle `50 6,10,14,18,22 * * *` coordinato con il cron primario del Cloudflare Worker (`20 6,10,14,18,22 * * *`).

### Changed
- **Payload strutturato Worker → GitHub Actions (`.github/workflows/monitor.yml`, `src/monitor.py`):** passaggio diretto di `ACTION`, `TARGET_PID` e `TRIGGER_SOURCE` tramite `client_payload`.
- **Vista predefinita dashboard (`docs/index.html`):** filtro *Disponibilità* impostato di default su *Nascondi i non disponibili* (`priced`).

### Fixed
- **Visibilità schede Keepa OCR (`docs/index.html`):** corretta `isOcrOnlyRef()` affinché i riferimenti `keepa_ocr` compaiano sempre nel cassetto dedicato indipendentemente dal `seller_type` ereditato o dal filtro `priced`.

## [2.5.0] - 2026-12-26

### Added
- **Gate scansione completa (`src/monitor.py`, `worker.js`):** i tick automatici del cron avviano una scansione completa solo dopo 230 minuti dall'ultima. I comandi manuali partono subito.
- **Pulizia di `bot_state.json` (`src/monitor.py`):** a fine scansione vengono rimosse le chiavi orfane di `prev_prices`, `asin_stats`, `alerted`, `query_idx` e `last_discovery`.
- **Circuit breaker Keepa OCR (`src/amazon.py`):** dopo il primo `403` o `429` i tentativi OCR si fermano per il resto della run.
- **Log della ricerca ASIN (`src/raccolta.py`):** per ogni ricerca vengono stampati risultati trovati, accettati e fino a 5 titoli scartati dal filtro.

### Changed
- **Proxy solo per Amazon.it (`src/raccolta.py`, `.github/workflows/monitor.yml`):** `AMAZON_PROXY_URL` è usato soltanto per `/dp/<ASIN>` e `/s?k=` di `amazon.it`, con timeout di 45 secondi. FR, DE ed ES restano diretti.
- **Prezzi netti letti da Amazon (`src/raccolta.py`, `src/monitor.py`, `worker.js`, `docs/index.html`):** diventano `confirmed` con l'IVA dello store calcolata ed esplicitata nelle notifiche e sulle card. Le stime Keepa OCR restano `estimated`.
- **Filtro Disponibilità (`docs/index.html`):** opzioni rinominate in *Nascondi i non disponibili* e *Nascondi quelli con prezzo*. I riferimenti solo OCR contano come non disponibili.
- **Suite di test estesa a 27 test (`tests/test_monitor.py`, `tests/test_monitor_fix.py`).**

### Fixed
- **Cron che forzava la scansione (`src/monitor.py`):** il `/scansiona` automatico non è più trattato come richiesta manuale.
- **IVA aggiunta due volte via proxy (`src/raccolta.py`):** su `amazon.it` un blocco consegna senza la parola "Italia" non fa più considerare il prezzo netto.
- **Schede riciclate (`src/monitor.py`):** soglia, variante e tag vengono ricalcolati dalla configurazione attuale; senza prezzo la condizione è `unknown`.
- **Query e accenti (`src/raccolta.py`):** nella ricerca si usa la prima alternativa di `a|b` e il confronto ignora gli accenti (`tivusat` / `tivùsat`).
- **Titoli nei risultati di ricerca (`src/raccolta.py`):** il filtro legge tutti gli `h2` e il testo dell'immagine, non solo il primo `h2`, che può contenere la sola marca.

## [2.4.0] - 2026-12-26

### Added
- **Selettore Prodotto / Categoria e badge contesto (`docs/index.html`):** aggiunto menu a tendina **Prodotto / Categoria** nei filtri generali sincronizzato bidirezionalmente con le tab superiori e con `localStorage`, oltre al badge identificativo del prodotto sulle card nella vista *Tutti i prodotti*.
- **Telemetria ASIN in cooldown (`docs/index.html`, `worker.js`, `src/monitor.py`):** tracciamento esplicito del contatore `paused_asins` nei `store_metrics`, mostrato sia nelle pillole salute store della dashboard sia nel comando `/stato` su Telegram.

### Changed
- **Esiti HTTP/WAF espliciti e isolamento blocchi (`src/amazon.py`, `src/monitor.py`):** classificazione granulare delle risposte Amazon (`ok`, `blocked`, `not_found`, `net_error`) con circuit breaker per store su blocchi consecutivi e gestione dedicata del cooldown per singolo ASIN (`paused_asins`).
- **Badge stato scheda più chiari (`docs/index.html`):** differenziazione visiva tra `★ Offerta valida`, `✓ Confermato IT`, `Prezzo rilevato`, `IVA non verificata` e `Non disponibile` nella `.status-strip` delle card.
- **Suite di test estesa a 20 test (`tests/test_monitor.py`):** aggiunta copertura end-to-end per round-robin equo, isolamento dei blocchi per singolo store e gestione degli esiti di fetch.

## [2.3.0] - 2026-12-26

### Added
- **Comando `/sfissa ID ASIN` e gestione tetto ASIN fissati (`worker.js`):** nuovo comando Telegram (registrato anche in `BOT_COMMANDS_MENU` e `/aiuto`) per rimuovere il blocco da `pinned_asins` mantenendo l'ASIN nel catalogo seguito, affiancato da `enforceAsinCap()` per garantire la priorità degli ASIN fissati entro `max_asins` e dall'inizializzazione esplicita `pinned_asins: []` su `/aggiungi`.
- **Polling automatico silenzioso e indicatore Live (`docs/index.html`):** aggiornamento periodico ogni `60s` sospeso automaticamente quando la scheda è nascosta (`visibilitychange`), con refresh immediato al ritorno dopo almeno `30s`, diff su `updated_at` per evitare sfarfallii e badge di stato **`● Live`**, **`● Nuovi dati`** e **`In pausa`**.

### Changed
- **Stato coda in `/stato` (`worker.js`):** `buildStatusView()` segnala `🔄 Scansione in coda` quando `pending_scan` o `pending_discover` è attivo in `data/products.json` prima dell'avvio effettivo del runner GitHub Actions.

## [2.2.0] - 2026-12-26

### Added
- **Modalità scoperta completa ("Trova Tutto") (`src/monitor.py`, `data/products.json`):** discovery disaccoppiata dalle soglie prezzo con ingresso automatico nel catalogo di tutti gli ASIN validi (inclusi venditori terzi e listini sopra soglia) e notifica Telegram silenziosa con pulsante rapido `🚫 Ignora ASIN`.
- **Catalogo PlayStation 5 (`data/products.json`, `src/monitor.py`):** supporto al prodotto `ps5` con sinonimi OR (`ps5|playstation 5`), pavimento `min: 200` e varianti `base`, `digital` e `pro`.
- **Schede "Non disponibile" e filtro dedicato (`src/monitor.py`, `docs/index.html`):** conservazione in `docs/data.json` e dashboard delle inserzioni temporaneamente prive di buybox (`price: null`, `price_status: "unavailable"`), filtro *"Solo non disponibili"*, visibilità anche con *"Solo Nuovo"* attivo e ripristino automatico dell'allerta al rientro in stock.
- **Supporto proxy opzionale (`src/amazon.py`):** instradamento delle richieste HTML tramite variabile d'ambiente `AMAZON_PROXY_URL` (supporto sia a prefisso URL sia a placeholder `{url}`).
- **CI e licenza:** workflow `.github/workflows/tests.yml` (esclusi `data/**` e `docs/data.json`) per eseguire la suite `unittest` su push e file `LICENSE` (MIT).

### Changed
- **Priorità varianti e limiti catalogo (`data/products.json`, `src/monitor.py`):** priorità di matching per `pro` prima di `digital`, limite `max_asins` portato a `16` per prodotto, match a parola intera in `title_ok` e rimozione di esclusioni generiche (`joy-con`, `joycon`, `super mario` su `switch`; `gioco`, `controller` su `ps5`).
- **Tetto Keepa OCR indipendente (`src/amazon.py`, `src/monitor.py`):** lettura OCR del grafico Keepa estesa fino a `5000 €` indipendentemente dalle soglie di notifica, con scansione sia della colonna destra sia del riquadro inferiore del grafico.
- **Hardening Worker & Workflow (`worker.js`, `.github/workflows/monitor.yml`):** confronto costante SHA-256 per `WEBHOOK_SECRET`, compatibilità ES2020 (`Object.prototype.hasOwnProperty`), `pinned_asins` su `/segui` e `/ignora`, controllo limite ASIN in `/segui` e abort esplicito su conflitto rebase nel workflow.
- **Suite di test (`tests/test_monitor.py`):** consolidamento in 13 test end-to-end deterministici su discovery, circuit breaker (`no_buybox_limit`), OCR fallback, rientro in stock, protezione `pinned_asins` e idempotenza webhook.

### Fixed
- **Concatenazione blocchi HTML su Telegram (`worker.js`):** corretto template literal `${block}` in `splitHtmlBlocks()` per evitare il troncamento dei messaggi sopra i 3800 caratteri.
- **Pulizia sezioni usato & storage (`src/amazon.py`, `docs/index.html`):** gestione `#usedOnlyBuybox` e pulizia delle sezioni usato prima dell'analisi del buybox principale; protezione `try/catch` sugli accessi `localStorage` per tema e filtri.
- **Protezione ASIN fissati (`src/monitor.py`):** evitata la rimozione impropria degli ASIN in `pinned_asins` durante `check()`, `_normalize_stale_item()` e `_merge_discovered_asins()`.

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