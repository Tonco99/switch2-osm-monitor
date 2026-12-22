# Monitor Prezzi Amazon EU

Monitoraggio automatico dei prezzi su **Amazon Italia, Francia, Germania e Spagna** con notifiche istantanee su **Telegram** e dashboard consultabile da browser o come app su smartphone.

---

## Come funziona

* **Controllo automatico ogni ora:** il sistema verifica disponibilità, venditore e prezzo dei prodotti monitorati sui quattro negozi europei.
* **Comandi Telegram reattivi:** ogni comando inviato in chat attiva subito l'elaborazione ed esegue l'operazione entro pochi secondi.
* **Notifiche mirate su Telegram:** ricevi un avviso solo quando un prodotto nuovo scende sotto la soglia impostata e rispetta i filtri attivi (evitando doppioni sullo stesso articolo finché il prezzo non scende di almeno altri 5 €).
* **Dashboard web e app smartphone:** la pagina web mostra sempre tutti i prezzi rilevati (anche quelli sopra soglia o con consegna da verificare), il confronto con il tuo obiettivo e lo storico prezzi Keepa a 90 giorni.
  * **Su Android (Chrome):** apri la pagina web → menu `⋮` → **Installa app** (o *Aggiungi a schermata Home*).
  * **Su iPhone (Safari):** apri la pagina web → icona **Condividi** → **Aggiungi alla schermata Home**.

---

## Guida ai comandi Telegram

Puoi gestire prodotti, prezzi e filtri direttamente dalla chat del bot.

### 1. Consultazione e ricerca immediata

* **`/lista`** — Mostra tutti i prodotti monitorati con il rispettivo ID (`switch`, `ps5`), le soglie, gli store attivi, i codici ASIN seguiti e i filtri impostati.
* **`/offerte`** — Elenca le offerte attualmente sotto soglia rilevate nell'ultima scansione.
* **`/scansiona`** — Forza subito un controllo completo dei prezzi senza attendere il giro orario.
* **`/scopri ps5`** — Avvia una ricerca mirata di nuovi codici ASIN su Amazon per il prodotto indicato.
* **`/riepilogo on`** / **`/riepilogo off`** — Attiva o silenzia il messaggio silenzioso di riepilogo al termine di ogni scansione oraria.

### 2. Impostare e modificare le soglie di prezzo

Sintassi: `/soglia ID [variante] solo [bundle]`

* **Solo console e bundle (versione base):**
  * `/soglia switch 440 465` → avvisa sotto **440 €** per la console singola e sotto **465 €** per i bundle.
  * `/soglia ps5 519 549` → imposta **519 €** (console) e **549 €** (bundle) per PlayStation 5 Standard.
* **Varianti specifiche (es. Digital, Pro, Slim):**
  * `/soglia ps5 digital 469 499` → crea o aggiorna le soglie solo per le inserzioni con *Digital* nel titolo.
  * `/soglia ps5 pro 749 799` → crea o aggiorna le soglie solo per le inserzioni *PS5 Pro*.
* **Prezzo unico:**
  * `/soglia switch 450` → imposta **450 €** sia per console singola sia per bundle.

### 3. Gestire prodotti, negozi e codici ASIN

* **Aggiungere un nuovo prodotto** (massimo 3 contemporaneamente):
  * `/aggiungi Steam Deck OLED | 520 | 550`
* **Sospendere, riattivare o eliminare:**
  * `/pausa ps5` — Mette in pausa il monitoraggio senza perdere le impostazioni.
  * `/riprendi ps5` — Riattiva il monitoraggio.
  * `/rimuovi p3` — Elimina definitivamente il prodotto.
* **Escludere parole indesiderate dal titolo:**
  * `/escludi ps5 ricondizionato`
* **Scegliere i negozi Amazon da controllare:**
  * `/negozi switch IT,FR` (valori ammessi: `IT`, `FR`, `DE`, `ES`).
* **Aggiungere manualmente un codice ASIN specifico:**
  * `/segui ps5 B0CLTBHXWQ` (fino a 8 ASIN per prodotto; quelli esauriti a lungo vengono ruotati automaticamente).

### 4. Personalizzare i filtri delle notifiche

* **Tipo di venditore:**
  * `/filtro ps5 venditore amazon` → solo prodotti venduti e spediti da Amazon.
  * `/filtro ps5 venditore fba` → venduti da Amazon oppure spediti da Amazon (FBA).
  * `/filtro ps5 venditore tutti` → qualsiasi venditore (inclusi terzi).
* **Formato (console singola o bundle):**
  * `/filtro switch formato console` → avvisa solo per la console senza giochi/accessori extra.
  * `/filtro switch formato bundle` → avvisa solo per i bundle.
  * `/filtro switch formato tutti` → entrambi.
* **Solo inserzioni completamente verificate:**
  * `/filtro switch verificati on` (oppure `off`).

### 5. Creare regole dinamiche sulle specifiche tecniche

Con `/regola` puoi filtrare qualsiasi caratteristica presente nella scheda tecnica o nella descrizione Amazon (come la batteria rimovibile OSM di Switch 2 o il lettore disco):

* **Aggiungere parole chiave richieste (`+`) o da scartare (`-`):**
  * `/regola switch batteria +batteria rimovibile,osm | -modello bee`
  * `/regola ps5 lettore +blu-ray,disco | -solo digitale`
* **Cambiare comportamento o rimuovere la regola:**
  * `/regola switch batteria on` — Blocca le notifiche se la specifica non corrisponde (mostra comunque l'articolo sul sito).
  * `/regola switch batteria tag` — Mostra solo l'etichetta colorata sulla dashboard senza bloccare le notifiche.
  * `/regola switch batteria off` — Disattiva temporaneamente la regola.
  * `/regola switch batteria del` — Elimina la regola.

---

## Informazioni utili

* **Cosa significa "Offerta valida" vs "Da verificare":** *Offerta valida* indica un prodotto nuovo, venduto secondo i tuoi filtri e con consegna italiana confermata. Se un'inserzione mostra *Consegna IT da verificare*, resta comunque consultabile sul sito così puoi controllarla manualmente.
* **Prezzi export USA senza IVA:** se una pagina Amazon mostra un listino netto extra-UE privo di IVA locale, il bot blocca automaticamente la notifica e segnala sul sito il prezzo stimato comprensivo di IVA.
* **Verifica finale:** prima di completare l'acquisto, controlla sempre descrizione, venditore e codice modello direttamente sulla pagina Amazon collegata.
