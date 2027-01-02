const assert = require('node:assert/strict');

// Events are in observation order. Owners are unique transport instances,
// including their VPN generation. Attempts identify individual admissions.
function continued(events, owner, attempt, before, after) {
  const refusals = events.flatMap((event, index) =>
    event.type === 'admission-refused' && event.attempt === attempt &&
    event.generation === owner.generation ? [index] : []);
  if (refusals.length !== 1 || before === after) return false;

  const sameOwner = event => event.generation === owner.generation && event.owner === owner.id;
  const refusal = refusals[0];

  function exactExchange(expected, lower, upper) {
    const start = events.findIndex((event, index) =>
      index > lower && index < upper && sameOwner(event) &&
      event.type === 'request-started' && event.payload === expected);
    if (start < 0) return null;

    const requestId = events[start].requestId;
    if (typeof requestId !== 'string' || requestId.length === 0) return null;

    const related = events.flatMap((event, index) => sameOwner(event) &&
      event.requestId === requestId &&
      (event.type === 'request-started' || event.type === 'response-confirmed') ? [index] : []);
    if (related.length !== 2 || related[0] !== start) return null;

    const response = related[1];
    if (response >= upper || events[response].type !== 'response-confirmed' ||
        events[response].payload !== expected) return null;

    const previouslySeen = events.slice(0, start).some(event =>
      sameOwner(event) && event.payload === expected &&
      (event.type === 'request-started' || event.type === 'response-confirmed'));
    return previouslySeen ? null : { start, response };
  }

  const initial = exactExchange(before, -1, refusal);
  const resumed = exactExchange(after, refusal, events.length);
  if (!initial || !resumed) return false;

  return !events.slice(initial.start + 1, resumed.response).some(event =>
    (event.type === 'generation-ended' && event.generation === owner.generation) ||
    (sameOwner(event) && event.type === 'owner-ended'));
}

module.exports = { continued };

if (require.main === module) {
  const owner = { generation: 'G1', id: 'A1' };
  function exchange(token, id = owner.id, generation = owner.generation,
                    response = token, requestId = token + '-request') {
    return [
      { type: 'request-started', generation, owner: id, requestId, payload: token },
      { type: 'response-confirmed', generation, owner: id, requestId, payload: response },
    ];
  }
  const before = exchange('before');
  const refused = { type: 'admission-refused', generation: 'G1', attempt: 'B' };
  const after = exchange('after');
  const ended = { type: 'owner-ended', generation: 'G1', owner: 'A1' };

  const cases = [
    ['same-owner', [...before, refused, ...after], true],
    ['successful-reconnect', [...before, refused, ended, ...exchange('after', 'A2')], false],
    ['different-owner-without-close-record', [...before, refused, ...exchange('after', 'A2')], false],
    ['same-id-new-generation', [...before, refused, ...exchange('after', 'A1', 'G2')], false],
    ['late-exchange-after-close', [...before, refused, ended, ...after], false],
    ['only-replayed-response', [...before, refused, ...exchange('after', 'A1', 'G1', 'before')], false],
    ['no-fresh-exchange', [...before, refused], false],
    ['unrelated-refusal', [...before, { ...refused, attempt: 'C' }, ...after], false],
    ['no-refusal', [...before, ...after], false],
    ['duplicate-record-after-refusal', [...before, ...after, refused, after[1]], false],
    ['duplicated-entire-exchange', [...before, ...after, refused, ...after], false],
    ['delayed-response-to-pre-refusal-request', [...before, after[0], refused, after[1]], false],
    ['reused-token-with-new-id', [...before, ...after, refused,
      ...exchange('after', 'A1', 'G1', 'after', 'new-request')], false],
    ['response-for-another-request', [...before, refused, after[0],
      { ...after[1], requestId: 'other-request' }], false],
    ['new-request-without-response', [...before, refused, after[0]], false],
  ];

  for (const [test, events, expected] of cases) {
    const actual = continued(events, owner, 'B', 'before', 'after');
    console.log(JSON.stringify({ test, events, expected, actual }));
    assert.equal(actual, expected, test);
  }
  console.log(`${cases.length}/${cases.length} passed`);

}
