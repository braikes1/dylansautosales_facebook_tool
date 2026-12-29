// panel.js

const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

const API = 'https://dylansautosales-facebook-tool.onrender.com';

// Max concurrent /fb/scrub_image requests in flight during a batch scrub.
const SCRUB_CONCURRENCY_LIMIT = 3;

// Runs `worker` over `items` with at most `limit` concurrently in flight.
// Order of `items` is preserved for dispatch (worker N+1 starts only after
// a slot frees up); a worker throwing does not stop the remaining queue.
async function runWithConcurrencyLimit(items, limit, worker) {
  let nextIndex = 0;
  async function runNext() {
    while (nextIndex < items.length) {
      const index = nextIndex++;
      try {
        await worker(items[index], index);
      } catch (e) {
        console.warn("[runWithConcurrencyLimit] worker failed", e);
      }
    }
  }
  const poolSize = Math.min(limit, items.length);
  await Promise.all(Array.from({ length: poolSize }, runNext));
}

let state = {
  results: [],
  detail: null,
  activeView: "start",
};

// "Scrape this page" and its list are hidden, not deleted: "Pull this car" is the
// only way to pull. true shows them again.
const SHOW_LIST = false;

// ── AUTH GATE — runs before init() ────────────────────────────────────────────

function showAuthView(id) {
  // Hide all auth views and scraper main
  $$('.auth-view').forEach(v => v.classList.remove('active'));
  document.getElementById('scraper-main').hidden = true;
  document.getElementById('scrapeBtn').hidden = true;
  document.getElementById('logoutBtn').hidden = true;
  // Show requested auth view
  const el = document.getElementById(id);
  if (el) el.classList.add('active');
}

function showScraper() {
  $$('.auth-view').forEach(v => v.classList.remove('active'));
  document.getElementById('scraper-main').hidden = false;
  document.getElementById('scrapeBtn').hidden = !SHOW_LIST;
  document.getElementById('backToList').hidden = !SHOW_LIST;
  document.getElementById('logoutBtn').hidden = false;
}

async function verifyAndRoute(token) {
  showAuthView('view-auth-loading');
  try {
    const resp = await fetch(`${API}/auth/verify`, {
      headers: { 'Authorization': `Bearer ${token}` }
    });
    if (resp.status === 401) {
      // Token invalid/expired — clear and show login
      await chrome.storage.local.remove('mf_token');
      showAuthView('view-login');
      return;
    }
    if (!resp.ok) throw new Error(`verify ${resp.status}`);
    const { tier } = await resp.json();
    if (tier === 'standard') {
      showScraper();
      init(); // ← only entry point into the scraping UI
    } else {
      showAuthView('view-no-sub');
    }
  } catch {
    // Network error — re-show login with a message
    showAuthView('view-login');
    const err = document.getElementById('loginError');
    err.textContent = 'Could not reach the server. Check your connection and try again.';
    err.hidden = false;
  }
}

async function handleLogin() {
  const email    = document.getElementById('loginEmail').value.trim();
  const password = document.getElementById('loginPassword').value;
  const btn      = document.getElementById('loginBtn');
  const label    = btn.querySelector('.btn-label');
  const spinner  = btn.querySelector('.btn-spinner');
  const errEl    = document.getElementById('loginError');

  if (!email || !password) {
    errEl.textContent = 'Please enter your email and password.';
    errEl.hidden = false;
    return;
  }

  btn.disabled = true;
  label.textContent = 'Signing in…';
  spinner.hidden = false;
  errEl.hidden = true;

  try {
    const resp = await fetch(`${API}/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password })
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.ok && data.token) {
      await chrome.storage.local.set({ mf_token: data.token });
      await verifyAndRoute(data.token);
    } else {
      errEl.textContent = data.detail || 'Invalid email or password.';
      errEl.hidden = false;
    }
  } catch {
    errEl.textContent = 'Could not reach the server. The service may be starting up — please try again in 20 seconds.';
    errEl.hidden = false;
  } finally {
    btn.disabled = false;
    label.textContent = 'Log in';
    spinner.hidden = true;
  }
}

function handleLogout() {
  chrome.storage.local.remove('mf_token');
  document.getElementById('loginEmail').value = '';
  document.getElementById('loginPassword').value = '';
  document.getElementById('loginError').hidden = true;
  showAuthView('view-login');
}

// The server answered 401: the saved token expired or is no longer valid.
// Forget it and ask the user to sign in again.
async function expireSession() {
  await chrome.storage.local.remove('mf_token');
  switchView('list');
  showAuthView('view-login');
  const err = document.getElementById('loginError');
  err.textContent = 'Your session has expired. Please sign in again.';
  err.hidden = false;
}

// Wire up auth UI
document.getElementById('loginBtn').addEventListener('click', handleLogin);
document.getElementById('loginEmail').addEventListener('keydown', e => { if (e.key === 'Enter') handleLogin(); });
document.getElementById('loginPassword').addEventListener('keydown', e => { if (e.key === 'Enter') handleLogin(); });
document.getElementById('logoutBtn').addEventListener('click', handleLogout);
document.getElementById('noSubLogoutBtn').addEventListener('click', handleLogout);

// Boot: check for saved token
chrome.storage.local.get('mf_token', ({ mf_token }) => {
  if (mf_token) {
    verifyAndRoute(mf_token);
  } else {
    showAuthView('view-login');
  }
});

// ── END AUTH GATE ─────────────────────────────────────────────────────────────

function init() {
  $("#scrapeBtn").addEventListener("click", scrapeCurrentPage);
  $("#pullCarBtn").addEventListener("click", pullCurrentCar);
  $("#backToList").addEventListener("click", () => switchView("list"));
  $("#btnSendFacebook").addEventListener("click", sendToFacebookFromDetail);
  $("#btnDownloadSelected").addEventListener("click", onDownloadSelectedClick);
  $("#btnScrubSelected").addEventListener("click", onScrubSelectedClick);
  $("#btnDeleteSelected").addEventListener("click", onDeleteSelectedClick);
  renderList();
  renderDetail();
}

/* ========== SCRAPING CURRENT PAGE ========== */

async function pickTargetTab() {
  const active = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  let t = active.find((tab) => /^https?:/i.test(tab.url || ""));
  if (t) return t;
  const httpTabs = await chrome.tabs.query({ lastFocusedWindow: true });
  t = httpTabs.find((tab) => /^https?:/i.test(tab.url || ""));
  if (t) return t;
  const all = await chrome.tabs.query({});
  return all.find((tab) => /^https?:/i.test(tab.url || "")) || null;
}

async function scrapeCurrentPage() {
  const tab = await pickTargetTab();
  if (!tab?.id) {
    alert("Open a dealership page (not a PDF or Chrome page) and try again.");
    return;
  }
  try {
    const [inj] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: scrapeVehiclesOnPage,
    });
    const result = inj?.result || [];
    state.results = Array.isArray(result) ? result : [];
    renderList();
    switchView("list");
  } catch (err) {
    console.error("Scrape failed:", err);
    alert("Could not scrape this page.");
  }
}

/* ========== PULL THE CAR ON THE CURRENT PAGE ========== */

function showPullMessage(text) {
  $("#pullMessage").textContent = text;
  $("#pullMessage").hidden = !text;
}

// Opens the vehicle page in the current tab in the same detail view as a list card.
async function pullCurrentCar() {
  const btn = $("#pullCarBtn");
  showPullMessage("");
  btn.disabled = true;
  try {
    // Only the tab the user is looking at: another tab would be the wrong car.
    const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    if (!/^https?:/i.test(tab?.url || "")) {
      showPullMessage("Open a car's page on a dealer website, then click Pull this car.");
      return;
    }
    const [inj] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: readVehicleOnPage,
    });
    const { car, problem } = inj?.result || {};
    if (car) {
      // Already pulling this page: a second click must not pay for it twice.
      if (state.detail?.loading && state.detail.url === car.detailUrl) switchView("detail");
      else openDetailFor(car);
    } else if (problem === "many") {
      showPullMessage("This page shows more than one car. Open the page of the car you want, then click Pull this car.");
    } else {
      showPullMessage("This doesn't look like a car's page. Open the page of one car, then click Pull this car.");
    }
  } catch (err) {
    console.error("Pull failed:", err);
    showPullMessage("Could not read this page. Reload it and try again.");
  } finally {
    btn.disabled = false;
  }
}

/* ========== RENDER: LIST VIEW ========== */

function renderList() {
  const grid = $("#listGrid");
  const empty = $("#listEmpty");
  grid.innerHTML = "";
  if (!state.results.length) {
    empty.hidden = false;
    return;
  }
  empty.hidden = true;
  state.results.forEach((v, idx) => {
    const card = document.createElement("div");
    card.className = "card";
    card.dataset.index = String(idx);
    card.addEventListener("click", () => {
      $$("div.card").forEach((c) => c.classList.remove("card-active"));
      card.classList.add("card-active");
      openDetailFor(v);
    });

    const img = document.createElement("img");
    img.className = "card-thumb";
    img.alt = v.title || "Vehicle";
    img.src = v.image ||
      "data:image/svg+xml;charset=utf-8," +
        encodeURIComponent(
          `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200">
             <rect width="100%" height="100%" fill="#f2f2f7"/>
             <text x="50%" y="50%" dominant-baseline="middle" text-anchor="middle"
                   font-family="sans-serif" font-size="13" fill="#aeaeb2">No image</text>
           </svg>`
        );

    const meta = document.createElement("div");
    meta.className = "card-meta";

    // Show only the vehicle name — no price
    const title = document.createElement("div");
    title.className = "card-title";
    title.textContent = v.title || "Unknown Vehicle";

    meta.appendChild(title);
    card.appendChild(img);
    card.appendChild(meta);
    grid.appendChild(card);
  });
}

/* ========== DETAIL VIEW ========== */

function switchView(name) {
  if (name === "list" && !SHOW_LIST) name = "start";
  state.activeView = name;
  showPullMessage("");
  $("#view-start").classList.toggle("active", name === "start");
  $("#view-list").classList.toggle("active", name === "list");
  $("#view-detail").classList.toggle("active", name === "detail");
}

// The spinner from panel.html. A failed pull writes its message over it.
const DETAIL_SPINNER = $("#detailLoading").innerHTML;

function renderDetail() {
  const loading = $("#detailLoading");
  const content = $("#detailContent");
  if (!state.detail) {
    loading.hidden = false;
    content.hidden = true;
    return;
  }
  if (state.detail.loading) {
    loading.innerHTML = DETAIL_SPINNER;
    loading.hidden = false;
    content.hidden = true;
    return;
  }
  if (state.detail.apiError) {
    loading.innerHTML = `<span style="color:#ef4444;">⚠ This car could not be pulled.<br><br>Check your internet connection, then click ${state.detail.base.pageTitle !== undefined ? "Pull this car" : "the vehicle card"} to try again.</span>`;
    loading.hidden = false;
    content.hidden = true;
    return;
  }

  const { base, fields, images } = state.detail;
  loading.hidden = true;
  content.hidden = false;

  // year, make, model and pageTitle exist only on a car pulled from its own page
  const year  = fields.Year  || base.year  || "";
  const make  = fields.Make  || base.make  || "";
  const model = fields.Model || base.model || "";
  const fallbackTitle =
    base.title ||
    (!(year && make && model) && base.pageTitle) ||
    `${year} ${make} ${model}`.trim();

  $("#field-title").value       = fields.Title || fallbackTitle || "";
  $("#field-year").value        = year;
  $("#field-make").value        = make;
  $("#field-model").value       = model;
  $("#field-price").value       = fields.Price || base.price || "";
  $("#field-mileage").value     = fields.Mileage || base.mileage || "";
  $("#field-vin").value         = fields.VIN || base.vin || "";
  $("#field-bodyType").value    = fields["Body Type"] || "";
  $("#field-extColor").value    = fields["Exterior Color"] || "";
  $("#field-intColor").value    = fields["Interior Color"] || "";
  $("#field-description").value = fields.Description || "";

  renderPhotos(images || []);
}

function renderPhotos(urls) {
  const grid = $("#photosGrid");
  grid.innerHTML = "";
  const scrubStatus = $("#scrubStatus");
  if (scrubStatus) scrubStatus.hidden = true;
  hideScrubNotice();
  const clean = [...new Set(urls.filter((u) => typeof u === "string" && u))];
  clean.forEach((url) => {
    const item = document.createElement("div");
    item.className = "photo-item";
    item.dataset.originalUrl = url; // preserved so scrub can restore the original
    // One idempotency key per photo, minted up front so every attempt on this
    // photo carries the same one.
    item.dataset.scrubRequestId = newRequestId();
    const img = document.createElement("img");
    img.src = url;
    img.alt = "Vehicle photo";
    item.appendChild(img);

    // Selected-state checkmark badge. Hidden by default via CSS
    // (.photo-item.selected .photo-selected-badge), shown purely by the
    // parent's class — no listener of its own, it's not a click target.
    const badge = document.createElement("span");
    badge.className = "photo-selected-badge";
    badge.textContent = "✓";
    badge.setAttribute("aria-hidden", "true");
    item.appendChild(badge);

    // There is no per-photo delete control anymore — deleting is a top-level
    // action (the trash button) that acts on the current selection. Clicking
    // anywhere on the tile just toggles selection.
    item.addEventListener("click", () => {
      item.classList.toggle("selected");
      refreshPhotoActionButtons();
    });
    grid.appendChild(item);
  });
  refreshPhotosCountBadge();
  refreshPhotoActionButtons();
}

// Hoisted out of renderPhotos so onDeleteSelectedClick() can also call it
// after removing tiles directly, without needing renderPhotos' closure.
function refreshPhotosCountBadge() {
  const grid = $("#photosGrid");
  const count = $("#photosCount");
  if (!grid || !count) return;
  const n = grid.querySelectorAll("img").length;
  count.textContent = n ? `${n} photo${n === 1 ? "" : "s"}` : "No photos";
}

/* ========== DETAIL FLOW ========== */

function openDetailFor(vehicle) {
  if (!vehicle.detailUrl) {
    alert("No detail link for this vehicle.");
    return;
  }
  const detail = {
    base: vehicle,
    fields: {},
    images: [],
    url: vehicle.detailUrl,
    html: "",
    loading: true,
    apiError: null,
  };
  state.detail = detail;
  switchView("detail");
  renderDetail();
  // Fire and forget: shows "N scrubs left" before the user reaches for the
  // toggle, so a batch isn't started blind.
  refreshUsageStatus();
  chrome.runtime.sendMessage(
    { type: "FETCH_DETAIL_VIA_API", detailUrl: vehicle.detailUrl, vin: vehicle.pageVin || undefined },
    (resp) => {
      if (resp && resp.authExpired) {
        if (state.detail === detail) state.detail = null; // so it can be pulled again after signing in
        expireSession();
        return;
      }
      // Another car was opened meanwhile: this answer must not land in it.
      if (state.detail !== detail) return;
      if (!resp || !resp.ok) {
        const errMsg = (resp && resp.error) ? resp.error : "Could not reach the local API server.";
        console.error("AI detail fetch failed:", resp);
        state.detail.loading = false;
        state.detail.fields = {};
        state.detail.images = [];
        state.detail.apiError = errMsg;
        renderDetail();
        return;
      }
      state.detail.loading = false;
      state.detail.fields = resp.fields || {};
      state.detail.images = resp.images || [];
      state.detail.html = resp.html || "";
      renderDetail();
    }
  );
}

/* ========== SCRUB QUOTA + UPSELL ========== */

// Latest known metering position, from GET /usage/status or the `usage` block
// on a scrub response. Advisory only — the server is always the authority.
let usageState = null;

function newRequestId() {
  if (self.crypto && typeof self.crypto.randomUUID === "function") {
    return self.crypto.randomUUID();
  }
  return `mf-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

async function authHeaders() {
  const { mf_token } = await chrome.storage.local.get("mf_token");
  return mf_token ? { Authorization: `Bearer ${mf_token}` } : {};
}

function renderScrubQuota() {
  const el = $("#scrubQuota");
  if (!el) return;
  if (!usageState) { el.hidden = true; return; }

  const limit     = usageState.limit || 0;
  const remaining = usageState.remaining || 0;
  const credits   = usageState.credits || 0;

  const bits = [];
  if (limit) bits.push(`${remaining} of ${limit} scrubs left this period`);
  if (credits) bits.push(`${credits} credit${credits === 1 ? "" : "s"}`);
  if (!bits.length) { el.hidden = true; return; }

  el.textContent = bits.join(" · ");
  el.classList.toggle("low", remaining === 0 && credits === 0);
  el.hidden = false;
}

function hideScrubNotice() {
  const n = $("#scrubNotice");
  if (!n) return;
  n.hidden = true;
  n.textContent = "";
}

// Built with textContent throughout: every string here originates server-side,
// and none of it should ever be parsed as markup.
function showScrubNotice({ title, body, packs = [], neutral = false }) {
  const n = $("#scrubNotice");
  if (!n) return;
  n.className = `scrub-notice${neutral ? " neutral" : ""}`;
  n.textContent = "";

  const t = document.createElement("div");
  t.className = "scrub-notice-title";
  t.textContent = title;
  n.appendChild(t);

  const b = document.createElement("div");
  b.className = "scrub-notice-body";
  b.textContent = body;
  n.appendChild(b);

  if (packs.length) {
    const wrap = document.createElement("div");
    wrap.className = "scrub-packs";
    packs.forEach((p) => {
      const btn = document.createElement("button");
      btn.className = "scrub-pack";
      // Prices come from the server so the extension never hardcodes one.
      btn.textContent = `${p.display_name} — ${p.price_display}`;
      btn.addEventListener("click", () => buyPack(p.id, btn));
      wrap.appendChild(btn);
    });
    n.appendChild(wrap);
  }

  n.hidden = false;
}

async function buyPack(packId, btn) {
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Opening…";
  try {
    const resp = await fetch(`${API}/billing/create-credit-checkout`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(await authHeaders()) },
      body: JSON.stringify({ pack_id: packId }),
    });
    if (resp.status === 401) {
      await expireSession();
      return;
    }
    const data = await resp.json().catch(() => ({}));

    if (resp.ok && data.checkout_url) {
      chrome.tabs.create({ url: data.checkout_url });
      btn.textContent = label;
      btn.disabled = false;
      return;
    }

    // Most likely 503: packs still carry placeholder Stripe prices. Say so
    // rather than leaving a button that silently does nothing.
    const msg = typeof data.detail === "string"
      ? data.detail
      : "Checkout isn't available right now.";
    const body = $("#scrubNotice .scrub-notice-body");
    if (body) body.textContent = msg;
    btn.textContent = label;
  } catch (e) {
    console.warn("[scrub] checkout failed", e);
    const body = $("#scrubNotice .scrub-notice-body");
    if (body) body.textContent = "Couldn't reach the server to start checkout.";
    btn.textContent = label;
    btn.disabled = false;
  }
}

// Fold the `usage` block from a 200 into the local view of the position.
function applyUsageBlock(u) {
  if (!u) return;
  usageState = {
    ...(usageState || {}),
    limit:     u.allowance_limit     ?? usageState?.limit     ?? 0,
    remaining: u.allowance_remaining ?? usageState?.remaining ?? 0,
    credits:   u.credits_balance     ?? usageState?.credits   ?? 0,
  };
  renderScrubQuota();
}

async function refreshUsageStatus() {
  try {
    const resp = await fetch(`${API}/usage/status`, { headers: await authHeaders() });
    if (resp.status === 401) {
      await expireSession();
      return;
    }
    if (!resp.ok) return;
    const b = await resp.json();
    usageState = {
      code:      b.code,
      limit:     b.allowance?.limit ?? 0,
      remaining: b.allowance?.remaining ?? 0,
      credits:   b.credits?.balance ?? 0,
      packs:     b.packs || [],
    };
    renderScrubQuota();
  } catch (e) {
    // Purely advisory — never block the panel on it.
    console.warn("[usage] status unavailable", e);
  }
}

// Render the server's block payload (§6.2). Branch on `code`, never on the
// message text.
function renderScrubBlocked(detail) {
  const code  = detail.code || "scrub_quota_exhausted";
  const resets = detail.allowance?.resets_in_days;

  let body = detail.message || "You're out of scrubs for now.";
  if (code === "scrub_quota_exhausted" && typeof resets === "number") {
    body += ` Your allowance resets in ${resets} day${resets === 1 ? "" : "s"}.`;
  }

  showScrubNotice({
    title: code === "scrub_requires_subscription"
      ? "Subscription required"
      : "Out of scrubs",
    body,
    // Buying credits can't help someone with no subscription — they couldn't
    // spend them until they resubscribe.
    packs: code === "scrub_requires_subscription" ? [] : (detail.packs || []),
  });

  if (detail.allowance) {
    usageState = {
      ...(usageState || {}),
      limit:     detail.allowance.limit ?? 0,
      remaining: detail.allowance.remaining ?? 0,
      // Only overwrite the balance if this payload actually carried one —
      // otherwise a block that omits credits would erase a known balance.
      credits:   detail.credits
        ? (detail.credits.balance ?? 0)
        : (usageState?.credits ?? 0),
    };
    renderScrubQuota();
  }
}

/* ========== SCRUB BATCH — the concurrency-limited consume_units/
   refund_units metering loop, parameterized only by which items to run.
   Called from onScrubSelectedClick() below. ========== */

// True while a batch is in flight, so a second click can't fire an
// overlapping request against the same #scrubStatus/#scrubNotice.
let scrubBatchRunning = false;

async function runScrubBatch(items) {
  hideScrubNotice();
  const headers = { "Content-Type": "application/json", ...(await authHeaders()) };
  const status = $("#scrubStatus");
  status.hidden = false;
  status.textContent = `Scrubbing ${items.length} photo${items.length > 1 ? "s" : ""}…`;

  let done = 0;
  let scrubbed = 0;
  let failed = 0;
  let blocked = null;   // the server's block payload, once one comes back

  await runWithConcurrencyLimit(items, SCRUB_CONCURRENCY_LIMIT, async (item) => {
    // Once the server has refused one photo, the rest of the queue would be
    // refused too — stop dispatching instead of firing requests we know fail.
    if (blocked) return;

    const url = item.dataset.originalUrl;
    if (!url) return;

    // Stable per photo, so toggling off and on (or re-selecting the same
    // photo later) replays the original decision server-side rather than
    // paying for the same photo twice.
    if (!item.dataset.scrubRequestId) {
      item.dataset.scrubRequestId = newRequestId();
    }

    item.classList.add("scrubbing");
    try {
      const resp = await fetch(`${API}/fb/scrub_image`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          image_url: url,
          request_id: item.dataset.scrubRequestId,
        }),
      });

      if (resp.status === 401) {
        blocked = { code: "signed_out" };
        return;
      }
      if (resp.status === 402) {
        const body = await resp.json().catch(() => ({}));
        blocked = (body && body.detail) || { code: "scrub_quota_exhausted" };
        return;
      }
      if (resp.status === 403) {
        // No subscription means no allowance at all — say zero rather than
        // leaving a stale limit from a previous session on screen.
        blocked = {
          code: "scrub_requires_subscription",
          message: "An active subscription is required to scrub photos.",
          allowance: { limit: 0, used: 0, remaining: 0 },
        };
        return;
      }
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);

      const data = await resp.json();
      applyUsageBlock(data.usage);

      if (data.scrubbed && data.scrubbed_url) {
        item.querySelector("img").src = data.scrubbed_url;
        item.classList.add("scrubbed");
        scrubbed++;
      } else if (data.status === "error") {
        // The server refunded this one, so a retry has to be a fresh charge
        // rather than replaying a decision that was already reversed.
        failed++;
        item.dataset.scrubRequestId = newRequestId();
      }
      // status === "no_watermark" is a success: nothing to remove.
    } catch (e) {
      failed++;
      console.warn("[scrub] failed for", url, e);
    } finally {
      item.classList.remove("scrubbing");
      done++;
      if (!blocked) {
        status.textContent = done < items.length
          ? `Scrubbing photos… ${done}/${items.length}`
          : `✓ ${done} processed`;
      }
    }
  });

  if (blocked?.code === "signed_out") {
    await expireSession();
    return { scrubbed, failed, blocked };
  }

  if (blocked) {
    renderScrubBlocked(blocked);
    status.textContent = scrubbed
      ? `${scrubbed} scrubbed, then stopped`
      : "Stopped";
  } else if (failed) {
    showScrubNotice({
      neutral: true,
      title: `${failed} photo${failed === 1 ? "" : "s"} couldn't be processed`,
      body: failed === items.length
        ? "The server couldn't be reached, or none of these images could be fetched. Your allowance wasn't charged for them."
        : "Those photos were left as-is and weren't charged. Toggle off and on to try them again.",
    });
    status.textContent = `✓ ${scrubbed} scrubbed, ${failed} failed`;
  }

  // Re-read the authoritative position after the batch.
  refreshUsageStatus();
  return { scrubbed, failed, blocked };
}

/* ========== PER-PHOTO SELECTION (click a tile to select it) — the download,
   Scrub, and trash buttons at the top of the panel all act on whatever's
   currently selected. Deleting is a top-level action now, not a per-tile
   control: there is no click target on the tile itself for it. ========== */

function getSelectedPhotoItems() {
  return Array.from($("#photosGrid").querySelectorAll(".photo-item.selected"));
}

function refreshPhotoActionButtons() {
  const disabled = scrubBatchRunning || getSelectedPhotoItems().length === 0;
  const dl = $("#btnDownloadSelected");
  const sc = $("#btnScrubSelected");
  const del = $("#btnDeleteSelected");
  if (dl) dl.disabled = disabled;
  if (sc) sc.disabled = disabled;
  if (del) del.disabled = disabled;
}

// Derives a download filename from whatever's currently in img.src — a
// dealer URL's path, or (post-scrub) a data: URL's declared image type.
function photoDownloadFilename(src, index) {
  let ext = "jpg";
  if (src.startsWith("data:")) {
    const m = /^data:image\/(\w+)/.exec(src);
    if (m) ext = m[1] === "jpeg" ? "jpg" : m[1];
  } else {
    try {
      const last = new URL(src, location.href).pathname.split("/").pop() || "";
      const dot = last.lastIndexOf(".");
      if (dot > -1) ext = last.slice(dot + 1).toLowerCase() || ext;
    } catch (e) {
      // Malformed URL — fall back to the .jpg default rather than failing
      // the whole download.
    }
  }
  return `marketfill-photo-${index + 1}.${ext}`;
}

// Downloads exactly what's currently displayed for each selected photo — the
// original if untouched, the scrubbed version if that photo was already
// scrubbed — with no server round-trip and no processing of its own. This is
// independent of Scrub: the two buttons act on the same selection but never
// on each other's behalf.
function onDownloadSelectedClick() {
  const items = getSelectedPhotoItems();
  if (!items.length) return;
  items.forEach((item, i) => {
    const img = item.querySelector("img");
    if (!img || !img.src) return;
    chrome.downloads.download({
      url: img.src,
      filename: photoDownloadFilename(img.src, i),
      saveAs: false,
    });
  });
}

// Runs the exact same metered batch runScrubBatch() runs for any other
// caller, scoped to whatever is currently selected.
async function onScrubSelectedClick() {
  const items = getSelectedPhotoItems();
  if (!items.length) return;

  scrubBatchRunning = true;
  refreshPhotoActionButtons();
  await runScrubBatch(items);
  scrubBatchRunning = false;
  refreshPhotoActionButtons();
}

// Removes exactly the selected tiles from the listing. Independent of
// Download/Scrub — acts on the same selection but never on their behalf, and
// they never trigger it.
function onDeleteSelectedClick() {
  const items = getSelectedPhotoItems();
  if (!items.length) return;
  items.forEach((item) => item.remove());
  refreshPhotosCountBadge();
  refreshPhotoActionButtons();
}

/* ========== DEV-ONLY: render scrub states without a live 402/403 ==========
 * Open the side panel's DevTools (right-click the panel → Inspect), then in
 * the console:
 *
 *   __mfDebug.quotaExhausted()   // 402, packs shown, batch-stopped copy
 *   __mfDebug.noSubscription()   // 403, no packs, "Subscription required"
 *   __mfDebug.partialFailure()   // neutral "N photos couldn't be processed"
 *   __mfDebug.quota(42, 100, 3)  // just the quota line: remaining, limit, credits
 *   __mfDebug.clear()            // hide the notice/quota again
 *
 * Renders through the exact same functions the real 402/403/error paths
 * call — this exercises the rendering, not a parallel copy of it. Does not
 * touch the network, the server, or enforcement_mode. Safe to leave in.
 *
 * #scrubNotice/#scrubQuota live inside #view-detail, which panel.css hides
 * (`.view { display: none }`) until switchView("detail") makes it active — so
 * each call below switches to the detail view with a synthetic vehicle first,
 * or the mutations are invisible even though they ran without error. The
 * synthetic state.detail satisfies renderDetail()'s loading/apiError checks
 * so it falls through to the normal render instead of the loading spinner.
 */
function _mfDebugShowDetailView() {
  if (!state.detail || state.detail.loading || state.detail.apiError) {
    state.detail = {
      base: { title: "2023 Honda Accord (debug)" },
      fields: {}, images: [], url: "", html: "", loading: false, apiError: null,
    };
  }
  switchView("detail");
  renderDetail();
}

window.__mfDebug = {
  quotaExhausted() {
    _mfDebugShowDetailView();
    renderScrubBlocked({
      code: "scrub_quota_exhausted",
      message: "You've used all 100 scrubs in your current plan period.",
      allowance: { limit: 100, used: 100, remaining: 0, resets_in_days: 16 },
      credits: { balance: 0 },
      packs: [
        { id: "pack_small", display_name: "50 scrubs", units: 50,
          price_cents: 900, currency: "usd", price_display: "$9.00" },
        { id: "pack_medium", display_name: "200 scrubs", units: 200,
          price_cents: 2900, currency: "usd", price_display: "$29.00" },
        { id: "pack_large", display_name: "600 scrubs", units: 600,
          price_cents: 7900, currency: "usd", price_display: "$79.00" },
      ],
      purchase_endpoint: "/billing/create-credit-checkout",
    });
  },
  noSubscription(credits = 40) {
    _mfDebugShowDetailView();
    renderScrubBlocked({
      code: "scrub_requires_subscription",
      message: "An active subscription is required to scrub photos.",
      allowance: { limit: 0, used: 0, remaining: 0 },
      credits: { balance: credits },
      packs: [],
    });
  },
  partialFailure(failed = 2, total = 5) {
    _mfDebugShowDetailView();
    showScrubNotice({
      neutral: true,
      title: `${failed} photo${failed === 1 ? "" : "s"} couldn't be processed`,
      body: failed === total
        ? "The server couldn't be reached, or none of these images could be fetched. Your allowance wasn't charged for them."
        : "Those photos were left as-is and weren't charged. Toggle off and on to try them again.",
    });
  },
  quota(remaining = 42, limit = 100, credits = 0) {
    _mfDebugShowDetailView();
    applyUsageBlock({
      allowance_remaining: remaining,
      allowance_limit: limit,
      credits_balance: credits,
    });
  },
  clear() {
    _mfDebugShowDetailView();
    hideScrubNotice();
    usageState = null;
    renderScrubQuota();
  },
};

/* ========== SEND TO FACEBOOK ========== */

function sendToFacebookFromDetail() {
  if (!state.detail) return;
  const fields = state.detail.fields || {};
  const listing = {
    title:         $("#field-title").value.trim(),
    year:          $("#field-year").value.trim(),
    make:          $("#field-make").value.trim(),
    model:         $("#field-model").value.trim(),
    price:         $("#field-price").value.trim(),
    mileage:       $("#field-mileage").value.trim(),
    vin:           $("#field-vin").value.trim(),
    bodyType:      $("#field-bodyType").value.trim(),
    exteriorColor: $("#field-extColor").value.trim(),
    interiorColor: $("#field-intColor").value.trim(),
    description:   $("#field-description").value.trim(),
    condition:     fields.Condition     || "",
    fuelType:      fields["Fuel Type"]  || "",
    images:        Array.from($("#photosGrid").querySelectorAll("img")).map((img) => img.src),
    sourceUrl:     state.detail.url || state.detail.base.detailUrl || "",
  };
  chrome.runtime.sendMessage({ type: "FB_OPEN_MARKETPLACE", payload: listing }, (resp) => {
    if (!resp || !resp.ok) console.error("FB_OPEN_MARKETPLACE failed:", resp);
  });
}

/* ========== IN-PAGE SCRAPER ========== */

function scrapeVehiclesOnPage() {
  const PRICE_RE    = /\$\s*\d[\d,]*/;
  const VIN_RE      = /\b[A-HJ-NPR-Z0-9]{17}\b/;
  const MILES_RE    = /\b\d[\d,]*\s*(?:mi|miles)\b/i;
  const TITLE_RE    = /\b(19|20)\d{2}\s+[A-Z][a-zA-Z\-]+(?:\s+[A-Za-z0-9\-]+){1,4}/;

  const JUNK_TITLE  = /^(pricing|new inventory|specials|finance|service|parts|about|contact|search|filter|sort|view all|load more|show more|start here|lower price|calculate|payment|get a quote|check availability|get my quote|shop|offers|sell|trade|click|nationwide|want a|add photo|add video)\b/i;
  const VEHICLE_URL = /\/(vehicle|inventory|used|new|pre.?owned|detail|vdp|listing|cars)[\/?]/i;

  const abs = (u) => {
    try {
      if (!u || /^javascript:/i.test(u)) return null;
      return new URL(u, location.href).href;
    } catch { return null; }
  };

  const MONEY_RE  = /\$\s*-?\d[\d,]*(?:\.\d{2})?/g;
  const LABEL_WIN = 42;

  function classifyPriceContext(txt) {
    const t = txt.toLowerCase();
    if (/(savings?|you\s*save|discount|rebate)/i.test(t))          return "savings";
    if (/(best\s*price|internet\s*price|e-?price|sale\s*price|our\s*price|special\s*price|web\s*price|market\s*price)/i.test(t)) return "best";
    if (/\bprice\b/i.test(t))                                       return "price";
    if (/\b(msrp|retail|list)\b/i.test(t))                         return "msrp";
    return "unknown";
  }

  function findPricesInCard(card) {
    const results = [];
    const nodes = Array.from(card.querySelectorAll("*")).slice(0, 250);
    for (const n of nodes) {
      const txt = (n.textContent || "").trim();
      if (!txt) continue;
      let m;
      while ((m = MONEY_RE.exec(txt))) {
        const i = m.index, j = i + m[0].length;
        const around = txt.slice(Math.max(0, i - LABEL_WIN), Math.min(txt.length, j + LABEL_WIN));
        results.push({ label: classifyPriceContext(around), value: m[0] });
      }
    }
    const pick = (want) => results.find((r) => r.label === want)?.value;
    const best = pick("best") || pick("price") || null;
    const msrp = pick("msrp") || null;
    const fallback = results.find((r) => r.label !== "savings")?.value || null;
    return { bestPrice: best || fallback, msrp };
  }

  function extractTitle(card, text) {
    const sels = [
      "h1", "h2", "h3",
      ".vehicle-title", ".vehicleName", ".vehicle-name",
      "[data-vehicle-name]",
      "[class*='vehicleTitle']", "[class*='VehicleTitle']",
      "[class*='vehicle-title']", "[class*='vehicle_title']",
      "[class*='listing-title']", "[class*='listingTitle']",
      "[class*='inventory-title']",
    ];
    for (const s of sels) {
      const el = card.querySelector(s);
      if (!el) continue;
      const t = el.textContent.trim();
      if (t.length > 4 && !JUNK_TITLE.test(t)) return t;
    }
    // Holman & many DealerInspire sites: title lives in the <a> wrapping
    // the card image, or in an aria-label on the card anchor/button
    const anchors = Array.from(card.querySelectorAll("a[aria-label],button[aria-label]"));
    for (const a of anchors) {
      const t = (a.getAttribute("aria-label") || "").trim();
      if (t.length > 4 && TITLE_RE.test(t) && !JUNK_TITLE.test(t)) return t;
    }
    // Also try the text of the first anchor that looks like a vehicle name
    const links = Array.from(card.querySelectorAll("a[href]"));
    for (const a of links) {
      const t = (a.textContent || "").trim();
      if (t.length > 4 && TITLE_RE.test(t) && !JUNK_TITLE.test(t)) return t;
    }
    const m = text.match(TITLE_RE);
    if (m) return m[0].trim();
    return null;
  }

  function findDetailLink(card) {
    const textMatch = Array.from(card.querySelectorAll("a[href]")).find((a) =>
      /view\s*details|details|more info|view vehicle|see details/i.test(a.textContent || "")
    );
    if (textMatch) return textMatch.getAttribute("href");
    const urlMatch = Array.from(card.querySelectorAll("a[href]")).find((a) =>
      VEHICLE_URL.test(a.getAttribute("href") || "")
    );
    if (urlMatch) return urlMatch.getAttribute("href");
    const dataHref = card.getAttribute("data-href");
    if (dataHref) return dataHref;
    return null;
  }

  // Find the <a href> closest in the DOM to the vehicle's VIN text node.
  // Same TreeWalker-walk-up pattern as findImageNearVin — prevents grabbing
  // the first "View Details" link from a sibling vehicle when the scored
  // candidate is a parent wrapper containing multiple vehicle cards.
  //
  // Returns the href string of the best matching anchor in the tightest
  // VIN-containing subtree, or null if no tighter match found (caller falls
  // back to findDetailLink(card)).
  function findLinkNearVin(card, vin) {
    if (!vin) return null;

    // Find the text node within card that contains the VIN
    let vinEl = null;
    const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT, null);
    let node;
    while ((node = walker.nextNode())) {
      if (node.nodeValue && node.nodeValue.includes(vin)) {
        vinEl = node.parentElement;
        break;
      }
    }
    if (!vinEl) return null;

    // Walk UP from vinEl toward card, stopping at the first ancestor
    // (strictly inside card) that also contains a vehicle-URL or
    // "view details" <a href>
    let el = vinEl;
    while (el && el !== card) {
      const anchors = Array.from(el.querySelectorAll("a[href]"));
      // Prefer explicit "View Details" text match
      const textMatch = anchors.find((a) =>
        /view\s*details|details|more info|view vehicle|see details/i.test(a.textContent || "")
      );
      if (textMatch) return textMatch.getAttribute("href");
      // Fall back to URL-pattern match
      const urlMatch = anchors.find((a) =>
        VEHICLE_URL.test(a.getAttribute("href") || "")
      );
      if (urlMatch) return urlMatch.getAttribute("href");
      el = el.parentElement;
    }
    return null; // no tighter subtree found — caller uses findDetailLink(card)
  }

  // ── PRIMARY: find real per-vehicle cards via repeated-sibling detection ──
  //
  // Every inventory page renders vehicle cards as a large set of same-class
  // sibling elements under a common parent (a repeating grid or list).
  // Detecting THAT repeating group gives us true 1-element-per-vehicle cards
  // so that text.match(VIN_RE), querySelector("img"), etc. all operate on
  // exactly one vehicle's DOM subtree.
  //
  // The scoring-based approach (kept as FALLBACK below) picks up ancestor
  // wrappers whose innerText spans many vehicles — so the "first VIN" and
  // "first link" are always for whichever vehicle happens to appear first in
  // the blob, regardless of which card the user clicked.
  //
  // Algorithm:
  //   1. Group every article/li/div/section element by parent + tagName + className.
  //   2. For groups with 5+ members, count how many members INDIVIDUALLY
  //      contain a price AND a VIN (or stock-number) in their own textContent.
  //   3. The group where ≥70 % of members pass that check and has the most
  //      qualifying members is the actual vehicle card list.
  function findRepeatingCards() {
    const allEls = Array.from(document.querySelectorAll("article,li,div,section"));
    // WeakMap<parentElement, Map<"TAG|className", Element[]>>
    const parentGroups = new WeakMap();
    const allParents   = [];

    for (const el of allEls) {
      const parent = el.parentElement;
      if (!parent) continue;
      if (!parentGroups.has(parent)) {
        parentGroups.set(parent, new Map());
        allParents.push(parent);
      }
      const key = el.tagName + "|" + (el.className || "").trim();
      const map = parentGroups.get(parent);
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(el);
    }

    let bestGroup = null;
    let bestHits  = 0;

    for (const parent of allParents) {
      for (const [, els] of parentGroups.get(parent)) {
        if (els.length < 5) continue;                   // need meaningful repetition
        let hits = 0;
        for (const el of els) {
          const txt = el.textContent || "";
          // Each real card individually contains a price AND a VIN or stock #
          if (PRICE_RE.test(txt) && (VIN_RE.test(txt) || /\bStock\b/i.test(txt))) hits++;
        }
        if (hits / els.length >= 0.7 && hits > bestHits) {
          bestHits  = hits;
          bestGroup = els;
        }
      }
    }
    return bestGroup; // null → caller falls back to keyword scoring
  }

  // Try repeating-sibling detection first
  const _repeating = findRepeatingCards();
  let candidates;
  if (_repeating && _repeating.length >= 2) {
    console.log("[scraper] PRIMARY repeating-sibling detection:", _repeating.length, "cards");
    candidates = _repeating;
  } else {
    // ── FALLBACK: keyword-scored wrapper detection ────────────────────────
    // Kept intact; used when no clear repeating grid structure is found.
    console.log("[scraper] FALLBACK keyword scoring (no repeating group detected)");
    const _nodes  = Array.from(document.querySelectorAll("article,li,div,section"));
    const _scored = [];
    for (const el of _nodes) {
      const txt = el.innerText?.trim() ?? "";
      let score = 0;
      if (PRICE_RE.test(txt))                                   score += 2;
      if (VIN_RE.test(txt))                                     score += 3;
      if (MILES_RE.test(txt))                                   score += 1;
      if (/\b(VIN|Stock|Mileage|Certified|MSRP)\b/i.test(txt)) score += 1;
      if (score >= 3) _scored.push(el);
      if (_scored.length > 250) break;
    }
    candidates = _scored;
  }

  const pickAttr = (el, sels, attr) => {
    for (const s of sels) {
      const n = el.querySelector(s);
      const v = n?.getAttribute(attr);
      if (v) return v;
    }
    return null;
  };

  // Bug 2 fix: normalize raw title to "Year Make Model" format, stripping
  // trim levels, body styles, drivetrain strings, and marketing words.
  function cleanVehicleTitle(raw) {
    if (!raw) return raw;
    // Find "Year Make Model..." pattern
    const m = raw.match(/\b((?:19|20)\d{2})\s+([A-Z][a-zA-Z0-9\-]+(?:\s+[A-Za-z0-9\-]+){0,3})/);
    if (!m) return raw; // can't find year+words — return raw unchanged

    const year = m[1];
    let rest = m[2];

    // Strip known trailing junk words repeatedly from the end
    const JUNK_SUFFIXES = [
      "FWD", "AWD", "4WD", "RWD", "4MATIC", "xDrive",
      "4D", "2D", "3D",
      "Sedan", "Hatchback", "Coupe", "Convertible", "Wagon",
      "SUV", "Sport", "Utility", "Crew", "Cab", "Extended", "Regular",
      "Pickup", "Minivan", "Van",
      "New", "Used", "Certified", "CPO",
    ];
    let words = rest.split(/\s+/);
    let changed = true;
    while (changed && words.length > 1) {
      changed = false;
      const last = words[words.length - 1];
      if (JUNK_SUFFIXES.some((j) => j.toLowerCase() === last.toLowerCase())) {
        words.pop();
        changed = true;
      }
    }
    rest = words.join(" ").trim();

    // Cap to Make + up to 2 model words (3 tokens total)
    const capped = rest.split(/\s+/).slice(0, 3).join(" ");
    return `${year} ${capped}`.trim();
  }

  // Extract the best available URL from an <img> element, trying all known
  // lazy-load attributes before giving up.
  function imgSrc(imgEl) {
    if (!imgEl) return null;
    return (
      imgEl.currentSrc ||
      imgEl.getAttribute("src") ||
      imgEl.getAttribute("data-src") ||
      imgEl.getAttribute("data-lazy") ||
      imgEl.getAttribute("data-lazy-src") ||
      imgEl.getAttribute("data-original") ||
      imgEl.getAttribute("data-img") ||
      imgEl.getAttribute("data-url") ||
      (imgEl.getAttribute("srcset") || "").split(",")[0]?.trim().split(" ")[0] ||
      null
    );
  }

  // Find the <img> element closest in the DOM to the element containing
  // the vehicle's VIN string. This prevents grabbing a sibling vehicle's
  // photo when the scored candidate is a parent wrapper that contains
  // multiple vehicle cards.
  //
  // Walk UP from the VIN text node, looking for the smallest ancestor that
  // also contains an <img>. If we reach `card` without finding a tighter
  // container, return null so caller falls back to card.querySelector("img").
  function findImageNearVin(card, vin) {
    if (!vin) return null;

    // Find the element within card that contains the VIN as text
    let vinEl = null;
    const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT, null);
    let node;
    while ((node = walker.nextNode())) {
      if (node.nodeValue && node.nodeValue.includes(vin)) {
        vinEl = node.parentElement;
        break;
      }
    }
    if (!vinEl) return null;

    // Walk UP from vinEl toward card, stopping at the first ancestor
    // (strictly inside card) that also contains an <img>
    let el = vinEl;
    while (el && el !== card) {
      if (el.querySelector("img")) {
        return el.querySelector("img");
      }
      el = el.parentElement;
    }
    return null; // no tighter subtree — caller uses card.querySelector("img")
  }

  const out = [];
  for (const card of candidates) {
    const text       = card.innerText || "";
    const rawTitle   = extractTitle(card, text);
    const title      = cleanVehicleTitle(rawTitle);

    // Extract VIN first — needed to anchor both the link and image lookups
    const vin        = (text.match(VIN_RE) || [])[0] || null;

    // VIN-anchored detail link: find the link in the tightest subtree
    // around the VIN text node, not the first link anywhere in card.
    const nearVinHref = findLinkNearVin(card, vin);
    const detailHref  = nearVinHref || findDetailLink(card);
    const detailUrl   = abs(detailHref);

    const hasVin        = !!vin;
    const hasVehicleUrl = !!detailUrl && VEHICLE_URL.test(detailUrl);
    if (!hasVin && !hasVehicleUrl) continue;
    if (title && JUNK_TITLE.test(title)) continue;

    const { bestPrice, msrp } = findPricesInCard(card);
    const mileage     = (text.match(MILES_RE) || [])[0] || null;
    const stockMatch  = text.match(/Stock\s*#?:?\s*([A-Z0-9\-]+)/i);
    const stockNumber = stockMatch ? stockMatch[1] : null;

    // Bug 1 fix: use VIN-anchored image lookup to avoid grabbing a sibling
    // vehicle's photo when the candidate is a parent wrapper div.
    const nearVinImg = findImageNearVin(card, vin);
    const imgEl      = nearVinImg || card.querySelector("img");
    const imgRaw     = imgSrc(imgEl);
    const image      = abs(imgRaw);

    out.push({ title, price: bestPrice, mileage, vin, stockNumber, image, detailUrl, msrp });
  }

  const seen  = new Set();
  const dedup = [];
  for (const r of out) {
    const key = r.vin || r.detailUrl || r.title;
    if (key && !seen.has(key)) {
      seen.add(key);
      dedup.push(r);
    }
  }
  return dedup;
}

/* ========== IN-PAGE READER: ONE CAR ========== */

// Runs inside the dealer page, so it must not use anything outside itself.
// Returns { car } for a single vehicle's page, else { problem: "many" | "none" }.
// The server's answer always comes first. This only fills what it leaves blank,
// so anything that might belong to another car is left null.
function readVehicleOnPage() {
  const TITLE_RE = /\b((?:19|20)\d{2})\s+([A-Z][A-Za-z\-]+)\s+([A-Za-z0-9\-]+)/;
  const VIN_RE   = /\b[A-HJ-NPR-Z0-9]{13}\d{4}\b/g;
  const flat     = (s) => String(s || "").replace(/\s+/g, " ").trim();
  const unique   = (list) => [...new Set(list)];
  const single   = (list) => (unique(list).length === 1 ? list[0] : null); // several answers: unsure
  const vinsIn   = (s) => unique(String(s || "").match(VIN_RE) || []);
  const titleKey = (s) => flat(s).match(TITLE_RE)?.slice(1, 4).join(" ").toLowerCase();
  const nameOf   = (v) => flat(v && typeof v === "object" ? v.name : v) || null;
  const yearOf   = (d) => String(d.vehicleModelDate || d.modelDate || "").match(/(?:19|20)\d{2}/)?.[0];

  const text      = flat(document.body?.innerText);
  const pageVins  = vinsIn(text);
  const headingEl = Array.from(document.querySelectorAll("h1")).find((h) => TITLE_RE.test(flat(h.innerText)));
  const heading   = headingEl ? flat(headingEl.innerText) : null;
  const title     = heading || (TITLE_RE.test(document.title) ? flat(document.title) : null);

  // ── Signs of other cars: links to them, and headings or short lines naming one ──
  const linksCar = (a) =>
    a.pathname + a.search !== location.pathname + location.search &&
    (TITLE_RE.test(a.textContent || "") || /(view|see)\s*(details|vehicle)/i.test(a.textContent || ""));
  const namesOtherCar = (el) => {
    const t = flat(el.textContent);
    return t.length < 70 && /^(?:(?:new|used|certified|pre-owned|cpo)\s+)*(?:19|20)\d{2}\s/i.test(t) && TITLE_RE.test(t) &&
      titleKey(t) !== titleKey(title) && !/safety|award|iihs|nhtsa|pick|best|winner/i.test(t);
  };
  const carLinks  = Array.from(document.querySelectorAll("a[href]")).filter(linksCar);
  const carNames  = Array.from(document.querySelectorAll("h2,h3,h4,h5,h6,div,span,p,strong")).filter((el) => !el.children.length && namesOtherCar(el));
  const otherCars = unique(carLinks.map((a) => a.href)).length;
  const signs     = [...carLinks, ...carNames];
  const alone     = !signs.length && pageVins.length < 2 &&
    !/\b(?:similar|related|recommended|comparable|other) (?:vehicles|cars|inventory|listings)\b|\brecently viewed\b|\byou (?:may|might) also\b|\balso (?:viewed|liked)\b/i.test(text);

  const notOneCar = () => ({ problem: pageVins.length > 1 || otherCars > 1 ? "many" : "none" });
  if (!title || /\b(reviews?|vs|versus|comparison|compared|news|guide)\b/i.test(title)) return notOneCar();

  // Is this text on the page outside every other car's card? Inside a card, that car's
  // link or name is in a box around it, below the box that also holds this page's heading.
  // For a VIN, a box holding two or more other cars is a page section, not a card.
  const carsIn = (el) => {
    const count = (list, id) => unique(list.filter((s) => el.contains(s)).map(id)).length;
    return Math.max(count(carLinks, (a) => a.href), count(carNames, (n) => titleKey(n.textContent)));
  };
  const isOwn = (pattern, isVin) => {
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const start = walker.currentNode.parentElement;
      if (!pattern.test(walker.currentNode.nodeValue) || /^(SCRIPT|STYLE)$/.test(start.tagName)) continue;
      let inCard = false;
      for (let el = start; el && el !== document.body && !(headingEl && el.contains(headingEl)); el = el.parentElement) {
        const cars = carsIn(el);
        if (cars) { inCard = !isVin || cars === 1; break; }
      }
      if (!inCard) return true;
    }
    return false;
  };

  // ── Structured data (JSON-LD), used only when it is about this car ──
  const described = [];
  const collect = (node) => {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node)) { node.forEach(collect); return; }
    const vin = vinsIn(String(node.vehicleIdentificationNumber || node.vin || "").toUpperCase())[0] || null;
    if (vin || [].concat(node["@type"]).some((t) => /^(Vehicle|Car)$/.test(t))) described.push({ vin, node });
    Object.values(node).forEach(collect);
  };
  for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
    try { collect(JSON.parse(script.textContent)); } catch { /* broken data on the page */ }
  }
  const matchesTitle = (d) => {
    const parts = [yearOf(d), nameOf(d.brand) || nameOf(d.manufacturer), nameOf(d.model)?.split(" ")[0]].filter(Boolean);
    const all = parts.length > 1 && parts.every((p) => title.toLowerCase().includes(p.toLowerCase()));
    return all || (!!titleKey(d.name) && titleKey(d.name) === titleKey(title));
  };

  // ── Which car is this page about? ──
  const ownVins  = pageVins.filter((v) => isOwn(new RegExp(v), true));
  const urlVin   = single(vinsIn(location.href.replace(/%[0-9a-f]{2}|_/gi, " ").toUpperCase()));
  const dataVin  = single(described.filter((d) => d.vin && matchesTitle(d.node)).map((d) => d.vin));
  const isList   = otherCars > 0 && /\b(for sale|inventory|cars|trucks|suvs|vehicles|results)\b/i.test(title);
  // "Stock: A12", or "Stock" alone in its box. Not "search by VIN or stock number".
  const hasLabel = isOwn(/^\s*(?:vin|stock)\b[^a-z]*(?:(?:no|number)\b[^a-z]*)?$|\b(?:vin|stock)\s*(?:#|no\.?|number)?\s*[:#]\s*\S/i);

  let vin = null;
  // The address alone is not enough: the car may be sold, or the page blocked.
  if (urlVin && (pageVins.includes(urlVin) || described.some((d) => d.vin === urlVin) || (heading && (!isList || hasLabel)))) vin = urlVin;
  else if (ownVins.length === 1) vin = ownVins[0];
  else if (dataVin && (ownVins.includes(dataVin) || !isList)) vin = dataVin;
  else if (!heading || isList || !hasLabel) return notOneCar();

  const data = described.find((d) => (vin && d.vin === vin) || (!d.vin && matchesTitle(d.node)))?.node || {};
  const offers = unique([].concat(data.offers || []).flatMap((o) => o?.offers || o)
    .map((o) => Number(String(o?.price ?? "").replace(/[$,]/g, ""))).filter((n) => n > 0));
  const dataPrice = offers.length === 1 && offers[0] >= 1000 ? "$" + offers[0].toLocaleString("en-US") : null;
  const odometer = data.mileageFromOdometer;
  const isKm = /km/i.test(typeof odometer === "object" ? `${odometer?.unitCode} ${odometer?.unitText} ${odometer?.value}` : odometer);
  const dataMiles = isKm ? null : String((odometer && typeof odometer === "object" ? odometer.value : odometer) ?? "").match(/\d[\d,]*/)?.[0];

  // ── Visible price and mileage: only when no other car is on the page ──
  let ourPrice = null, plainPrice = null, pageMiles = null;
  if (alone) {
    const own = heading ? text.slice(Math.max(0, text.indexOf(heading)) + heading.length) : text;
    const pricesAfter = (label) => [...own.matchAll(new RegExp(
      label + "\\s*:?\\s*(\\$\\s?\\d{1,3}(?:,\\d{3})+)(?![\\d,])(?!\\s*(?:below|under|off|less|savings?|discount))", "gi"
    ))].map((m) => m[1].replace(/\s/g, ""));
    const ours = pricesAfter("\\b(?:our|internet|sale|special|best|final|selling|web|e-?)\\s*price");
    ourPrice = single(ours);
    if (!ours.length) {
      plainPrice = single(pricesAfter("(?<!(?:list|retail|original|regular|sticker|msrp|was|market|average|great|good|fair|high)[\\s-]*)\\bprice"));
    }
    const digits = (m) => m[1].replace(/,/g, "");
    const labelled = [...own.matchAll(
      /(?<!(?:gas|fuel|(?<!\d\s*)(?:city|highway)|average|warranty|est\.?|estimated)\s*)\b(?:mileage|odometer)\s*:?\s*(\d[\d,]*)(?![\d,.])(?!\s*(?:km|kilomet|\/|mpg|city|hwy|highway))/gi
    )].map(digits);
    const nearby = [...(heading ? own.slice(0, 300) : "").matchAll(/(?<![\d,.\/])(\d[\d,]*)\s*(?:miles|mi)\b/gi)].filter((m) => {
      const around = own.slice(Math.max(0, m.index - 30), m.index + m[0].length + 40);
      return !/warrant|bumper|powertrain|range|electric|epa|charge|battery|away|from|within|radius|up to|per |every|free|service|\bor\b|\//i.test(around);
    }).map(digits);
    pageMiles = labelled.length ? single(labelled) : single(nearby);
  }
  const miles = String(dataMiles || pageMiles || "").replace(/,/g, "");

  return {
    car: {
      detailUrl: location.href,
      pageVin: vin,
      vin,
      pageTitle: heading || nameOf(data),
      year: yearOf(data) || title.match(TITLE_RE)[1],
      make: nameOf(data.brand) || nameOf(data.manufacturer),
      model: nameOf(data.model),
      price: ourPrice || dataPrice || plainPrice,
      mileage: miles ? Number(miles).toLocaleString("en-US") : null,
    },
  };
}
