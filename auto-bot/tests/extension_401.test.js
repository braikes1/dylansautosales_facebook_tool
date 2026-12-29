// Every login-only call in the extension must send the user back to the login view on a 401.
// Runs the real panel.js and service_worker.js with a stubbed chrome, fetch and page. No packages needed:
//   node --test tests/extension_401.test.js
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const EXTENSION = path.join(__dirname, '..', 'extension');
const CAR = 'https://dealer.example/car';
const quiet = { log() {}, warn() {}, error() {} };
const tick = () => new Promise((resolve) => setTimeout(resolve, 20));

// `status` maps a path to its HTTP status, 200 when absent. Returns the paths called.
function fakeFetch(status, bodies = {}) {
  const calls = [];
  const fetch = async (url) => {
    const { pathname } = new URL(url);
    calls.push(pathname);
    const code = status[pathname] ?? 200;
    const body = code === 401 ? { detail: 'Invalid or expired token.' } : bodies[pathname] ?? {};
    return { ok: code === 200, status: code, json: async () => { if (body instanceof Error) throw body; return body; } };
  };
  return { fetch, calls };
}

// ---- service_worker.js ----

async function pull(status, bodies) {
  const { fetch, calls } = fakeFetch(status, bodies);
  const tabs = { opened: 0, closed: 0 };
  let onMessage;
  let onUpdated;
  const ignored = { addListener() {} };
  const chrome = {
    runtime: { onMessage: { addListener: (f) => (onMessage = f) }, onInstalled: ignored },
    action: { onClicked: ignored },
    storage: { local: { get: async () => ({ mf_token: 'old' }) } },
    scripting: { executeScript: async () => [{ result: { url: CAR, html: '<html></html>', images: [] } }] },
    tabs: {
      create: async () => {
        tabs.opened++;
        setTimeout(() => onUpdated(7, { status: 'complete' }), 0);
        return { id: 7 };
      },
      remove: () => tabs.closed++,
      onUpdated: { addListener: (f) => (onUpdated = f), removeListener() {} },
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(EXTENSION, 'service_worker.js'), 'utf8'), {
    chrome, fetch, console: quiet, AbortSignal, URL, setTimeout,
  });
  const reply = await new Promise((resolve) => onMessage({ type: 'FETCH_DETAIL_VIA_API', detailUrl: CAR }, {}, resolve));
  return { reply, calls, tabs };
}

test('pull: a 401 from scrape_url is reported at once, with no hidden tab and no second call', async () => {
  const { reply, calls, tabs } = await pull({ '/fb/scrape_url': 401 });
  assert.equal(reply.ok, false);
  assert.equal(reply.authExpired, true);
  assert.deepEqual(calls, ['/health', '/fb/scrape_url']);
  assert.equal(tabs.opened, 0);
});

test('pull: a 401 from the extract_html fallback is reported and the hidden tab is closed', async () => {
  const { reply, tabs } = await pull({ '/fb/scrape_url': 502, '/fb/extract_html': 401 });
  assert.equal(reply.ok, false);
  assert.equal(reply.authExpired, true);
  assert.deepEqual(tabs, { opened: 1, closed: 1 });
});

test('pull: another scrape_url failure still falls back, and is not a sign-out', async () => {
  const { reply } = await pull({ '/fb/scrape_url': 502 }, { '/fb/extract_html': { Make: 'Honda' } });
  assert.equal(reply.ok, true);
  assert.equal(reply.fields.Make, 'Honda');
});

test('pull: when the fallback fails too, it is an error, and the hidden tab is closed', async () => {
  for (const [status, answer] of [
    [500, { detail: 'boom' }],
    [200, new SyntaxError('not JSON')],
    [200, { Make: '', Description: '(AI field extraction failed: timeout)' }],
  ]) {
    const { reply, tabs } = await pull({ '/fb/scrape_url': 502, '/fb/extract_html': status }, { '/fb/extract_html': answer });
    assert.equal(reply.ok, false);
    assert.equal(reply.authExpired, false);
    assert.deepEqual(tabs, { opened: 1, closed: 1 });
  }
});

test('pull: an unreachable server is an error, not a sign-out', async () => {
  const { reply } = await pull({ '/health': 503 });
  assert.equal(reply.ok, false);
  assert.equal(reply.authExpired, false);
});

// ---- panel.js ----

function fakeElement() {
  const classes = new Set();
  return {
    hidden: false, textContent: '', innerHTML: '', value: '', dataset: {}, disabled: false,
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
      toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
    },
    addEventListener() {}, appendChild() {}, setAttribute() {},
    querySelector: () => fakeElement(),
    querySelectorAll: () => [],
  };
}

// Boots the panel signed in, on a car's detail view.
async function openPanel(status, { bodies = {}, reply = null } = {}) {
  const { fetch, calls } = fakeFetch(status, { '/auth/verify': { tier: 'standard' }, ...bodies });
  const elements = {};
  const byId = (id) => (elements[id] ??= fakeElement());
  const authViews = ['view-login', 'view-no-sub', 'view-auth-loading'];
  const document = {
    getElementById: byId,
    createElement: fakeElement,
    querySelector: (s) => byId(s.replace('#', '')),
    querySelectorAll: (s) => (s === '.auth-view' ? authViews.map(byId) : []),
  };
  const saved = { mf_token: 'old' };
  const chrome = {
    storage: {
      local: {
        get: (key, done) => (done ? done({ ...saved }) : Promise.resolve({ ...saved })),
        set: async (values) => Object.assign(saved, values),
        remove: async (key) => delete saved[key],
      },
    },
    runtime: { sendMessage: (message, done) => done(reply) },
    tabs: { create() {} },
  };
  const context = vm.createContext({ document, chrome, fetch, console: quiet, URL, setTimeout, crypto });
  context.self = context;
  context.window = context;
  vm.runInContext(fs.readFileSync(path.join(EXTENSION, 'panel.js'), 'utf8'), context);
  await tick();
  assert.equal(byId('scraper-main').hidden, false, 'the panel starts signed in');
  context.switchView('detail');
  return { context, byId, saved, calls };
}

function assertAtLogin({ byId, saved }) {
  assert.equal(saved.mf_token, undefined, 'the rejected token is forgotten');
  assert.equal(byId('view-login').classList.contains('active'), true);
  assert.equal(byId('scraper-main').hidden, true);
  assert.equal(byId('loginError').hidden, false);
  assert.match(byId('loginError').textContent, /session has expired/);
  assert.equal(byId('view-start').classList.contains('active'), true, 'signing in again lands on the start screen');
}

function assertStillSignedIn({ byId, saved }) {
  assert.equal(saved.mf_token, 'old');
  assert.equal(byId('scraper-main').hidden, false);
}

function photo() {
  const item = fakeElement();
  item.dataset.originalUrl = 'https://dealer.example/1.jpg';
  return item;
}

test('panel: a pull rejected as signed out shows the login view', async () => {
  const panel = await openPanel({}, { reply: { ok: false, error: 'x', authExpired: true } });
  panel.context.openDetailFor({ detailUrl: CAR });
  await tick();
  assertAtLogin(panel);
});

test('panel: a pull that failed for another reason stays signed in', async () => {
  const panel = await openPanel({}, { reply: { ok: false, error: 'x', authExpired: false } });
  panel.context.openDetailFor({ detailUrl: CAR });
  await tick();
  assertStillSignedIn(panel);
});

test('panel: a 401 from usage/status shows the login view', async () => {
  const panel = await openPanel({ '/usage/status': 401 });
  await panel.context.refreshUsageStatus();
  assertAtLogin(panel);
});

test('panel: a 401 while buying credits shows the login view', async () => {
  const panel = await openPanel({ '/billing/create-credit-checkout': 401 });
  await panel.context.buyPack('pack_small', fakeElement());
  assertAtLogin(panel);
});

test('panel: a 401 while scrubbing stops the batch and shows the login view', async () => {
  const panel = await openPanel({ '/fb/scrub_image': 401 });
  await panel.context.runScrubBatch(Array.from({ length: 10 }, photo));
  assertAtLogin(panel);
  const sent = panel.calls.filter((p) => p === '/fb/scrub_image').length;
  assert.ok(sent <= 3, `only the requests already in flight are sent, got ${sent}`);
});

test('panel: a server error while scrubbing stays signed in', async () => {
  const panel = await openPanel({ '/fb/scrub_image': 500 });
  await panel.context.runScrubBatch([photo()]);
  assertStillSignedIn(panel);
});
