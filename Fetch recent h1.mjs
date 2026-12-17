// =============================================================================
// COMPLÉMENT H1 des heures récentes (dukascopy-node, prix Bid, lecture seule)
//
// Écrit recent_h1/<PAIRE>.json (les bougies H1 des dernières 72 heures, bougie de l'heure
// en cours exclue) et recent_h1/_status.json (réussite ou erreur pour chaque paire).
// Ne modifie rien d'autre. Ne contourne PAS la protection anti-robot de Dukascopy
// (wafMode = "off") : si elle se déclenche, la paire est signalée en erreur et le
// programme principal continue sans complément.
//
// Le code de sortie est toujours 0 : un échec ici ne doit jamais bloquer le programme
// principal, qui applique de toute façon ses propres contrôles de fraîcheur.
//
// Variables : PAIRS = "ALL" ou liste (ex. EURUSD,GBPUSD) ; DUKA_LIB = chemin d'une
// bibliothèque de remplacement (tests uniquement).
// =============================================================================
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const VERSION = 'fetch_recent_h1 1.0 (2026-12-17)';
const OUT = process.env.RECENT_DIR || 'recent_h1';
const HOUR = 3600e3;
const WINDOW_HOURS = 72;
const ALL_PAIRS = [
  'EURUSD', 'EURGBP', 'EURJPY', 'EURCHF', 'EURCAD', 'EURAUD', 'EURNZD',
  'GBPUSD', 'GBPJPY', 'GBPCHF', 'GBPCAD', 'GBPAUD', 'GBPNZD',
  'USDJPY', 'USDCHF', 'USDCAD',
  'AUDUSD', 'AUDJPY', 'AUDCHF', 'AUDCAD', 'AUDNZD',
  'NZDUSD', 'NZDJPY', 'NZDCHF', 'NZDCAD',
  'CADJPY', 'CADCHF',
  'CHFJPY',
];

const spec = (process.env.PAIRS || 'ALL').trim().toUpperCase();
const pairs = (spec === '' || spec === 'ALL' ? ALL_PAIRS : spec.split(',').map((s) => s.trim()).filter(Boolean));
const log = (m) => console.log(`${new Date().toISOString().slice(11, 19)} ${m}`);

function describeError(e) {
  if (e && e.validationErrors) return `configuration refusée : ${JSON.stringify(e.validationErrors)}`;
  const bits = [e && e.name, e && e.code, e && e.status && `HTTP ${e.status}`, e && e.message].filter(Boolean);
  let txt = bits.join(' | ') || String(e);
  if (e && (e.code === 'DUKASCOPY_WAF_CHALLENGE' || e.code === 'DUKASCOPY_WAF_TOKEN')) {
    txt += ' (défi anti-robot de Dukascopy, volontairement non contourné)';
  }
  return txt;
}

fs.rmSync(OUT, { recursive: true, force: true });
fs.mkdirSync(OUT, { recursive: true });
const status = { version: VERSION, generated_utc: new Date().toISOString(), pairs: {} };

try {
  log(`Programme ${VERSION} ; ${pairs.length} paire(s)`);
  const spec2 = process.env.DUKA_LIB ? pathToFileURL(path.resolve(process.env.DUKA_LIB)).href : 'dukascopy-node';
  const lib = await import(spec2);
  if (typeof lib.getRealTimeRates !== 'function') throw new Error('getRealTimeRates absente de la bibliothèque');
  const now = Date.now();
  const from = Math.floor((now - WINDOW_HOURS * HOUR) / HOUR) * HOUR;
  for (const pair of pairs) {
    try {
      const rows = await lib.getRealTimeRates({
        instrument: pair.toLowerCase(), timeframe: 'h1', priceType: 'bid', format: 'json', volumes: true,
        dates: { from: new Date(from) }, wafMode: 'off', requestIntervalMs: 400,
      });
      const closed = rows.filter((r) => {
        const ts = Number(r.timestamp);
        const ms = ts < 1e11 ? ts * 1000 : ts;
        return ms + HOUR <= now;                         // bougie de l'heure en cours exclue
      });
      fs.writeFileSync(path.join(OUT, `${pair}.json`), JSON.stringify(closed));
      status.pairs[pair] = { ok: true, received: rows.length, kept_closed: closed.length };
      log(`${pair} : ${rows.length} bougie(s) reçue(s), ${closed.length} clôturée(s) conservée(s)`);
    } catch (e) {
      status.pairs[pair] = { ok: false, error: describeError(e) };
      log(`${pair} : ECHEC - ${describeError(e)}`);
      console.log(`::warning::Complément H1 ${pair} : ${describeError(e)}`);
    }
  }
} catch (e) {
  status.fatal = describeError(e);
  log(`ECHEC GENERAL - ${describeError(e)}`);
  console.log(`::warning::Complément H1 indisponible : ${describeError(e)}`);
}
fs.writeFileSync(path.join(OUT, '_status.json'), JSON.stringify(status, null, 2));
const okN = Object.values(status.pairs).filter((p) => p.ok).length;
log(`Terminé : ${okN}/${pairs.length} paire(s) avec complément`);
process.exitCode = 0;
