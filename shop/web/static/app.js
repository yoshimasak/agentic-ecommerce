/* =====================================================================
   Cymbal Store — ストアフロント（フレームワーク不使用）
   セキュリティ方針: DOM の構築は createElement / createElementNS / textContent のみ。
   HTML 文字列の組み立て・インライン属性ハンドラ・動的コード評価は一切行わない。
   ===================================================================== */
(() => {
  "use strict";

  // ---------------------------------------------------------------------
  // 定数
  // ---------------------------------------------------------------------
  const CUSTOMER_IDS = ["cust-tanaka-vip", "cust-suzuki-gold", "cust-sato-silver", "cust-ito-regular"];
  const TIER_LABELS = { regular: "レギュラー", silver: "シルバー", gold: "ゴールド", vip: "VIP" };
  const CATEGORY_TITLES = { all: "All Items", outerwear: "Outerwear", tops: "Tops", bottoms: "Bottoms", accessories: "Accessories" };
  const STATUS_LABELS = {
    pending: "決済処理中",
    processing: "決済処理中",
    completed: "完了",
    payment_failed: "決済失敗",
    fallback_queued: "フォールバック",
  };
  const PAYMENT_LABELS = { credit_card: "クレジットカード", apple_pay: "Apple Pay", paypay: "PayPay" };
  const SHIPPING_ADDRESS = "東京都渋谷区神宮前 X-X-X（自宅）";
  const LOW_STOCK_THRESHOLD = 5;
  const QUOTE_DEBOUNCE_MS = 250;
  const ORDER_POLL_INTERVAL_MS = 1500;
  const ORDER_POLL_MAX_MS = 60000;
  const JOB_POLL_INTERVAL_MS = 1500;
  const STORAGE_KEY = "cymbal-store.v1";
  const SVG_NS = "http://www.w3.org/2000/svg";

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
    category: "all",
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

  /** SVG 要素を生成する。 */
  function svg(tag, attrs = {}, children = []) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined) continue;
      node.setAttribute(key, String(value));
    }
    for (const child of [].concat(children)) if (child) node.append(child);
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

  /** detail が FastAPI のバリデーション配列でも読める文字列へ正規化する。 */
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
  function toast(message, kind = "info", ttl = 2800) {
    const host = $("toasts");
    const node = el("div", { class: `toast toast--${kind}`, role: "status" }, message);
    host.append(node);
    requestAnimationFrame(() => node.classList.add("is-visible"));
    setTimeout(() => {
      node.classList.remove("is-visible");
      setTimeout(() => node.remove(), 400);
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
      setTimeout(() => { if (!state.activeDialog) overlay.hidden = true; }, 300);
      document.body.classList.remove("is-locked");
    }
  }

  // ---------------------------------------------------------------------
  // ルックブック風 SVG イラスト
  // ---------------------------------------------------------------------
  const MOTIFS = {
    coat(color) {
      return [
        svg("path", { class: "motif-fill", fill: color, d: "M60 62 L40 72 L24 196 L52 202 L62 124 Z" }),
        svg("path", { class: "motif-fill", fill: color, d: "M140 62 L160 72 L176 196 L148 202 L138 124 Z" }),
        svg("path", { class: "motif-fill", fill: color, d: "M62 62 L82 52 L100 82 L118 52 L138 62 L146 238 L54 238 Z" }),
        svg("path", { class: "motif-shade", d: "M82 52 L100 82 L90 112 L70 70 Z" }),
        svg("path", { class: "motif-shade", d: "M118 52 L100 82 L110 112 L130 70 Z" }),
        svg("path", { class: "motif-light", d: "M62 62 L82 52 L74 170 L58 238 L54 238 Z" }),
        svg("path", { class: "motif-line", d: "M60 62 L40 72 L24 196 L52 202 L62 124 M140 62 L160 72 L176 196 L148 202 L138 124" }),
        svg("path", { class: "motif-line", d: "M62 62 L82 52 L100 82 L118 52 L138 62 L146 238 L54 238 Z" }),
        svg("path", { class: "motif-line", d: "M82 52 L90 112 M118 52 L110 112 M100 82 L100 238" }),
        svg("circle", { class: "motif-line", cx: 106, cy: 128, r: 2.2 }),
        svg("circle", { class: "motif-line", cx: 106, cy: 158, r: 2.2 }),
        svg("circle", { class: "motif-line", cx: 106, cy: 188, r: 2.2 }),
      ];
    },
    knit(color) {
      return [
        svg("path", { class: "motif-fill", fill: color, d: "M52 72 L22 102 L32 188 L54 184 Z" }),
        svg("path", { class: "motif-fill", fill: color, d: "M148 72 L178 102 L168 188 L146 184 Z" }),
        svg("path", { class: "motif-fill", fill: color, d: "M52 72 L76 56 Q100 70 124 56 L148 72 L148 214 L52 214 Z" }),
        svg("path", { class: "motif-shade", d: "M76 56 Q100 84 124 56 Q100 70 76 56 Z" }),
        svg("path", { class: "motif-light", d: "M52 72 L76 56 L70 214 L52 214 Z" }),
        svg("path", { class: "motif-line", d: "M52 72 L22 102 L32 188 L54 184 M148 72 L178 102 L168 188 L146 184" }),
        svg("path", { class: "motif-line", d: "M52 72 L76 56 Q100 70 124 56 L148 72 L148 214 L52 214 Z" }),
        svg("path", { class: "motif-line", d: "M76 56 Q100 84 124 56" }),
        svg("path", { class: "motif-line", d: "M52 200 L148 200 M34 176 L54 172 M166 176 L146 172" }),
        svg("path", { class: "motif-line", "stroke-dasharray": "1.5 5", d: "M60 207 L140 207" }),
      ];
    },
    jacket(color) {
      return [
        svg("path", { class: "motif-fill", fill: color, d: "M58 60 L34 72 L24 200 L50 204 L60 118 Z" }),
        svg("path", { class: "motif-fill", fill: color, d: "M142 60 L166 72 L176 200 L150 204 L140 118 Z" }),
        svg("path", { class: "motif-fill", fill: color, d: "M58 60 L84 48 L100 112 L98 238 L52 238 L46 122 Z" }),
        svg("path", { class: "motif-fill", fill: color, d: "M142 60 L116 48 L100 112 L102 238 L148 238 L154 122 Z" }),
        svg("path", { class: "motif-shade", d: "M84 48 L100 112 L92 124 L72 92 L82 86 L70 66 Z" }),
        svg("path", { class: "motif-shade", d: "M116 48 L100 112 L108 124 L128 92 L118 86 L130 66 Z" }),
        svg("path", { class: "motif-light", d: "M58 60 L84 48 L72 92 L60 238 L52 238 L46 122 Z" }),
        svg("path", { class: "motif-line", d: "M58 60 L34 72 L24 200 L50 204 L60 118 M142 60 L166 72 L176 200 L150 204 L140 118" }),
        svg("path", { class: "motif-line", d: "M58 60 L84 48 L100 112 L98 238 L52 238 L46 122 Z M142 60 L116 48 L100 112 L102 238 L148 238 L154 122 Z" }),
        svg("path", { class: "motif-line", d: "M84 48 L70 66 L82 86 L72 92 L92 124 M116 48 L130 66 L118 86 L128 92 L108 124" }),
        svg("path", { class: "motif-line", d: "M62 116 L84 118 M60 176 L84 178 M116 178 L140 176" }),
        svg("circle", { class: "motif-line", cx: 106, cy: 152, r: 2.4 }),
      ];
    },
    trousers(color) {
      return [
        svg("path", { class: "motif-fill", fill: color, d: "M56 40 L144 40 L150 62 L134 238 L106 238 L100 128 L94 238 L66 238 L50 62 Z" }),
        svg("path", { class: "motif-shade", d: "M56 40 L144 40 L145 54 L55 54 Z" }),
        svg("path", { class: "motif-light", d: "M56 40 L78 40 L84 238 L66 238 L50 62 Z" }),
        svg("path", { class: "motif-line", d: "M56 40 L144 40 L150 62 L134 238 L106 238 L100 128 L94 238 L66 238 L50 62 Z" }),
        svg("path", { class: "motif-line", d: "M55 54 L145 54 M80 54 L78 116 M90 54 L88 100 M120 54 L122 116 M110 54 L112 100" }),
        svg("path", { class: "motif-line", d: "M78 116 L82 238 M122 116 L118 238" }),
        svg("path", { class: "motif-line", d: "M56 60 Q66 70 68 84 M144 60 Q134 70 132 84" }),
      ];
    },
    shirt(color) {
      return [
        svg("path", { class: "motif-fill", fill: color, d: "M56 64 L28 80 L34 194 L58 190 L60 118 Z" }),
        svg("path", { class: "motif-fill", fill: color, d: "M144 64 L172 80 L166 194 L142 190 L140 118 Z" }),
        svg("path", { class: "motif-fill", fill: color, d: "M56 64 L82 50 L100 72 L118 50 L144 64 L144 226 L56 226 Z" }),
        svg("path", { class: "motif-shade", d: "M82 50 L100 72 L92 86 L72 64 Z M118 50 L100 72 L108 86 L128 64 Z" }),
        svg("path", { class: "motif-light", d: "M56 64 L82 50 L74 226 L56 226 Z" }),
        svg("path", { class: "motif-line", d: "M56 64 L28 80 L34 194 L58 190 L60 118 M144 64 L172 80 L166 194 L142 190 L140 118" }),
        svg("path", { class: "motif-line", d: "M56 64 L82 50 L100 72 L118 50 L144 64 L144 226 L56 226 Z" }),
        svg("path", { class: "motif-line", d: "M82 50 L72 64 L92 86 L100 72 L108 86 L128 64 L118 50" }),
        svg("path", { class: "motif-line", d: "M100 86 L100 226 M108 86 L108 226 M66 100 L84 100 L84 120 L66 120 Z" }),
        svg("circle", { class: "motif-line", cx: 104, cy: 104, r: 1.6 }),
        svg("circle", { class: "motif-line", cx: 104, cy: 136, r: 1.6 }),
        svg("circle", { class: "motif-line", cx: 104, cy: 168, r: 1.6 }),
        svg("circle", { class: "motif-line", cx: 104, cy: 200, r: 1.6 }),
      ];
    },
    bag(color) {
      return [
        svg("path", { class: "motif-line", "stroke-width": 5, d: "M68 104 Q68 50 100 50 Q132 50 132 104" }),
        svg("path", { class: "motif-fill", fill: color, d: "M38 100 L162 100 L152 226 L48 226 Z" }),
        svg("path", { class: "motif-shade", d: "M38 100 L162 100 L160 120 L40 120 Z" }),
        svg("path", { class: "motif-light", d: "M38 100 L62 100 L66 226 L48 226 Z" }),
        svg("path", { class: "motif-line", d: "M38 100 L162 100 L152 226 L48 226 Z M40 120 L160 120" }),
        svg("path", { class: "motif-line", d: "M80 100 Q80 62 100 62 Q120 62 120 100" }),
        svg("path", { class: "motif-line", d: "M64 120 L66 226 M136 120 L134 226" }),
        svg("rect", { class: "motif-line", x: 92, y: 150, width: 16, height: 10, rx: 1 }),
      ];
    },
    scarf(color) {
      return [
        svg("path", { class: "motif-fill", fill: color, d: "M58 38 L142 38 L152 172 Q152 204 128 206 L72 206 Q48 204 48 172 Z" }),
        svg("path", { class: "motif-shade", d: "M58 38 Q100 128 142 38 L146 94 Q100 150 54 94 Z" }),
        svg("path", { class: "motif-light", d: "M58 38 L78 38 L70 206 Q48 204 48 172 Z" }),
        svg("path", { class: "motif-line", d: "M58 38 L142 38 L152 172 Q152 204 128 206 L72 206 Q48 204 48 172 Z" }),
        svg("path", { class: "motif-line", d: "M58 38 Q100 128 142 38 M54 94 Q100 150 146 94" }),
        svg("path", { class: "motif-line", d: "M56 206 L54 228 M66 206 L64 230 M76 206 L75 228 M86 206 L85 230 M96 206 L96 228 M106 206 L106 230 M116 206 L117 228 M126 206 L127 230 M136 206 L137 228 M146 206 L147 230" }),
      ];
    },
    denim(color) {
      return [
        svg("path", { class: "motif-fill", fill: color, d: "M58 40 L142 40 L148 64 L136 238 L108 238 L100 136 L92 238 L64 238 L52 64 Z" }),
        svg("path", { class: "motif-shade", d: "M58 40 L142 40 L143 54 L57 54 Z" }),
        svg("path", { class: "motif-light", d: "M58 40 L76 40 L80 238 L64 238 L52 64 Z" }),
        svg("path", { class: "motif-line", d: "M58 40 L142 40 L148 64 L136 238 L108 238 L100 136 L92 238 L64 238 L52 64 Z" }),
        svg("path", { class: "motif-line", d: "M57 54 L143 54 M100 54 L100 136" }),
        svg("path", { class: "motif-line", "stroke-dasharray": "2 3", d: "M60 60 Q84 74 86 98 M140 60 Q116 74 114 98 M100 60 Q110 90 100 120" }),
        svg("path", { class: "motif-line", d: "M66 40 L66 54 M98 40 L98 54 M102 40 L102 54 M134 40 L134 54" }),
        svg("path", { class: "motif-line", "stroke-dasharray": "2 3", d: "M60 230 L94 230 M106 230 L138 230" }),
      ];
    },
  };

  function renderMotif(motif, color) {
    const root = svg("svg", { viewBox: "0 0 200 250", role: "img", "aria-hidden": "true", focusable: "false" });
    const group = svg("g", {}, (MOTIFS[motif] || MOTIFS.knit)(color || "#d8d2c8"));
    root.append(group);
    return root;
  }

  /** 商品の SVG 内の色面だけを差し替える（再描画せずにトランジションさせる）。 */
  function recolorMotif(svgRoot, color) {
    for (const node of svgRoot.querySelectorAll(".motif-fill")) node.setAttribute("fill", color);
  }

  function renderStars(rating) {
    const wrap = el("span", { class: "stars", "aria-hidden": "true" });
    for (let index = 1; index <= 5; index += 1) {
      const star = svg("svg", { viewBox: "0 0 24 24" });
      const points = "12 2.5 14.9 8.6 21.5 9.4 16.6 14 17.9 20.6 12 17.3 6.1 20.6 7.4 14 2.5 9.4 9.1 8.6";
      if (rating >= index) {
        star.append(svg("polygon", { class: "star-on", points }));
      } else if (rating >= index - 0.5) {
        const clipId = `half-${index}-${Math.random().toString(36).slice(2, 8)}`;
        const clip = svg("clipPath", { id: clipId }, svg("rect", { x: 0, y: 0, width: 12, height: 24 }));
        star.append(svg("defs", {}, clip));
        star.append(svg("polygon", { class: "star-half-bg", points }));
        star.append(svg("polygon", { class: "star-half-fg", points, "clip-path": `url(#${clipId})` }));
      } else {
        star.append(svg("polygon", { class: "star-off", points }));
      }
      wrap.append(star);
    }
    return wrap;
  }

  // ---------------------------------------------------------------------
  // 永続化（リロードしてもカートと選択会員を保持）
  // ---------------------------------------------------------------------
  function persist() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({ customerId: state.customerId, cart: state.cart }));
    } catch (error) { /* プライベートモード等で保存できない場合は無視 */ }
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
    } catch (error) { /* 壊れた保存データは無視 */ }
  }

  // ---------------------------------------------------------------------
  // 会員
  // ---------------------------------------------------------------------
  function renderMemberSelect() {
    const select = $("member-select");
    select.replaceChildren(
      ...CUSTOMER_IDS.map((id) => {
        const profile = state.customers.get(id);
        const label = profile ? `${profile.name}（${TIER_LABELS[profile.tier] || profile.tier}）` : id;
        return el("option", { value: id, text: label, selected: id === state.customerId });
      }),
    );
  }

  function renderMemberMeta(bump = false) {
    const profile = state.customer;
    const tier = $("member-tier");
    const pointsHost = $("member-points");
    tier.className = `tier-badge tier-badge--${profile ? profile.tier : "regular"}`;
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
    // VIP 限定クーポンは別会員で無効になるため、試算を取り直す
    renderMemberMeta();
    persist();
    loadCustomer(id);
    scheduleQuote();
  }

  // ---------------------------------------------------------------------
  // 商品グリッド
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

  function matchesFilter(product) {
    if (state.category !== "all" && product.category !== state.category) return false;
    const needle = state.search.trim().toLowerCase();
    if (!needle) return true;
    const haystack = [product.name, product.subtitle, product.material, product.description, product.badge].join(" ").toLowerCase();
    return haystack.includes(needle);
  }

  function renderProductCard(product) {
    const card = getCardState(product);
    const groups = variantsByColor(product);
    const activeGroup = groups.get(card.color) || groups.values().next().value;

    const visual = el("div", { class: "product__visual" }, renderMotif(product.svg_motif, activeGroup.hex));
    if (product.badge) visual.append(el("span", { class: "product__badge", text: product.badge }));

    const colorValue = el("span", { class: "option__value", text: activeGroup.color });
    const swatches = el("div", { class: "pills", role: "group", "aria-label": "カラー" });
    const sizes = el("div", { class: "pills", role: "group", "aria-label": "サイズ" });
    const stockNote = el("p", { class: "stock-note" });
    const addButton = el("button", { type: "button", class: "button button--primary button--block", text: "カートに追加" });

    const sync = () => {
      const group = groups.get(card.color);
      colorValue.textContent = group.color;
      recolorMotif(visual.querySelector("svg"), group.hex);
      for (const swatch of swatches.children) swatch.classList.toggle("is-active", swatch.dataset.color === card.color);
      sizes.replaceChildren(
        ...group.variants.map((variant) => {
          const pill = el("button", {
            type: "button",
            class: "size-pill",
            text: variant.size,
            disabled: variant.stock <= 0,
            title: variant.stock <= 0 ? "在庫切れ" : `在庫 ${variant.stock}`,
            "aria-pressed": variant.sku === card.sku ? "true" : "false",
          });
          pill.classList.toggle("is-active", variant.sku === card.sku);
          pill.classList.toggle("is-low", variant.stock > 0 && variant.stock <= LOW_STOCK_THRESHOLD);
          pill.addEventListener("click", () => { card.sku = variant.sku; sync(); });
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
      if (selected.stock <= 0) stockNote.textContent = "在庫切れ";
      else if (selected.stock <= LOW_STOCK_THRESHOLD) stockNote.textContent = `残りわずか（${selected.stock} 点）`;
      else stockNote.textContent = "";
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
        const sameSize = group.variants.find((variant) => variant.size === (product.variants.find((v) => v.sku === card.sku) || {}).size && variant.stock > 0);
        card.sku = (sameSize || group.variants.find((variant) => variant.stock > 0) || group.variants[0]).sku;
        sync();
      });
      swatches.append(swatch);
    }

    addButton.addEventListener("click", () => {
      addToCart(product.id, card.sku);
      addButton.classList.add("is-added");
      addButton.textContent = "追加しました";
      setTimeout(() => { addButton.classList.remove("is-added"); addButton.textContent = "カートに追加"; }, 1100);
    });

    sync();

    return el("article", { class: "product", dataset: { productId: product.id } }, [
      visual,
      el("div", { class: "product__body" }, [
        el("h3", { class: "product__name", text: product.name }),
        el("p", { class: "product__subtitle", text: product.subtitle }),
        el("p", { class: "product__price" }, [yen(product.price_jpy), el("small", { text: "税抜" })]),
        el("div", { class: "product__rating" }, [
          renderStars(product.rating),
          el("span", { text: `${product.rating.toFixed(1)}（${num(product.review_count)} 件）` }),
        ]),
        el("p", { class: "product__material", text: product.material }),
        el("div", { class: "option" }, [
          el("div", { class: "option__label" }, [el("span", { text: "Color" }), colorValue]),
          swatches,
        ]),
        el("div", { class: "option" }, [
          el("div", { class: "option__label" }, [el("span", { text: "Size" })]),
          sizes,
          stockNote,
        ]),
        el("div", { class: "product__actions" }, addButton),
      ]),
    ]);
  }

  function renderProducts() {
    const grid = $("product-grid");
    const visible = state.products.filter(matchesFilter);
    grid.replaceChildren(...visible.map((product, index) => {
      const card = renderProductCard(product);
      card.style.animationDelay = `${Math.min(index, 8) * 50}ms`;
      return card;
    }));
    $("catalog-title").textContent = CATEGORY_TITLES[state.category] || "All Items";
    $("catalog-count").textContent = `${visible.length} items`;
    $("catalog-empty").hidden = visible.length > 0;
  }

  async function loadProducts() {
    try {
      state.products = await api("GET", "/api/products");
      state.productsById = new Map(state.products.map((product) => [product.id, product]));
      // 削除された SKU がカートに残っていれば落とす
      state.cart = state.cart.filter((line) => findVariant(line.productId, line.sku));
      renderProducts();
      renderCart();
      scheduleQuote();
    } catch (error) {
      toast(`商品を読み込めませんでした: ${error.message}`, "error", 5000);
    }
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
    toast(`${found.product.name} をバッグに追加しました`, "ok");
    const badge = $("cart-badge");
    badge.classList.remove("is-bounce");
    void badge.offsetWidth; // アニメーションを再トリガー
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
        el("div", { class: "cart-line__visual" }, renderMotif(product.svg_motif, variant.color_hex)),
        el("div", { class: "cart-line__info" }, [
          el("p", { class: "cart-line__name", text: product.name }),
          el("p", { class: "cart-line__variant", text: `${variant.color} / ${variant.size}` }),
          el("p", { class: "cart-line__price", text: yen(product.price_jpy * line.quantity) }),
        ]),
        el("div", { class: "cart-line__side" }, [
          el("div", { class: "qty" }, [
            el("button", { type: "button", "aria-label": "数量を減らす", text: "−", onclick: () => changeQuantity(line.sku, -1) }),
            el("span", { text: String(line.quantity) }),
            el("button", { type: "button", "aria-label": "数量を増やす", text: "+", disabled: line.quantity >= max, onclick: () => changeQuantity(line.sku, 1) }),
          ]),
          el("button", { type: "button", class: "remove-link", text: "削除", onclick: () => removeLine(line.sku) }),
        ]),
      ]);
    }).filter(Boolean));

    const hasItems = state.cart.length > 0;
    // 注文完了パネル表示中は「空」メッセージを出さない（再描画で消えないよう state で管理する）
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
      if (seq !== state.quoteSeq) return; // 古い応答は捨てる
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
      couponStatus.className = "field__hint is-error";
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

  function setOrderStatus(kind, text, { spinner = false, check = false } = {}) {
    const host = $("order-done-status");
    host.className = `order-done__status${kind ? ` is-${kind}` : ""}`;
    host.replaceChildren(
      ...[
        spinner ? el("span", { class: "spinner", "aria-hidden": "true" }) : null,
        check ? el("span", { class: "check", "aria-hidden": "true" }) : null,
        el("span", { class: "order-done__status-text", text }),
      ].filter(Boolean),
    );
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
    $("order-done-note").textContent = `お支払い方法: ${PAYMENT_LABELS[state.payment] || state.payment} ／ お届け先: ${SHIPPING_ADDRESS}`;
    setOrderStatus("", "決済を処理しています…", { spinner: true });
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
        setOrderStatus("ok", "決済が完了しました。ありがとうございます。", { check: true });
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
        setOrderStatus("warn", "決済の確認に時間がかかっています。完了次第メールでお知らせします。");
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
    const badges = [el("span", { class: `status-badge status-badge--${order.status}`, text: STATUS_LABELS[order.status] || order.status })];
    if (order.charge_count > 1) badges.push(el("span", { class: "status-badge status-badge--danger", text: "二重決済の可能性" }));
    const chargeCell = el("dd", { text: `${order.charge_count} 回` });
    if (order.charge_count > 1) chargeCell.classList.add("is-danger");
    const quote = order.quote || {};
    return el("li", { class: "order-card" }, [
      el("div", { class: "order-card__head" }, [
        el("div", {}, [
          el("p", { class: "order-card__id", text: order.order_id }),
          el("p", { class: "order-card__date", text: formatDate(order.created_at) }),
        ]),
        el("div", { class: "order-card__badges" }, badges),
      ]),
      el("dl", { class: "order-card__grid" }, [
        el("div", {}, [el("dt", { text: "合計" }), el("dd", { text: yen(quote.total_jpy) })]),
        el("div", {}, [el("dt", { text: "決済回数" }), chargeCell]),
        el("div", {}, [el("dt", { text: order.status === "completed" ? "獲得ポイント" : "獲得予定ポイント" }), el("dd", { text: `${num(quote.earned_points)} pt` })]),
        el("div", {}, [el("dt", { text: "お支払い" }), el("dd", { text: order.masked_payment_ref || PAYMENT_LABELS[order.payment_method] || "—" })]),
      ]),
      el("ul", { class: "order-card__lines" }, (quote.line_items || []).map((line) =>
        el("li", {}, [
          el("span", { text: `${line.product_name}（${line.color} / ${line.size}）× ${line.quantity}` }),
          el("span", { text: yen(line.line_total_jpy) }),
        ]),
      )),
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
      return; // 404（無効化）や接続失敗時は FAB ごと非表示のまま
    }
    state.demoEnabled = true;
    $("demo-fab").hidden = false;
    $("demo-scenarios").replaceChildren(...scenarios.map(renderScenarioCard));
  }

  function renderScenarioCard(scenario) {
    const faults = Object.entries(scenario.faults || {}).map(([key, value]) =>
      el("span", { class: "fault-tag", text: value === true ? key : `${key}=${value}` }),
    );
    const button = el("button", { type: "button", class: "button button--small", text: "このシナリオを実行" });
    button.addEventListener("click", () => startBurst(scenario.id, button));
    return el("div", { class: "scenario-card" }, [
      el("div", { class: "scenario-card__head" }, [
        el("span", { class: "scenario-card__num", text: String(scenario.id) }),
        el("p", { class: "scenario-card__title", text: scenario.title }),
      ]),
      el("div", { class: "scenario-card__faults" }, faults),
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
    const stateRow = el("div", { class: `demo-job__state is-${job.state}` }, [
      job.state === "running" ? el("span", { class: "spinner", "aria-hidden": "true" }) : null,
      el("span", { text: `Scenario ${job.scenario || (job.summary && job.summary.scenario) || "—"} — ${stateLabel}` }),
    ]);
    const children = [stateRow];
    const summary = job.summary;
    if (summary) {
      const rows = [
        ["sent", summary.sent],
        ["http_2xx", summary.http_2xx],
        ["http_5xx", summary.http_5xx],
        ["zero_point_vip", summary.zero_point_vip_orders],
      ];
      if (summary.settlement) {
        rows.push(["settled", summary.settlement.settled]);
        rows.push(["duplicate_charges", summary.settlement.duplicate_charges]);
        rows.push(["max_attempt", summary.settlement.max_attempt]);
      }
      if (summary.alert) rows.push(["alert.incident_id", summary.alert.incident_id]);
      const grid = el("dl", { class: "demo-job__grid" }, rows.map(([key, value]) => {
        const dd = el("dd", { text: value === undefined || value === null ? "—" : String(value) });
        const hot = (key === "http_5xx" || key === "zero_point_vip" || key === "duplicate_charges") && Number(value) > 0;
        if (hot) dd.classList.add("is-hot");
        return el("div", {}, [el("dt", { text: key }), dd]);
      }));
      children.push(grid);
      if (summary.title) children.push(el("p", { class: "muted", text: summary.title }));
    }
    if (job.error) children.push(el("p", { class: "demo-job__error", text: job.error }));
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

    $("category-nav").addEventListener("click", (event) => {
      const button = event.target.closest(".category-nav__item");
      if (!button) return;
      state.category = button.dataset.category || "all";
      for (const item of $("category-nav").querySelectorAll(".category-nav__item")) item.classList.toggle("is-active", item === button);
      renderProducts();
    });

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
