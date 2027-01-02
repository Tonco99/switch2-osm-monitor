# PriceTracker

Monitoraggio automatico dei prezzi su **Amazon Italia, Francia, Germania e Spagna** con notifiche istantanee su **Telegram** e dashboard consultabile da browser o come PWA su smartphone.

---

## Come funziona

* **Controllo automatico programmato:** il runner locale (`local_runner.py`) verifica periodicamente disponibilità, venditore, condizione e prezzo dei prodotti monitorati sui quattro negozi europei (`IT`, `FR`, `DE`, `ES`), con routing ibrido diretto/proxy su `amazon.it` e fallback **Keepa Chart OCR** in RAM quando la buybox diretta non è esposta.
* **Catalogo per singolo store (`asins_by_store`):** ogni negozio mantiene il proprio elenco dedicato di codici ASIN (fino a **8** su `IT` e **4** su `FR`/`DE`/`ES` di default), evitando incroci inutili tra mercati diversi.
* **Comandi Telegram reattivi su Edge:** ogni comando inviato in chat (o tramite pulsanti inline) viene elaborato immediatamente dal Cloudflare Worker su `data/products.json` e preso in carico dal runner locale.
* **Notifiche mirate senza falsi positivi:** ricevi un avviso solo quando un prodotto rispetta i filtri attivi (`nuovo` di default), scende sotto soglia con consegna italiana confermata, torna disponibile o cala di almeno **5 €** rispetto all'ultimo alert (fino a 3 schede singole con pulsanti rapidi, oppure elenco raggruppato con link diretti oltre i 3 elementi).
* **Dashboard web e app smartphone:**
  * Mostra di default gli articoli disponibili con mini-griglia specifiche a 2 colonne, barra delle **Soglie attive** per variante, selettore **Prodotto / Categoria** sincronizzato con le tab, stato **Live** con polling silenzioso ogni 60s, telemetria salute store (`paused_asins` inclusi) e cassetto separato per i riferimenti **Keepa OCR** senza buybox.
  * **Android (Chrome):** apri la dashboard → menu `⋮` → **Installa app** (o *Aggiungi a schermata Home*).
  * **iPhone (Safari):** apri la dashboard → icona **Condividi** → **Aggiungi alla schermata Home**.

---

## Guida ai comandi Telegram

### 1. Consultazione e controllo immediato

* **`/lista`** — Catalogo prodotti con soglie, store, ASIN seguiti, filtri e pulsanti rapidi (`Info`, `Offerte`, `Scansiona`, `Pausa`/`Riprendi`).
* **`/info ID`** — Scheda dettagliata di un prodotto (ASIN seguiti per store, ASIN ignorati, keyword incluse/escluse e regole).
* **`/offerte`** — Elenca le offerte confermate attualmente sotto soglia con link diretto e pulsante `🚫 Ignora ASIN`.
* **`/stato`** — Mostra ultima scansione, stato del runner locale, pagine lette, prodotti attivi e salute dei singoli store (`IT`, `FR`, `DE`, `ES`).
* **`/scansiona`** — Accoda subito una scansione completa sul runner locale senza attendere il giro programmato.
* **`/scopri ID`** — Avvia una ricerca mirata di nuovi codici ASIN su Amazon per il prodotto indicato.
* **`/aiuto`** (o `/help`, `/start`) — Mostra la guida in chat con tutti i comandi cliccabili.
* **`/syncmenu`** — Aggiorna il menu nativo `/` nella barra dei messaggi di Telegram.

### 2. Impostare e modificare le soglie di prezzo

Sintassi: `/soglia ID [variante] solo [bundle]`

* **Versione base (console singola e bundle):**
  * `/soglia switch 440 465` → **440 €** console singola, **465 €** bundle.
  * `/soglia ps5 500 540` → **500 €** console singola, **540 €** bundle.
* **Varianti specifiche (es. Digital, Pro, Slim):**
  * `/soglia ps5 digital 450 480` → crea o aggiorna le soglie per le inserzioni *Digital*.
  * `/soglia ps5 digital del` → elimina una variante secondaria.
* **Soglia minima anti-accessori:**
  * `/min ps5 300` — Imposta il pavimento minimo di prezzo (in euro) sotto il quale le inserzioni vengono scartate.

### 3. Gestire catalogo, negozi e codici ASIN

* **Aggiungere, sospendere o eliminare prodotti:**
  * `/aggiungi Steam Deck OLED | 520 | 550`
  * `/pausa ps5` / `/riprendi ps5`
  * `/rimuovi ps5`
* **Keyword e store:**
  * `/includi ps5 playstation,5` — Imposta le parole obbligatorie nel titolo.
  * `/escludi ps5 disc drive,ricondizionato` — Aggiunge parole da scartare nel titolo.
  * `/negozi switch IT,FR,DE,ES` — Seleziona gli store Amazon da monitorare.
* **Gestione manuale degli ASIN:**
  * `/segui ps5 B0CLTBHXWQ [IT]` — Fissa manualmente un ASIN (su tutti gli store o sullo store indicato, protetto dalla rotazione automatica).
  * `/sfissa ps5 B0CLTBHXWQ` — Rimuove il blocco fisso mantenendo l'ASIN nel catalogo seguito.
  * `/ignora ps5 B0BSLTXBPP` — Rimuove un ASIN e lo inserisce in blacklist.

### 4. Personalizzare i filtri delle notifiche

* **Condizione articolo (predefinito: `nuovo`):**
  * `/filtro switch condizione nuovo|usato|tutti`
* **Tipo di venditore (predefinito: `tutti`):**
  * `/filtro ps5 venditore amazon|fba|tutti`
* **Formato (predefinito: `tutti`):**
  * `/filtro switch formato console|bundle|tutti`
* **Consegna IT esplicitamente confermata:**
  * `/filtro switch verificati on|off`
* **Riepilogo silenzioso post-scansione:**
  * `/riepilogo on|off`

### 5. Regole dinamiche sulle specifiche tecniche

Sintassi: `/regola ID nome +kw1,kw2 | -kw3 | on|tag|off|del | trust|notrust`

* `/regola switch batteria +batteria rimovibile,osm | -modello bee | on | trust`
* `/regola ps5 lettore +blu-ray,disco | -solo digitale | on`
* `/filtro switch batteria on|tag|off` — Cambia rapidamente la modalità di una regola esistente.
* `/regola switch batteria del` — Elimina la regola e le relative etichette.