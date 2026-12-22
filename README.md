# Monitor prezzi con bot Telegram

Cerca fino a 3 prodotti su Amazon IT, FR, DE, ES. Si configura dal bot; il sito mostra soltanto.

## Attivazione
1. Su Telegram: @BotFather, /newbot, copia il token e scrivi un messaggio al bot.
2. Apri https://api.telegram.org/botTOKEN/getUpdates e copia "chat" > "id".
3. GitHub > Settings > Secrets and variables > Actions: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (facoltativo KEEPA_API_KEY).
4. Actions > Monitor prezzi > Run workflow.

## Comandi
/aiuto, /lista, /offerte, /scansiona
/aggiungi Nome | soglia | soglia bundle
/soglia ID solo [bundle] [digital]
/pausa ID, /riprendi ID, /rimuovi ID
/escludi ID parola, /negozi ID IT,DE, /segui ID ASIN
/riepilogo on|off

## Filtri
/filtro ID batteria on|off (solo modelli con batteria removibile)
/filtro ID venditore amazon|fba|tutti
/filtro ID formato console|bundle|tutti
/filtro ID verificati on|off (avvisa solo se consegna, condizione e venditore sono confermati)

## Da sapere
- Il bot risponde quando gira il workflow: ogni 5 minuti sulla carta, ma GitHub può ritardare molto.
- Batteria Switch 2: dichiarata, probabile (ASIN in lista), no, non verificata. Fa fede solo la scatola (codice OSM, seriale HLE).
- "Consegna IT da verificare": il prezzo resta visibile sul sito ma le notifiche push attendono conferma della consegna in Italia.
- Amazon può bloccare le richieste e non consente lo scraping.
- Repository pubblico: prodotti e soglie sono visibili.

## Struttura
- `src/`: monitor.py (bot e ricerca), amazon.py (sessione consegna Italia e lettura pagine)
- `docs/`: sito PWA con tema adattivo (GitHub Pages: Settings > Pages > branch main, cartella /docs)
- `data/`: prodotti e stato del bot
- `tests/`: `python -m unittest discover tests`
