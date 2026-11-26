(() => {
  "use strict";

  const idrFmt = new Intl.NumberFormat("id-ID");
  const monthLabelFmt = new Intl.DateTimeFormat("id-ID", {
    month: "short",
    year: "numeric",
    timeZone: "Asia/Jakarta",
  });
  const longMonthFmt = new Intl.DateTimeFormat("id-ID", {
    month: "long",
    year: "numeric",
    timeZone: "Asia/Jakarta",
  });
  const rowDateFmt = new Intl.DateTimeFormat("id-ID", {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "Asia/Jakarta",
  });

  function formatIdr(n) {
    return "Rp " + idrFmt.format(Math.round(Number(n) || 0));
  }

  function currentWibMonth() {
    const now = new Date();
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Jakarta",
      year: "numeric",
      month: "2-digit",
    }).formatToParts(now);
    const y = parts.find((p) => p.type === "year")?.value || "2026";
    const m = parts.find((p) => p.type === "month")?.value || "01";
    return `${y}-${m}`;
  }

  function currentWibDateTimeLocal() {
    const now = new Date();
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Jakarta",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).formatToParts(now);
    const get = (t) => parts.find((p) => p.type === t)?.value || "00";
    return `${get("year")}-${get("month")}-${get("day")}T${get("hour")}:${get("minute")}`;
  }

  function shiftMonth(monthKey, delta) {
    const [y, m] = monthKey.split("-").map(Number);
    const d = new Date(Date.UTC(y, m - 1 + delta, 1));
    const ny = d.getUTCFullYear();
    const nm = String(d.getUTCMonth() + 1).padStart(2, "0");
    return `${ny}-${nm}`;
  }

  function formatMonthName(monthKey, longForm = false) {
    const [y, m] = monthKey.split("-").map(Number);
    const d = new Date(Date.UTC(y, m - 1, 15));
    return (longForm ? longMonthFmt : monthLabelFmt).format(d);
  }

  function formatDateTimeWib(isoStr) {
    if (!isoStr) return "-";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return isoStr;
    return `${rowDateFmt.format(d)} WIB`;
  }

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined) continue;
      if (k === "className") node.className = v;
      else if (k === "textContent") node.textContent = v;
      else node.setAttribute(k, String(v));
    }
    for (const child of children) {
      if (typeof child === "string") node.appendChild(document.createTextNode(child));
      else if (child) node.appendChild(child);
    }
    return node;
  }

  // Accessible live announcement and single-slot toast helpers.
  const srAnnouncer = document.getElementById("sr-announcer");
  const toastRegion = document.getElementById("toast-region");
  let announceTimer = null;
  let toastTimer = null;

  function announce(msg) {
    if (!srAnnouncer) return;
    srAnnouncer.textContent = "";
    requestAnimationFrame(() => {
      srAnnouncer.textContent = msg;
    });
  }

  function showToast(msg, isError = false) {
    if (!toastRegion) return;
    clearTimeout(toastTimer);
    toastRegion.replaceChildren(
      el("div", {
        className: isError ? "toast-item toast-error" : "toast-item",
        textContent: msg,
      })
    );
    toastTimer = setTimeout(() => {
      toastRegion.replaceChildren();
    }, 3200);
  }

  // Accessible validation sync + :user-invalid fallback (from validate-input-after-interaction).
  const ValidationSync = (() => {
    const flagged = new WeakSet();
    const announced = new WeakSet();
    const dirtyState = new WeakMap();
    const supportsUserInvalid = typeof CSS !== "undefined" && CSS.supports && CSS.supports("selector(:user-invalid)");

    const linkError = (input, shown) => {
      const errorId = input.dataset.error;
      if (!errorId) return;
      const ids = (input.getAttribute("aria-describedby") || "")
        .split(/\s+/)
        .filter((id) => id && id !== errorId);
      if (shown) ids.push(errorId);
      if (ids.length) input.setAttribute("aria-describedby", ids.join(" "));
      else input.removeAttribute("aria-describedby");
    };

    const announceFieldError = (input) => {
      const errNode = input.dataset.error ? document.getElementById(input.dataset.error) : null;
      if (!errNode) return;
      const label = input.labels?.[0]?.textContent?.trim() || "";
      clearTimeout(announceTimer);
      announceTimer = setTimeout(() => {
        announce((label ? label + ": " : "") + errNode.textContent.trim());
      }, 500);
    };

    const syncField = (input, shouldAnnounce = false) => {
      if (!input.matches?.("input, select, textarea")) return;
      let isInvalid = false;
      if (supportsUserInvalid) {
        isInvalid = input.matches(":user-invalid");
      } else {
        const st = dirtyState.get(input);
        if (st?.hasBlurred) {
          isInvalid = !input.validity.valid;
          input.classList.toggle("user-invalid-fallback", isInvalid);
          input.classList.toggle("user-valid-fallback", !isInvalid);
        }
      }

      if (isInvalid) {
        if (shouldAnnounce && !announced.has(input)) {
          announceFieldError(input);
          announced.add(input);
        }
        input.setAttribute("aria-invalid", "true");
        linkError(input, true);
        flagged.add(input);
      } else if (flagged.has(input) || input.getAttribute("aria-invalid") !== "true") {
        input.setAttribute("aria-invalid", "false");
        linkError(input, false);
        flagged.delete(input);
        announced.delete(input);
      }
    };

    const init = () => {
      document.querySelectorAll("input, select, textarea").forEach((elItem) => syncField(elItem));

      document.addEventListener(
        "blur",
        (e) => {
          const t = e.target;
          if (!t.matches?.("input, select, textarea")) return;
          if (!supportsUserInvalid) {
            const st = dirtyState.get(t) || { hasInteracted: false, hasBlurred: false };
            st.hasBlurred = true;
            dirtyState.set(t, st);
          }
          syncField(t, true);
        },
        true
      );

      document.addEventListener("input", (e) => {
        const t = e.target;
        if (!t.matches?.("input, select, textarea")) return;
        if (!supportsUserInvalid) {
          const st = dirtyState.get(t) || { hasInteracted: false, hasBlurred: false };
          st.hasInteracted = true;
          dirtyState.set(t, st);
        }
        if (t.hasAttribute("aria-invalid")) syncField(t, false);
      });

      document.addEventListener(
        "change",
        (e) => {
          const t = e.target;
          if (!t.matches?.("input, select, textarea")) return;
          if (!supportsUserInvalid) {
            dirtyState.set(t, { hasInteracted: true, hasBlurred: true });
          }
          syncField(t, true);
        },
        true
      );

      document.addEventListener(
        "invalid",
        (e) => {
          const t = e.target;
          if (!t.matches?.("input, select, textarea")) return;
          announced.add(t);
          if (!supportsUserInvalid) {
            dirtyState.set(t, { hasInteracted: true, hasBlurred: true });
          }
          syncField(t, false);
        },
        true
      );

      document.addEventListener(
        "reset",
        (e) => {
          setTimeout(() => {
            [...(e.target.elements || [])].forEach((ctrl) => {
              dirtyState.delete(ctrl);
              ctrl.classList.remove("user-invalid-fallback", "user-valid-fallback");
              flagged.delete(ctrl);
              announced.delete(ctrl);
              if (ctrl.matches?.("input, select, textarea")) {
                ctrl.setAttribute("aria-invalid", "false");
                linkError(ctrl, false);
              }
            });
          });
        },
        true
      );
    };

    const forceMarkInvalid = (input, customMsg) => {
      if (customMsg && input.dataset.error) {
        const errSpan = document.getElementById("pin-error-text");
        if (input.id === "pin-input" && errSpan) errSpan.textContent = customMsg;
      }
      input.classList.add("user-invalid-fallback");
      input.setAttribute("aria-invalid", "true");
      linkError(input, true);
      flagged.add(input);
      announceFieldError(input);
    };

    return { init, forceMarkInvalid, syncField };
  })();

  // Color scheme toggle controller (following dark-mode-toggle guide).
  const ThemeManager = (() => {
    const meta = document.querySelector('meta[name="color-scheme"]');
    const mq = window.matchMedia("(prefers-color-scheme: dark)");

    const systemScheme = () => (mq.matches ? "dark" : "light");

    const getStored = () => {
      try {
        const v = localStorage.getItem("color-scheme");
        return v === "light" || v === "dark" ? v : null;
      } catch {
        return null;
      }
    };

    const applyMeta = (stored) => {
      if (meta) meta.content = stored ?? "light dark";
      syncSettingsRadios(stored);
      updateSystemLabel();
    };

    const setMode = (mode) => {
      try {
        if (mode === "system" || !mode) {
          localStorage.removeItem("color-scheme");
          applyMeta(null);
        } else {
          localStorage.setItem("color-scheme", mode);
          applyMeta(mode);
        }
      } catch {
        applyMeta(mode === "system" ? null : mode);
      }
    };

    const toggleTwoState = () => {
      const stored = getStored();
      const rendered = stored ?? systemScheme();
      const target = rendered === "dark" ? "light" : "dark";
      // Undo override by removing stored entry if target matches current OS preference.
      if (target === systemScheme()) {
        setMode("system");
      } else {
        setMode(target);
      }
      announce(`Tema diubah ke mode ${target === "dark" ? "gelap CRT" : "terang kertas"}.`);
    };

    const updateSystemLabel = () => {
      const lbl = document.getElementById("theme-system-label");
      if (lbl) {
        const cur = systemScheme() === "dark" ? "Saat ini gelap" : "Saat ini terang";
        lbl.textContent = `Ikuti sistem perangkat (${cur})`;
      }
    };

    const syncSettingsRadios = (stored) => {
      const targetVal = stored ?? "system";
      document.querySelectorAll('input[name="theme-mode"]').forEach((r) => {
        r.checked = r.value === targetVal;
      });
    };

    const init = () => {
      applyMeta(getStored());
      mq.addEventListener("change", () => updateSystemLabel());
      window.addEventListener("storage", (e) => {
        if (e.key === "color-scheme") applyMeta(getStored());
      });
      document.getElementById("theme-toggle-btn")?.addEventListener("click", toggleTwoState);
      document.querySelectorAll('input[name="theme-mode"]').forEach((r) => {
        r.addEventListener("change", () => {
          if (r.checked) setMode(r.value);
        });
      });
    };

    return { init };
  })();

  // Dialog setup with light-dismiss fallback for browsers lacking closedby.
  function setupDialogs() {
    const dialogs = document.querySelectorAll("dialog.retro-dialog");
    const supportsClosedBy = "closedBy" in HTMLDialogElement.prototype;
    dialogs.forEach((dlg) => {
      if (!supportsClosedBy) {
        dlg.addEventListener("click", (event) => {
          if (event.target !== dlg) return;
          const rect = dlg.getBoundingClientRect();
          const inside =
            rect.top <= event.clientY &&
            event.clientY <= rect.top + rect.height &&
            rect.left <= event.clientX &&
            event.clientX <= rect.left + rect.width;
          if (!inside) dlg.close();
        });
      }
    });

    document.querySelectorAll("[data-close-dialog]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = document.getElementById(btn.getAttribute("data-close-dialog"));
        if (target && target.open) target.close();
      });
    });

    // Close secondary filter <details> popover when clicking outside or pressing Escape.
    const filterDetails = document.getElementById("filter-more-details");
    if (filterDetails) {
      document.addEventListener("click", (e) => {
        if (filterDetails.open && !filterDetails.contains(e.target)) {
          filterDetails.open = false;
        }
      });
      filterDetails.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && filterDetails.open) {
          filterDetails.open = false;
          filterDetails.querySelector("summary")?.focus();
        }
      });
    }
  }

  // Application State
  const state = {
    month: currentWibMonth(),
    view: "ledger",
    categories: [],
    summary: null,
    expenses: [],
    trends: [],
    settings: { monthly_budget_idr: 0 },
    status: null,
    filters: {
      q: "",
      category: "",
      source: "",
      status: "",
      sort: "newest",
    },
    pendingDeleteId: null,
    inspectorExpense: null,
  };

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, {
      credentials: "same-origin",
      ...options,
      headers: {
        ...(options.body ? { "Content-Type": "application/json" } : {}),
        ...(options.headers || {}),
      },
    });
    if (resp.status === 401 && url !== "/api/login") {
      showAuthGate(true);
      throw new Error("Sesi berakhir. Silakan login kembali.");
    }
    const contentType = resp.headers.get("Content-Type") || "";
    const payload = contentType.includes("application/json") ? await resp.json() : null;
    if (!resp.ok) {
      throw new Error(payload?.error || `Permintaan gagal (${resp.status}).`);
    }
    return payload;
  }

  // Auth Gate
  const authGate = document.getElementById("auth-gate");
  const appShell = document.getElementById("app-shell");
  const pinUnsetBanner = document.getElementById("pin-unset-banner");
  const loginForm = document.getElementById("login-form");
  const pinInput = document.getElementById("pin-input");

  function showAuthGate(pinSet) {
    authGate.hidden = false;
    appShell.hidden = true;
    pinUnsetBanner.hidden = Boolean(pinSet);
    document.getElementById("login-submit").disabled = !pinSet;
    if (pinSet) setTimeout(() => pinInput?.focus(), 30);
  }

  function showAppShell() {
    authGate.hidden = true;
    appShell.hidden = false;
  }

  loginForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!loginForm.checkValidity()) {
      const firstInvalid = loginForm.querySelector(":invalid");
      firstInvalid?.focus();
      return;
    }
    const btn = document.getElementById("login-submit");
    btn.disabled = true;
    try {
      await apiFetch("/api/login", {
        method: "POST",
        body: JSON.stringify({ pin: pinInput.value }),
      });
      pinInput.value = "";
      loginForm.reset();
      showAppShell();
      await loadAllData();
    } catch (err) {
      ValidationSync.forceMarkInvalid(pinInput, err.message);
      pinInput.focus();
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("logout-btn").addEventListener("click", async () => {
    try {
      await apiFetch("/api/logout", { method: "POST", body: "{}" });
    } catch {}
    showAuthGate(true);
  });

  // View Switching
  function switchView(viewName) {
    state.view = viewName;
    const views = ["ledger", "receipts", "trends", "settings"];
    views.forEach((v) => {
      const sec = document.getElementById(`view-${v}`);
      if (sec) sec.hidden = v !== viewName;
    });
    document.querySelectorAll("[data-view]").forEach((btn) => {
      if (btn.getAttribute("data-view") === viewName) {
        btn.setAttribute("aria-current", "page");
      } else {
        btn.removeAttribute("aria-current");
      }
    });
    if (viewName === "trends") renderTrends();
    if (viewName === "receipts") renderReceiptsArchive();
    if (viewName === "settings") renderSettingsView();
  }

  document.querySelectorAll("[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.getAttribute("data-view")));
  });
  document.querySelectorAll("[data-nav-view]").forEach((link) => {
    link.addEventListener("click", (e) => {
      e.preventDefault();
      switchView(link.getAttribute("data-nav-view"));
    });
  });

  // Month Navigation
  function updateMonthLabel() {
    document.getElementById("month-label").textContent = formatMonthName(state.month, false);
    document.getElementById("ledger-page-title").textContent = `Buku Kas ${formatMonthName(state.month, true)}`;
  }

  document.getElementById("month-prev").addEventListener("click", () => {
    state.month = shiftMonth(state.month, -1);
    updateMonthLabel();
    loadAllData();
  });

  document.getElementById("month-next").addEventListener("click", () => {
    state.month = shiftMonth(state.month, 1);
    updateMonthLabel();
    loadAllData();
  });

  // Data Loading
  function setLedgerState(mode, errorText = "") {
    document.getElementById("ledger-loading").hidden = mode !== "loading";
    document.getElementById("ledger-error").hidden = mode !== "error";
    document.getElementById("ledger-empty").hidden = mode !== "empty";
    document.getElementById("ledger-table-wrap").hidden = mode !== "table";
    if (mode === "error") {
      document.getElementById("ledger-error-detail").textContent = errorText || "Terjadi kesalahan saat menghubungi server.";
    }
  }

  async function loadAllData() {
    updateMonthLabel();
    setLedgerState("loading");
    try {
      const qs = new URLSearchParams({
        month: state.month,
        q: state.filters.q,
        category: state.filters.category,
        source: state.filters.source,
        status: state.filters.status,
        sort: state.filters.sort,
      });

      const [catsRes, sumRes, expRes, trendsRes, settingsRes, statusRes] = await Promise.all([
        apiFetch("/api/categories"),
        apiFetch(`/api/summary?month=${encodeURIComponent(state.month)}`),
        apiFetch(`/api/expenses?${qs.toString()}`),
        apiFetch(`/api/trends?month=${encodeURIComponent(state.month)}`),
        apiFetch("/api/settings"),
        apiFetch("/api/status"),
      ]);

      state.categories = catsRes.categories || [];
      state.summary = sumRes;
      state.expenses = expRes.expenses || [];
      state.trends = trendsRes.months || [];
      state.settings = settingsRes;
      state.status = statusRes;

      populateCategorySelects();
      renderSummaryHero();
      renderLedgerRows();
      if (state.view === "receipts") renderReceiptsArchive();
      if (state.view === "trends") renderTrends();
      if (state.view === "settings") renderSettingsView();
    } catch (err) {
      setLedgerState("error", err.message);
    }
  }

  async function refreshExpensesOnly() {
    try {
      const qs = new URLSearchParams({
        month: state.month,
        q: state.filters.q,
        category: state.filters.category,
        source: state.filters.source,
        status: state.filters.status,
        sort: state.filters.sort,
      });
      const expRes = await apiFetch(`/api/expenses?${qs.toString()}`);
      state.expenses = expRes.expenses || [];
      renderLedgerRows();
    } catch (err) {
      setLedgerState("error", err.message);
    }
  }

  function populateCategorySelects() {
    const filterSel = document.getElementById("filter-category");
    const modalSel = document.getElementById("exp-category");
    const curFilter = state.filters.category;
    const curModal = modalSel.value;

    filterSel.replaceChildren(el("option", { value: "", textContent: "Semua kategori" }));
    modalSel.replaceChildren();

    state.categories.forEach((cat) => {
      filterSel.appendChild(el("option", { value: cat.slug, textContent: cat.name }));
      modalSel.appendChild(el("option", { value: cat.slug, textContent: cat.name }));
    });

    filterSel.value = curFilter;
    if (curModal && state.categories.some((c) => c.slug === curModal)) {
      modalSel.value = curModal;
    }
  }

  // Render Unified Compact Columnar Summary Strip
  function renderSummaryHero() {
    const s = state.summary;
    if (!s) return;

    document.getElementById("slip-tx-count").textContent = `${s.tx_count} CATATAN`;
    document.getElementById("hero-total-idr").textContent = formatIdr(s.total_spent_idr);

    const compareEl = document.getElementById("hero-prev-compare");
    if (s.prev_month_total_idr === null || s.delta_pct === null) {
      compareEl.textContent = `Belum ada pembanding di ${formatMonthName(s.prev_month_key, false)}.`;
    } else {
      const sign = s.delta_pct > 0 ? "+" : "";
      compareEl.textContent = `Vs ${formatMonthName(s.prev_month_key, false)}: ${sign}${s.delta_pct}%`;
    }

    const usedLabel = document.getElementById("budget-used-label");
    const remLabel = document.getElementById("budget-remaining-label");
    const bar = document.getElementById("budget-progressbar");
    const fill = document.getElementById("budget-bar-fill");
    const dailyEl = document.getElementById("daily-allowance-text");
    const setBudgetBtn = document.getElementById("hero-set-budget-btn");

    if (s.monthly_budget_idr > 0) {
      const pct = Math.round((s.total_spent_idr / s.monthly_budget_idr) * 100);
      const clamped = Math.min(100, Math.max(0, pct));
      usedLabel.textContent = `Terpakai ${pct}% dari ${formatIdr(s.monthly_budget_idr)}`;
      remLabel.textContent = s.remaining_budget_idr >= 0
        ? `Sisa ${formatIdr(s.remaining_budget_idr)}`
        : `Lebih ${formatIdr(Math.abs(s.remaining_budget_idr))}`;
      bar.setAttribute("aria-valuenow", String(clamped));
      fill.style.width = `${clamped}%`;
      fill.dataset.tone = pct >= 100 ? "over" : pct >= 80 ? "warn" : "ok";
      dailyEl.textContent = s.remaining_budget_idr >= 0
        ? `Kuota ${s.remaining_days} hari: ${formatIdr(s.daily_allowance_idr)} / hari.`
        : "Melewati batas anggaran bulan ini.";
      setBudgetBtn.hidden = true;
    } else {
      usedLabel.textContent = "Anggaran belum diatur";
      remLabel.textContent = "-";
      bar.setAttribute("aria-valuenow", "0");
      fill.style.width = "0%";
      delete fill.dataset.tone;
      dailyEl.textContent = "Atur batas bulanan untuk melihat kuota harian.";
      setBudgetBtn.hidden = false;
    }

    const reviewBtn = document.getElementById("hero-review-btn");
    if (s.needs_review_count > 0) {
      reviewBtn.hidden = false;
      reviewBtn.textContent = `${s.needs_review_count} perlu cek`;
    } else {
      reviewBtn.hidden = true;
    }

    const catBar = document.getElementById("top-categories-bar");
    const catHost = document.getElementById("top-categories-list");
    catBar.replaceChildren();
    catHost.replaceChildren();

    const activeCats = (s.categories || []).filter((c) => c.spent_idr > 0).slice(0, 4);
    if (activeCats.length === 0) {
      catHost.appendChild(
        el("p", {
          className: "hero-compare",
          textContent: "Belum ada transaksi bulan ini.",
        })
      );
      return;
    }

    activeCats.forEach((cat, idx) => {
      const share = Math.max(4, Number(cat.share_pct) || 0);
      catBar.appendChild(
        el("div", {
          className: `cat-seg-slice cat-seg-${idx}`,
          style: `width: ${share}%`,
        })
      );
      catHost.appendChild(
        el("div", { className: "cat-legend-item" }, [
          el("span", { className: `cat-swatch cat-seg-${idx}`, "aria-hidden": "true" }),
          el("span", { className: "cat-legend-name", textContent: cat.name }),
          el("span", { className: "cat-legend-pct mono-num", textContent: `${cat.share_pct}%` }),
        ])
      );
    });
  }

  // Render 5-Column Ledger Table
  function hasActiveFilters() {
    return Boolean(
      state.filters.q || state.filters.category || state.filters.source || state.filters.status
    );
  }

  function renderLedgerRows() {
    const countEl = document.getElementById("ledger-active-count");
    countEl.textContent = `${state.expenses.length} baris`;

    if (state.expenses.length === 0) {
      const filtered = hasActiveFilters();
      document.getElementById("ledger-empty-title").textContent = filtered
        ? "Tidak ada catatan yang cocok dengan filter."
        : `Belum ada pengeluaran tercatat pada ${formatMonthName(state.month, true)}.`;
      document.getElementById("ledger-empty-desc").textContent = filtered
        ? "Ubah kata kunci pencarian atau reset filter untuk melihat semua catatan bulan ini."
        : "Kirim foto struk ke bot Telegram Anda atau catat langsung lewat tombol di bawah.";
      document.getElementById("empty-reset-filter-btn").hidden = !filtered;
      document.getElementById("empty-upload-btn").hidden = filtered;
      document.getElementById("empty-manual-btn").hidden = filtered;
      setLedgerState("empty");
      return;
    }

    const tbody = document.getElementById("ledger-tbody");
    tbody.replaceChildren();

    state.expenses.forEach((exp) => {
      const row = document.createElement("tr");

      // Col 1: Time
      row.appendChild(
        el("th", { scope: "row", className: "mono-num", textContent: formatDateTimeWib(exp.occurred_at) })
      );

      // Col 2: Merchant & Notes
      row.appendChild(
        el("td", {}, [
          el("div", { className: "cell-stack" }, [
            el("span", { className: "merchant-name", textContent: exp.merchant }),
            exp.notes ? el("span", { className: "merchant-sub", textContent: exp.notes }) : null,
          ]),
        ])
      );

      // Col 3: Category, Payment & Source
      const catLabel = exp.category_name || exp.category_slug;
      const srcLabel = exp.source === "telegram" ? "Telegram" : "Web";
      row.appendChild(
        el("td", {}, [
          el("div", { className: "cell-stack" }, [
            el("span", { textContent: catLabel }),
            el("span", { className: "merchant-sub", textContent: `${exp.payment_method} · ${srcLabel}` }),
          ]),
        ])
      );

      // Col 4: Status & Amount IDR
      const isReview = exp.status === "needs_review";
      row.appendChild(
        el("td", { className: "col-num" }, [
          el("div", { className: "cell-stack-right" }, [
            el("span", { className: "amount-figure mono-num", textContent: formatIdr(exp.amount_idr) }),
            el("span", {
              className: isReview ? "status-stamp status-review" : "status-stamp status-confirmed",
              textContent: isReview ? "Perlu Cek" : "Terkonfirmasi",
            }),
          ]),
        ])
      );

      // Col 5: Actions
      const actionBox = el("div", { className: "row-actions" });
      if (exp.receipt_url) {
        const thumbImg = el("img", {
          src: exp.receipt_url,
          alt: `Thumbnail struk ${exp.merchant}`,
          width: "24",
          height: "24",
          loading: "lazy",
        });
        const receiptBtn = el("button", { type: "button", className: "thumb-btn" }, [
          thumbImg,
          el("span", { textContent: "Struk" }),
        ]);
        receiptBtn.addEventListener("click", () => openReceiptInspector(exp));
        actionBox.appendChild(receiptBtn);
      }

      const editBtn = el("button", {
        type: "button",
        className: "btn btn-secondary btn-sm",
        textContent: "Edit",
      });
      editBtn.addEventListener("click", () => openExpenseModal(exp));
      actionBox.appendChild(editBtn);

      const delBtn = el("button", {
        type: "button",
        className: "btn btn-ghost btn-sm",
        textContent: "Hapus",
      });
      delBtn.addEventListener("click", () => openDeleteConfirm(exp));
      actionBox.appendChild(delBtn);

      row.appendChild(el("td", { className: "col-actions" }, [actionBox]));
      tbody.appendChild(row);
    });

    setLedgerState("table");
  }

  // Receipts Archive Gallery
  function renderReceiptsArchive() {
    const withReceipts = state.expenses.filter((e) => Boolean(e.receipt_url));
    const emptyBox = document.getElementById("receipts-empty");
    const grid = document.getElementById("receipts-grid");
    grid.replaceChildren();

    if (withReceipts.length === 0) {
      emptyBox.hidden = false;
      return;
    }
    emptyBox.hidden = true;

    withReceipts.forEach((exp, idx) => {
      const img = el("img", {
        src: exp.receipt_url,
        alt: `Foto struk ${exp.merchant} senilai ${formatIdr(exp.amount_idr)}`,
        width: "320",
        height: "240",
        loading: idx < 4 ? "eager" : "lazy",
      });
      const imgBtn = el("button", {
        type: "button",
        className: "receipt-card-img-btn",
        "aria-label": `Buka bukti struk ${exp.merchant}`,
      }, [img]);
      imgBtn.addEventListener("click", () => openReceiptInspector(exp));

      const card = el("article", { className: "receipt-card" }, [
        imgBtn,
        el("div", { className: "receipt-card-body" }, [
          el("div", { className: "receipt-card-meta" }, [
            el("span", { className: "meta-mono", textContent: formatDateTimeWib(exp.occurred_at) }),
            el("span", {
              className: exp.status === "needs_review" ? "status-stamp status-review" : "status-stamp status-confirmed",
              textContent: exp.status === "needs_review" ? "Perlu Cek" : "Terkonfirmasi",
            }),
          ]),
          el("strong", { className: "merchant-name", textContent: exp.merchant }),
          el("span", { className: "mono-num", textContent: formatIdr(exp.amount_idr) }),
        ]),
      ]);
      grid.appendChild(card);
    });
  }

  // Accessible SVG Charts & Category Budget Table
  function renderBarSvgChart(hostEl, bars, readoutEl, emptyText) {
    hostEl.replaceChildren();
    if (!bars.length || bars.every((b) => b.value === 0)) {
      hostEl.appendChild(el("p", { className: "meta-note", textContent: emptyText }));
      readoutEl.textContent = emptyText;
      return;
    }

    const ns = "http://www.w3.org/2000/svg";
    const isCompactSeries = bars.length <= 8;
    const width = isCompactSeries ? 380 : 620;
    const height = isCompactSeries ? 190 : 200;
    const fontSize = isCompactSeries ? "12" : "13";
    const padL = 8;
    const padR = 8;
    const padT = 14;
    const padB = 28;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;
    const maxVal = Math.max(...bars.map((b) => b.value), 1);

    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("class", isCompactSeries ? "chart-svg" : "chart-svg chart-svg-wide");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "Grafik batang pengeluaran");

    const baseLine = document.createElementNS(ns, "line");
    baseLine.setAttribute("x1", String(padL));
    baseLine.setAttribute("x2", String(width - padR));
    baseLine.setAttribute("y1", String(padT + plotH));
    baseLine.setAttribute("y2", String(padT + plotH));
    baseLine.setAttribute("stroke", "currentColor");
    baseLine.setAttribute("stroke-opacity", "0.35");
    svg.appendChild(baseLine);

    const step = plotW / bars.length;
    const barW = Math.max(8, Math.min(44, step * 0.68));

    bars.forEach((b, i) => {
      const h = b.value > 0 ? Math.max(4, Math.round((b.value / maxVal) * plotH)) : 2;
      const colX = padL + i * step;
      const x = colX + (step - barW) / 2;
      const y = padT + plotH - h;

      const hitRect = document.createElementNS(ns, "rect");
      hitRect.setAttribute("x", colX.toFixed(1));
      hitRect.setAttribute("y", String(padT));
      hitRect.setAttribute("width", step.toFixed(1));
      hitRect.setAttribute("height", String(plotH));
      hitRect.setAttribute("tabindex", "0");
      hitRect.setAttribute("role", "button");
      hitRect.setAttribute("aria-label", b.detail);
      hitRect.setAttribute("class", "chart-hit");

      const selectBar = () => {
        readoutEl.textContent = b.detail;
      };
      hitRect.addEventListener("click", selectBar);
      hitRect.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          selectBar();
        }
      });

      const rect = document.createElementNS(ns, "rect");
      rect.setAttribute("x", x.toFixed(1));
      rect.setAttribute("y", y.toFixed(1));
      rect.setAttribute("width", barW.toFixed(1));
      rect.setAttribute("height", String(h));
      rect.setAttribute("pointer-events", "none");
      rect.setAttribute("class", b.value > 0 ? "chart-bar" : "chart-bar chart-bar-muted");

      svg.appendChild(hitRect);
      svg.appendChild(rect);

      if (b.showTick) {
        const lbl = document.createElementNS(ns, "text");
        lbl.setAttribute("x", (x + barW / 2).toFixed(1));
        lbl.setAttribute("y", String(height - 8));
        lbl.setAttribute("text-anchor", "middle");
        lbl.setAttribute("fill", "currentColor");
        lbl.setAttribute("font-size", fontSize);
        lbl.setAttribute("font-family", "IBM Plex Mono, monospace");
        lbl.textContent = b.tick;
        svg.appendChild(lbl);
      }
    });

    hostEl.appendChild(svg);
  }

  function renderTrends() {
    const s = state.summary;
    if (s) {
      document.getElementById("daily-chart-total").textContent = formatIdr(s.total_spent_idr);
      const dailyBars = (s.daily || []).map((d) => ({
        value: d.total_idr,
        tick: String(d.day),
        showTick: d.day === 1 || d.day % 5 === 0 || d.day === s.daily.length,
        detail: `${d.date}: ${formatIdr(d.total_idr)} (${d.tx_count} transaksi)`,
      }));
      renderBarSvgChart(
        document.getElementById("daily-chart-host"),
        dailyBars,
        document.getElementById("daily-chart-readout"),
        "Belum ada transaksi harian pada bulan ini."
      );

      const catTbody = document.getElementById("cat-budget-tbody");
      catTbody.replaceChildren();
      (s.categories || []).forEach((c) => {
        const hasBudget = c.budget_idr > 0;
        const rem = hasBudget ? c.budget_idr - c.spent_idr : null;
        let statusCls = "status-confirmed";
        let statusTxt = "Tanpa Batas";
        if (hasBudget) {
          if (c.spent_idr > c.budget_idr) {
            statusCls = "status-over";
            statusTxt = "Melebihi";
          } else if (c.budget_pct >= 80) {
            statusCls = "status-review";
            statusTxt = "Mendekati";
          } else {
            statusCls = "status-confirmed";
            statusTxt = "Aman";
          }
        }
        const tr = el("tr", {}, [
          el("th", { scope: "row", textContent: c.name }),
          el("td", { className: "col-num mono-num", textContent: String(c.tx_count) }),
          el("td", { className: "col-num mono-num", textContent: formatIdr(c.spent_idr) }),
          el("td", { className: "col-num mono-num", textContent: hasBudget ? formatIdr(c.budget_idr) : "-" }),
          el("td", { className: "col-num mono-num", textContent: rem !== null ? formatIdr(rem) : "-" }),
          el("td", {}, [el("span", { className: `status-stamp ${statusCls}`, textContent: statusTxt })]),
        ]);
        catTbody.appendChild(tr);
      });
    }

    const monthlyBars = (state.trends || []).map((m) => ({
      value: m.total_idr,
      tick: formatMonthName(m.month_key, false),
      showTick: true,
      detail: `${formatMonthName(m.month_key, true)}: ${formatIdr(m.total_idr)} (${m.tx_count} transaksi)`,
    }));
    renderBarSvgChart(
      document.getElementById("monthly-chart-host"),
      monthlyBars,
      document.getElementById("monthly-chart-readout"),
      "Belum ada riwayat transaksi pada 6 bulan terakhir."
    );
  }

  // Settings View
  function renderSettingsView() {
    const budgetInput = document.getElementById("setting-monthly-budget");
    if (budgetInput) budgetInput.value = String(state.settings.monthly_budget_idr || 0);

    const catList = document.getElementById("category-budget-list");
    catList.replaceChildren();
    state.categories.forEach((cat) => {
      const inp = el("input", {
        type: "number",
        min: "0",
        step: "1000",
        value: String(cat.budget_idr || 0),
        "aria-label": `Anggaran kategori ${cat.name}`,
      });
      const saveBtn = el("button", { type: "button", className: "btn btn-secondary btn-sm", textContent: "Simpan" });
      saveBtn.addEventListener("click", async () => {
        saveBtn.disabled = true;
        try {
          await apiFetch(`/api/categories/${encodeURIComponent(cat.slug)}`, {
            method: "PUT",
            body: JSON.stringify({ name: cat.name, budget_idr: Math.max(0, Number(inp.value) || 0) }),
          });
          showToast(`Anggaran kategori ${cat.name} disimpan.`);
          await loadAllData();
        } catch (err) {
          showToast(err.message, true);
        } finally {
          saveBtn.disabled = false;
        }
      });

      const row = el("div", { className: "cat-budget-row" }, [
        el("span", { textContent: cat.name }),
        inp,
        saveBtn,
      ]);
      catList.appendChild(row);
    });

    if (state.status) {
      const setStatusLed = (nodeId, ok, label) => {
        const node = document.getElementById(nodeId);
        if (!node) return;
        node.replaceChildren(
          el("span", { className: ok ? "led-square led-on" : "led-square led-off", "aria-hidden": "true" }),
          el("span", { textContent: label })
        );
      };
      setStatusLed(
        "status-telegram",
        state.status.telegram_configured,
        state.status.telegram_configured ? `Terhubung (${state.status.whitelist_count || "Semua"} ID)` : "Token belum diisi"
      );
      setStatusLed(
        "status-gemini",
        state.status.gemini_configured,
        state.status.gemini_configured ? `Aktif (${state.status.gemini_model})` : "Mode caption manual"
      );
      document.getElementById("status-tz").textContent = state.status.timezone || "UTC+7";
      document.getElementById("status-counts").textContent = `${state.status.total_expenses} / ${state.status.total_receipts}`;
      document.getElementById("status-db-size").textContent = `${Math.max(1, Math.round((state.status.db_size_bytes || 0) / 1024))} KB`;
    }
  }

  // Filters & Export
  let searchDebounce = null;
  document.getElementById("filter-search").addEventListener("input", (e) => {
    state.filters.q = e.target.value;
    clearTimeout(searchDebounce);
    searchDebounce = setTimeout(refreshExpensesOnly, 220);
  });
  ["filter-category", "filter-source", "filter-status", "filter-sort"].forEach((id) => {
    document.getElementById(id).addEventListener("change", (e) => {
      const key = id.replace("filter-", "");
      state.filters[key] = e.target.value;
      refreshExpensesOnly();
    });
  });

  function resetFilters() {
    state.filters = { q: "", category: "", source: "", status: "", sort: "newest" };
    document.getElementById("filter-search").value = "";
    document.getElementById("filter-category").value = "";
    document.getElementById("filter-source").value = "";
    document.getElementById("filter-status").value = "";
    document.getElementById("filter-sort").value = "newest";
    const fd = document.getElementById("filter-more-details");
    if (fd) fd.open = false;
    refreshExpensesOnly();
  }

  document.getElementById("filter-reset-btn").addEventListener("click", resetFilters);
  document.getElementById("empty-reset-filter-btn").addEventListener("click", resetFilters);
  document.getElementById("refresh-data-btn").addEventListener("click", loadAllData);
  document.getElementById("ledger-retry-btn").addEventListener("click", loadAllData);
  document.getElementById("hero-set-budget-btn")?.addEventListener("click", () => {
    switchView("settings");
    document.getElementById("setting-monthly-budget")?.focus();
  });

  document.getElementById("hero-review-btn").addEventListener("click", () => {
    state.filters.status = "needs_review";
    document.getElementById("filter-status").value = "needs_review";
    refreshExpensesOnly();
    document.getElementById("ledger-section-title").scrollIntoView({ behavior: "auto" });
  });

  document.getElementById("export-csv-btn").addEventListener("click", () => {
    window.location.href = `/api/export.csv?month=${encodeURIComponent(state.month)}`;
  });

  // Add / Edit Expense Modal
  const expenseDialog = document.getElementById("expense-dialog");
  const expenseForm = document.getElementById("expense-form");

  function openExpenseModal(existing = null) {
    expenseForm.reset();
    populateCategorySelects();
    document.getElementById("exp-id").value = existing ? String(existing.id) : "";
    document.getElementById("expense-dialog-title").textContent = existing ? `Edit Catatan #${existing.id}` : "Catat Pengeluaran Baru";
    document.getElementById("exp-merchant").value = existing ? existing.merchant : "";
    document.getElementById("exp-amount").value = existing ? String(existing.amount_idr) : "";
    document.getElementById("exp-category").value = existing ? existing.category_slug : (state.categories[0]?.slug || "makan");
    document.getElementById("exp-payment").value = existing ? existing.payment_method : "QRIS";
    document.getElementById("exp-status").value = existing ? existing.status : "confirmed";
    document.getElementById("exp-notes").value = existing ? existing.notes : "";
    document.getElementById("exp-datetime").value = existing?.occurred_at ? existing.occurred_at.slice(0, 16) : currentWibDateTimeLocal();

    expenseForm.querySelectorAll("input, select, textarea").forEach((ctrl) => ValidationSync.syncField(ctrl, false));
    expenseDialog.showModal();
  }

  document.getElementById("open-add-expense-btn").addEventListener("click", () => openExpenseModal(null));
  document.getElementById("empty-manual-btn").addEventListener("click", () => openExpenseModal(null));

  expenseForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!expenseForm.checkValidity()) {
      expenseForm.querySelector(":invalid")?.focus();
      return;
    }
    const id = document.getElementById("exp-id").value;
    const payload = {
      merchant: document.getElementById("exp-merchant").value.trim(),
      amount_idr: Number(document.getElementById("exp-amount").value),
      category_slug: document.getElementById("exp-category").value,
      payment_method: document.getElementById("exp-payment").value,
      occurred_at: document.getElementById("exp-datetime").value,
      status: document.getElementById("exp-status").value,
      notes: document.getElementById("exp-notes").value.trim(),
    };
    const btn = document.getElementById("exp-submit-btn");
    btn.disabled = true;
    try {
      if (id) {
        await apiFetch(`/api/expenses/${id}`, { method: "PUT", body: JSON.stringify(payload) });
        showToast("Catatan pengeluaran diperbarui.");
      } else {
        await apiFetch("/api/expenses", { method: "POST", body: JSON.stringify(payload) });
        showToast("Pengeluaran baru dicatat.");
      }
      expenseDialog.close();
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  // Upload Receipt Photo Modal
  const uploadDialog = document.getElementById("upload-dialog");
  const uploadForm = document.getElementById("upload-form");
  const uploadInput = document.getElementById("upload-file-input");
  const uploadPreviewWrap = document.getElementById("upload-preview-wrap");
  const uploadPreviewImg = document.getElementById("upload-preview-img");

  function openUploadModal() {
    uploadForm.reset();
    uploadPreviewWrap.hidden = true;
    uploadPreviewImg.removeAttribute("src");
    uploadDialog.showModal();
  }

  ["hero-upload-btn", "empty-upload-btn", "receipts-upload-btn", "receipts-empty-upload-btn"].forEach((id) => {
    document.getElementById(id)?.addEventListener("click", openUploadModal);
  });

  uploadInput.addEventListener("change", () => {
    const file = uploadInput.files?.[0];
    if (!file) {
      uploadPreviewWrap.hidden = true;
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      uploadPreviewImg.src = String(reader.result || "");
      uploadPreviewWrap.hidden = false;
    };
    reader.readAsDataURL(file);
  });

  uploadForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!uploadForm.checkValidity() || !uploadInput.files?.[0]) {
      uploadInput.focus();
      return;
    }
    const file = uploadInput.files[0];
    const btn = document.getElementById("upload-submit-btn");
    btn.disabled = true;
    btn.textContent = "Memproses Struk...";
    try {
      const b64 = await new Promise((resolve, reject) => {
        const r = new FileReader();
        r.onload = () => resolve(String(r.result || ""));
        r.onerror = () => reject(new Error("Gagal membaca berkas gambar."));
        r.readAsDataURL(file);
      });
      const res = await apiFetch("/api/upload-receipt", {
        method: "POST",
        body: JSON.stringify({
          filename: file.name,
          mime_type: file.type || "image/jpeg",
          image_base64: b64,
          caption: document.getElementById("upload-caption-input").value.trim(),
        }),
      });
      uploadDialog.close();
      showToast(`Struk berhasil diarsipkan (${res.expense?.merchant || "tersimpan"}).`);
      await loadAllData();
      if (res.expense) openReceiptInspector(res.expense);
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Proses & Simpan Struk";
    }
  });

  // Receipt Inspector Modal
  const receiptDialog = document.getElementById("receipt-dialog");

  function openReceiptInspector(exp) {
    state.inspectorExpense = exp;
    document.getElementById("inspector-img").src = exp.receipt_url || "";
    document.getElementById("inspector-img").alt = `Foto struk ${exp.merchant}`;
    document.getElementById("inspector-merchant").textContent = exp.merchant;
    document.getElementById("inspector-amount").textContent = formatIdr(exp.amount_idr);
    document.getElementById("inspector-time").textContent = formatDateTimeWib(exp.occurred_at);
    document.getElementById("inspector-category").textContent = exp.category_name || exp.category_slug;
    document.getElementById("inspector-payment").textContent = exp.payment_method;
    document.getElementById("inspector-source").textContent = exp.source === "telegram" ? "Bot Telegram" : "Upload Web";
    document.getElementById("inspector-status").textContent = exp.status === "confirmed" ? "Terkonfirmasi" : "Perlu Cek";
    document.getElementById("inspector-notes").textContent = exp.notes || "-";

    const list = document.getElementById("inspector-items-list");
    list.replaceChildren();
    if (Array.isArray(exp.items) && exp.items.length > 0) {
      exp.items.forEach((it) => {
        list.appendChild(
          el("li", {
            textContent: `${it.qty || 1}x ${it.name || "Item"} (${formatIdr(it.price_idr || 0)})`,
          })
        );
      });
    } else {
      list.appendChild(el("li", { textContent: "Tidak ada rincian item terpisah." }));
    }

    document.getElementById("inspector-confirm-btn").hidden = exp.status === "confirmed";
    receiptDialog.showModal();
  }

  document.getElementById("inspector-confirm-btn").addEventListener("click", async () => {
    const exp = state.inspectorExpense;
    if (!exp) return;
    try {
      await apiFetch(`/api/expenses/${exp.id}`, {
        method: "PUT",
        body: JSON.stringify({ status: "confirmed" }),
      });
      receiptDialog.close();
      showToast("Status transaksi dikonfirmasi.");
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("inspector-edit-btn").addEventListener("click", () => {
    const exp = state.inspectorExpense;
    receiptDialog.close();
    if (exp) openExpenseModal(exp);
  });

  // Delete Confirmation Modal
  const confirmDialog = document.getElementById("confirm-dialog");

  function openDeleteConfirm(exp) {
    state.pendingDeleteId = exp.id;
    document.getElementById("confirm-dialog-message").textContent =
      `Hapus catatan "${exp.merchant}" senilai ${formatIdr(exp.amount_idr)} beserta foto struknya (jika ada)? Tindakan ini tidak dapat dibatalkan.`;
    confirmDialog.showModal();
  }

  document.getElementById("confirm-delete-btn").addEventListener("click", async () => {
    if (!state.pendingDeleteId) return;
    const btn = document.getElementById("confirm-delete-btn");
    btn.disabled = true;
    try {
      await apiFetch(`/api/expenses/${state.pendingDeleteId}`, { method: "DELETE" });
      confirmDialog.close();
      showToast("Catatan pengeluaran dihapus.");
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
      state.pendingDeleteId = null;
    }
  });

  // Settings Forms & Density
  document.getElementById("budget-settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target;
    if (!form.checkValidity()) {
      form.querySelector(":invalid")?.focus();
      return;
    }
    const val = Math.max(0, Number(document.getElementById("setting-monthly-budget").value) || 0);
    try {
      await apiFetch("/api/settings", {
        method: "PUT",
        body: JSON.stringify({ monthly_budget_idr: val }),
      });
      showToast("Anggaran bulanan diperbarui.");
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("add-category-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target;
    if (!form.checkValidity()) {
      form.querySelector(":invalid")?.focus();
      return;
    }
    const name = document.getElementById("new-cat-name").value.trim();
    const budget = Math.max(0, Number(document.getElementById("new-cat-budget").value) || 0);
    try {
      await apiFetch("/api/categories", {
        method: "POST",
        body: JSON.stringify({ name, budget_idr: budget }),
      });
      form.reset();
      showToast(`Kategori "${name}" ditambahkan.`);
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  function initDensity() {
    let saved = "comfortable";
    try {
      saved = localStorage.getItem("kas-retro-density") || "comfortable";
    } catch {}
    const apply = (val) => {
      document.body.classList.toggle("density-compact", val === "compact");
      document.querySelectorAll('input[name="table-density"]').forEach((r) => {
        r.checked = r.value === val;
      });
    };
    apply(saved);
    document.querySelectorAll('input[name="table-density"]').forEach((r) => {
      r.addEventListener("change", () => {
        if (r.checked) {
          try {
            localStorage.setItem("kas-retro-density", r.value);
          } catch {}
          apply(r.value);
        }
      });
    });
  }

  // Bootstrap
  async function boot() {
    ValidationSync.init();
    ThemeManager.init();
    initDensity();
    setupDialogs();

    try {
      const sess = await apiFetch("/api/session");
      if (sess.auth) {
        showAppShell();
        await loadAllData();
      } else {
        showAuthGate(Boolean(sess.pin_set));
      }
    } catch {
      showAuthGate(true);
    }
  }

  boot();
})();
