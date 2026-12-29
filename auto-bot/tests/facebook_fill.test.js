// facebook_fill.js must only type into a box whose own label matches, and must never click Next or Publish.
// Runs the real script in headless Chrome or Edge on a copy of Facebook's form markup. No packages needed:
//   node --test tests/facebook_fill.test.js
// Set CHROME_PATH if the browser is somewhere unusual.
//
// The first screen (VIN, Vehicle type, Year, Make, Model, Price, Description) is copied from Facebook on
// 2026-12-28. The fields added by picking Car/Truck are modelled on what the script already expected.
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const SCRIPT = path.join(__dirname, '..', 'extension', 'facebook_fill.js');
const BROWSER = [
  process.env.CHROME_PATH,
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/usr/bin/google-chrome',
  '/usr/bin/chromium',
].find((p) => p && fs.existsSync(p));

const VIN = 'W1NKM4HB1VF000001';
const CAR = {
  year: '2027', make: 'Mercedes-Benz', model: 'GLC 300', price: '$53,883', mileage: '12,345', vin: VIN,
  condition: 'Used', bodyType: 'SUV', exteriorColor: 'White', interiorColor: 'Red', fuelType: 'Gasoline',
  description: 'BLACK 2027 MERCEDES-BENZ GLC 300. Year, make, model, price, VIN and mileage below.',
};

// Runs in the page, before facebook_fill.js.
function mockFacebook({ listing, options }) {
  const lists = {
    'Vehicle type': ['Car/Truck', 'Motorcycle', 'Other'],
    Year: ['2027', '2026', '2025'],
    Make: ['BMW', 'Mercedes-Benz', 'Toyota'],
    'Body style': ['Sedan', 'SUV'],
    'Exterior color': ['Off white', 'White', 'Red', 'Black'],
    'Interior color': ['Off white', 'Red', 'Black'],
    'Vehicle condition': ['Excellent', 'Very good', 'Good'],
    'Fuel type': ['Plug-in hybrid', 'Hybrid', 'Gasoline'],
  };
  const result = (window.result = { picked: {}, forbidden: 0, done: false });
  let id = 0;
  let shared;
  let fading;
  const html = (s) => Object.assign(document.createElement('div'), { innerHTML: s }).firstElementChild;

  function box(name, tag = 'input', attrs = 'type="text"') {
    const own = !(options.unlabelled || []).includes(name);
    const mirror = tag === 'textarea' ? '<div aria-hidden="true">VIN<br></div>' : '';
    const inner = `<div>${mirror}<span id="s${++id}">${name}</span><${tag} data-box="${name}" ${attrs}></${tag}></div>`;
    return html(own ? `<div><label>${inner}</label></div>` : `<div><div>${inner}</div></div>`);
  }

  function dropdown(name) {
    const focusable = options.unfocusable === name ? '' : 'tabindex="0"';
    const el = html(`<div><label role="combobox" aria-haspopup="listbox" aria-labelledby="s${++id}" ${focusable}>
      <div><span id="s${id}">${name}</span><div tabindex="-1"></div></div></label></div>`);
    el.firstElementChild.addEventListener('click', () => {
      const close = (p) => (options.listsStayMounted ? (p.hidden = true) : p.remove());
      if (!options.popupsStayOpen) document.querySelectorAll('.popup').forEach(close);
      clearTimeout(fading);
      const search = options.searchable === name ? '<input type="text" data-search>' : '';
      const fresh = html(`<div class="popup" role="dialog">${search}<div role="listbox"></div></div>`);
      const popup = options.sharedListFades ? (shared ??= fresh) : fresh;
      const list = popup.querySelector('[role="listbox"]');
      const show = (filter) => {
        list.replaceChildren();
        for (const text of lists[name].filter((t) => t.toLowerCase().includes(filter.toLowerCase()))) {
          const option = html(`<div role="option">${text}</div>`);
          option.addEventListener('click', () => {
            result.picked[name] = text;
            if (options.sharedListFades) fading = setTimeout(() => popup.remove(), 600);
            else close(popup);
            if (name === 'Vehicle type' && text === 'Car/Truck' && !options.staysShort) setTimeout(addCarFields, 700);
          });
          list.append(option);
        }
      };
      show(search ? '\u0000' : ''); // a searchable list is empty until something is typed
      popup.querySelector('[data-search]')?.addEventListener('input', (e) => show(e.target.value));
      document.body.append(popup);
    });
    return el;
  }

  const form = document.querySelector('[role="form"] > div');
  const make = box('Make');
  const vin = box('VIN', 'input', 'type="text" maxlength="17"');
  function addCarFields() {
    vin.replaceWith(box('VIN', 'input', 'type="text" maxlength="17"')); // redrawn empty
    make.replaceWith(dropdown('Make'));
    form.append(box('Mileage'));
    for (const name of ['Body style', 'Exterior color', 'Interior color', 'Vehicle condition', 'Fuel type']) {
      form.append(dropdown(name));
    }
    form.append(html(`<div><label>This vehicle has a clean title<input type="checkbox" data-clean ${options.cleanTitleTicked ? 'checked' : ''}></label></div>`));
  }

  form.append(
    ...(options.decoys || []).map((name) => box(name)),
    vin,
    dropdown('Vehicle type'),
    html('<div><h2>About this vehicle</h2><span>Year, make, model, price, mileage and description</span></div>'),
    html('<div><label><span>Location</span><input type="text" role="combobox" aria-label="Location" data-box="Location"></label></div>'),
    dropdown('Year'), make, box('Model'), box('Price'), box('Description', 'textarea', ''),
    html('<div><input type="checkbox" role="switch" aria-label="Promote listing after publish" data-promote></div>'),
  );
  for (const name of ['Next', 'Publish']) {
    const button = html(`<div role="button" aria-label="${name}" tabindex="0">${name}</div>`);
    button.addEventListener('click', () => result.forbidden++);
    form.parentElement.append(button);
  }

  // Facebook drops spaces from the VIN and keeps 17 characters.
  document.addEventListener('input', (e) => {
    if (e.target.dataset.box !== 'VIN') return;
    const clean = e.target.value.replace(/\s/g, '').slice(0, 17);
    if (clean !== e.target.value) e.target.value = clean;
  }, true);

  const log = console.log;
  console.log = (...args) => {
    log(...args);
    if (!args.includes('Fill routine completed.') && !args.includes('No car sent, leaving the form alone.')) return;
    setTimeout(finish, 2000); // late enough to catch a click made after the fill
  };
  function finish() {
    const checked = (selector) => document.querySelector(selector)?.checked ?? null;
    Object.assign(result, {
      done: true,
      boxes: Object.fromEntries([...document.querySelectorAll('[data-box]')].map((b) => [b.dataset.box, b.value])),
      cleanTitle: checked('[data-clean]'),
      promote: checked('[data-promote]'),
    });
    document.getElementById('result').textContent = encodeURIComponent(JSON.stringify(result));
  }
  window.chrome = { runtime: { sendMessage: (msg, reply) => reply({ listing }) } };
}

// `car` overrides fields of CAR. null means no car was sent.
function fill(car = {}, options = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'fb-fill-'));
  try {
    const input = JSON.stringify({ listing: car && { ...CAR, ...car }, options });
    fs.writeFileSync(path.join(dir, 'form.html'), `<!doctype html><meta charset="utf-8">
      <style>input,textarea,label{display:inline-block;min-width:80px;min-height:20px}</style>
      <div role="main"><div><div aria-label="Marketplace" role="form"><div></div></div></div></div><pre id="result"></pre>
      <script>(${mockFacebook})(${input})</script><script>${fs.readFileSync(SCRIPT, 'utf8')}</script>`);
    const dom = execFileSync(BROWSER, [
      '--headless=new', '--disable-gpu', '--no-first-run', `--user-data-dir=${path.join(dir, 'profile')}`,
      '--virtual-time-budget=60000', '--dump-dom', `file:///${path.join(dir, 'form.html').replace(/\\/g, '/')}`,
    ], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 60000 });
    const text = dom.match(/<pre id="result">([^<]*)<\/pre>/)[1];
    assert.ok(text, 'the fill never finished');
    return JSON.parse(decodeURIComponent(text));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  }
}

const browserTest = (name, body) => test(name, { skip: BROWSER ? false : 'Chrome or Edge not found' }, body);

browserTest('every field gets its own value, and Next and Publish are never clicked', () => {
  const r = fill();
  assert.deepEqual(r.boxes, {
    VIN, Location: '', Model: 'GLC 300', Price: '53883', Description: CAR.description, Mileage: '12345',
  });
  assert.deepEqual(r.picked, {
    'Vehicle type': 'Car/Truck', Year: '2027', Make: 'Mercedes-Benz', 'Body style': 'SUV',
    'Exterior color': 'White', 'Interior color': 'Red', 'Vehicle condition': 'Good', 'Fuel type': 'Gasoline',
  });
  assert.equal(r.promote, false);
  assert.equal(r.forbidden, 0);
});

browserTest('boxes without their own label stay empty, and nothing lands in another box', () => {
  const r = fill({}, { unlabelled: ['Price', 'Model', 'Mileage', 'Description'] });
  assert.deepEqual(r.boxes, { VIN, Location: '', Model: '', Price: '', Description: '', Mileage: '' });
});

browserTest('a box whose label only contains the wanted word is left alone', () => {
  const decoys = ['VIN history', 'Model year', 'Original price', 'Mileage notes', 'Short description'];
  const { boxes } = fill({}, { decoys });
  for (const name of decoys) assert.equal(boxes[name], '', name);
  assert.equal(boxes.VIN, VIN);
  assert.equal(boxes.Price, '53883');
});

browserTest('dropdowns prefer the exact option over one that contains it', () => {
  assert.equal(fill({ fuelType: 'Hybrid' }).picked['Fuel type'], 'Hybrid');
});

browserTest('a color Facebook does not list stays empty instead of picking a similar one', () => {
  assert.equal(fill({ interiorColor: 'White' }).picked['Interior color'], undefined);
});

browserTest('a dropdown left open does not receive the next value', () => {
  const { picked } = fill({ exteriorColor: 'Burgundy', interiorColor: 'Black' }, { popupsStayOpen: true });
  assert.equal(picked['Exterior color'], undefined);
  assert.equal(picked['Interior color'], 'Black');
});

browserTest('a closed list that is only hidden is never picked from', () => {
  const { picked } = fill({}, { listsStayMounted: true });
  assert.equal(picked['Exterior color'], 'White');
  assert.equal(picked['Interior color'], 'Red');
});

browserTest('one list shared by every dropdown still works while it fades out', () => {
  const { picked } = fill({}, { sharedListFades: true });
  assert.equal(picked['Body style'], 'SUV');
  assert.equal(picked['Interior color'], 'Red');
  assert.equal(picked['Fuel type'], 'Gasoline');
});

browserTest('a mileage of 300 or more is used as it is, and the description is not changed', () => {
  for (const [mileage, condition, typed] of [
    ['12,345 miles', 'Like New', '12345'], ['300', 'New', '300'], ['301 miles', 'Used', '301'], ['54k miles', 'Used', '54000'],
    ['Mileage: 54,233', 'Used', '54233'],
  ]) {
    const { boxes } = fill({ mileage, condition });
    assert.equal(boxes.Mileage, typed, `${mileage}, ${condition}`);
    assert.equal(boxes.Description, CAR.description, `${mileage}, ${condition}`);
  }
});

browserTest('a mileage under 300 is typed as 300, and the description gives the real one', () => {
  for (const [mileage, condition, actual] of [
    ['12 miles', 'New', '12'], ['299', 'Used', '299'], ['1', 'Used', '1'], ['12.5 mi', 'New', '12.5'],
  ]) {
    const { boxes } = fill({ mileage, condition });
    assert.equal(boxes.Mileage, '300', `${mileage}, ${condition}`);
    assert.equal(boxes.Description, `${CAR.description}\n\nActual miles: ${actual}`, `${mileage}, ${condition}`);
  }
  assert.equal(fill({ mileage: '12', description: '' }).boxes.Description, 'Actual miles: 12');
});

browserTest('a mileage of 0 is typed as 300, with no note in the description', () => {
  for (const [mileage, condition] of [['0', 'New'], ['0 miles', 'Used']]) {
    const { boxes } = fill({ mileage, condition });
    assert.equal(boxes.Mileage, '300', `${mileage}, ${condition}`);
    assert.equal(boxes.Description, CAR.description, `${mileage}, ${condition}`);
  }
});

browserTest('a mileage that cannot be read for sure is left empty', () => {
  for (const mileage of ['1 owner, 54,233 miles', 'Call 555-1234', '10-15k miles', '12 345 miles', '12,345 km']) {
    assert.equal(fill({ mileage, condition: 'New' }).boxes.Mileage, '', mileage);
  }
});

browserTest('without a mileage only a new car gets 300, and the rest stay empty', () => {
  for (const [condition, typed] of [['New', '300'], ['Like New', ''], ['Certified Pre-Owned', ''], ['Used', ''], ['', '']]) {
    const { boxes } = fill({ mileage: '', condition });
    assert.equal(boxes.Mileage, typed, `condition: "${condition}"`);
    assert.equal(boxes.Description, CAR.description);
  }
});

browserTest('the clean title box is never ticked or unticked', () => {
  assert.equal(fill().cleanTitle, false);
  assert.equal(fill({}, { cleanTitleTicked: true }).cleanTitle, true);
});

browserTest('nothing is filled or ticked when no car was sent', () => {
  const r = fill(null);
  assert.deepEqual(r.picked, {});
  assert.deepEqual(Object.values(r.boxes).filter(Boolean), []);
  assert.ok(!r.cleanTitle);
});

test('service worker: each Facebook tab gets the car sent to it, and a tab opened by hand gets none', async () => {
  let onMessage;
  let tabs = 0;
  const ignored = { addListener() {} };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '..', 'extension', 'service_worker.js'), 'utf8'), {
    chrome: {
      runtime: { onMessage: { addListener: (f) => (onMessage = f) }, onInstalled: ignored },
      action: { onClicked: ignored },
      tabs: {
        create: async () => {
          const id = ++tabs;
          await new Promise((resolve) => setTimeout(resolve, 50)); // the form can ask before this is done
          return { id };
        },
      },
    },
    console: { log() {}, warn() {}, error() {} },
  });
  const send = (msg, sender = {}) => new Promise((resolve) => onMessage(msg, sender, resolve));
  const carIn = async (id) => (await send({ type: 'FB_GET_VEHICLE_DATA' }, { tab: { id } })).listing;
  await send({ type: 'FB_OPEN_MARKETPLACE', payload: { vin: 'A' } });
  await send({ type: 'FB_OPEN_MARKETPLACE', payload: { vin: 'B' } });
  assert.equal((await carIn(1)).vin, 'A');
  assert.equal((await carIn(2)).vin, 'B');
  assert.equal(await carIn(3), null);
});

browserTest('the VIN box stays empty when its label is missing or the car has no real VIN', () => {
  assert.equal(fill({}, { unlabelled: ['VIN'] }).boxes.VIN, '');
  for (const vin of ['', 'STOCK123', 'BLACK2027MERCEDES'.replace('B', 'O')]) {
    assert.equal(fill({ vin }).boxes.VIN, '', `vin: "${vin}"`);
  }
});

browserTest('Make is typed when the form shows it as a text box', () => {
  const r = fill({}, { staysShort: true });
  assert.equal(r.boxes.Make, 'Mercedes-Benz');
  assert.equal(r.boxes.VIN, VIN);
});

browserTest("Make's own search box is used to find the option", () => {
  assert.equal(fill({}, { searchable: 'Make' }).picked.Make, 'Mercedes-Benz');
});

browserTest('a dropdown that does not take focus never types into the box used before it', () => {
  const r = fill({}, { unfocusable: 'Make' });
  assert.equal(r.boxes.Price, '53883');
  assert.equal(r.picked.Make, 'Mercedes-Benz');
});
