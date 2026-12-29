// "Pull this car" is the only way to pull: no screen shows the scrape button, the list or a way back to it.
// Opens the real panel.html in headless Chrome or Edge with a stubbed chrome and server. No packages needed:
//   node --test tests/panel_screens.test.js
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const EXTENSION = path.join(__dirname, '..', 'extension');
const BROWSER = [
  process.env.CHROME_PATH,
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/usr/bin/google-chrome',
  '/usr/bin/chromium',
].find((p) => p && fs.existsSync(p));

// Runs in the panel, before panel.js.
function stubs() {
  window.found = null; // what the dealer page holds
  window.reply = null; // what the server answers, null while it is still working
  const saved = { mf_token: 't' };
  window.chrome = {
    storage: { local: {
      get: (key, done) => (done ? done({ ...saved }) : Promise.resolve({ ...saved })),
      set: async (values) => Object.assign(saved, values),
      remove: async (key) => delete saved[key],
    } },
    runtime: { sendMessage: (message, done) => window.reply && done(window.reply) },
    tabs: { query: async () => [{ id: 1, url: 'https://dealer.example/car' }] },
    scripting: { executeScript: async () => [{ result: window.found }] },
  };
  window.fetch = async (url) => ({
    ok: true, status: 200,
    json: async () => (url.endsWith('/auth/verify') ? { tier: 'standard' } : url.endsWith('/auth/login') ? { token: 't2' } : {}),
  });
}

// Runs in the panel, after panel.js: visits every screen and records what can be seen.
async function visitScreens() {
  const $ = (id) => document.getElementById(id);
  const wait = () => new Promise((resolve) => setTimeout(resolve, 100));
  const seen = {};
  const look = async (screen) => {
    await wait();
    const visible = [...document.querySelectorAll('[id]')].filter((el) => el.getClientRects().length).map((el) => el.id);
    seen[screen] = { visible, text: document.body.innerText, spinner: !!document.querySelector('#detailLoading .spinner')?.getClientRects().length };
  };
  const pull = async (found, reply) => {
    Object.assign(window, { found, reply });
    $('pullCarBtn').click();
    await wait();
  };
  const car = { detailUrl: 'https://dealer.example/car', pageTitle: '2019 Honda Accord', price: '$21,995' };

  await look('start');
  await pull({ problem: 'many' });
  await look('several cars');
  await pull({ problem: 'none' });
  await look('not a car');
  await pull({ car }, { ok: false, error: 'server down' });
  await look('failed pull');
  await pull({ car }, null);
  await look('retry');
  car.detailUrl += '2'; // the retry is still loading, so go on with another car
  await pull({ car }, { ok: true, fields: { Year: '2019', Make: 'Honda', Model: 'Accord' }, images: [] });
  await look('car');
  $('backToList').click();
  await look('after the hidden back button');
  await pull({ car }, { ok: true, fields: {}, images: [] });
  window.switchView('list');
  await look('after asking for the list');
  await pull({ car }, { ok: false, authExpired: true });
  await look('signed out');
  $('loginEmail').value = $('loginPassword').value = 'x';
  $('loginBtn').click();
  await look('signed in again');
  document.body.innerHTML = `<pre id="result">${encodeURIComponent(JSON.stringify(seen))}</pre>`;
}

function screens() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'panel-'));
  try {
    for (const file of ['panel.css', 'panel.js']) fs.copyFileSync(path.join(EXTENSION, file), path.join(dir, file));
    const html = fs.readFileSync(path.join(EXTENSION, 'panel.html'), 'utf8');
    const tag = html.match(/<script[^>]*src="panel\.js"[^>]*><\/script>/)[0];
    fs.writeFileSync(path.join(dir, 'panel.html'), html
      .replace(tag, () => `<script>(${stubs})()</script><script src="panel.js"></script><script>(${visitScreens})()</script>`));
    const dom = execFileSync(BROWSER, [
      '--headless=new', '--disable-gpu', '--no-first-run', '--host-resolver-rules=MAP * 0.0.0.0',
      `--user-data-dir=${path.join(dir, 'profile')}`, '--virtual-time-budget=20000', '--dump-dom',
      `file:///${path.join(dir, 'panel.html').replace(/\\/g, '/')}`,
    ], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 60000 });
    return JSON.parse(decodeURIComponent(dom.match(/<pre id="result">([^<]*)<\/pre>/)[1]));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  }
}

test('no screen shows the scrape button, the list or a way back to it', { skip: BROWSER ? false : 'Chrome or Edge not found' }, () => {
  const seen = screens();
  const expected = {
    start: 'view-start', 'several cars': 'view-start', 'not a car': 'view-start', 'failed pull': 'view-detail', retry: 'view-detail', car: 'view-detail',
    'after the hidden back button': 'view-start', 'after asking for the list': 'view-start',
    'signed out': 'view-login', 'signed in again': 'view-start',
  };
  assert.deepEqual(Object.keys(seen), Object.keys(expected));
  for (const [screen, view] of Object.entries(expected)) {
    const { visible, text } = seen[screen];
    assert.ok(visible.includes(view), `${screen}: shows ${view}`);
    assert.equal(visible.includes('pullCarBtn'), view !== 'view-login', `${screen}: Pull this car`);
    for (const id of ['scrapeBtn', 'backToList', 'view-list', 'listGrid', 'listEmpty']) {
      assert.ok(!visible.includes(id), `${screen}: ${id} is hidden`);
    }
    assert.doesNotMatch(text, /scrape|inventory|back to|results|vehicle card/i, screen);
  }
  assert.match(seen['several cars'].text, /more than one car/);
  assert.match(seen['failed pull'].text, /This car could not be pulled\.\s+Check your internet connection, then click Pull this car to try again\./);
  assert.doesNotMatch(seen['failed pull'].text, /launcher|autobot|server|API/i);
  assert.equal(seen['failed pull'].spinner, false);
  assert.equal(seen.retry.spinner, true, 'a retry shows the spinner');
  assert.match(seen.retry.text, /Extracting vehicle data/);
  assert.doesNotMatch(seen.retry.text, /could not be pulled/);
});

test('nothing in the extension mentions the launcher app', () => {
  for (const file of ['panel.html', 'panel.js', 'service_worker.js', 'facebook_fill.js', 'manifest.json']) {
    assert.doesNotMatch(fs.readFileSync(path.join(EXTENSION, file), 'utf8'), /launcher|autobot/i, file);
  }
});

test('the store description does not promise the inventory list', () => {
  const { description } = JSON.parse(fs.readFileSync(path.join(EXTENSION, 'manifest.json'), 'utf8'));
  assert.doesNotMatch(description, /inventory/i);
  assert.ok(description.length <= 132, 'Chrome allows 132 characters');
});
