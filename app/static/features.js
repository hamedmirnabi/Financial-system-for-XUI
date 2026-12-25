/* ==========================================================================
   WarpDrive v4.0 — Advanced Accounting, Wallets, Discounts, Referrals,
   Audit Log, Abuse Monitor, Auto Backup, Telegram Alerts & Multi-Node UI
   ========================================================================== */

function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function isSuperAdmin() {
  return Boolean(state && state.user && state.user.role === "admin");
}

function openModal(title, html, wide = false) {
  return showModal(title, html, wide);
}

const EXPENSE_CAT_LABELS = {
  server: "سرور خارج",
  iran_relay: "سرور ایران / تانل",
  domain: "دامنه و SSL",
  ads: "تبلیغات",
  other: "سایر",
};

const CYCLE_LABELS = {
  monthly: "ماهانه",
  one_time: "یک‌باره",
};

// --- 1. Dashboard Extensions (Net Profit, Retention, Top Plans) ---
window.renderDashboardExtensions = function renderDashboardExtensions(data) {
  const k = data.kpis || {};
  const netEl = document.getElementById("kpi-net-profit");
  const expSub = document.getElementById("kpi-expenses-sub");
  if (netEl) {
    netEl.textContent = fmtMoney(k.net_profit_month || 0);
    netEl.className = `kpi-value num ${(k.net_profit_month || 0) >= 0 ? "text-success" : "text-danger"}`;
  }
  if (expSub) {
    const costGb = k.cost_per_gb_sold > 0 ? ` | هزینه هر GB: ${fmtMoney(k.cost_per_gb_sold)}` : "";
    expSub.textContent = `هزینه ماه: ${fmtMoney(k.this_month_expenses || 0)}${costGb}`;
  }

  const retEl = document.getElementById("kpi-retention");
  const retSub = document.getElementById("kpi-retention-sub");
  if (retEl) {
    retEl.textContent = `${fmtNum(k.retention_rate_pct || 0)}٪`;
  }
  if (retSub) {
    retSub.textContent = `${fmtNum(k.retained_buyers || 0)} از ${fmtNum(k.unique_buyers || 0)} مشتری تمدید کرده‌اند`;
  }

  const tpBody = document.getElementById("top-plans-body");
  if (tpBody) {
    const plans = data.top_plans || [];
    if (!plans.length) {
      tpBody.innerHTML = `<tr><td colspan="3" class="muted" style="text-align:center">هنوز فروشی ثبت نشده است.</td></tr>`;
    } else {
      tpBody.innerHTML = plans
        .map(
          (p) => `<tr>
            <td><strong>${esc(p.plan_name)}</strong></td>
            <td class="num">${fmtNum(p.count)}</td>
            <td class="num text-success"><strong>${fmtMoney(p.revenue)}</strong></td>
          </tr>`
        )
        .join("");
    }
  }
};

// --- 2. Finance Tab (Expenses, Profit Summary, Discounts, Referrals) ---
window.loadFinanceTab = async function loadFinanceTab() {
  if (!isSuperAdmin()) return;
  try {
    const [summary, expenses, discounts, referrals] = await Promise.all([
      api("/api/finance/profit-summary?days=30"),
      api("/api/finance/expenses"),
      api("/api/finance/discounts"),
      api("/api/finance/referrals"),
    ]);

    document.getElementById("fin-revenue").textContent = fmtMoney(summary.revenue || 0);
    document.getElementById("fin-expenses").textContent = fmtMoney(summary.expenses || 0);
    const npEl = document.getElementById("fin-net-profit");
    npEl.textContent = fmtMoney(summary.net_profit || 0);
    npEl.className = `kpi-value num ${(summary.net_profit || 0) >= 0 ? "text-success" : "text-danger"}`;
    document.getElementById("fin-margin-sub").textContent = `حاشیه سود: ${fmtNum(summary.profit_margin_pct || 0)}٪`;
    document.getElementById("fin-cost-per-gb").textContent =
      `حجم فروخته‌شده ۳۰ روزه: ${fmtNum(summary.gb_sold || 0)} GB | هزینه هر GB: ${fmtMoney(summary.cost_per_gb || 0)} | درآمد هر GB: ${fmtMoney(summary.revenue_per_gb || 0)}`;

    const expBody = document.getElementById("expenses-table-body");
    expBody.innerHTML = expenses.length
      ? expenses
          .map(
            (e) => `<tr>
              <td><strong>${esc(e.title)}</strong></td>
              <td><span class="badge badge-muted">${esc(EXPENSE_CAT_LABELS[e.category] || e.category)}</span></td>
              <td>${esc(CYCLE_LABELS[e.billing_cycle] || e.billing_cycle)}</td>
              <td class="num text-warn"><strong>${fmtMoney(e.amount)}</strong></td>
              <td>${fmtDate(e.incurred_at)}</td>
              <td class="muted">${esc(e.note || "—")}</td>
              <td><button class="btn btn-danger btn-sm" onclick="deleteExpenseItem(${e.id})">حذف</button></td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="7" class="muted" style="text-align:center">هنوز هزینه‌ای ثبت نشده است.</td></tr>`;

    const dcBody = document.getElementById("discounts-table-body");
    dcBody.innerHTML = discounts.length
      ? discounts
          .map(
            (d) => `<tr>
              <td><code dir="ltr"><strong>${esc(d.code)}</strong></code></td>
              <td class="num">${d.discount_type === "percent" ? `${fmtNum(d.value)}٪` : fmtMoney(d.value)}</td>
              <td class="num">${fmtNum(d.used_count)} / ${d.max_uses > 0 ? fmtNum(d.max_uses) : "∞"}</td>
              <td>${esc(d.group_name || "همه")}</td>
              <td>${d.is_active ? `<span class="badge badge-success">فعال</span>` : `<span class="badge badge-muted">غیرفعال</span>`}</td>
              <td><button class="btn btn-danger btn-sm" onclick="deleteDiscountItem(${d.id})">حذف</button></td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="muted" style="text-align:center">کد تخفیفی تعریف نشده است.</td></tr>`;

    const refBody = document.getElementById("referrals-table-body");
    refBody.innerHTML = referrals.length
      ? referrals
          .map(
            (r) => `<tr>
              <td><strong>${esc(r.referrer_email)}</strong></td>
              <td>${esc(r.referee_email)}</td>
              <td class="num">+${fmtNum(r.reward_days)} روز / +${fmtNum(r.reward_gb)} GB</td>
              <td>${r.applied ? `<span class="badge badge-success">اعمال‌شده</span>` : `<span class="badge badge-warn">در انتظار</span>`}</td>
              <td>${fmtDate(r.created_at)}</td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="5" class="muted" style="text-align:center">هنوز معرفی مشتری ثبت نشده است.</td></tr>`;
  } catch (err) {
    toast(err.message, "error");
  }
};

window.deleteExpenseItem = async function deleteExpenseItem(id) {
  if (!confirm("این هزینه حذف شود؟")) return;
  try {
    await api(`/api/finance/expenses/${id}`, { method: "DELETE" });
    toast("هزینه حذف شد.");
    loadFinanceTab();
  } catch (err) {
    toast(err.message, "error");
  }
};

window.deleteDiscountItem = async function deleteDiscountItem(id) {
  if (!confirm("این کد تخفیف حذف شود؟")) return;
  try {
    await api(`/api/finance/discounts/${id}`, { method: "DELETE" });
    toast("کد تخفیف حذف شد.");
    loadFinanceTab();
  } catch (err) {
    toast(err.message, "error");
  }
};

document.getElementById("btn-new-expense")?.addEventListener("click", () => {
  openModal(
    "ثبت هزینه جدید",
    `<form id="expense-form">
      <div class="form-group">
        <label>عنوان هزینه (مثلاً سرور هتزنر آلمان)</label>
        <input id="exp-title" type="text" required placeholder="سرور هتزنر هلند" />
      </div>
      <div class="form-row">
        <div class="form-group">
          <label>دسته‌بندی</label>
          <select id="exp-cat">
            <option value="server">سرور خارج</option>
            <option value="iran_relay">سرور ایران / تانل</option>
            <option value="domain">دامنه و SSL</option>
            <option value="ads">تبلیغات</option>
            <option value="other">سایر</option>
          </select>
        </div>
        <div class="form-group">
          <label>دوره تکرار</label>
          <select id="exp-cycle">
            <option value="monthly">ماهانه (تکرارشونده)</option>
            <option value="one_time">یک‌باره</option>
          </select>
        </div>
      </div>
      <div class="form-group">
        <label>مبلغ (${esc(state.currency)})</label>
        <input id="exp-amount" type="number" min="1" required placeholder="2500000" />
      </div>
      <div class="form-group">
        <label>توضیحات</label>
        <input id="exp-note" type="text" placeholder="اختیاری" />
      </div>
      <button type="submit" class="btn btn-primary btn-full">ثبت هزینه</button>
    </form>`
  );
  document.getElementById("expense-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/finance/expenses", {
        method: "POST",
        body: {
          title: document.getElementById("exp-title").value.trim(),
          category: document.getElementById("exp-cat").value,
          billing_cycle: document.getElementById("exp-cycle").value,
          amount: Number(document.getElementById("exp-amount").value),
          currency: state.currency,
          note: document.getElementById("exp-note").value.trim(),
        },
      });
      closeModal();
      toast("هزینه با موفقیت ثبت شد.");
      loadFinanceTab();
    } catch (err) {
      toast(err.message, "error");
    }
  });
});

document.getElementById("btn-new-discount")?.addEventListener("click", () => {
  const groupOpts = `<option value="">همه گروه‌ها</option>` + (state.groups || []).map((g) => `<option value="${esc(g.name)}">${esc(g.name)}</option>`).join("");
  openModal(
    "ساخت کد تخفیف جدید",
    `<form id="discount-form">
      <div class="form-row">
        <div class="form-group">
          <label>کد تخفیف (لاتین)</label>
          <input id="dc-code" type="text" dir="ltr" required placeholder="NOWRUZ20" />
        </div>
        <div class="form-group">
          <label>نوع تخفیف</label>
          <select id="dc-type">
            <option value="percent">درصدی (٪)</option>
            <option value="fixed">مبلغ ثابت (${esc(state.currency)})</option>
          </select>
        </div>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label>مقدار تخفیف</label>
          <input id="dc-value" type="number" min="1" required placeholder="20" />
        </div>
        <div class="form-group">
          <label>سقف تعداد استفاده (۰ = نامحدود)</label>
          <input id="dc-max" type="number" min="0" value="0" />
        </div>
      </div>
      <div class="form-group">
        <label>محدود به گروه (اختیاری)</label>
        <select id="dc-group">${groupOpts}</select>
      </div>
      <button type="submit" class="btn btn-primary btn-full">ذخیره کد تخفیف</button>
    </form>`
  );
  document.getElementById("discount-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/finance/discounts", {
        method: "POST",
        body: {
          code: document.getElementById("dc-code").value.trim(),
          discount_type: document.getElementById("dc-type").value,
          value: Number(document.getElementById("dc-value").value),
          max_uses: Number(document.getElementById("dc-max").value || 0),
          group_name: document.getElementById("dc-group").value || null,
          is_active: true,
        },
      });
      closeModal();
      toast("کد تخفیف ساخته شد.");
      loadFinanceTab();
    } catch (err) {
      toast(err.message, "error");
    }
  });
});

// --- 3. Reseller Wallets Table (in #tab-users) ---
window.loadWalletsTable = async function loadWalletsTable() {
  const body = document.getElementById("wallets-table-body");
  if (!body || !isSuperAdmin()) return;
  try {
    const rows = await api("/api/finance/wallets");
    if (!rows.length) {
      body.innerHTML = `<tr><td colspan="6" class="muted" style="text-align:center">نماینده‌ای ثبت نشده است.</td></tr>`;
      return;
    }
    body.innerHTML = rows
      .map(
        (w) => `<tr>
          <td><strong>${esc(w.username)}</strong></td>
          <td><span class="badge badge-info">${esc(w.allowed_group || "—")}</span></td>
          <td>${w.wallet_enabled ? `<span class="badge badge-success">فعال (کسر خودکار)</span>` : `<span class="badge badge-muted">غیرفعال</span>`}</td>
          <td class="num ${w.wallet_balance >= 0 ? "text-success" : "text-danger"}"><strong>${fmtMoney(w.wallet_balance)}</strong></td>
          <td class="num">${fmtMoney(w.credit_limit)}</td>
          <td>
            <div class="btn-row">
              <button class="btn btn-primary btn-sm" onclick="openWalletTopupModal(${w.user_id}, '${esc(w.username)}', ${w.wallet_enabled}, ${w.credit_limit})">شارژ / تنظیم</button>
              <button class="btn btn-secondary btn-sm" onclick="openWalletLedgerModal(${w.user_id}, '${esc(w.username)}')">گردش حساب</button>
            </div>
          </td>
        </tr>`
      )
      .join("");
  } catch (err) {
    toast(err.message, "error");
  }
};

window.openWalletTopupModal = function openWalletTopupModal(userId, username, enabled, creditLimit) {
  openModal(
    `شارژ و تنظیم کیف پول — ${username}`,
    `<form id="wallet-topup-form">
      <div class="form-row">
        <div class="form-group">
          <label>نوع عملیات</label>
          <select id="wt-type">
            <option value="topup">شارژ (افزایش موجودی +)</option>
            <option value="charge">کسر دستی (-)</option>
            <option value="refund">بازگشت وجه (+)</option>
          </select>
        </div>
        <div class="form-group">
          <label>مبلغ (${esc(state.currency)})</label>
          <input id="wt-amount" type="number" min="1" required placeholder="1000000" />
        </div>
      </div>
      <div class="form-group">
        <label>سقف اعتبار / نسیه مجاز (${esc(state.currency)})</label>
        <input id="wt-credit" type="number" min="0" value="${Number(creditLimit || 0)}" />
      </div>
      <div class="form-group">
        <label class="checkbox-row">
          <input id="wt-enabled" type="checkbox" ${enabled ? "checked" : ""} />
          <span>فعال بودن کسر خودکار از کیف پول هنگام ساخت و تمدید</span>
        </label>
      </div>
      <div class="form-group">
        <label>توضیحات</label>
        <input id="wt-note" type="text" placeholder="واریز کارت به کارت..." />
      </div>
      <button type="submit" class="btn btn-primary btn-full">ثبت در کیف پول</button>
    </form>`
  );
  document.getElementById("wallet-topup-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api(`/api/finance/wallets/${userId}/topup`, {
        method: "POST",
        body: {
          tx_type: document.getElementById("wt-type").value,
          amount: Number(document.getElementById("wt-amount").value),
          credit_limit: Number(document.getElementById("wt-credit").value || 0),
          enable_wallet: document.getElementById("wt-enabled").checked,
          note: document.getElementById("wt-note").value.trim(),
        },
      });
      closeModal();
      toast("کیف پول نماینده به‌روزرسانی شد.");
      loadWalletsTable();
    } catch (err) {
      toast(err.message, "error");
    }
  });
};

window.openWalletLedgerModal = async function openWalletLedgerModal(userId, username) {
  try {
    const rows = await api(`/api/finance/wallets/${userId}/ledger`);
    const html = rows.length
      ? `<div class="table-wrap"><table><thead><tr><th>تاریخ</th><th>نوع</th><th>مبلغ</th><th>مانده پس از عملیات</th><th>توضیح</th></tr></thead><tbody>` +
        rows
          .map(
            (r) => `<tr>
              <td>${fmtDate(r.created_at)}</td>
              <td><span class="badge ${r.amount >= 0 ? "badge-success" : "badge-warn"}">${esc(r.tx_type)}</span></td>
              <td class="num ${r.amount >= 0 ? "text-success" : "text-danger"}">${r.amount >= 0 ? "+" : ""}${fmtMoney(r.amount)}</td>
              <td class="num"><strong>${fmtMoney(r.balance_after)}</strong></td>
              <td class="muted">${esc(r.note)}</td>
            </tr>`
          )
          .join("") +
        `</tbody></table></div>`
      : `<p class="muted">هنوز گردشی برای این کیف پول ثبت نشده است.</p>`;
    openModal(`گردش کیف پول — ${username}`, html, true);
  } catch (err) {
    toast(err.message, "error");
  }
};

// --- 4. Monitoring & Audit Log Tab ---
window.loadMonitoringTab = async function loadMonitoringTab() {
  if (!isSuperAdmin()) return;
  try {
    const search = (document.getElementById("audit-search")?.value || "").trim();
    const [abuse, logs] = await Promise.all([
      api("/api/monitoring/abuse"),
      api(`/api/audit-logs?limit=120${search ? `&search=${encodeURIComponent(search)}` : ""}`),
    ]);

    document.getElementById("abuse-threshold-summary").textContent =
      `تاریخ ${abuse.date} — آستانه هشدار: مصرف روزانه ≥ ${abuse.daily_gb_threshold} GB یا IP ≥ ${abuse.max_ips_threshold} | موارد مشکوک: ${fmtNum(abuse.flagged_count)}`;

    const list = abuse.flagged.length ? abuse.flagged : abuse.top_consumers;
    const abBody = document.getElementById("abuse-table-body");
    abBody.innerHTML = list.length
      ? list
          .map(
            (u) => `<tr>
              <td><strong>${esc(u.email)}</strong></td>
              <td><span class="badge badge-info">${esc(u.group_name)}</span></td>
              <td class="num">${fmtNum(u.daily_gb)} GB</td>
              <td class="num">${fmtNum(u.distinct_ips_count)}</td>
              <td>${u.flagged ? `<span class="badge badge-danger">${esc(u.reasons.join(" | "))}</span>` : `<span class="badge badge-muted">عادی</span>`}</td>
              <td>${u.enable ? `<span class="badge badge-success">فعال</span>` : `<span class="badge badge-danger">غیرفعال</span>`}</td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="muted" style="text-align:center">امروز داده مصرف یا مورد مشکوکی ثبت نشده است.</td></tr>`;

    const logBody = document.getElementById("audit-logs-body");
    logBody.innerHTML = logs.length
      ? logs
          .map(
            (l) => `<tr>
              <td>${fmtDate(l.created_at)}</td>
              <td><strong>${esc(l.actor_username)}</strong> <span class="muted">(${esc(l.actor_role)})</span></td>
              <td><span class="badge badge-muted">${esc(l.action)}</span></td>
              <td dir="ltr">${esc(l.target_id || "—")}</td>
              <td>${esc(l.summary)}</td>
              <td class="muted" dir="ltr">${esc(l.ip_address || "—")}</td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="muted" style="text-align:center">لاگی یافت نشد.</td></tr>`;
  } catch (err) {
    toast(err.message, "error");
  }
};

document.getElementById("btn-refresh-abuse")?.addEventListener("click", () => loadMonitoringTab());
document.getElementById("btn-audit-search")?.addEventListener("click", () => loadMonitoringTab());

// --- 5. Multi-Node, Telegram Automation & Backups (in #tab-settings) ---
window.loadSettingsExtensions = async function loadSettingsExtensions() {
  if (!isSuperAdmin()) return;
  try {
    const [nodes, autoCfg, backups] = await Promise.all([
      api("/api/nodes"),
      api("/api/settings/automation"),
      api("/api/backups"),
    ]);

    state.nodes = nodes;
    const nBody = document.getElementById("nodes-table-body");
    if (nBody) {
      nBody.innerHTML = nodes
        .map(
          (n) => `<tr>
            <td><strong>${esc(n.name)}</strong> ${n.is_default ? `<span class="badge badge-info">پیش‌فرض</span>` : ""}</td>
            <td dir="ltr">${esc(n.base_url)}</td>
            <td>${n.last_status === "online" ? `<span class="badge badge-success">آنلاین</span>` : n.last_status === "offline" ? `<span class="badge badge-danger">آفلاین</span>` : `<span class="badge badge-muted">بررسی‌نشده</span>`}</td>
            <td class="num">${fmtNum(n.last_client_count)}</td>
            <td class="num" dir="ltr">${n.last_cpu_percent}% / ${n.last_mem_percent}%</td>
            <td>
              <div class="btn-row">
                <button class="btn btn-secondary btn-sm" onclick="checkNodeHealthItem(${n.id})">تست و بار</button>
                ${!n.is_default ? `<button class="btn btn-danger btn-sm" onclick="deleteNodeItem(${n.id})">حذف</button>` : ""}
              </div>
            </td>
          </tr>`
        )
        .join("");
    }

    document.getElementById("cfg-tg-token").value = autoCfg.tg_bot_token || "";
    document.getElementById("cfg-tg-admin-chat").value = autoCfg.tg_admin_chat_id || "";
    document.getElementById("cfg-tg-backup-chat").value = autoCfg.tg_backup_chat_id || "";
    if (document.getElementById("cfg-tg-proxy")) {
      document.getElementById("cfg-tg-proxy").value = autoCfg.tg_proxy_url || "";
    }
    document.getElementById("cfg-portal-base-url").value = autoCfg.portal_base_url || "";
    document.getElementById("cfg-abuse-gb").value = autoCfg.abuse_daily_gb_threshold || 15;
    document.getElementById("cfg-abuse-ips").value = autoCfg.abuse_max_ips_threshold || 3;
    document.getElementById("cfg-tg-alerts-enabled").checked = !!autoCfg.tg_alerts_enabled;
    document.getElementById("cfg-tg-welcome-enabled").checked = !!autoCfg.tg_welcome_enabled;
    document.getElementById("cfg-auto-backup-enabled").checked = !!autoCfg.auto_backup_enabled;
    document.getElementById("cfg-auto-backup-hours").value = autoCfg.auto_backup_interval_hours || 24;

    if (document.getElementById("cfg-bot-card-number")) {
      document.getElementById("cfg-bot-card-number").value = autoCfg.bot_card_number || "";
      document.getElementById("cfg-bot-card-holder").value = autoCfg.bot_card_holder || "";
      document.getElementById("cfg-bot-sales-group").value = autoCfg.bot_sales_group || "BotSales";
      document.getElementById("cfg-bot-inbounds").value = autoCfg.bot_default_inbound_ids || "";
      document.getElementById("cfg-bot-support").value = autoCfg.bot_support_username || "";
      document.getElementById("cfg-bot-force-join").value = autoCfg.bot_force_join_channel || "";
      document.getElementById("cfg-tg-extra-admins").value = autoCfg.tg_extra_admin_ids || "";
      document.getElementById("cfg-bot-test-days").value = autoCfg.bot_test_days ?? 1;
      document.getElementById("cfg-bot-test-gb").value = autoCfg.bot_test_gb ?? 0.5;
      document.getElementById("cfg-bot-enabled").checked = autoCfg.bot_enabled !== false;
      document.getElementById("cfg-bot-test-enabled").checked = !!autoCfg.bot_test_enabled;
    }
    if (typeof window.loadBotStorePlans === "function") {
      window.loadBotStorePlans();
    }

    const bBody = document.getElementById("backups-table-body");
    if (bBody) {
      const files = backups.files || [];
      bBody.innerHTML = files.length
        ? files
            .slice(0, 8)
            .map(
              (f) => `<tr>
                <td dir="ltr">${esc(f.filename)}</td>
                <td class="num">${(f.size_bytes / 1024).toFixed(1)} KB</td>
                <td style="display:flex;gap:6px;flex-wrap:wrap;">
                  <button class="btn btn-secondary btn-sm" onclick="downloadBackupFile('${esc(f.filename)}')">دانلود</button>
                  <button class="btn btn-danger btn-sm" onclick="restoreLocalBackupFile('${esc(f.filename)}')">بازیابی</button>
                </td>
              </tr>`
            )
            .join("")
        : `<tr><td colspan="3" class="muted" style="text-align:center">هنوز بکاپی ساخته نشده است.</td></tr>`;
    }
  } catch (err) {
    toast(err.message, "error");
  }
};

window.checkNodeHealthItem = async function checkNodeHealthItem(id) {
  try {
    await api(`/api/nodes/${id}/check`, { method: "POST" });
    toast("وضعیت و بار سرور بررسی شد.");
    loadSettingsExtensions();
  } catch (err) {
    toast(err.message, "error");
  }
};

window.deleteNodeItem = async function deleteNodeItem(id) {
  if (!confirm("این سرور حذف شود؟")) return;
  try {
    await api(`/api/nodes/${id}`, { method: "DELETE" });
    toast("سرور حذف شد.");
    loadSettingsExtensions();
  } catch (err) {
    toast(err.message, "error");
  }
};

window.downloadBackupFile = async function downloadBackupFile(filename) {
  try {
    const res = await fetch(`/api/backups/download/${encodeURIComponent(filename)}`, {
      headers: { Authorization: `Bearer ${state.token}` },
    });
    if (!res.ok) throw new Error("خطا در دانلود بکاپ");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (err) {
    toast(err.message, "error");
  }
};

document.getElementById("btn-save-automation")?.addEventListener("click", async () => {
  try {
    await api("/api/settings/automation", {
      method: "PUT",
      body: {
        tg_bot_token: document.getElementById("cfg-tg-token").value.trim(),
        tg_admin_chat_id: document.getElementById("cfg-tg-admin-chat").value.trim(),
        tg_backup_chat_id: document.getElementById("cfg-tg-backup-chat").value.trim(),
        tg_proxy_url: (document.getElementById("cfg-tg-proxy")?.value || "").trim(),
        portal_base_url: document.getElementById("cfg-portal-base-url").value.trim(),
        abuse_daily_gb_threshold: Number(document.getElementById("cfg-abuse-gb").value || 15),
        abuse_max_ips_threshold: Number(document.getElementById("cfg-abuse-ips").value || 3),
        tg_alerts_enabled: document.getElementById("cfg-tg-alerts-enabled").checked,
        tg_welcome_enabled: document.getElementById("cfg-tg-welcome-enabled").checked,
        auto_backup_enabled: document.getElementById("cfg-auto-backup-enabled").checked,
        auto_backup_interval_hours: Number(document.getElementById("cfg-auto-backup-hours").value || 24),
      },
    });
    toast("تنظیمات اعلان‌ها و بکاپ ذخیره شد.");
    loadSettingsExtensions();
  } catch (err) {
    toast(err.message, "error");
  }
});

document.getElementById("btn-save-bot-store")?.addEventListener("click", async () => {
  try {
    await api("/api/settings/automation", {
      method: "PUT",
      body: {
        bot_card_number: (document.getElementById("cfg-bot-card-number")?.value || "").trim(),
        bot_card_holder: (document.getElementById("cfg-bot-card-holder")?.value || "").trim(),
        bot_sales_group: (document.getElementById("cfg-bot-sales-group")?.value || "BotSales").trim(),
        bot_default_inbound_ids: (document.getElementById("cfg-bot-inbounds")?.value || "").trim(),
        bot_support_username: (document.getElementById("cfg-bot-support")?.value || "").trim(),
        bot_force_join_channel: (document.getElementById("cfg-bot-force-join")?.value || "").trim(),
        tg_extra_admin_ids: (document.getElementById("cfg-tg-extra-admins")?.value || "").trim(),
        bot_test_days: Number(document.getElementById("cfg-bot-test-days")?.value || 1),
        bot_test_gb: Number(document.getElementById("cfg-bot-test-gb")?.value || 0.5),
        bot_enabled: !!document.getElementById("cfg-bot-enabled")?.checked,
        bot_test_enabled: !!document.getElementById("cfg-bot-test-enabled")?.checked,
      },
    });
    toast("تنظیمات فروشگاه و مدیریت ربات تلگرام ذخیره شد.");
    loadSettingsExtensions();
  } catch (err) {
    toast(err.message, "error");
  }
});

const BOT_PLAN_CAT_LABELS = {
  unlimited: "♾️ نامحدود",
  "1m": "📅 یک ماهه",
  "2m": "📅 دو ماهه",
  "3m": "📅 سه ماهه",
  "6m": "📅 شش ماهه",
  "1y": "📅 یک ساله",
};

window.loadBotLocations = async function loadBotLocations() {
  const tbody = document.getElementById("bot-locations-table-body");
  if (!tbody) return;
  try {
    const res = await api("/api/bot/locations");
    const locs = res.locations || [];
    const suggestions = res.sample_email_suggestions || [];

    const dl = document.getElementById("sample-email-datalist");
    if (dl) {
      dl.innerHTML = suggestions.map((em) => `<option value="${esc(em)}"></option>`).join("");
    }

    const locSelect = document.getElementById("bot-plan-location");
    if (locSelect) {
      const prev = locSelect.value || "0";
      locSelect.innerHTML =
        `<option value="0">🌐 همه کشورها</option>` +
        locs.map((l) => `<option value="${l.id}">${esc(l.display_name)}</option>`).join("");
      locSelect.value = prev;
    }

    const fmtCell = (sample, ids, metaMode) => {
      const inbs = metaMode?.inbounds || [];
      const inbText = inbs.length
        ? inbs.map((i) => `#${i.id} ${esc(i.remark)}`).join("، ")
        : (ids && ids.length ? ids.map((i) => `#${i}`).join("، ") : "—");
      const sampleBadge = sample
        ? `<code dir="ltr">${esc(sample)}</code>`
        : `<span class="muted">خودکار / تنظیم‌نشده</span>`;
      return `<div style="display:flex;flex-direction:column;gap:2px;">${sampleBadge}<small class="muted">${inbText}</small></div>`;
    };

    tbody.innerHTML = locs.length
      ? locs
          .map(
            (l) => `<tr>
              <td><strong>${esc(l.display_name)}</strong><br/><small class="muted">نود #${l.node_id || "خودکار"}</small></td>
              <td>${fmtCell(l.sample_social_email, l.social_inbound_ids, l.resolved_meta?.social)}</td>
              <td>${fmtCell(l.sample_ai_email, l.ai_inbound_ids, l.resolved_meta?.ai)}</td>
              <td>${fmtCell(l.sample_both_email, l.both_inbound_ids, l.resolved_meta?.both)}</td>
              <td><span class="badge ${l.is_active ? "badge-success" : "badge-muted"}">${l.is_active ? "فعال" : "غیرفعال"}</span></td>
              <td style="display:flex;gap:6px;flex-wrap:wrap;">
                <button class="btn btn-secondary btn-sm" onclick="syncBotLocation(${l.id})">🔄 رفرش الگو</button>
                <button class="btn btn-secondary btn-sm" onclick="toggleBotLocation(${l.id})">${l.is_active ? "غیرفعال" : "فعال"}</button>
                <button class="btn btn-danger btn-sm" onclick="deleteBotLocation(${l.id})">حذف</button>
              </td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="muted" style="text-align:center">هنوز کشوری تعریف نشده است. اولین کشور (مثلاً آمریکا یا هلند) را اضافه کنید.</td></tr>`;
    if (typeof window.applyMobileCardLabels === "function") window.applyMobileCardLabels();
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="muted" style="text-align:center">${esc(err.message)}</td></tr>`;
  }
};

window.syncBotLocation = async function syncBotLocation(id) {
  try {
    await api(`/api/bot/locations/${id}/sync`, { method: "POST" });
    toast("الگوی اینباندها از کاربران نمونه 3x-ui بروزرسانی شد.");
    loadBotLocations();
  } catch (err) {
    toast(err.message, "error");
  }
};

window.toggleBotLocation = async function toggleBotLocation(id) {
  try {
    await api(`/api/bot/locations/${id}/toggle`, { method: "PATCH" });
    toast("وضعیت کشور تغییر کرد.");
    loadBotLocations();
  } catch (err) {
    toast(err.message, "error");
  }
};

window.deleteBotLocation = async function deleteBotLocation(id) {
  if (!confirm("این کشور از فروشگاه حذف شود؟")) return;
  try {
    await api(`/api/bot/locations/${id}`, { method: "DELETE" });
    toast("کشور حذف شد.");
    loadBotLocations();
    loadBotStorePlans();
  } catch (err) {
    toast(err.message, "error");
  }
};

document.getElementById("btn-add-bot-loc")?.addEventListener("click", async (e) => {
  const nameEl = document.getElementById("bot-loc-name");
  const name = (nameEl?.value || "").trim();
  if (!name) {
    toast("لطفاً نام کشور را وارد کنید.", "error");
    return;
  }
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    await api("/api/bot/locations", {
      method: "POST",
      body: {
        name,
        flag: (document.getElementById("bot-loc-flag")?.value || "").trim(),
        sample_social_email: (document.getElementById("bot-loc-social")?.value || "").trim(),
        sample_ai_email: (document.getElementById("bot-loc-ai")?.value || "").trim(),
        sample_both_email: (document.getElementById("bot-loc-both")?.value || "").trim(),
      },
    });
    if (nameEl) nameEl.value = "";
    ["bot-loc-flag", "bot-loc-social", "bot-loc-ai", "bot-loc-both"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.value = "";
    });
    toast("کشور ثبت شد و اینباندها از کاربران نمونه خوانده شد.");
    loadBotLocations();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
  }
});

window.loadBotStorePlans = async function loadBotStorePlans() {
  const tbody = document.getElementById("bot-plans-table-body");
  if (!tbody) return;
  loadBotLocations();
  try {
    const res = await api("/api/bot/plans");
    const lbl = document.getElementById("bot-plans-group-label");
    if (lbl && res.group_name) lbl.textContent = res.group_name;
    const plans = res.plans || [];
    tbody.innerHTML = plans.length
      ? plans
          .map(
            (p) => `<tr>
              <td><strong>${esc(p.name)}</strong></td>
              <td><span class="badge badge-info">${esc(p.service_mode_label || p.group_name || "—")}</span></td>
              <td><span class="badge badge-secondary">${esc(p.location_name || "همه کشورها")}</span></td>
              <td><span class="badge badge-secondary">${BOT_PLAN_CAT_LABELS[p.category] || esc(p.category || "—")}</span></td>
              <td class="num">${Number(p.duration_days || 0).toLocaleString("fa-IR")} روز / ${Number(p.traffic_gb || 0) > 0 ? `${Number(p.traffic_gb).toLocaleString("fa-IR")} GB` : "نامحدود"}</td>
              <td class="num">${Number(p.price || 0).toLocaleString("fa-IR")} ${esc(p.currency || "تومان")}</td>
              <td><span class="badge ${p.is_active ? "badge-success" : "badge-muted"}">${p.is_active ? "فعال" : "غیرفعال"}</span></td>
              <td style="display:flex;gap:6px;flex-wrap:wrap;">
                <button class="btn btn-secondary btn-sm" onclick="toggleBotStorePlan(${p.id})">${p.is_active ? "غیرفعال" : "فعال"}</button>
                <button class="btn btn-danger btn-sm" onclick="deleteBotStorePlan(${p.id})">حذف</button>
              </td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="8" class="muted" style="text-align:center">هنوز پلنی برای فروشگاه ربات تعریف نشده است.</td></tr>`;
    if (typeof window.applyMobileCardLabels === "function") window.applyMobileCardLabels();
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="8" class="muted" style="text-align:center">${esc(err.message)}</td></tr>`;
  }
};

window.toggleBotStorePlan = async function toggleBotStorePlan(id) {
  try {
    await api(`/api/bot/plans/${id}/toggle`, { method: "PATCH" });
    toast("وضعیت پلن فروشگاه ربات تغییر کرد.");
    loadBotStorePlans();
  } catch (err) {
    toast(err.message, "error");
  }
};

window.deleteBotStorePlan = async function deleteBotStorePlan(id) {
  if (!confirm("این پلن از فروشگاه ربات حذف شود؟")) return;
  try {
    await api(`/api/bot/plans/${id}`, { method: "DELETE" });
    toast("پلن فروشگاه ربات حذف شد.");
    loadBotStorePlans();
  } catch (err) {
    toast(err.message, "error");
  }
};

document.getElementById("btn-add-bot-plan")?.addEventListener("click", async () => {
  const nameEl = document.getElementById("bot-plan-name");
  const name = (nameEl?.value || "").trim();
  if (!name) {
    toast("لطفاً نام پلن را وارد کنید.", "error");
    return;
  }
  try {
    const locVal = Number(document.getElementById("bot-plan-location")?.value || 0);
    await api("/api/bot/plans", {
      method: "POST",
      body: {
        name,
        service_mode: document.getElementById("bot-plan-mode")?.value || "both",
        location_id: locVal > 0 ? locVal : null,
        category: document.getElementById("bot-plan-category")?.value || "",
        duration_days: Number(document.getElementById("bot-plan-days")?.value || 30),
        traffic_gb: Number(document.getElementById("bot-plan-gb")?.value || 0),
        price: Number(document.getElementById("bot-plan-price")?.value || 0),
      },
    });
    if (nameEl) nameEl.value = "";
    toast("پلن جدید به فروشگاه اضافه شد.");
    loadBotStorePlans();
  } catch (err) {
    toast(err.message, "error");
  }
});

document.getElementById("btn-test-tg")?.addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const origText = btn.textContent;
  btn.disabled = true;
  btn.textContent = "در حال ارسال...";
  try {
    await api("/api/settings/automation/test-telegram", {
      method: "POST",
      body: {
        tg_bot_token: (document.getElementById("cfg-tg-token")?.value || "").trim(),
        tg_admin_chat_id: (document.getElementById("cfg-tg-admin-chat")?.value || "").trim(),
        tg_proxy_url: (document.getElementById("cfg-tg-proxy")?.value || "").trim(),
      },
    });
    toast("پیام تست با موفقیت به تلگرام ارسال شد.");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = origText;
  }
});

document.getElementById("btn-run-backup-now")?.addEventListener("click", async () => {
  try {
    const res = await api("/api/backups/run?send_telegram=true", { method: "POST" });
    toast(`بکاپ ساخته شد (${res.filename})${res.telegram_sent ? " و به تلگرام ارسال گردید." : "."}`);
    loadSettingsExtensions();
  } catch (err) {
    toast(err.message, "error");
  }
});

window.restoreLocalBackupFile = async function restoreLocalBackupFile(filename) {
  if (!confirm(`آیا مطمئن هستید؟ دیتابیس فعلی با بکاپ «${filename}» جایگزین می‌شود (یک بکاپ امنیتی قبل از جایگزینی گرفته خواهد شد).`)) {
    return;
  }
  try {
    const res = await api(`/api/backups/restore/${encodeURIComponent(filename)}`, { method: "POST" });
    const st = res.stats || {};
    toast(`بازیابی موفق! (${st.clients || 0} کاربر، ${st.transactions || 0} تراکنش). صفحه بارگذاری مجدد می‌شود...`);
    setTimeout(() => window.location.reload(), 1400);
  } catch (err) {
    toast(err.message, "error");
  }
};

document.getElementById("btn-restore-backup-upload")?.addEventListener("click", async (e) => {
  const input = document.getElementById("backup-restore-file");
  const file = input?.files?.[0];
  if (!file) {
    toast("ابتدا فایل بکاپ (.db.gz یا .db) را انتخاب کنید.", "error");
    return;
  }
  if (!confirm(`آیا مطمئن هستید؟ دیتابیس فعلی با فایل «${file.name}» جایگزین می‌شود (بکاپ امنیتی قبل از جایگزینی گرفته می‌شود).`)) {
    return;
  }
  const btn = e.currentTarget;
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = "در حال بازیابی...";
  try {
    const form = new FormData();
    form.append("file", file);
    const resp = await fetch("/api/backups/restore", {
      method: "POST",
      headers: { Authorization: `Bearer ${state.token}` },
      body: form,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.detail || "خطا در بازیابی فایل بکاپ");
    const st = data.stats || {};
    toast(`بازیابی با موفقیت انجام شد! (${st.clients || 0} کاربر، ${st.transactions || 0} تراکنش). صفحه رفرش می‌شود...`);
    if (input) input.value = "";
    setTimeout(() => window.location.reload(), 1500);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
});

document.getElementById("btn-new-node")?.addEventListener("click", () => {
  openModal(
    "افزودن سرور 3x-ui جدید",
    `<form id="node-create-form">
      <div class="form-group">
        <label>نام سرور</label>
        <input id="nd-name" type="text" required placeholder="آلمان ۲ - هتزنر" />
      </div>
      <div class="form-group">
        <label>آدرس پنل 3x-ui (Base URL)</label>
        <input id="nd-url" type="text" dir="ltr" required placeholder="https://de2.domain.com:2053" />
      </div>
      <div class="form-group">
        <label>آدرس پایه Subscription (اختیاری)</label>
        <input id="nd-sub" type="text" dir="ltr" placeholder="https://sub2.domain.com:2096/sub/" />
      </div>
      <div class="form-row">
        <div class="form-group">
          <label>نام کاربری پنل</label>
          <input id="nd-user" type="text" dir="ltr" />
        </div>
        <div class="form-group">
          <label>رمز عبور پنل</label>
          <input id="nd-pass" type="password" dir="ltr" />
        </div>
      </div>
      <div class="form-group">
        <label>یا API Token (Bearer)</label>
        <input id="nd-token" type="text" dir="ltr" placeholder="اختیاری" />
      </div>
      <button type="submit" class="btn btn-primary btn-full">ثبت سرور</button>
    </form>`
  );
  document.getElementById("node-create-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/nodes", {
        method: "POST",
        body: {
          name: document.getElementById("nd-name").value.trim(),
          base_url: document.getElementById("nd-url").value.trim(),
          sub_base_url: document.getElementById("nd-sub").value.trim(),
          username: document.getElementById("nd-user").value.trim(),
          password: document.getElementById("nd-pass").value,
          api_token: document.getElementById("nd-token").value.trim(),
          is_active: true,
        },
      });
      closeModal();
      toast("سرور جدید اضافه شد.");
      loadSettingsExtensions();
    } catch (err) {
      toast(err.message, "error");
    }
  });
});

// --- 6. Automatic Mobile Card Layout Labels (All Tables) ---
function applyTableCardLabels(table) {
  if (!table) return;
  const headers = Array.from(table.querySelectorAll("thead th")).map((th) => th.textContent.trim());
  if (!headers.length) return;
  table.querySelectorAll("tbody tr").forEach((tr) => {
    const cells = tr.querySelectorAll("td");
    cells.forEach((td, idx) => {
      if (td.hasAttribute("colspan")) {
        td.removeAttribute("data-label");
        return;
      }
      if (headers[idx]) {
        td.setAttribute("data-label", headers[idx]);
      }
    });
  });
}

function initResponsiveTableCards() {
  const bindTable = (table) => {
    applyTableCardLabels(table);
    const tbody = table.querySelector("tbody");
    if (!tbody || tbody.dataset.cardObserved) return;
    tbody.dataset.cardObserved = "1";
    const obs = new MutationObserver(() => applyTableCardLabels(table));
    obs.observe(tbody, { childList: true, subtree: false });
  };

  document.querySelectorAll(".table-wrap table").forEach(bindTable);

  const modalBody = document.getElementById("modal-body");
  if (modalBody && !modalBody.dataset.cardObserved) {
    modalBody.dataset.cardObserved = "1";
    const modalObs = new MutationObserver(() => {
      modalBody.querySelectorAll(".table-wrap table").forEach(bindTable);
    });
    modalObs.observe(modalBody, { childList: true, subtree: true });
  }
}

// --- 7. Collapsible Mobile Filters for Transactions ---
function initTxCollapsibleFilters() {
  const toggleBtn = document.getElementById("btn-tx-filters-toggle");
  const panel = document.getElementById("tx-filters-panel");
  const badge = document.getElementById("tx-active-filters-badge");
  const chevron = document.getElementById("tx-filters-chevron");
  if (!toggleBtn || !panel) return;

  const filterIds = ["tx-search", "tx-group-filter", "tx-plan-filter", "tx-payment-filter", "tx-date-from", "tx-date-to"];
  const updateFilterBadge = () => {
    const activeCount = filterIds.reduce((acc, id) => {
      const el = document.getElementById(id);
      return acc + (el && String(el.value || "").trim() ? 1 : 0);
    }, 0);
    if (badge) {
      badge.textContent = fmtNum(activeCount);
      badge.classList.toggle("hidden", activeCount === 0);
    }
  };

  toggleBtn.addEventListener("click", () => {
    const isOpen = panel.classList.toggle("filters-open");
    toggleBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
    if (chevron) {
      chevron.setAttribute("data-lucide", isOpen ? "chevron-up" : "chevron-down");
      refreshIcons();
    }
  });

  filterIds.forEach((id) => {
    const el = document.getElementById(id);
    if (el) {
      el.addEventListener("change", updateFilterBadge);
      el.addEventListener("input", updateFilterBadge);
    }
  });
  document.getElementById("btn-tx-clear-filters")?.addEventListener("click", () => {
    setTimeout(updateFilterBadge, 50);
  });
  updateFilterBadge();
}

initResponsiveTableCards();
initTxCollapsibleFilters();

// --- 8. Modern Animated Custom Dropdowns (.wd-select) for all <select> ---
let _activeDropdownMenu = null;
let _activeDropdownWrapper = null;

function closeActiveDropdown() {
  if (_activeDropdownMenu) {
    _activeDropdownMenu.classList.remove("open");
    _activeDropdownMenu.remove();
    _activeDropdownMenu = null;
  }
  if (_activeDropdownWrapper) {
    _activeDropdownWrapper.classList.remove("open");
    _activeDropdownWrapper = null;
  }
}

function syncCustomSelectLabel(selectEl, labelEl) {
  const opt = selectEl.options[selectEl.selectedIndex];
  labelEl.textContent = opt ? opt.textContent : "انتخاب...";
}

function enhanceSelectElement(selectEl) {
  if (!selectEl || selectEl.dataset.wdEnhanced === "1" || selectEl.multiple) return;
  selectEl.dataset.wdEnhanced = "1";

  const wrapper = document.createElement("div");
  wrapper.className = "wd-select";
  selectEl.parentNode.insertBefore(wrapper, selectEl);
  wrapper.appendChild(selectEl);
  selectEl.classList.add("wd-select-native");
  selectEl.tabIndex = -1;

  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "wd-select-trigger";
  trigger.innerHTML = `
    <span class="wd-select-label"></span>
    <svg class="wd-select-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <polyline points="6 9 12 15 18 9"></polyline>
    </svg>
  `;
  const labelEl = trigger.querySelector(".wd-select-label");
  wrapper.appendChild(trigger);

  const sync = () => syncCustomSelectLabel(selectEl, labelEl);
  sync();

  // Keep label synced when options or value change dynamically
  selectEl.addEventListener("change", sync);
  const optObs = new MutationObserver(sync);
  optObs.observe(selectEl, { childList: true, subtree: true, attributes: true });

  trigger.addEventListener("click", (e) => {
    e.stopPropagation();
    if (_activeDropdownWrapper === wrapper) {
      closeActiveDropdown();
      return;
    }
    closeActiveDropdown();

    const menu = document.createElement("div");
    menu.className = "wd-select-menu open";

    Array.from(selectEl.options).forEach((opt, idx) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = `wd-select-option${idx === selectEl.selectedIndex ? " selected" : ""}`;
      item.disabled = opt.disabled;
      item.innerHTML = `
        <span>${esc(opt.textContent)}</span>
        <svg class="wd-select-check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
          <polyline points="20 6 9 17 4 12"></polyline>
        </svg>
      `;
      item.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (opt.disabled) return;
        selectEl.selectedIndex = idx;
        selectEl.value = opt.value;
        sync();
        selectEl.dispatchEvent(new Event("change", { bubbles: true }));
        closeActiveDropdown();
      });
      menu.appendChild(item);
    });

    document.body.appendChild(menu);
    const rect = trigger.getBoundingClientRect();
    const menuW = Math.max(rect.width, 180);
    menu.style.width = `${Math.min(menuW, window.innerWidth - 24)}px`;

    const spaceBelow = window.innerHeight - rect.bottom - 12;
    const menuH = Math.min(menu.scrollHeight || 220, 260);
    if (spaceBelow < menuH && rect.top > menuH) {
      menu.style.top = `${Math.max(8, rect.top - menuH - 6)}px`;
    } else {
      menu.style.top = `${rect.bottom + 6}px`;
    }
    const leftPos = Math.max(12, Math.min(rect.left, window.innerWidth - menuW - 12));
    menu.style.left = `${leftPos}px`;

    wrapper.classList.add("open");
    _activeDropdownMenu = menu;
    _activeDropdownWrapper = wrapper;
  });
}

function initCustomDropdowns() {
  document.querySelectorAll("select").forEach(enhanceSelectElement);
  // Watch dynamically injected modals (create client, renew, expense, etc.)
  const domObs = new MutationObserver((mutations) => {
    for (const m of mutations) {
      m.addedNodes.forEach((node) => {
        if (!(node instanceof Element)) return;
        if (node.tagName === "SELECT") enhanceSelectElement(node);
        else node.querySelectorAll?.("select").forEach(enhanceSelectElement);
      });
    }
  });
  domObs.observe(document.body, { childList: true, subtree: true });

  document.addEventListener("click", closeActiveDropdown);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeActiveDropdown();
  });
  window.addEventListener("resize", closeActiveDropdown);
  document.querySelector(".main-content")?.addEventListener("scroll", closeActiveDropdown, { passive: true });
}

// --- 9. Smooth Desktop 3D Perspective Tilt & Light Sheen on KPI Cards ---
function init3DKpiTilt() {
  if (window.matchMedia("(pointer: coarse)").matches) return;
  document.querySelectorAll(".kpi-card").forEach((card) => {
    card.addEventListener("pointermove", (e) => {
      const r = card.getBoundingClientRect();
      const px = (e.clientX - r.left) / r.width;
      const py = (e.clientY - r.top) / r.height;
      const rotY = (px - 0.5) * 7;
      const rotX = (0.5 - py) * 7;
      card.style.setProperty("--mx", `${Math.round(px * 100)}%`);
      card.style.setProperty("--my", `${Math.round(py * 100)}%`);
      card.style.transform = `perspective(900px) rotateX(${rotX.toFixed(2)}deg) rotateY(${rotY.toFixed(2)}deg) translateY(-4px)`;
    });
    card.addEventListener("pointerleave", () => {
      card.style.transform = "";
    });
  });
}

// --- 10. Full-Site Drag & Drop Layout Customization Mode ---
function initDragDropLayout() {
  const STORAGE_KEY = "wd_custom_layout_v1";
  const toggleBtn = document.getElementById("btn-toggle-layout-edit");
  const resetBtn = document.getElementById("btn-reset-layout");
  if (!toggleBtn) return;

  let editMode = false;
  let draggedEl = null;
  let sourceContainer = null;

  function loadSavedLayout() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      const parsed = raw ? JSON.parse(raw) : {};
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }

  function saveLayout(map) {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(map));
    } catch {
      // ignore quota errors
    }
  }

  function registerSortableContainers() {
    const specs = [
      { sel: ".sidebar-nav", itemSel: ":scope > .nav-item", prefix: "nav" },
      { sel: ".kpi-grid", itemSel: ":scope > .kpi-card", prefix: "kpi" },
      { sel: ".tab-panel", itemSel: ":scope > .card, :scope > .grid-2, :scope > .kpi-grid", prefix: "sec" },
      { sel: ".grid-2", itemSel: ":scope > .card", prefix: "g2" },
    ];

    const containers = [];
    let cIdx = 0;
    specs.forEach(({ sel, itemSel, prefix }) => {
      document.querySelectorAll(sel).forEach((container) => {
        const items = [...container.querySelectorAll(itemSel)];
        if (items.length < 2) return;
        const cid =
          container.dataset.dndContainer ||
          container.id ||
          `${prefix}_${container.closest(".tab-panel")?.id || "global"}_${cIdx++}`;
        container.dataset.dndContainer = cid;
        items.forEach((item, idx) => {
          if (!item.dataset.dndItem) {
            const key =
              item.id ||
              item.dataset.tab ||
              item.dataset.drilldown ||
              `${cid}_i${idx}`;
            item.dataset.dndItem = key;
          }
        });
        containers.push({ container, itemSel, cid });
      });
    });
    return containers;
  }

  const containers = registerSortableContainers();

  // Restore saved order immediately on load
  function applySavedOrder() {
    const saved = loadSavedLayout();
    containers.forEach(({ container, itemSel, cid }) => {
      const order = saved[cid];
      if (!Array.isArray(order) || !order.length) return;
      const byKey = new Map();
      container.querySelectorAll(itemSel).forEach((el) => {
        if (el.dataset.dndItem) byKey.set(el.dataset.dndItem, el);
      });
      order.forEach((key) => {
        const el = byKey.get(key);
        if (el) container.appendChild(el);
      });
    });
  }

  function persistContainerOrder(container, itemSel) {
    const cid = container.dataset.dndContainer;
    if (!cid) return;
    const saved = loadSavedLayout();
    saved[cid] = [...container.querySelectorAll(itemSel)]
      .map((el) => el.dataset.dndItem)
      .filter(Boolean);
    saveLayout(saved);
  }

  function setEditMode(enabled) {
    editMode = enabled;
    document.body.classList.toggle("layout-edit-mode", enabled);
    toggleBtn.classList.toggle("active", enabled);
    toggleBtn.querySelector("span").textContent = enabled ? "پایان ویرایش چیدمان" : "چیدمان دلخواه";
    if (resetBtn) resetBtn.classList.toggle("hidden", !enabled);

    containers.forEach(({ container, itemSel }) => {
      container.querySelectorAll(itemSel).forEach((item) => {
        item.setAttribute("draggable", enabled ? "true" : "false");
      });
    });
    if (enabled && typeof toast === "function") {
      toast("حالت ویرایش چیدمان فعال شد: هر کارت، باکس یا آیتم منو را بکشید و جابجا کنید.");
    }
  }

  // Bind drag events once per container
  containers.forEach(({ container, itemSel }) => {
    container.addEventListener("dragstart", (e) => {
      if (!editMode) return;
      const item = e.target.closest("[data-dnd-item]");
      if (!item || item.parentElement !== container) return;
      draggedEl = item;
      sourceContainer = container;
      item.classList.add("dnd-dragging");
      e.dataTransfer.effectAllowed = "move";
      try {
        e.dataTransfer.setData("text/plain", item.dataset.dndItem || "");
      } catch {
        // ignore
      }
      e.stopPropagation();
    });

    container.addEventListener("dragover", (e) => {
      if (!editMode || !draggedEl || sourceContainer !== container) return;
      const target = e.target.closest("[data-dnd-item]");
      if (!target || target === draggedEl || target.parentElement !== container) return;
      e.preventDefault();
      e.stopPropagation();
      e.dataTransfer.dropEffect = "move";
      container.querySelectorAll(".dnd-over").forEach((el) => el.classList.remove("dnd-over"));
      target.classList.add("dnd-over");
    });

    container.addEventListener("dragleave", (e) => {
      const target = e.target.closest("[data-dnd-item]");
      if (target) target.classList.remove("dnd-over");
    });

    container.addEventListener("drop", (e) => {
      if (!editMode || !draggedEl || sourceContainer !== container) return;
      const target = e.target.closest("[data-dnd-item]");
      if (!target || target === draggedEl || target.parentElement !== container) return;
      e.preventDefault();
      e.stopPropagation();
      target.classList.remove("dnd-over");

      const items = [...container.querySelectorAll(itemSel)];
      const fromIdx = items.indexOf(draggedEl);
      const toIdx = items.indexOf(target);
      if (fromIdx < toIdx) {
        target.after(draggedEl);
      } else {
        target.before(draggedEl);
      }
      persistContainerOrder(container, itemSel);
    });

    container.addEventListener("dragend", () => {
      if (draggedEl) draggedEl.classList.remove("dnd-dragging");
      document.querySelectorAll(".dnd-over").forEach((el) => el.classList.remove("dnd-over"));
      draggedEl = null;
      sourceContainer = null;
    });
  });

  // Prevent accidental click actions on KPI drilldowns while in layout edit mode
  document.addEventListener(
    "click",
    (e) => {
      if (!editMode) return;
      if (e.target.closest("#btn-toggle-layout-edit, #btn-reset-layout")) return;
      const dnd = e.target.closest(".kpi-clickable");
      if (dnd) {
        e.preventDefault();
        e.stopPropagation();
      }
    },
    true
  );

  // --- Responsive-Safe Resize Controls & Corner Drag Handle ---
  const SIZE_KEY = "wd_custom_sizes_v1";
  const CARD_WIDTH_MODES = ["full", "two-thirds", "half", "third"];
  const CARD_WIDTH_LABELS = {
    full: "↔ تمام‌عرض",
    "two-thirds": "↔ دو‌سوم",
    half: "↔ نیم‌عرض",
    third: "↔ یک‌سوم",
  };

  function loadSavedSizes() {
    try {
      const raw = localStorage.getItem(SIZE_KEY);
      const parsed = raw ? JSON.parse(raw) : {};
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }

  function saveSizes(map) {
    try {
      localStorage.setItem(SIZE_KEY, JSON.stringify(map));
    } catch {
      // ignore
    }
  }

  function applyItemSize(el, cfg) {
    if (!cfg) return;
    if (el.classList.contains("kpi-card")) {
      if (cfg.span === 2) el.setAttribute("data-wd-span", "2");
      else el.removeAttribute("data-wd-span");
    } else if (cfg.width && CARD_WIDTH_MODES.includes(cfg.width)) {
      el.setAttribute("data-wd-width", cfg.width);
    } else {
      el.removeAttribute("data-wd-width");
    }
    if (cfg.minHeight && Number(cfg.minHeight) >= 90) {
      el.style.minHeight = `${Math.round(Number(cfg.minHeight))}px`;
      el.setAttribute("data-wd-custom-h", "1");
    } else {
      el.style.minHeight = "";
      el.removeAttribute("data-wd-custom-h");
    }
  }

  function notifyChartsResize() {
    window.dispatchEvent(new Event("resize"));
  }

  function attachResizeControls() {
    const savedSizes = loadSavedSizes();
    document.querySelectorAll(".tab-panel > [data-dnd-item], .kpi-grid > .kpi-card[data-dnd-item]").forEach((el) => {
      const key = el.dataset.dndItem;
      if (!key || el.querySelector(":scope > .wd-resize-toolbar")) return;
      const isKpi = el.classList.contains("kpi-card");

      if (savedSizes[key]) applyItemSize(el, savedSizes[key]);

      const toolbar = document.createElement("div");
      toolbar.className = "wd-resize-toolbar";
      const widthBtn = document.createElement("button");
      widthBtn.type = "button";
      widthBtn.className = "wd-resize-btn";

      const updateBtnLabel = () => {
        if (isKpi) {
          const sp = el.getAttribute("data-wd-span") === "2" ? 2 : 1;
          widthBtn.textContent = sp === 2 ? "↔ ۲ ستون" : "↔ ۱ ستون";
        } else {
          const cur = el.getAttribute("data-wd-width") || "full";
          widthBtn.textContent = CARD_WIDTH_LABELS[cur] || "↔ تمام‌عرض";
        }
      };
      updateBtnLabel();

      widthBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        const map = loadSavedSizes();
        const cur = map[key] || {};
        if (isKpi) {
          cur.span = el.getAttribute("data-wd-span") === "2" ? 1 : 2;
        } else {
          const curW = el.getAttribute("data-wd-width") || "full";
          const nextIdx = (CARD_WIDTH_MODES.indexOf(curW) + 1) % CARD_WIDTH_MODES.length;
          cur.width = CARD_WIDTH_MODES[nextIdx];
        }
        map[key] = cur;
        saveSizes(map);
        applyItemSize(el, cur);
        updateBtnLabel();
        notifyChartsResize();
      });
      toolbar.appendChild(widthBtn);
      el.appendChild(toolbar);

      // Bottom-left corner drag-to-resize handle
      const handle = document.createElement("div");
      handle.className = "wd-resize-handle";
      handle.title = "بکشید تا عرض یا ارتفاع تغییر کند";
      handle.addEventListener("pointerdown", (e) => {
        if (!editMode) return;
        e.preventDefault();
        e.stopPropagation();
        el.setAttribute("draggable", "false");
        el.classList.add("wd-resizing");

        const startX = e.clientX;
        const startY = e.clientY;
        const startRect = el.getBoundingClientRect();
        const parentRect = el.parentElement.getBoundingClientRect();
        const minH = isKpi ? 96 : 140;

        const onMove = (ev) => {
          // RTL: dragging left increases width, dragging down increases height
          const dx = startX - ev.clientX;
          const dy = ev.clientY - startY;
          const nextH = Math.max(minH, Math.min(780, Math.round(startRect.height + dy)));
          el.style.minHeight = `${nextH}px`;
          el.setAttribute("data-wd-custom-h", "1");

          const ratio = (startRect.width + dx) / Math.max(parentRect.width, 320);
          if (isKpi) {
            if (ratio > 0.36) el.setAttribute("data-wd-span", "2");
            else el.removeAttribute("data-wd-span");
          } else {
            if (ratio >= 0.82) el.setAttribute("data-wd-width", "full");
            else if (ratio >= 0.58) el.setAttribute("data-wd-width", "two-thirds");
            else if (ratio >= 0.40) el.setAttribute("data-wd-width", "half");
            else el.setAttribute("data-wd-width", "third");
          }
          updateBtnLabel();
        };

        const onUp = () => {
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          el.classList.remove("wd-resizing");
          if (editMode) el.setAttribute("draggable", "true");
          const map = loadSavedSizes();
          const cur = map[key] || {};
          cur.minHeight = Math.round(el.getBoundingClientRect().height);
          if (isKpi) cur.span = el.getAttribute("data-wd-span") === "2" ? 2 : 1;
          else cur.width = el.getAttribute("data-wd-width") || "full";
          map[key] = cur;
          saveSizes(map);
          notifyChartsResize();
        };

        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
      });
      el.appendChild(handle);
    });
  }

  toggleBtn.addEventListener("click", () => setEditMode(!editMode));
  resetBtn?.addEventListener("click", () => {
    if (!confirm("چیدمان و اندازه همه باکس‌ها به حالت پیش‌فرض برگردد؟")) return;
    localStorage.removeItem(STORAGE_KEY);
    localStorage.removeItem(SIZE_KEY);
    window.location.reload();
  });

  applySavedOrder();
  attachResizeControls();
}

initCustomDropdowns();
init3DKpiTilt();
initDragDropLayout();



