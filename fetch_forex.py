
#!/usr/bin/env python3
"""
Téléchargement des bougies H4 et D1 (200 dernières bougies clôturées) pour
les 28 paires majeures, depuis les fichiers publics Dukascopy (lecture seule).

Sortie :
  data/forex_candles.csv  -> fichier unique pour ChatGPT
  data/status.json        -> rapport de contrôle (erreurs, fraîcheur, etc.)

Aucune clé API, aucun accès à un compte de trading, aucun passage d'ordre.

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
import struct
import sys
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

N_CANDLES = 200          # nombre de bougies clôturées à conserver
HISTORY_DAYS = 330       # profondeur de téléchargement (D1 : 200 jours ouvrés)
MAX_LAG_HOURS = 6        # retard maximal toléré sur la dernière bougie H1
MAX_JUMP_PCT = 5.0       # saut de prix anormal entre deux bougies (en %)
# Jours à liquidité réduite (mois, jour en heure serveur) : une bougie H1 manquante
# ces jours-là donne un avertissement et non une erreur. Modifiable.
REDUCED_LIQUIDITY_DAYS = {(12, 24), (12, 25), (12, 26), (12, 31), (1, 1), (1, 2)}
OUT_DIR = "data"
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


def fetch_month(pair, year, month):
    """Télécharge le fichier mensuel de bougies H1. None si absent (404)."""
    # Attention : dans l'URL Dukascopy, les mois commencent à 00 (janvier = 00)
    url = f"{BASE_URL}/{pair}/{year}/{month - 1:02d}/BID_candles_hour_1.bi5"
    last_err = None
    for attempt in range(1, 5):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0 (forex-scanner)"}
            )
            with urllib.request.urlopen(req, timeout=40) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            last_err = f"HTTP {e.code}"
        except Exception as e:  # réseau, délai dépassé...
            last_err = str(e)
        time.sleep(2 * attempt)
    raise RuntimeError(f"téléchargement impossible ({last_err}) : {url}")


def parse_month(pair, year, month, raw):
    """Décompresse et décode un fichier mensuel -> liste de bougies H1."""
    if not raw:
        return []
    data = lzma.LZMADecompressor(format=lzma.FORMAT_AUTO).decompress(raw)
    if len(data) % RECORD.size != 0:
        raise ValueError(f"fichier {year}-{month:02d} corrompu (taille inattendue)")
    base = datetime(year, month, 1, tzinfo=UTC)
    div = price_divisor(pair)
    candles = []
    for off in range(0, len(data), RECORD.size):
        secs, o, c, l, h, v = RECORD.unpack_from(data, off)
        candles.append({
            "utc": base + timedelta(seconds=secs),
            "open": o / div, "high": h / div, "low": l / div, "close": c / div,
            "volume": float(v),
        })
    return candles


def bucket_start(server_dt, hours):
    if hours == 24:
        return server_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return server_dt.replace(hour=(server_dt.hour // hours) * hours, minute=0,
                             second=0, microsecond=0)


def aggregate(h1, hours, now_server):
    """
    Regroupe les H1 en H4 (hours=4) ou D1 (hours=24).
    - Le marché est fermé du samedi 00:00 au lundi 00:00 (heure serveur) :
      aucune bougie n'est attendue ni acceptée sur ces créneaux.
    - Chaque bougie indique les heures H1 manquantes ("missing").
    - Seules les bougies clôturées sont conservées.
    Retourne (liste des N dernières bougies, nombre de H1 ignorées le week-end).
    """
    buckets = {}
    ignored = 0
    for c in h1:
        s = to_server(c["utc"])
        if s.weekday() >= 5:          # samedi / dimanche (heure serveur)
            ignored += 1
            continue
        start = bucket_start(s, hours)
        if start not in buckets:
            buckets[start] = {"utc": c["utc"] - (s - start), "rows": {}}
        slot = s.replace(minute=0, second=0, microsecond=0)
        buckets[start]["rows"][slot] = c
    out = []
    for start in sorted(buckets):
        if start + timedelta(hours=hours) > now_server:
            continue  # bougie encore en cours : exclue
        slots = buckets[start]["rows"]
        rows = [slots[k] for k in sorted(slots)]
        missing = [start + timedelta(hours=k) for k in range(hours)
                   if (start + timedelta(hours=k)) not in slots]
        out.append({
            "server": start,
            "utc": buckets[start]["utc"],
            "open": rows[0]["open"],
            "high": max(r["high"] for r in rows),
            "low": min(r["low"] for r in rows),
            "close": rows[-1]["close"],
            "volume": sum(r["volume"] for r in rows),
            "n_h1": len(rows),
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
def process_pair(pair, now_utc):
    result = {"pair": pair, "errors": [], "warnings": [], "H4": [], "D1": []}
    try:
        h1 = []
        for (y, m) in months_needed(now_utc):
            raw = fetch_month(pair, y, m)
            if raw is None:
                continue
            h1.extend(parse_month(pair, y, m, raw))
        # suppression des doublons, tri chronologique
        uniq = {c["utc"]: c for c in h1}
        h1 = [uniq[k] for k in sorted(uniq)]
        h1 = [c for c in h1 if c["utc"] < now_utc]

        result["errors"] += check_h1(h1, now_utc)
        if result["errors"]:
            return result

        now_server = to_server(now_utc)
        for tf, hours in (("H4", 4), ("D1", 24)):
            rows, ignored = aggregate(h1, hours, now_server)
            result[tf] = rows
            if ignored and tf == "H4":
                result["warnings"].append(
                    f"{ignored} bougie(s) H1 ignorée(s) car situées sur la fermeture du week-end")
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

    print(f"Début : {now_utc:%Y-%m-%d %H:%M} UTC - {len(pairs)} paire(s) : {', '.join(pairs)}")
    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(lambda p: process_pair(p, now_utc), pairs))

    ok = [r for r in results if not r["errors"]]
    ko = [r for r in results if r["errors"]]

    status = {
        "generated_at_utc": now_utc.strftime("%Y-%m-%d %H:%M:%S"),
        "time_convention": "date/time = heure serveur (New York + 7h : GMT+2 hiver, GMT+3 ete); utc_datetime = ouverture en UTC",
        "candles_per_series": N_CANDLES,
        "pairs_requested": len(pairs),
        "pairs_ok": [r["pair"] for r in ok],
        "pairs_failed": {r["pair"]: r["errors"][:10] for r in ko},
        "warnings": {r["pair"]: r["warnings"] for r in results if r["warnings"]},
        "last_closed_candle": {},
        "status": "OK" if not ko else ("PARTIAL" if ok else "FAILED"),
    }

    if ok:
        tmp = os.path.join(OUT_DIR, "forex_candles.csv.tmp")
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["pair", "timeframe", "date", "time", "open", "high",
                        "low", "close", "volume", "utc_datetime", "generated_utc"])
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
                        ])
                    status["last_closed_candle"][f"{r['pair']}_{tf}"] = \
                        c["server"].strftime("%Y-%m-%d %H:%M")
        os.replace(tmp, os.path.join(OUT_DIR, "forex_candles.csv"))

    with open(os.path.join(OUT_DIR, "status.json"), "w", encoding="utf-8") as f:
        json.dump(status, f, indent=2, ensure_ascii=False)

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
