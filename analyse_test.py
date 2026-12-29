#!/usr/bin/env python3
"""analyse_test.py - TEST INDÉPENDANT de l'analyse D1 / H4 des 28 paires (version de travail).

Ce programme ne modifie rien de la production : il lit l'historique H1 déjà présent dans data/cache,
reconstruit les bougies H4 et D1 à l'heure du serveur MT4 (New York + 5 h), calcule les signes décrits
dans le cahier des charges et écrit uniquement dans le dossier test_analyse/.

Il réutilise les fonctions déjà validées de bollinger_check.py (bougies, Bollinger, T3-CCI, CCI).
Tous les seuils sont dans le dictionnaire P ci-dessous : ils ont été réglés sur quelques exemples
et ne sont PAS encore validés.
"""
import bisect
import csv
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import bollinger_check as bc
import fetch_forex as ff

VERSION = "0.5.3 (2026-12-29)"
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
    "DEPL_N": {"D1": 15, "H4": 24},    # rapport de déplacement : N bougies (voir la fonction deplacement)
    "DEPL_MIN": 0.30,
    "SIGNES_OK": 4,                    # nombre de signes (sur 6) pour passer à « OK »
    "SIGNES_TIENT": 3,                 # nombre de signes pour rester « OK » (respirations tolérées)
    "PENTE_T": 0.06,                   # pente minimale d'une bande sur 2 bougies, en % de la moyenne
    "INTESTIN_DEPL": 0.25,             # rapport de déplacement (en valeur absolue) sous lequel il n'y a pas de tendance
    "PERIODES": [((12, 20), (1, 5), "fin d'annee : liquidite reduite, mouvements pouvant venir de clotures de positions")],
    "GAP_JOURS": 4,                    # respiration tolérée (jours KO de suite) pour la date de départ
    "PIVOT_K": {"D1": 2, "H4": 3},     # un sommet (creux) = plus haut (bas) que K bougies de chaque côté
    "DEPART_FENETRE": 12,              # bougies suivant le début d'un H4 OK où l'on mesure la taille des corps
    "SERRE_DUREE_MAX": 300,            # plafond du comptage de la durée d'un resserrement
    "MEMOIRE": {"D1": 10, "H4": 18},   # interruption tolérée (bougies réelles) dans un mouvement de fond
    "ECHAUFFEMENT": 15,                # bougies après la première bougie évaluable dont les états restent peu fiables (indicateurs récursifs)
    "RUPTURE_PONCTUELLE": 6,           # reprise dans le même sens en <= 6 bougies H4 : rupture ponctuelle
    "RUPTURE_RECENTE": 12,             # rupture sans reprise depuis <= 12 bougies H4 : rupture récente
    "REPRISE_FENETRE": 24,             # au-delà de 24 bougies H4 après la rupture, on n'en parle plus
}
SIGNES = ("sortie", "serie", "ecart", "sniper", "tm", "deplacement")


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


def deplacement(S, i, tf):
    """Rapport de déplacement (signé) : R_i = (M_i - M_(i-N)) / ( (1/N) * somme de k=i-N+1 à i de (U_k - L_k) ),
    où M est la moyenne mobile des bandes de Bollinger (SMA 18 des clôtures), U et L les bandes haute et basse.
    Ce n'est PAS le ratio d'efficacité de Kaufman : il n'est pas borné par 1 et ne mesure pas la régularité."""
    n = P["DEPL_N"][tf]
    if i - n < 0 or S["mid"][i - n] is None:
        return None
    larg = [S["up"][k] - S["lo"][k] for k in range(i - n + 1, i + 1)]
    moy = sum(larg) / len(larg)
    if moy <= 1e-9 * max(abs(S["mid"][i]), 1e-12):     # bandes nulles ou quasi nulles : rapport non défini
        return None
    return (S["mid"][i] - S["mid"][i - n]) / moy


def kaufman(S, i, tf):
    """Ratio d'efficacité de Kaufman sur les clôtures (0 à 1), même N que le rapport de déplacement.
    Information de comparaison seulement : il n'entre dans aucun signe."""
    n = P["DEPL_N"][tf]
    if i - n < 0:
        return None
    cl = [b["close"] for b in S["bars"][i - n:i + 1]]
    chemin = sum(abs(b - a) for a, b in zip(cl, cl[1:]))
    return abs(cl[-1] - cl[0]) / chemin if chemin > 1e-12 * max(abs(cl[-1]), 1e-12) else None   # aucun mouvement : non défini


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
    e = deplacement(S, i, tf)
    dep = e is not None and e * d >= P["DEPL_MIN"]
    return {"sortie": sortie, "serie": serie, "ecart": ecart, "sniper": sniper, "tm": tm, "deplacement": dep}


def evaluer(S, tf):
    """Pour chaque bougie : direction retenue, nombre de signes, OK ou non.
    Pour passer à OK : au moins SIGNES_OK signes dont « deplacement » (la moyenne mobile avance vraiment).
    Une fois OK, l'état tient tant qu'il reste SIGNES_TIENT signes dont « deplacement » : une respiration
    (série ou écartement qui disparaissent) ne l'annule pas."""
    out = []
    cur = 0
    for i in range(len(S["bars"])):
        casse_dir = 0                      # direction de la tendance cassée sur cette bougie (H4 seulement)
        if not S["real"][i]:
            out.append(out[-1] if out else None)
            continue
        s_up, s_dn = signes(S, i, 1, tf), signes(S, i, -1, tf)
        if s_up is None:
            out.append(None)
            continue
        if cur:
            s = s_up if cur > 0 else s_dn
            # H4 : une clôture au-delà de la courbe de Horner opposée (hausse : sous la courbe basse) met fin à la
            # tendance tout de suite ; retomber dans le canal n'est qu'un mauvais signe, pas une sortie.
            c = S["bars"][i]["close"]
            casse = tf == "H4" and ((cur > 0 and c < S["el"][i]) or (cur < 0 and c > S["eh"][i]))
            if not casse and s["deplacement"] and sum(s.values()) >= P["SIGNES_TIENT"]:
                out.append({"dir": cur, "n": sum(s.values()), "ok": True, "signes": s, "casse": 0})
                continue
            if casse:
                casse_dir = cur
            cur = 0
        c_up, c_dn = sum(s_up.values()), sum(s_dn.values())
        d = 1 if c_up > c_dn else -1 if c_dn > c_up else 0
        s = s_up if d >= 0 else s_dn
        ok = d != 0 and max(c_up, c_dn) >= P["SIGNES_OK"] and s["deplacement"]
        cur = d if ok else 0
        out.append({"dir": d, "n": max(c_up, c_dn), "ok": ok, "signes": s, "casse": casse_dir})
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
    e = deplacement(S, i, tf)
    W = S["width"]
    hist = sorted(w for w in W[max(0, i - 100):i + 1] if w is not None)
    if e is None or len(hist) < 30:
        return ""
    pct = sum(1 for w in hist if w <= W[i]) / len(hist) * 100
    if abs(e) < P["INTESTIN_DEPL"]:
        return "P1_serre" if pct <= 30 else "INTESTIN" if pct >= 50 else "plat"
    return ""


# ---------------------------------------------------------------- synthèse d'une paire

def _jour(b):
    return b["utc"].strftime("%Y-%m-%d")


def pivots(S, tf, i_max):
    """Sommets et creux confirmés jusqu'à la bougie i_max (K bougies de chaque côté, bougies réelles seulement).
    Retourne deux listes d'indices : sommets, creux."""
    k = P["PIVOT_K"][tf]
    bars = S["bars"]
    hauts, bas = [], []
    for j in range(k, i_max - k + 1):
        if not S["real"][j]:
            continue
        vois = [x for x in range(j - k, j + k + 1) if x != j and S["real"][x]]
        if all(bars[j]["high"] > bars[x]["high"] for x in vois):
            hauts.append(j)
        if all(bars[j]["low"] < bars[x]["low"] for x in vois):
            bas.append(j)
    return hauts, bas


def structure(S, tf, i, d):
    """Structure des sommets et des creux : « H+ » = les 2 derniers sommets montent, « B+ » = les 2 derniers creux
    montent (inverse pour la baisse : « H- », « B- »). Une structure saine en hausse : H+B+ ; en baisse : H-B-.
    Les sommets n'ont pas besoin d'être sur des bougies consécutives."""
    hauts, bas = pivots(S, tf, i)
    bars = S["bars"]
    out = ""
    if len(hauts) >= 2:
        out += "H+" if bars[hauts[-1]]["high"] > bars[hauts[-2]]["high"] else "H-"
    if len(bas) >= 2:
        out += "B+" if bars[bas[-1]]["low"] > bars[bas[-2]]["low"] else "B-"
    return out


def duree_serre(S, i, tf):
    """Nombre de bougies de suite, jusqu'à i, où les bandes sont en phase 1 serrée (le précurseur)."""
    n = 0
    k = i
    while k >= 0 and n < P["SERRE_DUREE_MAX"] and etat_bandes(S, k, tf) == "P1_serre":
        n += 1
        k -= 1
    return n


def debut_serie(E, i):
    """Début de la série ininterrompue de bougies OK, de même direction, qui se termine en i (None si pas OK)."""
    if not E[i] or not E[i]["ok"]:
        return None
    d, k = E[i]["dir"], i
    while k - 1 >= 0 and E[k - 1] and E[k - 1]["ok"] and E[k - 1]["dir"] == d:
        k -= 1
    return k


def memoire(E, real, i, d, tol):
    """Mouvement de fond : suite de bougies OK de même sens, avec des interruptions d'au plus tol bougies réelles.
    Retourne (début, nombre d'interruptions, sens, limite) ou None s'il n'y a pas eu de bougie OK dans les tol dernières.
    limite = True si le mouvement remonte jusqu'aux premières bougies évaluables de l'historique : son ancienneté
    réelle peut être plus grande (l'historique glissant de 325 jours ne montre pas son origine).
    d = None : le sens est celui de la dernière bougie OK trouvée."""
    gap, k, last = 0, i, None
    while k >= 0:
        if real[k]:
            e = E[k]
            if e and e["ok"] and (d is None or e["dir"] == d):
                last = k
                break
            gap += 1
            if gap > tol:
                return None
        k -= 1
    if last is None:
        return None
    d = E[last]["dir"]
    debut, interr, gap, en_trou, k = last, 0, 0, False, last - 1
    limite = False
    while k >= 0:
        if real[k]:
            e = E[k]
            if e is None:                  # on a atteint les bougies que l'historique ne permet pas d'évaluer
                limite = True
                break
            if e["ok"] and e["dir"] == d:
                if en_trou:
                    interr += 1
                    en_trou = False
                gap, debut = 0, k
            else:
                gap += 1
                en_trou = True
                if gap > tol:
                    break
        k -= 1
    premiere = next((j for j, e in enumerate(E) if e is not None), 0)
    limite = limite or k < 0 or min(debut, k) < premiere + P["ECHAUFFEMENT"]
    return debut, interr, d, limite


def synthese(pair, bars_h4, bars_d1):
    d1b = list(bars_d1)                                       # le dimanche reste dans la série (comme MT4)
    Sd, Sh = prepare(d1b, "D1"), prepare(bars_h4, "H4")
    Ed, Eh = evaluer(Sd, "D1"), evaluer(Sh, "H4")
    Pd, Ph = phases(Sd), phases(Sh)
    reels = [k for k in range(len(d1b)) if Sd["real"][k]]
    if not reels or not bars_h4:
        return None, (Sd, Ed, Pd), (Sh, Eh, Ph)
    clotures = [d1b[k]["utc"] + timedelta(hours=24) for k in reels]

    def d1_pour(kh):
        """Indice de la dernière bougie D1 réelle DÉJÀ CLÔTURÉE quand la bougie H4 kh se clôture
        (clôture D1 = ouverture + 24 h ; clôture H4 = ouverture + 4 h). Jamais la bougie D1 du jour en cours,
        sauf pour la dernière bougie H4 du jour, qui se clôture en même temps qu'elle."""
        j = bisect.bisect_right(clotures, bars_h4[kh]["utc"] + timedelta(hours=4)) - 1
        return reels[j] if j >= 0 else None

    ih = len(bars_h4) - 1
    i = d1_pour(ih)
    if i is None or Ed[i] is None or Eh[ih] is None:
        return None, (Sd, Ed, Pd), (Sh, Eh, Ph)
    ld, lh = Ed[i], Eh[ih]
    # --- un état par jour du serveur : dernière bougie H4 du jour + D1 déjà clôturé à ce moment
    jours_h4 = {}
    for k, b in enumerate(bars_h4):
        jours_h4[_jour(b)] = k
    etat_jour = []
    for jr in sorted(jours_h4):
        kh = jours_h4[jr]
        kd = d1_pour(kh)
        etat_jour.append((jr, Ed[kd] if kd is not None else None, Eh[kh]))
    ed_now, eh_now = ld, lh
    direction = ed_now["dir"] if ed_now["ok"] else eh_now["dir"] if eh_now["ok"] else 0
    h4_ok = bool(eh_now["ok"] and direction and eh_now["dir"] == direction)
    d1_ok = bool(ed_now["ok"] and direction and ed_now["dir"] == direction)
    jours, depuis, ko, strict = 0, None, 0, True
    if h4_ok and d1_ok:
        for jr2, e_d, e_h in reversed(etat_jour):
            bon = bool(e_d and e_h and e_d["ok"] and e_h["ok"] and e_d["dir"] == direction and e_h["dir"] == direction)
            if bon:
                ko = 0
                depuis = jr2
                if strict:
                    jours += 1
            else:
                strict = False
                ko += 1
                if ko > P["GAP_JOURS"]:
                    break
    # --- H4 : début de la série OK actuelle (= dernière reprise), vigueur du départ (information seulement)
    k0 = debut_serie(Eh, ih)
    h4_depuis, h4_nb, corps_max, corps_complet, p1_avant = "", 0, "", "", ""
    if k0 is not None:
        h4_depuis = f"{bars_h4[k0]['utc']:%Y-%m-%d %H:%M}"
        h4_nb = ih - k0 + 1
        fen = range(k0, min(ih, k0 + P["DEPART_FENETRE"]) + 1)
        rap = [abs(bars_h4[k]["close"] - bars_h4[k]["open"]) / a for k in fen if (a := _atr(Sh, k)) > 0]
        corps_max = f"{max(rap):.2f}" if rap else ""
        corps_complet = "oui" if ih >= k0 + P["DEPART_FENETRE"] else "non"   # mesure sur 12 bougies : complète ou en cours
        sp = serre_avant(Sh, k0)
        p1_avant = "" if sp is None else ("oui" if sp else "non")
    # --- H4 contre D1
    contre = 0
    if ld["ok"]:
        for k in range(ih, -1, -1):
            if Eh[k] and Eh[k]["ok"] and Eh[k]["dir"] == -ld["dir"]:
                contre += 1
            else:
                break
    b = bars_h4[ih]
    pos = (b["close"] - Sh["lo"][ih]) / (Sh["up"][ih] - Sh["lo"][ih]) * 100
    # --- tenue par rapport au canal de Horner (H4) : bougies de suite hors du canal, côté de la tendance
    cdir = direction or eh_now["dir"]
    hors = 0
    for k in range(ih, -1, -1):
        c = canal(Sh, k)
        if (cdir > 0 and c.startswith("au_dessus")) or (cdir < 0 and c.startswith("en_dessous")):
            hors += 1
        else:
            break
    # --- mémoire du mouvement de fond (n'efface pas une pause) ; rupture, reprise, retournement
    m_d1 = memoire(Ed, Sd["real"], i, None, P["MEMOIRE"]["D1"])
    m_h4 = memoire(Eh, Sh["real"], ih, None, P["MEMOIRE"]["H4"])
    evenement = ""
    kb = next((k for k in range(ih, -1, -1) if Eh[k] and Eh[k].get("casse")), None)
    if kb is not None and ih - kb <= P["REPRISE_FENETRE"]:
        db = Eh[kb]["casse"]
        if k0 is not None and k0 > kb:
            if eh_now["dir"] == db:
                evenement = "rupture_ponctuelle" if k0 - kb <= P["RUPTURE_PONCTUELLE"] else "reprise"
            else:
                evenement = "retournement"
        elif ih - kb <= P["RUPTURE_RECENTE"]:
            evenement = "rupture_recente"
    # --- précurseur (phase 1 serrée) et statut en trois niveaux
    eb_h4, eb_d1 = etat_bandes(Sh, ih, "H4"), etat_bandes(Sd, i, "D1")
    ph_h4 = Ph[ih]
    prec = "+".join(t for t, e in (("h4", eb_h4), ("d1", eb_d1)) if e == "P1_serre")
    prec_n = 0
    if eb_h4 == "P1_serre":
        prec_n = max(duree_serre(Sh, ih, "H4"), (ih - ph_h4[2]) if ph_h4 and ph_h4[0] == "1" else 0)
    h4_contre = bool(eh_now["ok"] and direction and eh_now["dir"] == -direction)
    if h4_ok and d1_ok:
        statut = "tendance_installee"
    elif d1_ok and h4_contre:
        statut = "d1_h4_contre"
    elif h4_ok:
        statut = "depart_h4"
    elif d1_ok:
        statut = "d1_seul_h4_en_pause"
    elif prec:
        statut = "surveillance"
    else:
        statut = "aucun"

    def noms(e):
        return "+".join(k for k in SIGNES if e["signes"][k]) if e else ""

    def cci_zone(v):
        return "" if v is None else ("hausse" if v > 50 else "baisse" if v < -50 else "neutre")

    def num(v, nd=3):
        return "" if v is None else f"{v:.{nd}f}"

    nom_dir = {1: "haussiere", -1: "baissiere", 0: ""}
    ph, pd_ = Ph[ih], Pd[i]
    row = {
        "pair": pair,
        "statut": statut,
        "direction": {1: "haussiere", -1: "baissiere", 0: "aucune"}[direction],
        "h4_ok": "oui" if h4_ok else "non",
        "d1_ok": "oui" if d1_ok else "non",
        "jours_consecutifs_h4_d1_ok": jours,
        "tendance_depuis": depuis or "",
        "d1_mouvement_sens": nom_dir[m_d1[2]] if m_d1 else "",
        "d1_mouvement_depuis": _jour(d1b[m_d1[0]]) if m_d1 else "",
        "d1_respirations": m_d1[1] if m_d1 else "",
        "d1_anciennete_limitee": ("oui" if m_d1[3] else "non") if m_d1 else "",
        "h4_mouvement_sens": nom_dir[m_h4[2]] if m_h4 else "",
        "h4_mouvement_depuis": f"{bars_h4[m_h4[0]]['utc']:%Y-%m-%d %H:%M}" if m_h4 else "",
        "h4_respirations": m_h4[1] if m_h4 else "",
        "h4_anciennete_limitee": ("oui" if m_h4[3] else "non") if m_h4 else "",
        "h4_evenement": evenement,
        "precurseur": prec,
        "precurseur_bougies_h4": prec_n or "",
        "h4_ok_depuis": h4_depuis,
        "h4_ok_nb_bougies": h4_nb or "",
        "h4_depart_corps_max": corps_max,
        "h4_depart_mesure_complete": corps_complet,
        "phase1_serree_avant_h4": p1_avant,
        "structure_h4": structure(Sh, "H4", ih, cdir), "structure_d1": structure(Sd, "D1", i, cdir),
        "h4_bougies_hors_canal": hors,
        "h4_phase": (ph[0] if ph else ""),
        "h4_phase_direction": (nom_dir.get(ph[1], "") if ph else ""),
        "h4_phase_age": (ih - ph[2]) if ph else "",
        "d1_phase": (pd_[0] if pd_ else ""),
        "d1_phase_direction": (nom_dir.get(pd_[1], "") if pd_ else ""),
        "signes_h4": noms(eh_now), "signes_d1": noms(ed_now),
        "deplacement_h4": num(deplacement(Sh, ih, "H4")), "deplacement_d1": num(deplacement(Sd, i, "D1")),
        "kaufman_h4": num(kaufman(Sh, ih, "H4")), "kaufman_d1": num(kaufman(Sd, i, "D1")),
        "largeur_h4_pct": num(Sh["width"][ih]), "largeur_d1_pct": num(Sd["width"][i]),
        "t3cci_h4": num(Sh["t3"][ih], 1), "t3cci_d1": num(Sd["t3"][i], 1),
        "accord_d1_h4": ("aligne" if ed_now["ok"] and eh_now["ok"] and ed_now["dir"] == eh_now["dir"] else
                         "contre" if ed_now["ok"] and eh_now["ok"] else "neutre"),
        "h4_contre_depuis": contre,
        "h4_position_bandes": f"{int(round(pos))}",
        "cci_h4": cci_zone(Sh["t3"][ih]), "cci_d1": cci_zone(Sd["t3"][i]),
        "tm_h4": "bleu" if Sh["cci50"][ih] >= 0 else "rouge",
        "tm_d1": "bleu" if Sd["cci50"][i] >= 0 else "rouge",
        "canal_h4": canal(Sh, ih), "canal_d1": canal(Sd, i),
        "periode_particuliere": periode_particuliere(bars_h4[ih]["utc"]),
        "derniere_bougie_d1": _jour(d1b[i]),
        "derniere_bougie_h4": bars_h4[ih]["utc"].strftime("%Y-%m-%d %H:%M"),
    }
    return row, (Sd, Ed, Pd), (Sh, Eh, Ph)


COLONNES = ["pair", "statut", "direction", "h4_ok", "d1_ok", "jours_consecutifs_h4_d1_ok", "tendance_depuis",
            "d1_mouvement_sens", "d1_mouvement_depuis", "d1_respirations", "d1_anciennete_limitee",
            "h4_mouvement_sens", "h4_mouvement_depuis", "h4_respirations", "h4_anciennete_limitee", "h4_evenement",
            "precurseur", "precurseur_bougies_h4", "h4_ok_depuis", "h4_ok_nb_bougies", "h4_depart_corps_max",
            "h4_depart_mesure_complete", "phase1_serree_avant_h4", "structure_h4", "structure_d1",
            "h4_bougies_hors_canal", "h4_phase", "h4_phase_direction", "h4_phase_age",
            "d1_phase", "d1_phase_direction", "signes_h4", "signes_d1",
            "deplacement_h4", "deplacement_d1", "kaufman_h4", "kaufman_d1", "largeur_h4_pct", "largeur_d1_pct",
            "t3cci_h4", "t3cci_d1", "accord_d1_h4", "h4_contre_depuis", "h4_position_bandes",
            "cci_h4", "cci_d1", "tm_h4", "tm_d1", "canal_h4", "canal_d1", "periode_particuliere",
            "derniere_bougie_d1", "derniere_bougie_h4", "remarque"]


def ecrire_detail(path, pair, tf, S, E, PH, n_last):
    """Détail bougie par bougie des dernières bougies, pour contrôler à l'œil contre MT4."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["pair", "time_server", "close", "mid", "upper", "lower", "width_pct", "phase", "phase_dir",
                    "direction", "nb_signes", "ok", "signes", "canal", "deplacement", "kaufman"])
        for i in range(max(0, len(S["bars"]) - n_last), len(S["bars"])):
            b, e, ph = S["bars"][i], E[i], PH[i]
            if S["mid"][i] is None:
                continue
            w.writerow([pair, f"{b['utc']:%Y-%m-%d %H:%M}", f"{b['close']:.5f}", f"{S['mid'][i]:.5f}",
                        f"{S['up'][i]:.5f}", f"{S['lo'][i]:.5f}", f"{S['width'][i]:.3f}",
                        ph[0] if ph else "", {1: "haussiere", -1: "baissiere", 0: ""}[ph[1]] if ph else "",
                        {1: "haussiere", -1: "baissiere", 0: ""}[e["dir"]] if e else "",
                        e["n"] if e else "", ("oui" if e["ok"] else "non") if e else "",
                        "+".join(k for k in SIGNES if e["signes"][k]) if e else "", canal(S, i),
                        "" if deplacement(S, i, tf) is None else f"{deplacement(S, i, tf):.3f}",
                        "" if kaufman(S, i, tf) is None else f"{kaufman(S, i, tf):.3f}"])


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
    rows, echecs, fins_h1 = [], 0, []
    for pair in pairs:
        try:
            # Comme la production : on s'arrete a la derniere heure de la veille (minuit UTC). Les heures du
            # jour en cours ne sont pas dans le cache et obligeraient a telecharger chez Dukascopy (lent, fragile).
            minuit_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
            # Mois anciens (historique > 330 jours) : telecharges un a un, et gardes dans test_bollinger/cache.
            # Si Dukascopy expire, on reprend aussitot (les mois deja recuperes sont reutilises), tant que
            # le lancement a moins de 12 minutes ; ainsi un seul lancement suffit le plus souvent.
            debut_essais = time.monotonic()
            essai = 0
            while True:
                essai += 1
                try:
                    h1 = bc.load_h1(pair, minuit_utc, now_utc - timedelta(days=hist_jours))
                    break
                except Exception as e_dl:
                    if essai >= 8 or time.monotonic() - debut_essais > 12 * 60 or "ecuperation" in str(e_dl):
                        raise
                    ff.log(f"{pair} : essai {essai} interrompu ({e_dl}) ; reprise avec les mois deja recuperes")
            fins_h1.append(h1[-1]["utc"])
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
                   f"({row['jours_consecutifs_h4_d1_ok']} j) statut {row['statut']}")
        except Exception as e:
            echecs += 1
            ff.log(f"{pair} : ECHEC - {e}")
            rows.append({"pair": pair, "remarque": f"NON_ANALYSE : {e}"})
    path = os.path.join(OUT, "synthese_test.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        f.write(f"# analyse_test.py version {VERSION} - TEST, seuils non validés\n")
        f.write(f"# genere le {now_utc:%Y-%m-%d %H:%M} UTC ; paires analysees : {len(rows) - echecs} sur {len(rows)}\n")
        f.write(f"# commit : {os.environ.get('GITHUB_SHA', 'inconnu')[:10]} ; "
                f"historique H1 : {hist_jours} jours demandes ; derniere heure H1 (la plus ancienne des paires) : "
                f"{(min(fins_h1).strftime('%Y-%m-%d %H:%M') + ' UTC') if fins_h1 else 'inconnue'}\n")
        w = csv.DictWriter(f, fieldnames=COLONNES, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    ff.log(f"Synthèse de test écrite : {path} ({len(rows)} lignes, {echecs} échec(s))")
    sys.exit(1 if echecs else 0)


if __name__ == "__main__":
    main()
