#!/usr/bin/env python3
"""
Téléchargement des bougies H4 et D1 (200 dernières bougies clôturées) pour
les 28 paires majeures, depuis les fichiers publics Dukascopy (lecture seule).

Sortie :
  data/forex_candles.csv  -> fichier unique pour ChatGPT
  data/status.json        -> rapport de contrôle (erreurs, fraîcheur, etc.)

Aucune clé API, aucun accès à un compte de trading, aucun passage d'ordre.

Version 6.2 : le fichier mensuel H1 du mois en cours n'étant pas publié par Dukascopy
  (HTTP 404 chaque jour), il n'est plus demandé : le mois en cours est reconstruit
  directement depuis les fichiers journaliers M1. Un fichier mensuel inaccessible
  (HTTP 503 répétés) pour le mois qui vient de se terminer est remplacé de la même façon.
  Un mois plus ancien inaccessible reste une erreur.

Version 6.0 (heures récentes manquantes) :
  - source de COMPLÉMENT : les heures H1 clôturées des dernières 72 h qui manquent
    (typiquement le début de la journée en cours, dont le fichier Dukascopy n'est pas
    encore publié) sont prises dans recent_h1/<PAIRE>.json, produit par
    fetch_recent_h1.mjs (bibliothèque dukascopy-node, Bid, bougies clôturées seulement) ;
  - les données du cache restent PRIORITAIRES : une heure déjà connue n'est jamais
    remplacée (sauf une heure reconstruite depuis M1 avec moins de 30 minutes réelles) ;
    un écart de plus de 10 pips entre les deux sources donne un avertissement ;
  - si le fichier de complément est absent ou inexploitable, le programme se comporte
    exactement comme la version 5.1 (mêmes contrôles de trous et de fraîcheur) ;
  - nouvelle dernière colonne du CSV : alt_h1 = nombre d'heures H1 de la bougie venant
    du complément (0 le plus souvent). Les volumes des deux sources ne sont pas
    comparables : ne pas s'appuyer sur le volume des bougies où alt_h1 > 0.

Version 5.1 : le numéro de version est inscrit au démarrage du journal
  (ligne "Programme fetch_forex.py - version ..."), dans l'en-tête de chaque
  exécution de data/download_log.txt, dans data/status.json ("program_version")
  et dans les annotations de l'exécution GitHub.

Version 5 (mois en cours indisponible en H1) :
  - le fichier mensuel H1 d'un mois en cours (ou tout juste terminé) peut être
    absent (HTTP 404) : les bougies H1 sont alors reconstruites depuis les
    fichiers JOURNALIERS M1 (data/cache/<paire>/days) ;
  - une heure n'est reconstruite que si elle est entièrement écoulée ; les
    minutes de remplissage (plates, volume nul) sont écartées ;
  - un jour de semaine dont le fichier M1 est absent, ou une dernière heure non
    publiée, restent détectés par les mêmes contrôles de trous et de fraîcheur
    (aucun critère assoupli) ;
  - les jours déjà clos sont mis en cache ; seuls les 2 derniers jours sont
    retéléchargés.

Version 4 (données réelles Dukascopy) :
  - les fichiers mensuels contiennent 24 enregistrements par jour calendaire,
    y compris marché fermé : les enregistrements "plats à volume nul"
    (open = high = low = close, volume 0) sont reconnus comme du remplissage et
    écartés ; ils ne comptent jamais comme des bougies de marché ;
  - les trous d'ouverture et de fermeture hebdomadaires sont conservés tels
    quels (non comblés, sans erreur) ; seul un trou EN COURS de semaine de
    marché est une erreur ;
  - un mois n'est mis en cache qu'une fois définitivement clos (2 jours après
    la fin du mois) ; seul le mois en cours est téléchargé chaque jour ;
  - budget de temps (TIME_BUDGET_MIN) : l'exécution s'arrête proprement,
    conserve le cache et peut être relancée pour reprendre ;
  - le journal est complété à chaque exécution (statistiques sur les
    enregistrements de week-end incluses).

Version 3 (erreurs HTTP 503) :
  - journal détaillé : chaque fichier (tentatives, code HTTP, taille, durée,
    nombre de bougies décodées) est écrit dans data/download_log.txt ;
  - nouvelles tentatives espacées de façon croissante (5 s, 10 s, 20 s, 40 s...)
    et respect de l'en-tête Retry-After ; pause entre deux requêtes ;
  - les mois déjà téléchargés et clos sont conservés dans data/cache : une
    exécution interrompue par un 503 reprend là où elle s'est arrêtée, et les
    exécutions suivantes ne téléchargent plus que les deux derniers mois.

Version 2 :
  - une bougie H4/D1 est refusée si une des bougies H1 qui la composent manque
    (fermeture du week-end prise en compte) ;
  - la dernière bougie H4 et la dernière D1 doivent être exactement celles que
    l'on attend à l'heure d'exécution (fraîcheur effective) ;
  - aucune bougie manquante n'est tolérée dans la séquence H4/D1 ;
  - l'ancien CSV est supprimé au début de chaque exécution : en cas d'échec
    total, il n'existe plus de fichier pouvant être pris pour des données à jour ;
  - chaque ligne du CSV porte l'heure de génération (colonne generated_utc).

Convention horaire des bougies (identique aux serveurs MT4 de la plupart des
brokers, dont ActivTrades) : heure de New York + 7 h, soit GMT+2 l'hiver et
GMT+3 l'été. La clôture D1 correspond donc à 17 h New York.
Les colonnes "date" et "time" sont en heure serveur ; la colonne
"utc_datetime" donne l'heure UTC exacte de l'ouverture de la bougie.
"""

import csv
import json
import lzma
import os
import random
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# --------------------------------------------------------------------------
# Paramètres
# --------------------------------------------------------------------------
ALL_PAIRS = [
    "EURUSD", "EURGBP", "EURJPY", "EURCHF", "EURCAD", "EURAUD", "EURNZD",
    "GBPUSD", "GBPJPY", "GBPCHF", "GBPCAD", "GBPAUD", "GBPNZD",
    "USDJPY", "USDCHF", "USDCAD",
    "AUDUSD", "AUDJPY", "AUDCHF", "AUDCAD", "AUDNZD",
    "NZDUSD", "NZDJPY", "NZDCHF", "NZDCAD",
    "CADJPY", "CADCHF",
    "CHFJPY",
]

PROGRAM_VERSION = "6.3 (cache des jours M1 des la fin du jour, sans requete du jour en cours, 2026-12-23)"
N_CANDLES = 200          # nombre de bougies clôturées à conserver
HISTORY_DAYS = 330       # profondeur de téléchargement (D1 : 200 jours ouvrés)
MAX_LAG_HOURS = 6        # retard maximal toléré sur la dernière bougie H1
MAX_JUMP_PCT = 5.0       # saut de prix anormal entre deux bougies (en %)
# Jours à liquidité réduite (mois, jour en heure serveur) : une bougie H1 manquante
# ces jours-là donne un avertissement et non une erreur. Modifiable.
REDUCED_LIQUIDITY_DAYS = {(12, 24), (12, 25), (12, 26), (12, 31), (1, 1), (1, 2)}
RECENT_DIR = os.environ.get("RECENT_DIR", "recent_h1")  # fichiers de complément
RECENT_HOURS = 72          # fenêtre dans laquelle le complément peut boucher des heures
ALT_TOL_PIPS = 10.0        # écart toléré entre les deux sources (au-delà : avertissement)
OUT_DIR = "data"
CACHE_DIR = os.path.join(OUT_DIR, "cache")
LOG_FILE = os.path.join(OUT_DIR, "download_log.txt")
MAX_ATTEMPTS = 5          # tentatives par fichier
REQUEST_TIMEOUT = 30      # secondes
MIN_INTERVAL = 0.4        # pause minimale entre deux requêtes (secondes)
MAX_FAILED_MONTHS = 3     # abandon d'une paire après N mois en échec
WORKERS = 2               # paires traitées en parallèle
FINAL_AFTER_DAYS = 2      # un mois est "définitif" 2 jours après sa fin
TIME_BUDGET_MIN = float(os.environ.get("TIME_BUDGET_MIN", "15"))  # durée max d'une exécution
LOG_MAX_BYTES = 200_000   # le journal est tronqué au-delà
MIN_MINUTES_PER_HOUR = 30  # sous ce seuil, une H1 reconstruite depuis M1 donne un avertissement
BASE_URL = "https://datafeed.dukascopy.com/datafeed"

NY = ZoneInfo("America/New_York")
UTC = timezone.utc
# Format d'un enregistrement : secondes, open, close, low, high, volume
RECORD = struct.Struct(">IIIIIf")


# --------------------------------------------------------------------------
# Outils
# --------------------------------------------------------------------------
def price_divisor(pair):
    return 1000 if pair.endswith("JPY") else 100000


def decimals(pair):
    return 3 if pair.endswith("JPY") else 5


def to_server(dt_utc):
    """UTC -> heure serveur 'type MT4' (New York + 7 h), sans fuseau."""
    return (dt_utc.astimezone(NY) + timedelta(hours=7)).replace(tzinfo=None)


def months_needed(now_utc):
    start = now_utc - timedelta(days=HISTORY_DAYS)
    y, m = start.year, start.month
    out = []
    while (y, m) <= (now_utc.year, now_utc.month):
        out.append((y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


class DeadlineExceeded(RuntimeError):
    """Budget de temps de l'exécution épuisé."""


_deadline = [None]   # instant limite (time.monotonic) ; None = pas de limite
_log_lines = []
_log_lock = threading.Lock()
_throttle_lock = threading.Lock()
_last_request = [0.0]


def log(msg):
    line = f"{datetime.now(UTC):%H:%M:%S} {msg}"
    with _log_lock:
        _log_lines.append(line)
    print(line, flush=True)


def throttle():
    """Espace les requêtes pour ne pas surcharger le serveur."""
    with _throttle_lock:
        wait = _last_request[0] + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_request[0] = time.monotonic()


def fetch_url(url, tag):
    """Télécharge une URL Dukascopy avec nouvelles tentatives. None si absente (404)."""
    last_err = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        wait = None
        if _deadline[0] is not None and time.monotonic() > _deadline[0]:
            raise DeadlineExceeded("temps imparti épuisé (relancer : la reprise se fait depuis le cache)")
        t0 = time.monotonic()
        try:
            throttle()
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
                "Accept": "*/*",
            })
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                raw = resp.read()
            log(f"{tag} tentative {attempt}/{MAX_ATTEMPTS} : HTTP 200, "
                f"{len(raw)} octets, {time.monotonic() - t0:.1f}s")
            return raw
        except urllib.error.HTTPError as e:
            dur = time.monotonic() - t0
            if e.code == 404:
                log(f"{tag} tentative {attempt}/{MAX_ATTEMPTS} : HTTP 404 (fichier absent), {dur:.1f}s")
                return None
            last_err = f"HTTP {e.code}"
            ra = e.headers.get("Retry-After") if e.headers else None
            if ra and str(ra).isdigit():
                wait = min(int(ra), 90)
            log(f"{tag} tentative {attempt}/{MAX_ATTEMPTS} : HTTP {e.code}, {dur:.1f}s"
                + (f", Retry-After={ra}" if ra else ""))
        except Exception as e:  # réseau, délai dépassé...
            last_err = f"{type(e).__name__}: {e}"
            log(f"{tag} tentative {attempt}/{MAX_ATTEMPTS} : {last_err}, "
                f"{time.monotonic() - t0:.1f}s")
        if attempt < MAX_ATTEMPTS:
            if wait is None:
                wait = min(60, 5 * 2 ** (attempt - 1)) + random.uniform(0, 2)
            time.sleep(wait)
    raise RuntimeError(f"téléchargement impossible ({last_err}) : {url}")


def fetch_month(pair, year, month):
    """Fichier mensuel de bougies H1. None si absent (404)."""
    # Attention : dans l'URL Dukascopy, les mois commencent à 00 (janvier = 00)
    url = f"{BASE_URL}/{pair}/{year}/{month - 1:02d}/BID_candles_hour_1.bi5"
    return fetch_url(url, f"{pair} {year}-{month:02d}")


def fetch_day(pair, date):
    """Fichier journalier de bougies M1. None si absent (404)."""
    # Mois à partir de 00, jours à partir de 01
    url = f"{BASE_URL}/{pair}/{date.year}/{date.month - 1:02d}/{date.day:02d}/BID_candles_min_1.bi5"
    return fetch_url(url, f"{pair} {date:%Y-%m-%d} M1")


def prev_month(now_utc):
    return (now_utc.year - 1, 12) if now_utc.month == 1 else (now_utc.year, now_utc.month - 1)


def day_cache_path(pair, date):
    return os.path.join(CACHE_DIR, pair, "days", f"{date:%Y-%m-%d}.bi5")


def load_day(pair, date, now_utc):
    """Retourne (minutes, origine) avec origine = 'cache' | 'reseau' | 'absent'.

    v6.3 : - le fichier du jour en cours n'est jamais demandé (il n'existe pas encore chez
             Dukascopy : HTTP 404 constaté à chaque exécution, après 15 à 25 s d'attente) ;
             ses heures closes viennent du complément temps réel.
           - un fichier journalier téléchargé une fois la journée terminée (+1 h de marge)
             est conservé tout de suite en cache : une relance ne le retélécharge plus,
             donc chaque relance fait avancer le travail au lieu de le refaire."""
    label = f"{pair} {date:%Y-%m-%d} M1"
    path = day_cache_path(pair, date)
    if os.path.exists(path) and os.path.getsize(path) > 0:
        try:
            with open(path, "rb") as f:
                return parse_records(pair, date, f.read(), label), "cache"
        except Exception as e:
            log(f"{label} : cache illisible ({e}), nouveau téléchargement")
            os.remove(path)
    if date + timedelta(days=1) > now_utc:
        return [], "absent"          # jour en cours : fichier non publié, pas de requête
    raw = fetch_day(pair, date)
    if raw is None:
        return [], "absent"
    minutes = parse_records(pair, date, raw, label)
    if raw and now_utc >= date + timedelta(days=1, hours=1):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(raw)
    return minutes, "reseau"


def minutes_to_h1(minutes, now_utc):
    """
    Construit des bougies H1 à partir de bougies M1. Les minutes de remplissage
    sont écartées ; une heure non entièrement écoulée n'est jamais produite.
    Retourne (bougies H1, nombre de minutes de remplissage écartées).
    """
    groups, filler = {}, 0
    for c in minutes:
        if c["volume"] == 0 and c["open"] == c["high"] == c["low"] == c["close"]:
            filler += 1
            continue
        hs = c["utc"].replace(minute=0, second=0, microsecond=0)
        groups.setdefault(hs, []).append(c)
    out = []
    for hs in sorted(groups):
        if hs + timedelta(hours=1) > now_utc:
            continue
        rows = sorted(groups[hs], key=lambda r: r["utc"])
        out.append({
            "utc": hs,
            "open": rows[0]["open"], "high": max(r["high"] for r in rows),
            "low": min(r["low"] for r in rows), "close": rows[-1]["close"],
            "volume": sum(r["volume"] for r in rows), "n_min": len(rows),
        })
    return out, filler


def load_days(pair, year, month, now_utc):
    """Reconstruit les H1 d'un mois depuis les fichiers journaliers M1."""
    tag = f"{pair} {year}-{month:02d}"
    nxt = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=UTC)
    d = datetime(year, month, 1, tzinfo=UTC)
    minutes, counts = [], {"cache": 0, "reseau": 0, "absent": 0}
    while d < nxt and d <= now_utc:
        if d.weekday() != 5:          # samedi UTC : marché toujours fermé
            recs, origin = load_day(pair, d, now_utc)
            minutes.extend(recs)
            counts[origin] += 1
            if origin == "absent" and d.weekday() < 5 and d + timedelta(days=1) <= now_utc:
                log(f"{pair} {d:%Y-%m-%d} : fichier M1 absent (HTTP 404)")
        d += timedelta(days=1)
    h1, filler = minutes_to_h1(minutes, now_utc)
    span = f", du {h1[0]['utc']:%m-%d %H:%M} au {h1[-1]['utc']:%m-%d %H:%M} UTC" if h1 else ""
    log(f"{tag} : reconstruit depuis M1 - {counts['reseau']} fichier(s) téléchargé(s), "
        f"{counts['cache']} en cache, {counts['absent']} absent(s) ; {len(h1)} bougies H1{span} ; "
        f"{filler} minutes de remplissage écartées")
    return h1


def prune_days(pair, now_utc):
    d = os.path.join(CACHE_DIR, pair, "days")
    if not os.path.isdir(d):
        return
    for name in os.listdir(d):
        try:
            y, m = int(name[:4]), int(name[5:7])
        except ValueError:
            continue
        if (y, m) < prev_month(now_utc) or os.path.exists(cache_path(pair, y, m)):
            os.remove(os.path.join(d, name))
            log(f"{pair} : cache jour {name} supprimé (mois couvert ou hors période)")
    if not os.listdir(d):
        os.rmdir(d)


def is_cacheable(year, month, now_utc):
    """
    Un mois n'est mis en cache qu'une fois définitivement clos : FINAL_AFTER_DAYS
    jours après sa fin. Le mois en cours (et celui qui vient de finir) sont
    donc retéléchargés ; les mois plus anciens ne le sont plus.
    """
    ny, nm = (year + 1, 1) if month == 12 else (year, month + 1)
    final_at = datetime(ny, nm, 1, tzinfo=UTC) + timedelta(days=FINAL_AFTER_DAYS)
    return now_utc >= final_at


def prune_cache(pair, now_utc):
    """Supprime les fichiers du cache devenus inutiles (hors période utile)."""
    d = os.path.join(CACHE_DIR, pair)
    if not os.path.isdir(d):
        return
    keep = {f"{y}-{m:02d}.bi5" for (y, m) in months_needed(now_utc)}
    for name in os.listdir(d):
        if os.path.isdir(os.path.join(d, name)):
            continue
        if name not in keep:
            os.remove(os.path.join(d, name))
            log(f"{pair} : cache {name} supprimé (hors période utile)")
    prune_days(pair, now_utc)


def cache_path(pair, year, month):
    return os.path.join(CACHE_DIR, pair, f"{year}-{month:02d}.bi5")


def load_month(pair, year, month, now_utc):
    """Retourne (bougies H1 du mois, origine). Utilise le cache si possible."""
    tag = f"{pair} {year}-{month:02d}"
    cacheable = is_cacheable(year, month, now_utc)
    path = cache_path(pair, year, month)
    if cacheable and os.path.exists(path) and os.path.getsize(path) > 0:
        try:
            with open(path, "rb") as f:
                candles = parse_month(pair, year, month, f.read())
            log(f"{tag} : cache, {len(candles)} bougies H1")
            return candles
        except Exception as e:
            log(f"{tag} : cache illisible ({e}), nouveau téléchargement")
            os.remove(path)
    # Mois en cours : Dukascopy ne publie pas encore son fichier mensuel H1 (HTTP 404 constaté
    # chaque jour). On passe directement aux fichiers journaliers M1 : inutile de perdre
    # plusieurs minutes en tentatives, et surtout un HTTP 503 ne doit pas faire échouer le mois.
    if (year, month) == (now_utc.year, now_utc.month):
        log(f"{tag} : mois en cours, fichier mensuel H1 non publié ; reconstruction directe depuis les fichiers journaliers M1")
        return load_days(pair, year, month, now_utc)
    try:
        raw = fetch_month(pair, year, month)
    except DeadlineExceeded:
        raise
    except Exception as e:
        if (year, month) >= prev_month(now_utc):
            # mois qui vient de se terminer : le fichier M1 donne les mêmes bougies
            log(f"{tag} : fichier mensuel H1 inaccessible ({e}) ; reconstruction depuis les fichiers journaliers M1")
            return load_days(pair, year, month, now_utc)
        raise
    if raw is None:
        if (year, month) >= prev_month(now_utc):
            log(f"{tag} : fichier mensuel H1 absent (HTTP 404) ; reconstruction depuis les fichiers journaliers M1")
            return load_days(pair, year, month, now_utc)
        return []
    candles = parse_month(pair, year, month, raw)
    span = f", du {candles[0]['utc']:%m-%d %H:%M} au {candles[-1]['utc']:%m-%d %H:%M} UTC" if candles else ""
    log(f"{tag} : {len(candles)} bougies H1 décodées{span}")
    if cacheable and raw:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(raw)
    return candles


def parse_records(pair, base, raw, label):
    """Décompresse et décode un fichier Dukascopy (mensuel H1 ou journalier M1)."""
    if not raw:
        return []
    data = lzma.LZMADecompressor(format=lzma.FORMAT_AUTO).decompress(raw)
    if len(data) % RECORD.size != 0:
        raise ValueError(f"fichier {label} corrompu (taille inattendue)")
    div = price_divisor(pair)
    out = []
    for off in range(0, len(data), RECORD.size):
        secs, o, c, l, h, v = RECORD.unpack_from(data, off)
        out.append({
            "utc": base + timedelta(seconds=secs),
            "open": o / div, "high": h / div, "low": l / div, "close": c / div,
            "volume": float(v),
        })
    return out


def parse_month(pair, year, month, raw):
    """Fichier mensuel -> liste de bougies H1."""
    return parse_records(pair, datetime(year, month, 1, tzinfo=UTC), raw, f"{year}-{month:02d}")


def bucket_start(server_dt, hours):
    if hours == 24:
        return server_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return server_dt.replace(hour=(server_dt.hour // hours) * hours, minute=0,
                             second=0, microsecond=0)


def is_filler(c):
    """Enregistrement de remplissage : prix identiques et volume nul."""
    return c["volume"] == 0 and c["open"] == c["high"] == c["low"] == c["close"]


def split_filler(h1):
    """
    Sépare les vraies bougies des enregistrements de remplissage et établit
    des statistiques sur leur nature, notamment le week-end (heure serveur).
    """
    real = []
    stats = {"records": len(h1), "filler": 0, "filler_on_weekend": 0,
             "real_on_weekend": 0, "records_on_weekend": 0,
             "weekly_first_real_hour": {}}
    first_of_week = {}
    for c in h1:
        s = to_server(c["utc"])
        weekend = s.weekday() >= 5
        stats["records_on_weekend"] += weekend
        if is_filler(c):
            stats["filler"] += 1
            stats["filler_on_weekend"] += weekend
            continue
        if weekend:
            stats["real_on_weekend"] += 1
        else:
            key = s.isocalendar()[:2]
            if key not in first_of_week or s < first_of_week[key]:
                first_of_week[key] = s
        real.append(c)
    for s in first_of_week.values():
        label = f"{s.strftime('%a')} {s.hour:02d}h"
        stats["weekly_first_real_hour"][label] = stats["weekly_first_real_hour"].get(label, 0) + 1
    return real, stats


def aggregate(h1, hours, now_server):
    """
    Regroupe les vraies bougies H1 en H4 (hours=4) ou D1 (hours=24).
    - Samedi et dimanche (heure serveur) : marché fermé, rien n'est retenu.
    - Pour chaque semaine, la plage attendue va de la première à la dernière
      bougie réelle de la semaine : les trous d'ouverture et de fermeture
      hebdomadaires sont conservés tels quels. Seule une heure absente à
      l'INTÉRIEUR de cette plage est signalée ("missing").
    - Pour la semaine en cours, la plage s'étend jusqu'à la dernière heure
      clôturée, afin de détecter un retard de publication.
    - Seules les bougies clôturées sont conservées.
    Retourne (liste des N dernières bougies, nombre de H1 réelles ignorées le week-end).
    """
    ignored = 0
    slots = {}
    for c in h1:
        s = to_server(c["utc"])
        if s.weekday() >= 5:
            ignored += 1
            continue
        slots[s.replace(minute=0, second=0, microsecond=0)] = c
    week_range = {}
    for s in slots:
        k = s.isocalendar()[:2]
        lo, hi = week_range.get(k, (s, s))
        week_range[k] = (min(lo, s), max(hi, s))
    if week_range and now_server.weekday() < 5:
        last_closed = now_server.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
        k = last_closed.isocalendar()[:2]
        if k == max(week_range):
            lo, hi = week_range[k]
            week_range[k] = (lo, max(hi, last_closed))

    buckets = {}
    for s, c in slots.items():
        buckets.setdefault(bucket_start(s, hours), {})[s] = c
    out = []
    for start in sorted(buckets):
        if start + timedelta(hours=hours) > now_server:
            continue  # bougie encore en cours : exclue
        have = buckets[start]
        rows = [have[k] for k in sorted(have)]
        lo, hi = week_range[start.isocalendar()[:2]]
        missing = [start + timedelta(hours=k) for k in range(hours)
                   if (start + timedelta(hours=k)) not in have
                   and lo <= start + timedelta(hours=k) <= hi]
        first = min(have)
        out.append({
            "server": start,
            "utc": have[first]["utc"] - (first - start),
            "open": rows[0]["open"],
            "high": max(r["high"] for r in rows),
            "low": min(r["low"] for r in rows),
            "close": rows[-1]["close"],
            "volume": sum(r["volume"] for r in rows),
            "n_h1": len(rows),
            "n_alt": sum(1 for r in rows if r.get("alt")),
            "missing": missing,
        })
    return out[-N_CANDLES:], ignored


def expected_last_bucket(hours, now_server):
    """Début de la dernière bougie H4/D1 qui doit être clôturée à cet instant."""
    t = bucket_start(now_server, hours) - timedelta(hours=hours)
    while t.weekday() >= 5:
        t -= timedelta(hours=hours)
    return t


def expected_next_bucket(prev_start, hours):
    """Début de la bougie qui doit suivre prev_start (saute le week-end)."""
    t = prev_start + timedelta(hours=hours)
    while t.weekday() >= 5:
        t = (t + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return t


def is_reduced_liquidity(dt):
    return (dt.month, dt.day) in REDUCED_LIQUIDITY_DAYS


# --------------------------------------------------------------------------
# Contrôles d'intégrité et de fraîcheur
# --------------------------------------------------------------------------
def expected_last_h1(now_utc):
    """Début de la dernière bougie H1 que l'on doit trouver."""
    ny = now_utc.astimezone(NY)
    wd, hr = ny.weekday(), ny.hour  # lundi=0 ... dimanche=6
    closed = (wd == 4 and hr >= 17) or wd == 5 or (wd == 6 and hr < 17)
    if not closed:
        return now_utc.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    # Marché fermé : dernière heure = vendredi 16:00 New York
    days_back = (wd - 4) % 7
    fri = (ny - timedelta(days=days_back)).replace(hour=16, minute=0, second=0, microsecond=0)
    return fri.astimezone(UTC)


def check_h1(h1, now_utc):
    errors = []
    if len(h1) < 500:
        errors.append(f"historique H1 insuffisant ({len(h1)} bougies)")
        return errors
    # Fraîcheur
    lag = (expected_last_h1(now_utc) - h1[-1]["utc"]).total_seconds() / 3600
    if lag > MAX_LAG_HOURS:
        errors.append(
            f"données trop anciennes : dernière bougie H1 = {h1[-1]['utc']:%Y-%m-%d %H:%M} UTC "
            f"(retard {lag:.0f} h)"
        )
    # Cohérence open/close précédent (détecte une inversion de colonnes)
    sample = h1[-1500:]
    gap_open = sum(abs(sample[i]["open"] - sample[i - 1]["close"]) for i in range(1, len(sample)))
    move = sum(abs(sample[i]["close"] - sample[i - 1]["close"]) for i in range(1, len(sample)))
    if move > 0 and gap_open / move > 0.3:
        errors.append("incohérence open/close : ordre des colonnes probablement erroné")
    return errors


def short(dts, n=4):
    txt = ", ".join(d.strftime("%m-%d %H:%M") for d in dts[:n])
    return txt + (f" (+{len(dts) - n})" if len(dts) > n else "")


def check_series(rows, tf, hours, now_server):
    """Retourne (erreurs, avertissements) pour une série H4 ou D1."""
    errors, warnings = [], []
    if len(rows) != N_CANDLES:
        errors.append(f"{tf}: {len(rows)} bougies au lieu de {N_CANDLES}")
    if not rows:
        return errors, warnings

    # 1) Fraîcheur effective : la dernière bougie doit être la bonne
    expected = expected_last_bucket(hours, now_server)
    if rows[-1]["server"] != expected:
        errors.append(
            f"{tf}: dernière bougie clôturée attendue = {expected:%Y-%m-%d %H:%M}, "
            f"trouvée = {rows[-1]['server']:%Y-%m-%d %H:%M} (heure serveur)"
        )

    # 2) Bougies construites avec des H1 manquantes
    bad, tolerated = [], []
    for r in rows:
        if r["missing"]:
            (tolerated if is_reduced_liquidity(r["server"]) else bad).append(r)
    if bad:
        ex = "; ".join(f"{r['server']:%m-%d %H:%M} ({r['n_h1']}/{hours} H1, manque {short(r['missing'], 2)})"
                       for r in bad[:3])
        errors.append(f"{tf}: {len(bad)} bougie(s) incomplète(s) - ex. {ex}")
    if tolerated:
        warnings.append(f"{tf}: {len(tolerated)} bougie(s) incomplète(s) un jour à liquidité réduite "
                        f"({short([r['server'] for r in tolerated])})")

    # 3) Séquence : aucune bougie entière manquante, aucun doublon
    holes, holes_ok = [], []
    for prev, cur in zip(rows, rows[1:]):
        exp = expected_next_bucket(prev["server"], hours)
        if cur["server"] != exp:
            (holes_ok if is_reduced_liquidity(exp) else holes).append((exp, cur["server"]))
    if holes:
        errors.append(f"{tf}: {len(holes)} bougie(s) manquante(s) dans la séquence - ex. "
                      f"attendue {holes[0][0]:%Y-%m-%d %H:%M}, trouvée {holes[0][1]:%Y-%m-%d %H:%M}")
    if holes_ok:
        warnings.append(f"{tf}: {len(holes_ok)} bougie(s) absente(s) un jour à liquidité réduite")

    # 4) Cohérence des prix
    prev = None
    for r in rows:
        vals = (r["open"], r["high"], r["low"], r["close"])
        if any(v != v or v <= 0 for v in vals):
            errors.append(f"{tf} {r['server']:%Y-%m-%d %H:%M}: prix invalide")
            prev = r
            continue
        if r["high"] < max(r["open"], r["close"], r["low"]) or \
           r["low"] > min(r["open"], r["close"], r["high"]):
            errors.append(f"{tf} {r['server']:%Y-%m-%d %H:%M}: incohérence OHLC")
        if prev is not None and prev["close"] > 0:
            jump = abs(r["open"] - prev["close"]) / prev["close"] * 100
            if jump > MAX_JUMP_PCT:
                warnings.append(f"{tf} {r['server']:%Y-%m-%d %H:%M}: écart exceptionnel de {jump:.1f} % "
                                f"avec la clôture précédente (mouvement réel possible, à vérifier)")
        prev = r
    return errors, warnings


# --------------------------------------------------------------------------
# Traitement d'une paire
# --------------------------------------------------------------------------
def pip_size(pair):
    return 0.01 if pair.endswith("JPY") else 0.0001


def load_recent(pair):
    """
    Lit recent_h1/<PAIRE>.json. Retourne (dict heure UTC -> bougie, nombre de lignes rejetées),
    ou (None, 0) si le fichier est absent ou illisible.
    """
    path = os.path.join(RECENT_DIR, f"{pair}.json")
    if not os.path.exists(path):
        return None, 0
    try:
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)
        assert isinstance(rows, list)
    except Exception as e:
        log(f"{pair} : complément illisible ({e}), ignoré")
        return None, 0
    out, rejected = {}, 0
    for r in rows:
        try:
            a = r if isinstance(r, dict) else dict(zip(("timestamp", "open", "high", "low", "close", "volume"), r))
            ts = int(a["timestamp"])
            ts = ts * 1000 if ts < 1e11 else ts
            utc = datetime.fromtimestamp(ts / 1000, UTC)
            o, h, l, c = (float(a[k]) for k in ("open", "high", "low", "close"))
            ok = (utc.minute == 0 and utc.second == 0 and min(o, h, l, c) > 0
                  and h >= max(o, c, l) and l <= min(o, c, h))
            if not ok:
                raise ValueError("bougie invalide")
            out[utc] = {"utc": utc, "open": o, "high": h, "low": l, "close": c,
                        "volume": float(a.get("volume") or 0), "alt": True}
        except Exception:
            rejected += 1
    return out, rejected


def merge_recent(pair, h1, now_utc):
    """
    Complète h1 avec les heures clôturées des RECENT_HOURS dernières heures qui MANQUENT.
    Les données déjà présentes restent prioritaires. Retourne (h1, infos, avertissements).
    """
    info = {"status": "absent", "added": 0, "replaced_thin": 0, "compared": 0,
            "conflicts": 0, "max_diff_pips": 0.0, "rejected": 0}
    warnings = []
    alt, rejected = load_recent(pair)
    if alt is None:
        path = os.path.join(RECENT_DIR, f"{pair}.json")
        msg = (f"complément H1 absent ({path} introuvable) : l'étape 'Récupérer les heures H1 récentes' "
               f"n'a pas tourné ou a échoué (voir _status.json) ; aucune heure ne sera ajoutée")
        log(f"{pair} : {msg}")
        st = os.path.join(RECENT_DIR, "_status.json")
        if os.path.exists(st):
            try:
                d = json.load(open(st, encoding="utf-8"))
                why = d.get("fatal") or (d.get("pairs", {}).get(pair) or {}).get("error")
                if why:
                    log(f"{pair} : cause enregistrée par fetch_recent_h1.mjs : {why}")
                    msg += f" - cause : {why}"
            except Exception:
                pass
        warnings.append(msg)
        return h1, info, warnings
    info["status"], info["rejected"] = "utilisé", rejected
    if rejected:
        warnings.append(f"complément : {rejected} bougie(s) invalide(s) ignorée(s)")
    pip = pip_size(pair)
    have = {c["utc"]: c for c in h1}
    start = now_utc - timedelta(hours=RECENT_HOURS)
    big = []
    for hour in sorted(alt):
        if hour < start or hour + timedelta(hours=1) > now_utc:
            continue                       # hors fenêtre, ou heure non clôturée
        a, cur = alt[hour], have.get(hour)
        if cur is None:
            have[hour] = a
            info["added"] += 1
        elif is_filler(cur):
            info["conflicts"] += 1         # le cache dit "marché fermé", le complément a une bougie
        elif "n_min" in cur and cur["n_min"] < MIN_MINUTES_PER_HOUR:
            have[hour] = a                 # heure reconstruite depuis M1 trop incomplète
            info["replaced_thin"] += 1
        else:
            d = max(abs(a[k] - cur[k]) for k in ("open", "high", "low", "close")) / pip
            info["compared"] += 1
            info["max_diff_pips"] = max(info["max_diff_pips"], round(d, 1))
            if d > ALT_TOL_PIPS:
                big.append((hour, d))
    if info["conflicts"]:
        warnings.append(f"complément : {info['conflicts']} heure(s) marquée(s) fermée(s) dans le cache "
                        f"mais présentes dans le complément (cache conservé)")
    if big:
        ex = ", ".join(f"{h:%m-%d %H:%M} ({d:.1f} pips)" for h, d in big[:4])
        warnings.append(f"complément : {len(big)} heure(s) avec plus de {ALT_TOL_PIPS:.0f} pips d'écart "
                        f"entre les deux sources - ex. {ex} UTC (cache conservé)")
    log(f"{pair} : complément H1 - {info['added']} heure(s) ajoutée(s), {info['replaced_thin']} heure(s) "
        f"M1 incomplète(s) remplacée(s), {info['compared']} heure(s) comparée(s) "
        f"(écart max {info['max_diff_pips']} pips), {info['conflicts']} conflit(s)")
    return [have[k] for k in sorted(have)], info, warnings


def process_pair(pair, now_utc):
    result = {"pair": pair, "errors": [], "warnings": [], "H4": [], "D1": [], "stats": {}}
    try:
        prune_cache(pair, now_utc)
        h1 = []
        failed = []
        for (y, m) in months_needed(now_utc):
            try:
                h1.extend(load_month(pair, y, m, now_utc))
            except DeadlineExceeded as e:
                failed.append(f"{y}-{m:02d}")
                log(f"{pair} {y}-{m:02d} : {e}")
                break
            except Exception as e:
                failed.append(f"{y}-{m:02d}")
                log(f"{pair} {y}-{m:02d} : ECHEC - {e}")
                if len(failed) >= MAX_FAILED_MONTHS:
                    break
        if failed:
            result["errors"].append(
                f"mois non téléchargés : {', '.join(failed)} (voir data/download_log.txt ; "
                f"relancer pour reprendre depuis le cache)")
            return result
        # suppression des doublons, tri chronologique
        uniq = {c["utc"]: c for c in h1}
        h1 = [uniq[k] for k in sorted(uniq)]
        h1 = [c for c in h1 if c["utc"] < now_utc]
        h1, alt_info, alt_warn = merge_recent(pair, h1, now_utc)
        result["warnings"] += alt_warn
        h1, stats = split_filler(h1)
        stats["alt"] = alt_info
        stats["h1_from_m1"] = sum(1 for c in h1 if "n_min" in c)
        thin = [c for c in h1 if c.get("n_min", MIN_MINUTES_PER_HOUR) < MIN_MINUTES_PER_HOUR]
        if stats["h1_from_m1"]:
            log(f"{pair} : {stats['h1_from_m1']} bougies H1 reconstruites depuis M1")
        if thin:
            ex = ", ".join(f"{c['utc']:%m-%d %H:%M} ({c['n_min']} min)" for c in thin[:4])
            result["warnings"].append(
                f"{len(thin)} bougie(s) H1 reconstruite(s) depuis M1 avec moins de "
                f"{MIN_MINUTES_PER_HOUR} minutes réelles - ex. {ex} (UTC)")
        result["stats"] = stats
        log(f"{pair} : {stats['records']} enregistrements, dont {stats['filler']} de remplissage "
            f"(plats, volume nul) ; week-end : {stats['records_on_weekend']} enregistrements, "
            f"{stats['filler_on_weekend']} de remplissage, {stats['real_on_weekend']} réels ; "
            f"1re bougie réelle de la semaine : {stats['weekly_first_real_hour']}")

        result["errors"] += check_h1(h1, now_utc)
        if result["errors"]:
            return result

        now_server = to_server(now_utc)
        for tf, hours in (("H4", 4), ("D1", 24)):
            rows, ignored = aggregate(h1, hours, now_server)
            result[tf] = rows
            if ignored and tf == "H4":
                result["warnings"].append(
                    f"{ignored} bougie(s) H1 réelle(s) ignorée(s) car situées sur la fermeture du week-end")
            errs, warns = check_series(rows, tf, hours, now_server)
            result["errors"] += errs
            result["warnings"] += warns
    except Exception as e:
        result["errors"].append(str(e))
    return result


# --------------------------------------------------------------------------
# Programme principal
# --------------------------------------------------------------------------
def main():
    now_utc = datetime.now(UTC)
    spec = os.environ.get("PAIRS", "ALL").strip().upper()
    if spec in ("", "ALL"):
        pairs = list(ALL_PAIRS)
    else:
        pairs = [p.strip() for p in spec.split(",") if p.strip()]
        unknown = [p for p in pairs if p not in ALL_PAIRS]
        if unknown:
            print(f"::error::Paires inconnues : {unknown}")
            sys.exit(2)

    # Supprime l'ancien CSV : en cas d'échec, aucune donnée périmée ne reste disponible.
    os.makedirs(OUT_DIR, exist_ok=True)
    old_csv = os.path.join(OUT_DIR, "forex_candles.csv")
    if os.path.exists(old_csv):
        os.remove(old_csv)
    generated = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    _deadline[0] = time.monotonic() + TIME_BUDGET_MIN * 60

    log(f"Programme fetch_forex.py - version {PROGRAM_VERSION}")
    print(f"::notice title=Version du programme::fetch_forex.py {PROGRAM_VERSION}")
    print(f"Début : {now_utc:%Y-%m-%d %H:%M} UTC - {len(pairs)} paire(s) : {', '.join(pairs)}")
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        results = list(ex.map(lambda p: process_pair(p, now_utc), pairs))

    ok = [r for r in results if not r["errors"]]
    ko = [r for r in results if r["errors"]]

    status = {
        "program_version": PROGRAM_VERSION,
        "generated_at_utc": now_utc.strftime("%Y-%m-%d %H:%M:%S"),
        "time_convention": "date/time = heure serveur (New York + 7h : GMT+2 hiver, GMT+3 ete); utc_datetime = ouverture en UTC",
        "candles_per_series": N_CANDLES,
        "pairs_requested": len(pairs),
        "pairs_ok": [r["pair"] for r in ok],
        "pairs_failed": {r["pair"]: r["errors"][:10] for r in ko},
        "warnings": {r["pair"]: r["warnings"] for r in results if r["warnings"]},
        "record_stats": {r["pair"]: r["stats"] for r in results if r["stats"]},
        "last_closed_candle": {},
        "status": "OK" if not ko else ("PARTIAL" if ok else "FAILED"),
    }

    if ok:
        tmp = os.path.join(OUT_DIR, "forex_candles.csv.tmp")
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["pair", "timeframe", "date", "time", "open", "high",
                        "low", "close", "volume", "utc_datetime", "generated_utc", "alt_h1"])
            for r in sorted(ok, key=lambda x: x["pair"]):
                d = decimals(r["pair"])
                for tf in ("H4", "D1"):
                    for c in r[tf]:
                        w.writerow([
                            r["pair"], tf,
                            c["server"].strftime("%Y-%m-%d"),
                            c["server"].strftime("%H:%M"),
                            f"{c['open']:.{d}f}", f"{c['high']:.{d}f}",
                            f"{c['low']:.{d}f}", f"{c['close']:.{d}f}",
                            f"{c['volume']:.0f}",
                            c["utc"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                            generated,
                            c.get("n_alt", 0),
                        ])
                    status["last_closed_candle"][f"{r['pair']}_{tf}"] = \
                        c["server"].strftime("%Y-%m-%d %H:%M")
        os.replace(tmp, os.path.join(OUT_DIR, "forex_candles.csv"))

    with open(os.path.join(OUT_DIR, "status.json"), "w", encoding="utf-8") as f:
        json.dump(status, f, indent=2, ensure_ascii=False)

    previous = ""
    if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) < LOG_MAX_BYTES:
        with open(LOG_FILE, encoding="utf-8") as f:
            previous = f.read()
    with open(LOG_FILE, "w", encoding="utf-8") as f:
        f.write(previous + f"\n===== Exécution du {generated} (version {PROGRAM_VERSION}) =====\n" + "\n".join(_log_lines) + "\n")
    for r in ko:
        for e in r["errors"][:5]:
            print(f"::error::{r['pair']} : {e}")
    for r in results:
        for w in r["warnings"]:
            print(f"::warning::{r['pair']} : {w}")
    if not ok:
        print("::error::Aucune donnée valide : l'ancien CSV a été supprimé pour éviter toute confusion.")
    print(f"Terminé : {len(ok)} paire(s) OK, {len(ko)} en erreur.")
    sys.exit(0 if not ko else 1)


if __name__ == "__main__":
    main()
