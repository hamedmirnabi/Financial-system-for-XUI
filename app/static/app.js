const state = {
  token: localStorage.getItem("xui_billing_token") || "",
  username: localStorage.getItem("xui_billing_user") || "",
  currency: "تومان",
  plans: [],
  groups: [],
  clients: [],
  chart: null,
};

const TAB_TITLES = {
  dashboard: "داشبورد مالی",
  clients: "کاربران و تمدید سریع",
  pending: "صف نیاز به تأیید",
  transactions: "تراکنش‌ها و تسویه‌حساب",
  plans: "پلن‌ها و قوانین گروه‌ها",
  settings: "همگام‌سازی و تنظیمات",
};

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

function fmtNum(n) {
  return Number(n || 0).toLocaleString("fa-IR");
}

function fmtMoney(n, cur = state.currency) {
  return `${fmtNum(Math.round(Number(n || 0)))} ${cur}`;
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

function toast(msg, type = "success") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  document.getElementById("toast-container").appendChild(el);
  setTimeout(() => el.remove(), 3800);
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.token) {
    headers["Authorization"] = `Bearer ${state.token}`;
  }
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
  localStorage.removeItem("xui_billing_token");
  localStorage.removeItem("xui_billing_user");
  document.getElementById("app-shell").classList.add("hidden");
  document.getElementById("login-view").classList.remove("hidden");
}

async function initApp() {
  if (!state.token) {
    document.getElementById("login-view").classList.remove("hidden");
    document.getElementById("app-shell").classList.add("hidden");
    return;
  }
  try {
    const me = await api("/api/auth/me");
    state.username = me.username;
    document.getElementById("admin-name-pill").textContent = me.username;
    document.getElementById("login-view").classList.add("hidden");
    document.getElementById("app-shell").classList.remove("hidden");
    await Promise.all([loadPlansAndGroups(), loadDashboard(), loadSyncSettings()]);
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
      `<option value="Ungrouped">Ungrouped</option>`;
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

  renderPlansAndGroupsTables();
}

async function loadDashboard() {
  const data = await api("/api/dashboard/summary?forecast_days=14");
  state.currency = data.currency || "تومان";
  state.lastDashboard = data;
  const k = data.kpis;

  document.getElementById("kpi-today").textContent = fmtMoney(k.today_revenue);
  document.getElementById("kpi-month").textContent = fmtMoney(k.this_month_revenue);
  const gSign = k.month_growth_pct >= 0 ? "+" : "";
  document.getElementById("kpi-growth").textContent = `${gSign}${k.month_growth_pct}% نسبت به ماه قبل`;
  document.getElementById("kpi-prev-month").textContent = fmtMoney(k.prev_month_revenue);
  document.getElementById("kpi-balance").textContent = fmtMoney(k.total_unpaid_transactions);
  document.getElementById("kpi-unpaid-sub").textContent = `مانده تسویه گروه‌ها: ${fmtMoney(k.total_outstanding_balance)}`;
  document.getElementById("kpi-forecast").textContent = fmtMoney(k.estimated_renewal_revenue);
  document.getElementById("kpi-expiring-count").textContent = `${fmtNum(k.expiring_soon_count)} کاربر نزدیک انقضا`;
  document.getElementById("kpi-clients-pending").textContent = `${fmtNum(k.total_clients)} / ${fmtNum(k.pending_review_count)}`;

  const badge = document.getElementById("pending-badge");
  if (k.pending_review_count > 0) {
    badge.textContent = fmtNum(k.pending_review_count);
    badge.classList.remove("hidden");
  } else {
    badge.classList.add("hidden");
  }

  if (data.last_sync) {
    document.getElementById("last-sync-pill").textContent = `آخرین همگام‌سازی: ${fmtDate(data.last_sync.finished_at)}`;
  }

  renderMonthlyChart(data.monthly_series);

  // Groups breakdown
  const gbBody = document.getElementById("groups-breakdown-body");
  gbBody.innerHTML = data.groups_breakdown.map((g) => `
    <tr>
      <td><strong>${g.group_name}</strong> ${g.is_free ? '<span class="badge badge-muted">رایگان</span>' : ''}</td>
      <td>${fmtNum(g.clients_count)}</td>
      <td class="text-success">${fmtMoney(g.total_revenue)}</td>
      <td class="${g.unpaid_transactions > 0 ? 'text-warn' : 'muted'}">${fmtMoney(g.unpaid_transactions)}</td>
      <td>${fmtMoney(g.settled_amount)}</td>
      <td class="${g.outstanding_balance > 0 ? 'text-warn' : ''}">${fmtMoney(g.outstanding_balance)}</td>
      <td>
        ${!g.is_free ? `<button class="btn btn-secondary btn-sm" onclick="openSettlementModal('${g.group_name}', ${g.outstanding_balance})">تسویه</button>` : '—'}
      </td>
    </tr>
  `).join("") || `<tr><td colspan="7" class="muted">داده‌ای ثبت نشده است.</td></tr>`;

  // Expiring clients
  const expBody = document.getElementById("expiring-clients-body");
  expBody.innerHTML = data.expiring_clients.map((c) => `
    <tr>
      <td dir="ltr">${c.email}</td>
      <td><span class="badge badge-info">${c.group_name}</span></td>
      <td><span class="badge ${c.days_remaining <= 2 ? 'badge-danger' : 'badge-warn'}">${c.days_remaining} روز</span></td>
      <td>${c.used_gb} / ${c.total_gb || '∞'} GB</td>
      <td>${c.estimated_plan}</td>
      <td>${fmtMoney(c.estimated_price)}</td>
      <td><button class="btn btn-primary btn-sm" onclick="openRenewModal('${c.client_uuid}', ${c.inbound_id}, '${c.email}', '${c.group_name}', ${c.inbound_count || 1})">تمدید</button></td>
    </tr>
  `).join("") || `<tr><td colspan="7" class="muted">کاربری در ۱۴ روز آینده منقضی نمی‌شود.</td></tr>`;
}

async function openDrilldownModal(bucket) {
  if (bucket === "forecast") {
    const rows = (state.lastDashboard && state.lastDashboard.expiring_clients) || [];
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
                <td><button class="btn btn-primary btn-sm" onclick="openRenewModal('${c.client_uuid}', ${c.inbound_id}, '${c.email}', '${c.group_name}', ${c.inbound_count || 1})">تمدید</button></td>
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
            ${res.items.map((tx) => `
              <tr>
                <td>${fmtDate(tx.created_at)}</td>
                <td dir="ltr"><strong>${tx.email}</strong></td>
                <td><span class="badge badge-info">${tx.group_name}</span></td>
                <td><span class="badge ${tx.event_type === 'new_client' ? 'badge-info' : 'badge-success'}">${EVENT_LABELS[tx.event_type] || tx.event_type}</span></td>
                <td>${tx.plan_name}</td>
                <td><strong>${fmtMoney(tx.amount, tx.currency)}</strong></td>
                <td>${tx.payment_status === 'paid' ? '<span class="badge badge-success">پرداخت‌شده</span>' : '<span class="badge badge-warn">بدهکار</span>'}</td>
                <td>
                  <div class="btn-row">
                    <button class="btn btn-secondary btn-sm" onclick="openChangePlanModal(${tx.id}, '${tx.email}', ${tx.plan_id || 'null'}, ${tx.delta_days || 30}, ${tx.target_total_gb || 0}, ${tx.amount || 0}, '${tx.payment_status}', '${bucket}')">تغییر پلن</button>
                    <button class="btn btn-danger btn-sm" onclick="deleteTransaction(${tx.id}, '${tx.email}', '${bucket}')">حذف</button>
                  </div>
                </td>
              </tr>
            `).join("") || `<tr><td colspan="8" class="muted">تراکنشی در این بازه ثبت نشده است.</td></tr>`}
          </tbody>
        </table>
      </div>
    `;
    showModal(TITLES[bucket] || "جزئیات", html, true);
  } catch (err) {
    toast(err.message, "error");
  }
}

function renderMonthlyChart(series) {
  const ctx = document.getElementById("monthly-chart");
  if (state.chart) state.chart.destroy();
  state.chart = new Chart(ctx, {
    type: "bar",
    data: {
      labels: series.map((s) => s.month),
      datasets: [{
        label: `درآمد (${state.currency})`,
        data: series.map((s) => s.revenue),
        backgroundColor: "rgba(59, 130, 246, 0.72)",
        borderColor: "#3b82f6",
        borderWidth: 1,
        borderRadius: 8,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { color: "#94a3b8" }, grid: { display: false } },
        y: { ticks: { color: "#94a3b8" }, grid: { color: "rgba(148,163,184,0.12)" } },
      },
    },
  });
}

async function loadClients() {
  const search = document.getElementById("client-search").value;
  const group = document.getElementById("client-group-filter").value;
  const st = document.getElementById("client-status-filter").value;
  const qs = new URLSearchParams({ search, group_name: group, status_filter: st });
  const clients = await api(`/api/clients?${qs}`);
  state.clients = clients;

  const body = document.getElementById("clients-table-body");
  body.innerHTML = clients.map((c) => {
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
        <td>${c.days_remaining === null ? 'نامحدود' : `${c.days_remaining} روز`}</td>
        <td>
          <div>${c.used_gb} / ${c.total_gb || '∞'} GB</div>
          ${c.total_gb > 0 ? `<div class="progress"><div class="progress-bar ${barClass}" style="width:${pct}%"></div></div>` : ''}
        </td>
        <td>${statusBadge}</td>
        <td>
          <button class="btn btn-primary btn-sm" onclick="openRenewModal('${c.client_uuid}', ${c.inbound_id}, '${c.email}', '${c.group_name}', ${c.inbound_count || 1})">تمدید تک‌کلیکی</button>
        </td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="7" class="muted">کاربری یافت نشد. برای دریافت لیست کاربران، «همگام‌سازی فوری» را بزنید.</td></tr>`;
}

window.openRenewModal = function (clientUuid, inboundId, email, groupName, inboundCount = 1) {
  const planOptions = state.plans
    .filter((p) => p.is_active)
    .map((p) => {
      const grpTag = p.group_name ? ` [${p.group_name}]` : "";
      return `<option value="${p.id}" data-days="${p.duration_days}" data-gb="${p.traffic_gb}" data-price="${p.price}" data-reset="${p.reset_traffic_on_renew}">${p.name}${grpTag} — ${fmtMoney(p.price, p.currency)}</option>`;
    }).join("");

  showModal(`تمدید سریع: ${email}`, `
    <form id="renew-form">
      <div class="info-row"><span>گروه:</span><strong>${groupName}</strong></div>
      ${inboundCount > 1 ? `<div class="info-row"><span>تعداد اینباندهای همگام:</span><strong>${fmtNum(inboundCount)} اینباند (تمدید همزمان با ۱ فاکتور)</strong></div>` : ''}
      <div class="form-group mt-12">
        <label>انتخاب پلن ثابت</label>
        <select id="rn-plan">
          <option value="">— پلن دلخواه —</option>
          ${planOptions}
        </select>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label>مدت (روز)</label>
          <input id="rn-days" type="number" min="0" value="30" required />
        </div>
        <div class="form-group">
          <label>حجم (GB — صفر=نامحدود)</label>
          <input id="rn-gb" type="number" min="0" step="0.5" value="50" required />
        </div>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label>مبلغ (${state.currency})</label>
          <input id="rn-price" type="number" min="0" value="180000" required />
        </div>
        <div class="form-group">
          <label>وضعیت پرداخت</label>
          <select id="rn-payment">
            <option value="paid">پرداخت‌شده</option>
            <option value="unpaid">پرداخت‌نشده (بدهکار)</option>
            <option value="free">رایگان / هدیه</option>
          </select>
        </div>
      </div>
      <div class="form-group">
        <label class="checkbox-row"><input id="rn-reset" type="checkbox" checked /><span>ریست مصرف فعلی کاربر در 3x-ui</span></label>
        <label class="checkbox-row"><input id="rn-extend" type="checkbox" checked /><span>اضافه شدن روزها به تاریخ انقضای فعلی (در صورت فعال بودن)</span></label>
      </div>
      <div class="form-group">
        <label>توضیحات</label>
        <input id="rn-note" type="text" placeholder="مثلاً واریز به کارت..." />
      </div>
      <button type="submit" class="btn btn-primary btn-full">اعمال تمدید در 3x-ui و ثبت فاکتور</button>
    </form>
  `);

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
  if (state.plans.length > 0) {
    planSel.selectedIndex = 1;
    syncFromPlan();
  }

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
          payment_status: document.getElementById("rn-payment").value,
          note: document.getElementById("rn-note").value,
        },
      });
      closeModal();
      toast(`کاربر ${email} با موفقیت تمدید و تراکنش ثبت شد.`);
      await Promise.all([loadDashboard(), loadClients()]);
    } catch (err) {
      toast(err.message, "error");
    }
  });
};

async function loadPending() {
  const rows = await api("/api/transactions?review_status=pending_review");
  const body = document.getElementById("pending-table-body");
  body.innerHTML = rows.map((tx) => `
    <tr>
      <td>${fmtDate(tx.created_at)}</td>
      <td dir="ltr"><strong>${tx.email}</strong></td>
      <td><span class="badge badge-info">${tx.group_name}</span></td>
      <td>${EVENT_LABELS[tx.event_type] || tx.event_type}</td>
      <td>+${tx.delta_days} روز</td>
      <td>${tx.target_total_gb || '∞'} GB</td>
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
      <div class="form-group">
        <label>انتخاب پلن (اختیاری)</label>
        <select id="ap-plan"><option value="">— مبلغ دلخواه —</option>${planOptions}</select>
      </div>
      <div class="form-group">
        <label>مبلغ (${state.currency})</label>
        <input id="ap-amount" type="number" min="0" value="0" required />
      </div>
      <div class="form-group">
        <label>وضعیت پرداخت</label>
        <select id="ap-payment">
          <option value="paid">پرداخت‌شده</option>
          <option value="unpaid">پرداخت‌نشده</option>
          <option value="free">رایگان</option>
        </select>
      </div>
      <div class="form-group">
        <label>توضیحات</label>
        <input id="ap-note" type="text" placeholder="تأیید دستی" />
      </div>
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
      toast("تراکنش تأیید و به درآمد اضافه شد.");
      await Promise.all([loadPending(), loadDashboard()]);
    } catch (err) {
      toast(err.message, "error");
    }
  });
};

window.rejectTx = async function (txId) {
  try {
    await api(`/api/transactions/${txId}/reject`, {
      method: "POST",
      body: { note: "رد شده (هدیه / تست)" },
    });
    toast("مورد به عنوان رایگان رد شد.");
    await Promise.all([loadPending(), loadDashboard()]);
  } catch (err) {
    toast(err.message, "error");
  }
};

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
  if (qs.get("group_name")) stQs.set("group_name", qs.get("group_name"));
  if (qs.get("search")) stQs.set("search", qs.get("search"));
  if (qs.get("date_from")) stQs.set("date_from", qs.get("date_from"));
  if (qs.get("date_to")) stQs.set("date_to", qs.get("date_to"));

  const [txs, settlements] = await Promise.all([
    api(`/api/transactions?${qs}`),
    api(`/api/transactions/settlements?${stQs}`),
  ]);

  let paidSum = 0;
  let unpaidSum = 0;
  txs.forEach((tx) => {
    if (tx.review_status === "confirmed") {
      if (tx.payment_status === "paid") paidSum += Number(tx.amount || 0);
      else if (tx.payment_status === "unpaid") unpaidSum += Number(tx.amount || 0);
    }
  });
  const countEl = document.getElementById("tx-sum-count");
  if (countEl) countEl.textContent = fmtNum(txs.length);
  const paidEl = document.getElementById("tx-sum-paid");
  if (paidEl) paidEl.textContent = fmtMoney(paidSum);
  const unpaidEl = document.getElementById("tx-sum-unpaid");
  if (unpaidEl) unpaidEl.textContent = fmtMoney(unpaidSum);

  document.getElementById("tx-table-body").innerHTML = txs.map((tx) => {
    const payBadge = tx.payment_status === "paid"
      ? '<span class="badge badge-success">پرداخت‌شده</span>'
      : tx.payment_status === "unpaid"
        ? '<span class="badge badge-warn">پرداخت‌نشده</span>'
        : '<span class="badge badge-muted">رایگان</span>';
    const revBadge = tx.review_status === "confirmed"
      ? '<span class="badge badge-success">قطعی</span>'
      : tx.review_status === "pending_review"
        ? '<span class="badge badge-warn">نیاز به تأیید</span>'
        : '<span class="badge badge-danger">ردشده</span>';
    const nextPay = tx.payment_status === "paid" ? "unpaid" : "paid";
    return `
      <tr>
        <td>${tx.id}</td>
        <td>${fmtDate(tx.created_at)}</td>
        <td dir="ltr">${tx.email}</td>
        <td><span class="badge badge-info">${tx.group_name}</span></td>
        <td>${tx.plan_name}</td>
        <td class="muted">${SOURCE_LABELS[tx.source] || tx.source}</td>
        <td><strong>${fmtMoney(tx.amount, tx.currency)}</strong></td>
        <td>${payBadge}</td>
        <td>${revBadge}</td>
        <td>
          <div class="btn-row">
            ${tx.payment_status !== "free" ? `<button class="btn btn-secondary btn-sm" onclick="togglePay(${tx.id}, '${nextPay}')">${nextPay === 'paid' ? 'تأیید پرداخت' : 'تغییر به بدهکار'}</button>` : ''}
            <button class="btn btn-secondary btn-sm" onclick="openChangePlanModal(${tx.id}, '${tx.email}', ${tx.plan_id || 'null'}, ${tx.delta_days || 30}, ${tx.target_total_gb || 0}, ${tx.amount || 0}, '${tx.payment_status}')">تغییر پلن</button>
            <button class="btn btn-danger btn-sm" onclick="deleteTransaction(${tx.id}, '${tx.email}')">حذف</button>
          </div>
        </td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="10" class="muted">تراکنشی با این فیلترها یافت نشد.</td></tr>`;

  document.getElementById("settlements-table-body").innerHTML = settlements.map((s) => `
    <tr>
      <td>${s.id}</td>
      <td>${fmtDate(s.settled_at)}</td>
      <td><strong>${s.group_name}</strong></td>
      <td class="text-success"><strong>${fmtMoney(s.amount, s.currency)}</strong></td>
      <td class="muted">${s.note || '—'}</td>
      <td><button class="btn btn-danger btn-sm" onclick="deleteSettlement(${s.id})">حذف</button></td>
    </tr>
  `).join("") || `<tr><td colspan="6" class="muted">هنوز تسویه‌حسابی ثبت نشده است.</td></tr>`;
}

window.togglePay = async function (txId, status) {
  try {
    await api(`/api/transactions/${txId}/payment-status`, {
      method: "PATCH",
      body: { payment_status: status },
    });
    toast(status === "paid" ? "پرداخت تأیید شد و به درآمد اضافه گردید." : "به بدهکار تغییر یافت و از درآمد کسر شد.");
    await Promise.all([loadTransactions(), loadDashboard()]);
  } catch (err) {
    toast(err.message, "error");
  }
};

window.openChangePlanModal = function (
  txId,
  email,
  currentPlanId = null,
  currentDays = 30,
  currentGb = 50,
  currentAmount = 0,
  currentPayment = "unpaid",
  reopenDrilldownBucket = ""
) {
  const planOptions = state.plans
    .filter((p) => p.is_active)
    .map((p) => {
      const grpTag = p.group_name ? ` [${p.group_name}]` : "";
      const sel = currentPlanId && Number(currentPlanId) === p.id ? "selected" : "";
      return `<option value="${p.id}" ${sel} data-days="${p.duration_days}" data-gb="${p.traffic_gb}" data-price="${p.price}">${p.name}${grpTag} — ${fmtMoney(p.price, p.currency)}</option>`;
    }).join("");

  showModal(`تغییر پلن فاکتور #${txId} (${email})`, `
    <form id="change-plan-form">
      <div class="form-group">
        <label>انتخاب پلن جدید</label>
        <select id="cp-plan">
          <option value="">— پلن دلخواه —</option>
          ${planOptions}
        </select>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label>مدت جدید (روز)</label>
          <input id="cp-days" type="number" min="0" value="${Math.round(currentDays || 30)}" required />
        </div>
        <div class="form-group">
          <label>حجم جدید (GB — صفر=نامحدود)</label>
          <input id="cp-gb" type="number" min="0" step="0.5" value="${currentGb || 0}" required />
        </div>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label>مبلغ جدید (${state.currency})</label>
          <input id="cp-price" type="number" min="0" value="${Math.round(currentAmount || 0)}" required />
        </div>
        <div class="form-group">
          <label>وضعیت پرداخت</label>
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
      <div class="form-group">
        <label>توضیحات (اختیاری)</label>
        <input id="cp-note" type="text" placeholder="در صورت خالی بودن، توضیح تغییر پلن خودکار ثبت می‌شود" />
      </div>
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
      await Promise.all([loadDashboard(), loadTransactions(), loadPending(), loadClients()]);
      if (reopenDrilldownBucket) {
        await openDrilldownModal(reopenDrilldownBucket);
      }
    } catch (err) {
      toast(err.message, "error");
    }
  });
};

window.deleteTransaction = async function (txId, email = "", reopenDrilldownBucket = "") {
  const label = email ? ` (${email})` : "";
  if (!window.confirm(`آیا از حذف فاکتور #${txId}${label} مطمئن هستید؟ این عملیات قابل بازگشت نیست.`)) {
    return;
  }
  try {
    await api(`/api/transactions/${txId}`, { method: "DELETE" });
    toast("فاکتور / تراکنش با موفقیت حذف شد.");
    await Promise.all([loadDashboard(), loadTransactions(), loadPending()]);
    if (reopenDrilldownBucket) {
      await openDrilldownModal(reopenDrilldownBucket);
    }
  } catch (err) {
    toast(err.message, "error");
  }
};

window.openSettlementModal = function (defaultGroup = "", defaultAmount = 0) {
  const opts = state.groups.map((g) => `<option value="${g.name}" ${g.name === defaultGroup ? "selected" : ""}>${g.name}</option>`).join("");
  showModal("ثبت تسویه‌حساب با گروه / نماینده", `
    <form id="settlement-form">
      <div class="form-group">
        <label>نام گروه / نماینده</label>
        <select id="st-group">${opts}<option value="Ungrouped">Ungrouped</option></select>
      </div>
      <div class="form-group">
        <label>مبلغ تسویه‌شده (${state.currency})</label>
        <input id="st-amount" type="number" min="1" value="${Math.round(defaultAmount || 0)}" required />
      </div>
      <div class="form-group">
        <label>توضیحات</label>
        <input id="st-note" type="text" placeholder="شماره پیگیری / تاریخ واریز" />
      </div>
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
    } catch (err) {
      toast(err.message, "error");
    }
  });
};

window.deleteSettlement = async function (id) {
  try {
    await api(`/api/transactions/settlements/${id}`, { method: "DELETE" });
    toast("رکورد تسویه حذف شد.");
    await Promise.all([loadDashboard(), loadTransactions()]);
  } catch (err) {
    toast(err.message, "error");
  }
};

function renderPlansAndGroupsTables() {
  document.getElementById("plans-table-body").innerHTML = state.plans.map((p) => `
    <tr>
      <td><strong>${p.name}</strong> ${!p.is_active ? '<span class="badge badge-muted">غیرفعال</span>' : ''}</td>
      <td>${p.group_name ? `<span class="badge badge-info">${p.group_name}</span>` : '<span class="badge badge-muted">عمومی</span>'}</td>
      <td>${p.duration_days} روز / ${p.traffic_gb || '∞'} GB</td>
      <td><strong>${fmtMoney(p.price, p.currency)}</strong></td>
      <td>
        <div class="btn-row">
          <button class="btn btn-secondary btn-sm" onclick="openEditPlanModal(${p.id})">ویرایش</button>
          <button class="btn btn-danger btn-sm" onclick="deletePlan(${p.id})">حذف</button>
        </div>
      </td>
    </tr>
  `).join("");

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
}

window.openEditPlanModal = function (planId) {
  const plan = state.plans.find((p) => p.id === planId);
  if (!plan) return;
  const gOpts = state.groups
    .map((g) => `<option value="${g.id}" ${plan.group_id === g.id ? "selected" : ""}>${g.name}</option>`)
    .join("");
  showModal(`ویرایش پلن: ${plan.name}`, `
    <form id="edit-plan-form">
      <div class="form-group"><label>نام پلن</label><input id="ep-name" value="${plan.name}" required /></div>
      <div class="form-row">
        <div class="form-group"><label>مدت (روز)</label><input id="ep-days" type="number" min="0" value="${plan.duration_days}" required /></div>
        <div class="form-group"><label>حجم (GB — صفر=نامحدود)</label><input id="ep-gb" type="number" min="0" step="0.5" value="${plan.traffic_gb}" required /></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label>قیمت (${plan.currency || state.currency})</label><input id="ep-price" type="number" min="0" value="${plan.price}" required /></div>
        <div class="form-group"><label>اختصاصی گروه</label><select id="ep-group"><option value="">عمومی (همه گروه‌ها)</option>${gOpts}</select></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label>تلورانس روز (Auto-Sync)</label><input id="ep-tol-days" type="number" min="0" max="30" value="${plan.tolerance_days}" /></div>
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
      toast("پلن با موفقیت ویرایش شد.");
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
        <div class="form-group"><label>الگو (Pattern)</label><input id="eg-pattern" value="${grp.pattern}" required /></div>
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
      toast("قانون گروه ویرایش و کاربران مجدداً دسته‌بندی شدند.");
      await Promise.all([loadPlansAndGroups(), loadDashboard()]);
    } catch (err) { toast(err.message, "error"); }
  });
};

window.deletePlan = async function (id) {
  try {
    await api(`/api/plans/${id}`, { method: "DELETE" });
    toast("پلن حذف شد.");
    await loadPlansAndGroups();
  } catch (err) { toast(err.message, "error"); }
};

window.deleteGroup = async function (id) {
  try {
    await api(`/api/groups/${id}`, { method: "DELETE" });
    toast("قانون گروه حذف شد.");
    await loadPlansAndGroups();
  } catch (err) { toast(err.message, "error"); }
};

async function loadSyncSettings() {
  const data = await api("/api/sync/status");
  const cfg = data.config;
  document.getElementById("cfg-xui-url").textContent = cfg.xui_base_url;
  document.getElementById("cfg-auth-mode").textContent = cfg.auth_mode;
  document.getElementById("cfg-sync-enabled").checked = cfg.sync_enabled;
  document.getElementById("cfg-sync-interval").value = cfg.sync_interval_seconds;
  document.getElementById("sidebar-mode-badge").textContent = cfg.xui_mock_mode ? "حالت آزمایشی (Mock)" : "متصل به 3x-ui";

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
  } catch (err) {
    toast(err.message, "error");
  }
}

// Event Listeners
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

document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const tab = btn.dataset.tab;
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    document.getElementById(`tab-${tab}`).classList.add("active");
    document.getElementById("page-title").textContent = TAB_TITLES[tab];

    if (tab === "dashboard") await loadDashboard();
    if (tab === "clients") await loadClients();
    if (tab === "pending") await loadPending();
    if (tab === "transactions") await loadTransactions();
    if (tab === "plans") await loadPlansAndGroups();
    if (tab === "settings") await loadSyncSettings();
  });
});

document.getElementById("modal-close").addEventListener("click", closeModal);
document.getElementById("modal-backdrop").addEventListener("click", (e) => {
  if (e.target.id === "modal-backdrop") closeModal();
});
document.getElementById("btn-logout").addEventListener("click", logout);

const runSyncNow = async () => {
  try {
    const log = await api("/api/sync/run", { method: "POST" });
    toast(`همگام‌سازی انجام شد (${log.clients_scanned} کاربر، ${log.events_detected} رویداد).`);
    await Promise.all([loadPlansAndGroups(), loadDashboard(), loadSyncSettings()]);
  } catch (err) { toast(err.message, "error"); }
};
document.getElementById("btn-quick-sync").addEventListener("click", runSyncNow);
document.getElementById("btn-run-sync-now").addEventListener("click", runSyncNow);

document.getElementById("btn-refresh-clients").addEventListener("click", loadClients);
document.getElementById("client-search").addEventListener("input", loadClients);
document.getElementById("client-group-filter").addEventListener("change", loadClients);
document.getElementById("client-status-filter").addEventListener("change", loadClients);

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
      <div class="form-group"><label>نام پلن</label><input id="np-name" placeholder="مثلاً ۱ ماهه ۶۰ گیگ" required /></div>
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
        <div class="form-group"><label>الگو (Pattern)</label><input id="ng-pattern" placeholder="مثلاً Storyo" required /></div>
      </div>
      <div class="form-row">
        <div class="form-group"><label>اولویت (عدد کمتر = اولویت بالاتر)</label><input id="ng-prio" type="number" value="50" required /></div>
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
      toast("قانون گروه ثبت و کاربران مجدداً دسته‌بندی شدند.");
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
      },
    });
    toast("تنظیمات همگام‌سازی ذخیره شد.");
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

initApp();
