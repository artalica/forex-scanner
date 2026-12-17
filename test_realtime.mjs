// =============================================================================
// TEST INDÉPENDANT - bougies H1 "temps réel" de Dukascopy via dukascopy-node
//
// Ce test ne modifie RIEN du programme principal (fetch_forex.py) ni des dossiers
// data/. Il écrit uniquement dans le dossier test_realtime/.
//
// Il vérifie, pour la journée en cours (et la veille, pour comparer) :
//   1. que getRealTimeRates répond (sinon : nature exacte de l'erreur) ;
//   2. l'unité des timestamps (secondes ou millisecondes) ;
//   3. que la bougie de l'heure en cours est bien repérée et EXCLUE ;
//   4. l'absence de trous sur les heures où le marché est ouvert ;
//   5. la FRAÎCHEUR : la dernière bougie clôturée doit être exactement l'attendue ;
//   6. la cohérence OHLC (prix, doublons, alignement horaire) ;
//   7. la concordance avec les M1 de la veille ET du jour, avec le détail de chaque écart ;
//   8. la concordance avec les bougies H4 déjà présentes dans data/forex_candles.csv
//      (données du programme principal, source historique).
//
// Prix BID uniquement. Lecture seule : aucune clé, aucun compte, aucun ordre.
// wafMode = "off" : le test NE contourne PAS le défi anti-robot de Dukascopy ;
// s'il est déclenché, il est simplement signalé dans le rapport.
// =============================================================================
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const VERSION = 'test_realtime 1.2 (2026-12-17)';
const OUT = 'test_realtime';
const HOUR = 3600e3;
const DAY = 24 * HOUR;
const INSTRUMENTS = (process.env.INSTRUMENTS || 'eurusd')
  .split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);

fs.mkdirSync(OUT, { recursive: true });
const logLines = [];
function log(msg) {
  const line = `${new Date().toISOString().slice(11, 19)} ${msg}`;
  logLines.push(line);
  console.log(line);
}
const iso = (ms) => new Date(ms).toISOString().replace('.000Z', 'Z');
const isoShort = (ms) => iso(ms).slice(5, 16).replace('T', ' ');

// ---------------------------------------------------------------- calendrier
// Marché fermé du vendredi 17h au dimanche 17h, heure de New York.
const nyFmt = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York', weekday: 'short', hour: '2-digit', hourCycle: 'h23',
});
function marketOpen(ms) {
  const p = Object.fromEntries(nyFmt.formatToParts(new Date(ms)).map((x) => [x.type, x.value]));
  const hr = parseInt(p.hour, 10);
  return !((p.weekday === 'Fri' && hr >= 17) || p.weekday === 'Sat' || (p.weekday === 'Sun' && hr < 17));
}

// ------------------------------------------------------------------- outils
function normalize(rows) {
  return rows.map((r) => {
    const a = Array.isArray(r)
      ? { timestamp: r[0], open: r[1], high: r[2], low: r[3], close: r[4], volume: r[5] }
      : r;
    return {
      ts: Number(a.timestamp), open: Number(a.open), high: Number(a.high),
      low: Number(a.low), close: Number(a.close),
      volume: a.volume === undefined ? NaN : Number(a.volume),
    };
  });
}
const isFiller = (c) => c.volume === 0 && c.open === c.high && c.high === c.low && c.low === c.close;

function toMs(arr) {
  const seconds = arr.length > 0 && arr.every((c) => c.ts < 1e11);
  if (seconds) arr.forEach((c) => { c.ts *= 1000; });
  return seconds ? 'secondes' : 'millisecondes';
}

function describeError(e) {
  if (e && e.validationErrors) return `configuration refusée : ${JSON.stringify(e.validationErrors)}`;
  const bits = [e && e.name, e && e.code, e && e.status && `HTTP ${e.status}`, e && e.message].filter(Boolean);
  let txt = bits.join(' | ') || String(e);
  if (e && (e.code === 'DUKASCOPY_WAF_CHALLENGE' || e.code === 'DUKASCOPY_WAF_TOKEN')) {
    txt += ' -> défi anti-robot de Dukascopy ; le test ne le contourne volontairement pas (wafMode=off)';
  }
  if (e && e.url) txt += ` | ${e.url}`;
  return txt;
}

function aggregateM1(m1) {
  const groups = new Map();
  for (const c of m1) {
    if (isFiller(c)) continue;
    const h = Math.floor(c.ts / HOUR) * HOUR;
    if (!groups.has(h)) groups.set(h, []);
    groups.get(h).push(c);
  }
  const out = new Map();
  for (const [h, rows] of groups) {
    rows.sort((a, b) => a.ts - b.ts);
    out.set(h, {
      ts: h, open: rows[0].open, close: rows[rows.length - 1].close,
      high: Math.max(...rows.map((r) => r.high)), low: Math.min(...rows.map((r) => r.low)),
      volume: rows.reduce((s, r) => s + (r.volume || 0), 0), n: rows.length,
    });
  }
  return out;
}

const maxDiff = (a, b) => Math.max(
  Math.abs(a.open - b.open), Math.abs(a.high - b.high), Math.abs(a.low - b.low), Math.abs(a.close - b.close));

function parseCsv(file) {
  const [head, ...rows] = fs.readFileSync(file, 'utf8').trim().split(/\r?\n/);
  const cols = head.split(',');
  return rows.map((r) => Object.fromEntries(r.split(',').map((v, i) => [cols[i], v])));
}

// ------------------------------------------------------------------ le test
async function testInstrument(lib, instrument) {
  const R = { instrument, ok: true, checks: {}, warnings: [], numbers: {} };
  const pass = (k, msg) => { R.checks[k] = { ok: true, msg }; log(`OK     ${k} : ${msg}`); };
  const fail = (k, msg) => { R.checks[k] = { ok: false, msg }; R.ok = false; log(`ECHEC  ${k} : ${msg}`); };
  const warn = (msg) => { R.warnings.push(msg); log(`AVERT. ${msg}`); };
  const dec = instrument.includes('jpy') ? 3 : 5;
  const tol = 2 * 10 ** -dec;

  const tCall = Date.now();
  const hourNow = Math.floor(tCall / HOUR) * HOUR;
  const dayStart = Math.floor(tCall / DAY) * DAY;
  const from = dayStart - DAY; // veille 00:00 UTC
  log(`--- ${instrument.toUpperCase()} : appel à ${iso(tCall)} ; fenêtre demandée depuis ${iso(from)}`);

  // 1) appel -----------------------------------------------------------------
  let raw;
  try {
    raw = await lib.getRealTimeRates({
      instrument, timeframe: 'h1', priceType: 'bid', format: 'json', volumes: true,
      dates: { from: new Date(from) }, wafMode: 'off', requestIntervalMs: 300,
    });
  } catch (e) {
    fail('appel_api', describeError(e));
    return R;
  }
  fs.writeFileSync(path.join(OUT, `realtime_raw_${instrument}.json`), JSON.stringify(raw, null, 1));
  const arr = normalize(raw);
  if (arr.length === 0) { fail('appel_api', 'réponse vide (aucune bougie)'); return R; }
  pass('appel_api', `${arr.length} bougies reçues`);

  // 2) unité des timestamps ----------------------------------------------------
  const rawFirst = arr[0].ts;
  const unit = toMs(arr);
  arr.sort((a, b) => a.ts - b.ts);
  pass('unite_timestamp', `${unit} (premier timestamp brut : ${rawFirst})`);
  R.numbers.timestamp_unit = unit;

  // 6) intégrité de base ----------------------------------------------------------
  const seen = new Set(); let dups = 0; let misaligned = 0; let badOhlc = 0;
  for (const c of arr) {
    if (seen.has(c.ts)) dups++; seen.add(c.ts);
    if (c.ts % HOUR !== 0) misaligned++;
    const v = [c.open, c.high, c.low, c.close];
    if (v.some((x) => !(x > 0)) || c.high < Math.max(c.open, c.close, c.low) || c.low > Math.min(c.open, c.close, c.high)) badOhlc++;
  }
  if (dups || misaligned || badOhlc) {
    fail('integrite', `${dups} doublon(s), ${misaligned} timestamp(s) non alignés sur l'heure, ${badOhlc} bougie(s) OHLC incohérente(s)`);
  } else {
    pass('integrite', 'pas de doublon, timestamps alignés sur l\'heure, OHLC cohérent');
  }
  let jumps = 0;
  for (let i = 1; i < arr.length; i++) if (Math.abs(arr[i].open - arr[i - 1].close) / arr[i - 1].close > 0.01) jumps++;
  if (jumps) warn(`${jumps} écart(s) > 1 % entre deux bougies consécutives (mouvement réel ou erreur d'échelle ?)`);

  // 3) bougie en cours ---------------------------------------------------------------
  const future = arr.filter((c) => c.ts > tCall);
  const inProgress = arr.filter((c) => c.ts <= tCall && c.ts + HOUR > tCall);
  const closed = arr.filter((c) => c.ts + HOUR <= tCall);
  if (future.length) fail('bougie_en_cours', `${future.length} bougie(s) datée(s) dans le futur : ${future.map((c) => isoShort(c.ts)).join(', ')}`);
  else if (inProgress.length > 1) fail('bougie_en_cours', `${inProgress.length} bougies non clôturées : ${inProgress.map((c) => isoShort(c.ts)).join(', ')}`);
  else pass('bougie_en_cours', inProgress.length === 1
    ? `bougie de ${isoShort(inProgress[0].ts)} UTC non clôturée, détectée et EXCLUE`
    : 'aucune bougie non clôturée dans la réponse (heure en cours absente ou marché fermé)');
  R.numbers.in_progress_excluded = inProgress.length;

  // remplissage éventuel et bougies réelles -----------------------------------------
  const real = closed.filter((c) => !isFiller(c));
  R.numbers.filler_closed = closed.length - real.length;
  const byTs = new Map(real.map((c) => [c.ts, c]));

  // 4) trous -----------------------------------------------------------------------------
  const missing = []; let onClosedMarket = 0;
  for (let h = from; h < hourNow; h += HOUR) {
    if (marketOpen(h) && !byTs.has(h)) missing.push(h);
    if (!marketOpen(h) && byTs.has(h)) onClosedMarket++;
  }
  if (onClosedMarket) warn(`${onClosedMarket} bougie(s) réelle(s) sur une heure de marché fermé (selon New York 17h)`);
  if (missing.length) fail('trous', `${missing.length} heure(s) de marché ouvert absente(s) : ${missing.slice(0, 8).map(isoShort).join(', ')}${missing.length > 8 ? ' ...' : ''} (UTC)`);
  else pass('trous', `aucune heure manquante entre ${isoShort(from)} et ${isoShort(hourNow - HOUR)} UTC`);

  // 5) fraîcheur ---------------------------------------------------------------------------
  let expectedLast = hourNow - HOUR;
  while (!marketOpen(expectedLast)) expectedLast -= HOUR;
  const foundLast = real.length ? real[real.length - 1].ts : null;
  if (foundLast === null) fail('fraicheur', 'aucune bougie clôturée exploitable');
  else if (foundLast === expectedLast) pass('fraicheur', `dernière bougie clôturée = ${isoShort(foundLast)} UTC, exactement l'attendue`);
  else fail('fraicheur', `dernière bougie clôturée attendue ${isoShort(expectedLast)} UTC, trouvée ${isoShort(foundLast)} UTC (retard ${((expectedLast - foundLast) / HOUR).toFixed(0)} h)`);
  const today = real.filter((c) => c.ts >= dayStart);
  R.numbers.closed_today = today.length;
  log(`       bougies H1 clôturées aujourd'hui (UTC) : ${today.length}${today.length ? ` (de ${isoShort(today[0].ts)} à ${isoShort(today[today.length - 1].ts)})` : ''}`);

  // fichier de sortie -------------------------------------------------------------------------
  const csv = ['pair,timeframe,utc_datetime,open,high,low,close,volume,source']
    .concat(real.map((c) => [instrument.toUpperCase(), 'H1', iso(c.ts), c.open.toFixed(dec), c.high.toFixed(dec),
      c.low.toFixed(dec), c.close.toFixed(dec), c.volume, 'dukascopy-node realtime'].join(',')));
  fs.writeFileSync(path.join(OUT, `realtime_h1_${instrument}.csv`), csv.join('\n') + '\n');

  // 7) concordance avec les M1 (veille, puis journée en cours) -----------------------------------
  const details = [];
  function compareWithM1(key, label, m1, lo, hi) {
    toMs(m1);
    const agg = aggregateM1(m1);
    let compared = 0; let equal = 0; let worst = 0; let worstH = null;
    const onlyRt = []; const onlyM1 = [];
    for (const [h, c] of agg) {
      if (h < lo || h >= hi) continue;
      const r = byTs.get(h);
      if (!r) { onlyM1.push(h); continue; }
      compared++;
      const d = maxDiff(r, c);
      if (d <= tol) equal++;
      else {
        const f = (x) => `O${x.open.toFixed(dec)} H${x.high.toFixed(dec)} L${x.low.toFixed(dec)} C${x.close.toFixed(dec)}`;
        const fields = ['open', 'high', 'low', 'close'].filter((k) => Math.abs(r[k] - c[k]) > tol)
          .map((k) => `${k} (${(Math.abs(r[k] - c[k]) * 10 ** (dec - 1)).toFixed(1)} pip)`);
        log(`       ${label} ${isoShort(h)} UTC : temps réel ${f(r)} | M1 ${f(c)} (${c.n} minutes) | écart sur : ${fields.join(', ')}`);
        details.push({ source: label, hour_utc: iso(h), realtime: r, from_m1: c, fields });
      }
      if (d > worst) { worst = d; worstH = h; }
    }
    for (const h of byTs.keys()) if (h >= lo && h < hi && !agg.has(h)) onlyRt.push(h);
    R.numbers[`${key}_compared`] = compared; R.numbers[`${key}_equal`] = equal; R.numbers[`${key}_max_diff`] = worst;
    const tail = `écart max ${(worst * 10 ** (dec - 1)).toFixed(2)} pip${worstH ? ` à ${isoShort(worstH)}` : ''} ; seulement en temps réel : ${onlyRt.length} ; seulement en M1 : ${onlyM1.length}`;
    if (compared === 0) fail(key, `aucune heure comparable (M1 reçues : ${m1.length})`);
    else if (equal === compared && onlyRt.length === 0 && onlyM1.length === 0) pass(key, `${compared} heures identiques (${label})`);
    else fail(key, `${equal}/${compared} heures identiques (${label}) ; ${tail}`);
  }
  try {
    const m1raw = await lib.getHistoricalRates({
      instrument, timeframe: 'm1', priceType: 'bid', format: 'json', volumes: true,
      dates: { from: new Date(from), to: new Date(dayStart) }, wafMode: 'off', requestIntervalMs: 300,
    });
    compareWithM1('concordance_m1', 'veille', normalize(m1raw), from, dayStart);
  } catch (e) {
    warn(`comparaison avec les M1 de la veille impossible : ${describeError(e)}`);
  }
  try {
    const m1rt = await lib.getRealTimeRates({
      instrument, timeframe: 'm1', priceType: 'bid', format: 'json', volumes: true,
      dates: { from: new Date(dayStart) }, wafMode: 'off', requestIntervalMs: 300,
    });
    const m1t = normalize(m1rt);
    log(`       M1 temps réel du jour : ${m1t.length} minutes reçues`);
    if (m1t.length === 0) warn('M1 du jour : réponse vide, comparaison avec les H1 du jour ignorée');
    else compareWithM1('concordance_m1_jour', 'jour', m1t, dayStart, hourNow);
  } catch (e) {
    warn(`M1 temps réel du jour impossibles : ${describeError(e)}`);
  }
  fs.writeFileSync(path.join(OUT, 'm1_vs_h1_differences.json'), JSON.stringify(details, null, 2));

  // 8) concordance avec le CSV H4 du programme principal ------------------------------------------------
  const csvFile = path.join('data', 'forex_candles.csv');
  if (!fs.existsSync(csvFile)) {
    warn('data/forex_candles.csv absent : comparaison avec les H4 du programme principal ignorée');
  } else {
    const rows = parseCsv(csvFile).filter((r) => r.pair === instrument.toUpperCase() && r.timeframe === 'H4');
    let compared = 0; let equal = 0; let incomplete = 0; let worst = 0; let worstAt = null;
    for (const r of rows) {
      const t0 = Date.parse(r.utc_datetime);
      if (!(t0 >= from && t0 + 4 * HOUR <= dayStart + 0)) continue;
      const parts = [0, 1, 2, 3].map((i) => byTs.get(t0 + i * HOUR));
      if (parts.some((p) => !p)) { incomplete++; continue; }
      const a = {
        open: parts[0].open, close: parts[3].close,
        high: Math.max(...parts.map((p) => p.high)), low: Math.min(...parts.map((p) => p.low)),
      };
      const ref = { open: +r.open, high: +r.high, low: +r.low, close: +r.close };
      const d = maxDiff(a, ref);
      compared++; if (d <= tol) equal++;
      if (d > worst) { worst = d; worstAt = t0; }
    }
    R.numbers.csv_h4_compared = compared; R.numbers.csv_h4_equal = equal;
    if (compared === 0) warn(`aucune bougie H4 du CSV principal comparable dans la fenêtre (${incomplete} incomplète(s))`);
    else if (equal === compared) pass('concordance_csv_h4', `${compared} bougies H4 du programme principal reconstituées à l'identique depuis les H1 temps réel`);
    else fail('concordance_csv_h4', `${equal}/${compared} bougies H4 identiques ; écart max ${worst.toFixed(dec + 1)}${worstAt ? ` pour la H4 de ${isoShort(worstAt)} UTC` : ''}`);
  }
  // 9) mois complets du cache : enregistrés pour compare_sources.py --------------------------------------------
  // Pour chaque mois déjà présent dans data/cache/<PAIRE>/ (programme principal), on télécharge le même
  // mois chez dukascopy-node ; la comparaison heure par heure est faite par compare_sources.py.
  try {
    const cdir = path.join('data', 'cache', instrument.toUpperCase());
    const months = fs.existsSync(cdir)
      ? fs.readdirSync(cdir).filter((f) => /^\d{4}-\d{2}\.bi5$/.test(f)).map((f) => f.slice(0, 7)).sort() : [];
    const maxMonths = parseInt(process.env.MONTHS_MAX || '4', 10);
    const chosen = months.slice(-maxMonths);
    if (chosen.length === 0) warn('aucun mois dans data/cache : comparaison mensuelle des sources ignorée');
    for (const ym of chosen) {
      const y = parseInt(ym.slice(0, 4), 10); const m = parseInt(ym.slice(5, 7), 10);
      const a = Date.UTC(y, m - 1, 1); const b = Date.UTC(y, m, 1);
      const rows = await lib.getHistoricalRates({
        instrument, timeframe: 'h1', priceType: 'bid', format: 'json', volumes: true,
        dates: { from: new Date(a), to: new Date(b) }, wafMode: 'off', requestIntervalMs: 300,
      });
      fs.writeFileSync(path.join(OUT, `month_${instrument}_${ym}.json`), JSON.stringify(rows));
      log(`       mois ${ym} : ${rows.length} bougies H1 enregistrées pour la comparaison avec le cache`);
    }
  } catch (e) {
    warn(`téléchargement des mois complets impossible : ${describeError(e)}`);
  }
  return R;
}

// --------------------------------------------------------------------- main
async function main() {
  log(`Programme ${VERSION}`);
  log(`Node ${process.version} ; instruments : ${INSTRUMENTS.join(', ')}`);
  const spec = process.env.DUKA_LIB ? pathToFileURL(path.resolve(process.env.DUKA_LIB)).href : 'dukascopy-node';
  let lib;
  try { lib = await import(spec); } catch (e) {
    log(`ECHEC  import de dukascopy-node : ${e.message}`);
    finish([{ instrument: '-', ok: false, checks: { import: { ok: false, msg: e.message } }, warnings: [], numbers: {} }]);
    return;
  }
  try {
    const pj = JSON.parse(fs.readFileSync(path.join('node_modules', 'dukascopy-node', 'package.json'), 'utf8'));
    log(`dukascopy-node version ${pj.version}`);
  } catch { log('dukascopy-node : version non lisible'); }
  if (typeof lib.getRealTimeRates !== 'function') {
    log(`ECHEC  getRealTimeRates absente. Exports : ${Object.keys(lib).join(', ')}`);
    finish([{ instrument: '-', ok: false, checks: { import: { ok: false, msg: 'getRealTimeRates absente' } }, warnings: [], numbers: {} }]);
    return;
  }
  const results = [];
  for (const ins of INSTRUMENTS) {
    try { results.push(await testInstrument(lib, ins)); }
    catch (e) { log(`ECHEC  erreur inattendue (${ins}) : ${e && e.stack || e}`); results.push({ instrument: ins, ok: false, checks: { inattendu: { ok: false, msg: String(e) } }, warnings: [], numbers: {} }); }
  }
  finish(results);
}

function finish(results) {
  const allOk = results.every((r) => r.ok);
  const report = { version: VERSION, generated_utc: iso(Date.now()), verdict: allOk ? 'OK' : 'ECHEC', results };
  fs.writeFileSync(path.join(OUT, 'report.json'), JSON.stringify(report, null, 2));
  fs.writeFileSync(path.join(OUT, 'test_log.txt'), logLines.join('\n') + '\n');
  const md = [`## Test getRealTimeRates - ${allOk ? 'OK' : 'ÉCHEC'}`, '', `Version du test : ${VERSION}`, ''];
  for (const r of results) {
    md.push(`### ${r.instrument.toUpperCase()}`, '');
    for (const [k, v] of Object.entries(r.checks)) md.push(`- ${v.ok ? '✅' : '❌'} **${k}** : ${v.msg}`);
    for (const w of r.warnings) md.push(`- ⚠️ ${w}`);
    md.push('');
  }
  fs.writeFileSync(path.join(OUT, 'summary.md'), md.join('\n'));
  if (process.env.GITHUB_STEP_SUMMARY) fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, md.join('\n') + '\n');
  log(`VERDICT : ${report.verdict}`);
  process.exitCode = allOk ? 0 : 1;
}

main().catch((e) => { log(`ECHEC  ${e && e.stack || e}`); finish([{ instrument: '-', ok: false, checks: { fatal: { ok: false, msg: String(e) } }, warnings: [], numbers: {} }]); });
