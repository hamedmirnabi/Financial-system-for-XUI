(() => {
  const tg = window.Telegram?.WebApp;

  function resolveInitData() {
    if (tg?.initData && tg.initData.trim()) {
      try { sessionStorage.setItem("wd_tg_init_data", tg.initData.trim()); } catch {}
      return tg.initData.trim();
    }
    try {
      const hash = (window.location.hash || "").replace(/^#/, "");
      const params = new URLSearchParams(hash);
      const fromHash = params.get("tgWebAppData");
      if (fromHash && fromHash.trim()) {
        try { sessionStorage.setItem("wd_tg_init_data", fromHash.trim()); } catch {}
        return fromHash.trim();
      }
    } catch {}
    try {
      const saved = sessionStorage.getItem("wd_tg_init_data");
      if (saved && saved.trim()) return saved.trim();
    } catch {}
    return "";
  }

  const state = {
    initData: resolveInitData(),
    data: null,
    selectedCategory: "all",
    checkout: {
      plan: null,
      orderType: "new",
      targetEmail: "",
      discountCode: "",
      discountAmount: 0,
      receiptFile: null,
    },
  };

  function haptic(type = "light") {
    try {
      if (type === "success" || type === "error" || type === "warning") {
        tg?.HapticFeedback?.notificationOccurred(type);
      } else {
        tg?.HapticFeedback?.impactOccurred(type);
      }
    } catch {
      // ignore outside Telegram
    }
  }

  function toast(msg, isErr = false) {
    const el = document.getElementById("ma-toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.toggle("error", !!isErr);
    el.classList.remove("hidden");
    haptic(isErr ? "error" : "success");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtMoney(num, cur = "تومان") {
    return `${Math.round(Number(num || 0)).toLocaleString("fa-IR")} ${cur}`;
  }

  async function api(path, options = {}) {
    const headers = {
      "X-Telegram-Init-Data": state.initData,
      ...(options.headers || {}),
    };
    let body = options.body;
    if (body && !(body instanceof FormData) && typeof body === "object") {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(body);
    }
    const resp = await fetch(path, { ...options, headers, body });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `خطای سرور (${resp.status})`);
    }
    return data;
  }

  function initTelegramTheme() {
    if (!tg) return;
    tg.ready();
    tg.expand();
    const scheme = tg.colorScheme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", scheme);
    tg.onEvent?.("themeChanged", () => {
      document.documentElement.setAttribute("data-theme", tg.colorScheme === "dark" ? "dark" : "light");
    });
    tg.BackButton?.onClick(() => {
      if (!document.getElementById("ma-sheet-backdrop").classList.contains("hidden")) {
        closeCheckout();
      } else if (!document.getElementById("ma-qr-backdrop").classList.contains("hidden")) {
        closeQrModal();
      }
    });
  }

  function switchTab(panelKey) {
    haptic("light");
    document.querySelectorAll(".ma-nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.panel === panelKey);
    });
    document.querySelectorAll(".ma-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `panel-${panelKey}`);
    });
  }

  function renderCategories() {
    const wrap = document.getElementById("ma-cat-pills");
    const cats = state.data?.categories || [];
    const totalPlans = (state.data?.plans || []).length;
    const items = [{ key: "all", label: "همه پلن‌ها", count: totalPlans }, ...cats];
    wrap.innerHTML = items
      .map(
        (c) => `<button type="button" class="ma-cat-pill ${state.selectedCategory === c.key ? "active" : ""}" data-cat="${esc(c.key)}">
          ${c.key === "unlimited" ? "♾️ " : ""}${esc(c.label)}${c.count > 0 ? ` (${c.count.toLocaleString("fa-IR")})` : ""}
        </button>`
      )
      .join("");
    wrap.querySelectorAll(".ma-cat-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        haptic("light");
        state.selectedCategory = btn.dataset.cat;
        renderCategories();
        renderPlans();
      });
    });
  }

  function renderPlans() {
    const list = document.getElementById("ma-plans-list");
    const allPlans = state.data?.plans || [];
    const filtered =
      state.selectedCategory === "all"
        ? allPlans
        : allPlans.filter((p) => p.category === state.selectedCategory);

    if (!filtered.length) {
      list.innerHTML = `<div class="ma-empty">در این دسته‌بندی فعلاً پلن فعالی تعریف نشده است.</div>`;
      return;
    }

    list.innerHTML = filtered
      .map((p, idx) => {
        const gbTxt = p.traffic_gb > 0 ? `${p.traffic_gb} گیگابایت` : "حجم نامحدود";
        const dayTxt = p.duration_days > 0 ? `${p.duration_days} روزه` : "زمان نامحدود";
        return `<div class="ma-plan-card" style="animation-delay:${idx * 45}ms" data-plan-id="${p.id}">
          <div class="ma-plan-meta">
            <span class="ma-plan-cat">${esc(p.category_label)}</span>
            <span class="ma-plan-name">${esc(p.name)}</span>
            <span class="ma-plan-specs">${esc(dayTxt)} • ${esc(gbTxt)}</span>
          </div>
          <div class="ma-plan-cta">
            <span class="ma-plan-price">${fmtMoney(p.price, p.currency)}</span>
            <span class="ma-btn ma-btn-primary ma-btn-sm">خرید</span>
          </div>
        </div>`;
      })
      .join("");

    list.querySelectorAll(".ma-plan-card").forEach((card) => {
      card.addEventListener("click", () => {
        const pid = Number(card.dataset.planId);
        const plan = allPlans.find((x) => x.id === pid);
        if (plan) openCheckout(plan, "new", "");
      });
    });
  }

  function renderServices() {
    const svcs = state.data?.services || [];
    document.getElementById("ma-svc-count").textContent = `${svcs.length.toLocaleString("fa-IR")} اشتراک`;
    const list = document.getElementById("ma-services-list");
    if (!svcs.length) {
      list.innerHTML = `<div class="ma-empty">شما هنوز سرویس فعالی ندارید.<br/>از تب «فروشگاه» اولین اشتراک خود را تهیه کنید.</div>`;
      return;
    }

    list.innerHTML = svcs
      .map((s, idx) => {
        const gbLine = s.total_gb > 0 ? `${s.remaining_gb} GB از ${s.total_gb} GB باقی‌مانده` : `مصرف: ${s.used_gb} GB (نامحدود)`;
        return `<div class="ma-card" style="animation-delay:${idx * 50}ms">
          <div class="ma-svc-top">
            <span class="ma-svc-email">${esc(s.email)}</span>
            <span class="ma-badge ${s.enable ? "ma-badge-ok" : "ma-badge-err"}">${s.enable ? "فعال" : "غیرفعال"}</span>
          </div>
          <div class="ma-progress"><div class="ma-progress-bar" style="width:${s.usage_percent}%"></div></div>
          <div class="ma-svc-stats">
            <span>${esc(gbLine)}</span>
            <span>⏳ ${esc(s.days_label)}</span>
          </div>
          <div class="ma-svc-actions">
            <button type="button" class="ma-btn ma-btn-secondary ma-btn-sm" data-qr-idx="${idx}">کد QR و لینک</button>
            <button type="button" class="ma-btn ma-btn-primary ma-btn-sm" data-renew-email="${esc(s.email)}">🔄 تمدید</button>
          </div>
        </div>`;
      })
      .join("");

    list.querySelectorAll("[data-qr-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const svc = svcs[Number(btn.dataset.qrIdx)];
        if (svc) openQrModal(svc.email, svc.sub_url, svc.portal_url);
      });
    });

    list.querySelectorAll("[data-renew-email]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const plans = state.data?.plans || [];
        if (!plans.length) {
          toast("پلن فعالی برای تمدید یافت نشد.", true);
          return;
        }
        openCheckout(plans[0], "renew", btn.dataset.renewEmail);
      });
    });
  }

  function renderOrders() {
    const orders = state.data?.orders || [];
    document.getElementById("ma-ord-count").textContent = `${orders.length.toLocaleString("fa-IR")} سفارش`;
    const list = document.getElementById("ma-orders-list");
    if (!orders.length) {
      list.innerHTML = `<div class="ma-empty">هنوز سفارشی ثبت نکرده‌اید.</div>`;
      return;
    }

    list.innerHTML = orders
      .map((o, idx) => {
        const badgeCls =
          o.status === "approved" ? "ma-badge-ok" : o.status === "rejected" ? "ma-badge-err" : "ma-badge-warn";
        return `<div class="ma-card" style="animation-delay:${idx * 45}ms">
          <div class="ma-svc-top">
            <strong>سفارش #${o.id} — ${esc(o.plan_name)}</strong>
            <span class="ma-badge ${badgeCls}">${esc(o.status_label)}</span>
          </div>
          <div class="ma-svc-stats" style="margin-bottom:0">
            <span>مبلغ: <strong>${fmtMoney(o.final_amount)}</strong></span>
            <span>${o.created_email ? `اشتراک: <code>${esc(o.created_email)}</code>` : ""}</span>
          </div>
        </div>`;
      })
      .join("");
  }

  const GUIDES = {
    android:
      "<strong>۱.</strong> اپلیکیشن <b>v2rayNG</b> یا <b>Hiddify</b> را از Google Play یا GitHub نصب کنید.<br/><strong>۲.</strong> در تب «سرویس‌ها» روی <b>کد QR و لینک</b> بزنید و لینک اشتراک را کپی کنید.<br/><strong>۳.</strong> در برنامه گزینه <i>Import from Clipboard</i> را زده، آپدیت سابسکریپشن را بزنید و متصل شوید.",
    ios:
      "<strong>۱.</strong> برنامه <b>Streisand</b> یا <b>V2Box</b> را از App Store نصب کنید.<br/><strong>۲.</strong> لینک اشتراک را کپی کرده و در بخش <i>Subscriptions</i> اضافه نمایید.<br/><strong>۳.</strong> سرورها را بروزرسانی کرده و دکمه اتصال را بزنید.",
    windows:
      "<strong>۱.</strong> برنامه <b>v2rayN</b> یا <b>Hiddify</b> را نصب و اجرا کنید.<br/><strong>۲.</strong> لینک اشتراک را کپی کرده و با <code>Ctrl+V</code> وارد نمایید.<br/><strong>۳.</strong> حالت <i>System Proxy</i> یا <i>TUN</i> را فعال کنید.",
    macos:
      "<strong>۱.</strong> برنامه <b>Hiddify</b> یا <b>V2Box</b> را نصب کنید.<br/><strong>۲.</strong> لینک اشتراک را وارد کرده و روی اتصال کلیک نمایید.",
  };

  function renderGuide(osKey = "android") {
    document.querySelectorAll(".ma-os-tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.os === osKey);
    });
    document.getElementById("ma-guide-card").innerHTML = GUIDES[osKey] || GUIDES.android;
  }

  function updateCheckoutPrices() {
    const plan = state.checkout.plan;
    if (!plan) return;
    const base = Number(plan.price || 0);
    const disc = Number(state.checkout.discountAmount || 0);
    const finalAmt = Math.max(base - disc, 0);
    document.getElementById("co-base-price").textContent = fmtMoney(base, plan.currency);
    document.getElementById("co-final-price").textContent = fmtMoney(finalAmt, plan.currency);
    const discLine = document.getElementById("co-disc-line");
    if (disc > 0) {
      discLine.classList.remove("hidden");
      document.getElementById("co-disc-val").textContent = `- ${fmtMoney(disc, plan.currency)}`;
    } else {
      discLine.classList.add("hidden");
    }
  }

  function openCheckout(plan, orderType = "new", targetEmail = "") {
    haptic("medium");
    state.checkout = {
      plan,
      orderType,
      targetEmail,
      discountCode: "",
      discountAmount: 0,
      receiptFile: null,
    };
    const store = state.data?.store || {};
    document.getElementById("co-title").textContent =
      orderType === "renew" ? `تمدید اشتراک ${targetEmail}` : `خرید ${plan.name}`;
    document.getElementById("co-subtitle").textContent = `${plan.category_label} • ${
      plan.traffic_gb > 0 ? `${plan.traffic_gb} GB` : "نامحدود"
    }`;
    document.getElementById("co-card-number").textContent = store.card_number || "تنظیم نشده";
    document.getElementById("co-card-holder").textContent = store.card_holder || "نام صاحب کارت";
    document.getElementById("co-discount-input").value = "";
    document.getElementById("co-discount-msg").classList.add("hidden");
    document.getElementById("co-receipt-text").value = "";
    document.getElementById("co-receipt-file").value = "";
    document.getElementById("co-receipt-preview").classList.add("hidden");
    document.getElementById("co-upload-placeholder").classList.remove("hidden");
    updateCheckoutPrices();

    document.getElementById("ma-sheet-backdrop").classList.remove("hidden");
    tg?.BackButton?.show();
  }

  function closeCheckout() {
    document.getElementById("ma-sheet-backdrop").classList.add("hidden");
    tg?.BackButton?.hide();
  }

  function openQrModal(email, subUrl, portalUrl) {
    haptic("light");
    document.getElementById("qr-title").textContent = `اشتراک ${email}`;
    document.getElementById("qr-sub").textContent = "کد QR را در برنامه VPN اسکن کنید";
    const box = document.getElementById("ma-qr-box");
    box.innerHTML = "";
    if (subUrl && typeof QRCode !== "undefined") {
      new QRCode(box, { text: subUrl, width: 200, height: 200, correctLevel: QRCode.CorrectLevel.M });
    } else {
      box.innerHTML = `<span class="ma-muted">لینک اشتراک در دسترس نیست.</span>`;
    }
    document.getElementById("qr-sub-url").textContent = subUrl || "—";
    const copyBtn = document.getElementById("qr-copy-btn");
    copyBtn.onclick = async () => {
      if (!subUrl) return;
      await navigator.clipboard.writeText(subUrl);
      toast("لینک اشتراک کپی شد!");
    };
    const portalBtn = document.getElementById("qr-portal-btn");
    if (portalUrl) {
      portalBtn.href = portalUrl;
      portalBtn.classList.remove("hidden");
    } else {
      portalBtn.classList.add("hidden");
    }
    document.getElementById("ma-qr-backdrop").classList.remove("hidden");
    tg?.BackButton?.show();
  }

  function closeQrModal() {
    document.getElementById("ma-qr-backdrop").classList.add("hidden");
    tg?.BackButton?.hide();
  }

  async function loadBootstrap() {
    try {
      const data = await api("/api/miniapp/bootstrap");
      state.data = data;

      document.getElementById("ma-greeting").textContent = `سلام ${data.user.full_name}!`;
      const banner = document.getElementById("ma-test-banner");
      if (data.store.test_enabled && (!data.user.used_test_account || data.user.is_admin)) {
        document.getElementById("ma-test-desc").textContent = `${data.store.test_days} روز • ${data.store.test_gb} گیگابایت کاملاً رایگان`;
        banner.classList.remove("hidden");
      } else {
        banner.classList.add("hidden");
      }

      const supLink = document.getElementById("ma-support-link");
      if (data.store.support_username) {
        const clean = data.store.support_username.replace(/^@/, "");
        supLink.href = `https://t.me/${clean}`;
        supLink.classList.remove("hidden");
      }

      renderCategories();
      renderPlans();
      renderServices();
      renderOrders();
      renderGuide("android");

      document.getElementById("ma-loader").classList.add("hidden");
      document.getElementById("ma-error-view").classList.add("hidden");
      document.getElementById("ma-app").classList.remove("hidden");
      window.lucide?.createIcons();
    } catch (err) {
      document.getElementById("ma-loader").classList.add("hidden");
      document.getElementById("ma-error-msg").textContent = err.message;
      document.getElementById("ma-error-view").classList.remove("hidden");
      window.lucide?.createIcons();
    }
  }

  // Event bindings
  document.querySelectorAll(".ma-nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.panel));
  });
  document.querySelectorAll(".ma-os-tab").forEach((btn) => {
    btn.addEventListener("click", () => renderGuide(btn.dataset.os));
  });
  document.getElementById("ma-refresh-btn").addEventListener("click", () => {
    haptic("light");
    loadBootstrap();
    toast("اطلاعات بروزرسانی شد.");
  });
  document.getElementById("co-close").addEventListener("click", closeCheckout);
  document.getElementById("qr-close").addEventListener("click", closeQrModal);
  document.getElementById("ma-sheet-backdrop").addEventListener("click", (e) => {
    if (e.target.id === "ma-sheet-backdrop") closeCheckout();
  });
  document.getElementById("ma-qr-backdrop").addEventListener("click", (e) => {
    if (e.target.id === "ma-qr-backdrop") closeQrModal();
  });

  document.getElementById("co-copy-card").addEventListener("click", async () => {
    const num = (state.data?.store?.card_number || "").replace(/[-\s]/g, "");
    if (!num) return;
    await navigator.clipboard.writeText(num);
    toast("شماره کارت کپی شد!");
  });

  document.getElementById("co-apply-discount").addEventListener("click", async () => {
    const code = document.getElementById("co-discount-input").value.trim();
    const msgEl = document.getElementById("co-discount-msg");
    if (!code || !state.checkout.plan) return;
    try {
      const res = await api("/api/miniapp/discount/check", {
        method: "POST",
        body: { plan_id: state.checkout.plan.id, code },
      });
      state.checkout.discountCode = res.code;
      state.checkout.discountAmount = res.discount_amount;
      msgEl.textContent = `✅ کد تخفیف ${res.code} اعمال شد!`;
      msgEl.classList.remove("hidden", "error");
      updateCheckoutPrices();
      haptic("success");
    } catch (err) {
      state.checkout.discountCode = "";
      state.checkout.discountAmount = 0;
      msgEl.textContent = `❌ ${err.message}`;
      msgEl.classList.remove("hidden");
      msgEl.classList.add("error");
      updateCheckoutPrices();
      haptic("error");
    }
  });

  document.getElementById("co-receipt-file").addEventListener("change", (e) => {
    const file = e.target.files?.[0] || null;
    state.checkout.receiptFile = file;
    const prev = document.getElementById("co-receipt-preview");
    const ph = document.getElementById("co-upload-placeholder");
    if (file) {
      prev.src = URL.createObjectURL(file);
      prev.classList.remove("hidden");
      ph.classList.add("hidden");
    } else {
      prev.classList.add("hidden");
      ph.classList.remove("hidden");
    }
  });

  document.getElementById("co-submit-order").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const plan = state.checkout.plan;
    if (!plan) return;
    const refText = document.getElementById("co-receipt-text").value.trim();
    if (!state.checkout.receiptFile && !refText) {
      toast("لطفاً تصویر رسید را آپلود کنید یا شماره پیگیری بنویسید.", true);
      return;
    }
    btn.disabled = true;
    try {
      const form = new FormData();
      form.append("plan_id", String(plan.id));
      form.append("order_type", state.checkout.orderType);
      form.append("target_email", state.checkout.targetEmail);
      form.append("discount_code", state.checkout.discountCode);
      form.append("receipt_text", refText);
      if (state.checkout.receiptFile) {
        form.append("receipt_file", state.checkout.receiptFile);
      }
      const res = await api("/api/miniapp/orders", { method: "POST", body: form });
      closeCheckout();
      toast(res.message || "سفارش ثبت شد و برای مدیر ارسال گردید!");
      await loadBootstrap();
      switchTab("orders");
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("ma-btn-test").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const res = await api("/api/miniapp/test-account", { method: "POST" });
      toast("اکانت تست رایگان شما آماده شد!");
      await loadBootstrap();
      openQrModal(res.email, res.sub_url, res.portal_url);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  initTelegramTheme();
  loadBootstrap();
})();
