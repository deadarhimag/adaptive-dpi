const {spawn} = require('node:child_process');
const {randomUUID} = require('node:crypto');
const {readdir} = require('node:fs/promises');
const {join} = require('node:path');
const assert = require('node:assert/strict');

const exe = join(__dirname, 'Attention.exe');
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const at = (since, ms) => wait(Math.max(0, ms - (performance.now() - since)));
const key = () => randomUUID().replaceAll('-', '');

function context() {
  const nonce = key();
  const env = {...process.env, ATTENTION_SILENT_TEST: nonce, ATTENTION_TEST_VISIBLE: '0'};
  function client(...args) {
    return new Promise((resolve, reject) => {
      const child = spawn(exe, args, {shell:false, windowsHide:true, stdio:'ignore', env});
      const timer = setTimeout(() => reject(new Error('CLI timeout')), 14000);
      child.once('error', () => { clearTimeout(timer); reject(new Error('CLI start failed')); });
      child.once('exit', (code, signal) => {
        clearTimeout(timer);
        if (signal) reject(new Error('CLI terminated by signal'));
        else resolve(code);
      });
    });
  }
  async function expect(code, ...args) {
    assert.equal(await client(...args), code, args[0] || 'manual with no arguments');
  }
  return {
    expect,
    nonce,
    start: (id, live = true, reason = 'attention') =>
      expect(0, '--alert', reason, '--id', id, ...(live ? ['--live'] : [])),
    renew: (id, code = 0) => expect(code, '--renew', '--id', id),
    stop: id => expect(0, '--stop', '--id', id),
    active: (yes = true) => expect(yes ? 7 : 0, '--test-active'),
    counts: async (plays, loops) => {
      await expect(plays, '--test-plays');
      await expect(loops, '--test-loops');
    },
  };
}

async function waitInactive(c, since, earliest, latest) {
  await at(since, earliest);
  while (performance.now() - since < latest) {
    try {
      await c.active(false);
      return Math.round(performance.now() - since);
    } catch (error) {
      if (!(error instanceof assert.AssertionError) || error.actual !== 7) throw error;
      await wait(100);
    }
  }
  throw new Error('Deadline did not close the active alert');
}

async function renewAndStop() {
  const c = context();
  const id = key();
  const other = key();
  await c.start(id);
  const started = performance.now();
  try {
    await c.active();
    await c.renew(other, 7);
    await c.start(other, true, 'vpn');
    await c.stop(other);
    await c.active();
    await c.start(id);
    for (const ms of [15000, 30000, 45000, 60000]) {
      await at(started, ms);
      await c.renew(id);
      await c.active();
    }
    await c.counts(1, 1);
    const elapsed = Math.round(performance.now() - started);
    assert.ok(elapsed > 55000);
    await c.stop(id);
    await c.active(false);
    await c.renew(id, 7);
    await c.start(id);
    await c.start(other);
    await c.counts(1, 1);
    return {elapsed, acceptedRenewals:4, starts:1, matchingStop:true, otherCauseConsumed:true};
  } finally { await c.stop(id); }
}

async function withStalledLedger(c, action) {
  await c.expect(0, '--test-hold-ledger');
  const writing = c.stop(key());
  try {
    let entered = false;
    for (let attempt = 0; attempt < 14 && !entered; attempt++) {
      try { await c.expect(8, '--test-ledger-paused'); entered = true; }
      catch (error) {
        if (!(error instanceof assert.AssertionError) || error.actual !== 0) throw error;
        await wait(40);
      }
    }
    assert.ok(entered, 'Ledger write is blocked');
    await action();
    await c.expect(8, '--test-ledger-paused');
  } finally {
    await c.expect(0, '--test-release-ledger');
    await writing;
  }
}

async function expiry() {
  const c = context();
  const id = key();
  await c.start(id);
  const started = performance.now();
  try {
    await at(started, 4000);
    let renewed;
    await withStalledLedger(c, async () => {
      await c.renew(id);
      renewed = performance.now();
    });
    await at(started, 56000);
    await c.active();
    await at(renewed, 53750);
    let expiredAfterRenew;
    await withStalledLedger(c, async () => {
      await c.active();
      expiredAfterRenew = await waitInactive(c, renewed, 55000, 57300);
      await c.renew(id, 7);
    });
    await c.start(id);
    await c.active(false);
    return {expiredAfterRenew, activeAfterOriginalDeadline:true, lateRenew:7, duplicateSuppressed:true,
            renewalDuringBlockedLedger:true, expiredDuringBlockedLedger:true};
  } finally { await c.stop(id); }
}

async function dismissAndRaces() {
  const c = context();
  const id = key();
  const pending = key();
  const other = key();
  const sid = process.env.ATTENTION_LIVE_TEST_SID;
  assert.match(sid || '', /^S-1-(?:\d+-)*\d+$/);
  await c.renew(other, 7);
  const ledger = join(__dirname, 'attention-state', sid);
  const entries = await readdir(ledger).catch(error => {
    if (error.code === 'ENOENT') return [];
    throw error;
  });
  assert.equal(entries.some(file => file.startsWith('test-' + c.nonce)), false, 'Renew must not start a worker');
  await c.expect(2, '--alert', 'attention', '--id', id, '--wrong');
  await c.expect(2, '--renew', '--id', 'bad id');
  await c.stop(id);
  await c.start(id);
  await c.renew(id, 7);
  await c.counts(0, 0);
  await c.expect(0, '--test-hold');
  const preparing = c.start(pending);
  try {
    let paused = false;
    for (let attempt = 0; attempt < 14 && !paused; attempt++) {
      try { await c.expect(8, '--test-paused'); paused = true; }
      catch (error) {
        if (!(error instanceof assert.AssertionError) || error.actual !== 0) throw error;
        await wait(40);
      }
    }
    assert.ok(paused, 'Startup paused before playback');
    await c.renew(pending, 7);
    await c.stop(pending);
  } finally {
    await c.expect(0, '--test-release');
    await preparing;
  }
  await c.counts(0, 0);
  await c.start(other, true, 'unlock');
  try {
    await c.renew(other);
    await c.stop(pending);
    await c.active();
    await c.expect(0, '--test-close');
    await c.renew(other, 7);
    await c.start(other);
    await c.active(false);
    await c.counts(1, 1);
    return {noWorkerForUnknownRenew:true, stopBeforeAlert:true, renewDuringPreparation:7,
            startSuppressedAfterStop:true, manualDismissStaysMuted:true};
  } finally { await c.stop(other); }
}

async function matchingStopDuringLedgerWrite() {
  const c = context();
  const id = key();
  await c.start(id);
  try {
    await withStalledLedger(c, async () => {
      await c.stop(id);
      await c.active(false);
      await c.renew(id, 7);
      await c.counts(1, 1);
    });
    await c.start(id);
    await c.active(false);
    return {stopAcceptedDuringBlockedLedger:true, lateRenew:7, duplicateSuppressed:true};
  } finally { await c.stop(id); }
}

async function finiteDemo() {
  const c = context();
  const id = key();
  await c.start(id, false);
  const started = performance.now();
  try {
    await c.renew(id, 7);
    await c.counts(1, 0);
    await at(started, 10000);
    await c.active();
    await c.stop(id);
    await c.active(false);
    await c.counts(1, 0);
    return {externalStopMs:Math.round(performance.now() - started), loops:0, finiteRenew:7};
  } finally { await c.stop(id); }
}

async function finiteDeadline() {
  const c = context();
  const id = key();
  await c.start(id, false);
  const started = performance.now();
  try {
    await at(started, 54000);
    await c.active();
    await c.renew(id, 7);
    const expired = await waitInactive(c, started, 55000, 57300);
    return {expired, loops:0};
  } finally { await c.stop(id); }
}

async function manualDeadline() {
  const c = context();
  await c.expect(0);
  const started = performance.now();
  await c.active();
  await c.counts(1, 0);
  const expired = await waitInactive(c, started, 3500, 5000);
  return {expired, loops:0};
}

(async () => {
  const cases = [renewAndStop, expiry, dismissAndRaces, matchingStopDuringLedgerWrite, finiteDemo, finiteDeadline, manualDeadline];
  const outcomes = await Promise.allSettled(cases.map(async test => {
    const evidence = await test();
    console.log(JSON.stringify({status:'PASS', case:test.name, ...evidence}));
  }));
  outcomes.forEach((value, i) => {
    if (value.status !== 'rejected') return;
    console.error(JSON.stringify({status:'FAIL', case:cases[i].name, reason:value.reason.message}));
    process.exitCode = 1;
  });
})();
