"""Cymbal Store（アパレル EC）の商品カタログ・会員ランク・カート試算・注文モデル定義。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

BRAND_NAME = "Cymbal Store"
BRAND_TAGLINE = "Modern Apparel & Everyday Essentials"

MemberTier = Literal["regular", "silver", "gold", "vip"]
ApparelCategory = Literal["outerwear", "tops", "bottoms", "accessories"]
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
    "regular": "レギュラー",
    "silver": "シルバー",
    "gold": "ゴールド",
    "vip": "VIP",
}

COUPONS: dict[str, dict[str, int | str]] = {
    "AUTUMN10": {"rate_pct": 10, "label": "オータムコレクション 10% OFF"},
    "VIP20": {"rate_pct": 20, "label": "VIP メンバー限定 20% OFF"},
    "BUNDLE30": {"rate_pct": 30, "label": "2点以上まとめ買い 30% OFF"},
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
    svg_motif: Literal["coat", "knit", "jacket", "trousers", "shirt", "bag", "scarf", "denim"]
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
        name="ダブルフェイス ウールブレンド オーバーコート",
        subtitle="Double-Faced Wool Blend Overcoat",
        category="outerwear",
        price_jpy=68000,
        material="ウール 85% / カシミヤ 15%",
        description="軽やかな着心地と深いドレープが特徴のシグネチャーコート。リラックスフィットのラグランスリーブで、ジャケットの上からも美しく羽織れます。",
        badge="SIGNATURE",
        rating=4.9,
        review_count=128,
        svg_motif="coat",
        variants=[
            ProductVariant(sku="COAT-CHC-S", size="S", color="Charcoal", color_hex="#36393F", stock=6),
            ProductVariant(sku="COAT-CHC-M", size="M", color="Charcoal", color_hex="#36393F", stock=12),
            ProductVariant(sku="COAT-CHC-L", size="L", color="Charcoal", color_hex="#36393F", stock=8),
            ProductVariant(sku="COAT-CML-M", size="M", color="Camel", color_hex="#B68F66", stock=5),
        ],
    ),
    Product(
        id="prd-merino-knit",
        name="エクストラファイン メリノウール クルーネックニット",
        subtitle="Extra-Fine Merino Ribbed Crewneck",
        category="tops",
        price_jpy=24000,
        material="エクストラファインメリノウール 100%（18ゲージ）",
        description="素肌に触れてもチクチクしない極細番手のメリノウールを編み上げたハイゲージニット。ジャケットのインナーにも単体でも映える上品な光沢。",
        badge="BEST SELLER",
        rating=4.8,
        review_count=214,
        svg_motif="knit",
        variants=[
            ProductVariant(sku="KNIT-IVR-S", size="S", color="Ivory", color_hex="#F2EFE9", stock=15),
            ProductVariant(sku="KNIT-IVR-M", size="M", color="Ivory", color_hex="#F2EFE9", stock=20),
            ProductVariant(sku="KNIT-NVY-M", size="M", color="Midnight Navy", color_hex="#1E293B", stock=14),
            ProductVariant(sku="KNIT-NVY-L", size="L", color="Midnight Navy", color_hex="#1E293B", stock=9),
        ],
    ),
    Product(
        id="prd-tailored-jacket",
        name="ウールギャバジン アンコンストラクテッド ジャケット",
        subtitle="Wool Gabardine Unconstructed Blazer",
        category="outerwear",
        price_jpy=52000,
        material="ヴァージンウール 100%（高密度ギャバジン）",
        description="肩パッドを省いたナチュラルなショルダーラインと立体的なパターンを両立したモダンテーラードジャケット。オン・オフ問わず活躍します。",
        badge="NEW ARRIVAL",
        rating=4.7,
        review_count=86,
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="JKT-BLK-M", size="M", color="Obsidian Black", color_hex="#18181B", stock=10),
            ProductVariant(sku="JKT-BLK-L", size="L", color="Obsidian Black", color_hex="#18181B", stock=7),
            ProductVariant(sku="JKT-OLV-M", size="M", color="Deep Olive", color_hex="#3F4A3C", stock=6),
        ],
    ),
    Product(
        id="prd-wide-trousers",
        name="ツープリーツ ワイドテーパード ウールトラウザーズ",
        subtitle="Two-Pleat Wide Tapered Wool Trousers",
        category="bottoms",
        price_jpy=29000,
        material="ウール 98% / ポリウレタン 2%（防シワ加工）",
        description="腰回りにゆとりを持たせた 2 インプリーツから、裾に向かって美しく収束するワイドテーパードシルエット。長時間の移動でもセンタークリースを保ちます。",
        badge="POPULAR",
        rating=4.8,
        review_count=163,
        svg_motif="trousers",
        variants=[
            ProductVariant(sku="TRS-GRY-S", size="S", color="Slate Grey", color_hex="#52525B", stock=11),
            ProductVariant(sku="TRS-GRY-M", size="M", color="Slate Grey", color_hex="#52525B", stock=18),
            ProductVariant(sku="TRS-GRY-L", size="L", color="Slate Grey", color_hex="#52525B", stock=9),
        ],
    ),
    Product(
        id="prd-broadcloth-shirt",
        name="スーピマコットン ブロードクロス リラックスシャツ",
        subtitle="Supima Cotton Broadcloth Relaxed Shirt",
        category="tops",
        price_jpy=21000,
        material="オーガニック・スーピマコットン 100%（120 番手双糸）",
        description="シルクのような滑らかさと自然なハリを兼ね備えた高密度ブロードシャツ。第 1 ボタンを開けた際にも襟元が美しく立つよう設計されています。",
        badge="",
        rating=4.6,
        review_count=95,
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="SHT-WHT-M", size="M", color="Crisp White", color_hex="#FAFAFA", stock=22),
            ProductVariant(sku="SHT-WHT-L", size="L", color="Crisp White", color_hex="#FAFAFA", stock=16),
            ProductVariant(sku="SHT-SAX-M", size="M", color="Sax Blue", color_hex="#BFDBFE", stock=12),
        ],
    ),
    Product(
        id="prd-selvedge-denim",
        name="13.5oz セルビッジ ストレートデニム",
        subtitle="13.5oz Selvedge Straight Denim",
        category="bottoms",
        price_jpy=32000,
        material="オーガニックコットン 100%（旧式力織機セルビッジ）",
        description="旧式シャトル織機でゆっくりと織り上げた 13.5oz デニム。クリーンなリジッドの表情で、ジャケットスタイルにも品よく馴染みます。",
        badge="CRAFT",
        rating=4.9,
        review_count=142,
        svg_motif="denim",
        variants=[
            ProductVariant(sku="DNM-IND-S", size="S", color="Raw Indigo", color_hex="#1E293B", stock=8),
            ProductVariant(sku="DNM-IND-M", size="M", color="Raw Indigo", color_hex="#1E293B", stock=14),
            ProductVariant(sku="DNM-IND-L", size="L", color="Raw Indigo", color_hex="#1E293B", stock=10),
        ],
    ),
    Product(
        id="prd-leather-tote",
        name="シュリンクレザー アーキテクチャルトート",
        subtitle="Pebbled Leather Architectural Tote",
        category="accessories",
        price_jpy=46000,
        material="フルグレイン・シュリンクカウレザー",
        description="16 インチノート PC がスマートに収まるミニマルなレザートート。傷が目立ちにくいシュリンクレザーを採用し、自立する美しいフォルムに仕上げました。",
        badge="LIMITED",
        rating=4.9,
        review_count=74,
        svg_motif="bag",
        variants=[
            ProductVariant(sku="BAG-BLK-F", size="FREE", color="Onyx Black", color_hex="#18181B", stock=7),
            ProductVariant(sku="BAG-TAU-F", size="FREE", color="Warm Taupe", color_hex="#8C7A6B", stock=4),
        ],
    ),
    Product(
        id="prd-cashmere-stole",
        name="ピュアカシミヤ 大判フリンジストール",
        subtitle="100% Pure Cashmere Oversized Scarf",
        category="accessories",
        price_jpy=28000,
        material="カシミヤ 100%",
        description="空気を含むように柔らかく織り上げた大判カシミヤストール。首元にボリュームを持たせるのはもちろん、ショールとしても使える贅沢なサイズ感です。",
        badge="GIFT PICK",
        rating=4.8,
        review_count=119,
        svg_motif="scarf",
        variants=[
            ProductVariant(sku="SCF-BEG-F", size="FREE", color="Oatmeal Beige", color_hex="#D6CFC2", stock=15),
            ProductVariant(sku="SCF-GRY-F", size="FREE", color="Heather Grey", color_hex="#71717A", stock=12),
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
