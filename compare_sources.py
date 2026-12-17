
#!/usr/bin/env python3
"""
Compare, heure par heure, deux sources de bougies H1 EURUSD (prix Bid) :
  A = fichiers mensuels du cache du programme principal : data/cache/<PAIRE>/AAAA-MM.bi5
  B = bibliothèque dukascopy-node (serveur jetta), enregistrés par test_realtime.mjs
      dans test_realtime/month_<paire>_AAAA-MM.json
Lecture seule. Résultat : test_realtime/source_comparison.json et .md
Code de sortie 0 = sources concordantes, 1 = écarts, 2 = rien à comparer.
"""
import json, lzma, os, struct, sys
from datetime import datetime, timedelta, timezone

UTC = timezone.utc
RECORD = struct.Struct(">IIIIIf")
OUT = "test_realtime"
CACHE = os.path.join("data", "cache")
pairs = [p.strip().upper() for p in os.environ.get("INSTRUMENTS", "eurusd").split(",") if p.strip()]


def decode(pair, year, month, raw):
    div = 1000 if pair.endswith("JPY") else 100000
    data = lzma.LZMADecompressor(format=lzma.FORMAT_AUTO).decompress(raw)
    assert len(data) % RECORD.size == 0, "taille inattendue"
    base = datetime(year, month, 1, tzinfo=UTC)
    out = {}
    for off in range(0, len(data), RECORD.size):
        secs, o, c, l, h, v = RECORD.unpack_from(data, off)
        if v == 0 and o == h == l == c:
            continue                      # remplissage
        out[int((base + timedelta(seconds=secs)).timestamp() * 1000)] = (o / div, h / div, l / div, c / div)
    return out


def load_b(path):
    rows = json.load(open(path, encoding="utf-8"))
    out = {}
    for r in rows:
        a = r if isinstance(r, dict) else dict(zip(("timestamp", "open", "high", "low", "close"), r))
        ts = int(a["timestamp"]); ts = ts * 1000 if ts < 1e11 else ts
        out[ts] = (float(a["open"]), float(a["high"]), float(a["low"]), float(a["close"]))
    return out


report, lines, total_cmp, total_bad = [], [], 0, 0
for pair in pairs:
    dec = 3 if pair.endswith("JPY") else 5
    pip = 10 ** -(dec - 1)
    tol = 1.5 * 10 ** -dec
    d = os.path.join(CACHE, pair)
    months = sorted(f[:7] for f in os.listdir(d) if f.endswith(".bi5") and f[:4].isdigit()) if os.path.isdir(d) else []
    for ym in months:
        y, m = int(ym[:4]), int(ym[5:7])
        pb = os.path.join(OUT, f"month_{pair.lower()}_{ym}.json")
        if not os.path.exists(pb):
            continue
        a = decode(pair, y, m, open(os.path.join(d, ym + ".bi5"), "rb").read())
        b = load_b(pb)
        common = sorted(set(a) & set(b))
        only_a = sorted(set(a) - set(b)); only_b = sorted(set(b) - set(a))
        bad = []
        for ts in common:
            diffs = {k: abs(x - z) for k, x, z in zip("OHLC", a[ts], b[ts])}
            if max(diffs.values()) > tol:
                bad.append((ts, diffs))
        total_cmp += len(common); total_bad += len(bad) + len(only_a) + len(only_b)
        worst = max((max(df.values()) for _, df in bad), default=0.0)
        iso = lambda t: datetime.fromtimestamp(t / 1000, UTC).strftime("%m-%d %H:%M")
        item = {"pair": pair, "month": ym, "hours_a": len(a), "hours_b": len(b), "compared": len(common),
                "identical": len(common) - len(bad), "only_cache": [iso(t) for t in only_a[:10]], "n_only_cache": len(only_a),
                "only_new": [iso(t) for t in only_b[:10]], "n_only_new": len(only_b),
                "max_diff_pips": round(worst / pip, 2),
                "worst": [{"hour_utc": iso(t), "cache": a[t], "new": b[t], "diff_pips": {k: round(v / pip, 2) for k, v in df.items() if v > tol}} for t, df in sorted(bad, key=lambda x: -max(x[1].values()))[:10]]}
        report.append(item)
        status = "OK" if not bad and not only_a and not only_b else "ECART"
        lines.append(f"- {'✅' if status == 'OK' else '❌'} **{pair} {ym}** : {len(common)} heures comparées, {item['identical']} identiques ; "
                     f"seulement dans le cache : {len(only_a)} ; seulement dans la nouvelle source : {len(only_b)} ; écart max {item['max_diff_pips']} pip")
        print(lines[-1])
        for w in item["worst"][:5]:
            print(f"       {w['hour_utc']} UTC : cache O{w['cache'][0]:.{dec}f} H{w['cache'][1]:.{dec}f} L{w['cache'][2]:.{dec}f} C{w['cache'][3]:.{dec}f} | nouvelle source "
                  f"O{w['new'][0]:.{dec}f} H{w['new'][1]:.{dec}f} L{w['new'][2]:.{dec}f} C{w['new'][3]:.{dec}f} | écart : {w['diff_pips']}")
        if only_a: print("       seulement dans le cache :", item["only_cache"][:6])
        if only_b: print("       seulement dans la nouvelle source :", item["only_new"][:6])

os.makedirs(OUT, exist_ok=True)
json.dump(report, open(os.path.join(OUT, "source_comparison.json"), "w"), indent=1, ensure_ascii=False)
verdict = "OK" if report and total_bad == 0 else ("ECART" if report else "RIEN A COMPARER")
open(os.path.join(OUT, "source_comparison.md"), "w", encoding="utf-8").write(
    f"## Comparaison cache du programme principal / source temps réel : {verdict}\n\n" + "\n".join(lines) + "\n")
if os.environ.get("GITHUB_STEP_SUMMARY"):
    open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8").write(open(os.path.join(OUT, "source_comparison.md"), encoding="utf-8").read())
print(f"VERDICT COMPARAISON : {verdict} ({total_cmp} heures comparées)")
sys.exit(0 if verdict == "OK" else (2 if not report else 1))
