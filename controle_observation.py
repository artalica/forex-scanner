#!/usr/bin/env python3
"""controle_observation.py - observation quotidienne automatique (version expérimentale).

Ce programme est appelé par .github/workflows/observation-quotidienne.yml. Il :
  1. contrôle les données du jour publiées par la production (statut, fraîcheur, intégrité) ;
  2. vérifie que analyse_test.py n'a pas changé (empreinte SHA-256 et ligne VERSION) ;
  3. lance analyse_test.py SANS accès réseau (il ne lit que le cache déjà publié) ;
  4. contrôle le résultat et la concordance avec data/forex_candles.csv ;
  5. écrit observation/synthese_quotidienne.csv (écriture atomique) et une copie datée dans observation/archive/.

Règle absolue : le fichier du jour est TOUJOURS réécrit. En cas de problème il porte la ligne
« # statut_observation : NON_ANALYSE », la raison, et AUCUNE ligne de paire : une ancienne synthèse ne
peut jamais passer pour celle du jour.

Ce programme ne modifie ni les règles ni les seuils de l'analyse, ni aucun fichier de production.
Il n'écrit que dans le dossier observation/.

Variables d'environnement :
  OBS_DECLENCHEUR  workflow_run | schedule | workflow_dispatch
  OBS_CONCLUSION   résultat du workflow de production (workflow_run) : success, failure, cancelled...
  OBS_SIMULER      « oui » : simule un échec (essai du cas d'échec)
  OBS_MAINTENANT   (essais seulement) date et heure UTC imposées, ex. 2026-12-29T06:30:00
  OBS_RACINE       (essais seulement) dossier du dépôt (par défaut : dossier courant)
"""
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

UTC = timezone.utc
VERSION_PROGRAMME = "1.0 (2026-12-29)"
VERSION_ATTENDUE = "0.5.3 (2026-12-29)"      # version de analyse_test.py figée pour la période d'observation
EMPREINTE_ATTENDUE = "9526533194881a2bec8b2f764354e4b057fffd0d74d256014cbd0ef96dbe1e7b"   # SHA-256 de analyse_test.py 0.5.3
FRAICHEUR_MAX_H = 20                         # âge maximal de data/status.json (heures)
DELAI_ANALYSE_S = 240                        # délai maximal du lancement de analyse_test.py (durée normale : moins d une minute)
JOURS_HISTORIQUE = 325
NB_PAIRES = 28
PAIRES = ["EURUSD", "EURGBP", "EURJPY", "EURCHF", "EURCAD", "EURAUD", "EURNZD", "GBPUSD", "GBPJPY",
          "GBPCHF", "GBPCAD", "GBPAUD", "GBPNZD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "AUDJPY",
          "AUDCHF", "AUDCAD", "AUDNZD", "NZDUSD", "NZDJPY", "NZDCHF", "NZDCAD", "CADJPY", "CADCHF", "CHFJPY"]

RACINE = os.path.abspath(os.environ.get("OBS_RACINE", os.getcwd()))
DOSSIER = os.path.join(RACINE, "observation")
ARCHIVE = os.path.join(DOSSIER, "archive")
FICHIER = os.path.join(DOSSIER, "synthese_quotidienne.csv")
CONTROLE = os.path.join(DOSSIER, "controle_quotidien.txt")


# --------------------------------------------------------------------------
# Outils
# --------------------------------------------------------------------------
def maintenant():
    v = os.environ.get("OBS_MAINTENANT", "").strip()
    if v:
        return datetime.fromisoformat(v).replace(tzinfo=UTC)
    return datetime.now(UTC)


def log(msg):
    print(f"{datetime.now(UTC):%H:%M:%S} {msg}", flush=True)


def sha256_fichier(chemin):
    h = hashlib.sha256()
    with open(chemin, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def ecrire_atomique(chemin, texte):
    """Écrit dans un fichier temporaire du même dossier, puis remplace d'un seul geste."""
    os.makedirs(os.path.dirname(chemin), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=os.path.dirname(chemin))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(texte)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, chemin)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def ecrire_archive(nom, texte):
    """Archive sous un nom unique : une relance n'écrase jamais une archive existante."""
    os.makedirs(ARCHIVE, exist_ok=True)
    base, ext = os.path.splitext(nom)
    n = 1
    chemin = os.path.join(ARCHIVE, nom)
    while True:
        try:
            with open(chemin, "x", encoding="utf-8", newline="") as f:
                f.write(texte)
            return chemin
        except FileExistsError:
            n += 1
            chemin = os.path.join(ARCHIVE, f"{base}_{n}{ext}")


def jour_ouvre_precedent(d):
    """Dernier jour du lundi au vendredi strictement antérieur à d (date)."""
    d = d - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def decalage_serveur_ny7(dt_utc):
    """Heure serveur de la production (New York + 7 h), sans fuseau (même règle que fetch_forex.to_server)."""
    from zoneinfo import ZoneInfo
    return (dt_utc.astimezone(ZoneInfo("America/New_York")) + timedelta(hours=7)).replace(tzinfo=None)


def attendus_production(gen_utc):
    """Dernières bougies clôturées attendues par la production, calculées à partir de son heure de génération."""
    now_srv = decalage_serveur_ny7(gen_utc)
    d1 = jour_ouvre_precedent(now_srv.date())
    h4 = now_srv.replace(minute=0, second=0, microsecond=0)
    h4 = h4.replace(hour=(h4.hour // 4) * 4) - timedelta(hours=4)
    while h4.weekday() >= 5:                 # week-end (heure serveur) : on remonte jusqu'au vendredi 20:00
        h4 -= timedelta(hours=4)
    return f"{d1:%Y-%m-%d} 00:00", f"{h4:%Y-%m-%d %H:%M}"


def derniere_h1_attendue_min(date_donnees):
    """(borne basse, borne haute) de la dernière heure H1 attendue (UTC) pour un jour de données."""
    fin = datetime(date_donnees.year, date_donnees.month, date_donnees.day, 23, tzinfo=UTC)
    wd = date_donnees.weekday()
    if wd <= 3:                                # lundi à jeudi : marché ouvert jusqu'à minuit
        return fin, fin
    vendredi = date_donnees - timedelta(days=(wd - 4))
    bas = datetime(vendredi.year, vendredi.month, vendredi.day, 20, tzinfo=UTC)
    return bas, fin                           # vendredi à dimanche : la fermeture du week-end suffit


class Controles:
    def __init__(self):
        self.lignes = []         # (nom, ok, détail)

    def ajouter(self, nom, ok, detail=""):
        self.lignes.append((nom, bool(ok), str(detail)))
        log(f"contrôle {nom} : {'OK' if ok else 'ECHEC'} {detail}")
        return bool(ok)

    @property
    def tous_ok(self):
        return all(ok for _, ok, _ in self.lignes)

    def echecs(self):
        return [f"{n} ({d})" if d else n for n, ok, d in self.lignes if not ok]

    def texte_entete(self):
        out = []
        for n, ok, d in self.lignes:
            out.append(f"# controle : {n} : {'OK' if ok else 'ECHEC'}" + (f" : {d}" if d else ""))
        return out


# --------------------------------------------------------------------------
# Lecture des fichiers de production
# --------------------------------------------------------------------------
def lire_status():
    chemin = os.path.join(RACINE, "data", "status.json")
    with open(chemin, encoding="utf-8") as f:
        return json.load(f)


def lire_entete_synthese():
    """Retourne le dictionnaire des lignes '# cle : valeur' de la synthèse quotidienne actuelle (ou {})."""
    if not os.path.exists(FICHIER):
        return {}
    d = {}
    with open(FICHIER, encoding="utf-8") as f:
        for ligne in f:
            if not ligne.startswith("#"):
                break
            m = re.match(r"#\s*([A-Za-z_]+)\s*:\s*(.*)$", ligne.strip())
            if m and m.group(1) not in d:
                d[m.group(1)] = m.group(2).strip()
            elif ligne.startswith("# observation quotidienne - statut_observation :"):
                d["statut_observation"] = ligne.split(":", 1)[1].strip()
    return d


def lire_version_programme():
    chemin = os.path.join(RACINE, "analyse_test.py")
    with open(chemin, encoding="utf-8") as f:
        for ligne in f:
            m = re.match(r'^VERSION\s*=\s*"([^"]*)"', ligne)
            if m:
                return m.group(1)
    return ""


def empreinte_attendue():
    """Empreinte de la version figée de analyse_test.py. Changer une règle ou un seuil change l'empreinte :
    le contrôleur refuse alors d'analyser, tant que cette valeur n'a pas été mise à jour sciemment."""
    return os.environ.get("OBS_EMPREINTE", EMPREINTE_ATTENDUE)


# --------------------------------------------------------------------------
# Contrôles avant l'analyse
# --------------------------------------------------------------------------
def controles_avant(c, now):
    """Retourne (statut dict ou None, date_des_donnees, gen_utc ou None)."""
    # 1. programme inchangé
    chemin_prog = os.path.join(RACINE, "analyse_test.py")
    if not os.path.exists(chemin_prog):
        c.ajouter("programme", False, "analyse_test.py introuvable")
    else:
        h = sha256_fichier(chemin_prog)
        att = empreinte_attendue()
        v = lire_version_programme()
        c.ajouter("programme_empreinte", att != "" and h == att,
                  f"sha256 {h[:12]}" + ("" if att and h == att else f" different de l'empreinte attendue {att[:12] or 'absente'}"))
        c.ajouter("programme_version", v == VERSION_ATTENDUE, f"version {v!r}, attendue {VERSION_ATTENDUE!r}")

    date_attendue = (now - timedelta(days=1)).date()
    # 2. statut de la production
    try:
        st = lire_status()
    except Exception as e:
        c.ajouter("production_statut", False, f"data/status.json illisible : {e}")
        return None, date_attendue, None
    ok_paires = st.get("pairs_ok") or []
    c.ajouter("production_statut",
              st.get("status") == "OK" and st.get("pairs_requested") == NB_PAIRES
              and len(ok_paires) == NB_PAIRES and not st.get("pairs_failed"),
              f"statut {st.get('status')!r}, {len(ok_paires)} paires OK sur {st.get('pairs_requested')}, "
              f"{len(st.get('pairs_failed') or {})} en échec")
    # 3. fraîcheur
    try:
        gen = datetime.strptime(st["generated_at_utc"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    except Exception as e:
        c.ajouter("production_fraicheur", False, f"generated_at_utc illisible : {e}")
        return st, date_attendue, None
    age_h = (now - gen).total_seconds() / 3600
    c.ajouter("production_fraicheur", gen.date() == now.date() and 0 <= age_h <= FRAICHEUR_MAX_H,
              f"données générées le {gen:%Y-%m-%d %H:%M:%S} UTC, âge {age_h:.1f} h, date du jour {now:%Y-%m-%d}")
    # 4. dernières bougies clôturées de chaque paire
    d1_att, h4_att = attendus_production(gen)
    lc = st.get("last_closed_candle") or {}
    bad = []
    for p in PAIRES:
        if lc.get(f"{p}_D1") != d1_att:
            bad.append(f"{p}_D1={lc.get(f'{p}_D1')}")
        if lc.get(f"{p}_H4") != h4_att:
            bad.append(f"{p}_H4={lc.get(f'{p}_H4')}")
    c.ajouter("production_dernieres_bougies", not bad,
              f"attendues D1 {d1_att}, H4 {h4_att}" + (f" ; écarts : {', '.join(bad[:6])}" if bad else ""))
    # 5. fichier forex_candles.csv
    ok_csv, detail = verifier_csv(gen, st)
    c.ajouter("production_csv", ok_csv, detail)
    return st, (gen - timedelta(days=1)).date() if gen.date() == now.date() else date_attendue, gen


def verifier_csv(gen, st):
    chemin = os.path.join(RACINE, "data", "forex_candles.csv")
    if not os.path.exists(chemin):
        return False, "data/forex_candles.csv absent"
    n_att = st.get("candles_per_series", 200)
    compte = {}
    gens = set()
    try:
        with open(chemin, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                compte[(r["pair"], r["timeframe"])] = compte.get((r["pair"], r["timeframe"]), 0) + 1
                gens.add(r["generated_utc"])
    except Exception as e:
        return False, f"lecture impossible : {e}"
    manque = [f"{p}_{tf}" for p in PAIRES for tf in ("H4", "D1") if compte.get((p, tf), 0) != n_att]
    gen_txt = f"{gen:%Y-%m-%dT%H:%M:%SZ}"
    if manque:
        return False, f"séries incomplètes (≠ {n_att} bougies) : {', '.join(manque[:6])}"
    if gens != {gen_txt}:
        return False, f"heures de génération du CSV {sorted(gens)[:3]} différentes de status.json {gen_txt}"
    return True, f"{len(PAIRES) * 2} séries de {n_att} bougies, générées {gen_txt}"


# --------------------------------------------------------------------------
# Lancement de l'analyse (sans réseau)
# --------------------------------------------------------------------------
def lancer_analyse(c):
    tmp = tempfile.mkdtemp(prefix="obs_analyse_")
    env = dict(os.environ)
    env.update({"AN_OUT_DIR": tmp, "HISTORY_DAYS": str(JOURS_HISTORIQUE), "PAIRS": "",
                "DETAIL_D1": "80", "DETAIL_H4": "150", "PYTHONDONTWRITEBYTECODE": "1"})
    # Aucun accès réseau : toute tentative de téléchargement échoue aussitôt (et fait échouer le contrôle).
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
        env[k] = "http://127.0.0.1:9"
    env["NO_PROXY"] = env["no_proxy"] = ""
    try:
        r = subprocess.run([sys.executable, "analyse_test.py"], cwd=RACINE, env=env, capture_output=True,
                           text=True, timeout=DELAI_ANALYSE_S)
        sortie = (r.stdout or "") + (r.stderr or "")
        code = r.returncode
    except subprocess.TimeoutExpired as e:
        c.ajouter("analyse_execution", False, f"délai de {DELAI_ANALYSE_S} s dépassé")
        return tmp, ""
    c.ajouter("analyse_execution", code == 0, f"code de sortie {code}")
    tentatives = re.findall(r"tentative \d+/\d+", sortie)
    c.ajouter("analyse_sans_telechargement", not tentatives,
              "aucune requête réseau" if not tentatives else f"{len(tentatives)} tentative(s) de téléchargement détectée(s)")
    return tmp, sortie


# --------------------------------------------------------------------------
# Contrôles après l'analyse
# --------------------------------------------------------------------------
def lire_synthese(chemin):
    entete, lignes_csv = [], []
    with open(chemin, encoding="utf-8", newline="") as f:
        for ligne in f:
            (entete if ligne.startswith("#") else lignes_csv).append(ligne)
    texte = "".join(lignes_csv)
    rows = list(csv.DictReader(io.StringIO(texte)))
    return entete, rows, texte


def controles_apres(c, tmp, date_donnees):
    chemin = os.path.join(tmp, "synthese_test.csv")
    if not os.path.exists(chemin):
        c.ajouter("synthese_presente", False, "synthese_test.csv non produit")
        return None
    entete, rows, texte = lire_synthese(chemin)
    c.ajouter("synthese_presente", True, f"{len(rows)} lignes")
    head = "\n".join(entete)
    m = re.search(r"paires analysees : (\d+) sur (\d+)", head)
    c.ajouter("synthese_28_paires", bool(m) and m.group(1) == m.group(2) == str(NB_PAIRES)
              and sorted(r["pair"] for r in rows) == sorted(PAIRES),
              f"{m.group(1) if m else '?'} sur {m.group(2) if m else '?'}")
    non = [r["pair"] for r in rows if (r.get("remarque") or "").startswith("NON_ANALYSE") or not r.get("statut")]
    c.ajouter("synthese_sans_non_analyse", not non, ("paires en échec : " + ", ".join(non)) if non else "")
    v = re.search(r"analyse_test\.py version (\S+ \(\d{4}-\d{2}-\d{2}\))", head)
    c.ajouter("synthese_version", bool(v) and v.group(1) == VERSION_ATTENDUE, f"{v.group(1) if v else '?'}")
    # dernière heure H1
    mh = re.search(r"derniere heure H1 \(la plus ancienne des paires\) : (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC", head)
    if mh:
        h1 = datetime.strptime(mh.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
        bas, haut = derniere_h1_attendue_min(date_donnees)
        c.ajouter("synthese_derniere_h1", bas <= h1 <= haut, f"{h1:%Y-%m-%d %H:%M} UTC, attendue entre {bas:%d/%m %H:%M} et {haut:%d/%m %H:%M}")
    else:
        c.ajouter("synthese_derniere_h1", False, "ligne d'en-tête absente")
    # dernières bougies D1 : identiques pour les 28 paires et du dernier jour ouvré des données
    d1 = {r.get("derniere_bougie_d1", "") for r in rows}
    d1_att = date_donnees
    while d1_att.weekday() >= 5:
        d1_att -= timedelta(days=1)
    ok_d1 = False
    if len(d1) == 1 and list(d1)[0]:
        dd = datetime.strptime(list(d1)[0], "%Y-%m-%d").date()
        ok_d1 = d1_att - timedelta(days=3) <= dd <= date_donnees      # tolère un jour férié (bougie non réelle)
    c.ajouter("synthese_derniere_d1", ok_d1, f"valeurs {sorted(d1)}, attendue {d1_att:%Y-%m-%d} (ou un jour férié avant)")
    return {"entete": entete, "rows": rows, "texte": texte, "chemin": chemin}


# --------------------------------------------------------------------------
# Concordance avec data/forex_candles.csv
# --------------------------------------------------------------------------
def concordance(c, gen):
    """Compare chaque bougie H4 et D1 du CSV de production à une reconstruction indépendante depuis les H1.

    Les deux conventions horaires (production : New York + 7 h ; analyse : New York + 5 h) sont respectées :
    chaque bougie du CSV est identifiée par son heure serveur de production, et la reconstruction regroupe
    les H1 du cache dans exactement le même intervalle. Tolérance : demi-unité de la dernière décimale.
    """
    sys.path.insert(0, RACINE)
    import bollinger_check as bc
    import fetch_forex as ff

    chemin = os.path.join(RACINE, "data", "forex_candles.csv")
    prod = {}
    with open(chemin, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            prod.setdefault((r["pair"], r["timeframe"]), {})[f"{r['date']} {r['time']}"] = r
    minuit = gen.replace(hour=0, minute=0, second=0, microsecond=0)
    now_srv = ff.to_server(gen)
    ecarts, comptes, ignores = [], 0, 0
    for p in PAIRES:
        try:
            h1 = bc.load_h1(p, minuit, minuit - timedelta(days=JOURS_HISTORIQUE))
        except Exception as e:
            ecarts.append(f"{p}: H1 illisible ({str(e)[:60]})")
            continue
        dec = ff.decimals(p)
        tol = 0.5 * 10 ** (-dec) + 1e-9
        for tf, heures in (("H4", 4), ("D1", 24)):
            seaux = {}
            for x in h1:
                s = ff.to_server(x["utc"])
                if s.weekday() >= 5:
                    continue
                seaux.setdefault(ff.bucket_start(s.replace(minute=0, second=0, microsecond=0), heures), []).append((s, x))
            lignes = prod.get((p, tf), {})
            cles_csv = sorted(lignes)
            if not cles_csv:
                ecarts.append(f"{p} {tf}: aucune bougie dans le CSV")
                continue
            premiere = datetime.strptime(cles_csv[0], "%Y-%m-%d %H:%M")
            derniere = datetime.strptime(cles_csv[-1], "%Y-%m-%d %H:%M")
            for cle, r in lignes.items():
                debut = datetime.strptime(cle, "%Y-%m-%d %H:%M")
                if int(r.get("alt_h1") or 0) > 0:
                    ignores += 1             # bougie complétée par le complément H1 récent (absent du cache)
                    continue
                membres = sorted(seaux.get(debut, []), key=lambda t: t[0])
                if not membres:
                    ecarts.append(f"{p} {tf} {cle}: aucune H1 dans le cache")
                    continue
                rows = [x for _, x in membres]
                calc = {"open": rows[0]["open"], "high": max(x["high"] for x in rows),
                        "low": min(x["low"] for x in rows), "close": rows[-1]["close"]}
                comptes += 1
                for champ in ("open", "high", "low", "close"):
                    if abs(float(r[champ]) - calc[champ]) > tol:
                        ecarts.append(f"{p} {tf} {cle} {champ}: CSV {r[champ]} / H1 {calc[champ]:.{dec}f}")
                        break
            # bougies reconstruites, closes selon la production, mais absentes du CSV
            for debut in sorted(seaux):
                if debut < premiere or debut > derniere or debut + timedelta(hours=heures) > now_srv:
                    continue
                if f"{debut:%Y-%m-%d %H:%M}" not in lignes:
                    ecarts.append(f"{p} {tf} {debut:%Y-%m-%d %H:%M}: absente du CSV")
    c.ajouter("concordance_production", not ecarts,
              f"{comptes} bougies H4 et D1 comparées" + (f", {ignores} ignorées (complément récent)" if ignores else "")
              + (f" ; {len(ecarts)} écart(s) : " + " | ".join(ecarts[:5]) if ecarts else ", 0 écart"))


# --------------------------------------------------------------------------
# Publication des fichiers
# --------------------------------------------------------------------------
def colonnes():
    sys.path.insert(0, RACINE)
    try:
        import analyse_test as A
        return list(A.COLONNES)
    except Exception:
        return ["pair", "statut", "remarque"]


def publier(statut, raison, c, now, declencheur, date_donnees, st, gen, prog_sha, corps=None):
    stamp = f"{now:%Y-%m-%d %H:%M:%S}"
    en = [f"# observation quotidienne - statut_observation : {statut}",
          f"# date_des_donnees : {date_donnees:%Y-%m-%d} (dernier jour complet, UTC)",
          f"# genere_utc : {stamp}",
          f"# declencheur : {declencheur}",
          f"# production_generee_utc : {gen:%Y-%m-%d %H:%M:%S}" if gen else "# production_generee_utc : inconnue",
          f"# production_statut : {st.get('status') if st else 'inconnu'}",
          f"# programme : analyse_test.py version {lire_version_programme() or 'inconnue'} ; sha256 {prog_sha}",
          f"# controleur : controle_observation.py version {VERSION_PROGRAMME}",
          "# lecture : verifier d'abord statut_observation, puis date_des_donnees (= la veille, en UTC) et genere_utc ; "
          "une valeur differente signifie que la synthese n'est pas celle du jour"]
    if raison:
        en.append(f"# raison : {raison}")
    en += c.texte_entete()
    if statut == "OK" and corps is not None:
        texte = "\n".join(en) + "\n" + "".join(corps["entete"]) + corps["texte"]
    else:
        texte = "\n".join(en) + "\n" + ",".join(colonnes()) + "\n"
    ctrl = "\n".join([f"statut_observation : {statut}", f"genere_utc : {stamp}", f"date_des_donnees : {date_donnees:%Y-%m-%d}",
                      f"declencheur : {declencheur}", f"raison : {raison or '-'}", ""] + c.texte_entete()) + "\n"
    nom = f"{date_donnees:%Y-%m-%d}_{now:%H%M%S}_{statut}"
    ecrire_archive(f"synthese_{nom}.csv", texte)
    ecrire_archive(f"controle_{nom}.txt", ctrl)
    ecrire_atomique(FICHIER, texte)
    ecrire_atomique(CONTROLE, ctrl)
    log(f"synthèse quotidienne écrite : statut {statut}" + (f" ({raison})" if raison else ""))


def synthese_deja_valide(date_donnees, gen):
    e = lire_entete_synthese()
    if e.get("statut_observation") != "OK":
        return False
    if e.get("date_des_donnees", "")[:10] != f"{date_donnees:%Y-%m-%d}":
        return False
    pg = e.get("production_generee_utc", "")
    try:
        pg = datetime.strptime(pg, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    except Exception:
        return False
    sha = sha256_fichier(os.path.join(RACINE, "analyse_test.py"))
    return gen is not None and pg >= gen and sha in e.get("programme", "")


# --------------------------------------------------------------------------
# Programme principal
# --------------------------------------------------------------------------
def principal():
    now = maintenant()
    decl = os.environ.get("OBS_DECLENCHEUR", "workflow_dispatch")
    concl = os.environ.get("OBS_CONCLUSION", "").strip()
    simuler = os.environ.get("OBS_SIMULER", "").strip().lower() in ("oui", "true", "1")
    c = Controles()
    date_donnees = (now - timedelta(days=1)).date()
    st, gen = None, None
    prog_sha = sha256_fichier(os.path.join(RACINE, "analyse_test.py")) if os.path.exists(os.path.join(RACINE, "analyse_test.py")) else "inconnu"
    log(f"observation quotidienne {VERSION_PROGRAMME} ; déclencheur {decl} ; maintenant {now:%Y-%m-%d %H:%M:%S} UTC")

    if simuler:
        c.ajouter("simulation", False, "échec simulé à la demande")
        publier("NON_ANALYSE", "échec simulé (essai)", c, now, decl + "+simulation", date_donnees, None, None, prog_sha)
        return 0
    if decl == "workflow_run" and concl != "success":
        c.ajouter("production_conclusion", False, f"le workflow de production s'est terminé par : {concl or 'inconnu'}")
        publier("NON_ANALYSE", f"production non réussie ({concl or 'inconnue'})", c, now, decl, date_donnees, None, None, prog_sha)
        return 0

    st, date_donnees, gen = controles_avant(c, now)
    if not c.tous_ok:
        publier("NON_ANALYSE", "contrôle préalable échoué : " + " ; ".join(c.echecs()), c, now, decl, date_donnees, st, gen, prog_sha)
        return 0
    if decl == "schedule" and synthese_deja_valide(date_donnees, gen):
        log("vérification de secours : la synthèse du jour est déjà valide, rien à faire")
        return 0

    tmp, sortie = lancer_analyse(c)
    corps = controles_apres(c, tmp, date_donnees) if c.tous_ok else None
    if corps is not None and c.tous_ok:
        concordance(c, gen)
    if not c.tous_ok or corps is None:
        publier("NON_ANALYSE", "contrôle échoué : " + " ; ".join(c.echecs()), c, now, decl, date_donnees, st, gen, prog_sha)
        return 0
    publier("OK", "", c, now, decl, date_donnees, st, gen, prog_sha, corps)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(principal())
    except Exception as exc:                       # erreur imprévue : on écrit tout de même un statut explicite
        log(f"ERREUR INTERNE : {type(exc).__name__}: {exc}")
        try:
            now = maintenant()
            c = Controles()
            c.ajouter("erreur_interne", False, f"{type(exc).__name__}: {exc}"[:200])
            publier("NON_ANALYSE", "erreur interne du contrôleur", c, now,
                    os.environ.get("OBS_DECLENCHEUR", "inconnu"), (now - timedelta(days=1)).date(), None, None, "inconnu")
        except Exception as exc2:
            log(f"impossible d'écrire le statut : {exc2}")
            sys.exit(1)
        sys.exit(0)
