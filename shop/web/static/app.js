/* =====================================================================
   Cymbal Store — ストアフロント（フレームワーク不使用）
   セキュリティ方針: DOM の構築は createElement / textContent のみ。
   HTML 文字列の組み立て・インライン属性ハンドラ・動的コード評価は一切行わない。
   ===================================================================== */
(() => {
  "use strict";

  // ---------------------------------------------------------------------
  // 定数
  // ---------------------------------------------------------------------
  const CUSTOMER_IDS = ["cust-tanaka-vip", "cust-suzuki-gold", "cust-sato-silver", "cust-ito-regular"];
  const TIER_LABELS = { regular: "REGULAR", silver: "SILVER", gold: "GOLD", vip: "VIP" };
  const GENDER_LABELS = { women: "WOMEN", men: "MEN", unisex: "UNISEX" };
  const GENDER_TITLES = {
    all: "すべての商品",
    women: "WOMEN",
    men: "MEN",
    unisex: "UNISEX",
    knit: "おすすめニット",
  };
  const CATEGORY_SHORT = {
    knitwear: "ニット",
    outerwear: "コート",
    jackets: "ジャケット",
    tops: "シャツ・カットソー",
    bottoms: "パンツ・スカート",
    accessories: "バッグ・シューズ・小物",
  };
  const CATEGORY_TITLES = {
    all: "すべてのカテゴリ",
    knitwear: "ニットウェア",
    outerwear: "コート・アウター",
    jackets: "ジャケット・ブルゾン",
    tops: "シャツ・カットソー",
    bottoms: "パンツ・スカート",
    accessories: "バッグ・シューズ・小物",
  };
  const PRICE_LABELS = {
    under25: "〜¥25,000",
    "25to50": "¥25,000〜¥50,000",
    over50: "¥50,000〜",
  };
  const STATUS_LABELS = {
    pending: "決済処理中",
    processing: "決済処理中",
    completed: "完了",
    payment_failed: "決済失敗",
    fallback_queued: "フォールバック",
  };
  const PAYMENT_LABELS = { credit_card: "クレジットカード", apple_pay: "Apple Pay", paypay: "PayPay" };
  const SHIPPING_ADDRESS = "東京都渋谷区神宮前 X-X-X（自宅）";
  const QUOTE_DEBOUNCE_MS = 250;
  const ORDER_POLL_INTERVAL_MS = 1500;
  const ORDER_POLL_MAX_MS = 60000;
  const JOB_POLL_INTERVAL_MS = 1500;
  const STORAGE_KEY = "cymbal-store.v4";

  const numberFormat = new Intl.NumberFormat("ja-JP");
  const dateFormat = new Intl.DateTimeFormat("ja-JP", { dateStyle: "medium", timeStyle: "short" });

  // ---------------------------------------------------------------------
  // 状態
  // ---------------------------------------------------------------------
  const state = {
    products: [],
    productsById: new Map(),
    customers: new Map(),
    customerId: CUSTOMER_IDS[0],
    customer: null,
    cart: [], // { productId, sku, quantity }
    coupon: "",
    points: 0,
    payment: "credit_card",
    gender: "all",
    category: "all",
    size: "all",
    priceRange: "all",
    inStockOnly: false,
    sort: "featured",
    search: "",
    quote: null,
    quoteError: null,
    quoteSeq: 0,
    activeDialog: null,
    demoEnabled: false,
    cardState: new Map(), // productId -> { color, sku }
    orderPanelOpen: false,
  };

  // ---------------------------------------------------------------------
  // DOM ユーティリティ
  // ---------------------------------------------------------------------
  const $ = (id) => document.getElementById(id);

  /** 要素を生成する。attrs はプレーンな属性、children は文字列または Node。 */
  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = String(value);
      else if (key === "dataset") Object.assign(node.dataset, value);
      else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : String(value));
    }
    for (const child of [].concat(children)) {
      if (child === null || child === undefined) continue;
      node.append(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return node;
  }

  const yen = (value) => `¥${numberFormat.format(Number(value) || 0)}`;
  const num = (value) => numberFormat.format(Number(value) || 0);
  const formatDate = (iso) => {
    const date = new Date(iso);
    return Number.isNaN(date.getTime()) ? "—" : dateFormat.format(date);
  };

  // ---------------------------------------------------------------------
  // API クライアント
  // ---------------------------------------------------------------------
  class ApiError extends Error {
    constructor(status, detail) {
      super(detail || `HTTP ${status}`);
      this.status = status;
      this.detail = detail;
    }
  }

  function detailToText(payload, fallback) {
    if (!payload) return fallback;
    const detail = payload.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail.map((item) => (item && item.msg ? `${(item.loc || []).slice(-1)[0] || ""}: ${item.msg}` : String(item))).join(" / ");
    }
    return fallback;
  }

  async function api(method, path, body) {
    const init = { method, headers: { Accept: "application/json" } };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(path, init);
    } catch (error) {
      throw new ApiError(0, "ネットワークエラーが発生しました。接続を確認してください。");
    }
    let payload = null;
    const contentType = response.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      try { payload = await response.json(); } catch (error) { payload = null; }
    }
    if (!response.ok) {
      throw new ApiError(response.status, detailToText(payload, `HTTP ${response.status}`));
    }
    return payload;
  }

  // ---------------------------------------------------------------------
  // トースト
  // ---------------------------------------------------------------------
  function toast(message, kind = "info", ttl = 2600) {
    const host = $("toasts");
    const node = el("div", { class: `toast toast--${kind}`, role: "status" }, message);
    host.append(node);
    requestAnimationFrame(() => node.classList.add("is-visible"));
    setTimeout(() => {
      node.classList.remove("is-visible");
      setTimeout(() => node.remove(), 350);
    }, ttl);
  }

  // ---------------------------------------------------------------------
  // ダイアログ（ドロワー / モーダル）管理
  // ---------------------------------------------------------------------
  function openDialog(id) {
    if (state.activeDialog && state.activeDialog !== id) closeDialog(true);
    const dialog = $(id);
    const overlay = $("overlay");
    overlay.hidden = false;
    requestAnimationFrame(() => overlay.classList.add("is-visible"));
    dialog.classList.add("is-open");
    dialog.setAttribute("aria-hidden", "false");
    document.body.classList.add("is-locked");
    state.activeDialog = id;
    const focusTarget = dialog.querySelector(".close-button");
    if (focusTarget) focusTarget.focus({ preventScroll: true });
  }

  function closeDialog(keepOverlay = false) {
    if (!state.activeDialog) return;
    const dialog = $(state.activeDialog);
    dialog.classList.remove("is-open");
    dialog.setAttribute("aria-hidden", "true");
    state.activeDialog = null;
    if (!keepOverlay) {
      const overlay = $("overlay");
      overlay.classList.remove("is-visible");
      setTimeout(() => { if (!state.activeDialog) overlay.hidden = true; }, 280);
      document.body.classList.remove("is-locked");
    }
  }

  // ---------------------------------------------------------------------
  // 永続化
  // ---------------------------------------------------------------------
  function persist() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({ customerId: state.customerId, cart: state.cart }));
    } catch (error) { /* ignore */ }
  }

  function restore() {
    try {
      const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
      if (!saved || typeof saved !== "object") return;
      if (CUSTOMER_IDS.includes(saved.customerId)) state.customerId = saved.customerId;
      if (Array.isArray(saved.cart)) {
        state.cart = saved.cart
          .filter((line) => line && typeof line.productId === "string" && typeof line.sku === "string")
          .map((line) => ({ productId: line.productId, sku: line.sku, quantity: Math.min(20, Math.max(1, Number(line.quantity) || 1)) }));
      }
    } catch (error) { /* ignore */ }
  }

  // ---------------------------------------------------------------------
  // 会員
  // ---------------------------------------------------------------------
  function renderMemberSelect() {
    const select = $("member-select");
    select.replaceChildren(
      ...CUSTOMER_IDS.map((id) => {
        const profile = state.customers.get(id);
        const label = profile ? profile.name : id;
        return el("option", { value: id, text: label, selected: id === state.customerId });
      }),
    );
  }

  function renderMemberMeta(bump = false) {
    const profile = state.customer;
    const tier = $("member-tier");
    const pointsHost = $("member-points");
    tier.textContent = profile ? (TIER_LABELS[profile.tier] || profile.tier) : "—";
    pointsHost.textContent = num(profile ? profile.available_points : 0);
    if (bump) {
      const wrap = pointsHost.parentElement;
      wrap.classList.add("is-bump");
      setTimeout(() => wrap.classList.remove("is-bump"), 900);
    }
    const available = profile ? profile.available_points : 0;
    $("points-available").textContent = num(available);
    $("points-range").max = String(available);
    $("points-input").max = String(available);
    if (state.points > available) {
      state.points = available;
      $("points-range").value = String(available);
      $("points-input").value = String(available);
    }
  }

  async function loadCustomer(id, { bump = false, requote = true } = {}) {
    try {
      const profile = await api("GET", `/api/customers/${encodeURIComponent(id)}`);
      state.customers.set(id, profile);
      if (id === state.customerId) {
        state.customer = profile;
        renderMemberMeta(bump);
        renderMemberSelect();
        if (requote) scheduleQuote();
      }
    } catch (error) {
      toast(`会員情報を取得できませんでした: ${error.message}`, "error");
    }
  }

  async function loadAllCustomers() {
    await Promise.all(CUSTOMER_IDS.map((id) => loadCustomer(id, { requote: false })));
    renderMemberSelect();
    renderMemberMeta();
  }

  function switchCustomer(id) {
    state.customerId = id;
    state.customer = state.customers.get(id) || null;
    state.points = 0;
    $("points-range").value = "0";
    $("points-input").value = "0";
    renderMemberMeta();
    persist();
    loadCustomer(id);
    scheduleQuote();
  }

  // ---------------------------------------------------------------------
  // フィルター・ソート・商品カード描画（フラット・ボーダーレス）
  // ---------------------------------------------------------------------
  function variantsByColor(product) {
    const groups = new Map();
    for (const variant of product.variants) {
      if (!groups.has(variant.color)) groups.set(variant.color, { color: variant.color, hex: variant.color_hex, variants: [] });
      groups.get(variant.color).variants.push(variant);
    }
    return groups;
  }

  function getCardState(product) {
    if (!state.cardState.has(product.id)) {
      const first = product.variants.find((variant) => variant.stock > 0) || product.variants[0];
      state.cardState.set(product.id, { color: first.color, sku: first.sku });
    }
    return state.cardState.get(product.id);
  }

  function matchesGenderValue(product, genderFilter) {
    if (genderFilter === "all") return true;
    if (genderFilter === "knit") return Boolean(product.is_featured_knit || product.category === "knitwear");
    if (genderFilter === "unisex") return product.gender === "unisex";
    if (genderFilter === "women") return product.gender === "women" || product.gender === "unisex";
    if (genderFilter === "men") return product.gender === "men" || product.gender === "unisex";
    return true;
  }

  function matchesPrice(product) {
    if (state.priceRange === "under25") return product.price_jpy <= 25000;
    if (state.priceRange === "25to50") return product.price_jpy > 25000 && product.price_jpy <= 50000;
    if (state.priceRange === "over50") return product.price_jpy > 50000;
    return true;
  }

  function matchesSize(product) {
    if (state.size === "all") return true;
    return product.variants.some((v) => v.size === state.size && (!state.inStockOnly || v.stock > 0));
  }

  function matchesStock(product) {
    if (!state.inStockOnly) return true;
    return product.variants.some((v) => v.stock > 0);
  }

  function matchesFilter(product) {
    if (!matchesGenderValue(product, state.gender)) return false;
    if (state.category !== "all" && product.category !== state.category) return false;
    if (!matchesPrice(product)) return false;
    if (!matchesSize(product)) return false;
    if (!matchesStock(product)) return false;
    const needle = state.search.trim().toLowerCase();
    if (!needle) return true;
    const haystack = [product.name, product.subtitle, product.material, product.description, product.category, product.gender].join(" ").toLowerCase();
    return haystack.includes(needle);
  }

  function updateSidebarCounts() {
    for (const node of document.querySelectorAll("[data-gender-count]")) {
      const g = node.dataset.genderCount;
      const count = state.products.filter((p) => matchesGenderValue(p, g)).length;
      node.textContent = String(count);
    }
    for (const node of document.querySelectorAll("[data-cat-count]")) {
      const c = node.dataset.catCount;
      const count = state.products.filter((p) => matchesGenderValue(p, state.gender) && (c === "all" || p.category === c)).length;
      node.textContent = String(count);
    }
  }

  function syncNavHighlights() {
    for (const btn of $("gender-nav").querySelectorAll(".global-nav__link")) {
      btn.classList.toggle("is-active", btn.dataset.gender === state.gender);
    }
    const sideGender = $("sidebar-gender-nav");
    if (sideGender) {
      for (const btn of sideGender.querySelectorAll(".filter-item")) {
        btn.classList.toggle("is-active", btn.dataset.gender === state.gender);
      }
    }
    for (const btn of $("category-nav").querySelectorAll(".category-nav__item")) {
      btn.classList.toggle("is-active", btn.dataset.category === state.category);
    }
    const sizeHost = $("size-filter");
    if (sizeHost) {
      for (const btn of sizeHost.querySelectorAll(".size-filter-btn")) {
        btn.classList.toggle("is-active", btn.dataset.size === state.size);
      }
    }
    const priceHost = $("price-filter");
    if (priceHost) {
      for (const btn of priceHost.querySelectorAll(".filter-item")) {
        btn.classList.toggle("is-active", btn.dataset.price === state.priceRange);
      }
    }
    const instockCheck = $("instock-filter");
    if (instockCheck) instockCheck.checked = state.inStockOnly;
  }

  function renderActiveFilterTags() {
    const host = $("active-filters");
    if (!host) return;
    const tags = [];
    if (state.gender !== "all") {
      tags.push({ label: GENDER_TITLES[state.gender] || state.gender, clear: () => { state.gender = "all"; } });
    }
    if (state.category !== "all") {
      tags.push({ label: CATEGORY_TITLES[state.category] || state.category, clear: () => { state.category = "all"; } });
    }
    if (state.size !== "all") {
      tags.push({ label: `サイズ: ${state.size}`, clear: () => { state.size = "all"; } });
    }
    if (state.priceRange !== "all") {
      tags.push({ label: PRICE_LABELS[state.priceRange] || state.priceRange, clear: () => { state.priceRange = "all"; } });
    }
    if (state.inStockOnly) {
      tags.push({ label: "在庫ありのみ", clear: () => { state.inStockOnly = false; } });
    }
    if (state.search.trim()) {
      tags.push({ label: `検索: "${state.search.trim()}"`, clear: () => { state.search = ""; $("search-input").value = ""; } });
    }

    host.hidden = tags.length === 0;
    host.replaceChildren(
      ...tags.map((t) =>
        el("button", {
          type: "button",
          class: "filter-tag",
          text: `${t.label} ×`,
          onclick: () => {
            t.clear();
            renderProducts();
          },
        }),
      ),
    );
  }

  function renderProductCard(product) {
    const card = getCardState(product);
    const groups = variantsByColor(product);

    const img = el("img", {
      class: "product__img",
      src: product.image_url || `/static/images/products/${product.id}.png`,
      alt: product.name,
      loading: "lazy",
    });

    const visual = el("div", { class: "product__visual" }, [img]);

    const swatches = el("div", { class: "swatches", role: "group", "aria-label": "カラー" });
    const sizes = el("div", { class: "sizes", role: "group", "aria-label": "サイズ" });
    const addButton = el("button", { type: "button", class: "product__add", text: "+ カート" });

    const sync = () => {
      const group = groups.get(card.color) || groups.values().next().value;
      for (const swatch of swatches.children) {
        swatch.classList.toggle("is-active", swatch.dataset.color === card.color);
      }
      sizes.replaceChildren(
        ...group.variants.map((variant) => {
          const pill = el("button", {
            type: "button",
            class: "size-pill",
            text: variant.size,
            disabled: variant.stock <= 0,
            title: variant.stock <= 0 ? "在庫切れ" : `${variant.color} / ${variant.size}（在庫 ${variant.stock}）`,
            "aria-pressed": variant.sku === card.sku ? "true" : "false",
          });
          pill.classList.toggle("is-active", variant.sku === card.sku);
          pill.addEventListener("click", () => {
            card.sku = variant.sku;
            sync();
          });
          return pill;
        }),
      );
      const selected = group.variants.find((variant) => variant.sku === card.sku);
      if (!selected) {
        const fallback = group.variants.find((variant) => variant.stock > 0) || group.variants[0];
        card.sku = fallback.sku;
        sync();
        return;
      }
      addButton.disabled = selected.stock <= 0;
    };

    for (const group of groups.values()) {
      const swatch = el("button", {
        type: "button",
        class: "swatch",
        title: group.color,
        "aria-label": group.color,
        dataset: { color: group.color },
      });
      swatch.style.backgroundColor = group.hex;
      swatch.addEventListener("click", () => {
        card.color = group.color;
        const currentSize = (product.variants.find((v) => v.sku === card.sku) || {}).size;
        const sameSize = group.variants.find((variant) => variant.size === currentSize && variant.stock > 0);
        card.sku = (sameSize || group.variants.find((variant) => variant.stock > 0) || group.variants[0]).sku;
        sync();
      });
      swatches.append(swatch);
    }

    addButton.addEventListener("click", () => {
      addToCart(product.id, card.sku);
      addButton.classList.add("is-added");
      addButton.textContent = "追加済 ✓";
      setTimeout(() => {
        addButton.classList.remove("is-added");
        addButton.textContent = "+ カート";
      }, 900);
    });

    sync();

    const genderLabel = GENDER_LABELS[product.gender] || "UNISEX";
    const catLabel = CATEGORY_SHORT[product.category] || product.category;

    return el("article", { class: "product", dataset: { productId: product.id } }, [
      visual,
      el("div", { class: "product__body" }, [
        el("div", { class: "product__meta-line" }, [
          el("span", { text: `${genderLabel} · ${catLabel}` }),
          product.is_featured_knit ? el("span", { class: "product__knit-tag", text: "KNIT PICK" }) : null,
        ]),
        el("h3", { class: "product__name", title: `${product.name}（${product.material}）`, text: product.name }),
        el("div", { class: "product__price-row" }, [
          el("p", { class: "product__price", text: yen(product.price_jpy) }),
          swatches,
        ]),
        el("div", { class: "product__actions" }, [
          sizes,
          addButton,
        ]),
      ]),
    ]);
  }

  const FEATURED_KNIT_ORDER = [
    "prd-mohair-cardigan", // WOMEN
    "prd-cable-knit",      // MEN
    "prd-cashmere-turtle", // WOMEN
    "prd-alpaca-polo",     // MEN
  ];

  function renderFeaturedKnits() {
    const section = $("knit-feature");
    const grid = $("knit-grid");
    if (!section || !grid) return;

    const noSubFilters =
      state.category === "all" &&
      state.gender !== "knit" &&
      state.size === "all" &&
      state.priceRange === "all" &&
      !state.inStockOnly &&
      !state.search.trim();
    section.hidden = !noSubFilters;
    if (!noSubFilters) return;

    const ordered = FEATURED_KNIT_ORDER
      .map((id) => state.productsById.get(id))
      .filter((p) => p && matchesGenderValue(p, state.gender));
    const extras = state.products.filter(
      (p) => (p.is_featured_knit || p.category === "knitwear") && matchesGenderValue(p, state.gender) && !FEATURED_KNIT_ORDER.includes(p.id),
    );
    const knits = [...ordered, ...extras].slice(0, 4);
    grid.replaceChildren(...knits.map((product) => renderProductCard(product)));
  }

  function buildCatalogTitle() {
    if (state.gender === "knit") return "おすすめニット";
    const genderPart = state.gender === "all" ? "" : `${GENDER_TITLES[state.gender]} / `;
    const catPart = state.category === "all" ? (state.gender === "all" ? "すべての商品" : "すべて") : (CATEGORY_TITLES[state.category] || "商品一覧");
    return `${genderPart}${catPart}`;
  }

  function sortProducts(list) {
    const copy = [...list];
    if (state.sort === "price-asc") {
      copy.sort((a, b) => a.price_jpy - b.price_jpy);
    } else if (state.sort === "price-desc") {
      copy.sort((a, b) => b.price_jpy - a.price_jpy);
    } else if (state.sort === "reviews") {
      copy.sort((a, b) => b.review_count - a.review_count);
    }
    return copy;
  }

  function renderProducts() {
    syncNavHighlights();
    updateSidebarCounts();
    renderActiveFilterTags();
    renderFeaturedKnits();

    const grid = $("product-grid");
    let visible = state.products.filter(matchesFilter);

    // 初期表示（おすすめ順）のときは、直上の「おすすめニット 4点」と先頭行が重複しないよう並び順を調整
    if (
      state.sort === "featured" &&
      state.category === "all" &&
      state.gender === "all" &&
      state.size === "all" &&
      state.priceRange === "all" &&
      !state.inStockOnly &&
      !state.search.trim()
    ) {
      const rest = visible.filter((p) => !FEATURED_KNIT_ORDER.includes(p.id));
      const picked = visible.filter((p) => FEATURED_KNIT_ORDER.includes(p.id));
      visible = [...rest, ...picked];
    } else {
      visible = sortProducts(visible);
    }

    grid.replaceChildren(...visible.map((product) => renderProductCard(product)));
    $("catalog-title").textContent = buildCatalogTitle();
    const total = state.products.length;
    $("catalog-count").textContent = visible.length === total ? `全 ${total} 件` : `${total} 件中 ${visible.length} 件表示`;
    $("catalog-empty").hidden = visible.length > 0;
  }

  async function loadProducts() {
    try {
      state.products = await api("GET", "/api/products");
      state.productsById = new Map(state.products.map((product) => [product.id, product]));
      state.cart = state.cart.filter((line) => findVariant(line.productId, line.sku));
      renderProducts();
      renderCart();
      scheduleQuote();
    } catch (error) {
      toast(`商品を読み込めませんでした: ${error.message}`, "error", 5000);
    }
  }

  function setGenderFilter(gender, scroll = false) {
    state.gender = gender || "all";
    if (state.gender === "knit") {
      state.category = "all";
    }
    renderProducts();
    if (scroll) {
      const target = $("products");
      if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  function resetAllFilters() {
    state.gender = "all";
    state.category = "all";
    state.size = "all";
    state.priceRange = "all";
    state.inStockOnly = false;
    state.sort = "featured";
    state.search = "";
    $("search-input").value = "";
    const sortSelect = $("sort-select");
    if (sortSelect) sortSelect.value = "featured";
    renderProducts();
  }

  // ---------------------------------------------------------------------
  // カート
  // ---------------------------------------------------------------------
  function findVariant(productId, sku) {
    const product = state.productsById.get(productId);
    if (!product) return null;
    const variant = product.variants.find((item) => item.sku === sku);
    return variant ? { product, variant } : null;
  }

  function cartCount() {
    return state.cart.reduce((sum, line) => sum + line.quantity, 0);
  }

  function addToCart(productId, sku) {
    const found = findVariant(productId, sku);
    if (!found) return;
    const existing = state.cart.find((line) => line.sku === sku);
    if (existing) {
      if (existing.quantity >= Math.min(20, found.variant.stock)) {
        toast("これ以上追加できません（在庫上限）", "error");
        return;
      }
      existing.quantity += 1;
    } else {
      state.cart.push({ productId, sku, quantity: 1 });
    }
    persist();
    renderCart();
    scheduleQuote();
    toast(`${found.product.name} をカートに追加しました`, "ok");
    const badge = $("cart-badge");
    badge.classList.remove("is-bounce");
    void badge.offsetWidth;
    badge.classList.add("is-bounce");
  }

  function changeQuantity(sku, delta) {
    const line = state.cart.find((item) => item.sku === sku);
    if (!line) return;
    const found = findVariant(line.productId, sku);
    const max = found ? Math.min(20, found.variant.stock) : 20;
    line.quantity = Math.max(0, Math.min(max, line.quantity + delta));
    if (line.quantity === 0) state.cart = state.cart.filter((item) => item !== line);
    persist();
    renderCart();
    scheduleQuote();
  }

  function removeLine(sku) {
    state.cart = state.cart.filter((item) => item.sku !== sku);
    persist();
    renderCart();
    scheduleQuote();
  }

  function renderCart() {
    const count = cartCount();
    const badge = $("cart-badge");
    badge.textContent = String(count);
    badge.hidden = count === 0;

    const lines = $("cart-lines");
    lines.replaceChildren(...state.cart.map((line) => {
      const found = findVariant(line.productId, line.sku);
      if (!found) return null;
      const { product, variant } = found;
      const max = Math.min(20, variant.stock);
      return el("li", { class: "cart-line" }, [
        el("div", { class: "cart-line__thumb" }, [
          el("img", {
            src: product.image_url || `/static/images/products/${product.id}.png`,
            alt: product.name,
            loading: "lazy",
          }),
        ]),
        el("div", { class: "cart-line__info" }, [
          el("p", { class: "cart-line__name", text: product.name }),
          el("p", { class: "cart-line__meta", text: `${variant.color} / サイズ ${variant.size}` }),
          el("div", { class: "cart-line__qty" }, [
            el("button", { type: "button", "aria-label": "数量を減らす", text: "−", onclick: () => changeQuantity(line.sku, -1) }),
            el("span", { text: String(line.quantity) }),
            el("button", { type: "button", "aria-label": "数量を増やす", text: "+", disabled: line.quantity >= max, onclick: () => changeQuantity(line.sku, 1) }),
          ]),
        ]),
        el("div", { class: "cart-line__right" }, [
          el("p", { class: "cart-line__price", text: yen(product.price_jpy * line.quantity) }),
          el("button", { type: "button", class: "cart-line__remove", text: "削除", onclick: () => removeLine(line.sku) }),
        ]),
      ]);
    }).filter(Boolean));

    const hasItems = state.cart.length > 0;
    $("cart-empty").hidden = hasItems || state.orderPanelOpen;
    $("checkout").hidden = !hasItems;
    $("order-done").hidden = !state.orderPanelOpen;
    if (!hasItems) {
      state.quote = null;
      renderSummary();
    }
  }

  function setOrderPanel(open) {
    state.orderPanelOpen = open;
    renderCart();
  }

  // ---------------------------------------------------------------------
  // 試算（デバウンス付き）
  // ---------------------------------------------------------------------
  let quoteTimer = null;

  function quotePayload() {
    return {
      customer_id: state.customerId,
      member_tier: state.customer ? state.customer.tier : "regular",
      items: state.cart.map((line) => ({ product_id: line.productId, sku: line.sku, quantity: line.quantity })),
      coupon_code: state.coupon,
      points_to_use: state.points,
    };
  }

  function scheduleQuote() {
    clearTimeout(quoteTimer);
    if (state.cart.length === 0) return;
    $("summary").classList.add("is-stale");
    $("quote-pending").hidden = false;
    quoteTimer = setTimeout(runQuote, QUOTE_DEBOUNCE_MS);
  }

  async function runQuote() {
    if (state.cart.length === 0 || !state.customer) return;
    const seq = ++state.quoteSeq;
    try {
      const quote = await api("POST", "/api/cart/quote", quotePayload());
      if (seq !== state.quoteSeq) return;
      state.quote = quote;
      state.quoteError = null;
    } catch (error) {
      if (seq !== state.quoteSeq) return;
      state.quote = null;
      if (error.status >= 500) {
        state.quoteError = "価格計算でエラーが発生しました。時間をおいて再度お試しください。";
      } else {
        state.quoteError = error.message;
      }
    }
    renderSummary();
  }

  function renderSummary() {
    const quote = state.quote;
    const summary = $("summary");
    summary.classList.remove("is-stale");
    $("quote-pending").hidden = true;
    const set = (id, value) => { $(id).textContent = value; };

    if (quote) {
      set("sum-subtotal", yen(quote.subtotal_jpy));
      $("row-coupon").hidden = !quote.coupon_discount_jpy;
      set("sum-coupon-label", quote.applied_coupon_label ? `クーポン（${quote.coupon_code}）` : "クーポン割引");
      set("sum-coupon", `−${yen(quote.coupon_discount_jpy)}`);
      $("row-points").hidden = !quote.points_used;
      set("sum-points", `−${yen(quote.points_used)}`);
      set("sum-shipping", quote.shipping_jpy ? yen(quote.shipping_jpy) : "無料");
      set("sum-tax", yen(quote.tax_jpy));
      set("sum-total", yen(quote.total_jpy));
      set("sum-earn", num(quote.earned_points));
      const couponStatus = $("coupon-status");
      if (quote.applied_coupon_label) {
        couponStatus.textContent = `${quote.applied_coupon_label} を適用中`;
        couponStatus.className = "field__hint is-ok";
      } else if (!state.coupon) {
        couponStatus.textContent = "";
        couponStatus.className = "field__hint";
      }
    } else {
      for (const id of ["sum-subtotal", "sum-shipping", "sum-tax", "sum-total", "sum-earn"]) set(id, "—");
      $("row-coupon").hidden = true;
      $("row-points").hidden = true;
    }

    const errorHost = $("quote-error");
    errorHost.hidden = !state.quoteError;
    errorHost.textContent = state.quoteError || "";
    if (state.quoteError && state.coupon) {
      const couponStatus = $("coupon-status");
      couponStatus.textContent = state.quoteError;
      couponStatus.className = "field__hint is-err";
    }
    for (const chip of $("coupon-chips").children) chip.classList.toggle("is-active", chip.dataset.coupon === state.coupon);
    $("place-order").disabled = !quote || Boolean(state.quoteError) || state.cart.length === 0;
  }

  function applyCoupon(code) {
    state.coupon = (code || "").trim().toUpperCase();
    $("coupon-input").value = state.coupon;
    const status = $("coupon-status");
    status.textContent = state.coupon ? "確認しています…" : "";
    status.className = "field__hint";
    scheduleQuote();
  }

  function setPoints(value) {
    const available = state.customer ? state.customer.available_points : 0;
    const clamped = Math.max(0, Math.min(available, Math.floor(Number(value) || 0)));
    state.points = clamped;
    $("points-range").value = String(clamped);
    $("points-input").value = String(clamped);
    scheduleQuote();
  }

  // ---------------------------------------------------------------------
  // 注文確定とステータス追跡
  // ---------------------------------------------------------------------
  let orderPollTimer = null;

  function setOrderStatus(kind, text) {
    const host = $("order-done-status");
    host.className = `order-done__status${kind ? ` is-${kind}` : ""}`;
    host.replaceChildren(el("span", { class: "order-done__status-text", text }));
  }

  async function placeOrder() {
    const button = $("place-order");
    if (button.disabled || !state.quote) return;
    button.disabled = true;
    button.textContent = "送信しています…";
    const payload = { ...quotePayload(), payment_method: state.payment, shipping_address_label: SHIPPING_ADDRESS };
    try {
      const accepted = await api("POST", "/api/orders", payload);
      showOrderAccepted(accepted);
      state.cart = [];
      state.coupon = "";
      state.points = 0;
      $("coupon-input").value = "";
      $("points-range").value = "0";
      $("points-input").value = "0";
      persist();
      setOrderPanel(true);
      loadCustomer(state.customerId, { bump: true, requote: false });
      loadProducts();
      pollOrder(accepted.order_id, accepted.quote.earned_points);
    } catch (error) {
      toast(error.status >= 500 ? "注文を受け付けられませんでした。時間をおいて再度お試しください。" : error.message, "error", 5000);
      button.disabled = false;
    } finally {
      button.textContent = "注文を確定する";
    }
  }

  function showOrderAccepted(accepted) {
    $("done-order-id").textContent = accepted.order_id;
    $("done-total").textContent = yen(accepted.quote.total_jpy);
    $("done-earn").textContent = `${num(accepted.quote.earned_points)} pt`;
    $("order-done-note").textContent = `お支払い: ${PAYMENT_LABELS[state.payment] || state.payment} ／ お届け先: ${SHIPPING_ADDRESS}`;
    setOrderStatus("", "決済を処理しています…");
  }

  function pollOrder(orderId, expectedPoints) {
    clearTimeout(orderPollTimer);
    const startedAt = Date.now();
    const tick = async () => {
      let order;
      try {
        order = await api("GET", `/api/orders/${encodeURIComponent(orderId)}`);
      } catch (error) {
        order = null;
      }
      const status = order ? order.status : null;
      if (status === "completed") {
        setOrderStatus("ok", "決済が完了しました。ありがとうございます。");
        if (expectedPoints > 0) $("order-done-note").textContent = `${num(expectedPoints)} pt を付与しました。ご注文の詳細は注文履歴からご確認いただけます。`;
        loadCustomer(state.customerId, { bump: true, requote: false });
        return;
      }
      if (status === "payment_failed") {
        setOrderStatus("fail", "決済に失敗しました。別のお支払い方法をお試しください。");
        loadCustomer(state.customerId, { requote: false });
        loadProducts();
        return;
      }
      if (status === "fallback_queued") {
        setOrderStatus("warn", "決済の確認に時間がかかっています。完了次第お知らせします。");
        return;
      }
      if (Date.now() - startedAt >= ORDER_POLL_MAX_MS) {
        setOrderStatus("warn", "決済処理が続いています。注文履歴から状況をご確認ください。");
        return;
      }
      orderPollTimer = setTimeout(tick, ORDER_POLL_INTERVAL_MS);
    };
    orderPollTimer = setTimeout(tick, ORDER_POLL_INTERVAL_MS);
  }

  // ---------------------------------------------------------------------
  // 注文履歴
  // ---------------------------------------------------------------------
  async function openOrders() {
    openDialog("orders-modal");
    const list = $("orders-list");
    list.replaceChildren(el("li", { class: "muted", text: "読み込んでいます…" }));
    $("orders-empty").hidden = true;
    try {
      const orders = await api("GET", `/api/orders?customer_id=${encodeURIComponent(state.customerId)}&limit=50`);
      list.replaceChildren(...orders.map(renderOrderCard));
      $("orders-empty").hidden = orders.length > 0;
    } catch (error) {
      list.replaceChildren(el("li", { class: "summary__error", text: `注文履歴を取得できませんでした: ${error.message}` }));
    }
  }

  function renderOrderCard(order) {
    const badges = [el("span", { class: "status-badge", text: STATUS_LABELS[order.status] || order.status })];
    if (order.charge_count > 1) badges.push(el("span", { class: "status-badge", text: "二重決済の可能性" }));
    const chargeCell = el("dd", { text: `${order.charge_count} 回` });
    const quote = order.quote || {};
    return el("li", { class: "order-card" }, [
      el("div", { class: "order-card__head" }, [
        el("span", { text: `${order.order_id}（${formatDate(order.created_at)}）` }),
        el("div", {}, badges),
      ]),
      el("dl", { class: "order-card__grid" }, [
        el("div", {}, [el("dt", { text: "合計" }), el("dd", { text: yen(quote.total_jpy) })]),
        el("div", {}, [el("dt", { text: "決済回数" }), chargeCell]),
        el("div", {}, [el("dt", { text: "獲得ポイント" }), el("dd", { text: `${num(quote.earned_points)} pt` })]),
        el("div", {}, [el("dt", { text: "お支払い" }), el("dd", { text: order.masked_payment_ref || PAYMENT_LABELS[order.payment_method] || "—" })]),
      ]),
    ]);
  }

  // ---------------------------------------------------------------------
  // Demo Drawer（プレゼンター操作）
  // ---------------------------------------------------------------------
  let jobPollTimer = null;

  async function initDemoDrawer() {
    let scenarios;
    try {
      scenarios = await api("GET", "/api/demo/scenarios");
    } catch (error) {
      return;
    }
    state.demoEnabled = true;
    $("demo-fab").hidden = false;
    $("demo-scenarios").replaceChildren(...scenarios.map(renderScenarioCard));
  }

  function renderScenarioCard(scenario) {
    const button = el("button", { type: "button", class: "button button--small button--light", text: "このシナリオを実行" });
    button.addEventListener("click", () => startBurst(scenario.id, button));
    return el("div", { class: "scenario-card" }, [
      el("p", { class: "scenario-card__title", text: `0${scenario.id}. ${scenario.title}` }),
      button,
    ]);
  }

  function setScenarioButtonsDisabled(disabled) {
    for (const button of $("demo-scenarios").querySelectorAll("button")) button.disabled = disabled;
  }

  async function startBurst(scenarioId, button) {
    setScenarioButtonsDisabled(true);
    renderJob({ state: "running", scenario: scenarioId, summary: null, error: null });
    try {
      const job = await api("POST", "/api/demo/burst", { scenario: scenarioId, normal: 15, abnormal: 5 });
      toast(`Scenario ${scenarioId} のバースト注文を開始しました`, "ok");
      pollJob(job.job_id);
    } catch (error) {
      setScenarioButtonsDisabled(false);
      renderJob({ state: "failed", scenario: scenarioId, summary: null, error: error.message });
      toast(error.message, "error", 5000);
    }
    void button;
  }

  function pollJob(jobId) {
    clearTimeout(jobPollTimer);
    const tick = async () => {
      let job;
      try {
        job = await api("GET", `/api/demo/jobs/${encodeURIComponent(jobId)}`);
      } catch (error) {
        renderJob({ state: "failed", summary: null, error: error.message });
        setScenarioButtonsDisabled(false);
        return;
      }
      renderJob(job);
      if (job.state === "running") {
        jobPollTimer = setTimeout(tick, JOB_POLL_INTERVAL_MS);
        return;
      }
      setScenarioButtonsDisabled(false);
      loadFaults();
      if (job.state === "done") toast("バースト注文が完了しました", "ok");
    };
    jobPollTimer = setTimeout(tick, JOB_POLL_INTERVAL_MS);
  }

  function renderJob(job) {
    const host = $("demo-job");
    const stateLabel = { running: "実行中…", done: "完了", failed: "失敗" }[job.state] || job.state;
    const children = [
      el("p", { text: `Scenario ${job.scenario || (job.summary && job.summary.scenario) || "—"} — ${stateLabel}` }),
    ];
    if (job.summary) {
      children.push(el("p", { text: `sent=${job.summary.sent || 0}, 2xx=${job.summary.http_2xx || 0}, 5xx=${job.summary.http_5xx || 0}` }));
    }
    if (job.error) children.push(el("p", { text: job.error }));
    host.replaceChildren(...children);
  }

  function readFaultsForm() {
    const form = $("faults-form");
    const data = new FormData(form);
    return {
      coupon_bug_enabled: data.get("coupon_bug_enabled") === "on",
      payment_latency_ms: Math.max(0, Math.min(120000, Number(data.get("payment_latency_ms")) || 0)),
      bypass_idempotency_lock: data.get("bypass_idempotency_lock") === "on",
      silent_loyalty_bug: data.get("silent_loyalty_bug") === "on",
    };
  }

  function writeFaultsForm(faults) {
    const form = $("faults-form");
    form.elements.coupon_bug_enabled.checked = Boolean(faults.coupon_bug_enabled);
    form.elements.bypass_idempotency_lock.checked = Boolean(faults.bypass_idempotency_lock);
    form.elements.silent_loyalty_bug.checked = Boolean(faults.silent_loyalty_bug);
    form.elements.payment_latency_ms.value = String(faults.payment_latency_ms || 0);
  }

  function setFaultsStatus(text, kind = "") {
    const status = $("faults-status");
    status.textContent = text;
    status.className = `field__hint${kind ? ` is-${kind}` : ""}`;
  }

  async function loadFaults() {
    if (!state.demoEnabled) return;
    try {
      writeFaultsForm(await api("GET", "/api/demo/faults"));
      setFaultsStatus("現在の設定を読み込みました");
    } catch (error) {
      setFaultsStatus(`読み込みに失敗しました: ${error.message}`, "error");
    }
  }

  async function saveFaults(faults) {
    setFaultsStatus("保存しています…");
    try {
      writeFaultsForm(await api("PUT", "/api/demo/faults", faults));
      setFaultsStatus("保存しました（反映まで数秒かかります）", "ok");
      toast("フォルト設定を保存しました", "ok");
    } catch (error) {
      setFaultsStatus(`保存に失敗しました: ${error.message}`, "error");
    }
  }

  // ---------------------------------------------------------------------
  // イベント配線
  // ---------------------------------------------------------------------
  function bindEvents() {
    $("member-select").addEventListener("change", (event) => switchCustomer(event.target.value));
    $("search-input").addEventListener("input", (event) => { state.search = event.target.value; renderProducts(); });

    $("gender-nav").addEventListener("click", (event) => {
      const button = event.target.closest("[data-gender]");
      if (!button) return;
      setGenderFilter(button.dataset.gender || "all", false);
    });

    const sideGender = $("sidebar-gender-nav");
    if (sideGender) {
      sideGender.addEventListener("click", (event) => {
        const button = event.target.closest("[data-gender]");
        if (!button) return;
        setGenderFilter(button.dataset.gender || "all", false);
      });
    }

    for (const jump of document.querySelectorAll("[data-jump-gender]")) {
      jump.addEventListener("click", () => setGenderFilter(jump.dataset.jumpGender || "all", true));
    }

    const knitViewAll = $("knit-view-all");
    if (knitViewAll) {
      knitViewAll.addEventListener("click", () => setGenderFilter("knit", true));
    }

    $("category-nav").addEventListener("click", (event) => {
      const button = event.target.closest(".category-nav__item");
      if (!button) return;
      state.category = button.dataset.category || "all";
      if (state.gender === "knit" && state.category !== "all" && state.category !== "knitwear") {
        state.gender = "all";
      }
      renderProducts();
    });

    const sizeFilter = $("size-filter");
    if (sizeFilter) {
      sizeFilter.addEventListener("click", (event) => {
        const button = event.target.closest(".size-filter-btn");
        if (!button) return;
        state.size = button.dataset.size || "all";
        renderProducts();
      });
    }

    const priceFilter = $("price-filter");
    if (priceFilter) {
      priceFilter.addEventListener("click", (event) => {
        const button = event.target.closest("[data-price]");
        if (!button) return;
        state.priceRange = button.dataset.price || "all";
        renderProducts();
      });
    }

    const instockFilter = $("instock-filter");
    if (instockFilter) {
      instockFilter.addEventListener("change", (event) => {
        state.inStockOnly = Boolean(event.target.checked);
        renderProducts();
      });
    }

    const sortSelect = $("sort-select");
    if (sortSelect) {
      sortSelect.addEventListener("change", (event) => {
        state.sort = event.target.value || "featured";
        renderProducts();
      });
    }

    const filterReset = $("filter-reset");
    if (filterReset) {
      filterReset.addEventListener("click", resetAllFilters);
    }

    $("cart-button").addEventListener("click", () => openDialog("cart-drawer"));
    $("orders-button").addEventListener("click", openOrders);
    $("demo-fab").addEventListener("click", () => { openDialog("demo-drawer"); loadFaults(); });
    $("overlay").addEventListener("click", () => closeDialog());
    for (const button of document.querySelectorAll("[data-close]")) button.addEventListener("click", () => closeDialog());
    document.addEventListener("keydown", (event) => { if (event.key === "Escape") closeDialog(); });

    $("coupon-apply").addEventListener("click", () => applyCoupon($("coupon-input").value));
    $("coupon-input").addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); applyCoupon(event.target.value); } });
    $("coupon-input").addEventListener("input", (event) => { if (event.target.value.trim() === "" && state.coupon) applyCoupon(""); });
    $("coupon-chips").addEventListener("click", (event) => {
      const chip = event.target.closest(".chip");
      if (!chip) return;
      applyCoupon(chip.dataset.coupon === state.coupon ? "" : chip.dataset.coupon);
    });

    $("points-range").addEventListener("input", (event) => setPoints(event.target.value));
    $("points-input").addEventListener("change", (event) => setPoints(event.target.value));
    for (const radio of document.querySelectorAll("input[name=payment]")) {
      radio.addEventListener("change", (event) => { if (event.target.checked) state.payment = event.target.value; });
    }
    $("place-order").addEventListener("click", placeOrder);
    $("order-done-close").addEventListener("click", () => { setOrderPanel(false); closeDialog(); });

    $("faults-form").addEventListener("submit", (event) => { event.preventDefault(); saveFaults(readFaultsForm()); });
    $("faults-reload").addEventListener("click", loadFaults);
    $("faults-reset").addEventListener("click", () =>
      saveFaults({ coupon_bug_enabled: false, payment_latency_ms: 0, bypass_idempotency_lock: false, silent_loyalty_bug: false }),
    );
  }

  // ---------------------------------------------------------------------
  // 起動
  // ---------------------------------------------------------------------
  async function boot() {
    restore();
    bindEvents();
    renderMemberSelect();
    renderCart();
    await Promise.all([loadAllCustomers(), loadProducts()]);
    initDemoDrawer();
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
