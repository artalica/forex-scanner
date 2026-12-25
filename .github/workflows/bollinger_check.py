#!/usr/bin/env python3
"""
Test indépendant : bougies H4 alignées sur l'heure UTC (comme MT4 chez LMAX) + bandes de Bollinger.

Version 1.0 (2026-12-24)

Ce programme NE MODIFIE PAS les données de production (data/forex_candles.csv, status.json) :
il lit le cache déjà présent dans data/cache, reconstruit les bougies H4 aux heures
00h, 04h, 08h, 12h, 16h, 20h UTC (heure serveur de LMAX), calcule les bandes de Bollinger
réglées comme sur MT4 (période 18, décalage 0, déviation 2, appliquées à la clôture) et
écrit le résultat dans le dossier test_bollinger/ pour comparaison avec le graphique MT4.

Particularités reproduites volontairement (comme MT4) :
  - la bougie H4 de 20h du vendredi ne contient que les heures 20h et 21h UTC (fermeture à 22h) ;
  - la bougie H4 de 20h du dimanche ne contient que les heures 22h et 23h UTC (ouverture à 22h) ;
  - aucune bougie le samedi.

Formule MT4 (indicateur Bollinger Bands fourni avec la plateforme) :
  médiane = moyenne simple des 18 dernières clôtures ;
  écart-type = racine( somme((clôture - médiane)^2) / 18 )  (division par N, pas N-1) ;
  haute = médiane + 2 x écart-type ; basse = médiane - 2 x écart-type.

Variables d'environnement :
  PAIRS  paires à traiter (défaut EURUSD, ou liste séparée par des virgules)
  FROM   première date affichée dans le fichier (AAAA-MM-JJ, défaut : 30 jours avant)
  TO     dernière date affichée, incluse (AAAA-MM-JJ, défaut : aujourd'hui)
"""
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import fetch_forex as ff

VERSION = "1.0 (2026-12-24)"
UTC = timezone.utc
PERIOD = 18
DEVIATION = 2.0
OUT = os.environ.get("BB_OUT_DIR", "test_bollinger")
WARMUP_BARS = 60          # bougies H4 supplémentaires avant FROM, pour que les bandes soient stables


def h4_utc(h1, now_utc):
    """Regroupe des bougies H1 (UTC) en bougies H4 alignées sur 00h/04h/.../20h UTC.
    Une bougie n'est produite que si sa période de 4 h est entièrement écoulée."""
    groups = {}
    for c in h1:
        t = c["utc"]
        start = t.replace(hour=(t.hour // 4) * 4, minute=0, second=0, microsecond=0)
        groups.setdefault(start, []).append(c)
    out = []
    for start in sorted(groups):
        if start + timedelta(hours=4) > now_utc:
            continue
        rows = sorted(groups[start], key=lambda r: r["utc"])
        out.append({
            "utc": start,
            "open": rows[0]["open"],
            "high": max(r["high"] for r in rows),
            "low": min(r["low"] for r in rows),
            "close": rows[-1]["close"],
            "n_h1": len(rows),
        })
    return out


def bollinger(closes, period=PERIOD, dev=DEVIATION):
    """Bandes de Bollinger façon MT4. Retourne trois listes (médiane, haute, basse) ; None au début."""
    mid, up, lo = [], [], []
    for i in range(len(closes)):
        if i + 1 < period:
            mid.append(None); up.append(None); lo.append(None)
            continue
        w = closes[i + 1 - period:i + 1]
        m = sum(w) / period
        sd = math.sqrt(sum((x - m) ** 2 for x in w) / period)
        mid.append(m); up.append(m + dev * sd); lo.append(m - dev * sd)
    return mid, up, lo


def load_h1(pair, now_utc, first_needed):
    """Charge les bougies H1 depuis le cache (téléchargement si absent), comme fetch_forex.py."""
    ff._deadline[0] = time.monotonic() + 10 * 60
    h1 = []
    for (y, m) in ff.months_needed(now_utc):
        if (y, m) < (first_needed.year, first_needed.month):
            continue
        h1.extend(ff.load_month(pair, y, m, now_utc))
    uniq = {c["utc"]: c for c in h1}
    h1 = [uniq[k] for k in sorted(uniq)]
    h1 = [c for c in h1 if c["utc"] < now_utc]
    h1, _, _ = ff.merge_recent(pair, h1, now_utc)
    h1, _ = ff.split_filler(h1)          # retire les heures de remplissage (week-end)
    return h1


def main():
    now_utc = datetime.now(UTC)
    pairs = [p.strip().upper() for p in os.environ.get("PAIRS", "EURUSD").split(",") if p.strip()]
    unknown = [p for p in pairs if p not in ff.ALL_PAIRS]
    if unknown:
        print(f"::error::Paires inconnues : {unknown}")
        sys.exit(2)

    def parse(name, default):
        v = os.environ.get(name, "").strip()
        return datetime.strptime(v, "%Y-%m-%d").replace(tzinfo=UTC) if v else default

    d_from = parse("FROM", (now_utc - timedelta(days=30)).replace(hour=0, minute=0, second=0, microsecond=0))
    d_to = parse("TO", now_utc.replace(hour=0, minute=0, second=0, microsecond=0)) + timedelta(days=1)

    os.makedirs(OUT, exist_ok=True)
    ff.log(f"bollinger_check.py version {VERSION} ; paires : {', '.join(pairs)} ; "
           f"du {d_from:%Y-%m-%d} au {d_to - timedelta(days=1):%Y-%m-%d} inclus")
    failures = 0
    for pair in pairs:
        try:
            h1 = load_h1(pair, now_utc, d_from - timedelta(days=30))
            bars = h4_utc(h1, now_utc)
            mid, up, lo = bollinger([b["close"] for b in bars])
            dec = ff.decimals(pair) + 1
            path = os.path.join(OUT, f"{pair}_H4_UTC_bollinger18.csv")
            n = 0
            with open(path, "w", encoding="utf-8") as f:
                f.write("pair,time_utc,weekday,open,high,low,close,n_h1,partial,mid,upper,lower,width_pct\n")
                for b, m, u, l in zip(bars, mid, up, lo):
                    if not (d_from <= b["utc"] < d_to) or m is None:
                        continue
                    width = (u - l) / m * 100
                    f.write(f"{pair},{b['utc']:%Y-%m-%d %H:%M},{b['utc']:%a},"
                            f"{b['open']:.{dec}f},{b['high']:.{dec}f},{b['low']:.{dec}f},{b['close']:.{dec}f},"
                            f"{b['n_h1']},{'oui' if b['n_h1'] < 4 else ''},"
                            f"{m:.{dec}f},{u:.{dec}f},{l:.{dec}f},{width:.4f}\n")
                    n += 1
            ff.log(f"{pair} : {n} bougies H4 UTC écrites dans {path} "
                   f"(dont {sum(1 for b in bars if b['n_h1'] < 4 and d_from <= b['utc'] < d_to)} partielles)")
        except Exception as e:
            failures += 1
            ff.log(f"{pair} : ECHEC - {e}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
