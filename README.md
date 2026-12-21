# Switch 2 EU (OSM) — Auto-Discovery & Alert Monitor

File del progetto:
- `config.json`: prezzo target (470 €), negozi, ASIN noti e regole dei bundle.
- `checker.py`: scansione di Amazon IT, FR, DE, ES, grafici Keepa ed email.
- `.github/workflows/update.yml`: esecuzione oraria con GitHub Actions.
- `index.html`: dashboard per GitHub Pages.

Avvisi:
- **Confermato**: OSM, venduto da Amazon, sotto il target, consegna in Italia confermata dalla pagina.
- **DA VERIFICARE**: sotto il target, ma consegna o venditore non confermati. Il prezzo non viene modificato.

Limiti: Amazon blocca spesso le richieste automatiche, quindi molti prezzi mancano. Gli ASIN in `known_osm_asins` sono considerati OSM senza altre verifiche.

Secret richiesti: `GMAIL_USER`, `GMAIL_APP_PASSWORD`, `ALERT_EMAIL`.
