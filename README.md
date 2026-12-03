# Skracacz Linków & Generator Kodów QR (Docker + Zabbix)

Wielokontenerowa aplikacja internetowa umożliwiająca skracanie długich adresów URL, definiowanie własnych aliasów, generowanie kodów QR oraz zliczanie statystyk przekierowań, wdrożona w środowisku kontenerowym z pełnym monitoringiem w systemie **Zabbix 7.0**.

Projekt zrealizowany w ramach przedmiotu **Docker (Lab 9–10)** w Katedrze Informatyki Stosowanej Politechniki Krakowskiej.

---

## Funkcjonalności

* **Skracanie linków:** Automatyczne generowanie losowego, 6-znakowego identyfikatora lub zdefiniowanie własnego aliasu (3–30 znaków: litery, cyfry, `-` oraz `_`) z walidacją unikalności.
* **Szybkie przekierowania (`302 Found`):** Odczyt mapowań z pamięci podręcznej **Redis** (TTL 24h) z automatycznym zapisem do bazy **PostgreSQL** oraz zliczaniem liczby kliknięć.
* **Generator kodów QR:** Dynamiczne generowanie obrazów PNG z kodem QR prowadzącym do skróconego linku (podgląd w oknie modalnym oraz możliwość pobrania pliku).
* **Zarządzanie odnośnikami:** Lista utworzonych linków, kopiowanie adresu jednym kliknięciem oraz usuwanie wpisów przez interfejs webowy.
* **Monitoring infrastruktury i usług:** Kontrola zużycia CPU, pamięci RAM, stanu kontenerów Dockera, dostępności portów baz danych oraz endpointu `/health` w systemie Zabbix.

---

## Architektura rozwiązania

Wszystkie usługi uruchomione są w dedykowanej sieci mostkowej `app_net` (`bridge`) i komunikują się ze sobą po nazwach kontenerów:

| Komponent | Kontener / Obraz | Rola w systemie | Porty / Wolumeny |
| :--- | :--- | :--- | :--- |
| **1. Reverse Proxy & Frontend** | `shortener-nginx` (`nginx:alpine`) | Punkt wejścia do aplikacji; serwuje pliki statyczne (`HTML`/`CSS`/`JS`), kieruje ruch `/api/` oraz przekierowania do backendu, udostępnia `/nginx_status`. | Host: `8080` → `80`<br>Wolumeny: `nginx.conf`, `html/` |
| **2. Backend API** | `shortener-backend` (`Python 3.12` + `FastAPI`) | Logika biznesowa aplikacji, walidacja aliasów, generowanie kodów QR (`qrcode`), endpoint `/health`. | Wewnętrzny: `8000` |
| **3. Cache in-memory** | `shortener-redis` (`redis:7-alpine`) | Przechowywanie mapowań `alias -> URL` w pamięci RAM w celu odciążenia bazy danych. | Wewnętrzny: `6379` |
| **4. Baza danych aplikacji** | `shortener-postgres` (`postgres:16-alpine`) | Trwałe przechowywanie tabeli `links` (aliasy, docelowe URL, licznik kliknięć). | Wewnętrzny: `5432`<br>Wolumen: `app_pg_data` |
| **5. Monitoring (Zabbix)** | `zabbix-server`, `zabbix-web`, `zabbix-agent`, `zabbix-db` | Monitoring metryk kontenerów Dockera (CPU, RAM, stan) oraz dostępności HTTP i portów TCP. | Host: `8081` → `8080` (Web)<br>Gniazdo: `/var/run/docker.sock` |

---

## Struktura katalogów

```text
.
├── compose.yml
├── README.md
├── nginx/
│   ├── nginx.conf
│   └── html/
│       ├── index.html
│       └── style.css
└── backend/
    ├── Dockerfile
    ├── requirements.txt
    └── main.py
```

---

## Uruchomienie projektu

1. W katalogu głównym projektu uruchom wszystkie kontenery:
   ```bash
   docker compose up -d --build
   ```

2. Sprawdź status kontenerów (wszystkie powinny mieć status `Up` / `healthy`):
   ```bash
   docker compose ps
   ```

3. Otwórz usługi w przeglądarce:
   * **Aplikacja (Skracacz linków):** `http://localhost:8080`
   * **Panel Zabbix Web:** `http://localhost:8081` (domyślny login: `Admin`, hasło: `zabbix`)

### Przydatne komendy

* **Przebudowa kontenera backendu po zmianach w kodzie:**
  ```bash
  docker compose up -d --build
  ```
* **Zatrzymanie środowiska (z zachowaniem danych w wolumenach):**
  ```bash
  docker compose down
  ```
* **Całkowite usunięcie środowiska wraz z wolumenami baz danych:**
  ```bash
  docker compose down -v
  ```

---

## Endpointy API

| Metoda | Ścieżka | Opis |
| :--- | :--- | :--- |
| `GET` | `/health` | Diagnostyka połączenia backendu z PostgreSQL i Redis. |
| `POST` | `/api/shorten` | Utworzenie skróconego linku (opcjonalnie z własnym aliasem). |
| `GET` | `/api/links` | Pobranie listy wszystkich skróconych linków i statystyk kliknięć. |
| `DELETE` | `/api/links/{alias}` | Usunięcie wybranego linku z bazy oraz pamięci cache. |
| `GET` | `/api/qr/{alias}` | Wygenerowanie obrazu PNG z kodem QR dla danego aliasu. |
| `GET` | `/{alias}` | Przekierowanie `302 Found` na docelowy adres URL i inkrementacja licznika. |

---

