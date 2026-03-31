# Vinted watcher -> Telegram

Skrypt monitoruje nowe ogloszenia z Vinted i wysyla alerty na Telegram, gdy cena jest ponizej Twojego limitu.

## Czy potrzeba API key?

- Vinted: oficjalnie publicznego API key zwykle nie ma dla takich integracji.
- Telegram: potrzebujesz `TELEGRAM_BOT_TOKEN` i `TELEGRAM_CHAT_ID`.

Skrypt korzysta z endpointu webowego Vinted (nieudokumentowanego), wiec moze przestac dzialac po zmianach po stronie serwisu.

## Szybki start

1. Zainstaluj zaleznosci:

```bash
pip install -r requirements.txt
```

2. Skopiuj pliki przykladowe:

```bash
copy .env.example .env
copy config\searches.example.json config\searches.json
```

3. Ustaw dane Telegram w `.env`:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

4. Wpisz interesujace Cie frazy i limity cen w `config/searches.json`.

Przyklad jednego wpisu:

```json
{
  "name": "Friendy Black Diamond",
  "query": "friend black diamond",
  "max_price_pln": 220
}
```

5. Test jednego cyklu bez wysylki:

```bash
python vinted_watcher.py --once --dry-run --debug
```

6. Uruchom monitoring:

```bash
python vinted_watcher.py
```

## Jak podac przedmioty i prog cenowy?

W pliku `config/searches.json` dodaj pozycje do tablicy `searches`:

- `name`: nazwa alertu (dowolna, dla Ciebie)
- `query`: fraza wyszukiwania na Vinted
- `max_price_pln`: maksymalna cena, dla ktorej wysylamy powiadomienie

Jesli chcesz, zebym od razu przygotowal Ci gotowa liste, podaj mi po prostu pozycje w formacie:

```text
buty wspinaczkowe scarpa = 170
uprzaz petzl = 140
ekspresy wspinaczkowe = 230
```

## Uwagi praktyczne

- Domyslnie skrypt chodzi co 5 minut (`interval_seconds: 300`) z losowym opoznieniem (`jitter_seconds`) dla bardziej naturalnego ruchu.
- Pierwsze uruchomienie nie wysyla hurtowo starych ofert (`bootstrap_without_alerts: true`) i tylko zapamietuje obecne ID.
- Jesli Vinted zacznie blokowac zapytania, ustaw `VINTED_COOKIE` z sesji przegladarki.
