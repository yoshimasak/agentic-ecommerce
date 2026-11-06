"""Cymbal Store（アパレル EC）の商品カタログ・会員ランク・カート試算・注文モデル定義。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

BRAND_NAME = "Cymbal Store"
BRAND_TAGLINE = "TOKYO / PARIS — ARCHIVAL & CONTEMPORARY READY-TO-WEAR"

MemberTier = Literal["regular", "silver", "gold", "vip"]
ApparelCategory = Literal[
    "outerwear", "jackets", "knitwear", "tops", "bottoms", "accessories"
]
OrderStatus = Literal[
    "pending", "processing", "completed", "payment_failed", "fallback_queued"
]
PaymentMethod = Literal["credit_card", "apple_pay", "paypay"]

CustomerId = Annotated[
    str,
    StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$"),
]

# 会員ランクごとの基礎ポイント還元率
TIER_POINT_RATES: dict[MemberTier, float] = {
    "regular": 0.01,
    "silver": 0.03,
    "gold": 0.05,
    "vip": 0.10,
}

TIER_LABELS: dict[MemberTier, str] = {
    "regular": "REGULAR",
    "silver": "SILVER",
    "gold": "GOLD",
    "vip": "VIP",
}

COUPONS: dict[str, dict[str, int | str]] = {
    "AUTUMN10": {"rate_pct": 10, "label": "AW26 COLLECTION 10% OFF"},
    "VIP20": {"rate_pct": 20, "label": "VIP PRIVATE ACCESS 20% OFF"},
    "BUNDLE30": {"rate_pct": 30, "label": "ARCHIVE BUNDLE 30% OFF (2+ ITEMS)"},
}


class ProductVariant(BaseModel):
    """サイズ・カラーごとの SKU と在庫数。"""

    sku: str
    size: Literal["S", "M", "L", "XL", "FREE"]
    color: str
    color_hex: str
    stock: int = Field(ge=0)


class Product(BaseModel):
    """アパレル商品のマスターモデル。"""

    id: str
    name: str
    subtitle: str
    category: ApparelCategory
    price_jpy: int = Field(gt=0)
    material: str
    description: str
    badge: str = ""
    rating: float = Field(ge=0.0, le=5.0)
    review_count: int = Field(ge=0)
    image_url: str
    svg_motif: str = "coat"
    variants: list[ProductVariant]


class CustomerProfile(BaseModel):
    """デモ用のログイン顧客プロフィール。"""

    customer_id: CustomerId
    name: str
    tier: MemberTier
    available_points: int = Field(ge=0, default=5000)


class CartItem(BaseModel):
    """カート内の 1 明細。"""

    product_id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    sku: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    quantity: int = Field(ge=1, le=20)


class QuoteRequest(BaseModel):
    """カート金額・ポイント・クーポン試算リクエスト。"""

    customer_id: CustomerId = "cust-tanaka-vip"
    member_tier: MemberTier = "vip"
    items: list[CartItem] = Field(min_length=1, max_length=30)
    coupon_code: Annotated[str, StringConstraints(max_length=32)] = ""
    points_to_use: int = Field(default=0, ge=0, le=500000)


class QuoteLineItem(BaseModel):
    """試算結果の 1 商品明細。"""

    product_id: str
    product_name: str
    sku: str
    size: str
    color: str
    unit_price_jpy: int
    quantity: int
    line_total_jpy: int


class QuoteBreakdown(BaseModel):
    """カート金額試算および獲得ポイントの内訳。"""

    line_items: list[QuoteLineItem]
    subtotal_jpy: int
    coupon_code: str
    applied_coupon_label: str
    coupon_discount_jpy: int
    points_used: int
    shipping_jpy: int
    tax_jpy: int
    total_jpy: int
    earned_points: int
    member_tier: MemberTier


class OrderCreateRequest(BaseModel):
    """注文確定リクエスト。"""

    customer_id: CustomerId
    member_tier: MemberTier = "vip"
    items: list[CartItem] = Field(min_length=1, max_length=30)
    coupon_code: Annotated[str, StringConstraints(max_length=32)] = ""
    points_to_use: int = Field(default=0, ge=0, le=500000)
    payment_method: PaymentMethod = "credit_card"
    shipping_address_label: Annotated[
        str, StringConstraints(min_length=1, max_length=120)
    ] = "東京都渋谷区神宮前 X-X-X（自宅）"


class OrderRecord(BaseModel):
    """Firestore ``orders/{order_id}`` に保存される注文レコード。"""

    order_id: str
    request_id: str
    customer_id: str
    member_tier: MemberTier
    status: OrderStatus
    quote: QuoteBreakdown
    payment_method: PaymentMethod
    masked_payment_ref: str
    shipping_address_label: str
    fallback_reason: str | None = None
    charge_count: int = 0
    attempt: int = 0
    step_path: list[str] = []
    created_at: datetime
    updated_at: datetime


class PaymentTask(BaseModel):
    """shop-api から shop-worker へ Cloud Tasks 経由で渡される決済タスク。"""

    order_id: str
    request_id: str
    customer_id: str
    amount_jpy: int = Field(ge=0)
    payment_method: PaymentMethod
    earned_points: int = Field(ge=0)
    items: list[CartItem]


DEMO_CUSTOMERS: tuple[CustomerProfile, ...] = (
    CustomerProfile(customer_id="cust-tanaka-vip", name="田中 美咲", tier="vip", available_points=12800),
    CustomerProfile(customer_id="cust-suzuki-gold", name="鈴木 健太", tier="gold", available_points=5400),
    CustomerProfile(customer_id="cust-sato-silver", name="佐藤 由衣", tier="silver", available_points=1200),
    CustomerProfile(customer_id="cust-ito-regular", name="伊藤 翔", tier="regular", available_points=300),
)

CATALOG: tuple[Product, ...] = (
    Product(
        id="prd-wool-overcoat",
        name="ダブルブレスト カシミヤブレンド マキシコート",
        subtitle="DOUBLE-FACED WOOL CASHMERE MAXI OVERCOAT",
        category="outerwear",
        price_jpy=68000,
        material="VIRGIN WOOL 85% / CASHMERE 15%",
        description="直線的なピークドラペルとドロップショルダーが描く建築的シルエット。尾州産高密度ダブルフェイスメルトンを贅沢に使用したシグネチャーオーバーコート。",
        badge="RUNWAY",
        rating=4.9,
        review_count=128,
        image_url="/static/images/products/prd-wool-overcoat.png",
        svg_motif="coat",
        variants=[
            ProductVariant(sku="COAT-CHC-S", size="S", color="Charcoal", color_hex="#232428", stock=6),
            ProductVariant(sku="COAT-CHC-M", size="M", color="Charcoal", color_hex="#232428", stock=12),
            ProductVariant(sku="COAT-CHC-L", size="L", color="Charcoal", color_hex="#232428", stock=8),
            ProductVariant(sku="COAT-CML-M", size="M", color="Camel", color_hex="#9E7B56", stock=5),
        ],
    ),
    Product(
        id="prd-tech-trench",
        name="オーバーサイズ テクニカルギャバジン トレンチコート",
        subtitle="OVERSIZED TECHNICAL GABARDINE STORM TRENCH",
        category="outerwear",
        price_jpy=84000,
        material="3-LAYER WATER-REPELLENT COTTON NYLON",
        description="深めのアンブレラヨークとガンフラップを備えたモードなフルレングストレンチ。マットな質感の撥水3レイヤー生地がシャープなドレープを生み出します。",
        badge="AW26",
        rating=4.8,
        review_count=64,
        image_url="/static/images/products/prd-tech-trench.png",
        svg_motif="coat",
        variants=[
            ProductVariant(sku="TRN-SLT-S", size="S", color="Dark Slate", color_hex="#2D3134", stock=7),
            ProductVariant(sku="TRN-SLT-M", size="M", color="Dark Slate", color_hex="#2D3134", stock=11),
            ProductVariant(sku="TRN-SLT-L", size="L", color="Dark Slate", color_hex="#2D3134", stock=6),
        ],
    ),
    Product(
        id="prd-leather-biker",
        name="クロップド ラムスキン アシンメトリー ライダースジャケット",
        subtitle="CROPPED LAMBSKIN ASYMMETRIC BIKER JACKET",
        category="jackets",
        price_jpy=142000,
        material="ITALIAN FULL-GRAIN LAMBSKIN 100%",
        description="重厚なポリッシュドシルバージップとボクシーなショート丈が際立つレザーバイカージャケット。しなやかなイタリアンラムスキンが着用ごとに身体へ馴染みます。",
        badge="LIMITED",
        rating=4.9,
        review_count=49,
        image_url="/static/images/products/prd-leather-biker.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="BKR-BLK-S", size="S", color="Jet Black", color_hex="#0F0F10", stock=4),
            ProductVariant(sku="BKR-BLK-M", size="M", color="Jet Black", color_hex="#0F0F10", stock=6),
            ProductVariant(sku="BKR-BLK-L", size="L", color="Jet Black", color_hex="#0F0F10", stock=3),
        ],
    ),
    Product(
        id="prd-tailored-jacket",
        name="ウールギャバジン ボックスシルエット テーラードブレザー",
        subtitle="WOOL GABARDINE BOXY SINGLE-BREASTED BLAZER",
        category="jackets",
        price_jpy=52000,
        material="SUPER 120S VIRGIN WOOL GABARDINE 100%",
        description="構築的なショルダーラインと比翼仕立てのミニマルなフロントが融合したボックスブレザー。高密度ギャバジンならではの深い黒と美しい落ち感が特徴。",
        badge="SIGNATURE",
        rating=4.7,
        review_count=86,
        image_url="/static/images/products/prd-tailored-jacket.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="JKT-BLK-M", size="M", color="Obsidian Black", color_hex="#141416", stock=10),
            ProductVariant(sku="JKT-BLK-L", size="L", color="Obsidian Black", color_hex="#141416", stock=7),
            ProductVariant(sku="JKT-OLV-M", size="M", color="Deep Olive", color_hex="#2F362C", stock=6),
        ],
    ),
    Product(
        id="prd-bomber-jacket",
        name="パデッド ヘビーナイロン フライトボマージャケット",
        subtitle="PADDED HEAVY NYLON TWILL FLIGHT BOMBER",
        category="jackets",
        price_jpy=64000,
        material="RECYCLED HIGH-DENSITY NYLON TWILL",
        description="ボリュームのあるパデッドスリーブとショートレングスの対比が鮮烈なフライトブルゾン。鈍い光沢を放つ高密度ナイロンツイルを採用。",
        badge="NEW",
        rating=4.8,
        review_count=72,
        image_url="/static/images/products/prd-bomber-jacket.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="BMB-OLV-M", size="M", color="Dark Khaki", color_hex="#282D26", stock=9),
            ProductVariant(sku="BMB-OLV-L", size="L", color="Dark Khaki", color_hex="#282D26", stock=8),
            ProductVariant(sku="BMB-BLK-M", size="M", color="Onyx Black", color_hex="#141416", stock=11),
        ],
    ),
    Product(
        id="prd-merino-knit",
        name="エクストラファイン メリノウール クルーネックニット",
        subtitle="EXTRA-FINE 18G MERINO RIBBED CREWNECK",
        category="knitwear",
        price_jpy=24000,
        material="EXTRA-FINE MERINO WOOL 100% (18 GAUGE)",
        description="極細番手メリノウールを18ゲージで高密度に編み立てたリラックスフィットニット。ミニマルなネックリブと滑らかな表面感がモードなレイヤードを完成させます。",
        badge="ESSENTIAL",
        rating=4.8,
        review_count=214,
        image_url="/static/images/products/prd-merino-knit.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="KNIT-IVR-S", size="S", color="Ivory", color_hex="#EAE6DF", stock=15),
            ProductVariant(sku="KNIT-IVR-M", size="M", color="Ivory", color_hex="#EAE6DF", stock=20),
            ProductVariant(sku="KNIT-NVY-M", size="M", color="Midnight Navy", color_hex="#18202C", stock=14),
            ProductVariant(sku="KNIT-NVY-L", size="L", color="Midnight Navy", color_hex="#18202C", stock=9),
        ],
    ),
    Product(
        id="prd-mohair-cardigan",
        name="ブラッシュド キッドモヘア オーバーサイズカーディガン",
        subtitle="BRUSHED KID MOHAIR OVERSIZED CARDIGAN",
        category="knitwear",
        price_jpy=48000,
        material="KID MOHAIR 55% / NYLON 30% / WOOL 15%",
        description="長い毛足を持つ南アフリカ産キッドモヘアを丁寧に起毛させたシャギーカーディガン。深めのVネックと本水牛ボタンがストイックな佇まいを引き立てます。",
        badge="AW26",
        rating=4.9,
        review_count=93,
        image_url="/static/images/products/prd-mohair-cardigan.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="MHR-CHC-S", size="S", color="Anthracite", color_hex="#2B2C30", stock=8),
            ProductVariant(sku="MHR-CHC-M", size="M", color="Anthracite", color_hex="#2B2C30", stock=12),
            ProductVariant(sku="MHR-CHC-L", size="L", color="Anthracite", color_hex="#2B2C30", stock=6),
        ],
    ),
    Product(
        id="prd-cashmere-turtle",
        name="ピュアカシミヤ リラックス タートルネックプルオーバー",
        subtitle="PURE CASHMERE RELAXED TURTLENECK KNIT",
        category="knitwear",
        price_jpy=56000,
        material="INNER MONGOLIA WHITE CASHMERE 100%",
        description="締め付けのない折り返しタートルネックと、身体から絶妙に離れるボクシーな身幅。マットで深い漆黒のカシミヤが圧倒的な存在感を放ちます。",
        badge="",
        rating=4.9,
        review_count=67,
        image_url="/static/images/products/prd-cashmere-turtle.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="CSH-BLK-S", size="S", color="Jet Black", color_hex="#111113", stock=7),
            ProductVariant(sku="CSH-BLK-M", size="M", color="Jet Black", color_hex="#111113", stock=10),
            ProductVariant(sku="CSH-BLK-L", size="L", color="Jet Black", color_hex="#111113", stock=5),
        ],
    ),
    Product(
        id="prd-broadcloth-shirt",
        name="スーピマコットン ポプリン オーバーサイズシャツ",
        subtitle="SUPIMA COTTON POPLIN ARCHITECTURAL SHIRT",
        category="tops",
        price_jpy=21000,
        material="ORGANIC SUPIMA COTTON 100% (120/2 POPLIN)",
        description="120番手双糸の高密度ポプリンが織りなすペーパーライクなハリと冷ややかな光沢。鋭角なロングポイントカラーが首元にシャープな陰影を作ります。",
        badge="ESSENTIAL",
        rating=4.6,
        review_count=95,
        image_url="/static/images/products/prd-broadcloth-shirt.png",
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="SHT-WHT-M", size="M", color="Optic White", color_hex="#F7F7F7", stock=22),
            ProductVariant(sku="SHT-WHT-L", size="L", color="Optic White", color_hex="#F7F7F7", stock=16),
            ProductVariant(sku="SHT-SAX-M", size="M", color="Ice Grey", color_hex="#D2D8DF", stock=12),
        ],
    ),
    Product(
        id="prd-silk-shirt",
        name="ウォッシュドシルク ドレープ オープンカラーシャツ",
        subtitle="WASHED MULBERRY SILK FLUID CAMP SHIRT",
        category="tops",
        price_jpy=38000,
        material="MULBERRY SILK 70% / CUPRO 30%",
        description="微起毛フィニッシュを施したマルベリーシルクの流体的なドレープシャツ。動くたびに陰影が移ろうグラファイトブラックの生地感が特徴。",
        badge="NEW",
        rating=4.8,
        review_count=58,
        image_url="/static/images/products/prd-silk-shirt.png",
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="SLK-GRP-M", size="M", color="Graphite", color_hex="#222326", stock=9),
            ProductVariant(sku="SLK-GRP-L", size="L", color="Graphite", color_hex="#222326", stock=8),
        ],
    ),
    Product(
        id="prd-heavy-tee",
        name="ヘビーウェイト コンパクトジャージー ボックスTシャツ",
        subtitle="11OZ HEAVY COMPACT JERSEY BOXY TEE",
        category="tops",
        price_jpy=18000,
        material="HEAVYWEIGHT COMPACT COTTON 100%",
        description="度詰めで編み上げた11ozヘビー天竺による構築的なボックスTシャツ。詰まったバインダーネックと肘まで落ちるワイドスリーブが特徴。",
        badge="",
        rating=4.7,
        review_count=134,
        image_url="/static/images/products/prd-heavy-tee.png",
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="TEE-CBN-S", size="S", color="Carbon Black", color_hex="#1B1B1E", stock=18),
            ProductVariant(sku="TEE-CBN-M", size="M", color="Carbon Black", color_hex="#1B1B1E", stock=24),
            ProductVariant(sku="TEE-CBN-L", size="L", color="Carbon Black", color_hex="#1B1B1E", stock=15),
        ],
    ),
    Product(
        id="prd-wide-trousers",
        name="ツープリーツ ワイドテーパード ウールトラウザーズ",
        subtitle="TWO-PLEAT WIDE TAPERED WOOL TROUSERS",
        category="bottoms",
        price_jpy=29000,
        material="VIRGIN WOOL 98% / ELASTANE 2%",
        description="深い2インプリーツから裾へ直線的に落ちる迫力のワイドシルエット。鋭いセンタークリースが保たれる防シワ加工バージンウールを使用。",
        badge="BEST SELLER",
        rating=4.8,
        review_count=163,
        image_url="/static/images/products/prd-wide-trousers.png",
        svg_motif="trousers",
        variants=[
            ProductVariant(sku="TRS-GRY-S", size="S", color="Slate Grey", color_hex="#46484E", stock=11),
            ProductVariant(sku="TRS-GRY-M", size="M", color="Slate Grey", color_hex="#46484E", stock=18),
            ProductVariant(sku="TRS-GRY-L", size="L", color="Slate Grey", color_hex="#46484E", stock=9),
        ],
    ),
    Product(
        id="prd-selvedge-denim",
        name="13.5oz ブラックセルビッジ バギーデニムジーンズ",
        subtitle="13.5OZ WASHED BLACK SELVEDGE WIDE DENIM",
        category="bottoms",
        price_jpy=32000,
        material="OKAYAMA SHUTTLE-LOOM COTTON DENIM 100%",
        description="縦糸・横糸ともに硫化ブラックで染め上げた13.5ozセルビッジデニム。控えめなフェード加工を施し、シューズの上に美しく溜まるフルレングス設計。",
        badge="ARCHIVE",
        rating=4.9,
        review_count=142,
        image_url="/static/images/products/prd-selvedge-denim.png",
        svg_motif="denim",
        variants=[
            ProductVariant(sku="DNM-IND-S", size="S", color="Washed Black", color_hex="#1E2024", stock=8),
            ProductVariant(sku="DNM-IND-M", size="M", color="Washed Black", color_hex="#1E2024", stock=14),
            ProductVariant(sku="DNM-IND-L", size="L", color="Washed Black", color_hex="#1E2024", stock=10),
        ],
    ),
    Product(
        id="prd-chelsea-boots",
        name="ポリッシュドカーフ スクエアトゥ サイドゴアブーツ",
        subtitle="POLISHED CALFSKIN ARCHITECTURAL CHELSEA BOOTS",
        category="accessories",
        price_jpy=89000,
        material="ITALIAN POLISHED CALFSKIN / VIBRAM LUG SOLE",
        description="エッジの効いたチゼルスクエアトゥと45mmの重厚なラグソールを組み合わせたチェルシーブーツ。ワイドトラウザーズの裾から覗く造形美が際立ちます。",
        badge="RUNWAY",
        rating=4.9,
        review_count=88,
        image_url="/static/images/products/prd-chelsea-boots.png",
        svg_motif="bag",
        variants=[
            ProductVariant(sku="BTS-BLK-S", size="S", color="Polished Black", color_hex="#0D0D0F", stock=5),
            ProductVariant(sku="BTS-BLK-M", size="M", color="Polished Black", color_hex="#0D0D0F", stock=9),
            ProductVariant(sku="BTS-BLK-L", size="L", color="Polished Black", color_hex="#0D0D0F", stock=6),
        ],
    ),
    Product(
        id="prd-leather-tote",
        name="シュリンクレザー アーキテクチャルトートバッグ",
        subtitle="PEBBLED CALFSKIN ARCHITECTURAL TOTE",
        category="accessories",
        price_jpy=46000,
        material="ITALIAN FULL-GRAIN PEBBLED CALFSKIN",
        description="金具やロゴを排し、レザーの折りとステッチワークのみで自立構造を実現した縦型トート。16インチPCを収納してもシルエットが崩れません。",
        badge="LIMITED",
        rating=4.9,
        review_count=74,
        image_url="/static/images/products/prd-leather-tote.png",
        svg_motif="bag",
        variants=[
            ProductVariant(sku="BAG-BLK-F", size="FREE", color="Onyx Black", color_hex="#141416", stock=7),
            ProductVariant(sku="BAG-TAU-F", size="FREE", color="Warm Taupe", color_hex="#6E655F", stock=4),
        ],
    ),
    Product(
        id="prd-cashmere-stole",
        name="ピュアカシミヤ 大判フリンジストール",
        subtitle="100% PURE CASHMERE OVERSIZED FRINGE SCARF",
        category="accessories",
        price_jpy=28000,
        material="100% PURE CASHMERE (210CM × 70CM)",
        description="贅沢な分量感で首元に彫刻的なボリュームを作る大判カシミヤストール。モノトーンのアウターにニュアンスを添えるオートミールグレー。",
        badge="",
        rating=4.8,
        review_count=119,
        image_url="/static/images/products/prd-cashmere-stole.png",
        svg_motif="scarf",
        variants=[
            ProductVariant(sku="SCF-BEG-F", size="FREE", color="Ash Oatmeal", color_hex="#C8C4BC", stock=15),
            ProductVariant(sku="SCF-GRY-F", size="FREE", color="Charcoal Grey", color_hex="#52525B", stock=12),
        ],
    ),
)

_PRODUCTS_BY_ID: dict[str, Product] = {p.id: p for p in CATALOG}
_CUSTOMERS_BY_ID: dict[str, CustomerProfile] = {c.customer_id: c for c in DEMO_CUSTOMERS}


def get_product(product_id: str) -> Product | None:
    """商品 ID から商品マスターを取得する。"""
    return _PRODUCTS_BY_ID.get(product_id)


def get_variant(product: Product, sku: str) -> ProductVariant | None:
    """指定された商品内の SKU バリアントを取得する。"""
    for variant in product.variants:
        if variant.sku == sku:
            return variant
    return None


def get_demo_customer(customer_id: str) -> CustomerProfile | None:
    """デモ顧客プロフィールを取得する。"""
    return _CUSTOMERS_BY_ID.get(customer_id)
