// Confirmation dialog for every link, button or form with data-confirm="message" (replaces the browser's
// confirm() popup). Optional attributes: data-confirm-title, data-confirm-ok (button text) and
// data-confirm-variant ("danger" / "primary"). By default the confirm button repeats the text of the button
// that was clicked and is red when that button is a "danger" button.
function confirmOptions(el, button) {
  const label = button ? (button.textContent.trim() || button.title || "") : "";
  return {
    title: el.dataset.confirmTitle || "Please confirm",
    message: el.dataset.confirm,
    ok: el.dataset.confirmOk || label || "OK",
    danger: el.dataset.confirmVariant ? el.dataset.confirmVariant === "danger"
      : !!(button && /\bbtn-(outline-)?danger\b/.test(button.className)),
  };
}

function showConfirm(opts) {
  return new Promise(function (resolve) {
    const previous = document.activeElement;
    const wrap = document.createElement("div");
    wrap.className = "confirm-dialog";
    wrap.innerHTML =
      '<div class="modal d-block" tabindex="-1" role="alertdialog" aria-modal="true" aria-labelledby="confirm-title" aria-describedby="confirm-message">' +
      '<div class="modal-dialog modal-dialog-centered"><div class="modal-content">' +
      '<div class="modal-header border-0 pb-0"><h5 class="modal-title" id="confirm-title"><i class="bi me-2"></i><span></span></h5>' +
      '<button type="button" class="btn-close" data-answer="no" aria-label="Cancel"></button></div>' +
      '<div class="modal-body pt-2" id="confirm-message"></div>' +
      '<div class="modal-footer border-0 pt-0"><button type="button" class="btn btn-light" data-answer="no">Cancel</button>' +
      '<button type="button" class="btn" data-answer="yes"></button></div></div></div></div>' +
      '<div class="modal-backdrop show"></div>';
    const icon = wrap.querySelector(".modal-title i"), ok = wrap.querySelector('.modal-footer [data-answer="yes"]'),
          cancel = wrap.querySelector('.modal-footer [data-answer="no"]');
    icon.classList.add(opts.danger ? "bi-exclamation-triangle-fill" : "bi-question-circle-fill",
                       opts.danger ? "text-danger" : "text-primary");
    wrap.querySelector(".modal-title span").textContent = opts.title;
    wrap.querySelector(".modal-body").textContent = opts.message;
    ok.textContent = opts.ok;
    ok.classList.add(opts.danger ? "btn-danger" : "btn-primary");
    // Inside an open Bootstrap modal the dialog must live in that modal, or its focus trap steals the focus.
    (document.querySelector(".modal.show") || document.body).appendChild(wrap);
    document.body.classList.add("confirm-open");
    (opts.danger ? cancel : ok).focus();  // destructive actions: Enter does not confirm by accident

    function close(answer) {
      document.removeEventListener("keydown", onKey, true);
      wrap.remove();
      if (!document.querySelector(".confirm-dialog")) document.body.classList.remove("confirm-open");
      if (previous && previous.focus) previous.focus();
      resolve(answer);
    }
    function onKey(e) {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(false); }
      if (e.key === "Tab") {  // keep the focus inside the dialog
        const items = Array.from(wrap.querySelectorAll("button"));
        const i = items.indexOf(document.activeElement);
        e.preventDefault();
        items[(i + (e.shiftKey ? items.length - 1 : 1)) % items.length].focus();
      }
    }
    document.addEventListener("keydown", onKey, true);
    wrap.addEventListener("click", function (e) {
      e.stopPropagation();
      const b = e.target.closest("[data-answer]");
      if (b) close(b.dataset.answer === "yes");
      else if (!e.target.closest(".modal-content")) close(false);  // click outside the dialog
    });
  });
}

// Desktop app window (no browser toolbar): back / forward / refresh buttons and the usual keyboard shortcuts.
if (document.body.hasAttribute("data-desktop-window")) {
  const nav = { back: () => history.back(), forward: () => history.forward(), reload: () => location.reload() };
  const canGoBack = () => (window.navigation && "canGoBack" in window.navigation) ? navigation.canGoBack : history.length > 1;
  const canGoForward = () => (window.navigation && "canGoForward" in window.navigation) ? navigation.canGoForward : true;
  document.querySelectorAll("[data-nav]").forEach(function (b) {
    if (b.dataset.nav === "back") b.disabled = !canGoBack();
    if (b.dataset.nav === "forward") b.disabled = !canGoForward();
    b.addEventListener("click", function () { nav[b.dataset.nav](); });
  });
  document.addEventListener("keydown", function (e) {
    if (e.defaultPrevented) return;
    const mac = /Mac/.test(navigator.platform);
    let action = null;
    if (e.key === "F5" || ((mac ? e.metaKey : e.ctrlKey) && !e.shiftKey && e.key.toLowerCase() === "r")) action = "reload";
    else if ((e.altKey && e.key === "ArrowLeft") || (mac && e.metaKey && e.key === "[")) action = "back";
    else if ((e.altKey && e.key === "ArrowRight") || (mac && e.metaKey && e.key === "]")) action = "forward";
    else if (e.key === "BrowserBack") action = "back";
    if (action) { e.preventDefault(); nav[action](); }
  });
  window.addEventListener("mouseup", function (e) {  // mouse side buttons
    if (e.button === 3) { e.preventDefault(); nav.back(); }
    if (e.button === 4) { e.preventDefault(); nav.forward(); }
  });
}

document.querySelectorAll(".app-sidebar .nav-link").forEach(function (a) {
  if (!a.title) a.title = a.textContent.replace(/\s+/g, " ").trim();
});

// Sidebar: favorites (pin to top), collapsible sections, and move-up/move-down section order
(function () {
  const sb = document.querySelector(".app-sidebar");
  if (!sb) return;
  const groups = Array.from(sb.querySelectorAll(".nav-group[data-group]"));
  if (!groups.length) return;
  const favBox = document.getElementById("sidebarFavorites");
  const FAV_KEY = "sidebarFavorites";
  const COL_KEY = "sidebarCollapsedGroups";
  const ORD_KEY = "sidebarGroupOrder";

  function readJSON(k, fb) {
    try { return JSON.parse(localStorage.getItem(k) || "") || fb; } catch (e) { return fb; }
  }
  function writeJSON(k, v) {
    try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {}
  }

  // 1. Restore section order
  const order = readJSON(ORD_KEY, []);
  if (Array.isArray(order) && order.length) {
    const map = {};
    groups.forEach(function (g) { map[g.dataset.group] = g; });
    const anchor = sb.querySelector(".py-3");
    order.forEach(function (id) { if (map[id]) sb.insertBefore(map[id], anchor); });
    groups.forEach(function (g) { if (order.indexOf(g.dataset.group) === -1) sb.insertBefore(g, anchor); });
  }

  // 2. Restore collapsed sections + add chevron & up/down buttons
  let collapsed = readJSON(COL_KEY, []);
  if (!Array.isArray(collapsed)) collapsed = [];

  function saveOrder() {
    const ids = Array.from(sb.querySelectorAll(".nav-group[data-group]")).map(function (g) { return g.dataset.group; });
    writeJSON(ORD_KEY, ids);
  }

  groups.forEach(function (g) {
    const id = g.dataset.group;
    const sec = g.querySelector(".nav-section");
    if (!sec) return;
    if (collapsed.indexOf(id) !== -1) g.classList.add("is-collapsed");

    const chev = document.createElement("i");
    chev.className = "bi bi-chevron-down nav-section-chevron";
    sec.prepend(chev);

    const actions = document.createElement("span");
    actions.className = "nav-section-actions";
    actions.innerHTML =
      '<button type="button" class="nav-section-btn" data-move="up" title="Move section up" aria-label="Move up"><i class="bi bi-arrow-up-short"></i></button>' +
      '<button type="button" class="nav-section-btn" data-move="down" title="Move section down" aria-label="Move down"><i class="bi bi-arrow-down-short"></i></button>';
    sec.appendChild(actions);

    sec.addEventListener("click", function (e) {
      const mv = e.target.closest("[data-move]");
      if (mv) {
        e.preventDefault();
        e.stopPropagation();
        if (mv.dataset.move === "up") {
          const prev = g.previousElementSibling;
          if (prev && prev.classList.contains("nav-group")) sb.insertBefore(g, prev);
        } else {
          const next = g.nextElementSibling;
          if (next && next.classList.contains("nav-group")) sb.insertBefore(next, g);
        }
        saveOrder();
        return;
      }
      const isCol = g.classList.toggle("is-collapsed");
      collapsed = readJSON(COL_KEY, []);
      if (isCol && collapsed.indexOf(id) === -1) collapsed.push(id);
      if (!isCol) collapsed = collapsed.filter(function (x) { return x !== id; });
      writeJSON(COL_KEY, collapsed);
    });
  });

  // 3. Favorites (pin/unpin links to top Favorites section)
  let favs = readJSON(FAV_KEY, []);
  if (!Array.isArray(favs)) favs = [];

  function renderFavs() {
    if (!favBox) return;
    favBox.querySelectorAll(".nav-link").forEach(function (el) { el.remove(); });
    let count = 0;
    favs.forEach(function (href) {
      const orig = sb.querySelector('.nav-group .nav-link[href="' + CSS.escape(href) + '"]');
      if (!orig) return;
      const clone = orig.cloneNode(true);
      const btn = clone.querySelector(".nav-fav-btn");
      if (btn) {
        btn.classList.add("is-fav");
        btn.title = "Unpin from Favorites";
        btn.innerHTML = '<i class="bi bi-star-fill"></i>';
        btn.addEventListener("click", function (e) {
          e.preventDefault();
          e.stopPropagation();
          toggleFav(href);
        });
      }
      favBox.appendChild(clone);
      count++;
    });
    favBox.classList.toggle("d-none", count === 0);
    sb.querySelectorAll(".nav-group .nav-link").forEach(function (a) {
      const btn = a.querySelector(".nav-fav-btn");
      if (!btn) return;
      const on = favs.indexOf(a.getAttribute("href")) !== -1;
      btn.classList.toggle("is-fav", on);
      btn.title = on ? "Unpin from Favorites" : "Pin to Favorites";
      btn.innerHTML = on ? '<i class="bi bi-star-fill"></i>' : '<i class="bi bi-star"></i>';
    });
  }

  function toggleFav(href) {
    if (favs.indexOf(href) !== -1) {
      favs = favs.filter(function (x) { return x !== href; });
    } else {
      favs.push(href);
    }
    writeJSON(FAV_KEY, favs);
    renderFavs();
  }

  sb.querySelectorAll(".nav-group .nav-link").forEach(function (a) {
    const href = a.getAttribute("href");
    if (!href) return;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "nav-fav-btn";
    btn.setAttribute("aria-label", "Pin to Favorites");
    btn.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      toggleFav(href);
    });
    a.appendChild(btn);
  });

  renderFavs();
})();

// Shift form: auto-calculate full_day_minutes and half_day_minutes from start_time & end_time
(function () {
  const startEl = document.getElementById("id_start_time");
  const endEl = document.getElementById("id_end_time");
  const fullEl = document.getElementById("id_full_day_minutes");
  const halfEl = document.getElementById("id_half_day_minutes");
  if (!startEl || !endEl || !fullEl || !halfEl) return;

  function parseMins(val) {
    const parts = (val || "").split(":");
    if (parts.length < 2) return null;
    const h = parseInt(parts[0], 10), m = parseInt(parts[1], 10);
    return (isNaN(h) || isNaN(m)) ? null : h * 60 + m;
  }
  function shiftTotal() {
    const s = parseMins(startEl.value), e = parseMins(endEl.value);
    if (s === null || e === null) return null;
    return e <= s ? (e + 1440 - s) : (e - s);
  }

  let lastFull = fullEl.value;
  let lastHalf = halfEl.value;
  fullEl.addEventListener("input", function () { fullEl.dataset.manual = fullEl.value !== lastFull ? "1" : ""; });
  halfEl.addEventListener("input", function () { halfEl.dataset.manual = halfEl.value !== lastHalf ? "1" : ""; });

  function syncDurations() {
    const total = shiftTotal();
    if (total === null) return;
    const half = Math.floor(total / 2);
    if (!fullEl.dataset.manual) {
      fullEl.value = String(total);
      lastFull = fullEl.value;
    }
    if (!halfEl.dataset.manual) {
      halfEl.value = String(half);
      lastHalf = halfEl.value;
    }
  }
  startEl.addEventListener("change", syncDurations);
  endEl.addEventListener("change", syncDurations);
  startEl.addEventListener("input", syncDurations);
  endEl.addEventListener("input", syncDurations);
})();

document.addEventListener("click", function (e) {
  const t = e.target.closest("[data-toggle-sidebar]");
  if (t) {
    if (window.innerWidth < 992) {
      document.body.classList.toggle("sidebar-open");
    } else {
      const collapsed = document.body.classList.toggle("sidebar-collapsed");
      try { localStorage.setItem("sidebarCollapsed", collapsed ? "1" : "0"); } catch (err) {}
    }
  }
  const c = e.target.closest("a[data-confirm], button[data-confirm]");
  if (!c) return;
  if (c.dataset.confirmed) { delete c.dataset.confirmed; return; }  // second, confirmed click
  e.preventDefault();
  e.stopPropagation();
  showConfirm(confirmOptions(c, c)).then(function (yes) {
    if (yes) { c.dataset.confirmed = "1"; c.click(); }
  });
});

// "Records to keep" period pickers on the clear-attendance forms (devices/_keep_period_fields.html)
document.querySelectorAll("select[data-keep-period]").forEach(function (select) {
  const form = select.closest("form"), range = form.querySelector("[data-keep-range]"),
        help = form.querySelector("[data-keep-help]");
  function update() {
    const custom = select.value === "range";
    range.classList.toggle("d-none", !custom);
    range.querySelectorAll("input").forEach(function (i) { i.required = custom; });
    const opt = select.selectedOptions[0];
    help.textContent = custom ? "Every device record between these dates must be in the portal before clearing."
      : Number(opt.dataset.count).toLocaleString() + " punches " +
        (select.dataset.keepPeriod === "all" ? "from all devices" : "from this device") + " since " +
        opt.dataset.from + " are in the portal now; they stay there.";
  }
  select.addEventListener("change", update);
  update();
});

document.addEventListener("submit", function (e) {
  const f = e.target;
  if (f.dataset.confirm && !f.dataset.confirmed) {
    e.preventDefault();
    const submitter = e.submitter || null;
    showConfirm(confirmOptions(f, submitter)).then(function (yes) {
      if (!yes) return;
      f.dataset.confirmed = "1";
      if (submitter) f.requestSubmit(submitter); else f.requestSubmit();
    });
    return;
  }
  delete f.dataset.confirmed;  // ask again next time (e.g. after the back button)
  if (f.method.toLowerCase() !== "post") return;
  const btn = e.submitter;
  if (btn && !("noSpin" in btn.dataset)) {
    // disable after the browser has captured the submitter's name/value
    setTimeout(function () {
      btn.disabled = true;
      btn.insertAdjacentHTML("afterbegin", '<span class="spinner-border spinner-border-sm me-1"></span>');
    }, 0);
  }
});

if (window.bootstrap && window.bootstrap.Tooltip) {
  document.querySelectorAll('[data-bs-toggle="tooltip"]').forEach(function (el) {
    new bootstrap.Tooltip(el);
  });
}

document.querySelectorAll("[data-back-btn]").forEach(function (btn) {
  btn.addEventListener("click", function () {
    if (window.history.length > 1) window.history.back();
    else if (btn.dataset.fallback) window.location.href = btn.dataset.fallback;
  });
});

(function () {
  const modalEl = document.getElementById("globalSearchModal");
  const input = document.getElementById("globalSearchInput");
  const box = document.getElementById("globalSearchResults");
  if (!modalEl || !input || !box || !window.bootstrap) return;
  const searchUrl = input.dataset.searchUrl;
  let timer = null;

  async function runSearch(q) {
    try {
      const r = await fetch(`${searchUrl}?q=${encodeURIComponent(q)}`, { headers: { Accept: "application/json" } });
      if (!r.ok) return;
      const data = await r.json();
      box.innerHTML = "";
      if (!data.results.length) {
        box.innerHTML = '<div class="list-group-item small text-secondary">No matches found.</div>';
        return;
      }
      data.results.forEach((item, idx) => {
        const a = document.createElement("a");
        a.href = item.url;
        a.className = "list-group-item list-group-item-action d-flex align-items-center gap-2" + (idx === 0 ? " active" : "");
        const icon = document.createElement("i");
        icon.className = `bi ${item.icon || "bi-arrow-right-short"}`;
        const wrap = document.createElement("div");
        const title = document.createElement("div");
        title.className = "fw-semibold small";
        title.textContent = item.title;
        const sub = document.createElement("div");
        sub.className = "small opacity-75";
        sub.textContent = item.subtitle || "";
        wrap.appendChild(title);
        if (item.subtitle) wrap.appendChild(sub);
        a.appendChild(icon);
        a.appendChild(wrap);
        box.appendChild(a);
      });
    } catch (e) {}
  }

  modalEl.addEventListener("shown.bs.modal", function () {
    input.value = "";
    input.focus();
    runSearch("");
  });
  input.addEventListener("input", function () {
    clearTimeout(timer);
    timer = setTimeout(() => runSearch(input.value.trim()), 120);
  });
  input.addEventListener("keydown", function (e) {
    const items = Array.from(box.querySelectorAll("a.list-group-item"));
    if (!items.length) return;
    let i = items.findIndex((el) => el.classList.contains("active"));
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (i >= 0) items[i].classList.remove("active");
      items[(i + 1) % items.length].classList.add("active");
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (i >= 0) items[i].classList.remove("active");
      items[(i - 1 + items.length) % items.length].classList.add("active");
    } else if (e.key === "Enter" && i >= 0) {
      e.preventDefault();
      items[i].click();
    }
  });
  document.addEventListener("keydown", function (e) {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      bootstrap.Modal.getOrCreateInstance(modalEl).show();
    }
  });
})();
