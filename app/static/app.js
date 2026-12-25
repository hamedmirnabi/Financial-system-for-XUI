const state = {
  token: localStorage.getItem("xui_billing_token") || "",
  theme: localStorage.getItem("warpdrive_theme_v2") || "light",
  user: null,
  currency: "تومان",
  plans: [],
  groups: [],
  clients: [],
  inbounds: [],
  panelUsers: [],
  lastDashboard: null,
  revenueChart: null,
  groupChart: null,
  revenuePeriod: "daily",
  clientPage: 1,
  clientPageSize: 10,
  expiringPage: 1,
  expiringPageSize: 5,
};

const TAB_TITLES = {
  dashboard: "داشبورد",
  clients: "کاربران و تمدید",
  pending: "نیاز به تأیید",
  transactions: "تراکنش‌ها و تسویه",
  finance: "هزینه‌ها، سود و تخفیف",
  plans: "پلن‌ها و گروه‌ها",
  users: "نمایندگان و کیف پول",
  "server-monitor": "مانیتورینگ سرورها",
  monitoring: "مانیتورینگ و لاگ عملیات",
  settings: "سرورها، بکاپ و تنظیمات",
};

function refreshIcons() {
  if (window.lucide && typeof window.lucide.createIcons === "function") {
    window.lucide.createIcons();
  }
}

function applyTheme(theme) {
  state.theme = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", state.theme);
  localStorage.setItem("warpdrive_theme_v2", state.theme);
  const iconEl = document.getElementById("theme-icon");
  if (iconEl) {
    iconEl.setAttribute("data-lucide", state.theme === "dark" ? "sun" : "moon");
    refreshIcons();
  }
  if (state.lastDashboard) {
    renderRevenueChart();
    renderGroupChart();
  }
  if (typeof window.rerenderServerMonitorCharts === "function") {
    window.rerenderServerMonitorCharts();
  }
}

const SOURCE_LABELS = {
  billing_panel: "پنل مالی",
  auto_sync: "رصد خودکار",
  manual: "ثبت دستی",
};

const EVENT_LABELS = {
  new_client: "کاربر جدید",
  renewal: "تمدید",
  traffic_reset: "ریست حجم",
  topup: "افزایش حجم",
};

function isAdmin() {
  return !state.user || (state.user.role || "admin") === "admin";
}

function fmtNum(n) {
  return Number(n || 0).toLocaleString("fa-IR");
}

function fmtMoney(n, cur = state.currency) {
  return `${fmtNum(Math.round(Number(n || 0)))} ${cur}`;
}

function fmtGb(n) {
  const num = Number(n || 0);
  const rounded = Math.round(num * 100) / 100;
  return `${rounded.toLocaleString("fa-IR", { maximumFractionDigits: 2 })} GB`;
}

function fmtDays(n) {
  const num = Number(n || 0);
  const rounded = Math.round(num * 10) / 10;
  return `${rounded.toLocaleString("fa-IR", { maximumFractionDigits: 1 })} روز`;
}

function fmtDate(iso) {
  if (!iso) return "—";
  try {
    return new Intl.DateTimeFormat("fa-IR", {
      dateStyle: "short",
      timeStyle: "short",
    }).format(new Date(iso));
  } catch {
    return iso;
  }
}

function randomStr(len = 9) {
  const chars = "abcdefghijklmnopqrstuvwxyz0123456789";
  let out = "";
  for (let i = 0; i < len; i++) out += chars[Math.floor(Math.random() * chars.length)];
  return out;
}

function toast(msg, type = "success") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  document.getElementById("toast-container").appendChild(el);
  setTimeout(() => el.remove(), 3800);
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("لینک با موفقیت کپی شد.");
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    toast("لینک کپی شد.");
  }
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
  if (options.body && typeof options.body === "object" && !(options.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.body);
  }
  const res = await fetch(path, { ...options, headers });
  if (res.status === 401) {
    logout();
    throw new Error("نشست کاربری منقضی شده است.");
  }
  if (!res.ok) {
    let detail = `خطای HTTP ${res.status}`;
    try {
      const err = await res.json();
      detail = err.detail || detail;
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

function showModal(title, html, wide = false) {
  document.getElementById("modal-title").textContent = title;
  document.getElementById("modal-body").innerHTML = html;
  const box = document.querySelector("#modal-backdrop .modal-box");
  if (box) box.classList.toggle("modal-wide", Boolean(wide));
  document.getElementById("modal-backdrop").classList.remove("hidden");
}

function closeModal() {
  document.getElementById("modal-backdrop").classList.add("hidden");
}

function logout() {
  state.token = "";
  state.user = null;
  localStorage.removeItem("xui_billing_token");
  localStorage.removeItem("xui_billing_user");
  document.getElementById("user-dropdown")?.classList.add("hidden");
  document.getElementById("app-shell").classList.add("hidden");
  document.getElementById("login-view").classList.remove("hidden");
}

function applyRoleUI() {
  const admin = isAdmin();
  document.querySelectorAll("[data-admin-only='true']").forEach((el) => {
    el.classList.toggle("hidden", !admin);
  });

  // Hide group filter selects for resellers (already scoped to their group)
  const cg = document.getElementById("client-group-filter");
  const tg = document.getElementById("tx-group-filter");
  if (cg) cg.classList.toggle("hidden", !admin);
  if (tg) tg.classList.toggle("hidden", !admin);

  // Create Client button visibility
  const createBtn = document.getElementById("btn-create-client");
  if (createBtn) {
    createBtn.classList.toggle("hidden", !admin && !(state.user && state.user.can_create_clients));
  }

  // Topbar user info & role badge
  const uname = state.user?.username || "admin";
  document.getElementById("admin-name-pill").textContent = uname;
  document.getElementById("dd-username").textContent = uname;
  document.getElementById("user-avatar-letter").textContent = uname.charAt(0).toUpperCase();

  const roleBadge = document.getElementById("role-scope-badge");
  const ddRole = document.getElementById("dd-role-label");
  if (admin) {
    ddRole.textContent = "مدیر کل (Admin)";
    roleBadge.classList.add("hidden");
  } else {
    const grp = state.user?.allowed_group || "—";
    ddRole.textContent = `نماینده گروه ${grp}`;
    roleBadge.textContent = `گروه: ${grp}`;
    roleBadge.classList.remove("hidden");
  }
}

async function initApp() {
  if (!state.token) {
    document.getElementById("login-view").classList.remove("hidden");
    document.getElementById("app-shell").classList.add("hidden");
    return;
  }
  try {
    const me = await api("/api/auth/me");
    state.user = me;
    applyRoleUI();
    document.getElementById("login-view").classList.add("hidden");
    document.getElementById("app-shell").classList.remove("hidden");
    const tasks = [loadPlansAndGroups(), loadDashboard()];
    if (isAdmin()) tasks.push(loadSyncSettings());
    await Promise.all(tasks);
  } catch {
    logout();
  }
}

async function loadPlansAndGroups() {
  const [plans, groups] = await Promise.all([api("/api/plans"), api("/api/groups")]);
  state.plans = plans;
  state.groups = groups;

  const fillSelect = (id) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    const prev = sel.value;
    sel.innerHTML = `<option value="">همه گروه‌ها</option>` +
      groups.map((g) => `<option value="${g.name}">${g.name}</option>`).join("") +
      (isAdmin() ? `<option value="Ungrouped">Ungrouped</option>` : "");
    sel.value = prev;
  };
  fillSelect("client-group-filter");
  fillSelect("tx-group-filter");

  const planSel = document.getElementById("tx-plan-filter");
  if (planSel) {
    const prevPlan = planSel.value;
    planSel.innerHTML = `<option value="">همه پلن‌ها</option>` +
      plans.map((p) => `<option value="${p.id}">${p.name}${p.group_name ? ` [${p.group_name}]` : ""}</option>`).join("");
    planSel.value = prevPlan;
  }

  if (isAdmin()) renderPlansAndGroupsTables();
}

// --- Pagination Helper ---
function renderPaginationBar(containerId, totalItems, currentPage, pageSize, onPageChange) {
  const el = document.getElementById(containerId);
  if (!el) return;
  if (totalItems === 0) {
    el.innerHTML = `<span>موردی برای نمایش وجود ندارد.</span>`;
    return;
  }
  const totalPages = Math.max(1, Math.ceil(totalItems / pageSize));
  const safePage = Math.min(Math.max(1, currentPage), totalPages);
  const startIdx = (safePage - 1) * pageSize + 1;
  const endIdx = Math.min(totalItems, safePage * pageSize);

  let pageBtns = "";
  const minP = Math.max(1, safePage - 2);
  const maxP = Math.min(totalPages, safePage + 2);
  for (let p = minP; p <= maxP; p++) {
    pageBtns += `<button type="button" class="page-btn ${p === safePage ? 'active' : ''}" data-page="${p}">${fmtNum(p)}</button>`;
  }

  el.innerHTML = `
    <span>نمایش <strong>${fmtNum(startIdx)}</strong> تا <strong>${fmtNum(endIdx)}</strong> از <strong>${fmtNum(totalItems)}</strong> مورد</span>
    <div class="pagination-controls">
      <button type="button" class="page-btn" data-page="${safePage - 1}" ${safePage <= 1 ? 'disabled' : ''}>قبلی</button>
      ${pageBtns}
      <button type="button" class="page-btn" data-page="${safePage + 1}" ${safePage >= totalPages ? 'disabled' : ''}>بعدی</button>
    </div>
  `;
  el.querySelectorAll(".page-btn[data-page]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = Number(btn.dataset.page);
      if (target >= 1 && target <= totalPages) onPageChange(target);
    });
  });
}

// --- Dashboard ---
async function loadDashboard() {
  const data = await api("/api/dashboard/summary?forecast_days=14");
  state.currency = data.currency || "تومان";
  state.lastDashboard = data;
  const k = data.kpis;

  document.getElementById("kpi-today").textContent = fmtMoney(k.today_revenue);
  document.getElementById("kpi-month").textContent = fmtMoney(k.this_month_revenue);
  const gSign = k.month_growth_pct >= 0 ? "+" : "";
  const curMLbl = k.current_month_label ? ` (${k.current_month_label})` : "";
  const prevMLbl = k.prev_month_label ? ` (${k.prev_month_label})` : "";
  const curMonthTitleEl = document.querySelector('[data-drilldown="this_month"] .kpi-label-left');
  if (curMonthTitleEl && k.current_month_label) {
    curMonthTitleEl.innerHTML = `<i data-lucide="calendar-range" class="kpi-icon"></i>درآمد این ماه${curMLbl}`;
  }
  const prevMonthTitleEl = document.querySelector('[data-drilldown="prev_month"] .kpi-label-left');
  if (prevMonthTitleEl && k.prev_month_label) {
    prevMonthTitleEl.innerHTML = `<i data-lucide="history" class="kpi-icon"></i>درآمد ماه قبل${prevMLbl}`;
  }
  if (window.lucide) window.lucide.createIcons();
  document.getElementById("kpi-growth").textContent = `${gSign}${fmtNum(k.month_growth_pct)}٪ نسبت به ${k.prev_month_label || "ماه قبل"}`;
  document.getElementById("kpi-prev-month").textContent = fmtMoney(k.prev_month_revenue);
  document.getElementById("kpi-balance").textContent = fmtMoney(k.total_unpaid_transactions);
  document.getElementById("kpi-unpaid-sub").textContent = `مانده تسویه: ${fmtMoney(k.total_outstanding_balance)}`;
  document.getElementById("kpi-forecast").textContent = fmtMoney(k.estimated_renewal_revenue);
  document.getElementById("kpi-expiring-count").textContent = `${fmtNum(k.expiring_soon_count)} کاربر نزدیک انقضا`;
  document.getElementById("kpi-clients-pending").textContent = isAdmin()
    ? `${fmtNum(k.total_clients)} / ${fmtNum(k.pending_review_count)}`
    : `${fmtNum(k.total_clients)} کاربر`;

  const badge = document.getElementById("pending-badge");
  if (badge) {
    if (isAdmin() && k.pending_review_count > 0) {
      badge.textContent = fmtNum(k.pending_review_count);
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }
  }

  if (data.last_sync) {
    const syncTextEl = document.getElementById("last-sync-text");
    if (syncTextEl) syncTextEl.textContent = `آخرین همگام‌سازی: ${fmtDate(data.last_sync.finished_at)}`;
  }

  renderRevenueChart();
  renderGroupChart();
  window.renderDashboardExtensions?.(data);

  // Groups breakdown
  const gbBody = document.getElementById("groups-breakdown-body");
  const admin = isAdmin();
  gbBody.innerHTML = data.groups_breakdown.map((g) => {
    const groupTotal = Number(g.total_revenue || 0) + Number(g.unpaid_transactions || 0);
    return `
    <tr>
      <td><strong>${g.group_name}</strong> ${g.is_free ? '<span class="badge badge-muted">رایگان</span>' : ''}</td>
      <td class="num">${fmtNum(g.clients_count)}</td>
      <td class="text-success num">${fmtMoney(g.total_revenue)}</td>
      <td class="${g.unpaid_transactions > 0 ? 'text-warn' : 'muted'} num">${fmtMoney(g.unpaid_transactions)}</td>
      <td class="num">${fmtMoney(g.settled_amount)}</td>
      <td class="${groupTotal > 0 ? 'text-info' : 'muted'} num"><strong>${fmtMoney(groupTotal)}</strong></td>
      ${admin ? `<td>${!g.is_free ? `<button class="btn btn-secondary btn-sm" onclick="openSettlementModal('${g.group_name}', ${g.unpaid_transactions})">تسویه</button>` : '—'}</td>` : ''}
    </tr>
  `;
  }).join("") || `<tr><td colspan="${admin ? 7 : 6}" class="muted">داده‌ای ثبت نشده است.</td></tr>`;

  // Paginated Expiring Clients (5 per page)
  state.expiringPage = 1;
  renderExpiringClientsPage();
}

function fmtShortFaDate(isoDate) {
  try {
    return new Intl.DateTimeFormat("fa-IR", { month: "short", day: "numeric" }).format(new Date(`${isoDate}T00:00:00Z`));
  } catch {
    return isoDate;
  }
}

function getChartThemeTokens() {
  const isLight = state.theme === "light";
  return {
    accent: isLight ? "#0f5c4d" : "#2dd4bf",
    accentFill: isLight ? "rgba(15, 92, 77, 0.08)" : "rgba(45, 212, 191, 0.12)",
    barBg: isLight ? "#0f5c4d" : "rgba(45, 212, 191, 0.78)",
    tick: isLight ? "#6c7873" : "#8ea69f",
    grid: isLight ? "rgba(17, 24, 22, 0.06)" : "rgba(235, 245, 240, 0.06)",
    tooltipBg: "#0d211d",
  };
}

function renderRevenueChart() {
  const data = state.lastDashboard;
  if (!data) return;
  const ctx = document.getElementById("revenue-chart");
  if (!ctx) return;
  if (state.revenueChart) state.revenueChart.destroy();

  const tk = getChartThemeTokens();
  const period = state.revenuePeriod || "daily";

  let labels = [];
  let values = [];
  let counts = [];
  let chartType = "bar";

  if (period === "daily") {
    chartType = "line";
    const series = data.daily_series || [];
    labels = series.map((s) => s.label || fmtShortFaDate(s.date));
    values = series.map((s) => s.revenue);
    counts = series.map((s) => s.count || 0);
  } else if (period === "weekly") {
    chartType = "bar";
    const series = data.weekly_series || [];
    labels = series.map((s) => s.label || `هفته ${fmtShortFaDate(s.week)}`);
    values = series.map((s) => s.revenue);
    counts = series.map((s) => s.count || 0);
  } else {
    chartType = "bar";
    const series = data.monthly_series || [];
    labels = series.map((s) => s.label || s.month);
    values = series.map((s) => s.revenue);
    counts = series.map((s) => s.count || 0);
  }

  const dataset = chartType === "line"
    ? {
        label: `درآمد (${state.currency})`,
        data: values,
        borderColor: tk.accent,
        backgroundColor: tk.accentFill,
        borderWidth: 2,
        fill: true,
        tension: 0.25,
        pointRadius: 2.5,
        pointHoverRadius: 4.5,
        pointBackgroundColor: tk.accent,
      }
    : {
        label: `درآمد (${state.currency})`,
        data: values,
        backgroundColor: tk.barBg,
        borderRadius: 3,
        maxBarThickness: 32,
      };

  state.revenueChart = new Chart(ctx, {
    type: chartType,
    data: { labels, datasets: [dataset] },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: tk.tooltipBg,
          padding: 10,
          cornerRadius: 6,
          callbacks: {
            label: (c) => ` ${fmtMoney(c.parsed.y)} (${fmtNum(counts[c.dataIndex] || 0)} تراکنش)`,
          },
        },
      },
      scales: {
        x: { ticks: { color: tk.tick, font: { family: "Vazirmatn", size: 11 } }, grid: { display: false } },
        y: {
          beginAtZero: true,
          ticks: {
            color: tk.tick,
            font: { family: "Vazirmatn", size: 11 },
            callback: (v) => fmtNum(v),
          },
          grid: { color: tk.grid },
          border: { display: false },
        },
      },
    },
  });
}

function renderGroupChart() {
  const data = state.lastDashboard;
  if (!data) return;
  const ctx = document.getElementById("group-chart");
  if (!ctx) return;
  if (state.groupChart) state.groupChart.destroy();

  const tk = getChartThemeTokens();
  const rows = (data.groups_breakdown || [])
    .filter((g) => !g.is_free && Number(g.total_revenue || 0) > 0)
    .sort((a, b) => b.total_revenue - a.total_revenue)
    .slice(0, 7);

  state.groupChart = new Chart(ctx, {
    type: "bar",
    data: {
      labels: rows.map((r) => r.group_name),
      datasets: [{
        label: `درآمد پرداخت‌شده (${state.currency})`,
        data: rows.map((r) => r.total_revenue),
        backgroundColor: tk.barBg,
        borderRadius: 3,
        maxBarThickness: 22,
      }],
    },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: tk.tooltipBg,
          padding: 10,
          cornerRadius: 6,
          callbacks: {
            label: (c) => ` ${fmtMoney(c.parsed.x)}`,
          },
        },
      },
      scales: {
        x: {
          beginAtZero: true,
          ticks: { color: tk.tick, font: { family: "Vazirmatn", size: 11 }, callback: (v) => fmtNum(v) },
          grid: { color: tk.grid },
          border: { display: false },
        },
        y: {
          ticks: { color: tk.tick, font: { family: "Vazirmatn", size: 12 } },
          grid: { display: false },
          border: { display: false },
        },
      },
    },
  });
}

function renderExpiringClientsPage() {
  const all = (state.lastDashboard && state.lastDashboard.expiring_clients) || [];
  const totalPages = Math.max(1, Math.ceil(all.length / state.expiringPageSize));
  if (state.expiringPage > totalPages) state.expiringPage = totalPages;
  const start = (state.expiringPage - 1) * state.expiringPageSize;
  const slice = all.slice(start, start + state.expiringPageSize);

  const summaryEl = document.getElementById("expiring-page-summary");
  if (summaryEl) summaryEl.textContent = `${fmtNum(all.length)} کاربر`;

  const canRenew = isAdmin() || (state.user && state.user.can_renew_clients);
  const expBody = document.getElementById("expiring-clients-body");
  expBody.innerHTML = slice.map((c) => `
    <tr>
      <td dir="ltr"><strong>${c.email}</strong></td>
      <td><span class="badge badge-info">${c.group_name}</span></td>
      <td><span class="badge ${c.days_remaining <= 2 ? 'badge-danger' : 'badge-warn'}">${fmtDays(c.days_remaining)}</span></td>
      <td><span dir="ltr" class="num">${fmtGb(c.used_gb)} / ${c.total_gb ? fmtGb(c.total_gb) : '∞'}</span></td>
      <td>${c.estimated_plan}</td>
      <td>${fmtMoney(c.estimated_price)}</td>
      <td>
        <div class="btn-row">
          ${canRenew ? `<button class="btn btn-primary btn-sm" onclick="openRenewModal('${c.client_uuid}', ${c.inbound_id}, '${c.email}', '${c.group_name}', ${c.inbound_count || 1}, ${c.total_gb || 0})">تمدید</button>` : ''}
          <button class="btn btn-secondary btn-sm" onclick="openQrModal('${c.email}')">QR</button>
        </div>
      </td>
    </tr>
  `).join("") || `<tr><td colspan="7" class="muted">کاربری در ۱۴ روز آینده منقضی نمی‌شود.</td></tr>`;

  renderPaginationBar("expiring-pagination", all.length, state.expiringPage, state.expiringPageSize, (p) => {
    state.expiringPage = p;
    renderExpiringClientsPage();
  });
}

async function openDrilldownModal(bucket) {
  if (bucket === "forecast") {
    const rows = (state.lastDashboard && state.lastDashboard.expiring_clients) || [];
    const canRenew = isAdmin() || (state.user && state.user.can_renew_clients);
    const html = `
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>کاربر</th>
              <th>گروه</th>
              <th>مانده (روز)</th>
              <th>پلن تخمینی</th>
              <th>مبلغ تخمینی</th>
              <th>عملیات</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map((c) => `
              <tr>
                <td dir="ltr"><strong>${c.email}</strong></td>
                <td><span class="badge badge-info">${c.group_name}</span></td>
                <td><span class="badge ${c.days_remaining <= 2 ? 'badge-danger' : 'badge-warn'}">${c.days_remaining} روز</span></td>
                <td>${c.estimated_plan}</td>
                <td>${fmtMoney(c.estimated_price)}</td>
                <td>${canRenew ? `<button class="btn btn-primary btn-sm" onclick="openRenewModal('${c.client_uuid}', ${c.inbound_id}, '${c.email}', '${c.group_name}', ${c.inbound_count || 1})">تمدید</button>` : '—'}</td>
              </tr>
            `).join("") || `<tr><td colspan="6" class="muted">کاربری نزدیک انقضا نیست.</td></tr>`}
          </tbody>
        </table>
      </div>
    `;
    showModal("کاربران نزدیک به انقضا (۱۴ روز آینده)", html, true);
    return;
  }

  const TITLES = {
    today: "جزئیات درآمد امروز (کاربران تمدیدشده / جدید)",
    this_month: "جزئیات درآمد این ماه (کاربران تمدیدشده / جدید)",
    prev_month: "جزئیات درآمد ماه قبل",
    unpaid: "جزئیات تراکنش‌های پرداخت‌نشده (بدهکار)",
    pending: "تغییرات در انتظار تأیید",
  };

  try {
    const res = await api(`/api/dashboard/drilldown?bucket=${bucket}`);
    const canChange = isAdmin() || (state.user && state.user.can_change_plan);
    const canDel = isAdmin() || (state.user && state.user.can_delete_transactions);
    const html = `
      <div class="summary-bar">
        <span>تعداد: <strong>${fmtNum(res.count)}</strong></span>
        <span>جمع مبلغ: <strong class="text-success">${fmtMoney(res.total_amount, res.currency)}</strong></span>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>تاریخ</th>
              <th>کاربر (Email)</th>
              <th>گروه</th>
              <th>نوع رویداد</th>
              <th>پلن</th>
              <th>مبلغ</th>
              <th>وضعیت</th>
              <th>عملیات</th>
            </tr>
          </thead>
          <tbody>
            ${res.items.map((tx) => {
              const nextPay = tx.payment_status === "paid" ? "unpaid" : "paid";
              return `
              <tr>
                <td>${fmtDate(tx.created_at)}</td>
                <td dir="ltr"><strong>${tx.email}</strong></td>
                <td><span class="badge badge-info">${tx.group_name}</span></td>
                <td><span class="badge ${tx.event_type === 'new_client' ? 'badge-info' : 'badge-success'}">${EVENT_LABELS[tx.event_type] || tx.event_type}</span></td>
                <td>${tx.plan_name}</td>
                <td class="num"><strong>${fmtMoney(tx.amount, tx.currency)}</strong></td>
                <td>${tx.payment_status === 'paid' ? '<span class="badge badge-success">پرداخت‌شده</span>' : '<span class="badge badge-warn">بدهکار</span>'}</td>
                <td>
                  <div class="btn-row">
                    ${tx.payment_status !== 'free' ? `<button class="btn ${nextPay === 'paid' ? 'btn-success' : 'btn-secondary'} btn-sm" onclick="togglePay(${tx.id}, '${nextPay}', '${bucket}')">${nextPay === 'paid' ? 'تأیید پرداخت' : 'تغییر به بدهکار'}</button>` : ''}
                    ${canChange ? `<button class="btn btn-secondary btn-sm" onclick="openChangePlanModal(${tx.id}, '${tx.email}', ${tx.plan_id || 'null'}, ${tx.delta_days || 30}, ${tx.target_total_gb || 0}, ${tx.amount || 0}, '${tx.payment_status}', '${bucket}')">تغییر پلن</button>` : ''}
                    ${canDel ? `<button class="btn btn-danger btn-sm" onclick="deleteTransaction(${tx.id}, '${tx.email}', '${bucket}')">حذف</button>` : ''}
                  </div>
                </td>
              </tr>
            `;
            }).join("") || `<tr><td colspan="8" class="muted">تراکنشی در این بازه ثبت نشده است.</td></tr>`}
          </tbody>
        </table>
      </div>
    `;
    showModal(TITLES[bucket] || "جزئیات", html, true);
  } catch (err) {
    toast(err.message, "error");
  }
}

// (Charts handled by renderRevenueChart & renderGroupChart above)

// --- Clients & Pagination ---
async function loadClients(resetPage = true) {
  const search = document.getElementById("client-search").value;
  const group = document.getElementById("client-group-filter").value;
  const st = document.getElementById("client-status-filter").value;
  const qs = new URLSearchParams({ search, group_name: group, status_filter: st });
  const clients = await api(`/api/clients?${qs}`);
  state.clients = clients;
  if (resetPage) state.clientPage = 1;
  renderClientsPage();
}

function renderClientsPage() {
  const all = state.clients || [];
  const totalPages = Math.max(1, Math.ceil(all.length / state.clientPageSize));
  if (state.clientPage > totalPages) state.clientPage = totalPages;
  const start = (state.clientPage - 1) * state.clientPageSize;
  const slice = all.slice(start, start + state.clientPageSize);

  const canRenew = isAdmin() || (state.user && state.user.can_renew_clients);
  const body = document.getElementById("clients-table-body");
  body.innerHTML = slice.map((c) => {
    const pct = c.total_gb > 0 ? Math.min(100, Math.round((c.used_gb / c.total_gb) * 100)) : 0;
    const barClass = pct >= 90 ? "danger" : pct >= 70 ? "warn" : "";
    let statusBadge = '<span class="badge badge-success">فعال</span>';
    if (!c.enable) statusBadge = '<span class="badge badge-muted">غیرفعال</span>';
    else if (c.is_expired) statusBadge = '<span class="badge badge-danger">منقضی</span>';
    else if (c.is_depleted) statusBadge = '<span class="badge badge-danger">اتمام حجم</span>';
    else if (c.days_remaining !== null && c.days_remaining <= 5) statusBadge = '<span class="badge badge-warn">نزدیک انقضا</span>';

    const inboundsList = c.inbounds && c.inbounds.length ? c.inbounds : [c.inbound_remark];
    const visibleTags = inboundsList.slice(0, 3).map((name) => `<span class="badge badge-muted">${name}</span>`).join(" ");
    const extraTag = inboundsList.length > 3 ? ` <span class="badge badge-info" title="${inboundsList.join(', ')}">+${fmtNum(inboundsList.length - 3)}</span>` : "";

    return `
      <tr>
        <td dir="ltr"><strong>${c.email}</strong></td>
        <td><span class="badge badge-info">${c.group_name}</span></td>
        <td dir="ltr" title="${inboundsList.join(', ')}">${visibleTags}${extraTag}</td>
        <td class="num">${c.days_remaining === null ? 'نامحدود' : fmtDays(c.days_remaining)}</td>
        <td>
          <div dir="ltr" class="num" style="display:inline-block">${fmtGb(c.used_gb)} / ${c.total_gb ? fmtGb(c.total_gb) : '∞'}</div>
          ${c.total_gb > 0 ? `<div class="progress"><div class="progress-bar ${barClass}" style="width:${pct}%"></div></div>` : ''}
        </td>
        <td>${statusBadge}</td>
        <td>
          <div class="btn-row">
            ${canRenew ? `<button class="btn btn-primary btn-sm" onclick="openRenewModal('${c.client_uuid}', ${c.inbound_id}, '${c.email}', '${c.group_name}', ${c.inbound_count || 1}, ${c.total_gb || 0})">تمدید</button>` : ''}
            <button class="btn btn-secondary btn-sm" onclick="openQrModal('${c.email}')">QR / لینک</button>
          </div>
        </td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="7" class="muted">کاربری یافت نشد.</td></tr>`;

  renderPaginationBar("clients-pagination", all.length, state.clientPage, state.clientPageSize, (p) => {
    state.clientPage = p;
    renderClientsPage();
  });
}

// --- QR / Subscription Share Modal ---
function renderQrModalContent(share) {
  const linkVal = share.sub_url || share.sub_id || "";
  const html = `
    <div class="qr-container">
      <div class="info-row" style="width:100%"><span>کاربر:</span><strong dir="ltr">${share.email}</strong></div>
      <div class="info-row" style="width:100%"><span>گروه:</span><span class="badge badge-info">${share.group_name}</span></div>
      ${share.has_sub_url ? `
        <div id="qr-canvas-box" class="qr-box"></div>
        <div class="form-group" style="width:100%;text-align:right">
          <label>لینک اشتراک (Subscription URL)</label>
          <div class="input-with-btn">
            <input id="qr-sub-input" type="text" dir="ltr" readonly value="${share.sub_url}" />
            <button type="button" class="btn btn-primary" onclick="copyText('${share.sub_url}')">کپی لینک</button>
          </div>
        </div>
      ` : `
        <div class="alert-error" style="width:100%;text-align:right">
          آدرس پایه لینک اشتراک (Subscription Base URL) در 3x-ui یا تنظیمات پنل یافت نشد.
          ${isAdmin() ? 'لطفاً در بخش «همگام‌سازی و تنظیمات» فیلد «آدرس پایه لینک اشتراک» را وارد کنید.' : 'لطفاً به مدیر کل اطلاع دهید آدرس پایه لینک اشتراک را در تنظیمات وارد کند.'}
        </div>
        ${share.sub_id ? `
          <div class="form-group" style="width:100%;text-align:right">
            <label>Subscription ID کاربر</label>
            <div class="input-with-btn">
              <input type="text" dir="ltr" readonly value="${share.sub_id}" />
              <button type="button" class="btn btn-secondary" onclick="copyText('${share.sub_id}')">کپی ID</button>
            </div>
          </div>
        ` : ''}
      `}
      ${share.portal_url ? `
        <div class="form-group" style="width:100%;text-align:right;margin-top:10px;padding-top:10px;border-top:1px solid var(--border)">
          <label>لینک پورتال هوشمند مشتری (حجم، آموزش اتصال و ریست لینک)</label>
          <div class="input-with-btn">
            <input type="text" dir="ltr" readonly value="${share.portal_url}" />
            <button type="button" class="btn btn-primary btn-sm" onclick="copyText('${share.portal_url}')">کپی پورتال</button>
            <a class="btn btn-secondary btn-sm" href="${share.portal_url}" target="_blank" rel="noopener">باز کردن ↗</a>
          </div>
        </div>
      ` : ''}
    </div>
  `;
  showModal(`خروجی QR و لینک اشتراک — ${share.email}`, html, false);
  if (share.has_sub_url && window.QRCode) {
    const box = document.getElementById("qr-canvas-box");
    if (box) {
      box.innerHTML = "";
      new QRCode(box, {
        text: linkVal,
        width: 210,
        height: 210,
        colorDark: "#000000",
        colorLight: "#ffffff",
      });
    }
  }
}

window.openQrModal = async function (email) {
  try {
    const share = await api(`/api/clients/${encodeURIComponent(email)}/share`);
    renderQrModalContent(share);
  } catch (err) {
    toast(err.message, "error");
  }
};

// --- Add Client Modal (Streamlined: Email, Group, Plan, Payment, Allowed Inbounds, Start After First Use) ---
async function openCreateClientModal() {
  try {
    state.inbounds = await api("/api/clients/inbounds");
  } catch (err) {
    toast(`خطا در دریافت لیست اینباندها: ${err.message}`, "error");
    return;
  }

  const admin = isAdmin();
  const lockedGroup = !admin ? (state.user?.allowed_group || "") : "";
  const defaultEmail = lockedGroup ? `${lockedGroup}_${randomStr(6)}` : randomStr(9);

  const activePlans = state.plans.filter((p) => p.is_active);
  const planOptions = activePlans
    .map((p) => {
      const grpTag = p.group_name ? ` [${p.group_name}]` : "";
      const gbTxt = p.traffic_gb ? `${p.traffic_gb}GB` : "نامحدود";
      return `<option value="${p.id}">${p.name}${grpTag} (${p.duration_days} روز / ${gbTxt}) — ${fmtMoney(p.price, p.currency)}</option>`;
    }).join("");

  const groupFieldHtml = admin
    ? `<select id="cc-group">
         <option value="">— بدون گروه —</option>
         ${state.groups.map((g) => `<option value="${g.name}">${g.name}</option>`).join("")}
       </select>`
    : `<input id="cc-group" type="text" value="${lockedGroup}" readonly />`;

  const inboundsHtml = state.inbounds.map((inb) => `
    <label class="checkbox-row">
      <input type="checkbox" class="cc-inbound-cb" value="${inb.id}" checked />
      <span dir="ltr">${inb.remark} <small class="muted">(${inb.port})</small></span>
    </label>
  `).join("");

  showModal("ساخت کاربر جدید", `
    <form id="create-client-form">
      <div class="form-row">
        <div class="form-group">
          <label>* نام کاربری / ایمیل</label>
          <div class="input-with-btn">
            <input id="cc-email" type="text" dir="ltr" value="${defaultEmail}" required />
            <button type="button" id="btn-gen-email" class="btn btn-secondary btn-sm" title="تولید نام تصادفی">↻</button>
          </div>
        </div>
        <div class="form-group">
          <label>گروه / نماینده</label>
          ${groupFieldHtml}
        </div>
      </div>

      <div class="form-group">
        <label>* انتخاب پلن</label>
        <select id="cc-plan" required>
          ${planOptions || '<option value="">هیچ پلن فعالی تعریف نشده است</option>'}
        </select>
      </div>

      <div class="form-group">
        <label>وضعیت پرداخت</label>
        <select id="cc-payment">
          <option value="unpaid" selected>پرداخت‌نشده (بدهکار)</option>
          <option value="paid">پرداخت‌شده</option>
          <option value="free">رایگان / تست</option>
        </select>
      </div>

      <div class="form-row">
        <div class="form-group">
          <label>کد تخفیف (اختیاری)</label>
          <input id="cc-discount" type="text" dir="ltr" placeholder="مثلاً NOWRUZ20" />
        </div>
        <div class="form-group">
          <label>نام کاربری معرف / Referral (اختیاری)</label>
          <input id="cc-referrer" type="text" dir="ltr" placeholder="ایمیل کاربر معرف" />
        </div>
      </div>

      <div class="form-group">
        <label class="checkbox-row">
          <input id="cc-first-use" type="checkbox" checked />
          <span>شروع شمارش زمان پس از اولین اتصال (Start After First Use)</span>
        </label>
        <label class="checkbox-row" style="margin-top:6px">
          <input id="cc-auto-disable" type="checkbox" />
          <span>غیرفعال‌سازی خودکار پس از ۷ روز در صورت عدم پرداخت</span>
        </label>
      </div>

      <div class="form-group">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <label>* اینباندهای متصل</label>
          <div class="btn-row">
            <button type="button" id="btn-inb-all" class="btn btn-secondary btn-sm">انتخاب همه</button>
            <button type="button" id="btn-inb-none" class="btn btn-ghost btn-sm">پاک کردن</button>
          </div>
        </div>
        <div class="inbounds-grid">${inboundsHtml || '<span class="muted">اینباندی در دسترس نیست.</span>'}</div>
      </div>

      <button type="submit" class="btn btn-primary btn-full mt-12">ساخت کاربر و دریافت QR</button>
    </form>
  `, false);

  const ccPayEl = document.getElementById("cc-payment");
  const ccAutoDisEl = document.getElementById("cc-auto-disable");
  ccAutoDisEl.addEventListener("change", () => {
    if (ccAutoDisEl.checked) ccPayEl.value = "unpaid";
  });
  ccPayEl.addEventListener("change", () => {
    if (ccPayEl.value !== "unpaid") ccAutoDisEl.checked = false;
  });

  document.getElementById("btn-gen-email").addEventListener("click", () => {
    const grp = document.getElementById("cc-group").value;
    document.getElementById("cc-email").value = grp ? `${grp}_${randomStr(6)}` : randomStr(9);
  });
  document.getElementById("btn-inb-all").addEventListener("click", () => {
    document.querySelectorAll(".cc-inbound-cb").forEach((cb) => (cb.checked = true));
  });
  document.getElementById("btn-inb-none").addEventListener("click", () => {
    document.querySelectorAll(".cc-inbound-cb").forEach((cb) => (cb.checked = false));
  });

  document.getElementById("create-client-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const inboundIds = Array.from(document.querySelectorAll(".cc-inbound-cb:checked")).map((cb) => Number(cb.value));
    if (inboundIds.length === 0) {
      toast("حداقل یک اینباند انتخاب کنید.", "error");
      return;
    }
    const planVal = document.getElementById("cc-plan").value;
    if (!planVal) {
      toast("لطفاً یک پلن انتخاب کنید.", "error");
      return;
    }
    try {
      const res = await api("/api/clients", {
        method: "POST",
        body: {
          email: document.getElementById("cc-email").value.trim(),
          inbound_ids: inboundIds,
          plan_id: Number(planVal),
          start_after_first_use: document.getElementById("cc-first-use").checked,
          group_name: document.getElementById("cc-group").value,
          enable: true,
          payment_status: ccPayEl.value,
          auto_disable_if_unpaid: ccAutoDisEl.checked,
          auto_disable_days: 7,
          discount_code: (document.getElementById("cc-discount")?.value || "").trim(),
          referrer_email: (document.getElementById("cc-referrer")?.value || "").trim(),
        },
      });
      toast(`کاربر ${res.share.email} ساخته شد و فاکتور ثبت گردید.`);
      renderQrModalContent(res.share);
      await Promise.all([loadClients(false), loadDashboard()]);
    } catch (err) {
      toast(err.message, "error");
    }
  });
}

// --- Helper: find user's current matching plan by group & total_gb ---
function findBestPlanForClient(groupName, currentTotalGb) {
  const active = state.plans.filter((p) => p.is_active);
  if (!active.length) return null;
  const gb = Number(currentTotalGb || 0);
  const groupPlans = active.filter((p) => p.group_name && p.group_name.toLowerCase() === (groupName || "").toLowerCase());
  const globalPlans = active.filter((p) => !p.group_name);

  for (const pool of [groupPlans, globalPlans]) {
    // 1. Exact traffic_gb match
    const exact = pool.find((p) => Number(p.traffic_gb) === gb);
    if (exact) return exact;
    // 2. Within tolerance_gb match
    const near = pool.find((p) => {
      if (gb === 0) return Number(p.traffic_gb) === 0;
      return Number(p.traffic_gb) > 0 && Math.abs(Number(p.traffic_gb) - gb) <= Number(p.tolerance_gb || 1);
    });
    if (near) return near;
  }
  return groupPlans[0] || globalPlans[0] || active[0];
}

// --- Renew Modal ---
window.openRenewModal = function (clientUuid, inboundId, email, groupName, inboundCount = 1, currentTotalGb = 0) {
  const activePlans = state.plans.filter((p) => p.is_active);
  const defaultPlan = findBestPlanForClient(groupName, currentTotalGb);
  const planOptions = activePlans
    .map((p) => {
      const grpTag = p.group_name ? ` [${p.group_name}]` : "";
      const gbTxt = p.traffic_gb ? `${p.traffic_gb}GB` : "نامحدود";
      const sel = defaultPlan && p.id === defaultPlan.id ? "selected" : "";
      return `<option value="${p.id}" ${sel} data-days="${p.duration_days}" data-gb="${p.traffic_gb}" data-price="${p.price}" data-reset="${p.reset_traffic_on_renew}">${p.name}${grpTag} (${gbTxt}) — ${fmtMoney(p.price, p.currency)}</option>`;
    }).join("");

  showModal(`تمدید: ${email}`, `
    <form id="renew-form">
      <div class="info-row"><span>گروه:</span><strong>${groupName}</strong></div>
      <div class="info-row"><span>حجم فعلی کاربر:</span><strong dir="ltr">${currentTotalGb ? `${currentTotalGb}GB` : 'نامحدود'}</strong></div>
      ${inboundCount > 1 ? `<div class="info-row"><span>اینباندهای همگام:</span><strong>${fmtNum(inboundCount)} اینباند (تمدید همزمان با ۱ فاکتور)</strong></div>` : ''}
      <div class="form-group mt-12">
        <label>انتخاب پلن ثابت</label>
        <select id="rn-plan">
          <option value="">— پلن دلخواه —</option>
          ${planOptions}
        </select>
      </div>
      <div class="form-row">
        <div class="form-group"><label>مدت (روز)</label><input id="rn-days" type="number" min="0" value="30" required /></div>
        <div class="form-group"><label>حجم (GB — صفر=نامحدود)</label><input id="rn-gb" type="number" min="0" step="0.5" value="50" required /></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label>مبلغ (${state.currency})</label><input id="rn-price" type="number" min="0" value="180000" required /></div>
        <div class="form-group"><label>وضعیت پرداخت</label>
          <select id="rn-payment">
            <option value="unpaid" selected>پرداخت‌نشده (بدهکار)</option>
            <option value="paid">پرداخت‌شده</option>
            <option value="free">رایگان / هدیه</option>
          </select>
        </div>
      </div>
      <div class="form-group">
        <label class="checkbox-row"><input id="rn-reset" type="checkbox" checked /><span>ریست مصرف فعلی کاربر در 3x-ui</span></label>
        <label class="checkbox-row"><input id="rn-extend" type="checkbox" checked /><span>اضافه شدن روزها به تاریخ انقضای فعلی</span></label>
        <label class="checkbox-row"><input id="rn-auto-disable" type="checkbox" /><span>غیرفعال‌سازی خودکار پس از ۷ روز در صورت عدم پرداخت</span></label>
      </div>
      <div class="form-group"><label>توضیحات</label><input id="rn-note" type="text" placeholder="مثلاً واریز به کارت..." /></div>
      <button type="submit" class="btn btn-primary btn-full">اعمال تمدید و ثبت فاکتور</button>
    </form>
  `);

  const rnPayEl = document.getElementById("rn-payment");
  const rnAutoDisEl = document.getElementById("rn-auto-disable");
  rnAutoDisEl.addEventListener("change", () => {
    if (rnAutoDisEl.checked) rnPayEl.value = "unpaid";
  });
  rnPayEl.addEventListener("change", () => {
    if (rnPayEl.value !== "unpaid") rnAutoDisEl.checked = false;
  });

  const planSel = document.getElementById("rn-plan");
  const syncFromPlan = () => {
    const opt = planSel.selectedOptions[0];
    if (opt && opt.value) {
      document.getElementById("rn-days").value = opt.dataset.days;
      document.getElementById("rn-gb").value = opt.dataset.gb;
      document.getElementById("rn-price").value = opt.dataset.price;
      document.getElementById("rn-reset").checked = opt.dataset.reset === "true";
    }
  };
  planSel.addEventListener("change", syncFromPlan);
  syncFromPlan();

  document.getElementById("renew-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const planVal = document.getElementById("rn-plan").value;
      await api(`/api/clients/${encodeURIComponent(clientUuid)}/renew?inbound_id=${inboundId}`, {
        method: "POST",
        body: {
          plan_id: planVal ? Number(planVal) : null,
          custom_days: Number(document.getElementById("rn-days").value),
          custom_traffic_gb: Number(document.getElementById("rn-gb").value),
          custom_price: Number(document.getElementById("rn-price").value),
          reset_traffic: document.getElementById("rn-reset").checked,
          extend_from_existing: document.getElementById("rn-extend").checked,
          payment_status: rnPayEl.value,
          auto_disable_if_unpaid: rnAutoDisEl.checked,
          auto_disable_days: 7,
          note: document.getElementById("rn-note").value,
        },
      });
      closeModal();
      toast(`کاربر ${email} با موفقیت تمدید و تراکنش ثبت شد.`);
      await Promise.all([loadDashboard(), loadClients(false)]);
    } catch (err) {
      toast(err.message, "error");
    }
  });
};

// --- Pending Review ---
async function loadPending() {
  if (!isAdmin()) return;
  const rows = await api("/api/transactions?review_status=pending_review");
  document.getElementById("pending-table-body").innerHTML = rows.map((tx) => `
    <tr>
      <td>${fmtDate(tx.created_at)}</td>
      <td dir="ltr"><strong>${tx.email}</strong></td>
      <td><span class="badge badge-info">${tx.group_name}</span></td>
      <td>${EVENT_LABELS[tx.event_type] || tx.event_type}</td>
      <td class="num">+${fmtDays(tx.delta_days)}</td>
      <td class="num">${tx.target_total_gb ? fmtGb(tx.target_total_gb) : '∞'}</td>
      <td class="muted">${tx.note}</td>
      <td>
        <div class="btn-row">
          <button class="btn btn-success btn-sm" onclick="openApproveModal(${tx.id}, '${tx.email}')">تأیید</button>
          <button class="btn btn-secondary btn-sm" onclick="openChangePlanModal(${tx.id}, '${tx.email}', ${tx.plan_id || 'null'}, ${tx.delta_days || 30}, ${tx.target_total_gb || 0}, ${tx.amount || 0}, '${tx.payment_status}')">تغییر پلن</button>
          <button class="btn btn-secondary btn-sm" onclick="rejectTx(${tx.id})">رایگان</button>
          <button class="btn btn-danger btn-sm" onclick="deleteTransaction(${tx.id}, '${tx.email}')">حذف</button>
        </div>
      </td>
    </tr>
  `).join("") || `<tr><td colspan="8" class="muted">موردی در صف انتظار وجود ندارد.</td></tr>`;
}

window.openApproveModal = function (txId, email) {
  const planOptions = state.plans
    .filter((p) => p.is_active)
    .map((p) => `<option value="${p.id}" data-price="${p.price}">${p.name} — ${fmtMoney(p.price, p.currency)}</option>`)
    .join("");
  showModal(`تأیید تراکنش: ${email}`, `
    <form id="approve-form">
      <div class="form-group"><label>انتخاب پلن (اختیاری)</label><select id="ap-plan"><option value="">— مبلغ دلخواه —</option>${planOptions}</select></div>
      <div class="form-group"><label>مبلغ (${state.currency})</label><input id="ap-amount" type="number" min="0" value="0" required /></div>
      <div class="form-group"><label>وضعیت پرداخت</label>
        <select id="ap-payment"><option value="paid">پرداخت‌شده</option><option value="unpaid">پرداخت‌نشده</option><option value="free">رایگان</option></select>
      </div>
      <div class="form-group"><label>توضیحات</label><input id="ap-note" type="text" placeholder="تأیید دستی" /></div>
      <button type="submit" class="btn btn-primary btn-full">ثبت و تأیید نهایی</button>
    </form>
  `);
  const sel = document.getElementById("ap-plan");
  sel.addEventListener("change", () => {
    const opt = sel.selectedOptions[0];
    if (opt && opt.dataset.price) document.getElementById("ap-amount").value = opt.dataset.price;
  });
  document.getElementById("approve-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const pVal = sel.value;
      await api(`/api/transactions/${txId}/approve`, {
        method: "POST",
        body: {
          plan_id: pVal ? Number(pVal) : null,
          amount: Number(document.getElementById("ap-amount").value),
          payment_status: document.getElementById("ap-payment").value,
          note: document.getElementById("ap-note").value || "تأیید دستی",
        },
      });
      closeModal();
      toast("تراکنش تأیید شد.");
      await Promise.all([loadPending(), loadDashboard()]);
    } catch (err) { toast(err.message, "error"); }
  });
};

window.rejectTx = async function (txId) {
  try {
    await api(`/api/transactions/${txId}/reject`, { method: "POST", body: { note: "رد شده (هدیه / تست)" } });
    toast("مورد به عنوان رایگان رد شد.");
    await Promise.all([loadPending(), loadDashboard()]);
  } catch (err) { toast(err.message, "error"); }
};

// --- Transactions & Settlements ---
function getTxFilterParams() {
  const params = new URLSearchParams();
  const search = (document.getElementById("tx-search")?.value || "").trim();
  const group = document.getElementById("tx-group-filter")?.value || "";
  const planId = document.getElementById("tx-plan-filter")?.value || "";
  const pay = document.getElementById("tx-payment-filter")?.value || "";
  const dateFrom = document.getElementById("tx-date-from")?.value || "";
  const dateTo = document.getElementById("tx-date-to")?.value || "";
  if (search) params.set("search", search);
  if (group) params.set("group_name", group);
  if (planId) params.set("plan_id", planId);
  if (pay) params.set("payment_status", pay);
  if (dateFrom) params.set("date_from", dateFrom);
  if (dateTo) params.set("date_to", dateTo);
  return params;
}

async function loadTransactions() {
  const qs = getTxFilterParams();
  const stQs = new URLSearchParams();
  const debtQs = new URLSearchParams();
  if (qs.get("group_name")) {
    stQs.set("group_name", qs.get("group_name"));
    debtQs.set("group_name", qs.get("group_name"));
  }
  if (qs.get("search")) stQs.set("search", qs.get("search"));
  if (qs.get("date_from")) {
    stQs.set("date_from", qs.get("date_from"));
    debtQs.set("date_from", qs.get("date_from"));
  }
  if (qs.get("date_to")) {
    stQs.set("date_to", qs.get("date_to"));
    debtQs.set("date_to", qs.get("date_to"));
  }

  const [txs, settlements, groupsDebt] = await Promise.all([
    api(`/api/transactions?${qs}`),
    api(`/api/transactions/settlements?${stQs}`),
    api(`/api/transactions/groups-debt?${debtQs}`),
  ]);

  let paidSum = 0;
  let unpaidSum = 0;
  txs.forEach((tx) => {
    if (tx.review_status === "confirmed") {
      if (tx.payment_status === "paid") paidSum += Number(tx.amount || 0);
      else if (tx.payment_status === "unpaid") unpaidSum += Number(tx.amount || 0);
    }
  });
  document.getElementById("tx-sum-count").textContent = fmtNum(txs.length);
  document.getElementById("tx-sum-paid").textContent = fmtMoney(paidSum);
  document.getElementById("tx-sum-unpaid").textContent = fmtMoney(unpaidSum);

  const canChange = isAdmin() || (state.user && state.user.can_change_plan);
  const canDel = isAdmin() || (state.user && state.user.can_delete_transactions);

  document.getElementById("tx-table-body").innerHTML = txs.map((tx) => {
    const payBadge = tx.payment_status === "paid"
      ? '<span class="badge badge-success">پرداخت‌شده</span>'
      : tx.payment_status === "unpaid"
        ? '<span class="badge badge-warn">پرداخت‌نشده</span>'
        : '<span class="badge badge-muted">رایگان</span>';
    const autoDisHint = tx.auto_disabled_at
      ? '<div class="text-danger" style="font-size:11px;margin-top:3px">غیرفعال‌شده (بدهی)</div>'
      : (tx.auto_disable_if_unpaid && tx.auto_disable_at && tx.payment_status === "unpaid"
        ? `<div class="muted" style="font-size:11px;margin-top:3px">قطع خودکار: ${fmtDate(tx.auto_disable_at)}</div>`
        : '');
    const revBadge = tx.review_status === "confirmed"
      ? '<span class="badge badge-success">قطعی</span>'
      : tx.review_status === "pending_review"
        ? '<span class="badge badge-warn">نیاز به تأیید</span>'
        : '<span class="badge badge-danger">ردشده</span>';
    const nextPay = tx.payment_status === "paid" ? "unpaid" : "paid";
    return `
      <tr>
        <td class="num">${fmtNum(tx.id)}</td>
        <td>${fmtDate(tx.created_at)}</td>
        <td dir="ltr">${tx.email}</td>
        <td><span class="badge badge-info">${tx.group_name}</span></td>
        <td>${tx.plan_name}</td>
        <td class="muted">${SOURCE_LABELS[tx.source] || tx.source}</td>
        <td class="num"><strong>${fmtMoney(tx.amount, tx.currency)}</strong></td>
        <td>${payBadge}${autoDisHint}</td>
        <td>${revBadge}</td>
        <td>
          <div class="btn-row">
            ${tx.payment_status !== "free" ? `<button class="btn btn-secondary btn-sm" onclick="togglePay(${tx.id}, '${nextPay}')">${nextPay === 'paid' ? 'تأیید پرداخت' : 'تغییر به بدهکار'}</button>` : ''}
            ${canChange ? `<button class="btn btn-secondary btn-sm" onclick="openChangePlanModal(${tx.id}, '${tx.email}', ${tx.plan_id || 'null'}, ${tx.delta_days || 30}, ${tx.target_total_gb || 0}, ${tx.amount || 0}, '${tx.payment_status}')">تغییر پلن</button>` : ''}
            ${canDel ? `<button class="btn btn-danger btn-sm" onclick="deleteTransaction(${tx.id}, '${tx.email}')">حذف</button>` : ''}
          </div>
        </td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="10" class="muted">تراکنشی با این فیلترها یافت نشد.</td></tr>`;

  const admin = isAdmin();
  const debtEl = document.getElementById("groups-debt-table-body");
  if (debtEl) {
    debtEl.innerHTML = groupsDebt.map((g) => `
      <tr>
        <td><span class="badge badge-info">${g.group_name}</span></td>
        <td><strong>${fmtNum(g.unpaid_count)}</strong> <span class="muted">فاکتور</span></td>
        <td class="${g.unpaid_amount > 0 ? 'text-warn' : 'muted'}"><strong>${fmtMoney(g.unpaid_amount, g.currency)}</strong></td>
        <td class="text-success">${fmtMoney(g.settled_amount, g.currency)}</td>
        <td class="${g.net_debt > 0 ? 'text-danger' : 'text-success'}"><strong>${fmtMoney(g.net_debt, g.currency)}</strong></td>
        ${admin ? `<td><button class="btn btn-secondary btn-sm" onclick="openSettlementModal('${g.group_name}')">+ تسویه</button></td>` : ''}
      </tr>
    `).join("") || `<tr><td colspan="${admin ? 6 : 5}" class="muted">بدهی یا فاکتوری برای گروه‌ها ثبت نشده است.</td></tr>`;
  }

  document.getElementById("settlements-table-body").innerHTML = settlements.map((s) => `
    <tr>
      <td>${s.id}</td>
      <td>${fmtDate(s.settled_at)}</td>
      <td><strong>${s.group_name}</strong></td>
      <td class="text-success"><strong>${fmtMoney(s.amount, s.currency)}</strong></td>
      <td class="muted">${s.note || '—'}</td>
      ${admin ? `<td><button class="btn btn-danger btn-sm" onclick="deleteSettlement(${s.id})">حذف</button></td>` : ''}
    </tr>
  `).join("") || `<tr><td colspan="${admin ? 6 : 5}" class="muted">هنوز تسویه‌حسابی ثبت نشده است.</td></tr>`;
}

window.togglePay = async function (txId, status, reopenDrilldownBucket = "") {
  try {
    await api(`/api/transactions/${txId}/payment-status`, { method: "PATCH", body: { payment_status: status } });
    toast(status === "paid" ? "پرداخت تأیید شد و به درآمد اضافه گردید." : "به بدهکار تغییر یافت و از درآمد کسر شد.");
    await Promise.all([loadTransactions(), loadDashboard()]);
    if (reopenDrilldownBucket) {
      await openDrilldownModal(reopenDrilldownBucket);
    }
  } catch (err) { toast(err.message, "error"); }
};

window.openChangePlanModal = function (txId, email, currentPlanId = null, currentDays = 30, currentGb = 50, currentAmount = 0, currentPayment = "unpaid", reopenDrilldownBucket = "") {
  const planOptions = state.plans
    .filter((p) => p.is_active)
    .map((p) => {
      const grpTag = p.group_name ? ` [${p.group_name}]` : "";
      const sel = currentPlanId && Number(currentPlanId) === p.id ? "selected" : "";
      return `<option value="${p.id}" ${sel} data-days="${p.duration_days}" data-gb="${p.traffic_gb}" data-price="${p.price}">${p.name}${grpTag} — ${fmtMoney(p.price, p.currency)}</option>`;
    }).join("");

  showModal(`تغییر پلن فاکتور #${txId} (${email})`, `
    <form id="change-plan-form">
      <div class="form-group"><label>انتخاب پلن جدید</label><select id="cp-plan"><option value="">— پلن دلخواه —</option>${planOptions}</select></div>
      <div class="form-row">
        <div class="form-group"><label>مدت جدید (روز)</label><input id="cp-days" type="number" min="0" value="${Math.round(currentDays || 30)}" required /></div>
        <div class="form-group"><label>حجم جدید (GB — صفر=نامحدود)</label><input id="cp-gb" type="number" min="0" step="0.5" value="${currentGb || 0}" required /></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label>مبلغ جدید (${state.currency})</label><input id="cp-price" type="number" min="0" value="${Math.round(currentAmount || 0)}" required /></div>
        <div class="form-group"><label>وضعیت پرداخت</label>
          <select id="cp-payment">
            <option value="paid" ${currentPayment === "paid" ? "selected" : ""}>پرداخت‌شده</option>
            <option value="unpaid" ${currentPayment === "unpaid" ? "selected" : ""}>پرداخت‌نشده (بدهکار)</option>
            <option value="free" ${currentPayment === "free" ? "selected" : ""}>رایگان</option>
          </select>
        </div>
      </div>
      <div class="form-group">
        <label class="checkbox-row"><input id="cp-apply-xui" type="checkbox" checked /><span>اعمال خودکار تغییر پلن روی سرور 3x-ui</span></label>
        <label class="checkbox-row"><input id="cp-reset" type="checkbox" /><span>ریست مصرف فعلی کاربر در 3x-ui</span></label>
      </div>
      <div class="form-group"><label>توضیحات (اختیاری)</label><input id="cp-note" type="text" /></div>
      <button type="submit" class="btn btn-primary btn-full">اعمال تغییر پلن روی سرور و فاکتور</button>
    </form>
  `);
  const planSel = document.getElementById("cp-plan");
  planSel.addEventListener("change", () => {
    const opt = planSel.selectedOptions[0];
    if (opt && opt.value) {
      document.getElementById("cp-days").value = opt.dataset.days;
      document.getElementById("cp-gb").value = opt.dataset.gb;
      document.getElementById("cp-price").value = opt.dataset.price;
    }
  });
  document.getElementById("change-plan-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const pVal = planSel.value;
      await api(`/api/transactions/${txId}/change-plan`, {
        method: "POST",
        body: {
          plan_id: pVal ? Number(pVal) : null,
          custom_days: Number(document.getElementById("cp-days").value),
          custom_traffic_gb: Number(document.getElementById("cp-gb").value),
          custom_price: Number(document.getElementById("cp-price").value),
          apply_to_xui: document.getElementById("cp-apply-xui").checked,
          reset_traffic: document.getElementById("cp-reset").checked,
          payment_status: document.getElementById("cp-payment").value,
          note: document.getElementById("cp-note").value || null,
        },
      });
      closeModal();
      toast("پلن روی سرور 3x-ui و فاکتور با موفقیت تغییر یافت.");
      await Promise.all([loadDashboard(), loadTransactions(), loadPending(), loadClients(false)]);
      if (reopenDrilldownBucket) await openDrilldownModal(reopenDrilldownBucket);
    } catch (err) { toast(err.message, "error"); }
  });
};

window.deleteTransaction = async function (txId, email = "", reopenDrilldownBucket = "") {
  const label = email ? ` (${email})` : "";
  if (!window.confirm(`آیا از حذف فاکتور #${txId}${label} مطمئن هستید؟`)) return;
  try {
    await api(`/api/transactions/${txId}`, { method: "DELETE" });
    toast("فاکتور با موفقیت حذف شد.");
    await Promise.all([loadDashboard(), loadTransactions(), loadPending()]);
    if (reopenDrilldownBucket) await openDrilldownModal(reopenDrilldownBucket);
  } catch (err) { toast(err.message, "error"); }
};

window.openSettlementModal = function (defaultGroup = "", defaultAmount = 0) {
  const opts = state.groups.map((g) => `<option value="${g.name}" ${g.name === defaultGroup ? "selected" : ""}>${g.name}</option>`).join("");
  showModal("ثبت تسویه‌حساب با گروه / نماینده", `
    <form id="settlement-form">
      <div class="form-group"><label>نام گروه / نماینده</label><select id="st-group">${opts}<option value="Ungrouped">Ungrouped</option></select></div>
      <div class="form-group"><label>مبلغ تسویه‌شده (${state.currency})</label><input id="st-amount" type="number" min="1" value="${Math.round(defaultAmount || 0)}" required /></div>
      <div class="form-group"><label>توضیحات</label><input id="st-note" type="text" placeholder="شماره پیگیری / تاریخ واریز" /></div>
      <button type="submit" class="btn btn-primary btn-full">ثبت تسویه‌حساب</button>
    </form>
  `);
  document.getElementById("settlement-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/transactions/settlements", {
        method: "POST",
        body: {
          group_name: document.getElementById("st-group").value,
          amount: Number(document.getElementById("st-amount").value),
          currency: state.currency,
          note: document.getElementById("st-note").value,
        },
      });
      closeModal();
      toast("تسویه‌حساب با موفقیت ثبت شد.");
      await Promise.all([loadDashboard(), loadTransactions()]);
    } catch (err) { toast(err.message, "error"); }
  });
};

window.deleteSettlement = async function (id) {
  try {
    await api(`/api/transactions/settlements/${id}`, { method: "DELETE" });
    toast("رکورد تسویه حذف شد.");
    await Promise.all([loadDashboard(), loadTransactions()]);
  } catch (err) { toast(err.message, "error"); }
};

// --- Plans & Groups (Admin Only) ---
const PLAN_CAT_LABELS = {
  unlimited: "♾️ نامحدود",
  "1m": "📅 یک ماهه",
  "2m": "📅 دو ماهه",
  "3m": "📅 سه ماهه",
  "6m": "📅 شش ماهه",
  "1y": "📅 یک ساله",
};

function planCatOptionsHtml(selected = "") {
  return [
    `<option value="" ${!selected ? "selected" : ""}>تشخیص خودکار</option>`,
    ...Object.entries(PLAN_CAT_LABELS).map(
      ([k, lbl]) => `<option value="${k}" ${selected === k ? "selected" : ""}>${lbl}</option>`
    ),
  ].join("");
}

function populatePlansGroupFilter() {
  const sel = document.getElementById("plans-filter-group");
  if (!sel) return;
  const prev = sel.value || "all";
  sel.innerHTML =
    `<option value="all">همه گروه‌ها</option><option value="global">عمومی (بدون گروه)</option>` +
    state.groups.map((g) => `<option value="${g.id}">${g.name}</option>`).join("");
  if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
  if (typeof window.syncCustomSelect === "function") window.syncCustomSelect(sel);
}

function renderPlansAndGroupsTables() {
  populatePlansGroupFilter();
  const grpVal = document.getElementById("plans-filter-group")?.value || "all";
  const catVal = document.getElementById("plans-filter-category")?.value || "all";

  const filtered = state.plans.filter((p) => {
    if (grpVal === "global" && p.group_id !== null && p.group_id !== undefined) return false;
    if (grpVal !== "all" && grpVal !== "global" && String(p.group_id) !== String(grpVal)) return false;
    const pCat = p.category || "";
    if (catVal !== "all" && pCat !== catVal) return false;
    return true;
  });

  const countEl = document.getElementById("plans-filter-count");
  if (countEl) {
    countEl.textContent = `نمایش ${filtered.length.toLocaleString("fa-IR")} از ${state.plans.length.toLocaleString("fa-IR")} پلن`;
  }

  document.getElementById("plans-table-body").innerHTML = filtered.length
    ? filtered
        .map(
          (p) => `
    <tr>
      <td><strong>${p.name}</strong> ${!p.is_active ? '<span class="badge badge-muted">غیرفعال</span>' : ""}</td>
      <td><span class="badge badge-secondary">${PLAN_CAT_LABELS[p.category] || p.category || "—"}</span></td>
      <td>${p.group_name ? `<span class="badge badge-info">${p.group_name}</span>` : '<span class="badge badge-muted">عمومی</span>'}</td>
      <td>${p.duration_days} روز / ${p.traffic_gb || "∞"} GB</td>
      <td><strong>${fmtMoney(p.price, p.currency)}</strong></td>
      <td>
        <div class="btn-row">
          <button class="btn btn-secondary btn-sm" onclick="openEditPlanModal(${p.id})">ویرایش</button>
          <button class="btn btn-danger btn-sm" onclick="deletePlan(${p.id})">حذف</button>
        </div>
      </td>
    </tr>
  `
        )
        .join("")
    : `<tr><td colspan="6" class="muted" style="text-align:center">هیچ پلنی با فیلتر انتخاب‌شده یافت نشد.</td></tr>`;

  document.getElementById("groups-table-body").innerHTML = state.groups.map((g) => `
    <tr>
      <td><strong>${g.name}</strong></td>
      <td dir="ltr">${g.match_type}: <code>${g.pattern}</code></td>
      <td>${g.is_free ? '<span class="badge badge-warn">بله (رایگان)</span>' : 'خیر'}</td>
      <td>${g.priority}</td>
      <td>
        <div class="btn-row">
          <button class="btn btn-secondary btn-sm" onclick="openEditGroupModal(${g.id})">ویرایش</button>
          <button class="btn btn-danger btn-sm" onclick="deleteGroup(${g.id})">حذف</button>
        </div>
      </td>
    </tr>
  `).join("");
  if (typeof window.applyMobileCardLabels === "function") window.applyMobileCardLabels();
}

document.getElementById("plans-filter-group")?.addEventListener("change", renderPlansAndGroupsTables);
document.getElementById("plans-filter-category")?.addEventListener("change", renderPlansAndGroupsTables);

window.openEditPlanModal = function (planId) {
  const plan = state.plans.find((p) => p.id === planId);
  if (!plan) return;
  const gOpts = state.groups.map((g) => `<option value="${g.id}" ${plan.group_id === g.id ? "selected" : ""}>${g.name}</option>`).join("");
  showModal(`ویرایش پلن: ${plan.name}`, `
    <form id="edit-plan-form">
      <div class="form-row">
        <div class="form-group"><label>نام پلن</label><input id="ep-name" value="${plan.name}" required /></div>
        <div class="form-group"><label>دسته‌بندی</label><select id="ep-category">${planCatOptionsHtml(plan.category || "")}</select></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label>مدت (روز)</label><input id="ep-days" type="number" min="0" value="${plan.duration_days}" required /></div>
        <div class="form-group"><label>حجم (GB — صفر=نامحدود)</label><input id="ep-gb" type="number" min="0" step="0.5" value="${plan.traffic_gb}" required /></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label>قیمت (${plan.currency || state.currency})</label><input id="ep-price" type="number" min="0" value="${plan.price}" required /></div>
        <div class="form-group"><label>اختصاصی گروه</label><select id="ep-group"><option value="">عمومی (همه گروه‌ها)</option>${gOpts}</select></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label>تلورانس روز</label><input id="ep-tol-days" type="number" min="0" max="30" value="${plan.tolerance_days}" /></div>
        <div class="form-group"><label>تلورانس حجم GB</label><input id="ep-tol-gb" type="number" min="0" step="0.5" value="${plan.tolerance_gb}" /></div>
      </div>
      <div class="form-group">
        <label class="checkbox-row"><input id="ep-reset" type="checkbox" ${plan.reset_traffic_on_renew ? "checked" : ""} /><span>ریست مصرف هنگام تمدید</span></label>
        <label class="checkbox-row"><input id="ep-active" type="checkbox" ${plan.is_active ? "checked" : ""} /><span>پلن فعال است</span></label>
      </div>
      <button type="submit" class="btn btn-primary btn-full">ذخیره تغییرات پلن</button>
    </form>
  `);
  document.getElementById("edit-plan-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const gid = document.getElementById("ep-group").value;
      await api(`/api/plans/${planId}`, {
        method: "PUT",
        body: {
          name: document.getElementById("ep-name").value,
          category: document.getElementById("ep-category").value,
          duration_days: Number(document.getElementById("ep-days").value),
          traffic_gb: Number(document.getElementById("ep-gb").value),
          price: Number(document.getElementById("ep-price").value),
          group_id: gid ? Number(gid) : null,
          tolerance_days: Number(document.getElementById("ep-tol-days").value),
          tolerance_gb: Number(document.getElementById("ep-tol-gb").value),
          reset_traffic_on_renew: document.getElementById("ep-reset").checked,
          is_active: document.getElementById("ep-active").checked,
        },
      });
      closeModal();
      toast("پلن ویرایش شد.");
      await Promise.all([loadPlansAndGroups(), loadDashboard()]);
    } catch (err) { toast(err.message, "error"); }
  });
};

window.openEditGroupModal = function (groupId) {
  const grp = state.groups.find((g) => g.id === groupId);
  if (!grp) return;
  showModal(`ویرایش گروه: ${grp.name}`, `
    <form id="edit-group-form">
      <div class="form-group"><label>نام گروه / نماینده</label><input id="eg-name" value="${grp.name}" required /></div>
      <div class="form-row">
        <div class="form-group"><label>نوع تطبیق Email</label>
          <select id="eg-type">
            <option value="prefix" ${grp.match_type === "prefix" ? "selected" : ""}>پیشوند (Prefix)</option>
            <option value="suffix" ${grp.match_type === "suffix" ? "selected" : ""}>پسوند (Suffix)</option>
            <option value="regex" ${grp.match_type === "regex" ? "selected" : ""}>عبارت منظم (Regex)</option>
          </select>
        </div>
        <div class="form-group"><label>الگو</label><input id="eg-pattern" value="${grp.pattern}" required /></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label>اولویت</label><input id="eg-prio" type="number" value="${grp.priority}" required /></div>
        <div class="form-group"><label class="checkbox-row mt-12"><input id="eg-free" type="checkbox" ${grp.is_free ? "checked" : ""} /><span>گروه رایگان (معاف از درآمد)</span></label></div>
      </div>
      <button type="submit" class="btn btn-primary btn-full">ذخیره تغییرات گروه</button>
    </form>
  `);
  document.getElementById("edit-group-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api(`/api/groups/${groupId}`, {
        method: "PUT",
        body: {
          name: document.getElementById("eg-name").value,
          match_type: document.getElementById("eg-type").value,
          pattern: document.getElementById("eg-pattern").value,
          priority: Number(document.getElementById("eg-prio").value),
          is_free: document.getElementById("eg-free").checked,
        },
      });
      closeModal();
      toast("قانون گروه ویرایش شد.");
      await Promise.all([loadPlansAndGroups(), loadDashboard()]);
    } catch (err) { toast(err.message, "error"); }
  });
};

window.deletePlan = async function (id) {
  try { await api(`/api/plans/${id}`, { method: "DELETE" }); toast("پلن حذف شد."); await loadPlansAndGroups(); }
  catch (err) { toast(err.message, "error"); }
};

window.deleteGroup = async function (id) {
  try { await api(`/api/groups/${id}`, { method: "DELETE" }); toast("گروه حذف شد."); await loadPlansAndGroups(); }
  catch (err) { toast(err.message, "error"); }
};

// --- Panel Users / Resellers Management (Admin Only) ---
async function loadPanelUsers() {
  if (!isAdmin()) return;
  const users = await api("/api/users");
  state.panelUsers = users;
  document.getElementById("panel-users-body").innerHTML = users.map((u) => {
    const inbBadge = u.role === "admin"
      ? ''
      : (u.allowed_inbound_ids && u.allowed_inbound_ids.length
          ? `<span class="badge badge-muted">${fmtNum(u.allowed_inbound_ids.length)} اینباند مجاز</span>`
          : '<span class="badge badge-muted">همه اینباندها</span>');
    const perms = u.role === "admin"
      ? '<span class="badge badge-success">دسترسی کامل</span>'
      : [
          u.can_create_clients ? '<span class="badge badge-info">ساخت کاربر</span>' : '',
          u.can_renew_clients ? '<span class="badge badge-info">تمدید</span>' : '',
          u.can_change_plan ? '<span class="badge badge-info">تغییر پلن</span>' : '',
          u.can_delete_transactions ? '<span class="badge badge-warn">حذف فاکتور</span>' : '',
          inbBadge,
        ].filter(Boolean).join(" ") || '<span class="badge badge-muted">فقط مشاهده</span>';
    return `
      <tr>
        <td dir="ltr"><strong>${u.username}</strong></td>
        <td>${u.role === "admin" ? '<span class="badge badge-success">مدیر کل</span>' : '<span class="badge badge-info">نماینده</span>'}</td>
        <td>${u.allowed_group ? `<span class="badge badge-info">${u.allowed_group}</span>` : '<span class="muted">همه گروه‌ها</span>'}</td>
        <td>${perms}</td>
        <td>${u.is_active ? '<span class="badge badge-success">فعال</span>' : '<span class="badge badge-danger">غیرفعال</span>'}</td>
        <td>
          <div class="btn-row">
            <button class="btn btn-secondary btn-sm" onclick="openPanelUserModal(${u.id})">ویرایش</button>
            ${u.id !== state.user?.id ? `<button class="btn btn-danger btn-sm" onclick="deletePanelUser(${u.id}, '${u.username}')">حذف</button>` : ''}
          </div>
        </td>
      </tr>
    `;
  }).join("");
}

window.openPanelUserModal = async function (userId = null) {
  const existing = userId ? state.panelUsers.find((u) => u.id === userId) : null;
  let allInbounds = [];
  try {
    allInbounds = await api("/api/clients/inbounds");
  } catch {
    allInbounds = [];
  }
  const existingInbSet = new Set((existing && existing.allowed_inbound_ids) || []);
  const inboundsHtml = allInbounds.map((inb) => {
    const checked = existingInbSet.has(inb.id) ? "checked" : "";
    return `
      <label class="checkbox-row">
        <input type="checkbox" class="pu-inbound-cb" value="${inb.id}" ${checked} />
        <span dir="ltr">${inb.remark} <small class="muted">(${inb.port})</small></span>
      </label>
    `;
  }).join("");

  const gOpts = state.groups.map((g) => `<option value="${g.name}" ${existing && existing.allowed_group === g.name ? "selected" : ""}>${g.name}</option>`).join("");
  showModal(existing ? `ویرایش کاربر پنل: ${existing.username}` : "ساخت کاربر / نماینده جدید", `
    <form id="panel-user-form">
      ${!existing ? `<div class="form-group"><label>نام کاربری</label><input id="pu-user" type="text" dir="ltr" required minlength="2" /></div>` : ''}
      <div class="form-group">
        <label>${existing ? "رمز عبور جدید (در صورت تغییر)" : "رمز عبور (حداقل ۶ کاراکتر)"}</label>
        <input id="pu-pass" type="password" ${existing ? "" : "required"} minlength="6" placeholder="${existing ? 'خالی = بدون تغییر' : '••••••'}" />
      </div>
      <div class="form-row">
        <div class="form-group"><label>نقش</label>
          <select id="pu-role">
            <option value="reseller" ${!existing || existing.role === "reseller" ? "selected" : ""}>نماینده (محدود به یک گروه)</option>
            <option value="admin" ${existing && existing.role === "admin" ? "selected" : ""}>مدیر کل (دسترسی کامل)</option>
          </select>
        </div>
        <div class="form-group" id="pu-group-wrap"><label>گروه مجاز نماینده</label>
          <select id="pu-group"><option value="">— انتخاب گروه —</option>${gOpts}</select>
        </div>
      </div>
      <div id="pu-inbounds-wrap" class="form-group">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <label>اینباندهای مجاز نماینده (اگر هیچ‌کدام تیک نخورد = همه اینباندها)</label>
          <div class="btn-row">
            <button type="button" id="btn-pu-inb-all" class="btn btn-secondary btn-sm">انتخاب همه</button>
            <button type="button" id="btn-pu-inb-none" class="btn btn-ghost btn-sm">پاک کردن</button>
          </div>
        </div>
        <div class="inbounds-grid">${inboundsHtml || '<span class="muted">اینباندی یافت نشد.</span>'}</div>
      </div>
      <div id="pu-perms-wrap" class="form-group">
        <label>سطح دسترسی نماینده:</label>
        <label class="checkbox-row"><input id="pu-create" type="checkbox" ${!existing || existing.can_create_clients ? "checked" : ""} /><span>ساخت کاربر جدید در گروه خودش</span></label>
        <label class="checkbox-row"><input id="pu-renew" type="checkbox" ${!existing || existing.can_renew_clients ? "checked" : ""} /><span>تمدید کاربران گروه خودش</span></label>
        <label class="checkbox-row"><input id="pu-change" type="checkbox" ${!existing || existing.can_change_plan ? "checked" : ""} /><span>تغییر پلن فاکتورهای گروه خودش</span></label>
        <label class="checkbox-row"><input id="pu-delete" type="checkbox" ${existing && existing.can_delete_transactions ? "checked" : ""} /><span>حذف فاکتورهای گروه خودش</span></label>
      </div>
      <div class="form-group">
        <label class="checkbox-row"><input id="pu-active" type="checkbox" ${!existing || existing.is_active ? "checked" : ""} /><span>حساب فعال است</span></label>
      </div>
      <button type="submit" class="btn btn-primary btn-full">${existing ? "ذخیره تغییرات" : "ساخت کاربر"}</button>
    </form>
  `);

  document.getElementById("btn-pu-inb-all")?.addEventListener("click", () => {
    document.querySelectorAll(".pu-inbound-cb").forEach((cb) => (cb.checked = true));
  });
  document.getElementById("btn-pu-inb-none")?.addEventListener("click", () => {
    document.querySelectorAll(".pu-inbound-cb").forEach((cb) => (cb.checked = false));
  });

  const roleSel = document.getElementById("pu-role");
  const toggleRoleFields = () => {
    const isRes = roleSel.value === "reseller";
    document.getElementById("pu-group-wrap").classList.toggle("hidden", !isRes);
    document.getElementById("pu-inbounds-wrap").classList.toggle("hidden", !isRes);
    document.getElementById("pu-perms-wrap").classList.toggle("hidden", !isRes);
  };
  roleSel.addEventListener("change", toggleRoleFields);
  toggleRoleFields();

  document.getElementById("panel-user-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const selectedInbounds = Array.from(document.querySelectorAll(".pu-inbound-cb:checked")).map((cb) => Number(cb.value));
      const body = {
        role: roleSel.value,
        allowed_group: roleSel.value === "reseller" ? document.getElementById("pu-group").value : null,
        allowed_inbound_ids: roleSel.value === "reseller" ? selectedInbounds : [],
        can_create_clients: document.getElementById("pu-create").checked,
        can_renew_clients: document.getElementById("pu-renew").checked,
        can_change_plan: document.getElementById("pu-change").checked,
        can_delete_transactions: document.getElementById("pu-delete").checked,
        is_active: document.getElementById("pu-active").checked,
      };
      const pw = document.getElementById("pu-pass").value;
      if (pw) body.password = pw;

      if (existing) {
        await api(`/api/users/${existing.id}`, { method: "PUT", body });
        toast("کاربر پنل ویرایش شد.");
      } else {
        body.username = document.getElementById("pu-user").value.trim();
        await api("/api/users", { method: "POST", body });
        toast("کاربر / نماینده جدید ساخته شد.");
      }
      closeModal();
      await loadPanelUsers();
    } catch (err) { toast(err.message, "error"); }
  });
};

window.deletePanelUser = async function (id, username) {
  if (!window.confirm(`حساب کاربری ${username} حذف شود؟`)) return;
  try {
    await api(`/api/users/${id}`, { method: "DELETE" });
    toast("کاربر پنل حذف شد.");
    await loadPanelUsers();
  } catch (err) { toast(err.message, "error"); }
};

// --- Account Settings Modal (from Topbar Dropdown, for Admin & Reseller) ---
function openAccountModal() {
  const u = state.user;
  showModal("تنظیمات حساب کاربری", `
    <div class="info-row"><span>نام کاربری:</span><strong dir="ltr">${u?.username || "—"}</strong></div>
    <div class="info-row"><span>نقش:</span><strong>${isAdmin() ? "مدیر کل (Admin)" : `نماینده گروه ${u?.allowed_group || "—"}`}</strong></div>
    <form id="modal-change-pw-form" class="mt-16">
      <div class="form-group"><label>رمز عبور فعلی</label><input id="mcp-cur" type="password" required /></div>
      <div class="form-group"><label>رمز عبور جدید (حداقل ۶ کاراکتر)</label><input id="mcp-new" type="password" minlength="6" required /></div>
      <button type="submit" class="btn btn-primary btn-full">تغییر رمز عبور</button>
    </form>
  `);
  document.getElementById("modal-change-pw-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/auth/change-password", {
        method: "POST",
        body: {
          current_password: document.getElementById("mcp-cur").value,
          new_password: document.getElementById("mcp-new").value,
        },
      });
      closeModal();
      toast("رمز عبور با موفقیت تغییر یافت.");
    } catch (err) { toast(err.message, "error"); }
  });
}

// --- Sync Settings (Admin Only) ---
async function loadSyncSettings() {
  if (!isAdmin()) return;
  const data = await api("/api/sync/status");
  const cfg = data.config;
  document.getElementById("cfg-xui-url").textContent = cfg.xui_base_url;
  document.getElementById("cfg-auth-mode").textContent = cfg.auth_mode;
  document.getElementById("cfg-sync-enabled").checked = cfg.sync_enabled;
  document.getElementById("cfg-sync-interval").value = cfg.sync_interval_seconds;
  document.getElementById("cfg-sub-base-url").value = cfg.xui_sub_base_url || "";

  document.getElementById("sync-logs-body").innerHTML = data.logs.map((l) => `
    <tr>
      <td>${fmtDate(l.started_at)}</td>
      <td><span class="badge ${l.status === 'error' ? 'badge-danger' : 'badge-success'}">${l.status}</span></td>
      <td>${fmtNum(l.clients_scanned)}</td>
      <td>${fmtNum(l.events_detected)}</td>
      <td>${fmtNum(l.pending_created)}</td>
      <td class="text-danger">${l.error_message || '—'}</td>
    </tr>
  `).join("") || `<tr><td colspan="6" class="muted">هنوز همگام‌سازی انجام نشده است.</td></tr>`;
}

async function downloadExport(format) {
  try {
    const qs = getTxFilterParams();
    qs.set("format", format);
    qs.set("review_status", "confirmed");
    const res = await fetch(`/api/transactions/export?${qs}`, {
      headers: { Authorization: `Bearer ${state.token}` },
    });
    if (!res.ok) throw new Error("خطا در دریافت خروجی");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `xui_billing.${format}`;
    a.click();
    URL.revokeObjectURL(url);
  } catch (err) { toast(err.message, "error"); }
}

// --- Event Listeners ---
document.getElementById("user-menu-btn").addEventListener("click", (e) => {
  e.stopPropagation();
  document.getElementById("user-dropdown").classList.toggle("hidden");
});
document.addEventListener("click", () => {
  document.getElementById("user-dropdown")?.classList.add("hidden");
});
document.getElementById("btn-open-account").addEventListener("click", () => {
  document.getElementById("user-dropdown").classList.add("hidden");
  openAccountModal();
});
document.getElementById("btn-logout").addEventListener("click", logout);

document.querySelectorAll(".kpi-clickable").forEach((card) => {
  card.addEventListener("click", () => {
    const bucket = card.dataset.drilldown;
    if (bucket) openDrilldownModal(bucket);
  });
});

document.getElementById("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const errEl = document.getElementById("login-error");
  errEl.classList.add("hidden");
  try {
    const res = await api("/api/auth/login", {
      method: "POST",
      body: {
        username: document.getElementById("login-username").value,
        password: document.getElementById("login-password").value,
      },
    });
    state.token = res.access_token;
    localStorage.setItem("xui_billing_token", res.access_token);
    localStorage.setItem("xui_billing_user", res.username);
    await initApp();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
});

function openMobileSidebar() {
  document.getElementById("app-sidebar")?.classList.add("open");
  document.getElementById("sidebar-backdrop")?.classList.remove("hidden");
  document.body.style.overflow = "hidden";
}

function closeMobileSidebar() {
  document.getElementById("app-sidebar")?.classList.remove("open");
  document.getElementById("sidebar-backdrop")?.classList.add("hidden");
  document.body.style.overflow = "";
}

function applyDesktopSidebarState(collapsed) {
  const shell = document.getElementById("app-shell");
  if (shell) {
    shell.classList.toggle("sidebar-collapsed", Boolean(collapsed));
  }
  localStorage.setItem("warpdrive_sidebar_collapsed", collapsed ? "1" : "0");
  const iconEl = document.getElementById("desktop-sidebar-icon");
  if (iconEl) {
    iconEl.setAttribute("data-lucide", collapsed ? "panel-right-open" : "panel-right-close");
    refreshIcons();
  }
  setTimeout(() => {
    state.revenueChart?.resize();
    state.groupChart?.resize();
  }, 240);
}

function toggleDesktopSidebar() {
  const shell = document.getElementById("app-shell");
  const isCollapsed = shell?.classList.contains("sidebar-collapsed");
  applyDesktopSidebarState(!isCollapsed);
}

applyDesktopSidebarState(localStorage.getItem("warpdrive_sidebar_collapsed") === "1");

document.getElementById("btn-mobile-menu")?.addEventListener("click", openMobileSidebar);
document.getElementById("btn-sidebar-close")?.addEventListener("click", closeMobileSidebar);
document.getElementById("sidebar-backdrop")?.addEventListener("click", closeMobileSidebar);
document.getElementById("btn-desktop-sidebar-toggle")?.addEventListener("click", toggleDesktopSidebar);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeMobileSidebar();
});

document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", async () => {
    closeMobileSidebar();
    const tab = btn.dataset.tab;
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    document.getElementById(`tab-${tab}`).classList.add("active");
    document.getElementById("page-title").textContent = TAB_TITLES[tab];

    if (tab === "dashboard") await loadDashboard();
    if (tab === "clients") await loadClients(true);
    if (tab === "pending") await loadPending();
    if (tab === "transactions") await loadTransactions();
    if (tab === "finance") await window.loadFinanceTab?.();
    if (tab === "plans") await loadPlansAndGroups();
    if (tab === "users") {
      await loadPanelUsers();
      await window.loadWalletsTable?.();
    }
    if (tab === "server-monitor") {
      await window.loadServerMonitorTab?.();
    } else {
      window.pauseServerMonitorAutoRefresh?.();
    }
    if (tab === "monitoring") await window.loadMonitoringTab?.();
    if (tab === "settings") {
      await loadSyncSettings();
      await window.loadSettingsExtensions?.();
    }
  });
});

document.getElementById("modal-close").addEventListener("click", closeModal);
document.getElementById("modal-backdrop").addEventListener("click", (e) => {
  if (e.target.id === "modal-backdrop") closeModal();
});

const runSyncNow = async () => {
  try {
    const log = await api("/api/sync/run", { method: "POST" });
    toast(`همگام‌سازی انجام شد (${log.clients_scanned} کاربر، ${log.events_detected} رویداد).`);
    await Promise.all([loadPlansAndGroups(), loadDashboard(), loadSyncSettings()]);
  } catch (err) { toast(err.message, "error"); }
};
document.getElementById("btn-quick-sync").addEventListener("click", runSyncNow);
document.getElementById("btn-run-sync-now").addEventListener("click", runSyncNow);

document.getElementById("btn-create-client").addEventListener("click", openCreateClientModal);
document.getElementById("btn-refresh-clients").addEventListener("click", () => loadClients(false));
document.getElementById("client-search").addEventListener("input", () => loadClients(true));
document.getElementById("client-group-filter").addEventListener("change", () => loadClients(true));
document.getElementById("client-status-filter").addEventListener("change", () => loadClients(true));
document.getElementById("client-page-size").addEventListener("change", (e) => {
  state.clientPageSize = Number(e.target.value) || 10;
  state.clientPage = 1;
  renderClientsPage();
});

document.getElementById("tx-search").addEventListener("input", loadTransactions);
document.getElementById("tx-group-filter").addEventListener("change", loadTransactions);
document.getElementById("tx-plan-filter").addEventListener("change", loadTransactions);
document.getElementById("tx-payment-filter").addEventListener("change", loadTransactions);
document.getElementById("tx-date-from").addEventListener("change", loadTransactions);
document.getElementById("tx-date-to").addEventListener("change", loadTransactions);
document.getElementById("btn-tx-clear-filters").addEventListener("click", () => {
  document.getElementById("tx-search").value = "";
  document.getElementById("tx-group-filter").value = "";
  document.getElementById("tx-plan-filter").value = "";
  document.getElementById("tx-payment-filter").value = "";
  document.getElementById("tx-date-from").value = "";
  document.getElementById("tx-date-to").value = "";
  loadTransactions();
});
document.getElementById("btn-export-xlsx").addEventListener("click", () => downloadExport("xlsx"));
document.getElementById("btn-export-csv").addEventListener("click", () => downloadExport("csv"));
document.getElementById("btn-open-settlement").addEventListener("click", () => openSettlementModal());
document.getElementById("btn-new-panel-user").addEventListener("click", () => openPanelUserModal(null));

document.getElementById("btn-manual-tx").addEventListener("click", () => {
  const gOpts = state.groups.map((g) => `<option value="${g.name}">${g.name}</option>`).join("");
  showModal("ثبت تراکنش دستی", `
    <form id="manual-tx-form">
      <div class="form-group"><label>ایمیل / نام کاربر</label><input id="mt-email" required /></div>
      <div class="form-row">
        <div class="form-group"><label>گروه</label><select id="mt-group">${gOpts}<option value="Ungrouped">Ungrouped</option></select></div>
        <div class="form-group"><label>مبلغ (${state.currency})</label><input id="mt-amount" type="number" min="0" required /></div>
      </div>
      <div class="form-group"><label>وضعیت پرداخت</label>
        <select id="mt-pay"><option value="paid">پرداخت‌شده</option><option value="unpaid">پرداخت‌نشده</option><option value="free">رایگان</option></select>
      </div>
      <div class="form-group"><label>توضیحات</label><input id="mt-note" /></div>
      <button type="submit" class="btn btn-primary btn-full">ثبت تراکنش</button>
    </form>
  `);
  document.getElementById("manual-tx-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/transactions/manual", {
        method: "POST",
        body: {
          email: document.getElementById("mt-email").value,
          group_name: document.getElementById("mt-group").value,
          amount: Number(document.getElementById("mt-amount").value),
          currency: state.currency,
          payment_status: document.getElementById("mt-pay").value,
          note: document.getElementById("mt-note").value,
        },
      });
      closeModal();
      toast("تراکنش دستی ثبت شد.");
      await Promise.all([loadTransactions(), loadDashboard()]);
    } catch (err) { toast(err.message, "error"); }
  });
});

document.getElementById("btn-new-plan").addEventListener("click", () => {
  const gOpts = state.groups.map((g) => `<option value="${g.id}">${g.name}</option>`).join("");
  showModal("تعریف پلن ثابت جدید", `
    <form id="new-plan-form">
      <div class="form-row">
        <div class="form-group"><label>نام پلن</label><input id="np-name" placeholder="مثلاً یک ماهه ۳۰ گیگ" required /></div>
        <div class="form-group"><label>دسته‌بندی</label><select id="np-category">${planCatOptionsHtml("")}</select></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label>مدت (روز)</label><input id="np-days" type="number" min="0" value="30" required /></div>
        <div class="form-group"><label>حجم (GB — صفر=نامحدود)</label><input id="np-gb" type="number" min="0" step="0.5" value="50" required /></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label>قیمت (${state.currency})</label><input id="np-price" type="number" min="0" value="180000" required /></div>
        <div class="form-group"><label>اختصاصی گروه (اختیاری)</label><select id="np-group"><option value="">عمومی (همه گروه‌ها)</option>${gOpts}</select></div>
      </div>
      <button type="submit" class="btn btn-primary btn-full">ذخیره پلن</button>
    </form>
  `);
  document.getElementById("new-plan-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const gid = document.getElementById("np-group").value;
      await api("/api/plans", {
        method: "POST",
        body: {
          name: document.getElementById("np-name").value,
          category: document.getElementById("np-category").value,
          duration_days: Number(document.getElementById("np-days").value),
          traffic_gb: Number(document.getElementById("np-gb").value),
          price: Number(document.getElementById("np-price").value),
          currency: state.currency,
          group_id: gid ? Number(gid) : null,
        },
      });
      closeModal();
      toast("پلن جدید ذخیره شد.");
      await loadPlansAndGroups();
    } catch (err) { toast(err.message, "error"); }
  });
});

document.getElementById("btn-new-group").addEventListener("click", () => {
  showModal("تعریف قانون گروه جدید", `
    <form id="new-group-form">
      <div class="form-group"><label>نام گروه / نماینده</label><input id="ng-name" placeholder="مثلاً Storyo" required /></div>
      <div class="form-row">
        <div class="form-group"><label>نوع تطبیق Email</label>
          <select id="ng-type"><option value="prefix">پیشوند (Prefix)</option><option value="suffix">پسوند (Suffix)</option><option value="regex">عبارت منظم (Regex)</option></select>
        </div>
        <div class="form-group"><label>الگو</label><input id="ng-pattern" placeholder="مثلاً Storyo" required /></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label>اولویت</label><input id="ng-prio" type="number" value="50" required /></div>
        <div class="form-group"><label class="checkbox-row mt-12"><input id="ng-free" type="checkbox" /><span>گروه رایگان (معاف از درآمد)</span></label></div>
      </div>
      <button type="submit" class="btn btn-primary btn-full">ذخیره گروه</button>
    </form>
  `);
  document.getElementById("new-group-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/groups", {
        method: "POST",
        body: {
          name: document.getElementById("ng-name").value,
          match_type: document.getElementById("ng-type").value,
          pattern: document.getElementById("ng-pattern").value,
          priority: Number(document.getElementById("ng-prio").value),
          is_free: document.getElementById("ng-free").checked,
        },
      });
      closeModal();
      toast("قانون گروه ثبت شد.");
      await loadPlansAndGroups();
    } catch (err) { toast(err.message, "error"); }
  });
});

document.getElementById("btn-save-sync-cfg").addEventListener("click", async () => {
  try {
    await api("/api/sync/settings", {
      method: "PUT",
      body: {
        sync_enabled: document.getElementById("cfg-sync-enabled").checked,
        sync_interval_seconds: Number(document.getElementById("cfg-sync-interval").value),
        xui_sub_base_url: document.getElementById("cfg-sub-base-url").value.trim(),
      },
    });
    toast("تنظیمات ذخیره شد.");
    await loadSyncSettings();
  } catch (err) { toast(err.message, "error"); }
});

document.getElementById("btn-test-xui").addEventListener("click", async () => {
  try {
    const res = await api("/api/sync/test-connection", { method: "POST" });
    toast(`اتصال برقرار است (${res.mode} — ${res.clients_count} کاربر).`);
  } catch (err) { toast(err.message, "error"); }
});

document.getElementById("change-password-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/auth/change-password", {
      method: "POST",
      body: {
        current_password: document.getElementById("cur-pass").value,
        new_password: document.getElementById("new-pass").value,
      },
    });
    document.getElementById("change-password-form").reset();
    toast("رمز عبور با موفقیت تغییر یافت.");
  } catch (err) { toast(err.message, "error"); }
});

document.getElementById("btn-theme-toggle")?.addEventListener("click", () => {
  applyTheme(state.theme === "dark" ? "light" : "dark");
});

document.querySelectorAll("#revenue-period-tabs .seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const period = btn.dataset.period;
    if (!period || period === state.revenuePeriod) return;
    state.revenuePeriod = period;
    document.querySelectorAll("#revenue-period-tabs .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.period === period);
    });
    renderRevenueChart();
  });
});

applyTheme(state.theme);
refreshIcons();
initApp();
