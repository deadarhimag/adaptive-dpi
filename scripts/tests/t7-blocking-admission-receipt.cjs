const assert = require('node:assert/strict');
const fs = require('node:fs');
const { assessSynthetic } = require('./t7-continuity-input.cjs');

const uuid = value => typeof value === 'string' && value.length === 36 &&
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value);
const schema = 'blocking-admission-loopback/v1';
const stage = 'SOCKET/INIT/CONTROL';
const injected = 'injected-policy-prepare';

function parseReceipt(raw) {
  const receipt = JSON.parse(raw, (key, value, context) =>
    key === 'elapsedRealtimeNanos' && /^[0-9]+$/.test(context.source)
      ? BigInt(context.source) : value);

  // The parsed JSON has valid structure, but JSON.parse alone accepts duplicate keys.
  const scopes = [];
  for (const match of raw.matchAll(/"(?:[^"\\]|\\.)*"|[{}\[\]]/gs)) {
    const [token] = match;
    if (token === '{') scopes.push(new Set());
    else if (token === '[') scopes.push(null);
    else if (token === '}' || token === ']') scopes.pop();
    else if (/^\s*:/.test(raw.slice(match.index + token.length))) {
      const current = scopes.at(-1);
      const key = JSON.parse(token);
      if (current.has(key)) throw new SyntaxError('Duplicate JSON member');
      current.add(key);
    }
  }
  return receipt;
}

function fields(value, expected) {
  return value !== null && typeof value === 'object' && !Array.isArray(value) &&
    Object.keys(value).length === Object.keys(expected).length &&
    Object.entries(expected).every(([key, wanted]) => value[key] === wanted);
}

function qualifyReceipt(raw, expectedRunId) {
  const unknown = reason => ({ status: 'UNKNOWN', reason });
  if (!uuid(expectedRunId)) return unknown('expected-run-id');
  // The producer emits a single compact Bundle value, bounded by its ten events and two proofs.
  if (typeof raw !== 'string' || raw.length > 16_384) return unknown('receipt-size');
  let receipt;
  try {
    receipt = parseReceipt(raw);
  } catch {
    return unknown('receipt-json');
  }

  if (!receipt || receipt.schema !== schema || receipt.status !== 'COMPLETE') {
    return unknown('receipt-incomplete-or-schema');
  }
  const { runId, captureId, pid, owner, events, fixtureProofs } = receipt;
  if (runId !== expectedRunId || !uuid(captureId) || !Number.isInteger(pid) || pid <= 0 ||
      pid > 0x7fff_ffff || owner !== captureId + '/transport' ||
      !fields(receipt, { schema, runId, captureId, pid, owner, events, fixtureProofs,
        buildProvenance: 'external-input-required', status: 'COMPLETE' })) {
    return unknown('receipt-scope-or-envelope');
  }
  if (!Array.isArray(events) || events.length !== 10 ||
      !Array.isArray(fixtureProofs) || fixtureProofs.length !== 2) {
    return unknown('event-or-fixture-count');
  }

  const before = events[3]?.payload;
  const after = events[7]?.payload;
  const acceptedSocket = events[3]?.acceptedSocket;
  if (!uuid(before) || !uuid(after) || before === after || !uuid(acceptedSocket)) {
    return unknown('exchange-identity');
  }
  const exchanges = [
    { acceptedSocket, request: 'before', payload: before },
    { acceptedSocket, request: 'after', payload: after },
  ];
  if (!fixtureProofs.every((proof, index) => fields(proof, exchanges[index]))) {
    return unknown('fixture-echo-or-socket');
  }

  const expectedEvents = [
    { kind: 'window-open' },
    { kind: 'owner-open', attempt: 'A' },
    { kind: 'request-start', attempt: 'A', request: 'before' },
    { kind: 'exchange', attempt: 'A', ...exchanges[0] },
    { kind: 'admission-start', attempt: 'B' },
    { kind: 'admission-refused', attempt: 'B', stage, source: injected, category: 'SOCKET_SETUP',
      exceptionIdentityConfirmed: true, distinctCandidateSocket: true, candidateClosed: true,
      candidateConnected: false, openedTcp: 1, activeTcp: 1, pending: 0 },
    { kind: 'request-start', attempt: 'A', request: 'after' },
    { kind: 'exchange', attempt: 'A', ...exchanges[1] },
    { kind: 'owner-close', attempt: 'A', fixtureEof: true, acceptedSocket },
    { kind: 'window-close' },
  ];
  let previousMark = 0n;
  for (const [seq, event] of events.entries()) {
    const mark = event?.elapsedRealtimeNanos;
    if (typeof mark !== 'bigint' || mark < 0n || mark > 9_223_372_036_854_775_807n ||
        !fields(event, { ...expectedEvents[seq], seq, elapsedRealtimeNanos: mark })) {
      return unknown('event-content-or-order');
    }
    if (mark < previousMark) return unknown('elapsed-regression');
    previousMark = mark;
  }

  // These values namespace a projection for the existing checker only. They are not Android
  // process epoch, VPN generation or build attestations. The Android writer owns capture scope.
  const scope = {
    capture: captureId, run: runId, build: 'unattested-component-receipt',
    epoch: captureId, generation: captureId,
  };
  const rows = [
    { type: 'request-started', owner, requestId: 'before', payload: before },
    { type: 'response-confirmed', owner, requestId: 'before', payload: before },
    { type: 'admission-refused', attempt: 'B', stage, source: 'policy', outcome: 'refused' },
    { type: 'request-started', owner, requestId: 'after', payload: after },
    { type: 'response-confirmed', owner, requestId: 'after', payload: after },
    { type: 'owner-ended', owner },
  ].map((event, seq) => ({ ...scope, ...event, seq }));
  const window = { ...scope, first: 0, last: rows.length - 1, order: 'single-serial' };
  const expected = { ...window, owner, ownerAttempt: 'A', attempt: 'B', before, after, stage, source: 'policy' };
  const fixture = { ...scope, owner, ownerAdmission: 'A', exchanges: [
    { type: 'request-started', owner, requestId: 'before', seq: 0, payload: fixtureProofs[0].payload, verdict: 'verified' },
    { type: 'response-confirmed', owner, requestId: 'before', seq: 1, payload: fixtureProofs[0].payload, verdict: 'verified' },
    { type: 'request-started', owner, requestId: 'after', seq: 3, payload: fixtureProofs[1].payload, verdict: 'verified' },
    { type: 'response-confirmed', owner, requestId: 'after', seq: 4, payload: fixtureProofs[1].payload, verdict: 'verified' },
  ] };
  const { status } = assessSynthetic({ ...window, kind: 'synthetic', complete: true, lost: 0, rows },
    expected, fixture);
  return status === 'PASS' ? { status: 'COMPONENT_POLICY', runId, captureId, pid } : unknown('continuity');
}

function selfTest() {
  const runId = 'c0d55fc9-7ab4-45ef-a7af-294dc22eb912';
  const captureId = 'c8ba4094-eaf2-41aa-baa1-c86fea035112';
  const before = 'e09fe5d6-690d-4c44-9008-b6274deaeccb';
  const after = '8a1b66f0-d96a-4537-80ef-aa8ad8bfabdd';
  const acceptedSocket = 'a8048ea2-86f0-4461-a18f-33775a6b550a';
  const fixtureProofs = [
    { acceptedSocket, request: 'before', payload: before },
    { acceptedSocket, request: 'after', payload: after },
  ];
  const events = [
    { kind: 'window-open' },
    { kind: 'owner-open', attempt: 'A' },
    { kind: 'request-start', attempt: 'A', request: 'before' },
    { kind: 'exchange', attempt: 'A', ...fixtureProofs[0] },
    { kind: 'admission-start', attempt: 'B' },
    { kind: 'admission-refused', attempt: 'B', stage: 'SOCKET/INIT/CONTROL',
      source: 'injected-policy-prepare', category: 'SOCKET_SETUP', exceptionIdentityConfirmed: true,
      distinctCandidateSocket: true, candidateClosed: true, candidateConnected: false,
      openedTcp: 1, activeTcp: 1, pending: 0 },
    { kind: 'request-start', attempt: 'A', request: 'after' },
    { kind: 'exchange', attempt: 'A', ...fixtureProofs[1] },
    { kind: 'owner-close', attempt: 'A', fixtureEof: true, acceptedSocket },
    { kind: 'window-close' },
  ].map((event, seq) => ({ ...event, seq, elapsedRealtimeNanos: String(9_007_199_254_740_993n + BigInt(seq)) }));
  const receipt = {
    schema: 'blocking-admission-loopback/v1', runId, captureId, pid: 12, owner: captureId + '/transport',
    buildProvenance: 'external-input-required', events, fixtureProofs, status: 'COMPLETE',
  };
  const wire = value => JSON.stringify(value).replaceAll('/', '\\/')
    .replace(/("elapsedRealtimeNanos":)"(\d+)"/g, '$1$2');
  const checkUnknown = (name, change, reason) => {
    const candidate = structuredClone(receipt);
    change(candidate);
    assert.deepEqual(qualifyReceipt(wire(candidate), runId), { status: 'UNKNOWN', reason }, name);
  };
  assert.deepEqual(qualifyReceipt(wire(receipt), runId), { status: 'COMPONENT_POLICY', runId, captureId, pid: 12 });
  assert.equal(qualifyReceipt(wire(receipt), captureId).reason, 'receipt-scope-or-envelope');
  assert.equal(qualifyReceipt(wire(receipt).slice(0, -1), runId).reason, 'receipt-json');
  assert.equal(qualifyReceipt(wire(receipt).replace('"pid":12', '"pid":99,"pid":12'), runId).reason, 'receipt-json');
  checkUnknown('incomplete', r => r.status = 'INCOMPLETE', 'receipt-incomplete-or-schema');
  checkUnknown('truncated events', r => r.events.pop(), 'event-or-fixture-count');
  checkUnknown('sequence gap', r => r.events[6].seq = 7, 'event-content-or-order');
  checkUnknown('operation before refusal', r => {
    [r.events[5], r.events[6]] = [r.events[6], r.events[5]];
    r.events[5].seq = 5;
    r.events[6].seq = 6;
  }, 'event-content-or-order');
  checkUnknown('system refusal', r => r.events[5].source = 'platform', 'event-content-or-order');
  checkUnknown('B still connected', r => r.events[5].candidateConnected = true, 'event-content-or-order');
  checkUnknown('different fixture socket', r => r.fixtureProofs[1].acceptedSocket = captureId, 'fixture-echo-or-socket');
  checkUnknown('stale fixture payload', r => r.fixtureProofs[1].payload = before, 'fixture-echo-or-socket');
  checkUnknown('no fixture EOF', r => r.events[8].fixtureEof = false, 'event-content-or-order');
  checkUnknown('elapsed regression after > 2^53', r => r.events[5].elapsedRealtimeNanos = '1', 'elapsed-regression');
  console.log('14/14 blocking admission receipt controls passed');
}

module.exports = { qualifyReceipt };

if (require.main === module) {
  const [runId, path, extra] = process.argv.slice(2);
  if (runId === '--self-test' && path === undefined) {
    selfTest();
  } else if (runId && path && extra === undefined) {
    let result;
    try {
      result = qualifyReceipt(fs.readFileSync(path, 'utf8'), runId);
    } catch {
      result = { status: 'UNKNOWN', reason: 'receipt-file' };
    }
    console.log(JSON.stringify(result));
    if (result.status !== 'COMPONENT_POLICY') process.exitCode = 1;
  } else {
    console.error('Укажите ожидаемый UUID запуска и файл с одним JSON либо --self-test.');
    process.exitCode = 2;
  }
}
