#!/usr/bin/env python3
"""
Test indépendant : bougies H4 alignées sur l'heure UTC (comme MT4 chez LMAX) + bandes de Bollinger.

Version 1.4.1 (2026-12-26) : mois anciens téléchargés à la demande (exemples de 2025), marge de départ D1 réduite à 35 jours ;
version 1.3 (2026-12-26) : bougies H1 (diagnostic), D1, et heure serveur LMAX = heure de New York + 5 h (SERVER_OFFSET_HOURS=us)
(version 1.0 : H4 seulement)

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
  TF     unité de temps : H4 (défaut), D1 ou H1 (H1 sert au diagnostic des heures d'été)
  SERVER_OFFSET_HOURS  heure serveur par rapport à l'UTC : un nombre entier d'heures (défaut 0), ou « us » :
                       l'horloge du serveur LMAX suit l'heure d'été des États-Unis (heure de New York + 5 h :
                       UTC en hiver, UTC+1 du 2e dimanche de mars au 1er dimanche de novembre).
                       Constaté sur MT4 : la bougie du dimanche soir ouvre à 22:05 heure serveur toute l'année.
  SUNDAY_MERGE         « 1 » pour produire aussi la variante D1 « dimanche fusionné » (abandonnée, défaut : non)
En D1 (bougies de 00h00 à 24h00 heure serveur), le dimanche soir (22h-24h UTC) peut former soit une
petite bougie « dimanche » (comme en H4), soit être rattaché à la bougie du lundi. On ne sait pas encore
lequel des deux MT4 utilise chez LMAX : le programme écrit donc les DEUX fichiers, et ce sont les chiffres
de MT4 qui diront lequel est le bon.
"""
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import fetch_forex as ff

VERSION = "1.4.1 (2026-12-26)"
UTC = timezone.utc
PERIOD = 18
DEVIATION = 2.0
OUT = os.environ.get("BB_OUT_DIR", "test_bollinger")
WARMUP_BARS = 60          # bougies H4 supplémentaires avant FROM, pour que les bandes soient stables


def _nth_sunday(year, month, n):
    d = datetime(year, month, 1, tzinfo=UTC)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def us_dst_active(t):
    """Vrai si l'heure d'été des États-Unis est en vigueur à l'instant t (UTC).
    Début : 2e dimanche de mars à 07:00 UTC ; fin : 1er dimanche de novembre à 06:00 UTC."""
    start = _nth_sunday(t.year, 3, 2).replace(hour=7)
    end = _nth_sunday(t.year, 11, 1).replace(hour=6)
    return start <= t < end


def to_server_time(h1, offset):
    """Convertit les heures UTC des bougies H1 en heure serveur LMAX.
    offset : nombre entier d'heures, ou None pour la règle « heure de New York + 5 h »."""
    if offset is None:
        return [dict(c, utc=c["utc"] + timedelta(hours=1 if us_dst_active(c["utc"]) else 0)) for c in h1]
    if offset:
        return [dict(c, utc=c["utc"] + timedelta(hours=offset)) for c in h1]
    return h1


def build_bars(h1, now_srv, tf="H4", sunday_merge=False):
    """Regroupe des bougies H1 (heure serveur) en bougies H4 (00h/04h/.../20h) ou D1 (00h).
    Une bougie n'est produite que si sa période est entièrement écoulée.
    sunday_merge (D1 seulement) : les heures du dimanche soir sont rattachées à la bougie du lundi."""
    span = {"H1": timedelta(hours=1), "H4": timedelta(hours=4)}.get(tf, timedelta(days=1))
    groups = {}
    for c in h1:
        t = c["utc"]
        if tf == "H1":
            start = t.replace(minute=0, second=0, microsecond=0)
        elif tf == "H4":
            start = t.replace(hour=(t.hour // 4) * 4, minute=0, second=0, microsecond=0)
        else:
            start = t.replace(hour=0, minute=0, second=0, microsecond=0)
            if sunday_merge and start.weekday() == 6:
                start += timedelta(days=1)
        groups.setdefault(start, []).append(c)
    out = []
    for start in sorted(groups):
        if start + span > now_srv:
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


def h4_utc(h1, now_utc):
    """Compatibilité avec la version 1.0 : bougies H4 alignées sur l'UTC."""
    return build_bars(h1, now_utc, "H4")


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
    # Tous les mois depuis first_needed jusqu'au mois en cours (même au-delà des 330 jours de la
    # production : les mois anciens sont téléchargés à la demande, pour ce test seulement).
    y, m = first_needed.year, first_needed.month
    while (y, m) <= (now_utc.year, now_utc.month):
        h1.extend(ff.load_month(pair, y, m, now_utc))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    uniq = {c["utc"]: c for c in h1}
    h1 = [uniq[k] for k in sorted(uniq)]
    h1 = [c for c in h1 if c["utc"] < now_utc]
    h1, _, _ = ff.merge_recent(pair, h1, now_utc)
    h1, _ = ff.split_filler(h1)          # retire les heures de remplissage (week-end)
    return h1


def write_csv(path, pair, bars, mid, up, lo, d_from, d_to, tf, full_h1, dec):
    """Écrit un fichier de résultats ; retourne (nombre de lignes, nombre de bougies partielles)."""
    n = partial = 0
    with open(path, "w", encoding="utf-8") as f:
        f.write("pair,time_server,weekday,open,high,low,close,n_h1,partial,mid,upper,lower,width_pct\n")
        for b, m, u, l in zip(bars, mid, up, lo):
            if not (d_from <= b["utc"] < d_to) or m is None:
                continue
            width = (u - l) / m * 100
            is_partial = b["n_h1"] < full_h1
            partial += 1 if is_partial else 0
            f.write(f"{pair},{b['utc']:%Y-%m-%d %H:%M},{b['utc']:%a},"
                    f"{b['open']:.{dec}f},{b['high']:.{dec}f},{b['low']:.{dec}f},{b['close']:.{dec}f},"
                    f"{b['n_h1']},{'oui' if is_partial else ''},"
                    f"{m:.{dec}f},{u:.{dec}f},{l:.{dec}f},{width:.4f}\n")
            n += 1
    return n, partial


def main():
    now_utc = datetime.now(UTC)
    pairs = [p.strip().upper() for p in os.environ.get("PAIRS", "EURUSD").split(",") if p.strip()]
    unknown = [p for p in pairs if p not in ff.ALL_PAIRS]
    if unknown:
        print(f"::error::Paires inconnues : {unknown}")
        sys.exit(2)
    tf = os.environ.get("TF", "H4").strip().upper() or "H4"
    if tf not in ("H1", "H4", "D1"):
        print(f"::error::TF inconnu : {tf} (H1, H4 ou D1)")
        sys.exit(2)
    raw_off = os.environ.get("SERVER_OFFSET_HOURS", "0").strip().lower() or "0"
    if raw_off in ("us", "auto"):
        offset = None
        off_label = "NY+5h (heure d'été US)"
    else:
        try:
            offset = int(raw_off)
        except ValueError:
            print("::error::SERVER_OFFSET_HOURS doit être un nombre entier ou « us »")
            sys.exit(2)
        off_label = f"UTC{offset:+d}"
    merge_too = os.environ.get("SUNDAY_MERGE", "").strip() == "1"

    def parse(name, default):
        v = os.environ.get(name, "").strip()
        return datetime.strptime(v, "%Y-%m-%d").replace(tzinfo=UTC) if v else default

    d_from = parse("FROM", (now_utc - timedelta(days=30)).replace(hour=0, minute=0, second=0, microsecond=0))
    d_to = parse("TO", now_utc.replace(hour=0, minute=0, second=0, microsecond=0)) + timedelta(days=1)

    os.makedirs(OUT, exist_ok=True)
    ff.log(f"bollinger_check.py version {VERSION} ; paires : {', '.join(pairs)} ; unité : {tf} ; "
           f"heure serveur : {off_label} ; du {d_from:%Y-%m-%d} au {d_to - timedelta(days=1):%Y-%m-%d} inclus")
    failures = 0
    for pair in pairs:
        try:
            warm = {"H1": timedelta(days=10), "H4": timedelta(days=30)}.get(tf, timedelta(days=35))
            h1 = load_h1(pair, now_utc, d_from - warm)
            h1 = to_server_time(h1, offset)
            now_srv = now_utc + timedelta(hours=(1 if us_dst_active(now_utc) else 0) if offset is None else offset)
            dec = ff.decimals(pair) + 1
            if tf == "H1":
                variants = [("H1_UTC_bollinger18", False, 1)]
            elif tf == "H4":
                variants = [("H4_UTC_bollinger18", False, 4)]
            else:
                variants = [("D1_UTC_bollinger18", False, 20)]
                if merge_too:
                    variants.append(("D1_UTC_dimanche_fusionne_bollinger18", True, 20))
            for name, merge, full_h1 in variants:
                if offset is None:
                    name = name.replace("UTC", "serveurUS")
                elif offset:
                    name = name.replace("UTC", f"UTC{offset:+d}")
                if tf == "H1":
                    name += f"_{d_from:%Y%m%d}_{(d_to - timedelta(days=1)):%Y%m%d}"
                bars = build_bars(h1, now_srv, tf, merge)
                mid, up, lo = bollinger([b["close"] for b in bars])
                path = os.path.join(OUT, f"{pair}_{name}.csv")
                n, partial = write_csv(path, pair, bars, mid, up, lo, d_from, d_to, tf, full_h1, dec)
                ff.log(f"{pair} : {n} bougies {tf} écrites dans {path} (dont {partial} partielles)")
        except Exception as e:
            failures += 1
            ff.log(f"{pair} : ECHEC - {e}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
