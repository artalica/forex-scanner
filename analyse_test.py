#!/usr/bin/env python3
"""analyse_test.py - TEST INDÉPENDANT de l'analyse D1 / H4 des 28 paires (version de travail).

Ce programme ne modifie rien de la production : il lit l'historique H1 déjà présent dans data/cache,
reconstruit les bougies H4 et D1 à l'heure du serveur MT4 (New York + 5 h), calcule les signes décrits
dans le cahier des charges et écrit uniquement dans le dossier test_analyse/.

Il réutilise les fonctions déjà validées de bollinger_check.py (bougies, Bollinger, T3-CCI, CCI).
Tous les seuils sont dans le dictionnaire P ci-dessous : ils ont été réglés sur quelques exemples
et ne sont PAS encore validés.
"""
import csv
import os
import sys
from datetime import datetime, timedelta, timezone

import bollinger_check as bc
import fetch_forex as ff

VERSION = "0.2 (2026-12-28)"
UTC = timezone.utc
OUT = os.environ.get("AN_OUT_DIR", "test_analyse")

P = {
    "ATR_N": 14,                       # amplitude moyenne sur N bougies
    "BODY_K": 1.2,                     # « belle bougie » : corps >= K x amplitude moyenne
    "SERRE_HIST": 100,                 # historique de largeur pour juger un resserrement
    "SERRE_RECENT": 5,                 # bougies récentes regardées
    "SERRE_PCT": 25,                   # resserré si la largeur min récente est dans les 25 % les plus bas
    "SORTIE_RECENT": {"D1": 10, "H4": 18},   # une sortie de bande reste un signe pendant N bougies
    "SERIE_N": 5, "SERIE_MIN": 4,      # au moins 4 clôtures sur les 5 dernières dans le même sens
    "ECART_LAG": 3, "ECART_K": 1.10,   # largeur >= 1,10 x la largeur d'il y a 3 bougies
    "EFF_N": {"D1": 15, "H4": 24},     # rapport d'efficacité de la moyenne mobile
    "EFF_MIN": 0.30,
    "SIGNES_OK": 4,                    # nombre de signes (sur 6) pour passer à « OK »
    "SIGNES_TIENT": 3,                 # nombre de signes pour rester « OK » (respirations tolérées)
    "PENTE_T": 0.06,                   # pente minimale d'une bande sur 2 bougies, en % de la moyenne
    "INTESTIN_EFF": 0.25,              # rapport d'efficacité sous lequel il n'y a pas de tendance
    "PERIODES": [((12, 20), (1, 5), "fin d'annee : mouvements dus aux clotures de positions, pas de tendance de fond")],
    "GAP_JOURS": 4,                    # respiration tolérée (jours KO de suite) pour la date de départ
}
SIGNES = ("sortie", "serie", "ecart", "sniper", "tm", "moyenne")


# ---------------------------------------------------------------- calcul des séries

def ema(valeurs, n=34):
    """Moyenne mobile exponentielle façon MT4 (la première valeur sert de départ)."""
    a = 2 / (n + 1)
    out = [valeurs[0]]
    for v in valeurs[1:]:
        out.append(a * v + (1 - a) * out[-1])
    return out


def prepare(bars, tf="H4"):
    """Bandes, largeur, T3-CCI(38), CCI(50) pour une liste de bougies.
    La petite bougie du dimanche (D1) reste dans la série, comme dans MT4 (bandes et moyennes en dépendent) ;
    le drapeau « real » permet de l'ignorer pour les signes (amplitude moyenne, série de clôtures, sorties)."""
    closes = [b["close"] for b in bars]
    mid, up, lo = bc.bollinger(closes)
    width = [None if m is None else (u - l) / m * 100 for m, u, l in zip(mid, up, lo)]
    return {"bars": bars, "mid": mid, "up": up, "lo": lo, "width": width,
            "t3": bc.fx_sniper_t3cci(bars, 38, 1), "cci50": bc.cci_typical(bars, 50),
            "real": [tf != "D1" or b["n_h1"] >= 20 for b in bars],
            "eh": ema([b["high"] for b in bars]), "el": ema([b["low"] for b in bars])}


def _prec_reelles(S, i, n):
    """Indices des n dernières bougies réelles avant i (ordre croissant)."""
    out, k = [], i - 1
    while k >= 0 and len(out) < n:
        if S["real"][k]:
            out.append(k)
        k -= 1
    return out[::-1]


def _atr(S, i):
    r = [S["bars"][k]["high"] - S["bars"][k]["low"] for k in _prec_reelles(S, i, P["ATR_N"])]
    return sum(r) / len(r) if r else 0.0


def serre_avant(S, i):
    """True si la largeur des bandes était, juste avant i, parmi les plus basses de l'historique de la paire."""
    W = S["width"]
    r0 = max(0, i - P["SERRE_RECENT"])
    recent = [w for w in W[r0:i] if w is not None]
    hist = sorted(w for w in W[max(0, i - P["SERRE_HIST"]):r0] if w is not None)
    if not recent or len(hist) < 30:
        return None
    pmin = min(recent)
    return sum(1 for w in hist if w <= pmin) / len(hist) * 100 <= P["SERRE_PCT"]


def efficacite(S, i, tf):
    """Déplacement signé de la moyenne sur N bougies, divisé par la largeur moyenne des bandes."""
    n = P["EFF_N"][tf]
    if i - n < 0 or S["mid"][i - n] is None:
        return None
    larg = [S["up"][k] - S["lo"][k] for k in range(i - n + 1, i + 1)]
    return (S["mid"][i] - S["mid"][i - n]) / (sum(larg) / len(larg))


def sortie_a(S, i, d):
    """La bougie i sort-elle de la bande dans le sens d, avec un grand corps ?"""
    b = S["bars"][i]
    atr = _atr(S, i)
    if not S["real"][i] or atr <= 0 or S["up"][i] is None:
        return False
    corps = abs(b["close"] - b["open"]) >= P["BODY_K"] * atr
    if d > 0:
        return corps and b["close"] > b["open"] and b["close"] > S["up"][i]
    return corps and b["close"] < b["open"] and b["close"] < S["lo"][i]


def signes(S, i, d, tf):
    """Dictionnaire des signes présents (True/False) pour la direction d (+1 hausse, -1 baisse)."""
    bars, W = S["bars"], S["width"]
    if i < 60 or W[i] is None or S["t3"][i] is None or S["cci50"][i] is None:
        return None
    rec = P["SORTIE_RECENT"][tf]
    sortie = any(sortie_a(S, k, d) for k in range(max(1, i - rec + 1), i + 1))
    n = P["SERIE_N"]
    idx = _prec_reelles(S, i + 1, n + 1)
    mouvs = [(bars[b]["close"] > bars[a]["close"]) - (bars[b]["close"] < bars[a]["close"])
             for a, b in zip(idx, idx[1:])]
    serie = sum(1 for m in mouvs if m == d) >= P["SERIE_MIN"]
    lag = W[i - P["ECART_LAG"]]
    ecart = lag is not None and W[i] >= P["ECART_K"] * lag
    t3 = S["t3"][i]
    sniper = t3 > 50 if d > 0 else t3 < -50
    tm = S["cci50"][i] >= 0 if d > 0 else S["cci50"][i] <= 0
    e = efficacite(S, i, tf)
    moyenne = e is not None and e * d >= P["EFF_MIN"]
    return {"sortie": sortie, "serie": serie, "ecart": ecart, "sniper": sniper, "tm": tm, "moyenne": moyenne}


def evaluer(S, tf):
    """Pour chaque bougie : direction retenue, nombre de signes, OK ou non.
    Pour passer à OK : au moins SIGNES_OK signes dont « moyenne » (la moyenne mobile avance vraiment).
    Une fois OK, l'état tient tant qu'il reste SIGNES_TIENT signes dont « moyenne » : une respiration
    (série ou écartement qui disparaissent) ne l'annule pas."""
    out = []
    cur = 0
    for i in range(len(S["bars"])):
        if not S["real"][i]:
            out.append(out[-1] if out else None)
            continue
        s_up, s_dn = signes(S, i, 1, tf), signes(S, i, -1, tf)
        if s_up is None:
            out.append(None)
            continue
        if cur:
            s = s_up if cur > 0 else s_dn
            if s["moyenne"] and sum(s.values()) >= P["SIGNES_TIENT"]:
                out.append({"dir": cur, "n": sum(s.values()), "ok": True, "signes": s})
                continue
            cur = 0
        c_up, c_dn = sum(s_up.values()), sum(s_dn.values())
        d = 1 if c_up > c_dn else -1 if c_dn > c_up else 0
        s = s_up if d >= 0 else s_dn
        ok = d != 0 and max(c_up, c_dn) >= P["SIGNES_OK"] and s["moyenne"]
        cur = d if ok else 0
        out.append({"dir": d, "n": max(c_up, c_dn), "ok": ok, "signes": s})
    return out


# ---------------------------------------------------------------- les quatre phases

def phases(S):
    """Machine à états des phases 1 à 4 d'après les points de retournement des bandes (2 bougies)."""
    n, T = len(S["bars"]), P["PENTE_T"]
    res = [None] * n
    state, d, since = None, 0, 0
    for i in range(20, n):
        m = S["mid"][i]
        su = (S["up"][i] - S["up"][i - 2]) / m * 100
        sl = (S["lo"][i] - S["lo"][i - 2]) / m * 100
        new, nd = state, d
        if state is None:
            new = "1"
        elif state in ("1", "4"):
            if su >= T and sl <= -T:
                new, nd = "2", (1 if S["bars"][i]["close"] > m else -1)
            elif state == "4" and abs(su) < T and abs(sl) < T:
                new = "1"
        elif state == "2":
            if d > 0 and sl >= T and su >= 0:
                new = "3"
            elif d < 0 and su <= -T and sl <= 0:
                new = "3"
        elif state == "3":
            if d > 0 and su <= -T and sl >= 0:
                new = "4"
            elif d < 0 and sl >= T and su <= 0:
                new = "4"
        if new != state:
            state, d, since = new, nd, i
        res[i] = (state, d, since)
    return res


def canal(S, i):
    """Position de la bougie par rapport au canal magenta (EMA 34 des plus hauts et des plus bas)."""
    b, eh, el = S["bars"][i], S["eh"][i], S["el"][i]
    if b["close"] > eh:
        return "au_dessus_nettement" if b["low"] > eh else "au_dessus_touche"
    if b["close"] < el:
        return "en_dessous_nettement" if b["high"] < el else "en_dessous_touche"
    return "dedans"


def periode_particuliere(t):
    """Texte d'avertissement si la date tombe dans une période particulière (liste dans P)."""
    for (m1, j1), (m2, j2), texte in P["PERIODES"]:
        d = (t.month, t.day)
        dans = (d >= (m1, j1) or d <= (m2, j2)) if (m1, j1) > (m2, j2) else ((m1, j1) <= d <= (m2, j2))
        if dans:
            return texte
    return ""


def etat_bandes(S, i, tf):
    """Resserrement ou intestin selon le rapport d'efficacité et la largeur relative."""
    e = efficacite(S, i, tf)
    W = S["width"]
    hist = sorted(w for w in W[max(0, i - 100):i + 1] if w is not None)
    if e is None or len(hist) < 30:
        return ""
    pct = sum(1 for w in hist if w <= W[i]) / len(hist) * 100
    if abs(e) < P["INTESTIN_EFF"]:
        return "P1_serre" if pct <= 30 else "INTESTIN" if pct >= 50 else "plat"
    return ""


# ---------------------------------------------------------------- synthèse d'une paire

def _jour(b):
    return b["utc"].strftime("%Y-%m-%d")


def synthese(pair, bars_h4, bars_d1):
    d1b = list(bars_d1)                                       # le dimanche reste dans la série (comme MT4)
    Sd, Sh = prepare(d1b, "D1"), prepare(bars_h4, "H4")
    Ed, Eh = evaluer(Sd, "D1"), evaluer(Sh, "H4")
    Pd, Ph = phases(Sd), phases(Sh)
    i = max((k for k in range(len(d1b)) if Sd["real"][k]), default=None)
    if i is None or Ed[i] is None or Eh[-1] is None:
        return None, (Sd, Ed, Pd), (Sh, Eh, Ph)
    # dernière bougie H4 de chaque jour (clé = date serveur)
    dernier_h4 = {}
    for k, b in enumerate(bars_h4):
        dernier_h4[_jour(b)] = k
    ld, lh = Ed[i], Eh[-1]
    direction = ld["dir"] if ld["ok"] else lh["dir"] if lh["ok"] else 0
    # jours consécutifs H4 OK et D1 OK, et date de départ avec tolérance de respiration
    jours, depuis, ko = 0, None, 0
    strict = True
    for k in range(i, -1, -1):
        if not Sd["real"][k]:
            continue
        e = Ed[k]
        kh = dernier_h4.get(_jour(d1b[k]))
        eh = Eh[kh] if kh is not None else None
        bon = bool(direction and e and eh and e["ok"] and eh["ok"] and e["dir"] == direction and eh["dir"] == direction)
        if bon:
            ko = 0
            depuis = _jour(d1b[k])
            if strict:
                jours += 1
        else:
            strict = False
            ko += 1
            if ko > P["GAP_JOURS"]:
                break
    ih = len(bars_h4) - 1
    dep_idx = next((k for k in range(len(d1b)) if _jour(d1b[k]) == depuis), None) if depuis else None
    p1 = serre_avant(Sd, dep_idx) if dep_idx is not None else None
    # H4 contre D1 : nombre de bougies H4 de suite avec une direction OK inverse
    contre = 0
    if ld["ok"]:
        for k in range(ih, -1, -1):
            if Eh[k] and Eh[k]["ok"] and Eh[k]["dir"] == -ld["dir"]:
                contre += 1
            else:
                break
    b = bars_h4[ih]
    pos = (b["close"] - Sh["lo"][ih]) / (Sh["up"][ih] - Sh["lo"][ih]) * 100

    def noms(e):
        return "+".join(k for k in SIGNES if e["signes"][k]) if e else ""

    def cci_zone(v):
        return "" if v is None else ("hausse" if v > 50 else "baisse" if v < -50 else "neutre")

    ph, pd_ = Ph[ih], Pd[i]
    row = {
        "pair": pair,
        "direction": {1: "haussiere", -1: "baissiere", 0: "aucune"}[direction],
        "h4_ok": "oui" if lh["ok"] and lh["dir"] == direction and direction else "non",
        "d1_ok": "oui" if ld["ok"] and ld["dir"] == direction and direction else "non",
        "jours_consecutifs_h4_d1_ok": jours,
        "depuis": depuis or "",
        "phase1_serree_avant": "" if p1 is None else ("oui" if p1 else "non"),
        "h4_phase": (ph[0] if ph else ""),
        "h4_phase_direction": ({1: "haussiere", -1: "baissiere"}.get(ph[1], "") if ph else ""),
        "h4_bougies_depuis_changement": (ih - ph[2]) if ph else "",
        "h4_etat_bandes": etat_bandes(Sh, ih, "H4"),
        "d1_phase": (pd_[0] if pd_ else ""),
        "d1_phase_direction": ({1: "haussiere", -1: "baissiere"}.get(pd_[1], "") if pd_ else ""),
        "d1_etat_bandes": etat_bandes(Sd, i, "D1"),
        "signes_h4": noms(lh), "signes_d1": noms(ld),
        "accord_d1_h4": ("aligne" if ld["ok"] and lh["ok"] and ld["dir"] == lh["dir"] else
                         "contre" if ld["ok"] and lh["ok"] else "neutre"),
        "h4_contre_depuis": contre,
        "h4_position_canal": f"{pos:.0f}",
        "cci_h4": cci_zone(Sh["t3"][ih]), "cci_d1": cci_zone(Sd["t3"][i]),
        "tm_h4": "bleu" if Sh["cci50"][ih] >= 0 else "rouge",
        "tm_d1": "bleu" if Sd["cci50"][i] >= 0 else "rouge",
        "canal_h4": canal(Sh, ih), "canal_d1": canal(Sd, i),
        "periode_particuliere": periode_particuliere(bars_h4[ih]["utc"]),
        "derniere_bougie_d1": _jour(d1b[i]),
        "derniere_bougie_h4": bars_h4[ih]["utc"].strftime("%Y-%m-%d %H:%M"),
    }
    return row, (Sd, Ed, Pd), (Sh, Eh, Ph)


COLONNES = ["pair", "direction", "h4_ok", "d1_ok", "jours_consecutifs_h4_d1_ok", "depuis", "phase1_serree_avant",
            "h4_phase", "h4_phase_direction", "h4_bougies_depuis_changement", "h4_etat_bandes",
            "d1_phase", "d1_phase_direction", "d1_etat_bandes", "signes_h4", "signes_d1", "accord_d1_h4",
            "h4_contre_depuis", "h4_position_canal", "cci_h4", "cci_d1", "tm_h4", "tm_d1",
            "canal_h4", "canal_d1", "periode_particuliere", "derniere_bougie_d1", "derniere_bougie_h4", "remarque"]


def ecrire_detail(path, pair, tf, S, E, PH, n_last):
    """Détail bougie par bougie des dernières bougies, pour contrôler à l'œil contre MT4."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["pair", "time_server", "close", "mid", "upper", "lower", "width_pct", "phase", "phase_dir",
                    "direction", "nb_signes", "ok", "signes", "canal"])
        for i in range(max(0, len(S["bars"]) - n_last), len(S["bars"])):
            b, e, ph = S["bars"][i], E[i], PH[i]
            if S["mid"][i] is None:
                continue
            w.writerow([pair, f"{b['utc']:%Y-%m-%d %H:%M}", f"{b['close']:.5f}", f"{S['mid'][i]:.5f}",
                        f"{S['up'][i]:.5f}", f"{S['lo'][i]:.5f}", f"{S['width'][i]:.3f}",
                        ph[0] if ph else "", {1: "haussiere", -1: "baissiere", 0: ""}[ph[1]] if ph else "",
                        {1: "haussiere", -1: "baissiere", 0: ""}[e["dir"]] if e else "",
                        e["n"] if e else "", ("oui" if e["ok"] else "non") if e else "",
                        "+".join(k for k in SIGNES if e["signes"][k]) if e else "", canal(S, i)])


def main():
    now_utc = datetime.now(UTC)
    pairs = [p.strip().upper() for p in os.environ.get("PAIRS", "").split(",") if p.strip()] or list(ff.ALL_PAIRS)
    unknown = [p for p in pairs if p not in ff.ALL_PAIRS]
    if unknown:
        print(f"::error::Paires inconnues : {unknown}")
        sys.exit(2)
    os.makedirs(OUT, exist_ok=True)
    ff.log(f"analyse_test.py version {VERSION} ; {len(pairs)} paire(s)")
    now_srv = now_utc + timedelta(hours=1 if bc.us_dst_active(now_utc) else 0)
    def entier(nom, defaut):
        try:
            return int(os.environ.get(nom, "").strip() or defaut)
        except ValueError:
            print(f"::error::{nom} doit être un nombre entier")
            sys.exit(2)
    hist_jours = entier("HISTORY_DAYS", 325)      # 325 jours = ce que contient le cache de production
    n_d1, n_h4 = entier("DETAIL_D1", 80), entier("DETAIL_H4", 150)
    rows, echecs = [], 0
    for pair in pairs:
        try:
            h1 = bc.load_h1(pair, now_utc, now_utc - timedelta(days=hist_jours))
            h1 = bc.to_server_time(h1, None)
            h4 = bc.build_bars(h1, now_srv, "H4")
            d1 = bc.build_bars(h1, now_srv, "D1")
            row, (Sd, Ed, Pd), (Sh, Eh, Ph) = synthese(pair, h4, d1)
            if row is None:
                raise RuntimeError("historique insuffisant")
            row["remarque"] = ""
            rows.append(row)
            ecrire_detail(os.path.join(OUT, f"{pair}_D1_detail.csv"), pair, "D1", Sd, Ed, Pd, n_d1)
            ecrire_detail(os.path.join(OUT, f"{pair}_H4_detail.csv"), pair, "H4", Sh, Eh, Ph, n_h4)
            ff.log(f"{pair} : {row['direction']} H4 {row['h4_ok']} D1 {row['d1_ok']} "
                   f"({row['jours_consecutifs_h4_d1_ok']} j) phase H4 {row['h4_phase']} D1 {row['d1_phase']}")
        except Exception as e:
            echecs += 1
            ff.log(f"{pair} : ECHEC - {e}")
            rows.append({"pair": pair, "remarque": f"NON_ANALYSE : {e}"})
    path = os.path.join(OUT, "synthese_test.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        f.write(f"# analyse_test.py version {VERSION} - TEST, seuils non validés\n")
        f.write(f"# genere le {now_utc:%Y-%m-%d %H:%M} UTC ; paires analysees : {len(rows) - echecs} sur {len(rows)}\n")
        w = csv.DictWriter(f, fieldnames=COLONNES, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    ff.log(f"Synthèse de test écrite : {path} ({len(rows)} lignes, {echecs} échec(s))")
    sys.exit(1 if echecs else 0)


if __name__ == "__main__":
    main()
