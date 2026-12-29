// "Pull this car": the car on the current page opens in the same detail view as a car from the list.
// Runs the real panel.js and service_worker.js. The in-page readers run in headless Chrome or Edge. No packages needed:
//   node --test tests/pull_one_car.test.js
const assert = require('node:assert/strict');
const { execFile } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { promisify } = require('node:util');
const vm = require('node:vm');

const EXTENSION = path.join(__dirname, '..', 'extension');
const BROWSER = [
  process.env.CHROME_PATH,
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/usr/bin/google-chrome',
  '/usr/bin/chromium',
].find((p) => p && fs.existsSync(p));
const browserTest = (name, body) => test(name, { skip: BROWSER ? false : 'Chrome or Edge not found' }, body);
const quiet = { log() {}, warn() {}, error() {} };
const tick = () => new Promise((resolve) => setTimeout(resolve, 20));

const VIN = '1HGCV1F30KA123456';
const vinNo = (n) => `2T1BURHE5JC00000${n}`;

// ---- Dealer pages ----

const similar = (n) => `<div class="sim"><a href="https://dealer.example/inventory/car-${n}">2020 Toyota Corolla LE</a>
  <span>Sale Price: $1${n},000</span> <span>4${n},000 miles</span> <span>VIN: ${vinNo(n)}</span></div>`;
const jsonLd = (data) => `<script type="application/ld+json">${JSON.stringify(data)}</script>`;
const CAR_DATA = {
  '@type': 'Car', name: '2019 Honda Accord Sport', vehicleIdentificationNumber: VIN, vehicleModelDate: '2019',
  brand: { '@type': 'Brand', name: 'Honda' }, model: 'Accord', offers: { '@type': 'Offer', price: '21995' },
  mileageFromOdometer: { '@type': 'QuantitativeValue', value: '54233', unitCode: 'SMI' },
};
const CAR_TEXT = `<p>Specials from $9,999! 25 miles from you</p><h1>Used 2019 Honda Accord Sport Sedan</h1>
  <p>MSRP $30,000</p><p>Internet Price: $21,995</p><p>$399/mo</p><p>Mileage: 54,233</p><p>VIN: ${VIN}</p>`;
const INVENTORY = `<h1>Used Cars for Sale</h1><div>${[1, 2, 3, 4, 5, 6].map((n) => `<div class="card">
  <h2>2020 Toyota Corolla LE Sedan</h2><a href="https://dealer.example/inventory/car-${n}">View Details</a>
  <img src="https://dealer.example/${n}.jpg"><span>Price $1${n},000</span> <span>4${n},000 miles</span>
  <span>VIN: ${vinNo(n)}</span></div>`).join('')}</div>`;

// Runs one of panel.js's in-page functions inside a real page.
async function runInPage(func, html, name = 'page', query = '') {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pull-car-'));
  try {
    const file = path.join(dir, `${name}.html`);
    fs.writeFileSync(file, `<!doctype html><meta charset="utf-8"><body>${html}<script>
      const result = (${func})();
      document.body.innerHTML = '<pre id="result">' + encodeURIComponent(JSON.stringify(result)) + '</pre>';</script>`);
    const { stdout: dom } = await promisify(execFile)(BROWSER, [
      '--headless=new', '--disable-gpu', '--no-first-run', '--host-resolver-rules=MAP * 0.0.0.0',
      `--user-data-dir=${path.join(dir, 'profile')}`, '--dump-dom', `file:///${file.replace(/\\/g, '/')}${query}`,
    ], { encoding: 'utf8', timeout: 60000 });
    return JSON.parse(decodeURIComponent(dom.match(/<pre id="result">([^<]*)<\/pre>/)[1]));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  }
}

// ---- The side panel ----

function fakeElement() {
  const classes = new Set();
  const listeners = {};
  return {
    hidden: false, textContent: '', innerHTML: '', value: '', dataset: {}, disabled: false, children: [], listeners,
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
      toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
    },
    addEventListener: (type, f) => (listeners[type] = f),
    appendChild(child) { this.children.push(child); },
    setAttribute() {}, querySelector: () => fakeElement(), querySelectorAll: () => [],
  };
}

// `page` is the html of the current tab. Replies to a pull are sent by the test, through `pulls`.
async function openPanel({ page = '', name, url = 'https://dealer.example/page', scriptError, sameResult } = {}) {
  const elements = {};
  const byId = (id) => (elements[id] ??= fakeElement());
  const pulls = [];
  const alerts = [];
  let result;
  const chrome = {
    storage: { local: { get: (key, done) => (done ? done({ mf_token: 't' }) : Promise.resolve({ mf_token: 't' })), remove: async () => {} } },
    runtime: { sendMessage: (message, reply) => pulls.push({ message, reply }) },
    tabs: {
      query: async ({ active }) => [{ id: 1, url }, ...(active ? [] : [{ id: 2, url: 'https://dealer.example/other' }])],
    },
    scripting: {
      executeScript: async ({ func }) => {
        if (scriptError) throw new Error('blocked');
        // Each run has a new temporary address. sameResult keeps the first, like a tab that stays put.
        if (!sameResult || !result) result = await runInPage(func, page, name);
        return [{ result }];
      },
    },
  };
  const fetch = async (u) => ({ ok: true, status: 200, json: async () => (u.endsWith('/auth/verify') ? { tier: 'standard' } : {}) });
  const context = vm.createContext({
    document: {
      getElementById: byId, createElement: fakeElement, querySelector: (s) => byId(s.replace('#', '')), querySelectorAll: () => [],
    },
    chrome, fetch, console: quiet, URL, setTimeout, crypto, alert: (m) => alerts.push(m),
  });
  context.self = context.window = context;
  vm.runInContext(fs.readFileSync(path.join(EXTENSION, 'panel.js'), 'utf8'), context);
  await tick();
  const fields = () => Object.fromEntries(['title', 'year', 'make', 'model', 'price', 'mileage', 'vin'].map((f) => [f, byId(`field-${f}`).value]));
  return {
    context, byId, pulls, alerts, fields,
    pull: () => byId('pullCarBtn').listeners.click(),
    scrape: () => byId('scrapeBtn').listeners.click(),
    message: () => (byId('pullMessage').hidden ? '' : byId('pullMessage').textContent),
    inDetail: () => byId('view-detail').classList.contains('active'),
  };
}

const EXPECTED = { title: '2019 Honda Accord', year: '2019', make: 'Honda', model: 'Accord', price: '$21,995', mileage: '54,233', vin: VIN };

browserTest('one car opens in the detail view, and the page fills what the server leaves blank', async () => {
  const panel = await openPanel({ page: jsonLd({ '@graph': [CAR_DATA] }) + CAR_TEXT });
  await panel.pull();
  assert.equal(panel.inDetail(), true);
  assert.equal(panel.pulls.length, 1);
  assert.equal(panel.pulls[0].message.type, 'FETCH_DETAIL_VIA_API');
  assert.equal(panel.pulls[0].message.vin, VIN);
  panel.pulls[0].reply({ ok: true, fields: { Year: '', Price: '' }, images: [] });
  assert.deepEqual(panel.fields(), EXPECTED);
});

browserTest("the server's values come before the page's", async () => {
  const panel = await openPanel({ page: jsonLd(CAR_DATA) + CAR_TEXT });
  await panel.pull();
  const fields = { Year: '2018', Make: 'Kia', Model: 'Soul', Price: '$1', Mileage: '2 miles', VIN: vinNo(1) };
  panel.pulls[0].reply({ ok: true, fields, images: [] });
  assert.deepEqual(panel.fields(), {
    title: '2018 Kia Soul', year: '2018', make: 'Kia', model: 'Soul', price: '$1', mileage: '2 miles', vin: vinNo(1),
  });
});

browserTest('without structured data the visible text is used, and make and model are not guessed', async () => {
  const panel = await openPanel({ page: CAR_TEXT });
  await panel.pull();
  panel.pulls[0].reply({ ok: true, fields: {}, images: [] });
  assert.deepEqual(panel.fields(), { ...EXPECTED, title: 'Used 2019 Honda Accord Sport Sedan', make: '', model: '' });
});

browserTest('similar cars on the page do not hide or replace the main car', async () => {
  const others = [1, 2, 3].map(similar).join('');
  const byData = await openPanel({ page: jsonLd(CAR_DATA) + CAR_TEXT + others });
  await byData.pull();
  assert.equal(byData.pulls[0]?.message.vin, VIN);

  const byAddress = await openPanel({ page: others + CAR_TEXT + others, name: `used-2019-honda-${VIN.toLowerCase()}` });
  await byAddress.pull();
  assert.equal(byAddress.pulls[0]?.message.vin, VIN);
  byAddress.pulls[0].reply({ ok: true, fields: {}, images: [] });
  // Other cars are on the page, so its visible price and mileage are not trusted.
  assert.equal(byAddress.fields().price, '');
  assert.equal(byAddress.fields().mileage, '');
});

browserTest('a page that names the car only in its browser title still opens', async () => {
  const links = [1, 2, 3].map((n) => `<a href="https://dealer.example/inventory/${n}">2020 Toyota Corolla LE</a>`).join('');
  const page = `<title>Used 2019 Honda Accord Sport | Dealer</title><h1>Vehicle Details</h1><p>VIN: ${VIN}</p>${links}`;
  const panel = await openPanel({ page });
  await panel.pull();
  assert.equal(panel.pulls[0]?.message.vin, VIN);
});

browserTest('a car page that shows no VIN still opens', async () => {
  const panel = await openPanel({ page: CAR_TEXT.replace(VIN, 'ask us') });
  await panel.pull();
  assert.equal(panel.pulls.length, 1);
  assert.equal(panel.pulls[0].message.vin, undefined);
});

browserTest('a page that is not one car shows a message and pulls nothing', async () => {
  for (const [page, message, name] of [
    ['<h1>Sorry, you have been blocked</h1>', /doesn't look like a car's page/, `new-2026-jeep-${VIN}`],
    [INVENTORY, /more than one car/, `sold-${VIN}`],
    [INVENTORY, /more than one car/],
    [INVENTORY.replace(/VIN: \w+/g, '').replace(/View Details/g, '2020 Toyota Corolla LE'), /more than one car/],
    ['<h1>About our dealership</h1><p>Open 9 to 5</p>', /doesn't look like a car's page/],
    ['<h1>2024 Honda Civic review</h1><p>We like it.</p>', /doesn't look like a car's page/],
  ]) {
    const panel = await openPanel({ page, name });
    await panel.pull();
    assert.match(panel.message(), message);
    assert.equal(panel.pulls.length, 0);
    assert.equal(panel.inDetail(), false);
    assert.equal(panel.byId('pullCarBtn').disabled, false);
  }
});

// Reads each page with the real reader, all at the same time.
async function readAll(pages) {
  const { context } = await openPanel();
  return Promise.all(pages.map(({ page, name, query }) => runInPage(context.readVehicleOnPage, page, name, query)));
}
const ACCORD = '<h1>Used 2019 Honda Accord Sport</h1>';
const SIMILAR = `<h2>Similar Vehicles</h2>${similar(1)}`;

browserTest("a similar car's VIN, price or mileage is never used", async () => {
  const other = { ...CAR_DATA, name: '2020 Toyota Corolla LE', brand: 'Toyota', model: 'Corolla', vehicleModelDate: '2020', vehicleIdentificationNumber: vinNo(1) };
  const cars = await readAll([
    { page: `${ACCORD}<p>Call for price</p><p>Stock: A12</p><p>Mileage: ask</p>${SIMILAR}` },
    { page: `${ACCORD}<p>Call for price</p><p>Stock: A12</p>${similar(1)}` },
    { page: `${ACCORD}<p>Call for price</p><p>Stock: A12</p><div><div>2020 Toyota Corolla LE</div><p>Sale Price: $11,000</p><p>Mileage: 41,000</p><p>VIN: ${vinNo(1)}</p></div>` },
    { page: `${ACCORD}<p>Call for price</p><p>Stock: A12</p><div><p>Price $18,000</p><p>Mileage: 41,000</p><p>VIN: ${vinNo(1)}</p><a href="https://dealer.example/inventory/1">2019 Honda Accord LX</a></div>` },
    { page: `${ACCORD}<p>Stock: A12</p><div><div>2020 Toyota Corolla LE</div><p>VIN: ${vinNo(1)}</p><a href="https://dealer.example/inventory/1">View Details</a></div>` },
    { page: `${jsonLd(other)}${ACCORD}<p>Call for price</p><p>Stock: A12</p>${SIMILAR}` },
  ]);
  for (const { car } of cars) {
    assert.ok(car);
    assert.deepEqual([car.vin, car.price, car.mileage], [null, null, null]);
  }
});

browserTest('the price is the one the dealer asks, and unclear prices are left out', async () => {
  const lease = { ...CAR_DATA, offers: [{ price: 399 }, { price: 21995 }] };
  const cases = [
    ['<p>Market Price $25,000</p><p>Our Price $21,995</p>', '$21,995'],
    ['<p>Price $24,000</p><p>Final Price $21,995</p>', '$21,995'],
    ['<p>MSRP $30,000</p><p>List Price $29,000</p><p>Price: $21,995</p>', '$21,995'],
    ['<p>Sale Price $22,995</p><p>Final Price $21,995</p>', null],
    ['<p>MSRP $30,000</p><p>$399/mo</p>', null],
    ['<p>Great Price $1,250 below market</p>', null],
    ['<p>Price $1,250 below market</p>', null],
    ['<p>Call for price</p><h2>Similar vehicles</h2><p>Corolla</p><p>Price $11,000</p>', null],
    ['<p>Call for price</p><h2>Customers also viewed</h2><p>Corolla</p><p>Price $11,000</p>', null],
    ['<p>2023 IIHS Top Safety Pick</p><p>Price: $21,995</p>', '$21,995'],
    [`${jsonLd(lease)}<p>$399/mo</p>`, null],
  ];
  const read = await readAll(cases.map(([html]) => ({ page: `${ACCORD}${html}<p>VIN: ${VIN}</p>` })));
  assert.deepEqual(read.map((r) => r.car?.price), cases.map(([, price]) => price));
});

browserTest("only the car's own mileage is used, never a warranty, range, distance or km", async () => {
  const km = { ...CAR_DATA, mileageFromOdometer: { value: 54233, unitCode: 'KMT' } };
  const cases = [
    ['<p>54,233 miles</p>', '54,233'],
    ['<p>Odometer 54,233</p>', '54,233'],
    ['<p>36,000 miles bumper to bumper</p>', null],
    ['<p>Range: 310 miles</p>', null],
    ['<p>25 miles away</p>', null],
    ['<p>Gas Mileage: 29 city</p><p>Mileage: 54,233</p>', '54,233'],
    ['<p>City Mileage: 29</p>', null],
    ['<p>Electric Range Miles: 310</p>', null],
    ['<p>Basic Warranty Years 3 Miles 36,000</p>', null],
    ['<p>Mileage: 54,233</p><p>Odometer: 54233</p>', '54,233'],
    ['<p>Mileage: 54,233 km</p>', null],
    [jsonLd(km), null],
  ];
  const read = await readAll(cases.map(([html]) => ({ page: `${ACCORD}${html}<p>VIN: ${VIN}</p>` })));
  assert.deepEqual(read.map((r) => r.car?.mileage), cases.map(([, miles]) => miles));
});

browserTest("the VIN in the web address comes first, then the one the page shows, then the page's data", async () => {
  const twin = jsonLd({ ...CAR_DATA, vehicleIdentificationNumber: vinNo(1) }); // same model, another car
  const read = await readAll([
    { page: `${ACCORD}<p>VIN: ${VIN}</p><p>Trade-in VIN: ${vinNo(2)}</p>`, name: `used-${VIN}` },
    { page: `${twin}${ACCORD}<p>VIN: ${VIN}</p>` },
    { page: `${jsonLd(CAR_DATA)}${ACCORD}<p>Stock: A12</p>${similar(1)}` },
    { page: `<h1>Used 2019 Honda Accord for Sale</h1><p>Stock: A12</p>${similar(1)}`, name: `used-${VIN}` },
  ]);
  assert.deepEqual(read.map((r) => r.car?.vin), [VIN, VIN, VIN, VIN]);
});

browserTest('ordinary things on a car page never cause a refusal', async () => {
  const extras = [
    '<p>2023 IIHS Top Safety Pick</p>',
    '<table><tr><td>Year</td><td>2019</td></tr><tr><td>Make</td><td>Honda</td></tr></table>',
    '<a href="https://dealer.example/test-drive">Test drive this 2019 Honda Accord</a>',
    '<nav><a href="https://dealer.example/used">Used</a> <a href="https://dealer.example/used/honda">2019 Honda Accord</a></nav>',
    '<ul><li>Overview</li><li>Similar Vehicles</li></ul>',
    '<h2>2019 Honda Accord Sedan Sport 1.5T</h2>',
    '<p>Offer ends 12/31/2026 See Dealer</p>',
    '<a href="https://dealer.example/similar">View similar vehicles</a>',
  ];
  const read = await readAll(extras.map((extra) => ({ page: `${ACCORD}${extra}<div><p>Price: $21,995</p><p>VIN: ${VIN}</p></div>${similar(1)}${similar(2)}` })));
  assert.deepEqual(read.map((r) => r.car?.vin), extras.map(() => VIN));
});

browserTest('a car whose VIN shares a box with the similar cars still opens', async () => {
  const [{ car }] = await readAll([
    { page: `<header>${ACCORD}</header><div><p>VIN: ${VIN}</p><section>${similar(1)}${similar(2)}</section></div>` },
  ]);
  assert.equal(car.vin, VIN);
});

browserTest('lists, reviews and sold cars are not taken for one car', async () => {
  const listTitle = '<h1>Used 2019 Honda Accord for Sale</h1>';
  const cards = (vins) => [1, 2, 3].map((n) => `<div><div>2019 Honda Accord Sport</div><p>Price $1${n},000</p><p>Mileage: 4${n},000</p>
    ${vins ? `<p>VIN: ${vinNo(n)}</p>` : ''}<a href="https://dealer.example/inventory/${n}">View Details</a></div>`).join('');
  const read = await readAll([
    { page: listTitle + cards(false) },
    { page: jsonLd({ ...CAR_DATA, vehicleIdentificationNumber: vinNo(1) }) + listTitle + cards(true) },
    { page: `<h1>Used Cars for Sale</h1>${similar(1)}` },
    { page: `${listTitle}${similar(1)}` },
    { page: `<h1>Used 2019 Honda Accord in Tampa, FL</h1><p>12 in stock. Search by VIN or stock number. Some stock photos.</p>${cards(true)}` },
    { page: `<h1>Used 2019 Honda Accord in Tampa, FL</h1><p>Price and mileage filters</p>${cards(false)}` },
    { page: '<h1>2026 Honda Civic</h1><p>Starting price: $24,000</p><p>36 miles per gallon</p>' },
    { page: '<h1>2024 Honda Civic Review</h1><p>Price: $25,000</p><p>Mileage: 36</p><p>Stock: A12</p>' },
    { page: '<title>2019 Honda Accord Sport</title><h1>This vehicle is no longer available</h1>', name: `used-${VIN}` },
  ]);
  assert.deepEqual(read.map((r) => r.problem), ['many', 'many', 'none', 'none', 'many', 'many', 'none', 'none', 'none']);
});

browserTest('a web address with a stray % does not stop the pull', async () => {
  const [{ car }] = await readAll([{ page: CAR_TEXT, query: '?q=100%' }]);
  assert.equal(car.vin, VIN);
});

browserTest('after an expired login the same car can be pulled again', async () => {
  const panel = await openPanel({ page: CAR_TEXT, sameResult: true });
  await panel.pull();
  panel.pulls[0].reply({ ok: false, authExpired: true });
  await tick();
  await panel.pull();
  assert.equal(panel.pulls.length, 2);
});

browserTest('a message goes away once a car opens', async () => {
  const panel = await openPanel({ page: CAR_TEXT });
  panel.context.showPullMessage('old message');
  await panel.pull();
  assert.equal(panel.message(), '');
  panel.context.showPullMessage('old message');
  panel.context.switchView('list');
  assert.equal(panel.message(), '');
});

test('a tab that cannot be read shows a message, and no other tab is used instead', async () => {
  const chromePage = await openPanel({ url: 'chrome://extensions' });
  await chromePage.pull();
  assert.match(chromePage.message(), /Open a car's page/);
  assert.equal(chromePage.pulls.length, 0);

  const blocked = await openPanel({ scriptError: true });
  await blocked.pull();
  assert.match(blocked.message(), /Could not read this page/);
  assert.equal(blocked.byId('pullCarBtn').disabled, false);
});

browserTest('a second click while the car is loading does not pull it twice', async () => {
  const panel = await openPanel({ page: CAR_TEXT, sameResult: true });
  await panel.pull();
  await panel.pull();
  assert.equal(panel.pulls.length, 1);
  panel.pulls[0].reply({ ok: true, fields: {}, images: [] });
  await panel.pull();
  assert.equal(panel.pulls.length, 2, 'once loaded, it can be pulled again');
});

browserTest('the inventory list still works, and a card click sends what it always sent', async () => {
  const panel = await openPanel({ page: INVENTORY });
  await panel.scrape();
  const cards = panel.byId('listGrid').children;
  assert.equal(cards.length, 6);
  cards[2].listeners.click();
  assert.deepEqual(JSON.parse(JSON.stringify(panel.pulls[0].message)), {
    type: 'FETCH_DETAIL_VIA_API', detailUrl: 'https://dealer.example/inventory/car-3',
  });
  panel.pulls[0].reply({ ok: true, fields: {}, images: [] });
  assert.deepEqual(panel.fields(), {
    title: '2020 Toyota Corolla LE', year: '', make: '', model: '', price: '$13,000', mileage: '43,000 miles', vin: vinNo(3),
  });
});

browserTest('a late answer for one car never lands in the next one', async () => {
  const panel = await openPanel({ page: INVENTORY });
  await panel.scrape();
  const cards = panel.byId('listGrid').children;
  cards[0].listeners.click();
  cards[1].listeners.click();
  panel.pulls[1].reply({ ok: true, fields: { VIN: vinNo(2) }, images: [] });
  panel.pulls[0].reply({ ok: true, fields: { VIN: vinNo(1) }, images: [] });
  assert.equal(panel.fields().vin, vinNo(2));
});

test('service worker: the VIN goes to the server only when the panel sends one', async () => {
  const bodies = [];
  let onMessage;
  const ignored = { addListener() {} };
  vm.runInNewContext(fs.readFileSync(path.join(EXTENSION, 'service_worker.js'), 'utf8'), {
    chrome: {
      runtime: { onMessage: { addListener: (f) => (onMessage = f) }, onInstalled: ignored },
      action: { onClicked: ignored }, storage: { local: { get: async () => ({ mf_token: 't' }) } },
    },
    fetch: async (url, options) => {
      if (url.endsWith('/fb/scrape_url')) bodies.push(JSON.parse(options.body));
      return { ok: true, status: 200, json: async () => ({ images: [] }) };
    },
    console: quiet, AbortSignal,
  });
  const detailUrl = 'https://dealer.example/car';
  const send = (extra) => new Promise((resolve) => onMessage({ type: 'FETCH_DETAIL_VIA_API', detailUrl, ...extra }, {}, resolve));
  await send({});
  await send({ vin: VIN });
  assert.deepEqual(bodies, [{ url: detailUrl }, { url: detailUrl, vin: VIN }]);
});
