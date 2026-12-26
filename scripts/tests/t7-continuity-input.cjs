const assert = require('node:assert/strict');
const { continued } = require('./t7-admission-continuity.cjs');

const scopeKeys = ['capture', 'run', 'build', 'epoch', 'generation'];
const text = value => typeof value === 'string' && value.trim().length > 0;
const scoped = (value, expected) =>
  value && scopeKeys.every(key => text(expected[key]) && value[key] === expected[key]);

function assessSynthetic(ledger, expected, fixture) {
  const unknown = reason => ({ status: 'UNKNOWN', reason });
  if (!ledger || !expected || !fixture || ledger.kind !== 'synthetic' ||
      !scoped(ledger, expected) || !scoped(fixture, expected)) return unknown('scope');

  const { first, last, owner, ownerAttempt, attempt, before, after, stage, source } = expected;
  const { rows } = ledger;
  if (expected.order !== 'single-serial' || ledger.order !== expected.order || ledger.complete !== true || ledger.lost !== 0 ||
      !Number.isSafeInteger(first) || !Number.isSafeInteger(last) || first < 0 || last < first ||
      ledger.first !== first || ledger.last !== last || !Array.isArray(rows) ||
      rows.length !== last - first + 1) return unknown('coverage');

  if (![owner, ownerAttempt, attempt, before, after, stage].every(text) ||
      ownerAttempt === attempt || fixture.owner !== owner ||
      fixture.ownerAdmission !== ownerAttempt || before === after ||
      !['policy', 'platform'].includes(source) || !Array.isArray(fixture.exchanges)) {
    return unknown('binding');
  }
  let refusals = 0;
  let ownerEnded = false;
  let generationEnded = false;
  const matchedProofs = new Set();
  for (const [index, row] of rows.entries()) {
    if (!scoped(row, expected) || row.seq !== first + index) return unknown('row scope or order');
    switch (row.type) {
      case 'admission-refused':
        if (!text(row.attempt) || !text(row.stage) || !['policy', 'platform'].includes(row.source) ||
            row.outcome !== 'refused') return unknown('unconfirmed refusal');
        if (generationEnded || row.attempt === ownerAttempt) return unknown('conflicting refusal');
        if (row.attempt === attempt) {
          if (row.stage !== stage || row.source !== source) return unknown('refusal provenance');
          refusals++;
        }
        break;
      case 'request-started':
      case 'response-confirmed': {
        if (![row.owner, row.requestId, row.payload].every(text)) return unknown('exchange identity');
        if (generationEnded || (ownerEnded && row.owner === owner)) return unknown('ended identity reused');
        const matches = fixture.exchanges.filter(proof => proof && proof.type === row.type &&
          proof.owner === row.owner && proof.requestId === row.requestId);
        if (matches.length !== 1 || matches[0].seq !== row.seq || matches[0].payload !== row.payload ||
            matches[0].verdict !== 'verified') return unknown('fixture proof');
        matchedProofs.add(matches[0]);
        break;
      }
      case 'owner-ended':
        if (!text(row.owner)) return unknown('owner identity');
        ownerEnded ||= row.owner === owner;
        break;
      case 'generation-ended':
        generationEnded = true;
        break;
      default:
        return unknown('unsupported row');
    }
  }

  if (refusals !== 1) return unknown('missing or ambiguous tested refusal');
  if (fixture.exchanges.some(proof => proof && proof.verdict === 'verified' &&
      proof.seq >= first && proof.seq <= last && !matchedProofs.has(proof))) {
    return unknown('fixture proof missing from ledger');
  }

  return { status: continued(rows, { generation: expected.generation, id: owner }, attempt, before, after)
    ? 'PASS' : 'FAIL' };
}

module.exports = { assessSynthetic };

if (require.main === module) {
  const scope = { capture: 'capture-1', run: 'run-1', build: 'build-1', epoch: 'boot-process-1', generation: 'G1' };
  const expected = { ...scope, first: 10, last: 14, order: 'single-serial', owner: 'A-incarnation-1', ownerAttempt: 'admit-A', attempt: 'B',
    before: 'p1', after: 'p2', stage: 'allocate', source: 'platform' };
  const exchange = (type, requestId, payload) => ({ type, requestId, payload, owner: expected.owner });
  const rows = [
    exchange('request-started', 'r1', 'p1'), exchange('response-confirmed', 'r1', 'p1'),
    { type: 'admission-refused', attempt: 'B', stage: 'allocate', source: 'platform', outcome: 'refused' },
    exchange('request-started', 'r2', 'p2'), exchange('response-confirmed', 'r2', 'p2'),
  ].map((row, i) => ({ ...scope, ...row, seq: 10 + i }));
  // Independent expected records fixed by the synthetic fixture.
  const fixture = { ...scope, owner: 'A-incarnation-1', ownerAdmission: 'admit-A', exchanges: [
    { ...exchange('request-started', 'r1', 'p1'), seq: 10, verdict: 'verified' },
    { ...exchange('response-confirmed', 'r1', 'p1'), seq: 11, verdict: 'verified' },
    { ...exchange('request-started', 'r2', 'p2'), seq: 13, verdict: 'verified' },
    { ...exchange('response-confirmed', 'r2', 'p2'), seq: 14, verdict: 'verified' },
  ] };
  const ledger = { ...scope, kind: 'synthetic', order: 'single-serial', complete: true, lost: 0,
    first: 10, last: 14, rows };
  const changed = (i, fields) => rows.map((row, index) => index === i ? { ...row, ...fields } : row);
  const ended = { ...scope, type: 'owner-ended', seq: 13, owner: expected.owner };
  const failedLedger = { ...ledger, last: 13, rows: [...rows.slice(0, 3), ended] };
  const failedFixture = { ...fixture, exchanges: fixture.exchanges.slice(0, 2) };
  const extraProof = { ...fixture.exchanges[3], seq: 9, requestId: 'unreported' };
  const cases = [
    ['qualified', ledger, fixture, 'PASS'],
    ['foreign capture', { ...ledger, capture: 'other' }, fixture, 'UNKNOWN'],
    ['foreign run', { ...ledger, run: 'other' }, fixture, 'UNKNOWN'],
    ['foreign row epoch', { ...ledger, rows: changed(3, { epoch: 'other' }) }, fixture, 'UNKNOWN'],
    ['gap', { ...ledger, rows: changed(3, { seq: 15 }) }, fixture, 'UNKNOWN'],
    ['filtered refusal', { ...ledger, rows: rows.filter(row => row.type !== 'admission-refused') }, fixture, 'UNKNOWN'],
    ['lost', { ...ledger, lost: 1 }, fixture, 'UNKNOWN'],
    ['no serialized order', { ...ledger, order: null }, fixture, 'UNKNOWN'],
    ['missing fixture proof', ledger, { ...fixture, exchanges: fixture.exchanges.slice(0, -1) }, 'UNKNOWN'],
    ['policy swapped for platform', { ...ledger, rows: changed(2, { source: 'policy' }) }, fixture, 'UNKNOWN'],
    ['other refusal only', { ...ledger, rows: changed(2, { attempt: 'C' }) }, fixture, 'UNKNOWN'],
    ['duplicate tested refusal', { ...ledger, last: 15, rows: [...rows, { ...rows[2], seq: 15 }] },
      fixture, 'UNKNOWN', { ...expected, last: 15 }],
    ['qualified refusal and ended owner', failedLedger, failedFixture, 'FAIL', { ...expected, last: 13 }],
    ['ended owner reused at start', { ...ledger, first: 9, rows: [{ ...ended, seq: 9 }, ...rows] },
      fixture, 'UNKNOWN', { ...expected, first: 9 }],
    ['ended generation reused at start', { ...ledger, first: 9,
      rows: [{ ...scope, type: 'generation-ended', seq: 9 }, ...rows] },
      fixture, 'UNKNOWN', { ...expected, first: 9 }],
    ['verified fixture record missing from ledger', { ...ledger, first: 9,
      rows: [{ ...ended, seq: 9, owner: 'unrelated' }, ...rows] },
      { ...fixture, exchanges: [...fixture.exchanges, extraProof] }, 'UNKNOWN', { ...expected, first: 9 }],
    ['B created A', ledger, { ...fixture, ownerAdmission: 'B' }, 'UNKNOWN', { ...expected, ownerAttempt: 'B' }],
    ['fixture owner admission mismatch', ledger, { ...fixture, ownerAdmission: 'B' }, 'UNKNOWN'],
    ['refusal after generation ended', { ...ledger,
      rows: [...rows.slice(0, 2), { ...scope, type: 'generation-ended', seq: 12 }, { ...rows[2], seq: 13 }],
      last: 13 }, failedFixture, 'UNKNOWN', { ...expected, last: 13 }],
    ['refusal of the admission that created A', { ...ledger, first: 9,
      rows: [{ ...rows[2], attempt: expected.ownerAttempt, seq: 9 }, ...rows] },
      fixture, 'UNKNOWN', { ...expected, first: 9 }],
  ];
  for (const [name, input, proof, status, binding = expected] of cases) {
    const actual = assessSynthetic(input, binding, proof);
    assert.equal(actual.status, status, name);
    console.log(JSON.stringify({ name, ...actual }));
  }
  console.log(`${cases.length}/${cases.length} input controls passed`);
}
